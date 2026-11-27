import os
import stat
from pathlib import Path

import pytest

from postbundle.cli import main


def test_version_prints_the_package_version(
    pyproject_version: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["version"]) == 0
    assert capsys.readouterr().out.strip() == pyproject_version


def _fake_ffprobe(bin_dir: Path) -> None:
    bin_dir.mkdir()
    ffprobe = bin_dir / "ffprobe"
    ffprobe.write_text("#!/bin/sh\n")
    ffprobe.chmod(ffprobe.stat().st_mode | stat.S_IXUSR)


def test_doctor_passes_when_ffprobe_and_config_dir_are_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_ffprobe(tmp_path / "bin")
    (tmp_path / "config" / "postbundle").mkdir(parents=True)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    assert main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "pass  ffprobe" in out
    assert "pass  config directory" in out
    assert "fail" not in out


def test_doctor_fails_each_missing_check_with_a_fix_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    assert main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "fail  ffprobe" in out
    assert "brew install ffmpeg" in out
    assert "fail  config directory" in out
    assert f"mkdir -p {tmp_path / 'config' / 'postbundle'}" in out


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any directory")
def test_doctor_fails_an_unreadable_config_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config_dir = tmp_path / "config" / "postbundle"
    config_dir.mkdir(parents=True)
    config_dir.chmod(0)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    try:
        assert main(["doctor"]) == 1
    finally:
        config_dir.chmod(0o700)
    assert "fail  config directory" in capsys.readouterr().out
