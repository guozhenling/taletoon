"""Workbench task runner: spawns and observes background picture-book / fairy-tale tasks.

``WorkbenchTaskRunner`` is composed from focused mixins in ``workbench/task_runner/``:

- ``core``                   submission, worker threads, progress events, terminal states
- ``story_planning``         story review, episode planning, series chapter setup
- ``picturebook_stages``     legacy per-stage picture-book tasks
- ``comic_tasks``            comic episode pipeline, page retry, character designs
- ``automatic_production``   end-to-end automatic orchestration
- ``production_submission``  submitting graph-based production jobs
- ``production_control``     pause / resume / retry / cancel / crash recovery
- ``production_execution``   seeding and scheduling the production graph
- ``planning_nodes`` / ``media_nodes``  per-node handlers for the production graph

This module stays the stable import point for the API layer and tests.
"""

from __future__ import annotations

from taletoon.workbench.automatic_adapter import FairyTaleAutomaticProductionAdapter  # noqa: F401 - public re-export
from taletoon.workbench.automatic_support import FairyTaleAutomaticProviderSeams  # noqa: F401 - public re-export
from taletoon.workbench.errors import (
    AutomaticTaskConflictError,  # noqa: F401 - public re-export
    AutomaticTaskNotFoundError,  # noqa: F401 - public re-export
    CharacterDesignStageError,  # noqa: F401 - public re-export
    PicturebookStageError,  # noqa: F401 - public re-export
    TaskCancellationError,  # noqa: F401 - public re-export
    TaskCancelledError,  # noqa: F401 - public re-export
    TaskPausedError,  # noqa: F401 - public re-export
    _failure_stage,  # noqa: F401 - public re-export
    _http_status_code_from_error_message,  # noqa: F401 - public re-export
    _is_retryable_production_error,  # noqa: F401 - public re-export
    _map_error,  # noqa: F401 - public re-export
    _provider_diagnostic,  # noqa: F401 - public re-export
)
from taletoon.workbench.picturebook_support import (
    _raise_if_picturebook_stage_failed,  # noqa: F401 - public re-export
    _validate_picturebook_project_ready,  # noqa: F401 - public re-export
)
from taletoon.workbench.task_runner.automatic_production import AutomaticProductionMixin
from taletoon.workbench.task_runner.comic_tasks import ComicTasksMixin
from taletoon.workbench.task_runner.core import TaskCoreMixin
from taletoon.workbench.task_runner.media_nodes import MediaNodeHandlersMixin
from taletoon.workbench.task_runner.picturebook_stages import PicturebookStagesMixin
from taletoon.workbench.task_runner.planning_nodes import PlanningNodeHandlersMixin
from taletoon.workbench.task_runner.production_control import ProductionControlMixin
from taletoon.workbench.task_runner.production_execution import ProductionExecutionMixin
from taletoon.workbench.task_runner.production_submission import ProductionSubmissionMixin
from taletoon.workbench.task_runner.story_planning import StoryPlanningMixin


class WorkbenchTaskRunner(
    TaskCoreMixin,
    StoryPlanningMixin,
    PicturebookStagesMixin,
    ComicTasksMixin,
    AutomaticProductionMixin,
    ProductionSubmissionMixin,
    ProductionControlMixin,
    ProductionExecutionMixin,
    PlanningNodeHandlersMixin,
    MediaNodeHandlersMixin,
):
    """Spawns and observes background workbench tasks.

    A single shared instance is used by the API layer; the in-process worker
    threads it spawns are daemons, so they never block process exit.
    """


# Module-level singleton used by the API layer.
runner = WorkbenchTaskRunner()
