#!/usr/bin/env python3
"""JCMA 이관 후 Cloud 에서 표/서식이 깨진 이슈를 DC 원문과 비교해 한 번에 찾는 읽기 전용 검사기.

DC(REST v2)의 원문과 Cloud(REST v3)의 ADF 를 필드별로 비교한다. Cloud 는 절대 수정하지 않는다.

찾는 유형 (필드 단위, 한 필드가 여러 유형일 수 있음)
  TABLE_MISSING   DC 원문에는 표(위키 `||a||b||` `|a|b|` 또는 <table>)가 있는데 Cloud ADF 에는 표가 하나도 없음
  TABLE_FEWER     Cloud 의 표 개수가 DC 보다 적음 (일부 표만 사라짐; 추정치이므로 참고용)
  EMPTY_IN_CLOUD  DC 에는 값이 있는데 Cloud 필드가 비어 있음
  WIKI_LEFTOVER   Cloud 본문에 위키 문법이 글자로 남아 있음 (표 행 `|a|b|`, {code}/{panel}/{color} 매크로,
                  `h2.` 제목, `!image.png!`)
  NOT_IN_CLOUD    DC 이슈가 Cloud 에서 조회되지 않음 (키 변경/미이관/권한)

범위는 convert_adf_dc.py 와 같다: --issue KEY 또는 --project KEY[,KEY].
필드 범위: 기본은 DC 텍스트 커스텀 필드 전체. --screen-fields 로 DC 프로젝트의 화면(Screen)에 배치된 커스텀 필드만
(project: 어느 화면이든 / create / edit / view) 검사할 수 있다. DC 에서 화면에 없던 필드는 Cloud 에서도 없다고 보고 제외한다.
화면 배치는 DC DB(읽기 전용 SELECT)에서 읽으므로 env 의 JIRA_DB_* 설정이 필요하다. Description·Environment 는 항상 검사한다.
결과: scan_wiki_loss_reports/<실행시각>/
  report.html            브라우저용 리포트 (이슈별 링크, 유형, 복사 가능한 convert_adf_dc.py 명령, 완료 체크)
  commands_preview.sh    문제 이슈를 convert_adf_dc.py 미리보기로 돌리는 명령 모음
  commands_real.sh       같은 이슈를 실제 반영으로 돌리는 명령 모음 (Cloud 수정)
  report.csv / flagged_issues.txt / summary.json
"""
import argparse
import csv
from datetime import datetime, timezone
import html
import json
from pathlib import Path
import re
import shlex
import sys
import time
import traceback
from urllib.parse import quote
import uuid

import cli_prompt
import convert_adf
from convert_adf import CloudClient, cloud_config, format_duration, load_environment, load_field_map, save_json
from convert_adf import prompt_menu, prompt_value
from convert_adf_dc import (
    _CODE_BLOCK,
    DcReader,
    bulk_search,
    PROJECT_KEY,
    command_line,
    build_parser as _build_dc_parser,
    ISSUE_KEY,
    normalize_args as _normalize_dc_args,
    select_fields,
)

VERSION = '1.0.0'
CATEGORIES = ('TABLE_MISSING', 'TABLE_FEWER', 'EMPTY_IN_CLOUD', 'WIKI_LEFTOVER', 'NOT_IN_CLOUD')

_WIKI_ROW = re.compile(r'^\s*\|.*\|\s*$')
_LEFTOVER_PATTERNS = {
    'table_row': _WIKI_ROW,
    'macro': re.compile(r'\{(?:code|noformat|panel|color|quote|html|expand|info|note|warning|tip)\b[^}\n]*\}'),
    'heading': re.compile(r'^\s*h[1-6]\.\s+\S'),
    'image': re.compile(r'!\S+?\.(?:png|jpe?g|gif|bmp|svg|webp)(?:\|[^!\n]*)?!', re.I),
}


# ---------------------------------------------------------------------------
# 분석 (순수 함수: 네트워크 없음)
# ---------------------------------------------------------------------------
def count_dc_tables(raw):
    """DC 원문의 표 개수 = 연속된 위키 표 행 묶음 + <table> 태그. {code}/{noformat} 블록은 제외한다.

    Jira 위키는 빈 줄로 떨어진 행을 별개의 표로 그리므로 묶음 단위로 센다.
    """
    text = _CODE_BLOCK.sub('', raw or '')
    html_tables = len(re.findall(r'<table\b', text, re.I))
    blocks, in_run = 0, False
    for line in text.splitlines():
        is_row = bool(_WIKI_ROW.match(line)) and line.strip().count('|') >= 2 and line.strip() != '||'
        if is_row and not in_run:
            blocks += 1
        in_run = is_row
    return blocks + html_tables


def adf_facts(value):
    """Cloud 필드 값(ADF dict / 문자열 / None) -> {'empty', 'tables', 'lines'}. 코드 블록 안의 글자는 제외."""
    facts = {'empty': True, 'tables': 0, 'lines': []}
    if value is None:
        return facts
    if isinstance(value, str):
        facts['empty'] = not value.strip()
        facts['lines'] = value.splitlines()
        return facts

    def inline_lines(node):
        lines, current = [], []
        for child in node.get('content') or []:
            kind = child.get('type')
            if kind == 'hardBreak':
                lines.append(''.join(current))
                current = []
            elif kind == 'text':
                current.append(child.get('text', ''))
            else:  # mention/emoji/inlineCard 등: 글자는 없지만 비어 있지는 않다
                current.append(' ')
        lines.append(''.join(current))
        return lines

    def walk(node):
        kind = node.get('type')
        if kind == 'codeBlock':
            facts['empty'] = False
            return
        if kind == 'table':
            facts['tables'] += 1
        if kind in ('paragraph', 'heading'):
            lines = inline_lines(node)
            if any(line.strip() for line in lines):
                facts['empty'] = False
            facts['lines'].extend(lines)
            return
        if kind in ('media', 'mediaSingle', 'mediaGroup', 'inlineCard', 'rule'):
            facts['empty'] = False
        for child in node.get('content') or []:
            walk(child)
    if isinstance(value, dict):
        walk(value)
    return facts


def leftover_kinds(lines):
    """위키 문법이 글자로 남은 종류 (중복 제거, 순서 유지)."""
    found = []
    for name, pattern in _LEFTOVER_PATTERNS.items():
        for line in lines:
            if name == 'table_row' and (line.strip().count('|') < 2 or line.strip() == '||'):
                continue
            if pattern.search(line):
                found.append(name)
                break
    return found


def analyze_field(dc_raw, cloud_value):
    """DC 원문 한 필드와 Cloud 값을 비교해 {'categories': [...], 'dc_tables', 'cloud_tables', 'leftover'} 를 돌려준다.

    문제가 없으면 categories 가 비어 있다. DC 값이 비어 있으면 비교하지 않는다(None).
    """
    if not isinstance(dc_raw, str) or not dc_raw.strip():
        return None
    dc_tables = count_dc_tables(dc_raw)
    facts = adf_facts(cloud_value)
    categories = []
    if facts['empty']:
        categories.append('EMPTY_IN_CLOUD')            # 값이 통째로 없으면 표 누락은 여기에 포함된다
    elif dc_tables and facts['tables'] == 0:
        categories.append('TABLE_MISSING')
    elif dc_tables and facts['tables'] < dc_tables:
        categories.append('TABLE_FEWER')
    leftover = leftover_kinds(facts['lines'])
    if leftover:
        categories.append('WIKI_LEFTOVER')
    return {'categories': categories, 'dc_tables': dc_tables, 'cloud_tables': facts['tables'], 'leftover': leftover}


# ---------------------------------------------------------------------------
# 실행
# ---------------------------------------------------------------------------
SCREEN_CHOICES = ('all', 'project', 'create', 'edit', 'view')
SCREEN_LABEL = {'all': 'DC 텍스트 커스텀 필드 전체', 'project': 'DC 프로젝트 화면에 배치된 필드만',
                'create': 'DC Create 화면에 배치된 필드만', 'edit': 'DC Edit 화면에 배치된 필드만',
                'view': 'DC View 화면에 배치된 필드만'}
_OPERATION = {'create': 0, 'edit': 1, 'view': 2}        # fieldscreenschemeitem.operation (NULL = 기본 화면)
_SCHEME_JOIN = """
FROM project p
JOIN nodeassociation na ON na.source_node_id = p.id AND na.source_node_entity = 'Project'
    AND na.sink_node_entity = 'IssueTypeScreenScheme' AND na.association_type = 'ProjectScheme'
"""
_SCHEME_COUNT_SQL = 'SELECT COUNT(*) AS n' + _SCHEME_JOIN + 'WHERE p.pkey = %s'
_FIELDS_SQL = ('SELECT DISTINCT li.fieldidentifier AS field_id' + _SCHEME_JOIN + """
JOIN issuetypescreenschemeentity route ON route.scheme = na.sink_node_id
JOIN fieldscreenschemeitem item ON item.fieldscreenscheme = route.fieldscreenscheme
JOIN fieldscreentab tab ON tab.fieldscreen = item.fieldscreen
JOIN fieldscreenlayoutitem li ON li.fieldscreentab = tab.id
WHERE p.pkey = %s AND li.fieldidentifier LIKE 'customfield%%'""")
# create/edit/view: 해당 operation 의 화면, 없으면 기본(operation NULL) 화면 (Jira 와 같은 규칙)
_OPERATION_FILTER = """
  AND (item.operation = %s OR (item.operation IS NULL AND NOT EXISTS (
        SELECT 1 FROM fieldscreenschemeitem explicit_item
        WHERE explicit_item.fieldscreenscheme = item.fieldscreenscheme AND explicit_item.operation = %s)))"""


def _connect_dc_db():
    import pymysql
    from common_utils import get_db_config_from_env
    config = get_db_config_from_env()
    if not (config['host'] and config['user'] and config['database']):
        raise RuntimeError('env 에 JIRA_DB_HOST/JIRA_DB_USER/JIRA_DB_NAME 이 없어 DC DB 에 접속할 수 없습니다')
    connection = pymysql.connect(host=config['host'], port=config['port'], user=config['user'], password=config['password'],
                                 database=config['database'], charset='utf8mb4', cursorclass=pymysql.cursors.DictCursor,
                                 connect_timeout=20)
    with connection.cursor() as cursor:
        cursor.execute('SET SESSION TRANSACTION READ ONLY')
    return connection


class DcScreens:
    """DC DB 에서 프로젝트의 화면(Screen)에 배치된 커스텀 필드 ID(customfield_N)를 조회한다 (읽기 전용 SELECT).

    프로젝트 → 이슈 유형 화면 스킴 → 화면 스킴 항목(operation) → 화면 → 탭 → 필드 배치.
    DC 에서 화면에 없던 필드는 Cloud 에서도 없다고 보고 검사에서 제외하는 데 쓴다. 이슈 유형별 차이는 합쳐서 본다.
    """

    def __init__(self, connect=None):
        self._connect, self._connection, self._cache = connect or _connect_dc_db, None, {}

    def close(self):
        if self._connection is not None:
            try:
                self._connection.close()
            finally:
                self._connection = None

    def _query(self, sql, params):
        if self._connection is None:
            self._connection = self._connect()
        with self._connection.cursor() as cursor:
            cursor.execute(sql, params)
            return cursor.fetchall()

    def field_ids(self, project_key, kind):
        """kind: project(어느 화면이든) / create / edit / view. 결과는 프로젝트·종류별로 캐시한다."""
        if (project_key, kind) not in self._cache:
            if int(self._query(_SCHEME_COUNT_SQL, (project_key,))[0]['n']) == 0:
                raise LookupError('프로젝트의 화면 스킴 연결을 DC DB 에서 찾지 못했습니다 (프로젝트 키 확인)')
            sql, params = _FIELDS_SQL, [project_key]
            if kind in _OPERATION:
                sql, params = sql + _OPERATION_FILTER, [project_key, _OPERATION[kind], _OPERATION[kind]]
            rows = self._query(sql, tuple(params))
            self._cache[(project_key, kind)] = {str(row['field_id']) for row in rows if str(row['field_id']).startswith('customfield_')}
        return self._cache[(project_key, kind)]


class Scan:
    def __init__(self, args, client, reader, mapping, names, directory, screens=None):
        self.args, self.client, self.reader = args, client, reader
        self.mapping, self.names, self.directory = mapping, names, directory
        self.cloud_fields = list(dict.fromkeys(mapping.get(f, f) for f in names))
        self.started = time.monotonic()
        self.checked_issues = self.checked_fields = 0
        self.counts = {category: 0 for category in CATEGORIES}
        self.flagged = {}                      # issue_key -> set(categories)
        self.records = []                      # 필드 단위 결과 (리포트/명령 생성용)
        self.bulk_off, self.bulk_errors_seen, self.bulk_bad_pages, self.bulk_split = False, set(), 0, 0
        self.screens, self._allowed, self.screen_skipped = screens or DcScreens(), {}, 0
        self.not_in_cloud = []
        self.csv_file = (directory / 'report.csv').open('w', encoding='utf-8-sig', newline='')
        self.csv = csv.writer(self.csv_file)
        self.csv.writerow(['issue_key', 'field_id', 'cloud_field_id', 'field_name', 'categories', 'dc_tables',
                           'cloud_tables', 'wiki_leftover', 'cloud_url', 'dc_url', 'convert_command'])

    def close(self):
        self.csv_file.close()
        closer = getattr(self.screens, 'close', None)
        if callable(closer):
            closer()

    def read_cloud(self, keys):
        """{KEY: fields}. 대량 JQL 조회(400이면 문제 키만 분리) → 못 읽은 키는 이슈별 GET. 없는 이슈는 값이 None."""
        found, unresolved = {}, []
        if self.bulk_off:
            unresolved = list(keys)
        else:
            outcome = bulk_search(self.client, list(keys), self.cloud_fields, expand=False)
            found, unresolved = outcome['found'], outcome['unresolved']
            if outcome['errors'] and not self.bulk_errors_seen:
                self.bulk_errors_seen.add(outcome['errors'][0])
                print(f"[BULK-READ] 대량 조회에서 일부 이슈가 분리됩니다(Cloud에 없는 이슈 등). 첫 사유: {outcome['errors'][0][:300]}\n"
                      '             이슈별 GET 으로 확인하며, 같은 사유는 다시 출력하지 않고 마지막에 개수만 알려 드립니다.', flush=True)
            self.bulk_split += len(outcome['unresolved'])
            self.bulk_bad_pages = self.bulk_bad_pages + 1 if outcome['systematic'] else 0
            if self.bulk_bad_pages >= 2:             # 두 페이지 연속 검색 자체가 실패할 때만 끈다
                self.bulk_off = True
                print('[BULK-READ] 대량 조회가 계속 실패해 이후에는 이슈별 GET 으로 처리합니다.', flush=True)
        result = {}
        for key in keys:
            fields = found.get(key.upper())
            if fields is None:                       # Cloud 에 없거나, 대량 조회에서 빠진 이슈: 직접 확인
                try:
                    fields = self.client.read_fields(key, self.cloud_fields, expand=False)
                except Exception as error:
                    status = getattr(error, 'status_code', None)
                    fields = None if status in (400, 404) else {'__error__': str(error)[:200]}
            result[key.upper()] = fields
        return result

    def allowed_fields(self, project):
        """화면에 배치된 Cloud 필드 ID 집합. None 이면 필터를 쓰지 않는다(전체 검사)."""
        kind = getattr(self.args, 'screen_fields', 'all')
        if kind == 'all':
            return None
        if project not in self._allowed:
            try:
                allowed = self.screens.field_ids(project, kind)
            except Exception as error:
                print(f'[SCREEN] {project}: DC 화면 정보를 읽지 못해 이 프로젝트는 필드 전체를 검사합니다 ({str(error)[:200]})', flush=True)
                allowed = None
            else:
                customs = [fid for fid in self.names if fid.startswith('customfield_')]
                excluded = [self.names[fid] for fid in customs if fid not in allowed]
                print(f'[SCREEN] {project}: {SCREEN_LABEL[kind]} → 검사 {len(customs) - len(excluded)}개 / 제외 {len(excluded)}개'
                      + (f' (제외: {", ".join(excluded[:8])}{" …" if len(excluded) > 8 else ""})' if excluded else ''), flush=True)
            self._allowed[project] = allowed
        return self._allowed[project]

    def flag(self, key, category):
        self.flagged.setdefault(key, set()).add(category)
        self.counts[category] += 1

    def check_issues(self, issues):
        keys = [str(issue.get('key') or '').upper() for issue in issues]
        cloud = self.read_cloud(keys)
        for issue, key in zip(issues, keys):
            self.checked_issues += 1
            dc_fields = issue.get('fields') or {}
            cloud_fields = cloud.get(key)
            issue_url = self.client.base_url + '/browse/' + quote(key, safe='')
            dc_url = self.reader.base + '/browse/' + quote(key, safe='')
            has_content = any(isinstance(dc_fields.get(f), str) and dc_fields.get(f).strip() for f in self.names)
            if cloud_fields is None:
                if has_content:
                    self.flag(key, 'NOT_IN_CLOUD')
                    self.not_in_cloud.append({'key': key, 'dc_url': dc_url})
                    self.csv.writerow([key, '', '', '', 'NOT_IN_CLOUD', '', '', '', issue_url, dc_url, ''])
                continue
            if '__error__' in cloud_fields:
                print(f'[READ-FAIL] {key} | {cloud_fields["__error__"]}', flush=True)
                continue
            allowed = self.allowed_fields(key.rpartition('-')[0])
            for field_id, name in self.names.items():
                target = self.mapping.get(field_id, field_id)
                if allowed is not None and field_id.startswith('customfield_') and field_id not in allowed:
                    self.screen_skipped += 1
                    continue                                   # DC 화면에 배치되지 않은 필드 (Cloud 도 같다고 본다)
                if target not in cloud_fields:
                    continue                                   # Cloud 에 없는 필드/화면 미배치: 비교 불가
                outcome = analyze_field(dc_fields.get(field_id), cloud_fields.get(target))
                if outcome is None:
                    continue
                self.checked_fields += 1
                if not outcome['categories']:
                    continue
                for category in outcome['categories']:
                    self.flag(key, category)
                self.records.append({'key': key, 'field_id': field_id, 'name': name, 'categories': outcome['categories'],
                                     'dc_tables': outcome['dc_tables'], 'cloud_tables': outcome['cloud_tables'],
                                     'leftover': outcome['leftover'], 'cloud_url': issue_url, 'dc_url': dc_url})
                self.csv.writerow([key, field_id, target, name, '+'.join(outcome['categories']),
                                   outcome['dc_tables'], outcome['cloud_tables'], ','.join(outcome['leftover']),
                                   issue_url, dc_url, build_command(self.args, key, [field_id], real=True)])
                print(f'[{"+".join(outcome["categories"])}] {key}:{name} | 표 DC {outcome["dc_tables"]} / Cloud '
                      f'{outcome["cloud_tables"]}' + (f' | 위키 잔여 {",".join(outcome["leftover"])}' if outcome['leftover'] else ''),
                      flush=True)
        self.csv_file.flush()

    def finish(self):
        elapsed = max(time.monotonic() - self.started, 0.001)
        (self.directory / 'flagged_issues.txt').write_text(
            ''.join(key + '\n' for key in sorted(self.flagged, key=_key_order)), encoding='utf-8')
        save_json(self.directory / 'summary.json', {
            'scope': self.args.issue or self.args.project, 'checked_issues': self.checked_issues,
            'checked_fields': self.checked_fields, 'flagged_issues': len(self.flagged),
            'field_hits_by_category': self.counts, 'elapsed_seconds': round(elapsed, 2),
            'field_scope': getattr(self.args, 'screen_fields', 'all'), 'skipped_by_screen': self.screen_skipped})
        issues = group_by_issue(self.records, self.args)
        stats = {'scope': self.args.issue or self.args.project, 'checked_issues': self.checked_issues,
                 'checked_fields': self.checked_fields, 'counts': self.counts, 'elapsed': format_duration(elapsed),
                 'cloud': self.client.base_url, 'dc': self.reader.base, 'env': self.args.env, 'source_env': self.args.source_env,
                 'fields_label': SCREEN_LABEL[getattr(self.args, 'screen_fields', 'all')],
                 'generated': datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
        write_reports(self.directory, issues, self.not_in_cloud, stats, self.args)
        print(f'\n완료: 이슈 {self.checked_issues:,}건 / 필드 {self.checked_fields:,}건 점검 | 문제 이슈 {len(self.flagged):,}건 '
              f'| {self.counts} | 소요 {format_duration(elapsed)}')
        if self.bulk_split:
            print(f'[BULK-READ] 대량 조회에서 분리해 이슈별로 확인한 이슈 {self.bulk_split:,}건 (Cloud에 없는 이슈 등)')
        print(f'결과: {self.directory}')
        print('  report.html         브라우저로 열어 이슈별로 확인하고 명령을 복사하세요')
        print('  commands_preview.sh convert_adf_dc.py 미리보기 명령 모음 (Cloud 변경 없음)')
        print('  commands_real.sh    convert_adf_dc.py 실제 반영 명령 모음 (Cloud 수정)')
        if self.flagged:
            print(f'수동 이관: 먼저 `bash {self.directory / "commands_preview.sh"}` 로 미리보기 → 이상 없으면 이슈별로 '
                  'report.html 의 [실제 반영 명령 복사]를 실행하세요.')
        return 1 if self.flagged else 0


def _key_order(key):
    prefix, _, number = key.rpartition('-')
    return (prefix, int(number) if number.isdigit() else 0)


def run_scan(args, client):
    from migration_attachments import SourceClient, source_configs
    configs = source_configs()
    if args.source_env not in configs:
        raise ValueError(f'JIRA_DC_{args.source_env}_URL 과 인증 정보를 env 에 설정하세요 (DC 원문 조회에 필요)')
    source = SourceClient(configs, args.source_env, verify=False)
    scan = None
    try:
        reader = DcReader(source)
        mapping = load_field_map(args.field_map)
        names, notes = select_fields(args, reader, mapping)
        directory = Path(args.output_dir) / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S') + '-' + uuid.uuid4().hex[:8])
        directory.mkdir(parents=True, exist_ok=True)
        scan = Scan(args, client, reader, mapping, names, directory)
        print(f'DC: {reader.base} | Cloud: {client.base_url} | 읽기 전용 검사 | 결과: {directory}')
        print(f'대상 필드 {len(names)}개: ' + ', '.join(names))
        for note in notes:
            print(f'[NOTE] {note}', flush=True)
        field_ids = list(names)
        if args.issue:
            scan.check_issues([reader.get_issue(args.issue, field_ids)])
        else:
            projects = args.project.split(',')
            for position, project in enumerate(projects, 1):
                seen = 0
                for issues, start, total in reader.iter_project_pages(project, field_ids, args.page_size):
                    seen += len(issues)
                    print(f'[PAGE] {project} ({position}/{len(projects)}) | {start + 1:,}~{start + len(issues):,} / {total:,} '
                          f'({(start + len(issues)) / max(total, 1) * 100:.0f}%) | 문제 이슈 {len(scan.flagged):,}건', flush=True)
                    scan.check_issues(issues)
                if not seen:
                    print(f'[WARN] 프로젝트 {project}: 조회된 이슈가 없습니다 (키 오타/권한 확인)', flush=True)
        return scan.finish()
    finally:
        if scan is not None:
            scan.close()
        close = getattr(source, 'close', None)
        if callable(close):
            close()


def build_parser():
    parser = _build_dc_parser()
    parser.description = 'DC 원문과 Cloud ADF 를 비교해 표/서식이 깨진 이슈를 한 번에 찾는 읽기 전용 검사기'
    parser.add_argument('--screen-fields', choices=SCREEN_CHOICES, default='all',
                        help='검사할 커스텀 필드 범위: all(기본, DC 텍스트 필드 전체) / project(DC 프로젝트 화면 어디든 배치된 것) / create / edit / view (DC DB 조회 필요)')
    parser.set_defaults(output_dir='scan_wiki_loss_reports')
    return parser


def normalize_args(args, parser):
    if getattr(args, 'real_run', False):
        parser.error('이 스크립트는 읽기 전용입니다. 수정하려면 convert_adf_dc.py 를 사용하세요.')
    args = _normalize_dc_args(args, parser)
    if getattr(args, 'target_issue', None):
        parser.error('--target-issue 는 지원하지 않습니다 (Cloud 키가 DC 키와 같다고 가정합니다)')
    args.workers = 1
    return args


def build_command(args, issue_key, field_ids, real):
    """문제가 있는 필드만 다시 변환하는 convert_adf_dc.py 한 줄 명령 (DC 키 = Cloud 키 가정)."""
    parts = ['python3', 'convert_adf_dc.py', '--env', args.env, '--source-env', args.source_env, '--issue', issue_key]
    for field_id in field_ids:
        parts += ['--field', field_id]
    if getattr(args, 'field_map', None):
        parts += ['--field-map', args.field_map]
    if getattr(args, 'allow_same_field_ids', False):
        parts.append('--allow-same-field-ids')
    if real:
        parts.append('--real-run')
    return ' '.join(shlex.quote(part) for part in parts)


def group_by_issue(records, args):
    """필드 단위 결과를 이슈 단위로 묶는다 (키 순서). NOT_IN_CLOUD 는 필드가 없어 여기에 없다."""
    grouped = {}
    for record in records:
        grouped.setdefault(record['key'], []).append(record)
    issues = []
    for key in sorted(grouped, key=_key_order):
        fields = grouped[key]
        field_ids = list(dict.fromkeys(f['field_id'] for f in fields))
        issues.append({
            'key': key, 'project': key.rpartition('-')[0], 'fields': fields,
            'categories': sorted({c for f in fields for c in f['categories']}, key=CATEGORIES.index),
            'cloud_url': fields[0]['cloud_url'], 'dc_url': fields[0]['dc_url'],
            'preview': build_command(args, key, field_ids, real=False),
            'real': build_command(args, key, field_ids, real=True)})
    return issues


_BADGE = {'TABLE_MISSING': ('표 사라짐', 'bad'), 'TABLE_FEWER': ('표 일부 누락(추정)', 'warn'),
          'EMPTY_IN_CLOUD': ('Cloud 값 비어 있음', 'bad'), 'WIKI_LEFTOVER': ('위키 문법이 글자로 남음', 'warn'),
          'NOT_IN_CLOUD': ('Cloud에 없음', 'info')}
_LEFTOVER_LABEL = {'table_row': '표 행(|a|b|)', 'macro': '{매크로}', 'heading': 'h2. 제목', 'image': '!이미지!'}


def write_reports(directory, issues, not_in_cloud, stats, args):
    (directory / 'commands_preview.sh').write_text(
        '#!/bin/bash\n# 미리보기: Cloud 를 수정하지 않습니다. 결과는 convert_adf_dc_reports/ 에서 확인하세요.\n'
        + ''.join(f'# {i["key"]} ({", ".join(i["categories"])})\n{i["preview"]}\n' for i in issues), encoding='utf-8')
    (directory / 'commands_real.sh').write_text(
        '#!/bin/bash\n# 실제 반영: Cloud 를 수정합니다. 반드시 commands_preview.sh 로 먼저 확인하세요.\n'
        + ''.join(f'# {i["key"]} ({", ".join(i["categories"])})\n{i["real"]}\n' for i in issues), encoding='utf-8')
    (directory / 'report.html').write_text(render_report(issues, not_in_cloud, stats), encoding='utf-8')


def render_report(issues, not_in_cloud, stats):
    esc = lambda value: html.escape(str(value), quote=True)
    badge = lambda category: f'<span class="b {_BADGE[category][1]}">{esc(_BADGE[category][0])}</span>'
    rows = []
    for issue in issues:
        fields = ''.join(
            '<div class="f"><b>{name}</b> <code>{fid}</code><span class="n">표 DC {dc} / Cloud {cloud}</span>{left}</div>'.format(
                name=esc(f['name']), fid=esc(f['field_id']), dc=f['dc_tables'], cloud=f['cloud_tables'],
                left=('<span class="n">남은 위키: ' + esc(', '.join(_LEFTOVER_LABEL.get(k, k) for k in f['leftover'])) + '</span>') if f['leftover'] else '')
            for f in issue['fields'])
        search = ' '.join([issue['key'], *[f['name'] + ' ' + f['field_id'] for f in issue['fields']]]).lower()
        rows.append(
            f'<tr data-key="{esc(issue["key"])}" data-cats="{esc(" ".join(issue["categories"]))}" data-search="{esc(search)}" '
            f'data-preview="{esc(issue["preview"])}" data-real="{esc(issue["real"])}">'
            f'<td><input type="checkbox" class="done" aria-label="{esc(issue["key"])} 이관 완료"></td>'
            f'<td><b>{esc(issue["key"])}</b><div class="links"><a href="{esc(issue["dc_url"])}" target="_blank" rel="noopener noreferrer">DC ↗</a> '
            f'<a href="{esc(issue["cloud_url"])}" target="_blank" rel="noopener noreferrer">Cloud ↗</a></div></td>'
            f'<td>{"".join(badge(c) for c in issue["categories"])}</td><td>{fields}</td>'
            f'<td class="cmd"><button type="button" data-copy="preview">미리보기 명령 복사</button>'
            f'<button type="button" class="real" data-copy="real">실제 반영 명령 복사</button></td></tr>')
    missing = ''.join(f'<li><b>{esc(m["key"])}</b> <a href="{esc(m["dc_url"])}" target="_blank" rel="noopener noreferrer">DC ↗</a></li>'
                      for m in not_in_cloud)
    counts = stats['counts']
    cards = ''.join(f'<div class="card"><span>{esc(label)}</span><b>{esc(value)}</b></div>' for label, value in [
        ('점검 이슈', f'{stats["checked_issues"]:,}'), ('점검 필드', f'{stats["checked_fields"]:,}'),
        ('문제 이슈', f'{len(issues) + len(not_in_cloud):,}'), ('표 사라짐', counts['TABLE_MISSING']),
        ('표 일부 누락(추정)', counts['TABLE_FEWER']), ('Cloud 값 비어 있음', counts['EMPTY_IN_CLOUD']),
        ('위키 글자 잔여', counts['WIKI_LEFTOVER']), ('소요 시간', stats['elapsed'])])
    options = ''.join(f'<option value="{c}">{esc(_BADGE[c][0])}</option>' for c in CATEGORIES if c != 'NOT_IN_CLOUD')
    return (_TEMPLATE.replace('@@SCOPE@@', esc(stats['scope'])).replace('@@CLOUD@@', esc(stats['cloud']))
            .replace('@@DC@@', esc(stats['dc'])).replace('@@ENV@@', esc(stats['env'])).replace('@@SRC@@', esc(stats['source_env']))
            .replace('@@FIELDS@@', esc(stats.get('fields_label', ''))).replace('@@GENERATED@@', esc(stats['generated'])).replace('@@CARDS@@', cards).replace('@@OPTIONS@@', options)
            .replace('@@ROWS@@', ''.join(rows) or '<tr><td colspan="5" class="empty">문제가 발견된 이슈가 없습니다.</td></tr>')
            .replace('@@MISSING@@', (f'<section><h2>Cloud에서 조회되지 않는 이슈 ({len(not_in_cloud)}건)</h2>'
                                     '<p class="n">이관 누락/키 변경/권한 문제일 수 있어 변환 명령을 만들지 않았습니다. 이관 여부부터 확인하세요.</p>'
                                     f'<ul>{missing}</ul></section>') if not_in_cloud else '')
            .replace('@@RUN@@', esc(stats['generated'] + '|' + str(stats['scope']) + '|' + stats['env'])))


_TEMPLATE = """<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>DC ↔ Cloud 변환 손실 검사 리포트</title>
<style>
:root{--bg:#f8fafc;--card:#fff;--bd:#e2e8f0;--tx:#0f172a;--mu:#64748b;--pr:#0284c7;--bad:#b91c1c;--warn:#b45309;--info:#475569}
*{box-sizing:border-box}body{margin:0;padding:24px;background:var(--bg);color:var(--tx);font:13px/1.5 -apple-system,"Segoe UI",Roboto,Arial,sans-serif}
h1{margin:0 0 4px;font-size:21px}h2{font-size:15px}.n{color:var(--mu);font-size:12px;margin-left:8px}
header,section{background:var(--card);border:1px solid var(--bd);border-radius:12px;padding:16px 20px;margin-bottom:16px}
.meta{color:var(--mu);margin:0 0 12px}.cards{display:flex;flex-wrap:wrap;gap:10px}
.card{background:#f1f5f9;border:1px solid var(--bd);border-radius:8px;padding:8px 14px;min-width:110px}
.card span{display:block;color:var(--mu);font-size:11px}.card b{font-size:17px}
ol{margin:6px 0 0;padding-left:20px}code{background:#f1f5f9;border-radius:4px;padding:1px 5px;font-size:11px}
.toolbar{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-bottom:12px}
input[type=search],select{padding:8px 12px;border:1px solid var(--bd);border-radius:8px;font-size:13px;background:#fff}
input[type=search]{min-width:280px}button{cursor:pointer;border:1px solid var(--bd);background:#fff;border-radius:6px;padding:5px 10px;font-size:12px}
button:hover{background:#f1f5f9}button.real{border-color:#fca5a5;color:var(--bad)}button.copied{background:#dcfce7;border-color:#86efac;color:#166534}
table{width:100%;border-collapse:collapse}th{text-align:left;background:#f8fafc;color:#475569;padding:10px;border-bottom:2px solid var(--bd);position:sticky;top:0}
td{padding:10px;border-bottom:1px solid var(--bd);vertical-align:top}tr[hidden]{display:none}tr.finished td{opacity:.45}
.b{display:inline-block;border-radius:4px;padding:2px 7px;margin:0 4px 4px 0;font-size:11px;font-weight:600;color:#fff}
.b.bad{background:var(--bad)}.b.warn{background:var(--warn)}.b.info{background:var(--info)}
.links a{margin-right:8px;color:var(--pr);text-decoration:none;font-size:12px}.f{margin-bottom:6px}.cmd button{display:block;margin-bottom:6px;white-space:nowrap}
.empty{text-align:center;color:var(--mu);padding:30px}.safe{color:#166534}.danger{color:var(--bad)}
</style></head><body>
<header>
<h1>DC ↔ Cloud 변환 손실 검사 리포트</h1>
<p class="meta">범위 <b>@@SCOPE@@</b> · Cloud(@@ENV@@) <code>@@CLOUD@@</code> · DC(@@SRC@@) <code>@@DC@@</code> · 필드 범위 @@FIELDS@@ · 생성 @@GENERATED@@ · 읽기 전용 검사(Cloud 변경 없음)</p>
<div class="cards">@@CARDS@@</div>
</header>
<section>
<h2>수동 이관 방법</h2>
<ol>
<li>이슈를 <b>DC ↗ / Cloud ↗</b> 링크로 열어 화면을 비교합니다.</li>
<li><span class="safe">[미리보기 명령 복사]</span>를 테스트 환경 터미널에 붙여 실행합니다. Cloud는 바뀌지 않고, 변환 결과와 Cloud 현재 값이 <code>convert_adf_dc_reports/</code> 에 저장됩니다.</li>
<li>이상이 없으면 <span class="danger">[실제 반영 명령 복사]</span>를 실행합니다. 문제가 있는 필드만 다시 변환하며 Cloud 값을 덮어씁니다.</li>
<li>끝나면 완료 체크(이 브라우저에 저장됨)를 하고, 마지막에 <code>scan_wiki_loss.py</code> 를 다시 실행해 남은 문제가 없는지 확인합니다.</li>
</ol>
</section>
<section>
<div class="toolbar">
<input type="search" id="q" placeholder="이슈 키, 필드명, 필드 ID 검색" autocomplete="off">
<select id="cat"><option value="">유형: 전체</option>@@OPTIONS@@</select>
<label><input type="checkbox" id="hideDone"> 완료한 이슈 숨기기</label>
<span class="n" id="count"></span>
<button type="button" id="copyAllPreview">보이는 이슈 미리보기 명령 전체 복사</button>
<button type="button" id="copyAllReal" class="real">보이는 이슈 실제 반영 명령 전체 복사</button>
</div>
<table><thead><tr><th>완료</th><th>이슈</th><th>유형</th><th>문제 필드</th><th>이관 명령</th></tr></thead>
<tbody id="rows">@@ROWS@@</tbody></table>
</section>
@@MISSING@@
<script>
const RUN="@@RUN@@",KEY='scan-wiki-loss:'+RUN;
const rows=[...document.querySelectorAll('#rows tr[data-key]')];
let done={};try{done=JSON.parse(localStorage.getItem(KEY)||'{}')||{}}catch(e){}
const q=document.getElementById('q'),cat=document.getElementById('cat'),hide=document.getElementById('hideDone'),count=document.getElementById('count');
function save(){try{localStorage.setItem(KEY,JSON.stringify(done))}catch(e){}}
function apply(){const t=q.value.trim().toLowerCase();let n=0;
 for(const r of rows){const d=!!done[r.dataset.key];r.classList.toggle('finished',d);r.querySelector('.done').checked=d;
  const ok=(!t||r.dataset.search.includes(t))&&(!cat.value||r.dataset.cats.split(' ').includes(cat.value))&&!(hide.checked&&d);
  r.hidden=!ok;if(ok)n++}
 count.textContent=n+' / '+rows.length+'개 표시 · 완료 '+Object.keys(done).length+'개'}
for(const r of rows)r.querySelector('.done').addEventListener('change',e=>{if(e.target.checked)done[r.dataset.key]=1;else delete done[r.dataset.key];save();apply()});
[q,cat,hide].forEach(el=>el.addEventListener('input',apply));
async function copy(text,button){try{await navigator.clipboard.writeText(text)}catch(e){const a=document.createElement('textarea');a.value=text;document.body.appendChild(a);a.select();document.execCommand('copy');a.remove()}
 const old=button.textContent;button.classList.add('copied');button.textContent='복사됨';setTimeout(()=>{button.classList.remove('copied');button.textContent=old},1200)}
document.getElementById('rows').addEventListener('click',e=>{const b=e.target.closest('button[data-copy]');if(b)copy(b.closest('tr').dataset[b.dataset.copy],b)});
for(const [id,kind] of [['copyAllPreview','preview'],['copyAllReal','real']])document.getElementById(id).addEventListener('click',e=>{
 const text=rows.filter(r=>!r.hidden).map(r=>r.dataset[kind]).join('\\n');if(!text)return;
 if(kind==='real'&&!confirm('보이는 '+text.split('\\n').length+'개 이슈의 Cloud 값을 덮어쓰는 명령입니다. 미리보기를 먼저 확인했나요?'))return;copy(text,e.target)});
apply();
</script></body></html>
"""


def scan_command_line(args):
    command = command_line(args, 'scan_wiki_loss.py', threads=False)
    return command + (f' --screen-fields {args.screen_fields}' if args.screen_fields != 'all' else '')


def interactive_args(parser):
    print(f'\nDC 원문 ↔ Cloud 비교 검사 (읽기 전용, 표/서식 깨짐 찾기) v{VERSION}')
    args = parser.parse_args([])
    args.env = 'SANDBOX' if prompt_menu('[1/4] 검사할 Jira Cloud', {'1': 'SANDBOX', '2': 'OPS'}) == '1' else 'OPS'
    args.source_env = 'OPS' if prompt_menu('[2/4] 원본 Jira DC', {'1': 'OPS', '2': 'STG'}) == '1' else 'STG'
    if prompt_menu('[3/4] 검사 범위', {'1': '이슈 단건', '2': '프로젝트 전체 (문제 이슈 목록 추출)'}) == '1':
        args.issue = prompt_value('이슈 번호: ', valid=lambda v: bool(ISSUE_KEY.fullmatch(v.upper()))).upper()
    else:
        args.project = prompt_value('프로젝트 키 (쉼표 구분): ',
                                    valid=lambda v: all(PROJECT_KEY.fullmatch(k.strip().upper()) for k in v.split(','))).upper()
    choices = {'1': '전체 (DC 텍스트 커스텀 필드 중 Cloud 매핑이 있는 것)', '2': 'DC 프로젝트 화면에 배치된 커스텀 필드만 (Create/Edit/View 어느 화면이든)',
               '3': 'DC Create 화면에 배치된 필드만', '4': 'DC Edit 화면에 배치된 필드만', '5': 'DC View 화면에 배치된 필드만'}
    args.screen_fields = SCREEN_CHOICES[int(prompt_menu('[4/4] 검사할 커스텀 필드 범위 (2~5번은 DC DB 접속 필요: env 의 JIRA_DB_*)', choices)) - 1]
    return args


def main(argv=None):
    parser = build_parser()
    interactive = cli_prompt.is_interactive(argv)
    try:
        args = interactive_args(parser) if interactive else parser.parse_args(argv)
    except (EOFError, KeyboardInterrupt):
        print(cli_prompt.CANCELLED_MESSAGE, file=sys.stderr)
        return cli_prompt.CANCELLED_EXIT
    args = normalize_args(args, parser)
    if interactive:
        print(f'\n다음부터는 질문 없이 이 명령으로 실행할 수 있습니다:\n  {scan_command_line(args)}\n')
    try:
        load_environment()
        url, auth = cloud_config(args.env)
        import urllib3
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        print('[SSL] 인증서 검증을 생략합니다 (Cloud/DC 공통).', file=sys.stderr)
        client = CloudClient(url, auth, verify=False)
        try:
            return run_scan(args, client)
        finally:
            client.close()
    except KeyboardInterrupt:
        print('\n검사를 중단했습니다. 지금까지의 report.csv 는 결과 폴더에 남아 있습니다.', file=sys.stderr)
        return 130
    except (ValueError, RuntimeError, OSError) as error:
        print(f'검사 중단: {error}', file=sys.stderr)
        return 1
    except Exception as error:
        print(f'검사 중단: {type(error).__name__}', file=sys.stderr)
        error_path = Path(args.output_dir) / ('error_' + uuid.uuid4().hex + '.json')
        try:
            save_json(error_path, {'type': type(error).__name__, 'message': str(error), 'traceback': traceback.format_exc()})
            print(f'상세 오류 로그: {error_path.resolve()}', file=sys.stderr)
        except OSError:
            pass
        return 1


if __name__ == '__main__':
    sys.exit(main())
