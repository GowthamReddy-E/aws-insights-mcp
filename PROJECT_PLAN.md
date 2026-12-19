# AWS MCP Server — Project Plan

An open-source [Model Context Protocol](https://modelcontextprotocol.io) (MCP) server that lets AI
assistants (Claude Code, Claude Desktop, Cursor, ...) **investigate and operate AWS accounts**:
why an alarm fired, why a CloudFormation stack or ECS deployment failed, what is driving cost, with
**read-only by default**, **region/account allow-lists** and **toolset filtering**.

Fourth server in the family, after `Jenkins_mcp`, `gh-insights-mcp` and `atlassian-insights-mcp`.
Same architecture and conventions.

Repo: https://github.com/GowthamReddy-E/aws-insights-mcp

---

## 0. Naming conventions

| Thing | Name | Pattern (shared with siblings) |
|-------|------|--------------------------------|
| Local folder | `AWS/` | product name |
| GitHub repo / PyPI / console script | `aws-insights-mcp` | `<product>-insights-mcp` (free on PyPI, checked 2026-12-19) |
| Python package | `aws_insights_mcp` | package name with `_` |
| MCP server name (`claude mcp add`) | `aws` | short product name |
| Env var prefix | `AWS_MCP_*` | not `AWS_*`: boto3 owns `AWS_PROFILE`, `AWS_REGION`, ... |
| Default branch | `aws-mcp-main` | `<product>-mcp-main` |
| Toolset groups | `ec2`, `s3`, `logs`, `cloudwatch`, `ecs`, `lambda`, `cloudformation`, `iam`, `cost` | AWS service name |
| Tool names | `ec2_list_instances`, `logs_search_events` | `<service>_<verb>_<noun>`, snake_case |
| Insight tools | `cloudformation_analyze_stack_failure` | `<service>_<outcome>` |
| Prompts | `investigate_alarm`, `explain_cost_spike` | `<verb>_<noun>` |
| Commits / PRs | Fixes / Description / Root Cause / Test Case / Reviewers | same as Jenkins MCP |

**Verbs (fixed vocabulary):** `get`, `list`, `search`, `query`, `start` / `stop` / `reboot`,
`invoke`, `update`, `delete` 🛑, `analyze` / `explain` (insight tools).

---

## 1. Goals and non-goals

### Goals
1. **Answers, not raw API calls.** One call explains a failure: alarm → metric history → related
   log errors → recent deployments.
2. **Safe by default.** Every tool is tagged read / write / destructive. `AWS_MCP_READ_ONLY=true` is
   the **default**; writes only appear when it is set to `false`. Destructive tools need confirmation.
   `AWS_MCP_ALLOWED_REGIONS` / `AWS_MCP_ALLOWED_ACCOUNTS` block calls outside the allow-list.
3. **No stored secrets.** Credentials come from the standard boto3 chain (profile, SSO, env,
   instance/task role, optional `AWS_MCP_ASSUME_ROLE_ARN`). Nothing secret in `.env`.
4. **Small outputs.** Paginate server-side, trim to the fields that matter, cap log lines and
   S3 object sizes, summarize metrics instead of dumping datapoints.
5. **Pairs with siblings.** Jenkins deploy failed → check the ECS service; file a Jira bug with the
   CloudWatch evidence.

### Non-goals (v1)
- Creating/deleting infrastructure (that's IaC's job), IAM writes, billing changes, Organizations admin.

---

## 2. Configuration

| Variable | Default | Purpose |
|----------|---------|---------|
| `AWS_PROFILE` / `AWS_REGION` | boto3 defaults | standard boto3 settings, passed through |
| `AWS_MCP_READ_ONLY` | `true` | hide write and destructive tools |
| `AWS_MCP_TOOLSETS` | all | comma list of toolsets to load |
| `AWS_MCP_ALLOWED_REGIONS` | any | comma list; other regions rejected |
| `AWS_MCP_ALLOWED_ACCOUNTS` | any | comma list of account IDs; checked via STS at startup |
| `AWS_MCP_ASSUME_ROLE_ARN` | unset | assume this role for every call |
| `AWS_MCP_AUDIT_LOG` | unset | path for a JSON-lines audit log of write calls |
| `AWS_MCP_MAX_OUTPUT_CHARS` | `20000` | output budget per tool result |

---

## 3. Project structure

```
aws-insights-mcp/
├── .github/
│   ├── workflows/ci.yml          # test (3.11/3.12/3.13), ruff
│   ├── workflows/pr-title.yml
│   ├── CODEOWNERS, dependabot.yml, pull_request_template.md
├── docs/iam-policy-readonly.json # least-privilege policy for read-only mode
├── src/aws_insights_mcp/
│   ├── __init__.py, __main__.py
│   ├── server.py                 # FastMCP setup, toolset filtering, read-only gating
│   ├── config.py                 # pydantic-settings, AWS_MCP_*
│   ├── session.py                # boto3 session/client cache, assume-role, allow-list checks
│   ├── audit.py                  # write-call audit log
│   ├── prompts.py
│   └── tools/
│       ├── _common.py            # pagination, trimming, ClientError → friendly errors
│       ├── sts.py  ec2.py  s3.py  logs.py  cloudwatch.py  ecs.py
│       ├── lambda_.py  cloudformation.py  iam.py  cost.py
│       └── insights.py
├── tests/                        # moto-mocked; no real AWS in CI
├── CHANGELOG.md  CLAUDE.md  CONTRIBUTING.md  SECURITY.md  LICENSE  README.md
├── pyproject.toml
└── requirements-lock.txt
```

---

## 4. Tools (v1)

| Toolset | Read | Write (hidden in read-only) |
|---------|------|------------------------------|
| sts | `sts_whoami` | |
| ec2 | `ec2_list_instances`, `ec2_get_instance`, `ec2_list_security_groups` | `ec2_start_instance`, `ec2_stop_instance`, `ec2_reboot_instance` |
| s3 | `s3_list_buckets`, `s3_list_objects`, `s3_get_object` (size-capped, text only) | `s3_delete_object` 🛑 |
| logs | `logs_list_groups`, `logs_search_events`, `logs_query_insights` | |
| cloudwatch | `cloudwatch_list_alarms`, `cloudwatch_get_metric` | |
| ecs | `ecs_list_services`, `ecs_get_service`, `ecs_list_tasks` | `ecs_update_service_count` |
| lambda | `lambda_list_functions`, `lambda_get_function` | `lambda_invoke` 🛑 |
| cloudformation | `cloudformation_list_stacks`, `cloudformation_get_stack`, `cloudformation_list_stack_events` | |
| iam | `iam_get_role`, `iam_simulate_policy` | |
| cost | `cost_get_spend`, `cost_get_forecast` | |

**Insight tools** (`insights.py`):
- `cloudwatch_analyze_alarm`: alarm state history + metric around the breach + top log errors.
- `cloudformation_analyze_stack_failure`: first failed resource event and its reason, rollback chain.
- `ecs_analyze_deployment`: deployment status, stopped-task reasons, failing health checks, container logs.
- `lambda_analyze_errors`: error/throttle metrics + recent error log lines.
- `cost_explain_spike`: day-over-day / service / usage-type breakdown of a spend jump.

**Prompts:** `investigate_alarm`, `explain_cost_spike`, `debug_failed_deploy`.

---

## 5. Milestones

1. **Skeleton:** config, session, server, `sts_whoami`, CI green with moto.
2. **Read tools** for all toolsets, with output budgets and tests.
3. **Insight tools + prompts.**
4. **Write tools** behind read-only gating, audit log, confirmations.
5. **Docs + release v0.1.0** (README, IAM policy, demo), PyPI publishing.
