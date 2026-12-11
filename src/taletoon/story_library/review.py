"""Story review: prompts, long-text chunking and normalisation of model output.

The review turns a story's source text into the facts production builds on:
ordered beats, the cast, the ending and content risks. Lessons from earlier
runs shaped it:

- A whole collection could reach the model (550k characters) and time out, so
  long texts are now read in chunks (map) and the notes merged (reduce).
- One call was asked for eleven sections, two of which nothing used. The
  schema is now small and focused.
- IDs were whatever the model invented and changed on every run. Beat and
  character IDs are now assigned by the system from order and names.
- Each beat carries a short verbatim quote, and the system checks that the
  quote exists in the source. A beat it cannot find is reported to the
  reviewer.
- Payloads are JSON, not Python reprs.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

REVIEW_PROMPT_VERSION = "story_review_v2"
_CJK = re.compile(r"[㐀-鿿]")
MAX_REVIEW_CHUNKS = 16


def _chunk_budget(text: str) -> int:
    """Characters per chunk: roughly 3k tokens of English or Chinese."""
    cjk_ratio = len(_CJK.findall(text[:5000])) / max(1, min(len(text), 5000))
    return 5_000 if cjk_ratio > 0.3 else 12_000


def split_source(text: str) -> list[str]:
    """Paragraph-aligned chunks, each within the budget."""
    budget = _chunk_budget(text)
    if len(text) <= budget:
        return [text]
    chunks: list[str] = []
    current = ""
    for paragraph in re.split(r"\n\s*\n", text):
        while len(paragraph) > budget:  # a single huge paragraph
            head, paragraph = paragraph[:budget], paragraph[budget:]
            if current:
                chunks.append(current)
                current = ""
            chunks.append(head)
        if current and len(current) + len(paragraph) + 2 > budget:
            chunks.append(current)
            current = paragraph
        else:
            current = f"{current}\n\n{paragraph}" if current else paragraph
    if current:
        chunks.append(current)
    return chunks


def _story_header(item: Any, version: Any) -> dict[str, Any]:
    return {
        "title": item.title_zh,
        "title_en": getattr(item, "title_en", "") or "",
        "story_type": item.story_type,
        "author_or_source": item.author_or_source,
        "summary": version.summary,
    }


def build_chunk_messages(item: Any, version: Any, chunk: str, index: int, count: int) -> list[dict[str, str]]:
    system = (
        "你是故事编辑。阅读故事原文的一个片段，按发生顺序列出这个片段里的情节事件和出场角色。"
        "只依据片段内容，不补充片段之外的情节。每个事件附一句原文引用（逐字复制，不超过 25 个词）。"
        "仅输出严格 JSON 对象。"
    )
    user = json.dumps(
        {
            "story": _story_header(item, version),
            "fragment": {"index": index, "of": count, "text": chunk},
            "output_schema": {
                "events": [{"summary": "一句话事件", "characters": ["名字"], "evidence": "逐字原文引用"}],
                "characters": [{"name": "名字", "aliases": ["别名"], "role": "身份或作用"}],
            },
        },
        ensure_ascii=False,
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def build_review_messages(
    item: Any, version: Any, document_text: str, *, chunk_notes: list[Any] | None = None
) -> list[dict[str, str]]:
    source = version.full_text or document_text or version.summary
    system = (
        "你是儿童故事编辑与来源风险评估助手。只输出严格 JSON，顶层必须返回一个 JSON 对象，不得返回数组；"
        "不得抓取链接或杜撰来源。事实优先级：完整原文 > 简短剧情说明 > 来源链接。"
        "beats 按发生顺序列出 6 到 16 个推动故事的关键情节（不可省略的起因、转折、高潮和结局），"
        "每个 beat 附一句逐字原文引用 evidence（不超过 25 个词）。"
        "characters 列出具名角色，name 用原文中的名字，aliases 写其他称呼（含英文名或中文译名）。"
        "risks 列出对儿童观众需要改编处理的内容（暴力、死亡、恐怖、成人情节等），给出原情节与建议处理方式。"
        "blocking_issues 只写会让故事无法忠实改编的问题（如原文不完整、结局缺失），并标注 blocks_final_script。"
    )
    payload: dict[str, Any] = {"story": _story_header(item, version)}
    if chunk_notes:
        payload["notes_from_source_fragments"] = chunk_notes
        payload["note"] = "原文较长，已分段阅读；以上是按顺序整理的各段事件与角色，请据此整合为完整故事。"
    else:
        payload["source_text"] = source
    payload["output_schema"] = {
        "risk_level": "low|medium|high",
        "risks": [{"issue": "需要处理的内容", "original": "原情节", "suggestion": "建议处理方式"}],
        "beats": [{"summary": "一两句话", "required": True, "characters": ["名字"], "evidence": "逐字原文引用"}],
        "characters": [{"name": "名字", "aliases": ["别名"], "role": "身份", "goal": "目标"}],
        "ending": "故事如何结束",
        "blocking_issues": [{"issue": "问题", "blocks_final_script": True}],
    }
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


# ------------------------------------------------------------- normalisation


def _slug(value: str) -> str:
    return "_".join(re.findall(r"[a-z0-9]+", value.casefold()))


def character_id_for(name: str, aliases: list[str]) -> str:
    """A stable ID from the character's name: an ASCII slug when one exists."""
    for candidate in (name, *aliases):
        slug = _slug(str(candidate))
        if slug:
            return slug[:48]
    return "char_" + hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]


def _as_dict(value: Any, key: str = "summary") -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {key: str(value)}


def coerce_review_output(raw: Any) -> Any:
    """Map the v2 schema onto the persisted review shape; repair common shape slips.

    Older-shaped output (story_map / required_beats) passes through, with
    string items turned into objects.
    """
    if not isinstance(raw, dict):
        return raw
    data = dict(raw)
    for key in ("story_map", "required_beats", "characters", "blocking_issues", "risk_findings"):
        if isinstance(data.get(key), list):
            data[key] = [_as_dict(item, "name" if key == "characters" else "summary") for item in data[key]]
    if "beats" in data and isinstance(data["beats"], list):
        beats = [_as_dict(beat) for beat in data.pop("beats")]
        data["required_beats"] = [
            {
                "beat_id": f"story_beat_{order:02d}",
                "summary": str(beat.get("summary") or ""),
                "required": bool(beat.get("required", True)),
                "order": order,
                "characters": list(beat.get("characters") or []),
                "evidence": str(beat.get("evidence") or ""),
            }
            for order, beat in enumerate(beats, start=1)
        ]
        data["story_map"] = [
            {"beat_id": beat["beat_id"], "summary": beat["summary"], "order": beat["order"]}
            for beat in data["required_beats"]
        ]
        characters = []
        seen: set[str] = set()
        for raw_character in data.get("characters") or []:
            character = _as_dict(raw_character, "name")
            name = str(character.get("name") or "").strip()
            if not name:
                continue
            aliases = [str(alias) for alias in character.get("aliases") or [] if str(alias).strip()]
            character_id = character_id_for(name, aliases)
            if character_id in seen:
                continue
            seen.add(character_id)
            characters.append(
                {
                    "character_id": character_id,
                    "name": name,
                    "aliases": aliases,
                    "role": str(character.get("role") or ""),
                    "goal": str(character.get("goal") or ""),
                }
            )
        data["characters"] = characters
    if "risks" in data and isinstance(data["risks"], list):
        data["risk_findings"] = [_as_dict(risk, "issue") for risk in data.pop("risks")]
    if "ending" in data:
        data.setdefault("completeness_check", {})
        if isinstance(data["completeness_check"], dict):
            data["completeness_check"]["ending"] = str(data.pop("ending") or "")
    data.setdefault("risk_level", "medium")
    return data


def _normalize_for_search(text: str) -> str:
    return " ".join(re.sub(r"[^\w㐀-鿿]+", " ", text.casefold()).split())


def unverified_evidence(beats: list[dict[str, Any]], source_text: str) -> list[dict[str, str]]:
    """Beats whose quoted evidence cannot be found in the source."""
    haystack = _normalize_for_search(source_text)
    missing = []
    for beat in beats:
        quote = _normalize_for_search(str(beat.get("evidence") or ""))
        if not quote:
            continue
        # A long quote may be lightly paraphrased; accept its first eight words.
        probe = " ".join(quote.split()[:8]) if " " in quote else quote[:20]
        if probe and probe not in haystack:
            missing.append(
                {
                    "code": "fidelity.evidence_not_found",
                    "beat_id": str(beat.get("beat_id") or ""),
                    "message": f"无法在原文中找到该情节的引用：{beat.get('evidence')}",
                }
            )
    return missing
