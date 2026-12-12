from fastapi import FastAPI

from taletoon.api.fairy_tale_routes import router as fairy_tale_router
from taletoon.api.image_generation_routes import router as image_generation_router
from taletoon.api.model_settings_routes import router as model_settings_router
from taletoon.api.picturebook_routes import router as picturebook_router
from taletoon.api.production_routes import router as production_router
from taletoon.api.routes import router
from taletoon.api.story_library_routes import router as story_library_router
from taletoon.api.workbench_routes import router as workbench_router


def create_app() -> FastAPI:
    """Factory used by tests; mirrors the module-level ``app`` instance."""
    application = FastAPI(
        title="TaleToon",
        description="LLM-orchestrated pipeline that turns public-domain fairy tales into narrated comic videos.",
    )
    application.include_router(router)
    application.include_router(workbench_router)
    application.include_router(model_settings_router)
    application.include_router(image_generation_router)
    application.include_router(story_library_router)
    # Register fairy-tale routes BEFORE the picturebook router so the static
    # /picturebooks/fairy-tale-* paths win against /{project_id} in picturebook_routes.
    application.include_router(production_router)
    application.include_router(fairy_tale_router)
    application.include_router(picturebook_router)
    return application


app = create_app()
