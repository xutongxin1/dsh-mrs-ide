#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MCP stdio <-> MounRiver Studio 3 legacy-SSE bridge.

The official DeepSeek Harness MCP client supports stdio and Streamable HTTP.
MounRiver Studio 3 (MRS) exposes its ``mrs-ide-tools`` MCP server only through
legacy HTTP+SSE.  This process is a standard MCP server over stdio for DSH and
forwards tools/list and tools/call to the currently running MRS instance.

The bridge only talks to loopback HTTP endpoints that belong to an MRS process.
It never activates, focuses, or otherwise manipulates an MRS window.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

import requests

SERVER_NAME = "mrs-ide-bridge"
SERVER_VERSION = "0.1.0"
LOCAL_HOST = "127.0.0.1"
MRS_PROTOCOL_VERSION = "2024-11-05"
DEFAULT_REQUEST_TIMEOUT = 60.0

INSTRUCTIONS = (
    "These tools control the currently open MounRiver Studio 3 (MRS) project "
    "through its local IDE MCP service. Establish the active project with "
    "ide-get-root-type and ide-get-projectToOperate before project operations. "
    "Many tools return an asynchronous task ID in their text result; poll "
    "ide-get-task-status at intervals of at least 10 seconds until the task is "
    "success or failed, and stop polling if it reports waiting_user. Do not "
    "bring the MRS window to the foreground or use OS-level window focus "
    "commands. Do not flash, erase, or start debugging without explicit user "
    "permission."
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


class MRSBridge:
    """Reconnects the current MRS session and forwards selected MCP methods."""

    def __init__(self, forced_port: Optional[int] = None):
        self.forced_port = forced_port
        self._client: Optional[MrsSseClient] = None
        self._lock = threading.Lock()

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
                    count = len(result.get("tools") or [])
                    log(f"tools/list forwarded from MRS ({count} tools)")
                    return result
                except (BridgeError, requests.RequestException) as exc:
                    last_error = exc
                    self._close_client()
                    if attempt == 0:
                        time.sleep(0.5)
            raise BridgeError(f"unable to list MRS IDE tools: {last_error}")

    def call_tool(self, name: str, arguments: dict) -> dict:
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
