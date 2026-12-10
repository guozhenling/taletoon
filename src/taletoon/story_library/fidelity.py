"""Pure source-fidelity gates shared by review, approval, and source projection."""

from __future__ import annotations

from typing import Any


def evaluate_fidelity(contract: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    text = " ".join(str(candidate.get(key, "")) for key in ("full_synopsis", "ending", "summary")).casefold()
    blockers: list[dict[str, str]] = []
    for outcome in contract.get("forbidden_outcomes", []):
        if str(outcome).casefold() in text:
            blockers.append(
                {"code": "fidelity.canonical_ending_changed", "message": f"结局与规范事实冲突：不得改写为{outcome}"}
            )
    return {"production_eligible": not blockers, "blockers": blockers, "advisories": []}


def is_production_eligible(source_mode: str, fidelity_result: dict[str, Any]) -> bool:
    if source_mode not in {"registered_edition", "provided_full_text", "author_full_text", "author_fact_card"}:
        return False
    if not fidelity_result.get("production_eligible"):
        return False
    if source_mode == "registered_edition":
        return bool(fidelity_result.get("approved", True) and fidelity_result.get("source_snapshot_hash"))
    return True
