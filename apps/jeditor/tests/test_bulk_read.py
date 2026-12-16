"""Bulk JQL read of current Cloud values (B): fewer GETs, never a wrong PUT skip."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from convert_adf import BulkFieldPrefetcher, CloudClient, build_parser, process_issue_group, run_file_conversion
from export_helpers import write_export, source_row
from migration_content import source_to_adf
from test_issue_batching import FIELDS, FakeCloud, issue_rows, make_args


def response(body):
    resp = Mock(status_code=200, headers={})
    resp.json.return_value = body
    return resp


def http_error(status):
    error = RuntimeError(f'Jira GET failed: HTTP {status}')
    error.status_code = status
    return error


class SearchFieldsTests(unittest.TestCase):
    def test_pages_and_maps_by_upper_key(self):
        session = Mock()
        session.request.side_effect = [
            response({'issues': [{'key': 'a-1', 'fields': {'description': None}}], 'nextPageToken': 't1', 'isLast': False}),
            response({'issues': [{'key': 'B-2', 'fields': {'description': {'type': 'doc'}}}], 'isLast': True,
                      'names': {'description': '설명'}, 'schema': {'description': {'type': 'string'}}}),
        ]
        client = CloudClient('https://cloud.example', ('u', 't'), session=session)
        found = client.search_fields(['A-1', 'B-2'], ['description', 'attachment'], expand=True)
        self.assertEqual(found, {'A-1': {'description': None}, 'B-2': {'description': {'type': 'doc'}}})
        first = session.request.call_args_list[0]
        self.assertEqual(first.args[0], 'GET')
        self.assertTrue(first.args[1].endswith('/rest/api/3/search/jql'))
        self.assertEqual(first.kwargs['params']['jql'], 'key in ("A-1","B-2")')
        self.assertEqual(first.kwargs['params']['fields'], 'description,attachment')
        self.assertEqual(session.request.call_args_list[1].kwargs['params']['nextPageToken'], 't1')
        self.assertEqual(client.field_names['description'], '설명')


class PrefetcherTests(unittest.TestCase):
    def client(self, existing):
        client = Mock(spec=CloudClient)
        client.has_field_metadata.return_value = True

        def search(keys, fields, expand=False):
            if any(key not in existing for key in keys):
                raise http_error(400)        # JQL rejects unknown keys
            return {key: {'description': key} for key in keys}
        client.search_fields.side_effect = search
        return client

    def test_bad_key_is_bisected_out_and_others_still_bulk_read(self):
        keys = [f'A-{i}' for i in range(8)]
        client = self.client(set(keys) - {'A-5'})
        prefetcher = BulkFieldPrefetcher(client, [(k, ['description']) for k in keys], 8, ['attachment'])
        try:
            got = {k: prefetcher.get(i, k) for i, k in enumerate(keys)}
        finally:
            prefetcher.close()
        self.assertIsNone(got['A-5'])
        self.assertEqual({k for k, v in got.items() if v}, set(keys) - {'A-5'})
        self.assertLessEqual(prefetcher.stats['search_calls'], 7)   # 1 + bisection, not 8 single calls

    def test_chunks_are_freed_once_consumed(self):
        keys = [f'A-{i}' for i in range(4)]
        prefetcher = BulkFieldPrefetcher(self.client(set(keys)), [(k, ['description']) for k in keys], 2, [])
        try:
            for i, k in enumerate(keys):
                self.assertEqual(prefetcher.get(i, k), {'description': k})
            self.assertEqual(prefetcher.chunks, {})
            self.assertEqual(prefetcher.stats['search_calls'], 2)
        finally:
            prefetcher.close()

    def test_server_error_falls_back_without_bisecting(self):
        client = Mock(spec=CloudClient)
        client.has_field_metadata.return_value = True
        client.search_fields.side_effect = http_error(503)
        keys = ['A-1', 'A-2']
        prefetcher = BulkFieldPrefetcher(client, [(k, ['description']) for k in keys], 2, [])
        try:
            self.assertIsNone(prefetcher.get(0, 'A-1'))
        finally:
            prefetcher.close()
        self.assertEqual(client.search_fields.call_count, 1)


class BulkGroupTests(unittest.TestCase):
    def run_group(self, fake, bulk, fields=FIELDS):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = write_export(root / 'data.html', [source_row()])
            args = make_args(path, root, '--real-run', '--allow-same-field-ids')
            client = fake.install(Mock(spec=CloudClient))
            return process_issue_group(issue_rows(path, fields=fields), args, client, Mock(), root, {}, {},
                                       bulk_fields=bulk)

    def bulk_from(self, fake):
        return {field: fake.state.get(field) for field in (*FIELDS, 'attachment')}

    def test_bulk_values_replace_the_issue_get(self):
        fake = FakeCloud()
        results = self.run_group(fake, self.bulk_from(fake))
        self.assertEqual([r['status'] for r in results], ['SUCCEEDED'] * 3)
        self.assertEqual(fake.reads, [])                 # no GET at all: bulk read + PUT response
        self.assertEqual(fake.puts, [sorted(FIELDS)])

    def test_single_field_issue_also_uses_bulk_values(self):
        fake = FakeCloud()
        results = self.run_group(fake, self.bulk_from(fake), fields=('description',))
        self.assertEqual([r['status'] for r in results], ['SUCCEEDED'])
        self.assertEqual(fake.reads, [])
        self.assertEqual(fake.puts, [['description']])

    def test_stale_index_showing_unchanged_is_rechecked_and_written(self):
        fake = FakeCloud()
        stale = self.bulk_from(fake)
        stale['environment'] = source_to_adf('<b>environment new</b>', Mock())   # index says "already migrated"
        results = self.run_group(fake, stale)                                    # real Cloud value is still None
        self.assertEqual(len(fake.reads), 1)              # one confirming GET for the issue
        self.assertEqual(fake.puts, [sorted(FIELDS)])      # environment is written after all
        self.assertTrue(all(not r['write_skipped'] for r in results))

    def test_confirmed_unchanged_field_is_skipped(self):
        fake = FakeCloud()
        fake.state['environment'] = source_to_adf('<b>environment new</b>', Mock())
        results = self.run_group(fake, self.bulk_from(fake))
        by_field = {r['field']: r for r in results}
        self.assertTrue(by_field['environment']['write_skipped'])
        self.assertEqual(len(fake.reads), 1)
        self.assertEqual(fake.puts, [['customfield_100', 'description']])

    def test_bulk_result_missing_a_field_uses_issue_get(self):
        fake = FakeCloud()
        bulk = self.bulk_from(fake)
        del bulk['customfield_100']
        results = self.run_group(fake, bulk)
        self.assertEqual([r['status'] for r in results], ['SUCCEEDED'] * 3)
        self.assertEqual(len(fake.reads), 1)
        self.assertEqual(fake.puts, [sorted(FIELDS)])


class BulkRunTests(unittest.TestCase):
    def run_file(self, *extra):
        export_rows = [source_row(issue_key=k, field_id=f, field_name=f, content=f'<b>{k} {f}</b>', migration_status='')
                       for k, f in [('A-1', 'description'), ('B-1', 'description'), ('A-1', 'environment'),
                                    ('C-1', 'environment')]]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = write_export(root / 'data.html', export_rows)
            args = build_parser().parse_args(['--input', str(path), '-o', directory, '--real-run',
                                              '--workers', '2', '--bulk-read-size', '2', *extra])
            fakes = {}
            client = Mock(spec=CloudClient)
            client.base_url, client.verify = 'https://cloud.example', True
            client.field_names, client.field_schemas = {}, {}
            client.has_field_metadata.return_value = False

            def fake_for(key):
                return fakes.setdefault(key, FakeCloud())
            client.read_fields.side_effect = lambda key, fields, expand=True: fake_for(key).read(key, fields)
            client.write_fields_returning.side_effect = lambda key, fields: fake_for(key).write(key, fields)
            client.search_fields.side_effect = lambda keys, fields, expand=False: {
                key: {f: fake_for(key).state.get(f) for f in fields} for key in keys}
            with patch('convert_adf.load_field_map', return_value={}), \
                 patch('migration_attachments.source_configs', return_value={}), \
                 patch('migration_attachments.SourceClient', return_value=Mock()), \
                 patch('convert_adf.progress_status'):
                self.assertEqual(run_file_conversion(args, client), 0)
            records = [json.loads(line) for report in root.glob('*/results.jsonl')
                       for line in report.read_text().splitlines()]
            self.perf_records = [json.loads(line) for log in root.glob('*/perf.jsonl')
                                 for line in log.read_text(encoding='utf-8').splitlines()]
            return client, fakes, records

    def test_auto_workers_run_completes_and_logs_tuning(self):
        import auto_tune
        with patch.object(auto_tune, 'AUTO_INTERVAL', 0.0):
            client, fakes, records = self.run_file('--workers', 'auto')
        self.assertEqual(sorted(r['status'] for r in records), ['SUCCEEDED'] * 4)
        tunes = [r for r in self.perf_records if r['type'] == 'tune']
        self.assertTrue(any(t['target'] == 'workers' for t in tunes))
        self.assertTrue(any(t['target'] == 'processes' for t in tunes))

    def test_perf_log_records_each_issue(self):
        import analyze_perf
        self.run_file()
        tasks = [r for r in self.perf_records if r['type'] == 'task']
        self.assertEqual(len(tasks), 3)                                # 3 issues
        self.assertTrue(all('변환 CPU' in task['parts'] for task in tasks))
        self.assertEqual([r['type'] for r in self.perf_records][-1], 'final')
        self.assertIn('작업(이슈) 3건', analyze_perf.summarize(self.perf_records))

    def test_whole_run_uses_bulk_search_instead_of_issue_gets(self):
        client, fakes, records = self.run_file()
        self.assertEqual(sorted(r['status'] for r in records), ['SUCCEEDED'] * 4)
        self.assertEqual(client.search_fields.call_count, 2)          # 3 issues / 2 per search
        self.assertEqual(sum(len(f.reads) for f in fakes.values()), 0)
        self.assertEqual(fakes['A-1'].puts, [['description', 'environment']])

    def test_no_bulk_read_option_uses_issue_gets(self):
        client, fakes, records = self.run_file('--no-bulk-read')
        self.assertEqual(sorted(r['status'] for r in records), ['SUCCEEDED'] * 4)
        client.search_fields.assert_not_called()
        self.assertEqual(len(fakes['A-1'].reads), 1)


if __name__ == '__main__':
    unittest.main()
