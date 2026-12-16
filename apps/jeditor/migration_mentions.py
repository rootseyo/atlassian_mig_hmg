"""DC 원문의 사용자 멘션을 Cloud 멘션(ADF mention 노드)으로 바꾼다.

DC JEditor 원문의 멘션:
    <a class="user-hover" data-mention="UIPIFVBH" href=".../secure/ViewProfile.jspa?name=sc.chang@mobis.com"
       rel="sc.chang@mobis.com" data-wiki="[~sc.chang@mobis.com]">장승철/현대모비스</a>
→ 변환 후 ADF 에서는 'ViewProfile.jspa?name=<사용자>' 링크가 걸린 글자가 된다.

Cloud accountId 는 덮어쓰기 전 Cloud 현재 값에서 얻는다.
- JCMA 이관 상태: 위 HTML 이 글자로 남아 있고, rel="사용자" 와 accountId(href 또는 mention 노드)가 함께 있다.
- step4 를 이미 돌린 상태: 이 모듈이 넣은 mention 노드('@표시이름')가 있다 → 표시 이름으로 다시 짝짓는다.
한 이슈에서 알아낸 '사용자 → accountId' 는 MentionDirectory 에 모아 다른 이슈에도 쓰고 파일로 남긴다.
"""
import html
import json
import re
import threading
from pathlib import Path
from urllib.parse import unquote

PROFILE_NAME = re.compile(r'/secure/ViewProfile\.jspa\?name=([^&#"\s]+)', re.I)
PROFILE_ACCOUNT = re.compile(r'ViewProfile\.jspa\?accountId=([^&#"\s]+)', re.I)
WIKI_ACCOUNT = re.compile(r'\[~accountid:([^\]\s|]+)\]', re.I)
_TOKEN = re.compile(r'\x00(\d+)\x00')
_USER_HOVER = re.compile(r'<a\s(?P<attrs>[^>]*?\buser-hover\b[^>]*)>(?P<label>.*?)</a\s*>', re.I | re.S)


def _attr(attrs, name):
    match = re.search(r'\b' + name + r'\s*=\s*"([^"]*)"', attrs, re.I)
    return html.unescape(match.group(1)).strip() if match else ''


def _label(text):
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>|\x00\d+\x00', '', text)).replace('\xa0', ' ')).strip()


def _inline_lists(node):
    """inline 노드 목록(content)을 가진 노드들의 content 를 모두 돌려준다."""
    if isinstance(node, dict):
        content = node.get('content')
        if isinstance(content, list):
            if any(isinstance(child, dict) and child.get('type') in ('text', 'mention', 'hardBreak') for child in content):
                yield content
            for child in content:
                yield from _inline_lists(child)
    elif isinstance(node, list):
        for item in node:
            yield from _inline_lists(item)


def cloud_mentions(document):
    """Cloud 현재 값(ADF)에서 멘션 짝을 뽑는다.

    반환: {'users': {사용자(소문자): {'id', 'text'}}, 'labels': {표시 이름: {'id', 'text'}}}
    """
    users, labels = {}, {}
    for content in _inline_lists(document):
        parts, mentions = [], []
        for child in content:
            if not isinstance(child, dict):
                continue
            if child.get('type') == 'mention':
                attrs = child.get('attrs') or {}
                if attrs.get('id'):
                    mentions.append(attrs)
                    parts.append(f'\x00{len(mentions) - 1}\x00')
                    label = str(attrs.get('text') or '').lstrip('@').strip()
                    if label:      # step4 가 넣은 mention 노드 (재실행) 또는 JCMA 가 넣은 노드
                        labels.setdefault(label, {'id': attrs['id'], 'text': attrs.get('text')})
            elif child.get('type') == 'text':
                parts.append(child.get('text') or '')
        joined = ''.join(parts)
        if 'user-hover' not in joined:
            continue
        for match in _USER_HOVER.finditer(joined):
            attrs = match.group('attrs')
            token = _TOKEN.search(attrs)
            account = mentions[int(token.group(1))]['id'] if token else ''
            if not account:
                found = PROFILE_ACCOUNT.search(attrs) or WIKI_ACCOUNT.search(attrs)
                account = unquote(found.group(1)) if found else ''
            if not account:
                continue
            label = _label(match.group('label'))
            entry = {'id': account, 'text': '@' + label if label else None}
            user = _attr(attrs, 'rel')
            if user:
                users.setdefault(user.lower(), entry)
            if label:
                labels.setdefault(label, entry)
    return {'users': users, 'labels': labels}


class MentionDirectory:
    """실행 전체에서 공유하는 'DC 사용자 → Cloud accountId' (Cloud 사이트별, 파일로 저장)."""

    def __init__(self, path=None, cloud_url=''):
        self.path, self.cloud_url = (Path(path) if path else None), cloud_url.rstrip('/')
        self._lock = threading.Lock()
        self._all, self.users, self.learned = {}, {}, 0
        if self.path and self.path.is_file():
            try:
                self._all = json.loads(self.path.read_text(encoding='utf-8')) or {}
            except (OSError, ValueError):
                self._all = {}
        self.users = dict(self._all.get(self.cloud_url) or {})

    def learn(self, users):
        with self._lock:
            for user, entry in users.items():
                if user not in self.users:
                    self.users[user] = {'id': entry['id']}
                    self.learned += 1

    def get(self, user):
        with self._lock:
            return self.users.get(user)

    def save(self):
        if not self.path or not self.learned:
            return None
        with self._lock:
            self._all[self.cloud_url] = dict(sorted(self.users.items()))
            data = json.dumps(self._all, ensure_ascii=False, indent=2)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix('.tmp')
        tmp.write_text(data, encoding='utf-8')
        tmp.replace(self.path)
        return self.path


def _profile_user(node):
    if not isinstance(node, dict) or node.get('type') != 'text':
        return None, None
    href = None
    for mark in node.get('marks') or []:
        if not isinstance(mark, dict):
            continue
        if mark.get('type') == 'code':
            return None, None
        if mark.get('type') == 'link':
            href = (mark.get('attrs') or {}).get('href')
    match = PROFILE_NAME.search(href or '')
    return (unquote(match.group(1)), href) if match else (None, None)


def insert_mentions(document, issue_mentions, directory=None):
    """변환된 ADF 의 'ViewProfile.jspa?name=' 링크 글자를 mention 노드로 바꾼다.

    issue_mentions: cloud_mentions() 결과 (이 이슈의 Cloud 현재 값에서 뽑은 짝)
    반환: (converted 개수, 못 찾은 [(사용자, 표시 이름)])
    """
    users = (issue_mentions or {}).get('users') or {}
    labels = (issue_mentions or {}).get('labels') or {}
    converted, unmapped = 0, []
    for content in list(_inline_lists(document)):
        index = 0
        while index < len(content):
            user, href = _profile_user(content[index])
            if not user:
                index += 1
                continue
            end = index + 1          # 같은 링크가 굵게/색 등으로 여러 조각난 경우 한 멘션으로 합친다
            while end < len(content) and _profile_user(content[end])[1] == href:
                end += 1
            label = _label(''.join(node.get('text') or '' for node in content[index:end])).lstrip('@').strip()
            entry = users.get(user.lower()) or (labels.get(label) if label else None) \
                or (directory.get(user.lower()) if directory is not None else None)
            if not entry:
                unmapped.append((user, label))
                index = end
                continue
            content[index:end] = [{'type': 'mention', 'attrs': {'id': entry['id'], 'text': '@' + (label or user)}}]
            converted += 1
            index += 1
    return converted, unmapped
