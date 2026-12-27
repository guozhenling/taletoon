"""Check every model provider with one tiny real request, before production spends money.

A misconfigured provider used to surface halfway through a production, after
the planning and image spend. This module sends the smallest request that
proves each provider works and reports, in plain words, what passed, what
failed and how to fix it:

* text and multimodal: a chat completion asking for one word,
* image: the provider's model list (no image is generated, so it costs nothing),
* narration: one spoken word,
* plus the local prerequisites: the image canvas size and ffmpeg.

Required checks gate a new production (``preflight``); a recent successful
check is reused for ``CACHE_SECONDS`` so starting several productions does not
repeat the requests.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
import hashlib
import shutil
import threading
import time
from typing import Any

import httpx

from taletoon.config import Settings

CACHE_SECONDS = 30 * 60
_TIMEOUT = 30.0

OK, WARN, FAIL = "ok", "warn", "fail"


@dataclass(frozen=True)
class CheckResult:
    key: str
    label: str
    label_en: str
    status: str
    message: str
    fix: str = ""
    required: bool = True

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _http_failure(key: str, label: str, label_en: str, env_prefix: str, status: int, body: str) -> CheckResult:
    lowered = body.lower()
    if status in {401, 403}:
        return CheckResult(
            key,
            label,
            label_en,
            FAIL,
            f"服务商拒绝了密钥（HTTP {status}）。",
            f"检查 .env 里的 {env_prefix}_API_KEY 是否正确、是否有这个模型的权限。",
        )
    if status == 404 or "model_not_found" in lowered or "not available" in lowered or "does not exist" in lowered:
        return CheckResult(
            key,
            label,
            label_en,
            FAIL,
            f"服务商找不到这个模型或接口（HTTP {status}）。",
            f"检查 .env 里的 {env_prefix}_MODEL 和 {env_prefix}_BASE_URL。",
        )
    if status == 429:
        return CheckResult(
            key,
            label,
            label_en,
            WARN,
            "服务商限流或额度不足（HTTP 429）。",
            "稍后再试；如果一直这样，检查账户余额或额度。",
        )
    if status >= 500:
        return CheckResult(key, label, label_en, WARN, f"服务商暂时出错（HTTP {status}）。", "稍后再试。")
    return CheckResult(
        key, label, label_en, FAIL, f"服务商返回 HTTP {status}：{body[:160]}", f"检查 {env_prefix}_* 设置。"
    )


def _network_failure(key: str, label: str, label_en: str, env_prefix: str, exc: Exception) -> CheckResult:
    what = "超时" if isinstance(exc, httpx.TimeoutException) else "连不上"
    return CheckResult(
        key,
        label,
        label_en,
        FAIL,
        f"{what}服务商：{type(exc).__name__}",
        f"检查网络（是否需要代理）和 .env 里的 {env_prefix}_BASE_URL。",
    )


def _chat_url(base_url: str) -> str:
    cleaned = base_url.rstrip("/")
    return cleaned if cleaned.endswith("/chat/completions") else f"{cleaned}/chat/completions"


def _check_chat(
    key: str,
    label: str,
    label_en: str,
    env_prefix: str,
    *,
    base_url: str,
    model: str,
    api_key: str,
    required: bool,
    client: httpx.Client,
) -> CheckResult:
    if not api_key or not base_url:
        return CheckResult(
            key,
            label,
            label_en,
            FAIL if required else WARN,
            "还没有配置。",
            f"在 .env 设置 {env_prefix}_BASE_URL、{env_prefix}_MODEL 和 {env_prefix}_API_KEY。",
            required,
        )
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    if "xiaomimimo.com" in base_url:
        headers["api-key"] = api_key
    payload = {"model": model, "messages": [{"role": "user", "content": "Reply with the word OK."}], "max_tokens": 64}
    try:
        response = client.post(_chat_url(base_url), headers=headers, json=payload)
    except httpx.HTTPError as exc:
        return _network_failure(key, label, label_en, env_prefix, exc)
    if response.status_code != 200:
        result = _http_failure(key, label, label_en, env_prefix, response.status_code, response.text)
        return CheckResult(**{**asdict(result), "required": required})
    try:
        choices = response.json().get("choices") or []
    except ValueError:
        choices = []
    if not choices:
        return CheckResult(
            key,
            label,
            label_en,
            FAIL,
            "服务商的回答格式不对（没有 choices）。",
            f"确认 {env_prefix}_BASE_URL 是 OpenAI 兼容的 chat 接口。",
            required,
        )
    return CheckResult(key, label, label_en, OK, f"{model} 可以正常回答。", required=required)


def _image_models_url(base_url: str) -> str:
    cleaned = base_url.rstrip("/").removesuffix("/images/generations")
    return f"{cleaned}/models" if cleaned.endswith("/v1") else f"{cleaned}/v1/models"


def _check_image(settings: Settings, client: httpx.Client) -> CheckResult:
    from taletoon.model_settings.service import resolve_provider_runtime_config

    key, label, label_en = "image", "图片模型", "Image model"
    config = resolve_provider_runtime_config("image")
    if not config.api_key or not config.base_url:
        return CheckResult(
            key, label, label_en, FAIL, "还没有配置。", "在 .env 设置 IMAGE_BASE_URL、IMAGE_MODEL 和 IMAGE_API_KEY。"
        )
    try:
        response = client.get(_image_models_url(config.base_url), headers={"Authorization": f"Bearer {config.api_key}"})
    except httpx.HTTPError as exc:
        return _network_failure(key, label, label_en, "IMAGE", exc)
    if response.status_code == 404:
        return CheckResult(
            key,
            label,
            label_en,
            WARN,
            "服务商不提供模型列表，没法提前验证（不影响使用）。",
            "第一次生成图片时才能确认是否可用。",
        )
    if response.status_code != 200:
        return _http_failure(key, label, label_en, "IMAGE", response.status_code, response.text)
    try:
        models = {str(item.get("id")) for item in (response.json().get("data") or []) if isinstance(item, dict)}
    except ValueError:
        models = set()
    if models and config.model_name not in models:
        return CheckResult(
            key,
            label,
            label_en,
            WARN,
            f"密钥有效，但模型列表里没有 {config.model_name}（有些网关不列出全部模型）。",
            "确认 IMAGE_MODEL 的拼写。",
        )
    return CheckResult(key, label, label_en, OK, f"密钥有效，{config.model_name} 可用。")


def _check_canvas(settings: Settings) -> CheckResult:
    from taletoon.image_generation.sizes import provider_size
    from taletoon.model_settings.service import image_canvas_profile_from_env

    profile = image_canvas_profile_from_env(settings)
    if profile is None:
        return CheckResult(
            "canvas",
            "图片尺寸",
            "Image size",
            FAIL,
            "还没有设置图片尺寸。",
            "在 .env 设置 IMAGE_CANVAS_SIZE=2048x1152（16:9 尺寸）。",
        )
    wanted = profile.comic_landscape_size
    sent = provider_size(wanted, settings.image_model)
    message = f"使用 {wanted}。"
    if sent != wanted:
        message = f"设置的是 {wanted}，{settings.image_model} 不接受这个尺寸，会自动改用 {sent}（画面比例不变）。"
    return CheckResult("canvas", "图片尺寸", "Image size", OK, message)


def _check_tts(tts_call: Callable[[], Any] | None) -> CheckResult:
    from taletoon.model_settings.service import resolve_provider_runtime_config
    from taletoon.picturebook import tts_client

    key, label, label_en = "tts", "配音模型", "Narration (TTS)"
    config = resolve_provider_runtime_config("tts")
    if not config.api_key:
        return CheckResult(
            key, label, label_en, FAIL, "还没有配置。", "在 .env 设置 TTS_PROVIDER、TTS_MODEL 和 TTS_API_KEY。"
        )
    google = tts_client._is_google_tts_config(config.provider, config.base_url)
    voice = tts_client.GOOGLE_DEFAULT_VOICES["en"] if google else "alloy"
    try:
        result = tts_call() if tts_call is not None else tts_client._default_tts_provider("Hello.", voice, 1.0)
    except Exception as exc:  # the provider's own error text says what went wrong
        text = str(exc)
        status = next((code for code in (401, 403, 404, 429, 500, 502, 503) if f"HTTP {code}" in text), 0)
        if status:
            return _http_failure(key, label, label_en, "TTS", status, text)
        return CheckResult(
            key, label, label_en, FAIL, f"配音没有成功：{text[:160]}", "检查网络和 .env 里的 TTS_* 设置。"
        )
    if not getattr(result, "audio_bytes", b""):
        return CheckResult(key, label, label_en, FAIL, "服务商没有返回音频。", "检查 TTS_MODEL 是否是语音合成模型。")
    return CheckResult(
        key, label, label_en, OK, f"{'Google Cloud TTS' if google else config.model_name} 可以正常配音。"
    )


def _check_ffmpeg() -> CheckResult:
    if shutil.which("ffmpeg") is None:
        return CheckResult(
            "ffmpeg",
            "视频合成工具 ffmpeg",
            "ffmpeg",
            FAIL,
            "找不到 ffmpeg。",
            "安装 ffmpeg（macOS：brew install ffmpeg），然后重启服务。",
        )
    return CheckResult("ffmpeg", "视频合成工具 ffmpeg", "ffmpeg", OK, "已安装。")


def _check_downloads() -> list[CheckResult]:
    """Only the folders that are set; without one, the browser handles downloads."""
    from taletoon.downloads import folder_for, folder_problem

    results = []
    for kind, label, label_en, env in (
        ("image", "图片文件夹", "Folder for images", "IMAGE_DOWNLOAD_DIR"),
        ("video", "视频文件夹", "Folder for videos", "VIDEO_DOWNLOAD_DIR"),
    ):
        if folder_for(kind) is None:
            continue
        problem = folder_problem(kind)
        results.append(
            CheckResult(f"{kind}_folder", label, label_en, WARN, f"存不进去：{problem}", f"检查 .env 的 {env}。", False)
            if problem
            else CheckResult(f"{kind}_folder", label, label_en, OK, f"下载会存到 {folder_for(kind)}。", required=False)
        )
    return results


def check_providers(
    *,
    transport: httpx.BaseTransport | None = None,
    tts_call: Callable[[], Any] | None = None,
) -> list[CheckResult]:
    """Run every check. ``transport`` and ``tts_call`` let tests stand in for the network."""
    settings = Settings()
    with httpx.Client(timeout=_TIMEOUT, transport=transport) as client:
        results = [
            _check_chat(
                "text",
                "文本模型",
                "Text model",
                "LLM",
                base_url=settings.llm_base_url,
                model=settings.llm_model,
                api_key=settings.llm_api_key or "",
                required=True,
                client=client,
            ),
            _check_image(settings, client),
            _check_canvas(settings),
            _check_tts(tts_call),
            _check_chat(
                "multimodal",
                "多模态审核模型",
                "Multimodal reviewer",
                "MULTIMODAL",
                base_url=settings.multimodal_base_url if settings.multimodal_enabled else "",
                model=settings.multimodal_model,
                api_key=settings.multimodal_api_key or "",
                required=False,
                client=client,
            ),
            _check_ffmpeg(),
        ]
    return results + _check_downloads()


# --------------------------------------------------------------- preflight

_cache_lock = threading.Lock()
_cache: dict[str, float] = {}


def _config_fingerprint() -> str:
    settings = Settings()
    fields = (
        settings.llm_base_url,
        settings.llm_model,
        settings.llm_api_key or "",
        settings.image_base_url,
        settings.image_model,
        settings.image_api_key or "",
        settings.image_canvas_size or "",
        settings.tts_provider,
        settings.tts_model,
        settings.tts_api_key or "",
        settings.multimodal_base_url,
        settings.multimodal_model,
        settings.multimodal_api_key or "",
    )
    return hashlib.sha256("|".join(str(field) for field in fields).encode()).hexdigest()


def remember_success(results: list[CheckResult]) -> None:
    if not any(result.required and result.status == FAIL for result in results):
        with _cache_lock:
            _cache[_config_fingerprint()] = time.monotonic()


def preflight(run: Callable[[], list[CheckResult]] | None = None) -> list[CheckResult]:
    """The required checks that fail; empty means production may start.

    Skipped when ``PREFLIGHT_CHECK`` is off, and reused for ``CACHE_SECONDS``
    after a passing check of the same configuration.
    """
    if not Settings().preflight_check:
        return []
    fingerprint = _config_fingerprint()
    with _cache_lock:
        checked_at = _cache.get(fingerprint)
    if checked_at is not None and time.monotonic() - checked_at < CACHE_SECONDS:
        return []
    results = (run or check_providers)()
    remember_success(results)
    return [result for result in results if result.required and result.status == FAIL]


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


__all__ = ["CheckResult", "check_providers", "clear_cache", "preflight", "remember_success"]
