from PIL import Image
import pytest

from taletoon.db.models import PicturebookAsset, PicturebookDeliveryVariant, PicturebookProject
from taletoon.picturebook.fairy_tale_reporting import reconcile_delivery_variant_status
from taletoon.picturebook.readable_delivery import (
    build_delivery_zip,
    build_readable_delivery_package,
    get_delivery_file,
    readable_delivery_filename,
)


def test_readable_delivery_filename_contains_series_chapter_title_language_and_extension() -> None:
    assert readable_delivery_filename("奥德赛", 4, "独眼巨人", "中文", "mp4") == "奥德赛 - 第04章 - 独眼巨人 - 中文.mp4"


def test_series_variant_context_is_not_taken_from_project_global_source() -> None:
    from taletoon.picturebook.readable_delivery import _variant_chapter_context

    project = PicturebookProject(
        project_id="series-project",
        title="童话漫画-奥德赛",
        target_word="",
        generation_mode="fairy_tale_comic_v2",
        story_brief={"source_id": "odyssey-01"},
    )
    variant = PicturebookDeliveryVariant(
        delivery_variant_id="variant-04",
        project_id="series-project",
        language="en",
        config_hash="hash",
        asset_reuse_policy_json={"chapter_run_id": "run-04", "chapter_key": "odyssey-04"},
    )

    assert _variant_chapter_context(project, variant) == ("奥德赛", 4, "独眼巨人")


def test_builds_bilingual_mp4_srt_only_package(db_session, tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    english_video = tmp_path / "internal" / "en.mp4"
    english_srt = tmp_path / "internal" / "en.srt"
    chinese_video = tmp_path / "internal" / "zh.mp4"
    chinese_srt = tmp_path / "internal" / "zh.srt"
    for path in (english_video, english_srt, chinese_video, chinese_srt):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(path.name.encode())
    db_session.add(
        PicturebookProject(
            project_id="project",
            title="童话漫画-小红帽",
            target_word="",
            generation_mode="fairy_tale_comic_v2",
            story_brief={"source_title_en": "Little Red Riding Hood"},
        )
    )
    for language, video, subtitle in (("en", english_video, english_srt), ("zh", chinese_video, chinese_srt)):
        video_asset = PicturebookAsset(
            asset_id=f"video-{language}",
            project_id="project",
            page_id=None,
            asset_type="video",
            path=str(video),
            asset_metadata={
                "page_turn": {
                    "preset": "gentle_book",
                    "transition_count": 3,
                    "hard_cut_count": 1,
                }
            },
        )
        db_session.add(video_asset)
        db_session.add(
            PicturebookDeliveryVariant(
                delivery_variant_id=f"variant-{language}",
                project_id="project",
                language=language,
                status="succeeded",
                config_hash="hash",
                output_manifest_json={
                    "episodes": {
                        "1": {
                            "nodes": {
                                "subtitle_timeline": {
                                    "node_type": "subtitle_timeline",
                                    "status": "succeeded",
                                    "output_paths": {"srt": str(subtitle)},
                                },
                                "video_compose": {
                                    "node_type": "video_compose",
                                    "status": "succeeded",
                                    "artifact_ids": [video_asset.asset_id],
                                    "output_paths": {"mp4": str(video)},
                                },
                            }
                        }
                    }
                },
            )
        )
    db_session.flush()

    package = build_readable_delivery_package(db_session, "project")
    assert package.manifest["zip_ready"] is True
    assert get_delivery_file(package, "zh", "video").suffix == ".mp4"
    assert package.manifest["languages"]["zh"]["episodes"][0]["page_turn"] == {
        "preset": "gentle_book",
        "transition_count": 3,
        "hard_cut_count": 1,
    }
    zip_path = build_delivery_zip(package)
    assert zip_path.is_file()
    assert sorted(path.suffix for path in package.directory.rglob("*") if path.is_file()) == [
        ".mp4",
        ".mp4",
        ".srt",
        ".srt",
    ]


def test_builds_delivery_set_when_completed_files_have_a_stale_variant_status(
    db_session, tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    paths = {
        name: tmp_path / "internal" / name
        for name in ("en-plain.mp4", "en.srt", "en-bilingual.mp4", "en-bilingual.srt", "zh-plain.mp4", "zh.srt")
    }
    for path in paths.values():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(path.name.encode())
    db_session.add(
        PicturebookProject(
            project_id="project", title="童话漫画-小红帽", target_word="", generation_mode="fairy_tale_comic_v2"
        )
    )
    cover = tmp_path / "portrait.jpg"
    Image.new("RGB", (1080, 1920), "#ffffff").save(cover)
    db_session.add(
        PicturebookAsset(
            asset_id="cover",
            project_id="project",
            page_id=None,
            asset_type="image",
            path=str(cover),
            mime_type="image/jpeg",
            asset_metadata={"cover_kind": "portrait_platform"},
        )
    )
    db_session.add(
        PicturebookDeliveryVariant(
            delivery_variant_id="variant-en",
            project_id="project",
            language="en",
            status="succeeded",
            config_hash="hash",
            output_manifest_json={
                "episodes": {
                    "1": {
                        "nodes": {
                            "subtitle_timeline": {
                                "node_type": "subtitle_timeline",
                                "status": "succeeded",
                                "output_paths": {"subtitle": str(paths["en.srt"])},
                            },
                            "video_compose": {
                                "node_type": "video_compose",
                                "status": "succeeded",
                                "output_paths": {"plain_video": str(paths["en-plain.mp4"])},
                            },
                        }
                    }
                }
            },
        )
    )
    db_session.add(
        PicturebookDeliveryVariant(
            delivery_variant_id="variant-zh",
            project_id="project",
            base_variant_id="variant-en",
            language="zh",
            status="failed",
            config_hash="hash",
            output_manifest_json={
                "episodes": {
                    "1": {
                        "nodes": {
                            "subtitle_timeline": {
                                "node_type": "subtitle_timeline",
                                "status": "succeeded",
                                "output_paths": {"subtitle": str(paths["zh.srt"])},
                            },
                            "video_compose": {
                                "node_type": "video_compose",
                                "status": "succeeded",
                                "output_paths": {"plain_video": str(paths["zh-plain.mp4"])},
                            },
                        }
                    }
                }
            },
        )
    )
    db_session.add(
        PicturebookDeliveryVariant(
            delivery_variant_id="variant-en-bilingual",
            project_id="project",
            base_variant_id="variant-en",
            language="en",
            status="succeeded",
            config_hash="hash",
            asset_reuse_policy_json={"intro_language": "zh"},
            output_manifest_json={
                "episodes": {
                    "1": {
                        "nodes": {
                            "subtitle_timeline": {
                                "node_type": "subtitle_timeline",
                                "status": "succeeded",
                                "output_paths": {"subtitle": str(paths["en-bilingual.srt"])},
                            },
                            "video_compose": {
                                "node_type": "video_compose",
                                "status": "succeeded",
                                "output_paths": {"plain_video": str(paths["en-bilingual.mp4"])},
                            },
                        }
                    }
                }
            },
        )
    )
    db_session.flush()

    package = build_readable_delivery_package(db_session, "project")
    entry = package.manifest["delivery_set"]["episodes"][0]

    assert set(entry["artifacts"]) == {
        "english_video",
        "chinese_video",
        "english_bilingual_video",
        "english_subtitle",
        "chinese_subtitle",
        "english_bilingual_subtitle",
    }
    assert get_delivery_file(package, "en", "plain_video").name.endswith("English no subtitles.mp4")
    assert get_delivery_file(package, "zh", "video").name.endswith("中文无字幕.mp4")
    assert get_delivery_file(package, "zh", "cover").name.endswith("竖版封面.jpg")
    assert sorted(path.suffix for path in package.directory.rglob("*") if path.is_file()) == [
        ".jpg",
        ".mp4",
        ".mp4",
        ".mp4",
        ".srt",
        ".srt",
        ".srt",
    ]


def test_incomplete_language_cannot_download_or_zip(db_session, tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    db_session.add(
        PicturebookProject(
            project_id="project", title="童话漫画-小红帽", target_word="", generation_mode="fairy_tale_comic_v2"
        )
    )
    db_session.add(
        PicturebookDeliveryVariant(
            delivery_variant_id="variant-zh",
            project_id="project",
            language="zh",
            status="succeeded",
            config_hash="hash",
            output_manifest_json={"episodes": {"1": {"nodes": {}}}},
        )
    )
    db_session.flush()
    package = build_readable_delivery_package(db_session, "project")
    assert package.manifest["zip_ready"] is False
    with pytest.raises(RuntimeError):
        get_delivery_file(package, "zh", "video")
    with pytest.raises(RuntimeError):
        build_delivery_zip(package)


def test_successful_nodes_finalize_draft_delivery_variant(db_session, tmp_path) -> None:
    video = tmp_path / "final.mp4"
    subtitle = tmp_path / "subtitles.srt"
    video.write_bytes(b"mp4")
    subtitle.write_text("1\n00:00:00,000 --> 00:00:01,000\nhello\n", encoding="utf-8")
    variant = PicturebookDeliveryVariant(
        delivery_variant_id="variant-en",
        project_id="project",
        language="en",
        status="draft",
        config_hash="hash",
        output_manifest_json={
            "episodes": {
                "1": {
                    "nodes": {
                        "subtitle_timeline": {
                            "node_type": "subtitle_timeline",
                            "status": "succeeded",
                            "output_paths": {"srt": str(subtitle)},
                        },
                        "video_compose": {
                            "node_type": "video_compose",
                            "status": "succeeded",
                            "output_paths": {"mp4": str(video)},
                        },
                    }
                }
            }
        },
    )
    db_session.add(variant)
    db_session.flush()

    assert reconcile_delivery_variant_status(db_session, "variant-en") == "succeeded"
    assert variant.status == "succeeded"


def test_exports_valid_portrait_cover_only_under_chinese_delivery(db_session, tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    db_session.add(
        PicturebookProject(
            project_id="project", title="童话漫画-皇帝的新装", target_word="", generation_mode="fairy_tale_comic_v2"
        )
    )
    cover = tmp_path / "portrait.jpg"
    Image.new("RGB", (1080, 1920), "#ffffff").save(cover)
    db_session.add(
        PicturebookAsset(
            asset_id="cover",
            project_id="project",
            page_id=None,
            asset_type="image",
            path=str(cover),
            mime_type="image/jpeg",
            asset_metadata={"cover_kind": "portrait_platform"},
        )
    )
    db_session.flush()

    package = build_readable_delivery_package(db_session, "project")

    downloaded = get_delivery_file(package, "zh", "cover")
    assert downloaded.name.endswith("竖版封面.jpg")
    assert Image.open(downloaded).size == (1080, 1920)
    assert "cover" not in package.manifest["languages"]["en"]


def test_delivery_set_includes_bilingual_english_variant_and_cover_in_zip(db_session, tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    paths = {}
    for name in (
        "en.mp4",
        "en.srt",
        "en-bilingual.mp4",
        "en-bilingual-captioned.mp4",
        "en-bilingual.srt",
        "zh.mp4",
        "zh-captioned.mp4",
        "zh.srt",
    ):
        path = tmp_path / "internal" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(name.encode())
        paths[name] = path
    cover = tmp_path / "portrait.jpg"
    Image.new("RGB", (1080, 1920), "#ffffff").save(cover)
    db_session.add(
        PicturebookProject(
            project_id="project", title="童话漫画-小红帽", target_word="", generation_mode="fairy_tale_comic_v2"
        )
    )
    db_session.add(
        PicturebookAsset(
            asset_id="cover",
            project_id="project",
            page_id=None,
            asset_type="image",
            path=str(cover),
            mime_type="image/jpeg",
            asset_metadata={"cover_kind": "portrait_platform"},
        )
    )

    def manifest(video: str, subtitle: str, *, captioned: str | None = None) -> dict:
        output = {"plain_video": str(paths[video]), "subtitle": str(paths[subtitle])}
        if captioned:
            output["captioned_video"] = str(paths[captioned])
        return {
            "episodes": {
                "1": {
                    "nodes": {
                        "subtitle_timeline": {
                            "node_type": "subtitle_timeline",
                            "status": "succeeded",
                            "output_paths": {"subtitle": output["subtitle"]},
                        },
                        "video_compose": {"node_type": "video_compose", "status": "succeeded", "output_paths": output},
                    }
                }
            }
        }

    db_session.add(
        PicturebookDeliveryVariant(
            delivery_variant_id="variant-en",
            project_id="project",
            language="en",
            status="succeeded",
            config_hash="hash",
            output_manifest_json=manifest("en.mp4", "en.srt"),
        )
    )
    db_session.add(
        PicturebookDeliveryVariant(
            delivery_variant_id="variant-zh",
            project_id="project",
            base_variant_id="variant-en",
            language="zh",
            status="succeeded",
            config_hash="hash",
            output_manifest_json=manifest("zh.mp4", "zh.srt", captioned="zh-captioned.mp4"),
        )
    )
    db_session.add(
        PicturebookDeliveryVariant(
            delivery_variant_id="variant-en-bilingual",
            project_id="project",
            base_variant_id="variant-en",
            language="en",
            status="succeeded",
            config_hash="hash",
            asset_reuse_policy_json={"intro_language": "zh"},
            output_manifest_json=manifest(
                "en-bilingual.mp4", "en-bilingual.srt", captioned="en-bilingual-captioned.mp4"
            ),
        )
    )
    db_session.flush()

    package = build_readable_delivery_package(db_session, "project")
    assert package.manifest["zip_ready"] is True
    entry = package.manifest["delivery_set"]["episodes"][0]
    assert {
        "english_video",
        "english_bilingual_video",
        "english_bilingual_captioned_video",
        "english_subtitle",
        "english_bilingual_subtitle",
        "chinese_video",
        "chinese_captioned_video",
        "chinese_subtitle",
    } == set(entry["artifacts"])
    zip_path = build_delivery_zip(package)
    import zipfile

    with zipfile.ZipFile(zip_path) as archive:
        names = archive.namelist()
    assert any(name.endswith("中文片头英文正文.mp4") for name in names)
    assert any(name.endswith("中文片头英文正文 - 中英字幕.mp4") for name in names)
    assert any(name.endswith("中文字幕.mp4") for name in names)
    assert any(name.endswith("中英双语字幕.srt") for name in names)
    assert any(name.endswith("竖版封面.jpg") for name in names)


def test_chinese_cover_name_follows_the_chinese_variant_chapter(db_session, tmp_path, monkeypatch) -> None:
    """The cover belongs to the Chinese delivery, so it must not depend on the English variant."""
    monkeypatch.chdir(tmp_path)
    db_session.add(
        PicturebookProject(
            project_id="series",
            title="童话漫画-奥德赛",
            target_word="",
            generation_mode="fairy_tale_comic_v2",
            story_brief={"source_id": "odyssey-01"},
        )
    )
    db_session.add(
        PicturebookDeliveryVariant(
            delivery_variant_id="zh-04",
            project_id="series",
            language="zh",
            config_hash="hash",
            asset_reuse_policy_json={"chapter_key": "odyssey-04"},
        )
    )
    cover = tmp_path / "portrait.jpg"
    Image.new("RGB", (1080, 1920), "#ffffff").save(cover)
    db_session.add(
        PicturebookAsset(
            asset_id="cover",
            project_id="series",
            page_id=None,
            asset_type="image",
            path=str(cover),
            mime_type="image/jpeg",
            asset_metadata={"cover_kind": "portrait_platform"},
        )
    )
    db_session.flush()

    package = build_readable_delivery_package(db_session, "series")

    assert get_delivery_file(package, "zh", "cover").name == "奥德赛 - 第04章 - 独眼巨人 - 竖版封面.jpg"
