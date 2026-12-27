"""The English UI must cover every static Chinese string on every page.

Pages are authored in Chinese and translated in the browser (see
``taletoon.api.ui.i18n``). This test renders each page, collects the text
nodes and translatable attributes a browser would see, and runs them
through the same matching rules as the browser translator.
"""

from html.parser import HTMLParser
import re

from fastapi.testclient import TestClient
import pytest

from taletoon.api.main import app
from taletoon.api.ui.i18n import has_cjk, translate
from taletoon.api.ui.labels import STAGE_LABELS, TASK_STATUS_LABELS, TASK_TYPE_LABELS

PAGES = [
    "/picturebooks/fairy-tale-comic/view",
    "/story-library/view",
    "/images/generate/view",
    "/settings/models/view",
    "/tasks/view",
    "/picturebooks/productions/demo/view",
]

_SKIP_TAGS = {"script", "style", "pre", "code", "textarea", "noscript"}
_ATTRS = {"placeholder", "title", "aria-label", "label"}


class _Collector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, bool]] = []
        self.texts: list[str] = []

    def _skipping(self) -> bool:
        return any(tag in _SKIP_TAGS or skip for tag, skip in self.stack)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        skip = "data-i18n-skip" in attrs
        if tag == "textarea" and not (self._skipping() or skip):  # its placeholder is translated, its text is not
            self.texts.extend(v for k, v in attrs.items() if k in _ATTRS and v and has_cjk(v))
        if tag not in {"br", "img", "input", "meta", "link", "hr", "source"}:
            self.stack.append((tag, skip))
        if not (self._skipping() or skip):
            self.texts.extend(v for k, v in attrs.items() if k in _ATTRS and v and has_cjk(v))

    def handle_startendtag(self, tag, attrs):
        attrs = dict(attrs)
        if not self._skipping() and "data-i18n-skip" not in attrs:
            self.texts.extend(v for k, v in attrs.items() if k in _ATTRS and v and has_cjk(v))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        if not self._skipping() and has_cjk(data):
            self.texts.append(data)


def _untranslated(html: str) -> list[str]:
    collector = _Collector()
    collector.feed(html)
    return sorted({t.strip() for t in collector.texts if translate(t) is None})


@pytest.mark.parametrize("path", PAGES)
def test_every_static_string_has_an_english_translation(path):
    client = TestClient(app)
    response = client.get(path)
    assert response.status_code == 200
    assert _untranslated(response.text) == []


def test_status_stage_and_type_labels_are_translated():
    labels = {**TASK_STATUS_LABELS, **TASK_TYPE_LABELS, **STAGE_LABELS}
    missing = sorted({v for v in labels.values() if translate(v) is None})
    assert missing == []


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("故事库", "Story library"),
        ("  状态：", "  Status: "),
        ("第 3 章 · 独眼巨人", "Chapter 3 · The Cyclops"),
        ("第 2 / 5 页，共 40 条", "Page 2 of 5, 40 total"),
        ("12 分钟前", "12 min ago"),
        ("风险：medium", "Risk: medium"),
        ("一个不在词典里的故事标题", None),
    ],
)
def test_translate_matching_rules(source, expected):
    assert translate(source) == expected


def test_shell_defaults_to_english_with_language_switch():
    html = TestClient(app).get("/tasks/view").text
    assert '<html lang="en" data-lang="en">' in html
    assert 'data-lang-choice="en"' in html
    assert 'data-lang-choice="zh"' in html
    assert "TaleToon" in html
    assert "内容情报工作台" not in html


def test_task_status_hook_is_only_the_drawer_chip():
    """Regression: the shell once mirrored the task status onto <body> as
    data-task-status, so the state machine's setText("[data-task-status]")
    matched <body> on the next poll and replaced the whole page with "执行中"."""
    from taletoon.api.ui.scripts import WORKBENCH_JS

    assert "dataset.taskStatus" not in WORKBENCH_JS
    html = TestClient(app).get("/story-library/view").text
    hooks = re.findall(r"<(\w+)[^>]*\sdata-task-status[\s>]", html)
    assert hooks == ["span"]
