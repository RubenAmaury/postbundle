"""The terminal door: `postbundle <command>`."""

import argparse
import sys

from postbundle import __version__, doctor


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="postbundle")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("version", help="print the installed version")
    commands.add_parser("doctor", help="check that setup works")
    commands.add_parser("mcp", help="run the MCP server over stdio")
    args = parser.parse_args(argv)

    if args.command == "version":
        print(__version__)
        return 0
    if args.command == "doctor":
        checks = doctor.run_checks()
        for check in checks:
            print(f"{'pass' if check.passed else 'fail'}  {check.name}")
            if not check.passed:
                print(f"      {check.hint}")
        return 0 if all(check.passed for check in checks) else 1
    from postbundle.mcp_server import server  # only `mcp` pays for importing the SDK

    server.run("stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
