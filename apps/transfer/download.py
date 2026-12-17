#!/usr/bin/env python3
"""전송 페이지 첨부 받기 — sync 방식: 받은 파일을 저장소의 '제자리'에 넣습니다.

    python download.py                      # 페이지의 첨부 전부: 미리보기 → 확인 → 받기 → 첨부 삭제
    python download.py --dry-run            # 무엇을 어디에 넣을지만 보기 (첨부 그대로)
    python download.py run.log              # 첨부 하나만
    python download.py run.log 12345678 D:\\tmp\\run.log    # 예전 방식: 페이지 ID·저장 경로 지정

첨부 종류별 처리
  1) 묶음 sync_*.zip / hmg_repo.zip  → sync 로 제자리에 적용 (보낸 순서대로, 백업·기록 포함)
  2) send_file 로 보낸 파일 (설명에 repo-path=… 가 있음) → 저장소의 그 경로에 넣음
     바뀌는 기존 파일은 local/backup_repo/ 에 백업, .env·output/·local/ 등은 덮어쓰지 않음
  3) 디버깅 묶음 debug_*.zip (python main.py debug) → local/debug_inbox/<이름>/ 에 풀기
  4) 경로 정보가 없는 파일 → 지금 폴더(또는 --to 폴더)에 저장 (예전 동작)

이 PC 에서 보낸 첨부는 건너뜁니다 (같은 페이지로 양방향 사용, --include-own 으로 포함).
파일 하나만 복사해 와도 동작합니다 (저장소가 없으면 모두 지금 폴더에 저장).
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import platform
import re
import ssl
import sys
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

DEFAULT_PAGE_ID = "24460984448"  # 기본 Confluence 페이지 ID
PACKAGE_RE = re.compile(r"^(sync_[\w\-]+|hmg_repo)\.zip$")
DEBUG_RE = re.compile(r"^debug_[\w\-]+\.zip$")
REPO_PATH_RE = re.compile(r"repo-path=([^\s|]+)")
ORIGIN_RE = re.compile(r"origin=([^\s|]+)")
PROTECTED_NAMES = {"env", ".env", "auth.py"}
PROTECTED_DIRS = {"output", "local", "input", ".git", "venv", ".venv", "__pycache__"}
HERE = Path(__file__).resolve().parent


def repo_root() -> Path | None:
    for p in Path(__file__).resolve().parents:
        if (p / "env.py").is_file() and (p / "main.py").is_file():
            return p
    return None


# ── 접속 정보 (필요할 때 읽음) ───────────────────────────────

def _load_env() -> None:
    """repo의 env.py(루트 .env)가 있으면 사용하고, 없으면 근처 .env/env 파일을 읽습니다."""
    here = Path(__file__).resolve()
    for p in here.parents:
        if (p / "env.py").is_file():
            sys.path.insert(0, str(p))
            import env  # noqa: F401  (import 시 .env 를 os.environ 에 올림)
            return
    for p in [here.parent, *here.parents]:
        for name in (".env", "env"):
            f = p / name
            if f.is_file():
                for line in f.read_text(encoding="utf-8-sig").splitlines():
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        os.environ.setdefault(k.strip(), v.strip().strip("\"'"))
                return


_CREDS: dict[str, str] = {}


def credentials() -> dict[str, str]:
    if not _CREDS:
        _load_env()
        email = os.getenv("CONF_EMAIL") or os.getenv("CONFLUENCE_EMAIL")
        token = os.getenv("CONF_API_TOKEN") or os.getenv("CONFLUENCE_API_TOKEN")
        domain = os.getenv("CONF_DOMAIN") or os.getenv("CONFLUENCE_DOMAIN") or "cloud-osci.atlassian.net"
        if not email or not token:
            src = next((str(p / n) for p in Path(__file__).resolve().parents for n in (".env", "env")
                        if (p / n).is_file()), "없음")
            print(f"[download] 설정 파일({src})에 CONF_EMAIL / CONF_API_TOKEN 이 없어 직접 입력을 받습니다.")
        if not email:
            email = input("Confluence 계정 이메일 (CONF_EMAIL): ").strip()
        asked = not (os.getenv("CONF_EMAIL") or os.getenv("CONFLUENCE_EMAIL")) or \
            not (os.getenv("CONF_API_TOKEN") or os.getenv("CONFLUENCE_API_TOKEN"))
        if not token:
            import getpass
            token = getpass.getpass("Confluence API 토큰 (CONF_API_TOKEN, 입력 내용은 표시되지 않음): ").strip()
        if asked and email and token:
            offer_save({"CONF_EMAIL": email, "CONF_API_TOKEN": token})
        _CREDS.update(EMAIL=email, API_TOKEN=token, DOMAIN=domain)
    return _CREDS


def offer_save(values: dict[str, str]) -> None:
    """직접 입력한 전송 계정을 저장소 설정 파일(env, 없으면 .env)에 저장할지 묻기 — 다음부터 묻지 않게."""
    os.environ.update({k: v for k, v in values.items() if v})
    if not sys.stdin.isatty() or "env" not in sys.modules or not hasattr(sys.modules["env"], "save"):
        return
    envmod = sys.modules["env"]
    target = envmod.env_file_path()
    try:
        ok = input(f"입력한 계정을 {target} 에 저장할까요? 다음부터 묻지 않습니다 [Y/n]: ").strip().lower()
    except EOFError:
        return
    if ok in ("", "y", "yes", "예", "ㅇ"):
        current = envmod._parse(target) if target.is_file() else {}
        for k, v in values.items():
            if not current.get(k):
                envmod.save(k, v, target)
        print(f"저장했습니다: {', '.join(values)} → {target}")


def __getattr__(name: str) -> str:  # 예전 코드 호환: download.EMAIL / API_TOKEN / DOMAIN
    if name in ("EMAIL", "API_TOKEN", "DOMAIN"):
        return credentials()[name]
    raise AttributeError(name)


class Page:
    """Confluence 전송 페이지 첨부 목록·받기·삭제 (표준 라이브러리만)."""

    def __init__(self, domain: str, email: str, token: str, page_id: str):
        self.base = f"https://{domain.replace('https://', '').rstrip('/')}"
        self.page_id = page_id
        auth = base64.b64encode(f"{email}:{token}".encode()).decode()
        self.headers = {"Authorization": f"Basic {auth}", "Accept": "application/json",
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
        self.ctx = ssl._create_unverified_context()

    def _open(self, url: str, method: str = "GET"):
        headers = dict(self.headers)
        if method != "GET":
            headers["X-Atlassian-Token"] = "nocheck"
        req = urllib.request.Request(url, headers=headers, method=method)
        return urllib.request.urlopen(req, context=self.ctx, timeout=120)

    def _json(self, url: str) -> dict[str, Any]:
        with self._open(url) as res:
            return json.loads(res.read().decode("utf-8"))

    def attachments(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        url = f"{self.base}/wiki/api/v2/pages/{self.page_id}/attachments?limit=250"
        while url:
            data = self._json(url)
            out += data.get("results", [])
            nxt = (data.get("_links") or {}).get("next")
            url = urllib.parse.urljoin(self.base, nxt) if nxt else None
        if any("comment" not in a for a in out):  # v2 응답에 설명이 없으면 v1 메타데이터에서 보충
            try:
                v1 = self._json(f"{self.base}/wiki/rest/api/content/{self.page_id}/child/attachment"
                                "?expand=metadata&limit=250")
                notes = {str(r.get("id")): (r.get("metadata") or {}).get("comment", "") for r in v1.get("results", [])}
                for a in out:
                    a.setdefault("comment", notes.get(str(a.get("id")), ""))
            except Exception:  # noqa: BLE001
                pass
        return out

    def read(self, att: dict[str, Any]) -> bytes:
        link = att.get("downloadLink") or ""
        url = self.base + (link if link.startswith("/wiki") else "/wiki" + link)
        with self._open(url) as res:
            return res.read()

    def download(self, att: dict[str, Any], path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.read(att))
        return path

    def delete(self, att: dict[str, Any]) -> None:
        with self._open(f"{self.base}/wiki/rest/api/content/{att['id']}", method="DELETE"):
            pass


def page_from_env(page_id: str | None = None) -> Page:
    c = credentials()
    return Page(c["DOMAIN"], c["EMAIL"], c["API_TOKEN"], page_id or DEFAULT_PAGE_ID)


# ── 경로 판단 ────────────────────────────────────────────────

def safe_rel(name: str) -> str | None:
    p = PurePosixPath(name.replace("\\", "/"))
    if not p.parts or p.is_absolute() or ".." in p.parts or ":" in p.parts[0]:
        return None
    return str(p)


def is_protected(rel: str) -> bool:
    parts = PurePosixPath(rel).parts
    name = parts[-1]
    if name in PROTECTED_NAMES or name.startswith(".env.") or name.endswith(".bak"):
        return True
    return any(p in PROTECTED_DIRS for p in parts[:-1])


def classify(att: dict[str, Any], root: Path | None, me: str) -> tuple[str, str | None]:
    """(종류, 저장소 경로). 종류: package | debug | place | plain | own | blocked."""
    title = att.get("title") or ""
    comment = str(att.get("comment") or "")
    origin = ORIGIN_RE.search(comment)
    if me and origin and origin.group(1) == me:
        return "own", None
    if PACKAGE_RE.match(title):
        return "package", None
    if DEBUG_RE.match(title) and root is not None:
        return "debug", None
    m = REPO_PATH_RE.search(comment)
    if m and root is not None:
        rel = safe_rel(urllib.parse.unquote(m.group(1)))
        if rel is None or is_protected(rel):
            return "blocked", rel or m.group(1)
        return "place", rel
    return "plain", None


def backup(root: Path, rels: list[str]) -> Path | None:
    rels = [r for r in rels if (root / r).is_file()]
    if not rels:
        return None
    folder = root / "local" / "backup_repo"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = f"{datetime.now():%Y%m%d_%H%M%S}"
    out, n = folder / f"{stamp}_download.zip", 1
    while out.exists():
        n += 1
        out = folder / f"{stamp}_download_{n}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for r in rels:
            z.write(root / r, r)
    return out


def write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".download_tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def log_applied(root: Path, entry: dict[str, Any]) -> None:
    p = root / "local" / "sync_log.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def extract_debug(root: Path, name: str, data: bytes) -> Path:
    """디버깅 묶음을 local/debug_inbox/<이름>/ 에 풀기 (zip 원본도 함께 보관, 위험한 경로는 건너뜀)."""
    import io
    inbox = root / "local" / "debug_inbox"
    folder = inbox / Path(name).stem
    folder.mkdir(parents=True, exist_ok=True)
    (inbox / name).write_bytes(data)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            rel = safe_rel(info.filename)
            if rel is None or info.is_dir():
                continue
            out = folder / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(z.read(info))
    return folder


def ask(msg: str) -> bool:
    try:
        return input(f"{msg} [y/N]: ").strip().lower() in ("y", "yes", "예", "ㅇ")
    except EOFError:
        return False


# ── 예전 함수 (unpack_repo 등에서 사용) ───────────────────────

def download_attachment(target_filename: str, page_id: str, download_path: str, page: Page | None = None) -> None:
    """첨부 하나를 지정 경로로 받고 페이지에서 지웁니다 (예전 동작 그대로)."""
    page = page or page_from_env(page_id)
    att = next((a for a in page.attachments() if a.get("title") == target_filename), None)
    if att is None:
        print(f"오류: 페이지에서 '{target_filename}' 첨부파일을 찾을 수 없습니다.")
        return
    write_atomic(Path(download_path), page.read(att))
    print(f"다운로드 성공: {download_path}")
    try:
        page.delete(att)
        print(f"Confluence 에서 '{target_filename}' 첨부를 삭제했습니다 (휴지통).")
    except Exception as exc:  # noqa: BLE001
        print("Confluence 첨부파일 삭제 실패:", exc)


# ── 실행 ─────────────────────────────────────────────────────

def main(argv: list[str] | None = None, page: Page | None = None, root: Path | None | str = "auto") -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("name", nargs="?", help="첨부 이름 하나만 받기 (없으면 전부)")
    ap.add_argument("page_pos", nargs="?", help=argparse.SUPPRESS)     # 예전 위치 인자: 페이지 ID
    ap.add_argument("save_pos", nargs="?", help=argparse.SUPPRESS)     # 예전 위치 인자: 저장 경로
    ap.add_argument("--page-id", help=f"전송 페이지 ID (기본 {DEFAULT_PAGE_ID})")
    ap.add_argument("--to", type=Path, help="경로 정보가 없는 파일을 저장할 폴더 (기본: 지금 폴더)")
    ap.add_argument("--dry-run", action="store_true", help="무엇을 어디에 넣을지만 보기")
    ap.add_argument("--keep", action="store_true", help="받은 뒤에도 페이지 첨부를 지우지 않음")
    ap.add_argument("--include-own", action="store_true", help="이 PC 에서 보낸 첨부도 받기")
    ap.add_argument("--yes", "-y", action="store_true", help="확인 없이 진행")
    args = ap.parse_args(argv)
    interactive = sys.stdin.isatty() and not args.yes
    root = repo_root() if root == "auto" else (Path(root) if root else None)
    me = "" if args.include_own else platform.node()
    page = page or page_from_env(args.page_id or args.page_pos)

    # 예전 방식: download.py <이름> <페이지> <저장경로> → 그 경로로 그대로 저장
    if args.name and args.save_pos:
        download_attachment(args.name, page.page_id, args.save_pos, page=page)
        return 0

    try:
        atts = page.attachments()
    except Exception as exc:  # noqa: BLE001
        print(f"첨부 목록 조회 실패: {exc}")
        return 2
    if args.name:
        atts = [a for a in atts if a.get("title") == args.name]
        if not atts:
            print(f"오류: 페이지에서 '{args.name}' 첨부파일을 찾을 수 없습니다.")
            return 1
    if not atts:
        print(f"페이지 {page.page_id} 에 첨부가 없습니다.")
        return 0

    groups: dict[str, list[tuple[dict[str, Any], str | None]]] = {
        k: [] for k in ("package", "debug", "place", "plain", "own", "blocked")}
    for a in atts:
        kind, rel = classify(a, root, me)
        groups[kind].append((a, rel))

    to_dir = (args.to or Path.cwd()).resolve()
    print(f"페이지 {page.page_id}: 첨부 {len(atts)}개" + (f"  (저장소: {root})" if root else "  (저장소 밖에서 실행)"))
    if groups["package"]:
        print(f"\n■ 묶음 {len(groups['package'])}개 → sync 로 제자리에 적용")
        for a, _ in groups["package"]:
            print(f"   {a['title']}")
    if groups["debug"]:
        print(f"\n■ 디버깅 묶음 {len(groups['debug'])}개 → {root / 'local' / 'debug_inbox'}")
        for a, _ in groups["debug"]:
            print(f"   {a['title']}")
    if groups["place"]:
        print(f"\n■ 경로가 있는 파일 {len(groups['place'])}개 → 저장소의 제자리")
        for a, rel in groups["place"]:
            print(f"   {rel}  ({'덮어씀(백업)' if (root / rel).exists() else '새 파일'})")
    if groups["plain"]:
        print(f"\n■ 경로 정보 없는 파일 {len(groups['plain'])}개 → {to_dir}")
        for a, _ in groups["plain"]:
            print(f"   {a['title']}")
    for a, rel in groups["blocked"]:
        print(f"   ! 건너뜀(보호/위험 경로): {a['title']} → {rel}")
    for a, _ in groups["own"]:
        print(f"   · 건너뜀(이 PC 에서 보낸 첨부): {a['title']}")

    work = groups["package"] + groups["debug"] + groups["place"] + groups["plain"]
    if not work:
        print("\n받을 첨부가 없습니다.")
        return 0
    if args.dry_run:
        print("\n미리보기만 했습니다 (변경 없음, 첨부 그대로).")
        return 0
    if interactive and not ask(f"\n{len(work)}개를 받을까요? (받은 첨부는 페이지에서 "
                               f"{'남김' if args.keep else '삭제'})"):
        return 1

    failed = 0

    def done(att: dict[str, Any]) -> None:
        if args.keep:
            return
        try:
            page.delete(att)
        except Exception as exc:  # noqa: BLE001
            print(f"   (첨부 삭제 실패: {att['title']}) {exc}")

    # 경로가 있는 파일: 바뀌는 파일 백업 후 제자리에
    if groups["place"]:
        payload: dict[str, tuple[dict[str, Any], bytes]] = {}
        for a, rel in groups["place"]:
            try:
                payload[rel] = (a, page.read(a))
            except Exception as exc:  # noqa: BLE001
                print(f"   받기 실패 {a['title']}: {exc}")
                failed += 1
        changed = [r for r, (_, data) in payload.items() if (root / r).is_file() and (root / r).read_bytes() != data]
        bak = backup(root, changed) if changed else None
        if bak:
            print(f"   백업: {bak}")
        for rel, (a, data) in payload.items():
            write_atomic(root / rel, data)
            print(f"   제자리: {rel}")
            done(a)
        if payload:
            log_applied(root, {"applied_at": datetime.now().isoformat(timespec="seconds"), "package": "download.py",
                               "kind": "files", "changed": changed, "new": [r for r in payload if r not in changed]})

    # 디버깅 묶음: local/debug_inbox/<이름>/ 에 풀기
    for a, _ in groups["debug"]:
        try:
            folder = extract_debug(root, a["title"], page.read(a))
            print(f"   디버깅 묶음: {folder}  (먼저 DEBUG_INFO.json 을 보세요)")
            done(a)
        except Exception as exc:  # noqa: BLE001
            print(f"   받기 실패 {a['title']}: {exc}")
            failed += 1

    # 경로 정보 없는 파일: 예전처럼 폴더에 저장
    for a, _ in groups["plain"]:
        try:
            out = to_dir / a["title"]
            write_atomic(out, page.read(a))
            print(f"   저장: {out}")
            done(a)
        except Exception as exc:  # noqa: BLE001
            print(f"   받기 실패 {a['title']}: {exc}")
            failed += 1

    # 묶음: sync 에 맡김 (순서·삭제 반영·백업·기록)
    if groups["package"]:
        sync = None
        if root is not None:
            try:
                sys.path.insert(0, str(HERE))
                import sync  # type: ignore  # noqa: E402
            except ImportError:
                sync = None
        if sync is None:
            print("\n   sync 를 찾을 수 없어 묶음을 지금 폴더에 저장합니다 (python <zip> --dest <폴더> 로 설치).")
            for a, _ in groups["package"]:
                write_atomic(to_dir / a["title"], page.read(a))
                print(f"   저장: {to_dir / a['title']}")
                done(a)
        else:
            print("\n■ 묶음 적용 (sync)")
            sargs = ["--yes"] + (["--keep"] if args.keep else []) + (["--include-own"] if args.include_own else [])
            rc = sync.main(sargs, page=page)
            failed += 0 if rc in (0, None) else 1

    print("\n끝." + (f" 실패 {failed}건" if failed else ""))
    return 0 if not failed else 3


if __name__ == "__main__":
    sys.exit(main())
