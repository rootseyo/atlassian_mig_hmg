"""Cloud 잔여 HTML 검사 회귀 테스트. 실제 Jira 호출 없음."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from scan_cloud_html import findings, read_projects, scan


def doc(*nodes):
    return {'type': 'doc', 'content': [{'type': 'paragraph', 'content': list(nodes)}]}


def text(value, marks=None):
    return {'type': 'text', 'text': value, 'marks': marks or []}


def response(value):
    result = Mock()
    result.json.return_value = value
    return result


class CloudHtmlTest(unittest.TestCase):
    def test_adf_and_examples(self):
        issue = {'key': 'AA-1', 'fields': {
            'description': doc(text('<ta'), text('ble><tr></tr></table>')),
            'environment': doc(text('<div>', [{'type': 'code'}])),
            'customfield_1': doc(text('Link', [{'type': 'link', 'attrs': {'href': '<p>'}}])),
            'customfield_2': {'type': 'doc', 'content': [
                {'type': 'codeBlock', 'content': [text('<b>')]}]},
            'summary': 'List<T> JEditor a < b > c',
        }}
        rows = list(findings(issue, {}))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['content'], '<table><tr></tr></table>')
        self.assertFalse(rows[0]['review'])

    def test_review(self):
        fields = {'description': doc(text('&lt;p&gt;', [{'type': 'strong'}])),
                  'summary': '&lt;br/&gt;'}
        rows = list(findings({'key': 'AA-1', 'fields': fields}, {}))
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r['review'] for r in rows))
        self.assertEqual(rows[0]['original_adf'], fields['description'])

    def test_escaped_html_decoded_once(self):
        raw = '&lt;div&gt;A &amp;amp; B&lt;/div&gt;'
        fields = {'description': doc(text(raw)), 'environment': '&#60;div&#62;본문&#60;/div&#62;',
                  'customfield_1': '<p>&lt;div&gt;</p>', 'customfield_2': '&amp;lt;b&amp;gt;'}
        rows = list(findings({'key': 'AA-1', 'fields': fields}, {}))
        self.assertEqual([r['content'] for r in rows],
                         ['<div>A &amp; B</div>', '<div>본문</div>', '<p>&lt;div&gt;</p>'])
        self.assertEqual(rows[0]['original_text'], raw)
        self.assertFalse(rows[0]['review'] or rows[1]['review'])
        self.assertNotIn('original_text', rows[2])

    def test_partial_export(self):
        client = Mock(base_url='https://example.invalid')
        client.request.side_effect = [
            response([{'id': 'customfield_42', 'name': '본문', 'schema': {'custom': 'textarea'}}]),
            response({'issues': [{'key': 'AA-1', 'fields': {'summary': '<script>alert(1)</script>'}}],
                      'nextPageToken': 'next'}),
            response({'issues': [{'key': 'AA-2', 'fields': {'customfield_42': '<p>내용</p>'}}],
                      'isLast': True}),
            RuntimeError('HTTP 403'),
            response({'issues': [], 'isLast': True}),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            projects = directory / 'projects.txt'
            projects.write_text('\ufeffaa\nAA # duplicate\nBB\nCC\n', encoding='utf-8')
            self.assertEqual(scan(client, read_projects(projects), directory, 1), 1)
            self.assertFalse((directory / 'data.jsonl').exists())
            self.assertFalse((directory / 'field-map.json').exists())
            lines = (directory / 'findings.jsonl').read_text(encoding='utf-8').splitlines()
            self.assertEqual([json.loads(line)['issue_key'] for line in lines], ['AA-1', 'AA-2'])
            report = (directory / 'report.html').read_text(encoding='utf-8')
            self.assertIn('HTTP 403', report)
            self.assertIn('&lt;script&gt;', report)
            self.assertNotIn('<script>', report)
        self.assertEqual(client.request.call_count, 5)
        self.assertTrue(all(c.args[0] == 'GET' for c in client.request.call_args_list))

    def test_inline_conversion(self):
        from functools import partial
        from unittest.mock import patch
        import convert_adf
        from scan_cloud_html import convert_issue

        issue = {'key': 'AA-1', 'fields': {
            'description': doc(text('<p>원문</p>')),
            'environment': '<div>수정 전</div>',
            'summary': '<br>',
            'customfield_42': '<p>두 번째</p>',
        }}
        meta = {'id': 'customfield_42', 'name': '본문', 'schema': {'custom': 'textarea'}}
        client = Mock(base_url='https://example.invalid', field_schemas={meta['id']: meta['schema']})
        client.request.side_effect = [
            response([meta]), response({'issues': [issue], 'isLast': True})]
        client.read_fields.return_value = dict(issue['fields'], environment='수정 후')
        args = convert_adf.build_parser().parse_args(['--real-run'])

        def batch(rows, options, cloud, source, directory, mapping, managers, bulk_fields):
            self.assertTrue(options.real_run)
            self.assertEqual([r['field_id'] for r in rows], ['description', 'customfield_42'])
            self.assertEqual(mapping['customfield_42'], 'customfield_42')
            self.assertEqual(bulk_fields['environment'], '수정 후')
            self.assertIn('원문', (directory / 'findings.jsonl').read_text(encoding='utf-8'))
            self.assertIsNone(source)
            self.assertEqual(rows[0]['content'], '<p>원문</p>')
            return [dict(issue=r['issue_key'], field=r['field_id'], status='SUCCEEDED') for r in rows]

        with tempfile.TemporaryDirectory() as tmp, patch.object(
                convert_adf, 'process_issue_group', side_effect=batch) as group:
            directory = Path(tmp)
            convert = partial(convert_issue, client, args, directory)
            self.assertEqual(scan(client, ['AA'], directory, 50, convert, '실제 반영'), 1)
            group.assert_called_once()
            results = [json.loads(line) for line in
                       (directory / 'results.jsonl').read_text(encoding='utf-8').splitlines()]
            self.assertEqual([r['status'] for r in results], ['SUCCEEDED', 'STALE', 'SUCCEEDED'])
            self.assertFalse((directory / 'data.jsonl').exists())
            self.assertFalse((directory / 'field-map.json').exists())
            self.assertIn('STALE', (directory / 'report.html').read_text(encoding='utf-8'))

    def test_dry_run_uses_converter_without_writing(self):
        import convert_adf
        from scan_cloud_html import convert_issue

        issue = {'key': 'AA-1', 'fields': {'description': '<p>본문</p>'}}
        client = Mock(base_url='https://example.invalid', field_names={}, field_schemas={})
        client.read_fields.return_value = dict(issue['fields'])
        args = convert_adf.build_parser().parse_args(['--dry-run'])
        rows = list(findings(issue, {}))
        with tempfile.TemporaryDirectory() as tmp:
            result = convert_issue(client, args, Path(tmp), issue, rows)
            self.assertEqual(result[0]['status'], 'PREVIEW', result)
            client.write_fields.assert_not_called()
            client.write_fields_returning.assert_not_called()

    def test_single_issue_scope(self):
        from unittest.mock import patch
        import scan_cloud_html as scanner

        client = Mock(base_url='https://example.invalid')
        client.request.side_effect = [
            response([{'id': 'description'}]),
            response({'key': 'AA-42', 'fields': {'description': '<p>본문</p>'}})]
        with tempfile.TemporaryDirectory() as tmp, \
                patch('sys.argv', ['scan_cloud_html.py', '--env', 'OPS', '--issue', 'aa-42',
                                   '--output-dir', tmp]), \
                patch.object(scanner, 'load_environment'), \
                patch.object(scanner, 'cloud_config', return_value=(client.base_url, None)), \
                patch.object(scanner, 'CloudClient', return_value=client), \
                patch.object(scanner, 'read_projects') as projects:
            self.assertEqual(scanner.main(), 0)
            projects.assert_not_called()
            self.assertEqual([c.args[1] for c in client.request.call_args_list],
                             ['/rest/api/3/field', '/rest/api/3/issue/AA-42'])
            self.assertIn('AA-42', next(Path(tmp).glob('*/report.html')).read_text(encoding='utf-8'))

    def test_reject_another_issue(self):
        client = Mock(base_url='https://example.invalid')
        client.request.side_effect = [
            response([{'id': 'description'}]),
            response({'key': 'AA-43', 'fields': {'description': '<p>본문</p>'}})]
        convert = Mock()
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(scan(client, [], Path(tmp), 50, convert, '실제 반영', issue_key='AA-42'), 1)
            convert.assert_not_called()

    def test_invalid_issue_does_not_fall_back(self):
        from unittest.mock import patch
        import scan_cloud_html as scanner

        for key in ('', 'AA', 'AA-1,AA-2', 'AA-0'):
            with patch('sys.argv', ['scan_cloud_html.py', '--env', 'OPS', '--real-run', '--issue', key]), \
                    patch.object(scanner, 'load_environment') as load, self.assertRaises(SystemExit):
                scanner.main()
            load.assert_not_called()

    def test_cloud_read_convert_edit_without_export(self):
        from functools import partial
        from convert_adf import CloudClient, build_parser
        from scan_cloud_html import convert_issue

        issue = {'key': 'AA-1', 'fields': {'description': doc(text('&lt;div&gt;본문&lt;/div&gt;'))}}
        client = CloudClient('https://example.invalid', None)
        self.addCleanup(client.close)
        args = build_parser().parse_args(['--real-run'])

        def request(method, path, **kwargs):
            if path == '/rest/api/3/field':
                return response([{'id': 'description'}])
            self.assertEqual(path, '/rest/api/3/issue/AA-1')
            if method == 'GET':
                return response(issue)
            self.assertEqual(method, 'PUT')
            fields = kwargs['json']['fields']
            self.assertEqual(list(fields), ['description'])
            self.assertEqual(fields['description']['type'], 'doc')
            self.assertEqual(fields['description']['content'][0]['content'][0]['text'], '본문')
            saved = response({'fields': fields})
            saved.status_code = 200
            return saved

        client.request = Mock(side_effect=request)
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            convert = partial(convert_issue, client, args, directory)
            self.assertEqual(scan(client, [], directory, 50, convert, '실제 반영', issue_key='AA-1'), 0)
            self.assertEqual([c.args[0] for c in client.request.call_args_list], ['GET', 'GET', 'GET', 'PUT'])
            result = json.loads((directory / 'results.jsonl').read_text(encoding='utf-8'))
            self.assertTrue(result['verified'])
            self.assertFalse((directory / 'data.jsonl').exists())
            self.assertFalse((directory / 'field-map.json').exists())
