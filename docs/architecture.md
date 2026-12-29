# Architecture

Ports and adapters. The core owns everything that does not touch the outside world: loading a bundle, resolving the manifest (defaults, overrides, variables), validation rules, planning, the journal and the run loop. It reaches the outside only through ports (`src/postbundle/ports.py`), each implemented by an adapter:

| Port | Production adapter | In tests |
| --- | --- | --- |
| `Publisher` | one per network: YouTube, Instagram, TikTok | the same adapter against a local fake HTTP server |
| `TokenStore` | the OS keychain (`keyring`) | an in-memory store |
| `MediaProbe` | `ffprobe` | a fake returning fixed metadata |
| `Clock` | the system clock | a fake clock |

Adding a network is one `Publisher` adapter and its fake server; the core does not change.

## Two doors, one core

The CLI (`src/postbundle/cli.py`) and the MCP server (`src/postbundle/mcp_server.py`, official MCP Python SDK 2.x over stdio) are thin: both call the same core functions and return the same results, the MCP tools as structured output. `auth` is CLI-only because it opens a browser.

There is no language model inside postbundle: the calling coding agent decides, postbundle executes deterministically.

## Bundle, plan, rules

`src/postbundle/manifest.py` holds the manifest's pydantic models, the source of the published JSON Schema (`docs/post.schema.json`; a unit test fails when they differ). `src/postbundle/bundle.py` resolves each post and returns a `Plan`: posts and errors together. `validate` is the same run without the posts, so the two can never disagree, and nothing may be uploaded from a plan that is not `valid`. Each network's limits are a table in `src/postbundle/rules.py`, with their sources.

A bundle is untrusted input. YAML is limited to what JSON can say (no tags, aliases or duplicate keys), an asset must resolve to a file inside the bundle folder after following symlinks, and `ffprobe` gets each file on stdin, with only container formats allowed, so neither a file's name nor its content can make it open anything else.

## State

- User config (accounts, the user's own app client IDs): `$XDG_CONFIG_HOME/postbundle/config.toml`, default `~/.config/postbundle/config.toml`.
- Journal: SQLite under `~/.local/state/postbundle/`.
- Tokens: only in the OS keychain, never in files.

## Testing

Tests sit at two seams: the core's public functions called with a bundle on disk, and each `Publisher` adapter against its fake server. They assert on returned results, journal rows and the requests a fake server received.

| Layer | Here |
| --- | --- |
| Unit | pytest, `tests/unit` |
| Smoke | the installed command runs `version`, `doctor`, and `validate` and `plan` on `examples/sample-bundle`; the built package holds nothing of the maintainers', `tests/smoke` |
| End-to-end | a real MCP client launches the installed `postbundle mcp` over stdio, `tests/e2e` |
| Load | dropped: postbundle is a local CLI with no service, so there is no endpoint to load |

A manual live check on test accounts (private or draft posts only) runs before each release.
