import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import cleanup_workspace as cw


class CleanupWorkspaceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        r = self.root
        for folder in ('convert_adf_reports/20261201T061358-40fa3bd8', 'bak', 'ver1', '__pycache__',
                       'tests/__pycache__', 'venv/lib', '20261201T082029-dd09a00d'):
            (r / folder).mkdir(parents=True)
        for name in ('convert_adf_reports/migration_cache.sqlite3', 'convert_adf_reports/file_checkpoints.json',
                     'convert_adf_reports/20261201T061358-40fa3bd8/a.json', 'results.jsonl', 'perf.jsonl',
                     'ABC-12_description_1.json', 'ATCU-1630.xml', 'x.py.bak', '.DS_Store', 'data.jsonl',
                     'convert_adf.py', 'README.md', '20261125T060259-8e652bf5.zip', 'venv/lib/keep.pyc',
                     'tests/test_a.py', 'bak/old.py'):
            (r / name).write_text('x')
        os.symlink(r / 'README.md', r / 'link.md')
        self.outside = tempfile.TemporaryDirectory()
        (Path(self.outside.name) / 'results.jsonl').write_text('keep')
        os.symlink(self.outside.name, r / 'linked_dir')

    def tearDown(self):
        self.tmp.cleanup()
        self.outside.cleanup()

    def names(self, found, kind):
        return sorted(str(p.relative_to(self.root)) for p in found[kind])

    def test_categories(self):
        found = cw.find_targets(self.root)
        self.assertEqual(self.names(found, '1'), ['20261125T060259-8e652bf5.zip', '20261201T082029-dd09a00d',
                                                  'convert_adf_reports/20261201T061358-40fa3bd8',
                                                  'perf.jsonl', 'results.jsonl'])
        self.assertEqual(self.names(found, '2'), ['ABC-12_description_1.json', 'ATCU-1630.xml'])
        self.assertEqual(self.names(found, '3'), ['bak', 'ver1', 'x.py.bak'])
        self.assertEqual(self.names(found, '4'), ['.DS_Store', '__pycache__'])  # tests/, venv/ 제외
        self.assertEqual(self.names(found, '5'), ['convert_adf_reports/file_checkpoints.json',
                                                  'convert_adf_reports/migration_cache.sqlite3'])
        self.assertEqual(self.names(found, '6'), ['data.jsonl'])

    def test_list_only_without_yes(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cw.main(['--root', str(self.root)]), 0)
        self.assertTrue((self.root / 'results.jsonl').exists())

    def test_delete_default_types_keeps_code_resume_data_and_links(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cw.main(['--root', str(self.root), '--yes']), 0)
        r = self.root
        for gone in ('results.jsonl', 'bak', 'ver1', 'ABC-12_description_1.json', '__pycache__',
                     'convert_adf_reports/20261201T061358-40fa3bd8', '20261125T060259-8e652bf5.zip'):
            self.assertFalse((r / gone).exists(), gone)
        for kept in ('convert_adf.py', 'README.md', 'data.jsonl', 'convert_adf_reports/migration_cache.sqlite3',
                     'tests/test_a.py', 'tests/__pycache__', 'venv/lib/keep.pyc'):
            self.assertTrue((r / kept).exists(), kept)
        self.assertTrue((r / 'link.md').is_symlink())
        self.assertTrue((Path(self.outside.name) / 'results.jsonl').exists())

    def test_invalid_types(self):
        with self.assertRaises(SystemExit), redirect_stdout(io.StringIO()), \
                unittest.mock.patch('sys.stderr', io.StringIO()):
            cw.main(['--root', str(self.root), '--types', '9'])


import unittest.mock  # noqa: E402

if __name__ == '__main__':
    unittest.main()
