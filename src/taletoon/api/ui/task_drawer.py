"""Global active-task drawer rendered on every page.

The drawer is purely presentational: the shared state machine in
``ui/scripts.py`` owns the polling and writes status/stage/events into any
``[data-task-drawer]`` / ``[data-event-log]`` / ``[data-result-box]`` element
it finds. This keeps the drawer in sync with whatever page the user is on.

The drawer is hidden on the task-center page (which renders its own larger
observation layer) — controlled by the ``task_drawer`` flag on
``render_app_shell``.
"""

from html import escape


def render_task_drawer(payload: dict | None = None) -> str:
    payload = payload or {}
    task = payload.get("latest_task") or payload.get("latest_job_run") or {}
    task_type = escape(str(task.get("task_type") or "暂无任务"))
    status = escape(str(task.get("status") or "-"))
    stage = escape(str(task.get("stage") or task.get("current_stage") or "-"))
    return (
        '<aside class="task-drawer" data-task-drawer>'
        "<h2>任务中心</h2>"
        '<p class="muted">全局任务状态在这里持续更新。</p>'
        '<div class="panel">'
        f"<p><strong data-task-title>{task_type}</strong></p>"
        '<p>状态：<span class="status-chip" data-task-status>' + status + "</span></p>"
        f"<p>阶段：<span data-task-stage>{stage}</span></p>"
        '<a class="btn ghost" href="/tasks/view">查看全部任务</a>'
        "</div>"
        "<div data-toast hidden></div>"
        "</aside>"
    )
