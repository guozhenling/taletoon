"""A person's decision on a page the character review rejected.

When a page is still rejected after its automatic redraw, the drawing is kept
here with the reviewer's reasons instead of being thrown away. The production
page shows it, and the person either accepts it ("this is fine, use it") or
asks for a redraw. Accepting is recorded as a human override; the next run of
the page step uses the kept drawing and skips the review.

Stored as files in the project folder, keyed by the page step's idempotency
key, so no schema change is needed:
``<project>/review-decisions/<key-hash>.png`` and ``.json``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from taletoon.picturebook.storage import get_project_dir


def _base(project_id: str, idempotency_key: str) -> Path:
    digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:20]
    return get_project_dir(project_id) / "review-decisions" / digest


def record_rejection(project_id: str, idempotency_key: str, image: bytes, failed_panels: list[Any]) -> None:
    base = _base(project_id, idempotency_key)
    base.parent.mkdir(parents=True, exist_ok=True)
    base.with_suffix(".png").write_bytes(image)
    base.with_suffix(".json").write_text(
        json.dumps({"accepted": False, "failed_panels": failed_panels}, ensure_ascii=False), encoding="utf-8"
    )


def load_decision(project_id: str, idempotency_key: str) -> dict[str, Any] | None:
    base = _base(project_id, idempotency_key)
    image, meta = base.with_suffix(".png"), base.with_suffix(".json")
    if not (image.is_file() and meta.is_file()):
        return None
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
    except ValueError:
        return None
    return {**data, "image_path": str(image)}


def accept(project_id: str, idempotency_key: str) -> bool:
    decision = load_decision(project_id, idempotency_key)
    if decision is None:
        return False
    meta = _base(project_id, idempotency_key).with_suffix(".json")
    meta.write_text(
        json.dumps({**{k: v for k, v in decision.items() if k != "image_path"}, "accepted": True}, ensure_ascii=False),
        encoding="utf-8",
    )
    return True


def discard(project_id: str, idempotency_key: str) -> None:
    base = _base(project_id, idempotency_key)
    for suffix in (".png", ".json"):
        base.with_suffix(suffix).unlink(missing_ok=True)


__all__ = ["accept", "discard", "load_decision", "record_rejection"]
