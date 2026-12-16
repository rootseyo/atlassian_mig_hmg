"""perf_summary 분석 후 개선: 스키마 검증 생략/프로세스 이동, 상세 로그 파일화, 진단 보강."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import adf_validation
import analyze_perf
import cpu_offload
from adf_validation import MigrationStageError, validate_adf_document
from convert_adf import CloudClient, process_issue_group
from export_helpers import write_export, source_row
from migration_content import source_to_adf
from test_issue_batching import FIELDS, FakeCloud, issue_rows, make_args

DOC = source_to_adf('<p>안녕 <b>굵게</b></p><table><tr><td>a</td></tr></table>', Mock())
BAD = {'type': 'doc', 'version': 1, 'content': [{'type': 'paragraph', 'content': [{'type': 'text', 'text': 'x', 'marks': [{'type': 'nope'}]}]}]}


class SchemaToggleTests(unittest.TestCase):
    def test_schema_false_skips_jsonschema(self):
        with patch.object(adf_validation, '_get_jsonschema_validator') as getter:
            result = validate_adf_document(DOC, schema=False)
        getter.assert_not_called()
        self.assertFalse(result['schema_checked'])
        self.assertEqual(result['schema_skipped'], 'same_as_cloud')
        self.assertTrue(validate_adf_document(DOC)['schema_checked'])

    def test_structural_errors_still_caught_without_schema(self):
        with self.assertRaises(MigrationStageError):
            validate_adf_document({'type': 'doc', 'version': 1, 'content': [{'type': 'table', 'content': []}]}, schema=False)


class ValidateOffloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pool = cpu_offload.CpuPool(1)

    @classmethod
    def tearDownClass(cls):
        cls.pool.close()

    def test_same_result_and_same_error_as_in_thread(self):
        self.assertEqual(self.pool.validation(validate_adf_document, DOC, issue_key='A-1', field_id='description'),
                         validate_adf_document(DOC, issue_key='A-1', field_id='description'))
        with self.assertRaises(MigrationStageError) as expected:
            validate_adf_document(BAD, issue_key='A-1')
        with self.assertRaises(MigrationStageError) as got:
            self.pool.validation(validate_adf_document, BAD, issue_key='A-1')
        self.assertEqual(str(got.exception), str(expected.exception))
        self.assertFalse(self.pool.broken)

    def test_module_switch(self):
        with patch.object(cpu_offload, '_POOL', self.pool), patch.object(self.pool, 'validation') as offload:
            cpu_offload.validate(validate_adf_document, DOC, schema=False)      # 구조 검사만 → 스레드
            offload.assert_not_called()
            cpu_offload.validate(validate_adf_document, DOC)
            offload.assert_called_once()

    def test_child_memory_is_reported(self):
        self.pool.validation(validate_adf_document, DOC)
        value = self.pool.children_rss_mb()
        self.assertTrue(value is None or value > 0)


class SkipSchemaWhenUnchangedTests(unittest.TestCase):
    def run_group(self, fake, bulk):
        calls = []

        def spy(document, **kwargs):
            calls.append((kwargs.get('field_id'), kwargs.get('schema', True)))
            return validate_adf_document(document, **kwargs)

        with tempfile.TemporaryDirectory() as directory, patch('convert_adf.validate_adf_document', spy):
            root = Path(directory)
            path = write_export(root / 'data.html', [source_row()])
            args = make_args(path, root, '--real-run', '--allow-same-field-ids')
            client = fake.install(Mock(spec=CloudClient))
            results = process_issue_group(issue_rows(path, fields=FIELDS), args, client, Mock(), root, {}, {},
                                          bulk_fields=bulk)
        return results, calls

    def test_unchanged_field_skips_schema_changed_fields_keep_it(self):
        fake = FakeCloud()
        fake.state['environment'] = source_to_adf('<b>environment new</b>', Mock())
        bulk = {field: fake.state.get(field) for field in (*FIELDS, 'attachment')}
        results, calls = self.run_group(fake, bulk)
        self.assertTrue({r['field']: r for r in results}['environment']['write_skipped'])
        self.assertIn(('environment', False), calls)
        self.assertNotIn(('environment', True), calls)
        self.assertIn(('description', True), calls)

    def test_stale_index_rechecks_with_schema_before_writing(self):
        fake = FakeCloud()
        bulk = {field: fake.state.get(field) for field in (*FIELDS, 'attachment')}
        bulk['environment'] = source_to_adf('<b>environment new</b>', Mock())   # 색인은 '같음', 실제는 다름
        results, calls = self.run_group(fake, bulk)
        self.assertEqual([c for c in calls if c[0] == 'environment'], [('environment', False), ('environment', True)])
        self.assertIn('environment', fake.puts[0])


class DetailLogTests(unittest.TestCase):
    def test_details_go_to_file_not_console(self):
        import convert_adf
        with tempfile.TemporaryDirectory() as directory:
            log = convert_adf._DetailLog(Path(directory) / 'detail.log')
            with patch.object(convert_adf, '_DETAIL_LOG', log), patch.object(convert_adf, '_QUIET', False), \
                 patch.object(convert_adf, '_VERBOSE', False), patch('builtins.print') as printed:
                convert_adf._detail('[ADF] A-1 상세')
            printed.assert_not_called()
            with patch.object(convert_adf, '_DETAIL_LOG', log), patch.object(convert_adf, '_VERBOSE', True), \
                 patch('builtins.print') as printed:
                convert_adf._detail('[ADF] A-2 상세')
            printed.assert_called_once()
            log.close()
            text = (Path(directory) / 'detail.log').read_text(encoding='utf-8')
        self.assertIn('[ADF] A-1 상세', text)
        self.assertIn('[ADF] A-2 상세', text)

    def test_terminal_size_is_cached(self):
        import terminal_status
        status = terminal_status.TerminalStatus()
        status.stream = Mock()
        with patch('shutil.get_terminal_size', return_value=__import__('os').terminal_size((80, 24))) as size:
            for _ in range(50):
                status._resize()
        self.assertEqual(size.call_count, 1)


class AnalyzerDiagnosticsTests(unittest.TestCase):
    def test_failures_and_memory_sections(self):
        with tempfile.TemporaryDirectory() as directory:
            perf = Path(directory) / 'perf.jsonl'
            perf.write_text(json.dumps({'type': 'task', 'key': 'A-1', 'sec': 3.0, 'parts': {}, 'calls': {},
                                        'untracked': 3.0, 'rss': 900.0, 'rss_d': 850.0}) + '\n', encoding='utf-8')
            rows = [{'issue': f'A-{i}', 'field': 'description', 'status': 'FAILED', 'failure_stage': 'ADF_VALIDATION',
                     'error_type': 'INVALID_ADF_STRUCTURE', 'reason': '표 구조 오류'} for i in range(3)]
            rows.append({'issue': 'B-1', 'status': 'SUCCEEDED'})
            (Path(directory) / 'results.jsonl').write_text('\n'.join(json.dumps(r, ensure_ascii=False) for r in rows),
                                                          encoding='utf-8')
            failures = analyze_perf.load_failures(perf)
            text = analyze_perf.summarize(analyze_perf.load(perf), failures=failures)
        self.assertEqual(len(failures), 3)
        self.assertIn('실패 원인', text)
        self.assertIn('ADF_VALIDATION | INVALID_ADF_STRUCTURE', text)
        self.assertIn('+850MB', text)


if __name__ == '__main__':
    unittest.main()


class XmlDeclarationTests(unittest.TestCase):
    """Word/Office 에서 붙여넣은 원본의 <?xml ...?> 선언이 Cloud 에 글자로 남지 않아야 한다."""

    def test_declarations_are_removed_and_no_warning(self):
        import warnings
        from adf_validation import check_content_preservation
        sources = ['<?xml version="1.0" encoding="UTF-8"?><p>본문</p>',
                   '<p>앞</p><?xml:namespace prefix = o ns = "urn:schemas-microsoft-com:office:office" /><p>뒤 <o:p></o:p></p>']
        for source in sources:
            with warnings.catch_warnings(record=True) as caught:
                document = source_to_adf(source, Mock(), [])
                check_content_preservation(source, document, [], dry_run=True, warnings=[],
                                           compacted=False, custom_resolver_used=False)
            text = json.dumps(document, ensure_ascii=False)
            self.assertNotIn('xml', text)
            self.assertIn('본문' if '본문' in source else '뒤', text)
            self.assertFalse([w for w in caught if 'XMLParsedAsHTML' in type(w.message).__name__])


class MemoryProtectionTests(unittest.TestCase):
    def test_memory_guard_hysteresis(self):
        import auto_tune
        values = iter([5000, 700, 1000, 1600])
        clock = [0.0]
        guard = auto_tune.MemoryGuard(reader=lambda: next(values), clock=lambda: clock[0])
        results = []
        for _ in range(4):
            results.append(guard.low())
            clock[0] += 3
        self.assertEqual(results, [False, True, True, False])     # 800 아래서 멈추고 1500 이상에서 재개
        unknown = auto_tune.MemoryGuard(reader=lambda: None)
        self.assertFalse(unknown.low())

    def test_read_limited_stops_large_bodies(self):
        import convert_adf
        small = Mock(headers={}, iter_content=lambda size: iter([b'ab', b'cd']))
        self.assertEqual(convert_adf._read_limited(small, 10), b'abcd')
        declared = Mock(headers={'Content-Length': '999999'})
        self.assertIsNone(convert_adf._read_limited(declared, 10))
        declared.iter_content.assert_not_called()
        streamed = Mock(headers={}, iter_content=lambda size: iter([b'x' * 6, b'x' * 6]))
        self.assertIsNone(convert_adf._read_limited(streamed, 10))

    def test_large_cloud_image_is_not_inlined(self):
        import convert_adf
        client = Mock()
        client.request.return_value = Mock(headers={'Content-Length': str(convert_adf._INLINE_IMAGE_LIMIT + 1)})
        manager = Mock(cache={}, existing=[{'filename': 'big.png', 'id': '7'}], source=None)
        manager._filename.return_value = 'big.png'
        html_in = '<p><img src="/secure/attachment/7/big.png"></p>'
        self.assertEqual(convert_adf._inline_html_images(html_in, client, manager=manager), html_in)
        self.assertTrue(client.request.call_args.kwargs.get('stream'))


class InvalidDocumentMemoryTests(unittest.TestCase):
    """스키마를 통과 못한 문서: 원래 검사기로 오류를 다시 모으면 수백 초·수 GB (윈도우 재시작 원인)."""

    def bad_document(self):
        import copy
        rows = ''.join(f'<tr><td><b>항목 {i}</b></td><td>값 {i}</td><td><ul><li>하나</li></ul></td></tr>' for i in range(40))
        bad = copy.deepcopy(source_to_adf(f'<p>개요</p><table>{rows}</table>', Mock(), []))
        paragraph = bad['content'][1]['content'][20]['content'][1]['content'][0]
        paragraph['content'][0]['marks'] = [{'type': 'textColor', 'attrs': {'color': 'not-a-color'}}]
        return bad

    def test_invalid_document_is_reported_fast_with_deepest_cause(self):
        import time
        bad = self.bad_document()
        with patch.object(type(adf_validation._get_jsonschema_validator()), 'iter_errors',
                          side_effect=AssertionError('slow validator must not run')):
            started = time.perf_counter()
            with self.assertRaises(MigrationStageError) as raised:
                validate_adf_document(bad)
        self.assertLess(time.perf_counter() - started, 5)
        self.assertIn('attrs.color', str(raised.exception))
        self.assertEqual(raised.exception.failure_stage, 'ADF_VALIDATION')

    def test_child_failure_is_not_rerun_in_parent(self):
        pool = cpu_offload.CpuPool(1)
        try:
            with patch('adf_validation.validate_adf_document', side_effect=AssertionError('must not rerun')) as rerun:
                rerun.__module__ = 'adf_validation'
                with self.assertRaises(MigrationStageError) as raised:
                    pool.validation(rerun, self.bad_document(), issue_key='A-1')
            rerun.assert_not_called()
            self.assertEqual(raised.exception.error_type, 'INVALID_ADF_STRUCTURE')
            self.assertEqual(raised.exception.details['issue'], 'A-1')
        finally:
            pool.close()


class CommentVisibilityTests(unittest.TestCase):
    def test_put_sends_only_one_of_value_and_identifier(self):
        from convert_adf import CloudClient, comment_visibility_payload
        self.assertEqual(comment_visibility_payload({'type': 'role', 'value': 'Administrators', 'identifier': 'Administrators'}),
                         {'type': 'role', 'identifier': 'Administrators'})
        self.assertEqual(comment_visibility_payload({'type': 'group', 'value': 'jira-users'}),
                         {'type': 'group', 'value': 'jira-users'})
        session = Mock()
        session.request.return_value = Mock(status_code=200, content=b'{}', json=lambda: {})
        client = CloudClient('https://cloud.example', ('u', 't'), session=session)
        client.update_comment('A-1', '5', {'type': 'doc', 'version': 1, 'content': []},
                              {'type': 'role', 'value': 'Administrators', 'identifier': 'Administrators'})
        sent = session.request.call_args.kwargs['json']['visibility']
        self.assertEqual(sent, {'type': 'role', 'identifier': 'Administrators'})
