"""Human-readable labels for task types, statuses and pipeline stages.

These are the single source for both the server-rendered pages
(``formatters``) and the browser state machine (``scripts`` reads them from
``window.__LABELS__``). Labels are written in Chinese, the source locale.
The English UI comes from the i18n dictionary (``ui/i18n.py``), which
``tests/test_ui_i18n.py`` checks covers every label below.
"""

TASK_STATUS_LABELS: dict[str, str] = {
    "idle": "空闲",
    "submitting": "提交中",
    "accepted": "排队中",
    "queued": "排队中",
    "running": "执行中",
    "paused": "已暂停",
    "succeeded": "已完成",
    "failed": "失败",
    "cancelled": "已取消",
    "stale": "已过期",
}

TASK_TYPE_LABELS: dict[str, str] = {
    "picturebook_images": "绘本图片生成",
    "picturebook_tts": "绘本配音生成",
    "picturebook_video": "绘本视频合成",
    "picturebook_full_pipeline": "绘本短视频生成",
    "picturebook_episode_pipeline": "绘本分集生产",
    "picturebook_production_job": "绘本生产任务",
    "fairy_tale_episode_plan": "童话分集与分镜规划",
    "fairy_tale_character_designs": "角色设定图",
    "fairy_tale_comic_episode_pipeline": "童话漫画单集生产",
    "fairy_tale_comic_page_retry": "漫画页面重试",
    "fairy_tale_automatic_production": "自动生产",
    "fairy_tale_recompose": "重新合成视频",
    "series_project_setup": "系列项目初始化",
    "story_library_review": "故事校验与规划",
}

STAGE_LABELS: dict[str, str] = {
    "validating": "校验输入",
    "normalizing": "整理数据",
    "loading_content": "读取内容",
    "preparing_media": "准备素材",
    "calling_model": "调用模型",
    "analyzing": "分析中",
    "enhancing": "润色结果",
    "saving_results": "保存结果",
    "writing_report": "生成报告",
    "story_plan": "故事规划",
    "planning_story": "故事规划",
    "story_quality_gate": "故事质检",
    "planning_storyboard": "分镜规划",
    "storyboard_quality_gate": "分镜质检",
    "planning_comic_pages": "漫画页规划",
    "comic_page_quality_gate": "漫画页质检",
    "character_design": "角色设计",
    "preparing_characters": "准备角色",
    "character_quality_gate": "角色质检",
    "comic_page_image": "绘制页面",
    "generating_images": "生成图片",
    "cover_generation": "生成封面",
    "channel_intro": "频道片头",
    "planning_segments": "规划配音片段",
    "tts_segment": "片段配音",
    "generating_tts": "生成配音",
    "subtitle_timeline": "字幕时间轴",
    "building_timeline": "构建时间轴",
    "rendering_subtitles": "渲染字幕",
    "video_compose": "合成视频",
    "encoding_video": "编码视频",
    "quality_check": "质量检查",
    "project_setup": "项目初始化",
    "visual_setup": "视觉设定",
    "planning": "规划中",
    "images": "生成图片",
    "tts": "生成配音",
    "video": "合成视频",
    "compose": "合成视频",
    "storyboard": "分镜",
    "production": "生产中",
    "running": "执行中",
    "completed": "已完成",
    "cancelled": "已取消",
}


def stage_label(stage: str | None) -> str:
    if not stage:
        return "—"
    return STAGE_LABELS.get(stage, stage)
