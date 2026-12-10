from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from taletoon.db.models import (
    FairyTaleComicPage,
    FairyTaleComicPanel,
    FairyTaleNarrativeSegment,
    PicturebookDeliveryVariant,
    PicturebookNarrationRevision,
    PicturebookNarrationRevisionSegment,
)


@dataclass(frozen=True)
class NarrationSegmentInput:
    source_segment_id: str
    sequence_no: int
    spoken_text: str
    subtitle_text: str
    translation_text: str | None = None
    editorial_role: str = ""
    source_fact_ids: tuple[str, ...] = ()
    narrative_bridge_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ParsedSrtCue:
    number: int
    text: str


_SRT_TIME_LINE = re.compile(r"^\d{2}:\d{2}:\d{2},\d{3}\s+-->\s+\d{2}:\d{2}:\d{2},\d{3}$")


def parse_srt_body_text(content: str) -> list[ParsedSrtCue]:
    """Parse SRT cue identity and text while intentionally discarding timestamps."""
    blocks = re.split(r"\r?\n\s*\r?\n", content.strip())
    cues: list[ParsedSrtCue] = []
    for block in blocks:
        lines = [line.strip() for line in block.splitlines()]
        if len(lines) < 3 or not lines[0].isdigit() or not _SRT_TIME_LINE.match(lines[1]):
            raise ValueError("SRT 格式无效")
        text = "\n".join(line for line in lines[2:] if line).strip()
        if not text:
            raise ValueError(f"第 {lines[0]} 条字幕文本不能为空")
        cues.append(ParsedSrtCue(number=int(lines[0]), text=text))
    if not cues or [cue.number for cue in cues] != list(range(1, len(cues) + 1)):
        raise ValueError("SRT 条目编号必须从 1 连续递增")
    return cues


def import_chinese_srt_revision(
    session: Session,
    *,
    project_id: str,
    source_delivery_variant_id: str,
    episode_id: str,
    locked_intro: str,
    speed: float,
    srt_content: str,
    normalize_locked_intro: bool = False,
) -> PicturebookNarrationRevision:
    source = session.execute(
        select(PicturebookDeliveryVariant).where(
            PicturebookDeliveryVariant.delivery_variant_id == source_delivery_variant_id,
            PicturebookDeliveryVariant.project_id == project_id,
        )
    ).scalar_one_or_none()
    if source is None:
        raise ValueError("历史交付版本不存在")
    cues = parse_srt_body_text(srt_content)
    if cues[0].text.strip() != locked_intro.strip() and not normalize_locked_intro:
        raise ValueError("第 1 条频道片头已锁定，不能修改")
    rows = (
        session.execute(
            select(FairyTaleNarrativeSegment)
            .join(FairyTaleComicPanel, FairyTaleComicPanel.panel_id == FairyTaleNarrativeSegment.panel_id)
            .join(FairyTaleComicPage, FairyTaleComicPage.comic_page_id == FairyTaleComicPanel.comic_page_id)
            .where(FairyTaleComicPage.episode_id == episode_id)
            .where(FairyTaleComicPage.status == "confirmed")
            .order_by(FairyTaleComicPage.page_no, FairyTaleComicPanel.panel_no, FairyTaleNarrativeSegment.segment_no)
        )
        .scalars()
        .all()
    )
    if len(cues) != len(rows) + 1:
        raise ValueError(f"SRT 正文条目数不匹配：需要 {len(rows)} 条，收到 {len(cues) - 1} 条")
    segments = [
        NarrationSegmentInput(
            source_segment_id=row.segment_id,
            sequence_no=index,
            spoken_text=cues[index].text,
            subtitle_text=cues[index].text,
            editorial_role="revision",
        )
        for index, row in enumerate(rows, start=1)
    ]
    return create_narration_revision(
        session,
        project_id=project_id,
        episode_id=episode_id,
        language="zh",
        origin="srt_import",
        speed=speed,
        source_delivery_variant_id=source_delivery_variant_id,
        segments=segments,
    )


def create_narration_revision(
    session: Session,
    *,
    project_id: str,
    episode_id: str,
    language: str,
    origin: str,
    speed: float,
    source_delivery_variant_id: str | None,
    segments: list[NarrationSegmentInput],
) -> PicturebookNarrationRevision:
    if language not in {"en", "zh"}:
        raise ValueError("旁白语言必须为 en 或 zh")
    if not 0.5 <= speed <= 2.0:
        raise ValueError("旁白语速必须在 0.5 到 2.0 之间")
    ordered = sorted(segments, key=lambda item: item.sequence_no)
    if not ordered or [item.sequence_no for item in ordered] != list(range(1, len(ordered) + 1)):
        raise ValueError("旁白条目编号必须从 1 连续递增")
    if len({item.source_segment_id for item in ordered}) != len(ordered):
        raise ValueError("旁白条目不能重复引用分镜")
    if any(
        not item.source_segment_id or not item.spoken_text.strip() or not item.subtitle_text.strip() for item in ordered
    ):
        raise ValueError("旁白条目和分镜标识不能为空")
    script_hash = hashlib.sha256("\n".join(item.spoken_text.strip() for item in ordered).encode()).hexdigest()
    revision = PicturebookNarrationRevision(
        narration_revision_id=f"narration_{uuid.uuid4().hex[:16]}",
        project_id=project_id,
        episode_id=episode_id,
        source_delivery_variant_id=source_delivery_variant_id,
        language=language,
        origin=origin,
        speed=speed,
        status="draft",
        script_hash=script_hash,
        quality_result_json={},
    )
    session.add(revision)
    session.flush()
    for item in ordered:
        session.add(
            PicturebookNarrationRevisionSegment(
                revision_segment_id=f"narration_segment_{uuid.uuid4().hex[:16]}",
                narration_revision_id=revision.narration_revision_id,
                source_segment_id=item.source_segment_id,
                sequence_no=item.sequence_no,
                spoken_text=item.spoken_text.strip(),
                subtitle_text=item.subtitle_text.strip(),
                translation_text=item.translation_text,
                editorial_role=item.editorial_role,
                source_fact_ids_json=list(item.source_fact_ids),
                narrative_bridge_ids_json=list(item.narrative_bridge_ids),
                quality_result_json={},
            )
        )
    session.flush()
    revision.segments = (
        session.execute(
            select(PicturebookNarrationRevisionSegment)
            .where(PicturebookNarrationRevisionSegment.narration_revision_id == revision.narration_revision_id)
            .order_by(PicturebookNarrationRevisionSegment.sequence_no)
        )
        .scalars()
        .all()
    )
    return revision
