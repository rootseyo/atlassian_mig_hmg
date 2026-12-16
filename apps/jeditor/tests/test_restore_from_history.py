import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import restore_from_history as restore

ME, OTHER = 'acc-migration', 'acc-person'


def change(created, author, before, after):
    return {'created': created, 'author': {'accountId': author, 'displayName': author},
            'items': [{'field': 'description', 'fieldId': 'description', 'fromString': before, 'toString': after}]}


class FakeClient:
    """changelog/myself GET, v2 PUT, v3 read_fields 만 흉내 낸다."""
    base_url = 'https://cloud.example'

    def __init__(self, histories):
        self.histories, self.puts = histories, []

    def request(self, method, path, params=None, json=None):
        response = Mock()
        if method == 'PUT':
            self.puts.append((path, json))
        elif path.endswith('/myself'):
            response.json.return_value = {'accountId': ME}
        else:
            key = path.split('/issue/')[1].split('/')[0]
            response.json.return_value = {'values': self.histories[key], 'isLast': True}
        return response

    def read_fields(self, issue, fields, expand=False):
        return {'description': {'type': 'doc', 'version': 1, 'content': []}}

    def search_keys(self, jql):
        return iter(self.histories)


class HistoryRestoreTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.out = Path(self.dir.name) / 'out'

    def run_restore(self, histories, *argv):
        client = FakeClient(histories)
        args = restore.build_parser().parse_args(['-o', str(self.out), *argv])
        return restore.run(args, client), client

    def test_restores_value_before_first_step4_change_via_v2_wiki(self):
        histories = {'AA-1': [change('2026-11-01T10:00', OTHER, None, 'h1. 원본 *굵게*'),        # JCMA 이후 사람 수정
                              change('2026-12-01T10:00', ME, 'h1. 원본 *굵게*', '1차 변환'),     # step4 1차
                              change('2026-12-02T10:00', ME, '1차 변환', '2차 변환')]}           # step4 2차
        code, client = self.run_restore(histories, 'AA-1', '--real-run')
        self.assertEqual(code, 0)
        self.assertEqual(client.puts, [('/rest/api/2/issue/AA-1', {'fields': {'description': 'h1. 원본 *굵게*'}})])
        self.assertTrue(next(self.out.rglob('AA-1_description_before_restore.json')).is_file())
        self.assertEqual(next(self.out.rglob('preview/AA-1_description.txt')).read_text(encoding='utf-8'), 'h1. 원본 *굵게*')

    def test_preview_writes_nothing_to_cloud(self):
        histories = {'AA-1': [change('2026-12-01T10:00', ME, '원본', '변환')]}
        code, client = self.run_restore(histories, 'AA-1')
        self.assertEqual((code, client.puts), (0, []))
        self.assertTrue(next(self.out.rglob('preview/AA-1_description.txt')).is_file())

    def test_human_edit_after_step4_is_protected_unless_force(self):
        histories = {'AA-1': [change('2026-12-01T10:00', ME, '원본', '변환'),
                              change('2026-12-02T09:00', OTHER, '변환', '사람이 고침')]}
        _, client = self.run_restore(histories, 'AA-1', '--real-run')
        self.assertEqual(client.puts, [])
        _, client = self.run_restore(histories, 'AA-1', '--real-run', '--force')
        self.assertEqual(client.puts[0][1], {'fields': {'description': '원본'}})

    def test_skip_without_step4_change_or_before_since_and_empty_original(self):
        histories = {'AA-1': [change('2026-11-01T10:00', OTHER, 'a', 'b')],
                     'BB-2': [change('2026-11-20T10:00', ME, '오래된 내 수정 이전', 'x')],
                     'CC-3': [change('2026-12-01T10:00', ME, None, '변환')]}
        _, client = self.run_restore(histories, '--jql', 'project in (AA,BB,CC)', '--since', '2026-12-01', '--real-run')
        self.assertEqual(client.puts, [('/rest/api/2/issue/CC-3', {'fields': {'description': None}})])


if __name__ == '__main__':
    unittest.main()
