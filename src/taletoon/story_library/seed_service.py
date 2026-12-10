"""Idempotent compatibility seeding for the legacy fairy-tale catalog."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from taletoon.db.models import StoryLibraryItem, StoryLibraryReview, StoryLibraryVersion
from taletoon.picturebook.fairy_tale_catalog import list_fairy_tale_sources
from taletoon.picturebook.fairy_tale_models import FairyTaleSource
from taletoon.story_library.odyssey_catalog import ODYSSEY_CHAPTERS
from taletoon.story_library.series_repositories import create_series, create_series_chapter

MANIFEST_VERSION = "legacy-catalog-v1"
PUBLIC_MANIFEST_VERSION = "public-domain-v1"
ODYSSEY_MANIFEST_VERSION = "odyssey-series-v1"
SEED_ROOT = Path(__file__).parent / "seed_catalog"


def _snapshot(source: FairyTaleSource) -> dict[str, Any]:
    return {
        "source_id": source.source_id,
        "source_family": source.source_family,
        "source_edition": source.source_edition,
        "source_version": source.source_version,
        "default_edition_label": source.default_edition_label,
        "source_url": source.source_url,
        "source_attribution": source.source_attribution,
        "review_notes": source.review_notes,
        "adaptation_policy": source.adaptation_policy,
        "forbidden_reference_notes": list(source.forbidden_reference_notes),
        "source_beats": [beat.model_dump() for beat in source.source_beats],
        "characters": [character.model_dump() for character in source.characters],
        "story_contract": dict(source.story_contract),
        "visual_policy": dict(source.visual_policy),
    }


def _snapshot_hash(snapshot: dict[str, Any]) -> str:
    encoded = json.dumps(snapshot, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _seed_ids(source_id: str) -> tuple[str, str]:
    return f"slv_seed_{source_id}", f"slr_seed_{source_id}"


def _load_public_manifest() -> dict[str, Any]:
    return json.loads((SEED_ROOT / "manifest.json").read_text(encoding="utf-8"))


def _extract_story(text: str, marker: str, next_marker: str | None = None) -> str:
    normalized = text.replace("\r\n", "\n")
    start = normalized.casefold().find(f"\n{marker.casefold()}\n")
    if start < 0:
        start = normalized.casefold().find(marker.casefold())
    if start < 0:
        raise ValueError(f"来源快照缺少故事标题: {marker}")
    body_start = normalized.find("\n", start + 1) + 1
    body_end = len(normalized)
    if next_marker:
        next_pos = normalized.casefold().find(f"\n{next_marker.casefold()}\n", body_start)
        if next_pos >= 0:
            body_end = next_pos
    else:
        end_pos = normalized.find("\n*** END OF THE PROJECT GUTENBERG EBOOK", body_start)
        if end_pos >= 0:
            body_end = end_pos
    section = normalized[body_start:body_end].strip()
    if len(section) < 200:
        raise ValueError(f"来源章节过短或边界错误: {marker}")
    return section


def _persist_public_story(
    session: Session, *, collection: dict[str, Any], story: list[str], text: str, next_marker: str | None
) -> bool:
    story_id, title_zh, title_en = story
    if session.query(StoryLibraryItem).filter_by(story_id=story_id).one_or_none() is not None:
        return False
    section = _extract_story(text, title_en, next_marker)
    section_hash = hashlib.sha256(section.encode()).hexdigest()
    version_id, review_id = _seed_ids(story_id)
    source_metadata = {
        "origin_kind": "seeded_public_domain",
        "manifest_version": PUBLIC_MANIFEST_VERSION,
        "source_family": collection["source_family"],
        "source_edition": collection["source_edition"],
        "source_url": collection["source_url"],
        "source_attribution": collection["source_attribution"],
        "source_file": collection["source_file"],
        "section_marker": title_en,
    }
    item = StoryLibraryItem(
        story_id=story_id,
        story_type="public_domain",
        origin_kind="seeded_public_domain",
        collection_key=collection["collection_key"],
        seed_manifest_version=PUBLIC_MANIFEST_VERSION,
        system_managed=True,
        title_zh=title_zh,
        title_en=title_en,
        author_or_source=collection["source_attribution"],
        source_url=collection["source_url"],
        status="review_ready",
        current_version_id=version_id,
        is_active=False,
    )
    version = StoryLibraryVersion(
        version_id=version_id,
        story_id=story_id,
        version_no=1,
        summary=section[:800],
        full_text=section,
        aliases_json=[title_en],
        content_input_mode="seeded_full_text",
        source_snapshot_json=source_metadata,
        source_snapshot_path=f"snapshots/{collection['source_file']}#{title_en}",
        source_snapshot_hash=section_hash,
        source_language="en",
        edition_metadata_json=source_metadata,
        source_mode="registered_edition",
        source_edition_snapshot_json={"requires_fact_review": True},
    )
    review = StoryLibraryReview(
        review_id=review_id,
        version_id=version_id,
        status="completed",
        risk_level="medium",
        source_check_json={"seeded": True, "snapshot_hash": section_hash, "complete_text": True},
        completeness_check_json={"complete": False, "reason": "等待事实契约提取"},
        blocking_issues_json=[
            {
                "code": "fact_contract.pending",
                "message": "完整原文已导入，等待结构化事实审核",
                "blocks_final_script": True,
            }
        ],
        diagnostics_json={"origin": "public_domain_manifest_seed"},
        review_run_metadata_json={"origin": "manifest_import", "manifest_version": PUBLIC_MANIFEST_VERSION},
        fidelity_result_json={
            "production_eligible": False,
            "blockers": [{"code": "fact_contract.pending"}],
            "advisories": [],
        },
        story_quality_result_json={"blocked": True, "issues": [{"code": "fact_contract.pending"}]},
    )
    session.add_all([item, version, review])
    return True


def _seed_manifest_stories(session: Session) -> tuple[int, int]:
    manifest = _load_public_manifest()
    created = 0
    unchanged = 0
    for collection in manifest["sources"]:
        snapshot_path = SEED_ROOT / "snapshots" / collection["source_file"]
        text = snapshot_path.read_text(encoding="utf-8")
        stories = collection["stories"]
        for index, story in enumerate(stories):
            next_marker = stories[index + 1][2] if index + 1 < len(stories) else None
            existing = session.query(StoryLibraryItem).filter_by(story_id=story[0]).one_or_none()
            if (
                existing is not None
                and existing.system_managed
                and existing.seed_manifest_version in {MANIFEST_VERSION, PUBLIC_MANIFEST_VERSION}
            ):
                existing.collection_key = collection["collection_key"]
                existing.seed_manifest_version = PUBLIC_MANIFEST_VERSION
                unchanged += 1
                continue
            if _persist_public_story(session, collection=collection, story=story, text=text, next_marker=next_marker):
                created += 1
            else:
                unchanged += 1
    return created, unchanged


def _seed_odyssey_series(session: Session) -> str:
    """Seed the single Odyssey root and its fixed, source-traceable chapter tree."""
    snapshot_path = SEED_ROOT / "snapshots" / "odyssey-1727.txt"
    snapshot_hash = hashlib.sha256(snapshot_path.read_bytes()).hexdigest()
    root_story_id = "odyssey"
    version_id, review_id = _seed_ids(root_story_id)
    root = session.query(StoryLibraryItem).filter_by(story_id=root_story_id).one_or_none()
    if root is None:
        metadata = {
            "origin_kind": "seeded_public_domain",
            "manifest_version": ODYSSEY_MANIFEST_VERSION,
            "source_family": "荷马史诗",
            "source_edition": "Project Gutenberg #1727",
            "source_url": "https://www.gutenberg.org/ebooks/1727",
            "source_attribution": "Homer; English translation by Samuel Butler",
            "source_file": "odyssey-1727.txt",
            "series_key": "odyssey",
        }
        root = StoryLibraryItem(
            story_id=root_story_id,
            story_type="public_domain",
            origin_kind="seeded_public_domain",
            collection_key="greek_epic",
            seed_manifest_version=ODYSSEY_MANIFEST_VERSION,
            system_managed=True,
            title_zh="奥德赛",
            title_en="The Odyssey",
            author_or_source=metadata["source_attribution"],
            source_url=metadata["source_url"],
            status="approved",
            current_version_id=version_id,
            approved_version_id=version_id,
            is_active=True,
        )
        version = StoryLibraryVersion(
            version_id=version_id,
            story_id=root_story_id,
            version_no=1,
            summary="奥德修斯在特洛伊战争后历经海上冒险，最终回到伊萨卡。",
            full_text="",
            aliases_json=["Odyssey", "The Odyssey"],
            content_input_mode="seeded_full_text",
            source_snapshot_json=metadata,
            source_snapshot_path="snapshots/odyssey-1727.txt",
            source_snapshot_hash=snapshot_hash,
            source_language="en",
            edition_metadata_json=metadata,
            source_mode="registered_edition",
            source_edition_snapshot_json={"series": True},
        )
        review = StoryLibraryReview(
            review_id=review_id,
            version_id=version_id,
            status="completed",
            risk_level="medium",
            source_check_json={"seeded": True, "snapshot_hash": snapshot_hash, "complete_text": True},
            completeness_check_json={"complete": True, "chapters": len(ODYSSEY_CHAPTERS)},
            fact_contract_json={"source_type": "public_domain", "series_key": "odyssey", "audience": "13-17"},
            fidelity_result_json={"production_eligible": True, "blockers": [], "advisories": []},
            story_quality_result_json={"blocked": False, "issues": []},
            review_run_metadata_json={"origin": "odyssey_static_seed", "manifest_version": ODYSSEY_MANIFEST_VERSION},
        )
        session.add_all([root, version, review])
        session.flush()
    elif not root.system_managed:
        raise ValueError("故事 ID 已被非本次内置目录占用: odyssey")

    series = create_series(session, series_key="odyssey", root_story_id=root_story_id)
    for chapter in ODYSSEY_CHAPTERS:
        source_range = {
            "books": list(chapter.books),
            "snapshot_hash": snapshot_hash,
            "summary": chapter.summary,
            "source_start_marker": chapter.source_start_marker,
            "source_end_marker": chapter.source_end_marker,
        }
        persisted_chapter = create_series_chapter(
            session,
            series_id=series.series_id,
            chapter_key=chapter.chapter_key,
            chapter_no=chapter.chapter_no,
            title_zh=chapter.title_zh,
            title_en=chapter.title_en,
            source_range_json=source_range,
            required_character_forms_json=[
                {"character_id": character_id, "form_key": form_key}
                for character_id, form_key in chapter.required_forms
            ],
        )
        if persisted_chapter.source_range_json != source_range:
            persisted_chapter.source_range_json = source_range
            session.flush()
    return series.series_id


def seed_public_domain_catalog(session: Session) -> dict[str, int | str]:
    """Persist legacy reviewed sources without mutating user-managed stories."""
    created = 0
    unchanged = 0
    for source in list_fairy_tale_sources():
        snapshot = _snapshot(source)
        snapshot_hash = _snapshot_hash(snapshot)
        version_id, review_id = _seed_ids(source.source_id)
        item = session.query(StoryLibraryItem).filter_by(story_id=source.source_id).one_or_none()
        if item is not None:
            if item.system_managed and item.seed_manifest_version in {MANIFEST_VERSION, PUBLIC_MANIFEST_VERSION}:
                unchanged += 1
                continue
            raise ValueError(f"故事 ID 已被非本次内置目录占用: {source.source_id}")

        version = StoryLibraryVersion(
            version_id=version_id,
            story_id=source.source_id,
            version_no=1,
            summary=source.adaptation_policy,
            full_text="\n".join(beat.summary for beat in source.source_beats),
            aliases_json=list(source.aliases),
            content_input_mode="seeded_legacy_summary",
            source_snapshot_json={"origin_kind": "seeded_public_domain", "manifest_version": MANIFEST_VERSION},
            source_snapshot_path=f"legacy_catalog/{source.source_id}.json",
            source_snapshot_hash=snapshot_hash,
            source_language=source.source_language,
            edition_metadata_json=snapshot,
            source_mode="registered_edition",
            source_edition_snapshot_json={"legacy_compatibility_seed": True, **dict(source.story_contract)},
        )
        item = StoryLibraryItem(
            story_id=source.source_id,
            story_type="public_domain",
            origin_kind="seeded_public_domain",
            collection_key=source.source_family,
            seed_manifest_version=MANIFEST_VERSION,
            system_managed=True,
            title_zh=source.title_zh,
            title_en=source.title_en,
            author_or_source=source.source_attribution,
            source_url=source.source_url,
            status="approved",
            current_version_id=version_id,
            approved_version_id=version_id,
            is_active=True,
        )
        review = StoryLibraryReview(
            review_id=review_id,
            version_id=version_id,
            status="completed",
            risk_level="low",
            source_check_json={"seeded": True, "snapshot_hash": snapshot_hash},
            completeness_check_json={"complete": True, "source_beats": len(source.source_beats)},
            character_bible_json=[character.model_dump() for character in source.characters],
            source_beats_json=[beat.model_dump() for beat in source.source_beats],
            story_map_json=[
                {"beat_id": beat.beat_id, "summary": beat.summary, "order": beat.order} for beat in source.source_beats
            ],
            fact_contract_json=dict(source.story_contract),
            fidelity_result_json={"production_eligible": True, "blockers": [], "advisories": []},
            narrative_beats_json=[],
            story_quality_result_json={"blocked": False, "issues": []},
            review_run_metadata_json={"origin": "legacy_catalog_seed", "manifest_version": MANIFEST_VERSION},
        )
        session.add_all([item, version, review])
        created += 1
    public_created, public_unchanged = _seed_manifest_stories(session)
    odyssey_series_id = _seed_odyssey_series(session)
    session.flush()
    return {
        "created": created + public_created,
        "unchanged": unchanged + public_unchanged,
        "odyssey": odyssey_series_id,
    }
