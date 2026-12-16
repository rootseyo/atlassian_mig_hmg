import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import step3_analyze_data_html as step3


def write_jsonl(path, rows):
    Path(path).write_text('\n'.join(json.dumps(r, ensure_ascii=False) for r in rows) + '\n', encoding='utf-8')


BODY = [{'project_key': 'AA', 'issue_key': f'AA-{i}', 'issue_type': '버그', 'field_name': 'Description',
         'issue_status': 'Done', 'detection_type': 'Renderer', 'content': '<p>x</p>'} for i in range(3)]
COMMENTS = ([{'project_key': 'AA', 'issue_key': 'AA-1', 'field_id': 'comment', 'detection_type': 'Text',
              'comment_id': str(i), 'comment_author': 'kim', 'comment_created': '2019-03-01 10:00:00',
              'content': 'a' * (i * 500)} for i in range(5)]
            + [{'project_key': 'BB', 'issue_key': 'BB-9', 'field_id': 'comment', 'detection_type': 'Attachment',
                'comment_id': '99', 'comment_author': 'lee', 'comment_created': '2023-01-01', 'content': '<b>파일</b>'}])


class Step3Tests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.cwd = os.getcwd()
        os.chdir(self.dir.name)
        self.addCleanup(os.chdir, self.cwd)
        write_jsonl('data.jsonl', BODY)
        write_jsonl('data_comments.jsonl', COMMENTS)

    def test_comment_stats(self):
        stats = step3.parse_comments('data_comments.jsonl')
        self.assertEqual(stats['total_comments'], 6)
        self.assertEqual(stats['total_issues'], 2)
        self.assertEqual(stats['max_per_issue'], 5)
        self.assertEqual(stats['top_issues'][0], {'key': 'AA-1', 'project': 'AA', 'comments': 5})
        self.assertEqual(stats['years'], {'2019': 5, '2023': 1})
        self.assertEqual(stats['authors'][0], {'author': 'kim', 'comments': 5})
        self.assertEqual(stats['detections'], {'Text': 5, 'Attachment': 1})
        self.assertEqual(stats['longest'][0]['length'], 2000)
        self.assertEqual(sum(stats['lengths'].values()), 6)
        text = step3.generate_comment_text_report(stats)
        self.assertIn('전체 댓글 수     : 6 개', text)

    def test_interactive_both_creates_two_dashboards(self):
        with patch('sys.argv', ['step3_analyze_data_html.py']), patch('sys.stdin.isatty', return_value=True), \
             patch('builtins.input', side_effect=['3', '', '']), patch('builtins.print') as printed:
            self.assertEqual(step3.main(), 0)
        self.assertTrue(Path('data_dashboard.html').is_file())
        page = Path('comments_dashboard.html').read_text(encoding='utf-8')
        self.assertIn('"total_comments": 6', page)
        self.assertIn('Jira 댓글 분석 대시보드', page)
        output = '\n'.join(str(c.args[0]) if c.args else '' for c in printed.call_args_list)
        self.assertIn('--mode both', output)

    def test_interactive_comments_only(self):
        with patch('sys.argv', ['step3_analyze_data_html.py']), patch('sys.stdin.isatty', return_value=True), \
             patch('builtins.input', side_effect=['2', '']), patch('builtins.print'):
            self.assertEqual(step3.main(), 0)
        self.assertFalse(Path('data_dashboard.html').exists())
        self.assertTrue(Path('comments_dashboard.html').is_file())

    def test_cli_body_default_and_missing_comment_file(self):
        with patch('builtins.print'):
            self.assertEqual(step3.main(['--no-html']), 0)
            os.remove('data_comments.jsonl')
            self.assertEqual(step3.main(['--mode', 'comments']), 1)

    def test_dashboard_script_does_not_clash_with_browser_globals(self):
        # 'const top' 같은 최상위 선언은 브라우저의 window.top 과 충돌해 스크립트 전체가 멈춘다 (실제 발생).
        import re
        with patch('builtins.print'):
            step3.generate_comment_dashboard(step3.parse_comments('data_comments.jsonl'), 'c.html')
        script = Path('c.html').read_text(encoding='utf-8').split('<script>')[1].split('</script>')[0]
        self.assertTrue(script.strip().startswith('(() =>'))
        self.assertTrue(script.strip().endswith('})();'))
        browser_globals = {'top', 'name', 'status', 'parent', 'self', 'length', 'origin', 'location', 'history', 'event'}
        declared = set(re.findall(r'\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)', script))
        self.assertFalse(declared & browser_globals)

    def test_body_stats_unchanged(self):
        with patch('builtins.print'):
            stats = step3.parse_html_table_stream('data.jsonl')
        self.assertEqual(stats['total_rows'], 3)
        self.assertEqual(len(stats['global_issues']), 3)
        self.assertEqual({k: len(v) for k, v in stats['global_field_names'].items()}, {'Description': 3})


if __name__ == '__main__':
    unittest.main()


class MentionTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.cwd = os.getcwd()
        os.chdir(self.dir.name)
        self.addCleanup(os.chdir, self.cwd)

    def test_find_mentions_wiki_profile_link_and_user_hover(self):
        self.assertEqual(step3.find_mentions('확인 부탁 [~hong.gd] / [~accountid:5b10a2844c20165700ede21g]'),
                         {'wiki [~user]': {'hong.gd', '5b10a2844c20165700ede21g'}})
        rendered = ('<a href="https://jira.example/secure/ViewProfile.jspa?name=kim.cs" class="user-hover" '
                    'rel="kim.cs" id="user_kim.cs">김철수</a>')
        self.assertEqual(step3.find_mentions(rendered), {'프로필 링크': {'kim.cs'}, 'user-hover': {'kim.cs'}})
        # HTML 안에 엔티티로 들어간 wiki 멘션
        self.assertEqual(step3.find_mentions('<p>&#91;~lee&#93; 님</p>'), {'wiki [~user]': {'lee'}})

    def test_find_mentions_ignores_plain_text_and_links(self):
        for text in ('', None, '<p>[테스트 버전] ~ 2026-10</p>', '<a href="https://x/browse/A-1">A-1</a>', 'a~b [link|http://x]'):
            self.assertEqual(step3.find_mentions(text), {})

    def test_body_and_comment_mentions_in_reports_dashboards_and_csv(self):
        body = [dict(BODY[0], issue_key='AA-1', content='<p>[~hong.gd] 확인</p>'),
                dict(BODY[1], issue_key='AA-2', content='<p>멘션 없음</p>'),
                dict(BODY[2], project_key='BB', issue_key='BB-3', field_name='customfield_1',
                     content='<a class="user-hover" rel="kim.cs" href="/secure/ViewProfile.jspa?name=kim.cs">김</a> [~hong.gd]')]
        comments = [dict(COMMENTS[0], content='<p>[~lee] 리뷰 부탁</p>', comment_id='7'),
                    dict(COMMENTS[1], content='멘션 없음')]
        write_jsonl('data.jsonl', body)
        write_jsonl('data_comments.jsonl', comments)
        with patch('builtins.print'):
            self.assertEqual(step3.main(['--mode', 'both']), 0)

        stats = step3.parse_html_table_stream('data.jsonl')['mentions']
        self.assertEqual((stats['rows'], stats['issues'], stats['user_count']), (2, 2, 2))
        self.assertEqual(stats['users'][0], {'user': 'hong.gd', 'count': 2})
        self.assertEqual(stats['kinds'], {'wiki [~user]': 2, '프로필 링크': 1, 'user-hover': 1})
        self.assertIn('멘션 있는 본문 : 2 건 / 이슈 2 개', step3.generate_text_report(step3.parse_html_table_stream('data.jsonl')))

        self.assertIn('"issues": 2', Path('data_dashboard.html').read_text(encoding='utf-8'))
        self.assertIn('t-mentions', Path('comments_dashboard.html').read_text(encoding='utf-8'))
        rows = Path('mentions.csv').read_text(encoding='utf-8-sig').splitlines()
        self.assertEqual(rows[0], '구분,프로젝트,이슈,필드/댓글,멘션 종류,멘션된 사용자')
        self.assertEqual(len(rows), 4)
        self.assertIn('댓글,AA,AA-1,댓글 7,wiki [~user],lee', rows)

    def test_no_mentions_writes_no_csv(self):
        write_jsonl('data.jsonl', BODY)
        with patch('builtins.print'):
            self.assertEqual(step3.main(['--no-html']), 0)
        self.assertFalse(Path('mentions.csv').exists())

    def test_dashboard_json_cannot_close_script_tag(self):
        write_jsonl('data.jsonl', [dict(BODY[0], content='[~</script><b>x]')])
        with patch('builtins.print'):
            step3.generate_html_dashboard(step3.parse_html_table_stream('data.jsonl'), 'd.html')
        script = Path('d.html').read_text(encoding='utf-8').split('const DASHBOARD_DATA = ')[1].split('</script>')[0]
        self.assertIn('<\\/script>', script)
