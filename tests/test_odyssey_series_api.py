from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from taletoon.api.fairy_tale_routes import router
from taletoon.db.models import (
    FairyTaleCharacterDesignSheet,
    FairyTaleVisualVersion,
    PicturebookDeliveryVariant,
    PicturebookProductionNode,
    PicturebookProject,
    StoryAdaptationRecord,
    StoryEpisodeRecord,
    StoryLibrarySeries,
)
from taletoon.db.session import session_scope
from taletoon.db.workbench_repositories import create_workbench_task
from taletoon.story_library.odyssey_catalog import get_odyssey_chapter
from taletoon.story_library.seed_service import seed_public_domain_catalog
from taletoon.story_library.series_repositories import ensure_chapter_run


def _client(tmp_path, monkeypatch) -> tuple[TestClient, str]:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'odyssey-api.sqlite'}"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", database_url)
    app = FastAPI()
    app.include_router(router)
    return TestClient(app), database_url


def _seed_chapter(
    session,
    *,
    series_id: str,
    chapter_key: str,
    adaptation_id: str,
    visual_version_id: str,
    ready_for_production: bool = False,
) -> str:
    session.add(
        StoryAdaptationRecord(
            adaptation_id=adaptation_id,
            project_id="project-odyssey",
            source_id=chapter_key,
            version=1,
            status="confirmed",
            plan_hash=f"plan-{chapter_key}",
            is_current=True,
            quality_result_json={"blocked": False, "issues": []},
        )
    )
    session.add(
        StoryEpisodeRecord(
            episode_id=f"episode-{chapter_key}",
            adaptation_id=adaptation_id,
            episode_no=1,
            title=chapter_key,
            start_story_beat_id="beat-1",
            end_story_beat_id="beat-1",
            summary=chapter_key,
            opening_state_json={},
            closing_state_json={},
            narrative_beat_ids_json=["beat-1"],
            ending_type="phase_resolution",
            is_final_episode=True,
            estimated_cost_json={},
            episode_hash=f"hash-{chapter_key}",
            status="confirmed",
        )
    )
    session.add(
        FairyTaleVisualVersion(
            visual_version_id=visual_version_id,
            project_id="project-odyssey",
            adaptation_id=adaptation_id,
            version_no=1,
            style_preset="ancient_greek_epic_comic_v1",
            status="approved",
            design_spec_json={},
        )
    )
    run = ensure_chapter_run(
        session,
        series_id=series_id,
        chapter_key=chapter_key,
        project_id="project-odyssey",
    )
    if ready_for_production:
        chapter = get_odyssey_chapter(chapter_key)
        for index, required in enumerate(chapter.required_forms, start=1):
            session.add(
                FairyTaleCharacterDesignSheet(
                    sheet_id=f"{chapter_key}-sheet-{index}",
                    visual_version_id=visual_version_id,
                    character_id=required[0],
                    form_key=required[1],
                    is_recurring=True,
                    design_spec_json={"stub": True},
                    asset_ids_json={"sheet": f"asset-{chapter_key}-{index}"},
                    status="approved",
                )
            )
    return run.run_id


def _seed_api_data(
    database_url: str,
    *,
    ready_for_production: bool = False,
) -> tuple[str, str, str]:
    with session_scope(database_url) as session:
        seed_public_domain_catalog(session)
        series = session.query(StoryLibrarySeries).filter_by(series_key="odyssey").one()
        series.project_id = "project-odyssey"
        session.add(
            PicturebookProject(
                project_id="project-odyssey",
                title="奥德赛",
                target_word="",
                generation_mode="fairy_tale_comic_v2",
                project_kind="fairy_tale_comic_v2",
                story_brief={"source_id": "odyssey-04"},
            )
        )
        waiting_run_id = _seed_chapter(
            session,
            series_id=series.series_id,
            chapter_key="odyssey-04",
            adaptation_id="adaptation-04",
            visual_version_id="visual-04",
            ready_for_production=ready_for_production,
        )
        completed_run_id = _seed_chapter(
            session,
            series_id=series.series_id,
            chapter_key="odyssey-12",
            adaptation_id="adaptation-12",
            visual_version_id="visual-12",
            ready_for_production=ready_for_production,
        )
        waiting = (
            session.query(
                type(
                    ensure_chapter_run(
                        session,
                        series_id=series.series_id,
                        chapter_key="odyssey-04",
                        project_id="project-odyssey",
                    )
                )
            )
            .filter_by(run_id=waiting_run_id)
            .one()
        )
        waiting.status = "production" if ready_for_production else "waiting_character_review"
        completed = session.query(type(waiting)).filter_by(run_id=completed_run_id).one()
        completed.status = "production" if ready_for_production else "completed"
        if ready_for_production:
            waiting.visual_version_id = "visual-04"
            waiting.episode_id = "episode-odyssey-04"
            completed.visual_version_id = "visual-12"
            completed.episode_id = "episode-odyssey-12"
        return series.series_id, waiting_run_id, completed_run_id


def test_overview_filters_status_and_continue_returns_first_gate(tmp_path, monkeypatch) -> None:
    client, database_url = _client(tmp_path, monkeypatch)
    series_id, _, _ = _seed_api_data(database_url)

    response = client.get(
        f"/picturebooks/fairy-tale-series/{series_id}/overview",
        params={"status": "waiting_character_review"},
    )

    assert response.status_code == 200, response.text
    assert [item["chapter_key"] for item in response.json()["chapters"]] == ["odyssey-04"]
    continued = client.post(f"/picturebooks/fairy-tale-series/{series_id}/chapters/odyssey-04/continue")
    assert continued.status_code == 200, continued.text
    assert continued.json()["target"]["stage"] == "character_preparation"


def test_series_chapter_storyboard_returns_saved_plan_for_shared_project(tmp_path, monkeypatch) -> None:
    client, database_url = _client(tmp_path, monkeypatch)
    series_id, _, _ = _seed_api_data(database_url)
    with session_scope(database_url) as session:
        episode = session.query(StoryEpisodeRecord).filter_by(episode_id="episode-odyssey-04").one()
        episode.ending_type = "final_resolution"

    response = client.get(f"/picturebooks/fairy-tale-series/{series_id}/chapters/odyssey-04/storyboard")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ready"] is True
    assert payload["chapter_key"] == "odyssey-04"
    assert payload["adaptation_id"] == "adaptation-04"
    assert payload["plan_hash"]
    assert isinstance(payload["story_map"], list)
    assert isinstance(payload["episodes"], list)


def test_series_storyboard_accept_uses_chapter_source_when_project_source_is_empty(tmp_path, monkeypatch) -> None:
    client, database_url = _client(tmp_path, monkeypatch)
    series_id, _, _ = _seed_api_data(database_url)
    with session_scope(database_url) as session:
        project = session.query(PicturebookProject).filter_by(project_id="project-odyssey").one()
        project.story_brief = {}
        session.query(StoryEpisodeRecord).filter_by(
            episode_id="episode-odyssey-04"
        ).one().ending_type = "final_resolution"

    restored = {}

    def restore_source_context(session, payload, source_id, source_version_id):  # noqa: ANN001
        restored["source_id"] = source_id
        return SimpleNamespace(fidelity_result={"production_eligible": True})

    monkeypatch.setattr("taletoon.api.fairy_tale_routes._restore_source_context", restore_source_context)
    monkeypatch.setattr("taletoon.api.fairy_tale_routes.evaluate_adaptation_quality", lambda draft: {"blocked": False})
    monkeypatch.setattr("taletoon.api.fairy_tale_routes.review_plan", lambda draft: SimpleNamespace(blocked=False))
    monkeypatch.setattr(
        "taletoon.api.fairy_tale_routes.confirm_adaptation",
        lambda session, adaptation_id, quality_result: SimpleNamespace(
            adaptation_id=adaptation_id, version=2, status="confirmed", plan_hash="plan-odyssey-04"
        ),
    )

    response = client.post(
        "/picturebooks/project-odyssey/storyboard/accept",
        json={"adaptation_id": "adaptation-04", "plan_hash": "plan-odyssey-04"},
    )

    assert response.status_code == 200, response.text
    assert restored["source_id"] == "odyssey-04"


def test_fresh_seeded_series_continue_returns_trackable_setup_task(tmp_path, monkeypatch) -> None:
    client, database_url = _client(tmp_path, monkeypatch)
    with session_scope(database_url) as session:
        seed_public_domain_catalog(session)
        series_id = session.query(StoryLibrarySeries).filter_by(series_key="odyssey").one().series_id

    submitted = {}

    def submit_setup(**kwargs):
        submitted.update(kwargs)
        return {"task_id": "setup-task-1", "status": "queued", "task_type": "series_project_setup"}

    monkeypatch.setattr("taletoon.api.fairy_tale_routes.runner.submit_series_chapter_setup", submit_setup)
    response = client.post(f"/picturebooks/fairy-tale-series/{series_id}/chapters/odyssey-04/continue")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["target"]["stage"] == "project_setup"
    assert payload["target"]["series_id"] == series_id
    assert payload["target"]["chapter_key"] == "odyssey-04"
    assert payload["target"]["project_id"]
    assert payload["target"]["next_action"]
    assert payload["task"]["task_id"] == "setup-task-1"
    assert submitted == {"series_id": series_id, "chapter_key": "odyssey-04"}


def test_fresh_continue_commits_project_before_task_submit(tmp_path, monkeypatch) -> None:
    client, database_url = _client(tmp_path, monkeypatch)
    with session_scope(database_url) as session:
        seed_public_domain_catalog(session)
        series_id = session.query(StoryLibrarySeries).filter_by(series_key="odyssey").one().series_id

    def submit_setup(**kwargs):
        # Mirror the real runner's second-session task insert.  This must not
        # contend with the session that provisions the shared project.
        with session_scope(database_url) as session:
            create_workbench_task(
                session,
                task_id="setup-task-transaction-boundary",
                task_type="series_project_setup",
                input_payload=kwargs,
                input_summary=kwargs,
            )
        return {
            "task_id": "setup-task-transaction-boundary",
            "status": "queued",
            "task_type": "series_project_setup",
        }

    monkeypatch.setattr("taletoon.api.fairy_tale_routes.runner.submit_series_chapter_setup", submit_setup)
    response = client.post(f"/picturebooks/fairy-tale-series/{series_id}/chapters/odyssey-04/continue")

    assert response.status_code == 200, response.text
    assert response.json()["task"]["task_id"] == "setup-task-transaction-boundary"


def test_repeated_fresh_continue_is_idempotent_for_setup_task(tmp_path, monkeypatch) -> None:
    client, database_url = _client(tmp_path, monkeypatch)
    with session_scope(database_url) as session:
        seed_public_domain_catalog(session)
        series_id = session.query(StoryLibrarySeries).filter_by(series_key="odyssey").one().series_id

    calls = []

    def submit_setup(**kwargs):
        calls.append(kwargs)
        return {"task_id": "setup-task-1", "status": "queued", "task_type": "series_project_setup"}

    monkeypatch.setattr("taletoon.api.fairy_tale_routes.runner.submit_series_chapter_setup", submit_setup)
    first = client.post(f"/picturebooks/fairy-tale-series/{series_id}/chapters/odyssey-04/continue")
    second = client.post(f"/picturebooks/fairy-tale-series/{series_id}/chapters/odyssey-04/continue")

    assert first.status_code == second.status_code == 200
    assert first.json()["target"]["project_id"] == second.json()["target"]["project_id"]
    assert len(calls) == 2


def test_setup_task_failure_is_explicit_and_retryable(tmp_path, monkeypatch) -> None:
    client, database_url = _client(tmp_path, monkeypatch)
    with session_scope(database_url) as session:
        seed_public_domain_catalog(session)
        series_id = session.query(StoryLibrarySeries).filter_by(series_key="odyssey").one().series_id

    def fail_setup(**_kwargs):
        raise ValueError("chapter source planning failed")

    monkeypatch.setattr("taletoon.api.fairy_tale_routes.runner.submit_series_chapter_setup", fail_setup)
    response = client.post(f"/picturebooks/fairy-tale-series/{series_id}/chapters/odyssey-04/continue")

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "series_project_setup_failed"
    assert response.json()["detail"]["retryable"] is True


def test_series_key_resolves_for_overview_continue_and_character_preparation(tmp_path, monkeypatch) -> None:
    client, database_url = _client(tmp_path, monkeypatch)
    _seed_api_data(database_url)

    overview = client.get("/picturebooks/fairy-tale-series/odyssey/overview")
    assert overview.status_code == 200, overview.text
    assert overview.json()["series_key"] == "odyssey"
    assert len(overview.json()["chapters"]) == 12
    assert {chapter["chapter_key"] for chapter in overview.json()["chapters"]} >= {"odyssey-04", "odyssey-12"}

    continued = client.post("/picturebooks/fairy-tale-series/odyssey/chapters/odyssey-04/continue")
    assert continued.status_code == 200, continued.text
    assert continued.json()["target"]["series_id"] != "odyssey"

    preparation = client.get("/picturebooks/fairy-tale-series/odyssey/chapters/odyssey-04/character-preparation")
    assert preparation.status_code == 200, preparation.text
    assert preparation.json()["series_id"] == overview.json()["series_id"]


def test_series_key_visual_version_endpoint_keeps_chapter_validation(tmp_path, monkeypatch) -> None:
    client, database_url = _client(tmp_path, monkeypatch)
    _seed_api_data(database_url)

    response = client.post(
        "/picturebooks/fairy-tale-series/odyssey/chapters/odyssey-04/visual-version",
        json={"visual_version_id": "visual-04"},
    )

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "missing_character_forms"


def test_api_continuations_keep_one_shared_project_and_chapter_specific_targets_and_events(
    tmp_path,
    monkeypatch,
) -> None:
    client, database_url = _client(tmp_path, monkeypatch)
    series_id, _, _ = _seed_api_data(database_url, ready_for_production=True)
    submitted: list[dict] = []

    def stub_submit(**kwargs):
        submitted.append(dict(kwargs))
        return {"task_id": f"stub-task-{len(submitted)}", "task_type": kwargs["task_type"]}

    monkeypatch.setattr(
        "taletoon.api.fairy_tale_routes.runner._submit",
        stub_submit,
    )

    responses = [
        client.post(f"/picturebooks/fairy-tale-series/{series_id}/chapters/{chapter_key}/continue")
        for chapter_key in ("odyssey-04", "odyssey-12")
    ]

    assert [response.status_code for response in responses] == [200, 200]
    payloads = [response.json() for response in responses]
    assert [payload["target"]["chapter_key"] for payload in payloads] == ["odyssey-04", "odyssey-12"]
    assert {payload["target"]["project_id"] for payload in payloads} == {"project-odyssey"}
    assert [payload["task"]["task_id"] for payload in payloads] == ["stub-task-1", "stub-task-2"]

    assert [item["input_payload"]["project_id"] for item in submitted] == [
        "project-odyssey",
        "project-odyssey",
    ]
    assert [item["input_payload"]["chapter_key"] for item in submitted] == [
        "odyssey-04",
        "odyssey-12",
    ]
    assert submitted[0]["input_payload"]["chapter_run_id"] != submitted[1]["input_payload"]["chapter_run_id"]
    assert submitted[0]["input_payload"]["episode_id"] != submitted[1]["input_payload"]["episode_id"]
    assert submitted[0]["input_payload"]["visual_version_id"] != submitted[1]["input_payload"]["visual_version_id"]
    assert [item["kickoff_details"]["chapter_key"] for item in submitted] == [
        "odyssey-04",
        "odyssey-12",
    ]
    assert [item["kickoff_details"]["chapter_run_id"] for item in submitted] == [
        item["input_payload"]["chapter_run_id"] for item in submitted
    ]


def test_character_preparation_is_chapter_scoped_and_visual_migration_reports_missing_forms(
    tmp_path,
    monkeypatch,
) -> None:
    client, database_url = _client(tmp_path, monkeypatch)
    series_id, _, _ = _seed_api_data(database_url)

    preparation = client.get(f"/picturebooks/fairy-tale-series/{series_id}/chapters/odyssey-04/character-preparation")
    assert preparation.status_code == 200, preparation.text
    assert preparation.json()["missing_forms"] == [
        {"character_id": "odysseus", "form_key": "sailor"},
        {"character_id": "cyclops", "form_key": "default"},
    ]

    response = client.post(
        f"/picturebooks/fairy-tale-series/{series_id}/chapters/odyssey-04/visual-version",
        json={"visual_version_id": "visual-04"},
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["missing_forms"]


def test_visual_migration_refuses_completed_chapter_run(tmp_path, monkeypatch) -> None:
    client, database_url = _client(tmp_path, monkeypatch)
    series_id, _, _ = _seed_api_data(database_url)

    response = client.post(
        f"/picturebooks/fairy-tale-series/{series_id}/chapters/odyssey-12/visual-version",
        json={"visual_version_id": "visual-12"},
    )

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "completed_chapter_locked"


def test_visual_migration_rebinds_locked_unproduced_chapter_run(tmp_path, monkeypatch) -> None:
    client, database_url = _client(tmp_path, monkeypatch)
    series_id, run_id, _ = _seed_api_data(database_url)
    chapter = get_odyssey_chapter("odyssey-04")
    with session_scope(database_url) as session:
        run = (
            session.query(
                type(
                    ensure_chapter_run(
                        session,
                        series_id=series_id,
                        chapter_key="odyssey-04",
                        project_id="project-odyssey",
                    )
                )
            )
            .filter_by(run_id=run_id)
            .one()
        )
        run.status = "planning"
        run.visual_version_id = "visual-04"
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual-04-rebind",
                project_id="project-odyssey",
                adaptation_id="adaptation-04",
                version_no=2,
                status="approved",
                style_preset="ancient_greek_epic_comic_v1",
                design_spec_json={},
            )
        )
        for index, required in enumerate(chapter.required_forms, start=1):
            session.add(
                FairyTaleCharacterDesignSheet(
                    sheet_id=f"visual-04-rebind-sheet-{index}",
                    visual_version_id="visual-04-rebind",
                    character_id=required[0],
                    form_key=required[1],
                    is_recurring=True,
                    design_spec_json={"stub": True},
                    asset_ids_json={"sheet": f"visual-04-rebind-asset-{index}"},
                    status="approved",
                )
            )

    response = client.post(
        f"/picturebooks/fairy-tale-series/{series_id}/chapters/odyssey-04/visual-version",
        json={"visual_version_id": "visual-04-rebind"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["visual_version_id"] == "visual-04-rebind"
    with session_scope(database_url) as session:
        run = (
            session.query(
                type(
                    ensure_chapter_run(
                        session,
                        series_id=series_id,
                        chapter_key="odyssey-04",
                        project_id="project-odyssey",
                    )
                )
            )
            .filter_by(run_id=run_id)
            .one()
        )
        assert run.visual_version_id == "visual-04-rebind"


def test_visual_migration_rejects_locked_run_with_active_production_task(tmp_path, monkeypatch) -> None:
    client, database_url = _client(tmp_path, monkeypatch)
    series_id, run_id, _ = _seed_api_data(database_url)
    chapter = get_odyssey_chapter("odyssey-04")
    with session_scope(database_url) as session:
        run = (
            session.query(
                type(
                    ensure_chapter_run(
                        session,
                        series_id=series_id,
                        chapter_key="odyssey-04",
                        project_id="project-odyssey",
                    )
                )
            )
            .filter_by(run_id=run_id)
            .one()
        )
        run.visual_version_id = "visual-04"
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual-04-rebind",
                project_id="project-odyssey",
                adaptation_id="adaptation-04",
                version_no=2,
                status="approved",
                style_preset="ancient_greek_epic_comic_v1",
                design_spec_json={},
            )
        )
        for index, required in enumerate(chapter.required_forms, start=1):
            session.add(
                FairyTaleCharacterDesignSheet(
                    sheet_id=f"visual-04-rebind-task-sheet-{index}",
                    visual_version_id="visual-04-rebind",
                    character_id=required[0],
                    form_key=required[1],
                    is_recurring=True,
                    design_spec_json={"stub": True},
                    asset_ids_json={"sheet": f"visual-04-rebind-task-asset-{index}"},
                    status="approved",
                )
            )
        create_workbench_task(
            session,
            task_id="production-task-1",
            task_type="picturebook_production_job",
            input_payload={
                "series_id": series_id,
                "chapter_key": "odyssey-04",
                "chapter_run_id": run_id,
                "project_id": "project-odyssey",
            },
            input_summary={"series_id": series_id, "chapter_key": "odyssey-04"},
        )

    response = client.post(
        f"/picturebooks/fairy-tale-series/{series_id}/chapters/odyssey-04/visual-version",
        json={"visual_version_id": "visual-04-rebind"},
    )

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "chapter_visual_version_locked"
    assert "生产任务" in response.json()["detail"]["message"]


def test_visual_migration_rejects_locked_run_with_delivered_media(tmp_path, monkeypatch) -> None:
    client, database_url = _client(tmp_path, monkeypatch)
    series_id, run_id, _ = _seed_api_data(database_url, ready_for_production=True)
    chapter = get_odyssey_chapter("odyssey-04")
    with session_scope(database_url) as session:
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual-04-rebind",
                project_id="project-odyssey",
                adaptation_id="adaptation-04",
                version_no=2,
                status="approved",
                style_preset="ancient_greek_epic_comic_v1",
                design_spec_json={},
            )
        )
        for index, required in enumerate(chapter.required_forms, start=1):
            session.add(
                FairyTaleCharacterDesignSheet(
                    sheet_id=f"visual-04-rebind-delivery-sheet-{index}",
                    visual_version_id="visual-04-rebind",
                    character_id=required[0],
                    form_key=required[1],
                    is_recurring=True,
                    design_spec_json={"stub": True},
                    asset_ids_json={"sheet": f"visual-04-rebind-delivery-asset-{index}"},
                    status="approved",
                )
            )
        variant = PicturebookDeliveryVariant(
            delivery_variant_id="variant-odyssey-04",
            project_id="project-odyssey",
            language="en",
            status="completed",
            config_hash="config-hash",
            output_manifest_json={"episodes": {"1": {"video_path": "odyssey-04.mp4"}}},
        )
        variant.asset_reuse_policy_json = {"chapter_run_id": run_id}
        session.add(variant)
        session.add(
            PicturebookProductionNode(
                parent_task_id="production-task-delivered",
                delivery_variant_id="variant-odyssey-04",
                node_key="compose:episode-odyssey-04",
                node_type="compose_video",
                depends_on_json=[],
                status="succeeded",
                max_attempts=2,
                artifact_ids_json=["video-asset-1"],
                idempotency_key="compose:episode-odyssey-04",
            )
        )

    response = client.post(
        f"/picturebooks/fairy-tale-series/{series_id}/chapters/odyssey-04/visual-version",
        json={"visual_version_id": "visual-04-rebind"},
    )

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "chapter_visual_version_locked"
    assert "交付物" in response.json()["detail"]["message"]


@pytest.mark.parametrize("target_kind", ["draft", "foreign_project", "wrong_adaptation"])
def test_visual_migration_rejects_unapproved_or_unrelated_target_without_locking_run(
    tmp_path,
    monkeypatch,
    target_kind,
) -> None:
    client, database_url = _client(tmp_path, monkeypatch)
    series_id, run_id, _ = _seed_api_data(database_url)
    with session_scope(database_url) as session:
        if target_kind == "draft":
            session.add(
                FairyTaleVisualVersion(
                    visual_version_id="visual-draft",
                    project_id="project-odyssey",
                    adaptation_id="adaptation-04",
                    version_no=2,
                    status="draft",
                    style_preset="ancient_greek_epic_comic_v1",
                    design_spec_json={},
                )
            )
            target_id = "visual-draft"
        elif target_kind == "foreign_project":
            session.add(
                FairyTaleVisualVersion(
                    visual_version_id="visual-foreign-project",
                    project_id="project-other",
                    adaptation_id="adaptation-04",
                    version_no=1,
                    status="approved",
                    style_preset="ancient_greek_epic_comic_v1",
                    design_spec_json={},
                )
            )
            target_id = "visual-foreign-project"
        else:
            session.add(
                FairyTaleVisualVersion(
                    visual_version_id="visual-wrong-adaptation",
                    project_id="project-odyssey",
                    adaptation_id="adaptation-12",
                    version_no=1,
                    status="approved",
                    style_preset="ancient_greek_epic_comic_v1",
                    design_spec_json={},
                )
            )
            target_id = "visual-wrong-adaptation"

    response = client.post(
        f"/picturebooks/fairy-tale-series/{series_id}/chapters/odyssey-04/visual-version",
        json={"visual_version_id": target_id},
    )

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "invalid_visual_version_target"
    with session_scope(database_url) as session:
        run = (
            session.query(
                type(
                    ensure_chapter_run(
                        session,
                        series_id=series_id,
                        chapter_key="odyssey-04",
                        project_id="project-odyssey",
                    )
                )
            )
            .filter_by(run_id=run_id)
            .one()
        )
        assert run.visual_version_id is None


def test_continue_completed_chapter_returns_delivery_without_submitting_task(
    tmp_path,
    monkeypatch,
) -> None:
    client, database_url = _client(tmp_path, monkeypatch)
    series_id, _, completed_run_id = _seed_api_data(database_url)
    with session_scope(database_url) as session:
        variant = PicturebookDeliveryVariant(
            delivery_variant_id="variant-completed",
            project_id="project-odyssey",
            language="en",
            status="completed",
            config_hash="config-hash",
            output_manifest_json={"episodes": {"1": {"video_path": "episode-12.mp4"}}},
        )
        variant.asset_reuse_policy_json = {"chapter_run_id": completed_run_id}
        session.add(variant)

    def fail_if_submitted(**_kwargs):
        raise AssertionError("completed chapter must not submit a production task")

    monkeypatch.setattr("taletoon.api.fairy_tale_routes.runner.submit_series_chapter_production", fail_if_submitted)
    response = client.post(f"/picturebooks/fairy-tale-series/{series_id}/chapters/odyssey-12/continue")

    assert response.status_code == 200, response.text
    assert response.json()["target"]["stage"] == "completed"
    assert response.json()["target"]["delivery_available"] is True
    assert "task" not in response.json()
