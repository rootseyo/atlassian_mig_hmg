"""Announcer - Jira/Confluence 공지 배너 생성·수정·삭제"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo 루트 (env, common)
from common.cli import run_app  # noqa: E402

# (메뉴 이름, 스크립트 경로[, 기본 인자 목록]) — 순서 = 화면에 보이는 순서
MENU = [
    ("Announcer for Jira / Confluence - project.txt 기반 벌크 생성 스크립트", "announcer_by_projects.py"),
    ("Jira / Confluence Announcer - 전체 알림 삭제 스크립트", "delete_all_notifications.py"),
    ("Jira / Confluence Announcer - ID 범위 기반 알림 삭제 스크립트", "delete_notifications_by_id.py"),
    ("Announcer for Jira / Confluence - 제목 조건 기반 알림 내용 최신화 (Update) 스크립트", "update_notifications_by_title.py"),
]

if __name__ == "__main__":
    run_app(__doc__, MENU, __file__)
