"""toggle_rules.py 오프라인 테스트 (가짜 Jira DC, 네트워크 없음)."""

import copy
import json
import sys
from pathlib import Path
from urllib.parse import urlparse

import pytest

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import toggle_rules as tr  # noqa: E402

BASE = "https://jira.example"
RULES = [
    {"id": 1, "name": "A only", "state": "ENABLED", "projects": [{"projectId": "100"}]},
    {"id": 2, "name": "A+B", "state": "ENABLED", "projects": [{"projectId": "100"}, {"projectId": "200"}]},
    {"id": 3, "name": "A+Z mixed", "state": "ENABLED", "projects": [{"projectId": "100"}, {"projectId": "900"}]},
    {"id": 4, "name": "global", "state": "ENABLED", "projects": []},
    {"id": 5, "name": "Z only", "state": "ENABLED", "projects": [{"projectId": "900"}]},
    {"id": 6, "name": "A disabled", "state": "DISABLED", "projects": [{"projectId": "100"}]},
    {"id": 7, "name": "B scope ari", "state": "ENABLED", "ruleScope": {"resources": ["ari:jira:project/200"]}},
    {"id": 8, "name": "site ari", "state": "ENABLED", "ruleScope": {"resources": ["ari:jira::site/x"]}},
]


class R:
    def __init__(self, status=200, body=None):
        self.status_code, self._b, self.headers = status, body, {}
        self.ok = 200 <= status < 300
        self.text = json.dumps(body) if body is not None else ""

    def json(self):
        return self._b


class FakeDC:
    def __init__(self, state_api=True):
        self.rules = {r["id"]: copy.deepcopy(r) for r in RULES}
        self.state_api = state_api
        self.writes = []

    def request(self, method, url, json=None, timeout=None):
        path = urlparse(url).path
        if path == "/rest/api/2/project":
            return R(body=[{"id": "100", "key": "A"}, {"id": "200", "key": "B"}, {"id": "900", "key": "Z"}])
        if path == f"{tr.RULE_API}" or path == "/rest/cb-automation/latest/project/GLOBAL/rule":
            return R(body=list(copy.deepcopy(self.rules).values()))
        rid = int(path.split("/rule/")[1].split("/")[0])
        if path.endswith("/state"):
            if not self.state_api:
                return R(404, {"message": "nope"})
            self.rules[rid]["state"] = json["value"]
            self.writes.append(("state", rid, json["value"]))
            return R(200, {})
        if method == "GET":
            return R(body=copy.deepcopy(self.rules[rid]))
        self.rules[rid] = json
        self.writes.append(("full", rid, json["state"]))
        return R(200, {})

    def get(self, url, timeout=None, **kw):
        return self.request("GET", url, timeout=timeout)


@pytest.fixture
def fake(monkeypatch, tmp_path):
    site = FakeDC()
    monkeypatch.setattr(tr, "build_session", lambda target, auth="auto": (site, BASE))
    monkeypatch.setattr(tr, "SNAPSHOT_DIR", tmp_path / "snap")
    monkeypatch.setattr(tr.time, "sleep", lambda s: None)
    pf = tmp_path / "projects.txt"
    pf.write_text("# 대상\nA\nB\nNOPE\n", encoding="utf-8")
    return site, pf, tmp_path


def test_classify():
    c = tr.classify(copy.deepcopy(RULES), {"100": "A", "200": "B"}, include_mixed=False)
    assert [r["id"] for r in c["target"]] == [1, 2, 7]
    assert [r["id"] for r in c["mixed"]] == [3]
    assert [r["id"] for r in c["global"]] == [4, 8]
    assert [r["id"] for r in c["other"]] == [5]
    assert [r["id"] for r in c["already_disabled"]] == [6]
    c2 = tr.classify(copy.deepcopy(RULES), {"100": "A", "200": "B"}, include_mixed=True)
    assert [r["id"] for r in c2["target"]] == [1, 2, 3, 7]


def test_preview_changes_nothing(fake):
    site, pf, tmp = fake
    assert tr.main(["off", "--projects-file", str(pf)]) == 0
    assert site.writes == []
    assert list((tmp / "snap").glob("*_preview.csv"))
    assert not list((tmp / "snap").glob("automation_off_*[0-9].json"))


@pytest.mark.parametrize("state_api,method", [(True, "state"), (False, "full")])
def test_off_then_restore(fake, state_api, method):
    site, pf, tmp = fake
    site.state_api = state_api
    snap = tmp / "snap" / "s.json"
    assert tr.main(["off", "--projects-file", str(pf), "--apply", "--snapshot", str(snap)]) == 0
    assert {i: r["state"] for i, r in site.rules.items()} == {
        1: "DISABLED", 2: "DISABLED", 3: "ENABLED", 4: "ENABLED", 5: "ENABLED", 6: "DISABLED", 7: "DISABLED",
        8: "ENABLED"}
    data = json.loads(snap.read_text(encoding="utf-8"))
    assert data["method"] == method
    assert [e["id"] for e in data["entries"]] == [1, 2, 7]
    assert all(e["off_result"] == "DISABLED" and e["rule"]["state"] == "ENABLED" for e in data["entries"])
    assert snap.with_suffix(".csv").is_file()

    # 누군가 1번을 이미 다시 켜 둠 → 건너뜀. 6번(원래 꺼져 있던 룰)은 계속 꺼져 있어야 함
    site.rules[1]["state"] = "ENABLED"
    site.writes.clear()
    assert tr.main(["restore", "--snapshot", str(snap), "--apply"]) == 0
    assert [w[1] for w in site.writes if w[2] == "ENABLED"] == [2, 7]
    assert site.rules[6]["state"] == "DISABLED"
    data = json.loads(snap.read_text(encoding="utf-8"))
    assert {e["id"]: e.get("restore_result") for e in data["entries"]} == {1: None, 2: "ENABLED", 7: "ENABLED"}

    site.writes.clear()  # 두 번 실행해도 아무것도 안 바꿈
    assert tr.main(["restore", "--snapshot", str(snap), "--apply"]) == 0
    assert site.writes == []


def test_limit_and_site_guard(fake, monkeypatch):
    site, pf, tmp = fake
    snap = tmp / "snap" / "one.json"
    assert tr.main(["off", "--projects-file", str(pf), "--apply", "--limit", "1", "--snapshot", str(snap)]) == 0
    assert [w[1] for w in site.writes] == [1]
    monkeypatch.setattr(tr, "build_session", lambda target, auth="auto": (site, "https://other.example"))
    with pytest.raises(SystemExit):
        tr.main(["restore", "--snapshot", str(snap), "--apply"])


def test_rule_links_in_console_and_csv(fake, capsys):
    import csv
    site, pf, tmp = fake
    url = lambda i: f"{BASE}/secure/AutomationGlobalAdminAction!default.jspa#/rule/{i}"  # noqa: E731
    # 드라이런 1건
    assert tr.main(["off", "--projects-file", str(pf), "--limit", "1"]) == 0
    out = capsys.readouterr().out
    assert url(1) in out and url(2) not in out
    prev = next((tmp / "snap").glob("*_preview.csv"))
    rows = list(csv.DictReader(prev.open(encoding="utf-8-sig")))
    assert [(r["rule_id"], r["url"]) for r in rows] == [("1", url(1))]
    # 실제 여러 건
    snap = tmp / "snap" / "s.json"
    assert tr.main(["off", "--projects-file", str(pf), "--apply", "--snapshot", str(snap)]) == 0
    out = capsys.readouterr().out
    assert all(url(i) in out for i in (1, 2, 7))
    rows = list(csv.DictReader(snap.with_suffix(".csv").open(encoding="utf-8-sig")))
    assert {r["rule_id"]: r["url"] for r in rows} == {str(i): url(i) for i in (1, 2, 7)}
    # 원복: 예전 스냅샷(주소 없음)도 주소 표시
    data = json.loads(snap.read_text(encoding="utf-8"))
    for e in data["entries"]:
        e.pop("url", None)
    snap.write_text(json.dumps(data), encoding="utf-8")
    assert tr.main(["restore", "--snapshot", str(snap), "--apply"]) == 0
    out = capsys.readouterr().out
    assert all(url(i) in out for i in (1, 2, 7))
    rows = list(csv.DictReader(snap.with_suffix(".csv").open(encoding="utf-8-sig")))
    assert all(r["url"] == url(int(r["rule_id"])) for r in rows)
