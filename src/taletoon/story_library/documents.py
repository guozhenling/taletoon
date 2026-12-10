from __future__ import annotations

from pathlib import Path
import uuid
from xml.etree import ElementTree
import zipfile

MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
SUPPORTED_SUFFIXES = {".txt", ".md", ".docx"}


class StoryDocumentError(ValueError):
    pass


def story_document_root() -> Path:
    return Path("outputs") / "story-library"


def extract_story_document(filename: str, data: bytes) -> str:
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise StoryDocumentError("仅支持 txt、md、docx 文档")
    if len(data) > MAX_DOCUMENT_BYTES:
        raise StoryDocumentError("文档不能超过 10 MB")
    if suffix in {".txt", ".md"}:
        try:
            return data.decode("utf-8-sig").strip()
        except UnicodeDecodeError as exc:
            raise StoryDocumentError("文本文件必须是 UTF-8 编码") from exc
    try:
        with zipfile.ZipFile(__import__("io").BytesIO(data)) as archive:
            xml = archive.read("word/document.xml")
        root = ElementTree.fromstring(xml)
        text = "".join(node.text or "" for node in root.iter() if node.tag.endswith("}t")).strip()
    except (KeyError, OSError, ValueError, zipfile.BadZipFile, ElementTree.ParseError) as exc:
        raise StoryDocumentError("无法读取 docx 文本，请上传未损坏且未加密的文档") from exc
    if not text:
        raise StoryDocumentError("文档未包含可读取文本")
    return text


def store_story_document(story_id: str, version_id: str, filename: str, data: bytes) -> tuple[str, str]:
    extracted = extract_story_document(filename, data)
    root = story_document_root().resolve()
    directory = (root / story_id / version_id / "source").resolve()
    if root not in directory.parents:
        raise StoryDocumentError("非法文档路径")
    directory.mkdir(parents=True, exist_ok=True)
    safe_name = f"{uuid.uuid4().hex}_{Path(filename).name}"
    path = (directory / safe_name).resolve()
    if directory not in path.parents:
        raise StoryDocumentError("非法文档路径")
    path.write_bytes(data)
    return str(path), extracted


def remove_story_path(path_value: str) -> None:
    root = story_document_root().resolve()
    path = Path(path_value).resolve()
    if root not in path.parents:
        raise StoryDocumentError("非法文档删除路径")
    if path.exists():
        path.unlink()
