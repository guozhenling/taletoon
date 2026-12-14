import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_run_web_script_bootstraps_local_environment() -> None:
    body = (ROOT / "run-web.sh").read_text(encoding="utf-8")

    assert 'cp "$ROOT_DIR/.env.example" "$ENV_FILE"' in body
    assert 'PORT="${PORT:-8000}"' in body
    assert 'APP_URL="${APP_URL:-http://127.0.0.1:${PORT}/}"' in body
    # auto-reload restarts the server on `git pull` and interrupts productions: --dev only
    assert 'uvicorn taletoon.api.main:app --port "$PORT" ${RELOAD_ARGS[@]+"${RELOAD_ARGS[@]}"}' in body
    assert "--dev) RELOAD_ARGS=(--reload --reload-dir src)" in body
    assert "RELOAD_ARGS=()" in body
    assert os.access(ROOT / "run-web.sh", os.X_OK), "README says ./run-web.sh; keep the executable bit"
    assert "--reload-dir outputs" not in body


def test_env_example_uses_local_sqlite_default() -> None:
    body = (ROOT / ".env.example").read_text(encoding="utf-8")

    assert "DATABASE_URL=sqlite+pysqlite:///./work/taletoon.db" in body
