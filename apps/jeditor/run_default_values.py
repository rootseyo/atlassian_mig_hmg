#!/usr/bin/env python3
"""Collect complete DefaultValue and renderer metadata before Step 5."""
import argparse
import json
from pathlib import Path
import re
import sys
from datetime import datetime
import time

import cli_prompt
from default_value_policy import (
    collect_snapshot,
    save_json,
    save_jsonl,
    save_snapshot,
    read_snapshot,
    write_default_html,
    load_cloud_field_mapping,
    load_cloud_env_urls,
    build_cloud_custom_field_url,
    build_cloud_edit_renderer_url,
    build_cloud_field_configurations_url,
    build_cloud_edit_custom_field_url,
    build_dc_custom_field_url,
    enrich_snapshot_dc_urls,
    enrich_snapshot_cloud_urls,
    resolve_dc_url,
    resolve_target_projects,
    parse_html_to_snapshot,
    default_state,
    is_non_html_row,
    is_non_html_xml,
    has_html_content,
    is_html_target_row,
    is_create_screen_target_row,
)
from make_default_values_dashboard import generate_dashboard_html, stats_from_default_snapshot
from step5_check_jeditor_templates_sql import get_db_config

SCRIPT_DIR = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--projects', '--project', '-p', default=None,
                        help='대상 프로젝트 키 또는 파일 (data/projects.txt에 포함된 프로젝트만 적용)')
    parser.add_argument('--filter-projects', help='쉼표 구분 프로젝트 목록 (우선 적용, data/projects.txt와 교집합)')
    parser.add_argument('--env', choices=('ops', 'stg'), default='ops', help='조회할 Jira DC 환경 (기본: ops)')
    parser.add_argument('--dc-url', help='Jira Data Center Base URL 직접 지정 (미지정 시 env 파일의 JIRA_DC_OPS_URL / JIRA_DC_STG_URL 등 자동 감지)')
    parser.add_argument('--cloud-env', choices=('sandbox', 'ops', 'both', 'none'),
                        help='기본값 링크를 생성할 Jira Cloud 환경 선택 (sandbox, ops, both, none). 미지정 시 대화형 선택')
    parser.add_argument('--cloud-url', help='Jira Cloud Base URL 직접 지정 (예: https://hmg-mig-test-sandbox3.atlassian.net)')
    parser.add_argument('--mapping', type=Path, help='Jira Classic 커스텀 필드 ID 매핑 HTML 파일 경로')
    parser.add_argument('--env-file', type=Path, help='Cloud URL 환경변수 파일 경로 (.env 또는 env)')
    parser.add_argument('--from-json', type=Path, help='이미 조회된 default_values.json 파일로부터 DB 접속 없이 리포트만 즉시 생성')
    parser.add_argument('--from-html', type=Path, help='기존 SQL 결과 HTML 파일로부터 DB 접속 없이 리포트만 즉시 생성')
    parser.add_argument('--output', '-o', type=Path, default=SCRIPT_DIR / 'default_values.html')
    parser.add_argument('--json-output', type=Path, default=SCRIPT_DIR / 'default_values.json')
    parser.add_argument('--dashboard-output', type=Path, default=SCRIPT_DIR / 'default_values_dashboard.html',
                        help='대시보드 출력 경로 (기본: default_values_dashboard.html)')
    parser.add_argument('--jsonl', action='store_true', default=False,
                        help='스냅샷을 JSONL(JSON Lines) 형식으로 저장 (기본 출력 파일명이 default_values.jsonl로 자동 변경)')
    parser.add_argument('--format', choices=('json', 'jsonl'), default=None,
                        help='스냅샷 저장 형식 강제 지정 (json, jsonl. 미지정 시 출력 파일 확장자로 자동 판별)')
    parser.add_argument('--sql', type=Path, default=SCRIPT_DIR / 'jeditor_default_values_all.sql')
    parser.add_argument('--batch-size', '-b', type=int, default=20, help='한 번에 조회할 프로젝트/레이아웃 수 (기본 20)')
    parser.add_argument('--cooldown', '-c', type=float, default=0.5, help='배치 사이 대기 초 (기본 0.5)')
    parser.add_argument('--query-timeout', type=int, default=120, help='SELECT 서버 실행 제한 초 (기본 120)')
    parser.add_argument('--all-types', action='store_true', default=False,
                        help='비-HTML 타입(<long>, <double>, 일반 텍스트 등)도 포함하여 리포트 생성 (기본: HTML/JEditor 대상만 포함)')
    parser.add_argument('--include-off-screen', action='store_true',
                        help='Create 화면 미배치·일부 배치·확인 불가 항목도 보고서/대시보드에 포함 (기본: DC 화면 배치 확인 항목만)')
    args = parser.parse_args()
    if args.batch_size < 1 or not 0 <= args.cooldown <= 60 or args.query_timeout < 1:
        parser.error('batch-size/timeout은 양수, cooldown은 0~60초여야 합니다.')

    if args.jsonl and args.json_output == SCRIPT_DIR / 'default_values.json':
        args.json_output = SCRIPT_DIR / 'default_values.jsonl'
    fmt = args.format or ('jsonl' if (args.jsonl or str(args.json_output).lower().endswith('.jsonl')) else 'json')

    started = time.monotonic()
    def log(message):
        print(f'[{datetime.now():%H:%M:%S}] {message}', flush=True)

    # 1. 실행 모드 및 기존 결과 파일 확인
    target_from_json = args.from_json
    target_from_html = args.from_html
    existing_json = (
        args.json_output if args.json_output.is_file() else (
            SCRIPT_DIR / 'default_values.json' if (SCRIPT_DIR / 'default_values.json').is_file() else (
                SCRIPT_DIR / 'default_values.jsonl' if (SCRIPT_DIR / 'default_values.jsonl').is_file() else None
            )
        )
    )
    existing_html = args.output if args.output.is_file() else (SCRIPT_DIR / 'default_values.html' if (SCRIPT_DIR / 'default_values.html').is_file() else None)

    # CLI 인자로 모드가 지정되지 않았고 터미널 실행이며 기존 파일이 감지된 경우 대화형으로 모드 선택
    prompted = False
    if not target_from_json and not target_from_html and cli_prompt.can_prompt():
        cand_file = existing_json or existing_html
        if cand_file:
            try:
                mode_sel = cli_prompt.menu('[실행 모드 선택]', {
                    '1': f'기존 결과 파일로 리포트만 즉시 재생성 (DB 조회 생략 · {cand_file.name})',
                    '2': 'DB에서 새로 기본값/Renderer 조회 (최신 projects.txt 대상)',
                })
            except (EOFError, KeyboardInterrupt):
                print(cli_prompt.CANCELLED_MESSAGE, file=sys.stderr)
                return cli_prompt.CANCELLED_EXIT
            prompted = True

            if mode_sel == '1':
                if existing_json:
                    target_from_json = args.from_json = existing_json
                else:
                    target_from_html = args.from_html = existing_html

    # 2. Jira Cloud & Data Center 환경 및 매핑 설정 준비
    cloud_urls = load_cloud_env_urls(args.env_file)
    dc_url = resolve_dc_url(cloud_urls, args.env, args.dc_url)
    if dc_url:
        log(f'Jira DC 링크 활성화: {args.env.upper()}({dc_url})')

    sandbox_url = cloud_urls.get('JIRA_CLOUD_SANDBOX_URL', '')
    ops_url = cloud_urls.get('JIRA_CLOUD_OPS_URL', '')
    if args.cloud_url:
        cloud_env = 'custom'
        custom_url = args.cloud_url.rstrip('/')
    elif args.cloud_env:
        cloud_env = args.cloud_env
        custom_url = ''
    elif cli_prompt.can_prompt():
        default_sel = '1' if sandbox_url else ('2' if ops_url else '4')
        try:
            sel = cli_prompt.menu('[Jira Cloud 기본값 설정 링크 대상 환경 선택]', {
                '1': f'Sandbox   : {sandbox_url or "(URL 없음)"}',
                '2': f'Cloud Ops : {ops_url or "(URL 없음)"}',
                '3': 'Both      : Sandbox & Ops 둘 다 표시',
                '4': 'None      : 링크 생성 안 함',
            }, default_sel)
        except (EOFError, KeyboardInterrupt):
            print(cli_prompt.CANCELLED_MESSAGE, file=sys.stderr)
            return cli_prompt.CANCELLED_EXIT
        env_map = {'1': 'sandbox', '2': 'ops', '3': 'both', '4': 'none'}
        cloud_env = args.cloud_env = env_map[sel]
        custom_url = ''
        prompted = True
    else:
        # 비대화형(CI 등) 환경에서의 자동 감지
        if sandbox_url and ops_url:
            cloud_env = 'both'
        elif sandbox_url:
            cloud_env = 'sandbox'
        elif ops_url:
            cloud_env = 'ops'
        else:
            cloud_env = 'none'
        custom_url = ''

    mapping, mapping_path = ({}, None)
    if cloud_env != 'none':
        mapping, mapping_path = load_cloud_field_mapping(args.mapping)
        target_desc = custom_url if cloud_env == 'custom' else (
            f'Sandbox({sandbox_url})' if cloud_env == 'sandbox' else (
                f'Cloud Ops({ops_url})' if cloud_env == 'ops' else f'Both(Sandbox={sandbox_url}, Ops={ops_url})'
            )
        )
        log(f'Jira Cloud 링크 활성화: {target_desc} / 매핑 파일: {mapping_path.name if mapping_path else "없음"} ({len(mapping)}개 매핑)')
        if not mapping:
            log('주의: 커스텀 필드 ID 매핑 파일을 찾을 수 없거나 매핑 정보가 없어 링크가 생성되지 않을 수 있습니다.')

    if prompted:
        cli_prompt.print_rerun_command(cli_prompt.rerun_command(parser, args, 'run_default_values.py'))

    cloud_info = dict(
        env=cloud_env,
        sandbox_url=custom_url if cloud_env == 'custom' else sandbox_url,
        ops_url=custom_url if cloud_env == 'custom' else ops_url,
        custom_url=custom_url,
        dc_env=args.env,
        dc_url=dc_url,
        mapping=mapping,
        mapping_file=str(mapping_path) if mapping_path else '',
    )

    try:
        outputs = (args.output, args.json_output, args.dashboard_output)
        if len({path.resolve() for path in outputs}) != len(outputs):
            raise ValueError('HTML, JSON과 대시보드 출력 경로는 서로 달라야 합니다.')

        def write_dashboard(snapshot):
            args.dashboard_output.parent.mkdir(parents=True, exist_ok=True)
            stats = stats_from_default_snapshot(snapshot, args.output, html_only=not args.all_types, create_screen_only=not args.include_off_screen)
            log(f'최신 프로젝트 대시보드 저장 시작: {args.dashboard_output}')
            dashboard_mapping = {key: value if value.startswith('customfield_') else 'customfield_' + value
                                 for key, value in mapping.items() if key.startswith('customfield_') and value}
            generate_dashboard_html(stats, args.dashboard_output, dashboard_mapping)
            log(f'대시보드 저장 완료: {args.dashboard_output}')

        def log_screen_scope(snapshot):
            rows = snapshot.get('defaults', [])
            confirmed = sum(is_create_screen_target_row(row) for row in rows)
            log(f'DC Create 화면 확인: {confirmed:,}/{len(rows):,}행. Cloud 화면 배치는 별도 검증이 필요합니다.')
            if not args.include_off_screen:
                log('화면 미배치·일부 배치·확인 불가 항목은 보고서에서 제외합니다. 전체 진단: --include-off-screen')
            if rows and not any(row.get('create_screen_check_version') == 3 for row in rows):
                log('주의: 기존 결과에는 개선된 화면 검증 정보가 없습니다. DB 신규 조회가 필요합니다.')
                if not args.include_off_screen:
                    raise ValueError('기존 결과의 화면 정보로는 대상 판정이 불가능합니다. DB 신규 조회를 선택하거나 --include-off-screen으로 전체 진단 보고서를 생성하세요.')

        # 항상 실행 시점의 상위 프로젝트 목록을 기준으로 범위를 제한한다.
        default_proj_file = SCRIPT_DIR.parent.parent / 'data' / 'projects.txt'
        latest_projects = resolve_target_projects(default_file=default_proj_file)
        if not latest_projects:
            raise ValueError(f'최신 프로젝트 목록이 비어 있거나 없습니다: {default_proj_file}')
        latest_set = set(latest_projects)
        requested = resolve_target_projects(args.projects, args.filter_projects) if (args.projects or args.filter_projects) else latest_projects
        outside = sorted(set(requested) - latest_set)
        if outside:
            log(f'최신 프로젝트 목록에 없어 제외: {", ".join(outside)}')
        projects = [project for project in requested if project in latest_set]
        if not projects:
            raise ValueError('최신 프로젝트 목록과 일치하는 대상 프로젝트가 없습니다.')
        log(f'최신 프로젝트 목록 적용: {default_proj_file} / 대상 {len(projects)}개')

        # 3-A. [고속 모드] 기존 SQL 조회 결과(JSON/JSONL 또는 HTML)가 주어지면 DB 조회 건너뜀
        if target_from_json or target_from_html:
            target_projects = projects
            if target_projects:
                proj_desc = ', '.join(target_projects[:8]) + (' 외...' if len(target_projects) > 8 else '')
                log(f'🎯 대상 프로젝트 조건 필터 설정: {len(target_projects)}개 프로젝트 ({proj_desc})')

            if target_from_json:
                log(f'기존 스냅샷 파일 로드 중 (DB 조회 생략): {target_from_json}')
                snapshot = read_snapshot(target_from_json, target_projects=target_projects, progress=log)
            else:
                log(f'기존 HTML 결과 파싱 중 (DB 조회 생략): {target_from_html}')
                snapshot = parse_html_to_snapshot(target_from_html, args.env, target_projects=target_projects)

            if target_projects:
                matched_count = len(snapshot.get('defaults', []))
                log(f'🎯 필터 적용 결과: {matched_count:,}개 기본값 항목 매칭')

            # 스트리밍/폴백 파서에 관계없이 프로젝트별 메타데이터도 같은 범위로 제한한다.
            selected = set(target_projects)
            for key in ('defaults', 'renderer_schemes', 'create_screen_items'):
                if isinstance(snapshot.get(key), list):
                    snapshot[key] = [row for row in snapshot[key]
                                     if str(row.get('project_key') or '').upper() in selected]
            checked = {str(project).upper() for project in snapshot.get('checked_projects', [])}
            snapshot['checked_projects'] = sorted(checked & selected)
            missing = sorted(selected - checked)
            if missing:
                log(f'주의: 기존 결과에 조회 기록이 없는 프로젝트 {len(missing)}개: {", ".join(missing)}. 최신 데이터는 DB 신규 조회가 필요합니다.')

            snapshot['cloud_info'] = {k: v for k, v in cloud_info.items() if k != 'mapping'}
            snapshot['dc_url'] = dc_url
            snapshot['dc_env'] = args.env
            enrich_snapshot_dc_urls(snapshot, dc_url)
            enrich_snapshot_cloud_urls(snapshot, cloud_info)

            if not args.all_types:
                for row in snapshot.get('defaults', []):
                    if not is_html_target_row(row):
                        row['value_state'] = 'EMPTY'
                    elif 'value_state' not in row or not row['value_state']:
                        row['value_state'] = default_state(row)

            args.output.parent.mkdir(parents=True, exist_ok=True)
            log_screen_scope(snapshot)
            log(f'HTML 리포트 저장 시작: {args.output}')
            write_default_html(args.output, snapshot, cloud_info=cloud_info, html_only=not args.all_types, create_screen_only=not args.include_off_screen)
            html_size_mb = args.output.stat().st_size / (1024 * 1024)
            log(f'HTML 저장 완료 ({html_size_mb:.1f} MB), 스냅샷 저장 시작: {args.json_output.name} (형식: {fmt.upper()})')
            save_snapshot(args.json_output, snapshot, progress=log, format=fmt)
            write_dashboard(snapshot)
            log(f'리포트 생성 완료 / {time.monotonic() - started:.1f}초 / HTML: {args.output} / 스냅샷: {args.json_output}')
            return 0

        # 2-B. DB 신규 조회 모드
        # Invalidate the previous success record before a new collection starts.
        save_snapshot(args.json_output, dict(schema_version=1, complete=False, environment=args.env, checked_projects=[]), format=fmt)
        log(f'기본값/Renderer 조회 시작: {len(projects)}개 프로젝트 / 배치 {args.batch_size} / 대기 {args.cooldown:g}초 / SQL 제한 {args.query_timeout}초')
        snapshot = collect_snapshot(get_db_config(), projects, args.env, args.sql, batch_size=args.batch_size, cooldown=args.cooldown, query_timeout=args.query_timeout, progress=log)

        # 2. Cloud 커스텀 필드 ID 및 링크 매핑 주입
        snapshot['cloud_info'] = {k: v for k, v in cloud_info.items() if k != 'mapping'}
        snapshot['dc_url'] = dc_url
        snapshot['dc_env'] = args.env
        enrich_snapshot_dc_urls(snapshot, dc_url)
        enrich_snapshot_cloud_urls(snapshot, cloud_info)

        if not args.all_types:
            for row in snapshot.get('defaults', []):
                if not is_html_target_row(row):
                    row['value_state'] = 'EMPTY'

        args.output.parent.mkdir(parents=True, exist_ok=True)
        log_screen_scope(snapshot)
        log(f'HTML 리포트 저장 시작: {args.output}')
        write_default_html(args.output, snapshot, cloud_info=cloud_info, html_only=not args.all_types, create_screen_only=not args.include_off_screen)
        html_size_mb = args.output.stat().st_size / (1024 * 1024)
        log(f'HTML 저장 완료 ({html_size_mb:.1f} MB), 스냅샷 저장 시작: {args.json_output.name} (형식: {fmt.upper()})')
        save_snapshot(args.json_output, snapshot, progress=log, format=fmt)
        write_dashboard(snapshot)
        log(f'전체 완료 / {time.monotonic() - started:.1f}초 / HTML: {args.output} / 스냅샷: {args.json_output}')
        print('다음: python step5_check_jeditor_templates_sql.py --env ' + args.env)
    except Exception as error:
        print(f'오류: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
