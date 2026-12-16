#!/usr/bin/env python3
"""Jira DC 대시보드/필터 프로젝트 공유 권한(sharepermissions) 누락 항목 추출 및
12-1.1.4 ScriptRunner Groovy 입력 포맷 생성 스크립트.

사용법:
  1) 기존 사전 분석 JSON 파일 기반 (DB 접속 없이 즉시 실행):
     python3 extract_missing_share_permissions.py --from-json analysis_CWTRACK_UPDATECARE_20261216_135918.json

  2) Jira DC MySQL DB 직접 조회 (테스트/운영 환경에서 실행):
     python3 extract_missing_share_permissions.py --projects CWTRACK,UPDATECARE
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.parse
from pathlib import Path
from typing import Any

try:
    import pymysql
    import pymysql.cursors
except ImportError:
    pymysql = None


def load_env_file(base_dir: Path, custom_env: str | None = None) -> Path | None:
    candidates: list[Path] = []
    if custom_env:
        candidates.append(Path(custom_env))
    else:
        for parent in (base_dir, base_dir.parent, Path.cwd()):
            for name in ("env", ".env"):
                p = parent / name
                if p not in candidates:
                    candidates.append(p)

    for env_path in candidates:
        if not env_path.is_file():
            continue
        for line in env_path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v
        return env_path
    return None


def _clean_env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip().strip('"').strip("'")


def get_db_config() -> dict[str, Any]:
    try:
        port = int(_clean_env("JIRA_DB_PORT", "3306"))
    except ValueError:
        port = 3306
    return {
        "host": _clean_env("JIRA_DB_HOST"),
        "port": port,
        "user": _clean_env("JIRA_DB_USER"),
        "password": _clean_env("JIRA_DB_PASSWORD"),
        "database": _clean_env("JIRA_DB_NAME"),
    }


def jql_matched_projects(jql: str | None, projects: dict[str, dict[str, Any]]) -> set[str]:
    """JQL 문자열에서 대상 프로젝트 키/이름 참조 여부를 판별한다."""
    if not jql:
        return set()
    matched: set[str] = set()
    for key, info in projects.items():
        name = (info.get("project_name") or "").strip()
        k_pat = re.escape(key)
        alts = [rf'"{k_pat}"', rf"'{k_pat}'", rf"\b{k_pat}\b"]
        if name:
            n_pat = re.escape(name)
            alts.extend([rf'"{n_pat}"', rf"'{n_pat}'"])
        alt_expr = "(?:" + "|".join(alts) + ")"
        if re.search(rf"(?i)\bproject\s*=\s*{alt_expr}", jql) or re.search(
            rf"(?i)\bproject\s+in\s*\([^)]*{alt_expr}[^)]*\)", jql
        ):
            matched.add(key)
    return matched


def _extract_filter_ids_from_pref(val: str | None) -> set[int]:
    if not val:
        return set()
    ids: set[int] = set()
    decoded = urllib.parse.unquote(str(val))
    for m in re.finditer(r"filter-(\d+)", decoded):
        ids.add(int(m.group(1)))
    if decoded.strip().isdigit():
        ids.add(int(decoded.strip()))
    return ids


def _extract_rf_ids_from_pref(val: str | None) -> set[int]:
    if not val:
        return set()
    decoded = urllib.parse.unquote(str(val)).strip()
    if decoded.isdigit():
        return {int(decoded)}
    return set()


def analyze_missing_permissions(
    projects: dict[str, dict[str, Any]],
    filters: list[dict[str, Any]],
    filter_shares: list[dict[str, Any]],
    dashboard_gadgets: list[dict[str, Any]],
    dash_shares: list[dict[str, Any]],
    rf_to_filter: dict[int, int] | None = None,
) -> dict[str, Any]:
    """필터/대시보드별 참조 프로젝트 및 sharepermissions 누락 항목을 계산한다."""
    rf_to_filter = rf_to_filter or {}

    # 1. 필터별 참조 프로젝트 매칭
    filter_meta: dict[int, dict[str, Any]] = {}
    filter_ref_projects: dict[int, set[str]] = {}
    for f in filters:
        fid = int(f["filter_id"])
        filter_meta[fid] = f
        matched = jql_matched_projects(f.get("jql"), projects)
        if matched:
            filter_ref_projects[fid] = matched

    # 2. 기존 필터 project sharepermissions 집합: (filter_id, project_id_str)
    existing_filter_proj_shares: set[tuple[int, str]] = set()
    for sp in filter_shares:
        if sp.get("sharetype") == "project" and sp.get("param2") is None and sp.get("param1") is not None:
            existing_filter_proj_shares.add((int(sp["filter_id"]), str(sp["param1"])))

    missing_filters: list[dict[str, Any]] = []
    present_filters: list[dict[str, Any]] = []
    for fid in sorted(filter_ref_projects):
        for pkey in sorted(filter_ref_projects[fid]):
            pid_str = str(int(projects[pkey]["project_id"]))
            item = {
                "filter_id": fid,
                "filter_name": filter_meta[fid].get("filter_name", ""),
                "owner": filter_meta[fid].get("owner", ""),
                "project_key": pkey,
                "project_id": pid_str,
            }
            if (fid, pid_str) in existing_filter_proj_shares:
                present_filters.append(item)
            else:
                missing_filters.append(item)

    # 3. 대시보드별 참조 프로젝트 매칭
    dash_meta: dict[int, dict[str, Any]] = {}
    dash_ref_projects: dict[int, set[str]] = {}
    for g in dashboard_gadgets:
        did = int(g["dashboard_id"])
        dash_meta.setdefault(did, g)
        refs: set[str] = set()

        pref_key = str(g.get("pref_key") or "")
        pref_val = str(g.get("pref_value") or "")
        matched_via = str(g.get("matched_via") or "")

        # 직접 JQL이 들어있는 가젯
        if pref_key in ("filterQuery", "jql", "wq") or "jql" in matched_via:
            decoded = urllib.parse.unquote(pref_val)
            refs |= jql_matched_projects(decoded, projects)

        # 필터 ID 참조 가젯 (filter-12345 등)
        for fid in _extract_filter_ids_from_pref(pref_val):
            refs |= filter_ref_projects.get(fid, set())

        # Rich Filter ID 참조 가젯
        if pref_key == "rf" or "rich_filter" in matched_via:
            for rf_id in _extract_rf_ids_from_pref(pref_val):
                fid = rf_to_filter.get(rf_id)
                if fid is not None:
                    refs |= filter_ref_projects.get(fid, set())

        # 특정 프로젝트를 특정할 수 없으나 분석 결과에 포함된 대시보드인 경우 전체 대상 프로젝트와 매핑 보류 표시
        if refs:
            dash_ref_projects.setdefault(did, set()).update(refs)
        else:
            dash_ref_projects.setdefault(did, set())

    # 4. 기존 대시보드 project sharepermissions 집합: (dashboard_id, project_id_str)
    existing_dash_proj_shares: set[tuple[int, str]] = set()
    for sp in dash_shares:
        if sp.get("sharetype") == "project" and sp.get("param2") is None and sp.get("param1") is not None:
            existing_dash_proj_shares.add((int(sp["dashboard_id"]), str(sp["param1"])))

    missing_dashboards: list[dict[str, Any]] = []
    present_dashboards: list[dict[str, Any]] = []
    unresolved_dashboards: list[dict[str, Any]] = []

    for did in sorted(dash_ref_projects):
        target_keys = sorted(dash_ref_projects[did])
        if not target_keys:
            # JQL/필터 매칭이 불명확한 대시보드(예: 프로젝트 단일 매칭 불가)는 대상 프로젝트 전체 확인 대상으로 분리
            target_keys = sorted(projects.keys())
            unresolved_dashboards.append(
                {
                    "dashboard_id": did,
                    "dashboard_name": dash_meta[did].get("dashboard_name", ""),
                    "owner": dash_meta[did].get("dashboard_owner", ""),
                    "candidate_projects": target_keys,
                }
            )
        for pkey in target_keys:
            pid_str = str(int(projects[pkey]["project_id"]))
            item = {
                "dashboard_id": did,
                "dashboard_name": dash_meta[did].get("dashboard_name", ""),
                "owner": dash_meta[did].get("dashboard_owner", ""),
                "project_key": pkey,
                "project_id": pid_str,
            }
            if (did, pid_str) in existing_dash_proj_shares:
                present_dashboards.append(item)
            else:
                missing_dashboards.append(item)

    return {
        "missing_dashboards": missing_dashboards,
        "present_dashboards": present_dashboards,
        "unresolved_dashboards": unresolved_dashboards,
        "missing_filters": missing_filters,
        "present_filters": present_filters,
    }


def load_from_json(json_path: Path) -> tuple[
    dict[str, dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    dict[int, int],
]:
    data = json.loads(json_path.read_text(encoding="utf-8"))
    db = data["db"]
    projects = {
        p["project_key"]: {
            "project_id": int(p["project_id"]),
            "project_key": p["project_key"],
            "project_name": p.get("project_name", ""),
        }
        for p in db.get("projects", [])
    }
    fd = db.get("filters_and_dashboards", {})
    rf_to_filter: dict[int, int] = {}
    for rf in db.get("rich_filters", []):
        rf_id = rf.get("rich_filter_id") if rf.get("rich_filter_id") is not None else rf.get("rf_id")
        if rf_id is not None and rf.get("jira_filter_id") is not None:
            rf_to_filter[int(rf_id)] = int(rf["jira_filter_id"])

    return (
        projects,
        fd.get("filters", []),
        fd.get("filter_share_permissions", []),
        fd.get("dashboard_gadgets", []),
        fd.get("dashboard_share_permissions", []),
        rf_to_filter,
    )


def load_from_db(project_keys: list[str]) -> tuple[
    dict[str, dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    dict[int, int],
]:
    if pymysql is None:
        raise RuntimeError("pymysql 패키지가 설치되어 있지 않습니다. (pip install pymysql)")

    cfg = get_db_config()
    if not cfg["host"] or not cfg["user"] or not cfg["database"]:
        raise RuntimeError("env 파일에 JIRA_DB_HOST / JIRA_DB_USER / JIRA_DB_NAME 설정이 필요합니다.")

    conn = pymysql.connect(
        host=cfg["host"],
        port=cfg["port"],
        user=cfg["user"],
        password=cfg["password"],
        database=cfg["database"],
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
    )
    try:
        with conn.cursor() as cur:
            ph = ", ".join(["%s"] * len(project_keys))
            cur.execute(
                f"SELECT ID AS project_id, pkey AS project_key, pname AS project_name "
                f"FROM project WHERE pkey IN ({ph})",
                tuple(project_keys),
            )
            projects = {
                r["project_key"]: {
                    "project_id": int(r["project_id"]),
                    "project_key": r["project_key"],
                    "project_name": r.get("project_name", ""),
                }
                for r in cur.fetchall()
            }

            if not projects:
                raise RuntimeError(f"DB에서 대상 프로젝트를 찾지 못했습니다: {project_keys}")

            # 대상 프로젝트를 JQL로 참조하는 필터 전체 조회
            like_clauses = []
            like_params: list[str] = []
            for k, info in projects.items():
                like_clauses.append("reqcontent LIKE %s")
                like_params.append(f"%{k}%")
                if info.get("project_name"):
                    like_clauses.append("reqcontent LIKE %s")
                    like_params.append(f"%{info['project_name']}%")

            cur.execute(
                f"SELECT id AS filter_id, filtername AS filter_name, authorname AS owner, reqcontent AS jql "
                f"FROM searchrequest WHERE {' OR '.join(like_clauses)}",
                tuple(like_params),
            )
            all_candidate_filters = cur.fetchall()
            filters = [
                f for f in all_candidate_filters if jql_matched_projects(f.get("jql"), projects)
            ]
            filter_ids = sorted({int(f["filter_id"]) for f in filters})

            # Rich Filter 매핑 (AO_24D977_QRFS_RICH_FILTER)
            rf_to_filter: dict[int, int] = {}
            cur.execute("SHOW TABLES LIKE 'AO_24D977_QRFS_RICH_FILTER'")
            if cur.fetchone():
                cur.execute("SELECT ID AS rf_id, FILTER_ID AS jira_filter_id FROM AO_24D977_QRFS_RICH_FILTER")
                for r in cur.fetchall():
                    if r.get("rf_id") is not None and r.get("jira_filter_id") is not None:
                        rf_to_filter[int(r["rf_id"])] = int(r["jira_filter_id"])

            # 필터 sharepermissions
            filter_shares: list[dict[str, Any]] = []
            if filter_ids:
                fph = ", ".join(["%s"] * len(filter_ids))
                cur.execute(
                    f"SELECT entityid AS filter_id, sharetype, param1, param2 "
                    f"FROM sharepermissions WHERE entitytype = 'SearchRequest' AND entityid IN ({fph})",
                    tuple(filter_ids),
                )
                filter_shares = cur.fetchall()

            # 대시보드 가젯 조회 (필터/RF/JQL 참조)
            ref_rf_ids = [str(rf_id) for rf_id, fid in rf_to_filter.items() if fid in filter_ids]
            conds = []
            g_params: list[str] = []
            for k in projects:
                conds.append("gup.userprefvalue LIKE %s")
                g_params.append(f"%{k}%")
            for fid in filter_ids:
                conds.append("gup.userprefvalue LIKE %s")
                g_params.append(f"%filter-{fid}%")
            for rf_id in ref_rf_ids:
                conds.append("(gup.userprefkey = 'rf' AND gup.userprefvalue = %s)")
                g_params.append(rf_id)

            dashboard_gadgets: list[dict[str, Any]] = []
            if conds:
                cur.execute(
                    f"""
                    SELECT DISTINCT
                        pp.id AS dashboard_id,
                        pp.pagename AS dashboard_name,
                        pp.username AS dashboard_owner,
                        pc.id AS gadget_id,
                        gup.userprefkey AS pref_key,
                        gup.userprefvalue AS pref_value,
                        '' AS matched_via
                    FROM portalpage pp
                    JOIN portletconfiguration pc ON pc.portalpage = pp.id
                    JOIN gadgetuserpreference gup ON gup.portletconfiguration = pc.id
                    WHERE {' OR '.join(conds)}
                    """,
                    tuple(g_params),
                )
                dashboard_gadgets = cur.fetchall()

            dash_ids = sorted({int(d["dashboard_id"]) for d in dashboard_gadgets})
            dash_shares: list[dict[str, Any]] = []
            if dash_ids:
                dph = ", ".join(["%s"] * len(dash_ids))
                cur.execute(
                    f"SELECT entityid AS dashboard_id, sharetype, param1, param2 "
                    f"FROM sharepermissions WHERE entitytype = 'PortalPage' AND entityid IN ({dph})",
                    tuple(dash_ids),
                )
                dash_shares = cur.fetchall()

            return projects, filters, filter_shares, dashboard_gadgets, dash_shares, rf_to_filter
    finally:
        conn.close()


def format_groovy_output(projects: dict[str, dict[str, Any]], res: dict[str, Any]) -> str:
    dash_lines = [f"{x['dashboard_id']}:{x['project_key']}" for x in res["missing_dashboards"]]
    filter_lines = [f"{x['filter_id']}:{x['project_key']}" for x in res["missing_filters"]]

    out: list[str] = []
    out.append("=" * 72)
    out.append("12-1.1.4 ScriptRunner Groovy 입력 포맷 (프로젝트 권한 누락 항목)")
    out.append("=" * 72)
    out.append("대상 프로젝트: " + ", ".join(f"{k} (id={v['project_id']})" for k, v in sorted(projects.items())))
    out.append(
        f"요약: 대시보드 누락 {len(dash_lines)}건 (기존 보유 {len(res['present_dashboards'])}건) / "
        f"필터 누락 {len(filter_lines)}건 (기존 보유 {len(res['present_filters'])}건)"
    )
    out.append("")

    out.append("[1] DC 대시보드 프로젝트 권한 추가 / 원복용 (input)")
    out.append("-" * 72)
    if dash_lines:
        out.append('def input = """')
        out.extend(dash_lines)
        out.append('""".trim()')
        out.append("")
        out.append("# 상세:")
        for x in res["missing_dashboards"]:
            out.append(f"#   {x['dashboard_id']}:{x['project_key']}  | {x['dashboard_name']} (owner: {x['owner']})")
    else:
        out.append("(누락된 대시보드 권한 없음)")
    out.append("")

    if res["unresolved_dashboards"]:
        out.append("# ※ 참고: 가젯 내 JQL/필터 역추적 대신 전체 대상 프로젝트 후보로 포함된 대시보드:")
        for u in res["unresolved_dashboards"]:
            out.append(
                f"#   {u['dashboard_id']} | {u['dashboard_name']} (owner: {u['owner']}) "
                f"-> 후보: {','.join(u['candidate_projects'])}"
            )
        out.append("")

    out.append("[2] DC 필터 프로젝트 권한 부여 / 제거용 (input)")
    out.append("-" * 72)
    if filter_lines:
        out.append('def input = """')
        out.extend(filter_lines)
        out.append('""".trim()')
        out.append("")
        out.append("# 상세:")
        for x in res["missing_filters"]:
            out.append(f"#   {x['filter_id']}:{x['project_key']}  | {x['filter_name']} (owner: {x['owner']})")
    else:
        out.append("(누락된 필터 권한 없음)")
    out.append("")
    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="대시보드/필터 프로젝트 공유 권한 누락 항목 추출 및 12-1.1.4 Groovy 입력 생성"
    )
    parser.add_argument("--from-json", help="사전 분석 JSON 파일 경로 (예: analysis_CWTRACK_UPDATECARE_*.json)")
    parser.add_argument("--projects", default="CWTRACK,UPDATECARE", help="DB 직접 조회 시 대상 프로젝트 키 (쉼표 구분)")
    parser.add_argument("--env", default=None, help="env 파일 경로")
    parser.add_argument("--out", default=None, help="텍스트 출력 저장 경로 (생략 시 표준출력만)")
    parser.add_argument("--json-out", default=None, help="JSON 상세 결과 저장 경로")
    args = parser.parse_args()

    load_env_file(Path(__file__).resolve().parent, args.env)

    if args.from_json:
        projects, filters, filter_shares, dashboard_gadgets, dash_shares, rf_to_filter = load_from_json(
            Path(args.from_json)
        )
    else:
        project_keys = [p.strip().upper() for p in args.projects.split(",") if p.strip()]
        projects, filters, filter_shares, dashboard_gadgets, dash_shares, rf_to_filter = load_from_db(project_keys)

    res = analyze_missing_permissions(
        projects=projects,
        filters=filters,
        filter_shares=filter_shares,
        dashboard_gadgets=dashboard_gadgets,
        dash_shares=dash_shares,
        rf_to_filter=rf_to_filter,
    )

    text = format_groovy_output(projects, res)
    print(text)

    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
