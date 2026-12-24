"""Any AWS API: one operation on any boto3 service, for what the dedicated tools don't cover.

This is the counterpart of the official AWS MCP server's `run_script`, without running code:
- `aws_query_api` (read) only allows read-style operations (Describe*, List*, Get*, ...).
- `aws_invoke_api` (destructive, write mode only) allows any operation.
- Both refuse operations that return secrets or credentials, mask secret-looking values in the
  response, never return streaming bodies, and go through the region / account allow-lists.
"""

from __future__ import annotations

import re
from typing import Any

from botocore import xform_name
from botocore.eventstream import EventStream
from botocore.response import StreamingBody
from mcp.server.mcpserver import Context

from aws_insights_mcp.session import AwsError
from aws_insights_mcp.tools._common import Registrar, aws, compact, run

READ_PREFIXES = (
    "Describe", "List", "Get", "BatchGet", "BatchDescribe", "Search", "Lookup", "Query", "Scan",
    "Head", "Check", "Validate", "Simulate", "Estimate", "Preview",
)
# Operations that return secrets or credentials (secret values, tokens, temporary keys,
# decrypted data, instance passwords / access keys). Refused by both tools.
_SECRET_OP_RX = re.compile(
    r"SecretValue|Token|Credential|Password|PrivateKey|Decrypt|Plaintext|AccessDetails|"
    r"DataKey|Unseal|ExportCertificate|ExportKey"
)
# Response keys whose values are masked.
_SECRET_KEY_RX = re.compile(
    r"secret|passw(or)?d|private_?key|session_?token|authorization_?token|^user_?data$",
    re.IGNORECASE,
)
_PAGE_KEYS = ("NextToken", "nextToken", "NextMarker", "Marker", "NextContinuationToken",
              "NextPageToken", "PaginationToken", "LastEvaluatedKey")
_SERVICE_RX = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")


def _resolve(ctx: Context, service: str, operation: str, region: str) -> tuple[Any, str, str]:
    """(client, PascalCase operation, snake_case method), after validation."""
    service = service.strip().lower()
    if not _SERVICE_RX.match(service):
        raise AwsError(f"Not a boto3 service name: '{service}' (e.g. 'ec2', 'dynamodb').")
    if service not in aws(ctx).session().get_available_services():
        raise AwsError(f"Unknown AWS service '{service}'. Use the boto3 client name "
                       "(e.g. 'ec2', 'dynamodb', 'route53', 'secretsmanager').")
    client = aws(ctx).client(service, region)
    ops = {xform_name(o): o for o in client.meta.service_model.operation_names}
    op = ops.get(xform_name(operation.strip()))
    if op is None:
        near = sorted(o for o in ops.values() if operation.strip().lower()[:4] in o.lower())[:10]
        hint = f" Similar: {', '.join(near)}." if near else ""
        raise AwsError(f"'{service}' has no operation '{operation}'.{hint}")
    return client, op, xform_name(op)


def _check(service: str, op: str, params: dict[str, Any], read_only: bool) -> None:
    if _SECRET_OP_RX.search(op) or params.get("WithDecryption"):
        raise AwsError(f"{service}.{op} returns secrets or credentials; it is not available "
                       "through this server.")
    if read_only and not op.startswith(READ_PREFIXES):
        raise AwsError(f"{service}.{op} is not a read operation; aws_query_api only runs "
                       f"{', '.join(READ_PREFIXES[:6])}... operations. Changes need "
                       "aws_invoke_api (write mode) or a dedicated write tool.")


def _clean(value: Any, key: str = "") -> Any:
    """Mask secret-looking values, drop streams and raw bytes, mask env var values."""
    if key and _SECRET_KEY_RX.search(key) and value not in (None, "", [], {}):
        return "***"
    if isinstance(value, (StreamingBody, EventStream)):
        value.close()
        return "<stream omitted: use a dedicated tool such as s3_get_object>"
    if isinstance(value, (bytes, bytearray)):
        return f"<{len(value)} bytes omitted>"
    if isinstance(value, dict):
        if key in ("Environment", "environment") and isinstance(value.get("Variables"), dict):
            value = {**value, "Variables": dict.fromkeys(value["Variables"], "***")}
        return {k: _clean(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v, key) for v in value]
    return value


async def _call(ctx: Context, service: str, operation: str, params: dict[str, Any] | None,
                region: str, read_only: bool) -> dict:
    params = params or {}

    def work() -> dict:
        client, op, method = _resolve(ctx, service, operation, region)
        _check(service, op, params, read_only)
        response = _clean(getattr(client, method)(**params))
        response.pop("ResponseMetadata", None)
        if not compact(response):
            response = {"note": "AWS returned an empty result (nothing matched)."}
        more = [k for k in _PAGE_KEYS if response.get(k)]
        return {"service": service, "operation": op, "region": client.meta.region_name,
                "response": response,
                "more_results": (f"Pass `{more[0]}` back (as the operation's next-token "
                                 "input) for the next page.") if more else None}

    return await run(work)


def register(t: Registrar) -> None:
    @t.read
    async def aws_query_api(ctx: Context, service: str, operation: str,
                            params: dict[str, Any] | None = None, region: str = "") -> dict:
        """Run one READ operation on any AWS service, for anything the dedicated tools don't
        cover (DynamoDB, SQS, Route 53, EKS, ...). `service` is the boto3 client name ('ec2',
        'dynamodb'), `operation` the API name ('DescribeVpcs' or 'describe_vpcs'), `params` its
        parameters exactly as in the API reference. Only Describe/List/Get/Search/Query/...
        operations; secret-returning ones are refused. Prefer dedicated tools when they exist;
        keep results small with filters and MaxResults."""
        return await _call(ctx, service, operation, params, region, read_only=True)

    @t.destructive
    async def aws_invoke_api(ctx: Context, service: str, operation: str,
                             params: dict[str, Any] | None = None, region: str = "") -> dict:
        """Run ANY operation on any AWS service, including ones that create, change or delete
        resources (e.g. ec2 CreateVpc, dynamodb DeleteTable). Same arguments as aws_query_api.
        Prefer a dedicated tool when one exists; show the user the exact service, operation and
        params and get confirmation first. Many operations accept DryRun=true to test first."""
        return await _call(ctx, service, operation, params, region, read_only=False)
