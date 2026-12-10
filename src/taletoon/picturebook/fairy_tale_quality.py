from __future__ import annotations

from collections.abc import Mapping
import json
import re
from typing import Any

from sqlalchemy import select

from taletoon.picturebook.comic_subtitle_service import normalize_story_text
from taletoon.picturebook.fairy_tale_catalog import get_fairy_tale_source
from taletoon.picturebook.fairy_tale_models import (
    FairyTaleEndingType,
    StoryboardCharacterContractIssue,
    StoryboardCharacterContractValidation,
    StorySourceReviewStatus,
)
from taletoon.picturebook.story_library import get_story_template
from taletoon.story_library.fidelity import evaluate_fidelity


def _story_map_summary(story_map: Any) -> str:
    if not isinstance(story_map, list):
        return ""
    return " ".join(
        str(item.get("summary", "")).strip()
        for item in story_map
        if isinstance(item, dict) and str(item.get("summary", "")).strip()
    )


def _repair_legacy_fidelity_result(session: Any, adaptation: Any) -> dict[str, Any]:
    source_id = str(getattr(adaptation, "source_id", "") or "").strip()
    if not source_id:
        return {}
    source_version_id = str(getattr(adaptation, "source_version_id", "") or "").strip() or None
    try:
        from taletoon.story_library.source_resolver import resolve_story_library_source

        source = resolve_story_library_source(session, source_id, approved_version_id=source_version_id)
    except ValueError:
        return {}
    if source is None or source.public_domain_review_status is not StorySourceReviewStatus.REVIEWED:
        return {}
    contract = dict(getattr(source, "story_contract", {}) or {})
    if not contract or not str(contract.get("source_snapshot_hash") or "").strip():
        return {}
    fidelity_result = evaluate_fidelity(
        contract,
        {
            "full_synopsis": str(getattr(adaptation, "full_synopsis", "") or ""),
            "summary": _story_map_summary(getattr(adaptation, "story_map_json", [])),
        },
    )
    fidelity_result["production_eligible"] = not fidelity_result.get("blockers")
    if fidelity_result["production_eligible"] is True:
        adaptation.fidelity_result_json = fidelity_result
        session.flush()
    return fidelity_result


def evaluate_automatic_quality_gate(
    session: Any,
    project_id: str,
    *,
    stage: str,
    locked_snapshot: Mapping[str, Any] | Any | None = None,
) -> dict[str, Any]:
    """Evaluate persisted automatic-production evidence; missing evidence fails closed."""
    from taletoon.db.models import (
        FairyTaleCharacterDesignSheet,
        FairyTaleComicPage,
        FairyTaleVisualVersion,
        PicturebookProject,
        StoryAdaptationRecord,
    )

    project = session.execute(
        select(PicturebookProject).where(PicturebookProject.project_id == project_id)
    ).scalar_one_or_none()
    if project is None:
        return {"passed": False, "stage": stage, "issues": ["project_missing"]}

    def locked(name: str) -> str | None:
        value = (
            locked_snapshot.get(name) if isinstance(locked_snapshot, Mapping) else getattr(locked_snapshot, name, None)
        )
        return str(value) if value not in (None, "") else None

    locked_adaptation_id = locked("adaptation_id")
    locked_episode_id = locked("episode_id")
    locked_visual_version_id = locked("visual_version_id")
    adaptation_query = (
        select(StoryAdaptationRecord)
        .where(StoryAdaptationRecord.project_id == project_id)
        .where(StoryAdaptationRecord.status == "confirmed")
    )
    if locked_adaptation_id:
        adaptation_query = adaptation_query.where(StoryAdaptationRecord.adaptation_id == locked_adaptation_id)
    else:
        adaptation_query = adaptation_query.order_by(
            StoryAdaptationRecord.is_current.desc(), StoryAdaptationRecord.id.desc()
        ).limit(1)
    adaptation = session.execute(adaptation_query).scalar_one_or_none()
    if adaptation is None:
        return {
            "passed": False,
            "stage": stage,
            "issues": ["locked_adaptation_missing" if locked_adaptation_id else "confirmed_adaptation_missing"],
        }

    issues: list[str] = []
    quality_result = dict(adaptation.quality_result_json or {})
    fidelity_result = dict(adaptation.fidelity_result_json or {})
    if stage in {"story", "storyboard"}:
        if not fidelity_result:
            fidelity_result = _repair_legacy_fidelity_result(session, adaptation)
        if quality_result.get("blocked") is not False:
            issues.append("adaptation_quality_not_explicitly_passed")
        if fidelity_result.get("production_eligible") is not True:
            issues.append("fidelity_not_explicitly_eligible")
        if stage == "storyboard" and not adaptation.scene_beats_json:
            issues.append("scene_beats_missing")
    elif stage == "characters":
        visual_query = (
            select(FairyTaleVisualVersion)
            .where(FairyTaleVisualVersion.project_id == project_id)
            .where(FairyTaleVisualVersion.adaptation_id == adaptation.adaptation_id)
            .where(FairyTaleVisualVersion.status == "approved")
        )
        if locked_visual_version_id:
            visual_query = visual_query.where(FairyTaleVisualVersion.visual_version_id == locked_visual_version_id)
        else:
            visual_query = visual_query.limit(1)
        visual = session.execute(visual_query).scalar_one_or_none()
        if visual is None:
            issues.append(
                "locked_visual_version_missing" if locked_visual_version_id else "approved_visual_version_missing"
            )
        else:
            sheets = (
                session.execute(
                    select(FairyTaleCharacterDesignSheet).where(
                        FairyTaleCharacterDesignSheet.visual_version_id == visual.visual_version_id
                    )
                )
                .scalars()
                .all()
            )
            if not sheets or any(sheet.status != "approved" or not sheet.asset_ids_json for sheet in sheets):
                issues.append("approved_character_assets_missing")
    elif stage == "comic_pages":
        if locked_visual_version_id:
            visual_ids = select(FairyTaleVisualVersion.visual_version_id).where(
                FairyTaleVisualVersion.visual_version_id == locked_visual_version_id,
                FairyTaleVisualVersion.project_id == project_id,
                FairyTaleVisualVersion.adaptation_id == adaptation.adaptation_id,
            )
        else:
            visual_ids = select(FairyTaleVisualVersion.visual_version_id).where(
                FairyTaleVisualVersion.project_id == project_id,
                FairyTaleVisualVersion.adaptation_id == adaptation.adaptation_id,
            )
        page_query = select(FairyTaleComicPage).where(FairyTaleComicPage.visual_version_id.in_(visual_ids))
        if locked_episode_id:
            page_query = page_query.where(FairyTaleComicPage.episode_id == locked_episode_id)
        pages = session.execute(page_query).scalars().all()
        if not pages or any(page.status != "confirmed" for page in pages):
            issues.append("confirmed_comic_pages_missing")
        if locked_episode_id:
            episode_pages = (
                session.execute(
                    select(FairyTaleComicPage)
                    .join(
                        FairyTaleVisualVersion,
                        FairyTaleVisualVersion.visual_version_id == FairyTaleComicPage.visual_version_id,
                    )
                    .where(FairyTaleComicPage.episode_id == locked_episode_id)
                    .where(FairyTaleVisualVersion.project_id == project_id)
                    .where(FairyTaleVisualVersion.adaptation_id == adaptation.adaptation_id)
                    .where(FairyTaleComicPage.visual_version_id == locked_visual_version_id)
                )
                .scalars()
                .all()
            )
            if not episode_pages or any(page.visual_version_id != locked_visual_version_id for page in episode_pages):
                issues.append("locked_visual_version_mismatch")
    else:
        issues.append("unsupported_quality_gate_stage")
    return {"passed": not issues, "stage": stage, "issues": issues}


_CHARACTER_ID_TOKEN_ALIASES = {
    "haroun": "harun",
    "raschid": "rashid",
}
_CHARACTER_ID_ROLE_PREFIXES = {"caliph", "king", "queen", "prince", "princess", "sir", "lady"}


def _character_alias_keys(value: Any) -> tuple[str, ...]:
    """Return exact and stable human/slug forms for one approved character alias."""
    text = str(value).strip()
    if not text:
        return ()
    tokens = re.findall(r"[^\W_]+", text, flags=re.UNICODE)
    normalized_tokens = [_CHARACTER_ID_TOKEN_ALIASES.get(token.casefold(), token.casefold()) for token in tokens]
    normalized = "_".join(normalized_tokens)
    reduced_tokens = normalized_tokens
    if len(normalized_tokens) > 1 and normalized_tokens[0] in _CHARACTER_ID_ROLE_PREFIXES:
        reduced_tokens = normalized_tokens[1:]
    reduced = "_".join(reduced_tokens)
    return tuple(dict.fromkeys(key for key in (text, normalized, reduced) if key))


def _issue(code: str, page_no: int, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    issue = {"code": code, "severity": "error", "page_no": page_no, "message": message}
    for key in ("episode_no", "frame_no", "beat_id", "location"):
        if details and key in details:
            issue[key] = details[key]
    issue["details"] = details or {}
    return issue


def approved_canonical_character_ids(
    *,
    characters: list[Any],
    character_bible: list[Any],
    scene_beats: list[Any],
) -> dict[str, str]:
    """Build the sole approved alias map from source, adaptation, and scene ledgers."""

    def value(item: Any, field: str, default: Any = "") -> Any:
        return item.get(field, default) if isinstance(item, dict) else getattr(item, field, default)

    approved_ids = {
        str(value(character, "character_id")).strip()
        for character in characters
        if str(value(character, "character_id")).strip()
    }
    # Source character IDs are the only production identity namespace. The
    # adaptation may add spelling/name aliases, but it cannot mint a second
    # identity that later loses its character-design reference sheet.
    mappings: dict[str, str] = {}

    def add(alias: Any, canonical_id: Any) -> None:
        canonical_text = str(canonical_id).strip()
        if canonical_text not in approved_ids:
            return
        for alias_key in _character_alias_keys(alias):
            previous = mappings.get(alias_key)
            mappings[alias_key] = canonical_text if previous in (None, canonical_text) else ""

    for character in characters:
        canonical_id = value(character, "character_id")
        add(canonical_id, canonical_id)
        # Historical story-library reviews used ``char_<role>`` IDs while
        # planner outputs use the stable role slug. Keep the source ID as the
        # canonical value and accept only this deterministic legacy alias.
        if str(canonical_id).startswith("char_"):
            add(str(canonical_id)[len("char_") :], canonical_id)
        add(value(character, "name"), canonical_id)
        for alias in value(character, "aliases", []) or []:
            add(alias, canonical_id)
    for character in character_bible:
        canonical_id = value(character, "canonical_character_id")
        if not canonical_id:
            source_matches = {
                mappings[alias_key]
                for alias in (
                    value(character, "character_id"),
                    value(character, "name"),
                    *(value(character, "aliases", []) or []),
                )
                for alias_key in _character_alias_keys(alias)
                if mappings.get(alias_key)
            }
            canonical_id = next(iter(source_matches)) if len(source_matches) == 1 else value(character, "character_id")
        add(value(character, "character_id"), canonical_id)
        add(value(character, "name"), canonical_id)
        for alias in value(character, "aliases", []) or []:
            add(alias, canonical_id)
    for scene in scene_beats:
        for alias, canonical_id in (value(scene, "character_aliases", {}) or {}).items():
            add(alias, canonical_id)
    return {alias: canonical_id for alias, canonical_id in mappings.items() if canonical_id}


def validate_storyboard_character_contract(
    frames: list[Any],
    *,
    canonical_character_ids: dict[str, str],
    approved_scene_beats: list[Any] | None = None,
    character_lifecycle_ledger: list[Any] | None = None,
    story_beat_order: list[str] | None = None,
    repair_missing_required_scene_actors: bool = False,
) -> StoryboardCharacterContractValidation:
    """Validate only structured character IDs; never infer actors from prose."""
    canonical_by_alias: dict[str, str] = {}
    for alias, character_id in canonical_character_ids.items():
        character_text = str(character_id).strip()
        if not character_text:
            continue
        for alias_key in _character_alias_keys(alias):
            previous = canonical_by_alias.get(alias_key)
            canonical_by_alias[alias_key] = character_text if previous in (None, character_text) else ""
    issues: list[StoryboardCharacterContractIssue] = []
    normalized_frames: list[dict[str, Any]] = []
    story_positions = {beat_id: index for index, beat_id in enumerate(story_beat_order or [])}

    def value(frame: Any, field: str, default: Any) -> Any:
        return frame.get(field, default) if isinstance(frame, dict) else getattr(frame, field, default)

    approved_scene_ids = {
        str(value(scene, "beat_id", "")).strip()
        for scene in approved_scene_beats or []
        if str(value(scene, "beat_id", "")).strip()
    }

    def normalize_ids(frame_no: int, field: str, raw: Any) -> list[str]:
        if not isinstance(raw, list):
            issues.append(
                StoryboardCharacterContractIssue(
                    code="character_contract_invalid",
                    message=f"{field} 必须是角色 ID 列表",
                    frame_no=frame_no,
                )
            )
            return []
        resolved: list[str] = []
        for item in sorted(str(value).strip() for value in raw):
            alias = str(item).strip()
            character_id = next(
                (canonical_by_alias.get(alias_key) for alias_key in _character_alias_keys(alias)),
                None,
            )
            if not character_id:
                issues.append(
                    StoryboardCharacterContractIssue(
                        code="character_contract_invalid",
                        message=f"未识别的角色别名: {alias or '<empty>'}",
                        frame_no=frame_no,
                        details={"field": field, "alias": alias},
                    )
                )
                continue
            if character_id in resolved:
                issues.append(
                    StoryboardCharacterContractIssue(
                        code="character_contract_invalid",
                        message=f"{field} 包含重复的规范角色 ID: {character_id}",
                        frame_no=frame_no,
                        details={"field": field, "character_id": character_id},
                    )
                )
                continue
            resolved.append(character_id)
        return resolved

    def structured_actor_ids(frame_no: int, field: str, raw: Any) -> list[str]:
        if not isinstance(raw, list):
            issues.append(
                StoryboardCharacterContractIssue(
                    code="character_contract_invalid",
                    message=f"{field} 必须是结构化角色列表",
                    frame_no=frame_no,
                )
            )
            return []
        aliases: list[str] = []
        for item in raw:
            if not isinstance(item, dict) or not str(item.get("character_id", "")).strip():
                issues.append(
                    StoryboardCharacterContractIssue(
                        code="character_contract_invalid",
                        message=f"{field} 中的角色必须有 character_id",
                        frame_no=frame_no,
                    )
                )
                continue
            aliases.append(str(item["character_id"]).strip())
        return normalize_ids(frame_no, field, aliases)

    for index, frame in enumerate(frames, start=1):
        frame_no = int(value(frame, "frame_no", index) or index)
        required = normalize_ids(frame_no, "required_character_ids", value(frame, "required_character_ids", []))
        forbidden = normalize_ids(frame_no, "forbidden_character_ids", value(frame, "forbidden_character_ids", []))
        named_actors = normalize_ids(frame_no, "named_actor_ids", value(frame, "named_actor_ids", []))
        on_screen = structured_actor_ids(frame_no, "characters_on_screen", value(frame, "characters_on_screen", []))
        visible = normalize_ids(frame_no, "visible_characters", value(frame, "visible_characters", []))
        background_extras = str(value(frame, "background_extras", "") or "").strip()
        scene_role = str(value(frame, "scene_role", "") or "").strip()
        narrative_beat_id = str(value(frame, "narrative_beat_id", "") or "").strip()
        if approved_scene_ids and narrative_beat_id not in approved_scene_ids:
            issues.append(
                StoryboardCharacterContractIssue(
                    code="character_contract_invalid",
                    message=f"分镜引用了未审核的剧情场景: {narrative_beat_id or '<empty>'}",
                    frame_no=frame_no,
                    details={"narrative_beat_id": narrative_beat_id},
                )
            )
        if not background_extras:
            issues.append(
                StoryboardCharacterContractIssue(
                    code="character_contract_invalid",
                    message="background_extras 必须显式声明",
                    frame_no=frame_no,
                )
            )
        if not scene_role:
            issues.append(
                StoryboardCharacterContractIssue(
                    code="character_contract_invalid",
                    message="scene_role 不能为空",
                    frame_no=frame_no,
                )
            )
        overlap = sorted(set(required) & set(forbidden))
        if overlap:
            issues.append(
                StoryboardCharacterContractIssue(
                    code="character_contract_invalid",
                    message="角色不能同时出现在 required 和 forbidden 列表中",
                    frame_no=frame_no,
                    details={"character_ids": overlap},
                )
            )
        scene = next(
            (
                item
                for item in approved_scene_beats or []
                if str(value(item, "beat_id", ""))
                in {
                    str(value(frame, "narrative_beat_id", "")),
                    str(value(frame, "story_beat_id", "")),
                }
            ),
            None,
        )
        expected_aliases = list(value(scene, "visible_characters", []) or []) if scene is not None else []
        expected_forbidden_aliases = list(value(scene, "forbidden_characters", []) or []) if scene is not None else []
        for lifecycle in character_lifecycle_ledger or []:
            lifecycle_beat = str(value(lifecycle, "beat_id", ""))
            lifecycle_state = str(value(lifecycle, "lifecycle_state", ""))
            if lifecycle_state.casefold() in {"absent", "dead", "transformed"}:
                frame_story_beat = str(value(frame, "story_beat_id", ""))
                lifecycle_position = story_positions.get(lifecycle_beat, -1)
                frame_position = story_positions.get(frame_story_beat, -1)
                allowed = {
                    str(beat_id).strip()
                    for beat_id in value(lifecycle, "allowed_next_appearances", []) or []
                    if str(beat_id).strip()
                }
                if lifecycle_position >= 0 and frame_position > lifecycle_position and frame_story_beat not in allowed:
                    expected_forbidden_aliases.append(str(value(lifecycle, "character_id", "")))
        expected = normalize_ids(
            frame_no,
            "approved_scene_actor_ids",
            expected_aliases,
        )
        expected_forbidden = normalize_ids(
            frame_no,
            "approved_scene_forbidden_actor_ids",
            expected_forbidden_aliases,
        )
        if repair_missing_required_scene_actors:
            quality_checks = value(frame, "quality_checks", {}) or {}
            repaired_fields = (
                {
                    str(field).strip()
                    for field in quality_checks.get("character_contract_fields_repaired", [])
                    if str(field).strip()
                }
                if isinstance(quality_checks, dict)
                else set()
            )
            if "required_character_ids" in repaired_fields:
                # A gateway may omit required IDs and force the parser to
                # synthesize them from the broad on-screen context. Approved
                # forbidden actors remain authoritative in that compatibility
                # path and must not be reintroduced into required.
                required = sorted((set(required) | set(expected)) - set(expected_forbidden))
            if "forbidden_character_ids" in repaired_fields:
                forbidden = sorted(set(forbidden) | set(expected_forbidden))
        missing_expected = sorted(set(expected) - set(required))
        if missing_expected:
            issues.append(
                StoryboardCharacterContractIssue(
                    code="named_character_not_whitelisted",
                    message="已批准场景角色未出现在分镜角色契约中",
                    frame_no=frame_no,
                    details={"character_ids": missing_expected},
                )
            )
        missing_forbidden = sorted(set(expected_forbidden) - set(forbidden))
        if missing_forbidden:
            issues.append(
                StoryboardCharacterContractIssue(
                    code="character_contract_invalid",
                    message="已批准场景或生命周期禁止角色未列入 forbidden_character_ids",
                    frame_no=frame_no,
                    details={"character_ids": missing_forbidden},
                )
            )
        declared_actors = {*required, *named_actors, *on_screen, *visible}
        if (
            repair_missing_required_scene_actors
            and {"required_character_ids", "forbidden_character_ids"} <= repaired_fields
        ):
            # characters_on_screen is the broad gateway context used to
            # repair omitted fields. Do not treat its approved-forbidden
            # entries as explicit scene actors in that compatibility path.
            declared_actors -= set(expected_forbidden) & set(on_screen)
        for actor_id in sorted(declared_actors - set(required)):
            issues.append(
                StoryboardCharacterContractIssue(
                    code="named_character_not_whitelisted",
                    message=f"具名行动角色未列入 required_character_ids: {actor_id}",
                    frame_no=frame_no,
                    details={"character_id": actor_id},
                )
            )
        prohibited_actors = sorted(set(expected_forbidden) & declared_actors)
        if prohibited_actors:
            issues.append(
                StoryboardCharacterContractIssue(
                    code="named_character_not_whitelisted",
                    message="已禁止角色出现在分镜角色契约中",
                    frame_no=frame_no,
                    details={"character_ids": prohibited_actors},
                )
            )
        normalized_frames.append(
            {
                "required_character_ids": sorted(required),
                "forbidden_character_ids": sorted(forbidden),
                "named_actor_ids": sorted(named_actors),
                "background_extras": background_extras,
                "scene_role": scene_role,
            }
        )
    issues.sort(
        key=lambda issue: (issue.frame_no, issue.code, json.dumps(issue.details, ensure_ascii=True, sort_keys=True))
    )
    return StoryboardCharacterContractValidation(issues=issues, normalized_frames=normalized_frames)


def _approved_scene_beats_for_narrative(plan: Any) -> list[Any]:
    """Expose source-scene contracts under their persisted narrative beat IDs."""
    scenes = list(getattr(plan, "scene_beats", []) or [])
    by_beat_id = {
        str(getattr(scene, "beat_id", "") or ""): scene for scene in scenes if str(getattr(scene, "beat_id", "") or "")
    }
    expanded = list(scenes)
    for narrative_beat in getattr(plan, "narrative_beats", []) or []:
        narrative_beat_id = str(getattr(narrative_beat, "narrative_beat_id", "") or "")
        source_scene = next(
            (
                by_beat_id[source_beat_id]
                for source_beat_id in getattr(narrative_beat, "source_beat_ids", []) or []
                if source_beat_id in by_beat_id
            ),
            None,
        )
        if source_scene is not None and narrative_beat_id:
            expanded.append(source_scene.model_copy(update={"beat_id": narrative_beat_id}))
    return expanded


def _validate_storyboard_progression(episodes: list[Any]) -> list[dict[str, Any]]:
    """Block duplicate generated prose and actions before media production."""
    issues: list[dict[str, Any]] = []
    for episode in episodes:
        episode_no = int(getattr(episode, "episode_no", 0) or 0)
        seen_narration: dict[str, tuple[str, int]] = {}
        previous_action: tuple[str, str, int] | None = None
        for frame in getattr(episode, "frames", []) or []:
            frame_no = int(getattr(frame, "frame_no", 0) or 0)
            quality_checks = getattr(frame, "quality_checks", {}) or {}
            intentional_repeat = (
                bool(quality_checks.get("intentional_repeat")) if isinstance(quality_checks, dict) else False
            )
            raw_narration = str(getattr(frame, "narration", "") or getattr(frame, "subtitle_text", "") or "").strip()
            raw_action = str(getattr(frame, "visual_action", "") or "").strip()
            narration = normalize_story_text(raw_narration)
            action = normalize_story_text(raw_action)
            if not intentional_repeat and narration:
                previous = seen_narration.get(narration)
                if previous is not None and previous[0] != raw_narration:
                    issues.append(
                        _issue(
                            "quality.duplicate_storyboard_narration",
                            frame_no,
                            "分镜旁白重复，不能只通过 First/Then 等连接词推进剧情",
                            {"episode_no": episode_no, "frame_no": frame_no, "previous_frame_no": previous[1]},
                        )
                    )
                elif previous is None:
                    seen_narration[narration] = (raw_narration, frame_no)
            if (
                not intentional_repeat
                and action
                and previous_action
                and action == previous_action[0]
                and raw_action != previous_action[1]
            ):
                issues.append(
                    _issue(
                        "quality.duplicate_storyboard_action",
                        frame_no,
                        "相邻分镜的可视动作重复，必须推进动作、情绪、空间或后果",
                        {"episode_no": episode_no, "frame_no": frame_no, "previous_frame_no": previous_action[2]},
                    )
                )
            if action:
                previous_action = (action, raw_action, frame_no)
    return issues


def validate_fairy_tale_structure(plan: Any) -> list[dict[str, Any]]:
    pages = list(getattr(plan, "pages", []) or [])
    ids = [str((getattr(page, "data", {}) or {}).get("story_beat_id") or "") for page in pages]
    template_id = str((getattr(pages[0], "data", {}) or {}).get("story_template_id") or "") if pages else ""
    if template_id:
        try:
            required = [beat.beat_id for beat in get_story_template(template_id).required_beats]
        except ValueError:
            # Custom stories carry their own normalized beat sequence in the plan.
            required = ids
    else:
        required = []
    issues: list[dict[str, Any]] = []
    for expected, actual in zip(required, ids, strict=False):
        if expected != actual:
            issues.append(_issue("story.beat_out_of_order", 0, f"expected beat {expected}, got {actual}"))
            break
    for beat_id in required:
        if beat_id not in ids:
            issues.append(_issue("story.missing_required_beat", 0, f"missing required beat: {beat_id}"))
    for page in pages:
        page_no = int(getattr(page, "page_no", 0) or 0)
        data = getattr(page, "data", {}) or {}
        if not str(getattr(page, "action_prompt", "") or "").strip():
            issues.append(_issue("story.empty_action", page_no, "story page must have a visible action"))
        links = data.get("causal_links")
        if not isinstance(links, dict) or not links.get("expected_change"):
            issues.append(_issue("story.missing_causal_link", page_no, "story page must declare its expected change"))
    return issues


def evaluate_adaptation_quality(plan: Any) -> dict[str, Any]:
    """质量门禁：来源节点覆盖、顺序、角色状态、分集边界、最终收束、可视动作、适龄性。

    返回 ``{"blocked": bool, "issues": [...]}``，每个 issue 可定位到 episode/frame/beat。
    """
    story_map: list[Any] = list(getattr(plan, "story_map", []) or [])
    map_ids = [getattr(n, "beat_id", "") for n in story_map]
    issues: list[dict[str, Any]] = []
    issues += _planning_error_issues(plan)
    if getattr(plan, "story_quality_contract_version", "legacy") == "fairy_tale_v3":
        issues += _v3_trace_issues(plan, map_ids)
    required_beat_ids = _required_source_beat_ids(plan)
    coverage_issues, missing_beat_ids = _source_coverage_issues(required_beat_ids, map_ids)
    issues += coverage_issues

    episodes: list[Any] = list(getattr(plan, "episodes", []) or [])
    # A pure adaptation draft (no episodes yet) is not blocked for missing episodes;
    # episode-level gates only apply once episodes exist (i.e. after episode-plan).
    if episodes:
        issues += _episode_plan_issues(plan, episodes, map_ids)
    elif not getattr(plan, "source_beats", None):
        issues.append(_issue("episodes.empty", 0, "改编没有剧集"))

    order_violated = any(issue["code"] == "coverage.beat_order_violation" for issue in issues)
    coverage = {
        "required_count": len(required_beat_ids),
        "covered_count": len(required_beat_ids) - len(missing_beat_ids),
        "missing_beat_ids": missing_beat_ids,
        "ordered": not order_violated,
        "complete": not missing_beat_ids and not order_violated,
    }
    issues.sort(
        key=lambda issue: (
            int(issue.get("episode_no", 0) or 0),
            int(issue.get("frame_no", 0) or 0),
            str(issue.get("code", "")),
            json.dumps(issue.get("details", {}), ensure_ascii=True, sort_keys=True),
        )
    )
    return {"blocked": bool(issues), "issues": issues, "source_beat_coverage": coverage}


def _planning_error_issues(plan: Any) -> list[dict[str, Any]]:
    planning_error = getattr(plan, "error", None)
    if (
        getattr(plan, "status", "") not in {"storyboard_revision_required", "comic_page_revision_required"}
        or planning_error is None
    ):
        return []
    return [
        _issue(
            str(getattr(planning_error, "code", "storyboard_schema_invalid")),
            0,
            str(getattr(planning_error, "message", "分镜规划需要修订")),
        )
    ]


def _v3_trace_issues(plan: Any, map_ids: list[str]) -> list[dict[str, Any]]:
    """v3 contracts must remain traceable and independently reviewable."""
    issues: list[dict[str, Any]] = []
    facts = list(getattr(plan, "story_fact_ledger", []) or [])
    fact_ids = {str(getattr(fact, "fact_id", "")) for fact in facts}
    # Story-map nodes identify source beats; facts have their own stable IDs.
    # A beat may legitimately expand into multiple facts, so coverage is
    # checked through source_beat_id rather than comparing the two ID spaces.
    covered_source_beat_ids = {
        str(getattr(fact, "source_beat_id", "") or getattr(fact, "fact_id", "")) for fact in facts
    }
    missing_source_beat_ids = sorted(set(map_ids) - covered_source_beat_ids)
    if not facts or missing_source_beat_ids:
        issues.append(
            _issue(
                "quality.fact_ledger_incomplete",
                0,
                "事实账本必须覆盖完整故事地图",
                {"missing_source_beat_ids": missing_source_beat_ids},
            )
        )
    for bridge in list(getattr(plan, "narrative_bridges", []) or []):
        if not set(getattr(bridge, "source_fact_ids", []) or {}).issubset(fact_ids):
            issues.append(_issue("quality.bridge_untraceable", 0, "叙事扩写桥接缺少有效事实来源"))
    for scene in list(getattr(plan, "scene_beats", []) or []):
        if not set(getattr(scene, "source_fact_ids", []) or {}).issubset(fact_ids):
            issues.append(
                _issue(
                    "quality.scene_untraceable",
                    0,
                    "场景节点缺少有效事实来源",
                    {"beat_id": getattr(scene, "beat_id", "")},
                )
            )
    # Independent review is a separate gate.  Do not read the persisted
    # review result here: review_plan() must be able to re-check an older
    # draft whose previous review was blocked or incomplete.
    return issues


def _required_source_beat_ids(plan: Any) -> list[str]:
    """Required beats come from the catalog source when known, else from the plan's own source beats."""
    source_beats: list[Any] = list(getattr(plan, "source_beats", []) or [])
    fallback = [getattr(b, "beat_id", "") for b in source_beats if getattr(b, "required", True)]
    source_id = getattr(plan, "source_id", "") or ""
    if not source_id:
        return fallback
    try:
        return [b.beat_id for b in get_fairy_tale_source(source_id).source_beats if b.required]
    except ValueError:
        return fallback


def _source_coverage_issues(required_beat_ids: list[str], map_ids: list[str]) -> tuple[list[dict[str, Any]], list[str]]:
    issues: list[dict[str, Any]] = []
    missing_beat_ids = [beat_id for beat_id in required_beat_ids if beat_id not in map_ids]
    for beat_id in missing_beat_ids:
        issues.append(_issue("coverage.missing_source_beat", 0, f"缺失来源必选节点: {beat_id}", {"beat_id": beat_id}))
    # order check against source order
    if required_beat_ids and map_ids:
        seen = [b for b in map_ids if b in required_beat_ids]
        expected_order = [b for b in required_beat_ids if b in seen]
        if seen != expected_order:
            issues.append(
                _issue(
                    "coverage.beat_order_violation",
                    0,
                    "来源节点顺序被打乱",
                    {"expected": expected_order, "actual": seen},
                )
            )
    return issues, missing_beat_ids


def _episode_plan_issues(plan: Any, episodes: list[Any], map_ids: list[str]) -> list[dict[str, Any]]:
    narrative_beats: list[Any] = list(getattr(plan, "narrative_beats", []) or [])
    issues = _episode_boundary_issues(episodes, map_ids)
    issues += _final_episode_issues(episodes)
    is_v3 = getattr(plan, "story_quality_contract_version", "legacy") == "fairy_tale_v3"
    for ep in episodes:
        for frame in getattr(ep, "frames", []) or []:
            issues += _frame_issues(ep, frame, has_narrative_beats=bool(narrative_beats), is_v3=is_v3)
    issues += _validate_storyboard_progression(episodes)
    issues += _character_contract_issues(plan, episodes, map_ids)
    if narrative_beats:
        issues += _narrative_trace_issues(episodes, narrative_beats, map_ids)
    issues += _lifecycle_reappearance_issues(plan, episodes, map_ids)
    return issues


def _episode_boundary_issues(episodes: list[Any], map_ids: list[str]) -> list[dict[str, Any]]:
    """Adjacent episodes must cover consecutive source beats."""
    issues: list[dict[str, Any]] = []
    positions = {beat_id: index for index, beat_id in enumerate(map_ids)}
    for prev, nxt in zip(episodes, episodes[1:], strict=False):
        prev_end = getattr(prev, "end_story_beat_id", "")
        nxt_start = getattr(nxt, "start_story_beat_id", "")
        if prev_end not in positions or nxt_start not in positions or positions[nxt_start] != positions[prev_end] + 1:
            issues.append(
                _issue(
                    "episodes.split_mid_beat",
                    getattr(prev, "episode_no", 0),
                    "剧集边界存在重叠、缺口或在剧情节点内部截断",
                    {"episode_no": getattr(prev, "episode_no", 0)},
                )
            )
    return issues


def _final_episode_issues(episodes: list[Any]) -> list[dict[str, Any]]:
    finals = [ep for ep in episodes if getattr(ep, "is_final_episode", False)]
    if len(finals) != 1:
        return [_issue("episodes.final_resolution_missing", 0, "必须有且仅有一个 final_resolution 最终集")]
    if finals[0].ending_type is not FairyTaleEndingType.FINAL_RESOLUTION:
        return [
            _issue(
                "episodes.final_resolution_wrong_type",
                finals[0].episode_no,
                "最终集 ending_type 不是 final_resolution",
                {"episode_no": finals[0].episode_no},
            )
        ]
    return []


def _frame_issues(ep: Any, frame: Any, *, has_narrative_beats: bool, is_v3: bool) -> list[dict[str, Any]]:
    """Per-frame production readiness: visual action, speech, subtitles, prompt, age, traces, causality."""
    loc = {
        "episode_no": getattr(ep, "episode_no", 0),
        "frame_no": getattr(frame, "frame_no", 0),
        "beat_id": getattr(frame, "story_beat_id", ""),
    }

    def text(name: str) -> str:
        return str(getattr(frame, name, "") or "").strip()

    prompt = getattr(frame, "image_prompt", None)
    qc = getattr(frame, "quality_checks", {}) or {}
    causal_link = getattr(frame, "causal_link", {}) or {}
    has_explicit_chain = bool(causal_link.get("cause")) and bool(causal_link.get("effect"))
    has_explained_state_chain = (
        bool(causal_link.get("explanation"))
        and bool(getattr(frame, "previous_state", {}) or {})
        and bool(getattr(frame, "next_state", {}) or {})
    )
    checks = [
        (not text("visual_action"), "frame.empty_visual_action", "分镜缺少可视动作"),
        (
            not text("narration") and not list(getattr(frame, "dialogue_segments", []) or []),
            "frame.empty_speech",
            "分镜缺少旁白或对白",
        ),
        (not text("subtitle_text"), "frame.empty_subtitle", "分镜缺少字幕"),
        (not text("camera_direction"), "frame.empty_camera", "分镜缺少镜头描述"),
        (
            not prompt or not str(getattr(prompt, "prompt", "") or "").strip(),
            "frame.empty_image_prompt",
            "分镜缺少图片 Prompt",
        ),
        (isinstance(qc, dict) and qc.get("age_appropriate") is False, "frame.age_inappropriate", "分镜不符合适龄规则"),
        (
            has_narrative_beats and not text("narrative_beat_id"),
            "frame.missing_narrative_trace",
            "分镜缺少剧情链路标识",
        ),
        (
            has_narrative_beats and not list(getattr(frame, "source_beat_ids", []) or []),
            "frame.missing_source_trace",
            "分镜缺少来源节点追溯",
        ),
        (
            is_v3 and not list(getattr(frame, "source_fact_ids", []) or []),
            "frame.missing_fact_trace",
            "v3 分镜缺少事实账本追溯",
        ),
        (
            not has_explicit_chain and not has_explained_state_chain,
            "frame.missing_causal_chain",
            "分镜必须明确前因与结果",
        ),
    ]
    return [_issue(code, 0, message, loc) for failed, code, message in checks if failed]


def _character_contract_issues(plan: Any, episodes: list[Any], map_ids: list[str]) -> list[dict[str, Any]]:
    approved_scene_beats = _approved_scene_beats_for_narrative(plan)
    character_ids = approved_canonical_character_ids(
        characters=list(getattr(plan, "characters", []) or []),
        character_bible=list(getattr(plan, "character_bible", []) or []),
        scene_beats=approved_scene_beats,
    )
    contract_result = validate_storyboard_character_contract(
        [frame for episode in episodes for frame in getattr(episode, "frames", []) or []],
        canonical_character_ids=character_ids,
        approved_scene_beats=approved_scene_beats,
        character_lifecycle_ledger=list(getattr(plan, "character_lifecycle_ledger", []) or []),
        story_beat_order=map_ids,
    )
    return [
        _issue(issue.code, 0, issue.message, {"frame_no": issue.frame_no, **issue.details})
        for issue in contract_result.issues
    ]


def _narrative_trace_issues(
    episodes: list[Any], narrative_beats: list[Any], map_ids: list[str]
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    covered_scene_ids = {
        str(getattr(frame, "narrative_beat_id", "") or "")
        for episode in episodes
        for frame in getattr(episode, "frames", []) or []
    }
    for scene in narrative_beats:
        source_ids = list(getattr(scene, "source_beat_ids", []) or [])
        if source_ids and not any(source_id in map_ids for source_id in source_ids):
            issues.append(
                _issue(
                    "narrative.invalid_source_trace",
                    0,
                    "剧情单元引用了不存在的来源节点",
                    {"beat_id": source_ids[0]},
                )
            )
    if not covered_scene_ids:
        issues.append(_issue("narrative.empty_frame_trace", 0, "分镜没有关联任何剧情单元"))
    return issues


def _lifecycle_value(entry: Any, name: str, default: Any = "") -> Any:
    return entry.get(name, default) if isinstance(entry, dict) else getattr(entry, name, default)


def _lifecycle_reappearance_issues(plan: Any, episodes: list[Any], map_ids: list[str]) -> list[dict[str, Any]]:
    """A character that is absent, dead or transformed must not reappear in a later beat."""
    issues: list[dict[str, Any]] = []
    beat_positions = {beat_id: index for index, beat_id in enumerate(map_ids)}
    frames = [frame for ep in episodes for frame in getattr(ep, "frames", []) or []]
    for entry in list(getattr(plan, "character_lifecycle_ledger", []) or []):
        state = str(_lifecycle_value(entry, "lifecycle_state", "unknown") or "unknown").lower()
        if state not in {"absent", "dead", "transformed"}:
            continue
        character_id = str(_lifecycle_value(entry, "character_id", ""))
        after_position = beat_positions.get(str(_lifecycle_value(entry, "beat_id", "")), -1)
        allowed = set(_lifecycle_value(entry, "allowed_next_appearances", []) or [])
        for frame in frames:
            frame_beat_id = getattr(frame, "story_beat_id", "")
            shown = {
                str(item.get("character_id", ""))
                for item in (getattr(frame, "characters_on_screen", []) or [])
                if isinstance(item, dict)
            }
            if (
                character_id in shown
                and beat_positions.get(frame_beat_id, -1) > after_position
                and frame_beat_id not in allowed
            ):
                issues.append(
                    _issue(
                        "character.lifecycle_reappearance",
                        0,
                        "角色在离场/终结后再次出现",
                        {"beat_id": frame_beat_id, "frame_no": getattr(frame, "frame_no", 0)},
                    )
                )
    return issues
