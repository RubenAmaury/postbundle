"""The YouTube Publisher. Field names and answers read in Google's docs on 2026-12-29:

- https://developers.google.com/youtube/v3/docs/videos (and /insert, /errors)
- https://developers.google.com/youtube/v3/docs/playlistItems and /thumbnails/set
- https://developers.google.com/youtube/v3/guides/using_resumable_upload_protocol
- https://developers.google.com/identity/protocols/oauth2/native-app
"""

import hashlib
import json
import os
import re
from collections.abc import Callable
from dataclasses import replace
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

API_URL = "https://youtube.googleapis.com"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
STUDIO_URL = "https://studio.youtube.com"
# The narrowest single scope that uploads a video and also adds it to a playlist.
SCOPE = "https://www.googleapis.com/auth/youtube"

CHUNK_BYTES = 16 * 1024 * 1024  # YouTube wants a multiple of 256 KiB
MEDIA_TYPE = "video/*"
POLL_SECONDS = 10
POLLS = 30  # five minutes
TRANSIENT_REASONS = ("rateLimitExceeded", "userRateLimitExceeded")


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
            "Google gives a project 100 uploads a day unless it agreed to more, and the API does "
            "not say how many are left. See them at "
            "https://console.cloud.google.com/apis/api/youtube.googleapis.com/quotas"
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
        upload = _Upload(self, post, path, dict(checkpoint or {}), save)
        try:
            video_id = upload.run(retry_unknown)
        except PublishError as error:
            if upload.progress.get("all_sent"):
                raise OutcomeUnknown(
                    f"YouTube may have the video: {error}. Post again to ask YouTube; if it still "
                    f"cannot say, look in {STUDIO_URL}"
                ) from error
            raise
        studio, progress = f"{STUDIO_URL}/video/{video_id}", upload.progress
        notes = []
        if progress["content"] != upload.content:
            notes.append("It was uploaded before your last edits to the post or the file: check it")
        if post.ai_generated is None:
            notes.append(
                "ai_generated is not declared: if realistic parts are AI-made, say so in Studio: "
                f"{studio}/edit"
            )
        # What was asked when it went up: the post may have been edited since.
        date = progress.get("publish_at")
        created = Created(
            video_id,
            f"{studio}/edit",
            notes,
            status=progress.get("mode", "draft"),
            publish_at=datetime.fromisoformat(date) if date else None,
        )
        if thumbnail and progress.get("thumbnail") != post.thumbnail_path:
            try:
                self._set_thumbnail(thumbnail, video_id, post)
                upload.mark(thumbnail=post.thumbnail_path)
            except PublishError as error:
                created = replace(created, unfinished=True)
                notes.append(
                    f"Its thumbnail is not set: {error}. Run post again to retry only that, or set "
                    f"it in Studio: {studio}/edit"
                )
        if post.playlist and progress.get("playlist") != post.playlist:
            playlist = post.playlist
            try:
                retrying(self.clock, lambda: self._add_to(playlist, video_id, post.account))
                upload.mark(playlist=playlist)
            except PublishError as error:
                created = replace(created, unfinished=True)
                notes.append(
                    f"It is not in playlist {playlist}: {error}. Run post again to retry only "
                    f"that, or add it in Studio: {studio}/edit"
                )
        if not post.made_for_kids:  # those have no end screens, cards or comments
            notes += [
                "If you want an end screen (the video needs 25 seconds) or info cards, add them in "
                f"Studio: {studio}/editor",
                "If you want a pinned comment, write and pin it in Studio once the video is out (a "
                f"private one takes no comments): {studio}/comments",
            ]
        return created

    def _set_thumbnail(self, thumbnail: Path, video_id: str, post: "PlannedPost") -> None:
        if post.short:  # YouTube may drop a Short's thumbnail that comes before this
            self._wait_until_processed(video_id, post.account)
        try:
            image = thumbnail.read_bytes()
        except OSError as error:
            raise PublishError(f"cannot read {thumbnail.name}: {error.strerror}") from error
        retrying(
            self.clock,
            lambda: self.call(
                post.account,
                "POST",
                "/upload/youtube/v3/thumbnails/set",
                params={"uploadType": "media", "videoId": video_id},
                headers={"Content-Type": "application/octet-stream"},
                content=image,
            ),
        )

    def _wait_until_processed(self, video_id: str, account: str) -> None:
        params = {"part": "processingDetails", "id": video_id}

        def ask() -> str:
            answer = json_of(self.call(account, "GET", "/youtube/v3/videos", params=params))
            items = answer.get("items") or [{}]
            return str(items[0].get("processingDetails", {}).get("processingStatus"))

        for poll in range(POLLS + 1):
            if poll:
                self.clock.sleep(POLL_SECONDS)
            state = retrying(self.clock, ask)
            if state == "succeeded":
                return
            if state in ("failed", "terminated"):
                raise PublishError("YouTube could not process the video")
        raise PublishError("YouTube is still processing the video")

    def _add_to(self, playlist: str, video_id: str, account: str) -> None:
        url = "/youtube/v3/playlistItems"
        # Asked first each time: an insert whose answer was lost would add the video twice.
        try:
            params = {"part": "id", "playlistId": playlist, "videoId": video_id}
            if self.call(account, "GET", url, params=params).json().get("items"):
                return
        except Refused as error:
            if error.reason != "videoNotFound":
                raise
        resource = {"kind": "youtube#video", "videoId": video_id}
        body = {"snippet": {"playlistId": playlist, "resourceId": resource}}
        self.call(account, "POST", url, params={"part": "snippet"}, json=body)

    def call(self, account: str, method: str, url: str, **options: Any) -> httpx2.Response:
        """One request as the account. Raises TransientError or Refused on an error answer."""
        full_url = self._api_url + url if url.startswith("/") else url
        if not is_the_networks(full_url, self._api_url, ".googleapis.com"):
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
            raise TransientError(f"YouTube: {message}", retry_after_seconds(response))
        if reason == "quotaExceeded":
            message += " (your Google Cloud project's daily quota, back at midnight Pacific Time)"
        raise Refused(f"YouTube: {message}", response.status_code, reason)

    def _send(self, method: str, url: str, **options: Any) -> httpx2.Response:
        return send(self._http, method, url, **options)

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
            except Refused as error:
                if error.reason != "invalid_grant":
                    raise
                raise PublishError(f"the login of {account} expired: {login}") from error
            self._access_tokens[account] = tokens["access_token"]
        return self._access_tokens[account]

    def _token_request(self, form: dict[str, str]) -> dict[str, Any]:
        response = self._send("POST", self._token_url, data=form)
        if response.is_error:
            message, reason = _error_of(response)
            raise Refused(f"Google refused the login: {message}", response.status_code, reason)
        tokens = json_of(response)
        if not isinstance(tokens.get("access_token"), str):
            raise PublishError("Google's login answer has no access token")
        return tokens


class _Upload:
    """One video going up in chunks through a resumable session.

    `progress` is the journal's checkpoint: the session's address, a digest of what is going up
    through it (`content`), `all_sent` from just before the last byte leaves until YouTube answers,
    and `video_id` once it has. It also has the `mode` and `publish_at` the video went up with, and
    the `thumbnail` and `playlist` it already got. While `all_sent`, the video may exist, so nothing
    starts over.
    """

    def __init__(
        self,
        youtube: YouTube,
        post: "PlannedPost",
        path: Path,
        progress: Checkpoint,
        save: Callable[[Checkpoint], None],
    ) -> None:
        self._youtube, self._account, self._post = youtube, post.account, post
        self._path, self._save = path, save
        self.progress = progress
        self._resource = _video_resource(post)
        self._size_bytes = 0
        self._offset_bytes: int | None = None  # what YouTube has; None: ask it
        self.content = ""

    def run(self, retry_unknown: bool) -> str:
        try:
            with self._path.open("rb") as asset:
                self._size_bytes = os.fstat(asset.fileno()).st_size
                self.content = self._digest(asset)
                video_id = self.progress.get("video_id") or self._run(asset, retry_unknown)
        except OSError as error:
            raise PublishError(f"cannot read {self._path.name}: {error.strerror}") from error
        self.mark(video_id=video_id, all_sent=False, session=None)
        return str(video_id)

    def _run(self, asset: BinaryIO, retry_unknown: bool) -> str:
        clock = self._youtube.clock
        if self.progress.get("session"):
            try:
                if video_id := retrying(clock, self._ask):
                    return video_id
            except Refused as error:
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

    def _check_date(self) -> None:
        """YouTube makes a video whose date is past public at once."""
        date = self._post.publish_at
        if date and date <= self._youtube.clock.now():
            raise PublishError(f"its date, {date.isoformat()}, passed before it was all uploaded")

    def _start(self) -> None:
        self._check_date()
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
        date = self._post.publish_at
        self.mark(
            session=session,
            content=self.content,
            all_sent=False,
            mode=self._post.mode,
            publish_at=date and date.isoformat(),
        )
        self._offset_bytes = 0

    def _send_chunk(self, asset: BinaryIO) -> str | None:
        """Sends the next chunk. Returns the video's ID when that was the last one."""
        if self._offset_bytes is None and (video_id := self._ask()):
            return video_id
        assert self._offset_bytes is not None  # _ask sets it or raises
        self._check_date()
        start_bytes, self._offset_bytes = (
            self._offset_bytes,
            None,
        )  # until it answers, nobody knows what arrived
        asset.seek(start_bytes)
        chunk = asset.read(min(CHUNK_BYTES, self._size_bytes - start_bytes))
        end_bytes = start_bytes + len(chunk)
        if self._digest(asset) != self.content or not chunk:
            raise PublishError(f"{self._path.name} changed while it was uploading: post again")
        if end_bytes == self._size_bytes:
            self.mark(all_sent=True)
        try:
            response = self._put(chunk, f"bytes {start_bytes}-{end_bytes - 1}/{self._size_bytes}")
        except Refused:
            self.mark(all_sent=False)
            raise
        video_id = self._received(response)
        if (
            video_id is None
            and self._offset_bytes is not None
            and self._offset_bytes <= start_bytes
        ):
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
            offset_bytes = int(kept[1]) + 1 if kept else 0
            if offset_bytes >= self._size_bytes:
                raise TransientError(
                    "YouTube has the whole file and has not finished with it",
                    retry_after_seconds(response),
                )
            self._offset_bytes = offset_bytes
            if self.progress.get("all_sent"):
                self.mark(all_sent=False)
            return None
        video_id = json_of(response).get("id")
        if not isinstance(video_id, str) or not re.fullmatch(r"[\w-]+", video_id, re.ASCII):
            raise PublishError("YouTube's answer to the upload has no video ID")
        return video_id

    def _digest(self, asset: BinaryIO) -> str:
        stat = os.fstat(asset.fileno())
        text = json.dumps([self._resource, stat.st_size, stat.st_mtime_ns], sort_keys=True)
        return hashlib.sha256(text.encode()).hexdigest()

    def mark(self, **changes: Any) -> None:
        self.progress |= changes
        self._save(self.progress)


def _video_resource(post: "PlannedPost") -> dict[str, dict[str, Any]]:
    snippet = {
        "title": post.title,
        "description": post.description,
        "tags": post.tags,
        "categoryId": None if post.category is None else str(post.category),
    }
    # Always said: YouTube makes a video public when it is not. Only the mode can make it public.
    privacy = post.privacy or "public" if post.mode == "public" else "private"
    status = {
        "privacyStatus": privacy,
        "publishAt": post.publish_at and post.publish_at.isoformat(),
        "selfDeclaredMadeForKids": post.made_for_kids,
        "containsSyntheticMedia": post.ai_generated,
    }
    return {
        "snippet": {key: value for key, value in snippet.items() if value is not None},
        "status": {key: value for key, value in status.items() if value is not None},
        "paidProductPlacementDetails": {"hasPaidProductPlacement": post.paid_placement},
    }


def _error_of(response: httpx2.Response) -> tuple[str, str]:
    """The message and reason of an error answer, from the API or from the token endpoint."""
    data = json_of(response)
    error = data.get("error")
    if isinstance(error, str):  # the token endpoint: error is the reason
        return f"{error}: {data.get('error_description', '')}"[:500], error
    if not isinstance(error, dict):
        return f"HTTP {response.status_code}", ""
    details = error.get("errors") or [{}]
    reason = str(details[0].get("reason", ""))
    return f"{error.get('message', '')} ({reason or response.status_code})"[:500], reason
