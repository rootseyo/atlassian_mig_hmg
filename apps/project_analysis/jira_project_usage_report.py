"""Generate Jira Data Center project usage report (HTML with Confluence copy & optional CSV) from MySQL."""
from __future__ import annotations

import argparse
import csv
import html
import os
import sys
from datetime import datetime
from pathlib import Path

try:
    import pymysql
except ModuleNotFoundError:
    pymysql = None

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_PROJECTS_FILE = SCRIPT_DIR.parent.parent / "data" / "projects.txt"
DEFAULT_HTML_OUTPUT = SCRIPT_DIR / "jira_project_usage_report.html"

COLUMNS = [
    "project_name",
    "pkey",
    "프로젝트리더",
    "프로젝트리더_이메일",
    "issue_count",
    "total_attachment_size_mb",
    "total_attachment_size_gb",
    "Last Updated",
    "archive",
]


def load_env_file(base_dir: Path) -> Path | None:
    """Load the first existing env/.env file from current or parent directory."""
    candidates = ("env", ".env")
    for parent in (base_dir, base_dir.parent):
        for name in candidates:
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
    """Read Jira MySQL DB connection settings from environment variables."""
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


def load_project_keys(projects_path: Path) -> list[str]:
    """Read ordered unique project keys from projects.txt (ignoring blank lines and # comments)."""
    if not projects_path.is_file():
        raise FileNotFoundError(f"프로젝트 목록 파일을 찾을 수 없습니다: {projects_path}")

    seen: set[str] = set()
    keys: list[str] = []
    for raw in projects_path.read_text(encoding="utf-8-sig").splitlines():
        key = raw.strip()
        if not key or key.startswith("#"):
            continue
        if key not in seen:
            seen.add(key)
            keys.append(key)

    if not keys:
        raise ValueError(f"프로젝트 키가 비어 있습니다: {projects_path}")
    return keys


def build_usage_sql(project_keys: list[str]) -> str:
    """Build the read-only MySQL 8.0+ usage query for the given ordered project keys."""
    header_lines = [
        "-- Jira Data Center project usage report / MySQL 8.0+ (read-only)",
        f"-- {len(project_keys)} requested project keys (from projects.txt); output order matches the provided list.",
        "-- Requested 9 columns: project_name, pkey, project lead, lead email,",
        "-- issue_count, total_attachment_size_mb, total_attachment_size_gb, Last Updated, archive.",
        "-- Counts all stored jiraissue records (including archived issues).",
        "-- MB/GB are calculated as MiB/GiB (1024-base).",
        "-- Project-lead lookup handles project.lead stored as either user_key or username.",
        "-- Archive: propertyentry row with property_key='jira.archiving.projects' whose stored value",
        "--          is not 0/false (propertynumber/propertystring); restored projects count as false.",
        "-- Only existing project keys are returned; zero-issue projects are retained.",
        "-- No UPDATE / INSERT / DELETE / DDL operations.",
        "",
        "WITH requested_keys AS (",
    ]

    cte_lines: list[str] = []
    for idx, key in enumerate(project_keys, 1):
        escaped = key.replace("'", "''")
        if idx == 1:
            cte_lines.append(f"    SELECT 1 AS seq, '{escaped}' AS pkey")
        else:
            cte_lines.append(f"    SELECT {idx}, '{escaped}'")
        if idx < len(project_keys):
            cte_lines.append("    UNION ALL")

    body_sql = """),
selected_projects AS (
    SELECT rk.seq, p.id AS project_id, p.pname, p.pkey, p.`lead` AS lead_identifier
    FROM requested_keys rk
    INNER JOIN project p ON p.pkey = rk.pkey
),
issue_stats AS (
    SELECT ji.project AS project_id,
           COUNT(*) AS issue_count,
           MAX(ji.updated) AS last_updated
    FROM jiraissue ji
    INNER JOIN selected_projects sp ON sp.project_id = ji.project
    GROUP BY ji.project
),
attachment_stats AS (
    SELECT ji.project AS project_id,
           SUM(fa.filesize) AS attachment_bytes
    FROM selected_projects sp
    INNER JOIN jiraissue ji ON ji.project = sp.project_id
    INNER JOIN fileattachment fa ON fa.issueid = ji.id
    GROUP BY ji.project
),
lead_candidates AS (
    SELECT sp.project_id,
           cu.display_name,
           cu.email_address,
           ROW_NUMBER() OVER (
               PARTITION BY sp.project_id
               ORDER BY CASE WHEN cu.active = 1 THEN 0 ELSE 1 END,
                        CASE WHEN cd.active = 1 THEN 0 ELSE 1 END,
                        COALESCE(CAST(cd.directory_position AS UNSIGNED), 999999),
                        cu.id
           ) AS rn
    FROM selected_projects sp
    LEFT JOIN app_user au ON LOWER(au.user_key) = LOWER(sp.lead_identifier)
    LEFT JOIN cwd_user cu ON cu.lower_user_name =
         COALESCE(au.lower_user_name, LOWER(sp.lead_identifier))
    LEFT JOIN cwd_directory cd ON cd.id = cu.directory_id
)
SELECT
    sp.pname AS project_name,
    sp.pkey AS pkey,
    lc.display_name AS `프로젝트리더`,
    lc.email_address AS `프로젝트리더_이메일`,
    COALESCE(iss.issue_count, 0) AS issue_count,
    ROUND(COALESCE(att.attachment_bytes, 0) / 1048576, 2) AS total_attachment_size_mb,
    ROUND(COALESCE(att.attachment_bytes, 0) / 1073741824, 2) AS total_attachment_size_gb,
    iss.last_updated AS `Last Updated`,
    CASE WHEN EXISTS (
        SELECT 1 FROM propertyentry pe
        LEFT JOIN propertynumber pn ON pn.id = pe.id
        LEFT JOIN propertystring ps ON ps.id = pe.id
        WHERE pe.entity_id = sp.project_id
          AND pe.property_key = 'jira.archiving.projects'
          AND COALESCE(pn.propertyvalue, 1) <> 0
          AND COALESCE(LOWER(TRIM(ps.propertyvalue)), 'true') NOT IN ('false', '0', '')
    ) THEN 'true' ELSE 'false' END AS archive
FROM selected_projects sp
LEFT JOIN issue_stats iss ON iss.project_id = sp.project_id
LEFT JOIN attachment_stats att ON att.project_id = sp.project_id
LEFT JOIN lead_candidates lc ON lc.project_id = sp.project_id AND lc.rn = 1
ORDER BY sp.seq;"""

    return "\n".join(header_lines + cte_lines) + "\n" + body_sql + "\n"


def fetch_usage_from_mysql(sql: str, db_config: dict[str, str | int]) -> list[dict[str, str]]:
    """Execute the read-only usage query against Jira MySQL and normalize values."""
    if pymysql is None:
        raise RuntimeError("pymysql 패키지가 설치되어 있지 않습니다. `pip install pymysql` 후 다시 실행하세요.")

    missing = [k for k in ("host", "user", "password", "database") if not db_config.get(k)]
    if missing:
        raise ValueError(f"DB 환경변수가 누락되었습니다: {', '.join(missing)} (JIRA_DB_HOST/USER/PASSWORD/NAME)")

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
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            raw_rows = cur.fetchall()
    finally:
        conn.close()

    normalized: list[dict[str, str]] = []
    for row in raw_rows:
        item: dict[str, str] = {}
        for col in COLUMNS:
            val = row.get(col)
            if val is None:
                item[col] = ""
            elif isinstance(val, datetime):
                item[col] = val.strftime("%Y-%m-%dT%H:%M:%S")
            else:
                item[col] = str(val)
        normalized.append(item)
    return normalized


def load_rows_from_csv(csv_path: Path, project_keys: list[str] | None = None) -> list[dict[str, str]]:
    """Load usage rows from an existing CSV file, optionally filtering/ordering by project_keys."""
    if not csv_path.is_file():
        raise FileNotFoundError(f"CSV 파일을 찾을 수 없습니다: {csv_path}")

    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        rows = [{col: (r.get(col) or "").strip() for col in COLUMNS} for r in reader]

    if not project_keys:
        return rows

    by_key = {r["pkey"]: r for r in rows if r.get("pkey")}
    return [by_key[k] for k in project_keys if k in by_key]


def write_csv(rows: list[dict[str, str]], csv_out_path: Path) -> None:
    """Write normalized usage rows to a UTF-8 BOM CSV file."""
    with csv_out_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def _to_float(val: str) -> float:
    try:
        return float(val) if val else 0.0
    except ValueError:
        return 0.0


def _to_int(val: str) -> int:
    try:
        return int(float(val)) if val else 0
    except ValueError:
        return 0


def render_html_report(
    rows: list[dict[str, str]],
    requested_count: int,
    generated_at: str,
    source_label: str,
) -> str:
    """Render a standalone HTML report with Confluence-ready clipboard copy buttons."""
    total_issues = sum(_to_int(r["issue_count"]) for r in rows)
    total_gb = sum(_to_float(r["total_attachment_size_gb"]) for r in rows)
    archived_count = sum(1 for r in rows if r["archive"].lower() == "true")

    tr_html_parts: list[str] = []
    for idx, r in enumerate(rows, 1):
        email = r["프로젝트리더_이메일"]
        email_cell = (
            f'<a href="mailto:{html.escape(email)}">{html.escape(email)}</a>'
            if email
            else ""
        )
        archive_val = r["archive"].lower() or "false"
        archive_badge = (
            '<span class="badge badge-warn">true</span>'
            if archive_val == "true"
            else '<span class="badge badge-ok">false</span>'
        )
        tr_html_parts.append(
            f'<tr data-archive="{html.escape(archive_val)}">'
            f'<td class="num">{idx}</td>'
            f'<td>{html.escape(r["project_name"])}</td>'
            f'<td><code>{html.escape(r["pkey"])}</code></td>'
            f'<td>{html.escape(r["프로젝트리더"])}</td>'
            f'<td>{email_cell}</td>'
            f'<td class="num">{_to_int(r["issue_count"]):,}</td>'
            f'<td class="num">{_to_float(r["total_attachment_size_mb"]):,.2f}</td>'
            f'<td class="num">{_to_float(r["total_attachment_size_gb"]):,.2f}</td>'
            f'<td>{html.escape(r["Last Updated"])}</td>'
            f'<td data-raw-archive="{html.escape(archive_val)}">{archive_badge}</td>'
            f"</tr>"
        )

    tbody_rows = "\n".join(tr_html_parts)

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Jira Project Usage Report ({len(rows)}건)</title>
  <style>
    :root {{
      --bg: #f4f5f7;
      --card: #ffffff;
      --text: #172b4d;
      --muted: #5e6c84;
      --border: #dfe1e6;
      --primary: #0052cc;
      --primary-hover: #0747a6;
      --ok-bg: #e3fcef;
      --ok-fg: #006644;
      --warn-bg: #ffebe6;
      --warn-fg: #bf2600;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: 24px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Noto Sans KR", sans-serif;
      background: var(--bg);
      color: var(--text);
    }}
    .container {{ max-width: 1480px; margin: 0 auto; }}
    .header {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 16px;
      margin-bottom: 18px;
    }}
    .header h1 {{ margin: 0; font-size: 22px; }}
    .meta {{ color: var(--muted); font-size: 13px; margin-top: 4px; }}
    .actions {{ display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }}
    .btn {{
      border: 1px solid var(--border);
      background: var(--card);
      color: var(--text);
      padding: 9px 14px;
      border-radius: 6px;
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
      transition: background 0.15s ease;
    }}
    .btn:hover {{ background: #ebecf0; }}
    .btn-primary {{
      background: var(--primary);
      border-color: var(--primary);
      color: #ffffff;
    }}
    .btn-primary:hover {{ background: var(--primary-hover); }}
    .cards {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 12px;
      margin-bottom: 18px;
    }}
    .card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 14px 16px;
    }}
    .card-label {{ font-size: 12px; color: var(--muted); }}
    .card-value {{ font-size: 22px; font-weight: 700; margin-top: 4px; }}
    .toolbar {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      align-items: center;
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 12px 14px;
      margin-bottom: 14px;
    }}
    .toolbar input, .toolbar select {{
      padding: 7px 10px;
      border: 1px solid var(--border);
      border-radius: 5px;
      font-size: 13px;
    }}
    .toolbar input {{ flex: 1; min-width: 240px; }}
    .table-wrap {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 8px;
      overflow: auto;
      max-height: 72vh;
    }}
    table {{
      width: 100%;
      border-collapse: collapse;
      font-size: 13px;
    }}
    th, td {{
      padding: 9px 11px;
      border-bottom: 1px solid var(--border);
      text-align: left;
      white-space: nowrap;
    }}
    thead th {{
      position: sticky;
      top: 0;
      background: #f4f5f7;
      z-index: 1;
      font-weight: 700;
    }}
    tbody tr:hover {{ background: #f8f9fb; }}
    td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
    code {{
      background: #ebecf0;
      padding: 2px 5px;
      border-radius: 4px;
      font-size: 12px;
    }}
    .badge {{
      display: inline-block;
      padding: 2px 8px;
      border-radius: 10px;
      font-size: 11px;
      font-weight: 700;
    }}
    .badge-ok {{ background: var(--ok-bg); color: var(--ok-fg); }}
    .badge-warn {{ background: var(--warn-bg); color: var(--warn-fg); }}
    .toast {{
      position: fixed;
      right: 24px;
      bottom: 24px;
      background: #172b4d;
      color: #ffffff;
      padding: 11px 16px;
      border-radius: 8px;
      font-size: 13px;
      font-weight: 600;
      box-shadow: 0 6px 20px rgba(9, 30, 66, 0.25);
      opacity: 0;
      transform: translateY(10px);
      pointer-events: none;
      transition: all 0.2s ease;
      z-index: 999;
    }}
    .toast.show {{ opacity: 1; transform: translateY(0); }}
  </style>
</head>
<body>
  <div class="container">
    <div class="header">
      <div>
        <h1>Jira Project Usage Report</h1>
        <div class="meta">생성 시각: {html.escape(generated_at)} | 소스: {html.escape(source_label)}</div>
      </div>
      <div class="actions">
        <button type="button" class="btn btn-primary" onclick="copyForConfluence(false)">Confluence 표 복사 (현재 필터)</button>
        <button type="button" class="btn" onclick="copyForConfluence(true)">Confluence 표 복사 (전체)</button>
        <button type="button" class="btn" onclick="copyRawHtml()">HTML 소스 복사</button>
      </div>
    </div>

    <div class="cards">
      <div class="card"><div class="card-label">요청 프로젝트</div><div class="card-value">{requested_count:,}건</div></div>
      <div class="card"><div class="card-label">조회된 프로젝트</div><div class="card-value">{len(rows):,}건</div></div>
      <div class="card"><div class="card-label">총 이슈 수</div><div class="card-value">{total_issues:,}</div></div>
      <div class="card"><div class="card-label">총 첨부파일 용량</div><div class="card-value">{total_gb:,.2f} GB</div></div>
      <div class="card"><div class="card-label">아카이브 프로젝트</div><div class="card-value">{archived_count:,}건</div></div>
    </div>

    <div class="toolbar">
      <input id="searchInput" type="text" placeholder="프로젝트명, 키, 프로젝트리더, 이메일 검색..." oninput="applyFilters()" />
      <select id="archiveFilter" onchange="applyFilters()">
        <option value="all">Archive: 전체</option>
        <option value="false">Archive: false</option>
        <option value="true">Archive: true</option>
      </select>
      <span id="visibleCount" class="meta">표시: {len(rows):,} / {len(rows):,}건</span>
    </div>

    <div class="table-wrap">
      <table id="reportTable">
        <thead>
          <tr>
            <th class="num">#</th>
            <th>프로젝트명</th>
            <th>프로젝트키</th>
            <th>프로젝트리더</th>
            <th>프로젝트리더_이메일</th>
            <th class="num">issue_count</th>
            <th class="num">total_attachment_size_mb</th>
            <th class="num">total_attachment_size_gb</th>
            <th>Last Updated</th>
            <th>archive</th>
          </tr>
        </thead>
        <tbody>
{tbody_rows}
        </tbody>
      </table>
    </div>
  </div>

  <div id="toast" class="toast"></div>

  <script>
    function showToast(msg) {{
      const el = document.getElementById("toast");
      el.textContent = msg;
      el.classList.add("show");
      clearTimeout(window.__toastTimer);
      window.__toastTimer = setTimeout(() => el.classList.remove("show"), 2800);
    }}

    function applyFilters() {{
      const q = document.getElementById("searchInput").value.trim().toLowerCase();
      const arch = document.getElementById("archiveFilter").value;
      const rows = document.querySelectorAll("#reportTable tbody tr");
      let visible = 0;
      rows.forEach((tr) => {{
        const text = tr.textContent.toLowerCase();
        const rowArch = tr.getAttribute("data-archive") || "false";
        const matchText = !q || text.includes(q);
        const matchArch = arch === "all" || rowArch === arch;
        const show = matchText && matchArch;
        tr.style.display = show ? "" : "none";
        if (show) visible += 1;
      }});
      document.getElementById("visibleCount").textContent = `표시: ${{visible.toLocaleString()}} / ${{rows.length.toLocaleString()}}건`;
    }}

    function buildConfluenceTableHtml(includeHidden) {{
      const headers = [
        "#", "프로젝트명", "프로젝트키", "프로젝트리더", "프로젝트리더_이메일",
        "issue_count", "total_attachment_size_mb", "total_attachment_size_gb",
        "Last Updated", "archive"
      ];
      const thHtml = headers.map((h) => `<th><strong>${{h}}</strong></th>`).join("");
      const rows = Array.from(document.querySelectorAll("#reportTable tbody tr"))
        .filter((tr) => includeHidden || tr.style.display !== "none");

      const bodyHtml = rows.map((tr, idx) => {{
        const tds = Array.from(tr.querySelectorAll("td"));
        const cells = tds.map((td, colIdx) => {{
          if (colIdx === 0) return `<td>${{idx + 1}}</td>`;
          if (colIdx === 4) {{
            const a = td.querySelector("a");
            return a ? `<td><a href="${{a.getAttribute("href")}}">${{a.textContent}}</a></td>` : "<td></td>";
          }}
          if (colIdx === 9) {{
            return `<td>${{td.getAttribute("data-raw-archive") || td.textContent.trim()}}</td>`;
          }}
          return `<td>${{td.textContent.trim()}}</td>`;
        }}).join("");
        return `<tr>${{cells}}</tr>`;
      }}).join("");

      return `<table><thead><tr>${{thHtml}}</tr></thead><tbody>${{bodyHtml}}</tbody></table>`;
    }}

    function buildPlainText(includeHidden) {{
      const rows = Array.from(document.querySelectorAll("#reportTable tbody tr"))
        .filter((tr) => includeHidden || tr.style.display !== "none");
      const header = ["#", "프로젝트명", "프로젝트키", "프로젝트리더", "프로젝트리더_이메일", "issue_count", "total_attachment_size_mb", "total_attachment_size_gb", "Last Updated", "archive"].join("\\t");
      const lines = rows.map((tr, idx) => {{
        const tds = Array.from(tr.querySelectorAll("td"));
        return tds.map((td, i) => (i === 0 ? String(idx + 1) : td.textContent.trim())).join("\\t");
      }});
      return [header, ...lines].join("\\n");
    }}

    async function writeRichClipboard(htmlStr, plainStr) {{
      if (navigator.clipboard && window.ClipboardItem) {{
        try {{
          const item = new ClipboardItem({{
            "text/html": new Blob([htmlStr], {{ type: "text/html" }}),
            "text/plain": new Blob([plainStr], {{ type: "text/plain" }}),
          }});
          await navigator.clipboard.write([item]);
          return true;
        }} catch (_) {{}}
      }}
      const container = document.createElement("div");
      container.contentEditable = "true";
      container.style.position = "fixed";
      container.style.left = "-9999px";
      container.innerHTML = htmlStr;
      document.body.appendChild(container);
      const range = document.createRange();
      range.selectNodeContents(container);
      const sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
      let ok = false;
      try {{ ok = document.execCommand("copy"); }} catch (_) {{ ok = false; }}
      sel.removeAllRanges();
      document.body.removeChild(container);
      return ok;
    }}

    async function copyForConfluence(includeHidden) {{
      const htmlStr = buildConfluenceTableHtml(includeHidden);
      const plainStr = buildPlainText(includeHidden);
      const count = includeHidden
        ? document.querySelectorAll("#reportTable tbody tr").length
        : document.querySelectorAll("#reportTable tbody tr:not([style*='display: none'])").length;
      const ok = await writeRichClipboard(htmlStr, plainStr);
      if (ok) {{
        showToast(`Confluence 표 복사 완료 (${{count}}건) — Confluence 편집기에서 붙여넣기 하세요.`);
      }} else {{
        showToast("클립보드 복사에 실패했습니다. 브라우저 권한을 확인하세요.");
      }}
    }}

    async function copyRawHtml() {{
      const htmlStr = buildConfluenceTableHtml(false);
      try {{
        await navigator.clipboard.writeText(htmlStr);
        showToast("HTML 테이블 소스를 클립보드에 복사했습니다.");
      }} catch (_) {{
        showToast("HTML 소스 복사에 실패했습니다.");
      }}
    }}
  </script>
</body>
</html>
"""


def main() -> int:
    parser = argparse.ArgumentParser(
        description="projects.txt 기준으로 Jira MySQL 사용량을 조회하고 Confluence 복사용 HTML 리포트를 생성합니다."
    )
    parser.add_argument(
        "--projects",
        type=Path,
        default=DEFAULT_PROJECTS_FILE,
        help="대상 프로젝트 키 목록 파일 (기본: projects.txt)",
    )
    parser.add_argument(
        "--dump-sql",
        type=Path,
        default=None,
        help="생성된 SQL 쿼리를 별도 파일로 저장할 경로 (선택, 기본값은 파일 생성 안 함)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_HTML_OUTPUT,
        help="출력 HTML 리포트 경로 (기본: jira_project_usage_report.html)",
    )
    parser.add_argument(
        "--csv-out",
        type=Path,
        default=None,
        help="조회 결과를 CSV로도 저장할 경로 (선택)",
    )
    parser.add_argument(
        "--from-csv",
        type=Path,
        default=None,
        help="MySQL 접속 대신 기존 CSV 파일을 읽어 HTML 리포트를 생성합니다.",
    )
    args = parser.parse_args()

    project_keys = load_project_keys(args.projects)
    sql = build_usage_sql(project_keys)

    if args.dump_sql is not None:
        args.dump_sql.write_text(sql, encoding="utf-8")
        print(f"SQL 저장 완료: {args.dump_sql} ({len(project_keys)}개 프로젝트)")

    if args.from_csv is not None:
        rows = load_rows_from_csv(args.from_csv, project_keys)
        source_label = f"CSV ({args.from_csv.name})"
    else:
        env_path = load_env_file(SCRIPT_DIR)
        if env_path:
            print(f"환경설정 로드: {env_path}")
        db_config = get_db_config_from_env()
        rows = fetch_usage_from_mysql(sql, db_config)
        source_label = f"MySQL ({db_config['host']}/{db_config['database']})"

    if args.csv_out is not None:
        write_csv(rows, args.csv_out)
        print(f"CSV 저장 완료: {args.csv_out} ({len(rows)}행)")

    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    html_content = render_html_report(rows, len(project_keys), generated_at, source_label)
    args.output.write_text(html_content, encoding="utf-8")
    print(f"HTML 리포트 생성 완료: {args.output} ({len(rows)}행)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
