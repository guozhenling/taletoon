from __future__ import annotations

from types import SimpleNamespace

from pydantic import ValidationError
import pytest

from taletoon.model_settings.service import ProviderRuntimeConfig
from taletoon.picturebook.production_models import (
    DeliveryVariant,
    LocalizedSegment,
    ProductionConfigSnapshot,
    ProductionJob,
    ProductionJobStatus,
    ProductionNode,
    ProductionNodeStatus,
    normalize_delivery_config,
    normalize_fairy_tale_creative_settings,
)


def test_fairy_tale_settings_default_to_full_bilingual_source_faithful_16_9() -> None:
    settings = normalize_fairy_tale_creative_settings({})

    assert settings.pacing == "auto"
    assert settings.adaptation_strength == "source_faithful"
    assert settings.visual_style_preset == "european_fairy_tale_comic_v1"
    assert settings.aspect_ratio == "16:9"
    assert settings.delivery_languages == ("en", "zh")
    assert settings.english_voice.speed == 1.0
    assert settings.chinese_voice.speed == 1.05
    assert settings.bgm.enabled is False


def test_fairy_tale_page_turn_defaults_to_gentle_book_without_sound() -> None:
    settings = normalize_fairy_tale_creative_settings({})

    assert settings.page_turn.preset == "gentle_book"
    assert settings.page_turn.duration_ms == 600
    assert settings.page_turn.direction == "right_to_left"
    assert settings.page_turn.sound_enabled is False


def test_delivery_snapshot_preserves_explicit_page_turn_choice() -> None:
    snapshot = normalize_delivery_config(
        "zh",
        {"page_turn": {"preset": "brisk_book", "sound_enabled": True}},
    )

    assert snapshot.page_turn.duration_ms == 250
    assert snapshot.page_turn.direction == "right_to_left"
    assert snapshot.page_turn.sound_enabled is True


@pytest.mark.parametrize(
    "payload",
    [
        {"age_range": "3-6"},
        {"page_count": 12},
        {"target_duration_seconds": 90},
        {"pacing": "serial"},
    ],
)
def test_fairy_tale_settings_reject_removed_long_form_configuration(
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValueError, match="完整长篇"):
        normalize_fairy_tale_creative_settings(payload)


def test_fairy_tale_settings_normalize_legacy_voice_and_speed_aliases() -> None:
    settings = normalize_fairy_tale_creative_settings(
        {
            "voice": "nova",
            "speed": 1.15,
            "voice_volume": 1.2,
            "subtitle_mode": "bilingual",
            "aspect_ratio": "9:16",
            "bgm": {"asset_id": None, "enabled": True},
        }
    )

    assert settings.english_voice.voice == "nova"
    assert settings.chinese_voice.voice == "nova"
    assert settings.english_voice.speed == 1.15
    assert settings.chinese_voice.speed == 1.15
    assert settings.shared_volume == 1.2
    assert settings.english_voice.volume == 1.2
    assert settings.chinese_voice.volume == 1.2
    assert settings.aspect_ratio == "16:9"
    assert settings.bgm.enabled is False
    assert "voice" not in settings.model_dump(mode="json")
    assert "subtitle_mode" not in settings.model_dump(mode="json")


def test_fairy_tale_settings_accept_complete_legacy_delivery_snapshot() -> None:
    legacy_snapshot = normalize_delivery_config(
        "zh",
        {
            "voice": {"voice": "nova", "speed": 1.1},
            "render": {"aspect_ratio": "9:16"},
        },
    )

    settings = normalize_fairy_tale_creative_settings(legacy_snapshot.model_dump(mode="json"))

    assert settings.english_voice.voice == "nova"
    assert settings.chinese_voice.voice == "nova"
    assert settings.aspect_ratio == "16:9"


def test_fairy_tale_settings_disable_bgm_for_blank_asset_id() -> None:
    settings = normalize_fairy_tale_creative_settings({"bgm": {"asset_id": "   ", "enabled": True}})

    assert settings.bgm.asset_id is None
    assert settings.bgm.enabled is False


def test_fairy_tale_settings_validate_concurrency_and_retry_bounds() -> None:
    with pytest.raises(ValidationError):
        normalize_fairy_tale_creative_settings({"concurrency": {"image": 0}})
    with pytest.raises(ValidationError):
        normalize_fairy_tale_creative_settings({"retry": {"max_attempts": 3}})


def test_normalize_delivery_config_uses_spec_defaults_for_english() -> None:
    snapshot = normalize_delivery_config("en", {})

    assert snapshot.subtitle.mode == "bilingual"
    assert snapshot.subtitle.style == "movie_bottom"
    assert snapshot.subtitle.position == "bottom_safe"
    assert snapshot.subtitle.font_size == "medium"
    assert snapshot.subtitle.custom_font_size is None
    assert snapshot.subtitle.safe_margin == 48
    assert snapshot.voice.provider == "configured_provider"
    assert snapshot.voice.model == "configured_model"
    assert snapshot.voice.voice == "alloy"
    assert snapshot.voice.speed == 0.85
    assert snapshot.voice.volume == 1.0
    assert snapshot.bgm.asset_id is None
    assert snapshot.bgm.volume == 0.18
    assert snapshot.render.aspect_ratio == "16:9"
    assert snapshot.concurrency.image == 3
    assert snapshot.concurrency.tts == 5
    assert snapshot.retry.max_attempts == 2


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"subtitle_mode": "both"}, "不支持的字幕语言模式"),
        ({"subtitle_style": "neon"}, "不支持的字幕样式"),
        ({"subtitle_position": "absolute"}, "不支持的字幕位置"),
        ({"subtitle_font_size": "huge"}, "不支持的字幕字号"),
    ],
)
def test_normalize_delivery_config_rejects_invalid_subtitle_values(
    payload: dict[str, object],
    message: str,
) -> None:
    with pytest.raises(ValidationError, match=message):
        normalize_delivery_config("en", payload)


def test_normalize_delivery_config_defaults_zh_to_zh_only_but_keeps_explicit_override() -> None:
    default_snapshot = normalize_delivery_config("zh", {})
    override_snapshot = normalize_delivery_config("zh", {"subtitle_mode": "bilingual"})

    assert default_snapshot.subtitle.mode == "zh_only"
    assert override_snapshot.subtitle.mode == "bilingual"


def test_normalize_delivery_config_forces_fairy_tale_landscape_render() -> None:
    snapshot = normalize_delivery_config(
        "en",
        {
            "aspect_ratio": "9:16",
            "render": {"aspect_ratio": "1:1"},
        },
    )

    assert snapshot.render.aspect_ratio == "16:9"


def test_config_hash_is_stable_for_equivalent_logical_configs() -> None:
    default_snapshot = normalize_delivery_config("en", {})
    explicit_snapshot = normalize_delivery_config(
        "en",
        {
            "retry": {"max_attempts": 2},
            "concurrency": {"tts": 5, "image": 3},
            "render": {"aspect_ratio": "9:16"},
            "bgm": {"asset_id": None, "volume": 0.18},
            "voice": {
                "provider": "configured_provider",
                "model": "configured_model",
                "voice": "alloy",
                "speed": 0.85,
                "volume": 1.0,
            },
            "subtitle": {
                "position": "bottom_safe",
                "font_size": "medium",
                "style": "movie_bottom",
                "safe_margin": 48,
                "mode": "bilingual",
                "custom_font_size": None,
            },
        },
    )

    assert explicit_snapshot == default_snapshot
    assert explicit_snapshot.config_hash == default_snapshot.config_hash


def test_from_project_redacts_runtime_secrets_and_defaults_zh_mode() -> None:
    project = SimpleNamespace(
        aspect_ratio="9:16",
        subtitle_config_json={
            "subtitle_mode": "bilingual_burned_in",
            "subtitle_style": "storybook_safe",
            "subtitle_position": "top_safe",
            "subtitle_font_size": "custom",
            "subtitle_custom_font_size": 54,
            "subtitle_safe_margin": 64,
        },
        settings={
            "tts_style": {"voice": "nova", "speed": 1.15},
            "voice_volume": 1.2,
            "bgm_volume": 0.24,
            "concurrency": {"image": 4, "tts": 6},
            "retry": {"max_attempts": 2},
        },
    )
    runtime = ProviderRuntimeConfig(
        kind="tts",
        provider="openai_compatible",
        base_url="https://secret.example.test/v1",
        model_name="gpt-4o-mini-tts",
        api_key="sk-secret",
        has_api_key=True,
        api_key_source="env",
    )

    snapshot = ProductionConfigSnapshot.from_project(project, language="zh", voice_runtime=runtime)
    dumped = snapshot.model_dump(mode="json")

    assert snapshot.subtitle.mode == "zh_only"
    assert snapshot.subtitle.style == "storybook_safe"
    assert snapshot.subtitle.position == "top_safe"
    assert snapshot.subtitle.font_size == "custom"
    assert snapshot.subtitle.custom_font_size == 54.0
    assert snapshot.subtitle.safe_margin == 64
    assert snapshot.voice.provider == "openai_compatible"
    assert snapshot.voice.model == "gpt-4o-mini-tts"
    assert snapshot.voice.voice == "nova"
    assert snapshot.voice.speed == 1.15
    assert snapshot.voice.volume == 1.2
    assert snapshot.bgm.volume == 0.24
    assert snapshot.concurrency.image == 4
    assert snapshot.concurrency.tts == 6
    assert snapshot.render.aspect_ratio == "16:9"
    assert "api_key" not in dumped["voice"]
    assert "base_url" not in dumped["voice"]


def test_from_project_accepts_legacy_tts_voice_without_runtime_metadata() -> None:
    project = SimpleNamespace(
        aspect_ratio="9:16",
        subtitle_config_json={},
        settings={
            "tts_style": {"voice": "nova", "speed": 1.15},
            "voice_volume": 1.2,
        },
    )

    snapshot = ProductionConfigSnapshot.from_project(project, language="en", voice_runtime=None)

    assert snapshot.voice.provider == "configured_provider"
    assert snapshot.voice.model == "configured_model"
    assert snapshot.voice.voice == "nova"
    assert snapshot.voice.speed == 1.15
    assert snapshot.voice.volume == 1.2


def test_from_project_prefers_explicit_nested_sections_over_legacy_aliases() -> None:
    project = SimpleNamespace(
        aspect_ratio="9:16",
        subtitle_config_json={
            "subtitle_mode": "bilingual_burned_in",
            "subtitle_style": "movie_bottom",
        },
        settings={
            "tts_style": {"voice": "nova", "speed": 0.9},
            "voice_volume": 1.2,
        },
    )

    snapshot = ProductionConfigSnapshot.from_project(
        project,
        language="en",
        payload={
            "subtitle": {"mode": "en_only", "style": "comic_bubble"},
            "voice": {"speed": 1.2, "volume": 0.7},
        },
    )

    assert snapshot.subtitle.mode == "en_only"
    assert snapshot.subtitle.style == "comic_bubble"
    assert snapshot.voice.voice == "nova"
    assert snapshot.voice.speed == 1.2
    assert snapshot.voice.volume == 0.7


def test_delivery_variant_rejects_unsupported_language() -> None:
    with pytest.raises(ValidationError, match="language 只支持 en 或 zh"):
        DeliveryVariant(
            delivery_variant_id="variant-fr",
            project_id="project-1",
            base_variant_id=None,
            language="fr",
            status="draft",
            config_snapshot=normalize_delivery_config("en", {}),
        )


def test_delivery_variant_model_dump_includes_config_hash() -> None:
    variant = DeliveryVariant(
        delivery_variant_id="variant-en",
        project_id="project-1",
        base_variant_id=None,
        language="en",
        status="draft",
        config_snapshot=normalize_delivery_config("en", {}),
    )

    dumped = variant.model_dump(mode="json")

    assert dumped["config_hash"] == variant.config_snapshot.config_hash


def test_localized_segment_rejects_unsupported_language() -> None:
    with pytest.raises(ValidationError, match="language 只支持 en 或 zh"):
        LocalizedSegment(
            segment_id="segment-1",
            delivery_variant_id="variant-en",
            page_id="page-1",
            source_segment_id=None,
            language="fr",
            text="Narration",
            subtitle_text="Narration",
            sequence_no=1,
            duration_ms=None,
            status="draft",
        )


def test_production_job_exposes_typed_parent_contract_with_progress() -> None:
    job = ProductionJob(
        job_id="job-1",
        task_id="task-1",
        project_id="project-1",
        delivery_variant_id="variant-en",
        status=ProductionJobStatus.running,
        current_stage="video_compose",
        progress_current=5,
        progress_total=8,
    )

    dumped = job.model_dump(mode="json")

    assert dumped == {
        "job_id": "job-1",
        "task_id": "task-1",
        "project_id": "project-1",
        "delivery_variant_id": "variant-en",
        "status": "running",
        "current_stage": "video_compose",
        "progress_current": 5,
        "progress_total": 8,
        "error_payload": None,
    }


def test_production_job_rejects_inconsistent_progress() -> None:
    with pytest.raises(ValidationError, match="progress_current 不能超过 progress_total"):
        ProductionJob(
            job_id="job-1",
            task_id="task-1",
            project_id="project-1",
            delivery_variant_id="variant-en",
            status=ProductionJobStatus.running,
            current_stage="video_compose",
            progress_current=9,
            progress_total=8,
        )


def test_production_job_requires_full_progress_when_succeeded() -> None:
    with pytest.raises(ValidationError, match="succeeded 父任务必须完成全部进度"):
        ProductionJob(
            job_id="job-1",
            task_id="task-1",
            project_id="project-1",
            delivery_variant_id="variant-en",
            status=ProductionJobStatus.succeeded,
            current_stage="completed",
            progress_current=7,
            progress_total=8,
        )


def test_production_job_status_allows_only_spec_transitions() -> None:
    assert ProductionJobStatus.queued.can_transition_to(ProductionJobStatus.running) is True
    assert ProductionJobStatus.running.can_transition_to(ProductionJobStatus.paused) is True
    assert ProductionJobStatus.paused.can_transition_to(ProductionJobStatus.running) is True
    assert ProductionJobStatus.running.can_transition_to(ProductionJobStatus.succeeded) is True
    assert ProductionJobStatus.queued.can_transition_to(ProductionJobStatus.succeeded) is False


def test_production_job_status_keeps_terminal_states_immutable() -> None:
    assert ProductionJobStatus.succeeded.is_terminal is True
    assert ProductionJobStatus.failed.is_terminal is True
    assert ProductionJobStatus.cancelled.is_terminal is True
    assert ProductionJobStatus.succeeded.can_transition_to(ProductionJobStatus.running) is False
    assert ProductionJobStatus.cancelled.can_transition_to(ProductionJobStatus.paused) is False


def test_production_node_status_supports_retryable_resume_paths() -> None:
    assert ProductionNodeStatus.pending.can_transition_to(ProductionNodeStatus.running) is True
    assert ProductionNodeStatus.retryable_failed.can_transition_to(ProductionNodeStatus.pending) is True
    assert ProductionNodeStatus.blocked.can_transition_to(ProductionNodeStatus.running) is True
    assert ProductionNodeStatus.running.can_transition_to(ProductionNodeStatus.succeeded) is True


def test_production_node_status_keeps_terminal_states_immutable() -> None:
    assert ProductionNodeStatus.succeeded.is_terminal is True
    assert ProductionNodeStatus.cancelled.is_terminal is True
    assert ProductionNodeStatus.succeeded.can_transition_to(ProductionNodeStatus.running) is False
    assert ProductionNodeStatus.cancelled.can_transition_to(ProductionNodeStatus.pending) is False


def test_production_node_rejects_retryable_failed_when_no_attempts_remain() -> None:
    with pytest.raises(ValidationError, match="retryable_failed"):
        ProductionNode(
            node_key="tts:segment-1",
            node_type="tts_segment",
            depends_on=(),
            status=ProductionNodeStatus.retryable_failed,
            attempt_no=2,
            max_attempts=2,
            idempotency_key="idem-tts-1",
            progress_current=0,
            progress_total=1,
        )


def test_production_node_graph_rejects_duplicate_node_keys() -> None:
    duplicate_nodes = (
        ProductionNode(
            node_key="page:1",
            node_type="comic_page_image",
            depends_on=(),
            status=ProductionNodeStatus.pending,
            attempt_no=0,
            max_attempts=2,
            idempotency_key="idem-page-1",
            progress_current=0,
            progress_total=1,
        ),
        ProductionNode(
            node_key="page:1",
            node_type="quality_check",
            depends_on=(),
            status=ProductionNodeStatus.pending,
            attempt_no=0,
            max_attempts=2,
            idempotency_key="idem-quality-1",
            progress_current=0,
            progress_total=1,
        ),
    )

    with pytest.raises(ValueError, match="duplicate node_key"):
        ProductionNode.validate_graph(duplicate_nodes)


def test_production_node_graph_rejects_missing_dependency_references() -> None:
    nodes = (
        ProductionNode(
            node_key="video:1",
            node_type="video_compose",
            depends_on=("missing:image",),
            status=ProductionNodeStatus.pending,
            attempt_no=0,
            max_attempts=2,
            idempotency_key="idem-video-1",
            progress_current=0,
            progress_total=1,
        ),
    )

    with pytest.raises(ValueError, match="unknown dependency"):
        ProductionNode.validate_graph(nodes)


def test_production_node_graph_rejects_dependency_cycles() -> None:
    cyclic_nodes = (
        ProductionNode(
            node_key="page:1",
            node_type="comic_page_image",
            depends_on=("tts:1",),
            status=ProductionNodeStatus.pending,
            attempt_no=0,
            max_attempts=2,
            idempotency_key="idem-page-1",
            progress_current=0,
            progress_total=1,
        ),
        ProductionNode(
            node_key="tts:1",
            node_type="tts_segment",
            depends_on=("page:1",),
            status=ProductionNodeStatus.pending,
            attempt_no=0,
            max_attempts=2,
            idempotency_key="idem-tts-1",
            progress_current=0,
            progress_total=1,
        ),
    )

    with pytest.raises(ValueError, match="dependency cycle"):
        ProductionNode.validate_graph(cyclic_nodes)


def test_production_node_graph_accepts_valid_topology() -> None:
    valid_nodes = (
        ProductionNode(
            node_key="page:1",
            node_type="comic_page_image",
            depends_on=(),
            status=ProductionNodeStatus.succeeded,
            attempt_no=1,
            max_attempts=2,
            idempotency_key="idem-page-1",
            progress_current=1,
            progress_total=1,
        ),
        ProductionNode(
            node_key="tts:1",
            node_type="tts_segment",
            depends_on=(),
            status=ProductionNodeStatus.succeeded,
            attempt_no=1,
            max_attempts=2,
            idempotency_key="idem-tts-1",
            progress_current=1,
            progress_total=1,
        ),
        ProductionNode(
            node_key="video:1",
            node_type="video_compose",
            depends_on=("page:1", "tts:1"),
            status=ProductionNodeStatus.pending,
            attempt_no=0,
            max_attempts=2,
            idempotency_key="idem-video-1",
            progress_current=0,
            progress_total=1,
        ),
    )

    assert ProductionNode.validate_graph(valid_nodes) == valid_nodes
