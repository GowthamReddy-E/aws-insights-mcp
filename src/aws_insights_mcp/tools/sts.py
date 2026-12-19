"""Identity: who the server is acting as, and what it is allowed to touch."""

from __future__ import annotations

from mcp.server.mcpserver import Context

from aws_insights_mcp.tools._common import Registrar, app, run


def register(t: Registrar) -> None:
    @t.read
    async def sts_whoami(ctx: Context, region: str = "") -> dict:
        """Show the AWS identity the server uses (account, ARN), the default region, and the
        safety settings (read-only mode, allowed regions/accounts). Call this first when
        unsure which account or region you are looking at."""
        a = app(ctx)
        s = a.settings

        def work() -> dict:
            resolved = a.aws.resolve_region(region)
            ident = a.aws.identity(resolved)
            return {
                **ident,
                "region": resolved,
                "default_region": a.aws.default_region,
                "profile": s.aws_mcp_profile or a.aws.session().profile_name,
                "assumed_role": s.aws_mcp_assume_role_arn,
                "read_only": s.aws_mcp_read_only,
                "allowed_regions": s.allowed_regions,
                "allowed_accounts": sorted(s.allowed_accounts),
            }

        return await run(work)
