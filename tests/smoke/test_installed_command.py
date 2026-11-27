import os
import subprocess
from pathlib import Path


def test_version_runs(postbundle_bin: str, pyproject_version: str) -> None:
    result = subprocess.run([postbundle_bin, "version"], capture_output=True, text=True, check=True)
    assert result.stdout.strip() == pyproject_version


def test_doctor_runs_and_reports_each_check(postbundle_bin: str, tmp_path: Path) -> None:
    (tmp_path / "postbundle").mkdir()
    env = os.environ | {"XDG_CONFIG_HOME": str(tmp_path)}
    result = subprocess.run([postbundle_bin, "doctor"], capture_output=True, text=True, env=env)
    assert "pass  config directory" in result.stdout
    assert "ffprobe" in result.stdout
