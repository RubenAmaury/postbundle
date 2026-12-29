"""A local stand-in for Meta's login, Graph API and upload host: it keeps what it was sent."""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from fake_server import FakeClock, FakeServer, MemoryTokens, Request

from postbundle.instagram import GRAPH_VERSION, Instagram

PAGE_TOKEN = "fake-page-token"
CONFIG = '[accounts.instagram.brand]\napp_id = "11"\napp_secret = "app-secret"\nconfig_id = "22"\n'
Answer = tuple[int, Any, dict[str, str]]


@dataclass
class Container:
    fields: dict[str, str]
    data: bytes = b""
    size_bytes: int | None = None
    status: str = "FINISHED"  # once it has what it needs
    polls_left: int = 1  # answers IN_PROGRESS this many times first


@dataclass
class FakeInstagram(FakeServer):
    pages: list[tuple[str, str | None]] = field(  # each Page's token, its Instagram username
        default_factory=lambda: [("other-page-token", None), (PAGE_TOKEN, "brand.official")]
    )
    token_works: bool = True
    containers: list[Container] = field(default_factory=list)
    published: list[int] = field(default_factory=list)  # containers, in order
    keep_bytes: int | None = None  # the next upload is cut after this many
    login: dict[str, str] = field(default_factory=dict)

    def answer(self, request: Request) -> Answer:
        path = request.path.removeprefix(f"/{GRAPH_VERSION}")
        if path == "/oauth/access_token":
            return self._token(request.form)
        token = request.headers.get("authorization", "").removeprefix("OAuth ")
        if path == "/me/accounts" and token == "long-user-token":
            pages = [
                {"name": f"Page {index}", "access_token": page_token}
                | ({"instagram_business_account": self._user(name)} if name else {})
                for index, (page_token, name) in enumerate(self.pages)
            ]
            return 200, {"data": pages}, {}
        if token != PAGE_TOKEN or not self.token_works:
            return graph_error(190, f"Error validating access token {token}")
        name = dict(self.pages)[token]
        if request.method == "POST" and path.startswith("/ig-api-upload/"):
            return self._upload(int(path.rpartition("/")[2]), request)
        match request.method, path:
            case "GET", "/me":
                return 200, {"id": "7", "instagram_business_account": self._user(str(name))}, {}
            case "GET", "/33/content_publishing_limit":
                assert request.query == {"fields": "quota_usage,config"}
                config = {"quota_total": 50, "quota_duration": 86400}
                return 200, {"data": [{"quota_usage": 2, "config": config}]}, {}
            case "POST", "/33/media":
                self.containers.append(Container(request.form))
                return 200, {"id": str(len(self.containers) - 1)}, {}
            case "POST", "/33/media_publish":
                index = int(request.form["creation_id"])
                container = self.containers[index]
                if container.status != "FINISHED":
                    return graph_error(9007, "The media is not ready for publishing")
                container.status = "PUBLISHED"
                self.published.append(index)
                return 200, {"id": f"90{index}"}, {}
            case "GET", media if media.startswith("/90"):
                return 200, {"permalink": f"https://www.instagram.com/reel/{media[1:]}/"}, {}
            case "GET", container_path if re.fullmatch(r"/\d+", container_path):
                return self._state(self.containers[int(container_path[1:])])
        return graph_error(100, "no such method")

    def _user(self, name: str) -> dict[str, str]:
        return {"id": "33", "username": name}

    def _state(self, container: Container) -> Answer:
        uploading = {"uploading_phase": {"bytes_transferred": len(container.data)}}
        complete = "image_url" in container.fields or len(container.data) == container.size_bytes
        status = container.status
        if status == "FINISHED" and (not complete or container.polls_left):
            container.polls_left -= complete
            status = "IN_PROGRESS"
        return 200, {"status_code": status, "status": "a detail", "video_status": uploading}, {}

    def _upload(self, index: int, request: Request) -> Answer:
        container = self.containers[index]
        container.size_bytes = int(request.headers["file_size"])
        assert int(request.headers["offset"]) == len(container.data)
        assert len(request.body) == container.size_bytes - len(container.data)
        keep_bytes, self.keep_bytes = self.keep_bytes, None
        container.data += request.body[:keep_bytes]
        if keep_bytes is not None:
            return 503, None, {}
        return 200, {"success": True, "message": "Upload successful."}, {}

    def _token(self, form: dict[str, str]) -> Answer:
        if (form["client_id"], form["client_secret"]) != ("11", "app-secret"):
            return graph_error(101, f"Error validating client secret {form['client_secret']}")
        if form.get("grant_type") == "fb_exchange_token":
            assert form["fb_exchange_token"] == "short-user-token"
            return 200, {"access_token": "long-user-token", "expires_in": 5183944}, {}
        if (form["code"], form["redirect_uri"]) != ("the-code", self.login.get("redirect_uri")):
            return graph_error(100, f"Invalid verification code {form['code']}")
        return 200, {"access_token": "short-user-token", "expires_in": 5000}, {}

    def log_in(self, **changes: str) -> Callable[[str], str]:
        """A creator who allows the login and copies the address. `changes` go into it."""

        def browser(url: str) -> str:
            self.login = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}
            answer = {"code": "the-code", "state": self.login["state"]} | changes
            return f"{self.login['redirect_uri']}?{urlencode(answer)}#_=_\n"

        return browser


def graph_error(code: int, message: str, status: int = 400) -> Answer:
    return status, {"error": {"message": message, "type": "OAuthException", "code": code}}, {}


def instagram_at(url: str, config: Path, tokens: MemoryTokens, clock: FakeClock) -> Instagram:
    """The real adapter against a fake server at `url`."""
    return Instagram(config, tokens, clock, graph_url=url, upload_url=url, auth_url=f"{url}/dialog")


def without_secret(text: str) -> bool:
    return not re.search(r"fake-page|user-token|the-code|app-secret", text)
