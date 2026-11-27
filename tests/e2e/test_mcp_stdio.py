import pytest
from mcp import Client, StdioServerParameters

pytestmark = pytest.mark.anyio


async def test_an_mcp_client_launches_the_server_and_calls_version(
    postbundle_bin: str, pyproject_version: str
) -> None:
    params = StdioServerParameters(command=postbundle_bin, args=["mcp"])
    async with Client(params) as client:
        tools = await client.list_tools()
        result = await client.call_tool("version")
    assert "version" in [tool.name for tool in tools.tools]
    assert result.structured_content == {"version": pyproject_version}
