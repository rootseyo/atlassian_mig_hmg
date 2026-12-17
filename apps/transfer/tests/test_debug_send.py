"""debug_send 오프라인 테스트 (업로드·네트워크 없음)."""

import json
import sys
import zipfile
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import debug_send as ds  # noqa: E402
import download as dl  # noqa: E402

FAKE_TOKEN = "ATATT" + "x" * 30


def test_build_redacts_and_excludes_secrets(tmp_path, monkeypatch):
    root = tmp_path / "ops"
    out = root / "apps" / "w" / "output"
    out.mkdir(parents=True)
    (out / "run.log").write_text(f"login with pw=SuperSecret99 token={FAKE_TOKEN}\nok\n")
    (out / "data.bin").write_bytes(b"\x00SuperSecret99")            # 바이너리는 그대로
    (out / ".env").write_text("X=1")
    envf = root / ".env"
    envf.write_text("JIRA_PASSWORD=SuperSecret99\nCONF_EMAIL=a@b.c\nEMPTY_TOKEN=\n")
    monkeypatch.setattr(ds, "ROOT", root)
    monkeypatch.setattr(ds.env, "ENV_FILE", envf)
    monkeypatch.setattr(ds.env, "env_file_path", lambda: envf)
    monkeypatch.setattr(ds.env, "LEGACY_ENV_FILE", root / "env")
    monkeypatch.setattr(ds, "_run", lambda cmd, timeout=0, shell=False: {
        "returncode": 0, "stdout": "echo SuperSecret99", "stderr": "", "seconds": 0.1})
    monkeypatch.chdir(root)
    zp, info = ds.build(["apps/w/output"], ["python env.py"], "메모", out_dir=tmp_path / "b")
    z = zipfile.ZipFile(zp)
    names = z.namelist()
    assert "apps/w/output/run.log" in names and "apps/w/output/.env" not in names
    log = z.read("apps/w/output/run.log").decode()
    assert "SuperSecret99" not in log and FAKE_TOKEN not in log and "[REDACTED]" in log
    assert b"SuperSecret99" not in z.read("debug/run_1.txt")
    meta = json.loads(z.read("DEBUG_INFO.json"))
    assert meta["env"]["keys"] == {"JIRA_PASSWORD": "있음", "CONF_EMAIL": "있음", "EMPTY_TOKEN": "비어 있음"}
    assert "SuperSecret99" not in json.dumps(meta) and meta["note"] == "메모"
    assert info["redacted"] >= 3 and any(".env" in s for s in info["skipped"])


def test_download_extracts_debug_zip(tmp_path):
    root = tmp_path / "dev"
    root.mkdir()
    import io
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("DEBUG_INFO.json", "{}")
        z.writestr("apps/w/output/run.log", "log")
        z.writestr("../evil.txt", "x")
    data = buf.getvalue()

    class P:
        page_id = "1"
        deleted = []
        def attachments(self):
            return [{"id": "1", "title": "debug_ops_20261217_110000.zip", "comment": "origin=ops-pc | repo-path=local/bundle/x.zip"}]
        def read(self, a):
            return data
        def delete(self, a):
            self.deleted.append(a["title"])

    page = P()
    assert dl.main(["--yes"], page=page, root=root) == 0
    folder = root / "local" / "debug_inbox" / "debug_ops_20261217_110000"
    assert (folder / "apps" / "w" / "output" / "run.log").read_text() == "log"
    assert not (tmp_path / "evil.txt").exists() and page.deleted == ["debug_ops_20261217_110000.zip"]
