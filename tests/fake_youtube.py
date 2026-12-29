"""A local stand-in for Google's login and the YouTube Data API: it keeps what it was sent."""

import base64
import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen

from fake_server import FakeClock, FakeServer, MemoryTokens, Request

from postbundle.youtube import SCOPE, YouTube

REFRESH_TOKEN = "fake-refresh-token"
MIB = 1024 * 1024


@dataclass
class Upload:
    resource: Any
    size_bytes: int
    data: bytes = b""
    video_id: str | None = None


@dataclass
class FakeYouTube(FakeServer):
    channel: str | None = "Sample channel"
    granted_scope: str = SCOPE
    refresh_token_works: bool = True
    uploads: list[Upload] = field(default_factory=list)
    playlist: list[tuple[str, str]] = field(default_factory=list)
    logins: dict[str, dict[str, str]] = field(default_factory=dict)  # code -> what was asked
    session_url: str | None = None  # where uploads go instead of here
    expired: set[int] = field(default_factory=set)  # upload sessions that are over
    access_token: int = 0
    processing: list[str] = field(default_factory=list)  # what the next questions get, then done
    thumbnails: dict[str, bytes] = field(default_factory=dict)

    def answer(self, request: Request) -> tuple[int, Any, dict[str, str]]:
        if request.path == "/token":
            return self._token(request.form)
        if request.headers.get("authorization") != f"Bearer access-{self.access_token}":
            return *error(401, "authError", "Invalid Credentials"), {}
        match request.method, request.path:
            case "GET", "/youtube/v3/channels":
                items = [{"snippet": {"title": self.channel}}] if self.channel else []
                return 200, {"items": items}, {}
            case "POST", "/upload/youtube/v3/videos":
                size_bytes = int(request.headers["x-upload-content-length"])
                self.uploads.append(Upload(request.json, size_bytes))
                location = self.session_url or f"{self.url}/session/{len(self.uploads) - 1}"
                return 200, None, {"Location": location}
            case "POST", "/upload/youtube/v3/thumbnails/set":
                assert request.query["uploadType"] == "media"
                self.thumbnails[request.query["videoId"]] = request.body
                return 200, {}, {}
            case "GET", "/youtube/v3/videos":
                state = self.processing.pop(0) if self.processing else "succeeded"
                return 200, {"items": [{"processingDetails": {"processingStatus": state}}]}, {}
            case "PUT", path if path.startswith("/session/"):
                return self._put(int(path.rpartition("/")[2]), request)
            case "GET", "/youtube/v3/playlistItems":
                key = (request.query["playlistId"], request.query["videoId"])
                return 200, {"items": [{} for item in self.playlist if item == key]}, {}
            case "POST", "/youtube/v3/playlistItems":
                snippet = request.json["snippet"]
                self.playlist.append((snippet["playlistId"], snippet["resourceId"]["videoId"]))
                return 200, {}, {}
        return *error(404, "notFound", "no such method"), {}

    def _put(self, index: int, request: Request) -> tuple[int, Any, dict[str, str]]:
        if index in self.expired:
            return 404, None, {}
        upload = self.uploads[index]
        span, _, total = request.headers["content-range"].removeprefix("bytes ").partition("/")
        assert int(total) == upload.size_bytes
        if span != "*":
            first, last = map(int, span.split("-"))
            assert len(request.body) == last - first + 1
            assert first == len(upload.data), "YouTube takes only contiguous bytes"
            assert last + 1 == int(total) or len(request.body) % (256 * 1024) == 0
            upload.data += request.body
        if len(upload.data) < upload.size_bytes:
            kept = {"Range": f"bytes=0-{len(upload.data) - 1}"} if upload.data else {}
            return 308, None, kept
        upload.video_id = f"video-{index}"
        return 201, {"id": upload.video_id, **upload.resource}, {}

    def _token(self, form: dict[str, str]) -> tuple[int, Any, dict[str, str]]:
        answer = {"token_type": "Bearer", "expires_in": 3599, "scope": self.granted_scope}
        if form["grant_type"] == "authorization_code":
            asked = self.logins.pop(form["code"], {})
            digest = hashlib.sha256(form["code_verifier"].encode()).digest()
            challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
            if (asked.get("code_challenge"), asked.get("redirect_uri")) != (
                challenge,
                form["redirect_uri"],
            ):
                return 400, {"error": "invalid_grant"}, {}
            answer["refresh_token"] = REFRESH_TOKEN
        elif not self.refresh_token_works or form["refresh_token"] != REFRESH_TOKEN:
            description = "Token has been expired or revoked."
            return 400, {"error": "invalid_grant", "error_description": description}, {}
        self.access_token += 1
        return 200, answer | {"access_token": f"access-{self.access_token}"}, {}

    def browser(self, **changes: str) -> Callable[[str], None]:
        """A browser whose user allows the login. `changes` go into the answer."""

        def open_browser(url: str) -> None:
            asked = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}
            self.logins["the-code"] = asked
            answer = {"code": "the-code", "state": asked["state"]} | changes
            with urlopen(f"{asked['redirect_uri']}/?{urlencode(answer)}") as page:
                assert page.status == 200

        return open_browser


def manual_steps(index: int) -> list[str]:
    """What the API cannot set on a video, as every post that is not made for kids says it."""
    studio = f"https://studio.youtube.com/video/video-{index}"
    return [
        "If you want an end screen (the video needs 25 seconds) or info cards, add them in Studio: "
        f"{studio}/editor",
        "If you want a pinned comment, write and pin it in Studio once the video is out (a private "
        f"one takes no comments): {studio}/comments",
    ]


def error(status: int, reason: str, message: str) -> tuple[int, Any]:
    """An error answer of the API."""
    details = [{"reason": reason, "message": message}]
    return status, {"error": {"code": status, "message": message, "errors": details}}


def youtube_at(url: str, config: Path, tokens: MemoryTokens, clock: FakeClock) -> YouTube:
    """The real adapter against a fake server at `url`."""
    return YouTube(
        config, tokens, clock, api_url=url, auth_url=f"{url}/auth", token_url=f"{url}/token"
    )


def without_token(text: str) -> bool:
    return not re.search(r"access-\d|fake-refresh|the-code|client-secret", text)
