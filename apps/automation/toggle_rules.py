#!/usr/bin/env python3
"""Jira DC Automation 룰 끄기(OFF) + 스냅샷 + 원복(ON) — 대상은 항상 projects 파일 기준.

off      projects 파일(data/projects.txt)의 프로젝트에만 걸린 ENABLED 룰을 끕니다.
         끄기 전에 스냅샷(룰 원본 JSON + 이전 상태)을 저장하고, 한 건 처리할 때마다 결과를 기록합니다.
restore  스냅샷에서 "이 스크립트가 끈" 룰만 다시 켭니다. (원래 꺼져 있던 룰은 건드리지 않음)

대상 판정
  - 룰의 프로젝트가 모두 projects 파일 안   → 대상
  - 파일 안 + 밖 프로젝트가 섞인 룰(멀티)   → 기본 제외, --include-mixed 일 때만 대상
  - 글로벌 룰(프로젝트 지정 없음)            → 항상 제외

룰 목록 (--per-project auto|always|never, 기본 auto)
  - 먼저 관리자 전체 목록(project/GLOBAL/rule)을 읽습니다. 보통 프로젝트 룰도 여기에 다 들어 있습니다.
  - 그 목록에 프로젝트 룰이 하나도 없으면(auto) 경고하고, projects 파일의 프로젝트마다
    project/<프로젝트ID>/rule 을 따로 읽어 합칩니다 (always 면 항상).
  - 프로젝트 목록에서만 보이고 룰에 프로젝트 정보가 없는 룰은 '범위 추정'으로 따로 보여 주고
    기본은 제외합니다 (파일 밖 프로젝트에도 걸렸는지 알 수 없어서). --include-inferred 일 때만 대상.

안전장치
  - 기본은 미리보기. --apply 를 줘야 실제로 바꿉니다 (대화형이면 확인 후 적용).
  - 처음에는 --limit 1 로 한 건만 해 보고 Jira 화면에서 확인하는 것을 권장합니다.
  - 끄는 방법: PUT .../rule/{id}/state 를 먼저 시도하고, 지원하지 않으면(404/405)
    룰 전체를 GET 해서 state 만 바꿔 PUT .../rule/{id} 로 저장합니다 (--method 로 고정 가능).

출력: apps/automation/output/snapshots/automation_off_<target>_<시각>.json (+ .csv · .log)
      미리보기는 ..._preview.json (+ .csv · .log)
      JSON 의 debug 항목과 .log 에 실행 기록(버전·옵션·룰 수집 방식·분류 건수·HTTP 호출·실패 응답·로그)을 남깁니다.
      운영환경에서 문제가 생기면:  python main.py debug apps/automation/output/snapshots  → 개발 PC 에서 분석

사용
  python apps/automation/toggle_rules.py                                  # 대화형
  python apps/automation/toggle_rules.py off --target OPS                 # 미리보기
  python apps/automation/toggle_rules.py off --target OPS --apply --limit 1
  python apps/automation/toggle_rules.py off --target OPS --apply
  python apps/automation/toggle_rules.py restore --snapshot <스냅샷.json>           # 미리보기
  python apps/automation/toggle_rules.py restore --snapshot <스냅샷.json> --apply
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

sys.path.insert(0, str(next(p for p in Path(__file__).resolve().parents if (p / "env.py").is_file())))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import env  # noqa: E402
from common.cli import command_line, confirm, is_interactive, prompt_menu, prompt_value  # noqa: E402
from search_rules import build_session, fetch_rules  # noqa: E402
from search_rules import log as _print_log  # noqa: E402

TRACE: dict[str, list] = {"log": [], "http": []}  # 결과 파일에 넣을 실행 기록


def log(msg: str) -> None:
    _print_log(msg)
    TRACE["log"].append(f"{datetime.now():%H:%M:%S} {msg}")

SCRIPT_DIR = Path(__file__).resolve().parent
SNAPSHOT_DIR = SCRIPT_DIR / "output" / "snapshots"
RULE_API = "/rest/cb-automation/latest/project/GLOBAL/rule"
PROJECT_RULE_API = "/rest/cb-automation/latest/project/{pid}/rule"
PROJECT_RE = re.compile(r"project/(\d+)")
RETRY = {429, 500, 502, 503, 504}


# ── 대상 판정 ────────────────────────────────────────────────

def rule_project_ids(rule: dict[str, Any]) -> set[str] | None:
    """룰이 걸린 프로젝트 ID 집합. 글로벌 룰이면 None."""
    ids: set[str] = set()
    for p in rule.get("projects") or []:
        pid = p.get("projectId") if isinstance(p, dict) else p
        if pid not in (None, ""):
            ids.add(str(pid))
    scope = rule.get("ruleScope") or {}
    for res in scope.get("resources") or []:
        m = PROJECT_RE.search(str(res))
        if m:
            ids.add(m.group(1))
        else:  # site/global 리소스
            return None
    return ids or None


def classify(rules: list[dict[str, Any]], target_ids: dict[str, str], include_mixed: bool,
             include_inferred: bool = False) -> dict[str, list]:
    """target_ids: {project_id: key}. 반환: target / mixed / global / other / already_disabled / inferred."""
    out: dict[str, list] = {"target": [], "mixed": [], "global": [], "other": [], "already_disabled": [],
                            "inferred": []}
    for r in rules:
        ids = rule_project_ids(r)
        if r.get("_scope_inferred") and not include_inferred and ids is not None:
            out["inferred"].append(r)
            continue
        if ids is None:
            out["global"].append(r)
            continue
        inside = ids & target_ids.keys()
        if not inside:
            out["other"].append(r)
            continue
        if inside != ids and not include_mixed:
            out["mixed"].append(r)
            continue
        if str(r.get("state", "")).upper() != "ENABLED":
            out["already_disabled"].append(r)
            continue
        out["target"].append(r)
    return out


ALL_KEYS: dict[str, str] = {}  # 사이트 전체 {project_id: key} — 화면·파일에는 ID 대신 key 를 보여 주기 위함


def key_of(pid: Any) -> str:
    """프로젝트 ID → key (모르면 '?<ID>' — 삭제됐거나 권한 밖 프로젝트)."""
    return ALL_KEYS.get(str(pid)) or f"?{pid}"


def keys_of(rule: dict[str, Any], id_to_key: dict[str, str] | None = None) -> list[str]:
    ids = rule_project_ids(rule) or set()
    return sorted((id_to_key or {}).get(i) or key_of(i) for i in ids)


def _rule_list(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("rules"), list):
        return data["rules"]
    return []


def collect_rules(session: Any, base: str, project_ids: Sequence[str], mode: str = "auto",
                  timeout: int = 60) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """전체 목록 + (필요하면) 프로젝트별 목록을 합친 룰 목록과 수집 정보."""
    rules = [dict(r) for r in fetch_rules(session, base, timeout=timeout)]
    scoped = sum(1 for r in rules if rule_project_ids(r))
    info: dict[str, Any] = {"global_list": len(rules), "global_list_project_rules": scoped,
                            "per_project": False, "added": 0, "inferred": 0, "errors": []}
    log(f"전체 목록(GLOBAL) 룰 {len(rules)}건 — 그중 프로젝트 룰 {scoped}건")
    if mode == "never" or (mode == "auto" and scoped):
        return rules, info
    if mode == "auto":
        log("  [경고] 전체 목록에 프로젝트 룰이 하나도 없습니다 → 프로젝트별 목록을 따로 조회합니다")
    info["per_project"] = True
    seen = {str(r.get("id")) for r in rules}
    found_in: dict[str, set[str]] = {}
    extra: dict[str, dict[str, Any]] = {}
    for i, pid in enumerate(sorted(set(project_ids), key=lambda x: int(x) if str(x).isdigit() else 0), 1):
        resp = request(session, "GET", base + PROJECT_RULE_API.format(pid=pid), timeout=timeout)
        if not resp.ok:
            info["errors"].append(f"{key_of(pid)}: HTTP {resp.status_code}")
            continue
        for r in _rule_list(resp.json()):
            rid = str(r.get("id"))
            if rid in seen:
                continue  # 전체 목록에 이미 있는 룰(글로벌 룰 포함)은 그 정보를 씀
            found_in.setdefault(rid, set()).add(str(pid))
            extra.setdefault(rid, dict(r))
        if i % 50 == 0:
            log(f"  프로젝트별 조회 {i}/{len(set(project_ids))} ({key_of(pid)})")
    for rid, r in extra.items():
        if rule_project_ids(r) is None and not (r.get("ruleScope") or {}).get("resources"):
            r["projects"] = [{"projectId": p} for p in sorted(found_in[rid])]
            r["_scope_inferred"] = True
            info["inferred"] += 1
        r["_found_in_projects"] = sorted(found_in[rid])
        rules.append(r)
    info["added"] = len(extra)
    log(f"  프로젝트별 조회로 룰 {len(extra)}건 추가 (범위 추정 {info['inferred']}건, 실패 {len(info['errors'])}건)")
    for e in info["errors"][:10]:
        log(f"    조회 실패 프로젝트 {e}")
    return rules, info


# ── Jira DC 호출 ─────────────────────────────────────────────

def request(session: Any, method: str, url: str, *, body: Any = None, timeout: int = 60, tries: int = 4) -> Any:
    for attempt in range(tries):
        resp = session.request(method, url, json=body, timeout=timeout)
        if resp.status_code in RETRY and attempt < tries - 1:
            wait = float(resp.headers.get("Retry-After") or 2 ** attempt)
            log(f"  HTTP {resp.status_code} → {wait:.0f}초 후 재시도")
            time.sleep(wait)
            continue
        return resp
    return resp


def project_ids(session: Any, base: str, keys: list[str]) -> tuple[dict[str, str], list[str]]:
    """{project_id: key}, 찾지 못한 키 목록."""
    resp = request(session, "GET", f"{base}/rest/api/2/project")
    if not resp.ok:
        raise SystemExit(f"[오류] 프로젝트 목록 조회 실패 HTTP {resp.status_code}: {resp.text[:200]}")
    projects = resp.json()
    ALL_KEYS.clear()
    ALL_KEYS.update({str(p["id"]): p["key"].upper() for p in projects})
    by_key = {p["key"].upper(): str(p["id"]) for p in projects}
    found = {by_key[k.upper()]: k.upper() for k in keys if k.upper() in by_key}
    missing = [k for k in keys if k.upper() not in by_key]
    return found, missing


class Toggler:
    """룰 상태 바꾸기. 관리자 경로(GLOBAL)가 404 면 룰의 프로젝트 경로로 한 번 더 시도."""

    def __init__(self, session: Any, base: str, method: str = "auto"):
        self.session = session
        self.base = base
        self.method = method  # auto | state | full

    def set_state(self, rule_id: Any, value: str, project_id: str | None = None) -> tuple[bool, str, int | None]:
        before = self.method
        ok, how, status = self._set(f"{self.base}{RULE_API}/{rule_id}", value)
        if not ok and status == 404 and project_id:
            self.method = before  # 관리자 경로 404 는 '룰이 거기 없음'일 수 있으니 방식 전환을 되돌림
            label = key_of(project_id)
            log(f"  [{rule_id}] 관리자 경로 404 → 프로젝트 경로({label})로 재시도")
            ok2, how2, status2 = self._set(f"{self.base}{PROJECT_RULE_API.format(pid=project_id)}/{rule_id}", value)
            return (ok2, f"project/{label}:{how2}", status2) if ok2 else (False, f"{how} / project {label} {how2}", status2)
        return ok, how, status

    def _set(self, url: str, value: str) -> tuple[bool, str, int | None]:
        if self.method in ("auto", "state"):
            resp = request(self.session, "PUT", f"{url}/state", body={"value": value})
            if resp.ok:
                self.method = "state"
                return True, "state", resp.status_code
            if self.method == "state" or resp.status_code not in (404, 405):
                return False, f"state HTTP {resp.status_code}: {resp.text[:200]}", resp.status_code
            log(f"  /state 엔드포인트 응답 HTTP {resp.status_code} → 룰 전체 저장(PUT rule) 방식으로 전환")
            self.method = "full"
        resp = request(self.session, "GET", url)
        if not resp.ok:
            return False, f"GET HTTP {resp.status_code}: {resp.text[:200]}", resp.status_code
        rule = resp.json()
        rule["state"] = value
        resp = request(self.session, "PUT", url, body=rule)
        if resp.ok:
            return True, "full", resp.status_code
        return False, f"PUT HTTP {resp.status_code}: {resp.text[:200]}", resp.status_code


# ── 디버깅 기록 (결과 파일에 함께 저장 → python main.py debug apps/automation/output 로 보내면 됨) ──

class TracingSession:
    """HTTP 호출마다 메서드·경로·상태·소요시간(실패면 응답 앞부분)을 TRACE 에 남기는 session 래퍼."""

    def __init__(self, session: Any):
        self._s = session

    def _record(self, method: str, url: str, resp: Any, started: float) -> Any:
        from urllib.parse import urlparse
        item = {"at": datetime.now().strftime("%H:%M:%S"), "method": method, "path": urlparse(url).path,
                "status": getattr(resp, "status_code", None), "ms": int((time.time() - started) * 1000)}
        if resp is not None and not getattr(resp, "ok", True):
            item["body"] = (getattr(resp, "text", "") or "")[:300]
        TRACE["http"].append(item)
        return resp

    def request(self, method: str, url: str, **kw: Any) -> Any:
        t = time.time()
        try:
            return self._record(method, url, self._s.request(method, url, **kw), t)
        except Exception as exc:
            TRACE["http"].append({"at": datetime.now().strftime("%H:%M:%S"), "method": method, "path": url,
                                  "status": None, "error": f"{type(exc).__name__}: {exc}"[:300]})
            raise

    def get(self, url: str, **kw: Any) -> Any:
        t = time.time()
        return self._record("GET", url, self._s.get(url, **kw), t)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._s, name)


def _version() -> str:
    try:
        import subprocess
        out = subprocess.run(["git", "log", "-1", "--format=%h %ci"], cwd=SCRIPT_DIR, capture_output=True,
                             text=True, timeout=5)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except Exception:  # noqa: BLE001
        pass
    mf = Path(env.ROOT) / "REPO_MANIFEST.json"
    if mf.is_file():
        try:
            m = json.loads(mf.read_text(encoding="utf-8"))
            return f"{m.get('commit', '')} (묶음 {m.get('packed_at', '')}, sync {m.get('last_sync', '')})"
        except Exception:  # noqa: BLE001
            pass
    return "unknown"


def debug_block(args: argparse.Namespace, base: str, **extra: Any) -> dict[str, Any]:
    import platform
    from collections import Counter
    http = TRACE["http"]
    return {
        "script": "apps/automation/toggle_rules.py", "version": _version(), "host": platform.node(),
        "python": sys.version.split()[0], "written_at": datetime.now().isoformat(timespec="seconds"),
        "args": {k: (str(v) if isinstance(v, Path) else v) for k, v in vars(args).items()},
        "base_url": base, "env_file": str(env.ENV_FILE) if env.ENV_FILE else None,
        **extra,
        "http_summary": dict(Counter(f"{h['method']} {h.get('status')}" for h in http)),
        "http_failures": [h for h in http if h.get("status") is None or h["status"] >= 400][-100:],
        "http_calls": len(http),
        "log": TRACE["log"][-3000:],
    }


def save_log(path: Path, data: dict[str, Any]) -> None:
    """사람이 읽는 실행 기록 (.log): 로그 + HTTP 호출 전체."""
    d = data.get("debug", {})
    lines = [f"# toggle_rules {d.get('version')}  host={d.get('host')}  python={d.get('python')}",
             f"# base={d.get('base_url')}  args={json.dumps(d.get('args'), ensure_ascii=False)}",
             f"# collect={json.dumps(d.get('collect'), ensure_ascii=False)}",
             f"# counts={json.dumps(d.get('counts'), ensure_ascii=False)}", "", "## log", *TRACE["log"], "", "## http"]
    for h in TRACE["http"]:
        lines.append(f"{h['at']} {h['method']:6} {h.get('status')!s:5} {h.get('ms', '')!s:>6}ms {h['path']}"
                     + (f"  {h.get('body') or h.get('error')}" if h.get("body") or h.get("error") else ""))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ── 스냅샷 ───────────────────────────────────────────────────

def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def rule_url(base: str, rule_id: Any) -> str:
    """Jira DC Automation 룰 편집 화면 주소 (관리자 화면, 프로젝트 룰도 열림)."""
    if not base or rule_id in (None, ""):
        return ""
    return f"{base.rstrip('/')}/secure/AutomationGlobalAdminAction!default.jspa#/rule/{rule_id}"


CSV_COLUMNS = ["rule_id", "name", "projects", "state_before", "off_result", "restore_result", "url",
               "found_via", "scope_inferred", "off_method", "off_http", "off_at", "restore_method", "restore_http",
               "restore_at"]


def save_csv(path: Path, entries: list[dict[str, Any]], base: str = "") -> None:
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(CSV_COLUMNS)
        for e in entries:
            w.writerow([e["id"], e["name"], " ".join(e["projects"]), e["state_before"], e.get("off_result", ""),
                        e.get("restore_result", ""), e.get("url") or rule_url(base, e["id"]),
                        e.get("found_via", ""), "Y" if e.get("scope_inferred") else "",
                        e.get("off_method", ""), e.get("off_http", ""), e.get("off_at", ""),
                        e.get("restore_method", ""), e.get("restore_http", ""), e.get("restore_at", "")])


def write_results(snap: Path, data: dict[str, Any], args: argparse.Namespace, base: str, **extra: Any) -> None:
    """JSON(+debug) · CSV · LOG 를 함께 저장."""
    data["debug"] = debug_block(args, base, **{**data.get("debug_extra", {}), **extra})
    save_json(snap, data)
    save_csv(snap.with_suffix(".csv"), data["entries"], base)
    save_log(snap.with_suffix(".log"), data)


def latest_snapshot() -> Path | None:
    files = sorted((f for f in SNAPSHOT_DIR.glob("automation_off_*.json") if not f.stem.endswith("_preview")),
                   key=lambda p: p.stat().st_mtime)
    return files[-1] if files else None


# ── 명령 ─────────────────────────────────────────────────────

def print_plan(c: dict[str, list], id_to_key: dict[str, str], include_mixed: bool, base: str = "",
               targets: list | None = None, include_inferred: bool = False) -> None:
    print(f"\n  끌 대상(ENABLED)       : {len(c['target'])}")
    print(f"  이미 꺼진 룰(대상 프로젝트): {len(c['already_disabled'])}  (건드리지 않음)")
    print(f"  섞인 룰(파일 밖 프로젝트 포함): {len(c['mixed'])}"
          + ("" if include_mixed else "  (제외 — 포함하려면 --include-mixed)"))
    if c.get("inferred") or include_inferred:
        print(f"  범위 추정 룰(프로젝트 정보 없음): {len(c.get('inferred', []))}"
              + ("" if include_inferred else "  (제외 — 확인 후 포함하려면 --include-inferred)"))
    print(f"  글로벌 룰               : {len(c['global'])}  (항상 제외)")
    print(f"  다른 프로젝트 룰        : {len(c['other'])}")
    todo = c["target"] if targets is None else targets
    if todo:
        print(f"\n  이번에 처리할 룰 {len(todo)}건:")
    for r in todo:
        print(f"   - [{r.get('id')}] {r.get('name')}  ({', '.join(keys_of(r, id_to_key))})"
              + ("  [범위 추정]" if r.get("_scope_inferred") else ""))
        print(f"     {rule_url(base, r.get('id'))}")
    for r in c["mixed"][:10]:
        print(f"   ? 섞임 [{r.get('id')}] {r.get('name')}  ({', '.join(keys_of(r, id_to_key))})  {rule_url(base, r.get('id'))}")
    for r in c.get("inferred", [])[:20]:
        print(f"   ? 범위 추정 [{r.get('id')}] {r.get('name')}  (보인 프로젝트: {', '.join(keys_of(r, id_to_key))})"
              f"  {rule_url(base, r.get('id'))}")


def _entry(r: dict[str, Any], id_to_key: dict[str, str], base: str) -> dict[str, Any]:
    pids = sorted(rule_project_ids(r) or [])
    return {"id": r.get("id"), "name": r.get("name"), "projects": keys_of(r, id_to_key),
            "project_ids": pids, "state_before": r.get("state"), "url": rule_url(base, r.get("id")),
            "found_via": ("project:" + ",".join(key_of(x) for x in r["_found_in_projects"]))
                         if r.get("_found_in_projects") else "global",
            "found_in_project_ids": list(r.get("_found_in_projects") or []),
            "scope_inferred": bool(r.get("_scope_inferred")),
            "rule": {k: v for k, v in r.items() if not k.startswith("_")}}


def cmd_off(args: argparse.Namespace, interactive: bool) -> int:
    keys = env.read_list(args.projects_file)
    if not keys:
        raise SystemExit(f"[오류] 프로젝트 파일이 비어 있거나 없습니다: {args.projects_file}")
    session, base = build_session(args.target, args.auth)
    session = TracingSession(session)
    log(f"대상 사이트 {base} ({args.target}), 프로젝트 파일 {args.projects_file}")
    id_to_key, missing = project_ids(session, base, keys)
    log(f"projects 파일 {len(keys)}개 중 {len(id_to_key)}개 확인" + (f", 없음 {len(missing)}개" if missing else ""))
    if missing:
        log("  없는 키: " + ", ".join(missing[:20]) + (" ..." if len(missing) > 20 else ""))
    rules, collect = collect_rules(session, base, list(id_to_key), args.per_project, args.timeout)
    c = classify(rules, id_to_key, args.include_mixed, args.include_inferred)
    counts = {k: len(v) for k, v in c.items()}
    log("분류: " + ", ".join(f"{k} {n}" for k, n in counts.items()))
    targets = c["target"][: args.limit] if args.limit else c["target"]
    print_plan(c, id_to_key, args.include_mixed, base, targets, args.include_inferred)
    if args.limit:
        print(f"\n  --limit {args.limit}: 이번에는 {len(targets)}건만 처리")

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    snap = Path(args.snapshot) if args.snapshot else SNAPSHOT_DIR / f"automation_off_{args.target.lower()}_{ts}.json"
    entries = [_entry(r, id_to_key, base) for r in targets]
    data = {"kind": "automation_off", "target": args.target, "base_url": base, "created_at": ts,
            "projects_file": str(args.projects_file), "applied": False, "method": None, "entries": entries}
    data["debug_extra"] = {
        "collect": collect, "counts": counts, "missing_project_keys": missing,
        "excluded_samples": {k: [{"id": r.get("id"), "name": r.get("name"), "projects": keys_of(r, id_to_key),
                                  "found_via": [key_of(x) for x in r.get("_found_in_projects") or []] or "global"}
                                 for r in c[k][:30]]
                             for k in ("mixed", "inferred", "already_disabled")},
    }

    if not args.apply:
        preview = snap.with_name(snap.stem + "_preview.json")
        write_results(preview, data, args, base, mode="preview")
        log(f"미리보기만 했습니다 (변경 없음). 결과: {preview.with_suffix('.csv')}  (+ .json · .log 디버깅 정보)")
        if targets:
            log("실제로 끄려면 --apply (처음엔 --limit 1 권장)")
        else:
            log("끌 룰이 없습니다.")
        print(f"\n문제가 있으면 이 결과를 보내 주세요:  python main.py debug {preview.parent}")
        return 0
    if not targets:
        log("끌 룰이 없습니다.")
        return 0
    if interactive and not confirm(f"{len(targets)}개 룰을 끕니다 ({base}). 진행할까요?", default=False):
        return 1

    data["applied"] = True
    write_results(snap, data, args, base, mode="off")  # 바꾸기 전에 원본부터 저장
    log(f"스냅샷 저장: {snap}")
    tg = Toggler(session, base, args.method)
    ok = fail = 0
    for i, e in enumerate(entries, 1):
        success, how, status = tg.set_state(e["id"], "DISABLED", (e.get("project_ids") or [None])[0])
        e["off_result"] = "DISABLED" if success else f"FAILED: {how}"
        e["off_method"], e["off_http"] = how if success else how.split(":")[0], status
        e["off_at"] = datetime.now().isoformat(timespec="seconds")
        data["method"] = tg.method
        save_json(snap, data)
        ok, fail = ok + success, fail + (not success)
        log(f"  [{i}/{len(entries)}] {'OFF' if success else '실패'}  [{e['id']}] {e['name']}"
            + ("" if success else f"  — {how}") + f"\n      {e['url']}")
        time.sleep(args.delay)

    verify(session, base, entries, "DISABLED", "off_result", args)
    log(f"끝: OFF {ok}건, 실패 {fail}건")
    write_results(snap, data, args, base, mode="off", result={"ok": ok, "fail": fail})
    log(f"스냅샷: {snap}  (+ .csv · .log)")
    print("\n원복(다시 켜기):")
    print(f"  python apps/automation/toggle_rules.py restore --snapshot {snap} --apply")
    print(f"문제가 있으면 이 결과를 보내 주세요:  python main.py debug {snap.parent}")
    return 0 if not fail else 3


def _found_project_ids(entries: list[dict[str, Any]]) -> list[str]:
    """프로젝트별 목록에서 찾았던 룰의 프로젝트 ID (예전 스냅샷은 found_via 의 숫자에서)."""
    out: set[str] = set()
    for e in entries:
        if e.get("found_in_project_ids"):
            out.update(str(x) for x in e["found_in_project_ids"])
        elif str(e.get("found_via", "")).startswith("project:"):
            out.update(x for x in e["found_via"].split(":", 1)[1].split(",") if x.isdigit())
    return sorted(out)


def verify(session: Any, base: str, entries: list[dict[str, Any]], expect: str, field: str,
           args: argparse.Namespace) -> None:
    """룰 목록을 다시 읽어 실제 상태 확인 (프로젝트별 조회가 필요했던 룰은 그 프로젝트 목록도 봄)."""
    pids = _found_project_ids(entries)
    try:
        rules, _ = collect_rules(session, base, pids, "always" if pids else "never", args.timeout)
    except SystemExit as exc:
        log(f"  확인용 재조회 실패: {exc}")
        return
    now = {str(r.get("id")): str(r.get("state", "")).upper() for r in rules}
    bad = [e for e in entries if e.get(field) == expect and now.get(str(e["id"])) != expect]
    for e in bad:
        e[field] = f"UNVERIFIED: 현재 {now.get(str(e['id']), '없음')}"
        log(f"  확인 불일치 [{e['id']}] {e['name']}: 현재 상태 {now.get(str(e['id']), '없음')}")
    if not bad:
        log(f"  확인: 처리한 룰이 모두 {expect} 상태입니다.")


def cmd_restore(args: argparse.Namespace, interactive: bool) -> int:
    snap = Path(args.snapshot) if args.snapshot else latest_snapshot()
    if not snap or not snap.is_file():
        raise SystemExit("[오류] 스냅샷 파일이 없습니다. --snapshot 으로 지정해 주세요.")
    data = json.loads(snap.read_text(encoding="utf-8"))
    if data.get("kind") != "automation_off":
        raise SystemExit(f"[오류] toggle_rules 스냅샷이 아닙니다: {snap}")
    if not data.get("applied"):
        raise SystemExit(f"[오류] 미리보기 결과입니다 (실제로 끈 기록이 아님): {snap}")
    target = data["target"]
    session, base = build_session(target, args.auth)
    session = TracingSession(session)
    if base.rstrip("/") != str(data.get("base_url", "")).rstrip("/"):
        raise SystemExit(f"[오류] 스냅샷 사이트({data.get('base_url')})와 env 의 {target} URL({base})이 다릅니다.")
    log(f"원복: 스냅샷 {snap}, 사이트 {base} ({target})")

    for e in data["entries"]:
        e.setdefault("url", rule_url(base, e["id"]))  # 예전 스냅샷에도 주소 채움
        e.setdefault("project_ids", sorted(rule_project_ids(e.get("rule") or {}) or []))
    try:  # 화면·로그에 프로젝트 ID 대신 key 를 쓰기 위해 사이트 프로젝트 목록을 읽음
        project_ids(session, base, [])
    except SystemExit as exc:
        log(f"  프로젝트 목록 조회 실패 (key 대신 ID 로 표시): {exc}")
    pids = _found_project_ids(data["entries"])
    if ALL_KEYS:  # 예전 스냅샷의 '#ID' 표시도 key 로
        for e in data["entries"]:
            if e.get("rule") and rule_project_ids(e["rule"]):
                e["projects"] = keys_of(e["rule"])
    rules, collect = collect_rules(session, base, pids, "always" if pids else "auto", args.timeout)
    current = {str(r.get("id")): r for r in rules}
    todo, skip = [], []
    for e in data["entries"]:
        if e.get("off_result") not in ("DISABLED",) and not str(e.get("off_result", "")).startswith("UNVERIFIED"):
            skip.append((e, "이 스크립트가 끄지 않음"))
            continue
        if e.get("restore_result") == "ENABLED":
            skip.append((e, "이미 원복함"))
            continue
        cur = current.get(str(e["id"]))
        if cur is None:
            e["restore_result"] = "SKIPPED: 룰이 없음(삭제됨)"
            skip.append((e, "룰이 없음(삭제됨)"))
        elif str(cur.get("state", "")).upper() == "ENABLED":
            skip.append((e, "이미 켜져 있음"))
        else:
            todo.append(e)
    print(f"\n  스냅샷 : {snap}\n  사이트 : {base} ({target})  끈 시각: {data.get('created_at')}")
    print(f"  다시 켤 룰: {len(todo)}   건너뜀: {len(skip)}")
    for e in todo:
        print(f"   + [{e['id']}] {e['name']}  ({' '.join(e['projects'])})\n     {e['url']}")
    for e, why in skip[:20]:
        print(f"   · [{e['id']}] {e['name']} — {why}  {e['url']}")
    restore_extra = {"restore_collect": collect, "restore_plan": {"todo": [e["id"] for e in todo],
                                                                  "skip": [[e["id"], why] for e, why in skip]}}
    if not todo:
        log("다시 켤 룰이 없습니다.")
        return 0
    if not args.apply:
        log("미리보기만 했습니다 (변경 없음). 실제로 켜려면 --apply")
        return 0
    if interactive and not confirm(f"{len(todo)}개 룰을 다시 켭니다. 진행할까요?", default=False):
        return 1

    tg = Toggler(session, base, data.get("method") or args.method)
    ok = fail = 0
    for i, e in enumerate(todo, 1):
        success, how, status = tg.set_state(e["id"], "ENABLED", (e.get("project_ids") or [None])[0])
        e["restore_result"] = "ENABLED" if success else f"FAILED: {how}"
        e["restore_method"], e["restore_http"] = how if success else how.split(":")[0], status
        e["restore_at"] = datetime.now().isoformat(timespec="seconds")
        save_json(snap, data)
        ok, fail = ok + success, fail + (not success)
        log(f"  [{i}/{len(todo)}] {'ON' if success else '실패'}  [{e['id']}] {e['name']}"
            + ("" if success else f"  — {how}") + f"\n      {e['url']}")
        time.sleep(args.delay)
    verify(session, base, todo, "ENABLED", "restore_result", args)
    log(f"끝: ON {ok}건, 실패 {fail}건 (결과는 스냅샷 파일에 기록)")
    data.setdefault("restores", []).append({"at": datetime.now().isoformat(timespec="seconds"), "ok": ok, "fail": fail})
    write_results(snap, data, args, base, mode="restore", **restore_extra, result={"ok": ok, "fail": fail})
    print(f"문제가 있으면 이 결과를 보내 주세요:  python main.py debug {snap.parent}")
    return 0 if not fail else 3


# ── CLI ──────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", nargs="?", choices=["off", "restore"], help="off: 끄기, restore: 원복")
    ap.add_argument("--target", choices=["STG", "OPS"], type=str.upper, default="OPS",
                    help="Jira DC 환경 (env의 JIRA_DC_<target>_*) — restore 는 스냅샷의 값을 씀")
    ap.add_argument("--auth", choices=["auto", "bearer", "basic"], default="auto")
    ap.add_argument("--projects-file", type=Path, default=env.PROJECTS_FILE,
                    help="대상 프로젝트 키 목록 (기본: data/projects.txt)")
    ap.add_argument("--include-mixed", action="store_true", help="파일 밖 프로젝트도 걸린 룰까지 끄기")
    ap.add_argument("--per-project", choices=["auto", "always", "never"], default="auto",
                    help="프로젝트별 룰 목록 조회: auto=전체 목록에 프로젝트 룰이 없을 때만, always=항상, never=안 함")
    ap.add_argument("--include-inferred", action="store_true",
                    help="프로젝트 목록에서만 보이고 범위 정보가 없는 룰(범위 추정)까지 끄기 — 확인 후에만")
    ap.add_argument("--snapshot", help="off: 저장할 경로 / restore: 읽을 스냅샷 (기본: 가장 최근)")
    ap.add_argument("--apply", action="store_true", help="실제로 변경 (없으면 미리보기)")
    ap.add_argument("--limit", type=int, default=0, help="off: 앞에서 N건만 처리 (시험용)")
    ap.add_argument("--method", choices=["auto", "state", "full"], default="auto",
                    help="끄는 방식: state=PUT /state, full=룰 전체 PUT, auto=state 시도 후 전환")
    ap.add_argument("--delay", type=float, default=0.3, help="건마다 쉬는 시간(초)")
    ap.add_argument("--timeout", type=int, default=60)
    return ap


def wizard(args: argparse.Namespace) -> argparse.Namespace:
    print("\n=== Jira DC Automation 룰 끄기 / 원복 (projects 파일 기준) ===")
    args.command = ["off", "restore"][prompt_menu("작업", ["끄기 (OFF + 스냅샷 저장)", "원복 (스냅샷으로 다시 켜기)"], 0)]
    if args.command == "off":
        args.target = ["STG", "OPS"][prompt_menu("Jira DC 환경", ["STG", "OPS"], 1)]
        args.projects_file = Path(prompt_value("프로젝트 파일", str(args.projects_file))).expanduser()
        args.include_mixed = confirm("파일 밖 프로젝트도 걸린(섞인) 룰까지 끌까요?", default=False)
        lim = prompt_value("처리 건수 제한 (0 = 전체, 처음엔 1 권장)", "0")
        args.limit = int(lim or 0)
    else:
        latest = latest_snapshot()
        args.snapshot = prompt_value("스냅샷 파일", str(latest) if latest else None, required=True)
    args.apply = confirm("미리보기 후 바로 적용할까요? (아니오 = 미리보기만)", default=False)
    return args


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    interactive = argv is None and is_interactive()
    if interactive and not args.command:
        args = wizard(args)
    if not args.command:
        parser.error("off 또는 restore 를 지정해 주세요 (인자 없이 실행하면 대화형)")
    TRACE["log"].clear()
    TRACE["http"].clear()
    rc = cmd_off(args, interactive) if args.command == "off" else cmd_restore(args, interactive)
    if interactive and argv is None:
        opts: list[tuple[str, str | None]] = []
        if args.command == "off":
            opts += [("--target", args.target), ("--projects-file", str(args.projects_file))]
            opts += [("--include-mixed", None)] if args.include_mixed else []
            opts += [("--limit", str(args.limit))] if args.limit else []
        else:
            opts += [("--snapshot", str(args.snapshot))]
        opts += [("--apply", None)] if args.apply else []
        print("\n다음에는 이 명령으로 바로 실행할 수 있습니다:")
        print("  " + command_line(f"apps/automation/toggle_rules.py {args.command}", opts))
    return rc


if __name__ == "__main__":
    sys.exit(main())
