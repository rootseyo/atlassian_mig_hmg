"""scan_wiki_loss: DC 원문과 Cloud ADF 를 비교해 표/서식이 깨진 이슈를 찾는다. 네트워크 호출 없음."""
import contextlib
import csv
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import scan_wiki_loss as scan
from convert_adf import CloudClient
from migration_content import source_to_adf
from test_convert_adf_dc import FakeSource, issue

WIKI_TABLE = '||헤더1||헤더2||\n|a|b|\n|c|d|'


def doc(*blocks):
    return {'type': 'doc', 'version': 1, 'content': list(blocks)}


def para(text):
    return {'type': 'paragraph', 'content': [{'type': 'text', 'text': text}]}


def table():
    cell = {'type': 'tableCell', 'content': [para('x')]}
    return {'type': 'table', 'content': [{'type': 'tableRow', 'content': [cell, cell]}]}


class CountTablesTests(unittest.TestCase):
    def test_wiki_blocks_html_tables_and_code_exclusion(self):
        self.assertEqual(scan.count_dc_tables(WIKI_TABLE), 1)
        self.assertEqual(scan.count_dc_tables('|a|b|\n\n|c|d|\n\n|e|f|'), 3)          # 빈 줄로 떨어지면 별개 표
        self.assertEqual(scan.count_dc_tables('글\n<table><tr><td>x</td></tr></table>'), 1)
        self.assertEqual(scan.count_dc_tables('{code}\n|a|b|\n{code}\n본문'), 0)       # 코드 블록 안은 표가 아님
        self.assertEqual(scan.count_dc_tables('평문 a | b'), 0)
        self.assertEqual(scan.count_dc_tables(None), 0)


class AnalyzeFieldTests(unittest.TestCase):
    def categories(self, raw, value):
        outcome = scan.analyze_field(raw, value)
        return None if outcome is None else outcome['categories']

    def test_dc_empty_is_not_compared(self):
        self.assertIsNone(scan.analyze_field('  ', None))
        self.assertIsNone(scan.analyze_field(None, doc(para('x'))))

    def test_table_missing_fewer_empty(self):
        self.assertEqual(self.categories(WIKI_TABLE, doc(para('표가 사라짐'))), ['TABLE_MISSING'])
        self.assertEqual(self.categories('|a|b|\n\n|c|d|', doc(table())), ['TABLE_FEWER'])
        self.assertEqual(self.categories(WIKI_TABLE, None), ['EMPTY_IN_CLOUD'])
        self.assertEqual(self.categories(WIKI_TABLE, doc(para('  '))), ['EMPTY_IN_CLOUD'])
        self.assertEqual(self.categories(WIKI_TABLE, doc(table())), [])
        self.assertEqual(self.categories('그냥 글', doc(para('그냥 글'))), [])

    def test_wiki_leftover_text_is_flagged_but_code_blocks_are_not(self):
        outcome = scan.analyze_field(WIKI_TABLE, doc(para('||헤더1||헤더2||'), para('|a|b|')))
        self.assertEqual(outcome['categories'], ['TABLE_MISSING', 'WIKI_LEFTOVER'])
        self.assertEqual(outcome['leftover'], ['table_row'])
        self.assertEqual(self.categories('x', doc(para('h2. 제목'), para('{panel}내용{panel}'), para('!a.png!'))), ['WIKI_LEFTOVER'])
        code = {'type': 'codeBlock', 'content': [{'type': 'text', 'text': '|a|b|\n{code}'}]}
        self.assertEqual(self.categories('x', doc(code)), [])

    def test_hard_break_lines_are_checked_separately(self):
        broken = {'type': 'paragraph', 'content': [{'type': 'text', 'text': '앞 글'}, {'type': 'hardBreak'},
                                                   {'type': 'text', 'text': '|a|b|'}]}
        self.assertEqual(self.categories('x', doc(broken)), ['WIKI_LEFTOVER'])

    def test_our_own_conversion_scans_clean(self):
        """convert_adf_dc 로 변환한 결과는 이 검사기를 통과해야 한다 (재변환 후 재검사 흐름)."""
        raw = 'h2. 제목\n\n' + WIKI_TABLE + '\n\n{code}\n|x|y|\n{code}\n\n끝 \\\\ 줄바꿈'
        converted = source_to_adf(raw, lambda *a, **k: {}, [])
        self.assertEqual(scan.analyze_field(raw, converted)['categories'], [])


class ScanRunTests(unittest.TestCase):
    def make(self, cloud_issues, directory):
        args = scan.normalize_args(scan.build_parser().parse_args(['--project', 'ABC', '--output-dir', directory]),
                                   scan.build_parser())
        client = Mock(spec=CloudClient)
        client.base_url = 'https://cloud.example'
        client.search_fields.side_effect = lambda keys, fields, expand=False: {
            k: v for k, v in cloud_issues.items() if k in keys}
        missing = RuntimeError('HTTP 404')
        missing.status_code = 404
        client.read_fields.side_effect = missing
        names = {'description': 'Description', 'environment': 'Environment'}
        return scan.Scan(args, client, scan.DcReader(FakeSource([])), {}, names, Path(directory)), client

    def test_flags_only_broken_issues_and_writes_reports(self):
        dc = [issue('ABC-1', description=WIKI_TABLE), issue('ABC-2', description=WIKI_TABLE),
              issue('ABC-3', description='평문'), issue('ABC-4', description=WIKI_TABLE), issue('ABC-5')]
        cloud = {
            'ABC-1': {'description': doc(table()), 'environment': None},                       # 정상
            'ABC-2': {'description': doc(para('||헤더1||헤더2||'), para('|a|b|')), 'environment': None},  # 표 깨짐
            'ABC-3': {'description': doc(para('평문')), 'environment': None},                   # 정상
            'ABC-5': {'description': None, 'environment': None},                               # DC 도 비어 있음
        }                                                                                       # ABC-4: Cloud 에 없음
        with tempfile.TemporaryDirectory() as directory:
            run, _ = self.make(cloud, directory)
            try:
                run.check_issues(dc)
                self.assertEqual(run.finish(), 1)
            finally:
                run.close()
            self.assertEqual(sorted(run.flagged), ['ABC-2', 'ABC-4'])
            self.assertEqual(run.flagged['ABC-2'], {'TABLE_MISSING', 'WIKI_LEFTOVER'})
            self.assertEqual(run.flagged['ABC-4'], {'NOT_IN_CLOUD'})
            self.assertEqual((run.checked_issues, run.checked_fields), (5, 3))
            self.assertEqual((Path(directory) / 'flagged_issues.txt').read_text(encoding='utf-8'), 'ABC-2\nABC-4\n')
            with (Path(directory) / 'report.csv').open(encoding='utf-8-sig', newline='') as f:
                rows = list(csv.DictReader(f))
            self.assertEqual([(r['issue_key'], r['categories']) for r in rows],
                             [('ABC-2', 'TABLE_MISSING+WIKI_LEFTOVER'), ('ABC-4', 'NOT_IN_CLOUD')])
            self.assertEqual(rows[0]['cloud_url'], 'https://cloud.example/browse/ABC-2')

    def test_bulk_failure_falls_back_to_per_issue_reads(self):
        with tempfile.TemporaryDirectory() as directory:
            run, client = self.make({}, directory)
            client.search_fields.side_effect = RuntimeError('search down')
            client.read_fields.side_effect = lambda key, fields, expand=False: {'description': doc(para('평문')), 'environment': None}
            try:
                run.check_issues([issue('ABC-1', description='평문')])
            finally:
                run.close()
            self.assertEqual(run.flagged, {})
            self.assertEqual(run.checked_fields, 1)

    def test_scan_is_read_only(self):
        parser = scan.build_parser()
        with self.assertRaises(SystemExit):
            scan.normalize_args(parser.parse_args(['--project', 'ABC', '--real-run']), parser)


def http_error(status, message='HTTP 400 | An issue with key does not exist'):
    error = RuntimeError(message)
    error.status_code = status
    return error


class BulkSearchTests(unittest.TestCase):
    """Cloud 에 없는 키 하나가 있어도 페이지 전체의 대량 조회가 실패하지 않아야 한다."""

    def client(self, missing, calls):
        client = Mock(spec=CloudClient)

        def search(keys, fields, expand=False):
            calls.append(list(keys))
            if any(key in missing for key in keys):
                raise http_error(400)
            return {key: {'description': doc(para(key))} for key in keys}
        client.search_fields.side_effect = search
        return client

    def test_missing_key_is_isolated_and_the_rest_is_read_in_bulk(self):
        from convert_adf_dc import bulk_search
        keys = [f'ABC-{n}' for n in range(1, 51)]
        calls = []
        outcome = bulk_search(self.client({'ABC-17'}, calls), keys, ['description'])
        self.assertEqual(sorted(outcome['found']), sorted(set(keys) - {'ABC-17'}))
        self.assertEqual(outcome['unresolved'], ['ABC-17'])
        self.assertFalse(outcome['systematic'])
        self.assertLess(len(calls), 20)                                   # 키 50개를 하나씩 읽지 않는다

    def test_search_that_always_fails_is_reported_as_systematic_and_stops_early(self):
        from convert_adf_dc import bulk_search
        keys = [f'ABC-{n}' for n in range(1, 51)]
        calls = []
        outcome = bulk_search(self.client(set(keys), calls), keys, ['description'])
        self.assertTrue(outcome['systematic'])
        self.assertEqual(sorted(outcome['unresolved']), sorted(keys))
        self.assertLess(len(calls), 20)

    def test_non_400_failure_marks_the_whole_part_unresolved_without_splitting(self):
        from convert_adf_dc import bulk_search
        client = Mock(spec=CloudClient)
        client.search_fields.side_effect = http_error(503, 'HTTP 503')
        outcome = bulk_search(client, ['A-1', 'A-2', 'A-3'], ['description'])
        self.assertEqual(outcome['unresolved'], ['A-1', 'A-2', 'A-3'])
        self.assertEqual(client.search_fields.call_count, 1)

    def scan(self, directory, client):
        parser = scan.build_parser()
        args = scan.normalize_args(parser.parse_args(['--project', 'ABC', '--output-dir', directory]), parser)
        client.base_url = 'https://cloud.example'
        return scan.Scan(args, client, scan.DcReader(FakeSource([])), {}, {'description': 'Description'}, Path(directory))

    def test_scan_reads_everything_else_in_bulk_and_prints_the_reason_only_once(self):
        calls, missing_get = [], http_error(404, 'HTTP 404')
        with tempfile.TemporaryDirectory() as directory:
            client = self.client({'ABC-3', 'ABC-9'}, calls)
            client.read_fields.side_effect = missing_get
            run = self.scan(directory, client)
            output = io.StringIO()
            try:
                with contextlib.redirect_stdout(output):
                    first = run.read_cloud(['ABC-1', 'ABC-2', 'ABC-3', 'ABC-4'])
                    second = run.read_cloud(['ABC-8', 'ABC-9'])
            finally:
                run.close()
        self.assertIsNone(first['ABC-3'])
        self.assertIsNone(second['ABC-9'])
        self.assertEqual(sorted(k for k, v in first.items() if v), ['ABC-1', 'ABC-2', 'ABC-4'])
        self.assertEqual([c.args[0] for c in client.read_fields.call_args_list], ['ABC-3', 'ABC-9'])  # 없는 이슈만 GET
        self.assertEqual(output.getvalue().count('[BULK-READ]'), 1)                                 # 사유는 한 번만 출력
        self.assertEqual(run.bulk_split, 2)
        self.assertFalse(run.bulk_off)

    def test_bulk_is_turned_off_only_after_two_consecutive_systematic_pages(self):
        keys = [f'ABC-{n}' for n in range(1, 21)]
        with tempfile.TemporaryDirectory() as directory:
            client = self.client(set(keys), [])
            client.read_fields.side_effect = lambda key, fields, expand=False: {'description': doc(para(key))}
            run = self.scan(directory, client)
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    run.read_cloud(keys)
                    self.assertFalse(run.bulk_off)
                    run.read_cloud(keys)
                    self.assertTrue(run.bulk_off)
                    calls_before = client.search_fields.call_count
                    run.read_cloud(keys)                                       # 꺼진 뒤에는 검색을 시도하지 않는다
                    self.assertEqual(client.search_fields.call_count, calls_before)
            finally:
                run.close()


class SqliteDcDb:
    """DC DB 대역. 실제 DcScreens SQL(MySQL %s 자리표시자)을 SQLite 로 그대로 실행해 규칙을 검증한다.

    프로젝트 ABC(id 1) → 이슈 유형 화면 스킴 7 → 화면 스킴 11(기본 화면 1, Create 화면 2) / 12(기본 화면 3, Edit 화면 4)
    화면 n 에는 customfield_n 이 배치되어 있고, customfield_9 는 어느 화면에도 없다.
    """

    def __init__(self):
        import sqlite3
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.queries = []
        for ddl in ('CREATE TABLE project (id INTEGER, pkey TEXT)',
                    'CREATE TABLE nodeassociation (source_node_id INT, source_node_entity TEXT, sink_node_id INT, '
                    'sink_node_entity TEXT, association_type TEXT)',
                    'CREATE TABLE issuetypescreenschemeentity (id INT, scheme INT, issuetype TEXT, fieldscreenscheme INT)',
                    'CREATE TABLE fieldscreenschemeitem (id INT, operation INT, fieldscreen INT, fieldscreenscheme INT)',
                    'CREATE TABLE fieldscreentab (id INT, fieldscreen INT)',
                    'CREATE TABLE fieldscreenlayoutitem (id INT, fieldscreentab INT, fieldidentifier TEXT)'):
            self.db.execute(ddl)
        self.db.execute("INSERT INTO project VALUES (1, 'ABC'), (2, 'NOSCHEME')")
        self.db.execute("INSERT INTO nodeassociation VALUES (1, 'Project', 7, 'IssueTypeScreenScheme', 'ProjectScheme')")
        self.db.execute("INSERT INTO issuetypescreenschemeentity VALUES (1, 7, NULL, 11), (2, 7, '5', 12)")
        self.db.execute("INSERT INTO fieldscreenschemeitem VALUES (1, NULL, 1, 11), (2, 0, 2, 11), (3, NULL, 3, 12), (4, 1, 4, 12)")
        for screen in (1, 2, 3, 4):
            self.db.execute('INSERT INTO fieldscreentab VALUES (?, ?)', (screen, screen))
            self.db.execute('INSERT INTO fieldscreenlayoutitem VALUES (?, ?, ?)', (screen, screen, f'customfield_{screen}'))
        self.db.execute("INSERT INTO fieldscreenlayoutitem VALUES (90, 1, 'summary')")      # 시스템 필드는 제외돼야 함

    def connect(self):
        return self

    def close(self):
        pass

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=()):
        self.queries.append((sql, params))
        self.rows = [dict(row) for row in self.db.execute(sql.replace('%%', '%').replace('%s', '?'), params).fetchall()]

    def fetchall(self):
        return self.rows


class ScreenFieldTests(unittest.TestCase):
    def screens(self):
        fake = SqliteDcDb()
        return scan.DcScreens(connect=fake.connect), fake

    def test_screen_kinds_follow_jira_default_screen_fallback(self):
        screens, _ = self.screens()
        self.assertEqual(screens.field_ids('ABC', 'project'), {'customfield_1', 'customfield_2', 'customfield_3', 'customfield_4'})
        self.assertEqual(screens.field_ids('ABC', 'create'), {'customfield_2', 'customfield_3'})   # 12번 스킴은 Create 없음 → 기본 화면
        self.assertEqual(screens.field_ids('ABC', 'edit'), {'customfield_1', 'customfield_4'})    # 11번 스킴은 Edit 없음 → 기본 화면
        self.assertEqual(screens.field_ids('ABC', 'view'), {'customfield_1', 'customfield_3'})

    def test_project_without_screen_scheme_is_an_error_and_results_are_cached(self):
        screens, fake = self.screens()
        with self.assertRaises(LookupError):
            screens.field_ids('NOSCHEME', 'project')
        with self.assertRaises(LookupError):
            screens.field_ids('MISSING', 'project')
        screens.field_ids('ABC', 'project')
        calls = len(fake.queries)
        screens.field_ids('ABC', 'project')
        self.assertEqual(len(fake.queries), calls)

    def test_only_select_statements_are_issued(self):
        screens, fake = self.screens()
        screens.field_ids('ABC', 'create')
        self.assertTrue(all(sql.lstrip().upper().startswith('SELECT') for sql, _ in fake.queries))

    def scan_with(self, directory, screen_fields, screens, names=None):
        parser = scan.build_parser()
        args = scan.normalize_args(parser.parse_args(['--project', 'ABC', '--screen-fields', screen_fields,
                                                      '--output-dir', directory]), parser)
        client = Mock(spec=CloudClient)
        client.base_url = 'https://cloud.example'
        value = doc(para('평문'))
        client.search_fields.side_effect = lambda keys, fields, expand=False: {
            k: {'description': value, 'customfield_101': value, 'customfield_109': value} for k in keys}
        names = names or {'description': 'Description', 'customfield_1': 'On screen', 'customfield_9': 'Not on screen'}
        # DC 필드 ID → Cloud 필드 ID 매핑 (DC 쪽 화면 배치로 판단해야 하므로 ID 가 서로 다르다)
        mapping = {'customfield_1': 'customfield_101', 'customfield_9': 'customfield_109'}
        return scan.Scan(args, client, scan.DcReader(FakeSource([])), mapping, names, Path(directory), screens=screens)

    def test_only_fields_on_the_dc_projects_screens_are_checked_and_system_fields_always(self):
        screens, _ = self.screens()
        with tempfile.TemporaryDirectory() as directory:
            run = self.scan_with(directory, 'project', screens)
            output = io.StringIO()
            try:
                with contextlib.redirect_stdout(output):
                    run.check_issues([issue('ABC-1', description='가', customfield_1='나', customfield_9='다')])
            finally:
                run.close()
        self.assertEqual(run.checked_fields, 2)                  # description + DC 화면에 있는 customfield_1
        self.assertEqual(run.screen_skipped, 1)                  # customfield_9 는 DC 화면에 없음
        self.assertIn('제외 1개 (제외: Not on screen)', output.getvalue())

    def test_default_scope_checks_every_field_without_touching_the_db(self):
        screens, fake = self.screens()
        with tempfile.TemporaryDirectory() as directory:
            run = self.scan_with(directory, 'all', screens)
            try:
                run.check_issues([issue('ABC-1', description='가', customfield_1='나', customfield_9='다')])
            finally:
                run.close()
        self.assertEqual(run.checked_fields, 3)
        self.assertEqual(fake.queries, [])

    def test_db_failure_falls_back_to_checking_all_fields_once_per_project(self):
        def broken():
            raise RuntimeError('env 에 JIRA_DB_HOST 가 없습니다')
        with tempfile.TemporaryDirectory() as directory:
            run = self.scan_with(directory, 'project', scan.DcScreens(connect=broken))
            output = io.StringIO()
            try:
                with contextlib.redirect_stdout(output):
                    run.check_issues([issue('ABC-1', description='가', customfield_1='나', customfield_9='다'),
                                      issue('ABC-2', description='가', customfield_1='나', customfield_9='다')])
            finally:
                run.close()
        self.assertEqual(run.checked_fields, 6)                  # 필터 없이 전부 검사
        self.assertEqual(output.getvalue().count('DC 화면 정보를 읽지 못해'), 1)

    def test_option_choices_command_line_and_interactive_question(self):
        parser = scan.build_parser()
        args = scan.normalize_args(parser.parse_args(['--project', 'ABC', '--screen-fields', 'create']), parser)
        self.assertEqual(scan.scan_command_line(args),
                         'python3 scan_wiki_loss.py --env SANDBOX --source-env OPS --project ABC --screen-fields create')
        with self.assertRaises(SystemExit):
            parser.parse_args(['--project', 'ABC', '--screen-fields', 'bogus'])
        with patch('builtins.input', side_effect=['1', '1', '2', 'abc', '4']):
            self.assertEqual(scan.normalize_args(scan.interactive_args(parser), parser).screen_fields, 'edit')


class ReportTests(unittest.TestCase):
    """리포트(report.html)와 이관 명령(commands_*.sh) — 사람이 보고 convert_adf_dc.py 로 수동 이관하는 흐름."""

    def run_scan(self, directory, field_map=None):
        argv = ['--project', 'ABC', '--env', 'OPS', '--output-dir', directory]
        if field_map:
            argv += ['--field-map', field_map]
        parser = scan.build_parser()
        args = scan.normalize_args(parser.parse_args(argv), parser)
        client = Mock(spec=CloudClient)
        client.base_url = 'https://cloud.example'
        cloud = {'ABC-1': {'description': doc(table()), 'environment': None, 'customfield_9': None},
                 'ABC-2': {'description': doc(para('||h||')), 'environment': doc(para('h2. 제목')), 'customfield_9': None}}
        client.search_fields.side_effect = lambda keys, fields, expand=False: {k: v for k, v in cloud.items() if k in keys}
        missing = RuntimeError('HTTP 404')
        missing.status_code = 404
        client.read_fields.side_effect = missing
        names = {'description': 'Description', 'environment': 'Environment <script>x</script>'}
        run = scan.Scan(args, client, scan.DcReader(FakeSource([])), {}, names, Path(directory))
        try:
            run.check_issues([issue('ABC-1', description=WIKI_TABLE), issue('ABC-2', description=WIKI_TABLE, environment='x'),
                              issue('ABC-9', description='있음')])
            run.finish()
        finally:
            run.close()
        return args

    def test_build_command_targets_only_flagged_fields_and_quotes_arguments(self):
        parser = scan.build_parser()
        args = scan.normalize_args(parser.parse_args(['--issue', 'ABC-2', '--env', 'OPS', '--source-env', 'STG',
                                                      '--field-map', '/tmp/my map.html', '--allow-same-field-ids']), parser)
        self.assertEqual(scan.build_command(args, 'ABC-2', ['description', 'customfield_9'], real=False),
                         "python3 convert_adf_dc.py --env OPS --source-env STG --issue ABC-2 --field description "
                         "--field customfield_9 --field-map '/tmp/my map.html' --allow-same-field-ids")
        self.assertTrue(scan.build_command(args, 'ABC-2', ['description'], real=True).endswith('--real-run'))

    def test_report_commands_and_missing_section(self):
        with tempfile.TemporaryDirectory() as directory:
            self.run_scan(directory)
            out = Path(directory)
            report = (out / 'report.html').read_text(encoding='utf-8')
            preview = (out / 'commands_preview.sh').read_text(encoding='utf-8')
            real = (out / 'commands_real.sh').read_text(encoding='utf-8')
        self.assertIn('ABC-2', report)
        self.assertNotIn('data-key="ABC-1"', report)                       # 정상 이슈는 리포트에 없음
        self.assertIn('https://cloud.example/browse/ABC-2', report)
        self.assertIn('https://dc.example/browse/ABC-2', report)
        self.assertIn('Environment &lt;script&gt;x&lt;/script&gt;', report)   # 필드명 HTML 이스케이프
        self.assertNotIn('<script>x</script>', report)
        self.assertIn('Cloud에서 조회되지 않는 이슈 (1건)', report)           # ABC-9 는 Cloud 에 없음
        command = 'python3 convert_adf_dc.py --env OPS --source-env OPS --issue ABC-2 --field description --field environment'
        self.assertIn(command + '\n', preview)
        self.assertNotIn('--real-run', preview)
        self.assertIn(command + ' --real-run\n', real)
        self.assertNotIn('ABC-9', preview + real)                          # Cloud 에 없는 이슈는 명령을 만들지 않음
        self.assertNotIn('ABC-1', preview + real)

    def test_report_with_no_problems_still_renders(self):
        html_text = scan.render_report([], [], {'scope': 'ABC', 'cloud': 'c', 'dc': 'd', 'env': 'OPS', 'source_env': 'OPS',
                                                'generated': 'now', 'checked_issues': 3, 'checked_fields': 4, 'elapsed': '1초',
                                                'counts': {category: 0 for category in scan.CATEGORIES}})
        self.assertIn('문제가 발견된 이슈가 없습니다', html_text)
        self.assertNotIn('@@', html_text)


class InteractiveTests(unittest.TestCase):
    """인자 없이 실행하면 질문으로 안내하고, 다음에 쓸 한 줄 명령을 알려 준다."""

    def answers(self, *values):
        parser = scan.build_parser()
        with patch('builtins.input', side_effect=list(values)):
            return scan.normalize_args(scan.interactive_args(parser), parser)

    def test_project_scope_questions_and_equivalent_command(self):
        args = self.answers('2', '1', '2', 'tmobis, abc', '1')
        self.assertEqual((args.env, args.source_env, args.project, args.issue), ('OPS', 'OPS', 'TMOBIS,ABC', None))
        self.assertEqual(scan.command_line(args, 'scan_wiki_loss.py', threads=False),
                         'python3 scan_wiki_loss.py --env OPS --source-env OPS --project TMOBIS,ABC')

    def test_single_issue_scope_and_defaults(self):
        args = self.answers('', '', '1', 'bad key', 'tmobis-314', '')
        self.assertEqual((args.env, args.source_env, args.issue), ('SANDBOX', 'OPS', 'TMOBIS-314'))
        self.assertFalse(args.real_run)

    def test_no_args_without_a_terminal_is_a_usage_error_not_a_prompt(self):
        with patch('sys.argv', ['scan_wiki_loss.py']), patch('sys.stdin.isatty', return_value=False), \
             patch('builtins.input') as prompt, self.assertRaises(SystemExit):
            scan.main()
        prompt.assert_not_called()


if __name__ == '__main__':
    unittest.main()
