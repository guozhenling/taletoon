from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
import re
import tempfile
import time
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, Response

from taletoon.api.pages.image_generation_page import render_image_generation_page
from taletoon.config import Settings
from taletoon.downloads import deliver, save_copy
from taletoon.image_generation.client import ImageGenerationError, generate_image_bytes
from taletoon.image_generation.history import MASKS, REFERENCES, find_run, list_batches, save_reference, save_run
from taletoon.image_generation.naming import picture_name
from taletoon.image_generation.pixels import edit_mask, edit_source, gif_durations, gif_frame
from taletoon.image_generation.schemas import (
    ALLOWED_IMAGE_SUFFIXES,
    DEFAULT_SIZE,
    DEFAULT_TIMEOUT_SECONDS,
    MAX_REFERENCE_IMAGES,
    MAX_UPLOAD_BYTES,
    OUTPUTS,
    QUALITIES,
    GenerationRun,
    ImageGenerationInput,
    ImageGenerationMode,
    ImageGenerationResult,
)
from taletoon.image_generation.sizes import supports_gif_and_svg
from taletoon.image_generation.storage import resolve_generated_image, save_generated_images
from taletoon.model_settings.service import image_model_options, resolve_provider_runtime_config
from taletoon.workbench.issue_catalog import explain_failure

router = APIRouter(tags=["image-generation"])
OUTPUT_DIR = Path("outputs/generated-images")
_MEDIA_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
_GENERATED_TYPES = {**_MEDIA_TYPES, ".gif": "image/gif", ".svg": "image/svg+xml"}
# An SVG opened on its own is a document: never let one run anything here.
_SVG_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
    "X-Content-Type-Options": "nosniff",
}


@router.get("/images/generate/view", response_class=HTMLResponse)
def image_generation_view() -> HTMLResponse:
    settings = Settings()
    payload = {
        "models": image_model_options(settings),
        "gif_svg_models": [name for name in image_model_options(settings) if supports_gif_and_svg(name)],
        "max_references": MAX_REFERENCE_IMAGES,
        "max_upload_bytes": MAX_UPLOAD_BYTES,
        "price_image": settings.price_image,
        "currency": settings.price_currency,
    }
    return HTMLResponse(render_image_generation_page(payload))


async def _keep_references(uploads: list[UploadFile], limit: int = MAX_REFERENCE_IMAGES) -> list[Path]:
    named = [upload for upload in uploads if upload.filename]
    if len(named) > limit:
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
    output: str = Form("png"),
    frame_count: int = Form(9),
    frame_duration_ms: int = Form(200),
    edit_of: str = Form(""),
    images: list[UploadFile] = File(default=[]),
    mask: UploadFile | None = File(None),
) -> ImageGenerationResult:
    """Generate with one model. The page sends one request per chosen model, all at once.

    With ``edit_of`` (a generated image) and ``mask``, redraw only the mask's
    transparent part of that image; ``images`` are then extra references.
    """
    if output not in OUTPUTS:
        raise HTTPException(status_code=400, detail="不支持这个输出格式")
    if quality not in QUALITIES:
        raise HTTPException(status_code=400, detail="不支持这个画质")
    if batch_id and not re.fullmatch(r"[A-Za-z0-9-]{1,64}", batch_id):
        raise HTTPException(status_code=400, detail="batch_id 格式不对")
    # The endpoint always comes from .env, together with the key: a caller cannot
    # send the key to another host.
    provider = resolve_provider_runtime_config("image")
    references = await _keep_references(images, MAX_REFERENCE_IMAGES - bool(edit_of))
    mask_path = None
    if edit_of:
        source = resolve_generated_image(edit_of, output_dir=OUTPUT_DIR)
        if source is None:
            raise HTTPException(status_code=404, detail="这张图已经不在了")
        if mask is None or not prompt.strip():
            raise HTTPException(status_code=400, detail="先涂出要改的地方" if mask is None else "先写想改成什么样")
        try:
            source_png, source_size = edit_source(source)
            mask_png = edit_mask(await mask.read(), source_size)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        references.insert(0, save_reference(source_png, ".png", OUTPUT_DIR))
        mask_path = save_reference(mask_png, ".png", OUTPUT_DIR, MASKS)
        size = f"{source_size[0]}x{source_size[1]}"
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
            output_format=None if output == "png" else output,
            frame_count=frame_count if output == "gif" else None,
            frame_duration_ms=frame_duration_ms if output == "gif" else None,
            mask_path=mask_path,
            timeout=timeout,
        )
        request.validate_mode_requirements()
        # In a worker thread: the models chosen together run in parallel, and
        # the rest of the app keeps answering while they draw.
        return await run_in_threadpool(
            _generate_and_record, request, batch_id or uuid4().hex, OUTPUT_DIR, edit_of or None
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ImageGenerationError as exc:
        raise HTTPException(status_code=502, detail=_explained(exc)) from exc


def _generate_and_record(
    request: ImageGenerationInput, batch_id: str, output_dir: Path, edited_from: str | None
) -> ImageGenerationResult:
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
        output=_kind(generated[0].filename),
        frame_count=request.frame_count,
        frame_duration_ms=request.frame_duration_ms,
        edited_from=edited_from,
        seconds=round(time.monotonic() - started, 1),
        references=[path.name for path in request.effective_image_paths()],
        images=[image.filename for image in generated],
    )
    save_run(run, output_dir)
    return ImageGenerationResult(images=generated, run=run)


def _kind(filename: str) -> str:
    suffix = Path(filename).suffix.lower()
    return suffix[1:] if suffix in {".gif", ".svg"} else "png"


@router.get("/images/history")
def image_history() -> dict[str, list[list[GenerationRun]]]:
    return {"batches": list_batches(OUTPUT_DIR)}


@router.get("/images/references/{filename}")
def reference_image(filename: str) -> FileResponse:
    path = resolve_generated_image(filename, output_dir=OUTPUT_DIR / REFERENCES)
    if path is None or path.suffix.lower() not in _MEDIA_TYPES:
        raise HTTPException(status_code=404, detail="Reference image not found")
    return FileResponse(path, media_type=_MEDIA_TYPES[path.suffix.lower()])


def _download_name(filename: str) -> str:
    run = find_run(OUTPUT_DIR, filename)
    return picture_name(run, filename) if run else filename


@router.get("/images/generated/{filename}")
@router.post("/images/generated/{filename}", summary="把图片存到 IMAGE_DOWNLOAD_DIR")
def download_generated_image(request: Request, filename: str, download: bool = False) -> Response:
    path = resolve_generated_image(filename, output_dir=OUTPUT_DIR)
    if path is None or path.suffix.lower() not in _GENERATED_TYPES:
        raise HTTPException(status_code=404, detail="Generated image not found")
    saving = download or request.method == "POST"
    return deliver(
        request,
        path,
        name=_download_name(filename) if saving else filename,
        media_type=_GENERATED_TYPES[path.suffix.lower()],
        kind="image",
        inline=not saving,
        headers=_SVG_HEADERS if path.suffix.lower() == ".svg" else None,
    )


@router.post("/images/generated/{filename}/png", summary="把 SVG 转成的 PNG 存到 IMAGE_DOWNLOAD_DIR")
async def save_svg_as_png(filename: str, image: UploadFile = File(...)) -> dict[str, str]:
    """The page draws the PNG (it can render SVG); this only names and saves it."""
    path = resolve_generated_image(filename, output_dir=OUTPUT_DIR)
    if path is None or path.suffix.lower() != ".svg":
        raise HTTPException(status_code=404, detail="Generated image not found")
    data = await image.read()
    if not data.startswith(b"\x89PNG") or len(data) > 50 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="PNG 读不出来")
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "image.png"
        source.write_bytes(data)
        saved = save_copy(source, str(Path(_download_name(filename)).with_suffix(".png")), "image")
    return {"name": saved.name, "folder": str(saved.parent)}


def _gif(filename: str) -> Path:
    path = resolve_generated_image(filename, output_dir=OUTPUT_DIR)
    if path is None or path.suffix.lower() != ".gif":
        raise HTTPException(status_code=404, detail="Animation not found")
    return path


@router.get("/images/frames/{filename}")
def animation_frames(filename: str) -> dict[str, list[int]]:
    return {"durations": gif_durations(_gif(filename))}


@router.get("/images/frames/{filename}/{index}")
def animation_frame(filename: str, index: int) -> Response:
    data = gif_frame(_gif(filename), index)
    if data is None:
        raise HTTPException(status_code=404, detail="Frame not found")
    return Response(data, media_type="image/png", headers={"Cache-Control": "private, max-age=86400"})
