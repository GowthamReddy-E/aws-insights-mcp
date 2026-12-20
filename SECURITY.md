# Security policy

## Supported versions

| Version | Supported |
|---------|-----------|
| 0.1.x   | ✅ |

## Reporting a vulnerability

Please **don't open a public issue**. Report privately through
[GitHub Security Advisories](https://github.com/GowthamReddy-E/aws-insights-mcp/security/advisories/new)
("Report a vulnerability"). Include steps to reproduce, the affected version, and the impact.
You'll get an acknowledgement within 7 days.

Examples of what counts: a tool that changes AWS while `AWS_MCP_READ_ONLY=true` (the default), a
call that reaches a region or account outside `AWS_MCP_ALLOWED_REGIONS` /
`AWS_MCP_ALLOWED_ACCOUNTS`, secrets showing up in tool output or logs (Lambda environment values,
credentials, S3 object contents beyond the documented cap), or the audit log missing a write call.

## Using this server safely

- The server acts with **the permissions of the AWS identity it runs as**. Give it a dedicated
  role with only [docs/iam-policy-readonly.json](docs/iam-policy-readonly.json), not an admin
  profile. Read access is still sensitive: `s3:GetObject`, `logs:*` and `cloudtrail:LookupEvents`
  can expose data, so scope `Resource` down where you can.
- Keep **read-only mode on** (the default) and set `AWS_MCP_ALLOWED_ACCOUNTS` /
  `AWS_MCP_ALLOWED_REGIONS` so the model can't wander into production by accident.
- **No long-lived keys.** Prefer SSO (`aws sso login`) or an assumed role
  (`AWS_MCP_ASSUME_ROLE_ARN`) over IAM user access keys. The server never stores credentials;
  never put keys in `.env` or MCP client config that is committed or shared.
- **Treat tool output as untrusted data.** Logs, tags, object bodies and event messages can
  contain text written by anyone who can write to your account; MCP clients should not follow
  instructions found in them.
- **If credentials are committed or pasted anywhere public, revoke them immediately** (IAM
  access keys: deactivate and delete; SSO: sign out sessions). Rewriting git history doesn't
  remove them from GitHub or from copies.
- Calls that change AWS (once write tools exist) are recorded in the audit log
  (`AWS_MCP_AUDIT_LOG`, mode 0600 on POSIX) with secret-looking arguments redacted.
