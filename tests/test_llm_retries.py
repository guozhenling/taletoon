"""Transient LLM gateway failures are retried; client errors and exhausted retries are not hidden."""

from __future__ import annotations

import httpx
import pytest

from taletoon.config import Settings
from taletoon.llm import client as llm

OK = {"choices": [{"message": {"content": '{"ok": true}'}}]}


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    delays: list[float] = []
    monkeypatch.setattr(llm, "_sleep", delays.append)
    return delays


def _transport(*responses):
    calls: list[int] = []
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    transport = httpx.MockTransport(handler)
    transport.calls = calls  # type: ignore[attr-defined]
    return transport


def _chat(transport: httpx.MockTransport) -> str:
    settings = Settings(llm_api_key="test-key", llm_base_url="https://llm.example/v1/chat/completions")
    return llm.chat([{"role": "user", "content": "hi"}], settings=settings, transport=transport)


def test_bad_gateway_then_success_is_retried(_no_sleep) -> None:
    transport = _transport(httpx.Response(502), httpx.Response(504), httpx.Response(200, json=OK))

    assert _chat(transport) == '{"ok": true}'
    assert len(transport.calls) == 3
    assert len(_no_sleep) == 2 and _no_sleep[0] < _no_sleep[1]  # exponential backoff


def test_rate_limit_honours_retry_after(_no_sleep) -> None:
    transport = _transport(httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(200, json=OK))

    _chat(transport)
    assert _no_sleep == [7.0]


def test_client_errors_are_not_retried(_no_sleep) -> None:
    transport = _transport(httpx.Response(401), httpx.Response(200, json=OK))

    with pytest.raises(llm.LLMError, match="401"):
        _chat(transport)
    assert len(transport.calls) == 1 and _no_sleep == []


def test_retries_are_bounded_and_the_last_error_surfaces(_no_sleep) -> None:
    transport = _transport(*[httpx.Response(503)] * 5)

    with pytest.raises(llm.LLMError, match="503"):
        _chat(transport)
    assert len(transport.calls) == llm.MAX_RETRIES + 1


def test_read_timeouts_are_retried_only_once(_no_sleep) -> None:
    timeout = httpx.ReadTimeout("The read operation timed out")
    transport = _transport(timeout, timeout, httpx.Response(200, json=OK))

    with pytest.raises(llm.LLMError, match="timed out"):
        _chat(transport)
    assert len(transport.calls) == 2


def test_connection_errors_are_retried(_no_sleep) -> None:
    transport = _transport(httpx.ConnectError("connection reset"), httpx.Response(200, json=OK))

    assert _chat(transport) == '{"ok": true}'
