from taletoon.db.session import session_scope
from taletoon.story_library.repositories import get_story, get_version, list_items
from taletoon.story_library.seed_service import seed_public_domain_catalog
from taletoon.story_library.source_resolver import resolve_story_library_source


def test_seed_catalog_is_idempotent_and_resolves_legacy_source_ids(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'seed.sqlite'}"
    with session_scope(database_url) as session:
        first = seed_public_domain_catalog(session)
        second = seed_public_domain_catalog(session)

        assert first["created"] >= 50
        assert second["created"] == 0
        assert second["unchanged"] >= 50
        items, total = list_items(session, origin_kind="seeded_public_domain", page_size=100)
        assert total >= 50
        assert {item.collection_key for item in items} >= {
            "grimm",
            "andersen",
            "arabian_nights",
        }
        assert {item.story_id for item in items} >= {
            "three_little_pigs",
            "aladdin_lamp",
            "little_red_cap",
        }
        item = get_story(session, "three_little_pigs")
        assert item is not None
        assert item.system_managed is True
        assert item.approved_version_id
        version = get_version(session, item.approved_version_id)
        assert version is not None
        assert version.source_snapshot_hash
        source = resolve_story_library_source(session, "three_little_pigs")
        assert source is not None
        assert source.source_version == version.version_id
        assert source.source_beats[0].beat_id == "leave_home"
