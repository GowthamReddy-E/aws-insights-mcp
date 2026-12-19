# aws-insights-mcp

An open-source [Model Context Protocol](https://modelcontextprotocol.io) (MCP) server that lets AI
assistants (Claude Code, Claude Desktop, Cursor, ...) investigate and operate AWS accounts.

- **Read-only by default.** Tools that change AWS only exist when `AWS_MCP_READ_ONLY=false`.
- **No stored secrets.** Uses your normal AWS credentials (profile, SSO, env, instance role).
- **Region and account allow-lists** so the model can't wander into production by accident.
- **Small outputs.** Results are compacted and capped.

> Work in progress (milestone 1 of 5). See [PROJECT_PLAN.md](PROJECT_PLAN.md) for the roadmap.

## Install

```bash
git clone https://github.com/GowthamReddy-E/aws-insights-mcp..git aws-insights-mcp
cd aws-insights-mcp
python3.12 -m venv .venv && .venv/bin/pip install -e . -c requirements-lock.txt
```

Requires Python 3.11+.

## Add to Claude Code

```bash
claude mcp add aws --scope user \
  -e AWS_PROFILE=my-profile -e AWS_MCP_REGION=us-east-1 \
  -- /path/to/aws-insights-mcp/.venv/bin/aws-insights-mcp
```

For SSO profiles, run `aws sso login --profile my-profile` first.

## Configuration

| Variable | Default | Purpose |
|----------|---------|---------|
| `AWS_PROFILE`, `AWS_REGION`, ... | boto3 defaults | standard AWS settings, used as-is |
| `AWS_MCP_PROFILE` / `AWS_MCP_REGION` | unset | override the profile / default region for this server only |
| `AWS_MCP_ASSUME_ROLE_ARN` | unset | assume this role for every call (auto-refreshed) |
| `AWS_MCP_EXTERNAL_ID` | unset | external ID for the assumed role |
| `AWS_MCP_READ_ONLY` | `true` | hide tools that change AWS |
| `AWS_MCP_TOOLSETS` | all | comma list of tool groups to load (`sts` is always loaded) |
| `AWS_MCP_ALLOWED_REGIONS` | any | comma list; other regions are refused |
| `AWS_MCP_ALLOWED_ACCOUNTS` | any | comma list of 12-digit account IDs; others are refused |
| `AWS_MCP_MAX_OUTPUT_CHARS` | `20000` | output budget per tool result |
| `AWS_MCP_MAX_ATTEMPTS` / `AWS_MCP_TIMEOUT` | `3` / `30` | botocore retries / timeout (seconds) |
| `AWS_MCP_AUDIT_LOG` | `~/.aws-insights-mcp/audit.jsonl` | JSON-lines log of write calls; `off` disables it |

## Tools

| Tool | Group | Effect | What it does |
|------|-------|--------|--------------|
| `sts_whoami` | sts | read | account, ARN, region and safety settings the server is using |

## Development

```bash
.venv/bin/pip install -e ".[dev]" -c requirements-lock.txt
.venv/bin/pytest -q        # AWS is mocked with moto; no real account needed
.venv/bin/ruff check .
```

## License

MIT
