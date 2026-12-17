"""download.py 오프라인 테스트 (가짜 전송 페이지, 네트워크 없음)."""

import json
import sys
import zipfile
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import download as dl  # noqa: E402
import send_file  # noqa: E402
import sync  # noqa: E402


class FakePage:
    page_id = "1"

    def __init__(self, items):  # items: [(title, comment, bytes)]
        self.items = {t: (c, b) for t, c, b in items}
        self.deleted = []

    def attachments(self):
        return [{"id": t, "title": t, "comment": c} for t, (c, _) in self.items.items()]

    def read(self, att):
        return self.items[att["title"]][1]

    def download(self, att, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.read(att))
        return path

    def delete(self, att):
        self.deleted.append(att["title"])
        self.items.pop(att["title"], None)


def pkg(files, origin="local-pc"):
    import io
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("REPO_MANIFEST.json", json.dumps({"kind": "partial", "files": list(files), "deleted": [],
                                                     "origin": origin, "packed_at": "2026-12-17T10:00:00"}))
        for n, d in files.items():
            z.writestr(n, d)
    return buf.getvalue()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "ops"
    (root / "apps" / "a").mkdir(parents=True)
    (root / "apps" / "a" / "x.py").write_text("old x")
    (root / ".env").write_text("SECRET=1")
    monkeypatch.setattr(dl.platform, "node", lambda: "ops-pc")
    monkeypatch.setattr(sync.platform, "node", lambda: "ops-pc")
    monkeypatch.setattr(sync, "ROOT", root)
    monkeypatch.setattr(sync, "INBOX", root / "local" / "sync_inbox")
    monkeypatch.setattr(sync, "LOG", root / "local" / "sync_log.jsonl")
    monkeypatch.setattr(sync.subprocess, "run", lambda *a, **k: None)
    monkeypatch.chdir(tmp_path)
    return root


def test_places_files_by_repo_path(repo, tmp_path):
    page = FakePage([
        ("x.py", "send_file.py | origin=local-pc | repo-path=apps/a/x.py", b"new x"),
        ("y.py", "send_file.py | origin=local-pc | repo-path=apps/b/y.py", b"y"),
        ("evil.py", "send_file.py | origin=local-pc | repo-path=../evil.py", b"!"),
        ("envhack", "send_file.py | origin=local-pc | repo-path=.env", b"HACK"),
        ("mine.py", "send_file.py | origin=ops-pc | repo-path=apps/a/x.py", b"mine"),
        ("run.log", "Uploaded via send_file.py script", b"log"),
        ("sync_1.zip", "send_file.py | origin=local-pc | repo-path=local/bundle/sync_1.zip",
         pkg({"apps/c/z.py": "z"})),
    ])
    assert dl.main(["--yes"], page=page, root=repo) == 0
    assert (repo / "apps" / "a" / "x.py").read_text() == "new x"
    assert (repo / "apps" / "b" / "y.py").read_text() == "y"
    assert (repo / "apps" / "c" / "z.py").read_text() == "z"          # 묶음은 sync 로 적용
    assert (tmp_path / "run.log").read_text() == "log"                # 경로 없는 파일은 지금 폴더
    assert (repo / ".env").read_text() == "SECRET=1"                  # 보호
    assert not (tmp_path / "evil.py").exists()
    assert sorted(page.deleted) == ["run.log", "sync_1.zip", "x.py", "y.py"]
    assert set(page.items) == {"evil.py", "envhack", "mine.py"}      # 건너뛴 첨부는 남김
    bak = list((repo / "local" / "backup_repo").glob("*_download.zip"))
    assert bak and zipfile.ZipFile(bak[0]).read("apps/a/x.py") == b"old x"


def test_dry_run_and_single_name(repo, tmp_path):
    page = FakePage([("x.py", "repo-path=apps/a/x.py", b"new"), ("other.txt", "", b"o")])
    assert dl.main(["--dry-run"], page=page, root=repo) == 0
    assert (repo / "apps" / "a" / "x.py").read_text() == "old x" and page.deleted == []
    assert dl.main(["x.py", "--yes", "--keep"], page=page, root=repo) == 0
    assert (repo / "apps" / "a" / "x.py").read_text() == "new" and page.deleted == []
    assert not (tmp_path / "other.txt").exists()


def test_legacy_positional_save_path(repo, tmp_path):
    page = FakePage([("x.py", "repo-path=apps/a/x.py", b"new")])
    out = tmp_path / "here" / "x.py"
    assert dl.main(["x.py", "1", str(out)], page=page, root=repo) == 0
    assert out.read_bytes() == b"new" and page.deleted == ["x.py"]
    assert (repo / "apps" / "a" / "x.py").read_text() == "old x"


def test_outside_repo_saves_everything_to_folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    page = FakePage([("x.py", "repo-path=apps/a/x.py", b"new")])
    assert dl.main(["--yes"], page=page, root=None) == 0
    assert (tmp_path / "x.py").read_bytes() == b"new"


def test_send_file_comment_has_repo_path():
    note = send_file.attachment_comment(str(APP / "download.py"))
    assert "repo-path=apps/transfer/download.py" in note and "origin=" in note
    assert "repo-path" not in send_file.attachment_comment("/tmp/outside.txt")
    kind, rel = dl.classify({"title": "download.py", "comment": note}, APP.parents[1], "someone-else")
    assert (kind, rel) == ("place", "apps/transfer/download.py")
