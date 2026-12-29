"""The local scheduler: a launchd agent of the current user that runs `postbundle run-due`."""

import os
import plistlib
import sys
from datetime import datetime
from pathlib import Path

from postbundle.config import config_dir, state_dir
from postbundle.ports import Clock, Launchctl

LABEL = "postbundle.run-due"
INTERVAL_SECONDS = 300
LOAD_TRIES = 10


class ScheduleError(Exception):
    """The agent could not be installed or removed; the message says why."""


def agent_file() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def log_file() -> Path:
    return state_dir() / "run-due.log"


def install(launchctl: Launchctl, clock: Clock) -> None:
    file, plist = agent_file(), _plist(_command())
    _touch_private(log_file())
    loaded = _is_loaded(launchctl)
    if loaded and file.is_file() and file.read_bytes() == plist:
        return
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(plist)
    file.chmod(0o600)
    if loaded:
        launchctl("bootout", _service())
    launchctl("enable", _service())  # one disabled by hand would not load
    for tries_left in reversed(range(LOAD_TRIES if loaded else 1)):
        code, output = launchctl("bootstrap", _domain(), str(file))
        if code == 0:
            return
        if tries_left:  # launchd is still ending the old one
            clock.sleep(1)
    raise ScheduleError(f"launchd did not take {file}: {output}")


def uninstall(launchctl: Launchctl) -> None:
    agent_file().unlink(missing_ok=True)
    if _is_loaded(launchctl):
        code, output = launchctl("bootout", _service())
        if code not in (0, 36):  # 36: launchd is ending it
            raise ScheduleError(f"launchd did not stop {LABEL}: {output}")


def problem(launchctl: Launchctl) -> str | None:
    """Why the agent whose file is there does not run."""
    try:
        command = plistlib.loads(agent_file().read_bytes())["ProgramArguments"][0]
    except Exception:  # plistlib raises whatever its XML parser does
        return f"{agent_file()} cannot be read"
    if not Path(command).is_file():
        return f"{command} is gone"
    return None if _is_loaded(launchctl) else "macOS has not loaded it"


def mark_run() -> None:
    _touch_private(_last_run_file())


def last_run() -> datetime | None:
    try:
        return datetime.fromtimestamp(_last_run_file().stat().st_mtime).astimezone()
    except FileNotFoundError:
        return None


def _last_run_file() -> Path:
    return state_dir() / "run-due.last"


def _touch_private(file: Path) -> None:
    file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    file.touch(mode=0o600)
    file.chmod(0o600)


def _command() -> Path:
    """The installed command, by its full path: launchd has no PATH to look in."""
    environment = Path(sys.prefix)
    # Caches carry this tag, and an environment uv made carries its own.
    if any((folder / "CACHEDIR.TAG").exists() for folder in environment.parents):
        raise ScheduleError(
            "this postbundle runs from a temporary cache, as uvx does, and would be gone one day. "
            "Install it: uv tool install postbundle, then run: postbundle schedule install"
        )
    command = environment / "bin" / "postbundle"
    if not command.is_file():
        raise ScheduleError(f"there is no postbundle command at {command}")
    return command


def _plist(command: Path) -> bytes:
    log = str(log_file().absolute())
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": [str(command), "run-due", "--from-launchd"],
            # launchd does not see the shell's settings: without these it may use another journal.
            "EnvironmentVariables": {
                "XDG_CONFIG_HOME": str(config_dir().parent.absolute()),
                "XDG_STATE_HOME": str(state_dir().parent.absolute()),
            },
            "StartInterval": INTERVAL_SECONDS,
            "RunAtLoad": True,
            "StandardOutPath": log,
            "StandardErrorPath": log,
            "Umask": 0o077,
        }
    )


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _service() -> str:
    return f"{_domain()}/{LABEL}"


def _is_loaded(launchctl: Launchctl) -> bool:
    return launchctl("print", _service())[0] == 0
