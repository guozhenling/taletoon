from __future__ import annotations

import json
from typing import Any

PROMPT_TEMPLATE_VERSION = "picturebook_multimodal_v1"

_TASKS = {
    "source_style_analysis": "分析参考视频/图片的画风、角色、镜头、字幕与音频节奏，只提取可复用的抽象规律，不复制具体人物或版权元素。",
    "cross_source_synthesis": "综合多个来源报告，生成统一的角色圣经、风格圣经、镜头规则和学习目标，不让单个来源覆盖其他来源。",
    "story_plan_polish": "检查故事的起因、行动、障碍、转折、结局与前后状态，补足因果链和适龄英文表达。",
    "page_prompt_generation": "为每一页生成可供图片模型使用的结构化提示词，保持角色、服装、道具、色板和场景连续。",
    "story_quality_review": "审查故事结构、人物连续性、学习目标对齐和年龄适配，返回可定位、可修复的问题。",
}


def build_multimodal_prompt(
    task_type: str, input_payload: dict[str, Any], constraints: dict[str, Any] | None = None
) -> dict[str, Any]:
    if task_type not in _TASKS:
        raise ValueError(f"不支持的多模态任务类型：{task_type}")
    schema = {
        "task_type": task_type,
        "summary": "string",
        "result": "object",
        "issues": [
            {
                "code": "string",
                "severity": "info|warning|error",
                "location": "string",
                "message": "string",
                "fix": "string",
            }
        ],
    }
    return {
        "template_version": PROMPT_TEMPLATE_VERSION,
        "task_type": task_type,
        "messages": [
            {
                "role": "system",
                "content": "你是幼儿英语绘本的多模态导演、语言教师和连续性审校员。输出严格 JSON，不输出 Markdown。",
            },
            {
                "role": "user",
                "content": (
                    f"任务：{_TASKS[task_type]}\n"
                    "硬约束：适龄改写必须使用输入的 age_range；英文学习句必须短、可朗读、有上下文；图片内文字由后处理渲染，图片提示词不得要求模型绘制字幕；所有参考对象只允许抽象化风格。\n"
                    f"输入：{json.dumps(input_payload, ensure_ascii=False, default=str)}\n"
                    f"额外约束：{json.dumps(constraints or {}, ensure_ascii=False)}\n"
                    f"JSON schema：{json.dumps(schema, ensure_ascii=False)}"
                ),
            },
        ],
        "schema": schema,
    }


__all__ = ["PROMPT_TEMPLATE_VERSION", "build_multimodal_prompt"]
