#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MCP stdio <-> MounRiver Studio 3 legacy-SSE bridge.

The official DeepSeek Harness MCP client supports stdio and Streamable HTTP.
MounRiver Studio 3 (MRS) exposes its ``mrs-ide-tools`` MCP server only through
legacy HTTP+SSE.  This process is a standard MCP server over stdio for DSH and
forwards tools/list and tools/call to the currently running MRS instance.

The bridge only talks to loopback HTTP endpoints that belong to an MRS process.
It also retains a DEPRECATED local-make compatibility tool (mrs-silent-build);
new work should use MRS's own build flow.  The bridge never activates, focuses,
or otherwise manipulates an MRS window.
"""

from __future__ import annotations

import argparse
import csv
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
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

import requests

SERVER_NAME = "mrs-ide-bridge"
SERVER_VERSION = "0.1.3"
LOCAL_HOST = "127.0.0.1"
MRS_PROTOCOL_VERSION = "2024-11-05"
DEFAULT_REQUEST_TIMEOUT = 60.0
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

INSTRUCTIONS = (
    "These tools control the currently open MounRiver Studio 3 (MRS) project "
    "through its local IDE MCP service. Establish the active project with "
    "ide-get-root-type and ide-get-projectToOperate before project operations. "
    "Use ide-build-project and ide-rebuild-project to run MRS's own build flow. "
    "If the user wants to avoid MRS's separate build progress window, they can "
    "set mrsplugin.build.progressbarType to Notification in MRS settings. "
    "mrs-silent-build is DEPRECATED and retained only for backward compatibility; "
    "do not use it. Build tools return an asynchronous task ID; poll "
    "ide-get-task-status until success or failed, and stop polling if it reports "
    "waiting_user. MRS tasks should be polled at intervals of at least 10 "
    "seconds. Do not bring the MRS window to the foreground or use OS-level "
    "window focus commands. Do not flash, erase, or start debugging without "
    "explicit user permission."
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


def _netstat_listener_ports(pids: set[int]) -> set[int]:
    if not pids:
        return set()
    netstat = shutil.which("netstat.exe") or r"C:\Windows\System32\netstat.exe"
    proc = _run_hidden([netstat, "-ano", "-p", "tcp"])
    ports: set[int] = set()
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
            ports.add(port)
    return ports


def _powershell_listener_ports(pids: set[int]) -> set[int]:
    """Fallback discovery when netstat/tasklist are unavailable or unexpected."""
    if not pids:
        return set()
    powershell = (
        shutil.which("powershell.exe")
        or shutil.which("pwsh.exe")
        or r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    )
    pid_list = ",".join(str(pid) for pid in sorted(pids))
    script = (
        f"$p=@({pid_list});"
        "Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |"
        "Where-Object { $_.OwningProcess -in $p -and $_.LocalAddress -eq '127.0.0.1' } |"
        "Select-Object -ExpandProperty LocalPort"
    )
    proc = _run_hidden([powershell, "-NoProfile", "-NonInteractive", "-Command", script], timeout=15)
    ports: set[int] = set()
    for line in _decode_process_output(proc).splitlines():
        line = line.strip()
        if line.isdigit():
            ports.add(int(line))
    return ports


def _candidate_ports() -> list[int]:
    """Collect candidate MRS MCP ports from state files and MRS listeners.

    State files can be missing or stale after an MRS window reload, so the
    listening ports of the live MRS processes are always included.
    """
    ports: set[int] = set()
    config_dir = Path.home() / ".config" / "opencode"
    state_file = config_dir / "mrs-serve-state.json"
    try:
        if state_file.exists():
            state = json.loads(state_file.read_text(encoding="utf-8"))
            if state.get("mcpPort"):
                ports.add(int(state["mcpPort"]))
    except Exception:
        pass
    try:
        for path in sorted((config_dir / "mcp-bind").glob("*.json")):
            try:
                bind = json.loads(path.read_text(encoding="utf-8"))
                if bind.get("port"):
                    ports.add(int(bind["port"]))
            except Exception:
                continue
    except Exception:
        pass

    pids = _mrs_process_ids()
    discovered = _netstat_listener_ports(pids)
    if not discovered:
        try:
            discovered = _powershell_listener_ports(pids)
        except Exception:
            discovered = set()
    ports.update(discovered)
    return sorted(ports)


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


def discover_port(forced_port: Optional[int]) -> int:
    if forced_port:
        if _is_mrs_mcp_port(forced_port):
            return forced_port
        raise BridgeError(
            f"configured MRS MCP port {forced_port} is not a mrs-ide-tools endpoint"
        )
    candidates = _candidate_ports()
    valid = [port for port in candidates if _is_mrs_mcp_port(port)]
    if not valid:
        raise BridgeError(
            "no running MounRiver Studio 3 mrs-ide-tools endpoint was found "
            f"(candidates: {candidates}); is MRS running with a project open?"
        )
    if len(valid) > 1:
        raise BridgeError(
            f"multiple MRS IDE MCP endpoints are running ({valid}); set "
            "MRS_IDE_MCP_PORT to choose the target window"
        )
    port = valid[0]
    log(f"discovered MRS IDE MCP endpoint on {LOCAL_HOST}:{port}")
    return port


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
    for tool in result.get("tools") or []:
        tools.append(tool)
    if not any(
        isinstance(tool, dict) and tool.get("name") == SILENT_BUILD_TOOL
        for tool in tools
    ):
        tools.append(SILENT_BUILD_TOOL_DEF)
    merged = dict(result)
    merged["tools"] = tools
    return merged


class MRSBridge:
    """Reconnects the current MRS session and forwards selected MCP methods."""

    def __init__(self, forced_port: Optional[int] = None):
        self.forced_port = forced_port
        self._client: Optional[MrsSseClient] = None
        self._lock = threading.Lock()
        self._tasks: dict[str, dict[str, Any]] = {}
        self._tasks_lock = threading.Lock()
        self._build_lock = threading.Lock()

    def _close_client(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            client.close()

    def _connect(self) -> MrsSseClient:
        port = discover_port(self.forced_port)
        client = MrsSseClient(port)
        try:
            client.connect()
            client.initialize()
        except Exception:
            client.close()
            raise
        self._client = client
        info = client.server_info or {}
        log(
            "connected to MRS IDE tools at "
            f"http://{LOCAL_HOST}:{port} "
            f"(server={info.get('name', '?')}, version={info.get('version', '?')})"
        )
        return client

    def _ensure_client(self) -> MrsSseClient:
        if self._client is not None and self._client.is_alive:
            return self._client
        self._close_client()
        return self._connect()

    def list_tools(self) -> dict:
        with self._lock:
            last_error: Optional[BaseException] = None
            for attempt in range(2):
                try:
                    client = self._ensure_client()
                    result = client.list_tools()
                    merged = _merge_tool_list(result)
                    count = len(result.get("tools") or [])
                    exposed = len(merged.get("tools") or [])
                    log(
                        "tools/list forwarded from MRS "
                        f"({count} MRS tools; exposing {exposed} tools)"
                    )
                    return merged
                except (BridgeError, requests.RequestException) as exc:
                    last_error = exc
                    self._close_client()
                    if attempt == 0:
                        time.sleep(0.5)
            raise BridgeError(f"unable to list MRS IDE tools: {last_error}")

    def _remote_call(self, name: str, arguments: dict) -> dict:
        with self._lock:
            try:
                client = self._ensure_client()
            except (BridgeError, requests.RequestException) as exc:
                self._close_client()
                return _tool_error(
                    "Unable to connect to MounRiver Studio 3 IDE tools: "
                    f"{exc}"
                )
            try:
                return client.call_tool(name, arguments)
            except (BridgeError, requests.RequestException) as exc:
                self._close_client()
                return _tool_error(f"MRS IDE tool '{name}' failed: {exc}")

    # ---------- silent build ----------
    def _project_from_arguments(self, arguments: dict) -> Path:
        raw = arguments.get("projectPath") if isinstance(arguments, dict) else None
        if isinstance(raw, str) and raw.strip():
            value = raw.strip().strip('"').strip("'")
            project = Path(value)
            if not project.is_dir():
                raise SilentBuildError(
                    f"projectPath does not exist or is not a directory: {raw!r}"
                )
            return project.resolve()
        result = self._remote_call("ide-get-projectToOperate", {})
        return _parse_project_path(result)

    def _start_silent_build_from_arguments(self, arguments: dict) -> dict:
        log("warning: deprecated tool mrs-silent-build was invoked")
        try:
            project = self._project_from_arguments(arguments)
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

    def call_tool(self, name: str, arguments: dict) -> dict:
        if name == "ide-get-task-status":
            task_id = arguments.get("taskId") if isinstance(arguments, dict) else None
            local = self._local_task_status(
                task_id if isinstance(task_id, str) else None
            )
            if local is not None:
                return local
        if name == SILENT_BUILD_TOOL:
            return self._start_silent_build_from_arguments(arguments)
        return self._remote_call(name, arguments)


def _send(message: dict) -> None:
    # ASCII-only JSON avoids any Windows console code page or BOM issues on
    # the MCP stdio framing. The MCP client decodes the escapes.
    sys.stdout.write(
        json.dumps(message, ensure_ascii=True, separators=(",", ":")) + "\n"
    )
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


def _env_forced_port() -> Optional[int]:
    value = os.environ.get("MRS_IDE_MCP_PORT", "").strip()
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        raise BridgeError(f"invalid MRS_IDE_MCP_PORT value: {value!r}")


def serve(forced_port: Optional[int]) -> int:
    bridge = MRSBridge(forced_port)
    log("stdio MCP server started")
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
    log("stdin closed; exiting")
    bridge._close_client()
    return 0


def main() -> int:
    configure_stdio()
    parser = argparse.ArgumentParser(
        description="Bridge MounRiver Studio 3 IDE tools to an MCP stdio client."
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="force an MRS mrs-ide-tools port (otherwise auto-discover)",
    )
    args = parser.parse_args()
    forced_port = args.port
    if forced_port is None:
        try:
            forced_port = _env_forced_port()
        except BridgeError as exc:
            log(str(exc))
            return 2
    try:
        return serve(forced_port)
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        log(f"fatal error: {exc!r}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
