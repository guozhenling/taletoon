from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import threading
import urllib.error
import wave

from PIL import Image
import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from taletoon.db.base import Base
import taletoon.db.models  # noqa: F401
from taletoon.db.models import (
    FairyTaleCharacterDesignSheet,
    FairyTaleComicPage,
    FairyTaleComicPanel,
    FairyTaleNarrativeSegment,
    FairyTaleVisualVersion,
    ModelSetting,
    PicturebookAsset,
    PicturebookDeliveryVariant,
    PicturebookLocalizedSegment,
    PicturebookProject,
    StoryAdaptationRecord,
    StoryEpisodeRecord,
)
from taletoon.db.session import create_session_factory
from taletoon.db.workbench_repositories import create_workbench_task
from taletoon.image_generation.client import ImageGenerationError
from taletoon.picturebook.comic_asset_repository import comic_asset_metadata
from taletoon.picturebook.fairy_tale_reporting import record_fairy_tale_production_node_report
from taletoon.picturebook.image_pipeline import ComicImageContractError, generate_fairy_tale_page_image_node
from taletoon.picturebook.production_models import normalize_delivery_config
from taletoon.picturebook.production_repositories import (
    create_delivery_variant,
    create_or_get_node,
    mark_node_succeeded,
)
from taletoon.picturebook.repositories import create_picturebook_asset
from taletoon.picturebook.schemas import AssetType, AudioBytesResult
from taletoon.picturebook.storage import write_project_file
import taletoon.picturebook.tts_client as tts_client
from taletoon.picturebook.tts_client import generate_fairy_tale_tts_segment_node
from taletoon.picturebook.video_composer import (
    _build_variant_srt,
    _strip_srt_prefix,
    build_fairy_tale_burned_subtitle_ass,
    build_fairy_tale_subtitle_timeline_node,
    compose_fairy_tale_video_node,
)
from tests.conftest import use_image_canvas


def _session(tmp_path) -> Session:
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'production-nodes.db'}", future=True)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _png(width: int = 1920, height: int = 1080) -> bytes:
    image = Image.new("RGB", (width, height), "#8fb5d8")
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _wav(duration_ms: int = 1000) -> bytes:
    output = BytesIO()
    frames = max(1, round(16_000 * duration_ms / 1000))
    with wave.open(output, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16_000)
        wav_file.writeframes(b"\x00\x01" * frames)
    return output.getvalue()


def test_chinese_only_srt_rejects_ascii_letters() -> None:
    timeline = [
        {
            "segment_id": "segment-zh-1",
            "start_ms": 0,
            "end_ms": 1000,
            "subtitle_text": "第一只小猪 Pig one",
        }
    ]

    with pytest.raises(ValueError, match="英文字母"):
        _build_variant_srt(timeline, language="zh")


def test_production_node_report_scopes_manifest_entries_by_chapter_run_id(tmp_path) -> None:
    session = _session(tmp_path)
    try:
        seeded = _seed_story(session)
        variant = create_delivery_variant(
            session,
            project_id="project-1",
            base_variant_id=None,
            language="en",
            config=normalize_delivery_config("en", {}),
        )

        record_fairy_tale_production_node_report(
            session,
            delivery_variant_id=variant.delivery_variant_id,
            episode_no=1,
            chapter_run_id="run-04",
            node_type="video_compose",
            artifact_ids=["asset-run-04"],
            output_paths={"video": "outputs/picturebooks/project-1/variants/variant/en/run-04.mp4"},
        )
        record_fairy_tale_production_node_report(
            session,
            delivery_variant_id=variant.delivery_variant_id,
            episode_no=1,
            chapter_run_id="run-12",
            node_type="video_compose",
            artifact_ids=["asset-run-12"],
            output_paths={"video": "outputs/picturebooks/project-1/variants/variant/en/run-12.mp4"},
        )

        session.flush()
        refreshed = (
            session.query(PicturebookDeliveryVariant).filter_by(delivery_variant_id=variant.delivery_variant_id).one()
        )
        episodes = dict(refreshed.output_manifest_json["episodes"])

        assert seeded["episode_id"] == "episode-1"
        assert set(episodes) == {"1|chapter_run_id=run-04", "1|chapter_run_id=run-12"}
        assert episodes["1|chapter_run_id=run-04"]["chapter_run_id"] == "run-04"
        assert episodes["1|chapter_run_id=run-12"]["nodes"]["video_compose"]["artifact_ids"] == ["asset-run-12"]
        assert episodes["1|chapter_run_id=run-04"]["nodes"]["video_compose"]["output_paths"]["video"].endswith(
            "run-04.mp4"
        )
    finally:
        session.close()


def test_packaging_srt_removes_the_reused_video_intro_before_adding_a_new_one() -> None:
    source = "1\n00:00:00,000 --> 00:00:09,000\n旧片头\n\n2\n00:00:09,000 --> 00:00:12,000\n正文开始\n"

    assert _strip_srt_prefix(source, 9000) == "1\n00:00:00,000 --> 00:00:03,000\n正文开始"


def test_fairy_tale_burned_subtitle_ass_uses_delivery_language_and_reference_style() -> None:
    timeline = [
        {
            "segment_id": "intro",
            "kind": "intro",
            "start_ms": 0,
            "end_ms": 3000,
            "subtitle_zh": "欢迎回到小狮子英语！",
        },
        {
            "segment_id": "segment-1",
            "start_ms": 3000,
            "end_ms": 6000,
            "subtitle_en": "The emperor loved new clothes.",
            "subtitle_zh": "皇帝特别喜欢新衣服。",
            "subtitle_text": "皇帝特别喜欢新衣服。",
        },
    ]

    english = build_fairy_tale_burned_subtitle_ass(timeline, language="en")
    chinese = build_fairy_tale_burned_subtitle_ass(timeline, language="zh")

    assert "Style: fairy_tale_narration,Kaiti SC,58" in english
    assert ",5,2,2,72,72,92,1" in english
    assert "The emperor loved new clothes." in english
    assert "The emperor loved new clothes.\\N皇帝特别喜欢新衣服。" in english
    assert "欢迎回到小狮子英语！" in chinese
    assert "皇帝特别喜欢新衣服。" in chinese


def _seed_story(session: Session) -> dict[str, str]:
    session.add(
        PicturebookProject(
            project_id="project-1",
            title="Three Little Pigs",
            target_word="",
            age_range="3-5",
            template_id="fairy_tale_comic_v2",
            generation_mode="fairy_tale_comic_v2",
            project_kind="fairy_tale_comic_v2",
            aspect_ratio="16:9",
            status="draft",
        )
    )
    session.add(
        StoryAdaptationRecord(
            adaptation_id="adaptation-1",
            project_id="project-1",
            version=1,
            status="confirmed",
            is_current=True,
            plan_hash="plan-hash-1",
            quality_result_json={"blocked": False, "issues": []},
        )
    )
    session.add(
        StoryEpisodeRecord(
            episode_id="episode-1",
            adaptation_id="adaptation-1",
            episode_no=1,
            title="Episode One",
            start_story_beat_id="beat-1",
            end_story_beat_id="beat-2",
            summary="Episode one summary",
            opening_state_json={},
            closing_state_json={},
            narrative_beat_ids_json=["nb-1"],
            ending_type="phase_resolution",
            is_final_episode=False,
            estimated_cost_json={},
            episode_hash="episode-hash-1",
            status="confirmed",
        )
    )
    session.add(
        FairyTaleVisualVersion(
            visual_version_id="visual-1",
            project_id="project-1",
            adaptation_id="adaptation-1",
            version_no=1,
            style_preset="storybook_comic_v1",
            status="approved",
            design_spec_json={"aspect_ratio": "16:9"},
        )
    )
    session.add(
        FairyTaleCharacterDesignSheet(
            sheet_id="sheet-1",
            visual_version_id="visual-1",
            character_id="pig-1",
            form_key="default",
            is_recurring=True,
            design_spec_json={"silhouette": "round"},
            asset_ids_json={"sheet": "design-asset-1"},
            status="approved",
        )
    )
    session.add(
        FairyTaleComicPage(
            comic_page_id="page-1",
            episode_id="episode-1",
            visual_version_id="visual-1",
            page_no=1,
            layout_template="landscape_quad_v2",
            canvas_aspect_ratio="16:9",
            panel_aspect_ratio="16:9",
            reference_asset_ids_json=["design-asset-1"],
            status="confirmed",
        )
    )
    session.add(
        FairyTaleComicPanel(
            panel_id="panel-1",
            comic_page_id="page-1",
            panel_no=1,
            crop_rect_json={"x": 0, "y": 0, "width": 1, "height": 1},
            character_ids_json=["pig-1"],
            action="Pig one leaves home",
            state_snapshot_json={"required_character_ids": ["pig-1"]},
        )
    )
    session.add(
        FairyTaleNarrativeSegment(
            segment_id="segment-en-1",
            panel_id="panel-1",
            segment_no=1,
            source_segment_id="segment-en-1",
            intentional_repeat=False,
            subtitle_en="Pig one leaves home.",
            subtitle_zh="第一只小猪离开家。",
            tts_text_en="Pig one leaves home.",
            duration_ms=1800,
            subtitle_layout_json={"cues": [{"cue_id": "cue-1"}]},
        )
    )
    session.add(
        ModelSetting(
            model_type="image",
            provider="openai_compatible",
            base_url="https://example.test",
            model_name="gpt-image-2",
            strategy_json={
                "image_canvas_profile": {
                    "profile_id": "test-exact-landscape",
                    "supported_sizes": ["1920x1080"],
                    "comic_landscape_size": "1920x1080",
                    "enforce_exact_aspect_ratio": True,
                    "allow_letterbox": False,
                    "allow_crop": False,
                }
            },
        )
    )
    use_image_canvas("1920x1080")
    session.flush()

    design = write_project_file("project-1", "design/pig-1.png", _png())
    design_asset = create_picturebook_asset(
        session,
        project_id="project-1",
        asset_type=AssetType.IMAGE,
        path=str(design.path),
        mime_type="image/png",
        metadata=comic_asset_metadata(
            adaptation_id="adaptation-1",
            visual_version_id="visual-1",
            asset_role="character_sheet",
            character_id="pig-1",
        ),
    )
    sheet = session.query(FairyTaleCharacterDesignSheet).filter_by(sheet_id="sheet-1").one()
    sheet.asset_ids_json = {"sheet": design_asset.asset_id}
    page = session.query(FairyTaleComicPage).filter_by(comic_page_id="page-1").one()
    page.reference_asset_ids_json = [design_asset.asset_id]
    session.flush()
    return {
        "project_id": "project-1",
        "adaptation_id": "adaptation-1",
        "episode_id": "episode-1",
        "episode_no": "1",
        "visual_version_id": "visual-1",
        "page_id": "page-1",
        "segment_id": "segment-en-1",
        "reference_asset_id": design_asset.asset_id,
    }


def _create_variant(
    session: Session,
    *,
    language: str,
    speed: float = 1.1,
) -> str:
    variant = create_delivery_variant(
        session,
        project_id="project-1",
        base_variant_id=None,
        language=language,
        config=normalize_delivery_config(
            language,
            {
                "voice": {"voice": f"{language}-voice", "speed": speed},
            },
        ),
    )
    session.flush()
    return variant.delivery_variant_id


def _record_reusable_asset(
    session: Session,
    *,
    variant_id: str,
    idempotency_key: str,
    asset: PicturebookAsset,
) -> None:
    create_workbench_task(
        session,
        task_id=f"task-{variant_id}",
        task_type="picturebook_production_job",
        input_payload={"delivery_variant_id": variant_id},
        input_summary={"delivery_variant_id": variant_id},
    )
    node = create_or_get_node(
        session,
        f"task-{variant_id}",
        {
            "node_key": f"node:{idempotency_key}",
            "node_type": "comic_page_image",
            "idempotency_key": idempotency_key,
        },
    )
    node.status = "running"
    mark_node_succeeded(session, node, artifact_ids=[asset.asset_id])


def test_page_image_node_reuses_existing_asset_without_duplicate_provider_call(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    session = _session(tmp_path)
    try:
        seeded = _seed_story(session)
        variant_id = _create_variant(session, language="en")
        stored = write_project_file("project-1", "variants/existing/ep01/images/page-01.png", _png())
        asset = create_picturebook_asset(
            session,
            project_id="project-1",
            asset_type=AssetType.IMAGE,
            path=str(stored.path),
            mime_type="image/png",
            metadata=comic_asset_metadata(
                adaptation_id=seeded["adaptation_id"],
                visual_version_id=seeded["visual_version_id"],
                comic_page_id=seeded["page_id"],
            ),
        )
        _record_reusable_asset(
            session,
            variant_id=variant_id,
            idempotency_key="idem-page-existing",
            asset=asset,
        )

        provider_calls = 0

        def provider(prompt: str, **kwargs) -> bytes:  # noqa: ANN003
            nonlocal provider_calls
            provider_calls += 1
            return _png()

        result = generate_fairy_tale_page_image_node(
            session,
            project_id="project-1",
            delivery_variant_id=variant_id,
            comic_page_id=seeded["page_id"],
            config_snapshot=normalize_delivery_config("en", {}),
            output_relative_dir=f"variants/{variant_id}/ep01",
            idempotency_key="idem-page-existing",
            provider=provider,
        )

        assert provider_calls == 0
        assert result["artifact_ids"] == [asset.asset_id]
        assert result["reused_asset_ids"] == [asset.asset_id]
        assert result["output_paths"]["image"] == str(stored.path)
    finally:
        session.close()


def test_page_image_node_writes_16_9_variant_episode_scoped_asset(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    session = _session(tmp_path)
    try:
        seeded = _seed_story(session)
        variant_id = _create_variant(session, language="en")
        result = generate_fairy_tale_page_image_node(
            session,
            project_id="project-1",
            delivery_variant_id=variant_id,
            comic_page_id=seeded["page_id"],
            config_snapshot=normalize_delivery_config("en", {}),
            output_relative_dir=f"variants/{variant_id}/ep01",
            idempotency_key="idem-page-generate",
            provider=lambda prompt, **kwargs: _png(1600, 900),
        )

        image_path = result["output_paths"]["image"]
        assert f"variants/{variant_id}/ep01/images/" in image_path
        with Image.open(image_path) as image:
            assert image.size == (1920, 1080)
        image_asset = session.query(PicturebookAsset).filter_by(asset_id=result["artifact_ids"][0]).one()
        assert image_asset.asset_metadata["reference_asset_ids"] == [seeded["reference_asset_id"]]
    finally:
        session.close()


def test_page_image_node_blocks_unknown_character_before_provider_call(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    session = _session(tmp_path)
    try:
        seeded = _seed_story(session)
        variant_id = _create_variant(session, language="en")
        panel = session.query(FairyTaleComicPanel).filter_by(panel_id="panel-1").one()
        panel.character_ids_json = ["little_red_cap"]
        session.commit()
        calls = 0

        def provider(prompt: str, **kwargs) -> bytes:  # noqa: ANN003
            nonlocal calls
            calls += 1
            return _png(1600, 900)

        with pytest.raises(ComicImageContractError, match="character_contract_invalid"):
            generate_fairy_tale_page_image_node(
                session,
                project_id="project-1",
                delivery_variant_id=variant_id,
                comic_page_id=seeded["page_id"],
                config_snapshot=normalize_delivery_config("en", {}),
                output_relative_dir=f"variants/{variant_id}/ep01",
                idempotency_key="idem-page-unknown-character",
                provider=provider,
            )
        assert calls == 0
    finally:
        session.close()


def test_page_image_node_blocks_when_reference_request_fails(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    session = _session(tmp_path)
    try:
        seeded = _seed_story(session)
        variant_id = _create_variant(session, language="en")
        calls: list[str | None] = []

        def provider(prompt: str, reference_image_path: str | None = None, **_kwargs) -> bytes:
            calls.append(reference_image_path)
            if reference_image_path is not None:
                raise urllib.error.URLError("[Errno 32] Broken pipe")
            return _png(1600, 900)

        with pytest.raises(urllib.error.URLError):
            generate_fairy_tale_page_image_node(
                session,
                project_id="project-1",
                delivery_variant_id=variant_id,
                comic_page_id=seeded["page_id"],
                config_snapshot=normalize_delivery_config("en", {}),
                output_relative_dir=f"variants/{variant_id}/ep01",
                idempotency_key="idem-page-reference-fallback",
                provider=provider,
            )

        assert len(calls) == 2
        assert calls[0] is not None
        assert calls[1] is not None
    finally:
        session.close()


def test_page_image_node_retries_content_policy_with_original_safe_prompt(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    session = _session(tmp_path)
    try:
        seeded = _seed_story(session)
        variant_id = _create_variant(session, language="en")
        calls: list[tuple[str, str | None, list[str] | None]] = []

        def provider(prompt: str, reference_image_path: str | None = None, **_kwargs) -> bytes:
            calls.append((prompt, reference_image_path, _kwargs.get("reference_image_paths")))
            if len(calls) == 1:
                raise ImageGenerationError('HTTP 400 from image API: {"error":{"code":"content_policy_violation"}}')
            return _png(1600, 900)

        result = generate_fairy_tale_page_image_node(
            session,
            project_id="project-1",
            delivery_variant_id=variant_id,
            comic_page_id=seeded["page_id"],
            config_snapshot=normalize_delivery_config("en", {}),
            output_relative_dir=f"variants/{variant_id}/ep01",
            idempotency_key="idem-page-policy-safe",
            provider=provider,
        )

        assert result["artifact_ids"]
        assert len(calls) == 2
        assert calls[0][1]
        assert calls[1][1] == calls[0][1]
        assert calls[0][2] == [calls[0][1]]
        assert calls[1][2] == [calls[1][1]]
        assert "original fictional" in calls[1][0]
    finally:
        session.close()


def test_tts_segment_node_uses_localized_text_and_persists_metadata(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    session = _session(tmp_path)
    try:
        seeded = _seed_story(session)
        variant_id = _create_variant(session, language="zh", speed=1.2)
        session.add(
            PicturebookLocalizedSegment(
                segment_id="segment-zh-1",
                delivery_variant_id=variant_id,
                page_id=seeded["page_id"],
                source_segment_id=seeded["segment_id"],
                language="zh",
                text="第一只小猪离开家。",
                subtitle_text="第一只小猪离开家。",
                sequence_no=1,
                status="draft",
            )
        )
        session.flush()
        calls: list[tuple[str, str, float, str | None]] = []

        def provider(text: str, voice: str, speed: float, instructions: str | None = None) -> AudioBytesResult:
            calls.append((text, voice, speed, instructions))
            return AudioBytesResult(
                audio_bytes=_wav(1500),
                duration_ms=1500,
                mime_type="audio/wav",
                extension=".wav",
            )

        result = generate_fairy_tale_tts_segment_node(
            session,
            project_id="project-1",
            delivery_variant_id=variant_id,
            segment_id="segment-zh-1",
            config_snapshot=normalize_delivery_config("zh", {"voice": {"voice": "zh-voice", "speed": 1.2}}),
            output_relative_dir=f"variants/{variant_id}/ep01",
            idempotency_key="idem-tts-zh-1",
            provider=provider,
        )

        segment = session.query(PicturebookLocalizedSegment).filter_by(segment_id="segment-zh-1").one()
        assert calls == [("第一只小猪离开家。", "zh-voice", 1.2, "温柔亲切的成年女声，为小学儿童讲童话。")]
        assert segment.duration_ms == 1500
        assert segment.audio_asset_id == result["artifact_ids"][0]
        assert result["output_paths"]["audio"].endswith(f"variants/{variant_id}/ep01/audio/segment-zh-1.wav")
        audio_asset = session.query(PicturebookAsset).filter_by(asset_id=result["artifact_ids"][0]).one()
        assert audio_asset.asset_metadata["duration_ms"] == 1500
        assert audio_asset.asset_metadata["language"] == "zh"
    finally:
        session.close()


def test_concurrent_tts_segments_release_sqlite_read_snapshot_before_provider_call(tmp_path, monkeypatch) -> None:
    """Concurrent TTS writes must not fail after one worker commits first."""
    monkeypatch.chdir(tmp_path)
    database_url = f"sqlite+pysqlite:///{tmp_path / 'production-nodes.db'}"
    session_factory = create_session_factory(database_url)
    with session_factory() as session:
        seeded = _seed_story(session)
        variant_id = _create_variant(session, language="zh")
        session.add_all(
            [
                PicturebookLocalizedSegment(
                    segment_id=f"segment-zh-{number}",
                    delivery_variant_id=variant_id,
                    page_id=seeded["page_id"],
                    source_segment_id=seeded["segment_id"],
                    language="zh",
                    text=f"第 {number} 句旁白。",
                    subtitle_text=f"第 {number} 句旁白。",
                    sequence_no=number,
                    status="draft",
                )
                for number in (1, 2)
            ]
        )
        session.commit()

    both_providers_started = threading.Barrier(2)
    first_worker_committed = threading.Event()

    def provider(text: str, voice: str, speed: float, instructions: str | None = None) -> AudioBytesResult:
        both_providers_started.wait(timeout=60)
        if "2" in text:
            assert first_worker_committed.wait(timeout=60)
        return AudioBytesResult(
            audio_bytes=_wav(900),
            duration_ms=900,
            mime_type="audio/wav",
            extension=".wav",
        )

    def generate(segment_id: str) -> None:
        with session_factory() as session:
            generate_fairy_tale_tts_segment_node(
                session,
                project_id="project-1",
                delivery_variant_id=variant_id,
                segment_id=segment_id,
                config_snapshot=normalize_delivery_config("zh", {}),
                output_relative_dir=f"variants/{variant_id}/ep01",
                idempotency_key=f"idem-{segment_id}",
                provider=provider,
            )
            session.commit()
        if segment_id == "segment-zh-1":
            first_worker_committed.set()

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(generate, ("segment-zh-1", "segment-zh-2")))

    with session_factory() as session:
        assert session.query(PicturebookAsset).filter_by(asset_type="audio").count() == 2


def test_tts_segment_retries_locked_asset_persistence_without_regenerating_audio(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    session = _session(tmp_path)
    try:
        seeded = _seed_story(session)
        variant_id = _create_variant(session, language="en")
        session.commit()
        provider_calls: list[str] = []
        asset_attempts = 0
        original_create_asset = tts_client.create_picturebook_asset

        def provider(text: str, voice: str, speed: float, instructions: str | None = None) -> AudioBytesResult:
            provider_calls.append(text)
            return AudioBytesResult(
                audio_bytes=_wav(900),
                duration_ms=900,
                mime_type="audio/wav",
                extension=".wav",
            )

        def locked_once(*args, **kwargs):
            nonlocal asset_attempts
            asset_attempts += 1
            if asset_attempts == 1:
                raise OperationalError("INSERT INTO picturebook_assets", {}, Exception("database is locked"))
            return original_create_asset(*args, **kwargs)

        monkeypatch.setattr(tts_client, "create_picturebook_asset", locked_once)

        result = generate_fairy_tale_tts_segment_node(
            session,
            project_id="project-1",
            delivery_variant_id=variant_id,
            segment_id=seeded["segment_id"],
            config_snapshot=normalize_delivery_config("en", {}),
            output_relative_dir=f"variants/{variant_id}/ep01",
            idempotency_key="idem-tts-retry-locked-asset",
            provider=provider,
        )

        assert result["artifact_ids"]
        assert provider_calls == ["Pig one leaves home."]
        assert asset_attempts == 2
    finally:
        session.close()


def test_subtitle_timeline_node_uses_bilingual_srt_for_english_audio(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    session = _session(tmp_path)
    try:
        seeded = _seed_story(session)
        en_variant_id = _create_variant(session, language="en")
        zh_variant_id = _create_variant(session, language="zh")
        session.add(
            PicturebookLocalizedSegment(
                segment_id="segment-zh-1",
                delivery_variant_id=zh_variant_id,
                page_id=seeded["page_id"],
                source_segment_id=seeded["segment_id"],
                language="zh",
                text="第一只小猪离开家。",
                subtitle_text="第一只小猪离开家。",
                sequence_no=1,
                duration_ms=1200,
                audio_asset_id="audio-zh",
                status="succeeded",
            )
        )
        session.add_all(
            [
                PicturebookAsset(
                    asset_id="audio-en",
                    project_id="project-1",
                    page_id=None,
                    asset_type="audio",
                    path="audio-en.wav",
                    asset_metadata={
                        "duration_ms": 1000,
                        "language": "en",
                        "segment_id": seeded["segment_id"],
                        "delivery_variant_id": en_variant_id,
                    },
                ),
                PicturebookAsset(
                    asset_id="audio-zh",
                    project_id="project-1",
                    page_id=None,
                    asset_type="audio",
                    path="audio-zh.wav",
                    asset_metadata={
                        "duration_ms": 1200,
                        "language": "zh",
                        "segment_id": "segment-zh-1",
                        "delivery_variant_id": zh_variant_id,
                    },
                ),
            ]
        )
        session.flush()

        en_result = build_fairy_tale_subtitle_timeline_node(
            session,
            project_id="project-1",
            delivery_variant_id=en_variant_id,
            episode_id=seeded["episode_id"],
            config_snapshot=normalize_delivery_config("en", {}),
            output_relative_dir=f"variants/{en_variant_id}/ep01",
            idempotency_key="idem-subtitle-en",
        )
        zh_result = build_fairy_tale_subtitle_timeline_node(
            session,
            project_id="project-1",
            delivery_variant_id=zh_variant_id,
            episode_id=seeded["episode_id"],
            config_snapshot=normalize_delivery_config("zh", {}),
            output_relative_dir=f"variants/{zh_variant_id}/ep01",
            idempotency_key="idem-subtitle-zh",
        )

        en_srt = open(en_result["output_paths"]["subtitle"], encoding="utf-8").read()
        zh_srt = open(zh_result["output_paths"]["subtitle"], encoding="utf-8").read()
        assert "Pig one leaves home.\n第一只小猪离开家。" in en_srt
        assert "第一只小猪离开家。" in zh_srt
        assert "Pig one leaves home." not in zh_srt
    finally:
        session.close()


def test_compose_node_uses_variant_audio_shared_images_and_updates_reports(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    session = _session(tmp_path)
    try:
        seeded = _seed_story(session)
        en_variant_id = _create_variant(session, language="en")
        zh_variant_id = _create_variant(session, language="zh")
        shared = write_project_file("project-1", "shared/page-1.png", _png())
        shared_asset = create_picturebook_asset(
            session,
            project_id="project-1",
            asset_type=AssetType.IMAGE,
            path=str(shared.path),
            mime_type="image/png",
            metadata=comic_asset_metadata(
                adaptation_id=seeded["adaptation_id"],
                visual_version_id=seeded["visual_version_id"],
                comic_page_id=seeded["page_id"],
            ),
        )
        page = session.query(FairyTaleComicPage).filter_by(comic_page_id=seeded["page_id"]).one()
        page.image_asset_id = shared_asset.asset_id
        bgm_file = write_project_file("project-1", "shared/background-music.wav", _wav())
        bgm_asset = create_picturebook_asset(
            session,
            project_id="project-1",
            asset_type=AssetType.AUDIO,
            path=str(bgm_file.path),
            mime_type="audio/wav",
        )
        session.add(
            PicturebookLocalizedSegment(
                segment_id="segment-zh-1",
                delivery_variant_id=zh_variant_id,
                page_id=seeded["page_id"],
                source_segment_id=seeded["segment_id"],
                language="zh",
                text="第一只小猪离开家。",
                subtitle_text="第一只小猪离开家。",
                sequence_no=1,
                status="draft",
            )
        )
        session.flush()

        tts_provider_calls: list[tuple[str, str]] = []

        def tts_provider(text: str, voice: str, speed: float, instructions: str | None = None) -> AudioBytesResult:
            tts_provider_calls.append((text, voice))
            return AudioBytesResult(
                audio_bytes=_wav(900 if "Pig one" in text else 1300),
                duration_ms=900 if "Pig one" in text else 1300,
                mime_type="audio/wav",
                extension=".wav",
            )

        generate_fairy_tale_tts_segment_node(
            session,
            project_id="project-1",
            delivery_variant_id=en_variant_id,
            segment_id=seeded["segment_id"],
            config_snapshot=normalize_delivery_config("en", {"voice": {"voice": "en-voice", "speed": 1.0}}),
            output_relative_dir=f"variants/{en_variant_id}/ep01",
            idempotency_key="idem-tts-en-1",
            provider=tts_provider,
        )
        generate_fairy_tale_tts_segment_node(
            session,
            project_id="project-1",
            delivery_variant_id=zh_variant_id,
            segment_id="segment-zh-1",
            config_snapshot=normalize_delivery_config("zh", {"voice": {"voice": "zh-voice", "speed": 1.0}}),
            output_relative_dir=f"variants/{zh_variant_id}/ep01",
            idempotency_key="idem-tts-zh-1",
            provider=tts_provider,
        )
        en_subtitles = build_fairy_tale_subtitle_timeline_node(
            session,
            project_id="project-1",
            delivery_variant_id=en_variant_id,
            episode_id=seeded["episode_id"],
            config_snapshot=normalize_delivery_config("en", {}),
            output_relative_dir=f"variants/{en_variant_id}/ep01",
            idempotency_key="idem-subtitle-en-1",
        )
        zh_subtitles = build_fairy_tale_subtitle_timeline_node(
            session,
            project_id="project-1",
            delivery_variant_id=zh_variant_id,
            episode_id=seeded["episode_id"],
            config_snapshot=normalize_delivery_config("zh", {}),
            output_relative_dir=f"variants/{zh_variant_id}/ep01",
            idempotency_key="idem-subtitle-zh-1",
        )

        commands: list[list[str]] = []

        def ffmpeg_runner(cmd: list[str]) -> None:
            commands.append(cmd)
            output = cmd[-1]
            Image.new("RGB", (1920, 1080), "black")
            from pathlib import Path

            Path(output).parent.mkdir(parents=True, exist_ok=True)
            Path(output).write_bytes(b"mp4")

        record_fairy_tale_production_node_report(
            session,
            delivery_variant_id=en_variant_id,
            episode_no=1,
            node_type="video_compose",
            errors=[{"message": "previous ffmpeg failure"}],
        )

        en_result = compose_fairy_tale_video_node(
            session,
            project_id="project-1",
            delivery_variant_id=en_variant_id,
            episode_id=seeded["episode_id"],
            config_snapshot=normalize_delivery_config(
                "en",
                {
                    "voice": {"volume": 0.65},
                    "bgm": {"asset_id": bgm_asset.asset_id, "volume": 0.12},
                },
            ),
            output_relative_dir=f"variants/{en_variant_id}/ep01",
            idempotency_key="idem-compose-en-1",
            ffmpeg_runner=ffmpeg_runner,
        )
        zh_result = compose_fairy_tale_video_node(
            session,
            project_id="project-1",
            delivery_variant_id=zh_variant_id,
            episode_id=seeded["episode_id"],
            config_snapshot=normalize_delivery_config("zh", {}),
            output_relative_dir=f"variants/{zh_variant_id}/ep01",
            idempotency_key="idem-compose-zh-1",
            ffmpeg_runner=ffmpeg_runner,
        )

        assert tts_provider_calls == [
            ("Pig one leaves home.", "en-voice"),
            ("第一只小猪离开家。", "zh-voice"),
        ]
        assert en_subtitles["output_paths"]["subtitle"] != zh_subtitles["output_paths"]["subtitle"]
        assert en_result["output_paths"]["video"].endswith(f"variants/{en_variant_id}/ep01/video/final.mp4")
        assert en_result["output_paths"]["plain_video"].endswith(f"variants/{en_variant_id}/ep01/video/final.mp4")
        assert "captioned_video" not in en_result["output_paths"]
        assert zh_result["output_paths"]["video"].endswith(f"variants/{zh_variant_id}/ep01/video/final-burned.mp4")
        assert zh_result["output_paths"]["plain_video"].endswith(f"variants/{zh_variant_id}/ep01/video/final.mp4")
        assert zh_result["output_paths"]["captioned_video"].endswith(
            f"variants/{zh_variant_id}/ep01/video/final-burned.mp4"
        )
        assert en_result["output_paths"]["subtitle"].endswith(f"variants/{en_variant_id}/ep01/subtitles/subtitles.srt")
        assert en_result["reused_asset_ids"] == [shared_asset.asset_id]
        assert zh_result["reused_asset_ids"] == [shared_asset.asset_id]
        assert "Pig one leaves home." in open(en_subtitles["output_paths"]["subtitle"], encoding="utf-8").read()
        assert "第一只小猪离开家。" in open(zh_subtitles["output_paths"]["subtitle"], encoding="utf-8").read()
        en_command = next(
            " ".join(command) for command in commands if f"variants/{en_variant_id}/ep01/audio/" in " ".join(command)
        )
        zh_command = next(
            " ".join(command) for command in commands if f"variants/{zh_variant_id}/ep01/audio/" in " ".join(command)
        )
        assert f"variants/{en_variant_id}/ep01/audio/" in en_command
        assert f"variants/{zh_variant_id}/ep01/audio/" in zh_command
        assert "volume=0.65" in en_command
        assert "volume=0.12" in en_command
        assert str(bgm_file.path) in en_command
        assert "amix=inputs=2" in en_command
        subtitle_burn_commands = [command for command in commands if "overlay=" in " ".join(command)]
        assert len(subtitle_burn_commands) == 1
        assert subtitle_burn_commands[0][-1].endswith(f"variants/{zh_variant_id}/ep01/video/final-burned.mp4")

        variant_en = session.query(PicturebookDeliveryVariant).filter_by(delivery_variant_id=en_variant_id).one()
        variant_zh = session.query(PicturebookDeliveryVariant).filter_by(delivery_variant_id=zh_variant_id).one()
        assert variant_en.output_manifest_json["episodes"]["1"]["nodes"]["video_compose"]["reused_asset_ids"] == [
            shared_asset.asset_id
        ]
        assert variant_en.output_manifest_json["episodes"]["1"]["nodes"]["video_compose"]["errors"] == []
        assert variant_en.output_manifest_json["episodes"]["1"]["nodes"]["video_compose"]["output_paths"][
            "plain_video"
        ].endswith(f"variants/{en_variant_id}/ep01/video/final.mp4")
        assert variant_zh.output_manifest_json["episodes"]["1"]["nodes"]["video_compose"]["output_paths"][
            "captioned_video"
        ].endswith(f"variants/{zh_variant_id}/ep01/video/final-burned.mp4")
        assert variant_en.output_manifest_json["episodes"]["1"]["nodes"]["video_compose"]["output_paths"][
            "subtitle"
        ].endswith(f"variants/{en_variant_id}/ep01/subtitles/subtitles.srt")
    finally:
        session.close()
