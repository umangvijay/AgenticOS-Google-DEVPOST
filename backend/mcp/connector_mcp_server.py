"""Per-connector MCP endpoints for independent clients (Phase 3 §3.1.2).

An integration forged into the workspace becomes reachable at
``/api/v1/mcp/{mcp_id}`` over the MCP streamable-HTTP transport, so an
external MCP client can LIST and CALL the connector's exported tools —
the same tools the workspace's own chat dispatches through tool_router.

Guarantees:
- Authentication: the same RS256 JWT / ``vry_`` API-key verification the
  rest of the API uses (no separate token surface).
- Tenant isolation: only the connector's owner can reach it. A foreign
  account gets 404 — the connector's existence is not disclosed.
- Revocation at invocation time: a disabled connector, an inactive
  revision, or a removed credential fails the CALL with a named error —
  never a cached old behavior.
- Browser-adapter tools are listed but refuse external execution: they
  drive the workspace's own browser worker, which is not an exportable
  HTTP surface.
"""
from __future__ import annotations

import contextvars
import json
import logging
from typing import Any, Dict, Optional

import jwt as pyjwt
from starlette.requests import Request as StarletteRequest
from starlette.responses import JSONResponse
from starlette.routing import Mount
from starlette.types import ASGIApp, Receive, Scope, Send

from mcp.server import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager, StreamableHTTPASGIApp
from mcp.types import CallToolResult, ListToolsResult, TextContent

from backend.security.jwt_manager import jwt_manager

logger = logging.getLogger(__name__)

# Resolved per-request by the ASGI wrapper before the MCP app runs.
_request_ctx: contextvars.ContextVar[Dict[str, Any]] = contextvars.ContextVar(
    "connector_mcp_request_ctx", default={})

server = None  # constructed after the handlers (below)


def _factory():
    """The API's initialized repository factory (set via configure())."""
    return _FACTORY


def configure(factory) -> None:
    """Bind the API's repository factory (called from the app lifespan)."""
    global _FACTORY
    _FACTORY = factory


_FACTORY = None


async def _authorize(scope: Scope) -> Dict[str, Any]:
    """Verify the caller and resolve the connector for this request path.

    Returns {"user_id", "mcp_id", "manifest"}; raises PermissionError for
    401 and LookupError for 404.
    """
    headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
    auth = headers.get("authorization", "")
    if not auth.startswith("Bearer "):
        raise PermissionError("Authentication required. Provide a Bearer token.")
    token = auth[len("Bearer "):].strip()

    if token.startswith("vry_"):
        # API keys authenticate like JWTs via the shared dependency, which
        # needs a Request only for app.state; the ASGI scope carries it.
        from backend.api.dependencies.auth import _authenticate_api_key
        user = await _authenticate_api_key(StarletteRequest(scope), token)
        user_id = user.user_id
    else:
        try:
            claims = jwt_manager.verify_access_token(token)
        except pyjwt.ExpiredSignatureError:
            raise PermissionError("Token has expired.")
        except pyjwt.InvalidTokenError as e:
            raise PermissionError(f"Invalid token: {e}")
        user_id = str(claims.get("sub") or "")

    if not user_id:
        raise PermissionError("Token carries no subject.")

    parts = [p for p in (scope.get("path") or "").split("/") if p]
    # .../api/v1/mcp/{mcp_id}
    if len(parts) != 4 or parts[2] != "mcp":
        raise LookupError("No connector id in path")
    mcp_id = parts[3]

    factory = _factory()
    if factory is None or getattr(factory, "mcp_repo", None) is None:
        raise RuntimeError("Repository layer is not initialized")
    manifest = await factory.mcp_repo.get_mcp(mcp_id)
    if not manifest or str(manifest.get("owner")) != user_id:
        # 404, not 403: do not disclose foreign connectors.
        raise LookupError("Connector not found")
    return {"user_id": user_id, "mcp_id": mcp_id, "manifest": manifest}


def _tool_field(tool, name, default=None):
    """Cached tools arrive as model objects or raw dicts depending on store."""
    if isinstance(tool, dict):
        return tool.get(name, default)
    return getattr(tool, name, default)


async def _list_tools(ctx, request_params) -> ListToolsResult:  # noqa: ANN001
    ctx_data = _request_ctx.get()
    factory = _factory()
    mcp_id = ctx_data["mcp_id"]
    cached = await factory.mcp_repo.get_cached_tools(mcp_id)
    tools = []
    for t in cached:
        op = _tool_field(t, "operation") or {}
        if not isinstance(op, dict):
            op = {}
        kind = str(op.get("kind") or "http")
        desc = _tool_field(t, "description") or ""
        if kind == "browser":
            desc = (desc + " [workspace-only: browser tools execute inside the "
                    "owning workspace's browser runtime]").strip()
        tools.append({
            "name": _tool_field(t, "tool_name") or _tool_field(t, "name"),
            "description": desc,
            "inputSchema": _tool_field(t, "input_schema") or {"type": "object", "properties": {}},
        })
    return ListToolsResult(tools=tools)


async def _call_tool(ctx, request_params) -> CallToolResult:  # noqa: ANN001
    name = request_params.name
    arguments = request_params.arguments
    ctx_data = _request_ctx.get()
    factory = _factory()
    manifest, mcp_id, user_id = ctx_data["manifest"], ctx_data["mcp_id"], ctx_data["user_id"]

    fresh = await factory.mcp_repo.get_mcp(mcp_id)
    if not fresh:
        raise ValueError(f"Connector {mcp_id} no longer exists")
    if not fresh.get("is_enabled"):
        raise ValueError(f"Connector '{fresh.get('name')}' is disabled. "
                         "Re-enable it in Stamps before invoking.")
    if str(fresh.get("owner")) != user_id:
        raise ValueError("This connector is not shared with your account.")

    cached = await factory.mcp_repo.get_cached_tools(mcp_id)
    tool = next((t for t in cached
                 if (_tool_field(t, "tool_name") or _tool_field(t, "name")) == name), None)
    if tool is None:
        raise ValueError(f"Tool '{name}' is not exported by connector {mcp_id}")
    op = _tool_field(tool, "operation") or {}
    if not isinstance(op, dict):
        op = {}
    if str(op.get("kind") or "http") == "browser":
        raise ValueError("Browser tools execute inside the owning workspace only; "
                         "this endpoint serves HTTP operations.")

    if isinstance(tool, dict):
        tool_raw = tool
    else:
        tool_raw = tool.model_dump(mode="json")
    from backend.mcp.openapi_executor import execute_openapi_tool
    result = await execute_openapi_tool(
        fresh, tool_raw, dict(arguments or {}),
        user_id=user_id, secrets_repo=getattr(factory, "secrets_repo", None))
    return CallToolResult(content=[TextContent(type="text",
                                               text=json.dumps(result, default=str)[:200_000])])


# mcp 2.0.0: handlers are constructor kwargs (no decorators).
server = Server("agentos-connector", version="1.0.0",
                on_list_tools=_list_tools, on_call_tool=_call_tool)

manager = StreamableHTTPSessionManager(app=server, stateless=True)


_run_cm = None


async def start() -> None:
    """Enter the session manager's run() context (called from app lifespan)."""
    global _run_cm
    _run_cm = manager.run()
    await _run_cm.__aenter__()


async def stop() -> None:
    if _run_cm is not None:
        try:
            await _run_cm.__aexit__(None, None, None)
        except Exception:  # noqa: BLE001
            logger.exception("connector MCP session manager shutdown error")


def _json(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


class ConnectorMCPASGI:
    """Auth + tenant resolution wrapper in front of the MCP transport."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            return
        try:
            ctx = await _authorize(scope)
        except PermissionError as exc:
            resp = _json(401, str(exc))
            await resp(scope, receive, send)
            return
        except LookupError as exc:
            resp = _json(404, str(exc))
            await resp(scope, receive, send)
            return
        except RuntimeError as exc:
            resp = _json(503, str(exc))
            await resp(scope, receive, send)
            return
        token = _request_ctx.set(ctx)
        try:
            await manager.handle_request(scope, receive, send)
        finally:
            _request_ctx.reset(token)


def mount_path() -> str:
    return "/api/v1/mcp"
