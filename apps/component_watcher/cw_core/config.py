"""환경설정 로드, 환경 선택, 프로젝트 목록 로드 및 설정 검증."""

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv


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
