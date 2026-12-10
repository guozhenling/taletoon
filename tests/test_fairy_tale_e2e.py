"""童话漫画 v2 端到端：已审核来源 -> 完整故事 -> 多集分镜确认 -> 注入生产 provider -> 每集产物与报告。

全程不调用真实图片/TTS/ffmpeg provider；所有模型调用使用可注入替身。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from taletoon.api.fairy_tale_routes import router as fairy_tale_router
from taletoon.api.picturebook_routes import router as picturebook_router
from taletoon.api.workbench_routes import router as workbench_router
import taletoon.db.models  # noqa: F401
from taletoon.db.session import session_scope
from taletoon.picturebook.fairy_tale_reporting import write_fairy_tale_outputs

REPO_ROOT = Path(__file__).resolve().parents[1]
VERSIONS_DIR = REPO_ROOT / "migrations" / "versions"


def _load_migration_module(filename: str):
    migration_path = VERSIONS_DIR / filename
    spec = importlib.util.spec_from_file_location(migration_path.stem, migration_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_migration(db_path: Path, filename: str, fn_name: str) -> None:
    module = _load_migration_module(filename)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as connection:
            context = MigrationContext.configure(connection)
            operations = Operations(context)
            original_op = module.op
            module.op = operations
            try:
                getattr(module, fn_name)()
            finally:
                module.op = original_op
    finally:
        engine.dispose()


def _configure_env(monkeypatch, tmp_path) -> str:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("RAW_ARCHIVE_DIR", str(tmp_path / "raw"))
    return database_url


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(fairy_tale_router)
    app.include_router(workbench_router)
    app.include_router(picturebook_router)
    return TestClient(app)


def test_three_pigs_e2e_full_multi_episode_production(tmp_path, monkeypatch) -> None:
    db = _configure_env(monkeypatch, tmp_path)
    from taletoon.api import fairy_tale_routes
    from taletoon.picturebook.fairy_tale_catalog import get_fairy_tale_source

    beat_ids = [beat.beat_id for beat in get_fairy_tale_source("three_little_pigs").source_beats]

    def storyboard_frames() -> list[dict]:
        frames: list[dict] = []
        for index, beat_id in enumerate(beat_ids, start=1):
            phases = ("setup", "action", "reaction")
            if index == len(beat_ids):
                phases = (*phases, "resolution", "epilogue")
            for phase in phases:
                frames.append(
                    {
                        "frame_no": len(frames) + 1,
                        "story_beat_id": beat_id,
                        "narrative_beat_id": f"nb_{index:02d}_{phase}",
                        "source_beat_ids": [beat_id],
                        "source_fact_ids": [beat_id],
                        "narrative_bridge_ids": [f"bridge_{index:03d}"],
                        "required_character_ids": ["pig_1"],
                        "forbidden_character_ids": [],
                        "named_actor_ids": ["pig_1"],
                        "background_extras": "none",
                        "scene_role": "story_action",
                        "characters_on_screen": [{"character_id": "pig_1", "name": "Pip"}],
                        "visible_characters": ["pig_1"],
                        "location": "fairy tale setting",
                        "visual_action": f"{beat_id} action",
                        "narration": f"{beat_id} action",
                        "subtitle_text": f"{beat_id} action",
                        "camera_direction": "landscape medium shot",
                        "image_prompt": {"prompt": "landscape 16:9", "negative": "extra character"},
                        "tts_style": {"voice": "alloy", "speed": 1.0},
                        "previous_state": {"cause": "before"},
                        "next_state": {"effect": "after"},
                        "causal_link": {"cause": "before", "effect": "after"},
                    }
                )
        return frames

    def chat_json(messages, **kwargs):  # noqa: ANN001, ANN003
        prompt = messages[-1]["content"]
        if "来源:" in prompt:
            return {
                "full_synopsis": "完整故事",
                "story_map": [
                    {"beat_id": beat_id, "summary": beat_id, "order": number}
                    for number, beat_id in enumerate(beat_ids, 1)
                ],
                "character_bible": [],
            }
        if "pacing_preference" in prompt:
            return {
                "episodes": [
                    {
                        "episode_no": 1,
                        "title": "上集",
                        "start_story_beat_id": beat_ids[0],
                        "end_story_beat_id": beat_ids[8],
                        "summary": "上集",
                        "opening_state": {},
                        "closing_state": {},
                        "ending_type": "phase_resolution",
                        "is_final_episode": False,
                    },
                    {
                        "episode_no": 2,
                        "title": "下集",
                        "start_story_beat_id": beat_ids[9],
                        "end_story_beat_id": beat_ids[-1],
                        "summary": "下集",
                        "opening_state": {},
                        "closing_state": {},
                        "ending_type": "final_resolution",
                        "is_final_episode": True,
                    },
                ]
            }
        return {"frames": storyboard_frames()}

    monkeypatch.setattr(fairy_tale_routes, "_runtime_chat_json", chat_json)
    client = _client()

    # 1. sources
    sources = client.get("/picturebooks/fairy-tale-sources").json()["sources"]
    assert any(s["source_id"] == "three_little_pigs" for s in sources)

    # 2. create project + complete story draft (strict LLM fixture)
    create = client.post(
        "/picturebooks/fairy-tale-projects",
        json={
            "source_id": "three_little_pigs",
            "age_range": "3-5",
            "pacing_preference": "serial",
        },
    ).json()
    project_id = create["project_id"]
    draft = client.post(f"/picturebooks/{project_id}/story-draft", json={"pacing_preference": "serial"}).json()
    assert draft["quality_result"]["blocked"] is False

    # 3. episode plan -> multiple episodes
    plan = client.post(f"/picturebooks/{project_id}/episode-plan", json={"pacing_preference": "serial"}).json()
    assert len(plan["episodes"]) >= 2
    plan_hash = plan["plan_hash"]
    adaptation_id = plan["adaptation_id"]

    # 4. accept plan
    accept = client.post(
        f"/picturebooks/{project_id}/storyboard/accept",
        json={
            "adaptation_id": adaptation_id,
            "plan_hash": plan_hash,
        },
    ).json()
    assert accept["status"] == "confirmed"

    # 5. episode-scoped production with stub providers (no real image/tts/ffmpeg)
    from taletoon.picturebook import image_pipeline, tts_client, video_composer
    from taletoon.workbench import runner as runner_mod

    monkeypatch.setattr(image_pipeline, "_default_image_provider", lambda *a, **k: None)
    monkeypatch.setattr(
        image_pipeline, "generate_picturebook_images", lambda *a, **k: _stub_summary(k.get("page_ids") or [])
    )
    monkeypatch.setattr(tts_client, "generate_picturebook_tts", lambda *a, **k: _stub_summary(k.get("page_ids") or []))
    monkeypatch.setattr(video_composer, "compose_picturebook_video", lambda *a, **k: _stub_video())
    monkeypatch.setattr(runner_mod, "_validate_picturebook_project_ready", lambda *a, **k: None)
    # bypass write_picturebook_outputs report dependencies for stubbed pipeline
    from taletoon.picturebook import reporting as pb_reporting

    monkeypatch.setattr(
        pb_reporting, "write_picturebook_outputs", lambda *a, **k: {"report_path": str(tmp_path / "r.md")}
    )

    episode_no = 1
    submit = client.post(
        "/workbench/tasks/picturebook-episode-pipeline",
        json={
            "project_id": project_id,
            "adaptation_id": adaptation_id,
            "episode_no": episode_no,
            "plan_hash": plan_hash,
        },
    )
    assert submit.status_code == 200, submit.text

    # 6. story + episode reports via reporting module (deterministic)
    with session_scope(db) as session:
        outputs = write_fairy_tale_outputs(session, project_id=project_id, adaptation_id=adaptation_id)
        assert Path(outputs["story_report_path"]).exists()
        assert Path(outputs["episode_report_paths"][episode_no]).exists()
        assert Path(outputs["manifest_path"]).exists()


def _stub_summary(page_ids):
    from taletoon.picturebook.schemas import ImageGenerationSummary

    return ImageGenerationSummary(
        project_id="stub", generated=len(page_ids), skipped=0, failed=0, asset_ids=[], failed_pages=[]
    )


def _stub_video():
    from taletoon.picturebook.schemas import VideoComposeSummary

    return VideoComposeSummary(
        project_id="stub", video_path="stub.mp4", subtitle_path="stub.srt", duration_ms=1000, asset_ids=[]
    )
