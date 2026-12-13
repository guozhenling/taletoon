from __future__ import annotations

from taletoon.config import Settings
from taletoon.llm import client


def test_chat_passes_configured_read_timeout_to_http_client(monkeypatch) -> None:
    captured: dict[str, object] = {}

    class FakeResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"choices": [{"message": {"content": "{}"}}]}

    class FakeClient:
        def __init__(self, **kwargs) -> None:
            captured.update(kwargs)

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *args) -> None:
            return None

        def post(self, *args, **kwargs) -> FakeResponse:
            return FakeResponse()

    monkeypatch.setattr(client.httpx, "Client", FakeClient)

    result = client.chat(
        [{"role": "user", "content": "test"}],
        settings=Settings(llm_api_key="test-key", llm_base_url="https://example.test/v1/chat/completions"),
        timeout=300,
    )

    assert result == "{}"
    assert captured["timeout"] == 300


def test_fairy_tale_runtime_chat_uses_llm_timeout_setting(monkeypatch) -> None:
    captured: dict[str, object] = {}

    def fake_chat_json(messages, **kwargs):  # noqa: ANN001
        captured.update(kwargs)
        return {}

    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "360")
    monkeypatch.setattr(client, "chat_json", fake_chat_json)

    from taletoon.api.fairy_tale_routes import _runtime_chat_json

    _runtime_chat_json([])

    assert captured["timeout"] == 360.0


def test_autonomous_fairy_tale_runtime_chat_uses_llm_timeout_setting(monkeypatch) -> None:
    captured: dict[str, object] = {}

    def fake_chat_json(messages, **kwargs):  # noqa: ANN001
        captured.update(kwargs)
        return {}

    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "360")
    monkeypatch.setattr(client, "chat_json", fake_chat_json)

    from taletoon.picturebook.fairy_tale_service import _runtime_chat_json

    _runtime_chat_json([])

    assert captured["timeout"] == 360.0


def test_planning_calls_get_a_configurable_output_cap(monkeypatch) -> None:
    from taletoon.api.fairy_tale_routes import _runtime_chat_json as route_chat
    from taletoon.picturebook.fairy_tale_service import _runtime_chat_json as service_chat

    seen: list[int] = []
    monkeypatch.setattr(client, "chat_json", lambda messages, **kwargs: seen.append(kwargs["max_tokens"]) or {})
    route_chat([])
    service_chat([])
    monkeypatch.setenv("LLM_MAX_OUTPUT_TOKENS", "9000")
    route_chat([])
    service_chat([])
    assert seen == [16000, 16000, 9000, 9000]


def test_output_cut_off_at_the_length_limit_is_reported_plainly(monkeypatch) -> None:
    import httpx
    import pytest

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"choices": [{"message": {"content": '{"story_map": [{"a": 1}'}, "finish_reason": "length"}]}
        )

    with pytest.raises(client.LLMError, match="LLM_MAX_OUTPUT_TOKENS"):
        client.chat(
            [{"role": "user", "content": "x"}],
            settings=Settings(llm_api_key="k", llm_base_url="https://example.test/v1/chat/completions"),
            transport=httpx.MockTransport(handler),
        )


def test_a_truncated_object_is_not_mistaken_for_an_inner_array() -> None:
    import pytest

    cut = '{"full_synopsis": "x", "story_map": [{"beat_id": "b1", "key_details": [{"role": "setup"}]}, {"beat_id": "b2'
    with pytest.raises(client.LLMError, match="不完整"):
        client._extract_json(cut)
    assert client._extract_json('Here you go: {"a": [1]} thanks') == {"a": [1]}
    assert client._extract_json("[1, 2]") == [1, 2]


def test_truncation_is_explained_in_plain_words() -> None:
    from taletoon.workbench.issue_catalog import explain_failure

    issue = explain_failure(
        "完整故事规划失败，未创建可生产的降级计划: 模型输出达到长度上限被截断（max_tokens=16000）。可以在 .env 调大 LLM_MAX_OUTPUT_TOKENS 后重试。",
        node_type="story_plan",
    )
    assert issue.code == "model_output_truncated"
