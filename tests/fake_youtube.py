"""A local stand-in for Google's login and the YouTube Data API: it keeps what it was sent."""

import base64
import hashlib
import json
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen

from postbundle.youtube import SCOPE, YouTube

REFRESH_TOKEN = "fake-refresh-token"
MIB = 1024 * 1024


@dataclass
class Request:
    method: str
    path: str
    query: dict[str, str]
    headers: dict[str, str]
    body: bytes

    @property
    def json(self) -> Any:
        return json.loads(self.body)

    @property
    def form(self) -> dict[str, str]:
        return {key: values[0] for key, values in parse_qs(self.body.decode()).items()}


@dataclass
class Upload:
    resource: Any
    size_bytes: int
    data: bytes = b""
    video_id: str | None = None


# An answer the next matching request gets instead of the real one: a status and a JSON body,
# "drop" (the connection dies with the request unread by YouTube) or "lose" (it dies after YouTube
# took it).
Fault = tuple[int, Any] | str


@dataclass
class FakeYouTube:
    channel: str | None = "Sample channel"
    granted_scope: str = SCOPE
    refresh_token_works: bool = True
    requests: list[Request] = field(default_factory=list)
    uploads: list[Upload] = field(default_factory=list)
    playlist: list[tuple[str, str]] = field(default_factory=list)
    logins: dict[str, dict[str, str]] = field(default_factory=dict)  # code -> what was asked
    faults: list[tuple[str, Fault]] = field(default_factory=list)  # "METHOD /path-part", answer
    session_url: str | None = None  # where uploads go instead of here
    expired: set[int] = field(default_factory=set)  # upload sessions that are over
    access_token: int = 0

    def __enter__(self) -> "FakeYouTube":
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _handle(self) -> None:
                url = urlsplit(self.path)
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                query = {key: values[0] for key, values in parse_qs(url.query).items()}
                headers = {key.lower(): value for key, value in self.headers.items()}
                request = Request(self.command, url.path, query, headers, body)
                fake.requests.append(request)
                fault = fake.take_fault(request)
                if fault == "drop":
                    self.close_connection = True
                    return
                status, answer, extra = (
                    (fault[0], fault[1], {}) if isinstance(fault, tuple) else fake.answer(request)
                )
                if fault == "lose":
                    self.close_connection = True
                    return
                payload = json.dumps(answer).encode() if answer is not None else b""
                self.send_response(status)
                for name, value in extra.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = do_PUT = _handle

            def log_message(self, format: str, *args: object) -> None: ...

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        self._server.shutdown()
        self._server.server_close()

    def take_fault(self, request: Request) -> Fault | None:
        for index, (match, fault) in enumerate(self.faults):
            method, part = match.split(" ")
            if request.method == method and part in request.path:
                del self.faults[index]
                return fault
        return None

    def sent(self, match: str) -> list[Request]:
        method, part = match.split(" ")
        return [r for r in self.requests if r.method == method and part in r.path]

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


def error(status: int, reason: str, message: str) -> tuple[int, Any]:
    """An error answer of the API."""
    details = [{"reason": reason, "message": message}]
    return status, {"error": {"code": status, "message": message, "errors": details}}


class MemoryTokens:
    def __init__(self, **tokens: str) -> None:
        self.tokens = {f"youtube:{name}": token for name, token in tokens.items()}

    def get(self, account: str) -> str | None:
        return self.tokens.get(account)

    def set(self, account: str, token: str) -> None:
        self.tokens[account] = token


class FakeClock:
    def __init__(self) -> None:
        self.waits_seconds: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.waits_seconds.append(seconds)


def youtube_at(url: str, config: Path, tokens: MemoryTokens, clock: FakeClock) -> YouTube:
    """The real adapter against a fake server at `url`."""
    return YouTube(
        config, tokens, clock, api_url=url, auth_url=f"{url}/auth", token_url=f"{url}/token"
    )


def without_token(text: str) -> bool:
    return not re.search(r"access-\d|fake-refresh|the-code|client-secret", text)
