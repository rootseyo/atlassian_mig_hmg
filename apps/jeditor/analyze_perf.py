"""perf.jsonl(convert_adf.py 성능 진단 로그)을 붙여넣기 쉬운 텍스트로 요약한다.

사용:
  python analyze_perf.py                       # 대화형: 최근 실행의 perf.jsonl 을 찾아 제안
  python analyze_perf.py <perf.jsonl 경로>      # 바로 요약
  python analyze_perf.py <경로> --recent 30     # 최근 30분 구간만 따로 보기 (기본 15)

실행 중인 로그도 요약할 수 있다 (마지막 줄이 잘려 있어도 무시).
결과는 화면에 출력하고, 같은 폴더에 perf_summary.txt 로도 저장한다.
"""
import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

import cli_prompt

DEFAULT_REPORT_DIR = 'convert_adf_reports'


def load(path):
    records = []
    with open(path, encoding='utf-8') as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except ValueError:
                continue          # 실행 중이라 잘린 마지막 줄
    return records


def latest_logs(root=DEFAULT_REPORT_DIR, limit=5):
    root = Path(root)
    if not root.is_dir():
        return []
    return sorted(root.glob('*/perf.jsonl'), key=lambda path: path.stat().st_mtime, reverse=True)[:limit]


def _time(record):
    try:
        return datetime.fromisoformat(record['t'])
    except Exception:
        return None


def _pct(part, whole):
    return f'{part / whole * 100:5.1f}%' if whole else '    -'


def _sec(value):
    if value >= 3600:
        return f'{value / 3600:.1f}h'
    if value >= 60:
        return f'{value / 60:.1f}m'
    return f'{value:.1f}s'


def _percentile(values, ratio):
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * ratio))]


def _breakdown(tasks):
    totals, calls = defaultdict(float), Counter()
    for task in tasks:
        for name, seconds in (task.get('parts') or {}).items():
            totals[name] += seconds
        for name, count in (task.get('calls') or {}).items():
            calls[name] += count
        totals['(미측정: 항목에 안 잡힌 시간)'] += task.get('untracked', 0.0)
    return totals, calls


def _stack_table(snapshots, role, top):
    hits = Counter()
    for snapshot in snapshots:
        for item_role, where, count in snapshot.get('stacks') or []:
            if item_role == role:
                hits[where] += count
    total = sum(hits.values())
    return [(where, count, total) for where, count in hits.most_common(top)], total


def load_failures(path):
    """같은 결과 폴더의 results.jsonl 에서 FAILED/VERIFICATION_FAILED 만 읽는다."""
    results = Path(path).with_name('results.jsonl')
    failures = []
    if not results.is_file():
        return None
    with open(results, encoding='utf-8') as handle:
        for line in handle:
            if '"FAILED"' not in line and '"VERIFICATION_FAILED"' not in line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if record.get('status') in ('FAILED', 'VERIFICATION_FAILED'):
                failures.append(record)
    return failures


def _failure_section(failures):
    out = ['', f'=== 실패 원인 (results.jsonl, {len(failures):,}건) ===']
    groups = defaultdict(list)
    for record in failures:
        key = (record.get('status'), record.get('failure_stage') or '-', record.get('error_type') or '-',
               record.get('http_status') or '-')
        groups[key].append(record)
    for (status, stage, error_type, http), items in sorted(groups.items(), key=lambda item: -len(item[1]))[:12]:
        sample = items[0]
        reason = str(sample.get('reason') or sample.get('error') or '').replace('\n', ' ')[:160]
        out.append(f'  {len(items):>6,}건  {status} | {stage} | {error_type} | HTTP {http}')
        out.append(f'          예: {sample.get("issue")}:{sample.get("field_name") or sample.get("field", "")} | {reason}')
    return out


def summarize(records, recent_minutes=15, failures=None):
    out = []
    add = out.append
    start = next((r for r in records if r.get('type') == 'start'), {})
    tasks = [r for r in records if r.get('type') == 'task']
    snapshots = [r for r in records if r.get('type') in ('snapshot', 'final')]
    errors = [r for r in records if r.get('type') == 'error']

    add('=== 실행 정보 ===')
    memory = start.get('sys_mem') or {}
    add(f"시작 {start.get('t', '?')} | {start.get('mode', '?')} | 버전 {start.get('version', '?')} | "
        f"{start.get('platform', '?')} 파이썬 {start.get('python', '?')} | CPU 코어 {start.get('cpu_count', '?')}")
    add(f"워커 {start.get('workers', '?')} | 프로세스 {start.get('processes', '자동') if start.get('processes') is not None else '자동'} | "
        f"batch {start.get('batch', '?')} | 대량조회 {start.get('bulk_read_size', '?')} | "
        f"PC 메모리 {memory.get('total_mb', '?')}MB (여유 {memory.get('avail_mb', '?')}MB) | psutil {start.get('psutil', '?')}")
    if snapshots:
        last = snapshots[-1]
        add(f"마지막 기록 {last.get('t')} | 경과 {_sec(last.get('elapsed', 0))} | 처리 {last.get('processed', 0):,}"
            f"/{last.get('total') or '?'} (이번 실행 처리 {last.get('done', 0):,}) | 상태 {last.get('counts')}")
        if last.get('cpu_pool'):
            add(f"CPU-POOL {last['cpu_pool']}")
        if last.get('bulk_read'):
            add(f"BULK-READ {last['bulk_read']}")
    if errors:
        add(f'진단 로그 내부 오류 {len(errors)}건: {errors[-1].get("message")}')

    if tasks:
        add('')
        add(f'=== 작업(이슈) {len(tasks):,}건: 건당 시간 ===')
        seconds = [task['sec'] for task in tasks]
        total = sum(seconds)
        add(f'합계 {_sec(total)} | 평균 {sum(seconds) / len(seconds):.1f}s | p50 {_percentile(seconds, .5):.1f}s | '
            f'p90 {_percentile(seconds, .9):.1f}s | p99 {_percentile(seconds, .99):.1f}s | 최대 {max(seconds):.1f}s')
        for limit in (30, 60, 120):
            slow = [value for value in seconds if value >= limit]
            if slow:
                add(f'  {limit}s 이상: {len(slow):,}건 ({_pct(len(slow), len(seconds)).strip()}) → 전체 시간의 {_pct(sum(slow), total).strip()}')

        add('')
        add('=== 시간이 어디에 쓰였나 (모든 작업 시간 합 기준) ===')
        totals, calls = _breakdown(tasks)
        for name, value in sorted(totals.items(), key=lambda item: -item[1]):
            count = calls.get(name)
            average = f' | {count:,}회 평균 {value / count * 1000:,.0f}ms' if count else ''
            add(f'  {_pct(value, total)}  {name:<32} {_sec(value):>8}{average}')

        add('')
        add('=== 첨부 유무 / 본문 크기별 평균 시간 ===')
        groups = defaultdict(list)
        for task in tasks:
            att = sum((task.get('att') or {}).values())
            groups['첨부 없음' if not att else ('첨부 1~5' if att <= 5 else '첨부 6개+')].append(task['sec'])
            chars = task.get('chars') or 0
            groups['본문 <10K자' if chars < 10_000 else ('본문 10K~100K자' if chars < 100_000 else '본문 100K자+')].append(task['sec'])
        for name in ('첨부 없음', '첨부 1~5', '첨부 6개+', '본문 <10K자', '본문 10K~100K자', '본문 100K자+'):
            values = groups.get(name)
            if values:
                add(f'  {name:<14} {len(values):>7,}건 | 평균 {sum(values) / len(values):6.1f}s | 시간 비중 {_pct(sum(values), total).strip()}')
        actions = Counter()
        for task in tasks:
            actions.update(task.get('att') or {})
        if actions:
            add(f'  첨부 처리 종류: {dict(actions.most_common())}')
        statuses = Counter()
        for task in tasks:
            statuses.update(task.get('status') or {})
        add(f'  결과 상태: {dict(statuses.most_common())}')

        add('')
        grown = [task for task in tasks if task.get('rss_d') is not None]
        if grown:
            add('=== 메모리를 가장 많이 늘린 작업 10건 (동시 작업 영향 포함) ===')
            for task in sorted(grown, key=lambda item: -item['rss_d'])[:10]:
                add(f"  +{task['rss_d']:,.0f}MB → {task.get('rss', 0):,.0f}MB | {task['key']} | {task['sec']:.1f}s | "
                    f"행 {task.get('rows')} | {task.get('chars', 0):,}자 | 첨부 {task.get('att') or '-'}")
            add('')
        add('=== 가장 오래 걸린 작업 15건 ===')
        for task in sorted(tasks, key=lambda item: -item['sec'])[:15]:
            parts = sorted((task.get('parts') or {}).items(), key=lambda item: -item[1])[:4]
            text = ', '.join(f'{name} {value:.1f}s' for name, value in parts)
            add(f"  {task['sec']:7.1f}s {task['key']} | 행 {task.get('rows')} | {task.get('chars', 0):,}자 | "
                f"첨부 {task.get('att') or '-'} | 미측정 {task.get('untracked', 0):.1f}s | {text}")

    tunes = [r for r in records if r.get('type') == 'tune' and r.get('old') != r.get('new')]
    if tunes:
        add('')
        add(f'=== 자동 조절 기록 (변경 {len(tunes)}회, 최근 25회) ===')
        for tune in tunes[-25:]:
            target = '워커' if tune.get('target') == 'workers' else '프로세스'
            extra = f" | 직전 {tune['rate']:.2f}건/s" if tune.get('rate') is not None else ''
            add(f"  {(_time(tune) or datetime.min).strftime('%H:%M')} {target} {tune.get('old')} → {tune.get('new')} | "
                f"{tune.get('reason')}{extra}")

    if snapshots:
        add('')
        add('=== 시간대별 (약 10분 간격) ===')
        add('  시각     경과   구간속도  활성/워커  프로세스  CPU%  메모리MB  하위MB  PC여유MB  429대기   구간에서 가장 큰 항목')
        previous = None
        for index, snapshot in enumerate(snapshots):
            is_last = index == len(snapshots) - 1
            if previous is not None and not is_last and snapshot.get('elapsed', 0) - previous.get('elapsed', 0) < 590:
                continue
            if previous is None:
                previous = {'elapsed': 0, 'done': 0, 'perf': {}, 'throttle': [0, 0]}
            span = max(snapshot.get('elapsed', 0) - previous.get('elapsed', 0), 0.001)
            rate = (snapshot.get('done', 0) - previous.get('done', 0)) / span
            deltas = {name: value[1] - (previous.get('perf') or {}).get(name, [0, 0])[1]
                      for name, value in (snapshot.get('perf') or {}).items()}
            top = sorted(deltas.items(), key=lambda item: -item[1])[:2]
            capacity = span * max(snapshot.get('workers') or 1, 1)
            top_text = ', '.join(f'{name} {_pct(value, capacity).strip()}' for name, value in top)
            throttle = (snapshot.get('throttle') or [0, 0])[1] - (previous.get('throttle') or [0, 0])[1]
            when = (_time(snapshot) or datetime.min).strftime('%H:%M')
            add(f"  {when}  {_sec(snapshot.get('elapsed', 0)):>6}  {rate:6.2f}/s  {snapshot.get('active', '?'):>4}/"
                f"{snapshot.get('workers', '?'):<4}  {snapshot.get('processes', '-'):>6}  {snapshot.get('cpu_pct', '?'):>4}  {snapshot.get('rss_mb') or '?':>8}  "
                f"{snapshot.get('children_rss_mb') or '-':>6}  {(snapshot.get('sys_mem') or {}).get('avail_mb', '?'):>8}  "
                f"{_sec(throttle):>7}   {top_text}")
            previous = snapshot

        for title, chosen in (('전체 실행', snapshots),
                              (f'최근 {recent_minutes}분', [s for s in snapshots
                                                          if s.get('elapsed', 0) >= snapshots[-1].get('elapsed', 0) - recent_minutes * 60])):
            add('')
            add(f'=== 워커 스레드가 멈춰 있던 곳 ({title}, 1초 샘플) ===')
            rows, total = _stack_table(chosen, 'worker', 20)
            for where, count, whole in rows:
                add(f'  {_pct(count, whole)}  {where}')
            if not rows:
                add('  (샘플 없음)')
            for role, label in (('main', '메인(작업 분배)'), ('bulk', '대량 조회 스레드')):
                rows, _ = _stack_table(chosen, role, 4)
                if rows:
                    add(f'  -- {label} --')
                    for where, count, whole in rows:
                        add(f'  {_pct(count, whole)}  {where}')
    if failures:
        out.extend(_failure_section(failures))
    return '\n'.join(out)


def build_parser():
    parser = argparse.ArgumentParser(description='perf.jsonl 성능 진단 로그 요약')
    parser.add_argument('path', nargs='?', help='perf.jsonl 경로 (또는 그 결과 폴더)')
    parser.add_argument('--recent', type=int, default=15, help='따로 볼 최근 구간(분), 기본 15')
    return parser


def interactive_path():
    candidates = latest_logs()
    if candidates:
        print('최근 실행의 성능 로그:')
        for index, path in enumerate(candidates, 1):
            stamp = datetime.fromtimestamp(path.stat().st_mtime).strftime('%m-%d %H:%M')
            print(f'  {index}. {path}  ({path.stat().st_size / 1048576:.1f}MB, 마지막 기록 {stamp})')
        value = cli_prompt.ask('번호 또는 perf.jsonl 경로 [기본 1]: ', '1')
        if value.isdigit() and 1 <= int(value) <= len(candidates):
            return candidates[int(value) - 1]
        return Path(value)
    return Path(cli_prompt.ask('perf.jsonl 경로 (convert_adf 결과 폴더 안에 있음): '))


def main(argv=None):
    parser = build_parser()
    interactive = cli_prompt.is_interactive(argv)
    try:
        args = parser.parse_args(argv)
        path = interactive_path() if interactive or not args.path else Path(args.path)
    except (EOFError, KeyboardInterrupt):
        print(cli_prompt.CANCELLED_MESSAGE)
        return cli_prompt.CANCELLED_EXIT
    if path.is_dir():
        path = path / 'perf.jsonl'
    if not path.is_file():
        print(f'파일이 없습니다: {path}', file=sys.stderr)
        return 1
    text = summarize(load(path), args.recent, load_failures(path))
    print(text)
    target = path.with_name('perf_summary.txt')
    target.write_text(text + '\n', encoding='utf-8')
    print(f'\n저장: {target}  ← 이 파일(또는 위 내용)을 전달해 주세요.')
    if interactive:
        cli_prompt.print_rerun_command(f'python analyze_perf.py "{path}"')
    return 0


if __name__ == '__main__':
    sys.exit(main())
