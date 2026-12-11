"""Seeded stories must be exactly one story: boundaries come from the book's TOC."""

import hashlib
import json

import pytest

from taletoon.db.models import StoryLibraryItem, StoryLibraryVersion
from taletoon.db.session import session_scope
from taletoon.story_library.seed_service import SEED_ROOT, seed_public_domain_catalog
from taletoon.story_library.source_text import (
    book_sections,
    extract_story,
    has_blocking_source_issue,
    lint_source_text,
)

MANIFEST = json.loads((SEED_ROOT / "manifest.json").read_text(encoding="utf-8"))


def _snapshot(name: str) -> str:
    return (SEED_ROOT / "snapshots" / name).read_text(encoding="utf-8")


BOOK = """Header
*** START OF THE PROJECT GUTENBERG EBOOK TEST ***

CONTENTS

     The First Tale
     The Story of the Long Title,
       and of Its Second Line
     The Third Tale
     The Fourth Tale



The First Tale

{first}

The Story of the Long Title,
  and of Its Second Line

{second}

The Third Tale

{third}

The Fourth Tale

{fourth}

*** END OF THE PROJECT GUTENBERG EBOOK TEST ***
Licence text about Project Gutenberg.
"""


def _book() -> str:
    return BOOK.format(
        first="Alpha " * 60,
        second="Bravo " * 60,
        third="Charlie " * 60,
        fourth="Delta " * 60,
    )


def test_story_ends_at_the_books_next_story_not_the_next_selected_one():
    text = _book()
    # Selecting tales 1 and 4 must not pull tales 2 and 3 into tale 1.
    first = extract_story(text, "The First Tale")
    assert "Alpha" in first and "Bravo" not in first and "Charlie" not in first
    last = extract_story(text, "The Fourth Tale")
    assert "Delta" in last and "Gutenberg" not in last and "Licence" not in last


def test_wrapped_title_is_matched_and_its_second_line_is_not_body_text():
    body = extract_story(_book(), "The Story of the Long Title")
    assert body.startswith("Bravo") and "Second Line" not in body


def test_book_sections_follow_toc_order():
    assert [section.title for section in book_sections(_book())] == [
        "The First Tale",
        "The Story of the Long Title, and of Its Second Line",
        "The Third Tale",
        "The Fourth Tale",
    ]


def test_every_seeded_edition_is_one_clean_story():
    for collection in MANIFEST["sources"]:
        text = _snapshot(collection["source_file"])
        for _story_id, _zh, title_en in collection["stories"]:
            body = extract_story(text, title_en)
            assert not has_blocking_source_issue(lint_source_text(body)), title_en
            assert len(body) < 100_000, title_en


@pytest.mark.parametrize(
    ("title", "upper_bound"),
    [
        ("The Elves and the Shoemaker", 6_000),  # was 214k: ran on through 12 later tales and the afterword
        ("Rumpelstiltskin", 8_000),  # was 74k: swallowed five tales before Ashputtel
        ("The Story of the Young King of the Black Isles", 8_000),  # was 553k incl. the licence
    ],
)
def test_previously_broken_editions_are_now_short(title, upper_bound):
    collection = next(c for c in MANIFEST["sources"] if any(s[2] == title for s in c["stories"]))
    assert len(extract_story(_snapshot(collection["source_file"]), title)) < upper_bound


def test_lint_flags_boilerplate_toc_and_merged_stories():
    assert has_blocking_source_issue(lint_source_text("Once.\n*** END OF THE PROJECT GUTENBERG EBOOK X ***"))
    assert has_blocking_source_issue(lint_source_text("Intro\nContents\n  A\n  B\n"))
    merged = "\n\n".join(f"The Story of Tale Number {n}\n\nText." for n in range(3))
    assert has_blocking_source_issue(lint_source_text(merged))
    assert lint_source_text("There was once a prince who wanted a real princess.") == []


def test_seeding_repairs_a_stored_broken_edition_once(tmp_path):
    url = f"sqlite+pysqlite:///{tmp_path / 'seed.db'}"
    with session_scope(url) as session:
        seed_public_domain_catalog(session)
    with session_scope(url) as session:
        version = session.query(StoryLibraryVersion).filter_by(story_id="elves_and_shoemaker").one()
        version.full_text = version.full_text + "\n\nTHE JUNIPER-TREE\n\n" + "More text. " * 500
        version.source_snapshot_hash = hashlib.sha256(version.full_text.encode()).hexdigest()
    with session_scope(url) as session:
        seed_public_domain_catalog(session)
        seed_public_domain_catalog(session)  # idempotent
    with session_scope(url) as session:
        item = session.query(StoryLibraryItem).filter_by(story_id="elves_and_shoemaker").one()
        versions = (
            session.query(StoryLibraryVersion)
            .filter_by(story_id="elves_and_shoemaker")
            .order_by(StoryLibraryVersion.version_no)
            .all()
        )
        assert [v.version_no for v in versions] == [1, 2]
        assert item.current_version_id == versions[1].version_id
        assert "JUNIPER" not in versions[1].full_text
        assert item.status == "review_ready"
