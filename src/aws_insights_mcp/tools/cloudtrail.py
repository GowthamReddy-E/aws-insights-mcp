"""CloudTrail: who did what, when (management events, last 90 days)."""

from __future__ import annotations

import json
from typing import Any

from mcp.server.mcpserver import Context

from aws_insights_mcp.session import AwsSessions
from aws_insights_mcp.tools._common import Registrar, aws, clamp, page, run, time_range

MAX_PARAMS_CHARS = 600


def _event(e: dict) -> dict:
    try:
        detail = json.loads(e.get("CloudTrailEvent") or "{}")
    except ValueError:
        detail = {}
    ident = detail.get("userIdentity", {})
    params = detail.get("requestParameters")
    params_text = json.dumps(params, default=str) if params else None
    if params_text and len(params_text) > MAX_PARAMS_CHARS:
        params_text = params_text[:MAX_PARAMS_CHARS] + "...[cut]"
    return {
        "time": e.get("EventTime"), "event": e.get("EventName"),
        "source": (e.get("EventSource") or "").replace(".amazonaws.com", ""),
        "user": e.get("Username") or ident.get("arn"),
        "identity_type": ident.get("type"),
        "via": ident.get("sessionContext", {}).get("sessionIssuer", {}).get("userName"),
        "source_ip": detail.get("sourceIPAddress"),
        "user_agent": (detail.get("userAgent") or "")[:120] or None,
        "read_only": e.get("ReadOnly") == "true" or detail.get("readOnly") is True,
        "error": detail.get("errorCode"), "error_message": detail.get("errorMessage"),
        "resources": [r.get("ResourceName") for r in e.get("Resources", [])] or None,
        "request": params_text,
    }


def lookup(sessions: AwsSessions, region: str | None, start, end, *, resource: str = "",
           event_name: str = "", username: str = "", include_reads: bool = False,
           limit: int = 50, next_token: str = "") -> tuple[list[dict], str | None]:
    """LookupEvents takes one attribute per call: use the most selective one and filter the
    rest locally."""
    attrs: list[dict[str, Any]] = []
    if resource:
        attrs = [{"AttributeKey": "ResourceName", "AttributeValue": resource}]
    elif username:
        attrs = [{"AttributeKey": "Username", "AttributeValue": username}]
    elif event_name:
        attrs = [{"AttributeKey": "EventName", "AttributeValue": event_name}]
    elif not include_reads:
        attrs = [{"AttributeKey": "ReadOnly", "AttributeValue": "false"}]
    ct = sessions.client("cloudtrail", region)
    items: list[dict] = []
    token = next_token or None
    pages = 0
    while len(items) < limit and pages < 10:  # LookupEvents allows 2 requests/s per account
        kw: dict = {"StartTime": start, "EndTime": end, "MaxResults": 50}
        if attrs:
            kw["LookupAttributes"] = attrs
        if token:
            kw["NextToken"] = token
        r = ct.lookup_events(**kw)
        pages += 1
        for e in map(_event, r.get("Events", [])):
            if not include_reads and e["read_only"]:
                continue
            if event_name and e["event"] != event_name:
                continue
            if username and username.lower() not in (e["user"] or "").lower():
                continue
            items.append(e)
        token = r.get("NextToken")
        if not token:
            break
    return items[:limit], token


def register(t: Registrar) -> None:
    @t.read
    async def cloudtrail_lookup_events(
        ctx: Context, resource: str = "", event_name: str = "", username: str = "",
        include_reads: bool = False, start: str = "24h", end: str = "", region: str = "",
        limit: int = 50, next_token: str = "",
    ) -> dict:
        """Search CloudTrail management events (last 90 days) by `resource` (name or ID, e.g.
        'sg-0abc', 'my-bucket'), `event_name` (e.g. 'AuthorizeSecurityGroupIngress',
        'DeleteBucket'), and/or `username`. Write events only unless `include_reads`. Shows
        who, when, from where, request parameters and errors (e.g. AccessDenied)."""
        t_start, t_end = time_range(start, end, "24h")

        def work() -> dict:
            items, token = lookup(aws(ctx), region, t_start, t_end, resource=resource,
                                  event_name=event_name, username=username,
                                  include_reads=include_reads, limit=clamp(limit, 200),
                                  next_token=next_token)
            return page(items, token, start=t_start, end=t_end)

        return await run(work)
