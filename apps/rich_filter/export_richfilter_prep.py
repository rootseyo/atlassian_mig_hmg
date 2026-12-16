#!/usr/bin/env python3
"""CWTRACK, UPDATECARE 등 대상 프로젝트의 Rich Filter / Dashboard / Filter ID 추출 및
마이그레이션 준비용 report.html 생성 스크립트.

사용법:
  python3 export_richfilter_prep.py
  python3 export_richfilter_prep.py --projects CWTRACK,UPDATECARE --out rich_filter_report.html
"""

from __future__ import annotations

import argparse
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
        try:
            from dotenv import load_dotenv
            load_dotenv(dotenv_path=env_path, override=False)
            return env_path
        except ModuleNotFoundError:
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


class RichFilterPrepExtractor:
    def __init__(self, conn: Any, project_keys: list[str]):
        self.conn = conn
        self.project_keys = project_keys

    def _fetchall(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
        cleaned: list[dict[str, Any]] = []
        for r in rows:
            item = {}
            for k, v in r.items():
                if isinstance(v, (dt.datetime, dt.date)):
                    item[k] = v.isoformat()
                elif hasattr(v, "__float__") and not isinstance(v, (int, float, bool)):
                    item[k] = float(v)
                else:
                    item[k] = v
            cleaned.append(item)
        return cleaned

    def _resolve_table(self, name: str) -> str | None:
        rows = self._fetchall(
            """
            SELECT TABLE_NAME FROM information_schema.TABLES
            WHERE TABLE_SCHEMA = DATABASE() AND LOWER(TABLE_NAME) = LOWER(%s)
            LIMIT 1
            """,
            (name,),
        )
        return rows[0]["TABLE_NAME"] if rows else None

    def _find_tables_like(self, pattern: str) -> list[str]:
        rows = self._fetchall(
            """
            SELECT TABLE_NAME FROM information_schema.TABLES
            WHERE TABLE_SCHEMA = DATABASE() AND LOWER(TABLE_NAME) LIKE LOWER(%s)
            ORDER BY TABLE_NAME
            """,
            (pattern,),
        )
        return [r["TABLE_NAME"] for r in rows]

    def _get_columns(self, table_name: str) -> list[str]:
        rows = self._fetchall(
            """
            SELECT COLUMN_NAME FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE() AND LOWER(TABLE_NAME) = LOWER(%s)
            """,
            (table_name,),
        )
        return [r["COLUMN_NAME"] for r in rows]

    def _match_jql_projects(self, jql: str | None) -> list[str]:
        if not jql:
            return []
        matched: list[str] = []
        for pk in self.project_keys:
            k_pat = re.escape(pk)
            if re.search(rf'(?i)\bproject\s*=\s*"?{k_pat}"?(?:\s|$|\))', jql) or re.search(
                rf'(?i)\bproject\s+in\s*\([^)]*\b{k_pat}\b[^)]*\)', jql
            ):
                matched.append(pk)
        return matched

    def extract(self) -> dict[str, Any]:
        keys_regex = "|".join(re.escape(k) for k in self.project_keys)
        pat_eq = rf"project[[:space:]]*=[[:space:]]*\"?({keys_regex})\"?([[:space:]]|$|\))"
        pat_in = rf"project[[:space:]]+in[[:space:]]*\([^)]*({keys_regex})[^)]*\)"

        # 1. 참조 Jira 필터
        jira_filters = self._fetchall(
            """
            SELECT
                sr.id AS filter_id,
                sr.filtername AS filter_name,
                sr.authorname AS owner,
                sr.reqcontent AS jql
            FROM searchrequest sr
            WHERE sr.reqcontent REGEXP %s OR sr.reqcontent REGEXP %s
            ORDER BY sr.id
            """,
            (pat_eq, pat_in),
        )
        filter_ids = [int(f["filter_id"]) for f in jira_filters]
        filter_projects_map: dict[int, set[str]] = {}
        for f in jira_filters:
            fid = int(f["filter_id"])
            m_projs = self._match_jql_projects(f.get("jql"))
            f["matched_projects"] = m_projs
            filter_projects_map[fid] = set(m_projs)

        # 2. Rich Filter (대시보드 연결 여부와 무관하게 기반 필터로 모두 추출)
        rf_table = self._resolve_table("AO_24D977_QRFRFE0")
        rich_filters_all: list[dict[str, Any]] = []
        if rf_table:
            rich_filters_all = self._fetchall(
                f"""
                SELECT
                    rf.ID AS rich_filter_id,
                    rf.NAME AS rich_filter_name,
                    jf.id AS jira_filter_id,
                    jf.filtername AS jira_filter_name,
                    jf.authorname AS jira_filter_owner,
                    jf.reqcontent AS jira_filter_jql
                FROM `{rf_table}` rf
                INNER JOIN searchrequest jf ON rf.JIRA_FILTER_ID = jf.id
                WHERE jf.reqcontent REGEXP %s OR jf.reqcontent REGEXP %s
                ORDER BY rf.ID
                """,
                (pat_eq, pat_in),
            )

        # 3. Rich Filter 서브쿼리(Working Query / Quick Filter / Smart Filter 등 AO_24D977_*) 내 프로젝트 키 매칭
        wq_matches: list[dict[str, Any]] = []
        ao_rf_tables = self._find_tables_like("AO_24D977_%")
        for tbl in ao_rf_tables:
            if tbl.lower() == (rf_table or "").lower():
                continue
            cols = self._get_columns(tbl)
            cols_lower = {c.lower(): c for c in cols}
            rf_fk = next((cols_lower[c] for c in ("rich_filter_id", "rf_id", "parent_id") if c in cols_lower), None)
            jql_cols = [c for c in cols if any(k in c.lower() for k in ("jql", "query", "clause", "condition"))]
            if not jql_cols:
                continue
            name_col = next((cols_lower[c] for c in ("name", "label", "title") if c in cols_lower), None)
            conds = []
            params: list[Any] = []
            for jc in jql_cols:
                for pk in self.project_keys:
                    conds.append(f"`{jc}` LIKE %s")
                    params.append(f"%{pk}%")
            if not conds:
                continue
            sel_rf = f"`{rf_fk}` AS rich_filter_id" if rf_fk else "NULL AS rich_filter_id"
            sel_name = f"`{name_col}` AS item_name" if name_col else "NULL AS item_name"
            sel_jql = f"`{jql_cols[0]}` AS jql_expr"
            rows = self._fetchall(
                f"SELECT {sel_rf}, {sel_name}, {sel_jql} FROM `{tbl}` WHERE {' OR '.join(conds)} LIMIT 200",
                tuple(params),
            )
            for r in rows:
                r["source_table"] = tbl
                wq_matches.append(r)

        # 전체 Rich Filter ID 통합 (기반 필터 매칭 + Working Query 매칭)
        rf_ids_from_base = {int(r["rich_filter_id"]) for r in rich_filters_all if r.get("rich_filter_id") is not None}
        rf_ids_from_wq = {int(r["rich_filter_id"]) for r in wq_matches if r.get("rich_filter_id") is not None}
        all_rf_ids = sorted(rf_ids_from_base | rf_ids_from_wq)

        # 4. Rich Filter가 올라간 대시보드 매핑 (userprefkey = 'rf')
        rf_dashboards: list[dict[str, Any]] = []
        if all_rf_ids:
            rph = ", ".join(["%s"] * len(all_rf_ids))
            rf_dashboards = self._fetchall(
                f"""
                SELECT DISTINCT
                    d.id AS dashboard_id,
                    d.pagename AS dashboard_name,
                    d.username AS dashboard_owner,
                    CAST(p.userprefvalue AS SIGNED) AS rich_filter_id
                FROM portalpage d
                JOIN portletconfiguration g ON d.id = g.portalpage
                JOIN gadgetuserpreference p ON g.id = p.portletconfiguration
                WHERE p.userprefkey = 'rf'
                  AND CAST(p.userprefvalue AS SIGNED) IN ({rph})
                ORDER BY d.id, rich_filter_id
                """,
                tuple(all_rf_ids),
            )

        # Rich Filter 테이블에 대시보드 연결 여부 표시
        dash_by_rf: dict[int, list[str]] = {}
        for d in rf_dashboards:
            rfid = int(d["rich_filter_id"])
            dash_by_rf.setdefault(rfid, []).append(f"{int(d['dashboard_id'])} ({d['dashboard_name']})")
        for r in rich_filters_all:
            rfid = int(r["rich_filter_id"])
            r["dashboards"] = dash_by_rf.get(rfid, [])
            r["matched_projects"] = self._match_jql_projects(r.get("jira_filter_jql"))

        rf_projects_map: dict[int, set[str]] = {
            int(r["rich_filter_id"]): set(r["matched_projects"]) for r in rich_filters_all
        }
        for w in wq_matches:
            rfid = w.get("rich_filter_id")
            if rfid is not None:
                rf_projects_map.setdefault(int(rfid), set()).update(
                    self._match_jql_projects(w.get("jql_expr"))
                )

        # 5. 전체 참조 대시보드 (Rich Filter + 일반 가젯 포함)
        ph = ", ".join(["%s"] * len(self.project_keys))
        proj_rows = self._fetchall(f"SELECT id, pkey FROM project WHERE pkey IN ({ph})", tuple(self.project_keys))
        pref_val_to_projects: dict[str, set[str]] = {}
        for r in proj_rows:
            pref_val_to_projects.setdefault(f"project-{int(r['id'])}", set()).add(r["pkey"])
        for fid in filter_ids:
            f_projs = filter_projects_map.get(fid, set())
            pref_val_to_projects.setdefault(str(fid), set()).update(f_projs)
            pref_val_to_projects.setdefault(f"filter-{fid}", set()).update(f_projs)
        pref_vals = set(pref_val_to_projects.keys())

        all_dashboards_map: dict[int, dict[str, Any]] = {}
        for d in rf_dashboards:
            did = int(d["dashboard_id"])
            rfid = int(d["rich_filter_id"])
            projs = set(rf_projects_map.get(rfid, set()))
            if did not in all_dashboards_map:
                all_dashboards_map[did] = {
                    "dashboard_id": did,
                    "dashboard_name": d["dashboard_name"],
                    "dashboard_owner": d["dashboard_owner"],
                    "has_rich_filter": True,
                    "_projects": projs,
                }
            else:
                all_dashboards_map[did]["_projects"].update(projs)

        if pref_vals:
            plist = sorted(pref_vals)
            vph = ", ".join(["%s"] * len(plist))
            other_dashes = self._fetchall(
                f"""
                SELECT DISTINCT
                    pp.id AS dashboard_id,
                    pp.pagename AS dashboard_name,
                    pp.username AS dashboard_owner,
                    gup.userprefvalue AS pref_value
                FROM portalpage pp
                JOIN portletconfiguration pc ON pc.portalpage = pp.id
                JOIN gadgetuserpreference gup ON gup.portletconfiguration = pc.id
                WHERE gup.userprefvalue IN ({vph})
                ORDER BY pp.id
                """,
                tuple(plist),
            )
            for d in other_dashes:
                did = int(d["dashboard_id"])
                projs = set(pref_val_to_projects.get(str(d.get("pref_value") or ""), set()))
                if did not in all_dashboards_map:
                    all_dashboards_map[did] = {
                        "dashboard_id": did,
                        "dashboard_name": d["dashboard_name"],
                        "dashboard_owner": d["dashboard_owner"],
                        "has_rich_filter": False,
                        "_projects": projs,
                    }
                else:
                    all_dashboards_map[did]["_projects"].update(projs)

        for d in all_dashboards_map.values():
            d["matched_projects"] = sorted(d.pop("_projects", set()))

        # 6. Permission / Notification Scheme 요약
        schemes = self._fetchall(
            f"""
            SELECT
                p.pkey AS project_key,
                ps.ID AS perm_scheme_id,
                ps.NAME AS perm_scheme_name,
                ns.ID AS notif_scheme_id,
                ns.NAME AS notif_scheme_name
            FROM project p
            LEFT JOIN nodeassociation nap
              ON nap.SOURCE_NODE_ID = p.ID AND nap.SOURCE_NODE_ENTITY = 'Project' AND nap.SINK_NODE_ENTITY = 'PermissionScheme'
            LEFT JOIN permissionscheme ps ON ps.ID = nap.SINK_NODE_ID
            LEFT JOIN nodeassociation nan
              ON nan.SOURCE_NODE_ID = p.ID AND nan.SOURCE_NODE_ENTITY = 'Project' AND nan.SINK_NODE_ENTITY = 'NotificationScheme'
            LEFT JOIN notificationscheme ns ON ns.ID = nan.SINK_NODE_ID
            WHERE p.pkey IN ({ph})
            ORDER BY p.pkey
            """,
            tuple(self.project_keys),
        )

        rf_dashboard_ids = sorted({int(d["dashboard_id"]) for d in rf_dashboards})
        all_dashboard_ids = sorted(all_dashboards_map.keys())
        all_dashboards_list = [all_dashboards_map[k] for k in all_dashboard_ids]

        # 프로젝트별 구분 요약
        by_project: dict[str, dict[str, Any]] = {}
        for pk in self.project_keys:
            p_rfs = [r for r in rich_filters_all if pk in r.get("matched_projects", [])]
            p_dashes = [d for d in all_dashboards_list if pk in d.get("matched_projects", [])]
            p_filters = [f for f in jira_filters if pk in f.get("matched_projects", [])]
            by_project[pk] = {
                "rich_filter_ids": sorted({int(r["rich_filter_id"]) for r in p_rfs}),
                "rf_dashboard_ids": sorted({int(d["dashboard_id"]) for d in p_dashes if d["has_rich_filter"]}),
                "all_dashboard_ids": sorted({int(d["dashboard_id"]) for d in p_dashes}),
                "jira_filter_ids": sorted({int(f["filter_id"]) for f in p_filters}),
                "dashboards": p_dashes,
                "filters": p_filters,
            }

        return {
            "project_keys": self.project_keys,
            "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "rich_filter_ids": all_rf_ids,
            "rf_dashboard_ids": rf_dashboard_ids,
            "all_dashboard_ids": all_dashboard_ids,
            "jira_filter_ids": filter_ids,
            "rich_filters": rich_filters_all,
            "rf_dashboards": rf_dashboards,
            "working_query_matches": wq_matches,
            "all_dashboards": all_dashboards_list,
            "jira_filters": jira_filters,
            "schemes": schemes,
            "by_project": by_project,
        }


def _esc(val: Any) -> str:
    return html.escape("" if val is None else str(val), quote=True)


def render_html(data: dict[str, Any]) -> str:
    rf_ids_csv = ",".join(str(x) for x in data["rich_filter_ids"])
    rf_dash_csv = ",".join(str(x) for x in data["rf_dashboard_ids"])
    all_dash_csv = ",".join(str(x) for x in data["all_dashboard_ids"])
    filter_ids_csv = ",".join(str(x) for x in data["jira_filter_ids"])

    def copy_box(title: str, subtitle: str, value: str, box_id: str) -> str:
        display = _esc(value) if value else "(없음)"
        return f"""
        <div class="copy-card">
          <div class="copy-header">
            <div>
              <strong>{_esc(title)}</strong>
              <span class="sub">{_esc(subtitle)}</span>
            </div>
            <button type="button" class="btn" onclick="copyText('{box_id}', this)">복사</button>
          </div>
          <textarea id="{box_id}" readonly rows="2">{display}</textarea>
        </div>
        """

    rf_rows_html = "\n".join(
        f"<tr>"
        f"<td class='num'>{int(r['rich_filter_id'])}</td>"
        f"<td><strong>{_esc(', '.join(r.get('matched_projects', [])) or '-')}</strong></td>"
        f"<td>{_esc(r['rich_filter_name'])}</td>"
        f"<td class='num'>{int(r['jira_filter_id'])}</td>"
        f"<td>{_esc(r['jira_filter_name'])}</td>"
        f"<td>{_esc(r['jira_filter_owner'])}</td>"
        f"<td>{'<br/>'.join(_esc(d) for d in r.get('dashboards', [])) or '<span class=\"muted\">대시보드 미연결</span>'}</td>"
        f"<td class='mono'>{_esc(r['jira_filter_jql'])}</td>"
        f"</tr>"
        for r in data["rich_filters"]
    ) or "<tr><td colspan='8' class='muted'>조회된 Rich Filter 없음</td></tr>"

    dash_rows_html = "\n".join(
        f"<tr>"
        f"<td class='num'>{int(d['dashboard_id'])}</td>"
        f"<td><strong>{_esc(', '.join(d.get('matched_projects', [])) or '-')}</strong></td>"
        f"<td>{_esc(d['dashboard_name'])}</td>"
        f"<td>{_esc(d['dashboard_owner'])}</td>"
        f"<td>{'O' if d['has_rich_filter'] else '-'}</td>"
        f"</tr>"
        for d in data["all_dashboards"]
    ) or "<tr><td colspan='5' class='muted'>조회된 대시보드 없음</td></tr>"

    wq_rows_html = "\n".join(
        f"<tr>"
        f"<td>{_esc(w.get('source_table'))}</td>"
        f"<td class='num'>{_esc(w.get('rich_filter_id') or '-')}</td>"
        f"<td>{_esc(w.get('item_name') or '-')}</td>"
        f"<td class='mono'>{_esc(w.get('jql_expr'))}</td>"
        f"</tr>"
        for w in data["working_query_matches"]
    ) or "<tr><td colspan='4' class='muted'>Working Query 추가 매칭 없음</td></tr>"

    filter_rows_html = "\n".join(
        f"<tr>"
        f"<td class='num'>{int(f['filter_id'])}</td>"
        f"<td><strong>{_esc(', '.join(f.get('matched_projects', [])) or '-')}</strong></td>"
        f"<td>{_esc(f['filter_name'])}</td>"
        f"<td>{_esc(f['owner'])}</td>"
        f"<td class='mono'>{_esc(f['jql'])}</td>"
        f"</tr>"
        for f in data["jira_filters"]
    ) or "<tr><td colspan='5' class='muted'>조회된 Jira 필터 없음</td></tr>"

    per_project_cards: list[str] = []
    for idx, pk in enumerate(data["project_keys"]):
        pdata = data.get("by_project", {}).get(pk, {})
        p_dash_csv = ",".join(str(x) for x in pdata.get("all_dashboard_ids", []))
        p_filter_csv = ",".join(str(x) for x in pdata.get("jira_filter_ids", []))
        per_project_cards.append(
            copy_box(
                f"[{pk}] 참조 Dashboard IDs",
                f"총 {len(pdata.get('all_dashboard_ids', []))}개 · manage_share_permissions.py 입력용",
                p_dash_csv,
                f"box_proj_dash_{idx}",
            )
        )
        per_project_cards.append(
            copy_box(
                f"[{pk}] 참조 Jira Filter IDs",
                f"총 {len(pdata.get('jira_filter_ids', []))}개 · manage_share_permissions.py 입력용",
                p_filter_csv,
                f"box_proj_filter_{idx}",
            )
        )
    per_project_cards_html = "\n".join(per_project_cards)

    scheme_rows_html = "\n".join(
        f"<tr>"
        f"<td><strong>{_esc(s['project_key'])}</strong></td>"
        f"<td class='num'>{int(s['perm_scheme_id']) if s.get('perm_scheme_id') else '-'}</td>"
        f"<td>{_esc(s.get('perm_scheme_name') or '-')}</td>"
        f"<td class='num'>{int(s['notif_scheme_id']) if s.get('notif_scheme_id') else '-'}</td>"
        f"<td>{_esc(s.get('notif_scheme_name') or '-')}</td>"
        f"</tr>"
        for s in data["schemes"]
    )

    projects_label = ", ".join(data["project_keys"])
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Migration Prep Report - {_esc(projects_label)}</title>
<style>
  :root {{ --bg:#f6f8fa; --card:#fff; --line:#d0d7de; --text:#1f2328; --muted:#656d76; --accent:#0969da; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:24px; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); line-height:1.45; }}
  .wrap {{ max-width:1360px; margin:0 auto; }}
  h1 {{ margin:0 0 6px; font-size:22px; }}
  h2 {{ margin:28px 0 10px; font-size:16px; border-bottom:1px solid var(--line); padding-bottom:6px; }}
  .meta {{ color:var(--muted); font-size:13px; margin-bottom:18px; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(320px, 1fr)); gap:12px; }}
  .copy-card {{ background:var(--card); border:1px solid var(--line); border-radius:8px; padding:12px; }}
  .copy-header {{ display:flex; justify-content:space-between; align-items:flex-start; gap:8px; margin-bottom:8px; font-size:13px; }}
  .copy-header .sub {{ display:block; color:var(--muted); font-size:12px; font-weight:normal; margin-top:2px; }}
  textarea {{ width:100%; font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:13px; padding:8px; border:1px solid var(--line); border-radius:6px; background:#f8fafc; resize:vertical; }}
  .btn {{ background:var(--accent); color:#fff; border:none; border-radius:6px; padding:6px 12px; font-size:12px; cursor:pointer; white-space:nowrap; }}
  .btn:hover {{ opacity:0.9; }}
  .btn.copied {{ background:#1a7f37; }}
  table {{ width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--line); font-size:13px; }}
  th, td {{ border:1px solid var(--line); padding:8px 10px; text-align:left; vertical-align:top; }}
  th {{ background:#f1f5f9; font-weight:600; white-space:nowrap; }}
  td.num {{ text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap; }}
  td.mono {{ font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:12px; word-break:break-word; max-width:480px; }}
  .muted {{ color:var(--muted); }}
</style>
</head>
<body>
<div class="wrap">
  <h1>Migration 준비 작업용 ID 추출 리포트 ({_esc(projects_label)})</h1>
  <div class="meta">생성 시각: {_esc(data['generated_at'])} · Rich Filter {len(data['rich_filter_ids'])}건 · RF 대시보드 {len(data['rf_dashboard_ids'])}개 · 전체 대시보드 {len(data['all_dashboard_ids'])}개 · Jira 필터 {len(data['jira_filter_ids'])}건</div>

  <h2>1. JCMA / Rich Filter 설정 복붙용 ID</h2>
  <div class="grid">
    {copy_box("Rich Filter IDs (Migrate only the rich filters below)", f"총 {len(data['rich_filter_ids'])}개 · Jira DC → Manage Apps → Rich Filters → Cloud Migration (JCMA)", rf_ids_csv, "box_rf_ids")}
    {copy_box("Rich Filter Dashboard IDs (Migrate only the dashboards below)", f"총 {len(data['rf_dashboard_ids'])}개 · Rich Filter 가젯 포함 대시보드", rf_dash_csv, "box_rf_dash")}
    {copy_box("전체 참조 Dashboard IDs (Rich Filter + 일반 가젯)", f"총 {len(data['all_dashboard_ids'])}개 · 권한 부여(12-1.1.4) 대상 참고", all_dash_csv, "box_all_dash")}
    {copy_box("참조 Jira Filter IDs", f"총 {len(data['jira_filter_ids'])}개 · JQL에서 대상 프로젝트 직접 참조", filter_ids_csv, "box_filter_ids")}
  </div>

  <h2>1-1. 프로젝트별 대시보드 / 필터 ID (1:N 권한 작업용)</h2>
  <div class="grid">
    {per_project_cards_html}
  </div>

  <h2>2. 프로젝트 Permission / Notification Scheme</h2>
  <table>
    <thead><tr><th>프로젝트</th><th>Permission Scheme ID</th><th>Permission Scheme</th><th>Notification Scheme ID</th><th>Notification Scheme</th></tr></thead>
    <tbody>{scheme_rows_html}</tbody>
  </table>

  <h2>3. Rich Filter 상세 목록 ({len(data['rich_filters'])}건)</h2>
  <table>
    <thead><tr><th>RF ID</th><th>대상 프로젝트</th><th>Rich Filter 이름</th><th>Jira Filter ID</th><th>Jira Filter 이름</th><th>필터 소유자</th><th>연결된 대시보드</th><th>JQL</th></tr></thead>
    <tbody>{rf_rows_html}</tbody>
  </table>

  <h2>4. 참조 대시보드 목록 ({len(data['all_dashboards'])}개)</h2>
  <table>
    <thead><tr><th>Dashboard ID</th><th>대상 프로젝트</th><th>대시보드 이름</th><th>소유자</th><th>Rich Filter 포함</th></tr></thead>
    <tbody>{dash_rows_html}</tbody>
  </table>

  <h2>5. Rich Filter Working Query / 서브쿼리 추가 매칭 ({len(data['working_query_matches'])}건)</h2>
  <table>
    <thead><tr><th>테이블</th><th>RF ID</th><th>항목명</th><th>JQL / 조건</th></tr></thead>
    <tbody>{wq_rows_html}</tbody>
  </table>

  <h2>6. 참조 Jira 필터 상세 목록 ({len(data['jira_filters'])}건)</h2>
  <table>
    <thead><tr><th>Filter ID</th><th>대상 프로젝트</th><th>필터 이름</th><th>소유자</th><th>JQL</th></tr></thead>
    <tbody>{filter_rows_html}</tbody>
  </table>
</div>
<script>
function copyText(id, btn) {{
  const el = document.getElementById(id);
  const val = el.value;
  if (navigator.clipboard && navigator.clipboard.writeText) {{
    navigator.clipboard.writeText(val).then(() => markCopied(btn));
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
    p = argparse.ArgumentParser(description="Rich Filter / Dashboard / Filter ID 추출 및 rich_filter_report.html 생성")
    p.add_argument("--projects", default="CWTRACK,UPDATECARE", help="대상 프로젝트 키 (콤마 구분)")
    p.add_argument("--env-file", default=None, help="env 파일 경로 (기본: ./env, ./.env, ../env)")
    p.add_argument("--out", default="rich_filter_report.html", help="출력 HTML 파일 경로 (기본값: rich_filter_report.html)")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    project_keys = [k.strip().upper() for k in args.projects.split(",") if k.strip()]
    if not project_keys:
        print("오류: --projects 에 프로젝트 키를 입력하세요.", file=sys.stderr)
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
        extractor = RichFilterPrepExtractor(conn, project_keys)
        data = extractor.extract()
    finally:
        conn.close()

    out_path = Path(args.out)
    out_path.write_text(render_html(data), encoding="utf-8")

    print(f"[완료] {out_path} 생성 완료")
    print(f"  - Rich Filter IDs : {','.join(str(x) for x in data['rich_filter_ids'])}")
    print(f"  - RF Dashboard IDs: {','.join(str(x) for x in data['rf_dashboard_ids'])}")
    print(f"  - All Dashboard   : {','.join(str(x) for x in data['all_dashboard_ids'])}")
    print(f"  - Jira Filter IDs : {','.join(str(x) for x in data['jira_filter_ids'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
