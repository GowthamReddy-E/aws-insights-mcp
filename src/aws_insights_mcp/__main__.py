"""Entry point: `python -m aws_insights_mcp` or the `aws-insights-mcp` script."""

from aws_insights_mcp.server import create_server


def main() -> None:
    create_server().run()  # stdio transport by default


if __name__ == "__main__":
    main()
