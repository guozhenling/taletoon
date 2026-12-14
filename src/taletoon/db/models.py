from datetime import UTC, datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from taletoon.db.base import Base


class WorkbenchTask(Base):
    __tablename__ = "workbench_tasks"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    task_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    input_payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    input_summary: Mapped[dict] = mapped_column(JSON, nullable=False)
    result_payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error_payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    progress_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    warnings: Mapped[list] = mapped_column(JSON, nullable=True)
    artifacts: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class WorkbenchTaskEvent(Base):
    __tablename__ = "workbench_task_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    details: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class AutonomousProductionSubmission(Base):
    """Canonical ownership record for one caller-provided autonomous job key."""

    __tablename__ = "autonomous_production_submissions"

    id: Mapped[int] = mapped_column(primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False, unique=True, index=True)
    task_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    project_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    source_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    settings_snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))


class ModelSetting(Base):
    """Persisted model configuration (text or multimodal).

    Stores provider/base_url/model_name/enabled + capabilities/strategy JSON.
    API keys are NEVER stored here — only a ``has_api_key`` boolean. The real
    key lives in the environment / .env, so a read response can safely surface
    key-presence status without leaking the secret.
    """

    __tablename__ = "model_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    model_type: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    provider: Mapped[str] = mapped_column(String(64))
    base_url: Mapped[str] = mapped_column(String(512), default="")
    model_name: Mapped[str] = mapped_column(String(128))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    capabilities_json: Mapped[dict] = mapped_column(JSON, default=dict)
    strategy_json: Mapped[dict] = mapped_column(JSON, default=dict)
    has_api_key: Mapped[bool] = mapped_column(Boolean, default=False)
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_test_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_test_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class PicturebookProject(Base):
    """One toddler-English picturebook short-video generation project."""

    __tablename__ = "picturebook_projects"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(255), index=True)
    target_word: Mapped[str] = mapped_column(String(128), index=True)
    target_word_cn: Mapped[str] = mapped_column(String(128), default="")
    age_range: Mapped[str] = mapped_column(String(32), default="3-5")
    template_id: Mapped[str] = mapped_column(String(128), default="object_intro_4_shots")
    generation_mode: Mapped[str] = mapped_column(String(32), default="legacy", index=True)
    story_template_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    story_template_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    story_plan_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    story_plan_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    story_adaptation_json: Mapped[dict] = mapped_column(JSON, default=dict)
    source_type: Mapped[str] = mapped_column(String(32), default="manual", index=True)
    source_ref_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    story_library_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    story_library_version_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    story_source_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source_report_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    primary_source_report_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    aspect_ratio: Mapped[str] = mapped_column(String(16), default="9:16")
    # fairy_tale_comic_v2: distinguish new full-story comic projects from legacy modes.
    # Nullable + no backfill so historical rows keep their original generation_mode only.
    project_kind: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    story_brief: Mapped[dict] = mapped_column(JSON, default=dict)
    continuity_bible: Mapped[dict] = mapped_column(JSON, default=dict)
    character_bible: Mapped[dict] = mapped_column(JSON, default=dict)
    style_bible: Mapped[dict] = mapped_column(JSON, default=dict)
    safety_rules: Mapped[dict] = mapped_column(JSON, default=dict)
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    subtitle_config_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    report_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    final_video_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    asset_bundle_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class PicturebookPage(Base):
    """One page/shot in a picturebook project."""

    __tablename__ = "picturebook_pages"

    id: Mapped[int] = mapped_column(primary_key=True)
    page_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    project_id: Mapped[str] = mapped_column(String(64), index=True)
    page_no: Mapped[int] = mapped_column(Integer, index=True)
    time_range: Mapped[str | None] = mapped_column(String(64), nullable=True)
    learning_goal: Mapped[str] = mapped_column(String(64), default="")
    english_sentence: Mapped[str] = mapped_column(Text)
    chinese_gloss: Mapped[str | None] = mapped_column(Text, nullable=True)
    tts_text: Mapped[str] = mapped_column(Text)
    visual_prompt: Mapped[str] = mapped_column(Text)
    camera_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    action_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    negative_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    subtitle_position: Mapped[str] = mapped_column(String(32), default="bottom")
    image_asset_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    audio_asset_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="planned", index=True)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class PicturebookAsset(Base):
    """Generated file asset for a picturebook project."""

    __tablename__ = "picturebook_assets"

    id: Mapped[int] = mapped_column(primary_key=True)
    asset_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    project_id: Mapped[str] = mapped_column(String(64), index=True)
    page_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    asset_type: Mapped[str] = mapped_column(String(32), index=True)
    path: Mapped[str] = mapped_column(Text)
    public_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    mime_type: Mapped[str] = mapped_column(String(128), default="application/octet-stream")
    provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    asset_metadata: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))


class PicturebookDeliveryVariant(Base):
    """One persisted delivery variant for a picturebook project."""

    __tablename__ = "picturebook_delivery_variants"
    __table_args__ = (
        Index(
            "ix_picturebook_delivery_variants_delivery_variant_id",
            "delivery_variant_id",
            unique=True,
        ),
        Index("ix_picturebook_delivery_variants_project_id", "project_id"),
        Index("ix_picturebook_delivery_variants_status", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    delivery_variant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    project_id: Mapped[str] = mapped_column(String(64), nullable=False)
    base_variant_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    language: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="draft", nullable=False)
    script_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    production_config_snapshot_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    config_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    creative_settings_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    narration_revision_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    asset_reuse_policy_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    output_manifest_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    error_payload_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class PicturebookNarrationRevision(Base):
    __tablename__ = "picturebook_narration_revisions"

    id: Mapped[int] = mapped_column(primary_key=True)
    narration_revision_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    project_id: Mapped[str] = mapped_column(String(64), index=True)
    episode_id: Mapped[str] = mapped_column(String(64), index=True)
    source_delivery_variant_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    language: Mapped[str] = mapped_column(String(16))
    origin: Mapped[str] = mapped_column(String(32))
    speed: Mapped[float] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(32), default="draft")
    script_hash: Mapped[str] = mapped_column(String(64), default="")
    quality_result_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))


class PicturebookNarrationRevisionSegment(Base):
    __tablename__ = "picturebook_narration_revision_segments"
    __table_args__ = (
        Index("ix_narration_revision_segment_sequence", "narration_revision_id", "sequence_no", unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    revision_segment_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    narration_revision_id: Mapped[str] = mapped_column(String(64), index=True)
    source_segment_id: Mapped[str] = mapped_column(String(64), index=True)
    sequence_no: Mapped[int] = mapped_column(Integer)
    spoken_text: Mapped[str] = mapped_column(Text)
    subtitle_text: Mapped[str] = mapped_column(Text)
    translation_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    editorial_role: Mapped[str] = mapped_column(String(32), default="")
    source_fact_ids_json: Mapped[list] = mapped_column(JSON, default=list)
    narrative_bridge_ids_json: Mapped[list] = mapped_column(JSON, default=list)
    quality_result_json: Mapped[dict] = mapped_column(JSON, default=dict)


class PicturebookLocalizedSegment(Base):
    """Localized narration/subtitle segment for one delivery variant."""

    __tablename__ = "picturebook_localized_segments"
    __table_args__ = (
        Index(
            "ix_picturebook_localized_segments_segment_id",
            "segment_id",
            unique=True,
        ),
        Index("ix_picturebook_localized_segments_delivery_variant_id", "delivery_variant_id"),
        Index("ix_picturebook_localized_segments_status", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    segment_id: Mapped[str] = mapped_column(String(64), nullable=False)
    delivery_variant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    page_id: Mapped[str] = mapped_column(String(64), nullable=False)
    source_segment_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    language: Mapped[str] = mapped_column(String(16), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    subtitle_text: Mapped[str] = mapped_column(Text, nullable=False)
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    audio_asset_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="draft", nullable=False)
    error_payload_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class PicturebookProductionNode(Base):
    """Persisted child node in the autonomous production DAG."""

    __tablename__ = "picturebook_production_nodes"
    __table_args__ = (
        Index("ix_picturebook_production_nodes_parent_task_id", "parent_task_id"),
        Index("ix_picturebook_production_nodes_delivery_variant_id", "delivery_variant_id"),
        Index("ix_picturebook_production_nodes_idempotency_key", "idempotency_key"),
        Index("ix_picturebook_production_nodes_status", "status"),
        Index(
            "ix_picturebook_production_nodes_delivery_variant_id_node_key",
            "delivery_variant_id",
            "node_key",
            unique=True,
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    parent_task_id: Mapped[str] = mapped_column(String(64), nullable=False)
    delivery_variant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    node_key: Mapped[str] = mapped_column(String(128), nullable=False)
    node_type: Mapped[str] = mapped_column(String(64), nullable=False)
    depends_on_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    attempt_no: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=2, nullable=False)
    progress_current: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    progress_total: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    artifact_ids_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    retryable: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    blocked_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class FairyTaleSourceRecord(Base):
    """Reviewed fairy-tale story source (abstract plot + adaptation rules only)."""

    __tablename__ = "fairy_tale_sources"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    story_key: Mapped[str] = mapped_column(String(64), index=True)
    title_zh: Mapped[str] = mapped_column(String(255))
    title_en: Mapped[str] = mapped_column(String(255))
    source_family: Mapped[str] = mapped_column(String(128), default="")
    source_language: Mapped[str] = mapped_column(String(32), default="zh")
    source_edition: Mapped[str] = mapped_column(String(64), default="internal-v2")
    source_version: Mapped[str] = mapped_column(String(64), default="v1")
    aliases_json: Mapped[list] = mapped_column(JSON, default=list)
    default_edition_label: Mapped[str] = mapped_column(String(255), default="")
    source_url: Mapped[str] = mapped_column(Text, default="")
    source_attribution: Mapped[str] = mapped_column(Text, default="系统内部审核来源")
    public_domain_review_status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    reviewed_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    review_notes: Mapped[str] = mapped_column(Text, default="")
    adaptation_policy: Mapped[str] = mapped_column(Text, default="")
    forbidden_reference_notes: Mapped[list] = mapped_column(JSON, default=list)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    source_beats_json: Mapped[list] = mapped_column(JSON, default=list)
    characters_json: Mapped[list] = mapped_column(JSON, default=list)
    story_contract_json: Mapped[dict] = mapped_column(JSON, default=dict)
    visual_policy_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class StoryLibraryItem(Base):
    """User-managed story identity, independent from the seeded fairy-tale catalog."""

    __tablename__ = "story_library_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    story_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    story_type: Mapped[str] = mapped_column(String(32), index=True)
    origin_kind: Mapped[str] = mapped_column(String(32), default="user_managed", index=True)
    collection_key: Mapped[str] = mapped_column(String(64), default="", index=True)
    seed_manifest_version: Mapped[str] = mapped_column(String(64), default="")
    system_managed: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    title_zh: Mapped[str] = mapped_column(String(255), index=True)
    title_en: Mapped[str] = mapped_column(String(255), default="")
    author_or_source: Mapped[str] = mapped_column(String(255), default="")
    source_url: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    current_version_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    approved_version_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), onupdate=lambda: datetime.now(UTC)
    )


class StoryLibraryVersion(Base):
    __tablename__ = "story_library_versions"

    id: Mapped[int] = mapped_column(primary_key=True)
    version_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    story_id: Mapped[str] = mapped_column(String(64), index=True)
    version_no: Mapped[int] = mapped_column(Integer)
    summary: Mapped[str] = mapped_column(Text)
    full_text: Mapped[str] = mapped_column(Text, default="")
    aliases_json: Mapped[list] = mapped_column(JSON, default=list)
    content_input_mode: Mapped[str] = mapped_column(String(32), default="summary_only")
    source_snapshot_json: Mapped[dict] = mapped_column(JSON, default=dict)
    source_snapshot_path: Mapped[str] = mapped_column(Text, default="")
    source_snapshot_hash: Mapped[str] = mapped_column(String(64), default="")
    source_language: Mapped[str] = mapped_column(String(16), default="")
    edition_metadata_json: Mapped[dict] = mapped_column(JSON, default=dict)
    source_mode: Mapped[str] = mapped_column(String(32), default="legacy_summary_only")
    source_edition_snapshot_json: Mapped[dict] = mapped_column(JSON, default=dict)
    author_fact_card_json: Mapped[dict] = mapped_column(JSON, default=dict)
    edit_reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))


class StoryLibraryDocument(Base):
    __tablename__ = "story_library_documents"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    version_id: Mapped[str] = mapped_column(String(64), index=True)
    storage_path: Mapped[str] = mapped_column(Text)
    original_filename: Mapped[str] = mapped_column(String(512))
    mime_type: Mapped[str] = mapped_column(String(128), default="application/octet-stream")
    byte_size: Mapped[int] = mapped_column(Integer)
    extracted_text: Mapped[str] = mapped_column(Text, default="")
    extraction_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))


class StoryLibraryReview(Base):
    __tablename__ = "story_library_reviews"

    id: Mapped[int] = mapped_column(primary_key=True)
    review_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    version_id: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(32), default="completed", index=True)
    risk_level: Mapped[str] = mapped_column(String(16), default="medium", index=True)
    risk_findings_json: Mapped[list] = mapped_column(JSON, default=list)
    source_check_json: Mapped[dict] = mapped_column(JSON, default=dict)
    completeness_check_json: Mapped[dict] = mapped_column(JSON, default=dict)
    blocking_issues_json: Mapped[list] = mapped_column(JSON, default=list)
    character_bible_json: Mapped[list] = mapped_column(JSON, default=list)
    source_beats_json: Mapped[list] = mapped_column(JSON, default=list)
    story_map_json: Mapped[list] = mapped_column(JSON, default=list)
    episode_suggestions_json: Mapped[list] = mapped_column(JSON, default=list)
    text_storyboard_json: Mapped[list] = mapped_column(JSON, default=list)
    model_config_snapshot_json: Mapped[dict] = mapped_column(JSON, default=dict)
    prompt_version: Mapped[str] = mapped_column(String(64), default="story_library_v1")
    diagnostics_json: Mapped[dict] = mapped_column(JSON, default=dict)
    fact_contract_json: Mapped[dict] = mapped_column(JSON, default=dict)
    fidelity_result_json: Mapped[dict] = mapped_column(JSON, default=dict)
    narrative_beats_json: Mapped[list] = mapped_column(JSON, default=list)
    story_quality_result_json: Mapped[dict] = mapped_column(JSON, default=dict)
    review_run_metadata_json: Mapped[dict] = mapped_column(JSON, default=dict)
    manual_override_risk: Mapped[bool] = mapped_column(Boolean, default=False)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    confirmed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejection_reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))


class StoryLibraryProjectLink(Base):
    __tablename__ = "story_library_project_links"

    id: Mapped[int] = mapped_column(primary_key=True)
    story_id: Mapped[str] = mapped_column(String(64), index=True)
    version_id: Mapped[str] = mapped_column(String(64), index=True)
    project_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))


class StoryLibrarySeries(Base):
    """A continuous story whose chapters share a production project and visual lineage."""

    __tablename__ = "story_library_series"

    id: Mapped[int] = mapped_column(primary_key=True)
    series_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    series_key: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    root_story_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    project_id: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True, index=True)
    active_visual_version_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class StoryLibrarySeriesChapter(Base):
    """One ordered, source-traceable chapter in a story-library series."""

    __tablename__ = "story_library_series_chapters"
    __table_args__ = (
        UniqueConstraint("series_id", "chapter_no", name="uq_story_series_chapter_number"),
        UniqueConstraint("series_id", "chapter_key", name="uq_story_series_chapter_key"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    series_id: Mapped[str] = mapped_column(String(64), index=True)
    chapter_key: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    chapter_no: Mapped[int] = mapped_column(Integer, index=True)
    title_zh: Mapped[str] = mapped_column(String(255), default="")
    title_en: Mapped[str] = mapped_column(String(255), default="")
    source_range_json: Mapped[dict] = mapped_column(JSON, default=dict)
    required_character_forms_json: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class StorySeriesChapterRun(Base):
    """The production state of one chapter inside its series project."""

    __tablename__ = "story_series_chapter_runs"
    __table_args__ = (UniqueConstraint("series_id", "chapter_key", name="uq_story_series_chapter_run"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    series_id: Mapped[str] = mapped_column(String(64), index=True)
    chapter_key: Mapped[str] = mapped_column(String(64), index=True)
    project_id: Mapped[str] = mapped_column(String(64), index=True)
    episode_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    visual_version_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(32), default="not_started", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class StoryAdaptationRecord(Base):
    """One version of a full-story adaptation for a project (versioned, hashable)."""

    __tablename__ = "story_adaptations"

    id: Mapped[int] = mapped_column(primary_key=True)
    adaptation_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    project_id: Mapped[str] = mapped_column(String(64), index=True)
    source_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    source_version_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    age_range: Mapped[str] = mapped_column(String(32), default="3-5")
    narration_language: Mapped[str] = mapped_column(String(16), default="en")
    pacing_preference: Mapped[str] = mapped_column(String(32), default="auto")
    episode_strategy: Mapped[str] = mapped_column(String(32), default="single_story")
    story_quality_contract_version: Mapped[str] = mapped_column(String(32), default="legacy")
    story_fact_ledger_json: Mapped[list] = mapped_column(JSON, default=list)
    narrative_bridges_json: Mapped[list] = mapped_column(JSON, default=list)
    scene_beats_json: Mapped[list] = mapped_column(JSON, default=list)
    character_lifecycle_ledger_json: Mapped[list] = mapped_column(JSON, default=list)
    independent_review_json: Mapped[dict] = mapped_column(JSON, default=dict)
    full_synopsis: Mapped[str] = mapped_column(Text, default="")
    character_bible_json: Mapped[list] = mapped_column(JSON, default=list)
    story_map_json: Mapped[list] = mapped_column(JSON, default=list)
    source_beat_coverage_json: Mapped[dict] = mapped_column(JSON, default=dict)
    quality_result_json: Mapped[dict] = mapped_column(JSON, default=dict)
    prompt_version: Mapped[str] = mapped_column(String(64), default="fairy_tale_v2_adaptation_v1")
    model_config_snapshot_json: Mapped[dict] = mapped_column(JSON, default=dict)
    story_contract_snapshot_json: Mapped[dict] = mapped_column(JSON, default=dict)
    fact_contract_hash: Mapped[str] = mapped_column(String(64), default="")
    narrative_beats_json: Mapped[list] = mapped_column(JSON, default=list)
    fidelity_result_json: Mapped[dict] = mapped_column(JSON, default=dict)
    visual_bible_json: Mapped[dict] = mapped_column(JSON, default=dict)
    generation_diagnostics_json: Mapped[dict] = mapped_column(JSON, default=dict)
    planning_prompt_versions_json: Mapped[dict] = mapped_column(JSON, default=dict)
    review_result_json: Mapped[dict] = mapped_column(JSON, default=dict)
    plan_status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    plan_revision_no: Mapped[int] = mapped_column(Integer, default=1)
    plan_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class StoryEpisodeRecord(Base):
    """One episode of an adaptation (ordered, hashable)."""

    __tablename__ = "story_episodes"

    id: Mapped[int] = mapped_column(primary_key=True)
    episode_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    adaptation_id: Mapped[str] = mapped_column(String(64), index=True)
    episode_no: Mapped[int] = mapped_column(Integer, index=True)
    title: Mapped[str] = mapped_column(String(255), default="")
    start_story_beat_id: Mapped[str] = mapped_column(String(64), default="")
    end_story_beat_id: Mapped[str] = mapped_column(String(64), default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    opening_state_json: Mapped[dict] = mapped_column(JSON, default=dict)
    closing_state_json: Mapped[dict] = mapped_column(JSON, default=dict)
    narrative_beat_ids_json: Mapped[list] = mapped_column(JSON, default=list)
    episode_arc_json: Mapped[dict] = mapped_column(JSON, default=dict)
    ending_type: Mapped[str] = mapped_column(String(32), default="phase_resolution")
    is_final_episode: Mapped[bool] = mapped_column(Boolean, default=False)
    estimated_duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    estimated_image_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    estimated_cost_json: Mapped[dict] = mapped_column(JSON, default=dict)
    subtitle_config_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    episode_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class StoryboardFrameRecord(Base):
    """One comic storyboard frame belonging to exactly one episode."""

    __tablename__ = "storyboard_frames"

    id: Mapped[int] = mapped_column(primary_key=True)
    frame_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    episode_id: Mapped[str] = mapped_column(String(64), index=True)
    frame_no: Mapped[int] = mapped_column(Integer, index=True)
    story_beat_id: Mapped[str] = mapped_column(String(64), default="")
    narrative_beat_id: Mapped[str] = mapped_column(String(64), default="")
    dramatic_function: Mapped[str] = mapped_column(String(64), default="")
    source_beat_ids_json: Mapped[list] = mapped_column(JSON, default=list)
    source_fact_ids_json: Mapped[list] = mapped_column(JSON, default=list)
    narrative_bridge_ids_json: Mapped[list] = mapped_column(JSON, default=list)
    shot_purpose: Mapped[str] = mapped_column(String(64), default="")
    visible_characters_json: Mapped[list] = mapped_column(JSON, default=list)
    forbidden_characters_json: Mapped[list] = mapped_column(JSON, default=list)
    continuity_anchors_json: Mapped[dict] = mapped_column(JSON, default=dict)
    causal_link_json: Mapped[dict] = mapped_column(JSON, default=dict)
    emotional_transition_json: Mapped[dict] = mapped_column(JSON, default=dict)
    character_state_json: Mapped[dict] = mapped_column(JSON, default=dict)
    characters_on_screen_json: Mapped[list] = mapped_column(JSON, default=list)
    location: Mapped[str] = mapped_column(Text, default="")
    props_json: Mapped[list] = mapped_column(JSON, default=list)
    visual_action: Mapped[str] = mapped_column(Text, default="")
    emotional_state: Mapped[str] = mapped_column(String(128), default="")
    narration: Mapped[str] = mapped_column(Text, default="")
    dialogue_segments_json: Mapped[list] = mapped_column(JSON, default=list)
    subtitle_text: Mapped[str] = mapped_column(Text, default="")
    camera_direction: Mapped[str] = mapped_column(Text, default="")
    image_prompt_json: Mapped[dict] = mapped_column(JSON, default=dict)
    tts_style_json: Mapped[dict] = mapped_column(JSON, default=dict)
    previous_state_json: Mapped[dict] = mapped_column(JSON, default=dict)
    next_state_json: Mapped[dict] = mapped_column(JSON, default=dict)
    quality_checks_json: Mapped[dict] = mapped_column(JSON, default=dict)
    narration_word_count: Mapped[int] = mapped_column(Integer, default=0)
    dialogue_word_count: Mapped[int] = mapped_column(Integer, default=0)
    visual_constraints_json: Mapped[dict] = mapped_column(JSON, default=dict)
    quality_result_json: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class FairyTaleVisualVersion(Base):
    __tablename__ = "fairy_tale_visual_versions"
    id: Mapped[int] = mapped_column(primary_key=True)
    visual_version_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    project_id: Mapped[str] = mapped_column(String(64), index=True)
    adaptation_id: Mapped[str] = mapped_column(String(64), index=True)
    version_no: Mapped[int] = mapped_column(Integer, default=1)
    style_preset: Mapped[str] = mapped_column(String(64), default="european_fairy_tale_comic_v1")
    status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    parent_visual_version_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    design_spec_json: Mapped[dict] = mapped_column(JSON, default=dict)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))


class FairyTaleCharacterDesignSheet(Base):
    __tablename__ = "fairy_tale_character_design_sheets"
    id: Mapped[int] = mapped_column(primary_key=True)
    sheet_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    visual_version_id: Mapped[str] = mapped_column(String(64), index=True)
    character_id: Mapped[str] = mapped_column(String(64), index=True)
    form_key: Mapped[str] = mapped_column(String(64), default="default")
    is_recurring: Mapped[bool] = mapped_column(Boolean, default=False)
    design_spec_json: Mapped[dict] = mapped_column(JSON, default=dict)
    asset_ids_json: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(32), default="draft", index=True)


class FairyTaleComicPage(Base):
    __tablename__ = "fairy_tale_comic_pages"
    id: Mapped[int] = mapped_column(primary_key=True)
    comic_page_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    episode_id: Mapped[str] = mapped_column(String(64), index=True)
    visual_version_id: Mapped[str] = mapped_column(String(64), index=True)
    page_no: Mapped[int] = mapped_column(Integer, index=True)
    layout_template: Mapped[str] = mapped_column(String(64), default="vertical_triptych")
    canvas_aspect_ratio: Mapped[str] = mapped_column(String(16), default="9:16")
    panel_aspect_ratio: Mapped[str] = mapped_column(String(16), default="9:16")
    prompt_asset_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reference_asset_ids_json: Mapped[list] = mapped_column(JSON, default=list)
    visual_audit_json: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    image_asset_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


class FairyTaleComicPanel(Base):
    __tablename__ = "fairy_tale_comic_panels"
    id: Mapped[int] = mapped_column(primary_key=True)
    panel_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    comic_page_id: Mapped[str] = mapped_column(String(64), index=True)
    panel_no: Mapped[int] = mapped_column(Integer, index=True)
    crop_rect_json: Mapped[dict] = mapped_column(JSON, default=dict)
    character_ids_json: Mapped[list] = mapped_column(JSON, default=list)
    action: Mapped[str] = mapped_column(Text, default="")
    state_snapshot_json: Mapped[dict] = mapped_column(JSON, default=dict)


class FairyTaleNarrativeSegment(Base):
    __tablename__ = "fairy_tale_narrative_segments"
    id: Mapped[int] = mapped_column(primary_key=True)
    segment_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    panel_id: Mapped[str] = mapped_column(String(64), index=True)
    segment_no: Mapped[int] = mapped_column(Integer, index=True)
    source_segment_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    intentional_repeat: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    subtitle_en: Mapped[str] = mapped_column(Text, default="")
    subtitle_zh: Mapped[str] = mapped_column(Text, default="")
    tts_text_en: Mapped[str] = mapped_column(Text, default="")
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    subtitle_layout_json: Mapped[dict] = mapped_column(JSON, default=dict)


class LocalVideoAnalysisRun(Base):
    """Persisted analysis for one user-uploaded local video."""

    __tablename__ = "local_video_analysis_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    source_type: Mapped[str] = mapped_column(String(32), default="local_upload")
    source_platform: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source_title: Mapped[str | None] = mapped_column(String(256), nullable=True)
    source_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    tags_json: Mapped[list] = mapped_column(JSON, default=list)
    original_filename: Mapped[str] = mapped_column(String(512))
    mime_type: Mapped[str] = mapped_column(String(128))
    file_size_bytes: Mapped[int] = mapped_column(Integer)
    base64_size_bytes: Mapped[int] = mapped_column(Integer)
    local_video_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    retain_video: Mapped[bool] = mapped_column(Boolean, default=False)
    model_provider: Mapped[str] = mapped_column(String(64))
    model_name: Mapped[str] = mapped_column(String(128))
    fps: Mapped[float] = mapped_column(Float, default=2.0)
    media_resolution: Mapped[str] = mapped_column(String(32), default="default")
    analysis_mode: Mapped[str] = mapped_column(String(32), default="full")
    analysis_status: Mapped[str] = mapped_column(String(32), index=True, default="pending")
    parse_status: Mapped[str] = mapped_column(String(32), default="pending")
    summary_json: Mapped[dict] = mapped_column(JSON, default=dict)
    hook_json: Mapped[dict] = mapped_column(JSON, default=dict)
    storyboard_json: Mapped[dict] = mapped_column(JSON, default=dict)
    visual_style_json: Mapped[dict] = mapped_column(JSON, default=dict)
    audio_style_json: Mapped[dict] = mapped_column(JSON, default=dict)
    retention_json: Mapped[dict] = mapped_column(JSON, default=dict)
    creative_patterns_json: Mapped[dict] = mapped_column(JSON, default=dict)
    generation_assets_json: Mapped[dict] = mapped_column(JSON, default=dict)
    markdown_report: Mapped[str | None] = mapped_column(Text, nullable=True)
    report_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    raw_model_response_json: Mapped[dict] = mapped_column(JSON, default=dict)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class ProviderUsage(Base):
    """What one production step used from a paid provider (images, narration characters,
    review calls, text tokens), for the actual-cost figure on the production page."""

    __tablename__ = "provider_usage"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[str] = mapped_column(String(64), index=True)
    node_key: Mapped[str] = mapped_column(String(255), default="")
    provider: Mapped[str] = mapped_column(String(32))
    unit: Mapped[str] = mapped_column(String(32))
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
