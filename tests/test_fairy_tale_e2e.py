"""童话漫画 v2 端到端：已审核来源 -> 完整故事 -> 多集分镜确认 -> 注入生产 provider -> 每集产物与报告。

全程不调用真实图片/TTS/ffmpeg provider；所有模型调用使用可注入替身。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from taletoon.api.fairy_tale_routes import router as fairy_tale_router
from taletoon.api.workbench_routes import router as workbench_router
import taletoon.db.models  # noqa: F401

REPO_ROOT = Path(__file__).resolve().parents[1]
VERSIONS_DIR = REPO_ROOT / "migrations" / "versions"


def _load_migration_module(filename: str):
    migration_path = VERSIONS_DIR / filename
    spec = importlib.util.spec_from_file_location(migration_path.stem, migration_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_migration(db_path: Path, filename: str, fn_name: str) -> None:
    module = _load_migration_module(filename)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as connection:
            context = MigrationContext.configure(connection)
            operations = Operations(context)
            original_op = module.op
            module.op = operations
            try:
                getattr(module, fn_name)()
            finally:
                module.op = original_op
    finally:
        engine.dispose()


def _configure_env(monkeypatch, tmp_path) -> str:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("RAW_ARCHIVE_DIR", str(tmp_path / "raw"))
    return database_url


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(fairy_tale_router)
    app.include_router(workbench_router)
    return TestClient(app)


def _stub_summary(page_ids):
    from taletoon.picturebook.schemas import ImageGenerationSummary

    return ImageGenerationSummary(
        project_id="stub", generated=len(page_ids), skipped=0, failed=0, asset_ids=[], failed_pages=[]
    )


def _stub_video():
    from taletoon.picturebook.schemas import VideoComposeSummary

    return VideoComposeSummary(
        project_id="stub", video_path="stub.mp4", subtitle_path="stub.srt", duration_ms=1000, asset_ids=[]
    )
