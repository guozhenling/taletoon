"""Build docs/TROUBLESHOOTING.md from the issue catalog.

The production page explains failures with ``issue_catalog.explain_failure``.
This module runs one example message per issue through that same function and
writes what the page would show, so the document cannot drift from the app.

Regenerate after changing the catalog::

    python -m taletoon.workbench.troubleshooting_doc --write

``tests/test_troubleshooting_doc.py`` fails when the file is out of date or an
issue has no example here.
"""

from __future__ import annotations

from pathlib import Path
import sys
from typing import Any

from taletoon.provider_errors import tag
from taletoon.workbench.issue_catalog import ACTION_CONTINUE, ACTION_NONE, ACTION_RETRY, explain_failure

DOC_PATH = Path(__file__).resolve().parents[3] / "docs" / "TROUBLESHOOTING.md"

# (expected issue code, example message, explain_failure keyword arguments). Each
# message is the kind of text a failed step really stores.
EXAMPLES: list[tuple[str, str, dict[str, Any]]] = [
    ("script_review", "剧本已写好，等你确认：确认后才开始画角色和漫画页。", {"node_type": "script_review"}),
    (
        "character_review_rejected",
        '角色图片审核未通过：[{"panel_no": 2, "reason": "主角的头发是黑色，设定图里是棕色"}]',
        {"node_type": "comic_page_image"},
    ),
    ("model_key_missing", "TTS 模型缺少 API Key，请在 .env 配置 TTS_API_KEY 或 OPENAI_API_KEY。", {}),
    ("model_auth", tag("HTTP 401 from Google TTS: API key not valid.", "tts", "auth"), {}),
    ("model_quota", tag("HTTP 429 from image API: You exceeded your current quota.", "image", "quota"), {}),
    ("model_rate_limit", tag("Multimodal provider returned 429: Too Many Requests", "multimodal", "rate_limit"), {}),
    (
        "model_unavailable_name",
        tag("LLM 请求失败：The model `gpt-missing` does not exist.", "text", "model"),
        {},
    ),
    ("model_timeout", tag("LLM 请求失败：timed out", "text", "timeout"), {}),
    ("model_unavailable", tag("HTTP 503 from TTS API: Service Unavailable", "tts", "server"), {}),
    ("network", tag("Could not reach image API: [Errno 61] Connection refused", "image", "network"), {}),
    (
        "model_output_truncated",
        tag("模型输出达到长度上限被截断（max_tokens=8000）。", "text", "truncated"),
        {"node_type": "story_plan"},
    ),
    ("story_logic_unclear", "story.logic_unclear：只听旁白讲不清关键情节（谁怎样发现了作弊）。", {}),
    ("multimodal_missing", "角色审核不可用：多模态模型未配置。", {"node_type": "comic_page_image"}),
    ("image_canvas_missing", "image_canvas_profile_missing", {"node_type": "comic_page_image"}),
    (
        "image_size_rejected",
        tag("HTTP 400 from image API: Invalid size '2048x1152'. Supported sizes are 1024x1024.", "image", "request"),
        {"node_type": "comic_page_image"},
    ),
    ("ffmpeg_missing", "ffmpeg not found on PATH", {"node_type": "video_compose"}),
    ("quality_gate", "质检未通过：第 3 集字幕与配音时长不一致。", {"category": "quality"}),
    ("known_bug_fixed", "cannot transition node from succeeded to running", {}),
    ("unknown", "something unexpected happened", {}),
]

_ACTION_TEXT = {
    ACTION_CONTINUE: "按钮「{label}」：重试失败的步骤，已完成的步骤保留。",
    ACTION_RETRY: "按钮「{label}」：重新运行这个任务。",
    ACTION_NONE: "这一步不需要重试，按页面上的提示操作。",
}


def build_markdown() -> str:
    lines = [
        "# 故障排查 · Troubleshooting",
        "",
        "> 本文件由 `python -m taletoon.workbench.troubleshooting_doc --write` 根据",
        "> `workbench/issue_catalog.py` 自动生成，内容与制作页上显示的说明一致。请勿手改。",
        ">",
        "> Generated from `workbench/issue_catalog.py`: each entry is what the production page",
        "> shows for that kind of failure. Do not edit by hand.",
        "",
        "制作页遇到问题时，会显示“发生了什么 / 怎么修 / 一个继续按钮”。下面按问题列出每种情况，",
        "以及一条会触发它的典型错误信息。模型服务的错误在出错的地方就被分类（见 `provider_errors.py`），",
        "所以页面能准确说出是哪个模型、哪类问题。",
        "",
        "所有密钥和模型设置都只在 `.env` 里改；设置页是只读的，可以用「检查连接」逐个测试。",
        "",
        "## 目录",
        "",
    ]
    rendered = []
    for code, message, kwargs in EXAMPLES:
        issue = explain_failure(message, **kwargs)
        if issue.code != code:
            raise AssertionError(f"example for {code!r} is explained as {issue.code!r}")
        lines.append(f"- [{issue.title}](#{code}) · {issue.title_en}")
        rendered.append((code, message, issue))
    lines.append("")
    for code, message, issue in rendered:
        lines += [
            f'<a id="{code}"></a>',
            f"## {issue.title}",
            "",
            f"*{issue.title_en}* · `{code}`",
            "",
            f"**典型错误信息：** `{message}`",
            "",
            issue.explanation,
            "",
            f"> {issue.explanation_en}",
            "",
        ]
        if issue.steps:
            lines.append("**怎么修**")
            lines.append("")
            lines += [f"{index}. {step}" for index, step in enumerate(issue.steps, 1)]
            lines.append("")
            lines.append("<details><summary>How to fix</summary>")
            lines.append("")
            lines += [f"{index}. {step}" for index, step in enumerate(issue.steps_en, 1)]
            lines.append("")
            lines.append("</details>")
            lines.append("")
        lines.append(_ACTION_TEXT[issue.action].format(label=issue.action_label))
        if issue.temporary:
            lines.append("这通常是暂时的，稍后重试一般就能恢复。")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    text = build_markdown()
    if "--write" in args:
        DOC_PATH.write_text(text, encoding="utf-8")
        print(f"wrote {DOC_PATH}")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
