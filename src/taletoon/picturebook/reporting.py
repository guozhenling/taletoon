from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import Any

from taletoon.picturebook.prompt_builder import build_picturebook_image_prompt
from taletoon.picturebook.quality import run_project_quality_checks
from taletoon.picturebook.repositories import (
    create_picturebook_asset,
    get_picturebook_project,
    list_picturebook_assets,
    list_picturebook_pages,
)
from taletoon.picturebook.schemas import AssetType
from taletoon.picturebook.source_adapters import load_local_video_templates
from taletoon.picturebook.storage import (
    AUDIT_BUNDLE_FILENAME,
    AUDIT_MANIFEST_FILENAME,
    LEGACY_BUNDLE_FILENAME,
    LEGACY_MANIFEST_FILENAME,
    build_asset_bundle,
    copy_project_file,
    get_picturebook_output_root,
    write_manifest,
    write_project_text,
)


def _json_inline(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _asset_payload(asset) -> dict[str, Any]:
    return {
        "asset_id": asset.asset_id,
        "page_id": asset.page_id,
        "type": asset.asset_type,
        "path": asset.path,
        "filename": Path(asset.path).name,
        "mime_type": asset.mime_type,
        "provider": asset.provider,
        "metadata": asset.asset_metadata or {},
    }


def _project_sources(session, project) -> dict[str, Any]:
    report_ids = list(getattr(project, "source_report_ids", None) or [])
    continuity_bible = getattr(project, "continuity_bible", None) or {}
    aggregated = {}
    if isinstance(continuity_bible, dict):
        aggregated = dict(continuity_bible.get("aggregated") or {})
    reports = load_local_video_templates(session, report_ids) if report_ids else []
    return {"reports": reports, "aggregated": aggregated}


def _issues_by_page(issues: list[dict[str, Any]]) -> dict[int, list[dict[str, Any]]]:
    grouped: dict[int, list[dict[str, Any]]] = {}
    for issue in issues:
        page_no = int(issue.get("page_no") or 0)
        grouped.setdefault(page_no, []).append(issue)
    return grouped


def _build_page_asset_links(assets: list[Any]) -> dict[str, dict[str, Any]]:
    linked: dict[str, dict[str, Any]] = {}
    for asset in assets:
        linked[asset.asset_type] = _asset_payload(asset)
    return linked


def render_picturebook_report(
    project,
    pages,
    assets,
    *,
    sources: dict[str, Any],
    quality: dict[str, Any],
    output_paths: dict[str, str] | None = None,
) -> str:
    output_dir = get_picturebook_output_root() / project.project_id
    character_bible = project.character_bible or {}
    style_bible = project.style_bible or {}
    settings = project.settings or {}
    story_brief = project.story_brief or {}
    continuity_bible = project.continuity_bible or {}
    continuity_rules = continuity_bible.get("continuity_rules") or []
    output_paths = output_paths or {}
    aggregated = sources.get("aggregated") or {}
    source_reports = sources.get("reports") or []
    source_report_lines = (
        ["- 无来源报告"]
        if not source_reports
        else [
            f"- {report.get('title') or report.get('run_id')}（run_id: `{report.get('run_id')}`，报告：`{report.get('report_path') or '未记录'}`）"
            for report in source_reports
        ]
    )
    quality_lines = [
        f"- continuity_issues: {len(quality.get('continuity_issues') or [])}",
        f"- script_issues: {len(quality.get('script_issues') or [])}",
        f"- prompt_issues: {len(quality.get('prompt_issues') or [])}",
        f"- story_issues: {len(quality.get('story_issues') or [])}",
        f"- story_structure_issues: {len(quality.get('story_structure_issues') or [])}",
        f"- character_issues: {len(quality.get('character_issues') or [])}",
        f"- learning_alignment_issues: {len(quality.get('learning_alignment_issues') or [])}",
        f"- age_adaptation_issues: {len(quality.get('age_adaptation_issues') or [])}",
        f"- has_blocking_issues: {quality.get('has_blocking_issues', False)}",
    ]
    all_issues = (
        list(quality.get("continuity_issues") or [])
        + list(quality.get("script_issues") or [])
        + list(quality.get("prompt_issues") or [])
        + list(quality.get("story_issues") or [])
    )
    issues_by_page = _issues_by_page(all_issues)
    assets_by_page: dict[str, list[Any]] = {}
    for asset in assets:
        if asset.page_id:
            assets_by_page.setdefault(asset.page_id, []).append(asset)

    lines = [
        f"# 绘本短视频生成报告：{project.title}",
        "",
        "## 项目概览",
        "",
        f"- 项目编号：`{project.project_id}`",
        f"- 生成模式：{getattr(project, 'generation_mode', 'legacy') or 'legacy'}",
        f"- 童话模板：{getattr(project, 'story_template_id', None) or '未使用内置童话'}（版本：{getattr(project, 'story_template_version', None) or '兼容旧版'}）",
        f"- 故事规划版本：{getattr(project, 'story_plan_version', None) or '未记录'}（哈希：{getattr(project, 'story_plan_hash', None) or '未记录'}）",
        f"- 产物目录：`{output_dir}`",
        f"- 目标单词：{project.target_word}（{project.target_word_cn or '未填写中文'}）",
        f"- 年龄段：{project.age_range}",
        f"- 模板：{project.template_id}",
        f"- 字幕样式：{_json_inline(style_bible.get('subtitle_style') or settings.get('subtitle_style') or {})}",
        f"- 状态：{project.status}",
        f"- 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}",
        "",
        "## 主题 / 故事 Brief",
        "",
        f"- topic_name：{story_brief.get('topic_name') or '未填写'}",
        f"- topic_brief：{story_brief.get('topic_brief') or '未填写'}",
        f"- primary_learning_word：{story_brief.get('primary_learning_word') or project.target_word}",
        f"- target_vocabulary：{_json_inline(story_brief.get('target_vocabulary') or [])}",
        f"- target_duration_seconds：{story_brief.get('target_duration_seconds') or '未填写'}",
        f"- learning_pattern：{settings.get('learning_pattern') or '未填写'}",
        f"- learning_vocabulary：{_json_inline(settings.get('learning_vocabulary') or [])}",
        "",
        "## 来源报告与聚合摘要",
        "",
        *source_report_lines,
        f"- 聚合主风格：{_json_inline(aggregated.get('primary_style') or {})}",
        f"- 聚合故事摘要：{_json_inline(aggregated.get('story_patterns') or {})}",
        f"- 聚合音频摘要：{_json_inline(aggregated.get('audio_pattern') or {})}",
        f"- 聚合通用模式：{_json_inline(aggregated.get('common_patterns') or {})}",
        "",
        "## 连续性规则",
        "",
        f"- continuity_bible：{_json_inline(continuity_bible)}",
    ]
    for rule in continuity_rules:
        lines.append(f"- {rule}")
    lines.extend(
        [
            "",
            "## 角色一致性 Bible",
            "",
            f"- 主角：{character_bible.get('protagonist', character_bible.get('mascot_identity', ''))}",
            f"- 吉祥物：{character_bible.get('mascot', character_bible.get('mascot_identity', ''))}",
            f"- 一致性规则：{character_bible.get('consistency', character_bible.get('consistency_rules', ''))}",
            "",
            "## 视觉风格与音频策略",
            "",
            f"- 美术方向：{style_bible.get('art_style', style_bible.get('style', style_bible.get('art_direction', '')))}",
            f"- 线条风格：{style_bible.get('line_style', '')}",
            f"- 纹理：{style_bible.get('texture', '')}",
            f"- 色彩：{style_bible.get('palette', '')}",
            f"- 构图：{style_bible.get('layout', '')}",
            f"- BGM 提示：{settings.get('bgm_prompt', '')}",
            f"- 配音提示：{settings.get('voice_prompt', '')}",
            f"- 反向约束：{settings.get('negative_prompt', '')}",
            "",
            "## 分页脚本与生成 Prompt",
            "",
            "## 每页脚本与生成 Prompt",
            "",
        ]
    )
    for page in pages:
        prompt = build_picturebook_image_prompt(project, page)
        page_data = page.data or {}
        page_assets = _build_page_asset_links(assets_by_page.get(page.page_id, []))
        page_issues = issues_by_page.get(page.page_no, [])
        lines.extend(
            [
                f"### 第 {page.page_no} 页 · {page.learning_goal}",
                "",
                f"- 目标词：{(page_data.get('target_word') or project.target_word)}",
                f"- 英文脚本：{page.english_sentence}",
                f"- 中文字幕：{page.chinese_gloss or ''}",
                f"- 配音文本：{page.tts_text}",
                f"- 中英字幕：{page.english_sentence} / {page.chinese_gloss or ''}",
                f"- 镜头动作：{page.camera_prompt or ''} | {page.action_prompt or ''}",
                f"- 配音 Prompt：{settings.get('voice_prompt', '')}",
                f"- 状态：{page.status}",
                f"- 字幕策略：{_json_inline(page_data.get('subtitle_style', {}))}",
                f"- 脚本质量检查：{_json_inline(page_issues)}",
                f"- 质量检查：{_json_inline(page_issues)}",
                "",
                "图片 Prompt Sections：",
                "",
                "```json",
                json.dumps(prompt.sections, ensure_ascii=False, indent=2),
                "```",
                "",
                "完整图片 Prompt：",
                "",
                "```json",
                prompt.provider_prompt,
                "```",
                "",
                f"- 关联资产：{_json_inline(page_assets)}",
                "",
            ]
        )
    lines.extend(["## 质量检查", "", *quality_lines, ""])
    lines.extend(["## 资产清单", ""])
    for asset in assets:
        lines.append(f"- {asset.asset_type}：`{asset.path}` metadata={_json_inline(asset.asset_metadata or {})}")
    lines.extend(
        [
            "",
            "## 输出结果",
            "",
            f"- 报告：`{output_paths.get('report_path') or project.report_path or ''}`",
            f"- 视频：`{output_paths.get('video_path') or project.final_video_path or ''}`",
            f"- 资产包：`{output_paths.get('asset_bundle_path') or project.asset_bundle_path or ''}`",
            "",
        ]
    )
    return "\n".join(lines)


def write_picturebook_outputs(session, *, project_id: str) -> dict:
    project = get_picturebook_project(session, project_id)
    if project is None:
        raise ValueError("绘本项目不存在")
    pages = list_picturebook_pages(session, project_id)
    assets = list_picturebook_assets(session, project_id)
    output_dir = get_picturebook_output_root() / project.project_id
    sources = _project_sources(session, project)
    quality = run_project_quality_checks(session, project_id)
    assets_by_page: dict[str, list[Any]] = {}
    for asset in assets:
        if asset.page_id:
            assets_by_page.setdefault(asset.page_id, []).append(asset)

    page_quality = {
        "continuity": _issues_by_page(list(quality.get("continuity_issues") or [])),
        "script": _issues_by_page(list(quality.get("script_issues") or [])),
        "prompt": _issues_by_page(list(quality.get("prompt_issues") or [])),
    }
    manifest = {
        "manifest_version": "picturebook_story_v2",
        "project": {
            "project_id": project.project_id,
            "title": project.title,
            "target_word": project.target_word,
            "target_word_cn": project.target_word_cn,
            "template_id": project.template_id,
            "generation_mode": getattr(project, "generation_mode", None) or "legacy",
            "status": project.status,
            "output_dir": str(output_dir),
            "subtitle_style": (project.style_bible or {}).get("subtitle_style")
            or (project.settings or {}).get("subtitle_style"),
            "character_bible": project.character_bible or {},
            "style_bible": project.style_bible or {},
            "safety_rules": project.safety_rules or {},
            "story_brief": project.story_brief or {},
            "continuity_bible": project.continuity_bible or {},
            "bgm_prompt": (project.settings or {}).get("bgm_prompt"),
            "voice_prompt": (project.settings or {}).get("voice_prompt"),
            "negative_prompt": (project.settings or {}).get("negative_prompt"),
        },
        "sources": sources,
        "quality": quality,
        "pages": [
            _manifest_page(
                project,
                page,
                linked_assets=_build_page_asset_links(assets_by_page.get(page.page_id, [])),
                quality_checks={
                    "continuity": page_quality["continuity"].get(page.page_no, []),
                    "script": page_quality["script"].get(page.page_no, []),
                    "prompt": page_quality["prompt"].get(page.page_no, []),
                },
            )
            for page in pages
        ],
        "assets": [_asset_payload(asset) for asset in assets],
    }

    audit_manifest = write_manifest(project_id, manifest, AUDIT_MANIFEST_FILENAME)
    legacy_manifest = write_manifest(project_id, manifest, LEGACY_MANIFEST_FILENAME)
    manifest_asset = create_picturebook_asset(
        session,
        project_id=project_id,
        asset_type=AssetType.MANIFEST,
        path=str(audit_manifest.path),
        mime_type="application/json",
        metadata={"legacy_path": str(legacy_manifest.path)},
    )

    audit_report_relative = "reports/绘本生成报告.md"
    legacy_report_relative = "reports/picturebook-report.md"
    report_output_paths = {
        "report_path": str((output_dir / audit_report_relative).resolve()),
        "video_path": project.final_video_path or "",
        "asset_bundle_path": str((output_dir / AUDIT_BUNDLE_FILENAME).resolve()),
    }
    legacy_report_body = render_picturebook_report(
        project,
        pages,
        assets,
        sources=sources,
        quality=quality,
        output_paths=report_output_paths,
    )
    audit_report = write_project_text(project_id, audit_report_relative, legacy_report_body)
    legacy_report = write_project_text(project_id, legacy_report_relative, legacy_report_body)
    report_asset = create_picturebook_asset(
        session,
        project_id=project_id,
        asset_type=AssetType.REPORT,
        path=str(audit_report.path),
        mime_type="text/markdown",
        metadata={"legacy_path": str(legacy_report.path)},
    )

    audit_bundle_path = (output_dir / AUDIT_BUNDLE_FILENAME).resolve()
    legacy_bundle_path = (output_dir / LEGACY_BUNDLE_FILENAME).resolve()
    project.report_path = str(audit_report.path)
    project.asset_bundle_path = str(audit_bundle_path)
    session.flush()

    manifest["outputs"] = {
        "report_path": str(audit_report.path),
        "manifest_path": str(audit_manifest.path),
        "asset_bundle_path": str(audit_bundle_path),
        "video_path": project.final_video_path,
        "legacy_report_path": str(legacy_report.path),
        "legacy_manifest_path": str(legacy_manifest.path),
        "legacy_asset_bundle_path": str(legacy_bundle_path),
    }
    audit_manifest = write_manifest(project_id, manifest, AUDIT_MANIFEST_FILENAME)
    legacy_manifest = write_manifest(project_id, manifest, LEGACY_MANIFEST_FILENAME)
    manifest_asset.path = str(audit_manifest.path)
    manifest_asset.asset_metadata = {"legacy_path": str(legacy_manifest.path)}
    session.flush()

    # Build zip bundles only after the final manifests include all output paths.
    audit_bundle = build_asset_bundle(project_id, AUDIT_BUNDLE_FILENAME)
    legacy_bundle = copy_project_file(project_id, AUDIT_BUNDLE_FILENAME, LEGACY_BUNDLE_FILENAME)
    bundle_asset = create_picturebook_asset(
        session,
        project_id=project_id,
        asset_type=AssetType.ZIP,
        path=str(audit_bundle),
        mime_type="application/zip",
        metadata={"legacy_path": str(legacy_bundle.path)},
    )
    project.asset_bundle_path = str(audit_bundle)
    session.flush()

    return {
        "project_id": project_id,
        "output_dir": str(output_dir),
        "report_path": str(legacy_report.path),
        "manifest_path": str(legacy_manifest.path),
        "asset_bundle_path": str(legacy_bundle.path),
        "audit_report_path": str(audit_report.path),
        "audit_manifest_path": str(audit_manifest.path),
        "audit_asset_bundle_path": str(audit_bundle),
        "asset_ids": [manifest_asset.asset_id, report_asset.asset_id, bundle_asset.asset_id],
    }


def _manifest_page(project, page, *, linked_assets: dict[str, dict[str, Any]], quality_checks: dict[str, Any]) -> dict:
    prompt = build_picturebook_image_prompt(project, page)
    return {
        "page_no": page.page_no,
        "english_sentence": page.english_sentence,
        "chinese_gloss": page.chinese_gloss,
        "tts_text": page.tts_text,
        "learning_goal": page.learning_goal,
        "visual_prompt": page.visual_prompt,
        "camera_prompt": page.camera_prompt,
        "action_prompt": page.action_prompt,
        "negative_prompt": page.negative_prompt,
        "subtitle_style": (page.data or {}).get("subtitle_style"),
        "english_quality_checks": (page.data or {}).get("english_quality_checks", []),
        "chinese_quality_checks": (page.data or {}).get("chinese_quality_checks", []),
        "quality_checks": quality_checks,
        "provider_prompt": prompt.provider_prompt,
        "prompt_sections": prompt.sections,
        "provider_prompt_version": prompt.version,
        "voice_prompt": (getattr(project, "settings", None) or {}).get("voice_prompt"),
        "image_asset_id": page.image_asset_id,
        "audio_asset_id": page.audio_asset_id,
        "linked_assets": linked_assets,
    }
