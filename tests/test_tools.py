"""End-to-end tool tests: a real MCP client talks to the server in-process; AWS is moto."""

from mcp import Client

from tests.conftest import ACCOUNT, REGION, server
from tests.helpers import call, call_error, tool_names


async def test_whoami():
    r = await call("sts_whoami")
    assert r["account"] == ACCOUNT and r["region"] == REGION and r["read_only"] is True
    assert "allowed_regions" not in r  # empty values are dropped


async def test_whoami_region_and_allow_lists():
    r = await call("sts_whoami", {"region": "eu-west-1"},
                   aws_mcp_allowed_regions="us-east-1,eu-west-1")
    assert r["region"] == "eu-west-1" and r["allowed_regions"] == ["us-east-1", "eu-west-1"]
    err = await call_error("sts_whoami", {"region": "ap-south-1"},
                           aws_mcp_allowed_regions="us-east-1")
    assert "not allowed" in err
    err = await call_error("sts_whoami", aws_mcp_allowed_accounts="111111111111")
    assert f"Account {ACCOUNT} is not allowed" in err


async def test_no_credentials(monkeypatch):
    monkeypatch.delenv("AWS_ACCESS_KEY_ID")
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY")
    assert "No AWS credentials found" in await call_error("sts_whoami")


async def test_sts_is_always_on_and_read_only():
    assert await tool_names(aws_mcp_toolsets="sts") == {"sts_whoami"}
    async with Client(server()) as c:
        tools = (await c.list_tools()).tools
        init = c.initialize_result if hasattr(c, "initialize_result") else None
    assert all(t.annotations.read_only_hint for t in tools)
    if init is not None:
        assert init.server_info.name == "aws"
