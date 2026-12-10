from taletoon.api.ui.formatters import (
    join_labels,
    platform_label,
    prompt_label,
    report_type_label,
    safe_filename_part,
    task_status_label,
    task_type_label,
)


def test_platform_labels_are_chinese_first() -> None:
    assert platform_label("douyin") == "抖音"
    assert platform_label("xiaohongshu") == "小红书"
    assert platform_label("youtube") == "YouTube"
    assert platform_label("unknown-platform") == "unknown-platform"


def test_task_and_report_labels_are_chinese() -> None:
    assert task_status_label("running") == "执行中"
    assert task_status_label("succeeded") == "已完成"
    assert task_type_label("picturebook_video") == "绘本视频合成"
    assert report_type_label("picturebook_video") == "绘本短视频报告"
    assert report_type_label("legacy") == "历史报告"


def test_prompt_labels_are_chinese() -> None:
    assert prompt_label("video_prompt") == "视频生成提示词"
    assert prompt_label("negative_prompt") == "反向约束"
    assert prompt_label("bgm_prompt") == "BGM 提示词"


def test_safe_filename_part_removes_unsafe_characters() -> None:
    assert safe_filename_part('AI/工具: "效率"*?') == "AI工具_效率"
    assert safe_filename_part("   乄杺 的 抖音   ") == "乄杺_的_抖音"
    assert len(safe_filename_part("超长" * 50, max_length=12)) <= 12


def test_join_labels_ignores_blank_values() -> None:
    assert join_labels(["抖音", "", "小红书"]) == "抖音小红书"
