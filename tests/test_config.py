from taletoon.config import Settings


def test_settings_load_from_environment(monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/test")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setenv("IMAGE_MODEL_ENABLED", "true")
    settings = Settings()

    assert settings.app_env == "test"
    assert settings.database_url.endswith("/test")
    assert settings.llm_model == "test-model"
    assert settings.image_model_enabled is True


def test_settings_load_from_dotenv_file(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text(
        "APP_ENV=test\nDATABASE_URL=postgresql://localhost/dotenv\nTTS_MODEL=dotenv-voice\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    for name in ("APP_ENV", "DATABASE_URL", "TTS_MODEL"):
        monkeypatch.delenv(name, raising=False)

    settings = Settings()

    assert settings.app_env == "test"
    assert settings.database_url.endswith("/dotenv")
    assert settings.tts_model == "dotenv-voice"


def test_settings_fall_back_to_local_defaults(monkeypatch) -> None:
    for name in ("APP_ENV", "DATABASE_URL", "LLM_API_KEY", "IMAGE_API_KEY", "TTS_API_KEY"):
        monkeypatch.delenv(name, raising=False)

    settings = Settings(_env_file=None)

    assert settings.database_url == "sqlite+pysqlite:///./work/taletoon.db"
    assert settings.image_model_enabled is False
    assert settings.tts_model_enabled is False
