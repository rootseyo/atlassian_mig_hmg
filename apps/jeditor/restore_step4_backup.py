#!/usr/bin/env python3
"""step4(convert_adf.py) 실행 전 Cloud 값으로 이슈 필드(기본: description)를 되돌린다.

step4 는 Cloud 에 쓰기 전에 원래 값을 결과 폴더의 이슈별 JSON(<이슈>_<필드>_<번호>.json)
`original_fields` 에 저장한다. 이 스크립트는 그 값을 다시 써 넣는다.

- 같은 이슈·필드를 step4 로 여러 번 돌렸다면 **가장 먼저 실제 반영(--real-run)한 실행**의
  original_fields 가 "step4 전" 값이다 (나중 실행의 original 은 이미 변환된 값).
- 안전장치: 지금 Cloud 값이 step4 가 만든 값과 같을 때만 되돌린다. step4 이후 누군가 수정했다면
  건너뛴다 (--force 로 무시 가능).
- 기본은 미리보기. --real-run 일 때만 쓰며, 쓰기 전 현재 Cloud 값을 restore_reports/ 에 백업한다.

인자 없이 실행하면 질문으로 안내하고, 끝에 같은 동작의 한 줄 명령을 보여 준다.
"""
import argparse
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import cli_prompt
from convert_adf import (FIELD_ID, CloudClient, cloud_config, load_environment, normalize_adf_for_comparison, save_json,
                         ssl_verification)

FIELD_HELP = 'description(기본), environment 또는 customfield_<id>'


def _run_name(path):
    # 결과 폴더 이름은 'YYYYmmddTHHMMSS-xxxxxxxx' 라서 이름순 = 실행 시간순.
    return path.parent.name


def _same(a, b):
    return normalize_adf_for_comparison(a) == normalize_adf_for_comparison(b)


def load_snapshots(reports_dir, field, cloud_url, issues=None):
    """reports_dir 아래 step4 스냅숏 중 실제 반영 실행 것만 (이슈 -> 실행 순 목록)."""
    wanted = {key.upper() for key in issues} if issues else None
    found = {}
    skipped_other_cloud = 0
    for path in sorted(Path(reports_dir).rglob(f'*_{field}_*.json'), key=lambda p: (_run_name(p), p.name)):
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or data.get('field') != field or 'original_fields' not in data:
            continue
        if data.get('dry_run', True):
            continue          # 미리보기 실행은 Cloud 를 바꾸지 않았다
        if (data.get('cloud_url') or '').rstrip('/') != cloud_url.rstrip('/'):
            skipped_other_cloud += 1
            continue
        issue = str(data.get('issue') or '').upper()
        if not issue or (wanted is not None and issue not in wanted):
            continue
        found.setdefault(issue, []).append({'path': path, 'data': data})
    return found, skipped_other_cloud


def plan_restore(snapshots, field, current, force=False):
    """한 이슈의 복원 판단. (action, reason, original) — action: RESTORE / SKIP."""
    first = snapshots[0]
    original = first['data']['original_fields'].get(field)
    if _same(current, original):
        return 'SKIP', '이미 step4 전 값과 같음', original
    produced = [s['data'].get('fields', {}).get(field) for s in snapshots if field in (s['data'].get('fields') or {})]
    if any(_same(current, value) for value in produced):
        return 'RESTORE', 'Cloud 값이 step4 가 쓴 값과 같음', original
    if force:
        return 'RESTORE', '--force: step4 이후 바뀐 값이지만 덮어씀', original
    return 'SKIP', 'step4 이후 Cloud 값이 바뀜 (다른 수정 보호, 덮어쓰려면 --force)', original


def build_parser():
    parser = argparse.ArgumentParser(description='step4 실행 전 Cloud 값으로 이슈 필드(기본 description) 되돌리기')
    parser.add_argument('issues', nargs='*', help='대상 이슈 키 (생략하면 결과 폴더에 있는 이슈 전체)')
    parser.add_argument('--env', '-e', type=str.upper, choices=('SANDBOX', 'OPS'), default='SANDBOX')
    parser.add_argument('--reports-dir', '-r', default='convert_adf_reports',
                        help='step4 결과 폴더 (기본 convert_adf_reports, 하위 실행 폴더 전체 검색)')
    parser.add_argument('--field', '-f', default='description', help=FIELD_HELP)
    parser.add_argument('--real-run', action='store_true', help='실제로 되돌림 (없으면 미리보기)')
    parser.add_argument('--force', action='store_true', help='step4 이후 Cloud 값이 바뀌었어도 되돌림')
    parser.add_argument('--output-dir', '-o', default='restore_reports', help='복원 전 백업·결과 폴더')
    parser.add_argument('--ca-bundle', help='TLS 검증용 CA 파일 (기본은 검증 생략, convert_adf.py 와 동일)')
    return parser


def interactive_args(parser):
    print('=== step4 이전 값으로 되돌리기 ===')
    args = parser.parse_args([])
    args.env = {'1': 'SANDBOX', '2': 'OPS'}[cli_prompt.menu('대상 Jira Cloud 환경', {'1': 'SANDBOX', '2': 'OPS'})]
    args.reports_dir = cli_prompt.ask('step4 결과 폴더 [기본 convert_adf_reports]: ', 'convert_adf_reports',
                                      lambda value: Path(value).is_dir(), '폴더가 없습니다. 경로를 확인하세요.')
    args.field = cli_prompt.ask('되돌릴 필드 [기본 description]: ', 'description')
    keys = cli_prompt.ask('이슈 키 (공백/쉼표로 여러 개, Enter=결과 폴더의 전체 이슈): ', optional=True)
    args.issues = [key for key in keys.replace(',', ' ').split() if key]
    args.real_run = cli_prompt.menu('실행 방식', {'1': '미리보기 (Cloud 변경 없음)', '2': '실제로 되돌리기'}) == '2'
    if args.real_run:
        args.force = cli_prompt.confirm('step4 이후 다른 사람이 수정한 이슈도 덮어쓸까요?', False)
    return args


def run(args, client):
    found, other_cloud = load_snapshots(args.reports_dir, args.field, client.base_url, args.issues)
    mode = '실제 되돌리기' if args.real_run else '미리보기'
    print(f'[복원] {args.env} {client.base_url} | 필드 {args.field} | {mode} | 대상 이슈 {len(found):,}개')
    if other_cloud:
        print(f'  (다른 Cloud 사이트의 스냅숏 {other_cloud:,}개는 제외)')
    missing = sorted({key.upper() for key in args.issues} - set(found)) if args.issues else []
    for key in missing:
        print(f'  [SKIP] {key}: 결과 폴더에 실제 반영 스냅숏이 없음')
    if not found:
        print('되돌릴 대상이 없습니다.')
        return 0 if not missing else 1

    out = Path(args.output_dir) / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S') + '-' + uuid.uuid4().hex[:8])
    results, counts = [], {'RESTORED': 0, 'WOULD_RESTORE': 0, 'SKIP': 0, 'FAILED': 0}
    for issue in sorted(found):
        snapshots = found[issue]
        record = {'issue': issue, 'field': args.field, 'source_snapshot': str(snapshots[0]['path'])}
        try:
            current = client.read_fields(issue, [args.field], expand=False).get(args.field)
            action, reason, original = plan_restore(snapshots, args.field, current, args.force)
            if action == 'RESTORE' and args.real_run:
                save_json(out / f'{issue}_{args.field}_before_restore.json',
                          {'issue': issue, 'field': args.field, 'cloud_url': client.base_url,
                           'value': current, 'restored_from': str(snapshots[0]['path'])})
                client.write_fields(issue, {args.field: original})
                after = client.read_fields(issue, [args.field], expand=False).get(args.field)
                if not _same(after, original):
                    raise RuntimeError('되돌린 뒤 재조회 값이 step4 전 값과 다름')
                status = 'RESTORED'
            else:
                status = 'WOULD_RESTORE' if action == 'RESTORE' else 'SKIP'
        except Exception as error:   # 한 이슈 실패가 전체를 멈추지 않게
            status, reason = 'FAILED', f'{type(error).__name__}: {error}'
        counts[status] += 1
        record.update(status=status, reason=reason)
        results.append(record)
        print(f'  [{status}] {client.base_url}/browse/{issue} | {reason}')

    if args.real_run:
        save_json(out / 'results.json', results)
        print(f'\n복원 전 값 백업·결과: {out}')
    print(f"\n합계: 되돌림 {counts['RESTORED']:,} | 되돌릴 예정 {counts['WOULD_RESTORE']:,} | "
          f"건너뜀 {counts['SKIP']:,} | 실패 {counts['FAILED']:,}")
    if not args.real_run and counts['WOULD_RESTORE']:
        print('실제로 되돌리려면 --real-run 을 붙여 다시 실행하세요.')
    return 1 if counts['FAILED'] or missing else 0


def main(argv=None):
    parser = build_parser()
    interactive = cli_prompt.is_interactive(argv)
    try:
        args = interactive_args(parser) if interactive else parser.parse_args(argv)
    except (EOFError, KeyboardInterrupt):
        print(cli_prompt.CANCELLED_MESSAGE)
        return cli_prompt.CANCELLED_EXIT
    if not FIELD_ID.fullmatch(args.field):
        parser.error(f'--field 는 {FIELD_HELP} 만 가능합니다: {args.field}')
    if interactive:
        cli_prompt.print_rerun_command(cli_prompt.rerun_command(parser, args, 'restore_step4_backup.py', always=('env',)))
    load_environment()
    url, auth = cloud_config(args.env)
    verify = ssl_verification(args)
    if verify is False:
        import urllib3
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    client = CloudClient(url, auth, verify=verify)
    try:
        return run(args, client)
    finally:
        client.close()


if __name__ == '__main__':
    sys.exit(main())
