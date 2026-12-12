"""Tests for the real MiMo multimodal adapter.

These use httpx.MockTransport, never the live provider. The goal is to lock the
wire shape from MiMo docs: OpenAI-compatible /chat/completions, ``api-key``
header, and multimodal content parts (image_url / video_url / input_audio).
"""

from __future__ import annotations

import json

import httpx

from taletoon.multimodal.adapters import MimoMultimodalClient
from taletoon.multimodal.client import MultimodalError
from taletoon.multimodal.schemas import MultimodalContentInput


def test_mimo_adapter_posts_multimodal_parts_and_parses_json_result() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "cover_style": {"composition": "大字封面"},
                                    "video_structure": {"opening_3s": "先给结论"},
                                    "audio_style": {"tempo": "fast"},
                                    "shot_storyboard": {"summary": "口播分镜"},
                                    "creative_patterns": {"replicable_template": "痛点 -> 方法"},
                                    "generation_assets": {
                                        "shot_storyboard": [
                                            {
                                                "shot_no": 1,
                                                "time_range": "0-3s",
                                                "visual_prompt": "Talking head with hook text",
                                                "camera_prompt": "Static push-in",
                                                "action_prompt": "State the pain point",
                                                "subtitle": "为什么越努力越焦虑？",
                                                "purpose": "Hook",
                                            }
                                        ],
                                        "character_prompt": "Original workplace presenter, not a real person.",
                                        "bgm_prompt": "Light lofi pop, 95-110 BPM.",
                                        "voice_prompt": "Warm Mandarin narration.",
                                        "cover_prompt": "Minimal cover with bold Chinese hook.",
                                        "video_generation_prompt": "Create a vertical explainer video.",
                                        "negative_prompt": "No copied face, voice, watermark, room, outfit, or exact shot sequence.",
                                        "adaptation_notes": ["Adapt examples to the new account niche."],
                                    },
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ],
            },
        )

    client = MimoMultimodalClient(
        base_url="https://api.xiaomimimo.com/v1",
        api_key="secret",
        model="mimo-v2.5",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    result = client.analyze_content(
        MultimodalContentInput(
            platform="xiaohongshu",
            creator_id="creator-1",
            content_id="note-1",
            title="强开头案例",
            description="一条职场成长视频",
            cover_url="https://example.com/cover.jpg",
            video_url="https://example.com/video.mp4",
            audio_url="https://example.com/audio.mp3",
            modalities=["image", "video", "audio"],
        )
    )

    assert captured["url"] == "https://api.xiaomimimo.com/v1/chat/completions"
    assert captured["headers"]["api-key"] == "secret"
    assert captured["headers"]["authorization"] == "Bearer secret"
    body = captured["body"]
    assert body["max_completion_tokens"] == 4096
    parts = body["messages"][1]["content"]
    assert body["model"] == "mimo-v2.5"
    assert parts[0]["type"] == "image_url"
    assert parts[1]["type"] == "video_url"
    assert parts[1]["fps"] == 2
    assert parts[2]["type"] == "input_audio"
    assert parts[-1]["type"] == "text"
    assert result.cover_style["composition"] == "大字封面"
    assert result.generation_assets is not None
    assert result.generation_assets.negative_prompt.startswith("No copied face")


def test_mimo_adapter_raises_multimodal_error_on_provider_error() -> None:
    client = MimoMultimodalClient(
        base_url="https://api.xiaomimimo.com/v1/chat/completions",
        api_key="secret",
        model="mimo-v2.5",
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda _request: httpx.Response(401, json={"error": "bad key"}))
        ),
    )

    try:
        client.analyze_content(MultimodalContentInput(platform="x", creator_id="c", content_id="i"))
    except MultimodalError as exc:
        assert "401" in str(exc)
    else:  # pragma: no cover - makes the assertion message clearer if it fails.
        raise AssertionError("expected MultimodalError")


def test_mimo_adapter_retries_text_only_when_provider_cannot_download_media() -> None:
    requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(
                400,
                json={"error": {"message": "Param Incorrect", "param": "failed to download url data: https://x"}},
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "cover_style": {"media_unavailable": True},
                                    "video_structure": {"media_unavailable": True, "source": "text_only_fallback"},
                                    "audio_style": {},
                                    "shot_storyboard": {},
                                    "creative_patterns": {"replicable_template": "标题痛点 -> 方法"},
                                    "generation_assets": {
                                        "shot_storyboard": [],
                                        "character_prompt": "Original presenter.",
                                        "bgm_prompt": "Light BGM.",
                                        "voice_prompt": "Warm narration.",
                                        "cover_prompt": "Bold text cover.",
                                        "video_generation_prompt": "Create an original vertical explainer.",
                                        "negative_prompt": "No copied face, voice, watermark, room, outfit, or exact shot sequence.",
                                        "adaptation_notes": ["Media URL was unavailable; use title evidence only."],
                                    },
                                }
                            )
                        }
                    }
                ]
            },
        )

    client = MimoMultimodalClient(
        base_url="https://api.xiaomimimo.com/v1",
        api_key="secret",
        model="mimo-v2.5",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    result = client.analyze_content(
        MultimodalContentInput(
            platform="douyin",
            creator_id="creator",
            content_id="content",
            title="标题",
            video_url="https://example.com/expired.mp4",
            modalities=["video"],
        )
    )

    assert len(requests) == 2
    first_parts = requests[0]["messages"][1]["content"]
    second_parts = requests[1]["messages"][1]["content"]
    assert any(part["type"] == "video_url" for part in first_parts)
    assert all(part["type"] == "text" for part in second_parts)
    assert result.video_structure["source"] == "text_only_fallback"


def test_mimo_adapter_normalizes_null_generation_asset_prompts() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "cover_style": {"composition": "中心构图"},
                                    "video_structure": {},
                                    "audio_style": {},
                                    "shot_storyboard": {},
                                    "creative_patterns": {},
                                    "generation_assets": {
                                        "shot_storyboard": [],
                                        "character_prompt": "Original presenter.",
                                        "bgm_prompt": None,
                                        "voice_prompt": None,
                                        "cover_prompt": "Bold text cover.",
                                        "video_generation_prompt": "Create an original vertical explainer.",
                                        "negative_prompt": "No copied face, voice, watermark, room, outfit, or exact shot sequence.",
                                        "adaptation_notes": [],
                                    },
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ],
            },
        )

    client = MimoMultimodalClient(
        base_url="https://api.xiaomimimo.com/v1",
        api_key="secret",
        model="mimo-v2.5",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    result = client.analyze_content(
        MultimodalContentInput(platform="douyin", creator_id="creator", content_id="content")
    )

    assert result.generation_assets is not None
    assert result.generation_assets.bgm_prompt == ""
    assert result.generation_assets.voice_prompt == ""


def test_mimo_adapter_retries_once_when_response_is_invalid_json() -> None:
    requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": '{"cover_style": {"composition" "missing colon"}}'}}]},
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "cover_style": {"composition": "中心构图"},
                                    "video_structure": {},
                                    "audio_style": {},
                                    "shot_storyboard": {},
                                    "creative_patterns": {},
                                    "generation_assets": None,
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ],
            },
        )

    client = MimoMultimodalClient(
        base_url="https://api.xiaomimimo.com/v1",
        api_key="secret",
        model="mimo-v2.5",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    result = client.analyze_content(
        MultimodalContentInput(platform="douyin", creator_id="creator", content_id="content")
    )

    assert len(requests) == 2
    retry_text = requests[1]["messages"][1]["content"][-1]["text"]
    assert "上一次响应不是合法 JSON" in retry_text
    assert result.cover_style["composition"] == "中心构图"


def test_other_providers_get_a_bearer_key_and_max_tokens() -> None:
    """A gateway or DeepSeek rejects MiMo's api-key header: send the standard Bearer scheme."""
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content)
        return httpx.Response(401, json={"code": "API_KEY_REQUIRED"})

    client = MimoMultimodalClient(
        base_url="https://gateway.example/v1/chat/completions",
        api_key="sk-test",
        model="deepseek-v4.1-flash",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    try:
        client.analyze_content(
            MultimodalContentInput(
                platform="p",
                creator_id="c",
                content_id="x",
                title="t",
                cover_url="data:image/png;base64,AA",
                modalities=["image"],
            )
        )
    except Exception as exc:  # noqa: BLE001 - the 401 is the point; we inspect the request
        assert "Multimodal provider returned 401" in str(exc)
    assert captured["headers"]["authorization"] == "Bearer sk-test"
    assert "api-key" not in captured["headers"]
    assert captured["body"]["max_tokens"] == 4096 and "max_completion_tokens" not in captured["body"]
    assert "MiMo" not in captured["body"]["messages"][0]["content"]


def test_a_dropped_connection_is_retried_before_failing() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.RemoteProtocolError("Connection reset by peer")
        return httpx.Response(503, text="busy") if calls["n"] == 2 else httpx.Response(401, json={"error": "bad key"})

    client = MimoMultimodalClient(
        base_url="https://gateway.example/v1",
        api_key="sk",
        model="m",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        retry_delay_scale=0,
    )
    try:
        client.analyze_content(MultimodalContentInput(platform="p", creator_id="c", content_id="x", title="t"))
    except Exception as exc:  # noqa: BLE001
        assert "returned 401" in str(exc)
    assert calls["n"] == 3  # drop -> retry, 503 -> retry, 401 -> stop


def test_multimodal_failures_are_classified_for_automatic_retry() -> None:
    from taletoon.multimodal.client import MultimodalError
    from taletoon.workbench.errors import _is_retryable_production_error

    assert _is_retryable_production_error(
        MultimodalError("Multimodal request failed after 3 attempts: Connection reset")
    )
    assert _is_retryable_production_error(MultimodalError("Multimodal provider returned 503: busy"))
    assert not _is_retryable_production_error(MultimodalError("Multimodal provider returned 401: bad key"))


def test_review_sheet_is_small_enough_to_send(tmp_path) -> None:
    from PIL import Image

    from taletoon.picturebook.comic_character_review import _review_sheet

    paths = []
    for index in range(5):
        path = tmp_path / f"{index}.png"
        Image.effect_noise((1920, 1080), 64).convert("RGB").save(path)
        paths.append(path)
    sheet = _review_sheet(str(paths[0]), [{"path": path} for path in paths[1:]])
    image = Image.open(__import__("io").BytesIO(sheet))
    assert image.format == "JPEG" and image.width <= 1024
    assert len(sheet) < 2_500_000
