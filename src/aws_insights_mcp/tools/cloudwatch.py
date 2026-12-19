"""CloudWatch: alarms and metric statistics."""

from __future__ import annotations

import re

from mcp.server.mcpserver import Context

from aws_insights_mcp.session import AwsError
from aws_insights_mcp.tools._common import Registrar, aws, clamp, page, run, time_range

MAX_POINTS = 60
_STATS = {s.lower(): s for s in ("Average", "Sum", "Minimum", "Maximum", "SampleCount")}


def _alarm(a: dict, composite: bool = False) -> dict:
    return {
        "name": a["AlarmName"],
        "state": a.get("StateValue"),
        "reason": a.get("StateReason"),
        "updated": a.get("StateUpdatedTimestamp"),
        "composite": composite or None,
        "rule": a.get("AlarmRule") if composite else None,
        "namespace": a.get("Namespace"),
        "metric": a.get("MetricName"),
        "dimensions": {d["Name"]: d["Value"] for d in a.get("Dimensions", [])},
        "statistic": a.get("Statistic") or a.get("ExtendedStatistic"),
        "comparison": a.get("ComparisonOperator"),
        "threshold": a.get("Threshold"),
        "period": a.get("Period"),
        "evaluation_periods": a.get("EvaluationPeriods"),
        "actions_enabled": a.get("ActionsEnabled"),
    }


def _downsample(points: list[dict], n: int) -> list[dict]:
    if len(points) <= n:
        return points
    step = len(points) / n
    return [points[int(i * step)] for i in range(n - 1)] + [points[-1]]


def register(t: Registrar) -> None:
    @t.read
    async def cloudwatch_list_alarms(
        ctx: Context, state: str = "", prefix: str = "", region: str = "", limit: int = 50,
        next_token: str = "",
    ) -> dict:
        """List CloudWatch alarms (metric and composite). `state`: ALARM, OK or
        INSUFFICIENT_DATA; `prefix` matches the start of the alarm name."""

        def work() -> dict:
            kw: dict = {"MaxRecords": clamp(limit, 100),
                        "AlarmTypes": ["MetricAlarm", "CompositeAlarm"]}
            if state:
                kw["StateValue"] = state.upper()
            if prefix:
                kw["AlarmNamePrefix"] = prefix
            if next_token:
                kw["NextToken"] = next_token
            r = aws(ctx).client("cloudwatch", region).describe_alarms(**kw)
            items = ([_alarm(a) for a in r.get("MetricAlarms", [])]
                     + [_alarm(a, True) for a in r.get("CompositeAlarms", [])])
            return page(items, r.get("NextToken"))

        return await run(work)

    @t.read
    async def cloudwatch_get_metric(
        ctx: Context, namespace: str, metric_name: str,
        dimensions: dict[str, str] | None = None, statistic: str = "Average",
        period: int = 300, start: str = "3h", end: str = "", region: str = "",
    ) -> dict:
        """Statistics for one metric, e.g. namespace 'AWS/EC2', metric 'CPUUtilization',
        dimensions {'InstanceId': 'i-...'}. `statistic`: Average, Sum, Minimum, Maximum,
        SampleCount or a percentile like p99. Returns min/max/avg/latest plus up to 60
        points (downsampled)."""
        t_start, t_end = time_range(start, end, "3h")
        stat = statistic.strip()
        extended = bool(re.fullmatch(r"[pP]\d{1,2}(\.\d+)?", stat))
        if extended:
            stat = stat.lower()
        elif stat.lower() in _STATS:
            stat = _STATS[stat.lower()]
        else:
            raise AwsError(f"Unknown statistic '{stat}'; use {', '.join(_STATS.values())} or "
                           "a percentile like p99.")
        period = max(60, period - period % 60)
        # GetMetricStatistics returns at most 1440 points: widen the period if needed.
        while (t_end - t_start).total_seconds() / period > 1440:
            period *= 2

        def work() -> dict:
            kw: dict = {
                "Namespace": namespace, "MetricName": metric_name, "StartTime": t_start,
                "EndTime": t_end, "Period": period,
                "Dimensions": [{"Name": k, "Value": v} for k, v in (dimensions or {}).items()],
            }
            kw["ExtendedStatistics" if extended else "Statistics"] = [stat]
            r = aws(ctx).client("cloudwatch", region).get_metric_statistics(**kw)
            pts = sorted(r.get("Datapoints", []), key=lambda p: p["Timestamp"])
            values = [(p.get("ExtendedStatistics", {}).get(stat) if extended else p.get(stat))
                      for p in pts]
            series = [{"time": p["Timestamp"], "value": v} for p, v in zip(pts, values, strict=True)
                      if v is not None]
            nums = [s["value"] for s in series]
            unit = pts[0].get("Unit") if pts else None
            summary = {"min": min(nums), "max": max(nums), "avg": round(sum(nums) / len(nums), 4),
                       "latest": nums[-1]} if nums else None
            return {"namespace": namespace, "metric": metric_name, "statistic": stat,
                    "period": period, "unit": unit, "start": t_start, "end": t_end,
                    "datapoints": len(series), "summary": summary,
                    "points": _downsample(series, MAX_POINTS),
                    "note": None if nums else "No data: check the namespace, metric name, "
                                              "dimensions and region."}

        return await run(work)
