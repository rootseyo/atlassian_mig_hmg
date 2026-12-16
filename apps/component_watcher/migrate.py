"""Jira DC Component Watcher 단일 파일 스캔 및 마이그레이션 도구 (Python 3.10+).

python -m pip install "requests>=2.28.0" "urllib3>=1.26.0" "python-dotenv>=1.0.0"
"""

import argparse
import html
import json
import logging
import os
import sys
import types
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

SCRIPT_DIR = Path(__file__).resolve().parent


def ensure_windows_pwd_compat() -> None:
    """Windows 환경에서 Unix 전용 pwd 모듈 임포트 에러를 방지한다."""
    if sys.platform != "win32" or "pwd" in sys.modules:
        return

    class DummyPasswd:
        pw_name = os.getlogin() if hasattr(os, "getlogin") else "windows_user"
        pw_dir = os.path.expanduser("~")
        pw_uid = 0
        pw_gid = 0
        pw_gecos = "Windows User"
        pw_shell = ""

    pwd_module = types.ModuleType("pwd")
    pwd_module.getpwuid = lambda uid: DummyPasswd()
    pwd_module.getpwnam = lambda name: DummyPasswd()
    sys.modules["pwd"] = pwd_module


ensure_windows_pwd_compat()

import requests
from dotenv import load_dotenv
from requests.adapters import HTTPAdapter
from requests.auth import HTTPBasicAuth
from urllib3.util.retry import Retry


def parse_bool(value: Optional[str], default: bool = True) -> bool:
    if value is None:
        return default
    return value.strip().lower() not in {"false", "0", "no", "off"}


def find_env_file(script_dir: Path) -> Path:
    """프로젝트 디렉토리 및 상위 디렉토리에서 env 파일을 탐색한다."""
    candidates = [
        script_dir / ".." / ".." / "env",
        script_dir / "env",
        script_dir / ".env",
        script_dir / ".." / ".." / ".env",
    ]
    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved.is_file():
            return resolved
    return (script_dir / ".." / ".." / "env").resolve()


def find_default_projects_file(script_dir: Path) -> Path:
    """기본 projects.txt 경로를 탐색한다."""
    candidates = [
        script_dir / ".." / ".." / "data" / "projects.txt",
        script_dir / "projects.txt",
        script_dir / ".." / "jeditor" / "projects.txt",
    ]
    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved.is_file():
            return resolved
    return (script_dir / ".." / ".." / "data" / "projects.txt").resolve()


def load_projects(
    file_path: str | Path, script_dir: Optional[Path] = None
) -> tuple[list[str], Path]:
    """프로젝트 키 목록 파일을 읽어 중복 제거된 리스트와 해석된 경로를 반환한다."""
    raw_path = Path(file_path).expanduser()
    if not raw_path.is_absolute() and not raw_path.exists() and script_dir is not None:
        candidate = (script_dir / raw_path).resolve()
        if candidate.is_file():
            raw_path = candidate
    path = raw_path.resolve()
    if not path.is_file():
        raise FileNotFoundError(f"프로젝트 파일을 찾을 수 없습니다: {path}")

    projects = [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    return list(dict.fromkeys(projects)), path


def select_environments(need_target: bool = True) -> tuple[str, str]:
    """대화형 프롬프트로 소스(DC) 및 대상(Cloud) 환경을 선택받는다."""
    print("\n" + "=" * 60)
    print("                  Jira 대상 환경 선택")
    print("=" * 60)
    print("[1/2] 소스 (Jira DC) 환경 선택:" if need_target else "소스 (Jira DC) 환경 선택:")
    print("  1. STG (Staging / 스테이징 DC 환경)")
    print("  2. OPS (Operations / 운영 DC 환경)")

    source_env = "STG"
    while True:
        try:
            choice = input("소스 환경 번호를 입력하세요 (1 또는 2, 기본값: 1): ").strip()
            if not choice or choice == "1":
                source_env = "STG"
                break
            if choice == "2":
                source_env = "OPS"
                break
            print("잘못된 입력입니다. 1 또는 2를 입력하세요.")
        except (KeyboardInterrupt, EOFError):
            print("\n작업이 취소되었습니다.")
            raise SystemExit(0)

    if not need_target:
        default_target = "OPS" if source_env == "OPS" else "SANDBOX"
        return source_env, default_target

    print("\n[2/2] 대상 (Jira Cloud) 환경 선택:")
    print("  1. SANDBOX (Sandbox Cloud 환경)")
    print("  2. OPS (Operations / 운영 Cloud 환경)")

    target_env = "SANDBOX"
    while True:
        try:
            choice = input("대상 환경 번호를 입력하세요 (1 또는 2, 기본값: 1): ").strip()
            if not choice or choice == "1":
                target_env = "SANDBOX"
                break
            if choice == "2":
                target_env = "OPS"
                break
            print("잘못된 입력입니다. 1 또는 2를 입력하세요.")
        except (KeyboardInterrupt, EOFError):
            print("\n작업이 취소되었습니다.")
            raise SystemExit(0)

    return source_env, target_env


def normalize_target_env(value: str) -> str:
    upper = value.strip().upper()
    if upper in {"SANDBOX", "STG"}:
        return "SANDBOX"
    if upper == "OPS":
        return "OPS"
    return ""


def resolve_environments(
    source_env: Optional[str] = None,
    target_env: Optional[str] = None,
    need_target: bool = True,
) -> tuple[str, str]:
    """CLI 인자 -> 환경변수 -> 대화형 프롬프트 순으로 환경을 결정한다."""
    s_env = (source_env or "").strip().upper()
    t_env = normalize_target_env(target_env) if target_env else ""

    if not s_env:
        env_s_cfg = (
            os.getenv("COMPONENT_WATCHER_SOURCE_ENV")
            or os.getenv("COMPONENT_WATCHER_ENV")
            or ""
        ).strip().upper()
        if env_s_cfg in {"STG", "OPS"}:
            s_env = env_s_cfg

    if not t_env:
        env_t_cfg = (os.getenv("COMPONENT_WATCHER_TARGET_ENV") or "").strip().upper()
        t_env = normalize_target_env(env_t_cfg)

    if s_env and (t_env or not need_target):
        if not t_env:
            t_env = "OPS" if s_env == "OPS" else "SANDBOX"
        return s_env, t_env

    selected_s, selected_t = select_environments(need_target=need_target)
    return s_env or selected_s, t_env or selected_t


def interactive_select_project_file(
    current_file: str, default_file: Path, argv: Optional[list[str]] = None
) -> str:
    """CLI에 --file이 명시되지 않았고 대화형 터미널이면 파일 경로 입력을 요청한다."""
    args_list = argv if argv is not None else sys.argv[1:]
    if sys.stdin.isatty() and not any(arg.startswith("--file") for arg in args_list):
        print(f"\n대상 프로젝트 파일 경로 (기본값: {default_file})")
        try:
            custom_file = input("파일 경로를 입력하세요 (엔터 시 기본값 사용): ").strip()
            if custom_file:
                return custom_file
        except (KeyboardInterrupt, EOFError):
            pass
    return current_file


@dataclass(frozen=True)
class AppConfig:
    script_dir: Path
    env_path: Path
    source_env: str
    target_env: str
    dc_env_prefix: str
    cloud_env_prefix: str
    dc_base_url: str
    dc_user: str
    dc_password: str
    dc_token: str
    cloud_url: str
    cloud_user: str
    cloud_token: str
    cloud_api_url: str
    verify_ssl: bool
    log_file: Path
    dashboard_file: Path
    report_file: Path

    @property
    def has_dc_auth(self) -> bool:
        return bool((self.dc_user and self.dc_password) or self.dc_token)

    @property
    def has_cloud_auth(self) -> bool:
        return bool(self.cloud_user and self.cloud_token)

    def validate(self, require_dc: bool = True, require_cloud: bool = False) -> list[str]:
        """필수 환경변수 누락 목록을 반환한다."""
        missing: list[str] = []
        if require_dc:
            if not self.dc_base_url:
                missing.append(f"{self.dc_env_prefix}_URL")
            if not self.has_dc_auth:
                if not self.dc_user:
                    missing.append(f"{self.dc_env_prefix}_USERNAME")
                if not self.dc_password:
                    missing.append(f"{self.dc_env_prefix}_PASSWORD")

        if require_cloud:
            if not self.cloud_url:
                missing.append(f"{self.cloud_env_prefix}_URL")
            if not self.cloud_user:
                missing.append(f"{self.cloud_env_prefix}_ADMIN_EMAIL")
            if not self.cloud_token:
                missing.append(f"{self.cloud_env_prefix}_API_TOKEN")

        return missing

    def print_target_domain_info(self, mode_name: str = "") -> None:
        print("\n" + "=" * 60)
        print(
            f"  [작업 대상 도메인 확인] 소스: {self.source_env} ({self.dc_env_prefix}) ➔ "
            f"대상: {self.target_env} ({self.cloud_env_prefix})"
        )
        if mode_name:
            print(f"  실행 모드: {mode_name}")
        print("=" * 60)
        print(f"• Source Jira DC URL           : {self.dc_base_url or '(미설정)'}")
        print(f"• Target Jira Cloud URL        : {self.cloud_url or '(미설정)'}")
        print(f"• Component Watcher Cloud API  : {self.cloud_api_url or '(미설정)'}")
        print("=" * 60)


def load_config(
    script_dir: Path,
    source_env: Optional[str] = None,
    target_env: Optional[str] = None,
    need_target: bool = True,
    require_env_file: bool = True,
) -> AppConfig:
    """env 파일을 로드하고 AppConfig 인스턴스를 생성한다."""
    env_path = find_env_file(script_dir)
    if env_path.is_file():
        load_dotenv(dotenv_path=env_path, override=True)
    elif require_env_file:
        raise FileNotFoundError(f"env 파일을 찾을 수 없습니다: {env_path}")

    resolved_source, resolved_target = resolve_environments(
        source_env=source_env,
        target_env=target_env,
        need_target=need_target,
    )

    dc_prefix = f"JIRA_DC_{resolved_source}"
    cloud_prefix = (
        "JIRA_CLOUD_SANDBOX"
        if resolved_target in {"STG", "SANDBOX"}
        else "JIRA_CLOUD_OPS"
    )

    dc_base_url = (os.getenv(f"{dc_prefix}_URL") or "").rstrip("/")
    dc_user = os.getenv(f"{dc_prefix}_USERNAME") or os.getenv(f"{dc_prefix}_USER") or ""
    dc_password = os.getenv(f"{dc_prefix}_PASSWORD") or ""
    dc_token = (
        os.getenv(f"{dc_prefix}_API_TOKEN") or os.getenv(f"{dc_prefix}_TOKEN") or ""
    )

    cloud_url = (
        os.getenv(f"{cloud_prefix}_URL")
        or (os.getenv("JIRA_CLOUD_STG_URL") if cloud_prefix == "JIRA_CLOUD_SANDBOX" else None)
        or os.getenv("JIRA_CLOUD_URL")
        or ""
    ).rstrip("/")
    cloud_user = (
        os.getenv(f"{cloud_prefix}_ADMIN_EMAIL")
        or os.getenv(f"{cloud_prefix}_USER")
        or os.getenv("JIRA_CLOUD_USER")
        or ""
    )
    cloud_token = (
        os.getenv(f"{cloud_prefix}_API_TOKEN")
        or os.getenv("JIRA_CLOUD_API_TOKEN")
        or ""
    )

    cw_api_url = (
        os.getenv(f"{cloud_prefix}_COMPONENT_WATCHER_API_URL")
        or os.getenv(f"{cloud_prefix}_CW_API_URL")
        or ""
    ).rstrip("/")
    cloud_api_url = cw_api_url or (f"{cloud_url}/rest/api/3" if cloud_url else "")

    ssl_raw = os.getenv("JIRA_SSL_VERIFY")
    if ssl_raw is None:
        ssl_raw = os.getenv(f"VERIFY_SSL_{resolved_source}")
    verify_ssl = parse_bool(ssl_raw, default=True)
    if not verify_ssl:
        import urllib3

        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    return AppConfig(
        script_dir=script_dir,
        env_path=env_path,
        source_env=resolved_source,
        target_env=resolved_target,
        dc_env_prefix=dc_prefix,
        cloud_env_prefix=cloud_prefix,
        dc_base_url=dc_base_url,
        dc_user=dc_user,
        dc_password=dc_password,
        dc_token=dc_token,
        cloud_url=cloud_url,
        cloud_user=cloud_user,
        cloud_token=cloud_token,
        cloud_api_url=cloud_api_url,
        verify_ssl=verify_ssl,
        log_file=script_dir / "log.txt",
        dashboard_file=script_dir / "dashboard.html",
        report_file=script_dir / "migration_report.html",
    )


LOGGER_NAME = "component_watcher"


def setup_logging(log_file: Path, header: str = "") -> logging.Logger:
    """파일 로거를 초기화하고 시작 헤더를 기록한다."""
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False

    # 기존 핸들러 정리 (중복 출력 방지)
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)

    log_file.parent.mkdir(parents=True, exist_ok=True)
    if header:
        log_file.write_text(
            f"=== {header} at {datetime.now()} ===\n", encoding="utf-8"
        )
        file_mode = "a"
    else:
        file_mode = "w"

    file_handler = logging.FileHandler(log_file, mode=file_mode, encoding="utf-8")
    file_handler.setLevel(logging.INFO)
    file_handler.setFormatter(
        logging.Formatter("[%(asctime)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    )
    logger.addHandler(file_handler)
    return logger


def get_logger() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)


def log_http_error(logger: logging.Logger, context: str, response) -> None:
    """HTTP 진단 정보를 자격증명 노출 없이 기록한다."""
    if response is None:
        logger.error(
            "HTTP 진단 (%s): 응답 객체 없음 (연결/DNS/타임아웃 가능성)", context
        )
        return

    request = response.request
    authorization = request.headers.get("Authorization", "") if request else ""
    auth_scheme = authorization.split(" ", 1)[0] if authorization else "none"
    redirect_chain = [
        {"status": item.status_code, "location": item.headers.get("Location", "")}
        for item in response.history
    ]
    diagnostic_headers = {
        name: response.headers[name]
        for name in (
            "WWW-Authenticate",
            "X-Seraph-LoginReason",
            "X-AREQUESTID",
            "Server",
            "Via",
            "Location",
        )
        if name in response.headers
    }
    response_preview = " ".join((response.text or "")[:500].split())
    logger.error(
        "HTTP 진단 (%s): status=%s, request_method=%s, request_url=%s, "
        "final_url=%s, auth_header_present=%s, auth_scheme=%s, "
        "redirects=%s, headers=%s, response_preview=%s",
        context,
        response.status_code,
        request.method if request else "unknown",
        request.url if request else "unknown",
        response.url,
        bool(authorization),
        auth_scheme,
        redirect_chain or "none",
        diagnostic_headers or "none",
        response_preview or "empty",
    )


EVENT_MAPPING: dict[int, str] = {
    1: "avi:jira:created:issue",
    2: "avi:jira:updated:issue",
    3: "avi:jira:assigned:issue",
    4: "avi:jira:updated:resolution",
    5: "avi:jira:updated:status",
    6: "avi:jira:commented:issue",
    10: "avi:jira:created:worklog",
    15: "avi:jira:updated:worklog",
    16: "avi:jira:deleted:worklog",
}


@dataclass
class UserIssueLog:
    timestamp: str
    project: str
    component: str
    username: str
    email: str
    reason: str


def normalize_groups(raw_groups: Any) -> list[str]:
    """다양한 형식의 그룹 목록을 문자열 리스트로 정규화한다."""
    if not isinstance(raw_groups, list):
        return []
    groups: list[str] = []
    for group in raw_groups:
        if isinstance(group, dict) and group.get("name"):
            groups.append(str(group["name"]))
        elif isinstance(group, str) and group:
            groups.append(group)
    return groups


def normalize_events(raw_events: Any) -> list[str]:
    """이벤트 ID(int) 또는 이벤트 문자열을 Cloud 이벤트 식별자 리스트로 정규화한다."""
    if not isinstance(raw_events, list):
        return []
    events: list[str] = []
    for event in raw_events:
        if isinstance(event, int):
            mapped = EVENT_MAPPING.get(event)
            if mapped:
                events.append(mapped)
        elif isinstance(event, str) and event:
            events.append(event)
    return events


def normalize_cloud_users(raw_users: Any) -> list[str]:
    """Cloud 응답의 사용자 목록(문자열 또는 객체)을 이메일/식별자 리스트로 정규화한다."""
    if not isinstance(raw_users, list):
        return []
    users: list[str] = []
    for user in raw_users:
        if isinstance(user, dict):
            email = user.get("emailAddress") or user.get("email") or user.get("name")
            if email:
                users.append(str(email))
        elif isinstance(user, str) and user:
            users.append(user)
    return users


def normalize_dc_config(
    config: dict[str, Any], email_resolver: Callable[[str], Optional[str]]
) -> dict[str, Any]:
    """Jira DC 컴포넌트 와쳐 설정을 표준 비교 형식으로 정규화한다."""
    comp_name = config.get("componentName")
    authority = config.get("authorityDTO") or {}
    users_obj = authority.get("usersObj") or []
    raw_groups = authority.get("groups") or []
    event_ids = config.get("eventTypes") or []

    users: list[str] = []
    for user in users_obj:
        username = user.get("name")
        if username:
            email = email_resolver(username)
            if email:
                users.append(email)

    groups = normalize_groups(raw_groups)
    events = normalize_events(event_ids)

    return {
        "componentName": comp_name,
        "users": sorted(users),
        "groups": sorted(groups),
        "events": sorted(events),
    }


def normalize_cloud_config(config: dict[str, Any]) -> dict[str, Any]:
    """Jira Cloud 컴포넌트 와쳐 설정을 표준 비교 형식으로 정규화한다."""
    comp_name = config.get("componentName") or config.get("name")
    raw_users = config.get("users") or config.get("usersObj") or []
    raw_groups = config.get("groups") or []
    raw_events = config.get("events") or config.get("eventTypes") or []

    return {
        "componentName": comp_name,
        "users": sorted(normalize_cloud_users(raw_users)),
        "groups": sorted(normalize_groups(raw_groups)),
        "events": sorted(normalize_events(raw_events)),
    }


def normalize_emails_for_compare(emails: list[str]) -> list[str]:
    """이메일 비교 시 공백과 대소문자 차이를 무시하도록 정규화한다."""
    return sorted({e.strip().lower() for e in emails if isinstance(e, str) and e.strip()})


def compare_component_configs(
    source_users: list[str],
    source_groups: list[str],
    source_events: list[str],
    target_users: list[str],
    target_groups: list[str],
    target_events: Optional[list[str]] = None,
) -> tuple[bool, bool, bool]:
    """Source와 Target의 사용자/그룹/이벤트 일치 여부를 반환한다."""
    watchers_match = normalize_emails_for_compare(
        source_users
    ) == normalize_emails_for_compare(target_users)
    groups_match = sorted(set(source_groups)) == sorted(set(target_groups))
    if target_events is None:
        events_match = True
    else:
        events_match = sorted(set(source_events)) == sorted(set(target_events))
    return watchers_match, groups_match, events_match


def format_count_info(
    watchers: int,
    groups: int,
    label_watcher: str = "사용자",
    label_group: str = "그룹",
) -> str:
    """0건 항목은 제외하고 건수가 존재하는 항목만 괄호 형식으로 포맷팅한다."""
    parts = []
    if watchers > 0:
        parts.append(f"{label_watcher}: {watchers}명")
    if groups > 0:
        parts.append(f"{label_group}: {groups}개")
    return f"({', '.join(parts)})" if parts else ""


def serialize_projects_for_dashboard(projects_stats: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """대시보드 JSON 출력용으로 raw_config 등 내부 필드를 제외하고 직렬화한다."""
    serialized = []
    for project in projects_stats:
        comps = []
        for comp in project.get("components", []):
            comps.append(
                {
                    "name": comp.get("name", ""),
                    "source_watchers": comp.get("source_watchers", 0),
                    "source_groups": comp.get("source_groups", 0),
                    "source_emails": comp.get("source_emails", []),
                    "source_group_names": comp.get("source_group_names", []),
                    "target_watchers": comp.get("target_watchers", 0),
                    "target_groups": comp.get("target_groups", 0),
                    "target_emails": comp.get("target_emails", []),
                    "target_group_names": comp.get("target_group_names", []),
                    "already_exists": comp.get("already_exists", False),
                    "status": comp.get("status", "UNKNOWN"),
                    "user_issue_count": comp.get("user_issue_count", 0),
                }
            )
        serialized.append(
            {
                "key": project.get("key", ""),
                "components": comps,
                "failed": project.get("failed", False),
            }
        )
    return serialized


class JiraAuthenticationError(RuntimeError):
    """Jira API HTTP 401 인증 실패 예외."""


def create_retry_session() -> requests.Session:
    """GET 요청에 대해 일시적 오류(429, 5xx)를 자동 재시도하는 세션을 생성한다."""
    session = requests.Session()
    retry = Retry(
        total=3,
        connect=3,
        read=3,
        status=3,
        backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=frozenset({"GET"}),
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


class JiraDCClient:
    """Jira Data Center REST API 클라이언트."""

    def __init__(self, config: AppConfig, logger: logging.Logger):
        self.config = config
        self.logger = logger
        self.session = create_retry_session()
        self._email_cache: dict[str, Optional[str]] = {}

        self.headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        # BasicAuth(USERNAME+PASSWORD) 우선, 없으면 PAT(Bearer) 폴백
        if config.dc_user and config.dc_password:
            self.auth: Optional[HTTPBasicAuth] = HTTPBasicAuth(
                config.dc_user, config.dc_password
            )
        else:
            self.auth = None
            if config.dc_token:
                self.headers["Authorization"] = f"Bearer {config.dc_token}"

    def clear_cache(self) -> None:
        self._email_cache.clear()

    def _raise_for_auth_error(self, context: str, response: requests.Response) -> None:
        if response.status_code == 401:
            log_http_error(self.logger, context, response)
            raise JiraAuthenticationError(f"{context}: Jira 인증 실패 (HTTP 401)")

    def get_user_email(self, username: Optional[str]) -> Optional[str]:
        if not username:
            return None
        if username in self._email_cache:
            return self._email_cache[username]

        url = f"{self.config.dc_base_url}/rest/api/2/user"
        try:
            response = self.session.get(
                url,
                params={"username": username},
                headers=self.headers,
                auth=self.auth,
                timeout=10,
                verify=self.config.verify_ssl,
            )
            self._raise_for_auth_error(f"사용자 {username} 이메일 조회", response)
            response.raise_for_status()
            email = response.json().get("emailAddress")
            self._email_cache[username] = email
            return email
        except JiraAuthenticationError:
            raise
        except requests.RequestException as e:
            self.logger.error("사용자 이메일 조회 실패: username=%s, error=%s", username, e)
            log_http_error(self.logger, f"사용자 {username} 이메일 조회", e.response)
            return None
        except ValueError as e:
            self.logger.error(
                "사용자 이메일 응답 JSON 파싱 실패: username=%s, error=%s", username, e
            )
            return None

    def fetch_project_configurations(self, project_key: str) -> list[dict[str, Any]]:
        """프로젝트의 Component Watcher 설정 목록을 Jira DC에서 조회한다."""
        url = (
            f"{self.config.dc_base_url}"
            f"/rest/componentwatcher/1.0/config/configurations/{project_key}"
        )
        response = self.session.get(
            url,
            headers=self.headers,
            auth=self.auth,
            timeout=10,
            verify=self.config.verify_ssl,
        )
        self._raise_for_auth_error(
            f"프로젝트 {project_key} 컴포넌트 설정 조회", response
        )
        response.raise_for_status()
        dc_data = response.json()
        if not isinstance(dc_data, dict) or not isinstance(dc_data.get("data", []), list):
            raise ValueError("예상하지 못한 Jira DC 응답 형식")
        return dc_data.get("data", [])


class JiraCloudClient:
    """Jira Cloud 및 Component Watcher Cloud API 클라이언트."""

    def __init__(self, config: AppConfig, logger: logging.Logger):
        self.config = config
        self.logger = logger
        self.session = create_retry_session()
        self._user_cache: dict[str, tuple[bool, Optional[str]]] = {}

        self.headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        self.auth: Optional[HTTPBasicAuth] = (
            HTTPBasicAuth(config.cloud_user, config.cloud_token)
            if config.has_cloud_auth
            else None
        )

    def clear_cache(self) -> None:
        self._user_cache.clear()

    def get_myself(self) -> requests.Response:
        url = f"{self.config.cloud_url}/rest/api/3/myself"
        return self.session.get(
            url,
            headers=self.headers,
            auth=self.auth,
            timeout=10,
            verify=self.config.verify_ssl,
        )

    def get_project(self, project_key: str) -> requests.Response:
        url = f"{self.config.cloud_url}/rest/api/3/project/{project_key}"
        return self.session.get(
            url,
            headers=self.headers,
            auth=self.auth,
            timeout=10,
            verify=self.config.verify_ssl,
        )

    def fetch_project_configurations(
        self,
        project_key: str,
        include_entity_properties: bool = False,
        timeout: int = 5,
    ) -> tuple[Optional[list[dict[str, Any]]], str]:
        """Jira Cloud에서 컴포넌트 와쳐 설정 리스트를 여러 후보 엔드포인트로 조회한다."""
        if not self.config.cloud_api_url or not self.auth:
            return None, "Cloud 미설정"

        base_cloud = self.config.cloud_url.rstrip("/")
        base_api = self.config.cloud_api_url.rstrip("/")

        endpoints: list[tuple[str, str, Optional[dict[str, str]]]] = [
            (
                "App API (rest/componentwatcher)",
                f"{base_cloud}/rest/componentwatcher/1.0/config/configurations/{project_key}",
                None,
            ),
            (
                "Custom API (/configurations/key)",
                f"{base_api}/configurations/{project_key}",
                None,
            ),
            (
                "Custom API (?projectKey=key)",
                base_api,
                {"projectKey": project_key},
            ),
        ]

        for label, url, params in endpoints:
            try:
                resp = self.session.get(
                    url,
                    params=params,
                    headers=self.headers,
                    auth=self.auth,
                    timeout=timeout,
                    verify=self.config.verify_ssl,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    items = data.get("data", data) if isinstance(data, dict) else data
                    if isinstance(items, list):
                        return items, label
            except (requests.RequestException, ValueError) as e:
                self.logger.debug("Cloud 설정 조회 시도 실패 (%s, %s): %s", project_key, label, e)

        if include_entity_properties and base_cloud:
            items, label = self._fetch_from_entity_properties(project_key, timeout=timeout)
            if items is not None:
                return items, label

        return None, "Not Found / Error"

    def _fetch_from_entity_properties(
        self, project_key: str, timeout: int = 10
    ) -> tuple[Optional[list[dict[str, Any]]], str]:
        """Jira Project Properties 및 Component Properties에서 설정을 탐색한다."""
        base_cloud = self.config.cloud_url.rstrip("/")

        # 1. Project properties
        prop_url = f"{base_cloud}/rest/api/3/project/{project_key}/properties"
        try:
            resp = self.session.get(
                prop_url,
                headers=self.headers,
                auth=self.auth,
                timeout=timeout,
                verify=self.config.verify_ssl,
            )
            if resp.status_code == 200:
                for prop in resp.json().get("properties", []):
                    prop_key = prop.get("key", "")
                    if any(
                        token in prop_key.lower()
                        for token in ("componentwatcher", "component_watcher", "watcher")
                    ):
                        prop_val_url = prop.get("self")
                        if not prop_val_url:
                            continue
                        prop_resp = self.session.get(
                            prop_val_url,
                            headers=self.headers,
                            auth=self.auth,
                            timeout=timeout,
                            verify=self.config.verify_ssl,
                        )
                        if prop_resp.status_code == 200:
                            val_data = prop_resp.json().get("value")
                            if isinstance(val_data, list):
                                return val_data, f"Project Property ({prop_key})"
                            if isinstance(val_data, dict):
                                if isinstance(val_data.get("data"), list):
                                    return val_data["data"], f"Project Property ({prop_key})"
                                return [val_data], f"Project Property ({prop_key})"
        except (requests.RequestException, ValueError) as e:
            self.logger.debug("Project Property 조회 실패 (%s): %s", project_key, e)

        # 2. Component properties
        comp_url = f"{base_cloud}/rest/api/3/project/{project_key}/components"
        try:
            resp = self.session.get(
                comp_url,
                headers=self.headers,
                auth=self.auth,
                timeout=timeout,
                verify=self.config.verify_ssl,
            )
            if resp.status_code == 200:
                cloud_configs: list[dict[str, Any]] = []
                for comp in resp.json():
                    comp_id = comp.get("id")
                    comp_name = comp.get("name")
                    if not comp_id:
                        continue
                    plist_url = f"{base_cloud}/rest/api/3/component/{comp_id}/properties"
                    plist_resp = self.session.get(
                        plist_url,
                        headers=self.headers,
                        auth=self.auth,
                        timeout=timeout,
                        verify=self.config.verify_ssl,
                    )
                    if plist_resp.status_code != 200:
                        continue
                    for prop in plist_resp.json().get("properties", []):
                        p_key = prop.get("key", "")
                        if "watcher" in p_key.lower() or "componentwatcher" in p_key.lower():
                            self_url = prop.get("self")
                            if not self_url:
                                continue
                            val_resp = self.session.get(
                                self_url,
                                headers=self.headers,
                                auth=self.auth,
                                timeout=timeout,
                                verify=self.config.verify_ssl,
                            )
                            if val_resp.status_code == 200:
                                val = val_resp.json().get("value") or {}
                                if isinstance(val, dict):
                                    cloud_configs.append(
                                        {
                                            "componentName": comp_name,
                                            "users": val.get("users", []),
                                            "groups": val.get("groups", []),
                                            "events": val.get("events", []),
                                        }
                                    )
                if cloud_configs:
                    return cloud_configs, "Component Properties"
        except (requests.RequestException, ValueError) as e:
            self.logger.debug("Component Properties 조회 실패 (%s): %s", project_key, e)

        return None, "Not Found / Error"

    def fetch_configurations_map(self, project_key: str) -> dict[str, dict[str, list[str]]]:
        """프로젝트의 Cloud 설정을 componentName 기준 맵으로 반환한다."""
        items, _ = self.fetch_project_configurations(
            project_key, include_entity_properties=False, timeout=5
        )
        if not items:
            return {}

        cloud_map: dict[str, dict[str, list[str]]] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            comp_name = item.get("componentName") or item.get("name")
            if comp_name:
                cloud_map[comp_name] = {
                    "users": normalize_cloud_users(
                        item.get("users") or item.get("usersObj") or []
                    ),
                    "groups": normalize_groups(item.get("groups") or []),
                    "events": normalize_events(
                        item.get("events") or item.get("eventTypes") or []
                    ),
                }
        return cloud_map

    def check_user_exists(self, email: str) -> tuple[bool, Optional[str]]:
        """Jira Cloud에 해당 이메일과 정확히 일치하는 활성 사용자가 존재하는지 확인한다."""
        if not email or not self.config.cloud_url or not self.auth:
            return True, None  # Cloud 정보 미설정 시 낙관적 허용

        email_lower = email.strip().lower()
        if email_lower in self._user_cache:
            return self._user_cache[email_lower]

        url = f"{self.config.cloud_url}/rest/api/3/user/search"
        try:
            resp = self.session.get(
                url,
                params={"query": email},
                headers=self.headers,
                auth=self.auth,
                timeout=10,
                verify=self.config.verify_ssl,
            )
            if resp.status_code == 200:
                users = resp.json()
                if isinstance(users, list):
                    for user in users:
                        u_email = (user.get("emailAddress") or "").strip().lower()
                        if u_email == email_lower:
                            is_active = bool(user.get("active", True))
                            account_id = user.get("accountId")
                            self._user_cache[email_lower] = (is_active, account_id)
                            return is_active, account_id

                # 정확히 일치하는 이메일이 없으면 미존재로 판정 (부분 일치 오탐 방지)
                self._user_cache[email_lower] = (False, None)
                return False, None

            self.logger.warning(
                "Cloud 사용자 조회 비정상 응답: email=%s, status=%s",
                email,
                resp.status_code,
            )
            return True, None
        except (requests.RequestException, ValueError) as e:
            self.logger.error("Cloud 사용자 조회 중 오류: email=%s, error=%s", email, e)
            return True, None

    def post_config(
        self,
        project_key: str,
        component_name: str,
        payload: dict[str, Any],
        on_warning=None,
    ) -> tuple[str, Optional[dict[str, Any]]]:
        """중복 생성 위험을 줄이기 위해 Cloud 쓰기 요청은 자동 재시도하지 않는다."""
        try:
            response = self.session.post(
                self.config.cloud_api_url,
                json=payload,
                headers=self.headers,
                auth=self.auth,
                timeout=15,
                verify=self.config.verify_ssl,
            )
            resp_data: dict[str, Any] = {}
            if response.text:
                try:
                    parsed = response.json()
                    if isinstance(parsed, dict):
                        resp_data = parsed
                except ValueError:
                    pass

            if response.status_code in {200, 201, 204}:
                warnings = resp_data.get("warnings", [])
                if warnings and on_warning:
                    for warning in warnings:
                        on_warning(warning)
                print("    마이그레이션 성공")
                return "SUCCESS", resp_data

            resp_text = response.text or ""
            if response.status_code == 400 and "already exist" in resp_text.lower():
                print("    [기존 설정 존재] Cloud에 이미 등록된 컴포넌트 설정입니다.")
                self.logger.info(
                    "[기존 설정 존재] 프로젝트='%s', 컴포넌트='%s': "
                    "Jira Cloud에 이미 컴포넌트 와쳐 설정이 등록되어 있습니다.",
                    project_key,
                    component_name,
                )
                return "EXISTING", resp_data

            print(f"    마이그레이션 실패 ({response.status_code})")
            log_http_error(
                self.logger, f"Cloud 마이그레이션 {project_key}/{component_name}", response
            )
            self.logger.error(
                "마이그레이션 실패: 프로젝트='%s', 컴포넌트='%s', 상태코드=%s, 응답=%s",
                project_key,
                component_name,
                response.status_code,
                resp_text[:500],
            )
            return "FAILED", resp_data
        except requests.RequestException as e:
            print(f"    전송 오류: {e}")
            self.logger.error(
                "Cloud 전송 오류: 프로젝트='%s', 컴포넌트='%s', error=%s",
                project_key,
                component_name,
                e,
            )
            log_http_error(
                self.logger,
                f"Cloud 마이그레이션 {project_key}/{component_name}",
                getattr(e, "response", None),
            )
            return "FAILED", None


STATUS_BADGES: dict[str, tuple[str, str]] = {
    "MATCH": ("badge-success", "MATCH (설정 일치)"),
    "MISMATCH": ("badge-danger", "MISMATCH (설정 불일치)"),
    "SUCCESS": ("badge-success", "마이그레이션 성공"),
    "EXISTING": ("badge-info", "기존 설정 존재"),
    "FAILED": ("badge-danger", "마이그레이션 실패"),
    "DRY-RUN": ("badge-warning", "DRY-RUN 완료"),
}

def _render_template(template: str, replacements: dict[str, str]) -> str:
    rendered = template
    for placeholder, value in replacements.items():
        rendered = rendered.replace(placeholder, value)
    return rendered


def format_html_cell(count: int, names_str: str, unit: str) -> str:
    """0건 항목은 '0개/0명' 대신 '설정 없음'으로 표시하며 XSS를 방지한다."""
    if count > 0 or (names_str and names_str != "-"):
        pill = f'<span class="count-pill">{count}{unit}</span> ' if count > 0 else ""
        return f"{pill}{html.escape(names_str)}"
    return '<span class="text-muted">설정 없음</span>'


def generate_dashboard_html(
    projects_stats: list[dict[str, Any]],
    output_path: Path,
    env_name: str,
) -> Path:
    """스캔 결과 대화형 대시보드 HTML을 생성한다."""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    safe_stats = serialize_projects_for_dashboard(projects_stats)
    # <script> 태그 내부 탈출(</script>) 방지
    stats_json = json.dumps(safe_stats, ensure_ascii=False).replace("</", "<\\/")

    template = DASHBOARD_TEMPLATE
    html_content = _render_template(
        template,
        {
            "__ENV_NAME__": html.escape(env_name.upper()),
            "__GENERATED_AT__": html.escape(now_str),
            "__STATS_JSON__": stats_json,
        },
    )

    output_path.write_text(html_content, encoding="utf-8")
    print(f"\n[대시보드 리포트 생성 완료] '{output_path}'")
    return output_path


def generate_html_report(
    projects_stats: list[dict[str, Any]],
    config: AppConfig,
    output_path: Path | None = None,
) -> Path:
    """Source(DC) vs Target(Cloud) 마이그레이션 비교 리포트 HTML을 생성한다."""
    target_path = output_path or config.report_file
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    all_components = [
        comp
        for project in projects_stats
        for comp in project.get("components", [])
    ]

    match_count = sum(1 for c in all_components if c.get("status") == "MATCH")
    mismatch_count = sum(1 for c in all_components if c.get("status") == "MISMATCH")
    success_count = sum(1 for c in all_components if c.get("status") == "SUCCESS")
    existing_count = sum(
        1 for c in all_components if c.get("status") in {"EXISTING", "MATCH", "MISMATCH"}
    )
    failed_count = sum(1 for c in all_components if c.get("status") == "FAILED")
    dry_run_count = sum(1 for c in all_components if c.get("status") == "DRY-RUN")

    rows_html: list[str] = []
    for project in projects_stats:
        proj_key = html.escape(str(project.get("key", "")))
        for comp in project.get("components", []):
            comp_name = html.escape(str(comp.get("name", "")))

            s_watchers = comp.get("source_watchers", 0)
            s_groups = comp.get("source_groups", 0)
            s_emails = ", ".join(comp.get("source_emails", [])) or "-"
            s_group_names = ", ".join(comp.get("source_group_names", [])) or "-"

            t_watchers = comp.get("target_watchers", 0)
            t_groups = comp.get("target_groups", 0)
            t_emails = ", ".join(comp.get("target_emails", [])) or "-"
            t_group_names = ", ".join(comp.get("target_group_names", [])) or "-"

            status = str(comp.get("status", "UNKNOWN"))
            badge_class, status_label = STATUS_BADGES.get(
                status, ("badge-secondary", status)
            )

            s_usr_str = format_html_cell(s_watchers, s_emails, "명")
            s_grp_str = format_html_cell(s_groups, s_group_names, "개")
            t_usr_str = format_html_cell(t_watchers, t_emails, "명")
            t_grp_str = format_html_cell(t_groups, t_group_names, "개")

            rows_html.append(
                f'<tr class="search-row" data-status="{html.escape(status)}">'
                f'<td class="font-bold">{proj_key}</td>'
                f"<td>{comp_name}</td>"
                f'<td class="source-col">{s_usr_str}</td>'
                f'<td class="source-col">{s_grp_str}</td>'
                f'<td class="target-col">{t_usr_str}</td>'
                f'<td class="target-col">{t_grp_str}</td>'
                f'<td><span class="badge {badge_class}">{html.escape(status_label)}</span></td>'
                f"</tr>"
            )

    table_body = (
        "\n".join(rows_html)
        if rows_html
        else (
            '<tr><td colspan="7" style="text-align:center; padding:24px;">'
            "처리된 컴포넌트 설정이 없습니다.</td></tr>"
        )
    )

    template = MIGRATION_REPORT_TEMPLATE
    html_content = _render_template(
        template,
        {
            "__GENERATED_AT__": html.escape(now_str),
            "__SOURCE_ENV__": html.escape(config.source_env),
            "__DC_ENV_PREFIX__": html.escape(config.dc_env_prefix),
            "__TARGET_ENV__": html.escape(config.target_env),
            "__CLOUD_ENV_PREFIX__": html.escape(config.cloud_env_prefix),
            "__TOTAL_PROJECTS__": str(len(projects_stats)),
            "__TOTAL_COMPONENTS__": str(len(all_components)),
            "__MATCH_COUNT__": str(match_count),
            "__MISMATCH_COUNT__": str(mismatch_count),
            "__SUCCESS_COUNT__": str(success_count),
            "__EXISTING_COUNT__": str(existing_count),
            "__FAILED_COUNT__": str(failed_count),
            "__DRY_RUN_COUNT__": str(dry_run_count),
            "__TABLE_BODY__": table_body,
        },
    )

    target_path.write_text(html_content, encoding="utf-8")
    return target_path


def print_scan_summary(
    projects_stats: list[dict[str, Any]],
    user_issue_logs: list[UserIssueLog],
    config: AppConfig,
) -> Path:
    print("\n" + "=" * 60)
    print("                      스캔 및 설정 분석 요약 결과")
    print("=" * 60)

    total_projects = len(projects_stats)
    projects_with_configs = [p for p in projects_stats if p.get("components")]
    total_all_components = sum(len(p.get("components", [])) for p in projects_stats)
    existing_in_cloud_count = sum(
        sum(1 for c in p.get("components", []) if c.get("already_exists"))
        for p in projects_stats
    )

    print(f"총 대상 프로젝트 수: {total_projects}개")
    print(f"컴포넌트 와쳐 설정 보유 프로젝트 수: {len(projects_with_configs)}개")
    print(f"전체 컴포넌트 설정 총합: {total_all_components}개")
    print(f"Jira Cloud 기존 등록 컴포넌트 수: {existing_in_cloud_count}개")
    if user_issue_logs:
        print(
            f"감지된 사용자 할당 이슈 건수: {len(user_issue_logs)}건 "
            f"(상세 내용은 '{config.log_file}' 참조)"
        )

    for project in projects_stats:
        comps = project.get("components", [])
        if not comps:
            continue
        print(f"\n프로젝트: {project['key']}")
        print(f"  - 컴포넌트 설정 수: {len(comps)}")
        for comp in comps:
            count_info = format_count_info(
                comp.get("source_watchers", 0),
                comp.get("source_groups", 0),
                label_watcher="와쳐",
                label_group="그룹",
            )
            info_suffix = f" {count_info}" if count_info else ""
            exist_suffix = " [Cloud 기존 설정 존재]" if comp.get("already_exists") else ""
            print(f"    * {comp['name']}{info_suffix}{exist_suffix}")

    print("\n" + "=" * 60)
    print(f"컴포넌트 와쳐 사용 중인 프로젝트 수: {len(projects_with_configs)}개")
    print(f"전체 컴포넌트 설정 총합: {total_all_components}개")
    print("=" * 60)

    dashboard_path = generate_dashboard_html(
        projects_stats, config.dashboard_file, config.source_env
    )
    print(f"스캔 대시보드 리포트 생성 완료: '{dashboard_path}'")
    return dashboard_path


def print_migration_summary(
    projects_stats: list[dict[str, Any]],
    user_issue_logs: list[UserIssueLog],
    config: AppConfig,
) -> Path:
    print("\n" + "=" * 60)
    print("                      마이그레이션 요약 결과")
    print("=" * 60)
    print(f"총 대상 프로젝트 수: {len(projects_stats)}")

    projects_with_configs = [p for p in projects_stats if p.get("components")]
    failed_projects = [p for p in projects_stats if p.get("failed")]
    total_components = 0

    for project in projects_stats:
        comps = project.get("components", [])
        total_components += len(comps)
        if not comps:
            continue
        print(f"\n프로젝트: {project['key']}")
        print(f"  - 컴포넌트 설정 수: {len(comps)}")
        for comp in comps:
            count_info = format_count_info(
                comp.get("source_watchers", 0),
                comp.get("source_groups", 0),
                label_watcher="와쳐",
                label_group="그룹",
            )
            info_suffix = f" {count_info}" if count_info else ""
            status = comp.get("status", "UNKNOWN")
            print(f"    * {comp['name']}{info_suffix} -> [{status}]")

    print("\n" + "=" * 60)
    print(f"컴포넌트 와쳐 사용 중인 프로젝트 수: {len(projects_with_configs)}개")
    print(f"전체 컴포넌트 설정 총합: {total_components}개")
    print(f"실패한 프로젝트 수: {len(failed_projects)}개")
    if user_issue_logs:
        print(
            f"사용자 할당 이슈 건수: {len(user_issue_logs)}건 "
            f"(상세 내용은 '{config.log_file}' 참조)"
        )
    print("=" * 60)
    print(
        f"발생한 오류 및 사용자 할당 이슈 상세 내용은 '{config.log_file}'에서 확인하실 수 있습니다."
    )

    html_file = generate_html_report(projects_stats, config)
    print(f"상세 마이그레이션 리포트 HTML 생성 완료: {html_file}")
    return html_file


class ComponentWatcherService:
    """Component Watcher 스캔/마이그레이션/검증 오케스트레이션 서비스."""

    def __init__(self, config: AppConfig, logger: logging.Logger):
        self.config = config
        self.logger = logger
        self.dc_client = JiraDCClient(config, logger)
        self.cloud_client = JiraCloudClient(config, logger)

        self.projects_stats: list[dict[str, Any]] = []
        self.user_issue_logs: list[UserIssueLog] = []
        self._logged_issue_keys: set[tuple[str, str, str, str]] = set()
        self._cloud_details_cache: dict[str, dict[str, dict[str, list[str]]]] = {}

    def reset_state(self) -> None:
        self.projects_stats.clear()
        self.user_issue_logs.clear()
        self._logged_issue_keys.clear()
        self._cloud_details_cache.clear()
        self.dc_client.clear_cache()
        self.cloud_client.clear_cache()

    def record_user_issue(
        self,
        project_key: str,
        component_name: str,
        username: Optional[str],
        email: Optional[str],
        reason: str,
        dedup_tag: Optional[str] = None,
    ) -> None:
        """사용자 할당 실패/이슈를 중복 없이 기록한다."""
        if dedup_tag is not None:
            key = (project_key, component_name or "", username or email or "", dedup_tag)
            if key in self._logged_issue_keys:
                return
            self._logged_issue_keys.add(key)

        user_info = f"이메일='{email}'" if email else f"계정명='{username}'"
        if email and username:
            user_info = f"이메일='{email}' (DC 계정: '{username}')"

        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        msg = (
            f"[사용자 할당 이슈] {user_info} | "
            f"프로젝트='{project_key}', 컴포넌트='{component_name}' | 사유: {reason}"
        )
        self.logger.warning("%s", msg)
        self.user_issue_logs.append(
            UserIssueLog(
                timestamp=timestamp,
                project=project_key,
                component=component_name or "",
                username=username or "",
                email=email or "",
                reason=reason,
            )
        )
        print(f"      - [사용자 할당 이슈] {user_info}: {reason}")

    def build_cloud_payload(
        self, project_key: str, config: dict[str, Any]
    ) -> tuple[dict[str, Any], int, int, int]:
        component_name = config.get("componentName") or ""
        authority = config.get("authorityDTO") or {}
        users_obj = authority.get("usersObj") or []
        groups = normalize_groups(authority.get("groups") or [])
        events = normalize_events(config.get("eventTypes") or [])

        user_emails: list[str] = []
        user_issue_count = 0
        for user in users_obj:
            username = user.get("name")
            display_name = user.get("displayName", username)
            email = self.dc_client.get_user_email(username)
            if email:
                user_emails.append(email)
            else:
                user_issue_count += 1
                self.record_user_issue(
                    project_key,
                    component_name,
                    username,
                    None,
                    f"DC에서 이메일 정보를 가져올 수 없음 (표시이름: {display_name})",
                    dedup_tag="dc_email_missing",
                )

        payload = {
            "projectKey": project_key,
            "componentName": component_name,
            "users": user_emails,
            "groups": groups,
            "events": events,
        }
        return payload, len(users_obj), len(groups), user_issue_count

    def scan_project(
        self, project_key: str, project_idx: int, total_projects: int
    ) -> bool:
        """프로젝트 설정을 Jira DC에서 조회하고 Cloud 기존 설정과 비교 분석한다."""
        project_stat: dict[str, Any] = {
            "key": project_key,
            "components": [],
            "failed": False,
        }
        print(f"\n[{project_idx}/{total_projects}] 프로젝트 '{project_key}' 설정을 스캔하는 중...")

        try:
            configs = self.dc_client.fetch_project_configurations(project_key)
        except JiraAuthenticationError:
            project_stat["failed"] = True
            self.projects_stats.append(project_stat)
            raise
        except (requests.RequestException, ValueError) as e:
            project_stat["failed"] = True
            self.projects_stats.append(project_stat)
            error_msg = f"프로젝트 '{project_key}' 설정을 DC에서 가져오는데 실패했습니다: {e}"
            print(f"  [오류] {error_msg}")
            self.logger.error("%s", error_msg)
            log_http_error(
                self.logger,
                f"프로젝트 {project_key} 컴포넌트 설정 조회",
                getattr(e, "response", None),
            )
            return False

        print(f"  > 총 {len(configs)}개의 컴포넌트 설정 발견")
        cloud_details_map = self.cloud_client.fetch_configurations_map(project_key)
        self._cloud_details_cache[project_key] = cloud_details_map

        for config_idx, config in enumerate(configs, 1):
            component_name = config.get("componentName") or ""
            try:
                payload, watcher_count, group_count, issue_count = (
                    self.build_cloud_payload(project_key, config)
                )
            except JiraAuthenticationError:
                project_stat["failed"] = True
                self.projects_stats.append(project_stat)
                raise

            target_comp = cloud_details_map.get(component_name)
            is_already_configured = target_comp is not None

            count_info = format_count_info(
                watcher_count, group_count, label_watcher="사용자", label_group="그룹"
            )
            info_suffix = f" {count_info}" if count_info else ""
            print(
                f"  [{config_idx}/{len(configs)}] 컴포넌트 스캔: {component_name}{info_suffix}"
            )

            if is_already_configured:
                target_events = target_comp.get("events") or None
                w_match, g_match, e_match = compare_component_configs(
                    payload["users"],
                    payload["groups"],
                    payload["events"],
                    target_comp.get("users", []),
                    target_comp.get("groups", []),
                    target_events,
                )
                comp_status = "MATCH" if (w_match and g_match and e_match) else "MISMATCH"
                print(
                    f"    [기존 설정 존재 ({comp_status})] Cloud에 이미 등록된 컴포넌트 설정입니다."
                )
            else:
                comp_status = "SCAN_READY"

            t_emails = target_comp.get("users", []) if target_comp else []
            t_groups = target_comp.get("groups", []) if target_comp else []

            project_stat["components"].append(
                {
                    "name": component_name,
                    "raw_config": config,
                    "user_issue_count": issue_count,
                    "source_watchers": watcher_count,
                    "source_groups": group_count,
                    "source_emails": payload["users"],
                    "source_group_names": payload["groups"],
                    "source_events": payload["events"],
                    "target_watchers": len(t_emails),
                    "target_groups": len(t_groups),
                    "target_emails": t_emails,
                    "target_group_names": t_groups,
                    "already_exists": is_already_configured,
                    "status": comp_status,
                }
            )

        self.projects_stats.append(project_stat)
        return not project_stat["failed"]

    def run_scan(self, projects: list[str]) -> bool:
        """전체 프로젝트 설정을 스캔한다 (조회 전용 안전 모드)."""
        self.reset_state()

        total = len(projects)
        print(f"\n총 {total}개 프로젝트 스캔 및 설정 분석을 시작합니다 (조회 전용 모드)...")
        try:
            for index, project_key in enumerate(projects, 1):
                self.scan_project(project_key, index, total)
        except JiraAuthenticationError as e:
            print(f"\n[인증 오류] {e}")
            print("추가 인증 실패와 계정 잠금을 방지하기 위해 스캔을 중단합니다.")
            self.logger.error("스캔 중단: %s", e)
            print_scan_summary(self.projects_stats, self.user_issue_logs, self.config)
            return False

        print_scan_summary(self.projects_stats, self.user_issue_logs, self.config)
        return True

    def migrate_component_config(
        self,
        project_key: str,
        config: dict[str, Any],
        cloud_details_map: dict[str, dict[str, list[str]]],
    ) -> tuple[str, list[str], list[str]]:
        """단일 컴포넌트 설정을 마이그레이션한다."""
        component_name = config.get("componentName") or ""
        authority = config.get("authorityDTO") or {}
        users_obj = authority.get("usersObj") or []
        groups = normalize_groups(authority.get("groups") or [])
        events = normalize_events(config.get("eventTypes") or [])

        target_comp = cloud_details_map.get(component_name)
        if target_comp is not None:
            return "EXISTING", target_comp.get("users", []), target_comp.get("groups", [])

        # 1. 사용자별 DC 이메일 및 Cloud 활성 계정 사전 검증
        valid_user_emails: list[str] = []
        for user in users_obj:
            username = user.get("name")
            display_name = user.get("displayName", username)
            email = self.dc_client.get_user_email(username)

            if not email:
                self.record_user_issue(
                    project_key,
                    component_name,
                    username,
                    None,
                    f"DC에서 이메일 정보를 가져올 수 없음 (표시이름: {display_name})",
                    dedup_tag="dc_email_missing",
                )
                continue

            is_active, _ = self.cloud_client.check_user_exists(email)
            if not is_active:
                self.record_user_issue(
                    project_key,
                    component_name,
                    username,
                    email,
                    f"Jira Cloud에 계정이 존재하지 않거나 비활성화됨 (표시이름: {display_name})",
                    dedup_tag="cloud_user_inactive",
                )
                continue

            valid_user_emails.append(email)

        # 2. 설정 값(이벤트 규칙/그룹) 우선 보존을 위한 페이로드 구성
        payload_users = list(valid_user_emails)
        if not groups and not payload_users and users_obj and self.config.cloud_user:
            payload_users = [self.config.cloud_user]
            self.logger.info(
                "[설정 값 우선 마이그레이션] 프로젝트='%s', 컴포넌트='%s': "
                "유효한 와쳐 사용자가 없어 설정 값(이벤트 규칙 %d개)을 보존하기 위해 "
                "기본 관리자(%s)로 먼저 생성했습니다.",
                project_key,
                component_name,
                len(events),
                self.config.cloud_user,
            )
            print(
                f"    [설정 값 우선 마이그레이션] 사용자 이슈로 인해 기본 관리자({self.config.cloud_user})를 "
                "지정하여 컴포넌트 설정을 먼저 보존 생성합니다."
            )

        payload = {
            "projectKey": project_key,
            "componentName": component_name,
            "events": events,
            "groups": groups,
            "users": payload_users,
        }

        # 3. Cloud REST API 전송
        status, _ = self.cloud_client.post_config(
            project_key,
            component_name,
            payload,
            on_warning=lambda w: self.record_user_issue(
                project_key, component_name, "", None, f"Cloud API 경고: {w}"
            ),
        )
        assigned_emails = payload_users if status in {"SUCCESS", "EXISTING"} else []
        assigned_groups = groups if status in {"SUCCESS", "EXISTING"} else []
        return status, assigned_emails, assigned_groups

    def migrate_project(
        self,
        project_key: str,
        project_idx: int,
        total_projects: int,
        dry_run: bool = False,
    ) -> bool:
        """스캔된 프로젝트의 컴포넌트 설정을 Jira Cloud로 마이그레이션한다."""
        project_stat = next(
            (p for p in self.projects_stats if p["key"] == project_key), None
        )
        if not project_stat:
            self.scan_project(project_key, project_idx, total_projects)
            project_stat = next(
                (p for p in self.projects_stats if p["key"] == project_key), None
            )

        if not project_stat or project_stat.get("failed"):
            return False

        components = project_stat.get("components", [])
        if not components:
            print(
                f"\n[{project_idx}/{total_projects}] 프로젝트 '{project_key}': "
                "마이그레이션할 컴포넌트 설정 없음"
            )
            return True

        print(
            f"\n[{project_idx}/{total_projects}] 프로젝트 '{project_key}' "
            f"마이그레이션 진행 중 (컴포넌트 {len(components)}개)..."
        )
        cloud_details_map = self._cloud_details_cache.get(project_key)
        if cloud_details_map is None:
            cloud_details_map = self.cloud_client.fetch_configurations_map(project_key)
            self._cloud_details_cache[project_key] = cloud_details_map

        for config_idx, comp in enumerate(components, 1):
            component_name = comp["name"]
            raw_config = comp.get("raw_config")
            is_already_configured = comp.get("already_exists", False)
            comp_status = comp.get("status", "UNKNOWN")

            count_info = format_count_info(
                comp.get("source_watchers", 0),
                comp.get("source_groups", 0),
                label_watcher="사용자",
                label_group="그룹",
            )
            info_suffix = f" {count_info}" if count_info else ""
            print(
                f"  [{config_idx}/{len(components)}] 마이그레이션 처리: "
                f"{component_name}{info_suffix}"
            )

            if dry_run:
                print("    [DRY-RUN] 데이터 변환 및 검증 완료")
                if not is_already_configured:
                    comp["status"] = "DRY-RUN"
                continue

            if is_already_configured:
                print(
                    f"    [건너뜀] 이미 Jira Cloud에 존재하는 컴포넌트 설정입니다 ({comp_status})."
                )
                continue

            if not raw_config:
                continue

            res_status, assigned_emails, assigned_groups = self.migrate_component_config(
                project_key, raw_config, cloud_details_map
            )
            comp["status"] = res_status
            if res_status in {"SUCCESS", "EXISTING"}:
                comp["target_emails"] = assigned_emails
                comp["target_group_names"] = assigned_groups
                comp["target_watchers"] = len(assigned_emails)
                comp["target_groups"] = len(assigned_groups)
            else:
                project_stat["failed"] = True

        return not project_stat["failed"]

    def run_migration(self, projects: list[str]) -> int:
        """스캔된 프로젝트 설정을 Jira Cloud로 실제 마이그레이션한다."""
        missing_vars = self.config.validate(require_dc=True, require_cloud=True)
        if missing_vars:
            print(
                "\n오류: 마이그레이션을 위한 Cloud 환경변수가 정의되어 있지 않습니다: "
                f"{', '.join(missing_vars)}"
            )
            return 1

        total = len(projects)
        print(
            f"\n총 {total}개 프로젝트 마이그레이션을 시작합니다 "
            "(설정 값 우선 마이그레이션 후 사용자 할당)..."
        )
        try:
            for index, project_key in enumerate(projects, 1):
                self.migrate_project(project_key, index, total, dry_run=False)
        except JiraAuthenticationError as e:
            print(f"\n[인증 오류] {e}")
            print("추가 인증 실패와 계정 잠금을 방지하기 위해 작업을 중단합니다.")
            self.logger.error("작업 중단: %s", e)
            print_migration_summary(
                self.projects_stats, self.user_issue_logs, self.config
            )
            return 2

        print_migration_summary(self.projects_stats, self.user_issue_logs, self.config)
        return 1 if any(p.get("failed") for p in self.projects_stats) else 0

    def test_cloud_api(self, project_key: Optional[str] = None) -> bool:
        """Cloud REST API 조회 기능 동작을 테스트한다 (GET 전용, 데이터 변경 없음)."""
        print("\n" + "=" * 60)
        print(
            f"       Cloud REST API 조회 테스트 "
            f"(환경: {self.config.source_env} / {self.config.cloud_env_prefix})"
        )
        print("=" * 60)

        missing_vars = self.config.validate(require_dc=False, require_cloud=True)
        if missing_vars:
            print(f"[오류] Cloud 환경변수 설정이 부족합니다: {', '.join(missing_vars)}")
            self.logger.error(
                "Cloud REST API 테스트 실패: 환경변수 미설정 (%s)",
                ", ".join(missing_vars),
            )
            return False

        print(f"• Cloud URL                 : {self.config.cloud_url}")
        print(f"• Component Watcher API URL : {self.config.cloud_api_url or '미설정'}")
        print(f"• 계정 이메일               : {self.config.cloud_user}")
        print(f"• API 토큰                  : {'*' * 8 if self.config.cloud_token else '미설정'}")
        print(f"• SSL 검증 여부             : {self.config.verify_ssl}")

        myself_url = f"{self.config.cloud_url}/rest/api/3/myself"
        print("\n1. Jira Cloud 인증 및 GET API 테스트 중...")
        print(f"   요청 URL: GET {myself_url}")

        try:
            response = self.cloud_client.get_myself()
            if response.status_code == 200:
                user_data = response.json()
                print("   [성공] 인증 및 조회 성공 (Status: 200)")
                print(f"     - 표시 이름: {user_data.get('displayName', 'N/A')}")
                print(f"     - 계정 ID: {user_data.get('accountId', 'N/A')}")
                print(f"     - 이메일: {user_data.get('emailAddress', 'N/A')}")
            else:
                print(f"   [실패] HTTP {response.status_code}")
                log_http_error(
                    self.logger, "Cloud REST API (myself) 조회 테스트", response
                )
                return False
        except (requests.RequestException, ValueError) as e:
            print(f"   [오류] 요청 실패: {e}")
            self.logger.error("Cloud REST API (myself) 조회 실패: %s", e)
            return False

        if not project_key:
            try:
                project_key = (
                    input("\n조회 테스트할 프로젝트 키를 입력하세요 (예: DEMO, 엔터 시 건너뜀): ")
                    .strip()
                    .upper()
                )
            except (KeyboardInterrupt, EOFError):
                project_key = ""

        if not project_key:
            print(
                "\n프로젝트 키가 입력되지 않아 기본 인증 테스트(myself GET) 성공 결과만 출력하고 종료합니다."
            )
            print("=" * 60)
            return True

        print(f"\n2. 프로젝트 '{project_key}' REST API 조회 테스트 중...")

        project_url = f"{self.config.cloud_url}/rest/api/3/project/{project_key}"
        print(f"   (A) Jira 프로젝트 정보 조회 (GET {project_url})")
        try:
            p_resp = self.cloud_client.get_project(project_key)
            if p_resp.status_code == 200:
                p_data = p_resp.json()
                print(
                    f"       [성공] 프로젝트명: '{p_data.get('name')}', ID: {p_data.get('id')}"
                )
            else:
                print(f"       [참고] HTTP {p_resp.status_code}")
                log_http_error(
                    self.logger, f"Cloud REST API project/{project_key} 조회", p_resp
                )
        except (requests.RequestException, ValueError) as e:
            print(f"       [오류] {e}")

        config_urls = [
            ("Component Watcher Cloud API Base", self.config.cloud_api_url),
            (
                "Custom API (/configurations)",
                f"{self.config.cloud_api_url.rstrip('/')}/configurations/{project_key}",
            ),
            (
                "App API (rest/componentwatcher)",
                f"{self.config.cloud_url}/rest/componentwatcher/1.0/config/configurations/{project_key}",
            ),
        ]

        print("   (B) Component Watcher 설정 엔드포인트 응답 테스트")
        cw_success = False
        for label, url in config_urls:
            try:
                cw_resp = self.cloud_client.session.get(
                    url,
                    headers=self.cloud_client.headers,
                    auth=self.cloud_client.auth,
                    timeout=10,
                    verify=self.config.verify_ssl,
                )
                if cw_resp.status_code == 200:
                    cw_data = cw_resp.json()
                    items = (
                        cw_data.get("data", cw_data)
                        if isinstance(cw_data, dict)
                        else cw_data
                    )
                    item_count = (
                        len(items) if isinstance(items, list) else (1 if items else 0)
                    )
                    print(
                        f"       [성공] {label}: {item_count}개 설정 조회됨 (Status: 200)"
                    )
                    cw_success = True
                    break
                if cw_resp.status_code == 405:
                    print(
                        f"       [확인] {label}: HTTP 405 (엔드포인트 접속 확인됨 - POST 전용 엔드포인트)"
                    )
                    cw_success = True
                else:
                    print(f"       [참고] {label}: HTTP {cw_resp.status_code}")
            except (requests.RequestException, ValueError) as e:
                print(f"       [오류] {label}: {e}")

        if not cw_success:
            print(
                "       [참고] Component Watcher 전용 API 조회가 안되거나 대상 설정이 등록되어 있지 않을 수 있습니다."
            )

        print("\n" + "=" * 60)
        print(f"  Cloud REST API ({self.config.cloud_env_prefix}) 조회 테스트 완료")
        print("=" * 60 + "\n")
        return True


def parse_args(default_projects_file: Path) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Jira Component Watcher 스캔 및 마이그레이션 도구"
    )
    parser.add_argument(
        "--env", choices=["stg", "ops"], help="소스(Jira DC) 환경 선택"
    )
    parser.add_argument(
        "--source-env", choices=["stg", "ops"], help="소스(Jira DC) 환경 선택"
    )
    parser.add_argument(
        "--target-env",
        choices=["sandbox", "stg", "ops"],
        help="대상(Jira Cloud) 환경 선택",
    )
    parser.add_argument(
        "--target",
        choices=["sandbox", "stg", "ops"],
        help="대상(Jira Cloud) 환경 선택",
    )
    parser.add_argument(
        "--scan-only",
        action="store_true",
        help="스캔 및 대시보드 생성만 수행 (Jira Cloud 마이그레이션 미수행)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="--scan-only와 동일 (스캔 및 데이터 검증만 수행)",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="스캔 후 마이그레이션 진행 여부 프롬프트 없이 즉시 진행",
    )
    parser.add_argument(
        "--real-run",
        action="store_true",
        help="스캔 후 바로 실제 마이그레이션 실행",
    )
    parser.add_argument(
        "--test-cloud",
        action="store_true",
        help="Cloud REST API (Cloud Target) 조회 동작 테스트",
    )
    parser.add_argument(
        "--file",
        default=str(default_projects_file),
        help="프로젝트 파일 (기본값: data/projects.txt)",
    )
    parser.add_argument("--project", help="테스트 시 사용할 특정 프로젝트 키")
    return parser.parse_args()


def interactive_select_mode(args: argparse.Namespace) -> argparse.Namespace:
    """CLI 파라미터가 명시되지 않은 경우 대화형 메뉴로 작업 모드를 선택받는다."""
    if args.scan_only or args.dry_run or args.yes or args.real_run or args.test_cloud:
        return args

    print("\n" + "=" * 60)
    print("             Jira Component Watcher 실행 모드 선택")
    print("=" * 60)
    print("1. [추천] 스캔 후 확인하여 마이그레이션")
    print("   ➔ 먼저 DC 설정을 분석하고 대시보드를 생성한 후, 진행 여부를 물어봅니다.")
    print("2. 스캔 전용 모드 (조회 및 대시보드 리포트 생성만 수행)")
    print("   ➔ Jira DC 설정을 스캔하여 dashboard.html을 생성합니다 (Cloud 마이그레이션 안 함).")
    print("3. 원클릭 마이그레이션 모드 (자동 진행)")
    print("   ➔ 스캔 후 확인 질문 없이 즉시 Jira Cloud로 마이그레이션을 진행합니다.")
    print("4. Jira Cloud REST API 연결 및 응답 테스트")
    print("   ➔ Jira Cloud 및 Component Watcher API 연결 상태를 점검합니다.")
    print("=" * 60)

    while True:
        try:
            choice = input("실행할 모드를 선택하세요 (1~4, 기본값: 1): ").strip()
            if not choice or choice == "1":
                break
            if choice == "2":
                args.scan_only = True
                break
            if choice == "3":
                args.yes = True
                break
            if choice == "4":
                args.test_cloud = True
                break
            print("잘못된 입력입니다. 1, 2, 3, 4 중에서 선택해주세요.")
        except (KeyboardInterrupt, EOFError):
            print("\n작업이 취소되었습니다.")
            raise SystemExit(0)

    return args


def main() -> int:
    default_projects_file = find_default_projects_file(SCRIPT_DIR)
    args = parse_args(default_projects_file)

    try:
        config = load_config(
            script_dir=SCRIPT_DIR,
            source_env=args.source_env or args.env,
            target_env=args.target_env or args.target,
            need_target=True,
            require_env_file=True,
        )
    except FileNotFoundError as e:
        print(f"오류: {e}")
        return 1

    args = interactive_select_mode(args)
    if not args.test_cloud:
        args.file = interactive_select_project_file(args.file, default_projects_file)

    logger = setup_logging(config.log_file, header="Component Watcher Log Started")
    service = ComponentWatcherService(config, logger)

    if args.test_cloud:
        config.print_target_domain_info("Cloud REST API 조회 테스트")
        return 0 if service.test_cloud_api(project_key=args.project) else 1

    is_scan_only = bool(args.scan_only or args.dry_run)
    mode_desc = (
        "스캔 전용 (Cloud 변경 없음)" if is_scan_only else "스캔 후 마이그레이션"
    )
    config.print_target_domain_info(mode_desc)

    missing_vars = config.validate(require_dc=True, require_cloud=False)
    if missing_vars:
        print(
            f"오류: env 파일에 다음 변수가 정의되어 있지 않습니다: {', '.join(missing_vars)}"
        )
        return 1

    try:
        projects, projects_path = load_projects(args.file, script_dir=SCRIPT_DIR)
    except FileNotFoundError as e:
        print(f"오류: {e}")
        return 1

    if not projects:
        print("처리할 프로젝트가 없습니다.")
        return 1

    logger.info(
        "실행 설정: environment=%s, target=%s, scan_only=%s, yes=%s, "
        "dc_url=%s, cloud_url=%s, ssl_verify=%s, env_path=%s, projects_path=%s",
        config.source_env,
        config.target_env,
        is_scan_only,
        args.yes,
        config.dc_base_url,
        config.cloud_url or "not-required",
        config.verify_ssl,
        config.env_path,
        projects_path,
    )
    print(f"'{projects_path}' 파일에서 총 {len(projects)}개의 프로젝트를 로드했습니다.")

    # 1단계: 스캔 실행
    if not service.run_scan(projects):
        return 1

    if is_scan_only:
        print("\n모든 프로젝트의 스캔 작업이 완료되었습니다 (Jira Cloud 마이그레이션 미수행).")
        return 0

    # 2단계: 마이그레이션 진행 여부 확인
    if not args.yes and not args.real_run:
        print("\n" + "=" * 60)
        print("           Jira Cloud 마이그레이션 진행 확인")
        print("=" * 60)
        print("스캔 및 설정 분석이 완료되었습니다. (dashboard.html 생성됨)")
        try:
            confirm = (
                input(
                    "\n위 스캔 결과를 바탕으로 Jira Cloud로 migration(마이그레이션)을 진행하시겠습니까? (Y/N, 기본값: Y): "
                )
                .strip()
                .upper()
            )
        except (KeyboardInterrupt, EOFError):
            confirm = "N"

        if confirm and confirm != "Y":
            print("\n마이그레이션이 취소되었습니다. (스캔 결과 대시보드만 보존됩니다)")
            return 0

    # 3단계: 실제 마이그레이션 실행
    return service.run_migration(projects)


DASHBOARD_TEMPLATE = r'''<!DOCTYPE html>
<html lang="ko">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Jira Component Watcher 스캔 대시보드 (__ENV_NAME__)</title>
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&display=swap" rel="stylesheet">
    <style>
        :root {
            --bg-primary: #0f172a;
            --bg-card: #1e293b;
            --bg-card-hover: #334155;
            --border-color: #334155;
            --text-primary: #f8fafc;
            --text-secondary: #94a3b8;
            --accent-blue: #3b82f6;
            --accent-blue-bg: rgba(59, 130, 246, 0.15);
            --accent-green: #10b981;
            --accent-green-bg: rgba(16, 185, 129, 0.15);
            --accent-purple: #8b5cf6;
            --accent-purple-bg: rgba(139, 92, 246, 0.15);
            --accent-amber: #f59e0b;
            --accent-amber-bg: rgba(245, 158, 11, 0.15);
            --accent-pink: #ec4899;
            --accent-pink-bg: rgba(236, 72, 153, 0.15);
        }

        * {
            box-sizing: border-box;
            margin: 0;
            padding: 0;
        }

        body {
            font-family: 'Inter', -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            background-color: var(--bg-primary);
            color: var(--text-primary);
            padding: 2rem;
            min-height: 100vh;
            line-height: 1.5;
        }

        .container {
            max-width: 1400px;
            margin: 0 auto;
        }

        header {
            display: flex;
            justify-content: space-between;
            align-items: center;
            padding-bottom: 1.5rem;
            margin-bottom: 2rem;
            border-bottom: 1px solid var(--border-color);
            flex-wrap: wrap;
            gap: 1rem;
        }

        .header-title h1 {
            font-size: 1.75rem;
            font-weight: 700;
            letter-spacing: -0.025em;
            display: flex;
            align-items: center;
            gap: 0.75rem;
        }

        .env-badge {
            font-size: 0.85rem;
            padding: 0.25rem 0.75rem;
            border-radius: 9999px;
            background: var(--accent-blue-bg);
            color: var(--accent-blue);
            border: 1px solid rgba(59, 130, 246, 0.3);
            font-weight: 600;
        }

        .header-meta {
            color: var(--text-secondary);
            font-size: 0.9rem;
            display: flex;
            align-items: center;
            gap: 1rem;
        }

        .meta-item {
            display: flex;
            align-items: center;
            gap: 0.4rem;
        }

        .stats-grid {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
            gap: 1.25rem;
            margin-bottom: 2rem;
        }

        .stat-card {
            background-color: var(--bg-card);
            border: 1px solid var(--border-color);
            border-radius: 0.75rem;
            padding: 1.25rem;
            transition: transform 0.2s ease, border-color 0.2s ease;
            position: relative;
            overflow: hidden;
        }

        .stat-card:hover {
            transform: translateY(-2px);
            border-color: var(--accent-blue);
        }

        .stat-card::before {
            content: '';
            position: absolute;
            top: 0;
            left: 0;
            width: 100%;
            height: 3px;
        }

        .stat-card.blue::before { background: var(--accent-blue); }
        .stat-card.green::before { background: var(--accent-green); }
        .stat-card.purple::before { background: var(--accent-purple); }
        .stat-card.amber::before { background: var(--accent-amber); }
        .stat-card.pink::before { background: var(--accent-pink); }

        .stat-header {
            display: flex;
            justify-content: space-between;
            align-items: center;
            color: var(--text-secondary);
            font-size: 0.875rem;
            font-weight: 500;
            margin-bottom: 0.5rem;
        }

        .stat-value {
            font-size: 2rem;
            font-weight: 700;
            letter-spacing: -0.03em;
            margin-bottom: 0.25rem;
        }

        .stat-sub {
            font-size: 0.8rem;
            color: var(--text-secondary);
        }

        .progress-bar-bg {
            width: 100%;
            height: 6px;
            background: rgba(255, 255, 255, 0.1);
            border-radius: 3px;
            margin-top: 0.75rem;
            overflow: hidden;
        }

        .progress-bar-fill {
            height: 100%;
            border-radius: 3px;
            transition: width 0.5s ease;
        }

        .controls-card {
            background-color: var(--bg-card);
            border: 1px solid var(--border-color);
            border-radius: 0.75rem;
            padding: 1.25rem;
            margin-bottom: 2rem;
            display: flex;
            flex-direction: column;
            gap: 1rem;
        }

        .controls-top {
            display: flex;
            gap: 1rem;
            flex-wrap: wrap;
            align-items: center;
            justify-content: space-between;
        }

        .search-wrapper {
            position: relative;
            flex: 1;
            min-width: 280px;
        }

        .search-wrapper svg {
            position: absolute;
            left: 1rem;
            top: 50%;
            transform: translateY(-50%);
            width: 18px;
            height: 18px;
            fill: var(--text-secondary);
        }

        .search-input {
            width: 100%;
            padding: 0.75rem 1rem 0.75rem 2.75rem;
            background-color: var(--bg-primary);
            border: 1px solid var(--border-color);
            border-radius: 0.5rem;
            color: var(--text-primary);
            font-size: 0.95rem;
            outline: none;
            transition: border-color 0.2s ease;
        }

        .search-input:focus {
            border-color: var(--accent-blue);
        }

        .filter-group {
            display: flex;
            gap: 0.5rem;
            flex-wrap: wrap;
        }

        .filter-btn {
            padding: 0.5rem 1rem;
            background-color: var(--bg-primary);
            border: 1px solid var(--border-color);
            border-radius: 0.5rem;
            color: var(--text-secondary);
            font-size: 0.85rem;
            font-weight: 500;
            cursor: pointer;
            transition: all 0.2s ease;
            display: flex;
            align-items: center;
            gap: 0.4rem;
        }

        .filter-btn:hover {
            background-color: var(--bg-card-hover);
            color: var(--text-primary);
        }

        .filter-btn.active {
            background-color: var(--accent-blue);
            color: #ffffff;
            border-color: var(--accent-blue);
        }

        .sort-select {
            padding: 0.5rem 1rem;
            background-color: var(--bg-primary);
            border: 1px solid var(--border-color);
            border-radius: 0.5rem;
            color: var(--text-primary);
            font-size: 0.85rem;
            outline: none;
            cursor: pointer;
        }

        .projects-header {
            display: flex;
            justify-content: space-between;
            align-items: center;
            margin-bottom: 1rem;
            font-size: 0.95rem;
            color: var(--text-secondary);
        }

        .projects-grid {
            display: grid;
            grid-template-columns: 1fr;
            gap: 1rem;
        }

        .project-card {
            background-color: var(--bg-card);
            border: 1px solid var(--border-color);
            border-radius: 0.75rem;
            overflow: hidden;
            transition: border-color 0.2s ease;
        }

        .project-card:hover {
            border-color: rgba(255, 255, 255, 0.2);
        }

        .project-card-header {
            padding: 1rem 1.25rem;
            display: flex;
            align-items: center;
            justify-content: space-between;
            background-color: rgba(255, 255, 255, 0.02);
            cursor: pointer;
            user-select: none;
        }

        .project-key-badge {
            font-size: 1.1rem;
            font-weight: 700;
            color: var(--text-primary);
            display: flex;
            align-items: center;
            gap: 0.75rem;
        }

        .tag-pill {
            font-size: 0.75rem;
            padding: 0.2rem 0.6rem;
            border-radius: 0.25rem;
            font-weight: 600;
        }

        .tag-configured {
            background-color: var(--accent-green-bg);
            color: var(--accent-green);
            border: 1px solid rgba(16, 185, 129, 0.3);
        }

        .tag-empty {
            background-color: rgba(148, 163, 184, 0.1);
            color: var(--text-secondary);
            border: 1px solid rgba(148, 163, 184, 0.2);
        }

        .project-summary-badges {
            display: flex;
            align-items: center;
            gap: 0.75rem;
        }

        .badge-count {
            font-size: 0.8rem;
            padding: 0.25rem 0.6rem;
            border-radius: 0.375rem;
            background: var(--bg-primary);
            color: var(--text-secondary);
            border: 1px solid var(--border-color);
            display: flex;
            align-items: center;
            gap: 0.3rem;
        }

        .badge-count strong {
            color: var(--text-primary);
        }

        .chevron {
            width: 20px;
            height: 20px;
            fill: var(--text-secondary);
            transition: transform 0.2s ease;
        }

        .project-card.expanded .chevron {
            transform: rotate(180deg);
        }

        .project-details {
            display: none;
            padding: 0 1.25rem 1.25rem 1.25rem;
            border-top: 1px solid var(--border-color);
        }

        .project-card.expanded .project-details {
            display: block;
        }

        .comp-table {
            width: 100%;
            border-collapse: collapse;
            margin-top: 1rem;
            font-size: 0.875rem;
        }

        .comp-table th {
            text-align: left;
            padding: 0.6rem 0.75rem;
            color: var(--text-secondary);
            border-bottom: 1px solid var(--border-color);
            font-weight: 500;
        }

        .comp-table td {
            padding: 0.75rem;
            border-bottom: 1px solid rgba(255, 255, 255, 0.05);
            vertical-align: top;
        }

        .comp-table tr:last-child td {
            border-bottom: none;
        }

        .comp-name {
            font-weight: 600;
            color: var(--accent-blue);
        }

        .chip-list {
            display: flex;
            flex-wrap: wrap;
            gap: 0.35rem;
        }

        .user-chip {
            background: var(--accent-purple-bg);
            color: #c4b5fd;
            border: 1px solid rgba(139, 92, 246, 0.3);
            font-size: 0.78rem;
            padding: 0.15rem 0.5rem;
            border-radius: 0.25rem;
        }

        .group-chip {
            background: var(--accent-amber-bg);
            color: #fde68a;
            border: 1px solid rgba(245, 158, 11, 0.3);
            font-size: 0.78rem;
            padding: 0.15rem 0.5rem;
            border-radius: 0.25rem;
        }

        .no-data {
            color: var(--text-secondary);
            font-style: italic;
            font-size: 0.8rem;
        }

        .empty-results {
            text-align: center;
            padding: 4rem 2rem;
            background: var(--bg-card);
            border-radius: 0.75rem;
            border: 1px dashed var(--border-color);
            color: var(--text-secondary);
        }

        .charts-grid {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
            gap: 1.25rem;
            margin-bottom: 2rem;
        }

        .chart-card {
            background-color: var(--bg-card);
            border: 1px solid var(--border-color);
            border-radius: 0.75rem;
            padding: 1.25rem;
        }

        .chart-card h3 {
            font-size: 1rem;
            font-weight: 600;
            margin-bottom: 1rem;
            display: flex;
            align-items: center;
            gap: 0.5rem;
        }

        .bar-item {
            margin-bottom: 0.75rem;
        }

        .bar-info {
            display: flex;
            justify-content: space-between;
            font-size: 0.85rem;
            margin-bottom: 0.25rem;
        }

        .bar-track {
            height: 8px;
            background: rgba(255, 255, 255, 0.1);
            border-radius: 4px;
            overflow: hidden;
        }

        .bar-fill {
            height: 100%;
            border-radius: 4px;
            background: linear-gradient(90deg, var(--accent-blue), var(--accent-purple));
        }
    </style>
</head>
<body>
    <div class="container">
        <header>
            <div class="header-title">
                <h1>
                    <span>📊 Component Watcher 대시보드</span>
                    <span class="env-badge">__ENV_NAME__ 환경</span>
                </h1>
            </div>
            <div class="header-meta">
                <div class="meta-item">
                    <span>🕒 생성 시각:</span>
                    <strong>__GENERATED_AT__</strong>
                </div>
            </div>
        </header>

        <div class="stats-grid" id="statCards"></div>
        <div class="charts-grid" id="chartsGrid"></div>

        <div class="controls-card">
            <div class="controls-top">
                <div class="search-wrapper">
                    <svg viewBox="0 0 24 24"><path d="M15.5 14h-.79l-.28-.27C15.41 12.59 16 11.11 16 9.5 16 5.91 13.09 3 9.5 3S3 5.91 3 9.5 5.91 16 9.5 16c1.61 0 3.09-.59 4.23-1.57l.27.28v.79l5 4.99L20.49 19l-4.99-5zm-6 0C7.01 14 5 11.99 5 9.5S7.01 5 9.5 5 14 7.01 14 9.5 11.99 14 9.5 14z"/></svg>
                    <input type="text" id="searchInput" class="search-input" placeholder="프로젝트 키, 컴포넌트명, 사용자 이메일, 그룹명 검색...">
                </div>
                <div class="filter-group" id="filterButtons">
                    <button class="filter-btn active" data-filter="all">전체 프로젝트</button>
                    <button class="filter-btn" data-filter="configured">설정 존재만</button>
                    <button class="filter-btn" data-filter="users">사용자 와쳐 있음</button>
                    <button class="filter-btn" data-filter="groups">그룹 와쳐 있음</button>
                    <button class="filter-btn" data-filter="empty">설정 없음</button>
                </div>
                <select id="sortSelect" class="sort-select">
                    <option value="key-asc">프로젝트 키 (오름차순)</option>
                    <option value="key-desc">프로젝트 키 (내림차순)</option>
                    <option value="comp-desc">컴포넌트 설정수 (높은순)</option>
                    <option value="watchers-desc">와쳐 사용자수 (높은순)</option>
                    <option value="groups-desc">와쳐 그룹수 (높은순)</option>
                </select>
            </div>
        </div>

        <div class="projects-header">
            <span id="resultsCount">결과 불러오는 중...</span>
            <button class="filter-btn" id="toggleExpandBtn">모두 펼치기 / 접기</button>
        </div>

        <div class="projects-grid" id="projectsGrid"></div>
    </div>

    <script>
        const rawData = __STATS_JSON__;

        let allProjects = rawData || [];
        let currentFilter = 'all';
        let currentSearch = '';
        let currentSort = 'key-asc';
        let allExpanded = false;

        function escapeHtml(value) {
            return String(value ?? '')
                .replace(/&/g, '&amp;')
                .replace(/</g, '&lt;')
                .replace(/>/g, '&gt;')
                .replace(/"/g, '&quot;')
                .replace(/'/g, '&#39;');
        }

        function initStats() {
            const totalProjects = allProjects.length;
            const configuredProjects = allProjects.filter(p => p.components && p.components.length > 0);
            const emptyProjectsCount = totalProjects - configuredProjects.length;

            let totalComponents = 0;
            let totalWatcherUsers = 0;
            let totalWatcherGroups = 0;
            const uniqueUsers = new Set();
            const uniqueGroups = new Set();
            const projectWatcherCounts = [];

            configuredProjects.forEach(p => {
                let projUsers = 0;
                let projGroups = 0;
                p.components.forEach(c => {
                    totalComponents++;
                    const uCnt = c.source_watchers || 0;
                    const gCnt = c.source_groups || 0;
                    totalWatcherUsers += uCnt;
                    totalWatcherGroups += gCnt;
                    projUsers += uCnt;
                    projGroups += gCnt;

                    (c.source_emails || []).forEach(u => uniqueUsers.add(u));
                    (c.source_group_names || []).forEach(g => uniqueGroups.add(g));
                });
                projectWatcherCounts.push({
                    key: p.key,
                    comps: p.components.length,
                    users: projUsers,
                    groups: projGroups,
                    totalWatchers: projUsers + projGroups
                });
            });

            const configPct = totalProjects > 0 ? ((configuredProjects.length / totalProjects) * 100).toFixed(1) : 0;

            const statCardsEl = document.getElementById('statCards');
            statCardsEl.innerHTML = `
                <div class="stat-card blue">
                    <div class="stat-header">
                        <span>총 대상 프로젝트</span>
                        <span>📁</span>
                    </div>
                    <div class="stat-value">${totalProjects}</div>
                    <div class="stat-sub">스캔 대상 전체 프로젝트</div>
                </div>
                <div class="stat-card green">
                    <div class="stat-header">
                        <span>설정 보유 프로젝트</span>
                        <span>⚙️</span>
                    </div>
                    <div class="stat-value">${configuredProjects.length} <span style="font-size:1.1rem; font-weight:400; color:var(--accent-green);">(${configPct}%)</span></div>
                    <div class="stat-sub">설정 없음: ${emptyProjectsCount}개 프로젝트</div>
                    <div class="progress-bar-bg">
                        <div class="progress-bar-fill" style="width: ${configPct}%; background: var(--accent-green);"></div>
                    </div>
                </div>
                <div class="stat-card purple">
                    <div class="stat-header">
                        <span>컴포넌트 설정 총합</span>
                        <span>🧩</span>
                    </div>
                    <div class="stat-value">${totalComponents}</div>
                    <div class="stat-sub">등록된 전체 Component 규칙</div>
                </div>
                <div class="stat-card amber">
                    <div class="stat-header">
                        <span>와쳐 지정 사용자</span>
                        <span>👤</span>
                    </div>
                    <div class="stat-value">${uniqueUsers.size} <span style="font-size:1.1rem; font-weight:400; color:var(--text-secondary);">(누적 ${totalWatcherUsers}명)</span></div>
                    <div class="stat-sub">중복 제외 유니크 사용자 이메일 수</div>
                </div>
                <div class="stat-card pink">
                    <div class="stat-header">
                        <span>와쳐 지정 그룹</span>
                        <span>👥</span>
                    </div>
                    <div class="stat-value">${uniqueGroups.size} <span style="font-size:1.1rem; font-weight:400; color:var(--text-secondary);">(누적 ${totalWatcherGroups}개)</span></div>
                    <div class="stat-sub">중복 제외 유니크 와쳐 그룹 수</div>
                </div>
            `;

            renderCharts(projectWatcherCounts, uniqueUsers.size, uniqueGroups.size);
        }

        function renderCharts(projectWatcherCounts, userCount, groupCount) {
            const chartsGrid = document.getElementById('chartsGrid');

            const topProjects = [...projectWatcherCounts]
                .sort((a, b) => b.totalWatchers - a.totalWatchers || b.comps - a.comps)
                .slice(0, 5);
            const maxWatchers = topProjects.length > 0 ? Math.max(...topProjects.map(p => p.totalWatchers), 1) : 1;

            let topHtml = topProjects.map(p => {
                const pct = ((p.totalWatchers / maxWatchers) * 100).toFixed(0);
                return `
                    <div class="bar-item">
                        <div class="bar-info">
                            <strong>${escapeHtml(p.key)}</strong>
                            <span>컴포넌트 ${p.comps}개 | 와쳐 ${p.users}명, 그룹 ${p.groups}개</span>
                        </div>
                        <div class="bar-track">
                            <div class="bar-fill" style="width: ${pct}%;"></div>
                        </div>
                    </div>
                `;
            }).join('');

            if (topProjects.length === 0) {
                topHtml = '<div class="no-data">와쳐 설정이 등록된 프로젝트가 없습니다.</div>';
            }

            const totalEntities = userCount + groupCount;
            const userPct = totalEntities > 0 ? (userCount / totalEntities) * 100 : 50;
            const groupPct = totalEntities > 0 ? (groupCount / totalEntities) * 100 : 50;

            chartsGrid.innerHTML = `
                <div class="chart-card">
                    <h3>🔥 와쳐 설정이 가장 많은 프로젝트 TOP 5</h3>
                    <div>${topHtml}</div>
                </div>
                <div class="chart-card">
                    <h3>💡 와쳐 유형별 점유 비율</h3>
                    <div style="display: flex; gap: 1rem; margin-top: 1rem; align-items: center; justify-content: space-around;">
                        <div style="text-align: center;">
                            <div style="font-size: 1.8rem; font-weight: 700; color: var(--accent-purple);">${userCount}</div>
                            <div style="font-size: 0.85rem; color: var(--text-secondary);">유니크 사용자</div>
                        </div>
                        <div style="font-size: 1.5rem; color: var(--border-color);">/</div>
                        <div style="text-align: center;">
                            <div style="font-size: 1.8rem; font-weight: 700; color: var(--accent-amber);">${groupCount}</div>
                            <div style="font-size: 0.85rem; color: var(--text-secondary);">유니크 그룹</div>
                        </div>
                    </div>
                    <div class="progress-bar-bg" style="height: 12px; margin-top: 1.25rem;">
                        <div style="display: flex; height: 100%;">
                            <div style="width: ${userPct}%; background: var(--accent-purple);"></div>
                            <div style="width: ${groupPct}%; background: var(--accent-amber);"></div>
                        </div>
                    </div>
                </div>
            `;
        }

        function filterAndRender() {
            const searchLower = currentSearch.toLowerCase().trim();

            const filtered = allProjects.filter(p => {
                const comps = p.components || [];
                const hasConfig = comps.length > 0;

                let hasUserWatchers = false;
                let hasGroupWatchers = false;

                comps.forEach(c => {
                    if ((c.source_watchers || 0) > 0) hasUserWatchers = true;
                    if ((c.source_groups || 0) > 0) hasGroupWatchers = true;
                });

                if (currentFilter === 'configured' && !hasConfig) return false;
                if (currentFilter === 'users' && !hasUserWatchers) return false;
                if (currentFilter === 'groups' && !hasGroupWatchers) return false;
                if (currentFilter === 'empty' && hasConfig) return false;

                if (searchLower) {
                    const keyMatch = (p.key || '').toLowerCase().includes(searchLower);
                    const compMatch = comps.some(c => {
                        const nameMatch = c.name && c.name.toLowerCase().includes(searchLower);
                        const userMatch = (c.source_emails || []).some(u => u.toLowerCase().includes(searchLower));
                        const groupMatch = (c.source_group_names || []).some(g => g.toLowerCase().includes(searchLower));
                        return nameMatch || userMatch || groupMatch;
                    });
                    return keyMatch || compMatch;
                }

                return true;
            });

            filtered.sort((a, b) => {
                const compsA = a.components || [];
                const compsB = b.components || [];

                const watchersA = compsA.reduce((sum, c) => sum + (c.source_watchers || 0), 0);
                const watchersB = compsB.reduce((sum, c) => sum + (c.source_watchers || 0), 0);

                const groupsA = compsA.reduce((sum, c) => sum + (c.source_groups || 0), 0);
                const groupsB = compsB.reduce((sum, c) => sum + (c.source_groups || 0), 0);

                if (currentSort === 'key-asc') return a.key.localeCompare(b.key);
                if (currentSort === 'key-desc') return b.key.localeCompare(a.key);
                if (currentSort === 'comp-desc') return compsB.length - compsA.length || a.key.localeCompare(b.key);
                if (currentSort === 'watchers-desc') return watchersB - watchersA || a.key.localeCompare(b.key);
                if (currentSort === 'groups-desc') return groupsB - groupsA || a.key.localeCompare(b.key);
                return 0;
            });

            document.getElementById('resultsCount').innerText = `총 ${filtered.length}개 프로젝트 표시 중 (전체 ${allProjects.length}개 중)`;
            renderProjectsList(filtered);
        }

        function renderProjectsList(projects) {
            const grid = document.getElementById('projectsGrid');
            if (projects.length === 0) {
                grid.innerHTML = `
                    <div class="empty-results">
                        <h3>🔍 검색 결과가 없습니다</h3>
                        <p style="margin-top:0.5rem;">검색어나 필터 조건을 변경해 보세요.</p>
                    </div>
                `;
                return;
            }

            grid.innerHTML = projects.map(p => {
                const comps = p.components || [];
                const hasConfig = comps.length > 0;

                let totalUserCount = 0;
                let totalGroupCount = 0;

                comps.forEach(c => {
                    totalUserCount += (c.source_watchers || 0);
                    totalGroupCount += (c.source_groups || 0);
                });

                const statusTag = hasConfig
                    ? `<span class="tag-pill tag-configured">설정 존재 (${comps.length}개)</span>`
                    : `<span class="tag-pill tag-empty">설정 없음</span>`;

                const compRows = comps.map(c => {
                    const uList = c.source_emails || [];
                    const gList = c.source_group_names || [];

                    const uChips = uList.length > 0
                        ? uList.map(u => `<span class="user-chip">${escapeHtml(u)}</span>`).join('')
                        : '<span class="no-data">없음</span>';

                    const gChips = gList.length > 0
                        ? gList.map(g => `<span class="group-chip">${escapeHtml(g)}</span>`).join('')
                        : '<span class="no-data">없음</span>';

                    return `
                        <tr>
                            <td class="comp-name">${escapeHtml(c.name)}</td>
                            <td><div class="chip-list">${uChips}</div></td>
                            <td><div class="chip-list">${gChips}</div></td>
                        </tr>
                    `;
                }).join('');

                const detailsContent = hasConfig ? `
                    <table class="comp-table">
                        <thead>
                            <tr>
                                <th style="width: 25%;">컴포넌트 명</th>
                                <th style="width: 45%;">와쳐 지정 사용자 (이메일)</th>
                                <th style="width: 30%;">와쳐 지정 그룹</th>
                            </tr>
                        </thead>
                        <tbody>
                            ${compRows}
                        </tbody>
                    </table>
                ` : `<div style="padding-top: 1rem;" class="no-data">이 프로젝트에는 등록된 Component Watcher 설정이 없습니다.</div>`;

                const isExpanded = allExpanded || (hasConfig && projects.length <= 10);
                const safeKey = escapeHtml(p.key);

                return `
                    <div class="project-card ${isExpanded ? 'expanded' : ''}" data-key="${safeKey}">
                        <div class="project-card-header" onclick="toggleProjectExpand(this)">
                            <div class="project-key-badge">
                                <span>${safeKey}</span>
                                ${statusTag}
                            </div>
                            <div class="project-summary-badges">
                                ${hasConfig ? `
                                    <span class="badge-count">사용자: <strong>${totalUserCount}명</strong></span>
                                    <span class="badge-count">그룹: <strong>${totalGroupCount}개</strong></span>
                                ` : ''}
                                <svg class="chevron" viewBox="0 0 24 24"><path d="M7.41 8.59L12 13.17l4.59-4.58L18 10l-6 6-6-6 1.41-1.41z"/></svg>
                            </div>
                        </div>
                        <div class="project-details">
                            ${detailsContent}
                        </div>
                    </div>
                `;
            }).join('');
        }

        function toggleProjectExpand(headerEl) {
            headerEl.parentElement.classList.toggle('expanded');
        }

        document.getElementById('searchInput').addEventListener('input', (e) => {
            currentSearch = e.target.value;
            filterAndRender();
        });

        document.getElementById('sortSelect').addEventListener('change', (e) => {
            currentSort = e.target.value;
            filterAndRender();
        });

        document.getElementById('filterButtons').addEventListener('click', (e) => {
            if (e.target.tagName === 'BUTTON') {
                document.querySelectorAll('#filterButtons .filter-btn').forEach(btn => btn.classList.remove('active'));
                e.target.classList.add('active');
                currentFilter = e.target.getAttribute('data-filter');
                filterAndRender();
            }
        });

        document.getElementById('toggleExpandBtn').addEventListener('click', () => {
            allExpanded = !allExpanded;
            document.querySelectorAll('.project-card').forEach(card => {
                card.classList.toggle('expanded', allExpanded);
            });
        });

        window.addEventListener('DOMContentLoaded', () => {
            initStats();
            filterAndRender();
        });
    </script>
</body>
</html>
'''


MIGRATION_REPORT_TEMPLATE = r'''<!DOCTYPE html>
<html lang="ko">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Jira Component Watcher 마이그레이션 비교 리포트</title>
    <style>
        :root {
            --bg-color: #f8fafc;
            --card-bg: #ffffff;
            --text-primary: #0f172a;
            --text-secondary: #475569;
            --border-color: #e2e8f0;
            --primary: #2563eb;
            --success: #16a34a;
            --info: #0284c7;
            --warning: #d97706;
            --danger: #dc2626;
        }
        body {
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            background-color: var(--bg-color);
            color: var(--text-primary);
            margin: 0;
            padding: 32px;
        }
        .container {
            max-width: 1400px;
            margin: 0 auto;
        }
        .header {
            margin-bottom: 28px;
        }
        .header h1 {
            font-size: 26px;
            font-weight: 700;
            margin: 0 0 8px 0;
        }
        .header p {
            color: var(--text-secondary);
            margin: 0;
            font-size: 14px;
        }
        .stats-grid {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
            gap: 16px;
            margin-bottom: 28px;
        }
        .stat-card {
            background: var(--card-bg);
            border: 1px solid var(--border-color);
            border-radius: 12px;
            padding: 20px;
            box-shadow: 0 1px 3px rgba(0,0,0,0.05);
        }
        .stat-card .label {
            font-size: 13px;
            color: var(--text-secondary);
            margin-bottom: 6px;
        }
        .stat-card .value {
            font-size: 28px;
            font-weight: 700;
        }
        .controls {
            display: flex;
            justify-content: space-between;
            align-items: center;
            margin-bottom: 20px;
            gap: 16px;
            flex-wrap: wrap;
        }
        .search-box {
            padding: 10px 14px;
            border: 1px solid var(--border-color);
            border-radius: 8px;
            width: 320px;
            font-size: 14px;
        }
        .table-card {
            background: var(--card-bg);
            border: 1px solid var(--border-color);
            border-radius: 12px;
            overflow: hidden;
            box-shadow: 0 1px 3px rgba(0,0,0,0.05);
        }
        table {
            width: 100%;
            border-collapse: collapse;
            font-size: 13px;
            text-align: left;
        }
        th {
            padding: 14px 16px;
            font-weight: 600;
            color: var(--text-secondary);
            border-bottom: 1px solid var(--border-color);
        }
        th.source-header {
            background: #eff6ff;
            color: #1e40af;
        }
        th.target-header {
            background: #f0fdf4;
            color: #166534;
        }
        td {
            padding: 14px 16px;
            border-bottom: 1px solid var(--border-color);
            vertical-align: middle;
        }
        td.source-col {
            background: #f8fafc;
        }
        td.target-col {
            background: #ffffff;
        }
        tr:last-child td {
            border-bottom: none;
        }
        .font-bold {
            font-weight: 600;
        }
        .text-muted {
            color: #94a3b8;
            font-style: italic;
        }
        .count-pill {
            display: inline-block;
            padding: 2px 8px;
            background: #e2e8f0;
            border-radius: 12px;
            font-size: 12px;
            font-weight: 600;
            margin-right: 6px;
        }
        .badge {
            display: inline-block;
            padding: 4px 10px;
            border-radius: 20px;
            font-size: 12px;
            font-weight: 600;
            color: #fff;
        }
        .badge-success { background-color: var(--success); }
        .badge-info { background-color: var(--info); }
        .badge-danger { background-color: var(--danger); }
        .badge-warning { background-color: var(--warning); }
        .badge-secondary { background-color: var(--text-secondary); }
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1>Component Watcher 마이그레이션 비교 리포트</h1>
            <p>
                생성 시각: __GENERATED_AT__ |
                소스 DC: __SOURCE_ENV__ (__DC_ENV_PREFIX__) ➔ 타겟 Cloud: __TARGET_ENV__ (__CLOUD_ENV_PREFIX__)
            </p>
        </div>

        <div class="stats-grid">
            <div class="stat-card">
                <div class="label">총 대상 프로젝트</div>
                <div class="value">__TOTAL_PROJECTS__</div>
            </div>
            <div class="stat-card">
                <div class="label">전체 컴포넌트 설정</div>
                <div class="value">__TOTAL_COMPONENTS__</div>
            </div>
            <div class="stat-card">
                <div class="label" style="color:var(--success)">MATCH (설정 일치)</div>
                <div class="value" style="color:var(--success)">__MATCH_COUNT__</div>
            </div>
            <div class="stat-card">
                <div class="label" style="color:var(--danger)">MISMATCH (불일치)</div>
                <div class="value" style="color:var(--danger)">__MISMATCH_COUNT__</div>
            </div>
            <div class="stat-card">
                <div class="label" style="color:var(--success)">마이그레이션 성공</div>
                <div class="value" style="color:var(--success)">__SUCCESS_COUNT__</div>
            </div>
            <div class="stat-card">
                <div class="label" style="color:var(--info)">기존 설정 존재</div>
                <div class="value" style="color:var(--info)">__EXISTING_COUNT__</div>
            </div>
            <div class="stat-card">
                <div class="label" style="color:var(--danger)">마이그레이션 실패</div>
                <div class="value" style="color:var(--danger)">__FAILED_COUNT__</div>
            </div>
            <div class="stat-card">
                <div class="label" style="color:var(--warning)">DRY-RUN</div>
                <div class="value" style="color:var(--warning)">__DRY_RUN_COUNT__</div>
            </div>
        </div>

        <div class="controls">
            <input type="text" id="searchInput" class="search-box"
                   placeholder="프로젝트 키 또는 컴포넌트 검색..." onkeyup="filterTable()">
        </div>

        <div class="table-card">
            <table id="reportTable">
                <thead>
                    <tr>
                        <th style="background:#f1f5f9;">프로젝트 키</th>
                        <th style="background:#f1f5f9;">컴포넌트 명</th>
                        <th class="source-header">Source (DC) 와쳐 사용자</th>
                        <th class="source-header">Source (DC) 와쳐 그룹</th>
                        <th class="target-header">Target (Cloud) 와쳐 사용자</th>
                        <th class="target-header">Target (Cloud) 와쳐 그룹</th>
                        <th style="background:#f1f5f9;">비교 검증 결과</th>
                    </tr>
                </thead>
                <tbody>
                    __TABLE_BODY__
                </tbody>
            </table>
        </div>
    </div>

    <script>
        function filterTable() {
            const filter = document.getElementById('searchInput').value.toLowerCase();
            const rows = document.querySelectorAll('.search-row');
            rows.forEach(row => {
                const text = row.innerText.toLowerCase();
                row.style.display = text.includes(filter) ? '' : 'none';
            });
        }
    </script>
</body>
</html>
'''


if __name__ == "__main__":
    raise SystemExit(main())
