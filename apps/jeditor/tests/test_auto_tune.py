import unittest
from unittest.mock import patch

import auto_tune
import cpu_offload
from migration_content import source_to_adf


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def run_window(tuner, clock, rate, throttled=0, avail=None):
    clock.now += tuner.interval
    tuner.record_rows(int(rate * tuner.interval))
    return tuner.adjust(throttled, avail)


class WorkerTunerTests(unittest.TestCase):
    def make(self, start=8):
        clock = Clock()
        return auto_tune.WorkerTuner(start=start, interval=100, min_rows=10, clock=clock), clock

    def test_climbs_while_faster_then_reverts_and_holds(self):
        tuner, clock = self.make()
        speed = {8: 1.0, 12: 1.5, 16: 1.55}          # 16 부터는 5% 미만 이득
        self.assertEqual(run_window(tuner, clock, speed[8])[:2], (8, 12))        # 처음엔 늘려 봄
        self.assertEqual(run_window(tuner, clock, speed[12])[:2], (12, 16))      # 빨라짐 → 더
        old, new, reason, _ = run_window(tuner, clock, speed[16])
        self.assertEqual((old, new), (16, 12))                                   # 이득 없음 → 되돌림
        self.assertIn('되돌리고', reason)
        for _ in range(3):                                                       # 유지 구간
            self.assertEqual(run_window(tuner, clock, speed[12])[:2], (12, 12))
        self.assertEqual(run_window(tuner, clock, speed[12])[:2], (12, 16))      # 다시 늘려 봄

    def test_throttle_and_low_memory_reduce(self):
        tuner, clock = self.make(16)
        run_window(tuner, clock, 1.0)                                             # 기준 (16→20)
        old, new, reason, _ = run_window(tuner, clock, 1.0, throttled=5)
        self.assertEqual((old, new), (20, 16))
        self.assertIn('429', reason)
        old, new, reason, _ = run_window(tuner, clock, 1.0, throttled=5, avail=300)
        self.assertEqual((old, new), (16, 12))
        self.assertIn('메모리', reason)

    def test_bounds_and_waits_for_enough_rows(self):
        tuner, clock = self.make(31)
        clock.now += 100
        tuner.record_rows(3)
        self.assertIsNone(tuner.adjust())                                        # 표본 부족
        clock.now += 300
        self.assertEqual(tuner.adjust()[:2], (31, 32))                           # 오래 지나면 판단, 최대 32
        tuner2, clock2 = self.make(2)
        tuner2.last_change, tuner2.previous_rate = -4, 1.0
        self.assertEqual(run_window(tuner2, clock2, 1.0)[:2], (2, 2))            # 최소 2

    def test_average_tracks_changes(self):
        tuner, clock = self.make(8)
        run_window(tuner, clock, 1.0)       # 0~100s: 8개, 이후 12개
        clock.now = 200
        self.assertAlmostEqual(tuner.average(), 10.0)

    def test_parse_workers(self):
        self.assertEqual(auto_tune.parse_workers('AUTO'), 'auto')
        self.assertEqual(auto_tune.parse_workers('12'), 12)
        with self.assertRaises(Exception):
            auto_tune.parse_workers('many')


class FakePool:
    def __init__(self, processes):
        self.processes, self.broken, self.data = processes, False, {'jobs': 0, 'compute': 0.0, 'waited': 0.0}

    def timing(self):
        return dict(self.data)

    def resize(self, processes):
        self.processes = processes


class ProcessTunerTests(unittest.TestCase):
    def step(self, tuner, pool, clock, jobs, compute, waited, avail=8000):
        clock.now += 100
        pool.data = {'jobs': pool.data['jobs'] + jobs, 'compute': pool.data['compute'] + compute,
                     'waited': pool.data['waited'] + waited}
        return tuner.adjust(avail)

    def test_busy_grows_idle_shrinks_memory_guard(self):
        pool, clock = FakePool(2), Clock()
        tuner = auto_tune.ProcessTuner(pool, maximum=4, interval=100, clock=clock)
        self.assertEqual(self.step(tuner, pool, clock, 100, 190, 400)[:2], (2, 3))   # 95% 사용 + 대기 많음
        self.assertEqual(self.step(tuner, pool, clock, 10, 20, 20)[:2], (3, 3))       # 바꾼 직후 2구간은 유지
        self.assertEqual(self.step(tuner, pool, clock, 10, 20, 20)[:2], (3, 3))
        self.assertEqual(self.step(tuner, pool, clock, 100, 290, 600, avail=1000)[:2], (3, 3))  # 메모리 부족이면 안 늘림
        self.assertEqual(self.step(tuner, pool, clock, 10, 20, 20)[:2], (3, 2))       # 한가함
        self.assertEqual(self.step(tuner, pool, clock, 100, 150, 150, avail=300)[:2], (2, 1))  # 메모리 위험은 즉시

    def test_long_wait_with_idle_processes_does_not_grow(self):
        # 실제 로그: 사용률 1%, 대기/계산 2867% → 메인 CPU 포화이지 프로세스 부족이 아님
        pool, clock = FakePool(6), Clock()
        tuner = auto_tune.ProcessTuner(pool, maximum=7, interval=100, clock=clock)
        decisions = [self.step(tuner, pool, clock, 500, 6, 180)[:2] for _ in range(12)]
        self.assertNotIn((6, 7), decisions)
        self.assertTrue(all(new <= old for old, new in decisions))


class CpuPoolResizeTests(unittest.TestCase):
    def test_resize_keeps_converting(self):
        pool = cpu_offload.CpuPool(1)
        try:
            expected = source_to_adf('<p>a</p>', lambda *a, **k: None, [])
            self.assertEqual(pool.convert(source_to_adf, '<p>a</p>', None, []), expected)
            pool.resize(2)
            self.assertEqual(pool.processes, 2)
            self.assertEqual(pool.convert(source_to_adf, '<p>a</p>', None, []), expected)
            timing = pool.timing()
            self.assertEqual(timing['jobs'], 2)
            self.assertGreater(timing['compute'], 0)
            self.assertGreaterEqual(timing['waited'], timing['compute'])
            self.assertFalse(pool.broken)
            self.assertIn('개수 조절 1회', cpu_offload.summary(pool))
        finally:
            pool.close()


class CliAutoTests(unittest.TestCase):
    def test_auto_workers_option_and_rerun_command(self):
        import tempfile
        from pathlib import Path
        from convert_adf import build_parser, normalize_args, rerun_command
        from export_helpers import write_export, source_row
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = str(write_export(Path(directory.name) / 'data.html', [source_row()]))
        parser = build_parser()
        args = normalize_args(parser.parse_args(['--input', path, '--workers', 'auto']), parser)
        self.assertTrue(args.auto_workers)
        self.assertEqual(args.workers, auto_tune.AUTO_START_WORKERS)
        self.assertIn('--workers auto', rerun_command(parser, args))
        fixed = normalize_args(parser.parse_args(['--input', path, '--workers', '6']), parser)
        self.assertFalse(fixed.auto_workers)
        with patch('sys.stderr'), self.assertRaises(SystemExit):
            normalize_args(parser.parse_args(['--input', path, '--workers', '40']), parser)


if __name__ == '__main__':
    unittest.main()
