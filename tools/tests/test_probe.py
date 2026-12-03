"""The health probes against a small HTTP server and against no server."""

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from cad_tools import probe

TOOLS = [{"name": n} for n in sorted(probe.TOOLS)]


def reply(request: dict, tools: list) -> dict:
    if request["method"] == "initialize":
        return {"jsonrpc": "2.0", "id": request["id"], "result": {"capabilities": {}}}
    return {"jsonrpc": "2.0", "id": request["id"], "result": {"tools": tools}}


def serve(sse: bool, tools: list = TOOLS):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            text = json.dumps(reply(body, tools))
            if sse:
                data, kind = f"event: message\ndata: {text}\n\n", "text/event-stream"
            else:
                data, kind = text, "application/json"
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.end_headers()
            self.wfile.write(data.encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.mark.parametrize("sse", [False, True])
def test_probes_pass_with_a_server(sse):
    server = serve(sse)
    try:
        port = server.server_address[1]
        assert probe.main("ready", port, 2) == 0
        assert probe.main("live", port, 2) == 0
    finally:
        server.shutdown()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.parametrize("mode", ["ready", "live"])
def test_probes_fail_with_no_server(mode, capsys):
    assert probe.main(mode, free_port(), 2) == 1
    assert f"cad-tools probe {mode}" in capsys.readouterr().err


def test_live_fails_when_a_tool_is_missing():
    server = serve(False, TOOLS[1:])
    try:
        assert probe.main("live", server.server_address[1], 2) == 1
    finally:
        server.shutdown()
