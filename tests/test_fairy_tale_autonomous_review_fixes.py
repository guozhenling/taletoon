from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import threading
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine

from taletoon.config import Settings
from taletoon.db.base import Base
from taletoon.db.models import (
    AutonomousProductionSubmission,
    FairyTaleComicPage,
    FairyTaleComicPanel,
    FairyTaleNarrativeSegment,
    PicturebookDeliveryVariant,
    PicturebookProductionNode,
    PicturebookProject,
    WorkbenchTask,
)
from taletoon.db.session import session_scope
from taletoon.picturebook.production_models import normalize_fairy_tale_creative_settings
from taletoon.picturebook.production_repositories import (
    create_delivery_variant,
    create_or_reuse_bilingual_delivery_variants,
)
from taletoon.workbench.picturebook_support import _require_producible_story_plan, _serialize_character_entries
from taletoon.workbench.runner import WorkbenchTaskRunner
from tests.test_fairy_tale_autonomous_runner import _seed_autonomous_story_fixture


def _runner(tmp_path) -> tuple[str, WorkbenchTaskRunner]:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'review-fixes.db'}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    return database_url, WorkbenchTaskRunner(settings=Settings(database_url=database_url))


def test_character_entries_from_json_are_normalized_without_model_dump_error() -> None:
    class CharacterModel:
        def model_dump(self) -> dict[str, str]:
            return {"character_id": "model-character"}

    assert _serialize_character_entries(
        [
            {"character_id": "json-character"},
            CharacterModel(),
        ]
    ) == [
        {"character_id": "json-character"},
        {"character_id": "model-character"},
    ]


def test_autonomous_story_plan_rejects_error_or_empty_episode_output() -> None:
    failed_plan = SimpleNamespace(
        error=SimpleNamespace(code="storyboard_llm_failed", message="provider timeout", remediation="retry"),
        episodes=[],
    )
    with pytest.raises(Exception, match="storyboard_llm_failed: provider timeout"):
        _require_producible_story_plan(failed_plan)

    with pytest.raises(Exception, match="storyboard_schema_invalid: 自动分集响应未包含剧集"):
        _require_producible_story_plan(SimpleNamespace(error=None, episodes=[]))


def test_bilingual_variant_pair_reuses_the_frozen_creative_settings_hash(tmp_path) -> None:
    database_url, _ = _runner(tmp_path)
    settings = normalize_fairy_tale_creative_settings({"pacing": "relaxed"})
    with session_scope(database_url) as session:
        project_id, _ = _seed_autonomous_story_fixture(session)
        first_en, first_zh = create_or_reuse_bilingual_delivery_variants(
            session,
            project_id=project_id,
            settings=settings,
        )
        second_en, second_zh = create_or_reuse_bilingual_delivery_variants(
            session,
            project_id=project_id,
            settings=settings,
        )
        first_ids = (first_en.delivery_variant_id, first_zh.delivery_variant_id)
        second_ids = (second_en.delivery_variant_id, second_zh.delivery_variant_id)
        creative_hashes = {
            getattr(variant, "creative_settings_hash", None)
            for variant in session.query(PicturebookDeliveryVariant).filter_by(project_id=project_id).all()
        }
        variant_count = session.query(PicturebookDeliveryVariant).filter_by(project_id=project_id).count()

    assert first_ids == second_ids
    assert creative_hashes == {None, settings.config_hash}
    assert variant_count == 3  # The fixture's legacy English variant remains distinct.


def test_legacy_bilingual_variants_backfill_matching_creative_settings_hash(tmp_path) -> None:
    database_url, _ = _runner(tmp_path)
    settings = normalize_fairy_tale_creative_settings({"pacing": "relaxed"})
    with session_scope(database_url) as session:
        project_id, _ = _seed_autonomous_story_fixture(session)
        legacy_english = create_delivery_variant(session, project_id, None, "en", settings)
        legacy_chinese = create_delivery_variant(
            session,
            project_id,
            legacy_english.delivery_variant_id,
            "zh",
            settings,
        )
        legacy_english.creative_settings_hash = None
        legacy_chinese.creative_settings_hash = None
        session.flush()

        english, chinese = create_or_reuse_bilingual_delivery_variants(
            session,
            project_id=project_id,
            settings=settings,
        )

        assert english.delivery_variant_id == legacy_english.delivery_variant_id
        assert chinese.delivery_variant_id == legacy_chinese.delivery_variant_id
        assert legacy_english.creative_settings_hash == settings.config_hash
        assert legacy_chinese.creative_settings_hash == settings.config_hash


def test_failed_project_validation_does_not_reserve_an_idempotency_key(tmp_path) -> None:
    database_url, runner = _runner(tmp_path)
    settings = normalize_fairy_tale_creative_settings({})

    for _ in range(2):
        try:
            runner.submit_fairy_tale_autonomous_job(
                "missing-project",
                "three_little_pigs",
                settings,
                idempotency_key="missing-project-key",
            )
        except ValueError as exc:
            assert str(exc) == "项目不存在"
        else:
            raise AssertionError("missing project must fail validation")

    with session_scope(database_url) as session:
        assert session.query(AutonomousProductionSubmission).count() == 0


def test_chinese_localization_ignores_unrelated_project_segments(tmp_path) -> None:
    database_url, _ = _runner(tmp_path)
    settings = normalize_fairy_tale_creative_settings({"pacing": "relaxed"})
    with session_scope(database_url) as session:
        project_id, _ = _seed_autonomous_story_fixture(session)
        session.add_all(
            [
                FairyTaleComicPage(
                    comic_page_id="other-page",
                    episode_id="other-episode",
                    visual_version_id="other-visual",
                    page_no=1,
                    status="confirmed",
                ),
                FairyTaleComicPanel(
                    panel_id="other-panel",
                    comic_page_id="other-page",
                    panel_no=1,
                    character_ids_json=[],
                    action="unrelated",
                    state_snapshot_json={},
                ),
                FairyTaleNarrativeSegment(
                    segment_id="other-segment",
                    panel_id="other-panel",
                    segment_no=1,
                    subtitle_en="Unrelated English narration.",
                    subtitle_zh="",
                    tts_text_en="Unrelated English narration.",
                    subtitle_layout_json={},
                ),
            ]
        )

        english, chinese = create_or_reuse_bilingual_delivery_variants(
            session,
            project_id=project_id,
            settings=settings,
        )
        assert english.project_id == project_id
        assert chinese.project_id == project_id


def test_fresh_autonomous_project_starts_with_real_planning_nodes(tmp_path, monkeypatch) -> None:
    database_url, runner = _runner(tmp_path)
    with session_scope(database_url) as session:
        session.add(
            PicturebookProject(
                project_id="fresh-project",
                title="Fresh autonomous story",
                target_word="",
                age_range="3-5",
                template_id="fairy_tale_comic_v2",
                generation_mode="fairy_tale_comic_v2",
                project_kind="fairy_tale_comic_v2",
                aspect_ratio="16:9",
                status="draft",
                story_brief={"source_id": "three_little_pigs"},
            )
        )

    runner.register_production_node_handlers(
        {
            "story_plan": lambda **context: {"artifact_ids": ["stub-story-plan"]},
            "character_design": lambda **context: {"artifact_ids": ["stub-character-design"]},
        }
    )

    monkeypatch.setattr(runner, "_start_picturebook_production_thread", lambda *_args, **_kwargs: None)
    task = runner.submit_fairy_tale_autonomous_job(
        "fresh-project",
        "three_little_pigs",
        normalize_fairy_tale_creative_settings({}),
    )

    with session_scope(database_url) as session:
        runner._seed_autonomous_production_nodes(session, task_id=task["task_id"])
        persisted = session.query(WorkbenchTask).filter_by(task_id=task["task_id"]).one()
        persisted_status = persisted.status
        node_types = {
            row.node_type
            for row in session.query(PicturebookProductionNode).filter_by(parent_task_id=task["task_id"]).all()
        }

    assert persisted_status in {"pending", "queued", "running"}
    assert {"story_plan", "character_design"}.issubset(node_types)
    assert node_types.isdisjoint({"story_confirmation", "page_confirmation", "manual_confirmation"})


def test_concurrent_same_idempotency_key_returns_one_canonical_task(tmp_path, monkeypatch) -> None:
    database_url, runner = _runner(tmp_path)
    with session_scope(database_url) as session:
        project_id, _ = _seed_autonomous_story_fixture(session)

    monkeypatch.setattr(runner, "_start_picturebook_production_thread", lambda *_args, **_kwargs: None)
    barrier = threading.Barrier(2)
    settings = normalize_fairy_tale_creative_settings({"pacing": "brisk"})

    def submit() -> dict:
        barrier.wait(timeout=60)
        return runner.submit_fairy_tale_autonomous_job(
            project_id,
            "three_little_pigs",
            settings,
            idempotency_key="same-key",
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: submit(), range(2)))

    assert {result["task_id"] for result in results} == {results[0]["task_id"]}
    with session_scope(database_url) as session:
        tasks = session.query(WorkbenchTask).filter_by(task_type="picturebook_production_job").all()
        assert [task.task_id for task in tasks] == [results[0]["task_id"]]
