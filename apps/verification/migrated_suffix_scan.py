#!/usr/bin/env python3
"""Migrated 접미사 스캔 - 사이트 전체 Jira 설정 객체의 (migrated)/(migrated N) 현황 (조회 전용).

JCMA가 이름 충돌을 피하려고 붙인 `(migrated)` / `(migrated N)` 접미사를 15개 객체 유형에서 찾고,
접미사를 뗀 이름(base_name)의 기존 객체가 있는지(= 통합 후보), 설명에 `(Migrated on ...)` 마커가
있는지 표시한다. Confluence 페이지 "[현황] Migrated 접미사 스캔 결과" 형식을 따른다.

  - 집계 대상은 이름에 붙은 접미사. 설명에만 마커가 있는 항목은 별도 CSV로 분리한다.
  - 기존동명존재=Y 는 정리 가이드의 케이스 A(기존 객체로 통합 후 삭제) 후보.
  - 상태는 팀관리형까지 보려고 /statuses/search 를 쓴다.
  - 링크는 관리자 목록 페이지 URL (항목 이름으로 Ctrl+F). MCAS 링크는 *.mcas.ms 프록시용.

접속 정보 (--target)
  SANDBOX / OPS : env 의 JIRA_CLOUD_<target>_URL / _ADMIN_EMAIL / _API_TOKEN
  AUTH          : env 의 CONF_DOMAIN / CONF_EMAIL / CONF_API_TOKEN (예전 auth.py 계정)

출력 (기본: apps/verification/output/)
  <label>_migrated_suffix.json / .csv / .md / .confluence.html
  <label>_migrated_desc_marker.csv, <label>_migrated_suffix_errors.log

인자 없이 실행하면 대화형으로 물어봅니다.
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Sequence
from urllib.parse import urlsplit

sys.path.insert(0, str(next(p for p in Path(__file__).resolve().parents if (p / "env.py").is_file())))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import env  # noqa: E402
from common.cli import command_line, confirm, is_interactive, prompt_menu, prompt_value  # noqa: E402
from duplicate_entities import ApiError, CloudClient, ErrorLog, NotFound, log  # noqa: E402

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT = SCRIPT_DIR / "output"
KST = timezone(timedelta(hours=9))

SUFFIX_RE = re.compile(r"\s*\(migrated(?:\s+(\d+))?\)\s*$", re.IGNORECASE)
DESC_MARKER_RE = re.compile(r"\(Migrated on [^)]*\)", re.IGNORECASE)

# (키, 표시 이름, 관리자 목록 페이지 경로)
CATEGORIES: list[tuple[str, str, str]] = [
    ("status", "상태 (Status)", "/secure/admin/ViewStatuses.jspa"),
    ("workflow", "워크플로우 (Workflow)", "/jira/settings/issues/workflows"),
    ("workflowscheme", "워크플로우 스킴 (Workflow Scheme)", "/secure/admin/ViewWorkflowSchemes.jspa"),
    ("issuetype", "업무 유형 (Issue Type)", "/jira/settings/issues/issue-types"),
    ("issuetypescheme", "업무 유형 스킴 (Issue Type Scheme)", "/jira/settings/issues/issue-type-schemes"),
    ("screen", "화면 (Screen)", "/jira/settings/issues/screens"),
    ("screenscheme", "화면 스킴 (Screen Scheme)", "/jira/settings/issues/screen-schemes"),
    ("issuetypescreenscheme", "업무 유형 화면 스킴 (Issue Type Screen Scheme)",
     "/jira/settings/issues/issue-type-screen-schemes"),
    ("permissionscheme", "권한 스킴 (Permission Scheme)", "/secure/admin/ViewPermissionSchemes.jspa"),
    ("notificationscheme", "알림 스킴 (Notification Scheme)", "/secure/admin/ViewNotificationSchemes.jspa"),
    ("issuesecurityscheme", "이슈 보안 스킴 (Issue Security Scheme)", "/secure/admin/ViewIssueSecuritySchemes.jspa"),
    ("priority", "우선순위 (Priority)", "/secure/admin/ViewPriorities.jspa"),
    ("securitylevel", "보안 레벨 (Security Level)", "/secure/admin/ViewIssueSecuritySchemes.jspa"),
    ("customfield", "사용자 정의 필드 (Custom Field)", "/secure/admin/ViewCustomFields.jspa"),
    ("priorityscheme", "우선순위 스킴 (Priority Scheme)", "/jira/settings/issues/priority-schemes"),
]
CATEGORY_KEYS = [c[0] for c in CATEGORIES]
TITLES = {c[0]: c[1] for c in CATEGORIES}
ADMIN_PATHS = {c[0]: c[2] for c in CATEGORIES}

API = "/rest/api/3"


# ── 이름 규칙 ────────────────────────────────────────────────

def split_suffix(name: str | None) -> tuple[str, int | None] | None:
    """'X (migrated 3)' → ('X', 3), 'X (migrated)' → ('X', 1). 접미사가 없으면 None."""
    if not name:
        return None
    m = SUFFIX_RE.search(name)
    if not m:
        return None
    return name[: m.start()].rstrip(), int(m.group(1)) if m.group(1) else 1


def name_key(name: str) -> str:
    return " ".join(name.split()).casefold()


def has_desc_marker(description: str | None) -> bool:
    return bool(description) and bool(DESC_MARKER_RE.search(description))


# ── 수집 ─────────────────────────────────────────────────────

def _item(raw: dict[str, Any], *, id_key: str = "id", name_key_: str = "name", group: str | None = None,
          extra: dict[str, Any] | None = None) -> dict[str, Any]:
    rid = raw.get(id_key)
    name = raw.get(name_key_)
    if isinstance(rid, dict):  # workflow/search: {"id": {"name", "entityId"}}
        name = name or rid.get("name")
        rid = rid.get("entityId") or rid.get("name")
    return {"id": str(rid) if rid is not None else "", "name": name or "", "description": raw.get("description") or "",
            "group": group, **(extra or {})}


class Scanner:
    def __init__(self, client: CloudClient, errors: ErrorLog, only: set[str]):
        self.client = client
        self.errors = errors
        self.only = only

    # 유형별 조회 함수: list[dict(id, name, description, group, ...)]
    def fetch_status(self) -> list[dict[str, Any]]:
        out = []
        for s in self.client.paginate(f"{API}/statuses/search", page_size=200):
            scope = s.get("scope") or {}
            proj = (scope.get("project") or {}).get("id")
            out.append(_item(s, extra={"scope": f"PROJECT:{proj}" if proj else scope.get("type", "GLOBAL")}))
        return out

    def fetch_workflow(self) -> list[dict[str, Any]]:
        return [_item(w) for w in self.client.paginate(f"{API}/workflow/search", page_size=200)]

    def fetch_workflowscheme(self) -> list[dict[str, Any]]:
        return [_item(w) for w in self.client.paginate(f"{API}/workflowscheme")]

    def fetch_issuetype(self) -> list[dict[str, Any]]:
        out = []
        for t in self.client.get(f"{API}/issuetype") or []:
            proj = ((t.get("scope") or {}).get("project") or {}).get("id")
            out.append(_item(t, extra={"scope": f"PROJECT:{proj}" if proj else "GLOBAL"}))
        return out

    def fetch_issuetypescheme(self) -> list[dict[str, Any]]:
        return [_item(s) for s in self.client.paginate(f"{API}/issuetypescheme")]

    def fetch_screen(self) -> list[dict[str, Any]]:
        return [_item(s) for s in self.client.paginate(f"{API}/screens", page_size=100)]

    def fetch_screenscheme(self) -> list[dict[str, Any]]:
        return [_item(s) for s in self.client.paginate(f"{API}/screenscheme")]

    def fetch_issuetypescreenscheme(self) -> list[dict[str, Any]]:
        return [_item(s) for s in self.client.paginate(f"{API}/issuetypescreenscheme")]

    def fetch_permissionscheme(self) -> list[dict[str, Any]]:
        data = self.client.get(f"{API}/permissionscheme") or {}
        return [_item(s) for s in data.get("permissionSchemes", [])]

    def fetch_notificationscheme(self) -> list[dict[str, Any]]:
        return [_item(s) for s in self.client.paginate(f"{API}/notificationscheme")]

    def _security_schemes(self) -> list[dict[str, Any]]:
        if not hasattr(self, "_sec_cache"):
            data = self.client.get(f"{API}/issuesecurityschemes") or {}
            self._sec_cache = data.get("issueSecuritySchemes", [])
        return self._sec_cache

    def fetch_issuesecurityscheme(self) -> list[dict[str, Any]]:
        return [_item(s) for s in self._security_schemes()]

    def fetch_priority(self) -> list[dict[str, Any]]:
        try:
            return [_item(p) for p in self.client.paginate(f"{API}/priority/search")]
        except NotFound:
            return [_item(p) for p in self.client.get(f"{API}/priority") or []]

    def fetch_customfield(self) -> list[dict[str, Any]]:
        """사용자 정의 필드 — Cloud 는 이름 중복을 허용해 이관 시 '(migrated)' 가 붙은 채 남는다."""
        try:
            raw = list(self.client.paginate(f"{API}/field/search", [("type", "custom")], page_size=100))
        except NotFound:  # field/search 가 없으면 전체 목록에서 custom 만
            raw = [f for f in self.client.get(f"{API}/field") or [] if f.get("custom")]
        out = []
        for f in raw:
            schema = f.get("schema") or {}
            out.append(_item(f, extra={"scope": (schema.get("custom") or schema.get("type") or "").split(":")[-1]}))
        return out

    def fetch_priorityscheme(self) -> list[dict[str, Any]]:
        return [_item(p) for p in self.client.paginate(f"{API}/priorityscheme")]

    def fetch_securitylevel(self) -> list[dict[str, Any]]:
        names = {str(s.get("id")): s.get("name", "") for s in self._security_schemes()}
        try:
            levels = list(self.client.paginate(f"{API}/issuesecurityschemes/level"))
            return [_item(lv, group=str(lv.get("issueSecuritySchemeId", "")),
                          extra={"scheme": names.get(str(lv.get("issueSecuritySchemeId")), "")}) for lv in levels]
        except NotFound:  # 예전 API: 스킴마다 levels 포함
            out = []
            for sid, sname in names.items():
                data = self.client.get(f"{API}/issuesecurityschemes/{sid}") or {}
                out += [_item(lv, group=sid, extra={"scheme": sname}) for lv in data.get("levels", [])]
            return out

    def run(self, workers: int) -> dict[str, list[dict[str, Any]] | None]:
        """유형별 객체 목록. 조회 실패한 유형은 None."""
        keys = [k for k in CATEGORY_KEYS if k in self.only]
        result: dict[str, list[dict[str, Any]] | None] = {}

        def job(key: str) -> None:
            fn: Callable[[], list[dict[str, Any]]] = getattr(self, f"fetch_{key}")
            try:
                items = fn()
                result[key] = items
                log(f"  {TITLES[key]}: {len(items)}건")
            except ApiError as exc:
                result[key] = None
                self.errors.add(key, "list", exc)
                log(f"  {TITLES[key]}: 조회 실패 (HTTP {exc.status}) - 오류 로그 참고")

        # 보안 스킴 목록은 두 유형이 같이 쓰므로 먼저 읽어 둔다
        if {"issuesecurityscheme", "securitylevel"} & set(keys):
            try:
                self._security_schemes()
            except ApiError:
                pass
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            list(pool.map(job, keys))
        return {k: result.get(k) for k in keys}


# ── 분석 ─────────────────────────────────────────────────────

def analyze(key: str, items: list[dict[str, Any]], site_url: str, mcas: bool) -> dict[str, Any]:
    """접미사 항목 / 설명 마커만 있는 항목을 나누고 기존동명 존재 여부를 붙인다."""
    plain: dict[tuple[str | None, str], list[str]] = {}
    for it in items:
        if not split_suffix(it["name"]):
            plain.setdefault((it.get("group"), name_key(it["name"])), []).append(it["id"])

    link = site_url.rstrip("/") + ADMIN_PATHS[key]
    mcas_link = mcas_url(link) if mcas else ""
    suffixed, desc_only = [], []
    for it in items:
        split = split_suffix(it["name"])
        marker = has_desc_marker(it["description"])
        if split:
            base, n = split
            base_ids = plain.get((it.get("group"), name_key(base)), [])
            suffixed.append({**it, "base_name": base, "migrated_no": n, "base_exists": bool(base_ids),
                             "base_ids": base_ids, "desc_marker": marker, "link": link, "mcas_link": mcas_link})
        elif marker:
            desc_only.append(it)
    suffixed.sort(key=lambda r: (not r["base_exists"], name_key(r["base_name"]), r["migrated_no"], r["name"]))
    desc_only.sort(key=lambda r: name_key(r["name"]))
    return {"title": TITLES[key], "total": len(items), "suffix": suffixed,
            "merge_candidates": sum(1 for r in suffixed if r["base_exists"]), "desc_only": desc_only}


def mcas_url(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}.mcas.ms{parts.path}" + (f"?{parts.query}" if parts.query else "")


def build_report(raw: dict[str, list[dict[str, Any]] | None], *, site: str, link_site: str, mcas: bool,
                 errors: int) -> dict[str, Any]:
    cats: dict[str, Any] = {}
    for key, items in raw.items():
        if items is None:
            cats[key] = {"title": TITLES[key], "error": True, "total": None, "suffix": [], "merge_candidates": 0,
                         "desc_only": []}
        else:
            cats[key] = analyze(key, items, link_site, mcas)
    ok = [c for c in cats.values() if not c.get("error")]
    return {
        "site": site, "link_site": link_site,
        "scanned_at": datetime.now(KST).strftime("%Y-%m-%d %H:%M KST"),
        "totals": {"suffix": sum(len(c["suffix"]) for c in ok), "all": sum(c["total"] for c in ok),
                   "merge_candidates": sum(c["merge_candidates"] for c in ok),
                   "desc_only": sum(len(c["desc_only"]) for c in ok)},
        "errors": errors, "categories": cats,
    }


# ── 출력 ─────────────────────────────────────────────────────

def yn(v: bool) -> str:
    return "Y" if v else "N"


def write_csvs(report: dict[str, Any], suffix_path: Path, desc_path: Path) -> None:
    with open(suffix_path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["category", "category_title", "entity_id", "name", "base_name", "base_exists", "base_ids",
                    "desc_marker", "description", "scope", "link", "mcas_link"])
        for key, c in report["categories"].items():
            for r in c["suffix"]:
                w.writerow([key, c["title"], r["id"], r["name"], r["base_name"], yn(r["base_exists"]),
                            ";".join(r["base_ids"]), yn(r["desc_marker"]), r["description"],
                            r.get("scope") or r.get("scheme") or "", r["link"], r["mcas_link"]])
    with open(desc_path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["category", "category_title", "entity_id", "name", "description", "scope"])
        for key, c in report["categories"].items():
            for r in c["desc_only"]:
                w.writerow([key, c["title"], r["id"], r["name"], r["description"],
                            r.get("scope") or r.get("scheme") or ""])


def _num(v: int | None) -> str:
    return "조회 실패" if v is None else f"{v:,}"


def summary_rows(report: dict[str, Any]) -> list[list[str]]:
    rows = []
    for c in report["categories"].values():
        if c.get("error"):
            rows.append([c["title"], "조회 실패", "-", "-", "-"])
        else:
            rows.append([c["title"], _num(len(c["suffix"])), _num(c["total"]), _num(c["merge_candidates"]),
                         _num(len(c["desc_only"]))])
    t = report["totals"]
    rows.append(["합계", _num(t["suffix"]), _num(t["all"]), _num(t["merge_candidates"]), _num(t["desc_only"])])
    return rows


SUMMARY_HEAD = ["엔티티 유형", "접미사 발견", "전체", "통합후보(동명존재)", "설명마커만(별도 파일)"]


def markdown_report(report: dict[str, Any], desc_file: str) -> str:
    t = report["totals"]
    esc = lambda s: str(s).replace("|", "\\|").replace("\n", " ")  # noqa: E731
    out = [f"# Migrated 접미사 스캔 결과 — {urlsplit(report['site']).netloc}", "",
           f"대상 사이트: {report['site']} | 스캔 일시: {report['scanned_at']} | "
           f"총 접미사 발견: {t['suffix']:,}건 (전체 {t['all']:,}건 중) | 통합 후보: {t['merge_candidates']:,}건", "",
           "## 요약", "", "| " + " | ".join(SUMMARY_HEAD) + " |", "|" + "---|" * len(SUMMARY_HEAD)]
    out += ["| " + " | ".join(r) + " |" for r in summary_rows(report)]
    for c in report["categories"].values():
        if not c["suffix"]:
            continue
        out += ["", f"## {c['title']} {len(c['suffix'])}", "",
                "| 이름 | 기존동명존재 | 설명 마커 | base_name | 설명 | 링크 |", "|---|---|---|---|---|---|"]
        for r in c["suffix"]:
            links = f"[열기]({r['link']})" + (f" / [MCAS]({r['mcas_link']})" if r["mcas_link"] else "")
            out.append(f"| {esc(r['name'])} | {yn(r['base_exists'])} | {yn(r['desc_marker'])} | "
                       f"{esc(r['base_name'])} | {esc(r['description'])} | {links} |")
    out += ["", f"설명에만 `(Migrated on ...)` 마커가 있는 항목 {t['desc_only']:,}건은 정리 대상이 아니므로 "
                f"`{desc_file}` 로 분리했습니다."]
    return "\n".join(out) + "\n"


def _status_macro(v: bool) -> str:
    if not v:
        return "N"
    return ('<ac:structured-macro ac:name="status"><ac:parameter ac:name="colour">Green</ac:parameter>'
            '<ac:parameter ac:name="title">Y</ac:parameter></ac:structured-macro>')


def _row(cells: Sequence[str], header: bool = False) -> str:
    tag = "th" if header else "td"
    return "<tr>" + "".join(f"<{tag}>{c}</{tag}>" for c in cells) + "</tr>"


def confluence_storage(report: dict[str, Any], desc_file: str) -> str:
    """Confluence storage 형식 본문 (REST로 페이지 갱신하거나 소스 편집기에 붙여 넣기용)."""
    e = html.escape
    t = report["totals"]
    host = urlsplit(report["link_site"]).netloc.split(".")[0]
    parts = ["<h2>개요</h2>",
             f"<p>JCMA Phased 마이그레이션 이후 동명 충돌을 피하려고 자동으로 붙은 <code>(migrated)</code> / "
             f"<code>(migrated N)</code> 접미사의 발생 현황을 Jira REST API로 자동 수집한 결과입니다.</p>",
             f"<p><strong>대상 사이트:</strong> {e(urlsplit(report['site']).netloc)} &nbsp;|&nbsp; "
             f"<strong>스캔 일시:</strong> {e(report['scanned_at'])} &nbsp;|&nbsp; "
             f"<strong>총 접미사 발견:</strong> {t['suffix']:,}건 (전체 {t['all']:,}건 중) &nbsp;|&nbsp; "
             f"<strong>통합 후보:</strong> {t['merge_candidates']:,}건</p>",
             "<h2>요약</h2>", "<table><tbody>", _row([e(h) for h in SUMMARY_HEAD], header=True)]
    parts += [_row([e(c) for c in r]) for r in summary_rows(report)]
    parts.append("</tbody></table>")
    for c in report["categories"].values():
        if not c["suffix"]:
            continue
        parts += [f"<h2>{e(c['title'])} {len(c['suffix'])}</h2>", "<table><tbody>",
                  _row(["이름", "기존동명존재", "Description 에 추가된 마커", "base_name", "설명",
                        f"링크({e(host)})"] + ([f"MCAS({e(host)})"] if c["suffix"][0]["mcas_link"] else []),
                       header=True)]
        for r in c["suffix"]:
            cells = [e(r["name"]), _status_macro(r["base_exists"]), _status_macro(r["desc_marker"]),
                     e(r["base_name"]), e(r["description"]), f'<a href="{e(r["link"])}">열기</a>']
            if r["mcas_link"]:
                cells.append(f'<a href="{e(r["mcas_link"])}">MCAS</a>')
            parts.append(_row(cells))
        parts.append("</tbody></table>")
    parts += ["<h2>참고: Description 에만 마커가 있는 항목</h2>",
              f"<p>이름엔 접미사가 없지만 설명에 <code>(Migrated on ...)</code> 마커가 있는 항목 {t['desc_only']:,}건은 "
              f"정리 대상이 아니므로 <code>{e(desc_file)}</code> 로 분리했습니다.</p>"]
    return "\n".join(parts) + "\n"


def print_summary(report: dict[str, Any]) -> None:
    rows = [SUMMARY_HEAD] + summary_rows(report)
    widths = [max(_w(r[i]) for r in rows) for i in range(len(SUMMARY_HEAD))]
    print()
    for i, r in enumerate(rows):
        print("  " + "  ".join(c + " " * (widths[j] - _w(c)) for j, c in enumerate(r)))
        if i == 0 or i == len(rows) - 2:
            print("  " + "  ".join("-" * w for w in widths))


def _w(s: str) -> int:  # 한글 폭 2칸
    return sum(2 if ord(ch) > 0x2E80 else 1 for ch in s)


# ── 실행 ─────────────────────────────────────────────────────

def credentials(target: str) -> tuple[str, str, str]:
    if target == "AUTH":
        url = env.get("CONF_DOMAIN") or env.require("CONF_DOMAIN", "사이트 도메인 (예: xxx.atlassian.net)")
        email = env.get("CONF_EMAIL") or env.require("CONF_EMAIL", "계정 이메일")
        token = env.get("CONF_API_TOKEN") or env.require("CONF_API_TOKEN", "API 토큰", secret=True)
    else:
        cloud = env.jira_cloud(target)
        p = f"JIRA_CLOUD_{target}"
        url = cloud["url"] or env.require(f"{p}_URL", f"Jira Cloud {target} URL")
        email = cloud["email"] or env.require(f"{p}_ADMIN_EMAIL", f"Jira Cloud {target} 관리자 이메일")
        token = cloud["token"] or env.require(f"{p}_API_TOKEN", f"Jira Cloud {target} API 토큰", secret=True)
    url = url.strip().rstrip("/")
    if not url.startswith("http"):
        url = "https://" + url
    return url, email, token


def default_label(site: str) -> str:
    return f"{urlsplit(site).netloc.split('.')[0]}_{datetime.now(KST):%Y%m%d}"


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", choices=["SANDBOX", "OPS", "AUTH"], type=str.upper, default="SANDBOX",
                    help="접속 정보 묶음 (AUTH = CONF_DOMAIN/CONF_EMAIL/CONF_API_TOKEN)")
    ap.add_argument("--link-url", help="표의 관리자 링크에 쓸 사이트 URL (기본: 스캔한 사이트)")
    ap.add_argument("--no-mcas", action="store_true", help="MCAS(*.mcas.ms) 링크 열을 넣지 않음")
    ap.add_argument("--label", help="산출물 파일명 앞부분 (기본: <사이트>_<날짜>)")
    ap.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    ap.add_argument("--workers", type=int, default=4, help="동시에 조회할 유형 수 (기본 4)")
    ap.add_argument("--rate", type=float, default=8.0, help="초당 최대 요청 수 (기본 8)")
    ap.add_argument("--only", help=f"일부 유형만 (쉼표 구분): {','.join(CATEGORY_KEYS)}")
    return ap


def wizard(args: argparse.Namespace) -> argparse.Namespace:
    print("\n=== Migrated 접미사 스캔 (사이트 전체, 조회 전용) ===")
    opts = ["SANDBOX", "OPS", "AUTH"]
    labels = ["SANDBOX (JIRA_CLOUD_SANDBOX_*)", "OPS (JIRA_CLOUD_OPS_*)", "AUTH (CONF_DOMAIN/EMAIL/API_TOKEN)"]
    args.target = opts[prompt_menu("접속 대상", labels, opts.index(args.target))]
    link = prompt_value("관리자 링크에 쓸 사이트 URL (엔터 = 스캔한 사이트)", args.link_url)
    args.link_url = link or None
    args.no_mcas = not confirm("MCAS(*.mcas.ms) 링크도 넣을까요?", default=not args.no_mcas)
    return args


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    interactive = argv is None and is_interactive()
    if interactive:
        args = wizard(args)
    only = set(CATEGORY_KEYS)
    if args.only:
        only = {s.strip().lower() for s in args.only.split(",") if s.strip()}
        bad = only - set(CATEGORY_KEYS)
        if bad:
            parser.error(f"알 수 없는 유형: {', '.join(sorted(bad))}")

    url, email, token = credentials(args.target)
    link_site = (args.link_url or url).rstrip("/")
    if not link_site.startswith("http"):
        link_site = "https://" + link_site
    label = args.label or default_label(url)

    if interactive:
        label = prompt_value("산출물 이름 앞부분", label)
        print(f"\n  사이트    : {url}\n  링크 사이트: {link_site}\n  유형      : {len(only)}개"
              f"\n  출력 폴더 : {args.output_dir}")
        if not confirm("스캔을 시작할까요? (GET 요청만 보냅니다)"):
            return 1

    args.output_dir.mkdir(parents=True, exist_ok=True)
    base = args.output_dir / f"{label}_migrated_suffix"
    errors = ErrorLog(base.with_name(base.name + "_errors.log"))
    client = CloudClient(url, email, token, rate=args.rate)
    started = time.monotonic()

    log(f"스캔 시작: {url}")
    raw = Scanner(client, errors, only).run(args.workers)
    if all(v is None for v in raw.values()):
        log("모든 유형 조회에 실패했습니다. 인증 정보·관리자 권한을 확인해 주세요.")
        return 2
    report = build_report(raw, site=url, link_site=link_site, mcas=not args.no_mcas, errors=errors.count)

    desc_path = args.output_dir / f"{label}_migrated_desc_marker.csv"
    json_path, csv_path = base.with_suffix(".json"), base.with_suffix(".csv")
    md_path, conf_path = base.with_suffix(".md"), base.with_suffix(".confluence.html")
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    write_csvs(report, csv_path, desc_path)
    md_path.write_text(markdown_report(report, desc_path.name), encoding="utf-8")
    conf_path.write_text(confluence_storage(report, desc_path.name), encoding="utf-8")

    print_summary(report)
    log(f"요청 {client.request_count}건 (재시도 {client.retry_count}건), {time.monotonic() - started:.0f}초")
    for p in (json_path, csv_path, desc_path, md_path, conf_path):
        log(f"저장: {p}")
    if errors.count:
        log(f"조회 실패 {errors.count}건 → {errors.path}")

    if interactive:
        opts = [("--target", args.target), ("--link-url", args.link_url or ""), ("--label", label)]
        if args.no_mcas:
            opts.append(("--no-mcas", None))
        print("\n다음에는 이 명령으로 바로 실행할 수 있습니다:")
        print("  " + command_line(str(Path(__file__).resolve().relative_to(env.ROOT)), opts))
    return 0 if not errors.count else 3


if __name__ == "__main__":
    sys.exit(main())
