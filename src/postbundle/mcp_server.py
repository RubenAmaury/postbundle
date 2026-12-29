"""The MCP door: the same core as the CLI, as tools over stdio."""

from pathlib import Path
from typing import TypedDict

from mcp.server.mcpserver import MCPServer

from postbundle import __version__
from postbundle import bundle as core
from postbundle.config import config_file
from postbundle.ffprobe import Ffprobe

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
    return core.validate(bundle, Ffprobe(), config_file())


@server.tool()
def plan(bundle: Path) -> core.Plan:
    """List every post a bundle (the absolute path of a folder with a post.yaml) would create, with
    its resolved metadata, mode and date, and the errors `validate` finds. Uploads nothing."""
    return core.plan(bundle, Ffprobe(), config_file())
