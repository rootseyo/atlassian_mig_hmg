"""Run in the separate test environment: python -m unittest discover -s tests -p test_default_value_policy.py"""
import tempfile
from pathlib import Path
import unittest
from default_value_policy import (
    Policy,
    default_state,
    build_cloud_custom_field_url,
    build_cloud_edit_renderer_url,
    build_cloud_field_configurations_url,
    build_cloud_edit_custom_field_url,
    build_dc_custom_field_url,
    build_dc_edit_custom_field_url,
    build_dc_edit_renderer_url,
    build_dc_field_layout_url,
    build_layout_and_renderer_resolver,
    enrich_snapshot_dc_urls,
    enrich_snapshot_cloud_urls,
    resolve_dc_url,
    resolve_target_projects,
    load_cloud_field_mapping,
    load_cloud_env_urls,
    write_default_html,
    parse_html_to_snapshot,
    save_snapshot,
    save_json,
    save_jsonl,
    read_snapshot,
    load_snapshot,
    source_identity,
    has_html_content,
    is_html_target_row,
)


class PolicyTests(unittest.TestCase):
    def row(self, xml='<string></string>', issue_type=None):
        return dict(project_key='ATCU', field_id='customfield_1', context_id=1,
                    context_scope='Project', field_configuration_id=10,
                    default_value_id=20, default_value_xml=xml, issue_type_id=issue_type)

    def snapshot(self, rows):
        return dict(captured_at='test', environment='ops', checked_projects=['ATCU'],
                    defaults=rows, default_layout_ids=['100'], issue_type_ids=['1', '2'],
                    renderer_schemes=[dict(project_key='ATCU', scheme_id=None)],
                    renderer_items=[dict(layout_id='100', field_id='customfield_1', renderer='jeditor-renderer')],
                    create_screen_inventory_version=3, create_screen_checked_projects=['ATCU'],
                    create_screen_items=[dict(project_key='ATCU', screen_scheme_id=10, route_id=20,
                        issue_type_id=None, screen_id=30, screen_name='Create', tab_name='Main', field_id='customfield_1')])

    def record(self, types=None):
        return dict(project='ATCU', settings_validation={'normalized': {
            'autofill_fields': ['customfield_1'], 'autofill_types': types or ['1']}})

    def test_report_excludes_empty_content_even_with_stale_present_state(self):
        empty = self.row('<string>&lt;p&gt;&amp;nbsp;&lt;br&gt;&lt;/p&gt;</string>')
        empty.update(field_id='customfield_901', field_name='EmptyMarker', value_state='PRESENT')
        filled = self.row('<string>&lt;p&gt;내용&lt;/p&gt;</string>')
        filled.update(field_id='customfield_902', field_name='FilledMarker', value_state='PRESENT')
        snapshot = self.snapshot([empty, filled])
        with tempfile.TemporaryDirectory() as folder:
            for html_only in (True, False):
                path = Path(folder) / 'report.html'
                write_default_html(path, snapshot, cloud_info={'dc_url': '', 'env': 'none'}, html_only=html_only)
                report = path.read_text(encoding='utf-8')
                self.assertNotIn('EmptyMarker', report)
                self.assertIn('FilledMarker', report)
        self.assertEqual(len(snapshot['defaults']), 2)

    def test_empty_html_and_text(self):
        self.assertEqual(default_state(self.row('<string>&lt;p&gt;&lt;br&gt;&lt;/p&gt;</string>')), 'EMPTY')
        self.assertEqual(default_state(self.row('<string>일반 텍스트</string>')), 'PRESENT')
        self.assertEqual(default_state(self.row('<string>0</string>')), 'PRESENT')
        self.assertEqual(default_state(self.row('<unknown/>')), 'UNKNOWN')
        self.assertEqual(default_state(self.row('<broken')), 'UNKNOWN')
        self.assertEqual(default_state(self.row('<long>10001</long>')), 'EMPTY')
        self.assertEqual(default_state(self.row('<double>10.5</double>')), 'EMPTY')
        self.assertEqual(default_state(self.row('<list><long>10001</long></list>')), 'EMPTY')

    def test_default_priority(self):
        result = Policy(self.snapshot([self.row('<string>기본값</string>')])).evaluate(self.record())
        self.assertEqual(result['status'], 'DEFAULT_VALUE_PRIORITY')

    def test_partial_overlap_does_not_pass(self):
        rows = [self.row('<string>값</string>', '1'), self.row('<string/>', '2')]
        result = Policy(self.snapshot(rows)).evaluate(self.record(['ALL']))
        self.assertEqual(result['status'], 'PARTIAL_DEFAULT_VALUE')

    def test_renderer_and_coverage(self):
        snapshot = self.snapshot([self.row()])
        self.assertEqual(Policy(snapshot).evaluate(self.record())['status'], 'PASS')
        snapshot['renderer_items'][0]['renderer'] = 'wiki-renderer'
        self.assertEqual(Policy(snapshot).evaluate(self.record())['status'], 'NOT_JEDITOR_RENDERER')
        snapshot['checked_projects'] = []
        self.assertEqual(Policy(snapshot).evaluate(self.record())['status'], 'UNKNOWN')

    def test_missing_context_is_unknown(self):
        self.assertEqual(Policy(self.snapshot([])).evaluate(self.record())['status'], 'UNKNOWN')

    def test_issue_specific_renderer_overrides_default(self):
        snapshot = self.snapshot([self.row()])
        snapshot['renderer_schemes'] = [
            dict(project_key='ATCU', scheme_id=1, issue_type_id=None, layout_id=100),
            dict(project_key='ATCU', scheme_id=1, issue_type_id='1', layout_id=200)]
        snapshot['renderer_items'].append(dict(layout_id=200, field_id='customfield_1', renderer='wiki-renderer'))
        self.assertEqual(Policy(snapshot).evaluate(self.record())['status'], 'NOT_JEDITOR_RENDERER')
        self.assertEqual(Policy(snapshot).evaluate(self.record(['2']))['status'], 'PASS')

    def test_build_dc_custom_field_url(self):
        url = build_dc_custom_field_url("https://jira-ops.example.com", "13164")
        self.assertEqual(url, "https://jira-ops.example.com/secure/admin/ConfigureCustomField!default.jspa?customFieldId=13164")
        # customfield_ prefix 허용
        url_prefixed = build_dc_custom_field_url("https://jira-ops.example.com/", "customfield_13164")
        self.assertEqual(url_prefixed, "https://jira-ops.example.com/secure/admin/ConfigureCustomField!default.jspa?customFieldId=13164")
        # 빈 값 및 유효하지 않은 ID 방어
        self.assertEqual(build_dc_custom_field_url("", "13164"), "")
        self.assertEqual(build_dc_custom_field_url("https://jira-ops.example.com", "invalid"), "")

    def test_resolve_dc_url(self):
        urls = {
            'JIRA_DC_OPS_URL': 'https://jira-ops.example.com',
            'JIRA_DC_STG_URL': 'https://jira-stg.example.com',
        }
        self.assertEqual(resolve_dc_url(urls, 'ops'), 'https://jira-ops.example.com')
        self.assertEqual(resolve_dc_url(urls, 'stg'), 'https://jira-stg.example.com')
        self.assertEqual(resolve_dc_url(urls, 'ops', explicit_url='https://custom.example.com'), 'https://custom.example.com')

    def test_build_cloud_custom_field_url(self):
        url = build_cloud_custom_field_url("https://hmg-mig-test-sandbox3.atlassian.net", "17857")
        self.assertEqual(url, "https://hmg-mig-test-sandbox3.atlassian.net/secure/admin/ConfigureCustomField!default.jspa?customFieldId=17857")
        # customfield_ prefix 허용
        url_prefixed = build_cloud_custom_field_url("https://hmg-mig-test-sandbox3.atlassian.net/", "customfield_17857")
        self.assertEqual(url_prefixed, "https://hmg-mig-test-sandbox3.atlassian.net/secure/admin/ConfigureCustomField!default.jspa?customFieldId=17857")
        # 빈 값 방어
        self.assertEqual(build_cloud_custom_field_url("", "17857"), "")
        self.assertEqual(build_cloud_custom_field_url("https://test.net", "invalid"), "")

    def test_load_cloud_field_mapping(self):
        sample_html = """
        <table>
          <tr><td>jira/classic:customField</td><td>13164</td><td>17857</td></tr>
        </table>
        """
        with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as f:
            f.write(sample_html)
            temp_path = Path(f.name)
        try:
            mapping, path = load_cloud_field_mapping(temp_path)
            self.assertEqual(mapping.get("13164"), "17857")
            self.assertEqual(mapping.get("customfield_13164"), "17857")
            self.assertEqual(path, temp_path)
        finally:
            temp_path.unlink(missing_ok=True)

    def test_load_cloud_env_urls(self):
        sample_env = """
        # Comments
        JIRA_CLOUD_SANDBOX_URL='https://hmg-mig-test-sandbox3.atlassian.net'
        JIRA_CLOUD_OPS_URL="https://ops.atlassian.net/"
        JIRA_DC_OPS_URL='https://jira-ops.example.com'
        JIRA_DC_STG_URL="https://jira-stg.example.com"
        INVALID_URL=ftp://insecure.com
        """
        with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False, encoding="utf-8") as f:
            f.write(sample_env)
            temp_path = Path(f.name)
        try:
            urls = load_cloud_env_urls(temp_path)
            self.assertEqual(urls.get("JIRA_CLOUD_SANDBOX_URL"), "https://hmg-mig-test-sandbox3.atlassian.net")
            self.assertEqual(urls.get("JIRA_CLOUD_OPS_URL"), "https://ops.atlassian.net")
            self.assertEqual(urls.get("JIRA_DC_OPS_URL"), "https://jira-ops.example.com")
            self.assertEqual(urls.get("JIRA_DC_STG_URL"), "https://jira-stg.example.com")
        finally:
            temp_path.unlink(missing_ok=True)

    def test_write_default_html_with_cloud_links(self):
        row = dict(
            project_key='ATCU', project_name='Project ATCU', field_id='customfield_13164',
            field_name='Target Field', field_type='com.atlassian.jira.plugin.system.customfieldtypes:textarea',
            context_id=1, context_name='Default Context', context_scope='Project',
            issue_type_id='-1', field_configuration_id=10, field_configuration_name='Default Configuration',
            default_value_id=20, value_state='PRESENT', default_value_xml='<string>&lt;p&gt;Test HTML Template&lt;/p&gt;</string>',
        )
        snapshot = dict(
            checked_projects=['ATCU'],
            defaults=[row],
        )
        cloud_info = dict(
            env='sandbox',
            sandbox_url='https://hmg-mig-test-sandbox3.atlassian.net',
            ops_url='https://ops.atlassian.net',
            dc_env='ops',
            dc_url='https://jira-dc.example.com',
            mapping={'customfield_13164': '17857'},
            mapping_file='test-mapping.html',
        )
        with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as f:
            temp_path = Path(f.name)
        try:
            write_default_html(temp_path, snapshot, cloud_info=cloud_info)
            content = temp_path.read_text(encoding="utf-8")
            self.assertIn("https://hmg-mig-test-sandbox3.atlassian.net/secure/admin/ConfigureCustomField!default.jspa?customFieldId=17857", content)
            self.assertIn("customfield_17857", content)
            # Cloud Sandbox 링크 검증 (Renderer 수정, 기본값 설정, 필드 구성)
            self.assertIn("Sandbox Renderer 수정 ↗", content)
            self.assertIn("기본값 설정 ↗", content)
            self.assertIn("필드 구성 ↗", content)
            # Jira DC 링크 검증 (조회/확인용 링크만 존재, 수정 금지)
            self.assertIn("https://jira-dc.example.com/secure/admin/ConfigureCustomField!default.jspa?customFieldId=13164", content)
            self.assertIn("DC 기본값 확인 ↗", content)
            self.assertIn("DC (조회용):", content)
            self.assertNotIn("https://jira-dc.example.com/secure/admin/EditCustomField", content)
            # Custom Field가 Key로 그룹화된 뷰 검증
            self.assertIn("커스텀 필드 (Key)", content)
            self.assertIn("Target Field", content)
            self.assertIn("customfield_13164", content)
        finally:
            temp_path.unlink(missing_ok=True)

    def test_write_default_html_excludes_non_html_xml(self):
        html_row = dict(
            project_key='ATCU', project_name='Project ATCU', field_id='customfield_10001',
            field_name='HTML Field', field_type='com.atlassian.jira.plugin.system.customfieldtypes:textarea',
            context_id=1, context_name='Default Context', context_scope='Project',
            issue_type_id='-1', field_configuration_id=10, default_value_id=20,
            value_state='PRESENT', default_value_xml='<string>&lt;p&gt;HTML Template&lt;/p&gt;</string>',
        )
        long_row = dict(
            project_key='ATCU', project_name='Project ATCU', field_id='customfield_10002',
            field_name='Select Field', field_type='com.atlassian.jira.plugin.system.customfieldtypes:select',
            context_id=2, context_name='Default Context', context_scope='Project',
            issue_type_id='-1', field_configuration_id=11, default_value_id=21,
            value_state='UNKNOWN', default_value_xml='<long>10050</long>',
        )
        double_row = dict(
            project_key='ATCU', project_name='Project ATCU', field_id='customfield_10003',
            field_name='Number Field', field_type='com.atlassian.jira.plugin.system.customfieldtypes:float',
            context_id=3, context_name='Default Context', context_scope='Project',
            issue_type_id='-1', field_configuration_id=12, default_value_id=22,
            value_state='UNKNOWN', default_value_xml='<double>10.5</double>',
        )
        plain_string_row = dict(
            project_key='ATCU', project_name='Project ATCU', field_id='customfield_10004',
            field_name='Plain String Field', field_type='com.atlassian.jira.plugin.system.customfieldtypes:textfield',
            context_id=4, context_name='Default Context', context_scope='Project',
            issue_type_id='-1', field_configuration_id=13, default_value_id=23,
            value_state='PRESENT', default_value_xml='<string>Just Plain Text Default</string>',
        )
        snapshot = dict(
            checked_projects=['ATCU'],
            defaults=[html_row, long_row, double_row, plain_string_row],
        )
        with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as f:
            temp_path = Path(f.name)
        try:
            write_default_html(temp_path, snapshot)
            content = temp_path.read_text(encoding="utf-8")
            self.assertIn("customfield_10001", content)
            self.assertIn("HTML Field", content)
            self.assertNotIn("customfield_10002", content)
            self.assertNotIn("Select Field", content)
            self.assertNotIn("<long>10050</long>", content)
            self.assertNotIn("customfield_10003", content)
            self.assertNotIn("Number Field", content)
            self.assertNotIn("<double>10.5</double>", content)
            # 일반 텍스트 <string>도 HTML 모드에서는 제외되는지 검증
            self.assertNotIn("customfield_10004", content)
            self.assertNotIn("Plain String Field", content)
            self.assertNotIn("Just Plain Text Default", content)

            # html_only=False 시에는 비-HTML 타입 및 일반 텍스트도 포함되는지 검증
            write_default_html(temp_path, snapshot, html_only=False)
            content_all = temp_path.read_text(encoding="utf-8")
            self.assertIn("customfield_10002", content_all)
            self.assertIn("Select Field", content_all)
            self.assertIn("&lt;long&gt;10050&lt;/long&gt;", content_all)
            self.assertIn("customfield_10004", content_all)
            self.assertIn("Plain String Field", content_all)
            self.assertIn("&lt;string&gt;Just Plain Text Default&lt;/string&gt;", content_all)
        finally:
            temp_path.unlink(missing_ok=True)

    def test_has_html_content_and_is_html_target_row(self):
        # 1. has_html_content 검증
        self.assertTrue(has_html_content("<string>&lt;p&gt;hello&lt;/p&gt;</string>"))
        self.assertTrue(has_html_content("<string>&lt;table&gt;&lt;tr&gt;&lt;td&gt;col&lt;/td&gt;&lt;/tr&gt;&lt;/table&gt;</string>"))
        self.assertTrue(has_html_content("<string><p>hello</p></string>"))
        self.assertTrue(has_html_content("<string>&lt;br/&gt;</string>"))
        self.assertTrue(has_html_content("<string>&lt;br /&gt;</string>"))
        self.assertTrue(has_html_content("<string><br /></string>"))
        self.assertTrue(has_html_content("<string><table class=\"test\"></table></string>"))
        self.assertTrue(has_html_content("<string>&lt;span style=\"color:red\"&gt;text&lt;/span&gt;</string>"))
        self.assertTrue(has_html_content("<string>jeditor template</string>"))

        # 비-HTML 및 일반 텍스트는 False
        self.assertFalse(has_html_content("<string>일반 텍스트</string>"))
        self.assertFalse(has_html_content("<string>0</string>"))
        self.assertFalse(has_html_content("<string>N/A</string>"))
        self.assertFalse(has_html_content("<string>Test</string>"))
        self.assertFalse(has_html_content("<string>a &lt; b</string>"))
        self.assertFalse(has_html_content("<string>a < b and c > d</string>"))
        self.assertFalse(has_html_content("<long>10001</long>"))
        self.assertFalse(has_html_content("<double>10.5</double>"))
        self.assertFalse(has_html_content(""))
        self.assertFalse(has_html_content(None))

        # 2. is_html_target_row 검증
        # 유효한 HTML 기본값 -> True
        valid_row = self.row('<string>&lt;p&gt;유효한 HTML 기본값&lt;/p&gt;</string>')
        self.assertTrue(is_html_target_row(valid_row))

        # 일반 텍스트 <string> -> False
        plain_row = self.row('<string>일반 텍스트</string>')
        self.assertFalse(is_html_target_row(plain_row))

        # 빈 HTML -> False (default_state가 EMPTY)
        empty_html_row = self.row('<string>&lt;p&gt;&lt;br&gt;&lt;/p&gt;</string>')
        self.assertFalse(is_html_target_row(empty_html_row))

        # 숫자 타입 <long> -> False
        long_row = self.row('<long>10050</long>')
        self.assertFalse(is_html_target_row(long_row))

    def test_parse_html_to_snapshot(self):
        sample_html = """
        <table>
          <thead>
            <tr><th>프로젝트</th><th>DC 필드 ID</th><th>필드명</th><th>상태</th><th>기본값 XML</th></tr>
          </thead>
          <tbody>
            <tr><td>ATCU</td><td>customfield_13164</td><td>Target Field</td><td>PRESENT</td><td>&lt;string&gt;Val&lt;/string&gt;</td></tr>
          </tbody>
        </table>
        """
        with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as f:
            f.write(sample_html)
            temp_path = Path(f.name)
        try:
            snapshot = parse_html_to_snapshot(temp_path, environment='ops')
            self.assertEqual(snapshot['checked_projects'], ['ATCU'])
            self.assertEqual(len(snapshot['defaults']), 1)
            self.assertEqual(snapshot['defaults'][0]['field_id'], 'customfield_13164')
            self.assertEqual(snapshot['defaults'][0]['project_key'], 'ATCU')
        finally:
            temp_path.unlink(missing_ok=True)

    def test_streaming_load_snapshot_with_filtering_and_slimming(self):
        import json
        from default_value_policy import load_snapshot, source_identity

        db_cfg = {'host': 'localhost', 'port': 3306, 'database': 'jira'}
        sample_snap = {
            'schema_version': 1,
            'complete': True,
            'environment': 'ops',
            'source_identity': source_identity(db_cfg),
            'captured_at': '2026-11-09T00:00:00Z',
            'checked_projects': ['PROJ_A', 'PROJ_B'],
            'defaults': [
                {'project_key': 'PROJ_A', 'field_id': 'customfield_1', 'value_state': 'PRESENT', 'default_value_xml': '<data>huge</data>', 'cloud_link': 'http://link'},
                {'project_key': 'PROJ_B', 'field_id': 'customfield_2', 'value_state': 'EMPTY', 'default_value_xml': '<data>huge</data>'},
            ],
            'renderer_schemes': [
                {'project_key': 'PROJ_A', 'scheme_id': 1, 'layout_id': 100},
                {'project_key': 'PROJ_B', 'scheme_id': 2, 'layout_id': 200},
            ],
            'default_layout_ids': ['10'],
            'renderer_items': [
                {'layout_id': '10', 'field_id': 'customfield_1', 'renderer': 'jeditor-renderer'},
                {'layout_id': '100', 'field_id': 'customfield_1', 'renderer': 'jeditor-renderer'},
                {'layout_id': '200', 'field_id': 'customfield_2', 'renderer': 'wiki-renderer'},
            ],
            'issue_type_ids': ['1', '2']
        }
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump(sample_snap, f, indent=2)
            temp_path = Path(f.name)
        try:
            # Load with filtering for PROJ_A only
            loaded = load_snapshot(temp_path, environment='ops', config=db_cfg, target_projects=['PROJ_A'], slim=True)
            self.assertEqual(len(loaded['defaults']), 1)
            self.assertEqual(loaded['defaults'][0]['project_key'], 'PROJ_A')
            self.assertNotIn('default_value_xml', loaded['defaults'][0])
            self.assertNotIn('cloud_link', loaded['defaults'][0])
            self.assertEqual(len(loaded['renderer_schemes']), 1)
            self.assertEqual(loaded['renderer_schemes'][0]['project_key'], 'PROJ_A')
            # layout 200 for PROJ_B should be pruned
            self.assertEqual(len(loaded['renderer_items']), 2)
            self.assertEqual({r['layout_id'] for r in loaded['renderer_items']}, {'10', '100'})
            # Full checked_projects preserved
            self.assertEqual(loaded['checked_projects'], ['PROJ_A', 'PROJ_B'])
        finally:
            temp_path.unlink(missing_ok=True)

    def test_save_and_load_snapshot_json_stream_with_progress(self):
        db_cfg = {'host': 'localhost', 'port': 3306, 'database': 'jira'}
        data = {
            'schema_version': 1, 'complete': True, 'environment': 'ops',
            'source_identity': source_identity(db_cfg), 'captured_at': '2026-11-12T00:00:00Z',
            'checked_projects': ['ATCU'], 'default_layout_ids': ['100'], 'issue_type_ids': ['1'],
            'defaults': [
                {'project_key': 'ATCU', 'field_id': f'customfield_{i}', 'value_state': 'PRESENT',
                 'default_value_xml': '<string>val</string>'}
                for i in range(120)
            ],
            'renderer_schemes': [{'project_key': 'ATCU', 'scheme_id': 1, 'layout_id': 100}],
            'renderer_items': [{'layout_id': 100, 'field_id': 'customfield_1', 'renderer': 'jeditor-renderer'}]
        }
        logs = []
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            temp_path = Path(f.name)
        try:
            save_snapshot(temp_path, data, progress=logs.append, format='json')
            self.assertTrue(any("스냅샷 저장 시작" in m for m in logs))
            self.assertTrue(any("스냅샷 저장 완료" in m for m in logs))

            # load_snapshot으로 정상 복원 및 검증 확인
            loaded = load_snapshot(temp_path, environment='ops', config=db_cfg)
            self.assertEqual(len(loaded['defaults']), 120)
            self.assertEqual(len(loaded['renderer_schemes']), 1)
            self.assertEqual(len(loaded['renderer_items']), 1)
        finally:
            temp_path.unlink(missing_ok=True)

    def test_save_and_load_snapshot_jsonl_with_progress(self):
        db_cfg = {'host': 'localhost', 'port': 3306, 'database': 'jira'}
        data = {
            'schema_version': 1, 'complete': True, 'environment': 'ops',
            'source_identity': source_identity(db_cfg), 'captured_at': '2026-11-12T00:00:00Z',
            'checked_projects': ['ATCU'], 'default_layout_ids': ['100'], 'issue_type_ids': ['1'],
            'defaults': [
                {'project_key': 'ATCU', 'field_id': f'customfield_{i}', 'value_state': 'PRESENT',
                 'default_value_xml': '<string>val</string>'}
                for i in range(120)
            ],
            'renderer_schemes': [{'project_key': 'ATCU', 'scheme_id': 1, 'layout_id': 100}],
            'renderer_items': [{'layout_id': 100, 'field_id': 'customfield_1', 'renderer': 'jeditor-renderer'}]
        }
        logs = []
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8") as f:
            temp_path = Path(f.name)
        try:
            save_snapshot(temp_path, data, progress=logs.append, format='jsonl')
            self.assertTrue(any("스냅샷 저장 시작" in m for m in logs))
            self.assertTrue(any("스냅샷 저장 완료" in m for m in logs))
            self.assertTrue(any("JSONL 직렬화 진행 중" in m for m in logs))

            # load_snapshot이 JSONL을 자동으로 감지하여 정상 로드하는지 확인
            loaded = load_snapshot(temp_path, environment='ops', config=db_cfg)
            self.assertEqual(len(loaded['defaults']), 120)
            self.assertEqual(len(loaded['renderer_schemes']), 1)
            self.assertEqual(len(loaded['renderer_items']), 1)
        finally:
            temp_path.unlink(missing_ok=True)

    def test_read_snapshot_auto_detects_json_and_jsonl(self):
        data = {
            'schema_version': 1, 'complete': True, 'environment': 'ops',
            'checked_projects': ['ATCU'], 'default_layout_ids': [], 'issue_type_ids': [],
            'defaults': [{'project_key': 'ATCU', 'field_id': 'customfield_1', 'value_state': 'EMPTY'}],
            'renderer_schemes': [], 'renderer_items': []
        }
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f_json:
            json_path = Path(f_json.name)
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8") as f_jsonl:
            jsonl_path = Path(f_jsonl.name)

        try:
            save_snapshot(json_path, data, format='json')
            save_snapshot(jsonl_path, data, format='jsonl')

            snap_json = read_snapshot(json_path)
            snap_jsonl = read_snapshot(jsonl_path)

            self.assertEqual(len(snap_json['defaults']), 1)
            self.assertEqual(len(snap_jsonl['defaults']), 1)
            self.assertEqual(snap_json['environment'], 'ops')
            self.assertEqual(snap_jsonl['environment'], 'ops')
        finally:
            json_path.unlink(missing_ok=True)
            jsonl_path.unlink(missing_ok=True)

    def test_resolve_target_projects(self):
        # 1. 단일 프로젝트 키 직접 입력
        self.assertEqual(resolve_target_projects(projects_arg="atcu"), ["ATCU"])

        # 2. 쉼표/세미콜론/공백 구분 다중 키 입력
        self.assertEqual(
            resolve_target_projects(projects_arg="atcu, bdd; TEST-1"),
            ["ATCU", "BDD", "TEST-1"]
        )

        # 3. filter_arg 우선순위 검증
        self.assertEqual(
            resolve_target_projects(projects_arg="IGNORE", filter_arg="ATCU,BDD"),
            ["ATCU", "BDD"]
        )

        # 4. 파일 경로로부터 로드 (주석 # 및 공백 처리)
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
            f.write("# 테스트 프로젝트 파일\nATCU\n\nBDD # 코멘트\ntest-proj\n")
            temp_file = Path(f.name)
        try:
            self.assertEqual(
                resolve_target_projects(projects_arg=str(temp_file)),
                ["ATCU", "BDD", "TEST-PROJ"]
            )
            # default_file 폴백 테스트
            self.assertEqual(
                resolve_target_projects(projects_arg=None, default_file=temp_file),
                ["ATCU", "BDD", "TEST-PROJ"]
            )
        finally:
            temp_file.unlink(missing_ok=True)

        # 5. 유효하지 않은 프로젝트 키 형식 방어
        with self.assertRaises(ValueError):
            resolve_target_projects(projects_arg="ATCU; INVALID!KEY")

        # 6. 빈 입력
        self.assertEqual(resolve_target_projects(projects_arg=""), [])
        self.assertEqual(resolve_target_projects(projects_arg=None), [])

    def test_read_snapshot_with_target_projects(self):
        data = {
            'schema_version': 1, 'complete': True, 'environment': 'ops',
            'checked_projects': ['ATCU', 'BDD'], 'default_layout_ids': [], 'issue_type_ids': [],
            'defaults': [
                {'project_key': 'ATCU', 'field_id': 'customfield_1', 'value_state': 'PRESENT', 'default_value_xml': '<p>ATCU</p>'},
                {'project_key': 'BDD', 'field_id': 'customfield_2', 'value_state': 'PRESENT', 'default_value_xml': '<p>BDD</p>'},
            ],
            'renderer_schemes': [], 'renderer_items': []
        }
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            temp_path = Path(f.name)
        try:
            save_snapshot(temp_path, data, format='json')
            filtered = read_snapshot(temp_path, target_projects=['ATCU'])
            self.assertEqual(len(filtered['defaults']), 1)
            self.assertEqual(filtered['defaults'][0]['project_key'], 'ATCU')
        finally:
            temp_path.unlink(missing_ok=True)

    def test_write_default_html_with_create_screens(self):
        rows = [
            {
                'project_key': 'ATCU', 'project_name': 'Project ATCU',
                'field_id': 'customfield_101', 'field_name': 'Create 포함 필드',
                'field_type': 'textarea', 'value_state': 'PRESENT',
                'default_value_xml': '<p>기본값 1</p>',
                'on_create_screen': True,
                'create_screen_name': 'ATCU: Create Screen',
                'create_screen_tab': '필드 탭',
            },
            {
                'project_key': 'ATCU', 'project_name': 'Project ATCU',
                'field_id': 'customfield_102', 'field_name': 'Create 누락 필드',
                'field_type': 'textarea', 'value_state': 'PRESENT',
                'default_value_xml': '<p>기본값 2</p>',
                'on_create_screen': False,
                'create_screen_name': '',
                'create_screen_tab': '',
            },
        ]
        snapshot = {
            'schema_version': 1, 'complete': True, 'environment': 'ops',
            'checked_projects': ['ATCU'],
            'defaults': rows,
        }
        with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as f:
            html_path = Path(f.name)
        try:
            write_default_html(html_path, snapshot, html_only=True)
            html_content = html_path.read_text(encoding='utf-8')

            # 1. 화면 통계 및 배지 포함 확인
            self.assertIn('badge-create-ok', html_content)
            self.assertIn('badge-create-warn', html_content)
            self.assertIn('ATCU: Create Screen', html_content)

            # 2. 필터 드롭다운 UI 포함 확인
            self.assertIn('id="projectSelect"', html_content)
            self.assertIn('id="screenFilter"', html_content)
            self.assertIn('value="ATCU"', html_content)
        finally:
            html_path.unlink(missing_ok=True)

    def test_build_dc_edit_renderer_url(self):
        url = build_dc_edit_renderer_url("https://jira-ops.example.com", 10000, "customfield_13164")
        self.assertEqual(url, "https://jira-ops.example.com/secure/admin/EditFieldLayoutItemRenderer!default.jspa?id=10000&fieldId=customfield_13164")
        # Trailing slash 제거 및 문자열 layout_id
        url2 = build_dc_edit_renderer_url("https://jira-ops.example.com/", "10100", "customfield_20000")
        self.assertEqual(url2, "https://jira-ops.example.com/secure/admin/EditFieldLayoutItemRenderer!default.jspa?id=10100&fieldId=customfield_20000")
        # 빈 값 방어
        self.assertEqual(build_dc_edit_renderer_url("", 10000, "customfield_1"), "")
        self.assertEqual(build_dc_edit_renderer_url("https://jira.com", "", "customfield_1"), "")
        self.assertEqual(build_dc_edit_renderer_url("https://jira.com", 10000, ""), "")

    def test_build_dc_field_layout_url(self):
        # 특정 layout_id가 있을 때
        url = build_dc_field_layout_url("https://jira-ops.example.com", 10000)
        self.assertEqual(url, "https://jira-ops.example.com/secure/admin/ConfigureFieldLayout!default.jspa?id=10000")
        # layout_id가 없을 때 (전체 목록)
        url_all = build_dc_field_layout_url("https://jira-ops.example.com", None)
        self.assertEqual(url_all, "https://jira-ops.example.com/secure/admin/ViewFieldLayouts.jspa")
        # 빈 base_url 방어
        self.assertEqual(build_dc_field_layout_url(""), "")

    def test_build_dc_edit_custom_field_url(self):
        url = build_dc_edit_custom_field_url("https://jira-ops.example.com", "customfield_13164")
        self.assertEqual(url, "https://jira-ops.example.com/secure/admin/EditCustomField!default.jspa?id=13164")
        # 숫자만 전달해도 정상 동작
        url_num = build_dc_edit_custom_field_url("https://jira-ops.example.com/", "13164")
        self.assertEqual(url_num, "https://jira-ops.example.com/secure/admin/EditCustomField!default.jspa?id=13164")
        # 유효하지 않은 값 방어
        self.assertEqual(build_dc_edit_custom_field_url("https://jira-ops.example.com", "invalid"), "")
        self.assertEqual(build_dc_edit_custom_field_url("", "customfield_1"), "")

    def test_build_layout_and_renderer_resolver_and_enrich(self):
        snapshot = {
            'defaults': [
                dict(project_key='ATCU', field_id='customfield_13164', issue_type_id='1'),
                dict(project_key='BDD', field_id='customfield_13164', issue_type_id=None),
            ],
            'renderer_schemes': [
                dict(project_key='ATCU', scheme_id=1, issue_type_id='1', layout_id=10100),
                dict(project_key='ATCU', scheme_id=1, issue_type_id=None, layout_id=10000),
            ],
            'default_layout_ids': ['10000'],
            'renderer_items': [
                dict(layout_id='10100', field_id='customfield_13164', renderer='jeditor-renderer'),
                dict(layout_id='10000', field_id='customfield_13164', renderer='wiki-renderer'),
            ]
        }
        resolver = build_layout_and_renderer_resolver(snapshot)
        lid1, rdr1 = resolver('ATCU', 'customfield_13164', '1')
        self.assertEqual(lid1, '10100')
        self.assertEqual(rdr1, 'jeditor-renderer')

        lid2, rdr2 = resolver('BDD', 'customfield_13164', None)
        self.assertEqual(lid2, '10000')
        self.assertEqual(rdr2, 'wiki-renderer')

        # DC 메타데이터 및 조회용 URL 주입 검증
        enrich_snapshot_dc_urls(snapshot, "https://jira-ops.example.com")
        row1 = snapshot['defaults'][0]
        self.assertEqual(row1['layout_id'], '10100')
        self.assertEqual(row1['renderer'], 'jeditor-renderer')
        self.assertEqual(row1['dc_config_url'], "https://jira-ops.example.com/secure/admin/ConfigureCustomField!default.jspa?customFieldId=13164")

    def test_cloud_renderer_urls_and_enrich(self):
        # 1. Cloud URL 생성기 검증
        url_renderer = build_cloud_edit_renderer_url("https://hmg-mig-test-sandbox3.atlassian.net", "17857")
        self.assertEqual(url_renderer, "https://hmg-mig-test-sandbox3.atlassian.net/secure/admin/EditFieldLayoutItemRenderer!default.jspa?id=10000&fieldId=customfield_17857")

        url_configs = build_cloud_field_configurations_url("https://hmg-mig-test-sandbox3.atlassian.net")
        self.assertEqual(url_configs, "https://hmg-mig-test-sandbox3.atlassian.net/jira/settings/issues/field-configurations")

        url_edit = build_cloud_edit_custom_field_url("https://hmg-mig-test-sandbox3.atlassian.net", "17857")
        self.assertEqual(url_edit, "https://hmg-mig-test-sandbox3.atlassian.net/secure/admin/EditCustomField!default.jspa?id=17857")

        # 2. enrich_snapshot_cloud_urls 검증
        snapshot = {
            'defaults': [
                dict(project_key='ATCU', field_id='customfield_13164'),
            ]
        }
        cloud_info = dict(
            env='both',
            sandbox_url='https://hmg-mig-test-sandbox3.atlassian.net',
            ops_url='https://ops.atlassian.net',
            mapping={'customfield_13164': '17857'},
        )
        enrich_snapshot_cloud_urls(snapshot, cloud_info)
        row = snapshot['defaults'][0]
        self.assertEqual(row['cloud_field_id'], 'customfield_17857')
        self.assertEqual(row['cloud_sandbox_url'], "https://hmg-mig-test-sandbox3.atlassian.net/secure/admin/ConfigureCustomField!default.jspa?customFieldId=17857")
        self.assertEqual(row['cloud_sandbox_edit_renderer_url'], "https://hmg-mig-test-sandbox3.atlassian.net/secure/admin/EditFieldLayoutItemRenderer!default.jspa?id=10000&fieldId=customfield_17857")
        self.assertEqual(row['cloud_sandbox_field_layouts_url'], "https://hmg-mig-test-sandbox3.atlassian.net/secure/admin/ConfigureCustomField!default.jspa?customFieldId=17857")
        self.assertEqual(row['cloud_ops_edit_renderer_url'], "https://ops.atlassian.net/secure/admin/EditFieldLayoutItemRenderer!default.jspa?id=10000&fieldId=customfield_17857")

    def test_write_default_html_with_renderer_links_and_filter(self):
        row = dict(
            project_key='ATCU', project_name='Project ATCU', field_id='customfield_13164',
            field_name='Description Field', field_type='com.atlassian.jira.plugin.system.customfieldtypes:textarea',
            context_id=1, context_name='Default Context', context_scope='Project',
            issue_type_id='1', field_configuration_id=10, field_configuration_name='Default Configuration',
            default_value_id=20, value_state='PRESENT', default_value_xml='<string>&lt;p&gt;Test JEditor HTML&lt;/p&gt;</string>',
        )
        snapshot = dict(
            checked_projects=['ATCU'],
            defaults=[row],
            renderer_schemes=[dict(project_key='ATCU', scheme_id=1, issue_type_id='1', layout_id=10100)],
            default_layout_ids=['10000'],
            renderer_items=[dict(layout_id='10100', field_id='customfield_13164', renderer='jeditor-renderer')],
        )
        cloud_info = dict(
            env='both',
            sandbox_url='https://hmg-mig-test-sandbox3.atlassian.net',
            ops_url='https://ops.atlassian.net',
            dc_env='ops',
            dc_url='https://jira-ops.example.com',
            mapping={'customfield_13164': '17857'},
        )
        with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as f:
            temp_path = Path(f.name)
        try:
            write_default_html(temp_path, snapshot, cloud_info=cloud_info)
            content = temp_path.read_text(encoding="utf-8")

            # 1. 환경별 프로젝트 필드 수정 링크 및 필드 구성 링크 검증
            self.assertIn("https://hmg-mig-test-sandbox3.atlassian.net/jira/software/c/projects/ATCU/settings/fields", content)
            self.assertIn("Sandbox 필드 수정 ↗", content)
            self.assertIn("https://ops.atlassian.net/jira/software/c/projects/ATCU/settings/fields", content)
            self.assertIn("Ops 필드 수정 ↗", content)
            self.assertNotIn("/secure/admin/EditFieldLayoutItemRenderer", content)
            self.assertIn("https://hmg-mig-test-sandbox3.atlassian.net/secure/admin/ConfigureCustomField!default.jspa?customFieldId=17857", content)

            # 2. Jira DC는 원본 조회/확인용 링크만 존재하고 Renderer 수정 링크가 없는지 검증
            self.assertIn("https://jira-ops.example.com/secure/admin/ConfigureCustomField!default.jspa?customFieldId=13164", content)
            self.assertIn("DC 기본값 확인 ↗", content)
            self.assertNotIn("https://jira-ops.example.com/secure/admin/EditFieldLayoutItemRenderer", content)

            # 3. DC 원본 Renderer 뱃지 (Cloud 수정 대상 안내) 검증
            self.assertIn("jeditor-renderer", content)
            self.assertIn("badge-jeditor", content)
            self.assertIn("DC 원본: jeditor-renderer (Cloud 수정 대상)", content)

            # 4. Toolbar의 Renderer 필터 드롭다운 검증
            self.assertIn('id="rendererFilter"', content)
            self.assertIn('value="jeditor"', content)
        finally:
            temp_path.unlink(missing_ok=True)


if __name__ == '__main__':
    unittest.main()
