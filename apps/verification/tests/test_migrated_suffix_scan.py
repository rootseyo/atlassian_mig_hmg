"""migrated_suffix_scan.py 오프라인 테스트 (가짜 Jira Cloud 응답, 네트워크 없음)."""

import csv
import json
import sys
from pathlib import Path
from urllib.parse import urlparse

import pytest

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import migrated_suffix_scan as ms  # noqa: E402
from duplicate_entities import CloudClient  # noqa: E402


class Resp:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self.headers = {}
        self._body = body
        self.content = b"" if body is None else json.dumps(body).encode()
        self.text = self.content.decode()

    def json(self):
        return self._body


def paged(values, params):
    p = dict(params)
    start, size = int(p.get("startAt", 0)), int(p.get("maxResults", 50))
    return {"values": values[start:start + size], "startAt": start, "maxResults": size, "total": len(values),
            "isLast": start + size >= len(values)}


M = "(Migrated on 6 May 2026 08:42 UTC)"
STATUSES = [
    {"id": "1", "name": "Assigned", "description": "", "scope": {"type": "GLOBAL"}},
    {"id": "2", "name": "Assigned (migrated)", "description": M, "scope": {"type": "GLOBAL"}},
    {"id": "3", "name": "Under Review (migrated)", "description": M},
    {"id": "4", "name": "Done", "description": M},  # 설명 마커만
    {"id": "5", "name": "Team (migrated)", "description": "",
     "scope": {"type": "PROJECT", "project": {"id": "77"}}},
] + [{"id": str(100 + i), "name": f"S{i}", "description": ""} for i in range(250)]  # 페이지 넘김 확인용
NOTIF = [
    {"id": 10, "name": "Default Notification Scheme", "description": ""},
    {"id": 11, "name": "Default Notification Scheme (migrated)", "description": M},
    {"id": 12, "name": "Default Notification Scheme (migrated 10)", "description": M},
    {"id": 13, "name": "Default Notification Scheme (migrated 2)", "description": M},
]


class FakeSite:
    def __init__(self, fail=()):
        self.fail = set(fail)
        self.calls = []

    def get(self, url, params=None, timeout=None):
        path = urlparse(url).path.replace("/rest/api/3", "")
        params = list(params or [])
        self.calls.append(path)
        if path in self.fail:
            return Resp(403, {"errorMessages": ["admin only"]})
        if path == "/statuses/search":
            return Resp(body=paged(STATUSES, params))
        if path == "/workflow/search":
            return Resp(body=paged([{"id": {"name": "jira", "entityId": "w1"}, "description": "default"},
                                    {"id": {"name": "jira (migrated)", "entityId": "w2"}, "description": ""}],
                                   params))
        if path == "/notificationscheme":
            return Resp(body=paged(NOTIF, params))
        if path == "/issuetype":
            return Resp(body=[{"id": "1", "name": "Function (migrated)", "description": M}])
        if path == "/permissionscheme":
            return Resp(body={"permissionSchemes": [{"id": 1, "name": "기본 소프트웨어 계획"},
                                                    {"id": 2, "name": "기본 소프트웨어 계획 (migrated)"}]})
        if path == "/issuesecurityschemes":
            return Resp(body={"issueSecuritySchemes": [{"id": 5, "name": "Sec A"}, {"id": 6, "name": "Sec B"}]})
        if path == "/issuesecurityschemes/level":
            return Resp(body=paged([
                {"id": "a1", "name": "Internal", "issueSecuritySchemeId": "5"},
                {"id": "b1", "name": "Internal (migrated)", "issueSecuritySchemeId": "6"},  # 다른 스킴 → 동명 아님
                {"id": "a2", "name": "Internal (migrated)", "issueSecuritySchemeId": "5"},
            ], params))
        if path == "/priority/search":
            return Resp(404, {"errorMessages": ["nope"]})
        if path == "/priority":
            return Resp(body=[{"id": "1", "name": "High"}])
        if path == "/field/search":
            return Resp(body=paged([
                {"id": "customfield_10001", "name": "Due Date", "schema": {"custom": "com.atlassian:datepicker"}},
                {"id": "customfield_10002", "name": "Due Date (migrated)", "description": M,
                 "schema": {"custom": "com.atlassian:datepicker"}},
            ], params))
        if path == "/priorityscheme":
            return Resp(body=paged([
                {"id": "10", "name": "Default Priority Scheme", "description": ""},
                {"id": "11", "name": "Default Priority Scheme (migrated)", "description": M},
            ], params))
        return Resp(body=paged([], params))


def client(site):
    return CloudClient("https://x.atlassian.net", "e", "t", rate=1000, max_retries=0,
                       session_factory=lambda: site)


@pytest.mark.parametrize("name,expected", [
    ("Assigned (migrated)", ("Assigned", 1)),
    ("Default Notification Scheme (migrated 12)", ("Default Notification Scheme", 12)),
    ("CSA: Screen (1) (migrated)", ("CSA: Screen (1)", 1)),
    ("X (MIGRATED)  ", ("X", 1)),
    ("Assigned", None),
    ("(migrated) prefix only", None),
    ("", None),
])
def test_split_suffix(name, expected):
    assert ms.split_suffix(name) == expected


def test_scan_and_report(tmp_path):
    errors = ms.ErrorLog(tmp_path / "err.log")
    raw = ms.Scanner(client(FakeSite()), errors, set(ms.CATEGORY_KEYS)).run(workers=3)
    assert errors.count == 0
    report = ms.build_report(raw, site="https://x.atlassian.net", link_site="https://sb2.atlassian.net",
                             errors=0)
    c = report["categories"]

    st = c["status"]
    assert st["total"] == len(STATUSES)  # 여러 페이지 모두 읽음
    names = {r["name"]: r for r in st["suffix"]}
    assert names["Assigned (migrated)"]["base_exists"] is True
    assert names["Assigned (migrated)"]["base_ids"] == ["1"]
    assert names["Under Review (migrated)"]["base_exists"] is False
    assert [r["name"] for r in st["desc_only"]] == ["Done"]
    assert st["merge_candidates"] == 1
    assert names["Assigned (migrated)"]["link"] == "https://sb2.atlassian.net/secure/admin/ViewStatuses.jspa"
    assert "mcas_link" not in names["Assigned (migrated)"]

    ns = c["notificationscheme"]["suffix"]
    assert [r["migrated_no"] for r in ns] == [1, 2, 10]  # 번호 순서
    assert all(r["base_exists"] and r["desc_marker"] for r in ns)

    assert c["workflow"]["suffix"][0]["id"] == "w2" and c["workflow"]["suffix"][0]["base_exists"]
    assert c["issuetype"]["merge_candidates"] == 0
    assert c["permissionscheme"]["merge_candidates"] == 1
    assert c["priority"]["total"] == 1  # /priority/search 404 → /priority 대체

    lv = {r["id"]: r for r in c["securitylevel"]["suffix"]}
    assert lv["a2"]["base_exists"] is True and lv["b1"]["base_exists"] is False  # 같은 스킴 안에서만 비교

    assert c["customfield"]["merge_candidates"] == 1
    assert c["priorityscheme"]["merge_candidates"] == 1

    t = report["totals"]
    assert t["suffix"] == sum(len(x["suffix"]) for x in c.values())
    assert t["merge_candidates"] == 1 + 3 + 1 + 1 + 1 + 1 + 1  # status, notif, workflow, permission, level, cf, priorityscheme


def test_failed_category_is_marked(tmp_path):
    errors = ms.ErrorLog(tmp_path / "err.log")
    raw = ms.Scanner(client(FakeSite(fail={"/permissionscheme"})), errors, {"permissionscheme", "status"}).run(2)
    assert raw["permissionscheme"] is None and errors.count == 1
    report = ms.build_report(raw, site="https://x.atlassian.net", link_site="https://x.atlassian.net",
                             errors=1)
    rows = ms.summary_rows(report)
    assert ["권한 스킴 (Permission Scheme)", "조회 실패", "-", "-", "-"] in rows
    assert rows[-1][2] == f"{len(STATUSES):,}"  # 합계는 성공한 유형만


def test_outputs(tmp_path, monkeypatch):
    monkeypatch.setattr(ms, "CloudClient", lambda *a, **k: client(FakeSite()))
    monkeypatch.setattr(ms, "credentials", lambda target: ("https://x.atlassian.net", "e", "t"))
    rc = ms.main(["--output-dir", str(tmp_path), "--label", "t", "--link-url", "sb2.atlassian.net"])
    assert rc == 0
    rows = list(csv.DictReader(open(tmp_path / "t_migrated_suffix.csv", encoding="utf-8-sig")))
    assert any(r["name"] == "Assigned (migrated)" and r["base_exists"] == "Y" for r in rows)
    assert rows[0]["link"].startswith("https://sb2.atlassian.net/")
    desc = list(csv.DictReader(open(tmp_path / "t_migrated_desc_marker.csv", encoding="utf-8-sig")))
    assert [r["name"] for r in desc] == ["Done"]
    md = (tmp_path / "t_migrated_suffix.md").read_text(encoding="utf-8")
    assert "| 합계 |" in md and "## 알림 스킴 (Notification Scheme) 3" in md
    conf = (tmp_path / "t_migrated_suffix.confluence.html").read_text(encoding="utf-8")
    assert 'ac:name="status"' in conf and "mcas.ms" not in conf
    data = json.loads((tmp_path / "t_migrated_suffix.json").read_text(encoding="utf-8"))
    assert data["link_site"] == "https://sb2.atlassian.net"


def test_only_customfield_and_priorityscheme(tmp_path, monkeypatch):
    monkeypatch.setattr(ms, "CloudClient", lambda *a, **k: client(FakeSite()))
    monkeypatch.setattr(ms, "credentials", lambda target: ("https://x.atlassian.net", "e", "t"))
    rc = ms.main(["--target", "OPS", "--only", "customfield,priorityscheme",
                  "--output-dir", str(tmp_path), "--label", "only"])
    assert rc == 0
    data = json.loads((tmp_path / "only_migrated_suffix.json").read_text(encoding="utf-8"))
    assert set(data["categories"].keys()) == {"customfield", "priorityscheme"}
    assert len(data["categories"]["customfield"]["suffix"]) == 1
    assert len(data["categories"]["priorityscheme"]["suffix"]) == 1
