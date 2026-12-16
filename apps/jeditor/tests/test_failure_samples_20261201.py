"""2026-12-01 실행(20261201T061358)의 실패 사례 재현 테스트."""
import unittest
from unittest.mock import Mock

from adf_validation import check_content_preservation, validate_adf_document
from convert_adf import normalize_adf_for_comparison as normalize
from migration_attachments import AttachmentMigrator
from migration_content import source_to_adf

CLOUD_LINK = 'https://cloud.example/rest/api/3/attachment/content/7'


def linking_attachment(actions):
    def attachment(ref, image=True, width=None, height=None):
        actions.append({'action': 'reused', 'filename': 'f', 'id': '7', 'source': ref})
        if image:
            return {'type': 'mediaSingle', 'attrs': {'layout': 'center'}, 'content': [{'type': 'media', 'attrs': {
                'type': 'file', 'id': '00000000-0000-0000-0000-000000000007', 'collection': '', 'width': 10, 'height': 10}}]}
        return {'type': 'paragraph', 'content': [{'type': 'text', 'text': 'f', 'marks': [
            {'type': 'link', 'attrs': {'href': CLOUD_LINK}}]}]}
    return attachment


class VerificationNormalizeTest(unittest.TestCase):
    """CCSDEV-1110 등: Cloud 가 빈 제목의 content 키를 빼고 저장 → 재조회 불일치로 오판."""

    def test_empty_heading_content_is_ignored(self):
        sent = {'type': 'doc', 'version': 1, 'content': [{'type': 'heading', 'content': [], 'attrs': {'level': 4}}]}
        saved = {'type': 'doc', 'version': 1, 'content': [{'type': 'heading', 'attrs': {'level': 4}}]}
        self.assertEqual(normalize(sent), normalize(saved))

    def test_doc_with_only_empty_paragraph_equals_empty_doc(self):
        # CCSACTDEV-31: 빈 문단 하나만 보냈더니 Cloud 는 빈 문서로 저장
        sent = {'type': 'doc', 'version': 1, 'content': [{'type': 'paragraph', 'content': []}]}
        saved = {'type': 'doc', 'version': 1, 'content': []}
        self.assertEqual(normalize(sent), normalize(saved))

    def test_real_text_difference_still_detected(self):
        a = {'type': 'doc', 'version': 1, 'content': [{'type': 'paragraph', 'content': [{'type': 'text', 'text': 'a'}]}]}
        b = {'type': 'doc', 'version': 1, 'content': []}
        self.assertNotEqual(normalize(a), normalize(b))


class NestedAttachmentLinkTest(unittest.TestCase):
    """ATCU-3248, CONNLIGHT-1475 등: <span> 안의 첨부 링크가 DC 링크로 남아 ATTACHMENT_LOSS."""

    def test_span_wrapped_attachment_link_is_migrated(self):
        src = ('<p><span style="color:#0000ff"><a href="https://jira.example/plugins/servlet/jeditor_file_provider'
               '?imgId=ck1&amp;fileName=plan.pptx">안건 첨부</a></span> 참고</p>')
        actions = []
        doc = source_to_adf(src, linking_attachment(actions))
        validate_adf_document(doc)
        check_content_preservation(src, doc, actions)
        text = doc['content'][0]['content'][0]
        self.assertEqual(text['text'], '안건 첨부')
        self.assertIn({'type': 'link', 'attrs': {'href': CLOUD_LINK}}, text['marks'])
        self.assertIn('textColor', [mark['type'] for mark in text['marks']])
        self.assertEqual(len(actions), 1)

    def test_missing_source_keeps_link_text_and_fallback(self):
        src = '<p>log: <span><a href="https://jira.example/secure/attachment/1/a.zip">a.zip</a></span></p>'
        doc = source_to_adf(src, lambda ref, **kw: {'type': 'paragraph', 'content': [
            {'type': 'text', 'text': '[원본 첨부파일 없음(DC 404): a.zip]'}]})
        text = ''.join(node['text'] for node in doc['content'][0]['content'])
        self.assertEqual(text, 'log: a.zip [원본 첨부파일 없음(DC 404): a.zip]')


class ImageInsidePreTest(unittest.TestCase):
    """ESTRACK-5683: <pre> 안의 이미지가 codeBlock 글자로만 남아 사라짐."""

    def test_pre_is_split_around_image(self):
        src = '<pre>before<span><img src="https://jira.example/secure/attachment/1/x.png"></span>\nafter</pre>'
        actions = []
        doc = source_to_adf(src, linking_attachment(actions))
        self.assertEqual([block['type'] for block in doc['content']], ['codeBlock', 'mediaSingle', 'codeBlock'])
        self.assertEqual(len(actions), 1)
        check_content_preservation(src, doc, actions)

    def test_pre_without_media_unchanged(self):
        doc = source_to_adf('<pre>  x = 1\n</pre>', lambda *a, **k: None)
        self.assertEqual(doc['content'], [{'type': 'codeBlock', 'content': [{'type': 'text', 'text': '  x = 1\n'}]}])


class InvalidFilenameFallbackTest(unittest.TestCase):
    """COSVR-573 (<img src=[http://...]>), HCLOUDSR-2475 ([^\\]): 필드 전체 실패 대신 글자로 대체."""

    def test_unparseable_references_fall_back_to_text(self):
        for src in ('<p><img src=[http://static.example.com/w.png]></p>', '<p>!\\!</p>'):
            migrator = AttachmentMigrator(Mock(base_url='https://c'), Mock(), 'X-1', [], dry_run=False)
            node = migrator('[http://static.example.com/w.png]', image=True)
            self.assertEqual(node['type'], 'paragraph')
            self.assertEqual(migrator.actions[-1]['action'], 'fallback_text')
            node = migrator('\\', image=False)
            self.assertEqual(node['type'], 'paragraph')


class CodeMarkUnderlineTest(unittest.TestCase):
    """HMGOPSPT-30012: "(+<code>A</code>), <code>B</code>(+" 가 위키 밑줄(+..+)로 해석돼 code+underline (ADF 오류)."""

    def test_plus_signs_around_code_are_not_underline(self):
        src = '<p><code>A</code>(+<code>.Companion</code>), <code>B</code>(+<code>.Companion</code>)</p>'
        doc = source_to_adf(src, lambda *a, **k: None)
        validate_adf_document(doc)
        nodes = doc['content'][0]['content']
        self.assertEqual(''.join(n['text'] for n in nodes), 'A(+.Companion), B(+.Companion)')
        self.assertFalse(any(m['type'] == 'underline' for n in nodes for m in n.get('marks', [])))

    def test_plain_wiki_underline_still_works(self):
        doc = source_to_adf('<p>a +밑줄+ b</p>', lambda *a, **k: None)
        self.assertIn({'type': 'text', 'text': '밑줄', 'marks': [{'type': 'underline'}]}, doc['content'][0]['content'])

    def test_code_inside_underline_tag_keeps_only_code(self):
        doc = source_to_adf('<p><u>x <code>y</code></u></p>', lambda *a, **k: None)
        validate_adf_document(doc)


class WikiNestingRepairTest(unittest.TestCase):
    """CCSDEV-1155 / CICD-1082 / GISTIS-25478: 위키 원문의 중첩이 ADF 금지 구조로 변환됨."""

    def convert(self, src):
        warnings = []
        doc = source_to_adf(src, lambda *a, **k: None, warnings)
        validate_adf_document(doc)
        return doc, warnings

    def test_heading_inside_wiki_list_item(self):
        doc, warnings = self.convert('*Background*\n * # 요청 배경\n ## 분석 기간')
        self.assertIn('요청 배경', str(doc))  # 검증 통과 + 글자 보존

    def test_nested_quote_unwrapped(self):
        doc, warnings = self.convert('o 중요 사항\n\n\xa0 >> 백업 방법:\xa0\n\n설명')
        self.assertIn('백업 방법', str(doc))

    def test_repair_adf_rules(self):
        from migration_content import repair_adf
        doc = {'type': 'doc', 'version': 1, 'content': [
            {'type': 'bulletList', 'content': [{'type': 'listItem', 'content': [
                {'type': 'heading', 'attrs': {'level': 1}, 'content': [{'type': 'text', 'text': 'h'}]},
                {'type': 'blockquote', 'content': [{'type': 'paragraph', 'content': [{'type': 'text', 'text': 'q'}]}]}]}]},
            {'type': 'blockquote', 'content': [{'type': 'blockquote', 'content': [
                {'type': 'paragraph', 'content': [{'type': 'text', 'text': 'n'}]}]}]}]}
        warnings = []
        repair_adf(doc, warnings)
        validate_adf_document(doc)
        item = doc['content'][0]['content'][0]['content']
        self.assertEqual([n['type'] for n in item], ['paragraph', 'paragraph'])
        self.assertEqual(doc['content'][1]['content'][0]['type'], 'paragraph')
        self.assertEqual(len(warnings), 3)


if __name__ == '__main__':
    unittest.main()
