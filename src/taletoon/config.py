from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "dev"
    database_url: str = "sqlite+pysqlite:///./work/taletoon.db"
    llm_api_key: str | None = None
    llm_base_url: str = "https://api.openai.com/v1/chat/completions"
    llm_model: str = "gpt-4o-mini"
    llm_timeout_seconds: float = 300.0
    # Output cap for structured planning calls. A whole-story plan with key
    # details for many beats outgrew the old 6000; it is a ceiling, not a cost.
    llm_max_output_tokens: int = 16000
    # Before a production starts, check each provider with one tiny real request
    # (see provider_check). Turn off only for offline development and tests.
    preflight_check: bool = True
    # Stop after the storyboard so a person reads the narration before images are paid for.
    script_confirmation: bool = True
    # Optional prices for the cost estimate and actual spend (see picturebook/cost.py).
    price_image: float = 0.0
    price_tts_per_1k_chars: float = 0.0
    price_review: float = 0.0
    price_text_per_1k_tokens: float = 0.0
    price_currency: str = "USD"
    # Optional providers. Each is off until configured, so local planning and
    # tests never require credentials.
    multimodal_enabled: bool = False
    multimodal_provider: str = "mimo"
    multimodal_base_url: str = ""
    multimodal_model: str = "mimo-v2.5"
    multimodal_api_key: str | None = None
    multimodal_max_video_seconds: int = 90
    multimodal_max_frames: int = 12
    multimodal_analyze_audio: bool = True
    image_model_enabled: bool = False
    image_provider: str = "openai_compatible"
    image_base_url: str = "https://api.openai.com"
    image_model: str = "gpt-image-2"
    # Models offered on the image tool page, comma separated. IMAGE_MODEL is
    # always offered first and stays the one productions use.
    image_models: str = (
        "gpt-image-2.6-flare,gpt-image-2.6-sunburst,gpt-image-2.5-flare,gpt-image-2.5-sunburst,gpt-image-2"
    )
    image_api_key: str | None = None
    # Where "Download" saves. Empty: the browser decides, as with any website.
    image_download_dir: str = ""
    video_download_dir: str = ""
    # Exact 16:9 size(s) the image model accepts, e.g. "2048x1152" (first one is
    # used for comic pages). Used when the model-settings page has no profile.
    image_canvas_size: str = ""
    # How many page images / narration clips run at once. Empty: the
    # delivery variant's setting (3 images, 5 clips). Lower it if your
    # gateway rate-limits; 1 restores fully serial production.
    image_concurrency: int | None = None
    tts_concurrency: int | None = None
    tts_model_enabled: bool = False
    tts_provider: str = "openai_compatible"
    tts_base_url: str = "https://api.openai.com"
    tts_model: str = "gpt-4o-mini-tts"
    tts_api_key: str | None = None
