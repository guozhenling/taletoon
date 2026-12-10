from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from taletoon.image_generation.schemas import GeneratedImage, ImageGenerationInput

DEFAULT_OUTPUT_DIR = Path("outputs/generated-images")


def _safe_mode(mode: str) -> str:
    return "".join(ch for ch in mode if ch.isalnum() or ch in {"-", "_"}) or "image"


def save_generated_images(
    images: list[bytes],
    request: ImageGenerationInput,
    output_dir: Path | str = DEFAULT_OUTPUT_DIR,
) -> list[GeneratedImage]:
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    created_at = datetime.now(UTC)
    stamp = created_at.strftime("%Y%m%d-%H%M%S")
    saved: list[GeneratedImage] = []

    for index, image_bytes in enumerate(images, start=1):
        suffix = f"-{index}" if len(images) > 1 else ""
        filename = f"{stamp}-{_safe_mode(request.mode.value)}-{uuid4().hex[:8]}{suffix}.png"
        path = directory / filename
        path.write_bytes(image_bytes)
        saved.append(
            GeneratedImage(
                filename=filename,
                path=str(path),
                download_url=f"/images/generated/{filename}",
                created_at=created_at,
                mode=request.mode.value,
                model=request.model,
                size=request.size,
            )
        )
    return saved


def resolve_generated_image(
    filename: str,
    output_dir: Path | str = DEFAULT_OUTPUT_DIR,
) -> Path | None:
    if "/" in filename or "\\" in filename or filename in {"", ".", ".."}:
        return None
    directory = Path(output_dir).resolve()
    path = (directory / filename).resolve()
    try:
        path.relative_to(directory)
    except ValueError:
        return None
    if not path.is_file():
        return None
    return path
