import base64
import json
from pathlib import Path
import urllib.error

import pytest

from taletoon.image_generation.client import (
    ImageGenerationError,
    build_provider_request,
    generate_image_bytes,
)
from taletoon.image_generation.schemas import ImageGenerationInput, ImageGenerationMode

PNG_BYTES = b"\x89PNG\r\n\x1a\nfake-png"


def test_text_mode_builds_generations_json_request() -> None:
    request = ImageGenerationInput(
        mode=ImageGenerationMode.TEXT,
        prompt="a room",
        quality="high",
        background="white",
        output_format="png",
        input_fidelity="high",
    )

    provider_request = build_provider_request(request, api_key="secret")
    body = json.loads(provider_request.data.decode("utf-8"))

    assert provider_request.full_url == "https://api.openai.com/v1/images/generations"
    assert provider_request.get_header("Authorization") == "Bearer secret"
    assert provider_request.get_header("Content-type") == "application/json"
    assert body["model"] == "gpt-image-2"
    assert body["prompt"] == "a room"
    assert body["response_format"] == "b64_json"
    assert body["quality"] == "high"
    assert body["background"] == "white"
    assert body["output_format"] == "png"
    assert body["input_fidelity"] == "high"


def test_image_mode_builds_edits_multipart_request(tmp_path: Path) -> None:
    image = tmp_path / "input.png"
    image.write_bytes(PNG_BYTES)
    request = ImageGenerationInput(mode=ImageGenerationMode.IMAGE, image_path=image)

    provider_request = build_provider_request(request, api_key="secret")
    body = provider_request.data

    assert provider_request.full_url == "https://api.openai.com/v1/images/edits"
    assert provider_request.get_header("Authorization") == "Bearer secret"
    assert "multipart/form-data" in provider_request.get_header("Content-type")
    assert b'name="image"; filename="input.png"' in body
    assert "基于参考图片生成一张高质量变体".encode() in body


def test_image_text_mode_builds_edits_multipart_with_multiple_images(tmp_path: Path) -> None:
    first = tmp_path / "first.png"
    second = tmp_path / "second.png"
    first.write_bytes(PNG_BYTES)
    second.write_bytes(PNG_BYTES)
    request = ImageGenerationInput(
        mode=ImageGenerationMode.IMAGE_TEXT,
        prompt="keep both characters consistent",
        image_paths=[first, second],
        input_fidelity="high",
    )

    provider_request = build_provider_request(request, api_key="secret")
    body = provider_request.data

    assert provider_request.full_url == "https://api.openai.com/v1/images/edits"
    assert body.count(b'name="image"; filename=') == 2
    assert b'filename="first.png"' in body
    assert b'filename="second.png"' in body
    assert b'name="input_fidelity"' in body
    assert b"high" in body


def test_image_text_mode_requires_prompt(tmp_path: Path) -> None:
    image = tmp_path / "input.png"
    image.write_bytes(PNG_BYTES)
    request = ImageGenerationInput(mode=ImageGenerationMode.IMAGE_TEXT, image_path=image)

    with pytest.raises(ValueError, match="图\\+文生图需要填写 prompt"):
        build_provider_request(request, api_key="secret")


def test_missing_uploaded_image_file_raises_error(tmp_path: Path) -> None:
    request = ImageGenerationInput(mode=ImageGenerationMode.IMAGE, image_path=tmp_path / "missing.png")

    with pytest.raises(ImageGenerationError, match="Image file does not exist"):
        build_provider_request(request, api_key="secret")


def test_unsupported_uploaded_image_suffix_raises_error(tmp_path: Path) -> None:
    image = tmp_path / "input.gif"
    image.write_bytes(PNG_BYTES)
    request = ImageGenerationInput(mode=ImageGenerationMode.IMAGE, image_path=image)

    with pytest.raises(ImageGenerationError, match="Unsupported image type"):
        build_provider_request(request, api_key="secret")


def test_generate_image_bytes_decodes_b64_json(monkeypatch: pytest.MonkeyPatch) -> None:
    encoded = base64.b64encode(PNG_BYTES).decode("ascii")

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self) -> bytes:
            return json.dumps({"data": [{"b64_json": encoded}]}).encode("utf-8")

    monkeypatch.setenv("IMAGE_API_KEY", "secret")
    monkeypatch.setattr("urllib.request.urlopen", lambda request, timeout: FakeResponse())

    result = generate_image_bytes(ImageGenerationInput(mode=ImageGenerationMode.TEXT, prompt="a room"))

    assert result == [PNG_BYTES]


def test_generate_image_bytes_decodes_data_url(monkeypatch: pytest.MonkeyPatch) -> None:
    encoded = base64.b64encode(PNG_BYTES).decode("ascii")

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self) -> bytes:
            return json.dumps({"data": [{"url": f"data:image/png;base64,{encoded}"}]}).encode("utf-8")

    monkeypatch.setenv("IMAGE_API_KEY", "secret")
    monkeypatch.setattr("urllib.request.urlopen", lambda request, timeout: FakeResponse())

    result = generate_image_bytes(ImageGenerationInput(mode=ImageGenerationMode.TEXT, prompt="a room"))

    assert result == [PNG_BYTES]


def test_generate_image_bytes_downloads_http_url(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    class FakeResponse:
        def __init__(self, data: bytes):
            self._data = data

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self) -> bytes:
            return self._data

    def fake_urlopen(request, timeout):
        calls.append(getattr(request, "full_url", request))
        if len(calls) == 1:
            return FakeResponse(json.dumps({"data": [{"url": "https://cdn.example.com/out.png"}]}).encode("utf-8"))
        return FakeResponse(PNG_BYTES)

    monkeypatch.setenv("IMAGE_API_KEY", "secret")
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    result = generate_image_bytes(ImageGenerationInput(mode=ImageGenerationMode.TEXT, prompt="a room"))

    assert result == [PNG_BYTES]
    assert calls[1] == "https://cdn.example.com/out.png"


def test_generate_image_bytes_maps_provider_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    body = json.dumps(
        {"error": {"type": "permission_error", "message": "image generation is not enabled for this group"}}
    ).encode("utf-8")

    def fake_urlopen(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, None)

    class FakeHTTPError(urllib.error.HTTPError):
        def read(self) -> bytes:
            return body

    def fake_error(request, timeout):
        raise FakeHTTPError(request.full_url, 403, "Forbidden", {}, None)

    monkeypatch.setenv("IMAGE_API_KEY", "secret")
    monkeypatch.setattr("urllib.request.urlopen", fake_error)

    with pytest.raises(ImageGenerationError, match="图片生成权限未开启"):
        generate_image_bytes(ImageGenerationInput(mode=ImageGenerationMode.TEXT, prompt="a room"))


def test_generate_image_bytes_explains_exhausted_image_api_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    body = json.dumps({"code": "API_KEY_QUOTA_EXHAUSTED", "message": "API key 额度已用完"}).encode("utf-8")

    class FakeHTTPError(urllib.error.HTTPError):
        def read(self) -> bytes:
            return body

    def fake_urlopen(request, timeout):
        raise FakeHTTPError(request.full_url, 429, "Too Many Requests", {}, None)

    monkeypatch.setenv("IMAGE_API_KEY", "secret")
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    with pytest.raises(ImageGenerationError, match="图片模型 API Key 额度已用完"):
        generate_image_bytes(ImageGenerationInput(mode=ImageGenerationMode.TEXT, prompt="a room"))


def test_generate_image_bytes_accepts_image_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    encoded = base64.b64encode(PNG_BYTES).decode("ascii")
    seen = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self) -> bytes:
            return json.dumps({"data": [{"b64_json": encoded}]}).encode("utf-8")

    def fake_urlopen(request, timeout):
        seen["authorization"] = request.get_header("Authorization")
        return FakeResponse()

    monkeypatch.delenv("IMAGE_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("IMAGE_API_KEY", "image-secret")
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    result = generate_image_bytes(ImageGenerationInput(mode=ImageGenerationMode.TEXT, prompt="a room"))

    assert result == [PNG_BYTES]
    assert seen["authorization"] == "Bearer image-secret"
