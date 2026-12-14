"""Tests for the safe model-settings API (Task 1).

Covers: API keys are redacted from responses, empty-key updates preserve the
existing key status, and the multimodal model name/env flows through.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from taletoon.api.main import create_app
from taletoon.db.session import session_scope


def test_get_model_settings_redacts_api_keys(monkeypatch, tmp_path: Path) -> None:
    db_url = f"sqlite+pysqlite:///{tmp_path / 'settings.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("LLM_API_KEY", "text-secret")
    monkeypatch.setenv("MULTIMODAL_API_KEY", "multi-secret")
    monkeypatch.setenv("MULTIMODAL_MODEL", "mimo-v2.5")

    client = TestClient(create_app())
    response = client.get("/settings/models")

    assert response.status_code == 200
    payload = response.json()
    assert payload["text"]["has_api_key"] is True
    assert payload["multimodal"]["has_api_key"] is True
    assert payload["multimodal"]["model_name"] == "mimo-v2.5"
    assert "text-secret" not in response.text
    assert "multi-secret" not in response.text
    assert "api_key" not in payload["text"]
    assert "api_key" not in payload["multimodal"]


def test_settings_show_each_value_in_effect_and_where_it_comes_from(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("IMAGE_MODEL=image-from-file\nIMAGE_API_KEY=image-secret\n", encoding="utf-8")
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'settings.db'}")
    monkeypatch.setenv("LLM_MODEL", "text-from-env")
    monkeypatch.delenv("IMAGE_MODEL", raising=False)
    monkeypatch.delenv("IMAGE_API_KEY", raising=False)

    payload = TestClient(create_app()).get("/settings/models").json()
    groups = {group["kind"]: {row["env"]: row for row in group["fields"]} for group in payload["effective"]}
    assert groups["text"]["LLM_MODEL"]["value"] == "text-from-env"
    assert groups["text"]["LLM_MODEL"]["source"] == "环境变量 LLM_MODEL"
    assert groups["image"]["IMAGE_MODEL"]["value"] == "image-from-file"
    assert groups["image"]["IMAGE_MODEL"]["source"] == ".env 的 IMAGE_MODEL"
    assert groups["image"]["IMAGE_API_KEY"]["value"] == "已设置"  # keys are never shown
    assert groups["image"]["IMAGE_CONCURRENCY"] == {
        "label": "同时生成",
        "env": "IMAGE_CONCURRENCY",
        "value": "3",
        "set": True,
        "source": "默认值",
    }
    assert "image-secret" not in str(payload)


def test_values_saved_by_the_old_settings_page_no_longer_apply_and_are_listed(monkeypatch, tmp_path: Path) -> None:
    from taletoon.db.models import ModelSetting
    from taletoon.model_settings.service import resolve_provider_runtime_config

    monkeypatch.chdir(tmp_path)
    db_url = f"sqlite+pysqlite:///{tmp_path / 'settings.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("IMAGE_MODEL", "image-from-env")
    monkeypatch.setenv("IMAGE_BASE_URL", "https://env.test")
    with session_scope(db_url) as session:
        session.add(
            ModelSetting(
                model_type="image", provider="openai_compatible", base_url="https://old.test", model_name="old-image"
            )
        )

    runtime = resolve_provider_runtime_config("image")
    assert (runtime.model_name, runtime.base_url) == ("image-from-env", "https://env.test")
    notes = TestClient(create_app()).get("/settings/models").json()["legacy_notes"]
    assert any("old-image" in note and "image-from-env" in note for note in notes)


def test_settings_can_no_longer_be_edited_from_the_page() -> None:
    client = TestClient(create_app())
    for kind in ("text", "multimodal", "image", "tts"):
        assert client.post(f"/settings/models/{kind}", json={}).status_code in {404, 405}
