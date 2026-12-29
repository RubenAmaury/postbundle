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


def test_validate_and_plan_accept_the_sample_bundle(
    postbundle_bin: str, sample_bundle: Path, sample_config_home: Path
) -> None:
    env = os.environ | {"XDG_CONFIG_HOME": str(sample_config_home)}
    for command in ("validate", "plan"):
        result = subprocess.run(
            [postbundle_bin, command, str(sample_bundle)], capture_output=True, text=True, env=env
        )
        assert (result.returncode, result.stderr) == (0, ""), result.stdout


def test_validate_refuses_a_playlist_disguised_as_a_video(
    postbundle_bin: str, tmp_path: Path, sample_config_home: Path
) -> None:
    (tmp_path / "evil.mp4").write_text(
        "#EXTM3U\n#EXTINF:1,\nhttp://127.0.0.1:9/x.ts\n#EXT-X-ENDLIST\n"
    )
    (tmp_path / "post.yaml").write_text(
        "id: a\nassets: {a: {path: evil.mp4}}\n"
        'posts: [{asset: a, account: "youtube:es", title: T}]\n'
    )
    env = os.environ | {"XDG_CONFIG_HOME": str(sample_config_home)}
    result = subprocess.run(
        [postbundle_bin, "validate", str(tmp_path)], capture_output=True, text=True, env=env
    )
    assert result.returncode == 1
    assert "asset_unreadable" in result.stdout
