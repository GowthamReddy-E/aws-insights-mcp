# Changelog

## Unreleased

### Added
- Settings (`AWS_MCP_*`): read-only by default, toolset selection, region and account
  allow-lists, assume-role, output budget, retries/timeout, audit log path.
- boto3 session/client cache with self-refreshing assumed-role credentials and friendly error
  messages for expired/missing credentials, access denied and missing region.
- `sts_whoami` tool.
- Tests with moto (no real AWS needed).
