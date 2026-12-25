# aws-insights-mcp

An open-source [Model Context Protocol](https://modelcontextprotocol.io) (MCP) server that lets AI
assistants (Claude Code, Claude Desktop, Cursor, ...) investigate and operate AWS accounts.

- **Read-only by default.** Tools that change AWS only exist when `AWS_MCP_READ_ONLY=false`.
- **No stored secrets.** Uses your normal AWS credentials (profile, SSO, env, instance role).
- **Region and account allow-lists** so the model can't wander into production by accident.
- **Small outputs.** Results are compacted and capped.

> Work in progress: 48 read-only tools, plus 11 write tools in write mode (milestones 1-3, CloudTrail, cost waste, RDS, load balancers, any-service API calls, regions, docs read and search, AWS skills). See [PROJECT_PLAN.md](PROJECT_PLAN.md) for the roadmap.

## Install

Two ways to set it up. Both use your normal AWS login (a read-only profile, SSO or an instance
role); **no access keys go into the MCP config**.

### Option A: clone + `claude mcp add` (macOS)

<p align="center"><img src="docs/demo/setup-clone-cli.svg" alt="Animated walkthrough on macOS: install, create a read-only AWS profile with SSO, claude mcp add, ask Claude which alarms are firing" width="900"></p>

```bash
git clone https://github.com/GowthamReddy-E/aws-insights-mcp.git
cd aws-insights-mcp
python3.12 -m venv .venv && .venv/bin/pip install -e . -c requirements-lock.txt
aws sso login --profile my-readonly        # a profile with docs/iam-policy-readonly.json

claude mcp add aws --scope user \
  -e AWS_PROFILE=my-readonly -e AWS_MCP_REGION=us-east-1 \
  -e AWS_MCP_ALLOWED_ACCOUNTS=123456789012 \
  -- "$(pwd)/.venv/bin/aws-insights-mcp"
claude mcp list                            # aws: ... ✔ Connected
```

### Option B: JSON config, no clone (`uvx`)

<p align="center"><img src="docs/demo/setup-json-config.svg" alt="Animated walkthrough: install uv and the AWS CLI, create a read-only profile, paste the JSON config, restart and check" width="900"></p>

Works in Claude Desktop (`~/Library/Application Support/Claude/claude_desktop_config.json` on
macOS, `%APPDATA%\Claude\claude_desktop_config.json` on Windows), Cursor (`~/.cursor/mcp.json`)
and Claude Code (`.mcp.json` in a project):

```json
{
  "mcpServers": {
    "aws": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/GowthamReddy-E/aws-insights-mcp.git",
               "aws-insights-mcp"],
      "env": {
        "AWS_PROFILE": "my-readonly",
        "AWS_MCP_REGION": "us-east-1",
        "AWS_MCP_ALLOWED_ACCOUNTS": "123456789012"
      }
    }
  }
}
```

After the first PyPI release, `"args": ["aws-insights-mcp"]` is enough (or `pip install
aws-insights-mcp`). Fully quit and reopen the app after editing the file.

### Linux and Windows

<p align="center"><img src="docs/demo/setup-linux.svg" alt="Animated walkthrough on Linux: install Python, git, uv and AWS CLI v2; Option A with claude mcp add; Option B JSON config; check and ask who changed a security group" width="900"></p>
<p align="center"><img src="docs/demo/setup-windows.svg" alt="Animated walkthrough on Windows PowerShell: winget installs Python, git, uv and AWS CLI; Option A with claude mcp add; Option B JSON config; restart, check and ask about database performance" width="900"></p>

- **Linux:** `sudo apt install -y python3.12 python3.12-venv git unzip` (Fedora/RHEL: `dnf`), uv
  via `curl -LsSf https://astral.sh/uv/install.sh | sh`, AWS CLI v2 from the official zip. On EC2
  or ECS you can skip the profile: the instance / task role is used.
- **Windows (PowerShell):** `winget install -e --id Python.Python.3.12`, `Git.Git`,
  `astral-sh.uv`, `Amazon.AWSCLI`; use `py -3.12 -m venv .venv`, `.venv\Scripts\pip install -e .`,
  backticks for line continuation, and `"$PWD\.venv\Scripts\aws-insights-mcp.exe"` as the
  command. If an app can't find `uvx`, put the full path from `where.exe uvx` in `"command"`.

Requires Python 3.11+. Use a role with only [docs/iam-policy-readonly.json](docs/iam-policy-readonly.json);
see [SECURITY.md](SECURITY.md). The walkthroughs are generated from
[docs/demo/make_setup_demo.py](docs/demo/README.md).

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
| `AWS_MCP_DOCS_SEARCH_URL` | `https://aws-mcp.us-east-1.api.aws/mcp` | AWS's hosted MCP service used by `aws_search_documentation` and `aws_retrieve_skill`; `off` hides both |

## Tools

All tools in this table are read-only (write tools are [below](#write-tools-write-mode-only)). Most take an optional `region`; list tools take `limit` and
return `next_token` when there are more results. Times accept `30m`, `6h`, `2d`, `1w` (ago) or
ISO dates.

| Tool | Group | What it does |
|------|-------|--------------|
| `sts_whoami` | sts | account, ARN, region and safety settings the server is using |
| `ec2_list_instances` | ec2 | instances, filtered by state, Name tag, any tag or IDs |
| `ec2_get_instance` | ec2 | one instance: network, security groups, IAM role, volumes, status checks |
| `ec2_list_security_groups` | ec2 | inbound rules summarized; rules open to the internet flagged |
| `s3_list_buckets` | s3 | buckets with creation date and region |
| `s3_list_objects` | s3 | objects and sub-folders under a prefix |
| `s3_get_object` | s3 | the start of a text object (max 200 KB); binary objects return metadata only |
| `logs_list_groups` | logs | log groups with size and retention |
| `logs_search_events` | logs | filter-pattern search in one log group |
| `logs_query_insights` | logs | Logs Insights query; waits up to 60 s, resumable with `query_id` |
| `cloudwatch_list_alarms` | cloudwatch | metric and composite alarms, by state or name prefix |
| `cloudwatch_get_metric` | cloudwatch | min / max / avg / latest plus up to 60 points for one metric |
| `ecs_list_clusters` | ecs | clusters with service and task counts |
| `ecs_list_services` | ecs | services with counts and rollout state |
| `ecs_get_service` | ecs | deployments, recent events, load balancers, network |
| `ecs_list_tasks` | ecs | running or stopped tasks with exit codes and stop reasons |
| `lambda_list_functions` | lambda | functions with runtime, memory, timeout |
| `lambda_get_function` | lambda | configuration and state; env var **names** only, never values |
| `cloudformation_list_stacks` | cloudformation | stacks: active, problem (failed / rolled back), all, or one status |
| `cloudformation_get_stack` | cloudformation | status, parameters, outputs, tags, resources by status, failed resources |
| `cloudformation_list_stack_events` | cloudformation | events newest first; `failed_only` for root causes |
| `iam_get_role` | iam | trust policy, attached and inline policies, last used |
| `iam_simulate_policy` | iam | can this identity do these actions? (IAM policy simulator) |
| `cost_get_spend` | cost | spend by service / account / region / usage type, per day or month |
| `cost_get_forecast` | cost | forecast for the next N days with an 80% interval |
| `cloudtrail_lookup_events` | cloudtrail | who did what: search events by resource, event name or user (write events by default) |
| `rds_list_instances` | rds | DB instances with engine, class, status, Multi-AZ, storage |
| `rds_get_instance` | rds | configuration, backups, pending changes, and the last 24 h of RDS events |
| `rds_list_clusters` | rds | Aurora / Multi-AZ clusters with writer and readers |
| `elb_list_load_balancers` | elb | ALBs / NLBs with type, scheme, state, DNS |
| `elb_get_load_balancer` | elb | listeners, target groups, health checks, target health counts |
| `elb_get_target_health` | elb | every target's state with AWS's reason |
| `s3_get_presigned_url` | s3 | a download link for one object that works without AWS credentials (max 12 h) |
| `aws_query_api` | api | any **read** operation on any AWS service (DynamoDB, SQS, Route 53, EKS, ...); secret-returning operations refused, secret values masked |
| `aws_list_regions` | regions | regions with their opt-in status and whether the allow-list permits them |
| `aws_get_regional_availability` | regions | which regions offer a service (AWS's public infrastructure data) |
| `aws_read_documentation` | docs | an AWS documentation page (docs.aws.amazon.com only) as text, in chunks |
| `aws_search_documentation` | docs | search AWS docs, API references, What's New and troubleshooting guides (via AWS's hosted MCP service); topic `agent_skills` lists AWS skills |
| `aws_retrieve_skill` | docs | an AWS skill's `SKILL.md` or one of its reference files from AWS's hosted skills registry, in chunks |

### Insight tools (one call answers "why?")

Each returns a short `verdict` plus the evidence; parts that fail (e.g. a missing permission)
are listed in `errors` and the rest still comes back.

| Tool | What it does |
|------|--------------|
| `cloudwatch_analyze_alarm` | state history, metric around the last breach (peak vs threshold), top log errors near it; composite alarms list their children |
| `cloudformation_analyze_stack_failure` | first real failure of the latest operation (skips "cancelled" noise), follows failed nested stacks |
| `ecs_analyze_deployment` | rollout state, stop reasons and exit codes, problem events, target health, last log lines of stopped containers |
| `lambda_analyze_errors` | invocations, errors, error rate, throttles, max duration vs timeout, top error lines |
| `cost_explain_spike` | one day vs the previous N days by service, then the top service by usage type (2-3 Cost Explorer requests) |
| `cloudtrail_who_changed` | latest change to a resource, changes grouped by identity, failed attempts, timeline |
| `cost_find_waste` | unattached volumes, unused Elastic IPs, long-stopped instances, old snapshots, idle instances, load balancers without targets, with estimated monthly savings |
| `rds_analyze_performance` | CPU, memory, storage, latency, I/O queue, credits, replica lag, flags and recent events |
| `elb_analyze_health` | unhealthy targets with reasons; 5xx split between load balancer and app; p99 latency |

**Docs search and AWS skills** go through AWS's hosted MCP service (the backend of the official
AWS MCP server), since AWS has no separate public API for either. Skills come from AWS's
registry, so any machine or MCP client gets them without installing skills locally. Requests are SigV4-signed with your
credentials when available; no IAM permission is needed, but an SCP denying
`aws:ViaAWSMCPService` blocks it. Set `AWS_MCP_DOCS_SEARCH_URL=off` to keep all traffic to
your own account's APIs.

### Write tools (write mode only)

Registered only with `AWS_MCP_READ_ONLY=false`; every call is written to the audit log. 🛑 marks
destructive tools: clients ask for confirmation, and the model is told to confirm with you first.
[docs/iam-policy-write.json](docs/iam-policy-write.json) lists what the dedicated write tools need.

| Tool | What it does |
|------|--------------|
| `ec2_run_instance` | launch instance(s): latest Amazon Linux 2023 for the type's architecture, default VPC, IMDSv2 required, Name + `created-by` tags, `dry_run` |
| `ec2_start_instance` / `ec2_stop_instance` / `ec2_reboot_instance` | change the state of up to 20 instances |
| `ec2_terminate_instance` 🛑 | terminate up to 20 instances |
| `s3_put_object` | write a text object (max 1 MB) |
| `s3_get_upload_url` | a presigned PUT link to upload a file of any size (max 12 h) |
| `s3_delete_object` 🛑 | delete one object (or one version) |
| `ecs_update_service_count` | scale a service's desired task count (0-1000) |
| `lambda_invoke` 🛑 | run a function synchronously; capped response plus the last 4 KB of its log |
| `aws_invoke_api` 🛑 | **any** operation on any service, including create / change / delete; same safeguards as `aws_query_api` |

`aws_query_api` / `aws_invoke_api` cover what the official AWS MCP server's `run_script` does,
without running code: one API operation per call, through the same allow-lists, output budget and
audit log. They are limited by your IAM permissions, so use a profile that only allows what you
want the model to do.

### Prompts

Shown as slash commands in clients (Claude Code: `/mcp__aws__investigate_alarm`). They only read.

| Prompt | Arguments |
|--------|-----------|
| `investigate_alarm` | `alarm_name`, optional `log_group`, `region` |
| `explain_cost_spike` | optional `day`, `baseline_days` |
| `debug_failed_deploy` | `name`, `kind` (`ecs` or `cloudformation`), `cluster` for ECS, optional `region` |

**IAM permissions:** [docs/iam-policy-readonly.json](docs/iam-policy-readonly.json) lists exactly
what the read tools need. Note `s3:GetObject` and `lambda:GetFunction` can expose data: the server
caps object reads and hides Lambda env values, but the permission itself allows more.

**Cost Explorer** charges USD 0.01 per API request; each `cost_*` tool call makes one request per
result page.

## Limits for large accounts

List tools page with `limit` / `next_token`. `cost_find_waste` scans at most 2000 items per
category, checks at most 50 load balancers and 30 instances' CPU (configurable), and stops after
90 s, listing anything skipped under `errors`. `ecs_list_clusters` returns at most 500 clusters.

## Development

```bash
.venv/bin/pip install -e ".[dev]" -c requirements-lock.txt
.venv/bin/pytest -q        # AWS is mocked with moto; no real account needed
.venv/bin/ruff check .
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for the PR process and releasing.

## License

MIT
