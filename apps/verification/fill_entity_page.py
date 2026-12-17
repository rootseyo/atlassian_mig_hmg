#!/usr/bin/env python3
"""Wave 2 Jira 중복 Entity 검증 페이지 채우기 — 스캔·ID 매핑·Post-migration 리포트 → Confluence 표.

대상 페이지: https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24735875148/Wave+2_Jira+Entity
페이지 표의 각 행(항목: Issue Type, Custom Field, Status ...)에서 '건수'·'상세 목록' 칸만 채웁니다.
'Cloud 로 이관 후 적용된 방식' 칸과 페이지의 다른 부분은 건드리지 않습니다.

입력 (운영환경에서 받은 파일)
  --scan    migrated_suffix_scan.py 결과 <label>_migrated_suffix.json (또는 그 폴더)       ← 필수
  --idmap   JCMA ID 매핑 zip/폴더 (id-mappings-jira-classic-*.html) — Wave2 이관 데이터와 연결 여부 표시
  --report  JCMA Post-migration 리포트 폴더 (Summary / Requires attention csv) — Custom Field 행

  python apps/verification/fill_entity_page.py --scan <폴더> --idmap <zip> --report <폴더>          # 미리보기
  python apps/verification/fill_entity_page.py --scan <폴더> --idmap <zip> --report <폴더> --apply  # 페이지 갱신

미리보기는 output/entity_page_preview.html 에 저장합니다. 적용하면 페이지 버전이 올라갑니다 (이전 버전으로 되돌릴 수 있음).
"""

from __future__ import annotations

import argparse
import base64
import collections
import csv
import html
import json
import re
import ssl
import sys
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(next(p for p in Path(__file__).resolve().parents if (p / "env.py").is_file())))
import env  # noqa: E402

PAGE_ID = "24735875148"
PAGE_URL = "https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24735875148/Wave+2_Jira+Entity"
OUTPUT_DIR = Path(__file__).resolve().parent / "output"
NOTE_MARKER = "[fill_entity_page]"

# 페이지 행 제목 → (스캔 카테고리, 함께 보여 줄 보조 카테고리)
ROWS: dict[str, tuple[str | None, list[str]]] = {
    "Issue Type": ("issuetype", ["issuetypescheme"]),
    "Custom Field": (None, []),
    "Status": ("status", []),
    "Permission Scheme": ("permissionscheme", []),
    "Issue Security": ("issuesecurityscheme", ["securitylevel"]),
    "Workflow": ("workflow", []),
    "Workflow Scheme": ("workflowscheme", []),
    "Screen": ("screen", []),
    "Screen Scheme": ("screenscheme", []),
    "Issue Type Screen Scheme": ("issuetypescreenscheme", []),
    "Priority Scheme": ("priority", []),
    "Notification Scheme": ("notificationscheme", []),
}
IDMAP_FILES = {"issuetype": "id-mappings-jira-classic-issueType.html", "screen": "id-mappings-jira-classic-screen.html",
               "workflow": "id-mappings-jira-classic-workflow.html",
               "securitylevel": "id-mappings-jira-classic-issueSecurityLevel.html"}


def esc(s: Any) -> str:
    return html.escape(str(s), quote=True)


# ── 입력 읽기 ────────────────────────────────────────────────

def load_scan(path: Path) -> dict[str, Any]:
    if path.is_dir():
        files = sorted(path.glob("*_migrated_suffix.json"))
        if not files:
            raise SystemExit(f"[오류] {path} 에 *_migrated_suffix.json 이 없습니다.")
        path = files[-1]
    data = json.loads(path.read_text(encoding="utf-8"))
    data["_file"] = path.name
    return data


def load_idmap(path: Path | None) -> dict[str, set[str]]:
    """{카테고리: Wave2 이관 데이터가 연결된 Cloud ID 집합} — html 표의 cloudId 열."""
    out: dict[str, set[str]] = {}
    if not path:
        return out

    def read(name: str) -> str | None:
        if path.is_dir():
            f = path / name
            return f.read_text(encoding="utf-8", errors="replace") if f.is_file() else None
        with zipfile.ZipFile(path) as z:
            hit = next((n for n in z.namelist() if n.endswith(name)), None)
            return z.read(hit).decode("utf-8", "replace") if hit else None

    for cat, name in IDMAP_FILES.items():
        text = read(name)
        if text is None:
            continue
        ids = set()
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", text, re.S)[1:]:
            cells = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip()
                     for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, re.S)]
            if len(cells) >= 3:
                ids.add(cells[2])
        out[cat] = ids
    return out


def load_report(path: Path | None) -> dict[str, Any]:
    if not path:
        return {}
    summary = next(iter(sorted(path.glob("Summary*.csv"))), None)
    attention = next(iter(sorted(path.glob("Requires attention*.csv"))), None)
    out: dict[str, Any] = {"folder": path.name}
    if summary:
        for r in csv.DictReader(summary.open(encoding="utf-8-sig")):
            if r.get("Type") == "Custom fields" and not r.get("Project"):
                out["cf"] = {k: r.get(k, "") for k in ("Number in migration", "Successfully migrated", "Not migrated")}
    if attention:
        types: collections.Counter[str] = collections.Counter()
        names: list[str] = []
        for r in csv.DictReader(attention.open(encoding="utf-8-sig")):
            if r.get("Entity type") == "Custom field":
                m = re.search(r'The "([^"]+)" custom field type', r.get("Problem description", ""))
                types[m.group(1) if m else "기타"] += 1
                names.append(r.get("Entity name", ""))
        out["cf_unsupported"] = {"count": len(names), "types": types.most_common()}
    return out


# ── 칸 내용 만들기 ───────────────────────────────────────────

def entity_items(cat: str, scan: dict[str, Any], wave2: dict[str, set[str]]) -> tuple[list[str], int, int | None]:
    """(목록 html li 들, 건수, Wave2 연결 건수 또는 None=매핑 정보 없음)."""
    c = (scan.get("categories") or {}).get(cat) or {}
    items, linked = [], 0
    ids = wave2.get(cat)
    for e in c.get("suffix", []):
        w2 = ids is not None and str(e.get("id")) in ids
        linked += w2
        base_ids = [str(x) for x in e.get("base_ids") or [] if str(x).isdigit()]  # 워크플로우 UUID 등은 생략
        base = (f"기존 <code>{esc(e.get('base_name'))}</code>"
                + (f" (ID {esc(', '.join(base_ids))})" if base_ids else "")
                if e.get("base_exists") else "<em>동명 기존 항목 없음</em>")
        scope = f" · {esc(e.get('group') or e.get('scope'))}" if e.get("group") else ""
        mark = (re.search(r"Migrated on ([^)]*)", e.get("description") or "") or [None, ""])[1]
        name = esc(e.get("name"))
        link = e.get("link")
        label = '<a href="' + esc(link) + '">' + name + "</a>" if link else name
        eid = f" (ID {esc(e.get('id'))})" if str(e.get("id", "")).isdigit() else ""
        items.append(f"<li><p>{label}{eid}{scope} → {base}"
                     + (f" · 이관 {esc(mark)}" if mark else "")
                     + (" · <strong>Wave2 매핑</strong>" if w2 else "") + "</p></li>")
    return items, len(c.get("suffix", [])), (linked if ids is not None else None)


def cells_for(row: str, scan: dict[str, Any], wave2: dict[str, set[str]], report: dict[str, Any]) -> tuple[str, str]:
    """(건수 칸 html, 상세 목록 칸 html)."""
    cat, extra = ROWS[row]
    if cat is None:  # Custom Field
        cf, un = report.get("cf"), report.get("cf_unsupported")
        if not cf and not un:
            return "<p>-</p>", "<p>Post-migration 리포트가 없어 채우지 못함 (--report)</p>"
        parts = ["<p>접미사 스캔 대상 아님 — Cloud 는 필드 이름 중복을 허용하고 접미사를 그대로 두기로 함</p>"]
        if cf:
            parts.append(f"<p>Post-migration 리포트: 이관 대상 {esc(cf['Number in migration'])} · "
                         f"이관 {esc(cf['Successfully migrated'])} · <strong>미이관 {esc(cf['Not migrated'])}</strong></p>")
        if un:
            parts.append(f"<p>미지원 필드 구성 {un['count']}건: "
                         + ", ".join(f"{esc(t)} {n}" for t, n in un["types"]) + "</p>")
        count = f"<p><strong>{esc(cf['Not migrated'])}</strong></p><p>(미이관)</p>" if cf else "<p>-</p>"
        return count, "".join(parts)

    items, n, linked = entity_items(cat, scan, wave2)
    c = (scan.get("categories") or {}).get(cat) or {}
    count = f"<p><strong>{n}</strong></p>"
    if linked is not None:
        count += f"<p>(Wave2 매핑 {linked})</p>"
    body = []
    if row == "Priority Scheme":
        body.append("<p>Priority Scheme 은 스캔 대상이 아님 — 우선순위(Priority) 이름 접미사 결과</p>")
    body.append(f"<ul>{''.join(items)}</ul>" if items else "<p>(migrated) 접미사 없음</p>")
    if c.get("total") is not None:
        body.append(f"<p>사이트 전체 {c['total']:,}개 중 접미사 {n}개 · 동명 기존 존재(통합 후보) {c.get('merge_candidates', 0)}개"
                    + (f" · 설명에 이관 표시만 있는 항목 {len(c.get('desc_only') or [])}개" if c.get("desc_only") else "")
                    + "</p>")
    if row == "Status":
        dec = [e for e in c.get("desc_only") or [] if re.search(r"Dec 2026", e.get("description") or "")]
        if dec:
            body.append(f"<p>참고: 설명에 '(Migrated on … Dec 2026)' 만 있는 상태 {len(dec)}개 — 이름 접미사 없음(중복 아님, Wave2 신규)</p>")
    for x in extra:
        xi, xn, xl = entity_items(x, scan, wave2)
        title = ((scan.get("categories") or {}).get(x) or {}).get("title", x)
        body.append(f"<p><strong>{esc(title)} {xn}</strong>" + (f" (Wave2 매핑 {xl})" if xl is not None else "") + "</p>"
                    + (f"<ul>{''.join(xi)}</ul>" if xi else ""))
    return count, "".join(body)


# ── 페이지 본문 바꾸기 ───────────────────────────────────────

def fill_storage(storage: str, scan: dict[str, Any], wave2: dict[str, set[str]], report: dict[str, Any]
                 ) -> tuple[str, dict[str, str], list[str]]:
    """표의 행마다 2·3번째 칸 내용만 교체. (새 본문, {행: 건수 요약}, 페이지에서 못 찾은 행)."""
    done: dict[str, str] = {}

    def repl_row(m: re.Match) -> str:
        tr = m.group(0)
        head = re.search(r"<h\d[^>]*>(.*?)</h\d>", tr, re.S)
        row = html.unescape(re.sub(r"<[^>]+>", "", head.group(1))).strip() if head else ""
        if row not in ROWS:
            return tr
        tds = list(re.finditer(r"(<td\b[^>]*>)(.*?)(</td>)", tr, re.S))
        if len(tds) < 3:
            return tr
        count, detail = cells_for(row, scan, wave2, report)
        done[row] = re.sub(r"<[^>]+>", " ", count).split()[0] if count else ""
        out, last = [], 0
        for i, td in enumerate(tds):
            if i in (1, 2):
                out.append(tr[last:td.start()] + td.group(1) + (count if i == 1 else detail) + td.group(3))
                last = td.end()
        out.append(tr[last:])
        return "".join(out)

    new = re.sub(r"<tr\b[^>]*>.*?</tr>", repl_row, storage, flags=re.S)
    note = (f"<p>{NOTE_MARKER} 건수·상세 목록 자동 채움 — (migrated) 접미사 스캔 {esc(scan.get('scanned_at'))} "
            f"({esc(scan.get('_file'))}, {esc(scan.get('site'))})"
            + (f" · Post-migration 리포트 {esc(report.get('folder'))}" if report.get("folder") else "")
            + " · 'Wave2 매핑' = JCMA ID 매핑에서 Wave2 이관 데이터가 이 Cloud 항목에 연결됨</p>")
    if NOTE_MARKER in new:
        new = re.sub(rf"<p>{re.escape(NOTE_MARKER)}.*?</p>", lambda _: note, new, count=1, flags=re.S)
    else:
        new = new.replace("</table>", "</table>" + note, 1)
    return new, done, [r for r in ROWS if r not in done]


# ── Confluence ───────────────────────────────────────────────

class Conf:
    def __init__(self):
        domain = (env.get("CONF_DOMAIN") or "cloud-osci.atlassian.net").replace("https://", "").rstrip("/")
        email = env.require("CONF_EMAIL", "Confluence 계정 이메일")
        token = env.require("CONF_API_TOKEN", "Confluence API 토큰", secret=True)
        self.base = f"https://{domain}"
        auth = base64.b64encode(f"{email}:{token}".encode()).decode()
        self.headers = {"Authorization": f"Basic {auth}", "Accept": "application/json",
                        "Content-Type": "application/json"}
        self.ctx = ssl._create_unverified_context()

    def call(self, method: str, path: str, body: Any = None) -> Any:
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers=self.headers, method=method)
        with urllib.request.urlopen(req, context=self.ctx, timeout=60) as res:
            raw = res.read()
            return json.loads(raw) if raw else None

    def page(self, page_id: str) -> tuple[str, str, int]:
        d = self.call("GET", f"/wiki/api/v2/pages/{page_id}?body-format=storage")
        return d["body"]["storage"]["value"], d.get("title", ""), d.get("version", {}).get("number", 0)

    def update(self, page_id: str, title: str, version: int, storage: str) -> int:
        d = self.call("PUT", f"/wiki/api/v2/pages/{page_id}", {
            "id": page_id, "status": "current", "title": title,
            "body": {"representation": "storage", "value": storage},
            "version": {"number": version + 1, "message": "fill_entity_page: 건수·상세 목록"}})
        return (d or {}).get("version", {}).get("number", version + 1)


def main(argv: list[str] | None = None, storage: str | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scan", type=Path, required=True, help="*_migrated_suffix.json 파일 또는 폴더")
    ap.add_argument("--idmap", type=Path, help="JCMA ID 매핑 zip 또는 폴더")
    ap.add_argument("--report", type=Path, help="Post-migration 리포트 폴더")
    ap.add_argument("--page-id", default=PAGE_ID)
    ap.add_argument("--apply", action="store_true", help="페이지 갱신 (없으면 미리보기)")
    args = ap.parse_args(argv)

    scan = load_scan(args.scan)
    wave2 = load_idmap(args.idmap)
    report = load_report(args.report)
    print(f"스캔: {scan['_file']} ({scan.get('scanned_at')}, 접미사 {scan.get('totals', {}).get('suffix')}건)")
    print(f"ID 매핑: {', '.join(f'{k} {len(v):,}' for k, v in wave2.items()) or '없음'}")
    print(f"리포트: {report.get('folder') or '없음'}")

    conf = None
    title, version = "", 0
    if storage is None:
        conf = Conf()
        storage, title, version = conf.page(args.page_id)
        print(f"페이지: '{title}' (버전 {version})")
    new, done, missing = fill_storage(storage, scan, wave2, report)
    print("\n채울 내용 (건수):")
    for row in ROWS:
        print(f"  {row:26s} {done.get(row, '— 페이지에 행 없음')}")
    if missing:
        print(f"  ⚠ 페이지에서 찾지 못한 행: {', '.join(missing)}")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    preview = OUTPUT_DIR / "entity_page_preview.html"
    preview.write_text(f"<html><meta charset='utf-8'><body>{new}</body></html>", encoding="utf-8")
    print(f"\n미리보기: {preview}")
    if not args.apply or conf is None:
        print("페이지는 바꾸지 않았습니다. 적용하려면 --apply")
        return 0
    v = conf.update(args.page_id, title, version, new)
    print(f"페이지 갱신: 버전 {version} → {v}  {PAGE_URL}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
