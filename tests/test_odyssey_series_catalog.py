from taletoon.story_library.odyssey_catalog import ODYSSEY_CHAPTERS
from taletoon.story_library.seed_service import seed_public_domain_catalog
from taletoon.story_library.series_repositories import list_series_chapters
from taletoon.story_library.source_resolver import resolve_story_library_source


def test_odyssey_seed_creates_one_root_and_twelve_deterministic_chapters(db_session) -> None:
    first = seed_public_domain_catalog(db_session)
    second = seed_public_domain_catalog(db_session)

    chapters = list_series_chapters(db_session, series_key="odyssey")

    assert len(ODYSSEY_CHAPTERS) == len(chapters) == 12
    assert [chapter.title_zh for chapter in chapters] == [
        "战后启程",
        "风神的袋子",
        "食莲者与巨人海岸",
        "独眼巨人",
        "喀耳刻的岛",
        "前往冥界",
        "塞壬的歌声",
        "斯库拉与卡律布狄斯",
        "太阳神的牛群",
        "卡吕普索与归航",
        "伪装归乡",
        "弓箭试炼与家人团聚",
    ]
    assert first["odyssey"] == second["odyssey"]
    assert all(chapter.source_range_json["snapshot_hash"] for chapter in chapters)
    assert chapters[1].source_range_json["source_start_marker"]
    assert chapters[1].source_range_json["source_end_marker"]


def test_odyssey_chapter_resolves_to_its_source_range_and_required_roles(db_session) -> None:
    seed_public_domain_catalog(db_session)

    source = resolve_story_library_source(db_session, "odyssey-04")

    assert source is not None
    assert source.title_zh == "独眼巨人"
    assert source.story_contract["chapter_key"] == "odyssey-04"
    assert source.story_contract["source_range"]["books"] == [9]
    assert {character.character_id for character in source.characters} == {"odysseus", "cyclops"}


def test_all_odyssey_chapters_resolve_multiple_traceable_source_beats_without_duplicate_ranges(db_session) -> None:
    seed_public_domain_catalog(db_session)
    sources = [resolve_story_library_source(db_session, f"odyssey-{chapter_no:02d}") for chapter_no in range(1, 13)]

    assert all(source is not None and len(source.source_beats) >= 3 for source in sources)
    assert (
        len({source.story_contract["source_range"]["content_hash"] for source in sources if source is not None}) == 12
    )
