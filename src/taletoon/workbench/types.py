"""Progress reporting contract shared between the orchestrator and the
workbench task runner.

The orchestrator emits progress at stage boundaries without knowing about the
workbench task tables: it just calls the ``progress`` callable it was given.
The workbench runner supplies an implementation that writes an event row,
bumps the task's ``stage``/``updated_at``, and commits so pollers see progress.
CLI entry points pass ``None`` (no-op), preserving existing behavior.

Callers may pass ``details`` as either the 4th positional arg or a keyword.
"""

from collections.abc import Callable

# (stage, level, message, details) -> None
ProgressCallback = Callable[[str, str, str, "dict | None"], None]


def null_progress(
    _stage: str,
    _level: str,
    _message: str,
    _details: "dict | None" = None,
    **_kwargs: object,
) -> None:
    """Default no-op progress sink used when no callback is supplied."""
    return None
