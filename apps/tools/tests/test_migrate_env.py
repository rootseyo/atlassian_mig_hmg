"""migrate_env.py 테스트 - 임시 폴더에 예전 작업 폴더 구조를 흉내 내어 확인 (실제 env 는 건드리지 않음)."""

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import migrate_env as me  # noqa: E402


@pytest.fixture(autouse=True)
def no_real_legacy(tmp_path, monkeypatch):
    """이 PC 저장소 루트의 실제 env 를 읽지 않게 격리."""
    monkeypatch.setattr(me, "LEGACY", tmp_path / "no_legacy_env")


@pytest.fixture
def old(tmp_path):
    """예전 작업 폴더: 루트 env, auth.py, 앱별 env/.env, 견본·venv 는 무시돼야 함."""
    root = tmp_path / "WAVE_2"
    (root / "jeditor").mkdir(parents=True)
    (root / "component_watcher").mkdir()
    (root / "venv").mkdir()
    (root / "venv" / "pyvenv.cfg").write_text("home=x")
    (root / "venv" / ".env").write_text("SHOULD_NOT=1")
    (root / "env").write_text(
        "# 공통\nJIRA_CLOUD_OPS_URL=https://ops.atlassian.net\nJIRA_CLOUD_OPS_API_TOKEN='tok-root'\n"
        "#JIRA_CLOUD_OPS_API_TOKEN=old-candidate\nexport JIRA_SSL_VERIFY=false\nEMPTY_KEY=\n", encoding="utf-8")
    (root / "auth.py").write_text('EMAIL = "me@osci.kr"\nAPI_TOKEN = "ATATT-auth"\nDOMAIN = "cloud-osci.atlassian.net"\n'
                                  'import os\nX = os.getenv("Y")\n', encoding="utf-8")
    (root / "jeditor" / "env").write_text(
        'JIRA_DB_HOST=10.0.0.1\nJIRA_DB_PASSWORD="p@ss #1"\nJIRA_CLOUD_OPS_API_TOKEN=tok-jeditor\n', encoding="utf-8")
    (root / "component_watcher" / ".env").write_text(
        "CONFLUENCE_EMAIL=cw@osci.kr\nJIRA_CLOUD_OPS_EMAIL=admin@hmg.com\nNOTE=a b # 주석\n", encoding="utf-8")
    (root / "jeditor" / "env.example").write_text("JIRA_DB_HOST=10.x.x.x\n")
    return root


def test_parse_env_text():
    vals, commented = me.parse_env_text("A=1\n# B=2\nexport C='x y'\nD=v # c\nE=\"q\"\nbad line\n1X=no\n")
    assert vals == {"A": "1", "C": "x y", "D": "v", "E": "q"}
    assert commented == 1


def test_parse_auth_py_does_not_execute():
    text = 'import os\nos.system("echo hacked")\nEMAIL = "a@b"\nAPI_TOKEN = "t"\nDOMAIN = ""\n'
    assert me.parse_auth_py(text) == {"CONF_EMAIL": "a@b", "CONF_API_TOKEN": "t"}


def test_discover_order_and_skips(old):
    srcs = me.discover([old])
    rel = [s.path.relative_to(old.resolve()).as_posix() for s in srcs]
    assert rel == ["env", "auth.py", "component_watcher/.env", "jeditor/env"]
    assert srcs[0].commented == 1


def test_build_plan_merge_conflicts_aliases(old):
    srcs = me.discover([old])
    plan = me.build_plan(None, srcs, example=["JIRA_CLOUD_OPS_URL", "CONF_DOMAIN", "JIRA_DC_OPS_URL"])
    v = plan.values
    assert v["JIRA_CLOUD_OPS_API_TOKEN"] == "tok-root"            # 얕은 폴더 우선
    assert set(dict(plan.conflicts["JIRA_CLOUD_OPS_API_TOKEN"])) == {"tok-root", "tok-jeditor"}
    assert v["CONF_EMAIL"] == "me@osci.kr"                         # auth.py
    assert v["CONFLUENCE_EMAIL"] == "cw@osci.kr"                   # 예전 키도 그대로
    assert v["JIRA_CLOUD_OPS_ADMIN_EMAIL"] == "admin@hmg.com"      # 표준 키 채움
    assert plan.filled == {"JIRA_CLOUD_OPS_ADMIN_EMAIL": "JIRA_CLOUD_OPS_EMAIL"}
    assert v["JIRA_DB_PASSWORD"] == "p@ss #1" and v["NOTE"] == "a b"
    assert "SHOULD_NOT" not in v
    assert plan.missing_example == ["JIRA_DC_OPS_URL"]


def test_choices_override_and_target_priority(old, tmp_path):
    srcs = me.discover([old])
    plan = me.build_plan(None, srcs, {"JIRA_CLOUD_OPS_API_TOKEN": "tok-jeditor"})
    assert plan.values["JIRA_CLOUD_OPS_API_TOKEN"] == "tok-jeditor"
    target = me.Source(tmp_path / "env", "target", {"JIRA_CLOUD_OPS_API_TOKEN": "tok-new", "KEEP": "1"})
    plan = me.build_plan(target, srcs)
    assert plan.values["JIRA_CLOUD_OPS_API_TOKEN"] == "tok-new" and plan.values["KEEP"] == "1"
    assert "KEEP" not in plan.new_keys and "JIRA_DB_HOST" in plan.new_keys
    assert plan.changed_keys == []


def test_mask_hides_secrets():
    assert me.mask("JIRA_CLOUD_OPS_API_TOKEN", "ATATT3xFfGF0abcdef") == "ATAT…(18자)"
    assert me.mask("JIRA_DB_PASSWORD", "abc") == "****"
    assert me.mask("JIRA_CLOUD_OPS_URL", "https://x") == "https://x"


def test_render_roundtrip_with_env_py_and_dotenv_style(old, tmp_path):
    example = tmp_path / "env.example"
    example.write_text("# ── 안내\n# env.example — 견본\n\n# --- Cloud ---\nJIRA_CLOUD_OPS_URL=\nCONF_EMAIL=\nUNSET=\nHAS_DEFAULT=https://d\n", encoding="utf-8")
    plan = me.build_plan(None, me.discover([old]))
    text = me.render(plan, example)
    assert "# --- Cloud ---\nJIRA_CLOUD_OPS_URL=https://ops.atlassian.net\nCONF_EMAIL=me@osci.kr\nUNSET=\nHAS_DEFAULT=https://d\n" in text
    assert me.example_keys(example) == ["JIRA_CLOUD_OPS_URL", "CONF_EMAIL", "UNSET"]
    assert "env.example — 견본" not in text
    assert "JIRA_DB_PASSWORD='p@ss #1'" in text
    out = tmp_path / "env"
    out.write_text(text, encoding="utf-8")
    parsed = me.env._parse(out)
    assert all(parsed[k] == v for k, v in plan.values.items())
    reparsed, _ = me.parse_env_text(text)       # dotenv 식으로 읽어도 같은 값
    assert all(reparsed[k] == v for k, v in plan.values.items())


def test_write_target_backs_up(tmp_path):
    t = tmp_path / "env"
    t.write_text("OLD=1\n")
    backup = me.write_target("NEW=2\n", t)
    assert backup and backup.read_text() == "OLD=1\n" and t.read_text() == "NEW=2\n"
    assert me.write_target("X=1\n", tmp_path / "fresh_env") is None


def test_main_preview_does_not_write_and_apply_writes(old, tmp_path, capsys):
    target = tmp_path / "repo_env"
    assert me.main(["--source", str(old), "--target", str(target)]) == 0
    assert not target.exists()
    out = capsys.readouterr().out
    assert "tok-root" not in out and "ATATT-auth" not in out     # 비밀 값은 화면에 안 나옴
    assert me.main(["--source", str(old), "--target", str(target), "--apply"]) == 0
    assert me.env._parse(target)["JIRA_DB_HOST"] == "10.0.0.1"
    assert "모든 값 일치" in capsys.readouterr().out


def test_wizard_flow(old, tmp_path, monkeypatch):
    target = tmp_path / "repo_env"
    parser = me.build_parser()
    parser.set_defaults(target=target)
    monkeypatch.setattr(me, "build_parser", lambda: parser)
    monkeypatch.setattr(me, "is_interactive", lambda: True)
    monkeypatch.setattr(sys, "argv", ["migrate_env.py"])
    # 경로 → 충돌 하나씩 고르기 y → 2번째 값(tok-jeditor) → 쓰기 y
    with patch("builtins.input", side_effect=[str(old), "y", "2", "y"]):
        assert me.main(None) == 0
    assert me.env._parse(target)["JIRA_CLOUD_OPS_API_TOKEN"] == "tok-jeditor"


def test_legacy_root_env_moves_to_dotenv(tmp_path, monkeypatch):
    legacy = tmp_path / "repo" / "env"
    legacy.parent.mkdir()
    legacy.write_text("JIRA_CLOUD_OPS_URL=https://ops.atlassian.net\nCONF_EMAIL=a@b.c\n", encoding="utf-8")
    target = legacy.parent / ".env"
    monkeypatch.setattr(me, "LEGACY", legacy)
    assert me.main(["--target", str(target)]) == 0 and not target.exists()  # 미리보기
    assert me.main(["--target", str(target), "--apply"]) == 0  # --source 없이 루트 env 만
    vals = me.env._parse(target)
    assert vals["JIRA_CLOUD_OPS_URL"] == "https://ops.atlassian.net" and vals["CONF_EMAIL"] == "a@b.c"
    assert legacy.exists()  # 예전 파일은 지우지 않음
