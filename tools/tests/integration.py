"""Integration test: call every tool of a running cad-tools server over HTTP.

    python tests/integration.py URL [NGSPICE]

URL is the server's MCP endpoint, for example http://127.0.0.1:9000/mcp.
NGSPICE is the path of the image's ngspice; with it, the test also runs each
refused netlist shape directly in ngspice and prints whether ngspice
executes its payload. The server must read the fixture database that
tests/jlcparts_fixture.py writes (JLCPARTS_DB). The checks:

- render_openscad: a 20 mm cube gives a PNG and a 20 x 20 x 20 mm box.
- simulate_spice: an RC low-pass (1 kOhm, 100 nF) has its -3 dB point at
  f_c = 1 / (2 pi R C) = 1591.55 Hz, within 1e-4 (relative).
- simulate_spice: each netlist shape in BYPASSES is refused. Its payload
  `print 40+2` would print 4.200000e+01; that text must not come back.
- The image has no /bin/sh, and /bin has only cad-tools (the entrypoint
  and the probes). ngspice's `shell` and backquotes need /bin/sh, so
  this is a second layer under the refusals (only when run in the image).
- slice: a 20 mm cube from OpenSCAD source gives a print time above zero,
  a layer count and a first-layer bed temperature.
- lookup_part: C1001 is the fixture's basic 100 nF capacitor.

Only the standard library, so it runs with any Python 3.
"""

import base64
import json
import math
import os
import subprocess
import sys
import tempfile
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


CIRCUIT = "t\nV1 1 0 1\nR1 1 0 1k\n"
# The payload prints 4.200000e+01; the netlist text never has that string.
PAYLOAD = "print 40+2"
CANARY = "4.200000e+01"
# Shapes that could run a command, read or write a file, or load code. Each
# must be refused. S1 to S4 are the cases of the review of PR #5.
BYPASSES = {
    "S1 *# line outside .control": CIRCUIT + f"*#{PAYLOAD}\n.op\n.end\n",
    "S1 *# line with spaces before it": CIRCUIT + f"   *# {PAYLOAD}\n.op\n.end\n",
    "S1 *# shell outside .control": CIRCUIT + "*#shell expr 40 + 2\n.op\n.end\n",
    "S2 + line after a comment in .control": CIRCUIT
    + f".control\nop\necho hi\n* c\n+ ; {PAYLOAD}\n.endc\n.end\n",
    "S2 + line in .control": CIRCUIT
    + f".control\nop\necho hi\n+ {PAYLOAD}\n.endc\n.end\n",
    "S3 altermod file=": CIRCUIT
    + ".control\nop\naltermod r1 file=/etc/passwd\n.endc\n.end\n",
    "S4 d_cosim simulation=": CIRCUIT
    + '.model c d_cosim (simulation="/nix/store/x/lib.so")\n.op\n.end\n',
    "S4 d_process": CIRCUIT + '.model p d_process (process_file="x")\n.op\n.end\n',
    "redirection >": CIRCUIT + f".control\nop\n{PAYLOAD} > out.txt\n.endc\n.end\n",
    "pre_ prefix": CIRCUIT + ".control\npre_shell expr 40 + 2\nop\n.endc\n.end\n",
    "alias": CIRCUIT + ".control\nop\nalias p shell\np expr 40 + 2\n.endc\n.end\n",
    "backquote": CIRCUIT + ".control\nop\necho `expr 40 + 2`\n.endc\n.end\n",
    ".include": CIRCUIT + ".include /etc/passwd\n.op\n.end\n",
    "*ng_script": "*ng_script\nshell expr 40 + 2\n",
}


def run_ngspice(ngspice, netlist):
    """Run a netlist directly in ngspice; True when the payload ran."""
    with tempfile.TemporaryDirectory() as work:
        path = os.path.join(work, "c.cir")
        with open(path, "w") as f:
            f.write(netlist)
        out = subprocess.run(
            [ngspice, "-b", "-n", "c.cir"],
            cwd=work,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=60,
        )
        text = out.stdout + out.stderr
        wrote = os.path.exists(os.path.join(work, "out.txt"))
        return CANARY in text or "\n42\n" in f"\n{text}" or wrote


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


def main(url, ngspice=None, in_image=False):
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

    # The canary works: an allowed print of the payload shows it.
    allowed = client.call(
        "simulate_spice", netlist=CIRCUIT + f".control\nop\n{PAYLOAD}\n.endc\n.end\n"
    )
    check(CANARY in structured(allowed)["stdout"], f"no canary: {structured(allowed)}")
    for name, netlist in BYPASSES.items():
        result = client.call("simulate_spice", netlist=netlist)
        data = structured(result)
        check(
            result.get("isError") and "refused" in data, f"{name}: not refused: {data}"
        )
        check(CANARY not in json.dumps(data), f"{name}: the payload ran")
        note = ""
        if ngspice:
            ran = run_ngspice(ngspice, netlist)
            note = (
                "; ngspice alone runs it" if ran else "; ngspice alone does not run it"
            )
        print(f"simulate_spice refused: {name}{note}")
    if in_image:
        check(not os.path.exists("/bin/sh"), "the image has /bin/sh")
        check(os.listdir("/bin") == ["cad-tools"], f"/bin has {os.listdir('/bin')}")
        print("image: no /bin/sh; /bin has only cad-tools")

    sliced = client.call("slice", openscad_source="cube(20);")
    data = structured(sliced)
    check(not sliced.get("isError"), f"slice failed: {data}")
    check(data["print_time_s"] and data["print_time_s"] > 0, f"print time {data}")
    check(data["layers"] and data["layers"] > 0, f"layers {data}")
    check(data["bed_temp_first_layer_c"], f"bed temperature {data}")
    print(
        f"slice: {data['printer']} / {data['process']} / {data['filament']},"
        f" {data['print_time']} ({data['print_time_s']} s), {data['filament_g']} g,"
        f" {data['filament_mm']} mm, {data['layers']} layers,"
        f" bed {data['bed_temp_first_layer_c']} C ({data['bed_type']})"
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
        f" {part['stock']}, unit price {part['unit_price_usd']} USD;"
        f" database {data['database']['format']},"
        f" fetched {data['database']['newest_fetch_utc']}"
    )
    print("integration: all checks passed")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--in-image"]
    main(
        args[0] if args else "http://127.0.0.1:9000/mcp",
        args[1] if len(args) > 1 else None,
        in_image="--in-image" in sys.argv,
    )
