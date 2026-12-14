"""What a production will cost, before it starts, and what it did cost.

Counts come from the plan: one image per character sheet, one per comic page
(four storyboard frames share a page, leftovers get a page each, exactly as
``comic_panel_service`` lays them out), two covers; narration is read in
English and in Chinese; every page gets one multimodal character review.
Prices are the person's own, in ``.env`` (all optional; with no price, only the
counts are shown):

* ``PRICE_IMAGE``: per generated image,
* ``PRICE_TTS_PER_1K_CHARS``: per 1,000 narration characters,
* ``PRICE_REVIEW``: per multimodal review call,
* ``PRICE_TEXT_PER_1K_TOKENS``: per 1,000 text-model tokens,
* ``PRICE_CURRENCY``: shown next to the totals (default USD).

Actual spend is counted from the usage ledger (``picturebook.usage``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from taletoon.config import Settings

COVER_IMAGES = 2
PANELS_PER_PAGE = 4


@dataclass(frozen=True)
class Prices:
    image: float
    tts_per_1k_chars: float
    review: float
    text_per_1k_tokens: float
    currency: str

    @property
    def any(self) -> bool:
        return any((self.image, self.tts_per_1k_chars, self.review, self.text_per_1k_tokens))


def prices(settings: Settings | None = None) -> Prices:
    s = settings or Settings()
    return Prices(
        image=float(s.price_image or 0),
        tts_per_1k_chars=float(s.price_tts_per_1k_chars or 0),
        review=float(s.price_review or 0),
        text_per_1k_tokens=float(s.price_text_per_1k_tokens or 0),
        currency=str(s.price_currency or "USD"),
    )


def pages_for_frames(frame_count: int) -> int:
    return frame_count // PANELS_PER_PAGE + frame_count % PANELS_PER_PAGE


def estimate_production(*, frames_per_episode: list[int], characters: int, narration_chars: int) -> dict[str, Any]:
    """Counts and, where prices are set, the expected spend of the paid steps still ahead."""
    pages = sum(pages_for_frames(count) for count in frames_per_episode)
    images = characters + pages + COVER_IMAGES
    tts_chars = narration_chars * 2  # English narration plus its Chinese localisation
    p = prices()
    cost = None
    if p.any:
        cost = round(images * p.image + tts_chars / 1000 * p.tts_per_1k_chars + pages * p.review, 2)
    return {
        "pages": pages,
        "character_sheets": characters,
        "images": images,
        "narration_chars": tts_chars,
        "reviews": pages,
        "cost": cost,
        "currency": p.currency,
        "priced": p.any,
    }


def actual_cost(usage: dict[str, float]) -> float | None:
    """Spend from counted usage (``images``, ``tts_chars``, ``reviews``, ``text_tokens``)."""
    p = prices()
    if not p.any:
        return None
    return round(
        usage.get("images", 0) * p.image
        + usage.get("tts_chars", 0) / 1000 * p.tts_per_1k_chars
        + usage.get("reviews", 0) * p.review
        + usage.get("text_tokens", 0) / 1000 * p.text_per_1k_tokens,
        2,
    )


__all__ = ["COVER_IMAGES", "Prices", "actual_cost", "estimate_production", "pages_for_frames", "prices"]
