"""Setup checks for `postbundle doctor`."""

import os
import shutil
from dataclasses import dataclass

from postbundle.config import ConfigError, config_dir, config_file, read_accounts


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool
    hint: str = ""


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
    ]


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
    return checks
