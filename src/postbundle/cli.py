"""The terminal door: `postbundle <command>`."""

import argparse
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from postbundle import __version__, doctor

if TYPE_CHECKING:
    from postbundle.manifest import Problem


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="postbundle")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("version", help="print the installed version")
    commands.add_parser("doctor", help="check that setup works")
    for name, help in (
        ("validate", "check a bundle against each network's rules, without uploading"),
        ("plan", "list every post a bundle would create, without uploading"),
    ):
        commands.add_parser(name, help=help).add_argument(
            "bundle", type=Path, help="the bundle's folder"
        )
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
    if args.command in ("validate", "plan"):
        return _check_bundle(args.command, args.bundle)
    from postbundle.mcp_server import server  # only `mcp` pays for importing the SDK

    server.run("stdio")
    return 0


def _check_bundle(command: str, folder: Path) -> int:
    # Imported here so `version` and `doctor` start without pydantic.
    from postbundle import bundle
    from postbundle.config import config_file
    from postbundle.ffprobe import Ffprobe
    from postbundle.manifest import Metadata

    if command == "validate":
        validation = bundle.validate(folder, Ffprobe(), config_file())
        if validation.valid:
            print("valid")
        return _print_errors(validation.errors)
    plan = bundle.plan(folder, Ffprobe(), config_file())
    for post in plan.posts:
        date = f"  {post.publish_at.isoformat()}" if post.publish_at else ""
        _print(f"{post.asset} -> {post.account}  {post.mode}{date}")
        for field in Metadata.model_fields:
            value = getattr(post, field)
            if value is not None:
                _print(f"      {field}: {value}")
    return _print_errors(plan.errors)


def _print_errors(errors: "list[Problem]") -> int:
    for error in errors:
        post = " -> ".join(filter(None, [error.asset, error.account]))
        _print("  ".join(filter(None, ["error", post, f"{error.rule}: {error.message}"])))
    return 1 if errors else 0


def _print(text: str) -> None:
    """Prints text from a bundle: no terminal control codes, and its own lines stay indented."""
    print(re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "?", text).replace("\n", "\n      "))


if __name__ == "__main__":
    sys.exit(main())
