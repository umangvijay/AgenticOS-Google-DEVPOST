import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from google.genai import types

path = Path(__file__).resolve().parents[2] / "scripts/gcp/verify_vertex_models.py"
spec = importlib.util.spec_from_file_location("vertex_probe", path)
probe_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe_module)


@pytest.mark.asyncio
async def test_probe_preserves_signed_tool_turn_and_checks_real_response():
    content = types.Content(role="model", parts=[types.Part(
        function_call=types.FunctionCall(name="catalog_ping", id="call-1", args={}),
        thought_signature=b"opaque-signature")])
    requests = []
    responses = iter([SimpleNamespace(text="OK"), SimpleNamespace(text='{"ok":true}'),
        SimpleNamespace(candidates=[SimpleNamespace(content=content)]), SimpleNamespace(text="OK")])
    def generate(**kwargs):
        requests.append(kwargs)
        return next(responses)
    result = await probe_module.probe(SimpleNamespace(models=SimpleNamespace(generate_content=generate)), "gemini-4-neon")
    assert result["status"] == "inference_verified"
    assert requests[-1]["contents"][1] is content
    assert requests[-1]["contents"][2].parts[0].function_response.id == "call-1"
    assert all(r["model"] == "gemini-4-neon" for r in requests)
    assert all(r["config"].max_output_tokens == 1024 for r in requests)


@pytest.mark.asyncio
async def test_probe_never_marks_empty_response_as_verified():
    client = SimpleNamespace(models=SimpleNamespace(generate_content=lambda **kwargs: SimpleNamespace(text="")))
    result = await probe_module.probe(client, "gemini-4-hydrogen")
    assert result["status"] == "probe_failed"
    assert result["checks"] == {}
