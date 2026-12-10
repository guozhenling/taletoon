"""Independent, deterministic review for fairy-tale plans.

The reviewer intentionally runs after planning and does not trust the planner's
``quality_result``. It produces a small, serializable result for task events and
approval gates; a provider-backed reviewer can be added behind the same seam.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from taletoon.picturebook.fairy_tale_models import IndependentReviewResult as StoryContractReview
from taletoon.picturebook.fairy_tale_quality import evaluate_adaptation_quality

REVIEWER_VERSION = "fairy_tale_independent_review_v1"


class IndependentReviewIssue(BaseModel):
    code: str
    message: str
    episode_no: int | None = None
    frame_no: int | None = None
    beat_id: str | None = None
    severity: str = "error"


class IndependentReviewResult(BaseModel):
    blocked: bool
    issues: list[IndependentReviewIssue] = Field(default_factory=list)
    reviewer_version: str = REVIEWER_VERSION
    checked_frame_count: int = 0


def review_plan(plan: Any) -> IndependentReviewResult:
    """Review a plan without reusing its self-reported quality result."""
    quality = evaluate_adaptation_quality(plan)
    issues = [
        IndependentReviewIssue(
            code=str(item.get("code", "review.unknown")),
            message=str(item.get("message", "审稿发现未分类问题")),
            episode_no=item.get("episode_no"),
            frame_no=item.get("frame_no"),
            beat_id=item.get("beat_id"),
            severity=str(item.get("severity", "error")),
        )
        for item in quality.get("issues", [])
    ]
    frame_count = sum(len(getattr(episode, "frames", []) or []) for episode in getattr(plan, "episodes", []) or [])
    return IndependentReviewResult(blocked=bool(issues), issues=issues, checked_frame_count=frame_count)


def review_plan_contract(plan: Any) -> StoryContractReview:
    """Adapt the reviewer result to the persisted v3 story contract."""
    result = review_plan(plan)
    fact_ids = [str(getattr(fact, "fact_id", "")) for fact in (getattr(plan, "story_fact_ledger", []) or [])]
    return StoryContractReview(
        blocked=result.blocked,
        issues=[issue.model_dump() for issue in result.issues],
        reviewed_fact_ids=fact_ids,
    )


__all__ = [
    "IndependentReviewIssue",
    "IndependentReviewResult",
    "REVIEWER_VERSION",
    "review_plan",
    "review_plan_contract",
]
