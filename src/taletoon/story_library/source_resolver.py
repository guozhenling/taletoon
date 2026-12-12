from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from sqlalchemy.orm import Session

from taletoon.picturebook.fairy_tale_catalog import get_fairy_tale_source
from taletoon.picturebook.fairy_tale_models import (
    FairyTaleSource,
    SourceCharacter,
    SourceStoryBeat,
    StorySourceReviewStatus,
)
from taletoon.story_library.fidelity import is_production_eligible
from taletoon.story_library.odyssey_catalog import get_odyssey_chapter
from taletoon.story_library.repositories import get_story, get_version, latest_review
from taletoon.story_library.schemas import StoryLibraryStatus
from taletoon.story_library.series_repositories import list_series_chapters

_ODYSSEY_SNAPSHOT = Path(__file__).parent / "seed_catalog" / "snapshots" / "odyssey-1727.txt"
_ODYSSEY_ROMAN_NUMERALS = (
    "I",
    "II",
    "III",
    "IV",
    "V",
    "VI",
    "VII",
    "VIII",
    "IX",
    "X",
    "XI",
    "XII",
    "XIII",
    "XIV",
    "XV",
    "XVI",
    "XVII",
    "XVIII",
    "XIX",
    "XX",
    "XXI",
    "XXII",
    "XXIII",
    "XXIV",
)
_ODYSSEY_BOOK_NUMBER = {value: index for index, value in enumerate(_ODYSSEY_ROMAN_NUMERALS, start=1)}


def _production_beats(raw_beats: list[dict]) -> list[SourceStoryBeat]:
    """Accept legacy review fields while producing the stable source-beat contract."""
    beats: list[SourceStoryBeat] = []
    for order, raw in enumerate(raw_beats, start=1):
        data = dict(raw) if isinstance(raw, dict) else {"summary": str(raw)}
        beats.append(
            SourceStoryBeat(
                beat_id=data.get("beat_id") or f"story_beat_{order:02d}",
                summary=data.get("summary") or data.get("beat") or data.get("purpose") or "未命名剧情节点",
                required=data.get("required", True),
                must_be_resolved_by=data.get("must_be_resolved_by"),
                order=data.get("order", order),
            )
        )
    return beats


def _production_characters(raw_characters: list[dict]) -> list[SourceCharacter]:
    """Map review character profiles to the fields consumed by storyboard planning."""
    characters: list[SourceCharacter] = []
    for order, raw in enumerate(raw_characters, start=1):
        data = dict(raw) if isinstance(raw, dict) else {"name": str(raw)}
        characters.append(
            SourceCharacter(
                character_id=data.get("character_id") or f"character_{order:02d}",
                name=data.get("name") or f"角色 {order}",
                role=data.get("role") or "角色",
                goal=data.get("goal") or data.get("arc") or data.get("purpose") or "推动故事发展",
                aliases=[str(alias) for alias in (data.get("aliases") or []) if str(alias).strip()],
            )
        )
    return characters


def _odyssey_source_section(
    book_numbers: tuple[int, ...],
    *,
    start_marker: str = "",
    end_marker: str = "",
) -> str:
    """Extract the immutable Project Gutenberg text for the requested Books."""
    text = _ODYSSEY_SNAPSHOT.read_text(encoding="utf-8").replace("\r\n", "\n")
    markers = list(re.finditer(r"(?m)^BOOK ([IVXLCDM]+)\s*$", text))
    sections: dict[int, str] = {}
    for index, marker in enumerate(markers):
        book_no = _ODYSSEY_BOOK_NUMBER.get(marker.group(1))
        if book_no is None:
            continue
        end = markers[index + 1].start() if index + 1 < len(markers) else len(text)
        sections[book_no] = text[marker.end() : end].strip()
    missing = [book_no for book_no in book_numbers if book_no not in sections]
    if missing:
        raise ValueError(f"奥德赛原文快照缺少书卷: {missing}")
    section = "\n\n".join(sections[book_no] for book_no in book_numbers)
    if start_marker:
        start = section.casefold().find(start_marker.casefold())
        if start < 0:
            raise ValueError(f"奥德赛原文快照缺少起始片段: {start_marker}")
        section = section[start:]
    if end_marker:
        end = section.casefold().find(end_marker.casefold())
        if end < 0:
            raise ValueError(f"奥德赛原文快照缺少结束片段: {end_marker}")
        section = section[:end]
    return section


def _odyssey_source_beats(chapter_key: str, section: str) -> list[SourceStoryBeat]:
    """Turn source paragraphs into traceable planning units without inventing plot."""
    paragraphs = [
        re.sub(r"\s+", " ", paragraph).strip()
        for paragraph in re.split(r"\n\s*\n", section)
        if len(paragraph.strip()) >= 120
    ]
    beats: list[SourceStoryBeat] = []
    current: list[str] = []
    current_length = 0
    for paragraph in paragraphs:
        if current and (len(current) >= 2 or current_length + len(paragraph) > 1800):
            order = len(beats) + 1
            beats.append(
                SourceStoryBeat(
                    beat_id=f"{chapter_key}_source_{order:02d}",
                    summary=" ".join(current),
                    required=True,
                    order=order,
                )
            )
            current = []
            current_length = 0
        current.append(paragraph)
        current_length += len(paragraph)
    if current:
        order = len(beats) + 1
        beats.append(
            SourceStoryBeat(
                beat_id=f"{chapter_key}_source_{order:02d}",
                summary=" ".join(current),
                required=True,
                order=order,
            )
        )
    if len(beats) < 3:
        raise ValueError(f"奥德赛章节 {chapter_key} 原文未形成足够剧情单元")
    return beats


def source_fingerprint(source: FairyTaleSource) -> str:
    payload = {
        "source_id": source.source_id,
        "source_version": source.source_version,
        "source_beats": [beat.model_dump() for beat in source.source_beats],
        "source_range": dict(source.story_contract.get("source_range") or {}),
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _merge_seeded_transient_characters(source: FairyTaleSource, source_id: str) -> FairyTaleSource:
    """Keep old seeded DB snapshots compatible with the current approved ledger.

    Seeded story rows are intentionally historical and are not rewritten here.
    Current catalog entries may add a source-approved, non-recurring actor that
    is needed by a scene contract, so merge only those actors into the runtime
    source view. Unknown or recurring identities never enter through this path.
    """
    try:
        catalog_source = get_fairy_tale_source(source_id)
    except ValueError:
        return source
    existing_ids = {character.character_id for character in source.characters}
    additions = [
        character
        for character in catalog_source.characters
        if not character.is_recurring and character.character_id not in existing_ids
    ]
    return source.model_copy(update={"characters": [*source.characters, *additions]}) if additions else source


def resolve_story_library_source(
    session: Session, source_id: str, approved_version_id: str | None = None
) -> FairyTaleSource | None:
    if source_id.startswith("odyssey-"):
        return _resolve_odyssey_chapter_source(session, source_id)
    item = get_story(session, source_id)
    if item is None:
        return None
    if item.status != StoryLibraryStatus.APPROVED.value or not item.is_active or not item.approved_version_id:
        raise ValueError("自建故事未通过审核或已下架，不能用于生产")
    if approved_version_id and approved_version_id != item.approved_version_id:
        raise ValueError("请求的来源版本不是当前已通过版本")
    version = get_version(session, approved_version_id or item.approved_version_id)
    if version is None:
        raise ValueError("自建故事缺少已通过版本")
    review = latest_review(session, version.version_id)
    if review is None:
        raise ValueError("自建故事缺少审核结果")
    fidelity = dict(getattr(review, "fidelity_result_json", {}) or {})
    if not is_production_eligible(
        getattr(version, "source_mode", ""),
        {
            **fidelity,
            "approved": item.status == StoryLibraryStatus.APPROVED.value,
            "source_snapshot_hash": version.source_snapshot_hash,
        },
    ):
        raise ValueError("自建故事未完成忠实来源审核，不能用于生产")
    edition = dict(getattr(version, "edition_metadata_json", {}) or {})
    seeded = item.origin_kind == "seeded_public_domain"
    family = str(edition.get("source_family") or ("原创故事" if item.story_type == "original" else "自建公版故事"))
    edition_name = str(edition.get("source_edition") or ("story-library" if not seeded else "registered-edition"))
    label = str(
        edition.get("default_edition_label")
        or ("原创故事" if item.story_type == "original" else f"{family} · {edition_name}")
    )
    notes = str(edition.get("review_notes") or ("人工确认通过" if not seeded else "已通过故事库审核"))
    policy = str(edition.get("adaptation_policy") or "以审核通过的完整故事与事实节点为准，保留完整因果链。")
    resolved = FairyTaleSource(
        source_id=item.story_id,
        story_key=item.story_id,
        title_zh=item.title_zh,
        title_en=item.title_en,
        source_family=family,
        source_edition=edition_name,
        source_version=version.version_id,
        aliases=list(version.aliases_json or []),
        default_edition_label=label,
        source_url=item.source_url,
        source_attribution=item.author_or_source,
        public_domain_review_status=StorySourceReviewStatus.REVIEWED,
        reviewed_at=review.confirmed_at.isoformat() if review.confirmed_at else None,
        review_notes=notes,
        adaptation_policy=policy,
        source_beats=_production_beats(review.source_beats_json or []),
        characters=_production_characters(review.character_bible_json or []),
        story_contract={
            **dict(getattr(review, "fact_contract_json", {}) or {}),
            "source_type": item.story_type,
            "risk_level": review.risk_level,
            "source_snapshot_hash": version.source_snapshot_hash,
        },
        visual_policy=dict(edition.get("visual_policy") or {}),
        source_text=str(getattr(version, "full_text", "") or ""),
    )
    return _merge_seeded_transient_characters(resolved, item.story_id) if seeded else resolved


def _resolve_odyssey_chapter_source(session: Session, chapter_key: str) -> FairyTaleSource:
    chapter = get_odyssey_chapter(chapter_key)
    root = resolve_story_library_source(session, "odyssey")
    if root is None:
        raise ValueError("奥德赛系列尚未导入故事库")
    persisted = list_series_chapters(session, series_key="odyssey")
    persisted_chapter = next((item for item in persisted if item.chapter_key == chapter_key), None)
    if persisted_chapter is None:
        raise ValueError(f"奥德赛章节未完成审核导入: {chapter_key}")
    character_names = {
        "odysseus": "奥德修斯",
        "penelope": "佩涅洛佩",
        "telemachus": "忒勒马科斯",
        "athena": "雅典娜",
        "aeolus": "风神埃俄罗斯",
        "laestrygonian": "巨人海岸居民",
        "cyclops": "独眼巨人",
        "circe": "喀耳刻",
        "teiresias": "忒瑞西阿斯",
        "sirens": "塞壬",
        "scylla": "斯库拉",
        "helios": "太阳神",
        "calypso": "卡吕普索",
    }
    characters = [
        SourceCharacter(
            character_id=item["character_id"],
            name=character_names.get(item["character_id"], item["character_id"]),
            role="章节角色",
            goal="推动本章因果链",
        )
        for item in persisted_chapter.required_character_forms_json
    ]
    source_range = dict(persisted_chapter.source_range_json or {})
    source_section = _odyssey_source_section(
        chapter.books,
        start_marker=str(source_range.get("source_start_marker") or ""),
        end_marker=str(source_range.get("source_end_marker") or ""),
    )
    source_beats = _odyssey_source_beats(chapter_key, source_section)
    source_range = {
        **source_range,
        "content_hash": hashlib.sha256(source_section.encode("utf-8")).hexdigest(),
        "text_length": len(source_section),
        "source_beat_count": len(source_beats),
    }
    return root.model_copy(
        update={
            "source_id": chapter_key,
            "story_key": chapter_key,
            "title_zh": chapter.title_zh,
            "title_en": chapter.title_en,
            "source_beats": source_beats,
            "characters": characters,
            "story_contract": {
                **root.story_contract,
                "series_key": "odyssey",
                "chapter_key": chapter_key,
                "source_range": source_range,
            },
        }
    )
