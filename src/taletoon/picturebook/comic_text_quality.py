"""Quality gates for bilingual fairy-tale comic text tracks."""

from __future__ import annotations

import re

_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_ASCII_LETTER_RE = re.compile(r"[A-Za-z]")
_MERGED_WORD_RE = re.compile(r"\b(?:morewondrous|evenmore)\b", re.IGNORECASE)


def contains_cjk(text: str) -> bool:
    return bool(_CJK_RE.search(text or ""))


def validate_english_track(text: str, *, field_name: str = "英文字幕或配音文本") -> str:
    cleaned = (text or "").strip()
    if not cleaned:
        raise ValueError(f"{field_name}不能为空")
    if contains_cjk(cleaned):
        raise ValueError(f"{field_name}包含中文，不能用于英文字幕或配音")
    if _MERGED_WORD_RE.search(cleaned):
        raise ValueError(f"{field_name}包含疑似拼接单词，不能用于生产")
    return cleaned


def validate_chinese_track(text: str, *, field_name: str = "中文字幕") -> str:
    cleaned = (text or "").strip()
    if not cleaned:
        raise ValueError(f"{field_name}不能为空")
    if not contains_cjk(cleaned):
        raise ValueError(f"{field_name}缺少中文释义")
    if _ASCII_LETTER_RE.search(cleaned):
        raise ValueError(f"{field_name}包含英文字母，不能用于中文交付")
    return cleaned
