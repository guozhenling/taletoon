"""Human-readable bilingual MP4/SRT exports for fairy-tale projects."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import shutil
from typing import Any
import zipfile

from PIL import Image

from taletoon.db.models import (
    PicturebookAsset,
    PicturebookDeliveryVariant,
    PicturebookProject,
    StoryAdaptationRecord,
    StoryLibraryItem,
    StorySeriesChapterRun,
)
from taletoon.downloads import join_name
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
    stem = _chapter_stem((series_title, chapter_no, chapter_title))
    return f"{join_name(stem, _safe_name(language, 'language'))}.{suffix}"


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


def _chapter_stem(context: tuple[str, int, str]) -> str:
    series_title, chapter_no, chapter_title = context
    return join_name(
        _safe_name(series_title, "series"), f"第{int(chapter_no):02d}章", _safe_name(chapter_title, "chapter")
    )


def _repeat_zh(sequence: int) -> str:
    """Only a second or later production of a story needs a number to tell it apart."""
    return f"第{sequence}次制作" if sequence > 1 else ""


def _repeat_en(sequence: int) -> str:
    return f"Production {sequence}" if sequence > 1 else ""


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


@dataclass(frozen=True)
class _DeliveryNaming:
    """File-name conventions shared by every artifact in one delivery package."""

    project: Any
    directory: Path
    source_title: str
    sequence: int

    @property
    def chinese_base(self) -> str:
        return join_name(_safe_name(self.source_title, "fairy-tale"), _repeat_zh(self.sequence))

    def chinese_episode_prefix(self, episode: int) -> str:
        return f"{self.chinese_base} - 第{episode:02d}集 - "

    english_title: str = ""

    def english_episode_prefix(self, episode: int) -> str:
        english_title = _safe_name(self.english_title or english_story_title(self.source_title), "fairy-tale")
        return f"{join_name(english_title, _repeat_en(self.sequence), f'Episode {episode:02d}')} - "


def _chinese_title(project: PicturebookProject) -> str:
    title = str((project.story_brief or {}).get("source_title_zh") or project.title or "童话")
    return title.replace("童话漫画-", "", 1)


def _story_key(project: PicturebookProject) -> str:
    brief = dict(project.story_brief or {})
    return str(project.story_library_id or brief.get("source_id") or project.title or project.project_id)


def production_sequence(session, project: PicturebookProject) -> int:
    """Which production of this story this project is (1 for the first), so two
    productions of the same story never share a file name."""
    key = _story_key(project)
    earlier = [
        other
        for other in session.query(PicturebookProject).order_by(PicturebookProject.created_at, PicturebookProject.id)
        if _story_key(other) == key
    ]
    ids = [other.project_id for other in earlier]
    return ids.index(project.project_id) + 1 if project.project_id in ids else max(1, len(ids))


def english_title(session, project: PicturebookProject) -> str:
    """The English title for English file names: the generated child-friendly one,
    else the project's or the story library's, else a mapping of the Chinese one."""
    adaptation = (
        session.query(StoryAdaptationRecord)
        .filter_by(project_id=project.project_id)
        .order_by(StoryAdaptationRecord.id.desc())
        .first()
    )
    intro = dict((adaptation.story_contract_snapshot_json or {}).get("intro") or {}) if adaptation else {}
    if intro.get("title_en"):
        return str(intro["title_en"])
    brief_title = str((project.story_brief or {}).get("source_title_en") or "")
    if brief_title:
        return brief_title
    if project.story_library_id:
        item = session.query(StoryLibraryItem).filter_by(story_id=str(project.story_library_id)).one_or_none()
        if item is not None and item.title_en:
            return str(item.title_en)
    return english_story_title(_chinese_title(project))


_EPISODE_IN_PATH = re.compile(r"[\\/]ep(\d+)[\\/]")


def download_filename(session, asset: PicturebookAsset) -> str | None:
    """The name a finished MP4 or SRT is downloaded under.

    Files on disk keep their working names (final-burned.mp4, subtitles.srt);
    what reaches the person carries the story, the production, the episode,
    the language and the version, e.g. 商人阿里·科吉亚 - 第2次制作 - 第01集 - 中文字幕版.mp4
    or "Ali Cogia and the Jar of Olives - Episode 01 - English.mp4" (the number of
    the production is left out for the first one).
    Returns None for anything that is not a finished video or subtitle file.
    """
    path = Path(asset.path)
    kind = "subtitle" if path.suffix.lower() in {".srt", ".vtt"} else "video" if path.suffix.lower() == ".mp4" else ""
    if not kind or asset.asset_type not in {"video", "subtitle"}:
        return None
    project = session.query(PicturebookProject).filter_by(project_id=asset.project_id).one_or_none()
    if project is None:
        return None
    metadata = dict(asset.asset_metadata or {})
    language = str(metadata.get("language") or "")
    if language not in {"zh", "en"}:
        return None
    match = _EPISODE_IN_PATH.search(str(path))
    episode = int(match.group(1)) if match else int(metadata.get("episode_no") or 1)
    captioned = path.name == "final-burned.mp4"
    variant = (
        session.query(PicturebookDeliveryVariant)
        .filter_by(delivery_variant_id=str(metadata.get("delivery_variant_id") or ""))
        .one_or_none()
    )
    chapter = _variant_chapter_context(project, variant, session=session) if variant is not None else None
    if chapter is None:
        chapter = _chapter_delivery_context(project)
    suffix = path.suffix.lower()
    if language == "zh":
        tag = "中文字幕" if kind == "subtitle" else "中文字幕版" if captioned else "中文版"
        if chapter:
            return join_name(_chapter_stem(chapter), tag) + suffix
        repeat = _repeat_zh(production_sequence(session, project))
        return join_name(_safe_name(_chinese_title(project), "童话"), repeat, f"第{episode:02d}集", tag) + suffix
    tag = "English subtitles" if kind == "subtitle" else "English subtitled" if captioned else "English"
    if chapter:
        return join_name(_chapter_stem(chapter), tag) + suffix
    title = _safe_name(english_title(session, project), "fairy-tale")
    repeat = _repeat_en(production_sequence(session, project))
    return join_name(title, repeat, f"Episode {episode:02d}", tag) + suffix


def story_folder(session, project_id: str) -> str:
    """The folder a story's downloads are collected in: its Chinese title."""
    project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
    return _safe_name(_chinese_title(project), "童话") if project is not None else "童话"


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
    source_title = _chinese_title(project)
    # Raises for an unknown Odyssey chapter key, before anything is written.
    _chapter_delivery_context(project)
    sequence = production_sequence(session, project)
    date_text = (project.created_at.date() if project.created_at else None) or __import__("datetime").date.today()
    root = get_picturebook_output_root().resolve() / "deliveries"
    directory = root / join_name(_safe_name(source_title, "fairy-tale"), _repeat_zh(sequence), date_text.isoformat())
    naming = _DeliveryNaming(project, directory, source_title, sequence, english_title(session, project))
    manifest: dict[str, Any] = {
        "project_id": project_id,
        "directory": str(directory),
        "languages": {},
        "zip_ready": True,
    }
    directory.mkdir(parents=True, exist_ok=True)
    delivery_set = _bilingual_delivery_set(session, project, variants, naming, manifest)
    if delivery_set is not None:
        return delivery_set

    chapter_contexts: dict[str, Any] = {}
    for language, label in (("zh", "中文"), ("en", "English")):
        variant = next((item for item in variants if item.language == language), None)
        language_chapter_context = (
            _variant_chapter_context(project, variant, session=session) if variant is not None else None
        )
        chapter_contexts[language] = language_chapter_context
        entries = _copy_language_episodes(session, naming, language, label, variant, language_chapter_context)
        language_ready = bool(entries) and all(item["ready"] for item in entries)
        if not language_ready:
            manifest["zip_ready"] = False
        manifest["languages"][language] = {"ready": language_ready, "episodes": entries}
    # The cover ships with the Chinese delivery; fall back to the English chapter
    # only when there is no Chinese variant.
    cover = _copy_portrait_cover(session, project_id, naming, chapter_contexts["zh"] or chapter_contexts["en"])
    if cover is not None:
        manifest["languages"]["zh"]["cover"] = cover
    return DeliveryPackage(project_id=project_id, directory=directory, manifest=manifest)


def _bilingual_delivery_set(session, project, variants, naming: _DeliveryNaming, manifest: dict[str, Any]):
    """Package a matched English/Chinese pair (plus bilingual cut) as one delivery set, if available."""
    pair = _matched_delivery_pair(variants)
    if pair is None:
        return None
    english_variant, chinese_variant = pair
    chapter_context = _variant_chapter_context(project, english_variant, session=session)
    bilingual_variant = next(
        (
            item
            for item in variants
            if item.language == "en" and str((item.asset_reuse_policy_json or {}).get("intro_language") or "") == "zh"
        ),
        None,
    )
    source_rows = (
        _delivery_set_sources(english_variant, chinese_variant, bilingual_variant)
        if bilingual_variant is not None
        else []
    )
    if not source_rows:
        return None
    entries = [
        _copy_delivery_set_episode(row, naming, chapter_context, bilingual=bilingual_variant is not None)
        for row in source_rows
    ]
    ready = bool(entries) and all(entry["ready"] for entry in entries)
    manifest["delivery_set"] = {"ready": ready, "episodes": entries}
    manifest["zip_ready"] = ready
    manifest["languages"] = {"en": {"ready": ready, "episodes": []}, "zh": {"ready": ready, "episodes": []}}
    if bilingual_variant is not None:
        manifest["languages"]["en_bilingual"] = {"ready": ready, "episodes": []}
    cover = _copy_portrait_cover(session, project.project_id, naming, chapter_context)
    if cover is not None:
        manifest["languages"]["zh"]["cover"] = cover
        manifest["delivery_set"]["cover"] = cover
    if bilingual_variant is not None and not manifest["delivery_set"].get("cover"):
        manifest["delivery_set"]["ready"] = False
        manifest["zip_ready"] = False
    return DeliveryPackage(project_id=project.project_id, directory=naming.directory, manifest=manifest)


def _copy_delivery_set_episode(
    row: dict[str, Any], naming: _DeliveryNaming, chapter_context, *, bilingual: bool
) -> dict[str, Any]:
    episode = row["episode_no"]
    directory = naming.directory
    chinese_prefix = naming.chinese_episode_prefix(episode)
    english_prefix = naming.english_episode_prefix(episode)
    if chapter_context:
        chinese_prefix = _chapter_stem(chapter_context) + " - "
        english_prefix = _chapter_stem(chapter_context) + " - "
    names = {
        "english_video": directory / "English" / f"{english_prefix}English no subtitles.mp4",
        "chinese_video": directory / "中文" / f"{chinese_prefix}中文无字幕.mp4",
        "chinese_captioned_video": directory / "中文" / f"{chinese_prefix}中文字幕.mp4",
        "english_subtitle": directory / "English" / f"{english_prefix}English subtitles.srt",
        "chinese_subtitle": directory / "中文" / f"{chinese_prefix}中文字幕.srt",
    }
    if bilingual:
        names["english_bilingual_video"] = directory / "English" / f"{english_prefix}中文片头英文正文.mp4"
        names["english_bilingual_captioned_video"] = (
            directory / "English" / f"{english_prefix}中文片头英文正文 - 中英字幕.mp4"
        )
        names["english_bilingual_subtitle"] = directory / "English" / f"{english_prefix}中英双语字幕.srt"
    artifacts: dict[str, str] = {}
    for key, target in names.items():
        source = row["sources"].get(key)
        if source is not None:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            artifacts[key] = str(target)
    return {"episode_no": episode, "ready": bool(row["ready"]), "artifacts": artifacts}


def _copy_language_episodes(
    session, naming: _DeliveryNaming, language: str, label: str, variant, chapter_context
) -> list[dict[str, Any]]:
    language_dir = naming.directory / label
    rows = _episode_files(session, naming.project.project_id, variant) if variant else []
    entries = []
    for row in rows:
        episode = row["episode_no"]
        if language == "zh":
            prefix = naming.chinese_episode_prefix(episode)
            if chapter_context:
                prefix = _chapter_stem(chapter_context) + " - "
            video_name, subtitle_name = prefix + "中文.mp4", prefix + "中文字幕.srt"
        else:
            # English names never use the chapter stem (historical behaviour).
            prefix = naming.english_episode_prefix(episode)
            video_name, subtitle_name = prefix + "English.mp4", prefix + "English subtitles.srt"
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
    return entries


def _copy_portrait_cover(session, project_id: str, naming: _DeliveryNaming, chapter_context) -> str | None:
    """Copy the newest valid 1080x1920 JPEG platform cover into the package; return its path."""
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
    if portrait is None:
        return None
    try:
        with Image.open(portrait.path) as image:
            valid = image.size == (1080, 1920) and Path(portrait.path).suffix.lower() in {".jpg", ".jpeg"}
    except (OSError, ValueError):
        valid = False
    if not valid:
        return None
    cover_name = f"{naming.chinese_base} - 竖版封面.jpg"
    if chapter_context:
        cover_name = _chapter_stem(chapter_context) + " - 竖版封面.jpg"
    target = naming.directory / "封面" / cover_name
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(portrait.path, target)
    return str(target)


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
    zip_path = package.directory.with_name(package.directory.name + ".zip")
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
    "download_filename",
    "english_title",
    "get_delivery_file",
    "production_sequence",
    "readable_delivery_filename",
    "story_folder",
]
