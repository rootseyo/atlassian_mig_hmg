"""Rich Filter / Dashboard 추출·준비"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo 루트 (env, common)
from common.cli import run_app  # noqa: E402

# (메뉴 이름, 스크립트 경로[, 기본 인자 목록]) — 순서 = 화면에 보이는 순서
MENU = [
    ("CWTRACK, UPDATECARE 등 대상 프로젝트의 Rich Filter / Dashboard / Filter ID ...", "export_richfilter_prep.py"),
    ("지정한 Rich Filter ID 목록을 사용하는 Jira Dashboard 목록 추출 스크립트.", "extract_rf_dashboards.py"),
    ("Confluence 프로젝트 목록으로 rich-filter SQL의 프로젝트 키를 갱신한다.", "update_rich_filter_sql_projects.py"),
]

if __name__ == "__main__":
    run_app(__doc__, MENU, __file__)
