"""The terminal door: `postbundle <command>`."""

import argparse
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from postbundle import __version__, doctor, launchd
from postbundle.config import config_file, state_dir

if TYPE_CHECKING:
    from postbundle.manifest import Problem
    from postbundle.posting import DueReport, Report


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
                metavar="POST",
                help="send again one unknown post, <bundle ID>/<asset path>@<account>, which may "
                "be there already: look first that it is not",
            )
    publish = commands.add_parser("publish", help="make a held post public, now")
    publish.add_argument("post", help="<bundle ID>/<asset path>@<account>, as `status` prints it")
    publish.add_argument(
        "--retry-unknown",
        action="store_true",
        help="send again a post that may be public already: look first that it is not",
    )
    run_due = commands.add_parser(
        "run-due", help="make public every held post whose date has passed, of any bundle"
    )
    run_due.add_argument("--from-launchd", action="store_true", help=argparse.SUPPRESS)
    schedule = commands.add_parser(
        "schedule", help="have macOS run `run-due` every few minutes, or stop it"
    )
    schedule.add_argument("action", choices=["install", "uninstall"])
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
            if check.hint:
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
                wiring.SystemClock(),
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
                wiring.SystemClock(),
                retry_unknown=args.retry_unknown,
            )
        )
    if args.command == "status":
        from postbundle import posting, wiring

        return _print_report(
            posting.status(args.bundle, config_file(), state_dir(), wiring.SystemClock())
        )
    if args.command == "run-due":
        return _run_due(args.from_launchd)
    if args.command == "schedule":
        return _schedule(args.action)
    from postbundle.mcp_server import server  # only `mcp` pays for importing the SDK

    server.run("stdio")
    return 0


def _check_bundle(command: str, folder: Path) -> int:
    # Imported here so `version` and `doctor` start without pydantic.
    from postbundle import posting, wiring
    from postbundle.ffprobe import Ffprobe
    from postbundle.manifest import Metadata

    clock = wiring.SystemClock()
    if command == "validate":
        validation = posting.validate(folder, Ffprobe(), config_file(), state_dir(), clock)
        if validation.valid:
            print("valid")
        return _print_errors(validation.errors)
    plan = posting.plan(folder, Ffprobe(), config_file(), state_dir(), clock)
    for post in plan.posts:
        date = f"  {post.publish_at.isoformat()}" if post.publish_at else ""
        short = "  Short" if post.short else ""
        _print(f"{post.asset} -> {post.account}  {post.mode}{date}{short}")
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


def _run_due(from_launchd: bool) -> int:
    from postbundle import posting, wiring

    if from_launchd:
        launchd.mark_run()
    clock = wiring.SystemClock()
    report = posting.run_due(config_file(), state_dir(), wiring.publishers(), clock)
    if from_launchd:  # into a log, which says nothing of a run that had nothing to do
        if report.posts or report.errors:
            print(clock.now().isoformat(timespec="seconds"))
    elif report.valid and not report.posts:
        print("nothing is due")
    return _print_report(report)


def _schedule(action: str) -> int:
    from postbundle import wiring

    try:
        if action == "install":
            launchd.install(wiring.launchctl, wiring.SystemClock())
            minutes = launchd.INTERVAL_SECONDS // 60
            print(
                f"macOS now runs `postbundle run-due` every {minutes} minutes while you are logged "
                f"in.\nIts log: {launchd.log_file()}\nTo stop it: postbundle schedule uninstall"
            )
        else:
            launchd.uninstall(wiring.launchctl)
            print("The scheduler is not installed any more: dated posts wait for you.")
    except (launchd.ScheduleError, OSError, ValueError) as error:  # ValueError: from plistlib
        _print(f"error  {error}")
        return 1
    return 0


def _print_report(report: "Report | DueReport") -> int:
    for post in report.posts:
        date = f"  {post.publish_at.isoformat()}" if post.publish_at else ""
        date += "  MISSED" if post.missed else ""
        bundle = f"{post.bundle_id}/" if hasattr(post, "bundle_id") else ""
        _print(f"{bundle}{post.asset_path} -> {post.account}  {post.status}{date}")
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
