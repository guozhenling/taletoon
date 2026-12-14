"""Model settings: read the configuration in effect and check connections. Edits happen in ``.env``."""

from fastapi import APIRouter

from taletoon.model_settings.service import effective_configuration, get_model_settings, legacy_saved_settings

router = APIRouter(prefix="/settings/models", tags=["model-settings"])


@router.get("", summary="读取模型配置", description="返回当前生效的模型配置（API Key 只返回是否已设置）。")
def read_model_settings() -> dict:
    return {
        **get_model_settings().model_dump(),
        "effective": effective_configuration(),
        "legacy_notes": legacy_saved_settings(),
    }


@router.post(
    "/check",
    summary="检查模型连接",
    description="对文本、图片、配音、多模态各发一次极小的真实请求（图片只读取模型列表，不生成图片），返回每项是否可用和处理办法。",
)
def check_model_connections() -> dict:
    from taletoon.provider_check import check_providers, remember_success

    results = check_providers()
    remember_success(results)
    return {
        "ready": not any(item.required and item.status == "fail" for item in results),
        "checks": [item.as_dict() for item in results],
    }
