"""Generate the animated setup walkthroughs in docs/demo/ (one SVG per entry in DEMOS).
Pure Python, no dependencies; rerun after changing the scenes.
(Engine shared with the Jenkins MCP repo; only the scenes differ.)

    python docs/demo/make_setup_demo.py                                   # writes all demos
    python docs/demo/make_setup_demo.py --demo setup-json-config --at 20 -o /tmp/f.svg  # static frame
"""

from __future__ import annotations

import argparse
from html import escape
from pathlib import Path

W, H = 900, 520
PAD_X, TOP, LINE_H = 24, 70, 22
CHAR_W = 8.6           # approx. width of one character; only used for the typing speed
FONT_SIZE = 14
TYPE_CPS = 38          # typing speed (chars/second)
OUT_GAP = 0.35         # pause before each output line
CODE_GAP = 0.12        # pause before each line of file content
SCENE_HOLD = 3.2       # time a finished scene stays on screen

COLORS = {"cmd": "#e6edf3", "prompt": "#3fb950", "out": "#8b949e", "ok": "#3fb950",
          "note": "#d2a8ff", "tool": "#79c0ff", "warn": "#e3b341", "dim": "#6e7681",
          "code": "#a5d6ff"}

# Each scene: (title, [(kind, text), ...]). kind "cmd" is typed after a "$ " prompt, "ps" after
# "PS> ", "ask" after "> "; everything else appears as output ("code" = file content).
# Placeholders only: profile my-readonly, account 123456789012, region us-east-1. Keep lines
# under ~100 characters so they fit the 900 px window.
REPO = "https://github.com/GowthamReddy-E/aws-insights-mcp.git"
UVX_FROM = "git+https://github.com/GowthamReddy-E/aws-insights-mcp.git"

CREDENTIALS_SCENE = ("2/4  AWS credentials: a read-only profile (no access keys in config)", [
    ("note", "# Create an IAM role (or SSO permission set) with docs/iam-policy-readonly.json,"),
    ("note", "# then a CLI profile for it:"),
    ("cmd", "aws configure sso --profile my-readonly"),
    ("cmd", "aws sso login --profile my-readonly"),
    ("cmd", "aws sts get-caller-identity --profile my-readonly"),
    ("ok", '{ "Account": "123456789012", "Arn": "arn:aws:sts::123456789012:assumed-role/ReadOnly/you" }'),
    ("warn", "# Never paste access keys into MCP config. The server uses your profile / SSO / role."),
])


def ask_scene(title: str, first: tuple[str, str]) -> tuple[str, list]:
    return (title, [
        first,
        ("ask", "What alarms are firing right now, and why?"),
        ("tool", '● aws - cloudwatch_list_alarms (state: "ALARM")'),
        ("tool", '● aws - cloudwatch_analyze_alarm (alarm_name: "orders-api-5xx")'),
        ("out", "  ⎿  ALARM: Errors > 5 (peak 41, 6/8 points breaching); top log error x37"),
        ("cmd2", "orders-api-5xx fired at 10:12: 'Task timed out after 3.00 seconds' in orders-api."),
        ("cmd2", "Duration hit the 3 s timeout right after the 10:05 deploy. Raise the timeout or"),
        ("cmd2", "roll back; I changed nothing (the server is read-only)."),
        ("dim", ""),
        ("dim", "Tip: /mcp lists the 41 tools; /mcp__aws__investigate_alarm is a ready-made prompt."),
    ])


CLONE_SCENES = [
    ("1/4  Install (macOS, Python 3.11+)", [
        ("cmd", "brew install python@3.12 awscli"),
        ("cmd", f"git clone {REPO}"),
        ("cmd", "cd aws-insights-mcp"),
        ("cmd", "python3.12 -m venv .venv && .venv/bin/pip install -e ."),
        ("ok", "Successfully installed aws-insights-mcp-0.1.0"),
    ]),
    CREDENTIALS_SCENE,
    ("3/4  Register with Claude Code (read-only is the default)", [
        ("cmd", "claude mcp add aws --scope user \\"),
        ("cont", "    -e AWS_PROFILE=my-readonly \\"),
        ("cont", "    -e AWS_MCP_REGION=us-east-1 \\"),
        ("cont", "    -e AWS_MCP_ALLOWED_ACCOUNTS=123456789012 \\"),
        ("cont", '    -- "$(pwd)/.venv/bin/aws-insights-mcp"'),
        ("out", "Added stdio MCP server aws to user config"),
        ("cmd", "claude mcp list"),
        ("ok", "aws: ~/aws-insights-mcp/.venv/bin/aws-insights-mcp - ✔ Connected"),
    ]),
    ask_scene("4/4  Ask Claude about AWS (new session, any folder)", ("cmd", "claude")),
]

JSON_SCENES = [
    ("1/4  Install uv and the AWS CLI (runs the server without cloning)", [
        ("cmd", "brew install uv awscli"),
        ("dim", "# Linux / Windows: see the Linux and Windows walkthroughs below"),
        ("cmd", "uvx --version"),
        ("ok", "uvx 0.14.0"),
    ]),
    CREDENTIALS_SCENE,
    ("3/4  Paste this into your client's MCP config file", [
        ("note", "# Claude Desktop (macOS): ~/Library/Application Support/Claude/claude_desktop_config.json"),
        ("code", "{"),
        ("code", '  "mcpServers": {'),
        ("code", '    "aws": {'),
        ("code", '      "command": "uvx",'),
        ("code", f'      "args": ["--from", "{UVX_FROM}",'),
        ("code", '               "aws-insights-mcp"],'),
        ("code", '      "env": {'),
        ("code", '        "AWS_PROFILE": "my-readonly",'),
        ("code", '        "AWS_MCP_REGION": "us-east-1",'),
        ("code", '        "AWS_MCP_ALLOWED_ACCOUNTS": "123456789012"'),
        ("code", "      }"),
        ("code", "    }"),
        ("code", "  }"),
        ("code", "}"),
        ("dim", '# After the PyPI release: "args": ["aws-insights-mcp"]'),
    ]),
    ("4/4  Restart the client and check", [
        ("note", "# Save, then fully quit and reopen the app (Claude Desktop: Cmd+Q)."),
        ("note", "# First start downloads the server (~30 s); later starts are instant."),
        ("note", "# Same JSON in Cursor (~/.cursor/mcp.json) and Claude Code (.mcp.json):"),
        ("cmd", "claude mcp list"),
        ("ok", "aws: uvx --from git+.../aws-insights-mcp.git aws-insights-mcp - ✔ Connected"),
        ("ask", "Find wasted spend in us-east-1"),
        ("tool", '● aws - cost_find_waste (region: "us-east-1")'),
        ("cmd2", "~USD 212/month: 6 unattached gp2 volumes (1.2 TB), 3 idle Elastic IPs, 2 idle ALBs."),
    ]),
]

LINUX_SCENES = [
    ("1/4  Install Python 3.11+, git, uv and the AWS CLI (Linux)", [
        ("cmd", "sudo apt install -y python3.12 python3.12-venv git unzip"),
        ("dim", "# Fedora / RHEL: sudo dnf install -y python3.12 git unzip"),
        ("cmd", "curl -LsSf https://astral.sh/uv/install.sh | sh"),
        ("cmd", 'curl -sSo awscliv2.zip "https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip"'),
        ("cmd", "unzip -q awscliv2.zip && sudo ./aws/install"),
        ("cmd", "aws --version"),
        ("ok", "aws-cli/2.22.0 Python/3.12.6 Linux/6.8.0 exe/x86_64"),
    ]),
    ("2/4  Credentials, then Option A: clone + claude mcp add", [
        ("cmd", "aws configure sso --profile my-readonly && aws sso login --profile my-readonly"),
        ("cmd", f"git clone {REPO} && cd aws-insights-mcp"),
        ("cmd", "python3.12 -m venv .venv && .venv/bin/pip install -e ."),
        ("cmd", "claude mcp add aws --scope user \\"),
        ("cont", "    -e AWS_PROFILE=my-readonly -e AWS_MCP_REGION=us-east-1 \\"),
        ("cont", "    -e AWS_MCP_ALLOWED_ACCOUNTS=123456789012 \\"),
        ("cont", '    -- "$(pwd)/.venv/bin/aws-insights-mcp"'),
        ("out", "Added stdio MCP server aws to user config"),
    ]),
    ("3/4  Option B: JSON config, no clone (Cursor, Claude Code .mcp.json)", [
        ("note", "# Cursor: ~/.cursor/mcp.json        Claude Code: .mcp.json in your project"),
        ("code", "{"),
        ("code", '  "mcpServers": {'),
        ("code", '    "aws": {'),
        ("code", '      "command": "uvx",'),
        ("code", f'      "args": ["--from", "{UVX_FROM}",'),
        ("code", '               "aws-insights-mcp"],'),
        ("code", '      "env": {'),
        ("code", '        "AWS_PROFILE": "my-readonly",'),
        ("code", '        "AWS_MCP_REGION": "us-east-1",'),
        ("code", '        "AWS_MCP_ALLOWED_ACCOUNTS": "123456789012"'),
        ("code", "      }"),
        ("code", "    }"),
        ("code", "  }"),
        ("code", "}"),
    ]),
    ("4/4  Check it and ask a question", [
        ("cmd", "claude mcp list"),
        ("ok", "aws: ~/aws-insights-mcp/.venv/bin/aws-insights-mcp - ✔ Connected"),
        ("note", "# On an EC2 instance or in ECS? Skip the profile: the instance/task role is used."),
        ("note", "# Audit log of changes (write tools only): ~/.aws-insights-mcp/audit.jsonl"),
        ("ask", "Who changed security group sg-0abc123 this week?"),
        ("tool", '● aws - cloudtrail_who_changed (resource: "sg-0abc123")'),
        ("cmd2", "AuthorizeSecurityGroupIngress by alice at 2026-12-18 14:02 from 203.0.113.7 (port 22)."),
    ]),
]

WINDOWS_SCENES = [
    ("1/4  Install Python 3.11+, git, uv and the AWS CLI (Windows, PowerShell)", [
        ("ps", "winget install -e --id Python.Python.3.12"),
        ("ps", "winget install -e --id Git.Git"),
        ("ps", "winget install -e --id astral-sh.uv"),
        ("ps", "winget install -e --id Amazon.AWSCLI"),
        ("dim", "# open a new PowerShell window so the new commands are on PATH"),
        ("ps", "aws --version"),
        ("ok", "aws-cli/2.22.0 Python/3.12.6 Windows/11 exe/AMD64"),
    ]),
    ("2/4  Credentials, then Option A: clone + claude mcp add", [
        ("ps", "aws configure sso --profile my-readonly; aws sso login --profile my-readonly"),
        ("dim", "# profiles live in %USERPROFILE%\\.aws\\config"),
        ("ps", f"git clone {REPO}; cd aws-insights-mcp"),
        ("ps", "py -3.12 -m venv .venv; .venv\\Scripts\\pip install -e ."),
        ("ps", "claude mcp add aws --scope user `"),
        ("cont", "    -e AWS_PROFILE=my-readonly -e AWS_MCP_REGION=us-east-1 `"),
        ("cont", "    -e AWS_MCP_ALLOWED_ACCOUNTS=123456789012 `"),
        ("cont", '    -- "$PWD\\.venv\\Scripts\\aws-insights-mcp.exe"'),
        ("out", "Added stdio MCP server aws to user config"),
    ]),
    ("3/4  Option B: JSON config, no clone (Claude Desktop, Cursor)", [
        ("note", "# Claude Desktop: %APPDATA%\\Claude\\claude_desktop_config.json"),
        ("note", "# Cursor: %USERPROFILE%\\.cursor\\mcp.json"),
        ("code", "{"),
        ("code", '  "mcpServers": {'),
        ("code", '    "aws": {'),
        ("code", '      "command": "uvx",'),
        ("code", f'      "args": ["--from", "{UVX_FROM}",'),
        ("code", '               "aws-insights-mcp"],'),
        ("code", '      "env": {'),
        ("code", '        "AWS_PROFILE": "my-readonly",'),
        ("code", '        "AWS_MCP_REGION": "us-east-1",'),
        ("code", '        "AWS_MCP_ALLOWED_ACCOUNTS": "123456789012"'),
        ("code", "      }"),
        ("code", "    }"),
        ("code", "  }"),
        ("code", "}"),
    ]),
    ("4/4  Restart the app, check it and ask", [
        ("note", "# Fully quit the app (tray icon -> Quit) and start it again."),
        ("note", '# App can\'t find uvx? Run  where.exe uvx  and put that full path in "command" (\\\\ in JSON).'),
        ("ps", "claude mcp list"),
        ("ok", "aws: ...\\.venv\\Scripts\\aws-insights-mcp.exe - ✔ Connected"),
        ("ask", "Is the orders-db database the bottleneck?"),
        ("tool", '● aws - rds_analyze_performance (db_instance_id: "orders-db")'),
        ("cmd2", "Yes: CPU max 97%, ReadLatency up to 48 ms, disk queue depth 14 (I/O bound)."),
    ]),
]

# file stem -> (window title, scenes)
DEMOS = {
    "setup-clone-cli": ("AWS Insights MCP: clone + claude mcp add (macOS)", CLONE_SCENES),
    "setup-json-config": ("AWS Insights MCP: JSON config, no clone (uvx)", JSON_SCENES),
    "setup-linux": ("AWS Insights MCP on Linux", LINUX_SCENES),
    "setup-windows": ("AWS Insights MCP on Windows (PowerShell)", WINDOWS_SCENES),
}


TYPED = ("cmd", "ask", "cont", "ps")
PROMPTS = {"cmd": "$ ", "ask": "> ", "ps": "PS> "}


def timeline(scenes: list) -> tuple[list[dict], float]:
    """Compute start/end times of every line and scene."""
    items, t = [], 0.6
    for si, (title, lines) in enumerate(scenes):
        scene_start, y = t, TOP
        scene_items = [{"kind": "title", "text": title, "scene": si, "y": H - 22,
                        "start": scene_start, "type_end": scene_start}]
        for kind, text in lines:
            typed = kind in TYPED
            start = t + (0.25 if typed else CODE_GAP if kind == "code" else OUT_GAP)
            dur = len(text) / TYPE_CPS if typed else 0
            scene_items.append({"kind": kind, "text": text, "scene": si, "y": y,
                                "start": start, "type_end": start + dur})
            t = start + dur + (0.15 if kind == "cont" else 0.3 if typed else 0.1)
            y += LINE_H
        t += SCENE_HOLD
        for it in scene_items:
            it["end"] = t
        items += scene_items
        t += 0.4  # blank screen between scenes
    return items, t


def line_svg(it: dict, idx: int) -> tuple[str, str]:
    """Return (defs, body) for one line."""
    kind, text, y = it["kind"], it["text"], it["y"]
    if kind == "title":
        body = (f'<text x="{W / 2}" y="{y}" text-anchor="middle" class="t title">'
                f'{escape(text)}</text>')
        return "", body
    prefix = PROMPTS.get(kind, "")
    color = COLORS.get({"cont": "cmd", "ask": "cmd", "cmd2": "cmd", "ps": "cmd"}.get(kind, kind), COLORS["cmd"])
    parts = []
    if prefix:
        pc = COLORS["prompt"] if kind in ("cmd", "ps") else COLORS["tool"]
        parts.append(f'<tspan fill="{pc}">{escape(prefix)}</tspan>')
    parts.append(f'<tspan fill="{color}">{escape(text)}</tspan>')
    if kind not in TYPED:  # output appears at once: no clip, so no font can ever cut it off
        return "", f'<text x="{PAD_X}" y="{y}" class="t l{idx}">{"".join(parts)}</text>'
    # Typed lines are revealed by a growing clip at ~CHAR_W per character, which opens to the full
    # window width when typing ends, so wider fonts are never truncated.
    clip = (f'<clipPath id="c{idx}"><rect class="r{idx}" x="{PAD_X - 2}" y="{y - 16}" height="22" '
            f'width="{W}"/></clipPath>')
    body = f'<text x="{PAD_X}" y="{y}" class="t l{idx}" clip-path="url(#c{idx})">{"".join(parts)}</text>'
    return clip, body


def build(demo: str, at: float | None = None) -> str:
    window_title, scenes = DEMOS[demo]
    items, total = timeline(scenes)
    defs, bodies, css = [], [], []

    def p(seconds: float) -> str:  # time -> keyframe percentage of the loop
        return f"{100 * seconds / total:.3f}%"

    for i, it in enumerate(items):
        d, b = line_svg(it, i)
        typed = it["kind"] in TYPED
        prefix_chars = len(PROMPTS.get(it["kind"], ""))
        full = (prefix_chars + len(it["text"])) * CHAR_W + 4  # end of typing (approx.)
        if at is not None:  # static frame
            if not (it["start"] <= at < it["end"]):
                continue
            if typed and at < it["type_end"]:
                frac = (at - it["start"]) / max(it["type_end"] - it["start"], 1e-6)
                d = d.replace(f'width="{W}"', f'width="{prefix_chars * CHAR_W + frac * (full - prefix_chars * CHAR_W):.1f}"')
            defs.append(d)
            bodies.append(b)
            continue
        defs.append(d)
        bodies.append(b)
        css.append(f"@keyframes v{i}{{0%,{p(it['start'] - 0.001)}{{opacity:0}}{p(it['start'])},"
                   f"{p(it['end'] - 0.001)}{{opacity:1}}{p(it['end'])},100%{{opacity:0}}}}"
                   f".l{i}{{opacity:0;animation:v{i} {total:.2f}s linear infinite}}")
        if typed:
            w0 = prefix_chars * CHAR_W
            css.append(f"@keyframes w{i}{{0%,{p(it['start'])}{{width:{w0:.1f}px}}"
                       f"{p(it['type_end'] - 0.001)}{{width:{full:.1f}px}}"
                       f"{p(it['type_end'])},100%{{width:{W}px}}}}"
                       f".r{i}{{animation:w{i} {total:.2f}s linear infinite}}")
    style = (
        ".t{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,'Liberation Mono',monospace;"
        f"font-size:{FONT_SIZE}px;white-space:pre}}"
        ".title{fill:#e6edf3;font-weight:600;font-size:15px}" + "".join(css)
    )
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" role="img" aria-label="Animated walkthrough: {escape(window_title)}">
<title>{escape(window_title)}: {escape(" / ".join(t for t, _ in scenes))}</title>
<style>{style}</style>
<defs>{"".join(defs)}</defs>
<rect width="{W}" height="{H}" rx="10" fill="#0d1117"/>
<rect width="{W}" height="36" rx="10" fill="#161b22"/><rect y="26" width="{W}" height="10" fill="#161b22"/>
<circle cx="22" cy="18" r="6" fill="#ff5f57"/><circle cx="42" cy="18" r="6" fill="#febc2e"/><circle cx="62" cy="18" r="6" fill="#28c840"/>
<text x="{W / 2}" y="23" text-anchor="middle" class="t" fill="#8b949e" style="font-size:13px">{escape(window_title)}</text>
<rect x="0" y="{H - 44}" width="{W}" height="44" fill="#161b22"/><rect x="0" y="{H - 44}" width="{W}" height="1" fill="#30363d"/>
{chr(10).join(bodies)}
</svg>
"""


def out_path(demo: str) -> Path:
    return Path(__file__).with_name(f"{demo}.svg")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", choices=list(DEMOS), help="only this demo (default: all)")
    ap.add_argument("--at", type=float, help="write a static frame at this time (seconds)")
    ap.add_argument("-o", "--out", help="output file (with --demo)")
    a = ap.parse_args()
    for demo in [a.demo] if a.demo else DEMOS:
        out = Path(a.out) if a.out and a.demo else out_path(demo)
        out.write_text(build(demo, a.at), encoding="utf-8")
        _, total = timeline(DEMOS[demo][1])
        print(f"wrote {out} ({out.stat().st_size} bytes, loop {total:.1f}s)")
