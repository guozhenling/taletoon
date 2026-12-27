"""Where downloads go.

A download link normally hands the file to the browser. When a folder is set
in ``.env`` (``IMAGE_DOWNLOAD_DIR``, ``VIDEO_DOWNLOAD_DIR``), the page sends
``POST`` to the same address instead and TaleToon copies the file there,
under the same readable name. The app runs on the person's own computer, so
the folder is simply a folder on it.
"""

from __future__ import annotations

import filecmp
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Literal

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from taletoon.config import Settings

Kind = Literal["image", "video"]
_ENV = {"image": "IMAGE_DOWNLOAD_DIR", "video": "VIDEO_DOWNLOAD_DIR"}
_MAX_NAME = 180  # characters; most file systems stop at 255 bytes, and Chinese takes 3 bytes each


def join_name(*parts: str) -> str:
    """The one style for every download: the parts that say something, joined by " - "."""
    return " - ".join(part for part in parts if part)


def safe_file_name(name: str) -> str:
    """A name any system accepts, with its extension kept."""
    cleaned = re.sub(r"[\\/:*?\"<>|\x00-\x1f]+", "_", name).strip(" .")
    stem, dot, extension = cleaned.rpartition(".")
    if not dot:
        stem, extension = cleaned, ""
    while len(stem.encode()) > _MAX_NAME:
        stem = stem[:-1]
    return f"{stem.strip() or 'file'}{dot}{extension}"


def folder_for(kind: Kind) -> Path | None:
    settings = Settings()
    value = (settings.image_download_dir if kind == "image" else settings.video_download_dir).strip()
    return Path(value).expanduser().resolve() if value else None


def folder_problem(kind: Kind) -> str | None:
    """Why the chosen folder cannot be used, or None. Creates it when it is missing."""
    folder = folder_for(kind)
    if folder is None:
        return None
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=folder):
            return None
    except OSError as exc:
        return f"{folder}（{exc.strerror or exc}）"


def _free_place(folder: Path, name: str, source: Path) -> tuple[Path, bool]:
    """Where to put the file: (path, already there). A different file is never overwritten."""
    stem, suffix = Path(name).stem, Path(name).suffix
    number = 1
    while True:
        target = folder / (name if number == 1 else f"{stem} ({number}){suffix}")
        if not target.exists():
            return target, False
        if target.is_file() and filecmp.cmp(source, target, shallow=False):
            return target, True
        number += 1


def save_copy(source: Path, name: str, kind: Kind, subfolder: str = "") -> Path:
    folder = folder_for(kind)
    if folder is None:
        raise HTTPException(status_code=409, detail=f"还没有设置下载文件夹（.env 的 {_ENV[kind]}）")
    if subfolder:
        folder /= safe_file_name(subfolder)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        target, already = _free_place(folder, safe_file_name(name), source)
        if not already:
            handle, temporary = tempfile.mkstemp(dir=folder, prefix=".taletoon-")
            os.close(handle)
            try:
                shutil.copyfile(source, temporary)
                os.chmod(temporary, 0o644)
                os.replace(temporary, target)
            except BaseException:
                Path(temporary).unlink(missing_ok=True)
                raise
        return target
    except OSError as exc:
        raise HTTPException(
            status_code=409, detail=f"存不进这个文件夹：{folder}（{exc.strerror or exc}）。请检查 .env 的 {_ENV[kind]}"
        ) from exc


def deliver(
    request: Request,
    path: Path,
    *,
    name: str,
    media_type: str,
    kind: Kind,
    subfolder: str = "",
    inline: bool = False,
    headers: dict[str, str] | None = None,
) -> Response:
    """GET hands the file to the browser, POST saves it to the chosen folder."""
    if request.method == "POST":
        saved = save_copy(Path(path), name, kind, subfolder)
        return JSONResponse({"name": saved.name, "folder": str(saved.parent)})
    return FileResponse(
        path,
        media_type=media_type,
        filename=safe_file_name(name),
        content_disposition_type="inline" if inline else "attachment",
        headers=headers,
    )
