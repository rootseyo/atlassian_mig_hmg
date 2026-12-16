import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import restore_step4_backup as restore

CLOUD = 'https://cloud.example'


def adf(text):
    return {'type': 'doc', 'version': 1, 'content': [{'type': 'paragraph', 'content': [{'type': 'text', 'text': text}]}]}


ORIGINAL, STEP4_V1, STEP4_V2 = adf('step4 전 원래 값'), adf('1차 변환'), adf('2차 변환')


class RestoreTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name)
        self.reports = self.root / 'convert_adf_reports'

    def snapshot(self, run, issue, original, written, dry_run=False, cloud=CLOUD, field='description'):
        path = self.reports / run / f'{issue}_{field}_1.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'issue': issue, 'field': field, 'cloud_url': cloud, 'dry_run': dry_run,
                                    'original_fields': {field: original}, 'fields': {field: written}}), encoding='utf-8')

    def client(self, values):
        client = Mock(base_url=CLOUD)
        client.read_fields.side_effect = lambda key, fields, expand=False: {'description': values[key]}
        client.write_fields.side_effect = lambda key, fields: values.__setitem__(key, fields['description'])
        return client

    def run_restore(self, values, *argv):
        args = restore.build_parser().parse_args(['-r', str(self.reports), '-o', str(self.root / 'out'), *argv])
        client = self.client(values)
        return restore.run(args, client), client

    def test_uses_first_real_run_original_and_restores(self):
        self.snapshot('20261201T000000-aaaaaaaa', 'AA-1', ORIGINAL, STEP4_V1, dry_run=True)   # 미리보기는 무시
        self.snapshot('20261202T000000-bbbbbbbb', 'AA-1', ORIGINAL, STEP4_V1)                # 첫 실제 반영
        self.snapshot('20261203T000000-cccccccc', 'AA-1', STEP4_V1, STEP4_V2)                # 재실행 (original=1차 변환)
        values = {'AA-1': STEP4_V2}
        code, client = self.run_restore(values, '--real-run')
        self.assertEqual(code, 0)
        self.assertEqual(values['AA-1'], ORIGINAL)
        backup = next((self.root / 'out').rglob('AA-1_description_before_restore.json'))
        self.assertEqual(json.loads(backup.read_text(encoding='utf-8'))['value'], STEP4_V2)

    def test_preview_does_not_write(self):
        self.snapshot('20261202T000000-bbbbbbbb', 'AA-1', ORIGINAL, STEP4_V1)
        values = {'AA-1': STEP4_V1}
        code, client = self.run_restore(values)
        self.assertEqual(code, 0)
        client.write_fields.assert_not_called()
        self.assertFalse((self.root / 'out').exists())

    def test_edited_after_step4_is_protected_unless_force(self):
        self.snapshot('20261202T000000-bbbbbbbb', 'AA-1', ORIGINAL, STEP4_V1)
        values = {'AA-1': adf('step4 이후 사람이 고친 값')}
        _, client = self.run_restore(values, '--real-run')
        client.write_fields.assert_not_called()
        _, client = self.run_restore(values, '--real-run', '--force')
        self.assertEqual(values['AA-1'], ORIGINAL)

    def test_already_original_other_cloud_and_issue_filter(self):
        self.snapshot('20261202T000000-bbbbbbbb', 'AA-1', ORIGINAL, STEP4_V1)
        self.snapshot('20261202T000000-bbbbbbbb', 'BB-2', ORIGINAL, STEP4_V1)
        self.snapshot('20261202T000000-dddddddd', 'CC-3', ORIGINAL, STEP4_V1, cloud='https://other.example')
        values = {'AA-1': ORIGINAL, 'BB-2': STEP4_V1, 'CC-3': STEP4_V1}
        _, client = self.run_restore(values, '--real-run', 'AA-1')
        client.write_fields.assert_not_called()               # 이미 원래 값
        found, other = restore.load_snapshots(self.reports, 'description', CLOUD)
        self.assertEqual((sorted(found), other), (['AA-1', 'BB-2'], 1))
        code, _ = self.run_restore(values, 'ZZ-9')
        self.assertEqual(code, 1)                              # 스냅숏 없는 이슈

    def test_empty_original_description_is_restored_as_empty(self):
        self.snapshot('20261202T000000-bbbbbbbb', 'AA-1', None, STEP4_V1)
        values = {'AA-1': STEP4_V1}
        code, _ = self.run_restore(values, '--real-run')
        self.assertEqual((code, values['AA-1']), (0, None))


if __name__ == '__main__':
    unittest.main()
