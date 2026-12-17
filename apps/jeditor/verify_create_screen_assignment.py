#!/usr/bin/env python3
"""Run the six DC screen verification SELECTs in one DB session and report to HTML."""
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(next(_p for _p in _Path(__file__).resolve().parents if (_p / "env.py").is_file())))
import env as _env  # noqa: E402  접속 정보는 루트 .env 하나 (env.py 가 os.environ 에 올림)
import argparse
from collections import Counter
from datetime import datetime
from html import escape
import os
from pathlib import Path
import re
import sys
import tempfile
import time


SCRIPT_DIR = Path(__file__).resolve().parent


def split_sql(source):
    """Split statements without treating comments or quoted semicolons as separators."""
    result, buffer = [], []
    quote = None
    i = 0
    while i < len(source):
        char = source[i]
        if quote:
            buffer.append(char)
            if char == '\\' and i + 1 < len(source):
                i += 1
                buffer.append(source[i])
            elif char == quote:
                if i + 1 < len(source) and source[i + 1] == quote:
                    i += 1
                    buffer.append(source[i])
                else:
                    quote = None
        elif char in ("'", '"', '`'):
            quote = char
            buffer.append(char)
        elif source.startswith('--', i) and (i + 2 == len(source) or source[i + 2].isspace()):
            newline = source.find('\n', i)
            i = len(source) if newline < 0 else newline
            buffer.append('\n')
            continue
        elif char == '#':
            newline = source.find('\n', i)
            i = len(source) if newline < 0 else newline
            buffer.append('\n')
            continue
        elif source.startswith('/*', i):
            end = source.find('*/', i + 2)
            if end < 0:
                raise ValueError('닫히지 않은 SQL 주석')
            i = end + 2
            buffer.append(' ')
            continue
        elif char == ';':
            text = ''.join(buffer).strip()
            if text:
                result.append(text)
            buffer = []
        else:
            buffer.append(char)
        i += 1
    if quote:
        raise ValueError('닫히지 않은 SQL 문자열')
    text = ''.join(buffer).strip()
    if text:
        result.append(text)
    return result


def verification_queries(path):
    statements = split_sql(path.read_text(encoding='utf-8-sig'))
    queries = []
    for statement in statements:
        if re.fullmatch(r"SET\s+@verify_(project_key|field_id|issue_type_id)\s*=\s*(?:NULL|'[^']*')", statement, re.I):
            continue  # SQL의 예제 입력 대신 CLI 인자를 바인딩한다.
        index = len(queries)
        if not re.match(r"SELECT\s+'\[" + str(index) + r"\] ", statement, re.I):
            raise ValueError('검증 SQL은 [0]~[5] 순서의 SELECT만 지원합니다.')
        queries.append(statement)
    if len(queries) != 6:
        raise ValueError('검증 SQL에 SELECT 6개가 필요합니다.')
    return queries


def cell_html(value):
    if value is None:
        return '<span class="null">NULL</span>'
    return escape(str(value)) if value != '' else '<span class="null">(빈 문자열)</span>'


import cli_prompt
from common_utils import get_db_config_from_env, load_env_file


def load_db_config(env_file=None):
    if env_file:
        if not env_file.is_file():
            raise ValueError(f'환경 파일 없음: {env_file}')
        _env.load_file(env_file, override=True)
    else:
        # 기존 도구와 같은 JIRA_DB_* 키. 프로세스 환경변수를 우선한다.
        load_env_file(SCRIPT_DIR, override=False)  # 루트 .env
    config = get_db_config_from_env()
    if any(not config[key] for key in ('host', 'user', 'database')):
        raise ValueError('JIRA_DB_HOST, JIRA_DB_USER, JIRA_DB_NAME을 설정하세요.')
    return config


def write_report(conn, args, queries, output):
    """Stream each result into HTML. A failed SELECT is recorded and does not hide other stages."""
    errors = 0
    with output.open('w', encoding='utf-8') as report:
        report.write('''<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>Jira DC 화면 배치 검증</title><style>
body{font:14px system-ui;margin:24px;color:#172b4d}h2{margin-top:32px}
.wrap{overflow:auto;max-height:650px;border:1px solid #ddd}table{border-collapse:collapse;white-space:nowrap}
td,th{border:1px solid #ddd;padding:7px;text-align:left;vertical-align:top}
th{position:sticky;top:0;background:#eef2ff}.null{color:#b42318;font-weight:600}
.notice{padding:12px;background:#fff6db}.error{padding:12px;background:#fee4e2}
pre{white-space:pre-wrap;overflow-wrap:anywhere}.summary{padding:10px;background:#eef2ff}
</style></head><body><h1>Jira DC 화면 배치 검증</h1>''')
        report.write('<p>' + escape(datetime.now().isoformat(timespec='seconds')) + '</p>')
        report.write('<p>입력 프로젝트: <strong>' + escape(args.project) + '</strong> · 입력 DC 필드: <strong>'
                     + escape(args.field) + '</strong> · 이슈 유형: ' + escape(args.issue_type or '전체 DB 이슈 유형') + '</p>')
        report.write('<p class="notice">DC DB 화면 스킴 검증입니다. Cloud 화면 배치는 확인하지 않습니다. '
                     '이슈 유형을 생략하면 해당 프로젝트에서 사용하지 않는 유형도 포함됩니다. '
                     '중복 매핑이 있으면 여러 행을 함께 확인하세요. NULL은 빨간색으로 표시합니다.</p>')
        report.write('<nav>' + ' · '.join(f'<a href="#step-{i}">[{i}]</a>' for i in range(6)) + '</nav>')
        for index, query in enumerate(queries):
            started = time.monotonic()
            count, statuses = 0, Counter()
            table_open = False
            title = re.match(r"SELECT\s+'([^']+)'", query, re.I).group(1)
            report.write(f'<section id="step-{index}"><h2>{escape(title)}</h2>')
            print(f'[{index}] 조회 시작: {title}', flush=True)
            try:
                with conn.cursor() as cursor:
                    cursor.execute(query)
                    columns = [item[0] for item in cursor.description]
                    report.write('<div class="wrap"><table><thead><tr>' + ''.join('<th>' + escape(c) + '</th>' for c in columns) + '</tr></thead><tbody>')
                    table_open = True
                    while True:
                        rows = cursor.fetchmany(500)
                        if not rows:
                            break
                        for row in rows:
                            count += 1
                            if row.get('screen_check'):
                                statuses[str(row['screen_check'])] += 1
                            if count <= args.max_rows:
                                report.write('<tr>' + ''.join('<td>' + cell_html(row.get(c)) + '</td>' for c in columns) + '</tr>')
                            if index == 0 and count == 1:
                                issues = []
                                if row.get('project_id') is None:
                                    issues.append('입력 프로젝트가 DB에서 조회되지 않았습니다.')
                                actual_id = row.get('customfield_numeric_id')
                                if actual_id is None:
                                    issues.append('입력 DC 필드가 DB에서 조회되지 않았습니다. requested_field는 입력값이며 조회 성공을 의미하지 않습니다.')
                                elif str(actual_id) != args.field.removeprefix('customfield_'):
                                    issues.append('입력 필드와 조회한 숫자 ID가 다릅니다.')
                                if args.issue_type and row.get('requested_issue_type_name') is None:
                                    issues.append('입력 이슈 유형 ID가 DB에서 조회되지 않았습니다.')
                                input_issues = issues
                    report.write('</tbody></table></div>')
                    table_open = False
                    if index == 0:
                        for issue in input_issues if count else ['입력 검증 결과가 0행입니다.']:
                            report.write('<p class="error">' + escape(issue) + '</p>')
            except Exception as exc:
                if table_open:
                    report.write('</tbody></table></div>')
                errors += 1
                # 접속 문자열과 비밀번호는 출력하지 않는다.
                message = str(exc)
                password = os.getenv('JIRA_DB_PASSWORD', '')
                if password:
                    message = message.replace(password, '[REDACTED]')
                report.write('<p class="error">조회 실패: ' + escape(message) + '</p>')
                print(f'[{index}] 조회 실패 — HTML의 오류 내용을 확인하세요.', flush=True)
            report.write(f'<p class="summary">수신 {count:,}행 · 표시 {min(count, args.max_rows):,}행 · {time.monotonic() - started:.1f}초</p>')
            if count > args.max_rows:
                report.write('<p>표시 한도를 초과했습니다. 전체 행이 필요하면 --max-rows 값을 늘려 다시 실행하세요.</p>')
            if statuses:
                report.write('<p>' + escape(' · '.join(f'{key}: {value}' for key, value in sorted(statuses.items()))) + '</p>')
            report.write('<details><summary>실행 SELECT</summary><pre>' + escape(query) + '</pre></details></section>')
            report.flush()
            print(f'[{index}] 수신 {count:,}행', flush=True)
        report.write(f'<p>완료 · 실패 단계: {errors}개</p></body></html>')
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', '-p', help='프로젝트 키 1개 (생략 시 대화형 입력)')
    parser.add_argument('--field', '-f', help='DC 필드 ID: customfield_17650 또는 17650 (생략 시 대화형 입력)')
    parser.add_argument('--issue-type', help='이슈 유형 ID (생략: 전체 DB 이슈 유형)')
    parser.add_argument('--env-file', type=Path, help='JIRA_DB_* 환경 파일. 직접 지정한 파일 값 우선')
    parser.add_argument('--sql', type=Path, default=SCRIPT_DIR / 'jeditor_verify_create_screen_assignment.sql')
    parser.add_argument('--output', '-o', type=Path, help='출력 HTML 경로')
    parser.add_argument('--query-timeout', type=int, default=120, help='SELECT당 서버 실행 제한 초')
    parser.add_argument('--max-rows', type=int, default=10000, help='단계별 HTML 표시 한도 (전체 수신 행 수는 별도 표시)')
    args = parser.parse_args()
    if args.project is None or args.field is None:
        if not cli_prompt.can_prompt():
            parser.error('비대화형 실행에서는 --project와 --field를 지정하세요.')

        def ask(prompt, pattern, optional=False):
            value = cli_prompt.ask(prompt, valid=lambda v: bool(re.fullmatch(pattern, v, re.I)),
                                   error='입력 형식을 확인해 주세요.', optional=optional)
            return value or None

        try:
            print('\n[Jira DC 화면 배치 검증 대상 입력]')
            if args.project is None:
                args.project = ask('프로젝트 키 (예: ATCU): ', r'[A-Z0-9_][A-Z0-9_-]*')
            if args.field is None:
                args.field = ask('DC 커스텀 필드 ID (예: customfield_17650 또는 17650): ', r'(?:customfield_)?\d+')
            if args.issue_type is None:
                args.issue_type = ask('이슈 유형 ID (예: 10001, Enter: 전체 DB 이슈 유형): ', r'\d+', optional=True)
        except (EOFError, KeyboardInterrupt):
            print(cli_prompt.CANCELLED_MESSAGE, file=sys.stderr)
            return cli_prompt.CANCELLED_EXIT
        prompted = True
    else:
        prompted = False
    args.project = args.project.strip().upper()
    if not re.fullmatch(r'[A-Z0-9_][A-Z0-9_-]*', args.project):
        parser.error('프로젝트 키는 쉼표 없이 1개만 입력하세요.')
    field = re.fullmatch(r'(?:customfield_)?(\d+)', args.field.strip(), re.I)
    if not field:
        parser.error('DC 필드 ID 형식이 올바르지 않습니다.')
    args.field = 'customfield_' + field.group(1)
    if args.issue_type and not re.fullmatch(r'\d+', args.issue_type):
        parser.error('이슈 유형 ID는 숫자 문자열이어야 합니다.')
    if prompted:
        cli_prompt.print_rerun_command(
            cli_prompt.rerun_command(parser, args, 'verify_create_screen_assignment.py'))
    if args.query_timeout < 1 or args.max_rows < 1:
        parser.error('query-timeout과 max-rows는 양수여야 합니다.')
    args.output = args.output or SCRIPT_DIR / f'verify_screens_{args.project}_{args.field}_{datetime.now():%Y%m%d_%H%M%S}.html'
    if args.output.resolve() == args.sql.resolve() or (args.env_file and args.output.resolve() == args.env_file.resolve()):
        parser.error('출력 파일이 SQL 또는 환경 파일과 같을 수 없습니다.')
    temporary = None
    try:
        import pymysql
        queries = verification_queries(args.sql)
        config = load_db_config(args.env_file)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with pymysql.connect(**config, charset='utf8mb4', cursorclass=pymysql.cursors.SSDictCursor,
                             autocommit=True, connect_timeout=20, read_timeout=args.query_timeout + 30,
                             write_timeout=30) as conn:
            with conn.cursor() as cursor:
                cursor.execute('SET SESSION TRANSACTION READ ONLY')
                cursor.execute('SELECT VERSION() AS version')
                version = cursor.fetchone()['version']
                if 'mariadb' in version.lower():
                    cursor.execute('SET SESSION max_statement_time=%s', (args.query_timeout,))
                else:
                    cursor.execute('SET SESSION max_execution_time=%s', (args.query_timeout * 1000,))
                cursor.execute('SET @verify_project_key=%s, @verify_field_id=%s, @verify_issue_type_id=%s',
                               (args.project, args.field, args.issue_type))
            with tempfile.NamedTemporaryFile(dir=args.output.parent, prefix='.screen-report-', suffix='.html', delete=False) as tmp:
                temporary = Path(tmp.name)
            errors = write_report(conn, args, queries, temporary)
        temporary.replace(args.output)
        print(f'HTML 저장 완료: {args.output} / 실패 단계 {errors}개', flush=True)
        return 1 if errors else 0
    except Exception as exc:
        # 접속 실패 예외에 사용자/호스트가 포함될 수 있어 원문 대신 유형만 출력한다.
        print(f'처리 실패 ({type(exc).__name__}). 환경 파일, SQL 파일 및 DB 연결 설정을 확인하세요.', file=sys.stderr)
        return 1
    finally:
        if temporary and temporary.exists():
            temporary.unlink()


if __name__ == '__main__':
    sys.exit(main())
