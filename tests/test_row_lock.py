"""JSON columns that several workers rewrite must not lose each other's changes."""

from __future__ import annotations

import threading
import time

from taletoon.db.models import PicturebookDeliveryVariant, WorkbenchTask
from taletoon.db.row_lock import lock_row, merge_json
from taletoon.db.session import session_scope
from taletoon.db.workbench_repositories import create_workbench_task
from taletoon.picturebook import fairy_tale_reporting
from taletoon.picturebook.fairy_tale_reporting import (
    reconcile_delivery_variant_status,
    record_fairy_tale_production_node_report,
)


def _run_together(count: int, work) -> list[Exception]:  # noqa: ANN001
    start = threading.Barrier(count)
    errors: list[Exception] = []

    def run(index: int) -> None:
        try:
            start.wait()
            work(index)
        except Exception as exc:  # pragma: no cover - surfaced by the caller
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(index,)) for index in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return errors


def test_parallel_payload_merges_keep_every_key(tmp_path) -> None:
    url = f"sqlite+pysqlite:///{tmp_path / 'merge.db'}"
    with session_scope(url) as session:
        create_workbench_task(
            session,
            task_id="t1",
            task_type="picturebook_production_job",
            input_payload={"project_id": "p1"},
            input_summary={},
        )

    def merge(index: int) -> None:
        with session_scope(url) as session:
            row = merge_json(session, WorkbenchTask, "input_payload", {f"k{index}": index}, task_id="t1")
            assert row is not None
            time.sleep(0.02)  # hold the transaction open the way real work does

    assert _run_together(8, merge) == []
    with session_scope(url) as session:
        payload = session.query(WorkbenchTask).filter_by(task_id="t1").one().input_payload
    assert payload == {"project_id": "p1", **{f"k{index}": index for index in range(8)}}


def test_lock_row_returns_none_for_a_missing_row(tmp_path) -> None:
    url = f"sqlite+pysqlite:///{tmp_path / 'missing.db'}"
    with session_scope(url) as session:
        assert lock_row(session, WorkbenchTask, task_id="nope") is None


def test_reconciling_status_while_steps_report_loses_no_step(tmp_path, monkeypatch) -> None:
    url = f"sqlite+pysqlite:///{tmp_path / 'reconcile.db'}"
    with session_scope(url) as session:
        session.add(
            PicturebookDeliveryVariant(
                delivery_variant_id="v1", project_id="p1", language="en", config_hash="h", output_manifest_json={}
            )
        )

    summarize = fairy_tale_reporting._summarize_episode_node_status

    def slow_summary(nodes):  # noqa: ANN001
        time.sleep(0.03)
        return summarize(nodes)

    monkeypatch.setattr(fairy_tale_reporting, "_summarize_episode_node_status", slow_summary)

    def work(index: int) -> None:
        with session_scope(url) as session:
            if index % 2:
                reconcile_delivery_variant_status(session, "v1")
                time.sleep(0.03)
            else:
                record_fairy_tale_production_node_report(
                    session,
                    delivery_variant_id="v1",
                    episode_no=1,
                    node_type="tts_segment",
                    node_key=f"tts_segment:episode-1:segment-{index}",
                    artifact_ids=[f"a{index}"],
                )

    assert _run_together(8, work) == []
    with session_scope(url) as session:
        manifest = session.query(PicturebookDeliveryVariant).one().output_manifest_json
    assert sorted(manifest["episodes"]["1"]["nodes"]) == [f"tts_segment:episode-1:segment-{i}" for i in (0, 2, 4, 6)]
