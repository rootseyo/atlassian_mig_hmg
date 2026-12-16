"""Shared Box hierarchy, target project loading, and Excel/CSV/TSV export helpers."""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Set, Union
from urllib.parse import quote

from common_config import PROJECTS_FILE

SCOPE_STATUS_LABELS: Dict[str, str] = {
    "VALID": "정상 (Active)",
    "PARTIAL_VALID": "부분 정상 (일부 404 제외)",
    "EMPTY_SCOPE": "Scope 누락 (프로젝트 없음)",
    "PROJECT_NOT_FOUND": "프로젝트 404 (Jira에 없음)",
    "ALL_ARCHIVED": "프로젝트 보관됨 (Archived)",
    "NON_PROJECT_SCOPE": "비프로젝트 Scope (Filter/Board)",
}

EXCEL_HEADERS: List[str] = [
    "순번", "Box ID", "Box Name", "Box Type", "Box 상태 (Status)",
    "시작일 (Start Date)", "종료일 (End Date)",
    "소유자 (Owner Name)", "소유자 이메일 (Owner Email)",
    "연동 Jira 프로젝트 (Jira Projects)", "Scope 상태 (Scope Status)",
    "JQL 설정 (Narrowing Query)", "JQL 검증 상태 (JQL Status)",
    "검증 상세 / 비고 (Validation Detail)",
    "BigGantt DC URL", "BigPicture DC URL",
    "상위 Box ID (Parent Box ID)", "계층 레벨 (Depth)",
]


def get_hierarchy_prefix(depth: int) -> str:
    """Return a visual tree prefix for hierarchy display (e.g. '│  ⎿  ')."""
    if depth <= 0:
        return ""
    if depth == 1:
        return "│  ⎿  "
    return ("│  " * (depth - 1)) + "│  ⎿  "


def load_target_projects(projects_file: Union[str, Path] = PROJECTS_FILE) -> Set[str]:
    """Load upper-cased Jira project keys from projects.txt."""
    path = Path(projects_file)
    if not path.is_file():
        return set()
    with path.open("r", encoding="utf-8") as f:
        return {line.strip().upper() for line in f if line.strip()}


def build_hierarchy_map(hierarchy_file: Union[str, Path]) -> Dict[str, Dict[str, object]]:
    """
    Parse hierarchy.json and build a mapping of boxId -> {parentBoxId, depth}.
    Used as fallback when cached boxes do not have hierarchy metadata.
    """
    if not os.path.exists(hierarchy_file):
        return {}
    try:
        with open(hierarchy_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            cargo = data
        elif isinstance(data, dict):
            cargo = data.get("cargo", data)
        else:
            cargo = {}

        hierarchy_map: Dict[str, Dict[str, object]] = {}

        def traverse(node, parent_id="ROOT", depth=0):
            if isinstance(node, list):
                for item in node:
                    traverse(item, parent_id=parent_id, depth=depth)
                return
            if not isinstance(node, dict):
                return
            b_id = str(node.get("boxId") or "")
            if b_id.upper() == "ROOT":
                for child in node.get("boxChildren") or []:
                    traverse(child, parent_id="ROOT", depth=0)
                return
            if b_id:
                eff_parent = str(parent_id or "ROOT")
                if eff_parent == "None":
                    eff_parent = "ROOT"
                hierarchy_map[b_id] = {
                    "parentBoxId": eff_parent,
                    "depth": depth,
                }
            for child in node.get("boxChildren") or []:
                traverse(child, parent_id=b_id, depth=depth + 1)

        traverse(cargo)
        return hierarchy_map
    except Exception as exc:
        print(f"Warning: Failed to parse hierarchy.json for hierarchy map: {exc}")
        return {}


def sort_boxes_by_hierarchy(boxes: List[dict]) -> List[dict]:
    """
    Sort boxes so children appear directly under their parent in DFS order.
    Root boxes are prioritized by migration status while preserving tree coherence.
    """
    box_by_id = {str(b.get("boxId")): b for b in boxes if b.get("boxId") is not None}
    children_by_parent: Dict[str, List[dict]] = {}
    roots: List[dict] = []

    for b in boxes:
        bid = str(b.get("boxId"))
        pid = str(b.get("parentBoxId") or "ROOT")
        if pid == "ROOT" or pid not in box_by_id or pid == bid:
            roots.append(b)
        else:
            children_by_parent.setdefault(pid, []).append(b)

    def root_sort_key(box: dict):
        if box.get("is_migration_target"):
            tier = 0
        elif not box.get("is_closed"):
            tier = 1
        else:
            tier = 2
        raw_id = box.get("boxId", "")
        try:
            num_id = int(raw_id)
        except (ValueError, TypeError):
            num_id = float("inf")
        return (tier, num_id, str(raw_id))

    roots.sort(key=root_sort_key)

    ordered: List[dict] = []

    def dfs(box: dict):
        ordered.append(box)
        bid = str(box.get("boxId"))
        for child in children_by_parent.get(bid, []):
            dfs(child)

    for root in roots:
        dfs(root)

    seen_ids = {str(b.get("boxId")) for b in ordered}
    for b in boxes:
        if str(b.get("boxId")) not in seen_ids:
            ordered.append(b)
            seen_ids.add(str(b.get("boxId")))

    return ordered


def _format_jql_status_label(box: dict) -> str:
    jql_status = box.get("jql_status", "NONE")
    jql_error = box.get("jql_error")
    if jql_status == "VALID":
        total_issues = box.get("jql_total_matched", 0)
        if total_issues == 0 and box.get("narrowing_query"):
            return "정상 (Matched: 0건 - 제외)"
        return f"정상 (Matched: {total_issues}건)"
    if jql_status == "WARNING":
        total_issues = box.get("jql_total_matched", 0)
        if total_issues == 0 and box.get("narrowing_query"):
            return f"경고: 0건 Matched (제외) - {jql_error}" if jql_error else "경고 (0건 Matched - 제외)"
        return f"경고: {jql_error}" if jql_error else "JQL 검증 경고"
    if jql_status == "INVALID":
        return f"오류: {jql_error}" if jql_error else "문법/필드 오류"
    if jql_status == "ERROR":
        return f"검증실패: {jql_error}"
    return "미설정 (None)"


def _format_box_status_label(box: dict, scope_label: str) -> str:
    box_st = str(box.get("effective_box_status") or box.get("boxStatus") or "-").upper()
    is_jql_empty = box.get("is_jql_empty") or (
        bool(box.get("narrowing_query") and str(box.get("narrowing_query")).strip())
        and box.get("jql_total_matched", 0) == 0
    )
    if box_st == "CLOSED":
        return "CLOSED (제외)"
    if not box.get("is_scope_valid", True):
        return f"OPEN ({scope_label} 제외)"
    if is_jql_empty:
        return "OPEN (JQL 0건 제외)"
    if box.get("jql_status") in ("INVALID", "ERROR"):
        return "OPEN (JQL 오류 제외)"
    if box.get("migration_selected", True):
        return "OPEN (이관 대상)"
    return f"OPEN ({scope_label} 제외)"


def _clean_cell(value: object) -> str:
    return str(value).replace("\t", " ").replace("\r", "").replace("\n", " ")


def export_boxes_for_excel(
    boxes: Iterable[dict],
    tsv_path: Union[str, Path],
    csv_path: Union[str, Path],
    default_base_url: str = "",
    logger: Optional[Callable[[str], None]] = print,
) -> None:
    """Export the box list into Excel-friendly TSV and CSV (UTF-8 with BOM) files."""
    rows: List[List[str]] = []
    for idx, b in enumerate(boxes, 1):
        box_id = b.get("boxId", "")
        parent_id = b.get("parentBoxId") or "ROOT"
        depth = b.get("depth", 0)
        prefix = b.get("hierarchy_prefix")
        if prefix is None and depth > 0:
            prefix = get_hierarchy_prefix(depth)
        raw_name = str(b.get("boxName", "") or "")
        display_name = f"{prefix}{raw_name}" if prefix else raw_name

        base_url = b.get("source_base_url") or default_base_url or ""
        gantt_url = (
            f"{base_url.rstrip('/')}/plugins/servlet/softwareplant-biggantt/#/box/{quote(str(box_id), safe='')}/g"
            if base_url and box_id
            else ""
        )
        bp_url = (
            f"{base_url.rstrip('/')}/secure/BigPicture.jspa?boxId={box_id}#box/{box_id}"
            if base_url and box_id
            else ""
        )

        scope_status = b.get("scope_status", "VALID" if b.get("jira_projects") else "EMPTY_SCOPE")
        scope_label = SCOPE_STATUS_LABELS.get(scope_status, scope_status)
        status_label = _format_box_status_label(b, scope_label)
        jql_query = b.get("narrowing_query") or "-"
        jql_status = b.get("jql_status", "NONE")
        jql_error = b.get("jql_error")
        jql_status_label = _format_jql_status_label(b)

        validation_detail = b.get("filter_reason") or b.get("validation_status") or "정상"
        if b.get("not_found_projects"):
            validation_detail += f" [제외된 404 프로젝트: {', '.join(b['not_found_projects'])}]"
        if jql_status == "INVALID":
            validation_detail += f" [JQL 오류: {jql_error}]"

        rows.append([
            str(b.get("index") or idx),
            str(box_id),
            _clean_cell(display_name),
            str(b.get("boxType", "") or "-"),
            status_label,
            str(b.get("boxStartDate", "") or "-"),
            str(b.get("boxEndDate", "") or "-"),
            str(b.get("owner_name", "") or "-"),
            str(b.get("owner_email", "") or "-"),
            ", ".join(b.get("jira_projects", [])),
            scope_label,
            _clean_cell(jql_query),
            jql_status_label,
            _clean_cell(validation_detail),
            gantt_url,
            bp_url,
            str(parent_id),
            str(depth),
        ])

    try:
        with open(tsv_path, "w", encoding="utf-8-sig") as f:
            f.write("\t".join(EXCEL_HEADERS) + "\n")
            for row in rows:
                f.write("\t".join(row) + "\n")
        if logger:
            logger(f"Saved Excel-compatible TSV export to: {tsv_path}")
    except Exception as exc:
        if logger:
            logger(f"Failed to save TSV export: {exc}")

    try:
        with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(EXCEL_HEADERS)
            writer.writerows(rows)
        if logger:
            logger(f"Saved Excel-compatible CSV export to: {csv_path}")
    except Exception as exc:
        if logger:
            logger(f"Failed to save CSV export: {exc}")
