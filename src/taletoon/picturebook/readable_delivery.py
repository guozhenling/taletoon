"""Human-readable bilingual MP4/SRT exports for fairy-tale projects."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import shutil
from typing import Any
import zipfile

from PIL import Image

from taletoon.db.models import PicturebookAsset, PicturebookDeliveryVariant, PicturebookProject, StorySeriesChapterRun
from taletoon.picturebook.fairy_tale_intro_package import english_story_title
from taletoon.picturebook.storage import get_picturebook_output_root
from taletoon.story_library.odyssey_catalog import get_odyssey_chapter


@dataclass(frozen=True)
class DeliveryPackage:
    project_id: str
    directory: Path
    manifest: dict[str, Any]


def _safe_name(value: str, fallback: str) -> str:
    cleaned = re.sub(r"[\\/:*?\"<>|\n\r\t]+", "_", str(value or "")).strip(" ._")
    return cleaned or fallback


def readable_delivery_filename(
    series_title: str, chapter_no: int, chapter_title: str, language: str, extension: str
) -> str:
    """Return the stable, human-readable identity shared by chapter exports."""
    suffix = str(extension or "").lstrip(".")
    if not suffix:
        raise ValueError("delivery filename requires an extension")
    return (
        f"{_safe_name(series_title, 'series')}__第{int(chapter_no):02d}章__"
        f"{_safe_name(chapter_title, 'chapter')}__{_safe_name(language, 'language')}.{suffix}"
    )


def _chapter_delivery_context(project: PicturebookProject) -> tuple[str, int, str] | None:
    chapter_key = str((project.story_brief or {}).get("source_id") or "")
    if not chapter_key.startswith("odyssey-"):
        return None
    chapter = get_odyssey_chapter(chapter_key)
    return "奥德赛", chapter.chapter_no, chapter.title_zh


def _variant_chapter_context(
    project: PicturebookProject,
    variant: PicturebookDeliveryVariant,
    *,
    session=None,
) -> tuple[str, int, str] | None:
    """Resolve shared-series identity from variant metadata, not global project state."""
    policy = dict(variant.asset_reuse_policy_json or {})
    chapter_key = str(policy.get("chapter_key") or "")
    chapter_run_id = str(policy.get("chapter_run_id") or "")
    if not chapter_key and session is not None and chapter_run_id:
        run = (
            session.query(StorySeriesChapterRun)
            .filter_by(
                run_id=chapter_run_id,
                project_id=project.project_id,
            )
            .one_or_none()
        )
        chapter_key = str(run.chapter_key or "") if run is not None else ""
    if not chapter_key:
        chapter_key = str((project.story_brief or {}).get("source_id") or "")
    if not chapter_key.startswith("odyssey-"):
        return None
    chapter = get_odyssey_chapter(chapter_key)
    return "奥德赛", chapter.chapter_no, chapter.title_zh


def _chapter_stem(context: tuple[str, int, str], language: str, extension: str) -> str:
    filename = readable_delivery_filename(*context, language, extension)
    return filename.rsplit(".", 1)[0]


def _artifact_path(session, project_id: str, entry: dict[str, Any], kind: str) -> Path | None:
    ids = entry.get("artifact_ids") or []
    for asset_id in ids:
        asset = session.query(PicturebookAsset).filter_by(asset_id=asset_id, project_id=project_id).one_or_none()
        if asset and Path(asset.path).is_file():
            return Path(asset.path).resolve()
    output_paths = entry.get("output_paths") or {}
    for _key, value in output_paths.items():
        path = Path(str(value))
        if kind == "video" and path.suffix.lower() == ".mp4":
            return path.resolve() if path.is_file() else None
        if kind == "subtitle" and path.suffix.lower() in {".srt", ".vtt"}:
            return path.resolve() if path.is_file() else None
    return None


def _episode_files(session, project_id: str, variant: PicturebookDeliveryVariant) -> list[dict[str, Any]]:
    manifest = variant.output_manifest_json or {}
    episodes = manifest.get("episodes") if isinstance(manifest, dict) else {}
    rows: list[dict[str, Any]] = []
    for episode_no, episode in (episodes or {}).items():
        nodes = (episode or {}).get("nodes") or {}
        video = next(
            (
                value
                for value in nodes.values()
                if (value or {}).get("node_type") == "video_compose"
                or "video" in str((value or {}).get("node_type", ""))
            ),
            {},
        )
        subtitle = next(
            (
                value
                for value in nodes.values()
                if (value or {}).get("node_type") == "subtitle_timeline"
                or "subtitle" in str((value or {}).get("node_type", ""))
            ),
            {},
        )
        video_path = _artifact_path(session, project_id, video, "video")
        subtitle_path = _artifact_path(session, project_id, subtitle, "subtitle")
        page_turn: dict[str, Any] = {}
        for asset_id in video.get("artifact_ids") or []:
            asset = (
                session.query(PicturebookAsset)
                .filter_by(
                    asset_id=asset_id,
                    project_id=project_id,
                )
                .one_or_none()
            )
            if asset is not None and isinstance((asset.asset_metadata or {}).get("page_turn"), dict):
                page_turn = dict(asset.asset_metadata["page_turn"])
                break
        ready = (
            str(variant.status or "").lower() in {"succeeded", "ready", "completed"}
            and str(video.get("status") or "").lower() in {"succeeded", "ready", "completed"}
            and str(subtitle.get("status") or "").lower() in {"succeeded", "ready", "completed"}
            and video_path is not None
            and subtitle_path is not None
        )
        rows.append(
            {
                "episode_no": int(episode_no),
                "video": video_path,
                "subtitle": subtitle_path,
                "ready": ready,
                "page_turn": page_turn,
            }
        )
    return sorted(rows, key=lambda row: row["episode_no"])


def _node_entry(variant: PicturebookDeliveryVariant, episode_no: str, node_type: str) -> dict[str, Any]:
    episodes = dict((variant.output_manifest_json or {}).get("episodes") or {})
    nodes = dict((episodes.get(episode_no) or {}).get("nodes") or {})
    return next(
        (dict(entry or {}) for entry in nodes.values() if str((entry or {}).get("node_type") or "") == node_type),
        {},
    )


def _reported_file(entry: dict[str, Any], key: str, suffix: str) -> Path | None:
    output_paths = dict(entry.get("output_paths") or {})
    value = output_paths.get(key)
    if value is None and key == "plain_video":
        value = output_paths.get("video")
    path = Path(str(value or ""))
    return path.resolve() if path.is_file() and path.suffix.lower() == suffix else None


def _matched_delivery_pair(
    variants: list[PicturebookDeliveryVariant],
) -> tuple[PicturebookDeliveryVariant, PicturebookDeliveryVariant] | None:
    for english in variants:
        if english.language != "en":
            continue
        chinese = next(
            (
                candidate
                for candidate in variants
                if candidate.language == "zh" and candidate.base_variant_id == english.delivery_variant_id
            ),
            None,
        )
        if chinese is not None:
            return english, chinese
    return None


def _delivery_set_sources(
    english: PicturebookDeliveryVariant,
    chinese: PicturebookDeliveryVariant,
    bilingual_english: PicturebookDeliveryVariant | None = None,
) -> list[dict[str, Any]]:
    english_episodes = dict((english.output_manifest_json or {}).get("episodes") or {})
    chinese_episodes = dict((chinese.output_manifest_json or {}).get("episodes") or {})
    bilingual_episodes = (
        dict((bilingual_english.output_manifest_json or {}).get("episodes") or {})
        if bilingual_english is not None
        else {}
    )
    rows: list[dict[str, Any]] = []
    episode_keys = set(english_episodes) & set(chinese_episodes)
    if bilingual_english is not None:
        episode_keys &= set(bilingual_episodes)
    for episode_no in sorted(episode_keys, key=int):
        en_video = _node_entry(english, episode_no, "video_compose")
        en_subtitle = _node_entry(english, episode_no, "subtitle_timeline")
        zh_video = _node_entry(chinese, episode_no, "video_compose")
        zh_subtitle = _node_entry(chinese, episode_no, "subtitle_timeline")
        artifacts = {
            "english_video": _reported_file(en_video, "plain_video", ".mp4"),
            "chinese_video": _reported_file(zh_video, "plain_video", ".mp4"),
            "chinese_captioned_video": _reported_file(zh_video, "captioned_video", ".mp4"),
            "english_subtitle": _reported_file(en_subtitle, "subtitle", ".srt"),
            "chinese_subtitle": _reported_file(zh_subtitle, "subtitle", ".srt"),
        }
        if bilingual_english is not None:
            bilingual_video = _node_entry(bilingual_english, episode_no, "video_compose")
            bilingual_subtitle = _node_entry(bilingual_english, episode_no, "subtitle_timeline")
            artifacts["english_bilingual_video"] = _reported_file(bilingual_video, "plain_video", ".mp4")
            artifacts["english_bilingual_captioned_video"] = _reported_file(bilingual_video, "captioned_video", ".mp4")
            artifacts["english_bilingual_subtitle"] = _reported_file(bilingual_subtitle, "subtitle", ".srt")
        # Variant status can remain stale after a recovered production job. The
        # actual succeeded nodes and files are the source of truth for delivery.
        ready = all(path is not None for path in artifacts.values())
        rows.append({"episode_no": int(episode_no), "ready": ready, "sources": artifacts})
    return rows


def build_readable_delivery_package(session, project_id: str) -> DeliveryPackage:
    project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
    if project is None:
        raise LookupError("项目不存在")
    variants = (
        session.query(PicturebookDeliveryVariant)
        .filter_by(project_id=project_id)
        .order_by(PicturebookDeliveryVariant.id.desc())
        .all()
    )
    source_title = str((project.story_brief or {}).get("source_title_zh") or project.title or "童话")
    source_title = source_title.replace("童话漫画-", "", 1)
    chapter_context = _chapter_delivery_context(project)
    sequence = max(1, sum(1 for variant in variants if variant.language == "en"))
    date_text = (project.created_at.date() if project.created_at else None) or __import__("datetime").date.today()
    root = get_picturebook_output_root().resolve() / "deliveries"
    directory = root / f"{_safe_name(source_title, 'fairy-tale')}__第{sequence:02d}次制作__{date_text.isoformat()}"
    manifest: dict[str, Any] = {
        "project_id": project_id,
        "directory": str(directory),
        "languages": {},
        "zip_ready": True,
    }
    directory.mkdir(parents=True, exist_ok=True)
    pair = _matched_delivery_pair(variants)
    if pair is not None:
        english_variant, chinese_variant = pair
        chapter_context = _variant_chapter_context(project, english_variant, session=session)
        bilingual_variant = next(
            (
                item
                for item in variants
                if item.language == "en"
                and str((item.asset_reuse_policy_json or {}).get("intro_language") or "") == "zh"
            ),
            None,
        )
        source_rows = (
            _delivery_set_sources(english_variant, chinese_variant, bilingual_variant)
            if bilingual_variant is not None
            else []
        )
        if source_rows:
            entries: list[dict[str, Any]] = []
            for row in source_rows:
                episode = row["episode_no"]
                chinese_prefix = (
                    f"{_safe_name(source_title, 'fairy-tale')}__第{sequence:02d}次制作__第{episode:02d}集__"
                )
                if chapter_context:
                    chinese_prefix = _chapter_stem(chapter_context, "中文", "mp4") + "__"
                english_title = _safe_name(
                    english_story_title(str((project.story_brief or {}).get("source_title_en") or source_title)),
                    "fairy-tale",
                )
                english_prefix = f"{english_title}__Production_{sequence:02d}__Episode_{episode:02d}__"
                if chapter_context:
                    english_prefix = _chapter_stem(chapter_context, "English", "mp4") + "__"
                names = {
                    "english_video": directory / "English" / f"{english_prefix}EN_No_Subtitles.mp4",
                    "chinese_video": directory / "中文" / f"{chinese_prefix}中文无字幕.mp4",
                    "chinese_captioned_video": directory / "中文" / f"{chinese_prefix}中文字幕.mp4",
                    "english_subtitle": directory / "English" / f"{english_prefix}EN_Subtitles.srt",
                    "chinese_subtitle": directory / "中文" / f"{chinese_prefix}中文字幕.srt",
                }
                if bilingual_variant is not None:
                    names["english_bilingual_video"] = directory / "English" / f"{english_prefix}中文片头英文正文.mp4"
                    names["english_bilingual_captioned_video"] = (
                        directory / "English" / f"{english_prefix}中文片头英文正文__中英字幕.mp4"
                    )
                    names["english_bilingual_subtitle"] = directory / "English" / f"{english_prefix}中英双语字幕.srt"
                artifacts: dict[str, str] = {}
                for key, target in names.items():
                    source = row["sources"].get(key)
                    if source is not None:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(source, target)
                        artifacts[key] = str(target)
                entries.append({"episode_no": episode, "ready": bool(row["ready"]), "artifacts": artifacts})
            ready = bool(entries) and all(entry["ready"] for entry in entries)
            manifest["delivery_set"] = {"ready": ready, "episodes": entries}
            manifest["zip_ready"] = ready
            manifest["languages"] = {"en": {"ready": ready, "episodes": []}, "zh": {"ready": ready, "episodes": []}}
            if bilingual_variant is not None:
                manifest["languages"]["en_bilingual"] = {"ready": ready, "episodes": []}
            portrait = next(
                (
                    asset
                    for asset in session.query(PicturebookAsset)
                    .filter_by(project_id=project_id)
                    .order_by(PicturebookAsset.id.desc())
                    .all()
                    if (asset.asset_metadata or {}).get("cover_kind") == "portrait_platform"
                    and Path(asset.path).is_file()
                ),
                None,
            )
            if portrait is not None:
                try:
                    with Image.open(portrait.path) as image:
                        valid = image.size == (1080, 1920) and Path(portrait.path).suffix.lower() in {".jpg", ".jpeg"}
                except (OSError, ValueError):
                    valid = False
                if valid:
                    cover_name = f"{_safe_name(source_title, 'fairy-tale')}__第{sequence:02d}次制作__竖版封面.jpg"
                    if chapter_context:
                        cover_name = _chapter_stem(chapter_context, "中文", "jpg") + "__竖版封面.jpg"
                    target = directory / "封面" / cover_name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(portrait.path, target)
                    manifest["languages"]["zh"]["cover"] = str(target)
                    manifest["delivery_set"]["cover"] = str(target)
            if bilingual_variant is not None and not manifest["delivery_set"].get("cover"):
                manifest["delivery_set"]["ready"] = False
                manifest["zip_ready"] = False
            return DeliveryPackage(project_id=project_id, directory=directory, manifest=manifest)
    for language, label in (("zh", "中文"), ("en", "English")):
        variant = next((item for item in variants if item.language == language), None)
        language_chapter_context = (
            _variant_chapter_context(project, variant, session=session) if variant is not None else None
        )
        language_dir = directory / label
        language_rows = _episode_files(session, project_id, variant) if variant else []
        entries = []
        for row in language_rows:
            episode = row["episode_no"]
            prefix = f"{_safe_name(source_title, 'fairy-tale')}__第{sequence:02d}次制作__第{episode:02d}集__"
            if language_chapter_context:
                prefix = (
                    _chapter_stem(language_chapter_context, "中文" if language == "zh" else "English", "mp4") + "__"
                )
            if language == "zh":
                video_name, subtitle_name = prefix + "中文.mp4", prefix + "中文字幕.srt"
            else:
                english = _safe_name(
                    english_story_title(str((project.story_brief or {}).get("source_title_en") or source_title)),
                    "fairy-tale",
                )
                prefix = f"{english}__Production_{sequence:02d}__Episode_{episode:02d}__"
                video_name, subtitle_name = prefix + "EN.mp4", prefix + "EN_Subtitles.srt"
            item = {
                "episode_no": episode,
                "ready": bool(row["ready"]),
                "video": None,
                "subtitle": None,
                "page_turn": dict(row.get("page_turn") or {}),
            }
            if row["ready"]:
                language_dir.mkdir(parents=True, exist_ok=True)
                video_target, subtitle_target = language_dir / video_name, language_dir / subtitle_name
                shutil.copy2(row["video"], video_target)
                shutil.copy2(row["subtitle"], subtitle_target)
                item["video"], item["subtitle"] = str(video_target), str(subtitle_target)
            entries.append(item)
        if not entries:
            manifest["zip_ready"] = False
        if entries and not all(item["ready"] for item in entries):
            manifest["zip_ready"] = False
        manifest["languages"][language] = {
            "ready": bool(entries) and all(item["ready"] for item in entries),
            "episodes": entries,
        }
    portrait = next(
        (
            asset
            for asset in session.query(PicturebookAsset)
            .filter_by(project_id=project_id)
            .order_by(PicturebookAsset.id.desc())
            .all()
            if (asset.asset_metadata or {}).get("cover_kind") == "portrait_platform" and Path(asset.path).is_file()
        ),
        None,
    )
    if portrait is not None:
        try:
            with Image.open(portrait.path) as image:
                valid = image.size == (1080, 1920) and Path(portrait.path).suffix.lower() in {".jpg", ".jpeg"}
        except (OSError, ValueError):
            valid = False
        if valid:
            cover_name = f"{_safe_name(source_title, 'fairy-tale')}__第{sequence:02d}次制作__竖版封面.jpg"
            if language_chapter_context:
                cover_name = _chapter_stem(language_chapter_context, "中文", "jpg") + "__竖版封面.jpg"
            target = directory / "封面" / cover_name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(portrait.path, target)
            manifest["languages"]["zh"]["cover"] = str(target)
    return DeliveryPackage(project_id=project_id, directory=directory, manifest=manifest)


def get_delivery_file(package: DeliveryPackage, language: str, kind: str, episode_no: int = 1) -> Path:
    delivery_set = dict(package.manifest.get("delivery_set") or {})
    if delivery_set:
        if kind == "cover":
            cover = dict(package.manifest.get("languages", {}).get(language) or {}).get("cover") or dict(
                package.manifest.get("delivery_set") or {}
            ).get("cover")
            if not cover:
                raise RuntimeError("竖版封面尚未通过质量检查")
            return Path(cover)
        artifact_key = {
            ("en", "video"): "english_video",
            ("en", "plain_video"): "english_video",
            ("en", "subtitle"): "english_subtitle",
            ("en_bilingual", "video"): "english_bilingual_video",
            ("en_bilingual", "plain_video"): "english_bilingual_video",
            ("en_bilingual", "subtitle"): "english_bilingual_subtitle",
            ("zh", "video"): "chinese_video",
            ("zh", "plain_video"): "chinese_video",
            ("zh", "subtitle"): "chinese_subtitle",
        }.get((language, kind))
        entry = next((item for item in delivery_set.get("episodes") or [] if item["episode_no"] == episode_no), None)
        if not artifact_key or not entry or not entry.get("artifacts", {}).get(artifact_key):
            raise RuntimeError("该交付文件尚未准备完成")
        return Path(entry["artifacts"][artifact_key])
    if language not in package.manifest["languages"] or kind not in {"video", "subtitle", "cover"}:
        raise LookupError("交付文件不存在")
    if kind == "cover":
        cover = package.manifest["languages"][language].get("cover")
        if not cover:
            raise RuntimeError("竖版封面尚未通过质量检查")
        return Path(cover)
    entry = next(
        (item for item in package.manifest["languages"][language]["episodes"] if item["episode_no"] == episode_no), None
    )
    if not entry or not entry["ready"] or not entry[kind]:
        raise RuntimeError("该语言的 MP4 和 SRT 尚未全部通过质量检查")
    return Path(entry[kind])


def build_delivery_zip(package: DeliveryPackage) -> Path:
    if not package.manifest.get("zip_ready"):
        raise RuntimeError("中英文 MP4 和 SRT 尚未全部准备完成")
    zip_path = package.directory.with_suffix(".zip")
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        delivery_set = dict(package.manifest.get("delivery_set") or {})
        if delivery_set:
            for episode in delivery_set.get("episodes") or []:
                for artifact in episode.get("artifacts", {}).values():
                    archive.write(artifact, Path(artifact).relative_to(package.directory))
            cover = delivery_set.get("cover")
            if cover:
                archive.write(cover, Path(cover).relative_to(package.directory))
            return zip_path
        for language in package.manifest["languages"].values():
            for episode in language["episodes"]:
                archive.write(episode["video"], Path(episode["video"]).relative_to(package.directory))
                archive.write(episode["subtitle"], Path(episode["subtitle"]).relative_to(package.directory))
    return zip_path


__all__ = [
    "DeliveryPackage",
    "build_delivery_zip",
    "build_readable_delivery_package",
    "get_delivery_file",
    "readable_delivery_filename",
]
