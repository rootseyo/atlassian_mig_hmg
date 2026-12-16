"""Exalate 설정 보안점검·Cloud 전환 문서"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo 루트 (env, common)
from common.cli import run_app  # noqa: E402

# (메뉴 이름, 스크립트 경로[, 기본 인자 목록]) — 순서 = 화면에 보이는 순서
MENU = [
    ("Exalate Configuration Security Audit Tool for Jira Data Center.", "audit.py"),
    ("Add an interactive project-key migration filter to a DBeaver HTML e...", "build_filterable_exalate_html.py"),
    ("Exalate communication-server security evidence collector.", "exalate_security_evidence.py"),
    ("Generate an active connection report with INCOMING_PROCESSOR commen...", "report_active_connections.py"),
    ("테스트/운영 환경에서 실행. 자격증명은 저장소 루트의 env 파일(CONF_*)에서 읽는다.", "update_project_classification.py"),
]

if __name__ == "__main__":
    run_app(__doc__, MENU, __file__)
