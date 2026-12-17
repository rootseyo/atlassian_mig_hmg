#!/usr/bin/env python3
"""Jira DC Automation 룰 끄기(OFF) + 스냅샷 + 원복(ON) — 대상은 항상 projects 파일 기준.

off      projects 파일(data/projects.txt)의 프로젝트에만 걸린 ENABLED 룰을 끕니다.
         끄기 전에 스냅샷(룰 원본 JSON + 이전 상태)을 저장하고, 한 건 처리할 때마다 결과를 기록합니다.
restore  스냅샷에서 "이 스크립트가 끈" 룰만 다시 켭니다. (원래 꺼져 있던 룰은 건드리지 않음)

대상 판정
  - 룰의 프로젝트가 모두 projects 파일 안   → 대상
  - 파일 안 + 밖 프로젝트가 섞인 룰(멀티)   → 기본 제외, --include-mixed 일 때만 대상
  - 글로벌 룰(프로젝트 지정 없음)            → 항상 제외

안전장치
  - 기본은 미리보기. --apply 를 줘야 실제로 바꿉니다 (대화형이면 확인 후 적용).
  - 처음에는 --limit 1 로 한 건만 해 보고 Jira 화면에서 확인하는 것을 권장합니다.
  - 끄는 방법: PUT .../rule/{id}/state 를 먼저 시도하고, 지원하지 않으면(404/405)
    룰 전체를 GET 해서 state 만 바꿔 PUT .../rule/{id} 로 저장합니다 (--method 로 고정 가능).

출력: apps/automation/output/snapshots/automation_off_<target>_<시각>.json (+ .csv)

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
from search_rules import build_session, fetch_rules, log  # noqa: E402

SCRIPT_DIR = Path(__file__).resolve().parent
SNAPSHOT_DIR = SCRIPT_DIR / "output" / "snapshots"
RULE_API = "/rest/cb-automation/latest/project/GLOBAL/rule"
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


def classify(rules: list[dict[str, Any]], target_ids: dict[str, str], include_mixed: bool) -> dict[str, list]:
    """target_ids: {project_id: key}. 반환: target / mixed / global / other / already_disabled."""
    out: dict[str, list] = {"target": [], "mixed": [], "global": [], "other": [], "already_disabled": []}
    for r in rules:
        ids = rule_project_ids(r)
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


def keys_of(rule: dict[str, Any], id_to_key: dict[str, str]) -> list[str]:
    return sorted(id_to_key.get(i, f"#{i}") for i in (rule_project_ids(rule) or set()))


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
    by_key = {p["key"].upper(): str(p["id"]) for p in resp.json()}
    found = {by_key[k.upper()]: k.upper() for k in keys if k.upper() in by_key}
    missing = [k for k in keys if k.upper() not in by_key]
    return found, missing


class Toggler:
    def __init__(self, session: Any, base: str, method: str = "auto"):
        self.session = session
        self.base = base
        self.method = method  # auto | state | full

    def set_state(self, rule_id: Any, value: str) -> tuple[bool, str]:
        url = f"{self.base}{RULE_API}/{rule_id}"
        if self.method in ("auto", "state"):
            resp = request(self.session, "PUT", f"{url}/state", body={"value": value})
            if resp.ok:
                self.method = "state"
                return True, "state"
            if self.method == "state" or resp.status_code not in (404, 405):
                return False, f"state HTTP {resp.status_code}: {resp.text[:200]}"
            log("  /state 엔드포인트 미지원 → 룰 전체 저장(PUT rule) 방식으로 전환")
            self.method = "full"
        resp = request(self.session, "GET", url)
        if not resp.ok:
            return False, f"GET HTTP {resp.status_code}: {resp.text[:200]}"
        rule = resp.json()
        rule["state"] = value
        resp = request(self.session, "PUT", url, body=rule)
        return (True, "full") if resp.ok else (False, f"PUT HTTP {resp.status_code}: {resp.text[:200]}")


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


def save_csv(path: Path, entries: list[dict[str, Any]], base: str = "") -> None:
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["rule_id", "name", "projects", "state_before", "off_result", "restore_result", "url"])
        for e in entries:
            w.writerow([e["id"], e["name"], " ".join(e["projects"]), e["state_before"], e.get("off_result", ""),
                        e.get("restore_result", ""), e.get("url") or rule_url(base, e["id"])])


def latest_snapshot() -> Path | None:
    files = sorted(SNAPSHOT_DIR.glob("automation_off_*.json"), key=lambda p: p.stat().st_mtime)
    return files[-1] if files else None


# ── 명령 ─────────────────────────────────────────────────────

def print_plan(c: dict[str, list], id_to_key: dict[str, str], include_mixed: bool, base: str = "",
               targets: list | None = None) -> None:
    print(f"\n  끌 대상(ENABLED)       : {len(c['target'])}")
    print(f"  이미 꺼진 룰(대상 프로젝트): {len(c['already_disabled'])}  (건드리지 않음)")
    print(f"  섞인 룰(파일 밖 프로젝트 포함): {len(c['mixed'])}"
          + ("" if include_mixed else "  (제외 — 포함하려면 --include-mixed)"))
    print(f"  글로벌 룰               : {len(c['global'])}  (항상 제외)")
    print(f"  다른 프로젝트 룰        : {len(c['other'])}")
    todo = c["target"] if targets is None else targets
    if todo:
        print(f"\n  이번에 처리할 룰 {len(todo)}건:")
    for r in todo:
        print(f"   - [{r.get('id')}] {r.get('name')}  ({', '.join(keys_of(r, id_to_key))})")
        print(f"     {rule_url(base, r.get('id'))}")
    for r in c["mixed"][:10]:
        print(f"   ? 섞임 [{r.get('id')}] {r.get('name')}  ({', '.join(keys_of(r, id_to_key))})  {rule_url(base, r.get('id'))}")


def cmd_off(args: argparse.Namespace, interactive: bool) -> int:
    keys = env.read_list(args.projects_file)
    if not keys:
        raise SystemExit(f"[오류] 프로젝트 파일이 비어 있거나 없습니다: {args.projects_file}")
    session, base = build_session(args.target, args.auth)
    id_to_key, missing = project_ids(session, base, keys)
    log(f"projects 파일 {len(keys)}개 중 {len(id_to_key)}개 확인" + (f", 없음 {len(missing)}개" if missing else ""))
    if missing:
        log("  없는 키: " + ", ".join(missing[:20]) + (" ..." if len(missing) > 20 else ""))
    rules = fetch_rules(session, base, timeout=args.timeout)
    log(f"전체 룰 {len(rules)}건")
    c = classify(rules, id_to_key, args.include_mixed)
    targets = c["target"][: args.limit] if args.limit else c["target"]
    print_plan(c, id_to_key, args.include_mixed, base, targets)
    if args.limit:
        print(f"\n  --limit {args.limit}: 이번에는 {len(targets)}건만 처리")

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    snap = Path(args.snapshot) if args.snapshot else SNAPSHOT_DIR / f"automation_off_{args.target.lower()}_{ts}.json"
    entries = [{"id": r.get("id"), "name": r.get("name"), "projects": keys_of(r, id_to_key),
                "state_before": r.get("state"), "url": rule_url(base, r.get("id")), "rule": r} for r in targets]
    data = {"kind": "automation_off", "target": args.target, "base_url": base, "created_at": ts,
            "projects_file": str(args.projects_file), "applied": False, "method": None, "entries": entries}

    if not targets:
        log("끌 룰이 없습니다.")
        return 0
    if not args.apply:
        preview = snap.with_name(snap.stem + "_preview.csv")
        preview.parent.mkdir(parents=True, exist_ok=True)
        save_csv(preview, entries, base)
        log(f"미리보기만 했습니다 (변경 없음). 대상 목록: {preview}")
        log("실제로 끄려면 --apply (처음엔 --limit 1 권장)")
        return 0
    if interactive and not confirm(f"{len(targets)}개 룰을 끕니다 ({base}). 진행할까요?", default=False):
        return 1

    data["applied"] = True
    save_json(snap, data)  # 바꾸기 전에 원본부터 저장
    log(f"스냅샷 저장: {snap}")
    tg = Toggler(session, base, args.method)
    ok = fail = 0
    for i, e in enumerate(entries, 1):
        success, how = tg.set_state(e["id"], "DISABLED")
        e["off_result"] = "DISABLED" if success else f"FAILED: {how}"
        e["off_at"] = datetime.now().isoformat(timespec="seconds")
        data["method"] = tg.method
        save_json(snap, data)
        ok, fail = ok + success, fail + (not success)
        log(f"  [{i}/{len(entries)}] {'OFF' if success else '실패'}  [{e['id']}] {e['name']}"
            + ("" if success else f"  — {how}") + f"\n      {e['url']}")
        time.sleep(args.delay)

    verify(session, base, entries, "DISABLED", "off_result", args.timeout)
    save_json(snap, data)
    save_csv(snap.with_suffix(".csv"), entries, base)
    log(f"끝: OFF {ok}건, 실패 {fail}건")
    log(f"스냅샷: {snap}")
    print("\n원복(다시 켜기):")
    print(f"  python apps/automation/toggle_rules.py restore --snapshot {snap} --apply")
    return 0 if not fail else 3


def verify(session: Any, base: str, entries: list[dict[str, Any]], expect: str, field: str, timeout: int) -> None:
    """전체 룰을 다시 읽어 실제 상태 확인."""
    try:
        now = {str(r.get("id")): str(r.get("state", "")).upper() for r in fetch_rules(session, base, timeout=timeout)}
    except SystemExit as exc:
        log(f"  확인용 재조회 실패: {exc}")
        return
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
    target = data["target"]
    session, base = build_session(target, args.auth)
    if base.rstrip("/") != str(data.get("base_url", "")).rstrip("/"):
        raise SystemExit(f"[오류] 스냅샷 사이트({data.get('base_url')})와 env 의 {target} URL({base})이 다릅니다.")

    current = {str(r.get("id")): r for r in fetch_rules(session, base, timeout=args.timeout)}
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
    for e in data["entries"]:
        e.setdefault("url", rule_url(base, e["id"]))  # 예전 스냅샷에도 주소 채움
    for e in todo:
        print(f"   + [{e['id']}] {e['name']}  ({' '.join(e['projects'])})\n     {e['url']}")
    for e, why in skip[:20]:
        print(f"   · [{e['id']}] {e['name']} — {why}  {e['url']}")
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
        success, how = tg.set_state(e["id"], "ENABLED")
        e["restore_result"] = "ENABLED" if success else f"FAILED: {how}"
        e["restore_at"] = datetime.now().isoformat(timespec="seconds")
        save_json(snap, data)
        ok, fail = ok + success, fail + (not success)
        log(f"  [{i}/{len(todo)}] {'ON' if success else '실패'}  [{e['id']}] {e['name']}"
            + ("" if success else f"  — {how}") + f"\n      {e['url']}")
        time.sleep(args.delay)
    verify(session, base, todo, "ENABLED", "restore_result", args.timeout)
    save_json(snap, data)
    save_csv(snap.with_suffix(".csv"), data["entries"], base)
    log(f"끝: ON {ok}건, 실패 {fail}건 (결과는 스냅샷 파일에 기록)")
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
