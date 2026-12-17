#!/usr/bin/env python3
"""디버깅 묶음 보내기 — 이 PC 상태·로그·결과 파일을 zip 하나로 묶어 전송 페이지에 올립니다.

운영환경에서 문제가 생겼을 때, 개발 PC 가 같은 상황을 볼 수 있게 보내는 용도입니다.

    python main.py debug                                   # 대화형 (무엇을 넣을지 물어봄)
    python main.py debug apps/verification/output          # 폴더·파일 추가
    python main.py debug --run "python main.py --check"    # 명령 실행 결과(stdout/stderr)도 담기
    python main.py debug apps/wave/output --no-upload      # 묶기만 (local/bundle/ 에 저장)

항상 담는 것 (DEBUG_INFO.json · debug/ 폴더)
  * PC·OS·Python 버전, 저장소 위치, 설치된 묶음 버전(REPO_MANIFEST), git 상태(있으면)
  * 설정 파일 위치와 키 이름 목록 — 값은 담지 않고 '있음/비어 있음'만
  * python main.py --check 결과, local/sync_log.jsonl 최근 기록, 백업 목록

안전장치
  * .env · env · auth.py · .env.* 는 넣지 않습니다.
  * 담는 텍스트에서 설정 파일의 비밀값(TOKEN·PASSWORD·SECRET·COOKIE·KEY 등)과
    Atlassian 토큰·개인키 모양 문자열을 [REDACTED] 로 가립니다.
  * output/ 결과에는 고객 데이터가 있을 수 있습니다 — 필요한 파일만 고르세요.

받는 쪽(개발 PC):  python apps/transfer/download.py  → local/debug_inbox/<묶음이름>/ 에 풀림
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pack_repo as pk  # noqa: E402  (ROOT, 토큰 패턴, TEXT_SUFFIXES)
from common.cli import confirm, is_interactive, prompt_value  # noqa: E402

import env  # noqa: E402

ROOT = pk.ROOT
OUT_DIR = pk.DEFAULT_OUT
FORBIDDEN_NAMES = {".env", "env", "auth.py"}
SECRET_KEY_RE = re.compile(r"(TOKEN|PASSWORD|PASSWD|SECRET|COOKIE|API_KEY|PRIVATE|CREDENTIAL|_KEY$|_PW$)", re.I)
SKIP_DIRS = {".git", "__pycache__", "venv", ".venv", "node_modules", "backup_repo", "sync_inbox", "debug_inbox"}
MAX_FILE = 20 * 1024 * 1024
TEXT_EXTRA = {".log", ".csv", ".jsonl", ".out", ".err", ".xml", ".tsv"}
REDACTED = b"[REDACTED]"


# ── 비밀값 가리기 ────────────────────────────────────────────

def secret_values() -> list[bytes]:
    """설정 파일에서 비밀로 보이는 키의 값 (6자 이상). 긴 값부터 가리도록 정렬."""
    vals = set()
    for path in {env.env_file_path(), env.LEGACY_ENV_FILE}:
        if path and Path(path).is_file():
            for k, v in env._parse(Path(path)).items():
                if SECRET_KEY_RE.search(k) and len(v) >= 6:
                    vals.add(v)
    for k, v in os.environ.items():
        if SECRET_KEY_RE.search(k) and len(v) >= 6:
            vals.add(v)
    return sorted((v.encode() for v in vals), key=len, reverse=True)


def redact(data: bytes, secrets: Sequence[bytes]) -> tuple[bytes, int]:
    n = 0
    for s in secrets:
        if s in data:
            n += data.count(s)
            data = data.replace(s, REDACTED)
    for _, pat in pk.SECRET_PATTERNS:
        data, k = pat.subn(REDACTED, data)
        n += k
    return data, n


def is_text(path: Path) -> bool:
    return path.suffix.lower() in pk.TEXT_SUFFIXES | TEXT_EXTRA


# ── 담을 파일 고르기 ─────────────────────────────────────────

def forbidden(rel: str) -> bool:
    name = PurePosixPath(rel).name
    return name in FORBIDDEN_NAMES or name.startswith(".env.") or name.endswith(".bak") and ".env" in name


def collect(paths: Sequence[str]) -> tuple[list[tuple[Path, str]], list[str]]:
    """(실제 경로, zip 안 이름) 목록과 건너뛴 이유 목록."""
    picked: dict[str, Path] = {}
    skipped: list[str] = []
    for raw in paths:
        p = Path(raw).expanduser()
        p = (p if p.is_absolute() else Path.cwd() / p).resolve()
        if not p.exists():
            skipped.append(f"{raw} (없음)")
            continue
        try:
            base = p.relative_to(ROOT)
            prefix = ""
        except ValueError:  # 저장소 밖 파일은 external/ 아래로
            base, prefix = Path(p.name), "external/"
        items = [p] if p.is_file() else [f for f in p.rglob("*") if f.is_file()
                                          and not (set(f.relative_to(p).parts[:-1]) & SKIP_DIRS)]
        for f in items:
            rel = prefix + (base / f.relative_to(p)).as_posix() if p.is_dir() else prefix + base.as_posix()
            if forbidden(rel):
                skipped.append(f"{rel} (설정·계정 파일)")
            elif f.stat().st_size > MAX_FILE:
                skipped.append(f"{rel} ({f.stat().st_size // 1024 // 1024} MB, 20 MB 초과)")
            else:
                picked[rel] = f
    return [(f, rel) for rel, f in sorted(picked.items())], skipped


# ── 상태 정보 ────────────────────────────────────────────────

def _run(cmd: Sequence[str] | str, timeout: int = 300, shell: bool = False) -> dict:
    started = datetime.now()
    try:
        r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=timeout, shell=shell,
                           encoding="utf-8", errors="replace")
        out = {"returncode": r.returncode, "stdout": r.stdout, "stderr": r.stderr}
    except subprocess.TimeoutExpired as exc:
        out = {"returncode": None, "stdout": exc.stdout or "", "stderr": f"시간 초과 ({timeout}s)"}
    except Exception as exc:  # noqa: BLE001
        out = {"returncode": None, "stdout": "", "stderr": f"실행 실패: {exc}"}
    out["seconds"] = round((datetime.now() - started).total_seconds(), 1)
    return out


def env_summary() -> dict:
    path = env.ENV_FILE
    keys = {}
    if path and Path(path).is_file():
        keys = {k: ("있음" if v else "비어 있음") for k, v in env._parse(Path(path)).items()}
    return {"file": str(path) if path else None, "legacy_env_exists": env.LEGACY_ENV_FILE.is_file(),
            "filled_from_legacy": list(getattr(env, "LEGACY_FILLED", [])), "keys": keys,
            "transfer_keys": {k: ("있음" if os.environ.get(k) else "없음")
                              for k in ("CONF_DOMAIN", "CONF_EMAIL", "CONF_API_TOKEN")}}


def system_info() -> dict:
    manifest = {}
    mf = ROOT / "REPO_MANIFEST.json"
    if mf.is_file():
        try:
            m = json.loads(mf.read_text(encoding="utf-8"))
            manifest = {k: m.get(k) for k in ("kind", "commit", "branch", "packed_at", "origin", "last_sync")}
            manifest["files"] = len(m.get("files", []))
        except Exception as exc:  # noqa: BLE001
            manifest = {"error": str(exc)}
    git = None
    if (ROOT / ".git").exists():
        git = {"head": _run(["git", "log", "-1", "--oneline"])["stdout"].strip(),
               "status": _run(["git", "status", "--short"])["stdout"]}
    backups = sorted(p.name for p in (ROOT / "local" / "backup_repo").glob("*.zip"))[-20:] \
        if (ROOT / "local" / "backup_repo").is_dir() else []
    return {"host": platform.node(), "os": platform.platform(), "python": sys.version.split()[0],
            "python_exe": sys.executable, "cwd": str(Path.cwd()), "repo": str(ROOT),
            "created_at": datetime.now().isoformat(timespec="seconds"), "installed": manifest, "git": git,
            "env": env_summary(), "recent_backups": backups,
            "apps": sorted(p.parent.name for p in (ROOT / "apps").glob("*/main.py") if p.parent.name != "_template")}


def tail(path: Path, lines: int = 50) -> str:
    if not path.is_file():
        return ""
    return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]) + "\n"


# ── 묶기·보내기 ──────────────────────────────────────────────

def build(paths: Sequence[str], runs: Sequence[str], note: str, out_dir: Path = OUT_DIR) -> tuple[Path, dict]:
    files, skipped = collect(paths)
    secrets = secret_values()
    info = system_info()
    info["note"] = note
    info["included"] = [rel for _, rel in files]
    info["skipped"] = skipped
    extra: dict[str, bytes] = {
        "debug/main_check.txt": (lambda r: (r["stdout"] + r["stderr"]).encode())(
            _run([sys.executable, "main.py", "--check"], timeout=120)),
        "debug/sync_log_tail.jsonl": tail(ROOT / "local" / "sync_log.jsonl").encode(),
    }
    info["runs"] = []
    for i, cmd in enumerate(runs, 1):
        r = _run(cmd, timeout=1800, shell=True)
        extra[f"debug/run_{i}.txt"] = (f"$ {cmd}\n(종료 코드 {r['returncode']}, {r['seconds']}s)\n\n"
                                      f"── stdout ──\n{r['stdout']}\n── stderr ──\n{r['stderr']}").encode()
        info["runs"].append({"cmd": cmd, "returncode": r["returncode"], "seconds": r["seconds"],
                             "file": f"debug/run_{i}.txt"})

    out_dir.mkdir(parents=True, exist_ok=True)
    host = re.sub(r"[^\w\-]", "-", platform.node())[:30] or "pc"
    out = out_dir / f"debug_{host}_{datetime.now():%Y%m%d_%H%M%S}.zip"
    redacted = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in extra.items():
            data, n = redact(data, secrets)
            redacted += n
            z.writestr(name, data)
        for f, rel in files:
            data = f.read_bytes()
            if is_text(f):
                data, n = redact(data, secrets)
                redacted += n
            z.writestr(rel, data)
        info["redacted"] = redacted
        body, n = redact(json.dumps(info, ensure_ascii=False, indent=2).encode(), secrets)
        z.writestr("DEBUG_INFO.json", body)
    return out, info


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="*", help="함께 담을 파일·폴더 (예: apps/verification/output, run.log)")
    ap.add_argument("--run", action="append", default=[], metavar="CMD",
                    help='실행 결과를 담을 명령 (저장소 폴더에서 실행, 여러 번 가능) 예: --run "python env.py"')
    ap.add_argument("--note", default="", help="메모 (무슨 문제인지 한 줄)")
    ap.add_argument("--no-upload", action="store_true", help="묶기만 하고 올리지 않음")
    ap.add_argument("--page-id", help="전송 페이지 ID (기본: send_file 의 기본 페이지)")
    ap.add_argument("--yes", "-y", action="store_true", help="확인 없이 진행")
    return ap


def wizard(args: argparse.Namespace) -> argparse.Namespace:
    print("\n=== 디버깅 묶음 보내기 ===")
    print("PC·설정 키 이름(값 제외)·main.py --check·sync 기록은 항상 담습니다.")
    raw = prompt_value("함께 담을 파일·폴더 (여러 개는 ; 로 구분, 없으면 엔터)", None)
    args.paths = [p.strip() for p in (raw or "").split(";") if p.strip()]
    cmd = prompt_value("실행 결과를 담을 명령 (없으면 엔터)  예) python apps/wave/wave_2_jira_projects.py --dry-run", None)
    args.run = [cmd] if cmd else []
    args.note = prompt_value("메모 (무슨 문제인지 한 줄, 없으면 엔터)", None) or ""
    args.no_upload = not confirm("묶은 뒤 전송 페이지에 올릴까요?", True)
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    interactive = argv is None and is_interactive() and not args.yes
    if interactive and not (args.paths or args.run):
        args = wizard(args)

    out, info = build(args.paths, args.run, args.note)
    size = out.stat().st_size
    print(f"\n묶음: {out}  ({size / 1024:,.0f} KB)")
    print(f"  담은 파일 {len(info['included'])}개 · 실행 결과 {len(info['runs'])}개 · 가린 비밀값 {info['redacted']}곳")
    for s in info["skipped"]:
        print(f"  건너뜀: {s}")
    for r in info["runs"]:
        print(f"  실행: {r['cmd']}  → 종료 코드 {r['returncode']} ({r['seconds']}s)")
    t = info["env"]["transfer_keys"]
    print(f"  설정: {info['env']['file']}  (CONF_EMAIL {t['CONF_EMAIL']}, CONF_API_TOKEN {t['CONF_API_TOKEN']})")
    cmd_line = " ".join(["python main.py debug", *args.paths, *[f'--run "{c}"' for c in args.run]]
                        + ([f'--note "{args.note}"'] if args.note else []))

    if args.no_upload:
        print(f"\n올리지 않았습니다. 같은 작업 한 줄: {cmd_line} --no-upload")
        return 0
    if interactive and not confirm(f"{out.name} 을 전송 페이지에 올릴까요?", True):
        print("올리지 않았습니다 (파일은 남아 있음).")
        return 1
    import send_file  # noqa: E402  (import 시 접속 정보를 읽음)
    send_file.upload_file_to_confluence(str(out), args.page_id or send_file.DEFAULT_PAGE_ID)
    print("\n개발 PC 에서:  python apps/transfer/download.py   → local/debug_inbox/ 에 풀림")
    print(f"같은 작업 한 줄: {cmd_line} --yes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
