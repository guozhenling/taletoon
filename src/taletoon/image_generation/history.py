"""What the image tool made, and with which settings.

Each run is one small JSON file next to the images, so runs that finish at the
same time never write to the same file. Reference images are kept once each,
named after their content, so a past run can be repeated.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import tempfile

from pydantic import ValidationError

from taletoon.image_generation.schemas import GenerationRun

REFERENCES = "references"
MASKS = "masks"
RUNS = "runs"
# Enough for the page; older runs stay on disk.
MAX_RUNS_READ = 400


def _write(path: Path, data: bytes) -> None:
    """Write through a temporary file, so a reader never sees half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    with os.fdopen(handle, "wb") as file:
        file.write(data)
    os.replace(temporary, path)


def save_reference(data: bytes, suffix: str, output_dir: Path, folder: str = REFERENCES) -> Path:
    path = Path(output_dir) / folder / f"{hashlib.sha256(data).hexdigest()[:24]}{suffix}"
    if not path.exists():
        _write(path, data)
    return path


def save_run(run: GenerationRun, output_dir: Path) -> None:
    stamp = run.created_at.strftime("%Y%m%d-%H%M%S-%f")
    _write(Path(output_dir) / RUNS / f"{stamp}-{run.run_id}.json", run.model_dump_json().encode())


def find_run(output_dir: Path, filename: str) -> GenerationRun | None:
    """The run that made this image, however old it is."""
    for path in sorted((Path(output_dir) / RUNS).glob("*.json"), reverse=True):
        try:
            text = path.read_text(encoding="utf-8")
            if filename in text:
                run = GenerationRun.model_validate_json(text)
                if filename in run.images:
                    return run
        except (OSError, ValueError):
            continue
    return None


def list_batches(output_dir: Path, limit: int = 30) -> list[list[GenerationRun]]:
    """Runs grouped by batch, newest batch first. Runs whose images are gone are left out."""
    batches: dict[str, list[GenerationRun]] = {}
    files = sorted((Path(output_dir) / RUNS).glob("*.json"), reverse=True)
    for path in files[:MAX_RUNS_READ]:
        try:
            run = GenerationRun.model_validate_json(path.read_bytes())
        except (OSError, ValidationError):
            continue
        run.images = [name for name in run.images if (Path(output_dir) / name).is_file()]
        if run.images:
            batches.setdefault(run.batch_id, []).insert(0, run)
    return list(batches.values())[:limit]
