"""대화형 실행 공통 도우미 (운영 환경에서 질문으로 안내하는 스크립트용).

모든 스크립트가 같은 규칙으로 동작하도록 한 곳에 모았다.

* 인자 없이 터미널에서 실행하면 질문 모드 (``is_interactive``).
* 터미널이 아니면(nohup, 파이프, CI) 절대 질문하지 않는다 (``can_prompt``).
* EOF(Ctrl-D)·Ctrl-C 는 "취소"다. 기본값으로 조용히 진행하지 않는다.
  ``ask``/``menu`` 는 ``EOFError``/``KeyboardInterrupt`` 를 그대로 올리고,
  호출한 main 이 ``CANCELLED_EXIT`` 로 끝낸다. ``confirm`` 은 취소를 "아니오"로 본다.
* 질문으로 고른 설정은 ``print_rerun_command`` 로 한 줄 명령을 보여 줘서
  다음부터는 질문 없이 그대로 실행할 수 있게 한다.
"""
from __future__ import annotations

import argparse
import shlex
import sys
from typing import Callable, Iterable, Mapping, Sequence

CANCELLED_EXIT = 130
CANCELLED_MESSAGE = '\n설정 입력을 취소했습니다. 요청은 수행하지 않았습니다.'


def can_prompt() -> bool:
    """표준 입력이 터미널일 때만 질문할 수 있다."""
    try:
        return sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


def is_interactive(argv: Sequence[str] | None = None) -> bool:
    """인자 없이 터미널에서 실행했을 때만 전체 질문 모드로 들어간다."""
    return argv is None and len(sys.argv) == 1 and can_prompt()


def ask(message: str, default: str | None = None, valid: Callable[[str], bool] | None = None,
        error: str = '입력값을 확인해 주세요.', *, optional: bool = False) -> str:
    """한 줄 입력. 잘못된 값은 다시 묻는다.

    ``default`` 가 있으면 Enter 는 기본값, ``optional=True`` 면 Enter 는 빈 문자열.
    EOF/Ctrl-C 는 그대로 올린다 (호출 측에서 취소 처리).
    """
    while True:
        answer = input(message).strip()
        if not answer:
            if default is not None:
                answer = default
            elif optional:
                return ''
        if answer and (valid is None or valid(answer)):
            return answer
        print(error, flush=True)


def menu(title: str, choices: Mapping[str, str], default: str = '1') -> str:
    """번호 메뉴를 보여 주고 고른 키를 돌려준다."""
    print('\n' + title)
    for number, label in choices.items():
        mark = ' (기본)' if number == default else ''
        print(f'  {number}. {label}{mark}')
    return ask(f'선택 [기본 {default}]: ', default, lambda value: value in choices,
               '표시된 번호 중 하나를 입력하세요.')


def choose(title: str, options: Sequence[tuple[str, object]], default: int = 0) -> object:
    """(라벨, 값) 목록에서 하나를 골라 값을 돌려준다."""
    keys = {str(index): label for index, (label, _) in enumerate(options, 1)}
    picked = menu(title, keys, str(default + 1))
    return options[int(picked) - 1][1]


def confirm(message: str, default: bool = False) -> bool:
    """y/n 확인. EOF/Ctrl-C 는 '아니오'로 본다 (위험한 작업을 조용히 시작하지 않도록)."""
    hint = 'Y/n' if default else 'y/N'
    try:
        answer = ask(f'{message} [{hint}]: ', 'y' if default else 'n',
                     lambda value: value.lower() in ('y', 'yes', 'n', 'no'), 'y 또는 n 을 입력하세요.')
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return answer.lower() in ('y', 'yes')


# ---------------------------------------------------------------------------
# 한 줄 재실행 명령
# ---------------------------------------------------------------------------
def _option_name(action: argparse.Action) -> str:
    long_names = [name for name in action.option_strings if name.startswith('--')]
    return (long_names or action.option_strings)[0]


def _action_parts(action: argparse.Action, value) -> list[str]:
    name = _option_name(action)
    if isinstance(action, (argparse._StoreTrueAction, argparse._StoreFalseAction, argparse._StoreConstAction)):
        return [name] if value == action.const else []
    if isinstance(action, argparse._CountAction):
        return [name] * int(value or 0)
    if isinstance(action, argparse._AppendAction) or isinstance(value, (list, tuple)):
        parts: list[str] = []
        for item in value or []:
            parts += [name, str(item)]
        return parts
    return [name, str(value)]


def rerun_command(parser: argparse.ArgumentParser, args: argparse.Namespace, script: str | None = None, *,
                  always: Iterable[str] = (), skip: Iterable[str] = (), python: str = 'python3') -> str:
    """args 중 기본값과 다른 옵션만 골라 같은 동작을 하는 한 줄 명령을 만든다.

    ``always`` 의 dest 는 기본값이어도 넣는다 (예: 대상 환경은 항상 명시).
    ``skip`` 의 dest 는 넣지 않는다 (정규화 과정에서 파생된 값 등).
    """
    always = list(always)
    skip = set(skip)
    actions = [action for action in parser._actions
               if not isinstance(action, argparse._HelpAction) and action.help != argparse.SUPPRESS
               and action.dest not in skip and hasattr(args, action.dest)]
    by_dest: dict[str, argparse.Action] = {}
    for action in actions:
        by_dest.setdefault(action.dest, action)

    parts = [python, script or parser.prog]
    for action in actions:
        if action.option_strings:
            continue
        value = getattr(args, action.dest)
        values = value if isinstance(value, (list, tuple)) else [value]
        parts += [str(item) for item in values if item not in (None, '')]

    seen: set[str] = set()
    ordered = [by_dest[dest] for dest in always if dest in by_dest]
    ordered += [action for action in actions if action.option_strings and action.dest not in always]
    for action in ordered:
        if action.dest in seen:
            continue
        value = getattr(args, action.dest)
        is_default = value == action.default or (value in (None, [], ()) and action.default in (None, [], ()))
        if is_default and action.dest not in always:
            continue
        option_parts = _action_parts(action, value)
        if option_parts:
            seen.add(action.dest)
            parts += option_parts
    return ' '.join(shlex.quote(part) for part in parts)


def print_rerun_command(command: str) -> None:
    print(f'\n다음부터는 질문 없이 이 명령으로 실행할 수 있습니다:\n  {command}\n', flush=True)
