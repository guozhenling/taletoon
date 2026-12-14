"""Script confirmation: a person reads the narration before any image is paid for.

After the story plan and storyboard exist, a production with confirmation on
(the default, ``SCRIPT_CONFIRMATION``) stops at its ``script_review`` step.
The production page then shows the narration as the video will read it, the
narration-only comprehension check (``story_clarity``), and the estimated
images and cost. *Confirm* lets the paid steps start; *Regenerate* plans the
story again from scratch.
"""

from __future__ import annotations

from typing import Any

from taletoon.db.models import StoryAdaptationRecord, StoryboardFrameRecord, StoryEpisodeRecord
from taletoon.picturebook.cost import estimate_production

SCRIPT_REVIEW_MESSAGE = "剧本已写好，等你确认：确认后才开始画角色和漫画页。"


class ScriptReviewPending(RuntimeError):
    """Raised by the ``script_review`` step until a person confirms the script."""

    retryable = False

    def __init__(self) -> None:
        super().__init__(SCRIPT_REVIEW_MESSAGE)


def confirmation_pending(payload: dict[str, Any]) -> bool:
    return bool(payload.get("confirm_script")) and not payload.get("script_confirmed_at")


def _latest_adaptation(session, project_id: str) -> StoryAdaptationRecord | None:
    return (
        session.query(StoryAdaptationRecord)
        .filter_by(project_id=project_id)
        .order_by(StoryAdaptationRecord.id.desc())
        .first()
    )


def build_script_review(session, project_id: str) -> dict[str, Any] | None:
    """The narration read-through, the comprehension result and the estimate for the latest plan."""
    adaptation = _latest_adaptation(session, project_id)
    if adaptation is None:
        return None
    episodes = (
        session.query(StoryEpisodeRecord)
        .filter_by(adaptation_id=adaptation.adaptation_id)
        .order_by(StoryEpisodeRecord.episode_no)
        .all()
    )
    rows: list[dict[str, Any]] = []
    frames_per_episode: list[int] = []
    narration_chars = 0
    for episode in episodes:
        frames = (
            session.query(StoryboardFrameRecord)
            .filter_by(episode_id=episode.episode_id)
            .order_by(StoryboardFrameRecord.frame_no)
            .all()
        )
        frames_per_episode.append(len(frames))
        lines = [
            {"frame_no": frame.frame_no, "narration": str(frame.narration or "")}
            for frame in frames
            if str(frame.narration or "").strip()
        ]
        narration_chars += sum(len(line["narration"]) for line in lines)
        rows.append({"episode_no": episode.episode_no, "title": str(episode.title or ""), "lines": lines})
    comprehension = dict((adaptation.generation_diagnostics_json or {}).get("comprehension") or {})
    questions = [
        {"question": item.get("question", ""), "answer": item.get("answer", ""), "passed": bool(item.get("passed"))}
        for episode in comprehension.get("episodes") or []
        for item in episode.get("questions") or []
    ]
    return {
        "adaptation_id": adaptation.adaptation_id,
        "episodes": rows,
        "comprehension": {"status": comprehension.get("status", "not_applicable"), "questions": questions},
        "estimate": estimate_production(
            frames_per_episode=frames_per_episode,
            characters=len(adaptation.character_bible_json or []),
            narration_chars=narration_chars,
        ),
    }


__all__ = ["SCRIPT_REVIEW_MESSAGE", "ScriptReviewPending", "build_script_review", "confirmation_pending"]
