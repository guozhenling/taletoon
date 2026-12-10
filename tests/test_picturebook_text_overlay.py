from io import BytesIO

from PIL import Image

from taletoon.picturebook.text_overlay import overlay_english_sentence, overlay_picturebook_subtitle


def test_overlay_english_sentence_returns_png_bytes() -> None:
    image = Image.new("RGB", (640, 960), color=(245, 230, 190))
    buffer = BytesIO()
    image.save(buffer, format="PNG")

    output = overlay_english_sentence(buffer.getvalue(), "This is a potato.")

    rendered = Image.open(BytesIO(output))
    assert rendered.size == (640, 960)
    assert rendered.format == "PNG"


def _blank_blue_sky() -> bytes:
    image = Image.new("RGB", (576, 776), color=(86, 190, 235))
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def test_integrated_bilingual_subtitle_renders_without_white_bottom_bar() -> None:
    output = overlay_picturebook_subtitle(
        _blank_blue_sky(),
        english="This is a potato.",
        chinese="这是一个土豆。",
        style={"mode": "bilingual_integrated", "position": "top_left"},
    )
    image = Image.open(BytesIO(output)).convert("RGB")

    width, height = image.size
    bottom_sample = image.crop((0, height - 80, width, height))
    whiteish = sum(1 for pixel in bottom_sample.getdata() if min(pixel) > 235)
    assert whiteish / (bottom_sample.width * bottom_sample.height) < 0.20


def test_integrated_bilingual_subtitle_changes_top_left_pixels() -> None:
    before = Image.open(BytesIO(_blank_blue_sky())).convert("RGB")
    after = Image.open(
        BytesIO(
            overlay_picturebook_subtitle(
                _blank_blue_sky(),
                english="The potato is brown.",
                chinese="这个土豆是棕色的。",
                style={"mode": "bilingual_integrated", "position": "top_left"},
            )
        )
    ).convert("RGB")

    before_region = before.crop((16, 16, 360, 130))
    after_region = after.crop((16, 16, 360, 130))
    changed = sum(1 for a, b in zip(before_region.getdata(), after_region.getdata(), strict=False) if a != b)
    assert changed > 200
