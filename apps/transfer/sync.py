#!/usr/bin/env python3
"""sync: 전송 페이지에 올라온 묶음(send / pack_repo)을 받아 저장소의 제자리에 적용합니다.

    python main.py sync                 # 받기 → 미리보기 → 확인 → 적용 → 첨부 삭제
    python main.py sync --dry-run       # 받아서 무엇이 바뀌는지만 보기 (첨부는 남김)
    python main.py sync local/bundle/sync_20261217_101500.zip    # 이미 받은 zip 적용

  * 페이지의 sync_*.zip, hmg_repo.zip 을 보낸 시각 순서대로 적용합니다.
  * 내가(이 PC) 보낸 묶음은 건너뜁니다 → 같은 페이지로 양방향 사용 가능 (--include-own 으로 포함).
  * env · auth.py · output/ · local/ · input/ 은 덮어쓰거나 지우지 않습니다.
  * 바뀌거나 지워지는 파일은 local/backup_repo/<시각>.zip 에 먼저 백업합니다.
  * 적용 기록: local/sync_log.jsonl, 받은 zip 은 local/sync_inbox/applied/ 로 옮깁니다.
  * 이름 패턴이 다른 첨부(예전 send_file 로 보낸 파일)는 목록만 보여 줍니다 → download.py 로 받기.
"""

from __future__ import annotations

import argparse
import base64
import json
import platform
import re
import shutil
import ssl
import subprocess
import sys
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import unpack_repo as up  # noqa: E402

ROOT = next(p for p in HERE.parents if (p / "env.py").is_file())
INBOX = ROOT / "local" / "sync_inbox"
LOG = ROOT / "local" / "sync_log.jsonl"
PACKAGE_RE = re.compile(r"^(sync_[\w\-]+|hmg_repo)\.zip$")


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

    def attachments(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        url = f"{self.base}/wiki/api/v2/pages/{self.page_id}/attachments?limit=250"
        while url:
            with self._open(url) as res:
                data = json.loads(res.read().decode("utf-8"))
            out += data.get("results", [])
            nxt = (data.get("_links") or {}).get("next")
            url = urllib.parse.urljoin(self.base, nxt) if nxt else None
        return out

    def download(self, att: dict[str, Any], path: Path) -> Path:
        link = att.get("downloadLink") or ""
        url = self.base + (link if link.startswith("/wiki") else "/wiki" + link)
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._open(url) as res, open(path, "wb") as fh:
            shutil.copyfileobj(res, fh)
        return path

    def delete(self, att: dict[str, Any]) -> None:
        with self._open(f"{self.base}/wiki/rest/api/content/{att['id']}", method="DELETE"):
            pass


def page_from_env(page_id: str | None) -> Page:
    import download as dl  # noqa: E402  (import 시 env 를 읽고, 없으면 접속 정보를 물어봄)
    return Page(dl.DOMAIN, dl.EMAIL, dl.API_TOKEN, page_id or dl.DEFAULT_PAGE_ID)


def read_meta(path: Path) -> dict[str, Any]:
    with zipfile.ZipFile(path) as zf:
        return up.zip_meta(zf)


def log_applied(entry: dict[str, Any]) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def show(name: str, meta: dict[str, Any], p: dict[str, list[str]], limit: int = 30) -> None:
    kind = "전체" if meta.get("kind") != "partial" else "부분"
    print(f"\n■ {name}  [{kind}] {meta.get('branch', '?')} @ {meta.get('commit', '?')}  "
          f"보낸 시각 {meta.get('packed_at', '?')}  보낸 곳 {meta.get('origin', '?')}")
    print(f"  새 파일 {len(p['new'])} · 바뀜 {len(p['changed'])} · 같음 {len(p['same'])} · 지움 {len(p['removed'])}"
          + (f" · 보호되어 건너뜀 {len(p['protected'])}" if p["protected"] else ""))
    for mark, key in (("+", "new"), ("~", "changed"), ("-", "removed")):
        if meta.get("kind") != "partial" and key == "new" and len(p[key]) > limit:
            continue  # 전체 묶음 첫 설치는 목록 생략
        for r in p[key][:limit]:
            print(f"   {mark} {r}")
        if len(p[key]) > limit:
            print(f"   ... 외 {len(p[key]) - limit}개")
    if meta.get("kind") != "partial" and p["removed"]:
        print("   (전체 묶음에서 없어진 파일은 지우지 않습니다. 지우려면 unpack_repo.py --prune)")


def apply_one(path: Path, dest: Path, dry_run: bool) -> tuple[bool, dict[str, list[str]], dict[str, Any]]:
    with zipfile.ZipFile(path) as zf:
        meta = up.zip_meta(zf)
        p = up.plan(zf, dest)
        if meta.get("kind") != "partial":
            p["removed"] = []  # 전체 묶음은 sync 에서 삭제하지 않음
        if p["unsafe"]:
            print(f"  [중단] 폴더 밖을 가리키는 경로: {p['unsafe'][:5]}")
            return False, p, meta
        if dry_run:
            return True, p, meta
        bak = up.backup(dest, p["changed"] + p["removed"])
        up.apply(zf, dest, p, prune=False)
    if bak:
        print(f"  백업: {bak}")
    return True, p, meta


def main(argv: Sequence[str] | None = None, page: Page | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("zips", nargs="*", type=Path, help="이미 받은 묶음 zip (주면 페이지에서 받지 않음)")
    ap.add_argument("--page-id", help="전송 페이지 ID (기본: download.py 의 기본 페이지)")
    ap.add_argument("--dry-run", action="store_true", help="바뀔 내용만 보기 (적용·첨부 삭제 안 함)")
    ap.add_argument("--keep", action="store_true", help="적용 후에도 페이지 첨부를 지우지 않음")
    ap.add_argument("--include-own", action="store_true", help="이 PC 에서 보낸 묶음도 적용")
    ap.add_argument("--yes", "-y", action="store_true", help="확인 없이 적용")
    args = ap.parse_args(argv)
    interactive = sys.stdin.isatty() and not args.yes
    me = platform.node()

    # 1) 묶음 모으기: [(경로, 첨부 or None)]
    items: list[tuple[Path, dict[str, Any] | None]] = []
    if args.zips:
        items = [(z.resolve(), None) for z in args.zips]
        for z, _ in items:
            if not z.is_file():
                print(f"zip 이 없습니다: {z}")
                return 2
    else:
        page = page or page_from_env(args.page_id)
        try:
            atts = page.attachments()
        except Exception as exc:  # noqa: BLE001
            print(f"첨부 목록 조회 실패: {exc}")
            return 2
        pkgs = [a for a in atts if PACKAGE_RE.match(a.get("title") or "")]
        others = [a.get("title") for a in atts if not PACKAGE_RE.match(a.get("title") or "")]
        print(f"페이지 {page.page_id}: 묶음 {len(pkgs)}개" + (f", 그 밖의 첨부 {len(others)}개" if others else ""))
        for t in others[:20]:
            print(f"   · {t}  (sync 대상 아님 — download.py 로 받기)")
        for a in pkgs:
            dest_zip = INBOX / a["title"]
            try:
                page.download(a, dest_zip)
            except Exception as exc:  # noqa: BLE001
                print(f"  받기 실패 {a['title']}: {exc}")
                return 2
            items.append((dest_zip, a))

    # 2) 내가 보낸 것 제외, 보낸 시각 순서 정렬
    metas = {}
    todo: list[tuple[Path, dict[str, Any] | None]] = []
    for z, att in items:
        meta = read_meta(z)
        metas[z] = meta
        if not args.include_own and not args.zips and meta.get("origin") == me:
            print(f"  건너뜀(내가 보낸 묶음): {z.name}")
            continue
        todo.append((z, att))
    todo.sort(key=lambda it: (metas[it[0]].get("kind") == "partial", metas[it[0]].get("packed_at", "")))
    # 전체 묶음이 있으면 먼저, 그다음 부분 묶음을 시간순으로
    if not todo:
        print("적용할 묶음이 없습니다.")
        return 0

    # 3) 미리보기
    unsafe = []
    for z, _ in todo:
        safe, p, meta = apply_one(z, ROOT, dry_run=True)
        show(z.name, meta, p)
        if not safe:
            unsafe.append(z.name)
    if unsafe:
        print(f"\n[중단] 폴더 밖을 가리키는 경로가 있는 묶음: {', '.join(unsafe)} — 아무것도 적용하지 않았습니다.")
        return 3
    if args.dry_run:
        print("\n미리보기만 했습니다 (변경 없음, 첨부 그대로).")
        return 0
    if interactive and not up.ask(f"\n{len(todo)}개 묶음을 {ROOT} 에 적용할까요?"):
        return 1

    # 4) 적용 (실패하면 거기서 멈춤 — 순서가 중요하므로)
    applied_dir = INBOX / "applied"
    for z, att in todo:
        ok, p, meta = apply_one(z, ROOT, dry_run=False)
        if not ok:
            print(f"  {z.name} 적용 중단. 이후 묶음도 적용하지 않습니다.")
            return 3
        print(f"  적용: {z.name}  (새 {len(p['new'])}, 바뀜 {len(p['changed'])}, 지움 {len(p['removed'])})")
        log_applied({"applied_at": datetime.now().isoformat(timespec="seconds"), "package": z.name,
                     **{k: meta.get(k) for k in ("kind", "branch", "commit", "packed_at", "origin")},
                     "new": p["new"], "changed": p["changed"], "removed": p["removed"]})
        if att is not None:
            if not args.keep:
                try:
                    page.delete(att)  # type: ignore[union-attr]
                except Exception as exc:  # noqa: BLE001
                    print(f"  (첨부 삭제 실패 — 다음 sync 때 같음으로 나옵니다) {exc}")
            applied_dir.mkdir(parents=True, exist_ok=True)
            z.replace(applied_dir / z.name)

    print(f"\n적용 완료. 기록: {LOG}")
    if (ROOT / "main.py").is_file():
        subprocess.run([sys.executable, "main.py", "--check"], cwd=ROOT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
