"""BigGantt(BigPicture) Box DC → Cloud 이관"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo 루트 (env, common)
from common.cli import run_app  # noqa: E402

# (메뉴 이름, 스크립트 경로[, 기본 인자 목록]) — 순서 = 화면에 보이는 순서
MENU = [
    ("대화형 BigGantt 마이그레이션 실행기 (전체 흐름)", "biggantt.py"),
    ("Step 1. DC Box 추출", "step1_export_dc_boxes.py"),
    ("Step 1. 리포트 생성", "generate_step1_report.py"),
    ("Step 2. Cloud Box 생성", "step2_import_cloud_boxes.py"),
    ("Step 3. 검증 페이지 생성", "step3_generate_verification_page.py"),
    ("Read-only HTML ID mapping and Jira Cloud preflight for one project.", "validate_field_mapping.py"),
    ("Interactive Chrome login followed by reusable Playwright authentica...", "biggantt_browser_auth.py"),
    ("Project field mapping through the observed BigGantt UI, never direc...", "biggantt_field_mapping.py"),
    ("Sequential project batches using the existing guarded Playwright ru...", "biggantt_field_mapping_batch.py"),
    ("Jira Cloud BigGantt Box cleanup / rollback utility.", "delete_cloud_boxes.py"),
    ("[예전 백업 파이프라인] step1_fetch_hierarchy_backup", "backup_pipeline/step1_fetch_hierarchy_backup.py"),
    ("[예전 백업 파이프라인] step2_process_boxes_backup", "backup_pipeline/step2_process_boxes_backup.py"),
    ("[예전 백업 파이프라인] step3_create_boxes_backup", "backup_pipeline/step3_create_boxes_backup.py"),
    ("[예전 백업 파이프라인] step4_expand_tree", "backup_pipeline/step4_expand_tree.py"),
    ("[예전 백업 파이프라인] step5_apply_security", "backup_pipeline/step5_apply_security.py"),
]

if __name__ == "__main__":
    run_app(__doc__, MENU, __file__)
