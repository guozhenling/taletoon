from datetime import UTC, datetime, timedelta

import pytest

from taletoon.db.models import PicturebookDeliveryVariant, PicturebookProject, WorkbenchTask
from taletoon.picturebook.fairy_tale_workbench import (
    build_source_summary,
    list_workbench_sources,
    paginate_sources,
    summarize_project,
)
from taletoon.picturebook.repositories import (
    archive_picturebook_project,
    hard_delete_picturebook_project,
    restore_picturebook_project,
)


def project(project_id: str, status: str, updated_at: datetime) -> PicturebookProject:
    return PicturebookProject(
        project_id=project_id,
        title=f"小红帽 - {project_id}",
        target_word="",
        generation_mode="fairy_tale_comic_v2",
        status=status,
        story_brief={"source_id": "red"},
        updated_at=updated_at,
    )


def test_source_status_precedence_and_completed_history() -> None:
    now = datetime.now(UTC)
    source = {"source_id": "red", "title_zh": "小红帽", "title_en": "Little Red Riding Hood", "aliases": ["Red"]}
    summary = build_source_summary(
        source,
        [project("failed", "failed", now - timedelta(minutes=1)), project("done", "video_ready", now)],
        [],
        [],
    )

    assert summary["status"] == "needs_attention"
    assert summary["pending_project_count"] == 1
    assert summary["completed_project_count"] == 1
    assert list_workbench_sources([summary], status="has_completed")["total"] == 1
    assert list_workbench_sources([summary], status="completed")["total"] == 0


def test_source_search_sort_and_server_pagination() -> None:
    sources = [
        {
            "source_id": "done",
            "title_zh": "灰姑娘",
            "title_en": "Cinderella",
            "aliases": [],
            "status": "completed",
            "recent_activity": "2026-08-06T00:00:00+00:00",
        },
        {
            "source_id": "pending",
            "title_zh": "小红帽",
            "title_en": "Little Red Riding Hood",
            "aliases": ["Red"],
            "status": "needs_attention",
            "recent_activity": "2026-08-05T00:00:00+00:00",
        },
        {
            "source_id": "new",
            "title_zh": "白雪公主",
            "title_en": "Snow White",
            "aliases": [],
            "status": "unmade",
            "recent_activity": None,
        },
    ]

    result = list_workbench_sources(sources, query="red", page=1, page_size=20)
    assert result["total"] == 1
    assert result["items"][0]["source_id"] == "pending"

    paged = list_workbench_sources(sources, page=1, page_size=20)
    assert [item["source_id"] for item in paged["items"]] == ["pending", "done", "new"]


def test_pagination_validates_page_size() -> None:
    with pytest.raises(ValueError, match="page_size"):
        paginate_sources([], page=1, page_size=10)


def test_archive_restore_and_hard_delete_are_project_scoped(db_session, tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    first = project("first", "video_ready", datetime.now(UTC))
    second = project("second", "draft", datetime.now(UTC))
    db_session.add_all([first, second])
    db_session.flush()
    first_dir = tmp_path / "outputs" / "picturebooks" / "first"
    second_dir = tmp_path / "outputs" / "picturebooks" / "second"
    first_dir.mkdir(parents=True)
    second_dir.mkdir(parents=True)
    (first_dir / "video.mp4").write_bytes(b"first")
    (second_dir / "video.mp4").write_bytes(b"second")

    archive_picturebook_project(db_session, first)
    assert first.status == "archived"
    restore_picturebook_project(db_session, first)
    assert first.status == "video_ready"

    hard_delete_picturebook_project(db_session, "first", first.title)
    assert db_session.query(PicturebookProject).filter_by(project_id="first").one_or_none() is None
    assert not first_dir.exists()
    assert second_dir.joinpath("video.mp4").read_bytes() == b"second"

    with pytest.raises(PermissionError):
        hard_delete_picturebook_project(db_session, "second", "wrong title")


def test_latest_success_supersedes_historical_failure_for_same_production_scope() -> None:
    now = datetime.now(UTC)
    project_row = project("completed", "draft", now)
    failed = WorkbenchTask(
        task_id="failed",
        task_type="picturebook_production_job",
        status="failed",
        stage="compose",
        input_payload={
            "project_id": "completed",
            "delivery_variant_id": "variant-en",
            "episode_no": 1,
            "production_stage": "compose",
        },
        input_summary={},
        submitted_at=now - timedelta(minutes=2),
        updated_at=now - timedelta(minutes=2),
    )
    succeeded = WorkbenchTask(
        task_id="succeeded",
        task_type="picturebook_production_job",
        status="succeeded",
        stage="completed",
        input_payload={
            "project_id": "completed",
            "delivery_variant_id": "variant-en",
            "episode_no": 1,
            "production_stage": "compose",
        },
        input_summary={},
        submitted_at=now - timedelta(minutes=1),
        updated_at=now - timedelta(minutes=1),
    )

    summary = summarize_project(project_row, [failed, succeeded], [])

    assert summary["pending"] is False
    assert summary["status"] == "completed"
    assert summary["completed"] is True


def test_language_progress_uses_quality_nodes_and_chinese_labels() -> None:
    now = datetime.now(UTC)
    project_row = project("language-status", "draft", now)
    variant = PicturebookDeliveryVariant(
        delivery_variant_id="variant-en",
        project_id="language-status",
        language="en",
        status="draft",
        config_hash="hash",
        output_manifest_json={
            "episodes": {
                "1": {
                    "nodes": {
                        "video_compose": {"node_type": "video_compose", "status": "succeeded"},
                        "subtitle_timeline": {"node_type": "subtitle_timeline", "status": "succeeded"},
                        "quality_check": {"node_type": "quality_check", "status": "succeeded"},
                    }
                }
            }
        },
    )

    summary = summarize_project(project_row, [], [variant])

    assert summary["english_progress"] == {"status": "completed", "label": "已完成", "current": 0, "total": 0}


def test_raw_draft_language_status_is_presented_in_chinese() -> None:
    now = datetime.now(UTC)
    project_row = project("draft-language-status", "draft", now)
    variant = PicturebookDeliveryVariant(
        delivery_variant_id="variant-zh",
        project_id="draft-language-status",
        language="zh",
        status="draft",
        config_hash="hash",
        output_manifest_json={},
    )

    summary = summarize_project(project_row, [], [variant])

    assert summary["chinese_progress"]["status"] == "draft"
    assert summary["chinese_progress"]["label"] == "草稿"
