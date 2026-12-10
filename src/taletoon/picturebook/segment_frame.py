from __future__ import annotations

from io import BytesIO

from PIL import Image, ImageOps


def render_segment_frame(
    *,
    source_path: str,
    width: int,
    height: int,
    crop_rect: dict | None = None,
    landscape_quad: bool = False,
) -> bytes:
    """Prepare one stable frame for one narration segment without captions."""
    image = Image.open(source_path).convert("RGB")
    if landscape_quad and crop_rect:
        x = float(crop_rect.get("x", 0))
        y = float(crop_rect.get("y", 0))
        crop_width = float(crop_rect.get("width", 1))
        crop_height = float(crop_rect.get("height", 1))
        if x < 0 or y < 0 or crop_width <= 0 or crop_height <= 0 or x + crop_width > 1 or y + crop_height > 1:
            raise ValueError("crop_rect 超出图片边界")
        left = round(image.width * x)
        top = round(image.height * y)
        right = round(image.width * (x + crop_width))
        bottom = round(image.height * (y + crop_height))
        if right <= left or bottom <= top:
            raise ValueError("crop_rect 产生空画面")
        fitted = image.crop((left, top, right, bottom)).resize((width, height), Image.Resampling.LANCZOS)
    else:
        fitted = ImageOps.fit(image, (width, height), method=Image.Resampling.LANCZOS, centering=(0.5, 0.5))

    output = BytesIO()
    fitted.save(output, format="PNG")
    return output.getvalue()
