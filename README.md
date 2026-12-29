# postbundle

A local tool that takes a bundle (a folder of videos, shorts, images and text plus a `post.yaml`) and creates drafts, scheduled posts or posts on YouTube, Instagram and TikTok, for several accounts per network. Driven by a coding agent over MCP, or from the terminal. You bring your own developer apps and accounts; nothing is sent anywhere else.

Status: in development, not released yet. macOS only.

## Commands so far

- `postbundle version`: the installed version.
- `postbundle doctor`: checks that `ffprobe` is installed and the config directory (`~/.config/postbundle/`) is readable, with a fix for each failing check.
- `postbundle validate <bundle>`: checks every asset and text against the rules of each network it goes to. Uploads nothing.
- `postbundle plan <bundle>`: lists every post the bundle would create, with its final metadata, mode and date. Uploads nothing.
- `postbundle mcp`: the MCP server over stdio, for Claude Code, Claude Desktop, Codex or any MCP client.

`validate` and `plan` are MCP tools too, with structured results.

## Bundles

A bundle is a folder with its assets and a `post.yaml`. [examples/sample-bundle](examples/sample-bundle/post.yaml) is a full one, and [docs/post.schema.json](docs/post.schema.json) describes every field (editors with a YAML language server complete and check it from the comment on the sample's first line).

- **Accounts** are `network:name`, listed in `~/.config/postbundle/config.toml` as `[accounts.<network>.<name>]` tables ([example](examples/config.toml)).
- **Metadata** comes from `defaults`, then `networks`, then `accounts`, then the post itself; the last one that sets a field wins, and `null` clears it. `description` is the caption on Instagram and TikTok.
- **Variables** are names you choose under `variables` at any of those levels, written `{{name}}` in a title, description or tag. Quote a text that starts with one.
- **Mode** is set on each post: `draft` (the default), `scheduled` (needs `publish_at`, with its timezone) or `public`. TikTok takes only drafts.
- **Labels** you leave out (`ai_generated`, `made_for_kids`, `paid_placement`) show as undeclared, never as "no".
- **Images for Instagram** need the asset's `public_url`: Instagram takes an image only from a public address.
- `id` names the bundle in the record of what was posted, so keep it once you have posted.

## Develop

Needs [uv](https://docs.astral.sh/uv/) and `ffprobe` (`brew install ffmpeg`). `uv sync`, then `scripts/ci-local` runs every test layer. See [AGENTS.md](AGENTS.md).

License: MIT.
