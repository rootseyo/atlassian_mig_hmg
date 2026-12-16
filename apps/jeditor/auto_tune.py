"""워커(스레드) 수와 변환 프로세스 수를 실행 중에 주기적으로 최적화한다 (auto 모드).

워커 수 (WorkerTuner) — 처리 속도(행/s)를 보며 언덕 오르기:
  * 2분(interval)마다 그 구간의 처리 속도를 잰다.
  * 늘렸더니 5% 넘게 빨라지면 더 늘리고, 아니면 이전 값으로 되돌린 뒤 몇 구간 유지한다.
  * 줄였더니 속도가 그대로(5% 이내)면 더 줄이고, 느려지면 되돌린다. (같은 속도면 적은 쪽이 서버·메모리에 유리)
  * 유지 기간이 끝나면 다시 한 번 늘려 본다 (서버 상태는 시간에 따라 바뀌므로).
  * 429/5xx 대기가 생기면 즉시 줄이고, PC 여유 메모리가 부족해도 줄인다.

변환 프로세스 수 (ProcessTuner) — 프로세스가 얼마나 바쁜지로 판단:
  * 사용률(계산 시간 / (구간 × 프로세스 수))이 높거나 워커가 빈 프로세스를 오래 기다리면 +1
    (PC 여유 메모리가 충분할 때만, 최대 CPU 코어-1).
  * 사용률이 낮으면 -1 (메모리 절약). 여유 메모리가 부족하면 -1.

판단 기록은 화면([AUTO] 줄)과 perf.jsonl(type=tune)에 남는다.
"""
import os
import threading
import time

AUTO_START_WORKERS = 8
AUTO_MIN_WORKERS = 2
AUTO_MAX_WORKERS = 32
AUTO_STEP = 4
AUTO_INTERVAL = 120.0

LOW_MEMORY_MB = 700          # PC 여유 메모리가 이보다 적으면 줄인다
PROCESS_MEMORY_MB = 1500     # 프로세스를 늘리려면 이만큼은 여유가 있어야 한다


def parse_workers(value):
    """argparse type: 'auto' 또는 1~32 정수."""
    text = str(value).strip().lower()
    if text == 'auto':
        return 'auto'
    try:
        return int(text)
    except ValueError:
        import argparse
        raise argparse.ArgumentTypeError("워커 수는 1~32 정수 또는 auto 입니다") from None


class WorkerTuner:
    def __init__(self, start=AUTO_START_WORKERS, minimum=AUTO_MIN_WORKERS, maximum=AUTO_MAX_WORKERS,
                 step=AUTO_STEP, interval=None, min_rows=20, clock=time.monotonic):
        self.minimum, self.maximum, self.step = minimum, maximum, step
        interval = AUTO_INTERVAL if interval is None else interval
        self.limit = max(minimum, min(maximum, start))
        self.interval, self.min_rows, self.clock = interval, min_rows, clock
        self._lock = threading.Lock()
        now = clock()
        self.started = self.window_start = self._area_since = now
        self._area = 0.0
        self.window_rows = 0
        self.last_change = 0          # 직전 구간에서 바꾼 양 (+step / -step / 0)
        self.previous_rate = None     # 직전 구간 속도 (바꾸기 전 개수에서 잰 값)
        self.hold = 0                 # 남은 유지 구간 수
        self._throttle_seen = None

    def record_rows(self, count):
        with self._lock:
            self.window_rows += count

    def _set_limit(self, value, now):
        self._area += self.limit * (now - self._area_since)
        self._area_since = now
        self.limit = value

    def average(self):
        """실행 동안의 평균 워커 수 (PERF 비율 계산용)."""
        now = self.clock()
        elapsed = now - self.started
        if elapsed <= 0:
            return self.limit
        return (self._area + self.limit * (now - self._area_since)) / elapsed

    def due(self):
        now = self.clock()
        elapsed = now - self.window_start
        return elapsed >= self.interval and (self.window_rows >= self.min_rows or elapsed >= self.interval * 3)

    def adjust(self, throttled_total=0, avail_mb=None):
        """구간이 끝났으면 판단해서 (old, new, reason, rate) 를 돌려준다. 아직이면 None."""
        if not self.due():
            return None
        now = self.clock()
        with self._lock:
            rows, self.window_rows = self.window_rows, 0
        rate = rows / max(now - self.window_start, 0.001)
        self.window_start = now
        throttled = 0 if self._throttle_seen is None else throttled_total - self._throttle_seen
        self._throttle_seen = throttled_total
        old = self.limit
        new, reason, probe = old, None, False   # probe: 다음 구간에서 효과를 비교할 시험적 변경

        if avail_mb is not None and avail_mb < LOW_MEMORY_MB:
            new, reason, self.hold = max(self.minimum, int(old * 0.75)), f'PC 여유 메모리 부족 ({avail_mb}MB)', 2
        elif throttled >= 3:
            new, reason, self.hold = max(self.minimum, old - self.step), f'서버 제한(429/5xx) {throttled}회', 3
        elif self.last_change > 0:
            if rate > self.previous_rate * 1.05:
                new, reason, probe = min(self.maximum, old + self.step), '늘렸더니 빨라짐 → 더 늘림', True
            else:
                new, reason, self.hold = max(self.minimum, old - self.last_change), '늘려도 빨라지지 않음 → 되돌리고 유지', 3
        elif self.last_change < 0:
            if rate >= self.previous_rate * 0.95:
                new, reason, probe = max(self.minimum, old - self.step), '줄여도 속도 유지 → 더 줄임', True
            else:
                new, reason, self.hold = min(self.maximum, old - self.last_change), '줄였더니 느려짐 → 되돌리고 유지', 3
        elif self.hold > 0:
            self.hold -= 1
        elif old < self.maximum:
            new, reason, probe = min(self.maximum, old + self.step), '더 빨라지는지 늘려 봄', True

        self.last_change = (new - old) if probe else 0
        self.previous_rate = rate
        if new != old:
            self._set_limit(new, now)
        return old, new, reason, rate


def default_max_processes():
    return max(1, min(8, (os.cpu_count() or 2) - 1))


class ProcessTuner:
    def __init__(self, pool, maximum=None, interval=None, clock=time.monotonic):
        self.pool, self.clock = pool, clock
        self.interval = AUTO_INTERVAL if interval is None else interval
        self.maximum = maximum or default_max_processes()
        self.window_start = clock()
        self._seen = pool.timing()
        self.cooldown = 0          # 바꾼 뒤 판단을 쉬는 남은 구간 수 (왕복 방지)

    def adjust(self, avail_mb=None):
        """(old, new, reason, utilization, queue_ratio) 또는 None."""
        now = self.clock()
        span = now - self.window_start
        if span < self.interval or self.pool.broken:
            return None
        self.window_start = now
        current = self.pool.timing()
        jobs = current['jobs'] - self._seen['jobs']
        compute = current['compute'] - self._seen['compute']
        waited = current['waited'] - self._seen['waited']
        self._seen = current
        old = self.pool.processes
        utilization = compute / max(span * old, 0.001)
        queue = max(0.0, waited - compute)
        queue_ratio = queue / compute if compute > 0 else 0.0
        new, reason = old, None
        # 늘리는 조건은 '하위 프로세스가 실제로 바쁨'(사용률)이 기준이다. 대기 시간만 길고 사용률이 낮으면
        # 프로세스 부족이 아니라 메인 프로세스(CPU/GIL)가 결과를 늦게 받는 것이므로 늘려도 소용없다.
        if avail_mb is not None and avail_mb < LOW_MEMORY_MB and old > 1:
            new, reason = old - 1, f'PC 여유 메모리 부족 ({avail_mb}MB)'
        elif self.cooldown > 0:
            self.cooldown -= 1
        elif jobs and (utilization > 0.8 or (utilization > 0.5 and queue_ratio > 0.3)) and old < self.maximum:
            if avail_mb is None or avail_mb >= PROCESS_MEMORY_MB:
                new, reason = old + 1, f'프로세스가 바쁨 (사용률 {utilization:.0%}, 대기/계산 {queue_ratio:.0%})'
        elif utilization < 0.3 and old > 1:
            new, reason = old - 1, f'프로세스가 한가함 (사용률 {utilization:.0%})'
        if new != old:
            self.cooldown = 2
            self.pool.resize(new)
        return old, new, reason, utilization, queue_ratio


class MemoryGuard:
    """PC 여유 메모리가 pause_mb 아래면 low()=True, resume_mb 이상 회복될 때까지 유지 (히스테리시스).

    조회는 2초에 한 번만 한다. 메모리를 알 수 없는 환경(psutil·윈도우 API 모두 없음)에서는 항상 False.
    """
    def __init__(self, pause_mb=800, resume_mb=1500, every=2.0, reader=None, clock=time.monotonic):
        self.pause_mb, self.resume_mb, self.every, self.clock = pause_mb, resume_mb, every, clock
        self.reader = reader
        self.paused, self.avail_mb, self._checked = False, None, -every

    def _read(self):
        if self.reader is not None:
            return self.reader()
        import perf_log
        return (perf_log.system_memory() or {}).get('avail_mb')

    def low(self):
        now = self.clock()
        if now - self._checked >= self.every:
            self._checked = now
            try:
                self.avail_mb = self._read()
            except Exception:
                self.avail_mb = None
            if self.avail_mb is None:
                self.paused = False
            elif self.paused:
                self.paused = self.avail_mb < self.resume_mb
            else:
                self.paused = self.avail_mb < self.pause_mb
        return self.paused
