"""Comprehensive v4.0.1 Mock regression test suite (22 mandatory cases + ATCU-2640 fixture)."""
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from adf_validation import (
    MigrationStageError,
    check_content_preservation,
    validate_adf_document,
    validate_cloud_adf_field,
)
from convert_adf import (
    VERSION,
    Checkpoints,
    build_parser,
    normalize_args,
    process_export_row,
    run_file_conversion,
    ssl_verification,
)
from export_helpers import source_row, write_export
from migration_attachments import AttachmentMigrator
from migration_content import source_to_adf

FIXTURE_ATCU_2640 = Path(__file__).resolve().parent / 'fixtures' / 'ATCU-2640_customfield_18991_25805216.json'
MEDIA_UUID_1 = '11111111-2222-3333-4444-555555555555'
MEDIA_UUID_2 = 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'


def _mock_media_resolver(actions_out=None):
    counter = {'n': 0}

    def resolve(ref, *, image=True, width=None, height=None):
        counter['n'] += 1
        uid = MEDIA_UUID_1 if counter['n'] == 1 else MEDIA_UUID_2
        filename = ref.rsplit('=', 1)[-1].rsplit('/', 1)[-1] or f'file_{counter["n"]}'
        if actions_out is not None:
            actions_out.append({'action': 'reused', 'filename': filename, 'id': str(100 + counter['n'])})
        if not image:
            return {
                'type': 'paragraph',
                'content': [{
                    'type': 'text',
                    'text': filename,
                    'marks': [{'type': 'link', 'attrs': {'href': f'https://cloud.example/rest/api/3/attachment/content/{100 + counter["n"]}'}}],
                }],
            }
        w = int(width) if str(width).isdigit() and int(width) > 0 else 640
        h = int(height) if str(height).isdigit() and int(height) > 0 else 480
        return {
            'type': 'mediaSingle',
            'attrs': {'layout': 'center'},
            'content': [{'type': 'media', 'attrs': {'type': 'file', 'id': uid, 'collection': '', 'alt': filename, 'width': w, 'height': h}}],
        }

    return resolve


def _redirect_to_uuid(uid=MEDIA_UUID_1):
    resp = Mock(headers={'Location': f'https://api.media.atlassian.com/file/{uid}/binary'})
    return resp


class V401RegressionTests(unittest.TestCase):
    def test_version_is_4_0_1(self):
        self.assertEqual(VERSION, '4.0.1')

    # Case 1: <ol><li><h3>텍스트</h3></li></ol>
    def test_01_ordered_list_heading_converted_to_paragraph_without_empty_paragraph(self):
        warnings = []
        doc = source_to_adf('<ol start="1"><li><h3>첫 번째 항목</h3></li></ol>', _mock_media_resolver(), warnings)
        validate_adf_document(doc, issue_key='T-1', field_id='description')
        ol = doc['content'][0]
        self.assertEqual(ol['type'], 'orderedList')
        li = ol['content'][0]
        self.assertEqual(len(li['content']), 1)
        self.assertEqual(li['content'][0]['type'], 'paragraph')
        self.assertEqual(li['content'][0]['content'], [{'type': 'text', 'text': '첫 번째 항목'}])
        self.assertIn('Heading inside listItem converted to paragraph', warnings)

    # Case 2: <ul><li><h2><strong>강조</strong><br>둘째줄</h2></li></ul>
    def test_02_bullet_list_heading_preserves_inline_marks_and_hardbreak(self):
        warnings = []
        html = (
            '<ul><li><h2><strong>강조</strong> <em>기울임</em> <u>밑줄</u> '
            '<s>취소선</s> <span style="color:#ff0000">빨강</span> '
            '<a href="https://example.com">링크</a><br>둘째줄</h2></li></ul>'
        )
        doc = source_to_adf(html, _mock_media_resolver(), warnings)
        validate_adf_document(doc, issue_key='T-2', field_id='description')
        para = doc['content'][0]['content'][0]['content'][0]
        self.assertEqual(para['type'], 'paragraph')
        serialized = json.dumps(para, ensure_ascii=False)
        for mark in ('strong', 'em', 'underline', 'strike', 'textColor', 'link', 'hardBreak'):
            self.assertIn(mark, serialized)
        self.assertIn('Heading inside listItem converted to paragraph', warnings)

    # Case 3: 중첩 리스트 내부 heading 변환
    def test_03_nested_list_headings_converted_recursively(self):
        warnings = []
        html = '<ul><li><h1>상위 제목</h1><ol start="2"><li><h4>하위 제목</h4></li></ol></li></ul>'
        doc = source_to_adf(html, _mock_media_resolver(), warnings)
        validate_adf_document(doc, issue_key='T-3', field_id='description')
        outer_li = doc['content'][0]['content'][0]
        self.assertEqual(outer_li['content'][0]['type'], 'paragraph')
        nested_ol = outer_li['content'][1]
        self.assertEqual(nested_ol['type'], 'orderedList')
        self.assertEqual(nested_ol['attrs']['order'], 2)
        inner_li = nested_ol['content'][0]
        self.assertEqual(inner_li['content'][0]['type'], 'paragraph')
        self.assertNotIn('"heading"', json.dumps(doc))

    # Case 4: 문서 최상위 h1~h6 유지
    def test_04_top_level_headings_h1_to_h6_preserved(self):
        warnings = []
        html = ''.join(f'<h{lv}>제목 {lv}</h{lv}>' for lv in range(1, 7))
        doc = source_to_adf(html, _mock_media_resolver(), warnings)
        validate_adf_document(doc, issue_key='T-4', field_id='description')
        self.assertEqual([n['type'] for n in doc['content']], ['heading'] * 6)
        self.assertEqual([n['attrs']['level'] for n in doc['content']], [1, 2, 3, 4, 5, 6])
        self.assertEqual(warnings, [])

    # Case 5: heading 내부 단일 이미지 분리
    def test_05_top_level_heading_with_single_image_splits_blocks(self):
        warnings, actions = [], []
        html = '<h2>아키텍처 개요<img src="https://jira.example/secure/attachment/1/arch.png" width="800" height="450" alt="구조도"></h2>'
        doc = source_to_adf(html, _mock_media_resolver(actions), warnings)
        validate_adf_document(doc, issue_key='T-5', field_id='description', require_media_uuid=True)
        self.assertEqual([b['type'] for b in doc['content']], ['heading', 'mediaSingle'])
        self.assertEqual(doc['content'][0]['attrs']['level'], 2)
        media_attrs = doc['content'][1]['content'][0]['attrs']
        self.assertEqual((media_attrs['width'], media_attrs['height']), (800, 450))
        self.assertEqual(media_attrs['alt'], '구조도')
        self.assertIn('Heading with block content converted to separate blocks', warnings)

    # Case 6: heading 내부 텍스트 + <br> + 중첩 span/div 이미지 + 후행 텍스트
    def test_06_heading_with_surrounding_text_br_and_wrapped_image_preserves_order(self):
        warnings, actions = [], []
        html = (
            '<h3>선행 제목<br>\r\n\t'
            '<div class="wrap"><span class="image-wrap">'
            '<img src="https://jira.example/plugins/servlet/jeditor_file_provider?imgId=1&fileName=flow.png" width="916" height="566">'
            '</span></div><br>후행 설명</h3>'
        )
        doc = source_to_adf(html, _mock_media_resolver(actions), warnings)
        validate_adf_document(doc, issue_key='T-6', field_id='description', require_media_uuid=True)
        self.assertEqual([b['type'] for b in doc['content']], ['heading', 'mediaSingle', 'heading'])
        self.assertEqual(doc['content'][0]['content'], [{'type': 'text', 'text': '선행 제목'}])
        self.assertEqual(doc['content'][2]['content'], [{'type': 'text', 'text': '후행 설명'}])

    # Case 7: 리스트 내부 heading + 이미지 (ATCU-2640 실제 장애 fixture 검증 포함)
    def test_07_atcu_2640_fixture_list_item_heading_with_image_converts_and_validates(self):
        fixture = json.loads(FIXTURE_ATCU_2640.read_text(encoding='utf-8'))
        source_html = fixture['source_content']
        schema = fixture['field_schema']
        validate_cloud_adf_field('customfield_18991', schema, schemas_available=True)

        warnings, actions = [], []
        doc = source_to_adf(source_html, _mock_media_resolver(actions), warnings)
        val_info = validate_adf_document(doc, issue_key='ATCU-2640', field_id='customfield_18991', require_media_uuid=True)
        pres = check_content_preservation(source_html, doc, actions, dry_run=False, warnings=warnings)

        self.assertTrue(val_info['valid'])
        self.assertEqual(pres['adf_media_single'], 1)
        self.assertEqual(len(actions), 1)
        self.assertIn('Heading inside listItem converted to paragraph', warnings)
        self.assertIn('Heading with block content converted to separate blocks', warnings)

        # Top-level heading before <ol> stays heading; <ol> inside document has converted listItems
        self.assertEqual(doc['content'][0]['type'], 'heading')
        ol = next(n for n in doc['content'] if n['type'] == 'orderedList')
        self.assertEqual(len(ol['content']), 2)
        li1, li2 = ol['content']
        self.assertEqual([c['type'] for c in li1['content']], ['paragraph', 'mediaSingle'])
        self.assertEqual([c['type'] for c in li2['content']], ['paragraph'])
        # Confirm no duplicate consecutive hardBreaks in li1/li2
        for li in (li1, li2):
            types = [n['type'] for n in li['content'][0]['content']]
            for a, b in zip(types, types[1:]):
                self.assertFalse(a == 'hardBreak' and b == 'hardBreak')

    # Case 8: heading 내부 이미지 복수 개
    def test_08_heading_with_multiple_images_preserves_sequence(self):
        warnings, actions = [], []
        html = (
            '<h2>비교 전<img src="https://jira.example/secure/attachment/1/a.png" width="300" height="200">'
            '비교 후<img src="https://jira.example/secure/attachment/2/b.png" width="320" height="240">완료</h2>'
        )
        doc = source_to_adf(html, _mock_media_resolver(actions), warnings)
        validate_adf_document(doc, issue_key='T-8', field_id='description', require_media_uuid=True)
        self.assertEqual([b['type'] for b in doc['content']], ['heading', 'mediaSingle', 'heading', 'mediaSingle', 'heading'])
        self.assertEqual(len(actions), 2)

    # Case 9: heading 내부 첨부파일 링크 및 migration-file
    def test_09_heading_with_attachment_link_and_migration_file(self):
        warnings, actions = [], []
        html = (
            '<h3>첨부 사양서: <a href="/secure/attachment/555/spec_v1.pdf">spec_v1.pdf</a> '
            '<migration-file src="guide.xlsx"></migration-file> 확인 요망</h3>'
        )
        doc = source_to_adf(html, _mock_media_resolver(actions), warnings)
        validate_adf_document(doc, issue_key='T-9', field_id='description', require_media_uuid=True)
        self.assertEqual(len(actions), 2)
        self.assertIn('spec_v1.pdf', json.dumps(doc, ensure_ascii=False))
        self.assertIn('guide.xlsx', json.dumps(doc, ensure_ascii=False))

    # Case 10: 리스트 내부 테이블 분리 및 orderedList 시작 번호 연속성 유지
    def test_10_list_with_lifted_table_maintains_ordered_list_numbering(self):
        warnings = []
        html = (
            '<ol start="5">'
            '<li>첫 항목</li>'
            '<li>표 포함 항목<table><tr><td>셀1</td></tr></table>표 뒤 텍스트</li>'
            '<li>세 번째 항목</li>'
            '</ol>'
        )
        doc = source_to_adf(html, _mock_media_resolver(), warnings)
        validate_adf_document(doc, issue_key='T-10', field_id='description')
        # First orderedList starts at 5 with 2 items (5, 6), then table, then continuation orderedList starts at 7!
        self.assertEqual([b['type'] for b in doc['content']], ['orderedList', 'table', 'paragraph', 'orderedList'])
        self.assertEqual(doc['content'][0]['attrs']['order'], 5)
        self.assertEqual(len(doc['content'][0]['content']), 2)
        self.assertEqual(doc['content'][3]['attrs']['order'], 7)

    # Case 11: 빈 text 노드 검증 실패
    def test_11_empty_text_node_rejected(self):
        bad_doc = {'type': 'doc', 'version': 1, 'content': [{'type': 'paragraph', 'content': [{'type': 'text', 'text': ''}]}]}
        with self.assertRaises(MigrationStageError) as ctx:
            validate_adf_document(bad_doc, issue_key='T-11', field_id='description')
        self.assertEqual(ctx.exception.error_type, 'INVALID_ADF_STRUCTURE')

    # Case 12: listItem 첫 노드가 paragraph가 아닌 경우 검증 실패
    def test_12_list_item_not_starting_with_paragraph_rejected(self):
        bad_doc = {
            'type': 'doc',
            'version': 1,
            'content': [{
                'type': 'bulletList',
                'content': [{
                    'type': 'listItem',
                    'content': [{
                        'type': 'mediaSingle',
                        'attrs': {'layout': 'center'},
                        'content': [{'type': 'media', 'attrs': {'type': 'file', 'id': MEDIA_UUID_1, 'collection': '', 'width': 100, 'height': 100}}],
                    }],
                }],
            }],
        }
        with self.assertRaises(MigrationStageError) as ctx:
            validate_adf_document(bad_doc, issue_key='T-12', field_id='description')
        self.assertEqual(ctx.exception.error_type, 'INVALID_ADF_STRUCTURE')

    # Case 13: listItem 내부 heading 존재 시 검증 실패
    def test_13_heading_inside_list_item_rejected_with_node_path(self):
        bad_doc = {
            'type': 'doc',
            'version': 1,
            'content': [{
                'type': 'orderedList',
                'attrs': {'order': 1},
                'content': [{
                    'type': 'listItem',
                    'content': [
                        {'type': 'paragraph', 'content': []},
                        {'type': 'heading', 'attrs': {'level': 3}, 'content': [{'type': 'text', 'text': '불허 구조'}]},
                    ],
                }],
            }],
        }
        with self.assertRaises(MigrationStageError) as ctx:
            validate_adf_document(bad_doc, issue_key='ATCU-2640', field_id='customfield_18991')
        self.assertEqual(ctx.exception.error_type, 'INVALID_ADF_STRUCTURE')
        self.assertEqual(ctx.exception.details['parent_type'], 'listItem')
        self.assertEqual(ctx.exception.details['node_type'], 'heading')

    # Case 14: media.id가 UUID 형식이 아닌 경우 검증 실패
    def test_14_non_uuid_media_id_rejected(self):
        bad_doc = {
            'type': 'doc',
            'version': 1,
            'content': [{
                'type': 'mediaSingle',
                'attrs': {'layout': 'center'},
                'content': [{'type': 'media', 'attrs': {'type': 'file', 'id': '12345', 'collection': '', 'width': 100, 'height': 100}}],
            }],
        }
        with self.assertRaises(MigrationStageError) as ctx:
            validate_adf_document(bad_doc, issue_key='T-14', field_id='description', require_media_uuid=True)
        self.assertEqual(ctx.exception.error_type, 'INVALID_ADF_STRUCTURE')
        self.assertIn('UUID', ctx.exception.details['message'])

    # Case 15: textarea(schema.type == "string") 필드 검증 통과
    def test_15_textarea_custom_field_with_string_schema_type_accepted(self):
        schema = {'type': 'string', 'custom': 'com.atlassian.jira.plugin.system.customfieldtypes:textarea', 'customId': 18991}
        result = validate_cloud_adf_field('customfield_18991', schema, schemas_available=True)
        self.assertTrue(result['supported'])

    # Case 16: 비지원 textfield 또는 스키마 미확인 필드 차단
    def test_16_unsupported_textfield_and_unknown_schema_blocked_before_put(self):
        with self.assertRaises(MigrationStageError) as ctx1:
            validate_cloud_adf_field(
                'customfield_10010',
                {'type': 'string', 'custom': 'com.atlassian.jira.plugin.system.customfieldtypes:textfield'},
                schemas_available=True,
            )
        self.assertEqual(ctx1.exception.error_type, 'UNSUPPORTED_ADF_FIELD')

        with self.assertRaises(MigrationStageError) as ctx2:
            validate_cloud_adf_field('customfield_10011', {}, schemas_available=True)
        self.assertEqual(ctx2.exception.error_type, 'FIELD_SCHEMA_UNKNOWN')

        # Verify process_export_row blocks PUT on textfield
        client = Mock(base_url='https://sandbox.example')
        client.field_names = {'customfield_10010': '단문 필드'}
        client.field_schemas = {'customfield_10010': {'type': 'string', 'custom': 'com.atlassian.jira.plugin.system.customfieldtypes:textfield'}}
        client.read_fields.return_value = {'customfield_10010': None, 'attachment': []}
        with tempfile.TemporaryDirectory() as d:
            args = build_parser().parse_args(['--real-run', '--allow-same-field-ids'])
            row = {**source_row(field_id='customfield_10010', content='<p>본문</p>'), 'offset': 0, 'source_file': 'data.html'}
            with self.assertRaises(MigrationStageError) as err:
                process_export_row(row, args, client, Mock(), Path(d), {}, {})
            self.assertEqual(err.exception.error_type, 'UNSUPPORTED_ADF_FIELD')
            client.write_fields.assert_not_called()

    # Case 17: 이미지/첨부파일/텍스트 Silent Data Loss 감지 차단
    def test_17_silent_image_attachment_and_text_loss_blocked(self):
        empty_doc = {'type': 'doc', 'version': 1, 'content': [{'type': 'paragraph', 'content': [{'type': 'text', 'text': '제목만 남음'}]}]}
        with self.assertRaises(MigrationStageError) as img_err:
            check_content_preservation(
                '<p>제목만 남음 <img src="https://jira.example/secure/attachment/1/lost.png"></p>',
                empty_doc,
                [],
                dry_run=False,
                warnings=[],
            )
        self.assertEqual(img_err.exception.error_type, 'IMAGE_LOSS_DETECTED')

        with self.assertRaises(MigrationStageError) as att_err:
            check_content_preservation(
                '<p>제목만 남음 <migration-file data-ref="spec.pdf"></migration-file></p>',
                empty_doc,
                [],
                dry_run=False,
                warnings=[],
            )
        self.assertEqual(att_err.exception.error_type, 'ATTACHMENT_LOSS_DETECTED')

        with self.assertRaises(MigrationStageError) as txt_err:
            check_content_preservation(
                '<p>' + ('매우 중요한 상세 요구사항 원문 데이터입니다. ' * 20) + '</p>',
                {'type': 'doc', 'version': 1, 'content': [{'type': 'paragraph', 'content': []}]},
                [],
                dry_run=False,
                warnings=[],
            )
        self.assertEqual(txt_err.exception.error_type, 'TEXT_LOSS_DETECTED')

    # Case 18: INVALID_INPUT 진단 저장 및 results.jsonl 실패 필드 기록
    def test_18_invalid_input_saves_full_diagnostics_and_enriched_results_jsonl_without_retry(self):
        client = Mock(base_url='https://sandbox.example', verify=True)
        client.field_names = {'customfield_18991': '상세 내용'}
        client.field_schemas = {'customfield_18991': {'type': 'string', 'custom': 'com.atlassian.jira.plugin.system.customfieldtypes:textarea'}}
        client.read_fields.return_value = {'customfield_18991': None, 'attachment': []}
        put_err = RuntimeError('Jira PUT failed: HTTP 400 | {"errorMessages": ["INVALID_INPUT"]}')
        put_err.status_code = 400
        put_err.jira_errors = {'errorMessages': ['INVALID_INPUT']}
        client.write_fields.side_effect = put_err

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            export_path = write_export(root / 'data.html', [
                source_row(issue_key='ATCU-2640', field_id='customfield_28811', field_name='상세 내용', content='<p>테스트</p>'),
            ])
            map_path = root / 'map.json'
            map_path.write_text(json.dumps({'customfield_28811': 'customfield_18991'}), encoding='utf-8')
            parser = build_parser()
            args = normalize_args(parser.parse_args([
                '--input', str(export_path), '--output-dir', str(root),
                '--issue', 'ATCU-2640', '--field-map', str(map_path), '--real-run',
            ]), parser)
            rc = run_file_conversion(args, client)
            self.assertEqual(rc, 1)
            # Identical INVALID_INPUT payload must NOT be retried
            client.write_fields.assert_called_once()

            run_dirs = [p for p in root.iterdir() if p.is_dir()]
            self.assertEqual(len(run_dirs), 1)
            results_lines = (run_dirs[0] / 'results.jsonl').read_text(encoding='utf-8').strip().splitlines()
            rec = json.loads(results_lines[0])
            self.assertEqual(rec['status'], 'FAILED')
            self.assertEqual(rec['source_field'], 'customfield_28811')
            self.assertEqual(rec['field'], 'customfield_18991')
            self.assertEqual(rec['failure_stage'], 'CLOUD_WRITE')
            self.assertEqual(rec['error_type'], 'INVALID_INPUT')
            self.assertEqual(rec['http_status'], 400)
            self.assertEqual(rec['jira_errors'], {'errorMessages': ['INVALID_INPUT']})
            self.assertIsNotNone(rec['offset'])
            self.assertIsNotNone(rec['preview'])
            self.assertFalse(rec['write_accepted'])
            self.assertFalse(rec['verified'])

            snap = json.loads(Path(rec['preview']).read_text(encoding='utf-8'))
            diag = snap['diagnostics']
            self.assertEqual(diag['failure_stage'], 'CLOUD_WRITE')
            self.assertEqual(diag['error_type'], 'INVALID_INPUT')
            self.assertGreater(diag['adf_json_chars'], 0)
            self.assertGreater(diag['adf_utf8_bytes'], 0)
            self.assertIn('paragraph', diag['adf_node_counts'])

    # Case 19: 재조회 검증 실패 상태(VERIFICATION_FAILED) 및 체크포인트 완료 제외
    def test_19_verification_failed_status_excluded_from_completed_checkpoints(self):
        client = Mock(base_url='https://sandbox.example', verify=True)
        # Initial read returns None, PUT succeeds, readback still returns None (mismatch)
        client.read_fields.return_value = {'description': None, 'attachment': []}

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            export_path = write_export(root / 'data.html', [
                source_row(issue_key='CFMT-19', project_key='CFMT', field_id='description', content='<p>검증 테스트</p>', migration_status=''),
            ])
            parser = build_parser()
            args = normalize_args(parser.parse_args([
                '--input', str(export_path), '--output-dir', str(root),
                '--project', 'CFMT', '--real-run', '--workers', '1',
            ]), parser)
            with patch('convert_adf.time.sleep'):
                rc = run_file_conversion(args, client)
            self.assertEqual(rc, 1)

            run_dirs = [p for p in root.iterdir() if p.is_dir()]
            rec = json.loads((run_dirs[0] / 'results.jsonl').read_text(encoding='utf-8').splitlines()[0])
            self.assertEqual(rec['status'], 'VERIFICATION_FAILED')
            self.assertTrue(rec['write_accepted'])
            self.assertFalse(rec['verified'])

            cp_file = root / 'file_checkpoints.json'
            if cp_file.exists():
                cp_data = json.loads(cp_file.read_text(encoding='utf-8'))
                for ctx_id, ctx_records in cp_data.get('contexts', {}).items():
                    cp = Checkpoints(cp_file, ctx_id)
                    for key in ctx_records:
                        self.assertFalse(cp.should_resume(key))
                    cp.close()

    # Case 20: CONTENT_LIMIT_EXCEEDED 원본 첨부 및 축약 저장 / 첨부 실패 시 덮어쓰기 중단
    def test_20_content_limit_exceeded_attaches_html_preserves_links_and_aborts_if_attach_fails(self):
        rows_html = ''.join(
            f'<tr><td>신호_{i}</td><td><a href="https://example.com/sig/{i}">사양링크_{i}</a></td>'
            f'<td>{"상세 설명 데이터 " * 12}</td></tr>'
            for i in range(180)
        )
        big_html = f'<table><tr><th>신호명</th><th>링크</th><th>설명</th></tr>{rows_html}</table>'

        limit_err = RuntimeError('Jira PUT failed: HTTP 400 | {"errors": {"description": "CONTENT_LIMIT_EXCEEDED"}}')
        limit_err.status_code = 400
        limit_err.jira_errors = {'errors': {'description': 'CONTENT_LIMIT_EXCEEDED'}}

        # 20-A: Attachment upload fails -> must abort with ORIGINAL_HTML_ATTACHMENT_FAILED
        fail_client = Mock(base_url='https://sandbox.example', verify=True)
        fail_client.read_fields.return_value = {'description': None, 'attachment': []}
        fail_client.write_fields.side_effect = [limit_err, limit_err]
        fail_client.request.side_effect = RuntimeError('Attachment upload HTTP 500')

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            args = build_parser().parse_args(['--real-run'])
            row = {**source_row(issue_key='ATCU-2827', field_id='description', content=big_html), 'offset': 0, 'source_file': 'data.html'}
            with self.assertRaises(MigrationStageError) as ctx:
                process_export_row(row, args, fail_client, Mock(), root, {}, {})
            self.assertEqual(ctx.exception.error_type, 'ORIGINAL_HTML_ATTACHMENT_FAILED')
            self.assertEqual(fail_client.write_fields.call_count, 2)  # Original + Stage 1 clean; Stage 2 PUT aborted!

        # 20-B: Attachment upload succeeds -> fits <= 31,000 chars, preserves link marks, marks SUCCEEDED_WITH_WARNINGS, reuses HTML on re-run
        ok_client = Mock(base_url='https://sandbox.example', verify=True)
        saved_state = {'description': None, 'attachment': []}

        def read_fields_mock(issue_key, fields):
            return {k: saved_state.get(k) for k in fields}

        call_num = {'put': 0}

        def write_fields_mock(issue_key, fields):
            call_num['put'] += 1
            payload_str = json.dumps(fields['description'], ensure_ascii=False, separators=(',', ':'))
            if call_num['put'] <= 2 and len(payload_str) > 31000:
                raise limit_err
            self.assertLessEqual(len(payload_str), 31000)
            saved_state['description'] = fields['description']
            return 204

        upload_resp = Mock()
        upload_resp.json.return_value = [{'id': '9901', 'filename': 'ATCU-2827_Description.html'}]
        ok_client.read_fields.side_effect = read_fields_mock
        ok_client.write_fields.side_effect = write_fields_mock
        ok_client.request.return_value = upload_resp

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            args = build_parser().parse_args(['--real-run'])
            managers = {}
            row = {**source_row(issue_key='ATCU-2827', field_id='description', field_name='Description', content=big_html),
                   'offset': 0, 'source_file': 'data.html'}
            res1 = process_export_row(row, args, ok_client, Mock(), root, {}, managers)
            self.assertEqual(res1['status'], 'SUCCEEDED_WITH_WARNINGS')
            self.assertTrue(res1['verified'])
            self.assertIsNotNone(res1['compaction'])
            self.assertTrue(res1['compaction']['applied'])
            # Links inside kept table cells must be preserved!
            saved_json = json.dumps(saved_state['description'], ensure_ascii=False)
            self.assertIn('https://example.com/sig/0', saved_json)
            self.assertIn('ATCU-2827_Description.html', saved_json)
            self.assertEqual(ok_client.request.call_count, 1)  # 1 POST upload

            # Re-run on same issue manager: identical HTML attachment must be reused (no second POST!)
            call_num['put'] = 0
            res2 = process_export_row(row, args, ok_client, Mock(), root, {}, managers)
            self.assertEqual(res2['status'], 'SUCCEEDED_WITH_WARNINGS')
            post_calls = [c for c in ok_client.request.call_args_list if c.args and c.args[0] == 'POST']
            self.assertEqual(len(post_calls), 1)

    # Case 21: Cloud 중복 파일명 첨부파일 SHA-256 비교 매칭
    def test_21_duplicate_filename_attachments_matched_by_sha256_or_uploaded_safely(self):
        bytes_a = b'\x89PNG\r\n\x1a\n' + (100).to_bytes(4, 'big') + b'IHDR' + (320).to_bytes(4, 'big') + (240).to_bytes(4, 'big') + b'DATA_A'
        bytes_b = b'\x89PNG\r\n\x1a\n' + (100).to_bytes(4, 'big') + b'IHDR' + (320).to_bytes(4, 'big') + (240).to_bytes(4, 'big') + b'DATA_B'
        bytes_c = b'\x89PNG\r\n\x1a\n' + (100).to_bytes(4, 'big') + b'IHDR' + (320).to_bytes(4, 'big') + (240).to_bytes(4, 'big') + b'DATA_C'
        # Note: bytes_a, bytes_b, bytes_c all have the EXACT SAME byte size to verify we never match by filename+size alone!
        self.assertEqual(len(bytes_a), len(bytes_b))
        self.assertEqual(len(bytes_b), len(bytes_c))

        # 21-A: Same filename + same size, candidate 202 matches SHA-256 of source bytes_b (candidate 201 has bytes_a)
        cloud = Mock(base_url='https://cloud.example')
        source = Mock()
        src_resp = Mock(headers={'Content-Type': 'image/png'})
        src_resp.iter_content.return_value = [bytes_b]
        source.get.return_value = src_resp

        cand1_resp = Mock(iter_content=Mock(return_value=[bytes_a]))
        cand2_resp = Mock(iter_content=Mock(return_value=[bytes_b]))
        cloud.request.side_effect = [cand1_resp, cand2_resp, _redirect_to_uuid(MEDIA_UUID_2)]

        existing = [
            {'id': '201', 'filename': 'dup.png', 'size': len(bytes_a)},
            {'id': '202', 'filename': 'dup.png', 'size': len(bytes_b)},
        ]
        migrator = AttachmentMigrator(cloud, source, 'ATCU-3218', existing, dry_run=False)
        node = migrator('https://jira.example/secure/attachment/99/dup.png', image=True)
        self.assertEqual(node['content'][0]['attrs']['id'], MEDIA_UUID_2)
        self.assertEqual(migrator.actions[-1]['action'], 'reused')
        self.assertEqual(migrator.actions[-1]['id'], '202')
        self.assertEqual(migrator.actions[-1]['matched_by'], 'sha256')
        self.assertEqual(migrator.actions[-1]['sha256'], hashlib.sha256(bytes_b).hexdigest())

        # 21-B: Source has bytes_c (matches NEITHER 201 nor 202) -> uploads new attachment 203!
        src_resp_c = Mock(headers={'Content-Type': 'image/png'})
        src_resp_c.iter_content.return_value = [bytes_c]
        source.get.return_value = src_resp_c
        upload_resp = Mock()
        upload_resp.json.return_value = [{'id': '203', 'filename': 'dup.png'}]
        cloud.request.side_effect = [upload_resp, _redirect_to_uuid(MEDIA_UUID_1)]
        node_c = migrator('https://jira.example/secure/attachment/100/dup.png', image=True)
        self.assertEqual(node_c['content'][0]['attrs']['id'], MEDIA_UUID_1)
        self.assertEqual(migrator.actions[-1]['action'], 'uploaded')
        self.assertEqual(migrator.actions[-1]['reason'], 'distinct_sha256_from_existing_same_filename')

        # 21-C: Source download fails when duplicates exist -> must NOT guess; raises AMBIGUOUS_ATTACHMENT
        source_fail = Mock()
        source_fail.get.side_effect = FileNotFoundError('DC 404')
        source_fail.find_filename.side_effect = FileNotFoundError('DC 404')
        migrator_ambig = AttachmentMigrator(Mock(base_url='https://cloud.example'), source_fail, 'ATCU-4080', existing, dry_run=False)
        with self.assertRaises(MigrationStageError) as ambig_ctx:
            migrator_ambig('https://jira.example/secure/attachment/404/dup.png', image=True)
        self.assertEqual(ambig_ctx.exception.error_type, 'AMBIGUOUS_ATTACHMENT')

    # Case 22: SSL 기본값(검증 생략), --ca-bundle, --insecure(호환) 동작 검증
    def test_22_ssl_default_off_ca_bundle_and_insecure_behavior(self):
        parser = build_parser()
        default_args = parser.parse_args(['--issue', 'ATCU-2640', '--env', 'SANDBOX'])
        self.assertIs(ssl_verification(default_args), False)

        with tempfile.NamedTemporaryFile(suffix='.pem') as pem:
            ca_args = parser.parse_args(['--issue', 'ATCU-2640', '--ca-bundle', pem.name])
            self.assertEqual(ssl_verification(ca_args), pem.name)

        insecure_ops = parser.parse_args(['--issue', 'ATCU-2640', '--env', 'OPS', '--insecure', '--dry-run'])
        self.assertIs(ssl_verification(insecure_ops), False)


if __name__ == '__main__':
    unittest.main()
