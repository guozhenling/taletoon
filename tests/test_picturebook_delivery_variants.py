from __future__ import annotations

from collections.abc import Generator

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from taletoon.db.base import Base
from taletoon.db.models import (
    FairyTaleComicPage,
    FairyTaleComicPanel,
    FairyTaleNarrativeSegment,
    FairyTaleVisualVersion,
    PicturebookAsset,
    PicturebookProject,
)
from taletoon.picturebook.delivery_variants import (
    build_asset_reuse_manifest,
    build_localized_segments,
    create_delivery_variant,
    update_localized_segment,
)
from taletoon.picturebook.production_models import normalize_delivery_config
from taletoon.picturebook.production_repositories import create_delivery_variant as create_base_variant


@pytest.fixture
def session() -> Generator[Session, None, None]:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    db_session = sessionmaker(bind=engine)()
    try:
        yield db_session
    finally:
        db_session.close()


def _seed_project(session: Session) -> tuple[str, str]:
    session.add(
        PicturebookProject(
            project_id="project-1",
            title="Pigs",
            target_word="",
            target_word_cn="",
            generation_mode="fairy_tale_comic_v2",
        )
    )
    session.add(
        FairyTaleVisualVersion(
            visual_version_id="visual-1",
            project_id="project-1",
            adaptation_id="adaptation-1",
            version_no=1,
            style_preset="storybook_comic_v1",
            status="approved",
            design_spec_json={},
        )
    )
    session.add(
        FairyTaleComicPage(
            comic_page_id="page-1",
            episode_id="episode-1",
            visual_version_id="visual-1",
            page_no=1,
            status="confirmed",
            image_asset_id="image-1",
        )
    )
    session.add(FairyTaleComicPanel(panel_id="panel-1", comic_page_id="page-1", panel_no=1))
    session.add(
        FairyTaleNarrativeSegment(
            segment_id="segment-1",
            panel_id="panel-1",
            segment_no=1,
            source_segment_id="source-1",
            subtitle_en="The pig builds a house.",
            subtitle_zh="小猪盖房子。",
            tts_text_en="The pig builds a house.",
            duration_ms=1200,
        )
    )
    session.add_all(
        [
            PicturebookAsset(
                asset_id="image-1",
                project_id="project-1",
                page_id="page-1",
                asset_type="image",
                path="project-1/page-1.png",
                asset_metadata={"role": "comic_page"},
            ),
            PicturebookAsset(
                asset_id="bgm-1",
                project_id="project-1",
                asset_type="bgm",
                path="project-1/bgm.mp3",
                asset_metadata={"role": "background_music"},
            ),
        ]
    )
    english = create_base_variant(
        session,
        project_id="project-1",
        base_variant_id=None,
        language="en",
        config=normalize_delivery_config("en", {"bgm": {"asset_id": "bgm-1"}}),
    )
    session.flush()
    return "project-1", english.delivery_variant_id


def test_create_chinese_variant_copies_script_references_but_reuses_visual_assets(session: Session) -> None:
    project_id, source_variant_id = _seed_project(session)

    variant = create_delivery_variant(
        session,
        project_id=project_id,
        base_variant_id=source_variant_id,
        language="zh",
        config=normalize_delivery_config("zh", {}),
    )
    localized = build_localized_segments(
        session,
        variant.delivery_variant_id,
        source_variant_id,
        lambda text: f"中文：{text}",
    )
    manifest = build_asset_reuse_manifest(session, source_variant_id, variant.delivery_variant_id)

    assert variant.language == "zh"
    assert variant.production_config_snapshot_json["subtitle"]["mode"] == "zh_only"
    assert [(row.source_segment_id, row.sequence_no, row.text) for row in localized] == [
        ("segment-1", 1, "中文：The pig builds a house.")
    ]
    assert manifest["image_asset_ids"] == ["image-1"]
    assert manifest["bgm_asset_ids"] == ["bgm-1"]
    assert manifest["image_internal_text_policy"] == "retain"
    assert session.query(PicturebookAsset).count() == 2


def test_update_localized_segment_does_not_mutate_source_segment(session: Session) -> None:
    project_id, source_variant_id = _seed_project(session)
    variant = create_delivery_variant(
        session,
        project_id=project_id,
        base_variant_id=source_variant_id,
        language="zh",
        config=normalize_delivery_config("zh", {}),
    )
    localized = build_localized_segments(
        session, variant.delivery_variant_id, source_variant_id, lambda text: "小猪盖了一座房子。"
    )
    updated = update_localized_segment(
        session,
        variant.delivery_variant_id,
        localized[0].segment_id,
        text="小猪耐心地盖了一座房子。",
        subtitle_text="小猪耐心地盖了一座房子。",
    )

    source = session.query(FairyTaleNarrativeSegment).filter_by(segment_id="segment-1").one()
    assert updated.text == "小猪耐心地盖了一座房子。"
    assert updated.subtitle_text == "小猪耐心地盖了一座房子。"
    assert source is not None and source.subtitle_zh == "小猪盖房子。"


def test_build_localized_segments_rejects_non_source_variant(session: Session) -> None:
    project_id, source_variant_id = _seed_project(session)
    other_variant = create_base_variant(
        session,
        project_id=project_id,
        base_variant_id=None,
        language="zh",
        config=normalize_delivery_config("zh", {}),
    )

    with pytest.raises(ValueError, match="source variant must be English"):
        build_localized_segments(
            session, other_variant.delivery_variant_id, other_variant.delivery_variant_id, lambda text: text
        )
