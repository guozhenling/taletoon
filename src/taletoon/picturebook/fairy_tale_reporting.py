"""童话漫画 v2 报告与产物组织。

总报告 + 单集报告 + manifest。输出目录按 项目/改编版本/剧集 组织，不覆盖旧版本产物。
所有路径位于项目输出根目录内。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy import update
from sqlalchemy.orm import Session

from taletoon.db.models import PicturebookDeliveryVariant
from taletoon.picturebook.fairy_tale_catalog import get_fairy_tale_source
from taletoon.picturebook.fairy_tale_repositories import (
    get_adaptation_by_id,
    list_episodes,
    list_frames,
    serialize_adaptation,
)
from taletoon.picturebook.fairy_tale_service import estimate_costs
from taletoon.picturebook.storage import get_picturebook_output_root


def _adaptation_dir(project_id: str, version: int) -> Path:
    root = get_picturebook_output_root().resolve()
    out = (root / project_id / f"v{version}").resolve()
    if root not in out.parents and out != root:
        raise ValueError("Invalid fairy-tale output path")
    out.mkdir(parents=True, exist_ok=True)
    return out


def _chapter_output_scope(source_id: str | None) -> str | None:
    normalized = str(source_id or "").strip()
    if normalized.startswith("odyssey-"):
        return normalized
    return None


def _adaptation_base_dir(project_id: str, version: int, source_id: str | None = None) -> Path:
    base = _adaptation_dir(project_id, version)
    chapter_scope = _chapter_output_scope(source_id)
    if chapter_scope is None:
        return base
    scoped = (base / chapter_scope).resolve()
    if base not in scoped.parents and scoped != base:
        raise ValueError("Invalid fairy-tale scoped output path")
    scoped.mkdir(parents=True, exist_ok=True)
    return scoped


def _episode_dir(project_id: str, version: int, episode_no: int, *, source_id: str | None = None) -> Path:
    base = _adaptation_base_dir(project_id, version, source_id)
    ep = (base / f"ep{episode_no}").resolve()
    ep.mkdir(parents=True, exist_ok=True)
    return ep


def _episode_manifest_key(episode_no: int, chapter_run_id: str | None = None) -> str:
    normalized = str(chapter_run_id or "").strip()
    if not normalized:
        return str(episode_no)
    return f"{episode_no}|chapter_run_id={normalized}"


def _parse_episode_manifest_key(key: str) -> tuple[int | None, str | None]:
    prefix, marker, suffix = str(key).partition("|chapter_run_id=")
    episode_no = int(prefix) if prefix.isdigit() else None
    chapter_run_id = suffix or None if marker else None
    return episode_no, chapter_run_id


def get_episode_manifest_entry(
    manifest: dict[str, Any] | None,
    episode_no: int,
    *,
    chapter_run_id: str | None = None,
) -> dict[str, Any]:
    """Return a chapter-scoped episode entry, with legacy-key compatibility."""
    episodes = dict((manifest or {}).get("episodes") or {})
    normalized_chapter_run_id = str(chapter_run_id or "").strip()
    if normalized_chapter_run_id:
        scoped = episodes.get(_episode_manifest_key(episode_no, normalized_chapter_run_id))
        if scoped is not None:
            return dict(scoped or {})
    return dict(episodes.get(str(episode_no)) or {})


def _variant_series_identity(variant: PicturebookDeliveryVariant) -> dict[str, Any] | None:
    policy = dict(variant.asset_reuse_policy_json or {})
    if not policy.get("series_chapter") and not policy.get("chapter_run_id"):
        return None
    return policy


def record_fairy_tale_production_node_report(
    session: Session,
    *,
    delivery_variant_id: str,
    episode_no: int,
    chapter_run_id: str | None = None,
    node_type: str,
    node_key: str | None = None,
    status: str = "succeeded",
    artifact_ids: list[str] | None = None,
    reused_asset_ids: list[str] | None = None,
    output_paths: dict[str, str] | None = None,
    errors: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    # Page images and narration now finish in parallel, and each one rewrites
    # this whole report. Take the row's write lock *before* reading it (a
    # no-op UPDATE; SQLite holds the lock until the caller commits, Postgres
    # locks the row), then read the latest committed report, so concurrent
    # updates queue instead of overwriting each other.
    session.execute(
        update(PicturebookDeliveryVariant)
        .where(PicturebookDeliveryVariant.delivery_variant_id == delivery_variant_id)
        .values(output_manifest_json=PicturebookDeliveryVariant.output_manifest_json)
        .execution_options(synchronize_session=False)
    )
    variant = (
        session.query(PicturebookDeliveryVariant)
        .populate_existing()
        .filter_by(delivery_variant_id=delivery_variant_id)
        .one_or_none()
    )
    if variant is None:
        raise ValueError("delivery variant 不存在")

    manifest = dict(variant.output_manifest_json or {})
    episodes = dict(manifest.get("episodes") or {})
    variant_identity = _variant_series_identity(variant) or {}
    effective_chapter_run_id = str(chapter_run_id or variant_identity.get("chapter_run_id") or "").strip() or None
    episode_key = _episode_manifest_key(episode_no, effective_chapter_run_id)
    episode_entry = dict(episodes.get(episode_key) or {})
    nodes = dict(episode_entry.get("nodes") or {})
    node_identity = node_type if node_type in {"subtitle_timeline", "video_compose"} else (node_key or node_type)
    existing_entry = dict(nodes.get(node_identity) or {})
    entry = {
        "node_key": node_key or existing_entry.get("node_key") or node_type,
        "node_type": node_type,
        "status": status or existing_entry.get("status") or "succeeded",
        "artifact_ids": list(existing_entry.get("artifact_ids") or [] if artifact_ids is None else artifact_ids),
        "reused_asset_ids": list(
            existing_entry.get("reused_asset_ids") or [] if reused_asset_ids is None else reused_asset_ids
        ),
        "output_paths": dict(existing_entry.get("output_paths") or {} if output_paths is None else output_paths),
        "errors": list(existing_entry.get("errors") or [] if errors is None else errors),
    }
    nodes[node_identity] = entry
    episode_entry["episode_no"] = int(episode_no)
    if effective_chapter_run_id:
        episode_entry["chapter_run_id"] = effective_chapter_run_id
    episode_entry["nodes"] = nodes
    if entry["output_paths"]:
        episode_entry["output_dir"] = str(Path(next(iter(entry["output_paths"].values()))).parent.parent)
    episode_entry["status"] = _summarize_episode_node_status(nodes.values())
    episodes[episode_key] = episode_entry
    manifest["episodes"] = episodes
    variant.output_manifest_json = manifest
    session.flush()
    return entry


def reconcile_delivery_variant_status(session: Session, delivery_variant_id: str) -> str:
    """Derive delivery readiness from every reported node and its files."""
    variant = (
        session.query(PicturebookDeliveryVariant)
        .filter_by(
            delivery_variant_id=delivery_variant_id,
        )
        .one_or_none()
    )
    if variant is None:
        raise ValueError("delivery variant 不存在")
    manifest = dict(variant.output_manifest_json or {})
    episodes = dict(manifest.get("episodes") or {})
    nodes = [
        dict(node or {}) for episode in episodes.values() for node in dict((episode or {}).get("nodes") or {}).values()
    ]
    if not nodes:
        status = "draft"
    elif any(str(node.get("status") or "").lower() in {"failed", "retryable_failed", "blocked"} for node in nodes):
        status = "failed"
    elif not all(str(node.get("status") or "").lower() in {"succeeded", "ready", "completed"} for node in nodes):
        status = "running"
    else:
        has_video = False
        has_subtitle = False
        for node in nodes:
            node_type = str(node.get("node_type") or "").lower()
            output_paths = dict(node.get("output_paths") or {})
            artifact_paths = [str(value) for value in output_paths.values()]
            if "video" in node_type:
                has_video = has_video or any(
                    Path(path).suffix.lower() == ".mp4" and Path(path).is_file() for path in artifact_paths
                )
            if "subtitle" in node_type:
                has_subtitle = has_subtitle or any(
                    Path(path).suffix.lower() in {".srt", ".vtt"} and Path(path).is_file() for path in artifact_paths
                )
        packaging_nodes = [
            node for node in nodes if str(node.get("node_type") or "") in {"channel_intro", "cover_generation"}
        ]
        packaging_ready = (
            len({str(node.get("node_type") or "") for node in packaging_nodes}) == 2 if packaging_nodes else True
        )
        status = "succeeded" if has_video and has_subtitle and packaging_ready else "running"
    variant.status = status
    manifest["status"] = status
    manifest["delivery_ready"] = status == "succeeded"
    variant.output_manifest_json = manifest
    session.flush()
    return status


def _summarize_episode_node_status(nodes: Any) -> str:
    statuses = {str((node or {}).get("status") or "") for node in nodes}
    if not statuses:
        return "pending"
    if "blocked" in statuses:
        return "blocked"
    if "retryable_failed" in statuses:
        return "retryable_failed"
    if statuses == {"succeeded"}:
        return "succeeded"
    if "running" in statuses:
        return "running"
    return sorted(statuses)[0]


def _project_delivery_variants(session: Session, project_id: str) -> list[PicturebookDeliveryVariant]:
    return (
        session.query(PicturebookDeliveryVariant)
        .filter_by(project_id=project_id)
        .order_by(PicturebookDeliveryVariant.created_at.asc(), PicturebookDeliveryVariant.id.asc())
        .all()
    )


def _delivery_variant_manifest_export(variant: PicturebookDeliveryVariant) -> dict[str, Any]:
    manifest = dict(variant.output_manifest_json or {})
    return {
        "language": variant.language,
        "status": variant.status,
        "config_hash": variant.config_hash,
        "episodes": dict(manifest.get("episodes") or {}),
        "asset_reuse_policy": dict(variant.asset_reuse_policy_json or {}),
        "error_payload": dict(variant.error_payload_json or {}) if variant.error_payload_json else None,
    }


def _variant_matches_adaptation(
    variant: PicturebookDeliveryVariant,
    *,
    adaptation_id: str | None = None,
    episode_id: str | None = None,
) -> bool:
    identity = _variant_series_identity(variant)
    if identity is None:
        return True
    if adaptation_id is not None and str(identity.get("adaptation_id") or ""):
        return str(identity.get("adaptation_id")) == adaptation_id
    if episode_id is not None and str(identity.get("episode_id") or ""):
        return str(identity.get("episode_id")) == episode_id
    return False


def _story_variant_lines(session: Session, project_id: str, *, adaptation_id: str | None = None) -> list[str]:
    lines: list[str] = []
    for variant in _project_delivery_variants(session, project_id):
        if not _variant_matches_adaptation(variant, adaptation_id=adaptation_id):
            continue
        export = _delivery_variant_manifest_export(variant)
        lines.append(
            f"- 交付版本 {variant.delivery_variant_id}（{variant.language}）：{export['status']}，config_hash={variant.config_hash}"
        )
        episodes = dict(export.get("episodes") or {})
        for episode_key in sorted(
            episodes,
            key=lambda value: (
                _parse_episode_manifest_key(str(value))[0] or 0,
                _parse_episode_manifest_key(str(value))[1] or "",
                str(value),
            ),
        ):
            episode_entry = dict(episodes.get(episode_key) or {})
            nodes = dict(episode_entry.get("nodes") or {})
            chapter_scope = str(episode_entry.get("chapter_run_id") or "").strip()
            label = f"第 {episode_entry.get('episode_no', episode_key)} 集节点"
            if chapter_scope:
                label = f"{label}（chapter_run_id={chapter_scope}）"
            lines.append(
                f"- {label}：{episode_entry.get('status', 'pending')}，output_dir={episode_entry.get('output_dir', '—')}"
            )
            for node_identity in sorted(nodes):
                node_entry = dict(nodes[node_identity] or {})
                output_desc = (
                    ", ".join(
                        f"{key}={value}" for key, value in sorted(dict(node_entry.get("output_paths") or {}).items())
                    )
                    or "—"
                )
                error_desc = (
                    "；".join(str(error.get("message") or error) for error in list(node_entry.get("errors") or []))
                    or "—"
                )
                lines.append(
                    f"- {node_identity}：{node_entry.get('status', 'pending')}，reused={list(node_entry.get('reused_asset_ids') or [])}，outputs={output_desc}，errors={error_desc}"
                )
    return lines


def _episode_variant_lines(
    session: Session,
    project_id: str,
    episode_no: int,
    *,
    adaptation_id: str | None = None,
    episode_id: str | None = None,
) -> list[str]:
    lines: list[str] = []
    for variant in _project_delivery_variants(session, project_id):
        if not _variant_matches_adaptation(variant, adaptation_id=adaptation_id, episode_id=episode_id):
            continue
        export = _delivery_variant_manifest_export(variant)
        matching_entries = []
        for episode_key, episode_entry_raw in dict(export.get("episodes") or {}).items():
            episode_entry = dict(episode_entry_raw or {})
            stored_episode_no = episode_entry.get("episode_no")
            parsed_episode_no, _ = _parse_episode_manifest_key(str(episode_key))
            candidate_episode_no = int(stored_episode_no) if stored_episode_no is not None else parsed_episode_no
            if candidate_episode_no != episode_no:
                continue
            matching_entries.append((str(episode_key), episode_entry))
        for _episode_key, episode_entry in sorted(
            matching_entries,
            key=lambda item: (
                _parse_episode_manifest_key(item[0])[0] or 0,
                _parse_episode_manifest_key(item[0])[1] or "",
                item[0],
            ),
        ):
            chapter_scope = str(episode_entry.get("chapter_run_id") or "").strip()
            label = f"- 交付版本 {variant.delivery_variant_id}（{variant.language}）：{episode_entry.get('status', variant.status)}"
            if chapter_scope:
                label = f"{label}，chapter_run_id={chapter_scope}"
            lines.append(label)
            for node_identity, node_entry_raw in sorted(dict(episode_entry.get("nodes") or {}).items()):
                node_entry = dict(node_entry_raw or {})
                output_desc = (
                    ", ".join(
                        f"{key}={value}" for key, value in sorted(dict(node_entry.get("output_paths") or {}).items())
                    )
                    or "—"
                )
                error_desc = (
                    "；".join(str(error.get("message") or error) for error in list(node_entry.get("errors") or []))
                    or "—"
                )
                lines.append(
                    f"- {node_identity}：{node_entry.get('status', 'pending')}，reused={list(node_entry.get('reused_asset_ids') or [])}，outputs={output_desc}，errors={error_desc}"
                )
    return lines


def build_story_report(session: Session, *, project_id: str, adaptation_id: str) -> str:
    record = get_adaptation_by_id(session, adaptation_id)
    if record is None:
        raise ValueError("adaptation 不存在")
    draft = serialize_adaptation(record, session=session)
    source_lines: list[str] = []
    try:
        source = get_fairy_tale_source(record.source_id or "")
        source_lines.append(f"- 来源：{source.title_zh} / {source.title_en}（{source.source_family}）")
        source_lines.append(f"- 审核状态：{source.public_domain_review_status.value}")
        source_lines.append(f"- 改编规则：{source.adaptation_policy}")
    except ValueError:
        source_lines.append("- 来源：（未审核/未知）")
    costs = estimate_costs(draft)
    coverage = draft.source_beat_coverage or {}
    quality = draft.quality_result or record.quality_result_json or {}
    episodes_lines: list[str] = []
    for ep in list_episodes(session, adaptation_id):
        episodes_lines.append(
            f"  - 第 {ep.episode_no} 集《{ep.title}》：{ep.start_story_beat_id} -> {ep.end_story_beat_id}"
            f"，结尾 {ep.ending_type}，预计 {ep.estimated_image_count or 0} 分镜 / {ep.estimated_duration_seconds or 0}s"
        )
    output_root = _adaptation_base_dir(project_id, record.version, record.source_id)
    variant_lines = _story_variant_lines(session, project_id, adaptation_id=adaptation_id)
    episode_report_pattern = "epN/reports/episode-report.md"
    lines = [
        f"# 童话漫画故事总报告 - {project_id}",
        "",
        "## 来源与改编",
        *source_lines,
        f"- 改编版本：v{record.version}",
        f"- plan_hash：{record.plan_hash or '—'}",
        f"- 状态：{record.status}",
        "",
        "## 完整剧情地图",
        *[f"{n.order}. {n.beat_id}：{n.summary}" for n in draft.story_map],
        "",
        "## 剧情覆盖",
        f"- 已覆盖：{', '.join(coverage.get('covered', [])) or '—'}",
        f"- 缺失：{', '.join(coverage.get('missing', [])) or '无'}",
        "",
        "## 集列表",
        *episodes_lines,
        "",
        "## 成本估算",
        f"- 图片数：{costs.get('image_count', 0)}",
        f"- 配音数：{costs.get('tts_count', 0)}",
        f"- 预计总时长：{costs.get('estimated_total_duration_seconds', 0)}s",
        f"- 预计总成本：{costs.get('estimated_total_cost', 0)}",
        "",
        "## 质量状态",
        f"- 阻断：{quality.get('blocked', False)}",
        f"- 问题数：{len(quality.get('issues', []))}",
        "",
        "## 产物",
        f"- 输出目录：{output_root}/",
        "- 总报告：reports/story-report.md",
        "- manifest：manifest.json",
        f"- 单集报告：{episode_report_pattern}",
    ]
    if variant_lines:
        lines.extend(["", "## 交付版本节点", *variant_lines])
    return "\n".join(lines)


def build_episode_report(session: Session, *, project_id: str, adaptation_id: str, episode_no: int) -> str:
    record = get_adaptation_by_id(session, adaptation_id)
    if record is None:
        raise ValueError("adaptation 不存在")
    episodes = list_episodes(session, adaptation_id)
    ep = next((e for e in episodes if e.episode_no == episode_no), None)
    if ep is None:
        raise ValueError(f"剧集 {episode_no} 不存在")
    frames = list_frames(session, ep.episode_id)
    next_ep = next((e for e in episodes if e.episode_no == episode_no + 1), None)
    hook = f"下一集：第 {next_ep.episode_no} 集《{next_ep.title}》" if next_ep else "本集为最终集，无下一集"
    frame_lines: list[str] = []
    for f in frames:
        frame_lines.append(
            f"  - 分镜 {f.frame_no}（{f.story_beat_id}）：{f.visual_action}\n"
            f"    旁白：{f.narration or '—'}  字幕：{f.subtitle_text or '—'}  镜头：{f.camera_direction or '—'}"
        )
    variant_lines = _episode_variant_lines(
        session,
        project_id,
        episode_no,
        adaptation_id=adaptation_id,
        episode_id=ep.episode_id,
    )
    lines = [
        f"# 第 {ep.episode_no} 集报告 - {project_id}",
        f"《{ep.title}》",
        "",
        "## 本集剧情",
        f"- 起点：{ep.start_story_beat_id}",
        f"- 终点：{ep.end_story_beat_id}",
        f"- 摘要：{ep.summary}",
        f"- 结尾类型：{ep.ending_type}",
        "",
        "## 分镜",
        *frame_lines,
        "",
        "## 旁白与对白",
        *[
            f"- 分镜 {f.frame_no}：{(f.dialogue_segments_json or [{}])[0].get('text', '—') if f.dialogue_segments_json else '—'}"
            for f in frames
        ],
        "",
        "## 资产",
        "- 图片、字幕、音频、视频位于本集目录下",
        "",
        "## 失败页",
        "- 无（如需重试，仅重试失败分镜）",
        "",
        f"## {hook}",
    ]
    if variant_lines:
        lines.extend(["", "## 交付版本节点", *variant_lines])
    return "\n".join(lines)


def write_fairy_tale_outputs(session: Session, *, project_id: str, adaptation_id: str) -> dict[str, Any]:
    """Write story report, episode reports, manifest under project/v{version}/ep{episode}/.

    Non-overwriting: each adaptation version writes to its own vN directory.
    """
    record = get_adaptation_by_id(session, adaptation_id)
    if record is None:
        raise ValueError("adaptation 不存在")
    version = record.version
    base = _adaptation_base_dir(project_id, version, record.source_id)
    reports = base / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    story_path = reports / "story-report.md"
    story_path.write_text(
        build_story_report(session, project_id=project_id, adaptation_id=adaptation_id), encoding="utf-8"
    )

    episodes = list_episodes(session, adaptation_id)
    episode_report_paths: dict[int, str] = {}
    for ep in episodes:
        ep_dir = _episode_dir(project_id, version, ep.episode_no, source_id=record.source_id)
        ep_reports = ep_dir / "reports"
        ep_reports.mkdir(parents=True, exist_ok=True)
        ep_report = ep_reports / "episode-report.md"
        ep_report.write_text(
            build_episode_report(session, project_id=project_id, adaptation_id=adaptation_id, episode_no=ep.episode_no),
            encoding="utf-8",
        )
        episode_report_paths[ep.episode_no] = str(ep_report)

    manifest = {
        "project_id": project_id,
        "adaptation_id": adaptation_id,
        "version": version,
        "plan_hash": record.plan_hash,
        "episodes": [
            {"episode_no": ep.episode_no, "title": ep.title, "ending_type": ep.ending_type} for ep in episodes
        ],
        "story_report": str(
            (base / "reports" / "story-report.md").relative_to(get_picturebook_output_root().resolve())
        ),
    }
    delivery_variants = [
        variant
        for variant in _project_delivery_variants(session, project_id)
        if _variant_matches_adaptation(variant, adaptation_id=adaptation_id)
    ]
    if delivery_variants:
        manifest["delivery_variants"] = {
            variant.delivery_variant_id: _delivery_variant_manifest_export(variant) for variant in delivery_variants
        }
    manifest_path = base / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "story_report_path": str(story_path),
        "manifest_path": str(manifest_path),
        "episode_report_paths": episode_report_paths,
        "output_dir": str(base),
    }


__all__ = [
    "build_episode_report",
    "build_story_report",
    "record_fairy_tale_production_node_report",
    "reconcile_delivery_variant_status",
    "write_fairy_tale_outputs",
]
