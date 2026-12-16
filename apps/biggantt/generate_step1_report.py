import os
import json
import re
import html
from pathlib import Path
from urllib.parse import quote
from datetime import datetime
from collections import Counter

from common_box_utils import (
    build_hierarchy_map,
    export_boxes_for_excel,
    get_hierarchy_prefix,
    load_target_projects as _load_target_projects,
    sort_boxes_by_hierarchy,
)

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__)) if __file__ else "."
TEMPLATES_DIR = Path(SCRIPT_DIR)
MIGRATION_BOX_FILE = os.path.join(SCRIPT_DIR, "migration_box.json")
BOXES_FILE = os.path.join(SCRIPT_DIR, "boxes.json")
HIERARCHY_FILE = os.path.join(SCRIPT_DIR, "hierarchy.json")
OUTPUT_HTML = os.path.join(SCRIPT_DIR, "step1_box_report.html")
LOG_FILE = os.path.join(SCRIPT_DIR, "migration_run.log")
PROJECTS_FILE = os.path.abspath(os.path.join(SCRIPT_DIR, "..", "..", "data", "projects.txt"))
ALL_BOXES_CACHE_FILE = os.path.join(SCRIPT_DIR, "all_boxes_cache.json")
TSV_EXPORT_FILE = os.path.join(SCRIPT_DIR, "exported_boxes.tsv")
CSV_EXPORT_FILE = os.path.join(SCRIPT_DIR, "exported_boxes.csv")


def load_target_projects():
    return _load_target_projects(PROJECTS_FILE)


def _load_report_css():
    return (TEMPLATES_DIR / "step1_report.css").read_text(encoding="utf-8")


def _load_report_js(embedded_boxes_json, closed_count):
    js = (TEMPLATES_DIR / "step1_report.js").read_text(encoding="utf-8")
    return (
        js.replace("__EMBEDDED_BOXES_JSON__", embedded_boxes_json)
        .replace("__CLOSED_COUNT__", str(closed_count))
    )


def sync_and_refilter_boxes():
    target_projects = load_target_projects()
    if not target_projects:
        print("ℹ️  No projects.txt found or empty. Using existing migration_box.json as-is.")
        return False, 0

    cache_source = None
    if os.path.exists(ALL_BOXES_CACHE_FILE):
        cache_source = ALL_BOXES_CACHE_FILE
    elif os.path.exists(MIGRATION_BOX_FILE):
        cache_source = MIGRATION_BOX_FILE

    if not cache_source:
        print("⚠️  No cached box json files found for re-filtering.")
        return False, len(target_projects)

    with open(cache_source, "r", encoding="utf-8") as f:
        all_cached_boxes = json.load(f)

    matched_boxes = []
    for box in all_cached_boxes:
        # Check scope validity
        is_scope_valid = box.get("is_scope_valid", True)
        scope_status = box.get("scope_status", "VALID")
        box_status = str(box.get("effective_box_status") or box.get("boxStatus") or "").upper()
        if (box_status == "CLOSED" or not is_scope_valid or
                scope_status in ("CLOSED", "EMPTY_SCOPE", "PROJECT_NOT_FOUND", "ALL_ARCHIVED")):
            continue

        box_projects = [p.upper() for p in (box.get("active_projects") or box.get("jira_projects", []))]
        matched_keys = [p for p in box_projects if p in target_projects]
        if matched_keys:
            updated_box = dict(box)
            updated_box["jira_projects"] = matched_keys
            matched_boxes.append(updated_box)

    # Update migration_box.json instantly
    with open(MIGRATION_BOX_FILE, "w", encoding="utf-8") as f:
        json.dump(matched_boxes, f, indent=2, ensure_ascii=False)

    print(f"⚡ [Fast Re-filter] Loaded {len(target_projects)} target projects from '{PROJECTS_FILE}'.")
    print(f"⚡ [Fast Re-filter] Re-filtered {len(matched_boxes)} matching boxes from cache '{os.path.basename(cache_source)}'.")
    print(f"⚡ [Fast Re-filter] Updated '{os.path.basename(MIGRATION_BOX_FILE)}' instantly (No API calls required)!")
    return True, len(target_projects)

def configured_project_references(box):
    """Keep the original Box settings visible even after migration filtering."""
    configured = box.get("configured_projects")
    if configured is None:
        configured = list(dict.fromkeys(
            (box.get("jira_projects") or []) +
            (box.get("not_found_projects") or []) +
            (box.get("archived_projects") or [])
        ))
    recorded = {str(ref.get("id")): ref for ref in box.get("scope_references", [])
                if ref.get("type") == "PROJECT"}
    missing = set(box.get("not_found_projects", []))
    archived = set(box.get("archived_projects", []))
    result = []
    for key in configured:
        ref = recorded.get(str(key))
        status = (ref.get("status") if ref else
                  "NOT_FOUND" if key in missing else
                  "ARCHIVED" if key in archived else "UNVERIFIED")
        result.append({"key": str(key), "status": status,
                       "resolved_key": ref.get("resolved_key") if ref else None})
    return result

def parse_log_file(log_path):
    """Parse migration_run.log for API failures and runtime issues if available."""
    issues = []
    if not os.path.exists(log_path):
        return issues
    
    with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
        content = f.read()

    # Look for EXECUTION ISSUE REPORT section or error logs
    issue_section = re.search(r"EXECUTION ISSUE REPORT.*?\n(=+\n|\Z)", content, re.DOTALL)
    if issue_section:
        lines = issue_section.group(0).splitlines()
        for line in lines:
            # Match lines like "1. [HTTP 404] Resource not found: ... (x2)"
            match = re.match(r"^\d+\.\s+\[(.*?)\]\s+(.*)$", line.strip())
            if match:
                cat, msg = match.groups()
                issues.append({"category": cat, "message": msg})
    
    # Fallback to direct HTTP / Network error log parsing if issue report is absent
    if not issues:
        for line in content.splitlines():
            line_str = line.strip()
            # Match explicit HTTP status errors, network failures, timeouts, exceptions
            if re.search(r"Error:\s*(4\d\d|5\d\d)|\[HTTP\s*(4\d\d|5\d\d)\]|ConnectionError|Timeout|Exception|Unauthorized|Rate limited", line_str, re.IGNORECASE):
                if not any(skip_kw in line_str for skip_kw in ["Fetching:", "Users not found (404): 0", "BigGantt URL", "BigPicture URL", "Jira Projects:"]):
                    issues.append({"category": "API_FAIL", "message": line_str})
    
    return issues

def generate_report():
    print(f"Generating Step 1 HTML Report...")
    is_refiltered, target_proj_count = sync_and_refilter_boxes()
    
    target_projects = load_target_projects()

    scanned_boxes = []
    if os.path.exists(ALL_BOXES_CACHE_FILE):
        with open(ALL_BOXES_CACHE_FILE, "r", encoding="utf-8") as f:
            scanned_boxes = json.load(f)
    elif os.path.exists(MIGRATION_BOX_FILE):
        with open(MIGRATION_BOX_FILE, "r", encoding="utf-8") as f:
            scanned_boxes = json.load(f)
    elif os.path.exists(BOXES_FILE):
        with open(BOXES_FILE, "r", encoding="utf-8") as f:
            scanned_boxes = json.load(f)

    # Filter to target boxes:
    # 1) Exclude boxes without project scope (EMPTY_SCOPE or empty projects)
    # 2) If target_projects configured, filter to boxes whose projects match target_projects
    boxes = []
    for b in scanned_boxes:
        proj_keys = [p.upper() for p in (b.get("configured_projects") or b.get("jira_projects") or [])]
        scope_st = b.get("scope_status")
        if not proj_keys or scope_st == "EMPTY_SCOPE":
            continue
        if target_projects and not any(k in target_projects for k in proj_keys):
            continue
        boxes.append(b)

    if not boxes and os.path.exists(MIGRATION_BOX_FILE):
        with open(MIGRATION_BOX_FILE, "r", encoding="utf-8") as f:
            raw_mb = json.load(f)
            boxes = [b for b in raw_mb if (b.get("jira_projects") or b.get("configured_projects")) and b.get("scope_status") != "EMPTY_SCOPE"]

    # 1. Scope, Date, Owner & JQL Validation Rules
    def is_owner_failed(box):
        email = str(box.get("owner_email", "") or "").lower()
        name = str(box.get("owner_name", "") or "").lower()
        if not email or not name:
            return True
        if "failed" in email or "failed" in name or "not found" in email or "not found" in name:
            return True
        return False

    def is_date_anomaly(box):
        start = box.get("boxStartDate")
        end = box.get("boxEndDate")
        if not start or not end:
            return True
        if "99" in end or "9999" in end: # temporary placeholder dates like 31/DEC/99
            return True
        return False

    def is_scope_anomaly(box):
        if not box.get("jira_projects") and not box.get("configured_projects"):
            return False
        if box.get("is_scope_valid") is False and str(box.get("effective_box_status") or "").upper() != "CLOSED":
            return True
        scope_st = box.get("scope_status")
        if scope_st in ("PROJECT_NOT_FOUND", "ALL_ARCHIVED", "PARTIAL_VALID",
                        "SCOPE_CHECK_FAILED", "SCOPE_FETCH_FAILED"):
            return True
        if any(ref["status"] not in ("ACTIVE", "UNVERIFIED")
               for ref in configured_project_references(box)):
            return True
        return False

    def is_jql_invalid(box):
        return box.get("jql_status") in ("INVALID", "ERROR")

    def is_jql_empty(box):
        nq = box.get("narrowing_query")
        if not nq or not str(nq).strip():
            return False
        return box.get("jql_total_matched", 0) == 0 or box.get("is_jql_empty") is True

    def is_migration_target(box):
        if str(box.get("effective_box_status") or box.get("boxStatus") or "").upper() == "CLOSED" or box.get("is_closed"):
            return False
        if is_scope_anomaly(box) or box.get("is_scope_valid") is False:
            return False
        if is_jql_empty(box):
            return False
        if is_jql_invalid(box):
            return False
        return True

    # Box Counts (Open, Closed, Migration Targets, JQL 0 results)
    closed_boxes = [b for b in boxes if str(b.get("effective_box_status") or b.get("boxStatus") or "").upper() == "CLOSED" or b.get("is_closed")]
    closed_box_count = len(closed_boxes)
    migration_boxes = [b for b in boxes if is_migration_target(b)]
    migration_box_count = len(migration_boxes)
    open_box_count = migration_box_count
    total_boxes = len(boxes)

    owner_failed_count = sum(1 for b in boxes if is_owner_failed(b))
    date_anomaly_count = sum(1 for b in boxes if is_date_anomaly(b))
    scope_anomaly_count = sum(1 for b in boxes if is_scope_anomaly(b))
    jql_invalid_count = sum(1 for b in boxes if is_jql_invalid(b))
    jql_empty_count = sum(1 for b in boxes if is_jql_empty(b))
    jql_warning_count = sum(1 for b in boxes if b.get("jql_status") == "WARNING")
    has_jql_count = sum(1 for b in boxes if b.get("narrowing_query"))
    no_project_count = 0
    # Duplicate Box Names & Deduplication Reduction Metrics
    box_names = [b.get("boxName", "").strip() for b in boxes if b.get("boxName")]
    name_counts = Counter(box_names)
    unique_box_count = len(name_counts)
    duplicate_names = {name for name, count in name_counts.items() if count > 1}
    duplicate_box_count = sum(1 for b in boxes if b.get("boxName", "").strip() in duplicate_names)
    
    reducible_count = total_boxes - unique_box_count
    reduction_rate = round((reducible_count / total_boxes * 100), 2) if total_boxes > 0 else 0.0
    remaining_rate = round((unique_box_count / total_boxes * 100), 2) if total_boxes > 0 else 0.0

    # Top duplicate breakdown
    top_duplicates = sorted(
        [{"name": name, "count": count, "reduce": count - 1} for name, count in name_counts.items() if count > 1],
        key=lambda x: x["count"],
        reverse=True
    )

    # Jira Project Distribution Statistics
    all_projects = []
    for b in boxes:
        all_projects.extend(b.get("jira_projects", []))
    
    project_counts = Counter(all_projects)
    total_project_links = len(all_projects)
    unique_projects_count = len(project_counts)
    top_projects = sorted(
        [{"key": k, "count": v, "rate": round((v / total_boxes * 100), 1) if total_boxes > 0 else 0.0} for k, v in project_counts.items()],
        key=lambda x: x["count"],
        reverse=True
    )

    # Box Type Distribution
    type_counts = Counter([str(b.get("boxType", "Unknown")) for b in boxes])

    # Parse Request Fail API issues from log
    api_issues = parse_log_file(LOG_FILE)

    # Build Top Duplicates HTML rows
    dup_table_rows = ""
    if top_duplicates:
        for item in top_duplicates:
            dup_table_rows += f"""
                <tr>
                    <td style="font-weight: 500;">{item['name']}</td>
                    <td style="text-align: center;"><span class="badge badge-warning">{item['count']}개</span></td>
                    <td style="text-align: center; color: #fcd34d; font-weight: 700;">-{item['reduce']}개</td>
                </tr>
            """
    else:
        dup_table_rows = '<tr><td colspan="3" style="text-align:center; color:var(--success); padding: 12px;">✅ 중복된 Box 이름이 없습니다.</td></tr>'

    # Build Top Projects HTML rows
    project_list_rows = ""
    if top_projects:
        for p in top_projects:
            project_list_rows += f"""
                <div class="project-item">
                    <span class="project-key-badge">{p['key']}</span>
                    <div class="project-bar-wrap">
                        <div class="project-bar-bg">
                            <div class="project-bar-fill" style="width: {p['rate']}%;"></div>
                        </div>
                    </div>
                    <span class="project-count">{p['count']}개 Box ({p['rate']}%)</span>
                </div>
            """
    else:
        project_list_rows = '<div style="color:var(--text-muted); font-size:0.8rem; padding:12px;">연동된 Jira 프로젝트가 없습니다.</div>'

    # Enhance box data with status flags and hierarchy metadata
    hierarchy_map = build_hierarchy_map(HIERARCHY_FILE)
    processed_boxes = []
    for idx, b in enumerate(boxes, 1):
        name = b.get("boxName", "").strip()
        bid_str = str(b.get("boxId", "-"))
        h_info = hierarchy_map.get(bid_str, {})

        parent_id = b.get("parentBoxId") or h_info.get("parentBoxId", "ROOT")
        if str(parent_id) == "None":
            parent_id = "ROOT"

        depth = b.get("depth")
        if depth is None:
            depth = h_info.get("depth", 0)

        prefix = b.get("hierarchy_prefix")
        if prefix is None and depth > 0:
            prefix = get_hierarchy_prefix(depth)
        elif prefix is None:
            prefix = ""

        display_name = f"{prefix}{name}"

        is_dup = name in duplicate_names
        owner_failed = is_owner_failed(b)
        date_anomaly = is_date_anomaly(b)
        no_proj = not (b.get("jira_projects") or b.get("configured_projects"))
        scope_err = is_scope_anomaly(b)
        jql_err = is_jql_invalid(b)
        jql_empty = is_jql_empty(b)
        box_st = str(b.get("effective_box_status") or b.get("boxStatus") or "").upper()
        is_closed = box_st == "CLOSED" or b.get("is_closed") is True
        is_mig = is_migration_target(b)
        
        scope_st = b.get("scope_status", "VALID")
        is_scope_valid = b.get("is_scope_valid", True if not scope_err else False)
        
        scope_label = {
            "VALID": "정상 (Active)",
            "PARTIAL_VALID": "부분 정상 (설정 참조 확인 필요)",
            "EMPTY_SCOPE": "Scope 누락 (프로젝트 없음)",
            "PROJECT_NOT_FOUND": "프로젝트 404 (Jira에 없음)",
            "ALL_ARCHIVED": "프로젝트 보관됨 (Archived)",
            "NON_PROJECT_SCOPE": "비프로젝트 Scope (Filter/Board)",
            "CLOSED": "Closed (마이그레이션 제외)"
        }.get(scope_st, scope_st)
        
        val_statuses = []
        if is_closed:
            val_statuses.append("Closed(제외)")
        if is_dup:
            val_statuses.append(f"중복({name_counts.get(name, 1)}회)")
        if scope_err:
            val_statuses.append(f"Scope이상({scope_label})")
        elif scope_st == "PARTIAL_VALID":
            val_statuses.append(f"일부404제외({len(b.get('not_found_projects', []))}개)")
        if jql_empty:
            val_statuses.append("JQL결과0건(제외)")
        elif jql_err:
            val_statuses.append("JQL오류(제외)")
        elif b.get("jql_status") == "WARNING":
            val_statuses.append("JQL경고")
        if owner_failed:
            val_statuses.append("Owner실패")
        if date_anomaly:
            val_statuses.append("날짜이상")
        overall_status = ", ".join(val_statuses) if val_statuses else "정상"

        processed_boxes.append({
            "index": idx,
            "boxId": b.get("boxId", "-"),
            "parentBoxId": parent_id,
            "depth": depth,
            "hierarchy_prefix": prefix,
            "displayName": display_name,
            "boxName": name or "(Unnamed Box)",
            "boxType": b.get("boxType", "-"),
            "boxStatus": box_st,
            "effective_box_status": box_st,
            "is_closed": is_closed,
            "is_migration_target": is_mig,
            "migration_selected": is_mig,
            "is_jql_empty": jql_empty,
            "boxStartDate": b.get("boxStartDate", "-"),
            "boxEndDate": b.get("boxEndDate", "-"),
            "owner_email": b.get("owner_email", "-"),
            "owner_name": b.get("owner_name", "-"),
            "jira_projects": b.get("jira_projects", []),
            "configured_projects": [ref["key"] for ref in configured_project_references(b)],
            "project_references": configured_project_references(b),
            "source_environment": b.get("source_environment", "STG"),
            "source_base_url": b.get("source_base_url", ""),
            "narrowing_query": b.get("narrowing_query"),
            "jql_status": b.get("jql_status", "NONE"),
            "jql_error": b.get("jql_error"),
            "jql_total_matched": b.get("jql_total_matched", 0),
            "not_found_projects": b.get("not_found_projects", []),
            "saved_filters": b.get("saved_filters", []),
            "boards": b.get("boards", []),
            "filter_reason": b.get("filter_reason"),
            "is_duplicate": is_dup,
            "duplicate_count": name_counts.get(name, 1),
            "owner_failed": owner_failed,
            "date_anomaly": date_anomaly,
            "no_project": no_proj,
            "scope_anomaly": scope_err,
            "jql_invalid": jql_err,
            "scope_status": scope_st,
            "scope_status_label": scope_label,
            "is_scope_valid": is_scope_valid,
            "validation_status": overall_status
        })

    # Sort boxes hierarchically (children appear directly under their parent in DFS tree order)
    processed_boxes = sort_boxes_by_hierarchy(processed_boxes)

    # Map parentBoxId -> direct children and descendants for tree collapse/expand
    children_map = {}
    for b in processed_boxes:
        pid = str(b.get("parentBoxId") or "ROOT")
        bid = str(b.get("boxId"))
        children_map.setdefault(pid, []).append(bid)

    def count_all_descendants(bid):
        total = 0
        for child_id in children_map.get(bid, []):
            total += 1 + count_all_descendants(child_id)
        return total

    # Re-assign 1-based sequential index and compute child counts
    for new_idx, box in enumerate(processed_boxes, 1):
        box["index"] = new_idx
        bid = str(box.get("boxId"))
        direct_children = children_map.get(bid, [])
        box["has_children"] = len(direct_children) > 0
        box["child_count"] = len(direct_children)
        box["descendant_count"] = count_all_descendants(bid)

    scope_audit_rows = ""
    scope_issue_count = 0
    for box in scanned_boxes:
        if str(box.get("effective_box_status") or box.get("boxStatus") or "").upper() == "CLOSED":
            continue
        # Exclude empty scope boxes
        if not box.get("jira_projects") and not box.get("configured_projects"):
            continue
        if box.get("scope_status") == "EMPTY_SCOPE":
            continue
        project_refs = configured_project_references(box)
        problematic = [ref for ref in project_refs if ref["status"] not in ("ACTIVE", "UNVERIFIED")]
        if not problematic and box.get("is_scope_valid", True):
            continue
        scope_issue_count += 1
        base_url = str(box.get("source_base_url") or "").rstrip("/")
        box_id = str(box.get("boxId") or "")
        box_id_html = html.escape(box_id)
        box_url = f"{base_url}/plugins/servlet/softwareplant-biggantt/#/box/{quote(box_id, safe='')}/g"
        box_link = (f'<a href="{html.escape(box_url, quote=True)}" target="_blank" rel="noopener noreferrer">{box_id_html}</a>'
                    if base_url else box_id_html)
        project_labels = ", ".join(
            f"{ref['key']} ({ref['status']}{' → ' + ref['resolved_key'] if ref.get('resolved_key') and ref['resolved_key'] != ref['key'] else ''})"
            for ref in project_refs
        ) or "확인 필요"
        scope_audit_rows += (
            f"<tr><td>{box_link}</td><td>{html.escape(str(box.get('boxName') or ''))}</td>"
            f"<td>{html.escape(project_labels)}</td>"
            f"<td>{html.escape(str(box.get('filter_reason') or box.get('scope_status') or ''))}</td></tr>"
        )
    if not scope_audit_rows:
        scope_audit_rows = '<tr><td colspan="4" style="text-align:center; color:var(--success); padding:16px;">✅ 검출된 Project 설정 이상이 없습니다.</td></tr>'

    closed_rows = ""
    closed_count = 0
    for box in scanned_boxes:
        if str(box.get("effective_box_status") or box.get("boxStatus") or "").upper() != "CLOSED":
            continue
        # Exclude empty scope boxes
        if not box.get("jira_projects") and not box.get("configured_projects"):
            continue
        if box.get("scope_status") == "EMPTY_SCOPE":
            continue
        closed_count += 1
        box_id = str(box.get("boxId") or "")
        base_url = str(box.get("source_base_url") or "").rstrip("/")
        box_link = html.escape(box_id)
        if base_url:
            url = f"{base_url}/plugins/servlet/softwareplant-biggantt/#/box/{quote(box_id, safe='')}/g"
            box_link = f'<a href="{html.escape(url, quote=True)}" target="_blank" rel="noopener noreferrer">{box_link}</a>'
        proj_str = ", ".join(box.get("configured_projects") or box.get("jira_projects") or []) or "-"
        jql_str = box.get("narrowing_query") or "-"
        jql_st = box.get("jql_status", "NONE")
        jql_badge_mini = (f'<span class="badge badge-success">정상</span>' if jql_st == "VALID"
                          else f'<span class="badge badge-danger">오류</span>' if jql_st == "INVALID"
                          else f'<span class="badge" style="background:#334155; color:var(--text-muted);">-</span>')
        closed_rows += (
            f"<tr><td>{box_link}</td>"
            f"<td>{html.escape(str(box.get('boxName') or ''))}</td>"
            f"<td>{html.escape(proj_str)}</td>"
            f"<td>{jql_badge_mini} <code style='font-size:0.75rem;'>{html.escape(jql_str)}</code></td>"
            f"<td>{html.escape(str(box.get('filter_reason') or 'Closed'))}</td></tr>"
        )
    if not closed_rows:
        closed_rows = '<tr><td colspan="5" style="text-align:center; color:var(--text-muted); padding:16px;">Closed Box가 없습니다.</td></tr>'

    # Automatically save updated TSV and CSV export files
    export_boxes_for_excel(processed_boxes, TSV_EXPORT_FILE, CSV_EXPORT_FILE)

    box_type_options = "".join(
        f'<option value="{html.escape(box_type, quote=True)}">{html.escape(box_type)}</option>'
        for box_type in sorted({str(b["boxType"]) for b in processed_boxes})
    )

    html_content = f"""<!DOCTYPE html>
<html lang="ko">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>BigGantt DC Box Export Verification Report</title>
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&family=JetBrains+Mono:wght@400;500&display=swap" rel="stylesheet">
    <style>
    {_load_report_css()}
    </style>
</head>
<body>

    <header>
        <div>
            <h1>📦 BigGantt DC Box Export Verification Report</h1>
            <div style="font-size: 0.85rem; color: var(--text-muted); margin-top: 4px;">
                <code>step1_export_dc_boxes.py</code> 실행 결과 분석 대시보드
            </div>
        </div>
        <div class="meta-info">
            <div class="meta-badge" style="color: #60a5fa;">⚡ Fast Re-filtered ({target_proj_count} Projects)</div>
            <div class="meta-badge">📅 Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}</div>
            <div class="meta-badge">🎯 Total Processed: {total_boxes} Boxes</div>
        </div>
    </header>

    <!-- Section: Box List -->
    <div class="section-title">
        <div>
            🚀 박스 이관 대상 선택 
            <span class="section-badge" id="visibleCount">{migration_box_count} / {total_boxes}</span>
        </div>
        <div class="toolbar-actions">
            <button class="btn-tool" onclick="expandAllTree()" title="모든 하위 Box 트리를 완전히 펼칩니다.">
                <span>🌳</span> <b>전체 펼치기</b>
            </button>
            <button class="btn-tool" onclick="collapseAllTree()" title="모든 하위 Box 트리를 접어 상위 Box만 표시합니다.">
                <span>📁</span> <b>전체 접기</b>
            </button>
            <button id="exportSelectedButton" class="btn-excel" disabled onclick="exportSelectedBoxesToCSV()" style="background: linear-gradient(135deg, #2563eb, #1d4ed8); border-color: #3b82f6; box-shadow: 0 2px 8px rgba(37, 99, 235, 0.4);" title="현재 체크박스로 선택된 Box들을 Step 2 마이그레이션용 CSV 파일(migration_boxes.csv)로 다운로드합니다.">
                <span>📥</span> <b>선택 Box CSV 내보내기 (Step 2용)</b> <span id="exportSelectedCount">(0개)</span>
            </button>
            <button class="btn-excel" onclick="copyToExcel()" title="엑셀에 그대로 붙여넣을 수 있는 TSV 형식으로 클립보드에 복사합니다.">
                <span>📋</span> 엑셀 복사 (TSV)
            </button>
            <button class="btn-tool" onclick="openCopyModal()" title="복사용 텍스트 창을 열어 직접 선택/복사합니다.">
                <span>📄</span> 텍스트 보기
            </button>
            <div style="display:flex; border:1px solid var(--border-color); border-radius:6px; overflow:hidden;">
                <button class="btn-tool active" id="btnViewCard" onclick="setViewMode('card')" style="border:none; border-radius:0;">📋 카드 뷰</button>
                <button class="btn-tool" id="btnViewTable" onclick="setViewMode('table')" style="border:none; border-radius:0;">📊 엑셀 표(Table) 뷰</button>
            </div>
            <button class="btn-tool" onclick="downloadBoxes('tsv')" title="현재 필터 결과를 TSV로 다운로드">📥 TSV</button>
            <button class="btn-tool" onclick="downloadBoxes('csv')" title="현재 필터 결과를 CSV로 다운로드">📥 CSV</button>
            <a href="box_scope_audit.csv" download="box_scope_audit.csv" class="btn-tool" title="선택되지 않은 Box를 포함한 Project, Filter, Board 설정 검사 결과">📥 Scope 설정 검사</a>
        </div>
    </div>

    <!-- Box ID Batch Selector Panel -->
    <div class="box-id-selector-panel">
        <div class="box-id-panel-header">
            <div>
                🎯 <b>Box ID 일괄 선택</b> 
                <span style="font-size: 0.8rem; color: var(--text-muted); margin-left: 8px;">(예: <code>1001, 1002, 1003</code> 형식이나 줄바꿈/공백으로 붙여넣으면 해당 Box가 일괄 체크됩니다)</span>
            </div>
            <div class="selection-status">
                선택된 Box: <b id="selectedCountDisplay" style="color:#60a5fa; font-size:1.15rem;">0</b> / {total_boxes}개
            </div>
        </div>
        <div class="box-id-panel-body">
            <input type="text" id="boxIdsInput" class="box-ids-input" placeholder="Box ID 입력 또는 붙여넣기 (예: 1001, 1002, 1003 또는 공백/줄바꿈 구분)..." onkeydown="if(event.key==='Enter') selectByBoxIds()">
            <button class="btn-primary-action" onclick="selectByBoxIds()">🎯 Box ID로 선택</button>
            <button class="btn-sub-action" onclick="selectMigrationTargetsOnly()">🚀 이관 대상만 선택</button>
            <button class="btn-sub-action" onclick="toggleSelectAll(true)">화면 목록 전체 선택</button>
            <button class="btn-sub-action" onclick="clearSelection()">모든 선택 해제</button>
        </div>
    </div>

    <p style="color:var(--text-muted); font-size:0.85rem; margin-bottom:16px;">
        먼저 이관 대상 Box를 체크하세요. <b>Shift + 체크박스 클릭</b>으로 마지막 클릭부터 현재 클릭까지 화면에 보이는 범위를 선택하거나 해제할 수 있습니다.
        하위 Box는 자동 선택되지 않습니다. 필터·정렬·뷰를 바꿔도 선택은 유지되며, CSV에는 숨겨진 항목을 포함해 체크된 Box만 저장됩니다.
        다운로드한 <code>migration_boxes.csv</code>를 Step 2 스크립트와 같은 폴더에 두고 사용하세요.
    </p>

    <!-- Controls & Filters Bar -->
    <div class="controls-bar">
        <div class="search-box">
            <svg viewBox="0 0 24 24"><path d="M15.5 14h-.79l-.28-.27C15.41 12.59 16 11.11 16 9.5 16 5.91 13.09 3 9.5 3S3 5.91 3 9.5 5.91 16 9.5 16c1.61 0 3.09-.59 4.23-1.57l.27.28v.79l5 4.99L20.49 19l-4.99-5zm-6 0C7.01 14 5 11.99 5 9.5S7.01 5 9.5 5 14 7.01 14 9.5 11.99 14 9.5 14z"/></svg>
            <input type="text" id="searchInput" placeholder="Box ID, Box Name, Owner, Project 키, JQL 검색..." oninput="filterBoxes()">
        </div>
        <input type="text" id="boxIdFilter" class="sort-select" placeholder="Box ID 필터" oninput="filterBoxes()" aria-label="Box ID 필터">
        <select id="boxTypeFilter" class="sort-select" onchange="filterBoxes()" aria-label="Box Type 필터">
            <option value="">전체 Box Type</option>
            {box_type_options}
        </select>
        <div class="sort-box">
            <span>🔃 정렬 기준:</span>
            <select id="sortSelect" class="sort-select" onchange="onSortSelectChange()">
                <option value="default-asc">기본 순서 (이관 대상 우선 ↑)</option>
                <option value="default-desc">기본 순서 (Closed 우선 ↓)</option>
                <option value="id-asc">Box ID (오름차순 ↑)</option>
                <option value="id-desc">Box ID (내림차순 ↓)</option>
                <option value="name-asc">Box Name (오름차순 ↑)</option>
                <option value="name-desc">Box Name (내림차순 ↓)</option>
                <option value="projects-asc">Project Keys (오름차순 ↑)</option>
                <option value="projects-desc">Project Keys (내림차순 ↓)</option>
                <option value="dup-desc">중복 컬럼 (중복 우선 ↓)</option>
                <option value="dup-asc">중복 컬럼 (정상 우선 ↑)</option>
            </select>
        </div>
        <div class="filter-buttons">
            <button class="btn-filter active" onclick="setFilter('open', this)">🚀 이관 대상 ({migration_box_count})</button>
            <button class="btn-filter" onclick="setFilter('all', this)">전체 ({total_boxes})</button>
            <button class="btn-filter" onclick="setFilter('closed', this)">🔒 Closed ({closed_box_count})</button>
            <button class="btn-filter" onclick="setFilter('jql_empty', this)">📭 JQL 0건 ({jql_empty_count})</button>
            <button class="btn-filter" onclick="setFilter('jql_err', this)">⚡ JQL 오류 ({jql_invalid_count})</button>
            <button class="btn-filter" onclick="setFilter('scope_err', this)">⚠️ Scope 이상 ({scope_anomaly_count})</button>
            <button class="btn-filter" onclick="setFilter('owner_err', this)">👤 Owner 실패 ({owner_failed_count})</button>
            <button class="btn-filter" onclick="setFilter('dup', this)">🏷️ 중복 이름 ({duplicate_box_count})</button>
            <button class="btn-filter" onclick="setFilter('date_err', this)">📅 날짜 이상 ({date_anomaly_count})</button>
        </div>
    </div>

    <!-- Box List Column Headers -->
    <div class="box-list-column-headers">
        <div style="display:flex; justify-content:center; align-items:center;">
            <input type="checkbox" id="selectAllCardHeader" onchange="toggleSelectAll(this.checked)" title="화면에 보이는 Box 전체 선택/해제" style="width:16px; height:16px; cursor:pointer;">
        </div>
        <div>Box Type</div>
        <div class="col-sortable" id="col-head-id" onclick="sortByColumn('id')">Box ID <span class="sort-icon" id="sort-icon-id">↕</span></div>
        <div class="col-sortable" id="col-head-name" onclick="sortByColumn('name')">Box Name <span class="sort-icon" id="sort-icon-name">↕</span></div>
        <div class="col-sortable" id="col-head-projects" onclick="sortByColumn('projects')">설정 Projects <span class="sort-icon" id="sort-icon-projects">↕</span></div>
        <div class="col-sortable" id="col-head-dup" onclick="sortByColumn('dup')">중복 / 상태 <span class="sort-icon" id="sort-icon-dup">↕</span></div>
        <div></div>
    </div>

    <!-- Box List Container (Thin Accordion Rows) -->
    <div class="box-list" id="boxList">
"""

    table_rows_html = ""
    for b in processed_boxes:
        issue_classes = []
        if b.get("is_closed"):
            issue_classes.append("is-closed")
        if b["jql_invalid"]:
            issue_classes.append("jql-err")
        if b["scope_anomaly"]:
            issue_classes.append("scope-err")
        elif b["owner_failed"]:
            issue_classes.append("owner-err")
        elif b["is_duplicate"]:
            issue_classes.append("has-issue")
            
        issue_class_str = " ".join(issue_classes)
        
        status_badges = []
        if b.get("is_closed"):
            status_badges.append('<span class="badge" style="background:#475569; color:#cbd5e1;">🔒 Closed</span>')
        elif b.get("is_migration_target"):
            status_badges.append('<span class="badge badge-success">🚀 이관 대상</span>')
        if b.get("is_jql_empty"):
            status_badges.append('<span class="badge badge-danger">📭 JQL 0건 (제외)</span>')
        elif b["jql_invalid"]:
            status_badges.append('<span class="badge badge-danger">⚡ JQL 오류 (제외)</span>')
        elif b["jql_status"] == "WARNING":
            status_badges.append('<span class="badge badge-warning">JQL 경고</span>')
        if b["scope_status"] == "PARTIAL_VALID":
            status_badges.append('<span class="badge badge-warning">Scope 설정 확인</span>')
        elif b["scope_anomaly"]:
            status_badges.append(f'<span class="badge badge-danger">{b["scope_status_label"]}</span>')
        if b["owner_failed"]:
            status_badges.append('<span class="badge badge-danger">Owner 실패</span>')
        if b["is_duplicate"]:
            status_badges.append(f'<span class="badge badge-warning">중복 ({b["duplicate_count"]}회)</span>')
        if not status_badges:
            status_badges.append('<span class="badge badge-success">정상</span>')
        status_badge = " ".join(status_badges)

        # JQL display info
        jql_query = b.get("narrowing_query") or ""
        jql_status = b.get("jql_status", "NONE")
        jql_error = b.get("jql_error") or ""
        if jql_status == "VALID":
            matched = b.get("jql_total_matched", 0)
            if matched == 0 and jql_query:
                jql_badge = f'<span class="badge badge-danger" title="매칭 결과 0건으로 Box에 아무 작업도 보이지 않아 이관 대상에서 제외됨">0건 (제외)</span>'
            else:
                jql_badge = f'<span class="badge badge-success">정상 ({matched}건)</span>'
        elif jql_status == "WARNING":
            matched = b.get("jql_total_matched", 0)
            if matched == 0 and jql_query:
                jql_badge = f'<span class="badge badge-danger" title="{html.escape(jql_error, quote=True)}">경고 0건 (제외)</span>'
            else:
                jql_badge = f'<span class="badge badge-warning" title="{html.escape(jql_error, quote=True)}">경고 ({matched}건)</span>'
        elif jql_status == "INVALID":
            jql_badge = f'<span class="badge badge-danger" title="{html.escape(jql_error, quote=True)}">오류 (제외)</span>'
        elif jql_status == "ERROR":
            jql_badge = f'<span class="badge badge-warning" title="{html.escape(jql_error, quote=True)}">실패</span>'
        else:
            jql_badge = '<span class="badge" style="background:#334155; color:var(--text-muted);">None</span>'

        status_labels = {
            "ACTIVE": "정상", "NOT_FOUND": "404/접근 불가", "ARCHIVED": "보관됨",
            "ERROR": "조회 실패", "KEY_CHANGED": "키 변경", "UNVERIFIED": "미검증"
        }
        projects_html = "".join(
            f'<span class="badge {"badge-project" if ref["status"] == "ACTIVE" else "badge-danger" if ref["status"] == "NOT_FOUND" else "badge-warning"}" '
            f'title="{html.escape(status_labels.get(ref["status"], ref["status"]), quote=True)}">'
            f'{html.escape(ref["key"])}'
            f'{" (" + html.escape(status_labels.get(ref["status"], ref["status"])) + ")" if ref["status"] != "ACTIVE" else ""}'
            '</span>' for ref in b["project_references"]
        ) if b["project_references"] else '<span style="color:var(--text-muted); font-size:0.75rem;">None</span>'

        gantt_url = (f"{b['source_base_url'].rstrip('/')}/plugins/servlet/"
                     f"softwareplant-biggantt/#/box/{quote(str(b['boxId']), safe='')}/g") if b['source_base_url'] else "#"
        bp_url = f"{b['source_base_url']}/secure/BigPicture.jspa?boxId={b['boxId']}#box/{b['boxId']}" if b['source_base_url'] else "#"
        box_id_text = html.escape(str(b['boxId']))
        box_id_url = (f"{b['source_base_url'].rstrip('/')}/plugins/servlet/"
                      f"softwareplant-biggantt/#/box/{quote(str(b['boxId']), safe='')}/g")
        box_id_link = (f'<a class="box-id" href="{html.escape(box_id_url, quote=True)}" '
                       f'target="_blank" rel="noopener noreferrer">{box_id_text}</a>'
                       if b['source_base_url'] else f'<span class="box-id">{box_id_text}</span>')

        dup_sort_val = b["duplicate_count"] if b["is_duplicate"] else 0

        # Scope detail strings for accordion
        jql_detail_text = f'<code style="font-size:0.75rem; color:#fcd34d;">{jql_query}</code>' if jql_query else '<span style="color:var(--text-muted);">미설정 (None)</span>'
        if jql_error:
            detail_color = 'var(--warning)' if jql_status == 'WARNING' else 'var(--danger)'
            detail_icon = '⚠️' if jql_status == 'WARNING' else '❌'
            jql_detail_text += f'<div style="color:{detail_color}; font-size:0.75rem; margin-top:4px;">{detail_icon} {html.escape(jql_error)}</div>'

        # Hierarchy formatting for Box Name
        depth = b.get("depth", 0)
        prefix = b.get("hierarchy_prefix", "")
        parent_id = b.get("parentBoxId", "ROOT")
        has_children = b.get("has_children", False)
        child_count = b.get("child_count", 0)
        descendant_count = b.get("descendant_count", 0)
        bid_str = html.escape(str(b.get("boxId", "")))

        tree_prefix_html = f'<span class="tree-prefix">{html.escape(prefix)}</span>' if prefix else ''
        parent_badge_html = f'<span class="parent-id-pill" title="상위 Box ID: {html.escape(str(parent_id))}">상위: {html.escape(str(parent_id))}</span>' if depth > 0 else ''

        if has_children:
            tree_toggle_btn = (
                f'<button type="button" class="tree-toggle-btn" data-tree-id="{bid_str}" '
                f'onclick="toggleTreeItem(\'{bid_str}\', event)" '
                f'title="하위 Box 접기/펼치기 (직속 {child_count}개, 전체 {descendant_count}개)">'
                f'<span class="tree-toggle-icon">▼</span></button>'
            )
            child_count_pill = (
                f'<span class="child-count-pill" data-tree-id="{bid_str}" '
                f'onclick="toggleTreeItem(\'{bid_str}\', event)" '
                f'title="하위 Box 총 {descendant_count}개 (직속 {child_count}개) 접기/펼치기">'
                f'하위 {descendant_count}개</span>'
            )
        else:
            tree_toggle_btn = '<span class="tree-leaf-spacer"></span>' if depth > 0 else ''
            child_count_pill = ''

        box_name_card_html = (
            f'{tree_prefix_html}{tree_toggle_btn}'
            f'<span class="box-name-text" style="font-weight: {600 if depth == 0 else 500};">{html.escape(str(b["boxName"]))}</span>'
            f'{child_count_pill}{parent_badge_html}'
        )

        box_name_table_html = (
            f'<div class="tree-table-cell">'
            f'{tree_prefix_html}{tree_toggle_btn}'
            f'<span class="box-name-text" style="font-weight: {600 if depth == 0 else 500};">{html.escape(str(b["boxName"]))}</span>'
            f'{child_count_pill}{parent_badge_html}'
            f'</div>'
        )

        html_content += f"""
        <div class="box-item {issue_class_str} {'tree-parent' if has_children else 'tree-leaf'} {'tree-child' if depth > 0 else 'tree-root'}" 
             data-id="{str(b.get('boxId', '')).lower()}" 
             data-type="{html.escape(str(b.get('boxType', '')), quote=True)}"
             data-name="{str(b.get('boxName', '')).lower()}" 
             data-owner="{str(b.get('owner_name', '')).lower()} {str(b.get('owner_email', '')).lower()}" 
             data-projects="{html.escape(' '.join(b.get('configured_projects', [])).lower(), quote=True)}"
             data-jql="{html.escape(jql_query.lower(), quote=True)}"
             data-closed="{str(b.get('is_closed', False)).lower()}"
             data-jqlempty="{str(b.get('is_jql_empty', False)).lower()}"
             data-migration="{str(b.get('is_migration_target', False)).lower()}"
             data-dup="{str(b['is_duplicate']).lower()}"
             data-ownererr="{str(b['owner_failed']).lower()}"
             data-dateerr="{str(b['date_anomaly']).lower()}"
             data-scopeerr="{str(b['scope_anomaly']).lower()}"
             data-jqlerr="{str(b['jql_invalid']).lower()}"
             data-raw-index="{b['index']}"
             data-raw-id="{b['boxId']}"
             data-raw-name="{html.escape(str(b['boxName']), quote=True)}"
             data-raw-projects="{html.escape(','.join(b.get('configured_projects', [])), quote=True)}"
             data-raw-dup="{dup_sort_val}"
             data-parent-id="{html.escape(str(parent_id))}"
             data-depth="{depth}"
             data-has-children="{'true' if has_children else 'false'}"
             data-child-count="{child_count}"
             data-descendant-count="{descendant_count}">
            
            <div class="box-header" onclick="toggleAccordion(this, event)">
                <div style="display:flex; justify-content:center; align-items:center;" onclick="event.stopPropagation()">
                    <input type="checkbox" class="box-select-checkbox" data-raw-id="{b['boxId']}" onclick="onBoxCheckboxChange(this, event)" aria-label="Box {html.escape(str(b['boxId']), quote=True)} 선택" style="width:16px; height:16px; cursor:pointer;">
                </div>
                <span class="badge badge-type">Type: {b['boxType']}</span>
                {box_id_link}
                <span class="box-name" title="{html.escape(str(b['boxName']), quote=True)}">{box_name_card_html}</span>
                <div class="projects-col">{projects_html}</div>
                <div>{status_badge}</div>
                <svg class="chevron" viewBox="0 0 24 24"><path d="M7.41 8.59L12 13.17l4.59-4.58L18 10l-6 6-6-6z"/></svg>
            </div>
            
            <div class="box-details">
                <div class="details-grid">
                    <div class="detail-group">
                        <span class="detail-label">Box ID</span>
                        <span class="detail-val">{b['boxId']}</span>
                    </div>
                    <div class="detail-group">
                        <span class="detail-label">상위 Box ID (Parent Box ID)</span>
                        <span class="detail-val">{html.escape(str(parent_id))} (Level {depth})</span>
                    </div>
                    <div class="detail-group">
                        <span class="detail-label">Box Name</span>
                        <span class="detail-val">{html.escape(str(b['boxName']))}</span>
                    </div>
                    <div class="detail-group">
                        <span class="detail-label">Box Type</span>
                        <span class="detail-val">{b['boxType']}</span>
                    </div>
                    <div class="detail-group">
                        <span class="detail-label">Start Date ~ End Date</span>
                        <span class="detail-val">{b['boxStartDate']} ~ {b['boxEndDate']}</span>
                    </div>
                    <div class="detail-group">
                        <span class="detail-label">Owner Display Name</span>
                        <span class="detail-val" style="color: {'var(--danger)' if b['owner_failed'] else 'var(--text-main)'}">{html.escape(str(b['owner_name']))}</span>
                    </div>
                    <div class="detail-group">
                        <span class="detail-label">Owner Email</span>
                        <span class="detail-val" style="color: {'var(--danger)' if b['owner_failed'] else 'var(--text-main)'}">{html.escape(str(b['owner_email']))}</span>
                    </div>
                    <div class="detail-group">
                        <span class="detail-label">Box에 설정된 Jira Projects</span>
                        <span class="detail-val">{projects_html}</span>
                    </div>
                    <div class="detail-group">
                        <span class="detail-label">이관에 사용할 활성 Projects</span>
                        <span class="detail-val">{html.escape(', '.join(b['jira_projects'])) if b['jira_projects'] else '없음'}</span>
                    </div>
                    <div class="detail-group">
                        <span class="detail-label">Scope 상태</span>
                        <span class="detail-val" style="color: {'var(--danger)' if b['scope_anomaly'] else 'var(--success)'}">
                            {b['scope_status_label']}
                        </span>
                    </div>
                    <div class="detail-group">
                        <span class="detail-label">JQL (Narrowing Query) 및 검증</span>
                        <div class="detail-val">{jql_badge} {jql_detail_text}</div>
                    </div>
                    <div class="detail-group">
                        <span class="detail-label">Scope 검사 상세</span>
                        <span class="detail-val">{html.escape(str(b.get('filter_reason') or '이상 없음'))}</span>
                    </div>
                    <div class="detail-group">
                        <span class="detail-label">Source Environment</span>
                        <span class="detail-val">{b['source_environment']}</span>
                    </div>
                </div>

                <div class="url-links">
                    <a href="{gantt_url}" target="_blank" class="btn-link">🔗 Open in BigGantt DC</a>
                    <a href="{bp_url}" target="_blank" class="btn-link">🔗 Open in BigPicture DC</a>
                </div>
            </div>
        </div>
"""
        clean_jql_cell = jql_query if len(jql_query) <= 45 else (jql_query[:42] + "...")
        if b.get("is_closed"):
            status_tag = '<span class="badge" style="background:#475569; color:#cbd5e1;">🔒 CLOSED</span>'
        elif b.get("is_migration_target"):
            status_tag = '<span class="badge badge-success">🚀 OPEN (이관)</span>'
        elif b.get("is_jql_empty"):
            status_tag = '<span class="badge badge-danger">📭 OPEN (JQL 0건 제외)</span>'
        elif b.get("jql_invalid"):
            status_tag = '<span class="badge badge-danger">⚡ OPEN (JQL 오류 제외)</span>'
        else:
            status_tag = '<span class="badge badge-warning">⚠️ OPEN (Scope 제외)</span>'
        table_rows_html += f"""
        <tr class="excel-table-row {issue_class_str} {'tree-parent' if has_children else 'tree-leaf'} {'tree-child' if depth > 0 else 'tree-root'}"
            data-id="{str(b.get('boxId', '')).lower()}"
            data-type="{html.escape(str(b.get('boxType', '')), quote=True)}"
            data-name="{str(b.get('boxName', '')).lower()}"
            data-owner="{str(b.get('owner_name', '')).lower()} {str(b.get('owner_email', '')).lower()}"
            data-projects="{html.escape(' '.join(b.get('configured_projects', [])).lower(), quote=True)}"
            data-jql="{html.escape(jql_query.lower(), quote=True)}"
            data-closed="{str(b.get('is_closed', False)).lower()}"
            data-jqlempty="{str(b.get('is_jql_empty', False)).lower()}"
            data-migration="{str(b.get('is_migration_target', False)).lower()}"
            data-dup="{str(b['is_duplicate']).lower()}"
            data-ownererr="{str(b['owner_failed']).lower()}"
            data-dateerr="{str(b['date_anomaly']).lower()}"
            data-scopeerr="{str(b['scope_anomaly']).lower()}"
            data-jqlerr="{str(b['jql_invalid']).lower()}"
            data-raw-index="{b['index']}"
            data-raw-id="{b['boxId']}"
            data-raw-name="{html.escape(str(b['boxName']), quote=True)}"
            data-raw-projects="{html.escape(','.join(b.get('configured_projects', [])), quote=True)}"
            data-raw-dup="{dup_sort_val}"
            data-parent-id="{html.escape(str(parent_id))}"
            data-depth="{depth}"
            data-has-children="{'true' if has_children else 'false'}"
            data-child-count="{child_count}"
            data-descendant-count="{descendant_count}">
            <td style="text-align: center;">
                <input type="checkbox" class="box-select-checkbox" data-raw-id="{b['boxId']}" onclick="onBoxCheckboxChange(this, event)" aria-label="Box {html.escape(str(b['boxId']), quote=True)} 선택" style="width:16px; height:16px; cursor:pointer;">
            </td>
            <td style="text-align: center; color: var(--text-muted);">{b['index']}</td>
            <td>{box_id_link}</td>
            <td style="font-weight: 500;" title="{html.escape(str(b['boxName']), quote=True)}">{box_name_table_html}</td>
            <td><span class="badge badge-type">{html.escape(str(b['boxType']))}</span></td>
            <td style="text-align: center;">{status_tag}</td>
            <td>{b['boxStartDate']}</td>
            <td>{b['boxEndDate']}</td>
            <td style="color: {'var(--danger)' if b['owner_failed'] else 'inherit'};">{html.escape(str(b['owner_name']))}</td>
            <td style="color: {'var(--danger)' if b['owner_failed'] else 'var(--text-muted)'}; font-size:0.75rem;">{html.escape(str(b['owner_email']))}</td>
            <td>{projects_html}</td>
            <td><span class="badge {'badge-warning' if b['scope_status'] == 'PARTIAL_VALID' else 'badge-danger' if b['scope_anomaly'] else 'badge-success'}">{b['scope_status_label']}</span></td>
            <td title="{html.escape(jql_query, quote=True)}"><code style="font-size:0.725rem;">{html.escape(clean_jql_cell or '-')}</code></td>
            <td>{jql_badge}</td>
            <td>{status_badge}</td>
            <td style="text-align: center;"><a href="{gantt_url}" target="_blank" class="btn-tool" style="padding: 2px 8px; font-size: 0.75rem;">열기 🔗</a></td>
            <td style="text-align: center;"><a href="{bp_url}" target="_blank" class="btn-tool" style="padding: 2px 8px; font-size: 0.75rem;">열기 🔗</a></td>
        </tr>
"""

    embedded_boxes_json = json.dumps(processed_boxes, ensure_ascii=False).replace("<", "\\u003c")

    html_content += f"""
    </div>

    <!-- Box Table Container (Excel-like Full Table View) -->
    <div class="excel-table-container" id="boxTableContainer" style="display: none;">
        <table class="excel-table" id="excelDataTable">
            <thead>
                <tr>
                    <th style="width: 40px; text-align: center;">
                        <input type="checkbox" id="selectAllHeader" onchange="toggleSelectAll(this.checked)" title="화면에 보이는 Box 전체 선택/해제" style="width:16px; height:16px; cursor:pointer;">
                    </th>
                    <th style="width: 50px; text-align: center;">No</th>
                    <th style="width: 100px;">Box ID</th>
                    <th style="min-width: 260px;" title="부모-자식 계층 구조 (│  ⎿  )">Box Name (계층 구조)</th>
                    <th style="width: 120px;">Box Type</th>
                    <th style="width: 100px; text-align: center;">상태</th>
                    <th style="width: 110px;">시작일</th>
                    <th style="width: 110px;">종료일</th>
                    <th style="width: 120px;">Owner Name</th>
                    <th style="width: 180px;">Owner Email</th>
                    <th style="min-width: 160px;">설정된 Jira Projects</th>
                    <th style="width: 130px;">Scope 상태</th>
                    <th style="min-width: 160px;">JQL (Narrowing Query)</th>
                    <th style="width: 110px;">JQL 상태</th>
                    <th style="width: 130px;">검증 상태</th>
                    <th style="width: 90px; text-align: center;">BigGantt</th>
                    <th style="width: 90px; text-align: center;">BigPicture</th>
                </tr>
            </thead>
            <tbody id="tableBody">
                {table_rows_html}
            </tbody>
        </table>
    </div>

    <!-- KPI Summary Stats -->
    <div class="stats-grid">
        <div class="stat-card blue">
            <div class="stat-label">전체 대상 Box 개수</div>
            <div class="stat-value">{total_boxes}</div>
            <div class="stat-desc">검증 대상 전체 Box (projects.txt 일치)</div>
        </div>
        <div class="stat-card {'blue' if migration_box_count > 0 else 'amber'}">
            <div class="stat-label">🚀 이관 대상 Box</div>
            <div class="stat-value">{migration_box_count}</div>
            <div class="stat-desc">정상 이관 대상 (Closed/JQL0건/Scope오류 제외)</div>
        </div>
        <div class="stat-card {'amber' if closed_box_count > 0 else 'blue'}">
            <div class="stat-label">🔒 Closed Box</div>
            <div class="stat-value">{closed_box_count}</div>
            <div class="stat-desc">종료 상태 (마이그레이션 제외)</div>
        </div>
        <div class="stat-card {'red' if jql_empty_count > 0 else 'blue'}">
            <div class="stat-label">📭 JQL 0건 (내용없음) Box</div>
            <div class="stat-value">{jql_empty_count}</div>
            <div class="stat-desc">JQL 검색 결과 0건 (마이그레이션 제외)</div>
        </div>
        <div class="stat-card {'red' if jql_invalid_count > 0 else 'blue'}">
            <div class="stat-label">⚡ JQL 오류 Box</div>
            <div class="stat-value">{jql_invalid_count}</div>
            <div class="stat-desc">총 {has_jql_count}개 JQL 중 오류 {jql_invalid_count}개 / 경고 {jql_warning_count}개</div>
        </div>
        <div class="stat-card {'red' if scope_anomaly_count > 0 else 'blue'}">
            <div class="stat-label">⚠️ Scope 이상 Box</div>
            <div class="stat-value">{scope_anomaly_count}</div>
            <div class="stat-desc">연동 프로젝트 404 Not Found / 보관됨</div>
        </div>
        <div class="stat-card red">
            <div class="stat-label">👤 Owner 조회 실패 Box</div>
            <div class="stat-value">{owner_failed_count}</div>
            <div class="stat-desc">Jira API 사용자 조회가 안 됨</div>
        </div>
        <div class="stat-card amber">
            <div class="stat-label">중복된 이름 Box</div>
            <div class="stat-value">{duplicate_box_count}</div>
            <div class="stat-desc">{len(top_duplicates)}개 명칭에 {duplicate_box_count}개 Box 포함</div>
        </div>
        <div class="stat-card cyan">
            <div class="stat-label">날짜 미설정 / 이상 Box</div>
            <div class="stat-value">{date_anomaly_count}</div>
            <div class="stat-desc">시작일/종료일 누락 또는 임시날짜</div>
        </div>
    </div>

    <!-- Analytics Dashboard: Deduplication Reduction & Jira Project Distribution -->
    <div class="analytics-grid">
        <!-- Card 1: 중복 박스 제거 감축 효과 분석 -->
        <div class="analytics-card">
            <div class="analytics-header">
                <span class="analytics-icon">✂️</span>
                <div>
                    <h3>중복 Box 제거 시 정제/감축 효과 분석</h3>
                    <p>동일 박스 이름을 1개로 통합할 경우의 리소스 절감 지표</p>
                </div>
            </div>
            
            <div class="reduction-summary">
                <div class="reduction-metric">
                    <span class="metric-num">{unique_box_count}개</span>
                    <span class="metric-lbl">유니크 Box ({remaining_rate}%)</span>
                </div>
                <div class="reduction-arrow">➔</div>
                <div class="reduction-metric highlight">
                    <span class="metric-num">-{reducible_count}개</span>
                    <span class="metric-lbl">감축 가능 Box ({reduction_rate}%)</span>
                </div>
            </div>

            <div class="progress-bar-container">
                <div class="progress-bar-bg">
                    <div class="progress-bar-fill green" style="width: {remaining_rate}%;" title="유니크 Box {remaining_rate}%"></div>
                    <div class="progress-bar-fill amber" style="width: {reduction_rate}%;" title="감축 가능 Box {reduction_rate}%"></div>
                </div>
                <div class="progress-bar-legend">
                    <span><span class="dot green"></span> 유니크 Box ({unique_box_count}개 / {remaining_rate}%)</span>
                    <span><span class="dot amber"></span> 감축 대상 중복 Box ({reducible_count}개 / {reduction_rate}%)</span>
                </div>
            </div>

            <div class="sub-table-title">🔥 주요 중복 Box 명칭 및 감축 수 Top List</div>
            <div class="table-scroll">
                <table class="dup-table">
                    <thead>
                        <tr>
                            <th>중복 Box 이름</th>
                            <th style="width: 80px; text-align: center;">현재 수</th>
                            <th style="width: 90px; text-align: center;">감축 수</th>
                        </tr>
                    </thead>
                    <tbody>
                        {dup_table_rows}
                    </tbody>
                </table>
            </div>
        </div>

        <!-- Card 2: 주요 연동 Jira Projects 분포 -->
        <div class="analytics-card">
            <div class="analytics-header">
                <span class="analytics-icon">📂</span>
                <div>
                    <h3>주요 연동 Jira Projects 분포</h3>
                    <p>Box Scope에 연결된 Jira 프로젝트 통계 ({unique_projects_count}개 키, 총 {total_project_links}개 매핑)</p>
                </div>
            </div>

            <div class="project-list-container">
                {project_list_rows}
            </div>
        </div>
    </div>

    <!-- Recommendations Section -->
    <div class="recommendation-box">
        <div class="recommendation-header">
            💡 마이그레이션 품질 향상을 위한 추가 권장 검증 항목
        </div>
        <div class="recommendation-list">
            <div>• <b>Box Type 분포 검증:</b> Type별(Program, Sub-program, Agile) 매핑 적절성 확인</div>
            <div>• <b>연동 Projects 및 Scope 검증:</b> 404 미존재 또는 보관된(Archived) 프로젝트 참조 여부 점검</div>
            <div>• <b>JQL(Narrow down) 유효성:</b> 문법 오류 또는 미존재 필드를 참조하는 JQL({jql_invalid_count}건) 사전 점검/수정 필요</div>
            <div>• <b>기간(Start/End Date) 임시값 점검:</b> 2099년/9999년 등 임시 종료일 설정 여부 확인</div>
            <div>• <b>부모-자식 계층 구조(Hierarchy):</b> Cloud 이관 후 상위/하위 관계 보존 여부 검증</div>
        </div>
    </div>

    <div class="fail-api-section">
        <h2>⚠️ Scope 설정 확인 필요 Box ({scope_issue_count})</h2>
        <p style="color:var(--text-muted); margin-bottom:12px;">설정된 Project 전체와 조회 상태를 표시합니다. 이관 대상에서 제외된 Box도 포함됩니다.</p>
        <table class="fail-table">
            <thead><tr><th>Box ID</th><th>Box Name</th><th>설정된 Projects (조회 상태)</th><th>Scope 상세</th></tr></thead>
            <tbody>{scope_audit_rows}</tbody>
        </table>
    </div>

    <div class="fail-api-section collapsible-section" id="closedBoxSection">
        <div class="collapsible-header" onclick="toggleClosedBoxSection()">
            <div style="display:flex; align-items:center; gap:10px;">
                <span class="collapsible-icon" id="closedBoxToggleIcon">▶</span>
                <h2 style="margin-bottom:0;">🔒 Closed Box — projects.txt 연동 Box ({closed_count})</h2>
                <span class="badge" style="background:#334155; color:#94a3b8;">제외 대상</span>
            </div>
            <button type="button" class="btn-tool" id="btnToggleClosed" onclick="toggleClosedBoxSection(); event.stopPropagation();">
                <span id="btnToggleClosedText">펼치기 ▼ ({closed_count}개)</span>
            </button>
        </div>
        <div id="closedBoxContent" style="display: none; margin-top: 14px;">
            <p style="color:var(--text-muted); margin-bottom:12px;">projects.txt에 포함된 프로젝트가 연결되어 있으나, Closed 상태로 마이그레이션 대상에서 제외된 Box 목록입니다.</p>
            <table class="fail-table">
                <thead><tr><th>Box ID</th><th>Box Name</th><th>연동 Projects</th><th>JQL 설정 / 상태</th><th>상태 상세</th></tr></thead>
                <tbody>{closed_rows}</tbody>
            </table>
        </div>
    </div>

    <!-- Toast Notification -->
    <div id="toast" class="toast"></div>

    <!-- Copy Modal -->
    <div id="copyModal" class="modal-overlay">
        <div class="modal-content">
            <div class="modal-header">
                <h3 style="display:flex; align-items:center; gap:8px;">📋 엑셀 복사용 데이터 (TSV)</h3>
                <span class="modal-close" onclick="closeCopyModal()">&times;</span>
            </div>
            <p style="font-size:0.825rem; color:var(--text-muted); margin-bottom:12px;">
                아래 영역의 텍스트를 복사(Ctrl+C)하여 엑셀(Excel) 시트에 붙여넣기(Ctrl+V) 하시면 각 셀에 정렬되어 입력됩니다.
            </p>
            <textarea id="copyTextarea" readonly style="width:100%; height:280px; background:#0f172a; color:#f8fafc; border:1px solid var(--border-color); border-radius:6px; padding:10px; font-family:'JetBrains Mono', monospace; font-size:0.75rem; line-height:1.4; outline:none;"></textarea>
            <div style="display:flex; justify-content:flex-end; gap:8px; margin-top:14px;">
                <button class="btn-excel" onclick="copyFromModalTextarea()">선택 영역 클립보드 복사</button>
                <button class="btn-filter" onclick="closeCopyModal()">닫기</button>
            </div>
        </div>
    </div>

    <!-- Section: Request Fail API Log / Issues -->
    <div class="fail-api-section">
        <h2>⚠️ Request Fail API & Runtime Issue Log</h2>
"""

    if api_issues:
        html_content += """
        <table class="fail-table">
            <thead>
                <tr>
                    <th style="width: 30px;">#</th>
                    <th style="width: 180px;">Category</th>
                    <th>Error Message / Failed Target URL</th>
                </tr>
            </thead>
            <tbody>
"""
        for idx, issue in enumerate(api_issues, 1):
            html_content += f"""
                <tr>
                    <td>{idx}</td>
                    <td><span class="badge badge-danger">{issue['category']}</span></td>
                    <td style="font-family: 'JetBrains Mono', monospace; font-size: 0.8rem;">{issue['message']}</td>
                </tr>
"""
        html_content += """
            </tbody>
        </table>
"""
    else:
        html_content += """
        <div class="no-failures">
            ✅ 모든 API 요청 및 데이터 수집 과정에서 Request Fail 오류가 발생하지 않았습니다.
        </div>
"""

    html_content += rf"""
    </div>

    <script>
    {_load_report_js(embedded_boxes_json, closed_count)}
    </script>

</body>
</html>
"""

    with open(OUTPUT_HTML, "w", encoding="utf-8") as f:
        f.write(html_content)

    print(f"✅ Report successfully generated at: {OUTPUT_HTML}")
    return OUTPUT_HTML

if __name__ == "__main__":
    generate_report()
