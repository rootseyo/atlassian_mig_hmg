"""Check Jira DC MySQL DB and Audit Logs for the remaining 20 projects with no recorded Lead change."""
from __future__ import annotations

import argparse
import csv
import html
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

try:
    import pymysql
except ModuleNotFoundError:
    pymysql = None

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_CSV_PATH = SCRIPT_DIR / "wave2_lead_email_changes_20261123.csv"
DEFAULT_HTML_OUTPUT = SCRIPT_DIR / "remaining_20_lead_check_report.html"


def log_step(msg: str) -> None:
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def load_env_file(base_dir: Path) -> Path | None:
    for parent in (base_dir, base_dir.parent):
        for name in ("env", ".env"):
            env_path = parent / name
            if not env_path.is_file():
                continue
            for line in env_path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = value
            return env_path
    return None


def get_db_config_from_env() -> dict[str, str | int]:
    def _clean(name: str, default: str = "") -> str:
        return os.getenv(name, default).strip().strip('"').strip("'")

    try:
        port = int(_clean("JIRA_DB_PORT", "3306"))
    except ValueError:
        port = 3306

    return {
        "host": _clean("JIRA_DB_HOST"),
        "port": port,
        "user": _clean("JIRA_DB_USER"),
        "password": _clean("JIRA_DB_PASSWORD"),
        "database": _clean("JIRA_DB_NAME"),
    }


def load_remaining_targets(csv_path: Path, include_all: bool = False) -> list[dict[str, str]]:
    """Load target projects from wave2_lead_email_changes_20261123.csv (default: rows without Audit_Log_변경일시)."""
    if not csv_path.is_file():
        raise FileNotFoundError(f"CSV 파일을 찾을 수 없습니다: {csv_path}")

    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))

    if include_all:
        return rows
    return [r for r in rows if not (r.get("Audit_Log_변경일시") or "").strip()]


def _table_exists(cur, db_name: str, table_name: str) -> bool:
    cur.execute(
        """
        SELECT 1
        FROM information_schema.tables
        WHERE table_schema = %s AND LOWER(table_name) = LOWER(%s)
        LIMIT 1
        """,
        (db_name, table_name),
    )
    return cur.fetchone() is not None


def _get_table_columns(cur, db_name: str, table_name: str) -> dict[str, str]:
    cur.execute(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = %s AND LOWER(table_name) = LOWER(%s)
        """,
        (db_name, table_name),
    )
    cols: dict[str, str] = {}
    for row in cur.fetchall():
        name = row.get("column_name") or row.get("COLUMN_NAME") or ""
        if name:
            cols[name.upper()] = name
    return cols


def _pick_col(cols: dict[str, str], *candidates: str) -> str | None:
    for cand in candidates:
        if cand.upper() in cols:
            return cols[cand.upper()]
    return None


def _resolve_current_leads(cur, pkeys: list[str]) -> dict[str, dict[str, str]]:
    """Fetch current project row and resolved lead info from project/app_user/cwd_user."""
    if not pkeys:
        return {}
    placeholders = ", ".join(["%s"] * len(pkeys))
    cur.execute(
        f"""
        SELECT p.id AS project_id,
               p.pkey,
               p.pname,
               p.`lead` AS lead_ident,
               au.user_key,
               au.lower_user_name,
               cu.display_name,
               cu.email_address,
               cu.updated_date AS user_updated_date
        FROM project p
        LEFT JOIN app_user au ON LOWER(au.user_key) = LOWER(p.`lead`)
        LEFT JOIN (
            SELECT u.lower_user_name,
                   u.display_name,
                   u.email_address,
                   u.updated_date,
                   ROW_NUMBER() OVER (
                       PARTITION BY u.lower_user_name
                       ORDER BY CASE WHEN u.active = 1 THEN 0 ELSE 1 END,
                                CASE WHEN cd.active = 1 THEN 0 ELSE 1 END,
                                COALESCE(CAST(cd.directory_position AS UNSIGNED), 999999),
                                u.id
                   ) AS rn
            FROM cwd_user u
            LEFT JOIN cwd_directory cd ON cd.id = u.directory_id
        ) cu ON cu.lower_user_name = COALESCE(au.lower_user_name, LOWER(p.`lead`)) AND cu.rn = 1
        WHERE p.pkey IN ({placeholders})
        """,
        pkeys,
    )
    out: dict[str, dict[str, str]] = {}
    for r in cur.fetchall():
        upd = r.get("user_updated_date")
        out[r["pkey"]] = {
            "project_id": str(r["project_id"]),
            "pname": (r.get("pname") or "").strip(),
            "lead_ident": (r.get("lead_ident") or "").strip(),
            "user_key": (r.get("user_key") or "").strip(),
            "lower_user_name": (r.get("lower_user_name") or "").strip(),
            "display_name": (r.get("display_name") or "").strip(),
            "email": (r.get("email_address") or "").strip(),
            "user_updated": upd.strftime("%Y-%m-%d %H:%M:%S") if isinstance(upd, datetime) else str(upd or ""),
        }
    return out


def check_projects_in_mysql(
    db_config: dict[str, str | int],
    targets: list[dict[str, str]],
) -> tuple[list[dict[str, str]], dict[str, str]]:
    if pymysql is None:
        raise RuntimeError("pymysql 패키지가 설치되어 있지 않습니다. `pip install pymysql` 후 실행하세요.")

    missing = [k for k in ("host", "user", "password", "database") if not db_config.get(k)]
    if missing:
        raise ValueError(f"DB 환경변수가 누락되었습니다: {', '.join(missing)}")

    log_step(f"MySQL 연결 시도: {db_config['host']}:{db_config['port']}/{db_config['database']}")
    t0 = time.monotonic()
    conn = pymysql.connect(
        host=str(db_config["host"]),
        port=int(db_config["port"]),
        user=str(db_config["user"]),
        password=str(db_config["password"]),
        database=str(db_config["database"]),
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        connect_timeout=15,
        read_timeout=300,
    )
    log_step(f"MySQL 연결 완료 ({time.monotonic() - t0:.2f}초)")

    results: list[dict[str, str]] = []
    meta = {
        "audit_table": "없음",
        "retention_min": "-",
        "retention_max": "-",
    }

    try:
        with conn.cursor() as cur:
            db_name = str(db_config["database"])
            pkeys = [t["프로젝트키"] for t in targets]

            t_step = time.monotonic()
            log_step(f"[1/3] 대상 {len(pkeys)}개 프로젝트의 현재 DB 상태 조회 중...")
            current_map = _resolve_current_leads(cur, pkeys)
            log_step(f"[1/3] 현재 DB 상태 조회 완료 ({time.monotonic() - t_step:.2f}초)")

            audit_by_pkey: dict[str, list[dict[str, str]]] = {k: [] for k in pkeys}

            if _table_exists(cur, db_name, "AO_C77861_AUDIT_ENTITY"):
                meta["audit_table"] = "AO_C77861_AUDIT_ENTITY"
                cols = _get_table_columns(cur, db_name, "AO_C77861_AUDIT_ENTITY")
                ts_col = _pick_col(cols, "ENTITY_TIMESTAMP", "TIMESTAMP", "CREATED")
                action_col = _pick_col(cols, "ACTION", "ACTION_T_KEY", "METHOD")
                cat_col = _pick_col(cols, "CATEGORY", "AREA", "ACTION_CATEGORY")
                res_id_col = _pick_col(cols, "PRIMARY_RESOURCE_ID", "RESOURCE_ID", "OBJECT_ID")
                res_name_col = _pick_col(cols, "PRIMARY_RESOURCE_NAME", "RESOURCE_NAME", "OBJECT_NAME")
                search_col = _pick_col(cols, "SEARCH_KEY", "SEARCH_STRING")
                change_col = _pick_col(cols, "CHANGE_VALUES", "CHANGED_VALUES", "ATTRIBUTES", "EXTRA_ATTRIBUTES")
                resources_col = _pick_col(cols, "RESOURCES", "RESOURCES_JSON", "AFFECTED_OBJECTS")

                t_step = time.monotonic()
                log_step("[2/3] Audit Log 전체 보존 범위 확인 중...")
                if ts_col:
                    cur.execute(
                        f"SELECT FROM_UNIXTIME(MIN(`{ts_col}`)/1000) AS min_ts, "
                        f"FROM_UNIXTIME(MAX(`{ts_col}`)/1000) AS max_ts FROM AO_C77861_AUDIT_ENTITY"
                    )
                    stat = cur.fetchone() or {}
                    meta["retention_min"] = str(stat.get("min_ts") or "-")
                    meta["retention_max"] = str(stat.get("max_ts") or "-")
                log_step(f"[2/3] 보존 범위: {meta['retention_min']} ~ {meta['retention_max']} ({time.monotonic() - t_step:.2f}초)")

                t_step = time.monotonic()
                log_step("[3/3] 20개 프로젝트의 모든 프로젝트 관련 Audit Log 정밀 검색 중 (lead 키워드 제한 없이 조회)...")
                select_parts = [
                    f"FROM_UNIXTIME(`{ts_col}` / 1000) AS changed_at" if ts_col else "NULL AS changed_at",
                    f"`{action_col}` AS action_val" if action_col else "'' AS action_val",
                    f"`{cat_col}` AS cat_val" if cat_col else "'' AS cat_val",
                    f"`{res_id_col}` AS res_id" if res_id_col else "'' AS res_id",
                    f"`{res_name_col}` AS res_name" if res_name_col else "'' AS res_name",
                    f"`{search_col}` AS search_key" if search_col else "'' AS search_key",
                    f"`{change_col}` AS change_values" if change_col else "'' AS change_values",
                    f"`{resources_col}` AS resources_json" if resources_col else "'' AS resources_json",
                ]
                proj_conds = []
                if cat_col:
                    proj_conds.append(f"LOWER(COALESCE(`{cat_col}`, '')) IN ('projects', 'project')")
                if action_col:
                    proj_conds.append(f"LOWER(COALESCE(`{action_col}`, '')) LIKE '%project%'")
                where_sql = ("WHERE (" + " OR ".join(proj_conds) + ")") if proj_conds else ""
                order_sql = f"ORDER BY `{ts_col}` DESC" if ts_col else ""

                cur.execute(f"SELECT {', '.join(select_parts)} FROM AO_C77861_AUDIT_ENTITY {where_sql} {order_sql}")
                rows = cur.fetchall()
                log_step(f"[3/3] 프로젝트 관련 감사 로그 {len(rows):,}건 스캔 중 ({time.monotonic() - t_step:.2f}초)...")

                id_to_key = {v["project_id"]: k for k, v in current_map.items()}
                name_to_key = {v["pname"].lower(): k for k, v in current_map.items() if v.get("pname")}
                key_set = set(pkeys)

                for r in rows:
                    matched_key = None
                    pid = str(r.get("res_id") or "").strip()
                    rname = (r.get("res_name") or "").strip().lower()
                    if pid in id_to_key:
                        matched_key = id_to_key[pid]
                    elif rname in name_to_key:
                        matched_key = name_to_key[rname]
                    else:
                        blob = " ".join([
                            str(r.get("search_key") or ""),
                            str(r.get("resources_json") or ""),
                            str(r.get("change_values") or ""),
                        ]).upper()
                        for k in key_set:
                            if k in blob:
                                matched_key = k
                                break

                    if matched_key:
                        ts_val = r.get("changed_at")
                        audit_by_pkey[matched_key].append({
                            "changed_at": ts_val.strftime("%Y-%m-%d %H:%M:%S") if isinstance(ts_val, datetime) else str(ts_val or ""),
                            "action": str(r.get("action_val") or ""),
                            "change_values": str(r.get("change_values") or ""),
                        })

            for t in targets:
                pkey = t["프로젝트키"]
                cur_info = current_map.get(pkey, {})
                logs = audit_by_pkey.get(pkey, [])
                lead_logs = [lg for lg in logs if "lead" in lg["change_values"].lower()]

                if lead_logs:
                    status = f"Lead 로그 {len(lead_logs)}건 발견 (확인 필요)"
                    detail = f"{lead_logs[0]['changed_at']} | {lead_logs[0]['action']} | {lead_logs[0]['change_values'][:160]}"
                elif logs:
                    status = f"Lead 변경 없음 (기타 프로젝트 로그 {len(logs)}건 존재)"
                    detail = f"최근 로그: {logs[0]['changed_at']} ({logs[0]['action']})"
                else:
                    status = "감사 로그 내 변경 이력 없음 (보존 기간 이전 변경 또는 미기록)"
                    detail = f"현재 DB lead={cur_info.get('lead_ident', '')}, user_updated={cur_info.get('user_updated', '')}"

                results.append({
                    "프로젝트키": pkey,
                    "프로젝트명": t.get("프로젝트명") or cur_info.get("pname", ""),
                    "기존_프로젝트리더": t.get("기존_프로젝트리더", ""),
                    "기존_이메일": t.get("기존_이메일", ""),
                    "변경_프로젝트리더": t.get("변경_프로젝트리더", ""),
                    "변경_이메일": t.get("변경_이메일", ""),
                    "DB_현재_Lead": f"{cur_info.get('display_name', '')} ({cur_info.get('email', '')})".strip(),
                    "판별결과": status,
                    "상세근거": detail,
                })
    finally:
        conn.close()
        log_step("MySQL 연결 종료")

    return results, meta


def render_html_report(results: list[dict[str, str]], meta: dict[str, str], generated_at: str) -> str:
    no_lead_cnt = sum(1 for r in results if "Lead 변경 없음" in r["판별결과"] or "이력 없음" in r["판별결과"])
    found_lead_cnt = len(results) - no_lead_cnt

    rows_html = []
    for idx, r in enumerate(results, 1):
        rows_html.append(
            "<tr>"
            f'<td class="num">{idx}</td>'
            f'<td><code>{html.escape(r["프로젝트키"])}</code></td>'
            f'<td>{html.escape(r["프로젝트명"])}</td>'
            f'<td>{html.escape(r["기존_프로젝트리더"])} ({html.escape(r["기존_이메일"])})</td>'
            f'<td>{html.escape(r["변경_프로젝트리더"])} ({html.escape(r["변경_이메일"])})</td>'
            f'<td>{html.escape(r["DB_현재_Lead"])}</td>'
            f'<td><strong>{html.escape(r["판별결과"])}</strong></td>'
            f'<td>{html.escape(r["상세근거"])}</td>'
            "</tr>"
        )

    tbody = "\n".join(rows_html)
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <title>나머지 {len(results)}건 Lead 변경 여부 검증 리포트</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Noto Sans KR", sans-serif; margin: 24px; background: #f4f5f7; color: #172b4d; }}
    .container {{ max-width: 1520px; margin: 0 auto; }}
    .header {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px; }}
    .btn {{ padding: 9px 14px; border-radius: 6px; border: 1px solid #dfe1e6; background: #0052cc; color: #fff; font-weight: 600; cursor: pointer; }}
    .cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; margin-bottom: 16px; }}
    .card {{ background: #fff; border: 1px solid #dfe1e6; border-radius: 8px; padding: 14px; }}
    .card-label {{ font-size: 12px; color: #5e6c84; }}
    .card-value {{ font-size: 18px; font-weight: 700; margin-top: 4px; }}
    .table-wrap {{ background: #fff; border: 1px solid #dfe1e6; border-radius: 8px; overflow: auto; max-height: 74vh; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    th, td {{ padding: 9px 11px; border-bottom: 1px solid #dfe1e6; text-align: left; white-space: nowrap; }}
    thead th {{ position: sticky; top: 0; background: #f4f5f7; }}
    td.num, th.num {{ text-align: right; }}
    code {{ background: #ebecf0; padding: 2px 5px; border-radius: 4px; }}
  </style>
</head>
<body>
  <div class="container">
    <div class="header">
      <div>
        <h1 style="margin:0; font-size:22px;">나머지 {len(results)}건 Lead 변경 이력 검증 리포트</h1>
        <div style="color:#5e6c84; font-size:13px; margin-top:4px;">생성 시각: {html.escape(generated_at)} | 테이블: {html.escape(meta["audit_table"])}</div>
      </div>
      <button class="btn" onclick="copyForConfluence()">Confluence 표 복사</button>
    </div>
    <div class="cards">
      <div class="card"><div class="card-label">검증 대상</div><div class="card-value">{len(results)}건</div></div>
      <div class="card"><div class="card-label">Audit Log 미발견</div><div class="card-value">{no_lead_cnt}건</div></div>
      <div class="card"><div class="card-label">Audit Log 추가 발견</div><div class="card-value">{found_lead_cnt}건</div></div>
      <div class="card"><div class="card-label">감사 로그 보존 범위</div><div class="card-value" style="font-size:13px;">{html.escape(meta["retention_min"])} ~ {html.escape(meta["retention_max"])}</div></div>
    </div>
    <div class="table-wrap">
      <table id="checkTable">
        <thead>
          <tr>
            <th class="num">#</th>
            <th>프로젝트키</th>
            <th>프로젝트명</th>
            <th>기존 Lead (문서)</th>
            <th>변경 Lead (DB)</th>
            <th>DB 현재 Lead</th>
            <th>판별결과</th>
            <th>상세근거</th>
          </tr>
        </thead>
        <tbody>
{tbody}
        </tbody>
      </table>
    </div>
  </div>
  <script>
    async function copyForConfluence() {{
      const tbl = document.getElementById("checkTable").outerHTML;
      try {{
        await navigator.clipboard.write([new ClipboardItem({{
          "text/html": new Blob([tbl], {{ type: "text/html" }}),
          "text/plain": new Blob([tbl], {{ type: "text/plain" }}),
        }})]);
        alert("Confluence 표 복사 완료! 편집기에서 붙여넣기 하세요.");
      }} catch (e) {{
        alert("복사 실패: " + e);
      }}
    }}
  </script>
</body>
</html>
"""


def main() -> int:
    parser = argparse.ArgumentParser(
        description="wave2_lead_email_changes_20261123.csv 중 Audit Log가 없던 나머지 20건의 DB/감사 로그를 정밀 검증합니다."
    )
    parser.add_argument("--csv", type=Path, default=DEFAULT_CSV_PATH, help="입력 CSV 경로")
    parser.add_argument("--output", type=Path, default=DEFAULT_HTML_OUTPUT, help="출력 HTML 경로")
    parser.add_argument("--csv-out", type=Path, default=None, help="검증 결과 CSV 저장 경로 (선택)")
    parser.add_argument("--all", action="store_true", help="26건 전체를 대상으로 검증")
    args = parser.parse_args()

    targets = load_remaining_targets(args.csv, include_all=args.all)
    log_step(f"검증 대상 로드 완료: {len(targets)}건 ({', '.join(t['프로젝트키'] for t in targets)})")

    env_path = load_env_file(SCRIPT_DIR)
    if env_path:
        log_step(f"환경설정 로드: {env_path}")
    db_config = get_db_config_from_env()

    results, meta = check_projects_in_mysql(db_config, targets)
    for r in results:
        print(f"  - {r['프로젝트키']:10s} | {r['판별결과']} | {r['상세근거']}")

    if args.csv_out is not None:
        fields = list(results[0].keys()) if results else []
        if fields:
            with args.csv_out.open("w", encoding="utf-8-sig", newline="") as f:
                w = csv.DictWriter(f, fieldnames=fields)
                w.writeheader()
                w.writerows(results)
            log_step(f"CSV 저장 완료: {args.csv_out}")

    html_content = render_html_report(results, meta, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    args.output.write_text(html_content, encoding="utf-8")
    log_step(f"HTML 리포트 생성 완료: {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
