"""End-to-end tool tests: a real MCP client talks to the server in-process; AWS is moto."""

from mcp import Client

from tests.conftest import ACCOUNT, REGION, server
from tests.helpers import call, call_error, tool_names

READ_TOOLS = 48
WRITE_TOOLS = {"ec2_run_instance", "ec2_start_instance", "ec2_stop_instance",
               "ec2_reboot_instance", "s3_put_object", "s3_get_upload_url",
               "ecs_update_service_count"}
DESTRUCTIVE_TOOLS = {"ec2_terminate_instance", "s3_delete_object", "lambda_invoke",
                     "aws_invoke_api"}


async def test_whoami():
    r = await call("sts_whoami")
    assert r["account"] == ACCOUNT and r["region"] == REGION and r["read_only"] is True
    assert "allowed_regions" not in r  # empty values are dropped


async def test_whoami_region_and_allow_lists():
    r = await call("sts_whoami", {"region": "eu-west-1"},
                   aws_mcp_allowed_regions="us-east-1,eu-west-1")
    assert r["region"] == "eu-west-1" and r["allowed_regions"] == ["us-east-1", "eu-west-1"]
    err = await call_error("sts_whoami", {"region": "ap-south-1"},
                           aws_mcp_allowed_regions="us-east-1")
    assert "not allowed" in err
    err = await call_error("sts_whoami", aws_mcp_allowed_accounts="111111111111")
    assert f"Account {ACCOUNT} is not allowed" in err


async def test_no_credentials(monkeypatch):
    monkeypatch.delenv("AWS_ACCESS_KEY_ID")
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY")
    assert "No AWS credentials found" in await call_error("sts_whoami")


async def test_sts_is_always_on_and_read_only():
    assert await tool_names(aws_mcp_toolsets="sts") == {"sts_whoami"}
    async with Client(server()) as c:
        tools = (await c.list_tools()).tools
        init = c.initialize_result if hasattr(c, "initialize_result") else None
    assert all(t.annotations.read_only_hint for t in tools)
    if init is not None:
        assert init.server_info.name == "aws"


# ---- registration -------------------------------------------------------------------------

async def test_all_tools_and_prompts_are_registered_and_read_only():
    async with Client(server()) as c:
        tools = (await c.list_tools()).tools
    names = {t.name for t in tools}
    assert {"ec2_list_instances", "ec2_get_instance", "ec2_list_security_groups",
            "s3_list_buckets", "s3_list_objects", "s3_get_object", "logs_list_groups",
            "logs_search_events", "logs_query_insights", "cloudwatch_list_alarms",
            "cloudwatch_get_metric", "ecs_list_clusters", "ecs_list_services",
            "ecs_get_service", "ecs_list_tasks", "lambda_list_functions",
            "lambda_get_function", "cloudformation_list_stacks", "cloudformation_get_stack",
            "cloudformation_list_stack_events", "iam_get_role", "iam_simulate_policy",
            "cost_get_spend", "cost_get_forecast", "sts_whoami", "cloudwatch_analyze_alarm",
            "cloudformation_analyze_stack_failure", "ecs_analyze_deployment",
            "lambda_analyze_errors", "cost_explain_spike", "cloudtrail_lookup_events",
            "cloudtrail_who_changed", "cost_find_waste", "rds_list_instances",
            "rds_get_instance", "rds_list_clusters", "rds_analyze_performance",
            "elb_list_load_balancers", "elb_get_load_balancer", "elb_get_target_health",
            "elb_analyze_health", "s3_get_presigned_url", "aws_query_api", "aws_list_regions",
            "aws_get_regional_availability", "aws_read_documentation",
            "aws_search_documentation", "aws_retrieve_skill"} == names
    assert len(names) == READ_TOOLS
    assert all(t.annotations.read_only_hint for t in tools)
    async with Client(server()) as c:
        prompts = {p.name for p in (await c.list_prompts()).prompts}
    assert prompts == {"investigate_alarm", "explain_cost_spike", "debug_failed_deploy"}
    async with Client(server(aws_mcp_toolsets="ec2")) as c:
        assert not (await c.list_prompts()).prompts  # prompts need the insight tools


async def test_toolsets_pick_groups():
    assert await tool_names(aws_mcp_toolsets="lambda") == {
        "sts_whoami", "lambda_list_functions", "lambda_get_function"}


async def test_write_mode_adds_write_and_destructive_tools():
    async with Client(server(aws_mcp_read_only=False)) as c:
        tools = {t.name: t.annotations for t in (await c.list_tools()).tools}
    assert len(tools) == READ_TOOLS + len(WRITE_TOOLS) + len(DESTRUCTIVE_TOOLS)
    for name in WRITE_TOOLS:
        assert not tools[name].read_only_hint and not tools[name].destructive_hint, name
    for name in DESTRUCTIVE_TOOLS:
        assert tools[name].destructive_hint, name
    assert not (WRITE_TOOLS | DESTRUCTIVE_TOOLS) & await tool_names()  # hidden by default


async def test_new_toolsets_pick_groups():
    assert await tool_names(aws_mcp_toolsets="regions") == {
        "sts_whoami", "aws_list_regions", "aws_get_regional_availability"}
    assert await tool_names(aws_mcp_toolsets="api", aws_mcp_read_only=False) == {
        "sts_whoami", "aws_query_api", "aws_invoke_api"}
