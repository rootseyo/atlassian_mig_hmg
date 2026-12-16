import io
import tempfile
import unittest
from unittest.mock import Mock, patch

import cpu_offload
from adf_validation import check_content_preservation
from migration_content import source_to_adf

HTML = ('<p>제목 <b>굵게</b></p><table>' + ''.join(f'<tr><td>셀{i}</td><td>{i}</td></tr>' for i in range(5)) + '</table>'
        '<p>그림 <img src="/secure/attachment/1/a.png" width="10"></p><p>파일 <a href="/secure/attachment/2/b.pdf">b.pdf</a></p>')
WIKI = '1. 문제점\r\n\r\n: 내용\r\n\r\n|a|b|\r\n|c|d|\r\n\r\n!c.png!\r\n끝'


def node_for(reference, image):
    return {'type': 'paragraph', 'content': [{'type': 'text', 'text': f'[{"IMG" if image else "FILE"} {reference}]'}]}


class Recorder:
    def __init__(self, fail_on=None):
        self.calls, self.fail_on = [], fail_on

    def __call__(self, reference, *, image=True, width=None, height=None):
        self.calls.append((reference, image, width, height))
        if self.fail_on and self.fail_on in reference:
            raise FileNotFoundError(reference)
        return node_for(reference, image)


class CpuPoolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pool = cpu_offload.CpuPool(2)

    @classmethod
    def tearDownClass(cls):
        cls.pool.close()

    def direct(self, content):
        recorder, warnings = Recorder(), []
        return source_to_adf(content, recorder, warnings), warnings, recorder.calls

    def test_same_result_as_direct_conversion(self):
        for content in (HTML, WIKI, '그냥 텍스트\n둘째 줄'):
            expected, expected_warnings, expected_calls = self.direct(content)
            recorder, warnings = Recorder(), []
            got = self.pool.convert(source_to_adf, content, recorder, warnings)
            self.assertEqual(got, expected)
            self.assertEqual(warnings, expected_warnings)
            # 실제 리졸버(첨부 업로드)는 부모에서, 원래 순서대로 한 번씩만 불린다.
            self.assertEqual(recorder.calls, expected_calls)

    def test_resolver_error_propagates_like_before(self):
        recorder = Recorder(fail_on='b.pdf')
        with self.assertRaises(FileNotFoundError):
            self.pool.convert(source_to_adf, HTML, recorder, [])
        self.assertEqual([c[0] for c in recorder.calls][-1], '/secure/attachment/2/b.pdf')
        self.assertFalse(self.pool.broken)

    def test_conversion_error_is_reproduced_in_thread(self):
        with self.assertRaises(ValueError):
            self.pool.convert(source_to_adf, '   ', Recorder(), [])
        self.assertFalse(self.pool.broken)

    def test_preservation_matches_and_updates_warnings_in_place(self):
        content = WIKI.replace('!c.png!', '')
        document, _, _ = self.direct(content)
        kwargs = dict(dry_run=True, compacted=False, custom_resolver_used=False)
        expected_warnings = ['기존']
        expected = check_content_preservation(content, document, [], warnings=expected_warnings, **kwargs)
        warnings = ['기존']
        got = self.pool.preservation(check_content_preservation, content, document, [], warnings=warnings, **kwargs)
        self.assertEqual(got, expected)
        self.assertEqual(warnings, expected_warnings)

    def test_preservation_error_is_reproduced(self):
        from adf_validation import MigrationStageError
        document, _, _ = self.direct(HTML)
        with self.assertRaises(MigrationStageError) as raised:
            self.pool.preservation(check_content_preservation, HTML, document, [], warnings=[],
                                   dry_run=True, compacted=False, custom_resolver_used=False)
        self.assertIn('IMAGE_LOSS_DETECTED', str(raised.exception))
        self.assertFalse(self.pool.broken)

    def test_fallback_reuses_already_resolved_attachments(self):
        recorder = Recorder()
        resolved = [(('/secure/attachment/1/a.png', True, '10', None), node_for('/secure/attachment/1/a.png', True))]
        document = self.pool._fallback(source_to_adf, HTML, recorder, [], resolved)
        # a.png 는 이미 받은 결과를 재사용하고 b.pdf 만 새로 부른다 (첨부를 두 번 올리지 않음).
        self.assertEqual([c[0] for c in recorder.calls], ['/secure/attachment/2/b.pdf'])
        self.assertIn('[IMG /secure/attachment/1/a.png]', str(document))


class ModuleSwitchTests(unittest.TestCase):
    def tearDown(self):
        cpu_offload.stop()

    def test_without_pool_or_with_mock_runs_directly(self):
        mock = Mock(return_value={'type': 'doc'})
        self.assertEqual(cpu_offload.convert_source(mock, 'x', None, []), {'type': 'doc'})
        with patch.object(cpu_offload, '_POOL', Mock()) as pool:
            cpu_offload.convert_source(mock, 'x', None, [])
            pool.convert.assert_not_called()

    def test_broken_pool_falls_back_once(self):
        pool = cpu_offload.CpuPool(1)
        try:
            pool.executor.shutdown(wait=True)
            recorder, warnings = Recorder(), []
            got = pool.convert(source_to_adf, HTML, recorder, warnings)
            self.assertEqual(got, source_to_adf(HTML, Recorder(), []))
            self.assertTrue(pool.broken)
        finally:
            pool.close()

    def test_plan_processes(self):
        self.assertEqual(cpu_offload.plan_processes(None, 1), 0)
        self.assertEqual(cpu_offload.plan_processes(0, 8), 0)
        self.assertEqual(cpu_offload.plan_processes(3, 8), 3)
        self.assertEqual(cpu_offload.plan_processes(None, 8), cpu_offload.default_processes())
        self.assertTrue(1 <= cpu_offload.default_processes() <= 4)

    def test_prompt_processes(self):
        from cli_prompt import ask
        with patch('builtins.input', side_effect=['']):
            self.assertIsNone(cpu_offload.prompt_processes(ask))
        with patch('builtins.input', side_effect=['99', '2']), patch('builtins.print'):
            self.assertEqual(cpu_offload.prompt_processes(ask), 2)


class MultipartFileBodyTests(unittest.TestCase):
    def test_bytes_match_urllib3_and_stream_in_chunks(self):
        from urllib3.filepost import encode_multipart_formdata
        from migration_attachments import MultipartFileBody
        data = bytes(range(256)) * 1000
        for name in ('a.png', '한글 "이름".pdf'):
            spooled = tempfile.SpooledTemporaryFile(max_size=1024)
            self.addCleanup(spooled.close)
            spooled.write(data)
            spooled.seek(0)
            body = MultipartFileBody(spooled, name, 'image/png')
            expected, content_type = encode_multipart_formdata({'file': (name, data, 'image/png')}, boundary=body.boundary)
            self.assertEqual(len(body), len(expected))
            self.assertEqual(content_type, body.content_type)
            chunks = list(body)
            self.assertTrue(all(len(chunk) <= body.CHUNK for chunk in chunks))
            self.assertEqual(b''.join(chunks), expected)

    def test_upload_sends_streaming_body(self):
        from migration_attachments import AttachmentMigrator
        cloud = Mock()
        cloud.request.return_value.json.return_value = [{'id': '9', 'filename': 'a.png'}]
        manager = AttachmentMigrator.__new__(AttachmentMigrator)
        manager.cloud, manager.issue_key, manager.existing, manager.actions = cloud, 'A-1', [], []
        manager._upload_spooled(io.BytesIO(b'png-bytes'), 'a.png', 9, 'abc', 'image/png', None)
        kwargs = cloud.request.call_args.kwargs
        self.assertNotIn('files', kwargs)
        self.assertTrue(kwargs['headers']['Content-Type'].startswith('multipart/form-data; boundary='))
        self.assertIn(b'png-bytes', kwargs['data'].read())


class PrefetchPlanTests(unittest.TestCase):
    def test_lookahead_grows_with_workers(self):
        from convert_adf import prefetch_plan
        self.assertEqual(prefetch_plan(4, 50), (2, 1))
        threads, lookahead = prefetch_plan(24, 50)
        self.assertGreaterEqual(lookahead, 2)
        self.assertLessEqual(threads, 4)

    def test_wait_time_is_recorded(self):
        from convert_adf import PERF, BulkFieldPrefetcher, CloudClient
        client = Mock(spec=CloudClient)
        client.has_field_metadata.return_value = True
        client.search_fields.side_effect = lambda keys, fields, expand=False: {k: {'description': k} for k in keys}
        PERF.reset()
        keys = [f'A-{i}' for i in range(6)]
        prefetcher = BulkFieldPrefetcher(client, [(k, ['description']) for k in keys], 2, [], workers=2, lookahead=3)
        try:
            prefetcher.ensure(0)
            self.assertEqual(len(prefetcher.chunks), 3)        # 현재 + 2묶음 미리 (총 6개 이슈 = 3묶음)
            for i, k in enumerate(keys):
                self.assertEqual(prefetcher.get(i, k), {'description': k})
        finally:
            prefetcher.close()
        self.assertEqual(PERF.totals['대량 조회 대기'][0], 6)


class CliOptionTests(unittest.TestCase):
    def test_processes_option_both_scripts(self):
        import convert_adf_dc
        parser = convert_adf_dc.build_parser()
        args = convert_adf_dc.normalize_args(parser.parse_args(['--project', 'ABC', '--processes', '2']), parser)
        self.assertEqual(args.processes, 2)
        self.assertIn('--processes 2', convert_adf_dc.command_line(args))
        with patch('sys.stderr'), self.assertRaises(SystemExit):
            convert_adf_dc.normalize_args(parser.parse_args(['--project', 'ABC', '--processes', '99']), parser)
        import convert_adf
        self.assertIsNone(convert_adf.build_parser().parse_args([]).processes)


if __name__ == '__main__':
    unittest.main()
