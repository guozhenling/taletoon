"""A story-specific opening line for the channel intro.

The old intro put "Long ago, in a faraway land" (很久以前，在遥远的国度里) in
front of the synopsis's first sentence for every story. That retold the first
plot event, clashed with stories set in a named place (Baghdad, Ithaca), and in
Chinese usually collapsed to "一个奇妙的故事即将开始" because the synopsis is
English. This module asks the text model once per adaptation for a short hook
in both languages: who, where, and the question that makes a child want to
keep watching, without giving away the ending. The result is cached on the
adaptation, so retries and re-renders reuse the same words.
"""

from __future__ import annotations

from collections.abc import Callable
import hashlib
import re
from typing import Any

INTRO_PROMPT_VERSION = "story_intro_v1"
CACHE_KEY = "intro"
MAX_HOOK_EN_WORDS = 32
MAX_HOOK_ZH_CHARS = 48
MAX_TITLE_EN_WORDS = 10

BANNED_OPENINGS = (
    "once upon a time",
    "long ago",
    "long, long ago",
    "long long ago",
    "faraway",
    "far away",
    "far-away",
    "很久很久以前",
    "很久以前",
    "遥远的国度",
    "从前",
)

_CJK = re.compile(r"[㐀-鿿]")


def _contains_banned(text: str) -> bool:
    lowered = text.lower()
    return any(phrase in lowered for phrase in BANNED_OPENINGS)


def _fingerprint(title: str, synopsis: str) -> str:
    return hashlib.sha256(f"{INTRO_PROMPT_VERSION}|{title}|{synopsis}".encode()).hexdigest()[:16]


def build_intro_prompt(*, title_zh: str, title_en: str, synopsis: str, age_range: str) -> list[dict[str, str]]:
    system = (
        "You write the one-line spoken opening of a children's story video, read right after the channel greeting "
        "and the story title. It must make a young child curious in a few seconds. Output strict JSON only."
    )
    user = (
        f"Story title (Chinese): {title_zh}\n"
        f"Story title (English, may be an old book title): {title_en}\n"
        f"Audience age: {age_range}\n"
        f"Synopsis:\n{synopsis}\n\n"
        "Write:\n"
        "- title_en: a short, natural English title a child would understand (at most 8 words). Keep the hero's "
        "name. Fix old spellings or typos in the book title.\n"
        f"- hook_en: ONE spoken English sentence, at most {MAX_HOOK_EN_WORDS - 4} words.\n"
        f"- hook_zh: the same hook in natural spoken Chinese, at most {MAX_HOOK_ZH_CHARS - 8} characters.\n"
        "The hook names the hero and the real setting when the story has one (a city, an island, a forest), "
        "and sets up the story's central problem or question, for example a promise, a secret, a danger or a "
        "mystery. It must not reveal how the story ends or how the problem is solved. "
        "Do not start with or use: once upon a time, long ago, far away, faraway, 很久很久以前, 很久以前, 从前, "
        "遥远的国度. Do not retell the first scene; do not repeat the title or the channel greeting.\n"
        'JSON schema: {"title_en": str, "hook_en": str, "hook_zh": str}'
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def clean_intro(raw: Any) -> dict[str, str]:
    """Keep only the usable parts of a model's answer; anything off-brief is dropped."""
    if not isinstance(raw, dict):
        return {}
    intro: dict[str, str] = {}
    title_en = " ".join(str(raw.get("title_en") or "").split()).strip(" .")
    if title_en and not _CJK.search(title_en) and len(title_en.split()) <= MAX_TITLE_EN_WORDS:
        intro["title_en"] = title_en
    hook_en = " ".join(str(raw.get("hook_en") or "").split())
    if (
        hook_en
        and not _CJK.search(hook_en)
        and not _contains_banned(hook_en)
        and len(hook_en.split()) <= MAX_HOOK_EN_WORDS
    ):
        intro["hook_en"] = hook_en
    hook_zh = "".join(str(raw.get("hook_zh") or "").split())
    if hook_zh and _CJK.search(hook_zh) and not _contains_banned(hook_zh) and len(hook_zh) <= MAX_HOOK_ZH_CHARS:
        intro["hook_zh"] = hook_zh
    return intro


def ensure_story_intro(
    snapshot: dict[str, Any] | None,
    *,
    title_zh: str,
    title_en: str,
    synopsis: str,
    age_range: str,
    chat: Callable[..., Any] | None,
) -> tuple[dict[str, str], dict[str, Any] | None]:
    """Return ``(intro, updated_snapshot)``.

    ``updated_snapshot`` is the adaptation snapshot with the new intro cached in
    it, or None when nothing changed. Without a synopsis, a model, or a usable
    answer the intro is empty and the caller falls back to the plain template.
    """
    synopsis = " ".join(str(synopsis or "").split())
    if not synopsis:
        return {}, None
    fingerprint = _fingerprint(title_zh, synopsis)
    cached = dict((snapshot or {}).get(CACHE_KEY) or {})
    if cached.get("fingerprint") == fingerprint:
        return clean_intro(cached), None
    if chat is None:
        return {}, None
    try:
        intro = clean_intro(
            chat(
                build_intro_prompt(title_zh=title_zh, title_en=title_en, synopsis=synopsis[:4000], age_range=age_range)
            )
        )
    except Exception:  # an opening line is never worth failing the production
        return {}, None
    if not intro:
        return {}, None
    updated = {
        **dict(snapshot or {}),
        CACHE_KEY: {**intro, "fingerprint": fingerprint, "prompt_version": INTRO_PROMPT_VERSION},
    }
    return intro, updated


__all__ = [
    "BANNED_OPENINGS",
    "INTRO_PROMPT_VERSION",
    "build_intro_prompt",
    "clean_intro",
    "ensure_story_intro",
]
