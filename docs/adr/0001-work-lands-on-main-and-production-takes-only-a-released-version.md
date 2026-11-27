# 0001: Work lands on main, and production takes only a released version

Date: 2026-11-27. Status: accepted.

## Context

postbundle is a local tool with no server: what users get is the package on PyPI. A pull request per ticket adds review overhead on a project with one maintainer, and running every test layer on GitHub costs minutes for nothing a local run does not already prove.

## Decision

- Work lands on `main` directly, as one squashed commit per ticket whose body carries `Closes #N`, after lint, typecheck, the unit tests and a security pass over the diff. `main` deploys nothing.
- `main` refuses force pushes and deletion. No pull request or check is required on it.
- `production` is the record of released versions. It changes only when a release pull request merges, with a merge commit, and GitHub requires the `ci-ok` and `local-ci` checks on it.
- `uv run release <minor|patch>` gates a commit locally (`local_ci.py --as-is`, every layer), merges it into `production` through the pull request `release/vX.Y.Z`, tags it and creates the GitHub release. The tag publishes the package to PyPI through trusted publishing.
- GitHub runs only the scanners (`ci-ok`), on Dependabot's pull requests into `main` and on release pull requests into `production`, plus a weekly scan of the whole history.
- There is no staging branch: there is no environment to deploy.

## Consequences

- Nothing scans a commit before it is on `main`; the scanners run at every release, where a finding stops the merge and nothing is tagged.
- An unfinished feature stays out of a release by not being released: versions are cut by hand.
