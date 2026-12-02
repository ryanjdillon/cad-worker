"""Integration test: call every tool of a running cad-tools server over HTTP.

    python tests/integration.py http://127.0.0.1:9000/mcp

The server must read the fixture database that tests/jlcparts_fixture.py
writes (JLCPARTS_DB). The checks:

- render_openscad: a 20 mm cube gives a PNG and a 20 x 20 x 20 mm box.
- simulate_spice: an RC low-pass (1 kOhm, 100 nF) has its -3 dB point at
  f_c = 1 / (2 pi R C) = 1591.55 Hz, within 1e-4 (relative).
- simulate_spice: a netlist with `shell` is refused.
- slice: a 20 mm cube from OpenSCAD source gives a print time above zero.
- lookup_part: C1001 is the fixture's basic 100 nF capacitor.

Only the standard library, so it runs with any Python 3.
"""

import base64
import json
import math
import sys
import urllib.request

PROTOCOL = "2025-11-25"
RC = """RC low-pass
V1 IN 0 DC 0 AC 1
R1 IN OUT 1000
C1 OUT 0 1e-07
.control
ac dec 1000 10 1meg
meas ac f3db WHEN vdb(OUT)=-3.010299957 FALL=1
.endc
.end
"""


class Client:
    def __init__(self, url):
        self.url = url
        self.next_id = 0

    def post(self, method, params=None, notify=False):
        body = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        if not notify:
            self.next_id += 1
            body["id"] = self.next_id
        request = urllib.request.Request(
            self.url,
            data=json.dumps(body).encode(),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": PROTOCOL,
            },
        )
        with urllib.request.urlopen(request, timeout=600) as response:
            text = response.read().decode()
        if notify:
            return None
        reply = json.loads(text)
        if "error" in reply:
            raise RuntimeError(f"{method}: {reply['error']}")
        return reply["result"]

    def call(self, name, **arguments):
        return self.post("tools/call", {"name": name, "arguments": arguments})


def structured(result):
    return result.get("structuredContent") or result.get("structured_content") or {}


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def main(url):
    client = Client(url)
    init = client.post(
        "initialize",
        {
            "protocolVersion": PROTOCOL,
            "capabilities": {},
            "clientInfo": {"name": "cad-tools-integration", "version": "1"},
        },
    )
    client.post("notifications/initialized", notify=True)
    print(
        f"initialize: {init['serverInfo']['name']} protocol {init['protocolVersion']}"
    )

    tools = sorted(t["name"] for t in client.post("tools/list")["tools"])
    print(f"tools/list: {tools}")
    check(
        tools
        == ["lookup_part", "render_openscad", "simulate_spice", "slice", "versions"],
        f"tools {tools}",
    )

    versions = structured(client.call("versions"))
    print(f"versions: {json.dumps(versions)}")

    render = client.call(
        "render_openscad", source="cube(20);", imgsize="400,300", stl=True
    )
    data = structured(render)
    check(not render.get("isError"), f"render failed: {data}")
    images = [c for c in render["content"] if c["type"] == "image"]
    check(len(images) == 1, "render returned no PNG")
    png = base64.b64decode(images[0]["data"])
    check(png.startswith(b"\x89PNG"), "the image is not a PNG")
    size = data["geometry"]["bounding_box_mm"]["size"]
    check(size == [20, 20, 20], f"cube size {size}")
    check(
        data["stl"]["triangles"] == 12, f"cube STL {data['stl']['triangles']} triangles"
    )
    print(
        f"render_openscad: PNG {len(png)} bytes, box {size} mm,"
        f" {data['geometry']['facets']} facets, STL {data['stl']['bytes']} bytes"
    )

    spice = client.call("simulate_spice", netlist=RC)
    data = structured(spice)
    check(not spice.get("isError"), f"ngspice failed: {data}")
    f_c = 1 / (2 * math.pi * 1000 * 100e-9)
    f3db = data["values"]["f3db"]
    check(abs(f3db - f_c) / f_c < 1e-4, f"f3db {f3db}, hand {f_c}")
    print(f"simulate_spice: f3db {f3db:.3f} Hz (hand {f_c:.3f} Hz)")

    refused = client.call(
        "simulate_spice", netlist="t\nR1 1 0 1k\n.control\nshell id\n.endc\n.end\n"
    )
    check(refused.get("isError"), "a netlist with shell was not refused")
    check("refused" in structured(refused), f"refusal {structured(refused)}")
    print(f"simulate_spice refusal: {structured(refused)['refused'][:80]}...")

    sliced = client.call("slice", openscad_source="cube(20);")
    data = structured(sliced)
    check(not sliced.get("isError"), f"slice failed: {data}")
    check(data["print_time_s"] and data["print_time_s"] > 0, f"print time {data}")
    print(
        f"slice: {data['printer']} / {data['process']} / {data['filament']},"
        f" {data['print_time']} ({data['print_time_s']} s), {data['filament_g']} g,"
        f" {data['filament_mm']} mm, {data['layers']} layers"
    )

    parts = client.call("lookup_part", lcsc="C1001")
    data = structured(parts)
    check(not parts.get("isError"), f"lookup failed: {data}")
    (part,) = data["parts"]
    check(
        part["mfr_part"] == "TEST-C0603-100N" and part["library"] == "basic",
        f"part {part}",
    )
    print(
        f"lookup_part: {part['lcsc']} {part['mfr_part']} {part['library']} stock"
        f" {part['stock']}, unit price {part['unit_price']};"
        f" database {data['database']['format']},"
        f" fetched {data['database']['newest_fetch_utc']}"
    )
    print("integration: all checks passed")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:9000/mcp")
