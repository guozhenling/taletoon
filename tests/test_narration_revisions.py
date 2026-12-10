from __future__ import annotations

from collections.abc import Generator

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from taletoon.db.base import Base
from taletoon.db.models import FairyTaleComicPage, FairyTaleComicPanel, FairyTaleNarrativeSegment
from taletoon.picturebook.narration_revisions import (
    NarrationSegmentInput,
    create_narration_revision,
    import_chinese_srt_revision,
    parse_srt_body_text,
)
from taletoon.picturebook.production_models import normalize_delivery_config
from taletoon.picturebook.production_repositories import (
    create_delivery_variant,
    create_revision_delivery_variant,
)


@pytest.fixture
def session() -> Generator[Session, None, None]:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    db_session = sessionmaker(bind=engine)()
    try:
        yield db_session
    finally:
        db_session.close()


def test_create_narration_revision_persists_immutable_segment_order(session: Session) -> None:
    source = create_delivery_variant(
        session,
        project_id="project-1",
        base_variant_id=None,
        language="zh",
        config=normalize_delivery_config("zh", {}),
    )

    revision = create_narration_revision(
        session,
        project_id="project-1",
        episode_id="episode-1",
        language="zh",
        origin="auto_editor",
        speed=1.05,
        source_delivery_variant_id=source.delivery_variant_id,
        segments=[
            NarrationSegmentInput(
                source_segment_id="segment-2",
                sequence_no=2,
                spoken_text="后来。",
                subtitle_text="后来。",
            ),
            NarrationSegmentInput(
                source_segment_id="segment-1",
                sequence_no=1,
                spoken_text="从前。",
                subtitle_text="从前。",
            ),
        ],
    )

    assert revision.status == "draft"
    assert revision.speed == 1.05
    assert [segment.source_segment_id for segment in revision.segments] == ["segment-1", "segment-2"]

    delivery = create_revision_delivery_variant(
        session,
        source_variant_id=source.delivery_variant_id,
        narration_revision_id=revision.narration_revision_id,
    )

    assert delivery.narration_revision_id == revision.narration_revision_id
    assert delivery.base_variant_id == source.delivery_variant_id


def test_parse_srt_body_text_ignores_timestamps_and_rejects_non_contiguous_numbers() -> None:
    parsed = parse_srt_body_text("1\n99:00:00,000 --> 99:00:01,000\n片头\n\n2\n00:01:00,000 --> 00:01:02,000\n正文\n")

    assert [cue.number for cue in parsed] == [1, 2]
    assert [cue.text for cue in parsed] == ["片头", "正文"]

    with pytest.raises(ValueError, match="连续"):
        parse_srt_body_text("1\n00:00:00,000 --> 00:00:01,000\n片头\n\n3\n00:00:01,000 --> 00:00:02,000\n正文\n")


def test_import_chinese_srt_maps_historical_variant_to_confirmed_segments(session: Session) -> None:
    source = create_delivery_variant(
        session, project_id="project-1", base_variant_id=None, language="zh", config=normalize_delivery_config("zh", {})
    )
    session.add(
        FairyTaleComicPage(
            comic_page_id="page-1", episode_id="episode-1", visual_version_id="visual-1", page_no=1, status="confirmed"
        )
    )
    session.add(FairyTaleComicPanel(panel_id="panel-1", comic_page_id="page-1", panel_no=1))
    session.add_all(
        [
            FairyTaleNarrativeSegment(
                segment_id="segment-1", panel_id="panel-1", segment_no=1, subtitle_zh="旧文本一。"
            ),
            FairyTaleNarrativeSegment(
                segment_id="segment-2", panel_id="panel-1", segment_no=2, subtitle_zh="旧文本二。"
            ),
        ]
    )
    session.flush()

    revision = import_chinese_srt_revision(
        session,
        project_id="project-1",
        source_delivery_variant_id=source.delivery_variant_id,
        episode_id="episode-1",
        locked_intro="固定片头",
        speed=1.05,
        srt_content="1\n01:00:00,000 --> 01:00:01,000\n固定片头\n\n2\n01:00:01,000 --> 01:00:02,000\n新的正文一。\n\n3\n01:00:02,000 --> 01:00:03,000\n新的正文二。\n",
    )

    assert [item.source_segment_id for item in revision.segments] == ["segment-1", "segment-2"]
    assert [item.spoken_text for item in revision.segments] == ["新的正文一。", "新的正文二。"]
