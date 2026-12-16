#!/usr/bin/env python3
"""Jira Cloud 이슈와 조회 계정을 GET 요청으로 확인한다."""
import argparse
import sys

import cli_prompt
from convert_adf import (
    FIELD_ID, ISSUE_KEY, CloudClient, cloud_config, load_environment,
    split_issue_keys, ssl_verification, value_summary,
)


def get_json(client, path, **params):
    with client.request('GET', '/rest/api/3/' + path, params=params,
                        allow_redirects=False) as response:
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError('Jira 응답 형식을 확인하세요.')
        return data


def check_issue(client, key, field_ids):
    print(f'\n[READ] {client.base_url}/browse/{key}')
    requested = ['summary', 'status', 'issuetype', 'assignee', 'attachment', *field_ids]
    try:
        issue = get_json(client, 'issue/' + key, fields=','.join(requested), expand='names,schema')
    except RuntimeError as error:
        if getattr(error, 'status_code', None) != 404:
            raise
        print(f'[이슈 조회 실패] {error}')
        project_key = key.rsplit('-', 1)[0]
        print(f'[추가 확인] {project_key} 프로젝트 조회')
        try:
            project = get_json(client, 'project/' + project_key)
        except RuntimeError as project_error:
            print(f'[프로젝트 조회 실패] {project_error}')
            if getattr(project_error, 'status_code', None) in (403, 404):
                print('Cloud 사이트, 이관된 프로젝트 키와 계정의 Browse Projects 권한을 확인하세요.')
            return 1
        print(f"[프로젝트 조회 성공] {project['key']} | {project['name']}")
        print('이슈의 이관 여부, 변경된 키와 이슈 보안 설정을 확인하세요.')
        return 1

    fields = issue['fields']
    print(f"[조회 성공] {issue['key']} | ID {issue['id']} | {fields.get('summary', '')}")
    if issue['key'] != key:
        print(f"[현재 키] {client.base_url}/browse/{issue['key']}")
    print('유형', (fields.get('issuetype') or {}).get('name', '-'))
    print('상태', (fields.get('status') or {}).get('name', '-'))
    print('담당자', (fields.get('assignee') or {}).get('displayName', '미지정 또는 조회 불가'))
    print('첨부파일', len(fields.get('attachment') or []), '개')
    for field in field_ids:
        label = issue.get('names', {}).get(field, field)
        summary = value_summary(fields[field]) if field in fields else '응답에 필드 없음'
        print(f'[FIELD] {label} ({field}) | {summary}')
    return 0


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('keys', nargs='*', help='Cloud 이슈 키')
    parser.add_argument('--issue', help='여러 건은 쉼표로 구분')
    parser.add_argument('--env', '-e', type=str.upper, choices=('SANDBOX', 'OPS'), default='SANDBOX')
    parser.add_argument('--field', action='append', help='Cloud 필드 ID, 여러 번 지정 가능 (기본 description)')
    tls = parser.add_mutually_exclusive_group()
    tls.add_argument('--ca-bundle', help='사내 CA 인증서 파일 경로')
    tls.add_argument('--insecure', action='store_true', help='인증서 검증 생략 (변환기 기본 설정)')
    args = parser.parse_args(argv)
    interactive = cli_prompt.is_interactive(argv)
    if interactive:
        print('Jira Cloud 이슈 조회 (읽기 전용)')
        choices = {'1': 'SANDBOX', '2': 'OPS'}
        args.env = choices[cli_prompt.menu('대상 Jira Cloud 환경', choices)]
    if args.keys and args.issue:
        parser.error('위치 인자와 --issue 중 하나로 이슈를 지정하세요.')
    raw = args.issue or ' '.join(args.keys)
    if not raw:
        raw = cli_prompt.ask(
            'Cloud 이슈 번호 (쉼표/공백 구분, 예: VPTRACK-24): ',
            valid=lambda s: bool(split_issue_keys(s)) and all(ISSUE_KEY.fullmatch(k) for k in split_issue_keys(s)),
            error='ABC-123 형식으로 입력하세요.',
        )
    keys = list(dict.fromkeys(split_issue_keys(raw)))
    if not keys or not all(ISSUE_KEY.fullmatch(key) for key in keys):
        parser.error('이슈 키를 VPTRACK-24 형식으로 입력하세요.')
    if not all(FIELD_ID.fullmatch(field) for field in args.field or []):
        parser.error('description, environment 또는 customfield_숫자 형식으로 입력하세요.')
    args.issue = ','.join(keys)
    if interactive:
        command = cli_prompt.rerun_command(parser, args, 'check_cloud_issue.py', always=('env',))
        cli_prompt.print_rerun_command(command)
    return args, keys


def main(argv=None):
    try:
        args, keys = parse_args(argv)
        load_environment()
        url, auth = cloud_config(args.env)
        verify = ssl_verification(args)
        if verify is False:
            import urllib3
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
            print('[SSL] 인증서 및 호스트 이름 검증 생략 (변환기 기본값)')
        print(f'[실행 환경] {args.env} | {url} | {auth[0]} | 이슈 {len(keys)}개')
        client = CloudClient(url, auth, verify=verify)
        try:
            print('[API 테스트] Cloud 계정 인증 확인 중...')
            user = get_json(client, 'myself')
            if not user.get('accountId'):
                raise ValueError('로그인 계정을 확인할 수 없습니다.')
            print(f"[API 테스트] 성공 | {user.get('displayName', '')} | {user['accountId']}")
            failed = 0
            for key in keys:
                try:
                    failed += check_issue(client, key, args.field or ['description'])
                except (RuntimeError, ValueError, KeyError, OSError) as error:
                    print(f'[FAILED] {key} | {error}')
                    failed += 1
            print(f'\n[완료] 이슈 조회 성공 {len(keys) - failed}건 | 실패 {failed}건')
            return int(failed > 0)
        finally:
            client.close()
    except (EOFError, KeyboardInterrupt):
        return 130
    except (RuntimeError, ValueError, KeyError, OSError) as error:
        if str(error).startswith('SSLError:'):
            print('[오류] TLS 연결 실패. 사내 CA 인증서가 필요하면 --ca-bundle 경로를 지정하세요.', file=sys.stderr)
            return 1
        print(f'[오류] {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
