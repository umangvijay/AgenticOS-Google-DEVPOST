import copy
import importlib.util
from pathlib import Path

import pytest

path = Path(__file__).resolve().parents[2] / "scripts/gcp/prepare_sandtable_release.py"
spec = importlib.util.spec_from_file_location("sandtable_release", path)
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


def fixtures():
    service = {"metadata": {"name": "agentos-api"}, "status": {"traffic": [
        {"revisionName": "old", "percent": 100},
        {"revisionName": "candidate", "tag": "candidate", "url": "https://candidate.example.com"}]}}
    revision = {"metadata": {"name": "candidate", "labels": {"serving.knative.dev/service": "agentos-api"}},
        "spec": {"serviceAccountName": "api@example.com", "containers": [{"image": "image@sha256:abc",
            "env": [{"name": "SECRET", "value": "never-persist-this"}, {"name": "GEMINI_MODEL", "value": "gemini-3.8-flash"}]}]},
        "status": {"conditions": [{"type": "Ready", "status": "True"}]}}
    return service, revision


def test_release_preserves_rollback_and_does_not_persist_secrets():
    service, revision = fixtures()
    original = copy.deepcopy((service, revision))
    result = release.inspect_service(service, revision, "candidate")
    assert result["rollback_targets"] == "old=100"
    assert "never-persist-this" not in str(result)
    assert (service, revision) == original
    assert result["ready"] is True


def test_release_rejects_wrong_revision_owner_and_unresolved_traffic():
    service, revision = fixtures()
    revision["metadata"]["labels"]["serving.knative.dev/service"] = "wrong-service"
    with pytest.raises(ValueError):
        release.inspect_service(service, revision, "candidate")
    service["status"]["traffic"] = [{"latestRevision": True, "percent": 100}]
    with pytest.raises(ValueError):
        release.traffic_targets(service)
