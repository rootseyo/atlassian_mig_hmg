"""env.py 설정 파일 우선순위·빈 값·별칭 (가짜 값, 별도 프로세스)."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]

PROBE = """
import env, json, os
print(json.dumps({"file": env.ENV_FILE.name if env.ENV_FILE else None,
  "filled": env.SECONDARY_FILLED, "check": env.check_keys(),
  "v": {k: os.environ.get(k) for k in ("A", "JIRA_DC_OPS_API_TOKEN", "JIRA_DC_OPS_TOKEN", "CONF_CLOUD_OPS_URL",
        "HMG_CONF_CLOUD_EMAIL", "CONF_EMAIL", "ONLY_DOT")},
  "fv": env.file_values().get("CONF_CLOUD_OPS_API_TOKEN")}))
"""


def run(tmp: Path, files: dict) -> dict:
    shutil.copy(ROOT / "env.py", tmp / "env.py")
    (tmp / ".env.example").write_text("JIRA_DC_OPS_API_TOKEN=\nCONF_EMAIL=\nA=\n")
    for name, text in files.items():
        (tmp / name).write_text(text)
    out = subprocess.run([sys.executable, "-c", PROBE], cwd=tmp, capture_output=True, text=True,
                         env={"PATH": "/usr/bin:/bin"})
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_ops_env_wins_and_blank_dotenv_does_not_hide(tmp_path):
    r = run(tmp_path, {
        "env": "A=from_env\nJIRA_DC_OPS_API_TOKEN=tok\nJIRA_CLOUD_OPS_URL=https://hmg.atlassian.net\n"
               "JIRA_CLOUD_OPS_ADMIN_EMAIL=a@b\nJIRA_CLOUD_OPS_API_TOKEN=ctok\n",
        ".env": "A=from_dotenv\nJIRA_DC_OPS_API_TOKEN=\nCONF_EMAIL=\nONLY_DOT=x\n",
    })
    assert r["file"] == "env"
    v = r["v"]
    assert v["A"] == "from_env" and v["JIRA_DC_OPS_API_TOKEN"] == "tok"   # env 우선, 빈 칸은 무시
    assert v["ONLY_DOT"] == "x" and r["filled"] == ["ONLY_DOT"]           # .env 에만 있는 키 보충
    assert v["JIRA_DC_OPS_TOKEN"] == "tok"                                # 예전 이름 별칭
    assert v["CONF_CLOUD_OPS_URL"] == "https://hmg.atlassian.net" and v["HMG_CONF_CLOUD_EMAIL"] == "a@b"
    assert r["fv"] == "ctok"
    assert v["CONF_EMAIL"] is None and "CONF_EMAIL" in r["check"]["missing"]


def test_dotenv_only_and_legacy_name_fills_standard(tmp_path):
    r = run(tmp_path, {".env": "A=1\nJIRA_DC_OPS_TOKEN=old\n"})
    assert r["file"] == ".env"
    assert r["v"]["JIRA_DC_OPS_API_TOKEN"] == "old"
