# Changelog

## Unreleased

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
- Tests with moto (no real AWS needed).
