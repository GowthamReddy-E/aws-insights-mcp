"""MCP prompts: ready-made investigations that clients show as slash commands
(in Claude Code: /mcp__aws__investigate_alarm etc.). All of them only read."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

_REPORT = (
    "Finish with a short report: **What happened** (1-2 sentences), **Evidence** (the numbers, "
    "events and log lines that prove it), **Likely cause**, and **Next steps** (concrete fixes or "
    "checks, most likely first). Say clearly what you could not verify. Do not change anything in "
    "AWS; if a fix needs a change, describe it and let me decide."
)


def register_prompts(mcp: MCPServer) -> None:
    @mcp.prompt(title="Investigate a CloudWatch alarm")
    def investigate_alarm(alarm_name: str, log_group: str = "", region: str = "") -> str:
        """Find out why an alarm fired and what to do about it."""
        args = f"alarm_name='{alarm_name}'"
        args += f", log_group='{log_group}'" if log_group else ""
        args += f", region='{region}'" if region else ""
        return (
            f"Investigate why the CloudWatch alarm '{alarm_name}' fired.\n"
            "1. Call sts_whoami to confirm the account and region.\n"
            f"2. Call cloudwatch_analyze_alarm({args}).\n"
            "3. If it is a composite alarm, analyze the firing child alarms the same way.\n"
            "4. Follow the evidence to the resource behind the metric: for Lambda use "
            "lambda_analyze_errors, for ECS ecs_analyze_deployment, for EC2 ec2_get_instance; "
            "use logs_query_insights for log patterns the tool did not cover.\n"
            "5. Check whether a deployment or stack update happened just before the breach "
            "(cloudformation_list_stacks / ecs_get_service events).\n"
            + _REPORT
        )

    @mcp.prompt(title="Explain an AWS cost spike")
    def explain_cost_spike(day: str = "", baseline_days: int = 7) -> str:
        """Find which service and usage type made AWS spend jump."""
        when = f"on {day}" if day else "yesterday"
        args = f"day='{day}', " if day else ""
        return (
            f"Explain why AWS spend jumped {when}.\n"
            f"1. Call cost_explain_spike({args}baseline_days={baseline_days}).\n"
            "2. For the top increase, find the resources behind the usage type (e.g. "
            "ec2_list_instances for BoxUsage, s3_list_buckets / s3_list_objects for storage or "
            "requests, logs_list_groups for log ingestion, lambda_list_functions for Lambda).\n"
            "3. If needed, call cost_get_spend over a longer range to tell a one-day spike from "
            "a new steady level. Keep Cost Explorer calls few: each costs USD 0.01.\n"
            + _REPORT
        )

    @mcp.prompt(title="Debug a failed deployment (ECS or CloudFormation)")
    def debug_failed_deploy(name: str, kind: str = "ecs", cluster: str = "",
                            region: str = "") -> str:
        """Find the root cause of a failed ECS deployment or CloudFormation stack update."""
        reg = f", region='{region}'" if region else ""
        if kind.strip().lower() in ("cfn", "cloudformation", "stack"):
            steps = (
                f"1. Call cloudformation_analyze_stack_failure(stack='{name}'{reg}).\n"
                "2. Explain the root-cause event in plain words. If it names another resource "
                "(a role, a security group, a Lambda, an ECS service), inspect that resource "
                "with the matching tool (iam_simulate_policy for permission errors).\n"
                "3. Say whether the stack is stuck (e.g. UPDATE_ROLLBACK_FAILED) and how to get "
                "it back to a stable state.\n"
            )
            what = f"CloudFormation stack '{name}'"
        else:
            if not cluster:
                steps = "1. Ask me for the ECS cluster name (or use ecs_list_clusters).\n"
            else:
                steps = (f"1. Call ecs_analyze_deployment(cluster='{cluster}', "
                         f"service='{name}'{reg}).\n")
            steps += (
                "2. Use the stop reasons, exit codes and container log lines to find the cause "
                "(image pull, missing secret/permission, failing health check, crash on start, "
                "out of memory). Use logs_search_events for more log context.\n"
                "3. If the service was deployed by CloudFormation, also run "
                "cloudformation_analyze_stack_failure on that stack.\n"
            )
            what = f"ECS service '{name}'"
        return f"Debug the failed deployment of the {what}.\n" + steps + _REPORT
