"""Plain-language explanations for task failures.

Every page that shows a failed or paused task asks one question: what went
wrong, and what do I do now? The raw error (``image_canvas_profile_missing``,
``HTTP 401 from Google TTS: ...``) answers neither. This module maps known
failures to a short title, a cause in plain words, concrete fix steps and the
one action that resumes the work. Unknown failures still get a useful generic
answer, with the original message kept for the technical details.

Rules are checked in order; the first match wins. Keep each rule small and add
a test for it in ``tests/test_issue_catalog.py``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import re
from typing import Any

from taletoon import provider_errors

SETTINGS_URL = "/settings/models/view"

# What the primary button does.
ACTION_CONTINUE = "continue"  # retry the failed steps; finished steps are kept
ACTION_RETRY = "retry"  # run the whole (short) task again
ACTION_NONE = "none"


Text = tuple[str, str]  # (Chinese, English)


@dataclass(frozen=True)
class Issue:
    code: str
    title: str
    explanation: str
    steps: list[str] = field(default_factory=list)
    action: str = ACTION_CONTINUE
    action_label: str = "从中断处继续"
    settings_link: bool = False
    temporary: bool = False
    title_en: str = ""
    explanation_en: str = ""
    steps_en: list[str] = field(default_factory=list)
    action_label_en: str = "Continue from here"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _issue(
    code: str,
    title: Text,
    explanation: Text,
    steps: list[Text],
    *,
    action: tuple[str, Text] | None = None,
    settings_link: bool = False,
    temporary: bool = False,
) -> Issue:
    kind, label = action or (ACTION_CONTINUE, ("从中断处继续", "Continue from here"))
    return Issue(
        code=code,
        title=title[0],
        title_en=title[1],
        explanation=explanation[0],
        explanation_en=explanation[1],
        steps=[step[0] for step in steps],
        steps_en=[step[1] for step in steps],
        action=kind,
        action_label=label[0],
        action_label_en=label[1],
        settings_link=settings_link,
        temporary=temporary,
    )


_ENV_NOTE: Text = ("改完 .env 不需要重启服务。", "No restart is needed after editing .env.")
_CONTINUE = (ACTION_CONTINUE, ("从中断处继续", "Continue from here"))
_RETRY = (ACTION_RETRY, ("重试", "Try again"))
_MODELS = {
    "TTS_API_KEY": ("配音模型", "The narration model"),
    "MULTIMODAL_API_KEY": ("多模态模型", "The multimodal model"),
    "IMAGE_API_KEY": ("图片模型", "The image model"),
    "LLM_API_KEY": ("文本模型", "The text model"),
}


def _env_for(text: str, node_type: str | None = None) -> str:
    lowered = text.lower()
    # Drawn pages and character sheets are checked by the multimodal reviewer (MiMo by default).
    if "mimo" in lowered and node_type in {"comic_page_image", "character_design", "cover_generation"}:
        return "MULTIMODAL_API_KEY"
    if "tts" in lowered or "配音" in text or "texttospeech" in lowered:
        return "TTS_API_KEY"
    if "multimodal" in lowered or "多模态" in text or "审核不可用" in text:
        return "MULTIMODAL_API_KEY"
    if "image" in lowered or "图片" in text:
        return "IMAGE_API_KEY"
    return "LLM_API_KEY"


def _with_note(step: Text) -> Text:
    return (f"{step[0]}{_ENV_NOTE[0]}", f"{step[1]} {_ENV_NOTE[1]}")


def _status_code(text: str, http_status: int | None) -> int | None:
    if http_status:
        return int(http_status)
    match = re.search(
        r"\bHTTP (\d{3})\b|\b(\d{3}) (?:Unauthorized|Forbidden|Too Many Requests)|(?:returned|status(?: code)?)[: ]+(\d{3})\b",
        text,
        re.I,
    )
    if match:
        return int(match.group(1) or match.group(2) or match.group(3))
    return None


def explain_failure(
    message: str | None,
    *,
    node_type: str | None = None,
    category: str | None = None,
    http_status: int | None = None,
    task_type: str | None = None,
) -> Issue:
    """Map a raw failure to an ``Issue`` a person can act on."""
    raw = str(message or "").strip()
    # Provider clients tag their failures at the source (see provider_errors):
    # with a tag, which provider failed and how is known, not guessed.
    tagged = provider_errors.parse(raw)
    kind = tagged[1] if tagged else None
    tagged_env = provider_errors.ENV_KEY[tagged[0]] if tagged else None
    text = provider_errors.strip(raw)
    lowered = text.lower()
    retry = _RETRY if task_type and task_type != "picturebook_production_job" else _CONTINUE
    status = _status_code(text, http_status)
    clipped = _clip(text)
    who = _MODELS[tagged_env] if tagged_env else ("模型服务", "The model service")

    if "image_canvas_profile_missing" in text:
        return _issue(
            "image_canvas_missing",
            ("还没有设置图片尺寸", "The image size is not set"),
            (
                "漫画页需要按图片模型支持的精确 16:9 尺寸出图，目前没有设置。",
                "Comic pages are drawn at an exact 16:9 size your image model supports, and none is set.",
            ),
            [
                _with_note(
                    (
                        "在 .env 加一行 IMAGE_CANVAS_SIZE=2048x1152（16:9 尺寸）。",
                        "Add IMAGE_CANVAS_SIZE=2048x1152 to .env (a 16:9 size).",
                    )
                )
            ],
            settings_link=True,
        )
    if "unknown odyssey chapter" in lowered:
        return _issue(
            "known_bug_fixed",
            ("频道片头没能生成", "The channel intro could not be made"),
            (
                "片头步骤把这个故事当成了《奥德赛》的一章，没找到对应章节。这是程序问题，不是你的配置有误，新版本已修复。",
                "The intro step treated this story as a chapter of The Odyssey. This was a TaleToon bug, not your settings, and it is fixed.",
            ),
            [
                (
                    "在项目目录运行 git pull，然后重启 ./run-web.sh。",
                    "Run git pull in the project folder, then restart ./run-web.sh.",
                )
            ],
        )
    if "cannot transition node from" in lowered:
        return _issue(
            "known_bug_fixed",
            ("同一个步骤被执行了两次", "A step was run twice"),
            (
                "你在其他页面还在生成时点了继续（或审核裁决），旧版本因此同时开了两条执行线，同一步骤被执行了两次，"
                "任务就停了。这是程序问题，不是你的配置有误，新版本已修复。已完成的步骤都保留着。",
                "Continuing while other pages were still being drawn started a second run of the same job, so a step "
                "ran twice and the job stopped. This was a TaleToon bug, not your settings, and it is fixed. "
                "Finished steps are kept.",
            ),
            [
                (
                    "在项目目录运行 git pull，然后重启 ./run-web.sh。",
                    "Run git pull in the project folder, then restart ./run-web.sh.",
                ),
                (
                    "回到这一页点继续，中断的步骤会重新排队，已完成的不会重做。",
                    "Come back here and continue; interrupted steps are queued again and finished ones are not redone.",
                ),
            ],
        )
    if ("api_key" in lowered or "api key" in lowered or "密钥" in text) and (
        "未配置" in text or "缺少" in text or "missing" in lowered or "not set" in lowered
    ):
        env_name = _env_for(text)
        model = _MODELS[env_name]
        return _issue(
            "model_key_missing",
            (f"{model[0]}还没有配置密钥", f"{model[1]} has no API key"),
            (f"调用{model[0]}需要 API Key，但当前没有读到。", f"{model[1]} needs an API key and none was found."),
            [
                _with_note((f"在项目根目录的 .env 设置 {env_name}。", f"Set {env_name} in the project's .env.")),
                ("回到这里继续。", "Come back here and continue."),
            ],
            action=retry,
            settings_link=True,
        )
    if text.startswith("角色图片审核未通过") or "角色图片审核未通过" in text:
        reasons, panels = _review_reasons(text)
        where_zh = "、".join(f"第 {n} 格" for n in panels) or "某一格"
        where_en = ", ".join(f"panel {n}" for n in panels) or "a panel"
        return _issue(
            "character_review_rejected",
            ("画出来的角色和设定图不一致", "A drawn character does not match the character sheet"),
            (
                f"审核模型逐格对比了这一页和角色设定图，{where_zh}不一致：{'；'.join(reasons) or '没有给出具体原因'}。系统已经按审核意见自动重画过一次，仍未通过。",
                f"The reviewer compared each panel with the character sheets and {where_en} did not match: {'; '.join(reasons) or 'no reason given'}. "
                "It was already redrawn once with that feedback and still did not pass.",
            ),
            [
                (
                    "先看一眼下面这张图：如果你觉得没问题，点「这张可以，就用它」，不再花钱重画。",
                    "Look at the drawing below: if it looks right to you, choose “Use this page” and nothing is redrawn.",
                ),
                (
                    "确实画错了就点「重画这一页」（会再产生一次图片费用）。",
                    "If it really is wrong, choose “Redraw this page” (another image charge).",
                ),
                (
                    "如果同一个角色反复不一致，检查该角色的设定图是否清楚，或换一个图片模型。",
                    "If the same character keeps failing, check that its character sheet is clear, or try another image model.",
                ),
            ],
            action=(ACTION_CONTINUE, ("重画这一页", "Redraw this page")),
        )
    if "剧本已写好，等你确认" in text:
        return _issue(
            "script_review",
            ("剧本已写好，等你确认", "The script is ready for you"),
            (
                "下面是视频会读出的全部旁白、只看旁白能否看懂的检查结果，以及预计的图片数量和费用。确认后才开始画角色和漫画页（花钱的步骤）。",
                "Below is every line of narration the video will read, the narration-only comprehension check, and the "
                "estimated images and cost. Characters and comic pages (the paid steps) start only after you confirm.",
            ),
            [
                ("读一遍旁白，看故事是否讲清楚。", "Read the narration and check that the story makes sense."),
                (
                    "满意就点「确认，开始画图」；不满意就点「重新生成剧本」。",
                    "If you are happy, choose “Confirm and draw”; otherwise choose “Regenerate the script”.",
                ),
            ],
            action=(ACTION_NONE, ("", "")),
        )
    if kind == "truncated" or "被截断" in text or "llm_max_output_tokens" in lowered:
        return _issue(
            "model_output_truncated",
            ("模型的回答太长，被截断了", "The model's answer was cut off"),
            (
                "故事规划的内容超过了模型这次允许输出的长度，返回的结果不完整，所以没法用。",
                "The story plan was longer than the model was allowed to write, so the answer came back incomplete.",
            ),
            [
                (
                    "在 .env 里调大 LLM_MAX_OUTPUT_TOKENS（默认 16000），重启服务后点继续。",
                    "Raise LLM_MAX_OUTPUT_TOKENS in .env (default 16000), restart, then continue.",
                ),
                (
                    "如果调大后模型报 400，说明它不支持这么长的输出，换一个输出更长的模型。",
                    "If the model then returns 400, it cannot write that much; switch to a model with a longer output.",
                ),
            ],
        )
    if "story.logic_unclear" in text or "只听旁白讲不清关键情节" in text:
        return _issue(
            "story_logic_unclear",
            ("故事的关键情节没讲清楚", "The story's key reasoning is not explained"),
            (
                "系统只听这一集的旁白，回答不出关键问题（比如作弊是怎么被发现的）。自动改写过一次旁白，仍然不够清楚。",
                "Listening only to the narration, the checker could not answer the story's key question "
                "(for example, how the cheating was found out). The narration was rewritten once and is still unclear.",
            ),
            [
                (
                    "重新生成剧本和分镜，通常第二次就能讲清楚。",
                    "Regenerate the script and storyboard; it usually becomes clear on the second try.",
                ),
                (
                    "也可以在分镜里直接修改那几格的旁白，把线索和推理写出来。",
                    "Or edit the narration of those frames yourself so it states the clue and the reasoning.",
                ),
            ],
        )
    if "审核不可用" in text or ("multimodal" in lowered and "not configured" in lowered):
        return _issue(
            "multimodal_missing",
            ("多模态模型没有配置", "The multimodal model is not set up"),
            (
                "每一页漫画画好后都要用多模态模型核对角色是否一致，目前它不可用。",
                "Every drawn page is checked against the character sheets by the multimodal model, which is not available.",
            ),
            [
                _with_note(
                    (
                        "在 .env 设置 MULTIMODAL_ENABLED=true、MULTIMODAL_BASE_URL 和 MULTIMODAL_API_KEY。",
                        "Set MULTIMODAL_ENABLED=true, MULTIMODAL_BASE_URL and MULTIMODAL_API_KEY in .env.",
                    )
                )
            ],
            settings_link=True,
        )
    if (
        kind == "auth"
        or status in {401, 403}
        or "api key not valid" in lowered
        or "invalid api key" in lowered
        or "unauthorized" in lowered
        or "permission denied" in lowered
    ):
        env_name = tagged_env or _env_for(f"{node_type or ''} {text}", node_type)
        model = _MODELS[env_name]
        return _issue(
            "model_auth",
            (f"{model[0]}拒绝了请求", f"{model[1]} refused the request"),
            (
                f"{model[0]}的服务商返回了「无权限」：密钥可能填错、已失效，或没有开通对应接口。",
                f"{model[1]}'s provider said the key is not allowed: it may be wrong, expired, or the API is not enabled.",
            ),
            [
                _with_note(
                    (
                        f"检查 .env 里的 {env_name} 是否正确、对应 API 是否已启用。",
                        f"Check {env_name} in .env and that the API is enabled.",
                    )
                ),
                ("改好后继续。", "Then continue."),
            ],
            action=retry,
            settings_link=True,
        )
    if tagged and tagged[0] == "image" and kind == "request" and re.search(r"\bsizes?\b|divisible|尺寸", lowered):
        return _issue(
            "image_size_rejected",
            ("图片模型不接受这个尺寸", "The image model does not accept this size"),
            (
                f"GPT Image 2 及以后的模型会自动换成合规的尺寸；这个模型有自己的尺寸规则。服务商返回：{_clip(text)}",
                "Sizes are adjusted automatically for GPT Image 2 and later; this model has its own rules. "
                f"The provider said: {_clip(text)}",
            ),
            [
                _with_note(
                    (
                        "把 .env 的 IMAGE_CANVAS_SIZE 改成这个模型支持的 16:9 尺寸，或把 IMAGE_MODEL 换成 gpt-image-2.6-flare / gpt-image-2.6-sunburst。",
                        "Set IMAGE_CANVAS_SIZE in .env to a 16:9 size this model supports, or change IMAGE_MODEL to gpt-image-2.6-flare or gpt-image-2.6-sunburst.",
                    )
                ),
                ("改好后继续。", "Then continue."),
            ],
            action=retry,
            settings_link=True,
        )
    if kind == "quota":
        return _issue(
            "model_quota",
            (f"{who[0]}额度不足", f"{who[1]} is out of quota"),
            (
                "服务商说这个账户的余额或额度用完了。",
                "The provider says this account has run out of balance or quota.",
            ),
            [
                ("到服务商后台充值或换一个有额度的密钥。", "Top up at the provider, or use a key with quota."),
                ("然后回到这里继续。", "Then come back and continue."),
            ],
            action=retry,
            settings_link=True,
        )
    if (
        kind == "model"
        or "model_not_found" in lowered
        or "not available for this group" in lowered
        or "does not support image" in lowered
        or (status == 404 and "model" in lowered)
    ):
        env_name = (tagged_env or _env_for(f"{node_type or ''} {text}", node_type)).replace("API_KEY", "MODEL")
        model = _MODELS[env_name.replace("MODEL", "API_KEY")]
        no_image = "does not support image" in lowered
        return _issue(
            "model_unavailable_name",
            (f"{model[0]}的模型名不可用", f"{model[1]} name is not available"),
            (
                "服务商说这个模型不支持图片输入。"
                if no_image
                else "服务商说你的账号（或网关分组）不能使用这个模型名。",
                "The provider says this model does not accept images."
                if no_image
                else "The provider says your account (or gateway group) cannot use this model.",
            ),
            [
                _with_note(
                    (
                        f"在 .env 把 {env_name} 改成服务商后台列出的、你有权限使用的模型名"
                        + ("（需要能看图的模型）。" if "MULTIMODAL" in env_name else "。"),
                        f"Set {env_name} in .env to a model your provider lists for your account"
                        + (" (one that reads images)." if "MULTIMODAL" in env_name else "."),
                    )
                ),
                ("改好后继续。", "Then continue."),
            ],
            action=retry,
            settings_link=True,
        )
    if (
        kind == "rate_limit"
        or status == 429
        or "rate limit" in lowered
        or "quota" in lowered
        or "too many requests" in lowered
    ):
        return _issue(
            "model_rate_limit",
            (f"{who[0]}暂时限流", f"{who[1]} is rate-limiting"),
            ("请求太多或额度用完了，服务商暂时拒绝了请求。", "Too many requests, or the quota is used up."),
            [
                (
                    "等几分钟再继续；如果反复出现，检查账户额度。",
                    "Wait a few minutes and continue; if it keeps happening, check your quota.",
                )
            ],
            action=retry,
            temporary=True,
        )
    if kind == "timeout" or "timed out" in lowered or "timeout" in lowered or "超时" in text:
        return _issue(
            "model_timeout",
            (f"{who[0]}响应超时", f"{who[1]} did not answer in time"),
            (
                "模型服务在规定时间内没有返回结果，通常是服务繁忙或网络不稳定。",
                "The model service did not reply in time, usually because it was busy or the network was slow.",
            ),
            [
                (
                    "直接重试一般就能成功；反复出现请检查模型服务或网络。",
                    "Trying again usually works; if it keeps happening, check the service or network.",
                )
            ],
            action=retry,
            temporary=True,
        )
    if kind == "server" or (status and status >= 500) or "bad gateway" in lowered or "service unavailable" in lowered:
        return _issue(
            "model_unavailable",
            (f"{who[0]}暂时不可用", f"{who[1]} is down for now"),
            (
                "服务商那边出了问题（5xx 错误），不是你的配置导致的。",
                "The provider had an error (5xx). It is not caused by your settings.",
            ),
            [("稍后继续即可。", "Continue a little later.")],
            action=retry,
            temporary=True,
        )
    if (
        kind == "network"
        or "could not reach" in lowered
        or "connection" in lowered
        or "name or service not known" in lowered
    ):
        return _issue(
            "network",
            (f"连不上{who[0]}", f"Could not reach {who[1].lower()}"),
            (
                "网络请求没有到达服务商，可能是网络、代理或地址填错。",
                "The request did not reach the provider: check the network, proxy or address.",
            ),
            [
                (
                    "检查网络和 .env 里的服务地址（BASE_URL），然后继续。",
                    "Check the network and the BASE_URL values in .env, then continue.",
                )
            ],
            action=retry,
            settings_link=True,
        )
    if "ffmpeg" in lowered or "ffprobe" in lowered:
        return _issue(
            "ffmpeg_missing",
            ("本机缺少视频处理工具", "The video tool is missing"),
            ("合成视频需要 ffmpeg，但没有找到。", "Rendering video needs ffmpeg, which was not found."),
            [
                (
                    "安装 ffmpeg（macOS：brew install ffmpeg），然后继续。",
                    "Install ffmpeg (macOS: brew install ffmpeg), then continue.",
                )
            ],
        )
    if category == "quality" or "质检" in text or "quality" in lowered:
        return _issue(
            "quality_gate",
            ("质量检查没有通过", "A quality check did not pass"),
            (f"系统检查发现问题：{clipped}", f"The check reported: {clipped}"),
            [
                (
                    "继续时会重新生成没通过的部分；反复失败时可以调整创作设定。",
                    "Continuing regenerates what failed; if it keeps failing, adjust the setup.",
                )
            ],
        )
    return _issue(
        "unknown",
        ("这一步没能完成", "This step did not finish"),
        (f"系统返回：{clipped or '没有更多信息'}", f"The system said: {clipped or 'no details'}"),
        [
            (
                "先试一次继续；如果同样的错误再次出现，把技术详情发给维护者。",
                "Try once more; if the same error comes back, send the technical details to the maintainer.",
            )
        ],
        action=retry,
    )


def _review_reasons(text: str) -> tuple[list[str], list[int]]:
    """Reasons and panel numbers from '角色图片审核未通过：[...]'."""
    start = text.find("[")
    try:
        items = json.loads(text[start:]) if start >= 0 else []
    except ValueError:
        return [], []
    reasons, panels = [], []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict):
            if item.get("reason"):
                reasons.append(_clip(str(item["reason"]), 120))
            if isinstance(item.get("panel_no"), int):
                panels.append(item["panel_no"])
    return reasons, panels


def _clip(text: str, limit: int = 160) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


__all__ = [
    "ACTION_CONTINUE",
    "ACTION_NONE",
    "ACTION_RETRY",
    "Issue",
    "SETTINGS_URL",
    "explain_failure",
]
