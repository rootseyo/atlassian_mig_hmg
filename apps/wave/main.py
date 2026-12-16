"""Wave 대상 관리·마이그레이션 리포트 (Wave0/1/2, JCMA, ID 매핑)"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo 루트 (env, common)
from common.cli import run_app  # noqa: E402

# (메뉴 이름, 스크립트 경로[, 기본 인자 목록]) — 순서 = 화면에 보이는 순서
MENU = [
    ("Wave0 Confluence 스페이스 목록 갱신", "wave_0_confluence_spaces.py"),
    ("Wave1 Confluence 스페이스 목록 갱신", "wave_1_confluence_spaces.py"),
    ("Wave1 Jira 프로젝트 목록 갱신", "wave_1_jira_projects.py"),
    ("Wave2 Confluence 스페이스 목록 갱신", "wave_2_confluence_spaces.py"),
    ("Wave2 Jira 프로젝트 목록 갱신", "wave_2_jira_projects.py"),
    ("Wave2 CSV 갱신 후 페이지에 첨부", "update_wave2_csv_and_attach.py"),
    ("Jira 프로젝트를 제외 목록으로 이동", "move_jira_projects_to_excluded.py"),
    ("내년 제외 프로젝트 이동", "move_excluded_projects_from_next_year.py"),
    ("HMG Confluence 스페이스 이름에 Migration prefix 붙이기", "confluencePrepix_wave2.py"),
    ("ID 매핑 조회 → data/id-mappings.html", "fetch_id_mappings.py"),
    ("JCMA Post-Migration 리포트 다운로드·요약", "fetch_post_migration_report.py"),
    ("Jira 마이그레이션 리포트 생성 (DC → Cloud)", "generate_migration_report.py"),
    ("[Wave2 리포트] 로그 파싱", "wave2_report/generate_report.py"),
    ("[Wave2 리포트] HTML 리포트 생성", "wave2_report/build_html_report.py"),
    ("[Wave2 리포트] Confluence 페이지 갱신", "wave2_report/update_confluence.py"),
]

if __name__ == "__main__":
    run_app(__doc__, MENU, __file__)
