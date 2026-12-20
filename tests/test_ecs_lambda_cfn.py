import io
import json
import zipfile

import boto3

from tests.helpers import call, call_error


def _ecs():
    ecs = boto3.client("ecs")
    ecs.create_cluster(clusterName="prod")
    td = ecs.register_task_definition(family="web", containerDefinitions=[
        {"name": "app", "image": "nginx", "memory": 128}])["taskDefinition"]["taskDefinitionArn"]
    ecs.create_service(cluster="prod", serviceName="web", taskDefinition=td, desiredCount=2)
    return ecs


async def test_ecs_clusters_and_services():
    _ecs()
    r = await call("ecs_list_clusters")
    assert [c["name"] for c in r["items"]] == ["prod"]
    r = await call("ecs_list_services", {"cluster": "prod"})
    [s] = r["items"]
    assert s["name"] == "web" and s["desired"] == 2 and s["task_definition"] == "web:1"
    r = await call("ecs_get_service", {"cluster": "prod", "service": "web"})
    assert r["name"] == "web" and r["deployments"][0]["task_definition"] == "web:1"
    assert "not found" in await call_error("ecs_get_service", {"cluster": "prod",
                                                               "service": "nope"})


async def test_ecs_tasks():
    ecs = _ecs()
    ec2 = boto3.client("ec2")
    ami = ec2.describe_images()["Images"][0]["ImageId"]
    inst = ec2.run_instances(ImageId=ami, MinCount=1, MaxCount=1)["Instances"][0]
    doc = json.dumps({"instanceId": inst["InstanceId"]})
    ecs.register_container_instance(cluster="prod", instanceIdentityDocument=doc)
    ecs.run_task(cluster="prod", taskDefinition="web", count=1)
    r = await call("ecs_list_tasks", {"cluster": "prod"})
    [t] = r["items"]
    assert t["task_definition"] == "web:1" and t["containers"][0]["name"] == "app"
    assert (await call("ecs_list_tasks", {"cluster": "prod", "status": "stopped"}))["count"] == 0


def _function():
    role = boto3.client("iam").create_role(
        RoleName="fn-role", AssumeRolePolicyDocument="{}")["Role"]["Arn"]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("app.py", "def handler(e, c):\n    return 1\n")
    boto3.client("lambda").create_function(
        FunctionName="orders-api", Runtime="python3.12", Role=role, Handler="app.handler",
        Code={"ZipFile": buf.getvalue()}, MemorySize=256, Timeout=10,
        Environment={"Variables": {"DB_PASSWORD": "hunter2", "STAGE": "prod"}})


async def test_lambda_functions_hide_env_values():
    _function()
    r = await call("lambda_list_functions", {"contains": "ORDERS"})
    assert [f["name"] for f in r["items"]] == ["orders-api"]
    r = await call("lambda_get_function", {"name": "orders-api"})
    assert r["memory_mb"] == 256 and r["env_var_names"] == ["DB_PASSWORD", "STAGE"]
    assert r["log_group"] == "/aws/lambda/orders-api"
    assert "hunter2" not in json.dumps(r) and "Location" not in json.dumps(r)


TEMPLATE = json.dumps({
    "Parameters": {"Env": {"Type": "String", "Default": "dev"}},
    "Resources": {"Bucket": {"Type": "AWS::S3::Bucket"}},
    "Outputs": {"BucketName": {"Value": {"Ref": "Bucket"}}},
})


async def test_cloudformation_stacks_and_events():
    cfn = boto3.client("cloudformation")
    cfn.create_stack(StackName="app-stack", TemplateBody=TEMPLATE,
                     Tags=[{"Key": "team", "Value": "platform"}])
    r = await call("cloudformation_list_stacks", {"contains": "APP"})
    assert [s["name"] for s in r["items"]] == ["app-stack"]
    assert (await call("cloudformation_list_stacks", {"status": "problem"}))["count"] == 0
    r = await call("cloudformation_get_stack", {"stack": "app-stack"})
    assert r["status"] == "CREATE_COMPLETE" and r["parameters"] == {"Env": "dev"}
    assert "BucketName" in r["outputs"] and r["tags"] == {"team": "platform"}
    assert r["resources_by_status"] == {"CREATE_COMPLETE": 1}
    r = await call("cloudformation_list_stack_events", {"stack": "app-stack"})
    assert r["count"] >= 2 and all(e["status"] for e in r["items"])
    r = await call("cloudformation_list_stack_events", {"stack": "app-stack", "limit": 1})
    assert r["count"] == 1 and r["omitted"] >= 1
    r = await call("cloudformation_list_stack_events", {"stack": "app-stack",
                                                        "failed_only": True})
    assert r["count"] == 0
