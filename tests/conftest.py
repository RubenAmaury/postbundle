import os
import sys
import tomllib
from pathlib import Path

import pytest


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
