"""Reusable card renderers: metric cards, empty states, chips."""

from html import escape


def render_metric_card(label: str, value: str | int) -> str:
    return (
        '<article class="panel"><p class="muted">'
        f"{escape(label)}</p>"
        f'<h2 style="margin:6px 0 0">{escape(str(value))}</h2></article>'
    )


def render_empty_state(title: str, body: str, action_html: str = "") -> str:
    return (
        '<section class="empty-state">'
        f"<h2>{escape(title)}</h2>"
        f'<p class="muted">{escape(body)}</p>'
        f"{action_html}"
        "</section>"
    )
