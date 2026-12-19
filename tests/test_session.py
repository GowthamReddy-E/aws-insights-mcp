import boto3
import pytest
from botocore.exceptions import ClientError, NoCredentialsError, NoRegionError

from aws_insights_mcp.session import AwsError, AwsSessions, explain
from tests.conftest import ACCOUNT, make_settings


def test_region_defaults_and_allow_list():
    aws = AwsSessions(make_settings(aws_mcp_allowed_regions="us-east-1,eu-west-1"))
    assert aws.resolve_region() == "us-east-1"
    assert aws.resolve_region(" EU-WEST-1 ") == "eu-west-1"
    with pytest.raises(AwsError, match="Region 'ap-south-1' is not allowed"):
        aws.resolve_region("ap-south-1")


def test_no_region(monkeypatch):
    monkeypatch.delenv("AWS_DEFAULT_REGION")
    with pytest.raises(AwsError, match="No AWS region set"):
        AwsSessions(make_settings()).resolve_region()


def test_account_allow_list_blocks_every_client():
    aws = AwsSessions(make_settings(aws_mcp_allowed_accounts="111111111111"))
    with pytest.raises(AwsError, match=f"Account {ACCOUNT} is not allowed"):
        aws.client("s3")
    ok = AwsSessions(make_settings(aws_mcp_allowed_accounts=ACCOUNT))
    assert ok.client("s3") is ok.client("s3")  # cached


def test_assume_role():
    iam = boto3.client("iam")
    arn = iam.create_role(RoleName="reader", AssumeRolePolicyDocument="{}")["Role"]["Arn"]
    aws = AwsSessions(make_settings(aws_mcp_assume_role_arn=arn))
    assert "assumed-role/reader/aws-insights-mcp" in aws.identity()["arn"]


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "nope"}}, "DescribeThings")


@pytest.mark.parametrize("exc, msg", [
    (_client_error("ExpiredToken"), "rejected the credentials"),
    (_client_error("AccessDenied"), "Access denied for DescribeThings"),
    (_client_error("Throttling"), "DescribeThings failed \\(Throttling\\): nope"),
    (NoCredentialsError(), "No AWS credentials found"),
    (NoRegionError(), "No AWS region set"),
])
def test_explain(exc, msg):
    with pytest.raises(AwsError, match=msg):
        raise explain(exc)


def test_explain_keeps_programming_errors():
    with pytest.raises(KeyError):
        explain(KeyError("bug"))
