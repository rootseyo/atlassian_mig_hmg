"""Jira DC → Cloud 그룹 멤버 동기화"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo 루트 (env, common)
from common.cli import run_app  # noqa: E402

# (메뉴 이름, 스크립트 경로[, 기본 인자 목록]) — 순서 = 화면에 보이는 순서
MENU = [
    ("Sync Jira DC group members (matched by email) to identical Jira Clo...", "sync_group_members.py"),
]

if __name__ == "__main__":
    run_app(__doc__, MENU, __file__)
