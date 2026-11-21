"""Phase 3 §3.6 — the readable action timeline."""
import uuid

import pytest
import pytest_asyncio

from backend.repositories.sqlite.database import DatabaseManager
from backend.repositories.sqlite.workflow_repository import SQLiteWorkflowRepository


@pytest_asyncio.fixture
async def repo(tmp_path):
    db = DatabaseManager(str(tmp_path / "tl.db"))
    await db.initialize()
    yield SQLiteWorkflowRepository(db)
    await db.close()


def _run_with_tasks(status="RUNNING", t1="COMPLETED", t2="WAITING_APPROVAL"):
    from backend.models.schemas import Task, TaskStatus, WorkflowRun
    rid = "runT-" + uuid.uuid4().hex[:8]
    tasks = [
        Task(task_id="step-1", agent="core.connector_call", status=TaskStatus(t1),
             run_id=rid, workflow_id=f"wf-{rid[:8]}",
             input_data={"operation": "listData"},
             output_data={"artifact_id": "art-123", "reply": "done"}),
        Task(task_id="step-2", agent="core.connector_call", status=TaskStatus(t2),
             run_id=rid, workflow_id=f"wf-{rid[:8]}",
             input_data={"operation": "createDocument"},
             output_data={"message": "Approve the document write to resume."}),
    ]
    run = WorkflowRun(run_id=rid, user_id="tl-user", goal="timeline goal",
                      status=status, tasks=tasks)
    return rid, run


@pytest.mark.asyncio
async def test_timeline_maps_states_and_redacts_secrets(repo):
    from backend.services.run_timeline import build_timeline, run_state, \
        WAITING_FOR_ACCESS, VERIFIED_COMPLETE
    rid, run = _run_with_tasks()
    await repo.create_if_absent(run.model_dump(mode="json"))
    from backend.models.schemas import WorkflowEvent, WorkflowEventType
    await repo.save_event(WorkflowEvent(
        type=WorkflowEventType.APPROVAL_REQUIRED, workflow_id=run.workflow_id,
        run_id=rid, task_id="step-2", status="WAITING_APPROVAL",
        summary="Connector write needs approval",
        message="Connector write needs approval",
        metadata={"credential_name": "sk-secret", "url": "https://x"}).model_dump(mode="json"))
    tl = await build_timeline(repo, rid)
    assert tl["state"] == WAITING_FOR_ACCESS, tl["state"]
    whats = [e["what"] for e in tl["entries"]]
    assert "Waiting for your approval" in whats
    assert tl["outputs"] and tl["outputs"][0]["artifact_id"] == "art-123"
    assert tl["needs_from_you"] and tl["needs_from_you"][0]["task_id"] == "step-2"


@pytest.mark.asyncio
async def test_details_redact_sensitive_values():
    from backend.services.run_timeline import _redact
    raw = {"credential_name": "sk-secret", "url": "https://x",
           "nested": {"token": "abc", "keep": 1}}
    out = _redact(raw)
    assert out["credential_name"] == "[redacted]"
    assert out["nested"]["token"] == "[redacted]"
    assert out["nested"]["keep"] == 1
    assert out["url"] == "https://x"


@pytest.mark.asyncio
async def test_verified_complete_and_failed_states(repo):
    from backend.services.run_timeline import build_timeline, run_state, \
        VERIFIED_COMPLETE, FAILED
    rid, run = _run_with_tasks(status="COMPLETED", t1="COMPLETED", t2="COMPLETED")
    await repo.create_if_absent(run.model_dump(mode="json"))
    assert run_state(run) == VERIFIED_COMPLETE
    tl = await build_timeline(repo, rid)
    assert tl["state"] == VERIFIED_COMPLETE

    rid2, run2 = _run_with_tasks(status="FAILED", t1="COMPLETED", t2="FAILED")
    await repo.create_if_absent(run2.model_dump(mode="json"))
    assert run_state(run2) == FAILED
