"""Provider failures, classified where they happen.

Each provider client (text, image, narration, multimodal) ends its error
message with a tag such as ``[[image:auth]]``. Errors are stored as text on the
failed step, so the tag survives the trip to the production page, where
``workbench.issue_catalog`` reads it first: it knows exactly which provider
failed and how, instead of guessing from words in the message. The tag goes
at the end so existing message checks keep working.
"""

from __future__ import annotations

import re

PROVIDERS = ("text", "image", "tts", "multimodal")
KINDS = ("auth", "quota", "rate_limit", "model", "truncated", "timeout", "network", "server", "bad_response", "request")

_TAG = re.compile(r"\s*\[\[(text|image|tts|multimodal):([a-z_]+)\]\]")

# Which .env key belongs to each provider, for the fix steps.
ENV_KEY = {"text": "LLM_API_KEY", "image": "IMAGE_API_KEY", "tts": "TTS_API_KEY", "multimodal": "MULTIMODAL_API_KEY"}
ENV_PREFIX = {"text": "LLM", "image": "IMAGE", "tts": "TTS", "multimodal": "MULTIMODAL"}


def classify_http(status: int, body: str = "") -> str:
    """The kind of failure an HTTP status (and its body) means."""
    lowered = body.lower()
    if status in {401, 403}:
        return "auth"
    # Per-minute limits come back as 429 and often say "quota" (Google:
    # "Quota exceeded for quota metric ... per minute"): that is a rate limit,
    # not an empty account.
    if status == 429 and any(
        word in lowered for word in ("per minute", "per second", "rate limit", "rate_limit", "too many requests")
    ):
        return "rate_limit"
    if status == 402 or any(word in lowered for word in ("insufficient_quota", "quota", "balance", "额度")):
        return "quota"
    if status == 429:
        return "rate_limit"
    if status == 404 or any(
        word in lowered for word in ("model_not_found", "not available for this group", "does not exist")
    ):
        return "model"
    if status >= 500:
        return "server"
    return "request"


def tag(message: str, provider: str, kind: str) -> str:
    """``message`` with its provider tag appended (replacing any earlier tag)."""
    return f"{strip(message)} [[{provider}:{kind}]]"


def parse(text: str | None) -> tuple[str, str] | None:
    match = _TAG.search(str(text or ""))
    return (match.group(1), match.group(2)) if match else None


def strip(text: str | None) -> str:
    return _TAG.sub("", str(text or "")).strip()


__all__ = ["ENV_KEY", "ENV_PREFIX", "KINDS", "PROVIDERS", "classify_http", "parse", "strip", "tag"]
