"""CloudWatch Logs: log groups, filtered event search and Logs Insights queries."""

from __future__ import annotations

import datetime as dt
import time

from mcp.server.mcpserver import Context

from aws_insights_mcp.session import AwsError
from aws_insights_mcp.tools._common import Registrar, aws, clamp, page, run, time_range

MAX_MESSAGE_CHARS = 2000
MAX_WAIT_SECONDS = 60


def _ts(ms: int | None) -> str | None:
    if ms is None:
        return None
    return dt.datetime.fromtimestamp(ms / 1000, dt.UTC).isoformat(timespec="milliseconds")


def _msg(text: str) -> str:
    text = text.rstrip("\n")
    return text if len(text) <= MAX_MESSAGE_CHARS else text[:MAX_MESSAGE_CHARS] + " ...[cut]"


def register(t: Registrar) -> None:
    @t.read
    async def logs_list_groups(ctx: Context, prefix: str = "", region: str = "",
                               limit: int = 50, next_token: str = "") -> dict:
        """List CloudWatch log groups (name, stored bytes, retention). `prefix` matches the
        start of the name, e.g. '/aws/lambda/'."""

        def work() -> dict:
            kw: dict = {"limit": clamp(limit, 50)}
            if prefix:
                kw["logGroupNamePrefix"] = prefix
            if next_token:
                kw["nextToken"] = next_token
            r = aws(ctx).client("logs", region).describe_log_groups(**kw)
            items = [{"name": g["logGroupName"], "stored_bytes": g.get("storedBytes"),
                      "retention_days": g.get("retentionInDays"),
                      "created": _ts(g.get("creationTime")), "class": g.get("logGroupClass")}
                     for g in r.get("logGroups", [])]
            return page(items, r.get("nextToken"))

        return await run(work)

    @t.read
    async def logs_search_events(
        ctx: Context, log_group: str, filter_pattern: str = "", start: str = "1h",
        end: str = "", stream_prefix: str = "", region: str = "", limit: int = 100,
        next_token: str = "",
    ) -> dict:
        """Search one log group with a CloudWatch filter pattern (e.g. 'ERROR',
        '?Exception ?Timeout', '{ $.level = "error" }'). Times: '30m', '6h', '2d' ago or ISO.
        Messages are cut at 2000 chars. For aggregation use logs_query_insights."""
        t_start, t_end = time_range(start, end)

        def work() -> dict:
            kw: dict = {"logGroupName": log_group, "limit": clamp(limit, 500),
                        "startTime": int(t_start.timestamp() * 1000),
                        "endTime": int(t_end.timestamp() * 1000)}
            if filter_pattern:
                kw["filterPattern"] = filter_pattern
            if stream_prefix:
                kw["logStreamNamePrefix"] = stream_prefix
            if next_token:
                kw["nextToken"] = next_token
            r = aws(ctx).client("logs", region).filter_log_events(**kw)
            items = [{"time": _ts(e.get("timestamp")), "stream": e.get("logStreamName"),
                      "message": _msg(e.get("message", ""))} for e in r.get("events", [])]
            return page(items, r.get("nextToken"), log_group=log_group,
                        start=t_start, end=t_end)

        return await run(work)

    @t.read
    async def logs_query_insights(
        ctx: Context, query: str = "", log_groups: list[str] | None = None, start: str = "1h",
        end: str = "", limit: int = 100, wait_seconds: int = 30, query_id: str = "",
        region: str = "",
    ) -> dict:
        """Run a CloudWatch Logs Insights query, e.g.
        'fields @timestamp, @message | filter @message like /ERROR/ | sort @timestamp desc'
        or 'stats count(*) by bin(5m)'. Waits up to `wait_seconds` (max 60); if still running,
        call again with the returned `query_id` to collect the results."""

        def work() -> dict:
            logs = aws(ctx).client("logs", region)
            qid = query_id
            if not qid:
                if not query or not log_groups:
                    raise AwsError("Pass `query` and `log_groups` (or a `query_id`).")
                t_start, t_end = time_range(start, end)
                qid = logs.start_query(
                    logGroupNames=log_groups, queryString=query, limit=clamp(limit, 10_000),
                    startTime=int(t_start.timestamp()), endTime=int(t_end.timestamp()),
                )["queryId"]
            deadline = time.monotonic() + clamp(wait_seconds, MAX_WAIT_SECONDS, 0)
            while True:
                r = logs.get_query_results(queryId=qid)
                status = r.get("status")
                if status not in ("Scheduled", "Running") or time.monotonic() >= deadline:
                    break
                time.sleep(1)
            rows = [{f["field"]: _msg(f.get("value", "")) for f in row
                     if f.get("field") != "@ptr"} for row in r.get("results", [])]
            stats = r.get("statistics", {})
            return {"query_id": qid, "status": status, "count": len(rows), "rows": rows,
                    "records_scanned": stats.get("recordsScanned"),
                    "bytes_scanned": stats.get("bytesScanned"),
                    "hint": "Still running: call again with this query_id."
                    if status in ("Scheduled", "Running") else None}

        return await run(work)
