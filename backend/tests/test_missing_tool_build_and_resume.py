"""Phase 3 §3.2 — missing-tool creation inside ordinary workflow execution.

The decisive loop, driven through the REAL engine, forge, build queue,
wait ledger, and dispatch:

1. A chat goal names an operation NO installed connector publishes. The
   planner emits core.connector_call; dispatch resolves nothing; the
   engine QUEUES a linked durable forge build (required_operations
   carries the needed op) and PARKS the run as a durable approval.
2. A simultaneous second request for the SAME missing operation shares
   that ONE build (admission idempotency) — both waits bind to the same
   child; no duplicate forge.
3. The build executes (real forge over a real OpenAPI definition served
   by a loopback service), the child run completes, the source data is
   CHANGED, and the parent wakes: the SAME run resumes and returns the
   NEW value.
4. A fresh run with no wait resolves the INSTALLED operation and reuses
   it — exactly one integration exists.
"""
import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
import pytest_asyncio

SHOP_STATE = {"items": [{"title": "OLD-VALUE-1", "category": "Stationery", "score": 1.0}]}

_OPENAPI = {
    "openapi": "3.0.3",
    "info": {"title": "Loop Shop", "version": "1.0.0"},
    "servers": [{"url": ""}],  # filled with the live loopback URL at start
    "paths": {
        "/data": {"get": {
            "operationId": "listData",
            "summary": "List shop items",
            "responses": {"200": {"description": "items"}}}},
    },
}


class _ShopHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):  # noqa: N802
        from urllib.parse import urlparse
        path = urlparse(self.path).path
        if path == "/openapi.json":
            body = json.dumps(_OPENAPI).encode()
            ctype = "application/json"
        elif path == "/data":
            body = json.dumps(SHOP_STATE["items"]).encode()
            ctype = "application/json"
        elif path == "/health":
            body = b'{"up": true}'
            ctype = "application/json"
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def shop():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ShopHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    _OPENAPI["servers"] = [{"url": base}]
    yield base
    server.shutdown()


@pytest_asyncio.fixture
async def harness(tmp_path, shop):
    from backend.repositories.factory import RepositoryFactory
    from backend.mcp.tool_router import ToolRouter, ToolPolicy
    from backend.services.approvals_engine import ApprovalsEngine
    from backend.agents.agent_factory import AgentFactory
    from backend.services.runtime_snapshot import RuntimeSnapshotRegistry
    from backend.engine.engine import WorkflowEngine
    from backend.repositories.sqlite.database import DatabaseManager

    f = RepositoryFactory.__new__(RepositoryFactory)
    db = DatabaseManager(str(tmp_path / "harness.db"))
    await db.initialize()
    f.db_manager = db
    from backend.repositories.sqlite.workflow_repository import SQLiteWorkflowRepository
    from backend.repositories.sqlite.mcp_repository import SQLiteMCPRepository
    from backend.repositories.sqlite.secrets_repository import SQLiteSecretsRepository
    from backend.repositories.sqlite.idempotency_repository import SQLiteIdempotencyRepository
    from backend.repositories.in_memory_message_bus import InMemoryMessageBus
    from backend.repositories.wait_repository import SQLiteWaitRepository
    f.workflow_repo = SQLiteWorkflowRepository(db)
    f.mcp_repo = SQLiteMCPRepository(db)
    f.secrets_repo = SQLiteSecretsRepository(db)
    f.idempotency_repo = SQLiteIdempotencyRepository(db)
    f.message_bus = InMemoryMessageBus()
    f.wait_repo = SQLiteWaitRepository(db)

    from backend.services.command_service import set_command_repo
    from backend.repositories.command_repository import SQLiteCommandRepository
    f.command_repo = SQLiteCommandRepository(db)
    set_command_repo(f.command_repo)
    from backend.repositories.wait_repository import set_wait_repo
    set_wait_repo(f.wait_repo)

    _approvals = ApprovalsEngine()
    # §3.2 test focus: the build-share-resume contract. The autonomy
    # approval park → approve → resume chain is exercised live (§3.1.1)
    # and gated here by construction, so the harness runs approval-free.
    _approvals.requires_approval = lambda autonomy_level, risk_level: False
    router = ToolRouter(f.mcp_repo, ToolPolicy(), _approvals,
                        f.idempotency_repo, secrets_repo=f.secrets_repo)
    agent_factory = AgentFactory(RuntimeSnapshotRegistry(), router)
    engine = WorkflowEngine(f.workflow_repo, f.message_bus, agent_factory)
    yield SimpleNamespace(factory=f, router=router, engine=engine,
                          wait_repo=f.wait_repo, shop=shop)
    from backend.services.command_service import set_command_repo
    set_command_repo(None)
    from backend.repositories.wait_repository import set_wait_repo
    set_wait_repo(None)
    await db.close()


def _connector_task(run_id: str, op: str, source_url: str, task_id="connector-1"):
    from backend.models.schemas import Task, TaskStatus
    return Task(
        task_id=task_id, agent="core.connector_call", status=TaskStatus.PENDING,
        run_id=run_id, workflow_id=f"wf-{run_id[:8]}",
        input_data={"operation": op, "arguments": {},
                    "requested_text": f"Use the app's {op} operation from {source_url}"},
        timeout_seconds=120)


def _run_stub(run_id: str, user="p3-user"):
    return SimpleNamespace(user_id=user, run_id=run_id,
                           workflow_id=f"wf-{run_id[:8]}", org_id=None)


async def _approve_and_execute(harness, task, run_id: str, user="p3-user"):
    """Execute through the autonomy gate exactly as the product does:
    HIGH-risk ops park, the user approves, the task resumes with the
    approval bound to it."""
    from backend.services.approvals_engine import ApprovalRequiredException
    try:
        return await harness.engine._execute_core_node(
            task, dict(task.input_data), _run_stub(run_id, user=user))
    except ApprovalRequiredException as e:
        approval = e.pending_approval
        await harness.factory.workflow_repo.save_approval(approval.model_dump(mode="json"))
        resolved = await harness.factory.workflow_repo.resolve_approval(
            approval.approval_id, "APPROVED", decision_by=user)
        assert resolved, "approval must resolve from PENDING"
        task.input_data = {**task.input_data,
                           "_approved_request_id": approval.approval_id}
        return await harness.engine._execute_core_node(
            task, dict(task.input_data), _run_stub(run_id, user=user))


async def _materialize(repo, run_id: str, task):
    from backend.models.schemas import WorkflowRun, TaskStatus
    run = WorkflowRun(run_id=run_id, user_id="p3-user", goal="goal",
                      status="RUNNING", tasks=[task])
    await repo.create_if_absent(run.model_dump(mode="json"))


async def _park(harness, run_id: str, op: str, shop):
    """Run the connector task once — expects the §3.2 park."""
    from backend.services.approvals_engine import ApprovalRequiredException
    task = _connector_task(run_id, op, shop)
    await _materialize(harness.factory.workflow_repo, run_id, task)
    with pytest.raises(ApprovalRequiredException) as caught:
        await harness.engine._execute_core_node(
            task, dict(task.input_data), _run_stub(run_id))
    return caught


async def _child_of(harness, parent_run_id: str, task_id="connector-1"):
    wait = await harness.wait_repo.find_open_wait(parent_run_id, task_id)
    assert wait and wait.get("child_run_id"), "no parent wait bound to a child build"
    child_run_id = wait["child_run_id"]
    child = await harness.factory.workflow_repo.get_run(child_run_id)
    assert child, "child build run missing"
    raw = next(t for t in child.get("tasks", []) if t.get("agent") == "core.mcp_build")
    inputs = raw.get("input_data")
    if isinstance(inputs, str):
        inputs = json.loads(inputs)
    from backend.models.schemas import Task as TaskModel, TaskStatus
    build_task = TaskModel(
        task_id=raw.get("task_id") or "mcp-build", agent="core.mcp_build",
        status=TaskStatus.PENDING, run_id=child_run_id,
        workflow_id=raw.get("workflow_id") or f"wf-{child_run_id[:8]}",
        input_data=inputs, timeout_seconds=300)
    return child_run_id, build_task, inputs


@pytest.mark.asyncio
async def test_missing_operation_builds_shares_and_resumes_with_new_data(harness, shop):
    from backend.engine.direct_plan import plan_from_goal
    from backend.services.command_reconciler import _resolve_parent_waits
    from backend.mcp.builder.openapi_parser import OpenAPIParser
    OpenAPIParser._LOOPBACK_TESTING = True

    # 0. The deterministic planner emits connector_call for the named op.
    goal = (f"Use the existing app's listData operation from {shop} "
            "and show me the current items")
    catalog = await harness.router.get_tool_catalog("p3-user")
    wf = plan_from_goal(goal, catalog=catalog)
    assert wf is not None and any(t.agent == "core.connector_call" for t in wf.tasks), \
        "planner must emit connector_call for the explicit named operation"

    # 1. Park run A: missing op → linked durable build + durable approval.
    run_a = "runA-" + uuid.uuid4().hex[:8]
    caught = await _park(harness, run_a, "listData", shop)
    msg = str(caught.value)
    assert "resumes automatically" in msg, msg

    child_a, build_task, build_inputs = await _child_of(harness, run_a)
    build_id = build_inputs["build_id"]
    build = await harness.factory.mcp_repo.get_build(build_id)
    assert build, "durable build record missing"
    assert build.get("required_operations") == ["listData"], build
    assert build.get("status") in ("queued", "running"), build
    assert build.get("parent_run_id") == run_a, build

    # 2. A simultaneous request for the SAME missing operation SHARES the
    #    build — one forge, two waits, no duplicate admission.
    from backend.services.built_capability import invoke_built_capability
    run_b = "runB-" + uuid.uuid4().hex[:8]
    task_b = _connector_task(run_b, "listData", shop)
    await _materialize(harness.factory.workflow_repo, run_b, task_b)
    with pytest.raises(Exception) as caught_b:
        await invoke_built_capability(
            harness.router, harness.factory.workflow_repo,
            {"user_id": "p3-user", "run_id": run_b, "task_id": task_b.task_id,
             "workflow_id": task_b.workflow_id},
            dict(task_b.input_data))
    print("B parked message:", str(caught_b.value)[:160])
    assert "already queued" in str(caught_b.value) or "resumes automatically" in str(caught_b.value), \
        str(caught_b.value)
    wait_b = await harness.wait_repo.find_open_wait(run_b, task_b.task_id)
    assert wait_b and wait_b.get("child_run_id") == child_a, (
        "the second requester must wait on the SAME child build")

    # 3. The build executes through the REAL forge (loopback OpenAPI).
    await harness.engine._execute_core_node(
        build_task, dict(build_inputs),
        _run_stub(child_a, user=build.get("user_id") or "p3-user"))
    await harness.factory.workflow_repo.update_run_status(child_a, "COMPLETED")

    # 4. The source data CHANGES before the resume.
    SHOP_STATE["items"] = [{"title": "NEW-VALUE-9", "category": "Office", "score": 9.9}]

    # 5. The parent wakes; the SAME run resumes and returns the NEW value.
    resolved = await _resolve_parent_waits(
        harness.wait_repo, harness.factory.workflow_repo,
        harness.factory.message_bus, batch=100,
        mcp_repo=harness.factory.mcp_repo)
    assert resolved >= 2, f"both parks must resolve (got {resolved})"
    wait_a_after = await harness.wait_repo.latest_wait(run_a, "connector-1")
    print("wait_a_after:", json.dumps(wait_a_after, default=str)[:420] if wait_a_after else None)
    assert str(wait_a_after.get("state", "")).startswith("resolved"), wait_a_after

    raw_a = next(t for t in (await harness.factory.workflow_repo.get_run(run_a)).get("tasks", [])
                 if t.get("task_id") == "connector-1")
    from backend.models.schemas import Task as TaskModel, TaskStatus
    a_inputs = raw_a.get("input_data") or {}
    if isinstance(a_inputs, str):
        a_inputs = json.loads(a_inputs)
    task_a = TaskModel(task_id="connector-1", agent="core.connector_call",
                       status=TaskStatus.PENDING, run_id=run_a,
                       workflow_id=raw_a.get("workflow_id") or f"wf-{run_a[:8]}",
                       input_data=a_inputs, timeout_seconds=120)
    task_a.input_data = dict(a_inputs)
    result = await harness.engine._execute_core_node(
        task_a, dict(a_inputs), _run_stub(run_a))
    rendered = json.dumps(result, default=str)
    assert "NEW-VALUE-9" in rendered, f"resumed run must return the NEW data: {rendered[:300]}"
    assert "OLD-VALUE-1" not in rendered, "stale data must not leak into the resumed result"

    # 6. Fresh chat, no wait: reuses the INSTALLED operation — zero new builds.
    fresh_run = "runC-" + uuid.uuid4().hex[:8]
    task_c = _connector_task(fresh_run, "listData", shop)
    fresh = await invoke_built_capability(
        harness.router, harness.factory.workflow_repo,
        {"user_id": "p3-user", "run_id": fresh_run, "task_id": task_c.task_id,
         "workflow_id": task_c.workflow_id},
        dict(task_c.input_data))
    assert "NEW-VALUE-9" in json.dumps(fresh, default=str), fresh
    integrations = await harness.factory.mcp_repo.list_mcps("p3-user")
    assert len(integrations) == 1, (
        f"exactly one integration must exist after build + reuse: {len(integrations)}")
    OpenAPIParser._LOOPBACK_TESTING = False


@pytest.mark.asyncio
async def test_no_forgeable_source_asks_for_smallest_missing_item(harness, shop):
    """§3.2.4: with no source to build from, the run asks for the smallest
    missing item instead of inventing one — and nothing is queued."""
    from backend.services.built_capability import invoke_built_capability
    run_id = "runD-" + uuid.uuid4().hex[:8]
    with pytest.raises(RuntimeError) as caught:
        await invoke_built_capability(
            harness.router, harness.factory.workflow_repo,
            {"user_id": "p3-user", "run_id": run_id, "task_id": "connector-1",
             "workflow_id": "wf-x"},
            {"operation": "listEverything", "arguments": {},
             "requested_text": "list everything from my app please"})
    assert "OpenAPI" in str(caught.value) or "documentation" in str(caught.value), \
        str(caught.value)
    wait = await harness.wait_repo.find_open_wait(run_id, "connector-1")
    assert wait is None, "no build may be queued without a forgeable source"
