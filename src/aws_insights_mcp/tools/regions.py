"""Regions: which regions exist / are enabled, and where a service is available."""

from __future__ import annotations

import re

from mcp.server.mcpserver import Context

from aws_insights_mcp.session import AwsError
from aws_insights_mcp.tools._common import Registrar, aws, run

# AWS's public SSM parameters describing its own infrastructure (no account data).
_INFRA = "/aws/service/global-infrastructure/services/{service}"
_SERVICE_RX = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")


def register(t: Registrar) -> None:
    @t.read
    async def aws_list_regions(ctx: Context, enabled_only: bool = False) -> dict:
        """AWS regions with their opt-in status for this account ('opt-in-not-required' and
        'opted-in' are usable; 'not-opted-in' must be enabled first). `allowed` shows whether
        this server may use the region (AWS_MCP_ALLOWED_REGIONS)."""

        def work() -> dict:
            r = aws(ctx).client("ec2").describe_regions(AllRegions=not enabled_only)
            allowed = aws(ctx).settings.allowed_regions
            items = sorted(({"region": x["RegionName"], "opt_in_status": x.get("OptInStatus"),
                             "allowed": (x["RegionName"] in allowed) if allowed else True}
                            for x in r["Regions"]), key=lambda x: x["region"])
            return {"count": len(items), "default_region": aws(ctx).default_region,
                    "items": items}

        return await run(work)

    @t.read
    async def aws_get_regional_availability(ctx: Context, service: str,
                                            regions: list[str] | None = None) -> dict:
        """Regions where an AWS service is available, from AWS's public infrastructure data.
        `service` is AWS's short code, usually the boto3 name ('ec2', 'bedrock', 'lambda',
        'dynamodb'). With `regions`, answers yes/no for just those."""
        service = service.strip().lower()
        if not _SERVICE_RX.match(service):
            raise AwsError(f"Not an AWS service code: '{service}' (e.g. 'bedrock').")

        def work() -> dict:
            ssm = aws(ctx).client("ssm")
            base = _INFRA.format(service=service)
            available: list[str] = []
            kw: dict = {"Path": f"{base}/regions"}
            while True:
                r = ssm.get_parameters_by_path(**kw)
                available += [p["Value"] for p in r.get("Parameters", [])]
                if not r.get("NextToken"):
                    break
                kw["NextToken"] = r["NextToken"]
            if not available:
                raise AwsError(f"No availability data for service '{service}'. Check the code "
                               "(e.g. 'ec2', 'bedrock', 'dynamodb').")
            try:
                long_name = ssm.get_parameter(Name=f"{base}/longName")["Parameter"]["Value"]
            except Exception:  # noqa: BLE001 - the name is a nice-to-have
                long_name = None
            available.sort()
            out: dict = {"service": service, "name": long_name, "region_count": len(available)}
            if regions:
                wanted = [x.strip().lower() for x in regions if x.strip()]
                out["requested"] = {x: x in available for x in wanted}
            else:
                out["regions"] = available
            return out

        return await run(work)
