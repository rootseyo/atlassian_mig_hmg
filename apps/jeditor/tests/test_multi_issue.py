import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import convert_adf
from convert_adf import build_parser, normalize_args, split_issue_keys
from export_data import read_export
from export_helpers import source_row, write_export


class MultiIssueArgsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.input = Path(self.tmp.name) / 'data.html'
        write_export(self.input, [source_row(issue_key=key) for key in ('ABC-1', 'ABC-2', 'XYZ-3', 'ABC-10')])

    def tearDown(self):
        self.tmp.cleanup()

    def parse(self, *argv):
        parser = build_parser()
        return normalize_args(parser.parse_args([*argv, '--input', str(self.input)]), parser)

    def test_split_keys(self):
        self.assertEqual(split_issue_keys('abc-1, ABC-2  xyz-3;ABC-4'), ['ABC-1', 'ABC-2', 'XYZ-3', 'ABC-4'])

    def test_issue_option_accepts_comma_list(self):
        args = self.parse('--issue', 'abc-1,XYZ-3,ABC-1')
        self.assertEqual(args.issues, ['ABC-1', 'XYZ-3'])
        self.assertEqual(args.issue, 'ABC-1,XYZ-3')

    def test_positional_keys(self):
        args = self.parse('ABC-1', 'XYZ-3')
        self.assertEqual(args.issues, ['ABC-1', 'XYZ-3'])
        self.assertTrue(args.real_run)  # 이슈 번호만 주면 SANDBOX 실제 반영 (기존 단건과 동일)

    def test_target_issue_needs_single_issue(self):
        with self.assertRaises(SystemExit), redirect_stdout(io.StringIO()), patch('sys.stderr', io.StringIO()):
            self.parse('--issue', 'ABC-1,ABC-2', '--target-issue', 'ABC-9')

    def test_read_export_many_keys_html(self):
        rows = list(read_export(self.input, ['ABC-1', 'XYZ-3']))
        self.assertEqual([row['issue_key'] for row in rows], ['ABC-1', 'XYZ-3'])  # ABC-10 은 제외

    def test_read_export_many_keys_jsonl_single_pass(self):
        import json
        path = Path(self.tmp.name) / 'data.jsonl'
        path.write_text('\n'.join(json.dumps(source_row(issue_key=key), ensure_ascii=False)
                                  for key in ('ABC-1', 'ABC-2', 'XYZ-3', 'ABC-10')) + '\n', encoding='utf-8')
        rows = list(read_export(path, ['ABC-1', 'XYZ-3']))
        self.assertEqual([row['issue_key'] for row in rows], ['ABC-1', 'XYZ-3'])

    def test_runs_each_issue_and_skips_missing(self):
        args = self.parse('--issue', 'ABC-2,NOPE-1,XYZ-3', '--dry-run')
        args.output_dir = str(Path(self.tmp.name) / 'out')
        rows = convert_adf.collect_issue_rows(args)
        self.assertEqual(rows['NOPE-1'], [])
        seen = []

        def fake_run(run_args, client):
            seen.append((run_args.issue, [row['issue_key'] for row in run_args._single_issue_rows]))
            return 0

        with patch.object(convert_adf, 'run_file_conversion', fake_run), redirect_stdout(io.StringIO()) as out:
            code = convert_adf.run_issue_list(args, Mock(), rows)
        self.assertEqual(code, 0)
        self.assertEqual(seen, [('ABC-2', ['ABC-2']), ('XYZ-3', ['XYZ-3'])])
        self.assertIn('NOPE-1: 입력 파일에 없음', out.getvalue())


if __name__ == '__main__':
    unittest.main()
