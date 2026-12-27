from __future__ import annotations

import base64
import json
import mimetypes
import os
from pathlib import Path
import urllib.error
from urllib.parse import urlparse
import urllib.request
import uuid

from taletoon import usage
from taletoon.image_generation.schemas import (
    ALLOWED_IMAGE_SUFFIXES,
    MAX_UPLOAD_BYTES,
    ImageGenerationInput,
    ImageGenerationMode,
)
from taletoon.image_generation.sizes import provider_size
from taletoon.provider_errors import classify_http, tag

# (endpoint, model) pairs that refused ``response_format``: it is not sent to them again.
_WITHOUT_RESPONSE_FORMAT: set[tuple[str, str]] = set()
# Pairs that want several input images as ``image[]`` rather than a repeated
# ``image``. The API documentation shows both, and gateways differ.
_IMAGE_ARRAY_FIELD: set[tuple[str, str]] = set()


class ImageGenerationError(RuntimeError):
    """Raised for safe-to-display image generation failures."""


def load_env_files(cwd: Path | str = Path(".")) -> None:
    root = Path(cwd)
    for filename in (".env.local", ".env"):
        path = root / filename
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            name, value = stripped.split("=", 1)
            name = name.strip()
            if name in os.environ:
                continue
            os.environ[name] = value.strip().strip("'\"")


def resolve_api_key() -> str:
    load_env_files()
    for name in ("IMAGE_API_KEY", "OPENAI_API_KEY"):
        value = os.environ.get(name)
        if value:
            return value
    raise ImageGenerationError("Missing API key. Set IMAGE_API_KEY or OPENAI_API_KEY.")


def _sends_response_format(request: ImageGenerationInput) -> bool:
    return (request.base_url, request.model) not in _WITHOUT_RESPONSE_FORMAT


def _request_size(request: ImageGenerationInput) -> str:
    # A GIF size is one frame's size, which has rules of its own (see sizes.GIF_SIZES).
    return request.size if request.output_format == "gif" else provider_size(request.size, request.model)


def _image_field(request: ImageGenerationInput) -> str:
    several = len(request.effective_image_paths()) > 1
    return "image[]" if several and (request.base_url, request.model) in _IMAGE_ARRAY_FIELD else "image"


def _refuses_repeated_image(body: str) -> bool:
    lowered = body.lower()
    return "image[]" in lowered or ("duplicate" in lowered and "image" in lowered)


def _json_request(request: ImageGenerationInput, api_key: str) -> urllib.request.Request:
    payload = {
        "model": request.model,
        "prompt": request.prompt_for_provider(),
        "size": _request_size(request),
        "n": request.n,
    }
    if _sends_response_format(request):
        payload["response_format"] = "b64_json"
    payload.update(_optional_provider_params(request))
    return urllib.request.Request(
        f"{request.base_url.rstrip('/')}/v1/images/generations",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )


def _multipart_field(name: str, value: str, boundary: str) -> bytes:
    return (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n').encode()


def _multipart_file(name: str, path: Path, boundary: str) -> bytes:
    content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    header = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{name}"; filename="{path.name}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n"
    ).encode()
    return header + path.read_bytes() + b"\r\n"


def _validate_image_path(path: Path) -> None:
    if not path.exists():
        raise ImageGenerationError(f"Image file does not exist: {path}")
    if path.suffix.lower() not in ALLOWED_IMAGE_SUFFIXES:
        raise ImageGenerationError("Unsupported image type. Use PNG, JPG, JPEG, or WEBP.")
    if path.stat().st_size > MAX_UPLOAD_BYTES:
        raise ImageGenerationError("Uploaded image is larger than 10 MB.")


def _multipart_request(request: ImageGenerationInput, api_key: str) -> urllib.request.Request:
    image_paths = request.effective_image_paths()
    if not image_paths:
        raise ImageGenerationError("Image file is required for image generation mode.")
    for image_path in image_paths:
        _validate_image_path(Path(image_path))

    boundary = f"----gpt-image-2-{uuid.uuid4().hex}"
    parts = [
        _multipart_field("model", request.model, boundary),
        _multipart_field("prompt", request.prompt_for_provider(), boundary),
        _multipart_field("size", _request_size(request), boundary),
        _multipart_field("n", str(request.n), boundary),
    ]
    if _sends_response_format(request):
        parts.append(_multipart_field("response_format", "b64_json", boundary))
    for name, value in _optional_provider_params(request).items():
        parts.append(_multipart_field(name, str(value), boundary))
    for image_path in image_paths:
        parts.append(_multipart_file(_image_field(request), Path(image_path), boundary))
    if request.mask_path is not None:
        parts.append(_multipart_file("mask", request.mask_path, boundary))
    body = b"".join(parts) + f"--{boundary}--\r\n".encode()
    return urllib.request.Request(
        f"{request.base_url.rstrip('/')}/v1/images/edits",
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        method="POST",
    )


def build_provider_request(request: ImageGenerationInput, api_key: str) -> urllib.request.Request:
    request.validate_mode_requirements()
    if request.mode == ImageGenerationMode.TEXT:
        return _json_request(request, api_key)
    return _multipart_request(request, api_key)


def _optional_provider_params(request: ImageGenerationInput) -> dict[str, str | int]:
    params: dict[str, str | int] = {}
    for name in (
        "quality",
        "background",
        "output_format",
        "output_compression",
        "frame_count",
        "frame_duration_ms",
        "style",
        "input_fidelity",
    ):
        value = getattr(request, name)
        if value is not None:
            params[name] = value
    return params


def _decode_data_url(url: str) -> bytes | None:
    if not url.startswith("data:image/"):
        return None
    _, _, payload = url.partition(",")
    if ";base64" not in url[: url.find(",")]:
        return None
    return base64.b64decode(payload)


def _download_image_url(url: str, timeout: int) -> bytes:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise ImageGenerationError(f"Unsupported image URL in provider response: {url}")
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return response.read()


def _decode_response(data: dict, *, timeout: int) -> list[bytes]:
    images: list[bytes] = []
    for item in data.get("data") or []:
        encoded = item.get("b64_json")
        if encoded:
            images.append(base64.b64decode(encoded))
            continue
        url = item.get("url")
        if not url:
            continue
        data_url = _decode_data_url(url)
        if data_url is not None:
            images.append(data_url)
            continue
        images.append(_download_image_url(url, timeout))
    if not images:
        raise ImageGenerationError("Provider returned no image data. Expected b64_json, data URL, or http URL.")
    return images


def _mapped_http_error(code: int, body: str) -> str:
    message = body
    error_type = ""
    try:
        payload = json.loads(body)
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, dict):
            message = str(error.get("message") or body)
            error_type = str(error.get("type") or "")
        elif isinstance(error, str):  # {"error": "bad key"}
            message = error
    except json.JSONDecodeError:
        pass
    if "API_KEY_QUOTA_EXHAUSTED" in body or "额度已用完" in message:
        return "图片模型 API Key 额度已用完，请更换有额度的图片 API Key 或充值后重试。原始错误：" + body
    if "image generation is not enabled for this group" in message:
        return "图片生成权限未开启：Sub2API 分组需要开启 allow_image_generation。原始错误：" + body
    if "images endpoint requires an image model" in message:
        return "图片模型名称不正确：图片端点需要 gpt-image-* 模型。原始错误：" + body
    if "images[].image_url is required" in message:
        return "图片编辑请求缺少 images[].image_url；本地图片请使用 multipart/form-data。原始错误：" + body
    if "tool_choice" in message and "image_generation" in message and "not found" in message:
        return (
            "图片供应商网关转发异常：OAuth/Codex 图片路径转换为 image_generation tool 时缺少 tools 配置。"
            "请检查上游账号、openai 分组和图片生成开关。原始错误：" + body
        )
    if error_type == "model_not_found":
        return "当前分组不支持该图片模型，请更换模型或供应商分组。原始错误：" + body
    return f"HTTP {code} from image API: {body}"


def generate_image_bytes(request: ImageGenerationInput) -> list[bytes]:
    """Generate images. GPT Image models always answer in base64 and some
    endpoints refuse ``response_format``; then the request is sent once more without it."""
    sent_response_format = _sends_response_format(request)  # pages run in parallel: another one may change this
    sent_repeated_image = len(request.effective_image_paths()) > 1 and _image_field(request) == "image"
    provider_request = build_provider_request(request, resolve_api_key())
    try:
        with urllib.request.urlopen(provider_request, timeout=request.timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        if exc.code in (400, 422) and "response_format" in body and sent_response_format:
            _WITHOUT_RESPONSE_FORMAT.add((request.base_url, request.model))
            return generate_image_bytes(request)
        if exc.code in (400, 422) and sent_repeated_image and _refuses_repeated_image(body):
            _IMAGE_ARRAY_FIELD.add((request.base_url, request.model))
            return generate_image_bytes(request)
        raise ImageGenerationError(
            tag(_mapped_http_error(exc.code, body), "image", classify_http(exc.code, body))
        ) from exc
    except urllib.error.URLError as exc:
        kind = "timeout" if isinstance(exc.reason, TimeoutError) else "network"
        raise ImageGenerationError(tag(f"Could not reach image API: {exc}", "image", kind)) from exc
    except TimeoutError as exc:
        raise ImageGenerationError(tag("Image API request timed out.", "image", "timeout")) from exc
    images = _decode_response(data, timeout=request.timeout)
    usage.record("image", "images", len(images))
    return images
