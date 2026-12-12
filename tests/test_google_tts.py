"""Google Cloud Text-to-Speech provider: request shape, voices, WAV duration."""

import base64
from io import BytesIO
import json
import wave

import pytest

from taletoon.picturebook import tts_client
from taletoon.picturebook.tts_client import TtsGenerationError, _default_tts_provider, _google_voice


def _wav(seconds: float, rate: int = 24000) -> bytes:
    buffer = BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x00\x10" * int(rate * seconds))
    return buffer.getvalue()


class _Response:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None


@pytest.fixture
def google_env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}")
    monkeypatch.setenv("TTS_PROVIDER", "google_cloud")
    monkeypatch.setenv("TTS_API_KEY", "AIza-test")
    monkeypatch.delenv("TTS_BASE_URL", raising=False)
    sent: list = []

    def fake_urlopen(request, timeout=0):
        sent.append(request)
        return _Response(json.dumps({"audioContent": base64.b64encode(_wav(1.5)).decode()}).encode())

    monkeypatch.setattr(tts_client.urllib.request, "urlopen", fake_urlopen)
    return sent


def test_google_request_uses_api_key_header_voice_and_rate(google_env) -> None:
    audio = _default_tts_provider("Once upon a time.", "en-US-Chirp3-HD-Puck", 0.85)

    request = google_env[0]
    body = json.loads(request.data)
    assert request.full_url == "https://texttospeech.googleapis.com/v1/text:synthesize"
    assert request.get_header("X-goog-api-key") == "AIza-test"
    assert "Authorization" not in request.headers
    assert body["voice"] == {"languageCode": "en-US", "name": "en-US-Chirp3-HD-Puck"}
    assert body["audioConfig"]["audioEncoding"] == "LINEAR16"
    assert body["audioConfig"]["speakingRate"] == 0.85
    assert audio.extension == ".wav" and audio.duration_ms == 1500


def test_google_falls_back_to_a_default_voice_for_the_text_language() -> None:
    assert _google_voice("alloy", "从前有一座山。") == ("cmn-CN", "cmn-CN-Chirp3-HD-Aoede")
    assert _google_voice("alloy", "Once upon a time.") == ("en-US", "en-US-Chirp3-HD-Kore")
    assert _google_voice("cmn-CN-Chirp3-HD-Charon", "hi") == ("cmn-CN", "cmn-CN-Chirp3-HD-Charon")


def test_google_error_is_reported_with_its_body(google_env, monkeypatch) -> None:
    import urllib.error

    def refuse(request, timeout=0):
        raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, BytesIO(b"API key not valid"))

    monkeypatch.setattr(tts_client.urllib.request, "urlopen", refuse)
    with pytest.raises(TtsGenerationError, match="API key not valid"):
        _default_tts_provider("Hello.", "en-US-Chirp3-HD-Kore", 1.0)


def test_voice_picker_offers_google_voices_when_google_is_configured(google_env) -> None:
    from taletoon.picturebook.voice_catalog import list_fairy_tale_voices, seed_fairy_tale_voice_previews

    catalog = list_fairy_tale_voices()
    assert {voice["voice_id"] for voice in catalog["en"]} >= {"en-US-Chirp3-HD-Kore", "en-US-Chirp3-HD-Puck"}
    assert all(voice["voice_id"].startswith("cmn-CN-Chirp3-HD-") for voice in catalog["zh"])

    assert seed_fairy_tale_voice_previews() == 8  # previews go through the Google provider
    assert {json.loads(r.data)["voice"]["languageCode"] for r in google_env} == {"en-US", "cmn-CN"}


def test_image_canvas_size_from_env_unblocks_landscape_pages(tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace

    from taletoon.picturebook.image_pipeline import ComicImageContractError, resolve_comic_canvas_contract

    monkeypatch.chdir(tmp_path)
    page = SimpleNamespace(layout_template="landscape_quad_v2")
    with pytest.raises(ComicImageContractError, match="image_canvas_profile_missing"):
        resolve_comic_canvas_contract(page, None)

    monkeypatch.setenv("IMAGE_CANVAS_SIZE", "1920x1080")
    assert resolve_comic_canvas_contract(page, None).requested_size == "1920x1080"
    # A database row without a stored profile falls back to the same setting.
    row = SimpleNamespace(strategy_json={})
    assert resolve_comic_canvas_contract(page, row).requested_size == "1920x1080"

    monkeypatch.setenv("IMAGE_CANVAS_SIZE", "1536x1024")  # not 16:9
    with pytest.raises(ComicImageContractError):
        resolve_comic_canvas_contract(page, None)
