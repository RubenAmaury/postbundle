"""A local stand-in for TikTok's login and its Content Posting API: it keeps what it was sent."""

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen

from fake_server import FakeClock, FakeServer, MemoryTokens, Request

from postbundle.tiktok import TikTok

MIB = 1024 * 1024
INBOX_PATH = "/v2/post/publish/inbox/video/init/"
STATUS_PATH = "/v2/post/publish/status/fetch/"


@dataclass
class Upload:
    size_bytes: int
    chunk_bytes: int
    chunk_count: int
    data: bytes = b""
    chunks: int = 0
    content_type: str = ""
    status: str = "PROCESSING_UPLOAD"
    fail_reason: str = ""


@dataclass
class FakeTikTok(FakeServer):
    granted_scope: str = "user.info.basic,video.upload"
    refresh_token: str = "refresh-0"  # the only one that works
    access_token: int = 0
    uploads: list[Upload] = field(default_factory=list)
    logins: dict[str, dict[str, str]] = field(default_factory=dict)  # code -> what was asked
    upload_host: str | None = None  # where uploads go instead of here
    expired: set[int] = field(default_factory=set)  # uploads whose address is over
    forgotten: set[int] = field(default_factory=set)  # uploads whose publish ID it does not know
    polls_until_inbox: int = 0  # how often a whole video is still being processed
    fail_reason: str = ""  # why it turns the video down once it has it all

    def answer(self, request: Request) -> tuple[int, Any, dict[str, str]]:
        if request.path == "/v2/oauth/token/":
            return *self._token(request.form), {}
        if request.path.startswith("/video/"):
            return self._put(int(request.query["upload_id"]), request)
        if request.headers.get("authorization") != f"Bearer access-{self.access_token}":
            return *error(401, "access_token_invalid", "The access token is invalid."), {}
        match request.method, request.path:
            case "GET", "/v2/user/info/":
                assert request.query == {"fields": "display_name"}
                return *ok({"user": {"display_name": "Sample creator"}}), {}
            case "POST", path if path == INBOX_PATH:
                source = request.json["source_info"]
                assert source["source"] == "FILE_UPLOAD"
                size, chunk = source["video_size"], source["chunk_size"]
                count = source["total_chunk_count"]
                assert count == size // chunk and 1 <= count <= 1000
                assert chunk == size or 5_000_000 <= chunk <= 64_000_000
                self.uploads.append(Upload(size, chunk, count))
                index = len(self.uploads) - 1
                host = self.upload_host or self.url
                query = f"upload_id={index}&upload_token=secret-upload-token"
                return *ok(
                    {"publish_id": publish_id(index), "upload_url": f"{host}/video/?{query}"}
                ), {}
            case "POST", path if path == STATUS_PATH:
                index = int(request.json["publish_id"].rpartition(".")[2])
                if index in self.forgotten:
                    return *error(400, "invalid_publish_id", "The publish_id doesn't exist."), {}
                return *ok(self._status(self.uploads[index])), {}
        return *error(404, "not_found", "no such method"), {}

    def _put(self, index: int, request: Request) -> tuple[int, Any, dict[str, str]]:
        assert "authorization" not in request.headers, "an upload's address needs no token"
        upload = self.uploads[index]
        if index in self.expired:
            return 403, None, {}
        if len(upload.data) == upload.size_bytes:
            return 404, None, {}
        span, _, total = request.headers["content-range"].removeprefix("bytes ").partition("/")
        first, last = map(int, span.split("-"))
        assert int(total) == upload.size_bytes and len(request.body) == last - first + 1
        if first != len(upload.data):
            return 416, None, {}
        is_last = upload.chunks == upload.chunk_count - 1
        assert last + 1 == int(total) if is_last else len(request.body) == upload.chunk_bytes
        upload.data += request.body
        upload.chunks += 1
        upload.content_type = request.headers["content-type"]
        received = {"Content-Range": f"bytes 0-{last}/{total}"}
        return (201 if is_last else 206), None, received

    def _status(self, upload: Upload) -> dict[str, Any]:
        if len(upload.data) == upload.size_bytes and upload.status == "PROCESSING_UPLOAD":
            if self.fail_reason:
                upload.status, upload.fail_reason = "FAILED", self.fail_reason
            elif self.polls_until_inbox:
                self.polls_until_inbox -= 1
            else:
                upload.status = "SEND_TO_USER_INBOX"
        answer = {"status": upload.status, "uploaded_bytes": len(upload.data)}
        return answer | ({"fail_reason": upload.fail_reason} if upload.fail_reason else {})

    def _token(self, form: dict[str, str]) -> tuple[int, Any]:
        if (form.get("client_key"), form.get("client_secret")) != ("client-key", "client-secret"):
            return 400, {"error": "invalid_client", "error_description": "Unknown client."}
        if form["grant_type"] == "authorization_code":
            asked = self.logins.pop(form["code"], {})
            challenge = hashlib.sha256(form["code_verifier"].encode()).hexdigest()
            if (asked.get("code_challenge"), asked.get("redirect_uri")) != (
                challenge,
                form["redirect_uri"],
            ):
                return 400, {"error": "invalid_grant", "error_description": "Not the same login."}
        elif form["refresh_token"] != self.refresh_token:
            return 400, {"error": "invalid_grant", "error_description": "Refresh token expired."}
        self.access_token += 1
        self.refresh_token = f"refresh-{self.access_token}"
        return 200, {
            "access_token": f"access-{self.access_token}",
            "expires_in": 7200,
            "open_id": "open-id",
            "refresh_expires_in": 15552000,
            "refresh_token": self.refresh_token,
            "scope": self.granted_scope,
            "token_type": "Bearer",
        }

    def browser(self, **changes: str) -> Callable[[str], None]:
        """A browser whose user allows the login. `changes` go into the answer."""

        def open_browser(url: str) -> None:
            asked = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}
            # The addresses TikTok lets a desktop app register, with a wildcard port.
            assert re.fullmatch(r"http://127\.0\.0\.1:\d+/callback/", asked["redirect_uri"])
            self.logins["the-code"] = asked
            answer = {"code": "the-code", "state": asked["state"]} | changes
            with urlopen(f"{asked['redirect_uri']}?{urlencode(answer)}") as page:
                assert page.status == 200

        return open_browser


def publish_id(index: int) -> str:
    return f"v_inbox_file~v2.{index}"


def ok(data: Any) -> tuple[int, Any]:
    return 200, {"data": data, "error": {"code": "ok", "message": "", "log_id": "log"}}


def error(status: int, code: str, message: str) -> tuple[int, Any]:
    """An error answer of the API."""
    return status, {"data": {}, "error": {"code": code, "message": message, "log_id": "log"}}


def tiktok_at(url: str, config: Path, tokens: MemoryTokens, clock: FakeClock) -> TikTok:
    """The real adapter against a fake server at `url`."""
    return TikTok(config, tokens, clock, api_url=url, auth_url=f"{url}/auth")


def without_secrets(text: str) -> bool:
    return not re.search(r"access-\d|refresh-\d|the-code|client-secret|upload-token", text)
