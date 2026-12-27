from io import BytesIO
from pathlib import Path
import re
import threading

from fastapi.testclient import TestClient
from PIL import Image

from taletoon.api.main import create_app

PNG_BYTES = b"\x89PNG\r\n\x1a\nfake-png"


def _configure_env(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}")
    monkeypatch.setenv("RAW_ARCHIVE_DIR", str(tmp_path / "raw"))


def test_image_generation_page_renders(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)

    html = TestClient(create_app()).get("/images/generate/view").text

    for name in ("prompt", "model", "size", "quality", "count", "timeout"):
        assert f'name="{name}"' in html
    assert 'name="base_url"' not in html
    assert '"max_references": 16' in html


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
        data={"prompt": "anime storyboard", "size": "1024x1024"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["images"][0]["download_url"].startswith("/images/generated/")
    assert (tmp_path / payload["images"][0]["filename"]).read_bytes() == PNG_BYTES


def test_an_empty_request_is_refused_before_calling_the_provider(monkeypatch) -> None:
    monkeypatch.setattr("taletoon.api.image_generation_routes.generate_image_bytes", lambda _request: 1 / 0)

    response = TestClient(create_app()).post("/images/generate", data={"prompt": " "})

    assert response.status_code == 400
    assert response.json()["detail"] == "先写一段提示词"


def test_image_generation_accepts_uploaded_image(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("taletoon.api.image_generation_routes.OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(
        "taletoon.api.image_generation_routes.generate_image_bytes",
        lambda request: [PNG_BYTES],
    )
    client = TestClient(create_app())

    response = client.post(
        "/images/generate",
        data={"prompt": "make it cinematic"},
        files={"images": ("input.png", PNG_BYTES, "image/png")},
    )

    assert response.status_code == 200
    assert response.json()["images"][0]["mode"] == "image_text"


def test_provider_error_is_returned_safely(monkeypatch) -> None:
    from taletoon.image_generation.client import ImageGenerationError

    def fail(_request):
        raise ImageGenerationError("HTTP 400 from image API: content_policy_violation")

    monkeypatch.setattr("taletoon.api.image_generation_routes.generate_image_bytes", fail)
    client = TestClient(create_app())

    response = client.post("/images/generate", data={"prompt": "blocked"})

    assert response.status_code == 502
    detail = response.json()["detail"]
    assert "content_policy_violation" in detail["message"] and detail["title"] and detail["title_en"]
    assert "Bearer" not in str(detail)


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

    offered = re.findall(r'name="model" value="([^"]+)"( checked)?', html)
    assert offered == [("gpt-image-2.6-flare", " checked"), ("gpt-image-2", "")]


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
    form = {"prompt": "a pig", "base_url": "https://elsewhere.example"}

    client.post("/images/generate", data={**form, "model": "gpt-image-2.6-sunburst"})
    client.post("/images/generate", data=form)

    assert [r.model for r in seen] == ["gpt-image-2.6-sunburst", "gpt-image-2"]
    assert {r.base_url for r in seen} == {"https://gateway.example"}


def _stub(monkeypatch, tmp_path, answer=lambda request: [PNG_BYTES] * request.n) -> list:
    seen: list = []
    monkeypatch.setattr("taletoon.api.image_generation_routes.OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(
        "taletoon.api.image_generation_routes.generate_image_bytes",
        lambda request: seen.append(request) or answer(request),
    )
    return seen


def _uploads(count: int) -> list:
    return [("images", (f"private name {n}.png", PNG_BYTES + bytes([n]), "image/png")) for n in range(count)]


def test_up_to_16_references_keep_their_order_and_lose_their_names(monkeypatch, tmp_path: Path) -> None:
    seen = _stub(monkeypatch, tmp_path)
    client = TestClient(create_app())

    assert client.post("/images/generate", data={"prompt": "x"}, files=_uploads(16)).status_code == 200
    refused = client.post("/images/generate", data={"prompt": "x"}, files=_uploads(17))

    assert refused.status_code == 400 and "16" in refused.json()["detail"]
    assert len(seen) == 1
    paths = seen[0].effective_image_paths()
    assert [path.read_bytes()[-1] for path in paths] == list(range(16))
    assert not any("private" in path.name for path in paths)


def test_quality_and_count_reach_the_provider(monkeypatch, tmp_path: Path) -> None:
    seen = _stub(monkeypatch, tmp_path)
    client = TestClient(create_app())
    form = {"prompt": "x", "model": "gpt-image-2.6-flare"}

    client.post("/images/generate", data={**form, "quality": "max", "count": "2"})
    client.post("/images/generate", data=form)
    too_high = client.post("/images/generate", data={**form, "model": "gpt-image-2", "quality": "max"})
    unknown = client.post("/images/generate", data={**form, "quality": "ultra"})

    assert [(request.quality, request.n) for request in seen] == [("max", 2), (None, 1)]
    assert too_high.status_code == unknown.status_code == 400


def test_history_groups_a_batch_and_can_be_repeated(monkeypatch, tmp_path: Path) -> None:
    _stub(monkeypatch, tmp_path)
    client = TestClient(create_app())
    client.post("/images/generate", data={"prompt": "older"})
    for model in ("gpt-image-2.6-flare", "gpt-image-2.6-sunburst"):
        client.post(
            "/images/generate",
            data={"prompt": "a pig", "model": model, "batch_id": "b1", "size": "1152x2048"},
            files=_uploads(2),
        )

    batches = client.get("/images/history").json()["batches"]

    assert [[run["model"] for run in runs] for runs in batches][0] == ["gpt-image-2.6-flare", "gpt-image-2.6-sunburst"]
    assert batches[1][0]["prompt"] == "older"
    run = batches[0][0]
    assert (run["prompt"], run["size"], len(run["references"])) == ("a pig", "1152x2048", 2)
    assert client.get(f"/images/references/{run['references'][1]}").content == PNG_BYTES + bytes([1])
    assert client.get("/images/references/..%2F..%2Fsecret.png").status_code in {400, 404}

    (tmp_path / batches[1][0]["images"][0]).unlink()  # a deleted image leaves the history
    (tmp_path / "runs" / "99999999-broken.json").write_text("{")
    assert len(client.get("/images/history").json()["batches"]) == 1


def test_models_draw_in_parallel_and_the_app_keeps_answering(monkeypatch, tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    both_drawing = threading.Barrier(3, timeout=10)
    may_finish = threading.Event()

    def slow(_request):
        both_drawing.wait()
        assert may_finish.wait(10)
        return [PNG_BYTES]

    _stub(monkeypatch, tmp_path, slow)
    with TestClient(create_app()) as client, ThreadPoolExecutor(2) as pool:
        runs = [pool.submit(client.post, "/images/generate", data={"prompt": "x", "batch_id": "b"}) for _ in range(2)]
        both_drawing.wait()  # fails if the two requests are served one after the other
        assert client.get("/images/history").json() == {"batches": []}
        may_finish.set()
        assert [run.result().status_code for run in runs] == [200, 200]
        assert len(client.get("/images/history").json()["batches"][0]) == 2


def _picture(size=(64, 48), color="red", kind="PNG", **extra) -> bytes:
    output = BytesIO()
    Image.new("RGB", size, color).save(output, format=kind, **extra)
    return output.getvalue()


def _mask(size=(64, 48), hole=(10, 10, 20, 20)) -> bytes:
    mask = Image.new("RGBA", size, (0, 0, 0, 255))
    if hole:
        mask.paste((0, 0, 0, 0), hole)
    output = BytesIO()
    mask.save(output, format="PNG")
    return output.getvalue()


def _animation(frames=3) -> bytes:
    pictures = [Image.new("RGB", (32, 32), (80 * n, 0, 0)) for n in range(frames)]
    output = BytesIO()
    pictures[0].save(output, format="GIF", save_all=True, append_images=pictures[1:], duration=120)
    return output.getvalue()


SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 8 8"><rect width="8" height="8"/></svg>'


def test_partial_edit_sends_the_source_first_with_its_mask(monkeypatch, tmp_path: Path) -> None:
    seen = _stub(monkeypatch, tmp_path, lambda request: [_picture()])
    client = TestClient(create_app())
    source = client.post("/images/generate", data={"prompt": "a wolf"}).json()["images"][0]["filename"]

    def edit(mask: bytes | None, **form):
        files = _uploads(1) + ([("mask", ("mask.png", mask, "image/png"))] if mask else [])
        return client.post("/images/generate", data={"prompt": "brown fur", "edit_of": source, **form}, files=files)

    done = edit(_mask())
    assert done.status_code == 200
    request = seen[-1]
    assert request.image_paths[0].read_bytes() == (tmp_path / source).read_bytes()
    assert len(request.image_paths) == 2 and request.size == "64x48"
    alpha = Image.open(request.mask_path).getchannel("A")
    assert alpha.getpixel((15, 15)) == 0 and alpha.getpixel((40, 40)) == 255  # transparent = redraw
    assert done.json()["run"]["edited_from"] == source

    calls = len(seen)
    for refused, reason in [
        (edit(None), "先涂出"),
        (edit(_mask(hole=None)), "先涂出"),
        (edit(_mask(size=(32, 32))), "尺寸不一致"),
        (edit(b"not a png"), "重新涂"),
        (edit(_mask(), prompt=" "), "先写"),
        (edit(_mask(), output="gif", model="gpt-image-2.6-flare", frame_count="4"), "不能和局部修改"),
    ]:
        assert refused.status_code == 400 and reason in refused.json()["detail"]
    assert edit(_mask(), edit_of="gone.png").status_code == 404
    assert len(seen) == calls  # nothing refused here was sent, or paid for


def test_animation_settings_reach_the_provider_and_frames_can_be_read(monkeypatch, tmp_path: Path) -> None:
    seen = _stub(monkeypatch, tmp_path, lambda _request: [_animation()])
    client = TestClient(create_app())
    form = {"prompt": "wave", "model": "gpt-image-2.6-flare", "output": "gif", "size": "768x576"}

    run = client.post("/images/generate", data={**form, "frame_count": "3", "frame_duration_ms": "120"}).json()["run"]

    assert (seen[0].output_format, seen[0].frame_count, seen[0].frame_duration_ms) == ("gif", 3, 120)
    assert run["output"] == "gif" and run["images"][0].endswith(".gif")
    name = run["images"][0]
    assert client.get(f"/images/generated/{name}").headers["content-type"] == "image/gif"
    assert client.get(f"/images/frames/{name}").json() == {"durations": [120, 120, 120]}
    second = Image.open(BytesIO(client.get(f"/images/frames/{name}/1").content)).convert("RGB")
    assert abs(second.getpixel((5, 5))[0] - 80) < 8
    assert client.get(f"/images/frames/{name}/3").status_code == 404
    assert client.get("/images/frames/missing.gif").status_code == 404

    for change in (
        {"model": "gpt-image-2.5-flare"},
        {"size": "2048x1152"},
        {"quality": "max"},
        {"frame_count": "17"},
        {"frame_duration_ms": "10"},
        {"count": "2"},
    ):
        assert client.post("/images/generate", data={**form, **change}).status_code == 400
    assert len(seen) == 1


def test_svg_is_served_so_that_it_cannot_run_anything(monkeypatch, tmp_path: Path) -> None:
    seen = _stub(monkeypatch, tmp_path, lambda _request: [SVG])
    client = TestClient(create_app())
    form = {"prompt": "icon", "output": "svg"}

    run = client.post("/images/generate", data={**form, "model": "gpt-image-2.6-sunburst"}).json()["run"]
    response = client.get(f"/images/generated/{run['images'][0]}")

    assert seen[0].output_format == "svg" and run["output"] == "svg"
    assert response.content == SVG and response.headers["content-type"].startswith("image/svg+xml")
    assert "sandbox" in response.headers["content-security-policy"]
    assert client.post("/images/generate", data={**form, "model": "gpt-image-2"}).status_code == 400


def test_a_gateway_that_ignores_the_format_is_recorded_as_what_it_sent(monkeypatch, tmp_path: Path) -> None:
    _stub(monkeypatch, tmp_path, lambda _request: [_picture()])
    form = {"prompt": "wave", "model": "gpt-image-2.6-flare", "output": "gif", "size": "640x640"}

    run = TestClient(create_app()).post("/images/generate", data=form).json()["run"]

    assert run["output"] == "png" and run["images"][0].endswith(".png")


def test_page_shrinks_large_photos_instead_of_refusing_them(monkeypatch, tmp_path) -> None:
    _configure_env(monkeypatch, tmp_path)

    html = TestClient(create_app()).get("/images/generate/view").text

    assert "file = await shrink(file);" in html
    assert "await refs.ready();" in html  # a click right after adding photos waits for them
