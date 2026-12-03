"""The `cad-tools` command: the server, or a health probe.

    cad-tools [--transport ...] [--host ...] [--port ...]   run the server
    cad-tools probe ready|live [--port N] [--timeout S]      run a probe

A probe imports only cad_tools.probe, so it does not load the MCP SDK.
"""

import argparse
import os
import sys


def main() -> None:
    if sys.argv[1:2] == ["probe"]:
        parser = argparse.ArgumentParser(
            prog="cad-tools probe", description="Health probe of a cad-tools server"
        )
        parser.add_argument("mode", choices=["ready", "live"])
        parser.add_argument(
            "--port", type=int, default=int(os.environ.get("CAD_TOOLS_PORT", "9000"))
        )
        parser.add_argument("--timeout", type=float, default=5.0)
        args = parser.parse_args(sys.argv[2:])
        from cad_tools import probe

        sys.exit(probe.main(args.mode, args.port, args.timeout))
    from cad_tools import server

    server.main()
