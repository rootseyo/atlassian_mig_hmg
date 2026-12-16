#!/usr/bin/env python3
"""Jira DC 프로젝트(예: CWTRACK, UPDATECARE) Cloud 이관 사전 조사 스크립트.

DB(MySQL, PyMySQL) 조회와 Jira DC REST API 조회를 조합하여 대상 프로젝트의:
  1. 기본 정보 (이슈 수, 활성/아카이브, 첨부파일 수/용량, 최종 수정일)
  2. Permission Scheme 상세 및 동일 스킴 공유 프로젝트 (Read-Only 프리징/원복용)
  3. Notification Scheme 상세 및 User/Group Custom Field 알림 점검 (JCMA 누락/migrated 대비)
  4. Workflow Scheme / Field Layout (JEditor Renderer 포함)
  5. 사용 중인 앱(애드온) 분석 및 JCMA 지원 여부 매핑
     - 앱별 커스텀 필드 실사용 현황 (Table Grid, CustomFields++, JEditor, ScriptRunner, Zephyr, RTM 등)
     - JEditor HTML/첨부 데이터 건수 (description, environment, comment, customfield)
     - Rich Filter / Custom Charts / 기타 가젯 대시보드 & 참조 필터
     - Jira Automation 룰 목록
     - Jira Component Watcher (REST)
     - Exalate Trigger (REST)
     - BigGantt Box (REST, 가능 시)
     - 설치된 주요 앱 버전 현황 (REST, 가능 시)

참고:
  - DB 연결 방식은 ./jeditor/step2_query_runner.py 및 ./jeditor/common_utils.py 기준
    (env / .env / ../env 의 JIRA_DB_HOST, JIRA_DB_PORT, JIRA_DB_USER, JIRA_DB_PASSWORD, JIRA_DB_NAME)
  - REST API 연결은 env 파일의 JIRA_DC_OPS_* (또는 --env stg 시 JIRA_DC_STG_*) 사용

사용 예시:
  python3 analyze_dc_projects.py
  python3 analyze_dc_projects.py --projects CWTRACK,UPDATECARE --env ops
  python3 analyze_dc_projects.py --projects CWTRACK,UPDATECARE --skip-rest
  python3 analyze_dc_projects.py --projects CWTRACK,UPDATECARE --skip-db
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import warnings
from collections import defaultdict
from pathlib import Path
from typing import Any

warnings.filterwarnings("ignore")

try:
    import urllib3
    urllib3.disable_warnings()
except Exception:
    pass

try:
    import pymysql
    import pymysql.cursors
except ImportError:
    pymysql = None

try:
    import requests
    from requests.auth import HTTPBasicAuth
except ImportError:
    requests = None
    HTTPBasicAuth = None


# ---------------------------------------------------------------------------
# 앱별 JCMA 지원 기준 (Confluence AC2 12-1.1.1 분석 기준)
# ---------------------------------------------------------------------------
APP_JCMA_MATRIX: dict[str, dict[str, str]] = {
    "ScriptRunner": {
        "jcma": "미지원 (X)",
        "action": "Cloud 수동 이관/전환 개발 (Behaviours, Workflow, Listener, JQL 필터)",
        "keywords": "scriptrunner,onresolve,adaptavist",
    },
    "Structure": {
        "jcma": "전체 O / Phase X",
        "action": "1차 이관 시 Not needed in Cloud → 2차 App Only 또는 REST API 이관 + 권한 부여",
        "keywords": "structure,almworks",
    },
    "Table Grid Next Generation": {
        "jcma": "후작업/수동 (?)",
        "action": "JCMA 자동 이관 제한 → 별도 수동 이관 절차 및 벤더 가이드 확인",
        "keywords": "tablegrid,idalko,tgng,tge",
    },
    "Rich Filter": {
        "jcma": "지원 (O)",
        "action": "DC 2.1.0+, Phase 시 마지막 플랜에서 1회 활성화 권장",
        "keywords": "rich-filters,qotilabs",
    },
    "Custom Charts": {
        "jcma": "조건부 (7.8.5+)",
        "action": "JCMA 실패 시 수동 이관 (대시보드 소유자 임시 변경/원복 확인)",
        "keywords": "custom-chart,oldstreet",
    },
    "BigGantt": {
        "jcma": "전체 O / Phase X",
        "action": "Open 상태 Box만 DC 추출 → Cloud Box 생성 스크립트 이관",
        "keywords": "biggantt,bigpicture,softwareplant",
    },
    "JEditor": {
        "jcma": "미지원 (X)",
        "action": "DB 추출 → ADF 변환 및 첨부파일 동시 이관 스크립트(jeditor/) 실행",
        "keywords": "jeditor,bobronix",
    },
    "CustomFields++": {
        "jcma": "미지원 (X)",
        "action": "이관 전 Jira 기본 커스텀 필드로 대체 및 ScriptRunner 값 복사",
        "keywords": "customfieldspp,starware,cfpp",
    },
    "Jira Component Watcher": {
        "jcma": "미지원 (X)",
        "action": "DC REST 조회 → Cloud REST API 생성 스크립트(component_watcher/) 이관",
        "keywords": "componentwatcher,globo",
    },
    "Exalate": {
        "jcma": "미지원 (X)",
        "action": "Trigger JQL 확인 후 Cloud용 Connection 수동 재구성",
        "keywords": "exalate,issuehub",
    },
    "Zephyr": {
        "jcma": "지원 (O)",
        "action": "JCMA 이관 후 Cloud에서 Clear Cache / Clear Permission Cache 및 재색인",
        "keywords": "zephyr,thed,smartbear",
    },
    "RTM": {
        "jcma": "지원 (O)",
        "action": "11.6.1+, 이관 전 Pass/Failed Result Step 설정 필수",
        "keywords": "rtm,deviniti,hexygen",
    },
    "easeRequirements": {
        "jcma": "지원 (O, 사전조치)",
        "action": "Cloud에 Folder 이슈타입 사전 지정 및 필수값 임시 제거 후 이관 → 원복",
        "keywords": "easerequirements,easesolutions,r4j",
    },
    "Jira Automation": {
        "jcma": "부분/수동 확인",
        "action": "프로젝트/전역 룰 목록 확인 후 Cloud 이관 및 실패/누락 룰 수동 보완",
        "keywords": "codebarrel,automation",
    },
}


# ---------------------------------------------------------------------------
# 환경변수 로드 (./jeditor/common_utils.py 방식 준용)
# ---------------------------------------------------------------------------
def load_env_file(base_dir: Path, custom_env: str | None = None) -> Path | None:
    """env / .env 파일을 찾아 os.environ에 로드합니다."""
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
        except ImportError:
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
    """jeditor/common_utils.py 의 get_db_config_from_env 와 동일한 키 사용."""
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


def get_dc_rest_config(env_name: str) -> dict[str, Any]:
    prefix = "JIRA_DC_STG" if env_name.lower() == "stg" else "JIRA_DC_OPS"
    url = _clean_env(f"{prefix}_URL").rstrip("/")
    token = _clean_env(f"{prefix}_TOKEN") or _clean_env(f"{prefix}_API_TOKEN")
    username = _clean_env(f"{prefix}_USERNAME") or _clean_env(f"{prefix}_USER")
    password = _clean_env(f"{prefix}_PASSWORD")
    biggantt_token = _clean_env(f"{prefix}_BIGGANTT_API_TOKEN")
    verify_ssl = _clean_env("JIRA_SSL_VERIFY", "true").lower() not in ("false", "0", "no")
    return {
        "env": env_name.lower(),
        "url": url,
        "token": token,
        "username": username,
        "password": password,
        "biggantt_token": biggantt_token,
        "verify_ssl": verify_ssl,
    }


# ---------------------------------------------------------------------------
# DB 조회기 (MySQL / PyMySQL)
# ---------------------------------------------------------------------------
class JiraDBAnalyzer:
    def __init__(self, db_cfg: dict[str, Any], project_keys: list[str]):
        self.db_cfg = db_cfg
        self.project_keys = project_keys
        self.conn = None

    def connect(self) -> tuple[bool, str]:
        if pymysql is None:
            return False, "pymysql 패키지가 설치되어 있지 않습니다 (pip install pymysql)."
        if not self.db_cfg.get("host") or not self.db_cfg.get("user") or not self.db_cfg.get("database"):
            return False, "env 파일에 JIRA_DB_HOST / JIRA_DB_USER / JIRA_DB_NAME 설정이 누락되었습니다."
        try:
            self.conn = pymysql.connect(
                host=self.db_cfg["host"],
                port=self.db_cfg["port"],
                user=self.db_cfg["user"],
                password=self.db_cfg["password"],
                database=self.db_cfg["database"],
                charset="utf8mb4",
                cursorclass=pymysql.cursors.DictCursor,
                connect_timeout=15,
                read_timeout=120,
            )
            return True, f"{self.db_cfg['host']}:{self.db_cfg['port']}/{self.db_cfg['database']}"
        except Exception as exc:
            return False, f"DB 접속 실패: {exc}"

    def close(self) -> None:
        if self.conn:
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = None

    def _fetchall(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
        # JSON 직렬화 안전 변환 (Decimal, datetime 등)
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

    def _resolve_table_name(self, table_name: str) -> str | None:
        rows = self._fetchall(
            """
            SELECT TABLE_NAME
            FROM information_schema.TABLES
            WHERE TABLE_SCHEMA = DATABASE() AND LOWER(TABLE_NAME) = LOWER(%s)
            LIMIT 1
            """,
            (table_name,),
        )
        return rows[0]["TABLE_NAME"] if rows else None

    def _table_exists(self, table_name: str) -> bool:
        return self._resolve_table_name(table_name) is not None

    def _find_tables_like(self, pattern: str) -> list[str]:
        rows = self._fetchall(
            """
            SELECT TABLE_NAME
            FROM information_schema.TABLES
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME LIKE %s
            ORDER BY TABLE_NAME
            """,
            (pattern,),
        )
        return [r["TABLE_NAME"] for r in rows]

    def _placeholders(self) -> str:
        return ", ".join(["%s"] * len(self.project_keys))

    def _safe_run(self, label: str, fn) -> Any:
        try:
            return fn()
        except Exception as exc:
            print(f"  [DB 경고] {label} 조회 실패: {exc}", file=sys.stderr)
            return {"error": str(exc)}

    def run_all(self) -> dict[str, Any]:
        results: dict[str, Any] = {}
        results["projects"] = self._safe_run("프로젝트 기본/이슈/첨부", self.query_projects_overview)
        results["permission_schemes"] = self._safe_run("Permission Scheme", self.query_permission_schemes)
        results["notification_schemes"] = self._safe_run("Notification Scheme", self.query_notification_schemes)
        results["workflow_schemes"] = self._safe_run("Workflow Scheme", self.query_workflow_schemes)
        results["jeditor_renderers"] = self._safe_run("JEditor Renderer 설정", self.query_jeditor_renderers)
        results["jeditor_data_counts"] = self._safe_run("JEditor 데이터 건수", self.query_jeditor_data_counts)
        results["jeditor_templates"] = self._safe_run("JEditor 프로젝트 템플릿", self.query_jeditor_templates)
        results["app_custom_fields"] = self._safe_run("앱 커스텀 필드 사용 현황", self.query_app_custom_fields)
        results["rich_filters"] = self._safe_run("Rich Filter", self.query_rich_filters)
        results["filters_and_dashboards"] = self._safe_run("필터/대시보드/가젯", self.query_filters_and_dashboards)
        results["automation_rules"] = self._safe_run("Jira Automation", self.query_automation_rules)
        results["structures"] = self._safe_run("Structure", self.query_structures)
        results["addon_ao_tables"] = self._safe_run("주요 애드온 AO 테이블 점검", self.query_addon_ao_summary)
        return results

    def query_projects_overview(self) -> list[dict[str, Any]]:
        ph = self._placeholders()
        sql = f"""
            SELECT
                p.ID AS project_id,
                p.pkey AS project_key,
                p.pname AS project_name,
                p.LEAD AS project_lead,
                p.pcounter AS issue_counter,
                COUNT(DISTINCT i.ID) AS total_issues,
                SUM(CASE WHEN i.ARCHIVED = 'Y' THEN 1 ELSE 0 END) AS archived_issues,
                MAX(i.UPDATED) AS last_issue_updated
            FROM project p
            LEFT JOIN jiraissue i ON i.PROJECT = p.ID
            WHERE p.pkey IN ({ph})
            GROUP BY p.ID, p.pkey, p.pname, p.LEAD, p.pcounter
            ORDER BY p.pkey
        """
        rows = self._fetchall(sql, tuple(self.project_keys))

        # 첨부파일 통계 별도 조인 (대용량 조인 부하 방지)
        att_sql = f"""
            SELECT
                p.pkey AS project_key,
                COUNT(fa.ID) AS attachment_count,
                ROUND(COALESCE(SUM(fa.FILESIZE), 0) / 1024 / 1024, 2) AS attachment_mb
            FROM project p
            JOIN jiraissue i ON i.PROJECT = p.ID
            JOIN fileattachment fa ON fa.issueid = i.ID
            WHERE p.pkey IN ({ph})
            GROUP BY p.pkey
        """
        att_map = {r["project_key"]: r for r in self._fetchall(att_sql, tuple(self.project_keys))}
        for row in rows:
            att = att_map.get(row["project_key"], {})
            row["attachment_count"] = att.get("attachment_count", 0)
            row["attachment_mb"] = att.get("attachment_mb", 0.0)
        return rows

    def query_permission_schemes(self) -> list[dict[str, Any]]:
        ph = self._placeholders()
        scheme_rows = self._fetchall(
            f"""
            SELECT
                p.pkey AS project_key,
                p.ID AS project_id,
                ps.ID AS scheme_id,
                ps.NAME AS scheme_name,
                ps.DESCRIPTION AS scheme_description
            FROM project p
            LEFT JOIN nodeassociation na
              ON na.SOURCE_NODE_ID = p.ID
             AND na.SOURCE_NODE_ENTITY = 'Project'
             AND na.SINK_NODE_ENTITY = 'PermissionScheme'
            LEFT JOIN permissionscheme ps ON ps.ID = na.SINK_NODE_ID
            WHERE p.pkey IN ({ph})
            ORDER BY p.pkey
            """,
            tuple(self.project_keys),
        )

        for row in scheme_rows:
            sid = row.get("scheme_id")
            if not sid:
                row["shared_projects"] = []
                row["permissions"] = []
                continue
            shared = self._fetchall(
                """
                SELECT p.pkey
                FROM nodeassociation na
                JOIN project p ON p.ID = na.SOURCE_NODE_ID
                WHERE na.SOURCE_NODE_ENTITY = 'Project'
                  AND na.SINK_NODE_ENTITY = 'PermissionScheme'
                  AND na.SINK_NODE_ID = %s
                ORDER BY p.pkey
                """,
                (sid,),
            )
            row["shared_projects"] = [s["pkey"] for s in shared]
            row["shared_project_count"] = len(shared)

            perms = self._fetchall(
                """
                SELECT PERMISSION_KEY, perm_type, perm_parameter
                FROM schemepermissions
                WHERE SCHEME = %s
                ORDER BY PERMISSION_KEY, perm_type, perm_parameter
                """,
                (sid,),
            )
            row["permissions_count"] = len(perms)
            # 생성/편집/삭제 관련 권한 요약 (Read-Only 프리징 대상 확인용)
            write_keys = {
                "CREATE_ISSUES", "EDIT_ISSUES", "DELETE_ISSUES",
                "TRANSITION_ISSUES", "ADD_COMMENTS", "CREATE_ATTACHMENTS",
                "ASSIGN_ISSUES", "MOVE_ISSUES", "LINK_ISSUES",
            }
            row["write_permissions_count"] = sum(
                1 for pm in perms if (pm.get("PERMISSION_KEY") or "").upper() in write_keys
            )
            row["permissions"] = perms
        return scheme_rows

    def query_notification_schemes(self) -> list[dict[str, Any]]:
        ph = self._placeholders()
        scheme_rows = self._fetchall(
            f"""
            SELECT
                p.pkey AS project_key,
                p.ID AS project_id,
                ns.ID AS scheme_id,
                ns.NAME AS scheme_name,
                ns.DESCRIPTION AS scheme_description
            FROM project p
            LEFT JOIN nodeassociation na
              ON na.SOURCE_NODE_ID = p.ID
             AND na.SOURCE_NODE_ENTITY = 'Project'
             AND na.SINK_NODE_ENTITY = 'NotificationScheme'
            LEFT JOIN notificationscheme ns ON ns.ID = na.SINK_NODE_ID
            WHERE p.pkey IN ({ph})
            ORDER BY p.pkey
            """,
            tuple(self.project_keys),
        )

        for row in scheme_rows:
            sid = row.get("scheme_id")
            if not sid:
                row["shared_projects"] = []
                row["notifications"] = []
                row["user_custom_field_alerts"] = []
                row["group_custom_field_alerts"] = []
                continue

            shared = self._fetchall(
                """
                SELECT p.pkey
                FROM nodeassociation na
                JOIN project p ON p.ID = na.SOURCE_NODE_ID
                WHERE na.SOURCE_NODE_ENTITY = 'Project'
                  AND na.SINK_NODE_ENTITY = 'NotificationScheme'
                  AND na.SINK_NODE_ID = %s
                ORDER BY p.pkey
                """,
                (sid,),
            )
            row["shared_projects"] = [s["pkey"] for s in shared]
            row["shared_project_count"] = len(shared)

            notifs = self._fetchall(
                """
                SELECT
                    n.EVENT_TYPE_ID,
                    et.NAME AS event_name,
                    n.notif_type,
                    n.notif_parameter
                FROM notification n
                LEFT JOIN jiraeventtype et ON et.ID = n.EVENT_TYPE_ID
                WHERE n.SCHEME = %s
                ORDER BY n.EVENT_TYPE_ID, n.notif_type, n.notif_parameter
                """,
                (sid,),
            )
            row["notifications_count"] = len(notifs)
            row["user_custom_field_alerts"] = [
                n for n in notifs if (n.get("notif_type") or "") == "User_Custom_Field_Value"
            ]
            row["group_custom_field_alerts"] = [
                n for n in notifs if (n.get("notif_type") or "") == "Group_Custom_Field_Value"
            ]
            row["notifications"] = notifs
        return scheme_rows

    def query_workflow_schemes(self) -> list[dict[str, Any]]:
        ph = self._placeholders()
        rows = self._fetchall(
            f"""
            SELECT
                p.pkey AS project_key,
                ws.ID AS workflow_scheme_id,
                ws.NAME AS workflow_scheme_name,
                wse.ISSUETYPE AS issue_type_id,
                it.pname AS issue_type_name,
                wse.WORKFLOW AS workflow_name
            FROM project p
            LEFT JOIN nodeassociation na
              ON na.SOURCE_NODE_ID = p.ID
             AND na.SOURCE_NODE_ENTITY = 'Project'
             AND na.SINK_NODE_ENTITY = 'WorkflowScheme'
            LEFT JOIN workflowscheme ws ON ws.ID = na.SINK_NODE_ID
            LEFT JOIN workflowschemeentity wse ON wse.SCHEME = ws.ID
            LEFT JOIN issuetype it ON it.ID = wse.ISSUETYPE
            WHERE p.pkey IN ({ph})
            ORDER BY p.pkey, wse.WORKFLOW
            """,
            tuple(self.project_keys),
        )
        # 공용 워크플로우를 공유하는 다른 프로젝트 확인
        wf_names = sorted({r["workflow_name"] for r in rows if r.get("workflow_name")})
        shared_map: dict[str, list[str]] = {}
        if wf_names:
            wph = ", ".join(["%s"] * len(wf_names))
            shared_rows = self._fetchall(
                f"""
                SELECT DISTINCT wse.WORKFLOW AS workflow_name, p.pkey AS project_key
                FROM workflowschemeentity wse
                JOIN nodeassociation na
                  ON na.SINK_NODE_ID = wse.SCHEME
                 AND na.SOURCE_NODE_ENTITY = 'Project'
                 AND na.SINK_NODE_ENTITY = 'WorkflowScheme'
                JOIN project p ON p.ID = na.SOURCE_NODE_ID
                WHERE wse.WORKFLOW IN ({wph})
                ORDER BY wse.WORKFLOW, p.pkey
                """,
                tuple(wf_names),
            )
            for sr in shared_rows:
                shared_map.setdefault(sr["workflow_name"], []).append(sr["project_key"])

        for r in rows:
            wf = r.get("workflow_name")
            if wf:
                r["workflow_shared_projects"] = shared_map.get(wf, [])
        return rows

    def query_jeditor_renderers(self) -> list[dict[str, Any]]:
        """jeditor/default_value_policy.py 기준: fieldlayout.layout_type='default' 및 LEFT JOIN 지원."""
        ph = self._placeholders()
        default_layouts = self._fetchall(
            "SELECT id, name FROM fieldlayout WHERE layout_type = 'default' LIMIT 1"
        )
        default_layout_id = default_layouts[0]["id"] if default_layouts else None

        # 프로젝트별 FieldLayoutScheme 매핑 조회 (스킴 미연결 프로젝트는 기본 Field Configuration 사용)
        scheme_rows = self._fetchall(
            f"""
            SELECT
                p.pkey AS project_key,
                na.sink_node_id AS scheme_id,
                fls.name AS field_layout_scheme,
                se.issuetype AS issue_type_id,
                se.fieldlayout AS layout_id
            FROM project p
            LEFT JOIN nodeassociation na
              ON na.source_node_id = p.id
             AND na.source_node_entity = 'Project'
             AND na.sink_node_entity = 'FieldLayoutScheme'
             AND na.association_type = 'ProjectScheme'
            LEFT JOIN fieldlayoutscheme fls ON fls.id = na.sink_node_id
            LEFT JOIN fieldlayoutschemeentity se ON se.scheme = na.sink_node_id
            WHERE p.pkey IN ({ph})
            ORDER BY p.pkey, se.issuetype
            """,
            tuple(self.project_keys),
        )

        proj_layouts: dict[str, set[int]] = defaultdict(set)
        scheme_name_by_proj: dict[str, str] = {}
        for row in scheme_rows:
            pkey = row["project_key"]
            if row.get("field_layout_scheme"):
                scheme_name_by_proj[pkey] = row["field_layout_scheme"]
            lid = row.get("layout_id") or default_layout_id
            if lid is not None:
                proj_layouts[pkey].add(int(lid))

        all_layout_ids = sorted({lid for lids in proj_layouts.values() for lid in lids})
        if not all_layout_ids:
            return []

        lph = ", ".join(["%s"] * len(all_layout_ids))
        items = self._fetchall(
            f"""
            SELECT
                fli.fieldlayout AS layout_id,
                fl.name AS field_layout_name,
                fli.fieldidentifier AS field_id,
                fli.renderertype AS renderer_type
            FROM fieldlayoutitem fli
            JOIN fieldlayout fl ON fl.id = fli.fieldlayout
            WHERE fli.fieldlayout IN ({lph})
              AND LOWER(fli.renderertype) LIKE '%%jeditor%%'
            ORDER BY fli.fieldlayout, fli.fieldidentifier
            """,
            tuple(all_layout_ids),
        )
        items_by_layout: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for it in items:
            items_by_layout[int(it["layout_id"])].append(it)

        results: list[dict[str, Any]] = []
        seen: set[tuple[str, int, str]] = set()
        for pkey in self.project_keys:
            for lid in sorted(proj_layouts.get(pkey, set())):
                for it in items_by_layout.get(lid, []):
                    dedup_key = (pkey, lid, str(it["field_id"]))
                    if dedup_key in seen:
                        continue
                    seen.add(dedup_key)
                    results.append({
                        "project_key": pkey,
                        "field_layout_scheme": scheme_name_by_proj.get(pkey, "System Default Field Configuration"),
                        "layout_id": lid,
                        "field_layout_name": it.get("field_layout_name"),
                        "field_id": it.get("field_id"),
                        "renderer_type": it.get("renderer_type"),
                    })
        return results

    def query_jeditor_data_counts(self) -> dict[str, Any]:
        """jeditor/jeditor_mysql_queries.sql 및 jeditor_comment_queries.sql 패턴 기준 건수 집계.
        PyMySQL %s 파라미터 바인딩 시 LIKE 리터럴 '%'는 반드시 '%%'로 이스케이프합니다.
        """
        ph = self._placeholders()
        desc_sql = f"""
            SELECT
                p.pkey AS project_key,
                COUNT(DISTINCT i.id) AS desc_html_issues,
                SUM(CASE WHEN i.description LIKE '%%jeditor_file_provider%%' THEN 1 ELSE 0 END) AS desc_jeditor_att
            FROM project p
            JOIN jiraissue i ON i.project = p.id
            WHERE p.pkey IN ({ph})
              AND (i.archived IS NULL OR i.archived <> 'Y')
              AND i.description IS NOT NULL
              AND (
                  i.description LIKE '%%</%%' OR i.description LIKE '%%<br%%'
                  OR i.description LIKE '%%<img%%' OR i.description LIKE '%%jeditor%%'
                  OR i.description LIKE '%%<p%%' OR i.description LIKE '%%<div%%'
                  OR i.description LIKE '%%<span%%' OR i.description LIKE '%%<table%%'
              )
            GROUP BY p.pkey
        """
        env_sql = f"""
            SELECT
                p.pkey AS project_key,
                COUNT(DISTINCT i.id) AS env_html_issues,
                SUM(CASE WHEN i.environment LIKE '%%jeditor_file_provider%%' THEN 1 ELSE 0 END) AS env_jeditor_att
            FROM project p
            JOIN jiraissue i ON i.project = p.id
            WHERE p.pkey IN ({ph})
              AND (i.archived IS NULL OR i.archived <> 'Y')
              AND i.environment IS NOT NULL
              AND (
                  i.environment LIKE '%%</%%' OR i.environment LIKE '%%<br%%'
                  OR i.environment LIKE '%%<img%%' OR i.environment LIKE '%%jeditor%%'
                  OR i.environment LIKE '%%<p%%' OR i.environment LIKE '%%<div%%'
                  OR i.environment LIKE '%%<span%%' OR i.environment LIKE '%%<table%%'
              )
            GROUP BY p.pkey
        """
        cmt_sql = f"""
            SELECT
                p.pkey AS project_key,
                COUNT(ja.id) AS comment_html_rows,
                COUNT(DISTINCT i.id) AS comment_html_issues,
                SUM(CASE WHEN ja.actionbody LIKE '%%jeditor_file_provider%%' THEN 1 ELSE 0 END) AS comment_jeditor_att
            FROM project p
            JOIN jiraissue i ON i.project = p.id
            JOIN jiraaction ja ON ja.issueid = i.id AND ja.actiontype = 'comment'
            WHERE p.pkey IN ({ph})
              AND (i.archived IS NULL OR i.archived <> 'Y')
              AND ja.actionbody IS NOT NULL
              AND (
                  ja.actionbody LIKE '%%</%%' OR ja.actionbody LIKE '%%<br%%'
                  OR ja.actionbody LIKE '%%<img%%' OR ja.actionbody LIKE '%%jeditor%%'
                  OR ja.actionbody LIKE '%%<p%%' OR ja.actionbody LIKE '%%<div%%'
                  OR ja.actionbody LIKE '%%<span%%' OR ja.actionbody LIKE '%%<table%%'
              )
            GROUP BY p.pkey
        """
        cf_sql = f"""
            SELECT
                p.pkey AS project_key,
                COUNT(cfv.id) AS cf_html_rows,
                COUNT(DISTINCT i.id) AS cf_html_issues,
                SUM(CASE WHEN COALESCE(cfv.textvalue, cfv.stringvalue) LIKE '%%jeditor_file_provider%%' THEN 1 ELSE 0 END) AS cf_jeditor_att
            FROM project p
            JOIN jiraissue i ON i.project = p.id
            JOIN customfieldvalue cfv ON cfv.issue = i.id
            JOIN customfield cf ON cf.id = cfv.customfield
              AND (
                  cf.customfieldtypekey LIKE '%%textarea%%'
                  OR cf.customfieldtypekey LIKE '%%jeditor%%'
                  OR cf.customfieldtypekey LIKE '%%text%%'
              )
            WHERE p.pkey IN ({ph})
              AND (i.archived IS NULL OR i.archived <> 'Y')
              AND (
                  (cfv.textvalue IS NOT NULL AND (
                      cfv.textvalue LIKE '%%</%%' OR cfv.textvalue LIKE '%%<br%%'
                      OR cfv.textvalue LIKE '%%<img%%' OR cfv.textvalue LIKE '%%jeditor%%'
                      OR cfv.textvalue LIKE '%%<p%%' OR cfv.textvalue LIKE '%%<div%%'
                      OR cfv.textvalue LIKE '%%<span%%' OR cfv.textvalue LIKE '%%<table%%'
                  ))
                  OR
                  (cfv.textvalue IS NULL AND cfv.stringvalue IS NOT NULL AND (
                      cfv.stringvalue LIKE '%%jeditor%%' OR cfv.stringvalue LIKE '%%</%%'
                      OR cfv.stringvalue LIKE '%%<p%%' OR cfv.stringvalue LIKE '%%<br%%'
                  ))
              )
            GROUP BY p.pkey
        """
        return {
            "description": self._fetchall(desc_sql, tuple(self.project_keys)),
            "environment": self._fetchall(env_sql, tuple(self.project_keys)),
            "comments": self._fetchall(cmt_sql, tuple(self.project_keys)),
            "custom_fields": self._fetchall(cf_sql, tuple(self.project_keys)),
        }

    def query_jeditor_templates(self) -> list[dict[str, Any]]:
        """jeditor/jeditor_template_queries.sql 기준: AO_BF4748_PROJECT_TEMPLATE 조회."""
        tbl = self._resolve_table_name("ao_bf4748_project_template")
        if not tbl:
            return []
        ph = self._placeholders()
        return self._fetchall(
            f"""
            SELECT
                p.pkey AS project_key,
                pt.ID AS template_id,
                pt.NAME AS template_name,
                COALESCE(pt.PREPOPULATION_FIELDS, '') AS field_id,
                COALESCE(pt.PREPOPULATION_TYPES, '') AS issue_types_raw,
                COALESCE(pt.SHARED, 0) AS is_shared
            FROM project p
            JOIN `{tbl}` pt ON pt.PROJECT_ID = p.id
            WHERE p.pkey IN ({ph})
            ORDER BY p.pkey, pt.ID
            """,
            tuple(self.project_keys),
        )

    def query_app_custom_fields(self) -> list[dict[str, Any]]:
        """대상 프로젝트 이슈에 값이 존재하는 모든 비표준(앱) 커스텀 필드 조회."""
        ph = self._placeholders()
        rows = self._fetchall(
            f"""
            SELECT
                p.pkey AS project_key,
                cf.ID AS customfield_id,
                cf.cfname AS field_name,
                cf.CUSTOMFIELDTYPEKEY AS field_type_key,
                COUNT(DISTINCT cfv.ISSUE) AS issue_count,
                COUNT(cfv.ID) AS value_rows
            FROM project p
            JOIN jiraissue i ON i.PROJECT = p.ID
            JOIN customfieldvalue cfv ON cfv.ISSUE = i.ID
            JOIN customfield cf ON cf.ID = cfv.CUSTOMFIELD
            WHERE p.pkey IN ({ph})
              AND cf.CUSTOMFIELDTYPEKEY NOT LIKE 'com.atlassian.jira.plugin.system.customfieldtypes:%%'
            GROUP BY p.pkey, cf.ID, cf.cfname, cf.CUSTOMFIELDTYPEKEY
            ORDER BY p.pkey, issue_count DESC
            """,
            tuple(self.project_keys),
        )
        # 값이 아직 없더라도 프로젝트 컨텍스트에 직접 매핑된 앱 커스텀 필드도 보강
        ctx_rows = self._fetchall(
            f"""
            SELECT DISTINCT
                p.pkey AS project_key,
                cf.ID AS customfield_id,
                cf.cfname AS field_name,
                cf.CUSTOMFIELDTYPEKEY AS field_type_key
            FROM project p
            JOIN configurationcontext cc ON cc.PROJECT = p.ID
            JOIN customfield cf ON CONCAT('customfield_', cf.ID) = cc.CUSTOMFIELD
            WHERE p.pkey IN ({ph})
              AND cf.CUSTOMFIELDTYPEKEY NOT LIKE 'com.atlassian.jira.plugin.system.customfieldtypes:%%'
            ORDER BY p.pkey, cf.ID
            """,
            tuple(self.project_keys),
        )
        existing = {(r["project_key"], r["customfield_id"]) for r in rows}
        for cr in ctx_rows:
            if (cr["project_key"], cr["customfield_id"]) not in existing:
                cr["issue_count"] = 0
                cr["value_rows"] = 0
                cr["note"] = "컨텍스트 매핑만 존재 (저장 값 0건)"
                rows.append(cr)
        return rows

    def query_rich_filters(self) -> list[dict[str, Any]]:
        """rich_filter/rich_filter.sql 로직 준용."""
        if not self._table_exists("AO_24D977_QRFRFE0"):
            return []
        keys_regex = "|".join(re.escape(k) for k in self.project_keys)
        sql = """
            SELECT DISTINCT
                d.id AS dashboard_id,
                d.pagename AS dashboard_name,
                d.username AS dashboard_owner,
                rf.ID AS rich_filter_id,
                rf.NAME AS rich_filter_name,
                jf.id AS jira_filter_id,
                jf.filtername AS jira_filter_name,
                jf.reqcontent AS jira_filter_jql
            FROM portalpage d
            JOIN portletconfiguration g ON d.id = g.portalpage
            JOIN gadgetuserpreference p ON g.id = p.portletconfiguration
            JOIN `AO_24D977_QRFRFE0` rf ON rf.ID = CAST(p.userprefvalue AS SIGNED)
            INNER JOIN searchrequest jf ON rf.JIRA_FILTER_ID = jf.id
            WHERE p.userprefkey = 'rf'
              AND (
                jf.reqcontent REGEXP %s
                OR jf.reqcontent REGEXP %s
              )
            ORDER BY d.id, rf.ID
        """
        pat_eq = rf"project[[:space:]]*=[[:space:]]*\"?({keys_regex})\"?([[:space:]]|$|\))"
        pat_in = rf"project[[:space:]]+in[[:space:]]*\([^)]*({keys_regex})[^)]*\)"
        return self._fetchall(sql, (pat_eq, pat_in))

    def _get_table_columns(self, table_name: str) -> set[str]:
        rows = self._fetchall(
            """
            SELECT COLUMN_NAME
            FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE() AND LOWER(TABLE_NAME) = LOWER(%s)
            """,
            (table_name,),
        )
        return {r["COLUMN_NAME"].lower() for r in rows}

    def query_filters_and_dashboards(self) -> dict[str, Any]:
        """대상 프로젝트 키를 JQL에서 참조하는 필터 및 해당 필터/프로젝트/Rich Filter를 사용하는 대시보드·가젯 조회."""
        keys_regex = "|".join(re.escape(k) for k in self.project_keys)
        pat_eq = rf"project[[:space:]]*=[[:space:]]*\"?({keys_regex})\"?([[:space:]]|$|\))"
        pat_in = rf"project[[:space:]]+in[[:space:]]*\([^)]*({keys_regex})[^)]*\)"

        # 1. 대상 프로젝트 참조 필터 조회
        filters = self._fetchall(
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
        filter_ids = [str(f["filter_id"]) for f in filters]

        # 2. 프로젝트 ID 목록 조회 (표준 가젯의 project-{id} 참조 탐지용)
        ph = self._placeholders()
        proj_rows = self._fetchall(
            f"SELECT id, pkey FROM project WHERE pkey IN ({ph})",
            tuple(self.project_keys),
        )
        proj_id_strs = [f"project-{r['id']}" for r in proj_rows]

        # 3. portletconfiguration 컬럼 동적 확인 (Jira DC는 dashboard_complete_key 사용)
        pc_cols = self._get_table_columns("portletconfiguration")
        if "dashboard_complete_key" in pc_cols:
            key_col_expr = "pc.dashboard_complete_key AS module_key"
        elif "module_key" in pc_cols:
            key_col_expr = "pc.module_key AS module_key"
        else:
            key_col_expr = "NULL AS module_key"
        xml_col_expr = "pc.gadget_xml AS gadget_xml" if "gadget_xml" in pc_cols else "NULL AS gadget_xml"

        # 4. Rich Filter ID 목록 (있으면 함께 대시보드 매칭)
        rf_ids: list[str] = []
        rf_table = self._resolve_table_name("AO_24D977_QRFRFE0")
        if rf_table and filter_ids:
            fph = ", ".join(["%s"] * len(filter_ids))
            rf_rows = self._fetchall(
                f"SELECT ID FROM `{rf_table}` WHERE JIRA_FILTER_ID IN ({fph})",
                tuple(filter_ids),
            )
            rf_ids = [str(r["ID"]) for r in rf_rows]

        dashboards: list[dict[str, Any]] = []
        seen_gadget_prefs: set[tuple[int, int, str]] = set()

        def _append_rows(rows: list[dict[str, Any]], matched_via: str) -> None:
            for d in rows:
                sig = (int(d["dashboard_id"]), int(d["gadget_id"]), str(d.get("pref_key") or ""))
                if sig in seen_gadget_prefs:
                    continue
                seen_gadget_prefs.add(sig)
                d["matched_via"] = matched_via
                dashboards.append(d)

        # 4-A. 정확한 값 매칭 (filter-{id}, {id}, project-{id})
        pref_vals = set(proj_id_strs)
        for fid in filter_ids:
            pref_vals.add(fid)
            pref_vals.add(f"filter-{fid}")
        if pref_vals:
            pref_list = sorted(pref_vals)
            vph = ", ".join(["%s"] * len(pref_list))
            rows_exact = self._fetchall(
                f"""
                SELECT DISTINCT
                    pp.id AS dashboard_id,
                    pp.pagename AS dashboard_name,
                    pp.username AS dashboard_owner,
                    pc.id AS gadget_id,
                    {xml_col_expr},
                    {key_col_expr},
                    gup.userprefkey AS pref_key,
                    LEFT(gup.userprefvalue, 300) AS pref_value
                FROM portalpage pp
                JOIN portletconfiguration pc ON pc.portalpage = pp.id
                JOIN gadgetuserpreference gup ON gup.portletconfiguration = pc.id
                WHERE gup.userprefvalue IN ({vph})
                ORDER BY pp.id, pc.id
                """,
                tuple(pref_list),
            )
            _append_rows(rows_exact, "filter_or_project_ref")

        # 4-B. Rich Filter 가젯 매칭 (userprefkey = 'rf')
        if rf_ids:
            rph = ", ".join(["%s"] * len(rf_ids))
            rows_rf = self._fetchall(
                f"""
                SELECT DISTINCT
                    pp.id AS dashboard_id,
                    pp.pagename AS dashboard_name,
                    pp.username AS dashboard_owner,
                    pc.id AS gadget_id,
                    {xml_col_expr},
                    {key_col_expr},
                    gup.userprefkey AS pref_key,
                    LEFT(gup.userprefvalue, 300) AS pref_value
                FROM portalpage pp
                JOIN portletconfiguration pc ON pc.portalpage = pp.id
                JOIN gadgetuserpreference gup ON gup.portletconfiguration = pc.id
                WHERE gup.userprefkey = 'rf' AND gup.userprefvalue IN ({rph})
                ORDER BY pp.id, pc.id
                """,
                tuple(rf_ids),
            )
            _append_rows(rows_rf, "rich_filter_ref")

        # 4-C. JSON/JQL 기반 가젯(Custom Charts, Issue List 등) 내 프로젝트 키 직접 참조 탐색
        key_like_conds = " OR ".join(["gup.userprefvalue LIKE %s" for _ in self.project_keys])
        key_like_params = tuple(f"%{k}%" for k in self.project_keys)
        rows_text = self._fetchall(
            f"""
            SELECT DISTINCT
                pp.id AS dashboard_id,
                pp.pagename AS dashboard_name,
                pp.username AS dashboard_owner,
                pc.id AS gadget_id,
                {xml_col_expr},
                {key_col_expr},
                gup.userprefkey AS pref_key,
                LEFT(gup.userprefvalue, 300) AS pref_value
            FROM portalpage pp
            JOIN portletconfiguration pc ON pc.portalpage = pp.id
            JOIN gadgetuserpreference gup ON gup.portletconfiguration = pc.id
            WHERE {key_like_conds}
            ORDER BY pp.id, pc.id
            """,
            key_like_params,
        )
        _append_rows(rows_text, "pref_text_match")

        # 5. 가젯 라벨 분류
        gadget_summary: dict[str, int] = defaultdict(int)
        custom_chart_dashboards: list[dict[str, Any]] = []
        seen_cc_dash: set[int] = set()
        for d in dashboards:
            combined = f"{d.get('module_key') or ''} {d.get('gadget_xml') or ''}".lower()
            if "rich-filters-plugin" in combined:
                label = "Rich Filter"
            elif "custom-chart-dashboard-item" in combined or "custom-chart" in combined:
                label = "Custom Chart"
                if d["dashboard_id"] not in seen_cc_dash:
                    seen_cc_dash.add(d["dashboard_id"])
                    custom_chart_dashboards.append({
                        "dashboard_id": d["dashboard_id"],
                        "dashboard_name": d["dashboard_name"],
                        "dashboard_owner": d["dashboard_owner"],
                    })
            elif "issue-list-dashboard-item" in combined:
                label = "Issue List"
            elif "simple-search" in combined:
                label = "Simple Search"
            elif "structure" in combined:
                label = "Structure"
            elif "biggantt" in combined or "bigpicture" in combined:
                label = "BigGantt"
            else:
                raw_key = d.get("gadget_xml") or d.get("module_key") or "unknown"
                label = raw_key.split("/")[-1]
            d["gadget_label"] = label
            gadget_summary[label] += 1

        # 6. 대시보드/필터의 공유 권한(sharepermissions) 확인
        dash_ids = sorted({d["dashboard_id"] for d in dashboards})
        dash_shares: list[dict[str, Any]] = []
        if dash_ids:
            dph = ", ".join(["%s"] * len(dash_ids))
            dash_shares = self._fetchall(
                f"""
                SELECT entityid AS dashboard_id, sharetype, param1, param2
                FROM sharepermissions
                WHERE entitytype = 'PortalPage' AND entityid IN ({dph})
                ORDER BY entityid
                """,
                tuple(dash_ids),
            )

        filter_shares: list[dict[str, Any]] = []
        if filter_ids:
            fph = ", ".join(["%s"] * len(filter_ids))
            filter_shares = self._fetchall(
                f"""
                SELECT entityid AS filter_id, sharetype, param1, param2
                FROM sharepermissions
                WHERE entitytype = 'SearchRequest' AND entityid IN ({fph})
                ORDER BY entityid
                """,
                tuple(filter_ids),
            )

        return {
            "filters_count": len(filters),
            "filters": filters,
            "filter_share_permissions": filter_shares,
            "dashboard_gadgets_count": len(dashboards),
            "unique_dashboards_count": len(dash_ids),
            "gadget_type_counts": dict(gadget_summary),
            "custom_chart_dashboards": custom_chart_dashboards,
            "dashboard_gadgets": dashboards,
            "dashboard_share_permissions": dash_shares,
        }

    def query_automation_rules(self) -> list[dict[str, Any]]:
        if not self._table_exists("AO_589059_RULE_CONFIG"):
            return []
        ph = self._placeholders()
        # 프로젝트 직접 연결 룰
        if self._table_exists("AO_589059_RULE_CFG_PROJ_ASSOC"):
            return self._fetchall(
                f"""
                SELECT DISTINCT
                    p.pkey AS project_key,
                    rc.ID AS rule_id,
                    rc.NAME AS rule_name,
                    rc.STATE AS state,
                    rc.AUTHOR_KEY AS author_key
                FROM project p
                JOIN AO_589059_RULE_CFG_PROJ_ASSOC pa ON pa.PROJECT_ID = CAST(p.ID AS CHAR)
                JOIN AO_589059_RULE_CONFIG rc ON rc.ID = pa.RULE_CONFIG_ID
                WHERE p.pkey IN ({ph})
                ORDER BY p.pkey, rc.STATE, rc.NAME
                """,
                tuple(self.project_keys),
            )
        return []

    def query_structures(self) -> list[dict[str, Any]]:
        """Structure AO 테이블의 실제 컬럼명을 동적으로 확인해 대상 프로젝트 키 참조 항목 탐색."""
        struct_tbl = self._resolve_table_name("AO_8BAD1B_STRUCTURE")
        if not struct_tbl:
            return []

        s_cols = self._get_table_columns(struct_tbl)
        id_col = next((c for c in ("id", "structure_id", "c_id") if c in s_cols), None)
        name_col = next((c for c in ("name", "c_name", "structure_name", "title") if c in s_cols), None)
        owner_col = next((c for c in ("owner", "c_owner", "owner_key", "created_by") if c in s_cols), None)

        result: list[dict[str, Any]] = []
        seen_ids: set[Any] = set()
        params = tuple(f"%{k}%" for k in self.project_keys)

        # 1. Structure 테이블 내 이름 컬럼 매칭
        if id_col and name_col:
            owner_expr = f"`{owner_col}` AS owner" if owner_col else "NULL AS owner"
            conds = " OR ".join([f"`{name_col}` LIKE %s" for _ in self.project_keys])
            by_name = self._fetchall(
                f"SELECT `{id_col}` AS id, `{name_col}` AS name, {owner_expr} FROM `{struct_tbl}` WHERE {conds} ORDER BY `{id_col}`",
                params,
            )
            for r in by_name:
                r["matched_by"] = f"{struct_tbl}.{name_col}"
                result.append(r)
                seen_ids.add(r["id"])

        # 2. AO_8BAD1B_GENERATOR (또는 AO_8BAD1B_ITEM 등) 내 JQL/파라미터 컬럼 매칭
        for cand_tbl in ("AO_8BAD1B_GENERATOR", "AO_8BAD1B_ITEM"):
            tbl = self._resolve_table_name(cand_tbl)
            if not tbl:
                continue
            t_cols = self._get_table_columns(tbl)
            param_col = next((c for c in ("params", "c_params", "parameters", "configuration", "data", "value") if c in t_cols), None)
            if not param_col:
                continue
            g_id_col = next((c for c in ("id", "item_id", "c_id") if c in t_cols), None)
            g_mod_col = next((c for c in ("module_key", "c_module_key", "type", "c_type") if c in t_cols), None)
            mod_expr = f"`{g_mod_col}` AS module_key" if g_mod_col else "NULL AS module_key"
            g_conds = " OR ".join([f"`{param_col}` LIKE %s" for _ in self.project_keys])

            # Forest item 테이블과 조인 가능하면 Structure 이름까지 함께 조회
            fi_tbl = self._resolve_table_name("AO_8BAD1B_FOREST_ITEM")
            joined = False
            if fi_tbl and g_id_col and id_col:
                fi_cols = self._get_table_columns(fi_tbl)
                fi_item = next((c for c in ("item_id", "c_item_id") if c in fi_cols), None)
                fi_struct = next((c for c in ("structure_id", "c_structure_id") if c in fi_cols), None)
                if fi_item and fi_struct:
                    name_expr = f"s.`{name_col}` AS name" if name_col else "NULL AS name"
                    owner_expr = f"s.`{owner_col}` AS owner" if owner_col else "NULL AS owner"
                    rows = self._fetchall(
                        f"""
                        SELECT DISTINCT
                            s.`{id_col}` AS id,
                            {name_expr},
                            {owner_expr},
                            {mod_expr},
                            LEFT(g.`{param_col}`, 200) AS params_preview
                        FROM `{tbl}` g
                        JOIN `{fi_tbl}` fi ON fi.`{fi_item}` = g.`{g_id_col}`
                        JOIN `{struct_tbl}` s ON s.`{id_col}` = fi.`{fi_struct}`
                        WHERE {g_conds}
                        ORDER BY s.`{id_col}`
                        """,
                        params,
                    )
                    for r in rows:
                        if r["id"] not in seen_ids:
                            r["matched_by"] = f"{tbl}.{param_col}"
                            result.append(r)
                            seen_ids.add(r["id"])
                    joined = True

            if not joined:
                id_expr = f"`{g_id_col}` AS id" if g_id_col else "NULL AS id"
                rows = self._fetchall(
                    f"""
                    SELECT {id_expr}, {mod_expr}, LEFT(`{param_col}`, 200) AS params_preview
                    FROM `{tbl}`
                    WHERE {g_conds}
                    LIMIT 100
                    """,
                    params,
                )
                for r in rows:
                    r["matched_by"] = f"{tbl}.{param_col}"
                    result.append(r)

        return result

    def query_addon_ao_summary(self) -> dict[str, Any]:
        """주요 애드온 AO 테이블 존재 여부 및 프로젝트 관련 레코드 건수 확인."""
        ph = self._placeholders()
        proj_rows = self._fetchall(f"SELECT ID, pkey FROM project WHERE pkey IN ({ph})", tuple(self.project_keys))
        proj_ids = [r["ID"] for r in proj_rows]
        summary: dict[str, Any] = {}

        # Zephyr (AO_7DEABF_SCHEDULE 등)
        if self._table_exists("AO_7DEABF_SCHEDULE") and proj_ids:
            iph = ", ".join(["%s"] * len(proj_ids))
            rows = self._fetchall(
                f"""
                SELECT PROJECT_ID, COUNT(*) AS execution_count
                FROM AO_7DEABF_SCHEDULE
                WHERE PROJECT_ID IN ({iph})
                GROUP BY PROJECT_ID
                """,
                tuple(proj_ids),
            )
            summary["zephyr_executions"] = rows

        # easeRequirements / R4J (AO_4A1A84_*)
        r4j_tables = self._find_tables_like("AO_4A1A84_%")
        if r4j_tables:
            summary["easerequirements_tables_found"] = len(r4j_tables)
            if "AO_4A1A84_PROJECT_CONFIG" in r4j_tables and proj_ids:
                iph = ", ".join(["%s"] * len(proj_ids))
                summary["easerequirements_project_configs"] = self._fetchall(
                    f"SELECT * FROM AO_4A1A84_PROJECT_CONFIG WHERE PROJECT_ID IN ({iph})",
                    tuple(proj_ids),
                )

        # Table Grid (AO_E8B6CC_* 또는 IDALKO 관련 테이블 탐색)
        tg_tables = self._find_tables_like("AO_%GRID%") + self._find_tables_like("AO_%TGNG%")
        if tg_tables:
            summary["table_grid_tables_found"] = sorted(set(tg_tables))

        return summary


# ---------------------------------------------------------------------------
# REST API 조회기 (Jira DC)
# ---------------------------------------------------------------------------
class JiraDCRestAnalyzer:
    def __init__(self, cfg: dict[str, Any], project_keys: list[str]):
        self.cfg = cfg
        self.project_keys = project_keys
        self.session = None

    def connect(self) -> tuple[bool, str]:
        if requests is None:
            return False, "requests 패키지가 설치되어 있지 않습니다 (pip install requests)."
        if not self.cfg.get("url"):
            return False, f"env 파일에 JIRA_DC_{self.cfg['env'].upper()}_URL 설정이 누락되었습니다."

        s = requests.Session()
        s.verify = self.cfg["verify_ssl"]
        s.headers.update({"Accept": "application/json", "Content-Type": "application/json"})
        if self.cfg.get("token"):
            s.headers["Authorization"] = f"Bearer {self.cfg['token']}"
        elif self.cfg.get("username") and self.cfg.get("password"):
            s.auth = HTTPBasicAuth(self.cfg["username"], self.cfg["password"])
        else:
            return False, "env 파일에 JIRA_DC_*_TOKEN 또는 USERNAME/PASSWORD 인증 정보가 없습니다."

        self.session = s
        try:
            r = s.get(f"{self.cfg['url']}/rest/api/2/myself", timeout=15)
            if r.status_code == 200:
                me = r.json().get("name") or r.json().get("displayName") or "ok"
                return True, f"{self.cfg['url']} (user: {me})"
            return False, f"인증 확인 실패 HTTP {r.status_code}: {r.text[:200]}"
        except Exception as exc:
            return False, f"REST 접속 실패: {exc}"

    def _get(self, path: str, headers: dict[str, str] | None = None, timeout: int = 30) -> tuple[int, Any]:
        url = f"{self.cfg['url']}{path}"
        try:
            r = self.session.get(url, headers=headers, timeout=timeout)
            try:
                body = r.json()
            except Exception:
                body = r.text[:500]
            return r.status_code, body
        except Exception as exc:
            return -1, str(exc)

    def run_all(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "projects": {},
            "component_watcher": {},
            "exalate_triggers": [],
            "biggantt_boxes": {},
            "installed_plugins": [],
        }

        # 1. 프로젝트별 기본 정보, 권한 스킴, 알림 스킴, Component Watcher
        for key in self.project_keys:
            code, pdata = self._get(f"/rest/api/2/project/{key}")
            if code == 200 and isinstance(pdata, dict):
                out["projects"][key] = {
                    "id": pdata.get("id"),
                    "key": pdata.get("key"),
                    "name": pdata.get("name"),
                    "lead": (pdata.get("lead") or {}).get("displayName"),
                    "projectTypeKey": pdata.get("projectTypeKey"),
                    "components_count": len(pdata.get("components") or []),
                    "issueTypes": [it.get("name") for it in (pdata.get("issueTypes") or [])],
                }
            else:
                out["projects"][key] = {"error": f"HTTP {code}", "detail": pdata}

            # Permission Scheme (REST)
            p_code, p_scheme = self._get(f"/rest/api/2/project/{key}/permissionscheme")
            if p_code == 200 and isinstance(p_scheme, dict):
                out["projects"][key]["permission_scheme_rest"] = {
                    "id": p_scheme.get("id"),
                    "name": p_scheme.get("name"),
                }

            # Notification Scheme (REST)
            n_code, n_scheme = self._get(f"/rest/api/2/project/{key}/notificationscheme")
            if n_code == 200 and isinstance(n_scheme, dict):
                out["projects"][key]["notification_scheme_rest"] = {
                    "id": n_scheme.get("id"),
                    "name": n_scheme.get("name"),
                }

            # Jira Component Watcher (component_watcher/scan_projects.py 엔드포인트 기준)
            cw_code, cw_data = self._get(f"/rest/componentwatcher/1.0/config/configurations/{key}")
            if cw_code == 200:
                out["component_watcher"][key] = cw_data
            else:
                out["component_watcher"][key] = {"status": cw_code, "detail": cw_data}

        # 2. Exalate Triggers (12-1.1.1-15 엔드포인트 기준)
        ex_code, ex_data = self._get("/rest/issuehub/4.0/triggers")
        if ex_code == 200 and isinstance(ex_data, list):
            for trig in ex_data:
                blob = json.dumps(trig, ensure_ascii=False).upper()
                matched = [k for k in self.project_keys if re.search(rf"\b{re.escape(k)}\b", blob)]
                if matched:
                    out["exalate_triggers"].append({
                        "matched_projects": matched,
                        "id": trig.get("id"),
                        "query": trig.get("query") or trig.get("searchQuery"),
                        "connectionName": trig.get("connectionName"),
                        "disabled": trig.get("disabled"),
                    })
        else:
            out["exalate_triggers"] = {"status": ex_code, "note": "조회 불가 또는 미설치"}

        # 3. BigGantt Boxes (접근 가능한 경우만)
        bg_headers = None
        if self.cfg.get("biggantt_token"):
            bg_headers = {"Authorization": f"Bearer {self.cfg['biggantt_token']}"}
        bg_code, bg_data = self._get("/rest/biggantt/1.0/boxes", headers=bg_headers)
        if bg_code != 200:
            bg_code, bg_data = self._get("/rest/bigpicture/1.0/boxes", headers=bg_headers)
        if bg_code == 200:
            boxes = bg_data if isinstance(bg_data, list) else (bg_data.get("boxes") or bg_data.get("values") or [])
            matched_boxes = []
            for box in boxes:
                blob = json.dumps(box, ensure_ascii=False).upper()
                matched = [k for k in self.project_keys if re.search(rf"\b{re.escape(k)}\b", blob)]
                if matched:
                    matched_boxes.append({
                        "matched_projects": matched,
                        "id": box.get("id"),
                        "name": box.get("name"),
                        "status": box.get("status"),
                        "type": box.get("type"),
                    })
            out["biggantt_boxes"] = {"total_boxes_scanned": len(boxes), "matched": matched_boxes}
        else:
            out["biggantt_boxes"] = {"status": bg_code, "note": "BigGantt REST 조회 불가 (권한/토큰 확인 필요)"}

        # 3-B. Structure 목록 (REST API)
        st_code, st_data = self._get("/rest/structure/2.0/structure")
        if st_code == 200 and isinstance(st_data, dict):
            all_structs = st_data.get("structures") or []
            matched_structs = []
            for st in all_structs:
                blob = json.dumps(st, ensure_ascii=False).upper()
                matched = [k for k in self.project_keys if re.search(rf"\b{re.escape(k)}\b", blob)]
                if matched:
                    matched_structs.append({
                        "matched_projects": matched,
                        "id": st.get("id"),
                        "name": st.get("name"),
                        "owner": st.get("owner"),
                    })
            out["structures_rest"] = {
                "total_structures_scanned": len(all_structs),
                "matched": matched_structs,
            }
        else:
            out["structures_rest"] = {"status": st_code, "note": "Structure REST 조회 불가"}

        # 4. 설치된 주요 앱 버전 확인
        pl_code, pl_data = self._get("/rest/plugins/1.0/")
        if pl_code == 200 and isinstance(pl_data, dict):
            all_keywords = {
                "jcma", "migration", "scriptrunner", "structure", "tablegrid", "idalko",
                "rich-filters", "custom-chart", "biggantt", "bigpicture", "jeditor",
                "customfieldspp", "starware", "componentwatcher", "exalate",
                "zephyr", "rtm", "easerequirements", "r4j", "automation",
            }
            for p in pl_data.get("plugins", []):
                pkey = (p.get("key") or "").lower()
                pname = (p.get("name") or "").lower()
                if any(kw in pkey or kw in pname for kw in all_keywords):
                    out["installed_plugins"].append({
                        "name": p.get("name"),
                        "key": p.get("key"),
                        "version": p.get("version"),
                        "enabled": p.get("enabled"),
                    })

        return out


# ---------------------------------------------------------------------------
# 앱 사용 여부 종합 판정 및 리포트 생성
# ---------------------------------------------------------------------------
def classify_app_from_field(field_type_key: str) -> str:
    low = (field_type_key or "").lower()
    for app_name, meta in APP_JCMA_MATRIX.items():
        if any(kw in low for kw in meta["keywords"].split(",")):
            return app_name
    return f"기타 앱 ({field_type_key.split(':')[0]})"


def build_markdown_report(project_keys: list[str], report: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append(f"# Jira DC → Cloud 이관 사전 조사 리포트 ({', '.join(project_keys)})")
    lines.append(f"- 생성 시각: {report['generated_at']}")
    lines.append(f"- DB 조회: {report['sources']['db']}")
    lines.append(f"- REST 조회: {report['sources']['rest']}")
    lines.append("")

    db = report.get("db") or {}
    rest = report.get("rest") or {}

    # 1. 프로젝트 개요
    lines.append("## 1. 프로젝트 개요")
    projects = db.get("projects")
    if isinstance(projects, list) and projects:
        lines.append("| 프로젝트 키 | 이름 | 리드 | 전체 이슈 | 아카이브 | 첨부파일 수 | 첨부 용량(MB) | 최종 수정일 |")
        lines.append("|---|---|---|---:|---:|---:|---:|---|")
        for p in projects:
            lines.append(
                f"| **{p['project_key']}** | {p.get('project_name', '')} | {p.get('project_lead', '')} "
                f"| {p.get('total_issues', 0):,} | {p.get('archived_issues', 0):,} "
                f"| {p.get('attachment_count', 0):,} | {p.get('attachment_mb', 0.0):,.2f} "
                f"| {p.get('last_issue_updated') or '-'} |"
            )
    else:
        lines.append("- DB 프로젝트 기본 정보 없음 (REST 결과 참조)")
    lines.append("")

    # 2. Permission Scheme
    lines.append("## 2. Permission Scheme (Read-Only 프리징 및 원복 대상)")
    ps_list = db.get("permission_schemes")
    if isinstance(ps_list, list) and ps_list:
        lines.append("| 프로젝트 키 | Scheme ID | Scheme 이름 | 쓰기 관련 권한 수 | 공유 프로젝트 수 | 비고 |")
        lines.append("|---|---:|---|---:|---:|---|")
        for ps in ps_list:
            shared_cnt = ps.get("shared_project_count", 0)
            note = "단독 사용" if shared_cnt <= 1 else f"공유 중 ({', '.join(ps.get('shared_projects', [])[:5])}{'...' if shared_cnt > 5 else ''})"
            lines.append(
                f"| **{ps['project_key']}** | {ps.get('scheme_id') or '-'} | {ps.get('scheme_name') or '-'} "
                f"| {ps.get('write_permissions_count', 0)} | {shared_cnt} | {note} |"
            )
    lines.append("")

    # 3. Notification Scheme
    lines.append("## 3. Notification Scheme (JCMA 누락/migrated 주의 항목)")
    ns_list = db.get("notification_schemes")
    if isinstance(ns_list, list) and ns_list:
        lines.append("| 프로젝트 키 | Scheme ID | Scheme 이름 | 전체 알림 규칙 | User CF 알림 (JCMA 미이관) | Group CF 알림 (migrated 주의) |")
        lines.append("|---|---:|---|---:|---:|---:|")
        for ns in ns_list:
            u_cnt = len(ns.get("user_custom_field_alerts") or [])
            g_cnt = len(ns.get("group_custom_field_alerts") or [])
            lines.append(
                f"| **{ns['project_key']}** | {ns.get('scheme_id') or '-'} | {ns.get('scheme_name') or '-'} "
                f"| {ns.get('notifications_count', 0)} | {u_cnt} | {g_cnt} |"
            )
    lines.append("")

    # 4. Workflow Scheme
    lines.append("## 4. Workflow Scheme 및 공용 워크플로우")
    wf_list = db.get("workflow_schemes")
    if isinstance(wf_list, list) and wf_list:
        lines.append("| 프로젝트 키 | Workflow Scheme | 이슈 타입 | Workflow | 공유 프로젝트 수 |")
        lines.append("|---|---|---|---|---:|")
        for wf in wf_list:
            shared = wf.get("workflow_shared_projects") or []
            lines.append(
                f"| **{wf['project_key']}** | {wf.get('workflow_scheme_name') or '-'} "
                f"| {wf.get('issue_type_name') or 'Default'} | {wf.get('workflow_name') or '-'} "
                f"| {len(shared)} |"
            )
    lines.append("")

    # 5. 앱 커스텀 필드 사용 현황
    lines.append("## 5. 앱 커스텀 필드 사용 현황")
    app_cfs = db.get("app_custom_fields")
    if isinstance(app_cfs, list) and app_cfs:
        lines.append("| 프로젝트 키 | 추정 앱 | JCMA 지원 | 필드 ID | 필드명 | 이슈 수 | 비고 |")
        lines.append("|---|---|---|---|---|---:|---|")
        for cf in app_cfs:
            app_name = classify_app_from_field(cf.get("field_type_key", ""))
            jcma = APP_JCMA_MATRIX.get(app_name, {}).get("jcma", "확인 필요")
            lines.append(
                f"| **{cf['project_key']}** | {app_name} | {jcma} "
                f"| customfield_{cf['customfield_id']} | {cf.get('field_name', '')} "
                f"| {cf.get('issue_count', 0):,} | {cf.get('note', '')} |"
            )
    else:
        lines.append("- 비표준(앱) 커스텀 필드 사용 내역 없음")
    lines.append("")

    # 6. JEditor
    lines.append("## 6. JEditor 사용 현황 (JCMA 미지원)")
    j_rend = db.get("jeditor_renderers")
    j_cnt = db.get("jeditor_data_counts") or {}
    j_tpl = db.get("jeditor_templates")
    lines.append(f"- JEditor Renderer 설정 항목: {len(j_rend) if isinstance(j_rend, list) else '조회 불가'}건")
    lines.append(f"- JEditor 프로젝트 템플릿 (`ao_bf4748_project_template`): {len(j_tpl) if isinstance(j_tpl, list) else '조회 불가'}건")
    if isinstance(j_cnt, dict) and "error" not in j_cnt:
        for sec in ("description", "environment", "comments", "custom_fields"):
            rows = j_cnt.get(sec) or []
            if rows:
                lines.append(f"- **{sec}**: `{json.dumps(rows, ensure_ascii=False)}`")
    lines.append("")

    # 7. 대시보드 / Rich Filter / Custom Charts / Automation / Structure / REST 앱
    lines.append("## 7. 기타 애드온 및 대시보드/필터/자동화 요약")
    rf = db.get("rich_filters")
    fd = db.get("filters_and_dashboards") if isinstance(db.get("filters_and_dashboards"), dict) else {}
    auto = db.get("automation_rules")
    st = db.get("structures")
    lines.append(f"- **Rich Filter**: {len(rf) if isinstance(rf, list) else '조회 불가'}건")
    lines.append(f"- **참조 필터 수**: {fd.get('filters_count', '조회 불가')}건")
    lines.append(f"- **참조 대시보드 수**: {fd.get('unique_dashboards_count', '조회 불가')}개 (가젯 분포: `{json.dumps(fd.get('gadget_type_counts', {}), ensure_ascii=False)}`)")
    cc_dashes = fd.get("custom_chart_dashboards") or []
    if cc_dashes:
        lines.append(f"- **Custom Chart 포함 대시보드 ({len(cc_dashes)}개)**: `{json.dumps(cc_dashes, ensure_ascii=False)}`")
    lines.append(f"- **Jira Automation 연결 룰**: {len(auto) if isinstance(auto, list) else '조회 불가'}건")
    lines.append(f"- **Structure (이름/Generator 매칭)**: {len(st) if isinstance(st, list) else '조회 불가'}건")

    if rest:
        cw = rest.get("component_watcher") or {}
        lines.append(f"- **Component Watcher (REST)**: `{json.dumps({k: (len(v) if isinstance(v, list) else v) for k, v in cw.items()}, ensure_ascii=False)}`")
        ex = rest.get("exalate_triggers")
        lines.append(f"- **Exalate Triggers (REST)**: {len(ex) if isinstance(ex, list) else ex}")
        bg = rest.get("biggantt_boxes")
        lines.append(f"- **BigGantt Boxes (REST)**: `{json.dumps(bg, ensure_ascii=False)}`")
    lines.append("")

    return "\n".join(lines)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Jira DC 프로젝트(기본: CWTRACK, UPDATECARE) Cloud 이관 사전 조사 (DB + REST API)"
    )
    parser.add_argument(
        "--projects",
        default="CWTRACK,UPDATECARE",
        help="조사할 프로젝트 키 (콤마 구분, 기본값: CWTRACK,UPDATECARE)",
    )
    parser.add_argument(
        "--env",
        choices=["ops", "stg"],
        default="ops",
        help="REST API 대상 환경 (기본값: ops)",
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="사용할 env 파일 경로 (미지정 시 ./env, ./.env, ../env 자동 탐색)",
    )
    parser.add_argument("--skip-db", action="store_true", help="MySQL DB 조회 생략")
    parser.add_argument("--skip-rest", action="store_true", help="Jira DC REST API 조회 생략")
    parser.add_argument(
        "--out-dir",
        default=".",
        help="결과 파일(JSON, MD) 저장 디렉터리 (기본값: 현재 디렉터리)",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    project_keys = [k.strip().upper() for k in args.projects.split(",") if k.strip()]
    if not project_keys:
        print("오류: --projects 에 최소 1개 이상의 프로젝트 키를 입력하세요.", file=sys.stderr)
        return 1

    base_dir = Path(__file__).resolve().parent
    env_path = load_env_file(base_dir, args.env_file)
    print(f"[설정] 대상 프로젝트: {', '.join(project_keys)}")
    print(f"[설정] env 파일: {env_path if env_path else '미발견 (시스템 환경변수 사용)'}")

    report: dict[str, Any] = {
        "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "projects": project_keys,
        "sources": {"db": "skipped", "rest": "skipped"},
        "db": None,
        "rest": None,
    }

    # 1. DB 조회
    if not args.skip_db:
        db_cfg = get_db_config()
        db_analyzer = JiraDBAnalyzer(db_cfg, project_keys)
        ok, msg = db_analyzer.connect()
        if ok:
            print(f"[DB] 연결 성공: {msg}")
            report["sources"]["db"] = f"connected ({msg})"
            try:
                report["db"] = db_analyzer.run_all()
            finally:
                db_analyzer.close()
        else:
            print(f"[DB] 건너뜀: {msg}", file=sys.stderr)
            report["sources"]["db"] = f"failed ({msg})"

    # 2. REST API 조회
    if not args.skip_rest:
        rest_cfg = get_dc_rest_config(args.env)
        rest_analyzer = JiraDCRestAnalyzer(rest_cfg, project_keys)
        ok, msg = rest_analyzer.connect()
        if ok:
            print(f"[REST] 연결 성공: {msg}")
            report["sources"]["rest"] = f"connected ({msg})"
            report["rest"] = rest_analyzer.run_all()
        else:
            print(f"[REST] 건너뜀: {msg}", file=sys.stderr)
            report["sources"]["rest"] = f"failed ({msg})"

    # 3. 결과 저장 (JSON + Markdown)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    tag = "_".join(project_keys)

    json_path = out_dir / f"analysis_{tag}_{ts}.json"
    md_path = out_dir / f"analysis_{tag}_{ts}.md"

    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md_text = build_markdown_report(project_keys, report)
    md_path.write_text(md_text, encoding="utf-8")

    print("\n" + "=" * 70)
    print(md_text)
    print("=" * 70)
    print(f"[완료] 상세 JSON 저장: {json_path}")
    print(f"[완료] 요약 MD 저장  : {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
