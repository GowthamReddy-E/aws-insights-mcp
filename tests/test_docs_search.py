"""aws_search_documentation and aws_retrieve_skill: the hosted MCP call is replaced (no
network); signing, parsing, caps, validation, error mapping and settings are tested here."""

import json

import httpx2
import pytest
from botocore.credentials import ReadOnlyCredentials
from pydantic import ValidationError

from aws_insights_mcp.tools import docs_search
from tests.conftest import make_settings
from tests.helpers import call, call_error, tool_names


def _results(n=3, context="text"):
    return json.dumps({"content": {"result": [
        {"rank_order": i + 1, "title": f"Page {i}", "url": f"https://docs.aws.amazon.com/p{i}",
         "context": context} for i in range(n)]}})


@pytest.fixture
def hosted(monkeypatch):
    """Replace the hosted call; record (url, auth, tool, args); answer with `hosted.reply`
    (or `hosted.replies[tool]`)."""
    calls = []

    async def fake(url, auth, tool, args):
        calls.append((url, auth, tool, args))
        reply = fake.replies.get(tool, fake.reply)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    fake.replies = {}

    fake.reply = _results()
    fake.calls = calls
    monkeypatch.setattr(docs_search, "hosted_call", fake)
    return fake


async def test_search_returns_capped_ranked_results(hosted):
    hosted.reply = _results(12, context="x" * 5000)
    r = await call("aws_search_documentation", {"search_phrase": "  s3   bucket\npolicy ",
                                                "topics": ["Troubleshooting"], "limit": 50})
    [(url, auth, tool, args)] = hosted.calls
    assert url == "https://aws-mcp.us-east-1.api.aws/mcp" and tool == "aws___search_documentation"
    assert args == {"search_phrase": "s3 bucket policy", "limit": 10,
                    "topics": ["troubleshooting"]}
    assert r["count"] == 10 and r["results"][0] == {
        "rank": 1, "title": "Page 0", "url": "https://docs.aws.amazon.com/p0",
        "excerpt": r["results"][0]["excerpt"]}
    # 10 results share the 20000-char output budget: excerpts shrink so everything fits
    excerpt = r["results"][0]["excerpt"]
    assert excerpt.startswith("x" * 1000) and "[truncated" in excerpt and len(excerpt) < 2000
    r = await call("aws_search_documentation", {"search_phrase": "x", "limit": 2})
    assert r["results"][0]["excerpt"].startswith("x" * 2500)  # full cap with few results
    assert isinstance(auth, docs_search.SigV4) and auth._signer is not None  # signed


async def test_search_works_unsigned_without_credentials(hosted, monkeypatch):
    monkeypatch.delenv("AWS_ACCESS_KEY_ID")
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY")
    r = await call("aws_search_documentation", {"search_phrase": "lambda timeout"})
    assert r["count"] == 3 and hosted.calls[0][1]._signer is None


async def test_search_validates_arguments(hosted):
    assert "Pass a `search_phrase`" in await call_error("aws_search_documentation",
                                                        {"search_phrase": "  "})
    assert "limited to 500" in await call_error("aws_search_documentation",
                                                {"search_phrase": "x" * 501})
    err = await call_error("aws_search_documentation",
                           {"search_phrase": "x", "topics": ["nope"]})
    assert "Unknown topics ['nope']" in err
    err = await call_error("aws_search_documentation", {"search_phrase": "x", "topics": [
        "general", "cdk_docs", "troubleshooting", "cloudformation"]})
    assert "At most 3" in err
    assert hosted.calls == []


async def test_search_maps_errors(hosted):
    req = httpx2.Request("POST", "https://aws-mcp.us-east-1.api.aws/mcp")
    hosted.reply = ExceptionGroup("tg", [httpx2.HTTPStatusError(
        "denied", request=req, response=httpx2.Response(403, request=req))])
    err = await call_error("aws_search_documentation", {"search_phrase": "x"})
    assert "HTTP 403" in err and "aws:ViaAWSMCPService" in err
    hosted.reply = httpx2.ConnectError("dns failure", request=req)
    assert "Could not reach" in await call_error("aws_search_documentation",
                                                 {"search_phrase": "x"})
    hosted.reply = "<html>not json</html>"
    assert "non-JSON" in await call_error("aws_search_documentation", {"search_phrase": "x"})
    hosted.reply = json.dumps({"content": {"oops": 1}})
    assert "unexpected response shape" in await call_error("aws_search_documentation",
                                                           {"search_phrase": "x"})


def test_sigv4_signs_for_aws_mcp_and_skips_transport_headers():
    creds = ReadOnlyCredentials("AKIDEXAMPLE", "secret", "session-token")
    req = httpx2.Request("POST", "https://aws-mcp.us-east-1.api.aws/mcp", content=b'{"a":1}',
                         headers={"Accept-Encoding": "gzip, zstd", "Content-Type":
                                  "application/json"})
    signed = next(docs_search.SigV4(creds, "aws-mcp", "us-east-1").auth_flow(req))
    auth = signed.headers["Authorization"]
    assert auth.startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/")
    assert "/us-east-1/aws-mcp/aws4_request" in auth
    signed_headers = auth.split("SignedHeaders=")[1].split(",")[0].split(";")
    assert "accept-encoding" not in signed_headers and "content-type" in signed_headers
    assert signed.headers["X-Amz-Security-Token"] == "session-token"
    unsigned = next(docs_search.SigV4(None, "aws-mcp", "us-east-1").auth_flow(
        httpx2.Request("POST", "https://aws-mcp.us-east-1.api.aws/mcp")))
    assert "Authorization" not in unsigned.headers


async def test_search_url_setting():
    assert "aws_search_documentation" not in await tool_names(aws_mcp_docs_search_url="off")
    s = make_settings(aws_mcp_docs_search_url="https://aws-mcp.eu-west-1.api.aws/mcp")
    assert s.docs_search == ("https://aws-mcp.eu-west-1.api.aws/mcp", "aws-mcp", "eu-west-1")
    for bad in ["http://aws-mcp.us-east-1.api.aws/mcp", "https://evil.example.com/mcp",
                "https://aws-mcp.us-east-1.api.aws.evil.com/mcp"]:
        with pytest.raises(ValidationError, match="AWS_MCP_DOCS_SEARCH_URL"):
            make_settings(aws_mcp_docs_search_url=bad)



# ---- skills ------------------------------------------------------------------------------

SKILL_MD = "# Amazon EC2 Compute\n\nUse launch templates.\n" + "detail line\n" * 3000


async def test_search_keeps_skill_fields(hosted):
    hosted.reply = json.dumps({"content": {"result": [
        {"rank_order": 1, "title": "aws-compute", "skill_name": "aws-compute",
         "skill_description": "Provisions, scales, and operates EC2 workloads."}]}})
    r = await call("aws_search_documentation", {"search_phrase": "ec2",
                                                "topics": ["agent_skills"]})
    assert r["results"] == [{"rank": 1, "title": "aws-compute", "skill_name": "aws-compute",
                             "skill_description": "Provisions, scales, and operates EC2 "
                                                  "workloads."}]


async def test_retrieve_skill_md_in_chunks(hosted):
    hosted.reply = json.dumps({"content": {"skill_content": SKILL_MD}})
    r = await call("aws_retrieve_skill", {"skill_name": " aws-compute "})
    [(_, auth, tool, args)] = hosted.calls
    assert tool == "aws___retrieve_skill" and args == {"skill_name": "aws-compute"}
    assert isinstance(auth, docs_search.SigV4)
    assert r["file"] == "SKILL.md" and r["content"].startswith("# Amazon EC2 Compute")
    assert len(r["content"]) == 15_000 and r["total_chars"] == len(SKILL_MD)
    parts = [r["content"]]
    while r.get("next_start_index"):
        r = await call("aws_retrieve_skill", {"skill_name": "aws-compute", "max_chars": 99_999,
                                              "start_index": r["next_start_index"]})
        assert len(json.dumps(r)) < 20_000  # whole result fits the output budget, escaped
        parts.append(r["content"])
    assert "".join(parts) == SKILL_MD


async def test_retrieve_skill_reference_file(hosted):
    hosted.reply = json.dumps({"content": {"file_content": "# Auto Scaling\nwarm pools"}})
    r = await call("aws_retrieve_skill", {"skill_name": "aws-compute",
                                          "file": "references/auto-scaling.md"})
    assert hosted.calls[0][3] == {"skill_name": "aws-compute",
                                  "file": "references/auto-scaling.md"}
    assert r["file"] == "references/auto-scaling.md" and "warm pools" in r["content"]
    assert "next_start_index" not in r


async def test_retrieve_skill_not_found_and_validation(hosted):
    hosted.reply = json.dumps({"errorMessage": "Error executing tool retrieve_skill: "
                                               "{'error': 'Skill nope not found'}"})
    err = await call_error("aws_retrieve_skill", {"skill_name": "nope"})
    assert "not found" in err and "agent_skills" in err
    calls = len(hosted.calls)
    for bad in ["", "../etc", "a b", "x" * 200]:
        assert "Not a skill name" in await call_error("aws_retrieve_skill", {"skill_name": bad})
    for bad in ["../secret.md", "/etc/passwd", "references/../../x", "a//b", "refs/a b.md"]:
        assert "Not a file path" in await call_error(
            "aws_retrieve_skill", {"skill_name": "aws-compute", "file": bad})
    assert len(hosted.calls) == calls  # nothing sent for invalid input
    hosted.reply = json.dumps({"content": {"numbers": [1, 2]}})
    assert "unexpected response shape" in await call_error("aws_retrieve_skill",
                                                           {"skill_name": "aws-compute"})


async def test_hosted_tools_off_together():
    names = await tool_names(aws_mcp_docs_search_url="off")
    assert not {"aws_search_documentation", "aws_retrieve_skill"} & names
