import pytest
from mcp import Client

from postbundle.mcp_server import server

pytestmark = pytest.mark.anyio


async def test_version_tool_returns_structured_output(pyproject_version: str) -> None:
    async with Client(server) as client:
        result = await client.call_tool("version")
    assert not result.is_error
    assert result.structured_content == {"version": pyproject_version}
