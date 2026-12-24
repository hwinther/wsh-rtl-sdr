"""Smoke test client: the server rejects a missing token, and serves its tools with the right one."""

import asyncio
import os
import urllib.error
import urllib.request

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

URL = os.environ["SDR_MCP_URL"]


async def main() -> None:
    try:
        urllib.request.urlopen(urllib.request.Request(URL, data=b"{}"), timeout=5)
        raise SystemExit("request without a token was accepted")
    except urllib.error.HTTPError as error:
        assert error.code == 401, error.code

    headers = {"Authorization": f"Bearer {os.environ['SDR_MCP_TOKEN']}"}
    async with httpx2.AsyncClient(headers=headers) as http:
        async with streamable_http_client(URL, http_client=http) as streams:
            async with ClientSession(streams[0], streams[1]) as session:
                await session.initialize()
                names = {tool.name for tool in (await session.list_tools()).tools}
                assert names == {"sdr_status", "list_bands", "scan_spectrum", "analyze_signal", "decode_ism"}, names
                bands = await session.call_tool("list_bands", {"start_mhz": 433, "stop_mhz": 434})
                assert "ISM/SRD 433" in bands.content[0].text, bands
                # No dongle here: the real rtl_test must fail with the clear message.
                status = await session.call_tool("sdr_status", {})
                assert "could not open the dongle" in status.content[0].text, status
    print("probe OK")


asyncio.run(main())
