from __future__ import annotations

from collections.abc import Callable
from typing import Any

from taletoon.picturebook.multimodal_prompt_templates import build_multimodal_prompt


def run_multimodal_step(
    task_type: str,
    input_payload: dict[str, Any],
    *,
    chat_json_fn: Callable[[list[dict[str, str]]], dict[str, Any]] | None = None,
    constraints: dict[str, Any] | None = None,
) -> dict[str, Any]:
    prompt = build_multimodal_prompt(task_type, input_payload, constraints)
    if chat_json_fn is None:
        return {
            "template_version": prompt["template_version"],
            "task_type": task_type,
            "summary": "未调用模型，保留确定性基线。",
            "result": {},
            "issues": [],
        }
    result = chat_json_fn(prompt["messages"])
    if not isinstance(result, dict):
        raise ValueError("多模态模型必须返回 JSON 对象")
    return {"template_version": prompt["template_version"], "task_type": task_type, **result}


__all__ = ["run_multimodal_step"]
