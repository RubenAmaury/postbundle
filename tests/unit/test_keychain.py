from collections.abc import Callable

import pytest
from keyring.errors import KeyringLocked

from postbundle import keychain
from postbundle.ports import PublishError


class FakeKeyring:
    items: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.items.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.items[service, username] = password


class LockedKeyring:
    def get_password(self, *_: str) -> str | None:
        raise KeyringLocked("the user said no")

    set_password = get_password


def test_tokens_are_kept_per_account(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(keychain, "Keyring", FakeKeyring)
    keychain.Keychain().set("youtube:es", "one")
    assert keychain.Keychain().get("youtube:es") == "one"
    assert keychain.Keychain().get("youtube:en") is None


def test_a_locked_keychain_is_a_publish_error_without_the_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(keychain, "Keyring", LockedKeyring)
    tokens = keychain.Keychain()
    calls: list[Callable[[], object]] = [
        lambda: tokens.get("youtube:es"),
        lambda: tokens.set("youtube:es", "secret-token"),
    ]
    for call in calls:
        with pytest.raises(PublishError, match="youtube:es: the user said no") as raised:
            call()
        assert "secret-token" not in str(raised.value)
