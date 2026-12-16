import json
from pathlib import Path
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

from convert_adf import ApiStats, CloudClient, build_parser, check_accounts, _inline_html_images, run_file_conversion
from export_helpers import source_row, write_export
from migration_attachments import AttachmentMigrator, JiraAccessError, SourceClient, source_configs


def response(status, body=None, content_type='application/json'):
    result = Mock(status_code=status, headers={'Content-Type': content_type})
    result.json.return_value = body
    return result


class JiraAccountTests(unittest.TestCase):
    def setUp(self):
        with patch.dict('os.environ', {
            'JIRA_DC_OPS_URL': 'https://dc.example',
            'JIRA_DC_OPS_API_TOKEN': 'private-pat',
            'JIRA_DC_OPS_SESSION_COOKIE': 'private-cookie',
        }, clear=True):
            self.configs = source_configs()
        self.session = Mock()
        self.cloud = CloudClient('https://cloud.example', ('private-email', 'private-token'), self.session)
        self.addCleanup(self.cloud.close)
        self.dc_session = Mock()
        self.dc = SourceClient(self.configs, session=self.dc_session)
        self.url = 'https://dc.example/secure/attachment/1/image.png'

    def test_auto_admin_uses_each_target_project_on_404(self):
        self.cloud.account_id = 'account'
        self.cloud.auto_admin_projects = True
        missing = RuntimeError('HTTP 404')
        missing.status_code = 404
        replies = [missing, response(200, {'fields': {}}), missing, response(200, {'comments': []})]
        with patch('convert_adf.time.sleep'), patch.object(self.cloud, 'request', side_effect=replies), \
             patch.object(self.cloud, '_add_project_admin', return_value=(True, 'ok')) as add:
            self.assertEqual(self.cloud.read_fields('CFMT-3', ['description']), {})
            self.assertEqual(self.cloud.list_comments('TEST_2-4'), [])
            self.assertEqual([item.args[0] for item in add.call_args_list], ['CFMT', 'TEST_2'])

    def test_concurrent_404s_share_one_role_request_and_retry_deadline(self):
        barrier = threading.Barrier(4, timeout=5)

        def recover():
            barrier.wait()
            return self.cloud._recover_project_access('CFMT', 99)

        with patch('convert_adf.time') as clock, \
             patch.object(self.cloud, '_add_project_admin', return_value=(True, 'ok')) as add:
            clock.monotonic.return_value = 100
            with ThreadPoolExecutor(max_workers=4) as workers:
                jobs = [workers.submit(recover) for _ in range(4)]
                self.assertTrue(all(job.result(timeout=5) for job in jobs))
            self.assertEqual([c.args for c in clock.sleep.call_args_list], [(3,)] * 4)
            clock.monotonic.return_value = 102
            self.assertTrue(self.cloud._recover_project_access('CFMT', 102))
            clock.sleep.assert_called_with(1)
            clock.monotonic.return_value = 104
            self.assertFalse(self.cloud._recover_project_access('CFMT', 104))
            add.assert_called_once_with('CFMT')

    def test_failed_role_request_is_cached_without_waiting(self):
        with patch('convert_adf.time.sleep') as sleep, \
             patch.object(self.cloud, '_add_project_admin', side_effect=RuntimeError('failed')) as add:
            for _ in range(2):
                self.assertFalse(self.cloud._recover_project_access('CFMT', 99))
            add.assert_called_once_with('CFMT')
            sleep.assert_not_called()

    def test_admin_does_not_expand_explicit_project_list(self):
        self.cloud.account_id = 'account'
        self.cloud.admin_projects = {'CFMT'}
        missing = RuntimeError('HTTP 404')
        missing.status_code = 404
        with patch.object(self.cloud, 'request', side_effect=missing), \
             patch.object(self.cloud, '_add_project_admin') as add:
            with self.assertRaises(RuntimeError):
                self.cloud.read_fields('OTHER-3', ['description'])
            add.assert_not_called()

    def test_owned_sessions_are_thread_local_reused_and_closed_once(self):
        source = SourceClient(self.configs)
        barrier = threading.Barrier(2, timeout=5)

        def worker():
            session = source._http_client()
            barrier.wait()
            self.assertIs(session, source._http_client())
            return session

        with patch('requests.Session', side_effect=lambda: Mock()), ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(worker) for _ in range(2)]
            first, second = [job.result() for job in jobs]
        self.assertIsNot(first, second)
        source.close()
        source.close()
        first.close.assert_called_once()
        second.close.assert_called_once()
        self.dc.close()
        self.dc_session.close.assert_not_called()

    def test_preflight_uses_distinct_credentials_and_logs_only_tags(self):
        self.session.request.return_value = response(200, {'accountId': 'private-cloud-id'})
        self.dc_session.get.side_effect = [response(401), response(200, {'key': 'private-dc-id'})]
        args = build_parser().parse_args(['--real-run'])
        with patch('migration_attachments.source_configs', return_value=self.configs), \
             patch('requests.Session', return_value=self.dc_session), patch('builtins.print') as output:
            check_accounts(args, self.cloud)
        self.assertEqual(self.session.request.call_args.kwargs['auth'], self.cloud.auth)
        pat, cookie = self.dc_session.get.call_args_list
        self.assertEqual(pat.kwargs['headers']['Authorization'], 'Bearer private-pat')
        self.assertNotIn('Authorization', cookie.kwargs['headers'])
        self.assertEqual(cookie.kwargs['headers']['Cookie'], 'JSESSIONID=private-cookie')
        self.assertIn('method=Cookie', args._auth_log[1])
        self.assertNotIn('private-', str(output.call_args_list) + str(args._auth_log))
        self.dc_session.close.assert_called_once()

    def test_configured_dc_auth_failure_blocks_real_run(self):
        self.session.request.return_value = response(200, {'accountId': 'id'})
        self.dc_session.get.side_effect = [response(401), response(403)]
        with patch('migration_attachments.source_configs', return_value=self.configs), \
             patch('requests.Session', return_value=self.dc_session), self.assertRaises(JiraAccessError) as caught:
            check_accounts(build_parser().parse_args(['--real-run']), self.cloud)
        self.assertEqual(caught.exception.status_code, 403)
        self.dc_session.close.assert_called_once()

    def test_no_text_fallback_on_denial_or_login_page(self):
        manager = AttachmentMigrator(self.cloud, self.dc, 'ABC-1', [], dry_run=False)
        for status, content_type in [(401, 'application/json'), (403, 'application/json'), (200, 'text/html')]:
            self.dc_session.get.return_value = response(status, content_type=content_type)
            with self.assertRaises(JiraAccessError):
                manager(self.url)
            with self.assertRaises(JiraAccessError):
                _inline_html_images(f'<img src="{self.url}">', self.cloud, manager)
        self.assertEqual(manager.actions, [])
        self.session.request.assert_not_called()

    def test_cloud_403_is_local_but_401_stops_later_requests(self):
        self.session.request.side_effect = [response(403), response(200), response(401)]
        with self.assertRaises(JiraAccessError):
            self.cloud.request('GET', '/first')
        self.assertEqual(self.cloud.request('GET', '/second').status_code, 200)
        with self.assertRaises(JiraAccessError):
            self.cloud.request('GET', '/third')
        with self.assertRaises(JiraAccessError):
            self.cloud.request('PUT', '/fourth')
        self.assertEqual(self.session.request.call_count, 3)

    def test_abort_keeps_failure_record_and_api_summary(self):
        self.session.request.return_value = response(401)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = write_export(root / 'data.html', [source_row(migration_status='')])
            args = build_parser().parse_args(['--input', str(path), '-o', directory,
                                              '--issue', 'AAOSFRWDEV-543', '--workers', '1'])
            args._auth_log = ['[AUTH][CLOUD] account=masked']
            with patch('convert_adf.load_field_map', return_value={}), patch('migration_attachments.source_configs', return_value={}):
                with self.assertRaises(JiraAccessError):
                    run_file_conversion(args, self.cloud)
            summary = next(root.glob('*/summary.json'))
            data = json.loads(summary.read_text(encoding='utf-8'))
            self.assertTrue(data['aborted'])
            self.assertEqual(data['counts']['FAILED'], 1)
            self.assertEqual(data['api']['CLOUD']['401'], 1)
            log = summary.with_name('detail.log').read_text(encoding='utf-8')
            self.assertIn('[AUTH][CLOUD] account=masked', log)
            self.assertIn('[CLOUD][GET][401] AAOSFRWDEV-543', log)

    def test_response_totals_include_retries_and_keep_request_headers(self):
        stats = ApiStats()
        self.cloud.observe = self.dc.observe = stats.record
        self.dc_session.get.side_effect = [response(401), response(200)]
        self.session.request.side_effect = [response(429), response(200)]
        with patch('convert_adf.RATE_LIMITS') as limits, patch('convert_adf.time.sleep'), \
             patch('convert_adf._detail') as detail:
            limits.record.return_value = {'headers': {'Retry-After': '1'}}
            self.dc.get(self.url).close()
            self.cloud.request('GET', '/path', headers={'Accept': 'image/png'}).close()
        self.assertEqual(stats.counts['DC'], {'total': 2, '401': 1, '200': 1})
        self.assertEqual(stats.counts['CLOUD'], {'total': 2, '429': 1, '200': 1})
        self.assertEqual(self.session.request.call_args.kwargs['headers'], {'Accept': 'image/png'})
        self.assertNotIn('private-', str(detail.call_args_list))
