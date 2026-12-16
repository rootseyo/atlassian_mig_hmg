"""Run in the test environment: python -m unittest discover -s tests -p test_create_screen_selection.py"""
import unittest

from default_value_policy import annotate_create_screen, is_create_screen_target_row


class CreateScreenSelectionTests(unittest.TestCase):
    def screen(self, issue_type=None, field='customfield_1', route=1, screen=10):
        return dict(screen_scheme_id=100, route_id=route, issue_type_id=issue_type,
                    screen_id=screen, field_id=field, screen_name='Create', tab_name='Main')

    def check(self, screens, issue_type='2', ok=True):
        row = dict(field_id='customfield_1', issue_type_id=issue_type)
        annotate_create_screen(row, screens, ok)
        return row

    def test_explicit_type_overrides_default_even_when_field_is_absent(self):
        row = self.check([self.screen(), self.screen(2, 'customfield_9', route=2)])
        self.assertIs(row['on_create_screen'], False)
        self.assertFalse(is_create_screen_target_row(row))

    def test_default_used_when_no_explicit_type_exists(self):
        row = self.check([self.screen()])
        self.assertTrue(is_create_screen_target_row(row))

    def test_numeric_issue_type_matches_string_context(self):
        self.assertTrue(is_create_screen_target_row(self.check([self.screen(2)])))

    def test_empty_screen_is_absent_but_query_failure_is_unknown(self):
        self.assertIs(self.check([self.screen(field=None)])['on_create_screen'], False)
        self.assertIsNone(self.check([], ok=False)['on_create_screen'])
        self.assertIsNone(self.check([self.screen(screen=None)])['on_create_screen'])

    def test_all_types_partial_placement_is_not_confirmed(self):
        row = self.check([self.screen(), self.screen(2, 'customfield_9', route=2)], '-1')
        self.assertIsNone(row['on_create_screen'])
        self.assertFalse(is_create_screen_target_row(row))

    def test_ambiguous_route_is_unknown(self):
        self.assertIsNone(self.check([self.screen(2), self.screen(2, route=2)])['on_create_screen'])

    def test_old_snapshot_is_not_treated_as_rechecked(self):
        self.assertFalse(is_create_screen_target_row({'on_create_screen': True}))
        # Version 2 selected Edit(operation=1) instead of Create(operation=0).
        self.assertFalse(is_create_screen_target_row({'on_create_screen': True, 'create_screen_check_version': 2}))
