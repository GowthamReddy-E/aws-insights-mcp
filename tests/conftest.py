import pytest
from moto import mock_aws

from aws_insights_mcp.config import Settings
from aws_insights_mcp.server import create_server

ACCOUNT = "123456789012"  # moto's default account
REGION = "us-east-1"


@pytest.fixture(autouse=True)
def _isolated_env(tmp_path, monkeypatch):
    """Fake credentials and a mocked AWS (moto) for every test; never touch the developer's real
    ~/.aws config, credentials, env vars or audit log."""
    import os

    for k in list(os.environ):
        if k.startswith("AWS_"):
            monkeypatch.delenv(k)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "aws-config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "aws-credentials"))
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")  # no instance-metadata network calls
    path = tmp_path / "audit.jsonl"
    monkeypatch.setenv("AWS_MCP_AUDIT_LOG", str(path))
    with mock_aws():
        yield path


def make_settings(**kw) -> Settings:
    return Settings(_env_file=None, **kw)


def server(**kw):
    return create_server(make_settings(**kw))
