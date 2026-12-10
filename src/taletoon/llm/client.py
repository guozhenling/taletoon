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
from typing import Any

import httpx

from taletoon.config import Settings


class LLMError(RuntimeError):
    """Raised when the LLM proxy returns an unusable response."""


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
) -> str:
    """Call the OpenAI-compatible chat endpoint. Returns the assistant text content.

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
    headers = {
        "Authorization": f"Bearer {s.llm_api_key}",
        "Content-Type": "application/json",
    }

    try:
        # trust_env=False: do NOT pick up the OS system proxy (on macOS this reads
        # the scutil proxy config, which often points at a local Clash/V2Ray on
        # :7890 that may be down → spurious "Connection refused"). The LLM proxy
        # endpoint is directly reachable; explicit HTTPS_PROXY env still works via
        # the explicit-client path if ever needed. Matches curl's default behavior.
        with httpx.Client(timeout=timeout, follow_redirects=True, trust_env=False) as client:
            resp = client.post(s.llm_base_url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
    except httpx.HTTPError as exc:
        raise LLMError(f"LLM 请求失败：{exc}") from exc
    except ValueError as exc:
        raise LLMError(f"LLM 返回非 JSON：{exc}") from exc

    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError(f"LLM 响应结构异常：{data!r}") from exc

    if not content:
        raise LLMError("LLM 返回空内容（请检查 max_tokens 是否充足）")
    return content


def chat_json(
    messages: list[dict[str, str]],
    *,
    model: str | None = None,
    max_tokens: int = 4000,
    temperature: float = 0.3,
    settings: Settings | None = None,
    timeout: float = 120.0,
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
    raise LLMError(f"响应中未找到可用 JSON，原文前 200 字：{text[:200]!r}")
