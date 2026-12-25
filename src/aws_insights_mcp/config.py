"""Configuration loaded from environment variables (or a .env file).

Server settings use the `AWS_MCP_` prefix. Credentials are **not** configured here: they come from
the standard boto3 chain (AWS_PROFILE, SSO, env keys, instance/task role), so this file never
holds a secret. `AWS_MCP_PROFILE` / `AWS_MCP_REGION` only override boto3's own defaults.
"""

from __future__ import annotations

import re
from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_REGION_RX = re.compile(r"^[a-z]{2}(-gov|-iso[a-z]*)?-[a-z]+-\d$")
_ACCOUNT_RX = re.compile(r"^\d{12}$")
_ROLE_ARN_RX = re.compile(r"^arn:aws[a-z-]*:iam::\d{12}:role/[\w+=,.@/-]+$")
# https://<service>.<region>.api.aws/... : AWS-hosted MCP endpoints (SigV4 service + region).
_HOSTED_MCP_RX = re.compile(r"^https://([a-z0-9-]+)\.([a-z]{2}(?:-gov)?-[a-z]+-\d)\.api\.aws(/\S*)?$")
DEFAULT_DOCS_SEARCH_URL = "https://aws-mcp.us-east-1.api.aws/mcp"
_OFF = ("", "off", "none", "false", "0")


def _csv(value: str) -> list[str]:
    return [x.strip() for x in value.split(",") if x.strip()]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Overrides for boto3's AWS_PROFILE / AWS_REGION (unset = use boto3's defaults).
    aws_mcp_profile: str | None = None
    aws_mcp_region: str | None = None
    # Assume this role for every call (on top of the base credentials).
    aws_mcp_assume_role_arn: str | None = None
    aws_mcp_external_id: str | None = None
    aws_mcp_role_session_name: str = "aws-insights-mcp"

    # Read-only is the DEFAULT: tools that change AWS are not registered unless this is false.
    aws_mcp_read_only: bool = True
    # Comma-separated tool groups, e.g. "ec2,logs". Empty = all groups.
    aws_mcp_toolsets: str = ""
    # Allow-lists (comma-separated). Empty = any region / any account the credentials reach.
    aws_mcp_allowed_regions: str = ""
    aws_mcp_allowed_accounts: str = ""

    aws_mcp_max_output_chars: int = 20_000
    aws_mcp_max_attempts: int = 3  # botocore retry attempts (standard mode)
    aws_mcp_timeout: float = 30.0  # connect + read timeout, seconds
    # Audit log (JSON lines) of every tool call that changes AWS. "off" disables the file.
    aws_mcp_audit_log: str = "~/.aws-insights-mcp/audit.jsonl"
    # AWS's hosted MCP service, used (SigV4-signed) by aws_search_documentation. "off" hides it.
    aws_mcp_docs_search_url: str = DEFAULT_DOCS_SEARCH_URL

    @model_validator(mode="after")
    def _check(self) -> Settings:
        for region in [*self.allowed_regions, *filter(None, [self.aws_mcp_region])]:
            if not _REGION_RX.match(region):
                raise ValueError(f"Not an AWS region name: '{region}' (e.g. us-east-1).")
        if self.aws_mcp_region and self.allowed_regions and \
                self.aws_mcp_region not in self.allowed_regions:
            raise ValueError(
                f"AWS_MCP_REGION '{self.aws_mcp_region}' is not in AWS_MCP_ALLOWED_REGIONS."
            )
        for account in self.allowed_accounts:
            if not _ACCOUNT_RX.match(account):
                raise ValueError(f"Not a 12-digit AWS account ID: '{account}'.")
        if self.aws_mcp_assume_role_arn and not _ROLE_ARN_RX.match(self.aws_mcp_assume_role_arn):
            raise ValueError(f"Not an IAM role ARN: '{self.aws_mcp_assume_role_arn}'.")
        if self.aws_mcp_max_output_chars < 1000:
            raise ValueError("AWS_MCP_MAX_OUTPUT_CHARS must be at least 1000.")
        url = self.aws_mcp_docs_search_url.strip()
        if url.lower() not in _OFF and not _HOSTED_MCP_RX.match(url):
            raise ValueError("AWS_MCP_DOCS_SEARCH_URL must be an "
                             f"https://<service>.<region>.api.aws URL or 'off' (got '{url}').")
        from aws_insights_mcp.tools import TOOLSETS  # avoid import cycle

        unknown = set(self.toolset_list) - set(TOOLSETS)
        if unknown:
            raise ValueError(
                f"Unknown AWS_MCP_TOOLSETS {sorted(unknown)}; groups: {', '.join(TOOLSETS)}"
            )
        return self

    @property
    def allowed_regions(self) -> list[str]:
        return [r.lower() for r in _csv(self.aws_mcp_allowed_regions)]

    @property
    def allowed_accounts(self) -> set[str]:
        return set(_csv(self.aws_mcp_allowed_accounts))

    @property
    def docs_search(self) -> tuple[str, str, str] | None:
        """(url, SigV4 service, region) of the hosted docs search, or None when it is off."""
        url = self.aws_mcp_docs_search_url.strip()
        m = _HOSTED_MCP_RX.match(url)
        return None if url.lower() in _OFF or not m else (url, m.group(1), m.group(2))

    @property
    def toolset_list(self) -> list[str]:
        """Selected tool groups (empty list = all groups)."""
        return [x.lower() for x in _csv(self.aws_mcp_toolsets)]


@lru_cache
def get_settings() -> Settings:
    return Settings()
