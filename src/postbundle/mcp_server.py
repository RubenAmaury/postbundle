"""The MCP door: the same core as the CLI, as tools over stdio."""

from pathlib import Path
from typing import TypedDict

from mcp.server.mcpserver import MCPServer

from postbundle import __version__, posting
from postbundle import bundle as core
from postbundle.config import config_file, state_dir
from postbundle.ffprobe import Ffprobe
from postbundle.wiring import SystemClock, publishers

server = MCPServer(name="postbundle", version=__version__)


class Version(TypedDict):
    version: str


@server.tool()
def version() -> Version:
    """The installed postbundle version."""
    return {"version": __version__}


@server.tool()
def validate(bundle: Path) -> core.Validation:
    """Check a bundle (the absolute path of a folder with a post.yaml) against the rules of each
    network it targets, without uploading anything. Each error names the asset, the account, the
    network and the rule broken."""
    return posting.validate(bundle, Ffprobe(), config_file(), state_dir(), SystemClock())


@server.tool()
def plan(bundle: Path) -> core.Plan:
    """List every post a bundle (the absolute path of a folder with a post.yaml) would create, with
    its resolved metadata, mode and date, and the errors `validate` finds. Uploads nothing."""
    return posting.plan(bundle, Ffprobe(), config_file(), state_dir(), SystemClock())


@server.tool()
def post(bundle: Path, retry_unknown: str | None = None) -> posting.Report:
    """Create the posts of a bundle (the absolute path of a folder with a post.yaml) on the
    creator's accounts, as `plan` lists them, and return each one's status, link and notes to pass
    on. Uploads the assets, so it can take long. When not `valid`, `errors` say why and nothing was
    posted. A `scheduled` YouTube post is there, private, and YouTube makes it public at its date.
    Instagram has no drafts or dates, so those posts are only `held` here: a draft until `publish`,
    a dated one until `run_due` runs after its date. A post with mode `public` goes public. Run it
    again to retry failed posts and to hold edited ones as they are now; the ones already there are
    skipped. A post with status `unknown` may be there already: `retry_unknown` sends that one
    again, named `<bundle_id>/<asset_path>@<account>`, only after the creator looked for it and said
    it is not there."""
    return posting.post(
        bundle,
        Ffprobe(),
        config_file(),
        state_dir(),
        publishers(),
        SystemClock(),
        retry_unknown=retry_unknown,
    )


@server.tool()
def publish(post: str, retry_unknown: bool = False) -> posting.Report:
    """Make one held post public, now, whatever its date. Only when the creator asked for this post:
    it cannot be undone from here. `post` is `<bundle_id>/<asset_path>@<account>`, from a report of
    `post` or `status`, for example `launch/short.mp4@instagram:brand`. It goes out as it was held;
    when the bundle changed since, nothing is sent and `errors` say so. A post with status `unknown`
    may be public already: set `retry_unknown` only after the creator looked and said it is not."""
    return posting.publish(
        post, config_file(), state_dir(), publishers(), SystemClock(), retry_unknown=retry_unknown
    )


@server.tool()
def status(bundle: Path) -> posting.Report:
    """What became of each post of a bundle (the absolute path of a folder with a post.yaml): its
    status, link, the reason it failed and notes to pass on. `missed` is a dated post that did not
    go out in time: ask the creator whether to `publish` it now, or to change its date and `post`
    again. Reads the local journal only."""
    return posting.status(bundle, config_file(), state_dir(), SystemClock())


@server.tool()
def run_due() -> posting.DueReport:
    """Make public, now, every held post of any bundle whose date has passed by an hour at most.
    macOS does this every few minutes once the creator ran `postbundle schedule install`, so call it
    only when the creator asks. Drafts and missed posts stay. A post that could not go out says why
    in `error`, and the others still go. One whose bundle another run is posting right now waits for
    the next call."""
    return posting.run_due(config_file(), state_dir(), publishers(), SystemClock())
