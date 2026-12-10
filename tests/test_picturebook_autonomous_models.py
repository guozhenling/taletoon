from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session

from taletoon.db.base import Base


def _sqlite_indexes(database_path: Path, table_name: str) -> dict[str, dict[str, object]]:
    engine = create_engine(f"sqlite:///{database_path}")
    with engine.connect() as connection:
        index_rows = connection.execute(text(f"PRAGMA index_list('{table_name}')")).mappings().all()
        indexes: dict[str, dict[str, object]] = {}
        for row in index_rows:
            columns = connection.execute(text(f"PRAGMA index_info('{row['name']}')")).mappings().all()
            indexes[row["name"]] = {
                "unique": bool(row["unique"]),
                "columns": tuple(column["name"] for column in columns),
            }
    return indexes


def test_picturebook_autonomous_tables_have_expected_columns_and_indexes(tmp_path: Path) -> None:
    database_path = tmp_path / "autonomous-models.sqlite"
    engine = create_engine(f"sqlite:///{database_path}")

    Base.metadata.create_all(engine)

    inspector = inspect(engine)
    assert {
        "picturebook_delivery_variants",
        "picturebook_localized_segments",
        "picturebook_production_nodes",
    } <= set(inspector.get_table_names())

    assert {column["name"] for column in inspector.get_columns("picturebook_delivery_variants")} == {
        "id",
        "delivery_variant_id",
        "project_id",
        "base_variant_id",
        "language",
        "status",
        "script_version",
        "production_config_snapshot_json",
        "config_hash",
        "creative_settings_hash",
        "asset_reuse_policy_json",
        "output_manifest_json",
        "error_payload_json",
        "narration_revision_id",
        "created_at",
        "updated_at",
    }
    assert {column["name"] for column in inspector.get_columns("picturebook_localized_segments")} == {
        "id",
        "segment_id",
        "delivery_variant_id",
        "page_id",
        "source_segment_id",
        "language",
        "text",
        "subtitle_text",
        "sequence_no",
        "duration_ms",
        "audio_asset_id",
        "status",
        "error_payload_json",
    }
    assert {column["name"] for column in inspector.get_columns("picturebook_production_nodes")} == {
        "id",
        "parent_task_id",
        "delivery_variant_id",
        "node_key",
        "node_type",
        "depends_on_json",
        "status",
        "attempt_no",
        "max_attempts",
        "progress_current",
        "progress_total",
        "artifact_ids_json",
        "idempotency_key",
        "retryable",
        "blocked_reason",
    }

    variant_indexes = _sqlite_indexes(database_path, "picturebook_delivery_variants")
    assert variant_indexes["ix_picturebook_delivery_variants_delivery_variant_id"]["columns"] == (
        "delivery_variant_id",
    )
    assert variant_indexes["ix_picturebook_delivery_variants_delivery_variant_id"]["unique"] is True
    assert variant_indexes["ix_picturebook_delivery_variants_project_id"]["columns"] == ("project_id",)
    assert variant_indexes["ix_picturebook_delivery_variants_status"]["columns"] == ("status",)

    segment_indexes = _sqlite_indexes(database_path, "picturebook_localized_segments")
    assert segment_indexes["ix_picturebook_localized_segments_segment_id"]["columns"] == ("segment_id",)
    assert segment_indexes["ix_picturebook_localized_segments_segment_id"]["unique"] is True
    assert segment_indexes["ix_picturebook_localized_segments_delivery_variant_id"]["columns"] == (
        "delivery_variant_id",
    )
    assert segment_indexes["ix_picturebook_localized_segments_status"]["columns"] == ("status",)

    node_indexes = _sqlite_indexes(database_path, "picturebook_production_nodes")
    assert node_indexes["ix_picturebook_production_nodes_parent_task_id"]["columns"] == ("parent_task_id",)
    assert node_indexes["ix_picturebook_production_nodes_delivery_variant_id"]["columns"] == ("delivery_variant_id",)
    assert node_indexes["ix_picturebook_production_nodes_idempotency_key"]["columns"] == ("idempotency_key",)
    assert node_indexes["ix_picturebook_production_nodes_status"]["columns"] == ("status",)
    assert node_indexes["ix_picturebook_production_nodes_delivery_variant_id_node_key"]["columns"] == (
        "delivery_variant_id",
        "node_key",
    )
    assert node_indexes["ix_picturebook_production_nodes_delivery_variant_id_node_key"]["unique"] is True


def test_picturebook_autonomous_models_apply_orm_defaults_on_insert(tmp_path: Path) -> None:
    database_path = tmp_path / "autonomous-defaults.sqlite"
    engine = create_engine(f"sqlite:///{database_path}")

    Base.metadata.create_all(engine)

    from taletoon.db.models import (  # imported lazily so the test fails clearly until models exist
        PicturebookDeliveryVariant,
        PicturebookLocalizedSegment,
        PicturebookProductionNode,
    )

    with Session(engine) as session:
        session.add(
            PicturebookDeliveryVariant(
                delivery_variant_id="variant-en-001",
                project_id="project-001",
                base_variant_id=None,
                language="en",
                config_hash="config-hash-001",
            )
        )
        session.add(
            PicturebookLocalizedSegment(
                segment_id="segment-001",
                delivery_variant_id="variant-en-001",
                page_id="page-001",
                source_segment_id=None,
                language="en",
                text="Narration",
                subtitle_text="Narration",
                sequence_no=1,
            )
        )
        session.add(
            PicturebookProductionNode(
                parent_task_id="task-parent-001",
                delivery_variant_id="variant-en-001",
                node_key="tts:segment-001",
                node_type="tts_segment",
                idempotency_key="idem-001",
            )
        )
        session.commit()

        variant = session.query(PicturebookDeliveryVariant).filter_by(delivery_variant_id="variant-en-001").one()
        segment = session.query(PicturebookLocalizedSegment).filter_by(segment_id="segment-001").one()
        node = session.query(PicturebookProductionNode).filter_by(node_key="tts:segment-001").one()

    assert variant.status == "draft"
    assert variant.script_version == 1
    assert variant.production_config_snapshot_json == {}
    assert variant.asset_reuse_policy_json == {}
    assert variant.output_manifest_json == {}
    assert variant.error_payload_json is None
    assert variant.created_at is not None
    assert variant.updated_at is not None

    assert segment.duration_ms is None
    assert segment.audio_asset_id is None
    assert segment.status == "draft"
    assert segment.error_payload_json is None

    assert node.depends_on_json == []
    assert node.status == "pending"
    assert node.attempt_no == 0
    assert node.max_attempts == 2
    assert node.progress_current == 0
    assert node.progress_total == 1
    assert node.artifact_ids_json == []
    assert node.retryable is False
    assert node.blocked_reason is None
