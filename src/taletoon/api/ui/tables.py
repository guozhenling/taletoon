"""Reusable data-table + chip renderers.

``render_data_table`` is the shared layout for any list-of-rows panel
(accounts, content inventory, reports). The ``attrs`` are emitted on both
the empty-state and the populated table so a test / JS hook can find the
container either way.
"""

from html import escape


def render_data_table(
    *,
    columns: list[tuple[str, str]],
    rows: list[dict],
    empty_title: str,
    empty_body: str,
    attrs: str = "",
) -> str:
    if not rows:
        return (
            f'<section class="empty-state" {attrs}><h2>{escape(empty_title)}</h2>'
            f'<p class="muted">{escape(empty_body)}</p></section>'
        )
    header = "".join(f"<th>{escape(label)}</th>" for _, label in columns)
    body_rows: list[str] = []
    for row in rows:
        cells = "".join(
            f"<td>{escape(str(row.get(key, ''))) if not _looks_html(str(row.get(key, ''))) else row.get(key, '')}</td>"
            for key, _ in columns
        )
        body_rows.append(f"<tr>{cells}</tr>")
    return (
        f'<table class="data-table" {attrs}><thead><tr>{header}</tr></thead><tbody>{"".join(body_rows)}</tbody></table>'
    )


def render_chips(labels: list[str]) -> str:
    return "".join(f'<span class="status-chip">{escape(label)}</span> ' for label in labels)


def _looks_html(s: str) -> bool:
    """Allow callers to pass pre-rendered HTML (e.g. an <a> link) for a cell.

    A cell value starting with ``<`` is treated as already-safe HTML and
    emitted verbatim; everything else is escaped. Callers are responsible for
    escaping any user data inside such pre-rendered HTML.
    """
    return s.startswith("<")
