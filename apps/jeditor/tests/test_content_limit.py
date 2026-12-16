import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from convert_adf import _COMPACTION_TARGETS, _is_content_limit_error, build_parser, process_export_row
from export_helpers import source_row


def _error(message, errors):
    error = RuntimeError(f'Jira PUT failed: HTTP 400 | {json.dumps({"errors": errors})}')
    error.status_code = 400
    error.jira_errors = {'errors': errors}
    return error


TOO_LARGE = ('The Atlassian Document Format (ADF) value is too large. '
             'It exceeds the allowed limit of 1048576 bytes in UTF-8.')


class ContentLimitDetectionTest(unittest.TestCase):
    def test_one_megabyte_error_counts_as_size_error(self):
        self.assertTrue(_is_content_limit_error(_error('', {'customfield_17926': TOO_LARGE})))
        self.assertTrue(_is_content_limit_error(_error('', {'description': 'CONTENT_LIMIT_EXCEEDED'})))
        self.assertFalse(_is_content_limit_error(_error('', {'customfield_1': 'Detailed Specification is required.'})))


class StricterCloudCountTest(unittest.TestCase):
    """Cloud 가 우리 계산보다 엄격하게 셀 때 (예: 31,000자로 줄여도 거부) 더 작게 다시 시도한다."""

    def test_retries_with_smaller_targets_until_cloud_accepts(self):
        rows_html = ''.join(f'<tr><td>신호_{i}</td><td>{"상세 설명 데이터 " * 12}</td></tr>' for i in range(400))
        big_html = f'<table><tr><th>신호명</th><th>설명</th></tr>{rows_html}</table>'
        cloud_limit = 20000  # 우리 계산 기준 20,000자를 넘으면 거부하는 Cloud
        saved, sizes = {'description': None, 'attachment': []}, []

        def write_fields(issue_key, fields):
            size = len(json.dumps(fields['description'], ensure_ascii=False, separators=(',', ':')))
            sizes.append(size)
            if size > 1_000_000:
                raise _error('', {'description': TOO_LARGE})
            if size > cloud_limit:
                raise _error('', {'description': 'CONTENT_LIMIT_EXCEEDED'})
            saved['description'] = fields['description']
            return 204

        client = Mock(base_url='https://sandbox.example', verify=True)
        client.read_fields.side_effect = lambda key, fields: {k: saved.get(k) for k in fields}
        client.write_fields.side_effect = write_fields
        upload = Mock()
        upload.json.return_value = [{'id': '9901', 'filename': 'ATCU-1_Description.html'}]
        client.request.return_value = upload

        with tempfile.TemporaryDirectory() as d:
            args = build_parser().parse_args(['--real-run'])
            row = {**source_row(issue_key='ATCU-1', field_id='description', content=big_html),
                   'offset': 0, 'source_file': 'data.html'}
            result = process_export_row(row, args, client, Mock(), Path(d), {}, {})

        self.assertEqual(result['status'], 'SUCCEEDED_WITH_WARNINGS')
        self.assertLessEqual(sizes[-1], cloud_limit)
        self.assertEqual(result['compaction']['target_adf_chars'], 16000)
        self.assertIn(16000, _COMPACTION_TARGETS)
        self.assertEqual(client.request.call_count, 1)  # 원본 HTML 첨부는 한 번만


if __name__ == '__main__':
    unittest.main()
