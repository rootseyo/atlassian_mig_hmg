"""스캔, 마이그레이션, 비교 검증, Cloud API 테스트 핵심 서비스."""

import logging
from datetime import datetime
from typing import Any, Optional

import requests

from .clients import JiraAuthenticationError, JiraCloudClient, JiraDCClient
from .config import AppConfig
from .logging_utils import log_http_error
from .models import (
    UserIssueLog,
    compare_component_configs,
    format_count_info,
    normalize_cloud_config,
    normalize_dc_config,
    normalize_events,
    normalize_groups,
)
from .reporting import print_migration_summary, print_scan_summary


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

    def run_verification(
        self, projects: list[str]
    ) -> tuple[list[dict[str, str]], dict[str, int]]:
        """DC와 Cloud의 Component Watcher 설정을 비교하여 CSV 행과 요약을 반환한다."""
        csv_rows: list[dict[str, str]] = []
        summary_stats = {
            "total_projects": len(projects),
            "total_components": 0,
            "match": 0,
            "mismatch": 0,
            "missing_in_cloud": 0,
            "missing_in_dc": 0,
            "dc_error": 0,
        }

        for idx, project_key in enumerate(projects, 1):
            print(f"\n[{idx}/{len(projects)}] Processing project: {project_key} ...")

            try:
                dc_raw = self.dc_client.fetch_project_configurations(project_key)
            except (JiraAuthenticationError, requests.RequestException, ValueError) as e:
                print(f"  [Error] Failed to fetch Jira DC configuration: {e}")
                self.logger.error("DC 설정 조회 실패 (%s): %s", project_key, e)
                csv_rows.append(
                    {
                        "Project Key": project_key,
                        "Component Name": "N/A",
                        "Status": "DC_FETCH_ERROR",
                        "DC Watchers (Emails)": "",
                        "Cloud Watchers (Emails)": "",
                        "Watchers Match": "False",
                        "DC Groups": "",
                        "Cloud Groups": "",
                        "Groups Match": "False",
                        "DC Events": "",
                        "Cloud Events": "",
                        "Events Match": "False",
                        "Details": f"Jira DC retrieval failed: {e}",
                    }
                )
                summary_stats["dc_error"] += 1
                continue

            cloud_raw, fetch_method = self.cloud_client.fetch_project_configurations(
                project_key, include_entity_properties=True, timeout=10
            )

            dc_configs: dict[str, dict[str, Any]] = {}
            for item in dc_raw:
                norm = normalize_dc_config(item, self.dc_client.get_user_email)
                if norm["componentName"]:
                    dc_configs[norm["componentName"]] = norm

            cloud_configs: dict[str, dict[str, Any]] = {}
            if cloud_raw:
                print(f"  [Success] Retrieved Cloud configuration using: {fetch_method}")
                for item in cloud_raw:
                    norm = normalize_cloud_config(item)
                    if norm["componentName"]:
                        cloud_configs[norm["componentName"]] = norm
            else:
                print(
                    "  [Warning] No configuration found in Jira Cloud (or Cloud fetch failed)."
                )

            all_components = sorted(set(dc_configs.keys()) | set(cloud_configs.keys()))
            summary_stats["total_components"] += len(all_components)

            proj_matches = 0
            proj_mismatches = 0
            proj_missing_cloud = 0
            proj_missing_dc = 0

            for comp_name in all_components:
                dc_c = dc_configs.get(comp_name)
                cloud_c = cloud_configs.get(comp_name)

                row = {
                    "Project Key": project_key,
                    "Component Name": comp_name,
                    "Status": "",
                    "DC Watchers (Emails)": "",
                    "Cloud Watchers (Emails)": "",
                    "Watchers Match": "False",
                    "DC Groups": "",
                    "Cloud Groups": "",
                    "Groups Match": "False",
                    "DC Events": "",
                    "Cloud Events": "",
                    "Events Match": "False",
                    "Details": "",
                }

                if dc_c and not cloud_c:
                    row["Status"] = "MISSING_IN_CLOUD"
                    row["DC Watchers (Emails)"] = ", ".join(dc_c["users"])
                    row["DC Groups"] = ", ".join(dc_c["groups"])
                    row["DC Events"] = ", ".join(dc_c["events"])
                    row["Details"] = (
                        "Component is configured in JIRA DC but missing in Jira Cloud"
                    )
                    proj_missing_cloud += 1
                    summary_stats["missing_in_cloud"] += 1
                elif cloud_c and not dc_c:
                    row["Status"] = "MISSING_IN_DC"
                    row["Cloud Watchers (Emails)"] = ", ".join(cloud_c["users"])
                    row["Cloud Groups"] = ", ".join(cloud_c["groups"])
                    row["Cloud Events"] = ", ".join(cloud_c["events"])
                    row["Details"] = (
                        "Component is configured in Jira Cloud but missing in JIRA DC"
                    )
                    proj_missing_dc += 1
                    summary_stats["missing_in_dc"] += 1
                else:
                    assert dc_c is not None and cloud_c is not None
                    row["DC Watchers (Emails)"] = ", ".join(dc_c["users"])
                    row["Cloud Watchers (Emails)"] = ", ".join(cloud_c["users"])
                    row["DC Groups"] = ", ".join(dc_c["groups"])
                    row["Cloud Groups"] = ", ".join(cloud_c["groups"])
                    row["DC Events"] = ", ".join(dc_c["events"])
                    row["Cloud Events"] = ", ".join(cloud_c["events"])

                    watchers_match, groups_match, events_match = compare_component_configs(
                        dc_c["users"],
                        dc_c["groups"],
                        dc_c["events"],
                        cloud_c["users"],
                        cloud_c["groups"],
                        cloud_c["events"],
                    )
                    row["Watchers Match"] = str(watchers_match)
                    row["Groups Match"] = str(groups_match)
                    row["Events Match"] = str(events_match)

                    if watchers_match and groups_match and events_match:
                        row["Status"] = "MATCH"
                        row["Details"] = "Configuration verified and matched perfectly"
                        proj_matches += 1
                        summary_stats["match"] += 1
                    else:
                        row["Status"] = "MISMATCH"
                        mismatches = []
                        if not watchers_match:
                            mismatches.append(
                                f"Watchers mismatch (DC count: {len(dc_c['users'])}, "
                                f"Cloud count: {len(cloud_c['users'])})"
                            )
                        if not groups_match:
                            mismatches.append(
                                f"Groups mismatch (DC: {dc_c['groups']} vs Cloud: {cloud_c['groups']})"
                            )
                        if not events_match:
                            mismatches.append(
                                f"Events mismatch (DC: {dc_c['events']} vs Cloud: {cloud_c['events']})"
                            )
                        row["Details"] = " | ".join(mismatches)
                        proj_mismatches += 1
                        summary_stats["mismatch"] += 1

                csv_rows.append(row)

            print(
                f"  > Summary: Components: {len(all_components)} | MATCH: {proj_matches} | "
                f"MISMATCH: {proj_mismatches} | MISSING_CLOUD: {proj_missing_cloud} | "
                f"MISSING_DC: {proj_missing_dc}"
            )

        return csv_rows, summary_stats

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
