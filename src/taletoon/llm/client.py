"""LLM client (OpenAI-compatible /v1/chat/completions over httpx, no SDK).

Project convention: parser-first, minimal deps. We talk to the LLM proxy with
plain httpx instead of pulling in the openai/anthropic SDKs. The configured
proxy (``Settings.llm_base_url``) speaks the OpenAI chat-completions protocol;
The model is configured via ``Settings.llm_model`` (``LLM_MODEL``).

Callers use ``chat()`` for raw text, or the typed helpers (e.g. title paradigms)
that return parsed JSON.
"""

from __future__ import annotations

import json
import logging
import random
import time
from typing import Any

import httpx

from taletoon import usage
from taletoon.config import Settings
from taletoon.provider_errors import classify_http, tag


class LLMError(RuntimeError):
    """Raised when the LLM proxy returns an unusable response."""


logger = logging.getLogger(__name__)

# Gateway hiccups (502/504, rate limits, dropped connections) were the largest single cause of
# failed planning runs. They are retried with exponential backoff; client errors are not.
RETRYABLE_STATUS_CODES = frozenset({408, 425, 429, 500, 502, 503, 504})
MAX_RETRIES = 3
# A read timeout already cost up to ``timeout`` seconds, so it is retried at most once.
MAX_TIMEOUT_RETRIES = 1
_BACKOFF_BASE_SECONDS = 1.0
_BACKOFF_CAP_SECONDS = 30.0
_sleep = time.sleep  # patched in tests


def _retry_delay(attempt: int, response: httpx.Response | None = None) -> float:
    retry_after = response.headers.get("retry-after") if response is not None else None
    if retry_after:
        try:
            return min(_BACKOFF_CAP_SECONDS, max(0.0, float(retry_after)))
        except ValueError:
            pass
    return min(_BACKOFF_CAP_SECONDS, _BACKOFF_BASE_SECONDS * 2 ** (attempt - 1)) * random.uniform(0.8, 1.2)


def _post_with_retries(
    url: str,
    *,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: float,
    max_retries: int,
    transport: httpx.BaseTransport | None,
) -> Any:
    attempt = 0
    timeouts = 0
    while True:
        attempt += 1
        response: httpx.Response | None = None
        try:
            # trust_env=False: do NOT pick up the OS system proxy (on macOS this reads
            # the scutil proxy config, which often points at a local Clash/V2Ray on
            # :7890 that may be down → spurious "Connection refused").
            with httpx.Client(timeout=timeout, follow_redirects=True, trust_env=False, transport=transport) as client:
                response = client.post(url, headers=headers, json=payload)
                response.raise_for_status()
                return response.json()
        except httpx.HTTPStatusError as exc:
            retryable = exc.response.status_code in RETRYABLE_STATUS_CODES
            error: Exception = exc
        except httpx.TimeoutException as exc:
            timeouts += 1
            retryable = timeouts <= MAX_TIMEOUT_RETRIES
            error = exc
        except httpx.TransportError as exc:
            retryable = True
            error = exc
        if not retryable or attempt > max_retries:
            raise error
        delay = _retry_delay(attempt, response)
        logger.warning("LLM request failed (%s); retry %d/%d in %.1fs", error, attempt, max_retries, delay)
        _sleep(delay)


def _settings() -> Settings:
    return Settings()


def chat(
    messages: list[dict[str, str]],
    *,
    model: str | None = None,
    max_tokens: int = 4000,
    temperature: float = 0.3,
    settings: Settings | None = None,
    timeout: float = 120.0,
    max_retries: int = MAX_RETRIES,
    transport: httpx.BaseTransport | None = None,
    json_mode: bool = False,
) -> str:
    """Call the OpenAI-compatible chat endpoint. Returns the assistant text content.

    Transient gateway errors are retried (see ``RETRYABLE_STATUS_CODES``).
    ``json_mode`` asks for ``response_format: json_object``; a gateway that
    rejects the field with HTTP 400 is retried once without it.
    Raises ``LLMError`` on missing key, HTTP failure, or empty content.
    """
    s = settings or _settings()
    if not s.llm_api_key:
        raise LLMError("LLM_API_KEY 未配置，无法调用 LLM。请在 .env 设置 LLM_API_KEY。")

    payload: dict[str, Any] = {
        "model": model or s.llm_model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    headers = {
        "Authorization": f"Bearer {s.llm_api_key}",
        "Content-Type": "application/json",
    }

    try:
        try:
            data = _post_with_retries(
                s.llm_base_url,
                headers=headers,
                payload=payload,
                timeout=timeout,
                max_retries=max_retries,
                transport=transport,
            )
        except httpx.HTTPStatusError as exc:
            if not (json_mode and exc.response.status_code == 400):
                raise
            payload.pop("response_format", None)  # gateway does not support JSON mode
            data = _post_with_retries(
                s.llm_base_url,
                headers=headers,
                payload=payload,
                timeout=timeout,
                max_retries=max_retries,
                transport=transport,
            )
    except httpx.HTTPStatusError as exc:
        kind = classify_http(exc.response.status_code, exc.response.text)
        raise LLMError(tag(f"LLM 请求失败：{exc}", "text", kind)) from exc
    except httpx.TimeoutException as exc:
        raise LLMError(tag(f"LLM 请求失败：{exc}", "text", "timeout")) from exc
    except httpx.HTTPError as exc:
        raise LLMError(tag(f"LLM 请求失败：{exc}", "text", "network")) from exc
    except ValueError as exc:
        raise LLMError(tag(f"LLM 返回非 JSON：{exc}", "text", "bad_response")) from exc

    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError(f"LLM 响应结构异常：{data!r}") from exc
    if (data["choices"][0] or {}).get("finish_reason") == "length":
        raise LLMError(
            tag(
                f"模型输出达到长度上限被截断（max_tokens={max_tokens}）。可以在 .env 调大 LLM_MAX_OUTPUT_TOKENS 后重试。",
                "text",
                "truncated",
            )
        )

    if not content:
        raise LLMError("LLM 返回空内容（请检查 max_tokens 是否充足）")
    usage.record("text", "text_tokens", (data.get("usage") or {}).get("total_tokens") or 0)
    return content


def chat_json(
    messages: list[dict[str, str]],
    *,
    model: str | None = None,
    max_tokens: int = 4000,
    temperature: float = 0.3,
    settings: Settings | None = None,
    timeout: float = 120.0,
    json_mode: bool = False,
) -> Any:
    """Like ``chat`` but parses the response as JSON.

    The model is instructed to return strict JSON. We tolerate surrounding
    markdown code fences and leading prose by extracting the first ``{...}`` or
    ``[...]`` block.
    """
    raw = chat(
        messages,
        model=model,
        max_tokens=max_tokens,
        temperature=temperature,
        settings=settings,
        timeout=timeout,
        json_mode=json_mode,
    )
    return _extract_json(raw)


def _extract_json(text: str) -> Any:
    """Extract the first JSON object/array from a free-form LLM response."""
    if not text:
        raise LLMError("空响应，无法解析 JSON")
    # Strip markdown fences if present
    fenced = text.split("```")
    candidate = fenced[1] if len(fenced) >= 3 and fenced[1].lstrip().startswith(("json", "{", "[")) else text

    # Try direct parse first
    try:
        return json.loads(candidate.strip())
    except json.JSONDecodeError:
        pass
    # Fallback: find the first balanced {...} or [...]
    for opener, closer in (("{", "}"), ("[", "]")):
        start = candidate.find(opener)
        if start == -1:
            continue
        depth = 0
        in_str = False
        escape = False
        for i, ch in enumerate(candidate[start:], start):
            if escape:
                escape = False
                continue
            if ch == "\\":
                escape = True
                continue
            if ch == '"':
                in_str = not in_str
                continue
            if in_str:
                continue
            if ch == opener:
                depth += 1
            elif ch == closer:
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(candidate[start : i + 1])
                    except json.JSONDecodeError:
                        break
        else:
            if opener == "{" and (candidate.find("[") == -1 or candidate.find("[") > start):
                # The answer is an object that never closes: it was cut off.
                # Do not hand back an inner array as if it were the whole answer.
                raise LLMError(
                    tag(
                        "模型返回的 JSON 不完整，输出可能被截断。可以在 .env 调大 LLM_MAX_OUTPUT_TOKENS 后重试。",
                        "text",
                        "truncated",
                    )
                )
    raise LLMError(f"响应中未找到可用 JSON，原文前 200 字：{text[:200]!r}")
