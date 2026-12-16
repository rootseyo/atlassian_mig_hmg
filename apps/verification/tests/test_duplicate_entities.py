"""duplicate_entities.py 오프라인 테스트 (가짜 Jira Cloud 응답 사용, 네트워크 없음)."""

import csv
import io
import json
import sys
import zipfile
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

import pytest

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import duplicate_entities as de  # noqa: E402


class Resp:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self.headers = headers or {}
        self._body = body
        self.content = b"" if body is None else json.dumps(body).encode()
        self.text = self.content.decode()

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


def paged(values, params, size_key="maxResults"):
    p = dict(params)
    start, size = int(p.get("startAt", 0)), int(p.get(size_key, 50))
    page = values[start:start + size]
    return {"values": page, "startAt": start, "maxResults": size, "total": len(values),
            "isLast": start + size >= len(values)}


class FakeCloud:
    """Wave 대상 프로젝트 A(10), B(20)와 대상이 아닌 Z(99)가 있는 가짜 사이트."""

    def __init__(self):
        self.calls = []
        self.fail_once_429 = {"/rest/api/3/project/A/permissionscheme"}

    def get(self, url, params=None, timeout=None):
        path = urlparse(url).path
        params = list(params or [])
        self.calls.append((path, params))
        multi = lambda k: [str(v) for kk, v in params if kk == k]  # noqa: E731
        if path in self.fail_once_429:
            self.fail_once_429.discard(path)
            return Resp(429, {"errorMessages": ["rate"]}, {"Retry-After": "0"})

        if path == "/rest/api/3/project/search":
            allp = [{"id": "10", "key": "A"}, {"id": "20", "key": "B"}, {"id": "99", "key": "Z"}]
            return Resp(body=paged([p for p in allp if p["key"] in multi("keys")], params))
        if path == "/rest/api/3/issuetype/project":
            pid = multi("projectId")[0]
            return Resp(body=[{"id": "1", "name": "Bug"}, {"id": "500", "name": "Bug (migrated)"}] if pid == "10"
                        else [{"id": "500", "name": "Bug (migrated)"}, {"id": "501", "name": "Task (Migrated 2)"}])
        if path.endswith("/statuses"):
            return Resp(body=[{"id": "x", "statuses": [{"id": "3", "name": "Open"}, {"id": "700", "name": "Done (migrated)"}]}])
        if path.endswith("/permissionscheme"):
            return Resp(body={"id": 900, "name": "PS (migrated)"})
        if path.endswith("/issuesecuritylevelscheme"):
            return Resp(404, {"errorMessages": ["none"]})
        if path.endswith("/notificationscheme"):
            return Resp(body={"id": 800, "name": "Default Notification Scheme"})
        if path == "/rest/api/3/workflowscheme/project":
            return Resp(body={"values": [{"projectIds": ["10", "20"], "workflowScheme": {
                "id": 300, "name": "WS (migrated)", "defaultWorkflow": "jira",
                "issueTypeMappings": {"500": "WF Bug (migrated)", "501": "WF Task"}}}]})
        if path == "/rest/api/3/workflow/search":
            return Resp(body=paged([{"id": {"name": n, "entityId": f"uuid-{n[:5]}"}} for n in multi("workflowName")], params))
        if path == "/rest/api/3/issuetypescreenscheme/project":
            return Resp(body=paged([{"issueTypeScreenScheme": {"id": "40", "name": "ITSS (migrated)"}, "projectIds": ["10"]},
                                    {"issueTypeScreenScheme": {"id": "41", "name": "ITSS plain"}, "projectIds": ["20"]}], params))
        if path == "/rest/api/3/issuetypescreenscheme/mapping":
            rows = [{"issueTypeScreenSchemeId": "40", "issueTypeId": "default", "screenSchemeId": "50"},
                    {"issueTypeScreenSchemeId": "41", "issueTypeId": "default", "screenSchemeId": "51"}]
            return Resp(body=paged([r for r in rows if r["issueTypeScreenSchemeId"] in multi("issueTypeScreenSchemeId")], params))
        if path == "/rest/api/3/screenscheme":
            rows = [{"id": 50, "name": "SS (migrated)", "screens": {"default": 60, "create": 61}},
                    {"id": 51, "name": "SS plain", "screens": {"default": 62}}]
            return Resp(body=paged([r for r in rows if str(r["id"]) in multi("id")], params))
        if path == "/rest/api/3/screens":
            rows = [{"id": 60, "name": "Screen (migrated)"}, {"id": 61, "name": "Create"}, {"id": 62, "name": "S62 (migrated)"}]
            return Resp(body=paged([r for r in rows if str(r["id"]) in multi("id")], params, ))
        if path.endswith("/tabs"):
            return Resp(body=[{"id": 1, "name": "Field Tab"}])
        if path.endswith("/fields") and "/screens/" in path:
            sid = path.split("/")[5]
            return Resp(body=[{"id": "summary", "name": "Summary"},
                              {"id": "customfield_100", "name": f"Sev (migrated)"} if sid == "60" else
                              {"id": "customfield_101", "name": "Plain"}])
        if path == "/rest/api/3/field/search":
            fields = [{"id": f"customfield_{i}", "name": f"F{i} (migrated)"} for i in range(200, 260)]
            fields.append({"id": "customfield_999", "name": "description mentions (migrated) but name ok"})
            return Resp(body=paged(fields, params))
        if path.startswith("/rest/api/3/field/") and path.endswith("/context/projectmapping"):
            fid = path.split("/")[5]
            if fid == "customfield_200":
                return Resp(body=paged([{"contextId": "1", "projectId": "20"}, {"contextId": "1", "projectId": "99"}], params))
            if fid == "customfield_201":
                return Resp(body=paged([{"contextId": "2", "isGlobalContext": True}], params))
            return Resp(body=paged([{"contextId": "3", "projectId": "99"}], params))
        if path == "/rest/api/3/priorityscheme":
            return Resp(body=paged([{"id": 1, "name": "Default"}, {"id": 2, "name": "P (migrated)"},
                                    {"id": 3, "name": "P2 (migrated)"}], params))
        if path == "/rest/api/3/priorityscheme/2/projects":
            return Resp(body=paged([{"id": "20", "key": "B"}], params))
        if path == "/rest/api/3/priorityscheme/3/projects":
            return Resp(body=paged([{"id": "99", "key": "Z"}], params))
        return Resp(404, {"errorMessages": [f"unexpected {path}"]})


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(de.time, "sleep", lambda s: None)


def make_client(fake):
    return de.CloudClient("https://x.atlassian.net", "e", "t", rate=0, session_factory=lambda: fake)


def run_extract(tmp_path, only=None):
    fake = FakeCloud()
    client = make_client(fake)
    errors = de.ErrorLog(tmp_path / "err.log")
    projects = de.resolve_projects(client, ["A", "B", "MISSING"], errors)
    result = de.Extractor(client, projects, 4, errors, set(only or de.CATEGORY_KEYS)).run()
    return fake, client, errors, projects, result


def names(result, cat):
    return {e.name: e for e in result.data[cat].values()}


def test_migrated_regex():
    assert de.is_migrated("Bug (migrated)")
    assert de.is_migrated("Bug (MIGRATED 2)")
    assert not de.is_migrated("migrated")
    assert not de.is_migrated(None)


def test_retry_after_and_backoff():
    assert de.parse_retry_after("3") == 3.0
    assert de.parse_retry_after(None) is None
    assert de.parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT") == 0.0
    assert 2.0 <= de.backoff_delay(1, None) <= 3.0
    assert 5.0 <= de.backoff_delay(0, 5.0) <= 5.5


def test_paginate_reads_all_pages_and_stops_on_repeated_page():
    fake = FakeCloud()
    client = make_client(fake)
    got = list(client.paginate("/rest/api/3/field/search", [("type", "custom")], page_size=25))
    assert len(got) == 61
    assert sum(1 for p, _ in fake.calls if p == "/rest/api/3/field/search") == 3

    class Same:
        n = 0

        def get(self, url, params=None, timeout=None):
            Same.n += 1
            return Resp(body={"values": [{"id": 1}] * 50})
    c2 = de.CloudClient("https://x", "e", "t", rate=0, session_factory=Same)
    assert len(list(c2.paginate("/p"))) == 50 and Same.n == 2


def test_retries_429_then_succeeds_and_server_error_gives_up():
    fake = FakeCloud()
    client = make_client(fake)
    assert client.get("/rest/api/3/project/A/permissionscheme")["id"] == 900
    assert client.retry_count == 1

    class Always500:
        def get(self, url, params=None, timeout=None):
            return Resp(503, {"errorMessages": ["down"]})
    c2 = de.CloudClient("https://x", "e", "t", rate=0, max_retries=2, session_factory=Always500)
    with pytest.raises(de.ApiError) as ei:
        c2.get("/p")
    assert ei.value.status == 503 and c2.retry_count == 2


def test_extract_all_categories(tmp_path):
    fake, client, errors, projects, r = run_extract(tmp_path)
    assert [p.key for p in projects] == ["A", "B"]
    assert errors.count == 1  # MISSING 프로젝트

    it = names(r, "issuetype")
    assert set(it) == {"Bug (migrated)", "Task (Migrated 2)"}
    assert it["Bug (migrated)"].projects == {"A", "B"}          # ID 기준 중복 제거 + 프로젝트 합침
    assert set(names(r, "status")) == {"Done (migrated)"}
    assert set(names(r, "permissionscheme")) == {"PS (migrated)"}
    assert r.data["issuesecurity"] == {}                          # 404 = 스킴 없음, 오류 아님
    assert r.data["notificationscheme"] == {}
    assert set(names(r, "workflowscheme")) == {"WS (migrated)"}
    wf = names(r, "workflow")
    assert set(wf) == {"WF Bug (migrated)"} and wf["WF Bug (migrated)"].id == "uuid-WF Bu"
    assert set(names(r, "issuetypescreenscheme")) == {"ITSS (migrated)"}
    ss = names(r, "screenscheme")
    assert set(ss) == {"SS (migrated)"} and ss["SS (migrated)"].projects == {"A"}
    sc = names(r, "screen")
    assert set(sc) == {"Screen (migrated)", "S62 (migrated)"}
    assert sc["S62 (migrated)"].projects == {"B"}                 # 이름 없는 ITSS 경유도 추적
    cf = names(r, "customfield")
    assert set(cf) == {"Sev (migrated)", "F200 (migrated)", "F201 (migrated)"}
    assert cf["Sev (migrated)"].sources == {"screen"} and cf["Sev (migrated)"].projects == {"A"}
    assert cf["F200 (migrated)"].projects == {"B"}                # 대상 아닌 Z 제외
    assert cf["F201 (migrated)"].sources == {"global_context"}
    ps = names(r, "priorityscheme")
    assert set(ps) == {"P (migrated)"}                            # Z에만 연결된 P2 제외


def test_workflowscheme_uses_single_get_not_paging(tmp_path):
    fake, *_ = run_extract(tmp_path, only=["workflowscheme"])
    calls = [p for p, params in fake.calls if p == "/rest/api/3/workflowscheme/project"]
    assert len(calls) == 1
    params = next(params for p, params in fake.calls if p == "/rest/api/3/workflowscheme/project")
    assert ("projectId", "10") in params and ("projectId", "20") in params
    assert not any(k == "startAt" for k, _ in params)


def _zip(tmp_path, files):
    z = tmp_path / "jira_mapping.zip"
    with zipfile.ZipFile(z, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return z


def test_load_mapping_formats(tmp_path):
    z = _zip(tmp_path, {
        "all.csv": "entityType,serverId,cloudId\njira/classic:customField,10000,customfield_200\n"
                   "jira/classic:issueType,1,500\n",
        "status.csv": "Server ID,Cloud ID\n5,700\n",
        "x.json": json.dumps({"mappings": [{"namespace": "jira:workflowScheme", "sourceId": "1", "destinationId": "300"}]}),
    })
    m = de.load_mapping(z)
    assert {"200", "customfield_200"} <= m["customfield"]
    assert "500" in m["issuetype"] and "700" in m["status"] and "300" in m["workflowscheme"]


def test_mapping_flags_and_outputs(tmp_path):
    *_, projects, r = run_extract(tmp_path)
    z = _zip(tmp_path, {"m.csv": "entityType,serverId,cloudId\njira/classic:customField,1,customfield_200\n"
                                 "jira/classic:issueType,1,500\n"})
    covered = de.apply_mapping(r, de.load_mapping(z))
    assert names(r, "customfield")["F200 (migrated)"].in_wave2_mapping is True
    assert names(r, "customfield")["F201 (migrated)"].in_wave2_mapping is False
    assert names(r, "status")["Done (migrated)"].in_wave2_mapping is None   # 매핑에 유형 없음
    rep = de.build_report(r, site="s", label="wave2", project_count=2, mapping_file=str(z),
                          covered=covered, sample=1, errors=0)
    assert list(rep["categories"]) == de.CATEGORY_KEYS
    assert rep["categories"]["issuetype"]["in_wave2_mapping_count"] == 1
    assert rep["categories"]["issuetype"]["items"][0]["wave2_project_keys"] == ["A"]  # 샘플 1개
    md = de.markdown_table(rep)
    assert "| Issue Type | 전체(Wave2 프로젝트 연결) 2 / Wave2 신규 매핑분 1 |" in md
    assert "Task (Migrated 2) [매핑X]" in md
    assert "| Status | 1 (매핑 파일에 해당 유형 없음) |" in md
    out = tmp_path / "o.csv"
    de.write_csv(rep, out)
    rows = list(csv.DictReader(io.StringIO(out.read_text(encoding="utf-8-sig"))))
    assert rows[0].keys() >= {"category", "entity_id", "entity_name", "in_wave2_mapping",
                              "wave2_project_count", "sample_projects"}


def test_read_project_keys(tmp_path):
    f = tmp_path / "Summary.csv"
    f.write_text("Type,Project,Number in migration\nBoards,,1\nIssues,B,2\nIssues,A,3\nX,B,1\nY,-,0\n", encoding="utf-8-sig")
    assert de.read_project_keys(f) == ["A", "B"]


def test_main_end_to_end_writes_outputs(tmp_path, monkeypatch):
    summary = tmp_path / "Summary_Post-migration report_Jira_x.csv"
    summary.write_text("Type,Project\nIssues,A\nIssues,B\n", encoding="utf-8")
    fake = FakeCloud()
    orig = de.CloudClient.__init__

    def init(self, *a, **kw):
        kw["session_factory"] = lambda: fake
        orig(self, *a, **kw)
    monkeypatch.setattr(de.CloudClient, "__init__", init)
    monkeypatch.setattr(de.env, "jira_cloud", lambda t: {"url": "https://x.atlassian.net", "email": "e", "token": "t"})
    code = de.main(["--summary-csv", str(summary), "--output-dir", str(tmp_path / "out"), "--rate", "0"])
    assert code == 0
    data = json.loads((tmp_path / "out" / "wave2_duplicate_entities.json").read_text(encoding="utf-8"))
    assert data["project_count"] == 2 and data["categories"]["screen"]["count"] == 2
    assert (tmp_path / "out" / "wave2_duplicate_entities.csv").is_file()
    assert (tmp_path / "out" / "wave2_duplicate_entities.md").read_text(encoding="utf-8").startswith("| 항목 | 건수 | 상세 목록 |")


def test_wizard_prompts(tmp_path, monkeypatch):
    summary = tmp_path / "s.csv"
    summary.write_text("Project\nA\n", encoding="utf-8")
    monkeypatch.setattr(de, "find_latest", lambda pats: None)
    args = de.build_parser().parse_args([])
    with patch("builtins.input", side_effect=["2", str(summary), "-", "", "8"]):
        args = de.wizard(args)
    assert args.target == "OPS" and args.summary_csv == summary and args.mapping is None
    assert args.label == "wave2" and args.workers == 8
