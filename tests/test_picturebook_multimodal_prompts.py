from taletoon.picturebook.multimodal_prompt_templates import PROMPT_TEMPLATE_VERSION, build_multimodal_prompt
from taletoon.picturebook.multimodal_story_pipeline import run_multimodal_step


def test_prompt_is_structured_and_age_aware():
    prompt = build_multimodal_prompt("page_prompt_generation", {"age_range": "3-5", "page": 1})
    assert prompt["template_version"] == PROMPT_TEMPLATE_VERSION
    assert "age_range" in prompt["messages"][1]["content"]
    assert "JSON schema" in prompt["messages"][1]["content"]


def test_pipeline_uses_injected_model_without_network():
    result = run_multimodal_step(
        "story_quality_review",
        {"age_range": "5-7"},
        chat_json_fn=lambda _: {"summary": "ok", "result": {"pass": True}, "issues": []},
    )
    assert result["result"]["pass"] is True
