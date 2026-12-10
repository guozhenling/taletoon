from taletoon.picturebook.fairy_tale_prompts import build_adaptation_prompt, build_episode_prompt


def _user_message(messages: list[dict[str, str]]) -> str:
    return next(message["content"] for message in messages if message["role"] == "user")


def test_adaptation_prompt_compacts_large_source_beats_without_losing_ids() -> None:
    beats = [
        {"beat_id": f"source_{index:03d}", "summary": "开头 " + ("剧情细节 " * 300) + "结尾", "order": index}
        for index in range(1, 102)
    ]
    payload = {"source_id": "long-story", "beats": beats, "characters": []}

    prompt = build_adaptation_prompt(
        payload,
        age_range="13-17",
        narration_language="en",
        pacing_preference="auto",
    )
    content = _user_message(prompt)

    assert len(content) < 80_000
    assert "'beat_id': 'source_001'" in content
    assert "'beat_id': 'source_101'" in content
    assert "请求摘要已压缩" in content
    assert len(payload["beats"][0]["summary"]) > 1000


def test_small_story_prompt_keeps_source_summary_verbatim() -> None:
    summary = "小女孩带着篮子穿过森林去看望外婆。"
    prompt = build_adaptation_prompt(
        {"source_id": "short-story", "beats": [{"beat_id": "b1", "summary": summary, "order": 1}], "characters": []},
        age_range="3-5",
        narration_language="en",
        pacing_preference="auto",
    )

    assert summary in _user_message(prompt)
    assert "请求摘要已压缩" not in _user_message(prompt)


def test_episode_prompt_compacts_long_story_map() -> None:
    story_map = [{"beat_id": f"b{index}", "summary": "细节 " * 500, "order": index} for index in range(1, 50)]

    prompt = build_episode_prompt(
        {"story_map": story_map},
        pacing_preference="auto",
    )

    content = _user_message(prompt)
    assert len(content) < 80_000
    assert "'beat_id': 'b49'" in content
    assert "请求摘要已压缩" in content
