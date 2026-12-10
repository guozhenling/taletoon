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
