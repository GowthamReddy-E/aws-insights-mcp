"""Tool modules. Each module exposes `register(t: Registrar)`; add new ones to TOOLSETS."""

from __future__ import annotations

from types import ModuleType

from mcp.server.mcpserver import MCPServer

from aws_insights_mcp.audit import AuditLog
from aws_insights_mcp.config import Settings
from aws_insights_mcp.tools import sts
from aws_insights_mcp.tools._common import Registrar

# Toolset name (used in AWS_MCP_TOOLSETS) -> module. Named after the AWS service.
TOOLSETS: dict[str, ModuleType] = {
    "sts": sts,
}

# Always registered, even when AWS_MCP_TOOLSETS picks other groups: the model needs to know
# which account and region it is in.
ALWAYS_ON = {"sts"}


def register_all(mcp: MCPServer, settings: Settings, audit: AuditLog | None = None) -> None:
    t = Registrar(mcp, settings, audit)
    selected = settings.toolset_list
    for name, module in TOOLSETS.items():
        if selected and name not in selected and name not in ALWAYS_ON:
            continue
        module.register(t)
