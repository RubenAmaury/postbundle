"""The Instagram Publisher, over Facebook Login for Business: Meta takes a local video file only
from apps that use it. Field names and answers read in Meta's docs on 2026-12-29:

- https://developers.facebook.com/docs/instagram-platform/content-publishing
- https://developers.facebook.com/docs/instagram-platform/content-publishing/resumable-uploads
- https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-user/media
- https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-user/content_publishing_limit
- https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-container
- https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/error-codes
- https://developers.facebook.com/docs/facebook-login/guides/advanced/manual-flow
- https://developers.facebook.com/docs/facebook-login/guides/access-tokens/get-long-lived
"""

import hashlib
import json
import os
import re
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, NamedTuple

import httpx2

from postbundle.config import ConfigError, read_accounts
from postbundle.http_client import Refused, json_of, send
from postbundle.oauth import ask_permission_by_address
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

GRAPH_VERSION = "v27.0"
GRAPH_URL = "https://graph.facebook.com"
UPLOAD_URL = "https://rupload.facebook.com"
AUTH_URL = f"https://www.facebook.com/{GRAPH_VERSION}/dialog/oauth"
# Meta sends a login only to an https address, so nothing here can listen for it: the browser fails
# to open this one, and the creator copies it from the address bar.
REDIRECT_URI = "https://localhost/"

CHUNK_BYTES = 1024 * 1024
JPEG_START = b"\xff\xd8"
# Meta ends a container at 24 hours; one this close to it might not live through its processing.
CONTAINER_LIFE = timedelta(hours=23)
READY_WAITS_SECONDS = (5, 10, 20, 40, 60, 60, 60, 60, 60, 60)
LOST_ANSWER_WAITS_SECONDS = (5, 10, 20)
TRANSIENT_CODES = (-1, 1, 2)
TOKEN_REFUSED = "190"
NOT_PUBLISHED = ("ERROR", "EXPIRED")  # and never will be


class _Page(NamedTuple):
    """The Instagram account behind a Page, and the Page's token, which posts to it."""

    token: str
    instagram_id: str
    username: str


class Instagram:
    def __init__(
        self,
        config: Path,
        tokens: TokenStore,
        clock: Clock,
        *,
        graph_url: str = GRAPH_URL,
        upload_url: str = UPLOAD_URL,
        auth_url: str = AUTH_URL,
    ) -> None:
        """The URLs are for tests. No config, bundle or environment variable reaches them."""
        self._config, self._tokens, self.clock = config, tokens, clock
        self._graph_url, self._auth_url = f"{graph_url}/{GRAPH_VERSION}", auth_url
        self._upload_url = f"{upload_url}/ig-api-upload/{GRAPH_VERSION}"
        self._http = httpx2.Client(timeout=httpx2.Timeout(30, read=120, write=120))
        self._pages: dict[str, _Page] = {}  # by account

    def connect(self, account: str, log_in: Callable[[str], str]) -> str:
        """Logs the account in and keeps its token. `log_in` opens an address in the browser and
        returns the one the browser ended at. Returns the Instagram username."""
        app = self._app(account)
        client = {"client_id": app["app_id"], "client_secret": app["app_secret"]}
        code = ask_permission_by_address(
            self._auth_url,
            {
                "client_id": app["app_id"],
                "config_id": app["config_id"],
                "redirect_uri": REDIRECT_URI,
            },
            log_in,
        )
        user_token = self._token_request(client | {"redirect_uri": REDIRECT_URI, "code": code})
        # A Page token got with a long-lived user token does not expire, so none needs a refresh.
        user_token = self._token_request(
            client | {"grant_type": "fb_exchange_token", "fb_exchange_token": user_token}
        )
        page = self._pick_page(user_token, app.get("username"))
        self._tokens.set(account, page.token)
        self._pages[account] = page
        return page.username

    def holds(self, post: "PlannedPost") -> bool:
        return post.mode != "public"  # Instagram's API has no drafts and no dates

    def account_problem(self, account: str) -> str | None:
        try:
            self.page(account)
        except PublishError as error:
            return str(error)
        return None

    def quota(self, account: str) -> str:
        try:
            node = f"{self.page(account).instagram_id}/content_publishing_limit"
            answer = retrying(self.clock, lambda: self.get(account, node, "quota_usage,config"))
        except PublishError as error:
            return f"cannot ask Instagram for it: {error}"
        try:
            [limit] = answer["data"]
            used, config = int(limit["quota_usage"]), limit["config"]
            total, hours = int(config["quota_total"]), int(config["quota_duration"]) // 3600
        except (KeyError, TypeError, ValueError):
            return "Instagram did not say how much of its daily limit is used"
        return f"{used} of {total} posts used in the last {hours} hours, says Instagram"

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
        publication = _Publication(self, post, path, dict(checkpoint or {}), save)
        try:
            return publication.run(retry_unknown, publish_by)
        except PublishError as error:
            if publication.progress.get("publishing"):
                raise OutcomeUnknown(
                    f"Instagram may have published the post: {error}. Run the same again to ask "
                    "Instagram; if it still cannot say, look at the profile"
                ) from error
            raise

    def page(self, account: str) -> _Page:
        """The account's Page, asked with its token: this is also the check that the token works."""
        if account not in self._pages:
            token = self._tokens.get(account)
            if token is None:
                raise PublishError(f"{account} is not connected: {_login(account)}")
            fields = {"fields": "instagram_business_account{id,username}"}
            answer = retrying(self.clock, lambda: self._ask(account, token, "/me", fields))
            page = _page_of(answer | {"access_token": token})
            if page is None:
                raise PublishError(
                    f"no Instagram professional account is linked to the Page of {account} any "
                    f"more: link it, then {_login(account)}"
                )
            self._pages[account] = page
        return self._pages[account]

    def get(self, account: str, node: str, fields: str) -> dict[str, Any]:
        return self._ask(account, self.page(account).token, f"/{node}", {"fields": fields})

    def post(self, account: str, edge: str, form: dict[str, str]) -> dict[str, Any]:
        page = self.page(account)
        url = f"{self._graph_url}/{page.instagram_id}/{edge}"
        return self._call(account, page.token, "POST", url, data=form)

    def upload(
        self, account: str, container: str, asset: BinaryIO, offset_bytes: int, size_bytes: int
    ) -> None:
        def rest() -> Iterator[bytes]:
            asset.seek(offset_bytes)
            while chunk := asset.read(CHUNK_BYTES):
                yield chunk

        headers = {
            "offset": str(offset_bytes),
            "file_size": str(size_bytes),
            "Content-Length": str(size_bytes - offset_bytes),
        }
        url = f"{self._upload_url}/{container}"
        token = self.page(account).token
        self._call(account, token, "POST", url, headers=headers, content=rest())

    def _ask(self, account: str, token: str, path: str, params: dict[str, str]) -> dict[str, Any]:
        return self._call(account, token, "GET", self._graph_url + path, params=params)

    def _call(
        self, account: str, token: str, method: str, url: str, **options: Any
    ) -> dict[str, Any]:
        """One request with a token, always in a header: Meta's samples put it in the URL."""
        headers = options.pop("headers", {}) | {"Authorization": f"OAuth {token}"}
        try:
            return self._send(method, url, [token], headers=headers, **options)
        except Refused as error:
            if error.reason == TOKEN_REFUSED:
                self._pages.pop(account, None)
                message = f"the login of {account} expired or was revoked: {_login(account)}"
                # Without its cause: Meta's own text can repeat the token.
                raise Refused(message, error.status, error.reason) from None
            raise

    def _send(self, method: str, url: str, secrets: list[str], **options: Any) -> dict[str, Any]:
        response = send(self._http, method, url, **options)
        data = json_of(response)
        if not response.is_error and not data.keys() & {"error", "debug_info"}:
            return data
        message, code, transient = _error_of(data)
        for secret in secrets:
            message = message.replace(secret, "***")
        message = f"Meta answered {response.status_code}: {message[:500]}"
        if transient or response.status_code >= 500:
            raise TransientError(message)
        raise Refused(message, response.status_code, str(code))

    def _app(self, account: str) -> dict[str, str]:
        """The creator's own Meta app, from the config."""
        try:
            settings = read_accounts(self._config).get(account, {})
        except ConfigError as error:
            raise PublishError(str(error)) from error
        names = ("app_id", "app_secret", "config_id", "username")
        app = {name: str(settings[name]) for name in names if settings.get(name)}
        if missing := [name for name in names[:3] if name not in app]:
            table = account.replace(":", ".")
            raise PublishError(
                f"put your Meta app's {', '.join(missing)} under [accounts.{table}] in "
                f"{self._config} (docs/instagram-setup.md in the repo has the steps)"
            )
        return app

    def _token_request(self, form: dict[str, str]) -> str:
        secrets = [
            form[key] for key in ("client_secret", "code", "fb_exchange_token") if key in form
        ]
        url = f"{self._graph_url}/oauth/access_token"
        # A lost answer may have used up the code, so it is not sent twice: log in again instead.
        token = self._send("POST", url, secrets, data=form).get("access_token")
        if not isinstance(token, str):
            raise PublishError("Meta's login answer has no access token")
        return token

    def _pick_page(self, user_token: str, username: str | None) -> _Page:
        # shortcut: reads the first 100 Pages, follow `paging` when somebody manages more.
        params = {"fields": "access_token,instagram_business_account{id,username}", "limit": "100"}
        headers = {"Authorization": f"OAuth {user_token}"}
        url = f"{self._graph_url}/me/accounts"
        answer = retrying(
            self.clock,
            lambda: self._send("GET", url, [user_token], params=params, headers=headers),
        )
        pages = [page for item in answer.get("data", []) if (page := _page_of(item))]
        if not pages:
            raise PublishError(
                "the login gave no Page with an Instagram professional account: link them, and "
                "choose both in the login"
            )
        wanted = (username or "").removeprefix("@").lower()
        chosen = [page for page in pages if not wanted or page.username.lower() == wanted]
        if len(chosen) != 1:
            names = ", ".join(page.username for page in pages)
            raise PublishError(f"set username in the account's config to one of: {names}")
        return chosen[0]


class _Publication:
    """One post on its way: a container that Meta fills and processes, then its publication.

    `progress` is the journal's checkpoint: the `container`, when it was made (`created_at`), a
    digest of what it holds (`content`), whether the video is `uploaded`, `publishing` from just
    before the call that makes the post public until its outcome is known, and `media_id` once
    Instagram gave it. While `publishing`, the post may be out, so nothing starts over.
    """

    def __init__(
        self,
        instagram: Instagram,
        post: "PlannedPost",
        path: Path,
        progress: Checkpoint,
        save: Callable[[Checkpoint], None],
    ) -> None:
        self._instagram, self._post, self._path = instagram, post, path
        self._save, self.progress = save, progress
        self._clock, self._account = instagram.clock, post.account

    def run(self, retry_unknown: bool, publish_by: datetime | None) -> Created:
        username = self._instagram.page(self._account).username
        try:
            with self._path.open("rb") as asset:
                fields = self._fields(asset)
                content = _digest(asset, fields)
                if not self._is_out(content, retry_unknown):
                    if not self.progress.get("container"):
                        self._start(fields, content)
                    if "image_url" not in fields and not self.progress.get("uploaded"):
                        self._upload(asset, fields)
                    if self._wait() == "FINISHED":
                        self._publish(publish_by)
        except OSError as error:
            raise PublishError(f"cannot read {self._path.name}: {error.strerror}") from error
        return self._created(username, content)

    def _fields(self, asset: BinaryIO) -> dict[str, str]:
        if asset.read(len(JPEG_START)) == JPEG_START:
            if not self._post.public_url:
                raise PublishError(f"{self._path.name} needs its public_url")
            fields = {"image_url": self._post.public_url}
        else:
            fields = {"media_type": "REELS", "upload_type": "resumable"}
        if self._post.description:
            fields["caption"] = self._post.description
        if self._post.ai_generated is not None:
            fields["is_ai_generated"] = str(self._post.ai_generated).lower()
        if self._post.paid_placement:
            fields["is_paid_partnership"] = "true"
        return fields

    def _is_out(self, content: str, retry_unknown: bool) -> bool:
        """Whether an earlier run published it. Drops a container that cannot be used any more."""
        if self.progress.get("media_id"):
            return True
        if not self.progress.get("container"):
            return False
        publishing = self.progress.get("publishing")
        try:
            status, _ = retrying(self._clock, self._status)
        except Refused:
            if publishing and not retry_unknown:
                raise
            status = "EXPIRED"  # Meta does not know it any more
        if status == "PUBLISHED":
            return True
        if publishing and status not in NOT_PUBLISHED and not retry_unknown:
            raise PublishError(f"its container is still {status}")
        age = self._clock.now() - datetime.fromisoformat(self.progress["created_at"])
        if (
            status in NOT_PUBLISHED
            or age >= CONTAINER_LIFE
            or self.progress.get("content") != content
        ):
            self._drop()
        return False

    def _start(self, fields: dict[str, str], content: str) -> None:
        created_at = self._clock.now().isoformat()
        container = retrying(
            self._clock, lambda: self._instagram.post(self._account, "media", fields)
        ).get("id")
        if not _is_id(container):
            raise PublishError("Instagram's answer has no container ID")
        self._mark(container=container, created_at=created_at, content=content)

    def _upload(self, asset: BinaryIO, fields: dict[str, str]) -> None:
        size_bytes = os.fstat(asset.fileno()).st_size

        def send_the_rest() -> None:
            offset_bytes = (
                self._kept_bytes()
            )  # asked each time: a lost connection keeps what arrived
            if offset_bytes < size_bytes:
                self._instagram.upload(
                    self._account, self.progress["container"], asset, offset_bytes, size_bytes
                )

        try:
            retrying(self._clock, send_the_rest)
        except Refused:
            self._drop()
            raise
        if _digest(asset, fields) != self.progress["content"]:
            self._drop()
            raise PublishError(f"{self._path.name} changed while it was uploading: nothing is out")
        self._mark(uploaded=True)

    def _kept_bytes(self) -> int:
        answer = self._instagram.get(self._account, self.progress["container"], "video_status")
        phase = (answer.get("video_status") or {}).get("uploading_phase") or {}
        return int(phase.get("bytes_transferred") or 0)

    def _wait(self) -> str:
        """Waits until it is ready to publish (FINISHED) or turns out to be PUBLISHED already."""
        for wait_seconds in (*READY_WAITS_SECONDS, None):
            status, detail = retrying(self._clock, self._status)
            if status in ("FINISHED", "PUBLISHED"):
                return status
            if status in NOT_PUBLISHED:
                self._drop()
                raise PublishError(f"Instagram could not process {self._path.name}: {detail}")
            if wait_seconds:
                self._clock.sleep(wait_seconds)
        raise PublishError("Instagram is still processing it: run the same again in a few minutes")

    def _publish(self, publish_by: datetime | None) -> None:
        # Asked here, after every wait: the Mac may have slept through one.
        if publish_by and self._clock.now() > publish_by:
            raise PublishError("its date passed too long ago to send it by itself")
        self._mark(publishing=True)
        form = {"creation_id": self.progress["container"]}
        try:
            media_id = self._instagram.post(self._account, "media_publish", form).get("id")
            if not _is_id(media_id):
                raise TransientError("Instagram's answer has no media ID")
            self._mark(media_id=media_id)
        except PublishError as error:
            # Never sent again here: the container says whether the post went out.
            refused = isinstance(error, Refused)
            status = self._status_after(() if refused else LOST_ANSWER_WAITS_SECONDS)
            if status == "PUBLISHED":
                return
            if status in NOT_PUBLISHED:
                self._drop()
            elif refused:
                self._mark(publishing=False)
            raise

    def _status_after(self, waits_seconds: tuple[int, ...]) -> str | None:
        """The container's status, asked until it settles. None: Instagram does not answer."""
        status = None
        for wait_seconds in (*waits_seconds, None):
            try:
                status, _ = self._status()
            except PublishError:
                status = None
            if status in ("PUBLISHED", *NOT_PUBLISHED):
                break
            if wait_seconds:
                self._clock.sleep(wait_seconds)
        return status

    def _status(self) -> tuple[str, str]:
        fields = "status_code,status"
        answer = self._instagram.get(self._account, self.progress["container"], fields)
        status = str(answer.get("status_code"))
        return status, str(answer.get("status") or status)[:500]

    def _created(self, username: str, content: str) -> Created:
        """The post is public from here on, so nothing in here may fail it."""
        media_id, notes = self.progress.get("media_id"), []
        url = None
        if media_id:
            try:
                answer = retrying(
                    self._clock,
                    lambda: self._instagram.get(self._account, media_id, "permalink"),
                )
                url = answer.get("permalink")
            except PublishError:
                pass
        if not isinstance(url, str):
            url = f"https://www.instagram.com/{username}/"
            notes.append("It is public, but Instagram gave no link to it: look on the profile")
        if self.progress["content"] != content:
            notes.append("It went out as it was before your last edits: check it")
        if self._post.ai_generated is None:
            notes.append("ai_generated was not declared: if realistic parts are AI-made, label it")
        return Created(media_id, url, notes, status="public")

    def _drop(self) -> None:
        self.progress.clear()
        self._save(self.progress)

    def _mark(self, **changes: Any) -> None:
        self.progress |= changes
        self._save(self.progress)


def _login(account: str) -> str:
    return f"run postbundle auth instagram --account {account.partition(':')[2]}"


def _is_id(value: Any) -> bool:
    """IDs go into the addresses of later requests, so nothing else may get in."""
    return isinstance(value, str) and re.fullmatch(r"[0-9]+", value) is not None


def _page_of(item: dict[str, Any]) -> _Page | None:
    linked, token = item.get("instagram_business_account"), item.get("access_token")
    if not isinstance(linked, dict) or not _is_id(linked.get("id")) or not isinstance(token, str):
        return None
    return _Page(token, linked["id"], str(linked.get("username", "")))


def _digest(asset: BinaryIO, fields: dict[str, str]) -> str:
    stat = os.fstat(asset.fileno())
    text = json.dumps([fields, stat.st_size, stat.st_mtime_ns], sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def _error_of(data: dict[str, Any]) -> tuple[str, int, bool]:
    """An error answer's message, code and whether another try may work."""
    if isinstance(upload := data.get("debug_info"), dict):  # the upload host
        return str(upload.get("message", "")), 0, upload.get("retriable") is True
    error = data.get("error")
    if not isinstance(error, dict):
        return "no reason given", 0, False
    code = error.get("code")
    code = code if isinstance(code, int) else 0
    message = str(error.get("error_user_msg") or error.get("message") or "")
    transient = error.get("is_transient") is True or code in TRANSIENT_CODES
    return f"{message} (code {code})", code, transient
