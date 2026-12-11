"""Turn a storyboard model's creative frames into fully traced storyboard frames.

The storyboard model writes what only it can write: what is on screen, what is
said, the camera and the emotional beat, plus the one ID it is handed (the
narrative unit the frame covers). Everything else is bookkeeping that the
system already knows exactly, so the system fills it in:

- the story beat and source beat (from the narrative unit),
- the source facts (from the fact ledger of that beat),
- the narrative bridges (resolved later from the facts and the scene ledger),
- character IDs (matched from the names the model used),
- the scene's required and forbidden characters,
- the image prompt and the narration voice.

Earlier, the model had to copy seven kinds of ledger IDs into every frame, and
most planning failures were IDs it copied wrongly. A named character the cast
does not know (e.g. "female ghoul") used to fail the whole episode. Now it
becomes a background extra, and the frame records a warning.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from taletoon.picturebook.fairy_tale_models import (
    StoryAdaptationDraft,
    StoryboardFrameDraft,
    StoryboardImagePrompt,
    TtsStyle,
)
from taletoon.picturebook.fairy_tale_quality import _character_alias_keys

DEFAULT_TTS_STYLE = TtsStyle(voice="narrator", speed=1.0)


@dataclass
class FrameCompletion:
    frames: list[StoryboardFrameDraft] = field(default_factory=list)
    skipped: list[dict[str, Any]] = field(default_factory=list)
    unresolved_characters: list[str] = field(default_factory=list)


def _tokens(value: str) -> set[str]:
    return {token.casefold() for token in re.findall(r"[^\W_]+", value, flags=re.UNICODE) if len(token) > 1}


class CharacterResolver:
    """Map the names a model writes onto approved canonical character IDs."""

    def __init__(self, canonical_ids: dict[str, str], draft: StoryAdaptationDraft) -> None:
        self._canonical_ids = canonical_ids
        approved = set(canonical_ids.values())
        self._token_index: list[tuple[set[str], str]] = []
        for character in [*draft.characters, *draft.character_bible]:
            canonical = canonical_ids.get(str(getattr(character, "character_id", "")), "")
            if canonical not in approved:
                continue
            names = [getattr(character, "name", ""), *(getattr(character, "aliases", []) or [])]
            for name in names:
                tokens = _tokens(str(name))
                if tokens:
                    self._token_index.append((tokens, canonical))
        self.names = {
            canonical: str(getattr(character, "name", canonical))
            for character in draft.characters
            if (canonical := canonical_ids.get(str(character.character_id), ""))
        }

    def resolve(self, raw: Any) -> str | None:
        text = str((raw.get("character_id") or raw.get("name") or "") if isinstance(raw, dict) else raw or "").strip()
        if not text:
            return None
        for key in _character_alias_keys(text):
            if self._canonical_ids.get(key):
                return self._canonical_ids[key]
        # "King Odysseus" / "Odysseus' son" style variants: a unique character
        # whose every name token appears in the written name.
        written = _tokens(text)
        matches = {canonical for tokens, canonical in self._token_index if tokens and tokens <= written}
        return next(iter(matches)) if len(matches) == 1 else None


def _narrative_index(draft: StoryAdaptationDraft) -> dict[str, Any]:
    return {beat.narrative_beat_id: beat for beat in draft.narrative_beats}


def _facts_by_beat(draft: StoryAdaptationDraft, allowed_fact_ids: set[str]) -> dict[str, list[str]]:
    facts: dict[str, list[str]] = {}
    for fact in sorted(draft.story_fact_ledger, key=lambda item: item.order):
        if fact.fact_id not in allowed_fact_ids:
            continue
        for key in {str(fact.source_beat_id or "").strip(), fact.fact_id}:
            if key:
                facts.setdefault(key, []).append(fact.fact_id)
    return facts


def _scene_for(beat_id: str, scenes: list[dict[str, Any]], fact_ids: list[str]) -> dict[str, Any] | None:
    for scene in scenes:
        if scene.get("beat_id") == beat_id or set(scene.get("source_fact_ids") or []) & set(fact_ids):
            return scene
    return None


def _assign_narrative_ids(items: list[dict[str, Any]], contract_ids: list[str]) -> list[str | None]:
    """The narrative unit of each raw frame; ``None`` when it cannot be known."""
    allowed = set(contract_ids)
    assigned: list[str | None] = [
        str(item.get("narrative_beat_id") or "").strip() or None if isinstance(item, dict) else None for item in items
    ]
    assigned = [value if value in allowed else None for value in assigned]
    if all(value is None for value in assigned) and len(items) == len(contract_ids):
        # The model answered unit by unit but garbled every ID: use the order.
        return list(contract_ids)
    return assigned


def _text(item: dict[str, Any], key: str) -> str:
    value = item.get(key)
    return value.strip() if isinstance(value, str) else ""


def _dialogue(item: dict[str, Any]) -> list[dict[str, str]]:
    segments = []
    for segment in item.get("dialogue_segments") or item.get("dialogue") or []:
        if isinstance(segment, dict) and str(segment.get("text", "")).strip():
            segments.append({"speaker": str(segment.get("speaker", "")).strip(), "text": str(segment["text"]).strip()})
    return segments


def _image_prompt(visual_action: str, location: str, camera: str) -> StoryboardImagePrompt:
    parts = ["Landscape 16:9 storybook frame.", visual_action.rstrip(".") + "."]
    if location:
        parts.append(f"Setting: {location}.")
    if camera:
        parts.append(f"Camera: {camera}.")
    return StoryboardImagePrompt(prompt=" ".join(parts), negative="")


def complete_frames(
    raw: Any,
    *,
    draft: StoryAdaptationDraft,
    narrative_beat_ids: list[str],
    narrative_to_story_beat_id: dict[str, str],
    allowed_fact_ids: set[str],
    scene_beats: list[dict[str, Any]],
    resolver: CharacterResolver,
) -> FrameCompletion:
    """Validate the model's creative frames and fill every traceable field."""
    result = FrameCompletion()
    items = raw.get("frames") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return result
    narrative_index = _narrative_index(draft)
    facts_by_beat = _facts_by_beat(draft, allowed_fact_ids)
    for position, (item, narrative_id) in enumerate(
        zip(items, _assign_narrative_ids(items, narrative_beat_ids), strict=True), start=1
    ):
        if not isinstance(item, dict) or narrative_id is None:
            result.skipped.append({"position": position, "reason": "unknown_narrative_unit"})
            continue
        visual_action = _text(item, "visual_action")
        narration = _text(item, "narration")
        dialogue = _dialogue(item)
        if not visual_action or not (narration or dialogue):
            result.skipped.append({"position": position, "narrative_beat_id": narrative_id, "reason": "empty_frame"})
            continue
        story_beat_id = narrative_to_story_beat_id.get(narrative_id, "")
        narrative = narrative_index.get(narrative_id)
        source_beat_ids = list(getattr(narrative, "source_beat_ids", []) or [story_beat_id])
        fact_ids = list(dict.fromkeys(fact for beat in source_beat_ids for fact in facts_by_beat.get(beat, [])))
        scene = _scene_for(story_beat_id, scene_beats, fact_ids)

        written = item.get("characters") or item.get("characters_on_screen") or []
        resolved: list[str] = []
        unresolved: list[str] = []
        for entry in written if isinstance(written, list) else []:
            canonical = resolver.resolve(entry)
            label = str(entry.get("name") or entry.get("character_id") if isinstance(entry, dict) else entry).strip()
            if canonical:
                if canonical not in resolved:
                    resolved.append(canonical)
            elif label and label not in unresolved:
                unresolved.append(label)
        scene_required = [
            canonical
            for name in (scene or {}).get("visible_characters", []) or []
            if (canonical := resolver.resolve(name))
        ]
        scene_forbidden = [
            canonical
            for name in (scene or {}).get("forbidden_characters", []) or []
            if (canonical := resolver.resolve(name))
        ]
        forbidden = list(dict.fromkeys(scene_forbidden))
        shown_forbidden = [character_id for character_id in resolved if character_id in forbidden]
        if shown_forbidden:
            result.skipped.append(
                {
                    "position": position,
                    "narrative_beat_id": narrative_id,
                    "reason": "forbidden_character_on_screen",
                    "characters": [resolver.names.get(c, c) for c in shown_forbidden],
                }
            )
            continue
        required = list(dict.fromkeys([*resolved, *scene_required]))
        result.unresolved_characters.extend(name for name in unresolved if name not in result.unresolved_characters)

        location = _text(item, "location") or str((scene or {}).get("location", ""))
        camera = _text(item, "camera_direction") or "medium shot"
        props = [str(prop) for prop in item.get("props") or [] if str(prop).strip()]
        causal_link = item.get("causal_link") if isinstance(item.get("causal_link"), dict) else {}
        quality_checks: dict[str, Any] = {"trace_assigned_by_system": True}
        if unresolved:
            quality_checks["unresolved_character_names"] = unresolved
        frame = StoryboardFrameDraft(
            frame_no=len(result.frames) + 1,
            story_beat_id=story_beat_id,
            narrative_beat_id=narrative_id,
            dramatic_function=str(getattr(narrative, "effect", "") or ""),
            source_beat_ids=source_beat_ids,
            source_fact_ids=fact_ids,
            narrative_bridge_ids=list((scene or {}).get("narrative_bridge_ids") or []),
            scene_role=str((scene or {}).get("scene_purpose") or getattr(narrative, "effect", "") or "story"),
            required_character_ids=required,
            named_actor_ids=list(resolved),
            forbidden_character_ids=forbidden,
            visible_characters=required,
            forbidden_characters=forbidden,
            background_extras=("Unnamed background figures: " + ", ".join(unresolved)) if unresolved else "none",
            characters_on_screen=[
                {"character_id": character_id, "name": resolver.names.get(character_id, character_id)}
                for character_id in required
            ],
            continuity_anchors={"location": location, "props": props},
            location=location,
            props=props,
            visual_action=visual_action,
            emotional_state=_text(item, "emotional_state"),
            narration=narration,
            dialogue_segments=dialogue,
            subtitle_text=_text(item, "subtitle_text") or narration or " ".join(d["text"] for d in dialogue),
            camera_direction=camera,
            image_prompt=_image_prompt(visual_action, location, camera),
            tts_style=DEFAULT_TTS_STYLE,
            causal_link={
                "cause": str(causal_link.get("cause") or getattr(narrative, "cause", "") or ""),
                "effect": str(causal_link.get("effect") or getattr(narrative, "effect", "") or ""),
            },
            next_state=item.get("next_state") if isinstance(item.get("next_state"), dict) else {},
            emotional_transition=item.get("emotional_transition")
            if isinstance(item.get("emotional_transition"), dict)
            else {},
            quality_checks=quality_checks,
        )
        if result.frames:
            frame = frame.model_copy(update={"previous_state": dict(result.frames[-1].next_state or {})})
        result.frames.append(frame)
    return result
