import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import analyze_perf
import perf_log
from convert_adf import _PerfStats


class PerfStatsTaskTests(unittest.TestCase):
    def test_task_breakdown_is_per_thread(self):
        stats = _PerfStats()

        def job(name):
            stats.task_begin()
            stats.add(name, 1.0, network=True)
            stats.add('공통', 0.5)
            stats.throttle(2.0)
            return stats.task_end()

        with ThreadPoolExecutor(2) as pool:
            first, second = pool.map(job, ['A', 'B'])
        self.assertEqual(first, {'A': [1, 1.0], '공통': [1, 0.5], '429/5xx 대기': [1, 2.0]})
        self.assertIn('B', second)
        self.assertNotIn('A', second)
        self.assertEqual(stats.snapshot()['perf']['공통'], [2, 1.0])
        stats.add('밖', 1.0)                      # 작업 밖에서는 작업 분해에 안 들어감
        self.assertEqual(stats.task_end(), {})


class PerfLogTests(unittest.TestCase):
    def test_log_records_tasks_snapshots_and_stacks(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'perf.jsonl'
            stats = _PerfStats()
            stop = threading.Event()
            log = perf_log.PerfLog(path, perf=stats, state=lambda: {'processed': 3, 'done': 3, 'elapsed': 1.0, 'workers': 2},
                                   meta={'workers': 2}, interval=0.2, sample_every=0.05)
            with ThreadPoolExecutor(1) as pool:
                future = pool.submit(stop.wait, 2)
                time.sleep(0.4)
                stop.set()
                future.result()
            log.task('A-1', 3.0, {'DC 다운로드': [2, 1.0]}, rows=1, chars=10)
            log.close()
            records = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
        kinds = [record['type'] for record in records]
        self.assertEqual(kinds[0], 'start')
        self.assertEqual(kinds[-1], 'final')
        self.assertIn('snapshot', kinds)
        task = next(record for record in records if record['type'] == 'task')
        self.assertEqual(task['untracked'], 2.0)
        self.assertEqual(task['calls'], {'DC 다운로드': 2})
        stacks = [item for record in records if record['type'] in ('snapshot', 'final') for item in record['stacks']]
        self.assertTrue(any(role == 'worker' for role, _, _ in stacks))
        self.assertTrue(all(isinstance(record.get('cpu_pct'), int) for record in records if record['type'] == 'final'))

    def test_memory_helpers_never_raise(self):
        value = perf_log.rss_mb()
        self.assertTrue(value is None or value > 0)
        memory = perf_log.system_memory()
        self.assertTrue(memory is None or memory['total_mb'] > 0)


class AnalyzePerfTests(unittest.TestCase):
    def write(self, directory):
        path = Path(directory) / 'run' / 'perf.jsonl'
        path.parent.mkdir()
        lines = [{'t': '2026-12-01T10:00:00', 'type': 'start', 'workers': 4, 'mode': 'real-run', 'cpu_count': 8}]
        for index in range(20):
            lines.append({'t': '2026-12-01T10:01:00', 'type': 'task', 'key': f'A-{index}', 'sec': 40.0 if index == 0 else 2.0,
                          'parts': {'Cloud 첨부 업로드': 30.0 if index == 0 else 0.5}, 'calls': {'Cloud 첨부 업로드': 1},
                          'untracked': 1.0, 'rows': 1, 'chars': 500, 'att': {'uploaded': 1} if index == 0 else None,
                          'status': {'SUCCEEDED': 1}})
        for minute in (1, 12, 24):
            lines.append({'t': f'2026-12-01T10:{minute:02d}:00', 'type': 'snapshot', 'elapsed': minute * 60.0, 'done': minute * 10,
                          'processed': minute * 10, 'workers': 4, 'active': 4, 'cpu_pct': 90, 'rss_mb': 300,
                          'perf': {'Cloud 첨부 업로드': [minute, minute * 10.0]}, 'throttle': [0, 0],
                          'stacks': [['worker', 'convert_adf.py:x:1 → ssl.py:read:1', 30], ['worker', '(유휴: 작업 대기)', 10]]})
        path.write_text('\n'.join(json.dumps(line, ensure_ascii=False) for line in lines) + '\n{"broken', encoding='utf-8')
        return path

    def test_summary_sections(self):
        with tempfile.TemporaryDirectory() as directory:
            text = analyze_perf.summarize(analyze_perf.load(self.write(directory)))
        for expected in ('작업(이슈) 20건', 'Cloud 첨부 업로드', '미측정', '가장 오래 걸린 작업', 'A-0',
                         '시간대별', 'ssl.py:read', '75.0%', '첨부 1~5'):
            self.assertIn(expected, text)

    def test_cli_writes_summary_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write(directory)
            with patch('builtins.print'):
                self.assertEqual(analyze_perf.main([str(path.parent)]), 0)
            self.assertIn('시간이 어디에', (path.parent / 'perf_summary.txt').read_text(encoding='utf-8'))

    def test_interactive_picks_latest(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write(directory)
            with patch.object(analyze_perf, 'DEFAULT_REPORT_DIR', directory), \
                 patch.object(analyze_perf, 'latest_logs', lambda: [path]), \
                 patch('builtins.input', side_effect=['']), patch('builtins.print'):
                self.assertEqual(analyze_perf.interactive_path(), path)


if __name__ == '__main__':
    unittest.main()


class PsutilLookupCachedTest(unittest.TestCase):
    def test_missing_psutil_is_imported_only_once(self):
        import builtins
        import perf_log
        perf_log._PSUTIL.clear()
        real_import, calls = builtins.__import__, []

        def fake_import(name, *args, **kwargs):
            if name == 'psutil':
                calls.append(name)
                raise ImportError('no psutil')
            return real_import(name, *args, **kwargs)

        try:
            with patch('builtins.__import__', fake_import):
                for _ in range(5):
                    perf_log.rss_mb()
        finally:
            perf_log._PSUTIL.clear()
        self.assertEqual(calls, ['psutil'])
