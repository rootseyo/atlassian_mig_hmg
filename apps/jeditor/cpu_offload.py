"""CPU 위주 변환 단계를 별도 프로세스에서 실행해 파이썬 GIL 병목을 피한다.

스레드 워커는 네트워크(DC 다운로드, Cloud GET/PUT, 첨부)를 기다리는 동안에는 잘 겹치지만,
HTML 파싱·Markdown 변환(source_to_adf)과 보존 검사(check_content_preservation)는 순수 파이썬 계산이라
GIL 때문에 한 번에 한 스레드만 돈다. 스레드를 늘리면 오히려 서로 GIL 을 기다리며 느려진다.

이 모듈은 그 두 단계를 ProcessPoolExecutor 로 보낸다.

source_to_adf 는 변환 도중 첨부 리졸버(Cloud 업로드/조회 = 네트워크·공유 상태)를 콜백으로 부르므로
하위 프로세스에서 직접 부를 수 없다. 그래서:
  1) 하위 프로세스: 가짜 리졸버로 변환하며 리졸버 호출 순서(ref, image, width, height)를 기록한다.
     호출이 없으면 이 결과가 최종 결과다 (대부분의 이슈).
  2) 부모 스레드: 기록된 순서대로 실제 리졸버를 부른다 (원래와 같은 순서/부수효과, 예외도 그대로 전파).
  3) 하위 프로세스: 2)의 결과를 순서대로 돌려주는 리졸버로 다시 변환한다.
호출 순서가 어긋나거나 하위 프로세스가 실패하면 부모 스레드에서 기존 방식으로 변환한다
(이미 받은 리졸버 결과는 재사용해 첨부를 두 번 올리지 않는다). 예외는 부모에서 다시 실행해 원래 예외를 재현한다.
"""
import multiprocessing
import os
import sys
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

_STAND_IN = {'type': 'paragraph', 'content': [{'type': 'text', 'text': '￼'}]}


class _Mismatch(Exception):
    """2차 변환에서 리졸버 호출 순서가 1차와 다름."""


def default_processes():
    """기본 프로세스 수: CPU 코어-1, 최대 4 (프로세스당 수십 MB 를 쓰므로 메모리가 적은 PC 를 고려)."""
    return max(1, min(4, (os.cpu_count() or 2) - 1))


def plan_processes(requested, worker_count):
    """실제로 쓸 프로세스 수. requested: None=자동, 0=끄기, N=N개. 스레드가 1개면 이득이 없어 끈다."""
    if worker_count <= 1:
        return 0
    if requested is None:
        return default_processes()
    return max(0, int(requested))


def describe_plan(requested, worker_count, adaptive=False):
    count = plan_processes(requested, worker_count)
    if not count:
        return '변환 프로세스: 사용 안 함 (스레드에서 변환)'
    if requested is None and adaptive:
        return f'변환 프로세스: 자동 조절 ({count}개에서 시작, 2분마다 사용률·메모리 보고 조절)'
    return f'변환 프로세스: {count}개' + (' (자동)' if requested is None else '')


def prompt_processes(prompt_value):
    """대화형: 변환 프로세스 수. Enter/auto=자동(None). 자동 값을 함께 보여 준다."""
    auto = default_processes()
    value = prompt_value(f'변환 프로세스 수 (0=끄기, 1~16, auto=실행 중 자동 조절) [기본 auto, {auto}개에서 시작]: ', 'auto',
                         lambda v: v.lower() == 'auto' or (v.isdigit() and 0 <= int(v) <= 16))
    return None if value.lower() == 'auto' else int(value)


def describe(pool):
    if pool is None:
        return '변환 프로세스: 사용 안 함 (스레드에서 변환)'
    return f'변환 프로세스 {pool.processes}개 (HTML/위키 변환·보존 검사를 별도 프로세스에서 실행)'


def summary(pool):
    if pool is None:
        return ''
    stats = pool.stats
    return (f'[CPU-POOL] 프로세스 변환 {stats["offloaded"]:,}건 · 첨부 포함 2단계 {stats["two_pass"]:,}건 · '
            f'스레드 대체 {stats["fallback"]:,}건' + (f' · 개수 조절 {stats["resized"]}회 (최종 {pool.processes}개)'
                                                    if stats.get('resized') else '') + (' · 풀 중단됨' if pool.broken else ''))


def _call_key(reference, image=True, width=None, height=None):
    return (reference, bool(image), width, height)


# ---------------------------------------------------------------------------
# 하위 프로세스에서 실행되는 함수 (모듈 최상위여야 pickle 가능)
# ---------------------------------------------------------------------------
def _convert_job(content, resolved):
    """Returns ('ok', document, warnings, calls) | ('mismatch',) | ('error',)."""
    from migration_content import source_to_adf
    calls, warnings = [], []

    def resolver(reference, *, image=True, width=None, height=None):
        key = _call_key(reference, image, width, height)
        index = len(calls)
        calls.append(key)
        if resolved is None:
            return dict(_STAND_IN, content=[dict(_STAND_IN['content'][0])])
        if index >= len(resolved) or resolved[index][0] != key:
            raise _Mismatch()
        return resolved[index][1]

    try:
        document = source_to_adf(content, resolver, warnings)
    except _Mismatch:
        return ('mismatch',)
    except BaseException:
        return ('error',)
    return ('ok', document, warnings, calls)


def _error_payload(error):
    """하위 프로세스의 검사 실패(MigrationStageError)를 부모에서 같은 예외로 다시 만들 수 있게 넘긴다.

    예전에는 부모 스레드에서 검사를 한 번 더 돌려 예외를 재현했는데, 그 재실행이 메인 프로세스의
    CPU/메모리를 크게 쓰는 경우가 있었다. 그 밖의 예외는 기존처럼 부모에서 다시 실행해 재현한다.
    """
    from adf_validation import MigrationStageError
    if isinstance(error, MigrationStageError):
        return ('stage_error', str(error), {
            'failure_stage': getattr(error, 'failure_stage', None), 'error_type': getattr(error, 'error_type', None),
            'details': getattr(error, 'details', None), 'status_code': getattr(error, 'status_code', None),
            'jira_errors': getattr(error, 'jira_errors', None)})
    return ('error',)


def _raise_stage_error(result):
    from adf_validation import MigrationStageError
    raise MigrationStageError(result[1], **result[2])


def _preservation_job(content, document, attachments, kwargs):
    from adf_validation import check_content_preservation
    warnings = list(kwargs.pop('warnings', None) or [])
    try:
        result = check_content_preservation(content, document, attachments, warnings=warnings, **kwargs)
    except BaseException as error:
        return _error_payload(error)
    return ('ok', result, warnings)


def _validate_job(document, kwargs):
    from adf_validation import validate_adf_document
    try:
        return ('ok', validate_adf_document(document, **kwargs))
    except BaseException as error:
        return _error_payload(error)


_RSS_EVERY = 20
_calls_in_child = 0


def _timed_call(fn, args):
    """하위 프로세스에서 fn 을 실행하고 (계산 시간, 결과, pid, 메모리MB|None)를 돌려준다.

    계산 시간은 자동 조절(사용률)에, 메모리는 성능 로그(하위 프로세스 메모리 합)에 쓴다.
    메모리 조회는 20번에 한 번만 한다.
    """
    global _calls_in_child
    import time
    started = time.perf_counter()
    result = fn(*args)
    elapsed = time.perf_counter() - started
    _calls_in_child += 1
    rss = None
    if _calls_in_child % _RSS_EVERY == 1:
        try:
            from perf_log import rss_mb
            rss = rss_mb()
        except Exception:
            rss = None
    return elapsed, result, os.getpid(), rss


def _warm_up():
    # 첫 작업이 import 시간을 떠안지 않도록 무거운 모듈을 미리 불러 둔다.
    import migration_content  # noqa: F401
    import adf_validation  # noqa: F401


# ---------------------------------------------------------------------------
# 부모 프로세스
# ---------------------------------------------------------------------------
class CpuPool:
    def __init__(self, processes):
        self.processes = max(1, int(processes))
        self.executor = self._new_executor(self.processes)
        self.broken = False
        self._lock = threading.Lock()
        self.stats = {'offloaded': 0, 'two_pass': 0, 'fallback': 0, 'resized': 0}
        self._timing = {'jobs': 0, 'compute': 0.0, 'waited': 0.0}
        self._retired = []
        self._child_rss = {}      # pid -> (MB, 기록 시각)

    # 하위 프로세스 하나가 이만큼 처리하면 새 프로세스로 교체한다 (메모리 단편화/누적 방지).
    MAX_TASKS_PER_CHILD = 500

    @classmethod
    def _new_executor(cls, processes):
        # fork 는 스레드가 도는 프로세스에서 위험하므로 항상 spawn 을 쓴다.
        options = dict(max_workers=processes, mp_context=multiprocessing.get_context('spawn'), initializer=_warm_up)
        try:
            return ProcessPoolExecutor(max_tasks_per_child=cls.MAX_TASKS_PER_CHILD, **options)
        except TypeError:          # Python 3.10 이하
            return ProcessPoolExecutor(**options)

    def children_rss_mb(self):
        """최근 90초 안에 보고한(=살아 있는) 하위 프로세스 메모리 합(MB). 교체된 프로세스는 곧 빠진다. 보고가 없으면 None."""
        now = time.monotonic()
        with self._lock:
            for pid in [pid for pid, (_, at) in self._child_rss.items() if now - at > 90]:
                del self._child_rss[pid]
            values = [mb for mb, _ in self._child_rss.values()]
        return round(sum(values), 1) if values else None

    def resize(self, processes):
        """프로세스 수를 바꾼다. 새 풀로 교체하고, 이전 풀은 진행 중인 작업을 마친 뒤 종료된다."""
        processes = max(1, int(processes))
        with self._lock:
            if processes == self.processes or self.broken:
                return
            old, self.executor, self.processes = self.executor, self._new_executor(processes), processes
            self.stats['resized'] += 1
            self._retired.append(old)
        old.shutdown(wait=False)

    def timing(self):
        """누적 {'jobs', 'compute'(하위 프로세스 계산 초), 'waited'(워커가 기다린 초)} — 자동 조절용."""
        with self._lock:
            return dict(self._timing)

    def close(self):
        with self._lock:
            executors, self._retired = [self.executor, *self._retired], []
        for executor in executors:
            executor.shutdown(wait=True, cancel_futures=True)

    def _submit(self, fn, *args):
        """Run fn in a child process. None if the pool is unusable (caller runs in-thread)."""
        if self.broken:
            return None
        started = time.perf_counter()
        try:
            while True:
                with self._lock:
                    executor = self.executor
                try:
                    future = executor.submit(_timed_call, fn, args)
                    break
                except RuntimeError:
                    # resize() 가 방금 이전 풀을 닫았다면 새 풀로 다시 보낸다.
                    with self._lock:
                        replaced = executor is not self.executor
                    if not replaced:
                        raise
            compute, result, pid, rss = future.result()
            waited = time.perf_counter() - started
            with self._lock:
                self._timing['jobs'] += 1
                self._timing['compute'] += compute
                self._timing['waited'] += waited
                if rss is not None:
                    self._child_rss[pid] = (rss, time.monotonic())
            return result
        except (BrokenProcessPool, RuntimeError, OSError) as error:
            with self._lock:
                if not self.broken:
                    self.broken = True
                    print(f'[CPU-POOL] 변환 프로세스를 사용할 수 없어 이후에는 스레드에서 변환합니다 ({type(error).__name__}: '
                          f'{str(error)[:160]})', file=sys.stderr, flush=True)
            return None

    def _count(self, key):
        with self._lock:
            self.stats[key] += 1

    def convert(self, source_to_adf, content, resolver, warnings):
        """source_to_adf(content, resolver, warnings) 와 같은 결과를 하위 프로세스에서 계산한다."""
        first = self._submit(_convert_job, content, None)
        if first is None or first[0] != 'ok':
            return self._fallback(source_to_adf, content, resolver, warnings, [])
        _, document, child_warnings, calls = first
        if not calls:
            self._count('offloaded')
            warnings.extend(child_warnings)
            return document
        # 실제 첨부 처리는 이 스레드에서, 원래 순서대로 (예외도 원래처럼 여기서 전파된다).
        resolved = []
        for reference, image, width, height in calls:
            resolved.append(((reference, image, width, height),
                             resolver(reference, image=image, width=width, height=height)))
        second = self._submit(_convert_job, content, resolved)
        if second is None or second[0] != 'ok':
            return self._fallback(source_to_adf, content, resolver, warnings, resolved)
        self._count('two_pass')
        warnings.extend(second[2])
        return second[1]

    def _fallback(self, source_to_adf, content, resolver, warnings, resolved):
        """스레드에서 변환. 이미 받은 리졸버 결과는 같은 호출이면 재사용한다 (첨부 중복 업로드 방지)."""
        self._count('fallback')
        cache = {}
        for key, node in resolved:
            cache.setdefault(key, []).append(node)

        def replay(reference, *, image=True, width=None, height=None):
            nodes = cache.get(_call_key(reference, image, width, height))
            if nodes:
                return nodes.pop(0)
            return resolver(reference, image=image, width=width, height=height)

        return source_to_adf(content, replay, warnings)

    def preservation(self, check, content, document, attachments, **kwargs):
        """check_content_preservation 과 같은 결과. warnings 리스트는 제자리에서 갱신한다."""
        warnings = kwargs.get('warnings')
        payload = dict(kwargs, warnings=list(warnings or []))
        result = self._submit(_preservation_job, content, document, attachments, payload)
        if result is not None and result[0] == 'stage_error':
            if warnings is not None:
                warnings[:] = payload['warnings']
            _raise_stage_error(result)
        if result is None or result[0] != 'ok':
            return check(content, document, attachments, **kwargs)   # 원래 예외/결과를 그대로 재현
        if warnings is not None:
            warnings[:] = result[2]
        return result[1]

    def validation(self, validate, document, **kwargs):
        """validate_adf_document 과 같은 결과. 실패하면 이 스레드에서 다시 실행해 원래 예외를 그대로 낸다."""
        result = self._submit(_validate_job, document, kwargs)
        if result is not None and result[0] == 'stage_error':
            _raise_stage_error(result)
        if result is None or result[0] != 'ok':
            return validate(document, **kwargs)
        return result[1]


# 실행 중인 풀 (convert_adf/convert_adf_dc 가 실행 동안만 설정). None 이면 기존처럼 스레드에서 실행한다.
_POOL = None


def active_pool():
    return _POOL


def start(processes):
    global _POOL
    if processes and processes > 0 and _POOL is None:
        _POOL = CpuPool(processes)
    return _POOL


def stop():
    global _POOL
    pool, _POOL = _POOL, None
    if pool is not None:
        pool.close()
    return pool


def convert_source(source_to_adf, content, resolver, warnings):
    """풀이 있고 실제 변환기(테스트 mock 이 아님)일 때만 하위 프로세스로 보낸다."""
    pool = _POOL
    if pool is None or getattr(source_to_adf, '__module__', '') != 'migration_content':
        return source_to_adf(content, resolver, warnings)
    return pool.convert(source_to_adf, content, resolver, warnings)


def validate(validate_fn, document, **kwargs):
    """ADF 검증. 스키마 검사(느림)가 있을 때만 하위 프로세스로 보낸다 (구조 검사만이면 스레드에서 바로)."""
    pool = _POOL
    if (pool is None or not kwargs.get('schema', True)
            or getattr(validate_fn, '__module__', '') != 'adf_validation'):
        return validate_fn(document, **kwargs)
    return pool.validation(validate_fn, document, **kwargs)


def preserve(check, content, document, attachments, **kwargs):
    pool = _POOL
    if pool is None or getattr(check, '__module__', '') != 'adf_validation':
        return check(content, document, attachments, **kwargs)
    return pool.preservation(check, content, document, attachments, **kwargs)
