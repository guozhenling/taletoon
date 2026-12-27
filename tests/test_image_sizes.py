"""Every size the app requests must be one the chosen image model accepts."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request

import pytest

from taletoon.config import Settings
from taletoon.image_generation import client as image_client
from taletoon.image_generation.client import build_provider_request, generate_image_bytes
from taletoon.image_generation.schemas import ImageGenerationInput
from taletoon.image_generation.sizes import GIF_SIZES, _accepted, provider_size, supports_gif_and_svg
from taletoon.model_settings.service import image_model_options
from taletoon.picturebook.fairy_tale_cover_service import _render_with_copy
from taletoon.workbench.issue_catalog import explain_failure

MODELS = image_model_options(Settings(image_model="gpt-image-2"))
# Pages, both covers, and what the image tool offers.
SIZES = ["1920x1080", "1080x1920", "1600x900", "1024x1024", "2048x1152", "1152x2048", "1792x1024", "1024x1792"]


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize("size", SIZES)
def test_offered_models_get_an_accepted_size_of_the_same_shape(model: str, size: str) -> None:
    width, height = map(int, size.split("x"))
    sent_width, sent_height = map(int, provider_size(size, model).split("x"))
    assert _accepted(sent_width, sent_height)
    assert sent_width * height == sent_height * width
    assert sent_width >= width


def test_known_conversions() -> None:
    assert provider_size("1920x1080", "gpt-image-2.6-flare") == "2048x1152"
    assert provider_size("1080x1920", "openai/gpt-image-2.6-sunburst") == "1152x2048"
    assert provider_size("1536x864", "gpt-image-2.6-flare") == "1536x864"  # already accepted
    assert provider_size("7680x4320", "gpt-image-2") == "3840x2160"  # too large
    assert provider_size("320x180", "gpt-image-2") == "1280x720"  # too small


@pytest.mark.parametrize("size", ["auto", "4000x1000", "0x0", "1921x1080"])
def test_sizes_with_no_sensible_replacement_are_left_alone(size: str) -> None:
    assert provider_size(size, "gpt-image-2") == size


@pytest.mark.parametrize("model", ["gpt-image-1", "gemini-image", "dall-e-3"])
def test_other_models_are_left_alone(model: str) -> None:
    assert provider_size("1920x1080", model) == "1920x1080"


def test_both_endpoints_send_the_accepted_size(tmp_path) -> None:
    reference = tmp_path / "sheet.png"
    reference.write_bytes(b"png")
    common = {"prompt": "a pig", "size": "1920x1080", "model": "gpt-image-2.6-sunburst"}
    text = build_provider_request(ImageGenerationInput(mode="text", **common), "k")
    edit = build_provider_request(ImageGenerationInput(mode="image_text", image_path=reference, **common), "k")
    assert json.loads(text.data)["size"] == "2048x1152"
    assert b'name="size"\r\n\r\n2048x1152\r\n' in edit.data


def test_a_cover_drawn_at_the_accepted_size_keeps_its_delivery_size() -> None:
    from PIL import Image

    raw = io.BytesIO()
    Image.new("RGB", (1152, 2048), "#336699").save(raw, format="PNG")
    rendered = _render_with_copy(raw.getvalue(), size=(1080, 1920), image_format="PNG")
    with Image.open(io.BytesIO(rendered)) as image:
        assert image.size == (1080, 1920)


def test_response_format_is_dropped_once_an_endpoint_refuses_it(monkeypatch) -> None:
    monkeypatch.setattr(image_client, "resolve_api_key", lambda: "k")
    monkeypatch.setattr(image_client, "_WITHOUT_RESPONSE_FORMAT", set())
    bodies: list[dict] = []

    def fake_urlopen(request, timeout=None):  # noqa: ANN001, ANN202
        bodies.append(json.loads(request.data))
        if "response_format" in bodies[-1]:
            error = b'{"error": {"message": "Unknown parameter: \'response_format\'."}}'
            raise urllib.error.HTTPError(request.full_url, 400, "bad", {}, io.BytesIO(error))
        return io.BytesIO(b'{"data": [{"b64_json": "aGk="}]}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    request = ImageGenerationInput(mode="text", prompt="x", base_url="https://gw.example", model="gpt-image-2.6-flare")
    assert generate_image_bytes(request) == [b"hi"]
    assert generate_image_bytes(request) == [b"hi"]
    assert ["response_format" in body for body in bodies] == [True, False, False]


def test_a_refused_size_is_explained() -> None:
    message = "HTTP 400 from image API: Invalid size '1920x1080': must be divisible by 16.[[image:request]]"
    assert explain_failure(message).code == "image_size_rejected"


def test_parallel_requests_all_recover_when_response_format_is_refused(monkeypatch) -> None:
    from concurrent.futures import ThreadPoolExecutor
    import threading

    monkeypatch.setattr(image_client, "resolve_api_key", lambda: "k")
    monkeypatch.setattr(image_client, "_WITHOUT_RESPONSE_FORMAT", set())
    all_sent = threading.Barrier(3, timeout=10)

    def fake_urlopen(request, timeout=None):  # noqa: ANN001, ANN202
        if "response_format" in json.loads(request.data):
            all_sent.wait()  # every page has sent it before any is refused
            raise urllib.error.HTTPError(request.full_url, 400, "bad", {}, io.BytesIO(b"unknown response_format"))
        return io.BytesIO(b'{"data": [{"b64_json": "aGk="}]}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    request = ImageGenerationInput(mode="text", prompt="x", base_url="https://gw.example", model="gpt-image-2.6-flare")
    with ThreadPoolExecutor(3) as pool:
        assert list(pool.map(lambda _n: generate_image_bytes(request), range(3))) == [[b"hi"]] * 3


def test_several_references_switch_to_the_array_field_when_refused(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(image_client, "resolve_api_key", lambda: "k")
    monkeypatch.setattr(image_client, "_IMAGE_ARRAY_FIELD", set())
    sheets = [tmp_path / "a.png", tmp_path / "b.png"]
    for sheet in sheets:
        sheet.write_bytes(b"png")
    fields: list[tuple[int, int]] = []

    def fake_urlopen(request, timeout=None):  # noqa: ANN001, ANN202
        fields.append((request.data.count(b'name="image"'), request.data.count(b'name="image[]"')))
        if fields[-1][0] > 1:
            error = b'{"error": {"message": "Duplicate parameter: \'image\'. Use the array syntax \'image[]\'."}}'
            raise urllib.error.HTTPError(request.full_url, 400, "bad", {}, io.BytesIO(error))
        return io.BytesIO(b'{"data": [{"b64_json": "aGk="}]}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    common = {"mode": "image_text", "prompt": "x", "base_url": "https://gw.example", "model": "gpt-image-2.6-flare"}
    assert generate_image_bytes(ImageGenerationInput(image_paths=sheets, **common)) == [b"hi"]
    assert generate_image_bytes(ImageGenerationInput(image_paths=sheets, **common)) == [b"hi"]
    assert generate_image_bytes(ImageGenerationInput(image_paths=sheets[:1], **common)) == [b"hi"]
    assert fields == [(2, 0), (0, 2), (0, 2), (1, 0)]


@pytest.mark.parametrize("size", GIF_SIZES)
@pytest.mark.parametrize("grid", [(2, 1), (1, 2), (2, 2), (4, 1 + 1), (2, 4), (3, 3), (4, 3), (4, 4)])
def test_every_offered_animation_size_fits_the_sheet(size: str, grid: tuple[int, int]) -> None:
    width, height = map(int, size.split("x"))
    assert _accepted(width * grid[0], height * grid[1])


def test_gif_and_svg_need_gpt_image_2_6() -> None:
    assert [supports_gif_and_svg(f"gpt-image-{version}") for version in ("2", "2.5-flare", "2.6-flare", "3")] == [
        False,
        False,
        True,
        True,
    ]
    assert not supports_gif_and_svg("dall-e-3")


def test_animation_and_mask_requests(tmp_path) -> None:
    animation = ImageGenerationInput(
        mode="text", prompt="x", model="gpt-image-2.6-flare", size="640x640", output_format="gif", frame_count=4
    )
    sent = json.loads(build_provider_request(animation, "k").data)
    assert (sent["size"], sent["output_format"], sent["frame_count"]) == ("640x640", "gif", 4)  # size not converted

    source, mask = tmp_path / "source.png", tmp_path / "mask.png"
    source.write_bytes(b"png")
    mask.write_bytes(b"mask")
    edit = ImageGenerationInput(mode="image_text", prompt="x", image_paths=[source], mask_path=mask)
    body = build_provider_request(edit, "k").data
    assert body.index(b'name="image"') < body.index(b'name="mask"; filename="mask.png"')
