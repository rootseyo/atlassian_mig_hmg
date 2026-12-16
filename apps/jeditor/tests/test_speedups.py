import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import convert_adf
from convert_adf import CloudClient, build_parser, normalize_args, process_export_row, verify_field_update
from export_helpers import write_export, source_row


def response(status=200, body=None):
    resp = Mock(status_code=status, headers={}, content=b'{}' if body is not None else b'')
    resp.json.return_value = body
    return resp


class CloudClientSpeedupTests(unittest.TestCase):
    def test_write_fields_returning_sends_return_issue_and_returns_fields(self):
        session = Mock()
        session.request.return_value = response(200, {'key': 'A-1', 'fields': {'description': {'type': 'doc'}}})
        client = CloudClient('https://cloud.example', ('u', 't'), session=session)
        status, observed = client.write_fields_returning('A-1', {'description': {'type': 'doc'}})
        self.assertEqual(status, 200)
        self.assertEqual(observed, {'description': {'type': 'doc'}})
        params = session.request.call_args.kwargs['params']
        self.assertEqual(params['returnIssue'], 'true')
        self.assertEqual(params['notifyUsers'], 'false')

    def test_write_fields_returning_without_body_falls_back(self):
        session = Mock()
        session.request.return_value = response(204, None)
        client = CloudClient('https://cloud.example', ('u', 't'), session=session)
        self.assertEqual(client.write_fields_returning('A-1', {}), (204, None))

    def test_read_fields_skips_expand_after_metadata_is_cached(self):
        session = Mock()
        session.request.return_value = response(200, {
            'fields': {'description': None},
            'names': {'description': '설명'},
            'schema': {'description': {'type': 'string', 'system': 'description'}}})
        client = CloudClient('https://cloud.example', ('u', 't'), session=session)
        convert_adf._read_issue_fields(client, 'A-1', ['description'], 'description')
        self.assertIn('expand', session.request.call_args.kwargs['params'])
        convert_adf._read_issue_fields(client, 'A-1', ['description'], 'description')
        self.assertNotIn('expand', session.request.call_args.kwargs['params'])
        self.assertEqual(client.field_names['description'], '설명')


class VerifyFromPutResponseTests(unittest.TestCase):
    def test_matching_put_response_needs_no_get(self):
        client = Mock()
        expected = {'type': 'doc', 'version': 1, 'content': []}
        result = verify_field_update(client, 'A-1', 'description', expected,
                                     initial_observed={'description': expected})
        self.assertTrue(result['matched'])
        client.read_fields.assert_not_called()

    def test_mismatching_put_response_rereads_with_get(self):
        client = Mock()
        expected = {'type': 'doc', 'version': 1, 'content': []}
        client.read_fields.return_value = {'description': expected}
        with patch('convert_adf.time.sleep'):
            result = verify_field_update(client, 'A-1', 'description', expected,
                                         initial_observed={'description': None})
        self.assertTrue(result['matched'])
        self.assertEqual(result['attempts'], 2)
        client.read_fields.assert_called_once()

    def test_put_response_without_field_uses_get(self):
        client = Mock()
        expected = {'type': 'doc', 'version': 1, 'content': []}
        client.read_fields.return_value = {'description': expected}
        result = verify_field_update(client, 'A-1', 'description', expected, initial_observed=None)
        self.assertTrue(result['matched'])
        client.read_fields.assert_called_once()


class ProcessRowReturnIssueTests(unittest.TestCase):
    def _run(self, *extra):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = write_export(root / 'data.html', [source_row()])
            parser = build_parser()
            args = normalize_args(parser.parse_args(['--input', str(path), '--output-dir', str(root),
                                                     '--issue', 'AAOSFRWDEV-543', '--real-run', *extra]), parser)
            client = Mock(spec=CloudClient)
            client.base_url = 'https://cloud.example'
            client.field_names, client.field_schemas = {}, {}
            client.has_field_metadata.return_value = False
            client.read_fields.return_value = {'description': None, 'attachment': []}

            def returning(key, fields):
                return 200, dict(fields)
            client.write_fields_returning.side_effect = returning
            def write(key, fields):
                client.read_fields.return_value = {**client.read_fields.return_value, **fields}
                return 204
            client.write_fields.side_effect = write
            row = {**source_row(content='<b>new</b>'), 'offset': 0, 'source_file': str(path)}
            result = process_export_row(row, args, client, Mock(), root, {}, {})
            return client, result

    def test_real_client_verifies_from_put_response(self):
        client, result = self._run()
        self.assertTrue(result['verified'])
        client.write_fields_returning.assert_called_once()
        client.write_fields.assert_not_called()
        self.assertEqual(client.read_fields.call_count, 1)  # initial read only, no readback GET

    def test_verify_get_option_keeps_separate_readback(self):
        client, _ = self._run('--verify-get')
        client.write_fields_returning.assert_not_called()
        client.write_fields.assert_called_once()
        self.assertEqual(client.read_fields.call_count, 2)


if __name__ == '__main__':
    unittest.main()
