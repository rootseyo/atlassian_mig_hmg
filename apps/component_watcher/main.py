"""Component Watcher 설정 스캔·이관·검증"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo 루트 (env, common)
from common.cli import run_app  # noqa: E402

# (메뉴 이름, 스크립트 경로[, 기본 인자 목록]) — 순서 = 화면에 보이는 순서
MENU = [
    ("Jira DC Component Watcher 단일 파일 스캔 및 마이그레이션 도구 (Python 3.10+).", "migrate.py"),
    ("Jira DC Component Watcher 단일 파일 스캐너 (Python 3.10+).", "scan_projects.py"),
    ("Jira DC vs Jira Cloud Component Watcher 마이그레이션 검증 CLI 진입점.", "verify_migration.py"),
]

if __name__ == "__main__":
    run_app(__doc__, MENU, __file__)
