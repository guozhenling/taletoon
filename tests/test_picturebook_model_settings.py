from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest

from taletoon.api.main import create_app
from taletoon.model_settings.schemas import ImageCanvasProfile
from taletoon.model_settings.service import ProviderRuntimeConfig


def test_model_settings_include_image_and_tts(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'test.db'}")
    client = TestClient(create_app())

    response = client.get("/settings/models")

    assert response.status_code == 200
    data = response.json()
    assert "image" in data
    assert "tts" in data


def test_model_settings_reads_image_key_from_env_file(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'test.db'}")
    monkeypatch.delenv("IMAGE_API_KEY", raising=False)
    (tmp_path / ".env").write_text("IMAGE_API_KEY=from-env-file\n", encoding="utf-8")
    client = TestClient(create_app())

    response = client.get("/settings/models")

    assert response.status_code == 200
    assert response.json()["image"]["has_api_key"] is True


def test_tts_runtime_resolver_reads_same_env_as_model_settings(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'test.db'}")
    monkeypatch.delenv("TTS_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    (tmp_path / ".env").write_text("OPENAI_API_KEY=sk-test\nTTS_BASE_URL=https://example.test\n", encoding="utf-8")

    from taletoon.model_settings.service import resolve_provider_runtime_config

    config = resolve_provider_runtime_config("tts")

    assert config.has_api_key is True
    assert config.api_key == "sk-test"
    assert config.base_url == "https://example.test"


def test_image_runtime_resolver_reads_reference_doc_base_url_env(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'test.db'}")
    monkeypatch.delenv("IMAGE_API_KEY", raising=False)
    monkeypatch.delenv("IMAGE_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    (tmp_path / ".env").write_text(
        "IMAGE_API_BASE_URL=https://image.example.test\nIMAGE_API_KEY=sk-image\n", encoding="utf-8"
    )

    from taletoon.model_settings.service import resolve_provider_runtime_config

    config = resolve_provider_runtime_config("image")

    assert config.has_api_key is True
    assert config.api_key == "sk-image"
    assert config.base_url == "https://image.example.test"


def test_image_canvas_profile_rejects_non_exact_landscape_size() -> None:
    """A supported image size must be mathematically exact 16:9."""
    with pytest.raises(ValidationError, match="16:9"):
        ImageCanvasProfile(
            supported_sizes=["1792x1024"],
            comic_landscape_size="1792x1024",
        )


def test_image_canvas_profile_rejects_crop_or_letterbox() -> None:
    """A strict comic profile cannot opt into a fallback fit strategy."""
    with pytest.raises(ValidationError):
        ImageCanvasProfile(
            supported_sizes=["1920x1080"],
            comic_landscape_size="1920x1080",
            allow_crop=True,
        )


def test_tts_provider_missing_key_uses_resolver_error(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'test.db'}")
    monkeypatch.delenv("TTS_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    from taletoon.picturebook.tts_client import TtsGenerationError, _default_tts_provider

    with pytest.raises(TtsGenerationError, match="TTS 模型缺少 API Key"):
        _default_tts_provider("This is a potato.", "alloy", 0.85)


def test_mimo_tts_provider_uses_chat_completions_contract(monkeypatch) -> None:
    import base64
    import json

    from taletoon.picturebook import tts_client
    from taletoon.picturebook.tts_client import _default_tts_provider

    captured = {}

    def fake_resolver(kind: str):
        assert kind == "tts"
        return ProviderRuntimeConfig(
            kind="tts",
            provider="openai_compatible",
            base_url="https://token-plan-cn.xiaomimimo.com/v1/chat/completions",
            model_name="mimo-v2.5-tts",
            api_key="secret",
            has_api_key=True,
            api_key_source="test",
        )

    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self) -> bytes:
            return json.dumps(
                {
                    "choices": [
                        {
                            "message": {
                                "audio": {
                                    "data": base64.b64encode(b"wav-bytes").decode("ascii"),
                                }
                            }
                        }
                    ]
                }
            ).encode("utf-8")

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["headers"] = dict(request.header_items())
        captured["payload"] = json.loads(request.data.decode("utf-8"))
        captured["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setattr(tts_client, "resolve_provider_runtime_config", fake_resolver)
    monkeypatch.setattr(tts_client.urllib.request, "urlopen", fake_urlopen)

    audio = _default_tts_provider("This is a potato.", "alloy", 0.85)

    assert captured["url"] == "https://token-plan-cn.xiaomimimo.com/v1/chat/completions"
    assert captured["headers"]["Api-key"] == "secret"
    assert "Authorization" not in captured["headers"]
    assert captured["payload"]["model"] == "mimo-v2.5-tts"
    assert captured["payload"]["messages"][0]["role"] == "user"
    assert "Slow pace" not in captured["payload"]["messages"][0]["content"]
    assert "do not stretch" in captured["payload"]["messages"][0]["content"]
    assert captured["payload"]["messages"][1] == {"role": "assistant", "content": "This is a potato."}
    assert captured["payload"]["audio"] == {"format": "wav", "voice": "Chloe"}
    assert audio.audio_bytes == b"wav-bytes"
    assert audio.mime_type == "audio/wav"
    assert audio.extension == ".wav"


def test_mimo_tts_provider_uses_chinese_story_style_for_chinese_text(monkeypatch) -> None:
    import base64
    import json

    from taletoon.picturebook import tts_client
    from taletoon.picturebook.tts_client import _default_tts_provider

    captured = {}

    def fake_resolver(kind: str):
        return ProviderRuntimeConfig(
            kind=kind,
            provider="openai_compatible",
            base_url="https://token-plan-cn.xiaomimimo.com/v1/chat/completions",
            model_name="mimo-v2.5-tts",
            api_key="secret",
            has_api_key=True,
            api_key_source="test",
        )

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self) -> bytes:
            return json.dumps(
                {"choices": [{"message": {"audio": {"data": base64.b64encode(b"wav").decode()}}}]}
            ).encode()

    def fake_urlopen(request, timeout):
        captured["payload"] = json.loads(request.data.decode("utf-8"))
        return FakeResponse()

    monkeypatch.setattr(tts_client, "resolve_provider_runtime_config", fake_resolver)
    monkeypatch.setattr(tts_client.urllib.request, "urlopen", fake_urlopen)

    _default_tts_provider("很久以前，在遥远的国度里。", "bingtang", 1.0, "温柔亲切的成年女声，为小学儿童讲童话。")

    style = captured["payload"]["messages"][0]["content"]
    assert "中文童话讲述" in style
    assert "English" not in style
