from datetime import UTC, datetime

from taletoon.db.models import (
    LocalVideoAnalysisRun,
    ModelSetting,
)

# ----------------------------------------------------------------- model settings


def get_model_setting(session, model_type: str) -> ModelSetting | None:
    """Fetch one persisted model-config row by type ('text' or 'multimodal')."""
    return session.query(ModelSetting).filter_by(model_type=model_type).one_or_none()


def upsert_model_setting(
    session,
    *,
    model_type: str,
    provider: str,
    base_url: str,
    model_name: str,
    enabled: bool,
    capabilities_json: dict | None = None,
    strategy_json: dict | None = None,
    has_api_key: bool = False,
) -> ModelSetting:
    """Upsert one model-config row. Only ``has_api_key`` is stored — never the key."""
    row = get_model_setting(session, model_type)
    if row is None:
        row = ModelSetting(
            model_type=model_type,
            provider=provider,
            base_url=base_url,
            model_name=model_name,
            enabled=enabled,
            capabilities_json=capabilities_json or {},
            strategy_json=strategy_json or {},
            has_api_key=has_api_key,
        )
        session.add(row)
        session.flush()
        return row

    row.provider = provider
    row.base_url = base_url
    row.model_name = model_name
    row.enabled = enabled
    row.capabilities_json = capabilities_json or {}
    row.strategy_json = strategy_json or {}
    row.has_api_key = has_api_key
    session.flush()
    return row


def update_model_test_status(
    session,
    *,
    model_type: str,
    status: str,
    error: str | None,
) -> ModelSetting | None:
    """Record the outcome of a model connectivity test (ok/fail + error message)."""
    row = get_model_setting(session, model_type)
    if row is None:
        return None
    row.last_tested_at = datetime.now(UTC)
    row.last_test_status = status
    row.last_test_error = error
    session.flush()
    return row


# ----------------------------------------------------------------- multimodal analyses


# ----------------------------------------------------------------- local video analysis runs


def create_local_video_analysis_run(
    session,
    *,
    run_id: str,
    source_platform: str | None,
    source_title: str | None,
    source_note: str | None,
    tags: list[str],
    original_filename: str,
    mime_type: str,
    file_size_bytes: int,
    base64_size_bytes: int,
    local_video_path: str | None,
    retain_video: bool,
    model_provider: str,
    model_name: str,
    fps: float,
    media_resolution: str,
    analysis_mode: str,
) -> LocalVideoAnalysisRun:
    """Create a pending local video analysis run row (caller commits)."""
    row = LocalVideoAnalysisRun(
        run_id=run_id,
        source_platform=source_platform,
        source_title=source_title,
        source_note=source_note,
        tags_json=tags,
        original_filename=original_filename,
        mime_type=mime_type,
        file_size_bytes=file_size_bytes,
        base64_size_bytes=base64_size_bytes,
        local_video_path=local_video_path,
        retain_video=retain_video,
        model_provider=model_provider,
        model_name=model_name,
        fps=fps,
        media_resolution=media_resolution,
        analysis_mode=analysis_mode,
        analysis_status="pending",
        parse_status="pending",
    )
    session.add(row)
    session.flush()
    return row


def update_local_video_analysis_run(session, run_id: str, **values) -> LocalVideoAnalysisRun:
    """Patch a local video analysis run by run_id (caller commits)."""
    row = get_local_video_analysis_run(session, run_id)
    if row is None:
        raise ValueError(f"Local video analysis run not found: {run_id}")
    for key, value in values.items():
        setattr(row, key, value)
    session.flush()
    return row


def get_local_video_analysis_run(session, run_id: str) -> LocalVideoAnalysisRun | None:
    return session.query(LocalVideoAnalysisRun).filter_by(run_id=run_id).one_or_none()


def list_local_video_analysis_runs(
    session,
    *,
    limit: int = 20,
    offset: int = 0,
) -> list[LocalVideoAnalysisRun]:
    return (
        session.query(LocalVideoAnalysisRun)
        .order_by(LocalVideoAnalysisRun.created_at.desc(), LocalVideoAnalysisRun.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
