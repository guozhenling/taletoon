"""Reusable card renderers: metric cards, empty states, chips."""

from html import escape


def render_metric_card(label: str, value: str | int) -> str:
    return (
        '<article class="panel metric-card"><p class="metric-label">'
        f"{escape(label)}</p>"
        f'<p class="metric-value">{escape(str(value))}</p></article>'
    )


def render_empty_state(title: str, body: str, action_html: str = "") -> str:
    return (
        '<section class="empty-state">'
        f"<h2>{escape(title)}</h2>"
        f'<p class="muted">{escape(body)}</p>'
        f"{action_html}"
        "</section>"
    )
