"""Human-reviewed public-domain fact contracts; never populated by web scraping."""

from __future__ import annotations

from typing import Any

_EDITIONS: dict[str, dict[str, Any]] = {
    "grimm-frog-prince-v1": {
        "edition_id": "grimm-frog-prince-v1",
        "title_zh": "青蛙王子",
        "attribution": "格林童话《青蛙王子／铁亨利》人工审核事实骨架",
        "canonical_ending": "王子恢复身份后与公主成婚",
        "forbidden_outcomes": ["成为朋友", "become friends", "became friends"],
        "required_beats": [
            {"beat_id": "golden_ball", "summary": "公主的金球落入井中", "order": 1},
            {"beat_id": "promise", "summary": "青蛙帮助前要求公主承诺", "order": 2},
            {"beat_id": "promise_broken", "summary": "公主取回金球后反悔", "order": 3},
            {"beat_id": "palace_claim", "summary": "青蛙到宫廷要求兑现承诺", "order": 4},
            {"beat_id": "king_reminder", "summary": "国王要求公主守信", "order": 5},
            {"beat_id": "transformation", "summary": "魔法解除，青蛙恢复王子身份", "order": 6},
            {"beat_id": "marriage_ending", "summary": "王子与公主成婚，故事收束", "order": 7},
        ],
    }
}


def get_canonical_edition(edition_id: str) -> dict[str, Any]:
    try:
        return dict(_EDITIONS[edition_id])
    except KeyError as exc:
        raise ValueError(f"未知系统规范来源版本: {edition_id}") from exc
