from __future__ import annotations


def _unique_non_empty(values: list[str]) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = value.strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        ordered.append(normalized)
    return ordered


def _available_sources(sources: list[dict]) -> list[dict]:
    return [source for source in sources if source.get("available")]


def _source_status(source: dict) -> str:
    return str(source.get("analysis_status") or source.get("status") or "")


def _select_primary_source(sources: list[dict], primary_source_id: str | None, warnings: list[str]) -> dict:
    available = _available_sources(sources)
    if not available:
        warnings.append("no usable source reports available")
        return {}
    if primary_source_id:
        for source in available:
            if source.get("run_id") == primary_source_id:
                return source
        warnings.append(f"primary source unavailable: {primary_source_id}")
    return available[-1]


def _collect_warnings(sources: list[dict]) -> list[str]:
    warnings: list[str] = []
    for source in sources:
        run_id = source.get("run_id", "unknown")
        status = _source_status(source)
        if status == "failed":
            detail = source.get("error_message") or "unknown error"
            warnings.append(f"source {run_id} failed: {detail}")
        elif status == "partial_success":
            warnings.append(f"source {run_id} partial report available")
        elif source.get("is_empty"):
            warnings.append(f"source {run_id} empty report")
    style_summaries = _unique_non_empty(
        [str(source.get("style_summary") or "") for source in _available_sources(sources)]
    )
    if len(style_summaries) > 1:
        warnings.append(f"visual style conflict: {', '.join(style_summaries)}")
    for source in _available_sources(sources):
        prompts = " ".join(
            str(source.get("generation_assets", {}).get(field) or "")
            for field in ("character_prompt", "video_generation_prompt", "cover_prompt", "voice_prompt")
        ).lower()
        risky_terms = ("exact face", "exact voice", "exact room", "exact outfit", "logo", "watermark")
        if any(term in prompts for term in risky_terms):
            warnings.append(f"source {source.get('run_id', 'unknown')} contains copy-risk prompt details")
    return warnings


def _sanitize_source_report(source: dict) -> dict:
    return {
        "run_id": source.get("run_id"),
        "title": source.get("title"),
        "status": _source_status(source),
        "parse_status": source.get("parse_status"),
        "report_path": source.get("report_path"),
        "created_at": source.get("created_at"),
        "available": bool(source.get("available")),
        "is_empty": bool(source.get("is_empty")),
        "is_partial": bool(source.get("is_partial")),
    }


def _build_common_patterns(sources: list[dict]) -> dict:
    available = _available_sources(sources)
    delivery_patterns = _unique_non_empty(
        [_abstract_delivery_style(str(source.get("audio_style", {}).get("voice") or "")) for source in available]
    )
    tempo_patterns = _unique_non_empty([str(source.get("audio_style", {}).get("tempo") or "") for source in available])
    return {
        "style_summaries": _unique_non_empty([str(source.get("style_summary") or "") for source in available]),
        "core_templates": _unique_non_empty(
            [str(source.get("summary", {}).get("core_template") or "") for source in available]
        ),
        "delivery_patterns": delivery_patterns,
        "tempo_patterns": tempo_patterns,
    }


def _is_prompt_like_visual_key(key: str) -> bool:
    normalized = key.strip().lower()
    if not normalized:
        return False
    blocked_tokens = ("prompt", "raw_", "reference_")
    return any(token in normalized for token in blocked_tokens)


def _sanitize_visual_style_value(value):
    if isinstance(value, dict):
        sanitized: dict = {}
        for key, nested_value in value.items():
            if _is_prompt_like_visual_key(str(key)):
                continue
            cleaned_value = _sanitize_visual_style_value(nested_value)
            if cleaned_value not in ("", None, [], {}):
                sanitized[key] = cleaned_value
        return sanitized
    if isinstance(value, list):
        sanitized_list = [_sanitize_visual_style_value(item) for item in value]
        return [item for item in sanitized_list if item not in ("", None, [], {})]
    return value


def _build_primary_style(primary_source: dict) -> dict:
    if not primary_source:
        return {}
    visual_style = _sanitize_visual_style_value(dict(primary_source.get("visual_style") or {}))
    return {
        "run_id": primary_source.get("run_id"),
        "title": primary_source.get("title"),
        "style_summary": primary_source.get("style_summary", ""),
        "visual_style": visual_style,
    }


def _split_template_beats(core_template: str) -> list[str]:
    normalized = core_template.replace("→", "->")
    return _unique_non_empty([part for part in normalized.split("->")])


def _build_story_patterns(primary_source: dict) -> dict:
    if not primary_source:
        return {}
    summary = dict(primary_source.get("summary") or {})
    storyboard = dict(primary_source.get("storyboard") or {})
    core_template = str(summary.get("core_template") or "")
    narrative_beats = _split_template_beats(core_template)
    beat_count = len(storyboard.get("shots") or []) or len(narrative_beats)
    return {
        "core_template": core_template,
        "narrative_beats": narrative_beats,
        "beat_count": beat_count,
    }


def _build_generation_constraints() -> dict:
    forbidden_elements = [
        "no_exact_character",
        "no_exact_voice",
        "no_logo_or_watermark",
        "no_exact_room_or_outfit",
        "no_exact_shot_sequence",
    ]
    return {
        "adaptation_rule": "只允许改编结构与抽象风格，不允许照搬具体人物、声音、场景、logo、水印或完整镜头序列。",
        "forbidden_elements": forbidden_elements,
        "negative_prompt": (
            "No copied face, voice, watermark, logo, exact room, exact outfit, or exact shot sequence."
        ),
    }


def _abstract_delivery_style(voice: str) -> str:
    normalized = voice.strip().lower()
    if not normalized:
        return ""

    tone = ""
    for candidate in ("gentle", "soft", "calm", "warm", "playful", "energetic"):
        if candidate in normalized:
            tone = candidate
            break

    if "narrator" in normalized or "narration" in normalized:
        return f"{tone} narration".strip() if tone else "narration-led delivery"
    if any(role in normalized for role in ("teacher", "guide", "parent")):
        return f"{tone} guided delivery".strip() if tone else "guided delivery"
    return f"{tone} spoken delivery".strip() if tone else "original spoken delivery"


def _build_audio_pattern(primary_source: dict) -> dict:
    if not primary_source:
        return {}

    audio_style = dict(primary_source.get("audio_style") or {})
    pattern: dict[str, str | bool] = {}

    delivery_style = _abstract_delivery_style(str(audio_style.get("voice") or ""))
    if delivery_style:
        pattern["delivery_style"] = delivery_style

    tempo = str(audio_style.get("tempo") or "").strip()
    if tempo:
        pattern["tempo"] = tempo

    if pattern:
        pattern["voice_rule"] = "use an original voice, not the reference speaker"
    return pattern


def aggregate_story_sources(sources: list[dict], primary_source_id: str | None) -> dict:
    warnings = _collect_warnings(sources)
    primary_source = _select_primary_source(sources, primary_source_id, warnings)
    return {
        "source_reports": [_sanitize_source_report(source) for source in sources],
        "common_patterns": _build_common_patterns(sources),
        "primary_style": _build_primary_style(primary_source),
        "story_patterns": _build_story_patterns(primary_source),
        "audio_pattern": _build_audio_pattern(primary_source),
        "generation_constraints": _build_generation_constraints(),
        "warnings": warnings,
    }
