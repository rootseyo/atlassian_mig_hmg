#!/usr/bin/env python3
"""작업 폴더의 불필요한 파일/폴더 정리 (보안: 이슈 데이터가 든 산출물을 남기지 않기).

인자 없이 실행하면 질문으로 안내한다:
  1) 종류별 대상 개수/크기를 보여 주고
  2) 지울 종류를 고르고 (기본: 1~4)
  3) 지울 목록을 확인한 뒤 'y' 를 입력해야 실제로 지운다.

종류
  1. 실행 결과    convert_adf_reports 등의 실행 폴더(YYYYMMDDTHHMMSS-xxxxxxxx), results.jsonl, perf.jsonl,
                  detail.log, 분석 리포트/대시보드, single_issue_reports 등 (이슈 내용 포함)
  2. 이슈 샘플    분석용으로 받은 ABC-123_*.json / ABC-123*.xml 등
  3. 백업/옛 버전 bak, ver1, examples, backup, old 폴더와 *.bak/*.orig 파일
  4. 캐시         __pycache__, .pytest_cache, .DS_Store, *.pyc
  5. 재개 기록    migration_cache.sqlite3, file_checkpoints.json (지우면 다음 실행이 처음부터) - 기본 제외
  6. 원본 데이터  data.jsonl, data.html, data_comments.jsonl, 프로젝트별 분할 데이터 - 기본 제외

질문 없이 실행 (예):
  python cleanup_workspace.py --types 1,2,3,4            # 목록만 출력 (삭제 안 함)
  python cleanup_workspace.py --types 1,2,3,4 --yes      # 바로 삭제

안전장치
  - 지정한 폴더(기본: 이 스크립트가 있는 폴더) 밖은 건드리지 않는다.
  - 심볼릭 링크는 따라가지도, 지우지도 않는다. venv, .git, tests 는 대상에서 제외한다.
  - 소스 코드(.py)는 백업 폴더(종류 3) 안에 있을 때만 지운다.
  - 삭제는 휴지통을 거치지 않으며 되돌릴 수 없다.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
from pathlib import Path

import cli_prompt

SCRIPT_DIR = Path(__file__).resolve().parent
RUN_DIR = re.compile(r'^\d{8}T\d{6}-[0-9a-f]{8}$')
ISSUE_FILE = re.compile(r'^[A-Z][A-Z0-9_]*-\d+([_.].*)?\.(json|xml|html?|txt)$')
SKIP_DIRS = {'.git', 'venv', '.venv', 'node_modules', 'tests'}

REPORT_DIRS = ('convert_adf_reports', 'convert_adf_dc_reports', 'scan_wiki_loss_reports', 'single_issue_reports',
               'preview_reports', 'screenshots')
REPORT_FILES = ('results.jsonl', 'perf.jsonl', 'perf_summary.txt', 'summary.json', 'detail.log',
                'data_dashboard.html', 'comments_dashboard.html', 'analysis_report.txt', 'comments_report.txt',
                'template_report.html', 'template_report_confluence.html', 'default_values_dashboard.html',
                'default_values.html', 'convert_adf_report.html', 'convert_adf_report.txt')
RESUME_FILES = ('migration_cache.sqlite3', 'migration_cache.sqlite3-wal', 'migration_cache.sqlite3-shm',
                'file_checkpoints.json')
BACKUP_DIRS = ('bak', 'ver1', 'examples', 'backup', 'old')
DATA_FILES = ('data.jsonl', 'data.html', 'data_comments.jsonl')
DATA_DIRS = ('data_projects', 'comment_projects', 'template_projects')

TYPES = {
    '1': '실행 결과 (이슈 내용 포함 리포트/로그)',
    '2': '이슈 샘플 파일 (ABC-123_*.json/xml)',
    '3': '백업/옛 버전 폴더 (bak, ver1, examples ...)',
    '4': '캐시 (__pycache__, .pytest_cache, .DS_Store)',
    '5': '재개 기록 (migration_cache.sqlite3, file_checkpoints.json) - 지우면 다음 실행이 처음부터',
    '6': '원본 데이터 (data.jsonl, data.html, data_comments.jsonl, 분할 데이터)',
}
DEFAULT_TYPES = '1,2,3,4'


def _inside(root: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(root)
        return True
    except ValueError:
        return False


def _walk(root: Path):
    """root 아래의 (폴더, 하위폴더 목록, 파일 목록). 링크와 제외 폴더는 건너뛴다."""
    for current, dirs, files in os.walk(root, followlinks=False):
        here = Path(current)
        dirs[:] = [name for name in dirs if name not in SKIP_DIRS and not (here / name).is_symlink()]
        yield here, dirs, [name for name in files if not (here / name).is_symlink()]


def find_targets(root: Path) -> dict[str, list[Path]]:
    """종류 번호 → 지울 경로 목록 (폴더를 지우면 그 안은 따로 세지 않는다)."""
    root = root.resolve()
    found: dict[str, list[Path]] = {key: [] for key in TYPES}

    def add(kind, path):
        if path.is_symlink() or not _inside(root, path):
            return
        if any(path == item or item in path.parents for items in found.values() for item in items):
            return
        found[kind].append(path)

    # 3. 백업 폴더 (맨 위 단계만)
    for name in BACKUP_DIRS:
        if (root / name).is_dir():
            add('3', root / name)
    # 6. 원본 데이터
    for name in DATA_FILES:
        if (root / name).is_file():
            add('6', root / name)
    for name in DATA_DIRS:
        if (root / name).is_dir():
            add('6', root / name)
    # 1/5. 리포트 폴더: 재개 기록은 남기고 나머지를 지운다.
    for name in REPORT_DIRS:
        folder = root / name
        if not folder.is_dir():
            continue
        for child in sorted(folder.iterdir()):
            if child.is_symlink():
                continue
            add('5' if child.name in RESUME_FILES else '1', child)
    for name in RESUME_FILES:
        if (root / name).is_file():
            add('5', root / name)
    # 1. 맨 위 단계의 실행 폴더/압축본과 결과 파일
    for child in sorted(root.iterdir()):
        if child.is_symlink():
            continue
        stem = child.name[:-4] if child.name.endswith('.zip') else child.name
        if RUN_DIR.match(stem):
            add('1', child)
        elif child.is_file() and (child.name in REPORT_FILES or child.suffix == '.log'):
            add('1', child)
        elif child.is_file() and ISSUE_FILE.match(child.name):
            add('2', child)
    # 3/4. 하위 폴더 전체: 백업 파일과 캐시
    for here, dirs, files in _walk(root):
        for name in list(dirs):
            if name in ('__pycache__', '.pytest_cache'):
                add('4', here / name)
                dirs.remove(name)
        for name in files:
            path = here / name
            if name == '.DS_Store' or name.endswith(('.pyc', '.pyo')):
                add('4', path)
            elif name.endswith(('.bak', '.orig', '~')):
                add('3', path)
    return found


def size_of(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    total = 0
    for here, _, files in _walk(path):
        for name in files:
            try:
                total += (here / name).stat().st_size
            except OSError:
                pass
    return total


def human(size: int) -> str:
    for unit in ('B', 'KB', 'MB', 'GB'):
        if size < 1024 or unit == 'GB':
            return f'{size:.0f}{unit}' if unit == 'B' else f'{size:.1f}{unit}'
        size /= 1024
    return f'{size:.1f}GB'


def parse_types(value: str) -> list[str]:
    keys = [key.strip() for key in re.split(r'[,\s]+', value or '') if key.strip()]
    if not keys or any(key not in TYPES for key in keys):
        raise argparse.ArgumentTypeError(f'종류는 {", ".join(TYPES)} 중에서 쉼표로 고르세요 (예: {DEFAULT_TYPES})')
    return sorted(set(keys), key=int)


def print_summary(found, root):
    print(f'\n정리 대상 폴더: {root}')
    for key, label in TYPES.items():
        items = found[key]
        print(f'  {key}. {label}: {len(items)}개, {human(sum(size_of(p) for p in items))}')


def print_list(paths, root, limit=60):
    for path in paths[:limit]:
        kind = '폴더' if path.is_dir() else '파일'
        print(f'  [{kind}] {path.relative_to(root)} ({human(size_of(path))})')
    if len(paths) > limit:
        print(f'  ... 외 {len(paths) - limit}개')


def delete(paths, root) -> tuple[int, list[str]]:
    removed, errors = 0, []
    for path in paths:
        if path.is_symlink() or not _inside(root, path) or path.resolve() == root:
            errors.append(f'{path}: 안전 조건 위반으로 건너뜀')
            continue
        try:
            if path.is_dir():
                shutil.rmtree(path)
            elif path.exists():
                path.unlink()
            removed += 1
        except OSError as error:
            errors.append(f'{path}: {error}')
    return removed, errors


def build_parser():
    parser = argparse.ArgumentParser(description='작업 폴더의 불필요한 파일/폴더 정리 (실행 결과, 이슈 샘플, 백업, 캐시)')
    parser.add_argument('--root', default=str(SCRIPT_DIR), help='정리할 폴더 (기본: 스크립트가 있는 폴더)')
    parser.add_argument('--types', default=DEFAULT_TYPES,
                        help='지울 종류 번호, 쉼표 구분 (기본 1,2,3,4). '
                             + ' / '.join(f'{k}={v.split(" (")[0]}' for k, v in TYPES.items()))
    parser.add_argument('--yes', action='store_true', help='확인 없이 삭제 (없으면 목록만 출력)')
    return parser


def interactive_args(parser):
    args = parser.parse_args([])
    root = Path(args.root)
    print('작업 폴더 정리 (보안: 이슈 데이터가 든 산출물 삭제)')
    print_summary(find_targets(root), root)
    picked = cli_prompt.ask(f'\n지울 종류 번호 (쉼표 구분) [기본 {DEFAULT_TYPES}]: ', DEFAULT_TYPES,
                            lambda value: _valid_types(value), f'{", ".join(TYPES)} 중에서 쉼표로 고르세요.')
    args.types = ','.join(parse_types(picked))
    args._confirm = True  # run() 에서 목록을 보여 주고 다시 확인받는다
    return args


def _valid_types(value):
    try:
        parse_types(value)
        return True
    except argparse.ArgumentTypeError:
        return False


def run(args) -> int:
    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f'폴더가 없습니다: {root}', file=sys.stderr)
        return 1
    kinds = parse_types(args.types) if isinstance(args.types, str) else list(args.types)
    found = find_targets(root)
    paths = [path for key in kinds for path in found[key]]
    if not paths:
        print('지울 대상이 없습니다.')
        return 0
    total = sum(size_of(path) for path in paths)
    print(f'\n삭제 대상 {len(paths)}개, {human(total)} (종류 {",".join(kinds)})')
    print_list(paths, root)
    if '6' in kinds:
        print('\n※ 원본 데이터(data.jsonl 등)를 지우면 step2 를 다시 실행해야 변환할 수 있습니다.')
    if '5' in kinds:
        print('※ 재개 기록을 지우면 다음 step4 실행이 모든 행을 처음부터 다시 확인합니다.')
    if getattr(args, '_confirm', False):
        if not cli_prompt.confirm('\n위 항목을 영구 삭제할까요? (되돌릴 수 없음)'):
            print('삭제하지 않았습니다.')
            return 0
    elif not args.yes:
        print('\n목록만 출력했습니다. 실제로 지우려면 --yes 를 붙여 다시 실행하세요.')
        return 0
    removed, errors = delete(paths, root)
    print(f'\n삭제 완료: {removed}개, {human(total)}')
    for line in errors:
        print(f'  [건너뜀] {line}')
    return 1 if errors else 0


def main(argv=None):
    parser = build_parser()
    try:
        if cli_prompt.is_interactive(argv):
            args = interactive_args(parser)
            command = cli_prompt.rerun_command(parser, args, 'cleanup_workspace.py', skip=('root', 'yes'))
            cli_prompt.print_rerun_command(command + '   (목록만 출력, 실제 삭제는 끝에 --yes)')
        else:
            args = parser.parse_args(argv)
            try:
                parse_types(args.types)
            except argparse.ArgumentTypeError as error:
                parser.error(str(error))
    except (EOFError, KeyboardInterrupt):
        print(cli_prompt.CANCELLED_MESSAGE, file=sys.stderr)
        return cli_prompt.CANCELLED_EXIT
    return run(args)


if __name__ == '__main__':
    sys.exit(main())
