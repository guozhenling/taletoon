"""Cut single stories out of public-domain collections, and lint source text.

A collection snapshot (a Project Gutenberg book) holds many stories, of which
the seed manifest picks a subset. A story must end where the *book's* next
story begins, not where the next *selected* story begins. Ending at the next
selected story made each excerpt swallow every unselected story in between,
and made the last one run on to the Gutenberg licence. So boundaries come from
the book's own table of contents: every entry, in order.

``lint_source_text`` is the gate that keeps such mistakes out of review and
production. It runs on seeded editions and on user-provided full text.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import re

_START = re.compile(r"^\*\*\* ?START OF (THE|THIS) PROJECT GUTENBERG EBOOK.*$", re.IGNORECASE | re.MULTILINE)
_END = re.compile(r"^\*\*\* ?END OF (THE|THIS) PROJECT GUTENBERG EBOOK.*$", re.IGNORECASE | re.MULTILINE)
_CONTENTS = re.compile(r"^\s*contents:?\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class BookSection:
    title: str
    body: str


def title_key(value: str) -> str:
    """Compare titles ignoring case, punctuation and spacing."""
    return " ".join(re.sub(r"[^0-9a-z]+", " ", value.casefold()).split())


def _book_body(text: str) -> str:
    normalized = text.replace("\r\n", "\n")
    start = _START.search(normalized)
    end = _END.search(normalized)
    return normalized[start.end() if start else 0 : end.start() if end else len(normalized)]


def _table_of_contents(lines: list[str]) -> tuple[list[tuple[str, str]], int]:
    """Top-level TOC entries as (full title, first line), and the line after the TOC.

    A title wrapped onto an indented second line (e.g. "The Story of the Three
    Calenders, Sons of Kings,\n  and of Five Ladies of Bagdad") is merged; deeper
    lines that do not continue a title are sub-sections such as Sindbad's voyages.
    """
    try:
        start = next(i for i, line in enumerate(lines) if _CONTENTS.match(line))
    except StopIteration as exc:
        raise ValueError("来源快照缺少目录（CONTENTS），无法确定故事边界") from exc
    entries: list[tuple[str, str]] = []
    base_indent: int | None = None
    index = start + 1
    blank_run = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            blank_run += 1
            if entries and blank_run >= 2:
                break
            index += 1
            continue
        blank_run = 0
        indent = len(line) - len(line.lstrip())
        if indent == 0:
            break
        if base_indent is None:
            base_indent = indent
        if indent <= base_indent:
            entries.append((line.strip(), line.strip()))
        elif entries and entries[-1][0].endswith(","):
            full, first = entries[-1]
            entries[-1] = (f"{full} {line.strip()}", first)
        index += 1
    if not entries:
        raise ValueError("来源快照目录为空，无法确定故事边界")
    return entries, index


def book_sections(text: str) -> list[BookSection]:
    """Every story of the book in order, each ending where the next one starts."""
    lines = _book_body(text).split("\n")
    entries, body_start = _table_of_contents(lines)
    positions: list[tuple[int, int, str]] = []  # (heading line, heading line count, title)
    cursor = body_start
    for full_title, first_line in entries:
        wanted = {title_key(full_title), title_key(first_line)}
        for index in range(cursor, len(lines)):
            line = lines[index]
            if not line.strip() or line != line.lstrip() or title_key(line) not in wanted:
                continue
            heading_lines = 1
            while line.rstrip().endswith(",") and lines[index + heading_lines].strip():
                heading_lines += 1  # the heading wraps like the TOC entry does
            positions.append((index, heading_lines, full_title))
            cursor = index + heading_lines
            break
    if len(positions) < max(1, len(entries) // 2):
        raise ValueError("来源快照中找不到大部分目录标题，无法确定故事边界")
    sections: list[BookSection] = []
    for number, (index, heading_lines, title) in enumerate(positions):
        end = positions[number + 1][0] if number + 1 < len(positions) else len(lines)
        sections.append(BookSection(title=title, body="\n".join(lines[index + heading_lines : end]).strip()))
    return sections


@lru_cache(maxsize=16)
def _cached_sections(text: str) -> tuple[BookSection, ...]:
    # A book holds many seeded stories; parse it once, not once per story.
    return tuple(book_sections(text))


def extract_story(text: str, title: str) -> str:
    """The body of one story, located by its title in the book's table of contents."""
    wanted = title_key(title)
    for section in _cached_sections(text):
        key = title_key(section.title)
        if key == wanted or key.startswith(wanted) or wanted.startswith(key):
            if len(section.body) < 200:
                raise ValueError(f"来源章节过短或边界错误: {title}")
            return section.body
    raise ValueError(f"来源快照缺少故事标题: {title}")


_STORY_HEADING = re.compile(r"^\s*the (story|adventures|history) of [^.!?\n]{3,80}$", re.I | re.M)
_STORY_OPENINGS = re.compile(r"^(once upon a time|there was once|there once (was|lived)|long, long ago)\b", re.I | re.M)


def lint_source_text(text: str, *, title: str = "") -> list[dict[str, str]]:
    """Problems that mean the text is not one clean story.

    ``blocker`` issues stop review and approval; ``advisory`` ones are shown to
    the reviewer.
    """
    issues: list[dict[str, str]] = []
    if not text.strip():
        return issues
    lowered = text.casefold()
    if "project gutenberg" in lowered or _START.search(text) or _END.search(text):
        issues.append(
            {
                "code": "source.boilerplate",
                "severity": "blocker",
                "message": "原文包含 Project Gutenberg 版权或页眉页脚文本，故事边界切分有误。",
            }
        )
    if any(_CONTENTS.match(line) for line in text.split("\n")):
        issues.append(
            {
                "code": "source.table_of_contents",
                "severity": "blocker",
                "message": "原文包含目录（CONTENTS），可能混入了整本书。",
            }
        )
    headings = len(_STORY_HEADING.findall(text))
    openings = len(_STORY_OPENINGS.findall(text))
    if headings >= 3:
        issues.append(
            {
                "code": "source.multiple_stories",
                "severity": "blocker",
                "message": f"原文中有 {headings} 行类似故事标题的文字（如 “The Story of …”），可能混入了目录或其他故事。",
            }
        )
    elif openings >= 3:
        issues.append(
            {
                "code": "source.multiple_stories",
                "severity": "blocker",
                "message": f"原文中出现 {openings} 处故事开头（如 “There was once”），可能混入了多个故事。",
            }
        )
    if len(text) > 60_000:
        issues.append(
            {
                "code": "source.very_long",
                "severity": "advisory",
                "message": f"原文约 {len(text) // 1000}k 字符，校验会分段进行；请确认这是单个故事。",
            }
        )
    return issues


def has_blocking_source_issue(issues: list[dict[str, str]]) -> bool:
    return any(issue.get("severity") == "blocker" for issue in issues)
