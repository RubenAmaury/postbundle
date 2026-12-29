import os
import stat
from pathlib import Path

import pytest
from fake_instagram import CONFIG, PAGE_TOKEN, FakeInstagram, instagram_at
from fake_server import FakeClock, MemoryTokens
from fake_tiktok import FakeTikTok, tiktok_at, without_secrets
from fake_youtube import REFRESH_TOKEN, FakeYouTube, youtube_at

from postbundle import wiring
from postbundle.cli import main
from postbundle.config import config_file
from postbundle.instagram import Instagram
from postbundle.youtube import YouTube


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


def _bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, title: str) -> str:
    """A bundle with one video, and an `ffprobe` that calls it a 10-second 1080p MP4."""
    _fake_ffprobe(tmp_path / "bin")
    (tmp_path / "bin" / "ffprobe").write_text(
        """#!/bin/sh
echo '{"streams": [{"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080}],
       "format": {"format_name": "mov,mp4", "duration": "10"}}'
"""
    )
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    (tmp_path / "config" / "postbundle").mkdir(parents=True)
    (tmp_path / "config" / "postbundle" / "config.toml").write_text("[accounts.youtube.es]")
    (tmp_path / "long.mp4").touch()
    (tmp_path / "post.yaml").write_text(
        "id: launch\nassets: {long: {path: long.mp4}}\n"
        f'posts: [{{asset: long, account: "youtube:es", title: "{title}", mode: scheduled, '
        "publish_at: 2035-01-15T09:00:00-05:00, made_for_kids: false, paid_placement: false}]"
    )
    return str(tmp_path)


def test_validate_and_plan_print_a_valid_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bundle = _bundle(tmp_path, monkeypatch, "Launch")
    assert main(["validate", bundle]) == 0
    assert capsys.readouterr().out == "valid\n"

    assert main(["plan", bundle]) == 0
    out = capsys.readouterr().out
    assert "long -> youtube:es  scheduled  2035-01-15T09:00:00-05:00" in out
    assert "title: Launch" in out


def test_validate_and_plan_print_each_error_and_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bundle = _bundle(tmp_path, monkeypatch, "x" * 101)
    for command in ("validate", "plan"):
        assert main([command, bundle]) == 1
        assert "error  long -> youtube:es  title_length: " in capsys.readouterr().out


def test_plan_prints_no_terminal_control_sequences(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["plan", _bundle(tmp_path, monkeypatch, r"a\e[2Jb\nc")]) == 0
    assert "title: a?[2Jb\n      c\n" in capsys.readouterr().out


def _connect(monkeypatch: pytest.MonkeyPatch, fake: FakeYouTube, tokens: MemoryTokens) -> None:
    """Points the command at a fake YouTube, with `youtube:es` in the config."""
    config_file().write_text('[accounts.youtube.es]\nclient_id = "client-id"\n')

    def youtube() -> YouTube:
        return youtube_at(fake.url, config_file(), tokens, FakeClock())

    monkeypatch.setattr("postbundle.wiring.youtube", youtube)
    monkeypatch.setattr("postbundle.wiring.tiktok", lambda: None)
    monkeypatch.setattr("postbundle.wiring.instagram", lambda: None)


def test_auth_connects_an_account_and_post_and_status_print_its_posts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bundle = _bundle(tmp_path, monkeypatch, "Launch")
    (tmp_path / "long.mp4").write_bytes(b"video")
    manifest = tmp_path / "post.yaml"
    tokens = MemoryTokens()
    with FakeYouTube() as fake:
        _connect(monkeypatch, fake, tokens)
        monkeypatch.setattr("webbrowser.open", fake.browser())

        assert main(["doctor"]) == 1
        out = capsys.readouterr().out
        assert "fail  youtube:es login" in out
        assert "run postbundle auth youtube --account es" in out

        assert main(["auth", "youtube", "--account", "es"]) == 0
        assert "youtube:es now posts to Sample channel" in capsys.readouterr().out
        assert tokens.tokens == {"youtube:es": REFRESH_TOKEN}

        assert main(["doctor"]) == 0
        printed = capsys.readouterr().out
        assert "pass  youtube:es login" in printed
        assert "pass  youtube:es daily limit\n      Google gives a project 100" in printed

        text = manifest.read_text()
        manifest.write_text(text.replace("2035-", "2025-"))
        assert main(["post", bundle]) == 1
        assert "error  long -> youtube:es  date_in_the_past" in capsys.readouterr().out
        assert fake.uploads == []

        manifest.write_text(text)
        assert main(["post", bundle]) == 0
        printed = capsys.readouterr().out
        assert printed.startswith("long.mp4 -> youtube:es  scheduled  2035-01-15T09:00:00-05:00\n")
        assert "https://studio.youtube.com/video/video-0/edit" in printed
        assert "ai_generated is not declared" in printed

        assert main(["status", bundle]) == 0
        assert capsys.readouterr().out == printed


def test_auth_instagram_then_post_holds_and_publish_sends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bundle = _bundle(tmp_path, monkeypatch, "Launch")
    (tmp_path / "long.mp4").write_bytes(b"video")
    (tmp_path / "post.yaml").write_text(
        "id: launch\nassets: {long: {path: long.mp4}}\n"
        'posts: [{asset: long, account: "instagram:brand", ai_generated: true}]'
    )
    config_file().write_text(CONFIG)
    tokens = MemoryTokens()
    opened: list[str] = []
    with FakeInstagram() as fake:

        def instagram() -> Instagram:
            return instagram_at(fake.url, config_file(), tokens, FakeClock())

        monkeypatch.setattr(wiring, "instagram", instagram)
        monkeypatch.setattr(wiring, "youtube", lambda: None)
        monkeypatch.setattr(wiring, "tiktok", lambda: None)
        log_in = fake.log_in()
        monkeypatch.setattr("webbrowser.open", opened.append)
        monkeypatch.setattr("builtins.input", lambda prompt: log_in(opened[-1]))

        assert main(["auth", "instagram", "--account", "brand"]) == 0
        assert "instagram:brand now posts to brand.official" in capsys.readouterr().out
        assert tokens.tokens == {"instagram:brand": PAGE_TOKEN}
        assert main(["doctor"]) == 0
        printed = capsys.readouterr().out
        assert "pass  instagram:brand login" in printed
        assert "2 of 50 posts used" in printed

        assert main(["post", bundle]) == 0
        assert capsys.readouterr().out.startswith("long.mp4 -> instagram:brand  held\n")
        assert main(["publish", "launch/long.mp4@instagram:brand"]) == 0
        printed = capsys.readouterr().out
        assert "public\n      https://www.instagram.com/reel/900/" in printed
        assert main(["status", bundle]) == 0
        assert capsys.readouterr().out == printed
        assert main(["publish", "nothing"]) == 1


def test_auth_says_what_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _bundle(tmp_path, monkeypatch, "Launch")
    with FakeYouTube() as fake:
        _connect(monkeypatch, fake, MemoryTokens())
        config_file().write_text("[accounts.youtube.es]")
        assert main(["auth", "youtube", "--account", "es"]) == 1
    assert "client_id" in capsys.readouterr().out


def test_doctor_fails_a_broken_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _bundle(tmp_path, monkeypatch, "Launch")
    config_file().write_text("not toml")
    assert main(["doctor"]) == 1
    assert "fail  config file" in capsys.readouterr().out


def test_a_tiktok_draft_goes_to_the_inbox_and_status_shows_what_to_paste(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bundle = _bundle(tmp_path, monkeypatch, "Launch")
    (tmp_path / "long.mp4").write_bytes(b"video")
    (tmp_path / "post.yaml").write_text(
        "id: launch\nassets: {long: {path: long.mp4}}\n"
        'posts: [{asset: long, account: "tiktok:brand", ai_generated: true, '
        'description: "First line #launch\\nsecond line"}]'
    )
    config_file().write_text(
        '[accounts.tiktok.brand]\nclient_key = "client-key"\nclient_secret = "client-secret"\n'
    )
    tokens = MemoryTokens()
    with FakeTikTok() as fake:
        monkeypatch.setattr(
            "postbundle.wiring.tiktok",
            lambda: tiktok_at(fake.url, config_file(), tokens, FakeClock()),
        )
        monkeypatch.setattr("postbundle.wiring.youtube", lambda: None)
        monkeypatch.setattr("postbundle.wiring.instagram", lambda: None)
        monkeypatch.setattr("webbrowser.open", fake.browser())

        assert main(["auth", "tiktok", "--account", "brand"]) == 0
        assert "tiktok:brand now posts to Sample creator" in capsys.readouterr().out
        assert main(["doctor"]) == 0
        assert "pass  tiktok:brand login" in capsys.readouterr().out

        assert main(["post", bundle]) == 0
        printed = capsys.readouterr().out
        assert printed.startswith("long.mp4 -> tiktok:brand  draft\n")
        assert "      Caption to paste:\n      First line #launch\n      second line\n" in printed
        assert "AI-generated content" in printed

        assert main(["status", bundle]) == 0
        assert capsys.readouterr().out == printed
        assert main(["post", bundle]) == 0
        assert len(fake.uploads) == 1
        journal = (tmp_path / "state" / "postbundle" / "journal.db").read_bytes()
        assert without_secrets(printed + journal.decode(errors="replace"))
