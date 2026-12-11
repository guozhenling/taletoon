"""童话漫画 v2 版本化 Prompt 构造。

所有 Prompt 使用严格 JSON schema 输出和 ``age_range`` 约束。Prompt 文本本身只用于真实
LLM 调用；测试通过注入 ``chat_json_fn`` 替身，断言真实 provider 调用次数为零。
"""

from __future__ import annotations

import json
from typing import Any

ADAPTATION_PROMPT_VERSION = "fairy_tale_v3_adaptation_v2"
EPISODE_PROMPT_VERSION = "fairy_tale_v3_episode_v1"
STORYBOARD_PROMPT_VERSION = "fairy_tale_v3_storyboard_v2"
QUALITY_REVIEW_PROMPT_VERSION = "fairy_tale_v3_quality_review_v1"

_PROMPT_SUMMARY_LIMIT = 560
_PROMPT_PAYLOAD_LIMIT = 60_000


def _excerpt_summary(value: Any) -> str:
    """Keep long source context bounded without changing persisted story data."""
    summary = str(value or "")
    if len(summary) <= _PROMPT_SUMMARY_LIMIT:
        return summary
    half = _PROMPT_SUMMARY_LIMIT // 2
    return f"{summary[:half]}\n[请求摘要已压缩，中间原文保留在已审核故事库中]\n{summary[-half:]}"


def _compact_story_items(items: Any) -> tuple[list[dict[str, Any]], bool]:
    compacted: list[dict[str, Any]] = []
    changed = False
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            compacted.append(item)
            continue
        copied = dict(item)
        original = str(copied.get("summary") or "")
        copied["summary"] = _excerpt_summary(original)
        changed = changed or copied["summary"] != original
        compacted.append(copied)
    return compacted, changed


def _compact_source_payload(source_payload: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    payload = dict(source_payload)
    beats, changed = _compact_story_items(payload.get("beats"))
    payload["beats"] = beats
    return payload, changed


def build_adaptation_prompt(
    source_payload: dict[str, Any],
    *,
    age_range: str,
    narration_language: str,
    pacing_preference: str,
    adaptation_strength: str = "source_faithful",
) -> list[dict[str, str]]:
    system = (
        "你是童话适龄改编专家。基于已审核来源的原文提取剧情单元，输出完整适龄改编故事。"
        "必须覆盖来源全部不可省略节点，保留因果链、角色动机、选择与后果，不得删除、颠倒或把结局改写成另一种关系。"
        "story_map 中每一项的 beat_id 必须逐字复制输入 beats 的 beat_id；绝不能改写为 beat_01 等新编号。"
        "character_bible 和 character_lifecycle_ledger 的 character_id 必须逐字使用输入 characters 的 character_id；"
        "不得创建、翻译、编号或重命名角色 ID。"
        "输出完整故事摘要、来源节点改写和角色设定。事实账本、叙事桥接、场景节点和角色生命周期由系统基于已审核来源确定性补齐，模型不得重复输出这些大数组。仅输出严格 JSON，不输出额外说明。"
    )
    prompt_source, source_compacted = _compact_source_payload(source_payload)
    source_compaction_notice = (
        "请求摘要已压缩；必须保留全部 beat_id 和顺序，不能把缺失的中间原文当作不存在。\n" if source_compacted else ""
    )
    user = (
        f"来源: {prompt_source}\n"
        f"age_range: {age_range}\n"
        f"narration_language: {narration_language}\n"
        f"pacing_preference: {pacing_preference}\n"
        f"adaptation_strength: {adaptation_strength}\n"
        "adaptation_strength 只能影响适龄措辞和叙述紧凑度，不能删除、改写或颠倒来源剧情节点。\n"
        + source_compaction_notice
        + '输出 JSON schema: {"full_synopsis": str, "story_map": [{"beat_id": str, "summary": str, "order": int}], '
        '"character_bible": [{"character_id": str, "name": str, "goal": str, "role": str, '
        '"appearance": {"kind": "person|creature|object", "age": str, "build": str, "face_and_hair": str, '
        '"outfit": str, "palette": [str], "signature_props": [str], "distinctive_features": str}}]}。'
        "story_map 必须覆盖全部来源节点；每个 summary 只写 1-2 句、最多 120 字，不能省略节点。"
        "appearance 是该角色贯穿全片的唯一标准外貌，供角色设定图和每一页漫画共用：用简洁具体、可直接画出的英文描述，"
        "符合故事的时代与地域、适合儿童观看；palette 给 3-4 个主色，signature_props 最多 2 件；"
        "物品角色（如神灯、戒指）kind 为 object，只描述形状、材质和颜色；不要写镜头、动作或情绪。"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def build_episode_prompt(
    adaptation_payload: dict[str, Any], *, pacing_preference: str, episode_strategy: str = "single_story"
) -> list[dict[str, str]]:
    serial_mode = episode_strategy == "serial" or pacing_preference == "serial"
    system = (
        "你是分集规划专家。"
        + ("将完整故事按剧情自然边界拆为多集。" if serial_mode else "将完整故事规划为一集完整内容，不得拆成多集。")
        + "分集不能在同一动作、对白或因果链中间截断；ending_type 只能是 cliffhanger、phase_resolution、final_resolution；最终集必须为 final_resolution。"
        + "仅输出严格 JSON。"
    )
    prompt_story = dict(adaptation_payload)
    story_map, story_map_compacted = _compact_story_items(prompt_story.get("story_map"))
    prompt_story["story_map"] = story_map
    story_map_compaction_notice = (
        "请求摘要已压缩；必须保留全部 story_map beat_id 和顺序。\n" if story_map_compacted else ""
    )
    user = (
        f"故事: {prompt_story}\n"
        f"pacing_preference: {pacing_preference}\n"
        f"episode_strategy: {episode_strategy}\n"
        + story_map_compaction_notice
        + '输出 JSON schema: {"episodes": [{"episode_no": int, "title": str, '
        '"start_story_beat_id": str, "end_story_beat_id": str, "summary": str, '
        '"opening_state": object, "closing_state": object, "ending_type": "cliffhanger|phase_resolution|final_resolution", '
        '"is_final_episode": bool}]}'
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def build_storyboard_prompt(batch_payload: dict[str, Any], *, age_range: str) -> list[dict[str, str]]:
    """Ask only for creative frame content; the system fills every ledger ID.

    The model receives the narrative units it must cover (with their IDs), the
    approved cast by name and the scene hints. It writes one frame per unit.
    Story beats, facts, bridges, character IDs, the image prompt and the voice
    are derived by ``storyboard_frames.complete_frames``.
    """
    system = (
        "你是儿童漫画分镜编剧。为输入的每个 narrative_units 写恰好一格分镜，按顺序输出，"
        "narrative_beat_id 逐字复制输入值（这是你唯一需要填写的 ID）。"
        "每格写清画面里正在发生的具体动作，以及这一格的前因和结果；相邻两格必须推进新的动作、情绪、空间或后果，"
        "不能重复上一格的旁白，也不能只加 First、Then、After that 之类的连接词。"
        "characters 只写本格画面中出现的角色，使用 cast 中的名字；cast 之外的路人写进 visual_action 即可，不要编造新的具名角色。"
        "如果输入有 previous_batch_state，第一格从该状态继续，不得重置角色、地点、道具或事件进度。"
        "如果输入有 repair_request，只为其中 missing_narrative_beat_ids 写分镜。"
        "narration、subtitle_text 和对白使用自然英文，单词之间有正常空格；内容符合 age_range 的适龄要求。横屏 16:9 构图。"
        "仅输出严格 JSON，不输出说明。"
    )
    user = (
        "输入:\n"
        + json.dumps(batch_payload, ensure_ascii=False, indent=1, default=str)
        + f"\nage_range: {age_range}\n"
        + 'JSON schema: {"frames": [{"narrative_beat_id": str, "characters": [str], "location": str, '
        '"props": [str], "visual_action": str, "camera_direction": str, "emotional_state": str, '
        '"narration": str, "dialogue_segments": [{"speaker": str, "text": str}], "subtitle_text": str, '
        '"causal_link": {"cause": str, "effect": str}, "next_state": {"location": str, "situation": str}}]}'
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def build_quality_review_prompt(plan_payload: dict[str, Any]) -> list[dict[str, str]]:
    system = (
        "你是剧本质量复核员。检查来源节点覆盖、节点顺序、角色状态连续性、分集边界、"
        "最终收束、可视动作和适龄性。仅输出严格 JSON。"
    )
    user = (
        f"计划: {plan_payload}\n"
        '输出 JSON schema: {"blocked": bool, "issues": [{"code": str, "message": str, '
        '"episode_no": int|null, "frame_no": int|null, "beat_id": str|null}]}'
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


__all__ = [
    "ADAPTATION_PROMPT_VERSION",
    "EPISODE_PROMPT_VERSION",
    "QUALITY_REVIEW_PROMPT_VERSION",
    "STORYBOARD_PROMPT_VERSION",
    "build_adaptation_prompt",
    "build_episode_prompt",
    "build_quality_review_prompt",
    "build_storyboard_prompt",
]
