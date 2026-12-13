"""Parallel page images and narration each rewrite the delivery report; none may be lost."""

from __future__ import annotations

import threading
import time

from taletoon.db.models import PicturebookDeliveryVariant
from taletoon.db.session import session_scope
from taletoon.picturebook import fairy_tale_reporting
from taletoon.picturebook.fairy_tale_reporting import record_fairy_tale_production_node_report


def test_parallel_node_reports_do_not_overwrite_each_other(tmp_path, monkeypatch) -> None:
    url = f"sqlite+pysqlite:///{tmp_path / 'reports.db'}"
    with session_scope(url) as session:
        session.add(
            PicturebookDeliveryVariant(
                delivery_variant_id="v1", project_id="p1", language="en", config_hash="h", output_manifest_json={}
            )
        )

    summarize = fairy_tale_reporting._summarize_episode_node_status

    def slow_summary(nodes):  # noqa: ANN001
        time.sleep(0.05)  # widen the read-modify-write window the way real work does
        return summarize(nodes)

    monkeypatch.setattr(fairy_tale_reporting, "_summarize_episode_node_status", slow_summary)
    start = threading.Barrier(8)
    errors: list[Exception] = []

    def report(index: int) -> None:
        try:
            start.wait()
            with session_scope(url) as session:
                record_fairy_tale_production_node_report(
                    session,
                    delivery_variant_id="v1",
                    episode_no=1,
                    node_type="tts_segment",
                    node_key=f"tts_segment:episode-1:segment-{index}",
                    artifact_ids=[f"a{index}"],
                )
        except Exception as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=report, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors
    with session_scope(url) as session:
        manifest = session.query(PicturebookDeliveryVariant).one().output_manifest_json
    assert len(manifest["episodes"]["1"]["nodes"]) == 8
