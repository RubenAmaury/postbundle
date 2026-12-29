"""Setup checks for `postbundle doctor`."""

import os
import shutil
from dataclasses import dataclass

from postbundle import launchd
from postbundle.config import ConfigError, config_dir, config_file, read_accounts


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool
    hint: str = ""  # the fix; on a check that passed, what else to know


def run_checks() -> list[Check]:
    directory = config_dir()
    readable = directory.is_dir() and os.access(directory, os.R_OK | os.X_OK)
    return [
        Check("ffprobe", shutil.which("ffprobe") is not None, "install it: brew install ffmpeg"),
        Check(
            "config directory",
            readable,
            f"create it: mkdir -p {directory}"
            if not directory.exists()
            else f"make it readable: chmod u+rx {directory}",
        ),
        *_check_accounts(),
        _check_scheduler(),
    ]


def _check_scheduler() -> Check:
    if not launchd.agent_file().exists():
        return Check(
            "scheduler",
            True,
            "not installed; it is what sends dated Instagram posts: postbundle schedule install",
        )
    from postbundle.wiring import launchctl  # not paid for without an agent

    if problem := launchd.problem(launchctl):
        return Check("scheduler", False, f"{problem}: run postbundle schedule install")
    last_run = launchd.last_run()
    when = f"it last ran at {last_run:%Y-%m-%d %H:%M}" if last_run else "it has not run yet"
    return Check("scheduler", True, f"installed; {when}")


def _check_accounts() -> list[Check]:
    """Whether each account can be posted to: its app's settings, and a token that still works."""
    try:
        accounts = read_accounts(config_file())
    except ConfigError as error:
        return [Check("config file", False, str(error))]
    if not accounts:
        return []
    from postbundle.wiring import publishers  # only checking accounts pays for the HTTP client

    adapters = {str(network): publisher for network, publisher in publishers().items()}
    checks = []
    for account in accounts:
        if publisher := adapters.get(account.partition(":")[0]):
            problem = publisher.account_problem(account)
            checks.append(Check(f"{account} login", problem is None, problem or ""))
            if problem is None:
                checks.append(Check(f"{account} daily limit", True, publisher.quota(account)))
    return checks
