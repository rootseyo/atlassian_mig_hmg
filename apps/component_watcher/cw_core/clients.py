"""Jira Data Center 및 Jira Cloud HTTP 클라이언트."""

import logging
from typing import Any, Optional

import requests
from requests.adapters import HTTPAdapter
from requests.auth import HTTPBasicAuth
from urllib3.util.retry import Retry

from .config import AppConfig
from .logging_utils import log_http_error
from .models import normalize_cloud_users, normalize_events, normalize_groups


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
