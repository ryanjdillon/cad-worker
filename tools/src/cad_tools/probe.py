"""Health probes for the Deployment: `cad-tools probe ready|live`.

    cad-tools probe ready [--port 9000]   TCP connect to 127.0.0.1:port
    cad-tools probe live [--port 9000]    MCP initialize, then tools/list

The exit code is 0 when the probe passes and 1 when it fails, with the reason
on stderr. The probes use only the standard library, so they start fast and
do not import the MCP SDK.

`live` sends the same requests as a client: it reads the answer as JSON or
as server-sent events (`data:` lines), because a Streamable HTTP server can
give either. It sends Host 127.0.0.1:<port>; when CAD_TOOLS_ALLOWED_HOSTS is
set, it must allow that value (for example 127.0.0.1:*).
"""

import json
import socket
import sys
import urllib.error
import urllib.request

PROTOCOL = "2025-11-25"
TOOLS = {"lookup_part", "render_openscad", "simulate_spice", "slice", "versions"}


def ready(port: int, timeout_s: float) -> None:
    """Raise OSError when nothing accepts a TCP connection on the port."""
    with socket.create_connection(("127.0.0.1", port), timeout=timeout_s):
        pass


def _answer(body: str, content_type: str) -> dict:
    """The JSON-RPC message of a JSON or an SSE answer."""
    if content_type.startswith("text/event-stream"):
        for line in body.splitlines():
            if line.startswith("data:") and line[5:].strip():
                return json.loads(line[5:])
        raise ValueError("the event stream has no data line")
    return json.loads(body)


def _post(url: str, message: dict, timeout_s: float) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(message).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL,
        },
    )
    with urllib.request.urlopen(request, timeout=timeout_s) as response:
        reply = _answer(
            response.read().decode("utf-8", "replace"),
            response.headers.get("Content-Type", ""),
        )
    if "error" in reply:
        raise ValueError(f"{message['method']}: {reply['error']}")
    return reply["result"]


def live(port: int, timeout_s: float) -> None:
    """Raise an exception when initialize or tools/list fails, or when a
    tool is missing."""
    url = f"http://127.0.0.1:{port}/mcp"
    _post(
        url,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOL,
                "capabilities": {},
                "clientInfo": {"name": "cad-tools-probe", "version": "1"},
            },
        },
        timeout_s,
    )
    tools = _post(url, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, timeout_s)
    missing = TOOLS - {t["name"] for t in tools["tools"]}
    if missing:
        raise ValueError(f"tools/list has no {', '.join(sorted(missing))}")


def main(mode: str, port: int, timeout_s: float) -> int:
    """Run one probe; return the exit code."""
    try:
        (ready if mode == "ready" else live)(port, timeout_s)
    except (OSError, ValueError, KeyError, urllib.error.URLError) as error:
        print(f"cad-tools probe {mode}: {error}", file=sys.stderr)
        return 1
    return 0
