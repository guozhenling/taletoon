from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
import re
import time
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse

from taletoon.api.pages.image_generation_page import render_image_generation_page
from taletoon.config import Settings
from taletoon.image_generation.client import ImageGenerationError, generate_image_bytes
from taletoon.image_generation.history import REFERENCES, list_batches, save_reference, save_run
from taletoon.image_generation.schemas import (
    ALLOWED_IMAGE_SUFFIXES,
    DEFAULT_SIZE,
    DEFAULT_TIMEOUT_SECONDS,
    MAX_REFERENCE_IMAGES,
    MAX_UPLOAD_BYTES,
    QUALITIES,
    GenerationRun,
    ImageGenerationInput,
    ImageGenerationMode,
    ImageGenerationResult,
)
from taletoon.image_generation.storage import resolve_generated_image, save_generated_images
from taletoon.model_settings.service import image_model_options, resolve_provider_runtime_config
from taletoon.workbench.issue_catalog import explain_failure

router = APIRouter(tags=["image-generation"])
OUTPUT_DIR = Path("outputs/generated-images")
_MEDIA_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}


@router.get("/images/generate/view", response_class=HTMLResponse)
def image_generation_view() -> HTMLResponse:
    settings = Settings()
    payload = {
        "models": image_model_options(settings),
        "max_references": MAX_REFERENCE_IMAGES,
        "max_upload_bytes": MAX_UPLOAD_BYTES,
        "price_image": settings.price_image,
        "currency": settings.price_currency,
    }
    return HTMLResponse(render_image_generation_page(payload))


async def _keep_references(uploads: list[UploadFile]) -> list[Path]:
    named = [upload for upload in uploads if upload.filename]
    if len(named) > MAX_REFERENCE_IMAGES:
        raise HTTPException(status_code=400, detail=f"参考图最多 {MAX_REFERENCE_IMAGES} 张")
    paths = []
    for upload in named:
        suffix = Path(upload.filename or "").suffix.lower()
        if suffix not in ALLOWED_IMAGE_SUFFIXES:
            raise HTTPException(status_code=400, detail="仅支持 PNG、JPG、JPEG、WEBP 参考图")
        data = await upload.read()
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=400, detail="上传图片不能超过 10 MB")
        # The provider only sees this content-based name, never the user's file name.
        paths.append(save_reference(data, suffix, OUTPUT_DIR))
    return paths


def _explained(exc: ImageGenerationError) -> dict[str, str]:
    issue = explain_failure(str(exc), task_type="image_generation")
    return {
        "code": issue.code,
        "title": issue.title,
        "title_en": issue.title_en,
        "message": issue.explanation,
        "message_en": issue.explanation_en,
        "fix": issue.steps[0] if issue.steps else "",
        "fix_en": issue.steps_en[0] if issue.steps_en else "",
    }


@router.post("/images/generate", response_model=ImageGenerationResult)
async def generate_image(
    prompt: str = Form(""),
    size: str = Form(DEFAULT_SIZE),
    model: str = Form(""),
    quality: str = Form("auto"),
    count: int = Form(1),
    timeout: int = Form(DEFAULT_TIMEOUT_SECONDS),
    batch_id: str = Form(""),
    images: list[UploadFile] = File(default=[]),
) -> ImageGenerationResult:
    """Generate with one model. The page sends one request per chosen model, all at once."""
    if quality not in QUALITIES:
        raise HTTPException(status_code=400, detail="不支持这个画质")
    if batch_id and not re.fullmatch(r"[A-Za-z0-9-]{1,64}", batch_id):
        raise HTTPException(status_code=400, detail="batch_id 格式不对")
    # The endpoint always comes from .env, together with the key: a caller cannot
    # send the key to another host.
    provider = resolve_provider_runtime_config("image")
    references = await _keep_references(images)
    if not prompt.strip() and not references:
        raise HTTPException(status_code=400, detail="先写一段提示词")
    mode = ImageGenerationMode.TEXT
    if references:
        mode = ImageGenerationMode.IMAGE_TEXT if prompt.strip() else ImageGenerationMode.IMAGE
    try:
        request = ImageGenerationInput(
            mode=mode,
            prompt=prompt,
            image_paths=references,
            base_url=provider.base_url,
            model=model.strip() or provider.model_name,
            size=size,
            quality=None if quality == "auto" else quality,
            n=count,
            timeout=timeout,
        )
        request.validate_mode_requirements()
        # In a worker thread: the models chosen together run in parallel, and
        # the rest of the app keeps answering while they draw.
        return await run_in_threadpool(_generate_and_record, request, batch_id or uuid4().hex, OUTPUT_DIR)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ImageGenerationError as exc:
        raise HTTPException(status_code=502, detail=_explained(exc)) from exc


def _generate_and_record(request: ImageGenerationInput, batch_id: str, output_dir: Path) -> ImageGenerationResult:
    started = time.monotonic()
    image_bytes = generate_image_bytes(request)
    generated = save_generated_images(image_bytes, request, output_dir=output_dir)
    run = GenerationRun(
        run_id=uuid4().hex[:12],
        batch_id=batch_id,
        created_at=datetime.now(UTC),
        prompt=request.prompt,
        model=request.model,
        size=request.size,
        quality=request.quality or "auto",
        count=request.n,
        seconds=round(time.monotonic() - started, 1),
        references=[path.name for path in request.effective_image_paths()],
        images=[image.filename for image in generated],
    )
    save_run(run, output_dir)
    return ImageGenerationResult(images=generated, run=run)


@router.get("/images/history")
def image_history() -> dict[str, list[list[GenerationRun]]]:
    return {"batches": list_batches(OUTPUT_DIR)}


@router.get("/images/references/{filename}")
def reference_image(filename: str) -> FileResponse:
    path = resolve_generated_image(filename, output_dir=OUTPUT_DIR / REFERENCES)
    if path is None or path.suffix.lower() not in _MEDIA_TYPES:
        raise HTTPException(status_code=404, detail="Reference image not found")
    return FileResponse(path, media_type=_MEDIA_TYPES[path.suffix.lower()])


@router.get("/images/generated/{filename}")
def download_generated_image(filename: str, download: bool = False) -> FileResponse:
    path = resolve_generated_image(filename, output_dir=OUTPUT_DIR)
    if path is None or path.suffix.lower() not in _MEDIA_TYPES:
        raise HTTPException(status_code=404, detail="Generated image not found")
    disposition = "attachment" if download else "inline"
    return FileResponse(
        path,
        media_type="image/png",
        filename=filename,
        content_disposition_type=disposition,
    )
