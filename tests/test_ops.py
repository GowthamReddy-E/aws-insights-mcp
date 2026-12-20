"""CloudTrail, cost waste, RDS and load balancer tools."""

import datetime as dt
import json

import boto3

from tests.helpers import call, call_error

NOW = dt.datetime.now(dt.UTC).replace(microsecond=0)


# ---- cloudtrail (stubbed: moto lacks LookupEvents) -----------------------------------------

def _ct(name, user, minutes, read_only=False, error=None, resource="sg-0abc", ip="203.0.113.7"):
    detail = {"userIdentity": {"type": "AssumedRole", "arn": f"arn:aws:sts::1:assumed-role/{user}",
                               "sessionContext": {"sessionIssuer": {"userName": "deployer"}}},
              "sourceIPAddress": ip, "userAgent": "aws-cli/2.0", "readOnly": read_only,
              "requestParameters": {"groupId": resource, "big": "x" * 2000}}
    if error:
        detail["errorCode"], detail["errorMessage"] = error, "denied"
    return {"EventId": f"{name}-{minutes}", "EventName": name, "Username": user,
            "EventTime": NOW - dt.timedelta(minutes=minutes),
            "EventSource": "ec2.amazonaws.com", "ReadOnly": str(read_only).lower(),
            "Resources": [{"ResourceType": "AWS::EC2::SecurityGroup", "ResourceName": resource}],
            "CloudTrailEvent": json.dumps(detail)}


async def test_cloudtrail_lookup_filters_reads_and_trims_requests(stubs):
    ct = stubs("cloudtrail")["cloudtrail"]
    ct.add_response("lookup_events", {"Events": [
        _ct("AuthorizeSecurityGroupIngress", "alice", 5),
        _ct("DescribeSecurityGroups", "bob", 6, read_only=True)]}, {
        "StartTime": dt.datetime.fromisoformat("2026-12-19T00:00:00+00:00"),
        "EndTime": dt.datetime.fromisoformat("2026-12-20T00:00:00+00:00"), "MaxResults": 50,
        "LookupAttributes": [{"AttributeKey": "ResourceName", "AttributeValue": "sg-0abc"}]})
    r = await call("cloudtrail_lookup_events", {"resource": "sg-0abc",
                                                "start": "2026-12-19", "end": "2026-12-20"})
    [e] = r["items"]
    assert e["event"] == "AuthorizeSecurityGroupIngress" and e["user"] == "alice"
    assert e["via"] == "deployer" and e["source"] == "ec2" and e["source_ip"] == "203.0.113.7"
    assert e["request"].endswith("...[cut]") and len(e["request"]) < 700
    ct.assert_no_pending_responses()


async def test_cloudtrail_default_query_is_write_events(stubs):
    ct = stubs("cloudtrail")["cloudtrail"]
    ct.add_response("lookup_events", {"Events": []}, {
        "StartTime": dt.datetime.fromisoformat("2026-12-19T00:00:00+00:00"),
        "EndTime": dt.datetime.fromisoformat("2026-12-20T00:00:00+00:00"), "MaxResults": 50,
        "LookupAttributes": [{"AttributeKey": "ReadOnly", "AttributeValue": "false"}]})
    r = await call("cloudtrail_lookup_events", {"start": "2026-12-19", "end": "2026-12-20"})
    assert r["count"] == 0


async def test_cloudtrail_who_changed(stubs):
    ct = stubs("cloudtrail")["cloudtrail"]
    ct.add_response("lookup_events", {"Events": [
        _ct("AuthorizeSecurityGroupIngress", "alice", 5),
        _ct("RevokeSecurityGroupIngress", "mallory", 7, error="UnauthorizedOperation"),
        _ct("AuthorizeSecurityGroupIngress", "alice", 60),
        _ct("ModifySecurityGroupRules", "bob", 90)], "NextToken": "more"})
    ct.add_response("lookup_events", {"Events": []})
    r = await call("cloudtrail_who_changed", {"resource": "sg-0abc"})
    assert r["changes"] == 3 and r["failed_attempts"] == 1
    top = r["by_identity"][0]
    assert top["user"] == "alice" and top["changes"] == 2
    assert top["events"] == {"AuthorizeSecurityGroupIngress": 2}
    assert "Last change to 'sg-0abc': AuthorizeSecurityGroupIngress by alice" in r["verdict"]
    assert "from 203.0.113.7" in r["verdict"] and "1 failed attempts" in r["verdict"]


async def test_cloudtrail_who_changed_nothing_found(stubs):
    stubs("cloudtrail")["cloudtrail"].add_response("lookup_events", {"Events": []})
    r = await call("cloudtrail_who_changed", {"resource": "nope"})
    assert "No successful changes" in r["verdict"]


# ---- cost_find_waste (moto) ----------------------------------------------------------------

def _lb_setup(with_targets: bool, name="web-alb"):
    ec2, elb = boto3.client("ec2"), boto3.client("elbv2")
    vpc = ec2.create_vpc(CidrBlock="10.0.0.0/16")["Vpc"]["VpcId"]
    subnets = [ec2.create_subnet(VpcId=vpc, CidrBlock=f"10.0.{i}.0/24",
                                 AvailabilityZone=f"us-east-1{az}")["Subnet"]["SubnetId"]
               for i, az in enumerate("ab")]
    lb = elb.create_load_balancer(Name=name, Subnets=subnets)["LoadBalancers"][0]
    tg = elb.create_target_group(Name=f"{name}-tg", Protocol="HTTP", Port=80, VpcId=vpc,
                                 HealthCheckPath="/health")["TargetGroups"][0]
    elb.create_listener(LoadBalancerArn=lb["LoadBalancerArn"], Protocol="HTTP", Port=80,
                        DefaultActions=[{"Type": "forward",
                                         "TargetGroupArn": tg["TargetGroupArn"]}])
    if with_targets:
        ami = ec2.describe_images()["Images"][0]["ImageId"]
        ids = [i["InstanceId"] for i in ec2.run_instances(
            ImageId=ami, MinCount=2, MaxCount=2, SubnetId=subnets[0])["Instances"]]
        elb.register_targets(TargetGroupArn=tg["TargetGroupArn"],
                             Targets=[{"Id": i, "Port": 80} for i in ids])
    return lb, tg


async def test_cost_find_waste():
    ec2, cw = boto3.client("ec2"), boto3.client("cloudwatch")
    ec2.create_volume(Size=100, VolumeType="gp3", AvailabilityZone="us-east-1a")
    ec2.allocate_address(Domain="vpc")
    ami = ec2.describe_images()["Images"][0]["ImageId"]
    busy, idle = [i["InstanceId"] for i in ec2.run_instances(
        ImageId=ami, MinCount=2, MaxCount=2)["Instances"]]
    for iid, cpu in ((busy, 60.0), (idle, 1.5)):
        cw.put_metric_data(Namespace="AWS/EC2", MetricData=[{
            "MetricName": "CPUUtilization", "Value": cpu, "Timestamp": NOW - dt.timedelta(days=1),
            "Dimensions": [{"Name": "InstanceId", "Value": iid}]}])
    recently_stopped = ec2.run_instances(ImageId=ami, MinCount=1, MaxCount=1)["Instances"][0]
    ec2.stop_instances(InstanceIds=[recently_stopped["InstanceId"]])
    _lb_setup(with_targets=False)

    r = await call("cost_find_waste")
    f = r["findings"]
    assert f["unattached_volumes"][0]["est_monthly_usd"] == 8.0
    assert f["unused_elastic_ips"][0]["est_monthly_usd"] == 3.65
    assert [i["instance_id"] for i in f["idle_instances"]] == [idle]
    assert f["load_balancers_without_targets"][0]["name"] == "web-alb"
    assert "long_stopped_instances" not in f  # stopped minutes ago, not > 7 days
    assert r["est_monthly_savings_usd"] == round(8.0 + 3.65 + 16.43, 2)
    assert "USD 28.08/month" in r["verdict"] and "never went above 5.0% CPU" in r["verdict"]


async def test_cost_find_waste_nothing():
    r = await call("cost_find_waste")
    assert r["verdict"] == "No obvious waste found." and r["est_monthly_savings_usd"] == 0


# ---- rds (moto) ----------------------------------------------------------------------------

def _db(db_id="orders-db"):
    boto3.client("rds").create_db_instance(
        DBInstanceIdentifier=db_id, Engine="postgres", DBInstanceClass="db.t3.micro",
        AllocatedStorage=20, MasterUsername="admin", MasterUserPassword="not-a-real-pass1",
        BackupRetentionPeriod=7)


async def test_rds_instances_and_clusters():
    _db()
    rds = boto3.client("rds")
    rds.create_db_cluster(DBClusterIdentifier="aurora", Engine="aurora-postgresql",
                          MasterUsername="admin", MasterUserPassword="not-a-real-pass1")
    rds.create_db_instance(DBInstanceIdentifier="aurora-1", DBClusterIdentifier="aurora",
                           Engine="aurora-postgresql", DBInstanceClass="db.r6g.large")
    r = await call("rds_list_instances")
    assert {d["id"] for d in r["items"]} == {"orders-db", "aurora-1"}
    r = await call("rds_get_instance", {"db_instance_id": "orders-db"})
    assert r["engine"] == "postgres" and r["storage_gb"] == 20
    assert r["backup_retention_days"] == 7 and "not-a-real-pass1" not in json.dumps(r)
    r = await call("rds_list_clusters")
    [c] = r["items"]
    assert c["id"] == "aurora" and c["writer"] == "aurora-1"
    assert "not found" in (await call_error("rds_get_instance",
                                            {"db_instance_id": "nope"})).lower()


async def test_rds_analyze_performance_flags_pressure():
    _db()
    cw = boto3.client("cloudwatch")
    t = NOW - dt.timedelta(minutes=30)
    for metric, value in [("CPUUtilization", 95.0), ("FreeStorageSpace", 1.0 * 1024 ** 3),
                          ("ReadLatency", 0.05), ("DatabaseConnections", 80.0)]:
        cw.put_metric_data(Namespace="AWS/RDS", MetricData=[{
            "MetricName": metric, "Value": value, "Timestamp": t,
            "Dimensions": [{"Name": "DBInstanceIdentifier", "Value": "orders-db"}]}])
    r = await call("rds_analyze_performance", {"db_instance_id": "orders-db"})
    flags = " | ".join(r["flags"])
    assert "CPU high" in flags and "storage almost full (1.0 GB free of 20 GB)" in flags
    assert "ReadLatency up to 50 ms" in flags
    assert r["metrics"]["DatabaseConnections_maximum"] == 80
    assert "CPU high" in r["verdict"]


async def test_rds_analyze_quiet_database():
    _db()
    r = await call("rds_analyze_performance", {"db_instance_id": "orders-db"})
    assert "no obvious resource pressure" in r["verdict"] and "No metrics" in r["verdict"]


# ---- load balancers (moto) -----------------------------------------------------------------

async def test_elb_read_tools():
    lb, tg = _lb_setup(with_targets=True)
    r = await call("elb_list_load_balancers")
    assert [x["name"] for x in r["items"]] == ["web-alb"]
    r = await call("elb_get_load_balancer", {"name": "web-alb"})
    assert r["listeners"][0]["port"] == 80
    assert r["listeners"][0]["default_actions"][0]["target_group"] == "web-alb-tg"
    [g] = r["target_groups"]
    assert g["health_check"]["path"] == "/health" and sum(g["target_states"].values()) == 2
    assert r["metric_dimension"].startswith("app/web-alb/")
    r = await call("elb_get_target_health", {"target_group": "web-alb-tg"})
    assert len(r["targets"]) == 2
    assert "LoadBalancerNotFound" in await call_error("elb_get_load_balancer", {"name": "nope"})


async def test_elb_analyze_health_splits_5xx():
    lb, _ = _lb_setup(with_targets=True)
    dim = lb["LoadBalancerArn"].split(":loadbalancer/", 1)[-1]
    cw = boto3.client("cloudwatch")
    for metric, value in [("RequestCount", 1000.0), ("HTTPCode_ELB_5XX_Count", 40.0),
                          ("HTTPCode_Target_5XX_Count", 10.0)]:
        cw.put_metric_data(Namespace="AWS/ApplicationELB", MetricData=[{
            "MetricName": metric, "Value": value, "Timestamp": NOW - dt.timedelta(minutes=10),
            "Dimensions": [{"Name": "LoadBalancer", "Value": dim}]}])
    r = await call("elb_analyze_health", {"name": "web-alb"})
    assert r["metrics"]["RequestCount"] == 1000
    assert "5xx 5.00% (load balancer 40, targets 10)" in r["verdict"]
    assert "come from the load balancer itself" in r["verdict"]


def test_stop_date_parses_real_aws_format():
    from aws_insights_mcp.tools.insights_ops import _STOPPED_AT_RX

    assert _STOPPED_AT_RX.search("User initiated (2026-01-02 03:04:05 GMT)").group(1) == \
        "2026-01-02 03:04:05"


async def test_cost_find_waste_caps_scans_and_time(monkeypatch):
    from aws_insights_mcp.tools import insights_ops

    ec2 = boto3.client("ec2")
    for _ in range(3):
        ec2.create_volume(Size=10, VolumeType="gp2", AvailabilityZone="us-east-1a")
    monkeypatch.setattr(insights_ops, "MAX_SCAN", 2)
    r = await call("cost_find_waste")
    assert len(r["findings"]["unattached_volumes"]) == 2
    assert "Scanned only the first 2" in r["errors"]["describe_volumes:capped"]

    monkeypatch.setattr(insights_ops, "WASTE_TIME_BUDGET_S", -1)
    r = await call("cost_find_waste")
    assert "time budget" in r["errors"]["unattached_volumes"]
    assert r["est_monthly_savings_usd"] == 0


async def test_ecs_list_clusters_is_capped(monkeypatch):
    from aws_insights_mcp.tools import ecs

    for i in range(3):
        boto3.client("ecs").create_cluster(clusterName=f"c{i}")
    monkeypatch.setattr(ecs, "MAX_CLUSTERS", 2)
    r = await call("ecs_list_clusters")
    assert r["count"] == 2 and r["truncated"] is True
