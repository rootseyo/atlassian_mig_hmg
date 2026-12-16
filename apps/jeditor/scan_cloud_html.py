"""Jira Cloud 이슈 필드의 잔여 HTML 검사. 기본은 조회 전용이며 --real-run 지정 시 변환 후 저장한다."""
import argparse
from collections import Counter
from contextlib import ExitStack
from functools import partial
from datetime import datetime
import html
import json
from pathlib import Path
import re
import sys
import warnings
from urllib.parse import quote

from requests.exceptions import RequestException
from urllib3.exceptions import InsecureRequestWarning

import convert_adf
from adf_validation import SUPPORTED_CUSTOM_ADF_TYPES, SUPPORTED_SYSTEM_ADF_FIELDS
from convert_adf import CloudClient, FIELD_ID, cloud_config, load_environment, ssl_verification

# Generic<T>, <user@example.com> 등은 제외한다.
TAG = re.compile(
    r'</?(html|body|head|title|meta|link|style|script|div|p|span|br|hr|h[1-6]|'
    r'table|thead|tbody|tfoot|tr|td|th|caption|colgroup|col|ul|ol|li|dl|dt|dd|'
    r'a|img|figure|figcaption|picture|video|audio|source|iframe|object|embed|'
    r'blockquote|pre|code|strong|em|b|i|u|s|strike|sub|sup|font|small|big|mark|'
    r'ins|del|center|section|article|header|footer|details|summary|label|input|'
    r'form|button|select|option|textarea|fieldset|abbr|address|cite|kbd|q|wbr)'
    r'(?:\s+[^<>]*)?/?>', re.I)


def read_projects(path):
    keys = {}
    for number, line in enumerate(path.read_text(encoding='utf-8-sig').splitlines(), 1):
        key = line.partition('#')[0].strip().upper()
        if key:
            if not re.fullmatch(r'[A-Z][A-Z0-9_]*', key):
                raise ValueError(f'{path}:{number} 프로젝트 키 오류: {key}')
            keys[key] = None
    if not keys:
        raise ValueError(f'{path}에 프로젝트 키가 없습니다')
    return list(keys)


def get_json(client, path, **params):
    response = client.request('GET', '/rest/api/3/' + path, params=params)
    try:
        return response.json()
    finally:
        response.close()


def issues(client, project, page_size, issue_key=None, *, latest=None):
    if issue_key is not None:
        issue = get_json(client, f'issue/{issue_key}', fields='*all,-comment,-worklog,-attachment,-issuelinks,-subtasks')
        if issue.get('key') != issue_key:
            raise ValueError(f'요청한 이슈 {issue_key}와 응답 키 {issue.get("key")} 불일치')
        yield issue
        return

    order = 'key ASC' if latest is None else 'created DESC, key DESC'
    params = {'jql': f'project = "{project}" ORDER BY {order}',
              'fields': '*all,-comment,-worklog,-attachment,-issuelinks,-subtasks'}
    seen = set()
    remaining = latest
    while remaining is None or remaining > 0:
        params['maxResults'] = page_size if remaining is None else min(page_size, remaining)
        page = get_json(client, 'search/jql', **params)
        if not isinstance(page.get('issues'), list):
            raise ValueError('검색 결과 issues 누락')
        for issue in page['issues']:
            if not re.fullmatch(rf'{project}-[0-9]+', issue['key']):
                raise ValueError(f'프로젝트 범위 밖 이슈: {issue["key"]}')
            yield issue
            if remaining is not None:
                remaining -= 1
                if remaining == 0:
                    return
        token = page.get('nextPageToken')
        if page.get('isLast') is True or (not token and 'isLast' not in page):
            return
        if not token or token in seen:
            raise ValueError('검색 페이지 토큰 누락 또는 반복')
        seen.add(token)
        params['nextPageToken'] = token


def adf_text(doc):
    """인접한 text 노드는 이어 붙이고 코드 예제와 attrs URL은 검사하지 않는다."""
    parts = []
    rich = False

    def visit(node):
        nonlocal rich
        kind = node['type']
        marks = node.get('marks') or []
        if marks or node.get('attrs') or kind not in ('doc', 'paragraph', 'text', 'hardBreak'):
            rich = True
        if kind == 'codeBlock' or any(m['type'] == 'code' for m in marks):
            parts.append('\n')
        elif kind == 'text':
            parts.append(node['text'])
        elif kind == 'hardBreak':
            parts.append('\n')
        else:
            for child in node.get('content', []):
                visit(child)
            parts.append('\n')

    visit(doc)
    return ''.join(parts).rstrip('\n'), rich


def findings(issue, metadata):
    fields = issue['fields']
    for fid, value in fields.items():
        if isinstance(value, str):
            text, rich = value, False
        elif isinstance(value, dict) and value.get('type') == 'doc':
            text, rich = adf_text(value)
        else:
            continue
        # 실제 HTML 안의 &lt;...&gt; 예제는 그대로 유지한다.
        content = text
        match = TAG.search(content)
        if not match and '&' in text:
            content = html.unescape(text)
            match = TAG.search(content)
        if not match:
            continue
        meta = metadata.get(fid, {})
        custom = (meta.get('schema') or {}).get('custom')
        reasons = []
        if fid not in SUPPORTED_SYSTEM_ADF_FIELDS and not (
                FIELD_ID.fullmatch(fid) and custom in SUPPORTED_CUSTOM_ADF_TYPES):
            reasons.append('ADF 미지원 또는 타입 미확인')
        if rich:
            reasons.append('기존 ADF 서식 혼재')
        row = dict(project_key=issue['key'].split('-')[0], issue_key=issue['key'],
                   field_id=fid, field_name=meta.get('name') or fid, content=content,
                   created=fields.get('created', ''), updated=fields.get('updated', ''),
                   tag=match.group(1).lower(), review=', '.join(reasons))
        if content != text:
            row['original_text'] = text
        if rich:
            row['original_adf'] = value
        yield row


def convert_issue(client, args, directory, issue, rows):
    """검색 인덱스가 늦게 갱신된 경우 이미 수정된 필드를 덮어쓰지 않는다."""
    key = issue['key']
    mapping = {row['field_id']: row['field_id'] for row in rows}

    def skipped(row, status, reason):
        return dict(issue=key, field=row['field_id'], offset=None,
                    status=status, reason=reason, write_accepted=False)

    try:
        current = client.read_fields(key, [*mapping, 'attachment'])
    except (RuntimeError, ValueError, RequestException) as exc:
        if getattr(exc, 'status_code', None) == 401:
            raise
        return [skipped(row, 'FAILED', str(exc)[:400]) for row in rows]

    ready, results = [], {}
    for row in rows:
        fid = row['field_id']
        if fid not in current:
            results[fid] = skipped(row, 'FAILED', '상세 조회에서 필드 누락')
        elif current[fid] != issue['fields'][fid]:
            results[fid] = skipped(row, 'STALE', '검색 결과와 현재 값이 달라 저장 생략')
        elif fid not in SUPPORTED_SYSTEM_ADF_FIELDS and (
                client.field_schemas.get(fid) or {}).get('custom') not in SUPPORTED_CUSTOM_ADF_TYPES:
            results[fid] = skipped(row, 'FAILED', '상세 조회에서 ADF 지원 확인 불가')
        else:
            ready.append(dict(row, content_source='jira_cloud',
                              source_file=f'{client.base_url}/browse/{key}'))
    if ready:
        current.setdefault('attachment', [])
        converted = convert_adf.process_issue_group(
            ready, args, client, None, directory, mapping, {}, bulk_fields=current)
        results.update((result['field'], result) for result in converted)
    return [results[row['field_id']] for row in rows]


def process_match(issue, rows, stats, all_rows, results, convert):
    candidates = []
    for row in rows:
        if row['review']:
            stats['review'] += 1
        else:
            stats['candidates'] += 1
            candidates.append(row)
        if convert and not row['review']:
            row = dict(row, original_value=issue['fields'][row['field_id']])
        all_rows.write(json.dumps(row, ensure_ascii=False) + '\n')
    if convert and candidates:
        all_rows.flush()
        for result in convert(issue, candidates):
            results.write(json.dumps(result, ensure_ascii=False) + '\n')
            stats['statuses'][result['status']] += 1
        results.flush()


def report_rows(directory):
    """입력 순서 그대로 두 JSONL을 읽어 중단된 실행도 표시한다."""
    with (directory / 'findings.jsonl').open(encoding='utf-8') as src, \
            (directory / 'results.jsonl').open(encoding='utf-8') as results:
        result = json.loads(next(results, '{}'))
        for line in src:
            row = json.loads(line)
            if result and (row['issue_key'], row['field_id']) == (result['issue'], result['field']):
                yield row, result
                result = json.loads(next(results, '{}'))
            else:
                yield row, {}


def report(directory, url, stats, mode):
    statuses = Counter()
    for project in stats:
        statuses.update(project['statuses'])
    summary = ' · '.join(f'{status} {count:,}' for status, count in statuses.items())
    esc = html.escape
    total = sum(s['issues'] for s in stats)
    hits = sum(s['hits'] for s in stats)
    candidates = sum(s['candidates'] for s in stats)
    errors = sum(bool(s['error']) for s in stats)
    with (directory / 'report.html').open('w', encoding='utf-8') as out:
        out.write(f"""<!doctype html><html lang="ko"><meta charset="utf-8">
<title>Cloud 잔여 HTML 검사</title>
<style>body{{font:15px/1.6 system-ui;margin:3vw;color:#183553}}
table{{border-collapse:collapse;width:100%;margin:1em 0}}td,th{{padding:8px;text-align:left;
border-bottom:1px solid #dde5ef;overflow-wrap:anywhere}}th{{background:#edf4fa;position:sticky;top:0}}
a{{color:#0063bf}}input{{padding:9px;width:20em}}small{{display:block}}strong{{color:#b44216}}
td:last-child{{max-width:44vw;white-space:pre-wrap}}</style>
<h1>Cloud 잔여 HTML 검사</h1>{esc(url)} · {directory.name}
<p>{esc(mode)} · {esc(summary)}</p>
<p>프로젝트 {len(stats):,}개 · 조회 이슈 {total:,}건 · 검출 이슈 {hits:,}건 · 변환 후보 {candidates:,}필드
· 검토 {sum(s['review'] for s in stats):,}필드 · <strong>미완료 {errors}개 프로젝트</strong></p>
<details {'open' if errors else ''}><summary>프로젝트별 조회 결과</summary>
<table><tr><th>프로젝트<th>조회 이슈<th>검출 이슈<th>후보<th>검토<th>변환 결과<th>조회 상태</tr>""")
        for s in stats:
            status = esc(s['error']) or ('완료' if s['issues'] else '조회 0건 · 권한 확인')
            counts = ' · '.join(f'{k} {v}' for k, v in s['statuses'].items())
            out.write(f"<tr><td>{s['project']}<td>{s['issues']}<td>{s['hits']}"
                      f"<td>{s['candidates']}<td>{s['review']}<td>{esc(counts)}<td>{status}</tr>")
        out.write("""</table></details><h2>검출 필드</h2>
<input placeholder="이슈, 필드, 검토 사유 검색" oninput="for(const row of document.getElementById('rows').rows)
row.hidden=!row.textContent.toLowerCase().includes(this.value.toLowerCase())">
<table><thead><tr><th>이슈<th>필드<th>분류<th>변환 결과<th>태그<th>검출 부분</tr></thead><tbody id="rows">""")
        for row, result in report_rows(directory):
            status = result.get('status', '—' if row['review'] or mode.startswith('검사 전용') else '미처리')
            reason = result.get('reason') or ''
            key = row['issue_key']
            text = row['content']
            encoding = '<small>이스케이프된 HTML</small>' if 'original_text' in row else ''
            start = max(0, TAG.search(text).start() - 40)
            out.write(f'<tr><td><a href="{esc(url)}/browse/{quote(key, safe="")}">{esc(key)}</a>'
                      f'<td>{esc(row["field_name"])}<small>{esc(row["field_id"])}</small>'
                      f'<td>{esc(row["review"]) or "변환 후보"}{encoding}<td>{esc(status)}<small>{esc(reason)}</small><td>{esc(row["tag"])}'
                      f'<td>{esc(text[start:start+220])}</tr>')
        out.write('</tbody></table></html>')


def scan(client, projects, directory, page_size, convert=None, mode='검사 전용', *, issue_key=None):
    if issue_key is not None:
        projects = [issue_key.split('-')[0]]
        mode = f'{mode} · {issue_key}'
    metadata = {f['id']: f for f in get_json(client, 'field')}
    if not metadata:
        raise ValueError('Cloud 필드 목록이 비어 있습니다')
    stats = [dict(project=p, issues=0, hits=0, candidates=0, review=0, statuses=Counter(), error='미실행')
             for p in projects]
    try:
        with (directory / 'findings.jsonl').open('w', encoding='utf-8') as all_rows, \
                (directory / 'results.jsonl').open('w', encoding='utf-8') as results:
            for index, s in enumerate(stats, 1):
                project = s['project']
                s['error'] = '중단'
                try:
                    for issue in issues(client, project, page_size, issue_key):
                        rows = list(findings(issue, metadata))
                        s['issues'] += 1
                        s['hits'] += bool(rows)
                        if rows:
                            process_match(issue, rows, s, all_rows, results, convert)
                    s['error'] = ''
                except (RuntimeError, ValueError, RequestException) as exc:
                    s['error'] = str(exc)[:500] or type(exc).__name__
                    if getattr(exc, 'status_code', None) == 401:
                        raise
                print(f'[{index}/{len(stats)}] {project} 조회 {s["issues"]} 검출 {s["hits"]} '
                      f'후보 {s["candidates"]} 검토 {s["review"]} {dict(s["statuses"])} {s["error"]}', flush=True)
    finally:
        report(directory, client.base_url, stats, mode)
    print(f"검사 결과 {directory / 'report.html'} · 미완료 {sum(bool(s['error']) for s in stats)}개")
    ok = {'PREVIEW', 'SUCCEEDED', 'SUCCEEDED_WITH_WARNINGS'}
    return int(any(s['error'] or set(s['statuses']) - ok for s in stats))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument('--issue', type=str.upper, metavar='KEY-123', help='지정한 이슈 한 건만 검사 및 처리')
    scope.add_argument('--projects', type=Path, default=Path(__file__).resolve().parent.parent.parent / 'data' / 'projects.txt')
    parser.add_argument('--env', type=str.upper, choices=['SANDBOX', 'OPS'], required=True)
    parser.add_argument('--output-dir', type=Path, default=Path('cloud_html_reports'))
    parser.add_argument('--page-size', type=int, default=50)
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--dry-run', action='store_true', help='검사와 ADF 변환 미리보기')
    action.add_argument('--real-run', action='store_true', help='검사 즉시 Cloud 저장 및 검증')
    tls = parser.add_mutually_exclusive_group()
    tls.add_argument('--ca-bundle', help='Cloud 인증서 검증용 CA 번들 경로 (PEM)')
    tls.add_argument('--insecure', action='store_true', help='Cloud 서버 인증서 검증 생략 (진단용)')
    args = parser.parse_args()
    if not 1 <= args.page_size <= 100:
        parser.error('--page-size 범위는 1~100입니다')
    if args.issue is not None and not re.fullmatch(r'[A-Z][A-Z0-9_]*-[1-9][0-9]*', args.issue):
        parser.error('--issue에는 이슈 키 한 개만 입력하세요 (예: ABC-123)')
    load_environment()
    projects = [] if args.issue else read_projects(args.projects)
    url, auth = cloud_config(args.env)
    directory = args.output_dir / datetime.now().strftime(f'{args.env}-%Y%m%d-%H%M%S-%f')
    directory.mkdir(mode=0o700, parents=True)
    target = args.issue or f'{len(projects)}개 프로젝트'
    print(f'{url} · {target} → {directory}', flush=True)
    verify = ssl_verification(args) if args.ca_bundle else not args.insecure
    client = CloudClient(url, auth, verify=verify)
    with ExitStack() as stack:
        stack.callback(client.close)
        if args.insecure:
            stack.enter_context(warnings.catch_warnings())
            warnings.simplefilter('ignore', InsecureRequestWarning)
        if not (args.dry_run or args.real_run):
            return scan(client, projects, directory, args.page_size, issue_key=args.issue)
        from markdown_it import MarkdownIt  # noqa: F401
        from bs4 import BeautifulSoup  # noqa: F401

        mode = '실제 반영' if args.real_run else '미리보기'
        print(f'Cloud 조회 → ADF {mode}', flush=True)
        options = convert_adf.build_parser().parse_args([
            '--env', args.env, '--real-run' if args.real_run else '--dry-run'])
        if not get_json(client, 'myself').get('accountId'):
            raise RuntimeError('Cloud 계정 인증 실패')
        convert = partial(convert_issue, client, options, directory)
        return scan(client, projects, directory, args.page_size, convert, mode, issue_key=args.issue)


if __name__ == '__main__':
    sys.exit(main())
