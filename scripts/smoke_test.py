"""Smoke test for an installed aws-insights-mcp (used by CI's `package` job and releases).

Starts the installed `aws-insights-mcp` console script over stdio with fake credentials, checks
the server name/version, the tool and prompt counts, and that a tool call returns a clean AWS
error (not a crash). No real AWS account is touched: the fake keys are rejected by STS, or the
call fails offline, and both must surface as tool errors.

Usage: python scripts/smoke_test.py [path-to-aws-insights-mcp]
"""

from __future__ import annotations

import os
import shutil
import sys

import anyio
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

EXPECTED_TOOLS = 48
EXPECTED_PROMPTS = 3


async def main(command: str) -> None:
    env = {
        "PATH": os.environ.get("PATH", ""), "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "AWS_ACCESS_KEY_ID": "AKIAFAKEFAKEFAKEFAKE", "AWS_SECRET_ACCESS_KEY": "fake",
        "AWS_DEFAULT_REGION": "us-east-1", "AWS_MCP_AUDIT_LOG": "off",
        "AWS_EC2_METADATA_DISABLED": "true", "AWS_MAX_ATTEMPTS": "1",
        "AWS_CONFIG_FILE": os.devnull, "AWS_SHARED_CREDENTIALS_FILE": os.devnull,
        "AWS_MCP_MAX_ATTEMPTS": "1", "AWS_MCP_TIMEOUT": "5",
    }
    params = StdioServerParameters(command=command, env=env)
    async with stdio_client(params) as (r, w), ClientSession(r, w) as c:
        init = await c.initialize()
        assert init.server_info.name == "aws", init.server_info
        tools = (await c.list_tools()).tools
        prompts = (await c.list_prompts()).prompts
        assert len(tools) == EXPECTED_TOOLS, f"{len(tools)} tools"
        assert len(prompts) == EXPECTED_PROMPTS, f"{len(prompts)} prompts"
        assert all(t.annotations.read_only_hint for t in tools), "read-only by default"
        res = await c.call_tool("sts_whoami", {})
        assert res.is_error, "fake credentials must not succeed"
        text = res.content[0].text
        assert "Traceback" not in text, text
        print(f"OK: {init.server_info.name} {init.server_info.version}, {len(tools)} tools, "
              f"{len(prompts)} prompts; sts_whoami -> {text[:100]}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else shutil.which("aws-insights-mcp")
    if not cmd:
        sys.exit("aws-insights-mcp not found on PATH")
    anyio.run(main, cmd)
