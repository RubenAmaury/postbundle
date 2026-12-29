import os
from pathlib import Path

import pytest
from fake_instagram import FakeInstagram
from fake_tiktok import FakeTikTok, publish_id
from fake_youtube import FakeYouTube, manual_steps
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


async def test_an_mcp_client_posts_drafts_reads_their_status_and_publishes(
    postbundle_bin: str, sample_bundle: Path, sample_config_home: Path, tmp_path: Path
) -> None:
    config = sample_config_home / "postbundle" / "config.toml"
    config.write_text(
        '[accounts.youtube.es]\nclient_id = "client-id"\n'
        '[accounts.tiktok.brand]\nclient_key = "client-key"\nclient_secret = "client-secret"\n'
        "[accounts.instagram.brand]\n"
    )
    video = (sample_bundle / "long.mp4").read_bytes()
    (tmp_path / "long.mp4").write_bytes(video)
    (tmp_path / "post.yaml").write_text(
        "id: release\nassets: {long: {path: long.mp4}}\n"
        'posts: [{asset: long, account: "youtube:es", title: Launch, ai_generated: true, '
        "made_for_kids: false, paid_placement: false}, "
        '{asset: long, account: "tiktok:brand", description: "New #launch", ai_generated: false}, '
        '{asset: long, account: "instagram:brand", description: Hello, ai_generated: true}]'
    )
    here = Path(__file__).parent
    with FakeYouTube() as fake, FakeTikTok() as fake_tiktok, FakeInstagram() as graph:
        env = {
            "XDG_CONFIG_HOME": str(sample_config_home),
            "XDG_STATE_HOME": str(tmp_path / "state"),
            "PATH": os.environ["PATH"],
            "PYTHONPATH": f"{here / 'fake_wiring'}:{here.parent}",
            "FAKE_YOUTUBE_URL": fake.url,
            "FAKE_TIKTOK_URL": fake_tiktok.url,
            "FAKE_INSTAGRAM_URL": graph.url,
        }
        params = StdioServerParameters(command=postbundle_bin, args=["mcp"], env=env)
        async with Client(params) as client:
            results = {
                name: (await client.call_tool(name, {"bundle": str(tmp_path)})).structured_content
                for name in ("validate", "plan", "post", "status")
            }
            due = (await client.call_tool("run_due")).structured_content
            assert due == {"valid": True, "errors": [], "posts": []}
            assert graph.requests == []
            name = "release/long.mp4@instagram:brand"
            sent = (await client.call_tool("publish", {"post": name})).structured_content
    assert results["validate"] == {"valid": True, "errors": []}
    assert results["plan"] is not None and results["plan"]["posts"][0]["privacy"] == "private"
    post = results["post"]
    assert post is not None and post["posts"][2]["status"] == "held"
    assert sent is not None and sent["errors"] == []
    assert (sent["posts"][0]["status"], graph.published) == ("public", [0])
    assert post == {
        "valid": True,
        "errors": [],
        "bundle_id": "release",
        "posts": [
            {
                "asset_path": "long.mp4",
                "account": "youtube:es",
                "status": "draft",
                "network_id": "video-0",
                "url": "https://studio.youtube.com/video/video-0/edit",
                "publish_at": None,
                "missed": False,
                "error": None,
                "notes": manual_steps(0),
            },
            {
                "asset_path": "long.mp4",
                "account": "tiktok:brand",
                "status": "draft",
                "network_id": publish_id(0),
                "url": None,
                "publish_at": None,
                "missed": False,
                "error": None,
                "notes": [
                    "It is in your TikTok inbox: open its notification in the TikTok app to "
                    "finish it",
                    "Caption to paste:\nNew #launch",
                ],
            },
            post["posts"][2],
        ],
    }
    assert results["status"] == post
    [upload] = fake.uploads
    assert upload.data == video
    assert fake_tiktok.uploads[0].data == video
    assert upload.resource["status"]["privacyStatus"] == "private"
