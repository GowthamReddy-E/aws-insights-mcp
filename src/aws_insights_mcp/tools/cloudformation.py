"""CloudFormation: stacks, their resources and events."""

from __future__ import annotations

from collections import Counter

from mcp.server.mcpserver import Context

from aws_insights_mcp.tools._common import Registrar, aws, clamp, page, run, tags_dict

_ACTIVE = [
    "CREATE_IN_PROGRESS", "CREATE_FAILED", "CREATE_COMPLETE", "ROLLBACK_IN_PROGRESS",
    "ROLLBACK_FAILED", "ROLLBACK_COMPLETE", "DELETE_IN_PROGRESS", "DELETE_FAILED",
    "UPDATE_IN_PROGRESS", "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS", "UPDATE_COMPLETE",
    "UPDATE_FAILED", "UPDATE_ROLLBACK_IN_PROGRESS", "UPDATE_ROLLBACK_FAILED",
    "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS", "UPDATE_ROLLBACK_COMPLETE",
    "REVIEW_IN_PROGRESS", "IMPORT_IN_PROGRESS", "IMPORT_COMPLETE",
    "IMPORT_ROLLBACK_IN_PROGRESS", "IMPORT_ROLLBACK_FAILED", "IMPORT_ROLLBACK_COMPLETE",
]
_PROBLEM = [s for s in _ACTIVE if "FAILED" in s or "ROLLBACK" in s]


def _event(e: dict) -> dict:
    return {"time": e.get("Timestamp"), "resource": e.get("LogicalResourceId"),
            "type": e.get("ResourceType"), "status": e.get("ResourceStatus"),
            "reason": e.get("ResourceStatusReason"),
            "physical_id": e.get("PhysicalResourceId")}


def register(t: Registrar) -> None:
    @t.read
    async def cloudformation_list_stacks(
        ctx: Context, status: str = "active", contains: str = "", region: str = "",
        next_token: str = "",
    ) -> dict:
        """List stacks. `status`: 'active' (default, all but deleted), 'problem' (failed or
        rolled back), 'all', or one exact status like UPDATE_ROLLBACK_COMPLETE. `contains`
        filters by a substring of the stack name."""
        mode = status.strip()
        filt = {"active": _ACTIVE, "problem": _PROBLEM, "all": None}.get(mode.lower(),
                                                                          [mode.upper()])

        def work() -> dict:
            kw: dict = {}
            if filt:
                kw["StackStatusFilter"] = filt
            if next_token:
                kw["NextToken"] = next_token
            r = aws(ctx).client("cloudformation", region).list_stacks(**kw)
            items = [{"name": s["StackName"], "status": s.get("StackStatus"),
                      "reason": s.get("StackStatusReason"), "created": s.get("CreationTime"),
                      "updated": s.get("LastUpdatedTime"),
                      "drift": s.get("DriftInformation", {}).get("StackDriftStatus"),
                      "parent": s.get("ParentId")}
                     for s in r.get("StackSummaries", [])
                     if contains.lower() in s["StackName"].lower()]
            return page(items, r.get("NextToken"))

        return await run(work)

    @t.read
    async def cloudformation_get_stack(ctx: Context, stack: str, region: str = "") -> dict:
        """One stack: status and reason, parameters (NoEcho values stay masked), outputs,
        tags, drift status and a count of its resources by status."""

        def work() -> dict:
            cfn = aws(ctx).client("cloudformation", region)
            s = cfn.describe_stacks(StackName=stack)["Stacks"][0]
            statuses: Counter[str] = Counter()
            failed = []
            for p in cfn.get_paginator("list_stack_resources").paginate(StackName=stack):
                for res in p["StackResourceSummaries"]:
                    statuses[res["ResourceStatus"]] += 1
                    if "FAILED" in res["ResourceStatus"]:
                        failed.append({"resource": res["LogicalResourceId"],
                                       "type": res["ResourceType"],
                                       "status": res["ResourceStatus"],
                                       "reason": res.get("ResourceStatusReason")})
            return {
                "name": s["StackName"], "id": s["StackId"], "status": s.get("StackStatus"),
                "reason": s.get("StackStatusReason"), "description": s.get("Description"),
                "created": s.get("CreationTime"), "updated": s.get("LastUpdatedTime"),
                "termination_protection": s.get("EnableTerminationProtection"),
                "drift": s.get("DriftInformation", {}).get("StackDriftStatus"),
                "role": s.get("RoleARN"), "parent": s.get("ParentId"),
                "parameters": {p["ParameterKey"]: p.get("ResolvedValue", p.get("ParameterValue"))
                               for p in s.get("Parameters", [])},
                "outputs": {o["OutputKey"]: o.get("OutputValue") for o in s.get("Outputs", [])},
                "tags": tags_dict(s.get("Tags")),
                "resources_by_status": dict(statuses),
                "failed_resources": failed[:20],
            }

        return await run(work)

    @t.read
    async def cloudformation_list_stack_events(
        ctx: Context, stack: str, failed_only: bool = False, region: str = "",
        limit: int = 50, next_token: str = "",
    ) -> dict:
        """Stack events, newest first. `failed_only` keeps *_FAILED events, which carry the
        real error reason (the oldest failure is usually the root cause)."""
        n = clamp(limit, 500)

        def work() -> dict:
            cfn = aws(ctx).client("cloudformation", region)
            items: list[dict] = []
            token = next_token or None
            while len(items) < n:
                kw: dict = {"StackName": stack}
                if token:
                    kw["NextToken"] = token
                r = cfn.describe_stack_events(**kw)
                evs = [_event(e) for e in r.get("StackEvents", [])]
                if failed_only:
                    evs = [e for e in evs if "FAILED" in (e["status"] or "")]
                items += evs
                token = r.get("NextToken")
                if not token or not failed_only:
                    break  # unfiltered: one API page per call keeps next_token exact
            omitted = len(items) - n
            # Events beyond `limit` in the last API page are skipped by next_token: say so.
            return page(items[:n], token, stack=stack,
                        omitted=omitted if omitted > 0 else None,
                        hint=f"{omitted} older events in this page were cut; raise `limit` to "
                        "see them." if omitted > 0 else None)

        return await run(work)
