"""Task center page: ``/tasks/view``.

The full observation layer: recent tasks, the status card, production
progress, results and the event log. The shared state machine in
``ui/scripts.py`` writes into the ``[data-task-status-card]`` /
``[data-event-log]`` / ``[data-result-box]`` hooks here exactly as it does
into the header drawer on other pages, so the drawer is suppressed on this
page (``task_drawer=False``).

Raw node identifiers stay available, folded behind a disclosure, but the
default view speaks in stages and counts.
"""

from taletoon.api.ui.layout import render_app_shell


def _recent_tasks() -> str:
    return (
        '<section class="panel" style="padding:0" data-recent-tasks>'
        '<header style="display:flex;justify-content:space-between;align-items:center;gap:12px;padding:16px 24px;border-bottom:1px solid var(--border)">'
        '<h2 style="margin:0">最近任务</h2>'
        '<button type="button" class="btn sm" data-recent-refresh>刷新</button></header>'
        '<div class="table-wrap"><table class="data-table"><thead><tr>'
        '<th>任务名称</th><th>阶段</th><th>状态</th><th>提交时间</th><th class="num">耗时</th>'
        "</tr></thead><tbody data-recent-rows>"
        '<tr><td colspan="5" class="hint">正在读取任务…</td></tr>'
        "</tbody></table></div></section>"
    )


def _observation_layer() -> str:
    return (
        '<section class="grid-2">'
        '<section class="panel" data-task-status-card><h2>任务状态</h2>'
        '<div class="status-grid">'
        '<div class="status-item"><span class="k">类型</span><span class="v" data-k="task_type">—</span></div>'
        '<div class="status-item"><span class="k">状态</span><span class="v" data-k="status">空闲</span></div>'
        '<div class="status-item"><span class="k">阶段</span><span class="v" data-k="stage">—</span></div>'
        '<div class="status-item"><span class="k">最近更新</span><span class="v" data-k="updated_at">—</span></div>'
        '<div class="status-item"><span class="k">进度</span><span class="v" data-k="progress_message">提交任务后状态会出现在这里。</span></div>'
        '<div class="status-item"><span class="k">警告</span><span class="v" data-k="warnings">0</span></div>'
        "</div></section>"
        '<section class="panel"><h2>结果与产物</h2><div class="result-box" data-result-box>'
        '<p class="hint">任务完成后，报告路径和入库摘要会显示在这里；失败时给出可操作的下一步建议。</p>'
        "</div></section>"
        "</section>"
        '<section class="panel" data-production-hierarchy><h2>童话漫画生产节点</h2>'
        '<p class="hint">父任务、页面图片、片段配音、字幕时间轴、合成和质量检查会按依赖关系显示。</p>'
        "<div data-production-node-summary>提交童话漫画生产任务后显示节点进度、失败目标和重试入口。</div>"
        "</section>"
        '<section class="panel"><details data-event-log-details><summary>实时事件日志</summary>'
        '<div class="event-log" data-event-log style="margin-top:12px"><div class="empty">还没有事件。提交任务后执行过程会实时显示。</div></div>'
        "</details></section>"
    )


def render_task_center_page(payload: dict) -> str:
    body = _recent_tasks() + _observation_layer()
    return render_app_shell(
        active="tasks",
        title="任务中心",
        subtitle="追踪运行中、已完成和失败的后台任务。",
        body_html=body,
        payload=payload,
        task_drawer=False,
    )
