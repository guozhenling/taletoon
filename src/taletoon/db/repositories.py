from taletoon.db.models import (
    ModelSetting,
)

# ----------------------------------------------------------------- model settings


def get_model_setting(session, model_type: str) -> ModelSetting | None:
    """Fetch one persisted model-config row by type ('text' or 'multimodal')."""
    return session.query(ModelSetting).filter_by(model_type=model_type).one_or_none()


# ----------------------------------------------------------------- multimodal analyses


# ----------------------------------------------------------------- local video analysis runs
