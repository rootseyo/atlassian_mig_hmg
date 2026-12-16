#!/usr/bin/env python3
"""예시 스크립트: env.py에서 설정을 읽는 방법."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo 루트
import env  # noqa: E402


def main() -> None:
    target = input("대상 환경 (STG/OPS) [STG]> ").strip().upper() or "STG"
    dc = env.jira_dc(target)
    print(f"Jira DC {target}: {dc['url'] or '(env에 URL 없음)'}")
    print(f"대상 프로젝트 {len(env.read_list(env.PROJECTS_FILE))}개 ({env.PROJECTS_FILE.name})")


if __name__ == "__main__":
    main()
