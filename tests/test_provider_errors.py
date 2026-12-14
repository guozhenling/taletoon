"""Provider failures are classified where they happen and explained by provider, not by guesswork."""

from __future__ import annotations

import io
import urllib.error

import httpx
import pytest

from taletoon import provider_errors
from taletoon.config import Settings
from taletoon.workbench.issue_catalog import explain_failure


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (401, "", "auth"),
        (403, "", "auth"),
        (402, "", "quota"),
        (429, '{"error": "insufficient_quota"}', "quota"),
        (429, "slow down", "rate_limit"),
        (404, "", "model"),
        (400, '{"error": {"code": "model_not_found"}}', "model"),
        (503, "", "server"),
        (400, "bad field", "request"),
    ],
)
def test_http_statuses_map_to_kinds(status, body, kind) -> None:
    assert provider_errors.classify_http(status, body) == kind


def test_tags_round_trip_and_never_stack() -> None:
    message = provider_errors.tag(provider_errors.tag("HTTP 401 from TTS API: no", "tts", "auth"), "tts", "auth")
    assert message.endswith("[[tts:auth]]") and message.count("[[") == 1
    assert provider_errors.parse(f"完整故事规划失败: {message}") == ("tts", "auth")
    assert provider_errors.strip(message) == "HTTP 401 from TTS API: no"


def test_text_client_tags_auth_timeout_and_truncation() -> None:
    from taletoon.llm import client

    settings = Settings(llm_api_key="k", llm_base_url="https://gw.test/v1/chat/completions")

    def run(handler):
        with pytest.raises(client.LLMError) as error:
            client.chat(
                [{"role": "user", "content": "x"}],
                settings=settings,
                transport=httpx.MockTransport(handler),
                max_retries=0,
            )
        return provider_errors.parse(str(error.value))

    assert run(lambda _r: httpx.Response(401, text="bad key")) == ("text", "auth")
    assert run(lambda _r: httpx.Response(404, text="model_not_found")) == ("text", "model")
    assert run(
        lambda _r: httpx.Response(200, json={"choices": [{"message": {"content": "{"}, "finish_reason": "length"}]})
    ) == ("text", "truncated")

    def timeout(request):
        raise httpx.ReadTimeout("slow", request=request)

    assert run(timeout) == ("text", "timeout")


def test_image_and_tts_clients_tag_their_http_failures(monkeypatch) -> None:
    from taletoon.image_generation import client as image_client
    from taletoon.image_generation.schemas import ImageGenerationInput, ImageGenerationMode
    from taletoon.picturebook import tts_client

    def refuse(*_args, **_kwargs):
        raise urllib.error.HTTPError("https://gw.test", 401, "Unauthorized", {}, io.BytesIO(b'{"error": "bad key"}'))

    monkeypatch.setattr(image_client.urllib.request, "urlopen", refuse)
    monkeypatch.setenv("IMAGE_API_KEY", "k")
    request = ImageGenerationInput(
        mode=ImageGenerationMode.TEXT, prompt="a pig", base_url="https://gw.test", model="m", size="1024x1024"
    )
    with pytest.raises(image_client.ImageGenerationError) as image_error:
        image_client.generate_image_bytes(request)
    assert provider_errors.parse(str(image_error.value)) == ("image", "auth")

    monkeypatch.setattr(tts_client.urllib.request, "urlopen", refuse)
    monkeypatch.setenv("TTS_API_KEY", "k")
    monkeypatch.setenv("TTS_PROVIDER", "openai_compatible")
    monkeypatch.setenv("TTS_BASE_URL", "https://gw.test")
    with pytest.raises(tts_client.TtsGenerationError) as tts_error:
        tts_client._default_tts_provider("Hello.", "alloy", 1.0)
    assert provider_errors.parse(str(tts_error.value)) == ("tts", "auth")


def test_multimodal_client_tags_refusals() -> None:
    from taletoon.multimodal.adapters import MimoMultimodalClient
    from taletoon.multimodal.client import MultimodalError
    from taletoon.multimodal.schemas import MultimodalContentInput

    client = MimoMultimodalClient(
        base_url="https://gw.test/v1",
        api_key="k",
        model="vision",
        http_client=httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(403, text="denied"))),
        retry_delay_scale=0,
    )
    with pytest.raises(MultimodalError) as error:
        client.analyze_content(MultimodalContentInput(platform="x", creator_id="c", content_id="i"))
    assert provider_errors.parse(str(error.value)) == ("multimodal", "auth")


def test_the_catalog_names_the_provider_from_the_tag_not_from_words() -> None:
    # A multimodal refusal on an image step used to be blamed on whatever word appeared first.
    issue = explain_failure(
        "Multimodal provider returned 401: Invalid API Key [[multimodal:auth]]", node_type="comic_page_image"
    )
    assert issue.code == "model_auth" and "MULTIMODAL_API_KEY" in " ".join(issue.steps)
    # the message mentions images, the tag says narration
    issue = explain_failure("HTTP 429 from image-like gateway [[tts:rate_limit]]", node_type="tts_segment")
    assert issue.code == "model_rate_limit" and issue.title == "配音模型暂时限流"
    issue = explain_failure("payment required [[image:quota]]", node_type="comic_page_image")
    assert issue.code == "model_quota" and issue.title == "图片模型额度不足"
    issue = explain_failure("LLM 请求失败：boom [[text:model]]", node_type="story_plan")
    assert issue.code == "model_unavailable_name" and "LLM_MODEL" in " ".join(issue.steps)
    # untagged messages still fall back to the old rules
    assert explain_failure("Could not reach image API", node_type="comic_page_image").code == "network"


def test_a_per_minute_429_is_a_rate_limit_even_when_it_says_quota() -> None:
    from taletoon.provider_errors import classify_http

    body = "Quota exceeded for quota metric 'Requests' and limit 'Requests per minute'"
    assert classify_http(429, body) == "rate_limit"
    assert classify_http(429, '{"error": {"code": "insufficient_quota"}}') == "quota"
