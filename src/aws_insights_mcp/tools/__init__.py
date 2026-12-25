"""Tool modules. Each module exposes `register(t: Registrar)`; add new ones to TOOLSETS."""

from __future__ import annotations

from types import ModuleType

from mcp.server.mcpserver import MCPServer

from aws_insights_mcp.audit import AuditLog
from aws_insights_mcp.config import Settings
from aws_insights_mcp.tools import (
    api,
    cloudformation,
    cloudtrail,
    cloudwatch,
    cost,
    docs,
    docs_search,
    ec2,
    ecs,
    elb,
    iam,
    insights,
    insights_ops,
    lambda_,
    logs,
    rds,
    regions,
    s3,
    sts,
)
from aws_insights_mcp.tools._common import Registrar

# Toolset name (used in AWS_MCP_TOOLSETS) -> modules. Named after the AWS service.
TOOLSETS: dict[str, tuple[ModuleType, ...]] = {
    "sts": (sts,),
    "ec2": (ec2,),
    "s3": (s3,),
    "logs": (logs,),
    "cloudwatch": (cloudwatch,),
    "ecs": (ecs,),
    "lambda": (lambda_,),
    "cloudformation": (cloudformation,),
    "cloudtrail": (cloudtrail,),
    "rds": (rds,),
    "elb": (elb,),
    "iam": (iam,),
    "cost": (cost,),
    "insights": (insights, insights_ops),
    # Any service / any operation (aws_query_api; aws_invoke_api in write mode).
    "api": (api,),
    "regions": (regions,),
    "docs": (docs, docs_search),
}

# Always registered, even when AWS_MCP_TOOLSETS picks other groups: the model needs to know
# which account and region it is in.
ALWAYS_ON = {"sts"}


def register_all(mcp: MCPServer, settings: Settings, audit: AuditLog | None = None) -> None:
    t = Registrar(mcp, settings, audit)
    selected = settings.toolset_list
    for name, modules in TOOLSETS.items():
        if selected and name not in selected and name not in ALWAYS_ON:
            continue
        for module in modules:
            module.register(t)
