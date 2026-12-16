"""실행 간 캐시: 원본이 같고 이전에 성공한 항목은 Cloud 조회 없이 건너뛴다."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import migration_cache
from convert_adf import CloudClient, build_parser, run_file_conversion
from export_helpers import write_export, source_row
from test_issue_batching import FakeCloud


class RunTwiceTests(unittest.TestCase):
    def run_file(self, directory, rows, *extra):
        root = Path(directory)
        path = write_export(root / 'data.html', rows)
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
             patch('convert_adf.progress_status'), patch('builtins.print'):
            run_file_conversion(args, client)
        records = [json.loads(line) for report in sorted(root.glob('*/results.jsonl'), key=lambda p: p.stat().st_mtime)[-1:]
                   for line in report.read_text(encoding='utf-8').splitlines()]
        return client, records

    def rows(self, text='new'):
        return [source_row(issue_key=k, field_id=f, field_name=f, content=f'<b>{k} {f} {text}</b>', migration_status='')
                for k, f in [('A-1', 'description'), ('B-1', 'description'), ('A-1', 'environment')]]

    def test_second_run_skips_without_cloud_calls_and_changed_source_is_redone(self):
        with tempfile.TemporaryDirectory() as directory:
            _, first = self.run_file(directory, self.rows())
            self.assertEqual(sorted(r['status'] for r in first), ['SUCCEEDED'] * 3)
            self.assertTrue((Path(directory) / migration_cache.FILENAME).is_file())

            client, second = self.run_file(directory, self.rows())
            self.assertEqual([r['status'] for r in second], ['RESUMED'] * 3)
            self.assertIn('캐시', second[0]['reason'])
            client.write_fields_returning.assert_not_called()
            client.read_fields.assert_not_called()

            changed = self.rows()
            changed[1]['content'] = '<b>B-1 바뀐 원본</b>'                 # 데이터를 다시 뽑았더니 내용이 다름
            client, third = self.run_file(directory, changed)
            by_issue = {(r['issue'], r['field']): r['status'] for r in third}
            self.assertEqual(by_issue[('B-1', 'description')], 'SUCCEEDED')
            self.assertEqual(by_issue[('A-1', 'description')], 'RESUMED')

    def test_no_cache_option_and_other_cloud_site(self):
        with tempfile.TemporaryDirectory() as directory:
            self.run_file(directory, self.rows())
            _, again = self.run_file(directory, self.rows(), '--no-cache')
            self.assertNotIn('RESUMED', [r['status'] for r in again])
        cache = migration_cache.MigrationCache(Path(tempfile.mkdtemp()) / 'c.sqlite3', 'v1')
        try:
            stg = cache.done_key('https://stg.atlassian.net', 'A-1', 'description', 'description', None, 'x')
            ops = cache.done_key('https://ops.atlassian.net', 'A-1', 'description', 'description', None, 'x')
            self.assertNotEqual(stg, ops)                                   # 스테이징/운영은 따로 기록
            cache.mark_done(stg, 'SUCCEEDED')
            self.assertTrue(cache.is_done(stg))
            self.assertFalse(cache.is_done(ops))
        finally:
            cache.close()

    def test_converter_change_invalidates(self):
        self.assertEqual(migration_cache.converter_version('4.0.1'), migration_cache.converter_version('4.0.1'))
        self.assertNotEqual(migration_cache.converter_version('4.0.1'), migration_cache.converter_version('4.0.2'))


class AttachmentInfoCacheTests(unittest.TestCase):
    def test_media_uuid_is_reused_across_runs(self):
        from migration_attachments import AttachmentMigrator
        uuid = '0b7e4d32-6a51-4e8f-9a3d-2f7c1e5b9a10'
        with tempfile.TemporaryDirectory() as directory:
            cache = migration_cache.MigrationCache(Path(directory) / 'c.sqlite3', 'v1')
            try:
                with patch.object(migration_cache, 'ACTIVE', cache):
                    cloud = Mock(base_url='https://cloud.example')
                    cloud.request.return_value = Mock(headers={'Location': f'https://api.media.atlassian.com/file/{uuid}/binary'})
                    first = AttachmentMigrator(cloud, Mock(), 'A-1', [], dry_run=False)
                    self.assertEqual(first._resolve_uuid({'id': '55'}), uuid)
                    self.assertEqual(cloud.request.call_count, 1)
                    later = AttachmentMigrator(cloud, Mock(), 'A-1', [], dry_run=False)   # 다음 실행
                    self.assertEqual(later._resolve_uuid({'id': '55'}), uuid)
                    self.assertEqual(cloud.request.call_count, 1)                       # HTTP 다시 안 함
            finally:
                cache.close()


if __name__ == '__main__':
    unittest.main()
