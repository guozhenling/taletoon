from pathlib import Path

from fastapi.testclient import TestClient

from taletoon.api.main import create_app

PNG_BYTES = b"\x89PNG\r\n\x1a\nfake-png"


def _configure_env(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}")
    monkeypatch.setenv("RAW_ARCHIVE_DIR", str(tmp_path / "raw"))


def test_image_generation_page_renders(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    client = TestClient(create_app())

    response = client.get("/images/generate/view")

    assert response.status_code == 200
    html = response.text
    assert "图片生成" in html
    assert "data-image-generation-form" in html
    assert 'name="mode"' in html
    assert 'name="prompt"' in html
    assert 'name="image"' in html
    assert 'name="size"' in html
    assert 'name="model"' in html
    assert 'name="base_url"' not in html
    assert 'name="timeout"' in html
    assert "/images/generate" in html
    assert "下载图片" in html
    assert ".generated-image img" in html
    assert "object-fit: contain" in html


def test_image_generation_nav_link_is_present(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    client = TestClient(create_app())

    html = client.get("/images/generate/view").text

    assert 'href="/images/generate/view"' in html
    assert "图片生成" in html


def test_text_generation_returns_download_url(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("taletoon.api.image_generation_routes.OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(
        "taletoon.api.image_generation_routes.generate_image_bytes",
        lambda request: [PNG_BYTES],
    )
    client = TestClient(create_app())

    response = client.post(
        "/images/generate",
        data={"mode": "text", "prompt": "anime storyboard", "size": "1024x1024"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["images"][0]["download_url"].startswith("/images/generated/")
    assert (tmp_path / payload["images"][0]["filename"]).read_bytes() == PNG_BYTES


def test_image_generation_requires_upload_for_image_mode() -> None:
    client = TestClient(create_app())

    response = client.post("/images/generate", data={"mode": "image", "prompt": ""})

    assert response.status_code == 400
    assert "上传参考图" in response.json()["detail"]


def test_image_generation_accepts_uploaded_image(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("taletoon.api.image_generation_routes.OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(
        "taletoon.api.image_generation_routes.generate_image_bytes",
        lambda request: [PNG_BYTES],
    )
    client = TestClient(create_app())

    response = client.post(
        "/images/generate",
        data={"mode": "image_text", "prompt": "make it cinematic"},
        files={"image": ("input.png", PNG_BYTES, "image/png")},
    )

    assert response.status_code == 200
    assert response.json()["images"][0]["mode"] == "image_text"


def test_provider_error_is_returned_safely(monkeypatch) -> None:
    from taletoon.image_generation.client import ImageGenerationError

    def fail(_request):
        raise ImageGenerationError("HTTP 400 from image API: content_policy_violation")

    monkeypatch.setattr("taletoon.api.image_generation_routes.generate_image_bytes", fail)
    client = TestClient(create_app())

    response = client.post("/images/generate", data={"mode": "text", "prompt": "blocked"})

    assert response.status_code == 502
    assert "content_policy_violation" in response.json()["detail"]
    assert "Bearer" not in response.json()["detail"]


def test_download_generated_image(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("taletoon.api.image_generation_routes.OUTPUT_DIR", tmp_path)
    image_path = tmp_path / "sample.png"
    image_path.write_bytes(PNG_BYTES)
    client = TestClient(create_app())

    response = client.get("/images/generated/sample.png")

    assert response.status_code == 200
    assert response.content == PNG_BYTES
    assert response.headers["content-type"].startswith("image/png")


def test_download_rejects_path_traversal() -> None:
    client = TestClient(create_app())

    response = client.get("/images/generated/..%2Fsecret.png")

    assert response.status_code in {400, 404}


def test_page_offers_the_configured_model_first_then_the_list(monkeypatch) -> None:
    monkeypatch.setenv("IMAGE_MODEL", "gpt-image-2.6-flare")
    monkeypatch.setenv("IMAGE_MODELS", "gpt-image-2, gpt-image-2.6-flare")

    html = TestClient(create_app()).get("/images/generate/view").text

    assert (
        '<option value="gpt-image-2.6-flare" selected>gpt-image-2.6-flare</option>'
        '<option value="gpt-image-2">gpt-image-2</option></select>'
    ) in html


def test_chosen_model_is_used_and_the_endpoint_comes_from_env(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("IMAGE_BASE_URL", "https://gateway.example")
    monkeypatch.setenv("IMAGE_MODEL", "gpt-image-2")
    monkeypatch.setattr("taletoon.api.image_generation_routes.OUTPUT_DIR", tmp_path)
    seen = []
    monkeypatch.setattr(
        "taletoon.api.image_generation_routes.generate_image_bytes",
        lambda request: seen.append(request) or [PNG_BYTES],
    )
    client = TestClient(create_app())
    form = {"mode": "text", "prompt": "a pig", "base_url": "https://elsewhere.example"}

    client.post("/images/generate", data={**form, "model": "gpt-image-2.6-sunburst"})
    client.post("/images/generate", data=form)

    assert [r.model for r in seen] == ["gpt-image-2.6-sunburst", "gpt-image-2"]
    assert {r.base_url for r in seen} == {"https://gateway.example"}
