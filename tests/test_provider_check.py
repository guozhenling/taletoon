"""The connection check names what works, what does not, and how to fix it."""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from taletoon import provider_check
from taletoon.provider_check import FAIL, OK, WARN, check_providers, preflight


@pytest.fixture
def configured(monkeypatch):
    values = {
        "LLM_BASE_URL": "https://gw.test/v1/chat/completions",
        "LLM_MODEL": "text-model",
        "LLM_API_KEY": "k-text",
        "IMAGE_BASE_URL": "https://gw.test",
        "IMAGE_MODEL": "image-model",
        "IMAGE_API_KEY": "k-image",
        "IMAGE_CANVAS_SIZE": "1920x1080",
        "TTS_PROVIDER": "openai_compatible",
        "TTS_BASE_URL": "https://gw.test",
        "TTS_MODEL": "tts-model",
        "TTS_API_KEY": "k-tts",
        "MULTIMODAL_ENABLED": "true",
        "MULTIMODAL_BASE_URL": "https://gw.test/v1",
        "MULTIMODAL_MODEL": "vision-model",
        "MULTIMODAL_API_KEY": "k-vision",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(provider_check.shutil, "which", lambda _name: "/usr/bin/ffmpeg")
    provider_check.clear_cache()
    yield values
    provider_check.clear_cache()


def _gateway(*, text_status=200, image_status=200, image_models=("image-model",), vision_status=200):
    seen: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url), request.headers.get("authorization", "")))
        if request.url.path.endswith("/models"):
            return httpx.Response(image_status, json={"data": [{"id": model} for model in image_models]})
        body = request.read().decode()
        status = vision_status if "vision-model" in body else text_status
        if status != 200:
            return httpx.Response(status, text='{"error": {"code": "model_not_found"}}' if status == 404 else "denied")
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    return httpx.MockTransport(handler), seen


def _ok_tts():
    return SimpleNamespace(audio_bytes=b"RIFF")


def test_a_working_setup_passes_every_check_without_generating_an_image(configured) -> None:
    transport, seen = _gateway()
    results = {item.key: item for item in check_providers(transport=transport, tts_call=_ok_tts)}
    assert {key: item.status for key, item in results.items()} == {
        "text": OK,
        "image": OK,
        "canvas": OK,
        "tts": OK,
        "multimodal": OK,
        "ffmpeg": OK,
    }
    # the image check only lists models; nothing is generated
    assert ("GET", "https://gw.test/v1/models", "Bearer k-image") in seen
    assert not any("images/generations" in url for _method, url, _auth in seen)
    assert ("POST", "https://gw.test/v1/chat/completions", "Bearer k-text") in seen


def test_failures_say_what_is_wrong_and_which_setting_to_fix(configured) -> None:
    transport, _seen = _gateway(text_status=401, vision_status=404, image_models=("other",))
    results = {item.key: item for item in check_providers(transport=transport, tts_call=_ok_tts)}
    assert results["text"].status == FAIL and "LLM_API_KEY" in results["text"].fix
    assert results["multimodal"].status == FAIL and "MULTIMODAL_MODEL" in results["multimodal"].fix
    assert results["multimodal"].required is False
    assert results["image"].status == WARN and "image-model" in results["image"].message


def test_missing_settings_and_tools_are_reported(configured, monkeypatch) -> None:
    monkeypatch.setenv("IMAGE_CANVAS_SIZE", "")
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.setattr(provider_check.shutil, "which", lambda _name: None)

    def broken_tts():
        raise RuntimeError("HTTP 401 from TTS API: invalid key")

    transport, _seen = _gateway()
    results = {item.key: item for item in check_providers(transport=transport, tts_call=broken_tts)}
    assert results["text"].status == FAIL and "LLM_API_KEY" in results["text"].fix
    assert results["canvas"].status == FAIL and "IMAGE_CANVAS_SIZE" in results["canvas"].fix
    assert results["ffmpeg"].status == FAIL
    assert results["tts"].status == FAIL and "TTS_API_KEY" in results["tts"].fix


def test_preflight_blocks_on_required_failures_and_reuses_a_recent_pass(configured, monkeypatch) -> None:
    monkeypatch.setenv("PREFLIGHT_CHECK", "true")
    calls = []

    def passing():
        calls.append("run")
        transport, _seen = _gateway()
        return check_providers(transport=transport, tts_call=_ok_tts)

    assert preflight(passing) == []
    assert preflight(passing) == []
    assert calls == ["run"]  # the second start reuses the recent pass

    monkeypatch.setenv("LLM_MODEL", "another-model")  # a config change is checked again

    def failing():
        calls.append("run")
        transport, _seen = _gateway(text_status=401)
        return check_providers(transport=transport, tts_call=_ok_tts)

    failed = preflight(failing)
    assert [item.key for item in failed] == ["text"]
    assert calls == ["run", "run"]


def test_a_new_production_is_refused_with_the_reasons(configured, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from taletoon.api import fairy_tale_routes
    from taletoon.api.main import create_app

    monkeypatch.setenv("PREFLIGHT_CHECK", "true")
    transport, _seen = _gateway(text_status=401)
    original = check_providers
    monkeypatch.setattr(
        provider_check, "check_providers", lambda **_kwargs: original(transport=transport, tts_call=_ok_tts)
    )
    with pytest.raises(Exception) as refused:
        fairy_tale_routes._require_providers_ready(static_gaps=False)
    assert "文本模型" in str(refused.value.detail) and "LLM_API_KEY" in str(refused.value.detail)

    response = TestClient(create_app()).post("/settings/models/check")
    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is False and body["checks"][0]["key"] == "text"


def test_the_size_check_says_which_size_is_really_requested(configured, monkeypatch) -> None:
    monkeypatch.setenv("IMAGE_MODEL", "gpt-image-2.6-flare")
    transport, _seen = _gateway()
    canvas = {item.key: item for item in check_providers(transport=transport, tts_call=_ok_tts)}["canvas"]
    assert canvas.status == OK and "1920x1080" in canvas.message and "2048x1152" in canvas.message
