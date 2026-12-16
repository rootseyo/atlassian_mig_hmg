"""HTML 대시보드, 마이그레이션 비교 리포트, CSV 검증 리포트 및 콘솔 요약 출력."""

import csv
import html
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import AppConfig
from .models import (
    UserIssueLog,
    format_count_info,
    serialize_projects_for_dashboard,
)

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

STATUS_BADGES: dict[str, tuple[str, str]] = {
    "MATCH": ("badge-success", "MATCH (설정 일치)"),
    "MISMATCH": ("badge-danger", "MISMATCH (설정 불일치)"),
    "SUCCESS": ("badge-success", "마이그레이션 성공"),
    "EXISTING": ("badge-info", "기존 설정 존재"),
    "FAILED": ("badge-danger", "마이그레이션 실패"),
    "DRY-RUN": ("badge-warning", "DRY-RUN 완료"),
}

VERIFICATION_CSV_HEADERS = [
    "Project Key",
    "Component Name",
    "Status",
    "DC Watchers (Emails)",
    "Cloud Watchers (Emails)",
    "Watchers Match",
    "DC Groups",
    "Cloud Groups",
    "Groups Match",
    "DC Events",
    "Cloud Events",
    "Events Match",
    "Details",
]


def _load_template(filename: str) -> str:
    return (TEMPLATES_DIR / filename).read_text(encoding="utf-8")


def _render_template(template: str, replacements: dict[str, str]) -> str:
    rendered = template
    for placeholder, value in replacements.items():
        rendered = rendered.replace(placeholder, value)
    return rendered


def format_html_cell(count: int, names_str: str, unit: str) -> str:
    """0건 항목은 '0개/0명' 대신 '설정 없음'으로 표시하며 XSS를 방지한다."""
    if count > 0 or (names_str and names_str != "-"):
        pill = f'<span class="count-pill">{count}{unit}</span> ' if count > 0 else ""
        return f"{pill}{html.escape(names_str)}"
    return '<span class="text-muted">설정 없음</span>'


def generate_dashboard_html(
    projects_stats: list[dict[str, Any]],
    output_path: Path,
    env_name: str,
) -> Path:
    """스캔 결과 대화형 대시보드 HTML을 생성한다."""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    safe_stats = serialize_projects_for_dashboard(projects_stats)
    # <script> 태그 내부 탈출(</script>) 방지
    stats_json = json.dumps(safe_stats, ensure_ascii=False).replace("</", "<\\/")

    template = _load_template("dashboard.html")
    html_content = _render_template(
        template,
        {
            "__ENV_NAME__": html.escape(env_name.upper()),
            "__GENERATED_AT__": html.escape(now_str),
            "__STATS_JSON__": stats_json,
        },
    )

    output_path.write_text(html_content, encoding="utf-8")
    print(f"\n[대시보드 리포트 생성 완료] '{output_path}'")
    return output_path


def generate_html_report(
    projects_stats: list[dict[str, Any]],
    config: AppConfig,
    output_path: Path | None = None,
) -> Path:
    """Source(DC) vs Target(Cloud) 마이그레이션 비교 리포트 HTML을 생성한다."""
    target_path = output_path or config.report_file
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    all_components = [
        comp
        for project in projects_stats
        for comp in project.get("components", [])
    ]

    match_count = sum(1 for c in all_components if c.get("status") == "MATCH")
    mismatch_count = sum(1 for c in all_components if c.get("status") == "MISMATCH")
    success_count = sum(1 for c in all_components if c.get("status") == "SUCCESS")
    existing_count = sum(
        1 for c in all_components if c.get("status") in {"EXISTING", "MATCH", "MISMATCH"}
    )
    failed_count = sum(1 for c in all_components if c.get("status") == "FAILED")
    dry_run_count = sum(1 for c in all_components if c.get("status") == "DRY-RUN")

    rows_html: list[str] = []
    for project in projects_stats:
        proj_key = html.escape(str(project.get("key", "")))
        for comp in project.get("components", []):
            comp_name = html.escape(str(comp.get("name", "")))

            s_watchers = comp.get("source_watchers", 0)
            s_groups = comp.get("source_groups", 0)
            s_emails = ", ".join(comp.get("source_emails", [])) or "-"
            s_group_names = ", ".join(comp.get("source_group_names", [])) or "-"

            t_watchers = comp.get("target_watchers", 0)
            t_groups = comp.get("target_groups", 0)
            t_emails = ", ".join(comp.get("target_emails", [])) or "-"
            t_group_names = ", ".join(comp.get("target_group_names", [])) or "-"

            status = str(comp.get("status", "UNKNOWN"))
            badge_class, status_label = STATUS_BADGES.get(
                status, ("badge-secondary", status)
            )

            s_usr_str = format_html_cell(s_watchers, s_emails, "명")
            s_grp_str = format_html_cell(s_groups, s_group_names, "개")
            t_usr_str = format_html_cell(t_watchers, t_emails, "명")
            t_grp_str = format_html_cell(t_groups, t_group_names, "개")

            rows_html.append(
                f'<tr class="search-row" data-status="{html.escape(status)}">'
                f'<td class="font-bold">{proj_key}</td>'
                f"<td>{comp_name}</td>"
                f'<td class="source-col">{s_usr_str}</td>'
                f'<td class="source-col">{s_grp_str}</td>'
                f'<td class="target-col">{t_usr_str}</td>'
                f'<td class="target-col">{t_grp_str}</td>'
                f'<td><span class="badge {badge_class}">{html.escape(status_label)}</span></td>'
                f"</tr>"
            )

    table_body = (
        "\n".join(rows_html)
        if rows_html
        else (
            '<tr><td colspan="7" style="text-align:center; padding:24px;">'
            "처리된 컴포넌트 설정이 없습니다.</td></tr>"
        )
    )

    template = _load_template("migration_report.html")
    html_content = _render_template(
        template,
        {
            "__GENERATED_AT__": html.escape(now_str),
            "__SOURCE_ENV__": html.escape(config.source_env),
            "__DC_ENV_PREFIX__": html.escape(config.dc_env_prefix),
            "__TARGET_ENV__": html.escape(config.target_env),
            "__CLOUD_ENV_PREFIX__": html.escape(config.cloud_env_prefix),
            "__TOTAL_PROJECTS__": str(len(projects_stats)),
            "__TOTAL_COMPONENTS__": str(len(all_components)),
            "__MATCH_COUNT__": str(match_count),
            "__MISMATCH_COUNT__": str(mismatch_count),
            "__SUCCESS_COUNT__": str(success_count),
            "__EXISTING_COUNT__": str(existing_count),
            "__FAILED_COUNT__": str(failed_count),
            "__DRY_RUN_COUNT__": str(dry_run_count),
            "__TABLE_BODY__": table_body,
        },
    )

    target_path.write_text(html_content, encoding="utf-8")
    return target_path


def write_verification_csv(rows: list[dict[str, Any]], output_path: Path) -> Path:
    """검증 비교 결과를 UTF-8 BOM CSV로 저장한다."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", newline="", encoding="utf-8-sig") as csvfile:
        writer = csv.DictWriter(csvfile, fieldnames=VERIFICATION_CSV_HEADERS)
        writer.writeheader()
        writer.writerows(rows)
    return output_path


def print_scan_summary(
    projects_stats: list[dict[str, Any]],
    user_issue_logs: list[UserIssueLog],
    config: AppConfig,
) -> Path:
    print("\n" + "=" * 60)
    print("                      스캔 및 설정 분석 요약 결과")
    print("=" * 60)

    total_projects = len(projects_stats)
    projects_with_configs = [p for p in projects_stats if p.get("components")]
    total_all_components = sum(len(p.get("components", [])) for p in projects_stats)
    existing_in_cloud_count = sum(
        sum(1 for c in p.get("components", []) if c.get("already_exists"))
        for p in projects_stats
    )

    print(f"총 대상 프로젝트 수: {total_projects}개")
    print(f"컴포넌트 와쳐 설정 보유 프로젝트 수: {len(projects_with_configs)}개")
    print(f"전체 컴포넌트 설정 총합: {total_all_components}개")
    print(f"Jira Cloud 기존 등록 컴포넌트 수: {existing_in_cloud_count}개")
    if user_issue_logs:
        print(
            f"감지된 사용자 할당 이슈 건수: {len(user_issue_logs)}건 "
            f"(상세 내용은 '{config.log_file}' 참조)"
        )

    for project in projects_stats:
        comps = project.get("components", [])
        if not comps:
            continue
        print(f"\n프로젝트: {project['key']}")
        print(f"  - 컴포넌트 설정 수: {len(comps)}")
        for comp in comps:
            count_info = format_count_info(
                comp.get("source_watchers", 0),
                comp.get("source_groups", 0),
                label_watcher="와쳐",
                label_group="그룹",
            )
            info_suffix = f" {count_info}" if count_info else ""
            exist_suffix = " [Cloud 기존 설정 존재]" if comp.get("already_exists") else ""
            print(f"    * {comp['name']}{info_suffix}{exist_suffix}")

    print("\n" + "=" * 60)
    print(f"컴포넌트 와쳐 사용 중인 프로젝트 수: {len(projects_with_configs)}개")
    print(f"전체 컴포넌트 설정 총합: {total_all_components}개")
    print("=" * 60)

    dashboard_path = generate_dashboard_html(
        projects_stats, config.dashboard_file, config.source_env
    )
    print(f"스캔 대시보드 리포트 생성 완료: '{dashboard_path}'")
    return dashboard_path


def print_migration_summary(
    projects_stats: list[dict[str, Any]],
    user_issue_logs: list[UserIssueLog],
    config: AppConfig,
) -> Path:
    print("\n" + "=" * 60)
    print("                      마이그레이션 요약 결과")
    print("=" * 60)
    print(f"총 대상 프로젝트 수: {len(projects_stats)}")

    projects_with_configs = [p for p in projects_stats if p.get("components")]
    failed_projects = [p for p in projects_stats if p.get("failed")]
    total_components = 0

    for project in projects_stats:
        comps = project.get("components", [])
        total_components += len(comps)
        if not comps:
            continue
        print(f"\n프로젝트: {project['key']}")
        print(f"  - 컴포넌트 설정 수: {len(comps)}")
        for comp in comps:
            count_info = format_count_info(
                comp.get("source_watchers", 0),
                comp.get("source_groups", 0),
                label_watcher="와쳐",
                label_group="그룹",
            )
            info_suffix = f" {count_info}" if count_info else ""
            status = comp.get("status", "UNKNOWN")
            print(f"    * {comp['name']}{info_suffix} -> [{status}]")

    print("\n" + "=" * 60)
    print(f"컴포넌트 와쳐 사용 중인 프로젝트 수: {len(projects_with_configs)}개")
    print(f"전체 컴포넌트 설정 총합: {total_components}개")
    print(f"실패한 프로젝트 수: {len(failed_projects)}개")
    if user_issue_logs:
        print(
            f"사용자 할당 이슈 건수: {len(user_issue_logs)}건 "
            f"(상세 내용은 '{config.log_file}' 참조)"
        )
    print("=" * 60)
    print(
        f"발생한 오류 및 사용자 할당 이슈 상세 내용은 '{config.log_file}'에서 확인하실 수 있습니다."
    )

    html_file = generate_html_report(projects_stats, config)
    print(f"상세 마이그레이션 리포트 HTML 생성 완료: {html_file}")
    return html_file


def print_verification_summary(summary_stats: dict[str, int], output_path: Path) -> None:
    print("\n" + "=" * 60)
    print("                     VERIFICATION SUMMARY")
    print("=" * 60)
    print(f"Total Projects Processed : {summary_stats['total_projects']}")
    print(f"Total Components Scanned : {summary_stats['total_components']}")
    print(f"  - MATCH                : {summary_stats['match']}")
    print(f"  - MISMATCH             : {summary_stats['mismatch']}")
    print(f"  - MISSING_IN_CLOUD     : {summary_stats['missing_in_cloud']}")
    print(f"  - MISSING_IN_DC        : {summary_stats['missing_in_dc']}")
    print(f"  - DC RETRIEVAL ERRORS  : {summary_stats['dc_error']}")
    print("=" * 60)
    print(f"Detailed comparison report saved to: {output_path}")
    print("Verification completed successfully.")
