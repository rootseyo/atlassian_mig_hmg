#!/usr/bin/env python3
"""프로젝트 공통 환경설정.

모든 앱은 접속 정보와 공용 경로를 이 모듈에서 가져옵니다.

    import env
    url = env.get("JIRA_CLOUD_OPS_URL")
    token = env.require("JIRA_CLOUD_OPS_API_TOKEN", "Jira Cloud API 토큰", secret=True)
    cloud = env.jira_cloud("OPS")        # {"url", "email", "token"}
    projects = env.read_list(env.PROJECTS_FILE)

접속 정보는 저장소 루트의 .env 하나에 둡니다 (앱 폴더마다 env 파일을 두지 않습니다).
  1) 환경변수 ENV_FILE_PATH (지정했을 때만)
  2) <repo>/.env            ← 기본
  3) <repo>/env             ← 예전 이름 (있으면 읽지만 .env 로 옮기는 것을 권장)

스크립트가 따로 env 파일을 찾지 않고 env.load_file() / env.file_values() 를 쓰게 합니다.
설정 파일은 git에 올리지 않습니다. 새 키를 추가하면 .env.example에도 키 이름만 추가해 주세요.
python-dotenv가 없어도 동작합니다.
"""

from __future__ import annotations

import getpass
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
APPS_DIR = ROOT / "apps"
DATA_DIR = ROOT / "data"
COMMON_DIR = ROOT / "common"

# 여러 앱이 함께 쓰는 입력 파일
PROJECTS_FILE = DATA_DIR / "projects.txt"
CONFLUENCE_SPACES_FILE = DATA_DIR / "confluence_spaces.txt"
ID_MAPPINGS_FILE = DATA_DIR / "id-mappings.html"

_TRUE = {"1", "true", "yes", "y", "on"}
DEFAULT_ENV_FILE = ROOT / ".env"
LEGACY_ENV_FILE = ROOT / "env"
EXAMPLE_FILE = ROOT / ".env.example"


def _candidates() -> list[Path]:
    paths = []
    custom = os.environ.get("ENV_FILE_PATH")
    if custom:
        paths.append(Path(custom).expanduser())
    paths += [DEFAULT_ENV_FILE, LEGACY_ENV_FILE]
    return paths


def find_env_file() -> Path | None:
    for path in _candidates():
        if path.is_file():
            return path.resolve()
    return None


def _parse(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def load(path: str | Path | None = None, override: bool = False) -> Path | None:
    """설정 파일을 os.environ에 올립니다. 이미 있는 환경변수는 override=True일 때만 덮어씁니다."""
    target = Path(path) if path else find_env_file()
    if not target or not target.is_file():
        return None
    for key, value in _parse(target).items():
        if override or key not in os.environ:
            os.environ[key] = value
    return target


def _load_legacy_fill() -> list[str]:
    """.env 를 읽은 뒤에도 예전 env 파일이 있으면, .env 에 없는 키만 보충 (값을 잃지 않게)."""
    if ENV_FILE is None or not LEGACY_ENV_FILE.is_file() or ENV_FILE == LEGACY_ENV_FILE.resolve():
        return []
    added = []
    for key, value in _parse(LEGACY_ENV_FILE).items():
        if key not in os.environ:
            os.environ[key] = value
            added.append(key)
    return added


ENV_FILE: Path | None = load()
LEGACY_FILLED: list[str] = _load_legacy_fill()
if not os.environ.get("_ENV_LEGACY_WARNED"):
    if ENV_FILE is not None and ENV_FILE == LEGACY_ENV_FILE.resolve():
        os.environ["_ENV_LEGACY_WARNED"] = "1"  # 하위 프로세스에서 다시 출력하지 않게
        print(f"[env] 예전 이름의 설정 파일({ENV_FILE.name})을 읽었습니다. .env 로 옮겨 주세요: "
              f"python apps/tools/migrate_env.py --apply", file=sys.stderr)
    elif LEGACY_FILLED:
        os.environ["_ENV_LEGACY_WARNED"] = "1"
        print(f"[env] .env 에 없는 키 {len(LEGACY_FILLED)}개를 예전 env 파일에서 읽었습니다 "
              f"({', '.join(LEGACY_FILLED[:5])}{' ...' if len(LEGACY_FILLED) > 5 else ''}). "
              f".env 로 합치기: python apps/tools/migrate_env.py --apply", file=sys.stderr)


def env_file_path() -> Path:
    """지금 쓰는 설정 파일 경로 (없으면 만들 위치인 <repo>/.env)."""
    return ENV_FILE or DEFAULT_ENV_FILE


def load_file(path: str | Path | None = None, override: bool = False) -> Path | None:
    """스크립트용 공통 로더. path(--env-file 등)를 주면 그 파일을, 아니면 루트 .env 를 os.environ 에 올립니다.

    앱마다 env 파일을 찾던 코드는 이 함수로 바꿉니다. 돌려주는 값은 읽은 파일 경로(없으면 None).
    """
    if path:
        p = Path(path).expanduser()
        if not p.is_absolute() and not p.is_file():
            p = ROOT / p
        return load(p, override=override)
    return load(override=override) if override else ENV_FILE


def file_values(path: str | Path | None = None) -> dict[str, str]:
    """설정 파일의 키=값을 dict 로 (os.environ 은 건드리지 않음). path 가 없으면 루트 .env."""
    target = Path(path).expanduser() if path else ENV_FILE
    return _parse(target) if target and target.is_file() else {}


def get(key: str, default: str | None = None, *aliases: str) -> str | None:
    """키를 읽습니다. 없으면 aliases를 차례로 보고, 그래도 없으면 default를 돌려줍니다."""
    for name in (key, *aliases):
        value = os.environ.get(name)
        if value not in (None, ""):
            return value
    return default


def get_bool(key: str, default: bool = False) -> bool:
    value = get(key)
    return default if value is None else value.strip().lower() in _TRUE


def save(key: str, value: str, path: str | Path | None = None) -> Path:
    """키를 설정 파일 끝에 추가합니다. 파일이 없으면 <repo>/.env를 만듭니다."""
    target = Path(path) if path else env_file_path()
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    with open(target, "a", encoding="utf-8") as fh:
        fh.write(f'\n{key}="{escaped}"\n')
    os.environ[key] = value
    return target


def require(key: str, label: str | None = None, secret: bool = False,
            persist: bool = True, *aliases: str) -> str:
    """키가 없으면 대화형으로 입력받습니다. persist=True면 .env 파일에 저장합니다."""
    value = get(key, None, *aliases)
    if value:
        return value
    if not sys.stdin.isatty():
        raise SystemExit(f"[env] 필수 설정 {key} 이(가) 없습니다. .env 파일에 추가해 주세요.")
    prompt = f"{label or key} ({key}): "
    while not value:
        value = (getpass.getpass(prompt) if secret else input(prompt)).strip()
    if persist:
        where = save(key, value)
        print(f"[env] {key} 를 {where} 에 저장했습니다.")
    else:
        os.environ[key] = value
    return value


# ── 접속 정보 묶음 ────────────────────────────────────────────
# target: DC는 "STG" | "OPS", Cloud는 "SANDBOX" | "OPS"

def jira_dc(target: str = "STG") -> dict[str, str | None]:
    p = f"JIRA_DC_{target.upper()}"
    return {
        "url": get(f"{p}_URL"),
        "username": get(f"{p}_USERNAME"),
        "password": get(f"{p}_PASSWORD"),
        "token": get(f"{p}_TOKEN", None, f"{p}_API_TOKEN"),
        "email": get(f"{p}_EMAIL"),
    }


def jira_cloud(target: str = "SANDBOX") -> dict[str, str | None]:
    p = f"JIRA_CLOUD_{target.upper()}"
    return {
        "url": get(f"{p}_URL"),
        "email": get(f"{p}_ADMIN_EMAIL"),
        "token": get(f"{p}_API_TOKEN"),
    }


def conf_dc(target: str = "STG") -> dict[str, str | None]:
    p = f"CONF_DC_{target.upper()}"
    return {"url": get(f"{p}_URL"), "username": get(f"{p}_USERNAME"), "password": get(f"{p}_PASSWORD")}


def conf_cloud(target: str = "SANDBOX") -> dict[str, str | None]:
    p = f"CONF_CLOUD_{target.upper()}"
    return {"url": get(f"{p}_URL"), "email": get(f"{p}_ADMIN_EMAIL"), "token": get(f"{p}_API_TOKEN")}


def ssl_verify() -> bool:
    return get_bool("JIRA_SSL_VERIFY", False)


# ── 공용 파일 ────────────────────────────────────────────────

def read_list(path: str | Path) -> list[str]:
    """한 줄에 하나씩 적힌 목록 파일을 읽습니다. 빈 줄과 # 주석은 건너뜁니다."""
    p = Path(path)
    if not p.is_file():
        return []
    items = []
    for line in p.read_text(encoding="utf-8-sig").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            items.append(line)
    return items


# ── 예전 auth.py 호환 (작업 공유용 Confluence Cloud) ──────────────
# from env import EMAIL, API_TOKEN, DOMAIN 처럼 쓰면 필요할 때 값을 읽고,
# 값이 없으면 입력을 받습니다.
_AUTH_KEYS = {
    "EMAIL": ("CONF_EMAIL", "Confluence 계정 이메일", False, ("CONFLUENCE_EMAIL",)),
    "API_TOKEN": ("CONF_API_TOKEN", "Confluence API 토큰", True, ("CONFLUENCE_API_TOKEN",)),
    "DOMAIN": ("CONF_DOMAIN", "Confluence 도메인 (예: xxx.atlassian.net)", False, ("CONFLUENCE_DOMAIN",)),
}


def __getattr__(name: str) -> str:
    if name in _AUTH_KEYS:
        key, label, secret, aliases = _AUTH_KEYS[name]
        return require(key, label, secret, True, *aliases)
    raise AttributeError(f"module 'env' has no attribute {name!r}")


if __name__ == "__main__":
    print(f"repo root : {ROOT}")
    print(f"env file  : {ENV_FILE or '(없음) - .env.example을 복사해 .env를 만드세요'}")
    if ENV_FILE:
        keys = sorted(_parse(ENV_FILE))
        print(f"keys      : {len(keys)}개")
