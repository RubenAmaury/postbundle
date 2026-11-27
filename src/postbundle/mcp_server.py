"""The MCP door: the same core as the CLI, as tools over stdio."""

from typing import TypedDict

from mcp.server.mcpserver import MCPServer

from postbundle import __version__

server = MCPServer(name="postbundle", version=__version__)


class Version(TypedDict):
    version: str


@server.tool()
def version() -> Version:
    """The installed postbundle version."""
    return {"version": __version__}
