"""§3.6 — the readable action timeline.

A user should answer "What happened?", "Where is my output?", and "What
does the agent need from me?" without opening server logs. This assembles
the run's durable events + tasks into HUMAN entries — each tied to its
task, tool revision, or artifact — and maps the execution states onto the
seven user-facing states: working, waiting for access, retry scheduled,
partially complete, failed, cancelled, verified complete.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from backend.engine.repo_adapter import maybe_await

# §3.6 user-facing states.
WORKING = "working"
WAITING_FOR_ACCESS = "waiting for access"
RETRY_SCHEDULED = "retry scheduled"
PARTIALLY_COMPLETE = "partially complete"
FAILED = "failed"
CANCELLED = "cancelled"
VERIFIED_COMPLETE = "verified complete"

_TASK_STATE_MAP = {
    "RUNNING": WORKING,
    "PENDING": WORKING,
    "WAITING": WORKING,
    "WAITING_APPROVAL": WAITING_FOR_ACCESS,
    "BLOCKED": WAITING_FOR_ACCESS,
    "RETRYING": RETRY_SCHEDULED,
    "RECOVERING": RETRY_SCHEDULED,
    "COMPLETED": VERIFIED_COMPLETE,
    "NEEDS_REVIEW": PARTIALLY_COMPLETE,
    "FAILED": FAILED,
    "CANCELLED": CANCELLED,
    "SKIPPED": PARTIALLY_COMPLETE,
}

_READABLE_EVENT = {
    "WORKFLOW_STARTED": "Run started",
    "WORKFLOW_COMPLETED": "Run verified complete",
    "WORKFLOW_FAILED": "Run failed",
    "TASK_STARTED": "Step started",
    "TASK_COMPLETED": "Step completed",
    "TASK_FAILED": "Step failed",
    "TASK_RETRYING": "Retry scheduled",
    "TASK_RECOVERING": "Recovering from a failure",
    "APPROVAL_REQUIRED": "Waiting for your approval",
    "APPROVAL_GRANTED": "You approved — resuming",
    "APPROVAL_REJECTED": "You rejected — step cancelled",
    "TOOL_INVOKED": "Connector operation invoked",
    "TOOL_COMPLETED": "Connector operation finished",
    "TASK_NEEDS_REVIEW": "Finished, but the result needs your review",
    "WORKFLOW_NEEDS_REVIEW": "Finished with items that need review",
}


def run_state(run: Any) -> str:
    """The seven user-facing states for the whole run. Accepts a dict or a
    WorkflowRun model."""
    if hasattr(run, "model_dump") and not isinstance(run, dict):
        run = run.model_dump(mode="json")
    status = str((run.get("status") or "")).upper()
    if status in ("COMPLETED",):
        tasks = run.get("tasks") or []
        if all(str(t.get("status")).upper() == "COMPLETED" for t in tasks):
            return VERIFIED_COMPLETE
        return PARTIALLY_COMPLETE
    if status in ("NEEDS_REVIEW",):
        return PARTIALLY_COMPLETE
    if status in ("FAILED",):
        return FAILED
    if status in ("CANCELLED", "EXPIRED"):
        return CANCELLED
    if status in ("PENDING", "RUNNING"):
        tasks = run.get("tasks") or []
        if any(str(t.get("status")).upper() in ("WAITING_APPROVAL", "BLOCKED")
               for t in tasks):
            return WAITING_FOR_ACCESS
        if any(str(t.get("status")).upper() in ("RETRYING", "RECOVERING")
               for t in tasks):
            return RETRY_SCHEDULED
        return WORKING
    return WORKING


def _redact(payload: Any) -> Any:
    """Raw diagnostics stay under Details with sensitive values removed."""
    if not isinstance(payload, dict):
        return payload
    sensitive = {"password", "secret", "token", "api_key", "authorization",
                 "credential_name", "credential_reference"}
    out = {}
    for k, v in payload.items():
        if str(k).lower() in sensitive:
            out[k] = "[redacted]"
        elif isinstance(v, dict):
            out[k] = _redact(v)
        else:
            out[k] = v
    return out


async def build_timeline(repo, run_id: str, limit: int = 200) -> Optional[Dict[str, Any]]:
    """The readable timeline for one run: entries + the run's user state."""
    run = await maybe_await(repo.get_run(run_id))
    if not run:
        return None
    entries: List[Dict[str, Any]] = []
    try:
        getter = getattr(repo, "get_events", None)
        events = await maybe_await(getter(run_id)) if getter else []
    except Exception:
        events = []
    for e in events or []:
        if not isinstance(e, dict):
            continue
        etype = str(e.get("type") or "")
        entry = {
            "at": str(e.get("timestamp") or e.get("created_at") or ""),
            "event_id": str(e.get("event_id") or ""),
            "what": _READABLE_EVENT.get(etype, etype.replace("_", " ").title()),
            "task_id": e.get("task_id"),
            "state": _TASK_STATE_MAP.get(str(e.get("status") or "").upper())
            if e.get("status") else None,
        }
        message = e.get("message")
        if message:
            entry["message"] = str(message)[:400]
        raw = e.get("metadata") or e.get("payload")
        if raw:
            entry["details"] = _redact(raw if isinstance(raw, dict) else {"raw": raw})
        entries.append(entry)
    # Task-anchored entries even without events (restarts replay state).
    seen_pairs = {(x.get("task_id"), x.get("what")) for x in entries}
    for t in run.get("tasks") or []:
        status = str(t.get("status") or "").upper()
        if status in ("COMPLETED",) and (t.get("task_id"), "Step completed") not in seen_pairs:
            entries.append({
                "at": str(t.get("updated_at") or ""),
                "what": "Step completed",
                "task_id": t.get("task_id"),
                "state": VERIFIED_COMPLETE,
            })
        elif status == "WAITING_APPROVAL" and \
                (t.get("task_id"), "Waiting for your approval") not in seen_pairs:
            od = t.get("output_data") or {}
            entries.append({
                "at": str(t.get("updated_at") or ""),
                "what": "Waiting for your approval",
                "task_id": t.get("task_id"),
                "state": WAITING_FOR_ACCESS,
                "message": str(od.get("message") or "")[:400] or None,
            })
    entries.sort(key=lambda x: x.get("at") or "")
    output_refs = []
    for t in run.get("tasks") or []:
        od = t.get("output_data") or {}
        for key in ("artifact_id", "deliverable_id", "document", "url"):
            if isinstance(od, dict) and od.get(key):
                output_refs.append({"task_id": t.get("task_id"),
                                    key: str(od[key])[:300]})
    blocked = [t.get("task_id") for t in (run.get("tasks") or [])
               if str(t.get("status")).upper() in ("WAITING_APPROVAL", "BLOCKED")]
    return {
        "run_id": run_id,
        "state": run_state(run),
        "entries": entries[-limit:],
        "outputs": output_refs,
        "needs_from_you": (
            [{"task_id": t, "action": "approve to resume this step"} for t in blocked]
            or None),
        "elapsed_hint": str(run.get("updated_at") or ""),
    }
