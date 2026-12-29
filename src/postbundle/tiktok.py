"""The TikTok Publisher: drafts in the creator's TikTok inbox. Read in TikTok's docs on 2026-12-29:

- https://developers.tiktok.com/doc/login-kit-desktop
- https://developers.tiktok.com/docs/en/oauth-refresh-a-user-access-token
- https://developers.tiktok.com/doc/content-posting-api-reference-upload-video
- https://developers.tiktok.com/docs/en/content-posting-api-reference-send-video-file
- https://developers.tiktok.com/doc/content-posting-api-reference-get-video-status
"""

import fcntl
import hashlib
import json
import os
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO

import httpx2

from postbundle.config import ConfigError, read_accounts
from postbundle.http_client import Refused, is_the_networks, json_of, retry_after_seconds, send
from postbundle.oauth import ask_permission
from postbundle.ports import (
    Checkpoint,
    Clock,
    Created,
    OutcomeUnknown,
    PublishError,
    TokenStore,
    TransientError,
)
from postbundle.retry import retrying

if TYPE_CHECKING:
    from postbundle.bundle import PlannedPost

API_URL = "https://open.tiktokapis.com"
AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
# To upload drafts, and to say which TikTok account was connected.
SCOPES = ("user.info.basic", "video.upload")

CHUNK_BYTES = 16 * 1024 * 1024  # TikTok wants 5 to 64 MB; the last one also takes the remainder
POLL_SECONDS = 5  # TikTok takes 30 questions a minute
POLLS = 60  # five minutes: TikTok says 4 GB takes "more than two"
TRANSIENT_CODES = {
    *("internal_error", "rate_limit_exceeded"),  # the API
    *("server_error", "temporarily_unavailable"),  # the token endpoint
}
MEDIA_TYPES = {".mov": "video/quicktime", ".webm": "video/webm"}


class TikTok:
    def __init__(
        self,
        config: Path,
        tokens: TokenStore,
        clock: Clock,
        *,
        api_url: str = API_URL,
        auth_url: str = AUTH_URL,
    ) -> None:
        """The URLs are for tests. No config, bundle or environment variable reaches them."""
        self._config, self._tokens, self.clock = config, tokens, clock
        self._api_url, self._auth_url = api_url, auth_url
        self._http = httpx2.Client(timeout=httpx2.Timeout(30, read=120, write=120))
        self._access_tokens: dict[str, str] = {}  # by account; they last about two hours

    def connect(self, account: str, open_browser: Callable[[str], object]) -> str:
        """Logs the account in and keeps its token. Returns the TikTok account's name."""
        app = self._app(account)
        grant = ask_permission(
            self._auth_url,
            {"client_key": app["client_key"], "scope": ",".join(SCOPES)},
            open_browser,
            callback_path="/callback/",
            hex_challenge=True,
        )
        tokens = self._token_request(
            app
            | {
                "grant_type": "authorization_code",
                "code": grant.code,
                "code_verifier": grant.code_verifier,
                "redirect_uri": grant.redirect_uri,
            }
        )
        if not set(SCOPES) <= set(str(tokens.get("scope", "")).split(",")):
            raise PublishError(
                "the login did not allow both your profile's name and uploading: run it again, "
                "allow them"
            )
        with self._renewing():
            self._keep(account, tokens)
        user = retrying(
            self.clock,
            lambda: self.call(account, "GET", "/v2/user/info/", params={"fields": "display_name"}),
        ).get("user", {})
        return str(user.get("display_name", "an account without a name"))

    def holds(self, post: "PlannedPost") -> bool:
        return False

    def account_problem(self, account: str) -> str | None:
        try:
            retrying(self.clock, lambda: self._access_token(account))
        except PublishError as error:
            return str(error)
        return None

    def quota(self, account: str) -> str:
        return (
            "TikTok keeps at most 5 drafts you have not posted in any 24 hours, and the API does "
            "not say how many there are. See them in the inbox of the TikTok app"
        )

    def create(
        self,
        post: "PlannedPost",
        path: Path,
        checkpoint: Checkpoint | None,
        save: Callable[[Checkpoint], None],
        retry_unknown: bool = False,
        thumbnail: Path | None = None,
        publish_by: datetime | None = None,
    ) -> Created:
        upload = _Upload(self, post.account, path, dict(checkpoint or {}), save)
        try:
            upload.run(retry_unknown)
        except PublishError as error:
            if upload.progress.get("all_sent"):
                raise OutcomeUnknown(
                    f"TikTok may have the video: {error}. Post again to ask TikTok; if it still "
                    "cannot say, look in the TikTok app's inbox",
                    Created(
                        upload.progress["publish_id"],
                        None,
                        [
                            "If it is in your TikTok inbox, open its notification in the TikTok "
                            "app to finish it",
                            *_notes(post),
                        ],
                    ),
                ) from error
            raise
        notes = [
            "It is in your TikTok inbox: open its notification in the TikTok app to finish it",
            *_notes(post),
        ]
        if upload.progress["content"] != upload.content:
            notes.append("It was uploaded before your last edits to the file: check it")
        return Created(upload.progress["publish_id"], None, notes)

    def call(self, account: str, method: str, path: str, **options: Any) -> dict[str, Any]:
        """One API request as the account: the answer's data. Raises TransientError or Refused."""
        headers = {"Authorization": f"Bearer {self._access_token(account)}"}
        url = self._api_url + path
        response = send(self._http, method, url, headers=headers, **options)
        answer = json_of(response)
        error = answer.get("error")
        error = error if isinstance(error, dict) else {}
        code = str(error.get("code", ""))
        if not response.is_error and code == "ok":
            data = answer.get("data")
            return data if isinstance(data, dict) else {}
        message = f"{error.get('message', '')} ({code or response.status_code})"[:500]
        if code == "access_token_invalid":
            self._access_tokens.pop(account, None)  # it expired: the next try gets a new one
            raise TransientError(f"TikTok refused the login: {message}")
        if code in TRANSIENT_CODES:
            raise TransientError(f"TikTok: {message}", retry_after_seconds(response))
        if code == "spam_risk_too_many_pending_share":
            message += ": it keeps at most 5 drafts a day, post or discard some in the TikTok app"
        if code == "scope_not_authorized":
            message += f": {_login(account)}"
        raise Refused(f"TikTok: {message}", response.status_code, code)

    def put(self, upload_url: str, chunk: bytes, headers: dict[str, str]) -> None:
        """Sends a chunk to an upload's address, which is its own key: no token goes with it."""
        # The address comes from an answer, so it is checked before the video goes there.
        if not is_the_networks(upload_url, self._api_url, ".tiktokapis.com"):
            raise PublishError("TikTok pointed the upload at an address that is not TikTok's")
        response = send(self._http, "PUT", upload_url, headers=headers, content=chunk)
        status = response.status_code
        if status == 416:
            raise TransientError("TikTok expected another part of the file")
        if status == 403:
            raise Refused("TikTok closed the upload: it has to finish within an hour", 403, "")
        if not response.is_success:
            raise Refused(f"TikTok did not take the upload ({status})", status, "")

    def _app(self, account: str) -> dict[str, str]:
        """The creator's own TikTok app, from the config."""
        try:
            settings = read_accounts(self._config).get(account, {})
        except ConfigError as error:
            raise PublishError(str(error)) from error
        app: dict[str, str] = {
            key: settings.get(key, "") for key in ("client_key", "client_secret")
        }
        if not all(isinstance(value, str) and value for value in app.values()):
            table = account.replace(":", ".")
            raise PublishError(
                f"put your TikTok app's client_key and client_secret under [accounts.{table}] in "
                f"{self._config} (docs/tiktok-setup.md in the repo has the steps)"
            )
        return app

    def _access_token(self, account: str) -> str:
        if account not in self._access_tokens:
            app = self._app(account)
            with self._renewing():
                self._renew(account, app)
        return self._access_tokens[account]

    @contextmanager
    def _renewing(self) -> Iterator[None]:
        """One run at a time, or two would use the same refresh token and one lose its login. The
        config is only the file that every run has to lock: nothing is written to it."""
        try:
            config = self._config.open("rb")
        except OSError as error:
            raise PublishError(f"cannot read {self._config}: {error.strerror}") from error
        with config:
            fcntl.flock(config, fcntl.LOCK_EX)
            yield

    def _renew(self, account: str, app: dict[str, str]) -> None:
        refresh_token = self._tokens.get(account)
        if refresh_token is None:
            raise PublishError(f"{account} is not connected: {_login(account)}")
        try:
            tokens = self._token_request(
                app | {"grant_type": "refresh_token", "refresh_token": refresh_token}
            )
        except Refused as error:
            if error.reason != "invalid_grant":
                raise
            if self._tokens.get(account) != refresh_token:
                raise TransientError("another postbundle renewed the login") from error
            raise PublishError(f"the login of {account} expired: {_login(account)}") from error
        self._keep(account, tokens)

    def _keep(self, account: str, tokens: dict[str, Any]) -> None:
        """TikTok ends a refresh token when it gives the next, so that one is stored first."""
        self._tokens.set(account, tokens["refresh_token"])
        self._access_tokens[account] = tokens["access_token"]

    def _token_request(self, form: dict[str, str]) -> dict[str, Any]:
        response = send(self._http, "POST", f"{self._api_url}/v2/oauth/token/", data=form)
        tokens = json_of(response)
        if response.is_error or tokens.get("error"):
            reason = str(tokens.get("error", response.status_code))
            message = f"{reason}: {tokens.get('error_description', '')}"[:500]
            if reason in TRANSIENT_CODES:
                raise TransientError(f"TikTok: {message}")
            raise Refused(f"TikTok refused the login: {message}", response.status_code, reason)
        if not all(isinstance(tokens.get(key), str) for key in ("access_token", "refresh_token")):
            raise PublishError("TikTok's login answer has no tokens")
        return tokens


class _Upload:
    """One video going up in chunks to the address TikTok gave for it, and then to the inbox.

    `progress` is the journal's checkpoint: TikTok's `publish_id` and `upload_url`, a digest of
    what is going up (`content`), `all_sent` from just before the last chunk leaves, and `arrived`
    once TikTok says it has it. Sending a chunk again to the same address cannot make a second
    draft; a new address can. So once `all_sent`, a new one is only for the creator to decide.
    """

    def __init__(
        self,
        tiktok: TikTok,
        account: str,
        path: Path,
        progress: Checkpoint,
        save: Callable[[Checkpoint], None],
    ) -> None:
        self._tiktok, self._account, self._path, self._save = tiktok, account, path, save
        self.progress = progress
        self._size_bytes = 0
        self._received_bytes: int | None = None  # how much TikTok has; None: ask it
        self.content = ""

    def run(self, retry_unknown: bool) -> None:
        try:
            with self._path.open("rb") as asset:
                self._size_bytes = os.fstat(asset.fileno()).st_size
                if not self._size_bytes:
                    raise PublishError(f"{self._path.name} is empty")
                self.content = self._digest(asset)
                self._run(asset, retry_unknown)
        except OSError as error:
            raise PublishError(f"cannot read {self._path.name}: {error.strerror}") from error

    def _run(self, asset: BinaryIO, retry_unknown: bool) -> None:
        if self.progress.get("publish_id"):
            before = dict(self.progress)
            try:
                return self._deliver(asset)
            except Refused:
                # The creator looked before this run: news from it is not covered by their word.
                not_there = retry_unknown and before["all_sent"]
                not_there = not_there and self.progress["arrived"] == before["arrived"]
                if self.progress["all_sent"] and not not_there:
                    raise
        retrying(self._tiktok.clock, self._start)
        self._deliver(asset)

    def _start(self) -> None:
        chunk_bytes = min(CHUNK_BYTES, self._size_bytes)
        answer = self._tiktok.call(
            self._account,
            "POST",
            "/v2/post/publish/inbox/video/init/",
            json={
                "source_info": {
                    "source": "FILE_UPLOAD",
                    "video_size": self._size_bytes,
                    "chunk_size": chunk_bytes,
                    "total_chunk_count": self._size_bytes // chunk_bytes,
                }
            },
        )
        publish_id, upload_url = answer.get("publish_id"), answer.get("upload_url")
        if not isinstance(publish_id, str) or not isinstance(upload_url, str):
            raise PublishError("TikTok opened no upload")
        self._mark(
            publish_id=publish_id,
            upload_url=upload_url,
            content=self.content,
            all_sent=False,
            arrived=False,
        )
        self._received_bytes = 0

    def _deliver(self, asset: BinaryIO) -> None:
        """Sends what TikTok does not have yet, and waits until the draft is in the inbox."""
        clock, polls = self._tiktok.clock, 0
        while not retrying(clock, lambda: self._is_in_the_inbox(asset)):
            if self.progress["arrived"]:
                if polls == POLLS:
                    raise Refused("TikTok is still processing it", 0, "")
                polls += 1
                clock.sleep(POLL_SECONDS)

    def _is_in_the_inbox(self, asset: BinaryIO) -> bool:
        if self._received_bytes is None or self.progress["arrived"]:
            if self._ask():
                return True
        if not self.progress["arrived"]:
            self._send_chunk(asset)
        return False

    def _ask(self) -> bool:
        """Asks TikTok whether the draft is in the inbox, and how much of the file it has."""
        path, body = "/v2/post/publish/status/fetch/", {"publish_id": self.progress["publish_id"]}
        answer = self._tiktok.call(self._account, "POST", path, json=body)
        status, received_bytes = answer.get("status"), answer.get("uploaded_bytes")
        if status in ("SEND_TO_USER_INBOX", "PUBLISH_COMPLETE"):
            return True
        if status == "FAILED":
            self._mark(publish_id=None, all_sent=False)  # no draft came of it: a new one is safe
            raise PublishError(f"TikTok turned the video down: {answer.get('fail_reason')}")
        self._received_bytes = received_bytes if isinstance(received_bytes, int) else 0
        same_file = self.progress["content"] == self.content
        if self.progress["all_sent"] and same_file and self._received_bytes >= self._size_bytes:
            self._mark(arrived=True)
        return False

    def _send_chunk(self, asset: BinaryIO) -> None:
        if self.progress["content"] != self.content:
            raise Refused(f"{self._path.name} changed since its upload began", 0, "")
        assert self._received_bytes is not None  # _ask and _start set it
        chunk_bytes = min(CHUNK_BYTES, self._size_bytes)
        last = self._size_bytes // chunk_bytes - 1
        index = min(self._received_bytes // chunk_bytes, last)
        start_bytes = index * chunk_bytes
        end_bytes = self._size_bytes if index == last else start_bytes + chunk_bytes
        self._received_bytes = None  # until it answers, nobody knows what arrived
        asset.seek(start_bytes)
        chunk = asset.read(end_bytes - start_bytes)
        if self._digest(asset) != self.content or len(chunk) != end_bytes - start_bytes:
            raise PublishError(f"{self._path.name} changed while it was uploading: post again")
        sent_before = self.progress["all_sent"]
        if index == last:
            self._mark(all_sent=True)
        headers = {
            "Content-Range": f"bytes {start_bytes}-{end_bytes - 1}/{self._size_bytes}",
            "Content-Type": MEDIA_TYPES.get(self._path.suffix.lower(), "video/mp4"),
        }
        try:
            self._tiktok.put(self.progress["upload_url"], chunk, headers)
        except Refused:
            if not sent_before:
                self._mark(all_sent=False)
            raise
        self._received_bytes = end_bytes
        if index == last:
            self._mark(arrived=True)

    def _digest(self, asset: BinaryIO) -> str:
        stat = os.fstat(asset.fileno())
        text = json.dumps([CHUNK_BYTES, stat.st_size, stat.st_mtime_ns])
        return hashlib.sha256(text.encode()).hexdigest()

    def _mark(self, **changes: Any) -> None:
        self.progress |= changes
        self._save(self.progress)


def _login(account: str) -> str:
    return f"run postbundle auth tiktok --account {account.partition(':')[2]}"


def _notes(post: "PlannedPost") -> list[str]:
    """What the creator does in the TikTok app: the API takes only the video of an inbox draft."""
    notes = []
    caption = post.description or ""
    if caption:
        notes.append(f"Caption to paste:\n{caption}")
    in_caption = re.findall(r"#\w+", caption.casefold())
    hashtags = ["#" + re.sub(r"\W", "", tag) for tag in post.tags or []]
    hashtags = [tag for tag in hashtags if tag != "#" and tag.casefold() not in in_caption]
    if hashtags:
        notes.append(f"Hashtags to paste: {' '.join(hashtags)}")
    if post.ai_generated:
        notes.append('Turn on "AI-generated content" in the post\'s settings')
    elif post.ai_generated is None:
        notes.append(
            "ai_generated is not declared: if realistic parts are AI-made, turn on "
            '"AI-generated content" in the post\'s settings'
        )
    if post.paid_placement:
        notes.append("Turn on the disclosure of paid content in the post's settings")
    return notes
