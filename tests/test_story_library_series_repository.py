from taletoon.story_library.series_repositories import (
    create_series,
    create_series_chapter,
    ensure_chapter_run,
    get_chapter_run,
    get_or_create_series_project,
    list_series_chapters,
    lock_chapter_visual_version,
)


def test_series_project_is_idempotent_and_chapter_run_locks_visual_version(db_session) -> None:
    series = create_series(db_session, series_key="odyssey", root_story_id="odyssey")
    create_series_chapter(
        db_session,
        series_id=series.series_id,
        chapter_key="odyssey-02",
        chapter_no=2,
        title_zh="风神的袋子",
    )
    create_series_chapter(
        db_session,
        series_id=series.series_id,
        chapter_key="odyssey-01",
        chapter_no=1,
        title_zh="战后启程",
    )

    first_project_id = get_or_create_series_project(
        db_session,
        series_id=series.series_id,
        project_id_factory=lambda: "ft_odyssey",
    )
    second_project_id = get_or_create_series_project(
        db_session,
        series_id=series.series_id,
        project_id_factory=lambda: "unexpected",
    )
    run = ensure_chapter_run(
        db_session,
        series_id=series.series_id,
        chapter_key="odyssey-01",
        project_id=first_project_id,
    )

    lock_chapter_visual_version(db_session, run_id=run.run_id, visual_version_id="vv_1")

    assert first_project_id == second_project_id == "ft_odyssey"
    assert [chapter.chapter_key for chapter in list_series_chapters(db_session, series_id=series.series_id)] == [
        "odyssey-01",
        "odyssey-02",
    ]
    assert get_chapter_run(db_session, series.series_id, "odyssey-01").visual_version_id == "vv_1"


def test_chapter_run_allows_replacing_unproduced_visual_version(db_session) -> None:
    series = create_series(db_session, series_key="odyssey", root_story_id="odyssey")
    create_series_chapter(db_session, series_id=series.series_id, chapter_key="odyssey-01", chapter_no=1)
    run = ensure_chapter_run(db_session, series_id=series.series_id, chapter_key="odyssey-01", project_id="ft_odyssey")

    lock_chapter_visual_version(db_session, run_id=run.run_id, visual_version_id="vv_1")

    lock_chapter_visual_version(db_session, run_id=run.run_id, visual_version_id="vv_2")

    assert get_chapter_run(db_session, series.series_id, "odyssey-01").visual_version_id == "vv_2"
