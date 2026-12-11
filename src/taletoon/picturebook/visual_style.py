"""Art-style presets, expanded into the descriptive text image models actually need.

A preset id such as ``european_fairy_tale_comic_v1`` means nothing to an image
model; every prompt that names a style must go through :func:`style_description`.
"""

from __future__ import annotations

STYLE_DESCRIPTIONS: dict[str, str] = {
    "european_fairy_tale_comic_v1": (
        "European fairy-tale comic illustration: clean confident ink outlines, soft watercolour and gouache "
        "shading, warm muted earthy palette with a few jewel-tone accents, gentle storybook lighting, "
        "expressive but child-friendly faces, richly detailed old-European settings"
    ),
    "storybook_comic_v1": (
        "classic picture-book comic: rounded friendly shapes, soft thick outlines, bright flat colours with "
        "light paper texture, simple uncluttered backgrounds, big readable expressions for young children"
    ),
    "japanese_kids_comic_v1": (
        "gentle Japanese children's manga: clean thin linework, large expressive eyes, soft cel shading, "
        "pastel palette, cute but not super-deformed proportions, airy backgrounds"
    ),
    "storybook_illustration_v1": (
        "hand-painted storybook illustration: soft painterly brushwork, warm natural light, gentle colours, "
        "child-friendly characters, cosy detailed settings"
    ),
}
DEFAULT_STYLE_PRESET = "european_fairy_tale_comic_v1"
COMIC_STYLE_PRESETS = frozenset({"european_fairy_tale_comic_v1", "storybook_comic_v1", "japanese_kids_comic_v1"})


def style_description(preset: str | None, visual_style: str = "") -> str:
    """Descriptive style text for ``preset``, with any free-form direction appended.

    Unknown presets fall back to the default style rather than leaking the id into a prompt.
    """
    base = STYLE_DESCRIPTIONS.get(str(preset or ""), STYLE_DESCRIPTIONS[DEFAULT_STYLE_PRESET])
    extra = str(visual_style or "").strip()
    return f"{base}. Additional direction: {extra}" if extra else base
