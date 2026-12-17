"""fill_entity_page 오프라인 테스트 (가짜 페이지·스캔, 네트워크 없음)."""

import io
import json
import sys
import zipfile
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import fill_entity_page as f  # noqa: E402

PAGE = """<p>intro</p><table><tbody><tr><th><p>항목</p></th><th><p>건수</p></th><th><p>상세</p></th><th><p>방식</p></th></tr>
<tr><td><h4>Status</h4></td><td><p /></td><td><p /></td><td><p>상태 이름 중복 허용 안됨</p></td></tr>
<tr><td><h4>Custom Field</h4></td><td><p /></td><td><p /></td><td><p>접미사 그대로 둠</p></td></tr>
<tr><td><h4>Screen</h4></td><td><p>old</p></td><td><p>old</p></td><td><p>화면</p></td></tr>
</tbody></table><p>end</p>"""

SCAN = {"site": "https://hmg.atlassian.net", "scanned_at": "2026-12-17 12:03 KST", "totals": {"suffix": 2},
        "categories": {
            "status": {"title": "상태 (Status)", "total": 100, "merge_candidates": 1, "suffix": [
                {"id": "15616", "name": "Assigned (migrated)", "base_name": "Assigned", "base_exists": True,
                 "base_ids": ["10590"], "description": "(Migrated on 26 Jun 2026 12:10 UTC)",
                 "link": "https://hmg.atlassian.net/secure/admin/ViewStatuses.jspa"}],
                       "desc_only": [{"id": "1", "description": "(Migrated on 12 Dec 2026 01:00 UTC)"}]},
            "screen": {"title": "화면 (Screen)", "total": 50, "merge_candidates": 1, "suffix": [
                {"id": "777", "name": "S <x> (migrated)", "base_name": "S <x>", "base_exists": True, "base_ids": ["1"]}]},
        }}


def test_fill_only_count_and_detail_cells(tmp_path):
    scan = tmp_path / "a_migrated_suffix.json"
    scan.write_text(json.dumps(SCAN), encoding="utf-8")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("x/id-mappings-jira-classic-screen.html",
                   "<table><tr><th>entityType</th><th>serverId</th><th>cloudId</th></tr>"
                   "<tr><td>jira/classic:screen</td><td>5</td><td>777</td></tr></table>")
    (tmp_path / "idmap.zip").write_bytes(buf.getvalue())
    rep = tmp_path / "rep"
    rep.mkdir()
    (rep / "Summary_x.csv").write_text("Type,Project,Number in migration,Successfully migrated,Partial data loss,Not migrated\n"
                                       "Custom fields,,10,7,-,3\n", encoding="utf-8")
    (rep / "Requires attention_x.csv").write_text(
        'Error category,Entity IDs or keys,Entity type,Entity name,Problem summary,Problem description,Next steps\n'
        'Unsupported,A,Custom field,"""f"" [customfield_1]",x,"The ""Grid"" custom field type is not supported",y\n',
        encoding="utf-8")
    new, done, missing = f.fill_storage(PAGE, f.load_scan(tmp_path), f.load_idmap(tmp_path / "idmap.zip"),
                                        f.load_report(rep))
    assert done == {"Status": "1", "Custom Field": "3", "Screen": "1"} and "Issue Type" in missing
    assert "<p>상태 이름 중복 허용 안됨</p>" in new and "<p>intro</p>" in new and "<p>end</p>" in new  # 4번째 칸·나머지 그대로
    assert "Assigned (migrated)</a> (ID 15616)" in new and "기존 <code>Assigned</code> (ID 10590)" in new
    assert "Wave2 신규" in new                                  # Dec 2026 설명 마커 참고
    assert "S &lt;x&gt; (migrated)" in new and "<strong>Wave2 매핑</strong>" in new and "(Wave2 매핑 1)" in new
    assert ">old<" not in new                                     # 기존 칸 내용 교체
    assert "미이관 3" in new and "Grid 1" in new
    again, _, _ = f.fill_storage(new, f.load_scan(tmp_path), {}, {})
    assert again.count(f.NOTE_MARKER) == 1                        # 다시 채워도 안내 문단은 하나


def test_wave_mode_only_new_items_like_wave1(tmp_path):
    scan = {"_file": "a.json", "scanned_at": "x", "categories": {
        "status": {"suffix": [{"id": "1", "name": "Old (migrated)", "description": "(Migrated on 24 Oct 2025 12:00 UTC)"},
                              {"id": "2", "name": "New (migrated)", "description": "(Migrated on 12 Dec 2026 01:00 UTC)"}]},
        "screen": {"suffix": [{"id": "7", "name": "Mapped (migrated)", "description": ""},
                              {"id": "8", "name": "Unmapped (migrated)", "description": ""},
                              {"id": "9", "name": "Wave1 Listed (migrated)", "description": ""}]},
        "notificationscheme": {"suffix": [{"id": "5", "name": "N (migrated 12)", "description": ""}]}}}
    prev = "<table><tr><td><h4>Screen</h4></td><td><p>1</p></td><td><p>Wave1 Listed (migrated)</p></td></tr></table>"
    page = PAGE.replace("<h4>Screen</h4>", "<h4>Screen</h4>") + PAGE.replace("Status", "Notification Scheme")
    new, done, _ = f.fill_storage(page, scan, {"screen": {"7", "9"}}, {}, "2026-12-01", f.page_names(prev))
    assert done["Status"] == "1" and "New (migrated)" in new and "Old (migrated)" not in new
    assert done["Screen"] == "1" and "Mapped (migrated)" in new and "Unmapped" not in new and "Wave1 Listed" not in new
    assert done["Notification Scheme"] == "1"                     # 매핑 없는 유형은 날짜 없으면 포함
    assert done["Custom Field"] == "-" and "확인 필요" in new
    assert "추정한 항목" in new
