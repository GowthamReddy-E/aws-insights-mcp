import boto3
import pytest
from botocore.stub import Stubber
from moto import mock_aws

from aws_insights_mcp.config import Settings
from aws_insights_mcp.server import create_server
from aws_insights_mcp.session import AwsSessions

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


@pytest.fixture
def stubs(monkeypatch):
    """Route AwsSessions.client / global_client for the given services to botocore-stubbed
    clients (for APIs moto lacks). Other services keep using moto. Returns {service: Stubber}."""

    def make(*services: str) -> dict[str, Stubber]:
        clients = {svc: boto3.client(svc, region_name=REGION) for svc in services}
        stubbers = {svc: Stubber(c) for svc, c in clients.items()}
        for st in stubbers.values():
            st.activate()
        real_client, real_global = AwsSessions.client, AwsSessions.global_client

        def client(self, service, region=None):
            if service in clients:
                self.resolve_region(region)
                return clients[service]
            return real_client(self, service, region)

        def global_client(self, service, region=None):
            return clients[service] if service in clients else real_global(self, service, region)

        monkeypatch.setattr(AwsSessions, "client", client)
        monkeypatch.setattr(AwsSessions, "global_client", global_client)
        return stubbers

    return make
