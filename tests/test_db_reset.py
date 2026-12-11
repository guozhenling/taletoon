from datetime import datetime
import sqlite3

import pytest
from sqlalchemy import create_engine, inspect

from taletoon.db.reset import main, reset_database, sqlite_path


def test_reset_moves_old_data_to_backup_and_creates_empty_schema(tmp_path) -> None:
    db = tmp_path / "work" / "app.db"
    db.parent.mkdir()
    url = f"sqlite+pysqlite:///{db}"
    with sqlite3.connect(db) as old:
        old.execute("create table leftover (id integer)")
    db.with_name("app.db-wal").write_bytes(b"")
    generated = tmp_path / "outputs"
    generated.mkdir(parents=True)
    (generated / "old.png").write_bytes(b"x")

    backup = reset_database(url, root=tmp_path, now=datetime(2026, 12, 12, 9, 30))

    assert backup == tmp_path / "work" / "backups" / "20261212-093000"
    assert (backup / "app.db").exists() and (backup / "app.db-wal").exists()
    assert (backup / generated.name / "old.png").exists()
    assert generated.is_dir() and not any(generated.iterdir())
    tables = inspect(create_engine(url)).get_table_names()
    assert tables and "leftover" not in tables  # fresh schema


def test_reset_with_nothing_to_move_returns_none(tmp_path) -> None:
    url = f"sqlite+pysqlite:///{tmp_path / 'work' / 'new.db'}"
    assert reset_database(url, root=tmp_path) is None
    assert (tmp_path / "work" / "new.db").exists()


def test_reset_refuses_non_sqlite_databases() -> None:
    with pytest.raises(ValueError):
        sqlite_path("postgresql://user@host/db")


def test_reset_cli_asks_before_moving_anything(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "sqlite+pysqlite:///./work/app.db")
    monkeypatch.setattr("builtins.input", lambda _prompt: "n")
    assert main([]) == 1
    assert not (tmp_path / "work").exists()
