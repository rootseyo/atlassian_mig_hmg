"""Issue-level batching: one GET + one PUT per target issue, with safe per-field fallback."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import convert_adf
from convert_adf import CloudClient, build_parser, normalize_args, process_issue_group, run_file_conversion
from export_data import ExportRowReader, index_export, read_export
from export_helpers import write_export, source_row

FIELDS = ('description', 'environment', 'customfield_100')


class FakeCloud:
    """Stateful stand-in for CloudClient: saved values come back on read/returnIssue."""

    def __init__(self, fail_combined=False):
        self.state = {f: None for f in FIELDS}
        self.state['attachment'] = []
        self.reads, self.puts = [], []
        self.fail_combined = fail_combined

    def install(self, client):
        client.base_url = 'https://cloud.example'
        client.field_names, client.field_schemas = {}, {}
        client.has_field_metadata.return_value = False
        client.read_fields.side_effect = self.read
        client.write_fields_returning.side_effect = self.write
        client.write_fields.side_effect = lambda key, fields: self.write(key, fields)[0]
        return client

    def read(self, key, fields, expand=True):
        self.reads.append(list(fields))
        return {f: self.state.get(f) for f in fields}

    def write(self, key, fields):
        self.puts.append(sorted(fields))
        if self.fail_combined and len(fields) > 1:
            raise RuntimeError('Jira PUT failed: HTTP 400')
        self.state.update(fields)
        return 200, dict(fields)


def make_args(path, root, *extra):
    parser = build_parser()
    return normalize_args(parser.parse_args(['--input', str(path), '--output-dir', str(root), *extra]), parser)


def issue_rows(path, key='A-1', fields=FIELDS):
    return [{**source_row(issue_key=key, field_id=f, field_name=f, content=f'<b>{f} new</b>'),
             'offset': i, 'source_file': str(path)} for i, f in enumerate(fields)]


class ProcessIssueGroupTests(unittest.TestCase):
    def run_group(self, fake, *extra, rows=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = write_export(root / 'data.html', [source_row()])
            args = make_args(path, root, '--real-run', '--allow-same-field-ids', *extra)
            client = fake.install(Mock(spec=CloudClient))
            results = process_issue_group(rows or issue_rows(path), args, client, Mock(), root, {}, {})
            return client, results

    def test_one_get_and_one_put_for_all_fields_of_an_issue(self):
        fake = FakeCloud()
        _, results = self.run_group(fake)
        self.assertEqual([r['status'] for r in results], ['SUCCEEDED'] * 3)
        self.assertTrue(all(r['verified'] for r in results))
        self.assertEqual(len(fake.reads), 1)                     # one issue-level GET, no readback GETs
        self.assertEqual(fake.puts, [sorted(FIELDS)])           # one combined PUT

    def test_combined_put_failure_falls_back_to_per_field_puts(self):
        fake = FakeCloud(fail_combined=True)
        _, results = self.run_group(fake)
        self.assertEqual([r['status'] for r in results], ['SUCCEEDED'] * 3)
        self.assertEqual(fake.puts[0], sorted(FIELDS))
        self.assertEqual(sorted(fake.puts[1:]), [[f] for f in sorted(FIELDS)])

    def test_unchanged_field_is_left_out_of_the_put(self):
        fake = FakeCloud()
        with tempfile.TemporaryDirectory() as directory:
            from migration_content import source_to_adf
            fake.state['environment'] = source_to_adf('<b>environment new</b>', Mock())
        _, results = self.run_group(fake)
        self.assertEqual(fake.puts, [['customfield_100', 'description']])
        by_field = {r['field']: r for r in results}
        self.assertTrue(by_field['environment']['write_skipped'])

    def test_oversized_field_is_saved_separately(self):
        fake = FakeCloud()
        with patch('convert_adf._ADF_FIELD_CHAR_LIMIT', 10):     # every document is "too large"
            _, results = self.run_group(fake)
        self.assertEqual([r['status'] for r in results], ['SUCCEEDED'] * 3)
        self.assertEqual(sorted(fake.puts), [[f] for f in sorted(FIELDS)])

    def test_duplicate_target_field_keeps_input_order(self):
        fake = FakeCloud()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'data.html'
            rows = [{**source_row(issue_key='A-1', field_id='description', content=text),
                     'offset': i, 'source_file': str(path)}
                    for i, text in enumerate(['<b>first</b>', '<b>second</b>'])]
        _, results = self.run_group(fake, rows=rows)
        self.assertEqual([r['status'] for r in results], ['SUCCEEDED'] * 2)
        self.assertEqual(len(fake.puts), 2)
        saved = fake.state['description']['content'][0]['content'][0]['text']
        self.assertEqual(saved, 'second')

    def test_no_batch_option_uses_one_get_and_put_per_field(self):
        fake = FakeCloud()
        _, results = self.run_group(fake, '--no-batch')
        self.assertEqual([r['status'] for r in results], ['SUCCEEDED'] * 3)
        self.assertEqual(len(fake.puts), 3)
        self.assertEqual(len(fake.reads), 3)

    def test_issue_read_failure_records_each_field_separately(self):
        fake = FakeCloud()
        reads = {'n': 0}

        def flaky(key, fields, expand=True):
            reads['n'] += 1
            if reads['n'] == 1:
                raise RuntimeError('Jira GET failed: HTTP 503')
            return fake.read(key, fields)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = write_export(root / 'data.html', [source_row()])
            args = make_args(path, root, '--real-run', '--allow-same-field-ids')
            client = fake.install(Mock(spec=CloudClient))
            client.read_fields.side_effect = flaky
            results = process_issue_group(issue_rows(path), args, client, Mock(), root, {}, {})
        self.assertEqual([r['status'] for r in results], ['SUCCEEDED'] * 3)


class BatchedRunTests(unittest.TestCase):
    def test_active_issue_manager_survives_eviction(self):
        """A full manager cache must not evict an in-flight issue (duplicate attachment uploads)."""
        fake = FakeCloud()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = write_export(root / 'data.html', [source_row()])
            args = make_args(path, root, '--real-run', '--allow-same-field-ids')
            client = fake.install(Mock(spec=CloudClient))
            managers = {f'X-{i}': Mock(actions=[]) for i in range(256)}
            # Every cached manager belongs to a running issue, as with many workers.
            active = {f'X-{i}:1필드' for i in range(256)}
            lock = threading.Lock()
            real = convert_adf.process_export_row
            seen, other = [], iter(range(100))

            def interleaved(row, *a, **kw):
                result = real(row, *a, **kw)
                seen.append(id(managers.get('A-1')))
                # Another worker starts a new issue between A-1's fields.
                b_row = {**row, 'issue_key': f'B-{next(other)}', 'field_id': 'description'}
                real(b_row, args, client, Mock(), root, {}, managers, lock, active)
                return result

            with patch('convert_adf.process_export_row', side_effect=interleaved):
                active.add('A-1:3필드')
                original = convert_adf.process_issue_group
                results = original(issue_rows(path), args, client, Mock(), root, {}, managers, lock, active)
            self.assertEqual([r['status'] for r in results], ['SUCCEEDED'] * 3)
            self.assertEqual(len(set(seen)), 1)   # same AttachmentMigrator for every field of A-1

    def test_batch_worker_label_keeps_issue_prefix(self):
        """process_export_row's eviction treats an issue as active via the '<issue>:' prefix."""
        import inspect
        source = inspect.getsource(convert_adf.run_file_conversion)
        self.assertIn("label = f'{target}:", source)

    def test_non_contiguous_rows_of_one_issue_are_saved_together(self):
        export_rows = [source_row(issue_key=k, field_id=f, field_name=f, content=f'<b>{k} {f}</b>', migration_status='')
                       for k, f in [('A-1', 'description'), ('B-1', 'description'), ('A-1', 'environment')]]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = write_export(root / 'data.html', export_rows)
            args = build_parser().parse_args(['--input', str(path), '-o', directory, '--real-run', '--workers', '2'])
            fakes = {}
            client = Mock(spec=CloudClient)
            client.base_url, client.verify = 'https://cloud.example', True
            client.field_names, client.field_schemas = {}, {}
            client.has_field_metadata.return_value = False

            def fake_for(key):
                return fakes.setdefault(key, FakeCloud())
            client.read_fields.side_effect = lambda key, fields, expand=True: fake_for(key).read(key, fields)
            client.write_fields_returning.side_effect = lambda key, fields: fake_for(key).write(key, fields)
            with patch('convert_adf.load_field_map', return_value={}), \
                 patch('migration_attachments.source_configs', return_value={}), \
                 patch('migration_attachments.SourceClient', return_value=Mock()), \
                 patch('convert_adf.progress_status'):
                self.assertEqual(run_file_conversion(args, client), 0)
            self.assertEqual(fakes['A-1'].puts, [['description', 'environment']])
            self.assertEqual(len(fakes['A-1'].reads), 1)
            self.assertEqual(fakes['B-1'].puts, [['description']])
            records = [json.loads(line) for report in root.glob('*/results.jsonl')
                       for line in report.read_text().splitlines()]
            self.assertEqual(sorted(r['status'] for r in records), ['SUCCEEDED'] * 3)
            checkpoint = json.loads((root / 'file_checkpoints.json').read_text())
            identities = {key for context in checkpoint['contexts'].values() for key in context}
            self.assertEqual(len(identities), 3)


class ExportRowReaderTests(unittest.TestCase):
    def check(self, path):
        expected = list(read_export(path))
        indexed = list(index_export(path))
        self.assertTrue(all(row['content'] is None for row in indexed))
        with ExportRowReader(path) as reader:
            for row, light in zip(expected, indexed):
                self.assertEqual(reader.read(light['offset']), row)

    def test_html_rows_by_offset(self):
        with tempfile.TemporaryDirectory() as directory:
            rows = [source_row(issue_key=f'A-{i}', content=f'<p>본문 {i}</p>\nline') for i in range(3)]
            self.check(write_export(Path(directory) / 'data.html', rows))

    def test_jsonl_rows_by_offset(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'data.jsonl'
            rows = [source_row(issue_key=f'A-{i}', content=f'<p>본문 {i}</p>') for i in range(3)]
            path.write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows), encoding='utf-8')
            self.check(path)


if __name__ == '__main__':
    unittest.main()
