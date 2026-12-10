from pathlib import Path

from taletoon.db.models import ModelSetting
from taletoon.db.session import session_scope


def test_session_scope_creates_tables_and_commits(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'taletoon.db'}"

    with session_scope(database_url) as session:
        session.add(ModelSetting(model_type="text", provider="openai_compatible", model_name="m", enabled=True))

    with session_scope(database_url) as session:
        assert session.query(ModelSetting).count() == 1
