# Setup demos

The animated walkthroughs in the main README are generated, not recorded:

| File | Shows |
|------|-------|
| `setup-clone-cli.svg` | macOS: clone, install, read-only AWS profile (SSO), `claude mcp add`, ask about firing alarms |
| `setup-json-config.svg` | No clone: install uv + AWS CLI, profile, paste the JSON config (`uvx`), restart and check |
| `setup-linux.svg` | Linux: apt/dnf, uv and AWS CLI v2 install, Option A (clone), Option B (Cursor / `.mcp.json`), instance-role tip |
| `setup-windows.svg` | Windows PowerShell: winget installs (Python, git, uv, AWS CLI), Option A (`.venv\Scripts`, backticks), Option B (Claude Desktop / Cursor paths), `where.exe uvx` tip |

```bash
python docs/demo/make_setup_demo.py     # regenerate all demos after editing the scenes
python docs/demo/make_setup_demo.py --demo setup-windows --at 20 -o /tmp/frame.svg  # static frame
```

`tests/test_demo.py` fails if an SVG is out of date with the script, a step is missing, or anything
that looks like a secret appears. Commit the script and the SVGs together. Placeholders only
(profile `my-readonly`, account `123456789012`, region `us-east-1`): never put real account IDs,
ARNs, profile names or keys in it.

The engine is the same as in the Jenkins MCP repo; only the scenes differ.

Want a real screen recording too? Record with QuickTime (File → New Screen Recording), then open
`README.md` on github.com → edit → drag the `.mp4` into the editor. GitHub uploads it and inserts a
link that plays inline. Don't commit video files to the repo: GitHub won't play them inline.
