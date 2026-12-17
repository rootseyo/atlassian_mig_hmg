#!/usr/bin/env python3
"""프로젝트 공통 환경설정.

모든 앱은 접속 정보와 공용 경로를 이 모듈에서 가져옵니다.

    import env
    url = env.get("JIRA_CLOUD_OPS_URL")
    token = env.require("JIRA_CLOUD_OPS_API_TOKEN", "Jira Cloud API 토큰", secret=True)
    cloud = env.jira_cloud("OPS")        # {"url", "email", "token"}
    projects = env.read_list(env.PROJECTS_FILE)

접속 정보는 저장소 루트의 설정 파일에 둡니다 (앱 폴더마다 env 파일을 두지 않습니다).
  1) 환경변수 ENV_FILE_PATH (지정했을 때만)
  2) <repo>/env             ← 있으면 이것이 우선 (운영환경에서 관리하는 최신 파일)
  3) <repo>/.env            ← env 가 없을 때 기본. env 와 함께 있으면 env 에 없는 키만 보충
값이 빈 키(KEY=)는 없는 것으로 봅니다 — 견본에서 온 빈 칸이 실제 값을 가리지 않게.

키 이름 표준은 운영환경 env 입니다 (.env.example 참고). 코드에 남아 있는 예전 이름
(JIRA_DC_OPS_TOKEN, CONF_CLOUD_OPS_*, HMG_CONF_CLOUD_* 등)은 ALIASES 로 표준 키에서 자동으로 채웁니다.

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
LEGACY_ENV_FILE = ROOT / "env"      # 이름은 예전 그대로 두지만, 있으면 가장 우선
PRIMARY_ENV_FILE = LEGACY_ENV_FILE
EXAMPLE_FILE = ROOT / ".env.example"

# 예전 이름 → 표준(운영 env) 이름. 예전 이름이 비어 있을 때만 표준 값으로 채웁니다 (반대 방향도).
# OPS_JIRA_* / OPS_CONF_* / STG_* 는 다른 환경(OSCI 개발)이라 넣지 않습니다.
ALIASES: dict[str, str] = {
    "JIRA_DC_OPS_TOKEN": "JIRA_DC_OPS_API_TOKEN",
    "JIRA_DC_STG_TOKEN": "JIRA_DC_STG_API_TOKEN",
    "CONF_CLOUD_OPS_URL": "JIRA_CLOUD_OPS_URL",
    "CONF_CLOUD_OPS_ADMIN_EMAIL": "JIRA_CLOUD_OPS_ADMIN_EMAIL",
    "CONF_CLOUD_OPS_API_TOKEN": "JIRA_CLOUD_OPS_API_TOKEN",
    "CONF_CLOUD_SANDBOX_URL": "JIRA_CLOUD_SANDBOX_URL",
    "CONF_CLOUD_SANDBOX_ADMIN_EMAIL": "JIRA_CLOUD_SANDBOX_ADMIN_EMAIL",
    "CONF_CLOUD_SANDBOX_API_TOKEN": "JIRA_CLOUD_SANDBOX_API_TOKEN",
    "HMG_CONF_CLOUD_URL": "JIRA_CLOUD_OPS_URL",            # hmg.atlassian.net (Jira·Confluence 같은 사이트)
    "HMG_CONF_CLOUD_EMAIL": "JIRA_CLOUD_OPS_ADMIN_EMAIL",
    "HMG_CONF_CLOUD_API_TOKEN": "JIRA_CLOUD_OPS_API_TOKEN",
}


def _candidates() -> list[Path]:
    paths = []
    custom = os.environ.get("ENV_FILE_PATH")
    if custom:
        paths.append(Path(custom).expanduser())
    paths += [PRIMARY_ENV_FILE, DEFAULT_ENV_FILE]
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


def _set(key: str, value: str, override: bool) -> bool:
    if value == "":
        return False  # 빈 값은 없는 것으로 (견본 빈 칸이 다른 파일의 값을 가리지 않게)
    if override or not os.environ.get(key):
        os.environ[key] = value
        return True
    return False


def apply_aliases() -> list[str]:
    """예전 이름 ↔ 표준 이름 중 한쪽만 있으면 다른 쪽을 채웁니다. 채운 키 목록을 돌려줍니다."""
    filled = []
    for old, new in ALIASES.items():
        if not os.environ.get(old) and os.environ.get(new):
            os.environ[old] = os.environ[new]
            filled.append(old)
        elif not os.environ.get(new) and os.environ.get(old):
            os.environ[new] = os.environ[old]
            filled.append(new)
    return filled


def load(path: str | Path | None = None, override: bool = False) -> Path | None:
    """설정 파일을 os.environ에 올립니다. 이미 있는 환경변수는 override=True일 때만 덮어씁니다."""
    target = Path(path) if path else find_env_file()
    if not target or not target.is_file():
        return None
    for key, value in _parse(target).items():
        _set(key, value, override)
    return target


def _fill_from_secondary() -> list[str]:
    """주 파일(env)을 읽은 뒤 다른 쪽(.env)에서 주 파일에 없거나 빈 키만 보충."""
    if ENV_FILE is None:
        return []
    other = DEFAULT_ENV_FILE if ENV_FILE == PRIMARY_ENV_FILE.resolve() else PRIMARY_ENV_FILE
    if not other.is_file() or other.resolve() == ENV_FILE:
        return []
    return [k for k, v in _parse(other).items() if _set(k, v, False)]


ENV_FILE: Path | None = load()
SECONDARY_FILLED: list[str] = _fill_from_secondary()
LEGACY_FILLED = SECONDARY_FILLED  # 예전 이름 호환
ALIAS_FILLED: list[str] = apply_aliases()


def env_file_path() -> Path:
    """지금 쓰는 주 설정 파일 경로 (env 가 있으면 env, 없으면 .env — 둘 다 없으면 만들 위치인 .env)."""
    return ENV_FILE or DEFAULT_ENV_FILE


def load_file(path: str | Path | None = None, override: bool = False) -> Path | None:
    """스크립트용 공통 로더. path(--env-file 등)를 주면 그 파일을, 아니면 루트 .env 를 os.environ 에 올립니다.

    앱마다 env 파일을 찾던 코드는 이 함수로 바꿉니다. 돌려주는 값은 읽은 파일 경로(없으면 None).
    """
    if path:
        p = Path(path).expanduser()
        if not p.is_absolute() and not p.is_file():
            p = ROOT / p
        out = load(p, override=override)
        apply_aliases()
        return out
    if override:
        load(override=True)
        apply_aliases()
    return ENV_FILE


def file_values(path: str | Path | None = None) -> dict[str, str]:
    """설정 파일의 키=값을 dict 로 (os.environ 은 건드리지 않음).

    path 가 없으면 루트 설정 전체: 주 파일(env) 값 + 다른 쪽(.env)에만 있는 값 + 별칭. 빈 값은 뺍니다.
    """
    if path:
        target = Path(path).expanduser()
        return _parse(target) if target.is_file() else {}
    merged: dict[str, str] = {}
    for f in (ENV_FILE, DEFAULT_ENV_FILE, PRIMARY_ENV_FILE):
        if f and Path(f).is_file():
            for k, v in _parse(Path(f)).items():
                if v != "" and not merged.get(k):
                    merged[k] = v
    for old, new in ALIASES.items():
        if not merged.get(old) and merged.get(new):
            merged[old] = merged[new]
        elif not merged.get(new) and merged.get(old):
            merged[new] = merged[old]
    return merged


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
    """키를 주 설정 파일(env, 없으면 .env) 끝에 추가합니다. 파일이 없으면 <repo>/.env를 만듭니다."""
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
        raise SystemExit(f"[env] 필수 설정 {key} 이(가) 없습니다. {env_file_path()} 에 추가해 주세요.")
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


def check_keys() -> dict[str, list[str]]:
    """.env.example 의 표준 키 중 값이 없는 것 / 설정에만 있는 비표준 키 (값은 보지 않음)."""
    example = [k for k in _parse(EXAMPLE_FILE)] if EXAMPLE_FILE.is_file() else []
    have = file_values()
    return {"missing": [k for k in example if not have.get(k)],
            "extra": sorted(k for k in have if k not in example and k not in ALIASES)}


if __name__ == "__main__":
    print(f"repo root : {ROOT}")
    print(f"env file  : {ENV_FILE or '(없음) - .env.example을 복사해 env(또는 .env)를 만드세요'}")
    if ENV_FILE:
        print(f"keys      : {len(file_values())}개 (값 있는 키, 별칭 포함)")
        if SECONDARY_FILLED:
            print(f"보충      : 다른 설정 파일에서 {len(SECONDARY_FILLED)}개 ({', '.join(SECONDARY_FILLED[:8])}"
                  f"{' ...' if len(SECONDARY_FILLED) > 8 else ''})")
        r = check_keys()
        print(f"표준 키 중 값 없음 : {', '.join(r['missing']) or '없음'}")
        if r["extra"]:
            print(f"표준에 없는 키     : {', '.join(r['extra'])}")
