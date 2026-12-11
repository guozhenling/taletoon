"""Render a comic page brief into the plain-English prompt sent to the image model.

The brief is assembled from persisted data (see ``comic_page_image_service._prompt``);
this module is pure so the wording can be reviewed and tested in isolation.

Rules the rendered prompt follows:
- plain English, one consistent English name per character;
- no internal ids, file paths, empty fields or JSON;
- positive character rules ("only X appears") instead of double negatives;
- every panel carries its shot, setting, action and mood from the storyboard.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re

_FIELD_LIMIT = 280
CAST_HEADER = "Cast (match each one exactly to the attached reference sheet):"
_QUAD_POSITIONS = {1: "top-left", 2: "top-right", 3: "bottom-left", 4: "bottom-right"}
_STACK_POSITIONS = {1: "top", 2: "middle", 3: "bottom"}


@dataclass(frozen=True)
class CastMember:
    name: str
    kind: str = "person"
    form: str = ""
    description: str = ""


@dataclass(frozen=True)
class PanelBrief:
    number: int
    action: str
    characters: tuple[str, ...] = ()
    forbidden: tuple[str, ...] = ()
    shot: str = ""
    location: str = ""
    mood: str = ""
    props: tuple[str, ...] = ()


@dataclass(frozen=True)
class PageBrief:
    layout: str  # "quad" | "single" | "vertical"
    style: str
    panels: tuple[PanelBrief, ...]
    cast: tuple[CastMember, ...] = ()
    direction: str = ""
    continuity: tuple[str, ...] = field(default_factory=tuple)


def _clip(text: str, limit: int = _FIELD_LIMIT) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rsplit(" ", 1)[0] + "…"


def _sentence(text: str) -> str:
    text = _clip(text)
    return text if not text or text[-1] in ".!?…" else text + "."


def _join_names(names: tuple[str, ...]) -> str:
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def _format_line(brief: PageBrief) -> str:
    if brief.layout == "quad":
        return (
            "One 16:9 landscape comic page made of four equal 16:9 panels in a 2x2 grid, separated by thin straight "
            "white gutters that cross exactly at the centre of the page. Reading order: top-left, top-right, "
            "bottom-left, bottom-right."
        )
    if brief.layout == "single":
        return "One complete 16:9 landscape story image; do not split it into panels."
    return f"One vertical 9:16 comic page with {len(brief.panels)} clearly separated panels stacked top to bottom."


def _position(brief: PageBrief, number: int) -> str:
    if brief.layout == "quad":
        return _QUAD_POSITIONS.get(number, "")
    if brief.layout == "vertical":
        return _STACK_POSITIONS.get(number, "")
    return ""


def _character_rule(panel: PanelBrief) -> str:
    if panel.characters:
        verb = "appears" if len(panel.characters) == 1 else "appear"
        rule = f"Only {_join_names(panel.characters)} {verb} in this panel"
    else:
        rule = "No named character appears in this panel (unnamed background figures are fine)"
    hidden = tuple(name for name in panel.forbidden if name not in panel.characters)
    if hidden:
        rule += f"; {_join_names(hidden)} must not be visible"
    return rule + "."


def _panel_block(brief: PageBrief, panel: PanelBrief) -> str:
    position = _position(brief, panel.number)
    title = f"Panel {panel.number}" + (f" ({position})" if position else "")
    if brief.layout == "single":
        title = "Scene"
    parts = [f"{title}:"]
    if panel.shot:
        parts.append(f"Shot: {_sentence(panel.shot)}")
    if panel.location:
        parts.append(f"Setting: {_sentence(panel.location)}")
    parts.append(_sentence(panel.action) or "Continue the story from the previous panel.")
    if panel.props:
        parts.append(f"Key props: {_sentence(', '.join(panel.props[:4]))}")
    if panel.mood:
        parts.append(f"Mood: {_sentence(panel.mood)}")
    parts.append(_character_rule(panel))
    return " ".join(parts)


def render_page_prompt(brief: PageBrief) -> str:
    lines = [_format_line(brief), f"Art style: {_sentence(brief.style)}"]
    if brief.direction:
        lines.append(f"Character direction: {_sentence(brief.direction)}")
    if brief.cast:
        lines.append(CAST_HEADER)
        for member in brief.cast:
            label = member.name + (f" ({member.form} form)" if member.form and member.form != "default" else "")
            description = _sentence(member.description) or "Original design as shown on the reference sheet."
            lines.append(f"- {label}: {description}")
    if brief.continuity:
        lines.append("Continuity (overrides the reference sheet):")
        lines.extend(f"- {_sentence(item)}" for item in brief.continuity)
    lines.extend(_panel_block(brief, panel) for panel in brief.panels)
    lines.append(
        "Keep every character's face, hair, age, body proportions, outfit and props exactly as on the reference "
        "sheet; never make an adult look like a child or a child look like an adult."
    )
    lines.append(
        "No text, speech bubbles, captions, labels, logos or watermarks. Keep faces and key props out of the "
        "bottom 15% of every panel, which is reserved for subtitles."
    )
    return "\n".join(lines)


def cast_names(prompt: str) -> list[str]:
    """Names listed in a rendered prompt's cast section (used to anonymise it)."""
    names: list[str] = []
    in_cast = False
    for line in prompt.splitlines():
        if line == CAST_HEADER:
            in_cast = True
            continue
        if in_cast:
            match = re.match(r"- (.+?)(?: \([^)]*form\))?: ", line)
            if not match:
                break
            names.append(match.group(1))
    return names
