"""개발 도구 (env 웹 편집기, 보안 스캔)"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo 루트 (env, common)
from common.cli import run_app  # noqa: E402

# (메뉴 이름, 스크립트 경로[, 기본 인자 목록]) — 순서 = 화면에 보이는 순서
MENU = [
    ("예전 env/.env/auth.py → 루트 env 하나로 합치기 (운영환경 이전용)", "migrate_env.py"),
    ("Enterprise B2B Web-based .env Manager", "env_manager.py"),
    ("Cross-platform Security & Privacy Scanner (macOS / Windows)", "security_scan.py"),
]

if __name__ == "__main__":
    run_app(__doc__, MENU, __file__)
