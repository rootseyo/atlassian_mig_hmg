"""Jira 연결 없이 GET 응답으로 화면·필드 설정 경로를 검증한다."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from scan_cloud_renderer import Audit, has_content, pages, resolve_renderer, run


FID = 'customfield_42'


def page(*items):
    return {'values': list(items), 'isLast': True}


class Api:
    base_url = 'https://example.invalid'

    def __init__(self):
        self.calls = []
        self.routes = {
            'field': [{'id': FID, 'name': '본문</script>', 'schema': {'custom': 'textarea'}}],
            'project/AA': {'id': '10', 'key': 'AA', 'issueTypes': [{'id': '7', 'name': 'Bug'}]},
            'issue/AA-1': {'key': 'AA-1', 'fields': {
                'issuetype': {'id': '7', 'name': 'Bug'},
                FID: {'type': 'doc', 'content': [{'type': 'paragraph', 'content': [
                    {'type': 'text', 'text': 'PRIVATE BODY'}]}]}}},
            'config/fieldschemes/projects': page({'projectId': 10, 'schemeId': 11}),
            'config/fieldschemes/11/fields': page({
                'fieldId': FID, 'parameters': {'rendererType': 'atlassian-wiki-renderer'},
                'workTypeParameters': [{'workTypeId': 7, 'rendererType': 'jira-text-renderer'}],
                'restrictedToWorkTypes': ['7']}),
            'issuetypescreenscheme/project': page({'projectIds': ['10'], 'issueTypeScreenScheme': {'id': '22'}}),
            'issuetypescreenscheme/mapping': page(
                {'issueTypeScreenSchemeId': '22', 'issueTypeId': 'default', 'screenSchemeId': '30'}),
            'screenscheme': page({'id': 30, 'screens': {'default': 40, 'edit': 50}}),
            'screens/40/tabs': [{'id': 1}],
            'screens/40/tabs/1/fields': [],
            'screens/50/tabs': [{'id': 2}],
            'screens/50/tabs/2/fields': [{'id': FID}],
            f'field/{FID}/context/projectmapping': page({'contextId': '4', 'isGlobalContext': True}),
            f'field/{FID}/context/issuetypemapping': page({'contextId': '4', 'issueTypeId': '7'}),
        }

    def request(self, method, path, params):
        assert method == 'GET'
        route = path.removeprefix('/rest/api/3/')
        self.calls.append(route)
        assert route in self.routes, route
        value = self.routes[route]
        if isinstance(value, Exception):
            raise value
        response = Mock()
        response.json.return_value = value(params) if callable(value) else value
        return response


class RendererTests(unittest.TestCase):
    def test_latest_1000_stops_before_next_page(self):
        api = Api()
        sizes = []

        def search(params):
            self.assertEqual(params['jql'], 'project = "AA" ORDER BY created DESC, key DESC')
            start = int(params.get('nextPageToken', 0))
            sizes.append(params['maxResults'])
            self.assertLess(start, 1000)
            end = start + params['maxResults']
            return {'issues': [dict(api.routes['issue/AA-1'], key=f'AA-{2000-i}')
                               for i in range(start, end)],
                    'isLast': False, 'nextPageToken': str(end)}

        api.routes['search/jql'] = search
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(run(api, ['AA'], root, page_size=99), 0)
            self.assertEqual(sizes, [99] * 10 + [10])
            summary = json.loads((root / 'summary.json').read_text(encoding='utf-8'))
            self.assertEqual(summary['projects'][0]['issues'], 1000)
            self.assertIn('최대 1,000건', (root / 'report.html').read_text(encoding='utf-8'))

    def test_report_and_routing(self):
        api = Api()
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(run(api, ['AA'], root, 'AA-1'), 0)
            row = json.loads((root / 'results.jsonl').read_text(encoding='utf-8'))
            self.assertEqual(row['adf'], 1)
            self.assertEqual(row['example'], 'AA-1')
            self.assertTrue(row['context'] and row['edit'] and row['allowed'])
            self.assertFalse(row['view'])
            self.assertEqual(row['reasons'], ['일반 텍스트 렌더러', 'View 제외'])
            report = (root / 'report.html').read_text(encoding='utf-8')
            self.assertNotIn('본문</script>', report)
            self.assertNotIn('PRIVATE BODY', report)
            self.assertNotIn('PRIVATE BODY', json.dumps(row))

    def test_legacy_and_cache(self):
        api = Api()
        api.routes.update({
            'config/fieldschemes/projects': RuntimeError('HTTP 404'),
            'fieldconfigurationscheme/project': page({
                'projectIds': ['10'], 'fieldConfigurationScheme': {'id': '11'}}),
            'fieldconfigurationscheme/mapping': page(
                {'fieldConfigurationSchemeId': '11', 'issueTypeId': 'default', 'fieldConfigurationId': '8'},
                {'fieldConfigurationSchemeId': '11', 'issueTypeId': '7', 'fieldConfigurationId': '9'}),
            'fieldconfiguration/9/fields': page({'id': FID, 'isHidden': True, 'renderer': 'wiki-renderer'}),
        })
        audit = Audit(api, {FID: 'field'})
        for _ in range(2):
            mode, cid, items = audit.configuration('10', '7')
            self.assertEqual((mode, cid), ('legacy', '9'))
            self.assertEqual(resolve_renderer(items[FID], '7', False), ('wiki-renderer', True, None))
        self.assertEqual(api.calls.count('fieldconfiguration/9/fields'), 1)

    def test_context_requires_same_context_id(self):
        api = Api()
        api.routes[f'field/{FID}/context/issuetypemapping'] = page({'contextId': '5', 'isAnyIssueType': True})
        self.assertFalse(Audit(api, {}).context(FID, '10', '7'))

    def test_restricted_types_and_empty_adf(self):
        item = {'parameters': {'rendererType': 'atlassian-wiki-renderer'}, 'restrictedToWorkTypes': [8]}
        self.assertEqual(resolve_renderer(item, '7', True), ('atlassian-wiki-renderer', None, False))
        self.assertFalse(has_content({'type': 'doc', 'content': [{'type': 'paragraph'}]}))
        self.assertTrue(has_content({'type': 'doc', 'content': [{'type': 'media'}]}))

    def test_permission_error_is_not_missing(self):
        api = Api()
        api.routes['screens/40/tabs'] = RuntimeError('HTTP 403')
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(run(api, ['AA'], root, 'AA-1'), 1)
            row = json.loads((root / 'results.jsonl').read_text(encoding='utf-8'))
            self.assertIsNone(row['view'])
            self.assertNotIn('View 제외', row['reasons'])
            self.assertIn('HTTP 403', (root / 'summary.json').read_text(encoding='utf-8'))

    def test_pagination(self):
        api = Api()
        api.routes['items'] = lambda p: {'startAt': p['startAt'], 'values': [p['startAt']], 'total': 2}
        self.assertEqual(list(pages(api, 'items')), [0, 1])
        api.routes['items'] = {'startAt': 0, 'values': [1], 'isLast': False}
        with self.assertRaises(ValueError):
            list(pages(api, 'items'))

    def test_parallel_projects_share_settings_and_write_complete_rows(self):
        from threading import Barrier

        api = Api()
        both = Barrier(2)

        def search(params):
            key = params['jql'].split('"')[1]
            both.wait(timeout=5)
            return {'issues': [dict(api.routes['issue/AA-1'], key=key + '-1')], 'isLast': True}

        api.routes['search/jql'] = search
        api.routes['project/BB'] = dict(api.routes['project/AA'], key='BB', id='20')
        api.routes['project/CC'] = RuntimeError('HTTP 403')
        api.routes['config/fieldschemes/projects']['values'].append({'projectId': 20, 'schemeId': 11})
        api.routes['issuetypescreenscheme/project']['values'][0]['projectIds'].append('20')
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(run(api, ['AA', 'BB', 'CC'], root, workers=2), 1)
            rows = [json.loads(line) for line in (root / 'results.jsonl').read_text(encoding='utf-8').splitlines()]
            self.assertCountEqual([r['example'] for r in rows], ['AA-1', 'BB-1'])
            summary = json.loads((root / 'summary.json').read_text(encoding='utf-8'))
            self.assertEqual(summary['workers'], 2)
            self.assertEqual([s['error'] for s in summary['projects']], ['', '', 'HTTP 403'])
            self.assertEqual(summary['totals']['점검 대상'], 2)
        for route in ('config/fieldschemes/11/fields', 'screens/40/tabs/1/fields',
                      f'field/{FID}/context/projectmapping'):
            self.assertEqual(api.calls.count(route), 1)

    def test_auth_failure_stops_new_projects(self):
        from threading import Barrier
        from migration_attachments import JiraAccessError

        api = Api()
        both = Barrier(2)

        def unauthorized(params):
            both.wait(timeout=5)
            raise JiraAccessError('HTTP 401', 401)

        api.routes['project/AA'] = api.routes['project/BB'] = unauthorized
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(JiraAccessError):
                run(api, ['AA', 'BB', 'CC'], root, workers=2)
            self.assertNotIn('project/CC', api.calls)
            summary = json.loads((root / 'summary.json').read_text(encoding='utf-8'))
            self.assertEqual(summary['projects'][2]['error'], '미실행')
            self.assertTrue((root / 'report.html').exists())
