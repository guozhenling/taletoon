from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from taletoon.db.base import Base
from taletoon.db.models import PicturebookAsset, WorkbenchTask
from taletoon.db.workbench_repositories import create_workbench_task, get_active_workbench_task
from taletoon.picturebook.production_models import (
    FairyTaleCreativeSettings,
    LocalizedSegment,
    ProductionNode,
    normalize_delivery_config,
    normalize_fairy_tale_creative_settings,
)
from taletoon.picturebook.production_repositories import (
    create_delivery_variant,
    create_or_get_node,
    find_reusable_asset,
    get_delivery_variant,
    list_runnable_nodes,
    mark_node_blocked,
    mark_node_retryable,
    mark_node_succeeded,
    recover_stale_nodes,
    upsert_localized_segment,
)


@pytest.fixture
def session() -> Generator[Session, None, None]:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine)
    db_session = session_factory()
    try:
        yield db_session
    finally:
        db_session.close()


def _create_task(session: Session, *, task_id: str, delivery_variant_id: str) -> None:
    create_workbench_task(
        session,
        task_id=task_id,
        task_type="picturebook_production_job",
        input_payload={"delivery_variant_id": delivery_variant_id},
        input_summary={"delivery_variant_id": delivery_variant_id},
    )


def test_create_and_get_delivery_variant_persists_config_snapshot(session: Session) -> None:
    config = normalize_delivery_config("en", {})

    created = create_delivery_variant(
        session,
        project_id="project-1",
        base_variant_id=None,
        language="en",
        config=config,
    )

    assert created.project_id == "project-1"
    assert created.language == "en"
    assert created.config_hash == config.config_hash
    assert created.production_config_snapshot_json["subtitle"]["mode"] == "bilingual"

    fetched = get_delivery_variant(session, created.delivery_variant_id)

    assert fetched is not None
    assert fetched.id == created.id


def test_delivery_variant_round_trip_preserves_frozen_bilingual_creative_settings(
    session: Session,
) -> None:
    settings = normalize_fairy_tale_creative_settings(
        {
            "english_voice": {"voice": "alloy", "speed": 0.9},
            "chinese_voice": {"voice": "nova", "speed": 1.1},
            "shared_volume": 0.8,
        }
    )

    created = create_delivery_variant(
        session,
        project_id="project-bilingual",
        base_variant_id=None,
        language="en",
        config=settings,
    )
    variant_id = created.delivery_variant_id
    session.commit()
    session.expire_all()

    fetched = get_delivery_variant(session, variant_id)

    assert fetched is not None
    reloaded = FairyTaleCreativeSettings.model_validate(fetched.production_config_snapshot_json)
    assert reloaded == settings
    assert reloaded.english_voice.voice == "alloy"
    assert reloaded.chinese_voice.voice == "nova"


@pytest.mark.parametrize(
    "creative_payload",
    [
        {"pacing": "brisk"},
        {"visual_style": "woodcut fairy tale"},
    ],
)
def test_delivery_variant_detects_each_creative_settings_mapping(
    session: Session,
    creative_payload: dict[str, object],
) -> None:
    created = create_delivery_variant(
        session,
        project_id="project-creative-mapping",
        base_variant_id=None,
        language="en",
        config=creative_payload,
    )

    snapshot = created.production_config_snapshot_json

    assert snapshot is not None
    assert snapshot["delivery_languages"] == ["en", "zh"]
    for key, value in creative_payload.items():
        assert snapshot[key] == value


def test_upsert_localized_segment_updates_existing_row(session: Session) -> None:
    variant = create_delivery_variant(
        session,
        project_id="project-1",
        base_variant_id=None,
        language="en",
        config=normalize_delivery_config("en", {}),
    )
    original = LocalizedSegment(
        segment_id="segment-1",
        delivery_variant_id=variant.delivery_variant_id,
        page_id="page-1",
        language="en",
        text="Original narration",
        subtitle_text="Original subtitle",
        sequence_no=1,
        status="draft",
    )
    updated = original.model_copy(
        update={
            "text": "Updated narration",
            "subtitle_text": "Updated subtitle",
            "status": "succeeded",
            "duration_ms": 2300,
            "audio_asset_id": "asset-audio-1",
        }
    )

    first = upsert_localized_segment(session, original)
    second = upsert_localized_segment(session, updated)

    assert first.id == second.id
    assert second.text == "Updated narration"
    assert second.subtitle_text == "Updated subtitle"
    assert second.audio_asset_id == "asset-audio-1"
    assert session.query(type(second)).count() == 1


def test_create_or_get_node_reuses_existing_variant_idempotency_record(session: Session) -> None:
    variant = create_delivery_variant(
        session,
        project_id="project-dup",
        base_variant_id=None,
        language="en",
        config=normalize_delivery_config("en", {}),
    )
    _create_task(session, task_id="job-1", delivery_variant_id=variant.delivery_variant_id)
    _create_task(session, task_id="job-2", delivery_variant_id=variant.delivery_variant_id)
    node_spec = ProductionNode(
        node_key="tts:segment-1",
        node_type="tts_segment",
        depends_on=("script:segment-1",),
        idempotency_key="idem-project-dup-tts-segment-1",
        progress_total=1,
    )

    first = create_or_get_node(session, "job-1", node_spec)
    second = create_or_get_node(session, "job-2", node_spec)

    assert first.id == second.id
    assert first.parent_task_id == "job-1"
    assert session.query(type(first)).count() == 1


def test_duplicate_job_lists_the_reused_variant_node(session: Session) -> None:
    variant = create_delivery_variant(
        session,
        project_id="project-dup-runnable",
        base_variant_id=None,
        language="en",
        config=normalize_delivery_config("en", {}),
    )
    _create_task(session, task_id="job-1", delivery_variant_id=variant.delivery_variant_id)
    _create_task(session, task_id="job-2", delivery_variant_id=variant.delivery_variant_id)
    node_spec = ProductionNode(
        node_key="tts:segment-1",
        node_type="tts_segment",
        depends_on=(),
        idempotency_key="idem-project-dup-runnable-tts-segment-1",
    )

    created = create_or_get_node(session, "job-1", node_spec)
    reused = create_or_get_node(session, "job-2", node_spec)

    job_1_runnable = list_runnable_nodes(session, "job-1")
    job_2_runnable = list_runnable_nodes(session, "job-2")

    assert created.id == reused.id
    assert created.parent_task_id == "job-1"
    assert [node.id for node in job_1_runnable] == [created.id]
    assert [node.id for node in job_2_runnable] == [created.id]


def test_duplicate_job_lists_job_owned_nodes_and_reused_dependencies(session: Session) -> None:
    variant = create_delivery_variant(
        session,
        project_id="project-dup-mixed-ownership",
        base_variant_id=None,
        language="en",
        config=normalize_delivery_config("en", {}),
    )
    _create_task(session, task_id="job-1", delivery_variant_id=variant.delivery_variant_id)
    _create_task(session, task_id="job-2", delivery_variant_id=variant.delivery_variant_id)

    script_spec = ProductionNode(
        node_key="script:segment-1",
        node_type="script_segment",
        depends_on=(),
        idempotency_key="idem-project-dup-script-segment-1",
    )
    canonical_script = create_or_get_node(session, "job-1", script_spec)
    reused_script = create_or_get_node(session, "job-2", script_spec)
    canonical_script.status = "running"
    mark_node_succeeded(session, canonical_script, artifact_ids=[])

    job_2_tts = create_or_get_node(
        session,
        "job-2",
        ProductionNode(
            node_key="tts:segment-1",
            node_type="tts_segment",
            depends_on=("script:segment-1",),
            idempotency_key="idem-project-dup-tts-segment-1",
        ),
    )

    runnable = list_runnable_nodes(session, "job-2")

    assert reused_script.id == canonical_script.id
    assert job_2_tts.parent_task_id == "job-2"
    assert [node.id for node in runnable] == [job_2_tts.id]


def test_list_runnable_nodes_filters_on_dependencies_and_retry_state(session: Session) -> None:
    variant = create_delivery_variant(
        session,
        project_id="project-runnable",
        base_variant_id=None,
        language="en",
        config=normalize_delivery_config("en", {}),
    )
    _create_task(session, task_id="job-runnable", delivery_variant_id=variant.delivery_variant_id)

    ready = create_or_get_node(
        session,
        "job-runnable",
        ProductionNode(
            node_key="script:segment-1",
            node_type="script_segment",
            depends_on=(),
            idempotency_key="idem-script-1",
        ),
    )
    blocked_by_dependency = create_or_get_node(
        session,
        "job-runnable",
        ProductionNode(
            node_key="tts:segment-1",
            node_type="tts_segment",
            depends_on=("script:segment-1",),
            idempotency_key="idem-tts-1",
        ),
    )
    retryable = create_or_get_node(
        session,
        "job-runnable",
        ProductionNode(
            node_key="image:page-1",
            node_type="comic_page_image",
            depends_on=(),
            idempotency_key="idem-image-1",
            max_attempts=2,
        ),
    )
    dependency_blocked = create_or_get_node(
        session,
        "job-runnable",
        ProductionNode(
            node_key="compose:episode-1",
            node_type="video_compose",
            depends_on=("image:page-1", "tts:segment-1"),
            idempotency_key="idem-compose-1",
        ),
    )
    non_retryable_blocked = create_or_get_node(
        session,
        "job-runnable",
        ProductionNode(
            node_key="quality:episode-1",
            node_type="quality_check",
            depends_on=(),
            idempotency_key="idem-quality-1",
        ),
    )

    ready.status = "running"
    mark_node_succeeded(session, ready, artifact_ids=[])
    retryable.status = "running"
    mark_node_retryable(session, retryable, blocked_reason="temporary provider error")
    dependency_blocked.status = "blocked"
    dependency_blocked.retryable = True
    dependency_blocked.blocked_reason = "waiting for upstream success"
    non_retryable_blocked.status = "running"
    mark_node_blocked(session, non_retryable_blocked, blocked_reason="quality gate failed")

    runnable = list_runnable_nodes(session, "job-runnable")

    assert [node.node_key for node in runnable] == [
        "tts:segment-1",
        "image:page-1",
    ]
    assert all(node.parent_task_id == "job-runnable" for node in runnable)
    assert blocked_by_dependency in runnable
    assert retryable in runnable
    assert dependency_blocked not in runnable
    assert non_retryable_blocked not in runnable


def test_find_reusable_asset_returns_asset_from_succeeded_node(session: Session) -> None:
    variant = create_delivery_variant(
        session,
        project_id="project-assets",
        base_variant_id=None,
        language="en",
        config=normalize_delivery_config("en", {}),
    )
    _create_task(session, task_id="job-assets", delivery_variant_id=variant.delivery_variant_id)
    node = create_or_get_node(
        session,
        "job-assets",
        ProductionNode(
            node_key="image:page-1",
            node_type="comic_page_image",
            depends_on=(),
            idempotency_key="idem-image-asset-1",
        ),
    )
    asset = PicturebookAsset(
        asset_id="asset-image-1",
        project_id="project-assets",
        page_id="page-1",
        asset_type="image",
        path="page-1.png",
        asset_metadata={"renderer": "fairy_tale_comic_media_v1"},
    )
    session.add(asset)
    session.flush()

    node.status = "running"
    mark_node_succeeded(session, node, artifact_ids=[asset.asset_id])

    found = find_reusable_asset(session, "idem-image-asset-1")

    assert found is not None
    assert found.asset_id == "asset-image-1"


def test_find_reusable_asset_returns_none_for_ambiguous_cross_variant_idempotency_key(
    session: Session,
) -> None:
    variant_a = create_delivery_variant(
        session,
        project_id="project-assets-a",
        base_variant_id=None,
        language="en",
        config=normalize_delivery_config("en", {}),
    )
    variant_b = create_delivery_variant(
        session,
        project_id="project-assets-b",
        base_variant_id=None,
        language="zh",
        config=normalize_delivery_config("zh", {}),
    )
    _create_task(session, task_id="job-assets-a", delivery_variant_id=variant_a.delivery_variant_id)
    _create_task(session, task_id="job-assets-b", delivery_variant_id=variant_b.delivery_variant_id)

    node_a = create_or_get_node(
        session,
        "job-assets-a",
        ProductionNode(
            node_key="image:page-1",
            node_type="comic_page_image",
            depends_on=(),
            idempotency_key="idem-image-shared",
        ),
    )
    node_b = create_or_get_node(
        session,
        "job-assets-b",
        ProductionNode(
            node_key="image:page-1",
            node_type="comic_page_image",
            depends_on=(),
            idempotency_key="idem-image-shared",
        ),
    )

    asset_a = PicturebookAsset(
        asset_id="asset-image-a",
        project_id="project-assets-a",
        page_id="page-1",
        asset_type="image",
        path="page-1-a.png",
        asset_metadata={"renderer": "fairy_tale_comic_media_v1"},
    )
    asset_b = PicturebookAsset(
        asset_id="asset-image-b",
        project_id="project-assets-b",
        page_id="page-1",
        asset_type="image",
        path="page-1-b.png",
        asset_metadata={"renderer": "fairy_tale_comic_media_v1"},
    )
    session.add_all([asset_a, asset_b])
    session.flush()

    node_a.status = "running"
    mark_node_succeeded(session, node_a, artifact_ids=[asset_a.asset_id])
    node_b.status = "running"
    mark_node_succeeded(session, node_b, artifact_ids=[asset_b.asset_id])

    found = find_reusable_asset(session, "idem-image-shared")

    assert found is None


def test_find_reusable_asset_can_filter_ambiguous_key_by_delivery_variant(session: Session) -> None:
    variant_a = create_delivery_variant(
        session,
        project_id="project-assets-a",
        base_variant_id=None,
        language="en",
        config=normalize_delivery_config("en", {}),
    )
    variant_b = create_delivery_variant(
        session,
        project_id="project-assets-b",
        base_variant_id=None,
        language="zh",
        config=normalize_delivery_config("zh", {}),
    )
    _create_task(session, task_id="job-assets-a", delivery_variant_id=variant_a.delivery_variant_id)
    _create_task(session, task_id="job-assets-b", delivery_variant_id=variant_b.delivery_variant_id)

    node_a = create_or_get_node(
        session,
        "job-assets-a",
        ProductionNode(
            node_key="image:page-1",
            node_type="comic_page_image",
            depends_on=(),
            idempotency_key="idem-image-shared",
        ),
    )
    node_b = create_or_get_node(
        session,
        "job-assets-b",
        ProductionNode(
            node_key="image:page-1",
            node_type="comic_page_image",
            depends_on=(),
            idempotency_key="idem-image-shared",
        ),
    )

    asset_a = PicturebookAsset(
        asset_id="asset-image-a",
        project_id="project-assets-a",
        page_id="page-1",
        asset_type="image",
        path="page-1-a.png",
        asset_metadata={"renderer": "fairy_tale_comic_media_v1"},
    )
    asset_b = PicturebookAsset(
        asset_id="asset-image-b",
        project_id="project-assets-b",
        page_id="page-1",
        asset_type="image",
        path="page-1-b.png",
        asset_metadata={"renderer": "fairy_tale_comic_media_v1"},
    )
    session.add_all([asset_a, asset_b])
    session.flush()

    node_a.status = "running"
    mark_node_succeeded(session, node_a, artifact_ids=[asset_a.asset_id])
    node_b.status = "running"
    mark_node_succeeded(session, node_b, artifact_ids=[asset_b.asset_id])

    found_a = find_reusable_asset(
        session,
        "idem-image-shared",
        delivery_variant_id=variant_a.delivery_variant_id,
    )
    found_b = find_reusable_asset(
        session,
        "idem-image-shared",
        delivery_variant_id=variant_b.delivery_variant_id,
    )

    assert found_a is not None
    assert found_a.asset_id == "asset-image-a"
    assert found_b is not None
    assert found_b.asset_id == "asset-image-b"


def test_recover_stale_nodes_marks_running_nodes_retryable_or_blocked(session: Session) -> None:
    variant = create_delivery_variant(
        session,
        project_id="project-stale",
        base_variant_id=None,
        language="en",
        config=normalize_delivery_config("en", {}),
    )
    _create_task(session, task_id="job-stale", delivery_variant_id=variant.delivery_variant_id)
    retryable_node = create_or_get_node(
        session,
        "job-stale",
        ProductionNode(
            node_key="tts:segment-1",
            node_type="tts_segment",
            depends_on=(),
            idempotency_key="idem-stale-tts-1",
            max_attempts=2,
        ),
    )
    exhausted_node = create_or_get_node(
        session,
        "job-stale",
        ProductionNode(
            node_key="compose:episode-1",
            node_type="video_compose",
            depends_on=(),
            idempotency_key="idem-stale-compose-1",
            max_attempts=1,
        ),
    )

    retryable_node.status = "running"
    exhausted_node.status = "running"
    workbench_task = session.query(WorkbenchTask).filter_by(task_id="job-stale").one()
    workbench_task.status = "running"
    workbench_task.updated_at = datetime.now(UTC) - timedelta(minutes=30)

    recovered_job_ids = recover_stale_nodes(
        session,
        stale_before=datetime.now(UTC) - timedelta(minutes=10),
    )

    assert recovered_job_ids == ["job-stale"]
    assert get_active_workbench_task(session) is None
    assert workbench_task.status == "failed"
    assert workbench_task.error_code == "task_stale"
    assert workbench_task.finished_at is not None
    assert retryable_node.status == "retryable_failed"
    assert retryable_node.retryable is True
    assert retryable_node.attempt_no == 1
    assert exhausted_node.status == "blocked"
    assert exhausted_node.retryable is False
    assert "stale" in (exhausted_node.blocked_reason or "")
