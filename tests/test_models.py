from taletoon.db.base import Base
from taletoon.db.models import PicturebookProject, StoryLibraryItem, WorkbenchTask


def test_model_tablenames_are_defined():
    assert PicturebookProject.__tablename__ == "picturebook_projects"
    assert StoryLibraryItem.__tablename__ == "story_library_items"
    assert WorkbenchTask.__tablename__ == "workbench_tasks"


def test_metadata_matches_schema_tables():
    assert set(Base.metadata.tables) == {
        "autonomous_production_submissions",
        "fairy_tale_character_design_sheets",
        "fairy_tale_comic_pages",
        "fairy_tale_comic_panels",
        "fairy_tale_narrative_segments",
        "fairy_tale_sources",
        "fairy_tale_visual_versions",
        "local_video_analysis_runs",
        "model_settings",
        "picturebook_assets",
        "picturebook_delivery_variants",
        "picturebook_localized_segments",
        "picturebook_narration_revision_segments",
        "picturebook_narration_revisions",
        "picturebook_pages",
        "picturebook_production_nodes",
        "picturebook_projects",
        "provider_usage",
        "story_adaptations",
        "story_episodes",
        "story_library_documents",
        "story_library_items",
        "story_library_project_links",
        "story_library_reviews",
        "story_library_series",
        "story_library_series_chapters",
        "story_library_versions",
        "story_series_chapter_runs",
        "storyboard_frames",
        "workbench_task_events",
        "workbench_tasks",
    }
