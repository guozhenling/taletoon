"""Tests for the safe model-settings API (Task 1).

Covers: API keys are redacted from responses, empty-key updates preserve the
existing key status, and the multimodal model name/env flows through.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from taletoon.api import model_settings_routes
from taletoon.api.main import create_app
from taletoon.config import Settings
from taletoon.db.repositories import get_model_setting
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


def test_empty_api_key_update_preserves_existing_key_status(monkeypatch, tmp_path: Path) -> None:
    db_url = f"sqlite+pysqlite:///{tmp_path / 'settings.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("MULTIMODAL_API_KEY", "existing-secret")

    client = TestClient(create_app())
    response = client.post(
        "/settings/models/multimodal",
        json={
            "provider": "mimo",
            "base_url": "https://example.com/v1/chat/completions",
            "model_name": "mimo-v2.5",
            "api_key": "",
            "enabled": True,
            "capabilities": ["text", "image", "video", "audio"],
            "strategy": {
                "max_video_seconds": 90,
                "max_frames": 12,
                "frame_strategy": "opening_dense",
                "analyze_audio": True,
                "generate_assets": True,
                "save_intermediate_frames": False,
            },
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["multimodal"]["has_api_key"] is True
    assert "existing-secret" not in response.text


def test_image_model_name_update_returns_safe_settings(monkeypatch, tmp_path: Path) -> None:
    """Editing the image model name must not expose an internal 500 response."""
    db_url = f"sqlite+pysqlite:///{tmp_path / 'settings.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("IMAGE_API_KEY", "image-secret")

    client = TestClient(create_app())
    response = client.post(
        "/settings/models/image",
        json={
            "provider": "openai_compatible",
            "base_url": "https://api.example.test",
            "model_name": "gpt-image-test",
            "api_key": "",
            "enabled": True,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["image"]["model_name"] == "gpt-image-test"
    assert payload["image"]["has_api_key"] is True
    assert "image-secret" not in response.text


def test_image_settings_round_trip_exact_landscape_profile(monkeypatch, tmp_path: Path) -> None:
    """An exact supported profile is returned safely after an image settings update."""
    db_url = f"sqlite+pysqlite:///{tmp_path / 'settings.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    client = TestClient(create_app())
    payload = {
        "provider": "openai_compatible",
        "base_url": "https://image.example.test",
        "model_name": "example-image",
        "enabled": True,
        "image_canvas_profile": {
            "profile_id": "example-landscape-v1",
            "supported_sizes": ["1920x1080"],
            "comic_landscape_size": "1920x1080",
            "enforce_exact_aspect_ratio": True,
            "allow_letterbox": False,
            "allow_crop": False,
        },
    }

    response = client.put("/settings/models/image", json=payload)

    assert response.status_code == 200
    assert client.get("/settings/models").json()["image"]["image_canvas_profile"] == payload["image_canvas_profile"]


def test_image_settings_omitting_profile_preserves_existing_secret_free_profile(monkeypatch, tmp_path: Path) -> None:
    """Routine image edits must retain the safe image-only strategy profile."""
    db_url = f"sqlite+pysqlite:///{tmp_path / 'settings.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    client = TestClient(create_app())
    profile = {
        "profile_id": "example-landscape-v1",
        "supported_sizes": ["1920x1080"],
        "comic_landscape_size": "1920x1080",
        "enforce_exact_aspect_ratio": True,
        "allow_letterbox": False,
        "allow_crop": False,
    }
    create_response = client.put(
        "/settings/models/image",
        json={
            "provider": "openai_compatible",
            "base_url": "https://image.example.test",
            "model_name": "example-image",
            "api_key": "image-secret",
            "enabled": True,
            "image_canvas_profile": profile,
        },
    )
    assert create_response.status_code == 200

    update_response = client.post(
        "/settings/models/image",
        json={
            "provider": "openai_compatible",
            "base_url": "https://image.example.test",
            "model_name": "renamed-image",
            "enabled": True,
        },
    )

    assert update_response.status_code == 200
    assert update_response.json()["image"]["image_canvas_profile"] == profile
    assert "image-secret" not in update_response.text
    with session_scope(Settings().database_url) as session:
        image_row = get_model_setting(session, "image")
        assert image_row is not None
        assert image_row.strategy_json == {"image_canvas_profile": profile}
        assert "image-secret" not in str(image_row.strategy_json)


def test_model_settings_lock_is_reported_as_retryable_service_error(monkeypatch, tmp_path: Path) -> None:
    db_url = f"sqlite+pysqlite:///{tmp_path / 'settings.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)

    def locked_update(_update):
        raise OperationalError("UPDATE model_settings", {}, Exception("database is locked"))

    monkeypatch.setattr(model_settings_routes, "update_image_model_settings", locked_update)
    client = TestClient(create_app())
    response = client.post(
        "/settings/models/image",
        json={
            "provider": "openai_compatible",
            "base_url": "https://api.example.test",
            "model_name": "gpt-image-test",
            "api_key": "",
            "enabled": True,
        },
    )

    assert response.status_code == 503
    assert "长时间任务正在写入数据库" in response.json()["detail"]
