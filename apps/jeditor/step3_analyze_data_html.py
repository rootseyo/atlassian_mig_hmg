#!/usr/bin/env python3
import sys
import os
import re
import html
import time
import json
import argparse
from collections import defaultdict, Counter

from common_utils import format_size

# ---------------------------------------------------------------------------
# 멘션 검사: DC 원문의 사용자 멘션은 Cloud 로 옮길 때 accountId 멘션으로 바뀌지 않는다 (글자/DC 링크로 남음).
# 어느 이슈·댓글에 멘션이 있는지 미리 파악하기 위한 검사.
# ---------------------------------------------------------------------------
MENTION_KINDS = {
    # Jira wiki 원문: [~username], [~accountid:xxxx]
    "wiki [~user]": re.compile(r"\[~(?:accountid:)?([^\]\s|]+)\]", re.I),
    # 렌더된 HTML / JEditor: <a href=".../secure/ViewProfile.jspa?name=username">
    "프로필 링크": re.compile(r"/secure/ViewProfile\.jspa\?name=([^\"'&\s<>]+)", re.I),
    # <a class="user-hover" rel="username"> / data-username="username"
    "user-hover": re.compile(
        r"<a\b(?=[^>]*\buser-hover\b)[^>]*?\b(?:rel|data-username)\s*=\s*[\"']([^\"']+)[\"']", re.I),
}
_MENTION_HINTS = ("[~", "&#91;~", "viewprofile.jspa", "user-hover")
MENTION_LIST_LIMIT = 500   # 대시보드에 싣는 멘션 행 수 상한 (전체 목록은 CSV)


def find_mentions(content):
    """본문/댓글 원문에서 멘션된 사용자를 찾는다. {종류: {사용자, ...}} (없으면 빈 dict)."""
    if not content:
        return {}
    lowered = content.lower()
    if not any(hint in lowered for hint in _MENTION_HINTS):
        return {}
    text = html.unescape(content)
    found = {}
    for kind, pattern in MENTION_KINDS.items():
        users = {html.unescape(m.group(1)).strip() for m in pattern.finditer(text)}
        users.discard("")
        if users:
            found[kind] = users
    return found


class MentionStats:
    """멘션 집계: 멘션이 있는 행/이슈 수, 프로젝트별·종류별·사용자별 건수, 행 목록."""

    def __init__(self, source):
        self.source = source            # '본문' / '댓글'
        self.rows = 0
        self.issues = set()
        self.projects = defaultdict(set)
        self.kinds = Counter()
        self.users = Counter()
        self.items = []

    def add(self, row, project, issue, where):
        found = find_mentions(row.get("content") or "")
        if not found:
            return
        users = sorted(set().union(*found.values()))
        self.rows += 1
        self.issues.add(issue)
        self.projects[project].add(issue)
        for kind in found:
            self.kinds[kind] += 1
        self.users.update(users)
        self.items.append({"source": self.source, "project": project, "issue": issue, "where": where,
                           "kinds": sorted(found), "users": users})

    def to_dict(self):
        return {
            "rows": self.rows,
            "issues": len(self.issues),
            "projects": [{"key": k, "issues": len(v)} for k, v in
                         sorted(self.projects.items(), key=lambda x: (-len(x[1]), x[0]))],
            "kinds": dict(self.kinds.most_common()),
            "users": [{"user": u, "count": c} for u, c in self.users.most_common(TOP_N)],
            "user_count": len(self.users),
            "items": self.items[:MENTION_LIST_LIMIT],
            "items_total": len(self.items),
            "all_items": self.items,
        }


def mention_report_lines(mentions, label):
    lines = ["-" * 80, f"[{label} 멘션 검사] (Cloud 이관 시 accountId 멘션으로 바뀌지 않으므로 확인 필요)", "-" * 80]
    if not mentions["rows"]:
        return lines + ["  멘션 없음", ""]
    lines.append(f"  멘션 있는 {label} : {mentions['rows']:,} 건 / 이슈 {mentions['issues']:,} 개 / "
                 f"멘션된 사용자 {mentions['user_count']:,} 명")
    lines.append("  종류별: " + ", ".join(f"{k} {v:,}건" for k, v in mentions["kinds"].items()))
    lines.append("  프로젝트별 이슈 수: " + ", ".join(f"{p['key']} {p['issues']:,}" for p in mentions["projects"]))
    lines.append(f"  멘션 많이 된 사용자 상위 {TOP_N}:")
    lines.extend(f"    {i:>2}. {u['user']:<30}: {u['count']:,} 건" for i, u in enumerate(mentions["users"], 1))
    lines.append(f"  멘션 있는 {label} (최대 {TOP_N}건 표시, 전체는 CSV):")
    lines.extend(f"    - {m['issue']:<20} {m['where']:<20} {', '.join(m['users'])}" for m in mentions["all_items"][:TOP_N])
    lines.append("")
    return lines


def write_mentions_csv(path, *mention_sets):
    """멘션 있는 행 전체 목록을 CSV 로 저장 (엑셀에서 바로 열리게 UTF-8 BOM)."""
    import csv
    items = [item for mentions in mention_sets if mentions for item in mentions["all_items"]]
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["구분", "프로젝트", "이슈", "필드/댓글", "멘션 종류", "멘션된 사용자"])
        for m in items:
            writer.writerow([m["source"], m["project"], m["issue"], m["where"], " / ".join(m["kinds"]), ", ".join(m["users"])])
    print(f"[INFO] 멘션 목록 {len(items):,}건을 '{path}' 에 저장했습니다.")


def _is_jsonl_file(file_path: str) -> bool:
    low = file_path.lower()
    if low.endswith((".jsonl", ".ndjson")):
        return True
    if low.endswith((".html", ".htm")):
        return False
    try:
        with open(file_path, "rb") as f:
            return f.read(512).lstrip().startswith(b"{")
    except Exception:
        return False


def iter_rows(file_path, label="데이터"):
    """data.jsonl / data_comments.jsonl (또는 HTML 표 형식)을 한 행씩 dict 로 읽는다 (파일 전체를 메모리에 올리지 않음).

    진행률을 출력하고, 마지막에 (총 행 수, 걸린 초, 컬럼 목록)을 meta dict 에 채운다.
    """
    meta = {"total_rows": 0, "elapsed_sec": 0.0, "headers": None, "file_size": os.path.getsize(file_path)}

    def generator():
        file_size = meta["file_size"]
        is_jsonl = _is_jsonl_file(file_path)
        print(f"[INFO] {label} 읽는 중: '{file_path}' ({format_size(file_size)}, format={'JSONL' if is_jsonl else 'HTML'})...")
        start_time = time.time()
        last_progress_time = start_time
        read_bytes = 0

        def progress():
            nonlocal last_progress_time
            now = time.time()
            if now - last_progress_time > 1.0:
                pct = (read_bytes / file_size * 100) if file_size > 0 else 0
                print(f"  [PROGRESS] Read {format_size(read_bytes)} / {format_size(file_size)} ({pct:.1f}%), "
                      f"{meta['total_rows']:,} rows parsed...", end="\r")
                last_progress_time = now

        if is_jsonl:
            with open(file_path, "rb", buffering=4 * 1024 * 1024) as f:
                for raw_line in f:
                    read_bytes += len(raw_line)
                    stripped = raw_line.strip()
                    if not stripped:
                        continue
                    row = json.loads(stripped.decode("utf-8", errors="replace"))
                    if not isinstance(row, dict):
                        continue
                    if meta["headers"] is None:
                        meta["headers"] = list(row.keys())
                        print(f"\n[INFO] Detected JSONL columns: {meta['headers']}")
                    meta["total_rows"] += 1
                    yield row
                    if meta["total_rows"] % 2000 == 0:
                        progress()
        else:
            header_indices = {}
            buffer = ""
            with open(file_path, "r", encoding="utf-8", errors="replace") as f:
                while True:
                    chunk = f.read(1024 * 1024)
                    if not chunk:
                        break
                    read_bytes += len(chunk.encode("utf-8", errors="replace"))
                    buffer += chunk
                    progress()
                    while True:
                        tr_end = buffer.find("</tr>")
                        if tr_end == -1:
                            break
                        tr_start = buffer.rfind("<tr", 0, tr_end)
                        if tr_start != -1:
                            row_content = buffer[tr_start:tr_end + 5]
                            if meta["headers"] is None:
                                ths = re.findall(r'<th[^>]*>(.*?)</th>', row_content, re.DOTALL | re.IGNORECASE)
                                if len(ths) > 1:
                                    meta["headers"] = [html.unescape(re.sub(r'<[^>]+>', '', th)).strip() for th in ths]
                                    header_indices = {h.lower(): idx for idx, h in enumerate(meta["headers"])}
                                    print(f"\n[INFO] Detected HTML table columns: {meta['headers']}")
                            else:
                                tds = re.findall(r'<td[^>]*>(.*?)</td>', row_content, re.DOTALL | re.IGNORECASE)
                                if tds:
                                    meta["total_rows"] += 1
                                    values = [html.unescape(re.sub(r'<br\s*/?>', '\n', td, flags=re.IGNORECASE)).strip()
                                              for td in tds]
                                    yield {name: values[idx] for name, idx in header_indices.items() if idx < len(values)}
                        buffer = buffer[tr_end + 5:]
        meta["elapsed_sec"] = time.time() - start_time
        print(f"\n[SUCCESS] {label} 읽기 완료: {meta['elapsed_sec']:.2f}초, {meta['total_rows']:,}행\n")

    return generator(), meta


def parse_html_table_stream(file_path):
    """
    Streams a large JSONL (data.jsonl) or HTML table (data.html) file with minimal memory footprint.
    Processes rows on the fly without loading the whole file into memory.
    """
    if not os.path.exists(file_path):
        print(f"[ERROR] File '{file_path}' does not exist.")
        sys.exit(1)

    # Metrics collection
    projects = set()
    global_issues = set()
    project_issues = defaultdict(set)       # proj -> set(issue_keys)
    project_rows = Counter()                # proj -> row_count
    project_issue_types = defaultdict(lambda: defaultdict(set))
    global_issue_types = defaultdict(set)
    project_field_names = defaultdict(lambda: defaultdict(set))
    global_field_names = defaultdict(set)
    project_statuses = defaultdict(lambda: defaultdict(set))
    global_statuses = defaultdict(set)
    project_detections = defaultdict(lambda: defaultdict(set))
    global_detections = defaultdict(set)
    mentions = MentionStats("본문")

    rows, meta = iter_rows(file_path, "본문 데이터")
    for row in rows:
        total_rows = meta["total_rows"]
        proj_key = sys.intern(str(row.get("project_key") or row.get("project_name") or "UNKNOWN"))
        issue_key = sys.intern(str(row.get("issue_key") or f"ROW_{total_rows}"))
        issue_type = sys.intern(str(row["issue_type"])) if row.get("issue_type") else None
        field_name = sys.intern(str(row["field_name"])) if row.get("field_name") else None
        issue_status = sys.intern(str(row["issue_status"])) if row.get("issue_status") else None
        detection_type = sys.intern(str(row["detection_type"])) if row.get("detection_type") else None

        projects.add(proj_key)
        global_issues.add(issue_key)
        project_issues[proj_key].add(issue_key)
        project_rows[proj_key] += 1
        if issue_type:
            project_issue_types[proj_key][issue_type].add(issue_key)
            global_issue_types[issue_type].add(issue_key)
        if field_name:
            project_field_names[proj_key][field_name].add(issue_key)
            global_field_names[field_name].add(issue_key)
        if issue_status:
            project_statuses[proj_key][issue_status].add(issue_key)
            global_statuses[issue_status].add(issue_key)
        if detection_type:
            project_detections[proj_key][detection_type].add(issue_key)
            global_detections[detection_type].add(issue_key)
        mentions.add(row, proj_key, issue_key, field_name or row.get("field_id") or "-")

    return {
        "mentions": mentions.to_dict(),
        "file_path": file_path,
        "file_size": meta["file_size"],
        "total_rows": meta["total_rows"],
        "elapsed_sec": meta["elapsed_sec"],
        "headers": meta["headers"],
        "projects": projects,
        "global_issues": global_issues,
        "project_issues": project_issues,
        "project_rows": project_rows,
        "project_issue_types": project_issue_types,
        "global_issue_types": global_issue_types,
        "project_field_names": project_field_names,
        "global_field_names": global_field_names,
        "project_statuses": project_statuses,
        "global_statuses": global_statuses,
        "project_detections": project_detections,
        "global_detections": global_detections,
    }

def generate_text_report(stats):
    lines = []
    lines.append("================================================================================")
    lines.append("                      data.html 통계 분석 리포트")
    lines.append("================================================================================")
    lines.append(f"분석 대상 파일  : {stats['file_path']} ({format_size(stats['file_size'])})")
    lines.append(f"소요 시간       : {stats['elapsed_sec']:.2f} 초")
    lines.append(f"전체 레코드 수  : {stats['total_rows']:,} 행")
    lines.append("--------------------------------------------------------------------------------")
    lines.append(f"1. 전체 프로젝트 개수 (중복 제거) : {len(stats['projects']):,} 개")
    lines.append(f"2. 전체 이슈 개수     (중복 제거) : {len(stats['global_issues']):,} 개")
    lines.append("================================================================================\n")

    if stats["global_issue_types"]:
        lines.append("--------------------------------------------------------------------------------")
        lines.append("[전체 이슈 타입별 이슈 개수]")
        lines.append("--------------------------------------------------------------------------------")
        for itype, keys in sorted(stats["global_issue_types"].items(), key=lambda x: len(x[1]), reverse=True):
            lines.append(f"  - {itype:<25}: {len(keys):,} 개")
        lines.append("")

    if stats["global_field_names"]:
        lines.append("--------------------------------------------------------------------------------")
        lines.append("[전체 필드(Field Name)별 이슈 개수]")
        lines.append("--------------------------------------------------------------------------------")
        for fname, keys in sorted(stats["global_field_names"].items(), key=lambda x: len(x[1]), reverse=True):
            lines.append(f"  - {fname:<25}: {len(keys):,} 개")
        lines.append("")

    if stats["global_detections"]:
        lines.append("--------------------------------------------------------------------------------")
        lines.append("[전체 감지 유형(Detection Type)별 이슈 개수]")
        lines.append("--------------------------------------------------------------------------------")
        for dtype, keys in sorted(stats["global_detections"].items(), key=lambda x: len(x[1]), reverse=True):
            lines.append(f"  - {dtype:<25}: {len(keys):,} 개")
        lines.append("")

    lines.extend(mention_report_lines(stats["mentions"], "본문"))

    lines.append("================================================================================")
    lines.append("                         프로젝트별 세부 통계")
    lines.append("================================================================================")
    
    sorted_projects = sorted(stats["projects"])
    for idx, proj in enumerate(sorted_projects, start=1):
        proj_issues_cnt = len(stats["project_issues"][proj])
        p_rows = stats["project_rows"][proj]
        lines.append(f"[{idx}] 프로젝트: {proj}")
        lines.append(f"    - 이슈 개수 (중복 제거): {proj_issues_cnt:,} 개 (총 레코드: {p_rows:,} 건)")
        
        itypes = stats["project_issue_types"][proj]
        if itypes:
            lines.append("    - 이슈 타입별 개수:")
            for t_name, t_keys in sorted(itypes.items(), key=lambda x: len(x[1]), reverse=True):
                lines.append(f"        * {t_name}: {len(t_keys):,} 개")

        fnames = stats["project_field_names"][proj]
        if fnames:
            lines.append("    - 필드별 개수:")
            for f_name, f_keys in sorted(fnames.items(), key=lambda x: len(x[1]), reverse=True):
                lines.append(f"        * {f_name}: {len(f_keys):,} 개")

        detections = stats["project_detections"][proj]
        if detections:
            lines.append("    - 감지 유형(Detection Type)별 개수:")
            for d_name, d_keys in sorted(detections.items(), key=lambda x: len(x[1]), reverse=True):
                lines.append(f"        * {d_name}: {len(d_keys):,} 개")

        statuses = stats["project_statuses"][proj]
        if statuses:
            lines.append("    - 이슈 상태(Status)별 개수:")
            for s_name, s_keys in sorted(statuses.items(), key=lambda x: len(x[1]), reverse=True):
                lines.append(f"        * {s_name}: {len(s_keys):,} 개")

        lines.append("-" * 60)

    return "\n".join(lines)

def generate_html_dashboard(stats, output_file="report.html"):
    """
    Generates a modern, interactive HTML Executive Dashboard with Chart.js visualizations.
    """
    # Prepare JSON data payload
    sorted_projects = []
    for proj in stats["projects"]:
        issue_cnt = len(stats["project_issues"][proj])
        row_cnt = stats["project_rows"][proj]
        fields = {k: len(v) for k, v in stats["project_field_names"][proj].items()}
        detections = {k: len(v) for k, v in stats["project_detections"][proj].items()}
        statuses = {k: len(v) for k, v in stats["project_statuses"][proj].items()}
        itypes = {k: len(v) for k, v in stats["project_issue_types"][proj].items()}
        
        sorted_projects.append({
            "key": proj,
            "issue_count": issue_cnt,
            "row_count": row_cnt,
            "fields": fields,
            "detections": detections,
            "statuses": statuses,
            "issue_types": itypes
        })
    
    sorted_projects.sort(key=lambda x: x["issue_count"], reverse=True)
    
    global_fields = {k: len(v) for k, v in stats["global_field_names"].items()}
    global_detections = {k: len(v) for k, v in stats["global_detections"].items()}
    global_itypes = {k: len(v) for k, v in stats["global_issue_types"].items()}
    
    data_payload = {
        "summary": {
            "fileName": os.path.basename(stats["file_path"]),
            "fileSize": format_size(stats["file_size"]),
            "elapsedSec": round(stats["elapsed_sec"], 2),
            "totalProjects": len(stats["projects"]),
            "totalIssues": len(stats["global_issues"]),
            "totalRows": stats["total_rows"]
        },
        "projects": sorted_projects,
        "globalFields": global_fields,
        "globalDetections": global_detections,
        "globalIssueTypes": global_itypes,
        "mentions": {k: v for k, v in stats["mentions"].items() if k != "all_items"},
    }

    # 멘션 사용자명 등 원문에서 온 값이 들어가므로 </script> 로 스크립트가 끊기지 않게 막는다.
    json_data_str = json.dumps(data_payload, ensure_ascii=False).replace("</", "<\\/")

    html_content = f"""<!DOCTYPE html>
<html lang="ko">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Jira Data Analytics & Executive Dashboard</title>
    <!-- Google Fonts -->
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700;800&display=swap" rel="stylesheet">
    <!-- Chart.js CDN -->
    <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
    <style>
        :root {{
            --bg-dark: #0f172a;
            --card-bg: rgba(30, 41, 59, 0.7);
            --card-border: rgba(255, 255, 255, 0.08);
            --accent-primary: #6366f1;
            --accent-secondary: #a855f7;
            --accent-success: #10b981;
            --accent-warning: #f59e0b;
            --accent-info: #06b6d4;
            --text-main: #f8fafc;
            --text-muted: #94a3b8;
        }}

        * {{
            box-sizing: border-box;
            margin: 0;
            padding: 0;
        }}

        body {{
            font-family: 'Inter', system-ui, -apple-system, sans-serif;
            background-color: var(--bg-dark);
            background-image: 
                radial-gradient(at 0% 0%, rgba(99, 102, 241, 0.15) 0px, transparent 50%),
                radial-gradient(at 100% 100%, rgba(168, 85, 247, 0.15) 0px, transparent 50%);
            background-attachment: fixed;
            color: var(--text-main);
            min-height: 100vh;
            padding: 2rem 1.5rem;
            line-height: 1.5;
        }}

        .container {{
            max-width: 1400px;
            margin: 0 auto;
        }}

        /* Header */
        header {{
            display: flex;
            justify-content: space-between;
            align-items: center;
            flex-wrap: wrap;
            gap: 1rem;
            margin-bottom: 2rem;
            padding-bottom: 1.5rem;
            border-bottom: 1px solid var(--card-border);
        }}

        .header-title h1 {{
            font-size: 1.875rem;
            font-weight: 800;
            background: linear-gradient(135deg, #818cf8 0%, #c084fc 100%);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
            letter-spacing: -0.02em;
        }}

        .header-title p {{
            color: var(--text-muted);
            font-size: 0.9rem;
            margin-top: 0.25rem;
        }}

        .meta-badges {{
            display: flex;
            gap: 0.5rem;
            flex-wrap: wrap;
        }}

        .badge {{
            background: rgba(255, 255, 255, 0.05);
            border: 1px solid var(--card-border);
            padding: 0.35rem 0.75rem;
            border-radius: 9999px;
            font-size: 0.8rem;
            color: var(--text-muted);
            backdrop-filter: blur(8px);
        }}
        .badge span {{
            color: var(--text-main);
            font-weight: 600;
        }}

        /* KPI Cards Grid */
        .kpi-grid {{
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(250px, 1fr));
            gap: 1.25rem;
            margin-bottom: 2rem;
        }}

        .kpi-card {{
            background: var(--card-bg);
            backdrop-filter: blur(12px);
            border: 1px solid var(--card-border);
            border-radius: 1rem;
            padding: 1.5rem;
            position: relative;
            overflow: hidden;
            transition: transform 0.2s ease, box-shadow 0.2s ease;
        }}

        .kpi-card:hover {{
            transform: translateY(-2px);
            box-shadow: 0 10px 25px -5px rgba(0, 0, 0, 0.3);
        }}

        .kpi-card::before {{
            content: '';
            position: absolute;
            top: 0;
            left: 0;
            width: 4px;
            height: 100%;
            background: var(--accent-primary);
        }}

        .kpi-card.purple::before {{ background: var(--accent-secondary); }}
        .kpi-card.emerald::before {{ background: var(--accent-success); }}
        .kpi-card.amber::before {{ background: var(--accent-warning); }}

        .kpi-title {{
            font-size: 0.85rem;
            font-weight: 600;
            text-transform: uppercase;
            letter-spacing: 0.05em;
            color: var(--text-muted);
            margin-bottom: 0.5rem;
        }}

        .kpi-value {{
            font-size: 2.25rem;
            font-weight: 800;
            color: var(--text-main);
            letter-spacing: -0.03em;
        }}

        .kpi-subtext {{
            font-size: 0.8rem;
            color: var(--text-muted);
            margin-top: 0.25rem;
        }}

        /* Charts Section */
        .charts-grid {{
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(420px, 1fr));
            gap: 1.5rem;
            margin-bottom: 2rem;
        }}

        .chart-card {{
            background: var(--card-bg);
            backdrop-filter: blur(12px);
            border: 1px solid var(--card-border);
            border-radius: 1rem;
            padding: 1.5rem;
            display: flex;
            flex-direction: column;
        }}

        .chart-header {{
            margin-bottom: 1.25rem;
        }}

        .chart-title {{
            font-size: 1.1rem;
            font-weight: 700;
            color: var(--text-main);
        }}

        .chart-subtitle {{
            font-size: 0.8rem;
            color: var(--text-muted);
        }}

        .chart-container {{
            position: relative;
            flex-grow: 1;
            min-height: 300px;
            width: 100%;
            display: flex;
            align-items: center;
            justify-content: center;
        }}

        /* Recommendations & Banner */
        .insight-banner {{
            background: linear-gradient(135deg, rgba(99, 102, 241, 0.15) 0%, rgba(168, 85, 247, 0.15) 100%);
            border: 1px solid rgba(129, 140, 248, 0.3);
            border-radius: 1rem;
            padding: 1.25rem 1.5rem;
            margin-bottom: 2rem;
            display: flex;
            align-items: center;
            gap: 1rem;
        }}

        .insight-icon {{
            font-size: 1.75rem;
            background: rgba(99, 102, 241, 0.2);
            padding: 0.6rem;
            border-radius: 0.75rem;
            display: flex;
            align-items: center;
            justify-content: center;
        }}

        .insight-text h3 {{
            font-size: 1rem;
            font-weight: 700;
            color: #a5b4fc;
        }}

        .insight-text p {{
            font-size: 0.875rem;
            color: var(--text-muted);
        }}

        /* Table Section */
        .table-card {{
            background: var(--card-bg);
            backdrop-filter: blur(12px);
            border: 1px solid var(--card-border);
            border-radius: 1rem;
            padding: 1.5rem;
            overflow: hidden;
        }}

        .table-header {{
            display: flex;
            justify-content: space-between;
            align-items: center;
            flex-wrap: wrap;
            gap: 1rem;
            margin-bottom: 1.25rem;
        }}

        .search-box {{
            position: relative;
            min-width: 250px;
        }}

        .search-box input {{
            width: 100%;
            background: rgba(15, 23, 42, 0.6);
            border: 1px solid var(--card-border);
            padding: 0.6rem 1rem 0.6rem 2.25rem;
            border-radius: 0.5rem;
            color: var(--text-main);
            font-size: 0.875rem;
            outline: none;
            transition: border-color 0.2s;
        }}

        .search-box input:focus {{
            border-color: var(--accent-primary);
        }}

        .search-box::before {{
            content: '🔍';
            position: absolute;
            left: 0.75rem;
            top: 50%;
            transform: translateY(-50%);
            font-size: 0.8rem;
            opacity: 0.6;
        }}

        .table-wrapper {{
            overflow-x: auto;
        }}

        table {{
            width: 100%;
            border-collapse: collapse;
            text-align: left;
            font-size: 0.875rem;
        }}

        th {{
            background: rgba(15, 23, 42, 0.5);
            padding: 0.875rem 1rem;
            color: var(--text-muted);
            font-weight: 600;
            font-size: 0.75rem;
            text-transform: uppercase;
            letter-spacing: 0.05em;
            border-bottom: 1px solid var(--card-border);
        }}

        td {{
            padding: 1rem;
            border-bottom: 1px solid rgba(255, 255, 255, 0.04);
            color: var(--text-main);
        }}

        tr:hover td {{
            background: rgba(255, 255, 255, 0.02);
        }}

        .project-badge {{
            font-weight: 700;
            color: #818cf8;
            font-family: monospace;
            font-size: 0.95rem;
        }}

        .progress-bar-container {{
            width: 100%;
            max-width: 120px;
            background: rgba(255, 255, 255, 0.1);
            height: 6px;
            border-radius: 3px;
            overflow: hidden;
            margin-top: 4px;
        }}

        .progress-bar {{
            height: 100%;
            background: linear-gradient(90deg, #6366f1, #a855f7);
            border-radius: 3px;
        }}

        .pill {{
            display: inline-block;
            padding: 0.2rem 0.5rem;
            border-radius: 0.25rem;
            font-size: 0.75rem;
            font-weight: 600;
            background: rgba(255, 255, 255, 0.08);
            margin: 2px;
        }}
        .pill.attach {{ background: rgba(245, 158, 11, 0.2); color: #fbbf24; }}
        .pill.text {{ background: rgba(16, 185, 129, 0.2); color: #34d399; }}

        @media (max-width: 768px) {{
            .charts-grid {{ grid-template-columns: 1fr; }}
        }}
    </style>
</head>
<body>
    <div class="container">
        <!-- Header -->
        <header>
            <div class="header-title">
                <h1>JIRA Data & JEditor Analysis Dashboard</h1>
                <p>Data Migration Executive Summary & Issue Distribution Analysis</p>
            </div>
            <div class="meta-badges">
                <div class="badge">Analyzed File: <span id="meta-filename">data.html</span></div>
                <div class="badge">Size: <span id="meta-filesize">0 MB</span></div>
                <div class="badge">Execution Time: <span id="meta-time">0s</span></div>
            </div>
        </header>

        <!-- KPI Grid -->
        <div class="kpi-grid">
            <div class="kpi-card">
                <div class="kpi-title">총 프로젝트 수 (Distinct)</div>
                <div class="kpi-value" id="kpi-projects">0</div>
                <div class="kpi-subtext">조회 대상 전체 Jira 프로젝트</div>
            </div>
            <div class="kpi-card purple">
                <div class="kpi-title">전체 이슈 수 (Distinct)</div>
                <div class="kpi-value" id="kpi-issues">0</div>
                <div class="kpi-subtext">Unique Issue Key 기준 개수</div>
            </div>
            <div class="kpi-card emerald">
                <div class="kpi-title">전체 레코드(행) 수</div>
                <div class="kpi-value" id="kpi-rows">0</div>
                <div class="kpi-subtext">추출된 Field & Comment 데이터 건수</div>
            </div>
            <div class="kpi-card amber">
                <div class="kpi-title">첨부파일(Attachment) 감지 건수</div>
                <div class="kpi-value" id="kpi-attachments">0</div>
                <div class="kpi-subtext">마이그레이션 우선 점검 대상</div>
            </div>
            <div class="kpi-card purple">
                <div class="kpi-title">멘션(@사용자) 포함 이슈</div>
                <div class="kpi-value" id="kpi-mentions">0</div>
                <div class="kpi-subtext" id="kpi-mentions-sub">Cloud 이관 시 멘션 변환 확인 대상</div>
            </div>
        </div>

        <!-- Actionable Insights Banner -->
        <div class="insight-banner">
            <div class="insight-icon">💡</div>
            <div class="insight-text">
                <h3>의사결정 핵심 인사이트</h3>
                <p id="insight-summary">데이터 분석 중...</p>
            </div>
        </div>

        <!-- Charts Grid -->
        <div class="charts-grid">
            <!-- Pie Chart: Top Projects -->
            <div class="chart-card">
                <div class="chart-header">
                    <div class="chart-title">프로젝트별 이슈 점유율 (Pie Chart)</div>
                    <div class="chart-subtitle">가장 많은 이슈를 보유한 상위 프로젝트 비율</div>
                </div>
                <div class="chart-container">
                    <canvas id="projectPieChart"></canvas>
                </div>
            </div>

            <!-- Bar Chart: Top 10 Projects -->
            <div class="chart-card">
                <div class="chart-header">
                    <div class="chart-title">상위 10개 프로젝트 이슈 건수 (Top 10 Projects)</div>
                    <div class="chart-subtitle">이슈 수 기준 Ranking</div>
                </div>
                <div class="chart-container">
                    <canvas id="projectBarChart"></canvas>
                </div>
            </div>

            <!-- Donut Chart: Detection Types -->
            <div class="chart-card">
                <div class="chart-header">
                    <div class="chart-title">감지 유형별 이슈 비율 (Detection Types)</div>
                    <div class="chart-subtitle">Renderer/Text vs Attachment 비중</div>
                </div>
                <div class="chart-container">
                    <canvas id="detectionDonutChart"></canvas>
                </div>
            </div>

            <!-- Bar Chart: Field Types -->
            <div class="chart-card">
                <div class="chart-header">
                    <div class="chart-title">필드(Field Name)별 발생 건수</div>
                    <div class="chart-subtitle">Description, Comment, Custom Field 비중</div>
                </div>
                <div class="chart-container">
                    <canvas id="fieldBarChart"></canvas>
                </div>
            </div>
        </div>

        <!-- Table Card -->
        <div class="table-card">
            <div class="table-header">
                <div>
                    <div class="chart-title">프로젝트별 세부 데이터 현황</div>
                    <div class="chart-subtitle">전체 프로젝트 검색 및 이슈/필드 세부 내역</div>
                </div>
                <div class="search-box">
                    <input type="text" id="tableSearch" placeholder="프로젝트 키 검색..." onkeyup="filterTable()">
                </div>
            </div>
            <div class="table-wrapper">
                <table id="projectTable">
                    <thead>
                        <tr>
                            <th>#</th>
                            <th>프로젝트 키</th>
                            <th>이슈 수 (Unique)</th>
                            <th>점유율</th>
                            <th>총 레코드 수</th>
                            <th>필드 구성</th>
                            <th>감지 유형 (Detection)</th>
                        </tr>
                    </thead>
                    <tbody id="tableBody">
                        <!-- Dynamic Rows -->
                    </tbody>
                </table>
            </div>
        </div>

        <!-- Mentions Card -->
        <div class="table-card" style="margin-top: 2rem;">
            <div class="table-header">
                <div>
                    <div class="chart-title">멘션(@사용자) 포함 본문</div>
                    <div class="chart-subtitle" id="mentionSummary">-</div>
                </div>
            </div>
            <div class="table-wrapper" style="max-height: 520px; overflow: auto;">
                <table>
                    <thead><tr><th>#</th><th>이슈</th><th>프로젝트</th><th>필드</th><th>멘션 종류</th><th>멘션된 사용자</th></tr></thead>
                    <tbody id="mentionBody"></tbody>
                </table>
            </div>
        </div>
    </div>

    <!-- JavaScript Data & Logic -->
    <script>
        const DASHBOARD_DATA = {json_data_str};

        document.addEventListener('DOMContentLoaded', () => {{
            renderSummary();
            renderCharts();
            renderTable();
            renderMentions();
        }});

        function renderMentions() {{
            const m = DASHBOARD_DATA.mentions;
            const esc = v => String(v).replace(/[&<>"]/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}}[c]));
            document.getElementById('kpi-mentions').textContent = m.issues.toLocaleString();
            document.getElementById('kpi-mentions-sub').textContent =
                `본문 ${{m.rows.toLocaleString()}}건 · 사용자 ${{m.user_count.toLocaleString()}}명`;
            document.getElementById('mentionSummary').textContent = m.rows
                ? Object.entries(m.kinds).map(([k, v]) => `${{k}} ${{v.toLocaleString()}}건`).join(' · ') +
                  (m.items_total > m.items.length ? ` (상위 ${{m.items.length.toLocaleString()}}건 표시, 전체 ${{m.items_total.toLocaleString()}}건은 CSV)` : '')
                : '멘션 없음';
            document.getElementById('mentionBody').innerHTML = m.items.map((it, i) =>
                `<tr><td>${{i + 1}}</td><td class="project-badge">${{esc(it.issue)}}</td><td>${{esc(it.project)}}</td>` +
                `<td>${{esc(it.where)}}</td><td>${{it.kinds.map(k => `<span class="pill">${{esc(k)}}</span>`).join('')}}</td>` +
                `<td>${{esc(it.users.join(', '))}}</td></tr>`).join('');
        }}

        function renderSummary() {{
            const s = DASHBOARD_DATA.summary;
            document.getElementById('meta-filename').textContent = s.fileName;
            document.getElementById('meta-filesize').textContent = s.fileSize;
            document.getElementById('meta-time').textContent = s.elapsedSec + 's';

            document.getElementById('kpi-projects').textContent = s.totalProjects.toLocaleString();
            document.getElementById('kpi-issues').textContent = s.totalIssues.toLocaleString();
            document.getElementById('kpi-rows').textContent = s.totalRows.toLocaleString();

            const attachCount = DASHBOARD_DATA.globalDetections['Attachment'] || 0;
            document.getElementById('kpi-attachments').textContent = attachCount.toLocaleString();

            // Insight Banner Text
            const topProj = DASHBOARD_DATA.projects[0];
            if (topProj) {{
                const topPct = ((topProj.issue_count / s.totalIssues) * 100).toFixed(1);
                document.getElementById('insight-summary').innerHTML = 
                    `가장 많은 이슈를 보유한 프로젝트는 <strong>${{topProj.key}}</strong> (<strong>${{topProj.issue_count.toLocaleString()}}개</strong>, 전체의 <strong>${{topPct}}%</strong>) 입니다. ` +
                    `첨부파일(Attachment)이 포함된 이슈는 총 <strong>${{attachCount.toLocaleString()}}건</strong>으로, 마이그레이션 시 최우선 검수 작업이 필요합니다.`;
            }}
        }}

        function renderCharts() {{
            const projects = DASHBOARD_DATA.projects;
            const totalIssues = DASHBOARD_DATA.summary.totalIssues;

            // Palette
            const colors = [
                '#6366f1', '#a855f7', '#ec4899', '#3b82f6', '#10b981', 
                '#f59e0b', '#06b6d4', '#84cc16', '#f97316', '#64748b'
            ];

            // 1. Pie Chart Data (Top 7 + Others)
            let pieLabels = [];
            let pieData = [];
            let otherCount = 0;

            projects.forEach((p, idx) => {{
                if (idx < 7) {{
                    pieLabels.push(p.key);
                    pieData.push(p.issue_count);
                }} else {{
                    otherCount += p.issue_count;
                }}
            }});

            if (otherCount > 0) {{
                pieLabels.push('기타 (' + (projects.length - 7) + '개)');
                pieData.push(otherCount);
            }}

            new Chart(document.getElementById('projectPieChart'), {{
                type: 'pie',
                data: {{
                    labels: pieLabels,
                    datasets: [{{
                        data: pieData,
                        backgroundColor: colors,
                        borderWidth: 2,
                        borderColor: '#1e293b'
                    }}]
                }},
                options: {{
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: {{
                        legend: {{ position: 'bottom', labels: {{ color: '#94a3b8', font: {{ family: 'Inter' }} }} }}
                    }}
                }}
            }});

            // 2. Bar Chart Data (Top 10)
            const top10 = projects.slice(0, 10);
            new Chart(document.getElementById('projectBarChart'), {{
                type: 'bar',
                data: {{
                    labels: top10.map(p => p.key),
                    datasets: [{{
                        label: '이슈 수',
                        data: top10.map(p => p.issue_count),
                        backgroundColor: '#818cf8',
                        borderRadius: 6
                    }}]
                }},
                options: {{
                    responsive: true,
                    maintainAspectRatio: false,
                    scales: {{
                        x: {{ ticks: {{ color: '#94a3b8' }}, grid: {{ display: false }} }},
                        y: {{ ticks: {{ color: '#94a3b8' }}, grid: {{ color: 'rgba(255,255,255,0.05)' }} }}
                    }},
                    plugins: {{
                        legend: {{ display: false }}
                    }}
                }}
            }});

            // 3. Donut Chart (Detection Types)
            const detections = DASHBOARD_DATA.globalDetections;
            const detLabels = Object.keys(detections);
            const detData = Object.values(detections);
            new Chart(document.getElementById('detectionDonutChart'), {{
                type: 'doughnut',
                data: {{
                    labels: detLabels,
                    datasets: [{{
                        data: detData,
                        backgroundColor: ['#34d399', '#fbbf24', '#f87171', '#60a5fa'],
                        borderWidth: 2,
                        borderColor: '#1e293b'
                    }}]
                }},
                options: {{
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: {{
                        legend: {{ position: 'bottom', labels: {{ color: '#94a3b8' }} }}
                    }}
                }}
            }});

            // 4. Field Names Bar Chart
            const fields = DASHBOARD_DATA.globalFields;
            new Chart(document.getElementById('fieldBarChart'), {{
                type: 'bar',
                data: {{
                    labels: Object.keys(fields),
                    datasets: [{{
                        label: '이슈 수',
                        data: Object.values(fields),
                        backgroundColor: '#c084fc',
                        borderRadius: 6
                    }}]
                }},
                options: {{
                    indexAxis: 'y',
                    responsive: true,
                    maintainAspectRatio: false,
                    scales: {{
                        x: {{ ticks: {{ color: '#94a3b8' }}, grid: {{ color: 'rgba(255,255,255,0.05)' }} }},
                        y: {{ ticks: {{ color: '#94a3b8' }}, grid: {{ display: false }} }}
                    }},
                    plugins: {{ legend: {{ display: false }} }}
                }}
            }});
        }}

        function renderTable() {{
            const tbody = document.getElementById('tableBody');
            tbody.innerHTML = '';

            const totalIssues = DASHBOARD_DATA.summary.totalIssues;

            DASHBOARD_DATA.projects.forEach((p, idx) => {{
                const pct = totalIssues > 0 ? ((p.issue_count / totalIssues) * 100).toFixed(1) : '0.0';
                
                // Field pill render
                let fieldPills = Object.entries(p.fields).map(([fname, cnt]) => 
                    `<span class="pill">${{fname}}: ${{cnt}}</span>`
                ).join('');

                // Detection pill render
                let detPills = Object.entries(p.detections).map(([dname, cnt]) => {{
                    const cls = dname.includes('Attachment') ? 'attach' : 'text';
                    return `<span class="pill ${{cls}}">${{dname}}: ${{cnt}}</span>`;
                }}).join('');

                const tr = document.createElement('tr');
                tr.innerHTML = `
                    <td style="color: #64748b; font-weight: 600;">${{idx + 1}}</td>
                    <td class="project-badge">${{p.key}}</td>
                    <td style="font-weight: 700; font-size: 1rem;">${{p.issue_count.toLocaleString()}} 개</td>
                    <td>
                        <div>${{pct}}%</div>
                        <div class="progress-bar-container">
                            <div class="progress-bar" style="width: ${{pct}}%"></div>
                        </div>
                    </td>
                    <td>${{p.row_count.toLocaleString()}} 건</td>
                    <td>${{fieldPills || '-'}}</td>
                    <td>${{detPills || '-'}}</td>
                `;
                tbody.appendChild(tr);
            }});
        }}

        function filterTable() {{
            const query = document.getElementById('tableSearch').value.toLowerCase();
            const rows = document.querySelectorAll('#tableBody tr');
            rows.forEach(row => {{
                const projKey = row.children[1].textContent.toLowerCase();
                if (projKey.includes(query)) {{
                    row.style.display = '';
                }} else {{
                    row.style.display = 'none';
                }}
            }});
        }}
    </script>
</body>
</html>
"""
    with open(output_file, "w", encoding="utf-8") as f:
        f.write(html_content)
        
    print(f"[SUCCESS] Generated Interactive HTML Dashboard: '{output_file}'")

# ---------------------------------------------------------------------------
# 댓글 (data_comments.jsonl)
# ---------------------------------------------------------------------------
LENGTH_BUCKETS = [(1_000, "1천 자 미만"), (10_000, "1천~1만 자"), (100_000, "1만~10만 자"), (None, "10만 자 이상")]
TOP_N = 20


def _year(value):
    match = re.match(r"\s*(\d{4})", str(value or ""))
    return match.group(1) if match else "알 수 없음"


def _length_bucket(length):
    for limit, label in LENGTH_BUCKETS:
        if limit is None or length < limit:
            return label
    return LENGTH_BUCKETS[-1][1]


def parse_comments(file_path):
    """data_comments.jsonl 을 한 번 읽어 댓글 통계를 만든다."""
    if not os.path.exists(file_path):
        print(f"[ERROR] File '{file_path}' does not exist.")
        sys.exit(1)
    issue_comments = Counter()                    # issue -> 댓글 수
    issue_project = {}
    project_comments = Counter()
    project_issues = defaultdict(set)
    project_detections = defaultdict(Counter)
    detections = Counter()
    years = Counter()
    authors = Counter()
    lengths = Counter()
    longest = []                                  # (길이, 이슈, 댓글 ID) 상위 TOP_N
    total_chars = 0
    mentions = MentionStats("댓글")

    rows, meta = iter_rows(file_path, "댓글 데이터")
    for row in rows:
        project = sys.intern(str(row.get("project_key") or row.get("project_name") or "UNKNOWN"))
        issue = sys.intern(str(row.get("issue_key") or f"ROW_{meta['total_rows']}"))
        detection = sys.intern(str(row.get("detection_type") or "미분류"))
        length = len(row.get("content") or "")
        issue_comments[issue] += 1
        issue_project[issue] = project
        project_comments[project] += 1
        project_issues[project].add(issue)
        project_detections[project][detection] += 1
        detections[detection] += 1
        years[_year(row.get("comment_created") or row.get("created"))] += 1
        author = row.get("comment_author")
        if author:
            authors[sys.intern(str(author))] += 1
        lengths[_length_bucket(length)] += 1
        total_chars += length
        if len(longest) < TOP_N or length > longest[-1][0]:
            longest.append((length, issue, str(row.get("comment_id") or "")))
            longest.sort(key=lambda item: -item[0])
            del longest[TOP_N:]
        comment_id = str(row.get("comment_id") or "")
        mentions.add(row, project, issue, f"댓글 {comment_id}" if comment_id else "댓글")

    per_issue = list(issue_comments.values())
    return {
        "mentions": mentions.to_dict(),
        "file_path": file_path,
        "file_size": meta["file_size"],
        "elapsed_sec": meta["elapsed_sec"],
        "total_comments": meta["total_rows"],
        "total_issues": len(issue_comments),
        "total_projects": len(project_comments),
        "avg_per_issue": (sum(per_issue) / len(per_issue)) if per_issue else 0.0,
        "max_per_issue": max(per_issue) if per_issue else 0,
        "avg_length": (total_chars / meta["total_rows"]) if meta["total_rows"] else 0.0,
        "projects": [{"key": key, "comments": count, "issues": len(project_issues[key]),
                      "detections": dict(project_detections[key])}
                     for key, count in project_comments.most_common()],
        "top_issues": [{"key": key, "project": issue_project[key], "comments": count}
                       for key, count in issue_comments.most_common(TOP_N)],
        "detections": dict(detections.most_common()),
        "years": dict(sorted(years.items())),
        "authors": [{"author": key, "comments": count} for key, count in authors.most_common(TOP_N)],
        "author_count": len(authors),
        "lengths": {label: lengths.get(label, 0) for _, label in LENGTH_BUCKETS},
        "longest": [{"length": length, "issue": issue, "comment_id": comment_id} for length, issue, comment_id in longest],
    }


def generate_comment_text_report(stats):
    lines = ["=" * 80, "                      댓글(data_comments) 통계 분석 리포트", "=" * 80,
             f"분석 대상 파일   : {stats['file_path']} ({format_size(stats['file_size'])})",
             f"소요 시간        : {stats['elapsed_sec']:.2f} 초",
             f"전체 댓글 수     : {stats['total_comments']:,} 개",
             f"댓글 있는 이슈   : {stats['total_issues']:,} 개 (프로젝트 {stats['total_projects']:,} 개)",
             f"이슈당 댓글      : 평균 {stats['avg_per_issue']:.1f} 개 / 최대 {stats['max_per_issue']:,} 개",
             f"댓글 평균 길이   : {stats['avg_length']:,.0f} 자",
             "=" * 80, ""]

    def section(title, items):
        lines.extend(["-" * 80, f"[{title}]", "-" * 80, *items, ""])

    section("감지 유형(Detection Type)별 댓글 수", [f"  - {k:<25}: {v:,} 개" for k, v in stats["detections"].items()])
    section("작성 연도별 댓글 수", [f"  - {k:<10}: {v:,} 개" for k, v in stats["years"].items()])
    section("본문 길이 분포", [f"  - {k:<14}: {v:,} 개" for k, v in stats["lengths"].items()])
    section(f"댓글이 많은 이슈 상위 {TOP_N}",
            [f"  {i:>2}. {item['key']:<20} ({item['project']}) : {item['comments']:,} 개"
             for i, item in enumerate(stats["top_issues"], 1)])
    section(f"댓글 작성자 상위 {TOP_N} (전체 작성자 {stats['author_count']:,} 명)",
            [f"  {i:>2}. {item['author']:<30}: {item['comments']:,} 개" for i, item in enumerate(stats["authors"], 1)]
            or ["  (comment_author 컬럼 없음)"])
    section(f"가장 긴 댓글 상위 {TOP_N}",
            [f"  {i:>2}. {item['issue']:<20} 댓글 {item['comment_id'] or '-':<12}: {item['length']:,} 자"
             for i, item in enumerate(stats["longest"], 1)])
    lines.extend(mention_report_lines(stats["mentions"], "댓글"))
    lines.extend(["=" * 80, "                         프로젝트별 댓글 통계", "=" * 80])
    for i, project in enumerate(stats["projects"], 1):
        detail = ", ".join(f"{k} {v:,}" for k, v in sorted(project["detections"].items(), key=lambda x: -x[1]))
        lines.append(f"[{i}] {project['key']}: 댓글 {project['comments']:,} 개 / 이슈 {project['issues']:,} 개"
                     + (f" ({detail})" if detail else ""))
    return "\n".join(lines)


def generate_comment_dashboard(stats, output_file="comments_dashboard.html"):
    data = dict(stats, mentions={k: v for k, v in stats["mentions"].items() if k != "all_items"})
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    page = """<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Jira 댓글 분석 대시보드</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
<style>
  :root { --bg:#0f172a; --card:rgba(30,41,59,.75); --line:rgba(255,255,255,.08); --text:#f8fafc; --muted:#94a3b8; --accent:#6366f1; }
  * { box-sizing:border-box; margin:0; padding:0; }
  body { font-family:system-ui,-apple-system,'Segoe UI',sans-serif; background:var(--bg); color:var(--text); padding:2rem 1.5rem; line-height:1.5; }
  .wrap { max-width:1400px; margin:0 auto; }
  header { display:flex; justify-content:space-between; flex-wrap:wrap; gap:1rem; padding-bottom:1.25rem; margin-bottom:1.75rem; border-bottom:1px solid var(--line); }
  h1 { font-size:1.75rem; font-weight:800; }
  .sub { color:var(--muted); font-size:.9rem; }
  .badge { border:1px solid var(--line); border-radius:999px; padding:.3rem .75rem; font-size:.8rem; color:var(--muted); }
  .kpis { display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:1rem; margin-bottom:1.75rem; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:1rem; padding:1.25rem 1.5rem; }
  .kpi-title { font-size:.8rem; font-weight:600; color:var(--muted); text-transform:uppercase; letter-spacing:.04em; }
  .kpi-value { font-size:2rem; font-weight:800; font-variant-numeric:tabular-nums; }
  .grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(420px,1fr)); gap:1.25rem; margin-bottom:1.75rem; }
  .card h2 { font-size:1.05rem; margin-bottom:.75rem; }
  .chart { position:relative; height:300px; }
  table { width:100%; border-collapse:collapse; font-size:.875rem; }
  th { text-align:left; color:var(--muted); font-size:.75rem; text-transform:uppercase; padding:.6rem .75rem; border-bottom:1px solid var(--line); }
  td { padding:.6rem .75rem; border-bottom:1px solid rgba(255,255,255,.04); }
  td.num { text-align:right; font-variant-numeric:tabular-nums; }
  .scroll { max-height:520px; overflow:auto; }
  input { width:260px; background:rgba(15,23,42,.6); border:1px solid var(--line); border-radius:.5rem; padding:.5rem .75rem; color:var(--text); margin-bottom:.75rem; }
  @media (max-width:768px) { .grid { grid-template-columns:1fr; } }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div><h1>Jira 댓글 분석 대시보드</h1><div class="sub">data_comments 기준 댓글 분포 · 이관 점검용</div></div>
    <div><span class="badge" id="meta"></span></div>
  </header>
  <div class="kpis">
    <div class="card"><div class="kpi-title">전체 댓글 수</div><div class="kpi-value" id="k-comments"></div></div>
    <div class="card"><div class="kpi-title">댓글 있는 이슈</div><div class="kpi-value" id="k-issues"></div></div>
    <div class="card"><div class="kpi-title">이슈당 평균 / 최대</div><div class="kpi-value" id="k-per"></div></div>
    <div class="card"><div class="kpi-title">작성자 수</div><div class="kpi-value" id="k-authors"></div></div>
    <div class="card"><div class="kpi-title">멘션(@사용자) 포함 댓글</div><div class="kpi-value" id="k-mentions"></div><div class="sub" id="k-mentions-sub"></div></div>
  </div>
  <div class="grid">
    <div class="card"><h2>프로젝트별 댓글 수 (상위 15)</h2><div class="chart"><canvas id="c-projects"></canvas></div></div>
    <div class="card"><h2>작성 연도별 댓글 수</h2><div class="chart"><canvas id="c-years"></canvas></div></div>
    <div class="card"><h2>감지 유형별 댓글 수</h2><div class="chart"><canvas id="c-detections"></canvas></div></div>
    <div class="card"><h2>댓글 길이 분포</h2><div class="chart"><canvas id="c-lengths"></canvas></div></div>
  </div>
  <div class="grid">
    <div class="card"><h2>댓글이 많은 이슈</h2><div class="scroll"><table id="t-issues"></table></div></div>
    <div class="card"><h2>댓글 작성자 상위</h2><div class="scroll"><table id="t-authors"></table></div></div>
    <div class="card"><h2>가장 긴 댓글</h2><div class="scroll"><table id="t-longest"></table></div></div>
  </div>
  <div class="card"><h2>프로젝트별 댓글 현황</h2><input id="q" placeholder="프로젝트 키 검색..."><div class="scroll"><table id="t-projects"></table></div></div>
  <div class="card" style="margin-top:1.25rem"><h2>멘션(@사용자) 포함 댓글</h2><div class="sub" id="mention-summary" style="margin-bottom:.75rem"></div>
    <div class="scroll"><table id="t-mentions"></table></div></div>
</div>
<script>
(() => {   // 브라우저 전역(window.top 등)과 이름이 겹치지 않도록 함수 안에서 실행
const D = __DATA__;
const fmt = n => Number(n).toLocaleString();
const esc = v => String(v).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
document.getElementById('meta').textContent = D.file_path.split(/[\\/]/).pop() + ' · ' + D.elapsed_sec.toFixed(1) + '초';
document.getElementById('k-comments').textContent = fmt(D.total_comments);
document.getElementById('k-issues').textContent = fmt(D.total_issues);
document.getElementById('k-per').textContent = D.avg_per_issue.toFixed(1) + ' / ' + fmt(D.max_per_issue);
document.getElementById('k-authors').textContent = fmt(D.author_count);
Chart.defaults.color = '#94a3b8';
Chart.defaults.borderColor = 'rgba(255,255,255,.06)';
const bar = (id, labels, data, horizontal) => new Chart(document.getElementById(id), {
  type: 'bar', data: { labels, datasets: [{ data, backgroundColor: '#818cf8', borderRadius: 4 }] },
  options: { indexAxis: horizontal ? 'y' : 'x', responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } } } });
const topProjects = D.projects.slice(0, 15);
bar('c-projects', topProjects.map(p => p.key), topProjects.map(p => p.comments), true);
bar('c-years', Object.keys(D.years), Object.values(D.years));
bar('c-lengths', Object.keys(D.lengths), Object.values(D.lengths));
new Chart(document.getElementById('c-detections'), { type: 'doughnut',
  data: { labels: Object.keys(D.detections), datasets: [{ data: Object.values(D.detections),
    backgroundColor: ['#34d399', '#fbbf24', '#f87171', '#60a5fa', '#c084fc'], borderColor: '#1e293b', borderWidth: 2 }] },
  options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { position: 'bottom' } } } });
const table = (id, head, rows) => {
  document.getElementById(id).innerHTML = '<thead><tr>' + head.map(h => '<th>' + h + '</th>').join('') + '</tr></thead><tbody>' +
    rows.map(r => '<tr>' + r.map((c, i) => '<td' + (typeof c === 'number' ? ' class="num"' : '') + '>' + (typeof c === 'number' ? fmt(c) : esc(c)) + '</td>').join('') + '</tr>').join('') + '</tbody>';
};
table('t-issues', ['#', '이슈', '프로젝트', '댓글 수'], D.top_issues.map((r, i) => [i + 1, r.key, r.project, r.comments]));
table('t-authors', ['#', '작성자', '댓글 수'], D.authors.map((r, i) => [i + 1, r.author, r.comments]));
table('t-longest', ['#', '이슈', '댓글 ID', '길이(자)'], D.longest.map((r, i) => [i + 1, r.issue, r.comment_id || '-', r.length]));
const renderProjects = q => table('t-projects', ['#', '프로젝트', '댓글 수', '이슈 수', '감지 유형'],
  D.projects.filter(p => p.key.toLowerCase().includes(q)).map((p, i) => [i + 1, p.key, p.comments, p.issues,
    Object.entries(p.detections).map(([k, v]) => k + ' ' + fmt(v)).join(', ')]));
renderProjects('');
document.getElementById('q').addEventListener('input', e => renderProjects(e.target.value.toLowerCase()));
const M = D.mentions;
document.getElementById('k-mentions').textContent = fmt(M.rows);
document.getElementById('k-mentions-sub').textContent = '이슈 ' + fmt(M.issues) + '개 · 사용자 ' + fmt(M.user_count) + '명';
document.getElementById('mention-summary').textContent = M.rows
  ? Object.entries(M.kinds).map(([k, v]) => k + ' ' + fmt(v) + '건').join(' · ') +
    (M.items_total > M.items.length ? ' (상위 ' + fmt(M.items.length) + '건 표시, 전체 ' + fmt(M.items_total) + '건은 CSV)' : '')
  : '멘션 없음';
table('t-mentions', ['#', '이슈', '프로젝트', '댓글', '멘션 종류', '멘션된 사용자'],
  M.items.map((m, i) => [i + 1, m.issue, m.project, m.where, m.kinds.join(', '), m.users.join(', ')]));
})();
</script>
</body>
</html>
""".replace("__DATA__", payload)
    with open(output_file, "w", encoding="utf-8") as f:
        f.write(page)
    print(f"[SUCCESS] Generated Comment Dashboard: '{output_file}'")


# ---------------------------------------------------------------------------
# 실행 (인자 없이 실행하면 대화형)
# ---------------------------------------------------------------------------
MODES = {"body": "본문", "comments": "댓글", "both": "본문 + 댓글"}


def _default_file(*names):
    return next((name for name in names if os.path.exists(name)), names[0])


def build_parser():
    parser = argparse.ArgumentParser(description="data.jsonl(본문) / data_comments.jsonl(댓글) 통계 분석 & 대시보드 생성")
    parser.add_argument("html_file", nargs="?", default=None,
                        help="본문 데이터 경로 (기본: data.jsonl, 없으면 data.html)")
    parser.add_argument("--mode", choices=list(MODES), default="body",
                        help="body=본문, comments=댓글, both=둘 다 (기본 body)")
    parser.add_argument("--comments-file", default=None, help="댓글 데이터 경로 (기본: data_comments.jsonl)")
    parser.add_argument("-o", "--output", help="본문 텍스트 리포트 저장 경로")
    parser.add_argument("--comments-output", help="댓글 텍스트 리포트 저장 경로")
    parser.add_argument("--html-output", default="data_dashboard.html", help="본문 대시보드 (기본 data_dashboard.html)")
    parser.add_argument("--comments-html-output", default="comments_dashboard.html",
                        help="댓글 대시보드 (기본 comments_dashboard.html)")
    parser.add_argument("--no-html", action="store_true", help="HTML 대시보드를 만들지 않음")
    parser.add_argument("--mentions-csv", default="mentions.csv",
                        help="멘션(@사용자)이 있는 본문/댓글 전체 목록 CSV (기본 mentions.csv, 멘션이 있을 때만 생성)")
    return parser


def interactive_args(parser):
    import cli_prompt
    print("=== Step 3. 데이터 통계 분석 / 대시보드 생성 ===")
    mode = cli_prompt.menu("어떤 대시보드를 만들까요?",
                           {"1": "본문 (data.jsonl)", "2": "댓글 (data_comments.jsonl)", "3": "둘 다"}, "3")
    args = parser.parse_args([])
    args.mode = {"1": "body", "2": "comments", "3": "both"}[mode]

    def exists(value):
        return os.path.exists(value)

    if args.mode in ("body", "both"):
        default = _default_file("data.jsonl", "data.html")
        args.html_file = cli_prompt.ask(f"본문 데이터 파일 [기본 {default}]: ", default, exists, "파일이 없습니다. 경로를 확인하세요.")
    if args.mode in ("comments", "both"):
        default = _default_file("data_comments.jsonl", "data_comments.html")
        args.comments_file = cli_prompt.ask(f"댓글 데이터 파일 [기본 {default}]: ", default, exists,
                                            "파일이 없습니다. 경로를 확인하세요.")
    return args


def rerun_command(parser, args):
    import cli_prompt
    return cli_prompt.rerun_command(parser, args, "step3_analyze_data_html.py", always=("mode",))


def run(args):
    found_mentions = []
    if args.mode in ("body", "both"):
        body_file = args.html_file or _default_file("data.jsonl", "data.html")
        if not os.path.exists(body_file):
            print(f"\n[ERROR] '{body_file}' 파일을 찾을 수 없습니다.")
            print("쿼리 실행기(step2_query_runner.py)를 먼저 실행하여 data.jsonl (또는 data.html) 파일을 생성했는지 확인해주세요.\n")
            return 1
        stats = parse_html_table_stream(body_file)
        found_mentions.append(stats["mentions"])
        report_text = generate_text_report(stats)
        print(report_text)
        if args.output:
            with open(args.output, "w", encoding="utf-8") as f:
                f.write(report_text)
            print(f"[INFO] Saved text summary report to '{args.output}'.")
        if not args.no_html:
            generate_html_dashboard(stats, args.html_output)
            print(f"[안내] 브라우저에서 '{args.html_output}' 파일을 열어 본문 대시보드를 확인하세요!")
    if args.mode in ("comments", "both"):
        comments_file = args.comments_file or _default_file("data_comments.jsonl", "data_comments.html")
        if not os.path.exists(comments_file):
            print(f"\n[ERROR] '{comments_file}' 파일을 찾을 수 없습니다.")
            print("쿼리 실행기(step2_query_runner.py)에서 댓글 쿼리를 실행해 data_comments.jsonl 을 만들었는지 확인해주세요.\n")
            return 1
        comment_stats = parse_comments(comments_file)
        found_mentions.append(comment_stats["mentions"])
        report_text = generate_comment_text_report(comment_stats)
        print(report_text)
        if args.comments_output:
            with open(args.comments_output, "w", encoding="utf-8") as f:
                f.write(report_text)
            print(f"[INFO] Saved comment report to '{args.comments_output}'.")
        if not args.no_html:
            generate_comment_dashboard(comment_stats, args.comments_html_output)
            print(f"[안내] 브라우저에서 '{args.comments_html_output}' 파일을 열어 댓글 대시보드를 확인하세요!")
    if any(m["rows"] for m in found_mentions):
        write_mentions_csv(args.mentions_csv, *found_mentions)
    else:
        print("[INFO] 멘션(@사용자)이 있는 본문/댓글이 없습니다.")
    return 0


def main(argv=None):
    import cli_prompt
    parser = build_parser()
    interactive = cli_prompt.is_interactive(argv)
    try:
        args = interactive_args(parser) if interactive else parser.parse_args(argv)
    except (EOFError, KeyboardInterrupt):
        print(cli_prompt.CANCELLED_MESSAGE)
        return cli_prompt.CANCELLED_EXIT
    if interactive:
        cli_prompt.print_rerun_command(rerun_command(parser, args))
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
