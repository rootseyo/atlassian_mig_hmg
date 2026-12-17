"""JCMA 이관 후 검증 (중복 Entity 등, 조회 전용)"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo 루트 (env, common)
from common.cli import run_app  # noqa: E402

# (메뉴 이름, 스크립트 경로[, 기본 인자 목록]) — 순서 = 화면에 보이는 순서
# 검증 항목이 늘어나면 여기에 추가합니다.
MENU = [
    ("중복 Entity((migrated)) 추출 - Wave 대상 프로젝트 연결분 12개 항목", "duplicate_entities.py"),
    ("Migrated 접미사 스캔 - 사이트 전체 15개 유형(Custom Field·Priority Scheme 포함) (통합 후보·설명 마커)", "migrated_suffix_scan.py"),
    ("Wave2 중복 Entity 검증 페이지 채우기 (스캔·ID 매핑·Post-migration 리포트 → 건수·상세 목록)", "fill_entity_page.py"),
]

if __name__ == "__main__":
    run_app(__doc__, MENU, __file__)
