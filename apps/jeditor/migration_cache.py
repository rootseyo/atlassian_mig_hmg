"""실행 간에 유지되는 마이그레이션 캐시 (결과 폴더의 migration_cache.sqlite3).

오래된 이슈는 대부분 다시 바뀌지 않으므로, 한 번 확인한 것은 다음 실행에서 다시 묻지 않는다.

1) 완료 기록 (done)
   키 = Cloud 주소 + 대상 이슈 + 원본 필드 + 대상 필드 + 댓글 ID + 원본 내용 SHA-256 + 변환기 버전
   이전 실행에서 이 키로 성공했으면 변환/Cloud 조회/저장 없이 건너뛴다.
   - 원본 내용이 바뀌면(데이터를 다시 뽑았는데 내용이 다르면) 키가 달라져 다시 처리한다.
   - 변환 코드(migration_content.py, markdown_adf.py, html_checkbox.py)나 VERSION 이 바뀌면 전부 다시 처리한다.
   - Cloud 주소가 다르면(스테이징 → 운영) 별도로 기록되므로 섞이지 않는다.
   데이터 파일을 새로 받거나 결과 폴더 안의 실행 폴더가 바뀌어도 유지된다 (file_checkpoints 와 달리
   입력 파일의 수정 시각/크기에 묶이지 않음).

2) Cloud 첨부 정보 (kv)
   첨부 ID → 미디어 UUID, 첨부 ID → SHA-256. Cloud 첨부는 한 번 올라가면 바뀌지 않으므로 영구히 재사용한다.
"""
import hashlib
import sqlite3
import threading
import time
from pathlib import Path

FILENAME = 'migration_cache.sqlite3'
_CONVERTER_FILES = ('migration_content.py', 'markdown_adf.py', 'html_checkbox.py')


def converter_version(version):
    """변환 결과에 영향을 주는 코드의 지문. 코드가 바뀌면 완료 기록이 자동으로 무효가 된다."""
    digest = hashlib.sha256(str(version).encode())
    base = Path(__file__).resolve().parent
    for name in _CONVERTER_FILES:
        try:
            digest.update((base / name).read_bytes())
        except OSError:
            digest.update(name.encode())
    return digest.hexdigest()[:16]


def content_sha256(content):
    return hashlib.sha256((content or '').encode('utf-8')).hexdigest()


class MigrationCache:
    COMMIT_EVERY = 200
    COMMIT_SECONDS = 5.0

    def __init__(self, path, converter):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.converter = converter
        self.db = sqlite3.connect(str(self.path), timeout=60, check_same_thread=False)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=NORMAL')
        self.db.execute('CREATE TABLE IF NOT EXISTS done (key TEXT PRIMARY KEY, status TEXT, at TEXT) WITHOUT ROWID')
        self.db.execute('CREATE TABLE IF NOT EXISTS kv (kind TEXT, scope TEXT, key TEXT, value TEXT, '
                        'PRIMARY KEY (kind, scope, key)) WITHOUT ROWID')
        self.db.commit()
        self.lock = threading.Lock()
        self._pending, self._committed_at = 0, time.monotonic()
        self.stats = {'skipped': 0, 'marked': 0, 'kv_hit': 0, 'kv_put': 0}

    # -- 완료 기록 ---------------------------------------------------------
    def done_key(self, cloud, issue, field, target_field, comment_id, content):
        parts = (cloud.rstrip('/').lower(), issue.upper(), field, target_field or field, str(comment_id or ''),
                 content_sha256(content), self.converter)
        return hashlib.sha256('\x1f'.join(parts).encode('utf-8')).hexdigest()

    def is_done(self, key):
        with self.lock:
            row = self.db.execute('SELECT status FROM done WHERE key = ?', (key,)).fetchone()
        return row is not None

    def mark_done(self, key, status):
        with self.lock:
            self.db.execute('INSERT OR REPLACE INTO done (key, status, at) VALUES (?, ?, ?)',
                            (key, status, time.strftime('%Y-%m-%dT%H:%M:%S')))
            self.stats['marked'] += 1
            self._maybe_commit()

    def forget(self, key):
        with self.lock:
            self.db.execute('DELETE FROM done WHERE key = ?', (key,))
            self._maybe_commit()

    # -- Cloud 첨부 정보 ----------------------------------------------------
    def get(self, kind, scope, key):
        with self.lock:
            row = self.db.execute('SELECT value FROM kv WHERE kind = ? AND scope = ? AND key = ?',
                                  (kind, scope, str(key))).fetchone()
            if row is not None:
                self.stats['kv_hit'] += 1
        return row[0] if row else None

    def put(self, kind, scope, key, value):
        with self.lock:
            self.db.execute('INSERT OR REPLACE INTO kv (kind, scope, key, value) VALUES (?, ?, ?, ?)',
                            (kind, scope, str(key), str(value)))
            self.stats['kv_put'] += 1
            self._maybe_commit()

    # -- 저장 --------------------------------------------------------------
    def _maybe_commit(self):
        self._pending += 1
        now = time.monotonic()
        if self._pending >= self.COMMIT_EVERY or now - self._committed_at >= self.COMMIT_SECONDS:
            self.db.commit()
            self._pending, self._committed_at = 0, now

    def counts(self):
        with self.lock:
            done = self.db.execute('SELECT COUNT(*) FROM done').fetchone()[0]
            kv = self.db.execute('SELECT COUNT(*) FROM kv').fetchone()[0]
        return done, kv

    def close(self):
        with self.lock:
            try:
                self.db.commit()
            finally:
                self.db.close()


# 실행 중인 캐시 (convert_adf 가 실행 동안만 설정). migration_attachments 가 첨부 정보를 조회/저장할 때 쓴다.
ACTIVE = None


def lookup(kind, scope, key):
    cache = ACTIVE
    if cache is None:
        return None
    try:
        return cache.get(kind, scope, key)
    except Exception:
        return None


def remember(kind, scope, key, value):
    cache = ACTIVE
    if cache is None or value is None:
        return
    try:
        cache.put(kind, scope, key, value)
    except Exception:
        pass
