from taletoon.picturebook.script_quality import build_reference_script_pages, build_word_profile


def test_word_profile_fixes_article_plural_and_chinese_traits() -> None:
    apple = build_word_profile("apple", "苹果")
    potato = build_word_profile("potato", "土豆")

    assert apple.article_phrase == "an apple"
    assert potato.article_phrase == "a potato"
    assert potato.plural_word == "potatoes"
    assert apple.color_cn == "红色"
    assert potato.shape_cn == "椭圆形"


def test_reference_script_pages_match_target_learning_arc() -> None:
    profile = build_word_profile("potato", "土豆")
    pages = build_reference_script_pages(profile, page_count=5)

    assert [page.learning_goal for page in pages] == ["识别", "颜色", "形状", "用途", "偏好"]
    assert pages[0].english == "This is a potato."
    assert pages[0].chinese == "这是一个土豆。"
    assert pages[1].english == "The potato is brown."
    assert pages[1].chinese == "这个土豆是棕色的。"
    assert pages[2].english == "The potato is oval."
    assert pages[2].chinese == "这个土豆是椭圆形的。"
    assert pages[3].english == "We can make fries from potatoes."
    assert pages[3].chinese == "我们可以用土豆做薯条。"
    assert pages[4].english == "I like to eat potatoes."
    assert pages[4].chinese == "我喜欢吃土豆。"


def test_script_pages_do_not_mix_untranslated_english_in_chinese() -> None:
    profile = build_word_profile("apple", "苹果")
    pages = build_reference_script_pages(profile, page_count=5)

    joined = "\n".join(page.chinese for page in pages)
    assert "red色" not in joined
    assert "round形状" not in joined
    assert "juice" not in joined
