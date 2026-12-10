from __future__ import annotations

from collections.abc import Generator

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from taletoon.db.base import Base
from taletoon.db.models import StoryAdaptationRecord, StoryEpisodeRecord
from taletoon.picturebook.delivery_variants import build_localized_segments, create_delivery_variant
from taletoon.picturebook.image_pipeline import generate_fairy_tale_page_image_node
from taletoon.picturebook.production_models import normalize_delivery_config
from tests.test_picturebook_delivery_variants import _seed_project


@pytest.fixture
def session() -> Generator[Session, None, None]:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    db_session = sessionmaker(bind=engine)()
    try:
        yield db_session
    finally:
        db_session.close()


def test_chinese_delivery_reuses_confirmed_page_image_without_provider_call(session) -> None:
    project_id, source_variant_id = _seed_project(session)
    session.add(
        StoryAdaptationRecord(
            adaptation_id="adaptation-1",
            project_id=project_id,
            version=1,
            status="confirmed",
            is_current=True,
            source_id="three_little_pigs",
            quality_result_json={"blocked": False},
        )
    )
    session.add(
        StoryEpisodeRecord(
            episode_id="episode-1",
            adaptation_id="adaptation-1",
            episode_no=1,
            title="Episode One",
            status="confirmed",
            ending_type="final_resolution",
            is_final_episode=True,
        )
    )
    session.flush()
    target = create_delivery_variant(
        session,
        project_id=project_id,
        base_variant_id=source_variant_id,
        language="zh",
        config=normalize_delivery_config("zh", {}),
    )
    build_localized_segments(session, target.delivery_variant_id, source_variant_id, lambda text: "小猪盖房子。")
    calls: list[str] = []

    result = generate_fairy_tale_page_image_node(
        session,
        project_id=project_id,
        delivery_variant_id=target.delivery_variant_id,
        comic_page_id="page-1",
        config_snapshot=target.production_config_snapshot_json,
        output_relative_dir=f"variants/{target.delivery_variant_id}",
        idempotency_key="zh-image-page-1",
        provider=lambda *_args, **_kwargs: calls.append("called") or b"should-not-be-used",
    )

    assert calls == []
    assert result["reused_asset_ids"] == ["image-1"]
