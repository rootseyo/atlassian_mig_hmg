"""Jira 프로젝트 사전 분석·통계 (사용량, 리드 이력, Status 비교)"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo 루트 (env, common)
from common.cli import run_app  # noqa: E402

# (메뉴 이름, 스크립트 경로[, 기본 인자 목록]) — 순서 = 화면에 보이는 순서
MENU = [
    ("DC 프로젝트 이관 사전 조사 (CWTRACK, UPDATECARE 등)", "analyze_dc_projects.py"),
    ("프로젝트 사용량 리포트 (MySQL)", "jira_project_usage_report.py"),
    ("프로젝트 리드 변경 이력 리포트 (MySQL Audit)", "jira_lead_history_report.py"),
    ("리드 이력 없는 잔여 20개 프로젝트 점검", "check_remaining_20_lead_history.py"),
    ("프로젝트 마지막 업데이트일 추출", "get_jira_last_update.py"),
    ("프로젝트별 이슈 수 집계", "jira_issue_counter.py"),
    ("이슈 필드 조회", "get_issue_fields.py"),
    ("DC ↔ Cloud Status·Issue Type 건수 비교", "compare_status_issuetype.py"),
]

if __name__ == "__main__":
    run_app(__doc__, MENU, __file__)
