"""The journal: what happened to every post, in SQLite. One row per bundle, asset and account."""

import fcntl
import hashlib
import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ValidationError

from postbundle.bundle import PlannedPost
from postbundle.ports import Checkpoint

Status = Literal[
    "not_posted", "uploading", "held", "draft", "scheduled", "public", "failed", "unknown"
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    bundle_id TEXT NOT NULL,
    asset_path TEXT NOT NULL,
    account TEXT NOT NULL,
    status TEXT NOT NULL,
    network_id TEXT,
    url TEXT,
    error TEXT,
    notes TEXT NOT NULL,
    checkpoint TEXT,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (bundle_id, asset_path, account)
) STRICT
"""


class Held(BaseModel):
    """A post that waits here for `publish`, exactly as the creator last saw it. `post` holds it
    again after an edit."""

    bundle: Path
    asset_sha256: str
    post: PlannedPost


class PostStatus(BaseModel):
    """What the journal knows of a post. `held` waits here for `publish`, nothing is on the network
    yet; `publish_at` is the date it was given, and `missed` says that the date passed without it
    going out and that it waits for the creator to publish it or give it another. `draft` is on the
    network, private; `scheduled` too, and the network makes it public at `publish_at`, with this
    computer off; `public` is out. `failed` says why in `error` and is tried again by the next
    `post` or `publish`; so is `uploading`, one that was cut short or is still going in another run.
    `unknown` may be on the network already. `notes` are what the creator has to know or do."""

    asset_path: str
    account: str
    status: Status = "not_posted"
    network_id: str | None = None
    url: str | None = None
    publish_at: AwareDatetime | None = None
    missed: bool = False
    error: str | None = None
    notes: list[str] = []


class AlreadyRunning(Exception):
    """Another process is posting this bundle."""


class Journal:
    def __init__(self, directory: Path) -> None:
        """Private to the user: a checkpoint can hold an upload's address, which is a key to it."""
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._directory = directory
        path = directory / "journal.db"
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        self._db = sqlite3.connect(path, autocommit=True)
        self._db.execute(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """Adds what the first version's journal lacks. Its rows stay as they are."""
        self._db.execute("BEGIN IMMEDIATE")  # two processes may open it at once
        try:
            columns = [row[1] for row in self._db.execute("PRAGMA table_info(posts)")]
            if "held" not in columns:
                self._db.execute("ALTER TABLE posts ADD COLUMN held TEXT")
            if "publish_at" not in columns:
                self._db.execute("ALTER TABLE posts ADD COLUMN publish_at TEXT")
        finally:
            self._db.execute("COMMIT")

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def posting(self, bundle_id: str) -> Iterator[None]:
        """Holds the bundle's lock, so that two runs never send the same post. Its file stays:
        deleting it would let a third run lock a new one."""
        name = hashlib.sha256(bundle_id.encode(errors="replace")).hexdigest()[:32]
        file = self._directory / f"post-{name}.lock"
        with open(os.open(file, os.O_CREAT | os.O_RDWR, 0o600)) as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise AlreadyRunning from error
            yield

    def posts(self, bundle_id: str) -> list[PostStatus]:
        return [row for _, row in self._select("bundle_id = ?", bundle_id)]

    def held_with_date(self) -> list[tuple[str, PostStatus]]:
        """Every bundle's posts that wait here for their date, or for another try, with their
        bundle's ID."""
        return self._select("status != 'public' AND json_extract(held, '$.post.publish_at') > ''")

    def _select(self, where: str, *values: str) -> list[tuple[str, PostStatus]]:
        rows = self._db.execute(
            "SELECT asset_path, account, status, network_id, url, error, notes, "
            "coalesce(json_extract(held, '$.post.publish_at'), publish_at), bundle_id FROM posts "
            f"WHERE {where} ORDER BY rowid",
            values,
        )
        fields = ("asset_path", "account", "status", "network_id", "url", "error")
        return [
            (
                row[8],
                PostStatus(
                    **dict(zip(fields, row, strict=False)),
                    notes=json.loads(row[6]),
                    publish_at=row[7],
                ),
            )
            for row in rows
        ]

    def checkpoint(self, bundle_id: str, asset_path: str, account: str) -> Checkpoint | None:
        row = self._db.execute(
            "SELECT checkpoint FROM posts WHERE bundle_id = ? AND asset_path = ? AND account = ?",
            (bundle_id, asset_path, account),
        ).fetchone()
        return json.loads(row[0]) if row and row[0] else None

    def held(self, bundle_id: str, asset_path: str, account: str) -> Held | None:
        row = self._db.execute(
            "SELECT held FROM posts WHERE bundle_id = ? AND asset_path = ? AND account = ?",
            (bundle_id, asset_path, account),
        ).fetchone()
        try:
            return Held.model_validate_json(row[0]) if row and row[0] else None
        except ValidationError:  # held by a version whose posts had other fields: hold it again
            return None

    def save_held(self, bundle_id: str, asset_path: str, account: str, held: Held | None) -> None:
        self._db.execute(
            "UPDATE posts SET held = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE bundle_id = ? AND asset_path = ? AND account = ?",
            (held and held.model_dump_json(), bundle_id, asset_path, account),
        )

    def record(self, bundle_id: str, post: PostStatus, finished: bool = False) -> None:
        """Writes the post's row. Its checkpoint and what it holds (with its date) stay, unless it
        is `finished`: in the same step, so that a crash cannot leave it looking unfinished."""
        self._db.execute(
            "INSERT INTO posts (bundle_id, asset_path, account, status, network_id, url, error, "
            "notes, publish_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT DO UPDATE SET status = excluded.status, network_id = excluded.network_id, "
            "url = excluded.url, error = excluded.error, notes = excluded.notes, "
            "publish_at = excluded.publish_at, checkpoint = iif(?, NULL, checkpoint), "
            "held = iif(?, NULL, held), "
            "updated_at = CURRENT_TIMESTAMP",
            (
                bundle_id,
                post.asset_path,
                post.account,
                post.status,
                post.network_id,
                post.url,
                post.error,
                json.dumps(post.notes),
                # Any other date is the one of what it holds.
                post.publish_at.isoformat()
                if post.publish_at and post.status == "scheduled"
                else None,
                finished,
                finished,
            ),
        )

    def save_checkpoint(
        self, bundle_id: str, asset_path: str, account: str, checkpoint: Checkpoint | None
    ) -> None:
        self._db.execute(
            "UPDATE posts SET checkpoint = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE bundle_id = ? AND asset_path = ? AND account = ?",
            (checkpoint and json.dumps(checkpoint), bundle_id, asset_path, account),
        )
