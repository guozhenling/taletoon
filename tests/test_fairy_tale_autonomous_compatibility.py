from __future__ import annotations

from sqlalchemy import create_engine

from taletoon.db.base import Base
from taletoon.db.models import WorkbenchTask
from taletoon.db.session import session_scope
from taletoon.db.workbench_repositories import create_workbench_task
from taletoon.picturebook.production_models import (
    ProductionNode,
    load_production_config_snapshot,
    normalize_fairy_tale_creative_settings,
)
from taletoon.picturebook.production_repositories import (
    create_delivery_variant,
    create_or_get_node,
)
from taletoon.workbench.serializers import serialize_workbench_task


def test_legacy_task_without_production_nodes_keeps_legacy_serialization(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'legacy.db'}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    with session_scope(database_url) as session:
        create_workbench_task(
            session,
            task_id="legacy-task",
            task_type="fairy_tale_comic_episode",
            input_payload={"project_id": "legacy-project", "episode_no": 1},
            input_summary={"project_id": "legacy-project", "episode_no": 1},
        )
        task = session.query(WorkbenchTask).one()
        serialized = serialize_workbench_task(task, session=session)

    assert serialized["task_id"] == "legacy-task"
    assert serialized["task_type"] == "fairy_tale_comic_episode"
    assert serialized["node_progress"] is None
    assert serialized["child_progress"] is None


def test_snapshot_loader_reads_legacy_and_unified_creative_json_without_credentials() -> None:
    legacy = load_production_config_snapshot(
        "en",
        {
            "subtitle_mode": "bilingual_burned_in",
            "voice": {"voice": "alloy", "speed": 0.9, "api_key": "never-serialize"},
            "bgm_asset_id": "legacy-bgm",
        },
    )
    creative = normalize_fairy_tale_creative_settings(
        {
            "english_voice": {"voice": "alloy", "speed": 0.9, "api_key": "never-serialize"},
            "chinese_voice": {"voice": "nova", "speed": 1.1, "token": "never-serialize"},
        }
    )
    chinese = load_production_config_snapshot("zh", creative.model_dump(mode="json"))

    assert legacy.subtitle.mode == "bilingual"
    assert legacy.voice.voice == "alloy"
    assert legacy.bgm.asset_id == "legacy-bgm"
    assert chinese.subtitle.mode == "zh_only"
    assert chinese.voice.voice == "nova"
    assert "never-serialize" not in str(legacy.model_dump(mode="json"))
    assert "never-serialize" not in str(creative.model_dump(mode="json"))


def test_autonomous_task_summary_exposes_bilingual_outputs_and_node_outcomes(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'autonomous-summary.db'}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    with session_scope(database_url) as session:
        english = create_delivery_variant(session, "project-1", None, "en", {})
        chinese = create_delivery_variant(session, "project-1", english.delivery_variant_id, "zh", {})
        english_variant_id = english.delivery_variant_id
        chinese_variant_id = chinese.delivery_variant_id
        english.output_manifest_json = {
            "episodes": {
                "1": {
                    "nodes": {
                        "video_compose": {
                            "output_paths": {
                                "video": "/legacy/en.mp4",
                                "subtitle": "/legacy/en.srt",
                            }
                        }
                    }
                }
            }
        }
        chinese.output_manifest_json = {
            "episodes": {
                "1": {
                    "nodes": {
                        "video_compose": {
                            "output_paths": {
                                "video": "/new/zh.mp4",
                                "subtitle": "/new/zh.srt",
                            }
                        }
                    }
                }
            }
        }
        create_workbench_task(
            session,
            task_id="autonomous-task",
            task_type="picturebook_production_job",
            input_payload={
                "project_id": "project-1",
                "autonomous": True,
                "delivery_variant_ids": {"en": english_variant_id, "zh": chinese_variant_id},
                "settings_snapshot": {"english_voice": {"voice": "alloy"}},
            },
            input_summary={"project_id": "project-1", "autonomous": True},
        )
        for key, status, retryable in (
            ("video_compose:episode-1:en", "succeeded", False),
            ("video_compose:episode-1:zh", "succeeded", False),
            ("quality_check:episode-1:en", "retryable_failed", True),
            ("quality_check:episode-1:zh", "blocked", False),
        ):
            node = create_or_get_node(
                session,
                "autonomous-task",
                ProductionNode(node_key=key, node_type=key.split(":")[0], idempotency_key=f"idem:{key}"),
                delivery_variant_id=english_variant_id if key.endswith(":en") else chinese_variant_id,
            )
            node.status = status
            node.retryable = retryable
            if status == "succeeded":
                node.progress_current = node.progress_total
        task = session.query(WorkbenchTask).filter_by(task_id="autonomous-task").one()
        serialized = serialize_workbench_task(task, session=session)

    assert serialized["output_summary"] == {
        "deliveries": [
            {
                "delivery_variant_id": english_variant_id,
                "language": "en",
                "video_paths": ["/legacy/en.mp4"],
                "subtitle_paths": ["/legacy/en.srt"],
            },
            {
                "delivery_variant_id": chinese_variant_id,
                "language": "zh",
                "video_paths": ["/new/zh.mp4"],
                "subtitle_paths": ["/new/zh.srt"],
            },
        ],
        "nodes": {"generated": 2, "skipped": 0, "failed": 2, "retryable": 1},
    }
    assert "never-serialize" not in str(serialized)
