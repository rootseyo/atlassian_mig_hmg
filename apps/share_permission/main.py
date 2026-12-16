"""대시보드·필터 공유 권한 추출·관리"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo 루트 (env, common)
from common.cli import run_app  # noqa: E402

# (메뉴 이름, 스크립트 경로[, 기본 인자 목록]) — 순서 = 화면에 보이는 순서
MENU = [
    ("Jira DC 대시보드/필터 프로젝트 공유 권한(sharepermissions) 누락 항목 추출 및", "extract_missing_share_permissions.py"),
    ("Jira DC / Jira Cloud 대시보드 및 필터 프로젝트 공유 권한 대화형 관리 CLI.", "manage_share_permissions.py"),
]

if __name__ == "__main__":
    run_app(__doc__, MENU, __file__)
