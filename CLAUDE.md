# AWS Insights MCP server

Python 3.11+ MCP server (MCP SDK v2 `MCPServer`, boto3, pydantic-settings) for investigating and
operating AWS accounts. Read-only by default. Default branch: `aws-mcp-main`.
Repo: https://github.com/GowthamReddy-E/aws-insights-mcp (renamed from `aws-insights-mcp.`; the
old trailing-dot name broke Windows checkouts).

## Commands
- Setup: `python3.12 -m venv .venv && .venv/bin/pip install -e ".[dev]" -c requirements-lock.txt`
- Test: `.venv/bin/pytest -q` (moto, no real AWS). Lint: `.venv/bin/ruff check .`
- Run (stdio): `.venv/bin/aws-insights-mcp` (reads `AWS_MCP_*` plus the standard boto3 env/config)
- Packaging check: `uv build && python scripts/smoke_test.py <venv>/bin/aws-insights-mcp` (CI job
  `package`); release = push tag `v<version>` (`.github/workflows/release.yml`, see CONTRIBUTING.md).
  Update `EXPECTED_TOOLS` in `scripts/smoke_test.py` when adding tools.
- Setup videos: `python docs/demo/make_setup_demo.py` regenerates `docs/demo/*.svg` (commit both;
  `tests/test_demo.py` fails when stale). Placeholders only: `my-readonly`, `123456789012`.

## Layout
- `config.py`: settings (`AWS_MCP_*`); `server.py`: `create_server`
- `session.py`: `AwsSessions` (boto3 session, assume-role, client cache, region/account
  allow-lists), `AwsError` (a `ToolError`), `explain()` maps botocore errors to short messages.
- `audit.py`: JSON-lines audit log of write calls, secrets redacted.
- `tools/<service>.py`: `register(t: Registrar)`; groups in `tools/__init__.py` (`sts` always on).
  `tools/insights.py`: one-call `*_analyze_*` / `*_explain_*` tools (verdict + evidence, per-section
  errors via `_Errors.guard`); `tools/insights_ops.py`: more of them (CloudTrail, waste, RDS, ELB),
  same `insights` group; `prompts.py`: prompts, registered only with the insights group.
  `tools/_common.py`: `run()` (boto3 in a thread + error mapping), `compact`, output budget.
  `tools/api.py`: `aws_query_api` / `aws_invoke_api` (any service; secret ops refused, values
  masked); `tools/regions.py`; `tools/docs.py` (docs.aws.amazon.com only, `_fetch` patched in tests).
  `tools/docs_search.py`: docs search and AWS skills via AWS's hosted MCP service (SigV4 when
  credentials exist; `hosted_call` patched in tests, never hit the network). Chunked text tools
  size chunks with `chunk_end()` (JSON-encoded length vs output budget).
  Write tools live next to the read tools of their service (`ec2.py`, `s3.py`, `ecs.py`, `lambda_.py`).

## Rules
- Tool names: `<service>_<verb>_<noun>` (`ec2_list_instances`, `logs_search_events`); verbs get /
  list / search / query / start / stop / reboot / invoke / update / delete; insight tools
  `<service>_analyze_*` / `_explain_*`.
- Pick the decorator by effect: `@t.read`, `@t.write`, `@t.destructive`. Read-only mode relies on it.
- Every AWS call goes through `aws(ctx).client(service, region)` (allow-lists) inside `await run(...)`.
  Never create boto3 clients directly in tools. Raise `AwsError` for expected failures.
- Paginate with explicit `limit` / `next_token`; never return unbounded lists or raw object bodies.
- Credentials: never add settings that hold keys or secrets; rely on the boto3 chain.
- Every new tool: a moto test in `tests/test_tools.py` + README table row.
- **Secrets:** never commit `.env` or real account IDs/ARNs. Review `git diff --staged` before committing.
  Tests must not read real `~/.aws` or write the real audit log (`tests/conftest.py`).
- CI job `test` is bound to required checks `test (3.11|3.12|3.13)`: never rename it or add
  matrix keys. Bump the version in `pyproject.toml` and `__init__.py`, add a CHANGELOG entry.
- Commits/PRs: first line `Fixes: Gowtham KAN-<n> --> <type>: <summary>` (no `/`; `KAN-<n>` autolinks to Jira), then sections Fixes /
  Description / Root Cause / Test Case / Reviewers. PRs into `aws-mcp-main` use the PR template.
