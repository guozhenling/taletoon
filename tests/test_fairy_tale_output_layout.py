from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from taletoon.db.base import Base
import taletoon.db.models  # noqa: F401
from taletoon.db.models import PicturebookProject
from taletoon.picturebook.fairy_tale_reporting import write_fairy_tale_outputs
from taletoon.picturebook.fairy_tale_repositories import confirm_adaptation, create_story_adaptation
from taletoon.picturebook.fairy_tale_service import build_adaptation_draft, build_episode_plan, compute_plan_hash
from tests.conftest import ensure_approved_fairy_tale_catalog, fairy_tale_planning_chat


def _session() -> Session:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _confirmed(session: Session, project_id: str = "ft-layout") -> str:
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


def test_output_layout_is_project_version_episode_and_does_not_overwrite(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_ENV", "test")
    session = _session()
    try:
        adaptation_id = _confirmed(session)
        out1 = write_fairy_tale_outputs(session, project_id="ft-layout", adaptation_id=adaptation_id)
        ep1_before = Path(out1["episode_report_paths"][1]).read_text(encoding="utf-8")
        # second call (same version) must not clobber: a v1 re-run keeps the same files but
        # a NEW version writes under v2, leaving v1 intact.
        from taletoon.picturebook.fairy_tale_repositories import confirm_adaptation, create_story_adaptation
        from taletoon.picturebook.fairy_tale_service import (
            build_adaptation_draft,
            build_episode_plan,
            compute_plan_hash,
        )

        draft2 = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", pacing_preference="serial")
        plan2 = build_episode_plan(
            draft2,
            pacing_preference="serial",
            chat_json_fn=fairy_tale_planning_chat(draft2, serial=True),
        )
        rec2 = create_story_adaptation(session, project_id="ft-layout", draft=plan2, plan_hash=compute_plan_hash(plan2))
        confirm_adaptation(session, rec2.adaptation_id)
        session.flush()
        out2 = write_fairy_tale_outputs(session, project_id="ft-layout", adaptation_id=rec2.adaptation_id)
        # v1 files still present and unchanged
        assert Path(out1["episode_report_paths"][1]).read_text(encoding="utf-8") == ep1_before
        # v2 writes to a different version dir
        assert "v2" in Path(out2["story_report_path"]).parts
        assert Path(out1["story_report_path"]).parts[-3:] == ("v1", "reports", "story-report.md")
        assert Path(out1["episode_report_paths"][1]).parts[-4:] == ("v1", "ep1", "reports", "episode-report.md")
    finally:
        session.close()


def test_all_paths_inside_output_root(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_ENV", "test")
    session = _session()
    try:
        adaptation_id = _confirmed(session)
        outputs = write_fairy_tale_outputs(session, project_id="ft-roots", adaptation_id=adaptation_id)
        root = Path("outputs/picturebooks/ft-roots").resolve()
        for key in ("story_report_path", "manifest_path"):
            p = Path(outputs[key]).resolve()
            assert root == p or root in p.parents
        for p in outputs["episode_report_paths"].values():
            pr = Path(p).resolve()
            assert root == pr or root in pr.parents
        assert Path(outputs["story_report_path"]).name == "story-report.md"
        assert Path(outputs["episode_report_paths"][1]).name == "episode-report.md"
    finally:
        session.close()


def test_episode_output_namespace_is_version_and_episode_scoped(tmp_path, monkeypatch) -> None:
    from taletoon.picturebook.video_composer import compose_picturebook_video

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_ENV", "test")
    session = _session()
    try:
        adaptation_id = _confirmed(session, project_id="ft-video-layout")
        # The composer reaches this injected runner only after images/audio exist; this asserts the
        # public namespace contract without invoking ffmpeg.
        from taletoon.picturebook.image_pipeline import generate_picturebook_images
        from taletoon.picturebook.tts_client import generate_picturebook_tts

        assert "output_relative_dir" in compose_picturebook_video.__code__.co_varnames
        assert "output_relative_dir" in generate_picturebook_images.__code__.co_varnames
        assert "output_relative_dir" in generate_picturebook_tts.__code__.co_varnames
        outputs = write_fairy_tale_outputs(session, project_id="ft-video-layout", adaptation_id=adaptation_id)
        assert "v1" in outputs["output_dir"]
        assert "ep1" in outputs["episode_report_paths"][1]
    finally:
        session.close()
