"""Shared pytest fixtures.

``db_session``: an in-memory SQLite Session with all ORM tables created, for
repository/agent tests that need a real DB without touching the dev database.
"""

from collections.abc import Generator
import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from taletoon.db.base import Base
from taletoon.story_library.seed_service import seed_public_domain_catalog


def storyboard_request(messages) -> dict:  # noqa: ANN001
    """The JSON payload a storyboard batch request carries (see build_storyboard_prompt)."""
    content = messages[-1]["content"]
    return json.loads(content[content.index("\n") + 1 : content.rindex("\nage_range:")])


def storyboard_request_beat_ids(messages, draft) -> list[str]:  # noqa: ANN001
    """Story beats covered by a storyboard batch request."""
    wanted = {unit["narrative_beat_id"] for unit in storyboard_request(messages)["narrative_units"]}
    return list(
        dict.fromkeys(scene.source_beat_ids[0] for scene in draft.narrative_beats if scene.narrative_beat_id in wanted)
    )


def fairy_tale_planning_chat(draft, *, serial: bool):  # noqa: ANN001
    """Return a no-provider planner that satisfies the strict storyboard contract."""
    beat_ids = [beat.beat_id for beat in draft.story_map]
    episode_groups = [beat_ids[:6], beat_ids[6:]] if serial else [beat_ids]

    def frames_for(allowed_beat_ids: list[str]) -> list[dict]:
        character = draft.characters[0]
        forbidden = [item.character_id for item in draft.characters[1:]]
        return [
            {
                "frame_no": index,
                "story_beat_id": scene.source_beat_ids[0],
                "narrative_beat_id": scene.narrative_beat_id,
                "source_beat_ids": list(scene.source_beat_ids),
                "source_fact_ids": list(scene.source_beat_ids),
                "narrative_bridge_ids": [
                    bridge.bridge_id
                    for bridge in draft.narrative_bridges
                    if scene.source_beat_ids[0] in bridge.source_fact_ids
                ],
                "shot_purpose": "action",
                "required_character_ids": [character.character_id],
                "forbidden_character_ids": forbidden,
                "named_actor_ids": [character.character_id],
                "background_extras": "none",
                "scene_role": "story_action",
                "characters_on_screen": [{"character_id": character.character_id, "name": character.name}],
                "location": "fairy tale setting",
                "props": [],
                "visual_action": scene.action,
                "narration": scene.action,
                "subtitle_text": scene.action,
                "camera_direction": "landscape medium shot",
                "image_prompt": {"prompt": f"landscape 16:9, {scene.action}", "negative": "extra character"},
                "tts_style": {"voice": "alloy", "speed": 1.0},
                "previous_state": {"continuity": index - 1},
                "next_state": {"continuity": index},
                "causal_link": {"cause": scene.cause, "effect": scene.effect},
            }
            for index, scene in enumerate(
                (scene for scene in draft.narrative_beats if scene.source_beat_ids[0] in allowed_beat_ids),
                start=1,
            )
        ]

    def chat(messages, **_kwargs):  # noqa: ANN001
        if '"episodes"' in messages[-1]["content"]:
            return {
                "episodes": [
                    {
                        "episode_no": index,
                        "title": f"第 {index} 集",
                        "start_story_beat_id": group[0],
                        "end_story_beat_id": group[-1],
                        "summary": "完整故事阶段。",
                        "opening_state": {"beat_id": group[0]},
                        "closing_state": {"beat_id": group[-1]},
                        "ending_type": "final_resolution" if index == len(episode_groups) else "phase_resolution",
                        "is_final_episode": index == len(episode_groups),
                    }
                    for index, group in enumerate(episode_groups, start=1)
                ]
            }
        return {"frames": frames_for(storyboard_request_beat_ids(messages, draft))}

    return chat


def ensure_approved_fairy_tale_catalog(session: Session) -> None:
    """Seed the immutable approved-source ledger required by production revalidation."""
    seed_public_domain_catalog(session)


@pytest.fixture
def db_session() -> Generator[Session, None, None]:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine)
    session = session_factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(autouse=True)
def _isolated_database(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Default every test to its own SQLite file; tests may still override it."""
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'test.db'}")


def use_image_canvas(size: str = "1920x1080") -> None:
    """Configure the comic image size the way a person does, through IMAGE_CANVAS_SIZE.
    ``_reset_image_canvas`` restores the variable after every test."""
    import os

    os.environ["IMAGE_CANVAS_SIZE"] = size


@pytest.fixture(autouse=True)
def _reset_image_canvas(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IMAGE_CANVAS_SIZE", "")


@pytest.fixture(autouse=True)
def _no_provider_preflight(monkeypatch: pytest.MonkeyPatch) -> None:
    """Production starts in tests do not run the real provider connection check, and
    run straight through unless a test asks for script confirmation."""
    monkeypatch.setenv("PREFLIGHT_CHECK", "false")
    monkeypatch.setenv("SCRIPT_CONFIRMATION", "false")


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests must never reach real platforms; fail fast if one tries."""
    import socket

    # Drop proxy settings so every outbound connection is direct and hits the guard.
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    real_connect = socket.socket.connect

    def guarded_connect(self, address):  # noqa: ANN001
        host = address[0] if isinstance(address, tuple) else address
        if host not in {"127.0.0.1", "::1", "localhost"} and not str(host).startswith("/"):
            raise RuntimeError(f"Network access is disabled in tests (attempted {address!r})")
        return real_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
