"""The YouTube Publisher. Field names and answers read in Google's docs on 2026-12-29:

- https://developers.google.com/youtube/v3/docs/videos (and /insert, /errors, playlistItems)
- https://developers.google.com/youtube/v3/guides/using_resumable_upload_protocol
- https://developers.google.com/identity/protocols/oauth2/native-app
"""

import hashlib
import json
import logging
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO

import httpx2

from postbundle.config import ConfigError, read_accounts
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

API_URL = "https://youtube.googleapis.com"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
STUDIO_URL = "https://studio.youtube.com"
# The narrowest single scope that uploads a video and also adds it to a playlist.
SCOPE = "https://www.googleapis.com/auth/youtube"

CHUNK_BYTES = 16 * 1024 * 1024  # YouTube wants a multiple of 256 KiB
MEDIA_TYPE = "video/*"
TRANSIENT_STATUSES = (429, 500, 502, 503, 504)
TRANSIENT_REASONS = ("rateLimitExceeded", "userRateLimitExceeded")

# At INFO it logs every URL, and an upload session's URL is as good as a key to it.
logging.getLogger("httpx2").setLevel(logging.WARNING)


class _Refused(PublishError):
    """The network answered no. Trying the same again would not help."""

    def __init__(self, message: str, status: int, reason: str) -> None:
        super().__init__(message)
        self.status, self.reason = status, reason


class YouTube:
    def __init__(
        self,
        config: Path,
        tokens: TokenStore,
        clock: Clock,
        *,
        api_url: str = API_URL,
        auth_url: str = AUTH_URL,
        token_url: str = TOKEN_URL,
    ) -> None:
        """The URLs are for tests. No config, bundle or environment variable reaches them."""
        self._config, self._tokens, self.clock = config, tokens, clock
        self._api_url, self._auth_url, self._token_url = api_url, auth_url, token_url
        self._http = httpx2.Client(timeout=httpx2.Timeout(30, read=120, write=120))
        self._access_tokens: dict[str, str] = {}  # by account; they last about an hour

    def connect(self, account: str, open_browser: Callable[[str], object]) -> str:
        """Logs the account in and keeps its token. Returns the channel's name."""
        client = self._client(account)
        grant = ask_permission(
            self._auth_url, {"client_id": client["client_id"], "scope": SCOPE}, open_browser
        )
        tokens = self._token_request(
            client
            | {
                "grant_type": "authorization_code",
                "code": grant.code,
                "code_verifier": grant.code_verifier,
                "redirect_uri": grant.redirect_uri,
            }
        )
        if SCOPE not in str(tokens.get("scope", "")).split():
            raise PublishError("the login did not allow managing YouTube: run it again, allow it")
        refresh_token = tokens.get("refresh_token")
        if not isinstance(refresh_token, str):
            raise PublishError("Google gave no refresh token: run it again")
        self._access_tokens[account] = tokens["access_token"]
        params = {"part": "snippet", "mine": "true"}
        channels = retrying(
            self.clock,
            lambda: self.call(account, "GET", "/youtube/v3/channels", params=params).json(),
        ).get("items")
        if not channels:
            raise PublishError("that Google account has no YouTube channel: create it, run again")
        self._tokens.set(account, refresh_token)
        return str(channels[0]["snippet"]["title"])

    def refusal(self, post: "PlannedPost") -> tuple[str, str] | None:
        if post.mode != "draft":
            return (
                "mode_unsupported",
                f"postbundle cannot make a {post.mode} YouTube post yet, only a draft",
            )
        return None

    def account_problem(self, account: str) -> str | None:
        try:
            retrying(self.clock, lambda: self._access_token(account))
        except PublishError as error:
            return str(error)
        return None

    def create(
        self,
        post: "PlannedPost",
        path: Path,
        checkpoint: Checkpoint | None,
        save: Callable[[Checkpoint], None],
        retry_unknown: bool = False,
    ) -> Created:
        upload = _Upload(self, post, path, dict(checkpoint or {}), save)
        try:
            video_id = upload.run(retry_unknown)
        except PublishError as error:
            if upload.progress.get("all_sent"):
                raise OutcomeUnknown(
                    f"YouTube may have the video: {error}. Post again to ask YouTube; if it still "
                    f"cannot say, look in {STUDIO_URL} and retry it as unknown only if it is not "
                    "there"
                ) from error
            raise
        notes = []
        if upload.progress["content"] != upload.content:
            notes.append("It was uploaded before your last edits to the post or the file: check it")
        if post.ai_generated is None:
            notes.append(
                "ai_generated is not declared: if realistic parts are AI-made, say so in Studio"
            )
        created = Created(video_id, f"{STUDIO_URL}/video/{video_id}/edit", notes)
        if post.playlist:
            playlist = post.playlist
            try:
                retrying(self.clock, lambda: self._add_to(playlist, video_id, post.account))
            except PublishError as error:
                message = f"uploaded, but not added to playlist {playlist}: {error}"
                raise PublishError(message, created) from error
        return created

    def _add_to(self, playlist: str, video_id: str, account: str) -> None:
        url = "/youtube/v3/playlistItems"
        # Asked first each time: an insert whose answer was lost would add the video twice.
        try:
            params = {"part": "id", "playlistId": playlist, "videoId": video_id}
            if self.call(account, "GET", url, params=params).json().get("items"):
                return
        except _Refused as error:
            if error.reason != "videoNotFound":
                raise
        resource = {"kind": "youtube#video", "videoId": video_id}
        body = {"snippet": {"playlistId": playlist, "resourceId": resource}}
        self.call(account, "POST", url, params={"part": "snippet"}, json=body)

    def call(self, account: str, method: str, url: str, **options: Any) -> httpx2.Response:
        """One request as the account. Raises TransientError or _Refused on an error answer."""
        full_url = self._api_url + url if url.startswith("/") else url
        if not self._takes_tokens(full_url):
            raise PublishError("YouTube pointed the upload at an address that is not Google's")
        headers = {"Authorization": f"Bearer {self._access_token(account)}"}
        response = self._send(
            method, full_url, headers=headers | options.pop("headers", {}), **options
        )
        if not response.is_error:
            return response
        message, reason = _error_of(response)
        if response.status_code == 401 and reason != "youtubeSignupRequired":
            self._access_tokens.pop(account, None)  # it expired: the next try gets a new one
            raise TransientError(f"YouTube refused the login: {message}")
        if reason in TRANSIENT_REASONS:
            raise TransientError(f"YouTube: {message}", _retry_after_seconds(response))
        if reason == "quotaExceeded":
            message += " (your Google Cloud project's daily quota, back at midnight Pacific Time)"
        raise _Refused(f"YouTube: {message}", response.status_code, reason)

    def _takes_tokens(self, url: str) -> bool:
        """An upload's address comes from an answer, so it is checked before a token goes there."""
        try:
            target, api = httpx2.URL(url), httpx2.URL(self._api_url)
        except httpx2.InvalidURL:
            return False
        if (target.scheme, target.netloc) == (api.scheme, api.netloc):
            return True
        google = ".googleapis.com"
        return (
            api.host.endswith(google)
            and target.scheme == "https"
            and target.port is None
            and target.host.endswith(google)
        )

    def _send(self, method: str, url: str, **options: Any) -> httpx2.Response:
        try:
            response = self._http.request(method, url, **options)
        except httpx2.HTTPError as error:
            host = httpx2.URL(url).host
            raise TransientError(f"no answer from {host} ({type(error).__name__})") from error
        if response.status_code in TRANSIENT_STATUSES:
            raise TransientError(
                f"{response.url.host} answered {response.status_code}",
                _retry_after_seconds(response),
            )
        return response

    def _client(self, account: str) -> dict[str, str]:
        """The creator's own Google app, from the config."""
        try:
            settings = read_accounts(self._config).get(account, {})
        except ConfigError as error:
            raise PublishError(str(error)) from error
        client: dict[str, str] = {
            key: settings[key] for key in ("client_id", "client_secret") if key in settings
        }
        if not client.get("client_id") or not all(isinstance(v, str) for v in client.values()):
            table = account.replace(":", ".")
            raise PublishError(
                f"put your Google app's client_id and client_secret under [accounts.{table}] in "
                f"{self._config} (docs/youtube-setup.md in the repo has the steps)"
            )
        return client

    def _access_token(self, account: str) -> str:
        if account not in self._access_tokens:
            login = f"run postbundle auth youtube --account {account.partition(':')[2]}"
            client = self._client(account)
            refresh_token = self._tokens.get(account)
            if refresh_token is None:
                raise PublishError(f"{account} is not connected: {login}")
            try:
                tokens = self._token_request(
                    client | {"grant_type": "refresh_token", "refresh_token": refresh_token}
                )
            except _Refused as error:
                if error.reason != "invalid_grant":
                    raise
                raise PublishError(f"the login of {account} expired: {login}") from error
            self._access_tokens[account] = tokens["access_token"]
        return self._access_tokens[account]

    def _token_request(self, form: dict[str, str]) -> dict[str, Any]:
        response = self._send("POST", self._token_url, data=form)
        if response.is_error:
            message, reason = _error_of(response)
            raise _Refused(f"Google refused the login: {message}", response.status_code, reason)
        tokens = _json(response)
        if not isinstance(tokens.get("access_token"), str):
            raise PublishError("Google's login answer has no access token")
        return tokens


class _Upload:
    """One video going up in chunks through a resumable session.

    `progress` is the journal's checkpoint: the session's address, a digest of what is going up
    through it (`content`), `all_sent` from just before the last byte leaves until YouTube answers,
    and `video_id` once it has. While `all_sent`, the video may exist, so nothing starts over.
    """

    def __init__(
        self,
        youtube: YouTube,
        post: "PlannedPost",
        path: Path,
        progress: Checkpoint,
        save: Callable[[Checkpoint], None],
    ) -> None:
        self._youtube, self._account = youtube, post.account
        self._path, self._save = path, save
        self.progress = progress
        self._resource = _video_resource(post)
        self._size_bytes = 0
        self._offset: int | None = None  # what YouTube has; None: ask it
        self.content = ""

    def run(self, retry_unknown: bool) -> str:
        try:
            with self._path.open("rb") as asset:
                self._size_bytes = os.fstat(asset.fileno()).st_size
                self.content = self._digest(asset)
                video_id = self.progress.get("video_id") or self._run(asset, retry_unknown)
        except OSError as error:
            raise PublishError(f"cannot read {self._path.name}: {error.strerror}") from error
        self._mark(video_id=video_id, all_sent=False, session=None)
        return str(video_id)

    def _run(self, asset: BinaryIO, retry_unknown: bool) -> str:
        clock = self._youtube.clock
        if self.progress.get("session"):
            try:
                if video_id := retrying(clock, self._ask):
                    return video_id
            except _Refused as error:
                if error.status not in (404, 410):
                    raise
                if self.progress.get("all_sent") and not retry_unknown:
                    raise PublishError("the upload's session is over") from error
                self.progress.clear()
            if self.progress.get("content") != self.content:
                self.progress.clear()  # YouTube says it is incomplete, so starting over is safe
        if not self.progress:
            retrying(clock, self._start)
        while True:
            if video_id := retrying(clock, lambda: self._send_chunk(asset)):
                return video_id

    def _start(self) -> None:
        response = self._youtube.call(
            self._account,
            "POST",
            "/upload/youtube/v3/videos",
            params={"uploadType": "resumable", "part": ",".join(self._resource)},
            headers={
                "X-Upload-Content-Length": str(self._size_bytes),
                "X-Upload-Content-Type": MEDIA_TYPE,
            },
            json=self._resource,
        )
        session = response.headers.get("Location")
        if not session:
            raise PublishError("YouTube opened no upload session")
        self._mark(session=session, content=self.content, all_sent=False)
        self._offset = 0

    def _send_chunk(self, asset: BinaryIO) -> str | None:
        """Sends the next chunk. Returns the video's ID when that was the last one."""
        if self._offset is None and (video_id := self._ask()):
            return video_id
        assert self._offset is not None  # _ask sets it or raises
        start, self._offset = self._offset, None  # until it answers, nobody knows what arrived
        asset.seek(start)
        chunk = asset.read(min(CHUNK_BYTES, self._size_bytes - start))
        end = start + len(chunk)
        if self._digest(asset) != self.content or not chunk:
            raise PublishError(f"{self._path.name} changed while it was uploading: post again")
        if end == self._size_bytes:
            self._mark(all_sent=True)
        try:
            response = self._put(chunk, f"bytes {start}-{end - 1}/{self._size_bytes}")
        except _Refused:
            self._mark(all_sent=False)
            raise
        video_id = self._received(response)
        if video_id is None and self._offset is not None and self._offset <= start:
            raise TransientError("YouTube kept none of the last chunk")
        return video_id

    def _ask(self) -> str | None:
        """Asks YouTube what it has: the finished video's ID, or sets how much of the file."""
        return self._received(self._put(b"", f"bytes */{self._size_bytes}"))

    def _put(self, chunk: bytes, content_range: str) -> httpx2.Response:
        headers = {"Content-Range": content_range, "Content-Type": MEDIA_TYPE}
        session = self.progress["session"]
        return self._youtube.call(self._account, "PUT", session, headers=headers, content=chunk)

    def _received(self, response: httpx2.Response) -> str | None:
        if response.status_code == 308:  # Resume Incomplete
            kept = re.fullmatch(r"bytes=0-(\d+)", response.headers.get("Range", ""))
            offset = int(kept[1]) + 1 if kept else 0
            if offset >= self._size_bytes:
                raise TransientError(
                    "YouTube has the whole file and has not finished with it",
                    _retry_after_seconds(response),
                )
            self._offset = offset
            if self.progress.get("all_sent"):
                self._mark(all_sent=False)
            return None
        video_id = _json(response).get("id")
        if not isinstance(video_id, str) or not re.fullmatch(r"[\w-]+", video_id, re.ASCII):
            raise PublishError("YouTube's answer to the upload has no video ID")
        return video_id

    def _digest(self, asset: BinaryIO) -> str:
        stat = os.fstat(asset.fileno())
        text = json.dumps([self._resource, stat.st_size, stat.st_mtime_ns], sort_keys=True)
        return hashlib.sha256(text.encode()).hexdigest()

    def _mark(self, **changes: Any) -> None:
        self.progress |= changes
        self._save(self.progress)


def _video_resource(post: "PlannedPost") -> dict[str, dict[str, Any]]:
    snippet = {
        "title": post.title,
        "description": post.description,
        "tags": post.tags,
        "categoryId": None if post.category is None else str(post.category),
    }
    status = {
        "privacyStatus": "private",  # always said: YouTube makes a video public when it is not
        "selfDeclaredMadeForKids": post.made_for_kids,
        "containsSyntheticMedia": post.ai_generated,
    }
    return {
        "snippet": {key: value for key, value in snippet.items() if value is not None},
        "status": {key: value for key, value in status.items() if value is not None},
        "paidProductPlacementDetails": {"hasPaidProductPlacement": post.paid_placement},
    }


def _json(response: httpx2.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _error_of(response: httpx2.Response) -> tuple[str, str]:
    """The message and reason of an error answer, from the API or from the token endpoint."""
    data = _json(response)
    error = data.get("error")
    if isinstance(error, str):  # the token endpoint: error is the reason
        return f"{error}: {data.get('error_description', '')}"[:500], error
    if not isinstance(error, dict):
        return f"HTTP {response.status_code}", ""
    details = error.get("errors") or [{}]
    reason = str(details[0].get("reason", ""))
    return f"{error.get('message', '')} ({reason or response.status_code})"[:500], reason


def _retry_after_seconds(response: httpx2.Response) -> float:
    value = response.headers.get("Retry-After", "")
    return float(value) if re.fullmatch(r"\d{1,6}", value) else 0
