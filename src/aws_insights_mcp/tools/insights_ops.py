"""More insight tools: who changed it, wasted spend, database pressure, load balancer health.

Part of the `insights` tool group (see tools/__init__.py). Same conventions as insights.py:
a `verdict` plus evidence, and per-section `errors` instead of all-or-nothing failures.
"""

from __future__ import annotations

import datetime as dt
import re
import time
from collections import Counter
from typing import Any

from mcp.server.mcpserver import Context

from aws_insights_mcp.session import AwsSessions
from aws_insights_mcp.tools._common import Registrar, aws, clamp, now, run, time_range
from aws_insights_mcp.tools.cloudtrail import lookup
from aws_insights_mcp.tools.elb import find_lb, metric_dimension, target_health
from aws_insights_mcp.tools.insights import _Errors, _metric_stats, _period_for
from aws_insights_mcp.tools.rds import recent_events

# Approximate us-east-1 list prices (USD per month). Good enough to rank waste; not a bill.
EBS_GB_MONTH = {"gp3": 0.08, "gp2": 0.10, "io1": 0.125, "io2": 0.125, "st1": 0.045,
                "sc1": 0.015, "standard": 0.05}
SNAPSHOT_GB_MONTH = 0.05  # upper bound: snapshots are incremental
PUBLIC_IPV4_MONTH = 3.65  # USD 0.005 per hour
LB_MONTH = 16.43  # ALB/NLB hourly charge only, no LCUs
IDLE_CPU_PCT = 5.0
# Large-account limits for cost_find_waste: items scanned per category, load balancers checked
# (each costs 1 + target-group calls), and total wall time before remaining sections are skipped.
MAX_SCAN = 2000
MAX_LBS_CHECKED = 50
WASTE_TIME_BUDGET_S = 90
# "User initiated (2026-12-01 10:00:00 GMT)"; unparseable reasons count as long-stopped.
_STOPPED_AT_RX = re.compile(r"\((\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) (?:GMT|UTC)\)")


# ---- who changed it -------------------------------------------------------------------------

def _who_changed(sessions: AwsSessions, resource: str, start: dt.datetime, end: dt.datetime,
                 region: str | None) -> dict:
    events, more = lookup(sessions, region, start, end, resource=resource, limit=200)
    by_user: dict[str, dict] = {}
    for e in events:
        u = by_user.setdefault(e["user"] or "unknown", {"user": e["user"] or "unknown",
                                                         "changes": 0, "failed": 0,
                                                         "events": Counter(), "last": None})
        u["changes" if not e["error"] else "failed"] += 1
        u["events"][e["event"]] += 1
        u["last"] = u["last"] or e["time"]  # events come newest first
    users = sorted(by_user.values(), key=lambda u: -(u["changes"] + u["failed"]))
    for u in users:
        u["events"] = dict(u["events"].most_common(5))
    ok = [e for e in events if not e["error"]]
    failed = [e for e in events if e["error"]]
    if ok:
        last = ok[0]
        verdict = (f"Last change to '{resource}': {last['event']} by {last['user']} at "
                   f"{last['time'].isoformat(timespec='seconds') if last['time'] else '?'}"
                   + (f" from {last['source_ip']}" if last["source_ip"] else "")
                   + f". {len(ok)} changes by {len({e['user'] for e in ok})} identities in the "
                   "window.")
    else:
        verdict = (f"No successful changes to '{resource}' recorded by CloudTrail in the window. "
                   "Check the exact resource name/ID, widen `start`, or try another region; "
                   "CloudTrail events appear ~5 minutes after the call.")
    if failed:
        verdict += f" {len(failed)} failed attempts (e.g. {failed[0]['error']})."
    return {"resource": resource, "start": start, "end": end, "changes": len(ok),
            "failed_attempts": len(failed), "by_identity": users,
            "timeline": [{k: e[k] for k in ("time", "event", "user", "source_ip", "error",
                                            "request")} for e in events[:25]],
            "more": bool(more) or None, "verdict": verdict}


# ---- wasted spend ---------------------------------------------------------------------------

def _paginate(client: Any, op: str, key: str, errors: _Errors | None = None,
              max_items: int | None = None, **kw: Any) -> list[dict]:
    """Paginate up to `max_items` (default MAX_SCAN); note in `errors` when the cap was hit."""
    max_items = max_items or MAX_SCAN
    out = [x for p in client.get_paginator(op).paginate(
        **kw, PaginationConfig={"MaxItems": max_items}) for x in p.get(key, [])]
    if errors is not None and len(out) >= max_items:
        errors.items[f"{op}:capped"] = (f"Scanned only the first {max_items} results of {op}; "
                                        "findings may be incomplete.")
    return out


def _find_waste(sessions: AwsSessions, region: str | None, idle_days: int,
                check_instances: int, snapshot_age_days: int) -> dict:
    errors = _Errors()
    ec2 = sessions.client("ec2", region)
    findings: dict[str, list[dict]] = {}
    deadline = time.monotonic() + WASTE_TIME_BUDGET_S

    def section(name: str, fn: Any) -> list[dict]:
        if time.monotonic() > deadline:
            errors.items[name] = f"Skipped: the {WASTE_TIME_BUDGET_S} s time budget ran out."
            return []
        return errors.guard(name, fn, [])

    def volumes() -> list[dict]:
        vols = _paginate(ec2, "describe_volumes", "Volumes", errors,
                         Filters=[{"Name": "status", "Values": ["available"]}])
        return [{"volume_id": v["VolumeId"], "size_gb": v["Size"], "type": v["VolumeType"],
                 "created": v.get("CreateTime"),
                 "est_monthly_usd": round(v["Size"] * EBS_GB_MONTH.get(v["VolumeType"], 0.10),
                                          2)} for v in vols]

    findings["unattached_volumes"] = section("unattached_volumes", volumes)

    def addresses() -> list[dict]:
        return [{"public_ip": a.get("PublicIp"), "allocation_id": a.get("AllocationId"),
                 "est_monthly_usd": PUBLIC_IPV4_MONTH}
                for a in ec2.describe_addresses()["Addresses"]
                if not a.get("AssociationId") and not a.get("InstanceId")]

    findings["unused_elastic_ips"] = section("unused_elastic_ips", addresses)

    def stopped() -> list[dict]:
        out = []
        cutoff = now() - dt.timedelta(days=idle_days)
        for res in _paginate(ec2, "describe_instances", "Reservations", errors,
                             Filters=[{"Name": "instance-state-name", "Values": ["stopped"]}]):
            for i in res["Instances"]:
                m = _STOPPED_AT_RX.search(i.get("StateTransitionReason") or "")
                since = (dt.datetime.fromisoformat(m.group(1)).replace(tzinfo=dt.UTC)
                         if m else None)
                if since and since > cutoff:
                    continue
                vols = [b["Ebs"]["VolumeId"] for b in i.get("BlockDeviceMappings", [])
                        if "Ebs" in b]
                gb, cost = 0, 0.0
                if vols:
                    for v in ec2.describe_volumes(VolumeIds=vols)["Volumes"]:
                        gb += v["Size"]
                        cost += v["Size"] * EBS_GB_MONTH.get(v["VolumeType"], 0.10)
                name = next((t["Value"] for t in i.get("Tags", []) if t["Key"] == "Name"), None)
                out.append({"instance_id": i["InstanceId"], "name": name,
                            "type": i.get("InstanceType"), "stopped_since": since,
                            "attached_gb": gb, "est_monthly_usd": round(cost, 2)})
        return out

    findings["long_stopped_instances"] = section("long_stopped_instances", stopped)

    def snapshots() -> list[dict]:
        cutoff = now() - dt.timedelta(days=snapshot_age_days)
        old = [s for s in _paginate(ec2, "describe_snapshots", "Snapshots", errors,
                                          OwnerIds=["self"])
               if s.get("StartTime") and s["StartTime"] < cutoff]
        old.sort(key=lambda s: -s.get("VolumeSize", 0))
        return [{"snapshot_id": s["SnapshotId"], "size_gb": s.get("VolumeSize"),
                 "created": s.get("StartTime"), "description": (s.get("Description") or "")[:80]
                 or None,
                 "est_monthly_usd": round(s.get("VolumeSize", 0) * SNAPSHOT_GB_MONTH, 2)}
                for s in old]

    findings["old_snapshots"] = section("old_snapshots", snapshots)

    def idle_instances() -> list[dict]:
        reservations = _paginate(ec2, "describe_instances", "Reservations", errors, Filters=[
            {"Name": "instance-state-name", "Values": ["running"]}])
        running = [i for res in reservations for i in res["Instances"]]
        end = now()
        start = end - dt.timedelta(days=idle_days)
        out = []
        for i in running[:check_instances]:
            series = _metric_stats(sessions, region, "AWS/EC2", "CPUUtilization",
                                   {"InstanceId": i["InstanceId"]}, "Maximum", 86400,
                                   start, end)
            if series and max(v for _, v in series) < IDLE_CPU_PCT:
                name = next((t["Value"] for t in i.get("Tags", []) if t["Key"] == "Name"),
                            None)
                out.append({"instance_id": i["InstanceId"], "name": name,
                            "type": i.get("InstanceType"),
                            "max_cpu_pct": round(max(v for _, v in series), 2),
                            "note": "Stop, downsize or move to a burstable type."})
        if len(running) > check_instances:
            errors.items["idle_instances"] = (f"Checked the first {check_instances} of "
                                              f"{len(running)} running instances.")
        return out

    findings["idle_instances"] = section("idle_instances", idle_instances)

    def idle_lbs() -> list[dict]:
        elb = sessions.client("elbv2", region)
        out = []
        lbs = _paginate(elb, "describe_load_balancers", "LoadBalancers", errors)
        if len(lbs) > MAX_LBS_CHECKED:
            errors.items["load_balancers_without_targets:capped"] = (
                f"Checked the first {MAX_LBS_CHECKED} of {len(lbs)} load balancers.")
        for lb in lbs[:MAX_LBS_CHECKED]:
            tgs = elb.describe_target_groups(LoadBalancerArn=lb["LoadBalancerArn"])[
                "TargetGroups"]
            registered = sum(len(target_health(elb, tg["TargetGroupArn"])["targets"])
                             for tg in tgs)
            if registered == 0:
                out.append({"name": lb["LoadBalancerName"], "type": lb.get("Type"),
                            "target_groups": len(tgs), "est_monthly_usd": LB_MONTH})
        return out

    findings["load_balancers_without_targets"] = section("load_balancers_without_targets",
                                                         idle_lbs)

    totals = {k: round(sum(x.get("est_monthly_usd", 0) for x in v), 2)
              for k, v in findings.items()}
    total = round(sum(totals.values()), 2)
    counts = {k: len(v) for k, v in findings.items() if v}
    ranked = sorted(((k, v) for k, v in totals.items() if v), key=lambda kv: -kv[1])
    verdict = (f"Found {sum(counts.values())} likely-wasteful resources, about USD {total}/month "
               "(approximate list prices)." if counts else "No obvious waste found.")
    if ranked:
        verdict += " Biggest: " + ", ".join(f"{k.replace('_', ' ')} ~USD {v}"
                                            for k, v in ranked[:3]) + "."
    if findings["idle_instances"]:
        verdict += (f" {len(findings['idle_instances'])} running instances never went above "
                    f"{IDLE_CPU_PCT}% CPU in {idle_days} days.")
    return {"region": sessions.resolve_region(region), "est_monthly_savings_usd": total,
            "by_category_usd": totals, "counts": counts,
            "findings": {k: v[:25] for k, v in findings.items()},
            "verdict": verdict,
            "note": "Estimates use us-east-1 list prices and skip discounts; verify before "
                    "deleting anything. Nothing was changed.",
            "errors": errors.items or None}


# ---- rds ------------------------------------------------------------------------------------

_RDS_METRICS = [  # (metric, statistic)
    ("CPUUtilization", "Average"), ("CPUUtilization", "Maximum"),
    ("DatabaseConnections", "Maximum"), ("FreeableMemory", "Minimum"),
    ("FreeStorageSpace", "Minimum"), ("ReadLatency", "Maximum"), ("WriteLatency", "Maximum"),
    ("DiskQueueDepth", "Maximum"), ("ReadIOPS", "Average"), ("WriteIOPS", "Average"),
    ("ReplicaLag", "Maximum"), ("BurstBalance", "Minimum"), ("CPUCreditBalance", "Minimum"),
]


def _analyze_rds(sessions: AwsSessions, db_id: str, start: dt.datetime, end: dt.datetime,
                 region: str | None) -> dict:
    errors = _Errors()
    rds = sessions.client("rds", region)
    d = rds.describe_db_instances(DBInstanceIdentifier=db_id)["DBInstances"][0]
    period = _period_for(start, end)
    m: dict[str, float] = {}
    for metric, stat in _RDS_METRICS:
        series = errors.guard(f"metric:{metric}", lambda metric=metric, stat=stat: _metric_stats(
            sessions, region, "AWS/RDS", metric, {"DBInstanceIdentifier": db_id}, stat, period,
            start, end), [])
        if series:
            vals = [v for _, v in series]
            agg = {"Average": sum(vals) / len(vals), "Maximum": max(vals),
                   "Minimum": min(vals)}[stat]
            m[f"{metric}_{stat.lower()}"] = round(agg, 4)
    flags = []
    if m.get("CPUUtilization_maximum", 0) >= 90 or m.get("CPUUtilization_average", 0) >= 80:
        flags.append(f"CPU high (avg {m.get('CPUUtilization_average')}%, max "
                     f"{m.get('CPUUtilization_maximum')}%)")
    alloc = (d.get("AllocatedStorage") or 0) * 1024 ** 3
    if alloc and "FreeStorageSpace_minimum" in m and m["FreeStorageSpace_minimum"] < 0.1 * alloc:
        flags.append(f"storage almost full ({m['FreeStorageSpace_minimum'] / 1024 ** 3:.1f} GB "
                     f"free of {d['AllocatedStorage']} GB)")
    if m.get("FreeableMemory_minimum", 1e12) < 256 * 1024 ** 2:
        flags.append(f"low memory ({m['FreeableMemory_minimum'] / 1024 ** 2:.0f} MB free)")
    for k in ("ReadLatency_maximum", "WriteLatency_maximum"):
        if m.get(k, 0) > 0.02:
            flags.append(f"{k.split('_')[0]} up to {m[k] * 1000:.0f} ms")
    if m.get("DiskQueueDepth_maximum", 0) > 5:
        flags.append(f"disk queue depth up to {m['DiskQueueDepth_maximum']:.0f} (I/O bound)")
    if "BurstBalance_minimum" in m and m["BurstBalance_minimum"] < 20:
        flags.append(f"gp2/burst I/O credits low ({m['BurstBalance_minimum']:.0f}%)")
    if "CPUCreditBalance_minimum" in m and m["CPUCreditBalance_minimum"] < 20:
        flags.append(f"CPU credits low ({m['CPUCreditBalance_minimum']:.0f}) on burstable class")
    if m.get("ReplicaLag_maximum", 0) > 30:
        flags.append(f"replica lag up to {m['ReplicaLag_maximum']:.0f} s")
    events = errors.guard("events", lambda: recent_events(rds, "db-instance", db_id), [])
    notable = [e for e in events if re.search(r"fail|reboot|restart|low|storage|error",
                                              e["message"] or "", re.IGNORECASE)]
    verdict = (f"'{db_id}' ({d.get('Engine')} {d.get('DBInstanceClass')}, "
               f"{d.get('DBInstanceStatus')}): "
               + ("; ".join(flags) if flags else "no obvious resource pressure in the window"))
    if notable:
        verdict += f". Recent event: {notable[-1]['message']}"
    if not m:
        verdict += ". No metrics returned (new instance, wrong region, or missing permission)"
    return {"db_instance": db_id, "engine": d.get("Engine"), "class": d.get("DBInstanceClass"),
            "status": d.get("DBInstanceStatus"), "multi_az": d.get("MultiAZ"),
            "window": {"start": start, "end": end, "period": period}, "metrics": m,
            "flags": flags, "events_24h": events,
            "pending_changes": d.get("PendingModifiedValues"),
            "performance_insights": d.get("PerformanceInsightsEnabled"),
            "verdict": verdict + ".", "errors": errors.items or None}


# ---- load balancer --------------------------------------------------------------------------

def _analyze_lb(sessions: AwsSessions, name: str, start: dt.datetime, end: dt.datetime,
                region: str | None) -> dict:
    errors = _Errors()
    elb = sessions.client("elbv2", region)
    lb = find_lb(elb, name)
    groups = []
    reasons: Counter[str] = Counter()
    for tg in elb.describe_target_groups(LoadBalancerArn=lb["LoadBalancerArn"])["TargetGroups"]:
        th = errors.guard(f"health:{tg['TargetGroupName']}",
                          lambda tg=tg: target_health(elb, tg["TargetGroupArn"]),
                          {"states": {}, "targets": []})
        for x in th["targets"]:
            if x["state"] != "healthy":
                reasons[f"{x['reason'] or x['state']}: {x['description'] or ''}".strip(": ")] += 1
        groups.append({"name": tg["TargetGroupName"], "states": th["states"],
                       "health_check_path": tg.get("HealthCheckPath"),
                       "unhealthy": [x for x in th["targets"] if x["state"] != "healthy"][:10]})
    metrics: dict[str, float] = {}
    if lb.get("Type") == "application":
        dim = {"LoadBalancer": metric_dimension(lb["LoadBalancerArn"])}
        period = _period_for(start, end)
        for metric, stat in [("RequestCount", "Sum"), ("HTTPCode_ELB_5XX_Count", "Sum"),
                             ("HTTPCode_Target_5XX_Count", "Sum"),
                             ("HTTPCode_ELB_4XX_Count", "Sum"),
                             ("RejectedConnectionCount", "Sum"),
                             ("TargetResponseTime", "p99")]:
            series = errors.guard(f"metric:{metric}", lambda metric=metric, stat=stat:
                                  _metric_stats(sessions, region, "AWS/ApplicationELB", metric,
                                                dim, stat, period, start, end), [])
            if series:
                vals = [v for _, v in series]
                metrics[metric] = round(sum(vals) if stat == "Sum" else max(vals), 4)
    req = metrics.get("RequestCount", 0)
    elb5, tgt5 = metrics.get("HTTPCode_ELB_5XX_Count", 0), metrics.get(
        "HTTPCode_Target_5XX_Count", 0)
    unhealthy = sum(n for g in groups for s, n in g["states"].items() if s != "healthy")
    healthy = sum(g["states"].get("healthy", 0) for g in groups)
    parts = [f"'{lb['LoadBalancerName']}' ({lb.get('Type')}): {healthy} healthy / "
             f"{unhealthy} not healthy targets"]
    if reasons:
        parts.append(f"; top reason: {reasons.most_common(1)[0][0]}")
    if req:
        parts.append(f"; {int(req)} requests, 5xx {100 * (elb5 + tgt5) / req:.2f}% "
                     f"(load balancer {int(elb5)}, targets {int(tgt5)})")
        if elb5 > tgt5:
            parts.append(". Most 5xx come from the load balancer itself (502/503/504: no "
                         "healthy targets, timeouts or connection resets)")
        elif tgt5:
            parts.append(". Most 5xx come from the application (check its logs)")
    if "TargetResponseTime" in metrics:
        parts.append(f"; p99 response time {metrics['TargetResponseTime'] * 1000:.0f} ms")
    if not groups:
        parts.append("; no target groups attached")
    return {"load_balancer": lb["LoadBalancerName"], "type": lb.get("Type"),
            "state": lb.get("State", {}).get("Code"),
            "window": {"start": start, "end": end}, "target_groups": groups,
            "unhealthy_reasons": dict(reasons.most_common(5)), "metrics": metrics,
            "verdict": "".join(parts) + ".", "errors": errors.items or None}


# ---- registration ---------------------------------------------------------------------------

def register(t: Registrar) -> None:
    @t.read
    async def cloudtrail_who_changed(ctx: Context, resource: str, start: str = "7d",
                                     end: str = "", region: str = "") -> dict:
        """Who changed this resource, and when? `resource` is a name or ID as CloudTrail records
        it (e.g. 'sg-0abc123', 'my-bucket', 'i-0abc', a role name). Returns the latest change,
        changes grouped by identity, failed attempts and a timeline (last 90 days max)."""
        t_start, t_end = time_range(start, end, "7d")
        return await run(lambda: _who_changed(aws(ctx), resource, t_start, t_end, region))

    @t.read
    async def cost_find_waste(ctx: Context, region: str = "", idle_days: int = 7,
                              snapshot_age_days: int = 180, check_instances: int = 30) -> dict:
        """Find likely wasted spend in a region: unattached EBS volumes, unused Elastic IPs,
        instances stopped > `idle_days` (still paying for disks), snapshots older than
        `snapshot_age_days`, running instances whose CPU never passed 5% in `idle_days`
        (checks up to `check_instances`), and load balancers without targets. Estimates use
        approximate list prices. Read-only: nothing is deleted."""
        return await run(lambda: _find_waste(aws(ctx), region, clamp(idle_days, 90),
                                             clamp(check_instances, 100, 0),
                                             clamp(snapshot_age_days, 3650)))

    @t.read
    async def rds_analyze_performance(ctx: Context, db_instance_id: str, start: str = "3h",
                                      end: str = "", region: str = "") -> dict:
        """Is the database the bottleneck? CPU, connections, memory, free storage, read/write
        latency, disk queue depth, IOPS, burst/CPU credits and replica lag for the window,
        flags for anything under pressure, and recent RDS events (failovers, reboots)."""
        t_start, t_end = time_range(start, end, "3h")
        return await run(lambda: _analyze_rds(aws(ctx), db_instance_id, t_start, t_end, region))

    @t.read
    async def elb_analyze_health(ctx: Context, name: str, start: str = "1h", end: str = "",
                                 region: str = "") -> dict:
        """Why is this load balancer returning errors? Target health per target group with
        AWS's reasons, and (for ALBs) requests, 5xx split between load balancer and targets,
        4xx, rejected connections and p99 response time for the window."""
        t_start, t_end = time_range(start, end, "1h")
        return await run(lambda: _analyze_lb(aws(ctx), name, t_start, t_end, region))
