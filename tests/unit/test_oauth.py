"""The loopback listener of a login."""

import socket
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen

import pytest

from postbundle.oauth import ask_permission
from postbundle.ports import PublishError


def _answer(url: str, **answer: str) -> None:
    asked = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}
    query = urlencode({"state": asked["state"]} | answer)
    with urlopen(f"{asked['redirect_uri']}/?{query}"):
        pass


def test_an_answer_with_another_state_is_ignored() -> None:
    def browser(url: str) -> None:
        for forged in ({"state": "guess"}, {"state": ""}):
            with pytest.raises(HTTPError):
                _answer(url, code="forged", **forged)
        _answer(url, code="real")

    assert ask_permission("https://example.com/auth", {}, browser).code == "real"


def test_an_idle_connection_does_not_block_the_login() -> None:
    idle: list[socket.socket] = []

    def browser(url: str) -> None:
        port = urlsplit(parse_qs(urlsplit(url).query)["redirect_uri"][0]).port
        idle.append(socket.create_connection(("127.0.0.1", port or 0)))
        _answer(url, code="real")

    assert ask_permission("https://example.com/auth", {}, browser).code == "real"
    idle[0].close()


def test_a_refused_login_and_an_unfinished_one_say_so() -> None:
    with pytest.raises(PublishError, match="access_denied"):
        ask_permission(
            "https://example.com/auth", {}, lambda url: _answer(url, error="access_denied")
        )
    with pytest.raises(PublishError, match="nobody finished"):
        ask_permission("https://example.com/auth", {}, lambda url: None, timeout_seconds=0.05)
