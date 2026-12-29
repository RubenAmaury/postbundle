import json
from pathlib import Path

from postbundle.manifest import Manifest


def test_the_published_schema_is_the_one_the_code_checks() -> None:
    published = Path(__file__).parents[2] / "docs" / "post.schema.json"
    assert json.loads(published.read_text()) == Manifest.model_json_schema(), (
        "publish it: uv run python -m postbundle.manifest > docs/post.schema.json"
    )
