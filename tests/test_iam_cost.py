import datetime as dt

import boto3
import pytest
from botocore.stub import ANY, Stubber

from aws_insights_mcp.session import AwsSessions
from tests.conftest import ACCOUNT
from tests.helpers import call, call_error


@pytest.fixture
def stub(monkeypatch):
    """Replace global_client(service) with a botocore-stubbed client (moto lacks IAM policy
    simulation and Cost Explorer forecasts)."""

    def make(service: str) -> Stubber:
        client = boto3.client(service, region_name="us-east-1")
        stubber = Stubber(client)
        stubber.activate()
        monkeypatch.setattr(AwsSessions, "global_client", lambda self, svc, region=None: client)
        return stubber

    return make


async def test_iam_get_role():
    iam = boto3.client("iam")
    trust = '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":' \
            '{"Service":"ecs-tasks.amazonaws.com"},"Action":"sts:AssumeRole"}]}'
    iam.create_role(RoleName="task-role", AssumeRolePolicyDocument=trust, Path="/app/")
    doc = '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Action":"s3:Get*",' \
          '"Resource":"*"}]}'
    pol = iam.create_policy(PolicyName="ReadOnlyAccess", PolicyDocument=doc)["Policy"]["Arn"]
    iam.attach_role_policy(RoleName="task-role", PolicyArn=pol)
    iam.put_role_policy(RoleName="task-role", PolicyName="inline-s3", PolicyDocument=doc)
    r = await call("iam_get_role", {"role_name": "task-role"})
    assert r["arn"] == f"arn:aws:iam::{ACCOUNT}:role/app/task-role"
    assert r["attached_policies"][0]["name"] == "ReadOnlyAccess"
    assert r["inline_policies"] == ["inline-s3"]
    assert r["trust_policy"]["Statement"][0]["Principal"]["Service"] == "ecs-tasks.amazonaws.com"


async def test_iam_simulate_maps_assumed_role_to_role_arn(stub):
    s = stub("iam")
    sess = f"arn:aws:sts::{ACCOUNT}:assumed-role/deployer/alice"
    role = f"arn:aws:iam::{ACCOUNT}:role/ci/deployer"
    s.add_response("get_role", {"Role": {"RoleName": "deployer", "Arn": role, "Path": "/ci/",
                                         "RoleId": "AROAEXAMPLEEXAMPLE1",
                                         "CreateDate": dt.datetime(2026, 1, 1)}},
                   {"RoleName": "deployer"})
    s.add_response("simulate_principal_policy", {"EvaluationResults": [
        {"EvalActionName": "s3:GetObject", "EvalResourceName": "*", "EvalDecision": "allowed",
         "MatchedStatements": [{"SourcePolicyId": "ReadOnlyAccess"}]},
        {"EvalActionName": "s3:PutObject", "EvalResourceName": "*",
         "EvalDecision": "implicitDeny", "OrganizationsDecisionDetail":
         {"AllowedByOrganizations": False}},
    ]}, {"PolicySourceArn": role, "ActionNames": ["s3:GetObject", "s3:PutObject"],
         "ResourceArns": ["*"]})
    r = await call("iam_simulate_policy", {"actions": ["s3:GetObject", "s3:PutObject"],
                                           "principal_arn": sess})
    assert r["principal"] == role and r["all_allowed"] is False
    allowed, denied = r["results"]
    assert allowed["matched_statements"] == ["ReadOnlyAccess"]
    assert denied["decision"] == "implicitDeny" and denied["blocked_by_org_scp"] is True
    s.assert_no_pending_responses()


async def test_iam_simulate_validates_input():
    assert "at least one action" in await call_error("iam_simulate_policy", {"actions": []})
    err = await call_error("iam_simulate_policy", {
        "actions": ["s3:GetObject"], "principal_arn": f"arn:aws:iam::{ACCOUNT}:root"})
    assert "root user" in err


def _period(start, end, groups=None, total=None):
    p = {"TimePeriod": {"Start": start, "End": end}, "Estimated": False}
    if groups is not None:
        p["Groups"] = [{"Keys": [k], "Metrics": {"UnblendedCost": {"Amount": str(v),
                                                                   "Unit": "USD"}}}
                       for k, v in groups.items()]
    if total is not None:
        p["Total"] = {"UnblendedCost": {"Amount": str(total), "Unit": "USD"}}
    return p


async def test_cost_spend_grouped_and_paged(stub):
    s = stub("ce")
    s.add_response("get_cost_and_usage", {"ResultsByTime": [
        _period("2026-12-01", "2026-12-02", {"Amazon EC2": 10.0, "Amazon S3": 1.25})],
        "NextPageToken": "p2"}, {"TimePeriod": {"Start": "2026-12-01", "End": "2026-12-03"},
                                 "Granularity": "DAILY", "Metrics": ["UnblendedCost"],
                                 "GroupBy": [{"Type": "DIMENSION", "Key": "SERVICE"}]})
    s.add_response("get_cost_and_usage", {"ResultsByTime": [
        _period("2026-12-02", "2026-12-03", {"Amazon EC2": 30.0, "AWS Lambda": 0.004})]},
        {"TimePeriod": ANY, "Granularity": "DAILY", "Metrics": ["UnblendedCost"],
         "GroupBy": ANY, "NextPageToken": "p2"})
    r = await call("cost_get_spend", {"start": "2026-12-01", "end": "2026-12-03", "top": 1})
    assert r["total"] == 41.25 and r["unit"] == "USD" and r["group_by"] == "SERVICE"
    assert r["top_groups"] == {"Amazon EC2": 40.0} and r["other_groups"] == 1.25
    assert [p["total"] for p in r["periods"]] == [11.25, 30.0]
    assert "AWS Lambda" not in r["periods"][1]["top"]  # < 1 cent dropped
    s.assert_no_pending_responses()


async def test_cost_spend_totals_only(stub):
    s = stub("ce")
    s.add_response("get_cost_and_usage", {"ResultsByTime": [
        _period("2026-11-01", "2026-12-01", total=123.456)]}, None)
    r = await call("cost_get_spend", {"start": "2026-11-01", "end": "2026-12-01",
                                      "granularity": "monthly", "group_by": ""})
    assert r["total"] == 123.46 and r["granularity"] == "MONTHLY"


async def test_cost_validation():
    assert "Unknown group_by" in await call_error("cost_get_spend", {"group_by": "team"})
    assert "Unknown metric" in await call_error("cost_get_spend", {"metric": "gross"})
    assert "start must be before end" in await call_error(
        "cost_get_spend", {"start": "2026-12-05", "end": "2026-12-01"})


async def test_cost_forecast(stub):
    s = stub("ce")
    s.add_response("get_cost_forecast", {
        "Total": {"Amount": "250.5", "Unit": "USD"},
        "ForecastResultsByTime": [{"TimePeriod": {"Start": "2026-12-19", "End": "2027-01-01"},
                                   "MeanValue": "100.1", "PredictionIntervalLowerBound": "90",
                                   "PredictionIntervalUpperBound": "110"}]},
        {"TimePeriod": ANY, "Metric": "UNBLENDED_COST", "Granularity": "MONTHLY",
         "PredictionIntervalLevel": 80})
    r = await call("cost_get_forecast", {"days": 30})
    assert r["forecast"] == 250.5 and r["months"][0] == {
        "start": "2026-12-19", "mean": 100.1, "low": 90.0, "high": 110.0}
