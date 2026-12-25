# Contributing

Thanks for helping improve AWS Insights MCP!

1. Create a branch from `aws-mcp-main` (the default branch): `git checkout -b feat/my-feature`
2. Install dev deps: `python3.12 -m venv .venv && .venv/bin/pip install -e ".[dev]" -c requirements-lock.txt`
3. Make changes and add tests under `tests/` (AWS is mocked with moto; use the `stubs` fixture in
   `tests/conftest.py` for APIs moto doesn't support). Never call real AWS from tests.
4. Run `.venv/bin/ruff check .` and `.venv/bin/pytest -q`
5. Open a pull request into `aws-mcp-main` and fill in every section of the PR template
   (Fixes, Description, Root Cause, Test Case, Reviewers). The first line of the
   description is added to the PR title automatically, e.g. `Fixes: Gowtham KAN-123 --> feat: ...`
   (write the ticket as a link, `[KAN-123](https://gowthame.atlassian.net/browse/KAN-123)`; the title
   keeps the plain `KAN-123`, which the repository autolink links to Jira)

New tools follow the rules in [CLAUDE.md](CLAUDE.md): `<service>_<verb>_<noun>` names, the right
`@t.read` / `@t.write` / `@t.destructive` decorator, every AWS call through `aws(ctx).client(...)`
inside `run(...)`, bounded output, a test, a README row, and any new IAM action added to
[docs/iam-policy-readonly.json](docs/iam-policy-readonly.json).

Please open an issue first for large changes.

## Releasing

1. One-time: on pypi.org add a Trusted Publisher (see the comment at the top of
   [.github/workflows/release.yml](.github/workflows/release.yml)) and create a `pypi`
   environment in the repo settings (Settings -> Environments).
2. In a PR: set the version in `pyproject.toml` **and** `src/aws_insights_mcp/__init__.py`, rename
   `## Unreleased` in `CHANGELOG.md` to `## <version> - <date>`, and update `EXPECTED_TOOLS` in
   `scripts/smoke_test.py` if the tool count changed. Merge it.
3. Tag the merge commit and push the tag:
   `git tag v<version> && git push origin v<version>`
4. The Release workflow checks the tag against the version and CHANGELOG, runs lint and tests,
   builds, smoke-tests the wheel in a clean venv, publishes to PyPI and creates the GitHub release.
