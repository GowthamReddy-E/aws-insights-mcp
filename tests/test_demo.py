"""The setup demo SVGs in docs/demo must stay valid, up to date, complete and free of secrets."""

import importlib.util
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

DEMO_DIR = Path(__file__).resolve().parents[1] / "docs" / "demo"


def _generator():
    spec = importlib.util.spec_from_file_location("make_setup_demo", DEMO_DIR / "make_setup_demo.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GEN = _generator()


@pytest.mark.parametrize("demo", list(GEN.DEMOS))
def test_demo_svg_is_up_to_date_and_valid(demo):
    svg = GEN.out_path(demo)
    assert svg.read_text(encoding="utf-8").replace("\r\n", "\n") == GEN.build(demo), (
        f"{svg.name} is stale: run `python docs/demo/make_setup_demo.py`"
    )
    assert ET.fromstring(GEN.build(demo)).tag.endswith("svg")


@pytest.mark.parametrize("demo,must_show", [
    ("setup-clone-cli", ["git clone https://github.com/GowthamReddy-E/aws-insights-mcp.git",
                         "aws sso login --profile my-readonly", "claude mcp add aws --scope user",
                         "AWS_MCP_ALLOWED_ACCOUNTS=123456789012", "/.venv/bin/aws-insights-mcp",
                         "claude mcp list", "cloudwatch_analyze_alarm"]),
    ("setup-json-config", ["brew install uv awscli", '"command": "uvx"', '"mcpServers"',
                           "aws-insights-mcp.git", "claude_desktop_config.json", "cost_find_waste"]),
    ("setup-linux", ["sudo apt install -y python3.12", "https://astral.sh/uv/install.sh",
                     "awscli-exe-linux-x86_64.zip", "sudo ./aws/install", "~/.cursor/mcp.json",
                     "/.venv/bin/aws-insights-mcp", "instance/task role", "cloudtrail_who_changed"]),
    ("setup-windows", ["winget install -e --id Python.Python.3.12", "astral-sh.uv",
                       "Amazon.AWSCLI", "PS&gt; ", "\\.venv\\Scripts\\aws-insights-mcp.exe",
                       "%APPDATA%\\Claude\\claude_desktop_config.json", "where.exe uvx",
                       "%USERPROFILE%\\.aws\\config", "rds_analyze_performance"]),
])
def test_demo_covers_all_steps_with_placeholders_only(demo, must_show):
    text = GEN.build(demo)
    for snippet in ["1/4", "2/4", "3/4", "4/4", *must_show]:
        assert snippet.replace('"', "&quot;") in text or snippet in text, snippet
    assert "my-readonly" in text
    assert not re.search(r"AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}|ghp_|aws_secret_access_key", text)
    accounts = set(re.findall(r"\b\d{12}\b", text))
    assert accounts <= {"123456789012"}, accounts  # placeholder account only


@pytest.mark.parametrize("demo", list(GEN.DEMOS))
def test_static_frames_render(demo):
    for t in (1.0, 12.0, 20.0, 28.0, 40.0):
        ET.fromstring(GEN.build(demo, at=t))
