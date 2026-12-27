"""Pixel work for the image tool: the mask of a partial edit and the frames of a GIF."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image, ImageSequence, UnidentifiedImageError

MAX_MASK_BYTES = 4 * 1024 * 1024


def _png(image: Image.Image) -> bytes:
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def edit_source(path: Path) -> tuple[bytes, tuple[int, int]]:
    """The image to edit as PNG bytes, with its size. The mask must be PNG, so the image must be too."""
    try:
        with Image.open(path) as image:
            size = image.size
            if image.format == "PNG":
                return path.read_bytes(), size
            if getattr(image, "is_animated", False):
                raise ValueError("动图不能局部修改")
            return _png(image.convert("RGBA")), size
    except (OSError, UnidentifiedImageError) as exc:
        raise ValueError("这张图不能局部修改") from exc


def edit_mask(data: bytes, size: tuple[int, int]) -> bytes:
    """Check a painted mask and return it as an RGBA PNG. Transparent means: redraw here."""
    try:
        with Image.open(BytesIO(data)) as image:
            if image.format != "PNG" or image.size != size:
                raise ValueError("涂抹区域和图片的尺寸不一致")
            alpha = image.convert("RGBA").getchannel("A")
    except (OSError, UnidentifiedImageError) as exc:
        raise ValueError("涂抹区域读不出来，请重新涂一次") from exc
    if alpha.getextrema()[0] != 0:
        raise ValueError("先涂出要改的地方")
    mask = Image.new("RGBA", size, (0, 0, 0, 255))
    mask.putalpha(alpha)
    encoded = _png(mask)
    if len(encoded) > MAX_MASK_BYTES:
        raise ValueError("涂抹区域太复杂，请清空后重新涂")
    return encoded


def gif_durations(path: Path) -> list[int]:
    """Milliseconds each frame stays on screen."""
    with Image.open(path) as image:
        return [int(frame.info.get("duration") or 100) for frame in ImageSequence.Iterator(image)]


def gif_frame(path: Path, index: int) -> bytes | None:
    """One whole frame as PNG, or None when there is no such frame."""
    with Image.open(path) as image:
        if not 0 <= index < getattr(image, "n_frames", 1):
            return None
        image.seek(index)
        return _png(image.convert("RGBA"))
