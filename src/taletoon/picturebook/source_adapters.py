from __future__ import annotations

from collections.abc import Iterable

from taletoon.db.models import LocalVideoAnalysisRun


def _ordered_unique(values: Iterable[str]) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value not in seen:
            seen.add(value)
            ordered.append(value)
    return ordered


def _is_empty_source(
    *, summary: dict, storyboard: dict, visual_style: dict, audio_style: dict, generation_assets: dict
) -> bool:
    return not any((summary, storyboard, visual_style, audio_style, generation_assets))


def _normalize_local_video_row(row: LocalVideoAnalysisRun) -> dict:
    summary = dict(row.summary_json or {})
    storyboard = dict(row.storyboard_json or {})
    visual_style = dict(row.visual_style_json or {})
    audio_style = dict(row.audio_style_json or {})
    generation_assets = dict(row.generation_assets_json or {})
    style_summary = visual_style.get("style_summary") or row.source_title or row.original_filename or ""
    is_empty = _is_empty_source(
        summary=summary,
        storyboard=storyboard,
        visual_style=visual_style,
        audio_style=audio_style,
        generation_assets=generation_assets,
    )
    is_partial = row.analysis_status == "partial_success"
    is_success_like = row.analysis_status in {"success", "partial_success"}
    available = is_success_like and not is_empty
    return {
        "run_id": row.run_id,
        "title": row.source_title or row.original_filename,
        "source_platform": row.source_platform,
        "analysis_status": row.analysis_status,
        "parse_status": row.parse_status,
        "report_path": row.report_path,
        "created_at": row.created_at.isoformat() if row.created_at else "",
        "summary": summary,
        "storyboard": storyboard,
        "visual_style": visual_style,
        "audio_style": audio_style,
        "generation_assets": generation_assets,
        "style_summary": style_summary,
        "available": available,
        "is_empty": is_empty,
        "is_partial": is_partial,
        "error_message": row.error_message,
    }


def load_local_video_templates(session, run_ids: list[str]) -> list[dict]:
    ordered_run_ids = _ordered_unique(run_id for run_id in run_ids if run_id)
    if not ordered_run_ids:
        return []

    rows = session.query(LocalVideoAnalysisRun).filter(LocalVideoAnalysisRun.run_id.in_(ordered_run_ids)).all()
    rows_by_run_id = {row.run_id: row for row in rows}
    missing_run_ids = [run_id for run_id in ordered_run_ids if run_id not in rows_by_run_id]
    if missing_run_ids:
        raise ValueError(f"本地视频拆解记录不存在: {', '.join(missing_run_ids)}")
    return [_normalize_local_video_row(rows_by_run_id[run_id]) for run_id in ordered_run_ids]


def list_available_local_video_templates(session, *, limit: int = 20, offset: int = 0) -> dict:
    rows = (
        session.query(LocalVideoAnalysisRun)
        .order_by(LocalVideoAnalysisRun.created_at.desc(), LocalVideoAnalysisRun.id.desc())
        .all()
    )
    rows_by_run_id = {row.run_id: row for row in rows}
    available_sources = [_normalize_local_video_row(row) for row in rows]
    available_sources = [source for source in available_sources if source.get("available")]
    selected = available_sources[offset : offset + limit]
    return {
        "total": len(available_sources),
        "sources": [
            {
                "run_id": source["run_id"],
                "display_name": source["title"] or source["run_id"],
                "title": source["title"] or source["run_id"],
                "filename": rows_by_run_id[source["run_id"]].original_filename,
                "status": source["analysis_status"],
                "parse_status": source["parse_status"],
                "created_at": source["created_at"],
                "report_path": source["report_path"],
            }
            for source in selected
        ],
    }


def load_local_video_template(session, run_id: str | None) -> dict | None:
    if not run_id:
        return None
    source = load_local_video_templates(session, [run_id])[0]
    return {
        "style_summary": source["style_summary"],
        "storyboard": source["storyboard"],
        "audio_style": source["audio_style"],
    }
