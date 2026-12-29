"""The core's run loop: `post` creates a bundle's posts, `status` tells what became of them."""

import sqlite3
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path

from postbundle.bundle import Plan, PlannedPost, Validation, plan
from postbundle.journal import AlreadyRunning, Journal, PostStatus
from postbundle.manifest import Network, Problem, RuleBroken, bundle_file
from postbundle.ports import (
    Checkpoint,
    MediaInfo,
    MediaProbe,
    OutcomeUnknown,
    ProbeError,
    Publisher,
    PublishError,
)
from postbundle.rules import NAMES

TO_DO = ("not_posted", "uploading", "failed", "unknown")


class Report(Validation):
    """What became of each post. When not `valid`, `errors` say why and nothing was posted."""

    bundle_id: str | None
    posts: list[PostStatus]


def post(
    bundle: Path,
    probe: MediaProbe,
    config: Path,
    state: Path,
    publishers: Mapping[Network, Publisher],
    retry_unknown: bool = False,
) -> Report:
    """Creates every post that is not there yet, or none when any of them could not be created."""
    planned = plan(bundle, probe, config)
    if not planned.valid or planned.bundle_id is None:
        return _refused(planned, planned.errors)
    try:
        journal = Journal(state)
    except (OSError, sqlite3.Error) as error:
        return _refused(planned, [_journal_problem(state, error)])
    try:
        with closing(journal), journal.posting():
            rows = _by_key(journal, planned.bundle_id)
            to_do = [p for p in planned.posts if _status(rows, p).status in TO_DO]
            if errors := _cannot_post(to_do, publishers):
                return _refused(planned, errors)
            for item in to_do:
                _create(bundle, planned.bundle_id, item, journal, publishers, retry_unknown)
            return _report(planned, journal)
    except AlreadyRunning:
        message = "another postbundle is posting: wait for it, or stop it"
        return _refused(planned, [Problem(rule="already_running", message=message)])


def status(bundle: Path, config: Path, state: Path) -> Report:
    """What the journal has on each post of the bundle. Asks no network, needs no asset."""
    planned = plan(bundle, _NoProbe(), config)
    if planned.bundle_id is None:
        return _refused(planned, planned.errors)
    try:
        journal = Journal(state)
    except (OSError, sqlite3.Error) as error:
        return _refused(planned, [_journal_problem(state, error)])
    with closing(journal):
        return _report(planned, journal)


class _NoProbe:
    def probe(self, path: Path) -> MediaInfo:
        raise ProbeError("status does not look at the assets")


def _create(
    bundle: Path,
    bundle_id: str,
    item: PlannedPost,
    journal: Journal,
    publishers: Mapping[Network, Publisher],
    retry_unknown: bool,
) -> None:
    result = PostStatus(asset_path=item.asset_path, account=item.account, status="uploading")
    key = (bundle_id, item.asset_path, item.account)
    journal.record(bundle_id, result)

    def save(checkpoint: Checkpoint) -> None:
        journal.save_checkpoint(*key, checkpoint)

    created = None
    try:
        created = publishers[item.network].create(
            item,
            bundle_file(bundle, item.asset_path),
            journal.checkpoint(*key),
            save,
            retry_unknown,
        )
        result.status = "draft"
    except (PublishError, RuleBroken) as error:
        result.status = "unknown" if isinstance(error, OutcomeUnknown) else "failed"
        result.error = str(error)
        created = error.created if isinstance(error, PublishError) else None
    if created:
        result.network_id, result.url, result.notes = created.network_id, created.url, created.notes
    journal.record(bundle_id, result)
    if result.status == "draft":
        journal.save_checkpoint(*key, None)


def _cannot_post(
    to_do: list[PlannedPost], publishers: Mapping[Network, Publisher]
) -> list[Problem]:
    """What only the adapters know, asked before the first upload."""
    errors = []
    accounts: dict[str, str | None] = {}
    for item in to_do:
        publisher = publishers.get(item.network)
        broken = (
            publisher.refusal(item)
            if publisher
            else ("network_unsupported", f"postbundle cannot post to {NAMES[item.network]} yet")
        )
        if publisher and not broken:
            if item.account not in accounts:
                accounts[item.account] = publisher.account_problem(item.account)
            if problem := accounts[item.account]:
                broken = ("account_not_ready", problem)
        if broken:
            errors.append(
                Problem(
                    rule=broken[0],
                    message=broken[1],
                    asset=item.asset,
                    account=item.account,
                    network=item.network,
                )
            )
    return errors


def _by_key(journal: Journal, bundle_id: str) -> dict[tuple[str, str], PostStatus]:
    return {(row.asset_path, row.account): row for row in journal.posts(bundle_id)}


def _status(rows: dict[tuple[str, str], PostStatus], item: PlannedPost) -> PostStatus:
    return rows.get(
        (item.asset_path, item.account),
        PostStatus(asset_path=item.asset_path, account=item.account),
    )


def _report(planned: Plan, journal: Journal) -> Report:
    """The manifest's posts in its order, then any the journal has that it no longer lists."""
    assert planned.bundle_id is not None
    rows = _by_key(journal, planned.bundle_id)
    listed = [_status(rows, item) for item in planned.posts]
    keys = {(row.asset_path, row.account) for row in listed}
    others = [row for key, row in rows.items() if key not in keys]
    return Report(valid=True, errors=[], bundle_id=planned.bundle_id, posts=listed + others)


def _refused(planned: Plan, errors: list[Problem]) -> Report:
    return Report(valid=False, errors=errors, bundle_id=planned.bundle_id, posts=[])


def _journal_problem(state: Path, error: Exception) -> Problem:
    return Problem(rule="journal_unusable", message=f"cannot use the journal in {state}: {error}")
