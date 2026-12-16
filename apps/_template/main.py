"""{{APP_NAME}} - 한 줄 설명을 여기에 적으세요 (루트 메뉴에 표시됩니다)"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo 루트 (env, common)
from common.cli import run_app  # noqa: E402

# (메뉴 이름, 스크립트 파일[, 기본 인자 목록])  - 위에서부터 실행 순서대로 적어 주세요.
MENU = [
    ("예시 스크립트", "example.py"),
]

if __name__ == "__main__":
    run_app(__doc__, MENU, __file__)
