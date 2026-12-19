"""Insight tools: one call that gathers everything needed to answer "why?".

Each tool combines several read calls and returns a short `verdict` plus the evidence. Parts that
fail (e.g. a missing permission for target health) are reported in `errors` instead of failing
the whole call.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from collections.abc import Callable
from typing import Any

from mcp.server.mcpserver import Context

from aws_insights_mcp.session import AwsError, AwsSessions, explain
from aws_insights_mcp.tools._common import Registrar, aws, clamp, now, parse_time, run, time_range
from aws_insights_mcp.tools.cloudformation import _event
from aws_insights_mcp.tools.cloudwatch import _alarm
from aws_insights_mcp.tools.ecs import _deployment, _short, _task

ERROR_PATTERN = '?ERROR ?Error ?error ?Exception ?FATAL ?Traceback ?"Task timed out" ?panic'
_NOISE_RX = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|0x[0-9a-f]+|\d+",
    re.IGNORECASE,
)
_CHILD_ALARM_RX = re.compile(r'(?:ALARM|OK|INSUFFICIENT_DATA)\(\s*"?([^")]+?)"?\s*\)')
_PROBLEM_EVENT_RX = re.compile(r"unable|fail|unhealthy|error|insufficient|stopped|denied",
                               re.IGNORECASE)
_CANCELLED_RX = re.compile(r"cancel", re.IGNORECASE)
MAX_NESTED_DEPTH = 3


class _Errors:
    """Collects per-section failures so one denied call doesn't hide the rest."""

    def __init__(self) -> None:
        self.items: dict[str, str] = {}

    def guard(self, section: str, fn: Callable[[], Any], default: Any = None) -> Any:
        try:
            return fn()
        except Exception as e:  # noqa: BLE001 - explain() re-raises programming errors
            self.items[section] = str(explain(e))
            return default


def _ms(t: dt.datetime) -> int:
    return int(t.timestamp() * 1000)


def _group_messages(messages: list[str], top: int = 5) -> list[dict]:
    """Group log lines that differ only by numbers/IDs; most frequent first."""
    groups: dict[str, dict] = {}
    for m in messages:
        key = _NOISE_RX.sub("#", m.strip())[:200]
        g = groups.setdefault(key, {"count": 0, "sample": m.strip()[:500]})
        g["count"] += 1
    return sorted(groups.values(), key=lambda g: -g["count"])[:top]


def _search_errors(sessions: AwsSessions, region: str | None, log_group: str,
                   start: dt.datetime, end: dt.datetime, limit: int = 100) -> dict:
    r = sessions.client("logs", region).filter_log_events(
        logGroupName=log_group, filterPattern=ERROR_PATTERN, startTime=_ms(start),
        endTime=_ms(end), limit=limit)
    msgs = [e.get("message", "") for e in r.get("events", [])]
    return {"log_group": log_group, "matches": len(msgs), "more": bool(r.get("nextToken")) or None,
            "top_errors": _group_messages(msgs)}


def _metric_stats(sessions: AwsSessions, region: str | None, namespace: str, metric: str,
                  dims: dict[str, str], stat: str, period: int, start: dt.datetime,
                  end: dt.datetime) -> list[tuple[dt.datetime, float]]:
    extended = stat.lower().startswith("p")
    kw: dict = {"Namespace": namespace, "MetricName": metric, "StartTime": start,
                "EndTime": end, "Period": period,
                "Dimensions": [{"Name": k, "Value": v} for k, v in dims.items()]}
    kw["ExtendedStatistics" if extended else "Statistics"] = [stat]
    pts = sessions.client("cloudwatch", region).get_metric_statistics(**kw)["Datapoints"]
    out = []
    for p in sorted(pts, key=lambda p: p["Timestamp"]):
        v = p.get("ExtendedStatistics", {}).get(stat) if extended else p.get(stat)
        if v is not None:
            out.append((p["Timestamp"], v))
    return out


def _period_for(start: dt.datetime, end: dt.datetime, points: int = 60) -> int:
    seconds = (end - start).total_seconds() / points
    return max(60, int(-(-seconds // 60)) * 60)


_BREACH = {
    "GreaterThanThreshold": lambda v, t: v > t,
    "GreaterThanOrEqualToThreshold": lambda v, t: v >= t,
    "LessThanThreshold": lambda v, t: v < t,
    "LessThanOrEqualToThreshold": lambda v, t: v <= t,
}


# ---- alarm ----------------------------------------------------------------------------------

def _analyze_alarm(sessions: AwsSessions, name: str, log_group: str,
                   region: str | None) -> dict:
    errors = _Errors()
    cw = sessions.client("cloudwatch", region)
    r = cw.describe_alarms(AlarmNames=[name], AlarmTypes=["MetricAlarm", "CompositeAlarm"])
    metric_alarms, composite = r.get("MetricAlarms", []), r.get("CompositeAlarms", [])
    if not metric_alarms and not composite:
        raise AwsError(f"Alarm '{name}' not found (names are case-sensitive; try "
                       "cloudwatch_list_alarms).")
    raw = (metric_alarms or composite)[0]
    alarm = _alarm(raw, composite=bool(composite))

    hist = errors.guard("history", lambda: cw.describe_alarm_history(
        AlarmName=name, HistoryItemType="StateUpdate", MaxRecords=10,
        ScanBy="TimestampDescending")["AlarmHistoryItems"], [])
    history = [{"time": h["Timestamp"], "summary": h.get("HistorySummary")} for h in hist]
    to_alarm = [h["Timestamp"] for h in hist if "to ALARM" in (h.get("HistorySummary") or "")]
    breach = to_alarm[0] if to_alarm else (raw.get("StateUpdatedTimestamp")
                                           if raw.get("StateValue") == "ALARM" else None)
    flaps = len(to_alarm)
    out: dict[str, Any] = {"alarm": alarm, "last_breach": breach, "history": history,
                           "times_in_alarm_recently": flaps}

    if composite:
        # Rules name children by name or ARN (arn:aws:cloudwatch:...:alarm:NAME).
        children = list(dict.fromkeys(c.rsplit(":alarm:", 1)[-1] for c in
                                      _CHILD_ALARM_RX.findall(raw.get("AlarmRule", ""))))
        if children:
            kids = errors.guard("children", lambda: cw.describe_alarms(
                AlarmNames=children[:100], AlarmTypes=["MetricAlarm", "CompositeAlarm"]), {})
            out["children"] = [{"name": a["AlarmName"], "state": a.get("StateValue"),
                                "reason": a.get("StateReason")}
                               for a in kids.get("MetricAlarms", []) + kids.get(
                                   "CompositeAlarms", [])]
        firing = [c["name"] for c in out.get("children", []) if c["state"] == "ALARM"]
        out["verdict"] = (f"Composite alarm '{name}' is {alarm['state']}. "
                          + (f"Firing children: {', '.join(firing)}. Analyze those next."
                             if firing else "No child alarm is in ALARM now."))
        out["errors"] = errors.items or None
        return out

    dims = alarm.get("dimensions") or {}
    if raw.get("MetricName"):
        period = raw.get("Period") or 300
        anchor = breach or now()
        start = anchor - dt.timedelta(seconds=period * 24)
        end = min(now(), anchor + dt.timedelta(seconds=period * 6))
        stat = raw.get("Statistic") or raw.get("ExtendedStatistic")
        series = errors.guard("metric", lambda: _metric_stats(
            sessions, region, raw["Namespace"], raw["MetricName"], dims, stat, period, start,
            end), [])
        thr, cmp = raw.get("Threshold"), _BREACH.get(raw.get("ComparisonOperator", ""))
        values = [v for _, v in series]
        if values:
            peak = (max(values) if "Greater" in raw.get("ComparisonOperator", "")
                    else min(values))
            out["metric"] = {
                "window": {"start": start, "end": end}, "statistic": stat, "period": period,
                "peak": peak, "latest": values[-1], "threshold": thr,
                "points_breaching": sum(1 for v in values if cmp and cmp(v, thr)),
                "points": len(values),
                "series": [{"time": t, "value": v} for t, v in series[-30:]],
            }
    else:
        out["metric"] = {"note": "Metric-math alarm: inspect its metrics with "
                                 "cloudwatch_get_metric."}

    group = log_group or (f"/aws/lambda/{dims['FunctionName']}" if "FunctionName" in dims
                          else "")
    if group:
        anchor = breach or now()
        out["logs"] = errors.guard("logs", lambda: _search_errors(
            sessions, region, group, anchor - dt.timedelta(minutes=15),
            min(now(), anchor + dt.timedelta(minutes=15))))

    m = out.get("metric", {})
    parts = [f"Alarm '{name}' is {alarm['state']}"]
    if alarm.get("metric"):
        parts.append(f"({alarm['metric']} {alarm.get('comparison', '')} {alarm.get('threshold')})")
    if m.get("peak") is not None:
        parts.append(f"; peak {m['peak']:.4g}, latest {m['latest']:.4g}, "
                     f"{m['points_breaching']}/{m['points']} points breaching")
    if flaps >= 3:
        parts.append(f"; went into ALARM {flaps} times recently (flapping?)")
    top = (out.get("logs") or {}).get("top_errors") or []
    if top:
        parts.append(f". Most common error near the breach: {top[0]['sample'][:200]}")
    elif not group:
        parts.append(". Pass `log_group` to also search logs around the breach")
    out["verdict"] = "".join(parts) + "."
    out["errors"] = errors.items or None
    return out


# ---- cloudformation -------------------------------------------------------------------------

def _analyze_stack(sessions: AwsSessions, stack: str, region: str | None, depth: int = 0) -> dict:
    cfn = sessions.client("cloudformation", region)
    s = cfn.describe_stacks(StackName=stack)["Stacks"][0]
    name = s["StackName"]
    events: list[dict] = []
    op_start = None
    for p in cfn.get_paginator("describe_stack_events").paginate(StackName=s["StackId"]):
        for e in p["StackEvents"]:
            events.append(e)
            if (e.get("LogicalResourceId") == name
                    and e.get("ResourceType") == "AWS::CloudFormation::Stack"
                    and e.get("ResourceStatus") in ("CREATE_IN_PROGRESS", "UPDATE_IN_PROGRESS",
                                                    "DELETE_IN_PROGRESS",
                                                    "IMPORT_IN_PROGRESS")):
                op_start = e
                break
        if op_start or len(events) >= 2000:
            break
    failures = [e for e in reversed(events) if "FAILED" in e.get("ResourceStatus", "")]
    real = [e for e in failures if not _CANCELLED_RX.search(e.get("ResourceStatusReason", ""))
            and not (e.get("LogicalResourceId") == name
                     and e.get("ResourceType") == "AWS::CloudFormation::Stack")]
    root = real[0] if real else (failures[0] if failures else None)
    out: dict[str, Any] = {
        "stack": name, "status": s.get("StackStatus"), "reason": s.get("StackStatusReason"),
        "operation": (op_start or {}).get("ResourceStatus", "").replace("_IN_PROGRESS", "")
        or None,
        "operation_started": (op_start or {}).get("Timestamp"),
        "events_in_operation": len(events),
        "root_cause": _event(root) if root else None,
        "other_failures": [_event(e) for e in failures if e is not root][:10],
    }
    if (root and root.get("ResourceType") == "AWS::CloudFormation::Stack"
            and root.get("PhysicalResourceId") and depth < MAX_NESTED_DEPTH):
        try:
            out["nested"] = _analyze_stack(sessions, root["PhysicalResourceId"], region,
                                           depth + 1)
        except Exception as e:  # noqa: BLE001
            out["nested"] = {"error": str(explain(e))}
    deepest = out
    while isinstance(deepest.get("nested"), dict) and deepest["nested"].get("root_cause"):
        deepest = deepest["nested"]
    rc = deepest.get("root_cause")
    if rc:
        where = f" (nested stack {deepest['stack']})" if deepest is not out else ""
        out["verdict"] = (f"Stack '{name}' is {out['status']}. Root cause{where}: "
                          f"{rc['resource']} ({rc['type']}) {rc['status']}: {rc['reason']}")
    else:
        out["verdict"] = (f"Stack '{name}' is {out['status']}; no failed resources in its "
                          "latest operation.")
    return out


# ---- ecs ------------------------------------------------------------------------------------

def _analyze_ecs(sessions: AwsSessions, cluster: str, service: str,
                 region: str | None) -> dict:
    errors = _Errors()
    ecs = sessions.client("ecs", region)
    r = ecs.describe_services(cluster=cluster, services=[service])
    if not r.get("services"):
        raise AwsError(f"Service '{service}' not found in cluster '{cluster}'.")
    s = r["services"][0]
    deployments = [_deployment(d) for d in s.get("deployments", [])]
    primary = next((d for d in deployments if d["status"] == "PRIMARY"), {})

    def stopped() -> list[dict]:
        arns = ecs.list_tasks(cluster=cluster, serviceName=service, desiredStatus="STOPPED",
                              maxResults=20).get("taskArns", [])
        return ecs.describe_tasks(cluster=cluster, tasks=arns)["tasks"] if arns else []

    stopped_tasks = errors.guard("stopped_tasks", stopped, [])
    reasons: Counter[str] = Counter()
    for t in stopped_tasks:
        reasons[t.get("stoppedReason") or t.get("stopCode") or "unknown"] += 1
        for c in t.get("containers", []):
            if c.get("exitCode") not in (None, 0) or c.get("reason"):
                reasons[f"container {c.get('name')}: exit {c.get('exitCode')} "
                        f"{c.get('reason') or ''}".strip()] += 1
    events = [{"time": e.get("createdAt"), "message": e.get("message")}
              for e in s.get("events", [])[:30]]
    problem_events = [e for e in events if _PROBLEM_EVENT_RX.search(e["message"] or "")][:10]

    targets = []
    for lb in s.get("loadBalancers", []):
        tg = lb.get("targetGroupArn")
        if not tg:
            continue
        th = errors.guard(f"target_health:{_short(tg)}", lambda tg=tg: sessions.client(
            "elbv2", region).describe_target_health(TargetGroupArn=tg)
            ["TargetHealthDescriptions"], [])
        states = Counter(d["TargetHealth"]["State"] for d in th)
        why = Counter(d["TargetHealth"].get("Description") for d in th
                      if d["TargetHealth"]["State"] != "healthy" and
                      d["TargetHealth"].get("Description"))
        targets.append({"target_group": _short(tg), "states": dict(states),
                        "unhealthy_reasons": dict(why.most_common(3))})

    def container_logs() -> list[dict]:
        td = ecs.describe_task_definition(taskDefinition=s["taskDefinition"])["taskDefinition"]
        logs = sessions.client("logs", region)
        out = []
        for t in stopped_tasks[:3]:
            task_id = _short(t["taskArn"])
            for c in td.get("containerDefinitions", []):
                cfg = c.get("logConfiguration") or {}
                opts = cfg.get("options") or {}
                if cfg.get("logDriver") != "awslogs" or "awslogs-stream-prefix" not in opts:
                    continue
                stream = f"{opts['awslogs-stream-prefix']}/{c['name']}/{task_id}"
                try:
                    evs = logs.get_log_events(logGroupName=opts["awslogs-group"],
                                              logStreamName=stream, limit=15,
                                              startFromHead=False)["events"]
                except Exception as e:  # noqa: BLE001 - stream may be gone
                    if "ResourceNotFound" in str(explain(e)):
                        continue
                    raise
                out.append({"task_id": task_id, "container": c["name"],
                            "log_group": opts["awslogs-group"], "stream": stream,
                            "last_lines": [e["message"][:500] for e in evs]})
        return out

    logs_out = errors.guard("container_logs", container_logs, []) if stopped_tasks else []

    verdict = [f"Service '{service}': {s.get('runningCount')}/{s.get('desiredCount')} running"]
    if primary:
        verdict.append(f", primary deployment {primary.get('task_definition')} rollout "
                       f"{primary.get('rollout') or 'n/a'}")
        if primary.get("failed_tasks"):
            verdict.append(f" with {primary['failed_tasks']} failed tasks")
    if len(deployments) > 1:
        verdict.append(f"; {len(deployments)} deployments active (still rolling)")
    if reasons:
        verdict.append(f". Top stop reason: {reasons.most_common(1)[0][0]}")
    unhealthy = sum(n for t in targets for st, n in t["states"].items() if st != "healthy")
    if unhealthy:
        verdict.append(f". {unhealthy} load balancer targets not healthy")
    if problem_events:
        verdict.append(f". Latest problem event: {problem_events[0]['message'][:200]}")
    return {
        "service": service, "cluster": cluster, "status": s.get("status"),
        "desired": s.get("desiredCount"), "running": s.get("runningCount"),
        "pending": s.get("pendingCount"), "deployments": deployments,
        "stop_reasons": dict(reasons.most_common(5)),
        "stopped_tasks": [_task(t) for t in stopped_tasks[:5]],
        "problem_events": problem_events, "target_health": targets,
        "container_logs": logs_out, "verdict": "".join(verdict) + ".",
        "errors": errors.items or None,
    }


# ---- lambda ---------------------------------------------------------------------------------

def _analyze_lambda(sessions: AwsSessions, name: str, start: dt.datetime, end: dt.datetime,
                    region: str | None) -> dict:
    errors = _Errors()
    cfg = sessions.client("lambda", region).get_function(FunctionName=name)["Configuration"]
    fn = cfg["FunctionName"]
    period = _period_for(start, end)
    dims = {"FunctionName": fn}

    def total(metric: str, stat: str = "Sum") -> tuple[float | None, list]:
        series = errors.guard(f"metric:{metric}", lambda: _metric_stats(
            sessions, region, "AWS/Lambda", metric, dims, stat, period, start, end), [])
        if not series:
            return (0.0 if stat == "Sum" else None), series
        vals = [v for _, v in series]
        return (sum(vals) if stat == "Sum" else max(vals)), series

    invocations, _ = total("Invocations")
    errs, err_series = total("Errors")
    throttles, _ = total("Throttles")
    max_duration, _ = total("Duration", "Maximum")
    group = cfg.get("LoggingConfig", {}).get("LogGroup") or f"/aws/lambda/{fn}"
    logs = errors.guard("logs", lambda: _search_errors(sessions, region, group, start, end))
    timeout_ms = (cfg.get("Timeout") or 0) * 1000
    near_timeout = bool(max_duration and timeout_ms and max_duration >= 0.9 * timeout_ms)
    rate = round(100 * errs / invocations, 2) if invocations else None
    worst = max(err_series, key=lambda p: p[1]) if err_series else None

    verdict = [f"'{fn}' in the window: {int(invocations or 0)} invocations, {int(errs or 0)} "
               f"errors" + (f" ({rate}%)" if rate is not None else "")
               + f", {int(throttles or 0)} throttles"]
    if worst and worst[1]:
        verdict.append(f"; most errors at {worst[0].isoformat(timespec='minutes')}")
    if near_timeout:
        verdict.append(f"; max duration {max_duration:.0f} ms is near the "
                       f"{cfg.get('Timeout')} s timeout")
    if throttles:
        verdict.append("; throttled: check reserved/account concurrency")
    top = (logs or {}).get("top_errors") or []
    if top:
        verdict.append(f". Most common error: {top[0]['sample'][:200]}")
    return {
        "function": fn, "window": {"start": start, "end": end, "period": period},
        "invocations": invocations, "errors": errs, "error_rate_pct": rate,
        "throttles": throttles, "max_duration_ms": max_duration,
        "timeout_s": cfg.get("Timeout"), "memory_mb": cfg.get("MemorySize"),
        "near_timeout": near_timeout or None,
        "state": cfg.get("State"), "last_update_status": cfg.get("LastUpdateStatus"),
        "errors_by_time": [{"time": t, "errors": v} for t, v in err_series if v][-20:],
        "logs": logs, "verdict": "".join(verdict) + ".",
        "failed_sections": errors.items or None,
    }


# ---- cost -----------------------------------------------------------------------------------

def _daily(ce: Any, start: dt.date, end: dt.date, dim: str,
           service: str | None = None) -> dict[str, dict[str, float]]:
    """{group: {day: amount}} for UnblendedCost."""
    kw: dict = {"TimePeriod": {"Start": start.isoformat(), "End": end.isoformat()},
                "Granularity": "DAILY", "Metrics": ["UnblendedCost"],
                "GroupBy": [{"Type": "DIMENSION", "Key": dim}]}
    if service:
        kw["Filter"] = {"Dimensions": {"Key": "SERVICE", "Values": [service]}}
    out: dict[str, dict[str, float]] = {}
    while True:
        r = ce.get_cost_and_usage(**kw)
        for p in r.get("ResultsByTime", []):
            day = p["TimePeriod"]["Start"]
            for g in p.get("Groups", []):
                out.setdefault(g["Keys"][0], {})[day] = float(
                    g["Metrics"]["UnblendedCost"]["Amount"])
        if not r.get("NextPageToken"):
            return out
        kw["NextPageToken"] = r["NextPageToken"]


def _deltas(data: dict[str, dict[str, float]], day: str, baseline_days: int) -> list[dict]:
    rows = []
    for key, by_day in data.items():
        on_day = by_day.get(day, 0.0)
        base = sum(v for d, v in by_day.items() if d != day) / baseline_days
        rows.append({"name": key, "day": round(on_day, 2), "baseline_avg": round(base, 2),
                     "delta": round(on_day - base, 2),
                     "change_pct": round(100 * (on_day - base) / base, 1) if base >= 0.01
                     else None})
    return sorted(rows, key=lambda r: -r["delta"])


def _explain_cost(sessions: AwsSessions, day: dt.date, baseline_days: int) -> dict:
    ce = sessions.global_client("ce", "us-east-1")
    start = day - dt.timedelta(days=baseline_days)
    end = day + dt.timedelta(days=1)
    by_service = _daily(ce, start, end, "SERVICE")
    rows = _deltas(by_service, day.isoformat(), baseline_days)
    total_day = round(sum(r["day"] for r in rows), 2)
    total_base = round(sum(r["baseline_avg"] for r in rows), 2)
    ups = [r for r in rows if r["delta"] >= 0.01][:5]
    downs = sorted([r for r in rows if r["delta"] <= -0.01], key=lambda r: r["delta"])[:3]
    drill = None
    if ups:
        usage = _daily(ce, start, end, "USAGE_TYPE", ups[0]["name"])
        drill = {"service": ups[0]["name"],
                 "usage_types": [r for r in _deltas(usage, day.isoformat(), baseline_days)
                                 if abs(r["delta"]) >= 0.01][:5]}
    delta = round(total_day - total_base, 2)
    verdict = (f"{day.isoformat()}: {total_day} vs {total_base} daily average over the previous "
               f"{baseline_days} days ({'+' if delta >= 0 else ''}{delta}).")
    if ups:
        verdict += f" Biggest increase: {ups[0]['name']} (+{ups[0]['delta']})"
        if drill and drill["usage_types"]:
            verdict += f", mostly {drill['usage_types'][0]['name']}"
        verdict += "."
    return {"day": day.isoformat(), "baseline_days": baseline_days, "unit": "USD",
            "total": total_day, "baseline_avg_total": total_base, "delta": delta,
            "increases": ups, "decreases": downs, "drilldown": drill, "verdict": verdict,
            "note": "Today's and yesterday's costs are still being updated by AWS."
            if day >= (now().date() - dt.timedelta(days=1)) else None}


# ---- registration ---------------------------------------------------------------------------

def register(t: Registrar) -> None:
    @t.read
    async def cloudwatch_analyze_alarm(ctx: Context, alarm_name: str, log_group: str = "",
                                       region: str = "") -> dict:
        """Why is this alarm firing? Returns the alarm, its recent state changes, the metric
        around the last breach (peak vs threshold), and the most common errors in the logs
        around that time (Lambda alarms find their log group automatically; otherwise pass
        `log_group`). Composite alarms list their child alarms' states."""
        return await run(lambda: _analyze_alarm(aws(ctx), alarm_name, log_group, region))

    @t.read
    async def cloudformation_analyze_stack_failure(ctx: Context, stack: str,
                                                   region: str = "") -> dict:
        """Why did this stack's last create/update/delete fail? Finds the first real failure
        in the latest operation (ignoring 'cancelled' follow-on failures), follows failed
        nested stacks, and lists the other failures."""
        return await run(lambda: _analyze_stack(aws(ctx), stack, region))

    @t.read
    async def ecs_analyze_deployment(ctx: Context, cluster: str, service: str,
                                     region: str = "") -> dict:
        """Why is this ECS service not healthy or not finishing its deployment? Combines
        deployments and rollout state, stop reasons of recently stopped tasks, problem service
        events, load balancer target health, and the last log lines of stopped containers."""
        return await run(lambda: _analyze_ecs(aws(ctx), cluster, service, region))

    @t.read
    async def lambda_analyze_errors(ctx: Context, name: str, start: str = "3h", end: str = "",
                                    region: str = "") -> dict:
        """Why is this Lambda function failing? Invocations, errors, error rate, throttles and
        max duration (vs timeout) for the window, when errors peaked, and the most common
        error lines in its logs."""
        t_start, t_end = time_range(start, end, "3h")
        return await run(lambda: _analyze_lambda(aws(ctx), name, t_start, t_end, region))

    @t.read
    async def cost_explain_spike(ctx: Context, day: str = "", baseline_days: int = 7) -> dict:
        """Why did AWS spend jump on `day` (default: yesterday, UTC)? Compares that day with
        the average of the previous `baseline_days` (1-30) by service, then breaks the top
        increase down by usage type. Makes 2-3 Cost Explorer requests (USD 0.01 each)."""
        d = (parse_time(day).date() if day else now().date() - dt.timedelta(days=1))
        if d > now().date():
            raise AwsError("`day` is in the future.")
        n = clamp(baseline_days, 30)
        return await run(lambda: _explain_cost(aws(ctx), d, n))
