#!/usr/bin/env python3
"""지정한 Rich Filter ID 목록을 사용하는 Jira Dashboard 목록 추출 스크립트.

사용법:
  python3 extract_rf_dashboards.py --rf-ids 3460,4079,4119,4152,4153,4154,4281
  python3 extract_rf_dashboards.py --rf-file rf_ids.txt --out rf_dashboards.html
  python3 extract_rf_dashboards.py --rf-ids 3460,4079 --csv rf_dashboards.csv
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import html
import os
import re
import sys
import warnings
from pathlib import Path
from typing import Any

warnings.filterwarnings("ignore")

try:
    import pymysql
    import pymysql.cursors
except ImportError:
    pymysql = None


def load_env_file(base_dir: Path, custom_env: str | None = None) -> Path | None:
    """현재/상위 디렉토리에서 env 또는 .env 파일을 찾아 환경변수를 로드한다."""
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
    """환경변수에서 Jira DB 접속 정보를 읽는다."""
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


def parse_rf_ids(rf_ids_arg: str | None, rf_file: Path | None) -> list[int]:
    """콤마/공백/줄바꿈 구분된 Rich Filter ID 문자열 또는 파일에서 정수 ID 목록을 파싱한다."""
    raw_chunks: list[str] = []
    if rf_ids_arg:
        raw_chunks.append(rf_ids_arg)
    if rf_file:
        if not rf_file.is_file():
            raise FileNotFoundError(f"Rich Filter ID 파일을 찾을 수 없습니다: {rf_file}")
        raw_chunks.append(rf_file.read_text(encoding="utf-8-sig"))

    ids: set[int] = set()
    for chunk in raw_chunks:
        for token in re.split(r"[\s,;]+", chunk.strip()):
            if not token:
                continue
            if not token.isdigit():
                raise ValueError(f"유효하지 않은 Rich Filter ID: {token!r}")
            ids.add(int(token))
    return sorted(ids)


def resolve_rf_table(conn: Any) -> str | None:
    """대소문자 환경에 관계없이 AO_24D977_QRFRFE0 테이블명을 확인한다."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT TABLE_NAME FROM information_schema.TABLES
            WHERE TABLE_SCHEMA = DATABASE() AND LOWER(TABLE_NAME) = 'ao_24d977_qrfrfe0'
            LIMIT 1
            """
        )
        row = cur.fetchone()
    return row["TABLE_NAME"] if row else None


def fetch_dashboards_by_rf(conn: Any, rf_ids: list[int]) -> dict[str, Any]:
    """Rich Filter ID 목록을 사용하는 대시보드 및 Rich Filter 메타데이터를 조회한다."""
    placeholders = ", ".join(["%s"] * len(rf_ids))
    rf_table = resolve_rf_table(conn)

    rf_meta: dict[int, dict[str, Any]] = {}
    if rf_table:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT
                    rf.ID AS rich_filter_id,
                    rf.NAME AS rich_filter_name,
                    rf.JIRA_FILTER_ID AS jira_filter_id
                FROM `{rf_table}` rf
                WHERE rf.ID IN ({placeholders})
                ORDER BY rf.ID
                """,
                tuple(rf_ids),
            )
            for row in cur.fetchall():
                rf_meta[int(row["rich_filter_id"])] = row

    rf_join = (
        f"LEFT JOIN `{rf_table}` rf ON rf.ID = CAST(p.userprefvalue AS UNSIGNED)"
        if rf_table
        else ""
    )
    rf_name_expr = "rf.NAME AS rich_filter_name" if rf_table else "NULL AS rich_filter_name"

    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT
                d.id AS dashboard_id,
                d.pagename AS dashboard_name,
                d.username AS dashboard_owner,
                CAST(p.userprefvalue AS UNSIGNED) AS rich_filter_id,
                {rf_name_expr},
                COUNT(DISTINCT g.id) AS gadget_count
            FROM portalpage d
            JOIN portletconfiguration g ON d.id = g.portalpage
            JOIN gadgetuserpreference p ON g.id = p.portletconfiguration
            {rf_join}
            WHERE p.userprefkey = 'rf'
              AND p.userprefvalue REGEXP '^[0-9]+$'
              AND CAST(p.userprefvalue AS UNSIGNED) IN ({placeholders})
            GROUP BY
                d.id,
                d.pagename,
                d.username,
                CAST(p.userprefvalue AS UNSIGNED)
                {', rf.NAME' if rf_table else ''}
            ORDER BY d.id, rich_filter_id
            """,
            tuple(rf_ids),
        )
        mappings = cur.fetchall()

    dashboards_map: dict[int, dict[str, Any]] = {}
    used_rf_ids: set[int] = set()
    for row in mappings:
        did = int(row["dashboard_id"])
        rfid = int(row["rich_filter_id"])
        used_rf_ids.add(rfid)
        entry = dashboards_map.setdefault(
            did,
            {
                "dashboard_id": did,
                "dashboard_name": row["dashboard_name"],
                "dashboard_owner": row["dashboard_owner"],
                "rich_filter_ids": [],
                "rich_filter_labels": [],
                "gadget_count": 0,
            },
        )
        if rfid not in entry["rich_filter_ids"]:
            entry["rich_filter_ids"].append(rfid)
            rf_name = row.get("rich_filter_name")
            label = f"{rfid} ({rf_name})" if rf_name else str(rfid)
            entry["rich_filter_labels"].append(label)
        entry["gadget_count"] += int(row["gadget_count"])

    dashboards = [dashboards_map[k] for k in sorted(dashboards_map)]
    unused_rf_ids = [rfid for rfid in rf_ids if rfid not in used_rf_ids]
    missing_rf_ids = [rfid for rfid in rf_ids if rf_table and rfid not in rf_meta]

    return {
        "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "input_rf_ids": rf_ids,
        "dashboard_ids": [d["dashboard_id"] for d in dashboards],
        "dashboards": dashboards,
        "mappings": mappings,
        "rf_meta": rf_meta,
        "unused_rf_ids": unused_rf_ids,
        "missing_rf_ids": missing_rf_ids,
    }


def write_csv(path: Path, mappings: list[dict[str, Any]]) -> None:
    """대시보드-Rich Filter 매핑 결과를 CSV로 저장한다."""
    fieldnames = [
        "dashboard_id",
        "dashboard_name",
        "dashboard_owner",
        "rich_filter_id",
        "rich_filter_name",
        "gadget_count",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=fieldnames)
        writer.writeheader()
        for row in mappings:
            writer.writerow({k: row.get(k, "") for k in fieldnames})


def _esc(val: Any) -> str:
    return html.escape("" if val is None else str(val), quote=True)


def render_html(data: dict[str, Any]) -> str:
    """복사용 ID 카드와 대시보드 목록 테이블이 포함된 HTML 리포트를 생성한다."""
    rf_csv = ",".join(str(x) for x in data["input_rf_ids"])
    dash_csv = ",".join(str(x) for x in data["dashboard_ids"])
    unused_csv = ",".join(str(x) for x in data["unused_rf_ids"])

    dash_rows = "\n".join(
        f"<tr>"
        f"<td class='num'>{d['dashboard_id']}</td>"
        f"<td>{_esc(d['dashboard_name'])}</td>"
        f"<td>{_esc(d['dashboard_owner'])}</td>"
        f"<td class='num'>{d['gadget_count']}</td>"
        f"<td>{'<br/>'.join(_esc(lbl) for lbl in d['rich_filter_labels'])}</td>"
        f"</tr>"
        for d in data["dashboards"]
    ) or "<tr><td colspan='5' class='muted'>연결된 대시보드가 없습니다.</td></tr>"

    unused_rows = "\n".join(
        f"<tr>"
        f"<td class='num'>{rfid}</td>"
        f"<td>{_esc((data['rf_meta'].get(rfid) or {}).get('rich_filter_name') or '(존재하지 않거나 이름 없음)')}</td>"
        f"</tr>"
        for rfid in data["unused_rf_ids"]
    ) or "<tr><td colspan='2' class='muted'>모든 Rich Filter가 대시보드에 연결되어 있습니다.</td></tr>"

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Rich Filter Dashboard 추출 리포트</title>
<style>
  :root {{ --bg:#f6f8fa; --card:#fff; --line:#d0d7de; --text:#1f2328; --muted:#656d76; --accent:#0969da; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:24px; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); line-height:1.45; }}
  .wrap {{ max-width:1200px; margin:0 auto; }}
  h1 {{ margin:0 0 6px; font-size:22px; }}
  h2 {{ margin:26px 0 10px; font-size:16px; border-bottom:1px solid var(--line); padding-bottom:6px; }}
  .meta {{ color:var(--muted); font-size:13px; margin-bottom:16px; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(320px, 1fr)); gap:12px; }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:8px; padding:12px; }}
  .card-head {{ display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:8px; font-size:13px; }}
  textarea {{ width:100%; font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:13px; padding:8px; border:1px solid var(--line); border-radius:6px; background:#f8fafc; resize:vertical; }}
  .btn {{ background:var(--accent); color:#fff; border:none; border-radius:6px; padding:6px 12px; font-size:12px; cursor:pointer; }}
  .btn.copied {{ background:#1a7f37; }}
  table {{ width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--line); font-size:13px; }}
  th, td {{ border:1px solid var(--line); padding:8px 10px; text-align:left; vertical-align:top; }}
  th {{ background:#f1f5f9; font-weight:600; }}
  td.num {{ text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap; }}
  .muted {{ color:var(--muted); }}
</style>
</head>
<body>
<div class="wrap">
  <h1>Rich Filter 사용 Dashboard 추출 리포트</h1>
  <div class="meta">생성 시각: {_esc(data['generated_at'])} · 입력 Rich Filter {len(data['input_rf_ids'])}건 · 연결된 대시보드 {len(data['dashboard_ids'])}개 · 미연결 Rich Filter {len(data['unused_rf_ids'])}건</div>

  <div class="grid">
    <div class="card">
      <div class="card-head"><strong>Dashboard IDs ({len(data['dashboard_ids'])}개)</strong><button type="button" class="btn" onclick="copyText('box_dash', this)">복사</button></div>
      <textarea id="box_dash" readonly rows="2">{_esc(dash_csv or '(없음)')}</textarea>
    </div>
    <div class="card">
      <div class="card-head"><strong>입력 Rich Filter IDs ({len(data['input_rf_ids'])}개)</strong><button type="button" class="btn" onclick="copyText('box_rf', this)">복사</button></div>
      <textarea id="box_rf" readonly rows="2">{_esc(rf_csv)}</textarea>
    </div>
    <div class="card">
      <div class="card-head"><strong>대시보드 미연결 Rich Filter IDs ({len(data['unused_rf_ids'])}개)</strong><button type="button" class="btn" onclick="copyText('box_unused', this)">복사</button></div>
      <textarea id="box_unused" readonly rows="2">{_esc(unused_csv or '(없음)')}</textarea>
    </div>
  </div>

  <h2>연결된 대시보드 목록 ({len(data['dashboards'])}개)</h2>
  <table>
    <thead><tr><th>Dashboard ID</th><th>대시보드 이름</th><th>소유자</th><th>RF 가젯 수</th><th>사용 중인 Rich Filter</th></tr></thead>
    <tbody>{dash_rows}</tbody>
  </table>

  <h2>대시보드 미연결 Rich Filter ({len(data['unused_rf_ids'])}건)</h2>
  <table>
    <thead><tr><th>Rich Filter ID</th><th>Rich Filter 이름</th></tr></thead>
    <tbody>{unused_rows}</tbody>
  </table>
</div>
<script>
function copyText(id, btn) {{
  const el = document.getElementById(id);
  if (navigator.clipboard && navigator.clipboard.writeText) {{
    navigator.clipboard.writeText(el.value).then(() => markCopied(btn));
  }} else {{
    el.select();
    document.execCommand("copy");
    markCopied(btn);
  }}
}}
function markCopied(btn) {{
  const orig = btn.textContent;
  btn.textContent = "복사됨";
  btn.classList.add("copied");
  setTimeout(() => {{ btn.textContent = orig; btn.classList.remove("copied"); }}, 1500);
}}
</script>
</body>
</html>
"""


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="지정한 Rich Filter ID를 사용하는 Jira Dashboard 목록 추출")
    p.add_argument("--rf-ids", default=None, help="Rich Filter ID 목록 (콤마 또는 공백 구분, 예: 3460,4079,4119)")
    p.add_argument("--rf-file", type=Path, default=None, help="Rich Filter ID가 담긴 텍스트 파일 경로")
    p.add_argument("--env-file", default=None, help="env 파일 경로 (기본: ./env, ./.env, ../env)")
    p.add_argument("--out", type=Path, default=None, help="HTML 리포트 출력 경로 (예: rf_dashboards.html)")
    p.add_argument("--csv", type=Path, default=None, help="CSV 출력 경로 (예: rf_dashboards.csv)")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    if not args.rf_ids and not args.rf_file:
        print("오류: --rf-ids 또는 --rf-file 중 하나를 지정하세요.", file=sys.stderr)
        return 1

    try:
        rf_ids = parse_rf_ids(args.rf_ids, args.rf_file)
    except (OSError, ValueError) as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 1

    if not rf_ids:
        print("오류: 추출할 Rich Filter ID가 없습니다.", file=sys.stderr)
        return 1

    if pymysql is None:
        print("오류: pymysql 패키지가 필요합니다 (pip install pymysql).", file=sys.stderr)
        return 1

    base_dir = Path(__file__).resolve().parent
    env_path = load_env_file(base_dir, args.env_file)
    db_cfg = get_db_config()
    if not db_cfg["host"] or not db_cfg["user"] or not db_cfg["database"]:
        print(f"오류: DB 설정 누락 (env: {env_path})", file=sys.stderr)
        return 1

    conn = pymysql.connect(
        host=db_cfg["host"],
        port=db_cfg["port"],
        user=db_cfg["user"],
        password=db_cfg["password"],
        database=db_cfg["database"],
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        connect_timeout=15,
        read_timeout=120,
    )
    try:
        data = fetch_dashboards_by_rf(conn, rf_ids)
    finally:
        conn.close()

    print(f"[조회 완료] 입력 Rich Filter {len(rf_ids)}건 -> 대시보드 {len(data['dashboard_ids'])}개")
    print(f"  - Dashboard IDs : {','.join(str(x) for x in data['dashboard_ids']) or '(없음)'}")
    if data["unused_rf_ids"]:
        print(f"  - 미연결 RF IDs : {','.join(str(x) for x in data['unused_rf_ids'])}")
    if data["missing_rf_ids"]:
        print(f"  - DB 미존재 RF  : {','.join(str(x) for x in data['missing_rf_ids'])}")

    for d in data["dashboards"]:
        rf_desc = ", ".join(d["rich_filter_labels"])
        print(
            f"  * {d['dashboard_id']} | {d['dashboard_name']} "
            f"(owner={d['dashboard_owner']}, gadgets={d['gadget_count']}) <- RF: {rf_desc}"
        )

    if args.out:
        args.out.write_text(render_html(data), encoding="utf-8")
        print(f"[HTML 저장] {args.out}")
    if args.csv:
        write_csv(args.csv, data["mappings"])
        print(f"[CSV 저장] {args.csv}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
