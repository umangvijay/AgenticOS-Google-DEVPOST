"""Invoke a built capability using its durable parent link and current eligibility.

§29.14 revision: discovery searches the owner's eligible INSTALLED
operations FIRST. When a run's task carries no build reference (a fresh
run of a saved automation whose capability already exists), the
installed connector that publishes the operation is resolved directly —
through the same eligibility checks (owner, enabled, current
validation evidence) as the build-child path. A run that DOES carry a
wait keeps its pinned build identity.

§3.2 revision: when the requested operation is NOT installed and the
request carries a forgeable source, the missing-tool lifecycle runs
INSIDE ordinary execution — a linked durable build is queued, the step
parks as a capability-build approval, and the SAME run resumes when the
capability is READY (§12.7). Two simultaneous requests for one missing
operation share a single build through the admission idempotency key.
"""
import json
import re
from typing import Optional

from backend.repositories.wait_repository import get_wait_repo
from backend.services.connector_eligibility import evaluate_capability_readiness
from backend.services.approvals_engine import ApprovalRequiredException
from backend.services.auth_challenges import ChallengePause

_URL_RE = re.compile(r"https?://[^\s\"'<>]+")


async def _resolve_installed_operation(router, user_id: str, operation: str):
    """The owner's enabled connector publishing `operation` with CURRENT
    validation evidence — or None when no installed capability covers it."""
    if not operation or "__" in operation:
        raise ValueError("A single generated operation name is required")
    mcps = await router.mcp_repo.list_mcps(user_id)
    for mcp in mcps or []:
        if not mcp.get("is_enabled") or mcp.get("owner") != user_id:
            continue
        cached = await router.mcp_repo.get_cached_tools(mcp["mcp_id"])
        for tool in cached or []:
            tool_name = tool.get("tool_name") if isinstance(tool, dict) \
                else getattr(tool, "tool_name", None)
            if tool_name != operation:
                continue
            runs = await router.mcp_repo.list_validation_runs(mcp["mcp_id"])
            readiness = evaluate_capability_readiness(
                mcp, {"status": "success", "mcp_id": mcp["mcp_id"],
                      "user_id": user_id,
                      "required_operations": [operation]}, runs)
            if readiness["ready"]:
                return mcp
    return None


def _forgeable_source(inputs) -> Optional[str]:
    """A source the forge can build from, taken from the user's request."""
    text = str(inputs.get("requested_text") or "")
    m = _URL_RE.search(text)
    if m:
        return m.group(0).rstrip(").,;]")
    return None


def _capability_build_approval(context, operation: str, source: str,
                               build_ref: str, build_run_id: str = ""):
    """The durable approval a parked connector task carries."""
    from backend.models.security import AutonomyLevel, RiskLevel
    from backend.services.approvals_engine import ApprovalsEngine
    return ApprovalsEngine().create_approval_request(
        user_id=context.get("user_id"),
        tool_name="build_integration",
        tool_version="1",
        risk_level=RiskLevel.HIGH,
        autonomy_level=AutonomyLevel.L2_SEMI_AUTONOMOUS,
        arguments={
            "build_id": build_ref,
            "build_run_id": build_run_id,
            "method": "auto",
            "source": source[:400],
            "operation": operation,
            "_challenge_type": "capability_build",
            "_challenge_url": f"sandtable://builds/{build_ref}",
        },
        workflow_id=context.get("workflow_id") or "unknown",
        run_id=context.get("run_id") or "unknown",
        task_id=context.get("task_id") or "unknown")


async def _park_on_linked_build(router, context, operation: str, source: str):
    """§3.2: queue the durable forge build and PARK the current task on it.

    Raises ApprovalRequiredException (the park) on success — the worker's
    build-waiter resumes this exact run when the capability is READY. A
    simultaneous identical request resolves the queued build's child run
    from the accepted command and waits on the SAME build.
    """
    from backend.mcp.website_mcp import looks_like_website_without_api
    from backend.services.connector_build_service import (
        ORIGIN_CHAT, BuildAdmissionDenied, request_durable_build)
    from backend.services.approvals_engine import ApprovalRequiredException

    if source.startswith(("http://", "https://")):
        method = ("website"
                  if looks_like_website_without_api(source, url=source)
                  else "url")
    else:
        method = "prompt"

    _ctx = context or {}
    try:
        dispatch = await request_durable_build(
            router, user_id=_ctx.get("user_id"), method=method,
            source=source, name="", origin=ORIGIN_CHAT,
            parent_run_id=_ctx.get("run_id"),
            parent_workflow_id=_ctx.get("workflow_id"),
            parent_task_id=_ctx.get("task_id"),
            workflow_engine=_ctx.get("workflow_engine"),
            organization_id=_ctx.get("organization_id"),
            required_operations=[operation])
    except BuildAdmissionDenied as denied:
        if getattr(denied, "first_command_id", None):
            # Same missing operation already building: bind THIS run's wait
            # to the SAME child build instead of forking a duplicate forge.
            child_run_id = None
            try:
                from backend.services.command_service import get_command_repo
                cmd_repo = getattr(router, "command_repo", None) or get_command_repo()
                if cmd_repo is not None:
                    cmd = await cmd_repo.get_command(denied.first_command_id)
                    payload = cmd.get("payload") if isinstance(cmd, dict) \
                        else getattr(cmd, "payload", None)
                    if isinstance(payload, str):
                        payload = json.loads(payload)
                    child_run_id = (cmd.get("run_id") if isinstance(cmd, dict)
                                    else getattr(cmd, "run_id", None)) \
                        or (payload or {}).get("run_id")
            except Exception:
                child_run_id = None
            waits = get_wait_repo()
            if waits and child_run_id:
                await waits.create_wait(
                    _ctx.get("run_id"), _ctx.get("task_id"),
                    child_run_id=child_run_id,
                    child_command_id=denied.first_command_id,
                    condition="child_build_succeeded")
            raise ApprovalRequiredException(
                f"Building the missing capability for '{operation}' — a build "
                f"is already queued ({denied.first_command_id[:12]}); this run "
                "waits on the same build and resumes when it is ready.",
                _capability_build_approval(_ctx, operation, source,
                                           denied.first_command_id,
                                           child_run_id or "")) from denied
        raise RuntimeError(
            f"Build not accepted ({denied.reason.value}): {denied.message}"
            " Do not retry immediately.") from denied

    build_id = dispatch["build_id"]
    raise ApprovalRequiredException(
        f"Building the missing capability for '{operation}' (build "
        f"{build_id[:8]}); this run resumes automatically when it is ready.",
        _capability_build_approval(_ctx, operation, source, build_id,
                                   dispatch.get("run_id") or ""))


async def invoke_built_capability(router, workflow_repo, context, inputs):
    if router is None:
        raise RuntimeError("Tool router unavailable")
    build_id = inputs.get("build_id")
    if not build_id:
        waits = get_wait_repo()
        wait = await waits.latest_wait(context["run_id"], context["task_id"]) if waits else None
        if not wait or not str(wait.get("state", "")).startswith("resolved"):
            # §29.14 revision: no build reference — discover the INSTALLED
            # capability first. A run of a saved automation whose
            # capability already exists goes straight to the pinned
            # installed revision through the same eligibility checks.
            operation = inputs.get("operation")
            if isinstance(operation, str) and operation:
                # §Phase2/2.3: when the task carries the EXACT
                # agent_tool_name resolved by the planner, dispatch through
                # it directly — the integration identity was resolved at
                # planning time and must not drift. Eligibility is still
                # enforced inside execute_tool_safe.
                pinned = inputs.get("agent_tool_name")
                if isinstance(pinned, str) and "__" in pinned:
                    arguments = inputs.get("arguments", {})
                    if not isinstance(arguments, dict):
                        raise ValueError("Tool arguments must be an object")
                    import logging as _logging
                    _log = _logging.getLogger(__name__)
                    try:
                        _log.error("PINNED-DISPATCH %s starting (args keys %s)",
                                     pinned, sorted(arguments.keys()))
                        out = await router.execute_tool_safe(
                            pinned, arguments, context=context)
                        _log.error("PINNED-DISPATCH %s completed ok", pinned)
                        return out
                    except (ApprovalRequiredException, ChallengePause):
                        _log.error("PINNED-DISPATCH %s parked for approval", pinned)
                        raise
                    except Exception as _exc:
                        _log.error("PINNED-DISPATCH %s failed: %s: %s",
                                     pinned, type(_exc).__name__, str(_exc)[:200])
                        # §5.1: approval parks and security challenges MUST
                        # propagate — the engine parks the task and the user
                        # resolves it. Swallowing them here silently re-routed
                        # browser actions into the build queue (observed live:
                        # runOnSite parked on a failed build instead of the
                        # tool-approval the policy raised).
                        raise
                    except Exception:
                        # §5.1: the pinned failure must be VISIBLE — a silent
                        # fall-through hid the real browser failure behind a
                        # confusing build attempt.
                        import logging as _logging
                        _logging.getLogger(__name__).warning(
                            "Pinned dispatch of %s failed; falling through to "
                            "installed-operation resolution", pinned, exc_info=True)
                        pass
                installed = await _resolve_installed_operation(
                    router, context.get("user_id"), operation)
                if installed is not None:
                    arguments = inputs.get("arguments", {})
                    if not isinstance(arguments, dict):
                        raise ValueError("Tool arguments must be an object")
                    return await router.execute_tool_safe(
                        f"{installed['mcp_id']}__{operation}", arguments,
                        context=context)
                # §3.2: missing-tool creation is part of ordinary workflow
                # execution. When the request is forgeable, queue the
                # linked durable build and PARK this step — the SAME run
                # resumes when the capability is READY (§12.7). With no
                # forgeable source, ask for the smallest missing item
                # (§3.2.4) — the run keeps its progress parked.
                source = _forgeable_source(inputs)
                if source:
                    await _park_on_linked_build(router, context, operation, source)
                raise RuntimeError(
                    f"The operation '{operation}' is not available: no enabled "
                    "integration with current validation evidence publishes it. "
                    "Share the app's OpenAPI/documentation URL (or name the "
                    "application) so the workspace can build the connector — "
                    "this run keeps its progress and resumes automatically.")
            raise RuntimeError("Built capability has not resolved its parent wait")
        child = await workflow_repo.get_run(wait["child_run_id"])
        if not child or child.get("user_id") != context["user_id"] or child.get("status") != "COMPLETED":
            raise RuntimeError("Child build is unavailable or unauthorized")
        builds = [t for t in child.get("tasks", []) if t.get("agent") == "core.mcp_build"]
        if len(builds) != 1:
            raise RuntimeError("Child build reference is ambiguous")
        child_inputs = builds[0].get("input_data") or {}
        if isinstance(child_inputs, str):
            child_inputs = json.loads(child_inputs)
        build_id = child_inputs.get("build_id")
    build = await router.mcp_repo.get_build(build_id)
    if not build or build.get("user_id") != context["user_id"]:
        raise RuntimeError("Build is not accessible")
    operation = inputs.get("operation")
    if not isinstance(operation, str) or not operation or "__" in operation:
        raise ValueError("A single generated operation name is required")
    connector = await router.mcp_repo.get_mcp(build.get("mcp_id")) if build.get("mcp_id") else None
    runs = await router.mcp_repo.list_validation_runs(build["mcp_id"]) if connector else []
    readiness = evaluate_capability_readiness(connector, {**build, "required_operations": [operation]}, runs)
    if not readiness["ready"]:
        raise RuntimeError("Built capability is not ready: " + str(readiness["next_action"]))
    arguments = inputs.get("arguments", {})
    if not isinstance(arguments, dict):
        raise ValueError("Tool arguments must be an object")
    return await router.execute_tool_safe(f"{build['mcp_id']}__{operation}", arguments, context=context)
