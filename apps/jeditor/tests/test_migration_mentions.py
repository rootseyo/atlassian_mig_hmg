import json
import tempfile
import unittest
from pathlib import Path

from convert_adf import _insert_cloud_mentions, normalize_adf_for_comparison
from migration_mentions import MentionDirectory, cloud_mentions, insert_mentions

ACC1 = '712020:887fb708-3236-4605-a10d-e2e22037e0c7'
ACC2 = '712020:65757bfb-1e44-4a6b-af3c-ea4fad78ef8b'
CLOUD = json.loads((Path(__file__).parent / 'fixtures' / 'mention_cloud_15718.json').read_text(encoding='utf-8'))
DC_HTML = ('<p dir="auto"><a class="user-hover" data-mention="UIPIFVBH" '
           'href="https://jira.hmg-corp.io/secure/ViewProfile.jspa?name=sc.chang@mobis.com" rel="sc.chang@mobis.com" '
           'data-wiki="[~sc.chang@mobis.com]">장승철/현대모비스</a>&nbsp;그룹장님</p>')


def link(text, user, extra=None):
    marks = [{'type': 'link', 'attrs': {'href': f'https://cloud.example/secure/ViewProfile.jspa?name={user}'}}]
    return {'type': 'text', 'text': text, 'marks': marks + (extra or [])}


def doc(*inline):
    return {'type': 'doc', 'version': 1, 'content': [{'type': 'paragraph', 'content': list(inline)}]}


class MentionTests(unittest.TestCase):
    def test_extracts_user_and_account_from_jcma_text(self):
        found = cloud_mentions(CLOUD)
        self.assertEqual(found['users']['sc.chang@mobis.com']['id'], ACC1)
        self.assertEqual(found['users']['leesoojoon@mobis.com']['id'], ACC2)
        self.assertEqual(found['labels']['이수준/현대모비스']['id'], ACC2)

    def test_dc_profile_link_becomes_mention_and_rerun_is_stable(self):
        document = doc(link('장승철/현대모비스', 'sc.chang%40mobis.com'), {'type': 'text', 'text': ' 그룹장님'})
        self.assertEqual(insert_mentions(document, cloud_mentions(CLOUD)), (1, []))
        self.assertEqual(document['content'][0]['content'][0],
                         {'type': 'mention', 'attrs': {'id': ACC1, 'text': '@장승철/현대모비스'}})
        # 재실행: Cloud 에는 이제 mention 노드만 있다 → 표시 이름으로 다시 찾는다
        again = doc(link('장승철/현대모비스', 'other-name'), {'type': 'text', 'text': ' 그룹장님'})
        self.assertEqual(insert_mentions(again, cloud_mentions(document)), (1, []))
        self.assertEqual(again, document)

    def test_split_link_merges_and_unknown_user_stays_link(self):
        document = doc(link('장승', 'sc.chang@mobis.com'), link('철', 'sc.chang@mobis.com', [{'type': 'strong'}]),
                       {'type': 'text', 'text': ' / '}, link('모르는사람', 'nobody'))
        self.assertEqual(insert_mentions(document, cloud_mentions(CLOUD)), (1, [('nobody', '모르는사람')]))
        self.assertEqual([n['type'] for n in document['content'][0]['content']], ['mention', 'text', 'text'])

    def test_directory_shares_users_across_issues_and_persists(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'mention_user_map.json'
            directory = MentionDirectory(path, 'https://cloud.example')
            directory.learn(cloud_mentions(CLOUD)['users'])
            self.assertEqual(directory.save(), path)
            reloaded = MentionDirectory(path, 'https://cloud.example/')
            other_issue = doc(link('장승철', 'sc.chang@mobis.com'))
            self.assertEqual(insert_mentions(other_issue, {'users': {}, 'labels': {}}, reloaded), (1, []))
            self.assertEqual(MentionDirectory(path, 'https://other.example').users, {})

    def test_step4_hook_records_snapshot_and_warning(self):
        document = doc(link('장승철/현대모비스', 'sc.chang@mobis.com'), link('모르는사람', 'nobody'))
        snapshot = {'warnings': []}
        _insert_cloud_mentions(document, CLOUD, snapshot, 'HMGOPSPT-15718')
        self.assertEqual(snapshot['mentions']['converted'], 1)
        self.assertIn('MENTION_UNMAPPED', snapshot['warnings'][0])

    def test_readback_extra_mention_attrs_do_not_count_as_change(self):
        written = doc({'type': 'mention', 'attrs': {'id': ACC1, 'text': '@장승철/현대모비스'}})
        readback = doc({'type': 'mention', 'attrs': {'id': ACC1, 'text': '@장승철 (다른 표시)', 'accessLevel': '',
                                                     'localId': 'abc'}})
        self.assertEqual(normalize_adf_for_comparison(written), normalize_adf_for_comparison(readback))


if __name__ == '__main__':
    unittest.main()
