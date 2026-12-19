import pytest
from pydantic import ValidationError

from aws_insights_mcp.config import Settings
from tests.conftest import make_settings


def test_safe_defaults():
    s = make_settings()
    assert s.aws_mcp_read_only is True
    assert s.allowed_regions == [] and s.allowed_accounts == set() and s.toolset_list == []


def test_allow_lists_and_toolsets_parse():
    s = make_settings(aws_mcp_allowed_regions="us-east-1, EU-west-1",
                      aws_mcp_allowed_accounts="123456789012", aws_mcp_toolsets="STS")
    assert s.allowed_regions == ["us-east-1", "eu-west-1"]
    assert s.allowed_accounts == {"123456789012"} and s.toolset_list == ["sts"]


@pytest.mark.parametrize("kw, msg", [
    ({"aws_mcp_region": "useast1"}, "Not an AWS region"),
    ({"aws_mcp_allowed_regions": "us-east-1", "aws_mcp_region": "eu-west-1"},
     "not in AWS_MCP_ALLOWED_REGIONS"),
    ({"aws_mcp_allowed_accounts": "1234"}, "12-digit"),
    ({"aws_mcp_assume_role_arn": "arn:aws:iam::1:user/x"}, "Not an IAM role ARN"),
    ({"aws_mcp_toolsets": "nope"}, "Unknown AWS_MCP_TOOLSETS"),
    ({"aws_mcp_max_output_chars": 10}, "at least 1000"),
])
def test_rejects_bad_values(kw, msg):
    with pytest.raises(ValidationError, match=msg):
        make_settings(**kw)


def test_gov_and_cn_regions_are_valid():
    make_settings(aws_mcp_allowed_regions="us-gov-west-1,cn-north-1,ap-southeast-2")


def test_env_vars(monkeypatch):
    monkeypatch.setenv("AWS_MCP_READ_ONLY", "false")
    monkeypatch.setenv("AWS_MCP_REGION", "eu-west-1")
    s = Settings(_env_file=None)
    assert s.aws_mcp_read_only is False and s.aws_mcp_region == "eu-west-1"
