from taletoon.db.models import PicturebookProject, StoryLibrarySeries
from taletoon.db.session import session_scope
from taletoon.story_library.odyssey_catalog import ODYSSEY_CHAPTERS
from taletoon.story_library.repositories import create_story_draft, get_story, latest_review
from taletoon.story_library.schemas import StoryLibraryCreateRequest
from taletoon.story_library.seed_service import seed_public_domain_catalog
from taletoon.story_library.series_repositories import get_or_create_series_project, list_series_chapters
from taletoon.story_library.service import StoryLibraryStateError, approve_story, delete_story_files, run_review
from taletoon.story_library.source_resolver import resolve_story_library_source


def test_review_normalizes_keyed_story_map_from_model_output(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'story-library.sqlite'}"
    with session_scope(database_url) as session:
        story = create_story_draft(
            session,
            StoryLibraryCreateRequest(
                story_type="public_domain",
                title_zh="青蛙王子",
                summary="公主学习信守承诺。",
                source_mode="provided_full_text",
                full_text="公主学习信守承诺。",
            ),
        )

        run_review(
            session,
            story.story_id,
            lambda _messages: {
                "risk_level": "low",
                "story_map": {
                    "act_1_setup": {"summary": "公主在井边玩金球。"},
                    "act_2_promise": {"summary": "青蛙帮助公主找回金球。"},
                },
            },
        )

        review = latest_review(session, story.current_version_id)
        assert review is not None
        assert review.story_map_json == [
            {"beat_id": "act_1_setup", "summary": "公主在井边玩金球。", "order": 1},
            {"beat_id": "act_2_promise", "summary": "青蛙帮助公主找回金球。", "order": 2},
        ]


def test_approve_allows_review_advisories_that_do_not_block_final_script(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'story-library.sqlite'}"
    with session_scope(database_url) as session:
        story = create_story_draft(
            session,
            StoryLibraryCreateRequest(
                story_type="public_domain",
                title_zh="青蛙王子",
                summary="公主学习信守承诺。",
                source_mode="provided_full_text",
                full_text="公主学习信守承诺。",
            ),
        )
        run_review(
            session,
            story.story_id,
            lambda _messages: {
                "risk_level": "medium",
                "blocking_issues": [
                    {"issue": "未提供完整原文", "blocks_final_script": False},
                ],
            },
        )

        approve_story(session, story.story_id)

        assert story.status == "approved"


def test_approve_does_not_treat_unflagged_review_advisories_as_blockers(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'story-library.sqlite'}"
    with session_scope(database_url) as session:
        story = create_story_draft(
            session,
            StoryLibraryCreateRequest(
                story_type="public_domain",
                title_zh="青蛙王子",
                summary="王子恢复身份后与公主成婚。",
                source_mode="provided_full_text",
                full_text="王子恢复身份后与公主成婚。",
            ),
        )
        run_review(
            session,
            story.story_id,
            lambda _messages: {
                "risk_level": "medium",
                "blocking_issues": [{"issue": "缺少来源链接", "severity": "low"}],
            },
        )

        approve_story(session, story.story_id)

        assert story.status == "approved"


def test_approve_still_blocks_true_story_integrity_issue(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'story-library.sqlite'}"
    with session_scope(database_url) as session:
        story = create_story_draft(
            session,
            StoryLibraryCreateRequest(story_type="public_domain", title_zh="青蛙王子", summary="公主学习信守承诺。"),
        )
        run_review(
            session,
            story.story_id,
            lambda _messages: {
                "risk_level": "high",
                "blocking_issues": [
                    {"issue": "关键情节缺失", "blocks_final_script": True},
                ],
            },
        )

        try:
            approve_story(session, story.story_id)
        except StoryLibraryStateError as exc:
            assert "阻断问题" in str(exc)
        else:
            raise AssertionError("真正的完整性阻断问题不应允许入库")


def test_resolve_story_library_source_accepts_legacy_review_planning_fields(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'story-library.sqlite'}"
    with session_scope(database_url) as session:
        story = create_story_draft(
            session,
            StoryLibraryCreateRequest(
                story_type="public_domain",
                title_zh="青蛙王子",
                summary="公主学习信守承诺。",
                source_mode="provided_full_text",
                full_text="公主学习信守承诺。",
            ),
        )
        run_review(
            session,
            story.story_id,
            lambda _messages: {
                "risk_level": "low",
                "required_beats": [{"beat": "金球掉进井里", "purpose": "制造核心问题。"}],
                "characters": [
                    {
                        "name": "公主",
                        "role": "主角",
                        "traits": ["任性"],
                        "arc": "学会守信。",
                        "aliases": ["公主殿下"],
                    },
                ],
            },
        )
        approve_story(session, story.story_id)

        source = resolve_story_library_source(session, story.story_id)

        assert source is not None
        assert source.source_beats[0].beat_id == "story_beat_01"
        assert source.source_beats[0].summary == "金球掉进井里"
        assert source.characters[0].character_id == "character_01"
        assert source.characters[0].goal == "学会守信。"
        assert source.characters[0].aliases == ["公主殿下"]


def test_seeded_public_domain_story_cannot_be_physically_deleted(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'seed-delete.sqlite'}"
    with session_scope(database_url) as session:
        seed_public_domain_catalog(session)

        try:
            delete_story_files(session, "three_little_pigs")
        except StoryLibraryStateError as exc:
            assert "内置故事" in str(exc)
        else:
            raise AssertionError("内置故事不应允许物理删除")


def test_seeded_story_review_can_be_approved_after_structured_review(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'seed-review.sqlite'}"
    with session_scope(database_url) as session:
        seed_public_domain_catalog(session)
        run_review(
            session,
            "second_old_man_and_dogs",
            lambda _messages: {
                "risk_level": "low",
                "source_check": {"complete_text": True},
                "completeness_check": {"complete": True},
                "blocking_issues": [],
                "characters": [{"character_id": "old_man", "name": "老人", "role": "叙述者", "goal": "讲述遭遇"}],
                "required_beats": [
                    {"beat_id": "dogs_curse", "summary": "两条黑狗的诅咒", "required": True, "order": 1}
                ],
                "story_map": [{"beat_id": "dogs_curse", "summary": "两条黑狗的诅咒", "order": 1}],
            },
        )

        approve_story(session, "second_old_man_and_dogs")

        story = get_story(session, "second_old_man_and_dogs")
        assert story is not None
        assert story.status == "approved"
        assert story.is_active is True


def test_approve_recomputes_stale_seeded_fidelity_cache(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'seed-stale-review.sqlite'}"
    with session_scope(database_url) as session:
        seed_public_domain_catalog(session)
        run_review(
            session,
            "second_old_man_and_dogs",
            lambda _messages: {
                "risk_level": "low",
                "blocking_issues": [],
                "story_map": [{"beat_id": "dogs_curse", "summary": "两条黑狗的诅咒", "order": 1}],
            },
        )
        review = latest_review(session, "slv_seed_second_old_man_and_dogs")
        assert review is not None
        review.fidelity_result_json = {"production_eligible": False, "blockers": [], "advisories": []}

        approve_story(session, "second_old_man_and_dogs")

        assert get_story(session, "second_old_man_and_dogs").status == "approved"


def test_review_repairs_top_level_risk_list_from_provider(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'provider-list-review.sqlite'}"
    responses = iter(
        [
            [{"type": "public_domain_text_requires_downscaling", "message": "需要降尺度处理。"}],
            {"risk_level": "low", "story_map": [{"beat_id": "opening", "summary": "故事开始。", "order": 1}]},
        ]
    )
    calls: list[list[dict[str, str]]] = []

    with session_scope(database_url) as session:
        story = create_story_draft(
            session,
            StoryLibraryCreateRequest(
                story_type="public_domain",
                title_zh="青蛙王子",
                summary="公主学习信守承诺。",
                source_mode="provided_full_text",
                full_text="公主学习信守承诺。",
            ),
        )

        def chat_json(messages):
            calls.append(messages)
            return next(responses)

        run_review(session, story.story_id, chat_json)

        review = latest_review(session, story.current_version_id)
        assert review is not None
        assert review.story_map_json == [{"beat_id": "opening", "summary": "故事开始。", "order": 1}]

    assert len(calls) == 2
    assert "顶层必须返回一个 JSON 对象" in calls[1][0]["content"]


def test_odyssey_seed_uses_one_shared_project_and_keeps_legacy_sources_compatible(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'odyssey-service.sqlite'}"
    with session_scope(database_url) as session:
        first = seed_public_domain_catalog(session)
        second = seed_public_domain_catalog(session)

        series = session.query(StoryLibrarySeries).filter_by(series_key="odyssey").one()
        project_id = get_or_create_series_project(
            session,
            series_id=series.series_id,
            project_id_factory=lambda: "project-odyssey-shared",
        )
        same_project_id = get_or_create_series_project(
            session,
            series_id=series.series_id,
            project_id_factory=lambda: "must-not-be-used",
        )
        session.add(
            PicturebookProject(
                project_id=project_id,
                title="奥德赛",
                target_word="",
                generation_mode="fairy_tale_comic_v2",
                project_kind="fairy_tale_comic_v2",
                story_brief={"source_id": "odyssey-04"},
            )
        )

        chapters = list_series_chapters(session, series_key="odyssey")
        legacy = get_story(session, "three_little_pigs")

        assert first["odyssey"] == second["odyssey"] == series.series_id
        assert len(chapters) == len(ODYSSEY_CHAPTERS) == 12
        assert [chapter.chapter_no for chapter in chapters] == list(range(1, 13))
        assert [chapter.chapter_key for chapter in chapters] == [item.chapter_key for item in ODYSSEY_CHAPTERS]
        assert project_id == same_project_id
        assert series.project_id == "project-odyssey-shared"
        assert legacy is not None and legacy.story_type == "public_domain"
