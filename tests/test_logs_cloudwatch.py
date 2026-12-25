import datetime as dt
import time

import boto3

from tests.helpers import call, call_error


def _logs(group="/aws/lambda/api"):
    logs = boto3.client("logs")
    logs.create_log_group(logGroupName=group)
    logs.put_retention_policy(logGroupName=group, retentionInDays=14)
    logs.create_log_stream(logGroupName=group, logStreamName="s1")
    now = int(time.time() * 1000)
    logs.put_log_events(logGroupName=group, logStreamName="s1", logEvents=[
        {"timestamp": now - 3000, "message": "INFO start"},
        {"timestamp": now - 2000, "message": "ERROR boom " + "x" * 3000},
        {"timestamp": now - 1000, "message": "INFO done"},
    ])
    return logs


async def test_logs_groups_and_search():
    _logs()
    r = await call("logs_list_groups", {"prefix": "/aws/lambda/"})
    assert r["items"][0]["name"] == "/aws/lambda/api" and r["items"][0]["retention_days"] == 14
    r = await call("logs_search_events", {"log_group": "/aws/lambda/api",
                                          "filter_pattern": "ERROR"})
    [e] = r["items"]
    assert e["message"].startswith("ERROR boom") and e["message"].endswith("...[cut]")
    assert len(e["message"]) < 2100 and e["stream"] == "s1"
    r = await call("logs_search_events", {"log_group": "/aws/lambda/api", "start": "2h"})
    assert r["count"] == 3


async def test_logs_bad_times():
    assert "Can't read time" in await call_error(
        "logs_search_events", {"log_group": "g", "start": "yesterday"})
    assert "must be before end" in await call_error(
        "logs_search_events", {"log_group": "g", "start": "1h", "end": "2h"})


async def test_logs_insights_query():
    _logs()
    r = await call("logs_query_insights", {
        "query": "fields @timestamp, @message | filter @message like /ERROR/",
        "log_groups": ["/aws/lambda/api"], "wait_seconds": 5})
    assert r["query_id"] and r["status"] == "Complete"
    again = await call("logs_query_insights", {"query_id": r["query_id"]})
    assert again["query_id"] == r["query_id"]
    assert "Pass `query` and `log_groups`" in await call_error("logs_query_insights", {})


def _metric_alarm(cw, name="high-cpu"):
    cw.put_metric_alarm(AlarmName=name, MetricName="CPUUtilization", Namespace="AWS/EC2",
                        Statistic="Average", Period=300, EvaluationPeriods=1, Threshold=80,
                        ComparisonOperator="GreaterThanThreshold",
                        Dimensions=[{"Name": "InstanceId", "Value": "i-1"}])


async def test_cloudwatch_alarms():
    cw = boto3.client("cloudwatch")
    _metric_alarm(cw)
    _metric_alarm(cw, "other")
    cw.set_alarm_state(AlarmName="high-cpu", StateValue="ALARM", StateReason="CPU > 80")
    r = await call("cloudwatch_list_alarms", {"state": "alarm"})
    [a] = r["items"]
    assert a["name"] == "high-cpu" and a["reason"] == "CPU > 80"
    assert a["dimensions"] == {"InstanceId": "i-1"} and a["threshold"] == 80
    assert (await call("cloudwatch_list_alarms", {"prefix": "oth"}))["count"] == 1


async def test_cloudwatch_metric_summary_and_downsampling():
    cw = boto3.client("cloudwatch")
    # Newest point one minute back: at :00 of the current minute it could equal the tool's end
    # time (moto drops sub-second precision and excludes end), losing the value-0 point.
    now = dt.datetime.now(dt.UTC).replace(second=0, microsecond=0) - dt.timedelta(minutes=1)
    for i in range(100):
        cw.put_metric_data(Namespace="App", MetricData=[{
            "MetricName": "Latency", "Value": float(i), "Unit": "Milliseconds",
            "Timestamp": now - dt.timedelta(minutes=i),
            "Dimensions": [{"Name": "Api", "Value": "orders"}]}])
    r = await call("cloudwatch_get_metric", {
        "namespace": "App", "metric_name": "Latency", "dimensions": {"Api": "orders"},
        "statistic": "maximum", "period": 60, "start": "3h"})
    assert r["statistic"] == "Maximum" and r["unit"] == "Milliseconds"
    assert r["summary"]["min"] == 0 and r["summary"]["max"] == 99
    assert r["datapoints"] == 100 and len(r["points"]) == 60
    empty = await call("cloudwatch_get_metric", {"namespace": "App", "metric_name": "Nope"})
    assert empty["datapoints"] == 0 and "No data" in empty["note"]
    assert "Unknown statistic" in await call_error(
        "cloudwatch_get_metric", {"namespace": "App", "metric_name": "x", "statistic": "mean"})
