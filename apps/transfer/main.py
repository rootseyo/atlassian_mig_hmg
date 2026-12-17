"""파일·텍스트 전송 (로컬 ↔ 테스트 환경, Confluence 첨부/댓글 경유)"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo 루트 (env, common)
import env  # noqa: E402
from common.cli import run_app  # noqa: E402

# (메뉴 이름, 스크립트 경로[, 기본 인자 목록]) — 순서 = 화면에 보이는 순서
# 파일 경로는 저장소 루트 기준으로 받습니다 (예: apps/jeditor/convert_adf.py)
MENU = [
    ("send: 경로 그대로 묶어 보내기 (--changed / --since / 파일·폴더 / --all)", "send.py"),
    ("sync: 받은 묶음을 제자리에 적용 (운영·로컬 양쪽)", "sync.py"),
    ("debug: 디버깅 묶음 올리기 (상태·설정 키 이름·로그·결과 파일, 비밀값 가림)", "debug_send.py"),
    ("저장소 통째로 묶기 (zip, --send 로 바로 보내기)", "pack_repo.py"),
    ("저장소 zip 풀기/업데이트 (운영환경, --download 로 받아서 적용)", "unpack_repo.py"),
    ("파일 보내기 (페이지에 첨부)  예) 추가 인자: apps/jeditor/convert_adf.py", "send_file.py"),
    ("파일 받기 — 제자리에 넣기 (묶음은 sync, send_file 파일은 경로대로)", "download.py"),
    ("텍스트 보내기 (댓글)", "send_text.py"),
    ("텍스트 받기 (댓글 출력 후 삭제)", "receive_text.py"),
    ("댓글 조회·삭제", "cat_comments.py"),
]

if __name__ == "__main__":
    run_app(__doc__, MENU, __file__, cwd=env.ROOT)
