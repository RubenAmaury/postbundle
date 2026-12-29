"""The core's run loop: `validate` and `plan` check a bundle and upload nothing; `post` creates its
posts, or holds the ones their network has no drafts for; `publish` sends a held one; `run_due`
sends those whose date has passed; `status` tells what became of them."""

import hashlib
import re
import shlex
import sqlite3
from collections.abc import Callable, Collection, Mapping
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import cast

from postbundle import bundle as core
from postbundle.bundle import Plan, PlannedPost, Validation
from postbundle.journal import AlreadyRunning, Held, Journal, PostStatus
from postbundle.manifest import (
    MANIFEST_NAME,
    ManifestError,
    Network,
    Problem,
    RuleBroken,
    bundle_file,
    load_manifest,
    same_name,
)
from postbundle.ports import (
    Checkpoint,
    Clock,
    MediaInfo,
    MediaProbe,
    OutcomeUnknown,
    ProbeError,
    Publisher,
    PublishError,
)
from postbundle.rules import NAMES

TO_DO = ("not_posted", "held", "uploading", "failed", "unknown")
MAYBE_OUT = ("uploading", "unknown")
DONE = ("draft", "scheduled", "public")

LATE_AFTER = timedelta(hours=1)  # a post this far past its date is not sent by itself any more

Key = tuple[str, str, str]  # bundle ID, asset path, account


class Report(Validation):
    """What became of each post. When not `valid`, `errors` say why and nothing was posted."""

    bundle_id: str | None
    posts: list[PostStatus]


class DuePost(PostStatus):
    bundle_id: str


class DueReport(Validation):
    """What became of each post, of any bundle, whose date had come. One that could not go says why
    in its `error`. When not `valid`, `errors` say why no post was tried."""

    posts: list[DuePost]


def validate(
    bundle: Path, probe: MediaProbe, config: Path, state: Path, clock: Clock
) -> Validation:
    result = plan(bundle, probe, config, state, clock)
    return Validation(valid=result.valid, errors=result.errors)


def plan(bundle: Path, probe: MediaProbe, config: Path, state: Path, clock: Clock) -> Plan:
    """Every post of the bundle, and every rule broken. The journal is only read, when a date is
    past, to tell a post still to be sent from one that went out."""
    planned = core.plan(bundle, probe, config)
    late = _late(planned.posts, {}, clock.now())
    if planned.bundle_id is not None and late and (state / "journal.db").exists():
        try:
            with closing(Journal(state)) as journal:
                rows = _by_key(journal, planned.bundle_id)
            _name_as_recorded(planned.posts, bundle, rows)
            late = _late(planned.posts, rows, clock.now())
        except (OSError, sqlite3.Error) as error:
            late = [_journal_problem(state, error)]
    planned.errors += late
    planned.valid = not planned.errors
    return planned


def post(
    bundle: Path,
    probe: MediaProbe,
    config: Path,
    state: Path,
    publishers: Mapping[Network, Publisher],
    clock: Clock,
    retry_unknown: str | None = None,
) -> Report:
    """Creates every post that is not there yet, or none when any of them could not be created.
    `retry_unknown` names the one `unknown` post that the creator looked for and did not find."""
    planned = core.plan(bundle, probe, config)
    if not planned.valid or planned.bundle_id is None:
        return _refused(planned.bundle_id, planned.errors)
    bundle_id = planned.bundle_id

    def run(journal: Journal) -> Report:
        rows = _by_key(journal, bundle_id)
        _name_as_recorded(planned.posts, bundle, rows)
        retried = None
        if retry_unknown is not None:
            named = _parsed(retry_unknown)
            keys = [(p.asset_path, p.account) for p in planned.posts]
            retried = _find(named, keys) if named and named[0] == bundle_id else None
            if retried is None:
                message = f"the bundle has no post {retry_unknown!r} to retry"
                return _refused(bundle_id, [Problem(rule="unknown_post", message=message)])
        to_do = [
            p
            for p in planned.posts
            # One that is there and still has its checkpoint is unfinished (see `_create`).
            if _status(rows, p).status in TO_DO
            or journal.checkpoint(bundle_id, p.asset_path, p.account)
        ]
        errors = _late(to_do, rows, clock.now()) + _held_elsewhere(
            to_do, bundle, bundle_id, journal
        )
        if errors := errors or _cannot_post(to_do, publishers):
            return _refused(bundle_id, errors)
        for item in to_do:
            if publishers[item.network].holds(item):
                _hold(bundle, bundle_id, item, journal, _status(rows, item))
            else:
                again = (item.asset_path, item.account) == retried
                _create(bundle, bundle_id, item, journal, publishers, again)
        return _report(planned, journal, clock)

    return _report_of(bundle_id, _locked(state, bundle_id, run))


def publish(
    name: str,
    config: Path,
    state: Path,
    publishers: Mapping[Network, Publisher],
    clock: Clock,
    retry_unknown: bool = False,
) -> Report:
    """Sends one held post, named `<bundle ID>/<asset path>@<account>`, as it was held: when the
    bundle no longer says or holds the same, nothing goes out. One that is public stays as it is."""
    key = _parsed(name)
    if key is None:
        message = f"{name!r} is not a post: write <bundle ID>/<asset path>@<account>"
        return _refused(None, [Problem(rule="unknown_post", message=message)])
    sent = _locked(
        state, key[0], lambda journal: _send(key, journal, config, publishers, clock, retry_unknown)
    )
    return _report_of(key[0], sent)


def run_due(
    config: Path, state: Path, publishers: Mapping[Network, Publisher], clock: Clock
) -> DueReport:
    """Sends every held post whose date has passed, as `publish` does, but not one that is late by
    more than `LATE_AFTER`: that one is the creator's to send. A bundle that another run is posting
    waits for the next run."""
    try:
        journal = Journal(state)
    except (OSError, sqlite3.Error) as error:
        return DueReport(valid=False, errors=[_journal_problem(state, error)], posts=[])

    def due() -> dict[Key, PostStatus]:
        return {
            (bundle_id, row.asset_path, row.account): row
            for bundle_id, row in journal.held_with_date()
            if row.publish_at and row.publish_at <= clock.now() and not _is_late(row, clock)
        }

    posts = []
    with closing(journal):
        for key, listed in due().items():
            try:
                with journal.posting(key[0]):
                    if key not in due():  # another run sent it, or held it again, before the lock
                        continue
                    row = _send_due(key, journal, config, publishers, clock)
            except AlreadyRunning:
                busy = "another postbundle is posting its bundle: the next run-due tries again"
                row = listed.model_copy(update={"error": busy})
            posts.append(DuePost(bundle_id=key[0], **dict(_as_of(key[0], row, clock))))
    return DueReport(valid=True, errors=[], posts=posts)


def _send_due(
    key: Key,
    journal: Journal,
    config: Path,
    publishers: Mapping[Network, Publisher],
    clock: Clock,
) -> PostStatus:
    try:
        errors = _send(key, journal, config, publishers, clock, only_in_time=True).errors
        error = "; ".join(f"{problem.rule}: {problem.message}" for problem in errors)
    except Exception as crash:  # one post must not keep the others from going out
        # Without its text, which could hold anything: this ends up in a log.
        error = f"postbundle stopped at an error of its own ({type(crash).__name__})"
    row = _by_key(journal, key[0])[key[1:]]
    if error:
        row.error = error
        row.status = row.status if row.status in MAYBE_OUT else "failed"
        journal.record(key[0], row)
    return row


def status(bundle: Path, config: Path, state: Path, clock: Clock) -> Report:
    """What the journal has on each post of the bundle. Asks no network, needs no asset."""
    planned = core.plan(bundle, _NoProbe(), config)
    if planned.bundle_id is None:
        return _refused(None, planned.errors)
    try:
        journal = Journal(state)
    except (OSError, sqlite3.Error) as error:
        return _refused(planned.bundle_id, [_journal_problem(state, error)])
    with closing(journal):
        _name_as_recorded(planned.posts, bundle, _by_key(journal, planned.bundle_id))
        return _report(planned, journal, clock)


def _locked(state: Path, bundle_id: str, run: Callable[[Journal], Report]) -> Report | Problem:
    """What `run` returns, called while no other run can post the bundle, or why it was not."""
    try:
        journal = Journal(state)
    except (OSError, sqlite3.Error) as error:
        return _journal_problem(state, error)
    try:
        with closing(journal), journal.posting(bundle_id):
            return run(journal)
    except AlreadyRunning:
        message = "another postbundle is posting this bundle: wait for it, or stop it"
        return Problem(rule="already_running", message=message)


def _report_of(bundle_id: str, ran: Report | Problem) -> Report:
    return _refused(bundle_id, [ran]) if isinstance(ran, Problem) else ran


def _send(
    key: Key,
    journal: Journal,
    config: Path,
    publishers: Mapping[Network, Publisher],
    clock: Clock,
    retry_unknown: bool = False,
    only_in_time: bool = False,
) -> Report:
    bundle_id, _, account = key
    name = _name(*key)

    def refused(rule: str, message: str) -> Report:
        network = account.partition(":")[0]
        problem = Problem(rule=rule, message=message, account=account, network=network)
        return _refused(bundle_id, [problem])

    rows = _by_key(journal, bundle_id)
    recorded = _find(key, rows)
    if recorded is None:
        return refused("unknown_post", f"the journal has no post {name!r}")
    row, key = rows[recorded], (bundle_id, *recorded)
    if row.status != "public":
        held = journal.held(*key)
        if held is None:
            return refused("not_held", f"{name!r} is not held here: run post on its bundle")
        if errors := _cannot_post([held.post], publishers, publishing=True):
            return _refused(bundle_id, errors)
        if _changed(held, bundle_id, config):
            return refused(
                "changed_since_held",
                f"the bundle in {held.bundle} changed or is gone since this post was held: "
                "check it, run post on it to hold the post as it is now, and publish again",
            )
        # Asked last: the keychain may have waited for an answer, or the Mac slept.
        if only_in_time and _is_late(row, clock):
            return refused("missed_slot", "its date passed too long ago to send it by itself")
        publish_by = row.publish_at + LATE_AFTER if only_in_time and row.publish_at else None
        _create(held.bundle, bundle_id, held.post, journal, publishers, retry_unknown, publish_by)
        row = _by_key(journal, bundle_id)[recorded]
    row = _as_of(bundle_id, row, clock)
    return Report(valid=True, errors=[], bundle_id=bundle_id, posts=[row])


def _name(bundle_id: str, asset_path: str, account: str) -> str:
    """What `publish` takes."""
    return f"{bundle_id}/{asset_path}@{account}"


def _parsed(name: str) -> Key | None:
    match = re.fullmatch(r"([^/]+)/(.+)@([^@]+)", name, re.DOTALL)
    return (match[1], match[2], match[3]) if match else None


def _find(key: Key, posts: Collection[tuple[str, str]]) -> tuple[str, str] | None:
    """The post a typed name means: the exact one, or the only one macOS would take it for."""
    _, asset_path, account = key
    if (asset_path, account) in posts:
        return asset_path, account
    alike = [post for post in posts if post[1] == account and same_name(post[0], asset_path)]
    return alike[0] if len(alike) == 1 else None


def _name_as_recorded(
    posts: list[PlannedPost], bundle: Path, rows: Mapping[tuple[str, str], PostStatus]
) -> None:
    """Gives each post the path its row has, when that one is another spelling of the same file: an
    older version wrote it as typed, or the file was renamed since."""
    for item in posts:
        if (item.asset_path, item.account) in rows:
            continue
        for asset_path, account in rows:
            if account == item.account and _is_same_file(bundle, asset_path, item.asset_path):
                item.asset_path = asset_path
                break


def _is_same_file(bundle: Path, asset_path: str, other: str) -> bool:
    if not same_name(asset_path, other):
        return False
    try:  # a disk can be set to tell them apart
        return (bundle / asset_path).samefile(bundle / other)
    except OSError:
        return True


def _is_late(row: PostStatus, clock: Clock) -> bool:
    return row.publish_at is not None and clock.now() - row.publish_at > LATE_AFTER


def _as_of(bundle_id: str, row: PostStatus, clock: Clock) -> PostStatus:
    """The row, saying what its date means now."""
    if row.publish_at is None or row.status not in ("held", "uploading", "failed", "scheduled"):
        return row
    network = NAMES[cast(Network, row.account.partition(":")[0])]
    name = shlex.quote(_name(bundle_id, row.asset_path, row.account))
    missed = False
    if row.status == "scheduled":
        if row.publish_at > clock.now():
            return row
        note = (
            f"Its date has passed. postbundle has not asked {network} whether it is public: look "
            f"at {row.url}"
        )
    elif row.status == "uploading":
        note = (
            "It may be out: a run was cut short while sending it, or still is at it. This asks "
            f"{network} first, and sends it only if it is not out: postbundle publish {name}"
        )
    elif missed := _is_late(row, clock):
        note = (
            f"MISSED: it did not go out at its date. Send it now: postbundle publish {name}, or "
            "change its publish_at and run post on its bundle again"
        )
    else:
        note = (
            "postbundle run-due sends it at its date. It runs by itself while this Mac is on and "
            "awake, once you have run: postbundle schedule install"
        )
    return row.model_copy(update={"missed": missed, "notes": [note, *row.notes]})


class _NoProbe:
    def probe(self, path: Path) -> MediaInfo:
        raise ProbeError("only the manifest was asked for")


def _hold(
    bundle: Path, bundle_id: str, item: PlannedPost, journal: Journal, row: PostStatus
) -> None:
    """Keeps the post as the bundle has it now. One that may be out keeps saying so."""
    key: Key = (bundle_id, item.asset_path, item.account)
    try:
        path = bundle_file(bundle, item.asset_path)
        held = Held(bundle=bundle.resolve(), asset_sha256=_sha256(path), post=item)
    except (OSError, RuleBroken) as error:
        if row.status not in MAYBE_OUT:
            row = row.model_copy(update={"status": "failed", "error": str(error), "notes": []})
            journal.record(bundle_id, row)
        journal.save_held(*key, None)
        return
    if row.status not in MAYBE_OUT:
        name = shlex.quote(_name(*key))
        notes = [f"Nothing is on {NAMES[item.network]} yet. To send it: postbundle publish {name}"]
        if item.ai_generated is None:
            notes.append("ai_generated is not declared: set it if realistic parts are AI-made")
        row = PostStatus(
            asset_path=item.asset_path, account=item.account, status="held", notes=notes
        )
        journal.record(bundle_id, row)
    journal.save_held(*key, held)


def _held_elsewhere(
    to_do: list[PlannedPost], bundle: Path, bundle_id: str, journal: Journal
) -> list[Problem]:
    """The posts held from another folder whose manifest has the same bundle ID: this one would
    silently take their place. A folder that was moved leaves no manifest behind."""
    errors = []
    for item in to_do:
        held = journal.held(bundle_id, item.asset_path, item.account)
        if held is None or not _is_bundle(held.bundle, bundle_id) or held.bundle.samefile(bundle):
            continue
        message = (
            f"{held.bundle} has the same bundle ID, {bundle_id}, and its post is held: give "
            f"{bundle.resolve()} an id of its own, or delete the {MANIFEST_NAME} of the other one"
        )
        errors.append(
            Problem(
                rule="held_from_another_folder",
                message=message,
                asset=item.asset,
                account=item.account,
                network=item.network,
            )
        )
    return errors


def _is_bundle(folder: Path, bundle_id: str) -> bool:
    """Also when its manifest cannot be read, as in the middle of an edit."""
    try:
        return load_manifest(folder).id == bundle_id
    except ManifestError:
        return (folder / MANIFEST_NAME).exists()


def _changed(held: Held, bundle_id: str, config: Path) -> bool:
    """Whether the creator would now find something else in the bundle than what is held."""
    now = core.plan(held.bundle, _NoProbe(), config)
    try:
        return (
            now.bundle_id != bundle_id
            or not any(
                item.model_copy(update={"asset_path": held.post.asset_path}) == held.post
                and _is_same_file(held.bundle, item.asset_path, held.post.asset_path)
                for item in now.posts
            )
            or _sha256(bundle_file(held.bundle, held.post.asset_path)) != held.asset_sha256
        )
    except (OSError, RuleBroken):
        return True


def _sha256(path: Path) -> str:
    with path.open("rb") as asset:
        return hashlib.file_digest(asset, "sha256").hexdigest()


def _create(
    bundle: Path,
    bundle_id: str,
    item: PlannedPost,
    journal: Journal,
    publishers: Mapping[Network, Publisher],
    retry_unknown: bool,
    publish_by: datetime | None = None,
) -> None:
    result = PostStatus(asset_path=item.asset_path, account=item.account, status="uploading")
    key: Key = (bundle_id, item.asset_path, item.account)
    before = _by_key(journal, bundle_id).get((item.asset_path, item.account))
    if before is None or before.status not in DONE:  # an unfinished one stays there meanwhile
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
            bundle_file(bundle, item.thumbnail_path) if item.thumbnail_path else None,
            publish_by,
        )
        result.status = created.status
    except (PublishError, RuleBroken) as error:
        result.status = "unknown" if isinstance(error, OutcomeUnknown) else "failed"
        result.error = str(error)
        if result.status == "unknown":
            name = shlex.quote(_name(*key))
            again = (
                f"publish {name} --retry-unknown"
                if publishers[item.network].holds(item)
                else f"post {shlex.quote(str(bundle.resolve()))} --retry-unknown {name}"
            )
            result.error += f". Only if it is not there, send it again: postbundle {again}"
        created = error.created if isinstance(error, PublishError) else None
    if created:
        result.network_id, result.url, result.notes = created.network_id, created.url, created.notes
        result.publish_at = created.publish_at
    finished = result.status in DONE and created is not None and not created.unfinished
    journal.record(bundle_id, result, finished)


def _cannot_post(
    to_do: list[PlannedPost], publishers: Mapping[Network, Publisher], publishing: bool = False
) -> list[Problem]:
    """What only the adapters know, asked before the first upload. A post that is only going to be
    held needs no login yet."""
    errors = []
    accounts: dict[str, str | None] = {}
    for item in to_do:
        publisher = publishers.get(item.network)
        broken = None
        if publisher is None:
            broken = ("network_unsupported", f"postbundle cannot post to {NAMES[item.network]} yet")
        elif publishing or not publisher.holds(item):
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


def _late(
    posts: list[PlannedPost], rows: dict[tuple[str, str], PostStatus], now: datetime
) -> list[Problem]:
    """The posts still to be sent whose date is past: a network could publish them at once. Not the
    ones a network has or may have, nor the ones held with that date before it passed."""
    errors = []
    for item in posts:
        row = _status(rows, item)
        if item.publish_at is None or item.publish_at > now or item.mode != "scheduled":
            continue
        if row.status in DONE + MAYBE_OUT or row.network_id or row.publish_at == item.publish_at:
            continue
        errors.append(
            Problem(
                rule="date_in_the_past",
                message=f"publish_at {item.publish_at.isoformat()} is past: give a later date",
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


def _report(planned: Plan, journal: Journal, clock: Clock) -> Report:
    """The manifest's posts in its order, then any the journal has that it no longer lists."""
    assert planned.bundle_id is not None
    rows = _by_key(journal, planned.bundle_id)
    listed = [_status(rows, item) for item in planned.posts]
    keys = {(row.asset_path, row.account) for row in listed}
    others = [row for key, row in rows.items() if key not in keys]
    posts = [_as_of(planned.bundle_id, row, clock) for row in listed + others]
    return Report(valid=True, errors=[], bundle_id=planned.bundle_id, posts=posts)


def _refused(bundle_id: str | None, errors: list[Problem]) -> Report:
    return Report(valid=False, errors=errors, bundle_id=bundle_id, posts=[])


def _journal_problem(state: Path, error: Exception) -> Problem:
    return Problem(rule="journal_unusable", message=f"cannot use the journal in {state}: {error}")
