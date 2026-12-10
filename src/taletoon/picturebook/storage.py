from __future__ import annotations

import json
from pathlib import Path
import shutil
from typing import Any
import zipfile

from taletoon.picturebook.schemas import StoredPath

AUDIT_MANIFEST_FILENAME = "绘本复刻清单.json"
LEGACY_MANIFEST_FILENAME = "manifest.json"
AUDIT_BUNDLE_FILENAME = "绘本资产包.zip"
LEGACY_BUNDLE_FILENAME = "picturebook-assets.zip"


def get_picturebook_output_root() -> Path:
    return Path("outputs") / "picturebooks"


def get_project_dir(project_id: str) -> Path:
    root = get_picturebook_output_root().resolve()
    project_dir = (root / project_id).resolve()
    if root not in project_dir.parents and project_dir != root:
        raise ValueError("Invalid picturebook project path")
    project_dir.mkdir(parents=True, exist_ok=True)
    for name in ("images", "audio", "video", "subtitles", "reports"):
        (project_dir / name).mkdir(parents=True, exist_ok=True)
    return project_dir


def remove_project_dir(project_id: str) -> None:
    """Remove an existing project directory without creating any path on disk."""
    root = get_picturebook_output_root().resolve()
    project_dir = (root / project_id).resolve()
    if root not in project_dir.parents:
        raise ValueError("Invalid picturebook project path")
    if project_dir.exists():
        shutil.rmtree(project_dir)


def write_project_file(project_id: str, relative_path: str, data: bytes) -> StoredPath:
    project_dir = get_project_dir(project_id)
    path = (project_dir / relative_path).resolve()
    if project_dir not in path.parents:
        raise ValueError("Invalid picturebook asset path")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return StoredPath(path=path, relative_path=str(path.relative_to(project_dir)))


def write_project_text(project_id: str, relative_path: str, text: str) -> StoredPath:
    return write_project_file(project_id, relative_path, text.encode("utf-8"))


def copy_project_file(project_id: str, source_relative_path: str, target_relative_path: str) -> StoredPath:
    project_dir = get_project_dir(project_id)
    source = (project_dir / source_relative_path).resolve()
    target = (project_dir / target_relative_path).resolve()
    if project_dir not in source.parents or project_dir not in target.parents:
        raise ValueError("Invalid picturebook asset path")
    if not source.exists():
        raise FileNotFoundError(source)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    return StoredPath(path=target, relative_path=str(target.relative_to(project_dir)))


def write_manifest(project_id: str, manifest: dict[str, Any], filename: str = LEGACY_MANIFEST_FILENAME) -> StoredPath:
    return write_project_text(
        project_id,
        filename,
        json.dumps(manifest, ensure_ascii=False, indent=2),
    )


def build_asset_bundle(project_id: str, filename: str = LEGACY_BUNDLE_FILENAME) -> Path:
    project_dir = get_project_dir(project_id)
    zip_path = project_dir / filename
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(project_dir.rglob("*")):
            if path.is_file() and path != zip_path:
                archive.write(path, path.relative_to(project_dir))
    return zip_path
