"""Read-only Smart Routing acceptance against a dedicated personal endpoint."""

import asyncio
import json
import os
from urllib.parse import urlsplit

import httpx2

from mcp import Client


class Bearer(httpx2.Auth):
    def auth_flow(self, request):
        request.headers["Authorization"] = "Bearer " + os.environ["IL_PERSONAL_KEY"]
        yield request


def parse(reply):
    if reply.is_error:
        raise ValueError("gateway_error")
    if reply.structured_content:
        return reply.structured_content
    return json.loads(reply.content[0].text)


async def probe(client, server):
    results = parse(
        await client.call_tool(
            "search_tools", {"query": "library_list", "servers": [server], "limit": 5}
        )
    )
    expected = server + "-library_list"
    if not any(
        t["name"] == expected and t["executor"] == "call_read_tool" for t in results["tools"]
    ):
        raise ValueError("unexpected_route")
    description = parse(await client.call_tool("describe_tool", {"toolName": expected}))
    tool = description.get("tool", description)
    if (
        tool.get("executor") != "call_read_tool"
        or tool.get("inputSchema", {}).get("properties") != {}
    ):
        raise ValueError("unexpected_schema")
    reply = parse(await client.call_tool("call_read_tool", {"toolName": expected, "arguments": {}}))
    if not isinstance(reply.get("result", {}).get("libraries"), list):
        raise ValueError("unexpected_result")


async def main():
    url = os.environ["IL_PERSONAL_URL"]
    target = urlsplit(url)
    if (
        target.scheme != "https"
        or not target.hostname
        or target.username
        or target.query
        or target.fragment
    ):
        raise ValueError("invalid_endpoint")
    async with Client(url, auth=Bearer(), cache=None) as client:
        await probe(client, os.environ["IL_PERSONAL_SERVER"])
    print("OK search_tools, describe_tool, call_read_tool")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        raise SystemExit(
            "Gateway check failed. Verify the private group, tool name and schema."
        ) from None
