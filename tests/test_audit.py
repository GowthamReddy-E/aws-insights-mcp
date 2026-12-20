import json
import os

from aws_insights_mcp.audit import AuditLog, redact


def test_redacts_secrets_and_long_values():
    out = redact({"SecretAccessKey": "abc", "token": "t", "body": "x" * 600, "n": 1})
    assert out["SecretAccessKey"] == "***" and out["token"] == "***" and out["n"] == 1
    assert out["body"].startswith("<600 chars, sha256:")


def test_writes_private_json_lines(tmp_path):
    path = tmp_path / "a" / "audit.jsonl"
    log = AuditLog(str(path), "dev")
    log.record("ec2_stop_instance", {"instance_id": "i-1"}, outcome="ok", duration_ms=5,
               identity="arn:aws:sts::123456789012:assumed-role/x/y")
    entry = json.loads(path.read_text())
    assert entry["tool"] == "ec2_stop_instance" and entry["profile"] == "dev"
    assert entry["identity"].endswith("/x/y") and entry["args"] == {"instance_id": "i-1"}
    if os.name != "nt":  # Windows has no POSIX permission bits
        assert oct(os.stat(path).st_mode & 0o777) == "0o600"


def test_off_disables_the_file():
    assert AuditLog("off", None).path is None
