#!/usr/bin/env python3
"""Read-only Cloud Run release inspection. Never deploys or moves traffic.

Only sanitized settings and fingerprints are persisted, never environment
values containing secrets. Failed reads stay visible; they are not readiness.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import urllib.request


def read_cloud(*args):
    result = subprocess.run(["gcloud", *args, "--format=json"], capture_output=True, text=True, timeout=60)
    if result.returncode:
        raise RuntimeError("Cloud read failed: " + " ".join(args[:3]) + "; check sign-in and IAM")
    return json.loads(result.stdout)


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def ready(resource):
    return any(c.get("type") == "Ready" and str(c.get("status")).lower() == "true"
               for c in resource.get("status", {}).get("conditions", []))


def traffic_targets(service):
    rows = service.get("status", {}).get("traffic", [])
    targets = {r["revisionName"]: r["percent"] for r in rows if r.get("percent", 0) > 0 and r.get("revisionName")}
    if sum(targets.values()) != 100:
        raise ValueError("Cannot prepare rollback without a resolved 100% traffic snapshot")
    return ",".join(f"{rev}={percent}" for rev, percent in sorted(targets.items()))


def inspect_service(service, revision, expected):
    name = service["metadata"]["name"]
    if revision.get("metadata", {}).get("name") != expected:
        raise ValueError("Candidate revision mismatch")
    if revision.get("metadata", {}).get("labels", {}).get("serving.knative.dev/service") != name:
        raise ValueError("Candidate belongs to a different service")
    matching = [r for r in service.get("status", {}).get("traffic", [])
                if r.get("revisionName") == expected and r.get("tag") and r.get("url")]
    spec = revision.get("spec", {})
    containers = spec.get("containers", [])
    env = {e["name"]: e.get("value", "<secret reference>")
           for c in containers for e in c.get("env", [])}
    visible_keys = ("APP_NAME", "APP_ENV", "STORAGE_BACKEND", "MESSAGE_BUS_TRANSPORT",
                    "LLM_PROVIDER", "GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_REGION",
                    "GEMINI_MODEL", "GEMINI_ALLOWED_MODELS", "FRONTEND_BASE_URL", "CORS_ALLOWED_ORIGINS")
    return {"service": name, "candidate_revision": expected, "ready": ready(revision),
            "service_url": service.get("status", {}).get("url"),
            "candidate_urls": [r["url"] for r in matching],
            "traffic": service.get("status", {}).get("traffic", []),
            "rollback_targets": traffic_targets(service),
            "service_account": spec.get("serviceAccountName"),
            "image_digest": revision.get("status", {}).get("imageDigest"),
            "images": [c.get("image") for c in containers],
            "environment_names": sorted(env),
            "configuration": {k: env[k] for k in visible_keys if k in env},
            "revision_spec_sha256": fingerprint(spec),
            "service_spec_sha256": fingerprint(service.get("spec", {}))}


def http_probe(url):
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            return {"status": response.status, "final_url": response.url}
    except Exception as exc:
        return {"status": "failed", "error_type": type(exc).__name__}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--project", default="agentos-devpost")
    p.add_argument("--region", default="us-central1")
    p.add_argument("--frontend-revision", default="agentos-frontend-00005-jor")
    p.add_argument("--api-revision", default="agentos-api-00014-pax")
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    scope = [f"--project={args.project}", f"--region={args.region}"]
    report = {"checked_at": datetime.now(timezone.utc).isoformat(), "project": args.project,
              "region": args.region, "production_changed": False, "services": {}, "errors": [],
              "promotion_ready": False, "required_validation": [
                  "Authenticated frontend-to-candidate-API journey, including CORS, sign-in and streaming",
                  "Background workflow completes under the observed worker revision and service account",
                  "API and worker model probes pass for every enabled model with matching allow-lists",
                  "Immutable image digests match the tested source and Cloud Build checks",
                  "Current production frontend remains compatible with the candidate API during rollout",
                  "Billing is active; storage, queues, secret bindings, worker scaling and IAM reviewed",
                  "Re-read traffic and revision fingerprints immediately before any promotion"]}
    for component, revision_name in (("api", args.api_revision), ("frontend", args.frontend_revision)):
        service_name = "agentos-" + component
        try:
            service = read_cloud("run", "services", "describe", service_name, *scope)
            revision = read_cloud("run", "revisions", "describe", revision_name, *scope)
            item = inspect_service(service, revision, revision_name)
            item["http_checks"] = [http_probe(url + ("/health" if component == "api" else "/"))
                                   for url in item["candidate_urls"]]
            if not item["ready"] or not item["candidate_urls"]:
                report["errors"].append(f"{component}: candidate is not Ready or has no tagged URL")
            report["services"][component] = item
        except Exception as exc:
            report["errors"].append(str(exc))
    try:
        worker = read_cloud("run", "worker-pools", "describe", "agentos-worker", *scope)
        template = worker.get("spec", {}).get("template", {})
        report["worker"] = {"ready": ready(worker), "spec_sha256": fingerprint(worker.get("spec", {})),
                            "service_account": template.get("spec", {}).get("serviceAccountName"),
                            "scaling_annotations": {k: v for k, v in template.get("metadata", {}).get("annotations", {}).items()
                                                    if "scal" in k.lower()},
                            "status": worker.get("status", {})}
    except Exception as exc:
        report["errors"].append(str(exc))
    try:
        billing = read_cloud("billing", "projects", "describe", args.project)
        report["billing_enabled"] = billing.get("billingEnabled", False)
    except Exception as exc:
        report["errors"].append(str(exc))
    # Commands are a reviewable PLAN, not a script or a validation bypass.
    commands = {}
    for component, item in report["services"].items():
        base = ["gcloud", "run", "services", "update-traffic", item["service"], *scope]
        commands[component] = {
            "promote_after_validation": shlex.join(base + [f"--to-revisions={item['candidate_revision']}=100"]),
            "rollback_to_observed_split": shlex.join(base + [f"--to-revisions={item['rollback_targets']}"])}
    report["review_only_commands"] = commands
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(f"Read-only report: {args.output}; promotion remains gated on application validation.")
    return 1 if report["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
