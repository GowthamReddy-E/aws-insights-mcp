import boto3

from tests.helpers import call, call_error


def _instances(n=2, **tags):
    ec2 = boto3.client("ec2")
    ami = ec2.describe_images()["Images"][0]["ImageId"]
    spec = [{"ResourceType": "instance",
             "Tags": [{"Key": k, "Value": v} for k, v in {"Name": "web", **tags}.items()]}]
    r = ec2.run_instances(ImageId=ami, MinCount=n, MaxCount=n, InstanceType="t3.micro",
                          TagSpecifications=spec)
    return [i["InstanceId"] for i in r["Instances"]]


async def test_ec2_list_and_filter_instances():
    ids = _instances(2, env="prod")
    boto3.client("ec2").stop_instances(InstanceIds=[ids[0]])
    r = await call("ec2_list_instances")
    assert r["count"] == 2 and {i["name"] for i in r["items"]} == {"web"}
    r = await call("ec2_list_instances", {"state": "running", "tag": "env=prod"})
    assert [i["instance_id"] for i in r["items"]] == [ids[1]]
    r = await call("ec2_list_instances", {"name": "nope*"})
    assert r["count"] == 0


async def test_ec2_get_instance():
    [iid] = _instances(1)
    r = await call("ec2_get_instance", {"instance_id": iid})
    assert r["instance_id"] == iid and r["type"] == "t3.micro" and r["state"] == "running"
    assert r["tags"] == {"Name": "web"} and r["instance_status"] == "ok"
    assert "does not exist" in (await call_error("ec2_get_instance",
                                                 {"instance_id": "i-0123456789abcdef0"}))


async def test_ec2_security_groups_flag_open_rules():
    ec2 = boto3.client("ec2")
    vpc = ec2.create_vpc(CidrBlock="10.0.0.0/16")["Vpc"]["VpcId"]
    sg = ec2.create_security_group(GroupName="ssh-open", Description="x", VpcId=vpc)["GroupId"]
    ec2.authorize_security_group_ingress(GroupId=sg, IpPermissions=[
        {"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22,
         "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}])
    r = await call("ec2_list_security_groups", {"vpc_id": vpc, "open_to_world_only": True})
    [g] = r["items"]
    assert g["name"] == "ssh-open"
    assert g["inbound"] == [{"protocol": "tcp", "ports": "22", "sources": ["0.0.0.0/0"],
                             "open_to_world": True}]


def _bucket(name="logs-bucket", region="us-east-1"):
    s3 = boto3.client("s3", region_name=region)
    kw = {} if region == "us-east-1" else {
        "CreateBucketConfiguration": {"LocationConstraint": region}}
    s3.create_bucket(Bucket=name, **kw)
    return s3


async def test_s3_buckets_and_objects():
    s3 = _bucket()
    s3.put_object(Bucket="logs-bucket", Key="app/2026/a.log", Body=b"hello")
    s3.put_object(Bucket="logs-bucket", Key="app/b.log", Body=b"x")
    s3.put_object(Bucket="logs-bucket", Key="top.txt", Body=b"y")
    r = await call("s3_list_buckets", {"contains": "LOGS"})
    assert [b["name"] for b in r["items"]] == ["logs-bucket"]
    r = await call("s3_list_objects", {"bucket": "logs-bucket", "prefix": "app/"})
    assert [o["key"] for o in r["items"]] == ["app/b.log"] and r["folders"] == ["app/2026/"]
    r = await call("s3_list_objects", {"bucket": "logs-bucket", "delimiter": "", "limit": 2})
    assert r["count"] == 2 and r["next_token"]
    r2 = await call("s3_list_objects", {"bucket": "logs-bucket", "delimiter": "",
                                        "next_token": r["next_token"]})
    assert [o["key"] for o in r2["items"]] == ["top.txt"]


async def test_s3_get_object_text_binary_and_cap():
    s3 = _bucket()
    s3.put_object(Bucket="logs-bucket", Key="big.log", Body=b"line\n" * 1000,
                  ContentType="text/plain")
    s3.put_object(Bucket="logs-bucket", Key="img.png", Body=b"\x89PNG\x00\x00binary")
    s3.put_object(Bucket="logs-bucket", Key="empty", Body=b"")
    r = await call("s3_get_object", {"bucket": "logs-bucket", "key": "big.log",
                                     "max_bytes": 10})
    assert r["content"] == "line\nline\n" and r["size"] == 5000 and r["truncated"] is True
    r = await call("s3_get_object", {"bucket": "logs-bucket", "key": "img.png"})
    assert r["binary"] is True and "content" not in r
    r = await call("s3_get_object", {"bucket": "logs-bucket", "key": "empty"})
    assert r["size"] == 0


async def test_s3_bucket_region_must_be_allowed():
    _bucket("eu-data", "eu-west-1")
    err = await call_error("s3_list_objects", {"bucket": "eu-data"},
                           aws_mcp_allowed_regions="us-east-1")
    assert "Region 'eu-west-1' is not allowed" in err
    r = await call("s3_list_objects", {"bucket": "eu-data"},
                   aws_mcp_allowed_regions="us-east-1,eu-west-1")
    assert r["count"] == 0
