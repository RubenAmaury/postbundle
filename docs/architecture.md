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

## State

- User config (accounts, the user's own app client IDs): `$XDG_CONFIG_HOME/postbundle/`, default `~/.config/postbundle/`.
- Journal: SQLite under `~/.local/state/postbundle/`.
- Tokens: only in the OS keychain, never in files.

## Testing

Tests sit at two seams: the core's public functions called with a bundle on disk, and each `Publisher` adapter against its fake server. They assert on returned results, journal rows and the requests a fake server received.

| Layer | Here |
| --- | --- |
| Unit | pytest, `tests/unit` |
| Smoke | the installed command runs `version` and `doctor`, `tests/smoke` |
| End-to-end | a real MCP client launches the installed `postbundle mcp` over stdio, `tests/e2e` |
| Load | dropped: postbundle is a local CLI with no service, so there is no endpoint to load |

A manual live check on test accounts (private or draft posts only) runs before each release.
