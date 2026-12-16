"""JEditor 본문 → ADF 변환·이관"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo 루트 (env, common)
from common.cli import run_app  # noqa: E402

# (메뉴 이름, 스크립트 경로[, 기본 인자 목록]) — 순서 = 화면에 보이는 순서
MENU = [
    ("Step 1. SQL 쿼리의 프로젝트 필터 갱신 (data/projects.txt)", "step1_update_sql_projects.py"),
    ("Step 2. SQL 실행 → data.html 생성", "step2_query_runner.py"),
    ("Step 3. data.html 분석", "step3_analyze_data_html.py"),
    ("Step 4. ADF 변환·반영 (이관 당일)", "step4_convert_adf.py"),
    ("Step 5. JEditor 템플릿 점검", "step5_check_jeditor_templates_sql.py"),
    ("단일 이슈 Step 1~4 파이프라인", "pipeline_single_issue.py"),
    ("perf.jsonl(convert_adf.py 성능 진단 로그)을 붙여넣기 쉬운 텍스트로 요약한다.", "analyze_perf.py"),
    ("Jira Cloud 이슈와 조회 계정을 GET 요청으로 확인한다.", "check_cloud_issue.py"),
    ("Migrate data.html source rows (HTML/Jira wiki/Markdown + attachment...", "convert_adf.py"),
    ("Jira DC 이슈를 REST API로 직접 조회해 Cloud ADF로 변환·반영하는 유틸리티.", "convert_adf_dc.py"),
    ("Interactively convert one Jira Cloud issue field containing HTML to...", "convert_issue_html_to_adf.py"),
    ("Convert an HTML file or standard input to Jira wiki text for copying.", "html_to_jira_wiki.py"),
    ("High-Performance, Ultra-Low-Memory Dashboard Generator for 1GB+ Que...", "make_default_values_dashboard.py"),
    ("step4 스냅숏이 없을 때: Jira Cloud 변경 기록(History)으로 step4 이전 description 을...", "restore_from_history.py"),
    ("step4(convert_adf.py) 실행 전 Cloud 값으로 이슈 필드(기본: description)를 되돌린다.", "restore_step4_backup.py"),
    ("Collect complete DefaultValue and renderer metadata before Step 5.", "run_default_values.py"),
    ("Jira Cloud 이슈 필드의 잔여 HTML 검사. 기본은 조회 전용이며 --real-run 지정 시 변환 후 저장한다.", "scan_cloud_html.py"),
    ("Cloud 여러 줄 사용자 정의 필드 설정과 값을 프로젝트별 최근 생성 이슈 최대 1,000건으로 점검한다.", "scan_cloud_renderer.py"),
    ("JCMA 이관 후 Cloud 에서 표/서식이 깨진 이슈를 DC 원문과 비교해 한 번에 찾는 읽기 전용 검사기.", "scan_wiki_loss.py"),
    ("Run the six DC screen verification SELECTs in one DB session and re...", "verify_create_screen_assignment.py"),
    ("작업 폴더의 불필요한 파일/폴더 정리 (보안: 이슈 데이터가 든 산출물을 남기지 않기).", "cleanup_workspace.py"),
]

if __name__ == "__main__":
    run_app(__doc__, MENU, __file__)
