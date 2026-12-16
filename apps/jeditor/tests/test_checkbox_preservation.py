"""Test environment: python -m unittest discover -s tests -p test_checkbox_preservation.py"""
import unittest

from html_checkbox import checkbox_inputs_to_symbols
from migration_content import source_to_adf
from step5_check_jeditor_templates_sql import clean_template_content_html, simple_html_to_adf


def walk(node):
    yield node
    for child in node.get('content', []):
        yield from walk(child)


class CheckboxPreservationTests(unittest.TestCase):
    def test_boolean_checked_and_tag_spellings(self):
        source = '<INPUT TYPE="CHECKBOX">TA<input type=checkbox checked />견적<input type="checkbox" checked="false">검토'
        self.assertEqual(checkbox_inputs_to_symbols(source), '• TA• 견적• 검토')

    def test_literal_markup_and_non_checkbox_inputs_are_unchanged(self):
        source = '<script>const s = "<input type=checkbox>";</script>&lt;input type=checkbox&gt;<input type="text" value="x">'
        self.assertEqual(checkbox_inputs_to_symbols(source), source)

    def test_hidden_checkbox_does_not_become_visible(self):
        self.assertEqual(checkbox_inputs_to_symbols('<input type=checkbox hidden><input type=checkbox style="display:none">'), '')

    def test_step5_preview_retains_symbols_and_table(self):
        cleaned = clean_template_content_html('<table><tr><td><b><input type="checkbox"/>TA</b></td><td><input type="checkbox" checked>견적</td></tr></table>')
        self.assertIn('<table>', cleaned)
        self.assertIn('• TA', cleaned)
        self.assertIn('• 견적', cleaned)
        self.assertNotIn('<input', cleaned)

    def test_adf_preserves_checkbox_state_inside_table_cells(self):
        source = '<table><tr><td><input type="checkbox">TA</td><td><input type="checkbox" checked>견적</td></tr></table>'
        def attachment(*args, **kwargs):
            self.fail('Checkbox must not become an attachment')
        doc = source_to_adf(source, attachment)
        table = next(n for n in walk(doc) if n['type'] == 'table')
        cells = table['content'][0]['content']
        text = lambda cell: ''.join(n.get('text', '') for n in walk(cell))
        self.assertIn('•', text(cells[0]))
        self.assertIn('•', text(cells[1]))
        fallback_text = ''.join(n.get('text', '') for n in walk(simple_html_to_adf(source)))
        self.assertIn('•', fallback_text)
