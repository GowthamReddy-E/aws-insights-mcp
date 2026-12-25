"""ECS: clusters, services, deployments and tasks; scaling a service in write mode."""

from __future__ import annotations

from mcp.server.mcpserver import Context

from aws_insights_mcp.session import AwsError
from aws_insights_mcp.tools._common import Registrar, aws, clamp, page, run

MAX_EVENTS = 15
MAX_CLUSTERS = 500
MAX_DESIRED_COUNT = 1000


def _short(arn: str | None) -> str | None:
    """'arn:aws:ecs:...:task-definition/web:42' -> 'web:42'."""
    return arn.rsplit("/", 1)[-1] if arn else arn


def _deployment(d: dict) -> dict:
    return {"id": d.get("id"), "status": d.get("status"), "task_definition":
            _short(d.get("taskDefinition")), "desired": d.get("desiredCount"),
            "running": d.get("runningCount"), "pending": d.get("pendingCount"),
            "failed_tasks": d.get("failedTasks"), "rollout": d.get("rolloutState"),
            "rollout_reason": d.get("rolloutStateReason"), "created": d.get("createdAt"),
            "updated": d.get("updatedAt")}


def _service(s: dict) -> dict:
    return {"name": s["serviceName"], "status": s.get("status"),
            "desired": s.get("desiredCount"), "running": s.get("runningCount"),
            "pending": s.get("pendingCount"),
            "launch_type": s.get("launchType") or (
                "capacity-provider" if s.get("capacityProviderStrategy") else None),
            "task_definition": _short(s.get("taskDefinition")),
            "deployments": len(s.get("deployments", [])),
            "rollout": next((d.get("rolloutState") for d in s.get("deployments", [])
                             if d.get("status") == "PRIMARY"), None)}


def _task(t: dict) -> dict:
    return {
        "task_id": _short(t["taskArn"]), "last_status": t.get("lastStatus"),
        "desired_status": t.get("desiredStatus"), "health": t.get("healthStatus"),
        "task_definition": _short(t.get("taskDefinitionArn")), "group": t.get("group"),
        "started": t.get("startedAt"), "stopped": t.get("stoppedAt"),
        "stop_code": t.get("stopCode"), "stopped_reason": t.get("stoppedReason"),
        "containers": [{"name": c.get("name"), "status": c.get("lastStatus"),
                        "exit_code": c.get("exitCode"), "reason": c.get("reason"),
                        "health": c.get("healthStatus")} for c in t.get("containers", [])],
    }


def register(t: Registrar) -> None:
    @t.read
    async def ecs_list_clusters(ctx: Context, region: str = "") -> dict:
        """List ECS clusters with service/task counts."""

        def work() -> dict:
            ecs = aws(ctx).client("ecs", region)
            arns = [a for p in ecs.get_paginator("list_clusters").paginate(
                PaginationConfig={"MaxItems": MAX_CLUSTERS}) for a in p["clusterArns"]]
            items = []
            for i in range(0, len(arns), 100):
                for c in ecs.describe_clusters(clusters=arns[i:i + 100])["clusters"]:
                    items.append({"name": c["clusterName"], "status": c.get("status"),
                                  "services": c.get("activeServicesCount"),
                                  "running_tasks": c.get("runningTasksCount"),
                                  "pending_tasks": c.get("pendingTasksCount")})
            return page(items, None, truncated=len(arns) >= MAX_CLUSTERS or None)

        return await run(work)

    @t.read
    async def ecs_list_services(ctx: Context, cluster: str, region: str = "", limit: int = 50,
                                next_token: str = "") -> dict:
        """List services in a cluster: desired/running/pending counts, task definition and the
        primary deployment's rollout state (IN_PROGRESS, COMPLETED, FAILED)."""

        def work() -> dict:
            ecs = aws(ctx).client("ecs", region)
            kw: dict = {"cluster": cluster, "maxResults": clamp(limit, 100)}
            if next_token:
                kw["nextToken"] = next_token
            r = ecs.list_services(**kw)
            arns = r.get("serviceArns", [])
            items = []
            for i in range(0, len(arns), 10):  # DescribeServices takes 10 at a time
                items += [_service(s) for s in
                          ecs.describe_services(cluster=cluster, services=arns[i:i + 10])
                          ["services"]]
            return page(items, r.get("nextToken"), cluster=cluster)

        return await run(work)

    @t.read
    async def ecs_get_service(ctx: Context, cluster: str, service: str,
                              region: str = "") -> dict:
        """One ECS service: deployments (with rollout state), recent service events, load
        balancers and network settings."""

        def work() -> dict:
            r = aws(ctx).client("ecs", region).describe_services(cluster=cluster,
                                                                 services=[service])
            if not r.get("services"):
                reason = (r.get("failures") or [{}])[0].get("reason", "MISSING")
                raise AwsError(f"Service '{service}' not found in cluster '{cluster}' "
                               f"({reason}).")
            s = r["services"][0]
            net = s.get("networkConfiguration", {}).get("awsvpcConfiguration", {})
            return {
                **_service(s), "cluster": cluster, "created": s.get("createdAt"),
                "deployments": [_deployment(d) for d in s.get("deployments", [])],
                "circuit_breaker": s.get("deploymentConfiguration", {})
                .get("deploymentCircuitBreaker"),
                "load_balancers": [{"target_group": lb.get("targetGroupArn"),
                                    "container": lb.get("containerName"),
                                    "port": lb.get("containerPort")}
                                   for lb in s.get("loadBalancers", [])],
                "subnets": net.get("subnets"), "security_groups": net.get("securityGroups"),
                "events": [{"time": e.get("createdAt"), "message": e.get("message")}
                           for e in s.get("events", [])[:MAX_EVENTS]],
            }

        return await run(work)

    @t.read
    async def ecs_list_tasks(ctx: Context, cluster: str, service: str = "",
                             status: str = "RUNNING", region: str = "",
                             limit: int = 20) -> dict:
        """Tasks in a cluster (optionally one service) with container status, exit codes and
        stop reasons. Use status='STOPPED' to see why tasks died (kept ~1 hour by ECS)."""

        def work() -> dict:
            ecs = aws(ctx).client("ecs", region)
            kw: dict = {"cluster": cluster, "desiredStatus": status.upper(),
                        "maxResults": clamp(limit, 100)}
            if service:
                kw["serviceName"] = service
            arns = ecs.list_tasks(**kw).get("taskArns", [])
            if not arns:
                return page([], None, cluster=cluster)
            tasks = ecs.describe_tasks(cluster=cluster, tasks=arns)["tasks"]
            tasks.sort(key=lambda x: str(x.get("stoppedAt") or x.get("startedAt") or ""),
                       reverse=True)
            return page([_task(x) for x in tasks], None, cluster=cluster)

        return await run(work)

    @t.write
    async def ecs_update_service_count(ctx: Context, cluster: str, service: str,
                                       desired_count: int, region: str = "") -> dict:
        """Scale an ECS service to `desired_count` tasks (0 stops all tasks; max 1000). Only the
        count changes, not the task definition. Follow the rollout with ecs_get_service."""
        if not 0 <= desired_count <= MAX_DESIRED_COUNT:
            raise AwsError(f"`desired_count` must be between 0 and {MAX_DESIRED_COUNT}.")

        def work() -> dict:
            ecs = aws(ctx).client("ecs", region)
            before = ecs.describe_services(cluster=cluster, services=[service]).get("services")
            if not before:
                raise AwsError(f"Service '{service}' not found in cluster '{cluster}'.")
            s = ecs.update_service(cluster=cluster, service=service,
                                   desiredCount=desired_count)["service"]
            return {"cluster": cluster, "service": s["serviceName"],
                    "previous_desired_count": before[0].get("desiredCount"),
                    "desired_count": s.get("desiredCount"), "running_count": s.get("runningCount"),
                    "status": s.get("status")}

        return await run(work)
