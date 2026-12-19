"""boto3 session and client cache with the safety checks every AWS call goes through.

- Credentials come from the boto3 chain, optionally wrapped in an assumed role that refreshes
  itself before it expires.
- `client(service, region)` refuses regions outside AWS_MCP_ALLOWED_REGIONS and, on first use,
  checks the caller's account against AWS_MCP_ALLOWED_ACCOUNTS.
- botocore errors become `AwsError` with a short message the model can act on.
"""

from __future__ import annotations

import threading
from typing import Any

import boto3
import botocore.session
from botocore.config import Config
from botocore.credentials import DeferredRefreshableCredentials
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    NoCredentialsError,
    NoRegionError,
    ProfileNotFound,
    TokenRetrievalError,
)
from mcp.server.mcpserver.exceptions import ToolError

from aws_insights_mcp import __version__
from aws_insights_mcp.config import Settings

# Error codes that mean "fix your credentials", not "retry".
_AUTH_CODES = {
    "ExpiredToken", "ExpiredTokenException", "InvalidClientTokenId", "UnrecognizedClientException",
    "SignatureDoesNotMatch", "AuthFailure", "InvalidToken",
}
_DENIED_CODES = {"AccessDenied", "AccessDeniedException", "UnauthorizedOperation",
                 "Forbidden", "AuthorizationError"}


class AwsError(ToolError):
    """An expected failure; subclasses ToolError so the model sees the message."""


def explain(e: Exception) -> AwsError:
    """Turn a botocore exception into an AwsError with a short, actionable message."""
    if isinstance(e, AwsError):
        return e
    if isinstance(e, ClientError):
        err = e.response.get("Error", {})
        code, msg = err.get("Code", "Error"), err.get("Message", str(e)).rstrip(".")
        op = e.operation_name
        if code in _AUTH_CODES:
            return AwsError(f"AWS rejected the credentials ({code}) on {op}: {msg}. Refresh them "
                            "(e.g. `aws sso login`) and retry.")
        if code in _DENIED_CODES:
            return AwsError(f"Access denied for {op} ({code}): {msg}. The IAM identity needs "
                            "this permission; docs/iam-policy-readonly.json lists what the "
                            "read tools need.")
        return AwsError(f"{op} failed ({code}): {msg}")
    if isinstance(e, NoCredentialsError):
        return AwsError("No AWS credentials found. Set AWS_PROFILE (or AWS_MCP_PROFILE), run "
                        "`aws sso login`, or provide AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY.")
    if isinstance(e, TokenRetrievalError):
        return AwsError(f"AWS SSO session expired: {e}. Run `aws sso login` and retry.")
    if isinstance(e, NoRegionError):
        return AwsError("No AWS region set. Pass `region`, or set AWS_MCP_REGION / AWS_REGION.")
    if isinstance(e, ProfileNotFound):
        return AwsError(f"{e}. Check AWS_PROFILE / AWS_MCP_PROFILE against ~/.aws/config.")
    if isinstance(e, BotoCoreError):
        return AwsError(f"AWS call failed: {e}")
    raise e  # programming errors stay visible


class AwsSessions:
    """Thread-safe: tools run boto3 calls in worker threads."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._lock = threading.Lock()
        self._session: boto3.Session | None = None
        self._clients: dict[tuple[str, str], Any] = {}
        self._identity: dict[str, str] | None = None
        self._config = Config(
            retries={"max_attempts": settings.aws_mcp_max_attempts, "mode": "standard"},
            connect_timeout=settings.aws_mcp_timeout,
            read_timeout=settings.aws_mcp_timeout,
            user_agent_extra=f"aws-insights-mcp/{__version__}",
        )

    # ---- session ----------------------------------------------------------------------------

    def _base_session(self) -> boto3.Session:
        return boto3.Session(profile_name=self.settings.aws_mcp_profile,
                             region_name=self.settings.aws_mcp_region)

    def _assumed_session(self, base: boto3.Session) -> boto3.Session:
        s = self.settings
        sts = base.client("sts", config=self._config)

        def refresh() -> dict[str, str]:
            kwargs: dict[str, Any] = {"RoleArn": s.aws_mcp_assume_role_arn,
                                      "RoleSessionName": s.aws_mcp_role_session_name}
            if s.aws_mcp_external_id:
                kwargs["ExternalId"] = s.aws_mcp_external_id
            c = sts.assume_role(**kwargs)["Credentials"]
            return {"access_key": c["AccessKeyId"], "secret_key": c["SecretAccessKey"],
                    "token": c["SessionToken"], "expiry_time": c["Expiration"].isoformat()}

        core = botocore.session.Session()
        # Standard way to give a botocore session self-refreshing credentials (no public setter).
        core._credentials = DeferredRefreshableCredentials(refresh_using=refresh,
                                                           method="sts-assume-role")
        return boto3.Session(botocore_session=core, region_name=base.region_name)

    def session(self) -> boto3.Session:
        with self._lock:
            if self._session is None:
                base = self._base_session()
                self._session = (self._assumed_session(base)
                                 if self.settings.aws_mcp_assume_role_arn else base)
            return self._session

    # ---- regions / accounts ------------------------------------------------------------------

    @property
    def default_region(self) -> str | None:
        return self.session().region_name

    def resolve_region(self, region: str | None = None) -> str:
        """The region to use: the argument, else the configured default. Enforces the
        allow-list."""
        region = (region or "").strip().lower() or self.default_region
        if not region:
            raise AwsError("No AWS region set. Pass `region`, or set AWS_MCP_REGION / "
                           "AWS_REGION.")
        allowed = self.settings.allowed_regions
        if allowed and region not in allowed:
            raise AwsError(f"Region '{region}' is not allowed "
                           f"(AWS_MCP_ALLOWED_REGIONS={','.join(allowed)}).")
        return region

    def identity(self, region: str | None = None) -> dict[str, str]:
        """Caller identity (cached). Enforces AWS_MCP_ALLOWED_ACCOUNTS."""
        if self._identity is None:
            sts = self._raw_client("sts", self.resolve_region(region))
            try:
                r = sts.get_caller_identity()
            except Exception as e:  # noqa: BLE001 - mapped to AwsError
                raise explain(e) from e
            ident = {"account": r["Account"], "arn": r["Arn"], "user_id": r["UserId"]}
            allowed = self.settings.allowed_accounts
            if allowed and ident["account"] not in allowed:
                raise AwsError(f"Account {ident['account']} is not allowed "
                               f"(AWS_MCP_ALLOWED_ACCOUNTS={','.join(sorted(allowed))}). "
                               "Switch profile/role.")
            self._identity = ident
        return self._identity

    # ---- clients ----------------------------------------------------------------------------

    def _raw_client(self, service: str, region: str) -> Any:
        key = (service, region)
        session = self.session()
        with self._lock:
            if key not in self._clients:
                self._clients[key] = session.client(service, region_name=region,
                                                    config=self._config)
            return self._clients[key]

    def client(self, service: str, region: str | None = None) -> Any:
        """A cached boto3 client, after the region and account checks."""
        region = self.resolve_region(region)
        self.identity(region)
        return self._raw_client(service, region)

    def global_client(self, service: str, region: str | None = None) -> Any:
        """A client for a global (non-regional) service such as IAM, Cost Explorer or S3
        ListBuckets. The region allow-list doesn't apply (there is no region to pick); the
        account allow-list does. `region` pins the endpoint (Cost Explorer: us-east-1)."""
        region = region or self.default_region or "us-east-1"
        self.identity(region)
        return self._raw_client(service, region)
