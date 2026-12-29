"""The production TokenStore: the macOS keychain."""

from keyring.backends.macOS import Keyring
from keyring.errors import KeyringError

from postbundle.ports import PublishError

SERVICE = "postbundle"


class Keychain:
    def __init__(self) -> None:
        # The macOS backend by name: keyring's own pick can be configured to a plain-text file.
        self._keyring = Keyring()  # type: ignore[no-untyped-call]

    def get(self, account: str) -> str | None:
        try:
            token: str | None = self._keyring.get_password(SERVICE, account)
        except KeyringError as error:
            raise PublishError(f"cannot read the token of {account}: {error}") from error
        return token

    def set(self, account: str, token: str) -> None:
        try:
            self._keyring.set_password(SERVICE, account, token)
        except KeyringError as error:
            raise PublishError(f"cannot store the token of {account}: {error}") from error
