"""Jira DC Automation 룰 조회·검색, 끄기/원복 (REST API)"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo 루트 (env, common)
from common.cli import run_app  # noqa: E402

# (메뉴 이름, 스크립트 파일[, 기본 인자 목록]) - 위에서부터 실행 순서대로 적어 주세요.
MENU = [
    ("Automation 룰 키워드 검색 (REST API)", "search_rules.py"),
    ("전체 Automation 룰 JSON 백업 (REST API)", "search_rules.py", ["--export-only"]),
    ("projects 파일 대상 룰 끄기(OFF) + 스냅샷 / 원복(ON)", "toggle_rules.py"),
]

if __name__ == "__main__":
    run_app(__doc__, MENU, __file__)
