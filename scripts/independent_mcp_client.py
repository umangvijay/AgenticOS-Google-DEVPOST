"""Phase 3 §3.1.2 — independent MCP client proof.

A REAL MCP client (the `mcp` SDK's streamable-HTTP transport, same
protocol any external client speaks) connects to the workspace's
per-connector endpoint, lists the forged connector's exported tools,
calls one, and verifies tenant isolation from a second account.

Run inside the api container:
  python /host/scripts/independent_mcp_client.py
"""
import asyncio
import json
import sys
import urllib.request

BASE = "http://localhost:8000/api/v1"


def _token(email, password):
    body = json.dumps({"email": email, "password": password}).encode()
    req = urllib.request.Request(BASE + "/auth/login", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())["access_token"]


async def _client_call(mcp_id, token, action, tool=None, args=None):
    from mcp import ClientSession
    from mcp.client.streamable_http import (streamable_http_client,
                                            create_mcp_http_client)
    url = f"{BASE}/mcp/{mcp_id}"
    http_client = create_mcp_http_client(
        headers={"Authorization": f"Bearer {token}"})
    async with streamable_http_client(url, http_client=http_client) as streams:
        r, w = streams
        async with ClientSession(r, w) as session:
            await session.initialize()
            if action == "list":
                res = await session.list_tools()
                return [t.name for t in res.tools]
            res = await session.call_tool(tool, args or {})
            return {"isError": bool(getattr(res, "is_error", getattr(res, "isError", False))),
                    "content": [c.text[:400] for c in res.content if getattr(c, "text", None)]}


async def main():
    mcp_id = sys.argv[1]
    owner = _token("p3forger@example.com", "Phase3!Forge23")
    intruder = _token("p3intruder@example.com", "Phase3!Intrude23")

    tools = await _client_call(mcp_id, owner, "list")
    print(f"1. owner lists tools: {tools}")
    assert "listData" in tools and "genCode" in tools, tools

    result = await _client_call(mcp_id, owner, "call", "listData", {})
    print(f"2. owner calls listData: isError={result['isError']} body={result['content'][:1]}")
    assert not result["isError"], result

    code = await _client_call(mcp_id, owner, "call", "genCode", {"q": "notebook"})
    print(f"3. owner calls genCode(q=notebook): {code['content'][:1]}")

    try:
        await _client_call(mcp_id, intruder, "list")
        print("4. FAIL: a different account listed the connector")
        sys.exit(1)
    except Exception as exc:
        print(f"4. cross-tenant blocked as expected: {type(exc).__name__}: {str(exc)[:120]}")


if __name__ == "__main__":
    asyncio.run(main())
