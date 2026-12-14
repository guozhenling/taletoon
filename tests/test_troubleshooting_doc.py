"""docs/TROUBLESHOOTING.md is generated from the issue catalog and must stay current."""

from __future__ import annotations

from pathlib import Path
import re

from taletoon.workbench import troubleshooting_doc

CATALOG = Path(troubleshooting_doc.__file__).with_name("issue_catalog.py")


def test_every_issue_in_the_catalog_has_an_example() -> None:
    codes = set(re.findall(r'_issue\(\s*"([a-z_]+)"', CATALOG.read_text()))
    assert codes, "no issue codes found in the catalog"
    assert codes == {code for code, _message, _kwargs in troubleshooting_doc.EXAMPLES}


def test_the_document_is_up_to_date() -> None:
    expected = troubleshooting_doc.build_markdown()
    actual = troubleshooting_doc.DOC_PATH.read_text(encoding="utf-8")
    assert actual == expected, "run: python -m taletoon.workbench.troubleshooting_doc --write"
