from html import escape


def render_empty_state(title: str, body: str, actions: list[tuple[str, str]] | None = None) -> str:
    links = "".join(
        f'<a class="btn ghost" href="{escape(href)}">{escape(label)}</a>' for label, href in (actions or [])
    )
    return (
        '<div class="empty-state">'
        f"<h3>{escape(title)}</h3>"
        f'<p class="muted">{escape(body)}</p>'
        f'<div class="submit-row">{links}</div>'
        "</div>"
    )
