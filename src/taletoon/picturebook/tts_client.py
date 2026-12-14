from __future__ import annotations

import base64
from collections.abc import Callable
import inspect
from io import BytesIO
import json
import time
import urllib.error
import urllib.request
import wave

from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from taletoon import usage
from taletoon.db.models import (
    FairyTaleComicPage,
    FairyTaleComicPanel,
    FairyTaleNarrativeSegment,
    FairyTaleVisualVersion,
    PicturebookAsset,
    PicturebookDeliveryVariant,
    PicturebookLocalizedSegment,
    PicturebookNarrationRevision,
    PicturebookNarrationRevisionSegment,
    StoryAdaptationRecord,
    StoryEpisodeRecord,
)
from taletoon.model_settings.service import resolve_provider_runtime_config
from taletoon.picturebook.comic_asset_repository import comic_asset_metadata
from taletoon.picturebook.fairy_tale_reporting import record_fairy_tale_production_node_report
from taletoon.picturebook.production_models import ProductionConfigSnapshot, normalize_delivery_config
from taletoon.picturebook.production_repositories import find_reusable_asset
from taletoon.picturebook.repositories import (
    create_picturebook_asset,
    get_picturebook_project,
    latest_asset,
    list_picturebook_pages,
)
from taletoon.picturebook.schemas import (
    AssetType,
    AudioBytesResult,
    PageStatus,
    ProjectStatus,
    TtsGenerationSummary,
)
from taletoon.picturebook.storage import write_project_file
from taletoon.provider_errors import classify_http, tag
from taletoon.workbench.types import ProgressCallback, null_progress

TtsProvider = Callable[..., AudioBytesResult]
FAIRY_TALE_CHINESE_NARRATION_PROMPT = "温柔亲切的成年女声，为小学儿童讲童话。"
_SQLITE_WRITE_RETRY_ATTEMPTS = 3
_SQLITE_WRITE_RETRY_DELAY_SECONDS = 0.2


class TtsGenerationError(RuntimeError):
    """Raised for safe-to-display TTS failures."""


def fairy_tale_narration_prompt(language: str) -> str | None:
    """Return the canonical narration direction for a fairy-tale language track."""
    return FAIRY_TALE_CHINESE_NARRATION_PROMPT if str(language).strip().lower() == "zh" else None


def _is_retryable_sqlite_write_lock(session, exc: OperationalError) -> bool:
    """Only retry SQLite's transient single-writer contention."""
    if session.get_bind().dialect.name != "sqlite":
        return False
    message = str(exc).lower()
    return "database is locked" in message or "database schema is locked" in message


def inspect_wav_silence(
    audio_bytes: bytes, *, threshold: int = 240, minimum_ms: int = 900
) -> dict[str, int | bool | str]:
    """Detect harmful leading, trailing, and internal silence in WAV output.

    Providers can return valid audio with a long silent region.  We only inspect
    uncompressed WAV safely here; non-WAV output remains compatible and is marked
    as not inspected rather than falsely rejected.
    """
    try:
        with wave.open(BytesIO(audio_bytes), "rb") as wav_file:
            rate = wav_file.getframerate()
            channels = wav_file.getnchannels()
            width = wav_file.getsampwidth()
            if rate <= 0 or width not in (1, 2):
                return {"inspected": False, "reason": "unsupported_wav_format"}
            raw = wav_file.readframes(wav_file.getnframes())
    except (EOFError, wave.Error):
        return {"inspected": False, "reason": "not_wav"}

    samples: list[int] = []
    step = width * channels
    for offset in range(0, len(raw) - step + 1, step):
        values = []
        for channel in range(channels):
            start = offset + channel * width
            values.append(
                abs(
                    int.from_bytes(raw[start : start + width], "little", signed=width == 2) - (128 if width == 1 else 0)
                )
            )
        samples.append(max(values))
    active = [index for index, value in enumerate(samples) if value > threshold]
    if not active:
        return {
            "inspected": True,
            "valid": False,
            "reason": "all_silence",
            "leading_silence_ms": len(samples) * 1000 // rate,
            "trailing_silence_ms": 0,
            "max_internal_silence_ms": 0,
        }
    leading = active[0] * 1000 // rate
    trailing = (len(samples) - 1 - active[-1]) * 1000 // rate
    max_gap = 0
    last = active[0]
    for current in active[1:]:
        max_gap = max(max_gap, (current - last - 1) * 1000 // rate)
        last = current
    valid = leading <= minimum_ms and trailing <= minimum_ms and max_gap <= minimum_ms
    return {
        "inspected": True,
        "valid": valid,
        "leading_silence_ms": leading,
        "trailing_silence_ms": trailing,
        "max_internal_silence_ms": max_gap,
    }


def _is_mimo_chat_tts_config(base_url: str, model_name: str) -> bool:
    lowered_url = base_url.lower()
    lowered_model = model_name.lower()
    return (
        "chat/completions" in lowered_url or "xiaomimimo.com" in lowered_url or lowered_model.startswith("mimo-")
    ) and "tts" in lowered_model


GOOGLE_TTS_DEFAULT_BASE_URL = "https://texttospeech.googleapis.com"
# Chirp 3: HD voices — the current generation, available for en-US and cmn-CN.
GOOGLE_DEFAULT_VOICES = {"en": "en-US-Chirp3-HD-Kore", "zh": "cmn-CN-Chirp3-HD-Aoede"}


def _is_google_tts_config(provider: str, base_url: str) -> bool:
    return provider.lower() in {"google", "google_cloud", "google_cloud_tts"} or (
        "texttospeech.googleapis.com" in base_url.lower()
    )


def _google_voice(voice: str, text: str) -> tuple[str, str]:
    """(language_code, voice_name); a non-Google voice falls back by the text's language."""
    parts = voice.split("-")
    if len(parts) >= 3 and len(parts[0]) in (2, 3) and len(parts[1]) == 2:
        return f"{parts[0]}-{parts[1]}", voice
    is_chinese = any("\u4e00" <= char <= "\u9fff" for char in text)
    name = GOOGLE_DEFAULT_VOICES["zh" if is_chinese else "en"]
    return "-".join(name.split("-")[:2]), name


def _call_google_tts(text: str, voice: str, speed: float, config) -> AudioBytesResult:
    """Cloud Text-to-Speech ``text:synthesize`` with an API key; returns WAV (LINEAR16)."""
    language_code, voice_name = _google_voice(voice, text)
    payload = {
        "input": {"text": text},
        "voice": {"languageCode": language_code, "name": voice_name},
        "audioConfig": {
            "audioEncoding": "LINEAR16",
            "sampleRateHertz": 24000,
            "speakingRate": min(4.0, max(0.25, float(speed or 1.0))),
        },
    }
    base_url = (config.base_url or "").rstrip("/")
    if "googleapis.com" not in base_url:  # e.g. the OpenAI default left in place
        base_url = GOOGLE_TTS_DEFAULT_BASE_URL
    url = base_url if base_url.endswith("text:synthesize") else f"{base_url.removesuffix('/v1')}/v1/text:synthesize"
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"X-Goog-Api-Key": config.api_key, "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        body = response.read()
    try:
        audio_bytes = base64.b64decode(json.loads(body.decode("utf-8"))["audioContent"])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise TtsGenerationError("Google TTS 返回格式异常：未找到 audioContent。") from exc
    return AudioBytesResult(
        audio_bytes=audio_bytes,
        duration_ms=_infer_wav_duration_ms(audio_bytes) or max(1200, len(text) * 95),
        mime_type="audio/wav",
        extension=".wav",
    )


def _mimo_chat_completions_url(base_url: str) -> str:
    cleaned = base_url.rstrip("/")
    if cleaned.endswith("/chat/completions"):
        return cleaned
    if cleaned.endswith("/v1"):
        return f"{cleaned}/chat/completions"
    return f"{cleaned}/v1/chat/completions"


def _openai_audio_speech_url(base_url: str) -> str:
    cleaned = base_url.rstrip("/")
    if cleaned.endswith("/v1"):
        return f"{cleaned}/audio/speech"
    return f"{cleaned}/v1/audio/speech"


def _mimo_voice(voice: str) -> str:
    supported = {"mimo_default", "冰糖", "茉莉", "苏打", "白桦", "Mia", "Chloe", "Milo", "Dean"}
    return voice if voice in supported else "Chloe"


def _mimo_style_prompt(
    speed: float,
    narration_prompt: str | None = None,
    *,
    text: str = "",
) -> str:
    if speed >= 1.05:
        pace = "brisk, around 1.15x normal speed"
    elif speed <= 0.85:
        pace = "natural and clear, not slow"
    else:
        pace = "natural, lively, and concise"
    is_chinese = any("\u4e00" <= char <= "\u9fff" for char in f"{text}{narration_prompt or ''}")
    if is_chinese:
        base = (
            "温柔亲切的中文童话讲述，面向小学儿童。"
            f"语速{pace}，表达自然、生动、清晰。"
            "保持连贯的讲故事语气，不要逐字念稿，不要拉长元音，也不要加入过长停顿。"
        )
    else:
        base = (
            "Bright, lively preschool English short-video narration. "
            f"Use a {pace}. Keep it cheerful, expressive, and easy to imitate. "
            "Pronounce each word clearly, but do not stretch vowels or add long pauses."
        )
    if narration_prompt:
        return f"{base} Follow this narration brief: {narration_prompt.strip()}."
    return base


def _infer_wav_duration_ms(audio_bytes: bytes) -> int | None:
    try:
        with wave.open(BytesIO(audio_bytes), "rb") as wav_file:
            frames = wav_file.getnframes()
            frame_rate = wav_file.getframerate()
            if frame_rate <= 0:
                return None
            return max(1, round(frames / frame_rate * 1000))
    except (EOFError, wave.Error):
        return None


def _call_mimo_chat_tts(
    text: str,
    voice: str,
    speed: float,
    config,
    narration_prompt: str | None = None,
) -> AudioBytesResult:
    payload = {
        "model": config.model_name,
        "messages": [
            {
                "role": "user",
                "content": _mimo_style_prompt(speed, narration_prompt, text=text),
            },
            {"role": "assistant", "content": text},
        ],
        "audio": {"format": "wav", "voice": _mimo_voice(voice)},
    }
    request = urllib.request.Request(
        _mimo_chat_completions_url(config.base_url),
        data=json.dumps(payload).encode("utf-8"),
        headers={"api-key": config.api_key, "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        body = response.read()
    try:
        data = json.loads(body.decode("utf-8"))
        audio_data = data["choices"][0]["message"]["audio"]["data"]
        audio_bytes = base64.b64decode(audio_data)
        return AudioBytesResult(
            audio_bytes=audio_bytes,
            duration_ms=_infer_wav_duration_ms(audio_bytes) or max(1200, len(text) * 95),
            mime_type="audio/wav",
            extension=".wav",
        )
    except (KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise TtsGenerationError("TTS API 返回格式异常：未找到 choices[0].message.audio.data。") from exc


def _default_tts_provider(
    text: str,
    voice: str,
    speed: float,
    narration_prompt: str | None = None,
) -> AudioBytesResult:
    result = _call_tts_provider(text, voice, speed, narration_prompt)
    usage.record("tts", "tts_chars", len(text))
    return result


def _call_tts_provider(
    text: str,
    voice: str,
    speed: float,
    narration_prompt: str | None = None,
) -> AudioBytesResult:
    config = resolve_provider_runtime_config("tts")
    if not config.api_key:
        raise TtsGenerationError("TTS 模型缺少 API Key，请在 .env 配置 TTS_API_KEY 或 OPENAI_API_KEY。")
    if _is_google_tts_config(config.provider, config.base_url):
        try:
            return _call_google_tts(text, voice, speed, config)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise TtsGenerationError(
                tag(f"HTTP {exc.code} from Google TTS: {body}", "tts", classify_http(exc.code, body))
            ) from exc
        except urllib.error.URLError as exc:
            raise TtsGenerationError(tag(f"Could not reach Google TTS: {exc}", "tts", "network")) from exc
    if _is_mimo_chat_tts_config(config.base_url, config.model_name):
        try:
            return _call_mimo_chat_tts(text, voice, speed, config, narration_prompt)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise TtsGenerationError(
                tag(f"HTTP {exc.code} from TTS API: {body}", "tts", classify_http(exc.code, body))
            ) from exc
        except urllib.error.URLError as exc:
            raise TtsGenerationError(tag(f"Could not reach TTS API: {exc}", "tts", "network")) from exc
    payload = {
        "model": config.model_name,
        "input": text,
        "voice": voice,
        "speed": speed,
        "response_format": "mp3",
    }
    request = urllib.request.Request(
        _openai_audio_speech_url(config.base_url),
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {config.api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return AudioBytesResult(audio_bytes=response.read(), duration_ms=max(1200, len(text) * 95))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise TtsGenerationError(
            tag(f"HTTP {exc.code} from TTS API: {body}", "tts", classify_http(exc.code, body))
        ) from exc
    except urllib.error.URLError as exc:
        raise TtsGenerationError(tag(f"Could not reach TTS API: {exc}", "tts", "network")) from exc


def _resolve_tts_context(project, requested_speed: float) -> tuple[float, str | None]:
    settings = project.settings or {}
    narration_prompt = settings.get("voice_prompt")
    if project.generation_mode != "story_narrative_v1":
        return requested_speed, narration_prompt
    if requested_speed != 0.85:
        return requested_speed, narration_prompt
    configured_speed = settings.get("narration_speed") or settings.get("tts_speed")
    if configured_speed is not None:
        try:
            return float(configured_speed), narration_prompt
        except (TypeError, ValueError):
            return 1.08, narration_prompt
    return 1.08, narration_prompt


def _invoke_tts_provider(
    provider: TtsProvider,
    text: str,
    voice: str,
    speed: float,
    narration_prompt: str | None,
) -> AudioBytesResult:
    try:
        signature = inspect.signature(provider)
    except (TypeError, ValueError):
        signature = None
    if signature is not None and len(signature.parameters) >= 4:
        return provider(text, voice, speed, narration_prompt)
    return provider(text, voice, speed)


def generate_picturebook_tts(
    session,
    *,
    project_id: str,
    page_ids: list[str] | None = None,
    regenerate: bool = False,
    voice: str = "alloy",
    speed: float = 0.85,
    provider: TtsProvider | None = None,
    progress: ProgressCallback | None = None,
    output_relative_dir: str | None = None,
) -> TtsGenerationSummary:
    project = get_picturebook_project(session, project_id)
    if project is None:
        raise ValueError("绘本项目不存在")
    provider = provider or _default_tts_provider
    progress = progress or null_progress
    prefix = output_relative_dir.strip("/") if output_relative_dir else ""
    effective_speed, narration_prompt = _resolve_tts_context(project, speed)
    allowed_page_ids = set(page_ids or [])
    summary = TtsGenerationSummary(project_id=project_id, voice=voice)
    pages = list_picturebook_pages(session, project_id)
    total_pages = len([page for page in pages if not allowed_page_ids or page.page_id in allowed_page_ids])
    if total_pages == 0:
        raise ValueError("绘本项目还没有可配音的分页脚本，请先生成分镜与 Prompt。")
    for page in pages:
        if allowed_page_ids and page.page_id not in allowed_page_ids:
            continue
        if (
            not regenerate
            and page.status != PageStatus.FAILED.value
            and latest_asset(session, project_id=project_id, page_id=page.page_id, asset_type=AssetType.AUDIO)
        ):
            summary.skipped += 1
            progress(
                "analyzing",
                "info",
                f"跳过第 {page.page_no}/{total_pages} 页配音：已存在音频",
                {"project_id": project_id, "page_id": page.page_id, "page_no": page.page_no},
            )
            continue
        try:
            progress(
                "analyzing",
                "info",
                f"正在生成第 {page.page_no}/{total_pages} 页英文配音",
                {"project_id": project_id, "page_id": page.page_id, "page_no": page.page_no, "voice": voice},
            )
            audio = _invoke_tts_provider(provider, page.tts_text, voice, effective_speed, narration_prompt)
            quality = (
                inspect_wav_silence(audio.audio_bytes)
                if project.generation_mode == "fairy_tale_comic_v2"
                else {"inspected": False, "reason": "not_fairy_tale_pipeline"}
            )
            # Retry once before accepting a damaged WAV. This keeps the retry scoped
            # to the single page and prevents a silent page entering ffmpeg.
            if quality.get("inspected") and not quality.get("valid"):
                progress(
                    "analyzing",
                    "info",
                    f"第 {page.page_no}/{total_pages} 页配音检测到异常静音，正在重试一次",
                    {"project_id": project_id, "page_id": page.page_id, "audio_quality": quality},
                )
                audio = _invoke_tts_provider(provider, page.tts_text, voice, effective_speed, narration_prompt)
                quality = inspect_wav_silence(audio.audio_bytes)
                if quality.get("inspected") and not quality.get("valid"):
                    raise TtsGenerationError(f"配音质量检查未通过：{quality}")
            audio_dir = f"{prefix}/audio" if prefix else "audio"
            stored = write_project_file(
                project_id, f"{audio_dir}/page-{page.page_no:02d}{audio.extension}", audio.audio_bytes
            )
            asset = create_picturebook_asset(
                session,
                project_id=project_id,
                page_id=page.page_id,
                asset_type=AssetType.AUDIO,
                path=str(stored.path),
                mime_type=audio.mime_type,
                provider="tts_provider",
                prompt=page.tts_text,
                metadata={
                    "voice": voice,
                    "speed": effective_speed,
                    "duration_ms": audio.duration_ms,
                    "voice_prompt": narration_prompt,
                    "generation_mode": project.generation_mode,
                    "audio_quality": quality,
                },
            )
            page.audio_asset_id = asset.asset_id
            page.duration_ms = audio.duration_ms
            page.status = PageStatus.AUDIO_READY.value
            summary.generated += 1
            summary.asset_ids.append(asset.asset_id)
            progress(
                "analyzing",
                "success",
                f"第 {page.page_no}/{total_pages} 页配音已保存",
                {"project_id": project_id, "page_id": page.page_id, "asset_id": asset.asset_id},
            )
        except (TtsGenerationError, ValueError, OSError) as exc:
            page.status = PageStatus.FAILED.value
            page.data = dict(page.data or {}, tts_error=str(exc))
            summary.failed += 1
            summary.failed_pages.append(page.page_no)
            progress(
                "analyzing",
                "error",
                f"第 {page.page_no}/{total_pages} 页配音失败：{exc}",
                {"project_id": project_id, "page_id": page.page_id, "error": str(exc)},
            )
    if summary.generated:
        project.status = ProjectStatus.AUDIO_READY.value
    session.flush()
    return summary


def _coerce_production_snapshot(
    language: str,
    config_snapshot: ProductionConfigSnapshot | dict,
) -> ProductionConfigSnapshot:
    if isinstance(config_snapshot, ProductionConfigSnapshot):
        return config_snapshot
    return normalize_delivery_config(language, config_snapshot)


def _require_delivery_variant(
    session,
    *,
    project_id: str,
    delivery_variant_id: str,
) -> PicturebookDeliveryVariant:
    variant = session.execute(
        select(PicturebookDeliveryVariant).where(PicturebookDeliveryVariant.delivery_variant_id == delivery_variant_id)
    ).scalar_one_or_none()
    if variant is None or variant.project_id != project_id:
        raise ValueError("delivery variant 不存在")
    return variant


def _source_segment_context(
    session,
    *,
    segment_id: str,
) -> dict[str, object] | None:
    segment = session.execute(
        select(FairyTaleNarrativeSegment).where(FairyTaleNarrativeSegment.segment_id == segment_id)
    ).scalar_one_or_none()
    if segment is None:
        return None
    panel = session.execute(
        select(FairyTaleComicPanel).where(FairyTaleComicPanel.panel_id == segment.panel_id)
    ).scalar_one()
    page = session.execute(
        select(FairyTaleComicPage).where(FairyTaleComicPage.comic_page_id == panel.comic_page_id)
    ).scalar_one()
    visual = session.execute(
        select(FairyTaleVisualVersion).where(FairyTaleVisualVersion.visual_version_id == page.visual_version_id)
    ).scalar_one()
    episode = session.execute(
        select(StoryEpisodeRecord).where(StoryEpisodeRecord.episode_id == page.episode_id)
    ).scalar_one()
    adaptation = session.execute(
        select(StoryAdaptationRecord).where(StoryAdaptationRecord.adaptation_id == episode.adaptation_id)
    ).scalar_one()
    return {
        "segment_id": segment.segment_id,
        "source_segment_id": segment.source_segment_id or segment.segment_id,
        "page_id": page.comic_page_id,
        "page_no": page.page_no,
        "panel_id": panel.panel_id,
        "panel_no": panel.panel_no,
        "episode_id": episode.episode_id,
        "episode_no": episode.episode_no,
        "adaptation_id": adaptation.adaptation_id,
        "visual_version_id": visual.visual_version_id,
        "text": segment.tts_text_en,
        "subtitle_text": segment.subtitle_en,
        "duration_ms": segment.duration_ms,
        "localized_row": None,
        "source_segment": segment,
    }


def resolve_fairy_tale_variant_segment(
    session,
    *,
    project_id: str,
    delivery_variant_id: str,
    segment_id: str,
) -> dict[str, object]:
    variant = _require_delivery_variant(
        session,
        project_id=project_id,
        delivery_variant_id=delivery_variant_id,
    )
    if variant.narration_revision_id:
        revised = session.execute(
            select(PicturebookNarrationRevisionSegment).where(
                PicturebookNarrationRevisionSegment.revision_segment_id == segment_id,
                PicturebookNarrationRevisionSegment.narration_revision_id == variant.narration_revision_id,
            )
        ).scalar_one_or_none()
        if revised is None:
            raise ValueError(f"修订旁白片段 {segment_id} 不存在")
        source = _source_segment_context(session, segment_id=revised.source_segment_id)
        if source is None:
            raise ValueError(f"修订旁白片段 {segment_id} 缺少确认分镜映射")
        source.update(
            {
                "segment_id": revised.revision_segment_id,
                "source_segment_id": revised.source_segment_id,
                "text": revised.spoken_text,
                "subtitle_text": revised.subtitle_text,
                "language": variant.language,
                "audio_asset_id": None,
                "sequence_no": revised.sequence_no,
                "localized_row": None,
                "revision_segment": revised,
                "revision_speed": session.execute(
                    select(PicturebookNarrationRevision.speed).where(
                        PicturebookNarrationRevision.narration_revision_id == variant.narration_revision_id
                    )
                ).scalar_one(),
            }
        )
        return source
    localized = session.execute(
        select(PicturebookLocalizedSegment).where(
            PicturebookLocalizedSegment.segment_id == segment_id,
            PicturebookLocalizedSegment.delivery_variant_id == delivery_variant_id,
        )
    ).scalar_one_or_none()
    if localized is not None:
        source_segment_id = str(localized.source_segment_id or localized.segment_id)
        source = _source_segment_context(session, segment_id=source_segment_id)
        if source is None:
            raise ValueError(f"localized segment {segment_id} 缺少 source_segment_id")
        source["segment_id"] = localized.segment_id
        source["source_segment_id"] = source_segment_id
        source["text"] = localized.text
        source["subtitle_text"] = localized.subtitle_text
        source["duration_ms"] = localized.duration_ms
        source["localized_row"] = localized
        source["language"] = localized.language
        source["audio_asset_id"] = localized.audio_asset_id
        source["sequence_no"] = localized.sequence_no
        return source

    source = _source_segment_context(session, segment_id=segment_id)
    if source is None:
        raise ValueError(f"segment {segment_id} 不存在")
    if variant.language != "en":
        raise ValueError(f"delivery variant {delivery_variant_id} 缺少 localized segment {segment_id}")
    source["language"] = "en"
    source["audio_asset_id"] = None
    source["sequence_no"] = (
        int(source["page_no"]) * 1000
        + int(source["panel_no"]) * 100
        + int(
            session.execute(
                select(FairyTaleNarrativeSegment.segment_no).where(FairyTaleNarrativeSegment.segment_id == segment_id)
            ).scalar_one()
        )
    )
    return source


def _find_variant_audio_asset(
    session,
    *,
    project_id: str,
    delivery_variant_id: str,
    segment_id: str,
    source_segment_id: str,
) -> PicturebookAsset | None:
    variant = _require_delivery_variant(
        session,
        project_id=project_id,
        delivery_variant_id=delivery_variant_id,
    )
    localized = session.execute(
        select(PicturebookLocalizedSegment).where(
            PicturebookLocalizedSegment.segment_id == segment_id,
            PicturebookLocalizedSegment.delivery_variant_id == delivery_variant_id,
        )
    ).scalar_one_or_none()
    if localized is not None and localized.audio_asset_id:
        asset = session.execute(
            select(PicturebookAsset).where(PicturebookAsset.asset_id == localized.audio_asset_id)
        ).scalar_one_or_none()
        if asset is not None:
            return asset
    assets = (
        session.execute(
            select(PicturebookAsset)
            .where(PicturebookAsset.project_id == project_id)
            .where(PicturebookAsset.asset_type == AssetType.AUDIO.value)
            .order_by(PicturebookAsset.id.desc())
        )
        .scalars()
        .all()
    )
    source_variant_id = str((variant.asset_reuse_policy_json or {}).get("source_variant_id") or "")
    allowed_variant_ids = {delivery_variant_id}
    pending_variant_ids = [source_variant_id, variant.base_variant_id]
    while pending_variant_ids:
        candidate_id = str(pending_variant_ids.pop() or "")
        if not candidate_id or candidate_id in allowed_variant_ids:
            continue
        allowed_variant_ids.add(candidate_id)
        candidate = session.execute(
            select(PicturebookDeliveryVariant).where(PicturebookDeliveryVariant.delivery_variant_id == candidate_id)
        ).scalar_one_or_none()
        if candidate is not None:
            pending_variant_ids.extend(
                [
                    str((candidate.asset_reuse_policy_json or {}).get("source_variant_id") or ""),
                    candidate.base_variant_id,
                ]
            )
    for asset in assets:
        metadata = asset.asset_metadata or {}
        if str(metadata.get("delivery_variant_id") or "") not in allowed_variant_ids:
            continue
        if metadata.get("localized_segment_id") == segment_id:
            return asset
        if metadata.get("segment_id") == source_segment_id:
            return asset
    return None


def list_fairy_tale_variant_segments(
    session,
    *,
    project_id: str,
    delivery_variant_id: str,
    episode_id: str,
) -> list[dict[str, object]]:
    variant = _require_delivery_variant(
        session,
        project_id=project_id,
        delivery_variant_id=delivery_variant_id,
    )
    page_rows = (
        session.execute(
            select(FairyTaleComicPage)
            .where(FairyTaleComicPage.episode_id == episode_id)
            .order_by(FairyTaleComicPage.page_no.asc(), FairyTaleComicPage.id.asc())
        )
        .scalars()
        .all()
    )
    page_ids = [page.comic_page_id for page in page_rows]
    localized_rows = (
        session.execute(
            select(PicturebookLocalizedSegment)
            .where(PicturebookLocalizedSegment.delivery_variant_id == delivery_variant_id)
            .where(PicturebookLocalizedSegment.page_id.in_(page_ids or [""]))
            .order_by(PicturebookLocalizedSegment.sequence_no.asc(), PicturebookLocalizedSegment.id.asc())
        )
        .scalars()
        .all()
    )
    revision_rows = []
    if variant.narration_revision_id:
        revision_rows = (
            session.execute(
                select(PicturebookNarrationRevisionSegment)
                .where(PicturebookNarrationRevisionSegment.narration_revision_id == variant.narration_revision_id)
                .order_by(PicturebookNarrationRevisionSegment.sequence_no)
            )
            .scalars()
            .all()
        )
    if revision_rows:
        items = [
            resolve_fairy_tale_variant_segment(
                session,
                project_id=project_id,
                delivery_variant_id=delivery_variant_id,
                segment_id=row.revision_segment_id,
            )
            for row in revision_rows
        ]
    elif localized_rows:
        items = [
            resolve_fairy_tale_variant_segment(
                session,
                project_id=project_id,
                delivery_variant_id=delivery_variant_id,
                segment_id=row.segment_id,
            )
            for row in localized_rows
        ]
    else:
        if variant.language != "en":
            raise ValueError(f"delivery variant {delivery_variant_id} 缺少 episode {episode_id} localized segments")
        items = []
        for page in page_rows:
            panels = (
                session.execute(
                    select(FairyTaleComicPanel)
                    .where(FairyTaleComicPanel.comic_page_id == page.comic_page_id)
                    .order_by(FairyTaleComicPanel.panel_no.asc(), FairyTaleComicPanel.id.asc())
                )
                .scalars()
                .all()
            )
            for panel in panels:
                segments = (
                    session.execute(
                        select(FairyTaleNarrativeSegment)
                        .where(FairyTaleNarrativeSegment.panel_id == panel.panel_id)
                        .order_by(FairyTaleNarrativeSegment.segment_no.asc(), FairyTaleNarrativeSegment.id.asc())
                    )
                    .scalars()
                    .all()
                )
                for segment in segments:
                    items.append(
                        resolve_fairy_tale_variant_segment(
                            session,
                            project_id=project_id,
                            delivery_variant_id=delivery_variant_id,
                            segment_id=segment.segment_id,
                        )
                    )
    for item in items:
        audio_asset = _find_variant_audio_asset(
            session,
            project_id=project_id,
            delivery_variant_id=delivery_variant_id,
            segment_id=str(item["segment_id"]),
            source_segment_id=str(item["source_segment_id"]),
        )
        item["audio_asset"] = audio_asset
        item["audio_path"] = audio_asset.path if audio_asset is not None else None
        duration_ms = (audio_asset.asset_metadata or {}).get("duration_ms") if audio_asset is not None else None
        item["duration_ms"] = int(duration_ms or item.get("duration_ms") or 0)
    return items


def generate_fairy_tale_tts_segment_node(
    session,
    *,
    project_id: str,
    delivery_variant_id: str,
    segment_id: str,
    config_snapshot: ProductionConfigSnapshot | dict,
    output_relative_dir: str,
    idempotency_key: str,
    provider: TtsProvider | None = None,
) -> dict[str, object]:
    variant = _require_delivery_variant(
        session,
        project_id=project_id,
        delivery_variant_id=delivery_variant_id,
    )
    snapshot = _coerce_production_snapshot(variant.language, config_snapshot)
    segment = resolve_fairy_tale_variant_segment(
        session,
        project_id=project_id,
        delivery_variant_id=delivery_variant_id,
        segment_id=segment_id,
    )
    node_key = f"tts_segment:{segment['episode_id']}:{segment_id}"
    reused = find_reusable_asset(
        session,
        idempotency_key,
        delivery_variant_id=delivery_variant_id,
    )
    if reused is not None:
        localized = segment.get("localized_row")
        duration_ms = int((reused.asset_metadata or {}).get("duration_ms") or segment.get("duration_ms") or 0)
        if localized is not None:
            localized.audio_asset_id = reused.asset_id
            localized.duration_ms = duration_ms or localized.duration_ms
            localized.status = "succeeded"
        else:
            source_segment = segment.get("source_segment")
            if source_segment is not None:
                source_segment.duration_ms = duration_ms or source_segment.duration_ms
        report = record_fairy_tale_production_node_report(
            session,
            delivery_variant_id=delivery_variant_id,
            episode_no=int(segment["episode_no"]),
            node_type="tts_segment",
            node_key=node_key,
            artifact_ids=[reused.asset_id],
            reused_asset_ids=[reused.asset_id],
            output_paths={"audio": reused.path},
        )
        return {
            "status": report["status"],
            "artifact_ids": [reused.asset_id],
            "reused_asset_ids": [reused.asset_id],
            "output_paths": {"audio": reused.path},
            "report": report,
        }

    project = get_picturebook_project(session, project_id)
    if project is None:
        raise ValueError("绘本项目不存在")
    provider = provider or _default_tts_provider
    speed = float(segment.get("revision_speed") or snapshot.voice.speed)
    voice = snapshot.voice.voice
    _, narration_prompt = _resolve_tts_context(project, speed)
    if str(segment["language"]).strip().lower() == "zh":
        narration_prompt = fairy_tale_narration_prompt("zh")
    if session.new or session.dirty or session.deleted:
        # Release SQLite's write lock before waiting on the provider, so
        # parallel narration clips and page images can record their results.
        session.commit()
    audio = _invoke_tts_provider(
        provider,
        str(segment["text"]),
        voice,
        speed,
        narration_prompt,
    )
    prefix = output_relative_dir.strip("/")
    stored = write_project_file(
        project_id,
        f"{prefix}/audio/{segment_id}{audio.extension}" if prefix else f"audio/{segment_id}{audio.extension}",
        audio.audio_bytes,
    )
    metadata = comic_asset_metadata(
        adaptation_id=str(segment["adaptation_id"]),
        visual_version_id=str(segment["visual_version_id"]),
        comic_page_id=str(segment["page_id"]),
        panel_id=str(segment["panel_id"]),
        segment_id=str(segment["source_segment_id"]),
        episode_id=str(segment["episode_id"]),
        delivery_variant_id=delivery_variant_id,
        localized_segment_id=str(segment["segment_id"]),
        language=str(segment["language"]),
        duration_ms=audio.duration_ms,
        voice=voice,
        speed=speed,
        output_relative_dir=prefix,
        idempotency_key=idempotency_key,
    )
    for attempt in range(_SQLITE_WRITE_RETRY_ATTEMPTS):
        try:
            asset = create_picturebook_asset(
                session,
                project_id=project_id,
                asset_type=AssetType.AUDIO,
                path=str(stored.path),
                mime_type=audio.mime_type,
                provider="tts_provider",
                prompt=str(segment["text"]),
                metadata=metadata,
            )
            persisted_segment = resolve_fairy_tale_variant_segment(
                session,
                project_id=project_id,
                delivery_variant_id=delivery_variant_id,
                segment_id=segment_id,
            )
            localized = persisted_segment.get("localized_row")
            if localized is not None:
                localized.audio_asset_id = asset.asset_id
                localized.duration_ms = audio.duration_ms
                localized.status = "succeeded"
            else:
                source_segment = persisted_segment.get("source_segment")
                if source_segment is not None:
                    source_segment.duration_ms = audio.duration_ms
            report = record_fairy_tale_production_node_report(
                session,
                delivery_variant_id=delivery_variant_id,
                episode_no=int(segment["episode_no"]),
                node_type="tts_segment",
                node_key=node_key,
                artifact_ids=[asset.asset_id],
                reused_asset_ids=[],
                output_paths={"audio": str(stored.path)},
            )
            break
        except OperationalError as exc:
            if attempt == _SQLITE_WRITE_RETRY_ATTEMPTS - 1 or not _is_retryable_sqlite_write_lock(session, exc):
                raise
            # The audio is already on disk. Roll back just the short persistence
            # transaction before retrying, without sending another TTS request.
            session.rollback()
            time.sleep(_SQLITE_WRITE_RETRY_DELAY_SECONDS * (attempt + 1))
    return {
        "status": report["status"],
        "artifact_ids": [asset.asset_id],
        "reused_asset_ids": [],
        "output_paths": {"audio": str(stored.path)},
        "report": report,
    }
