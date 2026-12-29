"""The production adapters, for both doors."""

import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from postbundle.config import config_file
from postbundle.instagram import Instagram
from postbundle.keychain import Keychain
from postbundle.ports import Publisher
from postbundle.tiktok import TikTok
from postbundle.youtube import YouTube

if TYPE_CHECKING:  # `doctor` starts without pydantic
    from postbundle.manifest import Network


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


def youtube() -> YouTube:
    return YouTube(config_file(), Keychain(), SystemClock())


def instagram() -> Instagram:
    return Instagram(config_file(), Keychain(), SystemClock())


def tiktok() -> TikTok:
    return TikTok(config_file(), Keychain(), SystemClock())


def publishers() -> "dict[Network, Publisher]":
    return {"youtube": youtube(), "instagram": instagram(), "tiktok": tiktok()}
