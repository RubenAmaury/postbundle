"""`schedule` and doctor's check, with a fake launchctl and a temporary home folder."""

import os
import plistlib
import stat
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from fake_server import FakeClock

from postbundle import wiring
from postbundle.cli import main


class FakeLaunchctl:
    """Knows what is loaded. A bootstrap right after a bootout is refused `busy` times."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.loaded: bytes | None = None
        self.busy, self.refuses = 0, False

    def __call__(self, *arguments: str) -> tuple[int, str]:
        self.calls.append(arguments)
        domain = f"gui/{os.getuid()}"
        service = f"{domain}/postbundle.run-due"
        match arguments:
            case ("print", target) if target == service:
                return (0, "") if self.loaded else (113, "Could not find service")
            case ("enable", target) if target == service:
                return 0, ""
            case ("bootout", target) if target == service:
                self.loaded = None
                return 0, ""
            case ("bootstrap", target, plist) if target == domain:
                if self.busy or self.refuses:
                    self.busy -= 1
                    return 5, "Bootstrap failed: 5: Input/output error"
                self.loaded = Path(plist).read_bytes()
                return 0, ""
        raise AssertionError(arguments)

    def ran(self, command: str) -> int:
        return [call[0] for call in self.calls].count(command)


@pytest.fixture
def launchctl(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeLaunchctl]:
    fake = FakeLaunchctl()
    monkeypatch.setattr(wiring, "launchctl", fake)
    monkeypatch.setattr(wiring, "SystemClock", FakeClock)
    yield fake


def agent() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / "postbundle.run-due.plist"


def test_install_writes_a_private_agent_that_runs_run_due_and_loads_it(
    launchctl: FakeLaunchctl, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["schedule", "install"]) == 0
    assert "every 5 minutes" in capsys.readouterr().out
    state = Path(os.environ["XDG_STATE_HOME"])
    log = state / "postbundle" / "run-due.log"
    assert plistlib.loads(agent().read_bytes()) == {
        "Label": "postbundle.run-due",
        "ProgramArguments": [f"{sys.prefix}/bin/postbundle", "run-due", "--from-launchd"],
        "EnvironmentVariables": {
            "XDG_CONFIG_HOME": os.environ["XDG_CONFIG_HOME"],
            "XDG_STATE_HOME": str(state),
        },
        "StartInterval": 300,
        "RunAtLoad": True,
        "StandardOutPath": str(log),
        "StandardErrorPath": str(log),
        "Umask": 0o077,
    }
    assert launchctl.loaded == agent().read_bytes()
    assert stat.S_IMODE(agent().stat().st_mode) == stat.S_IMODE(log.stat().st_mode) == 0o600
    assert stat.S_IMODE(log.parent.stat().st_mode) == 0o700


def test_install_and_uninstall_can_be_repeated(launchctl: FakeLaunchctl) -> None:
    assert main(["schedule", "uninstall"]) == 0
    assert main(["schedule", "install"]) == main(["schedule", "install"]) == 0
    assert (launchctl.ran("bootstrap"), launchctl.ran("bootout")) == (1, 0)
    assert main(["schedule", "uninstall"]) == main(["schedule", "uninstall"]) == 0
    assert launchctl.loaded is None and not agent().exists()


def test_install_replaces_an_agent_with_other_settings(
    launchctl: FakeLaunchctl, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert main(["schedule", "install"]) == 0
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / 'a </string>"&'))
    launchctl.busy = 2  # launchd takes a moment to let the old one go
    assert main(["schedule", "install"]) == 0
    assert launchctl.loaded and launchctl.loaded == agent().read_bytes()
    environment = plistlib.loads(launchctl.loaded)["EnvironmentVariables"]
    assert environment["XDG_CONFIG_HOME"] == str(tmp_path / 'a </string>"&')


def test_install_says_why_launchd_did_not_take_it(
    launchctl: FakeLaunchctl, capsys: pytest.CaptureFixture[str]
) -> None:
    launchctl.refuses = True
    assert main(["schedule", "install"]) == 1
    assert "Input/output error" in capsys.readouterr().out


def test_install_refuses_a_command_that_can_vanish(
    launchctl: FakeLaunchctl,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    command = tmp_path / "cache" / "archive-v0" / "x" / "bin" / "postbundle"
    command.parent.mkdir(parents=True)
    command.touch()
    (tmp_path / "cache" / "CACHEDIR.TAG").touch()
    monkeypatch.setattr(sys, "prefix", str(command.parents[1]))
    assert main(["schedule", "install"]) == 1
    assert "uv tool install postbundle" in capsys.readouterr().out
    assert launchctl.calls == [] and not agent().exists()


def test_the_agents_command_runs_with_only_what_launchd_gives_it(
    launchctl: FakeLaunchctl, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["schedule", "install"]) == 0
    capsys.readouterr()
    assert main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "pass  scheduler\n      installed; it has not run yet" in out

    plist = plistlib.loads(agent().read_bytes())
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(Path.home())}
    run = subprocess.run(
        plist["ProgramArguments"],
        env=env | plist["EnvironmentVariables"],
        cwd="/",
        capture_output=True,
        text=True,
    )
    assert (run.returncode, run.stdout, run.stderr) == (0, "", "")  # the log stays small
    main(["doctor"])
    assert "pass  scheduler\n      installed; it last ran at 20" in capsys.readouterr().out


def test_run_due_by_hand_says_so_and_does_not_count_as_the_agents_run(
    launchctl: FakeLaunchctl, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(wiring, "publishers", lambda: {})
    assert main(["schedule", "install"]) == main(["run-due"]) == 0
    assert "nothing is due" in capsys.readouterr().out
    main(["doctor"])
    assert "it has not run yet" in capsys.readouterr().out


def test_doctor_tells_an_agent_that_cannot_run(
    launchctl: FakeLaunchctl, capsys: pytest.CaptureFixture[str]
) -> None:
    def scheduler() -> str:
        capsys.readouterr()
        main(["doctor"])
        return capsys.readouterr().out.partition("  scheduler\n")[0][-4:]

    assert scheduler() == "pass"  # not installed: only dated Instagram posts need it
    assert launchctl.calls == []
    main(["schedule", "install"])
    launchctl.loaded = None
    assert scheduler() == "fail"
    launchctl.loaded = b"x"
    plist = plistlib.loads(agent().read_bytes())
    plist["ProgramArguments"][0] = "/gone/postbundle"
    agent().write_bytes(plistlib.dumps(plist))
    assert scheduler() == "fail"
    agent().write_text("not a plist")
    assert scheduler() == "fail"
