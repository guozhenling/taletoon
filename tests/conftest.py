"""Shared pytest fixtures.

``db_session``: an in-memory SQLite Session with all ORM tables created, for
repository/agent tests that need a real DB without touching the dev database.
"""

from collections.abc import Generator
import re

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from taletoon.db.base import Base
from taletoon.story_library.seed_service import seed_public_domain_catalog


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
        batch_text = re.search(r"'beats': \[(.*?)\], 'approved_character_ids'", messages[-1]["content"], re.DOTALL)
        assert batch_text is not None
        frames = frames_for(re.findall(r"'beat_id': '([^']+)'", batch_text.group(1)))
        return {"frames": frames}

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
