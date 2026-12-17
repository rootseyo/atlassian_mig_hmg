#!/usr/bin/env python3
"""파일을 '저장소 안 경로 그대로' 묶어 보내기 — 받는 쪽은 sync 로 제자리에 넣습니다.

send_file 은 파일 이름만 올려서 받는 쪽에서 폴더를 알 수 없고, 이름이 같으면(main.py 등) 덮어씁니다.
send 는 고른 파일을 sync_<시각>.zip 하나로 묶어(경로 + 지운 파일 목록 포함) 페이지에 첨부합니다.

    python main.py send apps/verification/migrated_suffix_scan.py apps/automation/   # 파일·폴더
    python main.py send --changed              # git 기준 커밋 안 된 수정·새 파일·삭제
    python main.py send --since origin/main    # 그 커밋 이후 바뀐 파일 전부 (+ 커밋 안 된 것)
    python main.py send --all                  # 저장소 전체
    python main.py send --changed --no-upload  # 묶기만 (local/bundle/ 에 저장)

받는 쪽:  python main.py sync

env·auth.py·output/·local/·.gitignore 대상은 넣지 않고, 토큰처럼 보이는 문자열이 있으면 멈춥니다.
인자 없이 실행하면 대화형으로 물어봅니다.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pack_repo as pk  # noqa: E402  (ROOT, 파일 목록·토큰 검사·zip 만들기)
from common.cli import confirm, is_interactive, prompt_menu, prompt_value  # noqa: E402

ROOT = pk.ROOT
OUT_DIR = pk.DEFAULT_OUT


def allowed(rel: str) -> bool:
    return not pk.NEVER.search(rel) or bool(pk.NEVER_OK.search(rel))


def repo_files() -> set[str]:
    files, _ = pk.list_files(committed_only=False)
    return set(files)


def from_paths(paths: Sequence[str]) -> list[str]:
    """파일·폴더 인자 → 저장소 기준 경로. 폴더는 그 아래의 (git 기준) 파일 전부."""
    pool = repo_files()
    out: set[str] = set()
    for raw in paths:
        p = Path(raw).expanduser()
        p = (p if p.is_absolute() else Path.cwd() / p).resolve()
        try:
            rel = p.relative_to(ROOT).as_posix()
        except ValueError:
            raise SystemExit(f"[오류] 저장소 밖 경로입니다: {raw}")
        if p.is_dir():
            prefix = "" if rel == "." else rel.rstrip("/") + "/"
            hit = {f for f in pool if f.startswith(prefix)}
            if not hit:
                print(f"  (경고) 폴더에 보낼 파일이 없습니다: {rel}")
            out |= hit
        elif p.is_file():
            if not allowed(rel):
                raise SystemExit(f"[오류] 접속 정보 파일은 보낼 수 없습니다: {rel}")
            if rel not in pool:
                print(f"  (주의) .gitignore 대상이지만 직접 지정해서 넣습니다: {rel}")
            out.add(rel)
        else:
            raise SystemExit(f"[오류] 없는 파일입니다: {raw}")
    return sorted(out)


def _git(*args: str) -> str:
    return pk.git(*args)


def from_git(since: str | None) -> tuple[list[str], list[str]]:
    """(보낼 파일, 지울 파일). since 가 없으면 커밋 안 된 변경만."""
    changed: set[str] = set()
    deleted: set[str] = set()
    if since:
        try:
            out = _git("diff", "--name-status", "-z", "-M", since)
        except subprocess.CalledProcessError:
            raise SystemExit(f"[오류] git 기준점을 찾을 수 없습니다: {since}")
        parts = [x for x in out.split("\0") if x]
        i = 0
        while i < len(parts):
            st = parts[i]
            if st[0] in "RC":
                old, new = parts[i + 1], parts[i + 2]
                i += 3
                if st[0] == "R":
                    deleted.add(old)
                changed.add(new)
                continue
            path = parts[i + 1]
            i += 2
            (deleted if st[0] == "D" else changed).add(path)
    out = _git("status", "--porcelain=v1", "-z", "--untracked-files=all")
    parts = [x for x in out.split("\0") if x]
    i = 0
    while i < len(parts):
        entry = parts[i]
        code, path = entry[:2], entry[3:]
        i += 1
        if code[0] in "RC":  # 다음 항목이 원래 경로
            deleted.add(parts[i])
            i += 1
        if "D" in code:
            deleted.add(path)
            changed.discard(path)
        else:
            changed.add(path)
    files = sorted(f for f in changed if (ROOT / f).is_file() and allowed(f) and f in repo_files())
    deleted = sorted(d for d in deleted - set(files) if not (ROOT / d).exists() and allowed(d))
    return files, deleted


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="*", help="보낼 파일·폴더 (저장소 안)")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--changed", action="store_true", help="커밋 안 된 수정·새 파일·삭제")
    g.add_argument("--since", metavar="REF", help="REF 이후 바뀐 파일 전부 (예: origin/main, 커밋 해시)")
    g.add_argument("--all", action="store_true", help="저장소 전체 (받는 쪽 설치·전체 갱신)")
    ap.add_argument("--no-upload", action="store_true", help="묶기만 하고 올리지 않음")
    ap.add_argument("--page-id", help="보낼 페이지 ID (기본: send_file.py 의 기본 페이지)")
    ap.add_argument("--force", action="store_true", help="토큰처럼 보이는 문자열이 있어도 진행 (권장 안 함)")
    ap.add_argument("--yes", "-y", action="store_true", help="확인 없이 진행")
    return ap


def wizard(args: argparse.Namespace) -> argparse.Namespace:
    print("\n=== send: 저장소 경로 그대로 묶어 보내기 ===")
    i = prompt_menu("무엇을 보낼까요?", ["커밋 안 된 변경 (--changed)", "특정 커밋 이후 변경 (--since)",
                                      "파일·폴더 직접 지정", "저장소 전체 (--all)"], 0)
    if i == 0:
        args.changed = True
    elif i == 1:
        args.since = prompt_value("기준 (브랜치·커밋)", "origin/main", required=True)
    elif i == 2:
        args.paths = prompt_value("보낼 경로 (공백으로 구분)", None, required=True).split()
    else:
        args.all = True
    return args


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    interactive = argv is None and is_interactive()
    if interactive and not (args.paths or args.changed or args.since or args.all):
        args = wizard(args)
    if not (args.paths or args.changed or args.since or args.all):
        parser.error("보낼 파일·폴더, 또는 --changed / --since / --all 중 하나가 필요합니다")
    if args.paths and (args.changed or args.since or args.all):
        parser.error("경로와 --changed/--since/--all 은 같이 쓸 수 없습니다")

    deleted: list[str] = []
    kind = "partial"
    if args.all:
        files, _ = pk.list_files(committed_only=False)
        deleted = pk.deleted_in_history(files)
        kind = "full"
    elif args.changed or args.since:
        files, deleted = from_git(args.since)
    else:
        files = from_paths(args.paths)
    if not files and not deleted:
        print("보낼 파일이 없습니다.")
        return 0

    info = pk.repo_info(0)
    print(f"\n저장소: {ROOT}  ({info['branch']} @ {info['commit']})")
    print(f"보낼 파일 {len(files)}개" + (f", 받는 쪽에서 지울 파일 {len(deleted)}개" if deleted else "")
          + ("  [저장소 전체]" if kind == "full" else ""))
    if kind == "partial":
        for f in files[:40]:
            print(f"   + {f}")
        if len(files) > 40:
            print(f"   ... 외 {len(files) - 40}개")
        for d in deleted:
            print(f"   - {d}")

    hits = pk.scan_secrets(files)
    if hits:
        print("\n[중단] 접속 정보로 보이는 문자열이 있습니다:")
        for f, label in hits:
            print(f"   ! {f}  ({label})")
        if not args.force:
            print("코드에서 지우고 env 로 옮긴 뒤 다시 실행하세요. (정말 보내야 하면 --force)")
            return 2

    if interactive and not args.yes and not confirm("이대로 묶어서 보낼까요?" if not args.no_upload else "묶을까요?"):
        return 1
    name = f"sync_{datetime.now():%Y%m%d_%H%M%S}" + ("_full" if kind == "full" else "") + ".zip"
    out = pk.build_zip(files, OUT_DIR / name, info, kind=kind, deleted=deleted)
    print(f"\n묶음: {out}  ({out.stat().st_size / 1024:.0f} KB)")
    if args.no_upload:
        print("올리지 않았습니다 (--no-upload). 받는 쪽에서는 python main.py sync <zip경로> 로 적용할 수 있습니다.")
        return 0
    pk.send(out, args.page_id)
    print("\n받는 쪽에서:  python main.py sync")
    return 0


if __name__ == "__main__":
    sys.exit(main())
