"""Workbench task API: submit picture-book / fairy-tale production tasks and observe them."""

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, field_validator, model_validator

from taletoon.workbench.runner import runner

router = APIRouter(prefix="/workbench", tags=["workbench"])


class PicturebookTaskRequest(BaseModel):
    project_id: str
    story_template_id: str | None = None
    story_plan_version: str | None = None
    plan_hash: str | None = None
    page_ids: list[str] = Field(default_factory=list)
    regenerate: bool = False
    voice: str = "alloy"
    speed: float = Field(default=0.85, ge=0.25, le=4.0)
    subtitle_mode: str = "english_only"
    bgm_asset_path: str | None = None
    voice_volume: float = Field(default=1.0, ge=0.0, le=2.0)
    bgm_volume: float = Field(default=0.18, ge=0.0, le=1.0)

    @field_validator("project_id")
    @classmethod
    def _validate_project_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("请选择绘本短视频项目。")
        return cleaned


@router.post("/tasks/picturebook-images", summary="提交绘本图片生成任务")
def submit_picturebook_images(request: PicturebookTaskRequest) -> dict:
    return runner.submit_picturebook_images(
        project_id=request.project_id,
        story_template_id=request.story_template_id,
        story_plan_version=request.story_plan_version,
        plan_hash=request.plan_hash,
        page_ids=request.page_ids or None,
        regenerate=request.regenerate,
    )


@router.post("/tasks/picturebook-tts", summary="提交绘本 TTS 配音任务")
def submit_picturebook_tts(request: PicturebookTaskRequest) -> dict:
    return runner.submit_picturebook_tts(
        project_id=request.project_id,
        story_template_id=request.story_template_id,
        story_plan_version=request.story_plan_version,
        plan_hash=request.plan_hash,
        page_ids=request.page_ids or None,
        regenerate=request.regenerate,
        voice=request.voice,
        speed=request.speed,
    )


@router.post("/tasks/picturebook-video", summary="提交绘本视频合成任务")
def submit_picturebook_video(request: PicturebookTaskRequest) -> dict:
    return runner.submit_picturebook_video(
        project_id=request.project_id,
        story_template_id=request.story_template_id,
        story_plan_version=request.story_plan_version,
        plan_hash=request.plan_hash,
        subtitle_mode=request.subtitle_mode,
        bgm_asset_path=request.bgm_asset_path,
        voice_volume=request.voice_volume,
        bgm_volume=request.bgm_volume,
    )


@router.post("/tasks/picturebook-full-pipeline", summary="提交绘本短视频一键生成任务")
def submit_picturebook_full_pipeline(request: PicturebookTaskRequest) -> dict:
    return runner.submit_picturebook_full_pipeline(
        project_id=request.project_id,
        story_template_id=request.story_template_id,
        story_plan_version=request.story_plan_version,
        plan_hash=request.plan_hash,
        regenerate=request.regenerate,
        voice=request.voice,
        speed=request.speed,
        subtitle_mode=request.subtitle_mode,
        bgm_asset_path=request.bgm_asset_path,
        voice_volume=request.voice_volume,
        bgm_volume=request.bgm_volume,
    )


class EpisodePipelineRequest(BaseModel):
    project_id: str
    adaptation_id: str
    episode_no: int | None = Field(default=None, ge=1)
    production_scope: str | None = None
    plan_hash: str | None = None
    visual_version_id: str | None = None
    regenerate: bool = False
    voice: str = "alloy"
    speed: float = Field(default=0.85, ge=0.25, le=4.0)
    subtitle_mode: str = "bilingual"
    subtitle_style: str = "movie_bottom"
    subtitle_position: str = "bottom_safe"
    subtitle_font_size: str = "medium"
    subtitle_custom_font_size: float | None = None
    subtitle_safe_margin: int | None = None
    bgm_asset_path: str | None = None
    voice_volume: float = Field(default=1.0, ge=0.0, le=2.0)
    bgm_volume: float = Field(default=0.18, ge=0.0, le=1.0)

    @field_validator("project_id", "adaptation_id")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("字段不能为空")
        return cleaned

    @field_validator("production_scope")
    @classmethod
    def _validate_production_scope(cls, value: str | None) -> str | None:
        if value is None:
            return value
        if value not in {"episode", "full_story"}:
            raise ValueError("production_scope 只支持 episode 或 full_story")
        return value

    @field_validator("subtitle_mode")
    @classmethod
    def _validate_subtitle_mode(cls, value: str) -> str:
        value = "bilingual" if value == "bilingual_burned_in" else value
        if value not in {"zh_only", "en_only", "bilingual"}:
            raise ValueError("不支持的字幕语言模式")
        return value

    @field_validator("subtitle_style")
    @classmethod
    def _validate_subtitle_style(cls, value: str) -> str:
        if value not in {"movie_bottom", "storybook_safe", "comic_bubble"}:
            raise ValueError("不支持的字幕样式")
        return value

    @field_validator("subtitle_position")
    @classmethod
    def _validate_subtitle_position(cls, value: str) -> str:
        if value not in {"bottom_safe", "top_safe", "center", "comic_bubble"}:
            raise ValueError("不支持的字幕位置")
        return value

    @field_validator("subtitle_font_size")
    @classmethod
    def _validate_subtitle_font_size(cls, value: str) -> str:
        if value not in {"small", "medium", "large", "custom"}:
            raise ValueError("不支持的字幕字号")
        return value

    @model_validator(mode="after")
    def _validate_custom_subtitle_size(self) -> "EpisodePipelineRequest":
        scope = self.production_scope or "episode"
        if scope == "episode" and self.episode_no is None:
            raise ValueError("production_scope=episode 时必须提供 episode_no")
        if self.subtitle_font_size == "custom" and not self.subtitle_custom_font_size:
            raise ValueError("自定义字幕字号不能为空")
        if self.subtitle_custom_font_size is not None and not 18 <= self.subtitle_custom_font_size <= 120:
            raise ValueError("自定义字幕字号必须在 18 到 120 之间")
        return self


class ComicEpisodePipelineRequest(EpisodePipelineRequest):
    visual_version_id: str


class ComicPageRetryRequest(BaseModel):
    project_id: str
    adaptation_id: str
    visual_version_id: str
    episode_id: str
    comic_page_id: str
    plan_hash: str | None = None


class CharacterDesignTaskRequest(BaseModel):
    project_id: str
    adaptation_id: str
    visual_version_id: str
    character_ids: list[str] = Field(default_factory=list)
    sheet_ids: list[str] = Field(default_factory=list)
    regenerate: bool = False

    @field_validator("project_id", "adaptation_id", "visual_version_id")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("字段不能为空")
        return cleaned


@router.post("/tasks/picturebook-episode-pipeline", summary="提交童话漫画集级生产任务")
def submit_picturebook_episode_pipeline(request: EpisodePipelineRequest) -> dict:
    try:
        return runner.submit_picturebook_episode_pipeline(
            project_id=request.project_id,
            adaptation_id=request.adaptation_id,
            episode_no=request.episode_no,
            production_scope=request.production_scope,
            plan_hash=request.plan_hash,
            visual_version_id=request.visual_version_id,
            regenerate=request.regenerate,
            voice=request.voice,
            speed=request.speed,
            subtitle_mode=request.subtitle_mode,
            bgm_asset_path=request.bgm_asset_path,
            voice_volume=request.voice_volume,
            bgm_volume=request.bgm_volume,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/tasks/fairy-tale-comic-episode-pipeline", summary="提交多格童话漫画集级生产任务")
def submit_fairy_tale_comic_episode_pipeline(request: ComicEpisodePipelineRequest) -> dict:
    try:
        return runner.submit_fairy_tale_comic_episode_pipeline(**request.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/tasks/fairy-tale-comic-page-retry", summary="重新生成单张童话漫画页图片")
def submit_fairy_tale_comic_page_retry(request: ComicPageRetryRequest) -> dict:
    try:
        return runner.submit_fairy_tale_comic_page_retry(**request.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/tasks/fairy-tale-character-designs", summary="提交童话漫画角色设定板生成任务")
def submit_fairy_tale_character_designs(request: CharacterDesignTaskRequest) -> dict:
    try:
        return runner.submit_fairy_tale_character_designs(**request.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/tasks", summary="列出最近任务")
def list_recent_tasks(limit: int = Query(default=20, ge=1, le=100)) -> dict:
    return {"tasks": runner.list_recent_tasks(limit=limit)}


@router.get("/tasks/latest", summary="查询最近任务")
def get_latest_task() -> dict:
    task = runner.get_latest_task()
    if task is None:
        return {"task": None}
    return {"task": task}


@router.get("/tasks/{task_id}", summary="查询任务详情")
def get_task(task_id: str) -> dict:
    task = runner.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在。")
    return task


@router.get("/tasks/{task_id}/events", summary="查询任务事件流")
def get_task_events(task_id: str, after_event_id: int | None = None) -> dict:
    events = runner.get_task_events(task_id, after_event_id=after_event_id)
    if events is None:
        raise HTTPException(status_code=404, detail="任务不存在。")
    return {"task_id": task_id, "events": events}
