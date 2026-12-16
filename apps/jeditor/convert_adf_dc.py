#!/usr/bin/env python3
"""Jira DC 이슈를 REST API로 직접 조회해 Cloud ADF로 변환·반영하는 유틸리티.

convert_adf.py 는 SQL 로 추출한 data.html/data.jsonl(= JEditor/HTML 이 있는 이슈)만
변환한다. 이 스크립트는 HTML 유무와 관계없이 DC 이슈의 본문 필드를 직접 읽어서
같은 변환/검증/첨부/PUT 파이프라인(convert_adf.process_issue_group)에 넣는다.

범위는 두 가지뿐이다.
  --issue   KEY        이슈 단건
  --project KEY[,KEY]  프로젝트 단위 (JQL `project = KEY ORDER BY key` + startAt 페이지네이션)

대상 필드: description, environment, 그리고 DC 의 textarea/jeditor 타입 커스텀 필드
(Cloud 필드 매핑이 있는 것만; --allow-same-field-ids 로 동일 ID 가정 가능).
댓글은 대상이 아니다. 기본은 미리보기(dry-run)이고 --real-run 일 때만 Cloud 를 바꾼다.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import itertools
import json
from pathlib import Path
import re
import shlex
import sys
import threading
import time
import traceback
from urllib.parse import quote, urlencode
import uuid

import cli_prompt
import convert_adf
import cpu_offload
from convert_adf import (
    FIELD_ID,
    ISSUE_KEY,
    CloudClient,
    cloud_config,
    RecentSpeedTracker,
    _make_progress_bar,
    format_duration,
    load_environment,
    load_field_map,
    process_issue_group,
    prompt_menu,
    prompt_value,
    save_json,
)
from terminal_status import progress_status, with_terminal_status

VERSION = '1.0.0'
PROJECT_KEY = re.compile(r'[A-Z][A-Z0-9_]*')
BASE_FIELDS = {'description': 'Description', 'environment': 'Environment'}
# DC 커스텀 필드 중 Cloud 에서 리치 텍스트(ADF)가 되는 타입 (schema.custom 에 포함된 문자열).
RICH_TEXT_TYPES = ('textarea', 'jeditor')
# 요청 URL 이 지나치게 길어지지 않도록, 필드가 이보다 많으면 fields=*all 로 조회한다.
MAX_EXPLICIT_FIELDS = 100
DC_RETRIES = 3
STATUSES = ('SUCCEEDED', 'SUCCEEDED_WITH_WARNINGS', 'VERIFICATION_FAILED', 'PREVIEW', 'SKIPPED', 'FAILED')


# ---------------------------------------------------------------------------
# DC 조회
# ---------------------------------------------------------------------------
class DcReader:
    """Jira DC REST API v2 (읽기 전용). 인증/리다이렉트/호스트 검증은 SourceClient 가 담당한다."""

    def __init__(self, source):
        self.source = source
        self.base = source.selected()['url'].rstrip('/')

    def get_json(self, path, params=None):
        url = self.base + path + ('?' + urlencode(params) if params else '')
        for attempt in range(DC_RETRIES):
            try:
                response = self.source.get(url)
                try:
                    return response.json()
                finally:
                    response.close()
            except (FileNotFoundError, ValueError):
                raise  # 404 / 설정 오류는 재시도해도 같다.
            except RuntimeError as error:
                # 인증 실패·SSL 오류도 RuntimeError 이므로 일시 오류처럼 보이는 것만 재시도한다.
                transient = re.search(r'HTTP (429|500|502|503|504)', str(error))
                if not transient or attempt == DC_RETRIES - 1:
                    raise
                time.sleep(2 ** (attempt + 1))
            except Exception as error:  # requests 연결/타임아웃
                if type(error).__module__.split('.')[0] != 'requests' or attempt == DC_RETRIES - 1:
                    raise
                time.sleep(2 ** (attempt + 1))
        raise RuntimeError('Jira DC retry attempts exhausted')

    def rich_text_fields(self):
        """{customfield_id: name} of DC textarea/jeditor custom fields."""
        found = {}
        for field in self.get_json('/rest/api/2/field'):
            custom = str((field.get('schema') or {}).get('custom') or '').lower()
            if field.get('custom') and any(kind in custom for kind in RICH_TEXT_TYPES):
                found[field['id']] = field.get('name') or field['id']
        return found

    def field_names(self, field_ids):
        names = {}
        try:
            for field in self.get_json('/rest/api/2/field'):
                if field.get('id') in field_ids:
                    names[field['id']] = field.get('name') or field['id']
        except Exception:
            pass
        return names

    @staticmethod
    def _fields_param(field_ids):
        wanted = ['summary', 'project', 'status', 'created', *field_ids]
        return '*all' if len(wanted) > MAX_EXPLICIT_FIELDS else ','.join(dict.fromkeys(wanted))

    def get_issue(self, key, field_ids):
        try:
            return self.get_json('/rest/api/2/issue/' + quote(key, safe=''),
                                 {'fields': self._fields_param(field_ids)})
        except FileNotFoundError:
            raise ValueError(f'DC({self.base})에서 이슈 {key}를 찾을 수 없습니다 (없거나 조회 권한 없음). Cloud 요청은 수행하지 않았습니다.') from None

    def iter_project_pages(self, project, field_ids, page_size):
        """Yield (issues, start_at, total) pages of `project = KEY ORDER BY key ASC`.

        startAt 방식이므로 정렬을 고정(key)한다. 실행 중 이슈가 생성/이동되면 일부가 중복·누락될 수 있으나
        변환은 멱등(같은 ADF 면 PUT 생략)이므로 재실행으로 보완된다.
        """
        jql = f'project = "{project}" ORDER BY key ASC'
        fields = self._fields_param(field_ids)
        start = 0
        while True:
            data = self.get_json('/rest/api/2/search', {'jql': jql, 'startAt': start, 'maxResults': page_size,
                                                        'fields': fields, 'validateQuery': 'strict'})
            issues = data.get('issues') or []
            total = int(data.get('total') or 0)
            if issues:
                yield issues, start, total
            start += len(issues)
            if not issues or start >= total:
                return


# ---------------------------------------------------------------------------
# 필드 선택 / 행 생성
# ---------------------------------------------------------------------------
def bulk_search(client, keys, fields, expand=False):
    """Cloud 이슈 여러 건을 JQL 검색 1회로 읽는다. HTTP 400 이면 반으로 나눠 문제 키만 분리한다.

    JQL `key in (...)` 는 Cloud 에 없는/볼 수 없는 키가 하나만 있어도 전체가 400 으로 실패한다.
    Returns {'found': {KEY: fields}, 'unresolved': [keys], 'errors': [메시지], 'systematic': bool}
      unresolved: 대량 조회로 결과를 못 얻은 키 (호출자가 이슈별 GET 으로 확인)
      systematic: 키 하나만 남아도 계속 400 → 필드 목록 등 검색 자체의 문제 (이후 페이지는 대량 조회를 건너뛰는 것이 낫다)
    """
    found, unresolved, errors = {}, [], []
    pending, single_failures, systematic = [list(keys)], 0, False
    while pending:
        part = pending.pop()
        if systematic:
            unresolved.extend(part)
            continue
        try:
            found.update(client.search_fields(part, fields, expand=expand))
        except Exception as error:
            if getattr(error, 'status_code', None) == 400 and len(part) > 1:
                middle = len(part) // 2
                pending += [part[middle:], part[:middle]]
                continue
            errors.append(str(error)[:400])
            unresolved.extend(part)
            if getattr(error, 'status_code', None) == 400:
                single_failures += 1
                # 키 하나씩 봐도 계속 400 이고 성공한 적이 없으면 키 문제가 아니라 검색 자체의 문제다.
                if single_failures >= 3 and not found:
                    systematic = True
    return {'found': found, 'unresolved': unresolved, 'errors': errors, 'systematic': systematic}


def select_fields(args, reader, mapping):
    """Return ({field_id: name}, notes). 매핑 없는 커스텀 필드는 제외하고 notes 로 알린다."""
    notes = []
    if args.fields:
        names = {fid: BASE_FIELDS.get(fid, fid) for fid in args.fields}
        custom = [fid for fid in args.fields if fid.startswith('customfield_')]
        names.update(reader.field_names(set(custom)))
        missing = [fid for fid in custom if fid not in mapping]
        if missing and not args.allow_same_field_ids:
            raise ValueError('Cloud 필드 매핑이 없는 --field: ' + ', '.join(missing)
                             + ' (--field-map 을 지정하거나 --allow-same-field-ids 로 동일 ID 사용을 허용하세요)')
        return names, notes
    names = dict(BASE_FIELDS)
    try:
        discovered = reader.rich_text_fields()
    except Exception as error:
        notes.append(f'DC 필드 목록 조회 실패({str(error)[:120]}) → description/environment 만 처리합니다.')
        return names, notes
    unmapped = {}
    for fid, name in discovered.items():
        if fid in mapping or args.allow_same_field_ids:
            names[fid] = name
        else:
            unmapped[fid] = name
    if unmapped:
        shown = ', '.join(f'{fid}({name})' for fid, name in list(unmapped.items())[:20])
        more = f' 외 {len(unmapped) - 20}개' if len(unmapped) > 20 else ''
        notes.append(f'Cloud 필드 매핑이 없어 제외한 DC 텍스트 커스텀 필드 {len(unmapped)}개: {shown}{more}'
                     ' (처리하려면 --field-map 또는 --allow-same-field-ids)')
    return names, notes


# 닫는 태그가 없어도 HTML 로 취급할 태그 (JEditor/DC HTML 에서 흔히 닫힘이 생략됨)
_IMPLICIT_CLOSE = frozenset('p li td th tr dd dt tbody thead tfoot option html body head'.split())
# 여는 태그만 있는 HTML (닫는 태그 불필요)
_VOID = frozenset('br hr img input wbr col area base link meta source track embed param'.split())
_HTML_TAGS = frozenset('''a abbr address article aside audio b bdi bdo big blockquote button canvas caption center
cite code data datalist del details dfn div dl em fieldset figcaption figure font footer form h1 h2 h3 h4 h5 h6 header
i iframe ins kbd label legend main map mark menu meter nav noscript object ol optgroup output picture pre progress q
rp rt ruby s samp section select small span strike strong style sub summary sup table tbody td template textarea
time title tt u ul var video'''.split()) | _IMPLICIT_CLOSE | _VOID
_CODE_BLOCK = re.compile(r'\{(code|noformat)(?::[^}\n]*)?\}.*?\{\1\}', re.S)
_TAG_OPEN = re.compile(r'<(/?)([A-Za-z][A-Za-z0-9]*)')


def protect_literal_tags(text):
    """위키/평문에 들어 있는 `<VAR>`, `<name>` 같은 글자를 HTML 태그로 오인해 삭제하지 않도록 `&lt;` 로 바꾼다.

    HTML 변환기(html.parser)는 `MIF_<VAR>` 의 `<VAR>` 를 (실제 HTML 태그 이름이므로) 태그로 보고 글자를 버리는데
    보존 검증도 이를 잡지 못한다. 다음 경우만 태그로 인정하고 나머지 `<` 는 글자로 둔다.
      - 알려진 HTML 태그이면서, 닫힘 생략 가능/void 태그이거나 같은 이름의 `</tag>` 가 뒤에 있는 경우
    {code}/{noformat} 블록 내부는 변환기가 직접 이스케이프하므로 건드리지 않는다.
    """
    def fix(chunk):
        lowered = chunk.lower()

        def repl(match):
            closing, name = match.group(1), match.group(2).lower()
            if name in _HTML_TAGS:
                if closing or name in _IMPLICIT_CLOSE or name in _VOID:
                    return match.group(0)
                if re.search(r'</' + re.escape(name) + r'\s*>', lowered[match.end():]):
                    return match.group(0)
            return '&lt;' + match.group(1) + match.group(2)
        return _TAG_OPEN.sub(repl, chunk)

    out, cursor = [], 0
    for block in _CODE_BLOCK.finditer(text):
        out.append(fix(text[cursor:block.start()]))
        out.append(block.group(0))
        cursor = block.end()
    out.append(fix(text[cursor:]))
    return ''.join(out)


def issue_rows(issue, names, counter, source_file):
    """DC issue JSON -> convert_adf row dicts (비어 있는 필드는 만들지 않는다)."""
    fields = issue.get('fields') or {}
    key = str(issue.get('key') or '').upper()
    project = (fields.get('project') or {}).get('key') or key.rsplit('-', 1)[0]
    rows = []
    for field_id, name in names.items():
        value = fields.get(field_id)
        if not isinstance(value, str) or not value.strip():
            continue
        rows.append({
            'project_key': project,
            'project_name': (fields.get('project') or {}).get('name') or '',
            'issue_key': key,
            'issue_status': (fields.get('status') or {}).get('name') or '',
            'field_id': field_id,
            'field_name': name,
            'detection_type': 'DC_REST_API',
            'content': protect_literal_tags(value),
            'migration_status': '',
            'created': fields.get('created') or '',
            'offset': next(counter),
            'source_file': source_file,
        })
    return rows


# ---------------------------------------------------------------------------
# 실행
# ---------------------------------------------------------------------------
class Run:
    """한 번의 실행(결과 폴더, 집계, 로그)을 묶는다."""

    def __init__(self, args, client, source, reader, mapping, names, directory):
        self.args, self.client, self.source, self.reader = args, client, source, reader
        self.mapping, self.names, self.directory = mapping, names, directory
        self.source_file = f'{reader.base}/rest/api/2'
        self.counter = itertools.count(1)
        self.lock = threading.Lock()
        self.managers, self.active = {}, set()
        self.bulk_off, self.bulk_errors_seen, self.bulk_bad_pages, self.bulk_split = False, set(), 0, 0
        self.counts = {status: 0 for status in STATUSES}
        self.scanned = self.without_content = 0
        self.done = 0                      # 처리가 끝난 이슈 수 (변환 대상 없음 포함)
        self.workers = args.workers
        self.project = '-'                 # 현재 프로젝트와 그 진행 위치
        self.project_pos, self.project_count = 0, 0
        self.project_total, self.project_base = 0, 0
        self.speed = RecentSpeedTracker(window_seconds=5.0)
        self.footer_lock = threading.Lock()
        self.next_footer = 0.0
        self.started = time.monotonic()
        self.report = (directory / 'results.jsonl').open('a', encoding='utf-8')

    def close(self):
        self.report.close()

    def record(self, result):
        status = result['status']
        with self.lock:
            self.counts[status] = self.counts.get(status, 0) + 1
            self.report.write(json.dumps(result, ensure_ascii=False) + '\n')
            self.report.flush()
        if not self.args.quiet or status in ('FAILED', 'VERIFICATION_FAILED', 'SUCCEEDED_WITH_WARNINGS'):
            field = result.get('field_name') or result.get('field', '')
            print(f'[{status}] {result["issue"]}:{field} | 표 {result.get("tables", 0)} | {result.get("reason", "")}', flush=True)
        self.footer()

    def start_project(self, project, position, count, total):
        with self.lock:
            self.project, self.project_pos, self.project_count = project, position, count
            self.project_total, self.project_base = total, self.done
        self.footer(force=True)

    def footer(self, force=False):
        """하단 상태줄: 진행률/ETA, 속도·결과 건수, 시간 비중, 활성 스레드."""
        with self.footer_lock:
            now = time.monotonic()
            if not force and now < self.next_footer:
                return
            self.next_footer = now + 0.5
            with self.lock:
                done, counts = self.done, dict(self.counts)
                no_content = self.without_content
                running = ', '.join(sorted(self.active)[:4]) or '대기'
                active_count = len(self.active)
                project, pos, count = self.project, self.project_pos, self.project_count
                total, in_project = self.project_total, self.done - self.project_base
            elapsed = max(now - self.started, 0.001)
            rate = self.speed.update(done)
            rate = rate if rate > 0 else (done / elapsed if done else 0.0)
            scope = f'프로젝트 {project} ({pos}/{count})' if count > 1 else (f'프로젝트 {project}' if self.args.project else f'이슈 {self.args.issue}')
            if total:
                pct = min(100.0, in_project / total * 100)
                remaining = max(0, total - in_project)
                eta = '완료' if not remaining else (format_duration(remaining / rate) if rate > 0.02 else '계산 중...')
                line1 = (f'DC→ADF | {scope} | [{_make_progress_bar(pct)}] {pct:.1f}% ({in_project:,}/{total:,} 이슈) '
                         f'| 남은 시간: {eta} | 경과: {format_duration(elapsed)}')
            else:
                line1 = f'DC→ADF | {scope} | 처리 {done:,}건 | 경과: {format_duration(elapsed)}'
            parts = [f'속도: {rate:.1f}이슈/s' if rate > 0 else '속도: 계산 중...']
            if self.args.real_run:
                parts.append(f'성공 {counts["SUCCEEDED"]:,}')
                if counts['SUCCEEDED_WITH_WARNINGS']:
                    parts.append(f'경고성공 {counts["SUCCEEDED_WITH_WARNINGS"]:,}')
                if counts['VERIFICATION_FAILED']:
                    parts.append(f'검증실패 {counts["VERIFICATION_FAILED"]:,}')
            else:
                parts.append(f'미리보기 {counts["PREVIEW"]:,}')
            parts += [f'실패 {counts["FAILED"]:,}', f'필드 스킵 {counts["SKIPPED"]:,}', f'변환 대상 없는 이슈 {no_content:,}']
            progress_status('\n'.join([line1, ' | '.join(parts), convert_adf.PERF.summary(elapsed, self.workers),
                                       f'스레드 {self.workers}개 | 활성({active_count}): {running}']))

    def bulk_read(self, rows_by_issue):
        """한 페이지 이슈들의 현재 Cloud 값을 JQL 검색 1회로 읽는다. 실패하면 이슈별 GET 으로 대체된다."""
        args, client = self.args, self.client
        if args.no_bulk_read or args.target_issue or not rows_by_issue or not convert_adf._is_cloud_client(client):
            return {}
        targets = []
        for rows in rows_by_issue.values():
            for row in rows:
                target = self.mapping.get(row['field_id'], row['field_id'])
                if target not in targets:
                    targets.append(target)
        fields = targets + ['attachment']
        if self.bulk_off:
            return {}
        expand = not all(client.has_field_metadata(f) for f in targets)
        outcome = bulk_search(client, list(rows_by_issue), fields, expand=expand)
        if outcome['errors'] and not self.bulk_errors_seen:
            self.bulk_errors_seen.add(outcome['errors'][0])
            print(f"[BULK-READ] 대량 조회에서 일부 이슈가 분리됩니다(Cloud에 없는 이슈 등). 첫 사유: {outcome['errors'][0][:300]}\n"
                  '             이슈별 GET 으로 확인하며, 같은 사유는 다시 출력하지 않고 마지막에 개수만 알려 드립니다.', flush=True)
        self.bulk_split += len(outcome['unresolved'])
        self.bulk_bad_pages = self.bulk_bad_pages + 1 if outcome['systematic'] else 0
        if self.bulk_bad_pages >= 2:                 # 두 페이지 연속 검색 자체가 실패할 때만 끈다
            self.bulk_off = True
            print('[BULK-READ] 대량 조회가 계속 실패해 이후에는 이슈별 GET 으로 처리합니다.', flush=True)
        return outcome['found']

    def process_issue(self, key, rows, bulk):
        target = self.args.target_issue or key
        label = f'{target}:{len(rows)}필드'
        with self.lock:
            self.active.add(label)
        self.footer()
        try:
            results = process_issue_group(rows, self.args, self.client, self.source, self.directory, self.mapping,
                                          self.managers, self.lock, self.active, bulk_fields=bulk)
        except Exception as error:  # process_issue_group 은 행 오류를 삼키지만 방어적으로 기록한다.
            results = [convert_adf._row_failure_result(row, error, self.args, self.client, self.mapping) for row in rows]
        finally:
            with self.lock:
                self.active.discard(label)
            for row in rows:
                row['content'] = None
        for result in results:
            self.record(result)
        with self.lock:
            self.done += 1
        self.footer()

    def process_page(self, issues, executor):
        rows_by_issue = {}
        for issue in issues:
            self.scanned += 1
            rows = issue_rows(issue, self.names, self.counter, self.source_file)
            if rows:
                rows_by_issue[rows[0]['issue_key']] = rows
            else:
                with self.lock:
                    self.without_content += 1
                    self.done += 1
        self.footer()
        bulk = self.bulk_read(rows_by_issue)
        futures = [executor.submit(self.process_issue, key, rows, bulk.get(key)) for key, rows in rows_by_issue.items()]
        for future in futures:
            future.result()

    def finish(self):
        elapsed = max(time.monotonic() - self.started, 0.001)
        self.footer(force=True)
        save_json(self.directory / 'summary.json', {
            'mode': 'real-run' if self.args.real_run else 'dry-run', 'scope': self.args.issue or self.args.project,
            'scanned_issues': self.scanned, 'issues_without_content': self.without_content,
            'counts': self.counts, 'elapsed_seconds': round(elapsed, 2)})
        if self.bulk_split:
            print(f'[BULK-READ] 대량 조회에서 분리해 이슈별로 확인한 이슈 {self.bulk_split:,}건 (Cloud에 없는 이슈 등)', flush=True)
        print(f'완료: 조회 이슈 {self.scanned:,}건 (변환 대상 필드 없음 {self.without_content:,}건) | {self.counts} '
              f'| 소요 시간: {format_duration(elapsed)} | 결과: {self.directory}')
        return 1 if (self.counts['FAILED'] or self.counts['VERIFICATION_FAILED']) else 0


@with_terminal_status
def run_conversion(args, client):
    from migration_attachments import SourceClient, origin, source_configs
    configs = source_configs()
    if args.source_env not in configs:
        raise ValueError(f'JIRA_DC_{args.source_env}_URL 과 인증 정보를 env 에 설정하세요 (DC 조회/첨부 다운로드에 필요)')
    if args.source_aliases:
        for alias in args.source_aliases:
            origin(alias)
        configs[args.source_env].setdefault('aliases', []).extend(args.source_aliases)
    source = SourceClient(configs, args.source_env, verify=client.verify)
    if callable(getattr(source, 'get', None)):
        source.get = convert_adf._timed_source_get(source.get)
    convert_adf.PERF.reset()
    convert_adf._QUIET = bool(args.quiet) and not args.debug
    run = None
    try:
        reader = DcReader(source)
        mapping = load_field_map(args.field_map)
        names, notes = select_fields(args, reader, mapping)
        directory = Path(args.output_dir) / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S') + '-' + uuid.uuid4().hex[:8])
        directory.mkdir(parents=True, exist_ok=True)
        run = Run(args, client, source, reader, mapping, names, directory)
        print(f'DC: {reader.base} | Cloud: {client.base_url} | 모드: {"REAL-RUN" if args.real_run else "DRY-RUN"} | 결과: {directory}')
        print(f'동시 처리 스레드 {args.workers}개 | DC 페이지 크기 {args.page_size}')
        pool = cpu_offload.start(cpu_offload.plan_processes(args.processes, args.workers))
        print(f'[CPU-POOL] {cpu_offload.describe(pool)}', flush=True)
        print(f'대상 필드 {len(names)}개: ' + ', '.join(names))
        for note in notes:
            print(f'[NOTE] {note}', flush=True)

        if args.issue:
            issue = reader.get_issue(args.issue, list(names))
            run.start_project(args.issue, 1, 1, 1)
            with ThreadPoolExecutor(max_workers=1) as executor:
                run.process_page([issue], executor)
        else:
            executor = ThreadPoolExecutor(max_workers=args.workers)
            try:
                projects = args.project.split(',')
                for position, project in enumerate(projects, 1):
                    seen = 0
                    run.start_project(project, position, len(projects), 0)
                    for issues, start, total in reader.iter_project_pages(project, list(names), args.page_size):
                        seen += len(issues)
                        run.start_project(project, position, len(projects), total)
                        print(f'[PAGE] {project} | {start + 1:,}~{start + len(issues):,} / {total:,}', flush=True)
                        run.process_page(issues, executor)
                    if not seen:
                        print(f'[WARN] 프로젝트 {project}: 조회된 이슈가 없습니다 (키 오타/권한 확인)', flush=True)
            finally:
                executor.shutdown(wait=True, cancel_futures=True)
        return run.finish()
    finally:
        pool = cpu_offload.stop()
        if pool is not None:
            print(cpu_offload.summary(pool), flush=True)
        if run is not None:
            run.close()
        close_source = getattr(source, 'close', None)
        if callable(close_source):
            close_source()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser():
    parser = argparse.ArgumentParser(
        description='Jira DC 이슈(단건/프로젝트)를 REST API로 읽어 Cloud ADF로 변환·반영 (HTML 유무 무관)')
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument('--issue', '-i', help='DC 이슈 한 건 (예: ABC-123)')
    scope.add_argument('--project', '-p', help='DC 프로젝트 키 (쉼표 구분). JQL project = KEY 를 페이지네이션으로 조회')
    parser.add_argument('--env', '-e', type=str.upper, choices=('SANDBOX', 'OPS'), default='SANDBOX', help='대상 Cloud')
    parser.add_argument('--source-env', type=str.upper, choices=('OPS', 'STG'), default='OPS', help='원본 DC 환경')
    parser.add_argument('--source-alias', action='append', dest='source_aliases',
                        help='같은 인증을 쓰는 추가 DC URL (첨부 다운로드용)')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--dry-run', action='store_true', help='미리보기 (기본)')
    mode.add_argument('--real-run', action='store_true', help='변경된 ADF 를 Cloud 에 저장')
    parser.add_argument('--field', action='append', dest='fields',
                        help='처리할 필드 ID (description/environment/customfield_N). 기본: description, environment + DC textarea/jeditor 커스텀 필드')
    parser.add_argument('--field-map', help='DC→Cloud 커스텀 필드 매핑 JSON/HTML (기본: ../id-mappings-jira-classic-customField.html)')
    parser.add_argument('--allow-same-field-ids', action='store_true', help='매핑 없는 커스텀 필드는 DC 와 같은 ID 로 간주')
    parser.add_argument('--target-issue', help='단건 테스트용: 변환 결과를 쓸 Cloud 이슈 (예: SANDBOX 이슈)')
    parser.add_argument('--page-size', type=int, default=50, help='DC JQL 페이지 크기 1-100 (기본 50)')
    parser.add_argument('--workers', '--threads', '-w', type=int, default=4, dest='workers',
                        help='동시 처리 스레드(이슈) 수 1-32 (기본 4). 단건은 항상 1')
    parser.add_argument('--processes', type=int, default=None,
                        help='HTML/위키 변환·보존 검사를 돌릴 별도 프로세스 수 0-16 (기본: 자동 = CPU 코어-1, 최대 4; 0=끄기)')
    parser.add_argument('--output-dir', '-o', default='convert_adf_dc_reports')
    parser.add_argument('--quiet', '-q', action='store_true', help='행별 상세 로그 생략 (실패/경고만 출력)')
    parser.add_argument('--debug', action='store_true', help='원문 일부와 비교 차이를 출력 (내용 노출 주의)')
    parser.add_argument('--force-write', action='store_true', help='Cloud 값과 같아도 PUT/재검증')
    parser.add_argument('--no-bulk-read', action='store_true', help='페이지 단위 Cloud 대량 조회 대신 이슈별 GET')
    parser.add_argument('--verify-get', action='store_true', help='PUT 응답 대신 별도 GET 으로 검증')
    return parser


def normalize_args(args, parser):
    if not (args.issue or args.project):
        parser.error('--issue 또는 --project 중 하나가 필요합니다')
    if args.issue:
        args.issue = args.issue.strip().upper()
        if not ISSUE_KEY.fullmatch(args.issue):
            parser.error('이슈 키 형식이 올바르지 않습니다')
    if args.project:
        keys = [key.strip().upper() for key in args.project.split(',') if key.strip()]
        if not keys or any(not PROJECT_KEY.fullmatch(key) for key in keys):
            parser.error('프로젝트 키 형식이 올바르지 않습니다')
        args.project = ','.join(dict.fromkeys(keys))
    if args.target_issue:
        args.target_issue = args.target_issue.strip().upper()
        if not args.issue or not ISSUE_KEY.fullmatch(args.target_issue):
            parser.error('--target-issue 는 --issue 단건과 함께, 올바른 이슈 키로만 사용할 수 있습니다')
    args.fields = list(dict.fromkeys(args.fields)) if args.fields else None
    if args.fields and any(not FIELD_ID.fullmatch(field) for field in args.fields):
        parser.error('--field 는 description, environment 또는 customfield_<id> 여야 합니다 (댓글은 지원하지 않습니다)')
    if not 1 <= args.workers <= 32:
        parser.error('--workers 는 1~32 여야 합니다')
    if args.processes is not None and not 0 <= args.processes <= 16:
        parser.error('--processes 는 0~16 이어야 합니다')
    if not 1 <= args.page_size <= 100:
        parser.error('--page-size 는 1~100 여야 합니다')
    if args.issue:
        args.workers = 1
    args.real_run = bool(args.real_run)
    args.dry_run = not args.real_run
    # convert_adf.process_export_row/process_issue_group 이 참조하는 옵션 (이 스크립트에서는 항상 꺼짐)
    args.html_only = False
    args.no_batch = False
    args.created_from = args.created_until = None
    return args


def interactive_args(parser):
    print(f'\nDC → Cloud ADF 변환 (단건/프로젝트) v{VERSION}')
    args = parser.parse_args([])
    args.env = 'SANDBOX' if prompt_menu('[1/4] 대상 Jira Cloud', {'1': 'SANDBOX', '2': 'OPS'}) == '1' else 'OPS'
    args.source_env = 'OPS' if prompt_menu('[2/4] 원본 Jira DC', {'1': 'OPS', '2': 'STG'}) == '1' else 'STG'
    if prompt_menu('[3/4] 처리 범위', {'1': '이슈 단건', '2': '프로젝트'}) == '1':
        args.issue = prompt_value('DC 이슈 번호: ', valid=lambda v: bool(ISSUE_KEY.fullmatch(v.upper()))).upper()
        target = prompt_value('대상 Cloud 이슈 번호 [기본 원본과 동일]: ', args.issue,
                              valid=lambda v: bool(ISSUE_KEY.fullmatch(v.upper()))).upper()
        args.target_issue = target if target != args.issue else None
    else:
        args.project = prompt_value('프로젝트 키 (쉼표 구분): ',
                                    valid=lambda v: all(PROJECT_KEY.fullmatch(k.strip().upper()) for k in v.split(','))).upper()
    if args.project:
        args.workers = int(prompt_value('동시 처리 스레드 수 (1~32) [기본 4]: ', '4',
                                        lambda v: v.isdigit() and 1 <= int(v) <= 32))
        args.processes = cpu_offload.prompt_processes(prompt_value)
    args.real_run = prompt_menu('[4/4] 실행 모드', {'1': '미리보기 (Cloud 저장 안 함)', '2': '실제 반영'}) == '2'
    return args


def command_line(args, script='convert_adf_dc.py', threads=True):
    """대화형으로 고른 설정을 한 줄 명령으로 만든다 (다음에는 질문 없이 그대로 실행할 수 있도록 안내)."""
    parts = ['python3', script, '--env', args.env, '--source-env', args.source_env]
    parts += ['--issue', args.issue] if args.issue else ['--project', args.project]
    if getattr(args, 'target_issue', None):
        parts += ['--target-issue', args.target_issue]
    for field in args.fields or []:
        parts += ['--field', field]
    if getattr(args, 'field_map', None):
        parts += ['--field-map', args.field_map]
    if getattr(args, 'allow_same_field_ids', False):
        parts.append('--allow-same-field-ids')
    if threads and args.project and args.workers != 4:
        parts += ['--threads', str(args.workers)]
    if threads and args.project and getattr(args, 'processes', None) is not None:
        parts += ['--processes', str(args.processes)]
    if args.page_size != 50:
        parts += ['--page-size', str(args.page_size)]
    if getattr(args, 'real_run', False):
        parts.append('--real-run')
    return ' '.join(shlex.quote(part) for part in parts)


def confirm(args, client):
    print('\n[실행 요약]')
    print(f'  다음부터는 질문 없이 이 명령으로 실행할 수 있습니다:\n    {command_line(args)}')
    print(f'  DC({args.source_env}) → Cloud {args.env} ({client.base_url})')
    print(f'  {cpu_offload.describe_plan(getattr(args, "processes", None), args.workers)}')
    print(f'  스레드: {args.workers} | 범위: {args.issue or args.project} | 대상 이슈: {args.target_issue or "원본과 동일"} | '
          f'실행: {"실제 반영" if args.real_run else "미리보기"}')
    try:
        return prompt_value('진행할까요? [y/n, 기본 n]: ', 'n', lambda v: v.lower() in ('y', 'n')).lower() == 'y'
    except (EOFError, KeyboardInterrupt):
        return False


def main(argv=None):
    parser = build_parser()
    interactive = cli_prompt.is_interactive(argv)
    try:
        args = interactive_args(parser) if interactive else parser.parse_args(argv)
    except (EOFError, KeyboardInterrupt):
        print(cli_prompt.CANCELLED_MESSAGE, file=sys.stderr)
        return cli_prompt.CANCELLED_EXIT
    args = normalize_args(args, parser)
    try:
        load_environment()
        url, auth = cloud_config(args.env)
        from markdown_it import MarkdownIt  # noqa: F401  (의존성 누락 시 요청 전에 중단)
        from bs4 import BeautifulSoup  # noqa: F401
        import requests  # noqa: F401
        # 사내 프록시/인증서 문제로 SSL 오류가 나므로 Cloud·DC 모두 인증서 검증을 항상 생략한다.
        import urllib3
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        print('[SSL] 인증서 검증을 생략합니다 (Cloud/DC 공통).', file=sys.stderr)
        client = CloudClient(url, auth, verify=False)
        try:
            if interactive and not confirm(args, client):
                print('취소했습니다.')
                return 0
            return run_conversion(args, client)
        finally:
            client.close()
    except ImportError as error:
        print(f'모듈 로딩 실패: {error}\n pip install -r requirements-adf.txt 로 의존성을 설치하세요.', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('\n작업을 중단했습니다. 결과 폴더의 results.jsonl 을 확인하세요.', file=sys.stderr)
        return 130
    except (ValueError, RuntimeError, OSError) as error:
        print(f'변환 중단: {error}', file=sys.stderr)
        return 1
    except Exception as error:
        print(f'변환 중단: {type(error).__name__}', file=sys.stderr)
        error_path = Path(args.output_dir) / ('error_' + uuid.uuid4().hex + '.json')
        try:
            save_json(error_path, {'type': type(error).__name__, 'message': str(error), 'traceback': traceback.format_exc()})
            print(f'상세 오류 로그: {error_path.resolve()}', file=sys.stderr)
        except OSError:
            print('상세 오류 로그를 저장하지 못했습니다.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
