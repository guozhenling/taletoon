"""内置已审核童话来源目录。

只保存抽象剧情与独立改编规则，不复制现代译文或视觉表达。来源审核状态仅表达
系统内部审核结论，不构成法律意见；生产时不得引用未经审核的现代改编内容。
"""

from __future__ import annotations

from taletoon.picturebook.fairy_tale_models import (
    FairyTaleSource,
    SourceCharacter,
    SourceStoryBeat,
    StorySourceReviewStatus,
)


def _beat(beat_id: str, summary: str, *, order: int, required: bool = True) -> SourceStoryBeat:
    return SourceStoryBeat(beat_id=beat_id, summary=summary, required=required, order=order)


THREE_LITTLE_PIGS = FairyTaleSource(
    source_id="three_little_pigs",
    story_key="three_little_pigs",
    title_zh="三只小猪",
    title_en="The Three Little Pigs",
    source_family="格林童话改编",
    source_language="zh",
    source_edition="internal-v2",
    source_version="three_little_pigs-v3",
    aliases=["三只小猪", "three little pigs"],
    default_edition_label="系统审核的完整因果链版",
    source_attribution="系统内部审核来源",
    public_domain_review_status=StorySourceReviewStatus.REVIEWED,
    reviewed_at="2026-07-27",
    review_notes="保留三种建屋选择、图快的后果、狼的动机、砖屋验证与认知改变的完整因果链。",
    adaptation_policy="保留建屋、选择、受阻和共同成长的因果链；冲突只表现为追逐和选择，不表现伤害。",
    forbidden_reference_notes=["现代影视改编镜头", "现代插画角色形象", "现代译文配音"],
    active=True,
    source_beats=[
        _beat("leave_home", "三只小猪离开妈妈，各自寻找建家的地方。", order=1),
        _beat("straw_choice", "老大想快点结束，选稻草。", order=2),
        _beat("wood_choice", "老二想省力，选木头。", order=3),
        _beat("brick_choice", "老三愿意慢慢打地基、砌砖。", order=4),
        _beat("quick_houses_done", "草屋和木屋很快完成。", order=5),
        _beat("play_and_taunt", "老大和老二去玩，并取笑仍在劳动的老三。", order=6),
        _beat("brick_house_done", "老三完成坚固的砖屋。", order=7),
        _beat("wolf_motive", "暴风雨将至，狼想占据暖屋，发现草屋。", order=8),
        _beat("straw_house_falls", "狼吹倒草屋，老大逃往木屋。", order=9),
        _beat("wood_house_falls", "狼吹倒木屋，两只小猪逃向砖屋。", order=10),
        _beat("brick_house_holds", "狼无法吹倒砖屋，三只小猪安全。", order=11),
        _beat("change_and_build_together", "老大和老二理解认真做事的价值，和老三一起完善家园。", order=12),
        _beat("warm_ending", "三兄弟在安全的家前分享晚餐。", order=13),
    ],
    characters=[
        SourceCharacter(character_id="pig_1", name="Pip", role="builder", goal="想住得舒服。"),
        SourceCharacter(character_id="pig_2", name="Pep", role="builder", goal="想住得快。"),
        SourceCharacter(character_id="pig_3", name="Pippo", role="builder", goal="想住得安全。"),
        SourceCharacter(character_id="wolf", name="Wolf", role="visitor", goal="想占据温暖的房子。"),
    ],
    story_contract={
        "theme": "认真做事带来安全与成长",
        "conflict_motive": "暴风雨将至，狼想占据暖屋并试图把小猪赶出来。",
        "ending_response": "三兄弟理解慢工出细活，并一起完善安全的家。",
    },
    visual_policy={
        "allowed_locations": ["山谷", "草地", "林边", "建房空地", "砖屋外部", "砖屋安全内部"],
        "forbidden_locations": ["幼儿园", "教室", "卧室"],
        "forbidden_elements": ["黄色卫衣小男孩", "学习吉祥物", "玩偶"],
    },
)


ALADDIN = FairyTaleSource(
    source_id="aladdin_lamp",
    story_key="aladdin_lamp",
    title_zh="阿拉丁与神灯",
    title_en="Aladdin and the Wonderful Lamp",
    source_family="一千零一夜",
    source_language="zh",
    source_edition="internal-v2",
    aliases=["阿拉丁", "神灯", "aladdin", "aladdin and the wonderful lamp"],
    default_edition_label="系统审核的公版故事梗概版",
    source_attribution="系统内部审核的公版故事梗概",
    source_url="https://www.gutenberg.org/ebooks/34468",
    public_domain_review_status=StorySourceReviewStatus.REVIEWED,
    reviewed_at="2026-07-27",
    review_notes="只保留公版故事的抽象因果链，不使用现代译文、影视台词或角色造型。",
    adaptation_policy="保留发现、诱骗、受困、求助、归家、危机、机智化解与温暖结局；危险以适龄的紧张和求助表达。",
    forbidden_reference_notes=["现代电影角色造型", "现代译文文本", "商业插画画面"],
    source_beats=[
        _beat("ordinary_life", "阿拉丁和母亲过着朴素的生活。", order=1),
        _beat("stranger_offer", "陌生人以礼物诱导阿拉丁寻找一盏旧灯。", order=2),
        _beat("cave_discovery", "阿拉丁在洞中找到灯和戒指。", order=3),
        _beat("cave_trap", "陌生人想独占灯，把阿拉丁留在洞中。", order=4),
        _beat("ring_rescue", "阿拉丁借戒指的帮助回到母亲身边。", order=5),
        _beat("lamp_help", "灯的力量帮助一家人改善生活。", order=6),
        _beat("new_home", "阿拉丁用诚实和善意建立新生活。", order=7),
        _beat("lamp_stolen", "坏人偷走神灯，新的家园遇到危机。", order=8),
        _beat("clever_return", "阿拉丁用勇气和智慧找回神灯。", order=9),
        _beat("warm_ending", "家人和朋友在安全的家中庆祝团聚。", order=10),
    ],
    characters=[
        SourceCharacter(character_id="aladdin", name="Aladdin", role="hero", goal="保护家人与新生活。"),
        SourceCharacter(character_id="mother", name="Mother", role="family", goal="照顾阿拉丁。"),
        SourceCharacter(character_id="guide", name="Guide", role="helper", goal="在关键时刻给出安全帮助。"),
    ],
)


LITTLE_RED_CAP = FairyTaleSource(
    source_id="little_red_cap",
    story_key="little_red_cap",
    title_zh="小红帽",
    title_en="Little Red-Cap",
    source_family="格林童话",
    source_language="en",
    source_edition="gutenberg-2591-little-red-cap",
    source_version="little_red_cap-v1",
    aliases=["小红帽", "小红帽的故事", "little red cap", "little red riding hood"],
    default_edition_label="格林童话《小红帽》审核梗概版",
    source_url="https://www.gutenberg.org/ebooks/2591",
    source_attribution="Project Gutenberg《Grimms' Fairy Tales》#2591 的公版故事梗概",
    public_domain_review_status=StorySourceReviewStatus.REVIEWED,
    reviewed_at="2026-07-28",
    review_notes="保留嘱托、偏离、狼的欺骗、外婆遇险、猎人救援与反思；不复制现代译文或角色造型。",
    adaptation_policy="故事完整优先。保留狼以欺骗取得机会的因果，危险只以适龄的紧张、躲避与救援呈现。",
    forbidden_reference_notes=["现代影视角色造型", "现代译文文本", "商业插画画面"],
    source_beats=[
        _beat("mother_instruction", "母亲请小红帽给生病的外婆送食物，并叮嘱她走大路。", order=1),
        _beat("forest_journey", "小红帽带着篮子穿过森林，心里惦记外婆。", order=2),
        _beat("wolf_question", "狼在路上礼貌询问，套出外婆住处和小红帽的目的。", order=3),
        _beat("path_choice", "狼诱导小红帽去看花，小红帽偏离大路。", order=4),
        _beat("wolf_reaches_grandmother", "狼抢先到达外婆家，外婆遇到危险。", order=5),
        _beat("red_cap_arrives", "小红帽到达小屋，发现外婆的声音和样子不对劲。", order=6),
        _beat("recognition", "小红帽通过外婆异常的眼睛、耳朵和牙齿认出狼的伪装。", order=7),
        _beat("call_for_help", "小红帽保持距离并发出求助信号。", order=8),
        _beat("rescue", "附近的猎人赶来，安全地救出外婆和小红帽。", order=9),
        _beat("reflection", "小红帽与外婆团聚，明白遵守约定和遇险求助的重要。", order=10),
    ],
    characters=[
        SourceCharacter(character_id="red_cap", name="Little Red-Cap", role="hero", goal="把食物安全送给外婆。"),
        SourceCharacter(
            character_id="mother", name="Mother", role="family", goal="叮嘱小红帽安全送达食物。", is_recurring=False
        ),
        SourceCharacter(character_id="grandmother", name="Grandmother", role="family", goal="等待小红帽平安到来。"),
        SourceCharacter(character_id="wolf", name="Wolf", role="trickster", goal="利用欺骗进入外婆家。"),
        SourceCharacter(character_id="hunter", name="Hunter", role="helper", goal="在危急时刻提供安全帮助。"),
    ],
    story_contract={
        "theme": "遵守安全约定，发现异常时保持距离并主动求助。",
        "conflict_motive": "狼通过提问和诱导取得时间，试图占据外婆家。",
        "ending_response": "小红帽、外婆和猎人安全团聚，小红帽理解约定背后的保护意义。",
    },
    visual_policy={
        "allowed_locations": ["林间大路", "花草小径", "小屋外", "明亮安全的外婆家", "林边"],
        "forbidden_locations": ["教室", "幼儿园", "阴森室内", "卧室"],
        "forbidden_elements": ["恐怖伤害画面", "血腥", "现代影视角色造型"],
    },
)


_CATALOG = {item.source_id: item for item in (THREE_LITTLE_PIGS, ALADDIN, LITTLE_RED_CAP)}


def list_fairy_tale_sources() -> list[FairyTaleSource]:
    """仅返回 active 且已审核的来源。"""
    return [
        source
        for source in _CATALOG.values()
        if source.active and source.public_domain_review_status is StorySourceReviewStatus.REVIEWED
    ]


def get_fairy_tale_source(source_id: str) -> FairyTaleSource:
    try:
        return _CATALOG[source_id]
    except KeyError as exc:
        raise ValueError(f"未知童话来源: {source_id}") from exc


def search_fairy_tale_sources(query: str = "") -> list[tuple[FairyTaleSource, str]]:
    """Search the curated first-party catalog; never falls back to unknown stories."""
    normalized = " ".join(query.casefold().strip().split())
    results: list[tuple[FairyTaleSource, str]] = []
    for source in list_fairy_tale_sources():
        candidates = {
            "source_id": source.source_id.casefold(),
            "title_zh": source.title_zh.casefold(),
            "title_en": source.title_en.casefold(),
            "alias": " ".join(alias.casefold() for alias in source.aliases),
        }
        if not normalized:
            results.append((source, "browse"))
            continue
        for match_type, candidate in candidates.items():
            if normalized in candidate:
                results.append((source, match_type))
                break
    return results


__all__ = [
    "ALADDIN",
    "LITTLE_RED_CAP",
    "THREE_LITTLE_PIGS",
    "get_fairy_tale_source",
    "list_fairy_tale_sources",
    "search_fairy_tale_sources",
]
