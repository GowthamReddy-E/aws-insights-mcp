# Changelog

## Unreleased

### Fixed
- Flaky `test_cloudwatch_metric_summary_and_downsampling`: it failed when it ran in the first
  second of a minute (seen on Windows CI).

## 0.4.0

### Added
- `aws_retrieve_skill` (group `docs`, KAN-99): an AWS skill's `SKILL.md` or one reference file
  from AWS's hosted skills registry (the official AWS MCP server's `retrieve_skill`), chunked;
  skill names and file paths validated; "not found" points to skill search. Works on any machine
  without locally installed skills.

### Fixed
- `aws_search_documentation` with topic `agent_skills` kept only rank and title: results now
  include `skill_name` and `skill_description`.
- `aws_read_documentation` and `aws_retrieve_skill` size chunks by their JSON-encoded length, so
  large chunks (many newlines or quotes) no longer overflow the output budget and come back
  truncated.

## 0.3.0

### Added
- `aws_search_documentation` (group `docs`, KAN-98): searches AWS documentation, API references,
  What's New posts and troubleshooting guides through AWS's hosted MCP service, SigV4-signed
  with the server's credentials when available (works without them). Results capped (10, excerpts
  2500 chars); up to 3 topics. `AWS_MCP_DOCS_SEARCH_URL` picks the endpoint
  (`https://<service>.<region>.api.aws` only) or `off` hides the tool. `httpx2` is now a direct
  dependency.

## 0.2.0

### Fixed
- `aws login` profiles work out of the box: `botocore[crt]` is now a dependency (it failed with
  "Missing Dependency: ... requires an additional dependency").
- The audit log records the profile from `AWS_PROFILE` (it said `default` unless
  `AWS_MCP_PROFILE` was set).

### Added
- Coverage of the official AWS MCP server's features (KAN-18):
  - Write tools, registered only with `AWS_MCP_READ_ONLY=false` and audited:
    `ec2_run_instance` (Amazon Linux 2023 default, IMDSv2 required, tags, `dry_run`),
    `ec2_start_instance`, `ec2_stop_instance`, `ec2_reboot_instance`, `ec2_terminate_instance`,
    `s3_put_object`, `s3_get_upload_url`, `s3_delete_object`, `ecs_update_service_count`,
    `lambda_invoke`.
  - Any-service API calls: `aws_query_api` (read operations; group `api`) and `aws_invoke_api`
    (any operation, write mode). Secret-returning operations are refused, secret-looking values
    and Lambda env values masked, streaming bodies dropped.
  - `aws_list_regions`, `aws_get_regional_availability` (group `regions`),
    `aws_read_documentation` (docs.aws.amazon.com only; group `docs`), `s3_get_presigned_url`.
  - `docs/iam-policy-write.json`; the read-only policy gains `ec2:DescribeRegions` and
    `ssm:GetParameter(s)ByPath` for the region tools.

## 0.1.0

### Added
- Settings (`AWS_MCP_*`): read-only by default, toolset selection, region and account
  allow-lists, assume-role, output budget, retries/timeout, audit log path.
- boto3 session/client cache with self-refreshing assumed-role credentials and friendly error
  messages for expired/missing credentials, access denied and missing region.
- `sts_whoami` tool.
- Read tools for EC2, S3, CloudWatch Logs, CloudWatch, ECS, Lambda, CloudFormation, IAM and Cost
  Explorer (24 tools), with pagination, time ranges like `6h`, output budgets, S3 reads capped and
  text-only, Lambda env values hidden, and S3 bucket regions checked against the allow-list.
- `docs/iam-policy-readonly.json`: least-privilege policy for the read tools.
- Insight tools: `cloudwatch_analyze_alarm`, `cloudformation_analyze_stack_failure`,
  `ecs_analyze_deployment`, `lambda_analyze_errors`, `cost_explain_spike`, each returning a
  `verdict` plus evidence, with per-section errors instead of all-or-nothing failures.
- Prompts: `investigate_alarm`, `explain_cost_spike`, `debug_failed_deploy`.
- CloudTrail: `cloudtrail_lookup_events`, `cloudtrail_who_changed`.
- Cost waste: `cost_find_waste` (unattached EBS, unused Elastic IPs, long-stopped instances, old
  snapshots, idle instances, load balancers without targets; approximate monthly savings).
- RDS: `rds_list_instances`, `rds_get_instance`, `rds_list_clusters`, `rds_analyze_performance`.
- Load balancers: `elb_list_load_balancers`, `elb_get_load_balancer`, `elb_get_target_health`,
  `elb_analyze_health`.
- Large-account limits: `cost_find_waste` caps items scanned (2000 per category), load balancers
  checked (50) and wall time (90 s), reporting what was skipped; `ecs_list_clusters` caps at 500.
- Packaging: CI `package` job builds the sdist/wheel, installs the wheel without dev extras in a
  clean venv and smoke-tests the real server (`scripts/smoke_test.py`); tag-driven release
  workflow publishing to PyPI via Trusted Publishing.
- SECURITY.md, CONTRIBUTING.md (incl. release steps).
- Animated setup walkthroughs in the README (generated SVGs in `docs/demo/`): macOS clone +
  `claude mcp add`, JSON config with `uvx`, Linux, and Windows PowerShell; `tests/test_demo.py`
  keeps them up to date and free of real account IDs or keys.

### Fixed
- Lock file pins networkx per Python version, so installs work on Python 3.11.
- Audit-log permission test skipped on Windows; repo renamed to `aws-insights-mcp` (the old
  trailing-dot name broke Windows checkouts).
- Tests with moto (no real AWS needed).
