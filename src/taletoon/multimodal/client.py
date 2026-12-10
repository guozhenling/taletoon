"""Provider-neutral multimodal client boundary (Task 2).

``MultimodalClient`` is a Protocol the analyzer depends on; tests inject a fake.
``MultimodalError`` is the failure type the analyzer turns into a persisted
``failed`` row (never a fake-success analysis).
"""

from __future__ import annotations

from typing import Protocol

from taletoon.multimodal.schemas import MultimodalAnalysisResult, MultimodalContentInput


class MultimodalError(RuntimeError):
    """Raised when a multimodal provider call fails (network, auth, bad response)."""


class MultimodalClient(Protocol):
    def analyze_content(self, inputs: MultimodalContentInput) -> MultimodalAnalysisResult: ...
