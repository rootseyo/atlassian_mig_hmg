"""Test environment only: python -m unittest discover -s tests -p test_step5_create_screen_policy.py"""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from default_value_policy import Policy, read_snapshot, save_snapshot


class Step5CreateScreenPolicyTests(unittest.TestCase):
    def snapshot(self, field='customfield_1'):
        return dict(schema_version=1, complete=True, environment='ops', captured_at='test',
            checked_projects=['ATCU'], issue_type_ids=['1', '2'], default_layout_ids=['10'],
            defaults=[dict(project_key='ATCU', field_id='customfield_1', field_configuration_id=11,
                default_value_id=None, issue_type_id=None, context_id=12, context_scope='Project')],
            renderer_schemes=[dict(project_key='ATCU', scheme_id=None)],
            renderer_items=[dict(layout_id=10, field_id='customfield_1', renderer='jeditor-renderer')],
            create_screen_inventory_version=3, create_screen_checked_projects=['ATCU'],
            create_screen_items=[dict(project_key='ATCU', screen_scheme_id=20, route_id=21,
                issue_type_id=None, screen_id=30, screen_name='Create', tab_name='Main', field_id=field)])

    def record(self, field='customfield_1', types=None):
        return dict(project='ATCU', is_migration_target=True,
            settings_validation={'normalized': {'autofill_fields': [field], 'autofill_types': types or ['1']}})

    def test_empty_default_does_not_prove_screen_placement(self):
        data = self.snapshot(field='customfield_9')
        record = self.record()
        Policy(data).apply([record])
        self.assertFalse(record['is_migration_target'])
        self.assertEqual(record['migration_status'], 'EXCLUDED_NOT_ON_CREATE_SCREEN')
        self.assertIn('customfield_1 / 이슈 유형 1', record['verification_msg'])

    def test_explicit_route_overrides_default_screen(self):
        data = self.snapshot()
        data['create_screen_items'].append(dict(project_key='ATCU', screen_scheme_id=20,
            route_id=22, issue_type_id=1, screen_id=31, field_id='customfield_9'))
        self.assertEqual(Policy(data).evaluate(self.record())['status'], 'NOT_ON_CREATE_SCREEN')
        self.assertEqual(Policy(data).evaluate(self.record(types=['2']))['status'], 'PASS')

    def test_all_types_requires_every_type_and_every_field(self):
        data = self.snapshot()
        data['create_screen_items'].append(dict(project_key='ATCU', screen_scheme_id=20,
            route_id=22, issue_type_id='2', screen_id=31, field_id='customfield_9'))
        self.assertEqual(Policy(data).evaluate(self.record(types=['ALL']))['status'], 'NOT_ON_CREATE_SCREEN')

    def test_missing_failed_and_old_inventory_do_not_pass(self):
        for change in ({'create_screen_inventory_version': 2}, {'create_screen_checked_projects': []},
                       {'create_screen_items': []}):
            data = self.snapshot()
            data.update(change)
            self.assertEqual(Policy(data).evaluate(self.record())['status'], 'UNKNOWN_CREATE_SCREEN')

    def test_system_field_uses_screen_inventory_without_custom_default_context(self):
        data = self.snapshot(field='description')
        data['renderer_items'][0]['field_id'] = 'description'
        result = Policy(data).evaluate(self.record(field='description'))
        self.assertEqual(result['status'], 'PASS')
        self.assertEqual(result['checks'][0]['create_screen_name'], 'Create')

    def test_roundtrip_json_and_jsonl_keep_inventory_and_project_filter(self):
        with tempfile.TemporaryDirectory() as folder:
            for fmt in ('json', 'jsonl'):
                data = self.snapshot()
                other = deepcopy(data['create_screen_items'][0])
                other['project_key'] = 'OTHER'
                # Large array also covers the JSON streaming writer path.
                data['create_screen_items'].extend([other] * 51)
                path = Path(folder) / ('snapshot.' + fmt)
                save_snapshot(path, data, format=fmt)
                loaded = read_snapshot(path, target_projects=['ATCU'])
                self.assertEqual(len(loaded['create_screen_items']), 1)
                self.assertEqual(Policy(loaded).evaluate(self.record())['status'], 'PASS')

    def test_empty_inventory_survives_jsonl_and_stays_unknown(self):
        data = self.snapshot()
        data['create_screen_items'] = []
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'snapshot.jsonl'
            save_snapshot(path, data, format='jsonl')
            loaded = read_snapshot(path)
            self.assertEqual(loaded['create_screen_items'], [])
            self.assertEqual(Policy(loaded).evaluate(self.record())['status'], 'UNKNOWN_CREATE_SCREEN')
