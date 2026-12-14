"""One view model for a production, shared by every page that shows one.

A production is a graph of persisted nodes (page images, narration clips,
subtitles, renders, checks). Pages used to derive status from that graph
themselves, each a little differently, and showed raw node keys and errors.
This module answers the questions a person has, once, on the server:

- **state**: running / attention / paused / done / cancelled
- **headline**: what is happening now, in one sentence
- **stages**: seven steps a person recognises, each done / active /
  attention / waiting, with counts
- **issue**: the single root cause (nodes blocked only because something
  upstream failed are *waiting*, not failed), explained by ``issue_catalog``
- **pages**, **outputs**, **activity**: the work itself, the files, and a
  short human-readable feed built from the event log
- **actions**: which buttons make sense right now

The production page, the task center and the series page render this payload
as is; they hold no status logic of their own.
"""

from __future__ import annotations

from datetime import UTC, datetime
import re
from typing import Any

from taletoon.db.models import (
    PicturebookProductionNode,
    PicturebookProject,
    StoryLibraryItem,
    WorkbenchTask,
    WorkbenchTaskEvent,
)
from taletoon.workbench.issue_catalog import ACTION_NONE, explain_failure

PRODUCTION_TASK_TYPE = "picturebook_production_job"

# (key, Chinese label, English label, node types)
STAGES: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("plan", "故事规划", "Story plan", ("story_plan", "script_review", "localization_script", "localize_and_deliver")),
    ("characters", "角色设定", "Characters", ("character_design",)),
    ("cover", "封面", "Cover", ("cover_generation",)),
    ("pages", "漫画页", "Comic pages", ("comic_page_image",)),
    ("narration", "配音", "Narration", ("tts_segment",)),
    ("intro", "片头与字幕", "Intro & subtitles", ("channel_intro", "subtitle_timeline")),
    ("video", "合成与质检", "Video & checks", ("video_compose", "quality_check")),
)
_STAGE_OF = {node_type: key for key, _zh, _en, types in STAGES for node_type in types}
_STAGE_LABEL = {key: zh for key, zh, _en, _types in STAGES}
_STAGE_LABEL_EN = {key: en for key, _zh, en, _types in STAGES}
_DOING = {
    "plan": ("正在规划故事", "Planning the story"),
    "characters": ("正在生成角色设定图", "Designing the characters"),
    "cover": ("正在生成封面", "Making the cover"),
    "pages": ("正在绘制漫画页", "Drawing comic pages"),
    "narration": ("正在录制配音", "Recording narration"),
    "intro": ("正在生成片头与字幕", "Making the intro and subtitles"),
    "video": ("正在合成视频并检查质量", "Rendering and checking the videos"),
}
_FAILED = {"retryable_failed", "blocked"}
_RUNNING_TASK = {"queued", "running", "accepted", "submitting"}


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _is_dependency_block(node: PicturebookProductionNode) -> bool:
    reason = str(node.blocked_reason or "")
    return reason.startswith("依赖节点") or "因依赖失败" in reason


def _is_root_failure(node: PicturebookProductionNode) -> bool:
    return node.status in _FAILED and not _is_dependency_block(node)


_IDLE_GAP_SECONDS = 600


def task_elapsed_seconds(task: WorkbenchTask, now: datetime | None = None, *, session=None) -> int:
    """How long the task has actually been working.

    ``started_at`` restarts on every resume, and a paused task sits idle for
    hours, so neither wall-clock span is honest. With a session, the event log
    is summed instead: gaps longer than ten minutes count as idle.
    """
    if session is not None:
        stamps = [
            _aware(row[0])
            for row in session.query(WorkbenchTaskEvent.timestamp)
            .filter(WorkbenchTaskEvent.task_id == task.task_id)
            .order_by(WorkbenchTaskEvent.timestamp)
            .all()
        ]
        if task.status in _RUNNING_TASK:
            stamps.append(now or datetime.now(UTC))
        if len(stamps) >= 2:
            return int(
                sum(
                    min((later - earlier).total_seconds(), _IDLE_GAP_SECONDS)
                    for earlier, later in zip(stamps, stamps[1:], strict=False)
                )
            )
    start = _aware(task.started_at) or _aware(task.submitted_at)
    if start is None:
        return 0
    if task.finished_at is not None:
        end = _aware(task.finished_at)
    elif task.status in _RUNNING_TASK:
        end = now or datetime.now(UTC)
    else:
        end = _aware(task.updated_at) or now or datetime.now(UTC)
    return max(0, int((end - start).total_seconds()))


def _stage_rows(nodes: list[PicturebookProductionNode], *, task_running: bool) -> list[dict[str, Any]]:
    rows = []
    for key, zh, en, types in STAGES:
        members = [node for node in nodes if node.node_type in types]
        if not members:
            continue
        done = sum(1 for node in members if node.status == "succeeded")
        total = len(members)
        if done == total:
            status = "done"
        elif any(_is_root_failure(node) for node in members):
            status = "attention"
        elif any(node.status == "running" for node in members) or (task_running and 0 < done < total):
            status = "active"
        else:
            status = "waiting"
        rows.append({"key": key, "label": zh, "label_en": en, "status": status, "done": done, "total": total})
    return rows


def _root_issue(task: WorkbenchTask, nodes: list[PicturebookProductionNode]) -> dict[str, Any] | None:
    failure = dict((task.error_payload or {}).get("failure") or {})
    root_nodes = [node for node in nodes if _is_root_failure(node)]
    node = next((item for item in root_nodes if item.node_key == failure.get("node_key")), None)
    if node is None and root_nodes:
        node = root_nodes[0]
    if not failure and node is None:
        # The job itself stopped on an error no step owns: show that error
        # rather than a bare "stopped at a step".
        payload = dict(task.error_payload or {})
        detail = str(payload.get("detail") or payload.get("response_summary") or task.error_message or "")
        if task.status != "failed" or not detail:
            return None
        failure = {"message": detail, "category": payload.get("category")}
    message = str(
        failure.get("message") or (node.blocked_reason if node is not None else "") or task.error_message or ""
    )
    node_type = str(failure.get("node_type") or (node.node_type if node is not None else "") or "")
    issue = explain_failure(
        message,
        node_type=node_type,
        category=failure.get("category"),
        http_status=failure.get("http_status"),
        task_type=task.task_type,
    ).to_dict()
    stage = _STAGE_OF.get(node_type)
    waiting_keys = [
        key
        for key, *_rest in STAGES
        if key != stage and any(_is_dependency_block(item) and _STAGE_OF.get(item.node_type) == key for item in nodes)
    ]
    issue.update(
        {
            "stage": stage,
            "stage_label": _STAGE_LABEL.get(stage or "", ""),
            "stage_label_en": _STAGE_LABEL_EN.get(stage or "", ""),
            "failed_steps": len(root_nodes) or 1,
            "waiting_stages": [_STAGE_LABEL[key] for key in waiting_keys],
            "waiting_stages_en": [_STAGE_LABEL_EN[key] for key in waiting_keys],
            "technical": {
                "task_id": task.task_id,
                "step": str(failure.get("node_key") or (node.node_key if node is not None else "")),
                "error": message,
                "category": failure.get("category"),
                "attempt": failure.get("attempt") or (node.attempt_no if node is not None else None),
                "max_attempts": failure.get("max_attempts") or (node.max_attempts if node is not None else None),
                "http_status": failure.get("http_status"),
            },
        }
    )
    return issue


def _state(task: WorkbenchTask, issue: dict[str, Any] | None) -> str:
    if task.status == "succeeded":
        return "done"
    if task.status == "cancelled":
        return "cancelled"
    if task.status in _RUNNING_TASK:
        return "running"
    if task.status == "failed" or issue is not None:
        return "attention"
    return "paused"


def _headline(state: str, stages: list[dict[str, Any]], issue: dict[str, Any] | None) -> dict[str, str]:
    def line(title: tuple[str, str], subtitle: tuple[str, str]) -> dict[str, str]:
        return {"title": title[0], "title_en": title[1], "subtitle": subtitle[0], "subtitle_en": subtitle[1]}

    if state == "done":
        return line(
            ("双语视频已就绪", "Both videos are ready"),
            (
                "英文版和中文版视频及字幕均已通过质量检查。",
                "The English and Chinese videos and subtitles passed every check.",
            ),
        )
    if state == "cancelled":
        return line(
            ("制作已取消", "Production cancelled"),
            (
                "已完成的步骤保留在项目里，可以重新开始一次制作。",
                "Finished steps stay with the project; you can start a new production.",
            ),
        )
    if state == "attention":
        issue = issue or {}
        return line(
            (
                f"停在了{issue.get('stage_label') or '一个步骤'}",
                f"Stopped at {(issue.get('stage_label_en') or 'a step').lower()}",
            ),
            (
                "有步骤没能完成，后面的步骤在等待；已完成的都保留着。",
                "A step did not finish. Everything after it is waiting, and nothing finished is lost.",
            ),
        )
    if state == "paused":
        return line(
            ("已暂停", "Paused"),
            (
                "点「继续」从暂停处接着做，已完成的步骤不会重做。",
                "Continue picks up where it paused; finished steps are not redone.",
            ),
        )
    active = [row for row in stages if row["status"] == "active"]
    leave = ("可以离开此页，完成后在任务中心可以看到。", "You can leave this page; the task center keeps track.")
    if not active:
        return line(("正在准备下一步", "Getting the next step ready"), leave)
    first = active[0]
    zh, en = _DOING[first["key"]]
    if first["key"] == "pages":
        page = min(first["done"] + 1, first["total"])
        zh, en = f"{zh} · 第 {page}/{first['total']} 页", f"{en} · page {page} of {first['total']}"
    elif first["total"] > 1:
        zh, en = f"{zh} · {first['done']}/{first['total']}", f"{en} · {first['done']}/{first['total']}"
    others = active[1:]
    also = (
        (
            "同时进行：" + "、".join(_STAGE_LABEL[row["key"]] for row in others) + "。",
            "Also running: " + ", ".join(_STAGE_LABEL_EN[row["key"]].lower() for row in others) + ". ",
        )
        if others
        else ("", "")
    )
    return line((zh, en), (also[0] + leave[0], also[1] + leave[1]))


def _progress(stages: list[dict[str, Any]], state: str) -> int:
    if state == "done":
        return 100
    if not stages:
        return 0
    return int(round(100 * sum(row["done"] / row["total"] for row in stages) / len(stages)))


def _asset_url(asset_ids: list[str] | None) -> str | None:
    for asset_id in asset_ids or []:
        if asset_id:
            return f"/picturebooks/assets/{asset_id}/file"
    return None


def _pages(nodes: list[PicturebookProductionNode]) -> list[dict[str, Any]]:
    rows = []
    for number, node in enumerate(
        sorted((n for n in nodes if n.node_type == "comic_page_image"), key=lambda n: n.id), 1
    ):
        status = (
            "done"
            if node.status == "succeeded"
            else "attention"
            if _is_root_failure(node)
            else "active"
            if node.status == "running"
            else "waiting"
        )
        rows.append({"number": number, "status": status, "image_url": _asset_url(node.artifact_ids_json)})
    return rows


def _language(node_key: str) -> str | None:
    tail = node_key.rsplit(":", 1)[-1]
    return tail if tail in {"en", "zh"} else None


def _outputs(nodes: list[PicturebookProductionNode]) -> list[dict[str, Any]]:
    rows = []
    for language, name, name_en in (("en", "英文版视频", "English video"), ("zh", "中文版视频", "Chinese video")):
        videos = [n for n in nodes if n.node_type == "video_compose" and _language(n.node_key) == language]
        if not videos:
            continue
        subtitles = [n for n in nodes if n.node_type == "subtitle_timeline" and _language(n.node_key) == language]
        checks = [n for n in nodes if n.node_type == "quality_check" and _language(n.node_key) == language]
        ready = all(n.status == "succeeded" for n in videos + checks)
        rows.append(
            {
                "language": language,
                "name": name,
                "name_en": name_en,
                "ready": ready,
                "video_url": _asset_url(videos[0].artifact_ids_json) if ready else None,
                "subtitle_url": _asset_url(subtitles[0].artifact_ids_json) if ready and subtitles else None,
            }
        )
    return rows


_NODE_EVENT = re.compile(
    r"^(?:开始执行 (?P<started>\S+)|已完成 (?P<done>\S+)|(?P<failed>\S+) 执行失败[：:](?P<why>.*))$"
)
_PLAIN_EVENTS = {
    "生产任务已恢复": ("继续制作", "Continued"),
    "已开启新的失败节点执行批次": ("从失败的步骤重新开始", "Restarted the failed steps"),
    "生产任务已暂停": ("已暂停", "Paused"),
}


def _activity(events: list[WorkbenchTaskEvent], limit: int = 8) -> list[dict[str, Any]]:
    """Newest-first milestones; repeated successes of one stage collapse into a count."""
    rows: list[dict[str, Any]] = []
    for event in events:  # oldest first
        details = dict(event.details or {})
        match = _NODE_EVENT.match(event.message or "")
        if match:
            node_type = str(details.get("node_type") or "")
            label = _STAGE_LABEL.get(_STAGE_OF.get(node_type, ""), "")
            if not label:
                continue
            label_en = _STAGE_LABEL_EN[_STAGE_OF[node_type]]
            if match.group("done"):
                kind, text, text_en = "done", f"{label}完成", f"{label_en} done"
            elif match.group("failed"):
                issue = explain_failure(match.group("why"), node_type=node_type)
                if issue.code == "script_review":
                    kind, text, text_en = "decision", issue.title, issue.title_en
                else:
                    kind, text, text_en = (
                        "failed",
                        f"{label}失败：{issue.title}",
                        f"{label_en} failed: {issue.title_en}",
                    )
            else:
                continue  # starts are implied by the headline
            last = rows[-1] if rows else None
            if last and last["kind"] == kind == "done" and last["label"] == label:
                last["count"] += 1
                last["time"] = _iso(event.timestamp)
                last["text"] = f"{label}完成 · {last['count']} 项"
                last["text_en"] = f"{label_en} done · {last['count']}"
                continue
            rows.append(
                {
                    "time": _iso(event.timestamp),
                    "kind": kind,
                    "label": label,
                    "count": 1,
                    "text": text,
                    "text_en": text_en,
                }
            )
        elif event.message in _PLAIN_EVENTS:
            zh, en = _PLAIN_EVENTS[event.message]
            rows.append(
                {"time": _iso(event.timestamp), "kind": "info", "label": "", "count": 1, "text": zh, "text_en": en}
            )
    return [{key: row[key] for key in ("time", "kind", "text", "text_en")} for row in reversed(rows[-limit:])]


def _story(session, task: WorkbenchTask) -> dict[str, Any]:
    payload = dict(task.input_payload or {})
    project = None
    if payload.get("project_id"):
        project = session.query(PicturebookProject).filter_by(project_id=str(payload["project_id"])).one_or_none()
    brief = dict(getattr(project, "story_brief", None) or {})
    title_zh = str(brief.get("source_title_zh") or getattr(project, "title", "") or "").replace("童话漫画-", "", 1)
    title_en = str(brief.get("source_title_en") or "")
    source_id = str(payload.get("source_id") or brief.get("source_id") or "")
    if source_id and not (title_zh and title_en):
        item = session.query(StoryLibraryItem).filter_by(story_id=source_id).one_or_none()
        if item is not None:
            title_zh, title_en = title_zh or item.title_zh, title_en or item.title_en or ""
    return {
        "project_id": payload.get("project_id"),
        "source_id": source_id,
        "title_zh": title_zh or "童话漫画",
        "title_en": title_en,
    }


def _setup(task: WorkbenchTask) -> list[dict[str, str]]:
    snapshot = dict((task.input_payload or {}).get("settings_snapshot") or {})
    rows = [{"label": "画幅", "label_en": "Format", "value": "16:9 · English + 中文"}]
    for key, zh, en in (("english_voice", "英文配音", "English voice"), ("chinese_voice", "中文配音", "Chinese voice")):
        voice = dict(snapshot.get(key) or {})
        if voice.get("voice"):
            rows.append({"label": zh, "label_en": en, "value": f"{voice['voice']} · {voice.get('speed', 1)}×"})
    if snapshot.get("pacing"):
        rows.append({"label": "节奏", "label_en": "Pacing", "value": str(snapshot["pacing"])})
    return rows


def rejected_page_node(task: WorkbenchTask, nodes: list[PicturebookProductionNode]):
    """(node, decision) for the page whose rejected drawing is waiting on a person, if any."""
    from taletoon.picturebook.page_review_decisions import load_decision

    project_id = str((task.input_payload or {}).get("project_id") or "")
    if not project_id:
        return None, None
    for node in nodes:
        if node.node_type == "comic_page_image" and _is_root_failure(node):
            decision = load_decision(project_id, node.idempotency_key)
            if decision is not None:
                return node, decision
    return None, None


def _review_decision(task: WorkbenchTask, nodes: list[PicturebookProductionNode]) -> dict[str, Any] | None:
    node, decision = rejected_page_node(task, nodes)
    if node is None:
        return None
    return {
        "node_id": node.id,
        "image_url": f"/picturebooks/productions/{task.task_id}/pages/{node.id}/rejected-image",
        "accepted": bool(decision.get("accepted")),
    }


def _cost(session, task: WorkbenchTask) -> dict[str, Any]:
    """Expected spend for the plan, spend so far, and how much of it was redraws or retries."""
    from taletoon import usage
    from taletoon.picturebook.cost import actual_cost, prices
    from taletoon.picturebook.script_review import build_script_review

    review = build_script_review(session, str((task.input_payload or {}).get("project_id") or ""))
    estimate = review["estimate"] if review else None
    used = usage.totals(session, task.task_id)
    extra_images = max(0, int(used.get("images", 0)) - int(estimate["images"])) if estimate else 0
    return {
        "estimate": estimate,
        "actual": {
            "images": int(used.get("images", 0)),
            "tts_chars": int(used.get("tts_chars", 0)),
            "reviews": int(used.get("reviews", 0)),
            "text_tokens": int(used.get("text_tokens", 0)),
            "extra_images": extra_images,
            "cost": actual_cost(used),
        },
        "currency": prices().currency,
        "priced": prices().any,
    }


def build_production_view(session, task_id: str, *, now: datetime | None = None, detail: bool = True) -> dict[str, Any]:
    """The production page's whole payload. ``detail=False`` skips pages, outputs and activity."""
    task = session.query(WorkbenchTask).filter_by(task_id=task_id).one_or_none()
    if task is None or task.task_type != PRODUCTION_TASK_TYPE:
        raise LookupError("制作任务不存在")
    nodes = (
        session.query(PicturebookProductionNode)
        .filter_by(parent_task_id=task_id)
        .order_by(PicturebookProductionNode.id)
        .all()
    )
    issue = _root_issue(task, nodes) if task.status not in {"succeeded", "cancelled"} else None
    if issue and issue.get("code") == "character_review_rejected":
        issue["review_decision"] = _review_decision(task, nodes)
    if issue and issue.get("code") == "script_review":
        from taletoon.picturebook.script_review import build_script_review

        issue["script_review"] = build_script_review(session, str((task.input_payload or {}).get("project_id") or ""))
    state = _state(task, issue)
    stages = _stage_rows(nodes, task_running=state == "running")
    view: dict[str, Any] = {
        "task_id": task.task_id,
        "kind": "production",
        "kind_label": "童话漫画制作",
        "kind_label_en": "Comic production",
        "story": _story(session, task),
        "state": state,
        "headline": _headline(state, stages, issue)
        if not (issue and issue.get("code") == "script_review")
        else {
            "title": "剧本已写好，等你确认",
            "title_en": "The script is ready for you",
            "subtitle": "读一遍旁白，确认后才开始画图。",
            "subtitle_en": "Read the narration; drawing starts once you confirm.",
        },
        "progress": _progress(stages, state),
        "stages": stages,
        "issue": issue,
        "times": {
            "submitted_at": _iso(task.submitted_at),
            "started_at": _iso(task.started_at),
            "updated_at": _iso(task.updated_at),
            "finished_at": _iso(task.finished_at),
            "elapsed_seconds": task_elapsed_seconds(task, now, session=session),
        },
        "actions": {
            "pause": state == "running",
            "continue": state in {"attention", "paused"} and (issue or {}).get("action") != ACTION_NONE,
            "cancel": state in {"running", "attention", "paused"},
        },
        "url": f"/picturebooks/productions/{task.task_id}/view",
    }
    if detail:
        events = (
            session.query(WorkbenchTaskEvent)
            .filter_by(task_id=task_id)
            .order_by(WorkbenchTaskEvent.id.desc())
            .limit(400)
            .all()
        )
        view.update(
            {
                "cost": _cost(session, task),
                "pages": _pages(nodes),
                "outputs": _outputs(nodes),
                "activity": _activity(list(reversed(events))),
                "setup": _setup(task),
            }
        )
    return view


__all__ = ["PRODUCTION_TASK_TYPE", "STAGES", "build_production_view", "task_elapsed_seconds"]
