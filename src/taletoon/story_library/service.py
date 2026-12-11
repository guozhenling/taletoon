from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import json
from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session

from taletoon.story_library.documents import remove_story_path
from taletoon.story_library.fidelity import evaluate_fidelity, is_production_eligible
from taletoon.story_library.repositories import (
    create_review,
    documents_for_version,
    get_story,
    get_version,
    latest_review,
    mark_approved,
)
from taletoon.story_library.review import (
    MAX_REVIEW_CHUNKS,
    REVIEW_PROMPT_VERSION,
    build_chunk_messages,
    build_review_messages,
    coerce_review_output,
    split_source,
    unverified_evidence,
)
from taletoon.story_library.schemas import ReviewPayload, StoryLibraryStatus
from taletoon.story_library.source_text import lint_source_text


class StoryLibraryStateError(ValueError):
    pass


def _has_final_script_blocker(issues: list[Any]) -> bool:
    """Only explicit final-script blockers prevent a user from approving a story."""
    return any(issue.get("blocks_final_script", False) if isinstance(issue, dict) else bool(issue) for issue in issues)


def _parse_review_payload(
    raw: Any,
    messages: list[dict[str, str]],
    chat_json_fn: Callable[..., Any],
) -> ReviewPayload:
    try:
        return ReviewPayload.model_validate(coerce_review_output(raw))
    except ValidationError:
        if not isinstance(raw, list):
            raise

        repair_messages = [
            {
                "role": "system",
                "content": (
                    "你是严格 JSON 结构化修复器。顶层必须返回一个 JSON 对象，不得返回数组。"
                    "必须符合请求中的 output_schema：包含 risk_level、risks、beats、characters、ending、"
                    "blocking_issues；缺失字段使用空数组或空字符串。"
                    "不得杜撰原文事实。"
                ),
            },
            {
                "role": "user",
                "content": (
                    "原始故事校验请求：\n"
                    f"{messages[-1].get('content', '')}\n\n"
                    "模型错误地返回了顶层数组，请将其中可用信息修复为一个完整 JSON 对象：\n"
                    f"{json.dumps(raw, ensure_ascii=False)}"
                ),
            },
        ]
        return ReviewPayload.model_validate(coerce_review_output(chat_json_fn(repair_messages)))


def _collect_chunk_notes(item, version, chunks: list[str], chat_json_fn: Callable[..., Any]) -> list[dict[str, Any]]:
    """Map step for long sources: events and characters per fragment, in order."""
    notes = []
    for index, chunk in enumerate(chunks, start=1):
        raw = chat_json_fn(build_chunk_messages(item, version, chunk, index, len(chunks)))
        raw = raw if isinstance(raw, dict) else {"events": raw if isinstance(raw, list) else []}
        notes.append(
            {
                "fragment": index,
                "events": [e for e in raw.get("events") or [] if isinstance(e, dict)],
                "characters": [c for c in raw.get("characters") or [] if isinstance(c, dict)],
            }
        )
    return notes


def _blocked_by_source(issues: list[dict[str, str]]) -> ReviewPayload:
    """A review that stops before the model: the source itself cannot be adapted as-is."""
    return ReviewPayload(
        risk_level="high",
        blocking_issues=[
            {"issue": issue["message"], "code": issue["code"], "blocks_final_script": True}
            for issue in issues
            if issue["severity"] == "blocker"
        ],
    )


def _narrative_beats(beats: list[dict[str, Any]], ending: str) -> list[dict[str, Any]]:
    """One narrative beat per story beat, chained to its neighbours."""
    rows = []
    for index, beat in enumerate(beats):
        summary = str(beat.get("summary") or beat.get("beat") or "")
        previous = str(beats[index - 1].get("summary") or "") if index else ""
        following = str(beats[index + 1].get("summary") or "") if index + 1 < len(beats) else ending
        rows.append(
            {
                "narrative_beat_id": f"nb_{index + 1:02d}",
                "source_beat_ids": [str(beat.get("beat_id") or f"story_beat_{index + 1:02d}")],
                "cause": previous or "故事开端",
                "action": summary,
                "effect": following or "故事结束",
                "emotional_before": "",
                "emotional_after": "",
                "minimum_frame_count": 1,
            }
        )
    return rows


def run_review(
    session: Session,
    story_id: str,
    chat_json_fn: Callable[..., Any],
    *,
    model_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Review the current version: lint the source, read it (in chunks when long), store the result."""
    item = get_story(session, story_id)
    if item is None or not item.current_version_id:
        raise StoryLibraryStateError("故事不存在")
    if item.status == StoryLibraryStatus.ARCHIVED.value:
        raise StoryLibraryStateError("已下架故事不能校验")
    version = get_version(session, item.current_version_id)
    documents = documents_for_version(session, version.version_id)
    document_text = documents[-1].extracted_text if documents else ""
    contract = dict(getattr(version, "source_edition_snapshot_json", {}) or {})
    if not contract and getattr(version, "author_fact_card_json", {}):
        contract = {
            "required_beats": [],
            "canonical_ending": version.author_fact_card_json.get("ending", ""),
            "forbidden_outcomes": [],
        }
    if not contract and version.full_text:
        contract = {"required_beats": [], "canonical_ending": "", "forbidden_outcomes": []}
    source = version.full_text or document_text or version.summary or ""
    source_issues = lint_source_text(source) if (version.full_text or document_text) else []
    chunks = split_source(source)
    if len(chunks) > MAX_REVIEW_CHUNKS:
        source_issues.append(
            {
                "code": "source.too_long",
                "severity": "blocker",
                "message": f"原文过长（{len(source)} 字符），请只保留单个故事后再校验。",
            }
        )
    try:
        if any(issue["severity"] == "blocker" for issue in source_issues):
            parsed = _blocked_by_source(source_issues)
        else:
            notes = _collect_chunk_notes(item, version, chunks, chat_json_fn) if len(chunks) > 1 else None
            messages = build_review_messages(item, version, document_text, chunk_notes=notes)
            parsed = _parse_review_payload(chat_json_fn(messages), messages, chat_json_fn)
    except Exception as exc:
        raise StoryLibraryStateError(f"故事校验失败：{exc}") from exc
    candidate = {
        "full_synopsis": " ".join(str(node.get("summary", "")) for node in parsed.story_map) or version.summary
    }
    fidelity = (
        evaluate_fidelity(contract, candidate)
        if contract
        else {
            "production_eligible": False,
            "blockers": [
                {"code": "fidelity.source_incomplete", "message": "忠实生产必须选择规范版本、完整原文或作者事实卡"}
            ],
            "advisories": [],
        }
    )
    # A completed review is the approval prerequisite. The item remains
    # review_ready until the user confirms it, so do not use item.status here.
    # Seeded editions must carry their immutable snapshot hash into this gate.
    fidelity["production_eligible"] = is_production_eligible(
        getattr(version, "source_mode", "legacy_summary_only"),
        {**fidelity, "approved": True, "source_snapshot_hash": version.source_snapshot_hash},
    )
    unverified = unverified_evidence(parsed.required_beats, source)
    fidelity.setdefault("advisories", []).extend(unverified)
    ending = str(parsed.completeness_check.get("ending") or "")
    narrative_beats = _narrative_beats(parsed.story_map or parsed.required_beats, ending)
    payload = parsed.model_dump()
    payload["diagnostics"] = {
        **payload.get("diagnostics", {}),
        "prompt_version": REVIEW_PROMPT_VERSION,
        "source_chars": len(source),
        "chunk_count": len(chunks),
        "source_issues": source_issues,
        "unverified_evidence": len(unverified),
    }
    payload.update(
        {
            "fact_contract": contract,
            "fidelity_result": fidelity,
            "narrative_beats": narrative_beats,
            "story_quality_result": {"blocked": not fidelity["production_eligible"], "issues": fidelity["blockers"]},
        }
    )
    review = create_review(session, version.version_id, payload)
    review.prompt_version = REVIEW_PROMPT_VERSION
    review.model_config_snapshot_json = dict(model_snapshot or {})
    item.status = StoryLibraryStatus.REVIEW_READY.value
    session.flush()
    return {"review_id": review.review_id, "story_id": story_id}


def approve_story(session: Session, story_id: str) -> None:
    item = get_story(session, story_id)
    if item is None or not item.current_version_id or item.status != StoryLibraryStatus.REVIEW_READY.value:
        raise StoryLibraryStateError("故事尚未完成校验，不能通过")
    review = latest_review(session, item.current_version_id)
    if review is None:
        raise StoryLibraryStateError("故事完整性存在阻断问题，不能通过")
    version = get_version(session, item.current_version_id)
    contract = dict(getattr(version, "source_edition_snapshot_json", {}) or {}) if version else {}
    candidate = {"full_synopsis": " ".join(str(node.get("summary", "")) for node in (review.story_map_json or []))}
    fidelity = evaluate_fidelity(contract, candidate) if contract else dict(review.fidelity_result_json or {})
    fidelity["production_eligible"] = is_production_eligible(
        getattr(version, "source_mode", "legacy_summary_only") if version else "legacy_summary_only",
        {**fidelity, "approved": True, "source_snapshot_hash": getattr(version, "source_snapshot_hash", "")},
    )
    review.fidelity_result_json = fidelity
    review.story_quality_result_json = {
        "blocked": not fidelity["production_eligible"],
        "issues": fidelity.get("blockers", []),
    }
    if not fidelity.get("production_eligible") or _has_final_script_blocker(review.blocking_issues_json or []):
        raise StoryLibraryStateError("故事完整性存在阻断问题，不能通过")
    mark_approved(session, item, review)


def reject_story(session: Session, story_id: str, reason: str) -> None:
    item = get_story(session, story_id)
    if item is None or not item.current_version_id:
        raise StoryLibraryStateError("故事不存在")
    if item.status == StoryLibraryStatus.ARCHIVED.value:
        raise StoryLibraryStateError("已下架故事不能驳回")
    review = latest_review(session, item.current_version_id)
    if review is not None:
        review.rejected_at = datetime.now(UTC)
        review.rejection_reason = reason
    item.status = StoryLibraryStatus.REJECTED.value
    item.is_active = bool(item.approved_version_id)
    session.flush()


def archive_story(session: Session, story_id: str) -> None:
    item = get_story(session, story_id)
    if item is None or item.status != StoryLibraryStatus.APPROVED.value:
        raise StoryLibraryStateError("仅已通过故事可以下架")
    item.status, item.is_active = StoryLibraryStatus.ARCHIVED.value, False


def restore_story(session: Session, story_id: str) -> None:
    item = get_story(session, story_id)
    if item is None or item.status != StoryLibraryStatus.ARCHIVED.value or not item.approved_version_id:
        raise StoryLibraryStateError("没有可恢复的已通过版本")
    item.status, item.is_active = StoryLibraryStatus.APPROVED.value, True


def delete_story_files(session: Session, story_id: str) -> None:
    item = get_story(session, story_id)
    if item is None:
        raise StoryLibraryStateError("故事不存在")
    if item.system_managed:
        raise StoryLibraryStateError("内置故事不能物理删除，只能下架")
    from taletoon.db.models import (
        PicturebookAsset,
        PicturebookPage,
        PicturebookProject,
        StoryAdaptationRecord,
        StoryboardFrameRecord,
        StoryEpisodeRecord,
        StoryLibraryDocument,
        StoryLibraryProjectLink,
        StoryLibraryReview,
        StoryLibraryVersion,
    )
    from taletoon.picturebook.storage import remove_project_dir

    project_ids = [
        link.project_id for link in session.query(StoryLibraryProjectLink).filter_by(story_id=story_id).all()
    ]
    # Files live under a controlled root, and are removed before their rows so
    # a failed path validation leaves the database untouched.
    for project_id in project_ids:
        remove_project_dir(project_id)
    for project_id in project_ids:
        adaptation_ids = [
            row.adaptation_id for row in session.query(StoryAdaptationRecord).filter_by(project_id=project_id).all()
        ]
        episode_ids = (
            [
                row.episode_id
                for row in session.query(StoryEpisodeRecord)
                .filter(StoryEpisodeRecord.adaptation_id.in_(adaptation_ids))
                .all()
            ]
            if adaptation_ids
            else []
        )
        session.query(PicturebookAsset).filter_by(project_id=project_id).delete()
        session.query(PicturebookPage).filter_by(project_id=project_id).delete()
        if episode_ids:
            session.query(StoryboardFrameRecord).filter(StoryboardFrameRecord.episode_id.in_(episode_ids)).delete()
        if adaptation_ids:
            session.query(StoryEpisodeRecord).filter(StoryEpisodeRecord.adaptation_id.in_(adaptation_ids)).delete()
        session.query(StoryAdaptationRecord).filter_by(project_id=project_id).delete()
        session.query(PicturebookProject).filter_by(project_id=project_id).delete()
    for version in session.query(StoryLibraryVersion).filter_by(story_id=story_id).all():
        for document in documents_for_version(session, version.version_id):
            remove_story_path(document.storage_path)
        session.query(StoryLibraryDocument).filter_by(version_id=version.version_id).delete()
        session.query(StoryLibraryReview).filter_by(version_id=version.version_id).delete()
    session.query(StoryLibraryVersion).filter_by(story_id=story_id).delete()
    session.query(StoryLibraryProjectLink).filter_by(story_id=story_id).delete()
    session.delete(item)
