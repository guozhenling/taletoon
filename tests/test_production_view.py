"""Production view model, plain-language issues, task center summaries and their routes."""

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
import pytest

from taletoon.db.models import PicturebookProductionNode, WorkbenchTask, WorkbenchTaskEvent
from taletoon.db.session import session_scope
from taletoon.picturebook.production_view import build_production_view
from taletoon.workbench.issue_catalog import explain_failure
from taletoon.workbench.task_summaries import list_task_summaries

T0 = datetime(2026, 12, 12, 4, 0, tzinfo=UTC)


@pytest.fixture
def db(tmp_path, monkeypatch):
    url = f"sqlite+pysqlite:///{tmp_path / 'view.sqlite'}"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", url)
    return url


def _task(session, task_id="job1", *, status="paused", task_type="picturebook_production_job", **extra):
    task = WorkbenchTask(
        task_id=task_id,
        task_type=task_type,
        status=status,
        stage=extra.pop("stage", "comic_page_image"),
        input_payload=extra.pop("input_payload", {"source_id": "ali_cogia"}),
        input_summary={},
        submitted_at=T0,
        started_at=T0,
        updated_at=T0 + timedelta(minutes=30),
        **extra,
    )
    session.add(task)
    return task


def _node(session, key, node_type, status="pending", reason=None, artifacts=None, task_id="job1"):
    session.add(
        PicturebookProductionNode(
            parent_task_id=task_id,
            delivery_variant_id="v1",
            node_key=key,
            node_type=node_type,
            status=status,
            idempotency_key=key,
            blocked_reason=reason,
            artifact_ids_json=artifacts or [],
        )
    )


def _graph(session, *, failing="channel_intro"):
    _node(session, "story_plan:ep", "story_plan", "succeeded")
    _node(session, "character_design:ep", "character_design", "succeeded")
    _node(session, "cover:ep", "cover_generation", "succeeded")
    for page in range(3):
        _node(session, f"page_image:ep:{page}", "comic_page_image")
    _node(session, "channel_intro:ep", "channel_intro", "blocked", "unknown Odyssey chapter ali_cogia")
    for lang in ("en", "zh"):
        _node(
            session, f"subtitle_timeline:ep:{lang}", "subtitle_timeline", "blocked", f"依赖节点 {failing}:ep 未成功：x"
        )
        _node(session, f"video_compose:ep:{lang}", "video_compose", "blocked", "依赖节点 x 未成功：x")
        _node(session, f"quality_check:ep:{lang}", "quality_check", "blocked", "依赖节点 x 未成功：x")


def test_root_cause_is_one_issue_and_dependents_are_waiting(db) -> None:
    with session_scope(db) as session:
        _task(
            session,
            error_payload={
                "failure": {
                    "node_key": "channel_intro:ep",
                    "node_type": "channel_intro",
                    "message": "unknown Odyssey chapter ali_cogia",
                }
            },
        )
        _graph(session)
        session.flush()
        view = build_production_view(session, "job1")

    stages = {row["key"]: row["status"] for row in view["stages"]}
    assert view["state"] == "attention"
    assert stages == {
        "plan": "done",
        "characters": "done",
        "cover": "done",
        "pages": "waiting",
        "intro": "attention",
        "video": "waiting",
    }
    assert view["headline"]["title"] == "停在了片头与字幕"
    assert view["issue"]["title"] == "频道片头没能生成"
    assert view["issue"]["failed_steps"] == 1  # 6 dependants are not counted as failures
    assert view["issue"]["waiting_stages"] == ["合成与质检"]
    assert view["issue"]["technical"]["step"] == "channel_intro:ep"
    assert view["actions"] == {"pause": False, "continue": True, "cancel": True}


def test_running_headline_names_the_page_being_drawn(db) -> None:
    with session_scope(db) as session:
        _task(session, status="running")
        _node(session, "story_plan:ep", "story_plan", "succeeded")
        _node(session, "page_image:ep:0", "comic_page_image", "succeeded", artifacts=["asset_p1"])
        _node(session, "page_image:ep:1", "comic_page_image", "running")
        _node(session, "page_image:ep:2", "comic_page_image")
        session.flush()
        view = build_production_view(session, "job1")

    assert view["state"] == "running"
    assert view["headline"]["title"] == "正在绘制漫画页 · 第 2/3 页"
    assert [page["status"] for page in view["pages"]] == ["done", "active", "waiting"]
    assert view["pages"][0]["image_url"] == "/picturebooks/assets/asset_p1/file"
    assert view["actions"]["pause"] and not view["actions"]["continue"]
    assert view["issue"] is None


def test_done_view_offers_files_and_full_progress(db) -> None:
    with session_scope(db) as session:
        _task(session, status="succeeded", finished_at=T0 + timedelta(hours=1))
        for lang in ("en", "zh"):
            _node(session, f"video_compose:ep:{lang}", "video_compose", "succeeded", artifacts=[f"mp4_{lang}"])
            _node(session, f"subtitle_timeline:ep:{lang}", "subtitle_timeline", "succeeded", artifacts=[f"srt_{lang}"])
            _node(session, f"quality_check:ep:{lang}", "quality_check", "succeeded")
        session.flush()
        view = build_production_view(session, "job1")

    assert view["state"] == "done" and view["progress"] == 100
    assert view["outputs"][0] == {
        "language": "en",
        "name": "英文版视频",
        "name_en": "English video",
        "ready": True,
        "video_url": "/picturebooks/assets/mp4_en/file",
        "subtitle_url": "/picturebooks/assets/srt_en/file",
    }
    assert not any(view["actions"].values())


def test_elapsed_time_counts_working_time_not_idle_pauses(db) -> None:
    with session_scope(db) as session:
        _task(session)
        for minute in (0, 5, 9, 300, 302):  # a 4.8-hour pause between 9 and 300
            session.add(
                WorkbenchTaskEvent(
                    task_id="job1",
                    timestamp=T0 + timedelta(minutes=minute),
                    level="info",
                    stage="x",
                    message="生产任务已恢复",
                )
            )
        session.flush()
        view = build_production_view(session, "job1")
    assert view["times"]["elapsed_seconds"] == (5 + 4 + 10 + 2) * 60


def test_activity_reads_as_milestones(db) -> None:
    with session_scope(db) as session:
        _task(session)
        msgs = [
            ("已完成 page_image:ep:0", "comic_page_image"),
            ("已完成 page_image:ep:1", "comic_page_image"),
            ("开始执行 channel_intro:ep", "channel_intro"),
            ("channel_intro:ep 执行失败：image_canvas_profile_missing", "comic_page_image"),
            ("subtitle_timeline:ep:en 已因依赖失败而阻塞", "subtitle_timeline"),
        ]
        for index, (message, node_type) in enumerate(msgs):
            session.add(
                WorkbenchTaskEvent(
                    task_id="job1",
                    timestamp=T0 + timedelta(seconds=index),
                    level="info",
                    stage="x",
                    message=message,
                    details={"node_type": node_type},
                )
            )
        session.flush()
        view = build_production_view(session, "job1")
    assert [row["text"] for row in view["activity"]] == ["漫画页失败：还没有设置图片尺寸", "漫画页完成 · 2 项"]


@pytest.mark.parametrize(
    ("message", "kwargs", "code"),
    [
        ("image_canvas_profile_missing", {}, "image_canvas_missing"),
        ("LLM_API_KEY 未配置，无法调用 LLM。请在 .env 设置 LLM_API_KEY。", {}, "model_key_missing"),
        ("HTTP 403 from Google TTS: API key not valid", {"node_type": "tts_segment"}, "model_auth"),
        ("LLM 请求失败：The read operation timed out", {}, "model_timeout"),
        ("rate limit exceeded", {}, "model_rate_limit"),
        ("HTTP 503 from upstream", {}, "model_unavailable"),
        ("角色图片审核不可用", {}, "multimodal_missing"),
        ("something new", {}, "unknown"),
    ],
)
def test_issue_catalog(message, kwargs, code) -> None:
    issue = explain_failure(message, **kwargs)
    assert issue.code == code and issue.title and issue.steps


def test_multimodal_401_on_a_page_points_at_the_multimodal_key() -> None:
    issue = explain_failure("Multimodal provider returned 401: {}", node_type="comic_page_image")
    assert issue.code == "model_auth" and "MULTIMODAL_API_KEY" in issue.steps[0]


def test_mimo_401_on_a_page_points_at_the_multimodal_key() -> None:
    issue = explain_failure(
        'Mimo provider returned 401: {"error": {"message": "Invalid API Key"}}', node_type="comic_page_image"
    )
    assert issue.code == "model_auth"
    assert "MULTIMODAL_API_KEY" in issue.steps[0] and issue.title.startswith("多模态模型")


def test_model_not_available_points_at_the_model_name() -> None:
    issue = explain_failure(
        'Multimodal provider returned 404: {"error":{"code":"model_not_found","message":"Model \\"x\\" is not available for this group"}}',
        node_type="comic_page_image",
    )
    assert issue.code == "model_unavailable_name"
    assert "MULTIMODAL_MODEL" in issue.steps[0] and "看图" in issue.steps[0]


def test_short_tasks_offer_retry_and_production_offers_continue() -> None:
    assert explain_failure("timed out", task_type="story_library_review").action == "retry"
    assert explain_failure("timed out", task_type="picturebook_production_job").action == "continue"
    auth = explain_failure("HTTP 401 Unauthorized", node_type="tts_segment")
    assert "TTS_API_KEY" in auth.steps[0] and auth.settings_link


def test_task_center_groups_and_a_later_run_supersedes_an_old_failure(db) -> None:
    with session_scope(db) as session:
        _task(
            session,
            "r1",
            status="failed",
            task_type="story_library_review",
            stage="validating",
            input_payload={"story_id": "s1"},
            error_message="LLM_API_KEY 未配置",
        )
        newer = _task(
            session,
            "r2",
            status="succeeded",
            task_type="story_library_review",
            stage="completed",
            input_payload={"story_id": "s1"},
        )
        newer.submitted_at = T0 + timedelta(hours=1)
        _task(
            session,
            "r3",
            status="failed",
            task_type="story_library_review",
            stage="validating",
            input_payload={"story_id": "s2"},
            error_message="The read operation timed out",
        )
        _task(
            session,
            "job1",
            error_payload={
                "failure": {
                    "node_key": "channel_intro:ep",
                    "node_type": "channel_intro",
                    "message": "unknown Odyssey chapter x",
                }
            },
        )
        _graph(session)
        session.flush()
        summary = list_task_summaries(session)

    attention = {row["task_id"]: row for row in summary["attention"]}
    assert set(attention) == {"r3", "job1"}
    assert attention["r3"]["issue"]["code"] == "model_timeout"
    assert attention["r3"]["actions"]["retry"] and attention["r3"]["retry_url"] == "/story-library/items/s2/review"
    assert attention["job1"]["url"] == "/picturebooks/productions/job1/view"
    assert {row["task_id"]: row["state"] for row in summary["history"]} == {"r2": "done", "r1": "superseded"}


def test_routes(db, monkeypatch) -> None:
    from taletoon.api.main import create_app
    from taletoon.workbench import runner as runner_module

    with session_scope(db) as session:
        _task(
            session,
            error_payload={
                "failure": {
                    "node_key": "channel_intro:ep",
                    "node_type": "channel_intro",
                    "message": "unknown Odyssey chapter x",
                }
            },
        )
        _graph(session)
    calls = []
    monkeypatch.setattr(
        runner_module.runner, "retry_picturebook_production_job", lambda task_id: calls.append(("retry", task_id))
    )
    monkeypatch.setattr(
        runner_module.runner, "resume_picturebook_production_job", lambda task_id: calls.append(("resume", task_id))
    )
    client = TestClient(create_app())

    assert client.get("/picturebooks/productions/job1").json()["state"] == "attention"
    assert client.get("/picturebooks/productions/nope").status_code == 404
    assert client.post("/picturebooks/productions/job1/continue").status_code == 200
    assert calls == [("retry", "job1")]  # failed steps exist, so continue retries them
    page = client.get("/picturebooks/productions/job1/view")
    assert page.status_code == 200 and "data-production-page" in page.text
    assert client.get("/workbench/task-summaries").json()["counts"]["attention"] == 1


def test_task_center_rows_do_not_use_the_shared_inspect_hooks() -> None:
    """Regression: rows marked data-task-row were captured by the shared click
    handler in ui/scripts.py, which cancels the click to open its drawer, so
    the row's Open link did nothing."""
    from taletoon.api.pages import task_center_page

    own = task_center_page._BODY + task_center_page._JS
    assert "data-task-row" not in own
    assert "data-inspect-task" not in own


def test_rejected_character_review_is_explained_with_the_reviewers_reasons() -> None:
    message = (
        '角色图片审核未通过：[{"panel_no": 4, "required_character_ids": ["c2", "c3"], "missing_character_ids": [], '
        '"wrong_character_ids": [], "identity_match": false, "reference_adherence": false, '
        '"reason": "女子c3的服装颜色由参考图的蓝绿色变为浅蓝色，且头纱样式与参考图不一致，身份匹配失败。"}]'
    )
    issue = explain_failure(message, node_type="comic_page_image")
    assert issue.code == "character_review_rejected"
    assert "第 4 格" in issue.explanation and "蓝绿色" in issue.explanation
    assert "panel 4" in issue.explanation_en
    assert issue.action == "continue"


def test_rejected_page_can_be_viewed_accepted_or_redrawn(db, monkeypatch) -> None:
    from io import BytesIO

    from PIL import Image

    from taletoon.api.main import create_app
    from taletoon.picturebook import page_review_decisions
    from taletoon.workbench import runner as runner_module

    reason = '角色图片审核未通过：[{"panel_no": 4, "reason": "头巾样式不一致"}]'
    with session_scope(db) as session:
        _task(
            session,
            input_payload={"source_id": "ali_cogia", "project_id": "proj1"},
            error_payload={
                "failure": {"node_key": "page_image:ep:2", "node_type": "comic_page_image", "message": reason}
            },
        )
        _node(session, "page_image:ep:2", "comic_page_image", "blocked", reason)
    png = BytesIO()
    Image.new("RGB", (16, 9), "white").save(png, format="PNG")
    page_review_decisions.record_rejection("proj1", "page_image:ep:2", png.getvalue(), [{"panel_no": 4}])
    calls = []
    monkeypatch.setattr(runner_module.runner, "retry_picturebook_production_job", lambda task_id: calls.append(task_id))
    client = TestClient(create_app())

    issue = client.get("/picturebooks/productions/job1").json()["issue"]
    assert issue["code"] == "character_review_rejected" and issue["action_label"] == "重画这一页"
    image = client.get(issue["review_decision"]["image_url"])
    assert image.status_code == 200 and image.headers["content-type"] == "image/png"

    assert client.post("/picturebooks/productions/job1/pages/accept").status_code == 200
    assert page_review_decisions.load_decision("proj1", "page_image:ep:2")["accepted"] is True
    assert client.post("/picturebooks/productions/job1/pages/redraw").status_code == 200
    assert page_review_decisions.load_decision("proj1", "page_image:ep:2") is None
    assert calls == ["job1", "job1"]
    assert client.post("/picturebooks/productions/job1/pages/redraw").status_code == 409  # nothing left to decide


def test_a_job_stopped_by_an_error_no_step_owns_still_explains_itself(db) -> None:
    with session_scope(db) as session:
        _task(
            session,
            status="failed",
            error_payload={"type": "ValueError", "detail": "cannot transition node from succeeded to running"},
        )
        _node(session, "video:zh", "video_compose", "running")
        _node(session, "qc:zh", "quality_check", "pending")
        session.flush()
        view = build_production_view(session, "job1")

    assert view["issue"] is not None
    assert view["issue"]["title"] == "同一个步骤被执行了两次"
    assert view["actions"]["continue"] is True
