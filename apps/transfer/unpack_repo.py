#!/usr/bin/env python3
"""pack_repo 로 만든 저장소 zip 풀기 — 운영환경에서 실행 (표준 라이브러리만 사용).

  python hmg_repo.zip                         # zip 을 바로 실행 (처음 설치할 때)
  python hmg_repo.zip --dest D:\\atlassian_mig_hmg
  python apps/transfer/unpack_repo.py hmg_repo.zip            # 이미 설치된 폴더에 업데이트
  python apps/transfer/unpack_repo.py --download               # 페이지에서 hmg_repo.zip 받고 바로 적용

  * env · .env · auth.py · output/ · local/ · input/ 은 절대 덮어쓰거나 지우지 않습니다.
  * 바뀌는 파일은 먼저 local/backup_repo/<시각>.zip 으로 백업합니다.
  * 저장소에서 지운 파일(묶음의 삭제 목록)과 이전 설치에 있었는데 새 버전에 없는 파일은 백업 후 지웁니다
    (--keep-removed 면 남김).
  * 기본은 미리보기 없이 확인 후 적용. --yes 면 묻지 않음, --dry-run 이면 바꾸지 않음.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Sequence

MANIFEST = "REPO_MANIFEST.json"
DEFAULT_NAME = "hmg_repo.zip"
PROTECTED_NAMES = {"env", ".env", "auth.py"}
PROTECTED_DIRS = {"output", "local", "input", ".git", "venv", ".venv", "__pycache__"}
SKIP_IN_ZIP = {"__main__.py", MANIFEST}


def is_protected(rel: str) -> bool:
    parts = PurePosixPath(rel).parts
    name = parts[-1]
    if name in PROTECTED_NAMES or name.startswith(".env.") or name.endswith(".bak"):
        return True
    return any(p in PROTECTED_DIRS for p in parts[:-1])


def safe_rel(name: str) -> str | None:
    """zip 안 경로가 폴더 밖으로 나가지 않는지 확인."""
    p = PurePosixPath(name.replace("\\", "/"))
    if p.is_absolute() or ".." in p.parts or not p.parts or ":" in p.parts[0]:
        return None
    return str(p)


def sha1(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def zip_meta(zf: zipfile.ZipFile) -> dict:
    return json.loads(zf.read(MANIFEST)) if MANIFEST in zf.namelist() else {}


def plan(zf: zipfile.ZipFile, dest: Path) -> dict[str, list[str]]:
    """removed = 묶음의 삭제 목록(저장소에서 지운 파일) + (전체 묶음이면) 이전 설치 기록엔 있는데 새 버전에 없는 파일."""
    new, changed, same, protected, unsafe = [], [], [], [], []
    for info in zf.infolist():
        if info.is_dir() or info.filename in SKIP_IN_ZIP:
            continue
        rel = safe_rel(info.filename)
        if rel is None:
            unsafe.append(info.filename)
            continue
        if is_protected(rel):
            protected.append(rel)
            continue
        target = dest / rel
        if not target.exists():
            new.append(rel)
        elif sha1(target.read_bytes()) != sha1(zf.read(info)):
            changed.append(rel)
        else:
            same.append(rel)
    meta = zip_meta(zf)
    listed = {r for r in (safe_rel(f) for f in meta.get("deleted", [])) if r}
    if meta.get("kind") != "partial":  # 전체 묶음: 이전 설치 기록에 있었는데 새 버전에 없는 파일도
        files = {r for r in (safe_rel(i.filename) for i in zf.infolist()) if r}
        listed |= {f for f in read_manifest(dest).get("files", []) if f not in files}
    removed = sorted(f for f in listed if (dest / f).is_file() and not is_protected(f))
    return {"new": new, "changed": changed, "same": same, "protected": protected, "unsafe": unsafe,
            "removed": removed}


def read_manifest(dest: Path) -> dict:
    p = dest / MANIFEST
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def backup(dest: Path, rels: Sequence[str]) -> Path | None:
    rels = [r for r in rels if (dest / r).is_file()]
    if not rels:
        return None
    folder = dest / "local" / "backup_repo"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = f"{datetime.now():%Y%m%d_%H%M%S}"
    out, n = folder / f"{stamp}.zip", 1
    while out.exists():  # 같은 초에 여러 번 적용해도 덮어쓰지 않게
        n += 1
        out = folder / f"{stamp}_{n}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for r in rels:
            z.write(dest / r, r)
    return out


def remove_empty_dirs(dest: Path, removed: Sequence[str]) -> None:
    """파일을 지운 뒤 비었거나 __pycache__ 만 남은 폴더를 정리 (저장소 루트까지는 올라가지 않음)."""
    import shutil
    dirs = sorted({(dest / r).parent for r in removed}, key=lambda d: len(d.parts), reverse=True)
    for d in dirs:
        while d != dest and dest in d.parents and d.is_dir():
            left = [c for c in d.iterdir()]
            if left and all(c.name == "__pycache__" and c.is_dir() for c in left):
                for c in left:
                    shutil.rmtree(c, ignore_errors=True)
                left = []
            if left:
                break
            d.rmdir()
            d = d.parent


def apply(zf: zipfile.ZipFile, dest: Path, p: dict[str, list[str]], prune: bool) -> None:
    for rel in p["new"] + p["changed"]:
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".unpack_tmp")
        tmp.write_bytes(zf.read(rel))
        os.replace(tmp, target)
    meta = zip_meta(zf)
    partial = meta.get("kind") == "partial"
    if prune:  # 지운 파일 반영 (호출 전에 백업)
        for rel in p["removed"]:
            (dest / rel).unlink(missing_ok=True)
        remove_empty_dirs(dest, p["removed"])
    if partial:  # 설치 기록의 파일 목록만 갱신
        cur = read_manifest(dest)
        if cur:
            files = set(cur.get("files", [])) | set(p["new"]) | set(p["changed"]) | set(p["same"])
            cur["files"] = sorted(files - set(p["removed"]))
            cur["last_sync"] = {k: meta.get(k) for k in ("packed_at", "commit", "branch", "origin")}
            (dest / MANIFEST).write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")
        return
    (dest / MANIFEST).write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")


def ask(msg: str, default: bool = True) -> bool:
    try:
        ans = input(f"{msg} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
    except EOFError:
        return default
    return default if not ans else ans in ("y", "yes", "예", "ㅇ")


def download(name: str, page_id: str | None, dest_dir: Path) -> Path:
    here = Path(__file__).resolve().parent
    sys.path.insert(0, str(here))
    import download as dl  # noqa: E402  (import 시 접속 정보를 읽음)
    out = dest_dir / name
    dl.download_attachment(name, page_id or dl.DEFAULT_PAGE_ID, str(out))
    if not out.is_file():
        raise SystemExit(f"다운로드 실패: {name}")
    return out


def repo_root_of_script() -> Path | None:
    for p in Path(__file__).resolve().parents:
        if (p / "env.py").is_file() and (p / "main.py").is_file():
            return p
    return None


def main(argv: Sequence[str] | None = None, zip_path: str | None = None) -> int:
    ap = argparse.ArgumentParser(description="pack_repo 로 만든 저장소 zip 풀기 (env·output·local 은 유지)")
    if zip_path is None:
        ap.add_argument("zip", nargs="?", help=f"저장소 zip (기본: {DEFAULT_NAME})")
    ap.add_argument("--dest", type=Path, help="풀 폴더 (기본: 이 스크립트가 있는 프로젝트, zip 실행이면 물어봄)")
    ap.add_argument("--download", action="store_true", help="Confluence 페이지에서 zip 을 먼저 받음 (첨부는 삭제됨)")
    ap.add_argument("--page-id", help="받을 페이지 ID (기본: download.py 의 기본 페이지)")
    ap.add_argument("--keep-removed", action="store_true", help="지운 파일·없어진 파일을 지우지 않고 남김")
    ap.add_argument("--prune", action="store_true", help=argparse.SUPPRESS)  # 예전 옵션 (이제 기본 동작)
    ap.add_argument("--dry-run", action="store_true", help="바뀔 내용만 보여 주고 끝냄")
    ap.add_argument("--yes", "-y", action="store_true", help="확인 없이 적용")
    args = ap.parse_args(argv)
    interactive = sys.stdin.isatty() and not args.yes

    running_from_zip = zip_path is not None
    if args.dest is None:
        root = None if running_from_zip else repo_root_of_script()
        if root is None:
            default = Path.cwd() / "atlassian_mig_hmg"
            if interactive:
                ans = input(f"풀 폴더 [{default}]: ").strip()
                args.dest = Path(ans).expanduser() if ans else default
            else:
                args.dest = default
        else:
            args.dest = root
    dest = args.dest.resolve()

    if running_from_zip:
        zpath = Path(zip_path).resolve()
    elif args.download:
        dest.joinpath("local").mkdir(parents=True, exist_ok=True)
        zpath = download(args.zip or DEFAULT_NAME, args.page_id, dest / "local")
    else:
        zpath = Path(args.zip or DEFAULT_NAME).resolve()
    if not zpath.is_file():
        print(f"zip 이 없습니다: {zpath}")
        return 2

    with zipfile.ZipFile(zpath) as zf:
        meta = json.loads(zf.read(MANIFEST)) if MANIFEST in zf.namelist() else {}
        old = read_manifest(dest)
        p = plan(zf, dest)
        print(f"\nzip   : {zpath}\n버전  : {meta.get('branch', '?')} @ {meta.get('commit', '?')}"
              f" ({meta.get('packed_at', '?')})" + ("  *커밋 안 된 수정 포함" if meta.get("uncommitted_changes") else ""))
        print(f"폴더  : {dest}" + (f"  (현재 {old.get('branch', '?')} @ {old.get('commit', '?')})" if old else "  (새로 설치)"))
        print(f"새 파일 {len(p['new'])} · 바뀜 {len(p['changed'])} · 같음 {len(p['same'])}"
              f" · 없어짐 {len(p['removed'])}" + (f" · 보호되어 건너뜀 {len(p['protected'])}" if p["protected"] else ""))
        for label, key in (("~", "changed"), ("-", "removed")):
            for r in p[key][:30]:
                print(f"   {label} {r}")
            if len(p[key]) > 30:
                print(f"   ... 외 {len(p[key]) - 30}개")
        if p["unsafe"]:
            print(f"[중단] 폴더 밖을 가리키는 경로가 있습니다: {p['unsafe'][:5]}")
            return 2
        prune = not args.keep_removed
        if p["removed"] and not prune:
            print("   (--keep-removed: 지운 파일을 그대로 둡니다)")
        if args.dry_run:
            return 0
        if not (p["new"] or p["changed"] or (prune and p["removed"])):
            print("바꿀 파일이 없습니다.")
            apply(zf, dest, p, False)
            return 0
        if interactive and not ask("적용할까요?"):
            return 1
        dest.mkdir(parents=True, exist_ok=True)
        bak = backup(dest, p["changed"] + (p["removed"] if prune else []))
        apply(zf, dest, p, prune)

    if bak:
        print(f"백업: {bak}")
    print(f"적용 완료: {dest}")
    if (dest / "main.py").is_file():
        subprocess.run([sys.executable, "main.py", "--check"], cwd=dest)
    if not any((dest / n).is_file() for n in (".env", "env")):
        print("\n다음: 접속 정보 파일(.env)이 없습니다. 예전 작업 폴더에서 옮기려면")
        print(f"  cd {dest}\n  python apps/tools/migrate_env.py --source <예전 폴더>")
    return 0


if __name__ == "__main__":
    sys.exit(main())
