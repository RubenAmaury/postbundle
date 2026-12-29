from pathlib import Path

import pytest
from mcp import Client

from postbundle.mcp_server import server

pytestmark = pytest.mark.anyio


async def test_version_tool_returns_structured_output(pyproject_version: str) -> None:
    async with Client(server) as client:
        result = await client.call_tool("version")
    assert not result.is_error
    assert result.structured_content == {"version": pyproject_version}


async def test_validate_and_plan_return_structured_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    (tmp_path / "post.yaml").write_text(
        "id: launch\nassets: {a: {path: a.mp4}}\n"
        'posts: [{asset: a, account: "youtube:es", title: T,'
        " made_for_kids: false, paid_placement: false}]"
    )
    async with Client(server) as client:
        validation = await client.call_tool("validate", {"bundle": str(tmp_path)})
        plan = await client.call_tool("plan", {"bundle": str(tmp_path)})
    assert not validation.is_error and not plan.is_error
    assert validation.structured_content is not None and plan.structured_content is not None
    assert validation.structured_content["valid"] is False
    assert [
        (e["rule"], e["asset"], e["account"], e["network"])
        for e in validation.structured_content["errors"]
    ] == [
        ("unknown_account", "a", "youtube:es", "youtube"),
        ("asset_not_found", "a", "youtube:es", "youtube"),
    ]
    assert plan.structured_content["errors"] == validation.structured_content["errors"]
    assert plan.structured_content["bundle_id"] == "launch"
