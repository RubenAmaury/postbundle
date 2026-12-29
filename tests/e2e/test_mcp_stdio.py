import os
from pathlib import Path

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


async def test_an_mcp_client_validates_and_plans_the_sample_bundle(
    postbundle_bin: str, sample_bundle: Path, sample_config_home: Path
) -> None:
    env = {"XDG_CONFIG_HOME": str(sample_config_home), "PATH": os.environ["PATH"]}
    params = StdioServerParameters(command=postbundle_bin, args=["mcp"], env=env)
    async with Client(params) as client:
        validation = await client.call_tool("validate", {"bundle": str(sample_bundle)})
        plan = await client.call_tool("plan", {"bundle": str(sample_bundle)})
    assert validation.structured_content == {"valid": True, "errors": []}
    assert plan.structured_content is not None
    assert [(p["account"], p["mode"], p["title"]) for p in plan.structured_content["posts"]] == [
        ("youtube:es", "draft", "Producto de ejemplo: un video de ejemplo"),
        ("youtube:en", "scheduled", "Sample product: a sample video"),
        ("youtube:en", "public", "A sample short"),
        ("instagram:brand", "draft", "Sample product: a sample video"),
        ("instagram:brand", "draft", "Sample product: a sample video"),
        ("tiktok:brand", "draft", "Sample product: a sample video"),
    ]
