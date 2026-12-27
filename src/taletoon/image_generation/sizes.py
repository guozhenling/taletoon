"""Turn the size we want into a size the image model accepts.

Callers ask for the size they need (a 1920x1080 page, a 1080x1920 cover) and
scale the result to that size afterwards, so only the shape has to match.
GPT Image 2 and later refuse some of those sizes: both edges must be multiples
of 16 (1080 is not), with limits on edge length, shape and pixel count
(https://developers.openai.com/api/docs/guides/image-generation).

``provider_size`` is applied in one place, where the request is built. Other
models are left alone: their rules are not known here.
"""

from __future__ import annotations

from math import gcd
import re

STEP = 16
MAX_EDGE = 3840
MIN_PIXELS = 655_360
MAX_PIXELS = 8_294_400
MAX_RATIO = 3

_GPT_IMAGE = re.compile(r"gpt-image-(\d+)(?:\.(\d+))?", re.I)

# Frame sizes for animations. The model draws every frame on one sheet that
# must itself be an accepted size, and the grid is not documented. These stay
# inside the limits for 2 to 16 frames in every grid that has been reported
# (4x2, 2x4, 3x3, 4x3, 4x4); 16:9 frames do not (a 4x2 sheet is wider than 3:1).
GIF_SIZES = ("640x640", "768x576", "576x768")


def supports_gif_and_svg(model: str) -> bool:
    """Animated GIF and SVG output came with GPT Image 2.6."""
    match = _GPT_IMAGE.search(model)
    return bool(match) and (int(match.group(1)), int(match.group(2) or 0)) >= (2, 6)


def has_flexible_sizes(model: str) -> bool:
    """GPT Image 2 and later (also behind a gateway prefix such as ``openai/``)."""
    match = _GPT_IMAGE.search(model)
    return bool(match) and int(match.group(1)) >= 2


def _accepted(width: int, height: int) -> bool:
    return (
        width % STEP == 0
        and height % STEP == 0
        and max(width, height) <= MAX_EDGE
        and max(width, height) <= MAX_RATIO * min(width, height)
        and MIN_PIXELS <= width * height <= MAX_PIXELS
    )


def provider_size(size: str, model: str) -> str:
    """The size to request from ``model``: ``size`` itself, or the closest accepted one of the same shape.

    Prefers the smallest accepted size that is not smaller than the wanted
    one, so the result is scaled down, not up. Returns ``size`` unchanged when
    there is nothing sensible to change it to; the provider then reports it.
    """
    parsed = re.fullmatch(r"(\d+)x(\d+)", size.strip().lower())
    if not parsed or not has_flexible_sizes(model):
        return size
    width, height = int(parsed.group(1)), int(parsed.group(2))
    if width <= 0 or height <= 0 or _accepted(width, height):
        return size
    divisor = gcd(width, height)
    unit_width, unit_height = width // divisor * STEP, height // divisor * STEP
    same_shape = [
        (unit_width * factor, unit_height * factor)
        for factor in range(1, MAX_EDGE // max(unit_width, unit_height) + 1)
        if _accepted(unit_width * factor, unit_height * factor)
    ]
    if not same_shape:
        return size
    large_enough = [item for item in same_shape if item[0] >= width]
    best = large_enough[0] if large_enough else same_shape[-1]
    return f"{best[0]}x{best[1]}"
