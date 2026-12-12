"""Static, source-traceable chapter contract for Samuel Butler's *Odyssey*."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class OdysseyChapter:
    chapter_key: str
    chapter_no: int
    title_zh: str
    title_en: str
    books: tuple[int, ...]
    required_forms: tuple[tuple[str, str], ...]
    summary: str
    source_start_marker: str = ""
    source_end_marker: str = ""


CORE_FORMS = (
    ("odysseus", "sailor"),
    ("odysseus", "wanderer"),
    ("odysseus", "homecoming_disguise"),
    ("odysseus", "palace"),
    ("penelope", "default"),
    ("telemachus", "default"),
    ("athena", "default"),
)

ODYSSEY_CHAPTERS = (
    OdysseyChapter(
        "odyssey-01",
        1,
        "战后启程",
        "After Troy",
        (1, 2, 3, 4),
        (("odysseus", "sailor"), ("telemachus", "default"), ("athena", "default")),
        "战争结束多年后，奥德修斯仍未归来；雅典娜推动忒勒马科斯寻找父亲的消息。",
    ),
    OdysseyChapter(
        "odyssey-02",
        2,
        "风神的袋子",
        "The Wind Bag",
        (10,),
        (("odysseus", "sailor"), ("aeolus", "default")),
        "奥德修斯得到风神的袋子，却因同伴误解而错失归航。",
        "Thence we went on to the Aeolian island",
        "rocky stronghold of Lamus",
    ),
    OdysseyChapter(
        "odyssey-03",
        3,
        "食莲者与巨人海岸",
        "Lotus-Eaters and Giants",
        (9, 10),
        (("odysseus", "sailor"), ("laestrygonian", "default")),
        "船队经过食莲者之地，又在巨人海岸遭遇危险，只能继续逃向未知海域。",
        "the tenth day we reached the land of the Lotus-eaters",
        "Thence we sailed sadly on",
    ),
    OdysseyChapter(
        "odyssey-04",
        4,
        "独眼巨人",
        "The Cyclops",
        (9,),
        (("odysseus", "sailor"), ("cyclops", "default")),
        "奥德修斯用计从独眼巨人的洞穴脱身，但胜利也带来新的海上阻碍。",
        "the lawless and inhuman Cyclopes",
    ),
    OdysseyChapter(
        "odyssey-05",
        5,
        "喀耳刻的岛",
        "Circe's Island",
        (10,),
        (("odysseus", "wanderer"), ("circe", "default")),
        "在喀耳刻的岛上，奥德修斯既要保护同伴，也必须接受通往下一段旅程的指引。",
        "came to the Aeaean island, where Circe lives",
    ),
    OdysseyChapter(
        "odyssey-06",
        6,
        "前往冥界",
        "The Underworld",
        (11,),
        (("odysseus", "wanderer"), ("teiresias", "default")),
        "奥德修斯前往幽暗之地向先知求问归乡的道路，只呈现选择与警告，不呈现恐怖细节。",
    ),
    OdysseyChapter(
        "odyssey-07",
        7,
        "塞壬的歌声",
        "The Sirens",
        (12,),
        (("odysseus", "sailor"), ("sirens", "default")),
        "船队以事先商定的办法穿过塞壬歌声的诱惑。",
        "Then Circe took me by the hand",
        "Immediately after we had got past the island",
    ),
    OdysseyChapter(
        "odyssey-08",
        8,
        "斯库拉与卡律布狄斯",
        "Between Scylla and Charybdis",
        (12,),
        (("odysseus", "sailor"), ("scylla", "default")),
        "面对无法两全的海峡，奥德修斯必须在有限的信息中带领船队作出艰难选择。",
        "Immediately after we had got past the island",
        "When we had passed the [Wandering] rocks",
    ),
    OdysseyChapter(
        "odyssey-09",
        9,
        "太阳神的牛群",
        "The Cattle of the Sun",
        (12,),
        (("odysseus", "sailor"), ("helios", "default")),
        "同伴违背警告触碰太阳神的牛群，旅程付出沉重代价。",
        "When we had passed the [Wandering] rocks",
    ),
    OdysseyChapter(
        "odyssey-10",
        10,
        "卡吕普索与归航",
        "Calypso and the Return",
        (5, 6, 7, 8),
        (("odysseus", "wanderer"), ("calypso", "default"), ("athena", "default")),
        "奥德修斯离开卡吕普索的岛，在费埃克斯人的帮助下终于接近故乡。",
    ),
    OdysseyChapter(
        "odyssey-11",
        11,
        "伪装归乡",
        "Homecoming in Disguise",
        (13, 14, 15, 16, 17, 18, 19, 20),
        (
            ("odysseus", "homecoming_disguise"),
            ("penelope", "default"),
            ("telemachus", "default"),
            ("athena", "default"),
        ),
        "奥德修斯以伪装回到伊萨卡，与儿子相认，并谨慎观察宫中的局势。",
    ),
    OdysseyChapter(
        "odyssey-12",
        12,
        "弓箭试炼与家人团聚",
        "The Bow Trial and Reunion",
        (21, 22, 23, 24),
        (("odysseus", "palace"), ("penelope", "default"), ("telemachus", "default"), ("athena", "default")),
        "弓箭试炼揭开奥德修斯的身份；他与家人重逢，并为故乡恢复秩序。",
    ),
)


def is_odyssey_chapter_key(key: str | None) -> bool:
    """True for series chapter keys ("odyssey-NN"); ordinary story IDs are not chapters."""
    return str(key or "").startswith("odyssey-")


def get_odyssey_chapter(chapter_key: str) -> OdysseyChapter:
    for chapter in ODYSSEY_CHAPTERS:
        if chapter.chapter_key == chapter_key:
            return chapter
    raise ValueError(f"unknown Odyssey chapter {chapter_key}")
