"""Core routes: health check, landing redirect and shared shell pages."""

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, RedirectResponse

from taletoon.api.pages.model_settings_page import render_model_settings_page
from taletoon.api.pages.task_center_page import render_task_center_page

router = APIRouter()

HOME_PATH = "/picturebooks/fairy-tale-comic/view"


@router.get("/health", summary="Health check")
def health() -> dict:
    return {"status": "ok"}


@router.get("/", include_in_schema=False)
def homepage() -> RedirectResponse:
    return RedirectResponse(HOME_PATH)


@router.get("/settings/models/view", response_class=HTMLResponse, summary="Model settings page")
def model_settings_view() -> HTMLResponse:
    return HTMLResponse(render_model_settings_page({}))


@router.get("/tasks/view", response_class=HTMLResponse, summary="Task center page")
def tasks_view() -> HTMLResponse:
    return HTMLResponse(render_task_center_page({}))
