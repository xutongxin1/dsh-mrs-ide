#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MCP stdio <-> MounRiver Studio 3 legacy-SSE bridge.

The official DeepSeek Harness MCP client supports stdio and Streamable HTTP.
MounRiver Studio 3 (MRS) exposes its ``mrs-ide-tools`` MCP server only through
legacy HTTP+SSE.  This process is a standard MCP server over stdio for DSH and
forwards tools/list and tools/call to one or more running MRS instances.  The
bridge discovers MRS windows/SSE endpoints and maps open projects (including
``.wvproj`` files) to instances so callers can address each one with mrsTarget.

The bridge only talks to loopback HTTP endpoints that belong to an MRS process.
It also retains a DEPRECATED local-make compatibility tool (mrs-silent-build);
new work should use MRS's own build flow.  The bridge never activates, focuses,
or otherwise manipulates an MRS window.
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import unquote, urlparse

import requests

SERVER_NAME = "mrs-ide-bridge"
SERVER_VERSION = "0.2.0"
LOCAL_HOST = "127.0.0.1"
MRS_PROTOCOL_VERSION = "2024-11-05"
DEFAULT_REQUEST_TIMEOUT = 60.0
TARGET_PROP = "mrsTarget"
MRS_DISCOVER_TOOL = "mrs-discover"
SILENT_BUILD_TOOL = "mrs-silent-build"
BUILD_OUTPUT_LIMIT = 12000
SILENT_BUILD_POLL_HINT = (
    "本任务是本地静默构建任务（不经过 MRS 界面），可每 2-3 秒轮询 "
    "ide-get-task-status；若返回 waiting_user，请停止轮询并告知用户。"
)
SILENT_BUILD_DEPRECATION = (
    "DEPRECATED: mrs-silent-build is deprecated and retained only for backward "
    "compatibility. Use ide-build-project / ide-rebuild-project (MRS's own build "
    "flow) instead."
)
SILENT_BUILD_TOOL_DEF = {
    "name": SILENT_BUILD_TOOL,
    "description": (
        "DEPRECATED — do not use for normal compilation; retained only for backward "
        "compatibility. Use ide-build-project / ide-rebuild-project to run MRS's own "
        "build flow (and set mrsplugin.build.progressbarType to Notification in MRS "
        "settings to avoid MRS's separate build-progress window). This legacy "
        "local-make fallback builds from the generated obj/makefile with MRS's "
        "bundled make/toolchain in a hidden local process. Optional projectPath "
        "defaults to the active MRS project; clean=true runs make clean before make "
        "all. Returns an asynchronous task ID; poll ide-get-task-status."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "projectPath": {
                "type": "string",
                "description": "Absolute path to the MRS project root. Omit to use the active MRS project.",
            },
            "clean": {
                "type": "boolean",
                "description": "Run make clean before make all. Default: false.",
            },
        },
    },
}
TARGET_SCHEMA_PROP = {
    "type": "string",
    "description": (
        "Optional MRS instance selector from mrs-discover: instanceId (e.g. "
        "mrs-52053), SSE port, endpoint URL, project directory, .wvproj path, or "
        "unique project name. Required on every MRS tool call when multiple MRS "
        "instances are open (unless the bridge can infer it from a project/file "
        "path argument or a recorded task ID). Ignored for mrs-discover."
    ),
}
MRS_DISCOVER_TOOL_DEF = {
    "name": MRS_DISCOVER_TOOL,
    "description": (
        "Discover running MounRiver Studio 3 (MRS) instances, their SSE endpoints "
        "and windows, active projects, and .wvproj project files, and produce the "
        "project <-> MRS instance <-> SSE mapping. Call this before multi-MRS or "
        "multi-chip/multi-board work. Optionally pass extra `roots` to scan for "
        ".wvproj files; known MRS workspaces, active project folders and the "
        "default MRS projects folder are scanned automatically. Read-only; it "
        "queries active projects but does not switch projects, download, debug or "
        "focus windows. Use the returned instanceId, project path or .wvproj path "
        "as `mrsTarget` in subsequent tool calls."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "roots": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Optional absolute directories to scan for .wvproj files, in "
                    "addition to known MRS workspaces and active projects."
                ),
            },
            "maxDepth": {
                "type": "integer",
                "minimum": 0,
                "maximum": 6,
                "description": (
                    "Directory depth limit for .wvproj scanning. Default: 3."
                ),
            },
        },
    },
}

INSTRUCTIONS = (
    "These tools control one or more running MounRiver Studio 3 (MRS) windows "
    "through their local IDE MCP services. Start with mrs-discover to list running "
    "MRS instances, their SSE endpoints, active/known .wvproj projects and the "
    "project <-> instance <-> SSE mapping. When more than one MRS instance is "
    "running, pass mrsTarget on every MRS tool call (instanceId such as mrs-52053, "
    "port, endpoint, project path, .wvproj path, or unique project name from "
    "mrs-discover); mrsTarget is required unless the target can be inferred from a "
    "project/file path argument or a recorded task ID. For a single MRS instance, "
    "mrsTarget may be omitted. Use ide-build-project and ide-rebuild-project to "
    "run MRS's own build flow; set mrsplugin.build.progressbarType to Notification "
    "in MRS settings to avoid the separate build-progress window. mrs-silent-build "
    "is DEPRECATED and retained only for backward compatibility; do not use it. "
    "Build and debug tools return asynchronous task IDs; poll ide-get-task-status "
    "(task IDs are remembered per instance) until success or failed, and stop "
    "polling if it reports waiting_user. MRS tasks should be polled at intervals "
    "of at least 10 seconds. Do not bring MRS windows to the foreground or use "
    "OS-level window focus commands. Do not flash, erase, or start debugging "
    "without explicit user permission."
)

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def log(message: str) -> None:
    try:
        print(f"[{SERVER_NAME}] {message}", file=sys.stderr, flush=True)
    except Exception:
        pass


def configure_stdio() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    try:
        sys.stdout.reconfigure(newline="\n")
    except Exception:
        pass


class BridgeError(Exception):
    """Base error for a bridge-side failure."""


class TransportError(BridgeError):
    """The MRS SSE transport failed."""


class RequestTimeout(TransportError):
    """An MRS MCP request did not answer in time."""


class RemoteMcpError(BridgeError):
    """The MRS MCP server returned a JSON-RPC error."""

    def __init__(self, error: Any):
        self.error = error
        super().__init__(str(error))


class SilentBuildError(BridgeError):
    """The local silent make build could not be prepared or run."""


class JsonRpcError(Exception):
    """An error that should be returned as a JSON-RPC error object."""

    def __init__(self, code: int, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


def _run_hidden(command: list[str], timeout: float = 10.0) -> subprocess.CompletedProcess:
    """Run a short-lived local discovery command without creating a console."""
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "capture_output": True,
        "timeout": timeout,
        "check": False,
    }
    if os.name == "nt":
        kwargs["creationflags"] = _NO_WINDOW
    return subprocess.run(command, **kwargs)


def _decode_process_output(proc: subprocess.CompletedProcess) -> str:
    data = proc.stdout or b""
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return str(data)


_MRS_ROOT_CACHE: Optional[Path] = None


def _powershell_executable() -> str:
    return (
        shutil.which("powershell.exe")
        or shutil.which("pwsh.exe")
        or r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    )


def _mrs_install_root() -> Path:
    """Locate the running MRS installation without touching its UI."""
    global _MRS_ROOT_CACHE
    if _MRS_ROOT_CACHE is not None and _MRS_ROOT_CACHE.is_dir():
        return _MRS_ROOT_CACHE
    candidates: list[Path] = []
    env_root = os.environ.get("MRS_ROOT", "").strip()
    if env_root:
        candidates.append(Path(env_root))
    try:
        script = (
            "(Get-CimInstance Win32_Process "
            "-Filter \"Name='MounRiver Studio 3.exe'\" | "
            "Select-Object -First 1 -ExpandProperty ExecutablePath)"
        )
        proc = _run_hidden(
            [_powershell_executable(), "-NoProfile", "-NonInteractive", "-Command", script],
            timeout=10,
        )
        for line in _decode_process_output(proc).splitlines():
            value = line.strip().strip('"')
            if not value:
                continue
            exe = Path(value)
            if exe.is_file():
                candidates.append(exe.parent)
    except Exception:
        pass
    candidates.append(Path(r"C:\MounRiver\MounRiver_Studio3"))
    for candidate in candidates:
        try:
            if (candidate / "resources" / "app" / "resources" / "win32").is_dir():
                _MRS_ROOT_CACHE = candidate
                return candidate
        except OSError:
            continue
    raise SilentBuildError(
        "unable to locate the MounRiver Studio 3 installation; set MRS_ROOT "
        "or use the default C:\\MounRiver\\MounRiver_Studio3 location"
    )


def _git_usr_bin() -> Optional[Path]:
    """Find Git for Windows' Unix tools used by generated MRS makefiles."""
    candidates: list[Path] = []
    for env_name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(env_name)
        if not base:
            continue
        candidates.append(Path(base) / "Git" / "usr" / "bin")
        candidates.append(Path(base) / "Programs" / "Git" / "usr" / "bin")
    candidates.append(Path(r"C:\Program Files\Git\usr\bin"))
    for name in ("git.exe", "git"):
        git = shutil.which(name)
        if not git:
            continue
        git_path = Path(git)
        for parent in (git_path.parent, git_path.parent.parent):
            candidates.append(parent / "usr" / "bin")
    seen: set[str] = set()
    for candidate in candidates:
        key = str(candidate).lower()
        if key in seen:
            continue
        seen.add(key)
        try:
            if (candidate / "cmp.exe").is_file() and (candidate / "tr.exe").is_file():
                return candidate
        except OSError:
            continue
    return None


def _toolchain_bin(mrs_root: Path, makefile_text: str) -> tuple[Path, str]:
    """Resolve the compiler named by a generated MRS makefile to its bin dir."""
    toolchain_root = (
        mrs_root / "resources" / "app" / "resources" / "win32" / "components"
        / "WCH" / "Toolchain"
    )
    names: list[str] = []
    for match in re.finditer(
        r"(?<![\w.-])([A-Za-z0-9_.-]+-gcc)(?:\.exe)?\b", makefile_text
    ):
        name = match.group(1)
        if name not in names:
            names.append(name)
    bin_dirs: list[Path] = []
    try:
        if toolchain_root.is_dir():
            bin_dirs = sorted(p for p in toolchain_root.glob("*/bin") if p.is_dir())
    except OSError:
        bin_dirs = []
    for name in names:
        for bin_dir in bin_dirs:
            if (bin_dir / f"{name}.exe").is_file():
                return bin_dir, name
    fallbacks = {
        "riscv-none-embed-gcc": "RISC-V Embedded GCC",
        "riscv-wch-elf-gcc": "RISC-V Embedded GCC12",
        "riscv32-wch-elf-gcc": "RISC-V Embedded GCC15",
        "arm-none-eabi-gcc": "arm-none-eabi-gcc",
    }
    for prefix, folder in fallbacks.items():
        if prefix in makefile_text:
            candidate = toolchain_root / folder / "bin"
            if (candidate / f"{prefix}.exe").is_file():
                return candidate, prefix
    raise SilentBuildError(
        "unable to locate the compiler toolchain referenced by the generated "
        f"makefile under {toolchain_root}"
    )


def _make_executable(mrs_root: Path) -> Path:
    make_exe = (
        mrs_root / "resources" / "app" / "resources" / "win32" / "others"
        / "Build_Tools" / "Make" / "bin" / "make.exe"
    )
    if not make_exe.is_file():
        raise SilentBuildError(f"MRS bundled make.exe was not found at {make_exe}")
    return make_exe


def _run_make_process(
    make_exe: Path,
    args: list[str],
    cwd: Path,
    env: dict[str, str],
    timeout: float,
) -> tuple[int, str]:
    kwargs: dict[str, Any] = {
        "cwd": str(cwd),
        "env": env,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if os.name == "nt":
        kwargs["creationflags"] = _NO_WINDOW
    try:
        proc = subprocess.run([str(make_exe), *args], timeout=timeout, **kwargs)
        return proc.returncode, proc.stdout or ""
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", errors="replace")
        return 124, f"{out}\n[silent-build] make {' '.join(args)} timed out after {timeout:.0f}s"
    except Exception as exc:
        return 1, f"[silent-build] failed to run make {' '.join(args)}: {exc!r}"


def run_silent_build(project_dir: Path, clean: bool) -> tuple[bool, str]:
    """Build an MRS project via its generated makefile, without any MRS UI."""
    project_dir = project_dir.resolve()
    if not project_dir.is_dir():
        raise SilentBuildError(f"project directory does not exist: {project_dir}")
    obj_dir = project_dir / "obj"
    makefile = obj_dir / "makefile"
    if not makefile.is_file():
        raise SilentBuildError(
            f"obj/makefile not found under {project_dir}; silent build needs a "
            "makefile generated by a previous MRS build"
        )
    makefile_text = makefile.read_text(encoding="utf-8", errors="replace")
    mrs_root = _mrs_install_root()
    make_exe = _make_executable(mrs_root)
    toolchain_bin, compiler = _toolchain_bin(mrs_root, makefile_text)
    git_usr_bin = _git_usr_bin()
    warnings: list[str] = []
    if git_usr_bin is None:
        warnings.append(
            "Git for Windows usr/bin not found (needed for cmp/tr/sort/mv in MRS "
            "makefiles); the build may fail."
        )
    try:
        cproject = project_dir / ".cproject"
        if (
            cproject.is_file()
            and cproject.stat().st_mtime > makefile.stat().st_mtime + 1.0
        ):
            warnings.append(
                ".cproject is newer than obj/makefile; the makefile may be stale. "
                "This build still uses the existing makefile."
            )
    except OSError:
        pass
    path_parts = [str(make_exe.parent), str(toolchain_bin)]
    if git_usr_bin is not None:
        path_parts.append(str(git_usr_bin))
    path_parts.append(os.environ.get("PATH", ""))
    env = os.environ.copy()
    env["PATH"] = ";".join(part for part in path_parts if part)
    env["PWD"] = str(obj_dir)
    header_lines = [
        "[silent-build] DEPRECATED: mrs-silent-build is deprecated; use ide-build-project / ide-rebuild-project instead.",
        f"[silent-build] project: {project_dir}",
        f"[silent-build] make: {make_exe}",
        f"[silent-build] compiler: {compiler} ({toolchain_bin})",
        f"[silent-build] MRS root: {mrs_root}",
    ]
    header_lines.extend(f"[silent-build] WARNING: {w}" for w in warnings)
    sections: list[str] = ["\n".join(header_lines)]
    if clean:
        code, output = _run_make_process(make_exe, ["clean"], obj_dir, env, timeout=180)
        sections.append(f"--- make clean (exit {code}) ---\n{output.strip()}")
        if code != 0:
            sections.append("[silent-build] clean failed; build aborted.")
            return False, "\n\n".join(sections)
    code, output = _run_make_process(
        make_exe, ["-j4", "all"], obj_dir, env, timeout=600
    )
    sections.append(f"--- make all (exit {code}) ---\n{output.strip()}")
    if code == 0:
        sections.append("[silent-build] build succeeded.")
        return True, "\n\n".join(sections)
    sections.append("[silent-build] build failed.")
    return False, "\n\n".join(sections)


def _mrs_process_ids() -> set[int]:
    tasklist = shutil.which("tasklist.exe") or r"C:\Windows\System32\tasklist.exe"
    proc = _run_hidden([
        tasklist, "/FI", "IMAGENAME eq MounRiver Studio 3.exe", "/FO", "CSV", "/NH"
    ])
    pids: set[int] = set()
    for row in csv.reader(_decode_process_output(proc).splitlines()):
        if len(row) >= 2 and row[1].strip().isdigit():
            pids.add(int(row[1].strip()))
    return pids


# ---------------------------------------------------------------------------
# Multi-instance discovery (MRS windows <-> SSE endpoints <-> .wvproj projects)
# ---------------------------------------------------------------------------

MRS_SCAN_SKIP_DIRS = {
    ".git",
    ".svn",
    ".hg",
    ".mrs",
    ".vs",
    ".vscode",
    ".idea",
    "__pycache__",
    ".cache",
    "node_modules",
    "obj",
    "build",
    "dist",
}
MRS_SCAN_LIMIT = 500
MRS_TASK_ID_RE = re.compile(r"task_[A-Za-z0-9_-]+")


def _json_items(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if isinstance(value, dict):
        return [value]
    return []


def _mrs_process_info() -> dict[str, Any]:
    """Return MRS process ancestry and main-window titles (best effort)."""
    info: dict[str, Any] = {
        "process_ids": set(),
        "parents": {},
        "window_titles": {},
    }
    script = (
        "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false);"
        "$procs=@(Get-CimInstance Win32_Process -Filter \"Name='MounRiver Studio 3.exe'\" "
        "-ErrorAction SilentlyContinue | Select-Object ProcessId,ParentProcessId);"
        "$wins=@(Get-Process -Name 'MounRiver Studio 3' -ErrorAction SilentlyContinue | "
        "Where-Object { $_.MainWindowTitle } | Select-Object Id,MainWindowTitle);"
        "@{processes=$procs; windows=$wins} | ConvertTo-Json -Compress -Depth 4"
    )
    try:
        proc = _run_hidden(
            [_powershell_executable(), "-NoProfile", "-NonInteractive", "-Command", script],
            timeout=12,
        )
        raw = _decode_process_output(proc).strip()
        start, end = raw.find("{"), raw.rfind("}")
        if start >= 0 and end > start:
            data = json.loads(raw[start : end + 1])
        else:
            data = {}
    except Exception:
        data = {}
    for item in _json_items(data.get("processes")):
        try:
            pid = int(item.get("ProcessId"))
        except (TypeError, ValueError):
            continue
        info["process_ids"].add(pid)
        try:
            info["parents"][pid] = int(item.get("ParentProcessId") or 0)
        except (TypeError, ValueError):
            info["parents"][pid] = 0
    for item in _json_items(data.get("windows")):
        try:
            pid = int(item.get("Id"))
        except (TypeError, ValueError):
            continue
        title = str(item.get("MainWindowTitle") or "").strip()
        if title:
            info["window_titles"][pid] = title
    if not info["process_ids"]:
        info["process_ids"] = _mrs_process_ids()
    return info


def _netstat_listener_map(pids: set[int]) -> dict[int, int]:
    if not pids:
        return {}
    netstat = shutil.which("netstat.exe") or r"C:\Windows\System32\netstat.exe"
    proc = _run_hidden([netstat, "-ano", "-p", "tcp"])
    mapping: dict[int, int] = {}
    for line in _decode_process_output(proc).splitlines():
        fields = line.split()
        if len(fields) < 5 or fields[0].upper() != "TCP":
            continue
        if fields[3].upper() != "LISTENING":
            continue
        local, pid_text = fields[1], fields[4]
        if not local.startswith("127.0.0.1:"):
            continue
        try:
            port = int(local.rsplit(":", 1)[1])
            pid = int(pid_text)
        except ValueError:
            continue
        if pid in pids:
            mapping[port] = pid
    return mapping


def _powershell_listener_map(pids: set[int]) -> dict[int, int]:
    if not pids:
        return {}
    pid_list = ",".join(str(pid) for pid in sorted(pids))
    script = (
        "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false);"
        f"$p=@({pid_list});"
        "Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |"
        "Where-Object { $_.OwningProcess -in $p -and $_.LocalAddress -eq '127.0.0.1' } |"
        "ForEach-Object { @{port=$_.LocalPort; pid=$_.OwningProcess} } |"
        "ConvertTo-Json -Compress"
    )
    proc = _run_hidden(
        [_powershell_executable(), "-NoProfile", "-NonInteractive", "-Command", script],
        timeout=15,
    )
    raw = _decode_process_output(proc).strip()
    mapping: dict[int, int] = {}
    if not raw:
        return mapping
    try:
        data = json.loads(raw)
    except Exception:
        return mapping
    for item in _json_items(data):
        try:
            mapping[int(item["port"])] = int(item["pid"])
        except (KeyError, TypeError, ValueError):
            continue
    return mapping


def _opencode_config_dir() -> Path:
    override = os.environ.get("MRS_OPENCODE_CONFIG_DIR", "").strip()
    if override:
        return Path(override)
    return Path.home() / ".config" / "opencode"


def _read_mcp_bind_entries() -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    bind_dir = _opencode_config_dir() / "mcp-bind"
    try:
        paths = sorted(bind_dir.glob("*.json"))
    except Exception:
        return entries
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        try:
            port = int(data.get("port"))
        except (TypeError, ValueError):
            continue
        pid: Optional[int] = None
        try:
            pid = int(data.get("pid"))
        except (TypeError, ValueError):
            pass
        entries.append(
            {
                "dir": str(data.get("dir") or "").strip(),
                "dirKey": str(data.get("dirKey") or "").strip(),
                "port": port,
                "pid": pid,
                "updatedAt": data.get("updatedAt"),
            }
        )
    return entries


def _read_mrs_state_ports() -> set[int]:
    ports: set[int] = set()
    state_file = _opencode_config_dir() / "mrs-serve-state.json"
    try:
        if state_file.exists():
            state = json.loads(state_file.read_text(encoding="utf-8"))
            if state.get("mcpPort"):
                ports.add(int(state["mcpPort"]))
    except Exception:
        pass
    return ports


def _health_session() -> requests.Session:
    session = requests.Session()
    session.trust_env = False
    return session


def _is_mrs_mcp_port(port: int, timeout: float = 1.5) -> bool:
    try:
        with _health_session() as session:
            response = session.get(
                f"http://{LOCAL_HOST}:{port}/health", timeout=timeout
            )
            if response.status_code != 200:
                return False
            health = response.json()
    except Exception:
        return False
    tools = health.get("tools") or []
    return (
        health.get("protocol") == "mcp"
        and health.get("transport") == "sse"
        and "ide-get-root-type" in tools
    )


def _normalize_path_value(value: Any) -> str:
    s = str(value or "").strip().strip('"').strip("'")
    if not s:
        return ""
    try:
        return os.path.normcase(os.path.normpath(os.path.abspath(os.path.expanduser(s))))
    except Exception:
        return s.casefold()


def _candidate_endpoint_metadata(
    forced_ports: Optional[list[int]],
    proc_info: dict[str, Any],
    bind_entries: list[dict[str, Any]],
) -> dict[int, dict[str, Any]]:
    meta: dict[int, dict[str, Any]] = {}
    pids = proc_info.get("process_ids") or set()
    listeners = _netstat_listener_map(pids)
    if pids and not listeners:
        try:
            listeners = _powershell_listener_map(pids)
        except Exception:
            listeners = {}

    best_bind: dict[int, dict[str, Any]] = {}
    for entry in sorted(
        bind_entries, key=lambda item: str(item.get("updatedAt") or ""), reverse=True
    ):
        best_bind.setdefault(int(entry["port"]), entry)

    def add(port: int, pid: Optional[int] = None) -> dict[str, Any]:
        port = int(port)
        entry = meta.setdefault(
            port, {"pid": None, "bindDir": None, "bindPid": None}
        )
        if pid is not None and entry["pid"] is None:
            entry["pid"] = int(pid)
        return entry

    def attach_bind(entry: dict[str, Any], port: int) -> None:
        bind = best_bind.get(port)
        if not bind:
            return
        if bind.get("dir"):
            entry["bindDir"] = bind["dir"]
        bind_pid = bind.get("pid")
        if bind_pid is not None:
            entry["bindPid"] = int(bind_pid)
            if entry["pid"] is None and int(bind_pid) in pids:
                entry["pid"] = int(bind_pid)

    if forced_ports:
        for port in forced_ports:
            entry = add(port, listeners.get(port))
            attach_bind(entry, int(port))
        return meta

    for port, pid in listeners.items():
        add(port, pid)
    for port in _read_mrs_state_ports():
        add(port, listeners.get(port))
    for port in best_bind:
        add(port, listeners.get(port))
    for port, entry in meta.items():
        attach_bind(entry, port)
    return meta


def _validate_mrs_ports(ports: list[int]) -> list[int]:
    ordered = sorted({int(port) for port in ports})
    if not ordered:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(ordered))) as executor:
        checks = list(
            executor.map(
                lambda port: (port, _is_mrs_mcp_port(port, timeout=1.5)),
                ordered,
            )
        )
    return [port for port, ok in checks if ok]


def _parse_root_type_text(text: str) -> dict[str, Any]:
    kind = "unknown"
    names: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if "解决方案" in line:
            kind = "solution"
            match = re.search(r"包含以下工程\s*(.+)$", line)
            if match:
                names = [
                    item.strip()
                    for item in re.split(r"[,，、;；]", match.group(1))
                    if item.strip()
                ]
            break
        if "单工程" in line:
            kind = "project"
            match = re.search(r"单工程\s*(.+)$", line)
            if match:
                names = [match.group(1).strip()]
            break
        if "源码目录" in line:
            kind = "folder"
            break
    return {"rootKind": kind, "projectNames": names}


def _probe_mrs_endpoint(port: int, timeout: float = 8.0) -> dict[str, Any]:
    result: dict[str, Any] = {
        "port": port,
        "endpoint": f"http://{LOCAL_HOST}:{port}/sse",
        "rootTypeRaw": "",
        "rootKind": "unknown",
        "projectNames": [],
        "activeProjectPath": None,
        "error": None,
    }
    client: Optional[MrsSseClient] = None
    try:
        client = MrsSseClient(port, request_timeout=timeout)
        client.connect()
        client.initialize()
        try:
            root_result = client.call_tool("ide-get-root-type", {})
            root_text = _result_text(root_result).strip()
            result["rootTypeRaw"] = root_text
            result.update(_parse_root_type_text(root_text))
        except Exception as exc:
            result["error"] = f"ide-get-root-type failed: {exc}"
        try:
            project_result = client.call_tool("ide-get-projectToOperate", {})
            try:
                result["activeProjectPath"] = str(_parse_project_path(project_result))
            except Exception:
                raw = _result_text(project_result).strip()
                if raw:
                    result["projectQueryRaw"] = raw
                if result["error"] is None:
                    result["error"] = (
                        "unable to determine active project path: "
                        f"{raw[:200]!r}"
                    )
        except Exception as exc:
            if result["error"] is None:
                result["error"] = f"ide-get-projectToOperate failed: {exc}"
    except Exception as exc:
        result["error"] = f"connection failed: {exc}"
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
    return result


def _window_for_pid(
    pid: Optional[int], proc_info: dict[str, Any]
) -> tuple[Optional[int], Optional[str]]:
    if not pid:
        return None, None
    titles = proc_info.get("window_titles") or {}
    parents = proc_info.get("parents") or {}
    seen: set[int] = set()
    current = int(pid)
    while current and current not in seen:
        seen.add(current)
        title = titles.get(current)
        if title:
            return current, title
        current = int(parents.get(current) or 0)
    return None, None


def _uri_to_path(uri: str) -> Optional[Path]:
    try:
        parsed = urlparse(uri)
        if parsed.scheme and parsed.scheme.lower() != "file":
            return None
        raw = unquote(parsed.path or "")
        if raw.startswith("/") and len(raw) > 2 and raw[2] == ":":
            raw = raw[1:]
        if os.name == "nt":
            raw = raw.replace("/", "\\")
        return Path(raw) if raw else None
    except Exception:
        return None


def _mrs_workspace_storage_dir() -> Optional[Path]:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return None
    storage = Path(appdata) / "MounRiver Studio 3" / "User" / "workspaceStorage"
    return storage if storage.is_dir() else None


def _read_workspace_file(path: Path) -> Optional[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    root_dir = path.parent.parent if path.parent.name.lower() == ".mrs" else path.parent
    folders: list[str] = []
    for folder in data.get("folders") or []:
        if not isinstance(folder, dict):
            continue
        value = folder.get("path")
        if not isinstance(value, str) or not value.strip():
            continue
        p = Path(value)
        if not p.is_absolute():
            p = (root_dir / p).resolve()
        folders.append(str(p))
    settings = data.get("settings") if isinstance(data.get("settings"), dict) else {}
    return {
        "file": str(path),
        "rootDir": str(root_dir),
        "folders": folders,
        "workspaceType": settings.get("mrs.workspace.type"),
    }


def _read_mrs_workspaces() -> list[dict[str, Any]]:
    storage = _mrs_workspace_storage_dir()
    if not storage:
        return []
    workspaces: list[dict[str, Any]] = []
    try:
        entries = sorted(storage.iterdir())
    except Exception:
        return workspaces
    for entry in entries:
        workspace_json = entry / "workspace.json"
        if not workspace_json.is_file():
            continue
        try:
            data = json.loads(workspace_json.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        uri = data.get("workspace")
        if not isinstance(uri, str):
            continue
        path = _uri_to_path(uri)
        if path is None or not path.is_file():
            continue
        workspace = _read_workspace_file(path)
        if workspace:
            workspace["storageId"] = entry.name
            workspaces.append(workspace)
    return workspaces


def _workspaces_for_instance(
    instance: dict[str, Any], workspaces: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    kind = instance.get("rootKind")
    active = (
        _normalize_path_value(instance.get("activeProjectPath"))
        if instance.get("activeProjectPath")
        else ""
    )
    bind = (
        _normalize_path_value(instance.get("bindDir"))
        if instance.get("bindDir")
        else ""
    )
    matched: list[dict[str, Any]] = []
    for workspace in workspaces:
        roots = [
            _normalize_path_value(value)
            for value in ([workspace.get("rootDir")] + list(workspace.get("folders") or []))
            if value
        ]
        roots = [value for value in roots if value]
        if not roots:
            continue
        hit = False
        if kind == "solution":
            for candidate in (bind, active):
                if candidate and any(
                    candidate == root or candidate.startswith(root + os.sep)
                    for root in roots
                ):
                    hit = True
                    break
        else:
            for candidate in (active, bind):
                if candidate and any(candidate == root for root in roots):
                    hit = True
                    break
        if hit:
            matched.append(workspace)
    return matched


def _find_wvproj_files(
    roots: list[str], max_depth: int
) -> tuple[list[Path], bool]:
    found: dict[str, Path] = {}
    limit_hit = False
    for root in roots:
        root_path = Path(root)
        if not root_path.is_dir():
            continue
        base_parts = len(root_path.parts)
        try:
            walker = os.walk(root_path, topdown=True, followlinks=False)
            for dirpath, dirnames, filenames in walker:
                current = Path(dirpath)
                depth = len(current.parts) - base_parts
                if depth >= max_depth:
                    dirnames[:] = []
                else:
                    dirnames[:] = [
                        name
                        for name in dirnames
                        if name.lower() not in MRS_SCAN_SKIP_DIRS
                        and not (current / name).is_symlink()
                    ]
                for filename in filenames:
                    if not filename.lower().endswith(".wvproj"):
                        continue
                    path = current / filename
                    try:
                        key = _normalize_path_value(path)
                    except Exception:
                        key = str(path).casefold()
                    if key not in found:
                        found[key] = path
                        if len(found) >= MRS_SCAN_LIMIT:
                            limit_hit = True
                            break
                if limit_hit:
                    break
        except Exception:
            continue
        if limit_hit:
            break
    return sorted(found.values(), key=lambda p: str(p).casefold()), limit_hit


def _project_name_for_dir(
    project_dir: Path, wvproj_path: Optional[Path] = None
) -> str:
    project_file = project_dir / ".project"
    try:
        if project_file.is_file():
            text = project_file.read_text(encoding="utf-8", errors="replace")
            match = re.search(r"<name>(.*?)</name>", text, re.S)
            if match:
                name = html.unescape(match.group(1)).strip()
                if name:
                    return name
    except Exception:
        pass
    if wvproj_path is not None:
        return wvproj_path.stem
    return project_dir.name


def discover_mrs_instances(
    forced_ports: Optional[list[int]] = None,
    roots: Optional[list[str]] = None,
    max_depth: int = 3,
) -> dict[str, Any]:
    """Discover MRS windows/endpoints and map .wvproj projects to them."""
    warnings: list[str] = []
    try:
        depth = int(max_depth)
    except (TypeError, ValueError):
        depth = 3
    depth = max(0, min(depth, 6))

    proc_info = _mrs_process_info()
    bind_entries = _read_mcp_bind_entries()
    workspaces = _read_mrs_workspaces()
    candidates = _candidate_endpoint_metadata(forced_ports, proc_info, bind_entries)
    valid_ports = _validate_mrs_ports(list(candidates.keys()))
    if not valid_ports:
        warnings.append(
            "No live MRS mrs-ide-tools SSE endpoint was found; start MRS with a project open."
        )

    probes: dict[int, dict[str, Any]] = {}
    if valid_ports:
        with ThreadPoolExecutor(max_workers=min(8, len(valid_ports))) as executor:
            for probe in executor.map(_probe_mrs_endpoint, valid_ports):
                probes[int(probe["port"])] = probe

    instances: list[dict[str, Any]] = []
    instance_workspaces: dict[int, list[dict[str, Any]]] = {}
    pids = proc_info.get("process_ids") or set()
    for port in valid_ports:
        probe = probes.get(port) or {
            "port": port,
            "endpoint": f"http://{LOCAL_HOST}:{port}/sse",
            "rootTypeRaw": "",
            "rootKind": "unknown",
            "projectNames": [],
            "activeProjectPath": None,
            "error": "no probe result",
        }
        candidate = candidates.get(port) or {}
        pid = candidate.get("pid")
        if pid is None and candidate.get("bindPid") in pids:
            pid = candidate.get("bindPid")
        window_pid, window_title = _window_for_pid(pid, proc_info)
        instance = {
            "instanceId": f"mrs-{port}",
            "port": port,
            "endpoint": probe.get("endpoint") or f"http://{LOCAL_HOST}:{port}/sse",
            "pid": pid,
            "windowPid": window_pid,
            "windowTitle": window_title,
            "bindDir": candidate.get("bindDir"),
            "rootKind": probe.get("rootKind", "unknown"),
            "rootTypeRaw": probe.get("rootTypeRaw", ""),
            "projectNames": list(probe.get("projectNames") or []),
            "activeProjectPath": probe.get("activeProjectPath"),
            "activeWvproj": None,
            "workspaceFiles": [],
            "mappedProjects": [],
            "error": probe.get("error"),
        }
        if instance["error"]:
            warnings.append(
                f"{instance['instanceId']} ({instance['endpoint']}): {instance['error']}"
            )
        instances.append(instance)
        matched = _workspaces_for_instance(instance, workspaces)
        instance_workspaces[port] = matched
        instance["workspaceFiles"] = sorted({ws["file"] for ws in matched})

    scan_roots: list[str] = []

    def add_root(value: Any) -> None:
        raw = str(value or "").strip().strip('"').strip("'")
        if not raw:
            return
        try:
            path = Path(os.path.expanduser(raw))
        except Exception:
            return
        if path.is_dir():
            scan_roots.append(str(path))

    for instance in instances:
        add_root(instance.get("activeProjectPath"))
        add_root(instance.get("bindDir"))
        for workspace in instance_workspaces.get(instance["port"], []):
            add_root(workspace.get("rootDir"))
            for folder in workspace.get("folders") or []:
                add_root(folder)
    for workspace in workspaces:
        add_root(workspace.get("rootDir"))
        for folder in workspace.get("folders") or []:
            add_root(folder)
    default_projects = Path.home() / "mounriver-studio-projects"
    if default_projects.is_dir():
        add_root(str(default_projects))
    for root in roots or []:
        raw = str(root or "").strip().strip('"').strip("'")
        if not raw:
            continue
        path = Path(os.path.expanduser(raw))
        if path.is_dir():
            add_root(str(path))
        else:
            warnings.append(
                f"Scan root does not exist or is not a directory: {raw}"
            )

    seen_roots: set[str] = set()
    search_roots: list[str] = []
    for root in scan_roots:
        key = _normalize_path_value(root)
        if key in seen_roots:
            continue
        seen_roots.add(key)
        search_roots.append(root)

    wvproj_paths, limit_hit = _find_wvproj_files(search_roots, depth)
    if limit_hit:
        warnings.append(
            f".wvproj scan reached the limit of {MRS_SCAN_LIMIT} files; "
            "refine roots or maxDepth."
        )

    projects: dict[str, dict[str, Any]] = {}

    def project_for(
        directory: Any, wvproj_path: Optional[Path] = None
    ) -> dict[str, Any]:
        path = Path(directory)
        key = _normalize_path_value(path)
        record = projects.get(key)
        if record is None:
            record = {
                "projectName": _project_name_for_dir(path, wvproj_path),
                "projectDir": str(path),
                "wvproj": None,
                "wvprojFiles": [],
            }
            projects[key] = record
        if wvproj_path is not None:
            value = str(wvproj_path)
            if value not in record["wvprojFiles"]:
                record["wvprojFiles"].append(value)
            if record["wvproj"] is None:
                record["wvproj"] = value
        return record

    for wvproj in wvproj_paths:
        project_for(wvproj.parent, wvproj)
    for instance in instances:
        if instance.get("activeProjectPath"):
            project_for(instance["activeProjectPath"])

    mappings: list[dict[str, Any]] = []
    mapped_keys: set[tuple[Any, ...]] = set()
    project_ports: dict[str, int] = {}
    instance_mapped_names: dict[int, list[str]] = {}

    def add_mapping(
        instance: dict[str, Any],
        record: Optional[dict[str, Any]] = None,
        *,
        project_name: Optional[str] = None,
        active: bool = False,
        source: str = "",
    ) -> None:
        port = int(instance["port"])
        name = (
            project_name
            or (record.get("projectName") if record else None)
            or (Path(record["projectDir"]).name if record and record.get("projectDir") else None)
        )
        project_dir = record.get("projectDir") if record else None
        wvproj = record.get("wvproj") if record else None
        if not name and not project_dir:
            return
        if project_dir:
            norm_dir = _normalize_path_value(project_dir)
            existing_port = project_ports.get(norm_dir)
            if existing_port is not None and existing_port != port:
                if active:
                    warnings.append(
                        f"Project '{name}' ({project_dir}) is active in multiple MRS "
                        f"instances (mrs-{existing_port} and mrs-{port})."
                    )
                else:
                    warnings.append(
                        f"Project '{name}' ({project_dir}) matches multiple MRS instances; "
                        f"kept on mrs-{existing_port}, skipped mrs-{port}."
                    )
                    return
            key: tuple[Any, ...] = (port, norm_dir)
        else:
            key = (port, "name:" + str(name).casefold())
        if key in mapped_keys:
            return
        mapped_keys.add(key)
        if project_dir:
            project_ports.setdefault(_normalize_path_value(project_dir), port)
        mappings.append(
            {
                "projectName": name,
                "projectDir": project_dir,
                "wvproj": wvproj,
                "wvprojFiles": list(record.get("wvprojFiles") or []) if record else [],
                "active": active,
                "instanceId": instance["instanceId"],
                "port": port,
                "endpoint": instance["endpoint"],
                "windowTitle": instance.get("windowTitle"),
                "rootKind": instance.get("rootKind"),
                "source": source,
                "target": instance["instanceId"],
            }
        )
        instance_mapped_names.setdefault(port, []).append(
            name or (Path(project_dir).name if project_dir else "")
        )

    # 1) Active project per MRS instance is authoritative.
    for instance in instances:
        active_path = instance.get("activeProjectPath")
        if active_path:
            record = project_for(active_path)
            instance["activeWvproj"] = record.get("wvproj")
            add_mapping(instance, record, active=True, source="active-project")
            continue
        bind_dir = instance.get("bindDir")
        candidates_under_bind: list[dict[str, Any]] = []
        if bind_dir:
            bind_norm = _normalize_path_value(bind_dir)
            for record in projects.values():
                rec_norm = _normalize_path_value(record["projectDir"])
                if rec_norm == bind_norm or rec_norm.startswith(bind_norm + os.sep):
                    candidates_under_bind.append(record)
        if candidates_under_bind:
            for record in candidates_under_bind:
                add_mapping(instance, record, active=True, source="bind-dir")
            instance["activeWvproj"] = candidates_under_bind[0].get("wvproj")
        elif bind_dir:
            record = project_for(bind_dir)
            instance["activeWvproj"] = record.get("wvproj")
            add_mapping(instance, record, active=True, source="bind-dir")
        elif instance.get("projectNames"):
            for name in instance["projectNames"]:
                add_mapping(
                    instance, None, project_name=name, active=True, source="root-type"
                )

    # 2) Solution windows: map sibling projects identified via bind/workspace data.
    for instance in instances:
        if instance.get("rootKind") != "solution":
            continue
        hint_norms: list[str] = []
        if instance.get("bindDir"):
            hint_norms.append(_normalize_path_value(instance["bindDir"]))
        for workspace in instance_workspaces.get(instance["port"], []):
            for value in [workspace.get("rootDir")] + list(workspace.get("folders") or []):
                if value:
                    hint_norms.append(_normalize_path_value(value))
        hint_norms = [value for value in hint_norms if value]
        for record in projects.values():
            rec_norm = _normalize_path_value(record["projectDir"])
            if any(
                rec_norm == hint or rec_norm.startswith(hint + os.sep)
                for hint in hint_norms
            ):
                add_mapping(instance, record, source="solution-workspace")
        for name in instance.get("projectNames") or []:
            matches = [
                record
                for record in projects.values()
                if str(record.get("projectName") or "").casefold()
                == str(name).casefold()
            ]
            if hint_norms and matches:
                preferred = [
                    record
                    for record in matches
                    if any(
                        _normalize_path_value(record["projectDir"]) == hint
                        or _normalize_path_value(record["projectDir"]).startswith(hint + os.sep)
                        for hint in hint_norms
                    )
                ]
                if preferred:
                    matches = preferred
            if len(matches) > 1:
                matches = sorted(matches, key=lambda rec: rec["projectDir"])[:1]
                warnings.append(
                    f"Multiple projects named '{name}' were found; mapping one to "
                    f"{instance['instanceId']}. Use project paths for precision."
                )
            if matches:
                for record in matches:
                    add_mapping(instance, record, source="solution-name")
            else:
                add_mapping(
                    instance, None, project_name=name, source="solution-name"
                )

    mapped_dirs = set(project_ports.keys())
    unmapped_projects: list[dict[str, Any]] = []
    for key, record in sorted(
        projects.items(),
        key=lambda item: (
            str(item[1].get("projectName") or "").casefold(),
            str(item[1].get("projectDir") or "").casefold(),
        ),
    ):
        if key in mapped_dirs:
            continue
        unmapped_projects.append(
            {
                "projectName": record.get("projectName"),
                "projectDir": record.get("projectDir"),
                "wvproj": record.get("wvproj"),
                "wvprojFiles": list(record.get("wvprojFiles") or []),
            }
        )

    for instance in instances:
        instance["mappedProjects"] = sorted(
            set(instance_mapped_names.get(instance["port"], []))
        )

    return {
        "generatedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "serverVersion": SERVER_VERSION,
        "instances": instances,
        "mappings": mappings,
        "unmappedProjects": unmapped_projects,
        "searchRoots": search_roots,
        "maxDepth": depth,
        "warnings": warnings,
    }


class MrsSseClient:
    """One initialized MCP session over MRS's legacy HTTP+SSE transport."""

    def __init__(
        self,
        port: int,
        *,
        host: str = LOCAL_HOST,
        request_timeout: float = DEFAULT_REQUEST_TIMEOUT,
    ):
        self.port = port
        self.host = host
        self.base = f"http://{host}:{port}"
        self.request_timeout = request_timeout
        self.sse_session = requests.Session()
        self.sse_session.trust_env = False
        self.http = requests.Session()
        self.http.trust_env = False
        self.sse = None
        self.message_url: Optional[str] = None
        self.server_info: Optional[dict] = None
        self.initialized = False
        self.connected = False
        self._closed = False
        self._error: Optional[str] = None
        self._responses: dict[Any, dict] = {}
        self._condition = threading.Condition()
        self._endpoint_ready = threading.Event()
        self._reader: Optional[threading.Thread] = None
        self._next_id = 0

    # ---------- connection ----------
    def connect(self) -> "MrsSseClient":
        self.sse = self.sse_session.get(
            self.base + "/sse",
            stream=True,
            headers={"Accept": "text/event-stream"},
            timeout=(5, None),
        )
        self.sse.raise_for_status()
        self._reader = threading.Thread(
            target=self._read_sse, name="mrs-sse-reader", daemon=True
        )
        self._reader.start()
        if not self._endpoint_ready.wait(15):
            raise TransportError("timed out waiting for the MRS SSE endpoint event")
        if self._error:
            raise TransportError(self._error)
        if not self.message_url:
            raise TransportError("MRS SSE stream did not provide a message endpoint")
        self.connected = True
        return self

    def _set_error(self, message: str) -> None:
        with self._condition:
            if self._error is None and not self._closed:
                self._error = message
                log(message)
            self._condition.notify_all()
        self._endpoint_ready.set()

    def _read_sse(self) -> None:
        event: Optional[str] = None
        data: list[str] = []
        try:
            for raw in self.sse.iter_lines(decode_unicode=False):
                if self._closed:
                    break
                if raw is None:
                    continue
                line = raw.decode("utf-8", errors="replace")
                if line == "":
                    self._dispatch(event, "".join(data))
                    event = None
                    data = []
                elif line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].lstrip())
        except Exception as exc:
            if not self._closed:
                self._set_error(f"SSE stream error: {exc!r}")
        finally:
            if not self._closed:
                self._set_error("SSE stream closed")

    def _dispatch(self, event: Optional[str], data: str) -> None:
        if not data:
            return
        if event == "endpoint":
            endpoint = data.strip()
            if endpoint.startswith("/"):
                endpoint = self.base + endpoint
            parsed = urlparse(endpoint)
            if (
                parsed.scheme not in ("http", "https")
                or parsed.hostname not in ("127.0.0.1", "localhost", "::1")
                or parsed.port not in (self.port, None)
            ):
                self._set_error(f"refusing non-loopback MRS message endpoint: {endpoint}")
                return
            self.message_url = endpoint
            self._endpoint_ready.set()
        elif event == "message":
            try:
                message = json.loads(data)
            except json.JSONDecodeError:
                return
            if not isinstance(message, dict):
                return
            request_id = message.get("id")
            if request_id is not None:
                with self._condition:
                    self._responses[request_id] = message
                    self._condition.notify_all()

    # ---------- JSON-RPC over SSE ----------
    def _post(self, payload: dict) -> requests.Response:
        if self._closed or self._error or not self.message_url:
            raise TransportError(self._error or "MRS SSE transport is not connected")
        try:
            response = self.http.post(
                self.message_url,
                json=payload,
                headers={"Content-Type": "application/json"},
                timeout=self.request_timeout,
            )
        except requests.RequestException as exc:
            raise TransportError(f"POST to MRS failed: {exc}") from exc
        if response.status_code >= 400:
            raise TransportError(
                f"MRS MCP endpoint returned HTTP {response.status_code}: "
                f"{response.text[:200]}"
            )
        return response

    def request(self, method: str, params: Optional[dict] = None,
                timeout: Optional[float] = None) -> dict:
        timeout = self.request_timeout if timeout is None else timeout
        with self._condition:
            if self._error:
                raise TransportError(self._error)
            self._next_id += 1
            request_id = self._next_id
        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
        }
        if params is not None:
            payload["params"] = params
        response = self._post(payload)

        direct = None
        if response.status_code == 200 and response.text.strip() not in ("", "{}"):
            try:
                body = response.json()
            except ValueError:
                body = None
            if isinstance(body, dict) and body.get("id") == request_id:
                direct = body

        if direct is None:
            deadline = time.monotonic() + timeout
            with self._condition:
                while request_id not in self._responses:
                    if self._error:
                        raise TransportError(self._error)
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise RequestTimeout(
                            f"timed out waiting for MRS response to {method}"
                        )
                    self._condition.wait(min(remaining, 0.25))
                direct = self._responses.pop(request_id)

        if "error" in direct:
            raise RemoteMcpError(direct["error"])
        result = direct.get("result")
        if result is None:
            result = {}
        return result

    def notify(self, method: str, params: Optional[dict] = None) -> None:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        self._post(payload)

    def initialize(self) -> None:
        if self.initialized:
            return
        result = self.request(
            "initialize",
            {
                "protocolVersion": MRS_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        )
        self.server_info = result.get("serverInfo")
        self.notify("notifications/initialized")
        self.initialized = True

    def list_tools(self) -> dict:
        return self.request("tools/list", {})

    def call_tool(self, name: str, arguments: dict) -> dict:
        return self.request(
            "tools/call", {"name": name, "arguments": arguments}
        )

    # ---------- lifecycle ----------
    @property
    def is_alive(self) -> bool:
        return (
            self.connected
            and not self._closed
            and self._error is None
            and self._reader is not None
            and self._reader.is_alive()
        )

    def close(self) -> None:
        self._closed = True
        self.connected = False
        try:
            sock = self.sse.raw._fp.fp.raw._sock  # type: ignore[union-attr]
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        except Exception:
            pass
        try:
            if self.sse is not None:
                self.sse.close()
        except Exception:
            pass
        for session in (self.sse_session, self.http):
            try:
                session.close()
            except Exception:
                pass
        with self._condition:
            self._condition.notify_all()


def _tool_error(message: str) -> dict:
    return {
        "content": [{"type": "text", "text": message}],
        "isError": True,
    }


def _result_text(result: dict) -> str:
    parts: list[str] = []
    for item in result.get("content") or []:
        if isinstance(item, dict) and item.get("type") == "text":
            text = item.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "\n".join(parts)


def _with_deprecation_warning(result: dict) -> dict:
    """Prefix all text content with the deprecated-tool warning."""
    content = []
    for item in result.get("content") or []:
        if isinstance(item, dict) and item.get("type") == "text":
            item = dict(item)
            text = str(item.get("text") or "")
            if not text.startswith("DEPRECATION WARNING:"):
                item["text"] = f"DEPRECATION WARNING: {SILENT_BUILD_DEPRECATION}\n{text}"
        content.append(item)
    updated = dict(result)
    updated["content"] = content
    return updated


def _parse_project_path(result: dict) -> Path:
    if result.get("isError"):
        raise SilentBuildError(
            "cannot determine the active MRS project: "
            f"{_result_text(result) or 'unknown error'}"
        )
    text = _result_text(result).strip()
    candidates: list[str] = []
    if text:
        candidates.append(text)
    for line in text.splitlines():
        line = line.strip()
        if line and line not in candidates:
            candidates.append(line)
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            for key in ("path", "projectPath", "project"):
                value = parsed.get(key)
                if isinstance(value, str) and value.strip():
                    candidates.append(value.strip())
    except Exception:
        pass
    for raw in candidates:
        value = raw.strip().strip('"').strip("'")
        if not value:
            continue
        try:
            path = Path(value)
        except Exception:
            continue
        if path.is_dir():
            return path.resolve()
    raise SilentBuildError(
        f"active MRS project path is not a usable directory: {text!r}"
    )


def _merge_tool_list(result: dict) -> dict:
    tools: list[Any] = []
    for raw_tool in result.get("tools") or []:
        if not isinstance(raw_tool, dict):
            tools.append(raw_tool)
            continue
        tool = dict(raw_tool)
        schema = tool.get("inputSchema")
        if not isinstance(schema, dict):
            schema = {"type": "object", "properties": {}}
        else:
            schema = dict(schema)
        if not isinstance(schema.get("properties"), dict):
            schema["properties"] = {}
        else:
            schema["properties"] = dict(schema["properties"])
        schema["properties"].setdefault(TARGET_PROP, TARGET_SCHEMA_PROP)
        schema.setdefault("type", "object")
        tool["inputSchema"] = schema
        tools.append(tool)
    existing_names = {
        tool.get("name") for tool in tools if isinstance(tool, dict)
    }
    if MRS_DISCOVER_TOOL not in existing_names:
        tools.append(MRS_DISCOVER_TOOL_DEF)
    if SILENT_BUILD_TOOL not in existing_names:
        tools.append(SILENT_BUILD_TOOL_DEF)
    merged = dict(result)
    merged["tools"] = tools
    return merged


class TargetError(BridgeError):
    """A tool call could not be uniquely routed to one MRS instance."""


class MRSBridge:
    """Discovers MRS windows and routes MCP calls to the selected instance."""

    DISCOVERY_TTL = 20.0

    def __init__(self, forced_ports: Optional[list[int]] = None):
        self.forced_ports = (
            [int(port) for port in forced_ports] if forced_ports else None
        )
        self._clients: dict[int, MrsSseClient] = {}
        self._clients_lock = threading.Lock()
        self._connect_locks: dict[int, threading.Lock] = {}
        self._operation_locks: dict[int, threading.Lock] = {}
        self._discovery_lock = threading.Lock()
        self._discovery: dict[str, Any] = {
            "instances": [],
            "mappings": [],
            "unmappedProjects": [],
        }
        self._discovery_at = 0.0
        self._extra_roots: list[str] = []
        self._scan_max_depth = 3
        self._task_ports: dict[str, tuple[int, float]] = {}
        self._task_ports_lock = threading.Lock()
        self._tasks: dict[str, dict[str, Any]] = {}
        self._tasks_lock = threading.Lock()
        self._build_lock = threading.Lock()

    # ---------- clients ----------
    def _get_connect_lock(self, port: int) -> threading.Lock:
        with self._clients_lock:
            return self._connect_locks.setdefault(port, threading.Lock())

    def _get_operation_lock(self, port: int) -> threading.Lock:
        with self._clients_lock:
            return self._operation_locks.setdefault(port, threading.Lock())

    def _close_client(self, port: int) -> None:
        with self._clients_lock:
            client = self._clients.pop(port, None)
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def close_all(self) -> None:
        with self._clients_lock:
            clients = list(self._clients.values())
            self._clients.clear()
        for client in clients:
            try:
                client.close()
            except Exception:
                pass

    def _get_client(self, port: int) -> MrsSseClient:
        with self._clients_lock:
            client = self._clients.get(port)
            if client is not None and client.is_alive:
                return client
        connect_lock = self._get_connect_lock(port)
        with connect_lock:
            with self._clients_lock:
                client = self._clients.get(port)
                if client is not None and client.is_alive:
                    return client
            client = MrsSseClient(port)
            try:
                client.connect()
                client.initialize()
            except Exception:
                client.close()
                raise
            with self._clients_lock:
                old = self._clients.get(port)
                self._clients[port] = client
            if old is not None:
                try:
                    old.close()
                except Exception:
                    pass
            info = client.server_info or {}
            log(
                "connected to MRS IDE tools at "
                f"http://{LOCAL_HOST}:{port} "
                f"(server={info.get('name', '?')}, version={info.get('version', '?')})"
            )
            return client

    def _call_port(self, port: int, name: str, arguments: dict) -> dict:
        op_lock = self._get_operation_lock(port)
        with op_lock:
            try:
                client = self._get_client(port)
            except (BridgeError, requests.RequestException, OSError) as exc:
                self._close_client(port)
                return _tool_error(
                    f"Unable to connect to MRS instance mrs-{port} "
                    f"(SSE port {port}): {exc}"
                )
            try:
                result = client.call_tool(name, arguments)
            except (BridgeError, requests.RequestException) as exc:
                self._close_client(port)
                return _tool_error(
                    f"MRS IDE tool '{name}' failed on instance mrs-{port}: {exc}"
                )
        self._record_task_ids(port, result)
        return result

    def _list_tools_from_instance(self, port: int) -> dict:
        op_lock = self._get_operation_lock(port)
        with op_lock:
            try:
                client = self._get_client(port)
                return client.list_tools()
            except Exception:
                self._close_client(port)
                raise

    # ---------- task tracking ----------
    def _record_task_ids(self, port: int, result: dict) -> None:
        text = _result_text(result)
        if not text:
            return
        ids = set(MRS_TASK_ID_RE.findall(text))
        if not ids:
            return
        now = time.time()
        with self._task_ports_lock:
            for task_id in ids:
                self._task_ports[task_id] = (int(port), now)
            if len(self._task_ports) > 2000:
                for task_id, (_, timestamp) in list(self._task_ports.items()):
                    if now - timestamp > 12 * 3600:
                        self._task_ports.pop(task_id, None)
                if len(self._task_ports) > 2000:
                    excess = len(self._task_ports) - 2000
                    for task_id in list(self._task_ports)[:excess]:
                        self._task_ports.pop(task_id, None)

    def _mapped_task_port(self, task_id: Optional[str]) -> Optional[int]:
        if not task_id:
            return None
        with self._task_ports_lock:
            entry = self._task_ports.get(task_id)
        if not entry:
            return None
        return int(entry[0])

    # ---------- discovery ----------
    def _run_discovery(
        self,
        *,
        force: bool,
        roots: Optional[list[str]] = None,
        max_depth: int = 3,
    ) -> dict[str, Any]:
        with self._discovery_lock:
            if (
                not force
                and self._discovery_at
                and time.time() - self._discovery_at < self.DISCOVERY_TTL
            ):
                return self._discovery
            scan_roots = self._extra_roots if roots is None else roots
            depth = self._scan_max_depth if roots is None else max_depth
            result = discover_mrs_instances(
                forced_ports=self.forced_ports,
                roots=scan_roots,
                max_depth=depth,
            )
            self._discovery = result
            self._discovery_at = time.time()
            if roots is not None:
                self._extra_roots = list(roots)
                self._scan_max_depth = max_depth
            log(
                "discovery: "
                f"{len(result.get('instances') or [])} MRS instance(s), "
                f"{len(result.get('mappings') or [])} mapping(s), "
                f"{len(result.get('unmappedProjects') or [])} unmapped project(s)"
            )
            return result

    def _ensure_discovery(self) -> dict[str, Any]:
        return self._run_discovery(force=False)

    def _refresh_discovery(self) -> dict[str, Any]:
        return self._run_discovery(force=True)

    def _discover_tool(self, arguments: dict) -> dict:
        roots_raw = arguments.get("roots") if isinstance(arguments, dict) else None
        roots: Optional[list[str]] = None
        if roots_raw is not None:
            if isinstance(roots_raw, str):
                roots = [roots_raw]
            elif isinstance(roots_raw, list):
                roots = [
                    str(item)
                    for item in roots_raw
                    if isinstance(item, (str, Path))
                ]
            else:
                return _tool_error(
                    "mrs-discover: 'roots' must be an array of directory paths."
                )
        max_depth = 3
        if arguments.get("maxDepth") is not None:
            try:
                max_depth = int(arguments["maxDepth"])
            except (TypeError, ValueError):
                return _tool_error(
                    "mrs-discover: 'maxDepth' must be an integer between 0 and 6."
                )
        if not 0 <= max_depth <= 6:
            return _tool_error(
                "mrs-discover: 'maxDepth' must be between 0 and 6."
            )
        try:
            result = self._run_discovery(
                force=True,
                roots=roots if roots is not None else [],
                max_depth=max_depth,
            )
        except Exception as exc:
            return _tool_error(f"mrs-discover failed: {exc}")
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(result, ensure_ascii=False, indent=2),
                }
            ],
            "isError": False,
        }

    def _target_help(self, discovery: dict[str, Any]) -> str:
        lines = [
            "Available MRS instances (use one as mrsTarget):",
        ]
        for instance in discovery.get("instances") or []:
            line = (
                f"- {instance.get('instanceId')} "
                f"port={instance.get('port')} SSE={instance.get('endpoint')}"
            )
            if instance.get("windowTitle"):
                line += f" window='{instance.get('windowTitle')}'"
            if instance.get("activeProjectPath"):
                line += f" activeProject={instance.get('activeProjectPath')}"
            if instance.get("activeWvproj"):
                line += f" wvproj={instance.get('activeWvproj')}"
            lines.append(line)
        mappings = discovery.get("mappings") or []
        for mapping in mappings:
            if mapping.get("projectDir"):
                lines.append(
                    "  mapping: "
                    f"{mapping.get('projectName')} -> "
                    f"{mapping.get('wvproj') or mapping.get('projectDir')} -> "
                    f"{mapping.get('instanceId')} ({mapping.get('endpoint')})"
                )
        lines.append(
            "Call mrs-discover (optionally with roots) to refresh the mapping."
        )
        return "\n".join(lines)

    def _target_looks_like_path(self, raw: str) -> bool:
        if "/" in raw or "\\" in raw or raw.lower().endswith(".wvproj"):
            return True
        try:
            return Path(raw).exists()
        except Exception:
            return False

    def _find_target_port(
        self, discovery: dict[str, Any], target: Any
    ) -> Optional[int]:
        raw = str(target or "").strip()
        if not raw:
            return None
        low = raw.casefold()
        instances = discovery.get("instances") or []
        title_matches: set[int] = set()
        for instance in instances:
            port = instance.get("port")
            if port is None:
                continue
            endpoints = {
                str(instance.get("instanceId") or "").casefold(),
                str(port),
                str(instance.get("endpoint") or "").casefold(),
                str(instance.get("endpoint") or "").rstrip("/").casefold(),
            }
            if low in endpoints:
                return int(port)
            title = instance.get("windowTitle")
            if title and raw.casefold() == str(title).casefold():
                title_matches.add(int(port))
        if len(title_matches) == 1:
            return next(iter(title_matches))
        if len(title_matches) > 1:
            raise TargetError(
                f"mrsTarget '{target}' matches multiple MRS window titles: "
                + ", ".join(f"mrs-{port}" for port in sorted(title_matches))
                + ". Pass an instanceId/port or a project path instead.\n"
                + self._target_help(discovery)
            )
        if self._target_looks_like_path(raw):
            target_norm = _normalize_path_value(raw)
            best_len = -1
            best_ports: set[int] = set()

            def consider(port: int, length: int) -> None:
                nonlocal best_len, best_ports
                if length > best_len:
                    best_len = length
                    best_ports = {port}
                elif length == best_len:
                    best_ports.add(port)

            for mapping in discovery.get("mappings") or []:
                port = mapping.get("port")
                if port is None:
                    continue
                project_dir = mapping.get("projectDir")
                if project_dir:
                    dir_norm = _normalize_path_value(project_dir)
                    if target_norm == dir_norm or target_norm.startswith(
                        dir_norm + os.sep
                    ):
                        consider(int(port), len(dir_norm))
                wvproj = mapping.get("wvproj")
                if wvproj:
                    wv_norm = _normalize_path_value(wvproj)
                    if target_norm == wv_norm:
                        consider(int(port), len(wv_norm))
            for instance in instances:
                port = instance.get("port")
                if port is None:
                    continue
                for value in (
                    instance.get("activeProjectPath"),
                    instance.get("bindDir"),
                ):
                    if not value:
                        continue
                    norm = _normalize_path_value(value)
                    if target_norm == norm or target_norm.startswith(norm + os.sep):
                        consider(int(port), len(norm))
            if len(best_ports) == 1:
                return next(iter(best_ports))
            if len(best_ports) > 1:
                raise TargetError(
                    f"mrsTarget '{target}' matches multiple MRS instances: "
                    + ", ".join(f"mrs-{port}" for port in sorted(best_ports))
                    + ". Pass an instanceId/port or a more specific project path.\n"
                    + self._target_help(discovery)
                )
        name_matches: set[int] = set()
        for mapping in discovery.get("mappings") or []:
            port = mapping.get("port")
            if port is None:
                continue
            name = mapping.get("projectName")
            if name and raw.casefold() == str(name).casefold():
                name_matches.add(int(port))
        if len(name_matches) == 1:
            return next(iter(name_matches))
        if len(name_matches) > 1:
            raise TargetError(
                f"mrsTarget '{target}' is ambiguous; it matches multiple MRS "
                "instances: "
                + ", ".join(f"mrs-{port}" for port in sorted(name_matches))
                + ". Pass an instanceId/port or a specific project directory/.wvproj path.\n"
                + self._target_help(discovery)
            )
        return None

    def _infer_port_from_arguments(
        self, discovery: dict[str, Any], arguments: dict
    ) -> Optional[int]:
        if not isinstance(arguments, dict):
            return None
        project_name = arguments.get("projectName")
        if isinstance(project_name, str) and project_name.strip():
            wanted = project_name.strip().casefold()
            ports = {
                int(mapping["port"])
                for mapping in discovery.get("mappings") or []
                if mapping.get("port") is not None
                and str(mapping.get("projectName") or "").casefold() == wanted
            }
            if len(ports) == 1:
                return next(iter(ports))
            if len(ports) > 1:
                raise TargetError(
                    f"Project name '{project_name}' is mapped to multiple MRS "
                    "instances: "
                    + ", ".join(f"mrs-{port}" for port in sorted(ports))
                    + ". Pass mrsTarget with an instanceId or project path."
                )
        best_len = -1
        best_ports: set[int] = set()

        def consider(port: int, length: int) -> None:
            nonlocal best_len, best_ports
            if length > best_len:
                best_len = length
                best_ports = {port}
            elif length == best_len:
                best_ports.add(port)

        for key, value in arguments.items():
            if key == TARGET_PROP or not isinstance(value, str):
                continue
            raw = value.strip().strip('"').strip("'")
            if not raw or not self._target_looks_like_path(raw):
                continue
            norm = _normalize_path_value(raw)
            for mapping in discovery.get("mappings") or []:
                port = mapping.get("port")
                if port is None:
                    continue
                project_dir = mapping.get("projectDir")
                if project_dir:
                    dir_norm = _normalize_path_value(project_dir)
                    if norm == dir_norm or norm.startswith(dir_norm + os.sep):
                        consider(int(port), len(dir_norm))
                wvproj = mapping.get("wvproj")
                if wvproj:
                    wvproj_norm = _normalize_path_value(wvproj)
                    if norm == wvproj_norm:
                        consider(int(port), len(wvproj_norm))
            for instance in discovery.get("instances") or []:
                port = instance.get("port")
                if port is None:
                    continue
                for value2 in (
                    instance.get("activeProjectPath"),
                    instance.get("bindDir"),
                ):
                    if not value2:
                        continue
                    norm2 = _normalize_path_value(value2)
                    if norm == norm2 or norm.startswith(norm2 + os.sep):
                        consider(int(port), len(norm2))
        if len(best_ports) == 1:
            return next(iter(best_ports))
        if len(best_ports) > 1:
            raise TargetError(
                "The path arguments match multiple MRS instances: "
                + ", ".join(f"mrs-{port}" for port in sorted(best_ports))
                + ". Pass mrsTarget explicitly."
            )
        return None

    def _resolve_target_port(
        self,
        name: str,
        target: Optional[str],
        arguments: dict,
    ) -> int:
        if name == "ide-get-task-status" and not target:
            task_id = arguments.get("taskId") if isinstance(arguments, dict) else None
            if isinstance(task_id, str):
                mapped = self._mapped_task_port(task_id)
                if mapped is not None:
                    return mapped
        discovery = self._ensure_discovery()
        if target:
            port = self._find_target_port(discovery, target)
            if port is not None:
                return port
            discovery = self._refresh_discovery()
            port = self._find_target_port(discovery, target)
            if port is not None:
                return port
            raw = str(target).strip()
            if self._target_looks_like_path(raw):
                target_norm = _normalize_path_value(raw)
                for project in discovery.get("unmappedProjects") or []:
                    project_dir = project.get("projectDir")
                    wvproj = project.get("wvproj")
                    if (
                        project_dir
                        and (
                            target_norm == _normalize_path_value(project_dir)
                            or target_norm.startswith(
                                _normalize_path_value(project_dir) + os.sep
                            )
                        )
                    ) or (
                        wvproj
                        and target_norm == _normalize_path_value(wvproj)
                    ):
                        raise TargetError(
                            f"Project target '{target}' was found on disk "
                            f"({wvproj or project_dir}) but is not open in any running "
                            "MRS instance. Open it in an MRS window first, then call "
                            "mrs-discover again.\n" + self._target_help(discovery)
                        )
            raise TargetError(
                f"Unknown mrsTarget '{target}'. Pass an instanceId/port, project "
                "directory, .wvproj path, or unique project name from mrs-discover.\n"
                + self._target_help(discovery)
            )
        instances = discovery.get("instances") or []
        if not instances:
            raise TargetError(
                "No running MRS instance was found. Start MounRiver Studio 3 with "
                "a project open, then call mrs-discover."
            )
        if len(instances) == 1:
            return int(instances[0]["port"])
        inferred = self._infer_port_from_arguments(discovery, arguments)
        if inferred is not None:
            return inferred
        raise TargetError(
            "Multiple MRS instances are running; pass mrsTarget on this tool call. "
            + self._target_help(discovery)
        )

    # ---------- silent-build argument helpers ----------
    def _project_from_arguments(
        self, arguments: dict, target: Optional[str] = None
    ) -> Path:
        raw = arguments.get("projectPath") if isinstance(arguments, dict) else None
        if isinstance(raw, str) and raw.strip():
            value = raw.strip().strip('"').strip("'")
            project = Path(value)
            if not project.is_dir():
                raise SilentBuildError(
                    f"projectPath does not exist or is not a directory: {raw!r}"
                )
            return project.resolve()
        try:
            port = self._resolve_target_port(SILENT_BUILD_TOOL, target, arguments)
            result = self._call_port(port, "ide-get-projectToOperate", {})
        except TargetError as exc:
            raise SilentBuildError(str(exc)) from exc
        return _parse_project_path(result)

    def _start_silent_build_from_arguments(
        self, arguments: dict, target: Optional[str] = None
    ) -> dict:
        log("warning: deprecated tool mrs-silent-build was invoked")
        try:
            project = self._project_from_arguments(arguments, target=target)
        except SilentBuildError as exc:
            return _with_deprecation_warning(_tool_error(str(exc)))
        clean = bool(arguments.get("clean")) if isinstance(arguments, dict) else False
        return _with_deprecation_warning(
            self._start_silent_build(project, clean, origin=SILENT_BUILD_TOOL)
        )

    def _start_silent_build(self, project: Path, clean: bool, origin: str) -> dict:
        project = project.resolve()
        makefile = project / "obj" / "makefile"
        if not makefile.is_file():
            return _tool_error(
                f"DEPRECATED compatibility tool: obj/makefile not found under "
                f"{project}. Use ide-build-project / ide-rebuild-project "
                "(MRS's own build flow) instead."
            )
        if not self._build_lock.acquire(blocking=False):
            return _tool_error(
                "A silent build is already running. Wait for it to finish before "
                "starting another build."
            )
        task_id = f"task_{origin}_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
        task: dict[str, Any] = {
            "id": task_id,
            "origin": origin,
            "project": str(project),
            "clean": clean,
            "status": "running",
            "logs": (
                f"警告：{SILENT_BUILD_DEPRECATION}\n"
                f"静默构建已启动：{origin}"
                f"{' (clean + make all)' if clean else ' (make all)'}\n"
                f"工程: {project}\n正在后台编译，不经过 MRS 界面..."
            ),
            "created": time.time(),
            "finished": None,
        }
        with self._tasks_lock:
            self._tasks[task_id] = task
            self._prune_tasks_locked()
        try:
            thread = threading.Thread(
                target=self._run_silent_build_task,
                args=(task_id, project, clean),
                name=f"silent-build-{task_id[-8:]}",
                daemon=True,
            )
            thread.start()
        except Exception as exc:
            with self._tasks_lock:
                current = self._tasks.get(task_id)
                if current is not None:
                    current["status"] = "failed"
                    current["logs"] = f"无法启动静默构建线程: {exc!r}"
                    current["finished"] = time.time()
            self._build_lock.release()
            return _tool_error(f"Unable to start silent build: {exc!r}")
        log(
            f"silent build submitted: {task_id} project={project} "
            f"clean={clean} origin={origin}"
        )
        return {
            "content": [
                {
                    "type": "text",
                    "text": f"任务已提交 (ID: {task_id})。{SILENT_BUILD_POLL_HINT}",
                }
            ],
            "isError": False,
        }

    def _run_silent_build_task(
        self, task_id: str, project: Path, clean: bool
    ) -> None:
        try:
            try:
                ok, logs = run_silent_build(project, clean)
            except Exception as exc:
                ok, logs = False, f"静默构建失败: {exc}"
            status = "success" if ok else "failed"
            with self._tasks_lock:
                current = self._tasks.get(task_id)
                if current is not None:
                    current["status"] = status
                    current["logs"] = logs
                    current["finished"] = time.time()
            log(f"silent build {task_id} finished: {status}")
        finally:
            self._build_lock.release()

    def _prune_tasks_locked(self) -> None:
        now = time.time()
        stale = [
            task_id
            for task_id, task in self._tasks.items()
            if task.get("finished")
            and now - float(task.get("finished") or now) > 3600
        ]
        for task_id in stale:
            self._tasks.pop(task_id, None)
        if len(self._tasks) > 100:
            completed = sorted(
                (task for task in self._tasks.values() if task.get("finished")),
                key=lambda task: float(task.get("finished") or 0),
            )
            for task in completed[: max(0, len(self._tasks) - 100)]:
                self._tasks.pop(task.get("id"), None)

    def _format_local_task_status(self, task: dict) -> str:
        status = task.get("status", "unknown")
        logs = str(task.get("logs") or "")
        if len(logs) > BUILD_OUTPUT_LIMIT:
            logs = (
                f"[日志过长，仅保留最后 {BUILD_OUTPUT_LIMIT} 字符]\n"
                + logs[-BUILD_OUTPUT_LIMIT:]
            )
        text = f"📋 任务状态: {status}\n📝 最近日志:\n{logs}"
        if status == "success":
            text += "\n✅ 执行成功！"
        elif status == "failed":
            text += "\n❌ 执行失败！"
        return text

    def _local_task_status(self, task_id: Optional[str]) -> Optional[dict]:
        if not task_id:
            return None
        with self._tasks_lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None
            snapshot = dict(task)
        return {
            "content": [
                {"type": "text", "text": self._format_local_task_status(snapshot)}
            ],
            "isError": False,
        }

    # ---------- MCP entry points ----------
    def list_tools(self) -> dict:
        discovery = self._run_discovery(force=True)
        instances = discovery.get("instances") or []
        if not instances:
            detail = "; ".join(discovery.get("warnings") or [])
            raise BridgeError(
                "No running MounRiver Studio 3 mrs-ide-tools endpoint was found; "
                "is MRS running with a project open?"
                + (f" Details: {detail}" if detail else "")
            )
        last_error: Optional[BaseException] = None
        for instance in instances:
            port = int(instance["port"])
            try:
                result = self._list_tools_from_instance(port)
                merged = _merge_tool_list(result)
                log(
                    f"tools/list forwarded from mrs-{port} "
                    f"({len(result.get('tools') or [])} MRS tools; "
                    f"exposing {len(merged.get('tools') or [])} tools)"
                )
                return merged
            except Exception as exc:
                last_error = exc
                log(f"tools/list from mrs-{port} failed: {exc}")
                continue
        raise BridgeError(f"unable to list MRS IDE tools: {last_error}")

    def call_tool(self, name: str, arguments: dict) -> dict:
        args = dict(arguments) if isinstance(arguments, dict) else {}
        target = args.pop(TARGET_PROP, None)
        if target is not None and not isinstance(target, str):
            target = str(target)
        if name == "ide-get-task-status":
            task_id = args.get("taskId")
            if isinstance(task_id, str):
                local = self._local_task_status(task_id)
                if local is not None:
                    return local
        if name == SILENT_BUILD_TOOL:
            return self._start_silent_build_from_arguments(args, target=target)
        if name == MRS_DISCOVER_TOOL:
            return self._discover_tool(args)
        try:
            port = self._resolve_target_port(name, target, args)
        except TargetError as exc:
            return _tool_error(str(exc))
        return self._call_port(port, name, args)


_OUTPUT_LOCK = threading.Lock()


def _send(message: dict) -> None:
    # ASCII-only JSON avoids any Windows console code page or BOM issues on
    # the MCP stdio framing. The MCP client decodes the escapes.
    # Thread-safe: requests are handled concurrently so calls to different
    # MRS instances (e.g. parallel debugging of several boards) do not block
    # each other.
    data = json.dumps(message, ensure_ascii=True, separators=(",", ":")) + "\n"
    with _OUTPUT_LOCK:
        sys.stdout.write(data)
        sys.stdout.flush()


def _handle_request(message: dict, bridge: MRSBridge) -> dict:
    method = message.get("method")
    params = message.get("params")
    if not isinstance(params, dict):
        params = {}

    if method == "initialize":
        requested = params.get("protocolVersion")
        protocol_version = requested if isinstance(requested, str) and requested else "2025-06-18"
        return {
            "protocolVersion": protocol_version,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": INSTRUCTIONS,
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return bridge.list_tools()
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments")
        if not isinstance(name, str) or not name:
            raise JsonRpcError(-32602, "tools/call requires a non-empty tool name")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise JsonRpcError(-32602, "tools/call arguments must be a JSON object")
        return bridge.call_tool(name, arguments)
    raise JsonRpcError(-32601, f"Method not found: {method}")


def _env_forced_ports() -> Optional[list[int]]:
    multi = os.environ.get("MRS_IDE_MCP_PORTS", "").strip()
    if multi:
        ports: list[int] = []
        for part in multi.split(","):
            part = part.strip()
            if not part:
                continue
            try:
                ports.append(int(part))
            except ValueError:
                raise BridgeError(f"invalid MRS_IDE_MCP_PORTS value: {multi!r}")
        if not ports:
            raise BridgeError(f"invalid MRS_IDE_MCP_PORTS value: {multi!r}")
        return ports
    single = os.environ.get("MRS_IDE_MCP_PORT", "").strip()
    if not single:
        return None
    try:
        return [int(single)]
    except ValueError:
        raise BridgeError(f"invalid MRS_IDE_MCP_PORT value: {single!r}")


def _dispatch_message(message: dict, bridge: MRSBridge) -> None:
    try:
        result = _handle_request(message, bridge)
        _send({"jsonrpc": "2.0", "id": message["id"], "result": result})
    except JsonRpcError as exc:
        _send({
            "jsonrpc": "2.0",
            "id": message["id"],
            "error": {"code": exc.code, "message": exc.message},
        })
    except Exception as exc:
        log(f"error handling {message.get('method')}: {exc!r}")
        _send({
            "jsonrpc": "2.0",
            "id": message["id"],
            "error": {"code": -32603, "message": f"Internal error: {exc}"},
        })


def serve(forced_ports: Optional[list[int]]) -> int:
    bridge = MRSBridge(forced_ports)
    log("stdio MCP server started (multi-instance discovery)")
    # Each request runs in its own daemon thread so a slow call to one MRS
    # instance does not block calls to another instance. Bound concurrency so a
    # misbehaving client cannot spawn unbounded threads.
    slots = threading.Semaphore(32)

    def run_one(message: dict) -> None:
        try:
            _dispatch_message(message, bridge)
        finally:
            slots.release()

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            log(f"ignoring invalid JSON-RPC input: {exc}")
            continue
        if not isinstance(message, dict):
            continue
        if "method" not in message:
            continue
        # Notifications (no id) such as notifications/initialized or
        # notifications/cancelled need no response.
        if message.get("id") is None:
            continue
        slots.acquire()
        thread = threading.Thread(
            target=run_one,
            args=(message,),
            name=f"mcp-request-{message.get('id')}",
            daemon=True,
        )
        thread.start()
    log("stdin closed; exiting")
    bridge.close_all()
    return 0


def main() -> int:
    configure_stdio()
    parser = argparse.ArgumentParser(
        description=(
            "Bridge one or more MounRiver Studio 3 IDE instances to an MCP "
            "stdio client."
        )
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=(
            "force a single MRS mrs-ide-tools port (otherwise auto-discover; "
            "use MRS_IDE_MCP_PORTS for an explicit multi-instance port list)"
        ),
    )
    args = parser.parse_args()
    forced_ports: Optional[list[int]]
    if args.port is not None:
        forced_ports = [args.port]
    else:
        try:
            forced_ports = _env_forced_ports()
        except BridgeError as exc:
            log(str(exc))
            return 2
    try:
        return serve(forced_ports)
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        log(f"fatal error: {exc!r}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
