"""Cost Explorer: spend and forecast.

Note: every Cost Explorer API request costs USD 0.01 (AWS pricing), so these tools return
everything needed in one call instead of encouraging many small ones.
"""

from __future__ import annotations

import datetime as dt

from mcp.server.mcpserver import Context

from aws_insights_mcp.session import AwsError
from aws_insights_mcp.tools._common import Registrar, aws, clamp, parse_time, run

_GROUP_BY = {"service": "SERVICE", "account": "LINKED_ACCOUNT", "region": "REGION",
             "usage_type": "USAGE_TYPE", "instance_type": "INSTANCE_TYPE"}
_METRICS = {"unblended": "UnblendedCost", "amortized": "AmortizedCost",
            "net_unblended": "NetUnblendedCost", "blended": "BlendedCost"}


def _metric(metric: str) -> str:
    key = metric.strip().lower()
    if key not in _METRICS:
        raise AwsError(f"Unknown metric '{metric}'; use {', '.join(_METRICS)}.")
    return _METRICS[key]


def _day(value: str, default: dt.date) -> dt.date:
    return parse_time(value).date() if value else default


def register(t: Registrar) -> None:
    @t.read
    async def cost_get_spend(
        ctx: Context, start: str = "30d", end: str = "", granularity: str = "DAILY",
        group_by: str = "service", metric: str = "unblended", top: int = 10,
    ) -> dict:
        """AWS spend between `start` and `end` (default: last 30 days; end is exclusive).
        `group_by`: service, account, region, usage_type, instance_type or '' for totals only.
        `granularity`: DAILY or MONTHLY. Returns per-period totals, the top groups over the
        whole range, and each period's top groups."""
        today = dt.datetime.now(dt.UTC).date()
        d_end = _day(end, today)
        d_start = _day(start, today - dt.timedelta(days=30))
        if d_start >= d_end:
            raise AwsError("start must be before end (end is exclusive, in whole days).")
        gran = granularity.strip().upper()
        if gran not in ("DAILY", "MONTHLY"):
            raise AwsError("granularity must be DAILY or MONTHLY.")
        dim = _GROUP_BY.get(group_by.strip().lower()) if group_by else None
        if group_by and not dim:
            raise AwsError(f"Unknown group_by '{group_by}'; use {', '.join(_GROUP_BY)}.")
        m = _metric(metric)
        n = clamp(top, 50)

        def work() -> dict:
            ce = aws(ctx).global_client("ce", "us-east-1")
            kw: dict = {"TimePeriod": {"Start": d_start.isoformat(), "End": d_end.isoformat()},
                        "Granularity": gran, "Metrics": [m]}
            if dim:
                kw["GroupBy"] = [{"Type": "DIMENSION", "Key": dim}]
            periods, totals, unit = [], {}, None
            while True:
                r = ce.get_cost_and_usage(**kw)
                for p in r.get("ResultsByTime", []):
                    groups = {}
                    for g in p.get("Groups", []):
                        amt = g["Metrics"][m]
                        unit = unit or amt.get("Unit")
                        groups[g["Keys"][0]] = float(amt["Amount"])
                    if dim:
                        total = sum(groups.values())
                    else:
                        amt = p.get("Total", {}).get(m, {})
                        unit = unit or amt.get("Unit")
                        total = float(amt.get("Amount", 0))
                    for k, v in groups.items():
                        totals[k] = totals.get(k, 0.0) + v
                    top_groups = sorted(groups.items(), key=lambda kv: -kv[1])[:5]
                    periods.append({"start": p["TimePeriod"]["Start"], "total": round(total, 2),
                                    "estimated": p.get("Estimated") or None,
                                    "top": {k: round(v, 2) for k, v in top_groups if v >= 0.01}})
                token = r.get("NextPageToken")
                if not token:
                    break
                kw["NextPageToken"] = token
            ranked = sorted(totals.items(), key=lambda kv: -kv[1])
            return {
                "start": d_start.isoformat(), "end": d_end.isoformat(), "metric": m,
                "unit": unit or "USD", "granularity": gran, "group_by": dim,
                "total": round(sum(p["total"] for p in periods), 2),
                "top_groups": {k: round(v, 2) for k, v in ranked[:n] if v >= 0.01},
                "other_groups": round(sum(v for _, v in ranked[n:]), 2) or None,
                "periods": periods,
            }

        return await run(work)

    @t.read
    async def cost_get_forecast(ctx: Context, days: int = 30, metric: str = "unblended") -> dict:
        """Forecast AWS spend from today for the next `days` (1-365), with the 80% prediction
        interval."""
        today = dt.datetime.now(dt.UTC).date()
        d_end = today + dt.timedelta(days=clamp(days, 365))
        m = _metric(metric)
        ce_metric = {"UnblendedCost": "UNBLENDED_COST", "AmortizedCost": "AMORTIZED_COST",
                     "NetUnblendedCost": "NET_UNBLENDED_COST",
                     "BlendedCost": "BLENDED_COST"}[m]

        def work() -> dict:
            ce = aws(ctx).global_client("ce", "us-east-1")
            r = ce.get_cost_forecast(
                TimePeriod={"Start": today.isoformat(), "End": d_end.isoformat()},
                Metric=ce_metric, Granularity="MONTHLY", PredictionIntervalLevel=80)
            total = r.get("Total", {})
            return {
                "start": today.isoformat(), "end": d_end.isoformat(), "metric": m,
                "unit": total.get("Unit", "USD"),
                "forecast": round(float(total.get("Amount", 0)), 2),
                "months": [{"start": f["TimePeriod"]["Start"],
                            "mean": round(float(f["MeanValue"]), 2),
                            "low": round(float(f.get("PredictionIntervalLowerBound", 0)), 2),
                            "high": round(float(f.get("PredictionIntervalUpperBound", 0)), 2)}
                           for f in r.get("ForecastResultsByTime", [])],
            }

        return await run(work)
