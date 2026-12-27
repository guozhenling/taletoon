"""Finished videos and subtitles download under names that say which story, production and version they are."""

from __future__ import annotations

from datetime import datetime, timedelta
from urllib.parse import unquote

from fastapi.testclient import TestClient

from taletoon.db.models import (
    PicturebookAsset,
    PicturebookDeliveryVariant,
    PicturebookProject,
    StoryAdaptationRecord,
    StoryLibraryItem,
)
from taletoon.db.session import session_scope
from taletoon.picturebook.readable_delivery import download_filename, production_sequence

BASE = datetime(2026, 12, 13, 9, 0)


def _project(session, project_id: str, story: str, title_zh: str, minutes: int) -> PicturebookProject:
    project = PicturebookProject(
        project_id=project_id,
        title=f"童话漫画-{title_zh}",
        target_word="",
        target_word_cn="",
        age_range="3-5",
        story_library_id=story,
        story_brief={"source_id": story},
        created_at=BASE + timedelta(minutes=minutes),
    )
    session.add(project)
    return project


def _asset(session, project_id: str, language: str, filename: str, asset_type: str = "video") -> PicturebookAsset:
    variant_id = f"variant-{project_id}-{language}"
    if session.query(PicturebookDeliveryVariant).filter_by(delivery_variant_id=variant_id).one_or_none() is None:
        session.add(
            PicturebookDeliveryVariant(
                delivery_variant_id=variant_id, project_id=project_id, language=language, config_hash="h"
            )
        )
    folder = "subtitles" if asset_type == "subtitle" else "video"
    asset = PicturebookAsset(
        asset_id=f"{project_id}-{language}-{filename}",
        project_id=project_id,
        asset_type=asset_type,
        path=f"outputs/picturebooks/{project_id}/variants/{variant_id}/ep01/{folder}/{filename}",
        mime_type="video/mp4" if asset_type == "video" else "application/x-subrip",
        asset_metadata={"language": language, "delivery_variant_id": variant_id},
    )
    session.add(asset)
    session.flush()
    return asset


def _seed(session):
    session.add(
        StoryLibraryItem(
            story_id="ali_cogia",
            story_type="public_domain",
            title_zh="商人阿里·科吉亚",
            title_en="The Story of Ali Colia",
        )
    )
    session.add(
        StoryLibraryItem(story_id="aladdin", story_type="public_domain", title_zh="阿拉丁与神灯", title_en="Aladdin")
    )
    _project(session, "p-ali-1", "ali_cogia", "商人阿里·科吉亚", 0)
    _project(session, "p-aladdin", "aladdin", "阿拉丁与神灯", 5)
    _project(session, "p-ali-2", "ali_cogia", "商人阿里·科吉亚", 10)
    session.add(
        StoryAdaptationRecord(
            adaptation_id="a-ali-2",
            project_id="p-ali-2",
            source_id="ali_cogia",
            story_contract_snapshot_json={"intro": {"title_en": "Ali Cogia and the Jar of Olives"}},
        )
    )
    session.flush()


def test_each_story_and_each_production_gets_its_own_name(db_session) -> None:
    _seed(db_session)
    names = {
        project: download_filename(db_session, _asset(db_session, project, "zh", "final-burned.mp4"))
        for project in ("p-ali-1", "p-ali-2", "p-aladdin")
    }
    assert names == {
        "p-ali-1": "商人阿里·科吉亚 - 第01集 - 中文字幕版.mp4",
        "p-ali-2": "商人阿里·科吉亚 - 第2次制作 - 第01集 - 中文字幕版.mp4",
        "p-aladdin": "阿拉丁与神灯 - 第01集 - 中文字幕版.mp4",
    }
    assert len(set(names.values())) == 3


def test_versions_and_languages_are_named_plainly(db_session) -> None:
    _seed(db_session)
    assert (
        download_filename(db_session, _asset(db_session, "p-ali-2", "zh", "final.mp4"))
        == "商人阿里·科吉亚 - 第2次制作 - 第01集 - 中文版.mp4"
    )
    assert (
        download_filename(db_session, _asset(db_session, "p-ali-2", "zh", "subtitles.srt", "subtitle"))
        == "商人阿里·科吉亚 - 第2次制作 - 第01集 - 中文字幕.srt"
    )
    # English files use the generated child-friendly title, not the old book title
    assert (
        download_filename(db_session, _asset(db_session, "p-ali-2", "en", "final-with-intro.mp4"))
        == "Ali Cogia and the Jar of Olives - Production 2 - Episode 01 - English.mp4"
    )
    # without a generated title the story library's English title is used
    assert download_filename(db_session, _asset(db_session, "p-ali-1", "en", "subtitles.srt", "subtitle")) == (
        "The Story of Ali Colia - Episode 01 - English subtitles.srt"
    )


def test_odyssey_chapters_keep_their_chapter_names(db_session) -> None:
    project = _project(db_session, "p-ody", "odyssey", "奥德赛", 0)
    project.story_brief = {"source_id": "odyssey-03"}
    db_session.flush()
    name = download_filename(db_session, _asset(db_session, "p-ody", "zh", "final-burned.mp4"))
    assert name.startswith("奥德赛 - 第03章 - ") and name.endswith(" - 中文字幕版.mp4")


def test_working_files_keep_their_own_names(db_session) -> None:
    _seed(db_session)
    page = PicturebookAsset(asset_id="img", project_id="p-ali-1", asset_type="image", path="x/page-01.png")
    db_session.add(page)
    db_session.flush()
    assert download_filename(db_session, page) is None
    assert (
        production_sequence(db_session, db_session.query(PicturebookProject).filter_by(project_id="p-ali-2").one()) == 2
    )


def test_the_download_link_sends_the_readable_name(tmp_path, monkeypatch) -> None:
    from taletoon.api.main import create_app

    database_url = f"sqlite+pysqlite:///{tmp_path / 'dl.db'}"
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.chdir(tmp_path)
    with session_scope(database_url) as session:
        _seed(session)
        asset = _asset(session, "p-ali-2", "zh", "final-burned.mp4")
        file_path = tmp_path / asset.path
        file_path.parent.mkdir(parents=True)
        file_path.write_bytes(b"mp4")
        asset_id = asset.asset_id
    response = TestClient(create_app()).get(f"/picturebooks/assets/{asset_id}/file")
    assert response.status_code == 200
    assert "商人阿里·科吉亚 - 第2次制作 - 第01集 - 中文字幕版.mp4" in unquote(response.headers["content-disposition"])


def test_a_chosen_folder_gets_the_file_under_its_story(tmp_path, monkeypatch) -> None:
    from taletoon.api.main import create_app

    database_url = f"sqlite+pysqlite:///{tmp_path / 'dl.db'}"
    chosen = tmp_path / "My Movies 视频"
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("VIDEO_DOWNLOAD_DIR", str(chosen))
    monkeypatch.chdir(tmp_path)
    with session_scope(database_url) as session:
        _seed(session)
        asset = _asset(session, "p-ali-1", "zh", "final-burned.mp4")
        file_path = tmp_path / asset.path
        file_path.parent.mkdir(parents=True)
        file_path.write_bytes(b"mp4")
        url = f"/picturebooks/assets/{asset.asset_id}/file"
    client = TestClient(create_app())
    name = "商人阿里·科吉亚 - 第01集 - 中文字幕版.mp4"

    first = client.post(url).json()
    assert first == {"name": name, "folder": str(chosen / "商人阿里·科吉亚")}
    assert (chosen / "商人阿里·科吉亚" / name).read_bytes() == b"mp4"
    assert client.post(url).json()["name"] == name  # the same file is not copied twice

    file_path.write_bytes(b"a new cut")
    assert client.post(url).json()["name"] == "商人阿里·科吉亚 - 第01集 - 中文字幕版 (2).mp4"
    assert (chosen / "商人阿里·科吉亚" / name).read_bytes() == b"mp4"  # never overwritten
    assert client.get(url).content == b"a new cut"  # the plain link still works
    assert sorted(path.suffix for path in (chosen / "商人阿里·科吉亚").iterdir()) == [".mp4", ".mp4"]
