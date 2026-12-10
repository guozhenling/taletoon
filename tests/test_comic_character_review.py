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
