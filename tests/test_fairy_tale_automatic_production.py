from __future__ import annotations

from collections.abc import Callable, Mapping
import json
from pathlib import Path
import ssl
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import create_engine

from taletoon.config import Settings
from taletoon.db.base import Base
from taletoon.db.models import (
    FairyTaleComicPage,
    FairyTaleVisualVersion,
    PicturebookDeliveryVariant,
    PicturebookProductionNode,
    PicturebookProject,
    StoryAdaptationRecord,
    StoryEpisodeRecord,
    WorkbenchTask,
)
from taletoon.db.session import session_scope
from taletoon.db.workbench_repositories import create_workbench_task
from taletoon.picturebook.fairy_tale_automation import (
    AutomationAssetStateError,
    AutomationErrorCategory,
    AutomationIllegalTransitionError,
    AutomationNodeSnapshot,
    AutomationQualityGateError,
    AutomationRecoveryTarget,
    AutomationScope,
    AutomationTaskResult,
    AutomationTaskSnapshot,
    AutomationTaskState,
    advance_automation,
    bind_automation_plan_to_production_nodes,
    build_automation_node_idempotency_key,
    build_automation_plan,
    classify_automation_error,
    dump_automation_task_result,
    dump_automation_task_snapshot,
    load_automation_task_result,
    load_automation_task_snapshot,
    register_automation_task,
    serialize_automation_contract,
)
from taletoon.picturebook.fairy_tale_quality import evaluate_automatic_quality_gate
from taletoon.picturebook.production_models import ProductionNode
from taletoon.picturebook.production_repositories import create_or_get_node
from taletoon.story_library.repositories import create_story_draft
from taletoon.story_library.schemas import StoryLibraryCreateRequest
from taletoon.story_library.seed_service import seed_public_domain_catalog
from taletoon.story_library.source_resolver import resolve_story_library_source
from taletoon.workbench.automatic_support import _automatic_submission_stage_is_allowed, _automatic_task_is_owned
from taletoon.workbench.picturebook_support import _select_approved_visual_version
from taletoon.workbench.runner import WorkbenchTaskRunner


def test_full_series_snapshot_preserves_chapter_specific_locks() -> None:
    snapshot = AutomationTaskSnapshot(
        project_id="project-1",
        scope=AutomationScope.full_series,
        story_version_id="story-v1",
        chapter_keys=("chapter-1", "chapter-2"),
        chapter_locks={
            "chapter-1": {"adaptation_id": "adaptation-1", "episode_id": "episode-1", "visual_version_id": "visual-1"},
            "chapter-2": {"adaptation_id": "adaptation-2", "episode_id": "episode-2", "visual_version_id": "visual-2"},
        },
    )

    restored = load_automation_task_snapshot(dump_automation_task_snapshot(snapshot))

    assert restored.chapter_locks["chapter-2"].episode_id == "episode-2"
    plan = build_automation_plan(AutomationScope.full_series, "chapter-1", restored)
    assert "adaptation-2" in next(node for node in plan if node.chapter_key == "chapter-2").idempotency_key


def test_bind_automation_plan_to_production_nodes_keeps_chapter_rows_scoped() -> None:
    snapshot = AutomationTaskSnapshot(
        project_id="project-1",
        scope=AutomationScope.full_series,
        story_version_id="story-v1",
        chapter_keys=("chapter-1", "chapter-2"),
        chapter_locks={
            "chapter-1": {"episode_id": "episode-1"},
            "chapter-2": {"episode_id": "episode-2"},
        },
    )
    plan = build_automation_plan(AutomationScope.full_series, "chapter-1", snapshot)
    persisted = [
        SimpleNamespace(id=101, node_type="comic_page_image", node_key="page_image:episode-1:page-1"),
        SimpleNamespace(id=102, node_type="comic_page_image", node_key="page_image:episode-2:page-1"),
        SimpleNamespace(id=201, node_type="tts_segment", node_key="tts_segment:episode-1:segment-1"),
        SimpleNamespace(id=202, node_type="tts_segment", node_key="tts_segment:episode-2:segment-1"),
        SimpleNamespace(id=301, node_type="video_compose", node_key="video_compose:episode-1"),
        SimpleNamespace(id=302, node_type="video_compose", node_key="video_compose:episode-2"),
        SimpleNamespace(id=401, node_type="quality_check", node_key="quality_check:episode-1"),
        SimpleNamespace(id=402, node_type="quality_check", node_key="quality_check:episode-2"),
    ]

    bound = bind_automation_plan_to_production_nodes(plan, persisted)

    assert next(
        node for node in bound if node.chapter_key == "chapter-1" and node.node_type == "generating_images"
    ).production_node_ids == (101,)
    assert next(
        node for node in bound if node.chapter_key == "chapter-2" and node.node_type == "generating_images"
    ).production_node_ids == (102,)


@pytest.mark.parametrize("stage", ["validating", "planning_story", "planning_storyboard", "planning_comic_pages"])
def test_runner_registers_real_automatic_planning_handlers(tmp_path, stage: str) -> None:
    runner = _automatic_runner(tmp_path)

    assert stage in runner._production_node_handlers
    with pytest.raises((ValueError, RuntimeError), match="自动|规划|项目|锁定|confirmed|缺少"):
        runner._production_node_handlers[stage](
            task_id="missing-task",
            project_id="missing-project",
            chapter_key="chapter-1",
            node_type=stage,
            automatic_stage=stage,
        )


@pytest.mark.parametrize(
    "stage", ["project_setup", "planning", "visual_setup", "storyboard", "production", "completed"]
)
def test_automatic_submission_allows_preproduction_and_terminal_continuation_stages(stage: str) -> None:
    assert _automatic_submission_stage_is_allowed(stage)


@pytest.mark.parametrize("stage", [None, "", "unknown", "stale", "legacy"])
def test_automatic_submission_rejects_unknown_or_legacy_continuation_stages(stage: str | None) -> None:
    assert not _automatic_submission_stage_is_allowed(stage)


def test_chapter_and_full_series_snapshots_round_trip_with_stable_contract() -> None:
    chapter_snapshot = AutomationTaskSnapshot(
        project_id="project-1",
        scope=AutomationScope.chapter,
        story_version_id="story-v3",
        adaptation_id="adaptation-1",
        visual_version_id="visual-1",
        chapter_keys=("odyssey-04",),
        production_config={"render": {"aspect_ratio": "16:9"}},
        config_hash="cfg-001",
        concurrency=2,
        retry_limit=1,
    )
    full_series_snapshot = AutomationTaskSnapshot(
        project_id="project-1",
        scope=AutomationScope.full_series,
        story_version_id="story-v3",
        adaptation_id="adaptation-1",
        visual_version_id="visual-1",
        chapter_keys=("odyssey-04", "odyssey-12"),
        production_config={"render": {"aspect_ratio": "16:9"}},
        config_hash="cfg-002",
        concurrency=3,
        retry_limit=2,
    )

    assert load_automation_task_snapshot(dump_automation_task_snapshot(chapter_snapshot)) == chapter_snapshot
    assert load_automation_task_snapshot(dump_automation_task_snapshot(full_series_snapshot)) == full_series_snapshot


def test_node_idempotency_key_contains_project_and_locked_versions_chapter_stage_asset_and_config_hash() -> None:
    key = build_automation_node_idempotency_key(
        project_id="project-1",
        story_version_id="story-v3",
        adaptation_id="adaptation-v1",
        visual_version_id="visual-v1",
        chapter_key="odyssey-04",
        stage="image_generation",
        asset_id="cyclops-sheet",
        config_hash="cfg-123",
    )

    assert "project-1" in key
    assert "story-v3" in key
    assert "adaptation-v1" in key
    assert "visual-v1" in key
    assert "odyssey-04" in key
    assert "image_generation" in key
    assert "cyclops-sheet" in key
    assert "cfg-123" in key


def test_node_idempotency_key_changes_when_visual_version_changes() -> None:
    visual_v1_key = build_automation_node_idempotency_key(
        project_id="project-1",
        story_version_id="story-v3",
        adaptation_id="adaptation-v1",
        visual_version_id="visual-v1",
        chapter_key="odyssey-04",
        stage="image_generation",
        asset_id="cyclops-sheet",
        config_hash="cfg-123",
    )
    visual_v2_key = build_automation_node_idempotency_key(
        project_id="project-1",
        story_version_id="story-v3",
        adaptation_id="adaptation-v1",
        visual_version_id="visual-v2",
        chapter_key="odyssey-04",
        stage="image_generation",
        asset_id="cyclops-sheet",
        config_hash="cfg-123",
    )

    assert visual_v1_key != visual_v2_key


def test_node_idempotency_key_changes_when_adaptation_changes() -> None:
    adaptation_v1_key = build_automation_node_idempotency_key(
        project_id="project-1",
        story_version_id="story-v3",
        adaptation_id="adaptation-v1",
        visual_version_id="visual-v1",
        chapter_key="odyssey-04",
        stage="image_generation",
        asset_id="cyclops-sheet",
        config_hash="cfg-123",
    )
    adaptation_v2_key = build_automation_node_idempotency_key(
        project_id="project-1",
        story_version_id="story-v3",
        adaptation_id="adaptation-v2",
        visual_version_id="visual-v1",
        chapter_key="odyssey-04",
        stage="image_generation",
        asset_id="cyclops-sheet",
        config_hash="cfg-123",
    )

    assert adaptation_v1_key != adaptation_v2_key


def test_node_idempotency_key_accepts_legacy_none_version_values() -> None:
    key = build_automation_node_idempotency_key(
        project_id="project-1",
        story_version_id="story-v3",
        adaptation_id=None,
        visual_version_id=None,
        chapter_key="odyssey-04",
        stage="image_generation",
        asset_id="cyclops-sheet",
        config_hash="cfg-123",
    )

    assert key == ("fairy_tale_automation|project-1|story-v3|||odyssey-04|image_generation|cyclops-sheet|cfg-123")


def test_snapshot_scrubber_removes_secret_fields_variants_and_values_before_persistence() -> None:
    snapshot = AutomationTaskSnapshot(
        project_id="project-1",
        scope=AutomationScope.full_series,
        story_version_id="story-v3",
        adaptation_id="adaptation-1",
        visual_version_id="visual-1",
        chapter_keys=("odyssey-04", "odyssey-12"),
        production_config={
            "voice": {"voice": "alloy", "api_key": "sk-secret"},
            "headers": {
                "cookie": "session=abc123",
                "token": "token-value",
                "client_secret": "client-secret-value",
                "refresh_token": "refresh-token-value",
                "session_cookie": "session-cookie-value",
                "image_api_key": "image-key-snake",
                "imageApiKey": "image-key-camel",
                "image-api-key": "image-key-kebab",
                "provider_token": "provider-token-snake",
                "providerToken": "provider-token-camel",
                "provider-token": "provider-token-kebab",
                "session_cookie_value": "session-cookie-value-snake",
                "sessionCookieValue": "session-cookie-value-camel",
                "session-cookie-value": "session-cookie-value-kebab",
                "Client-Secret": "client-secret-variant",
                "refreshToken": "refresh-token-variant",
                "session-cookie": "session-cookie-variant",
            },
            "notes": (
                "Authorization=Bearer sk-secret "
                "secret=top-secret "
                "client_secret=client-inline "
                "refresh-token=refresh-inline "
                "sessionCookie=session-inline"
            ),
            "safe": {"subtitle_mode": "bilingual"},
        },
        config_hash="cfg-123",
    )

    payload = dump_automation_task_snapshot(snapshot)
    persisted = json.dumps(payload, ensure_ascii=False)

    assert payload["production_config"] == {
        "voice": {"voice": "alloy"},
        "headers": {},
        "notes": (
            "Authorization=[redacted] "
            "secret=[redacted] "
            "client_secret=[redacted] "
            "refresh-token=[redacted] "
            "sessionCookie=[redacted]"
        ),
        "safe": {"subtitle_mode": "bilingual"},
    }
    assert "api_key" not in persisted
    assert '"cookie":' not in persisted
    assert '"token":' not in persisted
    assert '"client_secret":' not in persisted
    assert '"refresh_token":' not in persisted
    assert '"session_cookie":' not in persisted
    assert "sk-secret" not in persisted
    assert "abc123" not in persisted
    assert "token-value" not in persisted
    assert "client-secret-value" not in persisted
    assert "refresh-token-value" not in persisted
    assert "session-cookie-value" not in persisted
    assert "image-key-snake" not in persisted
    assert "image-key-camel" not in persisted
    assert "image-key-kebab" not in persisted
    assert "provider-token-snake" not in persisted
    assert "provider-token-camel" not in persisted
    assert "provider-token-kebab" not in persisted
    assert "session-cookie-value-snake" not in persisted
    assert "session-cookie-value-camel" not in persisted
    assert "session-cookie-value-kebab" not in persisted
    assert "top-secret" not in persisted
    assert "client-inline" not in persisted
    assert "refresh-inline" not in persisted
    assert "session-inline" not in persisted


def test_result_round_trips_completed_nodes_and_recovery_targets() -> None:
    result = AutomationTaskResult(
        chapter_cursor="odyssey-12",
        completed_nodes=(
            AutomationNodeSnapshot(
                node_id="node-1",
                node_type="story_plan",
                chapter_key="odyssey-04",
                asset_id="adaptation-1",
                status="succeeded",
                attempts=1,
                depends_on=(),
                idempotency_key="idem-node-1",
            ),
        ),
        recovery_targets=(
            AutomationRecoveryTarget(
                chapter_key="odyssey-12",
                node_id="node-2",
                reason="retryable_failed",
            ),
        ),
    )

    assert load_automation_task_result(dump_automation_task_result(result)) == result


def test_legacy_payload_with_invalid_numeric_policy_values_falls_back_to_safe_defaults() -> None:
    contract = serialize_automation_contract(
        {
            "project_id": "project-1",
            "autonomous": True,
            "scope": "chapter",
            "story_version_id": "story-v3",
            "chapter_key": "odyssey-04",
            "concurrency": "many",
            "retry_limit": "several",
            "settings_snapshot": {
                "concurrency": {"image": "fast", "tts": None},
                "retry": {"max_attempts": "again"},
            },
        },
        None,
    )

    assert contract is not None
    assert contract["concurrency"] == 1
    assert contract["retry_limit"] == 0


def test_task3_execution_defaults_are_distinct_from_legacy_read_defaults() -> None:
    modern = load_automation_task_snapshot(
        {
            "project_id": "project-1",
            "scope": "chapter",
            "story_version_id": "story-v3",
            "chapter_key": "odyssey-04",
        }
    )
    legacy = serialize_automation_contract(
        {
            "project_id": "project-1",
            "autonomous": True,
            "scope": "chapter",
            "story_version_id": "story-v3",
            "chapter_key": "odyssey-04",
        },
        None,
    )

    assert (modern.concurrency, modern.retry_limit) == (2, 3)
    assert legacy is not None
    assert (legacy["concurrency"], legacy["retry_limit"]) == (1, 0)


@pytest.mark.parametrize(
    ("task_type", "payload", "expected"),
    [
        ("picturebook_production_job", {"project_id": "legacy-project"}, False),
        ("fairy_tale_automatic_production", {"autonomous": False}, False),
        ("fairy_tale_automatic_production", {"autonomous": "false"}, False),
        ("fairy_tale_automatic_production", {"autonomous": "0"}, False),
        ("fairy_tale_automatic_production", {"autonomous": 0}, False),
        ("fairy_tale_automatic_production", {"autonomous": True}, True),
    ],
)
def test_automatic_worker_owns_only_explicit_automatic_tasks(
    task_type: str, payload: dict[str, Any], expected: bool
) -> None:
    assert _automatic_task_is_owned(task_type, payload) is expected


def test_legacy_retry_preserves_node_artifact_links(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'compatibility.db'}"
    engine = create_engine(database_url)
    Base.metadata.create_all(engine)
    runner = WorkbenchTaskRunner(settings=Settings(database_url=database_url))
    runner._start_picturebook_production_thread = lambda task_id, **_: None

    with session_scope(database_url) as session:
        create_workbench_task(
            session,
            task_id="legacy-job",
            task_type="picturebook_production_job",
            input_payload={"project_id": "legacy-project"},
            input_summary={"project_id": "legacy-project"},
        )
        session.query(WorkbenchTask).filter_by(task_id="legacy-job").one().status = "paused"
        node = create_or_get_node(
            session,
            "legacy-job",
            ProductionNode(
                node_key="page_image:episode-1:page-1",
                node_type="comic_page_image",
                idempotency_key="legacy-idempotency",
            ),
            delivery_variant_id="legacy-variant",
        )
        node.status = "blocked"
        node.retryable = True
        node.artifact_ids_json = ["legacy-image-asset"]

    runner.retry_picturebook_production_job("legacy-job")

    with session_scope(database_url) as session:
        node = session.query(PicturebookProductionNode).filter_by(parent_task_id="legacy-job").one()
        assert node.status == "pending"
        assert node.artifact_ids_json == ["legacy-image-asset"]
        assert session.query(WorkbenchTask).filter_by(task_id="legacy-job").one().status == "running"


def test_legacy_contract_treats_empty_snapshot_values_as_absent_and_uses_outer_fallbacks() -> None:
    contract = serialize_automation_contract(
        {
            "project_id": "project-1",
            "autonomous": True,
            "chapter_key": "odyssey-04",
            "automation_snapshot": {
                "project_id": "",
                "scope": "chapter",
                "story_version_id": "story-v3",
                "chapter_keys": [],
                "adaptation_id": None,
                "visual_version_id": "",
                "production_config": {"render": {"aspect_ratio": "16:9"}},
            },
        },
        None,
    )

    assert contract is not None
    assert contract["project_id"] == "project-1"
    assert contract["chapter_keys"] == ["odyssey-04"]
    assert contract["adaptation_id"] is None
    assert contract["visual_version_id"] is None


def test_legacy_contract_handles_partial_snapshot_rows_without_raising() -> None:
    contract = serialize_automation_contract(
        {
            "project_id": "project-1",
            "autonomous": True,
            "chapter_key": "odyssey-04",
            "automation_snapshot": {
                "project_id": "",
                "scope": "chapter",
                "chapter_keys": "",
                "adaptation_id": None,
                "visual_version_id": None,
            },
        },
        None,
    )

    assert contract is not None
    assert contract["project_id"] == "project-1"
    assert contract["story_version_id"] == "legacy"
    assert contract["chapter_keys"] == ["odyssey-04"]
    assert contract["adaptation_id"] is None
    assert contract["visual_version_id"] is None


def _automation_snapshot(
    *,
    scope: AutomationScope = AutomationScope.chapter,
    chapter_keys: tuple[str, ...] = ("chapter-1",),
) -> AutomationTaskSnapshot:
    return AutomationTaskSnapshot(
        project_id="project-1",
        scope=scope,
        story_version_id="story-v1",
        adaptation_id="adaptation-1",
        episode_id="episode-1",
        visual_version_id="visual-1",
        chapter_keys=chapter_keys,
        production_config={"aspect_ratio": "16:9"},
        config_hash="config-v1",
    )


class _TestAutomationAdapter:
    def __init__(self, handlers: Mapping[str, Callable[[AutomationNodeSnapshot, AutomationTaskState], Any]]):
        self.handlers = handlers

    def run_node(self, node: AutomationNodeSnapshot, state: AutomationTaskState) -> Any:
        return self.handlers[node.node_type](node, state)


def _adapter(
    handlers: Mapping[str, Callable[[AutomationNodeSnapshot, AutomationTaskState], Any]],
) -> _TestAutomationAdapter:
    return _TestAutomationAdapter(handlers)


def _automatic_runner(tmp_path) -> WorkbenchTaskRunner:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'automatic-handler.db'}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    return WorkbenchTaskRunner(settings=Settings(database_url=database_url))


def test_media_automation_stages_bind_to_all_persisted_production_node_ids() -> None:
    snapshot = _automation_snapshot()
    plan = build_automation_plan(AutomationScope.chapter, "chapter-1", snapshot)
    persisted = [
        SimpleNamespace(id=101, node_type="comic_page_image"),
        SimpleNamespace(id=102, node_type="comic_page_image"),
        SimpleNamespace(id=201, node_type="tts_segment"),
        SimpleNamespace(id=202, node_type="tts_segment"),
        SimpleNamespace(id=301, node_type="video_compose"),
        SimpleNamespace(id=401, node_type="quality_check"),
    ]

    bound = bind_automation_plan_to_production_nodes(plan, persisted)
    by_type = {node.node_type: node for node in bound}

    assert by_type["generating_images"].production_node_ids == (101, 102)
    assert by_type["generating_tts"].production_node_ids == (201, 202)
    assert by_type["composing_video"].production_node_ids == (301,)
    assert by_type["delivering"].production_node_ids == (401,)
    assert by_type["story_quality_gate"].production_node_ids == ()


def test_media_automation_binding_fails_closed_when_a_persisted_id_is_missing() -> None:
    plan = build_automation_plan(AutomationScope.chapter, "chapter-1", _automation_snapshot())

    with pytest.raises(ValueError, match="persisted production node"):
        bind_automation_plan_to_production_nodes(
            plan,
            [SimpleNamespace(id=None, node_type="comic_page_image")],
        )


@pytest.mark.parametrize(
    ("node_type", "stage"),
    [
        ("story_quality_gate", "story"),
        ("storyboard_quality_gate", "storyboard"),
        ("character_quality_gate", "characters"),
        ("comic_page_quality_gate", "comic_pages"),
    ],
)
def test_runner_registers_all_automatic_quality_gate_handlers(
    tmp_path, monkeypatch, node_type: str, stage: str
) -> None:
    runner = _automatic_runner(tmp_path)
    seen: list[str] = []

    def gate(_session, _project_id, *, stage):
        seen.append(stage)
        return {"passed": True, "stage": stage, "issues": []}

    monkeypatch.setattr(
        "taletoon.picturebook.fairy_tale_quality.evaluate_automatic_quality_gate",
        gate,
    )
    result = runner._production_node_handlers[node_type](
        project_id="project-1",
        node_type=node_type,
    )

    assert result["passed"] is True
    assert seen == [stage]


@pytest.mark.parametrize(
    "node_type",
    [
        "story_quality_gate",
        "storyboard_quality_gate",
        "character_quality_gate",
        "comic_page_quality_gate",
    ],
)
def test_runner_automatic_quality_gate_handler_fails_closed(tmp_path, monkeypatch, node_type: str) -> None:
    runner = _automatic_runner(tmp_path)
    monkeypatch.setattr(
        "taletoon.picturebook.fairy_tale_quality.evaluate_automatic_quality_gate",
        lambda *_args, **_kwargs: {"passed": False, "issues": ["evidence_missing"]},
    )

    with pytest.raises(RuntimeError, match="质量门禁未通过"):
        runner._handle_automatic_quality_gate_node(
            project_id="project-1",
            node_type=node_type,
        )


def test_automatic_quality_gate_fails_closed_without_persisted_evidence(db_session) -> None:
    result = evaluate_automatic_quality_gate(db_session, "missing-project", stage="story")

    assert result == {
        "passed": False,
        "stage": "story",
        "issues": ["project_missing"],
    }


def _seed_locked_gate_rows(session, *, adaptation_id="adaptation-1", visual_id="visual-1") -> None:
    session.add(
        PicturebookProject(project_id="project-1", title="故事", target_word="", generation_mode="fairy_tale_comic_v2")
    )
    session.add(
        StoryAdaptationRecord(
            adaptation_id=adaptation_id,
            project_id="project-1",
            status="confirmed",
            is_current=True,
            quality_result_json={"blocked": False},
            fidelity_result_json={"production_eligible": True},
            scene_beats_json=[{"beat_id": "scene-1"}],
        )
    )
    session.add(
        FairyTaleVisualVersion(
            visual_version_id=visual_id,
            project_id="project-1",
            adaptation_id=adaptation_id,
            status="approved",
            version_no=1,
            design_spec_json={},
        )
    )


@pytest.mark.parametrize("stage", ["story", "storyboard"])
def test_automatic_quality_gate_repairs_legacy_empty_fidelity_for_confirmed_reviewed_source(
    db_session,
    stage: str,
) -> None:
    seed_public_domain_catalog(db_session)
    source = resolve_story_library_source(db_session, "odyssey-01")
    assert source is not None
    db_session.add(
        PicturebookProject(
            project_id="project-legacy",
            title="奥德赛第一章",
            target_word="",
            generation_mode="fairy_tale_comic_v2",
        )
    )
    db_session.add(
        StoryAdaptationRecord(
            adaptation_id="adaptation-legacy",
            project_id="project-legacy",
            source_id="odyssey-01",
            source_version_id=source.source_version,
            status="confirmed",
            is_current=True,
            full_synopsis="Athena urges Telemachus to seek news of Odysseus after the war.",
            story_map_json=[
                {
                    "beat_id": "odyssey_01_01",
                    "summary": "Telemachus begins the search for news of Odysseus.",
                    "order": 1,
                }
            ],
            quality_result_json={"blocked": False, "source_beat_coverage": {"covered": 101, "required": 101}},
            fidelity_result_json={},
            scene_beats_json=[{"beat_id": "scene-1"}],
        )
    )
    db_session.flush()

    result = evaluate_automatic_quality_gate(db_session, "project-legacy", stage=stage)

    assert result == {"passed": True, "stage": stage, "issues": []}
    adaptation = db_session.query(StoryAdaptationRecord).filter_by(adaptation_id="adaptation-legacy").one()
    assert adaptation.fidelity_result_json == {
        "production_eligible": True,
        "blockers": [],
        "advisories": [],
    }


@pytest.mark.parametrize("stage", ["story", "storyboard"])
def test_automatic_quality_gate_keeps_incomplete_source_blocked_when_fidelity_is_missing(
    db_session,
    stage: str,
) -> None:
    draft = create_story_draft(
        db_session,
        StoryLibraryCreateRequest(
            story_type="public_domain",
            title_zh="未审核故事",
            summary="一个还没有通过审核的故事。",
            source_mode="provided_full_text",
            full_text="一个还没有通过审核的故事全文。",
        ),
    )
    db_session.add(
        PicturebookProject(
            project_id="project-incomplete",
            title="未审核故事项目",
            target_word="",
            generation_mode="fairy_tale_comic_v2",
        )
    )
    db_session.add(
        StoryAdaptationRecord(
            adaptation_id="adaptation-incomplete",
            project_id="project-incomplete",
            source_id=draft.story_id,
            source_version_id=draft.current_version_id or "",
            status="confirmed",
            is_current=True,
            full_synopsis="A child starts an adventure that has not been approved.",
            story_map_json=[{"beat_id": "story_beat_01", "summary": "The child starts an adventure.", "order": 1}],
            quality_result_json={"blocked": False},
            fidelity_result_json={},
            scene_beats_json=[{"beat_id": "scene-1"}],
        )
    )
    db_session.flush()

    result = evaluate_automatic_quality_gate(db_session, "project-incomplete", stage=stage)

    assert result == {
        "passed": False,
        "stage": stage,
        "issues": ["fidelity_not_explicitly_eligible"],
    }
    adaptation = db_session.query(StoryAdaptationRecord).filter_by(adaptation_id="adaptation-incomplete").one()
    assert adaptation.fidelity_result_json == {}


def test_automatic_quality_gate_accepts_locked_db_versions(db_session) -> None:
    _seed_locked_gate_rows(db_session)
    db_session.flush()

    result = evaluate_automatic_quality_gate(
        db_session,
        "project-1",
        stage="story",
        locked_snapshot={"adaptation_id": "adaptation-1", "episode_id": "episode-1", "visual_version_id": "visual-1"},
    )

    assert result["passed"] is True


def test_automatic_quality_gate_rejects_locked_adaptation_mismatch(db_session) -> None:
    _seed_locked_gate_rows(db_session)
    db_session.flush()

    result = evaluate_automatic_quality_gate(
        db_session,
        "project-1",
        stage="story",
        locked_snapshot={"adaptation_id": "newer-adaptation", "visual_version_id": "visual-1"},
    )

    assert result == {"passed": False, "stage": "story", "issues": ["locked_adaptation_missing"]}


def test_automatic_quality_gate_ignores_historical_visual_pages_for_locked_version(db_session) -> None:
    _seed_locked_gate_rows(db_session)
    db_session.add(
        FairyTaleVisualVersion(
            visual_version_id="visual-2",
            project_id="project-1",
            adaptation_id="adaptation-1",
            status="approved",
            version_no=2,
            design_spec_json={},
        )
    )
    db_session.add_all(
        [
            FairyTaleComicPage(
                comic_page_id="page-1",
                episode_id="episode-1",
                visual_version_id="visual-1",
                page_no=1,
                status="confirmed",
            ),
            FairyTaleComicPage(
                comic_page_id="page-2",
                episode_id="episode-1",
                visual_version_id="visual-2",
                page_no=2,
                status="confirmed",
            ),
        ]
    )
    db_session.flush()

    result = evaluate_automatic_quality_gate(
        db_session,
        "project-1",
        stage="comic_pages",
        locked_snapshot={"adaptation_id": "adaptation-1", "episode_id": "episode-1", "visual_version_id": "visual-1"},
    )

    assert result == {"passed": True, "stage": "comic_pages", "issues": []}


def test_select_approved_visual_version_prefers_locked_version_and_handles_legacy_rows(db_session) -> None:
    _seed_locked_gate_rows(db_session, visual_id="visual-1")
    db_session.add(
        FairyTaleVisualVersion(
            visual_version_id="visual-2",
            project_id="project-1",
            adaptation_id="adaptation-1",
            status="approved",
            version_no=2,
            design_spec_json={},
        )
    )
    db_session.flush()

    assert (
        _select_approved_visual_version(
            db_session,
            project_id="project-1",
            adaptation_id="adaptation-1",
            locked_visual_version_id="visual-1",
        ).visual_version_id
        == "visual-1"
    )
    assert (
        _select_approved_visual_version(
            db_session,
            project_id="project-1",
            adaptation_id="adaptation-1",
            locked_visual_version_id=None,
        ).visual_version_id
        == "visual-2"
    )


def test_automatic_validating_handler_checks_every_locked_reference(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'automatic-validation.db'}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    runner = WorkbenchTaskRunner(settings=Settings(database_url=database_url))
    snapshot = AutomationTaskSnapshot(
        project_id="project-1",
        scope=AutomationScope.chapter,
        story_version_id="story-v1",
        chapter_keys=("chapter-1",),
        chapter_locks={
            "chapter-1": {
                "adaptation_id": "adaptation-1",
                "episode_id": "episode-1",
                "visual_version_id": "visual-1",
                "delivery_variant_id": "variant-1",
            }
        },
    )
    with session_scope(database_url) as session:
        session.add(
            PicturebookProject(
                project_id="project-1",
                title="故事",
                target_word="",
                generation_mode="fairy_tale_comic_v2",
            )
        )
        session.add(
            StoryAdaptationRecord(
                adaptation_id="adaptation-1",
                project_id="project-1",
                source_id="chapter-1",
                status="confirmed",
                is_current=True,
            )
        )
        session.add(
            StoryEpisodeRecord(
                episode_id="episode-1",
                adaptation_id="adaptation-1",
                episode_no=1,
                status="confirmed",
            )
        )
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual-1",
                project_id="project-1",
                adaptation_id="adaptation-1",
                status="approved",
                version_no=1,
            )
        )
        session.add(
            PicturebookDeliveryVariant(
                delivery_variant_id="variant-1",
                project_id="project-1",
                language="en",
                config_hash="config-v1",
                production_config_snapshot_json={},
            )
        )
        create_workbench_task(
            session,
            task_id="automatic-validation-task",
            task_type="fairy_tale_automatic_production",
            input_payload={
                "autonomous": True,
                "chapter_key": "chapter-1",
                "project_id": "project-1",
                "automation_snapshot": dump_automation_task_snapshot(snapshot),
            },
            input_summary={"project_id": "project-1"},
        )

    assert (
        runner._handle_automatic_validating_node(
            task_id="automatic-validation-task", project_id="project-1", chapter_key="chapter-1"
        )["validated"]
        is True
    )

    with session_scope(database_url) as session:
        task = session.query(WorkbenchTask).filter_by(task_id="automatic-validation-task").one()
        payload = dict(task.input_payload)
        snapshot_payload = dict(payload["automation_snapshot"])
        locks = dict(snapshot_payload["chapter_locks"])
        locks["chapter-1"] = dict(locks["chapter-1"], episode_id="stale-episode")
        snapshot_payload["chapter_locks"] = locks
        payload["automation_snapshot"] = snapshot_payload
        task.input_payload = payload
        session.flush()
    with pytest.raises(ValueError, match="锁定与数据库记录不一致"):
        runner._handle_automatic_validating_node(
            task_id="automatic-validation-task", project_id="project-1", chapter_key="chapter-1"
        )


class _StatusBearingError(RuntimeError):
    def __init__(self, status_code: int) -> None:
        super().__init__("upstream failed")
        self.status_code = status_code


def test_build_automation_plan_orders_gates_and_locks_only_current_chapter_versions() -> None:
    plan = build_automation_plan(
        AutomationScope.full_series,
        "chapter-1",
        _automation_snapshot(
            scope=AutomationScope.full_series,
            chapter_keys=("chapter-1", "chapter-2"),
        ),
    )

    stages = [node.node_type for node in plan]
    expected_stages = [
        "validating",
        "planning_story",
        "story_quality_gate",
        "planning_storyboard",
        "storyboard_quality_gate",
        "preparing_characters",
        "character_quality_gate",
        "planning_comic_pages",
        "comic_page_quality_gate",
        "generating_images",
        "generating_tts",
        "composing_video",
        "delivering",
        "localize_and_deliver",
    ]
    assert stages == [*expected_stages, *expected_stages]

    first_chapter = plan[: len(expected_stages)]
    second_chapter = plan[len(expected_stages) :]
    assert first_chapter[0].depends_on == ()
    assert all(
        node.depends_on == (first_chapter[index - 1].node_id,) for index, node in enumerate(first_chapter) if index
    )
    assert second_chapter[0].depends_on == (first_chapter[-1].node_id,)
    assert all("adaptation-1" in node.idempotency_key for node in first_chapter)
    assert all("episode-1" in node.idempotency_key for node in first_chapter)
    assert all("visual-1" in node.idempotency_key for node in first_chapter)
    assert all("adaptation-1" not in node.idempotency_key for node in second_chapter)
    assert all("episode-1" not in node.idempotency_key for node in second_chapter)
    assert all("visual-1" not in node.idempotency_key for node in second_chapter)


def test_legacy_automation_plan_is_upgraded_without_losing_node_state() -> None:
    from taletoon.picturebook.fairy_tale_automation import canonicalize_automation_plan

    snapshot = _automation_snapshot()
    legacy_plan = build_automation_plan(AutomationScope.chapter, "chapter-1", snapshot)[:-1]
    legacy_plan[-1] = legacy_plan[-1].model_copy(update={"status": "succeeded", "attempts": 2})

    upgraded = canonicalize_automation_plan(legacy_plan)

    assert [node.node_type for node in upgraded][-2:] == ["delivering", "localize_and_deliver"]
    assert upgraded[-2].status == "succeeded"
    assert upgraded[-2].attempts == 2
    assert upgraded[-1].depends_on == (upgraded[-2].node_id,)


def test_full_series_canonicalizes_duplicate_chapters_in_snapshot_order() -> None:
    snapshot = _automation_snapshot(
        scope=AutomationScope.full_series,
        chapter_keys=("chapter-1", "chapter-2", "chapter-1", "chapter-3"),
    )

    plan = build_automation_plan(AutomationScope.full_series, "chapter-1", snapshot)

    assert [node.chapter_key for node in plan[::14]] == [
        "chapter-1",
        "chapter-2",
        "chapter-3",
    ]


def test_advance_automation_runs_all_dependency_ordered_stages() -> None:
    calls: list[str] = []

    def handler(node: AutomationNodeSnapshot, state: AutomationTaskState) -> bool:
        calls.append(f"{state.chapter_cursor}:{node.node_type}")
        return True

    handlers = {
        stage: handler
        for stage in (
            "validating",
            "planning_story",
            "story_quality_gate",
            "planning_storyboard",
            "storyboard_quality_gate",
            "preparing_characters",
            "character_quality_gate",
            "planning_comic_pages",
            "comic_page_quality_gate",
            "generating_images",
            "generating_tts",
            "composing_video",
            "delivering",
            "localize_and_deliver",
        )
    }
    register_automation_task(
        "task-1",
        _automation_snapshot(),
        adapter=_adapter(handlers),
    )

    state = advance_automation("task-1")

    assert state.status == "completed"
    assert [call.rsplit(":", 1)[-1] for call in calls] == list(handlers)
    assert state.chapter_cursor == "chapter-1"
    assert len(state.completed_nodes) == len(handlers)


def test_state_rejects_succeeding_node_before_its_dependencies() -> None:
    state = register_automation_task(
        "task-illegal-jump",
        _automation_snapshot(),
        adapter=_adapter({}),
    )
    second_node = state.plan[1]

    with pytest.raises(AutomationIllegalTransitionError):
        state.mark_node_succeeded(second_node.node_id)


def test_quality_gate_failure_pauses_without_calling_later_provider_stages() -> None:
    calls: list[str] = []

    def handler(node: AutomationNodeSnapshot, state: AutomationTaskState) -> bool:
        calls.append(node.node_type)
        return node.node_type != "story_quality_gate"

    state = register_automation_task(
        "task-quality-gate",
        _automation_snapshot(),
        adapter=_adapter(
            {
                stage: handler
                for stage in (
                    "validating",
                    "planning_story",
                    "story_quality_gate",
                    "planning_storyboard",
                    "generating_images",
                    "generating_tts",
                    "composing_video",
                )
            }
        ),
    )

    state = advance_automation("task-quality-gate")

    assert state.status == "paused_quality_gate"
    assert calls == ["validating", "planning_story", "story_quality_gate"]
    assert not {"generating_images", "generating_tts", "composing_video"} & set(calls)
    assert state.recovery_targets[0].node_id == state.plan[2].node_id


def test_full_series_keeps_chapters_serial() -> None:
    calls: list[tuple[str, str]] = []

    def handler(node: AutomationNodeSnapshot, state: AutomationTaskState) -> bool:
        calls.append((node.chapter_key, node.node_type))
        return True

    stages = [
        "validating",
        "planning_story",
        "story_quality_gate",
        "planning_storyboard",
        "storyboard_quality_gate",
        "preparing_characters",
        "character_quality_gate",
        "planning_comic_pages",
        "comic_page_quality_gate",
        "generating_images",
        "generating_tts",
        "composing_video",
        "delivering",
        "localize_and_deliver",
    ]
    state = register_automation_task(
        "task-series",
        _automation_snapshot(
            scope=AutomationScope.full_series,
            chapter_keys=("chapter-1", "chapter-2"),
        ),
        adapter=_adapter({stage: handler for stage in stages}),
    )

    state = advance_automation("task-series")

    assert state.status == "completed"
    assert [chapter for chapter, _ in calls] == ["chapter-1"] * 14 + ["chapter-2"] * 14


def test_resume_skips_completed_chapter_when_its_nodes_are_complete() -> None:
    snapshot = _automation_snapshot(
        scope=AutomationScope.full_series,
        chapter_keys=("chapter-1", "chapter-2"),
    )
    plan = build_automation_plan(AutomationScope.full_series, "chapter-1", snapshot)
    first_chapter_nodes = tuple(node for node in plan if node.chapter_key == "chapter-1")
    calls: list[str] = []

    def handler(node: AutomationNodeSnapshot, state: AutomationTaskState) -> bool:
        calls.append(node.chapter_key)
        return True

    state = register_automation_task(
        "task-resume",
        snapshot,
        adapter=_adapter({stage: handler for stage in {node.node_type for node in plan}}),
        result=AutomationTaskResult(
            chapter_cursor="chapter-1",
            completed_nodes=tuple(node.model_copy(update={"status": "succeeded"}) for node in first_chapter_nodes),
        ),
    )

    state = advance_automation("task-resume")

    assert state.status == "completed"
    assert calls == ["chapter-2"] * 14


def test_registration_requires_explicit_production_adapter() -> None:
    with pytest.raises(TypeError, match="adapter"):
        register_automation_task("task-missing-adapter", _automation_snapshot())


def test_handler_receives_the_updated_running_node() -> None:
    seen: list[tuple[str, str]] = []

    def handler(node: AutomationNodeSnapshot, state: AutomationTaskState) -> bool:
        seen.append((node.node_id, state._nodes[node.node_id].status))
        return True

    state = register_automation_task(
        "task-running-node",
        _automation_snapshot(),
        adapter=_adapter({"validating": handler}),
    )

    advance_automation("task-running-node")

    assert seen == [(state.plan[0].node_id, "running")]


def test_mark_node_succeeded_rejects_blocked_node_until_recovery_reset() -> None:
    state = register_automation_task(
        "task-blocked-success",
        _automation_snapshot(),
        adapter=_adapter({}),
    )
    node = state.plan[0]
    state.mark_node_blocked(node.node_id, reason="manual_action_required")

    with pytest.raises(AutomationIllegalTransitionError, match="blocked"):
        state.mark_node_succeeded(node.node_id)


def test_recovery_resets_only_requested_action_node_and_preserves_completed_nodes() -> None:
    attempts = 0
    calls: list[str] = []

    def handler(node: AutomationNodeSnapshot, state: AutomationTaskState) -> bool:
        nonlocal attempts
        calls.append(node.node_type)
        if node.node_type == "planning_story":
            attempts += 1
            return attempts > 1
        return True

    state = register_automation_task(
        "task-action-recovery",
        _automation_snapshot(),
        adapter=_adapter(
            {
                stage: handler
                for stage in {
                    "validating",
                    "planning_story",
                    "story_quality_gate",
                    "planning_storyboard",
                    "storyboard_quality_gate",
                    "preparing_characters",
                    "character_quality_gate",
                    "planning_comic_pages",
                    "comic_page_quality_gate",
                    "generating_images",
                    "generating_tts",
                    "composing_video",
                    "delivering",
                    "localize_and_deliver",
                }
            }
        ),
    )

    state = advance_automation("task-action-recovery")
    completed_before = tuple(node.node_id for node in state.completed_nodes)
    target = state.recovery_targets[0]

    state = advance_automation("task-action-recovery", recovery_target=target)

    assert state.status == "completed"
    assert tuple(node.node_id for node in state.completed_nodes if node.node_id in completed_before) == completed_before
    assert state.nodes[1].attempts == 2
    assert calls.count("planning_story") == 2
    assert not state.recovery_targets


@pytest.mark.parametrize(
    "outcome",
    [None, False, {}, {"passed": "maybe"}, {"status": "unknown"}],
)
def test_quality_gate_blocks_unrecognized_or_unsuccessful_outcomes(outcome: Any) -> None:
    def handler(node: AutomationNodeSnapshot, state: AutomationTaskState) -> Any:
        if node.node_type == "story_quality_gate":
            return outcome
        return True

    state = register_automation_task(
        f"task-quality-fail-closed-{repr(outcome)}",
        _automation_snapshot(),
        adapter=_adapter(
            {
                "validating": handler,
                "planning_story": handler,
                "story_quality_gate": handler,
            }
        ),
    )

    state = advance_automation(state.task_id)

    assert state.status == "paused_quality_gate"
    assert state.recovery_targets[0].node_id == state.plan[2].node_id


@pytest.mark.parametrize(
    "outcome",
    [True, "true", "passed", "approved", "ok", {"passed": True}, {"status": "approved"}],
)
def test_quality_gate_accepts_only_explicit_success_outcomes(outcome: Any) -> None:
    def handler(node: AutomationNodeSnapshot, state: AutomationTaskState) -> Any:
        if node.node_type == "story_quality_gate":
            return outcome
        return True

    state = register_automation_task(
        f"task-quality-pass-{repr(outcome)}",
        _automation_snapshot(),
        adapter=_adapter(
            {
                "validating": handler,
                "planning_story": handler,
                "story_quality_gate": handler,
            }
        ),
    )

    state = advance_automation(state.task_id)

    assert state.nodes[2].status == "succeeded"
    assert all(target.node_id != state.plan[2].node_id for target in state.recovery_targets)


def test_recovery_resets_a_blocked_quality_gate_and_retries_without_rerunning_completed_nodes() -> None:
    quality_attempts = 0
    calls: list[str] = []

    def handler(node: AutomationNodeSnapshot, state: AutomationTaskState) -> Any:
        nonlocal quality_attempts
        calls.append(node.node_type)
        if node.node_type == "story_quality_gate":
            quality_attempts += 1
            return {"passed": quality_attempts > 1}
        return True

    stages = {
        "validating",
        "planning_story",
        "story_quality_gate",
        "planning_storyboard",
        "storyboard_quality_gate",
        "preparing_characters",
        "character_quality_gate",
        "planning_comic_pages",
        "comic_page_quality_gate",
        "generating_images",
        "generating_tts",
        "composing_video",
        "delivering",
        "localize_and_deliver",
    }
    state = register_automation_task(
        "task-quality-recovery",
        _automation_snapshot(),
        adapter=_adapter({stage: handler for stage in stages}),
    )

    state = advance_automation("task-quality-recovery")
    target = state.recovery_targets[0]
    completed_before = tuple(node.node_id for node in state.completed_nodes)
    state = advance_automation("task-quality-recovery", recovery_target=target)

    assert state.status == "completed"
    assert tuple(node.node_id for node in state.completed_nodes if node.node_id in completed_before) == completed_before
    assert calls.count("validating") == 1
    assert calls.count("planning_story") == 1
    assert calls.count("story_quality_gate") == 2


def test_advance_resets_only_the_requested_blocked_node() -> None:
    state = register_automation_task(
        "task-one-recovery-target",
        _automation_snapshot(),
        adapter=_adapter({}),
    )
    first_node, second_node = state.plan[:2]
    state.mark_node_blocked(first_node.node_id, reason="first_block")
    state.mark_node_blocked(second_node.node_id, reason="second_block")

    state = advance_automation("task-one-recovery-target", recovery_target=second_node.node_id)

    assert state.status == "paused_action_required"
    assert state.nodes[0].status == "blocked"
    assert state.nodes[1].status == "pending"
    assert [target.node_id for target in state.recovery_targets] == [first_node.node_id]


@pytest.mark.parametrize(
    ("error", "category"),
    [
        (TimeoutError("provider timed out"), AutomationErrorCategory.retryable_provider),
        (ConnectionError("connection reset"), AutomationErrorCategory.retryable_provider),
        (ssl.SSLError("TLS connection reset"), AutomationErrorCategory.retryable_provider),
        (_StatusBearingError(502), AutomationErrorCategory.retryable_provider),
        (_StatusBearingError(503), AutomationErrorCategory.retryable_provider),
        (ValueError("invalid aspect ratio"), AutomationErrorCategory.deterministic_input),
        (AutomationQualityGateError("quality gate failed"), AutomationErrorCategory.quality_gate),
        (AutomationAssetStateError("asset metadata mismatch"), AutomationErrorCategory.asset_state),
        (FileNotFoundError("missing artifact"), AutomationErrorCategory.filesystem),
    ],
)
def test_automation_errors_have_explicit_categories(error: Exception, category: AutomationErrorCategory) -> None:
    assert classify_automation_error(error) == category


def test_quality_gate_recovery_reason_and_status_use_one_canonical_category() -> None:
    plan = (
        AutomationNodeSnapshot(
            node_id="quality-gate",
            node_type="story_quality_gate",
            chapter_key="chapter-1",
            asset_id="story-v1",
            status="pending",
            idempotency_key="idem-quality-gate",
        ),
    )
    state = register_automation_task(
        "task-quality-reason",
        _automation_snapshot(),
        adapter=_adapter({"story_quality_gate": lambda node, current: False}),
        plan=plan,
        result=AutomationTaskResult(
            recovery_targets=(
                AutomationRecoveryTarget(
                    chapter_key="chapter-1",
                    node_id="quality-gate",
                    reason="quality_gate",
                ),
            )
        ),
    )

    assert state.recovery_targets[0].reason == AutomationErrorCategory.quality_gate.value
    state = advance_automation(state.task_id)

    assert state.status == "paused_quality_gate"


def test_concurrent_recovery_targets_are_all_preserved() -> None:
    barrier = threading.Barrier(2)

    def handler(node: AutomationNodeSnapshot, state: AutomationTaskState) -> bool:
        barrier.wait()
        raise ValueError("invalid input")

    plan = tuple(
        AutomationNodeSnapshot(
            node_id=f"page-{index}",
            node_type="comic_page_image",
            chapter_key="chapter-1",
            asset_id=f"asset-{index}",
            status="pending",
            idempotency_key=f"idem-{index}",
        )
        for index in range(2)
    )
    state = register_automation_task(
        "task-concurrent-recovery",
        _automation_snapshot().model_copy(update={"concurrency": 2}),
        adapter=_adapter({"comic_page_image": handler}),
        plan=plan,
    )

    state = advance_automation(state.task_id)

    assert state.status == "paused_action_required"
    assert {target.node_id for target in state.recovery_targets} == {
        "page-0",
        "page-1",
    }


def test_retryable_provider_errors_use_injected_backoff_and_resume() -> None:
    calls = 0
    sleeps: list[float] = []
    progress: list[tuple[str, str]] = []

    def handler(node: AutomationNodeSnapshot, state: AutomationTaskState) -> bool:
        nonlocal calls
        calls += 1
        if calls < 3:
            raise TimeoutError("provider timed out")
        return True

    state = register_automation_task(
        "task-retry",
        _automation_snapshot(),
        adapter=_adapter({"validating": handler}),
        plan=(
            AutomationNodeSnapshot(
                node_id="validate",
                node_type="validating",
                chapter_key="chapter-1",
                asset_id="story-v1",
                status="pending",
                idempotency_key="idem-validate",
            ),
        ),
    )

    state = advance_automation(
        "task-retry",
        clock=lambda: 123.0,
        sleeper=sleeps.append,
        progress=lambda node, current: progress.append((node.status, current.status)),
    )

    assert state.status == "completed"
    assert calls == 3
    assert sleeps == [5, 15]
    assert [event["at"] for event in state.retry_history] == [123.0, 123.0]
    assert state.nodes[0].attempts == 3
    assert progress[-1] == ("succeeded", "running")


def test_deterministic_input_error_pauses_without_retrying() -> None:
    calls = 0

    def handler(node: AutomationNodeSnapshot, state: AutomationTaskState) -> bool:
        nonlocal calls
        calls += 1
        raise ValueError("invalid input")

    state = register_automation_task(
        "task-deterministic-error",
        _automation_snapshot(),
        adapter=_adapter({"validating": handler}),
    )

    state = advance_automation("task-deterministic-error")

    assert state.status == "paused_action_required"
    assert calls == 1
    assert state.recovery_targets[0].reason == "deterministic_input"
    assert state.nodes[0].status == "blocked"


@pytest.mark.parametrize("node_type", ["comic_page_image", "tts_segment"])
def test_media_nodes_use_bounded_concurrency(node_type: str) -> None:
    lock = threading.Lock()
    active = 0
    maximum = 0

    def handler(node: AutomationNodeSnapshot, state: AutomationTaskState) -> bool:
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(maximum, active)
        time.sleep(0.02)
        with lock:
            active -= 1
        return True

    plan = tuple(
        AutomationNodeSnapshot(
            node_id=f"page-{index}",
            node_type=node_type,
            chapter_key="chapter-1",
            asset_id=f"asset-{index}",
            status="pending",
            idempotency_key=f"idem-{index}",
        )
        for index in range(4)
    )
    state = register_automation_task(
        f"task-{node_type}",
        _automation_snapshot().model_copy(update={"concurrency": 2}),
        adapter=_adapter({node_type: handler}),
        plan=plan,
    )

    state = advance_automation(state.task_id)

    assert state.status == "completed"
    assert maximum == 2


def test_video_nodes_remain_serial_even_when_media_concurrency_is_two() -> None:
    lock = threading.Lock()
    active = 0
    maximum = 0

    def handler(node: AutomationNodeSnapshot, state: AutomationTaskState) -> bool:
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(maximum, active)
        time.sleep(0.02)
        with lock:
            active -= 1
        return True

    plan = tuple(
        AutomationNodeSnapshot(
            node_id=f"video-{index}",
            node_type="composing_video",
            chapter_key="chapter-1",
            asset_id=f"video-{index}",
            status="pending",
            idempotency_key=f"video-idem-{index}",
        )
        for index in range(2)
    )
    state = register_automation_task(
        "task-video-serial",
        _automation_snapshot().model_copy(update={"concurrency": 2}),
        adapter=_adapter({"composing_video": handler}),
        plan=plan,
    )

    state = advance_automation(state.task_id)

    assert state.status == "completed"
    assert maximum == 1


def test_verified_asset_metadata_and_file_state_skip_provider_call(tmp_path: Path) -> None:
    output = tmp_path / "page.png"
    output.write_bytes(b"verified image")
    stat = output.stat()
    calls = 0

    class IdempotentAdapter(_TestAutomationAdapter):
        def get_existing_asset(self, node: AutomationNodeSnapshot, state: AutomationTaskState) -> dict[str, Any]:
            return {
                "idempotency_key": node.idempotency_key,
                "metadata": {
                    "idempotency_key": node.idempotency_key,
                    "size": stat.st_size,
                    "mtime": stat.st_mtime,
                },
                "path": str(output),
            }

    def handler(node: AutomationNodeSnapshot, state: AutomationTaskState) -> bool:
        nonlocal calls
        calls += 1
        return True

    state = register_automation_task(
        "task-idempotent",
        _automation_snapshot(),
        adapter=IdempotentAdapter({"comic_page_image": handler}),
        plan=(
            AutomationNodeSnapshot(
                node_id="page-1",
                node_type="comic_page_image",
                chapter_key="chapter-1",
                asset_id="page-1",
                status="pending",
                idempotency_key="idem-page-1",
            ),
        ),
    )

    state = advance_automation(state.task_id)

    assert state.status == "completed"
    assert calls == 0
    assert state.nodes[0].status == "skipped"


@pytest.mark.parametrize(
    "candidate",
    [
        True,
        {"idempotency_key": "idem-page-1", "path": "missing-metadata.png", "metadata": {}},
    ],
)
def test_unverified_asset_candidate_never_skips_provider_call(tmp_path: Path, candidate: Any) -> None:
    calls = 0

    class UnverifiedAdapter(_TestAutomationAdapter):
        def get_existing_asset(self, node: AutomationNodeSnapshot, state: AutomationTaskState) -> Any:
            if candidate is True:
                return True
            return {**candidate, "path": str(tmp_path / candidate["path"])}

    def handler(node: AutomationNodeSnapshot, state: AutomationTaskState) -> bool:
        nonlocal calls
        calls += 1
        return True

    state = register_automation_task(
        f"task-unverified-{repr(candidate)}",
        _automation_snapshot(),
        adapter=UnverifiedAdapter({"comic_page_image": handler}),
        plan=(
            AutomationNodeSnapshot(
                node_id="page-1",
                node_type="comic_page_image",
                chapter_key="chapter-1",
                asset_id="page-1",
                status="pending",
                idempotency_key="idem-page-1",
            ),
        ),
    )

    state = advance_automation(state.task_id)

    assert state.status == "completed"
    assert calls == 1
    assert state.nodes[0].status == "succeeded"


def test_resume_target_survives_registration_and_only_retries_target() -> None:
    snapshot = _automation_snapshot()
    plan = tuple(build_automation_plan(snapshot.scope, "chapter-1", snapshot))
    target = AutomationRecoveryTarget(
        chapter_key="chapter-1",
        node_id=plan[1].node_id,
        reason="retryable_provider",
    )
    calls: list[str] = []

    def handler(node: AutomationNodeSnapshot, state: AutomationTaskState) -> bool:
        calls.append(node.node_id)
        return True

    state = register_automation_task(
        "task-resume-target",
        snapshot,
        adapter=_adapter({node.node_type: handler for node in plan}),
        plan=plan,
        result=AutomationTaskResult(
            chapter_cursor="chapter-1",
            completed_nodes=(plan[0].model_copy(update={"status": "succeeded"}),),
            recovery_targets=(target,),
        ),
    )

    assert state.chapter_cursor == "chapter-1"
    assert state.recovery_targets == (target,)
    state = advance_automation(state.task_id, recovery_target=target)

    assert state.status == "completed"
    assert plan[0].node_id not in calls
    assert calls[0] == plan[1].node_id


def test_cancel_flag_stops_after_current_external_call_without_losing_success() -> None:
    cancelled = False
    calls: list[str] = []

    def handler(node: AutomationNodeSnapshot, state: AutomationTaskState) -> bool:
        nonlocal cancelled
        calls.append(node.node_id)
        cancelled = True
        return True

    plan = (
        AutomationNodeSnapshot(
            node_id="page-1",
            node_type="comic_page_image",
            chapter_key="chapter-1",
            asset_id="page-1",
            status="pending",
            idempotency_key="idem-page-1",
        ),
        AutomationNodeSnapshot(
            node_id="page-2",
            node_type="comic_page_image",
            chapter_key="chapter-1",
            asset_id="page-2",
            status="pending",
            depends_on=("page-1",),
            idempotency_key="idem-page-2",
        ),
    )
    state = register_automation_task(
        "task-cancel",
        _automation_snapshot(),
        adapter=_adapter({"comic_page_image": handler}),
        plan=plan,
    )

    state = advance_automation(state.task_id, cancel_requested=lambda: cancelled)

    assert state.status == "paused_by_user"
    assert calls == ["page-1"]
    assert state.nodes[0].status == "succeeded"
    assert state.nodes[1].status == "pending"
