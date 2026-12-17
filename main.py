#!/usr/bin/env python3
"""Atlassian DC → Cloud 마이그레이션 도구 모음 실행기.

사용법
  python main.py                 앱을 골라 실행 (대화형)
  python main.py <앱>            그 앱의 메뉴로 바로 이동   예) python main.py jeditor
  python main.py <앱> <항목> ...  앱의 항목을 바로 실행      예) python main.py transfer send_file a.py
  python main.py --list          앱 목록
  python main.py --new <앱이름>   apps/_template을 복사해 새 앱 만들기
  python main.py --check         env 파일과 앱 구성 점검
  python main.py send <경로|--changed|--all>   저장소 경로 그대로 묶어 전송 페이지에 올리기
  python main.py sync            전송 페이지의 묶음을 받아 제자리에 적용
  python main.py debug [경로...]  디버깅 묶음(상태·설정 키 이름·로그·결과, 비밀값 가림)을 전송 페이지에 올리기
"""

from __future__ import annotations

import ast
import re
import shutil
import sys
from pathlib import Path

import env
from common.cli import choose, run_script

APPS_DIR = env.APPS_DIR
TEMPLATE = APPS_DIR / "_template"
SHORTCUTS = {"send": APPS_DIR / "transfer" / "send.py", "sync": APPS_DIR / "transfer" / "sync.py",
             "debug": APPS_DIR / "transfer" / "debug_send.py"}


def app_title(main_py: Path) -> str:
    try:
        doc = ast.get_docstring(ast.parse(main_py.read_text(encoding="utf-8")))
    except (SyntaxError, UnicodeDecodeError):
        doc = None
    return doc.strip().splitlines()[0] if doc else ""


def discover() -> list[tuple[str, str, Path]]:
    apps = []
    for d in sorted(APPS_DIR.iterdir()):
        main_py = d / "main.py"
        if d.is_dir() and not d.name.startswith(("_", ".")) and main_py.is_file():
            apps.append((d.name, app_title(main_py), main_py))
    return apps


def print_list(apps) -> None:
    width = max(len(n) for n, _, _ in apps)
    for name, title, _ in apps:
        print(f"  {name:<{width}}  {title}")


def new_app(name: str) -> int:
    if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
        print("앱 이름은 영문 소문자, 숫자, _ 만 쓸 수 있습니다. 예) user_group")
        return 1
    dest = APPS_DIR / name
    if dest.exists():
        print(f"이미 있습니다: {dest.relative_to(env.ROOT)}")
        return 1
    shutil.copytree(TEMPLATE, dest, ignore=shutil.ignore_patterns("__pycache__"))
    for f in dest.rglob("*"):
        if f.is_file() and f.suffix in {".py", ".md"}:
            f.write_text(f.read_text(encoding="utf-8").replace("{{APP_NAME}}", name), encoding="utf-8")
    print(f"만들었습니다: apps/{name}/  → main.py의 설명(docstring)과 MENU를 채워 주세요.")
    return 0


def check(apps) -> int:
    print(f"env 파일: {env.ENV_FILE or '없음 (cp .env.example .env 후 값을 채우세요)'}")
    for key in ("PROJECTS_FILE", "CONFLUENCE_SPACES_FILE"):
        path = getattr(env, key)
        print(f"{key}: {path.relative_to(env.ROOT)} {'OK' if path.is_file() else '없음'}")
    bad = 0
    for name, title, main_py in apps:
        tree = ast.parse(main_py.read_text(encoding="utf-8"))
        scripts = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "MENU" for t in node.targets):
                for elt in getattr(node.value, "elts", []):
                    if isinstance(elt, (ast.Tuple, ast.List)) and len(elt.elts) >= 2 and isinstance(elt.elts[1], ast.Constant):
                        scripts.append(elt.elts[1].value)
        missing = [s for s in scripts if not (main_py.parent / s).is_file()]
        status = "OK" if title and not missing else "확인 필요"
        bad += status != "OK"
        print(f"  [{status}] {name}: 메뉴 {len(scripts)}개" + (f", 없는 파일 {missing}" if missing else "") + ("" if title else ", 설명 없음"))
    return 1 if bad else 0


def main() -> int:
    apps = discover()
    args = sys.argv[1:]

    if args and args[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    if args and args[0] == "--list":
        print_list(apps)
        return 0
    if args and args[0] == "--check":
        return check(apps)
    if args and args[0] == "--new":
        name = args[1] if len(args) > 1 else input("새 앱 이름 (예: user_group)> ").strip()
        return new_app(name)
    if args and args[0] in SHORTCUTS:  # 전송 단축 명령: 지금 폴더 기준으로 경로를 받음
        return run_script(SHORTCUTS[args[0]], args[1:], Path.cwd())
    if args:
        by_name = {n: p for n, _, p in apps}
        if args[0] not in by_name:
            print(f"없는 앱입니다: {args[0]}\n")
            print_list(apps)
            return 1
        main_py = by_name[args[0]]
        return run_script(main_py, args[1:], main_py.parent)

    if not env.ENV_FILE:
        print("※ .env 파일이 없습니다. `cp .env.example .env` 후 값을 채우세요. (필요한 값은 실행 중에 물어봅니다)")
    width = max(len(n) for n, _, _ in apps)
    labels = [f"{n:<{width}}  {t}" for n, t, _ in apps]
    while True:
        idx = choose("Atlassian 마이그레이션 도구 - 앱 선택", labels, back_label="종료")
        if idx is None:
            return 0
        main_py = apps[idx][2]
        run_script(main_py, [], main_py.parent)


if __name__ == "__main__":
    sys.exit(main())
