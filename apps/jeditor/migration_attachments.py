"""Download original Jira/JEditor attachments and attach them to the target issue."""
import hashlib
import html
import io
import mimetypes
import os
import re
import ssl
import tempfile
import threading
from urllib.parse import parse_qs, quote, unquote, unquote_plus, urljoin, urlsplit

UUID = re.compile(r'(?<![0-9a-f])[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?![0-9a-f])', re.I)


def decode_url(value):
    for _ in range(3):
        decoded = html.unescape(value)
        if decoded == value:
            break
        value = decoded
    return value.strip()


def origin(url):
    parsed = urlsplit(url)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError('Attachment source must be an HTTP(S) URL without embedded credentials')
    return parsed.scheme.lower(), parsed.netloc.lower()


def image_dimensions(data):
    """Read common image dimensions without an extra imaging dependency."""
    import struct
    if data.startswith(b'\x89PNG\r\n\x1a\n') and len(data) >= 24:
        return struct.unpack('>II', data[16:24])
    if data[:6] in (b'GIF87a', b'GIF89a') and len(data) >= 10:
        return struct.unpack('<HH', data[6:10])
    if data.startswith(b'\xff\xd8'):
        offset = 2
        while offset + 4 <= len(data):
            if data[offset] != 255:
                offset += 1
                continue
            marker = data[offset + 1]
            offset += 2
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                continue
            size = int.from_bytes(data[offset:offset + 2], 'big')
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF) and offset + 7 <= len(data):
                return (int.from_bytes(data[offset + 5:offset + 7], 'big'), int.from_bytes(data[offset + 3:offset + 5], 'big'))
            if size < 2:
                break
            offset += size
    return None


def _clean_env(value):
    return value.strip().strip('"').strip("'") if isinstance(value, str) else ''


def _with_basic_auth_param(url):
    parsed = urlsplit(url)
    if 'os_authtype=' in parsed.query.lower():
        return url
    sep = '&' if parsed.query else '?'
    return url + sep + 'os_authType=basic'


def source_configs():
    configs = {}
    for name in ('OPS', 'STG'):
        prefix = 'JIRA_DC_' + name
        url = _clean_env(os.environ.get(prefix + '_URL', '')).rstrip('/')
        if not url:
            continue
        token = _clean_env(os.environ.get(prefix + '_API_TOKEN') or os.environ.get(prefix + '_TOKEN'))
        user = _clean_env(
            os.environ.get(prefix + '_USER')
            or os.environ.get(prefix + '_USERNAME')
            or os.environ.get(prefix + '_ID')
            or os.environ.get(prefix + '_ADMIN_EMAIL')
            or os.environ.get(prefix + '_EMAIL')
            or os.environ.get('JIRA_DC_USER')
            or os.environ.get('JIRA_DC_USERNAME')
            or os.environ.get('JIRA_DC_ID')
        )
        password = _clean_env(
            os.environ.get(prefix + '_PASSWORD')
            or os.environ.get(prefix + '_PW')
            or os.environ.get(prefix + '_PASS')
            or os.environ.get('JIRA_DC_PASSWORD')
            or os.environ.get('JIRA_DC_PW')
            or os.environ.get('JIRA_DC_PASS')
        )
        cookie = _clean_env(os.environ.get(prefix + '_SESSION_COOKIE') or os.environ.get('JIRA_DC_SESSION_COOKIE') or os.environ.get('JIRA_DC_COOKIE'))
        base_headers = {'User-Agent': 'JEditor-ADF-Migration/4.0'}
        candidates = []
        if token:
            candidates.append({'label': 'PAT', 'headers': {**base_headers, 'Authorization': 'Bearer ' + token}, 'auth': None})
        if cookie:
            candidates.append({'label': 'Cookie', 'headers': {**base_headers, 'Cookie': cookie if '=' in cookie else 'JSESSIONID=' + cookie}, 'auth': None})
        if user and password:
            candidates.append({'label': 'Basic', 'headers': base_headers.copy(), 'auth': (user, password)})
            candidates.append({'label': 'Basic+os_authType', 'headers': base_headers.copy(), 'auth': (user, password), 'os_auth_basic': True})
        aliases = [_clean_env(value).rstrip('/') for value in os.environ.get(prefix + '_URL_ALIASES', '').split(',') if _clean_env(value)]
        for alias in aliases:
            origin(alias)
        configs[name] = {'url': url, 'candidates': candidates, 'aliases': aliases}
    return configs



class MultipartFileBody:
    """multipart/form-data 본문을 파일에서 조금씩 읽어 보내는 객체 (requests `data=` 로 전달).

    requests 의 `files=` 는 파일 전체를 메모리에 읽어 본문을 만들므로 큰 첨부를 여러 스레드가 동시에 올리면
    파일 크기의 약 2배씩 메모리를 쓴다. 이 객체는 urllib3 encode_multipart_formdata 와 같은 바이트를 만들되
    파일은 64KB 단위로 읽는다. 길이를 알려 주므로 Content-Length 로 전송된다 (chunked 아님).
    """

    CHUNK = 64 * 1024

    def __init__(self, fileobj, filename, content_type, field='file'):
        from urllib3.fields import RequestField
        from urllib3.filepost import choose_boundary
        self.boundary = choose_boundary()
        part = RequestField(name=field, data=b'', filename=filename)
        part.make_multipart(content_type=content_type)
        head = f'--{self.boundary}\r\n'.encode('latin-1') + part.render_headers().encode('utf-8')
        tail = f'\r\n--{self.boundary}--\r\n'.encode('latin-1')
        start = fileobj.tell()
        fileobj.seek(0, io.SEEK_END)
        size = fileobj.tell() - start
        fileobj.seek(start)
        self._parts = [io.BytesIO(head), fileobj, io.BytesIO(tail)]
        self._length = len(head) + size + len(tail)
        self.content_type = f'multipart/form-data; boundary={self.boundary}'

    def __len__(self):
        return self._length

    def read(self, size=-1):
        if size is None or size < 0:
            return b''.join(iter(lambda: self.read(self.CHUNK), b''))
        out = bytearray()
        while self._parts and len(out) < size:
            data = self._parts[0].read(size - len(out))
            if data:
                out += data
            else:
                self._parts.pop(0)
        return bytes(out)

    def __iter__(self):
        return iter(lambda: self.read(self.CHUNK), b'')

class SourceAttachmentMissing(FileNotFoundError):
    """The source issue has no attachment with the referenced filename."""


class JiraAccessError(RuntimeError):
    """Authentication or permission failure. Never replace an image with text."""

    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


class SourceClient:
    def __init__(self, configs, preferred='OPS', verify=True, session=None):
        self.configs, self.preferred, self.verify = configs, preferred, verify
        self.session = session  # Injected sessions remain caller-owned.
        self._local = threading.local()
        self._sessions = []
        self._lock = threading.Lock()
        self.observe = None

    def _http_client(self):
        if self.session is not None:
            return self.session
        if not hasattr(self._local, 'session'):
            import requests
            self._local.session = requests.Session()
            with self._lock:
                self._sessions.append(self._local.session)
        return self._local.session

    def close(self):
        with self._lock:
            for session in self._sessions:
                session.close()
            self._sessions.clear()
        self._local = threading.local()

    @property
    def last_method(self):
        return getattr(self._local, 'method', None)

    def selected(self):
        if self.preferred not in self.configs:
            raise JiraAccessError(f'[DC] Configure JIRA_DC_{self.preferred}_URL and source authentication for filename-only attachments')
        return self.configs[self.preferred]

    def config_for(self, url):
        host = origin(url)
        for config in self.configs.values():
            if origin(config['url']) == host:
                return config
        for config in self.configs.values():
            if host in [origin(alias) for alias in config.get('aliases', [])]:
                return config
        raise ValueError(f'Attachment source host is not configured: {urlsplit(url).hostname}; set its Jira DC URL/authentication')

    def get(self, url, *, binary=False):
        import requests
        initial_url = url
        initial_config = self.config_for(url)
        candidates = initial_config.get('candidates', [])
        if not candidates:
            raise JiraAccessError('[DC] Source Jira authentication is missing (PAT/session cookie/username+password)')
        client = self._http_client()
        denied = set()
        diagnostics = []
        for candidate in candidates:
            if hasattr(client, 'cookies'):
                client.cookies.clear()
            label = candidate.get('label') or ('Basic' if candidate.get('auth') else 'HeaderAuth')
            url = _with_basic_auth_param(initial_url) if candidate.get('os_auth_basic') else initial_url
            config, authentication = initial_config, candidate
            for _ in range(6):
                try:
                    response = client.get(url, headers=authentication['headers'], auth=authentication['auth'], verify=self.verify,
                                          timeout=60, stream=binary, allow_redirects=False)
                except requests.exceptions.SSLError as error:
                    if 'certificate' in str(error).lower():
                        raise RuntimeError('[DC] Source Jira SSLError: 인증서 검증 실패. 원본 Jira의 CA가 포함된 --ca-bundle <CA.pem>을 지정하세요.') from None
                    raise RuntimeError('[DC] Source Jira SSLError: TLS 연결 실패. 원본 Jira의 프록시와 TLS 설정을 확인하세요.') from None
                method = authentication.get('label', label)
                if self.observe:
                    self.observe('DC', 'GET', response.status_code, method)
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get('Location')
                    status = response.status_code
                    response.close()
                    if not location:
                        raise RuntimeError('Source download redirect has no Location')
                    destination = urljoin(url, location)
                    dest_parsed = urlsplit(destination)
                    if re.search(r'/(?:login|signin|sso)(?:[./?]|$)', dest_parsed.path, re.I) or dest_parsed.hostname != urlsplit(url).hostname:
                        diagnostics.append(f'{method}: HTTP {status} -> login/redirect')
                        break  # Redirected to login/SSO host; try the next auth candidate.
                    destination_config = self.config_for(destination)
                    if destination_config is not config:
                        if not destination_config.get('candidates'):
                            raise JiraAccessError('[DC] Redirected source Jira has no configured authentication')
                        authentication = destination_config['candidates'][0]
                    config, url = destination_config, destination
                    continue
                if response.status_code == 404:
                    response.close()
                    if denied:
                        # A different credential may hide a forbidden object behind 404.
                        diagnostics.append(f'{method}: HTTP 404')
                        break
                    raise FileNotFoundError(f'Source Jira resource not found: HTTP 404 ({url})')
                ctype = response.headers.get('Content-Type', '').split(';')[0].strip().lower()
                if response.status_code in (401, 403) or ctype.startswith(('text/html', 'application/xhtml+xml')):
                    status = response.status_code
                    response.close()
                    if status in (401, 403):
                        denied.add(status)
                    diagnostics.append(f'{method}: HTTP {status} ({ctype or "no-ctype"})')
                    break  # JEditor servlets sometimes require cookie or os_authType=basic.
                if response.status_code != 200:
                    status = response.status_code
                    response.close()
                    raise RuntimeError(f'Source Jira GET failed: HTTP {status}')
                self._local.method = method
                return response
            else:
                raise RuntimeError('Source Jira redirect limit exceeded')
        detail = '; '.join(diagnostics) if diagnostics else 'no details'
        status = 403 if 403 in denied else 401 if 401 in denied else None
        raise JiraAccessError(f'[DC] Source Jira authentication failed or returned a login page [{detail}]', status)

    def find_filename(self, issue_key, filename):
        base = self.selected()['url']
        response = self.get(base + '/rest/api/2/issue/' + quote(issue_key, safe='') + '?fields=attachment')
        try:
            matches = [a for a in response.json()['fields'].get('attachment', []) if a.get('filename') == filename]
        finally:
            response.close()
        if not matches:
            # Typically a description copied from another issue: the file never existed here.
            raise SourceAttachmentMissing(f'Original attachment filename lookup returned 0 matches: {filename}')
        if len(matches) != 1:
            raise ValueError(f'Original attachment filename lookup returned {len(matches)} matches: {filename}')
        url = matches[0].get('content')
        if not url:
            raise ValueError('Original attachment has no download URL')
        self.config_for(url)
        return url


class AttachmentMigrator:
    """Create one per issue under that issue's worker lock; cache across field rows."""
    def __init__(self, cloud, source, issue_key, existing, *, dry_run=True, source_issue_key=None):
        self.cloud, self.source, self.issue_key = cloud, source, issue_key
        self.source_issue_key = source_issue_key or issue_key
        self.existing = list(existing)
        self.dry_run, self.cache, self.media_cache = dry_run, {}, {}
        self.actions = []

    def _filename(self, reference):
        parsed = urlsplit(reference)
        existing_names = {item.get('filename') for item in self.existing if item.get('filename')}
        if parsed.scheme or reference.startswith('/'):
            query = parse_qs(parsed.query)
            filename = (query.get('fileName') or query.get('filename') or query.get('name') or [''])[0]
            if not filename:
                raw_segment = parsed.path.rsplit('/', 1)[-1]
                plain = unquote(raw_segment)
                # Jira DC (Java URLEncoder) often encodes spaces as '+' in /secure/attachment/ paths.
                # Keep literal '+' only if an existing Cloud attachment already has that exact name.
                filename = plain if plain in existing_names else unquote_plus(raw_segment)
        else:
            plain = unquote(reference)
            filename = plain if plain in existing_names else unquote_plus(reference)
        if not filename or filename in ('.', '..') or '/' in filename or '\\' in filename or re.search(r'[\x00-\x1f\x7f]', filename):
            raise ValueError('Attachment filename is missing or invalid')
        return filename

    def _cache_scope(self):
        return str(getattr(self.cloud, 'base_url', '') or '').rstrip('/').lower()

    def _resolve_uuid(self, attachment):
        attachment_id = str(attachment['id'])
        if attachment_id not in self.media_cache:
            # Cloud 첨부의 미디어 UUID 는 바뀌지 않으므로 이전 실행에서 찾은 값을 재사용한다 (migration_cache).
            import migration_cache
            known = migration_cache.lookup('media_uuid', self._cache_scope(), attachment_id)
            if known and UUID.fullmatch(known):
                self.media_cache[attachment_id] = known
                return known
        if attachment_id not in self.media_cache:
            media_id = None
            for _ in range(3):
                response = self.cloud.request('GET', '/rest/api/3/attachment/content/' + quote(attachment_id, safe=''),
                    allow_redirects=False, stream=True, accepted_statuses=(302, 303, 307))
                try:
                    # The media UUID is not the numeric Jira attachment ID.
                    location = response.headers.get('Location', '')
                    path_match = re.search(r'/file/(' + UUID.pattern + r')(?:/|$)', urlsplit(location).path, re.I)
                    query_id = (parse_qs(urlsplit(location).query).get('fileId') or [''])[0]
                    match = UUID.fullmatch(path_match.group(1) if path_match else query_id)
                    if match:
                        media_id = match.group(0)
                        break
                finally:
                    response.close()
            if not media_id:
                raise RuntimeError(f'Cannot resolve Cloud media UUID for attachment {attachment_id}; field was not saved')
            self.media_cache[attachment_id] = media_id
            import migration_cache
            migration_cache.remember('media_uuid', self._cache_scope(), attachment_id, media_id)
        return self.media_cache[attachment_id]

    def _download_source(self, reference, filename):
        """Download source attachment into a SpooledTemporaryFile and compute size, SHA-256, and image dimensions."""
        url = reference
        if not urlsplit(reference).scheme:
            url = (
                urljoin(self.source.selected()['url'] + '/', reference)
                if reference.startswith('/')
                else self.source.find_filename(self.source_issue_key, filename)
            )
        print(f'[DC][DOWNLOAD] {self.source_issue_key} → {self.issue_key}: {filename}', flush=True)
        try:
            response = self.source.get(url, binary=True)
        except FileNotFoundError:
            # If the direct /secure/attachment/{id} or jeditor_file_provider URL is 404,
            # try finding the same filename on the source issue via REST API before giving up.
            if urlsplit(reference).scheme or reference.startswith('/'):
                try:
                    alt_url = self.source.find_filename(self.source_issue_key, filename)
                    if alt_url and alt_url != url:
                        print(f'[DOWNLOAD-FALLBACK] {self.source_issue_key} → {self.issue_key}: {filename}', flush=True)
                        response = self.source.get(alt_url, binary=True)
                    else:
                        raise
                except (FileNotFoundError, ValueError):
                    raise FileNotFoundError(f'Source Jira attachment not found: HTTP 404 ({filename})')
            else:
                raise
        spooled = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode='w+b')
        try:
            digest, size = hashlib.sha256(), 0
            try:
                content_type = response.headers.get('Content-Type', '').split(';')[0].lower()
                if content_type in ('text/html', 'application/xhtml+xml'):
                    raise JiraAccessError('[DC] Source download returned HTML/login page instead of attachment bytes')
                for chunk in response.iter_content(64 * 1024):
                    if chunk:
                        spooled.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
                if size == 0:
                    raise RuntimeError('Source attachment download was empty')
            finally:
                response.close()
            spooled.seek(0)
            sample = spooled.read(1024 * 1024)
            dimensions = image_dimensions(sample)
            prefix = sample[:256].lstrip().lower()
            if prefix.startswith((b'<!doctype html', b'<html', b'<form')):
                raise JiraAccessError('[DC] Source attachment payload is a login/error HTML page')
            spooled.seek(0)
            return spooled, size, digest.hexdigest(), content_type, dimensions
        except BaseException:
            spooled.close()
            raise

    def _upload_spooled(self, spooled, filename, size, sha256_hex, content_type, dimensions, extra_action=None):
        spooled.seek(0)
        # A multipart POST is never retried automatically after ambiguous failures.
        print(f'[CLOUD][UPLOAD] {self.issue_key}: {filename} ({size:,} bytes)', flush=True)
        # 파일을 통째로 메모리에 올리지 않고 조각 단위로 보낸다 (MultipartFileBody 참고).
        body = MultipartFileBody(spooled, filename,
                                 content_type or mimetypes.guess_type(filename)[0] or 'application/octet-stream')
        uploaded = self.cloud.request(
            'POST',
            '/rest/api/3/issue/' + quote(self.issue_key, safe='') + '/attachments',
            headers={'X-Atlassian-Token': 'no-check', 'Content-Type': body.content_type},
            data=body,
        ).json()
        if not isinstance(uploaded, list) or len(uploaded) != 1 or not uploaded[0].get('id'):
            raise RuntimeError('Unexpected Cloud attachment upload response')
        att = dict(uploaded[0])
        att['_sha256'] = sha256_hex
        att.setdefault('size', size)
        if dimensions:
            att['_source_dimensions'] = dimensions
        self.existing.append(att)
        action = {
            'action': 'uploaded',
            'filename': filename,
            'id': str(att['id']),
            'bytes': size,
            'sha256': sha256_hex,
        }
        if extra_action:
            action.update(extra_action)
        self.actions.append(action)
        return att

    def _upload(self, reference, filename):
        spooled, size, sha256_hex, content_type, dimensions = self._download_source(reference, filename)
        with spooled:
            return self._upload_spooled(spooled, filename, size, sha256_hex, content_type, dimensions)

    def _cloud_attachment_sha256(self, attachment):
        cached = attachment.get('_sha256')
        if cached:
            return cached
        attachment_id = str(attachment['id'])
        import migration_cache
        known = migration_cache.lookup('cloud_sha256', self._cache_scope(), attachment_id)
        if known:
            attachment['_sha256'] = known
            return known
        response = self.cloud.request(
            'GET',
            '/rest/api/3/attachment/content/' + quote(attachment_id, safe=''),
            stream=True,
        )
        digest = hashlib.sha256()
        try:
            iter_fn = getattr(response, 'iter_content', None)
            chunks = iter_fn(64 * 1024) if callable(iter_fn) else None
            if chunks is not None and hasattr(chunks, '__iter__'):
                for chunk in chunks:
                    if chunk:
                        digest.update(chunk)
            else:
                raw = getattr(response, 'content', b'') or b''
                digest.update(raw)
        finally:
            close_fn = getattr(response, 'close', None)
            if callable(close_fn):
                close_fn()
        sha256_hex = digest.hexdigest()
        attachment['_sha256'] = sha256_hex
        migration_cache.remember('cloud_sha256', self._cache_scope(), attachment_id, sha256_hex)
        return sha256_hex

    def _resolve_duplicate_candidates(self, reference, filename, matches):
        """Disambiguate multiple Cloud attachments sharing filename using byte size + SHA-256."""
        from adf_validation import MigrationStageError

        try:
            spooled, size, source_sha256, content_type, dimensions = self._download_source(reference, filename)
        except JiraAccessError:
            raise
        except Exception as err:
            raise MigrationStageError(
                f'Cloud contains {len(matches)} attachments named {filename} and source file could not be verified '
                f'for SHA-256 matching: {err}',
                failure_stage='ATTACHMENT_MIGRATION',
                error_type='AMBIGUOUS_ATTACHMENT',
                details={'filename': filename, 'duplicate_candidates': len(matches), 'source_error': str(err)},
            ) from err

        with spooled:
            size_candidates = [
                cand for cand in matches
                if cand.get('size') is None or int(cand.get('size')) == size
            ]
            hash_matches = []
            for cand in size_candidates:
                cand_hash = self._cloud_attachment_sha256(cand)
                if cand_hash == source_sha256:
                    hash_matches.append(cand)

            if hash_matches:
                hash_matches.sort(
                    key=lambda c: (0, int(str(c['id']))) if str(c.get('id', '')).isdigit() else (1, str(c.get('id', ''))),
                )
                chosen = hash_matches[0]
                if dimensions and not chosen.get('_source_dimensions'):
                    chosen['_source_dimensions'] = dimensions
                self.actions.append({
                    'action': 'reused',
                    'filename': filename,
                    'id': str(chosen['id']),
                    'matched_by': 'sha256',
                    'sha256': source_sha256,
                    'bytes': size,
                    'duplicate_candidates': len(matches),
                    'hash_matches': len(hash_matches),
                })
                return chosen

            # Source content differs from all existing same-named Cloud attachments: upload distinct file.
            return self._upload_spooled(
                spooled,
                filename,
                size,
                source_sha256,
                content_type,
                dimensions,
                extra_action={
                    'reason': 'distinct_sha256_from_existing_same_filename',
                    'duplicate_candidates': len(matches),
                },
            )

    def __call__(self, reference, *, image=True, width=None, height=None):
        reference = decode_url(reference)
        is_url_ref = bool(urlsplit(reference).scheme) or reference.startswith('/')
        try:
            filename = self._filename(reference)
        except ValueError as err:
            # 파일명을 알 수 없는 참조: 깨진 src(<img src=[http://...]>), 빈 위키 첨부([^\]) 등.
            # 옮길 파일을 특정할 수 없으므로 필드 전체를 실패시키지 않고 원문 그대로 글자로 남긴다.
            print(f'[ATTACH-FALLBACK] {self.issue_key}: {reference[:160]} ({err}) → 텍스트로 대체', flush=True)
            self.actions.append({'action': 'fallback_text', 'filename': '', 'source': reference, 'reason': str(err)})
            return {'type': 'paragraph', 'content': [{'type': 'text', 'text': reference or '[첨부파일 이름 없음]'}]}
        if self.dry_run:
            self.actions.append({'action': 'planned', 'filename': filename, 'image': image, 'source': reference})
            return {'type': 'paragraph', 'content': [{'type': 'text', 'text': f'[Attachment migration preview: {filename}]'}]}
        attachment = self.cache.get(reference)
        if attachment is None:
            matches = [item for item in self.existing if item.get('filename') == filename]
            if self.source is None and len(matches) != 1:
                raise JiraAccessError(f'[CLOUD] {filename} 첨부파일 일치 건수 {len(matches)}개. 원본 보호를 위해 필드 저장 중단')
            if len(matches) > 1:
                attachment = self._resolve_duplicate_candidates(reference, filename, matches)
            elif matches:
                attachment = matches[0]
                self.actions.append({'action': 'reused', 'filename': filename, 'id': str(attachment['id'])})
            else:
                try:
                    attachment = self._upload(reference, filename)
                except FileNotFoundError as err:
                    lookup_miss = isinstance(err, SourceAttachmentMissing)
                    if lookup_miss:
                        print(f'[ATTACH-MISSING] {self.issue_key}: {filename} (원본 이슈에 같은 이름의 첨부파일 없음 - 텍스트로 대체)', flush=True)
                    else:
                        print(f'[ATTACH-404] {self.issue_key}: {filename} (원본 DC HTTP 404 - 삭제/누락된 파일, 텍스트로 대체)', flush=True)
                    self.actions.append({'action': 'missing_404', 'filename': filename, 'source': reference,
                                         **({'reason': 'not_on_source_issue'} if lookup_miss else {})})
                    if image and is_url_ref:
                        fallback_text = reference
                    elif lookup_miss:
                        fallback_text = f'[원본 첨부파일 없음: {filename}]'
                    else:
                        fallback_text = f'[원본 첨부파일 없음(DC 404): {filename}]'
                    return {'type': 'paragraph', 'content': [{'type': 'text', 'text': fallback_text}]}
                except JiraAccessError:
                    raise
                except (ValueError, RuntimeError) as err:
                    if image and is_url_ref:
                        print(f'[ATTACH-FALLBACK] {self.issue_key}: {reference[:160]} ({err}) → 텍스트로 대체', flush=True)
                        self.actions.append({'action': 'fallback_text', 'filename': filename, 'source': reference, 'reason': str(err)})
                        return {'type': 'paragraph', 'content': [{'type': 'text', 'text': reference}]}
                    raise
            self.cache[reference] = attachment
        if not image:
            return {'type': 'paragraph', 'content': [{'type': 'text', 'text': filename, 'marks': [
                {'type': 'link', 'attrs': {'href': self.cloud.base_url + '/rest/api/3/attachment/content/' + quote(str(attachment['id']), safe='')}}]}]}
        attrs = {'type': 'file', 'id': self._resolve_uuid(attachment), 'collection': '', 'alt': filename}
        # ADF mediaSingle requires dimensions. Keep explicit source dimensions when present.
        dimensions = attachment.get('_source_dimensions') or (640, 480)
        if len(dimensions) != 2 or any(type(value) is not int or value <= 0 for value in dimensions):
            dimensions = (640, 480)
        w = int(width) if str(width).isdigit() and int(width) > 0 else None
        h = int(height) if str(height).isdigit() and int(height) > 0 else None
        attrs['width'] = w or (max(1, round(h * dimensions[0] / dimensions[1])) if h else dimensions[0])
        attrs['height'] = h or (max(1, round(w * dimensions[1] / dimensions[0])) if w else dimensions[1])
        return {'type': 'mediaSingle', 'attrs': {'layout': 'center'}, 'content': [{'type': 'media', 'attrs': attrs}]}
