"""Lambda: functions and their configuration; synchronous invoke in write mode.

Environment variable *values* are never returned (they often hold secrets), only their names.
The presigned code download URL is dropped too.
"""

from __future__ import annotations

import base64
import json
from typing import Any

from mcp.server.mcpserver import Context

from aws_insights_mcp.session import AwsError
from aws_insights_mcp.tools._common import Registrar, aws, clamp, page, run, truncate

MAX_PAYLOAD_BYTES = 256_000
MAX_RESPONSE_CHARS = 20_000


def _function(f: dict) -> dict:
    return {"name": f["FunctionName"], "runtime": f.get("Runtime") or f.get("PackageType"),
            "handler": f.get("Handler"), "memory_mb": f.get("MemorySize"),
            "timeout_s": f.get("Timeout"), "architectures": f.get("Architectures"),
            "last_modified": f.get("LastModified"), "code_size": f.get("CodeSize"),
            "description": f.get("Description")}


def register(t: Registrar) -> None:
    @t.read
    async def lambda_list_functions(ctx: Context, contains: str = "", region: str = "",
                                    limit: int = 50, next_token: str = "") -> dict:
        """List Lambda functions (runtime, memory, timeout, last modified). `contains` filters
        by a substring of the name (applied to this page of results)."""

        def work() -> dict:
            kw: dict = {"MaxItems": clamp(limit, 50)}
            if next_token:
                kw["Marker"] = next_token
            r = aws(ctx).client("lambda", region).list_functions(**kw)
            items = [_function(f) for f in r.get("Functions", [])
                     if contains.lower() in f["FunctionName"].lower()]
            return page(items, r.get("NextMarker"))

        return await run(work)

    @t.read
    async def lambda_get_function(ctx: Context, name: str, region: str = "") -> dict:
        """One Lambda function: configuration, state and last update status, role, VPC, layers,
        reserved concurrency and environment variable NAMES (values are hidden)."""

        def work() -> dict:
            r = aws(ctx).client("lambda", region).get_function(FunctionName=name)
            c = r["Configuration"]
            vpc = c.get("VpcConfig") or {}
            return {
                **_function(c), "arn": c.get("FunctionArn"), "role": c.get("Role"),
                "state": c.get("State"), "state_reason": c.get("StateReason"),
                "last_update_status": c.get("LastUpdateStatus"),
                "last_update_reason": c.get("LastUpdateStatusReason"),
                "package_type": c.get("PackageType"), "version": c.get("Version"),
                "env_var_names": sorted(c.get("Environment", {}).get("Variables", {})),
                "layers": [lyr.get("Arn") for lyr in c.get("Layers", [])],
                "vpc_subnets": vpc.get("SubnetIds"), "vpc_security_groups":
                vpc.get("SecurityGroupIds"),
                "dead_letter_target": c.get("DeadLetterConfig", {}).get("TargetArn"),
                "log_group": c.get("LoggingConfig", {}).get("LogGroup")
                or f"/aws/lambda/{c['FunctionName']}",
                "reserved_concurrency": r.get("Concurrency", {})
                .get("ReservedConcurrentExecutions"),
                "tags": r.get("Tags"),
            }

        return await run(work)

    @t.destructive
    async def lambda_invoke(ctx: Context, name: str, payload: dict[str, Any] | None = None,
                            qualifier: str = "", region: str = "") -> dict:
        """Invoke a Lambda function synchronously with a JSON `payload` (max 256 KB) and return
        its response (capped) plus the last 4 KB of its log. The function runs for real and can
        change data or call other systems: confirm with the user first. `qualifier` picks a
        version or alias."""
        body = json.dumps(payload or {}).encode()
        if len(body) > MAX_PAYLOAD_BYTES:
            raise AwsError(f"Payload is {len(body)} bytes; the limit is {MAX_PAYLOAD_BYTES}.")

        def work() -> dict:
            kw: dict = {"FunctionName": name, "InvocationType": "RequestResponse",
                        "LogType": "Tail", "Payload": body}
            if qualifier:
                kw["Qualifier"] = qualifier
            r = aws(ctx).client("lambda", region).invoke(**kw)
            raw = r["Payload"].read(MAX_RESPONSE_CHARS * 4).decode("utf-8", errors="replace")
            try:
                response: Any = json.loads(raw)
                if len(json.dumps(response)) > MAX_RESPONSE_CHARS:
                    response = truncate(raw, MAX_RESPONSE_CHARS)
            except ValueError:
                response = truncate(raw, MAX_RESPONSE_CHARS)
            log = base64.b64decode(r.get("LogResult") or b"").decode("utf-8", errors="replace")
            return {"function": name, "status_code": r.get("StatusCode"),
                    "function_error": r.get("FunctionError"),
                    "executed_version": r.get("ExecutedVersion"),
                    "response": response, "log_tail": log or None}

        return await run(work)
