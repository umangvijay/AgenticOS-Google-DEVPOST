"""Deterministic plans for common goals so the workspace still runs when Gemini is unavailable."""

from __future__ import annotations

import re
from typing import Any, List, Optional, Sequence

from backend.models.schemas import TaskDefinition, WorkflowDefinition
from backend.engine.mcp_catalog import build_input_for_app, detect_named_apps, server_from_prompt

_URL = re.compile(r"https?://[^\s\"'<>]+", re.I)
_EMAIL = re.compile(r"[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}", re.I)

MCP_PHRASES = (
    "mcp", "openapi", "swagger", "build an mcp", "create mcp", "create a mcp",
    "make an mcp", "generate an mcp", "connector for", "an integration for",
    "build an integration", "create an integration", "integrate with", "connect to",
)
TOOL_PHRASES = (
    "create tools", "build tools", "make tools", "generate tools",
    "create a tool", "build a tool", "make a tool", "generate a tool",
    "browser tools", "browser mcp",
)
_QUESTION_START = re.compile(
    r"^(and\s+)?(can you|could you|do you|would you|are you|what|how)\b",
    re.I,
)
_VAGUE_TARGET = re.compile(r"\b(any api|any app|any service|every api|all apis|anything)\b", re.I)
_FOR_TARGET = re.compile(
    r"\b(?:for|with|to)\s+(?:the\s+)?(?!any\b|every\b|all\b|some\b|me\b|us\b|it\b|this\b|that\b)([\w][\w .+\-]{1,48})",
    re.I,
)
BROWSE_WORDS = (
    "log in", "login", "sign in", "signin", "fill the form", "fill out",
    "click through", "browse", "on the website", "on this site", "on the site",
    "complete the", "do this on", "open the site", "human like", "human-like",
)
APP_WORDS = (
    "create a website", "build a website", "generate a website", "create a landing",
    "build a landing", "create an app", "build an app", "generate an app",
    "build me a", "scaffold", "multi-page", "generate a site",
)
USE_AFTER_MCP = (
    "so i can", "so that i", "then ", " and then",     "use them", "use those", "use it", "use the tool", "call the", "call one",
    "list my", "get my", "fetch ", "now ", "using it", "using them", "and call",
    "then call", "then use", "and automate", "and schedule", "and use",
)
EMAIL_WORDS = (
    "email", "e-mail", "e mail", "send mail", "send an email", "write the email",
    "write an email", "draft an email", "mail it",
)


def _wants_browse(text: str, url: Optional[str] = None) -> bool:
    lowered = (text or "").lower()
    if any(w in lowered for w in BROWSE_WORDS):
        return True
    if url and (_is_login_url(url) or _is_spa_hash_url(url)):
        return True
    return False


def _is_login_url(url: str) -> bool:
    u = (url or "").lower()
    return any(p in u for p in ("/login", "/signin", "/sign-in", "/auth/", "/session", "/account/login"))


def _is_spa_hash_url(url: Optional[str]) -> bool:
    """True for in-app routes like https://host/#/home that only exist in the browser."""
    if not url:
        return False
    parsed = url.split("#", 1)
    if len(parsed) < 2:
        return False
    fragment = parsed[1].lstrip("/")
    return bool(fragment) and not fragment.lower().startswith(("http", "openapi", "swagger"))


def _is_spec_url(url: Optional[str], text: str = "") -> bool:
    if not url:
        return False
    lowered = (text or "").lower()
    u = url.lower()
    return bool(
        "openapi" in lowered
        or "swagger" in lowered
        or u.endswith((".json", ".yaml", ".yml"))
        or "/openapi" in u
        or "/swagger" in u
        or "/api-docs" in u
    )


def _wants_app(text: str) -> bool:
    lowered = (text or "").lower()
    return any(w in lowered for w in APP_WORDS)


def _wants_use_after_mcp(text: str) -> bool:
    lowered = (text or "").lower()
    return any(w in lowered for w in USE_AFTER_MCP)


def _prior_was_mcp(prior_goal: str) -> bool:
    return _wants_mcp(prior_goal or "", url=_url(prior_goal or ""))


def _catalog_covers_goal(text: str, catalog: Optional[Sequence[Any]] = None) -> bool:
    """True when registered MCP tools already match what the user is asking to do."""
    if not catalog or not (text or "").strip():
        return False
    lowered = text.lower()
    compact_goal = re.sub(r"[^a-z0-9]", "", lowered)
    named = set(detect_named_apps(text))
    for raw in catalog:
        tool = raw if isinstance(raw, dict) else {}
        mcp_name = str(tool.get("mcp_name") or "")
        tname = str(tool.get("name") or "")
        desc = str(tool.get("description") or "")
        mcp_l = mcp_name.lower()
        if mcp_l and len(mcp_l) >= 4 and mcp_l in lowered:
            return True
        compact_mcp = re.sub(r"[^a-z0-9]", "", mcp_l)
        if compact_mcp and len(compact_mcp) >= 5 and compact_mcp in compact_goal:
            return True
        compact_tool = re.sub(r"[^a-z0-9]", "", tname.lower())
        if compact_tool and len(compact_tool) >= 6 and compact_tool in compact_goal:
            return True
        camel = re.sub(r"([a-z])([A-Z])", r"\1 \2", tname)
        words = [w for w in re.findall(r"[a-z][a-z0-9]+", camel.lower()) if len(w) > 3]
        if words and all(w in lowered for w in words):
            return True
        hay = f"{mcp_l} {tname.lower()} {desc.lower()}"
        if named and any(app in hay for app in named):
            return True
        if "pokemon" in lowered and "poke" in compact_mcp:
            return True
    return False


_EXPLICIT_USE = re.compile(
    r"\b(?:use|call|run|execute|invoke)\b[^.?!]{0,120}?"
    r"\b(?:existing\s+)?(?:integration|mcp|tool|connector|stamp|app)\b['’s\s]*"
    r"([a-zA-Z][a-zA-Z0-9_]{2,40})",
    re.I)


def _explicit_operation(text: str, catalog: Optional[Sequence[Any]] = None):
    """Resolve an EXPLICIT named-operation request against the catalog.

    Returns (operation, agent_tool_name, arguments) when the user asks to
    USE/CALL/RUN an operation that exactly matches an eligible catalog
    entry (case-insensitive on the camelCase name). None when the request
    is a build, a question, or no catalog entry matches."""
    if not (text or "").strip():
        return None
    # Match against the ORIGINAL text so camelCase operation names keep
    # their case; matching is still case-insensitive.
    m = _EXPLICIT_USE.search(text)
    if not m:
        return None
    named = m.group(1)
    # The captured token must look like an operation name, not a UI noun
    # ("search box"): camelCase/snake_case, or a verb-prefixed action.
    if not ("_" in named
            or (any(c.isupper() for c in named) and any(c.islower() for c in named))
            or (len(named) >= 5 and named.lower().startswith(
                ("list", "get_", "get", "fetch", "create", "update", "delete",
                 "read", "send", "add", "remove")))):
        return None
    lowered = text.lower()
    if re.search(r"\b(?:what|how|explain|who)\b", lowered[:40]):
        return None
    args = {}
    lim = re.search(r"limit\s*(?:of|=|:)?\s*(\d+)", lowered)
    if lim:
        args["limit"] = int(lim.group(1))
    if catalog:
        candidates = []
        # Word-boundary match against the raw text — a substring inside a
        # longer identifier must not resolve ("list" is not "listData").
        for raw in catalog:
            tool = raw if isinstance(raw, dict) else {}
            op_name = str(tool.get("name") or "")
            if not op_name:
                continue
            pattern = op_name.replace(" ", "").lower()
            if len(pattern) < 4:
                continue
            if re.search(rf"(?<![a-z0-9]){re.escape(pattern)}(?![a-z0-9])",
                         lowered):
                import os as _os
                if _os.environ.get("PARK_DEBUG"):
                    print("PLOP match:", op_name, "| ok:", tool.get("operation_kind"),
                          "| pv:", tool.get("probe_valid"), "| atn:",
                          repr(tool.get("agent_tool_name")), flush=True)
                # §5.1: browser-kind ops carry the user's ACTUAL intent into
                # the browser agent's decision loop — the goal_template is
                # only a fallback, so without this the agent opened the start
                # page and stopped instead of doing what was asked.
                if str(tool.get("operation_kind") or "") == "browser":
                    args.setdefault("goal", text.strip()[:800])
                # §5.1: several connectors may export the same op name —
                # prefer the one whose start-page probe is CURRENT.
                if tool.get("operation_kind") == "browser" and not tool.get("probe_valid"):
                    candidates.append((op_name,
                                       str(tool.get("agent_tool_name") or ""), args))
                    continue
                return op_name, str(tool.get("agent_tool_name") or ""), args
            if candidates:
                return candidates[0]
    # §3.2: the request EXPLICITLY names an operation no installed
    # connector publishes — still emit the connector_call. Dispatch
    # resolves nothing, queues the linked build, and parks the run; the
    # SAME run resumes when the capability is ready.
    return named, "", args


def _orchestrator_task(goal: str, timeout: int = 180, deps: Optional[List[str]] = None) -> TaskDefinition:
    return TaskDefinition(
        task_id="work-1",
        agent="OrchestratorAgent",
        dependencies=list(deps or []),
        input_data={"goal": goal},
        timeout_seconds=timeout,
    )


def _url(text: str) -> Optional[str]:
    m = _URL.search(text or "")
    if not m:
        return None
    return m.group(0).rstrip(").,;]")


def _has_concrete_mcp_target(text: str, url: Optional[str] = None) -> bool:
    if url:
        return True
    if detect_named_apps(text or ""):
        return True
    if _VAGUE_TARGET.search(text or ""):
        return False
    if _FOR_TARGET.search(re.sub(r"\bin order to\b.*", "", text or "", flags=re.I)):
        return True
    return False


def _wants_mcp(text: str, prior_goal: str = "", url: Optional[str] = None) -> bool:
    lowered = (text or "").lower()
    if not lowered:
        return False
    if detect_named_apps(prior_goal or "") and any(
        w in lowered
        for w in ("these", "those", "them", "the tool", "the mcp", "that mcp", "same ones", "same tools")
    ):
        return True
    spec_url = bool(
        url
        and (
            "openapi" in lowered
            or "swagger" in lowered
            or url.lower().endswith((".json", ".yaml", ".yml"))
            or "/openapi" in url.lower()
            or "/swagger" in url.lower()
        )
    )
    if spec_url:
        return True
    mentions_mcp = any(w in lowered for w in MCP_PHRASES)
    tools_phrase = any(w in lowered for w in TOOL_PHRASES)
    if not mentions_mcp and not tools_phrase:
        return False
    if _QUESTION_START.match(lowered.strip()) and not _has_concrete_mcp_target(text, url):
        return False
    if mentions_mcp:
        if _VAGUE_TARGET.search(lowered) and not _has_concrete_mcp_target(text, url):
            return False
        return True
    return _has_concrete_mcp_target(text, url)


def extract_emails(text: str) -> List[str]:
    seen = set()
    out: List[str] = []
    for match in _EMAIL.findall(text or ""):
        addr = match.lower()
        if addr in seen:
            continue
        seen.add(addr)
        out.append(match)
    return out


def _mcp_tasks(text: str, url: Optional[str], prior_goal: str = "") -> List[TaskDefinition]:
    haystack = "\n".join(p for p in (text, prior_goal) if p).strip()
    lowered = (text or "").lower()
    if not url and len(detect_named_apps(haystack)) <= 1 and not re.search(r"\b(api|openapi|swagger|rest|endpoint)\b", lowered):
        if re.search(r"\b(youtube music|yt music)\b", lowered):
            url = "https://music.youtube.com/"
        elif re.search(r"\b(youtube|yt)\b", lowered):
            url = "https://www.youtube.com/"
        if url:
            haystack += "\nWebsite: " + url
    spec_url = bool(
        url and (
            "openapi" in lowered
            or "swagger" in lowered
            or url.lower().endswith((".json", ".yaml", ".yml"))
            or "/openapi" in url.lower()
            or "/swagger" in url.lower()
        )
    )
    website = bool(url and not spec_url and (_is_spa_hash_url(url) or _is_login_url(url)))
    if not website:
        from backend.mcp.website_mcp import looks_like_website_without_api
        website = looks_like_website_without_api(haystack, url)
    method = ("website" if website else "url") if url else "prompt"
    source = url if method == "url" and url else haystack
    apps = detect_named_apps(haystack) if method == "prompt" else []
    if apps:
        tasks = []
        for i, app_id in enumerate(apps, 1):
            payload = build_input_for_app(app_id)
            if payload:
                tasks.append(TaskDefinition(task_id=f"mcp-{i}", agent="core.mcp_build",
                    tool="mcp_build", input_data=payload, timeout_seconds=180))
        if tasks:
            return tasks
    return [
        TaskDefinition(
            task_id="mcp-1",
            agent="core.mcp_build",
            tool="mcp_build",
            input_data={
                "method": method,
                "source": source,
                "name": "",
                "auth_type": "NONE" if method == "website" else "API_KEY",
            },
            timeout_seconds=180,
        )
    ]


_COMPARE_FEEDS = re.compile(
    r"\b(compare|dedup|deduplicate|merge|combine)\b[^.?!]{0,200}"
    r"feeds?/a[^.?!]{0,200}feeds?/b|\b(compare|dedup|deduplicate|merge|combine)\b"
    r"[^.?!]{0,200}feeds?/b[^.?!]{0,200}feeds?/a", re.I)


def _compare_feeds_tasks(text: str) -> Optional[WorkflowDefinition]:
    """§4.5: a parent that delegates two INDEPENDENT source reads to two
    NAMED specialists, then merges. The specialists are user-installed
    plugin agents bound to one feed tool each (least privilege); the merge
    step depends on BOTH and receives both outputs in its context."""
    urls = re.findall(r"https?://[^\s\"'<>]*feeds?/[ab]", text or "", re.I)
    if len(urls) < 2:
        return None
    has_a = any(u.lower().rstrip("/").endswith("feeds/a") for u in urls)
    has_b = any(u.lower().rstrip("/").endswith("feeds/b") for u in urls)
    if not (has_a and has_b):
        return None
    url_a = next(u for u in urls if u.lower().rstrip("/").endswith("feeds/a"))
    url_b = next(u for u in urls if u.lower().rstrip("/").endswith("feeds/b"))
    return WorkflowDefinition(tasks=[
        TaskDefinition(task_id="feed-a", agent="feed-specialist-a",
                       input_data={"goal": f"Read the job feed at {url_a} and return its records verbatim as JSON."},
                       timeout_seconds=240),
        TaskDefinition(task_id="feed-b", agent="feed-specialist-b",
                       input_data={"goal": f"Read the job feed at {url_b} and return its records verbatim as JSON."},
                       timeout_seconds=240),
        TaskDefinition(task_id="merge-1", agent="core.dedupe",
                       dependencies=["feed-a", "feed-b"], input_data={},
                       timeout_seconds=300),
    ])


def _email_tasks(goal: str, mcp_task_id: Optional[str] = None) -> List[TaskDefinition]:
    recipients = extract_emails(goal)
    deps = [mcp_task_id] if mcp_task_id else []
    prompt = (
        "Write a complete professional email that matches the user's request. "
        "Include To, Subject, and Body. Do not invent that mail was already sent.\n\n"
        f"User request:\n{goal.strip()}"
    )
    if mcp_task_id:
        prompt += (
            f"\n\nThe MCP build finished with this result:\n{{{{ tasks.{mcp_task_id}.output.message }}}}\n"
            "Mention the real tool names from that result."
        )
    tasks = [
        TaskDefinition(
            task_id="mail-draft",
            agent="core.chat",
            dependencies=list(deps),
            input_data={"prompt": prompt},
            timeout_seconds=45,
        )
    ]
    if recipients:
        tasks.append(
            TaskDefinition(
                task_id="mail-send",
                agent="core.email",
                dependencies=["mail-draft"],
                input_data={
                    "to": recipients[0],
                    "subject": "AgentOS update",
                    "body": "{{ tasks.mail-draft.output.reply }}",
                },
                timeout_seconds=45,
            )
        )
    return tasks


def plan_from_goal(goal: str, prior_goal: str = "", catalog: Optional[Sequence[Any]] = None) -> Optional[WorkflowDefinition]:
    text = (goal or "").strip()
    if not text:
        return None
    # Explicitly independent built-in operations may start alongside a build.
    independent = re.split(r"\s*(?:[,;]\s*)?(?:and\s+)?(?:in parallel|separately|simultaneously)[:,]?\s+", text, maxsplit=1, flags=re.I)
    if len(independent) == 2 and all(independent):
        plans = [plan_from_goal(part, catalog=catalog) for part in independent]
        if all(plans):
            tasks = [task for plan in plans for task in plan.tasks]
            if (len({t.task_id for t in tasks}) == len(tasks)
                    and all(t.agent.startswith("core.") for t in tasks)):
                return WorkflowDefinition(tasks=tasks)
        return None  # A compound request needs the full planner.
    mention = re.fullmatch(r"@([A-Za-z0-9_][A-Za-z0-9_.-]*)\s+(.+)", text, flags=re.DOTALL)
    if mention:
        # The worker resolves the ID against enabled plugins visible to this user.
        task = _orchestrator_task(mention.group(2).strip())
        task.agent_id = mention.group(1)
        return WorkflowDefinition(tasks=[task])
    lowered = text.lower().strip(" ?.!")
    url = _url(text)
    haystack = f"{text}\n{prior_goal or ''}"

    help_phrases = (
        "what can you do", "what do you do", "help", "who are you",
        "what are you", "capabilities", "what can u do", "how does this work",
        "what can agentos do",
    )
    greetings = ("hi", "hello", "hey", "yo", "sup", "good morning", "good evening")

    # A follow-up can supply the missing target without repeating the build verb.
    if prior_goal and re.fullmatch(r"(?:yes[, ]+)?(?:please )?(?:you do it|do it|go ahead|build it)[.! ]*", lowered):
        if _wants_mcp(prior_goal, url=_url(prior_goal)) and _has_concrete_mcp_target(prior_goal, _url(prior_goal)):
            target = _url(prior_goal)
            if target:
                return WorkflowDefinition(tasks=_mcp_tasks("Create MCP tools for " + target, target))
            return plan_from_goal(prior_goal, catalog=catalog)
        if "mcp" in prior_goal.lower():
            return WorkflowDefinition(tasks=[TaskDefinition(task_id="target-needed", agent="core.set",
                input_data={"fields": {"reply": "Which service should the MCP tool use, and what should it do? Send its website or API documentation URL."}})])
    if url and text.rstrip(" /.,") == url.rstrip("/") and (not prior_goal or "mcp" in prior_goal.lower()):
        return WorkflowDefinition(tasks=_mcp_tasks("Create MCP tools for " + url, url))

    # A hosted worker cannot operate a checkout on the user's device.
    git_action = re.search(r"\b(push|pull|fetch)\b", lowered)
    git_target = url or (_url(prior_goal) if git_action else None)
    if (git_action and re.search(r"\b(?:git|github|gitlab|repo|repository|checkout)\b", lowered)
            and not re.search(r"\b(?:mcp|connector|explain|what|how)\b", lowered)):
        fields = {"reply": "Which HTTPS Git repository should I use? Send its URL and the operation (push, pull, or fetch)."}
        if git_target and git_target.startswith("https://"):
            branch = re.search(r"\bbranch\s+`?([\w./-]+)", text, re.I)
            fields = {"reply": "The Git request is ready for your local checkout. Authorize it on your device.",
                      "git_request": {"operation": git_action.group(1), "url": git_target,
                                      "branch": branch.group(1) if branch else None}}
        return WorkflowDefinition(tasks=[TaskDefinition(task_id="git-request", agent="core.set",
            input_data={"fields": fields})])

    mentions_connector = any(word in lowered for word in MCP_PHRASES + TOOL_PHRASES)
    asks_requirements = bool(re.search(
        r"\b(?:what|which)\b.{0,55}\b(?:need|required|requirements|require)\b|"
        r"^(?:how (?:do|can|would))\b.{0,45}\b(?:create|build|make|connect)\b", lowered))
    if mentions_connector and not asks_requirements and re.match(r"^(?:explain|what (?:is|are)|how does)\b", lowered):
        return WorkflowDefinition(tasks=[TaskDefinition(task_id="chat-1", agent="core.chat",
            input_data={"prompt": text}, timeout_seconds=60)])
    if mentions_connector and (asks_requirements or (
        not _has_concrete_mcp_target(text, url) and
        not re.search(r"\b(?:youtube|yt|github|gitlab)\b", lowered) and
        not prior_goal and re.search(r"\b(?:any mcp|mcp(?: tools?)?$)", lowered)
    )):
        return WorkflowDefinition(tasks=[TaskDefinition(task_id="chat-1", agent="core.chat",
            input_data={"prompt": text, "topic": "connector_requirements"}, timeout_seconds=60)])

    if lowered in greetings or lowered.startswith("hi ") or lowered.startswith("hello "):
        return WorkflowDefinition(tasks=[
            TaskDefinition(
                task_id="chat-1",
                agent="core.chat",
                input_data={"prompt": text},
                timeout_seconds=25,
            ),
        ])

    if lowered in help_phrases or lowered == "?":
        return WorkflowDefinition(tasks=[
            TaskDefinition(
                task_id="chat-1",
                agent="core.chat",
                input_data={"prompt": text},
                timeout_seconds=25,
            ),
        ])

    health_words = ("health", "uptime", "status code", "is it up", "site health", "check the health")
    http_words = ("fetch", "get ", "http get", "call ", "request ")
    # §4.5: compare/dedupe across TWO feed URLs delegates to the named
    # specialists BEFORE anything else claims the URLs.
    compare = _compare_feeds_tasks(text)
    if compare:
        return compare
    wants_mcp = _wants_mcp(text, prior_goal=prior_goal, url=url)
    wants_email = any(w in lowered for w in EMAIL_WORDS)

    if _prior_was_mcp(prior_goal):
        prior_apps = set(detect_named_apps(prior_goal))
        new_apps = [a for a in detect_named_apps(text) if a not in prior_apps]
        reuse_existing = any(
            w in lowered
            for w in (
                "these", "those", "them", "the tool", "the mcp", "that mcp",
                "same ones", "same tools", "use it", "call it", "call them",
            )
        ) or _wants_use_after_mcp(text)
        prior_url = _url(prior_goal)
        new_url = bool(url and url != prior_url)
        if reuse_existing and not new_apps and not new_url:
            compare = _compare_feeds_tasks(text)
            if compare:
                return compare
            return WorkflowDefinition(tasks=[_orchestrator_task(text, timeout=180)])

    # §Phase2/2.3: an explicit named-operation request dispatches the SAVED
    # operation through core.connector_call — identity (integration,
    # revision, operation) survives into the worker task, eligibility is
    # re-checked at execution time, and no duplicate integration is built.
    explicit = _explicit_operation(text, catalog)
    if explicit and not wants_mcp:
        operation, agent_tool_name, args = explicit
        return WorkflowDefinition(tasks=[
            TaskDefinition(task_id="connector-1", agent="core.connector_call",
                           input_data={"operation": operation,
                                       "agent_tool_name": agent_tool_name,
                                       "arguments": args,
                                       "requested_text": text[:4000]},
                           timeout_seconds=120)])

    urls = list(dict.fromkeys(m.group(0).rstrip(").,;]") for m in _URL.finditer(text)))
    # Mixed goals must reach the planner intact, rather than taking the first URL.
    residual = _URL.sub("", lowered)
    extra_work = bool(re.search(
        r"\b(?:save|remember|memory|summarize|summarise|compare|email|write|create|build|fetch|download|translate)\b",
        residual,
    ))
    if url and any(w in lowered for w in health_words) and not wants_mcp and not _wants_browse(text, url):
        summary_requested = bool(re.search(r"\b(?:summarize|summarise)\b", residual))
        other_work = bool(re.search(
            r"\b(?:save|remember|memory|compare|email|write|create|build|fetch|download|translate)\b", residual,
        ))
        if extra_work and (not summary_requested or other_work):
            return None
        tasks = [
            TaskDefinition(task_id=f"health-{i}", agent="core.health", input_data={"url": target}, timeout_seconds=45)
            for i, target in enumerate(urls, 1)
        ]
        if summary_requested:
            tasks.append(TaskDefinition(
                task_id="summarize-health", agent="core.chat",
                input_data={"prompt": text}, dependencies=[task.task_id for task in tasks],
            ))
        return WorkflowDefinition(tasks=tasks)

    if wants_mcp:
        if _wants_use_after_mcp(text) and _catalog_covers_goal(text, catalog):
            return WorkflowDefinition(tasks=[_orchestrator_task(text)])
        if not url and not server_from_prompt(text) and not detect_named_apps(text) and not re.search(r"\b(?:youtube|yt)\b", lowered):
            return WorkflowDefinition(tasks=[TaskDefinition(task_id="target-needed", agent="core.set",
                input_data={"fields": {"reply": "Send the service’s website or API documentation URL and the operation you want. I need a real target before I can build and test this tool."}})])
        tasks = _mcp_tasks(text, url, prior_goal)
        mcp_ids = [t.task_id for t in tasks]
        if _wants_use_after_mcp(text) or any(w in lowered for w in BROWSE_WORDS) or _wants_app(text):
            timeout = 300 if any(w in lowered for w in BROWSE_WORDS) else 180
            tasks.append(_orchestrator_task(text, timeout=timeout, deps=mcp_ids))
        elif wants_email and mcp_ids:
            extra = _email_tasks(haystack, mcp_task_id=mcp_ids[-1])
            extra[0].dependencies = list(mcp_ids)
            tasks.extend(extra)
        return WorkflowDefinition(tasks=tasks)

    if _wants_browse(text, url):
        return WorkflowDefinition(tasks=[_orchestrator_task(text, timeout=300)])

    if _wants_app(text):
        return WorkflowDefinition(tasks=[_orchestrator_task(text, timeout=240)])

    if _prior_was_mcp(prior_goal) and not _QUESTION_START.match(lowered.strip()) and len(text) > 12:
        return WorkflowDefinition(tasks=[_orchestrator_task(text, timeout=180)])

    if _catalog_covers_goal(text, catalog) and not wants_email:
        return WorkflowDefinition(tasks=[_orchestrator_task(text, timeout=180)])

    if wants_email:
        return WorkflowDefinition(tasks=_email_tasks(text))

    if url and _is_login_url(url):
        return WorkflowDefinition(tasks=[_orchestrator_task(text, timeout=300)])

    if url:
        # Only plain GET requests bypass planning; compound deliverables use the AI DAG.
        if re.search(r"\b(?:save|remember|memory|summarize|summarise|compare|write|then|post|delete|update)\b", residual):
            return None
        return WorkflowDefinition(tasks=[
            TaskDefinition(task_id=f"http-{i}", agent="core.http",
                           input_data={"url": target, "method": "GET"}, timeout_seconds=45)
            for i, target in enumerate(urls, 1)
        ])
    if re.match(r"^(?:what|who|why|when|where|how|explain|define)\b", lowered) and not any(
        word in lowered for word in ("latest", "search", "look up", "research", "today", "current", "my ")
    ):
        return WorkflowDefinition(tasks=[TaskDefinition(task_id="chat-1", agent="core.chat",
            input_data={"prompt": text}, timeout_seconds=60)])
    # Length is not intent: short automation goals still need planning.

    return None
