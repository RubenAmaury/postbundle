"""`uv run release <minor|patch> [ref] [--dry-run]` releases a commit origin has (ADR 0001).

It runs the whole gate on the commit as it is, merges it into `production` through the pull request
`release/vX.Y.Z`, tags it and creates the GitHub release; the tag starts publish.yml, which
publishes the package to PyPI. A dry run prints every command and runs only those that change
nothing on GitHub. Release steps for a person are in docs/releasing.md.
"""

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

VERSION = re.compile(r"v\d+\.\d+\.\d+", re.ASCII)


class ReleaseError(Exception):
    pass


def versions(tags: str) -> list[str]:
    """The vX.Y.Z tags among these lines, oldest first."""
    found = [tag for tag in tags.splitlines() if VERSION.fullmatch(tag)]
    return sorted(found, key=lambda tag: [int(part) for part in tag[1:].split(".")])


def bumped(latest: str, bump: str) -> str:
    major, minor, patch = (int(part) for part in latest[1:].split("."))
    return f"v{major}.{minor + 1}.0" if bump == "minor" else f"v{major}.{minor}.{patch + 1}"


def spawn(*command: str) -> subprocess.CompletedProcess[str]:
    print("$", shlex.join(command), flush=True)
    return subprocess.run(command, capture_output=True, text=True)


def read(*command: str) -> str:
    """Runs a command that changes nothing on origin (a dry run makes these too)."""
    run = spawn(*command)
    if run.returncode != 0:
        raise ReleaseError(f"{shlex.join(command)} failed: {run.stderr.strip()}")
    return run.stdout.strip()


def is_ancestor(ancestor: str, descendant: str) -> bool:
    return spawn("git", "merge-base", "--is-ancestor", ancestor, descendant).returncode == 0


def fetched_versions() -> list[str]:
    read("git", "fetch", "--tags", "origin")
    return versions(read("git", "tag", "--list"))


def gate_passed(commit_sha: str) -> bool:
    """Whether the newest local-ci status says every layer passed on this very commit."""
    run = spawn("gh", "api", f"repos/{{owner}}/{{repo}}/commits/{commit_sha}/statuses")
    statuses = json.loads(run.stdout) if run.returncode == 0 else []
    newest = next((status for status in statuses if status["context"] == "local-ci"), None)
    if not newest or newest["state"] != "success":
        return False
    passed = rf"(\d+)/\1 layers passed, merge {commit_sha[:7]}\b"
    return re.match(passed, newest["description"] or "") is not None


def merged_into_production(commit_sha: str) -> bool:
    """Whether a release pull request merged it: the second parent of a merge on production."""
    merges = read("git", "rev-list", "--first-parent", "--merges", "--parents", "origin/production")
    return any(line.split()[2] == commit_sha for line in merges.splitlines())


def release(bump: str, ref: str, dry_run: bool) -> None:
    again = shlex.join(["uv", "run", "release", bump, ref])

    def act(command: list[str]) -> int:
        """Runs a command that changes something on GitHub, or waits for one that did."""
        print("would run:" if dry_run else "$", shlex.join(command), flush=True)
        return 0 if dry_run else subprocess.run(command).returncode

    tags = fetched_versions()
    commit_sha = read("git", "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
    sha7 = commit_sha[:7]
    if not read("git", "branch", "-r", "--contains", commit_sha, "--list", "origin/*"):
        raise ReleaseError(f"origin does not have {sha7}; push it first.")
    on_origin = read("git", "ls-remote", "--tags", "--refs", "origin").replace("refs/tags/", "")
    local_only = " ".join(tag for tag in tags if tag not in on_origin.split())
    if local_only:
        raise ReleaseError(
            f"{local_only} is here but not on origin: finish that release (git push origin "
            f"{local_only}, then its GitHub release) or drop it (git tag -d {local_only})."
        )
    if not tags:
        raise ReleaseError("no version tag yet: tag the baseline first (docs/releasing.md).")
    latest, version = tags[-1], bumped(tags[-1], bump)
    if tagged := versions(read("git", "tag", "--points-at", commit_sha)):
        raise ReleaseError(f"{sha7} is already {tagged[-1]}.")
    # Versions form one line, which is why a release merges into production without a conflict.
    if not is_ancestor(latest, commit_sha):
        raise ReleaseError(
            f"{sha7} does not descend from {latest}: merge {latest} into its branch (a real merge, "
            f"not a squash), or cut the fix from {latest}."
        )
    print(f"release: {version} on {sha7}, after {latest}", flush=True)

    # A release resumed after a later step failed does not repeat a gate this commit passed.
    if gate_passed(commit_sha):
        print(f"release: the gate already passed on {sha7}", flush=True)
    else:
        default_gate = Path.home() / ".claude/agent-skills/scripts/local_ci.py"
        gate = [os.environ.get("LOCAL_CI") or str(default_gate), "--as-is", commit_sha]
        if (exit_code := act(gate)) != 0:
            why = "is red" if exit_code == 1 else f"did not run (exit {exit_code})"
            raise ReleaseError(
                f"the gate {why} on {sha7}; nothing was pushed or tagged. To try again: {again}"
            )
    # The gate takes a while: a version tagged meanwhile changes this one's number.
    if (newer := fetched_versions()[-1]) != latest:
        raise ReleaseError(
            f"{newer} was tagged while the gate ran; nothing was pushed or tagged. "
            f"To try again: {again}"
        )

    subjects = read("git", "log", "--no-merges", "--format=- %s", f"{latest}..{commit_sha}")
    # Kept after the run: the command that resumes a failed release names it.
    notes = Path(tempfile.mkdtemp(prefix="postbundle-release-")) / "notes.md"
    notes.write_text(subjects + "\n")

    branch = f"release/{version}"
    pause = ["sleep", "30"]
    # GitHub matches a required check by its name on the commit, so a ci-ok the commit got elsewhere
    # would let the merge through before this pull request's scan reports: wait for its own run.
    own_run = (
        f"gh run list --workflow ci.yml --event pull_request --branch {branch}"
        f" --commit {commit_sha} --limit 1 --json databaseId | tr -cd 0-9"
    )
    scan_script = (
        f'for attempt in $(seq 20); do run=$({own_run}); [ -z "$run" ] || break; sleep 15; done; '
        'gh run watch "${run:?the release pull request started no ci.yml run}" --exit-status'
    )
    scan = ["sh", "-c", scan_script]
    checks = ["gh", "pr", "checks", branch, "--required", "--watch"]
    merge = ["gh", "pr", "merge", branch, "--merge", "--delete-branch"]
    merge += ["--match-head-commit", commit_sha]
    tag = ["git", "tag", "-a", version, commit_sha, "-m", version]
    publish = ["gh", "release", "create", version, "--verify-tag", "--title", version]
    steps = [tag, ["git", "push", "origin", version], [*publish, "--notes-file", str(notes)]]

    if not merged_into_production(commit_sha):
        if is_ancestor(commit_sha, "origin/production"):
            raise ReleaseError(
                f"{sha7} is already in production under a later release, so no pull request can "
                "merge it again: release that later commit or a newer one."
            )
        listing = ["--head", branch, "--base", "production", "--state", "open", "--json", "number"]
        # A release that stopped on a red check left its pull request open: move it to this commit.
        if json.loads(read("gh", "pr", "list", *listing)):
            pull_request = ["gh", "pr", "edit", branch]
        else:
            pull_request = ["gh", "pr", "create", "--base", "production", "--head", branch]
            pull_request += ["--title", version]
        steps = [
            ["git", "push", "--force", "origin", f"{commit_sha}:refs/heads/{branch}"],
            [*pull_request, "--body-file", str(notes)],
            pause,
            scan,
            checks,
            merge,
            *steps,
        ]

    reasons = {
        "sh": "the pull request's own scan is red, or Actions never started it",
        "checks": "a required check is red, or gh could not read the checks",
        "merge": "GitHub refuses the merge; its message above says why",
    }
    index = refusals = 0
    while index < len(steps):
        step = steps[index]
        if act(step) == 0:
            index += 1
            continue
        # GitHub refuses the merge while a required check is not reported yet: wait and look again.
        if step is merge and refusals < 4:
            refusals += 1
            index = steps.index(pause)
            continue
        reason = next((reasons[w] for w in step[:3] if w in reasons), "its message is above")
        done = [shlex.join(s) for s in steps[:index] if s not in (pause, scan, checks)]
        message = [f"{shlex.join(step)} failed: {reason}."]
        message += ["Already done:", *(f"  {line}" for line in done or ["nothing"])]
        message += ["To resume, run this:", "  " + " && ".join(map(shlex.join, steps[index:]))]
        if index < steps.index(tag):
            message += [
                f"Nothing is tagged. When the fix is a new commit, land it and run: {again}"
            ]
        raise ReleaseError("\n".join(message))
    if dry_run:
        print(f"release: dry run, so {version} was not gated, merged, tagged or released.")
    else:
        print(f"release: {version} is merged, tagged and released; publish.yml sends it to PyPI.")


def main() -> int:
    parser = argparse.ArgumentParser(prog="uv run release", description="Release a version.")
    parser.add_argument("bump", choices=["minor", "patch"])
    parser.add_argument("ref", nargs="?", default="origin/main", help="default: %(default)s")
    parser.add_argument("--dry-run", action="store_true", help="print every step, change nothing")
    args = parser.parse_args()
    try:
        release(args.bump, args.ref, args.dry_run)
    except ReleaseError as error:
        print(f"release: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
