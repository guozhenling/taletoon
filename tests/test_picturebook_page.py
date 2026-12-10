from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from taletoon.api.picturebook_routes import router as picturebook_router


def _configure_env(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'picturebook-page.db'}")
    monkeypatch.setenv("RAW_ARCHIVE_DIR", str(tmp_path / "raw"))
    monkeypatch.setenv("REPORT_DIR", str(tmp_path / "reports"))


def _create_client() -> TestClient:
    app = FastAPI()
    app.include_router(picturebook_router)
    return TestClient(app)


def test_picturebook_page_renders_modeled_chinese_workflow(monkeypatch, tmp_path: Path) -> None:
    _configure_env(monkeypatch, tmp_path)
    client = _create_client()

    response = client.get("/picturebooks/view")

    assert response.status_code == 200
    html = response.text
    assert "绘本工作台" in html
    assert "连续故事" in html
    assert "简单主题" in html
    assert "旧版单词卡" in html
    assert 'name="generation_mode"' in html
    assert 'name="topic_brief"' in html
    assert 'name="target_vocabulary"' in html
    assert 'name="primary_learning_word"' in html
    assert 'name="target_duration_seconds"' in html
    assert "字幕样式" in html
    assert "主学习词" in html
    assert "故事 brief" in html
    assert "主题词编辑器" in html


def test_picturebook_page_renders_source_picker_and_stage_actions(monkeypatch, tmp_path: Path) -> None:
    _configure_env(monkeypatch, tmp_path)
    client = _create_client()

    html = client.get("/picturebooks/view").text

    assert "本地视频报告" in html
    assert "标题 / 文件名 / 状态" in html
    assert "不展示内部 ID 作为主文案" in html
    assert "规划" in html
    assert "图片" in html
    assert "配音" in html
    assert "合成" in html
    assert "质量检查" in html
    assert "查看来源" in html
    assert "下载报告" in html
    assert "失败页重试" in html
    assert "data-save-page" in html
    assert "PATCH" in html
    assert "/picturebooks/${encodeURIComponent(currentProjectId)}/report" in html
    assert "错误码" in html


def test_picturebook_page_mounts_a_dedicated_form_for_each_mode(monkeypatch, tmp_path: Path) -> None:
    _configure_env(monkeypatch, tmp_path)
    html = _create_client().get("/picturebooks/view").text

    assert "data-mode-form-host" in html
    assert "renderModeForm" in html
    assert "draftsByMode" in html
    assert "buildPayloadForMode" in html
    assert "window.__picturebookModeMeta" in html
    assert "data-mode-visible=" not in html


def test_picturebook_page_uses_safe_mode_metadata_for_projects(monkeypatch, tmp_path: Path) -> None:
    _configure_env(monkeypatch, tmp_path)

    html = _create_client().get("/picturebooks/view").text

    assert "function modeMetaFor(mode)" in html
    assert 'MODE_META[project.generation_mode || "legacy"].title' not in html
