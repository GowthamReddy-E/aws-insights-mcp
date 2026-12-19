"""Shared helpers for tool modules."""

from __future__ import annotations

import asyncio
import functools
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from mcp.server.mcpserver import Context, MCPServer
from mcp_types import ToolAnnotations

from aws_insights_mcp.audit import AuditLog
from aws_insights_mcp.config import Settings
from aws_insights_mcp.session import AwsSessions, explain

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


# ---- output ---------------------------------------------------------------------------------

def compact(value: Any) -> Any:
    """Drop null / empty values (and boto3's ResponseMetadata) so outputs stay small."""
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
