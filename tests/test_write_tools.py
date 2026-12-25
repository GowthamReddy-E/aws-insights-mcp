"""Write-mode tools (AWS_MCP_READ_ONLY=false): EC2, S3, ECS, Lambda. AWS is moto (Lambda is
stubbed: moto would need Docker to run a function)."""

import base64
import io
import json

import boto3
from botocore.response import StreamingBody

from tests.helpers import call, call_error

W = {"aws_mcp_read_only": False}


def _ec2_state(iid):
    r = boto3.client("ec2").describe_instances(InstanceIds=[iid])
    return r["Reservations"][0]["Instances"][0]


# ---- EC2 ----------------------------------------------------------------------------------

async def test_ec2_run_instance_defaults_to_al2023_imdsv2_and_tags():
    r = await call("ec2_run_instance", {"name": "test-box"}, **W)
    assert r["image_name"].startswith("al2023-ami-2023") and r["instance_type"] == "t3.micro"
    [inst] = r["instances"]
    i = _ec2_state(inst["instance_id"])
    tags = {t["Key"]: t["Value"] for t in i["Tags"]}
    assert tags == {"Name": "test-box", "created-by": "aws-insights-mcp"}
    assert i["MetadataOptions"]["HttpTokens"] == "required"
    assert "Billing has started" in r["note"]


async def test_ec2_run_instance_dry_run_and_validation():
    r = await call("ec2_run_instance", {"name": "x", "dry_run": True}, **W)
    assert r["dry_run"] is True and r["would_succeed"] is True and "instances" not in r
    assert not boto3.client("ec2").describe_instances()["Reservations"]
    assert "between 1 and 10" in await call_error("ec2_run_instance",
                                                  {"name": "x", "count": 11}, **W)
    assert "Pass a `name`" in await call_error("ec2_run_instance", {"name": " "}, **W)


async def test_ec2_run_instance_arm_type_picks_arm_image():
    r = await call("ec2_run_instance", {"name": "graviton", "instance_type": "t4g.micro",
                                        "dry_run": True}, **W)
    assert r["image_name"].endswith("arm64")


async def test_ec2_stop_start_reboot_terminate(_isolated_env):
    r = await call("ec2_run_instance", {"name": "cycle"}, **W)
    iid = r["instances"][0]["instance_id"]
    r = await call("ec2_stop_instance", {"instance_ids": [iid]}, **W)
    assert r["changes"][0]["instance_id"] == iid and r["changes"][0]["current_state"] in (
        "stopping", "stopped")
    r = await call("ec2_start_instance", {"instance_ids": [iid]}, **W)
    assert r["changes"][0]["current_state"] in ("pending", "running")
    assert (await call("ec2_reboot_instance", {"instance_ids": [iid]}, **W)) == {
        "rebooting": [iid]}
    r = await call("ec2_terminate_instance", {"instance_ids": [iid, iid]}, **W)
    assert len(r["changes"]) == 1 and r["changes"][0]["current_state"] in (
        "shutting-down", "terminated")
    # every write call is in the audit log, with its arguments
    entries = [json.loads(x) for x in _isolated_env.read_text().splitlines()]
    assert [e["tool"] for e in entries] == ["ec2_run_instance", "ec2_stop_instance",
                                            "ec2_start_instance", "ec2_reboot_instance",
                                            "ec2_terminate_instance"]
    assert entries[-1]["args"]["instance_ids"] == [iid, iid] and entries[-1]["outcome"] == "ok"


async def test_ec2_state_changes_validate_ids():
    assert "Not EC2 instance IDs: web-1" in await call_error(
        "ec2_stop_instance", {"instance_ids": ["web-1"]}, **W)
    assert "at least one" in await call_error("ec2_start_instance", {"instance_ids": []}, **W)
    many = [f"i-{n:017x}" for n in range(21)]
    assert "At most 20" in await call_error("ec2_terminate_instance",
                                            {"instance_ids": many}, **W)


# ---- S3 -----------------------------------------------------------------------------------

def _bucket(name="data-bucket"):
    s3 = boto3.client("s3")
    s3.create_bucket(Bucket=name)
    return s3


async def test_s3_put_and_delete_object():
    s3 = _bucket()
    r = await call("s3_put_object", {"bucket": "data-bucket", "key": "notes/a.txt",
                                     "content": "héllo"}, **W)
    assert r["size"] == len("héllo".encode()) and r["etag"]
    body = s3.get_object(Bucket="data-bucket", Key="notes/a.txt")["Body"].read()
    assert body.decode() == "héllo"
    r = await call("s3_delete_object", {"bucket": "data-bucket", "key": "notes/a.txt"}, **W)
    assert r["deleted"] is True
    assert not s3.list_objects_v2(Bucket="data-bucket").get("Contents")
    err = await call_error("s3_put_object", {"bucket": "data-bucket", "key": "big",
                                             "content": "x" * 1_000_001}, **W)
    assert "limit is 1000000" in err


async def test_s3_presigned_urls():
    s3 = _bucket()
    s3.put_object(Bucket="data-bucket", Key="report.csv", Body=b"a,b\n")
    r = await call("s3_get_presigned_url", {"bucket": "data-bucket", "key": "report.csv",
                                            "expires_in": 999_999})
    assert r["expires_in"] == 12 * 3600 and r["size"] == 4
    assert "report.csv" in r["url"] and "Signature" in r["url"]
    assert "Not Found" in await call_error("s3_get_presigned_url",
                                           {"bucket": "data-bucket", "key": "missing"})
    r = await call("s3_get_upload_url", {"bucket": "data-bucket", "key": "up.bin",
                                         "content_type": "application/zip"}, **W)
    assert r["method"] == "PUT" and r["expires_in"] == 900
    assert r["required_headers"] == {"Content-Type": "application/zip"}


async def test_s3_writes_respect_region_allow_list():
    s3 = boto3.client("s3", region_name="eu-west-1")
    s3.create_bucket(Bucket="eu-data",
                     CreateBucketConfiguration={"LocationConstraint": "eu-west-1"})
    err = await call_error("s3_put_object", {"bucket": "eu-data", "key": "k", "content": "x"},
                           aws_mcp_allowed_regions="us-east-1", **W)
    assert "Region 'eu-west-1' is not allowed" in err


# ---- ECS ----------------------------------------------------------------------------------

async def test_ecs_update_service_count():
    ecs = boto3.client("ecs")
    ecs.create_cluster(clusterName="prod")
    ecs.register_task_definition(family="web", containerDefinitions=[
        {"name": "web", "image": "nginx", "memory": 128}])
    ecs.create_service(cluster="prod", serviceName="web", taskDefinition="web", desiredCount=2)
    r = await call("ecs_update_service_count", {"cluster": "prod", "service": "web",
                                                "desired_count": 5}, **W)
    assert r["previous_desired_count"] == 2 and r["desired_count"] == 5
    assert ecs.describe_services(cluster="prod", services=["web"])["services"][0][
        "desiredCount"] == 5
    assert "between 0 and 1000" in await call_error(
        "ecs_update_service_count", {"cluster": "prod", "service": "web",
                                     "desired_count": -1}, **W)
    assert "not found" in await call_error(
        "ecs_update_service_count", {"cluster": "prod", "service": "nope",
                                     "desired_count": 1}, **W)


# ---- Lambda -------------------------------------------------------------------------------

def _stream(data: bytes) -> StreamingBody:
    return StreamingBody(io.BytesIO(data), len(data))


async def test_lambda_invoke(stubs):
    st = stubs("lambda")["lambda"]
    st.add_response("invoke", {
        "StatusCode": 200, "ExecutedVersion": "$LATEST",
        "Payload": _stream(b'{"ok": true, "items": 3}'),
        "LogResult": base64.b64encode(b"START\nprocessed 3\nEND").decode(),
    }, {"FunctionName": "worker", "InvocationType": "RequestResponse", "LogType": "Tail",
        "Payload": b'{"n": 3}'})
    r = await call("lambda_invoke", {"name": "worker", "payload": {"n": 3}}, **W)
    assert r["status_code"] == 200 and r["response"] == {"ok": True, "items": 3}
    assert "processed 3" in r["log_tail"]
    st.add_response("invoke", {"StatusCode": 200, "FunctionError": "Unhandled",
                               "Payload": _stream(b'{"errorMessage": "boom"}')})
    r = await call("lambda_invoke", {"name": "worker"}, **W)
    assert r["function_error"] == "Unhandled" and r["response"]["errorMessage"] == "boom"


async def test_lambda_invoke_payload_cap():
    err = await call_error("lambda_invoke", {"name": "w", "payload": {"x": "y" * 300_000}}, **W)
    assert "limit is 256000" in err


async def test_audit_log_records_aws_profile(_isolated_env, monkeypatch):
    monkeypatch.setenv("AWS_PROFILE", "ops")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(_isolated_env.parent / "cfg"))
    (_isolated_env.parent / "cfg").write_text("[profile ops]\nregion = us-east-1\n")
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(_isolated_env.parent / "creds"))
    (_isolated_env.parent / "creds").write_text(
        "[ops]\naws_access_key_id = testing\naws_secret_access_key = testing\n")
    await call("ec2_run_instance", {"name": "p", "dry_run": True}, **W)
    assert json.loads(_isolated_env.read_text())["profile"] == "ops"
    _isolated_env.unlink()
    await call("ec2_run_instance", {"name": "p", "dry_run": True}, aws_mcp_profile="ops", **W)
    assert json.loads(_isolated_env.read_text())["profile"] == "ops"
