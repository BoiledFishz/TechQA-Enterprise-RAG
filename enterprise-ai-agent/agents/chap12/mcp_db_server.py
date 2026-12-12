"""Work C: the Chap12 DB Worker as an MCP server (stdio). Run: python -m agents.chap12.mcp_db_server

Only a protocol adapter. The DatabaseQueryWorker, its DbInput / DbPayload contracts, the four
parameterised read-only query templates and the permission checks are the same objects the
Supervisor uses; nothing about querying changes here.

Permissions never come from the model or the tool arguments:
  * The client that launches this process passes a bearer token in CHAP12_MCP_TOKEN. It is
    matched (sha256, constant-time compare) against the server-side table CHAP12_CREDENTIALS_JSON,
    the same format as the HTTP API (api.chap12_main). Unknown or missing token -> no start.
  * The resulting TrustedContext decides which tools are listed (no "database" worker or no
    allowed operation -> no tool) and which operations the schema offers, and it is checked again
    on every call; the DB Worker enforces the product scope itself.
  * The tool schema is a flat object with additionalProperties false and no permission fields, so
    a client cannot pass allowed_* / subject fields; the handler re-checks the keys as well.

Each call gets its own Budget and a hard timeout (CHAP12_MCP_TIMEOUT_SECONDS, default 10 s).
Failures come back as MCP tool errors (isError) carrying the Worker's error category. One audit
line per call goes to stderr (stdout is the protocol channel).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any

import mcp.types as types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from agents.chap12.budget import Budget, BudgetLimits
from agents.chap12.contracts import USEFUL, DbInput, TrustedContext
from agents.chap12.db_worker import DatabaseQueryWorker

TOOL_NAME = "db_query"
OPERATIONS = ["count_documents", "count_by_year", "list_recent_documents",
              "search_product_documents"]
PUBLIC_FIELDS = {"operation", "product", "query", "date_from", "date_to", "doc_class", "limit"}


class CredentialError(RuntimeError):
    pass


def resolve_context(token: str | None, credentials_json: str | None) -> TrustedContext:
    """Bearer token -> TrustedContext, exactly like the HTTP API's credential table."""
    if not token:
        raise CredentialError("CHAP12_MCP_TOKEN is not set")
    table: dict[str, Any] = json.loads(credentials_json or "{}")
    digest = hashlib.sha256(token.encode()).hexdigest()
    for key, value in table.items():
        if hmac.compare_digest(key.lower(), digest):
            return TrustedContext.model_validate(value)
    raise CredentialError("unknown credential")


def tool_definition(ctx: TrustedContext) -> types.Tool | None:
    ops = [op for op in OPERATIONS if op in ctx.allowed_db_operations]
    if "database" not in ctx.allowed_workers or not ops:
        return None
    return types.Tool(
        name=TOOL_NAME,
        description=("Read-only query over the TechQA sample-snapshot document catalogue for one "
                     "product: document counts, counts by year, most recent documents, or the "
                     "product's documents most relevant to a question."),
        inputSchema={"type": "object", "additionalProperties": False, "properties": {
            "operation": {"type": "string", "enum": ops},
            "product": {"type": "string", "description": "Product ID or name; omit to infer it "
                                                         "from the query."},
            "query": {"type": "string", "maxLength": 4000,
                      "description": "Question text; needed to infer the product and by "
                                     "search_product_documents."},
            "date_from": {"type": "string", "description": "YYYY-MM-DD"},
            "date_to": {"type": "string", "description": "YYYY-MM-DD"},
            "doc_class": {"type": "string",
                          "enum": ["apar", "technote", "product_documentation", "other"]},
            "limit": {"type": "integer", "minimum": 1, "maximum": 10}},
            "required": ["operation"]})


def db_input(arguments: dict[str, Any]) -> DbInput:
    """Tool arguments -> DbInput. Same normalisation as the single agent: a named product is
    model_pick, an omitted one is inferred by the Worker from the query."""
    extra = set(arguments) - PUBLIC_FIELDS
    if extra:
        raise ValueError(f"unexpected fields: {sorted(extra)}")
    clean = {k: v for k, v in arguments.items() if v not in (None, "")}
    named = clean.get("product") is not None
    clean |= {"product_source": "model_pick" if named else "query_literal",
              "infer_product": not named}
    return DbInput.model_validate(clean)


def error_result(category: str, message: str, status: str = "failed") -> types.CallToolResult:
    body = {"status": status, "error": {"category": category, "message": message}}
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(body, ensure_ascii=False))],
        structuredContent=body, isError=True)


def audit(ctx: TrustedContext, operation: str | None, status: str) -> None:
    print(json.dumps({"event": "mcp_db_call", "subject": ctx.subject_id, "tenant": ctx.tenant_id,
                      "operation": operation, "status": status}), file=sys.stderr, flush=True)


def build_server(worker: DatabaseQueryWorker, ctx: TrustedContext,
                 timeout: float = 10.0) -> Server:
    server: Server = Server("techqa-db-worker")
    # The call timeout is enforced here; the Worker's own budget deadline is a backstop just
    # beyond it, so an over-long call always surfaces as category "timeout".
    limits = BudgetLimits(deadline_seconds=timeout + 1.0)

    @server.list_tools()  # type: ignore[untyped-decorator, no-untyped-call]
    async def list_tools() -> list[types.Tool]:
        tool = tool_definition(ctx)
        return [] if tool is None else [tool]

    @server.call_tool()  # type: ignore[untyped-decorator]
    async def call_tool(name: str, arguments: dict[str, Any]) -> types.CallToolResult:
        # Re-check everything: a client may call a tool it was never shown.
        if name != TOOL_NAME or tool_definition(ctx) is None:
            audit(ctx, None, "permission_denied")
            return error_result("permission_denied", f"tool {name!r} is not available",
                                "permission_denied")
        try:
            request = db_input(arguments)
        except ValueError as exc:  # includes pydantic ValidationError
            audit(ctx, arguments.get("operation"), "invalid_input")
            return error_result("invalid_input", str(exc).splitlines()[0][:300])
        if request.operation not in ctx.allowed_db_operations:
            audit(ctx, request.operation, "permission_denied")
            return error_result("permission_denied", "operation not allowed",
                                "permission_denied")
        try:
            result = await asyncio.wait_for(
                worker.run(uuid.uuid4().hex, "mcp-db", request, ctx, Budget(limits)),
                timeout=timeout)
        except TimeoutError:
            audit(ctx, request.operation, "timeout")
            return error_result("timeout", "query exceeded the call timeout", "timeout")
        audit(ctx, request.operation, result.status)
        if result.status in USEFUL | {"no_data"} and result.payload is not None:
            body = {"status": result.status, "data": result.payload.model_dump(mode="json")}
            return types.CallToolResult(
                content=[types.TextContent(type="text",
                                           text=json.dumps(body, ensure_ascii=False))],
                structuredContent=body)
        error = result.error
        return error_result(error.category if error else "internal",
                            error.message if error else "no result", result.status)

    return server


async def main() -> None:
    try:
        ctx = resolve_context(os.getenv("CHAP12_MCP_TOKEN"), os.getenv("CHAP12_CREDENTIALS_JSON"))
    except (CredentialError, ValueError) as exc:
        print(f"mcp_db_server: refusing to start: {exc}", file=sys.stderr, flush=True)
        raise SystemExit(2) from exc
    path = os.getenv("CHAP12_MCP_INDEX")
    if path:
        index = Path(path)
    else:
        from agents.chap12.factory import index_path
        index = index_path()
    worker = DatabaseQueryWorker(index)
    server = build_server(worker, ctx, float(os.getenv("CHAP12_MCP_TIMEOUT_SECONDS", "10")))
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
