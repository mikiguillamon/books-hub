from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from scripts.check_gateway import probe


def response(payload):
    return SimpleNamespace(is_error=False, structured_content=payload)


@pytest.mark.asyncio
async def test_readonly_routing_contract():
    client = AsyncMock()
    tool = dict(
        name="personal-library_list", executor="call_read_tool", inputSchema={"properties": {}}
    )
    client.call_tool.side_effect = [
        response({"tools": [tool]}),
        response({"tool": tool}),
        response({"result": {"libraries": []}}),
    ]
    await probe(client, "personal")
    assert [c.args[0] for c in client.call_tool.call_args_list] == [
        "search_tools",
        "describe_tool",
        "call_read_tool",
    ]


@pytest.mark.asyncio
async def test_refuse_different_executor():
    client = AsyncMock()
    client.call_tool.return_value = response(
        {"tools": [{"name": "personal-library_list", "executor": "call_write_tool"}]}
    )
    with pytest.raises(ValueError, match="unexpected_route"):
        await probe(client, "personal")
    assert client.call_tool.call_count == 1
