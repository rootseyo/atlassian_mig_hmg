"""성능 진단 로그 (결과 폴더의 perf.jsonl).

한 줄 = JSON 하나. 종류(type):
  start     실행 설정·PC 정보 (CPU 코어, 메모리, 파이썬, 워커/프로세스 수)
  task      이슈(또는 행) 하나를 처리한 시간과 항목별 분해
            sec=전체, parts={항목: 초}, calls={항목: 횟수}, untracked=항목으로 잡히지 않은 시간
  snapshot  30초마다: 누적 처리 건수·속도, 활성 스레드, CPU%, 메모리, 항목별 누적 시간,
            그리고 스레드 스택 샘플(1초마다 각 스레드가 '어디서 멈춰 있는지' 센 것)
  final     실행 종료 시 마지막 snapshot

analyze_perf.py 로 요약하면 붙여넣기 쉬운 텍스트가 나온다.
"""
import json
import os
import sys
import threading
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

FILENAME = 'perf.jsonl'
PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
_THIS_FILE = os.path.abspath(__file__)


# ---------------------------------------------------------------------------
# 메모리
# ---------------------------------------------------------------------------
_PSUTIL = []


def _psutil():
    """psutil 모듈(없으면 None). 결과를 기억한다.

    없는 모듈의 import 는 실패할 때마다 sys.path 전체를 다시 뒤지고 import 잠금을 잡는다.
    작업마다 부르면 워커 스레드들이 이 잠금에서 줄을 선다 (실측: 워커 시간의 약 7%).
    """
    if not _PSUTIL:
        try:
            import psutil
            _PSUTIL.append(psutil)
        except Exception:
            _PSUTIL.append(None)
    return _PSUTIL[0]


def rss_mb():
    """이 프로세스의 실제 메모리 사용량(MB). 알 수 없으면 None."""
    psutil = _psutil()
    if psutil is not None:
        try:
            return round(psutil.Process().memory_info().rss / 1048576, 1)
        except Exception:
            pass
    if sys.platform == 'win32':
        reader = _windows_rss_reader()
        if reader is not None:
            try:
                return reader()
            except Exception:
                return None
        return None
    try:
        with open('/proc/self/status', encoding='ascii') as status:
            for line in status:
                if line.startswith('VmRSS:'):
                    return round(int(line.split()[1]) / 1024, 1)
    except OSError:
        pass
    try:
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(peak / (1048576 if sys.platform == 'darwin' else 1024), 1)
    except Exception:
        return None


_WIN_READER = []


def _windows_rss_reader():
    """윈도우(psutil 없음): GetProcessMemoryInfo 호출 준비를 한 번만 하고 재사용한다 (이슈마다 호출하므로)."""
    if _WIN_READER:
        return _WIN_READER[0]
    reader = None
    try:
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD),
                        ('PeakWorkingSetSize', ctypes.c_size_t), ('WorkingSetSize', ctypes.c_size_t),
                        ('QuotaPeakPagedPoolUsage', ctypes.c_size_t), ('QuotaPagedPoolUsage', ctypes.c_size_t),
                        ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t), ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
                        ('PagefileUsage', ctypes.c_size_t), ('PeakPagefileUsage', ctypes.c_size_t)]
        kernel32, psapi = ctypes.windll.kernel32, ctypes.windll.psapi
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
        handle = kernel32.GetCurrentProcess()

        def reader():
            counters = Counters()
            counters.cb = ctypes.sizeof(Counters)
            if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                return round(counters.WorkingSetSize / 1048576, 1)
            return None
    except Exception:
        reader = None
    _WIN_READER.append(reader)
    return reader


def children_rss_mb():
    """변환 하위 프로세스들의 메모리 합(MB). psutil 이 있을 때만."""
    psutil = _psutil()
    if psutil is None:
        return None
    try:
        return round(sum(child.memory_info().rss for child in psutil.Process().children(recursive=True)) / 1048576, 1)
    except Exception:
        return None


def system_memory():
    """PC 전체 메모리 {'total_mb', 'avail_mb', 'used_pct'}. 알 수 없으면 None."""
    psutil = _psutil()
    if psutil is not None:
        try:
            memory = psutil.virtual_memory()
            return {'total_mb': memory.total // 1048576, 'avail_mb': memory.available // 1048576,
                    'used_pct': round(memory.percent)}
        except Exception:
            pass
    if sys.platform == 'win32':
        try:
            import ctypes

            class Status(ctypes.Structure):
                _fields_ = [('dwLength', ctypes.c_ulong), ('dwMemoryLoad', ctypes.c_ulong),
                            ('ullTotalPhys', ctypes.c_ulonglong), ('ullAvailPhys', ctypes.c_ulonglong),
                            ('ullTotalPageFile', ctypes.c_ulonglong), ('ullAvailPageFile', ctypes.c_ulonglong),
                            ('ullTotalVirtual', ctypes.c_ulonglong), ('ullAvailVirtual', ctypes.c_ulonglong),
                            ('ullAvailExtendedVirtual', ctypes.c_ulonglong)]
            status = Status()
            status.dwLength = ctypes.sizeof(Status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return {'total_mb': status.ullTotalPhys // 1048576, 'avail_mb': status.ullAvailPhys // 1048576,
                        'used_pct': int(status.dwMemoryLoad)}
        except Exception:
            pass
        return None
    try:
        values = {}
        with open('/proc/meminfo', encoding='ascii') as meminfo:
            for line in meminfo:
                name, value = line.split(':', 1)
                values[name] = int(value.split()[0])
        total, avail = values['MemTotal'] // 1024, values['MemAvailable'] // 1024
        return {'total_mb': total, 'avail_mb': avail, 'used_pct': round((1 - avail / total) * 100)}
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 스레드 스택 샘플링: 각 스레드가 지금 어느 코드에서 시간을 쓰는지
# ---------------------------------------------------------------------------
def _label(frame):
    return f'{os.path.basename(frame.f_code.co_filename)}:{frame.f_code.co_name}:{frame.f_lineno}'


def _own(frame):
    filename = os.path.abspath(frame.f_code.co_filename)
    return filename.startswith(PROJECT_DIR) and filename != _THIS_FILE and '/tests/' not in filename.replace('\\', '/')


def describe_stack(frame):
    """'우리 코드 호출부 > 우리 코드 → 실제 멈춘 곳' 형태. 유휴 워커는 '(유휴)'."""
    leaf = _label(frame)
    own = []
    current = frame
    while current is not None and len(own) < 2:
        if _own(current):
            own.append(_label(current))
        current = current.f_back
    if not own:
        current = frame
        while current is not None:
            if current.f_code.co_name == '_worker' and 'futures' in current.f_code.co_filename.replace('\\', '/'):
                return '(유휴: 작업 대기)'
            current = current.f_back
        return leaf
    path = ' > '.join(reversed(own))
    return path if own[0] == leaf else f'{path} → {leaf}'


def _role(name):
    if name.startswith('ThreadPoolExecutor'):
        return 'worker'
    if name.startswith('bulk-read'):
        return 'bulk'
    if name == 'MainThread':
        return 'main'
    return None


class PerfLog:
    def __init__(self, path, *, state=None, perf=None, meta=None, interval=30.0, sample_every=1.0):
        self.path = Path(path)
        self.file = self.path.open('a', encoding='utf-8')
        self.state, self.perf = state, perf
        self.interval, self.sample_every = interval, sample_every
        self._write_lock = threading.Lock()
        self._sample_lock = threading.Lock()
        self.samples, self.sample_count = Counter(), 0
        self._last = (time.monotonic(), time.process_time())
        self._stop = threading.Event()
        self.write({'type': 'start', **(meta or {}), 'platform': sys.platform, 'python': sys.version.split()[0],
                    'cpu_count': os.cpu_count(), 'rss_mb': rss_mb(), 'sys_mem': system_memory(),
                    'psutil': _psutil() is not None})
        self.thread = threading.Thread(target=self._loop, name='perf-log', daemon=True)
        self.thread.start()

    def write(self, record):
        line = json.dumps({'t': datetime.now().isoformat(timespec='seconds'), **record},
                          ensure_ascii=False, separators=(',', ':'), default=str)
        with self._write_lock:
            if not self.file.closed:
                self.file.write(line + '\n')
                self.file.flush()

    def task(self, key, seconds, parts, **extra):
        """parts: {항목: [횟수, 초]} (PERF.task_end())."""
        tracked = sum(value[1] for value in parts.values())
        self.write({'type': 'task', 'key': key, 'sec': round(seconds, 3),
                    'parts': {name: round(value[1], 3) for name, value in parts.items()},
                    'calls': {name: value[0] for name, value in parts.items()},
                    'untracked': round(max(0.0, seconds - tracked), 3), **extra})

    def _loop(self):
        next_snapshot = time.monotonic() + self.interval
        while not self._stop.wait(self.sample_every):
            try:
                self.sample()
                if time.monotonic() >= next_snapshot:
                    next_snapshot = time.monotonic() + self.interval
                    self.snapshot()
            except Exception as error:   # 진단 로그가 본 작업을 멈추게 하지 않는다
                self.write({'type': 'error', 'message': f'{type(error).__name__}: {error}'})

    def sample(self):
        names = {thread.ident: thread.name for thread in threading.enumerate()}
        me = threading.get_ident()
        found = []
        for ident, frame in sys._current_frames().items():
            if ident == me:
                continue
            role = _role(names.get(ident, ''))
            if role is not None:
                found.append((role, describe_stack(frame)))
        with self._sample_lock:
            self.samples.update(found)
            self.sample_count += 1

    def snapshot(self, kind='snapshot'):
        now, cpu = time.monotonic(), time.process_time()
        last_wall, last_cpu = self._last
        self._last = (now, cpu)
        with self._sample_lock:
            samples, self.samples = self.samples, Counter()
            count, self.sample_count = self.sample_count, 0
        record = {'type': kind,
                  # 100% = 코어 1개를 꽉 씀. 파이썬 스레드만이면 GIL 때문에 100% 근처가 한계.
                  'cpu_pct': round((cpu - last_cpu) / max(now - last_wall, 0.001) * 100),
                  'rss_mb': rss_mb(), 'children_rss_mb': children_rss_mb(), 'sys_mem': system_memory(),
                  'threads': threading.active_count(), 'samples': count,
                  'stacks': [[role, where, hits] for (role, where), hits in samples.most_common(80)]}
        if self.perf is not None:
            record.update(self.perf.snapshot())
        if self.state is not None:
            try:
                record.update(self.state())
            except Exception as error:
                record['state_error'] = f'{type(error).__name__}: {error}'
        self.write(record)

    def close(self):
        self._stop.set()
        self.thread.join(timeout=5)
        try:
            self.snapshot('final')
        finally:
            with self._write_lock:
                self.file.close()
