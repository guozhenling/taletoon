from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from taletoon.picturebook.story_library.schemas import (
    LearningRecommendation,
    StoryBeat,
    StoryBlueprint,
    StoryCharacter,
    validate_story_blueprint,
)


class CustomStoryCharacter(BaseModel):
    character_id: str
    name: str
    role: str
    goal: str


class CustomStoryInput(BaseModel):
    story_id: str
    title_zh: str
    title_en: str
    summary: str = Field(min_length=10, max_length=2000)
    characters: list[CustomStoryCharacter | dict] = Field(min_length=1, max_length=8)
    plot_summary: str = Field(min_length=20, max_length=5000)
    ending: str = Field(min_length=10, max_length=1000)

    @field_validator("story_id", "title_zh", "title_en", "summary", "plot_summary", "ending")
    @classmethod
    def strip_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("自定义故事字段不能为空")
        return value


def build_custom_story_blueprint(request: CustomStoryInput) -> StoryBlueprint:
    plot = request.plot_summary.lower()
    conflict_markers = (
        "lost",
        "lose",
        "loses",
        "missing",
        "problem",
        "but",
        "however",
        "找不到",
        "丢",
        "问题",
        "但是",
        "困难",
    )
    if not any(marker in plot for marker in conflict_markers):
        raise ValueError("自定义故事至少需要描述一个冲突或问题")
    characters = [
        item if isinstance(item, CustomStoryCharacter) else CustomStoryCharacter.model_validate(item)
        for item in request.characters
    ]
    blueprint = StoryBlueprint(
        story_id=request.story_id,
        title_zh=request.title_zh,
        title_en=request.title_en,
        source_family="用户自定义故事",
        adaptation_policy="保留用户目标和结局，使用 age_range 做语言、冲突和页面密度适配。",
        characters=[
            StoryCharacter(character_id=item.character_id, name=item.name, role=item.role, traits=f"goal: {item.goal}")
            for item in characters
        ],
        required_beats=[
            StoryBeat(
                beat_id="setup",
                beat_type="setup",
                purpose="建立角色与场景",
                action=request.summary,
                expected_change="角色开始追求目标",
            ),
            StoryBeat(
                beat_id="desire",
                beat_type="desire",
                purpose="明确角色目标",
                action=f"{characters[0].name} makes a clear plan.",
                expected_change="计划开始执行",
            ),
            StoryBeat(
                beat_id="inciting_incident",
                beat_type="inciting incident",
                purpose="问题出现",
                action=request.plot_summary,
                expected_change="原计划受到阻碍",
                must_be_resolved_by="resolution",
            ),
            StoryBeat(
                beat_id="attempt_one",
                beat_type="attempt",
                purpose="第一次行动",
                action=f"{characters[0].name} tries the first safe idea.",
                expected_change="第一次行动带来新线索",
            ),
            StoryBeat(
                beat_id="failure_one",
                beat_type="failure",
                purpose="第一次失败",
                action="The first idea does not work.",
                expected_change="角色需要改变方法",
            ),
            StoryBeat(
                beat_id="attempt_two",
                beat_type="attempt",
                purpose="第二次行动",
                action=f"{characters[0].name} asks a friend and tries again.",
                expected_change="帮助带来解决线索",
            ),
            StoryBeat(
                beat_id="failure_two",
                beat_type="failure",
                purpose="最后考验",
                action="The problem is still difficult, but the friends stay together.",
                expected_change="角色做出关键选择",
            ),
            StoryBeat(
                beat_id="turning_point",
                beat_type="turning point",
                purpose="关键发现",
                action="The friends discover a kinder and smarter way forward.",
                expected_change="目标终于可实现",
            ),
            StoryBeat(
                beat_id="resolution",
                beat_type="resolution",
                purpose="完成目标",
                action=request.ending,
                expected_change="角色完成目标并获得情绪收束",
            ),
            StoryBeat(
                beat_id="review",
                beat_type="review",
                purpose="复习学习目标",
                action="The characters repeat the story lesson together.",
                expected_change="学习目标被记住",
            ),
        ],
        ending=request.ending,
        recommended_learning=LearningRecommendation(pattern="We can try again.", vocabulary=[]),
    )
    issues = validate_story_blueprint(blueprint)
    if issues:
        raise ValueError("自定义故事蓝图无效: " + "; ".join(issues))
    return blueprint
