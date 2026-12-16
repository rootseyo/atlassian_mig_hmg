"""도메인 상수, 데이터 모델 및 정규화/비교 유틸리티."""

from dataclasses import dataclass
from typing import Any, Callable, Optional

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
