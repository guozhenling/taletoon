from __future__ import annotations

from pathlib import Path
import tempfile

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse

from taletoon.api.pages.image_generation_page import render_image_generation_page
from taletoon.image_generation.client import ImageGenerationError, generate_image_bytes
from taletoon.image_generation.schemas import (
    ALLOWED_IMAGE_SUFFIXES,
    DEFAULT_SIZE,
    DEFAULT_TIMEOUT_SECONDS,
    MAX_UPLOAD_BYTES,
    ImageGenerationInput,
    ImageGenerationMode,
    ImageGenerationResult,
)
from taletoon.image_generation.storage import resolve_generated_image, save_generated_images
from taletoon.model_settings.service import image_model_options, resolve_provider_runtime_config
from taletoon.provider_errors import strip

router = APIRouter(tags=["image-generation"])
OUTPUT_DIR = Path("outputs/generated-images")


@router.get("/images/generate/view", response_class=HTMLResponse)
def image_generation_view() -> HTMLResponse:
    payload = {"models": image_model_options()}
    return HTMLResponse(render_image_generation_page(payload))


async def _persist_upload(upload: UploadFile | None, directory: Path) -> Path | None:
    if upload is None or not upload.filename:
        return None
    suffix = Path(upload.filename).suffix.lower()
    if suffix not in ALLOWED_IMAGE_SUFFIXES:
        raise HTTPException(status_code=400, detail="仅支持 PNG、JPG、JPEG、WEBP 参考图")
    data = await upload.read()
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="上传图片不能超过 10 MB")
    path = directory / f"reference{suffix}"
    path.write_bytes(data)
    return path


@router.post("/images/generate", response_model=ImageGenerationResult)
async def generate_image(
    mode: ImageGenerationMode = Form(...),
    prompt: str = Form(""),
    size: str = Form(DEFAULT_SIZE),
    model: str = Form(""),
    timeout: int = Form(DEFAULT_TIMEOUT_SECONDS),
    image: UploadFile | None = File(None),
) -> ImageGenerationResult:
    # The endpoint always comes from .env, together with the key: a caller cannot
    # send the key to another host.
    provider = resolve_provider_runtime_config("image")
    with tempfile.TemporaryDirectory(prefix="intel-image-upload-") as temp_dir:
        image_path = await _persist_upload(image, Path(temp_dir))
        try:
            request = ImageGenerationInput(
                mode=mode,
                prompt=prompt,
                image_path=image_path,
                base_url=provider.base_url,
                model=model.strip() or provider.model_name,
                size=size,
                timeout=timeout,
            )
            request.validate_mode_requirements()
            image_bytes = generate_image_bytes(request)
            generated = save_generated_images(image_bytes, request, output_dir=OUTPUT_DIR)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ImageGenerationError as exc:
            raise HTTPException(status_code=502, detail=strip(str(exc))) from exc
    return ImageGenerationResult(images=generated)


@router.get("/images/generated/{filename}")
def download_generated_image(filename: str, download: bool = False) -> FileResponse:
    path = resolve_generated_image(filename, output_dir=OUTPUT_DIR)
    if path is None:
        raise HTTPException(status_code=404, detail="Generated image not found")
    disposition = "attachment" if download else "inline"
    return FileResponse(
        path,
        media_type="image/png",
        filename=filename,
        content_disposition_type=disposition,
    )
