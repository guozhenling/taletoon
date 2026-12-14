"""Contract tests: each provider client against responses shaped like its documented API.

The bodies in ``fixtures/provider_contracts.json`` are written from the public
API references (OpenAI-compatible chat completions and images, Google Cloud
Text-to-Speech). They are not recorded from real calls. They pin down what we
send (URL, auth header, body fields) and how we read success and error shapes,
including the failure kind each error is classified as.
"""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
from types import SimpleNamespace
import urllib.error
import urllib.request

import httpx
import pytest

from taletoon import provider_errors, usage
from taletoon.config import Settings
from taletoon.image_generation import client as image_client
from taletoon.image_generation.client import ImageGenerationError, generate_image_bytes
from taletoon.image_generation.schemas import ImageGenerationInput
from taletoon.llm import client as llm_client
from taletoon.llm.client import LLMError, chat
from taletoon.multimodal.adapters import MimoMultimodalClient
from taletoon.multimodal.client import MultimodalError
from taletoon.multimodal.schemas import MultimodalContentInput
from taletoon.picturebook import tts_client
from taletoon.picturebook.tts_client import TtsGenerationError

FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "provider_contracts.json").read_text())


def _kind(exc: BaseException) -> tuple[str, str] | None:
    return provider_errors.parse(str(exc))


# --- Text model (OpenAI-compatible chat completions) ---------------------------------------------------------------


def _llm_settings() -> Settings:
    return Settings(llm_api_key="sk-test", llm_base_url="https://llm.example/v1/chat/completions", llm_model="gpt-test")


def _transport(*responses: tuple[int, dict], seen: list[httpx.Request] | None = None) -> httpx.MockTransport:
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        status, body = queue.pop(0) if len(queue) > 1 else queue[0]
        return httpx.Response(status, json=body, headers={"retry-after": "0"})

    return httpx.MockTransport(handler)


def test_chat_sends_bearer_auth_and_documented_fields_and_reads_content(monkeypatch) -> None:
    seen: list[httpx.Request] = []
    with usage.collecting() as entries:
        text = chat(
            [{"role": "user", "content": "hi"}],
            settings=_llm_settings(),
            max_tokens=64,
            json_mode=True,
            transport=_transport((200, FIXTURES["chat_ok"]), seen=seen),
        )
    assert text == '{"title": "The Three Pigs"}'
    request = seen[0]
    assert str(request.url) == "https://llm.example/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer sk-test"
    body = json.loads(request.content)
    assert body["model"] == "gpt-test" and body["max_tokens"] == 64
    assert body["response_format"] == {"type": "json_object"}
    assert ("text", "text_tokens", 52) in entries


def test_chat_finish_reason_length_is_reported_as_truncated() -> None:
    with pytest.raises(LLMError) as raised:
        chat([], settings=_llm_settings(), transport=_transport((200, FIXTURES["chat_truncated"])))
    assert _kind(raised.value) == ("text", "truncated")
    assert "LLM_MAX_OUTPUT_TOKENS" in str(raised.value)


def test_chat_retries_429_then_succeeds(monkeypatch) -> None:
    monkeypatch.setattr(llm_client, "_sleep", lambda _s: None)
    seen: list[httpx.Request] = []
    transport = _transport((429, FIXTURES["openai_error_rate_limit"]), (200, FIXTURES["chat_ok"]), seen=seen)
    assert chat([], settings=_llm_settings(), transport=transport)
    assert len(seen) == 2


def test_chat_drops_json_mode_when_the_gateway_rejects_it() -> None:
    seen: list[httpx.Request] = []
    transport = _transport((400, FIXTURES["openai_error_bad_param"]), (200, FIXTURES["chat_ok"]), seen=seen)
    assert chat([], settings=_llm_settings(), json_mode=True, transport=transport)
    assert "response_format" in json.loads(seen[0].content)
    assert "response_format" not in json.loads(seen[1].content)


@pytest.mark.parametrize(
    ("status", "fixture", "kind"),
    [
        (401, "openai_error_auth", "auth"),
        (429, "openai_error_quota", "quota"),
        (404, "openai_error_model", "model"),
        (500, "openai_error_server", "server"),
        (429, "openai_error_rate_limit", "rate_limit"),
    ],
)
def test_chat_errors_are_classified(monkeypatch, status: int, fixture: str, kind: str) -> None:
    monkeypatch.setattr(llm_client, "_sleep", lambda _s: None)
    with pytest.raises(LLMError) as raised:
        chat([], settings=_llm_settings(), max_retries=1, transport=_transport((status, FIXTURES[fixture])))
    assert _kind(raised.value) == ("text", kind)


# --- Multimodal reviewer (OpenAI-compatible chat with images) -------------------------------------------------------


def _review_input() -> MultimodalContentInput:
    return MultimodalContentInput(platform="taletoon", creator_id="c", content_id="page-1", title="Page 1")


def _multimodal(base_url: str, *responses: tuple[int, dict], seen: list[httpx.Request]) -> MimoMultimodalClient:
    return MimoMultimodalClient(
        base_url=base_url,
        api_key="mm-key",
        model="vision-test",
        http_client=httpx.Client(transport=_transport(*responses, seen=seen)),
        retry_delay_scale=0,
    )


def test_multimodal_always_sends_bearer_and_uses_max_tokens_on_gateways() -> None:
    seen: list[httpx.Request] = []
    reviewer = _multimodal("https://gw.example/v1", (401, FIXTURES["openai_error_auth"]), seen=seen)
    with pytest.raises(MultimodalError) as raised:
        reviewer.analyze_content(_review_input())
    assert str(seen[0].url) == "https://gw.example/v1/chat/completions"
    assert seen[0].headers["authorization"] == "Bearer mm-key"
    assert "api-key" not in seen[0].headers
    assert json.loads(seen[0].content)["max_tokens"] == 4096
    assert _kind(raised.value) == ("multimodal", "auth")


def test_multimodal_on_mimo_adds_api_key_header_and_max_completion_tokens() -> None:
    seen: list[httpx.Request] = []
    reviewer = _multimodal("https://api.xiaomimimo.com/v1", (401, FIXTURES["openai_error_auth"]), seen=seen)
    with pytest.raises(MultimodalError):
        reviewer.analyze_content(_review_input())
    assert seen[0].headers["authorization"] == "Bearer mm-key"
    assert seen[0].headers["api-key"] == "mm-key"
    assert json.loads(seen[0].content)["max_completion_tokens"] == 4096


def test_multimodal_retries_429_three_times_then_reports_rate_limit() -> None:
    seen: list[httpx.Request] = []
    reviewer = _multimodal("https://gw.example/v1", (429, FIXTURES["openai_error_rate_limit"]), seen=seen)
    with pytest.raises(MultimodalError) as raised:
        reviewer.analyze_content(_review_input())
    assert len(seen) == 3
    assert _kind(raised.value) == ("multimodal", "rate_limit")


# --- Image model (OpenAI-compatible images/generations) -------------------------------------------------------------


class _FakeResponse(io.BytesIO):
    def __enter__(self):  # noqa: ANN204
        return self

    def __exit__(self, *_exc) -> None:  # noqa: ANN002
        self.close()


def _http_error(url: str, status: int, body: dict) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, status, "error", {}, io.BytesIO(json.dumps(body).encode()))


def test_image_generation_sends_bearer_json_and_decodes_b64(monkeypatch) -> None:
    monkeypatch.setattr(image_client, "resolve_api_key", lambda: "img-key")
    seen: list[urllib.request.Request] = []

    def fake_urlopen(request, timeout=None):  # noqa: ANN001, ANN202
        seen.append(request)
        return _FakeResponse(json.dumps(FIXTURES["image_ok_b64"]).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    request = ImageGenerationInput(mode="text", prompt="a pig", base_url="https://img.example", model="gpt-image-1")
    assert generate_image_bytes(request) == [b"hello image"]
    sent = seen[0]
    assert sent.full_url.startswith("https://img.example") and sent.full_url.endswith("/images/generations")
    assert sent.get_header("Authorization") == "Bearer img-key"
    body = json.loads(sent.data)
    assert body["model"] == "gpt-image-1" and body["prompt"] == "a pig"


@pytest.mark.parametrize(
    ("status", "fixture", "kind"),
    [
        (401, "openai_error_auth", "auth"),
        (429, "openai_error_rate_limit", "rate_limit"),
        (404, "openai_error_model", "model"),
    ],
)
def test_image_errors_are_classified(monkeypatch, status: int, fixture: str, kind: str) -> None:
    monkeypatch.setattr(image_client, "resolve_api_key", lambda: "img-key")

    def fake_urlopen(request, timeout=None):  # noqa: ANN001, ANN202
        raise _http_error(request.full_url, status, FIXTURES[fixture])

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(ImageGenerationError) as raised:
        generate_image_bytes(ImageGenerationInput(mode="text", prompt="x", base_url="https://img.example"))
    assert _kind(raised.value) == ("image", kind)


# --- Google Cloud Text-to-Speech (text:synthesize) ------------------------------------------------------------------


def _google_config(monkeypatch) -> None:
    config = SimpleNamespace(
        provider="google_cloud_tts", base_url="https://texttospeech.googleapis.com", api_key="g-key", model_name=""
    )
    monkeypatch.setattr(tts_client, "resolve_provider_runtime_config", lambda _kind: config)


def test_google_tts_sends_api_key_header_and_reads_audio_content(monkeypatch) -> None:
    _google_config(monkeypatch)
    seen: list[urllib.request.Request] = []

    def fake_urlopen(request, timeout=None):  # noqa: ANN001, ANN202
        seen.append(request)
        return _FakeResponse(json.dumps(FIXTURES["google_tts_ok"]).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    result = tts_client._call_tts_provider("Hello there.", "en-US-Chirp3-HD-Kore", 1.0)
    assert result.audio_bytes == base64.b64decode(FIXTURES["google_tts_ok"]["audioContent"])
    assert result.mime_type == "audio/wav"
    sent = seen[0]
    assert sent.full_url == "https://texttospeech.googleapis.com/v1/text:synthesize"
    assert sent.get_header("X-goog-api-key") == "g-key"
    assert "key=" not in sent.full_url  # the key travels in a header, not the URL
    body = json.loads(sent.data)
    assert body["voice"] == {"languageCode": "en-US", "name": "en-US-Chirp3-HD-Kore"}
    assert body["audioConfig"]["audioEncoding"] == "LINEAR16"


@pytest.mark.parametrize(
    ("status", "fixture", "kind"),
    [(403, "google_error_auth", "auth"), (429, "google_error_rate_limit", "rate_limit")],
)
def test_google_tts_errors_are_classified(monkeypatch, status: int, fixture: str, kind: str) -> None:
    _google_config(monkeypatch)

    def fake_urlopen(request, timeout=None):  # noqa: ANN001, ANN202
        raise _http_error(request.full_url, status, FIXTURES[fixture])

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(TtsGenerationError) as raised:
        tts_client._call_tts_provider("Hello.", "en-US-Chirp3-HD-Kore", 1.0)
    assert _kind(raised.value) == ("tts", kind)
