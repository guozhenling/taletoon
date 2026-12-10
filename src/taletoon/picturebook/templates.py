from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PicturebookTemplate:
    template_id: str
    name: str
    page_goals: tuple[str, ...]
    metadata: dict[str, str] | None = None


OBJECT_INTRO_4_SHOTS = PicturebookTemplate(
    template_id="object_intro_4_shots",
    name="物体认知 4 镜头",
    page_goals=("认识物体", "认识颜色", "认识形状", "生活应用"),
)

CRAYON_OBJECT_LEARNING_V1 = PicturebookTemplate(
    template_id="crayon_object_learning_v1",
    name="手绘蜡笔绘本",
    page_goals=("识别", "颜色", "形状", "用途", "偏好"),
    metadata={
        "art_style": "childlike crayon and colored-pencil illustration",
        "subtitle_style": "bilingual_integrated",
        "scene_arc": "identify -> color -> shape -> use -> preference",
    },
)

STORY_NARRATIVE_V1 = PicturebookTemplate(
    template_id="story_narrative_v1",
    name="连续英文故事绘本",
    page_goals=(
        "标题/人物登场",
        "场景建立",
        "问题出现",
        "第一次行动",
        "变化/障碍",
        "解决行动",
        "结果与情绪",
        "复习/跟读",
    ),
    metadata={
        "generation_mode": "story_narrative_v1",
        "page_range": "7-10",
    },
)

SIMPLE_THEME_V1 = PicturebookTemplate(
    template_id="simple_theme_v1",
    name="简单英文主题绘本",
    page_goals=("主题引入", "主题词/对象 1", "主题词/对象 2", "主题词/对象 3", "句式重复练习", "主题总结与跟读"),
    metadata={
        "generation_mode": "simple_theme_v1",
        "page_range": "5-8",
        "sentence_pattern": "I see {word}.",
    },
)


TEMPLATES: dict[str, PicturebookTemplate] = {
    OBJECT_INTRO_4_SHOTS.template_id: OBJECT_INTRO_4_SHOTS,
    CRAYON_OBJECT_LEARNING_V1.template_id: CRAYON_OBJECT_LEARNING_V1,
    STORY_NARRATIVE_V1.template_id: STORY_NARRATIVE_V1,
    SIMPLE_THEME_V1.template_id: SIMPLE_THEME_V1,
}


def get_template(template_id: str) -> PicturebookTemplate:
    return TEMPLATES.get(template_id, OBJECT_INTRO_4_SHOTS)
