"""Global active-task drawer, opened from the page header's Tasks button.

The drawer is purely presentational: the shared state machine in
``ui/scripts.py`` owns the polling and writes status/stage into the
``[data-task-*]`` hooks below, and the header button toggles it open. It
replaces the permanent right-hand rail of the earlier layout.

The task-center page renders its own larger observation layer and hides the
drawer (``task_drawer=False`` on ``render_app_shell``).
"""

from html import escape

from taletoon.api.ui.labels import TASK_STATUS_LABELS, TASK_TYPE_LABELS, stage_label


def _status_class(status: str) -> str:
    return {
        "running": "running",
        "accepted": "running",
        "submitting": "running",
        "succeeded": "succeeded",
        "failed": "failed",
        "paused": "paused",
        "stale": "stale",
    }.get(status, "")


def render_task_drawer(payload: dict | None = None) -> str:
    payload = payload or {}
    task = payload.get("latest_task") or payload.get("latest_job_run") or {}
    raw_type = str(task.get("task_type") or "")
    raw_status = str(task.get("status") or "")
    task_type = escape(TASK_TYPE_LABELS.get(raw_type, raw_type) or "暂无任务")
    status = escape(TASK_STATUS_LABELS.get(raw_status, raw_status) or "空闲")
    stage = escape(stage_label(task.get("stage") or task.get("current_stage")))
    return (
        '<aside class="task-drawer" id="task-drawer" data-task-drawer aria-label="任务">'
        '<header class="task-drawer-head"><h2>最近任务</h2>'
        '<button type="button" class="btn ghost sm" data-task-close>关闭</button></header>'
        '<div class="task-drawer-body">'
        '<div class="row"><p class="task-name" data-task-title>' + task_type + "</p>"
        f'<span class="status-chip {_status_class(raw_status)}" data-task-status>{status}</span></div>'
        f'<p class="task-meta">阶段：<span data-task-stage>{stage}</span></p>'
        '<a class="btn sm" href="/tasks/view">查看全部任务</a>'
        "</div>"
        "<div data-toast hidden></div>"
        "</aside>"
    )
