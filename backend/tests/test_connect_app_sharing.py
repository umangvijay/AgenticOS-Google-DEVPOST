"""Phase 3 §3.3 — a trustworthy "Connect an app" experience.

Required proof:
1. An authorized colleague (same workspace organization) reuses a SHARED
   connector — under their own authority; credentials never leave the
   Vault (no credential copying).
2. A different workspace cannot discover or invoke the private connector.
3. Disconnecting (disabling) the connector produces a clear blocked state
   on the next invocation — revocation takes effect at invocation time.
4. The setup summary answers the five plain-language questions.
"""
import uuid

import pytest
import pytest_asyncio

from backend.repositories.sqlite.database import DatabaseManager
from backend.repositories.sqlite.mcp_repository import SQLiteMCPRepository
from backend.repositories.sqlite.idempotency_repository import SQLiteIdempotencyRepository
from backend.repositories.sqlite.secrets_repository import SQLiteSecretsRepository
from backend.repositories.sqlite.org_repository import SQLiteOrgRepository

IANA = "https://www.iana.org/"


def _manifest(mcp_id: str) -> dict:
    return {
        "mcp_id": mcp_id, "name": "Team Connector", "owner": "owner-1",
        "description": "Shared team connector", "source_type": "website",
        "source_uri": IANA, "transport": "internal", "auth": {"type": "NONE"},
        "is_enabled": True, "health": "HEALTHY", "trust_tier": "verified",
        "spec_hash": "deadbeef" * 8, "tool_count": 1, "endpoint": f"internal://openapi/{mcp_id}",
        "version": "1.0.0", "spec_version": "1.0.0", "scopes": [],
        "spec_provenance": "official_spec",
        "tools": [{
            "tool_name": "readStartPage", "description": "Read the public start page",
            "input_schema": {"type": "object",
                             "properties": {"goal": {"type": "string"}}},
            "mcp_version": "1.0.0", "risk_level": 3,
            "operation": {"kind": "browser", "http_method": "GET",
                          "action": "read_start_page", "start_url": IANA,
                          "origin": IANA.rstrip("/"),
                          "goal_template": "Navigate IANA"},
        }],
    }


@pytest_asyncio.fixture
async def sharing(tmp_path):
    from backend.mcp.tool_router import ToolRouter, ToolPolicy
    from backend.services.approvals_engine import ApprovalsEngine
    db = DatabaseManager(str(tmp_path / "share.db"))
    await db.initialize()
    mcp_repo = SQLiteMCPRepository(db)
    org_repo = SQLiteOrgRepository(db)
    idem = SQLiteIdempotencyRepository(db)
    approvals = ApprovalsEngine()
    approvals.requires_approval = lambda a, r: False
    router = ToolRouter(mcp_repo, ToolPolicy(), approvals, idem,
                        secrets_repo=SQLiteSecretsRepository(db),
                        org_repo=org_repo)
    mcp_id = "stmp" + uuid.uuid4().hex[:8]
    manifest = _manifest(mcp_id)
    await mcp_repo.register_mcp(manifest)
    await mcp_repo.cache_tools(mcp_id, manifest["tools"])
    # Run-Test evidence: the start-page probe gates browser ops into the
    # catalog (the same lifecycle the forge's Run Test performs). The
    # digest is computed from the STORED tools' round-trip shape — the
    # same bytes the policy will check.
    import time as _time
    from backend.services.connector_revisions import checkpoint
    from backend.services.tool_validation import (credential_binding_id_from,
                                                  definition_digest)
    binding = credential_binding_id_from(manifest.get("auth") or {})
    revision = await checkpoint(mcp_repo, mcp_id)
    revision_id = revision["revision_id"]
    stored_raw = await mcp_repo.get_cached_tools(mcp_id)
    tested = []
    for stored in stored_raw:
        raw = stored if isinstance(stored, dict) else stored.model_dump(mode="json")
        if (raw.get("operation") or {}).get("kind") != "browser":
            tested.append(raw)
            continue
        dig = definition_digest(raw, manifest.get("spec_hash"))
        evidence = {"revision_id": revision_id, "kind": "browser.navigation.v1",
                    "status": "passed", "provenance": "official_spec",
                    "digest": dig, "credential_binding_id": binding,
                    "valid_until": int(_time.time()) + 86400,
                    "scope": "public start page title and status"}
        tested.append({**raw, "operation": {**raw["operation"],
                                            "_validation": evidence}})
    await mcp_repo.cache_tools(mcp_id, tested)
    from datetime import datetime, timezone as _tz
    from backend.services.connector_activation import activate_revision
    await activate_revision(mcp_repo, mcp_id=mcp_id,
                            candidate_revision_id=revision_id,
                            expected_current_revision_id="",
                            eligibility_allowed=True,
                            actor="browser-navigation-validator",
                            browser_ready=True)
    await mcp_repo.update_mcp_health(mcp_id, "HEALTHY", datetime.now(_tz.utc))
    # Workspace sharing: real user rows first (org_members carries FKs),
    # then the owning user's org + membership.
    from backend.repositories.sqlite.user_repository import SQLiteUserRepository
    users = SQLiteUserRepository(db)
    for uid, email in (("owner-1", "owner@example.com"),
                       ("colleague-1", "colleague@example.com"),
                       ("outsider-9", "outsider@example.com")):
        await users.create_user({"id": uid, "email": email,
                                 "name": uid, "role": "user",
                                 "auth_provider": "local"})
    created = await org_repo.create_org("Owner Workspace", "owner-1")
    org_id = created["org_id"] if isinstance(created, dict) else created
    await org_repo.add_member(org_id, "colleague-1", "member", "owner-1")
    await mcp_repo.update_mcp(mcp_id, {"shared_with_org": True,
                                       "organization_id": org_id})
    yield SimpleNamespaceLike(mcp_repo=mcp_repo, org_repo=org_repo,
                              router=router, mcp_id=mcp_id, org_id=org_id)
    await db.close()


class SimpleNamespaceLike:
    def __init__(self, **kw):
        self.__dict__.update(kw)


@pytest.mark.asyncio
async def test_colleague_reuses_shared_connector_foreign_workspace_blocked(sharing):
    """1+2: same-org colleague invokes; a different workspace cannot."""
    from backend.mcp.tool_router import ToolRouterError

    catalogue = await sharing.router.get_tool_catalog("colleague-1")
    names = [t.get("name") for t in catalogue]
    assert "readStartPage" in names, (
        "a shared connector must be discoverable by the org colleague")

    recorded = {}

    async def _fake_execute(mcp_raw, tool_raw, arguments, user_id, **kw):
        recorded["mcp_id"] = mcp_raw.get("mcp_id")
        recorded["user_id"] = user_id
        return {"status_code": 200, "title": "IANA", "http_status": 200}

    import backend.mcp.tool_router as trm
    original = trm.execute_openapi_tool
    trm.execute_openapi_tool = _fake_execute
    try:
        result = await sharing.router.execute_tool_safe(
            f"{sharing.mcp_id}__readStartPage", {"goal": "x"},
            context={"user_id": "colleague-1"})
    finally:
        trm.execute_openapi_tool = original
    assert result.get("title") == "IANA"
    assert recorded["user_id"] == "colleague-1", (
        "the invocation runs under the CALLER's authority")

    # A user from a DIFFERENT workspace: not the owner, not an org member.
    with pytest.raises(ToolRouterError) as blocked:
        await sharing.router.execute_tool_safe(
            f"{sharing.mcp_id}__readStartPage", {"goal": "x"},
            context={"user_id": "outsider-9"})
    assert "not accessible" in str(blocked.value)

    # And the private catalog must not disclose the connector either.
    outsider_catalog = await sharing.router.get_tool_catalog("outsider-9")
    assert "readStartPage" not in [t.get("name") for t in outsider_catalog]


@pytest.mark.asyncio
async def test_disconnect_blocks_the_next_invocation(sharing):
    """3: revocation takes effect at invocation time — no cached path."""
    from backend.mcp.tool_router import ToolRouterError
    await sharing.mcp_repo.set_mcp_enabled(sharing.mcp_id, False)
    with pytest.raises(ToolRouterError) as blocked:
        await sharing.router.execute_tool_safe(
            f"{sharing.mcp_id}__readStartPage", {"goal": "x"},
            context={"user_id": "colleague-1"})
    assert "disabled" in str(blocked.value).lower(), str(blocked.value)


@pytest.mark.asyncio
async def test_setup_summary_answers_the_five_questions(sharing):
    """4: the five plain-language answers, assembled from live state."""
    import asyncio
    from backend.api.routers.integrations import setup_summary

    class _Req:
        class app:
            class state:
                factory = None
    # Build the minimal request shim the router helper expects.
    factory = SimpleNamespaceLike(
        mcp_repo=sharing.mcp_repo, org_repo=sharing.org_repo,
        audit_repo=None, idempotency_repo=None)
    _Req.app.state.factory = factory
    summary = await setup_summary(
        sharing.mcp_id, _Req(),
        SimpleNamespaceLike(user_id="owner-1", is_admin=lambda: False,
                            is_active=True))
    for key in ("q1_account_and_workspace", "q2_operations_and_permissions",
                "q3_definitions_and_testing", "q4_discovery_and_invocation",
                "q5_update_disconnect_revoke"):
        assert key in summary, key
    assert summary["q3_definitions_and_testing"]["operations_total"] >= 1
    assert summary["q4_discovery_and_invocation"]["can_discover"] == [
        "the connector owner", "members of the shared workspace organization"]
    assert "named" in json.dumps(summary["q5_update_disconnect_revoke"])


import json  # noqa: E402  (used by the summary assertions)
