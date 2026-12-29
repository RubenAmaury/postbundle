import os
import sys
import tomllib
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _never_touch_the_real_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The user's config, journal and keychain stay out of reach, also for commands we launch."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "no-config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))  # its LaunchAgents too

    class NoKeyring:
        def __init__(self) -> None:
            raise AssertionError("a test reached the real keychain")

    monkeypatch.setattr("postbundle.keychain.Keyring", NoKeyring)

    def no_launchctl(*_: str) -> None:
        raise AssertionError("a test reached the real launchd")

    monkeypatch.setattr("postbundle.wiring.launchctl", no_launchctl)


@pytest.fixture
def pyproject_version() -> str:
    pyproject = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())
    version: str = pyproject["project"]["version"]
    return version


@pytest.fixture
def postbundle_bin() -> str:
    """The command under test: $POSTBUNDLE_BIN (ci-local's fresh install), else this checkout's."""
    path = os.environ.get("POSTBUNDLE_BIN") or str(Path(sys.prefix) / "bin" / "postbundle")
    assert Path(path).is_file(), f"no postbundle command at {path}"
    return path


@pytest.fixture
def sample_bundle() -> Path:
    return Path(__file__).parents[1] / "examples" / "sample-bundle"


@pytest.fixture
def sample_config_home(tmp_path: Path) -> Path:
    """An $XDG_CONFIG_HOME with the accounts the sample bundle posts to."""
    config = tmp_path / "config-home" / "postbundle" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text((Path(__file__).parents[1] / "examples" / "config.toml").read_text())
    return config.parents[1]
