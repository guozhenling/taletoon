from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import subprocess
import threading
import time
from types import SimpleNamespace
import wave

from PIL import Image
from sqlalchemy import create_engine

from taletoon.config import Settings
from taletoon.db.base import Base
from taletoon.db.models import (
    FairyTaleCharacterDesignSheet,
    FairyTaleComicPage,
    FairyTaleComicPanel,
    FairyTaleNarrativeSegment,
    ModelSetting,
    PicturebookAsset,
    PicturebookDeliveryVariant,
    PicturebookProductionNode,
    PicturebookProject,
    StoryAdaptationRecord,
    StoryboardFrameRecord,
    StoryEpisodeRecord,
    StoryLibrarySeries,
    WorkbenchTask,
)
from taletoon.db.session import session_scope
from taletoon.picturebook.fairy_tale_automation import (
    AutomationScope,
    AutomationTaskSnapshot,
    AutomationTaskState,
    build_automation_plan,
)
from taletoon.picturebook.fairy_tale_service import build_adaptation_draft
from taletoon.picturebook.production_models import normalize_delivery_config
from taletoon.picturebook.production_repositories import create_delivery_variant, get_series_chapter_variant
from taletoon.picturebook.schemas import AudioBytesResult
from taletoon.picturebook.series_production import get_chapter_continue_target
from taletoon.story_library.seed_service import seed_public_domain_catalog
from taletoon.story_library.series_repositories import ensure_chapter_run
from taletoon.story_library.source_resolver import resolve_story_library_source
from taletoon.workbench.automatic_adapter import FairyTaleAutomaticProductionAdapter
from taletoon.workbench.automatic_support import FairyTaleAutomaticProviderSeams
from taletoon.workbench.runner import WorkbenchTaskRunner
from tests.conftest import fairy_tale_planning_chat, use_image_canvas
from tests.test_series_production import _seed_series_chapter_fixture


class _FakeMediaProviders:
    def __init__(self, *, fail_tts_once: bool = True) -> None:
        self.image_calls = 0
        self.tts_calls: list[str] = []
        self.ffmpeg_calls = 0
        self.tts_failures_remaining = 2 if fail_tts_once else 0

    def reviewer(self, _inputs):
        return SimpleNamespace(
            creative_patterns={
                "character_review": {
                    "passed": True,
                    "panels": [
                        {
                            "panel_no": 1,
                            "identity_match": True,
                            "reference_adherence": True,
                            "missing_character_ids": [],
                            "wrong_character_ids": [],
                        }
                    ],
                }
            }
        )

    def image(self, _prompt: str, **_kwargs) -> bytes:
        self.image_calls += 1
        image = Image.new("RGB", (1920, 1080), (24, 71, 102))
        output = BytesIO()
        image.save(output, format="PNG")
        return output.getvalue()

    def tts(self, text: str, _voice: str, _speed: float, _instructions: str | None = None) -> AudioBytesResult:
        if self.tts_failures_remaining:
            self.tts_failures_remaining -= 1
            raise ConnectionError("fake gateway timeout")
        self.tts_calls.append(text)
        audio = BytesIO()
        with wave.open(audio, "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(8000)
            wav_file.writeframes(b"\x00\x00" * 800)
        return AudioBytesResult(audio_bytes=audio.getvalue(), duration_ms=100, mime_type="audio/wav", extension=".wav")

    def ffmpeg(self, command: list[str]) -> None:
        self.ffmpeg_calls += 1
        output = Path(command[-1])
        output.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=black:s=16x16:d=0.1",
                "-f",
                "lavfi",
                "-i",
                "anullsrc=r=8000:cl=mono",
                "-t",
                "0.1",
                "-shortest",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                str(output),
            ],
            check=True,
        )


def _assert_valid_mp4(path: Path) -> None:
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=format_name", "-of", "json", str(path)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "mp4" in json.loads(probe.stdout)["format"]["format_name"].split(",")


def _parse_srt_text(path: Path) -> list[str]:
    blocks = path.read_text(encoding="utf-8").strip().split("\n\n")
    return [line for block in blocks for line in block.splitlines()[2:] if line.strip()]


def _assert_manifest_artifacts(manifest: dict) -> list[Path]:
    paths = [
        Path(path)
        for episode in (manifest.get("episodes") or {}).values()
        for node in (episode.get("nodes") or {}).values()
        for path in (node.get("output_paths") or {}).values()
    ]
    assert paths
    for path in paths:
        assert path.is_file() and path.stat().st_size > 0, path
    return paths


def _fake_image_provider(_prompt: str, **_kwargs) -> bytes:
    image = Image.new("RGB", (1920, 1080), (24, 71, 102))
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _runner(
    database_url: str, providers: _FakeMediaProviders, *, checkpoint_hook=None, planning_chat=None
) -> WorkbenchTaskRunner:
    return WorkbenchTaskRunner(
        settings=Settings(database_url=database_url),
        automatic_provider_seams=FairyTaleAutomaticProviderSeams(
            image_provider=providers.image,
            tts_provider=providers.tts,
            ffmpeg_runner=providers.ffmpeg,
            character_reviewer=SimpleNamespace(analyze_content=providers.reviewer),
            planning_chat_json=planning_chat,
        ),
        checkpoint_hook=checkpoint_hook,
    )


def _planning_stub(database_url: str):
    with session_scope(database_url) as session:
        source = resolve_story_library_source(session, "odyssey-04")
    preview = build_adaptation_draft(source_id="odyssey-04", age_range="3-5", chat_json_fn=None, source_override=source)
    preview = preview.model_copy(
        update={
            "fidelity_result": {"production_eligible": True},
            "quality_result": {"blocked": False},
        }
    )
    storyboard = fairy_tale_planning_chat(preview, serial=False)
    calls = 0

    def chat(messages, **_kwargs):
        nonlocal calls
        calls += 1
        content = str(messages[-1].get("content") or "")
        if "中文旁白" in content:
            import re

            frame_ids = re.findall(r"frame_id[^A-Za-z0-9]+([^,'\"} ]+)", content)
            return {
                "items": [
                    {"frame_id": item, "subtitle_zh": f"中文旁白 {index}"} for index, item in enumerate(frame_ids, 1)
                ]
            }
        if calls == 1:
            return preview.model_dump(mode="json")
        return storyboard(messages)

    return chat


def _seed_minimal_automatic_fixture(tmp_path) -> tuple[str, str]:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'minimal-automatic-e2e.db'}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    with session_scope(database_url) as session:
        seed_public_domain_catalog(session)
        series = session.query(StoryLibrarySeries).filter_by(series_key="odyssey").one()
        project = PicturebookProject(
            project_id="project-odyssey",
            title="童话漫画-奥德赛",
            target_word="",
            generation_mode="fairy_tale_comic_v2",
            project_kind="fairy_tale_comic_v2",
            story_brief={"source_id": "odyssey-04"},
        )
        session.add(project)
        series.project_id = project.project_id
        ensure_chapter_run(session, series_id=series.series_id, chapter_key="odyssey-04", project_id=project.project_id)
        session.flush()
        session.add(
            ModelSetting(
                model_type="image",
                provider="fake",
                base_url="https://fake.test",
                model_name="fake-image",
                enabled=True,
                strategy_json={
                    "image_canvas_profile": {
                        "profile_id": "fake",
                        "supported_sizes": ["1920x1080"],
                        "comic_landscape_size": "1920x1080",
                    }
                },
            )
        )
        use_image_canvas("1920x1080")
        assert (
            session.query(PicturebookProject).filter_by(project_id="project-odyssey").one().generation_mode
            == "fairy_tale_comic_v2"
        )
        return database_url, series.series_id


def _track_planning_calls(runner: WorkbenchTaskRunner) -> list[str]:
    calls: list[str] = []
    for method_name in (
        "_handle_confirmed_story_plan_node",
        "_handle_automatic_storyboard_planning_node",
        "_handle_confirmed_character_design_node",
        "_handle_automatic_comic_page_planning_node",
    ):
        original = getattr(runner, method_name)

        def tracked(*args, _name=method_name, _original=original, **kwargs):
            calls.append(_name)
            return _original(*args, **kwargs)

        setattr(runner, method_name, tracked)
    return calls


def _track_handler_boundaries(
    runner: WorkbenchTaskRunner,
    method_names: tuple[str, ...],
) -> list[str]:
    calls: list[str] = []
    for method_name in method_names:
        original = getattr(runner, method_name)

        def tracked(*args, _name=method_name, _original=original, **kwargs):
            calls.append(f"{_name}:start")
            result = _original(*args, **kwargs)
            calls.append(f"{_name}:done")
            return result

        setattr(runner, method_name, tracked)
    return calls


def _seed_automatic_fixture(tmp_path) -> tuple[str, str, str]:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'automatic-e2e.db'}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    with session_scope(database_url) as session:
        series_id, run_id = _seed_series_chapter_fixture(session, include_required_forms=True)
        adaptation = session.query(StoryAdaptationRecord).filter_by(adaptation_id="adaptation-04").one()
        adaptation.fidelity_result_json = {"production_eligible": True}
        adaptation.scene_beats_json = [{"beat_id": "odyssey-04-beat-1"}]
        session.query(FairyTaleNarrativeSegment).filter_by(
            segment_id="segment-odyssey-04"
        ).one().subtitle_zh = "奥德修斯面对独眼巨人。"
        session.add(
            StoryboardFrameRecord(
                frame_id="frame-odyssey-04",
                episode_id="episode-04",
                frame_no=1,
                story_beat_id="odyssey-04-beat-1",
                narrative_beat_id="odyssey-04-nb-1",
                shot_purpose="establishing",
                visual_action="Odysseus faces the cyclops",
                narration="Odysseus faces the cyclops.",
                subtitle_text="Odysseus faces the cyclops.",
                status="confirmed",
            )
        )
        reference_path = tmp_path / "odysseus-reference.png"
        reference_path.write_bytes(_fake_image_provider("reference"))
        session.add(
            PicturebookAsset(
                asset_id="odyssey-04-odysseus-sheet",
                project_id="project-odyssey",
                asset_type="image",
                path=str(reference_path),
                mime_type="image/png",
                asset_metadata={"asset_role": "character_reference_sheet"},
            )
        )
        session.add(
            ModelSetting(
                model_type="image",
                provider="fake",
                base_url="https://fake.test",
                model_name="fake-image",
                enabled=True,
                strategy_json={
                    "image_canvas_profile": {
                        "profile_id": "fake",
                        "supported_sizes": ["1920x1080"],
                        "comic_landscape_size": "1920x1080",
                    }
                },
            )
        )
        use_image_canvas("1920x1080")
        target = get_chapter_continue_target(session, series_id=series_id, chapter_key="odyssey-04")
        variant = create_delivery_variant(
            session,
            project_id=target.project_id,
            base_variant_id=None,
            language="en",
            config=normalize_delivery_config("en", {}),
            asset_reuse_policy={"chapter_run_id": run_id},
        )
        session.flush()
        assert get_series_chapter_variant(session, project_id=target.project_id, chapter_run_id=run_id) is not None
        variant_id = variant.delivery_variant_id
    return database_url, series_id, variant_id


def test_automatic_worker_path_retries_persisted_failure_without_repeating_succeeded_images(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    database_url, series_id, _variant_id = _seed_automatic_fixture(tmp_path)
    providers = _FakeMediaProviders()
    runner = _runner(database_url, providers)
    planning_calls = _track_planning_calls(runner)
    assert isinstance(runner._automatic_node_adapter, FairyTaleAutomaticProductionAdapter)

    submitted = runner.submit_fairy_tale_automatic_production(
        scope="chapter", series_id=series_id, chapter_key="odyssey-04", config={"retry_limit": 1}
    )
    assert runner.wait_for_completion(submitted["task_id"], timeout=60)
    task = runner.get_task(submitted["task_id"])
    events = runner.get_task_events(submitted["task_id"])
    assert task is not None and task["persisted_status"] == "paused", [
        (event["stage"], event["message"], event.get("details")) for event in events or [] if event["level"] == "error"
    ]
    error_event = next(event for event in events or [] if event["level"] == "error" and event["stage"] == "tts_segment")
    assert error_event["details"]["category"] == "retryable_provider"
    with session_scope(database_url) as session:
        persisted = session.query(WorkbenchTask).filter_by(task_id=submitted["task_id"]).one()
        result_payload = dict(persisted.result_payload or {})
        recovery_targets = dict(result_payload.get("automation_result") or {}).get("recovery_targets") or []
        assert result_payload.get("retry_history")
        assert dict(result_payload.get("automation_result") or {}).get("retry_history")
        assert dict(persisted.input_payload or {}).get("automation_snapshot", {}).get("chapter_locks")
    assert recovery_targets
    retry_target = recovery_targets[0]["node_id"]
    before_retry = (providers.image_calls, len(providers.tts_calls), providers.ffmpeg_calls)
    restarted_providers = _FakeMediaProviders(fail_tts_once=False)
    restarted = _runner(database_url, restarted_providers)
    retry = restarted.retry_fairy_tale_automatic_production(submitted["task_id"], resume_target=retry_target)
    assert retry["task_id"] == submitted["task_id"]
    assert restarted.wait_for_completion(submitted["task_id"], timeout=60)
    task = restarted.get_task(submitted["task_id"])
    assert task is not None and task["persisted_status"] == "succeeded", [
        (event["stage"], event["message"], event.get("details"))
        for event in restarted.get_task_events(submitted["task_id"]) or []
        if event["level"] == "error"
    ]
    assert any(
        event["message"] == "已请求重试失败节点" for event in restarted.get_task_events(submitted["task_id"]) or []
    )
    stages = [event["stage"] for event in restarted.get_task_events(submitted["task_id"]) or []]
    assert "planning_story" in stages
    assert "story_quality_gate" in stages
    assert "generating_images" in stages
    assert "delivering" in stages
    assert "localize_and_deliver" in stages
    assert before_retry == (1, 0, 0)
    assert providers.image_calls == 1
    assert restarted_providers.image_calls == 0
    assert restarted_providers.tts_calls
    assert restarted_providers.ffmpeg_calls > 0
    assert {
        "_handle_confirmed_story_plan_node",
        "_handle_automatic_storyboard_planning_node",
        "_handle_confirmed_character_design_node",
        "_handle_automatic_comic_page_planning_node",
    } <= set(planning_calls), json.dumps(restarted.get_task_events(submitted["task_id"]), ensure_ascii=False)
    with session_scope(database_url) as session:
        bound = session.query(PicturebookProductionNode).filter_by(parent_task_id=submitted["task_id"]).all()
        assert bound
        assert all(
            node.status == "succeeded"
            for node in bound
            if node.node_type in {"comic_page_image", "tts_segment", "video_compose", "quality_check"}
        )
        variant = (
            session.query(PicturebookDeliveryVariant)
            .filter_by(project_id="project-odyssey", language="en")
            .order_by(PicturebookDeliveryVariant.id.desc())
            .first()
        )
        manifest = dict(variant.output_manifest_json or {})
        paths = [
            path
            for episode in (manifest.get("episodes") or {}).values()
            for node in (episode.get("nodes") or {}).values()
            for path in (node.get("output_paths") or {}).values()
        ]
        mp4_paths = [Path(path) for path in paths if str(path).endswith(".mp4") and Path(path).is_file()]
        assert mp4_paths
        _assert_valid_mp4(mp4_paths[0])
        subtitle_paths = [path for path in paths if str(path).endswith(".srt")]
        assert subtitle_paths and Path(subtitle_paths[0]).read_text(encoding="utf-8")
        manifest_paths = [path for path in paths if str(path).endswith("manifest.json")]
        assert manifest_paths and json.loads(Path(manifest_paths[0]).read_text(encoding="utf-8"))
        assets = session.query(PicturebookAsset).filter_by(project_id="project-odyssey").all()
        assert any(
            asset.asset_type == "video" and Path(asset.path).is_file() and asset.asset_metadata.get("segment_manifest")
            for asset in assets
        )
        zh_variant = (
            session.query(PicturebookDeliveryVariant).filter_by(project_id="project-odyssey", language="zh").one()
        )
        zh_manifest = dict(zh_variant.output_manifest_json or {})
        zh_paths = [
            path
            for episode in (zh_manifest.get("episodes") or {}).values()
            for node in (episode.get("nodes") or {}).values()
            for path in (node.get("output_paths") or {}).values()
        ]
        assert zh_manifest.get("episodes")
        zh_paths = _assert_manifest_artifacts(zh_manifest)
        zh_mp4 = next(Path(path) for path in zh_paths if str(path).endswith(".mp4"))
        zh_srt = next(Path(path) for path in zh_paths if str(path).endswith(".srt"))
        _assert_valid_mp4(zh_mp4)
        zh_subtitles = _parse_srt_text(zh_srt)
        assert zh_subtitles
        assert all(any("\u4e00" <= char <= "\u9fff" for char in text) for text in zh_subtitles)
        assert all(not any("A" <= char <= "Z" or "a" <= char <= "z" for char in text) for text in zh_subtitles)
        assert (zh_variant.asset_reuse_policy_json or {}).get("regenerate_images") is False


def test_automatic_e2e_plans_from_minimal_context_and_persists_planning_records(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    database_url, series_id, _variant_id = _seed_automatic_fixture(tmp_path)
    providers = _FakeMediaProviders(fail_tts_once=False)
    runner = _runner(database_url, providers, planning_chat=_planning_stub(database_url))
    planning_calls = _track_planning_calls(runner)
    handler_boundaries = _track_handler_boundaries(
        runner,
        (
            "_handle_confirmed_story_plan_node",
            "_handle_automatic_storyboard_planning_node",
            "_handle_confirmed_character_design_node",
            "_handle_automatic_comic_page_planning_node",
            "_execute_production_node",
        ),
    )
    submitted = runner.submit_fairy_tale_automatic_production(
        scope="chapter", series_id=series_id, chapter_key="odyssey-04", config={}
    )
    assert runner.wait_for_completion(submitted["task_id"], timeout=60)
    task = runner.get_task(submitted["task_id"])
    assert task is not None and task["persisted_status"] == "succeeded", json.dumps(
        runner.get_task_events(submitted["task_id"]), ensure_ascii=False
    )
    assert {
        "_handle_confirmed_story_plan_node",
        "_handle_automatic_storyboard_planning_node",
        "_handle_confirmed_character_design_node",
        "_handle_automatic_comic_page_planning_node",
    } <= set(planning_calls), json.dumps(runner.get_task_events(submitted["task_id"]), ensure_ascii=False)
    first_media_start = handler_boundaries.index("_execute_production_node:start")
    for planning_method in (
        "_handle_confirmed_story_plan_node",
        "_handle_automatic_storyboard_planning_node",
        "_handle_confirmed_character_design_node",
        "_handle_automatic_comic_page_planning_node",
    ):
        assert handler_boundaries.index(f"{planning_method}:done") < first_media_start
    with session_scope(database_url) as session:
        assert (
            session.query(StoryAdaptationRecord).filter_by(project_id="project-odyssey", status="confirmed").count()
            == 1
        )
        assert session.query(StoryboardFrameRecord).count() > 0
        assert session.query(FairyTaleCharacterDesignSheet).count() > 0
        assert session.query(FairyTaleComicPage).count() > 0
        assert session.query(PicturebookDeliveryVariant).filter_by(project_id="project-odyssey").count() >= 2


def test_localize_and_deliver_only_processes_locked_episode_for_shared_visual_version(tmp_path) -> None:
    database_url, _series_id, variant_id = _seed_automatic_fixture(tmp_path)
    with session_scope(database_url) as session:
        source_page = session.query(FairyTaleComicPage).filter_by(comic_page_id="page-odyssey-04").one()
        source_episode = session.query(StoryEpisodeRecord).filter_by(episode_id="episode-04").one()
        session.add(
            StoryEpisodeRecord(
                episode_id="episode-12",
                adaptation_id=source_episode.adaptation_id,
                episode_no=2,
                title="odyssey-12 第一集",
                start_story_beat_id="odyssey-12-beat-1",
                end_story_beat_id="odyssey-12-beat-1",
                summary="odyssey-12 summary",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=["odyssey-12-nb-1"],
                ending_type="phase_resolution",
                is_final_episode=True,
                estimated_cost_json={},
                episode_hash="episode-hash-odyssey-12",
                status="confirmed",
            )
        )
        session.add(
            FairyTaleComicPage(
                comic_page_id="page-odyssey-12",
                episode_id="episode-12",
                visual_version_id=source_page.visual_version_id,
                page_no=2,
                layout_template="landscape_quad_v2",
                status="confirmed",
                reference_asset_ids_json=["odyssey-04-odysseus-sheet"],
            )
        )
        session.add(
            FairyTaleComicPanel(
                panel_id="panel-odyssey-12",
                comic_page_id="page-odyssey-12",
                panel_no=1,
                crop_rect_json={"x": 0, "y": 0, "w": 1, "h": 1},
                character_ids_json=["odysseus"],
                action="odyssey-12 action",
                state_snapshot_json={},
            )
        )
        session.add(
            FairyTaleNarrativeSegment(
                segment_id="segment-odyssey-12",
                panel_id="panel-odyssey-12",
                segment_no=1,
                source_segment_id="source-odyssey-12",
                intentional_repeat=False,
                subtitle_en="odyssey-12 subtitle",
                subtitle_zh="odyssey-12 字幕",
                tts_text_en="odyssey-12 subtitle",
                duration_ms=1800,
                subtitle_layout_json={"cues": [{"cue_id": "cue-odyssey-12"}]},
            )
        )

    seen_page_ids: list[str] = []
    seen_segment_ids: list[str] = []
    seen_subtitle_episodes: list[str] = []
    seen_video_episodes: list[str] = []

    def fake_image_node(
        _session,
        *,
        comic_page_id: str,
        **_kwargs,
    ) -> dict:
        seen_page_ids.append(comic_page_id)
        return {"comic_page_id": comic_page_id}

    def fake_tts_node(
        _session,
        *,
        segment_id: str,
        **_kwargs,
    ) -> dict:
        seen_segment_ids.append(segment_id)
        return {"segment_id": segment_id}

    def fake_subtitle_node(
        _session,
        *,
        episode_id: str,
        **_kwargs,
    ) -> dict:
        seen_subtitle_episodes.append(episode_id)
        return {"episode_id": episode_id}

    def fake_compose_node(
        _session,
        *,
        episode_id: str,
        **_kwargs,
    ) -> dict:
        seen_video_episodes.append(episode_id)
        return {"episode_id": episode_id}

    from taletoon.picturebook import image_pipeline, tts_client, video_composer

    original_image = image_pipeline.generate_fairy_tale_page_image_node
    original_tts = tts_client.generate_fairy_tale_tts_segment_node
    original_subtitle = video_composer.build_fairy_tale_subtitle_timeline_node
    original_compose = video_composer.compose_fairy_tale_video_node
    image_pipeline.generate_fairy_tale_page_image_node = fake_image_node
    tts_client.generate_fairy_tale_tts_segment_node = fake_tts_node
    video_composer.build_fairy_tale_subtitle_timeline_node = fake_subtitle_node
    video_composer.compose_fairy_tale_video_node = fake_compose_node
    try:
        runner = _runner(database_url, _FakeMediaProviders(fail_tts_once=False))
        result = runner._handle_automatic_localize_and_deliver_node(
            node_id="auto-localize-1",
            project_id="project-odyssey",
            delivery_variant_id=variant_id,
            visual_version_id="visual-04",
            episode_id="episode-04",
        )
    finally:
        image_pipeline.generate_fairy_tale_page_image_node = original_image
        tts_client.generate_fairy_tale_tts_segment_node = original_tts
        video_composer.build_fairy_tale_subtitle_timeline_node = original_subtitle
        video_composer.compose_fairy_tale_video_node = original_compose

    assert result["language"] == "zh"
    assert seen_page_ids == ["page-odyssey-04"]
    assert len(seen_segment_ids) == 1
    assert seen_segment_ids[0].endswith(":segment-odyssey-04")
    assert seen_subtitle_episodes == ["episode-04"]
    assert seen_video_episodes == ["episode-04"]


def test_fresh_runner_resumes_paused_planning_state_from_public_api(tmp_path) -> None:
    database_url, series_id, _variant_id = _seed_automatic_fixture(tmp_path)
    entered = threading.Event()
    release = threading.Event()
    checkpoint_count = 0

    def checkpoint(task_id: str, phase: str) -> None:
        nonlocal checkpoint_count
        if phase != "before_node_start":
            return
        checkpoint_count += 1
        if checkpoint_count < 13:
            return
        with session_scope(database_url) as session:
            session.query(WorkbenchTask).filter_by(task_id=task_id).one()
            entered.set()
            release.wait(timeout=60)

    providers = _FakeMediaProviders(fail_tts_once=True)
    providers.tts_failures_remaining = 1
    runner = _runner(database_url, providers, checkpoint_hook=checkpoint)
    submitted = runner.submit_fairy_tale_automatic_production(
        scope="chapter", series_id=series_id, chapter_key="odyssey-04", config={}
    )
    assert entered.wait(timeout=60)
    runner.pause_fairy_tale_automatic_production(submitted["task_id"])
    release.set()
    assert runner.wait_for_completion(submitted["task_id"], timeout=60)
    with session_scope(database_url) as session:
        paused = session.query(WorkbenchTask).filter_by(task_id=submitted["task_id"]).one()
        snapshot = dict(paused.input_payload or {}).get("automation_snapshot") or {}
        result = dict(paused.result_payload or {}).get("automation_result") or {}
        assert snapshot.get("chapter_locks")
        assert result.get("planned_nodes")
        retry_history = list(result.get("retry_history") or [])
        assert retry_history
        succeeded_media_nodes = {
            node["node_id"]
            for node in result["planned_nodes"]
            if node["node_type"] in {"generating_images", "generating_tts", "composing_video"}
            and node["status"] in {"succeeded", "skipped"}
        }
        assert succeeded_media_nodes
        before_restart = (providers.image_calls, len(providers.tts_calls), providers.ffmpeg_calls)
    restarted_providers = _FakeMediaProviders(fail_tts_once=False)
    restarted = _runner(database_url, restarted_providers)
    resumed = restarted.resume_fairy_tale_automatic_production(submitted["task_id"])
    assert resumed["task_id"] == submitted["task_id"]
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        current = restarted.get_task(submitted["task_id"])
        if current and current["persisted_status"] == "succeeded":
            break
        time.sleep(0.05)
    assert restarted.get_task(submitted["task_id"])["persisted_status"] == "succeeded"
    assert restarted_providers.image_calls == 0
    assert restarted_providers.tts_calls
    assert restarted_providers.ffmpeg_calls >= 1
    assert before_restart[0] == 1
    if any(node_id.endswith(":generating_tts") for node_id in succeeded_media_nodes):
        assert before_restart[1] >= 1
    else:
        assert before_restart[1] == 0
    if any(node_id.endswith(":composing_video") for node_id in succeeded_media_nodes):
        assert before_restart[2] >= 1
    else:
        assert before_restart[2] == 0
    with session_scope(database_url) as session:
        final = session.query(WorkbenchTask).filter_by(task_id=submitted["task_id"]).one()
        assert dict(final.input_payload or {}).get("automation_snapshot", {}).get("chapter_locks")
        final_result = dict(final.result_payload or {}).get("automation_result") or {}
        assert final_result.get("planned_nodes")
        assert final_result.get("retry_history")
        assert retry_history == final_result["retry_history"][: len(retry_history)]
        assert all(
            node["status"] in {"succeeded", "skipped"}
            for node in final_result["planned_nodes"]
            if node["node_id"] in succeeded_media_nodes
        )


def test_automatic_worker_pause_resume_and_duplicate_submit_are_observable(tmp_path) -> None:
    database_url, series_id, _variant_id = _seed_automatic_fixture(tmp_path)
    checkpoint_entered = threading.Event()
    release_checkpoint = threading.Event()

    def checkpoint(_task_id: str, phase: str) -> None:
        if phase == "before_node_start":
            checkpoint_entered.set()
            release_checkpoint.wait(timeout=60)

    providers = _FakeMediaProviders(fail_tts_once=False)
    runner = _runner(database_url, providers, checkpoint_hook=checkpoint)

    first = runner.submit_fairy_tale_automatic_production(
        scope="chapter", series_id=series_id, chapter_key="odyssey-04", config={"retry_limit": 1}
    )
    duplicate = runner.submit_fairy_tale_automatic_production(
        scope="chapter", series_id=series_id, chapter_key="odyssey-04", config={"retry_limit": 1}
    )
    assert duplicate["task_id"] == first["task_id"]
    assert checkpoint_entered.wait(timeout=60)
    runner.pause_fairy_tale_automatic_production(first["task_id"])
    deadline = time.monotonic() + 5
    while runner.get_task(first["task_id"])["persisted_status"] != "paused" and time.monotonic() < deadline:
        time.sleep(0.01)
    assert runner.get_task(first["task_id"])["persisted_status"] == "paused"
    release_checkpoint.set()
    assert runner.wait_for_completion(first["task_id"], timeout=60)
    resumed = runner.resume_fairy_tale_automatic_production(first["task_id"])
    assert resumed["task_id"] == first["task_id"]
    assert runner.wait_for_completion(first["task_id"], timeout=60)
    completed = runner.get_task(first["task_id"])
    assert completed is not None and completed["persisted_status"] == "succeeded"
    assert providers.image_calls == 1


def test_planning_refresh_rebinds_media_nodes_from_current_chapter_records(tmp_path) -> None:
    database_url, series_id, _variant_id = _seed_automatic_fixture(tmp_path)
    worker_started = threading.Event()
    release_worker = threading.Event()

    def checkpoint(_task_id: str, phase: str) -> None:
        if phase == "before_node_start":
            worker_started.set()
            release_worker.wait(timeout=60)

    runner = _runner(database_url, _FakeMediaProviders(fail_tts_once=False), checkpoint_hook=checkpoint)
    submitted = runner.submit_fairy_tale_automatic_production(
        scope="chapter", series_id=series_id, chapter_key="odyssey-04", config={}
    )
    assert worker_started.wait(timeout=60)
    # Re-read the persisted payload without relying on the worker thread.
    with session_scope(database_url) as session:
        from taletoon.db.models import WorkbenchTask

        task = session.query(WorkbenchTask).filter_by(task_id=submitted["task_id"]).one()
        assert task is not None
        snapshot = AutomationTaskSnapshot.model_validate(
            dict(task.input_payload["automation_snapshot"])
            | {"chapter_locks": {}, "adaptation_id": None, "episode_id": None, "visual_version_id": None}
        )
        plan = build_automation_plan(AutomationScope.chapter, "odyssey-04", snapshot)
    state = AutomationTaskState(
        task_id=submitted["task_id"],
        snapshot=snapshot,
        plan=plan,
        adapter=runner._automatic_node_adapter,
    )

    runner._refresh_automatic_planning_state(
        submitted["task_id"],
        state,
        chapter_key="odyssey-04",
        completed_stage="preparing_characters",
    )

    lock = state.snapshot.chapter_locks["odyssey-04"]
    assert lock.adaptation_id and lock.episode_id and lock.visual_version_id and lock.delivery_variant_id
    media = {
        node.node_type: node.production_node_ids
        for node in state.nodes
        if node.node_type in {"generating_images", "generating_tts", "composing_video", "delivering"}
    }
    assert all(media.values())
    with session_scope(database_url) as session:
        persisted = session.query(WorkbenchTask).filter_by(task_id=submitted["task_id"]).one()
        persisted_snapshot = dict(persisted.input_payload or {}).get("automation_snapshot") or {}
        persisted_result = dict(persisted.result_payload or {})
        assert persisted_snapshot["chapter_locks"]["odyssey-04"] == lock.model_dump(mode="json")
        assert persisted_snapshot["adaptation_id"] == lock.adaptation_id
        assert persisted_snapshot["episode_id"] == lock.episode_id
        assert persisted_snapshot["visual_version_id"] == lock.visual_version_id
        planned_nodes = dict(persisted_result.get("automation_result") or {}).get("planned_nodes") or []
        assert planned_nodes
        assert all(
            node.get("production_node_ids")
            for node in planned_nodes
            if node.get("node_type") in {"generating_images", "generating_tts", "composing_video", "delivering"}
        )
    restarted = _runner(database_url, _FakeMediaProviders(fail_tts_once=False))
    assert restarted.get_task(submitted["task_id"]) is not None
    release_worker.set()


def test_a_dropped_review_connection_retries_and_reuses_the_drawn_page(tmp_path, monkeypatch) -> None:
    """Regression: a network drop during character review failed the page as
    non-retryable, and every retry paid for a new image."""
    from taletoon.multimodal.client import MultimodalError

    monkeypatch.chdir(tmp_path)
    database_url, series_id, _variant_id = _seed_automatic_fixture(tmp_path)
    providers = _FakeMediaProviders(fail_tts_once=False)
    passing_review = providers.reviewer
    drops = {"left": 1}

    def flaky_review(inputs):
        if drops["left"]:
            drops["left"] -= 1
            raise MultimodalError("Multimodal request failed after 3 attempts: [Errno 54] Connection reset by peer")
        return passing_review(inputs)

    providers.reviewer = flaky_review
    runner = _runner(database_url, providers)
    submitted = runner.submit_fairy_tale_automatic_production(
        scope="chapter", series_id=series_id, chapter_key="odyssey-04", config={"retry_limit": 2}
    )
    assert runner.wait_for_completion(submitted["task_id"], timeout=60)
    events = runner.get_task_events(submitted["task_id"]) or []
    drop = next(event for event in events if event["level"] == "error" and "Connection reset" in event["message"])
    assert drop["details"]["category"] == "retryable_provider"
    assert drops["left"] == 0
    assert providers.image_calls == 1  # the retry reviewed the same drawn page


def _rejecting_review(reason: str):
    return SimpleNamespace(
        creative_patterns={
            "character_review": {
                "passed": False,
                "panels": [
                    {
                        "panel_no": 1,
                        "identity_match": False,
                        "reference_adherence": False,
                        "missing_character_ids": [],
                        "wrong_character_ids": [],
                        "reason": reason,
                    }
                ],
            }
        }
    )


def test_a_rejected_page_is_redrawn_once_with_the_reviewers_reasons(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    database_url, series_id, _variant_id = _seed_automatic_fixture(tmp_path)
    providers = _FakeMediaProviders(fail_tts_once=False)
    passing_review = providers.reviewer
    reviews = {"n": 0}
    prompts: list[str] = []
    draw = providers.image

    def review(inputs):
        reviews["n"] += 1
        return _rejecting_review("c3 的服装颜色从蓝绿色变成了浅蓝色") if reviews["n"] == 1 else passing_review(inputs)

    def image(prompt, **kwargs):
        prompts.append(prompt)
        return draw(prompt, **kwargs)

    providers.reviewer, providers.image = review, image
    runner = _runner(database_url, providers)
    submitted = runner.submit_fairy_tale_automatic_production(
        scope="chapter", series_id=series_id, chapter_key="odyssey-04", config={"retry_limit": 1}
    )
    assert runner.wait_for_completion(submitted["task_id"], timeout=60)
    assert runner.get_task(submitted["task_id"])["persisted_status"] == "succeeded"
    assert providers.image_calls == 2
    assert "CORRECTION" not in prompts[0]
    assert "CORRECTION" in prompts[1] and "蓝绿色" in prompts[1]


def test_a_page_rejected_twice_stops_and_continue_draws_afresh(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    database_url, series_id, _variant_id = _seed_automatic_fixture(tmp_path)
    providers = _FakeMediaProviders(fail_tts_once=False)
    providers.reviewer = lambda _inputs: _rejecting_review("头纱样式与参考图不一致")
    runner = _runner(database_url, providers)
    submitted = runner.submit_fairy_tale_automatic_production(
        scope="chapter", series_id=series_id, chapter_key="odyssey-04", config={"retry_limit": 1}
    )
    assert runner.wait_for_completion(submitted["task_id"], timeout=60)
    assert runner.get_task(submitted["task_id"])["persisted_status"] == "paused"
    events = runner.get_task_events(submitted["task_id"]) or []
    assert any("角色图片审核未通过" in event["message"] for event in events if event["level"] == "error")
    drawn = providers.image_calls
    assert drawn == 2  # one drawing plus one automatic redraw, then it stops
    drafts = list(Path(tmp_path).rglob("drafts/*.png"))
    assert drafts == []  # rejected drawings are not kept for reuse


def test_accepting_a_rejected_page_uses_it_without_drawing_again(tmp_path, monkeypatch) -> None:
    from taletoon.picturebook import page_review_decisions

    monkeypatch.chdir(tmp_path)
    database_url, series_id, _variant_id = _seed_automatic_fixture(tmp_path)
    providers = _FakeMediaProviders(fail_tts_once=False)
    providers.reviewer = lambda _inputs: _rejecting_review("头纱样式与参考图不一致")
    runner = _runner(database_url, providers)
    submitted = runner.submit_fairy_tale_automatic_production(
        scope="chapter", series_id=series_id, chapter_key="odyssey-04", config={"retry_limit": 1}
    )
    assert runner.wait_for_completion(submitted["task_id"], timeout=60)
    with session_scope(database_url) as session:
        node = (
            session.query(PicturebookProductionNode)
            .filter_by(parent_task_id=submitted["task_id"], node_type="comic_page_image")
            .one()
        )
        node_key, idempotency_key = node.node_key, node.idempotency_key
    decision = page_review_decisions.load_decision("project-odyssey", idempotency_key)
    assert decision is not None and decision["accepted"] is False
    assert "头纱" in decision["failed_panels"][0]["reason"]
    drawn = providers.image_calls

    assert page_review_decisions.accept("project-odyssey", idempotency_key)
    with session_scope(database_url) as session:
        persisted = session.query(WorkbenchTask).filter_by(task_id=submitted["task_id"]).one()
        targets = dict((persisted.result_payload or {}).get("automation_result") or {}).get("recovery_targets") or []
    assert targets and node_key
    restarted = _runner(database_url, providers)
    restarted.retry_fairy_tale_automatic_production(submitted["task_id"], resume_target=targets[0]["node_id"])
    assert restarted.wait_for_completion(submitted["task_id"], timeout=60)
    assert restarted.get_task(submitted["task_id"])["persisted_status"] == "succeeded"
    assert providers.image_calls == drawn  # nothing redrawn
    assert page_review_decisions.load_decision("project-odyssey", idempotency_key) is None
    with session_scope(database_url) as session:
        image_asset = (
            session.query(PicturebookAsset)
            .filter_by(project_id="project-odyssey", asset_type="image")
            .order_by(PicturebookAsset.id.desc())
            .first()
        )
        assert (image_asset.asset_metadata or {}).get("character_review", {}).get("status") == "human_override"
