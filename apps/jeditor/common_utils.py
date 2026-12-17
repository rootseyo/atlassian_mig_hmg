"""Shared environment, formatting, and JSON helpers for JEditor migration tools."""
from __future__ import annotations
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(next(_p for _p in _Path(__file__).resolve().parents if (_p / "env.py").is_file())))
import env as _env  # noqa: E402  접속 정보는 루트 .env 하나 (env.py 가 os.environ 에 올림)

import json
import os
from pathlib import Path


def load_env_file(
    base_dir: Path,
    *,
    candidates: tuple[str, ...] = ("env", ".env"),
    override: bool = False,
) -> Path | None:
    """저장소 루트 .env 를 os.environ 에 올립니다 (env.py). base_dir·candidates 는 예전 호출 호환용."""
    return _env.load_file(override=override)


def get_db_config_from_env() -> dict[str, str | int]:
    """Extract Jira MySQL DB connection settings from environment variables."""
    def _clean(name: str, default: str = "") -> str:
        return os.getenv(name, default).strip().strip('"').strip("'")

    try:
        port = int(_clean("JIRA_DB_PORT", "3306"))
    except ValueError:
        port = 3306

    return {
        "host": _clean("JIRA_DB_HOST"),
        "port": port,
        "user": _clean("JIRA_DB_USER"),
        "password": _clean("JIRA_DB_PASSWORD"),
        "database": _clean("JIRA_DB_NAME"),
    }


def format_duration(seconds: float | None) -> str:
    """Format elapsed seconds into a human-readable Korean duration string."""
    if seconds is None or seconds < 0:
        return "0.00초"
    if seconds < 60:
        return f"{seconds:.2f}초"
    minutes = int(seconds // 60)
    rem_seconds = seconds % 60
    if minutes < 60:
        return f"{minutes:02d}분 {rem_seconds:04.1f}초 ({seconds:.2f}초)"
    hours = int(minutes // 60)
    rem_minutes = minutes % 60
    return f"{hours:02d}시간 {rem_minutes:02d}분 {rem_seconds:02.0f}초 ({seconds:.2f}초)"


def format_size(size_bytes: int | float, *, precision: int = 2) -> str:
    """Format byte count into a human-readable size string."""
    value = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(value) < 1024.0:
            return f"{value:.{precision}f} {unit}"
        value /= 1024.0
    return f"{value:.{precision}f} PB"


def save_json(path: Path | str, data: object) -> None:
    """Write JSON data with UTF-8 encoding and 2-space indentation."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
