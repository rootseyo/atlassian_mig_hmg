"""Regressions for real-run failure categories (ragged tables, '>' lines, nested list items, missing source files)."""
import unittest
from unittest.mock import Mock, patch

from adf_validation import validate_adf_document
from migration_attachments import AttachmentMigrator, SourceAttachmentMissing, SourceClient
from migration_content import repair_adf, source_to_adf


def convert(html, calls=None):
    def attachment(ref, **kwargs):
        if calls is not None:
            calls.append(ref)
        return {'type': 'paragraph', 'content': [{'type': 'text', 'text': 'F'}]}
    warnings = []
    doc = source_to_adf(html, attachment, warnings)
    validate_adf_document(doc, issue_key='X-1', field_id='description', require_media_uuid=False)
    return doc, warnings


def cells(doc):
    return [[(c.get('attrs') or {}) for c in row['content']] for row in doc['content'][0]['content']]


class AdfRepairTests(unittest.TestCase):
    def test_line_with_only_gt_stays_text(self):
        doc, _ = convert('<table><tr><td>&lt;Button<br>isIconOnly<br>&gt;<br>&lt;/Button&gt;</td></tr></table>')
        texts = [n['content'][0]['text'] for n in doc['content'][0]['content'][0]['content'][0]['content']
                 if n['type'] == 'paragraph' and n['content']]
        self.assertIn('>', texts)

    def test_list_item_starting_with_sub_list_gets_paragraph(self):
        doc, _ = convert('<p>1.<br>&nbsp;&nbsp;&nbsp;1. sub</p>')
        self.assertEqual(doc['content'][0]['content'][0]['content'][0]['type'], 'paragraph')

    def test_single_cell_title_row_spans_full_width(self):
        doc, warnings = convert('<table><tr><td>T</td></tr><tr><td>a</td><td>b</td><td>c</td></tr></table>')
        self.assertEqual(cells(doc)[0], [{'colspan': 3}])
        self.assertTrue(any('Ragged table' in w for w in warnings))

    def test_short_row_padded(self):
        doc, _ = convert('<table><tr><td>a</td><td>b</td><td>c</td></tr><tr><td>d</td><td>e</td></tr></table>')
        self.assertEqual(len(cells(doc)[1]), 3)

    def test_rowspan_past_last_row_is_cut(self):
        doc, _ = convert('<table><tr><td rowspan="3">a</td><td>b</td></tr><tr><td>c</td></tr></table>')
        self.assertEqual(cells(doc)[0][0], {'rowspan': 2})

    def test_gap_left_by_rowspan_from_above_is_filled(self):
        convert('<table><tr><td>a</td><td>b</td><td>c</td><td rowspan="2">x</td></tr><tr><td>d</td></tr></table>')

    def test_valid_table_untouched(self):
        doc, warnings = convert('<table><tr><td colspan="2">a</td></tr><tr><td>b</td><td>c</td></tr></table>')
        self.assertEqual(cells(doc)[0], [{'colspan': 2}])
        self.assertFalse(any('Ragged table' in w for w in warnings))

    def test_empty_blockquote_dropped(self):
        doc = {'type': 'doc', 'version': 1, 'content': [
            {'type': 'blockquote', 'content': []},
            {'type': 'table', 'content': [{'type': 'tableRow', 'content': [
                {'type': 'tableCell', 'content': [{'type': 'blockquote', 'content': []}]}]}]}]}
        repair_adf(doc)
        validate_adf_document(doc, issue_key='X-1', field_id='description', require_media_uuid=False)
        self.assertEqual(doc['content'][0]['type'], 'table')

    def test_attachment_link_in_cell_less_table_is_migrated(self):
        calls = []
        convert('<table><tr><a href="/secure/attachment/1/a.zip">a.zip</a></tr></table>', calls)
        self.assertEqual(calls, ['/secure/attachment/1/a.zip'])


class MissingSourceAttachmentTests(unittest.TestCase):
    def test_lookup_with_zero_matches_raises_missing(self):
        source = SourceClient({'OPS': {'url': 'https://jira.example', 'candidates': []}})
        response = Mock()
        response.json.return_value = {'fields': {'attachment': [{'filename': 'other.png'}]}}
        with patch.object(source, 'get', return_value=response):
            with self.assertRaises(SourceAttachmentMissing):
                source.find_filename('AHTC-569', 'a.png')

    def test_missing_source_file_becomes_text_not_failure(self):
        cloud, source = Mock(base_url='https://cloud.example'), Mock()
        source.find_filename.side_effect = SourceAttachmentMissing('Original attachment filename lookup returned 0 matches: a.png')
        migrator = AttachmentMigrator(cloud, source, 'AHTC-569', [], dry_run=False)
        node = migrator('a.png', image=True)
        self.assertEqual(node['content'][0]['text'], '[원본 첨부파일 없음: a.png]')
        self.assertEqual(migrator.actions[-1]['action'], 'missing_404')
        cloud.request.assert_not_called()

    def test_ambiguous_lookup_still_fails(self):
        cloud, source = Mock(base_url='https://cloud.example'), Mock()
        source.find_filename.side_effect = ValueError('Original attachment filename lookup returned 2 matches: a.png')
        migrator = AttachmentMigrator(cloud, source, 'AHTC-569', [], dry_run=False)
        with self.assertRaises(ValueError):
            migrator('a.png', image=True)


if __name__ == '__main__':
    unittest.main()
