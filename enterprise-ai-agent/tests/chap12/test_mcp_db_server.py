"""Work C: the DB Worker over MCP, tested end to end with an independent stdio MCP client.

Each test launches `python -m agents.chap12.mcp_db_server` as a subprocess and talks to it only
through the MCP protocol (mcp.ClientSession): tool discovery, a normal call, permission refusals,
timeouts and the startup credential check.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tests.chap12.conftest import AGENT_ROOT, ALL_OPS

TOKEN = "test-token-123"
PERMISSION_FIELDS = {"allowed_workers", "allowed_db_operations", "allowed_product_ids",
                     "subject_id", "tenant_id"}


def credentials(workers: set[str] | None = None, ops: set[str] | None = None,
                products: set[str] | None = None) -> str:
    return json.dumps({hashlib.sha256(TOKEN.encode()).hexdigest(): {
        "subject_id": "mcp-tester", "tenant_id": "course",
        "allowed_workers": sorted({"rag", "database"} if workers is None else workers),
        "allowed_db_operations": sorted(ALL_OPS if ops is None else ops),
        "allowed_product_ids": sorted({"*"} if products is None else products)}})


def params(index: Path, creds: str, token: str = TOKEN,
           timeout: str = "10") -> StdioServerParameters:
    env = dict(os.environ)
    env |= {"CHAP12_MCP_TOKEN": token, "CHAP12_CREDENTIALS_JSON": creds,
            "CHAP12_MCP_INDEX": str(index), "CHAP12_MCP_TIMEOUT_SECONDS": timeout,
            "PYTHONPATH": os.pathsep.join([str(AGENT_ROOT), str(AGENT_ROOT.parent),
                                           str(AGENT_ROOT.parent / "src"),
                                           env.get("PYTHONPATH", "")])}
    return StdioServerParameters(command=sys.executable,
                                 args=["-m", "agents.chap12.mcp_db_server"], env=env,
                                 cwd=str(AGENT_ROOT))


@asynccontextmanager
async def session(p: StdioServerParameters, errlog: Any = None) -> AsyncIterator[ClientSession]:
    log = errlog if errlog is not None else sys.stderr
    async with stdio_client(p, errlog=log) as (read, write), ClientSession(read, write) as s:
        await asyncio.wait_for(s.initialize(), timeout=60)
        yield s


def run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, timeout=120))


def body(result: Any) -> dict[str, Any]:
    return json.loads(result.content[0].text)


def test_discovery_lists_one_flat_tool_without_permission_fields(sample_index: Path) -> None:
    async def go() -> Any:
        async with session(params(sample_index, credentials())) as s:
            return (await s.list_tools()).tools
    tools = run(go())
    assert [t.name for t in tools] == ["db_query"]
    schema = tools[0].inputSchema
    assert schema["type"] == "object" and schema["additionalProperties"] is False
    assert "oneOf" not in schema and "anyOf" not in schema
    assert not PERMISSION_FIELDS & set(schema["properties"])
    assert set(schema["properties"]["operation"]["enum"]) == ALL_OPS


def test_discovery_follows_the_credential(sample_index: Path) -> None:
    async def tools(creds: str) -> Any:
        async with session(params(sample_index, creds)) as s:
            return (await s.list_tools()).tools
    only_count = run(tools(credentials(ops={"count_documents"})))
    assert only_count[0].inputSchema["properties"]["operation"]["enum"] == ["count_documents"]
    assert run(tools(credentials(workers={"rag"}))) == []


def test_normal_call_returns_the_worker_payload(sample_index: Path) -> None:
    async def go() -> Any:
        async with session(params(sample_index, credentials())) as s:
            return await s.call_tool("db_query", {"operation": "count_documents",
                                                  "product": "SSCRJU"})
    result = run(go())
    assert not result.isError
    data = body(result)
    assert data["status"] == "completed" and data["data"]["product_id"] == "SSCRJU"
    assert isinstance(data["data"]["count"], int) and data["data"]["count"] > 0
    assert result.structuredContent == data


def test_refusals(sample_index: Path) -> None:
    errlog = tempfile.TemporaryFile("w+")

    async def go() -> list[Any]:
        creds = credentials(ops={"count_documents"}, products={"SSCRJU"})
        async with session(params(sample_index, creds), errlog) as s:
            return [
                # product outside the credential's scope: refused by the DB Worker itself
                await s.call_tool("db_query", {"operation": "count_documents",
                                               "product": "SSFKSJ"}),
                # operation not granted
                await s.call_tool("db_query", {"operation": "count_by_year",
                                               "product": "SSCRJU"}),
                # a client trying to widen its own rights through the arguments
                await s.call_tool("db_query", {"operation": "count_documents",
                                               "product": "SSFKSJ",
                                               "allowed_product_ids": ["*"]}),
                # a tool that does not exist
                await s.call_tool("drop_table", {}),
            ]
    scope, op, widen, unknown = run(go())
    assert all(r.isError for r in (scope, op, widen, unknown))
    assert body(scope)["error"]["category"] == "permission_denied"
    assert "data" not in body(scope)
    for refused in (op, widen):
        assert "data" not in (refused.structuredContent or {})
    assert body(unknown)["error"]["category"] == "permission_denied"
    errlog.seek(0)
    audits = [json.loads(line) for line in errlog if line.startswith('{"event": "mcp_db_call"')]
    assert {"subject": "mcp-tester", "operation": "count_documents"}.items() <= \
        audits[0].items()
    assert audits[0]["status"] == "permission_denied"


def test_timeout_is_a_tool_error(sample_index: Path) -> None:
    async def go() -> Any:
        async with session(params(sample_index, credentials(), timeout="0.000001")) as s:
            return await s.call_tool("db_query", {"operation": "count_documents",
                                                  "product": "SSCRJU"})
    result = run(go())
    assert result.isError and body(result)["error"]["category"] == "timeout"


@pytest.mark.parametrize("token", ["wrong-token", ""])
def test_unknown_credential_refuses_to_start(sample_index: Path, token: str) -> None:
    async def go() -> None:
        async with session(params(sample_index, credentials(), token=token),
                           tempfile.TemporaryFile("w+")):
            pass
    with pytest.raises(BaseException):  # noqa: B017 - the server exits before initialize
        run(go())
