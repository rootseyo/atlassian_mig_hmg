"""convert_adf_dc: DC REST 조회(단건/프로젝트 페이지네이션) → 기존 ADF 변환 파이프라인. 네트워크 호출 없음."""
import itertools
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import convert_adf_dc as dc
from convert_adf import CloudClient


def issue(key, **fields):
    return {'key': key, 'fields': {'project': {'key': key.split('-')[0], 'name': 'P'}, 'status': {'name': 'Open'},
                                   'created': '2024-01-02T03:04:05.000+0900', **fields}}


class FakeResponse:
    def __init__(self, data):
        self.data = data

    def json(self):
        return self.data

    def close(self):
        pass


class FakeSource:
    """SourceClient 대역: URL 로 DC REST 응답을 돌려준다."""

    def __init__(self, issues, fields=None):
        self.issues, self.field_list, self.urls = issues, fields or [], []

    def selected(self):
        return {'url': 'https://dc.example'}

    def get(self, url, **kwargs):
        self.urls.append(url)
        from urllib.parse import parse_qs, urlsplit
        parts = urlsplit(url)
        query = parse_qs(parts.query)
        if parts.path == '/rest/api/2/field':
            return FakeResponse(self.field_list)
        if parts.path == '/rest/api/2/search':
            start, size = int(query['startAt'][0]), int(query['maxResults'][0])
            return FakeResponse({'issues': self.issues[start:start + size], 'total': len(self.issues)})
        key = parts.path.rsplit('/', 1)[-1]
        found = [i for i in self.issues if i['key'] == key]
        if not found:
            raise FileNotFoundError('404')
        return FakeResponse(found[0])


DC_FIELDS = [
    {'id': 'description', 'name': 'Description', 'custom': False},
    {'id': 'customfield_10', 'name': 'Notice', 'custom': True,
     'schema': {'custom': 'com.atlassian.jira.plugin.system.customfieldtypes:textarea'}},
    {'id': 'customfield_11', 'name': 'Rich', 'custom': True, 'schema': {'custom': 'x:jeditor-field'}},
    {'id': 'customfield_12', 'name': 'Single line', 'custom': True,
     'schema': {'custom': 'com.atlassian.jira.plugin.system.customfieldtypes:textfield'}},
]


class FakeCloud:
    def __init__(self):
        self.state, self.puts = {}, []

    def install(self, client):
        client.base_url = 'https://cloud.example'
        client.verify = True
        client.field_names, client.field_schemas = {}, {}
        client.has_field_metadata.return_value = False
        client.read_fields.side_effect = lambda key, fields, expand=True: {f: self.state.get(f) for f in fields} | {'attachment': []}
        client.write_fields_returning.side_effect = self.write
        client.write_fields.side_effect = lambda key, fields: self.write(key, fields)[0]
        client.search_fields.side_effect = RuntimeError('no bulk in this test')
        return client

    def write(self, key, fields):
        self.puts.append((key, sorted(fields)))
        self.state.update(fields)
        return 200, dict(fields)


def make_args(*argv):
    parser = dc.build_parser()
    return dc.normalize_args(parser.parse_args(list(argv)), parser)


class ArgsTests(unittest.TestCase):
    def test_default_is_dry_run_and_scope_is_required(self):
        args = make_args('--issue', 'abc-1')
        self.assertEqual((args.issue, args.real_run, args.dry_run, args.workers), ('ABC-1', False, True, 1))
        with self.assertRaises(SystemExit):
            make_args()
        with self.assertRaises(SystemExit):
            make_args('--issue', 'ABC-1', '--project', 'ABC')

    def test_project_and_target_issue_rules(self):
        self.assertEqual(make_args('--project', 'abc, def,abc').project, 'ABC,DEF')
        with self.assertRaises(SystemExit):
            make_args('--project', 'ABC', '--target-issue', 'CFMT-3')
        with self.assertRaises(SystemExit):
            make_args('--project', 'bad key')
        with self.assertRaises(SystemExit):
            make_args('--issue', 'ABC-1', '--field', 'comment')


class InteractiveTests(unittest.TestCase):
    def test_wizard_asks_everything_and_prints_the_equivalent_command(self):
        parser = dc.build_parser()
        answers = ['2', '1', '2', 'tmobis', '8', '', '2']  # OPS, DC OPS, 프로젝트, 키, 스레드 8, 프로세스 자동, 실제 반영
        with patch('builtins.input', side_effect=answers):
            args = dc.normalize_args(dc.interactive_args(parser), parser)
        self.assertEqual((args.env, args.project, args.workers, args.real_run), ('OPS', 'TMOBIS', 8, True))
        self.assertEqual(dc.command_line(args),
                         'python3 convert_adf_dc.py --env OPS --source-env OPS --project TMOBIS --threads 8 --real-run')

    def test_single_issue_command_keeps_target_issue(self):
        parser = dc.build_parser()
        with patch('builtins.input', side_effect=['1', '1', '1', 'abc-1', 'cfmt-3', '1']):
            args = dc.normalize_args(dc.interactive_args(parser), parser)
        self.assertEqual(dc.command_line(args),
                         'python3 convert_adf_dc.py --env SANDBOX --source-env OPS --issue ABC-1 --target-issue CFMT-3')


class ProgressTests(unittest.TestCase):
    def test_threads_alias_sets_worker_count_for_projects_only(self):
        self.assertEqual(make_args('--project', 'ABC', '--threads', '12').workers, 12)
        self.assertEqual(make_args('--project', 'ABC', '-w', '3').workers, 3)
        self.assertEqual(make_args('--issue', 'ABC-1', '--threads', '12').workers, 1)
        with self.assertRaises(SystemExit):
            make_args('--project', 'ABC', '--threads', '33')

    def test_footer_shows_progress_speed_and_threads(self):
        with tempfile.TemporaryDirectory() as directory:
            args = make_args('--project', 'ABC', '--threads', '6', '--output-dir', directory)
            run = dc.Run(args, Mock(spec=CloudClient), Mock(), dc.DcReader(FakeSource([])), {}, {}, Path(directory))
            try:
                run.start_project('ABC', 1, 2, 200)
                with run.lock:
                    run.done = 50
                with patch.object(dc, 'progress_status') as status:
                    run.footer(force=True)
            finally:
                run.close()
            text = status.call_args[0][0]
            self.assertIn('프로젝트 ABC (1/2)', text)
            self.assertIn('25.0% (50/200 이슈)', text)
            self.assertIn('스레드 6개', text)


class DcReaderTests(unittest.TestCase):
    def test_project_pagination_walks_every_page(self):
        issues = [issue(f'ABC-{n}', description='x') for n in range(1, 8)]
        source = FakeSource(issues)
        pages = list(dc.DcReader(source).iter_project_pages('ABC', ['description'], 3))
        self.assertEqual([len(p[0]) for p in pages], [3, 3, 1])
        self.assertEqual([p[1] for p in pages], [0, 3, 6])
        self.assertIn('project+%3D+%22ABC%22+ORDER+BY+key+ASC', source.urls[0])

    def test_empty_project_yields_nothing_and_missing_issue_is_a_clear_error(self):
        reader = dc.DcReader(FakeSource([]))
        self.assertEqual(list(reader.iter_project_pages('ABC', ['description'], 50)), [])
        with self.assertRaisesRegex(ValueError, 'ABC-9'):
            reader.get_issue('ABC-9', ['description'])

    def test_rich_text_fields_only_textarea_and_jeditor(self):
        found = dc.DcReader(FakeSource([], DC_FIELDS)).rich_text_fields()
        self.assertEqual(found, {'customfield_10': 'Notice', 'customfield_11': 'Rich'})


class FieldSelectionTests(unittest.TestCase):
    def reader(self):
        return dc.DcReader(FakeSource([], DC_FIELDS))

    def test_unmapped_custom_fields_are_excluded_with_a_note(self):
        names, notes = dc.select_fields(make_args('--issue', 'A-1'), self.reader(), {'customfield_10': 'customfield_99'})
        self.assertEqual(list(names), ['description', 'environment', 'customfield_10'])
        self.assertIn('customfield_11(Rich)', notes[0])

    def test_allow_same_ids_includes_all_rich_text_fields(self):
        names, _ = dc.select_fields(make_args('--issue', 'A-1', '--allow-same-field-ids'), self.reader(), {})
        self.assertIn('customfield_11', names)
        self.assertNotIn('customfield_12', names)

    def test_explicit_unmapped_field_is_rejected_before_any_request(self):
        with self.assertRaisesRegex(ValueError, 'customfield_10'):
            dc.select_fields(make_args('--issue', 'A-1', '--field', 'customfield_10'), self.reader(), {})


class RowTests(unittest.TestCase):
    def test_empty_and_non_string_values_make_no_rows(self):
        names = {'description': 'Description', 'environment': 'Environment', 'customfield_10': 'Notice'}
        rows = dc.issue_rows(issue('A-1', description='plain *wiki*', environment='  ', customfield_10={'x': 1}),
                             names, itertools.count(1), 'src')
        self.assertEqual([r['field_id'] for r in rows], ['description'])
        self.assertEqual((rows[0]['issue_key'], rows[0]['project_key'], rows[0]['offset']), ('A-1', 'A', 1))


class LiteralTagTests(unittest.TestCase):
    """위키 평문의 `<VAR>` 같은 글자가 HTML 태그로 오인돼 사라지지 않아야 한다 (TMOBIS-314 사례)."""

    @staticmethod
    def texts(content):
        from migration_content import source_to_adf

        def text(node):
            if node.get('type') == 'text':
                return node['text']
            return ''.join(text(child) for child in node.get('content', []))
        document = source_to_adf(dc.protect_literal_tags(content), lambda *a, **k: {}, [])
        return [text(block) for block in document['content']]

    def test_unclosed_pseudo_tags_survive_as_text(self):
        self.assertEqual(self.texts('*1. 문제점*\n\nMIF_<VAR> 의 삭제, RSPA <-> BDC'),
                         ['1. 문제점', 'MIF_<VAR> 의 삭제, RSPA <-> BDC'])
        self.assertEqual(self.texts('값은 <name> 과 </foo>, a<b 이고 c>d'), ['값은 <name> 과 </foo>, a<b 이고 c>d'])

    def test_code_blocks_are_left_to_the_converter(self):
        self.assertEqual(self.texts('{code}\nx = <VAR> + <name>\n{code}'), ['x = <VAR> + <name>'])

    def test_real_html_is_still_html(self):
        self.assertEqual(self.texts('<p>hello <b>bold</b></p>'), ['hello bold'])
        self.assertEqual(self.texts('<p>one<p>two<ul><li>a<li>b</ul>'), ['one', 'two', 'ab'])
        self.assertEqual(dc.protect_literal_tags('<b>x</b> <br> <TABLE><tr><td>1</TABLE>'),
                         '<b>x</b> <br> <TABLE><tr><td>1</TABLE>')

    def test_rows_carry_the_protected_content(self):
        rows = dc.issue_rows(issue('A-1', description='MIF_<VAR> end'), {'description': 'Description'},
                             itertools.count(1), 'src')
        self.assertEqual(rows[0]['content'], 'MIF_&lt;VAR> end')


class EndToEndTests(unittest.TestCase):
    def run_pages(self, *argv, issues=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = make_args(*argv, '--output-dir', str(root), '--quiet')
            fake = FakeCloud()
            client = fake.install(Mock(spec=CloudClient))
            names = {'description': 'Description', 'environment': 'Environment'}
            run = dc.Run(args, client, Mock(), dc.DcReader(FakeSource([])), {}, names, root)
            try:
                with dc.ThreadPoolExecutor(max_workers=2) as executor:
                    run.process_page(issues, executor)
            finally:
                run.close()
            lines = [json.loads(l) for l in (root / 'results.jsonl').read_text(encoding='utf-8').splitlines()]
            return fake, run, lines

    def test_plain_text_issue_without_html_is_converted_and_saved(self):
        issues = [issue('A-1', description='h2. Title\n\n* one\n* two', environment='Linux'),
                  issue('A-2')]
        fake, run, lines = self.run_pages('--issue', 'A-1', '--real-run', issues=issues)
        self.assertEqual([r['status'] for r in lines], ['SUCCEEDED', 'SUCCEEDED'])
        self.assertEqual(fake.puts, [('A-1', ['description', 'environment'])])    # 한 이슈 = PUT 1회
        self.assertEqual(fake.state['description']['type'], 'doc')
        self.assertEqual((run.scanned, run.without_content), (2, 1))              # 내용 없는 이슈는 건너뜀

    def test_dry_run_never_writes(self):
        fake, run, lines = self.run_pages('--issue', 'A-1', issues=[issue('A-1', description='no html here')])
        self.assertEqual([r['status'] for r in lines], ['PREVIEW'])
        self.assertEqual(fake.puts, [])


class RunConversionTests(unittest.TestCase):
    def test_project_run_pages_through_all_issues_with_threads(self):
        issues = [issue(f'ABC-{n}', description=f'h2. Issue {n}\n\ntext {n}') for n in range(1, 8)]
        issues[3] = issue('ABC-4')                                    # 본문 없는 이슈
        source = FakeSource(issues, DC_FIELDS)
        with tempfile.TemporaryDirectory() as directory:
            args = make_args('--project', 'ABC', '--real-run', '--page-size', '3', '--threads', '3',
                             '--output-dir', directory, '--quiet')
            fake = FakeCloud()
            client = fake.install(Mock(spec=CloudClient))
            with patch('migration_attachments.source_configs', return_value={'OPS': {'url': 'https://dc.example'}}), \
                 patch('migration_attachments.SourceClient', return_value=source):
                self.assertEqual(dc.run_conversion(args, client), 0)
            summary = json.loads(next(Path(directory).glob('*/summary.json')).read_text(encoding='utf-8'))
        self.assertEqual((summary['scanned_issues'], summary['issues_without_content']), (7, 1))
        self.assertEqual(summary['counts']['SUCCEEDED'], 6)
        self.assertEqual(sorted(k for k, _ in fake.puts), [f'ABC-{n}' for n in (1, 2, 3, 5, 6, 7)])


if __name__ == '__main__':
    unittest.main()
