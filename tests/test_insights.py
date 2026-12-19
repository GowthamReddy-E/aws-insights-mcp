import datetime as dt
import io
import json
import time
import zipfile

import boto3

from tests.helpers import call, call_error

NOW = dt.datetime.now(dt.UTC).replace(microsecond=0)
ACCT = "123456789012"


# ---- cloudwatch_analyze_alarm (stubbed: moto lacks alarm history / composite alarms) --------

def _metric_alarm(name="orders-errors", state="ALARM"):
    return {"AlarmName": name, "StateValue": state, "StateReason": "Threshold Crossed",
            "StateUpdatedTimestamp": NOW, "Namespace": "AWS/Lambda", "MetricName": "Errors",
            "Dimensions": [{"Name": "FunctionName", "Value": "orders"}], "Statistic": "Sum",
            "Period": 60, "EvaluationPeriods": 1, "Threshold": 5.0,
            "ComparisonOperator": "GreaterThanThreshold"}


async def test_analyze_alarm_metric_and_lambda_logs(stubs):
    s = stubs("cloudwatch", "logs")
    cw, logs = s["cloudwatch"], s["logs"]
    cw.add_response("describe_alarms", {"MetricAlarms": [_metric_alarm()]})
    cw.add_response("describe_alarm_history", {"AlarmHistoryItems": [
        {"Timestamp": NOW, "HistorySummary": "Alarm updated from OK to ALARM",
         "HistoryItemType": "StateUpdate", "AlarmName": "orders-errors"}]})
    cw.add_response("get_metric_statistics", {"Datapoints": [
        {"Timestamp": NOW - dt.timedelta(minutes=2), "Sum": 1.0},
        {"Timestamp": NOW - dt.timedelta(minutes=1), "Sum": 12.0}]})
    logs.add_response("filter_log_events", {"events": [
        {"message": "ERROR timeout after 3000 ms id=123"},
        {"message": "ERROR timeout after 2999 ms id=456"},
        {"message": "ERROR db down"}]})
    r = await call("cloudwatch_analyze_alarm", {"alarm_name": "orders-errors"})
    assert r["metric"]["peak"] == 12 and r["metric"]["points_breaching"] == 1
    assert r["logs"]["log_group"] == "/aws/lambda/orders"
    assert r["logs"]["top_errors"][0]["count"] == 2
    assert "is ALARM" in r["verdict"] and "peak 12" in r["verdict"]
    assert "ERROR timeout" in r["verdict"]
    for st in s.values():
        st.assert_no_pending_responses()


async def test_analyze_composite_alarm(stubs):
    cw = stubs("cloudwatch")["cloudwatch"]
    cw.add_response("describe_alarms", {"CompositeAlarms": [
        {"AlarmName": "svc-health", "StateValue": "ALARM",
         "AlarmRule": 'ALARM("high-cpu") OR ALARM(arn:aws:cloudwatch:us-east-1:123456789012:alarm:'
                         'orders-errors) OR OK("high-cpu")'}]})
    cw.add_response("describe_alarm_history", {"AlarmHistoryItems": []})
    cw.add_response("describe_alarms", {"MetricAlarms": [
        _metric_alarm("high-cpu"), _metric_alarm("orders-errors", "OK")]},
        {"AlarmNames": ["high-cpu", "orders-errors"],
         "AlarmTypes": ["MetricAlarm", "CompositeAlarm"]})
    r = await call("cloudwatch_analyze_alarm", {"alarm_name": "svc-health"})
    assert {c["name"]: c["state"] for c in r["children"]} == {"high-cpu": "ALARM",
                                                                "orders-errors": "OK"}
    assert "Firing children: high-cpu" in r["verdict"]


async def test_analyze_alarm_partial_failures_and_not_found(stubs):
    cw = stubs("cloudwatch")["cloudwatch"]
    cw.add_response("describe_alarms", {"MetricAlarms": [
        {**_metric_alarm(), "Dimensions": [{"Name": "InstanceId", "Value": "i-1"}]}]})
    cw.add_client_error("describe_alarm_history", "AccessDenied", "no history for you")
    cw.add_response("get_metric_statistics", {"Datapoints": []})
    cw.add_response("describe_alarms", {"MetricAlarms": []})
    r = await call("cloudwatch_analyze_alarm", {"alarm_name": "orders-errors"})
    assert "Access denied" in r["errors"]["history"]
    assert "Pass `log_group`" in r["verdict"]
    assert "not found" in await call_error("cloudwatch_analyze_alarm", {"alarm_name": "nope"})


# ---- cloudformation_analyze_stack_failure (stubbed: moto can't fail stacks) ---------------

def _ev(stack, logical, rtype, status, reason="", minutes=0, physical=None):
    e = {"StackId": f"arn:aws:cloudformation:us-east-1:{ACCT}:stack/{stack}/1",
         "EventId": f"{logical}-{status}-{minutes}", "StackName": stack,
         "LogicalResourceId": logical, "ResourceType": rtype, "ResourceStatus": status,
         "Timestamp": NOW - dt.timedelta(minutes=minutes)}
    if reason:
        e["ResourceStatusReason"] = reason
    if physical:
        e["PhysicalResourceId"] = physical
    return e


def _stack(name, status):
    return {"Stacks": [{"StackName": name, "StackStatus": status, "CreationTime": NOW,
                        "StackId": f"arn:aws:cloudformation:us-east-1:{ACCT}:stack/{name}/1"}]}


async def test_analyze_stack_failure_follows_nested_stack(stubs):
    cfn = stubs("cloudformation")["cloudformation"]
    S = "AWS::CloudFormation::Stack"
    db_arn = f"arn:aws:cloudformation:us-east-1:{ACCT}:stack/db/1"
    cfn.add_response("describe_stacks", _stack("app", "UPDATE_ROLLBACK_COMPLETE"))
    cfn.add_response("describe_stack_events", {"StackEvents": [  # newest first
        _ev("app", "app", S, "UPDATE_ROLLBACK_COMPLETE", minutes=1),
        _ev("app", "app", S, "UPDATE_ROLLBACK_IN_PROGRESS", "The following resource(s) "
            "failed to update: [Db]", minutes=3),
        _ev("app", "Web", "AWS::ECS::Service", "UPDATE_FAILED", "Resource update cancelled",
            minutes=4),
        _ev("app", "Db", S, "UPDATE_FAILED", "Embedded stack was not successfully updated",
            minutes=5, physical=db_arn),
        _ev("app", "Db", S, "UPDATE_IN_PROGRESS", minutes=8),
        _ev("app", "app", S, "UPDATE_IN_PROGRESS", "User Initiated", minutes=9),
        _ev("app", "Old", "AWS::S3::Bucket", "CREATE_FAILED", "from an older operation",
            minutes=500),
    ]})
    cfn.add_response("describe_stacks", _stack("db", "UPDATE_ROLLBACK_COMPLETE"))
    cfn.add_response("describe_stack_events", {"StackEvents": [
        _ev("db", "db", S, "UPDATE_ROLLBACK_COMPLETE", minutes=2),
        _ev("db", "Table", "AWS::DynamoDB::Table", "UPDATE_FAILED",
            "Cannot update GSI and table capacity at once", minutes=6),
        _ev("db", "db", S, "UPDATE_IN_PROGRESS", minutes=8),
    ]})
    r = await call("cloudformation_analyze_stack_failure", {"stack": "app"})
    assert r["operation"] == "UPDATE" and r["root_cause"]["resource"] == "Db"
    assert [f["resource"] for f in r["other_failures"]] == ["Web"]  # older op excluded
    assert r["nested"]["root_cause"]["resource"] == "Table"
    assert "nested stack db" in r["verdict"] and "Cannot update GSI" in r["verdict"]
    cfn.assert_no_pending_responses()


async def test_analyze_stack_without_failures():
    boto3.client("cloudformation").create_stack(StackName="ok", TemplateBody=json.dumps(
        {"Resources": {"B": {"Type": "AWS::S3::Bucket"}}}))
    r = await call("cloudformation_analyze_stack_failure", {"stack": "ok"})
    assert "root_cause" not in r  # None values are dropped
    assert "no failed resources" in r["verdict"]


# ---- ecs_analyze_deployment (moto) ---------------------------------------------------------

async def test_analyze_ecs_deployment_with_stop_reasons_and_container_logs():
    ecs, logs, ec2 = boto3.client("ecs"), boto3.client("logs"), boto3.client("ec2")
    ecs.create_cluster(clusterName="prod")
    logs.create_log_group(logGroupName="/ecs/web")
    ecs.register_task_definition(family="web", containerDefinitions=[{
        "name": "app", "image": "nginx", "memory": 128, "logConfiguration": {
            "logDriver": "awslogs", "options": {"awslogs-group": "/ecs/web",
                                                "awslogs-region": "us-east-1",
                                                "awslogs-stream-prefix": "web"}}}])
    ecs.create_service(cluster="prod", serviceName="web", taskDefinition="web", desiredCount=2)
    ami = ec2.describe_images()["Images"][0]["ImageId"]
    inst = ec2.run_instances(ImageId=ami, MinCount=1, MaxCount=1)["Instances"][0]
    ecs.register_container_instance(
        cluster="prod", instanceIdentityDocument=json.dumps({"instanceId": inst["InstanceId"]}))
    task = ecs.run_task(cluster="prod", taskDefinition="web", count=1)["tasks"][0]
    task_id = task["taskArn"].rsplit("/", 1)[-1]
    ecs.stop_task(cluster="prod", task=task["taskArn"],
                  reason="Essential container in task exited")
    logs.create_log_stream(logGroupName="/ecs/web", logStreamName=f"web/app/{task_id}")
    logs.put_log_events(logGroupName="/ecs/web", logStreamName=f"web/app/{task_id}", logEvents=[
        {"timestamp": int(time.time() * 1000), "message": "Error: DATABASE_URL is not set"}])

    r = await call("ecs_analyze_deployment", {"cluster": "prod", "service": "web"})
    assert r["desired"] == 2 and r["deployments"][0]["status"] == "PRIMARY"
    assert r["stop_reasons"] == {"Essential container in task exited": 1}
    [cl] = r["container_logs"]
    assert cl["stream"] == f"web/app/{task_id}"
    assert cl["last_lines"] == ["Error: DATABASE_URL is not set"]
    assert "Top stop reason: Essential container in task exited" in r["verdict"]
    assert "not found" in await call_error("ecs_analyze_deployment",
                                           {"cluster": "prod", "service": "nope"})


# ---- lambda_analyze_errors (moto) ----------------------------------------------------------

async def test_analyze_lambda_errors():
    role = boto3.client("iam").create_role(RoleName="r", AssumeRolePolicyDocument="{}")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("app.py", "def h(e, c): pass\n")
    boto3.client("lambda").create_function(
        FunctionName="orders", Runtime="python3.12", Role=role["Role"]["Arn"],
        Handler="app.h", Code={"ZipFile": buf.getvalue()}, Timeout=3)
    cw = boto3.client("cloudwatch")
    t = NOW - dt.timedelta(minutes=30)
    for metric, value in [("Invocations", 200.0), ("Errors", 50.0), ("Throttles", 0.0),
                          ("Duration", 2950.0)]:
        cw.put_metric_data(Namespace="AWS/Lambda", MetricData=[{
            "MetricName": metric, "Value": value, "Timestamp": t,
            "Dimensions": [{"Name": "FunctionName", "Value": "orders"}]}])
    logs = boto3.client("logs")
    logs.create_log_group(logGroupName="/aws/lambda/orders")
    logs.create_log_stream(logGroupName="/aws/lambda/orders", logStreamName="s")
    ms = int(t.timestamp() * 1000)
    logs.put_log_events(logGroupName="/aws/lambda/orders", logStreamName="s", logEvents=[
        {"timestamp": ms + i, "message": f'Task timed out after 3.00 seconds req={i}'}
        for i in range(3)])  # (moto doesn't evaluate `?term` OR patterns, so no noise lines)

    r = await call("lambda_analyze_errors", {"name": "orders", "start": "2h"})
    assert r["invocations"] == 200 and r["errors"] == 50 and r["error_rate_pct"] == 25.0
    assert r["near_timeout"] is True and r["logs"]["matches"] == 3
    assert r["logs"]["top_errors"][0]["count"] == 3
    assert "25.0%" in r["verdict"] and "near the 3 s timeout" in r["verdict"]


# ---- cost_explain_spike (stubbed) ----------------------------------------------------------

def _days(start: dt.date, n: int, per_group: dict[str, list[float]]):
    return {"ResultsByTime": [
        {"TimePeriod": {"Start": (start + dt.timedelta(days=i)).isoformat(),
                        "End": (start + dt.timedelta(days=i + 1)).isoformat()},
         "Groups": [{"Keys": [k], "Metrics": {"UnblendedCost": {"Amount": str(v[i]),
                                                                "Unit": "USD"}}}
                    for k, v in per_group.items()]}
        for i in range(n)]}


async def test_cost_explain_spike(stubs):
    ce = stubs("ce")["ce"]
    day = dt.date(2026, 12, 10)
    start = day - dt.timedelta(days=3)
    ce.add_response("get_cost_and_usage", _days(start, 4, {
        "Amazon EC2": [10, 10, 10, 40], "Amazon S3": [5, 5, 5, 4]}),
        {"TimePeriod": {"Start": "2026-12-07", "End": "2026-12-11"}, "Granularity": "DAILY",
         "Metrics": ["UnblendedCost"], "GroupBy": [{"Type": "DIMENSION", "Key": "SERVICE"}]})
    ce.add_response("get_cost_and_usage", _days(start, 4, {
        "BoxUsage:m5.4xlarge": [0, 0, 0, 30], "BoxUsage:t3.micro": [10, 10, 10, 10]}),
        {"TimePeriod": {"Start": "2026-12-07", "End": "2026-12-11"}, "Granularity": "DAILY",
         "Metrics": ["UnblendedCost"], "GroupBy": [{"Type": "DIMENSION", "Key": "USAGE_TYPE"}],
         "Filter": {"Dimensions": {"Key": "SERVICE", "Values": ["Amazon EC2"]}}})
    r = await call("cost_explain_spike", {"day": "2026-12-10", "baseline_days": 3})
    assert r["total"] == 44 and r["baseline_avg_total"] == 15 and r["delta"] == 29
    assert r["increases"][0] == {"name": "Amazon EC2", "day": 40, "baseline_avg": 10,
                                 "delta": 30, "change_pct": 300.0}
    assert r["decreases"][0]["name"] == "Amazon S3"
    assert r["drilldown"]["usage_types"][0]["name"] == "BoxUsage:m5.4xlarge"
    assert "Biggest increase: Amazon EC2 (+30.0), mostly BoxUsage:m5.4xlarge" in r["verdict"]
    ce.assert_no_pending_responses()


async def test_cost_explain_spike_rejects_future_day():
    assert "future" in await call_error("cost_explain_spike", {"day": "2099-01-01"})


# ---- prompts -------------------------------------------------------------------------------

async def test_prompts_render():
    from mcp import Client

    from tests.conftest import server

    async with Client(server()) as c:
        p = await c.get_prompt("investigate_alarm", {"alarm_name": "orders-errors"})
        text = p.messages[0].content.text
        assert "cloudwatch_analyze_alarm(alarm_name='orders-errors')" in text
        assert "Do not change anything" in text
        p = await c.get_prompt("debug_failed_deploy", {"name": "app", "kind": "cloudformation"})
        assert "cloudformation_analyze_stack_failure(stack='app')" in p.messages[0].content.text
        p = await c.get_prompt("debug_failed_deploy", {"name": "web", "cluster": "prod"})
        assert "ecs_analyze_deployment(cluster='prod', service='web')" in \
            p.messages[0].content.text
