#!/usr/bin/env python3
"""Download JCMA Legacy Post-Migration Report (ZIP) by Plan ID and summarize contents.

Workflow:
  1. GET {DC_URL}/rest/migration/latest/plan/details/{planId}
     -> extract plan.preflightCheckExecutionId (and plan.name)
  2. GET {DC_URL}/rest/migration/latest/report/{preflightCheckExecutionId}/post?planName={fileName}
     -> download post-migration-report.zip
  3. Inspect ZIP contents and print a console summary (CSV/HTML/JSON/TXT).

Usage:
  python3 fetch_post_migration_report.py <planId>
  python3 fetch_post_migration_report.py <planId> --dc-env OPS --plan-name wave2
  python3 fetch_post_migration_report.py --list-plans --dc-env OPS
"""

import argparse
from collections import Counter
import csv
import html
import io
import json
import os
from pathlib import Path
import re
import sys
import warnings
import zipfile

import requests
from requests.auth import HTTPBasicAuth
import urllib3

warnings.filterwarnings("ignore")
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None


# ---------------------------------------------------------------------------
# Environment & Auth Helpers
# ---------------------------------------------------------------------------

def load_environment(env_file=None):
    """Load ./env or ../env into os.environ."""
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


def build_dc_session(dc_env="OPS", verify_ssl=False):
    """Create a requests.Session authenticated to Jira DC (PAT -> Basic fallback)."""
    prefix = f"JIRA_DC_{dc_env.upper()}"
    base_url = (_clean_env(f"{prefix}_URL") or _clean_env("JIRA_DC_URL")).rstrip("/")
    if not base_url:
        raise ValueError(f"Jira DC URL이 설정되지 않았습니다 ({prefix}_URL).")

    token = _clean_env(f"{prefix}_API_TOKEN") or _clean_env(f"{prefix}_TOKEN")
    username = _clean_env(f"{prefix}_USERNAME") or _clean_env(f"{prefix}_USER")
    password = _clean_env(f"{prefix}_PASSWORD") or _clean_env(f"{prefix}_PW")

    candidates = []
    if token:
        candidates.append(("PAT", {"Authorization": f"Bearer {token}"}, None))
    if username and password:
        candidates.append(("Basic", {}, HTTPBasicAuth(username, password)))

    if not candidates:
        raise ValueError(f"{prefix}_API_TOKEN 또는 {prefix}_USERNAME/{prefix}_PASSWORD를 설정하세요.")

    last_err = None
    for label, extra_headers, auth in candidates:
        sess = requests.Session()
        sess.verify = verify_ssl
        sess.headers.update({"Accept": "application/json", **extra_headers})
        if auth:
            sess.auth = auth
        try:
            r = sess.get(f"{base_url}/rest/api/2/myself", timeout=15)
            if r.status_code == 200:
                print(f"[DC] 인증 성공 ({label}): {base_url}", flush=True)
                return base_url, sess
            last_err = f"{label}: HTTP {r.status_code}"
        except requests.RequestException as e:
            last_err = f"{label}: {e}"

    raise RuntimeError(f"Jira DC 인증 실패 ({base_url}): {last_err}")


# ---------------------------------------------------------------------------
# JCMA API Calls
# ---------------------------------------------------------------------------

def list_jcma_plans(base_url, session):
    """Best-effort listing of JCMA migration plans."""
    endpoints = [
        "/rest/migration/latest/plan/all",
        "/rest/migration/latest/plan",
    ]
    for ep in endpoints:
        url = f"{base_url}{ep}"
        try:
            resp = session.get(url, timeout=30)
            if resp.status_code == 200:
                data = resp.json()
                plans = data if isinstance(data, list) else data.get("plans") or data.get("values") or []
                print(f"\n=== JCMA 플랜 목록 ({len(plans)}건) ===")
                for p in plans:
                    pid = p.get("id") or p.get("planId") or "N/A"
                    pname = p.get("name") or p.get("planName") or "N/A"
                    status = p.get("status") or p.get("migrationStatus") or "N/A"
                    exec_id = p.get("preflightCheckExecutionId") or ""
                    print(f"  - ID: {pid} | Name: {pname} | Status: {status}" + (f" | ExecID: {exec_id}" if exec_id else ""))
                return True
        except Exception:
            continue
    print("[WARN] JCMA 플랜 목록 조회 엔드포인트에서 응답을 받지 못했습니다. Jira JCMA UI URL에서 planId를 확인해 주세요.")
    return False


def fetch_plan_details(base_url, session, plan_id):
    """Step 1: GET /rest/migration/latest/plan/details/{planId}"""
    url = f"{base_url}/rest/migration/latest/plan/details/{plan_id}"
    print(f"[STEP 1] Plan Details 조회 중: {url}", flush=True)
    resp = session.get(url, timeout=30)
    try:
        resp.raise_for_status()
    except requests.HTTPError as e:
        raise RuntimeError(f"Plan Details 조회 실패 (HTTP {resp.status_code}): {resp.text[:300]}") from e

    data = resp.json()
    plan = data.get("plan") if isinstance(data.get("plan"), dict) else data
    exec_id = (
        plan.get("preflightCheckExecutionId")
        or data.get("preflightCheckExecutionId")
        or plan.get("executionId")
    )
    plan_name = plan.get("name") or data.get("planName") or f"plan_{plan_id}"
    status = plan.get("status") or data.get("status") or "N/A"

    print(f"  - Plan ID                  : {plan_id}")
    print(f"  - Plan Name                : {plan_name}")
    print(f"  - Status                   : {status}")
    print(f"  - preflightCheckExecutionId: {exec_id}")

    if not exec_id:
        raise RuntimeError(
            "응답 JSON에서 preflightCheckExecutionId를 찾지 못했습니다.\n"
            f"응답 키: {list(data.keys()) if isinstance(data, dict) else type(data)}"
        )

    return exec_id, plan_name, data


def download_post_migration_report(base_url, session, exec_id, plan_name, output_zip):
    """Step 2: GET /rest/migration/latest/report/{preflightCheckExecutionId}/post?planName={fileName}"""
    safe_name = re.sub(r"[^\w.\-]+", "_", plan_name).strip("_") or "post-migration-report"
    url = f"{base_url}/rest/migration/latest/report/{exec_id}/post"
    params = {"planName": safe_name}
    print(f"\n[STEP 2] Post-Migration Report 다운로드 중: {url}?planName={safe_name}", flush=True)

    with session.get(
        url,
        params=params,
        headers={"Accept": "application/zip, application/octet-stream, */*"},
        allow_redirects=True,
        stream=True,
        timeout=(30, 300),
    ) as resp:
        try:
            resp.raise_for_status()
        except requests.HTTPError as e:
            raise RuntimeError(
                f"Post-Migration Report 다운로드 실패 (HTTP {resp.status_code}): {resp.text[:300]}"
            ) from e

        out_path = Path(output_zip)
        total_bytes = 0
        with out_path.open("wb") as f:
            for chunk in resp.iter_content(chunk_size=65536):
                if chunk:
                    f.write(chunk)
                    total_bytes += len(chunk)

    print(f"  - 저장 완료: {out_path.resolve()} ({total_bytes:,} bytes)", flush=True)
    return out_path


# ---------------------------------------------------------------------------
# ZIP Inspection & Console Summary
# ---------------------------------------------------------------------------

def _strip_html_tables(html_text):
    """Extract table rows from an HTML report for console display."""
    rows_out = []
    for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", html_text, flags=re.S | re.I):
        cells = re.findall(r"<(?:th|td)\b[^>]*>(.*?)</(?:th|td)>", tr, flags=re.S | re.I)
        cleaned = [
            re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", c))).strip()
            for c in cells
        ]
        if any(cleaned):
            rows_out.append(cleaned)
    return rows_out


def summarize_zip_report(zip_path, extract_dir=None):
    """Step 3: Inspect ZIP contents, optionally extract, and print console summary."""
    zip_path = Path(zip_path)
    if not zipfile.is_zipfile(zip_path):
        print(f"\n[WARN] '{zip_path}' 파일이 유효한 ZIP 형식이 아닙니다. 내용 앞부분을 출력합니다:")
        print(zip_path.read_text(encoding="utf-8", errors="replace")[:1000])
        return

    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        print(f"\n=== Post-Migration Report ZIP 구성 ({len(infos)}개 파일) ===")
        for info in infos:
            print(f"  - {info.filename} ({info.file_size:,} bytes)")

        if extract_dir:
            ext_path = Path(extract_dir)
            ext_path.mkdir(parents=True, exist_ok=True)
            zf.extractall(ext_path)
            print(f"\n[EXTRACT] 압축 해제 완료: {ext_path.resolve()}")

        print("\n=== 리포트 내용 요약 ===")
        for info in infos:
            fname = info.filename
            lower = fname.lower()
            raw_bytes = zf.read(fname)

            # 1. CSV files
            if lower.endswith(".csv"):
                text = raw_bytes.decode("utf-8-sig", errors="replace")
                reader = csv.DictReader(io.StringIO(text))
                rows = list(reader)
                print(f"\n[CSV] {fname} (총 {len(rows):,}행)")
                if reader.fieldnames:
                    print(f"  컬럼: {', '.join(reader.fieldnames)}")
                    # Status / Entity / Type 계열 컬럼이 있으면 항목별 집계 출력
                    group_cols = [
                        c for c in reader.fieldnames
                        if any(k in c.lower() for k in ("status", "outcome", "state", "type", "entity", "result"))
                    ]
                    for col in group_cols[:2]:
                        cnt = Counter((r.get(col) or "(empty)").strip() for r in rows)
                        summary_str = ", ".join(f"{k}: {v:,}" for k, v in cnt.most_common(15))
                        print(f"  {col} 집계: {summary_str}")

            # 2. HTML summary files
            elif lower.endswith((".html", ".htm")):
                text = raw_bytes.decode("utf-8", errors="replace")
                table_rows = _strip_html_tables(text)
                print(f"\n[HTML] {fname} (테이블 행 {len(table_rows):,}건)")
                for r in table_rows[:60]:
                    print("  | " + " | ".join(r) + " |")
                if len(table_rows) > 60:
                    print(f"  ... ({len(table_rows) - 60}행 생략, 압축 해제 파일에서 전체 확인 가능)")

            # 3. JSON files
            elif lower.endswith(".json"):
                text = raw_bytes.decode("utf-8", errors="replace")
                try:
                    obj = json.loads(text)
                    print(f"\n[JSON] {fname}")
                    if isinstance(obj, dict):
                        for k, v in list(obj.items())[:30]:
                            if isinstance(v, (int, float, str, bool)) or v is None:
                                print(f"  - {k}: {v}")
                            elif isinstance(v, list):
                                print(f"  - {k}: list ({len(v):,} items)")
                            elif isinstance(v, dict):
                                print(f"  - {k}: dict ({len(v):,} keys)")
                    elif isinstance(obj, list):
                        print(f"  - 총 {len(obj):,}개 항목")
                except json.JSONDecodeError:
                    print(f"\n[JSON] {fname} (파싱 불가)")

            # 4. TXT / summary log files
            elif lower.endswith((".txt", ".log")) and "summary" in lower:
                text = raw_bytes.decode("utf-8", errors="replace")
                lines = text.splitlines()
                print(f"\n[TXT] {fname} ({len(lines):,}줄)")
                for line in lines[:50]:
                    print(f"  {line}")
                if len(lines) > 50:
                    print(f"  ... ({len(lines) - 50}줄 생략)")


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def parse_args():
    parser = argparse.ArgumentParser(
        description="JCMA Plan ID로 Legacy Post-Migration Report (ZIP)를 다운로드하고 내용을 요약합니다."
    )
    parser.add_argument(
        "plan_id",
        nargs="?",
        default=None,
        help="JCMA 플랜 ID (생략 시 대화형 입력)",
    )
    parser.add_argument(
        "--list-plans",
        action="store_true",
        help="JCMA 플랜 목록 조회 시도 후 종료",
    )
    parser.add_argument(
        "--plan-name",
        default=None,
        help="다운로드 요청 시 사용할 planName 쿼리 값 (기본: Plan Details의 plan.name)",
    )
    parser.add_argument(
        "--dc-env",
        choices=["OPS", "STG"],
        default="OPS",
        help="Jira DC 환경 선택 (기본: OPS)",
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="env 파일 경로 (기본: ./env 또는 ../env 자동 탐색)",
    )
    parser.add_argument(
        "-o", "--output",
        default=None,
        help="저장할 ZIP 파일 경로 (기본: post-migration-report-<planId>.zip)",
    )
    parser.add_argument(
        "--extract-dir",
        default=None,
        help="ZIP 압축 해제 폴더 (기본: post-migration-report-<planId>/)",
    )
    parser.add_argument(
        "--no-extract",
        action="store_true",
        help="ZIP 압축 해제 없이 콘솔 요약만 출력",
    )
    parser.add_argument(
        "--verify-ssl",
        action="store_true",
        help="HTTPS SSL 인증서 검증 활성화 (기본: 비활성화)",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    loaded = load_environment(args.env_file)
    if loaded:
        print(f"[ENV] 로드됨: {loaded.resolve()}", flush=True)
    else:
        print("[ENV] 경고: env 파일을 찾지 못해 현재 환경 변수를 사용합니다.", flush=True)

    try:
        base_url, session = build_dc_session(args.dc_env, verify_ssl=args.verify_ssl)

        if args.list_plans:
            list_jcma_plans(base_url, session)
            return

        plan_id = (args.plan_id or "").strip()
        if not plan_id:
            plan_id = input("JCMA Plan ID를 입력하세요: ").strip()
            if not plan_id:
                print("오류: Plan ID가 비어 있습니다.", file=sys.stderr)
                sys.exit(1)

        exec_id, detected_name, _ = fetch_plan_details(base_url, session, plan_id)
        plan_name = args.plan_name or detected_name
        output_zip = args.output or f"post-migration-report-{plan_id}.zip"
        extract_dir = None if args.no_extract else (args.extract_dir or f"post-migration-report-{plan_id}")

        zip_path = download_post_migration_report(base_url, session, exec_id, plan_name, output_zip)
        summarize_zip_report(zip_path, extract_dir=extract_dir)

    except Exception as e:
        print(f"\n[ERROR] {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
