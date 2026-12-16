#!/usr/bin/env python3
"""step4 스냅숏이 없을 때: Jira Cloud 변경 기록(History)으로 step4 이전 description 을 되돌린다.

원리
- Jira 는 필드를 바꿀 때마다 변경 기록에 '이전 값(fromString)'을 남긴다 (description 은 wiki 문법 문자열).
- step4 를 돌린 계정(기본: 이 스크립트가 쓰는 API 계정 = /myself)의 **첫 description 변경**의 이전 값이
  곧 "step4 전" 내용이다.
- 그 wiki 문자열을 REST API v2 로 PUT 하면 Jira 가 서식 있는 본문(ADF)으로 바꿔 저장한다.

한계 (스냅숏 복원보다 덜 정확함)
- 변경 기록은 wiki 문법으로 보관되므로, ADF → wiki → ADF 를 거치며 일부 서식(글자 배경색, 복잡한 표 등)이
  원래와 조금 다를 수 있다. 미리보기에서 되돌릴 내용을 파일로 저장하니 먼저 확인할 것.

안전장치
- 마지막 description 변경이 step4 계정이 아니면(이후 사람이 수정) 건너뛴다 (--force 로 무시).
- 기본은 미리보기. --real-run 일 때만 쓰며, 쓰기 전 현재 값(ADF)을 restore_reports/ 에 백업한다.

인자 없이 실행하면 질문으로 안내하고, 끝에 같은 동작의 한 줄 명령을 보여 준다.
"""
import argparse
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import cli_prompt
from convert_adf import CloudClient, cloud_config, load_environment, save_json, ssl_verification

FIELDS = ('description', 'environment')   # wiki 렌더러를 쓰는 시스템 필드 (v2 에 wiki 로 쓰면 서식이 살아남)


def _issue_path(issue, suffix=''):
    return '/rest/api/{v}/issue/' + quote(issue, safe='') + suffix


def get_json(client, path, **params):
    response = client.request('GET', path, params=params or None)
    try:
        return response.json()
    finally:
        response.close()


def field_changes(client, issue, field):
    """이 이슈의 field 변경 기록 (오래된 순): [{'created', 'author', 'author_name', 'from', 'to'}]."""
    changes, start = [], 0
    while True:
        data = get_json(client, _issue_path(issue, '/changelog').format(v=3), startAt=start, maxResults=100)
        for history in data.get('values', []):
            author = history.get('author') or {}
            for item in history.get('items', []):
                if (item.get('fieldId') or item.get('field')) == field:
                    changes.append({'created': history.get('created', ''), 'author': author.get('accountId'),
                                    'author_name': author.get('displayName', ''),
                                    'from': item.get('fromString'), 'to': item.get('toString')})
        start += len(data.get('values', []))
        if data.get('isLast', True) or not data.get('values'):
            break
    return sorted(changes, key=lambda change: change['created'])


def plan_restore(changes, author, since=None, force=False):
    """(action, reason, 되돌릴 wiki 문자열 또는 None, 기준 변경)."""
    mine = [c for c in changes if c['author'] == author and (not since or c['created'][:10] >= since)]
    if not mine:
        return 'SKIP', 'step4 계정의 변경 기록 없음', None, None
    first, last = mine[0], changes[-1]
    if last['author'] != author and not force:
        return ('SKIP', f"step4 이후 {last['author_name'] or last['author']} 가 수정함 ({last['created'][:16]}) "
                        '- 덮어쓰려면 --force', None, first)
    if (last['to'] or '') == (first['from'] or ''):
        return 'SKIP', '이미 step4 전 내용과 같음', None, first
    reason = f"{first['created'][:16]} {first['author_name']} 의 첫 변경 이전 값으로"
    if last['author'] != author:
        reason += ' (--force: 이후 수정 덮어씀)'
    return 'RESTORE', reason, first['from'], first


def build_parser():
    parser = argparse.ArgumentParser(description='Jira 변경 기록으로 step4 이전 description 되돌리기')
    parser.add_argument('issues', nargs='*', help='대상 이슈 키')
    parser.add_argument('--jql', help='대상 이슈를 JQL 로 지정 (예: "project = ABC AND updated >= 2026-12-01")')
    parser.add_argument('--env', '-e', type=str.upper, choices=('SANDBOX', 'OPS'), default='SANDBOX')
    parser.add_argument('--field', '-f', choices=FIELDS, default='description')
    parser.add_argument('--author', help='step4 를 실행한 계정 accountId (기본: 이 스크립트의 API 계정)')
    parser.add_argument('--since', help='이 날짜(YYYY-MM-DD) 이후 변경만 step4 로 봄 (예: step4 첫 실행일)')
    parser.add_argument('--real-run', action='store_true', help='실제로 되돌림 (없으면 미리보기)')
    parser.add_argument('--force', action='store_true', help='step4 이후 다른 사람이 수정했어도 되돌림')
    parser.add_argument('--output-dir', '-o', default='restore_reports', help='미리보기 내용·백업·결과 폴더')
    parser.add_argument('--ca-bundle', help='TLS 검증용 CA 파일 (기본은 검증 생략, convert_adf.py 와 동일)')
    return parser


def interactive_args(parser):
    print('=== 변경 기록(History)으로 step4 이전 값 되돌리기 ===')
    args = parser.parse_args([])
    args.env = {'1': 'SANDBOX', '2': 'OPS'}[cli_prompt.menu('대상 Jira Cloud 환경', {'1': 'SANDBOX', '2': 'OPS'})]
    keys = cli_prompt.ask('이슈 키 (공백/쉼표로 여러 개, Enter=JQL 로 지정): ', optional=True)
    args.issues = [key for key in keys.replace(',', ' ').split() if key]
    if not args.issues:
        args.jql = cli_prompt.ask('JQL: ')
    args.since = cli_prompt.ask('step4 첫 실행일 (YYYY-MM-DD, Enter=제한 없음): ', optional=True) or None
    args.real_run = cli_prompt.menu('실행 방식', {'1': '미리보기 (Cloud 변경 없음)', '2': '실제로 되돌리기'}) == '2'
    if args.real_run:
        args.force = cli_prompt.confirm('step4 이후 다른 사람이 수정한 이슈도 덮어쓸까요?', False)
    return args


def run(args, client):
    author = args.author or get_json(client, '/rest/api/3/myself').get('accountId')
    issues = [key.upper() for key in args.issues] + (list(client.search_keys(args.jql)) if args.jql else [])
    issues = list(dict.fromkeys(issues))
    mode = '실제 되돌리기' if args.real_run else '미리보기'
    print(f'[복원] {args.env} {client.base_url} | 필드 {args.field} | step4 계정 {author} | {mode} | 이슈 {len(issues):,}개')
    if not issues:
        print('대상 이슈가 없습니다.')
        return 0

    out = Path(args.output_dir) / ('history-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S') + '-' + uuid.uuid4().hex[:8])
    results, counts = [], {'RESTORED': 0, 'WOULD_RESTORE': 0, 'SKIP': 0, 'FAILED': 0}
    for issue in issues:
        record = {'issue': issue, 'field': args.field}
        try:
            action, reason, wiki, base = plan_restore(field_changes(client, issue, args.field), author,
                                                      args.since, args.force)
            if action == 'RESTORE':
                # 되돌릴 내용을 파일로 남겨 미리보기 때 눈으로 확인할 수 있게 한다.
                (out / 'preview').mkdir(parents=True, exist_ok=True)
                (out / 'preview' / f'{issue}_{args.field}.txt').write_text(wiki or '', encoding='utf-8')
                record['based_on_change'] = base['created']
            if action == 'RESTORE' and args.real_run:
                current = client.read_fields(issue, [args.field], expand=False).get(args.field)
                save_json(out / f'{issue}_{args.field}_before_restore.json',
                          {'issue': issue, 'field': args.field, 'cloud_url': client.base_url, 'value': current})
                response = client.request('PUT', _issue_path(issue).format(v=2), params={'notifyUsers': 'false'},
                                          json={'fields': {args.field: wiki or None}})
                response.close()
                status = 'RESTORED'
            else:
                status = 'WOULD_RESTORE' if action == 'RESTORE' else 'SKIP'
        except Exception as error:   # 한 이슈 실패가 전체를 멈추지 않게
            status, reason = 'FAILED', f'{type(error).__name__}: {error}'
        counts[status] += 1
        record.update(status=status, reason=reason)
        results.append(record)
        print(f'  [{status}] {client.base_url}/browse/{issue} | {reason}')

    if out.exists():
        save_json(out / 'results.json', results)
        print(f'\n되돌릴 내용(preview/*.txt)·백업·결과: {out}')
    print(f"\n합계: 되돌림 {counts['RESTORED']:,} | 되돌릴 예정 {counts['WOULD_RESTORE']:,} | "
          f"건너뜀 {counts['SKIP']:,} | 실패 {counts['FAILED']:,}")
    if not args.real_run and counts['WOULD_RESTORE']:
        print('preview 폴더의 내용을 확인한 뒤, 실제로 되돌리려면 --real-run 을 붙여 다시 실행하세요.')
    return 1 if counts['FAILED'] else 0


def main(argv=None):
    parser = build_parser()
    interactive = cli_prompt.is_interactive(argv)
    try:
        args = interactive_args(parser) if interactive else parser.parse_args(argv)
    except (EOFError, KeyboardInterrupt):
        print(cli_prompt.CANCELLED_MESSAGE)
        return cli_prompt.CANCELLED_EXIT
    if not args.issues and not args.jql:
        parser.error('이슈 키나 --jql 중 하나는 필요합니다.')
    if interactive:
        cli_prompt.print_rerun_command(cli_prompt.rerun_command(parser, args, 'restore_from_history.py', always=('env',)))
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
