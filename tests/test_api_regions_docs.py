"""aws_query_api / aws_invoke_api (any service), regions and documentation tools."""

import boto3
import pytest

from aws_insights_mcp.tools import docs
from tests.helpers import call, call_error

W = {"aws_mcp_read_only": False}


# ---- aws_query_api ------------------------------------------------------------------------

async def test_query_api_runs_read_operations_on_any_service():
    boto3.client("dynamodb").create_table(
        TableName="orders", BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}])
    r = await call("aws_query_api", {"service": "dynamodb", "operation": "ListTables"})
    assert r["operation"] == "ListTables" and r["response"]["TableNames"] == ["orders"]
    assert r["region"] == "us-east-1"
    r = await call("aws_query_api", {"service": "sqs", "operation": "ListQueues"})
    assert r["response"] == {"note": "AWS returned an empty result (nothing matched)."}
    r = await call("aws_query_api", {"service": "dynamodb", "operation": "describe_table",
                                     "params": {"TableName": "orders"}})
    assert r["operation"] == "DescribeTable"
    assert r["response"]["Table"]["TableStatus"] == "ACTIVE"


async def test_query_api_refuses_writes_and_secrets():
    err = await call_error("aws_query_api", {"service": "dynamodb", "operation": "DeleteTable",
                                             "params": {"TableName": "x"}})
    assert "not a read operation" in err and "aws_invoke_api" in err
    err = await call_error("aws_query_api", {"service": "secretsmanager",
                                             "operation": "GetSecretValue",
                                             "params": {"SecretId": "db"}})
    assert "returns secrets or credentials" in err
    err = await call_error("aws_query_api", {"service": "ssm", "operation": "GetParameter",
                                             "params": {"Name": "p", "WithDecryption": True}})
    assert "returns secrets" in err
    err = await call_error("aws_query_api", {"service": "sts", "operation": "GetSessionToken"})
    assert "returns secrets" in err


async def test_query_api_validates_service_operation_and_params():
    assert "Unknown AWS service 'nosuch'" in await call_error(
        "aws_query_api", {"service": "nosuch", "operation": "ListThings"})
    err = await call_error("aws_query_api", {"service": "dynamodb", "operation": "ListTablez"})
    assert "has no operation 'ListTablez'" in err and "ListTables" in err
    err = await call_error("aws_query_api", {"service": "dynamodb", "operation": "DescribeTable"})
    assert "Parameter validation failed" in err


async def test_query_api_masks_secret_values_and_respects_allow_lists():
    lam = boto3.client("lambda")
    iam = boto3.client("iam")
    role = iam.create_role(RoleName="fn", AssumeRolePolicyDocument="{}")["Role"]["Arn"]
    lam.create_function(FunctionName="fn", Runtime="python3.12", Role=role, Handler="h.h",
                        Code={"ZipFile": b"PK\x05\x06" + b"\x00" * 18},
                        Environment={"Variables": {"DB_PASSWORD": "hunter2", "MODE": "x"}})
    r = await call("aws_query_api", {"service": "lambda", "operation": "GetFunctionConfiguration",
                                     "params": {"FunctionName": "fn"}})
    assert r["response"]["Environment"]["Variables"] == {"DB_PASSWORD": "***", "MODE": "***"}
    assert "hunter2" not in str(r)
    err = await call_error("aws_query_api", {"service": "ec2", "operation": "DescribeVpcs",
                                             "region": "eu-west-1"},
                           aws_mcp_allowed_regions="us-east-1")
    assert "Region 'eu-west-1' is not allowed" in err


async def test_query_api_drops_streams_and_reports_pagination():
    s3 = boto3.client("s3")
    s3.create_bucket(Bucket="raw-bucket")
    for i in range(3):
        s3.put_object(Bucket="raw-bucket", Key=f"k{i}", Body=b"secret-bytes")
    r = await call("aws_query_api", {"service": "s3", "operation": "GetObject",
                                     "params": {"Bucket": "raw-bucket", "Key": "k0"}})
    assert r["response"]["Body"].startswith("<stream omitted") and "secret-bytes" not in str(r)
    r = await call("aws_query_api", {"service": "s3", "operation": "ListObjectsV2",
                                     "params": {"Bucket": "raw-bucket", "MaxKeys": 1}})
    assert r["response"]["KeyCount"] == 1 and "NextContinuationToken" in r["more_results"]


async def test_invoke_api_only_in_write_mode_and_changes_aws(_isolated_env):
    r = await call("aws_invoke_api", {"service": "sqs", "operation": "CreateQueue",
                                      "params": {"QueueName": "jobs"}}, **W)
    assert r["response"]["QueueUrl"].endswith("/jobs")
    assert boto3.client("sqs").list_queues()["QueueUrls"][0].endswith("/jobs")
    err = await call_error("aws_invoke_api", {"service": "secretsmanager",
                                              "operation": "GetSecretValue",
                                              "params": {"SecretId": "x"}}, **W)
    assert "returns secrets" in err
    assert '"tool": "aws_invoke_api"' in _isolated_env.read_text()


# ---- regions ------------------------------------------------------------------------------

async def test_list_regions():
    r = await call("aws_list_regions", aws_mcp_allowed_regions="us-east-1,eu-west-1")
    by_name = {x["region"]: x for x in r["items"]}
    assert r["count"] > 20 and r["default_region"] == "us-east-1"
    assert by_name["eu-west-1"]["allowed"] is True and by_name["ap-south-1"]["allowed"] is False
    assert by_name["us-east-1"]["opt_in_status"] == "opt-in-not-required"


async def test_regional_availability():
    r = await call("aws_get_regional_availability", {"service": "ec2"})
    assert r["name"] == "Amazon Elastic Compute Cloud (EC2)" and "us-east-1" in r["regions"]
    assert r["region_count"] == len(r["regions"])
    r = await call("aws_get_regional_availability",
                   {"service": "ec2", "regions": ["us-east-1", "xx-fake-1"]})
    assert r["requested"] == {"us-east-1": True, "xx-fake-1": False}
    assert "No availability data" in await call_error("aws_get_regional_availability",
                                                      {"service": "not-a-service"})
    assert "Not an AWS service code" in await call_error("aws_get_regional_availability",
                                                         {"service": "../etc"})


# ---- documentation ------------------------------------------------------------------------

PAGE = """<html><head><title>Use IMDSv2 - Amazon EC2</title><script>var x=1;</script></head>
<body><nav>Menu stuff</nav><div id="main-col-body"><h1>Use IMDSv2</h1>
<p>Instances can require  <b>session tokens</b>.</p><ul><li>Step one</li><li>Step two</li></ul>
<svg><title>icon</title></svg><pre>aws ec2 modify-instance-metadata-options \\
  --http-tokens required</pre></div><footer>Copyright</footer></body></html>"""


@pytest.fixture
def fake_fetch(monkeypatch):
    seen = []

    def fetch(url):
        seen.append(url)
        return url, PAGE

    monkeypatch.setattr(docs, "_fetch", fetch)
    return seen


async def test_read_documentation_converts_main_column(fake_fetch):
    url = "https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/imdsv2.html#section"
    r = await call("aws_read_documentation", {"url": url})
    assert fake_fetch == [url.split("#")[0]]
    assert r["title"] == "Use IMDSv2 - Amazon EC2"
    c = r["content"]
    assert c.startswith("# Use IMDSv2") and "session tokens" in c and "- Step two" in c
    assert "```\naws ec2 modify-instance-metadata-options \\\n  --http-tokens required\n```" in c
    assert "Menu stuff" not in c and "var x" not in c and "Copyright" not in c
    assert "next_start_index" not in r  # dropped on the last chunk


async def test_read_documentation_chunks(monkeypatch):
    long_page = "<div id='main-col-body'>" + "".join(
        f"<p>Paragraph {n:04d} " + "x" * 80 + "</p>" for n in range(100)) + "</div>"
    monkeypatch.setattr(docs, "_fetch", lambda url: (url, long_page))
    url = "https://docs.aws.amazon.com/x.html"
    r = await call("aws_read_documentation", {"url": url, "max_chars": 10})  # min chunk 1000
    assert len(r["content"]) == 1000 and r["next_start_index"] == 1000
    assert r["total_chars"] > 9000
    parts = [r["content"]]
    while r.get("next_start_index"):
        r = await call("aws_read_documentation", {"url": url, "max_chars": 4000,
                                                  "start_index": r["next_start_index"]})
        parts.append(r["content"])
    assert "".join(parts).count("Paragraph") == 100



async def test_read_documentation_large_chunks_fit_output_budget(monkeypatch):
    page = "<div id='main-col-body'>" + "<p>line</p>" * 20_000 + "</div>"  # many newlines
    monkeypatch.setattr(docs, "_fetch", lambda url: (url, page))
    r = await call("aws_read_documentation", {"url": "https://docs.aws.amazon.com/x.html",
                                              "max_chars": 30_000})
    assert isinstance(r, dict) and r["next_start_index"] == len(r["content"])  # valid JSON


@pytest.mark.parametrize("url", [
    "http://docs.aws.amazon.com/x.html", "https://evil.example.com/x",
    "https://docs.aws.amazon.com.evil.com/x", "file:///etc/passwd",
])
async def test_read_documentation_only_fetches_aws_docs(fake_fetch, url):
    assert "Only https://docs.aws.amazon.com" in await call_error(
        "aws_read_documentation", {"url": url})
    assert fake_fetch == []


def test_redirects_off_docs_host_are_refused():
    import urllib.request

    from aws_insights_mcp.session import AwsError

    req = urllib.request.Request("https://docs.aws.amazon.com/a")
    with pytest.raises(AwsError):
        docs._SameHostRedirects().redirect_request(req, None, 302, "Found", {},
                                                   "https://evil.example.com/b")
