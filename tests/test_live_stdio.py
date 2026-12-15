import json
import sys

import pytest
from mcp import Client, StdioServerParameters

pytestmark = [pytest.mark.anyio, pytest.mark.live]


async def test_stdio_search():
    """Start a clean server and perform a real search across stdio."""
    server = StdioServerParameters(command=sys.executable, args=["-m", "technosun_mcp.server"])
    async with Client(server) as client:
        assert len((await client.list_tools()).tools) == 6
        result = await client.call_tool("tsn_search", {"query": "کابل", "limit": 2})
        assert not result.is_error, result.content[0].text
        products = json.loads(result.content[0].text)["products"]
        assert 0 < len(products) <= 2 and products[0]["title"]
