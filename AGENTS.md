# postbundle

A local tool that posts a bundle (a folder of assets plus a `post.yaml`) to YouTube, Instagram and TikTok as drafts, scheduled posts or posts, for several accounts per network. Two doors onto one core: the `postbundle` CLI and an MCP server over stdio (`postbundle mcp`). Users bring their own developer apps and accounts; nothing of the maintainers' ships in it. macOS only. Terms are in [GLOSSARY.md](GLOSSARY.md); the design is in [docs/architecture.md](docs/architecture.md).

## Run and test

- `uv sync`, then `uv run postbundle --help`.
- While working: `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy`, `uv run pytest` (unit only: `tests/unit`).
- Every layer: `scripts/ci-local` runs lint, typecheck, unit, then builds the package, installs its wheel in a throwaway venv and runs smoke (`tests/smoke`) and end-to-end (`tests/e2e`, a real MCP client launching `postbundle mcp`) against that install. Smoke also scans the built wheel and sdist (`$POSTBUNDLE_DIST`), the docs and the examples for maintainer accounts, keys and personal data. It reports each layer to `$LOCAL_CI_REPORT` for `local_ci.py`.
- Smoke and end-to-end use `$POSTBUNDLE_BIN` when set, else this checkout's `.venv/bin/postbundle`, so `uv run pytest tests/smoke tests/e2e` works too.
- Load is dropped: postbundle is a local CLI with no service ([docs/architecture.md](docs/architecture.md#testing)).
- Check workflow edits before pushing: `docker run --rm -v "$PWD:/repo" -w /repo rhysd/actionlint:1.7.12` and `docker run --rm -v "$PWD:/repo" -w /repo ghcr.io/zizmorcore/zizmor:1.31.1 --offline .`

## Branches and releases

[ADR 0001](docs/adr/0001-work-lands-on-main-and-production-takes-only-a-released-version.md) has the reasons.

- Work lands on `main` with no pull request: one squashed commit per ticket whose body carries `Closes #N`, after lint, typecheck, the unit tests and a security pass over the diff, then `git push origin HEAD:main`. Pull requests into `main` are Dependabot's.
- `production` is the ledger of released versions and changes only through a release pull request (`release/vX.Y.Z`, made by `uv run release <minor|patch>`), which requires `ci-ok` and `local-ci`. The tag publishes the package to PyPI. Never work from `production` or push to it.
- A release: `uv run release minor` after a finished feature, `uv run release patch` for anything else, from `origin/main` unless a ref is named; `--dry-run` prints every step. `scripts/release.py` does it (`release/__main__.py` only makes `uv run release` find it), and when a step fails it prints what is done and the command that resumes. `.github/workflows/publish.yml` publishes the tag with PyPI trusted publishing, only when a release merged its commit into `production`. The version in `pyproject.toml` stays `0.0.0`; the build takes it from the tag. One-time setup, hotfixes and a bad version: [docs/releasing.md](docs/releasing.md).
- GitHub runs no test layer. `.github/workflows/ci.yml` (job `ci-ok`) runs only the scanners (actionlint, gitleaks, OSV-Scanner on `uv.lock`, Semgrep, zizmor) on non-draft pull requests into `main` and `production`; `scheduled.yml` runs gitleaks over the whole history and OSV-Scanner weekly. Every action is pinned to a commit SHA; Dependabot updates them and `uv.lock`.

## Gotchas

- PyPI shows `README.md`, so its links are absolute URLs.
- A `UV_PROJECT_ENVIRONMENT` set in your shell makes `uv sync` install postbundle into that other venv and strip it of its own packages. Unset it in this repo; `scripts/ci-local` drops it.
- The CLI imports the MCP SDK only for `postbundle mcp`, and pydantic only for commands that read a bundle, so `version` and `doctor` start fast.
- After changing a model in `src/postbundle/manifest.py`, publish the schema: `uv run python -m postbundle.manifest > docs/post.schema.json`.
- Tests never reach the real config, journal or keychain: an autouse fixture in `tests/conftest.py` moves the first two and makes the keychain raise. Give a command you launch with its own `env` the same `XDG_CONFIG_HOME` and `XDG_STATE_HOME`.
- Each network has a stand-in, `tests/fake_<network>.py`, on the shared `tests/fake_server.py`; make it misbehave through its `faults`.
- Smoke and end-to-end need a real `ffprobe` (6.0 or later, for its `fd:` protocol).

## Agent skills

Work is tracked in this repo's GitHub Issues: a parent issue per feature, an `[F<n>-NN]` sub-issue per ticket, closed by the commit that lands it on `main` (`Closes #N`).
