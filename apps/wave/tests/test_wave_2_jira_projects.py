"""wave_2_jira_projects.py 오프라인 테스트 (가짜 페이지 본문, 네트워크 없음)."""

import sys
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import wave_2_jira_projects as w  # noqa: E402

PAGE = """<h3 local-id="a">History</h3><ul><li><p><time datetime="2026-12-15" /> 제외 - BBB, CCC</p></li>
<li><p><time datetime="2026-12-16" /> 제외 - DDD</p></li><li><p><time datetime="2026-12-17" /> 추가 - DDD, NEW</p></li>
</ul><h3>Keys 5</h3><ac:structured-macro ac:name="code" ac:schema-version="1"><ac:parameter ac:name="wrap">true</ac:parameter>
<ac:plain-text-body><![CDATA[AAA
BBB
CCC
AAA
bad key
EEE]]></ac:plain-text-body></ac:structured-macro>"""


def test_parse():
    count, keys, bad = w.parse_keys_block(PAGE)
    assert count == 5 and keys == ["AAA", "BBB", "CCC", "AAA", "EEE"] and bad == ["bad key"]
    h = w.parse_history(PAGE)
    assert [(x["date"], x["action"], x["keys"]) for x in h] == [
        ("2026-12-15", "exclude", ["BBB", "CCC"]), ("2026-12-16", "exclude", ["DDD"]),
        ("2026-12-17", "include", ["DDD", "NEW"])]


def test_analyze_ignore_history_keeps_list():
    a = w.analyze(PAGE, apply_history=False)
    assert a["keys"] == ["AAA", "BBB", "CCC", "EEE"] and a["duplicates"] == ["AAA"]
    assert a["excluded_but_listed"] == ["BBB", "CCC"]
    assert a["included_but_missing"] == ["DDD", "NEW"]  # DDD 는 제외 후 다시 추가 → 마지막 기록(추가)
    assert a["final"] == a["keys"]


def test_analyze_apply_history():
    a = w.analyze(PAGE, apply_history=True)
    assert a["final"] == ["AAA", "EEE", "DDD", "NEW"]


def test_main_writes_projects(tmp_path, capsys):
    pf = tmp_path / "projects.txt"
    pf.write_text("AAA\nZZZ\n", encoding="utf-8")
    w.OUTPUT_DIR = tmp_path / "out"
    assert w.main(["--projects-file", str(pf), "--dry-run"], storage=PAGE) == 0
    assert pf.read_text() == "AAA\nZZZ\n"
    out = capsys.readouterr().out
    assert "- ZZZ" in out and "+ NEW" in out and "+ BBB" not in out and "제목의 개수(5)와 실제 키 개수(4)" in out
    assert w.main(["--projects-file", str(pf)], storage=PAGE) == 0  # 기본 = History 반영
    assert pf.read_text().split() == ["AAA", "EEE", "DDD", "NEW"]
    assert (tmp_path / "out" / "wave2_jira_keys_comma.txt").read_text().strip() == "AAA, EEE, DDD, NEW"
    assert w.main(["--projects-file", str(pf), "--ignore-history"], storage=PAGE) == 0
    assert pf.read_text().split() == ["AAA", "BBB", "CCC", "EEE"]


def test_history_matches(capsys):
    page = PAGE.replace("AAA\nBBB\nCCC\nAAA\nbad key\nEEE", "AAA\nEEE\nDDD\nNEW").replace("Keys 5", "Keys 4")
    a = w.analyze(page, apply_history=True)
    assert not a["excluded_but_listed"] and not a["included_but_missing"] and a["final"] == a["keys"]


def test_no_code_block(tmp_path):
    assert w.main(["--projects-file", str(tmp_path / "p.txt"), "--dry-run"], storage="<h3>Keys 1</h3><p>x</p>") == 2
