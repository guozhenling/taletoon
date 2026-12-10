from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from taletoon.db.base import Base
from taletoon.db.models import PicturebookAsset
from taletoon.picturebook.comic_asset_repository import RENDERER, comic_asset_metadata, latest_comic_asset


def test_comic_asset_lookup_never_returns_legacy_asset() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            PicturebookAsset(
                asset_id="legacy",
                project_id="project",
                page_id=None,
                asset_type="image",
                path="legacy.png",
                asset_metadata={},
            )
        )
        session.add(
            PicturebookAsset(
                asset_id="comic",
                project_id="project",
                page_id=None,
                asset_type="image",
                path="comic.png",
                asset_metadata=comic_asset_metadata(
                    adaptation_id="adaptation", visual_version_id="visual", comic_page_id="page"
                ),
            )
        )
        session.commit()
        found = latest_comic_asset(
            session,
            project_id="project",
            asset_type="image",
            adaptation_id="adaptation",
            visual_version_id="visual",
            comic_page_id="page",
        )
        assert found is not None and found.asset_id == "comic"
        assert found.asset_metadata["renderer"] == RENDERER
