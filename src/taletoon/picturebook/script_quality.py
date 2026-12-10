from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class WordProfile:
    word: str
    word_cn: str
    article_phrase: str
    plural_word: str
    color_en: str
    color_cn: str
    shape_en: str
    shape_cn: str
    food_en: str
    food_cn: str
    scene_en: str
    scene_cn: str


@dataclass(frozen=True)
class ScriptPage:
    learning_goal: str
    english: str
    chinese: str
    tts_text: str
    quality_warnings: list[str] = field(default_factory=list)


_WORD_PROFILES = {
    "potato": {
        "cn": "土豆",
        "color_en": "brown",
        "shape_en": "oval",
        "food_en": "fries",
        "food_cn": "薯条",
        "scene_en": "the kitchen",
        "scene_cn": "厨房",
    },
    "apple": {
        "cn": "苹果",
        "color_en": "red",
        "shape_en": "round",
        "food_en": "apple juice",
        "food_cn": "苹果汁",
        "scene_en": "the fruit basket",
        "scene_cn": "水果篮",
    },
    "banana": {
        "cn": "香蕉",
        "color_en": "yellow",
        "shape_en": "curved",
        "food_en": "banana snacks",
        "food_cn": "香蕉点心",
        "scene_en": "the picnic basket",
        "scene_cn": "野餐篮",
    },
}

_COLOR_CN = {
    "brown": "棕色",
    "red": "红色",
    "yellow": "黄色",
    "bright": "明亮",
}

_SHAPE_CN = {
    "oval": "椭圆形",
    "round": "圆形",
    "curved": "弯弯的",
    "simple": "简单的形状",
}


def _article_for(word: str) -> str:
    article = "an" if word[:1].lower() in {"a", "e", "i", "o", "u"} else "a"
    return f"{article} {word}"


def _pluralize(word: str) -> str:
    lowered = word.lower()
    if lowered == "potato":
        return "potatoes"
    if lowered.endswith(("s", "x", "ch", "sh")):
        return f"{word}es"
    if len(word) > 1 and lowered.endswith("y") and lowered[-2] not in "aeiou":
        return f"{word[:-1]}ies"
    return f"{word}s"


def build_word_profile(word: str, word_cn: str = "") -> WordProfile:
    cleaned = word.strip().lower()
    profile = _WORD_PROFILES.get(cleaned, {})
    color_en = profile.get("color_en", "bright")
    shape_en = profile.get("shape_en", "simple")
    cn = word_cn.strip() or profile.get("cn") or cleaned
    return WordProfile(
        word=cleaned,
        word_cn=cn,
        article_phrase=_article_for(cleaned),
        plural_word=_pluralize(cleaned),
        color_en=color_en,
        color_cn=_COLOR_CN.get(color_en, color_en),
        shape_en=shape_en,
        shape_cn=_SHAPE_CN.get(shape_en, shape_en),
        food_en=profile.get("food_en", "snacks"),
        food_cn=profile.get("food_cn", "点心"),
        scene_en=profile.get("scene_en", "the classroom"),
        scene_cn=profile.get("scene_cn", "教室"),
    )


def _warnings(english: str, chinese: str) -> list[str]:
    warnings: list[str] = []
    if not chinese:
        warnings.append("missing_cn")
    if any(fragment in chinese for fragment in ("red色", "round形状", "oval形状", "brown色")):
        warnings.append("untranslated_trait")
    if english and english[-1] not in ".!?":
        warnings.append("missing_period")
    return warnings


def _page(goal: str, english: str, chinese: str) -> ScriptPage:
    return ScriptPage(
        learning_goal=goal,
        english=english,
        chinese=chinese,
        tts_text=english,
        quality_warnings=_warnings(english, chinese),
    )


def build_reference_script_pages(profile: WordProfile, page_count: int = 5) -> list[ScriptPage]:
    candidates = [
        _page("识别", f"This is {profile.article_phrase}.", f"这是一个{profile.word_cn}。"),
        _page("颜色", f"The {profile.word} is {profile.color_en}.", f"这个{profile.word_cn}是{profile.color_cn}的。"),
        _page("形状", f"The {profile.word} is {profile.shape_en}.", f"这个{profile.word_cn}是{profile.shape_cn}的。"),
        _page(
            "用途",
            f"We can make {profile.food_en} from {profile.plural_word}.",
            f"我们可以用{profile.word_cn}做{profile.food_cn}。",
        ),
        _page("偏好", f"I like to eat {profile.plural_word}.", f"我喜欢吃{profile.word_cn}。"),
    ]
    if page_count <= len(candidates):
        return candidates[:page_count]
    extra = [
        _page(
            "复习",
            f"Can you say {profile.word}?",
            f"你会说{profile.word_cn}吗？",
        )
        for _ in range(page_count - len(candidates))
    ]
    return candidates + extra
