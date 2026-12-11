"""Start over with an empty local database.

    python -m taletoon.db.reset            # asks for confirmation
    python -m taletoon.db.reset --yes      # no prompt
    ./run-web.sh --reset-db           # reset, then start the app

Nothing is deleted: the SQLite file (with its -wal/-shm companions) and the
generated files that pointed into it are moved to ``work/backups/<timestamp>/``.
The schema is then created fresh; built-in seed data is added again the next
time the app starts. Only SQLite URLs are supported.
"""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
import shutil
import sys

from sqlalchemy.engine import make_url

from taletoon.config import Settings
from taletoon.db import models as _models  # noqa: F401  (registers tables)
from taletoon.db.session import session_scope

GENERATED_DIRS = ("outputs",)


def sqlite_path(database_url: str) -> Path:
    url = make_url(database_url)
    if not url.drivername.startswith("sqlite") or not url.database or url.database == ":memory:":
        raise ValueError(f"只支持重置本地 SQLite 数据库，当前是：{url.drivername}")
    return Path(url.database)


def reset_database(database_url: str, *, root: Path = Path("."), now: datetime | None = None) -> Path | None:
    """Move the database and generated files aside, then create an empty schema.

    Returns the backup folder, or None when there was nothing to move.
    """
    db_path = sqlite_path(database_url)
    if not db_path.is_absolute():
        db_path = root / db_path
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    backup = root / "work" / "backups" / stamp
    moved = False
    candidates = [db_path, db_path.with_name(db_path.name + "-wal"), db_path.with_name(db_path.name + "-shm")]
    candidates += [root / name for name in GENERATED_DIRS]
    for path in candidates:
        if not path.exists():
            continue
        backup.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(backup / path.name))
        moved = True
    for name in GENERATED_DIRS:
        (root / name).mkdir(parents=True, exist_ok=True)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with session_scope(f"sqlite+pysqlite:///{db_path}"):
        pass  # session_scope creates the schema
    return backup if moved else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="清空本地数据库（旧数据移入 work/backups/）")
    parser.add_argument("--yes", action="store_true", help="不再询问，直接重置")
    args = parser.parse_args(argv)
    database_url = Settings().database_url
    try:
        db_path = sqlite_path(database_url)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    if not args.yes:
        answer = input(f"将把 {db_path} 和生成文件移入 work/backups/ 并新建空库，继续？[y/N] ")
        if answer.strip().lower() not in {"y", "yes"}:
            print("已取消。")
            return 1
    backup = reset_database(database_url)
    print(f"已新建空数据库：{db_path}")
    print(f"旧数据已备份到：{backup}" if backup else "没有旧数据需要备份。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
