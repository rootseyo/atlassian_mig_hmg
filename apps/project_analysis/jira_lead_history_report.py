"""Generate a Confluence-ready HTML report of Jira Project Lead change history from MySQL Audit Logs."""
from __future__ import annotations

import argparse
import csv
import html
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

try:
    import pymysql
except ModuleNotFoundError:
    pymysql = None

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_PROJECTS_FILE = SCRIPT_DIR.parent.parent / "data" / "projects.txt"
DEFAULT_HTML_OUTPUT = SCRIPT_DIR / "jira_lead_history_report.html"


def log_step(msg: str) -> None:
    """Print timestamped progress message immediately."""
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def load_env_file(base_dir: Path) -> Path | None:
    """Load the first existing env/.env file from current or parent directory."""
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
    """Read ordered unique project keys from projects.txt."""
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
    return keys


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
    """Return {UPPER_COL_NAME: actual_col_name} for the given table."""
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


def _chunked(seq: list[str], size: int = 500):
    for i in range(0, len(seq), size):
        yield seq[i : i + size]


def _build_user_lookup(cur, target_identifiers: set[str]) -> dict[str, tuple[str, str]]:
    """Resolve only referenced user_key/lower_user_name identifiers via indexed IN lookups."""
    cleaned = sorted({s.strip() for s in target_identifiers if s and s.strip()})
    if not cleaned:
        return {}

    key_to_lower: dict[str, str] = {}
    lower_names: set[str] = {s.lower() for s in cleaned}

    for chunk in _chunked(cleaned):
        placeholders = ", ".join(["%s"] * len(chunk))
        lower_chunk = [s.lower() for s in chunk]
        cur.execute(
            f"""
            SELECT user_key, lower_user_name
            FROM app_user
            WHERE user_key IN ({placeholders})
               OR lower_user_name IN ({placeholders})
            """,
            chunk + lower_chunk,
        )
        for row in cur.fetchall():
            uk = (row.get("user_key") or "").strip()
            lun = (row.get("lower_user_name") or "").strip().lower()
            if uk and lun:
                key_to_lower[uk.lower()] = lun
            if lun:
                lower_names.add(lun)

    best_by_lower: dict[str, tuple[tuple[int, int, int, int], str, str]] = {}
    for chunk in _chunked(sorted(lower_names)):
        placeholders = ", ".join(["%s"] * len(chunk))
        cur.execute(
            f"""
            SELECT u.id,
                   u.lower_user_name,
                   u.display_name,
                   u.email_address,
                   u.active AS user_active,
                   cd.active AS dir_active,
                   cd.directory_position
            FROM cwd_user u
            LEFT JOIN cwd_directory cd ON cd.id = u.directory_id
            WHERE u.lower_user_name IN ({placeholders})
            """,
            chunk,
        )
        for row in cur.fetchall():
            lun = (row.get("lower_user_name") or "").strip().lower()
            if not lun:
                continue
            u_act = 0 if str(row.get("user_active")) == "1" else 1
            d_act = 0 if str(row.get("dir_active")) == "1" else 1
            try:
                d_pos = int(row["directory_position"]) if row.get("directory_position") is not None else 999999
            except (ValueError, TypeError):
                d_pos = 999999
            uid = int(row.get("id") or 0)
            rank = (u_act, d_act, d_pos, uid)
            disp = (row.get("display_name") or "").strip() or lun
            email = (row.get("email_address") or "").strip()
            if lun not in best_by_lower or rank < best_by_lower[lun][0]:
                best_by_lower[lun] = (rank, disp, email)

    lookup: dict[str, tuple[str, str]] = {}
    for lun, (_, disp, email) in best_by_lower.items():
        lookup[lun] = (disp, email)
    for uk_lower, lun in key_to_lower.items():
        if lun in best_by_lower:
            _, disp, email = best_by_lower[lun]
            lookup[uk_lower] = (disp, email)
    return lookup


def _format_user(identifier: str, user_lookup: dict[str, tuple[str, str]]) -> str:
    ident = (identifier or "").strip()
    if not ident:
        return ""
    hit = user_lookup.get(ident.lower())
    if not hit:
        return ident
    disp, email = hit
    if email:
        return f"{disp} ({email})"
    return disp


def _extract_lead_delta_from_json(change_values_raw: str) -> tuple[str, str, str, str, str]:
    """Parse CHANGE_VALUES JSON and return (old_lead, new_lead, summary, found_key, found_name)."""
    if not change_values_raw:
        return "", "", "", "", ""
    try:
        parsed = json.loads(change_values_raw)
    except Exception:
        return "", "", change_values_raw, "", ""

    if not isinstance(parsed, list):
        return "", "", str(parsed), "", ""

    old_lead = ""
    new_lead = ""
    found_key = ""
    found_name = ""
    parts: list[str] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or item.get("fieldName") or item.get("name") or "").strip()
        frm = str(item.get("from") or item.get("oldValue") or item.get("deltaFrom") or "").strip()
        to = str(item.get("to") or item.get("newValue") or item.get("deltaTo") or "").strip()
        parts.append(f"{key}: {frm} -> {to}")
        kl = key.lower()
        if "lead" in kl:
            old_lead = frm
            new_lead = to
        elif kl in ("key", "project key", "projectkey") and not found_key:
            found_key = (to or frm).upper()
        elif kl in ("name", "project name", "projectname") and not found_name:
            found_name = to or frm
    return old_lead, new_lead, " | ".join(parts), found_key, found_name


def fetch_lead_history_from_mysql(
    db_config: dict[str, str | int],
    project_keys: list[str] | None = None,
) -> tuple[list[dict[str, str]], dict[str, str]]:
    """Query Jira Audit Log tables in MySQL and return (events, meta_info)."""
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

    events: list[dict[str, str]] = []
    meta: dict[str, str] = {
        "audit_table": "없음",
        "retention_min": "-",
        "retention_max": "-",
        "total_audit_rows": "0",
    }

    try:
        with conn.cursor() as cur:
            db_name = str(db_config["database"])
            t_step = time.monotonic()
            log_step("[1/4] project 테이블 조회 중...")
            cur.execute("SELECT id, pkey, pname FROM project")
            proj_by_id: dict[str, tuple[str, str]] = {}
            proj_by_name: dict[str, tuple[str, str]] = {}
            proj_by_key: dict[str, tuple[str, str]] = {}
            for p in cur.fetchall():
                pid = str(p["id"])
                pkey = (p.get("pkey") or "").strip()
                pname = (p.get("pname") or "").strip()
                proj_by_id[pid] = (pkey, pname)
                if pname:
                    proj_by_name[pname.lower()] = (pkey, pname)
                if pkey:
                    proj_by_key[pkey.upper()] = (pkey, pname)
            log_step(f"[1/4] project 조회 완료: {len(proj_by_id):,}개 ({time.monotonic() - t_step:.2f}초)")

            key_filter = set(project_keys) if project_keys else None

            if _table_exists(cur, db_name, "AO_C77861_AUDIT_ENTITY"):
                meta["audit_table"] = "AO_C77861_AUDIT_ENTITY (Jira DC 8.8+)"
                cols = _get_table_columns(cur, db_name, "AO_C77861_AUDIT_ENTITY")
                log_step(f"[2/4] AO_C77861_AUDIT_ENTITY 컬럼: {', '.join(sorted(cols.values()))}")
                ts_col = _pick_col(cols, "ENTITY_TIMESTAMP", "TIMESTAMP", "CREATED")
                author_col = _pick_col(cols, "AUTHOR_KEY", "USER_KEY", "AUTHOR_ID", "USER_ID", "AUTHOR_NAME")
                cat_col = _pick_col(cols, "CATEGORY", "AREA", "ACTION_CATEGORY")
                action_col = _pick_col(cols, "ACTION", "ACTION_T_KEY", "METHOD")
                res_id_col = _pick_col(cols, "PRIMARY_RESOURCE_ID", "RESOURCE_ID", "OBJECT_ID")
                res_name_col = _pick_col(cols, "PRIMARY_RESOURCE_NAME", "RESOURCE_NAME", "OBJECT_NAME")
                search_col = _pick_col(cols, "SEARCH_KEY", "SEARCH_STRING")
                change_col = _pick_col(cols, "CHANGE_VALUES", "CHANGED_VALUES", "ATTRIBUTES", "EXTRA_ATTRIBUTES")
                resources_col = _pick_col(cols, "RESOURCES", "RESOURCES_JSON", "AFFECTED_OBJECTS")

                t_step = time.monotonic()
                log_step("[2/4] AO_C77861_AUDIT_ENTITY 건수 및 보존 범위 조회 중...")
                if ts_col:
                    cur.execute(
                        f"""
                        SELECT COUNT(*) AS cnt,
                               FROM_UNIXTIME(MIN(`{ts_col}`) / 1000) AS min_ts,
                               FROM_UNIXTIME(MAX(`{ts_col}`) / 1000) AS max_ts
                        FROM AO_C77861_AUDIT_ENTITY
                        """
                    )
                else:
                    cur.execute("SELECT COUNT(*) AS cnt FROM AO_C77861_AUDIT_ENTITY")
                stat = cur.fetchone() or {}
                meta["total_audit_rows"] = str(stat.get("cnt") or 0)
                meta["retention_min"] = str(stat.get("min_ts") or "-")
                meta["retention_max"] = str(stat.get("max_ts") or "-")
                log_step(
                    f"[2/4] 감사 로그 전체 {int(meta['total_audit_rows']):,}건 "
                    f"({meta['retention_min']} ~ {meta['retention_max']}, {time.monotonic() - t_step:.2f}초)"
                )

                t_step = time.monotonic()
                log_step("[3/4] Project Lead 변경 이력 쿼리 실행 중...")
                select_parts = [
                    f"FROM_UNIXTIME(`{ts_col}` / 1000) AS changed_at" if ts_col else "NULL AS changed_at",
                    f"`{author_col}` AS author_ident" if author_col else "'' AS author_ident",
                    f"`{cat_col}` AS category_val" if cat_col else "'' AS category_val",
                    f"`{action_col}` AS action_val" if action_col else "'' AS action_val",
                    f"`{res_id_col}` AS res_id" if res_id_col else "'' AS res_id",
                    f"`{res_name_col}` AS res_name" if res_name_col else "'' AS res_name",
                    f"`{search_col}` AS search_key" if search_col else "'' AS search_key",
                    f"`{change_col}` AS change_values" if change_col else "'' AS change_values",
                    f"`{resources_col}` AS resources_json" if resources_col else "'' AS resources_json",
                ]
                where_clauses = []
                proj_conds = []
                if cat_col:
                    proj_conds.append(f"LOWER(COALESCE(`{cat_col}`, '')) IN ('projects', 'project')")
                if action_col:
                    proj_conds.append(f"LOWER(COALESCE(`{action_col}`, '')) LIKE '%project%'")
                if proj_conds:
                    where_clauses.append("(" + " OR ".join(proj_conds) + ")")
                if change_col:
                    where_clauses.append(f"LOWER(COALESCE(`{change_col}`, '')) LIKE '%lead%'")
                where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
                order_sql = f"ORDER BY `{ts_col}` DESC" if ts_col else ""

                cur.execute(
                    f"SELECT {', '.join(select_parts)} FROM AO_C77861_AUDIT_ENTITY {where_sql} {order_sql}"
                )
                raw_audit_rows = cur.fetchall()
                log_step(f"[3/4] 감사 로그 후보 {len(raw_audit_rows):,}건 수신 완료 ({time.monotonic() - t_step:.2f}초), 파싱 중...")
                unmatched_count = 0
                unmatched_sample = None
                for row in raw_audit_rows:
                    action_str = str(row.get("action_val") or "")
                    cat_str = str(row.get("category_val") or "")
                    if "component" in action_str.lower() or "component" in cat_str.lower():
                        continue

                    old_raw, new_raw, summary, cv_key, cv_name = _extract_lead_delta_from_json(row.get("change_values") or "")
                    if not old_raw and not new_raw:
                        continue

                    pid = str(row.get("res_id") or "").strip()
                    pname_raw = (row.get("res_name") or "").strip() or cv_name
                    pkey = ""
                    pname = pname_raw

                    if cv_key and cv_key in proj_by_key:
                        pkey, pname = proj_by_key[cv_key]
                    elif pid in proj_by_id:
                        pkey, pname = proj_by_id[pid]
                    elif pname_raw.lower() in proj_by_name:
                        pkey, pname = proj_by_name[pname_raw.lower()]

                    if not pkey and row.get("resources_json"):
                        try:
                            res_list = json.loads(row["resources_json"])
                            if isinstance(res_list, list):
                                for item in res_list:
                                    if not isinstance(item, dict):
                                        continue
                                    r_id = str(item.get("id") or "").strip()
                                    r_name = str(item.get("name") or "").strip()
                                    r_key = str(item.get("key") or "").strip().upper()
                                    if r_key in proj_by_key:
                                        pkey, pname = proj_by_key[r_key]
                                        break
                                    if r_id in proj_by_id:
                                        pkey, pname = proj_by_id[r_id]
                                        break
                                    if r_name.lower() in proj_by_name:
                                        pkey, pname = proj_by_name[r_name.lower()]
                                        break
                        except Exception:
                            pass

                    if not pkey and row.get("search_key"):
                        for token in re.split(r"[\s,|/()]+", str(row["search_key"])):
                            tok = token.strip().upper()
                            if tok in proj_by_key:
                                pkey, pname = proj_by_key[tok]
                                break

                    if not pkey and pname_raw:
                        for token in re.split(r"[\s,|/()]+", pname_raw):
                            tok = token.strip().upper()
                            if tok in proj_by_key:
                                pkey, pname = proj_by_key[tok]
                                break

                    if not pkey:
                        unmatched_count += 1
                        if unmatched_sample is None:
                            unmatched_sample = (
                                f"action={action_str!r}, res_id={pid!r}, res_name={pname_raw!r}, "
                                f"search_key={str(row.get('search_key') or '')[:80]!r}"
                            )

                    if key_filter is not None and pkey not in key_filter:
                        continue

                    changed_at = row.get("changed_at")
                    changed_str = changed_at.strftime("%Y-%m-%d %H:%M:%S") if isinstance(changed_at, datetime) else str(changed_at or "")
                    events.append(
                        {
                            "changed_at": changed_str,
                            "project_name": pname,
                            "pkey": pkey,
                            "old_lead": old_raw,
                            "new_lead": new_raw,
                            "author": str(row.get("author_ident") or "").strip(),
                            "action": action_str,
                            "detail": summary,
                        }
                    )
                if unmatched_count > 0:
                    log_step(f"[3/4] 참고: 프로젝트 키 미매칭 행 {unmatched_count:,}건 (샘플: {unmatched_sample})")

            elif _table_exists(cur, db_name, "audit_log"):
                meta["audit_table"] = "audit_log + audit_changed_value (Legacy)"
                t_step = time.monotonic()
                log_step("[2/4] audit_log 건수 및 보존 범위 조회 중...")
                cur.execute(
                    """
                    SELECT COUNT(*) AS cnt, MIN(created) AS min_ts, MAX(created) AS max_ts
                    FROM audit_log
                    """
                )
                stat = cur.fetchone() or {}
                meta["total_audit_rows"] = str(stat.get("cnt") or 0)
                meta["retention_min"] = str(stat.get("min_ts") or "-")
                meta["retention_max"] = str(stat.get("max_ts") or "-")
                log_step(
                    f"[2/4] 감사 로그 전체 {int(meta['total_audit_rows']):,}건 "
                    f"({meta['retention_min']} ~ {meta['retention_max']}, {time.monotonic() - t_step:.2f}초)"
                )

                t_step = time.monotonic()
                log_step("[3/4] 구버전 audit_log Lead 변경 이력 쿼리 실행 중...")
                cur.execute(
                    """
                    SELECT al.created AS changed_at,
                           al.author_key,
                           al.summary AS action,
                           al.object_id,
                           al.object_name,
                           acv.name AS field_name,
                           acv.delta_from,
                           acv.delta_to
                    FROM audit_log al
                    INNER JOIN audit_changed_value acv ON acv.log_id = al.id
                    WHERE LOWER(COALESCE(al.category, '')) = 'projects'
                      AND LOWER(COALESCE(acv.name, '')) LIKE '%lead%'
                    ORDER BY al.created DESC
                    """
                )
                raw_audit_rows = cur.fetchall()
                log_step(f"[3/4] 감사 로그 후보 {len(raw_audit_rows):,}건 수신 완료 ({time.monotonic() - t_step:.2f}초), 파싱 중...")
                for row in raw_audit_rows:
                    oid = str(row.get("object_id") or "").strip()
                    oname = (row.get("object_name") or "").strip()
                    pkey, pname = proj_by_id.get(oid) or proj_by_name.get(oname.lower()) or ("", oname)
                    if key_filter is not None and pkey and pkey not in key_filter:
                        continue

                    changed_at = row.get("changed_at")
                    changed_str = changed_at.strftime("%Y-%m-%d %H:%M:%S") if isinstance(changed_at, datetime) else str(changed_at or "")
                    old_raw = str(row.get("delta_from") or "")
                    new_raw = str(row.get("delta_to") or "")
                    events.append(
                        {
                            "changed_at": changed_str,
                            "project_name": pname,
                            "pkey": pkey,
                            "old_lead": old_raw,
                            "new_lead": new_raw,
                            "author": (row.get("author_key") or "").strip(),
                            "action": str(row.get("action") or ""),
                            "detail": f"{row.get('field_name')}: {old_raw} -> {new_raw}",
                        }
                    )
            else:
                log_step("[2/4] 감사 로그 테이블(AO_C77861_AUDIT_ENTITY / audit_log)을 찾지 못했습니다.")

            t_step = time.monotonic()
            user_ids = {
                ev[field]
                for ev in events
                for field in ("old_lead", "new_lead", "author")
                if ev.get(field)
            }
            log_step(f"[4/4] 등장한 사용자 {len(user_ids):,}명 매핑 조회 중...")
            user_lookup = _build_user_lookup(cur, user_ids)
            for ev in events:
                ev["old_lead"] = _format_user(ev["old_lead"], user_lookup)
                ev["new_lead"] = _format_user(ev["new_lead"], user_lookup)
                ev["author"] = _format_user(ev["author"], user_lookup)
            log_step(f"[4/4] 사용자 매핑 완료 ({time.monotonic() - t_step:.2f}초)")
    finally:
        conn.close()
        log_step("MySQL 연결 종료")

    return events, meta


def write_csv(events: list[dict[str, str]], csv_path: Path) -> None:
    fields = ["changed_at", "project_name", "pkey", "old_lead", "new_lead", "author", "action", "detail"]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(events)


def render_html_report(
    events: list[dict[str, str]],
    meta: dict[str, str],
    generated_at: str,
    filter_desc: str,
) -> str:
    """Render a standalone HTML report with Confluence clipboard copy buttons."""
    unique_projects = len({e["pkey"] for e in events if e.get("pkey")})

    rows_html: list[str] = []
    for idx, ev in enumerate(events, 1):
        rows_html.append(
            "<tr>"
            f'<td class="num">{idx}</td>'
            f'<td>{html.escape(ev["changed_at"])}</td>'
            f'<td>{html.escape(ev["project_name"])}</td>'
            f'<td><code>{html.escape(ev["pkey"])}</code></td>'
            f'<td>{html.escape(ev["old_lead"])}</td>'
            f'<td><strong>{html.escape(ev["new_lead"])}</strong></td>'
            f'<td>{html.escape(ev["author"])}</td>'
            f'<td>{html.escape(ev["action"])}</td>'
            f'<td>{html.escape(ev.get("detail", ""))}</td>'
            "</tr>"
        )

    if not rows_html:
        rows_html.append(
            '<tr><td colspan="9" style="text-align:center; padding: 28px; color: #5e6c84;">'
            "조회된 Project Lead 변경 이력이 없습니다. (Audit Log 보관 기간 또는 Coverage 설정 확인 필요)"
            "</td></tr>"
        )

    tbody = "\n".join(rows_html)

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Jira Project Lead 변경 이력 리포트 ({len(events)}건)</title>
  <style>
    :root {{
      --bg: #f4f5f7;
      --card: #ffffff;
      --text: #172b4d;
      --muted: #5e6c84;
      --border: #dfe1e6;
      --primary: #0052cc;
      --primary-hover: #0747a6;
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
    .actions {{ display: flex; flex-wrap: wrap; gap: 10px; }}
    .btn {{
      border: 1px solid var(--border);
      background: var(--card);
      color: var(--text);
      padding: 9px 14px;
      border-radius: 6px;
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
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
      grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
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
    .card-value {{ font-size: 18px; font-weight: 700; margin-top: 4px; word-break: break-all; }}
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
    .toolbar input {{
      flex: 1;
      min-width: 240px;
      padding: 7px 10px;
      border: 1px solid var(--border);
      border-radius: 5px;
      font-size: 13px;
    }}
    .table-wrap {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 8px;
      overflow: auto;
      max-height: 72vh;
    }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    th, td {{
      padding: 9px 11px;
      border-bottom: 1px solid var(--border);
      text-align: left;
      white-space: nowrap;
    }}
    thead th {{ position: sticky; top: 0; background: #f4f5f7; z-index: 1; font-weight: 700; }}
    tbody tr:hover {{ background: #f8f9fb; }}
    td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
    code {{ background: #ebecf0; padding: 2px 5px; border-radius: 4px; font-size: 12px; }}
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
        <h1>Jira Project Lead 변경 이력 리포트</h1>
        <div class="meta">생성 시각: {html.escape(generated_at)} | 대상 범위: {html.escape(filter_desc)}</div>
      </div>
      <div class="actions">
        <button type="button" class="btn btn-primary" onclick="copyForConfluence(false)">Confluence 표 복사 (현재 필터)</button>
        <button type="button" class="btn" onclick="copyForConfluence(true)">Confluence 표 복사 (전체)</button>
      </div>
    </div>

    <div class="cards">
      <div class="card"><div class="card-label">Lead 변경 이력</div><div class="card-value">{len(events):,}건</div></div>
      <div class="card"><div class="card-label">변경된 프로젝트 수</div><div class="card-value">{unique_projects:,}개</div></div>
      <div class="card"><div class="card-label">감사 로그 테이블</div><div class="card-value">{html.escape(meta["audit_table"])}</div></div>
      <div class="card"><div class="card-label">로그 보존 범위</div><div class="card-value" style="font-size:13px;">{html.escape(meta["retention_min"])}<br/>~ {html.escape(meta["retention_max"])}</div></div>
    </div>

    <div class="toolbar">
      <input id="searchInput" type="text" placeholder="프로젝트키, 프로젝트명, 변경 전/후 Lead, 변경자 검색..." oninput="applyFilter()" />
      <span id="visibleCount" class="meta">표시: {len(events):,}건</span>
    </div>

    <div class="table-wrap">
      <table id="historyTable">
        <thead>
          <tr>
            <th class="num">#</th>
            <th>변경일시</th>
            <th>프로젝트명</th>
            <th>프로젝트키</th>
            <th>변경 전 Lead</th>
            <th>변경 후 Lead</th>
            <th>변경자</th>
            <th>Action</th>
            <th>상세(Detail)</th>
          </tr>
        </thead>
        <tbody>
{tbody}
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

    function applyFilter() {{
      const q = document.getElementById("searchInput").value.trim().toLowerCase();
      const rows = document.querySelectorAll("#historyTable tbody tr");
      let visible = 0;
      rows.forEach((tr) => {{
        const show = !q || tr.textContent.toLowerCase().includes(q);
        tr.style.display = show ? "" : "none";
        if (show) visible += 1;
      }});
      document.getElementById("visibleCount").textContent = `표시: ${{visible.toLocaleString()}}건`;
    }}

    function buildConfluenceTableHtml(includeHidden) {{
      const headers = ["#", "변경일시", "프로젝트명", "프로젝트키", "변경 전 Lead", "변경 후 Lead", "변경자", "Action", "상세(Detail)"];
      const thHtml = headers.map((h) => `<th><strong>${{h}}</strong></th>`).join("");
      const rows = Array.from(document.querySelectorAll("#historyTable tbody tr"))
        .filter((tr) => includeHidden || tr.style.display !== "none");

      const bodyHtml = rows.map((tr, idx) => {{
        const tds = Array.from(tr.querySelectorAll("td"));
        if (tds.length < 9) return "";
        const cells = tds.map((td, i) => `<td>${{i === 0 ? idx + 1 : td.textContent.trim()}}</td>`).join("");
        return `<tr>${{cells}}</tr>`;
      }}).join("");

      return `<table><thead><tr>${{thHtml}}</tr></thead><tbody>${{bodyHtml}}</tbody></table>`;
    }}

    async function copyForConfluence(includeHidden) {{
      const htmlStr = buildConfluenceTableHtml(includeHidden);
      if (navigator.clipboard && window.ClipboardItem) {{
        try {{
          await navigator.clipboard.write([
            new ClipboardItem({{
              "text/html": new Blob([htmlStr], {{ type: "text/html" }}),
              "text/plain": new Blob([htmlStr], {{ type: "text/plain" }}),
            }}),
          ]);
          showToast("Confluence 표 복사 완료 — Confluence 편집기에서 붙여넣기 하세요.");
          return;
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
      showToast(ok ? "Confluence 표 복사 완료!" : "클립보드 복사에 실패했습니다.");
    }}
  </script>
</body>
</html>
"""


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Jira DC MySQL Audit Log에서 Project Lead 변경 이력을 조회해 HTML 리포트로 생성합니다."
    )
    parser.add_argument(
        "--projects",
        type=Path,
        default=DEFAULT_PROJECTS_FILE,
        help="대상 프로젝트 키 목록 파일 (기본: projects.txt)",
    )
    parser.add_argument(
        "--all-projects",
        action="store_true",
        help="projects.txt 필터 없이 전체 프로젝트의 Lead 변경 이력을 조회합니다.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_HTML_OUTPUT,
        help="출력 HTML 리포트 경로 (기본: jira_lead_history_report.html)",
    )
    parser.add_argument(
        "--csv-out",
        type=Path,
        default=None,
        help="변경 이력을 CSV로도 저장할 경로 (선택)",
    )
    args = parser.parse_args()

    total_t0 = time.monotonic()
    project_keys: list[str] | None = None
    filter_desc = "전체 프로젝트"
    if not args.all_projects:
        project_keys = load_project_keys(args.projects)
        filter_desc = f"{args.projects.name} ({len(project_keys)}개 프로젝트)"
    log_step(f"조회 범위: {filter_desc}")

    env_path = load_env_file(SCRIPT_DIR)
    if env_path:
        log_step(f"환경설정 로드: {env_path}")
    db_config = get_db_config_from_env()

    events, meta = fetch_lead_history_from_mysql(db_config, project_keys)
    log_step(f"최종 필터링된 Lead 변경 이력: {len(events):,}건")

    if args.csv_out is not None:
        write_csv(events, args.csv_out)
        log_step(f"CSV 저장 완료: {args.csv_out}")

    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    html_content = render_html_report(events, meta, generated_at, filter_desc)
    args.output.write_text(html_content, encoding="utf-8")
    log_step(f"HTML 리포트 생성 완료: {args.output} (총 소요시간: {time.monotonic() - total_t0:.2f}초)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
