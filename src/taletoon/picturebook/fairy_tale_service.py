"""童话漫画 v2 服务层：来源加载、LLM 草稿、确定性 fallback、自动分集、计划 hash 与成本估算。

LLM 调用通过可注入 ``chat_json_fn`` 完成；无 provider 或调用失败时，仅允许使用能保留全量节点的
确定性 fallback（不产生固定泛化句式）。时长与成本估算是输出数据，不参与删减剧情。
"""

from __future__ import annotations

from collections.abc import Callable
import json
import re
import time
from typing import Any

from taletoon.config import Settings
from taletoon.picturebook.fairy_tale_catalog import get_fairy_tale_source
from taletoon.picturebook.fairy_tale_models import (
    AdaptationCharacter,
    CharacterLifecycleEntry,
    FairyTaleEndingType,
    FairyTaleSource,
    IndependentReviewResult,
    NarrativeBeat,
    NarrativeBridge,
    SourceStoryBeat,
    StoryAdaptationDraft,
    StoryboardFrameDraft,
    StoryboardPlanningError,
    StoryEpisodeDraft,
    StoryFactLedgerEntry,
    StoryMapNode,
    StorySceneBeat,
)
from taletoon.picturebook.fairy_tale_prompts import (
    ADAPTATION_PROMPT_VERSION,
    build_adaptation_prompt,
    build_episode_prompt,
    build_storyboard_prompt,
)
from taletoon.picturebook.fairy_tale_quality import (
    approved_canonical_character_ids,
    validate_storyboard_character_contract,
)
from taletoon.picturebook.plan_identity import build_plan_hash

ChatJsonFn = Callable[..., Any]
StoryboardTelemetryCallback = Callable[[dict[str, Any]], None]


class FairyTalePlanningError(RuntimeError):
    """A provider response cannot be used as a production story plan."""

    def __init__(self, message: str, *, code: str = "", remediation: str = "", status: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.remediation = remediation
        self.status = status


class _StoryboardPlanningFailure(FairyTalePlanningError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message, code=code)
        self.code = code


def _storyboard_beat_batches(
    beats: list[StoryMapNode],
    maximum_size: int = 2,
) -> list[list[StoryMapNode]]:
    """Split one episode into small contiguous batches for reliable model output.

    Two source beats produce at most six narrative beats. Keeping the request
    below that size avoids asking the provider to emit twelve large storyboard
    objects while the prompt still contains source text and continuity ledgers.
    """
    if maximum_size < 1:
        raise ValueError("maximum_size 必须大于 0")
    return [beats[index : index + maximum_size] for index in range(0, len(beats), maximum_size)]


def _normalize_storyboard_story_beat_ids(
    frames: list[StoryboardFrameDraft],
    *,
    batch_beat_ids: set[str],
    narrative_to_story_beat_id: dict[str, str],
) -> list[StoryboardFrameDraft]:
    """Repair an unambiguous provider ID echo without accepting new plot IDs."""
    normalized: list[StoryboardFrameDraft] = []
    for frame in frames:
        if frame.story_beat_id in batch_beat_ids:
            normalized.append(frame)
            continue
        mapped_story_beat_id = narrative_to_story_beat_id.get(frame.narrative_beat_id)
        if mapped_story_beat_id in batch_beat_ids:
            normalized.append(frame.model_copy(update={"story_beat_id": mapped_story_beat_id}))
            continue
        normalized.append(frame)
    return normalized


def _expand_narrative_beats(story_map: list[StoryMapNode]) -> list[NarrativeBeat]:
    """Turn protected facts into visible scenes, with room for a true ending."""
    scenes: list[NarrativeBeat] = []
    for index, beat in enumerate(story_map, start=1):
        before = story_map[index - 2].summary if index > 1 else "故事开始，角色目标尚未实现"
        phases = [
            ("setup", "建立当前处境与动机", 1),
            ("action", "事件推动角色做出下一步选择", 1),
            ("reaction", "人物状态与后续因果发生变化", 1),
        ]
        if index == len(story_map):
            # Recognition or victory is usually the climax, not the ending.
            # Reserve two traceable final-fact scenes so the final state is
            # narrated and shown instead of being left only in metadata.
            phases.extend(
                [
                    ("resolution", "冲突得到明确解决，主角进入结局状态", 1),
                    ("epilogue", "呈现故事承诺的稳定新生活与温暖收束", 1),
                ]
            )
        for phase, effect, minimum in phases:
            scenes.append(
                NarrativeBeat(
                    narrative_beat_id=f"nb_{index:02d}_{phase}",
                    source_beat_ids=[beat.beat_id],
                    cause=before,
                    action=beat.summary,
                    effect=effect,
                    emotional_before="期待或担忧",
                    emotional_after="新的理解或选择",
                    minimum_frame_count=minimum,
                )
            )
    return scenes


def _build_v3_contract(
    source: FairyTaleSource,
    narrative_beats: list[NarrativeBeat],
    raw: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build traceable defaults without inventing new plot facts."""
    payload = raw or {}
    facts = [StoryFactLedgerEntry(**item) for item in (payload.get("story_fact_ledger") or [])]
    if not facts:
        facts = [
            StoryFactLedgerEntry(
                fact_id=beat.beat_id, text=beat.summary, order=beat.order or index, source_beat_id=beat.beat_id
            )
            for index, beat in enumerate(source.source_beats, start=1)
        ]
    facts = _complete_source_fact_ledger(source, facts)
    bridges = [NarrativeBridge(**item) for item in (payload.get("narrative_bridges") or [])]
    if not bridges:
        bridges = [
            NarrativeBridge(
                bridge_id=f"bridge_{index:03d}",
                expansion_reason="clarify source fact without changing its meaning",
                text=beat.summary,
                source_fact_ids=[beat.beat_id],
            )
            for index, beat in enumerate(source.source_beats, start=1)
        ]
    bridges = _complete_source_bridge_ledger(source, facts, bridges)
    scenes = [StorySceneBeat(**item) for item in (payload.get("scene_beats") or [])]
    if not scenes:
        bridge_by_fact = {fact_id: bridge.bridge_id for bridge in bridges for fact_id in bridge.source_fact_ids}
        scenes = [
            StorySceneBeat(
                beat_id=scene.narrative_beat_id,
                scene_purpose=scene.narrative_beat_id.rsplit("_", 1)[-1],
                source_fact_ids=[fact.fact_id for fact in facts if fact.source_beat_id in scene.source_beat_ids],
                narrative_bridge_ids=[
                    bridge_by_fact[fact_id]
                    for fact_id in [fact.fact_id for fact in facts if fact.source_beat_id in scene.source_beat_ids]
                    if fact_id in bridge_by_fact
                ],
                character_goal="continue the story",
                obstacle=scene.cause,
                visible_action=scene.action,
                emotional_before=scene.emotional_before,
                emotional_after=scene.emotional_after,
                causal_link={"cause": scene.cause, "effect": scene.effect},
            )
            for index, scene in enumerate(narrative_beats, start=1)
        ]
    lifecycle = [
        CharacterLifecycleEntry(character_id=character.character_id, beat_id="__start__", lifecycle_state="active")
        for character in source.characters
    ]
    lifecycle.extend(CharacterLifecycleEntry(**item) for item in (payload.get("character_lifecycle_ledger") or []))
    review = IndependentReviewResult(**(payload.get("independent_review") or {}))
    if not review.reviewed_fact_ids:
        review = review.model_copy(update={"reviewed_fact_ids": [fact.fact_id for fact in facts]})
    return {
        "story_fact_ledger": facts,
        "narrative_bridges": bridges,
        "scene_beats": scenes,
        "character_lifecycle_ledger": lifecycle,
        "independent_review": review,
    }


def _complete_source_fact_ledger(
    source: FairyTaleSource,
    facts: list[StoryFactLedgerEntry],
) -> list[StoryFactLedgerEntry]:
    """Ensure every reviewed source beat has exactly one traceable fact."""
    source_beats = list(source.source_beats)
    source_ids = [beat.beat_id for beat in source_beats]
    source_positions = {beat_id: index for index, beat_id in enumerate(source_ids)}
    used_source_ids: set[str] = set()
    normalized: list[StoryFactLedgerEntry] = []

    for index, fact in enumerate(facts):
        source_beat_id = str(fact.source_beat_id or "").strip()
        if source_beat_id not in source_positions or source_beat_id in used_source_ids:
            order_index = int(fact.order or 0) - 1
            candidates = [
                order_index,
                index,
                *range(len(source_beats)),
            ]
            source_beat_id = next(
                (
                    source_ids[position]
                    for position in candidates
                    if 0 <= position < len(source_ids) and source_ids[position] not in used_source_ids
                ),
                "",
            )
        if not source_beat_id:
            continue
        source_position = source_positions[source_beat_id]
        used_source_ids.add(source_beat_id)
        normalized.append(
            fact.model_copy(
                update={
                    "source_beat_id": source_beat_id,
                    "order": source_position + 1,
                }
            )
        )

    existing_fact_ids = {str(fact.fact_id).strip() for fact in normalized}
    for index, beat in enumerate(source_beats, start=1):
        if beat.beat_id in used_source_ids:
            continue
        fact_id = f"{source.source_id}_fact_{index:02d}"
        suffix = 2
        while fact_id in existing_fact_ids:
            fact_id = f"{source.source_id}_fact_{index:02d}_{suffix}"
            suffix += 1
        normalized.append(
            StoryFactLedgerEntry(
                fact_id=fact_id,
                text=beat.summary,
                order=index,
                source_beat_id=beat.beat_id,
            )
        )
        existing_fact_ids.add(fact_id)

    return sorted(normalized, key=lambda fact: int(fact.order or 0))


def _complete_source_bridge_ledger(
    source: FairyTaleSource,
    facts: list[StoryFactLedgerEntry],
    bridges: list[NarrativeBridge],
) -> list[NarrativeBridge]:
    """Ensure every normalized fact has an approved, traceable bridge."""
    fact_by_alias: dict[str, str] = {}
    for fact in facts:
        fact_id = str(fact.fact_id).strip()
        source_beat_id = str(fact.source_beat_id or "").strip()
        if fact_id:
            fact_by_alias[fact_id] = fact_id
        if source_beat_id:
            fact_by_alias[source_beat_id] = fact_id

    normalized: list[NarrativeBridge] = []
    covered_fact_ids: set[str] = set()
    for index, bridge in enumerate(bridges):
        source_fact_ids = list(
            dict.fromkeys(
                fact_by_alias.get(str(raw_id).strip(), "")
                for raw_id in bridge.source_fact_ids
                if fact_by_alias.get(str(raw_id).strip(), "")
            )
        )
        if not source_fact_ids and index < len(facts):
            source_fact_ids = [str(facts[index].fact_id)]
        if not source_fact_ids:
            continue
        covered_fact_ids.update(source_fact_ids)
        normalized.append(bridge.model_copy(update={"source_fact_ids": source_fact_ids}))

    existing_bridge_ids = {str(bridge.bridge_id).strip() for bridge in normalized}
    for index, fact in enumerate(facts, start=1):
        fact_id = str(fact.fact_id).strip()
        if fact_id in covered_fact_ids:
            continue
        bridge_id = f"{source.source_id}_bridge_{index:02d}"
        suffix = 2
        while bridge_id in existing_bridge_ids:
            bridge_id = f"{source.source_id}_bridge_{index:02d}_{suffix}"
            suffix += 1
        normalized.append(
            NarrativeBridge(
                bridge_id=bridge_id,
                expansion_reason="clarify source fact without changing its meaning",
                text=fact.text,
                source_fact_ids=[fact_id],
            )
        )
        existing_bridge_ids.add(bridge_id)

    return normalized


def _runtime_chat_json(messages: list[dict[str, str]], **kwargs: Any) -> Any:
    """Resolve the project's configured structured LLM only at runtime."""
    from taletoon.llm.client import chat_json

    settings = Settings()
    kwargs.setdefault("settings", settings)
    kwargs.setdefault("timeout", settings.llm_timeout_seconds)
    return chat_json(messages, max_tokens=6000, temperature=0.2, **kwargs)


def _resolve_source(source_id: str) -> FairyTaleSource:
    return get_fairy_tale_source(source_id)


def build_adaptation_draft(
    *,
    source_id: str,
    age_range: str,
    pacing_preference: str = "auto",
    adaptation_strength: str = "source_faithful",
    narration_language: str = "en",
    chat_json_fn: ChatJsonFn | None = None,
    allow_preview_fallback: bool = True,
    source_override: FairyTaleSource | None = None,
    telemetry_callback: StoryboardTelemetryCallback | None = None,
) -> StoryAdaptationDraft:
    """生成完整适龄改编草稿。

    ``chat_json_fn`` 为空或调用失败时，使用确定性 fallback，但 fallback 必须覆盖全部来源节点，
    禁止产生固定泛化句式（它直接复用来源 abstract 摘要，不臆造固定英文句子）。
    """
    source = source_override or _resolve_source(source_id)
    if source.public_domain_review_status.value != "reviewed":
        raise ValueError(f"来源 {source_id} 未通过审核，不能生产")
    # ``None`` is an explicit offline-preview request. Runtime API routes inject
    # their configured provider, so tests and local previews never make surprise
    # external calls merely by omitting the seam.
    if chat_json_fn is None:
        if not allow_preview_fallback:
            raise FairyTalePlanningError("完整故事规划模型未配置，不能创建可生产计划")
        draft = _deterministic_adaptation(
            source,
            age_range,
            narration_language,
            pacing_preference,
            diagnostic="offline preview fallback: no chat_json_fn",
        )
        return _apply_adaptation_strength(draft, adaptation_strength)
    chat = chat_json_fn
    messages = build_adaptation_prompt(
        {
            "source_id": source.source_id,
            "beats": [
                {"beat_id": beat.beat_id, "summary": beat.summary, "order": beat.order} for beat in source.source_beats
            ],
            "characters": [
                {
                    "character_id": character.character_id,
                    "name": character.name,
                    "role": character.role,
                    "goal": character.goal,
                    "aliases": list(character.aliases),
                }
                for character in source.characters
            ],
        },
        age_range=age_range,
        narration_language=narration_language,
        pacing_preference=pacing_preference,
        adaptation_strength=adaptation_strength,
    )
    telemetry = {
        "request_kind": "adaptation_plan",
        "episode_no": None,
        "batch_no": None,
        "batch_count": None,
        "attempt": 1,
        "source_beat_count": len(source.source_beats),
        "source_beat_ids": [beat.beat_id for beat in source.source_beats],
        "input_token_estimate": _estimate_tokens(messages),
        "model": Settings().llm_model,
    }
    started_at = time.perf_counter()
    try:
        raw = chat(messages)
    except Exception as exc:
        if telemetry_callback is not None:
            telemetry_callback(
                {
                    **telemetry,
                    "outcome": "failed",
                    "output_token_estimate": 0,
                    "elapsed_ms": round((time.perf_counter() - started_at) * 1000),
                    "error_type": type(exc).__name__,
                }
            )
        if not allow_preview_fallback:
            raise FairyTalePlanningError(f"完整故事规划失败，未创建可生产的降级计划: {exc}") from exc
        draft = _deterministic_adaptation(
            source,
            age_range,
            narration_language,
            pacing_preference,
            diagnostic=f"LLM adaptation fallback: {exc}",
        )
        return _apply_adaptation_strength(draft, adaptation_strength)
    if telemetry_callback is not None:
        telemetry_callback(
            {
                **telemetry,
                "outcome": "succeeded",
                "output_token_estimate": _estimate_tokens(raw),
                "elapsed_ms": round((time.perf_counter() - started_at) * 1000),
            }
        )
    try:
        draft = _adaptation_from_llm(raw, source, age_range, narration_language, pacing_preference)
    except Exception as exc:
        if not allow_preview_fallback:
            raise FairyTalePlanningError(f"完整故事规划失败，未创建可生产的降级计划: {exc}") from exc
        draft = _deterministic_adaptation(
            source,
            age_range,
            narration_language,
            pacing_preference,
            diagnostic=f"LLM adaptation fallback: {exc}",
        )
    return _apply_adaptation_strength(draft, adaptation_strength)


def _apply_adaptation_strength(
    draft: StoryAdaptationDraft,
    adaptation_strength: str,
) -> StoryAdaptationDraft:
    visual_bible = {**draft.visual_bible, "adaptation_strength": adaptation_strength}
    model_config_snapshot = {
        **draft.model_config_snapshot,
        "creative_settings": {
            **dict(draft.model_config_snapshot.get("creative_settings") or {}),
            "adaptation_strength": adaptation_strength,
        },
    }
    return draft.model_copy(
        update={
            "visual_bible": visual_bible,
            "model_config_snapshot": model_config_snapshot,
        }
    )


def _adaptation_from_llm(
    raw: Any, source: FairyTaleSource, age_range: str, narration_language: str, pacing_preference: str
) -> StoryAdaptationDraft:
    if not isinstance(raw, dict):
        raise ValueError("LLM adaptation 响应不是对象")
    story_map = [StoryMapNode(**n) for n in (raw.get("story_map") or [])]
    expected_ids = [beat.beat_id for beat in source.source_beats]
    received_ids = [node.beat_id for node in story_map]
    # Providers occasionally replace schema examples with beat_01…beat_N. It is safe to
    # restore identity only when every node is present, ordered, and generically renamed.
    if len(received_ids) == len(expected_ids) and all(
        re.fullmatch(r"beat[_-]?0*\d+", beat_id, flags=re.IGNORECASE) for beat_id in received_ids
    ):
        story_map = [node.model_copy(update={"beat_id": expected_ids[index]}) for index, node in enumerate(story_map)]
        received_ids = [node.beat_id for node in story_map]
    if received_ids and received_ids != expected_ids:
        raise ValueError(f"story_map 必须完整且按顺序使用来源节点: expected={expected_ids}, actual={received_ids}")
    if len(story_map) != len(expected_ids):
        raise ValueError("story_map 未覆盖全部来源节点")
    characters = [AdaptationCharacter(**c) for c in (raw.get("character_bible") or [])]
    source_character_ids = approved_canonical_character_ids(
        characters=list(source.characters),
        character_bible=characters,
        scene_beats=[],
    )
    normalized_characters: list[AdaptationCharacter] = []
    source_by_id = {character.character_id: character for character in source.characters}
    for character in characters:
        canonical_id = next(
            (
                source_character_ids.get(alias)
                for alias in (character.character_id, character.name, *character.aliases)
                if source_character_ids.get(alias)
            ),
            None,
        )
        if not canonical_id:
            raise ValueError(f"角色字典包含未审核的角色 ID: {character.character_id}")
        normalized_characters.append(
            character.model_copy(
                update={
                    "character_id": canonical_id,
                    "canonical_character_id": canonical_id,
                    "is_recurring": source_by_id.get(canonical_id).is_recurring
                    if canonical_id in source_by_id
                    else character.is_recurring,
                }
            )
        )
    characters = normalized_characters
    source_beats = [SourceStoryBeat(**b) for b in (raw.get("source_beats") or [])] or list(source.source_beats)
    narrative_beats = _expand_narrative_beats(story_map)
    contract = _build_v3_contract(source, narrative_beats, raw)
    return StoryAdaptationDraft(
        source_id=source.source_id,
        story_key=source.story_key,
        title_zh=source.title_zh,
        title_en=source.title_en,
        source_family=source.source_family,
        age_range=age_range,
        narration_language=narration_language,
        pacing_preference=pacing_preference,
        story_quality_contract_version="fairy_tale_v3",
        **contract,
        full_synopsis=str(raw.get("full_synopsis") or ""),
        character_bible=characters,
        story_map=story_map,
        narrative_beats=narrative_beats,
        source_beats=source_beats,
        characters=list(source.characters),
        prompt_version=ADAPTATION_PROMPT_VERSION,
        story_contract_snapshot=dict(source.story_contract),
        visual_bible={
            "preset": "storybook_illustration_v1",
            "aspect_ratio": "16:9",
            "art_direction": "hand-painted storybook illustration",
        },
    )


def _deterministic_adaptation(
    source: FairyTaleSource, age_range: str, narration_language: str, pacing_preference: str, *, diagnostic: str = ""
) -> StoryAdaptationDraft:
    """确定性 fallback：直接复用来源 abstract 节点，覆盖全部必选剧情，不臆造固定句式。"""
    story_map = [
        StoryMapNode(beat_id=b.beat_id, summary=b.summary, order=b.order or idx + 1)
        for idx, b in enumerate(source.source_beats)
    ]
    narrative_beats = _expand_narrative_beats(story_map)
    contract = _build_v3_contract(source, narrative_beats)
    return StoryAdaptationDraft(
        source_id=source.source_id,
        story_key=source.story_key,
        title_zh=source.title_zh,
        title_en=source.title_en,
        source_family=source.source_family,
        age_range=age_range,
        narration_language=narration_language,
        pacing_preference=pacing_preference,
        story_quality_contract_version="fairy_tale_v3",
        **contract,
        full_synopsis=source.adaptation_policy,
        character_bible=[
            AdaptationCharacter(
                character_id=c.character_id,
                name=c.name,
                role=c.role,
                goal=c.goal,
            )
            for c in source.characters
        ],
        story_map=story_map,
        narrative_beats=narrative_beats,
        source_beats=list(source.source_beats),
        characters=list(source.characters),
        prompt_version=ADAPTATION_PROMPT_VERSION,
        model_config_snapshot={"mode": "deterministic_fallback", "diagnostic": diagnostic}
        if diagnostic
        else {"mode": "deterministic_fallback"},
        story_contract_snapshot=dict(source.story_contract),
        visual_bible={
            "preset": "storybook_illustration_v1",
            "aspect_ratio": "16:9",
            "art_direction": "hand-painted storybook illustration",
        },
        generation_diagnostics={"adaptation": diagnostic or "deterministic_fallback"},
    )


def build_episode_plan(
    draft: StoryAdaptationDraft,
    *,
    pacing_preference: str | None = None,
    chat_json_fn: ChatJsonFn | None = None,
    allow_preview_fallback: bool = True,
    telemetry_callback: StoryboardTelemetryCallback | None = None,
) -> StoryAdaptationDraft:
    """根据完整故事 + 节奏偏好生成自动分集（返回带 episodes 的改编草稿）。

    分集边界由剧情阶段决定，不按固定页数切分；最终集必须为 final_resolution。
    """
    pacing = pacing_preference or draft.pacing_preference or "auto"
    allow_multiple_episodes = _allows_serial_episode_strategy(draft, pacing)
    beats = list(draft.story_map)
    if not beats:
        beats = [
            StoryMapNode(beat_id=b.beat_id, summary=b.summary, order=b.order or idx + 1)
            for idx, b in enumerate(draft.source_beats)
        ]
    # Records created before narrative beats existed remain reviewable.  Derive
    # traceable scenes from their protected story map rather than emitting an
    # empty episode plan.
    if not draft.narrative_beats:
        draft = draft.model_copy(update={"narrative_beats": _expand_narrative_beats(beats)})
    if chat_json_fn is None:
        return _storyboard_revision_required(
            draft,
            pacing,
            "storyboard_llm_failed",
            "自动分集与分镜模型未配置，不能创建可生产计划",
        )
    chat = chat_json_fn
    messages = build_episode_prompt(
        {"story_map": [n.model_dump() for n in beats]},
        pacing_preference=pacing,
        episode_strategy=draft.episode_strategy or "single_story",
    )
    telemetry = {
        "request_kind": "episode_plan",
        "episode_no": None,
        "batch_no": None,
        "batch_count": None,
        "attempt": 1,
        "source_beat_count": len(beats),
        "source_beat_ids": [beat.beat_id for beat in beats],
        "input_token_estimate": _estimate_tokens(messages),
        "model": Settings().llm_model,
    }
    started_at = time.perf_counter()
    try:
        raw = chat(messages)
    except Exception as exc:
        if telemetry_callback is not None:
            telemetry_callback(
                {
                    **telemetry,
                    "outcome": "failed",
                    "output_token_estimate": 0,
                    "elapsed_ms": round((time.perf_counter() - started_at) * 1000),
                    "error_type": type(exc).__name__,
                }
            )
        return _storyboard_revision_required(draft, pacing, "storyboard_llm_failed", f"自动分集模型调用失败: {exc}")
    if telemetry_callback is not None:
        telemetry_callback(
            {
                **telemetry,
                "outcome": "succeeded",
                "output_token_estimate": _estimate_tokens(raw),
                "elapsed_ms": round((time.perf_counter() - started_at) * 1000),
            }
        )
    try:
        episodes = _episodes_from_llm(raw, beats, allow_multiple_episodes=allow_multiple_episodes)
    except Exception as exc:
        return _storyboard_revision_required(draft, pacing, "storyboard_schema_invalid", f"自动分集响应无效: {exc}")
    if not episodes:
        return _storyboard_revision_required(draft, pacing, "storyboard_schema_invalid", "自动分集响应未包含剧集")
    try:
        episodes = _hydrate_storyboards(episodes, beats, draft, chat, telemetry_callback=telemetry_callback)
    except _StoryboardPlanningFailure as exc:
        return _storyboard_revision_required(draft, pacing, exc.code, str(exc))
    snapshot = dict(draft.model_config_snapshot)
    return draft.model_copy(
        update={
            "episodes": episodes,
            "pacing_preference": pacing,
            "model_config_snapshot": snapshot,
            "status": "storyboard_ready",
            "error": None,
        }
    )


def _storyboard_revision_required(
    draft: StoryAdaptationDraft,
    pacing: str,
    code: str,
    message: str,
) -> StoryAdaptationDraft:
    is_character_contract_error = code in {
        "character_contract_invalid",
        "missing_reference_sheet",
        "named_character_not_whitelisted",
    }
    status = "comic_page_revision_required" if is_character_contract_error else "storyboard_revision_required"
    remediation = (
        "修正分镜角色契约，使每个已批准的场景角色使用规范 ID 并列入 required_character_ids，然后重新生成分镜。"
        if is_character_contract_error
        else "修正或重试分集与分镜模型输出，然后重新生成分镜。"
    )
    diagnostics = dict(draft.generation_diagnostics)
    diagnostics["storyboard"] = {"code": code, "message": message, "remediation": remediation, "status": status}
    return draft.model_copy(
        update={
            "episodes": [],
            "pacing_preference": pacing,
            "status": status,
            "error": StoryboardPlanningError(code=code, message=message, remediation=remediation),
            "generation_diagnostics": diagnostics,
        }
    )


def _allows_serial_episode_strategy(draft: StoryAdaptationDraft, pacing: str) -> bool:
    return pacing == "serial" or (draft.episode_strategy or "").strip().lower() == "serial"


def _episodes_from_llm(
    raw: Any, beats: list[StoryMapNode], *, allow_multiple_episodes: bool
) -> list[StoryEpisodeDraft]:
    if not isinstance(raw, dict):
        return []
    eps_raw = raw.get("episodes") or []
    episodes: list[StoryEpisodeDraft] = []
    for ep in eps_raw:
        raw_ending = str(ep.get("ending_type", "phase_resolution")).strip().lower()
        ending = FairyTaleEndingType(
            {
                "hook": FairyTaleEndingType.CLIFFHANGER.value,
                "suspense": FairyTaleEndingType.CLIFFHANGER.value,
                "cliff_hanger": FairyTaleEndingType.CLIFFHANGER.value,
                "resolution": FairyTaleEndingType.PHASE_RESOLUTION.value,
                "final": FairyTaleEndingType.FINAL_RESOLUTION.value,
            }.get(raw_ending, raw_ending)
        )
        episodes.append(
            StoryEpisodeDraft(
                episode_no=int(ep["episode_no"]),
                title=str(ep.get("title", "")),
                start_story_beat_id=str(ep["start_story_beat_id"]),
                end_story_beat_id=str(ep["end_story_beat_id"]),
                summary=str(ep.get("summary", "")),
                opening_state=dict(ep.get("opening_state") or {}),
                closing_state=dict(ep.get("closing_state") or {}),
                ending_type=ending,
                is_final_episode=bool(ep.get("is_final_episode", False)),
            )
        )
    if episodes and not allow_multiple_episodes:
        return [_merge_story_into_single_episode(episodes, beats)]
    if episodes:
        episodes[-1] = episodes[-1].model_copy(
            update={"ending_type": FairyTaleEndingType.FINAL_RESOLUTION, "is_final_episode": True}
        )
    return episodes


def _merge_story_into_single_episode(episodes: list[StoryEpisodeDraft], beats: list[StoryMapNode]) -> StoryEpisodeDraft:
    first_beat = beats[0]
    last_beat = beats[-1]
    summary_parts: list[str] = []
    for episode in episodes:
        text = episode.summary.strip()
        if text and text not in summary_parts:
            summary_parts.append(text)
    opening_state = dict(episodes[0].opening_state) if episodes else {}
    closing_state = dict(episodes[-1].closing_state) if episodes else {}
    opening_state["beat_id"] = first_beat.beat_id
    closing_state["beat_id"] = last_beat.beat_id
    title = next((episode.title.strip() for episode in episodes if episode.title.strip()), "") or "完整集"
    summary = " ".join(summary_parts) or "；".join(beat.summary for beat in beats)
    return StoryEpisodeDraft(
        episode_no=1,
        title=title,
        start_story_beat_id=first_beat.beat_id,
        end_story_beat_id=last_beat.beat_id,
        summary=summary,
        opening_state=opening_state,
        closing_state=closing_state,
        ending_type=FairyTaleEndingType.FINAL_RESOLUTION,
        is_final_episode=True,
    )


def _deterministic_episodes(
    beats: list[StoryMapNode], pacing: str, draft: StoryAdaptationDraft
) -> list[StoryEpisodeDraft]:
    """确定性分集：按剧情自然阶段聚合，不在单一 beat 中间断开。

    - long / auto: 尽量少分集（按 major phase 边界聚合）。
    - serial: 在关键阶段后切分，产生多集；每集边界落在 beat 边界（绝不切在 beat 内部）。
    """
    if not beats:
        return []
    if pacing == "serial" and len(beats) >= 6:
        if draft.source_id == "three_little_pigs" and any(beat.beat_id == "brick_house_done" for beat in beats):
            boundary = next(index for index, beat in enumerate(beats) if beat.beat_id == "brick_house_done") + 1
            groups = [beats[:boundary], beats[boundary:]]
        else:
            groups = []
        # End episodes only after a resolved setback/decision, never at a numeric midpoint.
        if not groups:
            boundaries = [
                idx + 1
                for idx, beat in enumerate(beats[:-1])
                if any(token in beat.beat_id for token in ("failure", "falls", "decision", "reveal", "escape"))
            ]
            groups = []
            start = 0
            for boundary in boundaries:
                if boundary > start:
                    groups.append(beats[start:boundary])
                    start = boundary
            if start < len(beats):
                groups.append(beats[start:])
        # A short phase is not a useful short video. Merge it into the next
        # phase, or into the previous one when it is the final phase.
        while len(groups) > 1:
            candidate = next((index for index, group in enumerate(groups[:-1]) if len(group) < 4), None)
            if candidate is None:
                break
            if candidate + 1 < len(groups):
                groups[candidate].extend(groups.pop(candidate + 1))
            else:
                groups[candidate - 1].extend(groups.pop(candidate))
        if len(groups) > 1:
            return [
                _episode(
                    index,
                    f"第 {index} 集",
                    group,
                    ending=FairyTaleEndingType.FINAL_RESOLUTION
                    if index == len(groups)
                    else FairyTaleEndingType.PHASE_RESOLUTION,
                    is_final=index == len(groups),
                    draft=draft,
                )
                for index, group in enumerate(groups, 1)
            ]
    # long / auto: single episode covering all beats
    return [_episode(1, "完整集", beats, ending=FairyTaleEndingType.FINAL_RESOLUTION, is_final=True, draft=draft)]


def _episode(
    no: int,
    title: str,
    beats: list[StoryMapNode],
    *,
    ending: FairyTaleEndingType,
    is_final: bool,
    draft: StoryAdaptationDraft,
) -> StoryEpisodeDraft:
    start = beats[0].beat_id
    end = beats[-1].beat_id
    summary = "；".join(n.summary for n in beats)
    return StoryEpisodeDraft(
        episode_no=no,
        title=title,
        start_story_beat_id=start,
        end_story_beat_id=end,
        summary=summary,
        opening_state={"beat_id": start},
        closing_state={"beat_id": end},
        ending_type=ending,
        is_final_episode=is_final,
        estimated_image_count=max(1, len(beats)),
        estimated_duration_seconds=max(20, len(beats) * 6),
    )


def _estimate_tokens(value: Any) -> int:
    """Return a conservative, provider-independent token estimate."""
    serialized = json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"))
    return max(1, (len(serialized) + 3) // 4)


def _hydrate_storyboards(
    episodes: list[StoryEpisodeDraft],
    beats: list[StoryMapNode],
    draft: StoryAdaptationDraft,
    chat: ChatJsonFn,
    *,
    telemetry_callback: StoryboardTelemetryCallback | None = None,
) -> list[StoryEpisodeDraft]:
    by_id = {beat.beat_id: index for index, beat in enumerate(beats)}
    beat_id_by_order = {int(beat.order or index + 1): beat.beat_id for index, beat in enumerate(beats)}
    normalized_fact_ledger = [
        fact.model_copy(update={"source_beat_id": beat_id_by_order[fact.order]})
        if not str(fact.source_beat_id or "").strip() and fact.order in beat_id_by_order
        else fact
        for fact in draft.story_fact_ledger
    ]
    if normalized_fact_ledger != list(draft.story_fact_ledger):
        draft = draft.model_copy(update={"story_fact_ledger": normalized_fact_ledger})
    hydrated: list[StoryEpisodeDraft] = []
    for episode in episodes:
        start, end = by_id.get(episode.start_story_beat_id, 0), by_id.get(episode.end_story_beat_id, len(beats) - 1)
        scoped = beats[min(start, end) : max(start, end) + 1]
        canonical_character_ids = approved_canonical_character_ids(
            characters=list(draft.characters),
            character_bible=list(draft.character_bible),
            scene_beats=list(draft.scene_beats),
        )
        scoped_beat_ids = {beat.beat_id for beat in scoped}
        scoped_fact_ids = {
            fact.fact_id
            for fact in draft.story_fact_ledger
            if fact.fact_id in scoped_beat_ids or fact.source_beat_id in scoped_beat_ids
        }
        canonical_fact_ids_by_alias: dict[str, set[str]] = {}
        for fact in draft.story_fact_ledger:
            fact_id = str(fact.fact_id or "").strip()
            source_beat_id = str(fact.source_beat_id or "").strip()
            if not fact_id:
                continue
            canonical_fact_ids_by_alias.setdefault(fact_id, set()).add(fact_id)
            if source_beat_id:
                canonical_fact_ids_by_alias.setdefault(source_beat_id, set()).add(fact_id)

        def canonical_bridge_fact_ids(
            bridge: Any, aliases: dict[str, set[str]] = canonical_fact_ids_by_alias
        ) -> set[str]:
            return {
                canonical_fact_id
                for raw_fact_id in bridge.source_fact_ids
                for canonical_fact_id in aliases.get(str(raw_fact_id).strip(), set())
            }

        scoped_bridge_ids = {
            bridge.bridge_id
            for bridge in draft.narrative_bridges
            if canonical_bridge_fact_ids(bridge) & scoped_fact_ids
        }
        approved_scene_beats = [
            scene.model_dump() for scene in draft.scene_beats if set(scene.source_fact_ids) & scoped_fact_ids
        ]
        frames: list[StoryboardFrameDraft] = []
        previous_batch_state: dict[str, Any] | None = None
        batches = _storyboard_beat_batches(scoped)
        for batch_no, batch_beats in enumerate(batches, start=1):
            batch_beat_ids = {beat.beat_id for beat in batch_beats}
            batch_fact_ids = {
                fact.fact_id
                for fact in draft.story_fact_ledger
                if fact.fact_id in batch_beat_ids or fact.source_beat_id in batch_beat_ids
            }
            batch_scene_beats = [
                scene.model_dump() for scene in draft.scene_beats if set(scene.source_fact_ids) & batch_fact_ids
            ]
            batch_minimum = sum(
                scene.minimum_frame_count
                for scene in draft.narrative_beats
                if set(scene.source_beat_ids) & batch_beat_ids
            )
            batch_narrative_beat_ids = [
                scene.narrative_beat_id
                for scene in draft.narrative_beats
                if set(scene.source_beat_ids) & batch_beat_ids
            ]
            narrative_to_story_beat_id = {
                scene.narrative_beat_id: scene.source_beat_ids[0]
                for scene in draft.narrative_beats
                if scene.source_beat_ids and scene.narrative_beat_id in batch_narrative_beat_ids
            }
            repair_context: dict[str, Any] | None = None
            batch_frames: list[StoryboardFrameDraft] = []
            accepted_frames_by_narrative_id: dict[str, StoryboardFrameDraft] = {}
            for attempt in range(1, 4):
                storyboard_payload = {
                    "episode": episode.model_dump(exclude={"frames"}),
                    "batch": {
                        "batch_no": batch_no,
                        "batch_count": len(batches),
                        "start_story_beat_id": batch_beats[0].beat_id,
                        "end_story_beat_id": batch_beats[-1].beat_id,
                    },
                    "beats": [beat.model_dump() for beat in batch_beats],
                    "approved_character_ids": sorted(set(canonical_character_ids.values())),
                    "approved_character_aliases": canonical_character_ids,
                    "approved_scene_beats": batch_scene_beats,
                    "character_lifecycle_ledger": [entry.model_dump() for entry in draft.character_lifecycle_ledger],
                    "storyboard_contract": {
                        "minimum_frame_count": batch_minimum,
                        "required_narrative_beat_ids": batch_narrative_beat_ids,
                        "allowed_story_beat_ids": sorted(batch_beat_ids),
                        "narrative_to_story_beat_id": narrative_to_story_beat_id,
                        "allow_multiple_episodes": (draft.episode_strategy or "").strip().lower() == "serial",
                    },
                }
                if previous_batch_state is not None:
                    storyboard_payload["previous_batch_state"] = previous_batch_state
                if repair_context is not None:
                    storyboard_payload["repair_request"] = repair_context
                messages = build_storyboard_prompt(storyboard_payload, age_range=draft.age_range)
                telemetry = {
                    "request_kind": "storyboard_batch",
                    "episode_no": episode.episode_no,
                    "batch_no": batch_no,
                    "batch_count": len(batches),
                    "attempt": attempt,
                    "source_beat_count": len(batch_beats),
                    "source_beat_ids": [beat.beat_id for beat in batch_beats],
                    "input_token_estimate": _estimate_tokens(messages),
                    "model": Settings().llm_model,
                }
                started_at = time.perf_counter()
                try:
                    raw = chat(messages)
                except Exception as exc:
                    if telemetry_callback is not None:
                        telemetry_callback(
                            {
                                **telemetry,
                                "outcome": "failed",
                                "output_token_estimate": 0,
                                "elapsed_ms": round((time.perf_counter() - started_at) * 1000),
                                "error_type": type(exc).__name__,
                            }
                        )
                    raise _StoryboardPlanningFailure(
                        "storyboard_llm_failed",
                        f"第 {episode.episode_no} 集第 {batch_no}/{len(batches)} 批分镜模型调用失败: {exc}",
                    ) from exc
                try:
                    batch_frames = _storyboard_frames_from_llm(raw, episode_no=episode.episode_no)
                except _StoryboardPlanningFailure as exc:
                    if telemetry_callback is not None:
                        telemetry_callback(
                            {
                                **telemetry,
                                "outcome": "failed",
                                "output_token_estimate": _estimate_tokens(raw),
                                "elapsed_ms": round((time.perf_counter() - started_at) * 1000),
                                "error_code": exc.code,
                            }
                        )
                    if attempt == 3:
                        raise
                    repair_context = {
                        "attempt": attempt,
                        "error_code": exc.code,
                        "error_message": str(exc),
                        "instruction": "上一轮没有返回可用的 frames JSON。必须只返回符合 schema 的 frames 对象，逐字使用输入的事实、桥接和角色 ID。",
                    }
                    continue
                raw_frame_count = len(batch_frames)
                returned_story_beat_ids = sorted({frame.story_beat_id for frame in batch_frames})
                batch_frames = _normalize_storyboard_story_beat_ids(
                    batch_frames,
                    batch_beat_ids=batch_beat_ids,
                    narrative_to_story_beat_id=narrative_to_story_beat_id,
                )
                batch_frames = [frame for frame in batch_frames if frame.story_beat_id in batch_beat_ids]
                invalid_narrative_beat_ids = sorted(
                    {frame.narrative_beat_id for frame in batch_frames} - set(batch_narrative_beat_ids)
                )
                if invalid_narrative_beat_ids:
                    raise _StoryboardPlanningFailure(
                        "character_contract_invalid",
                        f"第 {episode.episode_no} 集第 {batch_no} 批分镜引用了未审核的叙事单元: {', '.join(invalid_narrative_beat_ids)}",
                    )
                filtered_frame_count = len(batch_frames)
                if telemetry_callback is not None:
                    telemetry_callback(
                        {
                            **telemetry,
                            "outcome": "succeeded",
                            "output_token_estimate": _estimate_tokens(raw),
                            "elapsed_ms": round((time.perf_counter() - started_at) * 1000),
                            "raw_frame_count": raw_frame_count,
                            "filtered_frame_count": filtered_frame_count,
                            "returned_story_beat_ids": returned_story_beat_ids,
                        }
                    )
                for frame in batch_frames:
                    accepted_frames_by_narrative_id[frame.narrative_beat_id] = frame
                batch_frames = [
                    accepted_frames_by_narrative_id[beat_id]
                    for beat_id in batch_narrative_beat_ids
                    if beat_id in accepted_frames_by_narrative_id
                ]
                actual_narrative_beat_ids = {frame.narrative_beat_id for frame in batch_frames}
                missing_narrative_beat_ids = [
                    beat_id for beat_id in batch_narrative_beat_ids if beat_id not in actual_narrative_beat_ids
                ]
                if len(batch_frames) >= batch_minimum and not missing_narrative_beat_ids:
                    break
                if attempt == 3:
                    missing = ", ".join(missing_narrative_beat_ids) or "无（仅数量不足）"
                    raise _StoryboardPlanningFailure(
                        "storyboard_density_insufficient",
                        f"第 {episode.episode_no} 集第 {batch_no} 批分镜密度不足：要求至少 {batch_minimum} 个，"
                        f"实际有效 {len(batch_frames)} 个；缺失叙事单元：{missing}。已尝试定向补生成 2 次。",
                    )
                repair_context = {
                    "attempt": attempt,
                    "required_minimum_frame_count": batch_minimum,
                    "actual_frame_count": len(batch_frames),
                    "missing_narrative_beat_ids": missing_narrative_beat_ids,
                    "instruction": "只补充缺失叙事单元，保留已有剧情顺序，不要复制已有分镜或拆成多集。",
                }
            if previous_batch_state is not None and batch_frames:
                batch_frames[0] = batch_frames[0].model_copy(update={"previous_state": previous_batch_state})
            batch_frames = [
                frame.model_copy(update={"frame_no": len(frames) + index})
                for index, frame in enumerate(batch_frames, start=1)
            ]
            frames.extend(batch_frames)
            previous_batch_state = dict(batch_frames[-1].next_state or {}) if batch_frames else previous_batch_state
        approved_fact_ids = scoped_fact_ids
        approved_bridge_ids = scoped_bridge_ids
        approved_bridges_by_id = {
            bridge.bridge_id: canonical_bridge_fact_ids(bridge)
            for bridge in draft.narrative_bridges
            if bridge.bridge_id in approved_bridge_ids
        }
        bridge_ids_by_fact: dict[str, list[str]] = {}
        for bridge_id, fact_ids in approved_bridges_by_id.items():
            for fact_id in fact_ids:
                bridge_ids_by_fact.setdefault(fact_id, []).append(bridge_id)
        # Some providers copy the source-story beat ID into
        # narrative_bridge_ids. Keep that compatibility repair explicit: the
        # persisted contract still stores the approved fact and bridge IDs.
        for fact in draft.story_fact_ledger:
            source_beat_id = str(fact.source_beat_id or "").strip()
            fact_id = str(fact.fact_id or "").strip()
            if not source_beat_id or not fact_id:
                continue
            for bridge_id in bridge_ids_by_fact.get(fact_id, []):
                if bridge_id not in bridge_ids_by_fact.setdefault(source_beat_id, []):
                    bridge_ids_by_fact[source_beat_id].append(bridge_id)
        # A storyboard model may use the finer-grained narrative beat ID in
        # the bridge field. Resolve it through the same approved fact ledger.
        for narrative_beat in draft.narrative_beats:
            narrative_beat_id = str(narrative_beat.narrative_beat_id or "").strip()
            if not narrative_beat_id:
                continue
            narrative_bridge_alias = narrative_beat_id.replace("nb_", "bridge_", 1)
            for source_beat_id in narrative_beat.source_beat_ids:
                for bridge_id in bridge_ids_by_fact.get(str(source_beat_id).strip(), []):
                    if bridge_id not in bridge_ids_by_fact.setdefault(narrative_beat_id, []):
                        bridge_ids_by_fact[narrative_beat_id].append(bridge_id)
                    if bridge_id not in bridge_ids_by_fact.setdefault(narrative_bridge_alias, []):
                        bridge_ids_by_fact[narrative_bridge_alias].append(bridge_id)

        scene_by_id = {
            str(scene.get("beat_id", "")): scene for scene in approved_scene_beats if str(scene.get("beat_id", ""))
        }
        # Persisted v3 adaptations use source beat IDs for scene ledger keys,
        # while storyboard frames use the finer-grained narrative beat IDs.
        # Join through NarrativeBeat.source_beat_ids instead of assuming both
        # identifiers are interchangeable.
        scene_by_narrative_id = dict(scene_by_id)
        validation_scene_beats = list(approved_scene_beats)
        for narrative_beat in draft.narrative_beats:
            source_scene = next(
                (
                    scene_by_id[source_beat_id]
                    for source_beat_id in narrative_beat.source_beat_ids
                    if source_beat_id in scene_by_id
                ),
                None,
            )
            if source_scene is not None:
                scene_by_narrative_id[narrative_beat.narrative_beat_id] = source_scene
                validation_scene_beats.append(
                    {
                        **source_scene,
                        "beat_id": narrative_beat.narrative_beat_id,
                    }
                )
        repaired_frames: list[StoryboardFrameDraft] = []
        for frame in frames:
            scene = scene_by_narrative_id.get(frame.narrative_beat_id)
            narrative_fact_aliases = next(
                (
                    list(narrative_beat.source_beat_ids)
                    for narrative_beat in draft.narrative_beats
                    if narrative_beat.narrative_beat_id == frame.narrative_beat_id
                ),
                [],
            )
            raw_fact_aliases: list[Any] = []
            for aliases in (
                list(frame.source_fact_ids),
                list((scene or {}).get("source_fact_ids") or []),
                list(frame.source_beat_ids),
                ([frame.story_beat_id] if frame.story_beat_id else []),
                narrative_fact_aliases,
            ):
                for alias in aliases:
                    if alias not in raw_fact_aliases:
                        raw_fact_aliases.append(alias)
            effective_fact_ids = [
                fact_id
                for raw_fact_id in raw_fact_aliases
                for fact_id in canonical_fact_ids_by_alias.get(str(raw_fact_id).strip(), set())
            ]
            if not effective_fact_ids:
                effective_fact_ids = [
                    str(raw_fact_id).strip()
                    for raw_fact_id in raw_fact_aliases
                    if str(raw_fact_id).strip() in approved_fact_ids
                ]
            inferred_bridge_ids = list(
                dict.fromkeys(
                    bridge_id
                    for fact_id in effective_fact_ids
                    for bridge_id in bridge_ids_by_fact.get(str(fact_id).strip(), [])
                )
            )
            if scene is None:
                updates: dict[str, Any] = {}
                normalized_fact_ids = list(dict.fromkeys(effective_fact_ids))
                if normalized_fact_ids and list(frame.source_fact_ids) != normalized_fact_ids:
                    updates["source_fact_ids"] = normalized_fact_ids
                if inferred_bridge_ids and not frame.narrative_bridge_ids:
                    updates["narrative_bridge_ids"] = inferred_bridge_ids
                if updates:
                    quality_checks = dict(frame.quality_checks or {})
                    quality_checks["trace_repaired"] = True
                    updates["quality_checks"] = quality_checks
                    repaired_frames.append(frame.model_copy(update=updates))
                else:
                    repaired_frames.append(frame)
                continue
            updates: dict[str, Any] = {}
            normalized_fact_ids = list(dict.fromkeys(effective_fact_ids))
            if normalized_fact_ids and list(frame.source_fact_ids) != normalized_fact_ids:
                updates["source_fact_ids"] = normalized_fact_ids
            bridge_ids = [str(bridge_id).strip() for bridge_id in frame.narrative_bridge_ids if str(bridge_id).strip()]
            normalized_bridge_ids: list[str] = []
            bridge_id_repaired = False
            for bridge_id in bridge_ids:
                candidates = bridge_ids_by_fact.get(bridge_id, [])
                if bridge_id not in approved_bridges_by_id and candidates:
                    for candidate in candidates:
                        if candidate not in normalized_bridge_ids:
                            normalized_bridge_ids.append(candidate)
                    bridge_id_repaired = True
                else:
                    normalized_bridge_ids.append(bridge_id)
            if bridge_id_repaired:
                updates["narrative_bridge_ids"] = normalized_bridge_ids
            elif not bridge_ids and scene.get("narrative_bridge_ids"):
                updates["narrative_bridge_ids"] = list(scene["narrative_bridge_ids"])
            elif not bridge_ids:
                inferred_bridge_ids = [
                    bridge_id
                    for bridge_id in (
                        inferred_bridge_ids
                        or [
                            bridge_id
                            for fact_id in frame.source_fact_ids
                            for bridge_id in bridge_ids_by_fact.get(str(fact_id).strip(), [])
                        ]
                    )
                    if bridge_id not in normalized_bridge_ids
                ]
                if inferred_bridge_ids:
                    updates["narrative_bridge_ids"] = inferred_bridge_ids
            if updates:
                quality_checks = dict(frame.quality_checks or {})
                quality_checks["trace_repaired"] = True
                updates["quality_checks"] = quality_checks
                repaired_frames.append(frame.model_copy(update=updates))
            else:
                repaired_frames.append(frame)
        frames = repaired_frames
        for frame in frames:
            frame_fact_ids = set(frame.source_fact_ids)
            frame_bridge_ids = set(frame.narrative_bridge_ids)
            invalid_fact_ids = sorted(frame_fact_ids - approved_fact_ids)
            invalid_bridge_ids = sorted(frame_bridge_ids - approved_bridge_ids)
            unrelated_bridge_ids = sorted(
                bridge_id
                for bridge_id in frame_bridge_ids & approved_bridge_ids
                if not (approved_bridges_by_id[bridge_id] & frame_fact_ids)
            )
            if (
                not frame_fact_ids
                or not frame_bridge_ids
                or invalid_fact_ids
                or invalid_bridge_ids
                or unrelated_bridge_ids
            ):
                raise _StoryboardPlanningFailure(
                    "storyboard_schema_invalid",
                    f"第 {episode.episode_no} 集分镜引用了未审核的事实或扩写桥接: "
                    f"事实={invalid_fact_ids or ('空' if not frame_fact_ids else '无')}，"
                    f"桥接={invalid_bridge_ids or unrelated_bridge_ids or ('空' if not frame_bridge_ids else '无')}",
                )
        contract = validate_storyboard_character_contract(
            frames,
            canonical_character_ids=canonical_character_ids,
            approved_scene_beats=validation_scene_beats,
            character_lifecycle_ledger=draft.character_lifecycle_ledger,
            story_beat_order=[beat.beat_id for beat in beats],
            repair_missing_required_scene_actors=True,
        )
        if contract.blocked:
            issue = contract.issues[0]
            raise _StoryboardPlanningFailure(issue.code, issue.message)
        names = {character.character_id: character.name for character in draft.characters}
        frames = [
            frame.model_copy(
                update={
                    **normalized,
                    "visible_characters": list(normalized["required_character_ids"]),
                    "forbidden_characters": list(normalized["forbidden_character_ids"]),
                    "characters_on_screen": [
                        {"character_id": character_id, "name": names.get(character_id, character_id)}
                        for character_id in normalized["required_character_ids"]
                    ],
                }
            )
            for frame, normalized in zip(frames, contract.normalized_frames, strict=True)
        ]
        hydrated.append(
            episode.model_copy(
                update={
                    "frames": frames,
                    "estimated_image_count": len(frames),
                    "estimated_duration_seconds": max(20, len(frames) * 6),
                }
            )
        )
    return hydrated


def _storyboard_frames_from_llm(raw: Any, *, episode_no: int) -> list[StoryboardFrameDraft]:
    if not isinstance(raw, dict) or not isinstance(raw.get("frames"), list):
        raise _StoryboardPlanningFailure(
            "storyboard_schema_invalid", f"第 {episode_no} 集分镜响应不是 frames JSON 对象"
        )
    required_fields = {
        "narrative_beat_id",
        "source_fact_ids",
        "narrative_bridge_ids",
        "background_extras",
        "scene_role",
    }
    frames: list[StoryboardFrameDraft] = []
    for index, item in enumerate(raw["frames"], start=1):
        if not isinstance(item, dict) or required_fields - set(item):
            raise _StoryboardPlanningFailure(
                "storyboard_schema_invalid", f"第 {episode_no} 集第 {index} 个分镜缺少角色契约字段"
            )
        try:
            normalized_item = dict(item)
            repaired_character_contract_fields = [
                field
                for field in (
                    "required_character_ids",
                    "forbidden_character_ids",
                    "named_actor_ids",
                )
                if field not in normalized_item
            ]
            missing_required_character_ids = "required_character_ids" in repaired_character_contract_fields
            # Some compatible model gateways omit empty character lists.  The
            # approved scene and lifecycle ledgers deterministically restore
            # required/forbidden IDs in the quality gate below; facts and
            # narrative traces remain mandatory here.
            for field in (
                "required_character_ids",
                "forbidden_character_ids",
                "named_actor_ids",
            ):
                normalized_item.setdefault(field, [])
            characters_on_screen = normalized_item.get("characters_on_screen")
            if isinstance(characters_on_screen, list):
                normalized_item["characters_on_screen"] = [
                    {"character_id": character_id, "name": character_id}
                    if isinstance(character_id, str)
                    else character_id
                    for character_id in characters_on_screen
                ]
                if missing_required_character_ids:
                    normalized_item["required_character_ids"] = [
                        str(character["character_id"]).strip()
                        for character in normalized_item["characters_on_screen"]
                        if isinstance(character, dict) and str(character.get("character_id", "")).strip()
                    ]
            if repaired_character_contract_fields:
                quality_checks = dict(normalized_item.get("quality_checks") or {})
                quality_checks["character_contract_fields_repaired"] = repaired_character_contract_fields
                normalized_item["quality_checks"] = quality_checks
            frames.append(StoryboardFrameDraft(**normalized_item))
        except Exception as exc:
            raise _StoryboardPlanningFailure(
                "storyboard_schema_invalid", f"第 {episode_no} 集第 {index} 个分镜格式无效: {exc}"
            ) from exc
    return frames


def estimate_costs(plan: StoryAdaptationDraft) -> dict[str, Any]:
    """估算是输出数据，不参与删减剧情。"""
    image_count = sum((ep.estimated_image_count or 0) for ep in plan.episodes) or 1
    tts_count = sum(len(ep.frames) for ep in plan.episodes) or 1
    duration = sum((ep.estimated_duration_seconds or 0) for ep in plan.episodes) or 1
    return {
        "image_count": image_count,
        "tts_count": tts_count,
        "estimated_total_duration_seconds": duration,
        "image_cost": image_count,
        "tts_cost": tts_count,
        "estimated_total_cost": image_count + tts_count,
    }


def compute_plan_hash(plan: StoryAdaptationDraft) -> str:
    """稳定的计划 hash：覆盖来源、age、节奏、story_map、episodes 与 frames。"""
    payload = plan.model_dump(exclude={"prompt_version", "model_config_snapshot", "plan_hash"})
    return build_plan_hash(payload)


__all__ = [
    "FairyTalePlanningError",
    "build_adaptation_draft",
    "build_episode_plan",
    "compute_plan_hash",
    "estimate_costs",
]
