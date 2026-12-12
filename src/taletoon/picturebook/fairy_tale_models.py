"""童话漫画短片生产 v2 领域模型与 JSON 契约。

这是独立于旧 ``story_narrative_v1`` 固定句式绘本的完整故事领域。模型只描述
完整改编、剧集、分镜和来源审核信息的结构契约，不包含 DB、不包含 LLM 调用。
LLM 阶段产出这些草稿，质量门禁校验它们，仓储层持久化它们。
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator


class StorySourceReviewStatus(str, Enum):
    """来源公版/审核状态。仅表达系统内部审核结论，不构成法律意见。"""

    PENDING = "pending"
    REVIEWED = "reviewed"
    REJECTED = "rejected"


class VisualVersionStatus(str, Enum):
    DRAFT = "draft"
    APPROVED = "approved"
    SUPERSEDED = "superseded"


class ComicPageStatus(str, Enum):
    DRAFT = "draft"
    CONFIRMED = "confirmed"
    PRODUCED = "produced"


class NarrativeSegmentDraft(BaseModel):
    """One bilingual, speakable fragment inside a stable comic panel."""

    subtitle_en: str
    subtitle_zh: str
    tts_text_en: str
    estimated_duration_ms: int = 0
    subtitle_layout: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_bilingual_caption(self) -> NarrativeSegmentDraft:
        if not self.subtitle_en.strip() or not self.subtitle_zh.strip() or not self.tts_text_en.strip():
            raise ValueError("中英字幕和英文配音文本不能为空")
        if self.subtitle_en.strip() == self.subtitle_zh.strip():
            raise ValueError("中文释义不能与英文字幕相同")
        if self.subtitle_en.count("\n") >= 2 or self.subtitle_zh.count("\n") >= 2:
            raise ValueError("每种字幕最多两行，应拆分为多个片段")
        return self


class ComicPanelDraft(BaseModel):
    panel_no: int
    crop_rect: dict[str, float]
    character_ids: list[str]
    action: str
    state_snapshot: dict[str, Any] = Field(default_factory=dict)
    segments: list[NarrativeSegmentDraft]

    @model_validator(mode="after")
    def _validate_segments(self) -> ComicPanelDraft:
        if not 1 <= len(self.segments) <= 3:
            raise ValueError("一个漫画格必须包含 1-3 个叙事片段")
        return self


class ComicPageDraft(BaseModel):
    page_no: int
    layout_template: str
    panels: list[ComicPanelDraft]

    @model_validator(mode="after")
    def _validate_panels(self) -> ComicPageDraft:
        if self.layout_template == "landscape_quad_v2":
            if len(self.panels) != 4:
                raise ValueError("landscape_quad_v2 漫画页必须包含 4 个漫画格")
        elif self.layout_template == "landscape_single_v2":
            if len(self.panels) != 1:
                raise ValueError("landscape_single_v2 漫画页必须包含 1 个漫画格")
        elif not 2 <= len(self.panels) <= 3:
            raise ValueError("一张旧版漫画页必须包含 2-3 个漫画格")
        return self


class FairyTaleEndingType(str, Enum):
    """单集结尾类型。最终集必须为 final_resolution。"""

    CLIFFHANGER = "cliffhanger"
    PHASE_RESOLUTION = "phase_resolution"
    FINAL_RESOLUTION = "final_resolution"


class SourceStoryBeat(BaseModel):
    """来源必选/可选剧情节点（抽象剧情，不含现代译文或视觉表达）。"""

    beat_id: str
    summary: str
    required: bool = True
    must_be_resolved_by: str | None = None
    order: int | None = None


class SourceCharacter(BaseModel):
    character_id: str
    name: str
    role: str
    goal: str
    aliases: list[str] = Field(default_factory=list)
    is_recurring: bool = True


class FairyTaleSource(BaseModel):
    """已审核的童话故事来源。"""

    source_id: str
    story_key: str
    title_zh: str
    title_en: str
    source_family: str
    source_language: str = "zh"
    source_edition: str = "internal-v2"
    source_version: str = "v1"
    aliases: list[str] = Field(default_factory=list)
    default_edition_label: str = ""
    source_url: str = ""
    source_attribution: str = "系统内部审核来源"
    public_domain_review_status: StorySourceReviewStatus = StorySourceReviewStatus.PENDING
    reviewed_at: str | None = None
    review_notes: str = ""
    adaptation_policy: str = ""
    forbidden_reference_notes: list[str] = Field(default_factory=list)
    active: bool = True
    source_beats: list[SourceStoryBeat] = Field(default_factory=list)
    characters: list[SourceCharacter] = Field(default_factory=list)
    story_contract: dict[str, Any] = Field(default_factory=dict)
    visual_policy: dict[str, Any] = Field(default_factory=dict)
    # The approved full text, when the story library has one. Only the planning
    # prompt reads it (to find the details the reasoning depends on); it is
    # excluded from dumps so it never bloats snapshots or fingerprints.
    source_text: str = Field(default="", exclude=True)

    @field_validator("source_beats")
    @classmethod
    def _no_duplicate_beats(cls, beats: list[SourceStoryBeat]) -> list[SourceStoryBeat]:
        ids = [beat.beat_id for beat in beats]
        if len(ids) != len(set(ids)):
            raise ValueError("source_beats 包含重复 beat_id")
        return beats


CHARACTER_KINDS = ("person", "creature", "object")
# Placeholder written by older visual versions instead of a real costume.
LEGACY_WARDROBE_PLACEHOLDER = "待确认的固定服装"


class CharacterAppearance(BaseModel):
    """Canonical, drawable look of one character, shared by its design sheet and every page.

    Every field is optional: older adaptations and deterministic fallbacks have no
    appearance, and the image prompts then ask for an original, simple design.
    """

    kind: str = "person"
    age: str = ""
    build: str = ""
    face_and_hair: str = ""
    outfit: str = ""
    palette: list[str] = Field(default_factory=list)
    signature_props: list[str] = Field(default_factory=list)
    distinctive_features: str = ""

    @model_validator(mode="before")
    @classmethod
    def _tolerate_model_output(cls, value: Any) -> Any:
        """LLM output is advisory: coerce loose shapes instead of failing the whole adaptation."""
        if not isinstance(value, dict):
            return {}
        cleaned: dict[str, Any] = {}
        for key in ("age", "build", "face_and_hair", "outfit", "distinctive_features"):
            text = value.get(key)
            if text is not None and not isinstance(text, (dict, list)):
                cleaned[key] = str(text).strip()
        for key in ("palette", "signature_props"):
            items = value.get(key)
            if isinstance(items, str):
                items = [part for part in items.replace(";", ",").split(",")]
            if isinstance(items, list):
                cleaned[key] = [str(item).strip() for item in items if str(item).strip()][:6]
        kind = str(value.get("kind") or "person").strip().lower()
        cleaned["kind"] = kind if kind in CHARACTER_KINDS else "person"
        return cleaned

    def is_empty(self) -> bool:
        return not any(
            (
                self.age,
                self.build,
                self.face_and_hair,
                self.outfit,
                self.palette,
                self.signature_props,
                self.distinctive_features,
            )
        )

    def describe(self) -> str:
        """One compact English description, e.g. for a page prompt's cast list."""
        parts = [
            self.age,
            self.build,
            self.face_and_hair,
            f"wearing {self.outfit}" if self.outfit and self.kind != "object" else self.outfit,
            f"colours: {', '.join(self.palette)}" if self.palette else "",
            f"always with {', '.join(self.signature_props)}" if self.signature_props else "",
            self.distinctive_features,
        ]
        return "; ".join(part for part in parts if part)


class AdaptationCharacter(BaseModel):
    character_id: str
    name: str
    role: str
    goal: str
    canonical_character_id: str = ""
    aliases: list[str] = Field(default_factory=list)
    is_recurring: bool = True
    appearance: CharacterAppearance = Field(default_factory=CharacterAppearance)

    @field_validator("appearance", mode="before")
    @classmethod
    def _appearance_or_empty(cls, value: Any) -> Any:
        return value if isinstance(value, (dict, CharacterAppearance)) else {}


KEY_DETAIL_ROLES = ("setup", "clue", "inference", "payoff")


class KeyDetail(BaseModel):
    """A piece of story logic the audience must *hear* to follow what happens later.

    ``setup`` plants a fact that later works as evidence or a reason (the old olives
    had gone rotten); ``clue`` is what a character notices (the olives look fresh);
    ``inference`` is the conclusion drawn from it (so someone replaced them), with
    the ``question`` a viewer should be able to answer from the narration alone;
    ``payoff`` is the consequence that closes the loop.
    """

    role: str = "setup"
    text: str
    question: str = ""

    @field_validator("role")
    @classmethod
    def _known_role(cls, value: str) -> str:
        role = str(value or "").strip().lower()
        return role if role in KEY_DETAIL_ROLES else "setup"


class StoryMapNode(BaseModel):
    beat_id: str
    summary: str
    order: int
    key_details: list[KeyDetail] = Field(default_factory=list)


class StoryFactLedgerEntry(BaseModel):
    """Immutable fact extracted from the approved story version."""

    fact_id: str
    text: str
    order: int
    source_beat_id: str = ""
    fact_type: str = "plot"
    must_preserve: bool = True
    key_details: list[KeyDetail] = Field(default_factory=list)


class NarrativeBridge(BaseModel):
    """Safe expansion that explains a source fact without changing it."""

    bridge_id: str
    expansion_reason: str
    text: str
    source_fact_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _requires_source_fact(self) -> NarrativeBridge:
        if not self.source_fact_ids:
            raise ValueError("narrative bridge must reference source_fact_ids")
        if not self.expansion_reason.strip() or not self.text.strip():
            raise ValueError("narrative bridge requires expansion_reason and text")
        return self


class StorySceneBeat(BaseModel):
    """A readable scene unit between source facts and storyboard frames."""

    beat_id: str
    scene_purpose: str
    source_fact_ids: list[str] = Field(default_factory=list)
    narrative_bridge_ids: list[str] = Field(default_factory=list)
    location: str = ""
    time_of_day: str = ""
    visible_characters: list[str] = Field(default_factory=list)
    forbidden_characters: list[str] = Field(default_factory=list)
    character_aliases: dict[str, str] = Field(default_factory=dict)
    character_goal: str = ""
    obstacle: str = ""
    visible_action: str = ""
    emotional_before: str = ""
    emotional_after: str = ""
    key_props: list[str] = Field(default_factory=list)
    entry_state: dict[str, Any] = Field(default_factory=dict)
    exit_state: dict[str, Any] = Field(default_factory=dict)
    causal_link: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _requires_traceable_action(self) -> StorySceneBeat:
        if not self.source_fact_ids:
            raise ValueError("scene beat must reference source_fact_ids")
        if not self.visible_action.strip():
            raise ValueError("scene beat must have visible_action")
        return self


class CharacterLifecycleEntry(BaseModel):
    character_id: str
    beat_id: str
    lifecycle_state: str = "unknown"
    physical_state: str = ""
    location_state: str = ""
    costume_variant: str = ""
    prop_state: dict[str, Any] = Field(default_factory=dict)
    knowledge_state: str = ""
    emotion_state: str = ""
    allowed_next_appearances: list[str] = Field(default_factory=list)


class IndependentReviewResult(BaseModel):
    blocked: bool = False
    issues: list[dict[str, Any]] = Field(default_factory=list)
    reviewed_fact_ids: list[str] = Field(default_factory=list)
    missing_source_fact_ids: list[str] = Field(default_factory=list)
    reviewed_at: str | None = None


class NarrativeBeat(BaseModel):
    narrative_beat_id: str
    source_beat_ids: list[str] = Field(default_factory=list)
    cause: str
    action: str
    effect: str
    emotional_before: str = ""
    emotional_after: str = ""
    minimum_frame_count: int = 1
    # Key details this scene's narration must state in plain words.
    must_say: list[str] = Field(default_factory=list)


class DialogueSegment(BaseModel):
    speaker: str
    text: str

    @field_validator("text")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("对白不能为空")
        return value


class StoryboardImagePrompt(BaseModel):
    prompt: str
    negative: str = ""


class StoryboardPlanningError(BaseModel):
    """Stable, user-actionable reason a storyboard cannot enter production."""

    code: str
    message: str
    remediation: str
    details: dict[str, Any] = Field(default_factory=dict)


class StoryboardCharacterContractIssue(BaseModel):
    code: str
    message: str
    frame_no: int = 0
    details: dict[str, Any] = Field(default_factory=dict)


class StoryboardCharacterContractValidation(BaseModel):
    issues: list[StoryboardCharacterContractIssue] = Field(default_factory=list)
    normalized_frames: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def blocked(self) -> bool:
        return bool(self.issues)


class TtsStyle(BaseModel):
    voice: str
    speed: float = 1.0


class StoryboardFrameDraft(BaseModel):
    """单个漫画分镜草稿。必须同时有可视动作、旁白、对白、字幕和镜头。"""

    frame_no: int
    story_beat_id: str
    narrative_beat_id: str = ""
    dramatic_function: str = ""
    source_beat_ids: list[str] = Field(default_factory=list)
    source_fact_ids: list[str] = Field(default_factory=list)
    narrative_bridge_ids: list[str] = Field(default_factory=list)
    shot_purpose: str = ""
    visible_characters: list[str] = Field(default_factory=list)
    forbidden_characters: list[str] = Field(default_factory=list)
    required_character_ids: list[str] = Field(default_factory=list)
    forbidden_character_ids: list[str] = Field(default_factory=list)
    named_actor_ids: list[str] = Field(default_factory=list)
    background_extras: str = "none"
    scene_role: str = ""
    continuity_anchors: dict[str, Any] = Field(default_factory=dict)
    causal_link: dict[str, Any] = Field(default_factory=dict)
    emotional_transition: dict[str, Any] = Field(default_factory=dict)
    character_state: dict[str, Any] = Field(default_factory=dict)
    characters_on_screen: list[dict[str, Any]] = Field(default_factory=list)
    location: str = ""
    props: list[str] = Field(default_factory=list)
    visual_action: str
    emotional_state: str = ""
    narration: str = ""
    dialogue_segments: list[DialogueSegment] = Field(default_factory=list)
    subtitle_text: str = ""
    camera_direction: str = ""
    image_prompt: StoryboardImagePrompt | None = None
    tts_style: TtsStyle | None = None
    previous_state: dict[str, Any] = Field(default_factory=dict)
    next_state: dict[str, Any] = Field(default_factory=dict)
    quality_checks: dict[str, Any] = Field(default_factory=dict)
    narration_word_count: int = 0
    dialogue_word_count: int = 0
    visual_constraints: dict[str, Any] = Field(default_factory=dict)
    quality_result: dict[str, Any] = Field(default_factory=dict)

    @field_validator("visual_action")
    @classmethod
    def _non_empty_action(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("分镜必须有可视动作")
        return value


class StoryEpisodeDraft(BaseModel):
    """单集草稿。每集有起止状态和结尾类型；最终集必须 final_resolution。"""

    episode_no: int
    title: str
    start_story_beat_id: str
    end_story_beat_id: str
    summary: str
    opening_state: dict[str, Any]
    closing_state: dict[str, Any]
    ending_type: FairyTaleEndingType = FairyTaleEndingType.PHASE_RESOLUTION
    is_final_episode: bool = False
    estimated_duration_seconds: int | None = None
    estimated_image_count: int | None = None
    estimated_cost_json: dict[str, Any] = Field(default_factory=dict)
    episode_hash: str | None = None
    frames: list[StoryboardFrameDraft] = Field(default_factory=list)

    @model_validator(mode="after")
    def _final_episode_requires_final_resolution(self) -> StoryEpisodeDraft:
        if self.is_final_episode and self.ending_type is not FairyTaleEndingType.FINAL_RESOLUTION:
            raise ValueError("最终集 ending_type 必须为 final_resolution")
        return self


class StoryAdaptationDraft(BaseModel):
    """完整故事改编草稿。一个项目可有多个版本。"""

    source_id: str
    source_version_id: str = ""
    story_key: str
    title_zh: str
    title_en: str
    source_family: str = ""
    age_range: str = "3-5"
    narration_language: str = "en"
    pacing_preference: str = "auto"
    episode_strategy: str = "single_story"
    story_quality_contract_version: str = "legacy"
    story_fact_ledger: list[StoryFactLedgerEntry] = Field(default_factory=list)
    narrative_bridges: list[NarrativeBridge] = Field(default_factory=list)
    scene_beats: list[StorySceneBeat] = Field(default_factory=list)
    character_lifecycle_ledger: list[CharacterLifecycleEntry] = Field(default_factory=list)
    independent_review: IndependentReviewResult = Field(default_factory=IndependentReviewResult)
    full_synopsis: str = ""
    character_bible: list[AdaptationCharacter] = Field(default_factory=list)
    story_map: list[StoryMapNode] = Field(default_factory=list)
    narrative_beats: list[NarrativeBeat] = Field(default_factory=list)
    fidelity_result: dict[str, Any] = Field(default_factory=dict)
    source_beat_coverage: dict[str, Any] = Field(default_factory=dict)
    quality_result: dict[str, Any] = Field(default_factory=dict)
    prompt_version: str = "fairy_tale_v2_adaptation_v1"
    model_config_snapshot: dict[str, Any] = Field(default_factory=dict)
    story_contract_snapshot: dict[str, Any] = Field(default_factory=dict)
    visual_bible: dict[str, Any] = Field(default_factory=dict)
    generation_diagnostics: dict[str, Any] = Field(default_factory=dict)
    planning_prompt_versions: dict[str, str] = Field(default_factory=dict)
    review_result: dict[str, Any] = Field(default_factory=dict)
    plan_hash: str | None = None
    status: str = "storyboard_ready"
    error: StoryboardPlanningError | None = None
    episodes: list[StoryEpisodeDraft] = Field(default_factory=list)
    source_beats: list[SourceStoryBeat] = Field(default_factory=list)
    characters: list[SourceCharacter] = Field(default_factory=list)

    @field_validator("source_beats")
    @classmethod
    def _no_duplicate_beats(cls, beats: list[SourceStoryBeat]) -> list[SourceStoryBeat]:
        ids = [beat.beat_id for beat in beats]
        if len(ids) != len(set(ids)):
            raise ValueError("source_beats 包含重复 beat_id")
        return beats

    @model_validator(mode="after")
    def _exactly_one_final_episode(self) -> StoryAdaptationDraft:
        if self.episodes:
            finals = [ep for ep in self.episodes if ep.is_final_episode]
            if len(finals) != 1 or finals[0].ending_type is not FairyTaleEndingType.FINAL_RESOLUTION:
                raise ValueError("改编必须有且仅有一个 final_resolution 最终集")
        return self


__all__ = [
    "AdaptationCharacter",
    "CharacterLifecycleEntry",
    "DialogueSegment",
    "FairyTaleEndingType",
    "NarrativeBeat",
    "NarrativeBridge",
    "IndependentReviewResult",
    "FairyTaleSource",
    "SourceCharacter",
    "SourceStoryBeat",
    "StoryAdaptationDraft",
    "StoryFactLedgerEntry",
    "StorySceneBeat",
    "StoryEpisodeDraft",
    "StoryMapNode",
    "StorySourceReviewStatus",
    "StoryboardFrameDraft",
    "StoryboardCharacterContractIssue",
    "StoryboardCharacterContractValidation",
    "StoryboardImagePrompt",
    "StoryboardPlanningError",
    "TtsStyle",
]
