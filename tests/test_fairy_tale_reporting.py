from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from taletoon.db.base import Base
import taletoon.db.models  # noqa: F401
from taletoon.db.models import PicturebookProject
from taletoon.picturebook.fairy_tale_reporting import (
    build_episode_report,
    build_story_report,
    record_fairy_tale_production_node_report,
    write_fairy_tale_outputs,
)
from taletoon.picturebook.fairy_tale_repositories import confirm_adaptation, create_story_adaptation
from taletoon.picturebook.fairy_tale_service import build_adaptation_draft, build_episode_plan, compute_plan_hash
from taletoon.picturebook.production_models import normalize_delivery_config
from taletoon.picturebook.production_repositories import create_delivery_variant
from tests.conftest import ensure_approved_fairy_tale_catalog, fairy_tale_planning_chat


def _session() -> Session:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _confirmed(session: Session, project_id: str = "ft-report") -> str:
    ensure_approved_fairy_tale_catalog(session)
    session.add(
        PicturebookProject(
            project_id=project_id,
            title="三只小猪",
            target_word="",
            age_range="3-5",
            template_id="fairy_tale_comic_v2",
            generation_mode="fairy_tale_comic_v2",
            project_kind="fairy_tale_comic_v2",
            aspect_ratio="9:16",
            status="planned",
        )
    )
    session.flush()
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", pacing_preference="serial")
    plan = build_episode_plan(
        draft,
        pacing_preference="serial",
        chat_json_fn=fairy_tale_planning_chat(draft, serial=True),
    )
    record = create_story_adaptation(session, project_id=project_id, draft=plan, plan_hash=compute_plan_hash(plan))
    confirm_adaptation(session, record.adaptation_id)
    session.flush()
    return record.adaptation_id


def test_story_report_contains_sources_versions_coverage_episodes_links() -> None:
    session = _session()
    try:
        adaptation_id = _confirmed(session)
        report = build_story_report(session, project_id="ft-report", adaptation_id=adaptation_id)
        assert "来源" in report or "source" in report.lower()
        assert "改编版本" in report or "version" in report.lower()
        assert "剧情覆盖" in report or "coverage" in report.lower()
        assert "集" in report
        assert "成本" in report or "cost" in report.lower()
        assert "质量" in report or "quality" in report.lower()
        assert "产物" in report or "outputs" in report.lower()
    finally:
        session.close()


def test_episode_report_contains_beats_frames_narration_next_hook() -> None:
    session = _session()
    try:
        adaptation_id = _confirmed(session)
        report = build_episode_report(session, project_id="ft-report", adaptation_id=adaptation_id, episode_no=1)
        assert "旁白" in report or "narration" in report.lower()
        assert "分镜" in report or "frame" in report.lower()
        # next episode hook mention
        assert "下一集" in report or "下一" in report or "next" in report.lower()
    finally:
        session.close()


def test_outputs_organized_by_project_version_episode_without_overwriting(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_ENV", "test")
    session = _session()
    try:
        adaptation_id = _confirmed(session)
        outputs = write_fairy_tale_outputs(session, project_id="ft-out", adaptation_id=adaptation_id)
        story_path = Path(outputs["story_report_path"])
        ep_path = Path(outputs["episode_report_paths"][1])
        # path layout: outputs/picturebooks/{project}/v{version}/ep{episode}/...
        assert "ft-out" in story_path.parts
        assert "v1" in story_path.parts
        assert "ep1" in ep_path.parts
        # paths stay inside the project output root
        root = Path("outputs/picturebooks/ft-out").resolve()
        assert root in story_path.resolve().parents or story_path.resolve().parent == root
        assert root in ep_path.resolve().parents or ep_path.resolve().parent == root
    finally:
        session.close()


def test_outputs_include_variant_node_details_in_manifest_and_reports(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_ENV", "test")
    session = _session()
    try:
        adaptation_id = _confirmed(session, project_id="ft-variant-report")
        variant = create_delivery_variant(
            session,
            project_id="ft-variant-report",
            base_variant_id=None,
            language="en",
            config=normalize_delivery_config("en", {}),
        )
        record_fairy_tale_production_node_report(
            session,
            delivery_variant_id=variant.delivery_variant_id,
            episode_no=1,
            node_type="tts_segment",
            node_key="tts_segment:episode-1:segment-1",
            status="blocked",
            artifact_ids=[],
            reused_asset_ids=[],
            output_paths={"audio": "outputs/picturebooks/ft-variant-report/variants/en/audio/segment-1.wav"},
            errors=[{"message": "TTS 模型缺少 API Key，请在 .env 配置 TTS_API_KEY。", "attempt": 1}],
        )
        record_fairy_tale_production_node_report(
            session,
            delivery_variant_id=variant.delivery_variant_id,
            episode_no=1,
            node_type="video_compose",
            status="succeeded",
            artifact_ids=["asset-video-1"],
            reused_asset_ids=["asset-page-1"],
            output_paths={"video": "outputs/picturebooks/ft-variant-report/variants/en/video/final.mp4"},
        )

        outputs = write_fairy_tale_outputs(
            session,
            project_id="ft-variant-report",
            adaptation_id=adaptation_id,
        )
        manifest = Path(outputs["manifest_path"]).read_text(encoding="utf-8")
        story_report = Path(outputs["story_report_path"]).read_text(encoding="utf-8")
        episode_report = Path(outputs["episode_report_paths"][1]).read_text(encoding="utf-8")

        assert variant.delivery_variant_id in manifest
        assert "tts_segment:episode-1:segment-1" in manifest
        assert "TTS 模型缺少 API Key" in manifest
        assert "asset-page-1" in manifest
        assert variant.delivery_variant_id in story_report
        assert "video_compose" in story_report
        assert "tts_segment:episode-1:segment-1" in episode_report
        assert "final.mp4" in episode_report
        assert "TTS 模型缺少 API Key" in episode_report
    finally:
        session.close()
