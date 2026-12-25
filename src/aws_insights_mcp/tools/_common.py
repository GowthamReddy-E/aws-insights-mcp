"""Shared helpers for tool modules."""

from __future__ import annotations

import asyncio
import datetime as dt
import functools
import json
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from mcp.server.mcpserver import Context, MCPServer
from mcp_types import ToolAnnotations

from aws_insights_mcp.audit import AuditLog
from aws_insights_mcp.config import Settings
from aws_insights_mcp.session import AwsError, AwsSessions, explain

_READ = ToolAnnotations(read_only_hint=True, open_world_hint=True)
_WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=True)
_DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=True)

T = TypeVar("T")


@dataclass
class AppContext:
    settings: Settings
    aws: AwsSessions


def app(ctx: Context) -> AppContext:
    return ctx.request_context.lifespan_context


def aws(ctx: Context) -> AwsSessions:
    return app(ctx).aws


async def run(fn: Callable[[], T]) -> T:
    """Run blocking boto3 code in a worker thread; botocore errors become AwsError."""
    try:
        return await asyncio.to_thread(fn)
    except Exception as e:  # noqa: BLE001 - explain() re-raises non-AWS errors
        raise explain(e) from e


# ---- inputs ---------------------------------------------------------------------------------

_REL_RX = re.compile(r"^(\d+)\s*([smhdw])$")
_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days", "w": "weeks"}


def now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def parse_time(value: str, default: dt.datetime | None = None) -> dt.datetime:
    """'' or 'now' -> now (or `default`); '15m', '3h', '2d', '1w' -> that long ago;
    otherwise an ISO date/time (naive values are UTC)."""
    value = (value or "").strip().lower()
    if not value:
        return default or now()
    if value == "now":
        return now()
    m = _REL_RX.match(value)
    if m:
        return now() - dt.timedelta(**{_UNITS[m.group(2)]: int(m.group(1))})
    try:
        t = dt.datetime.fromisoformat(value.upper().replace("Z", "+00:00"))
    except ValueError:
        raise AwsError(f"Can't read time '{value}': use e.g. '30m', '6h', '2d' or "
                       "'2026-12-01T10:00:00Z'.") from None
    return t if t.tzinfo else t.replace(tzinfo=dt.UTC)


def time_range(start: str, end: str, default_start: str = "1h") -> tuple[dt.datetime, dt.datetime]:
    t_end = parse_time(end)
    t_start = parse_time(start or default_start)
    if t_start >= t_end:
        raise AwsError(f"start ({t_start.isoformat()}) must be before end ({t_end.isoformat()}).")
    return t_start, t_end


def clamp(limit: int, maximum: int, minimum: int = 1) -> int:
    return max(minimum, min(int(limit), maximum))


def tags_dict(tags: list[dict] | None) -> dict[str, str]:
    """[{'Key': k, 'Value': v}] (EC2, CFN, ...) -> {k: v}."""
    return {t.get("Key", t.get("key", "")): t.get("Value", t.get("value", "")) for t in tags or []}


def page(items: list, next_token: str | None, **extra: Any) -> dict:
    """Standard list result: the items, a count, and `next_token` when there are more."""
    return {"count": len(items), **extra, "items": items, "next_token": next_token}


# ---- output ---------------------------------------------------------------------------------

def compact(value: Any) -> Any:
    """Drop null / empty values (and boto3's ResponseMetadata) so outputs stay small;
    datetimes become ISO strings."""
    if isinstance(value, dt.datetime):
        return value.isoformat(timespec="seconds")
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k == "ResponseMetadata":
                continue
            v = compact(v)
            if v is None or v == "" or v == {} or v == []:
                continue
            out[k] = v
        return out
    if isinstance(value, list):
        return [compact(v) for v in value if v is not None]
    return value


def chunk_end(text: str, start: int, max_chars: int, budget: int, overhead: int = 1500) -> int:
    """End index for text[start:end]: at most `max_chars`, and small enough that the chunk plus
    `overhead` (other result fields) fits the output budget once JSON-encoded (escaping
    newlines and quotes makes text longer)."""
    end = min(len(text), start + max_chars)
    limit = max(budget - overhead, 500)
    while end > start and len(json.dumps(text[start:end], ensure_ascii=False)) > limit:
        end = start + max(1, int((end - start) * 0.9))
    return end


def truncate(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + f"\n\n...[truncated {len(text) - max_chars} chars]..."


def _shaped(fn: Callable[..., Awaitable[Any]], max_chars: int) -> Callable[..., Awaitable[Any]]:
    """Compact dict/list results; results over the output budget come back as truncated JSON
    text with a hint, instead of flooding the model's context."""

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        result = await fn(*args, **kwargs)
        if isinstance(result, (dict, list)):
            result = compact(result)
            text = json.dumps(result, default=str, ensure_ascii=False)
            if len(text) > max_chars:
                return truncate(text, max_chars) + (
                    "\nNarrow the request (filters, smaller limit, next_token) for full results."
                )
        elif isinstance(result, str):
            result = truncate(result, max_chars)
        return result

    return wrapper


def _audited(fn: Callable[..., Awaitable[Any]], audit: AuditLog) -> Callable[..., Awaitable[Any]]:
    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        ctx = next((v for v in kwargs.values() if isinstance(v, Context)), None)
        call_args = {k: v for k, v in kwargs.items() if not isinstance(v, Context)}
        ident = None
        if ctx is not None:
            cached = aws(ctx)._identity
            ident = cached["arn"] if cached else None
        start = time.monotonic()
        try:
            result = await fn(*args, **kwargs)
        except Exception as e:
            audit.record(fn.__name__, call_args, outcome="error", error=str(e), identity=ident,
                         duration_ms=round((time.monotonic() - start) * 1000))
            raise
        audit.record(fn.__name__, call_args, outcome="ok", identity=ident,
                     duration_ms=round((time.monotonic() - start) * 1000))
        return result

    return wrapper


# ---- registration ---------------------------------------------------------------------------

class Registrar:
    """Registers tools with the right annotations and bounded output; skips write tools in
    read-only mode; audits every write/destructive call."""

    def __init__(self, mcp: MCPServer, settings: Settings, audit: AuditLog | None = None) -> None:
        self._mcp = mcp
        self.settings = settings
        self._read_only = settings.aws_mcp_read_only
        self._max_chars = settings.aws_mcp_max_output_chars
        self._audit = audit

    def _add(self, fn: Callable[..., Any], annotations: ToolAnnotations,
             audited: bool = False) -> Callable[..., Any]:
        wrapped = _audited(fn, self._audit) if audited and self._audit else fn
        self._mcp.tool(annotations=annotations)(_shaped(wrapped, self._max_chars))
        return fn

    def read(self, fn: Callable[..., Any]) -> Callable[..., Any]:
        return self._add(fn, _READ)

    def write(self, fn: Callable[..., Any]) -> Callable[..., Any]:
        return fn if self._read_only else self._add(fn, _WRITE, audited=True)

    def destructive(self, fn: Callable[..., Any]) -> Callable[..., Any]:
        return fn if self._read_only else self._add(fn, _DESTRUCTIVE, audited=True)
