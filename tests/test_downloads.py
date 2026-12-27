"""Downloads: readable names, and a folder of the person's choice."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from taletoon.api.main import create_app
from taletoon.config import Settings
from taletoon.downloads import folder_for, folder_problem, safe_file_name
from taletoon.image_generation.client import ImageGenerationError, resolve_api_key
from taletoon.image_generation.naming import picture_name, short_prompt
from taletoon.image_generation.schemas import GenerationRun

PNG = b"\x89PNG\r\n\x1a\nfake"


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        ("根据参考图中的小狗，生成一张写实摄影风格的三视图。所有参考图都是同一只小狗。", "根据参考图中的小狗"),
        ("小狗三视图", "小狗三视图"),
        ("好，画一只在很大很大的海边奔跑的棕色卷毛小狗和它的主人", "好，画一只在很大很大的海边奔跑的棕色卷毛小狗和它"),
        ("## 1. 海边小狗\n背景为白色", "海边小狗 背景为白色"),
        (
            "A little pig in blue overalls stands in front of a straw house at dusk",
            "A little pig in blue overalls stands in front",
        ),
        ("", ""),
    ],
)
def test_the_name_starts_with_the_first_words_of_the_prompt(prompt: str, expected: str) -> None:
    assert short_prompt(prompt) == expected


def test_picture_names_say_what_which_model_and_when() -> None:
    made = datetime(2026, 12, 28, 11, 6, tzinfo=UTC)
    run = GenerationRun(
        run_id="r", batch_id="b", created_at=made, prompt="小狗/三视图?", model="gpt-image-2.6-sunburst", size="1024x1024",
        images=["a.png", "b.png"],
    )  # fmt: skip
    local = made.astimezone().strftime("%Y%m%d-%H%M")
    assert picture_name(run, "b.png") == f"小狗_三视图 - 2.6-sunburst - {local} - 2.png"
    assert picture_name(run.model_copy(update={"images": ["a.gif"], "prompt": ""}), "a.gif") == (
        f"图片 - 2.6-sunburst - {local}.gif"
    )


def test_unsafe_and_very_long_names_are_made_safe() -> None:
    assert safe_file_name("../a:b\n.png") == "_a_b_.png"
    long = safe_file_name("狗" * 300 + ".png")
    assert long.endswith("狗.png") and len(long.encode()) < 200
    assert safe_file_name("...") == "file"


def _client(monkeypatch, tmp_path: Path) -> tuple[TestClient, str]:
    monkeypatch.setattr("taletoon.api.image_generation_routes.OUTPUT_DIR", tmp_path / "work")
    monkeypatch.setattr("taletoon.api.image_generation_routes.generate_image_bytes", lambda _request: [PNG])
    client = TestClient(create_app())
    name = client.post("/images/generate", data={"prompt": "海边的小狗", "model": "gpt-image-2.6-flare"}).json()["run"][
        "images"
    ][0]
    return client, name


def test_pictures_are_saved_to_the_chosen_folder(monkeypatch, tmp_path: Path) -> None:
    client, name = _client(monkeypatch, tmp_path)
    url = f"/images/generated/{name}"

    refused = client.post(url)
    assert refused.status_code == 409 and "IMAGE_DOWNLOAD_DIR" in refused.json()["detail"]
    assert '"image": false' in client.get("/images/generate/view").text

    monkeypatch.setenv("IMAGE_DOWNLOAD_DIR", str(tmp_path / "chosen"))
    saved = client.post(url).json()
    assert saved["name"].startswith("海边的小狗 - 2.6-flare - ")
    assert (Path(saved["folder"]) / saved["name"]).read_bytes() == PNG
    assert '"image": true' in client.get("/images/generate/view").text

    blocker = tmp_path / "a-file"
    blocker.write_text("x")
    monkeypatch.setenv("IMAGE_DOWNLOAD_DIR", str(blocker / "inside"))
    assert client.post(url).status_code == 409
    assert "a-file" in (folder_problem("image") or "")


def test_the_browser_download_uses_the_readable_name_too(monkeypatch, tmp_path: Path) -> None:
    from urllib.parse import unquote

    client, name = _client(monkeypatch, tmp_path)
    header = unquote(client.get(f"/images/generated/{name}?download=1").headers["content-disposition"])
    assert header.startswith("attachment") and "海边的小狗 - 2.6-flare" in header
    assert client.get(f"/images/generated/{name}").headers["content-disposition"].startswith("inline")


def test_editing_env_works_without_a_restart_after_the_key_was_read(monkeypatch, tmp_path: Path) -> None:
    """Reading the key used to copy all of .env into the environment, which then hid later edits."""
    for variable in ("IMAGE_API_KEY", "OPENAI_API_KEY", "IMAGE_MODEL", "IMAGE_DOWNLOAD_DIR"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.chdir(tmp_path)
    env = tmp_path / ".env"
    env.write_text("IMAGE_API_KEY=first\nIMAGE_MODEL=gpt-image-2\n")
    assert resolve_api_key() == "first" and Settings().image_model == "gpt-image-2"

    env.write_text("IMAGE_API_KEY=second\nIMAGE_MODEL=gpt-image-2.6-flare\nIMAGE_DOWNLOAD_DIR=~/My Pictures 图片\n")
    assert resolve_api_key() == "second" and Settings().image_model == "gpt-image-2.6-flare"
    assert folder_for("image") == (Path.home() / "My Pictures 图片").resolve()

    env.write_text("")
    with pytest.raises(ImageGenerationError):
        resolve_api_key()


def test_messages_are_outside_the_closed_task_drawer() -> None:
    """The toast sat inside the drawer, so nobody saw a message while the drawer was closed."""
    html = TestClient(create_app()).get("/images/generate/view").text
    drawer = html[
        html.index('<aside class="task-drawer"') : html.index("</aside>", html.index('<aside class="task-drawer"'))
    ]
    assert "data-toast" not in drawer
    assert html.count("<div data-toast") == 1
