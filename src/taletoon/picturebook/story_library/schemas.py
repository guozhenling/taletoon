from __future__ import annotations

from pydantic import BaseModel, Field


class StoryCharacter(BaseModel):
    character_id: str
    name: str
    role: str
    traits: str


class StoryBeat(BaseModel):
    beat_id: str
    beat_type: str
    purpose: str
    required_entities: list[str] = Field(default_factory=list)
    preconditions: list[str] = Field(default_factory=list)
    action: str
    expected_change: str
    allowed_page_range: tuple[int, int] = (1, 10)
    must_be_resolved_by: str | None = None


class LearningRecommendation(BaseModel):
    pattern: str
    vocabulary: list[str] = Field(default_factory=list)


class StoryBlueprint(BaseModel):
    story_id: str
    title_zh: str
    title_en: str
    source_family: str
    adaptation_policy: str
    characters: list[StoryCharacter]
    required_beats: list[StoryBeat]
    optional_beats: list[StoryBeat] = Field(default_factory=list)
    ending: str
    recommended_learning: LearningRecommendation


def validate_story_blueprint(blueprint: StoryBlueprint) -> list[str]:
    issues: list[str] = []
    beats = blueprint.required_beats
    ids = [beat.beat_id for beat in beats]
    if len(ids) != len(set(ids)):
        issues.append("required_beats contains duplicate beat_id")
    required = {"setup", "inciting_incident", "resolution", "review"}
    missing = sorted(required - set(ids))
    if missing:
        issues.append(f"required beats missing: {', '.join(missing)}")
    if ids and ids[0] != "setup":
        issues.append("setup must be the first required beat")
    if ids and ids[-1] != "review":
        issues.append("review must be the last required beat")
    if not blueprint.characters:
        issues.append("story must have at least one character")
    if not blueprint.ending.strip():
        issues.append("story must define an ending")
    return issues
