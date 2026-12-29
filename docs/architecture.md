# Architecture

Ports and adapters. The core owns everything that does not touch the outside world: loading a bundle, resolving the manifest (defaults, overrides, variables), validation rules, planning, the journal and the run loop. It reaches the outside only through ports (`src/postbundle/ports.py`), each implemented by an adapter:

| Port | Production adapter | In tests |
| --- | --- | --- |
| `Publisher` | one per network: YouTube, Instagram, TikTok | the same adapter against a local fake HTTP server |
| `TokenStore` | the OS keychain (`keyring`) | an in-memory store |
| `MediaProbe` | `ffprobe` | a fake returning fixed metadata |
| `Clock` | the system clock | a fake clock |
| `Launchctl` | `/bin/launchctl` | a fake that knows what is loaded, and a temporary home folder |

Adding a network is one `Publisher` adapter and its fake server, plus its name in `src/postbundle/wiring.py` and in `auth`, and what the core says about each network: its name and the account pattern in `src/postbundle/manifest.py`, its limits and text rules in `src/postbundle/rules.py`, and any mode or asset rule of its own in `src/postbundle/bundle.py`. The run loop, the journal and the ports do not change.

## Two doors, one core

The CLI (`src/postbundle/cli.py`) and the MCP server (`src/postbundle/mcp_server.py`, official MCP Python SDK 2.x over stdio) are thin: both call the same core functions and return the same results, the MCP tools as structured output. `auth` is CLI-only because it opens a browser, and `schedule` because it changes what macOS runs.

There is no language model inside postbundle: the calling coding agent decides, postbundle executes deterministically.

## Bundle, plan, rules

`src/postbundle/manifest.py` holds the manifest's pydantic models, the source of the published JSON Schema (`docs/post.schema.json`; a unit test fails when they differ). `src/postbundle/bundle.py` resolves each post and returns a `Plan`: posts and errors together. `posting.plan` adds the one rule that needs the journal, a date that is past, and `validate` is the same run without the posts, so the two can never disagree. Nothing may be uploaded from a plan that is not `valid`. Each network's limits are a table in `src/postbundle/rules.py`, with their sources.

A bundle is untrusted input. YAML is limited to what JSON can say (no tags, aliases or duplicate keys), an asset must resolve to a file inside the bundle folder after following symlinks, and `ffprobe` gets each file on stdin, with only container formats allowed, so neither a file's name nor its content can make it open anything else.

## Post, publish, status, journal

`src/postbundle/posting.py` holds `post`, `publish` and `status`. `post` asks every adapter whether it can create its posts before the first upload, so a bundle that cannot go out whole uploads nothing. It then creates them one by one; a failure is recorded with its reason and the rest go on. A lock per bundle keeps two runs from posting the same one at once; runs on different bundles go side by side, since every journal write is one SQLite statement on one row. The lock files stay in the state folder: deleting one would let a third run lock a new file. `status` reads only the journal, so for a post whose date has passed at YouTube it says that nobody asked, and links to it.

A post's idempotency key is bundle ID + asset path + account. The path is spelled as on disk, because macOS takes `A.mp4` and `a.mp4`, or two Unicode forms of one name, for the same file. A row with another spelling of that file (an older version wrote what the manifest said) still counts, and the post keeps the row's path. While an adapter works it saves a `checkpoint` in the post's row (its own data, such as an upload session), and the next run hands it back, so an upload continues instead of starting over. `create` can also return a post that is there but `unfinished` (a YouTube thumbnail or playlist that failed): it keeps its status and its checkpoint, and the next `post` calls `create` again for the rest. An adapter that cannot tell whether the network has the post raises `OutcomeUnknown`: the post becomes `unknown`, and it is sent again only when the creator says that this one is not there (`retry_unknown`, which names one post).

Networks can publish a post with a past date at once, so `post` refuses a bundle with one, on every network. The rule is for posts still to be sent: one that a network has or may have, or that was held with that date before it passed, is not checked, so a bundle can be run again after its dates.

A scheduled YouTube post goes up `private` with `publishAt`, and YouTube publishes it. The adapter looks at the date again before every chunk, because an upload can be slow or resumed days later. The checkpoint keeps the mode and date the video went up with, and those are what the journal gets, even when the post was edited since. YouTube's API has no setting for a Short: `rules.is_short` tells by shape and duration, only to check the thumbnail and to know that it must wait until the video is processed.

A TikTok draft is a video sent to the creator's inbox; the API takes no caption, label or date with it, so the post's `notes` hold them for the creator to paste. TikTok makes one draft per upload address: a chunk whose answer was lost goes again to the same address, and once the last chunk has left only the creator's word opens a new one. The adapter asks TikTok for the draft's state for up to five minutes, and a video still being processed then is `unknown` until the next `post` asks again.

An adapter whose network has no such mode (Instagram has no drafts and no dates) says so with `holds`. `post` then writes the post as `held`, calling no network, with a snapshot in the row's `held` column: the bundle's folder, the resolved post and the file's SHA-256. `publish` sends the snapshot, and only while the bundle still resolves to the same post and the file has the same digest; otherwise it refuses, and running `post` again holds the new version. A held row that is `uploading` or `unknown` keeps that status when it is held again, because it may be out. A post held from one folder is not replaced from another whose manifest has the same bundle ID, unless the first folder has no manifest any more, as after a move.

`run_due` sends every bundle's held posts whose date has passed, each one as `publish` does and under its bundle's lock, so it cannot meet a `post`, a `publish` or another `run_due` of that bundle. A busy bundle is reported and left for the next run, and the others go on. It looks at the post again once it has the lock, and at the clock just before each post. The adapter gets the latest time to publish (`publish_by`) and checks it right before the call that makes the post public, because the Mac may have slept while Instagram processed the video. A post more than an hour late (`LATE_AFTER`) is not sent: `status` computes `missed` from the date, and nothing is stored. A post that cannot go (it changed, its login expired) becomes `failed` with the reason in its row, and is tried again until that hour is over. An `unknown` one is only asked about, as in `publish`.

`src/postbundle/launchd.py` installs the launchd agent that runs `postbundle run-due` every 5 minutes. Its plist names the command by its full path and carries the two `XDG_` folders, because launchd passes on nothing of the shell; it holds no secret. `run-due` needs no `PATH`: `publish` and `run_due` trust the checks `post` made and never call `ffprobe`. An install from a cache folder (`uvx`) is refused.

Instagram publishes in two steps: a container that Meta fills and processes, then the call that makes it public. The checkpoint says `publishing` from just before that call. If its answer is lost, the adapter asks for the container's status and never repeats the call by itself: `PUBLISHED` means it is out, `ERROR` and `EXPIRED` mean it never will be, and anything else is `OutcomeUnknown`. A container is used for 23 hours at most (Meta ends it at 24), and only for the same text and file.

A new journal column is added when the journal is opened (`Journal._migrate`); existing rows stay.

Transient errors get 5 tries with growing, random waits (`src/postbundle/retry.py`).

## Logins and tokens

`src/postbundle/oauth.py` is the browser half of a login: a listener on 127.0.0.1, `state` and PKCE. TikTok wants two things its own way: the PKCE challenge in hex, and a callback path. It also ends a refresh token when it gives the next one, so the new one goes to the keychain before the new access token is used, and reading, using and replacing it is one step under a lock on the config file: two bundles, or `doctor`, can use one account at once. Meta sends a login only to an `https` address, so for Instagram the creator copies the address the browser ended at, and `state` is checked there. What is kept is the Page's token, which has no end date. The Instagram adapter builds every address itself, on `graph.facebook.com` and `rupload.facebook.com`, and sends tokens only in headers and form bodies. The YouTube adapter sends a token only to `googleapis.com` over HTTPS, checked on every request because an upload's address comes from an answer. The TikTok adapter sends tokens only to its fixed API address, and the video only to `tiktokapis.com` over HTTPS, without a token (`src/postbundle/http_client.py` has the check both use). No config, bundle or environment variable changes where tokens go: the tests pass the fake server's address to the adapter's constructor, and the end-to-end test replaces each network's function in `wiring` in the launched process through a `sitecustomize` module (`tests/e2e/fake_wiring`).

## State

- User config (accounts, the user's own app client IDs): `$XDG_CONFIG_HOME/postbundle/config.toml`, default `~/.config/postbundle/config.toml`.
- Journal: SQLite under `$XDG_STATE_HOME/postbundle/`, default `~/.local/state/postbundle/`, readable only by the user. The scheduler's log and the time of its last run are there too.
- Scheduler: `~/Library/LaunchAgents/postbundle.run-due.plist`, readable only by the user.
- Tokens: only in the OS keychain, never in files.

## Testing

Tests sit at two seams: the core's public functions called with a bundle on disk, and each `Publisher` adapter against its fake server. They assert on returned results, journal rows and the requests a fake server received.

| Layer | Here |
| --- | --- |
| Unit | pytest, `tests/unit` |
| Smoke | the installed command runs `version`, `doctor`, and `validate` and `plan` on `examples/sample-bundle`, and `status`; the built package holds nothing of the maintainers', `tests/smoke` |
| End-to-end | a real MCP client launches the installed `postbundle mcp` over stdio, `tests/e2e` |
| Load | dropped: postbundle is a local CLI with no service, so there is no endpoint to load |

A manual live check on test accounts (private or draft posts only) runs before each release.
