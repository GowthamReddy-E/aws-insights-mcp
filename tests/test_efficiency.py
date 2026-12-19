"""Output budget: results are compacted and never exceed AWS_MCP_MAX_OUTPUT_CHARS."""

from aws_insights_mcp.tools._common import _shaped, compact


def test_compact_drops_empty_values_and_response_metadata():
    raw = {"ResponseMetadata": {"RequestId": "x"}, "A": None, "B": [], "C": {"D": ""},
           "E": [1, None, {"F": 2, "G": {}}]}
    assert compact(raw) == {"E": [1, {"F": 2}]}


async def test_big_results_are_truncated_with_a_hint():
    async def big() -> list:
        return [{"InstanceId": f"i-{n:017d}"} for n in range(500)]

    out = await _shaped(big, 1000)()
    assert isinstance(out, str) and len(out) < 1200
    assert "truncated" in out and "next_token" in out


async def test_small_results_stay_structured():
    async def small() -> dict:
        return {"a": 1, "b": None}

    assert await _shaped(small, 1000)() == {"a": 1}
