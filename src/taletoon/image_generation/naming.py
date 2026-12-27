"""Readable names for downloaded pictures.

Files on disk keep their working names (a time stamp and a random part); a
download says what the picture is, which model drew it and when, e.g.
"根据参考图中的小狗 - 2.6-sunburst - 20261228-1106.png".
"""

from __future__ import annotations

from pathlib import Path
import re

from taletoon.downloads import join_name, safe_file_name
from taletoon.image_generation.schemas import GenerationRun

_BREAKS = "，。、；：！？,.;:!?\n"


def short_prompt(prompt: str) -> str:
    """The first words of the prompt, ending where a clause does when possible."""
    text = re.sub(r"\s+", " ", re.sub(r"^[\s#*>\-\d.、]+", "", prompt)).strip()
    chinese = bool(re.search(r"[\u3400-\u9fff]", text))
    limit, least = (24, 6) if chinese else (48, 12)
    if len(text) > limit:
        cut = max(text[:limit].rfind(mark) for mark in _BREAKS)
        if cut < least and not chinese:
            cut = text[:limit].rfind(" ")
        text = text[:cut] if cut >= least else text[:limit]
    return text.strip(" " + _BREAKS + "\"'“”「」")


def picture_name(run: GenerationRun, filename: str) -> str:
    """``filename``'s download name; ``run`` is the run that made it."""
    made = run.created_at.astimezone().strftime("%Y%m%d-%H%M")
    number = str(run.images.index(filename) + 1) if len(run.images) > 1 and filename in run.images else ""
    name = join_name(short_prompt(run.prompt) or "图片", re.sub(r"^.*gpt-image-", "", run.model), made, number)
    return safe_file_name(name + Path(filename).suffix)
