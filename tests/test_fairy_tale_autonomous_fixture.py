from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from taletoon.db.base import Base
from taletoon.db.models import (
    FairyTaleCharacterDesignSheet,
    FairyTaleComicPage,
    FairyTaleComicPanel,
    FairyTaleNarrativeSegment,
    FairyTaleVisualVersion,
    PicturebookAsset,
    PicturebookProject,
    StoryAdaptationRecord,
    StoryEpisodeRecord,
)
from taletoon.picturebook.schemas import AudioBytesResult

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "fairy_tale_autonomous_production.json"
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4////fwAJ+wP+oYk9WQAAAABJRU5ErkJggg=="
)
WAV_BYTES = (
    b"RIFF\x24\x00\x00\x00WAVEfmt "
    b"\x10\x00\x00\x00\x01\x00\x01\x00\x40\x1f\x00\x00\x80>\x00\x00\x02\x00\x10\x00"
    b"data\x00\x00\x00\x00"
)


def _load_fixture() -> dict[str, Any]:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def _asset_bytes(mime_type: str) -> bytes:
    if mime_type.startswith("image/"):
        return PNG_BYTES
    return b"FAIRY-TALE-BGM"


class ProviderSpy:
    def __init__(self) -> None:
        self.image_calls: list[dict[str, Any]] = []
        self.tts_calls: list[dict[str, Any]] = []
        self.llm_calls: list[dict[str, Any]] = []
        self.ffmpeg_calls: list[dict[str, Any]] = []

    def image(self, prompt: str, **kwargs: Any) -> bytes:
        self.image_calls.append({"prompt": prompt, "kwargs": kwargs})
        return PNG_BYTES

    def tts(
        self,
        text: str,
        voice: str,
        speed: float,
        narration_prompt: str | None = None,
    ) -> AudioBytesResult:
        self.tts_calls.append(
            {
                "text": text,
                "voice": voice,
                "speed": speed,
                "narration_prompt": narration_prompt,
            }
        )
        return AudioBytesResult(
            audio_bytes=WAV_BYTES,
            duration_ms=max(1200, len(text) * 95),
            mime_type="audio/wav",
            extension=".wav",
        )

    def chat_json(self, messages: list[dict[str, str]], **kwargs: Any) -> dict[str, Any]:
        self.llm_calls.append({"messages": messages, "kwargs": kwargs})
        return {"messages_seen": len(messages), "kwargs": kwargs}

    def ffmpeg(self, cmd: list[str]) -> None:
        self.ffmpeg_calls.append({"cmd": list(cmd)})


def _seed_fixture_state(session: Session, fixture: dict[str, Any], tmp_path: Path) -> dict[str, Path]:
    asset_root = tmp_path / fixture["asset_root"]
    asset_paths: dict[str, Path] = {}

    project = PicturebookProject(**fixture["project"])
    adaptation = StoryAdaptationRecord(**fixture["adaptation"])
    visual_version = FairyTaleVisualVersion(**fixture["visual_version"])
    sheet = FairyTaleCharacterDesignSheet(**fixture["character_design_sheet"])

    session.add(project)
    session.add(adaptation)
    session.add(visual_version)
    session.add(sheet)

    for episode_data in fixture["episodes"]:
        session.add(StoryEpisodeRecord(**episode_data))
    for page_data in fixture["comic_pages"]:
        session.add(FairyTaleComicPage(**page_data))
    for panel_data in fixture["comic_panels"]:
        session.add(FairyTaleComicPanel(**panel_data))
    for segment_data in fixture["narrative_segments"]:
        session.add(FairyTaleNarrativeSegment(**segment_data))

    for asset_data in fixture["assets"]:
        path = asset_root / asset_data["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_asset_bytes(asset_data["mime_type"]))
        asset_paths[asset_data["asset_id"]] = path
        session.add(
            PicturebookAsset(
                asset_id=asset_data["asset_id"],
                project_id=asset_data["project_id"],
                page_id=asset_data["page_id"],
                asset_type=asset_data["asset_type"],
                path=str(path),
                mime_type=asset_data["mime_type"],
                provider=asset_data["provider"],
                model_name=asset_data["model_name"],
                prompt=asset_data["prompt"],
                asset_metadata=asset_data["asset_metadata"],
            )
        )

    session.flush()
    return asset_paths


def _exercise_provider_spy(spy: ProviderSpy, fixture: dict[str, Any]) -> None:
    english = fixture["production_requests"]["english_baseline"]
    chinese = fixture["production_requests"]["chinese_variant"]

    spy.chat_json([{"role": "user", "content": english["request_id"]}], request=english)
    for asset_id in english["image_asset_ids"]:
        spy.image(asset_id, request=english)
    for segment in fixture["narrative_segments"]:
        spy.tts(segment["tts_text_en"], "alloy", 0.85, english["request_id"])
    for episode_id in english["episode_ids"]:
        spy.ffmpeg(["ffmpeg", "-o", f"{english['request_id']}-{episode_id}.mp4"])

    spy.chat_json([{"role": "user", "content": chinese["request_id"]}], request=chinese)
    for segment in fixture["narrative_segments"]:
        spy.tts(segment["tts_text_en"], "alloy", 0.85, chinese["request_id"])
    for episode_id in chinese["episode_ids"]:
        spy.ffmpeg(["ffmpeg", "-o", f"{chinese['request_id']}-{episode_id}.mp4"])


def test_fixture_creates_isolated_database_state_and_reusable_assets(tmp_path) -> None:
    fixture = _load_fixture()
    database_url = f"sqlite+pysqlite:///{tmp_path / 'fixture.db'}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        asset_paths = _seed_fixture_state(session, fixture, tmp_path)

        assert fixture["project"]["project_id"] == "ft-autonomous-001"
        assert fixture["adaptation"]["status"] == "confirmed"
        assert fixture["production_requests"]["english_baseline"]["image_asset_ids"] == [
            "asset-image-001",
            "asset-image-002",
            "asset-image-003",
        ]
        assert "image_asset_ids" not in fixture["production_requests"]["chinese_variant"]
        assert fixture["production_requests"]["chinese_variant"]["reuse_image_assets"] is True

        assert session.query(PicturebookProject).count() == 1
        assert session.query(StoryAdaptationRecord).count() == 1
        assert session.query(StoryEpisodeRecord).count() == 2
        assert session.query(FairyTaleVisualVersion).count() == 1
        assert session.query(FairyTaleCharacterDesignSheet).count() == 1
        assert session.query(FairyTaleComicPage).count() == 3
        assert session.query(FairyTaleComicPanel).count() == 4
        assert session.query(FairyTaleNarrativeSegment).count() == 4
        assert session.query(PicturebookAsset).count() == 5

        assert sorted(asset_paths) == [
            "asset-bgm-001",
            "asset-image-001",
            "asset-image-002",
            "asset-image-003",
            "asset-sheet-001",
        ]
        for asset_id, path in asset_paths.items():
            assert path.exists(), asset_id
            assert path.is_relative_to(tmp_path)


def test_provider_spy_records_image_tts_llm_and_ffmpeg_calls_without_network(tmp_path) -> None:
    fixture = _load_fixture()
    spy = ProviderSpy()
    _exercise_provider_spy(spy, fixture)

    assert len(spy.llm_calls) == 2
    assert len(spy.image_calls) == 3
    assert len(spy.tts_calls) == 8
    assert len(spy.ffmpeg_calls) == 4
    assert spy.image_calls[0]["prompt"] == "asset-image-001"
    assert spy.tts_calls[0]["narration_prompt"] == "english-baseline"
    assert spy.tts_calls[-1]["narration_prompt"] == "chinese-variant"
    assert all(call["cmd"][0] == "ffmpeg" for call in spy.ffmpeg_calls)
