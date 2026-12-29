"""The terminal door: `postbundle <command>`."""

import argparse
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from postbundle import __version__, doctor
from postbundle.config import config_file, state_dir

if TYPE_CHECKING:
    from postbundle.manifest import Problem
    from postbundle.posting import Report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="postbundle")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("version", help="print the installed version")
    commands.add_parser("doctor", help="check that setup works")
    for name, help in (
        ("validate", "check a bundle against each network's rules, without uploading"),
        ("plan", "list every post a bundle would create, without uploading"),
        ("post", "create a bundle's posts; run it again to retry the ones that failed"),
        ("status", "show what became of each post of a bundle"),
    ):
        command = commands.add_parser(name, help=help)
        command.add_argument("bundle", type=Path, help="the bundle's folder")
        if name == "post":
            command.add_argument(
                "--retry-unknown",
                action="store_true",
                help="send again a post that may be there already: look first that it is not",
            )
    publish = commands.add_parser("publish", help="make a held post public, now")
    publish.add_argument("post", help="<bundle ID>/<asset path>@<account>, as `status` prints it")
    publish.add_argument(
        "--retry-unknown",
        action="store_true",
        help="send again a post that may be public already: look first that it is not",
    )
    auth = commands.add_parser("auth", help="connect an account, in the browser")
    auth.add_argument("network", choices=["youtube", "instagram", "tiktok"])
    auth.add_argument("--account", required=True, help="its name in config.toml")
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
    if args.command == "auth":
        return _auth(f"{args.network}:{args.account}")
    if args.command == "post":
        from postbundle import posting, wiring
        from postbundle.ffprobe import Ffprobe

        return _print_report(
            posting.post(
                args.bundle,
                Ffprobe(),
                config_file(),
                state_dir(),
                wiring.publishers(),
                retry_unknown=args.retry_unknown,
            )
        )
    if args.command == "publish":
        from postbundle import posting, wiring

        return _print_report(
            posting.publish(
                args.post,
                config_file(),
                state_dir(),
                wiring.publishers(),
                retry_unknown=args.retry_unknown,
            )
        )
    if args.command == "status":
        from postbundle import posting

        return _print_report(posting.status(args.bundle, config_file(), state_dir()))
    from postbundle.mcp_server import server  # only `mcp` pays for importing the SDK

    server.run("stdio")
    return 0


def _check_bundle(command: str, folder: Path) -> int:
    # Imported here so `version` and `doctor` start without pydantic.
    from postbundle import bundle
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


def _auth(account: str) -> int:
    import webbrowser

    from postbundle import wiring
    from postbundle.ports import PublishError

    def open_browser(url: str) -> None:
        print(f"Log in with the browser. If it does not open, go to:\n{url}", flush=True)
        webbrowser.open(url)

    def log_in(url: str) -> str:
        import readline  # noqa: F401  # without it a terminal cuts a pasted line at 1024 bytes

        open_browser(url)
        print(
            "Meta ends the login at https://localhost/, a page that cannot open: that is expected."
            "\nCopy its whole address from the address bar and paste it here.",
            flush=True,
        )
        try:
            return input("Address: ")
        except EOFError:
            return ""

    try:
        if account.startswith("instagram:"):
            name = wiring.instagram().connect(account, log_in)
        else:
            adapter = wiring.tiktok() if account.startswith("tiktok:") else wiring.youtube()
            name = adapter.connect(account, open_browser)
    except PublishError as error:
        _print(f"error  {account}  {error}")
        return 1
    _print(f"{account} now posts to {name}")
    return 0


def _print_report(report: "Report") -> int:
    for post in report.posts:
        date = f"  {post.publish_at.isoformat()}" if post.publish_at else ""
        _print(f"{post.asset_path} -> {post.account}  {post.status}{date}")
        for line in filter(None, [post.url, post.error, *post.notes]):
            _print(f"      {line}")
    failed = any(post.status in ("failed", "unknown") for post in report.posts)
    return _print_errors(report.errors) or int(failed)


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
