"""FastAPI routes for model settings (Task 1). Mounted under /settings/models."""

from fastapi import APIRouter, HTTPException
from sqlalchemy.exc import OperationalError

from taletoon.model_settings.schemas import (
    ImageModelSettingsUpdate,
    MultimodalModelSettingsUpdate,
    TextModelSettingsUpdate,
    TtsModelSettingsUpdate,
)
from taletoon.model_settings.service import (
    get_model_settings,
    update_image_model_settings,
    update_multimodal_model_settings,
    update_text_model_settings,
    update_tts_model_settings,
)

router = APIRouter(prefix="/settings/models", tags=["model-settings"])


def _save(update_fn, update):
    try:
        return update_fn(update).model_dump()
    except OperationalError as exc:
        if "database is locked" not in str(exc).lower():
            raise
        raise HTTPException(
            status_code=503,
            detail="模型设置暂时无法保存：当前有长时间任务正在写入数据库，请等待任务进入下一状态后重试。",
        ) from exc


@router.get("", summary="读取模型配置", description="返回文本/多模态模型配置（API Key 仅返回是否已配置，不回显）。")
def read_model_settings() -> dict:
    return get_model_settings().model_dump()


@router.post(
    "/text", summary="更新文本模型配置", description="更新文本模型 base_url/名称/启用状态；留空 API Key 保留已有 Key。"
)
def update_text_model(update: TextModelSettingsUpdate) -> dict:
    return _save(update_text_model_settings, update)


@router.post(
    "/multimodal", summary="更新多模态模型配置", description="更新多模态模型与成本控制策略；留空 API Key 保留已有 Key。"
)
def update_multimodal_model(update: MultimodalModelSettingsUpdate) -> dict:
    return _save(update_multimodal_model_settings, update)


@router.post(
    "/image", summary="更新图片生成模型配置", description="更新文生图/图生图模型配置；留空 API Key 保留已有 Key。"
)
@router.put(
    "/image", summary="更新图片生成模型配置", description="更新文生图/图生图模型配置；留空 API Key 保留已有 Key。"
)
def update_image_model(update: ImageModelSettingsUpdate) -> dict:
    return _save(update_image_model_settings, update)


@router.post("/tts", summary="更新语音 TTS 模型配置", description="更新 TTS 模型配置；留空 API Key 保留已有 Key。")
def update_tts_model(update: TtsModelSettingsUpdate) -> dict:
    return _save(update_tts_model_settings, update)
