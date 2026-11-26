#!/usr/bin/env python3
"""Discover publisher models and optionally probe text, JSON and tool round trips.

No API keys are printed or saved. --inference incurs bounded Vertex usage.
Run once under EACH deployed API/worker identity, not just an owner's account.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import importlib.metadata
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.services.gemini_catalog import MODELS, workflow_eligible


def error_status(exc):
    code = getattr(exc, "code", None)
    return {"status": {400: "request_incompatible", 401: "unauthenticated",
                       403: "permission_denied", 404: "model_or_location_unavailable",
                       429: "quota_or_capacity"}.get(code, "probe_failed"),
            "error_type": type(exc).__name__, "http_status": code if isinstance(code, int) else None}


async def probe(client, model):
    from google.genai import types
    from backend.services.gemini_client import _generate_content_async
    async def generate(contents, **config):
        return await _generate_content_async(client, model=model, contents=contents,
            config=types.GenerateContentConfig(max_output_tokens=1024, **config))
    checks = {}
    try:
        response = await generate("Reply with the word OK.")
        if not response.text or not response.text.strip():
            raise ValueError("No text output")
        checks["text"] = True
        response = await generate('Return JSON with ok set to true.', response_mime_type="application/json",
            response_schema={"type": "OBJECT", "properties": {"ok": {"type": "BOOLEAN"}}, "required": ["ok"]})
        if json.loads(response.text or "null") != {"ok": True}:
            raise ValueError("Structured output did not match schema/value")
        checks["structured_output"] = True
        user = types.Content(role="user", parts=[types.Part(text="Call catalog_ping, then report its result.")])
        tool = types.Tool(function_declarations=[types.FunctionDeclaration(
            name="catalog_ping", description="Return a synthetic connectivity result; no external effects.",
            parameters={"type": "OBJECT", "properties": {}})])
        response = await generate([user], tools=[tool],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            tool_config=types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode="ANY")))
        content = response.candidates[0].content
        calls = [p.function_call for p in content.parts if p.function_call]
        if not calls or any(call.name != "catalog_ping" for call in calls):
            raise ValueError("Expected tool was not called")
        # Keep the ORIGINAL content and opaque signatures; reconstructing only
        # function names/arguments breaks Gemini's signed reasoning context.
        answer = types.Content(role="user", parts=[types.Part(function_response=types.FunctionResponse(
            name=call.name, id=call.id, response={"result": "OK"})) for call in calls])
        response = await generate([user, content, answer], tools=[tool],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            tool_config=types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode="NONE")))
        if not response.text or not response.text.strip():
            raise ValueError("Tool follow-up returned no text")
        checks["tool_round_trip"] = True
        return {"status": "inference_verified", "checks": checks}
    except Exception as exc:
        return {**error_status(exc), "checks": checks}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default="agentos-devpost")
    parser.add_argument("--location", default="global")
    parser.add_argument("--service-account", help="Impersonate the actual API or worker service account")
    parser.add_argument("--models", help="Comma-separated exact catalog IDs; defaults to supported workflow models")
    parser.add_argument("--inference", action="store_true", help="Run up to four small paid calls per model")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    from google import genai
    selected = args.models.split(",") if args.models else [m.id for m in MODELS if workflow_eligible(m.id)]
    selected = list(dict.fromkeys(m.strip() for m in selected))
    if not selected or any(not workflow_eligible(m) for m in selected):
        parser.error("Only reviewed, non-retired workflow model IDs may be probed")
    version = importlib.metadata.version("google-genai")
    if tuple(int(x) for x in version.split(".")[:3]) < (2, 34, 0):
        parser.error("Install repository requirements: Gemini 4 requires google-genai >= 2.34.0")
    report = {"project": args.project, "location": args.location,
              "identity": args.service_account or "local_adc_unverified_identity",
              "sdk_version": version, "checked_at": datetime.now(timezone.utc).isoformat(),
              "discovery": {}, "models": {}}
    try:
        credentials = None
        if args.service_account:
            from google.oauth2.credentials import Credentials
            result = subprocess.run(["gcloud", "auth", "print-access-token",
                f"--impersonate-service-account={args.service_account}", f"--project={args.project}"],
                check=True, capture_output=True, text=True, timeout=60)
            credentials = Credentials(result.stdout.strip())
        with genai.Client(vertexai=True, project=args.project, location=args.location,
                          credentials=credentials, http_options=types_http_options()) as client:
            try:
                names = sorted({m.name for m in client.models.list(config={"query_base": True})
                                if m.name and "gemini" in m.name})
                report["discovery"] = {"status": "catalog_listed", "names": names,
                                       "proves_project_inference": False}
            except Exception as exc:
                report["discovery"] = error_status(exc)
            for model in selected:
                report["models"][model] = asyncio.run(probe(client, model)) if args.inference else {"status": "not_probed"}
                print(f"{model}: {report['models'][model]['status']}", flush=True)
    except Exception as exc:
        report["error"] = error_status(exc)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    passed = args.inference and all(report["models"].get(m, {}).get("status") == "inference_verified" for m in selected)
    return 0 if passed else 1


def types_http_options():
    from google.genai import types
    return types.HttpOptions(timeout=60000, retry_options=types.HttpRetryOptions(attempts=1))


if __name__ == "__main__":
    raise SystemExit(main())
