#!/usr/bin/env python3
"""Jira Data Center Automation 룰 조회 및 키워드 검색 (REST API, 조회 전용).

Jira DC의 Automation for Jira 내부 REST API(`/rest/cb-automation/latest/project/{scope}/rule`)를
호출해 전체 룰을 내려받고, 이메일 제목·본문·룰 이름 등 특정 키워드가 포함된 룰을 찾습니다.

인증 (env 파일의 JIRA_DC_<TARGET>_* 사용)
  - PAT 우선: JIRA_DC_<TARGET>_TOKEN 또는 JIRA_DC_<TARGET>_API_TOKEN (Authorization: Bearer)
  - Basic 폴백: JIRA_DC_<TARGET>_USERNAME + JIRA_DC_<TARGET>_PASSWORD

사용 예
  python main.py automation
  python main.py automation search_rules --target OPS --keyword "Connect-S/L sync ticket monitoring"
  python main.py automation search_rules --target OPS --keyword "sync ticket monitoring" --email-only
  python main.py automation search_rules --target OPS --export-only
  python main.py automation search_rules --input output/automation_rules_ops.json --keyword "sync ticket"
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

sys.path.insert(0, str(next(p for p in Path(__file__).resolve().parents if (p / "env.py").is_file())))
import env  # noqa: E402
from common.cli import command_line, confirm, is_interactive, prompt_menu, prompt_value  # noqa: E402

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT = SCRIPT_DIR / "output"


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def build_session(target: str, auth_mode: str = "auto") -> tuple[Any, str]:
    import requests
    import urllib3

    cfg = env.jira_dc(target)
    url = (cfg.get("url") or "").rstrip("/")
    if not url:
        raise SystemExit(
            f"[오류] env 파일에 JIRA_DC_{target.upper()}_URL 이 설정되어 있지 않습니다."
        )

    token = cfg.get("token")
    username = cfg.get("username")
    password = cfg.get("password")

    session = requests.Session()
    session.verify = env.ssl_verify()
    if not session.verify:
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    session.headers.update({
        "Accept": "application/json",
        "Content-Type": "application/json",
    })

    mode = auth_mode.lower()
    if mode == "bearer" or (mode == "auto" and token):
        if not token:
            raise SystemExit(
                f"[오류] JIRA_DC_{target.upper()}_TOKEN (또는 _API_TOKEN) 이 없습니다."
            )
        session.headers["Authorization"] = f"Bearer {token}"
        log(f"인증 방식: Bearer PAT (JIRA_DC_{target.upper()})")
    elif mode == "basic" or (mode == "auto" and username and password):
        if not (username and password):
            raise SystemExit(
                f"[오류] JIRA_DC_{target.upper()}_USERNAME / PASSWORD 가 없습니다."
            )
        session.auth = (username, password)
        log(f"인증 방식: Basic Auth ({username}, JIRA_DC_{target.upper()})")
    else:
        raise SystemExit(
            f"[오류] JIRA_DC_{target.upper()} 인증 정보(TOKEN 또는 USERNAME/PASSWORD)가 없습니다."
        )

    return session, url


def fetch_rules(session: Any, base_url: str, scope: str = "GLOBAL", timeout: int = 60) -> list[dict[str, Any]]:
    endpoint = f"{base_url}/rest/cb-automation/latest/project/{scope}/rule"
    log(f"요청: GET {endpoint}")
    resp = session.get(endpoint, timeout=timeout)
    if resp.status_code == 401:
        raise SystemExit("[오류] 401 Unauthorized — 토큰 또는 계정 정보를 확인해 주세요.")
    if resp.status_code == 403:
        raise SystemExit("[오류] 403 Forbidden — Jira 관리자 권한이 있는 계정/토큰이 필요합니다.")
    if not resp.ok:
        snippet = (resp.text or "")[:300].replace("\n", " ")
        raise SystemExit(f"[오류] HTTP {resp.status_code}: {snippet}")

    data = resp.json()
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("rules"), list):
        return data["rules"]
    raise SystemExit(f"[오류] 예상치 못한 응답 형식입니다: {type(data).__name__}")


def iter_components(components: Any) -> Iterator[dict[str, Any]]:
    """트리 구조(children 포함)의 모든 컴포넌트를 순회합니다."""
    if not isinstance(components, list):
        return
    for comp in components:
        if not isinstance(comp, dict):
            continue
        yield comp
        for child_key in ("children", "conditions", "components"):
            if child_key in comp:
                yield from iter_components(comp.get(child_key))


def extract_email_summary(comp: dict[str, Any]) -> dict[str, str]:
    val = comp.get("value")
    if not isinstance(val, dict):
        return {}
    info: dict[str, str] = {}
    for key in ("subject", "to", "cc", "bcc", "from", "fromName"):
        raw = val.get(key)
        if raw:
            info[key] = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
    return info


def format_projects(rule: dict[str, Any]) -> str:
    projects = rule.get("projects") or []
    if not projects:
        return "GLOBAL"
    parts: list[str] = []
    for p in projects:
        if isinstance(p, dict):
            pid = p.get("projectId") or p.get("projectKey") or ""
            ptype = p.get("projectTypeKey") or ""
            parts.append(f"{pid}({ptype})" if ptype else str(pid))
        else:
            parts.append(str(p))
    return ", ".join(parts) if parts else "GLOBAL"


def search_rules(
    rules: list[dict[str, Any]],
    keyword: str,
    email_only: bool = False,
    enabled_only: bool = False,
    base_url: str = "",
) -> list[dict[str, Any]]:
    kw_lower = keyword.lower()
    matches: list[dict[str, Any]] = []

    for rule in rules:
        if not isinstance(rule, dict):
            continue
        state = str(rule.get("state") or "")
        if enabled_only and state.upper() != "ENABLED":
            continue

        matched_components: list[dict[str, Any]] = []
        for comp in iter_components(rule.get("components")):
            comp_type = str(comp.get("type") or "")
            if email_only and "email" not in comp_type.lower():
                continue
            comp_json = json.dumps(comp, ensure_ascii=False)
            if kw_lower in comp_json.lower():
                matched_components.append({
                    "component": comp.get("component"),
                    "type": comp_type,
                    "email": extract_email_summary(comp),
                    "value": comp.get("value"),
                })

        # 이메일 전용 모드가 아닐 때는 룰 메타데이터(이름/설명 등)에 걸린 경우도 포함
        rule_meta_hit = False
        if not email_only and not matched_components:
            full_json = json.dumps(rule, ensure_ascii=False)
            if kw_lower in full_json.lower():
                rule_meta_hit = True

        if matched_components or rule_meta_hit:
            rule_id = rule.get("id")
            rule_url = (
                f"{base_url}/secure/AutomationGlobalAdminAction!default.jspa#/rule/{rule_id}"
                if base_url and rule_id is not None
                else ""
            )
            matches.append({
                "id": rule_id,
                "name": rule.get("name") or "",
                "state": state,
                "authorAccountId": rule.get("authorAccountId") or rule.get("authorKey") or "",
                "projects": format_projects(rule),
                "rule_url": rule_url,
                "matched_in": "component" if matched_components else "rule_metadata",
                "matched_components": matched_components,
            })

    return matches


def save_outputs(
    output_dir: Path,
    prefix: str,
    matches: list[dict[str, Any]],
) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / f"{prefix}.json"
    csv_path = output_dir / f"{prefix}.csv"

    json_path.write_text(json.dumps(matches, ensure_ascii=False, indent=2), encoding="utf-8")

    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow([
            "rule_id",
            "state",
            "rule_name",
            "projects",
            "matched_in",
            "component_type",
            "email_subject",
            "email_to",
            "rule_url",
        ])
        for m in matches:
            comps = m["matched_components"] or [{}]
            for c in comps:
                email_info = c.get("email") or {}
                writer.writerow([
                    m["id"],
                    m["state"],
                    m["name"],
                    m["projects"],
                    m["matched_in"],
                    c.get("type", ""),
                    email_info.get("subject", ""),
                    email_info.get("to", ""),
                    m["rule_url"],
                ])

    return json_path, csv_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Jira DC Automation 룰을 REST API로 조회하고 키워드로 검색합니다."
    )
    parser.add_argument(
        "--target",
        choices=["OPS", "STG"],
        default="OPS",
        help="Jira DC 환경 (env 파일의 JIRA_DC_<TARGET>_*, 기본: OPS)",
    )
    parser.add_argument(
        "--scope",
        default="GLOBAL",
        help="조회 범위 (GLOBAL 또는 숫자 프로젝트 ID, 기본: GLOBAL)",
    )
    parser.add_argument(
        "--auth",
        choices=["auto", "bearer", "basic"],
        default="auto",
        help="인증 방식 (기본: auto = PAT 우선, 없으면 Basic)",
    )
    parser.add_argument(
        "--keyword",
        default="",
        help="검색할 키워드 (대소문자 구분 없음)",
    )
    parser.add_argument(
        "--email-only",
        action="store_true",
        help="이메일 관련 컴포넌트(type에 email 포함)만 검색",
    )
    parser.add_argument(
        "--enabled-only",
        action="store_true",
        help="ENABLED 상태의 룰만 결과에 포함",
    )
    parser.add_argument(
        "--export-only",
        action="store_true",
        help="검색 없이 전체 룰 JSON만 백업 저장",
    )
    parser.add_argument(
        "--save-raw",
        action="store_true",
        help="검색 시 전체 원본 룰 JSON도 함께 저장",
    )
    parser.add_argument(
        "--input",
        dest="input_file",
        default="",
        help="API 호출 대신 이미 저장된 룰 JSON 파일에서 검색",
    )
    parser.add_argument(
        "--output-dir",
        default=str(DEFAULT_OUTPUT),
        help=f"결과 저장 폴더 (기본: {DEFAULT_OUTPUT})",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=60,
        help="API 요청 타임아웃(초, 기본: 60)",
    )
    return parser.parse_args()


def interactive_wizard(args: argparse.Namespace) -> argparse.Namespace:
    targets = ["OPS", "STG"]
    idx = prompt_menu("대상 Jira DC 환경을 선택하세요", ["OPS (운영)", "STG (스테이징)"], default=0)
    args.target = targets[idx]

    if not args.export_only:
        args.keyword = prompt_value(
            "검색할 키워드 (예: Connect-S/L sync ticket monitoring)",
            default="Connect-S/L sync ticket monitoring",
            required=True,
        )
        args.email_only = confirm("이메일 액션 컴포넌트만 검색할까요?", default=False)
        args.enabled_only = confirm("ENABLED(활성) 룰만 표시할까요?", default=False)
        args.save_raw = confirm("전체 원본 룰 JSON도 함께 저장할까요?", default=False)

    opts: list[tuple[str, str | None]] = [("--target", args.target)]
    if args.export_only:
        opts.append(("--export-only", None))
    else:
        opts.append(("--keyword", args.keyword))
        if args.email_only:
            opts.append(("--email-only", None))
        if args.enabled_only:
            opts.append(("--enabled-only", None))
        if args.save_raw:
            opts.append(("--save-raw", None))
    print(f"\n재실행 명령: {command_line('apps/automation/search_rules.py', opts)}\n")
    return args


def main() -> int:
    args = parse_args()
    if is_interactive() or (args.export_only and len(sys.argv) == 2 and sys.stdin.isatty()):
        args = interactive_wizard(args)

    if not args.export_only and not args.keyword:
        raise SystemExit("[오류] --keyword 를 입력하거나 --export-only 를 지정해 주세요.")

    output_dir = Path(args.output_dir)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base_url = ""

    if args.input_file:
        in_path = Path(args.input_file)
        if not in_path.is_file():
            raise SystemExit(f"[오류] 입력 파일이 없습니다: {in_path}")
        raw = json.loads(in_path.read_text(encoding="utf-8"))
        rules = raw if isinstance(raw, list) else raw.get("rules", [])
        log(f"로컬 파일 로드 완료: {in_path} ({len(rules)}개 룰)")
    else:
        session, base_url = build_session(args.target, args.auth)
        rules = fetch_rules(session, base_url, scope=args.scope, timeout=args.timeout)
        log(f"조회 완료: 총 {len(rules)}개 룰")

    if args.export_only or args.save_raw:
        output_dir.mkdir(parents=True, exist_ok=True)
        raw_path = output_dir / f"automation_rules_{args.target.lower()}_{timestamp}.json"
        raw_path.write_text(json.dumps(rules, ensure_ascii=False, indent=2), encoding="utf-8")
        log(f"전체 룰 JSON 저장: {raw_path}")
        if args.export_only:
            return 0

    matches = search_rules(
        rules,
        keyword=args.keyword,
        email_only=args.email_only,
        enabled_only=args.enabled_only,
        base_url=base_url,
    )

    print(f"\n=== 검색 결과: '{args.keyword}' → {len(matches)}건 ===")
    if not matches:
        print("일치하는 Automation 룰이 없습니다.")
        print("팁: 제목에 Smart Value가 포함되어 있다면 키워드를 더 짧게(예: 'sync ticket monitoring') 검색해 보세요.")
        return 0

    for i, m in enumerate(matches, 1):
        print(f"\n[{i}] ID={m['id']} | {m['state']} | {m['name']}")
        print(f"    Projects : {m['projects']}")
        if m["rule_url"]:
            print(f"    URL      : {m['rule_url']}")
        for comp in m["matched_components"]:
            print(f"    Component: {comp.get('component')} / {comp.get('type')}")
            email_info = comp.get("email") or {}
            if email_info.get("subject"):
                print(f"      Subject: {email_info['subject']}")
            if email_info.get("to"):
                print(f"      To     : {email_info['to']}")

    prefix = f"automation_search_{args.target.lower()}_{timestamp}"
    json_path, csv_path = save_outputs(output_dir, prefix, matches)
    print(f"\n저장 완료:\n  - {json_path}\n  - {csv_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
