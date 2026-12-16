#!/usr/bin/env python3
"""Compare Jira Data Center (As-is) and Jira Cloud (To-be) Status & Issue Type counts.

- Default DC source: Jira MySQL DB (same env/pymysql approach as jeditor/step2_query_runner.py),
  scoped ONLY to the project keys listed in ./projects.txt.
- Optional DC source (--dc-source api): Jira DC REST API (/rest/api/2/status, /rest/api/2/issuetype).
- Cloud source: Jira Cloud REST API (/rest/api/3/status, /rest/api/3/issuetype),
  or project-scoped (/rest/api/3/project/{key}/statuses) via --cloud-scope projects.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import warnings

import requests
from requests.auth import HTTPBasicAuth
import urllib3

# ---------------------------------------------------------------------------
# 상단 설정 변수 (환경 변수 / env 파일이 있으면 환경 변수가 우선 적용됩니다)
# ---------------------------------------------------------------------------
DC_BASE_URL = ""          # 예: "https://jira-dc.example.com"
DC_PAT = ""               # Personal Access Token (Bearer 인증)
CLOUD_BASE_URL = ""       # 예: "https://your-domain.atlassian.net"
CLOUD_EMAIL = ""          # Atlassian 계정 이메일
CLOUD_API_TOKEN = ""      # Cloud API 토큰 (Basic Auth)

DC_VERIFY_SSL = False     # 사내망/자체 서명 인증서 환경: False (경고 비활성화)
CLOUD_VERIFY_SSL = False  # 사내 프록시 환경 고려 (필요 시 --verify-ssl 로 활성화)
REQUEST_TIMEOUT = 15      # HTTP 요청 타임아웃 (초)

# ---------------------------------------------------------------------------
# Optional imports (pymysql, dotenv) - step2_query_runner.py 패턴 동일
# ---------------------------------------------------------------------------
warnings.filterwarnings("ignore")
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

try:
    import pymysql
except ImportError:
    pymysql = None

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None


# ---------------------------------------------------------------------------
# Environment & Project List Loading
# ---------------------------------------------------------------------------

def load_environment(env_file=None):
    """Load env / ../env into os.environ (compatible with jeditor/step2_query_runner.py)."""
    candidates = []
    if env_file:
        candidates.append(Path(env_file).expanduser())
    else:
        script_dir = Path(__file__).resolve().parent
        candidates.extend([
            Path("env"),
            Path("../../env"),
            script_dir / "env",
            script_dir.parent.parent / "env",
        ])

    for path in candidates:
        if not path.is_file():
            continue
        if load_dotenv is not None:
            load_dotenv(dotenv_path=path, override=False)
        else:
            for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if key:
                    os.environ.setdefault(key, value)
        return path
    return None


def _clean_env(name, default=""):
    val = os.environ.get(name)
    if val is None:
        return default.strip()
    return val.strip().strip('"').strip("'")


def get_db_config_from_env():
    """Extract Jira MySQL DB connection settings (same keys as jeditor/common_utils.py)."""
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


def resolve_dc_api_config(dc_env="OPS"):
    """Resolve DC_BASE_URL and DC_PAT from env vars or top-level constants."""
    prefix = f"JIRA_DC_{dc_env.upper()}"
    base_url = (
        _clean_env("DC_BASE_URL")
        or _clean_env(f"{prefix}_URL")
        or _clean_env("JIRA_DC_URL")
        or DC_BASE_URL
    ).rstrip("/")
    pat = (
        _clean_env("DC_PAT")
        or _clean_env(f"{prefix}_API_TOKEN")
        or _clean_env(f"{prefix}_TOKEN")
        or _clean_env("JIRA_DC_API_TOKEN")
        or DC_PAT
    )
    if not base_url or not pat:
        raise ValueError(
            f"Jira DC API 설정이 누락되었습니다. "
            f"DC_BASE_URL/DC_PAT 또는 {prefix}_URL/{prefix}_API_TOKEN을 설정해 주세요."
        )
    return base_url, pat


def resolve_cloud_api_config(cloud_env="OPS"):
    """Resolve CLOUD_BASE_URL, CLOUD_EMAIL, CLOUD_API_TOKEN from env vars or top-level constants."""
    env_upper = cloud_env.upper()
    prefixes = (
        ["JIRA_CLOUD_SANDBOX", "JIRA_CLOUD_STG", "JIRA_CLOUD"]
        if env_upper == "SANDBOX"
        else ["JIRA_CLOUD_OPS", "JIRA_CLOUD"]
    )
    prefix = next((p for p in prefixes if _clean_env(f"{p}_URL")), prefixes[0])

    base_url = (
        _clean_env("CLOUD_BASE_URL")
        or _clean_env(f"{prefix}_URL")
        or CLOUD_BASE_URL
    ).rstrip("/")
    email = (
        _clean_env("CLOUD_EMAIL")
        or _clean_env(f"{prefix}_ADMIN_EMAIL")
        or CLOUD_EMAIL
    )
    token = (
        _clean_env("CLOUD_API_TOKEN")
        or _clean_env(f"{prefix}_API_TOKEN")
        or CLOUD_API_TOKEN
    )
    if not all((base_url, email, token)):
        raise ValueError(
            f"Jira Cloud API 설정이 누락되었습니다. "
            f"CLOUD_BASE_URL/CLOUD_EMAIL/CLOUD_API_TOKEN 또는 {prefix}_URL/{prefix}_ADMIN_EMAIL/{prefix}_API_TOKEN을 설정해 주세요."
        )
    return base_url, email, token


def load_project_keys(projects_file):
    """Load unique project keys from projects.txt (one key per line or comma-separated)."""
    path = Path(projects_file)
    if not path.is_file():
        raise FileNotFoundError(f"프로젝트 목록 파일을 찾을 수 없습니다: {path.resolve()}")

    keys = []
    seen = set()
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        for token in line.split(","):
            key = token.strip().upper()
            if key and key not in seen:
                seen.add(key)
                keys.append(key)
    if not keys:
        raise ValueError(f"프로젝트 키가 비어 있습니다: {path.resolve()}")
    return keys


# ---------------------------------------------------------------------------
# Jira DC Data Collection (MySQL DB for projects.txt / or REST API)
# ---------------------------------------------------------------------------

def fetch_dc_from_db(project_keys, dc_scope="both"):
    """Fetch Statuses and Issue Types used/configured in Jira DC DB for project_keys.

    dc_scope:
      - 'used':   jiraissue 실제 이슈에서 사용 중인 Status / Issue Type
      - 'scheme': 프로젝트 Issue Type Scheme / Workflow Scheme에 매핑된 항목
      - 'both':   used ∪ scheme (기본값, 기본 워크플로우 및 0건 이슈 프로젝트 모두 커버)
    """
    if pymysql is None:
        raise RuntimeError(
            "'pymysql' 패키지가 설치되어 있지 않습니다.\n"
            "  pip install pymysql  (또는 가상환경 활성화 후 실행)"
        )

    db_config = get_db_config_from_env()
    missing = [k for k in ("host", "user", "database") if not db_config.get(k)]
    if missing:
        raise ValueError(
            f"Jira DB 환경 변수가 누락되었습니다: {', '.join(missing)} "
            f"(JIRA_DB_HOST, JIRA_DB_PORT, JIRA_DB_USER, JIRA_DB_PASSWORD, JIRA_DB_NAME 확인)"
        )

    print(
        f"[DC-DB] MySQL 연결 중: {db_config['host']}:{db_config['port']}/{db_config['database']} "
        f"(대상 프로젝트 {len(project_keys)}건, scope={dc_scope})...",
        flush=True,
    )

    conn = pymysql.connect(
        host=db_config["host"],
        port=db_config["port"],
        user=db_config["user"],
        password=db_config["password"],
        database=db_config["database"],
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        connect_timeout=20,
        read_timeout=120,
    )

    statuses = {}     # id -> name
    issuetypes = {}   # id -> name
    meta = {
        "requested_projects": len(project_keys),
        "found_projects": 0,
        "missing_projects_in_dc": [],
        "used_status_count": 0,
        "scheme_status_count": 0,
        "used_issuetype_count": 0,
        "scheme_issuetype_count": 0,
    }

    placeholders = ", ".join(["%s"] * len(project_keys))

    try:
        with conn.cursor() as cur:
            # 0. 대상 프로젝트 존재 확인
            cur.execute(
                f"SELECT id AS project_id, pkey FROM project WHERE pkey IN ({placeholders})",
                project_keys,
            )
            found_rows = cur.fetchall()
            found_pkeys = {r["pkey"].upper() for r in found_rows}
            found_pids = [r["project_id"] for r in found_rows]
            meta["found_projects"] = len(found_pids)
            meta["missing_projects_in_dc"] = sorted(set(project_keys) - found_pkeys)

            if not found_pids:
                raise RuntimeError("projects.txt의 프로젝트 중 Jira DC DB에 존재하는 프로젝트가 없습니다.")

            pid_placeholders = ", ".join(["%s"] * len(found_pids))

            # 1. 실제 이슈에서 사용 중인 Status / Issue Type (jiraissue)
            if dc_scope in ("used", "both"):
                cur.execute(
                    f"""
                    SELECT DISTINCT s.id AS status_id, s.pname AS status_name
                    FROM jiraissue ji
                    INNER JOIN issuestatus s ON s.id = ji.issuestatus
                    WHERE ji.project IN ({pid_placeholders})
                    """,
                    found_pids,
                )
                used_statuses = cur.fetchall()
                meta["used_status_count"] = len(used_statuses)
                for row in used_statuses:
                    if row["status_name"]:
                        statuses[str(row["status_id"])] = row["status_name"].strip()

                cur.execute(
                    f"""
                    SELECT DISTINCT it.id AS issuetype_id, it.pname AS issuetype_name
                    FROM jiraissue ji
                    INNER JOIN issuetype it ON it.id = ji.issuetype
                    WHERE ji.project IN ({pid_placeholders})
                    """,
                    found_pids,
                )
                used_types = cur.fetchall()
                meta["used_issuetype_count"] = len(used_types)
                for row in used_types:
                    if row["issuetype_name"]:
                        issuetypes[str(row["issuetype_id"])] = row["issuetype_name"].strip()

            # 2. 프로젝트 스킴(Issue Type Scheme / Workflow Scheme)에 매핑된 항목
            if dc_scope in ("scheme", "both"):
                # 2a. Issue Type Scheme
                cur.execute(
                    f"""
                    SELECT DISTINCT it.id AS issuetype_id, it.pname AS issuetype_name
                    FROM nodeassociation na
                    INNER JOIN fieldconfigschemeissuetype fcsi
                        ON fcsi.fieldconfigscheme = na.sink_node_id
                    INNER JOIN optionconfiguration oc
                        ON oc.fieldconfig = fcsi.fieldconfiguration
                       AND oc.fieldid = 'issuetype'
                    INNER JOIN issuetype it
                        ON it.id = oc.optionid
                    WHERE na.source_node_entity = 'Project'
                      AND na.sink_node_entity = 'FieldConfigScheme'
                      AND na.source_node_id IN ({pid_placeholders})
                    """,
                    found_pids,
                )
                scheme_types = cur.fetchall()
                meta["scheme_issuetype_count"] = len(scheme_types)
                for row in scheme_types:
                    if row["issuetype_name"]:
                        issuetypes[str(row["issuetype_id"])] = row["issuetype_name"].strip()

                # 2b. Workflow Scheme -> jiraworkflows XML의 jira.status.id 추출
                cur.execute(
                    f"""
                    SELECT DISTINCT jw.descriptor AS descriptor
                    FROM nodeassociation na
                    INNER JOIN workflowschemeentity wse
                        ON wse.scheme = na.sink_node_id
                    INNER JOIN jiraworkflows jw
                        ON jw.workflowname = wse.workflow
                    WHERE na.source_node_entity = 'Project'
                      AND na.sink_node_entity = 'WorkflowScheme'
                      AND na.source_node_id IN ({pid_placeholders})
                    """,
                    found_pids,
                )
                status_ids_from_wf = set()
                status_id_re = re.compile(
                    r'<meta\s+name=["\']jira\.status\.id["\']\s*>\s*(\d+)\s*</meta>',
                    re.IGNORECASE,
                )
                for row in cur.fetchall():
                    desc = row.get("descriptor") or ""
                    for sid in status_id_re.findall(desc):
                        status_ids_from_wf.add(sid)

                if status_ids_from_wf:
                    sid_list = sorted(status_ids_from_wf)
                    sid_ph = ", ".join(["%s"] * len(sid_list))
                    cur.execute(
                        f"SELECT id AS status_id, pname AS status_name FROM issuestatus WHERE id IN ({sid_ph})",
                        sid_list,
                    )
                    scheme_statuses = cur.fetchall()
                    meta["scheme_status_count"] = len(scheme_statuses)
                    for row in scheme_statuses:
                        if row["status_name"]:
                            statuses[str(row["status_id"])] = row["status_name"].strip()
    finally:
        conn.close()

    return sorted(set(statuses.values())), sorted(set(issuetypes.values())), meta


def fetch_dc_from_api(base_url, pat, verify_ssl=False):
    """Fetch global Status & Issue Type lists from Jira DC REST API v2."""
    headers = {
        "Authorization": f"Bearer {pat}",
        "Accept": "application/json",
    }
    print(f"[DC-API] 조회 중: {base_url} (verify={verify_ssl})...", flush=True)

    status_url = f"{base_url}/rest/api/2/status"
    issuetype_url = f"{base_url}/rest/api/2/issuetype"

    try:
        r_status = requests.get(status_url, headers=headers, verify=verify_ssl, timeout=REQUEST_TIMEOUT)
        r_status.raise_for_status()
        status_items = r_status.json()
    except requests.RequestException as e:
        raise RuntimeError(f"Jira DC Status API 호출 실패 ({status_url}): {e}") from e

    try:
        r_type = requests.get(issuetype_url, headers=headers, verify=verify_ssl, timeout=REQUEST_TIMEOUT)
        r_type.raise_for_status()
        type_items = r_type.json()
    except requests.RequestException as e:
        raise RuntimeError(f"Jira DC Issue Type API 호출 실패 ({issuetype_url}): {e}") from e

    statuses = sorted({(item.get("name") or "").strip() for item in status_items if item.get("name")})
    issuetypes = sorted({(item.get("name") or "").strip() for item in type_items if item.get("name")})
    return statuses, issuetypes, {"mode": "dc_rest_api_global"}


# ---------------------------------------------------------------------------
# Jira Cloud Data Collection (REST API v3)
# ---------------------------------------------------------------------------

def fetch_cloud_global(base_url, email, api_token, verify_ssl=False):
    """Fetch global Status & Issue Type lists from Jira Cloud REST API v3."""
    auth = HTTPBasicAuth(email, api_token)
    headers = {"Accept": "application/json"}
    print(f"[CLOUD-API] 전체 조회 중: {base_url}...", flush=True)

    status_url = f"{base_url}/rest/api/3/status"
    issuetype_url = f"{base_url}/rest/api/3/issuetype"

    try:
        r_status = requests.get(status_url, auth=auth, headers=headers, verify=verify_ssl, timeout=REQUEST_TIMEOUT)
        r_status.raise_for_status()
        status_items = r_status.json()
    except requests.RequestException as e:
        raise RuntimeError(f"Jira Cloud Status API 호출 실패 ({status_url}): {e}") from e

    try:
        r_type = requests.get(issuetype_url, auth=auth, headers=headers, verify=verify_ssl, timeout=REQUEST_TIMEOUT)
        r_type.raise_for_status()
        type_items = r_type.json()
    except requests.RequestException as e:
        raise RuntimeError(f"Jira Cloud Issue Type API 호출 실패 ({issuetype_url}): {e}") from e

    statuses = sorted({(item.get("name") or "").strip() for item in status_items if item.get("name")})
    issuetypes = sorted({(item.get("name") or "").strip() for item in type_items if item.get("name")})
    return statuses, issuetypes, {"mode": "cloud_rest_api_global"}


def fetch_cloud_by_projects(base_url, email, api_token, project_keys, verify_ssl=False, workers=8):
    """Fetch Statuses & Issue Types scoped to project_keys via /rest/api/3/project/{key}/statuses."""
    auth = HTTPBasicAuth(email, api_token)
    headers = {"Accept": "application/json"}
    print(
        f"[CLOUD-API] 프로젝트별 조회 중: {base_url} (대상 {len(project_keys)}건, workers={workers})...",
        flush=True,
    )

    session = requests.Session()
    session.auth = auth
    session.headers.update(headers)

    statuses = set()
    issuetypes = set()
    missing_projects = []
    error_projects = {}

    def _fetch_one(pkey):
        url = f"{base_url}/rest/api/3/project/{pkey}/statuses"
        resp = session.get(url, verify=verify_ssl, timeout=REQUEST_TIMEOUT)
        if resp.status_code == 404:
            return pkey, None, "not_found"
        resp.raise_for_status()
        return pkey, resp.json(), None

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futures = {ex.submit(_fetch_one, pk): pk for pk in project_keys}
        for fut in as_completed(futures):
            pk = futures[fut]
            try:
                _, data, err = fut.result()
                if err == "not_found":
                    missing_projects.append(pk)
                    continue
                for it in (data or []):
                    it_name = (it.get("name") or "").strip()
                    if it_name:
                        issuetypes.add(it_name)
                    for st in (it.get("statuses") or []):
                        st_name = (st.get("name") or "").strip()
                        if st_name:
                            statuses.add(st_name)
            except requests.RequestException as e:
                error_projects[pk] = str(e)

    meta = {
        "mode": "cloud_rest_api_projects",
        "requested_projects": len(project_keys),
        "found_projects": len(project_keys) - len(missing_projects) - len(error_projects),
        "missing_projects_in_cloud": sorted(missing_projects),
        "error_projects": error_projects,
    }
    return sorted(statuses), sorted(issuetypes), meta


# ---------------------------------------------------------------------------
# Comparison & Report Output
# ---------------------------------------------------------------------------

def compare_lists(dc_names, cloud_names):
    """Compare DC vs Cloud name lists (exact match + case-insensitive diff hint)."""
    dc_set = set(dc_names)
    cloud_set = set(cloud_names)
    cloud_lower_map = {n.lower(): n for n in cloud_names}

    missing_exact = sorted(dc_set - cloud_set, key=lambda s: s.lower())
    case_only_diff = []
    truly_missing = []
    for name in missing_exact:
        if name.lower() in cloud_lower_map:
            case_only_diff.append((name, cloud_lower_map[name.lower()]))
        else:
            truly_missing.append(name)

    cloud_only = sorted(cloud_set - dc_set, key=lambda s: s.lower())
    return {
        "dc_count": len(dc_set),
        "cloud_count": len(cloud_set),
        "diff": len(cloud_set) - len(dc_set),
        "missing_exact": missing_exact,
        "truly_missing": truly_missing,
        "case_only_diff": case_only_diff,
        "cloud_only": cloud_only,
    }


def print_report(status_cmp, type_cmp, dc_meta, cloud_meta, dc_source, cloud_scope):
    """Print clean console table + missing lists."""
    sep = "+" + "-" * 18 + "+" + "-" * 14 + "+" + "-" * 15 + "+" + "-" * 12 + "+" + "-" * 18 + "+"
    print("\n" + "=" * 83)
    print("  Jira DC (As-is) vs Jira Cloud (To-be) Status & Issue Type 비교 리포트")
    print("=" * 83)
    print(f"  - DC 조회 방식    : {dc_source.upper()}", end="")
    if "found_projects" in dc_meta:
        print(
            f" (대상 프로젝트 {dc_meta['found_projects']}/{dc_meta['requested_projects']}건, "
            f"used_status={dc_meta['used_status_count']}, scheme_status={dc_meta['scheme_status_count']}, "
            f"used_type={dc_meta['used_issuetype_count']}, scheme_type={dc_meta['scheme_issuetype_count']})"
        )
    else:
        print(" (전체 인스턴스)")

    print(f"  - Cloud 조회 방식 : {cloud_scope.upper()}", end="")
    if "found_projects" in cloud_meta:
        print(f" (대상 프로젝트 {cloud_meta['found_projects']}/{cloud_meta['requested_projects']}건)")
    else:
        print(" (전체 /rest/api/3/status, /rest/api/3/issuetype)")

    print("\n" + sep)
    print(
        f"| {'항목':<14} | {'As-is (DC)':>12} | {'To-be (Cloud)':>13} | {'Diff (C-D)':>10} | {'DC 누락 (미이관)':>14} |"
    )
    print(sep)
    print(
        f"| {'Status':<16} | {status_cmp['dc_count']:>12,} | {status_cmp['cloud_count']:>13,} "
        f"| {status_cmp['diff']:>+10,} | {len(status_cmp['truly_missing']):>16,} |"
    )
    print(
        f"| {'Issue Type':<16} | {type_cmp['dc_count']:>12,} | {type_cmp['cloud_count']:>13,} "
        f"| {type_cmp['diff']:>+10,} | {len(type_cmp['truly_missing']):>16,} |"
    )
    print(sep)

    # 1. 누락된 Status 목록
    print(f"\n[1] DC에는 있으나 Cloud에 누락된 Status ({len(status_cmp['truly_missing'])}건)")
    if status_cmp["truly_missing"]:
        for idx, name in enumerate(status_cmp["truly_missing"], start=1):
            print(f"  {idx:>3}. {name}")
    else:
        print("  (누락 없음)")

    if status_cmp["case_only_diff"]:
        print(f"\n  * 참고 - 대소문자만 다른 Status ({len(status_cmp['case_only_diff'])}건):")
        for dc_n, cl_n in status_cmp["case_only_diff"]:
            print(f"    - DC: {dc_n!r}  <->  Cloud: {cl_n!r}")

    # 2. 누락된 Issue Type 목록
    print(f"\n[2] DC에는 있으나 Cloud에 누락된 Issue Type ({len(type_cmp['truly_missing'])}건)")
    if type_cmp["truly_missing"]:
        for idx, name in enumerate(type_cmp["truly_missing"], start=1):
            print(f"  {idx:>3}. {name}")
    else:
        print("  (누락 없음)")

    if type_cmp["case_only_diff"]:
        print(f"\n  * 참고 - 대소문자만 다른 Issue Type ({len(type_cmp['case_only_diff'])}건):")
        for dc_n, cl_n in type_cmp["case_only_diff"]:
            print(f"    - DC: {dc_n!r}  <->  Cloud: {cl_n!r}")

    if dc_meta.get("missing_projects_in_dc"):
        missing_dc = dc_meta["missing_projects_in_dc"]
        print(f"\n[참고] DC DB에서 찾지 못한 projects.txt 키 ({len(missing_dc)}건): {', '.join(missing_dc[:20])}" + (" ..." if len(missing_dc) > 20 else ""))

    if cloud_meta.get("missing_projects_in_cloud"):
        missing_cl = cloud_meta["missing_projects_in_cloud"]
        print(f"\n[참고] Cloud에서 찾지 못한 projects.txt 키 ({len(missing_cl)}건): {', '.join(missing_cl[:20])}" + (" ..." if len(missing_cl) > 20 else ""))


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def parse_args():
    parser = argparse.ArgumentParser(
        description="Jira DC(As-is) vs Jira Cloud(To-be) Status 및 Issue Type 개수/누락 비교 리포트"
    )
    parser.add_argument(
        "--projects-file",
        default="../../data/projects.txt",
        help="대상 프로젝트 키 목록 파일 (기본: ./projects.txt)",
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="env 파일 경로 (기본: ./env 또는 ../env 자동 탐색)",
    )
    parser.add_argument(
        "--dc-source",
        choices=["db", "api"],
        default="db",
        help="DC 데이터 조회 소스: db(MySQL, projects.txt 대상) 또는 api(REST API 전체) (기본: db)",
    )
    parser.add_argument(
        "--dc-scope",
        choices=["both", "used", "scheme"],
        default="both",
        help="DC DB 조회 범위: used(실제 이슈 사용), scheme(스킴 설정), both(합집합) (기본: both)",
    )
    parser.add_argument(
        "--dc-env",
        choices=["OPS", "STG"],
        default="OPS",
        help="DC REST API 모드 사용 시 환경 선택 (기본: OPS)",
    )
    parser.add_argument(
        "--cloud-env",
        choices=["OPS", "SANDBOX"],
        default="OPS",
        help="Cloud 환경 선택 (기본: OPS)",
    )
    parser.add_argument(
        "--cloud-scope",
        choices=["global", "projects"],
        default="global",
        help="Cloud 조회 범위: global(/rest/api/3/status,issuetype) 또는 projects(projects.txt별 조회) (기본: global)",
    )
    parser.add_argument(
        "--verify-ssl",
        action="store_true",
        help="HTTPS SSL 인증서 검증 활성화 (기본: 비활성화)",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="비교 결과를 JSON 파일로 저장할 경로 (선택)",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    loaded_env = load_environment(args.env_file)
    if loaded_env:
        print(f"[ENV] 로드됨: {loaded_env.resolve()}", flush=True)
    else:
        print("[ENV] 경고: env 파일을 찾지 못해 현재 환경 변수/상단 설정을 사용합니다.", flush=True)

    dc_verify = True if args.verify_ssl else DC_VERIFY_SSL
    cloud_verify = True if args.verify_ssl else CLOUD_VERIFY_SSL

    try:
        project_keys = None
        if args.dc_source == "db" or args.cloud_scope == "projects":
            project_keys = load_project_keys(args.projects_file)
            print(f"[PROJECTS] {args.projects_file}에서 {len(project_keys)}개 프로젝트 로드 완료", flush=True)

        # 1. DC 조회
        if args.dc_source == "db":
            dc_statuses, dc_types, dc_meta = fetch_dc_from_db(project_keys, dc_scope=args.dc_scope)
        else:
            dc_url, dc_pat = resolve_dc_api_config(args.dc_env)
            dc_statuses, dc_types, dc_meta = fetch_dc_from_api(dc_url, dc_pat, verify_ssl=dc_verify)

        # 2. Cloud 조회
        cloud_url, cloud_email, cloud_token = resolve_cloud_api_config(args.cloud_env)
        if args.cloud_scope == "projects":
            cloud_statuses, cloud_types, cloud_meta = fetch_cloud_by_projects(
                cloud_url, cloud_email, cloud_token, project_keys, verify_ssl=cloud_verify
            )
        else:
            cloud_statuses, cloud_types, cloud_meta = fetch_cloud_global(
                cloud_url, cloud_email, cloud_token, verify_ssl=cloud_verify
            )

        # 3. 비교 및 출력
        status_cmp = compare_lists(dc_statuses, cloud_statuses)
        type_cmp = compare_lists(dc_types, cloud_types)
        print_report(status_cmp, type_cmp, dc_meta, cloud_meta, args.dc_source, args.cloud_scope)

        # 4. 선택적 JSON 저장
        if args.output:
            out_path = Path(args.output)
            payload = {
                "generated_at": datetime.now().isoformat(timespec="seconds"),
                "dc_source": args.dc_source,
                "dc_scope": args.dc_scope if args.dc_source == "db" else "global",
                "cloud_scope": args.cloud_scope,
                "dc_meta": dc_meta,
                "cloud_meta": cloud_meta,
                "status": {
                    **status_cmp,
                    "dc_list": dc_statuses,
                    "cloud_list": cloud_statuses,
                },
                "issuetype": {
                    **type_cmp,
                    "dc_list": dc_types,
                    "cloud_list": cloud_types,
                },
            }
            out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"\n[SAVED] JSON 리포트 저장 완료: {out_path.resolve()}", flush=True)

    except Exception as e:
        print(f"\n[ERROR] {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
