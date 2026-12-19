"""IAM (read-only): roles and policy simulation ("can this identity do X?")."""

from __future__ import annotations

import re

from mcp.server.mcpserver import Context

from aws_insights_mcp.session import AwsError
from aws_insights_mcp.tools._common import Registrar, aws, run

_ASSUMED_RX = re.compile(r"^arn:(aws[a-z-]*):sts::(\d{12}):assumed-role/([^/]+)/.+$")
MAX_ACTIONS = 20


def register(t: Registrar) -> None:
    @t.read
    async def iam_get_role(ctx: Context, role_name: str) -> dict:
        """One IAM role: trust policy (who can assume it), attached managed policies, inline
        policy names, max session duration, permissions boundary and when it was last used."""

        def work() -> dict:
            iam = aws(ctx).global_client("iam")
            r = iam.get_role(RoleName=role_name)["Role"]
            attached = [p for page in iam.get_paginator("list_attached_role_policies")
                        .paginate(RoleName=role_name) for p in page["AttachedPolicies"]]
            inline = [n for page in iam.get_paginator("list_role_policies")
                      .paginate(RoleName=role_name) for n in page["PolicyNames"]]
            last = r.get("RoleLastUsed", {})
            return {
                "name": r["RoleName"], "arn": r["Arn"], "path": r.get("Path"),
                "created": r.get("CreateDate"), "description": r.get("Description"),
                "max_session_seconds": r.get("MaxSessionDuration"),
                "trust_policy": r.get("AssumeRolePolicyDocument"),
                "attached_policies": [{"name": p["PolicyName"], "arn": p["PolicyArn"]}
                                      for p in attached],
                "inline_policies": inline,
                "permissions_boundary": r.get("PermissionsBoundary", {})
                .get("PermissionsBoundaryArn"),
                "last_used": last.get("LastUsedDate"), "last_used_region": last.get("Region"),
            }

        return await run(work)

    @t.read
    async def iam_simulate_policy(ctx: Context, actions: list[str],
                                  resources: list[str] | None = None,
                                  principal_arn: str = "") -> dict:
        """Check whether an IAM user/role may perform `actions` (e.g. ['s3:GetObject']) on
        `resources` (ARNs, default '*'), using IAM's policy simulator. Default principal: the
        identity this server runs as. Explains 'Access denied' errors without trying the call."""
        if not actions:
            raise AwsError("Pass at least one action, e.g. ['ec2:DescribeInstances'].")
        if len(actions) > MAX_ACTIONS:
            raise AwsError(f"At most {MAX_ACTIONS} actions per call.")

        def work() -> dict:
            sessions = aws(ctx)
            iam = sessions.global_client("iam")
            arn = principal_arn or sessions.identity()["arn"]
            m = _ASSUMED_RX.match(arn)
            if m:  # STS session ARN -> the role's IAM ARN (with its real path)
                arn = iam.get_role(RoleName=m.group(3))["Role"]["Arn"]
            if ":root" in arn:
                raise AwsError("The account root user can't be simulated; it is allowed "
                               "everything except what SCPs deny.")
            r = iam.simulate_principal_policy(PolicySourceArn=arn, ActionNames=actions,
                                              ResourceArns=resources or ["*"])
            results = [{
                "action": e["EvalActionName"], "resource": e.get("EvalResourceName"),
                "decision": e["EvalDecision"],
                "matched_statements": [s.get("SourcePolicyId") for s in
                                       e.get("MatchedStatements", [])],
                "missing_context_keys": e.get("MissingContextValues"),
                "blocked_by_org_scp": (not e.get("OrganizationsDecisionDetail", {})
                                       .get("AllowedByOrganizations", True)) or None,
                "blocked_by_boundary": (not e.get("PermissionsBoundaryDecisionDetail", {})
                                        .get("AllowedByPermissionsBoundary", True)) or None,
            } for e in r.get("EvaluationResults", [])]
            return {"principal": arn, "all_allowed": all(x["decision"] == "allowed"
                                                         for x in results),
                    "results": results}

        return await run(work)
