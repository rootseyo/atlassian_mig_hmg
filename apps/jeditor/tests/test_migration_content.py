from unittest.mock import Mock
import unittest
from adf_validation import validate_adf_document
from migration_content import source_to_adf


def walk(node):
    yield node
    for child in node.get('content', []):
        yield from walk(child)


class MigrationContentTests(unittest.TestCase):
    def resolver(self):
        return Mock(return_value={'type': 'paragraph', 'content': [{'type': 'text', 'text': '[attachment]'}]})

    def test_wiki_single_column_empty_cells_and_headings(self):
        doc = source_to_adf('h2. Overview\n\n|KR|EU|\n|\xa0|\xa0|\n\n2.EV특화 여부\n|EV 특화|\n|\xa0|', self.resolver())
        tables = [n for n in walk(doc) if n['type'] == 'table']
        self.assertEqual(len(tables), 2)
        self.assertEqual(len(tables[1]['content'][0]['content']), 1)
        self.assertTrue(any(n['type'] == 'heading' for n in walk(doc)))
        self.assertEqual(tables[0]['content'][1]['content'][0]['content'][0]['content'], [])

    def test_adjacent_wiki_images_and_zip_attachment(self):
        resolver = self.resolver()
        source_to_adf('!https://jira.example/plugins/servlet/jeditor_file_provider?imgId=1&fileName=a.png|width=551,height=252!!image-2024.png|width=15,height=15!\n[^vin_설정_실패_로그.zip]', resolver)
        self.assertEqual(resolver.call_count, 3)
        self.assertEqual(resolver.call_args_list[0].kwargs, {'image': True, 'width': '551', 'height': '252'})
        self.assertEqual(resolver.call_args_list[1].args, ('image-2024.png',))
        self.assertFalse(resolver.call_args_list[2].kwargs['image'])

    def test_punctuation_is_not_mistaken_for_an_image(self):
        resolver = self.resolver()
        doc = source_to_adf('Hello! How are you! Fine.', resolver)
        resolver.assert_not_called()
        self.assertIn('Hello!', str(doc))

    def test_markdown_image_download_reference(self):
        resolver = self.resolver()
        source_to_adf('![screenshot](https://jira.example/secure/attachment/123/image.png)', resolver)
        resolver.assert_called_once_with('https://jira.example/secure/attachment/123/image.png', image=True, width=None, height=None)

    def test_code_with_inline_closing_marker_and_no_attachment_rewrite(self):
        resolver = self.resolver()
        doc = source_to_adf('{code:java}\nvalue = "!literal!"; {code}\nnext', resolver)
        code = next(n for n in walk(doc) if n['type'] == 'codeBlock')
        self.assertEqual(code['attrs']['language'], 'java')
        self.assertIn('!literal!', code['content'][0]['text'])
        resolver.assert_not_called()

    def test_html_table_inside_list_is_preserved_at_doc_level(self):
        warnings = []
        doc = source_to_adf('<ul><li>before<table><tbody><tr><td>ID</td><td>name</td></tr><tr><td>x</td><td colspan="10">Purpose<br>설명</td></tr></tbody></table></li></ul>', self.resolver(), warnings)
        table = next(n for n in doc['content'] if n['type'] == 'table')
        self.assertEqual(table['content'][1]['content'][1]['attrs']['colspan'], 10)
        self.assertTrue(warnings)

    def test_html_bare_ordered_list_marker_keeps_number_with_empty_paragraph(self):
        source = '<p>1. <b>기존 항목</b> 설명</p>\n<p>2.&nbsp;</p>\n<p>&nbsp;</p>'
        doc = source_to_adf(source, self.resolver())

        validate_adf_document(doc)
        self.assertEqual(doc['content'][0]['content'][1]['text'], '기존 항목')
        self.assertEqual(doc['content'][1], {
            'type': 'orderedList',
            'attrs': {'order': 2},
            'content': [{'type': 'listItem', 'content': [{'type': 'paragraph', 'content': []}]}],
        })

    def test_html_marks_images_and_dangerous_elements(self):
        resolver = self.resolver()
        doc = source_to_adf('<h4>[개요]</h4><p><b>굵게</b><u>밑줄</u></p><span><img src="https://jira.example/a.png" width="553" height="394"></span><script>danger()</script>', resolver)
        self.assertNotIn('danger()', str(doc))
        self.assertIn('underline', str(doc))
        resolver.assert_called_once()

    def test_line_breaks_are_hard_breaks_or_paragraphs(self):
        doc = source_to_adf('첫 줄\n다음 줄\n\n별도 문단', self.resolver())
        self.assertTrue(any(n['type'] == 'hardBreak' for n in walk(doc)))
        self.assertGreaterEqual(len(doc['content']), 2)

    def test_wiki_description_converts_headings_numbered_steps_image_bold_and_color(self):
        resolver = Mock(return_value={'type': 'mediaSingle', 'content': [
            {'type': 'media', 'attrs': {'id': '4478e39c-cf9b-41d1-ba92-68589487cd75', 'type': 'file', 'collection': ''}}]})
        source = '''h2. 1. 개요

테스트 본문

h2. 2. 현재 사양

!pastedImage.png|width=752,height=509,alt="pastedImage.png"!

h2. 3. 변경 사양

# 첫 번째 단계

# 두 번째 단계

# 세 번째 단계

*6.6. 기능*

{color:#e74c3c}(내용추가) 변경 내용{color}

{color:#e74c3c}(내용추가) 다른 변경 내용{color}'''
        doc = source_to_adf(source, resolver)
        nodes = list(walk(doc))
        self.assertEqual(sum(n['type'] == 'heading' for n in nodes), 3)
        # `# 단계` 는 번호 목록이 아니라 글자 `1. 2. 3.` 으로 남긴다 (기록용).
        self.assertEqual(sum(n['type'] == 'listItem' for n in nodes), 0)
        steps = [''.join(i.get('text', '') for i in n.get('content', [])) for n in nodes if n['type'] == 'paragraph']
        for expected in ('1. 첫 번째 단계', '2. 두 번째 단계', '3. 세 번째 단계'):
            self.assertTrue(any(expected in step for step in steps), expected)
        self.assertEqual(sum(n['type'] == 'media' for n in nodes), 1)
        self.assertEqual(sum(n['type'] == 'table' for n in nodes), 0)
        marks = [m for n in nodes for m in n.get('marks', [])]
        self.assertTrue(any(m['type'] == 'strong' for m in marks))
        self.assertEqual(sum(m['type'] == 'textColor' and m['attrs']['color'] == '#e74c3c' for m in marks), 2)
        text = ''.join(n.get('text', '') for n in nodes)
        self.assertNotIn('{color', text)
        self.assertNotIn('h2.', text)
        resolver.assert_called_once_with('pastedImage.png', image=True, width='752', height='509')

    def test_wiki_colors_inside_code_are_literal(self):
        doc = source_to_adf('{code}\n{color:red}literal{color}\n{code}', self.resolver())
        code = next(n for n in walk(doc) if n['type'] == 'codeBlock')
        self.assertIn('{color:red}', code['content'][0]['text'])

    def test_nested_layout_unwraps_outer_tables_and_preserves_leaf_tables(self):
        source = ('<table><tr><td><b>바깥 제목</b></td><td><p>설명</p>'
                  '<table><tr><td>중간 제목<table><tr><th colspan="2" style="background-color:#eeeeee">가장 안쪽</th></tr>'
                  '<tr><td>A</td><td>B</td></tr></table>중간 뒤</td></tr></table>'
                  '<p>표 뒤</p><table><tr><td>C</td></tr></table></td></tr></table>')
        warnings = []
        doc = source_to_adf(source, self.resolver(), warnings)
        tables = [n for n in walk(doc) if n['type'] == 'table']
        self.assertEqual(len(tables), 2)
        self.assertEqual(sum(n['type'] == 'table' for n in doc['content']), 2)
        self.assertFalse(any(n['type'] == 'table' for t in tables for c in t['content'] for n in walk(c)))
        header = tables[0]['content'][0]['content'][0]
        self.assertEqual(header['attrs'], {'colspan': 2, 'background': '#eeeeee'})
        text = [n['text'] for n in walk(doc) if n['type'] == 'text']
        self.assertEqual(text, ['바깥 제목', '설명', '중간 제목', '가장 안쪽', 'A', 'B', '중간 뒤', '표 뒤', 'C'])
        self.assertTrue(any(m['type'] == 'strong' for n in walk(doc) for m in n.get('marks', [])))
        self.assertEqual(len(warnings), 2)

    def test_outer_numbered_labels_are_plain_paragraphs_above_inner_tables(self):
        source = ('<table><tr><td><p>1. 사양 현황</p><p>(변경전)</p></td>'
                  '<td><table><tr><td>이전 데이터</td></tr></table></td></tr>'
                  '<tr><td><p>2. 안건 상세</p><p>(변경후)</p></td>'
                  '<td><table><tr><td>변경 데이터</td></tr></table></td></tr></table>')
        doc = source_to_adf(source, self.resolver())
        self.assertEqual([n['type'] for n in doc['content']], ['paragraph', 'table', 'paragraph', 'table'])
        self.assertEqual(''.join(n['text'] for n in doc['content'][0]['content']), '1. 사양 현황 (변경전)')
        self.assertEqual(''.join(n['text'] for n in doc['content'][2]['content']), '2. 안건 상세 (변경후)')

    def test_empty_colgroup_table_does_not_abort_field_conversion(self):
        warnings = []
        source = '<p>앞</p><table><colgroup><col width="100"></colgroup></table><p>뒤</p>'
        doc = source_to_adf(source, self.resolver(), warnings)
        self.assertEqual([n['text'] for n in walk(doc) if n['type'] == 'text'], ['앞', '뒤'])
        self.assertFalse(any(n['type'] == 'table' for n in walk(doc)))
        self.assertTrue(warnings)

    def test_inline_markup_inside_table_body_cells(self):
        """`|*Platform*| |` 처럼 본문 셀의 위키 굵은 글씨가 `**Platform**` 글자로 남으면 안 된다 (TMOBIS-314)."""
        doc = source_to_adf('|*Platform*| |\n\n|*Board*|값|\n\n|_x_|`code`|\n|1. 항목|MIF_VAR_x|', self.resolver())
        cells = [c for n in walk(doc) if n['type'] in ('tableCell', 'tableHeader') for c in [n]]
        texts = [(t['text'], [m['type'] for m in t.get('marks', [])])
                 for cell in cells for t in walk(cell) if t.get('type') == 'text']
        self.assertIn(('Platform', ['strong']), texts)
        self.assertIn(('Board', ['strong']), texts)
        self.assertIn(('x', ['em']), texts)
        self.assertIn(('code', ['code']), texts)
        self.assertIn(('1. 항목', []), texts)              # 목록으로 바뀌지 않음
        self.assertIn(('MIF_VAR_x', []), texts)            # 단어 안의 _ 는 서식이 아님
        self.assertFalse(any('**' in text for text, _ in texts))
        self.assertFalse(any(n['type'] == 'bulletList' or n['type'] == 'orderedList' for n in walk(doc)))

    def test_wiki_double_backslash_is_a_line_break_in_cells_and_text(self):
        """셀 안의 위키 줄바꿈(백슬래시 2개)이 `\\` 글자로 남지 않고 hardBreak가 된다 (TMOBIS-314 표)."""
        doc = source_to_adf('|| ||Source||Target||\n|BDC|Msg_X \\\\ (sRKEReq)|ok|\n\n첫 줄\\\\둘째 줄\n\n{code}\npath \\\\x\n{code}', self.resolver())
        cell = [n for n in walk(doc) if n['type'] == 'tableCell'][1]
        self.assertEqual([n['type'] for n in cell['content'][0]['content']], ['text', 'hardBreak', 'text'])
        self.assertEqual(cell['content'][0]['content'][0]['text'].strip(), 'Msg_X')
        paragraph = [n for n in doc['content'] if n['type'] == 'paragraph' and n.get('content')][0]
        self.assertEqual([n['type'] for n in paragraph['content']], ['text', 'hardBreak', 'text'])
        code = [n for n in walk(doc) if n['type'] == 'codeBlock'][0]
        self.assertEqual(code['content'][0]['text'], 'path \\\\x')           # 코드 블록은 그대로


if __name__ == '__main__':
    unittest.main()


class WikiNumberedItemsAsTextTests(unittest.TestCase):
    """위키 `# 항목` 은 번호 목록 노드가 아니라 글자 `1. 2. 3.` 으로 남아야 한다 (기록용, 끊겨도 번호 유지)."""

    @staticmethod
    def convert(content):
        from migration_content import source_to_adf
        return source_to_adf(content, lambda ref, image=False, **kw: {'type': 'paragraph', 'content': [{'type': 'text', 'text': ref}]})

    @staticmethod
    def texts(doc):
        out = []
        for node in doc['content']:
            if node['type'] == 'paragraph':
                out.append(''.join('\n' if i['type'] == 'hardBreak' else i.get('text', '') for i in node.get('content', [])))
        return out

    def test_items_are_plain_text_not_lists(self):
        doc = self.convert('# 하나\n# 둘\n# 셋')
        self.assertEqual([n['type'] for n in doc['content']], ['paragraph'])
        self.assertEqual(self.texts(doc), ['1. 하나\n2. 둘\n3. 셋'])

    def test_numbering_continues_after_code_blocks_tables_images(self):
        doc = self.convert('# 하나\n{code}\nx\n{code}\n# 둘\n||a||b||\n|1|2|\n# 셋\n!b.png!\n# 넷')
        self.assertNotIn('orderedList', [n['type'] for n in doc['content']])
        self.assertEqual([t for t in self.texts(doc) if t[:1].isdigit()], ['1. 하나', '2. 둘', '3. 셋', '4. 넷'])

    def test_plain_text_between_restarts_numbering(self):
        doc = self.convert('# 하나\n{code}\nx\n{code}\n일반 문장\n# 새 목록')
        joined = '\n'.join(self.texts(doc))
        self.assertIn('1. 하나', joined)
        self.assertIn('1. 새 목록', joined)
        self.assertNotIn('2. 새 목록', joined)

    def test_no_placeholder_leaks(self):
        self.assertNotIn('\ue000', str(self.convert('# 가\n# 나')))

    def test_literal_numbers_and_html_lists_are_unchanged(self):
        self.assertEqual(self.convert('<ol><li>하나</li><li>둘</li></ol>')['content'][0]['type'], 'orderedList')

    def test_state_is_per_call(self):
        from migration_content import wiki_markdown
        first, second = {'next': 1}, {'next': 1}
        wiki_markdown('# a\n# b', first)
        self.assertEqual((first['next'], second['next']), (3, 1))


class ExtraLineBreakTests(unittest.TestCase):
    """줄바꿈 한 번이 두 번(빈 줄)으로 늘어나지 않아야 한다."""

    @staticmethod
    def shape(content):
        from migration_content import source_to_adf
        doc = source_to_adf(content, lambda ref, image=False, **kw: {'type': 'paragraph', 'content': [{'type': 'text', 'text': ref}]})
        return [''.join('⏎' if i['type'] == 'hardBreak' else i.get('text', '') for i in b.get('content', [])) for b in doc['content']]

    def test_wiki_backslashes_at_line_end_is_one_break(self):
        for source in ('가\\\\\n나', '가\\\\ \n나', '가\\\\\r\n나'):
            self.assertEqual(self.shape(source), ['가⏎나'], repr(source))

    def test_wiki_backslashes_before_blank_line_keep_paragraph_split(self):
        self.assertEqual(self.shape('가\\\\\n\n나'), ['가', '나'])

    def test_wiki_backslashes_inside_line_and_double(self):
        self.assertEqual(self.shape('가\\\\나'), ['가⏎나'])
        self.assertEqual(self.shape('가\\\\\\\\나'), ['가⏎⏎나'])

    def test_html_br_followed_by_newline_is_one_break(self):
        self.assertEqual(self.shape('가<br/>\n나'), ['가⏎나'])
        self.assertEqual(self.shape('가\n나<br/>\n다'), ['가⏎나⏎다'])

    def test_blank_line_still_splits_paragraphs(self):
        self.assertEqual(self.shape('가\n\n나'), ['가', '나'])


class BrNewlineAdjacencyTests(unittest.TestCase):
    """`<br/>` 앞뒤의 실제 줄바꿈(공백 포함)은 HTML 공백이므로 줄바꿈을 한 번 더 만들지 않는다."""

    shape = staticmethod(ExtraLineBreakTests.shape)

    def test_newline_before_br_with_marks(self):
        self.assertEqual(self.shape('<b>가</b>\n<br/>나'), ['가⏎나'])

    def test_newline_after_br_with_spaces(self):
        self.assertEqual(self.shape('가<br/> \n나'), ['가⏎나'])
        self.assertEqual(self.shape('<b>가</b><br/> \n나'), ['가⏎나'])

    def test_newline_before_br_plain(self):
        self.assertEqual(self.shape('가\n<br/>나'), ['가⏎나'])

    def test_plain_newline_without_br_is_unchanged(self):
        self.assertEqual(self.shape('<b>가</b>\n나'), ['가⏎나'])
        self.assertEqual(self.shape('가<br/><br/>나'), ['가', '나'])


class BlankLinesWithTablesTests(unittest.TestCase):
    """TMOBIS-347: 표가 있는 위키 글에서 빈 줄이 빈 문단으로 늘어나거나, 셀 안 줄바꿈 행이 깨지면 안 된다."""

    SOURCE = ('1. 문제점\r\n\r\n: 릴리즈\r\n\r\n \r\n\r\n2. 원인\r\n\r\n: 통합\r\n\r\n \r\n\r\n'
              'Interface 변경 내역 \r\n| |GN7PE|\r\n| |Direction|\r\n'
              '|{color:#de350b}삭제{color}|{color:#de350b}MIF Interface 를 사용하고 있음. \r\n*TMOBIS-314 으로 처리* {color}|\r\n'
              '|추가|TPMS EOL 변수|\r\n\r\n \r\n\r\n끝 문장')

    @classmethod
    def convert(cls):
        from migration_content import source_to_adf
        return source_to_adf(cls.SOURCE, lambda ref, image=False, **kw: {'type': 'paragraph', 'content': [{'type': 'text', 'text': ref}]})

    def test_no_empty_paragraphs_between_blocks(self):
        for block in self.convert()['content']:
            if block['type'] == 'paragraph':
                self.assertTrue(''.join(i.get('text', '') for i in block['content']).strip(), block)

    def test_blank_lines_do_not_become_paragraphs_when_table_present(self):
        from migration_content import source_to_adf
        res = lambda ref, image=False, **kw: {'type': 'paragraph', 'content': [{'type': 'text', 'text': ref}]}
        doc = source_to_adf('가\r\n\r\n \r\n\r\n나\r\n\r\n|a|b|\r\n|c|d|\r\n\r\n다', res)
        self.assertEqual([b['type'] for b in doc['content']], ['paragraph', 'paragraph', 'table', 'paragraph'])

    def test_multiline_cell_row_is_one_table_row(self):
        doc = self.convert()
        table = next(b for b in doc['content'] if b['type'] == 'table')
        self.assertEqual(len(table['content']), 4)
        text = str(doc)
        self.assertNotIn('{color', text)
        self.assertNotIn('|삭제|', text)
        cell = table['content'][2]['content'][1]
        self.assertIn('hardBreak', [i['type'] for p in cell['content'] for i in p.get('content', [])])

    def test_join_leaves_unterminated_row_alone(self):
        from migration_content import join_multiline_table_rows
        self.assertEqual(join_multiline_table_rows('|a|b\n\n다음'), '|a|b\n\n다음')
        self.assertEqual(join_multiline_table_rows('|a|b\n둘째|'), '|a|b 둘째|')


class BarChartAndHashTests(unittest.TestCase):
    BAR = ('<li><div style="display:inline-flex"><span style="width:240px">{name}</span>'
           '<span style="width:40px; color:#0052cc">{count}</span>'
           '<div style="flex:1; background-color:#dfe1e6; height:10px">'
           '<div style="width:{pct}%; background-color:#0052cc; height:10px">&nbsp;</div></div></div></li>')

    def resolver(self):
        return Mock(return_value={'type': 'paragraph', 'content': []})

    def text(self, node):
        return ''.join(n.get('text', '') for n in walk(node))

    def test_css_bar_chart_list_becomes_rule_count_ratio_table(self):
        source = ('<p><b>Detected Rules:</b></p><ul>'
                  + self.BAR.format(name='HYUNDAI MJ-<a href="https://jira.example/browse/EXP-1"><del>EXP-001</del></a>', count='2', pct='100.0')
                  + self.BAR.format(name='HYUNDAI MJ-MET-001', count='1', pct='50.0') + '</ul>')
        doc = source_to_adf(source, self.resolver())
        validate_adf_document(doc, issue_key='T-1', field_id='description', require_media_uuid=False)
        self.assertFalse(any(n['type'] == 'bulletList' for n in walk(doc)))
        table = next(n for n in walk(doc) if n['type'] == 'table')
        rows = [[self.text(cell) for cell in row['content']] for row in table['content']]
        self.assertEqual(rows, [['HYUNDAI MJ-EXP-001', '2', '██'], ['HYUNDAI MJ-MET-001', '1', '██']])
        self.assertFalse(any(n['type'] == 'tableHeader' for n in walk(table)))
        bar = [(n['text'], n['marks'][0]['attrs']['color']) for n in walk(table['content'][1]['content'][2]) if n.get('text')]
        self.assertEqual(bar, [('█', '#0052cc'), ('█', '#dfe1e6')])
        link = [n for n in walk(table) if any(m['type'] == 'link' for m in n.get('marks', []))]
        self.assertEqual(link[0]['text'], 'EXP-001')

    def bars(self, rows):
        doc = source_to_adf('<ul>' + ''.join(self.BAR.format(name=n, count=c, pct=p) for n, c, p in rows) + '</ul>',
                            self.resolver())
        table = next(n for n in walk(doc) if n['type'] == 'table')
        return [[(len(n['text']), n['marks'][0]['attrs']['color']) for n in walk(row['content'][2]) if n.get('text')]
                for row in table['content']]

    def test_bar_chart_cells_equal_count_up_to_max(self):
        blue, grey = '#0052cc', '#dfe1e6'
        self.assertEqual(self.bars([('A', '5', '100'), ('B', '3', '60'), ('C', '1', '20'), ('D', '0', '0')]),
                         [[(5, blue)], [(3, blue), (2, grey)], [(1, blue), (4, grey)], [(5, grey)]])

    def test_bar_chart_falls_back_to_ten_cell_ratio_for_large_or_non_integer_counts(self):
        blue, grey = '#0052cc', '#dfe1e6'
        self.assertEqual(self.bars([('A', '1,234', '100'), ('B', '41', '4'), ('C', '1200', '97')]),
                         [[(10, blue)], [(1, blue), (9, grey)], [(9, blue), (1, grey)]])
        self.assertEqual(self.bars([('A', '2.5', '100'), ('B', '1', '40')]),
                         [[(10, blue)], [(4, blue), (6, grey)]])

    def test_list_with_a_non_bar_item_is_left_as_list(self):
        source = '<ul>' + self.BAR.format(name='A', count='1', pct='10') + '<li>plain</li></ul>'
        doc = source_to_adf(source, self.resolver())
        self.assertTrue(any(n['type'] == 'bulletList' for n in walk(doc)))
        self.assertFalse(any(n['type'] == 'table' for n in walk(doc)))

    def test_lone_hash_table_header_is_kept_as_text(self):
        doc = source_to_adf('<table><tr><th>#</th><th>CID</th></tr><tr><td>1</td><td>2</td></tr></table>', self.resolver())
        header = next(n for n in walk(doc) if n['type'] == 'tableHeader')
        self.assertEqual(header['content'][0]['type'], 'paragraph')
        self.assertEqual(self.text(header), '#')
        self.assertFalse(any(n['type'] == 'heading' for n in walk(doc)))
