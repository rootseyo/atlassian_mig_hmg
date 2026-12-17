#!/usr/bin/env python3
"""저장소 전체를 zip 하나로 묶기 (+ 선택: Confluence 페이지에 첨부로 보내기) — 로컬에서 실행.

git 이 추적하는 파일 + 아직 커밋 안 한 새 파일(.gitignore 제외 대상은 빼고)을 모읍니다.
그래서 env·auth.py·output/·local/·*.csv 같은 접속 정보와 산출물은 들어가지 않습니다.
혹시 들어가는 파일에 API 토큰·개인키가 보이면 멈춥니다.

만든 zip 은 그 자체로 실행됩니다 (운영환경에 아무것도 없어도 됨):
    python hmg_repo.zip                       # 대화형: 풀 폴더를 물어봄
    python hmg_repo.zip --dest D:\\atlassian_mig_hmg

사용
    python apps/transfer/pack_repo.py                 # 대화형
    python apps/transfer/pack_repo.py --send          # 묶고 바로 send_file 로 업로드
    python apps/transfer/pack_repo.py --committed-only

인자 없이 실행하면 대화형으로 물어봅니다.
"""

from __future__ import annotations

import argparse
import json
import platform
import re
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Sequence

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "env.py").is_file())
sys.path.insert(0, str(ROOT))
from common.cli import command_line, confirm, is_interactive, prompt_value  # noqa: E402

DEFAULT_NAME = "hmg_repo.zip"
DEFAULT_OUT = ROOT / "local" / "bundle"
MANIFEST = "REPO_MANIFEST.json"

# .gitignore 가 놓쳐도 절대 넣지 않을 파일
NEVER = re.compile(r"^debug/|(^|/)(env|\.env|\.env\..*|auth\.py|.*\.bak|.*\.pem|.*\.key|id_rsa.*)$")
NEVER_OK = re.compile(r"(^|/)(env\.example|\.env\.example)$")
SECRET_PATTERNS = [
    ("Atlassian API 토큰", re.compile(rb"ATATT[A-Za-z0-9_\-=]{20,}")),
    ("개인키", re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("GitHub 토큰", re.compile(rb"gh[pousr]_[A-Za-z0-9]{30,}")),
]
TEXT_SUFFIXES = {".py", ".md", ".txt", ".json", ".yml", ".yaml", ".sh", ".ps1", ".bat", ".cfg", ".ini", ".toml",
                 ".html", ".sql", ".groovy", ".js", ".example", ""}

# zip 루트의 __main__.py: zip 안의 unpack_repo.py 를 불러 실행
BOOTSTRAP = '''\
import sys
sys.path.insert(0, sys.path[0] + "/apps/transfer")
import unpack_repo
sys.exit(unpack_repo.main(zip_path=sys.path[1]))
'''


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout


def list_files(committed_only: bool) -> tuple[list[str], list[str]]:
    """(포함할 파일, 그중 커밋 안 된 새 파일)."""
    tracked = [f for f in git("ls-files", "-z").split("\0") if f]
    untracked = [] if committed_only else [f for f in git("ls-files", "-z", "-o", "--exclude-standard").split("\0") if f]
    files = sorted({f for f in tracked + untracked if (ROOT / f).is_file()})
    files = [f for f in files if not NEVER.search(f) or NEVER_OK.search(f)]
    return files, sorted(set(untracked) & set(files))


def deleted_in_history(files: Sequence[str]) -> list[str]:
    """git 기록에서 지워졌거나 이름이 바뀐(예전 이름) 파일 중 지금 없는 것 → 받는 쪽에서도 지움."""
    try:
        out = git("log", "--diff-filter=DR", "--name-status", "-z", "--pretty=format:")
    except subprocess.CalledProcessError:
        return []
    parts = [x.strip("\n") for x in out.split("\0")]
    gone: set[str] = set()
    i = 0
    while i < len(parts):
        st = parts[i]
        if st.startswith("R") and i + 2 < len(parts):
            gone.add(parts[i + 1])
            i += 3
        elif st.startswith("D") and i + 1 < len(parts):
            gone.add(parts[i + 1])
            i += 2
        else:
            i += 1
    present = set(files)
    return sorted(f for f in gone if f and f not in present and not (ROOT / f).exists())


def scan_secrets(files: Sequence[str]) -> list[tuple[str, str]]:
    hits = []
    for f in files:
        p = ROOT / f
        if p.suffix.lower() not in TEXT_SUFFIXES or p.stat().st_size > 5_000_000:
            continue
        data = p.read_bytes()
        for label, pat in SECRET_PATTERNS:
            if pat.search(data):
                hits.append((f, label))
    return hits


def repo_info(dirty_files: int) -> dict[str, str | int | bool]:
    try:
        commit = git("rev-parse", "--short", "HEAD").strip()
        branch = git("rev-parse", "--abbrev-ref", "HEAD").strip()
        dirty = bool(git("status", "--porcelain", "--untracked-files=no").strip())
    except subprocess.CalledProcessError:
        commit, branch, dirty = "", "", True
    return {"commit": commit, "branch": branch, "uncommitted_changes": dirty, "untracked_included": dirty_files,
            "packed_at": datetime.now().isoformat(timespec="seconds")}


def build_zip(files: Sequence[str], out: Path, info: dict, kind: str = "full",
              deleted: Sequence[str] = ()) -> Path:
    """kind=full: 저장소 전체(설치·업데이트), partial: 일부 파일(send/sync, deleted = 받는 쪽에서 지울 파일)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    manifest = {**info, "kind": kind, "origin": platform.node(), "files": list(files), "deleted": list(deleted)}
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("__main__.py", BOOTSTRAP)
        z.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=1))
        for f in files:
            z.write(ROOT / f, f)
    tmp.replace(out)
    return out


def send(path: Path, page_id: str | None) -> None:
    sys.path.insert(0, str(ROOT / "apps" / "transfer"))
    import send_file  # noqa: E402  (import 시 접속 정보를 읽음)
    send_file.upload_file_to_confluence(str(path), page_id or send_file.DEFAULT_PAGE_ID)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT / DEFAULT_NAME,
                    help=f"만들 zip 경로 (기본: local/bundle/{DEFAULT_NAME} — 같은 이름이면 첨부가 교체됨)")
    ap.add_argument("--committed-only", action="store_true", help="커밋된 파일만 (새 파일 제외)")
    ap.add_argument("--send", action="store_true", help="묶은 뒤 send_file 로 Confluence 페이지에 첨부")
    ap.add_argument("--page-id", help="보낼 페이지 ID (기본: send_file.py 의 기본 페이지)")
    ap.add_argument("--force", action="store_true", help="토큰처럼 보이는 문자열이 있어도 진행 (권장 안 함)")
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    interactive = argv is None and is_interactive()
    files, untracked = list_files(args.committed_only)
    info = repo_info(len(untracked))

    print(f"\n저장소: {ROOT}\n브랜치: {info['branch']} @ {info['commit']}"
          + ("  (커밋 안 된 수정 있음 — 그대로 들어갑니다)" if info["uncommitted_changes"] else ""))
    print(f"파일  : {len(files)}개" + (f" (그중 커밋 안 된 새 파일 {len(untracked)}개)" if untracked else ""))
    for f in untracked[:20]:
        print(f"   + {f}")
    if len(untracked) > 20:
        print(f"   ... 외 {len(untracked) - 20}개")

    hits = scan_secrets(files)
    if hits:
        print("\n[중단] 접속 정보로 보이는 문자열이 있습니다:")
        for f, label in hits:
            print(f"   ! {f}  ({label})")
        if not args.force:
            print("코드에서 지우고 env 로 옮긴 뒤 다시 실행하세요. (정말 보내야 하면 --force)")
            return 2

    if interactive:
        args.out = Path(prompt_value("zip 경로", str(args.out))).expanduser()
        args.send = confirm("만든 뒤 Confluence 페이지로 바로 보낼까요? (send_file)", default=False)

    deleted = deleted_in_history(files)
    if deleted:
        print(f"지운 파일 {len(deleted)}개도 기록합니다 (받는 쪽에서 백업 후 삭제): "
              + ", ".join(deleted[:5]) + (" ..." if len(deleted) > 5 else ""))
    out = build_zip(files, args.out.resolve(), info, deleted=deleted)
    print(f"\n만들었습니다: {out}  ({out.stat().st_size / 1_048_576:.1f} MB)")

    if args.send:
        send(out, args.page_id)

    print("\n운영환경에서:")
    print(f"  1) 받기 : python apps/transfer/download.py {out.name}"
          "      (처음이라 스크립트가 없으면 Confluence 페이지에서 첨부를 직접 내려받기)")
    print(f"  2) 풀기 : python {out.name} --dest <프로젝트 폴더>    (env·output·local 은 그대로 둡니다)")
    if interactive:
        opts = [("--out", str(args.out))] + ([("--send", None)] if args.send else []) \
            + ([("--committed-only", None)] if args.committed_only else [])
        print("\n다음에는 이 명령으로 바로 실행할 수 있습니다:")
        print("  " + command_line("apps/transfer/pack_repo.py", opts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
