from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

_STORYBOOK_YELLOW_TOP_V1 = {
    "position": "top",
    "fill": "#2B1C12",
    "stroke": "#F7E27A",
    "english_size_ratio": 0.058,
    "chinese_size_ratio": 0.046,
    "stroke_width_ratio": 0.006,
    "line_gap_ratio": 0.01,
    "margin_ratio": 0.06,
    "max_text_width_ratio": 0.8,
}

_SUBTITLE_STYLES = {
    "movie_bottom": {"fill": "#FFFFFF", "stroke": "#111111", "position": "bottom_safe"},
    "storybook_safe": {"fill": "#2B1C12", "stroke": "#F7E27A", "position": "top_safe"},
    "comic_bubble": {"fill": "#111111", "stroke": "#FFFFFF", "position": "comic_bubble"},
}


def _hex_to_rgba(value: str, alpha: int = 255) -> tuple[int, int, int, int]:
    cleaned = value.strip().lstrip("#")
    if len(cleaned) != 6:
        return (17, 17, 17, alpha)
    return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16), alpha)


def _load_font(size: int) -> ImageFont.ImageFont:
    candidates = [
        "Arial Unicode.ttf",
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
    ]
    for candidate in candidates:
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    for path in Path("/System/Library/Fonts").glob("**/*.ttf"):
        try:
            return ImageFont.truetype(str(path), size)
        except OSError:
            continue
    return ImageFont.load_default()


def _fit_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_width: int) -> list[str]:
    words = text.split()
    if not words:
        return [text]
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        bbox = draw.textbbox((0, 0), candidate, font=font)
        if bbox[2] - bbox[0] <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def _two_lines(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_width: int) -> list[str]:
    lines = _fit_text(draw, text, font, max_width)
    if len(lines) <= 2:
        return lines
    # Do not shrink type to hide an overlong script. The planning gate should
    # split it; this visible ellipsis keeps final media readable if old data is used.
    return [lines[0], f"{lines[1].rstrip()}…"]


def _resolved_style(style: dict | None) -> dict:
    resolved = dict(style or {})
    if resolved.get("mode") == "storybook_yellow_top_v1":
        return {**_STORYBOOK_YELLOW_TOP_V1, **resolved}
    if resolved.get("mode") in _SUBTITLE_STYLES:
        preset = _SUBTITLE_STYLES[resolved["mode"]]
        resolved = {**preset, **resolved}
        size = resolved.get("font_size")
        if isinstance(size, (int, float)):
            resolved["english_size_ratio"] = float(size) / 1080
            resolved["chinese_size_ratio"] = max(float(size) / 1080 * 0.82, 0.02)
        else:
            multiplier = {"small": 0.8, "medium": 1.0, "large": 1.25}.get(resolved.get("font_size_preset"), 1.0)
            resolved["english_size_ratio"] = 0.052 * multiplier
            resolved["chinese_size_ratio"] = 0.045 * multiplier
        return resolved
    return resolved


def overlay_picturebook_subtitle(
    image_bytes: bytes,
    *,
    english: str,
    chinese: str,
    style: dict | None = None,
) -> bytes:
    style = _resolved_style(style)
    if style.get("mode") == "legacy_bottom_bar":
        return overlay_english_sentence(image_bytes, english, position=style.get("position", "bottom"))

    image = Image.open(BytesIO(image_bytes)).convert("RGBA")
    layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    width, height = image.size
    english_font = _load_font(max(22, round(width * float(style.get("english_size_ratio", 0.052)))))
    chinese_font = _load_font(max(20, round(width * float(style.get("chinese_size_ratio", 0.045)))))
    fill = _hex_to_rgba(str(style.get("fill", "#111111")))
    stroke = _hex_to_rgba(str(style.get("stroke", "#F7F0D2")), 235)
    stroke_width = max(1, round(width * float(style.get("stroke_width_ratio", 0.006))))
    margin = max(18, int(style.get("safe_margin") or round(width * float(style.get("margin_ratio", 0.04)))))
    max_text_width = round(width * float(style.get("max_text_width_ratio", 0.72)))
    line_gap = max(2, round(height * float(style.get("line_gap_ratio", 0.008))))
    position = style.get("position", "top_left")
    x = margin
    y = margin
    if position in {"top", "top_safe"}:
        english_width = draw.textbbox((0, 0), english, font=english_font)[2]
        x = max(margin, (width - min(english_width, max_text_width)) // 2)
    elif position in {"center", "comic_bubble"}:
        x = max(margin, (width - max_text_width) // 2)
        y = max(margin, (height - english_font.size * 2) // 2)

    lines: list[tuple[str, ImageFont.ImageFont]] = []
    if english.strip():
        lines.extend((line, english_font) for line in _two_lines(draw, english.strip(), english_font, max_text_width))
    if chinese.strip():
        lines.extend((line, chinese_font) for line in _two_lines(draw, chinese.strip(), chinese_font, max_text_width))
    if position == "bottom_safe":
        total_height = sum(draw.textbbox((0, 0), line, font=font, stroke_width=stroke_width)[3] for line, font in lines)
        total_height += line_gap * max(len(lines) - 1, 0)
        y = max(margin, height - total_height - margin)
    for line, font in lines:
        draw.text((x, y), line, font=font, fill=fill, stroke_width=stroke_width, stroke_fill=stroke)
        bbox = draw.textbbox((x, y), line, font=font, stroke_width=stroke_width)
        y = bbox[3] + line_gap

    composed = Image.alpha_composite(image, layer)
    output = BytesIO()
    composed.convert("RGB").save(output, format="PNG")
    return output.getvalue()


def overlay_english_sentence(image_bytes: bytes, sentence: str, *, position: str = "bottom") -> bytes:
    """Render verified English text on top of a generated image.

    The image model is asked to avoid text; this deterministic overlay keeps
    spelling and sentence alignment under our control.
    """
    image = Image.open(BytesIO(image_bytes)).convert("RGBA")
    draw = ImageDraw.Draw(image)
    width, height = image.size
    font_size = max(24, width // 20)
    font = _load_font(font_size)
    text = sentence.strip()
    bbox = draw.textbbox((0, 0), text, font=font)
    text_width = bbox[2] - bbox[0]
    text_height = bbox[3] - bbox[1]
    padding = max(18, width // 40)
    x = max(padding, (width - text_width) // 2)
    y = padding if position == "top" else height - text_height - padding * 2
    box = (padding, y - padding // 2, width - padding, y + text_height + padding)
    draw.rounded_rectangle(box, radius=max(16, padding), fill=(255, 255, 255, 220))
    draw.text((x, y), text, fill=(30, 45, 65, 255), font=font)
    output = BytesIO()
    image.convert("RGB").save(output, format="PNG")
    return output.getvalue()
