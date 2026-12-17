#!/usr/bin/env python3
"""예전 env/.env/auth.py 를 새 구조의 루트 env 하나로 합치기 (env.py 가 읽는 파일).

예전 작업 폴더(앱마다 env, .env, auth.py 가 흩어져 있던 곳)를 훑어서 모든 키를 모으고,
값이 서로 다른 키는 골라서, 저장소 루트의 env 한 파일로 씁니다.

  * 키는 버리거나 이름을 바꾸지 않습니다. 앱 스크립트가 예전 키 이름을 그대로 읽기 때문입니다.
  * env.py 가 쓰는 표준 키(CONF_EMAIL 등)가 비어 있으면 예전 이름(CONFLUENCE_EMAIL, auth.py 의 EMAIL 등)에서 채웁니다.
  * 기본은 미리보기입니다. 쓰기 전에 기존 루트 env 를 env.<시각>.bak 로 백업합니다.
  * 화면에는 비밀 값(TOKEN/PASSWORD/COOKIE...)을 가려서 보여 줍니다.
  * 예전 파일은 지우지 않습니다. 결과를 확인한 뒤 직접 정리하세요.

인자 없이 실행하면 대화형으로 물어봅니다.
  python apps/tools/migrate_env.py
  python apps/tools/migrate_env.py --source D:\\WAVE_2 --apply
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Sequence

sys.path.insert(0, str(next(p for p in Path(__file__).resolve().parents if (p / "env.py").is_file())))
import env  # noqa: E402
from common.cli import command_line, confirm, is_interactive, prompt_menu, prompt_value  # noqa: E402

TARGET = env.env_file_path()           # 주 설정 파일 (env 가 있으면 env, 없으면 .env)
EXAMPLE = env.EXAMPLE_FILE             # 루트 .env.example
LEGACY = env.LEGACY_ENV_FILE           # 예전 이름 루트 env (있으면 가장 먼저 읽음)

SKIP_DIRS = {".git", "venv", ".venv", "node_modules", "__pycache__", "site-packages", ".pytest_cache",
             ".playwright", "output", "outputs", "results", "Lib", "Scripts"}
SECRET_RE = re.compile(r"TOKEN|PASSWORD|PASSWD|SECRET|COOKIE|_PW$|_PASS$|API_KEY|PRIVATE", re.I)
KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")

# auth.py 변수 → env 키
AUTH_PY_KEYS = {"EMAIL": "CONF_EMAIL", "API_TOKEN": "CONF_API_TOKEN", "DOMAIN": "CONF_DOMAIN"}
# 표준 키: 비어 있으면 앞에서부터 찾은 예전 키 값으로 채움 (예전 키도 그대로 남김)
CANONICAL_ALIASES = {
    "CONF_EMAIL": ["CONFLUENCE_EMAIL"],
    "CONF_API_TOKEN": ["CONFLUENCE_API_TOKEN"],
    "CONF_DOMAIN": ["CONFLUENCE_DOMAIN"],
    "JIRA_CLOUD_SANDBOX_ADMIN_EMAIL": ["JIRA_CLOUD_SANDBOX_EMAIL"],
    "JIRA_CLOUD_OPS_ADMIN_EMAIL": ["JIRA_CLOUD_OPS_EMAIL"],
}


@dataclass
class Source:
    path: Path
    kind: str                     # target | env | auth.py
    values: dict[str, str] = field(default_factory=dict)
    commented: int = 0            # 주석 처리된 후보 값 (옮기지 않음)
    error: str | None = None


@dataclass
class Plan:
    values: dict[str, str]                         # 최종 키 → 값
    origin: dict[str, str]                         # 키 → 어디서 왔는지
    conflicts: dict[str, list[tuple[str, list[str]]]]  # 키 → [(값, [출처...])]
    filled: dict[str, str]                         # 표준 키 ← 예전 키
    new_keys: list[str]                            # 기존 루트 env 에 없던 키
    changed_keys: list[str]                        # 기존 루트 env 와 값이 달라지는 키
    missing_example: list[str]                     # .env.example 에 있는데 값이 없는 키


# ── 읽기 ──────────────────────────────────────────────────────

def parse_env_text(text: str) -> tuple[dict[str, str], int]:
    values, commented = {}, 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            body = line.lstrip("#").strip()
            if "=" in body and KEY_RE.match(body.split("=", 1)[0].strip()):
                commented += 1
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if not KEY_RE.match(key):
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:  # python-dotenv 처럼 따옴표 없는 값의 ' #' 뒤는 주석
            value = value.split(" #", 1)[0].rstrip()
        values[key] = value
    return values, commented


def parse_auth_py(text: str) -> dict[str, str]:
    """auth.py 를 실행하지 않고 EMAIL/API_TOKEN/DOMAIN 문자열 상수만 읽는다."""
    out = {}
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id in AUTH_PY_KEYS and node.value.value.strip():
                    out[AUTH_PY_KEYS[t.id]] = node.value.value.strip()
    return out


def read_source(path: Path, kind: str) -> Source:
    src = Source(path, kind)
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        if kind == "auth.py":
            src.values = parse_auth_py(text)
        else:
            src.values, src.commented = parse_env_text(text)
    except (OSError, SyntaxError, ValueError) as exc:
        src.error = f"{type(exc).__name__}: {exc}"
    return src


def is_env_file(p: Path) -> str | None:
    name = p.name
    if name.endswith((".example", ".sample", ".template", ".bak")) or ".example" in name:
        return None
    if name == "auth.py":
        return "auth.py"
    if name in ("env", ".env") or name.endswith(".env") or name.startswith(".env."):
        return "env"
    return None


def discover(roots: Sequence[Path], max_depth: int = 5, exclude: Sequence[Path] = ()) -> list[Source]:
    """roots 아래의 env/.env/*.env/auth.py 를 얕은 곳부터 찾는다."""
    excluded = {p.resolve() for p in exclude}
    found: dict[Path, str] = {}
    for root in roots:
        root = root.resolve()
        if root.is_file():
            kind = is_env_file(root) or "env"
            found.setdefault(root, kind)
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            d = Path(dirpath)
            depth = len(d.relative_to(root).parts)
            dirnames[:] = sorted(n for n in dirnames
                                 if n not in SKIP_DIRS and not (d / n / "pyvenv.cfg").exists() and depth < max_depth)
            for name in sorted(filenames):
                p = (d / name).resolve()
                kind = is_env_file(p)
                if kind and p not in excluded:
                    found.setdefault(p, kind)

    def order(item: tuple[Path, str]) -> tuple:
        p, kind = item
        rel_depth = min((len(p.relative_to(r.resolve()).parts) for r in roots
                         if r.resolve() in p.parents or r.resolve() == p), default=99)
        return (rel_depth, kind == "auth.py", str(p).lower())

    return [read_source(p, k) for p, k in sorted(found.items(), key=order)]


# ── 합치기 ────────────────────────────────────────────────────

def mask(key: str, value: str) -> str:
    if not value:
        return "(빈 값)"
    if SECRET_RE.search(key):
        return f"{value[:4]}…({len(value)}자)" if len(value) > 6 else "****"
    return value if len(value) <= 60 else value[:57] + "..."


def example_keys(path: Path = EXAMPLE) -> list[str]:
    """.env.example 에서 기본값이 비어 있는 키 (= 직접 채워야 하는 키)."""
    if not path.is_file():
        return []
    vals, _ = parse_env_text(path.read_text(encoding="utf-8"))
    return [k for k, v in vals.items() if not v]


def build_plan(target: Source | None, sources: list[Source], choices: dict[str, str] | None = None,
               example: Sequence[str] = ()) -> Plan:
    """우선순위: 기존 루트 env > 찾은 순서(얕은 폴더 먼저). choices 로 충돌 값을 직접 고를 수 있음."""
    choices = choices or {}
    ordered = ([target] if target else []) + [s for s in sources if not s.error]
    seen: dict[str, dict[str, list[str]]] = {}
    for s in ordered:
        for k, v in s.values.items():
            seen.setdefault(k, {}).setdefault(v, []).append(str(s.path))

    values, origin, conflicts = {}, {}, {}
    for k, by_value in seen.items():
        non_empty = {v: srcs for v, srcs in by_value.items() if v != ""}
        pool = non_empty or by_value
        if len(non_empty) > 1:
            conflicts[k] = [(v, srcs) for v, srcs in non_empty.items()]
        chosen = choices.get(k)
        if chosen is None or chosen not in by_value:
            chosen = next(iter(pool))
        values[k], origin[k] = chosen, by_value[chosen][0]

    filled = {}
    for canon, aliases in CANONICAL_ALIASES.items():
        if values.get(canon):
            continue
        for a in aliases:
            if values.get(a):
                values[canon], origin[canon] = values[a], f"{origin[a]} ({a})"
                filled[canon] = a
                break

    before = target.values if target else {}
    new_keys = [k for k in values if k not in before]
    changed = [k for k in values if k in before and before[k] != values[k]]
    missing = [k for k in example if not values.get(k)]
    return Plan(values, origin, conflicts, filled, new_keys, changed, missing)


# ── 쓰기 ──────────────────────────────────────────────────────

def quote(value: str) -> str:
    """env.py 와 python-dotenv 가 같은 값으로 읽도록 따옴표 처리."""
    if value == "" or not re.search(r"\s|#|[\"']", value):
        return value
    if "'" not in value:
        return f"'{value}'"
    return '"' + value.replace('"', '\\"') + '"'


def render(plan: Plan, example_path: Path = EXAMPLE) -> str:
    """.env.example 의 순서·섹션 주석을 따르고, 그 밖의 키는 끝에 모은다."""
    lines = [f"# 루트 .env - {datetime.now():%Y-%m-%d %H:%M} migrate_env.py 로 생성 (git 에 올리지 마세요)", ""]
    used = set()
    if example_path.is_file():
        for raw in example_path.read_text(encoding="utf-8").splitlines():
            s = raw.strip()
            if s.startswith("# ──") or s.startswith(("# .env.example", "# env.example")) or s.startswith("#   "):
                continue  # 견본 안내문은 뺌
            if not s or s.startswith("#"):
                lines.append(raw)
                continue
            key = s.split("=", 1)[0].strip()
            if key in used:
                continue
            used.add(key)
            default = parse_env_text(s)[0].get(key, "")  # 값을 못 찾으면 .env.example 기본값
            lines.append(f"{key}={quote(plan.values.get(key) or default)}")
    extra = sorted(k for k in plan.values if k not in used)
    if extra:
        lines += ["", "# --- 예전 env 에서 옮겨 온 그 밖의 키 (앱별 설정) ---"]
        lines += [f"{k}={quote(plan.values[k])}" for k in extra]
    text = "\n".join(lines).rstrip() + "\n"
    return re.sub(r"\n{3,}", "\n\n", text)


def write_target(text: str, target: Path = TARGET) -> Path | None:
    backup = None
    if target.exists():
        backup = target.with_name(f"{target.name}.{datetime.now():%Y%m%d_%H%M%S}.bak")
        backup.write_bytes(target.read_bytes())
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, target)
    if os.name != "nt":
        os.chmod(target, 0o600)
    return backup


# ── 화면 ──────────────────────────────────────────────────────

def show_sources(target: Source | None, sources: list[Source]) -> None:
    print("\n[읽은 파일]")
    if target:
        print(f"  (기존 루트) {target.path}  키 {len(target.values)}개")
    for s in sources:
        note = f"  ! 읽기 실패: {s.error}" if s.error else f"키 {len(s.values)}개" + (
            f", 주석 처리된 후보 {s.commented}개는 옮기지 않음" if s.commented else "")
        print(f"  [{s.kind:7}] {s.path}  {note}")


def show_plan(plan: Plan) -> None:
    print(f"\n[결과 미리보기] 전체 키 {len(plan.values)}개 · 새 키 {len(plan.new_keys)}개 · "
          f"값이 바뀌는 키 {len(plan.changed_keys)}개 · 값이 갈리는 키 {len(plan.conflicts)}개")
    for canon, alias in plan.filled.items():
        print(f"  + {canon} ← {alias} 값으로 채움")
    for k in plan.changed_keys:
        print(f"  ~ {k}: {mask(k, plan.values[k])}  ({plan.origin[k]})")
    for k, opts in plan.conflicts.items():
        print(f"  ? {k}: {len(opts)}개 값 중 {mask(k, plan.values[k])} 사용 ({plan.origin[k]})")
    if plan.missing_example:
        print(f"  - .env.example 에 있으나 값이 없는 키 {len(plan.missing_example)}개: "
              f"{', '.join(plan.missing_example[:12])}{' ...' if len(plan.missing_example) > 12 else ''}")


def ask_conflicts(plan: Plan) -> dict[str, str]:
    choices = {}
    for k, opts in plan.conflicts.items():
        labels = [f"{mask(k, v)}   ← {', '.join(srcs[:2])}{' 외' if len(srcs) > 2 else ''}" for v, srcs in opts]
        current = next(i for i, (v, _) in enumerate(opts) if v == plan.values[k])
        idx = prompt_menu(f"'{k}' 값이 파일마다 다릅니다. 어느 값을 쓸까요?", labels, current)
        choices[k] = opts[idx][0]
    return choices


# ── 실행 ──────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", type=Path, action="append",
                    help="예전 작업 폴더 또는 env 파일 (여러 번 지정 가능). 없으면 루트의 예전 env 만 옮김")
    ap.add_argument("--target", type=Path, default=TARGET, help=f"쓸 파일 (기본: {TARGET})")
    ap.add_argument("--apply", action="store_true", help="실제로 씀 (없으면 미리보기만)")
    ap.add_argument("--max-depth", type=int, default=5)
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    interactive = argv is None and is_interactive()
    if interactive:
        print("\n=== 예전 env 파일 → 루트 .env 하나로 합치기 ===")
        print(f"결과 파일: {args.target}")
        if LEGACY.is_file():
            print(f"루트의 예전 이름 파일({LEGACY.name})은 자동으로 가장 먼저 옮깁니다.")
        raw = prompt_value("그 밖의 예전 작업 폴더 경로 (여러 개는 ; 로 구분, 없으면 엔터)", None)
        args.source = [Path(p.strip()).expanduser() for p in (raw or "").split(";") if p.strip()]
    args.source = args.source or []
    legacy = LEGACY.resolve() if LEGACY.is_file() and LEGACY.resolve() != args.target.resolve() else None
    if not args.source and not legacy:
        print("--source 가 필요합니다 (루트에 예전 env 도 없습니다. 인자 없이 실행하면 대화형으로 물어봅니다)")
        return 2
    missing = [p for p in args.source if not p.exists()]
    if missing:
        print(f"경로가 없습니다: {', '.join(map(str, missing))}")
        return 2

    target = read_source(args.target, "target") if args.target.is_file() else None
    sources = discover(args.source, args.max_depth, exclude=[args.target] + ([legacy] if legacy else []))
    if legacy:  # 루트의 예전 env 가 가장 우선 (기존 .env 다음)
        sources.insert(0, read_source(legacy, "env"))
    if not sources and not target:
        print("env / .env / auth.py 파일을 찾지 못했습니다.")
        return 1
    show_sources(target, sources)
    example = example_keys()
    plan = build_plan(target, sources, example=example)
    show_plan(plan)

    if interactive:
        if plan.conflicts and confirm(f"\n값이 갈리는 키 {len(plan.conflicts)}개를 하나씩 고를까요? (n = 위 기본값 사용)"):
            plan = build_plan(target, sources, ask_conflicts(plan), example)
        args.apply = confirm(f"\n{args.target} 에 쓸까요?" + (" (기존 파일은 .bak 로 백업)" if target else ""), False)

    if not args.apply:
        print("\n미리보기만 했습니다. 실제로 쓰려면 --apply 를 붙이세요.")
    else:
        backup = write_target(render(plan), args.target)
        if backup:
            print(f"\n백업: {backup}")
        print(f"저장: {args.target}  (키 {len(plan.values)}개)")
        check = env._parse(args.target)
        bad = [k for k, v in plan.values.items() if check.get(k) != v]
        if bad:
            print(f"  ! 다시 읽었을 때 값이 다른 키: {', '.join(bad)}  - 직접 확인해 주세요")
        else:
            print("  다시 읽어 확인했습니다: 모든 값 일치")
        old = [s.path for s in sources if s.values]
        if old:
            print("\n확인이 끝나면 아래 예전 파일은 정리해도 됩니다 (특히 토큰이 든 auth.py):")
            for p in old:
                print(f"  {p}")

    if interactive:
        opts = [("--source", str(p)) for p in args.source] + [("--apply", None)]
        if legacy:
            print(f"\n참고: 루트에 {LEGACY.name} 가 있으면 그 파일이 우선입니다 (.env 는 빠진 키만 보충).")
        print("\n다음에는 이 명령으로 바로 실행할 수 있습니다:")
        print("  " + command_line(str(Path(__file__).resolve().relative_to(env.ROOT)), opts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
