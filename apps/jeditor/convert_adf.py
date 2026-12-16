#!/usr/bin/env python3
"""Migrate data.html source rows (HTML/Jira wiki/Markdown + attachments) to Cloud ADF."""
import argparse
import base64
from collections import Counter, deque
import mimetypes
import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timezone
import gc
import hashlib
import html
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shlex
import sqlite3
import sys
import ssl
import time
import traceback
from urllib.parse import quote, urlsplit
import uuid

from migration_attachments import JiraAccessError
import cli_prompt
import auto_tune
import cpu_offload
from adf_validation import (
    FAILURE_STAGES,
    MigrationStageError,
    check_content_preservation,
    count_adf_nodes,
    validate_adf_document,
    validate_cloud_adf_field,
)
from terminal_status import progress_status, with_terminal_status

VERSION = '4.0.1'
ROLE_PROPAGATION_SECONDS = 3
ISSUE_KEY = re.compile(r'[A-Za-z][A-Za-z0-9_]*-\d+')
FIELD_ID = re.compile(r'description|environment|customfield_\d+')
FIELD_MAP_FILENAME = 'id-mappings-jira-classic-customField.html'


class JiraFieldMappingParser(HTMLParser):
    """Read serverId → cloudId rows from Jira's custom field mapping report."""
    def __init__(self):
        super().__init__()
        self.in_row = False
        self.in_cell = False
        self.cells = []
        self.cell = ''
        self.mapping = {}

    def handle_starttag(self, tag, attrs):
        if tag == 'tr':
            self.in_row, self.cells = True, []
        elif self.in_row and tag in ('td', 'th'):
            self.in_cell, self.cell = True, ''

    def handle_data(self, data):
        if self.in_cell:
            self.cell += data

    def handle_endtag(self, tag):
        if tag in ('td', 'th') and self.in_cell:
            self.cells.append(self.cell.strip())
            self.in_cell = False
        elif tag == 'tr' and self.in_row:
            if len(self.cells) >= 3 and self.cells[0] == 'jira/classic:customField':
                source, target = self.cells[1:3]
                if source.isdigit() and target.isdigit():
                    self.mapping['customfield_' + source] = 'customfield_' + target
            self.in_row = False


def load_environment():
    """Read the existing literal env format without expanding secrets."""
    for path in (Path('env'), Path('../../env')):
        if not path.is_file():
            continue
        for line in path.read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
                value = value[1:-1]
            os.environ.setdefault(key.strip(), value)
        break


def cloud_config(environment):
    prefixes = ['JIRA_CLOUD_SANDBOX', 'JIRA_CLOUD_STG', 'JIRA_CLOUD'] if environment.upper() == 'SANDBOX' else ['JIRA_CLOUD_OPS', 'JIRA_CLOUD']
    prefix = next((p for p in prefixes if os.environ.get(p + '_URL')), None)
    if prefix is None:
        raise ValueError(f'Jira Cloud URL is not configured for {environment}')
    url, email, token = (os.environ.get(prefix + suffix, '').strip() for suffix in ('_URL', '_ADMIN_EMAIL', '_API_TOKEN'))
    if not all((url, email, token)):
        raise ValueError(f'Set {prefix}_URL, {prefix}_ADMIN_EMAIL, {prefix}_API_TOKEN')
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('Jira Cloud URL must be an HTTPS URL without embedded credentials/query/fragment')
    return url.rstrip('/'), (email, token)


def ssl_verification(args):
    """Cloud·원본 Jira 요청의 TLS 검증 설정.

    기본: False (사내 프록시/인증서 문제로 인증서·호스트 이름 검증을 생략).
    --ca-bundle <path>: 지정한 CA 파일로 검증을 켠다 (명시적으로 원할 때만).
    --insecure: 기본값과 같다 (기존 명령 호환용).
    """
    ca_bundle = getattr(args, 'ca_bundle', None)
    if ca_bundle and not getattr(args, 'insecure', False):
        ca_path = Path(ca_bundle).expanduser()
        if not ca_path.is_file():
            raise ValueError(f'CA bundle file not found: {ca_bundle}')
        return str(ca_path)
    return False


class _PerfStats:
    """Thread-safe timing totals so a slow bulk run shows where worker time goes."""
    def __init__(self):
        self._lock = threading.Lock()
        self._local = threading.local()
        self.reset()

    def reset(self):
        with self._lock:
            self.totals = {}
            self.throttled = 0
            self.throttle_sleep = 0.0

    def add(self, name, seconds, network=False):
        with self._lock:
            entry = self.totals.setdefault(name, [0, 0.0])
            entry[0] += 1
            entry[1] += seconds
        if network:
            self._local.net = getattr(self._local, 'net', 0.0) + seconds
        self._task_add(name, seconds)

    def throttle(self, seconds):
        with self._lock:
            self.throttled += 1
            self.throttle_sleep += seconds
        self._local.net = getattr(self._local, 'net', 0.0) + seconds
        self._task_add('429/5xx 대기', seconds)

    def _task_add(self, name, seconds):
        task = getattr(self._local, 'task', None)
        if task is not None:
            entry = task.setdefault(name, [0, 0.0])
            entry[0] += 1
            entry[1] += seconds

    def task_begin(self):
        """이 스레드에서 지금부터 add() 되는 시간을 작업(이슈) 단위로도 모은다 (perf.jsonl)."""
        self._local.task = {}

    def task_end(self):
        task, self._local.task = getattr(self._local, 'task', None), None
        return task or {}

    def snapshot(self):
        with self._lock:
            return {'perf': {name: [count, round(seconds, 3)] for name, (count, seconds) in self.totals.items()},
                    'throttle': [self.throttled, round(self.throttle_sleep, 3)]}

    def thread_network_seconds(self):
        return getattr(self._local, 'net', 0.0)

    def summary(self, elapsed, workers):
        """One line: per-category call count, average ms, and share of total worker time."""
        with self._lock:
            totals = {k: tuple(v) for k, v in self.totals.items()}
            throttled, sleep = self.throttled, self.throttle_sleep
        capacity = max(elapsed * max(workers, 1), 0.001)
        parts = []
        for name, (count, seconds) in sorted(totals.items(), key=lambda item: -item[1][1]):
            if count:
                parts.append(f'{name} {count:,}회 평균 {seconds / count * 1000:.0f}ms ({seconds / capacity * 100:.0f}%)')
        parts.append(f'429/5xx 대기 {throttled:,}회 {sleep:.0f}s ({sleep / capacity * 100:.0f}%)')
        return 'PERF | ' + ' | '.join(parts)


PERF = _PerfStats()


# Jira Cloud 가 429 와 함께 보내는 헤더. RateLimit-Reason 은 걸린 한도 종류,
# ATL-TraceId / X-ARequestId 는 Atlassian 지원팀이 해당 요청을 찾을 때 쓰는 ID.
RATE_LIMIT_HEADERS = ('RateLimit-Reason', 'Retry-After', 'X-RateLimit-Limit', 'X-RateLimit-Remaining',
                      'X-RateLimit-Reset', 'X-RateLimit-NearLimit', 'Beta-Retry-After', 'ATL-TraceId', 'X-ARequestId')


class _RateLimitLog:
    """429 응답 기록: 한도 종류(RateLimit-Reason)별 건수와 요청별 헤더 (ratelimit.json, Atlassian 문의용)."""
    MAX_EVENTS = 2000

    def __init__(self):
        self._lock = threading.Lock()
        self.reset()

    def reset(self):
        with self._lock:
            self.reasons = {}
            self.near_limit = 0
            self.events = []
            self.total = 0

    def near(self):
        with self._lock:
            self.near_limit += 1

    def record(self, response, method, path, attempt, delay):
        headers = {name: response.headers.get(name) for name in RATE_LIMIT_HEADERS if response.headers.get(name)}
        reason = headers.get('RateLimit-Reason') or '(헤더 없음)'
        event = {'time': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'method': method.upper(),
                 'path': path.split('?')[0], 'attempt': attempt + 1, 'waited_seconds': delay, 'headers': headers}
        with self._lock:
            self.total += 1
            self.reasons[reason] = self.reasons.get(reason, 0) + 1
            if len(self.events) < self.MAX_EVENTS:
                self.events.append(event)
        return event

    def snapshot(self):
        with self._lock:
            return {'total_429': self.total, 'by_reason': dict(sorted(self.reasons.items(), key=lambda x: -x[1])),
                    'near_limit_responses': self.near_limit, 'events': list(self.events),
                    'events_truncated': self.total > len(self.events)}

    def summary_line(self):
        with self._lock:
            if not self.total and not self.near_limit:
                return None
            reasons = ', '.join(f'{reason} {count:,}회' for reason, count in
                                sorted(self.reasons.items(), key=lambda x: -x[1])) or '-'
            return f'RATELIMIT | 429 {self.total:,}회 ({reasons}) | 한도 근접 응답 {self.near_limit:,}회'


RATE_LIMITS = _RateLimitLog()


# DC 사용자 → Cloud accountId (멘션 변환용). run() 시작 때 결과 폴더의 mention_user_map.json 으로 채운다.
MENTIONS = None


def _insert_cloud_mentions(document, cloud_value, snapshot, issue_key):
    """DC 멘션 링크를 Cloud 현재 값(덮어쓰기 전)에서 찾은 accountId 의 mention 노드로 바꾼다."""
    if not isinstance(document, dict):
        return
    from migration_mentions import cloud_mentions, insert_mentions
    found = cloud_mentions(cloud_value) if isinstance(cloud_value, dict) else {'users': {}, 'labels': {}}
    if MENTIONS is not None and found['users']:
        MENTIONS.learn(found['users'])
    converted, unmapped = insert_mentions(document, found, MENTIONS)
    if not converted and not unmapped:
        return
    snapshot['mentions'] = {'converted': converted,
                            'unmapped': [{'user': user, 'label': label} for user, label in unmapped]}
    _detail(f'[MENTION] {issue_key} | 멘션 변환 {converted}개'
            + (f' | accountId 못 찾음 {len(unmapped)}개: ' + ', '.join(user for user, _ in unmapped) if unmapped else ''))
    if unmapped:
        snapshot['warnings'].append('MENTION_UNMAPPED: Cloud accountId 를 못 찾아 링크로 남긴 멘션 '
                                    + ', '.join(f'{label or user}({user})' for user, label in unmapped))


def _perf_category(method, path):
    method = method.upper()
    if '/search/jql' in path:
        return 'Cloud 검색'
    if '/attachment/content/' in path:
        return 'Cloud 첨부 다운로드'
    if path.endswith('/attachments'):
        return 'Cloud 첨부 업로드'
    if '/rest/api/3/issue/' in path:
        return f'Cloud {method}'
    return f'Cloud 기타 {method}'


def _timed_source_get(get):
    def wrapper(*args, **kwargs):
        started = time.monotonic()
        try:
            return get(*args, **kwargs)
        finally:
            PERF.add('DC 다운로드', time.monotonic() - started, network=True)
    return wrapper


def comment_visibility_payload(visibility):
    """GET 으로 받은 댓글 공개 범위를 PUT 에 보낼 형태로 바꾼다.

    Cloud 는 GET 에서 {'type': 'role', 'value': 'Administrators', 'identifier': 'Administrators'} 처럼
    value 와 identifier 를 둘 다 주지만, PUT 에 둘 다 보내면 HTTP 400
    "The body parameters 'value' and 'identifier' are mutually exclusive." 로 거부한다. 하나만 보낸다.
    """
    if not isinstance(visibility, dict):
        return visibility
    cleaned = {'type': visibility.get('type')}
    if visibility.get('identifier'):
        cleaned['identifier'] = visibility['identifier']
    elif visibility.get('value'):
        cleaned['value'] = visibility['value']
    return cleaned


class ApiStats:
    """Count HTTP responses per conversion, including retries and DC auth fallback."""
    def __init__(self):
        self.lock = threading.Lock()
        self.context = threading.local()
        self.counts = {system: Counter(total=0) for system in ('DC', 'CLOUD')}

    def record(self, system, method, status, operation):
        with self.lock:
            self.counts[system]['total'] += 1
            self.counts[system][str(status)] += 1
        issue = getattr(self.context, 'issue', '-')
        _detail(f'[{system}][{method}][{status}] {issue} | {operation}')

    def report(self):
        for system, counts in self.counts.items():
            statuses = ' '.join(f'{code}={counts[code]}' for code in ('401', '403', '404', '429'))
            print(f'[API][{system}] 응답={counts["total"]} {statuses}', flush=True)


class CloudClient:
    def __init__(self, base_url, auth, session=None, verify=True):
        self.base_url, self.auth, self.session = base_url, auth, session
        self.verify = verify
        self._local = threading.local()
        self._sessions = []
        self._sessions_lock = threading.Lock()
        self.field_names, self.field_schemas = {}, {}
        self.unauthorized = threading.Event()
        self.observe = None
        self.admin_projects = set()
        self.auto_admin_projects = False
        self.account_id = None
        self._role_lock = threading.Lock()
        self._role_queue = ThreadPoolExecutor(max_workers=1, thread_name_prefix='cloud-role')
        self._role_futures = {}

    def check_access(self):
        if self.unauthorized.is_set():
            raise JiraAccessError('[CLOUD] HTTP 401 인증 실패로 변환 중단', 401)

    def _http_client(self):
        if self.session is not None:
            return self.session
        if not hasattr(self._local, 'session'):
            import requests
            session = requests.Session()
            with self._sessions_lock:
                self._sessions.append(session)
            self._local.session = session
        return self._local.session

    def close(self):
        """Close owned connections after all workers have finished."""
        self._role_queue.shutdown(wait=True)
        with self._sessions_lock:
            for session in self._sessions:
                session.close()
            self._sessions.clear()
        self._local = threading.local()

    def request(self, method, path, **kwargs):
        headers = {'Accept': 'application/json', **kwargs.pop('headers', {})}
        accepted = kwargs.pop('accepted_statuses', ())
        client = self._http_client()
        attempts = 1 if method.upper() == 'POST' else 4
        category = _perf_category(method, path)
        for attempt in range(attempts):
            self.check_access()
            call_started = time.monotonic()
            try:
                response = client.request(method, self.base_url + path, auth=self.auth,
                                          headers=headers, timeout=30,
                                          verify=self.verify, **kwargs)
            except Exception as error:
                PERF.add(category, time.monotonic() - call_started, network=True)
                if isinstance(error, ssl.SSLError) or type(error).__name__ == 'SSLError':
                    detail = str(error).lower()
                    if any(word in detail for word in ('certificate', 'cert_verify', 'hostname', 'self-signed')):
                        raise RuntimeError('[CLOUD] SSLError: 인증서 검증 실패. 서버 인증서와 사내 CA 체인을 확인하고 --ca-bundle <CA.pem>을 지정하세요.') from None
                    raise RuntimeError('[CLOUD] SSLError: TLS 연결 실패. 프록시와 TLS 설정을 확인하세요.') from None
                raise
            PERF.add(category, time.monotonic() - call_started, network=True)
            if response.status_code == 401:
                self.unauthorized.set()
            if self.observe:
                self.observe('CLOUD', method.upper(), response.status_code, category)
            if str(response.headers.get('X-RateLimit-NearLimit', '')).lower() == 'true':
                RATE_LIMITS.near()
            retrying = response.status_code in (429, 502, 503, 504) and attempt < attempts - 1
            if retrying:
                try:
                    delay = min(60, max(1, float(response.headers.get('Retry-After', 2 ** (attempt + 1)))))
                except (TypeError, ValueError):
                    delay = 2 ** (attempt + 1)
            if response.status_code == 429:
                event = RATE_LIMITS.record(response, method, path, attempt, delay if retrying else 0)
                rate_headers = event['headers']
                _detail(f'[CLOUD][429] {method.upper()} {category} | 시도 {attempt + 1}/{attempts} | '
                        f'RateLimit-Reason={rate_headers.get("RateLimit-Reason", "-")} | '
                        f'Retry-After={rate_headers.get("Retry-After", "-")} | '
                        + (f'{delay:g}초 대기 후 재시도' if retrying else '재시도 없음 → 실패')
                        + f' | trace={rate_headers.get("ATL-TraceId") or rate_headers.get("X-ARequestId") or "-"}')
            if retrying:
                response.close()
                PERF.throttle(delay)
                time.sleep(delay)
                continue
            status = response.status_code
            if status in (401, 403):
                response.close()
                raise JiraAccessError(f'[CLOUD] Jira {method} failed: HTTP {status}', status)
            if not 200 <= status < 300 and status not in accepted:
                # Keep only Jira's error messages, never auth headers or request bodies.
                detail = {}
                try:
                    body = response.json()
                    if isinstance(body, dict):
                        for key in ('errorMessages', 'errors', 'message'):
                            if body.get(key):
                                detail[key] = body[key]
                except ValueError:
                    pass
                finally:
                    response.close()
                message = f'[CLOUD] Jira {method} failed: HTTP {status}'
                if detail:
                    message += ' | ' + json.dumps(detail, ensure_ascii=False)[:4000]
                else:
                    message += ' | Jira 상세 오류 메시지 없음'
                error = RuntimeError(message)
                error.status_code = status
                error.jira_errors = detail
                raise error
            return response
        raise RuntimeError('Jira retry attempts exhausted')

    def _add_project_admin(self, project):
        def get(path, **params):
            response = self.request('GET', '/rest/api/3/' + path, params=params, allow_redirects=False)
            try:
                return response.json()
            finally:
                response.close()

        permission = get('mypermissions', projectKey=project, permissions='BROWSE_PROJECTS')
        browse = permission['permissions']['BROWSE_PROJECTS']['havePermission']
        if browse is not False:
            return False, f'Browse Projects={browse} | 역할 추가 생략'

        path = f'project/{project}/role'
        roles = get(path)
        role_id = roles['Administrators'].rstrip('/').rsplit('/', 1)[-1]
        if not role_id.isdigit():
            raise ValueError('Invalid Administrators role ID')
        path += '/' + role_id
        role = get(path)
        if role['name'] != 'Administrators' or not isinstance(role['actors'], list):
            raise ValueError('Invalid Administrators role response')
        if any((actor.get('actorUser') or {}).get('accountId') == self.account_id
               for actor in role['actors']):
            return False, '이미 Administrators 구성원 | 권한 구성표 확인 필요'
        response = self.request('POST', '/rest/api/3/' + path, json={'user': [self.account_id]},
                                allow_redirects=False)
        response.close()
        return True, f'Administrators 추가 요청 성공 | {ROLE_PROPAGATION_SECONDS}초 후 이슈 재조회'

    def _process_role_request(self, project):
        try:
            added, message = self._add_project_admin(project)
        except Exception as error:
            self.check_access()
            added = False
            message = (f'권한 확인 또는 역할 추가 실패 | {type(error).__name__} '
                       f'HTTP {getattr(error, "status_code", "-")} | 원래 조회 오류 유지')
        retry_at = time.monotonic() + ROLE_PROPAGATION_SECONDS if added else None
        line = f'[CLOUD][ROLE] {project} | account={_account_tag(self.account_id)} | {message}'
        print(line, flush=True)
        if _DETAIL_LOG is not None:
            _DETAIL_LOG.write(line)
        return retry_at

    def _recover_project_access(self, project, started):
        # Keep completed jobs too, including failures, for the entire run.
        with self._role_lock:
            job = self._role_futures.get(project)
            if job is None:
                job = self._role_queue.submit(self._process_role_request, project)
                self._role_futures[project] = job
        # Wait outside the queue so other projects can request access immediately.
        retry_at = job.result()
        if retry_at is None or started >= retry_at:
            return False
        remaining = retry_at - time.monotonic()
        if remaining > 0:
            time.sleep(remaining)
        return True

    def _get_issue(self, issue_key, params, suffix=''):
        path = '/rest/api/3/issue/' + quote(issue_key, safe='') + suffix
        started = time.monotonic()
        try:
            return self.request('GET', path, params=params)
        except RuntimeError as error:
            if (getattr(error, 'status_code', None) != 404 or not self.account_id
                    or not ISSUE_KEY.fullmatch(issue_key)):
                raise
            project = issue_key.rsplit('-', 1)[0].upper()
            if ((not self.auto_admin_projects and project not in self.admin_projects)
                    or not self._recover_project_access(project, started)):
                raise
            return self.request('GET', path, params=params)

    def read_fields(self, issue_key, fields, expand=True):
        """expand=False skips names/schema once they are cached (smaller, faster readback)."""
        params = {'fields': ','.join(fields)}
        if expand:
            params['expand'] = 'names,schema'
        response = self._get_issue(issue_key, params)
        try:
            data = response.json()
            if expand:
                with self._sessions_lock:
                    self.field_names.update(data.get('names') or {})
                    self.field_schemas.update(data.get('schema') or {})
            return data['fields']
        finally:
            response.close()

    def has_field_metadata(self, field_id):
        with self._sessions_lock:
            return field_id in self.field_names and field_id in self.field_schemas

    def list_comments(self, issue_key):
        """All comments of an issue, oldest first (ADF bodies, visibility included)."""
        comments, start = [], 0
        while True:
            response = self._get_issue(issue_key, {'startAt': start, 'maxResults': 100, 'orderBy': 'created'}, '/comment')
            try:
                data = response.json()
            finally:
                response.close()
            page = data.get('comments') or []
            comments.extend(page)
            start += len(page)
            if not page or start >= int(data.get('total') or 0):
                return comments

    def read_comment(self, issue_key, comment_id):
        response = self.request('GET', '/rest/api/3/issue/' + quote(issue_key, safe='') + '/comment/'
                                + quote(str(comment_id), safe=''))
        try:
            return response.json()
        finally:
            response.close()

    def update_comment(self, issue_key, comment_id, body, visibility=None):
        """PUT a comment body. Visibility is sent back unchanged so restricted comments stay restricted.

        Returns (status_code, saved_comment_or_None).
        """
        payload = {'body': body}
        if visibility:
            payload['visibility'] = comment_visibility_payload(visibility)
        response = self.request('PUT', '/rest/api/3/issue/' + quote(issue_key, safe='') + '/comment/'
                                + quote(str(comment_id), safe=''), params={'notifyUsers': 'false'}, json=payload)
        try:
            try:
                data = response.json() if response.content else None
            except ValueError:
                data = None
            return response.status_code, data if isinstance(data, dict) else None
        finally:
            response.close()

    def write_fields(self, issue_key, fields):
        response = self.request('PUT', '/rest/api/3/issue/' + quote(issue_key, safe=''),
                                params={'notifyUsers': 'false'}, json={'fields': fields})
        try:
            return response.status_code
        finally:
            response.close()

    def write_fields_returning(self, issue_key, fields):
        """PUT with returnIssue=true: the saved fields come back in the same round trip.

        Returns (status_code, fields_or_None). None means the body had no usable
        fields, so the caller must fall back to a separate GET readback.
        """
        response = self.request('PUT', '/rest/api/3/issue/' + quote(issue_key, safe=''),
                                params={'notifyUsers': 'false', 'returnIssue': 'true'},
                                json={'fields': fields})
        try:
            observed = None
            if response.status_code == 200 and response.content:
                try:
                    body = response.json()
                except ValueError:
                    body = None
                if isinstance(body, dict) and isinstance(body.get('fields'), dict):
                    observed = body['fields']
            return response.status_code, observed
        finally:
            response.close()

    def search_fields(self, keys, fields, expand=False):
        """Bulk-read fields of several issues with one JQL search (GET, so retries apply).

        Returns {issue_key: fields}. Issues that are missing, renamed or not
        visible are simply absent; callers fall back to read_fields for them.
        Raises on HTTP errors (e.g. 400 when a key in the list does not exist).
        """
        jql = 'key in (' + ','.join('"' + key + '"' for key in keys) + ')'
        found, token, previous = {}, None, set()
        while True:
            params = {'jql': jql, 'fields': ','.join(fields), 'maxResults': max(1, len(keys))}
            if expand:
                params['expand'] = 'names,schema'
            if token:
                params['nextPageToken'] = token
            response = self.request('GET', '/rest/api/3/search/jql', params=params)
            try:
                data = response.json()
            finally:
                response.close()
            if expand:
                with self._sessions_lock:
                    self.field_names.update(data.get('names') or {})
                    self.field_schemas.update(data.get('schema') or {})
            for issue in data.get('issues') or []:
                if isinstance(issue, dict) and issue.get('key') and isinstance(issue.get('fields'), dict):
                    found[issue['key'].upper()] = issue['fields']
            token = data.get('nextPageToken')
            if data.get('isLast') is True or not token:
                return found
            if token in previous:
                raise RuntimeError('Jira search returned a repeated page token')
            previous.add(token)

    def search_keys(self, jql, page_size=100):
        token, previous = None, set()
        while True:
            params = {'jql': jql, 'maxResults': page_size, 'fields': 'id'}
            if token:
                params['nextPageToken'] = token
            data = self.request('GET', '/rest/api/3/search/jql', params=params).json()
            for issue in data.get('issues', []):
                yield issue['key']
            token = data.get('nextPageToken')
            if data.get('isLast') is True or not token:
                break
            if token in previous:
                raise RuntimeError('Jira search returned a repeated page token')
            previous.add(token)


def save_json(path, value, compact=False):
    started = time.monotonic()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    if compact:
        text = json.dumps(value, ensure_ascii=False, separators=(',', ':'))
    else:
        text = json.dumps(value, ensure_ascii=False, indent=2)
    temporary.write_text(text + '\n', encoding='utf-8')
    temporary.replace(path)
    PERF.add('결과 JSON 저장', time.monotonic() - started)


def _timed(name, function, *args, **kwargs):
    started = time.monotonic()
    try:
        return function(*args, **kwargs)
    finally:
        PERF.add(name, time.monotonic() - started)


# Per-row detail logs ([READ]/[CONVERT]/[VERIFY] ...). --quiet turns them off;
# warnings, diffs and failures are always printed.
_QUIET = False
# 행별 상세 로그는 결과 폴더의 detail.log 에만 쓴다 (화면 출력은 윈도우 콘솔에서 느리고 모든 스레드가 줄을 서므로).
# --verbose 면 화면에도 출력한다. detail.log 가 없을 때(다른 스크립트에서 호출)는 예전처럼 화면에 출력한다.
_VERBOSE = False
_DETAIL_LOG = None


class _DetailLog:
    def __init__(self, path):
        self.path = Path(path)
        self.file = self.path.open('a', encoding='utf-8')
        self.lock = threading.Lock()
        self.flushed = time.monotonic()

    def write(self, message):
        line = f'{datetime.now().strftime("%H:%M:%S")} {message}\n'
        with self.lock:
            if self.file.closed:
                return
            self.file.write(line)
            now = time.monotonic()
            if now - self.flushed >= 1.0:          # tail 로 볼 수 있게 1초마다 내보냄
                self.file.flush()
                self.flushed = now

    def close(self):
        with self.lock:
            if not self.file.closed:
                self.file.close()


def _detail(message):
    if _QUIET:
        return
    log = _DETAIL_LOG
    if log is not None:
        log.write(message)
        if not _VERBOSE:
            return
    print(message, flush=True)


def _is_cloud_client(client):
    """True only for a real CloudClient (tests may patch the class itself with a Mock)."""
    return isinstance(CloudClient, type) and isinstance(client, CloudClient)


def _read_issue_fields(client, issue_key, fields, field_id=None):
    """Request names/schema only until the field's metadata is cached (real CloudClient only).

    field_id may be one field or a list (issue-level read of several fields).
    """
    meta = [field_id] if isinstance(field_id, str) else list(field_id or [])
    if _is_cloud_client(client) and meta and all(client.has_field_metadata(f) for f in meta):
        return client.read_fields(issue_key, fields, expand=False)
    return client.read_fields(issue_key, fields)


def _cached_dc_base_urls(source):
    """DC base URLs never change during a run; compute them once per source client."""
    cached = getattr(source, '_convert_adf_dc_urls', None)
    if isinstance(cached, list):
        return cached
    urls = _collect_dc_base_urls(source)
    try:
        source._convert_adf_dc_urls = urls
    except AttributeError:
        pass
    return urls


class Checkpoints:
    """Store batches as SQLite deltas and consolidate them into the legacy JSON on flush."""
    def __init__(self, path, context, flush_interval=50):
        self.path, self.context = Path(path), context
        self.flush_interval = flush_interval
        self._dirty = 0
        self._pending = {}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path.with_suffix('.sqlite3'), timeout=60)
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            self.db.execute('CREATE TABLE IF NOT EXISTS changes (context TEXT, key TEXT, status TEXT, '
                            'at TEXT, PRIMARY KEY (context, key)) WITHOUT ROWID')
            existing = self._read_snapshot().get('contexts', {}).get(context, {})
            self.statuses = {key: record.get('status') for key, record in existing.items()}
            self.statuses.update(self.db.execute('SELECT key, status FROM changes WHERE context = ?', (context,)))

    def _read_snapshot(self):
        try:
            return json.loads(self.path.read_text(encoding='utf-8'))
        except (FileNotFoundError, json.JSONDecodeError):
            return {'contexts': {}}

    def should_resume(self, key, *, single_issue=False, retry_skipped=False):
        if single_issue:
            return False
        status = self.statuses.get(key)
        return status in ('SUCCEEDED', 'SUCCEEDED_WITH_WARNINGS') or (status == 'SKIPPED' and not retry_skipped)

    def clear_key(self, key):
        if self.statuses.get(key) is not None:
            self._change(key, None, None)

    def record(self, key, status):
        self._change(key, status, datetime.now(timezone.utc).isoformat())

    def _change(self, key, status, at):
        self.statuses[key] = status
        self._pending[key] = (self.context, key, status, at)
        self._dirty += 1
        if self._dirty >= self.flush_interval:
            self._commit_batch()

    def _commit_batch(self):
        if self._pending:
            with self.db:
                self.db.executemany('INSERT OR REPLACE INTO changes (context, key, status, at) '
                                    'VALUES (?, ?, ?, ?)', self._pending.values())
            self._pending.clear()
            self._dirty = 0

    def flush(self):
        self._commit_batch()
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            if not self.db.execute('SELECT 1 FROM changes LIMIT 1').fetchone():
                return
            saved = self._read_snapshot()
            contexts = saved.setdefault('contexts', {})
            for context, key, status, at in self.db.execute('SELECT context, key, status, at FROM changes'):
                records = contexts.setdefault(context, {})
                if status is None:
                    records.pop(key, None)
                else:
                    records[key] = {'status': status, 'at': at}
            # Replaying these upserts/deletions after a crash during replace is idempotent.
            temporary = self.path.with_suffix('.json.tmp')
            with temporary.open('w', encoding='utf-8') as stream:
                json.dump(saved, stream, ensure_ascii=False, separators=(',', ':'))
                stream.write('\n')
            temporary.replace(self.path)
            self.db.execute('DELETE FROM changes')

    def close(self):
        try:
            self.flush()
        finally:
            self.db.close()


def build_parser():
    parser = argparse.ArgumentParser(description='Migrate data.html source content and attachments to Jira Cloud ADF')
    parser.add_argument('legacy', nargs='*', help='Issue key alone runs one SANDBOX real test; [dry-run|real] [CFMT-3] also accepted')
    parser.add_argument('--env', '-e', type=str.upper, choices=('SANDBOX', 'OPS'), default='SANDBOX')
    targets = parser.add_mutually_exclusive_group()
    targets.add_argument('--issue', help='Source issue(s) to retest, e.g. ABC-1 or ABC-1,ABC-2,XYZ-3 '
                                         '(no row counting, ignores previous completion records)')
    targets.add_argument('--project', '-p', help='Comma-separated source project keys in data.html')
    targets.add_argument('--jql', help=argparse.SUPPRESS)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--dry-run', action='store_true', help='Preview only (default)')
    mode.add_argument('--real-run', action='store_true', help='Save changed ADF fields to Cloud')
    roles = parser.add_mutually_exclusive_group()
    roles.add_argument('--auto-admin-projects', action='store_true',
                       help='실제 반영 시 조회 404 및 Browse Projects 권한 부재가 확인되면 '
                            '대상 이슈 키의 프로젝트 Administrators에 실행 계정 추가 (역할 유지)')
    roles.add_argument('--admin-projects', help='실제 반영 시 조회 404 및 Browse Projects 권한 부재가 확인되면 '
                        '실행 계정을 Administrators에 추가할 프로젝트 키 (쉼표 구분, 역할 유지)')
    parser.add_argument('--field', action='append', dest='fields', help='Filter source field IDs (default: all supported fields from export)')
    parser.add_argument('--retry-skipped', action='store_true', help='Re-evaluate previous SKIPPED items; preserve successful completion records')
    parser.add_argument('--retry-all', '--force-restart', action='store_true', dest='retry_all',
                        help='Ignore all previous SUCCESS/SKIPPED records and reprocess every row from scratch')
    parser.add_argument('--created-from', default=None, help='Include only issues created on or after YYYY-MM-DD')
    parser.add_argument('--created-until', default=None, help='Include only issues created on or before YYYY-MM-DD (e.g. 2026-10-23)')
    parser.add_argument('--input', '-i', default='data.jsonl', help='Exported Jira rows (default: data.jsonl or data.html)')
    parser.add_argument('--source-env', choices=('OPS', 'STG'), default='OPS', help='Original Jira used for filename-only attachment lookup')
    parser.add_argument('--source-alias', action='append', dest='source_aliases', help='Additional trusted original Jira URL using selected source credentials')
    parser.add_argument('--field-map', help='JSON/HTML field mapping; defaults to ../' + FIELD_MAP_FILENAME + ' when present')
    parser.add_argument('--allow-same-field-ids', action='store_true',
                        help='Explicitly allow unmapped custom fields to use their source IDs')
    parser.add_argument('--target-issue', help='Optional Cloud issue override for a single source-issue test')
    parser.add_argument('--output-dir', '-o', default='convert_adf_reports')
    parser.add_argument('--workers', '-w', type=auto_tune.parse_workers, default=4,
                        help='동시 처리 워커(스레드) 수 1-32 또는 auto (auto: 8개에서 시작해 2분마다 처리 속도·429·메모리를 보고 2~32 사이로 조절)')
    parser.add_argument('--processes', type=int, default=None,
                        help='HTML/위키 변환·보존 검사를 돌릴 별도 프로세스 수 0-16 (기본: 자동 = CPU 코어-1, 최대 4; 0 이면 끄기). '
                             '스레드는 네트워크 대기를, 프로세스는 변환 계산을 병렬로 처리한다')
    parser.add_argument('--no-perf-log', action='store_true',
                        help='결과 폴더에 성능 진단 로그(perf.jsonl)를 남기지 않음 (기본: 남김, analyze_perf.py 로 요약)')
    totals = parser.add_mutually_exclusive_group()
    totals.add_argument('--total', '-t', type=int, default=None,
                        help='전체 대상 필드 행 수 (미지정 시 input 파일에서 자동 계산)')
    totals.add_argument('--no-count', action='store_true', help='전체 행 수 사전 집계 없이 바로 변환')
    tls = parser.add_mutually_exclusive_group()
    tls.add_argument('--ca-bundle', help='CA 인증서(.pem/.crt)로 TLS 검증을 켤 때만 지정 (기본: 검증 생략)')
    tls.add_argument('--insecure', action='store_true', help=argparse.SUPPRESS)  # 기본값과 같음 (기존 명령 호환)
    parser.add_argument('--no-prompt', action='store_true')
    parser.add_argument('--html-only', action='store_true',
                        help='Only convert fields containing HTML elements or JEditor markup (skips plain text/non-rich-text fields)')
    parser.add_argument('--debug', action='store_true', help='Print source snippets and first readback differences (may contain field content)')
    parser.add_argument('--no-cache', action='store_true',
                        help='완료 기록 캐시(migration_cache.sqlite3)를 쓰지 않음: 이전에 성공한 항목도 Cloud 와 다시 비교')
    parser.add_argument('--verbose', action='store_true',
                        help='행별 상세 로그를 화면에도 출력 (기본: 결과 폴더 detail.log 에만 기록, 화면에는 경고/실패만)')
    parser.add_argument('--quiet', '-q', action='store_true',
                        help='Per-row detail logs off; print only failures, warnings and verification mismatches (full results stay in results.jsonl)')
    parser.add_argument('--force-write', action='store_true',
                        help='PUT and re-verify even when the converted ADF already equals the Cloud value')
    parser.add_argument('--no-batch', action='store_true',
                        help='Disable issue-level batching (one GET/PUT per field row, previous behaviour)')
    parser.add_argument('--no-bulk-read', action='store_true',
                        help='Read current Cloud values with one GET per issue instead of bulk JQL search')
    parser.add_argument('--bulk-read-size', type=int, default=50,
                        help='Issues per bulk JQL search request (1-100, default 50)')
    parser.add_argument('--verify-get', action='store_true',
                        help='Verify with a separate GET after each PUT instead of the PUT returnIssue response')
    parser.add_argument('--cloud-markdown', action='store_true', help=argparse.SUPPRESS)
    return parser


def _validate_yyyy_mm_dd(value: str | None) -> str | None:
    if not value:
        return None
    s = value.strip()
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', s):
        raise ValueError(f'날짜는 YYYY-MM-DD 형식이어야 합니다: {value}')
    datetime.strptime(s, '%Y-%m-%d')
    return s


def _parse_date_range_input(raw: str) -> tuple[str | None, str | None]:
    text = (raw or '').strip()
    if not text:
        return None, None
    if '~' in text:
        left, right = text.split('~', 1)
        start = _validate_yyyy_mm_dd(left) if left.strip() else None
        end = _validate_yyyy_mm_dd(right) if right.strip() else None
    else:
        start, end = None, _validate_yyyy_mm_dd(text)
    if start and end and start > end:
        raise ValueError(f'시작일이 종료일보다 늦습니다: {start} ~ {end}')
    return start, end


def _format_created_filter(created_from: str | None, created_until: str | None) -> str:
    if created_from and created_until:
        return f'{created_from} ~ {created_until}'
    if created_until:
        return f'~ {created_until}'
    if created_from:
        return f'{created_from} ~'
    return '전체'


def _extract_created_date(value) -> str | None:
    if not value:
        return None
    match = re.match(r'^(\d{4}-\d{2}-\d{2})', str(value).strip())
    return match.group(1) if match else None


def _matches_created_filter(created_value, created_from: str | None, created_until: str | None) -> tuple[bool, str | None]:
    created_date = _extract_created_date(created_value)
    if not created_date:
        return False, None
    if created_from and created_date < created_from:
        return False, created_date
    if created_until and created_date > created_until:
        return False, created_date
    return True, created_date


def normalize_args(args, parser):
    legacy_mode = None
    positional_issue = False
    positional_keys = []
    for value in args.legacy:
        if value.lower() in ('real', 'real-run', 'dry', 'dry-run'):
            if legacy_mode is not None:
                parser.error('Specify the execution mode only once')
            legacy_mode = value.lower()
        elif split_issue_keys(value) and all(ISSUE_KEY.fullmatch(key) for key in split_issue_keys(value)) \
                and not (args.issue or args.project or args.jql):
            positional_keys.extend(split_issue_keys(value))
            positional_issue = True
        else:
            parser.error(f'Unsupported legacy argument: {value}')
    if positional_keys:
        args.issue = ','.join(positional_keys)
    if not args.dry_run and not args.real_run and legacy_mode in ('real', 'real-run'):
        args.real_run = True
    if positional_issue:
        if args.env != 'SANDBOX':
            parser.error('이슈 번호만 입력하는 단건 테스트는 SANDBOX 전용입니다. OPS는 --issue와 실행 모드를 명시하세요.')
        if not args.dry_run and not args.real_run and legacy_mode not in ('dry', 'dry-run'):
            args.real_run = True
        args.workers = 1
    if args.auto_admin_projects and (not args.real_run or args.dry_run):
        parser.error('--auto-admin-projects는 실제 반영 모드에서만 사용할 수 있습니다.')
    if args.admin_projects is not None:
        projects = [key.strip().upper() for key in args.admin_projects.split(',')]
        if not args.real_run or args.dry_run:
            parser.error('--admin-projects는 실제 반영 모드에서만 사용할 수 있습니다.')
        if not all(re.fullmatch(r'[A-Z][A-Z0-9_]*', key) for key in projects):
            parser.error('--admin-projects에는 프로젝트 키를 쉼표로 구분해 입력하세요.')
        args.admin_projects = ','.join(dict.fromkeys(projects))
    args.issues = []
    if args.issue:
        args.issues = list(dict.fromkeys(key.upper() for key in split_issue_keys(args.issue)))
        if not args.issues or any(not ISSUE_KEY.fullmatch(key) for key in args.issues):
            parser.error('Invalid issue key (여러 건은 쉼표로 구분: ABC-1,ABC-2)')
        args.issue = ','.join(args.issues)
    args.fields = list(dict.fromkeys(args.fields)) if args.fields else None
    if args.fields and any(not (FIELD_ID.fullmatch(field) or field == 'comment') for field in args.fields):
        parser.error('--field must be description, environment or customfield_<id>')
    if args.workers == 'auto':
        args.auto_workers, args.workers = True, auto_tune.AUTO_START_WORKERS
    elif not getattr(args, 'auto_workers', False):
        args.auto_workers = False
    if args.issue or positional_issue:
        args.auto_workers = False
    if not 1 <= args.workers <= 32:
        parser.error('--workers must be between 1 and 32 (or auto)')
    if getattr(args, 'processes', None) is not None and not 0 <= args.processes <= 16:
        parser.error('--processes must be between 0 and 16')
    if not 1 <= getattr(args, 'bulk_read_size', 50) <= 100:
        parser.error('--bulk-read-size must be between 1 and 100')
    if args.total is not None and args.total <= 0:
        parser.error('--total must be greater than 0')
    if args.target_issue:
        args.target_issue = args.target_issue.upper()
        if len(args.issues) != 1 or not ISSUE_KEY.fullmatch(args.target_issue):
            parser.error('--target-issue requires one source --issue and a valid target key')
    if args.project:
        projects = [key.strip().upper() for key in args.project.split(',')]
        if any(not re.fullmatch(r'[A-Z][A-Z0-9_]*', key) for key in projects):
            parser.error('Invalid project key')
        args.project = ','.join(projects)
    if args.jql:
        parser.error('data.html mode selects source rows by issue/project; Cloud JQL is not an input source')
    try:
        args.created_from = _validate_yyyy_mm_dd(getattr(args, 'created_from', None))
        args.created_until = _validate_yyyy_mm_dd(getattr(args, 'created_until', None))
    except ValueError as err:
        parser.error(str(err))
    if args.created_from and args.created_until and args.created_from > args.created_until:
        parser.error('--created-from must be on or before --created-until')
    if not Path(args.input).is_file():
        if args.input == 'data.jsonl' and Path('data.html').is_file():
            args.input = 'data.html'
        elif args.input == 'data.html' and Path('data.jsonl').is_file():
            args.input = 'data.jsonl'
        else:
            parser.error(f'Input export not found: {args.input}')
    return args


# 대화형 입력은 cli_prompt 공통 모듈을 쓴다 (convert_adf_dc / scan_wiki_loss 도 이 이름으로 가져다 쓴다).
prompt_value = cli_prompt.ask
prompt_menu = cli_prompt.menu


def interactive_args(parser):
    print(f'\ndata.jsonl / data.html → ADF / 첨부파일 이전 v{VERSION}')
    args = parser.parse_args([])
    print('\n[1/8] 입력 파일')
    default_in = 'data.jsonl' if Path('data.jsonl').is_file() else ('data.html' if Path('data.html').is_file() else 'data.jsonl')
    args.input = prompt_value(f'내보내기 파일 (.jsonl 또는 .html) [기본 {default_in}]: ', default_in,
        valid=lambda value: Path(value).expanduser().is_file(), error='존재하는 .jsonl 또는 .html 파일 경로를 입력하세요.')
    args.input = str(Path(args.input).expanduser())
    environment = prompt_menu('[2/8] 대상 Jira Cloud 환경', {'1': 'SANDBOX', '2': 'OPS'})
    args.env = 'SANDBOX' if environment == '1' else 'OPS'
    selected = prompt_menu('[3/8] data.html 처리 범위',
                           {'1': '이슈 지정 재테스트 (한 건 또는 여러 건)', '2': '프로젝트', '3': '파일 전체'})
    if selected == '1':
        keys = prompt_value('원본 이슈 번호 (여러 건은 쉼표/공백 구분, 예: ABC-1, ABC-2): ',
                            valid=lambda value: bool(split_issue_keys(value))
                            and all(ISSUE_KEY.fullmatch(key) for key in split_issue_keys(value)),
                            error='ABC-123 형식의 이슈 번호를 쉼표나 공백으로 구분해 입력하세요.')
        args.issue = ','.join(dict.fromkeys(key.upper() for key in split_issue_keys(keys)))
        print('지정한 이슈는 이전 성공/완료 기록을 무시하고 모든 해당 필드 행을 다시 처리합니다 (이슈마다 결과 폴더·detail.log 생성).')
        if ',' not in args.issue:
            target = prompt_value('대상 Cloud 이슈 번호 [기본 원본과 동일]: ', args.issue,
                                 valid=lambda value: bool(ISSUE_KEY.fullmatch(value))).upper()
            args.target_issue = target if target != args.issue else None
    elif selected == '2':
        args.project = prompt_value('프로젝트 키 (쉼표 구분): ',
            valid=lambda value: all(re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', key.strip()) for key in value.split(','))).upper()
    if not args.issue:
        while True:
            date_raw = prompt_value('생성일 조건 (예: 2026-10-23, ~2026-10-23, 2026-01-01~2026-10-23) [Enter: 전체]: ',
                                    optional=True)
            try:
                args.created_from, args.created_until = _parse_date_range_input(date_raw)
                break
            except ValueError:
                print('YYYY-MM-DD 또는 시작일~종료일 형식으로 입력하세요 (예: 2026-10-23).')
    print('\n[4/8] 처리할 필드')
    fields = prompt_value('필드 ID (쉼표 구분, 전체 필드는 *) [기본 *]: ', '*',
        valid=lambda value: value == '*' or all(
            FIELD_ID.fullmatch(field.strip()) or field.strip() == 'comment' for field in value.split(',')))
    args.fields = None if fields == '*' else [field.strip() for field in fields.split(',')]
    default_mapping = Path('..') / FIELD_MAP_FILENAME
    if default_mapping.is_file():
        args.field_map = str(default_mapping)
        print(f'필드 매핑: {default_mapping} (자동 사용; 다른 파일은 --field-map 지정)')
    else:
        args.field_map = None
        print(f'필드 매핑: {default_mapping} 없음 (매핑 없는 커스텀 필드는 처리 실패)')
    print('댓글 행은 첨부파일 다운로드·업로드 없이 ADF 변환만 수행합니다 (32,767자 초과 시 원본 HTML 첨부).')
    print('※ Cloud/원본 Jira SSL 인증서 검증은 생략합니다 (기본값).')
    source = prompt_menu('[5/8] 원본 첨부파일 Jira 환경 (파일명만 있는 참조에 사용)', {'1': 'OPS', '2': 'STG'})
    args.source_env = 'OPS' if source == '1' else 'STG'
    aliases = prompt_value('같은 인증을 사용할 원본 별칭 URL (쉼표 구분) [Enter: env 설정만 사용]: ', optional=True)
    args.source_aliases = [value.strip() for value in aliases.split(',') if value.strip()]
    print('첨부 URL은 env에 설정된 원본 Jira 호스트에서만 다운로드합니다.')
    print('\n[6/8] 재시도/동시 처리/결과')
    if args.issue:
        print('단건: 완료 기록 무시, 워커 1개')
        args.workers = 1
    else:
        resume_choice = prompt_menu(
            '이전 기록 처리 방식',
            {
                '1': 'SKIPPED만 다시 처리 (성공 기록은 유지)',
                '2': '기존 기록 유지 (성공/SKIPPED 건너뛰고 이어서 진행)',
                '3': '처음부터 전체 다시 처리 (성공/SKIPPED 기록 모두 무시)',
            },
        )
        args.retry_skipped = resume_choice == '1'
        args.retry_all = resume_choice == '3'
        workers = prompt_value('워커 수 (1~32, auto=실행 중 자동 최적화) [기본 auto]: ', 'auto',
                               lambda value: value.lower() == 'auto' or (value.isdigit() and 1 <= int(value) <= 32))
        args.workers = 'auto' if workers.lower() == 'auto' else int(workers)
        args.processes = cpu_offload.prompt_processes(prompt_value)
    args.output_dir = prompt_value('결과 디렉터리 [기본 convert_adf_reports]: ', 'convert_adf_reports')
    mode = prompt_menu('[7/8] 실행 모드', {
        '1': '미리보기 (다운로드/업로드/필드 저장 안 함)',
        '2': '실제 반영 (첨부 이전 및 ADF 저장)',
        '3': '실제 반영 + 조회 404 및 조회 권한 부재 시 대상 이슈 키로 프로젝트를 찾아 실행 계정을 Administrators에 추가 (실행 후 유지)',
    })
    args.real_run, args.dry_run = mode != '1', mode == '1'
    args.auto_admin_projects = mode == '3'
    print('\n[8/8] 실행 설정')
    print(f'  입력: {args.input} | 범위: {args.issue or args.project or "파일 전체"}')
    print(f'  Cloud: {args.env} | 원본: {args.source_env} | 대상 이슈: {args.target_issue or "원본과 동일"}')
    retry_label = (
        '처음부터 전체 다시 처리 (성공/SKIPPED 모두 무시)'
        if getattr(args, 'retry_all', False)
        else ('SKIPPED만 다시 처리 (성공 유지)' if args.retry_skipped else '기존 기록 유지')
    )
    ssl_label = f'CA 번들 검증 ({args.ca_bundle})' if getattr(args, 'ca_bundle', None) else '검증 생략 (기본)'
    print(f'  필드: {", ".join(args.fields) if args.fields else "파일의 모든 ADF 필드"} | 생성일: {_format_created_filter(args.created_from, args.created_until)}')
    print(f'  재시도: {retry_label} | SSL: {ssl_label} | 실행: {"실제 반영" if args.real_run else "미리보기"}\n')
    return args


def load_field_map(path):
    if not path:
        default_path = Path('..') / FIELD_MAP_FILENAME
        if not default_path.is_file():
            return {}
        path = default_path
    mapping_path = Path(path).expanduser()
    with mapping_path.open('r', encoding='utf-8') as f:
        head = f.read(4096)
        is_html = mapping_path.suffix.lower() in ('.html', '.htm') or '<table' in head.lower()
        if is_html:
            parser = JiraFieldMappingParser()
            parser.feed(head)
            while chunk := f.read(1048576):
                parser.feed(chunk)
            parser.close()
            mapping = parser.mapping
            if not mapping:
                raise ValueError('No jira/classic:customField mappings found in HTML file')
        else:
            mapping = json.loads(head + f.read())
    if not isinstance(mapping, dict) or any(not FIELD_ID.fullmatch(key) or not isinstance(value, str) or not FIELD_ID.fullmatch(value) for key, value in mapping.items()):
        raise ValueError('Field mapping JSON must contain source field ID: target field ID entries')
    return mapping


def run_issue_list(args, client, issue_rows):
    """여러 이슈를 한 건씩 차례로 재테스트한다. 이슈마다 결과 폴더(detail.log, results.jsonl, 행별 JSON)가 생긴다."""
    base_output, outcomes, exit_code = args.output_dir, [], 0
    targets = [(key, rows) for key, rows in issue_rows.items() if rows]
    for index, (key, rows) in enumerate(targets, 1):
        print(f'\n========== [{index}/{len(targets)}] {key} ({len(rows)}개 행) ==========', flush=True)
        args.issue, args._single_issue_rows = key, rows
        before = set(Path(base_output).glob('*/results.jsonl')) if Path(base_output).is_dir() else set()
        try:
            code = run_file_conversion(args, client)
        except KeyboardInterrupt:
            raise
        except Exception as error:
            print(f'[여러 건] {key} 실행 중단: {type(error).__name__}: {error}', flush=True)
            code = 1
        if _is_cloud_client(client):
            client.check_access()
        exit_code = max(exit_code, code or 0)
        after = set(Path(base_output).glob('*/results.jsonl')) if Path(base_output).is_dir() else set()
        outcomes.append((key, code, sorted(after - before)))
    print('\n========== 여러 건 실행 결과 ==========')
    for key, code, new_results in outcomes:
        statuses = []
        for path in new_results:
            try:
                with open(path, encoding='utf-8') as stream:
                    statuses.extend(json.loads(line).get('status') for line in stream if line.strip())
            except (OSError, ValueError):
                pass
        summary = ', '.join(f'{status} {count}' for status, count in Counter(statuses).items()) or ('실패' if code else '-')
        folder = new_results[0].parent if new_results else '-'
        print(f'  {key}: {summary} | 결과: {folder}')
    for key in (key for key, rows in issue_rows.items() if not rows):
        print(f'  {key}: 입력 파일에 없음 (건너뜀)')
    args.issue = ','.join(args.issues)
    return exit_code


def split_issue_keys(value):
    """'ABC-1, ABC-2 XYZ-3' → ['ABC-1', 'ABC-2', 'XYZ-3'] (대문자)."""
    return [key.upper() for key in re.split(r'[\s,;]+', value or '') if key]


def collect_issue_rows(args):
    """지정한 이슈들의 행을 입력 파일에서 한 번에 찾는다 (여러 건이어도 파일은 한 번만 읽음).

    반환: {이슈: [행...]} (입력 순서 유지, 없는 이슈는 빈 목록).
    """
    from export_data import read_export
    found = {key: [] for key in args.issues}
    for row in read_export(args.input, args.issues if len(args.issues) > 1 else args.issues[0]):
        key = row['issue_key'].upper()
        if key in found and (not args.fields or row['field_id'] in args.fields):
            found[key].append(row)
    return found


def single_issue_rows(args):
    """Resolve a single issue before creating clients or starting Cloud writes."""
    cached = getattr(args, '_single_issue_rows', None)
    if cached is not None:
        return cached
    from export_data import read_export
    rows = list(read_export(args.input, args.issue))
    if not rows:
        raise ValueError(f'{args.input}에 이슈 {args.issue}가 없습니다. Cloud 요청은 수행하지 않았습니다.')
    if args.fields:
        rows = [row for row in rows if row['field_id'] in args.fields]
        if not rows:
            raise ValueError(f'{args.input}에 이슈 {args.issue}는 있지만 선택한 필드가 없습니다. Cloud 요청은 수행하지 않았습니다.')
    args._single_issue_rows = rows
    return rows


def value_summary(value):
    if isinstance(value, str):
        syntax = 'HTML' if re.search(r'<(?:p|div|span|h[1-6]|table)\b', value, re.I) else 'wiki/텍스트'
        return f'string/{syntax}, {len(value)}자'
    if value is None:
        return 'null (빈 필드)'
    if not isinstance(value, dict):
        return type(value).__name__
    counts, marks = Counter(), Counter()
    def visit(node):
        if not isinstance(node, dict):
            return
        counts[node.get('type', '?')] += 1
        for mark in node.get('marks', []):
            marks[mark.get('type', '?')] += 1
        for child in node.get('content', []):
            visit(child)
    visit(value)
    return (f'{value.get("type", "object")}: 제목 {counts["heading"]}, 문단 {counts["paragraph"]}, '
            f'번호목록 {counts["orderedList"]}, 불릿목록 {counts["bulletList"]}, 이미지 {counts["media"]}, '
            f'표 {counts["table"]}, 텍스트노드 {counts["text"]}, 강조 {marks["strong"]}, 색상 {marks["textColor"]}')


def first_differences(expected, actual, limit=5):
    """Bounded structural diff; complete values remain in the local snapshot."""
    differences = []
    def add(path, kind, left, right):
        differences.append({'path': path, 'kind': kind,
                            'expected': repr(left)[:240], 'actual': repr(right)[:240]})
    def compare(left, right, path):
        if len(differences) >= limit or left == right:
            return
        if type(left) is not type(right):
            add(path, f'type {type(left).__name__} → {type(right).__name__}', left, right)
        elif isinstance(left, dict):
            for key in dict.fromkeys([*left, *right]):
                if len(differences) >= limit:
                    break
                child_path = f'{path}.{key}'
                if key not in left or key not in right:
                    add(child_path, 'key added' if key not in left else 'key missing', left.get(key), right.get(key))
                else:
                    compare(left[key], right[key], child_path)
        elif isinstance(left, list):
            if len(left) != len(right):
                add(path + '.length', 'length', len(left), len(right))
            for index, (lvalue, rvalue) in enumerate(zip(left, right)):
                if len(differences) >= limit:
                    break
                compare(lvalue, rvalue, f'{path}[{index}]')
        else:
            add(path, 'value', left, right)
    compare(expected, actual, '$')
    return differences


def normalize_adf_for_comparison(value):
    """Ignore only empty optional ADF properties observed in Jira readbacks.

    This builds a comparison copy; the transmitted/saved documents stay intact.
    Text, marks, nonempty attrs, table structure and media IDs remain significant.
    """
    if isinstance(value, list):
        return [normalize_adf_for_comparison(child) for child in value]
    if not isinstance(value, dict):
        return value
    if value.get('type') == 'mention':
        # Jira 는 저장할 때 accessLevel/localId 를 붙이고 표시 이름을 바꿀 수 있다 → 누구를 가리키는지만 비교.
        return {'type': 'mention', 'attrs': {'id': (value.get('attrs') or {}).get('id')}}
    result = {}
    for key, child in value.items():
        if isinstance(value.get('type'), str):
            if key == 'attrs' and child == {}:
                continue
            # Jira 는 빈 content 를 저장하지 않는다 (빈 문단/빈 제목: {"type":"heading","attrs":{...}}).
            if key == 'content' and child == [] and value['type'] != 'doc':
                continue
        result[key] = normalize_adf_for_comparison(child)
    if result.get('type') == 'doc' and isinstance(result.get('content'), list) and all(
            _is_empty_paragraph(block) for block in result['content']):
        # 빈 문단만 있는 문서는 Cloud 에 빈 문서({"content": []})로 저장된다.
        result['content'] = []
    return result


def _is_empty_paragraph(node):
    return isinstance(node, dict) and node.get('type') == 'paragraph' and set(node) <= {'type', 'attrs'} \
        and not node.get('attrs')


_CONTENT_LIMIT_MARKERS = (
    'CONTENT_LIMIT_EXCEEDED',
    # 1MB(UTF-8 바이트) 한도: "The Atlassian Document Format (ADF) value is too large.
    # It exceeds the allowed limit of 1048576 bytes in UTF-8."
    'value is too large',
)


def _is_content_limit_error(error: Exception) -> bool:
    """Jira Cloud 가 ADF 크기 때문에 거부했는지 (32,767자 CONTENT_LIMIT_EXCEEDED 또는 1MB 바이트 한도)."""
    jira_errors = getattr(error, 'jira_errors', None)
    blob = str(error) + (json.dumps(jira_errors) if isinstance(jira_errors, dict) else '')
    return any(marker in blob for marker in _CONTENT_LIMIT_MARKERS)


# 축약 목표 길이. Cloud 가 우리 계산(ensure_ascii=False JSON 길이)과 다르게 셀 수 있으므로
# 거부되면 더 작은 목표로 다시 시도한다.
_COMPACTION_TARGETS = (31000, 24000, 16000, 8000)


def _adf_json_len(node) -> int:
    return len(json.dumps(node, ensure_ascii=False, separators=(',', ':')))


def _extract_adf_plain_text(node) -> str:
    if isinstance(node, dict):
        ntype = node.get('type')
        if ntype == 'text':
            return node.get('text', '')
        if ntype == 'hardBreak':
            return ' '
        parts = [_extract_adf_plain_text(child) for child in node.get('content', [])]
        if ntype in ('paragraph', 'heading', 'listItem'):
            return ' '.join(p for p in parts if p).strip()
        return ' / '.join(p for p in parts if p).strip()
    if isinstance(node, list):
        return ' '.join(_extract_adf_plain_text(child) for child in node if child).strip()
    return ''


def _make_adf_cell(cell_type: str, text: str, colspan: int = 1, rowspan: int = 1) -> dict:
    lines = [line.strip() for line in (text or '').split('\n') if line.strip()]
    content_nodes = []
    for idx, line in enumerate(lines):
        if idx > 0:
            content_nodes.append({'type': 'hardBreak'})
        content_nodes.append({'type': 'text', 'text': line})
    para = {'type': 'paragraph', 'content': content_nodes} if content_nodes else {'type': 'paragraph', 'content': []}
    cell = {'type': cell_type, 'content': [para]}
    attrs = {}
    if colspan > 1:
        attrs['colspan'] = colspan
    if rowspan > 1:
        attrs['rowspan'] = rowspan
    if attrs:
        cell['attrs'] = attrs
    return cell


def _strip_adf_visual_styles(node, in_header: bool = False):
    """Strips cell background colors, textColor marks, redundant strong marks in headers, and empty paragraphs."""
    if isinstance(node, list):
        cleaned = []
        prev_empty_para = False
        for child in node:
            c = _strip_adf_visual_styles(child, in_header=in_header)
            is_empty_para = isinstance(c, dict) and c.get('type') == 'paragraph' and not c.get('content')
            if is_empty_para and prev_empty_para:
                continue
            prev_empty_para = is_empty_para
            cleaned.append(c)
        return cleaned
    if not isinstance(node, dict):
        return node
    out = {}
    ntype = node.get('type')
    now_in_header = in_header or (ntype == 'tableHeader')
    for k, v in node.items():
        if k == 'attrs' and isinstance(v, dict) and ntype in ('tableCell', 'tableHeader'):
            new_attrs = {ak: av for ak, av in v.items() if ak != 'background' and not (ak in ('colspan', 'rowspan') and av == 1)}
            if new_attrs:
                out['attrs'] = new_attrs
            continue
        if k == 'marks' and isinstance(v, list):
            new_marks = [
                m for m in v
                if isinstance(m, dict)
                and m.get('type') != 'textColor'
                and not (now_in_header and m.get('type') == 'strong')
            ]
            if new_marks:
                out['marks'] = new_marks
            continue
        if k == 'content' and isinstance(v, list):
            out['content'] = _strip_adf_visual_styles(v, in_header=now_in_header)
            continue
        out[k] = v
    return out


def _detect_header_row_count(rows: list) -> int:
    """Detects 1 or 2 header rows at the top of an ADF table (supports both tableHeader and JEditor tableCell headers)."""
    if not rows:
        return 0
    r0_cells = rows[0].get('content', [])
    if not r0_cells:
        return 0
    r0_has_colspan = any(int((c.get('attrs') or {}).get('colspan', 1) or 1) > 1 for c in r0_cells)
    if r0_has_colspan and len(rows) >= 2:
        return 2
    header_count = 0
    for r_idx, row in enumerate(rows[:2]):
        cells = row.get('content', [])
        is_hdr = any(c.get('type') == 'tableHeader' for c in cells)
        if not is_hdr:
            # Check if cells have gray header background (#ddd/#eee/#f0f0f0) or bold text in all non-empty cells
            non_empty = [c for c in cells if _extract_adf_plain_text(c).strip()]
            if non_empty and all(
                str((c.get('attrs') or {}).get('background', '')).lower() in ('#dddddd', '#eeeeee', '#f2f2f2', '#e0e0e0', '#d9d9d9')
                or '"type":"strong"' in json.dumps(c, ensure_ascii=False, separators=(',', ':'))
                for c in non_empty
            ):
                is_hdr = True
        if is_hdr:
            header_count = r_idx + 1
        else:
            break
    return max(1, header_count) if len(rows) >= 2 else 0


def _clean_adf_cell_rich(cell: dict, cell_type: str, colspan: int = 1, rowspan: int = 1, is_header: bool = False) -> dict:
    """Clean cell styling (background/textColor) while preserving links, inline marks, lists, and mediaSingle images."""
    raw_content = cell.get('content') or []
    cleaned_content = _strip_adf_visual_styles(raw_content, in_header=is_header)
    valid_blocks = [b for b in cleaned_content if isinstance(b, dict) and b.get('type')]
    if not valid_blocks:
        valid_blocks = [{'type': 'paragraph', 'content': []}]
    out = {'type': cell_type, 'content': valid_blocks}
    attrs = {}
    if colspan > 1:
        attrs['colspan'] = colspan
    if rowspan > 1:
        attrs['rowspan'] = rowspan
    if attrs:
        out['attrs'] = attrs
    return out


def _clean_adf_cell(cell, is_header=False):
    attrs = cell.get('attrs', {})
    cs = int(attrs.get('colspan', 1) or 1)
    rs = int(attrs.get('rowspan', 1) or 1)
    return _clean_adf_cell_rich(cell, 'tableHeader' if is_header else 'tableCell', colspan=cs, rowspan=rs, is_header=is_header)


def _clean_adf_table(table_node: dict, max_data_rows: int = None) -> dict:
    """Cleans an ADF table while preserving links/images/marks, valid colspan/rowspan, and exact logical column alignment."""
    rows = table_node.get('content', [])
    if not rows:
        return table_node
    h_count = _detect_header_row_count(rows)
    header_rows = rows[:h_count]
    data_rows = rows[h_count:]
    if max_data_rows is not None and len(data_rows) > max_data_rows:
        data_rows = data_rows[:max_data_rows]

    kept_rows = header_rows + data_rows
    if not kept_rows and rows:
        kept_rows = rows[:1]
        h_count = 0
    total_rows = len(kept_rows)
    if total_rows == 0:
        return table_node

    # Pass 1: simulate 2D grid placement with clamped rowspans to determine logical column width.
    occupied: set[tuple[int, int]] = set()
    placed_rows: list[list[tuple[dict, int, int, bool]]] = []
    num_cols = 0

    for r_idx, row in enumerate(kept_rows):
        is_header = r_idx < h_count
        col = 0
        row_items = []
        for cell in row.get('content', []):
            while (r_idx, col) in occupied:
                col += 1
            attrs = cell.get('attrs') or {}
            cs = max(1, int(attrs.get('colspan', 1) or 1))
            rs = max(1, int(attrs.get('rowspan', 1) or 1))
            # Clamp rowspan so it never overflows past the end of kept rows
            # (and header rowspans do not spill into truncated/separate data rows).
            max_rs = (h_count - r_idx) if (is_header and h_count > 0) else (total_rows - r_idx)
            rs = max(1, min(rs, max_rs))
            for dr in range(rs):
                for dc in range(cs):
                    occupied.add((r_idx + dr, col + dc))
            row_items.append((cell, cs, rs, is_header))
            col += cs
        while (r_idx, col) in occupied:
            col += 1
        num_cols = max(num_cols, col)
        placed_rows.append(row_items)

    # Pass 2: build clean ADF rows preserving cell links/marks/images and pad unoccupied columns to match num_cols.
    clean_rows = []
    for r_idx, row_items in enumerate(placed_rows):
        is_header = r_idx < h_count
        cell_type = 'tableHeader' if is_header else 'tableCell'
        clean_cells = []
        for cell, cs, rs, _ in row_items:
            clean_cells.append(_clean_adf_cell_rich(cell, cell_type, colspan=cs, rowspan=rs, is_header=is_header))
        for c_idx in range(num_cols):
            if (r_idx, c_idx) not in occupied:
                clean_cells.append(_make_adf_cell(cell_type, '', colspan=1, rowspan=1))
                occupied.add((r_idx, c_idx))
        clean_rows.append({'type': 'tableRow', 'content': clean_cells})

    return {'type': 'table', 'attrs': {'isNumberColumnEnabled': False, 'layout': 'default'}, 'content': clean_rows}


def _clean_adf_document(document: dict, large_table_caps: dict = None, info_panel_text: str = None) -> dict:
    """Cleans an ADF document for 32,767-char budget fitting while preserving links, images (mediaSingle), lists, and aligned tables."""
    blocks = []
    for idx, b in enumerate(document.get('content', [])):
        btype = b.get('type')
        if btype == 'paragraph':
            content = b.get('content') or []
            if content:
                blocks.append({'type': 'paragraph', 'content': content})
        elif btype == 'table':
            cap = large_table_caps.get(idx) if large_table_caps else None
            blocks.append(_clean_adf_table(b, max_data_rows=cap))
        else:
            # Preserve mediaSingle (images), bulletList, orderedList, blockquote, heading, rule, codeBlock, panel, etc.
            blocks.append(b)
    if info_panel_text:
        blocks.append({
            'type': 'paragraph',
            'content': [{'type': 'text', 'text': info_panel_text, 'marks': [{'type': 'strong'}]}],
        })
    return {'type': 'doc', 'version': 1, 'content': blocks}


def _collect_dc_base_urls(source=None) -> list[str]:
    """Collects Jira DC base URLs from source client configs and environment variables."""
    urls: list[str] = []
    if source is not None:
        configs = getattr(source, 'configs', None)
        if isinstance(configs, dict):
            for cfg in configs.values():
                if isinstance(cfg, dict) and cfg.get('url'):
                    urls.append(str(cfg['url']).strip().rstrip('/'))
        elif isinstance(configs, (list, tuple)):
            for cfg in configs:
                if isinstance(cfg, dict) and cfg.get('url'):
                    urls.append(str(cfg['url']).strip().rstrip('/'))
    for key in ('JIRA_DC_OPS_URL', 'JIRA_DC_STG_URL', 'JIRA_DC_URL'):
        val = os.getenv(key, '').strip().strip('"').strip("'").rstrip('/')
        if val:
            urls.append(val)
    seen = set()
    unique = []
    for u in sorted(urls, key=len, reverse=True):
        low = u.lower()
        if low and low not in seen:
            seen.add(low)
            unique.append(u)
    return unique


def _replace_dc_urls_in_text(text: str, dc_base_urls: list[str], cloud_base_url: str) -> str:
    """Replaces Jira DC base URLs with the target Jira Cloud base URL while preserving paths and issue keys."""
    if not text or not dc_base_urls or not cloud_base_url:
        return text
    cloud_base = cloud_base_url.strip().rstrip('/')
    if not cloud_base:
        return text
    out = text
    for dc_url in dc_base_urls:
        parsed = urlsplit(dc_url)
        if not parsed.netloc:
            continue
        host_and_path = parsed.netloc + parsed.path.rstrip('/')
        pattern = re.compile(
            r'https?://' + re.escape(host_and_path) + r'(?![A-Za-z0-9.-])',
            re.IGNORECASE,
        )
        out = pattern.sub(cloud_base, out)
    return out


def _rewrite_adf_dc_urls(node, dc_base_urls: list[str], cloud_base_url: str):
    """Recursively replaces Jira DC base URLs in ADF text nodes, link marks, and card attrs."""
    if not dc_base_urls or not cloud_base_url:
        return node
    if isinstance(node, list):
        return [_rewrite_adf_dc_urls(item, dc_base_urls, cloud_base_url) for item in node]
    if not isinstance(node, dict):
        return node
    out = {}
    ntype = node.get('type')
    for k, v in node.items():
        if k == 'text' and isinstance(v, str):
            out[k] = _replace_dc_urls_in_text(v, dc_base_urls, cloud_base_url)
        elif k == 'marks' and isinstance(v, list):
            new_marks = []
            for mark in v:
                if isinstance(mark, dict) and mark.get('type') == 'link' and isinstance(mark.get('attrs'), dict):
                    attrs = dict(mark['attrs'])
                    if isinstance(attrs.get('href'), str):
                        attrs['href'] = _replace_dc_urls_in_text(attrs['href'], dc_base_urls, cloud_base_url)
                    new_marks.append({**mark, 'attrs': attrs})
                else:
                    new_marks.append(mark)
            out[k] = new_marks
        elif k == 'attrs' and isinstance(v, dict) and ntype in ('inlineCard', 'blockCard') and isinstance(v.get('url'), str):
            attrs = dict(v)
            attrs['url'] = _replace_dc_urls_in_text(attrs['url'], dc_base_urls, cloud_base_url)
            out[k] = attrs
        elif k == 'content' and isinstance(v, list):
            out[k] = _rewrite_adf_dc_urls(v, dc_base_urls, cloud_base_url)
        else:
            out[k] = v
    return out


# 원본 HTML 첨부에 이미지를 base64 로 넣을 때 이미지 하나의 최대 크기. 이보다 크면 넣지 않고 원래 링크를 둔다.
# (전체를 메모리로 받아 base64·HTML 문자열로 몇 배 복사하므로, 큰 파일 몇 개가 겹치면 PC 메모리가 바닥난다)
_INLINE_IMAGE_LIMIT = 15 * 1024 * 1024


def _iter_body(response, chunk_size=64 * 1024):
    iterator = getattr(response, 'iter_content', None)
    chunks = iterator(chunk_size) if callable(iterator) else None
    if chunks is not None and hasattr(chunks, '__iter__'):
        for chunk in chunks:
            if chunk:
                yield chunk
    else:
        raw = getattr(response, 'content', b'') or b''
        if raw:
            yield raw


def _read_limited(response, limit):
    """응답 본문을 limit 바이트까지만 읽는다. 더 크면 None (메모리 보호)."""
    try:
        declared = int((getattr(response, 'headers', None) or {}).get('Content-Length') or 0)
    except (TypeError, ValueError):
        declared = 0
    if declared > limit:
        return None
    parts, total = [], 0
    for chunk in _iter_body(response):
        total += len(chunk)
        if total > limit:
            return None
        parts.append(chunk)
    return b''.join(parts)


def _inline_html_images(content_str: str, client, manager=None) -> str:
    """Embeds <img src="..."> targets as inline base64 data URIs so attached HTML renders images without 404."""
    if not content_str or '<img' not in content_str.lower():
        return content_str

    img_src_re = re.compile(
        r'(<img\b[^>]*?\bsrc\s*=\s*)(["\'])([^"\']+)\2',
        re.IGNORECASE | re.DOTALL,
    )
    data_uri_cache: dict[str, str] = {}

    def _fetch_image_bytes(src_url: str) -> tuple[bytes, str] | None:
        filename = None
        if manager is not None:
            try:
                filename = manager._filename(src_url)
            except Exception:
                filename = None
        if not filename:
            parsed = urlsplit(src_url)
            q_match = re.search(r'(?:^|&)(?:fileName|filename|name)=([^&]+)', parsed.query)
            if q_match:
                from urllib.parse import unquote
                filename = unquote(q_match.group(1))
            else:
                from urllib.parse import unquote
                filename = unquote(parsed.path.rsplit('/', 1)[-1])

        # 1) Try Cloud attachment first (already migrated to target issue)
        if manager is not None and filename:
            att = manager.cache.get(src_url)
            if att is None:
                att = next((item for item in getattr(manager, 'existing', []) if item.get('filename') == filename), None)
            if att and att.get('id'):
                try:
                    resp = client.request('GET', f'/rest/api/3/attachment/content/{quote(str(att["id"]), safe="")}', stream=True)
                    try:
                        raw = _read_limited(resp, _INLINE_IMAGE_LIMIT)
                        ctype = (resp.headers.get('Content-Type') or '').split(';')[0].strip().lower()
                    finally:
                        resp.close()
                    if raw and not raw[:128].lstrip().lower().startswith((b'<!doctype html', b'<html')):
                        mime = ctype if ctype.startswith('image/') else (mimetypes.guess_type(filename)[0] or 'image/png')
                        return raw, mime
                except JiraAccessError:
                    raise
                except Exception:
                    pass

        # 2) Fallback to DC source client
        if manager is not None and getattr(manager, 'source', None) is not None:
            try:
                resp = manager.source.get(src_url, binary=True)
                try:
                    raw = _read_limited(resp, _INLINE_IMAGE_LIMIT)
                    ctype = (resp.headers.get('Content-Type') or '').split(';')[0].strip().lower()
                finally:
                    resp.close()
                if raw and raw[:128].lstrip().lower().startswith((b'<!doctype html', b'<html', b'<form')):
                    raise JiraAccessError('[DC] 이미지 대신 HTML 로그인 페이지를 받았습니다.')
                if raw:
                    mime = ctype if ctype.startswith('image/') else (mimetypes.guess_type(filename or src_url)[0] or 'image/png')
                    return raw, mime
            except JiraAccessError:
                raise
            except Exception:
                pass
        return None

    def _replace(match: re.Match) -> str:
        prefix, quote_ch, raw_src = match.group(1), match.group(2), match.group(3)
        src_url = html.unescape(raw_src).strip()
        if not src_url or src_url.lower().startswith('data:'):
            return match.group(0)
        if src_url not in data_uri_cache:
            fetched = _fetch_image_bytes(src_url)
            if fetched is not None:
                raw_bytes, mime = fetched
                b64 = base64.b64encode(raw_bytes).decode('ascii')
                data_uri_cache[src_url] = f'data:{mime};base64,{b64}'
            else:
                data_uri_cache[src_url] = ''
        data_uri = data_uri_cache[src_url]
        if not data_uri:
            return match.group(0)
        return f'{prefix}{quote_ch}{data_uri}{quote_ch}'

    return img_src_re.sub(_replace, content_str)


def _upload_issue_attachment(client, issue_key: str, filename: str, content_str: str, manager=None,
                             *, inline_images: bool = True, dc_source=None) -> bool:
    """Uploads the full raw HTML specification as an attachment when a Jira Cloud field exceeds 32,767 characters.

    Reuses an existing attachment on re-run when filename and SHA-256 already match to prevent duplicates.
    """
    try:
        inlined_content = _inline_html_images(content_str, client, manager=manager) if inline_images else content_str
        dc_urls = _collect_dc_base_urls(dc_source if dc_source is not None else getattr(manager, 'source', None))
        if dc_urls and getattr(client, 'base_url', None):
            inlined_content = _replace_dc_urls_in_text(inlined_content, dc_urls, client.base_url)
        html_wrapper = (
            '<!DOCTYPE html><html><head><meta charset="utf-8">'
            f'<title>{html.escape(issue_key)} 사양 전체 원본</title>'
            '<style>body{font-family:sans-serif;padding:20px;line-height:1.6;}table{border-collapse:collapse;width:100%;font-size:12px;margin:12px 0;}th,td{border:1px solid #ccc;padding:6px 8px;text-align:left;}th{background:#f4f5f7;font-weight:bold;}img{max-width:100%;height:auto;}</style>'
            f'</head><body><h2>{html.escape(issue_key)} 사양 전체 원본</h2>{inlined_content}</body></html>'
        )
        content_bytes = html_wrapper.encode('utf-8')
        sha256_hex = hashlib.sha256(content_bytes).hexdigest()

        existing_list = getattr(manager, 'existing', None)
        if isinstance(existing_list, list):
            for cand in existing_list:
                if cand.get('filename') != filename or not cand.get('id'):
                    continue
                if cand.get('size') is not None and int(cand['size']) != len(content_bytes):
                    continue
                cand_hash = cand.get('_sha256')
                if not cand_hash:
                    try:
                        c_resp = client.request('GET', f'/rest/api/3/attachment/content/{quote(str(cand["id"]), safe="")}', stream=True)
                        digest, received = hashlib.sha256(), 0
                        try:
                            for chunk in _iter_body(c_resp):
                                digest.update(chunk)
                                received += len(chunk)
                        finally:
                            c_resp.close()
                        if received:
                            cand_hash = digest.hexdigest()
                            cand['_sha256'] = cand_hash
                    except JiraAccessError:
                        raise
                    except Exception:
                        cand_hash = None
                if cand_hash == sha256_hex:
                    print(f'[ATTACH-REUSE] {issue_key} | 동일 원본 HTML 첨부파일 재사용: {filename} (id={cand["id"]})', flush=True)
                    if hasattr(manager, 'actions') and isinstance(manager.actions, list):
                        manager.actions.append({
                            'action': 'reused_original_html',
                            'filename': filename,
                            'id': str(cand['id']),
                            'bytes': len(content_bytes),
                            'sha256': sha256_hex,
                        })
                    return True

        files = {'file': (filename, content_bytes, 'text/html; charset=utf-8')}
        resp = client.request(
            'POST',
            f'/rest/api/3/issue/{quote(issue_key, safe="")}/attachments',
            headers={'X-Atlassian-Token': 'no-check'},
            files=files,
        )
        try:
            uploaded = resp.json()
        finally:
            resp.close()
        if isinstance(uploaded, list) and uploaded and uploaded[0].get('id'):
            att_meta = dict(uploaded[0])
            att_meta['_sha256'] = sha256_hex
            att_meta.setdefault('size', len(content_bytes))
            att_meta.setdefault('filename', filename)
            if isinstance(existing_list, list):
                existing_list.append(att_meta)
            if manager is not None and hasattr(manager, 'actions') and isinstance(manager.actions, list):
                manager.actions.append({
                    'action': 'uploaded_original_html',
                    'filename': filename,
                    'id': str(att_meta['id']),
                    'bytes': len(content_bytes),
                    'sha256': sha256_hex,
                })
            print(f'[ATTACH] {issue_key} | 대형 사양 전체 원본 첨부파일 등록 완료: {filename} (id={att_meta["id"]})', flush=True)
            return True
        print(f'[ATTACH-WARN] {issue_key} | 첨부파일 등록 응답 형식 이상: {str(uploaded)[:200]}', flush=True)
        return False
    except JiraAccessError:
        raise
    except Exception as e:
        print(f'[ATTACH-WARN] {issue_key} | 첨부파일 자동 등록 예외 발생 ({e})', flush=True)
        return False


def _build_budget_fitted_document(document: dict, attach_filename: str, target_json_len: int = 31000) -> tuple[dict, int, dict]:
    """Fits ADF into Jira Cloud's 32,767 character limit without exceeding target_json_len or breaking table alignment."""
    total_data_rows = 0
    table_meta = {}
    for idx, b in enumerate(document.get('content', [])):
        if b.get('type') == 'table':
            rows = b.get('content', [])
            h_cnt = _detect_header_row_count(rows)
            d_cnt = max(0, len(rows) - h_cnt)
            total_data_rows += d_cnt
            if d_cnt > 0:
                min_cap = 0 if h_cnt >= 1 else 1
                table_meta[idx] = (d_cnt, min_cap)

    info_txt = f'32,767자 입력 제한으로 원본 내용은 {attach_filename} 로 파일 첨부했습니다.'

    caps = {idx: d_cnt for idx, (d_cnt, _) in table_meta.items()}
    fitted = _clean_adf_document(document, large_table_caps=caps, info_panel_text=info_txt)
    cur_len = _adf_json_len(fitted)

    while cur_len > target_json_len and any(caps[k] > table_meta[k][1] for k in caps):
        reducible = [k for k in caps if caps[k] > table_meta[k][1]]
        max_idx = max(reducible, key=lambda k: caps[k] - table_meta[k][1])
        min_cap = table_meta[max_idx][1]
        avail = caps[max_idx] - min_cap
        # Estimate proportional row reduction from current overshoot so large tables converge in a few steps
        excess_ratio = (cur_len - target_json_len) / max(1, cur_len)
        est_step = int(avail * excess_ratio * 0.85)
        step = max(1, min(avail, est_step if est_step >= 1 else (avail // 4 if cur_len > target_json_len * 1.15 else 1)))
        caps[max_idx] = max(min_cap, caps[max_idx] - step)
        fitted = _clean_adf_document(document, large_table_caps=caps, info_panel_text=info_txt)
        cur_len = _adf_json_len(fitted)

    # Fallback Stage B: if non-table blocks or wide headers still exceed target_json_len, trim trailing blocks before notice.
    omitted_blocks = 0
    if cur_len > target_json_len:
        blocks = list(fitted.get('content', []))
        notice_block = blocks[-1] if blocks else {
            'type': 'paragraph',
            'content': [{'type': 'text', 'text': info_txt, 'marks': [{'type': 'strong'}]}],
        }
        body_blocks = blocks[:-1] if len(blocks) >= 2 else []
        while cur_len > target_json_len and len(body_blocks) > 1:
            body_blocks.pop()
            omitted_blocks += 1
            fitted = {'type': 'doc', 'version': 1, 'content': [*body_blocks, notice_block]}
            cur_len = _adf_json_len(fitted)

        # Fallback Stage C: single giant block (e.g. massive paragraph/list/single-row table) still exceeds target_json_len.
        if cur_len > target_json_len:
            plain_excerpt = _extract_adf_plain_text(body_blocks[0] if body_blocks else document)
            overhead = _adf_json_len({'type': 'doc', 'version': 1, 'content': [
                {'type': 'paragraph', 'content': [{'type': 'text', 'text': '…'}]},
                notice_block,
            ]}) + 256
            max_chars = max(200, target_json_len - overhead)
            snippet = (plain_excerpt[:max_chars].rstrip() + ' …') if len(plain_excerpt) > max_chars else (plain_excerpt or attach_filename)
            if body_blocks:
                omitted_blocks += 1
            fitted = {
                'type': 'doc',
                'version': 1,
                'content': [
                    {'type': 'paragraph', 'content': [{'type': 'text', 'text': snippet}]},
                    notice_block,
                ],
            }
            cur_len = _adf_json_len(fitted)
            while cur_len > target_json_len and len(snippet) > 32:
                snippet = snippet[: max(16, int(len(snippet) * 0.8))].rstrip() + ' …'
                fitted['content'][0]['content'][0]['text'] = snippet
                cur_len = _adf_json_len(fitted)

    kept_data_rows = sum(caps.values())
    stats = {
        'total_table_data_rows': total_data_rows,
        'kept_table_data_rows': kept_data_rows,
        'omitted_table_data_rows': max(0, total_data_rows - kept_data_rows),
        'omitted_blocks': omitted_blocks,
        'table_row_caps': {str(k): v for k, v in caps.items()},
    }
    return fitted, cur_len, stats


def verify_field_update(client, issue_key, field_id, expected, label=None, debug=False, initial_observed=None):
    """Read the saved field back; a successful PUT alone is not verification.

    initial_observed: fields returned by PUT ?returnIssue=true. When it holds the
    field, attempt 1 uses it instead of a GET; mismatches still re-read via GET.
    """
    observed = {}
    history = []
    normalized_expected = None
    for attempt in range(1, 4):
        if attempt == 1 and isinstance(initial_observed, dict) and field_id in initial_observed:
            observed = initial_observed
        else:
            observed = _read_issue_fields(client, issue_key, [field_id], field_id)
        actual = observed.get(field_id)
        exact_matched = field_id in observed and actual == expected
        matched = exact_matched
        differences, raw_differences = [], []
        if not exact_matched:
            raw_differences = first_differences(expected, actual)
        if field_id not in observed:
            differences = [{'path': '$', 'kind': 'field missing from GET', 'expected': field_id, 'actual': '(missing)'}]
        elif not exact_matched:
            if normalized_expected is None:
                normalized_expected = normalize_adf_for_comparison(expected)
            normalized_actual = normalize_adf_for_comparison(actual)
            matched = normalized_actual == normalized_expected
            if not matched:
                differences = first_differences(normalized_expected, normalized_actual)
        summary = value_summary(actual)
        history.append({'attempt': attempt, 'summary': summary, 'matched': matched,
                        'exact_matched': exact_matched, 'differences': differences,
                        'raw_differences': raw_differences})
        source_label = 'PUT 응답' if observed is initial_observed else 'GET'
        if matched:
            _detail(f'[VERIFY {attempt}/3] {issue_key} | {label or field_id} | {source_label} | Cloud: {summary}')
        else:
            print(f'[VERIFY {attempt}/3] {issue_key} | {label or field_id} | {source_label} | Cloud: {summary}', flush=True)
        if matched:
            if not exact_matched:
                _detail(f'[NORMALIZED] {label or field_id} | 내용·서식 일치 (Jira의 빈 속성/빈 문단 표현 보정)')
                if debug:
                    for difference in raw_differences:
                        print(f'  [JIRA DEFAULT] {difference["path"]} | {difference["kind"]}', flush=True)
            return {'matched': True, 'exact_matched': exact_matched, 'attempts': attempt,
                    'fields': observed, 'history': history}
        for difference in differences:
            print(f'  [DIFF] {difference["path"]} | {difference["kind"]}', flush=True)
            if debug:
                print(f'    전송: {difference["expected"]}\n    조회: {difference["actual"]}', flush=True)
        if attempt < 3:
            time.sleep(0.5 * attempt)
    return {'matched': False, 'exact_matched': False, 'attempts': 3, 'fields': observed, 'history': history}


def _classify_error_type(error: Exception) -> str:
    explicit = getattr(error, 'error_type', None)
    if explicit:
        return explicit
    jira_errors = getattr(error, 'jira_errors', None)
    blob = json.dumps(jira_errors, ensure_ascii=False) if isinstance(jira_errors, dict) else str(error)
    if 'CONTENT_LIMIT_EXCEEDED' in blob:
        return 'CONTENT_LIMIT_EXCEEDED'
    if 'INVALID_INPUT' in blob:
        return 'INVALID_INPUT'
    status = getattr(error, 'status_code', None)
    if status is not None:
        return f'HTTP_{status}'
    return type(error).__name__


class _DeferredWrite:
    """A converted, validated field waiting for the issue-level PUT."""
    __slots__ = ('issue', 'field', 'document', 'complete')

    def __init__(self, issue, field, document, complete):
        self.issue, self.field, self.document, self.complete = issue, field, document, complete


def _issue_attachment_manager(managers, registry_lock, active, client, source, target_key, source_key,
                              existing_attachments, real_run):
    """Per-issue AttachmentMigrator shared by the issue's field and comment rows."""
    from migration_attachments import AttachmentMigrator
    manager = managers.get(target_key)
    if manager is not None:
        return manager
    manager = AttachmentMigrator(client, source, target_key, existing_attachments or [],
                                 dry_run=not real_run, source_issue_key=source_key)
    if registry_lock is not None:
        with registry_lock:
            while len(managers) >= 256:
                evicted = False
                for old_key in list(managers.keys()):
                    if not active or not any(a.startswith(f'{old_key}:') for a in active):
                        managers.pop(old_key, None)
                        evicted = True
                        break
                if not evicted:
                    break
            managers[target_key] = manager
    else:
        while len(managers) >= 256:
            managers.pop(next(iter(managers)), None)
        managers[target_key] = manager
    return manager


def process_export_row(row, args, client, source, directory, field_map, managers, registry_lock=None, active=None,
                       prefetched=None, defer_write=False, refresh=None):
    """Rows for one target issue run serially and share the attachment cache.

    prefetched: the issue's current Cloud fields already read for the whole issue
    (process_issue_group), so this row does not GET again.
    defer_write: in real-run, return a _DeferredWrite after conversion instead of
    PUTting, so the caller can save several fields of one issue in a single PUT.
    refresh: callable returning the issue's fields from a direct GET. Used when
    `prefetched` came from the (possibly lagging) search index: a field that
    looks unchanged is re-checked before its PUT is skipped.
    """
    from migration_content import source_to_adf
    from migration_attachments import AttachmentMigrator
    source_key, source_field = row['issue_key'].upper(), row['field_id']
    target_key = args.target_issue or source_key
    offset = row.get('offset')
    if source_field == 'comment':
        return process_comment_rows([row], args, client, source, directory, managers, registry_lock, active)[0]
    if not FIELD_ID.fullmatch(source_field):
        raise ValueError(f'Unsupported ADF field ID in export: {source_field}')
    content = row.get('content') or ''
    if getattr(args, 'html_only', False):
        from export_data import has_html_elements
        if not has_html_elements(content):
            source_name = row.get('field_name') or source_field
            target_field = field_map.get(source_field, source_field)
            return {'issue': target_key, 'source_issue': source_key, 'field': target_field,
                    'source_field': source_field, 'field_name': source_name,
                    'status': 'SKIPPED',
                    'reason': 'HTML 요소 없음 (JEditor/HTML 마크업 미포함, ADF 변환 제외)',
                    'tables': 0, 'changed': False}
    if source_field.startswith('customfield_') and source_field not in field_map and not args.allow_same_field_ids:
        raise ValueError(f'Missing Cloud field mapping for {source_field}; supply --field-map '
                         'or explicitly choose --allow-same-field-ids')
    target_field = field_map.get(source_field, source_field)
    debug = getattr(args, 'debug', False)
    source_name = row.get('field_name') or source_field
    created_from = getattr(args, 'created_from', None)
    created_until = getattr(args, 'created_until', None)
    has_date_filter = bool(created_from or created_until)
    if has_date_filter and row.get('created'):
        ok_date, cdate = _matches_created_filter(row.get('created'), created_from, created_until)
        if not ok_date:
            return {'issue': target_key, 'source_issue': source_key, 'field': target_field,
                    'source_field': source_field, 'field_name': source_name,
                    'status': 'SKIPPED',
                    'reason': f'생성일 조건 제외 (created={cdate or "미확인"}, 조건={_format_created_filter(created_from, created_until)})',
                    'tables': 0, 'changed': False}

    cloud_input = row.get('content_source') == 'jira_cloud'
    preview = directory / f'{source_key}_{target_field}_{"cloud" if cloud_input else offset}.json'
    current_stage = 'FIELD_READ'
    cloud_name = None
    schema: dict = {}

    def _attach_failure_record(err: Exception, *, write_accepted: bool = False, verified: bool = False):
        stage = getattr(err, 'failure_stage', None) or current_stage
        err_type = _classify_error_type(err)
        http_status = getattr(err, 'status_code', None)
        jira_errors = getattr(err, 'jira_errors', None)
        preview_str = str(preview) if preview.is_file() else None
        err._failure_record = {
            'issue': target_key,
            'source_issue': source_key,
            'source_field': source_field,
            'field': target_field,
            'field_name': cloud_name or source_name,
            'status': 'FAILED',
            'failure_stage': stage,
            'error_type': err_type,
            'http_status': http_status,
            'jira_errors': jira_errors,
            'offset': offset,
            'preview': preview_str,
            'write_accepted': write_accepted,
            'verified': verified,
            'reason': str(err)[:400],
        }

    _detail(f'[READ] {client.base_url}/browse/{target_key} | 원본 필드: {source_name} ({source_field})')
    read_list = [target_field, 'attachment', 'created'] if has_date_filter else [target_field, 'attachment']
    try:
        current = prefetched if prefetched is not None else _read_issue_fields(client, target_key, read_list, target_field)
    except Exception as read_err:
        _attach_failure_record(read_err)
        raise

    if has_date_filter:
        ok_date, cdate = _matches_created_filter(current.get('created'), created_from, created_until)
        if not ok_date:
            print(f'[SKIP-DATE] {target_key} | created={cdate or "미확인"} (조건: {_format_created_filter(created_from, created_until)})', flush=True)
            return {'issue': target_key, 'source_issue': source_key, 'field': target_field,
                    'source_field': source_field, 'field_name': source_name,
                    'status': 'SKIPPED',
                    'reason': f'생성일 조건 제외 (created={cdate or "미확인"}, 조건={_format_created_filter(created_from, created_until)})',
                    'tables': 0, 'changed': False}

    current_stage = 'FIELD_VALIDATION'
    names, schemas = getattr(client, 'field_names', {}), getattr(client, 'field_schemas', {})
    cloud_name = names.get(target_field) if isinstance(names, dict) else None
    label = f'{cloud_name or source_name} ({target_field}{"; Cloud 이름 미확인" if not cloud_name else ""})'
    schemas_is_dict = isinstance(schemas, dict)
    schema = schemas.get(target_field, {}) if schemas_is_dict else {}
    if not _QUIET:
        _detail(f'[CONVERT] {target_key} | {label}')
        _detail(f'[FIELD] Cloud 타입: {schema.get("type", "미확인")} | 종류: {schema.get("custom") or schema.get("system") or "미확인"}')
        _detail(f'[INPUT] 변환 원문={"Cloud" if cloud_input else "data.html"} | {row["source_file"]} | offset={offset} | {value_summary(content)}')
        _detail(f'[BEFORE] 현재 Cloud 값: {value_summary(current.get(target_field))}')
    if debug:
        print(f'[SOURCE] {repr(content[:240])}', flush=True)
    try:
        if target_field not in current:
            raise ValueError(f'Cloud field {target_field} is missing; configure its explicit ID mapping if source/Cloud IDs differ')
        validate_cloud_adf_field(
            target_field,
            schema,
            schemas_available=schemas_is_dict and bool(schemas),
        )
    except Exception as val_err:
        _attach_failure_record(val_err)
        raise

    manager = _issue_attachment_manager(managers, registry_lock, active, client, source, target_key,
                                        source_key, current.get('attachment'), args.real_run)
    action_start = len(manager.actions)
    snapshot = {'issue': target_key, 'source_issue': source_key, 'source_field': source_field,
                'field': target_field, 'source_file': row['source_file'], 'offset': offset,
                'cloud_url': client.base_url, 'issue_url': client.base_url + '/browse/' + quote(target_key, safe=''),
                'field_name': cloud_name, 'source_field_name': source_name, 'field_schema': schema,
                'content_source': 'jira_cloud' if cloud_input else 'data.html', 'write_accepted': False,
                'source_content': content, 'original_fields': {target_field: current[target_field]},
                'fields': {}, 'attachments': [], 'warnings': [], 'status': 'READY', 'dry_run': not args.real_run}
    # Preview JSON is written once (final state or failure) instead of 3x per row.
    document = None
    def _handle_failure(error):
        snapshot['status'] = 'FAILED'
        snapshot['attachments'] = manager.actions[action_start:]
        failure_stage = getattr(error, 'failure_stage', None) or current_stage
        error_type = _classify_error_type(error)
        http_status = getattr(error, 'status_code', None)
        jira_errors = getattr(error, 'jira_errors', None)
        adf_serialized = json.dumps(document, ensure_ascii=False, separators=(',', ':')) if isinstance(document, dict) else None
        snapshot['diagnostics'] = {
            'issue': target_key,
            'source_issue': source_key,
            'source_field': source_field,
            'field': target_field,
            'field_schema': schema,
            'source_html_length': len(content),
            'adf_json_chars': len(adf_serialized) if adf_serialized is not None else None,
            'adf_utf8_bytes': len(adf_serialized.encode('utf-8')) if adf_serialized is not None else None,
            'submitted_payload': snapshot.get('fields'),
            'adf_node_counts': count_adf_nodes(document) if isinstance(document, dict) else None,
            'adf_validation': snapshot.get('adf_validation'),
            'preservation': snapshot.get('preservation'),
            'attachments': snapshot['attachments'],
            'http_status': http_status,
            'jira_errors': jira_errors,
            'failure_stage': failure_stage,
            'error_type': error_type,
            'details': getattr(error, 'details', None),
            'preview': str(preview),
        }
        snapshot['error'] = {
            'type': type(error).__name__,
            'error_type': error_type,
            'failure_stage': failure_stage,
            'message': str(error),
            'traceback': traceback.format_exc(),
            'http_status': http_status,
            'jira_errors': jira_errors,
            'details': getattr(error, 'details', None),
        }
        save_json(preview, snapshot, compact=True)
        _attach_failure_record(error, write_accepted=snapshot.get('write_accepted', False))

    try:
        current_stage = 'SOURCE_CONVERSION'
        is_mocked_converter = getattr(source_to_adf, '__module__', '') != 'migration_content'

        class _TrackedResolver:
            def __call__(self, *a, **kw):
                nonlocal current_stage
                prev = current_stage
                current_stage = 'ATTACHMENT_MIGRATION'
                try:
                    return manager(*a, **kw)
                except JiraAccessError as error:
                    error.failure_stage = current_stage
                    raise
                finally:
                    current_stage = prev

        convert_started, net_before = time.monotonic(), PERF.thread_network_seconds()
        try:
            document = cpu_offload.convert_source(source_to_adf, content, _TrackedResolver(), snapshot['warnings'])
        finally:
            PERF.add('변환 CPU', max(0.0, time.monotonic() - convert_started
                                    - (PERF.thread_network_seconds() - net_before)))
        dc_urls = [] if cloud_input else _cached_dc_base_urls(source)
        if dc_urls and getattr(client, 'base_url', None):
            document = _rewrite_adf_dc_urls(document, dc_urls, client.base_url)
        _insert_cloud_mentions(document, current.get(target_field), snapshot, target_key)
        snapshot['fields'] = {target_field: document}
        snapshot['attachments'] = manager.actions[action_start:]

        current_stage = 'ADF_VALIDATION'
        # Cloud 에 이미 같은 값이 있으면(대부분의 재실행) 저장하지 않으므로 느린 JSON Schema 검사는 생략하고
        # 구조 검사만 한다. 나중에 '변경 있음'으로 바뀌면(검색 색인 지연) 저장 전에 스키마까지 다시 검사한다.
        cloud_same = (target_field in current and
                      normalize_adf_for_comparison(current[target_field]) == normalize_adf_for_comparison(document))
        same_as_cloud = cloud_same and not getattr(args, 'force_write', False)

        def _validate_document(schema):
            return _timed('ADF 검증', cpu_offload.validate, validate_adf_document,
                document,
                issue_key=target_key,
                field_id=target_field,
                require_media_uuid=bool(args.real_run) and not is_mocked_converter,
                **({} if schema else {'schema': False}),
            )
        snapshot['adf_validation'] = _validate_document(schema=not same_as_cloud)

        current_stage = 'CONTENT_PRESERVATION'
        snapshot['preservation'] = _timed('보존 검사', cpu_offload.preserve,
            check_content_preservation,
            content,
            document,
            snapshot['attachments'],
            dry_run=not args.real_run,
            warnings=snapshot['warnings'],
            compacted=False,
            custom_resolver_used=is_mocked_converter,
        )

        snapshot['changed'] = (not cloud_same) if target_field in current else (
            normalize_adf_for_comparison(current[target_field]) != normalize_adf_for_comparison(document))
        if not snapshot['changed'] and refresh is not None and args.real_run:
            # Search results may lag behind recent writes; never skip a PUT on them alone.
            try:
                fresh = refresh()
            except JiraAccessError:
                raise
            except Exception:
                fresh = None
            if isinstance(fresh, dict) and target_field in fresh:
                snapshot['original_fields'] = {target_field: fresh[target_field]}
                snapshot['changed'] = normalize_adf_for_comparison(fresh[target_field]) != normalize_adf_for_comparison(document)
            else:
                snapshot['changed'] = True   # cannot confirm: write (harmless) rather than skip
        if snapshot['changed'] and same_as_cloud:
            current_stage = 'ADF_VALIDATION'
            snapshot['adf_validation'] = _validate_document(schema=True)
        if not _QUIET:
            _detail(f'[ADF] {label} | {value_summary(document)} | 기존 값과 다름={snapshot["changed"]}')
        for warning in snapshot['warnings']:
            print(f'[WARNING] {label} | {warning}', flush=True)
        _detail(f'[SNAPSHOT] {preview}')
    except Exception as error:
        _handle_failure(error)
        raise

    def _complete(presaved=None):
        nonlocal current_stage, document
        try:
            compacted_applied = False
            # Same ADF already in Cloud (normalized compare, the same rule the readback
            # verification uses): PUT + readback would only re-confirm it.
            skip_write = bool(args.real_run) and not snapshot['changed'] and not getattr(args, 'force_write', False)
            use_return_issue = _is_cloud_client(client) and not getattr(args, 'verify_get', False)
            put_observed = {}

            def put(fields):
                if use_return_issue:
                    status, observed = client.write_fields_returning(target_key, fields)
                    put_observed['fields'] = observed
                    return status
                return client.write_fields(target_key, fields)

            if skip_write:
                snapshot['write_skipped'] = True
                snapshot['verification'] = {'matched': True, 'exact_matched': None, 'attempts': 0,
                                            'skipped': 'unchanged', 'history': []}
                has_fallback_warn = bool((snapshot.get('preservation') or {}).get('fallback_count', 0) > 0)
                snapshot['status'] = 'SUCCEEDED_WITH_WARNINGS' if has_fallback_warn else 'SUCCEEDED'
                _detail(f'[UNCHANGED] {snapshot["issue_url"]} | {label} | Cloud 현재 값과 동일 → PUT/재조회 생략')
            elif args.real_run:
                current_stage = 'CLOUD_WRITE'
                _detail(f'[PUT] {target_key} | {label} | DC→Cloud 단방향 덮어쓰기 (data.html → ADF)')
                try:
                    if presaved is not None:
                        # Already saved by the issue-level combined PUT (process_issue_group).
                        status_code, put_observed['fields'] = presaved
                    else:
                        status_code = put(snapshot['fields'])
                except Exception as put_error:
                    if not _is_content_limit_error(put_error):
                        raise
                    orig_len = _adf_json_len(document)
                    print(f'[COMPACT] {target_key} | {label} | CONTENT_LIMIT_EXCEEDED 감지 (ADF {orig_len:,}자) → 표준 표 유지 및 첨부파일 등록 시작', flush=True)

                    # Stage 1: 행 축약 없이 스타일만 정리한 전체 표로 먼저 시도 (글자 수 한도 내라면 100% 행 유지)
                    raw_field_name = (cloud_name or source_name or target_field).strip()
                    safe_field_name = re.sub(r'[\\/:*?"<>|\s]+', '_', raw_field_name).strip('_') or target_field
                    attach_fn = f'{target_key}_{safe_field_name}.html'
                    full_clean_doc = _clean_adf_document(document, large_table_caps=None, info_panel_text=None)
                    validate_adf_document(full_clean_doc, issue_key=target_key, field_id=target_field, require_media_uuid=not is_mocked_converter)
                    candidates = [
                        ('스타일 정리 전체 표 유지 (행 축약 없음)', full_clean_doc, False),
                    ]

                    last_err = put_error
                    status_code = None
                    for stage_label, cand_doc, needs_attachment in candidates:
                        cand_len = _adf_json_len(cand_doc)
                        print(f'[COMPACT-RETRY] {target_key} | {label} | {stage_label} (ADF {orig_len:,}자 → {cand_len:,}자)', flush=True)
                        try:
                            status_code = put({target_field: cand_doc})
                            document = cand_doc
                            snapshot['fields'] = {target_field: document}
                            compacted_applied = True
                            snapshot['compaction'] = {
                                'applied': True,
                                'stage': 'style_clean_only',
                                'original_adf_chars': orig_len,
                                'compacted_adf_chars': cand_len,
                                'omitted_table_data_rows': 0,
                                'omitted_blocks': 0,
                                'attachment': None,
                            }
                            comp_warn = f'Jira Cloud CONTENT_LIMIT_EXCEEDED 한도(32,767자) 초과로 {stage_label} 적용 (ADF {orig_len:,}자 → {cand_len:,}자)'
                            snapshot['warnings'].append(comp_warn)
                            print(f'[WARNING] {label} | {comp_warn}', flush=True)
                            last_err = None
                            break
                        except Exception as retry_err:
                            last_err = retry_err
                            if not _is_content_limit_error(retry_err):
                                raise

                    # Stage 2: 전체 표로도 한도 초과 시 원본 HTML 첨부 성공 확인 후 한도 내 최대 행 수로 축약
                    if last_err is not None:
                        attached_ok = _upload_issue_attachment(client, target_key, attach_fn, content, manager=manager)
                        if not attached_ok:
                            raise MigrationStageError(
                                f'ORIGINAL_HTML_ATTACHMENT_FAILED: 원본 HTML 첨부파일({attach_fn}) 등록 실패로 축약 덮어쓰기를 중단합니다.',
                                failure_stage='CLOUD_WRITE',
                                error_type='ORIGINAL_HTML_ATTACHMENT_FAILED',
                            )
                        stage_label = f'표 컬럼 정렬·병합 보존 최대 행 축약 + 원본 HTML 첨부파일({attach_fn}) 등록'
                        for target_index, target_len in enumerate(_COMPACTION_TARGETS):
                            cand_doc, cand_len, comp_stats = _build_budget_fitted_document(
                                document, attach_filename=attach_fn, target_json_len=target_len)
                            snapshot['adf_validation'] = _timed('ADF 검증', cpu_offload.validate, validate_adf_document,
                                cand_doc,
                                issue_key=target_key,
                                field_id=target_field,
                                require_media_uuid=not is_mocked_converter,
                            )
                            print(f'[COMPACT-RETRY] {target_key} | {label} | {stage_label} '
                                  f'(ADF {orig_len:,}자 → {cand_len:,}자, 목표 {target_len:,}자)', flush=True)
                            try:
                                status_code = put({target_field: cand_doc})
                                break
                            except Exception as retry_err:
                                if not _is_content_limit_error(retry_err) or target_index == len(_COMPACTION_TARGETS) - 1:
                                    raise
                                print(f'[COMPACT-RETRY] {target_key} | {label} | Cloud 가 {cand_len:,}자도 거부 → 더 줄여 재시도',
                                      flush=True)
                        document = cand_doc
                        snapshot['fields'] = {target_field: document}
                        snapshot['attachments'] = manager.actions[action_start:]
                        compacted_applied = True
                        snapshot['compaction'] = {
                            'applied': True,
                            'stage': 'budget_fitted_with_original_html_attachment',
                            'original_adf_chars': orig_len,
                            'compacted_adf_chars': cand_len,
                            'target_adf_chars': target_len,
                            'attachment': attach_fn,
                            **comp_stats,
                        }
                        comp_warn = (
                            f'Jira Cloud CONTENT_LIMIT_EXCEEDED 한도(32,767자) 초과로 {stage_label} 적용 '
                            f'(ADF {orig_len:,}자 → {cand_len:,}자, 생략 행 {comp_stats["omitted_table_data_rows"]}개)'
                        )
                        snapshot['warnings'].append(comp_warn)
                        print(f'[WARNING] {label} | {comp_warn}', flush=True)
                        last_err = None
                    if last_err is not None:
                        raise last_err
                snapshot['write_accepted'] = True
                current_stage = 'CLOUD_VERIFICATION'
                _detail(f'[PUT] {label} | {"HTTP " + str(status_code) if isinstance(status_code, int) else "저장 요청 수락"} | 재조회 검증 시작')
                try:
                    snapshot['verification'] = verify_field_update(client, target_key, target_field, document, label, debug,
                                                                   initial_observed=put_observed.get('fields'))
                except Exception as error:
                    snapshot['verification'] = {'matched': False, 'error': {
                        'type': type(error).__name__, 'message': str(error), 'traceback': traceback.format_exc()}}
                if snapshot['verification']['matched']:
                    _detail(f'[VERIFIED] {snapshot["issue_url"]} | {label} | '
                            f'{"내용 변경 확인" if snapshot["changed"] else "기존 ADF와 동일 (변경 없음)"}')
                    has_fallback_warn = bool((snapshot.get('preservation') or {}).get('fallback_count', 0) > 0)
                    snapshot['status'] = 'SUCCEEDED_WITH_WARNINGS' if (compacted_applied or has_fallback_warn) else 'SUCCEEDED'
                else:
                    warning = (f'Cloud 덮어쓰기 요청은 수락됐지만 재조회가 불일치하거나 실패했습니다. '
                               f'상세 비교: {preview}')
                    snapshot['warnings'].append(warning)
                    print(f'[WARNING] {label} | {warning}', flush=True)
                    snapshot['status'] = 'VERIFICATION_FAILED'
            else:
                snapshot['status'] = 'PREVIEW'
            save_json(preview, snapshot, compact=True)
        except Exception as error:
            _handle_failure(error)
            raise
        def tables(node):
            return int(node.get('type') == 'table') + sum(tables(child) for child in node.get('content', []))
        table_count = tables(document)
        result_summary = {
            'issue': target_key, 'source_issue': source_key, 'field': target_field,
            'source_field': source_field,
            'field_name': cloud_name or source_name,
            'offset': offset,
            'status': snapshot['status'], 'tables': table_count,
            'changed': snapshot['changed'], 'write_accepted': snapshot['write_accepted'],
            'verified': snapshot.get('verification', {}).get('matched', False),
            'write_skipped': bool(snapshot.get('write_skipped')),
            'reason': (
                'Cloud 현재 값과 동일 · PUT/재조회 생략 (변경 없음)'
                + (' (대체 경고 포함)' if snapshot['status'] == 'SUCCEEDED_WITH_WARNINGS' else '')
            ) if snapshot.get('write_skipped') else (
                (
                    '덮어쓰기 수락 · Cloud 재조회 일치 · '
                    + ('내용 변경 확인' if snapshot['changed'] else '기존 ADF와 동일 (변경 없음)')
                    + (' (축약/대체 경고 포함)' if snapshot['status'] == 'SUCCEEDED_WITH_WARNINGS' else '')
                )
                if snapshot.get('verification', {}).get('matched')
                else '덮어쓰기 수락 · Cloud 재조회 불일치/실패 (VERIFICATION_FAILED, 상세 JSON 확인)'
            ) if args.real_run else '미리보기 (Cloud 저장 없음)',
            'attachments': snapshot['attachments'],
            'warnings': snapshot['warnings'],
            'compaction': snapshot.get('compaction'),
            'preview': str(preview),
        }
        snapshot.clear()
        return result_summary

    if defer_write and args.real_run and (snapshot['changed'] or getattr(args, 'force_write', False)):
        return _DeferredWrite(target_key, target_field, document, _complete)
    return _complete()


def _row_failure_result(row, error, args, client, field_map):
    """Turn a row's exception into its FAILED result record (never raises)."""
    prebuilt = getattr(error, '_failure_record', None)
    if isinstance(prebuilt, dict):
        return prebuilt
    key = args.target_issue or row['issue_key'].upper()
    reason = str(error) if isinstance(error, (ValueError, RuntimeError)) else type(error).__name__
    failed_field = field_map.get(row['field_id'], row['field_id'])
    names = getattr(client, 'field_names', {})
    failed_name = names.get(failed_field) if isinstance(names, dict) else None
    return {
        'issue': key,
        'source_issue': row['issue_key'],
        'source_field': row['field_id'],
        'field': failed_field,
        'field_name': failed_name or row.get('field_name', ''),
        'status': 'FAILED',
        'failure_stage': getattr(error, 'failure_stage', None) or 'FIELD_VALIDATION',
        'error_type': _classify_error_type(error),
        'http_status': getattr(error, 'status_code', None),
        'jira_errors': getattr(error, 'jira_errors', None),
        'offset': row.get('offset'),
        'preview': None,
        'write_accepted': False,
        'verified': False,
        'reason': reason[:400],
    }


def prefetch_plan(worker_count, chunk_size):
    """(검색 스레드 수, 미리 읽을 묶음 수). 제출 대기열(워커×2)과 처리 속도를 덮도록 워커 수에 비례해 늘린다."""
    chunk_size = max(1, chunk_size)
    lookahead = max(1, -(-worker_count * 4 // chunk_size))   # 워커×4 개 이슈 분량
    return min(4, max(2, lookahead)), lookahead


class BulkFieldPrefetcher:
    """Reads issues' current Cloud fields in JQL-search chunks, one chunk ahead of the workers.

    get(position, key) blocks until that issue's chunk is loaded and returns its
    fields, or None (not found / failed) so the caller does a normal issue GET.
    A chunk whose JQL fails with HTTP 400 (typically one non-existent key) is
    bisected so the valid keys are still bulk-read.
    """

    def __init__(self, client, entries, chunk_size, extra_fields, workers=2, lookahead=1):
        # entries: [(issue_key, [target fields])] in submission order
        # lookahead: 현재 묶음 뒤로 미리 읽어 둘 묶음 수 (스레드가 많을수록 크게; prefetch_plan 참고)
        self.client, self.chunk_size = client, max(1, chunk_size)
        self.lookahead = max(1, int(lookahead))
        self.entries, self.extra_fields = entries, list(extra_fields)
        self.executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix='bulk-read')
        self.lock = threading.Lock()
        self.chunks = {}       # chunk index -> Future({key: fields})
        self.remaining = {}    # chunk index -> keys not yet taken
        self.stats = Counter()

    def _chunk_entries(self, index):
        return self.entries[index * self.chunk_size:(index + 1) * self.chunk_size]

    def ensure(self, position):
        """Start loading the chunk of `position` and the next one (lookahead)."""
        first = position // self.chunk_size
        with self.lock:
            for index in range(first, first + self.lookahead + 1):
                if index in self.chunks or index * self.chunk_size >= len(self.entries):
                    continue
                entries = self._chunk_entries(index)
                self.remaining[index] = {key for key, _ in entries}
                self.chunks[index] = self.executor.submit(self._load, entries)

    def _search(self, keys, fields):
        expand = not all(self.client.has_field_metadata(field) for field in fields
                         if field not in ('attachment', 'created'))
        self.stats['search_calls'] += 1
        return self.client.search_fields(keys, fields, expand=expand)

    def _load(self, entries):
        fields = []
        for _, targets in entries:
            for field in targets:
                if field not in fields:
                    fields.append(field)
        fields += [field for field in self.extra_fields if field not in fields]
        keys = [key for key, _ in entries]
        found = {}
        pending = [keys]
        while pending:
            part = pending.pop()
            try:
                found.update(self._search(part, fields))
            except Exception as error:
                if getattr(error, 'status_code', None) == 400 and len(part) > 1:
                    middle = len(part) // 2
                    pending += [part[:middle], part[middle:]]
                else:
                    self.stats['failed_keys'] += len(part)
                    if len(part) > 1:
                        print(f'[BULK-READ] {len(part)}개 이슈 대량 조회 실패 → 이슈별 GET ({str(error)[:160]})', flush=True)
        return found

    def get(self, position, key):
        index = position // self.chunk_size
        self.ensure(position)
        with self.lock:
            future = self.chunks[index]
        waited = time.monotonic()
        try:
            fields = future.result().get(key.upper())
        except Exception:
            fields = None
        # 워커가 대량 조회 결과를 기다린 시간. 이 값이 크면 미리 읽기가 처리 속도를 못 따라가는 것이다.
        PERF.add('대량 조회 대기', time.monotonic() - waited)
        with self.lock:
            remaining = self.remaining.get(index)
            if remaining is not None:
                remaining.discard(key)
                if not remaining:          # whole chunk consumed: free its memory
                    self.remaining.pop(index, None)
                    self.chunks.pop(index, None)
        self.stats['hit' if fields is not None else 'miss'] += 1
        return fields

    def close(self):
        self.executor.shutdown(wait=True, cancel_futures=True)


# Jira Cloud rejects a rich-text field above 32,767 characters. Such fields go
# through the per-field PUT so the CONTENT_LIMIT compaction path can handle them.
_ADF_FIELD_CHAR_LIMIT = 32767


_WALL_CLOCK = re.compile(r'(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2}):(\d{2})')


def _wall_clock(value):
    """'2024-03-01 10:22:33' (DC DB) or '2024-03-01T10:22:33.000+0900' (Cloud) -> naive datetime to the second."""
    match = _WALL_CLOCK.search(str(value or ''))
    if not match:
        return None
    try:
        return datetime(*map(int, match.groups()))
    except ValueError:
        return None


def _int_or_none(value):
    text = str(value if value is not None else '').strip()
    return int(text) if text.isdigit() else None


def _comment_text_similarity(source_html, cloud_body):
    """0..1 similarity of the visible letters/digits of the DC comment and the Cloud comment.

    Tags are stripped on both sides: Cloud may still hold the raw HTML as text.
    """
    import difflib
    from adf_validation import _extract_visible_adf_text
    cloud_text = _extract_visible_adf_text(cloud_body) if isinstance(cloud_body, (dict, list)) else str(cloud_body or '')

    def letters(text):
        text = re.sub(r'<[^>]+>', ' ', html.unescape(text or ''))
        return re.sub(r'[\W_]+', '', text, flags=re.UNICODE)[:1500]
    a, b = letters(source_html), letters(cloud_text)
    if not a and not b:
        return 1.0
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


COMMENT_MIN_SIMILARITY = 0.5


def match_cloud_comment(row, comments, taken=()):
    """Find the Cloud comment that came from this DC comment row.

    1. Same creation time (to the second) -> match; several -> the one at the DC comment's position.
    2. Creation time shifted by whole quarter hours (timezone difference, max 14h) -> candidates.
    3. No creation time match: the comment at the DC position, only if the comment counts agree.
    Matches from 2 or 3 must also look alike (text similarity >= COMMENT_MIN_SIMILARITY).
    Never guesses: anything ambiguous raises COMMENT_MATCH and nothing is written.
    Returns (cloud_comment, method).
    """
    available = [c for c in comments if str(c.get('id')) not in taken]
    index = _int_or_none(row.get('comment_index'))
    total = _int_or_none(row.get('comment_total'))
    at_index = comments[index] if index is not None and 0 <= index < len(comments) else None
    dc_time = _wall_clock(row.get('comment_created'))

    def fail(message):
        raise MigrationStageError(f'COMMENT_MATCH: {message}', failure_stage='COMMENT_MATCH', error_type='COMMENT_MATCH',
                                  details={'comment_id': row.get('comment_id'), 'comment_created': row.get('comment_created'),
                                           'comment_index': index, 'comment_total': total, 'cloud_comments': len(comments)})

    candidates, method = [], ''
    if dc_time is not None:
        exact = [c for c in available if _wall_clock(c.get('created')) == dc_time]
        if len(exact) == 1:
            return exact[0], 'created'
        if exact:
            if at_index is not None and any(c is at_index for c in exact):
                return at_index, 'created+index'
            fail(f'같은 작성 시각({dc_time})의 Cloud 댓글이 {len(exact)}개이고 순서로도 구분되지 않음')
        for comment in available:
            cloud_time = _wall_clock(comment.get('created'))
            if cloud_time is None:
                continue
            delta = (cloud_time - dc_time).total_seconds()
            if delta and abs(delta) <= 14 * 3600 and delta % 900 == 0:
                candidates.append(comment)
        method = 'created(시간대 차이)'
    if not candidates:
        if at_index is not None and total is not None and total == len(comments) and str(at_index.get('id')) not in taken:
            candidates, method = [at_index], 'index'
        else:
            fail(f'작성 시각({row.get("comment_created") or "없음"})이 같은 Cloud 댓글이 없음 '
                 f'(Cloud {len(comments)}개 / DC {total if total is not None else "?"}개)')
    content = row.get('content') or ''
    alike = [c for c in candidates if _comment_text_similarity(content, c.get('body')) >= COMMENT_MIN_SIMILARITY]
    if len(alike) == 1:
        return alike[0], method
    if alike and at_index is not None and any(c is at_index for c in alike):
        return at_index, method + '+index'
    fail(f'{method} 후보 {len(candidates)}개 중 내용이 일치하는 댓글을 하나로 정할 수 없음 (일치 {len(alike)}개)')


def _extract_comment_attachment_filename(reference: str) -> str:
    """Extract a readable filename from an attachment/image reference without touching DC or Cloud."""
    from urllib.parse import parse_qs, unquote, unquote_plus
    parsed = urlsplit(reference)
    if parsed.scheme or reference.startswith('/'):
        query = parse_qs(parsed.query)
        filename = (query.get('fileName') or query.get('filename') or query.get('name') or [''])[0]
        if not filename:
            raw_segment = parsed.path.rsplit('/', 1)[-1]
            filename = unquote_plus(raw_segment) if '+' in raw_segment else unquote(raw_segment)
    else:
        filename = unquote_plus(reference) if '+' in reference else unquote(reference)
    filename = filename.strip()
    if (not filename or filename in ('.', '..') or '/' in filename or '\\' in filename
            or re.search(r'[\x00-\x1f\x7f]', filename)):
        return ''
    return filename


def _comment_attachment_resolver(client, actions: list):
    """ADF-only resolver for comments: never downloads from DC/Cloud and never uploads attachments."""
    from migration_attachments import decode_url
    from migration_content import safe_url
    cloud_base = str(getattr(client, 'base_url', '') or '').strip().rstrip('/')

    def resolve(reference, *, image=True, width=None, height=None):
        raw_ref = decode_url(str(reference or ''))
        if raw_ref.lower().startswith('data:'):
            label = '[인라인 이미지]' if image else '[인라인 첨부파일]'
            actions.append({'action': 'skipped_attachment', 'filename': '', 'image': bool(image), 'source': raw_ref[:80]})
            return {'type': 'paragraph', 'content': [{'type': 'text', 'text': label}]}
        filename = _extract_comment_attachment_filename(raw_ref)
        parsed = urlsplit(raw_ref)
        href = None
        url_candidate = raw_ref.replace(' ', '%20')
        if parsed.scheme.lower() in ('http', 'https') and safe_url(url_candidate):
            href = url_candidate
        elif raw_ref.startswith('/'):
            rel_candidate = ((cloud_base + raw_ref) if cloud_base else raw_ref).replace(' ', '%20')
            if safe_url(rel_candidate):
                href = rel_candidate
        clean_ref = re.sub(r'[\x00-\x1f\x7f]+', ' ', raw_ref).strip()
        label = filename or clean_ref or ('[이미지]' if image else '[첨부파일]')
        text_node = {'type': 'text', 'text': label}
        if href:
            text_node['marks'] = [{'type': 'link', 'attrs': {'href': href}}]
        actions.append({'action': 'skipped_attachment', 'filename': filename, 'image': bool(image), 'source': clean_ref[:500]})
        return {'type': 'paragraph', 'content': [text_node]}

    return resolve


def _verify_comment_text_preserved(source_html: str, document: dict, report: dict) -> None:
    """Ensure visible alphanumeric/Korean text was not wiped out when comment attachments are skipped."""
    from adf_validation import _extract_visible_adf_text
    adf_text = _extract_visible_adf_text(document)
    if re.sub(r'[\W_]+', '', adf_text, flags=re.UNICODE):
        return
    from bs4 import BeautifulSoup, Comment, Doctype, Declaration, ProcessingInstruction
    from html_checkbox import checkbox_inputs_to_symbols
    normalized = checkbox_inputs_to_symbols(source_html or '')
    normalized = re.sub(r'</br\s*>', '<br/>', normalized, flags=re.I)
    normalized = re.sub(
        r'\{code(?::([^}\n]+))?\}(.*?)\{code\}',
        lambda m: '<pre data-language="' + html.escape(m[1] or '', quote=True) + '"><code>' + html.escape(m[2].strip('\n')) + '</code></pre>',
        normalized,
        flags=re.S,
    )
    normalized = re.sub(r'<\?xml\b[^>]*>', '', normalized, flags=re.I)
    soup = BeautifulSoup(normalized, 'html.parser')
    for tag in list(soup.find_all(['script', 'style', 'head', 'iframe', 'object'])):
        if tag.parent is not None:
            tag.decompose()
    for tag in list(soup.find_all()):
        if tag.attrs is not None and (
            re.search(r'display\s*:\s*none', tag.get('style', ''), re.I)
            or 'jeditor-template-watermark' in (tag.get('class') or [])
        ):
            tag.decompose()
    for node in list(soup.find_all(string=lambda v: isinstance(v, (Comment, Doctype, Declaration, ProcessingInstruction)))):
        node.extract()
    raw_source_text = soup.get_text(' ', strip=True)
    soup.decompose()
    wiki_pattern = re.compile(r'!\[[^\]\n]*\]\((https?://[^)\s]+)\)|!([^!\n]+)!|\[\^([^\]\n]+)\]')
    cleaned_src = wiki_pattern.sub('', raw_source_text)
    cleaned_src = re.sub(r'\{color(?::[^}\n]+)?\}', '', cleaned_src)
    src_alnum = re.sub(r'[\W_]+', '', cleaned_src, flags=re.UNICODE)
    if len(src_alnum) >= 5:
        raise MigrationStageError(
            f'TEXT_LOSS_DETECTED: source had {len(src_alnum)} alphanumeric/Korean chars but ADF has 0',
            failure_stage='CONTENT_PRESERVATION',
            error_type='TEXT_LOSS_DETECTED',
            details=report,
        )


def process_comment_rows(rows, args, client, source, directory, managers, registry_lock=None, active=None,
                         bulk_fields=None):
    """Convert the HTML/JEditor comments of ONE issue and update the matching Cloud comments in place.

    One GET lists the issue's Cloud comments; each row is matched (match_cloud_comment),
    converted to ADF without attachment download/upload (except uploading raw HTML when >32,767 chars),
    and saved with PUT .../comment/{id}. Returns one result per row.
    """
    source_key = rows[0]['issue_key'].upper()
    target_key = args.target_issue or source_key
    has_date_filter = bool(getattr(args, 'created_from', None) or getattr(args, 'created_until', None))
    try:
        comments = client.list_comments(target_key)
        issue_fields = dict(bulk_fields) if isinstance(bulk_fields, dict) else {}
        need_created = has_date_filter and not all(row.get('created') for row in rows)
        if need_created and 'created' not in issue_fields:
            fetched = client.read_fields(target_key, ['created'], expand=False)
            if isinstance(fetched, dict):
                issue_fields.update(fetched)
    except Exception as error:
        if not getattr(error, 'failure_stage', None):
            try:
                error.failure_stage = 'COMMENT_READ'
            except Exception:
                pass
        return [_comment_failure(row, target_key, error) for row in rows]
    taken = set()
    results = []
    for row in rows:
        try:
            results.append(_process_comment_row(row, comments, taken, issue_fields, args, client, source, directory,
                                                managers, registry_lock, active))
        except Exception as error:
            results.append(_comment_failure(row, target_key, error))
    return results


def _comment_failure(row, target_key, error, preview=None, write_accepted=False):
    record = getattr(error, '_failure_record', None)
    if isinstance(record, dict):
        return record
    reason = str(error) if isinstance(error, (ValueError, RuntimeError)) else f'{type(error).__name__}: {error}'
    return {
        'issue': target_key, 'source_issue': row['issue_key'].upper(), 'source_field': 'comment', 'field': 'comment',
        'field_name': 'Comment', 'comment_id': row.get('comment_id') or None, 'status': 'FAILED',
        'failure_stage': getattr(error, 'failure_stage', None) or 'COMMENT_CONVERSION',
        'error_type': _classify_error_type(error), 'http_status': getattr(error, 'status_code', None),
        'jira_errors': getattr(error, 'jira_errors', None), 'offset': row.get('offset'),
        'preview': str(preview) if preview is not None and preview.is_file() else None,
        'write_accepted': write_accepted, 'verified': False, 'reason': reason[:400],
    }


def _process_comment_row(row, comments, taken, issue_fields, args, client, source, directory, managers,
                         registry_lock, active):
    from migration_content import source_to_adf
    source_key = row['issue_key'].upper()
    target_key = args.target_issue or source_key
    offset = row.get('offset')
    source_comment_id = str(row.get('comment_id') or '').strip()
    content = row.get('content') or ''
    base = {'issue': target_key, 'source_issue': source_key, 'field': 'comment', 'source_field': 'comment',
            'field_name': 'Comment', 'comment_id': source_comment_id or None, 'offset': offset}
    if getattr(args, 'html_only', False):
        from export_data import has_html_elements
        if not has_html_elements(content):
            return {**base, 'status': 'SKIPPED', 'tables': 0, 'changed': False,
                    'reason': 'HTML 요소 없음 (JEditor/HTML 마크업 미포함, ADF 변환 제외)'}
    created_from, created_until = getattr(args, 'created_from', None), getattr(args, 'created_until', None)
    if created_from or created_until:
        ok_date, cdate = _matches_created_filter(row.get('created') or issue_fields.get('created'), created_from, created_until)
        if not ok_date:
            return {**base, 'status': 'SKIPPED', 'tables': 0, 'changed': False,
                    'reason': f'생성일 조건 제외 (created={cdate or "미확인"}, 조건={_format_created_filter(created_from, created_until)})'}

    preview = directory / f'{source_key}_comment_{source_comment_id or offset}.json'
    snapshot = {'issue': target_key, 'source_issue': source_key, 'field': 'comment', 'source_comment_id': source_comment_id,
                'comment_created': row.get('comment_created'), 'source_file': row.get('source_file'), 'offset': offset,
                'cloud_url': client.base_url, 'issue_url': client.base_url + '/browse/' + quote(target_key, safe=''),
                'source_content': content, 'warnings': [], 'attachments': [], 'write_accepted': False,
                'status': 'READY', 'dry_run': not args.real_run}
    stage = 'COMMENT_MATCH'
    document = None
    uncompacted_doc = None
    manager = None
    action_start = 0
    comment_attachments = []
    html_attached = False
    attach_fn = f'{target_key}_comment_{source_comment_id or offset}.html'

    def _ensure_html_attach_manager():
        nonlocal manager, action_start
        if manager is None:
            existing_atts = issue_fields.get('attachment')
            if existing_atts is None and target_key not in managers:
                try:
                    fetched = client.read_fields(target_key, ['attachment'], expand=False)
                    if isinstance(fetched, dict):
                        issue_fields['attachment'] = fetched.get('attachment') or []
                        existing_atts = issue_fields['attachment']
                except JiraAccessError:
                    raise
                except Exception:
                    existing_atts = []
            manager = _issue_attachment_manager(managers, registry_lock, active, client, None, target_key, source_key,
                                                existing_atts, args.real_run)
            action_start = len(manager.actions)
        return manager

    def _upload_comment_original_html():
        nonlocal html_attached, stage
        if html_attached:
            return
        prev_stage, stage = stage, 'ATTACHMENT_MIGRATION'
        try:
            mgr = _ensure_html_attach_manager()
            if not _upload_issue_attachment(client, target_key, attach_fn, content, manager=mgr,
                                            inline_images=False, dc_source=source):
                raise MigrationStageError(
                    f'ORIGINAL_HTML_ATTACHMENT_FAILED: 원본 HTML 첨부파일({attach_fn}) 등록 실패로 축약 덮어쓰기를 중단합니다.',
                    failure_stage='CLOUD_WRITE', error_type='ORIGINAL_HTML_ATTACHMENT_FAILED')
            html_attached = True
            snapshot['attachments'] = [*comment_attachments, *mgr.actions[action_start:]]
        finally:
            stage = prev_stage

    try:
        cloud_comment, method = match_cloud_comment(row, comments, taken)
        cloud_id = str(cloud_comment.get('id'))
        taken.add(cloud_id)
        snapshot.update({'cloud_comment_id': cloud_id, 'match': method, 'original_body': cloud_comment.get('body'),
                         'visibility': cloud_comment.get('visibility')})
        label = f'댓글 {source_comment_id or "?"} → Cloud {cloud_id} ({method})'
        _detail(f'[COMMENT] {snapshot["issue_url"]} | {label}')

        stage = 'SOURCE_CONVERSION'
        is_mocked_converter = getattr(source_to_adf, '__module__', '') != 'migration_content'
        resolver = _comment_attachment_resolver(client, comment_attachments)

        convert_started, net_before = time.monotonic(), PERF.thread_network_seconds()
        try:
            document = cpu_offload.convert_source(source_to_adf, content, resolver, snapshot['warnings'])
        finally:
            PERF.add('변환 CPU', max(0.0, time.monotonic() - convert_started
                                    - (PERF.thread_network_seconds() - net_before)))
        dc_urls = _cached_dc_base_urls(source)
        if dc_urls and getattr(client, 'base_url', None):
            document = _rewrite_adf_dc_urls(document, dc_urls, client.base_url)
        uncompacted_doc = document
        snapshot['body'] = document
        snapshot['attachments'] = list(comment_attachments)

        stage = 'ADF_VALIDATION'
        size = _adf_json_len(document)
        changed = normalize_adf_for_comparison(cloud_comment.get('body')) != normalize_adf_for_comparison(document)
        # Cloud 댓글과 같거나 곧 축약할 초대형 문서면 1차 JSON Schema 검사는 생략 (구조 검사만).
        skip_schema = (not changed and not getattr(args, 'force_write', False)) or size > _ADF_FIELD_CHAR_LIMIT
        snapshot['adf_validation'] = _timed('ADF 검증', cpu_offload.validate, validate_adf_document, document, issue_key=target_key, field_id='comment',
                                            require_media_uuid=bool(args.real_run) and not is_mocked_converter,
                                            **({'schema': False} if skip_schema else {}))
        compacted = False
        if size > _ADF_FIELD_CHAR_LIMIT:
            # 본문 필드와 같은 방식: 원본 HTML 을 이슈 첨부로 올리고, 댓글에는 한도 안에 들어가는 만큼의 표 행과
            # '원본은 첨부 파일 참고' 안내를 남긴다. (실측: 표 924행 댓글 ADF 853,422자 → 그대로는 저장 불가)
            stage = 'COMMENT_COMPACTION'
            fitted, fitted_len, comp_stats = _build_budget_fitted_document(uncompacted_doc, attach_filename=attach_fn, target_json_len=31000)
            if fitted_len > _ADF_FIELD_CHAR_LIMIT:
                raise MigrationStageError(
                    f'COMMENT_TOO_LARGE: ADF {size:,}자 > 한도 {_ADF_FIELD_CHAR_LIMIT:,}자 (표 행을 줄여도 {fitted_len:,}자)',
                    failure_stage='ADF_VALIDATION', error_type='CONTENT_LIMIT')
            if args.real_run:
                _upload_comment_original_html()
            stage = 'ADF_VALIDATION'
            document, compacted = fitted, True
            snapshot['body'] = document
            snapshot['compaction'] = {'applied': True, 'stage': 'budget_fitted_with_original_html_attachment',
                                      'original_adf_chars': size, 'compacted_adf_chars': fitted_len,
                                      'target_adf_chars': 31000, 'attachment': attach_fn, **comp_stats}
            comp_warn = (f'댓글 ADF {size:,}자가 한도(32,767자)를 넘어 표를 {comp_stats.get("omitted_table_data_rows", 0):,}행 줄이고 '
                         f'원본 HTML({attach_fn})을 이슈에 첨부' + ('' if args.real_run else ' (미리보기: 첨부는 실제 반영 때 등록)'))
            snapshot['warnings'].append(comp_warn)
            print(f'[WARNING] {target_key} | 댓글 {source_comment_id or "?"} | {comp_warn}', flush=True)
            changed = normalize_adf_for_comparison(cloud_comment.get('body')) != normalize_adf_for_comparison(document)
            snapshot['adf_validation'] = _timed('ADF 검증', cpu_offload.validate, validate_adf_document, document,
                                                issue_key=target_key, field_id='comment',
                                                require_media_uuid=bool(args.real_run) and not is_mocked_converter)
        stage = 'CONTENT_PRESERVATION'
        has_skipped_attachments = bool(comment_attachments)
        snapshot['preservation'] = _timed('보존 검사', cpu_offload.preserve,
            check_content_preservation,
            content, document, snapshot['attachments'], dry_run=not args.real_run, warnings=snapshot['warnings'],
            compacted=compacted, custom_resolver_used=is_mocked_converter or has_skipped_attachments)
        if has_skipped_attachments and not is_mocked_converter and not compacted:
            _verify_comment_text_preserved(content, document, snapshot['preservation'])

        snapshot['changed'] = changed
        has_fallback = bool((snapshot.get('preservation') or {}).get('fallback_count', 0) > 0)
        ok_status = 'SUCCEEDED_WITH_WARNINGS' if (has_fallback or compacted) else 'SUCCEEDED'
        if not args.real_run:
            snapshot['status'] = 'PREVIEW'
            reason = f'미리보기 · {method} 일치 · 변경 {"있음" if changed else "없음"}'
        elif not changed and not getattr(args, 'force_write', False):
            snapshot['status'], snapshot['write_skipped'] = ok_status, True
            snapshot['verification'] = {'matched': True, 'skipped': 'unchanged'}
            reason = 'Cloud 댓글과 동일 · PUT 생략 (변경 없음)'
        else:
            stage = 'CLOUD_WRITE'
            try:
                status_code, saved = client.update_comment(target_key, cloud_id, document, cloud_comment.get('visibility'))
            except Exception as put_error:
                if not _is_content_limit_error(put_error):
                    raise
                _upload_comment_original_html()
                targets = _COMPACTION_TARGETS[1:] if compacted else _COMPACTION_TARGETS
                if not targets:
                    raise
                for target_index, target_len in enumerate(targets):
                    cand_doc, cand_len, comp_stats = _build_budget_fitted_document(
                        uncompacted_doc, attach_filename=attach_fn, target_json_len=target_len)
                    snapshot['adf_validation'] = _timed('ADF 검증', cpu_offload.validate, validate_adf_document,
                        cand_doc, issue_key=target_key, field_id='comment',
                        require_media_uuid=not is_mocked_converter)
                    print(f'[COMPACT-RETRY] {target_key} | {label} | 댓글 축약 재시도 '
                          f'(ADF {size:,}자 → {cand_len:,}자, 목표 {target_len:,}자)', flush=True)
                    try:
                        status_code, saved = client.update_comment(
                            target_key, cloud_id, cand_doc, cloud_comment.get('visibility'))
                        break
                    except Exception as retry_err:
                        if not _is_content_limit_error(retry_err) or target_index == len(targets) - 1:
                            raise
                document, compacted = cand_doc, True
                snapshot['body'] = document
                snapshot['compaction'] = {'applied': True, 'stage': 'budget_fitted_with_original_html_attachment',
                                          'original_adf_chars': size, 'compacted_adf_chars': cand_len,
                                          'target_adf_chars': target_len, 'attachment': attach_fn, **comp_stats}
                comp_warn = (f'Jira Cloud CONTENT_LIMIT_EXCEEDED 한도 초과로 댓글 표를 '
                             f'{comp_stats.get("omitted_table_data_rows", 0):,}행 줄이고 원본 HTML({attach_fn})을 이슈에 첨부 '
                             f'(ADF {size:,}자 → {cand_len:,}자)')
                snapshot['warnings'].append(comp_warn)
                print(f'[WARNING] {target_key} | 댓글 {source_comment_id or "?"} | {comp_warn}', flush=True)
                ok_status = 'SUCCEEDED_WITH_WARNINGS'
            snapshot['write_accepted'] = 200 <= int(status_code or 0) < 300
            stage = 'CLOUD_VERIFICATION'
            observed, source_label = (saved or {}).get('body'), 'PUT 응답'
            if normalize_adf_for_comparison(observed) != normalize_adf_for_comparison(document):
                observed, source_label = (client.read_comment(target_key, cloud_id) or {}).get('body'), 'GET'
            matched = normalize_adf_for_comparison(observed) == normalize_adf_for_comparison(document)
            snapshot['verification'] = {'matched': matched, 'source': source_label}
            if matched:
                snapshot['status'] = ok_status
                reason = f'댓글 덮어쓰기 · {source_label} 일치 · {method} 매칭'
            else:
                snapshot['status'] = 'VERIFICATION_FAILED'
                reason = f'댓글 덮어쓰기 수락됐지만 재조회 불일치 · 상세 비교: {preview}'
                print(f'[WARNING] {target_key} | {label} | {reason}', flush=True)
        save_json(preview, snapshot, compact=True)
    except Exception as error:
        snapshot['attachments'] = [*comment_attachments, *(manager.actions[action_start:] if manager is not None else [])]
        if not getattr(error, 'failure_stage', None):
            try:
                error.failure_stage = stage
            except Exception:
                pass
        snapshot['status'] = 'FAILED'
        snapshot['error'] = {'type': type(error).__name__, 'failure_stage': getattr(error, 'failure_stage', stage),
                             'message': str(error), 'details': getattr(error, 'details', None),
                             'traceback': traceback.format_exc()}
        save_json(preview, snapshot, compact=True)
        raise_record = _comment_failure(row, target_key, error, preview, snapshot.get('write_accepted', False))
        return raise_record

    def tables(node):
        return int(node.get('type') == 'table') + sum(tables(child) for child in node.get('content', []))
    return {**base, 'cloud_comment_id': cloud_id, 'match': method, 'status': snapshot['status'],
            'tables': tables(document), 'changed': snapshot['changed'], 'write_accepted': snapshot['write_accepted'],
            'verified': bool((snapshot.get('verification') or {}).get('matched')),
            'write_skipped': bool(snapshot.get('write_skipped')), 'attachments': snapshot['attachments'],
            'warnings': snapshot['warnings'], 'preview': str(preview), 'reason': reason}


def process_issue_group(rows, args, client, source, directory, field_map, managers,
                        registry_lock=None, active=None, bulk_fields=None):
    """Process all export rows of ONE target issue with one GET and one PUT.

    1. One GET reads every target field (+ attachment/created) of the issue.
    2. Each row is converted/validated against that snapshot (no per-row GET).
    3. All changed fields are saved in one PUT and verified from its
       returnIssue response.
    Anything unusual (duplicate target field, a field over the size limit, a
    failing combined PUT) falls back to the existing per-field PUT path for the
    affected fields, so compaction/attachment handling is unchanged.
    bulk_fields: this issue's fields from the bulk JQL search (BulkFieldPrefetcher).
    When complete, it replaces the issue GET; a field that looks unchanged is
    re-checked with a direct GET before its PUT is skipped.
    Returns one result dict per row, in input order. Never raises for row errors.
    """
    def run_single(row, **kwargs):
        try:
            return process_export_row(row, args, client, source, directory, field_map, managers,
                                      registry_lock, active, **kwargs)
        except Exception as error:
            return _row_failure_result(row, error, args, client, field_map)

    comment_positions = [i for i, row in enumerate(rows) if row.get('field_id') == 'comment']
    if comment_positions:
        # Comments are saved one by one (comment API), never inside the combined field PUT.
        out = [None] * len(rows)
        comment_set = set(comment_positions)
        field_positions = [i for i in range(len(rows)) if i not in comment_set]
        if field_positions:
            field_results = process_issue_group([rows[i] for i in field_positions], args, client, source, directory,
                                                field_map, managers, registry_lock, active, bulk_fields=bulk_fields)
            for i, result in zip(field_positions, field_results):
                out[i] = result
        comment_results = process_comment_rows([rows[i] for i in comment_positions], args, client, source, directory,
                                               managers, registry_lock, active, bulk_fields=bulk_fields)
        for i, result in zip(comment_positions, comment_results):
            out[i] = result
        return out

    if getattr(args, 'no_batch', False) or (len(rows) < 2 and bulk_fields is None):
        return [run_single(row) for row in rows]

    target_key = args.target_issue or rows[0]['issue_key'].upper()
    targets = []
    for row in rows:
        source_field = row.get('field_id') or ''
        if source_field != 'comment' and FIELD_ID.fullmatch(source_field):
            target_field = field_map.get(source_field, source_field)
            if target_field not in targets:
                targets.append(target_field)
    if not targets:
        return [run_single(row) for row in rows]

    has_date_filter = bool(getattr(args, 'created_from', None) or getattr(args, 'created_until', None))
    read_list = targets + ['attachment'] + (['created'] if has_date_filter else [])
    refresh = None
    if isinstance(bulk_fields, dict) and all(field in bulk_fields for field in read_list):
        current = bulk_fields
        fresh_cache = {}

        def refresh():
            # At most one direct GET per issue, shared by its fields.
            if 'fields' not in fresh_cache:
                fresh_cache['fields'] = _read_issue_fields(client, target_key, read_list, targets)
            return fresh_cache['fields']
        _detail(f'[BULK-HIT] {target_key} | 대량 조회 결과 사용 (필드 {len(targets)}개)')
    else:
        if bulk_fields is not None:
            _detail(f'[BULK-MISS] {target_key} | 대량 조회 결과 없음/필드 누락 → 이슈 GET')
        if len(rows) < 2:
            return [run_single(row) for row in rows]
        _detail(f'[READ-ISSUE] {client.base_url}/browse/{target_key} | 필드 {len(targets)}개 일괄 조회')
        try:
            current = _read_issue_fields(client, target_key, read_list, targets)
            if not isinstance(current, dict):
                raise TypeError(f'issue read returned {type(current).__name__}, expected fields dict')
        except Exception as error:
            # Let every row read on its own so each failure is recorded per field as before.
            print(f'[BATCH-FALLBACK] {target_key} | 일괄 조회 실패 → 필드별 처리 ({type(error).__name__})', flush=True)
            return [run_single(row) for row in rows]

    results = [None] * len(rows)
    deferred = []
    for index, row in enumerate(rows):
        outcome = run_single(row, prefetched=dict(current), defer_write=True, refresh=refresh)
        if isinstance(outcome, _DeferredWrite):
            deferred.append((index, row, outcome))
        else:
            results[index] = outcome

    def complete(index, row, pending, presaved=None):
        try:
            results[index] = pending.complete(presaved)
        except Exception as error:
            results[index] = _row_failure_result(row, error, args, client, field_map)

    seen, combined, separate = set(), [], []
    for item in deferred:
        pending = item[2]
        if pending.field in seen or _adf_json_len(pending.document) > _ADF_FIELD_CHAR_LIMIT:
            separate.append(item)
        else:
            seen.add(pending.field)
            combined.append(item)
    if len(combined) == 1:
        separate.insert(0, combined.pop())

    if combined:
        fields = {pending.field: pending.document for _, _, pending in combined}
        presaved = None
        _detail(f'[PUT-ISSUE] {target_key} | 필드 {len(fields)}개 일괄 저장: {", ".join(fields)}')
        try:
            if _is_cloud_client(client) and not getattr(args, 'verify_get', False):
                presaved = client.write_fields_returning(target_key, fields)
            else:
                presaved = (client.write_fields(target_key, fields), None)
        except Exception as error:
            # Jira applies an edit atomically: nothing was saved, retry per field.
            print(f'[BATCH-FALLBACK] {target_key} | 일괄 저장 실패 → 필드별 저장 ({str(error)[:200]})', flush=True)
        if presaved is None:
            separate = combined + separate
        else:
            for index, row, pending in combined:
                complete(index, row, pending, presaved)
    # Input order matters when two rows target the same field (later row wins).
    for index, row, pending in sorted(separate, key=lambda item: item[0]):
        complete(index, row, pending)
    return results


def format_duration(seconds: float) -> str:
    """Format duration in seconds into human-readable Korean text."""
    if seconds is None or seconds < 0:
        return '계산 중...'
    total_sec = int(round(seconds))
    if total_sec < 60:
        return f'{total_sec}초'
    minutes = total_sec // 60
    rem_sec = total_sec % 60
    if minutes < 60:
        return f'{minutes}분 {rem_sec:02d}초' if rem_sec else f'{minutes}분'
    hours = minutes // 60
    rem_min = minutes % 60
    if hours < 24:
        return f'{hours}시간 {rem_min}분' if rem_min else f'{hours}시간'
    days = hours // 24
    rem_hr = hours % 24
    return f'{days}일 {rem_hr}시간' if rem_hr else f'{days}일'


def _make_progress_bar(pct: float, width: int = 16) -> str:
    filled = int(width * pct / 100)
    filled = max(0, min(width, filled))
    return '█' * filled + '░' * (width - filled)


class RecentSpeedTracker:
    """Tracks processing rate over a rolling time window (e.g. recent 5 seconds).

    Avoids distortion from resume mode (where thousands of skipped items register in seconds).
    """
    def __init__(self, window_seconds: float = 5.0, min_interval: float = 0.1):
        import collections
        self.lock = threading.Lock()
        self.window_seconds = window_seconds
        self.min_interval = min_interval
        self.samples = collections.deque()
        self.current_rate = 0.0

    def update(self, current_count: int) -> float:
        with self.lock:
            now = time.monotonic()
            if not self.samples or (now - self.samples[-1][0]) >= self.min_interval:
                self.samples.append((now, current_count))
            else:
                self.samples[-1] = (now, current_count)

            cutoff = now - self.window_seconds
            while len(self.samples) > 2 and self.samples[1][0] < cutoff:
                self.samples.popleft()

            if len(self.samples) >= 2:
                t0, c0 = self.samples[0]
                dt = now - t0
                if dt >= 0.5:
                    dn = current_count - c0
                    self.current_rate = max(0.0, dn / dt)
            return self.current_rate


@with_terminal_status
def run_file_conversion(args, client):
    from export_data import ExportRowReader, count_export_rows, index_export, read_export
    from migration_attachments import SourceClient, source_configs
    issue_rows = single_issue_rows(args) if args.issue else None
    batch = not getattr(args, 'no_batch', False)
    if args.workers == 'auto':        # normalize_args 를 거치지 않은 호출
        args.auto_workers, args.workers = not args.issue, (1 if args.issue else auto_tune.AUTO_START_WORKERS)
    started = time.monotonic()
    directory = Path(args.output_dir) / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S') + '-' + uuid.uuid4().hex[:8])
    directory.mkdir(parents=True, exist_ok=True)
    mapping = load_field_map(args.field_map)
    stat = Path(args.input).stat()
    context = hashlib.sha256(json.dumps([client.base_url, str(Path(args.input).resolve()), stat.st_size,
        stat.st_mtime_ns, args.fields, mapping, VERSION]).encode()).hexdigest()
    configs = source_configs()
    if args.source_aliases:
        from migration_attachments import origin
        if args.source_env not in configs:
            raise ValueError(f'Configure JIRA_DC_{args.source_env}_URL before adding source aliases')
        for alias in args.source_aliases:
            origin(alias)
        configs[args.source_env].setdefault('aliases', []).extend(args.source_aliases)
    source = SourceClient(configs, args.source_env, verify=client.verify)
    if callable(getattr(source, 'get', None)):
        source.get = _timed_source_get(source.get)
    PERF.reset()
    RATE_LIMITS.reset()
    global MENTIONS
    from migration_mentions import MentionDirectory
    MENTIONS = MentionDirectory(Path(args.output_dir) / 'mention_user_map.json', getattr(client, 'base_url', '') or '')
    global _QUIET, _VERBOSE, _DETAIL_LOG
    _QUIET = bool(getattr(args, 'quiet', False)) and not getattr(args, 'debug', False)
    _VERBOSE = bool(getattr(args, 'verbose', False)) or bool(getattr(args, 'debug', False))
    if not _QUIET:
        _DETAIL_LOG = _DetailLog(directory / 'detail.log')
        if not _VERBOSE:
            print(f'[LOG] 행별 상세 로그: {directory / "detail.log"} (화면에는 경고/실패만 표시, --verbose 로 화면 출력)', flush=True)
    api = ApiStats()
    if _is_cloud_client(client):
        client.observe = api.record
    if hasattr(source, 'observe'):
        source.observe = api.record

    def check_access():
        if _is_cloud_client(client):
            client.check_access()

    journal = None
    perf_log = None
    try:
        if _DETAIL_LOG is not None:
            for line in getattr(args, '_auth_log', ()):
                _DETAIL_LOG.write(line)
        if not args.issue and args.real_run:
            journal = Checkpoints(Path(args.output_dir) / 'file_checkpoints.json', context)
        counts = {
            key: 0
            for key in (
                'SUCCEEDED',
                'SUCCEEDED_WITH_WARNINGS',
                'VERIFICATION_FAILED',
                'PREVIEW',
                'SKIPPED',
                'RESUMED',
                'FAILED',
            )
        }
        managers, registry_lock = {}, threading.Lock()
        active = set()
        reader = prefetcher = None
        projects = set(args.project.split(',')) if args.project else None
        selected, pending = 0, {}

        total = args.total
        if total is None:
            if args.issue:
                total = len(issue_rows)
            elif not batch and not args.no_count and Path(args.input).is_file():
                try:
                    total = count_export_rows(args.input, projects=projects, fields=args.fields) or None
                except Exception:
                    total = None

        progress_status(f'data.html → ADF | {args.issue or ("이슈별 색인 중" if batch else "파일 스트리밍 중")} | {"REAL-RUN" if args.real_run else "DRY-RUN"}')
        total_str = f'{total:,}건' if total else '미정'
        print(f'입력: {args.input} (대상: {total_str}) | Cloud: {client.base_url} | 결과: {directory}')
        if args.issue:
            print(f'[RETEST] {args.issue}: 전체 행 수 계산 없이 키 검색, 이전 완료 상태 무시')
        speed_tracker = RecentSpeedTracker(window_seconds=5.0)

        next_footer = 0.0
        next_perf_log = time.monotonic() + 60
        perf_workers = 1 if args.issue else args.workers
        # auto 모드: 실행 중 워커/프로세스 수를 주기적으로 조절 (auto_tune.py). 이슈 단위 일괄 처리에서만.
        tuner = None
        if getattr(args, 'auto_workers', False) and not args.issue:
            if batch:
                tuner = auto_tune.WorkerTuner(start=args.workers)
            else:
                print(f'[AUTO] --no-batch 모드에서는 워커 수 자동 조절을 지원하지 않아 {args.workers}개로 고정합니다.', flush=True)
        process_tuner = None
        next_tune_check = [0.0]
        memory_guard = auto_tune.MemoryGuard()

        def worker_capacity():
            """PERF 비율 계산용 워커 수 (auto 면 실행 동안의 평균)."""
            return tuner.average() if tuner is not None else perf_workers

        def current_workers():
            return tuner.limit if tuner is not None else perf_workers

        def footer(force=False):
            nonlocal next_footer, next_perf_log
            with registry_lock:
                now = time.monotonic()
                if not force and now < next_footer:
                    return
                next_footer = now + 0.5
                running = ', '.join(sorted(active)[:4]) or '대기'
                active_count = len(active)
            processed = sum(counts.values())
            elapsed = max(time.monotonic() - started, .001)
            recent_rate = speed_tracker.update(processed)
            effective_rate = recent_rate if recent_rate > 0 else (processed / elapsed if processed > 0 else 0.0)
            elapsed_str = format_duration(elapsed)

            lines = []
            # 1줄: 진행률 & 남은/경과 시간 (최근 5초 속도 기준 남은 시간 계산)
            if total and total > 0:
                pct = min(100.0, (processed / total) * 100)
                remaining = max(0, total - processed)
                if remaining == 0:
                    eta_str = '완료'
                elif recent_rate > 0.05:
                    eta_str = format_duration(remaining / recent_rate)
                elif processed >= 2 and (processed / elapsed) > 0.05:
                    eta_str = format_duration(remaining / (processed / elapsed))
                else:
                    eta_str = '계산 중...'
                bar = _make_progress_bar(pct, width=16)
                lines.append(f'ADF | [{bar}] 진행률 {pct:.1f}% ({processed:,}/{total:,}) | 예상 소요 시간: {eta_str} | 경과: {elapsed_str}')
            else:
                lines.append(f'ADF | 처리 {processed:,}건 | 경과: {elapsed_str}')

            # 2줄: 최근 5초 기준 실시간 속도 및 처리 상태별 건수
            speed_display = f'{effective_rate:.1f}건/s' if effective_rate > 0 else '계산 중...'
            line2_parts = [f'속도: {speed_display} (최근 5초 기준)']
            if args.real_run:
                line2_parts.append(f'성공 {counts["SUCCEEDED"]:,}')
                if counts['SUCCEEDED_WITH_WARNINGS']:
                    line2_parts.append(f'경고성공 {counts["SUCCEEDED_WITH_WARNINGS"]:,}')
                if counts['VERIFICATION_FAILED']:
                    line2_parts.append(f'검증실패 {counts["VERIFICATION_FAILED"]:,}')
                if counts['PREVIEW']:
                    line2_parts.append(f'미리보기 {counts["PREVIEW"]:,}')
            else:
                line2_parts.append(f'미리보기 {counts["PREVIEW"]:,}')
                if counts['SUCCEEDED']:
                    line2_parts.append(f'성공 {counts["SUCCEEDED"]:,}')
            line2_parts.extend([
                f'실패 {counts["FAILED"]:,}',
                f'스킵 {counts["SKIPPED"] + counts["RESUMED"]:,}',
            ])
            lines.append(' | '.join(line2_parts))

            # 3줄: 작업 시간 비중 (어디서 시간이 쓰이는지)
            lines.append(PERF.summary(elapsed, worker_capacity()))

            # 4줄: 활성 스레드 및 처리 중인 이슈 목록
            pool_now = cpu_offload.active_pool()
            limits = f'/{tuner.limit} 자동' if tuner is not None else ''
            processes_now = f' | 변환 프로세스 {pool_now.processes}개{" 자동" if process_tuner is not None else ""}' if pool_now is not None else ''
            lines.append(f'활성스레드({active_count}{limits}){processes_now}: {running}')

            if now >= next_perf_log:
                next_perf_log = now + 60
                if processed:
                    print(f'[{PERF.summary(elapsed, worker_capacity())}] 처리 {processed:,}건 | {effective_rate:.1f}건/s', flush=True)

            progress_status('\n'.join(lines))
        footer()

        def perf_state():
            """perf.jsonl snapshot: 진행 상황 (perf_log 스레드에서 호출)."""
            with registry_lock:
                active_count = len(active)
            processed = sum(counts.values())
            elapsed = max(time.monotonic() - started, .001)
            pool = cpu_offload.active_pool()
            return {'elapsed': round(elapsed, 1), 'processed': processed, 'total': total,
                    'done': processed - counts['RESUMED'], 'recent_rate': round(speed_tracker.current_rate, 3),
                    'counts': dict(counts), 'active': active_count, 'workers': current_workers(),
                    'processes': pool.processes if pool is not None else 0,
                    'cpu_pool': dict(pool.stats, broken=pool.broken) if pool is not None else None,
                    **({'children_rss_mb': pool.children_rss_mb()}
                       if pool is not None and pool.children_rss_mb() is not None else {}),
                    'bulk_read': dict(prefetcher.stats) if prefetcher is not None else None}

        if not getattr(args, 'no_perf_log', False):
            import perf_log as perf_log_module
            perf_log = perf_log_module.PerfLog(
                directory / perf_log_module.FILENAME, state=perf_state, perf=PERF,
                meta={'version': VERSION, 'mode': 'real-run' if args.real_run else 'dry-run', 'workers': perf_workers,
                      'processes': getattr(args, 'processes', None), 'batch': batch, 'input': str(args.input),
                      'bulk_read_size': getattr(args, 'bulk_read_size', None), 'issue': args.issue})
            print(f'[PERF-LOG] 성능 진단 로그: {directory / perf_log_module.FILENAME} '
                  f'(요약: python analyze_perf.py "{directory / perf_log_module.FILENAME}")', flush=True)

        def log_task(key, task_started, rows, results, rss_before=None):
            if perf_log is None:
                return
            parts = PERF.task_end()
            rss_after = perf_log_module.rss_mb()
            memory = {'rss': rss_after}
            if rss_before is not None and rss_after is not None:
                # 동시에 도는 다른 작업의 영향도 섞이지만, 큰 증가는 원인 이슈를 가리킨다.
                memory['rss_d'] = round(rss_after - rss_before, 1)
            actions = Counter(action.get('action') for result in results or []
                              for action in (result.get('attachments') or []) if isinstance(action, dict))
            perf_log.task(key, time.monotonic() - task_started, parts, rows=len(rows),
                          chars=sum(len(row.get('content') or '') for row in rows),
                          status=dict(Counter(result.get('status') for result in results or [])),
                          att=dict(actions) if actions else None,
                          thread=threading.current_thread().name.rsplit('_', 1)[-1], **memory)

        def task_rss():
            return perf_log_module.rss_mb() if perf_log is not None else None

        # 실행 간 캐시: 완료 기록(원본 내용 기준) + Cloud 첨부 미디어 UUID/SHA-256. 결과 폴더 상위에 하나로 유지된다.
        done_cache = None
        skip_done = False
        if not args.issue and not getattr(args, 'no_cache', False):
            import migration_cache
            done_cache = migration_cache.MigrationCache(Path(args.output_dir) / migration_cache.FILENAME,
                                                        migration_cache.converter_version(VERSION))
            migration_cache.ACTIVE = done_cache
            skip_done = batch and not getattr(args, 'retry_all', False)
            done_count, kv_count = done_cache.counts()
            print(f'[CACHE] {Path(args.output_dir) / migration_cache.FILENAME} | 완료 기록 {done_count:,}건 · 첨부 정보 {kv_count:,}건'
                  + (' | 원본 내용이 같고 이전에 성공한 항목은 Cloud 조회 없이 건너뜀' if skip_done else
                     ' | 전체 다시 처리: 건너뛰지 않고 기록만 갱신'), flush=True)

        def done_key(target, row):
            field_id = row.get('field_id') or ''
            target_field = 'comment' if field_id == 'comment' else mapping.get(field_id, field_id)
            return done_cache.done_key(client.base_url, args.target_issue or target, field_id, target_field,
                                       row.get('comment_id'), row.get('content'))

        def cached_result(target, row):
            return {'issue': args.target_issue or target, 'field': row.get('field_id'),
                    'field_name': row.get('field_name', ''), 'status': 'RESUMED',
                    'reason': '원본 내용 변경 없음 · 이전 실행에서 성공 (캐시, Cloud 조회 생략)'}

        def autotune_tick():
            """메인(작업 분배) 스레드에서 수시로 호출. 판단 주기가 되면 워커/프로세스 수를 조절한다."""
            if tuner is None and process_tuner is None:
                return
            now = time.monotonic()
            if now < next_tune_check[0]:
                return
            next_tune_check[0] = now + 5
            if not ((tuner is not None and tuner.due()) or
                    (process_tuner is not None and now - process_tuner.window_start >= process_tuner.interval)):
                return
            import perf_log as perf_metrics
            avail = (perf_metrics.system_memory() or {}).get('avail_mb')
            if tuner is not None:
                decision = tuner.adjust(PERF.throttled, avail)
                if decision is not None:
                    old, new, reason, rate = decision
                    if new != old:
                        print(f'[AUTO] 워커 {old} → {new} | {reason} | 직전 구간 {rate:.2f}건/s'
                              + (f' | PC 여유 메모리 {avail:,}MB' if avail is not None else ''), flush=True)
                    if perf_log is not None:
                        perf_log.write({'type': 'tune', 'target': 'workers', 'old': old, 'new': new,
                                        'reason': reason, 'rate': round(rate, 3), 'avail_mb': avail})
            if process_tuner is not None:
                decision = process_tuner.adjust(avail)
                if decision is not None:
                    old, new, reason, utilization, queue_ratio = decision
                    if new != old:
                        print(f'[AUTO] 변환 프로세스 {old} → {new} | {reason}', flush=True)
                    if perf_log is not None:
                        perf_log.write({'type': 'tune', 'target': 'processes', 'old': old, 'new': new, 'reason': reason,
                                        'utilization': round(utilization, 3), 'queue_ratio': round(queue_ratio, 3),
                                        'avail_mb': avail})
            footer(force=True)

        with (directory / 'results.jsonl').open('a', encoding='utf-8') as report:
            def record(identity, result):
                status = result['status']
                counts[status] = counts.get(status, 0) + 1
                report.write(json.dumps(result, ensure_ascii=False) + '\n')
                report.flush()
                if journal is not None:
                    if status in ('SUCCEEDED', 'SUCCEEDED_WITH_WARNINGS', 'SKIPPED', 'FAILED'):
                        journal.record(identity, status)
                    elif status == 'VERIFICATION_FAILED':
                        # Never mark VERIFICATION_FAILED as completed in checkpoints.
                        journal.clear_key(identity)
                important = status in ('FAILED', 'VERIFICATION_FAILED', 'SUCCEEDED_WITH_WARNINGS')
                if not _QUIET or important:
                    display_field = result.get('field_name') or result.get('field', '')
                    line = f'[{status}] {result["issue"]}:{display_field} | 표 {result.get("tables", 0)} | {result.get("reason", "")}'
                    if important or _DETAIL_LOG is None or _VERBOSE:
                        print(line)
                    else:
                        _DETAIL_LOG.write(line)
                footer()
                if sum(counts.values()) % 500 == 0:
                    gc.collect()

            def worker(row):
                key = args.target_issue or row['issue_key'].upper()
                api.context.issue = key
                label = f'{key}:{row.get("field_name") or row["field_id"]}'
                with registry_lock:
                    active.add(label)
                footer()
                task_started, result, rss_before = time.monotonic(), None, task_rss()
                PERF.task_begin()
                try:
                    result = process_export_row(row, args, client, source, directory, mapping, managers, registry_lock, active)
                except Exception as error:
                    result = _row_failure_result(row, error, args, client, mapping)
                finally:
                    log_task(label, task_started, [row], [result] if result else [], rss_before)
                    row['content'] = None
                    with registry_lock:
                        active.discard(label)
                    footer()
                return result

            def run_streaming(admit, row_identity, worker_count):
                """--no-batch: one PUT per field row (previous behaviour)."""
                # One submitted future per issue. Other fields wait in input order
                # without occupying threads that can process independent issues.
                waiting = {}
                executor = ThreadPoolExecutor(max_workers=worker_count)

                def submit(key, row, identity):
                    pending[executor.submit(worker, row)] = (key, identity)

                def drain(done, *, stopping=False):
                    for future in done:
                        key, identity = pending.pop(future)
                        record(identity, future.result())
                        if not stopping:
                            check_access()
                            if waiting[key]:
                                row, identity = waiting[key].popleft()
                                submit(key, row, identity)
                            else:
                                del waiting[key]

                try:
                    for row in (issue_rows if issue_rows is not None else read_export(args.input)):
                        check_access()
                        target = admit(row)
                        if target is None:
                            continue
                        identity = row_identity(row)
                        if target in waiting:
                            waiting[target].append((row, identity))
                        else:
                            waiting[target] = deque()
                            submit(target, row, identity)
                        if len(pending) + sum(map(len, waiting.values())) >= worker_count * 2:
                            done, _ = wait(pending, return_when=FIRST_COMPLETED)
                            drain(done)
                    while pending:
                        done, _ = wait(pending, return_when=FIRST_COMPLETED)
                        drain(done)
                except BaseException:
                    # Cancel queued rows before waiting; running rows must finish so
                    # their Cloud writes can still be recorded before the error exits.
                    waiting.clear()
                    for future in pending:
                        future.cancel()
                    executor.shutdown(wait=True, cancel_futures=True)
                    drain([future for future in pending if not future.cancelled()], stopping=True)
                    raise
                finally:
                    executor.shutdown(wait=True, cancel_futures=True)

            def group_worker(target, items, position):
                api.context.issue = target
                task_started, results, rss_before = time.monotonic(), None, task_rss()
                PERF.task_begin()
                bulk = prefetcher.get(position, target) if prefetcher is not None else None
                if issue_rows is not None:
                    rows = items
                else:
                    rows = _timed('입력 파일 읽기', lambda: [reader.read(offset) for offset in items])
                # '<issue>:' prefix keeps this issue's AttachmentMigrator from being
                # evicted while its fields are still being processed.
                # 이전 실행에서 같은 원본 내용으로 성공한 행은 Cloud 에 묻지 않고 건너뛴다 (migration_cache).
                done_keys = {id(row): done_key(target, row) for row in rows} if done_cache is not None else {}
                skipped = [(row_identity(row), cached_result(target, row)) for row in rows
                           if skip_done and done_cache.is_done(done_keys[id(row)])] if done_cache is not None else []
                if skipped:
                    done_cache.stats['skipped'] += len(skipped)
                    skipped_ids = {identity for identity, _ in skipped}
                    for row in rows:
                        if row_identity(row) in skipped_ids:
                            row['content'] = None
                    rows = [row for row in rows if row_identity(row) not in skipped_ids]
                    if not rows:
                        PERF.task_end()
                        return skipped
                label = f'{target}:{len(rows)}필드'
                with registry_lock:
                    active.add(label)
                footer()
                try:
                    results = process_issue_group(rows, args, client, source, directory, mapping,
                                                  managers, registry_lock, active, bulk_fields=bulk)
                    if done_cache is not None and args.real_run:
                        for row, result in zip(rows, results):
                            if result.get('status') in ('SUCCEEDED', 'SUCCEEDED_WITH_WARNINGS'):
                                done_cache.mark_done(done_keys[id(row)], result['status'])
                            else:
                                done_cache.forget(done_keys[id(row)])
                    return skipped + [(row_identity(row), result) for row, result in zip(rows, results)]
                finally:
                    log_task(target, task_started, rows, results, rss_before)
                    for row in rows:
                        row['content'] = None
                    with registry_lock:
                        active.discard(label)
                    footer()

            def run_batched(admit, row_identity, worker_count):
                """Index rows by target issue, then process each issue with one GET + one PUT."""
                nonlocal total, reader, prefetcher
                index_started = time.monotonic()
                has_date_filter = bool(getattr(args, 'created_from', None) or getattr(args, 'created_until', None))
                groups = {}
                group_targets = {}
                need_created_targets = set()
                stored = 0
                for row in (issue_rows if issue_rows is not None else index_export(args.input)):
                    target = admit(row)
                    if target is None:
                        continue
                    groups.setdefault(target, []).append(row if issue_rows is not None else row['offset'])
                    field_id = row.get('field_id') or ''
                    if field_id != 'comment' and FIELD_ID.fullmatch(field_id):
                        targets = group_targets.setdefault(target, [])
                        target_field = mapping.get(field_id, field_id)
                        if target_field not in targets:
                            targets.append(target_field)
                    if has_date_filter and not row.get('created'):
                        need_created_targets.add(target)
                    stored += 1
                    if issue_rows is None and stored % 20000 == 0:
                        progress_status(f'ADF | 이슈별 색인 중: 대상 행 {stored:,}건 / 이슈 {len(groups):,}개')
                if total is None and issue_rows is None:
                    total = selected or None
                multi = sum(1 for items in groups.values() if len(items) > 1)
                print(f'[INDEX] 이슈 {len(groups):,}개 / 처리 대상 행 {stored:,}건 (다중 필드 이슈 {multi:,}개, '
                      f'이전 완료 {counts["RESUMED"]:,}건) | 색인 {format_duration(time.monotonic() - index_started)}', flush=True)
                if not groups:
                    return
                if issue_rows is None:
                    reader = ExportRowReader(args.input)
                    need_bulk_prefetch = bool(group_targets or need_created_targets)
                    if need_bulk_prefetch and not getattr(args, 'no_bulk_read', False) and _is_cloud_client(client):
                        extra_fields = (['attachment'] if group_targets else []) + (['created'] if has_date_filter else [])
                        search_threads, lookahead = prefetch_plan(tuner.maximum if tuner is not None else worker_count,
                                                                  getattr(args, 'bulk_read_size', 50))
                        prefetcher = BulkFieldPrefetcher(
                            client, [(key, group_targets.get(key, [])) for key in groups],
                            getattr(args, 'bulk_read_size', 50),
                            extra_fields,
                            workers=search_threads, lookahead=lookahead)
                        print(f'[BULK-READ] 현재 Cloud 값 대량 조회 사용: 요청당 이슈 {prefetcher.chunk_size}개 '
                              f'(예상 검색 {-(-len(groups) // prefetcher.chunk_size):,}회, 검색 스레드 {search_threads}개, '
                              f'{lookahead}묶음 미리 읽기)', flush=True)
                group_targets.clear()
                # auto: 스레드는 최대치만큼 만들어 두고, 동시에 넣는 작업 수(tuner.limit)로 워커 수를 조절한다.
                executor = ThreadPoolExecutor(max_workers=tuner.maximum if tuner is not None else worker_count)
                pending_groups = {}

                def in_flight_limit():
                    # 고정 모드: 워커×2 (대기열 포함). auto: 정확히 limit 개만 실행 (대기열 없음).
                    return tuner.limit if tuner is not None else worker_count * 2

                def drain(done):
                    for future in done:
                        pending_groups.pop(future)
                        results = future.result()
                        if tuner is not None:
                            tuner.record_rows(len(results))
                        for identity, result in results:
                            record(identity, result)

                def wait_some():
                    done, _ = wait(pending_groups, timeout=2 if tuner is not None or process_tuner is not None else None,
                                   return_when=FIRST_COMPLETED)
                    drain(done)
                    check_access()
                    autotune_tick()

                def wait_for_memory():
                    # PC 여유 메모리가 바닥나면 윈도우가 모든 프로세스를 디스크로 밀어내 처리 전체가 멈춘다
                    # (실측: 30초 만에 여유 5GB → 0MB, 이후 수 분간 0건/s). 그 전에 새 작업 투입을 멈추고 기다린다.
                    if not memory_guard.low():
                        return
                    started_pause = time.monotonic()
                    print(f'[MEMORY] PC 여유 메모리 {memory_guard.avail_mb}MB → 새 작업 투입을 잠시 멈춥니다 '
                          f'({memory_guard.resume_mb}MB 이상 회복되면 재개)', flush=True)
                    while memory_guard.low():
                        if pending_groups:
                            done, _ = wait(pending_groups, timeout=2, return_when=FIRST_COMPLETED)
                            drain(done)
                        else:
                            gc.collect()
                            time.sleep(2)
                    paused = time.monotonic() - started_pause
                    PERF.add('메모리 부족 대기(투입 중지)', paused)
                    print(f'[MEMORY] 여유 메모리 {memory_guard.avail_mb}MB 회복 → 재개 ({paused:.0f}초 대기)', flush=True)
                    if perf_log is not None:
                        perf_log.write({'type': 'memory_pause', 'seconds': round(paused, 1), 'avail_mb': memory_guard.avail_mb})

                try:
                    for position, (target, items) in enumerate(groups.items()):
                        check_access()
                        if prefetcher is not None:
                            prefetcher.ensure(position)
                        wait_for_memory()
                        pending_groups[executor.submit(group_worker, target, items, position)] = target
                        while len(pending_groups) >= in_flight_limit():
                            wait_some()
                    groups.clear()
                    while pending_groups:
                        wait_some()
                except BaseException:
                    # Cancel queued issues; running issues finish so their Cloud
                    # writes are still recorded before the error exits.
                    for future in pending_groups:
                        future.cancel()
                    executor.shutdown(wait=True, cancel_futures=True)
                    drain([future for future in list(pending_groups) if not future.cancelled()])
                    raise
                finally:
                    executor.shutdown(wait=True, cancel_futures=True)
                    if prefetcher is not None:
                        prefetcher.close()
                        stats = prefetcher.stats
                        print(f'[BULK-READ] 검색 {stats["search_calls"]:,}회 | 사용 {stats["hit"]:,}개 이슈 | '
                              f'이슈 GET 대체 실패 {stats["miss"]:,}개', flush=True)

            def row_identity(row):
                return f'{row["issue_key"].upper()}:{row["field_id"]}:{row["offset"]}'

            def admit(row):
                """Apply input filters/resume. Returns the target issue key, or None."""
                nonlocal selected
                key = row['issue_key'].upper()
                if not ISSUE_KEY.fullmatch(key):
                    raise ValueError('Invalid issue key in input export')
                if projects and row.get('project_key', '').upper() not in projects:
                    return None
                if args.fields and row['field_id'] not in args.fields:
                    return None
                selected += 1
                identity = row_identity(row)
                status = row.get('migration_status', '').strip().lower()
                retry_all = getattr(args, 'retry_all', False)
                resumed = not args.issue and not retry_all and (
                    status.startswith('success') or
                    (status.startswith('skipped') and not args.retry_skipped) or
                    (journal is not None and journal.should_resume(identity, retry_skipped=args.retry_skipped)))
                if resumed:
                    record(identity, {'issue': key, 'field': row['field_id'], 'status': 'RESUMED',
                                      'reason': 'Previous export/checkpoint state'})
                    return None
                return args.target_issue or key

            worker_count = 1 if args.issue else args.workers
            plan_workers = tuner.maximum if tuner is not None else worker_count
            pool = cpu_offload.start(cpu_offload.plan_processes(getattr(args, 'processes', None), plan_workers))
            print(f'[CPU-POOL] {cpu_offload.describe(pool)}', flush=True)
            if pool is not None and getattr(args, 'processes', None) is None and not args.issue and batch:
                process_tuner = auto_tune.ProcessTuner(pool)
            if tuner is not None or process_tuner is not None:
                print(f'[AUTO] 자동 조절: 워커 {f"{tuner.limit}개에서 시작 ({tuner.minimum}~{tuner.maximum})" if tuner else "고정"}'
                      f' | 변환 프로세스 {f"{pool.processes}개에서 시작 (1~{process_tuner.maximum})" if process_tuner else "고정"}'
                      f' | {int(auto_tune.AUTO_INTERVAL)}초마다 판단', flush=True)
            if batch:
                run_batched(admit, row_identity, worker_count)
            else:
                run_streaming(admit, row_identity, worker_count)
            if not selected:
                record('not-found', {'issue': args.issue or '-', 'status': 'FAILED',
                                    'reason': 'No matching issue/field rows in input export'})

        check_access()
        elapsed = max(time.monotonic() - started, 0.001)
        footer(force=True)
        save_json(directory / 'summary.json', {
            'input': args.input, 'mode': 'real-run' if args.real_run else 'dry-run',
            'counts': counts, 'elapsed_seconds': round(elapsed, 2), 'api': api.counts})
        api.report()
        print(f'[{PERF.summary(elapsed, worker_capacity())}]', flush=True)
        rate_line = RATE_LIMITS.summary_line()
        if rate_line:
            save_json(directory / 'ratelimit.json', RATE_LIMITS.snapshot())
            print(f'[{rate_line}] 상세(Atlassian 문의용 trace ID 포함): {directory / "ratelimit.json"}', flush=True)
        print(f'완료: {counts} | 소요 시간: {format_duration(elapsed)} | 결과: {directory}')
        return 1 if (counts['FAILED'] or counts['VERIFICATION_FAILED']) else 0
    except JiraAccessError:
        save_json(directory / 'summary.json', {
            'input': args.input, 'mode': 'real-run' if args.real_run else 'dry-run',
            'counts': counts, 'aborted': True, 'api': api.counts,
            'elapsed_seconds': round(time.monotonic() - started, 2)})
        api.report()
        raise
    finally:
        if _is_cloud_client(client):
            client.observe = None
        try:
            saved = MENTIONS.save() if MENTIONS is not None else None
            if saved:
                print(f'[MENTION] 새로 알아낸 사용자 {MENTIONS.learned:,}명 → {saved} (다음 실행에서 재사용)', flush=True)
        except Exception as error:
            print(f'[MENTION] 사용자 매핑 저장 실패: {error}', flush=True)
        try:
            import migration_cache
            cache, migration_cache.ACTIVE = migration_cache.ACTIVE, None
            if cache is not None:
                print(f'[CACHE] 이번 실행: 건너뜀 {cache.stats["skipped"]:,}건 · 완료 기록 {cache.stats["marked"]:,}건 · '
                      f'첨부 정보 재사용 {cache.stats["kv_hit"]:,}회', flush=True)
                cache.close()
        except Exception:
            pass
        if _DETAIL_LOG is not None:
            _DETAIL_LOG.close()
            _DETAIL_LOG = None
        if perf_log is not None:
            try:
                perf_log.close()
            except Exception:
                pass
        pool = cpu_offload.stop()
        if pool is not None:
            print(cpu_offload.summary(pool), flush=True)
        try:
            if reader is not None:
                reader.close()
        except Exception:
            pass
        try:
            if journal is not None:
                journal.close()
        finally:
            # Older deployed SourceClient versions use requests directly and
            # have no owned session/close method. Do not fail a completed run
            # merely because that module has not been upgraded yet.
            close_source = getattr(source, 'close', None)
            if callable(close_source):
                close_source()


def rerun_command(parser, args):
    """대화형으로 고른 설정과 같은 한 줄 명령 (대상 환경·실행 모드는 항상 명시)."""
    if getattr(args, 'auto_workers', False):
        import copy
        args = copy.copy(args)
        args.workers = 'auto'
    return cli_prompt.rerun_command(parser, args, 'convert_adf.py', always=('env',))


def _account_tag(identity):
    # Stable identifier for comparing runs without logging names or email addresses.
    return hashlib.sha256(str(identity).encode('utf-8')).hexdigest()[:12]


def _is_comments_only_export(args) -> bool:
    """Return True when the current run targets comment rows only (no DC attachment downloads needed)."""
    if getattr(args, 'fields', None) == ['comment']:
        return True
    cached = getattr(args, '_single_issue_rows', None)
    if isinstance(cached, list) and cached:
        return all(row.get('field_id') == 'comment' for row in cached)
    input_path = Path(getattr(args, 'input', '') or '')
    if not input_path.is_file() or input_path.stat().st_size == 0:
        return False
    try:
        from export_data import index_export
        saw_comment = False
        projects = set(args.project.split(',')) if getattr(args, 'project', None) else None
        fields = set(args.fields) if getattr(args, 'fields', None) else None
        for row in index_export(input_path):
            if projects and str(row.get('project_key') or '').upper() not in projects:
                continue
            fid = row.get('field_id') or ''
            if fields and fid not in fields:
                continue
            if fid != 'comment':
                return False
            saw_comment = True
        return saw_comment
    except Exception:
        return False


def check_accounts(args, client):
    from migration_attachments import SourceClient, source_configs

    args._auth_log = []

    def log(message):
        args._auth_log.append(message)
        print(message, flush=True)

    response = client.request('GET', '/rest/api/3/myself', allow_redirects=False)
    try:
        try:
            user = response.json() if response.status_code == 200 else None
        except ValueError:
            raise JiraAccessError('[CLOUD] 계정 인증 응답이 JSON 형식이 아닙니다.') from None
        if not isinstance(user, dict) or not user.get('accountId'):
            raise JiraAccessError('[CLOUD] 계정 인증 응답이 올바르지 않습니다.')
    finally:
        response.close()
    client.account_id = user['accountId']
    log(f'[AUTH][CLOUD][{args.env}] account={_account_tag(user["accountId"])} method=API_TOKEN OK')

    configs = source_configs()
    cfg = configs.get(args.source_env)
    prefix = f'[AUTH][DC][{args.source_env}]'
    cached_rows = getattr(args, '_single_issue_rows', None)
    if getattr(args, 'fields', None) == ['comment'] or (
            isinstance(cached_rows, list) and cached_rows and all(r.get('field_id') == 'comment' for r in cached_rows)):
        log(f'{prefix} 댓글 전용 실행 (첨부파일 다운로드 생략 → DC 인증 확인 생략)')
        return
    if not cfg or not cfg.get('candidates'):
        log(f'{prefix} URL 또는 인증 정보 미설정. DC 다운로드가 필요한 항목은 처리할 수 없습니다.')
        return
    dc = SourceClient(configs, args.source_env, verify=client.verify)
    try:
        response = dc.get(cfg['url'] + '/rest/api/2/myself')
        try:
            user = response.json()
            identity = (user.get('key') or user.get('name')) if isinstance(user, dict) else None
            if not identity:
                raise JiraAccessError('계정 식별자가 없습니다.')
        finally:
            response.close()
        log(f'{prefix} account={_account_tag(identity)} method={dc.last_method} OK')
    except (RuntimeError, ValueError, OSError) as error:
        reason = str(error) if isinstance(error, JiraAccessError) else type(error).__name__
        message = f'{prefix} 인증 확인 실패 ({reason})'
        if args.real_run:
            if _is_comments_only_export(args):
                log(message + ' | 댓글 전용 입력이므로 DC 다운로드 없이 계속합니다.')
                return
            raise JiraAccessError(message, getattr(error, 'status_code', None)) from None
        log(message + ' | 미리보기만 계속합니다.')
    finally:
        dc.close()


def confirm_interactive_run(args, client):
    print('\n[실행 환경 요약]')
    print(f'  Cloud: {args.env} | URL: {client.base_url}')
    print(f'  입력: {args.input} | 범위: {args.issue or args.project or "파일 전체"}')
    print(f'  대상 이슈: {args.target_issue or "원본과 동일"} | 원본 Jira: {args.source_env}')
    print(f'  필드: {", ".join(args.fields) if args.fields else "전체"} | 매핑: {args.field_map or "기본 매핑"}')
    print(f'  매핑 누락 커스텀 필드의 동일 ID 사용 허용: {args.allow_same_field_ids}')
    print(f'  최적화: 이슈 단위 일괄 처리={not getattr(args, "no_batch", False)} | 대량 조회={not (getattr(args, "no_batch", False) or getattr(args, "no_bulk_read", False))} | 동일 값 PUT 생략={not getattr(args, "force_write", False)} | PUT 응답 검증={not getattr(args, "verify_get", False)} | 상세 로그 생략={getattr(args, "quiet", False)}')
    auto_workers = getattr(args, 'auto_workers', False)
    print(f'  {cpu_offload.describe_plan(getattr(args, "processes", None), 1 if args.issue else args.workers, adaptive=not args.issue)}')
    workers_label = (f'자동 조절 ({args.workers}개에서 시작, {auto_tune.AUTO_MIN_WORKERS}~{auto_tune.AUTO_MAX_WORKERS})'
                     if auto_workers else args.workers)
    print(f'  워커: {workers_label} | SKIPPED 재평가: {args.retry_skipped} | 전체 재처리: {getattr(args, "retry_all", False)} | 생성일: {_format_created_filter(getattr(args, "created_from", None), getattr(args, "created_until", None))} | 결과: {args.output_dir}')
    print(f'  SSL 검증: {client.verify} | 실행: {"실제 반영" if args.real_run else "미리보기"}')
    check_accounts(args, client)
    try:
        answer = prompt_value('진짜 진행할까요? [y/n, 기본 n]: ', 'n',
                              lambda value: value.lower() in ('y', 'n'))
    except (EOFError, KeyboardInterrupt):
        answer = 'n'
    if answer.lower() != 'y':
        print('취소했습니다. 변환 및 첨부파일 이전은 시작하지 않았습니다.')
        return False
    return True


def main(argv=None):
    parser = build_parser()
    try:
        interactive = cli_prompt.is_interactive(argv)
        if interactive:
            args = interactive_args(parser)
        else:
            args = parser.parse_args(argv)
    except (EOFError, KeyboardInterrupt):
        print('\n설정 입력을 취소했습니다. Cloud 요청은 수행하지 않았습니다.', file=sys.stderr)
        return cli_prompt.CANCELLED_EXIT
    args = normalize_args(args, parser)
    if interactive:
        cli_prompt.print_rerun_command(rerun_command(parser, args))
    try:
        issue_rows = None
        if len(getattr(args, 'issues', None) or []) > 1:
            issue_rows = collect_issue_rows(args)
            missing = [key for key, rows in issue_rows.items() if not rows]
            print(f'[여러 건] {len(args.issues)}개 이슈 | {args.env} | {"실제 반영" if args.real_run else "미리보기"} | '
                  f'대상 {sum(len(rows) for rows in issue_rows.values())}개 필드 행')
            for key, rows in issue_rows.items():
                print(f'  {key}: {len(rows)}개 행' if rows else f'  {key}: {args.input}에 없음 (또는 선택한 필드 없음) → 건너뜀')
            if len(missing) == len(issue_rows):
                raise ValueError('지정한 이슈가 입력 파일에 하나도 없습니다. Cloud 요청은 수행하지 않았습니다.')
        elif args.issue:
            rows = single_issue_rows(args)
            print(f'[단건] {args.issue} | {args.env} | {"실제 반영" if args.real_run else "미리보기"} | 대상 {len(rows)}개 필드 행')
        load_environment()
        url, auth = cloud_config(args.env)
        # Fail before HTTP requests when the Markdown parser is unavailable.
        from markdown_it import MarkdownIt  # noqa: F401
        from bs4 import BeautifulSoup  # noqa: F401
        import requests  # noqa: F401
        # 사내 프록시/인증서 문제로 기본은 Cloud·원본 Jira(SourceClient는 client.verify를 따름)
        # 모두 인증서 검증을 생략한다. --ca-bundle 을 준 경우에만 그 CA 로 검증한다.
        verify = ssl_verification(args)
        if verify is False:
            import urllib3
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
            print('[SSL] 인증서 검증 생략 (기본값): 서버 인증서와 호스트 이름을 검증하지 않습니다.', file=sys.stderr)
        else:
            print(f'[SSL] CA 번들로 인증서 검증: {verify}', file=sys.stderr)
        client = CloudClient(url, auth, verify=verify)
        try:
            if args.real_run and (args.auto_admin_projects or args.admin_projects):
                client.auto_admin_projects = args.auto_admin_projects
                if args.admin_projects:
                    client.admin_projects = set(args.admin_projects.split(','))
                scope = args.admin_projects or '대상 이슈 키에서 프로젝트 자동 추출'
                print(f'[CLOUD][ROLE] 조회 404 및 Browse Projects 권한 부재 시 실행 계정을 '
                      f'Administrators에 추가 (실행 후 유지) | {scope}')
            if interactive:
                if not confirm_interactive_run(args, client):
                    return 0
            else:
                check_accounts(args, client)
            if issue_rows is not None:
                return run_issue_list(args, client, issue_rows)
            return run_file_conversion(args, client)
        finally:
            client.close()
    except ImportError as error:
        module = getattr(error, 'name', None) or '알 수 없음'
        packages = {'markdown_it': 'markdown-it-py', 'bs4': 'beautifulsoup4', 'requests': 'requests'}
        package = packages.get(module.split('.')[0])
        print(f'모듈 로딩 실패: {error}', file=sys.stderr)
        print(f'실행 Python: {sys.executable}', file=sys.stderr)
        if package:
            requirements = Path(__file__).resolve().parent / 'requirements-adf.txt'
            print(f'의존성 설치 필요: {package} (모듈: {module})', file=sys.stderr)
            print(f'{shlex.quote(sys.executable)} -m pip install -r {shlex.quote(str(requirements))}', file=sys.stderr)
        else:
            print('누락 모듈을 확인하세요. export_data.py, migration_content.py, '
                  'migration_attachments.py, markdown_adf.py, cli_prompt.py도 같은 폴더에 배포해야 합니다.', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('\n작업을 중단했습니다. 완료 기록과 원본 JSON을 확인하세요.', file=sys.stderr)
        return 130
    except (ValueError, RuntimeError, OSError) as error:
        print(f'변환 중단: {error}', file=sys.stderr)
        return 1
    except Exception as error:
        print(f'변환 중단: {type(error).__name__}', file=sys.stderr)
        # Keep full diagnostic details locally; requests errors may include
        # source URLs or field contents that should not be printed to terminals.
        error_path = Path(args.output_dir) / ('error_' + uuid.uuid4().hex + '.json')
        try:
            save_json(error_path, {'type': type(error).__name__, 'message': str(error),
                                  'traceback': traceback.format_exc(), 'python': sys.executable,
                                  'modules': {name: getattr(sys.modules.get(name), '__file__', None)
                                              for name in ('convert_adf', 'migration_attachments',
                                                           'migration_content', 'export_data')}})
            print(f'상세 오류 로그: {error_path.resolve()}', file=sys.stderr)
        except OSError:
            print('상세 오류 로그를 저장하지 못했습니다. 결과 폴더의 쓰기 권한/여유 공간을 확인하세요.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
