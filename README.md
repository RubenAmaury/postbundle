# postbundle

A local tool that takes a bundle (a folder of videos, shorts, images and text plus a `post.yaml`) and creates drafts, scheduled posts or posts on YouTube, Instagram and TikTok, for several accounts per network. Driven by a coding agent over MCP, or from the terminal. You bring your own developer apps and accounts; nothing is sent anywhere else.

Status: in development, and no version is on PyPI yet. macOS only.

## Install

Needs [uv](https://docs.astral.sh/uv/) and `ffprobe` 6.0 or later (`brew install uv ffmpeg`).

```sh
uv tool install postbundle
```

`uvx postbundle <command>` runs it without installing. Until the first version is on PyPI, install it from this repository: `uv tool install git+https://github.com/RubenAmaury/postbundle`.

## Quick start

This checks and plans the [sample bundle](https://github.com/RubenAmaury/postbundle/tree/main/examples/sample-bundle): a long video, a short and an image for four made-up accounts. It uploads nothing and needs no developer app.

```sh
git clone --depth 1 https://github.com/RubenAmaury/postbundle
cd postbundle
mkdir -p ~/.config/postbundle
cp -n examples/config.toml ~/.config/postbundle/config.toml  # keeps a config you already have
postbundle validate examples/sample-bundle
postbundle plan examples/sample-bundle
```

`postbundle doctor` checks your setup; it reports the made-up accounts as not connected.

For your own content, copy the sample folder, put your files in it, edit its `post.yaml`, and name your accounts in `~/.config/postbundle/config.toml`.

## Post to YouTube

[Set up your Google app and log in](https://github.com/RubenAmaury/postbundle/blob/main/docs/youtube-setup.md) once per account, then:

```sh
postbundle post path/to/bundle
postbundle status path/to/bundle
```

Each video goes up with its metadata, and both commands print its YouTube Studio link and what the API cannot set (end screen, info cards, pinned comment) as steps with their own links. By default it is a private draft. With `mode: scheduled` it is private until `publish_at`, when YouTube makes it public by itself, with your Mac off. With `mode: public` it goes public (or `privacy: unlisted`) at once.

YouTube shows a square or vertical video of up to three minutes as a Short; `postbundle plan` says which ones. A Short's thumbnail can only be set once YouTube has processed the video, so `post` waits up to five minutes for that. When a thumbnail cannot be set, or the video cannot be added to its playlist, the video stays as it is, and running `post` again retries only that. `status` asks no network: once a scheduled video's date has passed it says so, with the link to check that it is public.

Run `post` again when a post failed or was cut short: it continues that upload and skips the posts already there. A post is `unknown` when the connection was lost at the very end and YouTube cannot say whether it has the video. Look in Studio, and only if it is not there send that one again by its name, `<bundle ID>/<asset path>@<account>`:

```sh
postbundle post path/to/bundle --retry-unknown launch/long.mp4@youtube:es
```

`status` prints this command for each post it applies to, on every network.

## Send drafts to TikTok

**Not confirmed yet:** nobody has checked that a TikTok sandbox app, or one TikTok has not audited, delivers these drafts. TikTok's upload guide asks for an app approved for uploads, and its sandbox page does not say whether drafts work there.

[Set up your TikTok app and log in](https://github.com/RubenAmaury/postbundle/blob/main/docs/tiktok-setup.md) once per account. Then `postbundle post` sends each TikTok video to that account's inbox in the TikTok app, where you finish and post it. TikTok takes only the video, so `postbundle status` shows the caption and hashtags to paste, and reminds you of the AI label.

A TikTok post is `unknown` when postbundle cannot tell whether the draft arrived. Run `post` again to ask TikTok; `status` keeps showing what to paste meanwhile. Only if the draft is not in your inbox, send it again with the `--retry-unknown` command that `status` prints.

## Post to Instagram

[Set up your Meta app and log in](https://github.com/RubenAmaury/postbundle/blob/main/docs/instagram-setup.md) once per account. Instagram's API has no drafts, so `post` holds them on your Mac, and you make each one public when you want:

```sh
postbundle post path/to/bundle
postbundle publish launch/short.mp4@instagram:brand  # <bundle ID>/<asset path>@<account>
```

`publish` sends what `post` held. When you changed the post or its file since, it sends nothing: run `post` again to hold the new version. A post with `mode: public` goes public with `post`.

A post is `unknown` when the connection was lost while publishing and Instagram cannot say whether it is out. Run the same command again to ask it once more. Look at the profile, and only if the post is not there send it again with the `--retry-unknown` command that `status` prints.

### Dates

A scheduled Instagram post is held with its date, and your Mac sends it. Install the scheduler once:

```sh
postbundle schedule install    # and to stop it: postbundle schedule uninstall
postbundle doctor              # says whether it is installed and when it last ran
```

macOS then runs `postbundle run-due` every 5 minutes, which publishes each held post whose date has passed.

- **The Mac has to be on, awake and logged in.** A post that is more than an hour late is never sent by itself, also when the Mac fell asleep while sending it: `status` marks it `MISSED`. Send it with `publish`, or change its `publish_at` and run `post` again.
- **A bundle that `post` is still uploading waits.** Only one run at a time works on a bundle, so a long YouTube upload holds back the dated Instagram posts of that same bundle, and those can miss their hour. Other bundles go on. Run `post` well before the first date.
- **Install the command** with `uv tool install`; `schedule install` refuses to run from `uvx`, whose cache can vanish. When you change `XDG_CONFIG_HOME` or `XDG_STATE_HOME`, run `schedule install` again.
- **Do not edit a post after `post` held it** without running `post` again: a changed one is not sent, and `status` says so.
- **macOS may ask for permission once**, the first time it runs in the background: to read the login in the keychain (choose **Always Allow**), and to read files when the bundle is in Desktop, Documents, Downloads, iCloud Drive or on another disk. The post waits for your answer, so keep bundles in another folder, and be at your Mac for the first date.
- Its log is `~/.local/state/postbundle/run-due.log`, which only you can read. It holds no logins.

## Use it from a coding agent

Add the MCP server to your agent, then ask it to validate, plan or post a bundle by its full path. The first start downloads the package, so run `uvx postbundle version` once before.

**Claude Code**

```sh
claude mcp add --scope user postbundle -- uvx postbundle mcp
```

**Claude Desktop**: Settings, Developer, Edit Config opens `~/Library/Application Support/Claude/claude_desktop_config.json`. Add this and restart Claude Desktop. A desktop app does not read your shell's `PATH`, so `command` is the full path that `which uvx` prints; with uv from Homebrew on Apple silicon it is this one:

```json
{
  "mcpServers": {
    "postbundle": {
      "command": "/opt/homebrew/bin/uvx",
      "args": ["postbundle", "mcp"],
      "env": { "PATH": "/opt/homebrew/bin:/usr/bin:/bin" }
    }
  }
}
```

`env` lets postbundle find `ffprobe`; use the folder that `which ffprobe` prints.

**Codex**: in `~/.codex/config.toml`:

```toml
[mcp_servers.postbundle]
command = "uvx"
args = ["postbundle", "mcp"]
```

## Commands

- `postbundle version`: the installed version.
- `postbundle doctor`: checks that `ffprobe` is installed and the config directory (`~/.config/postbundle/`) is readable, and that each YouTube, Instagram and TikTok account is connected, with a fix for each failing check. For each connected account it shows the daily limit: on Instagram what Instagram says is used, on the others the documented limit and where to look. It also says whether the scheduler is installed and when it last ran.
- `postbundle validate <bundle>`: checks every asset and text against the rules of each network it goes to. Uploads nothing.
- `postbundle plan <bundle>`: lists every post the bundle would create, with its final metadata, mode and date. Uploads nothing.
- `postbundle auth <network> --account <name>`: connects an account in the browser; the network is `youtube`, `instagram` or `tiktok`.
- `postbundle post <bundle>`: creates the bundle's posts, or none if any of them cannot be created. Instagram drafts are held on your Mac.
- `postbundle publish <post>`: makes one held post public.
- `postbundle status <bundle>`: shows what became of each post, with its link and what is left for you to do.
- `postbundle run-due`: publishes every held post, of any bundle, whose date passed in the last hour.
- `postbundle schedule install` and `postbundle schedule uninstall`: have macOS run `run-due` every 5 minutes, or stop it.
- `postbundle mcp`: the MCP server over stdio, for Claude Code, Claude Desktop, Codex or any MCP client.

`validate`, `plan`, `post`, `publish`, `status` and `run_due` are MCP tools too, with structured results.

## Bundles

A bundle is a folder with its assets and a `post.yaml`. [examples/sample-bundle](https://github.com/RubenAmaury/postbundle/blob/main/examples/sample-bundle/post.yaml) is a full one, and [docs/post.schema.json](https://github.com/RubenAmaury/postbundle/blob/main/docs/post.schema.json) describes every field (editors with a YAML language server complete and check it from the comment on the sample's first line).

- **Accounts** are `network:name`, listed in `~/.config/postbundle/config.toml` as `[accounts.<network>.<name>]` tables ([example](https://github.com/RubenAmaury/postbundle/blob/main/examples/config.toml)).
- **Metadata** comes from `defaults`, then `networks`, then `accounts`, then the post itself; the last one that sets a field wins, and `null` clears it. `description` is the caption on Instagram and TikTok, hashtags included. `tags` are YouTube's; TikTok drafts list them as hashtags to paste.
- **Variables** are names you choose under `variables` at any of those levels, written `{{name}}` in a title, description or tag. Quote a text that starts with one.
- **Mode** is set on each post: `draft` (the default), `scheduled` (needs `publish_at`, in the future and with its timezone) or `public`. TikTok takes only drafts.
- **Labels:** YouTube needs `made_for_kids` and `paid_placement`, so a YouTube post without them is an error; one line in `defaults` covers every post. On Instagram, `paid_placement: true` sets the "Paid partnership" label, without the brand's name. An `ai_generated` you leave out is not declared, and `post` reminds you.
- **Thumbnail:** `thumbnail` is the name of a JPEG or PNG under `assets`, of up to 50 MB, at least 640 px wide (for a Short, at least 640 px high). Only YouTube takes it, and YouTube asks for a verified account.
- **Images for Instagram** need the asset's `public_url`: Instagram takes an image only from a public address.
- `id` names the bundle in the record of what was posted, so keep it once you have posted, and give each folder its own: `post` refuses to replace a post that is held from another folder with the same `id`. A folder you moved or renamed keeps working after you run `post` on it again.

## Develop

Needs [uv](https://docs.astral.sh/uv/) and `ffprobe` (`brew install ffmpeg`). `uv sync`, then `scripts/ci-local` runs every test layer. See [AGENTS.md](https://github.com/RubenAmaury/postbundle/blob/main/AGENTS.md).

License: MIT.
