"""童话漫画 v2 版本化 Prompt 构造。

所有 Prompt 使用严格 JSON schema 输出和 ``age_range`` 约束。Prompt 文本本身只用于真实
LLM 调用；测试通过注入 ``chat_json_fn`` 替身，断言真实 provider 调用次数为零。
"""

from __future__ import annotations

from typing import Any

ADAPTATION_PROMPT_VERSION = "fairy_tale_v3_adaptation_v2"
EPISODE_PROMPT_VERSION = "fairy_tale_v3_episode_v1"
STORYBOARD_PROMPT_VERSION = "fairy_tale_v3_storyboard_v1"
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


def build_storyboard_prompt(episode_payload: dict[str, Any], *, age_range: str) -> list[dict[str, str]]:
    system = (
        "你是漫画分镜编剧。为单集产出一致分镜：旁白、角色对白、字幕、镜头和图片 Prompt。"
        "每个分镜必须对应一个剧情单元，写清前因、行动和后果；不得用一句概括多个关键行动。"
        "如果输入包含 storyboard_contract，必须满足 minimum_frame_count，并逐一覆盖 required_narrative_beat_ids。"
        "story_beat_id 必须逐字使用 storyboard_contract.allowed_story_beat_ids 中的值；"
        "narrative_beat_id 与 story_beat_id 的对应关系必须遵守 storyboard_contract.narrative_to_story_beat_id。"
        "如果输入包含 repair_request，只补充其中 missing_narrative_beat_ids，不要复制已有分镜或拆成多集。"
        "如果输入包含 previous_batch_state，第一格必须从该状态继续，不得重置角色、地点、道具或事件进度。"
        "相邻分镜必须推进新的动作、情绪、空间或后果；禁止只把同一句旁白加上 First、Then、After that 等连接词重复输出。"
        "每个分镜的 narration、subtitle_text 和 visual_action 必须使用正常英文空格，不得拼接单词。"
        "每个分镜必须有可视动作，旁白/对白与画面一致，符合 age_range 适龄规则。输出横屏 16:9 画面。"
        "每格必须标注 required_character_ids、forbidden_character_ids、named_actor_ids、background_extras、scene_role 和 continuity_anchors。"
        "每格必须标注非空的 source_fact_ids 和 narrative_bridge_ids，且只能引用输入账本中的 ID；每个桥接必须解释本格引用的至少一个事实。"
        "narrative_bridge_ids 只能逐字使用输入 narrative_bridges 的 bridge_id；不得使用 fact_id、source_fact_id、story_beat_id 或 narrative_beat_id。"
        "具名行动角色只能使用输入 approved_character_ids 或 approved_character_aliases 中已审核的角色 ID，且必须出现在 required_character_ids；"
        "旁白或对白中提到的每个具名角色都必须同时出现在 named_actor_ids、required_character_ids 和 characters_on_screen；不得在文本中引入未声明角色。"
        "approved_scene_beats 的 visible_characters 必须放入 required_character_ids，forbidden_characters 必须放入 forbidden_character_ids；"
        "background_extras 默认 none。禁止角色在 character_lifecycle_ledger 终结后回归。"
        "仅输出严格 JSON。"
    )
    user = (
        f"剧集: {episode_payload}\n"
        f"age_range: {age_range}\n"
        '输出 JSON schema: {"frames": [{"frame_no": int, "story_beat_id": str, "narrative_beat_id": str, "source_beat_ids": [str], '
        '"source_fact_ids": [str], "narrative_bridge_ids": [str], '
        '"characters_on_screen": [{"character_id": str, "name": str}], "location": str, "props": list, "visual_action": str, '
        '"required_character_ids": [str], "forbidden_character_ids": [str], "named_actor_ids": [str], '
        '"background_extras": str, "scene_role": str, "visible_characters": [str], "forbidden_characters": [str], "continuity_anchors": object, '
        '"emotional_state": str, "narration": str, "dialogue_segments": [{"speaker": str, "text": str}], '
        '"subtitle_text": str, "camera_direction": str, "image_prompt": {"prompt": str, "negative": str}, '
        '"tts_style": {"voice": str, "speed": float}, "previous_state": object, "next_state": object, "causal_link": object, "emotional_transition": object}]}'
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
