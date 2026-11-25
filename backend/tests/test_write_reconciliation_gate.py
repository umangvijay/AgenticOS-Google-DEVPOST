"""Phase 3 §3.4 — lost write acknowledgement: the release gate.

Interrupt the worker AFTER the write reaches the destination but BEFORE
the local success is recorded (the commit into the execution ledger
fails). The workflow must reference ONE document — the provider
idempotency key dedupes the retried write — and the ledger must expose
the uncertainty instead of blind-replaying:

1. The write executes; the destination records it (1 document).
2. commit_success fails → the ledger quarantines the entry as
   'uncertain' (never 'failed' — no blind replay of an unknown write).
3. A retry is BLOCKED with the uncertainty named.
4. reconcile_uncertain commits the provider-verified outcome; the next
   execution is a zero-cost replay. Still exactly ONE document.
"""
import json
import threading
import uuid
from urllib.request import urlopen
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
import pytest_asyncio

_DOCS = {"by_key": {}, "records": [], "attempts": 0}


class _DocHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):  # noqa: N802
        out = json.dumps({"ok": True,
                          "documents": _DOCS["records"]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        _DOCS["attempts"] += 1
        key = self.headers.get("Idempotency-Key") if self.server.supports_keys else None
        if key and key in _DOCS["by_key"]:
            payload = _DOCS["by_key"][key]
            status = 200  # provider dedupe: the SAME document comes back
        else:
            payload = {"id": f"doc-{len(_DOCS['records']) + 1}", "title": body.get("title", "")}
            _DOCS["records"].append(payload)
            if key:
                _DOCS["by_key"][key] = payload
            status = 201
        out = json.dumps({"ok": True, "document": payload}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


@pytest.fixture(params=[True, False], ids=["provider-with-keys", "provider-without-keys"])
def doc_server(request):
    _DOCS.update(by_key={}, records=[], attempts=0)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _DocHandler)
    server.supports_keys = request.param
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest_asyncio.fixture
async def write_harness(tmp_path):
    from backend.mcp.tool_router import ToolRouter, ToolPolicy
    from backend.services.approvals_engine import ApprovalsEngine
    from backend.repositories.sqlite.database import DatabaseManager
    from backend.repositories.sqlite.mcp_repository import SQLiteMCPRepository
    from backend.repositories.sqlite.idempotency_repository import SQLiteIdempotencyRepository
    from backend.repositories.sqlite.secrets_repository import SQLiteSecretsRepository

    db = DatabaseManager(str(tmp_path / "write.db"))
    await db.initialize()
    repo = SQLiteMCPRepository(db)
    idem = SQLiteIdempotencyRepository(db)
    approvals = ApprovalsEngine()
    approvals.requires_approval = lambda autonomy_level, risk_level: False
    router = ToolRouter(repo, ToolPolicy(), approvals, idem,
                        secrets_repo=SQLiteSecretsRepository(db))
    yield SimpleNamespace(repo=repo, idem=idem, router=router, db=db)
    await db.close()


def _register_write_connector(harness, base_url: str) -> str:
    """A minimal verified connector publishing createDocument (POST)."""
    import asyncio
    mcp_id = "stmp" + uuid.uuid4().hex[:8]
    spec = {
        "openapi": "3.0.3",
        "info": {"title": "Doc Store", "version": "1.0.0"},
        "servers": [{"url": base_url}],
        "paths": {"/documents": {"post": {
            "operationId": "createDocument",
            "summary": "Create a document",
            "requestBody": {"content": {"application/json": {"schema": {
                "type": "object", "properties": {"title": {"type": "string"}}}}}},
            "responses": {"201": {"description": "created"}}}}},
    }
    manifest = {
        "mcp_id": mcp_id, "name": "Doc Store", "owner": "w-user",
        "description": "loopback doc store", "source_type": "openapi",
        "source_uri": base_url + "/openapi.json", "transport": "internal",
        "auth": {"type": "NONE"}, "is_enabled": True, "health": "HEALTHY",
        "trust_tier": "verified", "spec_hash": "beef" * 8, "tool_count": 1,
        "circuit_breaker": {"state": "CLOSED", "failure_count": 0},
        "endpoint": f"internal://openapi/{mcp_id}", "version": "1.0.0",
        "spec_version": "1.0.0", "scopes": [], "test_coverage": {},
        "tools": [{
            "tool_name": "createDocument", "description": "Create a document",
            "input_schema": {"type": "object",
                             "properties": {"title": {"type": "string"}}},
            "mcp_version": "1.0.0", "risk_level": 2,
            "operation": {"kind": "http", "http_method": "POST",
                          "path": "/documents", "servers": [{"url": base_url}],
                          "origin": base_url},
        }, {
            "tool_name": "listDocuments", "description": "List documents",
            "input_schema": {"type": "object", "properties": {}},
            "mcp_version": "1.0.0", "risk_level": 1,
            "operation": {"kind": "http", "http_method": "GET",
                          "path": "/documents", "servers": [{"url": base_url}],
                          "origin": base_url},
        }],
    }
    return mcp_id, manifest


async def _register(harness, manifest, mcp_id):
    # The same Run-Test evidence gate any internal connector passes before
    # its operations become dispatchable (§24.5): per-tool _validation
    # bound to the CHECKPOINTED revision's digests.
    import time as _time
    from backend.services.connector_revisions import checkpoint
    from backend.services.tool_validation import (credential_binding_id_from,
                                                  definition_digest)
    await harness.repo.register_mcp(manifest)
    revision = await checkpoint(harness.repo, mcp_id)
    revision_id = revision["revision_id"]
    binding = credential_binding_id_from(manifest.get("auth") or {})
    tested = []
    for tool in manifest["tools"]:
        dig = definition_digest(tool, manifest.get("spec_hash"))
        evidence = {"revision_id": revision_id, "kind": "read_probe",
                    "status": "passed", "provenance": "official_spec",
                    "digest": dig, "credential_binding_id": binding,
                    "valid_until": int(_time.time()) + 86400,
                    "scope": "loopback write-under-test"}
        tested.append({**tool, "operation": {**tool["operation"],
                                             "_validation": evidence}})
    await harness.repo.cache_tools(mcp_id, tested)


@pytest.mark.asyncio
async def test_lost_write_acknowledgement_reconciles_to_one_document(write_harness, doc_server, monkeypatch):
    from backend.engine.idempotency_guard import IdempotencyGuard
    from backend.mcp.builder.openapi_parser import OpenAPIParser

    monkeypatch.setattr(OpenAPIParser, "_LOOPBACK_TESTING", True)
    mcp_id, manifest = _register_write_connector(write_harness, doc_server)
    await _register(write_harness, manifest, mcp_id)
    context = {"user_id": "w-user", "run_id": "runW-1", "task_id": "write-1",
               "workflow_id": "wf-runW-1",
               "autonomy_level": None}  # engine injects the real level
    context.pop("autonomy_level")

    # 1+2. The write executes and lands; the worker dies BEFORE the local
    # success is recorded (the commit never runs — a process kill between
    # the remote response and the ledger write).
    async def crashing_commit(key, payload):
        raise RuntimeError("simulated worker crash after the remote write")

    write_harness.idem.commit_success = crashing_commit
    with pytest.raises(Exception) as first:
        await write_harness.router.execute_tool_safe(
            f"{mcp_id}__createDocument", {"title": "Test Doc"}, context=context)
    write_harness.idem.commit_success = None  # placeholder reset below
    write_harness.idem.commit_success = type(write_harness.idem).commit_success.__get__(write_harness.idem)
    # The surfaced failure names the uncertainty, not a generic crash.
    assert "uncertain" in str(first.value).lower(), str(first.value)
    assert len(_DOCS["records"]) == 1, "the remote write must have landed exactly once"

    # The ledger holds the entry as uncertain — never failed.
    key = IdempotencyGuard.compute_key(
        workflow_id="wf-runW-1", task_id="write-1",
        tool_name=f"{mcp_id}__createDocument", arguments={"title": "Test Doc"})
    record = await write_harness.idem.get_record(key)
    assert record and record.get("status") == "uncertain", record

    # 3. A retry is BLOCKED — no blind second write.
    from backend.mcp.tool_router import ToolRouterError
    with pytest.raises(ToolRouterError) as blocked:
        await write_harness.router.execute_tool_safe(
            f"{mcp_id}__createDocument", {"title": "Test Doc"}, context=context)
    assert "uncertain" in str(blocked.value).lower(), str(blocked.value)
    assert len(_DOCS["records"]) == 1, "a blocked retry must not write again"

    # 4. Reconciliation commits the provider-verified outcome.
    with urlopen(f"{doc_server}/documents", timeout=3) as response:
        documents = json.load(response)["documents"]
    assert len(documents) == 1
    doc = documents[0]
    assert doc["title"] == "Test Doc"
    await write_harness.idem.reconcile_uncertain(key, "completed",
                                                 json.dumps(doc))
    replay = await write_harness.router.execute_tool_safe(
        f"{mcp_id}__createDocument", {"title": "Test Doc"}, context=context)
    # The zero-cost replay returns the provider-verified document exactly
    # as reconciliation committed it.
    assert replay.get("id") == doc["id"], replay
    assert len(_DOCS["records"]) == 1, "the workflow must reference exactly ONE document"
    assert _DOCS["attempts"] == 1, "recovery must issue no second POST"
