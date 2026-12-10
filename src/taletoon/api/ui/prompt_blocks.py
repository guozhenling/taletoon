"""Copyable prompt blocks for video asset packages.

Each block is a labelled ``<pre>`` with a copy button whose text lives in a
``data-copy-text`` attribute — the shared JS binds ``[data-copy-text]`` to
``copyText``. ``copyable=False`` renders the block without a button (used for
read-only negative-prompt reminders that still want a copy affordance most of
the time).
"""

from html import escape


def render_prompt_block(title: str, body: str, *, copyable: bool = True) -> str:
    button = (
        '<button class="btn ghost" type="button" data-copy-text="'
        + escape(body)
        + '" onclick="copyText(this.dataset.copyText, this)">复制</button>'
        if copyable
        else ""
    )
    return f'<section class="panel prompt-block"><h2>{escape(title)}</h2><pre>{escape(body)}</pre>{button}</section>'
