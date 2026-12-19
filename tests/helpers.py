import json

from mcp import Client

from tests.conftest import server


async def call(name: str, args: dict | None = None, **settings):
    async with Client(server(**settings)) as c:
        r = await c.call_tool(name, args or {})
    if r.is_error:
        raise AssertionError(r.content[0].text)
    sc = r.structured_content
    if sc is not None:
        return sc.get("result", sc) if set(sc) == {"result"} else sc
    text = r.content[0].text
    return json.loads(text) if text[:1] in "[{" else text


async def call_error(name: str, args: dict | None = None, **settings) -> str:
    async with Client(server(**settings)) as c:
        r = await c.call_tool(name, args or {})
    assert r.is_error, r.content
    return r.content[0].text


async def tool_names(**settings) -> set[str]:
    async with Client(server(**settings)) as c:
        return {t.name for t in (await c.list_tools()).tools}
