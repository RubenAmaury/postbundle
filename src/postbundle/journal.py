"""The journal: what happened to every post, in SQLite. One row per bundle, asset and account."""

import fcntl
import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from postbundle.ports import Checkpoint

Status = Literal["not_posted", "uploading", "draft", "failed", "unknown"]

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


class PostStatus(BaseModel):
    """What the journal knows of a post. `failed` says why in `error` and is tried again by the
    next `post`; so is `uploading`, one that was cut short or is still going in another run.
    `unknown` may be on the network already. `notes` are what the creator has to know or do."""

    asset_path: str
    account: str
    status: Status = "not_posted"
    network_id: str | None = None
    url: str | None = None
    error: str | None = None
    notes: list[str] = []


class AlreadyRunning(Exception):
    """Another process is posting with this journal."""


class Journal:
    def __init__(self, directory: Path) -> None:
        """Private to the user: a checkpoint can hold an upload's address, which is a key to it."""
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._lock = directory / "post.lock"
        path = directory / "journal.db"
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        self._db = sqlite3.connect(path, autocommit=True)
        self._db.execute(SCHEMA)

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def posting(self) -> Iterator[None]:
        """Holds the journal's lock, so that two runs never send the same post.

        shortcut: one lock for every bundle, use one per bundle when two should post at once.
        """
        with open(os.open(self._lock, os.O_CREAT | os.O_RDWR, 0o600)) as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise AlreadyRunning from error
            yield

    def posts(self, bundle_id: str) -> list[PostStatus]:
        rows = self._db.execute(
            "SELECT asset_path, account, status, network_id, url, error, notes FROM posts "
            "WHERE bundle_id = ? ORDER BY rowid",
            (bundle_id,),
        )
        fields = ("asset_path", "account", "status", "network_id", "url", "error")
        return [
            PostStatus(**dict(zip(fields, row, strict=False)), notes=json.loads(row[6]))
            for row in rows
        ]

    def checkpoint(self, bundle_id: str, asset_path: str, account: str) -> Checkpoint | None:
        row = self._db.execute(
            "SELECT checkpoint FROM posts WHERE bundle_id = ? AND asset_path = ? AND account = ?",
            (bundle_id, asset_path, account),
        ).fetchone()
        return json.loads(row[0]) if row and row[0] else None

    def record(self, bundle_id: str, post: PostStatus) -> None:
        """Writes the post's row. Its checkpoint stays."""
        self._db.execute(
            "INSERT INTO posts (bundle_id, asset_path, account, status, network_id, url, error, "
            "notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT DO UPDATE SET status = excluded.status, network_id = excluded.network_id, "
            "url = excluded.url, error = excluded.error, notes = excluded.notes, "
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
