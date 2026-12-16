"""대화형 메뉴와 스크립트 실행 도우미.

앱의 main.py에서는 이렇게 씁니다.

    from common.cli import run_app
    MENU = [
        ("Step 1. DC 데이터 추출", "step1_export.py"),
        ("Step 2. Cloud 반영 (드라이런)", "step2_import.py", ["--dry-run"]),
    ]
    if __name__ == "__main__":
        run_app(__doc__, MENU, __file__)
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Sequence

import env

QUIT_WORDS = {"q", "quit", "exit", "0"}


def child_env() -> dict[str, str]:
    """하위 스크립트에 넘길 환경변수. 루트를 PYTHONPATH에 넣어 `import env`가 되게 합니다."""
    e = os.environ.copy()
    paths = [str(env.ROOT)] + [p for p in e.get("PYTHONPATH", "").split(os.pathsep) if p]
    e["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(paths))
    if env.ENV_FILE:
        e["ENV_FILE_PATH"] = str(env.ENV_FILE)
    e.setdefault("PYTHONIOENCODING", "utf-8")
    return e


def run_script(script: str | Path, args: Sequence[str] = (), cwd: str | Path | None = None) -> int:
    script = Path(script)
    cwd = Path(cwd) if cwd else script.parent
    cmd = [sys.executable, str(script), *args]
    rel = os.path.relpath(script, env.ROOT)
    print(f"\n▶ python {rel} {' '.join(shlex.quote(a) for a in args)}".rstrip())
    print("─" * 60, flush=True)
    try:
        code = subprocess.call(cmd, cwd=str(cwd), env=child_env())
    except KeyboardInterrupt:
        code = 130
    print("─" * 60)
    print(f"◀ 종료 코드 {code}", flush=True)
    return code


def choose(title: str, labels: Sequence[str], back_label: str = "뒤로") -> int | None:
    """번호 메뉴를 보여 주고 고른 인덱스를 돌려줍니다. 뒤로/종료는 None."""
    while True:
        print(f"\n=== {title} ===")
        width = len(str(len(labels)))
        for i, label in enumerate(labels, 1):
            print(f"  {i:>{width}}) {label}")
        print(f"  {'0':>{width}}) {back_label}")
        try:
            raw = input("선택> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        if raw.lower() in QUIT_WORDS or raw == "":
            return None
        if raw.isdigit() and 1 <= int(raw) <= len(labels):
            return int(raw) - 1
        print("  번호를 다시 입력해 주세요.")


# ── 스크립트용 대화형 입력 도우미 ─────────────────────────────

def is_interactive() -> bool:
    """인자 없이 터미널에서 실행했을 때만 대화형 마법사를 띄웁니다."""
    return len(sys.argv) == 1 and sys.stdin.isatty()


def prompt_menu(title: str, options: Sequence[str], default: int = 0) -> int:
    """번호 메뉴. 엔터는 default(0부터 셈). 고른 인덱스를 돌려줍니다."""
    print(f"\n{title}")
    for i, label in enumerate(options, 1):
        mark = "  (기본)" if i - 1 == default else ""
        print(f"  {i}) {label}{mark}")
    while True:
        raw = input(f"선택 [{default + 1}]> ").strip()
        if not raw:
            return default
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return int(raw) - 1
        print("  번호를 다시 입력해 주세요.")


def prompt_value(label: str, default: str | None = None, required: bool = False) -> str:
    """값 입력. 엔터는 default. required=True면 빈 값을 받지 않습니다."""
    suffix = f" [{default}]" if default else ""
    while True:
        raw = input(f"{label}{suffix}> ").strip().strip('"').strip("'")
        value = raw or (default or "")
        if value or not required:
            return value
        print("  값을 입력해 주세요.")


def confirm(message: str, default: bool = True) -> bool:
    hint = "Y/n" if default else "y/N"
    raw = input(f"{message} [{hint}]> ").strip().lower()
    return default if not raw else raw in {"y", "yes", "ㅛ"}


def command_line(script: str, options: Sequence[tuple[str, str | None]]) -> str:
    """대화형으로 고른 설정을 다음에 그대로 쓸 수 있는 한 줄 명령으로 만듭니다."""
    parts = ["python", script]
    for flag, value in options:
        if value is None:
            parts.append(flag)
        elif value != "":
            parts += [flag, shlex.quote(str(value))]
    return " ".join(parts)


def _normalize(item) -> tuple[str, str, list[str]]:
    if isinstance(item, dict):
        return item["label"], item["script"], list(item.get("args", []))
    label, script, *rest = item
    return label, script, list(rest[0]) if rest else []


def run_app(doc: str | None, menu: Sequence, app_file: str, cwd: str | Path | None = None) -> None:
    """앱 메뉴를 반복해서 보여 주고 고른 스크립트를 실행합니다.

    작업 폴더는 기본적으로 스크립트가 있는 폴더입니다. 루트 기준 경로를 인자로 받는 앱은 cwd=env.ROOT 를 넘깁니다.
    """
    app_dir = Path(app_file).resolve().parent
    title = (doc or app_dir.name).strip().splitlines()[0]
    items = [_normalize(m) for m in menu]

    if len(sys.argv) > 1:  # python main.py <번호|스크립트명> [인자...]
        key, extra = sys.argv[1], sys.argv[2:]
        for i, (label, script, args) in enumerate(items, 1):
            if key in (str(i), script, Path(script).stem):
                sys.exit(run_script(app_dir / script, args + extra, cwd))
        sys.exit(f"메뉴에 없는 항목입니다: {key}")

    labels = [f"{label}  [{script}]" for label, script, _ in items]
    while True:
        idx = choose(title, labels, back_label="뒤로 (앱 선택으로)")
        if idx is None:
            return
        label, script, args = items[idx]
        try:
            extra = input("추가 인자 (엔터=없음)> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            continue
        run_script(app_dir / script, args + shlex.split(extra), cwd)
