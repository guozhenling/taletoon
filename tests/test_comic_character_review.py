from types import SimpleNamespace

from PIL import Image
import pytest

from taletoon.multimodal.adapters import MimoMultimodalClient
from taletoon.multimodal.schemas import MultimodalContentInput
from taletoon.picturebook.comic_character_review import CharacterReviewError, verify_page_character_identity


def _image(path) -> None:
    Image.new("RGB", (32, 18), "white").save(path, format="PNG")


def test_character_review_returns_panel_evidence_when_every_role_matches(tmp_path) -> None:
    page = tmp_path / "page.png"
    reference = tmp_path / "red-cap.png"
    _image(page)
    _image(reference)
    reviewer = SimpleNamespace(
        analyze_content=lambda _inputs: SimpleNamespace(
            creative_patterns={
                "character_review": {
                    "passed": True,
                    "panels": [
                        {
                            "panel_no": 1,
                            "identity_match": True,
                            "reference_adherence": True,
                            "missing_character_ids": [],
                            "wrong_character_ids": [],
                        }
                    ],
                }
            }
        )
    )

    result = verify_page_character_identity(
        image_path=str(page),
        panel_contracts=[{"panel_no": 1, "required_character_ids": ["red_cap"]}],
        references=[{"character_id": "red_cap", "form": "default", "path": str(reference)}],
        reviewer=reviewer,
    )

    assert result["status"] == "passed"


def test_character_review_blocks_wrong_character(tmp_path) -> None:
    page = tmp_path / "page.png"
    reference = tmp_path / "red-cap.png"
    _image(page)
    _image(reference)
    reviewer = SimpleNamespace(
        analyze_content=lambda _inputs: SimpleNamespace(
            creative_patterns={
                "character_review": {
                    "passed": False,
                    "panels": [
                        {
                            "panel_no": 1,
                            "identity_match": False,
                            "reference_adherence": False,
                            "missing_character_ids": ["red_cap"],
                            "wrong_character_ids": ["wolf"],
                        }
                    ],
                }
            }
        )
    )

    with pytest.raises(CharacterReviewError, match="未通过"):
        verify_page_character_identity(
            image_path=str(page),
            panel_contracts=[{"panel_no": 1, "required_character_ids": ["red_cap"]}],
            references=[{"character_id": "red_cap", "form": "default", "path": str(reference)}],
            reviewer=reviewer,
        )


def test_character_review_allows_source_approved_transient_without_reference(tmp_path) -> None:
    page = tmp_path / "page.png"
    _image(page)
    reviewer = SimpleNamespace(
        analyze_content=lambda _inputs: SimpleNamespace(
            creative_patterns={
                "character_review": {
                    "passed": True,
                    "panels": [
                        {
                            "panel_no": 1,
                            "identity_match": False,
                            "reference_adherence": False,
                            "missing_character_ids": [],
                            "wrong_character_ids": [],
                        }
                    ],
                },
            }
        )
    )

    result = verify_page_character_identity(
        image_path=str(page),
        panel_contracts=[
            {
                "panel_no": 1,
                "required_character_ids": ["red_cap", "mother"],
                "reference_character_ids": ["red_cap"],
            }
        ],
        references=[],
        reviewer=reviewer,
    )

    assert result["status"] == "passed"


def test_character_review_prompt_describes_the_composite_contact_sheet() -> None:
    client = MimoMultimodalClient(base_url="https://example.invalid", api_key="test", model="test")

    prompt = client._analysis_prompt(
        MultimodalContentInput(
            platform="fairy_tale_comic",
            creator_id="production",
            content_id="page",
            title="角色一致性审核",
            description="FAIRY_TALE_CHARACTER_REVIEW_V1:{}",
            modalities=["image"],
        )
    )

    assert "最上方" in prompt
    assert "下方" in prompt


def _quad_page(path) -> None:
    image = Image.new("RGB", (1920, 1080), "white")
    for index, colour in enumerate(["red", "green", "blue", "yellow"]):
        x, y = (index % 2) * 960, (index // 2) * 540
        image.paste(Image.new("RGB", (960, 540), colour), (x, y))
    image.save(path, format="PNG")


def _v2(panel_no, characters, wrong=()):
    return SimpleNamespace(
        creative_patterns={
            "character_review": {"panel_no": panel_no, "characters": characters, "wrong_character_ids": list(wrong)}
        }
    )


def test_each_quad_panel_is_reviewed_alone_with_its_labelled_references(tmp_path) -> None:
    import base64
    from io import BytesIO

    page, ref = tmp_path / "page.png", tmp_path / "c3.png"
    _quad_page(page)
    Image.new("RGB", (1600, 900), "white").save(ref)
    seen = []

    def analyze(inputs):
        seen.append(inputs)
        panel_no = len(seen)
        return _v2(panel_no, [{"character_id": "c3", "present": True, "identity_issues": [], "minor_differences": []}])

    contracts = [{"panel_no": n, "required_character_ids": ["c3"]} for n in (1, 2, 3, 4)]
    result = verify_page_character_identity(
        image_path=str(page),
        panel_contracts=contracts,
        references=[{"character_id": "c3", "form": "default", "path": str(ref), "design": {"name": "Wife"}}],
        reviewer=SimpleNamespace(analyze_content=analyze),
        layout="landscape_quad_v2",
    )
    assert result["status"] == "passed" and len(seen) == 4
    sheet = Image.open(BytesIO(base64.b64decode(seen[3].cover_url.split(",", 1)[1])))
    assert sheet.getpixel((10, 10))[2] < 120 and sheet.getpixel((10, 10))[0] > 200  # panel 4 (yellow) on top
    assert sheet.width == 960  # the panel at full resolution, not shrunk with the page
    assert seen[0].description.startswith("FAIRY_TALE_PANEL_REVIEW_V2:") and '"c3"' in seen[0].description


def test_minor_differences_pass_with_warnings_and_identity_issues_fail(tmp_path) -> None:
    from taletoon.picturebook.comic_character_review import CharacterReviewRejected

    page, ref = tmp_path / "page.png", tmp_path / "c3.png"
    _quad_page(page)
    Image.new("RGB", (400, 300), "white").save(ref)
    references = [{"character_id": "c3", "form": "default", "path": str(ref)}]
    contracts = [{"panel_no": n, "required_character_ids": ["c3"]} for n in (1, 2, 3, 4)]
    minor = {"character_id": "c3", "present": True, "identity_issues": [], "minor_differences": ["头纱垂得更贴近头部"]}

    result = verify_page_character_identity(
        image_path=str(page),
        panel_contracts=contracts,
        references=references,
        layout="landscape_quad_v2",
        reviewer=SimpleNamespace(analyze_content=lambda inputs: _v2(1, [minor])),
    )
    assert result["status"] == "passed" and len(result["warnings"]) == 4 and "头纱" in result["warnings"][0]

    calls = {"n": 0}

    def one_bad_panel(inputs):
        calls["n"] += 1
        if calls["n"] == 4:
            return _v2(
                4,
                [
                    {
                        "character_id": "c3",
                        "present": True,
                        "identity_issues": ["裙子从蓝绿色变成红色"],
                        "minor_differences": [],
                    }
                ],
            )
        return _v2(calls["n"], [minor])

    with pytest.raises(CharacterReviewRejected) as raised:
        verify_page_character_identity(
            image_path=str(page),
            panel_contracts=contracts,
            references=references,
            layout="landscape_quad_v2",
            reviewer=SimpleNamespace(analyze_content=one_bad_panel),
        )
    assert [item["panel_no"] for item in raised.value.failed_panels] == [4]
    assert "裙子从蓝绿色变成红色" in raised.value.failed_panels[0]["reason"]


def test_missing_or_forbidden_characters_fail_a_panel(tmp_path) -> None:
    from taletoon.picturebook.comic_character_review import CharacterReviewRejected

    page, ref = tmp_path / "page.png", tmp_path / "a.png"
    _quad_page(page)
    Image.new("RGB", (400, 300), "white").save(ref)
    with pytest.raises(CharacterReviewRejected) as raised:
        verify_page_character_identity(
            image_path=str(page),
            panel_contracts=[{"panel_no": 1, "required_character_ids": ["a"], "forbidden_character_ids": ["wolf"]}],
            references=[{"character_id": "a", "form": "default", "path": str(ref)}],
            layout="landscape_single_v2",
            reviewer=SimpleNamespace(
                analyze_content=lambda inputs: _v2(1, [{"character_id": "a", "present": False}], wrong=["wolf"])
            ),
        )
    panel = raised.value.failed_panels[0]
    assert panel["missing_character_ids"] == ["a"] and panel["wrong_character_ids"] == ["wolf"]
