"""작업 공유 Confluence 페이지 갱신 (Automation / BigGantt / JEditor 표)"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo 루트 (env, common)
from common.cli import run_app  # noqa: E402

# (메뉴 이름, 스크립트 경로[, 기본 인자 목록]) — 순서 = 화면에 보이는 순서
MENU = [
    ("Automation 이관 대상 페이지에 규칙 생성일 컬럼 추가", "update_automation_page.py"),
    ("BigGantt 이관 대상 페이지 갱신", "update_biggantt_page.py"),
    ("JEditor 이관 대상 페이지 갱신", "update_jeditor_page.py"),
    ("BigGantt Box 상세 목록에 Box ID 댓글 추가", "add_box_id_comment.py"),
]

if __name__ == "__main__":
    run_app(__doc__, MENU, __file__)
