# postbundle

A local tool that takes a bundle (a folder of videos, shorts, images and text plus a `post.yaml`) and creates drafts, scheduled posts or posts on YouTube, Instagram and TikTok, for several accounts per network. Driven by a coding agent over MCP, or from the terminal. You bring your own developer apps and accounts; nothing is sent anywhere else.

Status: in development, not released yet. macOS only.

## Commands so far

- `postbundle version`: the installed version.
- `postbundle doctor`: checks that `ffprobe` is installed and the config directory (`~/.config/postbundle/`) is readable, with a fix for each failing check.
- `postbundle mcp`: the MCP server over stdio, for Claude Code, Claude Desktop, Codex or any MCP client.

## Develop

Needs [uv](https://docs.astral.sh/uv/) and `ffprobe` (`brew install ffmpeg`). `uv sync`, then `scripts/ci-local` runs every test layer. See [AGENTS.md](AGENTS.md).

License: MIT.
