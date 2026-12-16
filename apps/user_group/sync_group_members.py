#!/usr/bin/env python3
"""Sync Jira DC group members (matched by email) to identical Jira Cloud groups.

Usage examples:
  python3 sync_group_members.py "group-a, group-b, group-c"
  python3 sync_group_members.py --source-env OPS --cloud-env SANDBOX "group-a, group-b" --dry-run
  python3 sync_group_members.py --groups "group-a, group-b" --create-group
"""

import argparse
import base64
import csv
from datetime import datetime
import json
import os
from pathlib import Path
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


# ---------------------------------------------------------------------------
# Environment loading (compatible with jeditor/convert_adf.py)
# ---------------------------------------------------------------------------

def load_environment(env_file=None):
    """Read the literal env format without expanding secrets."""
    candidates = []
    if env_file:
        candidates.append(Path(env_file).expanduser())
    else:
        script_dir = Path(__file__).resolve().parent
        candidates.extend([
            Path('env'),
            Path('../../env'),
            script_dir / 'env',
            script_dir.parent.parent / 'env',
        ])

    for path in candidates:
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
        return path
    return None


def _clean_env(val):
    return (val or '').strip().strip('"').strip("'")


def dc_config(environment):
    """Build Jira DC URL and auth candidates (PAT -> Basic) from env."""
    env_name = environment.upper()
    prefix = f'JIRA_DC_{env_name}'
    url = _clean_env(os.environ.get(prefix + '_URL') or os.environ.get('JIRA_DC_URL')).rstrip('/')
    if not url:
        raise ValueError(f'Jira DC URL is not configured ({prefix}_URL)')

    token = _clean_env(
        os.environ.get(prefix + '_API_TOKEN')
        or os.environ.get(prefix + '_TOKEN')
        or os.environ.get('JIRA_DC_API_TOKEN')
    )
    user = _clean_env(
        os.environ.get(prefix + '_USER')
        or os.environ.get(prefix + '_USERNAME')
        or os.environ.get(prefix + '_ID')
        or os.environ.get(prefix + '_EMAIL')
        or os.environ.get('JIRA_DC_USERNAME')
    )
    password = _clean_env(
        os.environ.get(prefix + '_PASSWORD')
        or os.environ.get(prefix + '_PW')
        or os.environ.get(prefix + '_PASS')
        or os.environ.get('JIRA_DC_PASSWORD')
    )

    candidates = []
    if token:
        candidates.append({
            'label': 'PAT',
            'headers': {'Authorization': f'Bearer {token}'},
        })
    if user and password:
        b64 = base64.b64encode(f'{user}:{password}'.encode('utf-8')).decode('ascii')
        candidates.append({
            'label': 'Basic',
            'headers': {'Authorization': f'Basic {b64}'},
        })

    if not candidates:
        raise ValueError(f'Set {prefix}_API_TOKEN or {prefix}_USERNAME/{prefix}_PASSWORD')

    return url, candidates


def cloud_config(environment):
    """Build Jira Cloud URL and Basic auth header from env (same as convert_adf.py)."""
    env_name = environment.upper()
    prefixes = (
        ['JIRA_CLOUD_SANDBOX', 'JIRA_CLOUD_STG', 'JIRA_CLOUD']
        if env_name == 'SANDBOX'
        else ['JIRA_CLOUD_OPS', 'JIRA_CLOUD']
    )
    prefix = next((p for p in prefixes if _clean_env(os.environ.get(p + '_URL'))), None)
    if prefix is None:
        raise ValueError(f'Jira Cloud URL is not configured for {environment}')

    url = _clean_env(os.environ.get(prefix + '_URL')).rstrip('/')
    email = _clean_env(os.environ.get(prefix + '_ADMIN_EMAIL'))
    token = _clean_env(os.environ.get(prefix + '_API_TOKEN'))
    if not all((url, email, token)):
        raise ValueError(f'Set {prefix}_URL, {prefix}_ADMIN_EMAIL, {prefix}_API_TOKEN')

    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != 'https' or not parsed.netloc:
        raise ValueError(f'Jira Cloud URL must be a valid HTTPS URL: {url}')

    b64 = base64.b64encode(f'{email}:{token}'.encode('utf-8')).decode('ascii')
    return url, {'Authorization': f'Basic {b64}'}


def build_ssl_context(ca_bundle=None):
    """Default: SSL verification disabled (internal proxy/cert). Use --ca-bundle to enable."""
    if ca_bundle:
        ca_path = Path(ca_bundle).expanduser()
        if not ca_path.is_file():
            raise ValueError(f'CA bundle file not found: {ca_bundle}')
        return ssl.create_default_context(cafile=str(ca_path))
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


# ---------------------------------------------------------------------------
# HTTP Client with retry & rate-limit handling
# ---------------------------------------------------------------------------

class HttpError(Exception):
    def __init__(self, status, body, url):
        self.status = status
        self.body = body
        self.url = url
        super().__init__(f'HTTP {status} for {url}: {body[:300]}')


class RestClient:
    def __init__(self, base_url, auth_headers, ssl_context, timeout=30, max_retries=5):
        self.base_url = base_url.rstrip('/')
        self.auth_headers = dict(auth_headers)
        self.ssl_context = ssl_context
        self.timeout = timeout
        self.max_retries = max_retries

    def request(self, method, path, params=None, json_body=None):
        url = self.base_url + path
        if params:
            query = urllib.parse.urlencode(params, doseq=True)
            url = f'{url}?{query}'

        headers = {
            'Accept': 'application/json',
            **self.auth_headers,
        }
        data = None
        if json_body is not None:
            headers['Content-Type'] = 'application/json'
            data = json.dumps(json_body).encode('utf-8')

        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, context=self.ssl_context, timeout=self.timeout) as resp:
                    raw = resp.read().decode('utf-8', errors='replace')
                    if not raw.strip():
                        return resp.status, None
                    try:
                        return resp.status, json.loads(raw)
                    except json.JSONDecodeError:
                        return resp.status, raw
            except urllib.error.HTTPError as e:
                body = e.read().decode('utf-8', errors='replace')
                if e.code in (429, 500, 502, 503, 504) and attempt < self.max_retries:
                    retry_after = e.headers.get('Retry-After') if e.headers else None
                    try:
                        sleep_sec = float(retry_after) if retry_after else min(2 ** attempt, 30)
                    except ValueError:
                        sleep_sec = min(2 ** attempt, 30)
                    print(f'  [RETRY] HTTP {e.code} on {method} {path}, sleeping {sleep_sec:.1f}s...', flush=True)
                    time.sleep(sleep_sec)
                    continue
                raise HttpError(e.code, body, url) from None
            except urllib.error.URLError as e:
                if attempt < self.max_retries:
                    sleep_sec = min(2 ** attempt, 15)
                    print(f'  [RETRY] Network error ({e.reason}) on {method} {path}, sleeping {sleep_sec:.1f}s...', flush=True)
                    time.sleep(sleep_sec)
                    continue
                raise


def build_dc_client(dc_url, candidates, ssl_context):
    """Select the first working DC auth candidate (PAT -> Basic)."""
    last_err = None
    for cand in candidates:
        client = RestClient(dc_url, cand['headers'], ssl_context)
        try:
            client.request('GET', '/rest/api/2/myself')
            print(f'[DC] Authenticated via {cand["label"]} ({dc_url})', flush=True)
            return client
        except HttpError as e:
            last_err = e
            if e.status in (401, 403):
                print(f'[DC] Auth candidate {cand["label"]} failed (HTTP {e.status}), trying next...', flush=True)
                continue
            raise
    raise RuntimeError(f'All Jira DC auth candidates failed for {dc_url}: {last_err}')


# ---------------------------------------------------------------------------
# Jira DC & Cloud Group/User API helpers
# ---------------------------------------------------------------------------

def get_dc_group_members(dc_client, group_name, include_inactive=False):
    """Fetch all members of a Jira DC group via /rest/api/2/group/member."""
    members = []
    start_at = 0
    max_results = 50
    while True:
        _, data = dc_client.request(
            'GET',
            '/rest/api/2/group/member',
            params={
                'groupname': group_name,
                'includeInactiveUsers': str(include_inactive).lower(),
                'startAt': start_at,
                'maxResults': max_results,
            },
        )
        values = data.get('values', []) if isinstance(data, dict) else []
        members.extend(values)
        if not values or data.get('isLast', True):
            break
        start_at += len(values)
    return members


def find_cloud_group(cloud_client, group_name):
    """Find a Jira Cloud group by exact name via /rest/api/3/group/bulk."""
    start_at = 0
    max_results = 50
    while True:
        _, data = cloud_client.request(
            'GET',
            '/rest/api/3/group/bulk',
            params={
                'groupName': group_name,
                'startAt': start_at,
                'maxResults': max_results,
            },
        )
        values = data.get('values', []) if isinstance(data, dict) else []
        for g in values:
            if g.get('name') == group_name:
                return g
        if not values or data.get('isLast', True):
            break
        start_at += len(values)
    return None


def create_cloud_group(cloud_client, group_name):
    """Create a Jira Cloud group via POST /rest/api/3/group."""
    _, data = cloud_client.request('POST', '/rest/api/3/group', json_body={'name': group_name})
    return data


def get_cloud_group_member_ids(cloud_client, group_id):
    """Fetch existing accountIds in a Jira Cloud group."""
    account_ids = set()
    start_at = 0
    max_results = 50
    while True:
        _, data = cloud_client.request(
            'GET',
            '/rest/api/3/group/member',
            params={
                'groupId': group_id,
                'includeInactiveUsers': 'true',
                'startAt': start_at,
                'maxResults': max_results,
            },
        )
        values = data.get('values', []) if isinstance(data, dict) else []
        for u in values:
            aid = u.get('accountId')
            if aid:
                account_ids.add(aid)
        if not values or data.get('isLast', True):
            break
        start_at += len(values)
    return account_ids


def find_cloud_user_by_email(cloud_client, email, cache):
    """Resolve an email address to a Jira Cloud accountId (cached)."""
    key = email.strip().lower()
    if key in cache:
        return cache[key]

    _, users = cloud_client.request(
        'GET',
        '/rest/api/3/user/search',
        params={'query': email, 'maxResults': 50},
    )
    matched = [
        u for u in (users or [])
        if (u.get('emailAddress') or '').strip().lower() == key
    ]

    chosen = None
    if matched:
        # Prefer active 'atlassian' accountType if multiple entries exist
        matched.sort(
            key=lambda u: (
                u.get('accountType') == 'atlassian',
                bool(u.get('active')),
            ),
            reverse=True,
        )
        chosen = matched[0]

    cache[key] = chosen
    return chosen


def add_user_to_cloud_group(cloud_client, group_id, account_id):
    """Add a user (by accountId) to a Jira Cloud group."""
    cloud_client.request(
        'POST',
        '/rest/api/3/group/user',
        params={'groupId': group_id},
        json_body={'accountId': account_id},
    )


# ---------------------------------------------------------------------------
# Argument parsing & main
# ---------------------------------------------------------------------------

def parse_groups(raw_items):
    """Accept 'a, b, c' and/or multiple arguments; preserve order and deduplicate."""
    seen = set()
    result = []
    for item in raw_items or []:
        for part in item.split(','):
            name = part.strip()
            if name and name not in seen:
                seen.add(name)
                result.append(name)
    return result


def parse_args():
    parser = argparse.ArgumentParser(
        description='Jira DC 그룹 멤버(이메일 기준)를 Jira Cloud 동일 그룹에 할당합니다.'
    )
    parser.add_argument(
        'groups',
        nargs='*',
        help='대상 그룹명 (쉼표 구분 문자열 또는 공백 구분 다중 인자, 예: "group-a, group-b, group-c")',
    )
    parser.add_argument(
        '--groups',
        dest='groups_opt',
        nargs='+',
        default=[],
        help='대상 그룹명 옵션 인자 (예: --groups "group-a, group-b")',
    )
    parser.add_argument(
        '--env-file',
        default=None,
        help='env 파일 경로 (기본: ./env 또는 ../env 자동 탐색)',
    )
    parser.add_argument(
        '--source-env',
        choices=['OPS', 'STG'],
        default='OPS',
        help='Jira DC 환경 선택 (기본: OPS)',
    )
    parser.add_argument(
        '--cloud-env',
        choices=['OPS', 'SANDBOX'],
        default='OPS',
        help='Jira Cloud 환경 선택 (기본: OPS)',
    )
    parser.add_argument(
        '--include-inactive',
        action='store_true',
        help='DC 비활성 사용자도 포함하여 조회',
    )
    parser.add_argument(
        '--create-group',
        action='store_true',
        help='Cloud에 동일 이름의 그룹이 없으면 자동 생성',
    )
    parser.add_argument(
        '--dry-run',
        action='store_true',
        help='실제 Cloud 그룹에 추가하지 않고 대상만 시뮬레이션',
    )
    parser.add_argument(
        '--ca-bundle',
        default=None,
        help='SSL 검증에 사용할 CA 번들 경로 (기본: SSL 검증 비활성화)',
    )
    parser.add_argument(
        '--report',
        default=None,
        help='결과 CSV 저장 경로 (기본: sync_group_members_YYYYMMDD_HHMMSS.csv)',
    )
    return parser.parse_args()


def main():
    args = parse_args()
    groups = parse_groups(list(args.groups) + list(args.groups_opt))
    if not groups:
        print('오류: 대상 그룹을 1개 이상 지정하세요. 예: python3 sync_group_members.py "group-a, group-b"', file=sys.stderr)
        sys.exit(1)

    loaded_env = load_environment(args.env_file)
    if loaded_env:
        print(f'[ENV] Loaded: {loaded_env.resolve()}', flush=True)
    else:
        print('[ENV] Warning: env file not found; using current process environment', flush=True)

    ssl_ctx = build_ssl_context(args.ca_bundle)
    dc_url, dc_candidates = dc_config(args.source_env)
    cloud_url, cloud_headers = cloud_config(args.cloud_env)

    dc_client = build_dc_client(dc_url, dc_candidates, ssl_ctx)
    cloud_client = RestClient(cloud_url, cloud_headers, ssl_ctx)

    # Verify Cloud credentials
    _, cloud_me = cloud_client.request('GET', '/rest/api/3/myself')
    print(f'[CLOUD] Authenticated as {cloud_me.get("emailAddress") or cloud_me.get("displayName")} ({cloud_url})', flush=True)
    print(f'[TARGET] Groups ({len(groups)}): {", ".join(groups)}', flush=True)
    if args.dry_run:
        print('[MODE] DRY-RUN (Cloud에 실제 변경을 수행하지 않습니다)', flush=True)

    user_cache = {}
    report_rows = []
    totals = {
        'dc_members': 0,
        'added': 0,
        'would_add': 0,
        'already_member': 0,
        'not_found_in_cloud': 0,
        'no_email': 0,
        'failed': 0,
    }

    for group_name in groups:
        print(f'\n=== Group: {group_name} ===', flush=True)

        # 1. Fetch DC group members
        try:
            dc_members = get_dc_group_members(dc_client, group_name, include_inactive=args.include_inactive)
        except HttpError as e:
            print(f'  [ERROR] DC 그룹 조회 실패: {e}', flush=True)
            report_rows.append({
                'group_name': group_name,
                'dc_username': '',
                'dc_display_name': '',
                'email': '',
                'cloud_account_id': '',
                'status': 'dc_group_error',
                'detail': str(e),
            })
            totals['failed'] += 1
            continue

        print(f'  [DC] 멤버 {len(dc_members)}명 조회됨', flush=True)
        totals['dc_members'] += len(dc_members)

        # 2. Find (or create) Cloud group
        try:
            cloud_group = find_cloud_group(cloud_client, group_name)
        except HttpError as e:
            print(f'  [ERROR] Cloud 그룹 조회 실패: {e}', flush=True)
            report_rows.append({
                'group_name': group_name,
                'dc_username': '',
                'dc_display_name': '',
                'email': '',
                'cloud_account_id': '',
                'status': 'cloud_group_error',
                'detail': str(e),
            })
            totals['failed'] += 1
            continue

        if not cloud_group:
            if args.create_group:
                if args.dry_run:
                    print(f'  [DRY-RUN] Cloud에 그룹 "{group_name}" 없음 → 생성 예정', flush=True)
                    group_id = None
                    existing_ids = set()
                else:
                    try:
                        cloud_group = create_cloud_group(cloud_client, group_name)
                        group_id = cloud_group['groupId']
                        existing_ids = set()
                        print(f'  [CLOUD] 그룹 "{group_name}" 생성 완료 (groupId={group_id})', flush=True)
                    except HttpError as e:
                        print(f'  [ERROR] Cloud 그룹 생성 실패: {e}', flush=True)
                        report_rows.append({
                            'group_name': group_name,
                            'dc_username': '',
                            'dc_display_name': '',
                            'email': '',
                            'cloud_account_id': '',
                            'status': 'cloud_group_create_failed',
                            'detail': str(e),
                        })
                        totals['failed'] += 1
                        continue
            else:
                print(f'  [SKIP] Cloud에 그룹 "{group_name}" 없음 (--create-group 옵션으로 자동 생성 가능)', flush=True)
                report_rows.append({
                    'group_name': group_name,
                    'dc_username': '',
                    'dc_display_name': '',
                    'email': '',
                    'cloud_account_id': '',
                    'status': 'cloud_group_not_found',
                    'detail': 'Group does not exist in Cloud',
                })
                continue
        else:
            group_id = cloud_group['groupId']
            existing_ids = get_cloud_group_member_ids(cloud_client, group_id)
            print(f'  [CLOUD] 그룹 확인됨 (groupId={group_id}, 기존 멤버 {len(existing_ids)}명)', flush=True)

        # 3. Map DC members by email and assign to Cloud group
        g_added = g_would_add = g_already = g_not_found = g_no_email = g_failed = 0

        for m in dc_members:
            dc_user = m.get('name') or m.get('key') or ''
            dc_display = m.get('displayName') or ''
            email = (m.get('emailAddress') or '').strip()

            if not email:
                g_no_email += 1
                totals['no_email'] += 1
                report_rows.append({
                    'group_name': group_name,
                    'dc_username': dc_user,
                    'dc_display_name': dc_display,
                    'email': '',
                    'cloud_account_id': '',
                    'status': 'no_email',
                    'detail': 'DC user has no emailAddress',
                })
                continue

            try:
                cloud_user = find_cloud_user_by_email(cloud_client, email, user_cache)
            except HttpError as e:
                g_failed += 1
                totals['failed'] += 1
                report_rows.append({
                    'group_name': group_name,
                    'dc_username': dc_user,
                    'dc_display_name': dc_display,
                    'email': email,
                    'cloud_account_id': '',
                    'status': 'cloud_user_search_failed',
                    'detail': str(e),
                })
                continue

            if not cloud_user:
                g_not_found += 1
                totals['not_found_in_cloud'] += 1
                print(f'  [MISS] Cloud 사용자 없음: {email} ({dc_display})', flush=True)
                report_rows.append({
                    'group_name': group_name,
                    'dc_username': dc_user,
                    'dc_display_name': dc_display,
                    'email': email,
                    'cloud_account_id': '',
                    'status': 'not_found_in_cloud',
                    'detail': 'No matching emailAddress in Cloud',
                })
                continue

            account_id = cloud_user['accountId']
            if account_id in existing_ids:
                g_already += 1
                totals['already_member'] += 1
                report_rows.append({
                    'group_name': group_name,
                    'dc_username': dc_user,
                    'dc_display_name': dc_display,
                    'email': email,
                    'cloud_account_id': account_id,
                    'status': 'already_member',
                    'detail': '',
                })
                continue

            if args.dry_run:
                g_would_add += 1
                totals['would_add'] += 1
                print(f'  [DRY-RUN] 추가 예정: {email} -> {group_name} ({account_id})', flush=True)
                report_rows.append({
                    'group_name': group_name,
                    'dc_username': dc_user,
                    'dc_display_name': dc_display,
                    'email': email,
                    'cloud_account_id': account_id,
                    'status': 'would_add',
                    'detail': '',
                })
                continue

            try:
                add_user_to_cloud_group(cloud_client, group_id, account_id)
                existing_ids.add(account_id)
                g_added += 1
                totals['added'] += 1
                print(f'  [ADD] {email} -> {group_name} ({account_id})', flush=True)
                report_rows.append({
                    'group_name': group_name,
                    'dc_username': dc_user,
                    'dc_display_name': dc_display,
                    'email': email,
                    'cloud_account_id': account_id,
                    'status': 'added',
                    'detail': '',
                })
            except HttpError as e:
                if e.status == 400 and 'already a member' in e.body.lower():
                    existing_ids.add(account_id)
                    g_already += 1
                    totals['already_member'] += 1
                    report_rows.append({
                        'group_name': group_name,
                        'dc_username': dc_user,
                        'dc_display_name': dc_display,
                        'email': email,
                        'cloud_account_id': account_id,
                        'status': 'already_member',
                        'detail': '',
                    })
                else:
                    g_failed += 1
                    totals['failed'] += 1
                    print(f'  [FAIL] {email} -> {group_name}: {e}', flush=True)
                    report_rows.append({
                        'group_name': group_name,
                        'dc_username': dc_user,
                        'dc_display_name': dc_display,
                        'email': email,
                        'cloud_account_id': account_id,
                        'status': 'add_failed',
                        'detail': str(e),
                    })

        print(
            f'  [SUMMARY] {group_name}: 추가={g_added}, 예정(dry-run)={g_would_add}, '
            f'기존멤버={g_already}, Cloud미존재={g_not_found}, 이메일없음={g_no_email}, 실패={g_failed}',
            flush=True,
        )

    # Save CSV report
    report_path = Path(
        args.report or f'sync_group_members_{datetime.now().strftime("%Y%m%d_%H%M%S")}.csv'
    )
    fieldnames = [
        'group_name',
        'dc_username',
        'dc_display_name',
        'email',
        'cloud_account_id',
        'status',
        'detail',
    ]
    with report_path.open('w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(report_rows)

    print('\n=== TOTAL SUMMARY ===', flush=True)
    print(
        f'DC 멤버={totals["dc_members"]}, 추가={totals["added"]}, 예정(dry-run)={totals["would_add"]}, '
        f'기존멤버={totals["already_member"]}, Cloud미존재={totals["not_found_in_cloud"]}, '
        f'이메일없음={totals["no_email"]}, 실패={totals["failed"]}',
        flush=True,
    )
    print(f'리포트 저장: {report_path.resolve()}', flush=True)


if __name__ == '__main__':
    main()
