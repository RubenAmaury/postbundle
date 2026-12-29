"""`uv run release`, run as a command: real git on a scratch origin, a fake `gh` and local_ci.py."""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[2]
SCRIPT = ROOT / "scripts" / "release.py"

# The real git first: macOS's /usr/bin/git is a slow shim, and these tests run git by the hundred.
GIT_BIN = subprocess.run(["git", "--exec-path"], capture_output=True, text=True).stdout.strip()
PATH = f"{GIT_BIN}:{os.environ['PATH']}"
# Git that ignores the developer's own config (signing, hooks) and needs no identity.
GIT_ENV = {
    "PATH": PATH,
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.test",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.test",
}

# GitHub as the release needs it: one open pull request, the ci.yml run it started, its required
# checks, and a merge it refuses until they pass.
FAKE_GH = r"""#!/bin/bash
echo "gh $*" >> "$CALLS"
[ "$1 $2" != "${GH_FAILS:-}" ] || exit 1
origin() { git --git-dir="$ORIGIN" "$@"; }
case "$1 $2" in
  "api "*) cat "$STATUSES" ;;
  "pr list") if [ -e "$PULL_REQUEST" ]; then echo '[{"number":7}]'; else echo '[]'; fi ;;
  "pr create")
    [ ! -e "$PULL_REQUEST" ] || exit 1
    origin rev-parse --quiet --verify "refs/heads/$6" > /dev/null || exit 1
    echo 0 > "$PULL_REQUEST" ;;
  "pr edit") [ -e "$PULL_REQUEST" ] ;;
  "run list")
    [ -e "$PULL_REQUEST" ] || exit 1
    [ -n "${NO_RUN:-}" ] && echo '[]' || echo '[{"databaseId":42}]' ;;
  "run watch") [ "$3" = 42 ] && exit "${SCAN_EXIT:-0}" ;;
  "pr checks") [ -e "$PULL_REQUEST" ] && exit "${CHECKS_EXIT:-0}" ;;
  "pr merge")
    [ -e "$PULL_REQUEST" ] || exit 1
    refusals=$(cat "$PULL_REQUEST")
    echo $((refusals + 1)) > "$PULL_REQUEST"
    [ "$refusals" -ge "${MERGE_REFUSALS:-0}" ] || exit 1
    head=$(origin rev-parse "refs/heads/$3")
    [ "$head" = "$7" ] || exit 1
    merge=$(origin commit-tree -p production -p "$head" -m "Merge $3" "$head^{tree}")
    origin update-ref refs/heads/production "$merge"
    origin update-ref -d "refs/heads/$3"
    rm "$PULL_REQUEST"
    echo "merged $head (tags: $(git tag --list | xargs))" >> "$CALLS" ;;
  "release create") origin rev-parse --quiet --verify "refs/tags/$3" > /dev/null ;;
esac
"""

# It logs the tags it sees, to prove the gate runs before the tag is made.
FAKE_LOCAL_CI = r"""#!/bin/bash
echo "local_ci $* (tags: $(git tag --list | xargs))" >> "$CALLS"
[ -z "${TAGGED_MEANWHILE:-}" ] || git --git-dir="$ORIGIN" tag "$TAGGED_MEANWHILE" main
exit "${LOCAL_CI_EXIT:-0}"
"""


def git(cwd: Path, *args: str) -> str:
    run = subprocess.run(["git", *args], cwd=cwd, env=GIT_ENV, capture_output=True, text=True)
    assert run.returncode == 0, f"git {' '.join(args)}: {run.stderr}"
    return run.stdout.strip()


def commit(repo: Path, subject: str) -> str:
    (repo / "file.txt").write_text(subject)
    git(repo, "add", ".")
    git(repo, "commit", "--quiet", "-m", subject)
    return git(repo, "rev-parse", "HEAD")


def executable(path: Path, content: str) -> None:
    path.write_text(content)
    path.chmod(0o755)


@pytest.fixture(scope="session")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A clone of a scratch origin: main is two commits past v0.1.0, production is at v0.1.0."""
    folder = tmp_path_factory.mktemp("release-template")
    origin, repo, fakes = folder / "origin.git", folder / "repo", folder / "fakes"
    git(folder, "init", "--quiet", "--bare", "-b", "main", str(origin))
    # ORIGIN_REFUSES names a ref origin will not take, as when a push fails half way.
    (fakes / "hooks").mkdir(parents=True)
    git(origin, "config", "core.hooksPath", str(fakes / "hooks"))
    executable(fakes / "hooks" / "update", '#!/bin/bash\n[ "$1" != "${ORIGIN_REFUSES:-}" ]\n')
    git(folder, "init", "--quiet", "-b", "main", str(repo))
    git(repo, "remote", "add", "origin", "../origin.git")
    commit(repo, "Base")
    git(repo, "tag", "-a", "v0.1.0", "-m", "v0.1.0")
    git(repo, "push", "--quiet", "origin", "main", "v0.1.0", "main:production")
    commit(repo, "Add the plan command")
    commit(repo, "Quote $(touch owned) `safely`")
    git(repo, "push", "--quiet", "origin", "main")
    executable(fakes / "gh", FAKE_GH)
    executable(fakes / "local_ci", FAKE_LOCAL_CI)
    executable(fakes / "sleep", '#!/bin/bash\necho "sleep $*" >> "$CALLS"\n')
    (folder / "statuses.json").write_text("[]")
    return folder


class Scratch:
    """One test's copy of the template, with the release command run inside its clone."""

    def __init__(self, template: Path, folder: Path) -> None:
        # Fakes are shared, not copied: macOS checks every new executable on its first run, slowly.
        shutil.copytree(template, folder, ignore=shutil.ignore_patterns("fakes"))
        self.folder, self.repo, self.origin = folder, folder / "repo", folder / "origin.git"
        self.statuses = folder / "statuses.json"
        self.base_sha = git(self.origin, "rev-parse", "production")
        self.main_sha = git(self.origin, "rev-parse", "main")
        self.env = GIT_ENV | {
            "PATH": f"{template / 'fakes'}:{PATH}",
            "LOCAL_CI": str(template / "fakes" / "local_ci"),
            "CALLS": str(folder / "calls.log"),
            "STATUSES": str(self.statuses),
            "ORIGIN": str(self.origin),
            "PULL_REQUEST": str(folder / "pull-request"),
            "TMPDIR": str(folder),
        }

    def run(self, *args: str, **extra: str) -> tuple[int, str]:
        run = subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=self.repo,
            env=self.env | extra,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        return run.returncode, run.stdout

    @property
    def raw_calls(self) -> list[str]:
        log = self.folder / "calls.log"
        return log.read_text().splitlines() if log.exists() else []

    @property
    def calls(self) -> list[str]:
        """Calls to the fakes, without the notes file's path, which differs in every run."""
        return [re.sub(r" \S+/notes\.md$", " <notes>", call) for call in self.raw_calls]

    def called(self, prefix: str) -> bool:
        return any(call.startswith(prefix) for call in self.calls)

    def resume(self, output: str) -> tuple[str, int]:
        match = re.search(r"^To resume.*\n {2}(.+)$", output, re.MULTILINE)
        assert match, output
        run = subprocess.run(["bash", "-c", match[1]], cwd=self.repo, env=self.env)
        return match[1], run.returncode

    def assert_released(self, version: str, commit_sha: str) -> None:
        assert git(self.origin, "rev-parse", "production^2") == commit_sha
        assert git(self.origin, "rev-parse", f"{version}^{{commit}}") == commit_sha
        assert git(self.origin, "cat-file", "-t", version) == "tag"
        assert git(self.origin, "branch", "--list", "release/*") == ""
        assert self.calls[-1].startswith(f"gh release create {version} ")

    def assert_nothing_merged_or_tagged(self) -> None:
        assert git(self.origin, "rev-parse", "production") == self.base_sha
        assert git(self.repo, "tag", "--list") == "v0.1.0"
        assert not self.called("merged") and not self.called("gh release")


@pytest.fixture
def scratch(template: Path, tmp_path: Path) -> Scratch:
    return Scratch(template, tmp_path / "case")


def test_gates_the_commit_merges_its_pull_request_then_tags_and_releases(scratch: Scratch) -> None:
    status, output = scratch.run("minor")

    assert status == 0, output
    sha = scratch.main_sha
    assert scratch.calls == [
        f"gh api repos/{{owner}}/{{repo}}/commits/{sha}/statuses",
        f"local_ci --as-is {sha} (tags: v0.1.0)",
        "gh pr list --head release/v0.2.0 --base production --state open --json number",
        "gh pr create --base production --head release/v0.2.0 --title v0.2.0 --body-file <notes>",
        "sleep 30",
        "gh run list --workflow ci.yml --event pull_request --branch release/v0.2.0 "
        f"--commit {sha} --limit 1 --json databaseId",
        "gh run watch 42 --exit-status",
        "gh pr checks release/v0.2.0 --required --watch",
        f"gh pr merge release/v0.2.0 --merge --delete-branch --match-head-commit {sha}",
        f"merged {sha} (tags: v0.1.0)",
        "gh release create v0.2.0 --verify-tag --title v0.2.0 --notes-file <notes>",
    ]
    scratch.assert_released("v0.2.0", sha)
    notes = Path(scratch.raw_calls[-1].split()[-1]).read_text()
    assert notes == "- Quote $(touch owned) `safely`\n- Add the plan command\n"
    assert not (scratch.repo / "owned").exists()


def test_dry_run_prints_every_step_and_changes_nothing(scratch: Scratch) -> None:
    before = git(scratch.origin, "for-each-ref")

    status, output = scratch.run("patch", "--dry-run", LOCAL_CI="", HOME="/somewhere")

    assert status == 0, output
    sha = scratch.main_sha
    steps = [
        f"/somewhere/.claude/agent-skills/scripts/local_ci.py --as-is {sha}",
        f"git push --force origin {sha}:refs/heads/release/v0.1.1",
        "gh pr create --base production --head release/v0.1.1",
        "gh run watch",
        "gh pr checks release/v0.1.1 --required --watch",
        "gh pr merge release/v0.1.1 --merge",
        f"git tag -a v0.1.1 {sha} -m v0.1.1",
        "git push origin v0.1.1",
        "gh release create v0.1.1",
    ]
    would_run = "\n".join(line for line in output.splitlines() if line.startswith("would run: "))
    positions = [would_run.find(step) for step in steps]
    assert -1 not in positions and positions == sorted(positions), output
    assert git(scratch.origin, "for-each-ref") == before
    assert git(scratch.repo, "tag", "--list") == "v0.1.0"
    assert [call.split()[1:3] for call in scratch.calls] == [
        ["api", f"repos/{{owner}}/{{repo}}/commits/{sha}/statuses"],
        ["pr", "list"],
    ]


def test_releases_a_fix_cut_from_the_latest_version(scratch: Scratch) -> None:
    git(scratch.repo, "checkout", "--quiet", "-b", "fix/typo", "v0.1.0")
    fix_sha = commit(scratch.repo, "Fix a typo")
    git(scratch.repo, "push", "--quiet", "origin", "fix/typo")

    status, output = scratch.run("patch", "origin/fix/typo")

    assert status == 0, output
    scratch.assert_released("v0.1.1", fix_sha)


def test_refuses_a_commit_that_already_has_a_version(scratch: Scratch) -> None:
    status, output = scratch.run("patch", "v0.1.0")
    assert (status, scratch.calls) == (1, [])
    assert "already v0.1.0" in output


def test_refuses_a_commit_that_does_not_descend_from_the_latest_version(scratch: Scratch) -> None:
    git(scratch.repo, "checkout", "--quiet", "-b", "fix/typo", "v0.1.0")
    commit(scratch.repo, "Fix a typo")
    git(scratch.repo, "tag", "-a", "v0.1.1", "-m", "v0.1.1")
    git(scratch.repo, "push", "--quiet", "origin", "v0.1.1")

    status, output = scratch.run("minor")

    assert (status, scratch.calls) == (1, [])
    assert "does not descend from v0.1.1" in output


def test_refuses_without_the_baseline_tag(scratch: Scratch) -> None:
    git(scratch.repo, "tag", "-d", "v0.1.0")
    git(scratch.origin, "tag", "-d", "v0.1.0")
    status, output = scratch.run("minor")
    assert (status, scratch.calls) == (1, [])
    assert "baseline" in output


def test_refuses_a_commit_origin_does_not_have(scratch: Scratch) -> None:
    commit(scratch.repo, "Not pushed")
    status, output = scratch.run("patch", "main")
    assert (status, scratch.calls) == (1, [])
    assert "push it first" in output


def test_refuses_while_a_version_tag_is_only_local(scratch: Scratch) -> None:
    git(scratch.repo, "tag", "-a", "v0.1.1", "-m", "v0.1.1", "origin/main~1")
    status, output = scratch.run("patch")
    assert (status, scratch.calls) == (1, [])
    assert "v0.1.1 is here but not on origin" in output


@pytest.mark.parametrize(
    "args", [[], ["major"], ["patch", "origin/main", "extra"], ["patch", "-x"]]
)
def test_names_its_usage(args: list[str]) -> None:
    # The directory `release/` is what makes `uv run release` work, so this goes through it.
    run = subprocess.run([sys.executable, "release", *args], cwd=ROOT, capture_output=True)
    assert run.returncode != 0
    assert b"uv run release" in run.stderr and b"minor,patch" in run.stderr


@pytest.mark.parametrize(("exit_code", "word"), [("1", "is red"), ("2", "did not run")])
def test_a_red_gate_pushes_and_tags_nothing(scratch: Scratch, exit_code: str, word: str) -> None:
    before = git(scratch.origin, "for-each-ref")

    status, output = scratch.run("minor", LOCAL_CI_EXIT=exit_code)

    assert status == 1
    assert word in output and "uv run release minor origin/main" in output
    assert scratch.calls[-1].startswith("local_ci ")
    assert git(scratch.origin, "for-each-ref") == before
    scratch.assert_nothing_merged_or_tagged()


@pytest.mark.parametrize(
    ("state", "description", "skipped"),
    [
        ("success", "6/6 layers passed, merge {sha7}, git 2.51.0", True),
        ("success", "6/6 layers passed, merge 9999999, git 2.51.0", False),
        ("success", "5/6 layers passed, merge {sha7}, git 2.51.0", False),
        ("failure", "failed: layers failed: e2e", False),
        ("pending", "running on the commit as it is", False),
    ],
)
def test_skips_the_gate_only_when_it_passed_on_this_commit(
    scratch: Scratch, state: str, description: str, skipped: bool
) -> None:
    gate = {
        "context": "local-ci",
        "state": state,
        "description": description.format(sha7=scratch.main_sha[:7]),
    }
    # Newest first, as GitHub lists them: an older pass must not hide a newer failure.
    older = gate | {
        "state": "success",
        "description": f"6/6 layers passed, merge {scratch.main_sha[:7]}, git 2.51.0",
    }
    scratch.statuses.write_text(json.dumps([{"context": "other", "state": "success"}, gate, older]))

    status, output = scratch.run("patch")

    assert status == 0, output
    assert scratch.called("local_ci") is not skipped


def test_stops_when_another_version_was_tagged_while_the_gate_ran(scratch: Scratch) -> None:
    status, output = scratch.run("minor", TAGGED_MEANWHILE="v0.1.1")
    assert status == 1
    assert "v0.1.1 was tagged while the gate ran" in output
    assert git(scratch.origin, "branch", "--list", "release/*") == ""
    assert git(scratch.origin, "rev-parse", "production") == scratch.base_sha


@pytest.mark.parametrize("failure", [{"SCAN_EXIT": "1"}, {"NO_RUN": "1"}])
def test_stops_when_the_pull_requests_own_scan_is_red_or_missing(
    scratch: Scratch, failure: dict[str, str]
) -> None:
    status, output = scratch.run("minor", **failure)
    assert status == 1
    assert "own scan" in output and "Nothing is tagged" in output
    assert not scratch.called("gh pr merge")
    scratch.assert_nothing_merged_or_tagged()


def test_waits_again_when_a_required_check_was_not_reported_yet(scratch: Scratch) -> None:
    status, output = scratch.run("minor", MERGE_REFUSALS="1")
    assert status == 0, output
    assert sum(call.startswith("gh pr merge") for call in scratch.calls) == 2
    scratch.assert_released("v0.2.0", scratch.main_sha)


def test_a_merge_github_keeps_refusing_ends_the_release(scratch: Scratch) -> None:
    status, output = scratch.run("minor", MERGE_REFUSALS="99")
    assert status == 1
    assert "GitHub refuses the merge" in output
    scratch.assert_nothing_merged_or_tagged()


@pytest.mark.parametrize(
    ("failure", "done", "resumes_with"),
    [
        ({"GH_FAILS": "pr create"}, "git push --force origin", "gh pr create "),
        ({"CHECKS_EXIT": "1"}, "gh pr create", "gh pr checks "),
        ({"ORIGIN_REFUSES": "refs/tags/v0.1.1"}, "git tag -a v0.1.1", "git push origin v0.1.1 && "),
        ({"GH_FAILS": "release create"}, "git push origin v0.1.1", "gh release create v0.1.1 "),
    ],
)
def test_a_failed_step_prints_what_is_done_and_the_command_that_resumes(
    scratch: Scratch, failure: dict[str, str], done: str, resumes_with: str
) -> None:
    status, output = scratch.run("patch", **failure)

    assert status == 1
    assert done in output[output.index("Already done:") : output.index("To resume")]
    line, exit_code = scratch.resume(output)
    assert line.startswith(resumes_with)
    assert exit_code == 0
    scratch.assert_released("v0.1.1", scratch.main_sha)


def test_a_fix_for_a_red_check_moves_the_open_pull_request(scratch: Scratch) -> None:
    assert scratch.run("patch", CHECKS_EXIT="1")[0] == 1
    fix_sha = commit(scratch.repo, "Fix the scan finding")
    git(scratch.repo, "push", "--quiet", "origin", "main")

    status, output = scratch.run("patch")

    assert status == 0, output
    assert scratch.called("gh pr edit release/v0.1.1")
    scratch.assert_released("v0.1.1", fix_sha)


def test_a_merged_commit_goes_straight_to_the_tag(scratch: Scratch) -> None:
    assert scratch.run("patch", ORIGIN_REFUSES="refs/tags/v0.1.1")[0] == 1
    git(scratch.repo, "tag", "-d", "v0.1.1")

    status, output = scratch.run("patch")

    assert status == 0, output
    assert sum(call.startswith("merged") for call in scratch.calls) == 1
    scratch.assert_released("v0.1.1", scratch.main_sha)


def test_refuses_a_commit_a_later_release_already_merged(scratch: Scratch) -> None:
    assert scratch.run("patch", ORIGIN_REFUSES="refs/tags/v0.1.1")[0] == 1
    git(scratch.repo, "tag", "-d", "v0.1.1")
    status, output = scratch.run("patch", "origin/main~1")
    assert status == 1
    assert "already in production under a later release" in output


def test_publish_takes_only_a_commit_a_release_merged_into_production(scratch: Scratch) -> None:
    """The check publish.yml runs on the tag's commit, taken from the workflow itself."""
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "publish.yml").read_text())
    [check] = [
        step["run"]
        for step in workflow["jobs"]["build"]["steps"]
        if "merged into production" in step.get("name", "")
    ]

    def accepts(ref: str) -> bool:
        git(scratch.repo, "fetch", "--quiet", "origin")
        git(scratch.repo, "checkout", "--quiet", "--detach", ref)
        command = ["bash", "-e", "-c", check]
        return subprocess.run(command, cwd=scratch.repo, env=GIT_ENV).returncode == 0

    assert not accepts("origin/main")
    assert scratch.run("minor")[0] == 0
    assert accepts("v0.2.0")
    assert not accepts("v0.2.0~1")  # production contains it, but it was never released
    assert not accepts("origin/production")
