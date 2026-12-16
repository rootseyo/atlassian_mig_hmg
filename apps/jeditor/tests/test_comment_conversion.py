"""Comment conversion: match the migrated Cloud comment, update it in place, never guess."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from adf_validation import MigrationStageError, validate_adf_document
from convert_adf import (CloudClient, build_parser, check_accounts, match_cloud_comment, normalize_args,
                         process_comment_rows, run_file_conversion)


def raw_html_body(text):
    """How a migrated JEditor comment looks in Cloud before conversion: the HTML as plain text."""
    return {'type': 'doc', 'version': 1, 'content': [{'type': 'paragraph', 'content': [{'type': 'text', 'text': text}]}]}


def cloud_comment(cid, created, text, **extra):
    return {'id': str(cid), 'created': created, 'body': raw_html_body(text), **extra}


def comment_row(content, created, index=0, total=1, cid='9001', key='A-1', offset=0):
    return {'project_key': 'A', 'issue_key': key, 'field_id': 'comment', 'field_name': 'Comment', 'content': content,
            'migration_status': '', 'comment_id': cid, 'comment_created': created, 'comment_index': str(index),
            'comment_total': str(total), 'offset': offset, 'source_file': 'data_comments.jsonl'}


def make_args(directory, *extra):
    path = Path(directory) / 'data_comments.jsonl'
    path.write_text('', encoding='utf-8')
    parser = build_parser()
    return normalize_args(parser.parse_args(['--input', str(path), '-o', directory, *extra]), parser)


class FakeComments:
    def __init__(self, comments):
        self.comments = {c['id']: c for c in comments}
        self.order = [c['id'] for c in comments]
        self.puts = []

    def install(self, client):
        client.base_url, client.verify = 'https://cloud.example', True
        client.field_names, client.field_schemas = {}, {}
        client.list_comments.side_effect = lambda key: [self.comments[i] for i in self.order]
        client.read_comment.side_effect = lambda key, cid: self.comments[str(cid)]
        client.read_fields.side_effect = lambda key, fields, expand=True: {'attachment': [], 'created': '2024-01-01T00:00:00.000+0900'}
        client.update_comment.side_effect = self.update
        return client

    def update(self, key, cid, body, visibility=None):
        self.puts.append((str(cid), visibility))
        self.comments[str(cid)] = {**self.comments[str(cid)], 'body': body}
        return 200, self.comments[str(cid)]


class MatchTests(unittest.TestCase):
    def test_exact_created_time(self):
        comments = [cloud_comment(1, '2024-03-01T10:00:00.000+0900', 'x'), cloud_comment(2, '2024-03-01T10:22:33.000+0900', 'y')]
        found, method = match_cloud_comment(comment_row('<p>y</p>', '2024-03-01 10:22:33.0'), comments)
        self.assertEqual((found['id'], method), ('2', 'created'))

    def test_same_time_uses_position(self):
        comments = [cloud_comment(1, '2024-03-01T10:22:33.000+0900', 'a'), cloud_comment(2, '2024-03-01T10:22:33.000+0900', 'b')]
        found, _ = match_cloud_comment(comment_row('<p>b</p>', '2024-03-01 10:22:33', index=1, total=2), comments)
        self.assertEqual(found['id'], '2')

    def test_timezone_shift_needs_similar_text(self):
        comments = [cloud_comment(1, '2024-03-01T01:22:33.000+0000', '<p>배포 결과 공유드립니다</p>')]
        found, method = match_cloud_comment(comment_row('<p>배포 결과 공유드립니다</p>', '2024-03-01 10:22:33'), comments)
        self.assertEqual(found['id'], '1')
        self.assertIn('시간대', method)
        with self.assertRaises(MigrationStageError):
            match_cloud_comment(comment_row('<p>전혀 다른 내용입니다 완전히</p>', '2024-03-01 10:22:33'), comments)

    def test_no_time_match_and_count_differs_fails(self):
        comments = [cloud_comment(1, '2024-05-05T09:00:00.000+0900', 'a')]
        with self.assertRaises(MigrationStageError) as ctx:
            match_cloud_comment(comment_row('<p>a</p>', '2024-03-01 10:22:33', index=0, total=2), comments)
        self.assertEqual(ctx.exception.failure_stage, 'COMMENT_MATCH')

    def test_position_fallback_when_counts_agree_and_text_alike(self):
        comments = [cloud_comment(1, '2024-05-05T09:00:07.000+0900', '<p>hello world text</p>')]
        found, method = match_cloud_comment(comment_row('<p>hello world text</p>', '', index=0, total=1), comments)
        self.assertEqual((found['id'], method), ('1', 'index'))

    def test_already_matched_comment_not_reused(self):
        comments = [cloud_comment(1, '2024-03-01T10:22:33.000+0900', 'a')]
        with self.assertRaises(MigrationStageError):
            match_cloud_comment(comment_row('<p>a</p>', '2024-03-01 10:22:33'), comments, taken={'1'})


class ProcessCommentTests(unittest.TestCase):
    def run_rows(self, fake, rows, *extra):
        with tempfile.TemporaryDirectory() as directory:
            args = make_args(directory, *extra)
            client = fake.install(Mock(spec=CloudClient))
            return process_comment_rows(rows, args, client, Mock(), Path(directory), {})

    def test_real_run_updates_comment_and_keeps_visibility(self):
        visibility = {'type': 'role', 'value': 'Developers'}
        fake = FakeComments([cloud_comment(1, '2024-03-01T10:22:33.000+0900', '<b>done</b>', visibility=visibility)])
        [result] = self.run_rows(fake, [comment_row('<b>done</b>', '2024-03-01 10:22:33')], '--real-run')
        self.assertEqual(result['status'], 'SUCCEEDED', result)
        self.assertTrue(result['verified'])
        self.assertEqual(fake.puts, [('1', visibility)])
        self.assertEqual(fake.comments['1']['body']['content'][0]['content'][0]['marks'], [{'type': 'strong'}])

    def test_second_run_skips_unchanged(self):
        fake = FakeComments([cloud_comment(1, '2024-03-01T10:22:33.000+0900', '<b>done</b>')])
        row = comment_row('<b>done</b>', '2024-03-01 10:22:33')
        self.run_rows(fake, [dict(row)], '--real-run')
        [result] = self.run_rows(fake, [dict(row)], '--real-run')
        self.assertTrue(result['write_skipped'])
        self.assertEqual(len(fake.puts), 1)

    def test_dry_run_writes_nothing(self):
        fake = FakeComments([cloud_comment(1, '2024-03-01T10:22:33.000+0900', '<b>done</b>')])
        [result] = self.run_rows(fake, [comment_row('<b>done</b>', '2024-03-01 10:22:33')])
        self.assertEqual(result['status'], 'PREVIEW')
        self.assertEqual(fake.puts, [])

    def test_unmatched_comment_fails_without_write(self):
        fake = FakeComments([cloud_comment(1, '2030-01-01T00:00:01.000+0900', 'other')])
        [result] = self.run_rows(fake, [comment_row('<b>done</b>', '2024-03-01 10:22:33', total=3)], '--real-run')
        self.assertEqual((result['status'], result['failure_stage']), ('FAILED', 'COMMENT_MATCH'))
        self.assertEqual(fake.puts, [])

    def test_oversized_comment_is_compacted_with_original_html_attachment(self):
        # 실제 실패: 표 924행 댓글 ADF 853,422자 → COMMENT_TOO_LARGE 로 저장 불가
        big = '<p>API diff</p><table>' + ''.join(f'<tr><td>com.example.api.Class{i}</td><td>method{i}(String a, int b)</td>'
                                                  f'<td>삭제됨 {i}</td></tr>' for i in range(900)) + '</table>'
        fake = FakeComments([cloud_comment(1, '2024-03-01T10:22:33.000+0900', big[:2000])])
        with patch('convert_adf._upload_issue_attachment', return_value=True) as upload:
            [result] = self.run_rows(fake, [comment_row(big, '2024-03-01 10:22:33', cid='6533609')], '--real-run')
        self.assertEqual(result['status'], 'SUCCEEDED_WITH_WARNINGS', result)
        self.assertEqual(upload.call_args.args[2], 'A-1_comment_6533609.html')
        self.assertEqual(upload.call_args.args[3], big)                       # 원본 HTML 전체를 첨부
        saved = fake.comments['1']['body']
        self.assertLessEqual(len(json.dumps(saved, ensure_ascii=False, separators=(',', ':'))), 32767)
        self.assertIn('A-1_comment_6533609.html', json.dumps(saved, ensure_ascii=False))
        self.assertTrue(any('원본 HTML' in w for w in result['warnings']))

    def test_oversized_comment_preview_does_not_upload(self):
        big = '<table>' + '<tr><td>x' * 1 + '</td></tr>' + ''.join(f'<tr><td>row {i} value</td><td>{i}</td></tr>' for i in range(2500)) + '</table>'
        fake = FakeComments([cloud_comment(1, '2024-03-01T10:22:33.000+0900', 'old')])
        with patch('convert_adf._upload_issue_attachment') as upload:
            [result] = self.run_rows(fake, [comment_row(big, '2024-03-01 10:22:33')])
        upload.assert_not_called()
        self.assertEqual(result['status'], 'PREVIEW', result)
        self.assertEqual(fake.puts, [])

    def test_comment_list_failure_fails_rows(self):
        fake = FakeComments([])
        rows = [comment_row('<b>a</b>', '2024-03-01 10:22:33')]
        with tempfile.TemporaryDirectory() as directory:
            args = make_args(directory, '--real-run')
            client = fake.install(Mock(spec=CloudClient))
            client.list_comments.side_effect = RuntimeError('Jira GET failed: HTTP 404')
            [result] = process_comment_rows(rows, args, client, Mock(), Path(directory), {})
        self.assertEqual((result['status'], result['failure_stage']), ('FAILED', 'COMMENT_READ'))

    def test_comment_images_and_attachment_links_do_not_download_or_upload(self):
        html_body = (
            '<p>캡처 확인 부탁드립니다.</p>'
            '<p><img src="https://dc.example/plugins/servlet/jeditor_file_provider?imgId=ck1&amp;fileName=screen.png"></p>'
            '<p><img src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAUA"></p>'
            '<p>!wiki_only.png!</p>'
            '<p>[^attached_spec.xlsx]</p>'
            '<p><span style="color:#0000ff"><a href="https://dc.example/secure/attachment/99/plan.pptx">안건 첨부</a></span></p>'
        )
        fake = FakeComments([cloud_comment(1, '2024-03-01T10:22:33.000+0900', html_body)])
        with tempfile.TemporaryDirectory() as directory:
            args = make_args(directory, '--real-run')
            client = fake.install(Mock(spec=CloudClient))
            source = Mock()
            source.configs = {'OPS': {'url': 'https://dc.example'}}
            [result] = process_comment_rows(
                [comment_row(html_body, '2024-03-01 10:22:33', cid='7001')],
                args, client, source, Path(directory), {},
            )
        self.assertEqual(result['status'], 'SUCCEEDED', result)
        self.assertEqual(result['warnings'], [])
        source.get.assert_not_called()
        source.find_filename.assert_not_called()
        client.read_fields.assert_not_called()
        client.request.assert_not_called()
        saved = fake.comments['1']['body']
        validate_adf_document(saved, issue_key='A-1', field_id='comment')
        serialized = json.dumps(saved, ensure_ascii=False)
        self.assertNotIn('"mediaSingle"', serialized)
        self.assertNotIn('dc.example', serialized)
        self.assertIn('https://cloud.example/plugins/servlet/jeditor_file_provider?imgId=ck1&fileName=screen.png', serialized)
        self.assertIn('https://cloud.example/secure/attachment/99/plan.pptx', serialized)
        self.assertIn('안건 첨부', serialized)
        self.assertIn('wiki_only.png', serialized)
        self.assertIn('attached_spec.xlsx', serialized)
        self.assertIn('[인라인 이미지]', serialized)

    def test_oversized_comment_with_images_uploads_only_html_without_image_downloads(self):
        big = (
            '<p><img src="https://dc.example/plugins/servlet/jeditor_file_provider?imgId=ck1&amp;fileName=img.png"></p>'
            '<table>' + ''.join(f'<tr><td>항목_{i}</td><td>{"상세 설명 내용 " * 8}</td></tr>' for i in range(600)) + '</table>'
        )
        fake = FakeComments([cloud_comment(1, '2024-03-01T10:22:33.000+0900', 'old')])
        with tempfile.TemporaryDirectory() as directory:
            args = make_args(directory, '--real-run')
            client = fake.install(Mock(spec=CloudClient))
            upload_resp = Mock()
            upload_resp.json.return_value = [{'id': '5501', 'filename': 'A-1_comment_8801.html'}]
            client.request.return_value = upload_resp
            source = Mock()
            source.configs = {'OPS': {'url': 'https://dc.example'}}
            [result] = process_comment_rows(
                [comment_row(big, '2024-03-01 10:22:33', cid='8801')],
                args, client, source, Path(directory), {},
            )
        self.assertEqual(result['status'], 'SUCCEEDED_WITH_WARNINGS', result)
        source.get.assert_not_called()
        # Only one POST /attachments for the >32k raw HTML file, never GET /attachment/content
        self.assertEqual(client.request.call_count, 1)
        self.assertEqual(client.request.call_args.args[0], 'POST')
        self.assertTrue(client.request.call_args.args[1].endswith('/attachments'))
        uploaded_bytes = client.request.call_args.kwargs['files']['file'][1]
        self.assertIn(b'https://cloud.example/plugins/servlet/jeditor_file_provider', uploaded_bytes)

    def test_server_side_content_limit_error_triggers_html_attachment_and_compaction(self):
        rows_html = ''.join(f'<tr><td>신호_{i}</td><td>{"설명 데이터 " * 6}</td></tr>' for i in range(180))
        medium_html = f'<table><tr><th>신호</th><th>설명</th></tr>{rows_html}</table>'
        fake = FakeComments([cloud_comment(1, '2024-03-01T10:22:33.000+0900', 'old')])

        def strict_update(key, cid, body, visibility=None):
            size = len(json.dumps(body, ensure_ascii=False, separators=(',', ':')))
            if size > 18000:
                err = RuntimeError('Jira PUT failed: HTTP 400 | CONTENT_LIMIT_EXCEEDED')
                err.status_code = 400
                err.jira_errors = {'errors': {'comment': 'CONTENT_LIMIT_EXCEEDED'}}
                raise err
            return fake.update(key, cid, body, visibility)

        with tempfile.TemporaryDirectory() as directory, \
             patch('convert_adf._upload_issue_attachment', return_value=True) as upload:
            args = make_args(directory, '--real-run')
            client = fake.install(Mock(spec=CloudClient))
            client.update_comment.side_effect = strict_update
            [result] = process_comment_rows(
                [comment_row(medium_html, '2024-03-01 10:22:33', cid='9902')],
                args, client, Mock(), Path(directory), {},
            )
        self.assertEqual(result['status'], 'SUCCEEDED_WITH_WARNINGS', result)
        upload.assert_called_once()
        self.assertEqual(upload.call_args.args[2], 'A-1_comment_9902.html')
        saved = fake.comments['1']['body']
        self.assertLessEqual(len(json.dumps(saved, ensure_ascii=False, separators=(',', ':'))), 18000)


class EndToEndTests(unittest.TestCase):
    def test_comments_file_is_converted_per_issue(self):
        rows = [comment_row('<b>one</b>', '2024-03-01 10:00:00', index=0, total=2, cid='11'),
                comment_row('<i>two</i>', '2024-03-01 11:00:00', index=1, total=2, cid='12')]
        fake = FakeComments([cloud_comment(101, '2024-03-01T10:00:00.000+0900', '<b>one</b>'),
                             cloud_comment(102, '2024-03-01T11:00:00.000+0900', '<i>two</i>')])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'data_comments.jsonl'
            path.write_text(''.join(json.dumps({k: v for k, v in r.items() if k not in ('offset', 'source_file')},
                                               ensure_ascii=False) + '\n' for r in rows), encoding='utf-8')
            args = build_parser().parse_args(['--input', str(path), '-o', directory, '--real-run', '--workers', '2'])
            client = fake.install(Mock(spec=CloudClient))
            client.has_field_metadata.return_value = False
            with patch('convert_adf.load_field_map', return_value={}), \
                 patch('migration_attachments.source_configs', return_value={}), \
                 patch('migration_attachments.SourceClient', return_value=Mock()), \
                 patch('convert_adf.progress_status'):
                self.assertEqual(run_file_conversion(args, client), 0)
            self.assertEqual(sorted(cid for cid, _ in fake.puts), ['101', '102'])
            self.assertEqual(client.list_comments.call_count, 1)        # one comment list per issue
            client.search_fields.assert_not_called()
            client.read_fields.assert_not_called()
            records = [json.loads(line) for report in root.glob('*/results.jsonl')
                       for line in report.read_text().splitlines()]
            self.assertEqual(sorted(r['status'] for r in records), ['SUCCEEDED'] * 2)

    def test_comment_only_run_skips_bulk_jql_and_tolerates_dc_down(self):
        row = comment_row('<b>only comment</b>', '2024-03-01 10:00:00', cid='11')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'data_comments.jsonl'
            path.write_text(json.dumps({k: v for k, v in row.items() if k not in ('offset', 'source_file')},
                                       ensure_ascii=False) + '\n', encoding='utf-8')
            session = Mock()
            cloud_resp = Mock(status_code=200, headers={})
            cloud_resp.json.return_value = {'accountId': 'cloud-acc'}
            session.request.return_value = cloud_resp
            real_client = CloudClient('https://cloud.example', ('u', 't'), session=session)
            self.addCleanup(real_client.close)

            dc_configs = {'OPS': {'url': 'https://dc.example', 'candidates': [{'label': 'PAT', 'headers': {}, 'auth': None}]}}
            dc_fail = Mock(status_code=403, headers={'Content-Type': 'application/json'})
            args = build_parser().parse_args(['--input', str(path), '-o', directory, '--real-run'])
            with patch('migration_attachments.source_configs', return_value=dc_configs), \
                 patch('requests.Session') as dc_sess:
                dc_sess.return_value.get.return_value = dc_fail
                # Even though DC returns 403, comment-only input does not abort real-run
                check_accounts(args, real_client)

            fake = FakeComments([cloud_comment(101, '2024-03-01T10:00:00.000+0900', '<b>only comment</b>')])
            with patch.object(real_client, 'list_comments', side_effect=fake.install(Mock()).list_comments), \
                 patch.object(real_client, 'update_comment', side_effect=fake.update), \
                 patch.object(real_client, 'search_fields') as bulk_search, \
                 patch.object(real_client, 'read_fields') as read_fields, \
                 patch('convert_adf.load_field_map', return_value={}), \
                 patch('migration_attachments.source_configs', return_value={}), \
                 patch('migration_attachments.SourceClient', return_value=Mock()), \
                 patch('convert_adf.progress_status'):
                self.assertEqual(run_file_conversion(args, real_client), 0)
            bulk_search.assert_not_called()
            read_fields.assert_not_called()


if __name__ == '__main__':
    unittest.main()
