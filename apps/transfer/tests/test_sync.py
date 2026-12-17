"""send / sync / unpack_repo 오프라인 테스트 (가짜 전송 페이지, 네트워크 없음)."""

import json
import shutil
import sys
import zipfile
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import pack_repo as pk  # noqa: E402
import sync  # noqa: E402
import unpack_repo as up  # noqa: E402


def make_pkg(path: Path, files: dict, *, kind="partial", deleted=(), origin="local-pc", packed_at="2026-12-17T10:00:00"):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("__main__.py", "x")
        z.writestr(up.MANIFEST, json.dumps({"kind": kind, "files": list(files), "deleted": list(deleted),
                                            "origin": origin, "packed_at": packed_at, "commit": "abc",
                                            "branch": "b"}))
        for name, data in files.items():
            z.writestr(name, data)
    return path


class FakePage:
    page_id = "1"

    def __init__(self, pkgs: dict[str, Path], others=("result.csv",)):
        self.pkgs = dict(pkgs)
        self.others = list(others)
        self.deleted = []

    def attachments(self):
        return [{"id": n, "title": n} for n in self.pkgs] + [{"id": o, "title": o} for o in self.others]

    def download(self, att, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(self.pkgs[att["title"]], path)
        return path

    def delete(self, att):
        self.deleted.append(att["title"])
        self.pkgs.pop(att["title"], None)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "ops"
    (root / "apps" / "a").mkdir(parents=True)
    (root / "apps" / "a" / "main.py").write_text("old a", encoding="utf-8")
    (root / "apps" / "b").mkdir(parents=True)
    (root / "apps" / "b" / "main.py").write_text("old b", encoding="utf-8")
    (root / "apps" / "b" / "gone.py").write_text("bye", encoding="utf-8")
    (root / "env").write_text("SECRET=1", encoding="utf-8")
    monkeypatch.setattr(sync, "ROOT", root)
    monkeypatch.setattr(sync, "INBOX", root / "local" / "sync_inbox")
    monkeypatch.setattr(sync, "LOG", root / "local" / "sync_log.jsonl")
    monkeypatch.setattr(sync.subprocess, "run", lambda *a, **k: None)
    monkeypatch.setattr(sync.platform, "node", lambda: "ops-pc")
    return root


def test_sync_places_files_in_their_folders(repo, tmp_path):
    p1 = make_pkg(tmp_path / "sync_1.zip", {"apps/a/main.py": "new a", "apps/b/main.py": "new b",
                                             "apps/c/new.py": "c", "env": "HACK=1", "../evil.py": "x"},
                  deleted=["apps/b/gone.py", "env"], packed_at="2026-12-17T10:00:00")
    # 순서: p2 가 나중에 보낸 것 → a/main.py 최종값은 p2
    p2 = make_pkg(tmp_path / "sync_2.zip", {"apps/a/main.py": "newer a"}, packed_at="2026-12-17T11:00:00")
    own = make_pkg(tmp_path / "sync_3.zip", {"apps/a/main.py": "mine"}, origin="ops-pc", packed_at="2026-12-17T12:00:00")
    page = FakePage({"sync_2.zip": p2, "sync_1.zip": p1, "sync_3.zip": own})

    # ../evil.py 가 있는 묶음은 거부
    assert sync.main(["--yes"], page=page) == 3
    assert (repo / "apps" / "a" / "main.py").read_text() == "old a"

    p1 = make_pkg(tmp_path / "sync_1.zip", {"apps/a/main.py": "new a", "apps/b/main.py": "new b",
                                             "apps/c/new.py": "c", "env": "HACK=1"},
                  deleted=["apps/b/gone.py", "env"], packed_at="2026-12-17T10:00:00")
    page = FakePage({"sync_2.zip": p2, "sync_1.zip": p1, "sync_3.zip": own})
    assert sync.main(["--yes"], page=page) == 0
    assert (repo / "apps" / "a" / "main.py").read_text() == "newer a"
    assert (repo / "apps" / "b" / "main.py").read_text() == "new b"
    assert (repo / "apps" / "c" / "new.py").read_text() == "c"
    assert not (repo / "apps" / "b" / "gone.py").exists()
    assert (repo / "env").read_text() == "SECRET=1"  # 보호 파일
    assert sorted(page.deleted) == ["sync_1.zip", "sync_2.zip"]  # 내가 보낸 sync_3 과 다른 첨부는 남김
    assert "sync_3.zip" in page.pkgs and "result.csv" in page.others
    bak = list((repo / "local" / "backup_repo").glob("*.zip"))
    assert bak and any("apps/b/gone.py" in zipfile.ZipFile(b).namelist() for b in bak)
    log = [json.loads(line) for line in (repo / "local" / "sync_log.jsonl").read_text().splitlines()]
    assert [entry["package"] for entry in log] == ["sync_1.zip", "sync_2.zip"]


def test_dry_run_keeps_everything(repo, tmp_path):
    p = make_pkg(tmp_path / "sync_1.zip", {"apps/a/main.py": "new"})
    page = FakePage({"sync_1.zip": p})
    assert sync.main(["--dry-run"], page=page) == 0
    assert (repo / "apps" / "a" / "main.py").read_text() == "old a"
    assert page.deleted == []


def test_full_package_removes_files_gone_from_repo(repo, tmp_path):
    full = make_pkg(tmp_path / "hmg_repo.zip", {"apps/a/main.py": "full a"}, kind="full")
    (repo / up.MANIFEST).write_text(json.dumps({"files": ["apps/b/gone.py"]}))
    assert sync.main([str(full), "--yes"]) == 0
    assert (repo / "apps" / "a" / "main.py").read_text() == "full a"
    assert not (repo / "apps" / "b" / "gone.py").exists()        # 백업 후 삭제


def test_send_from_paths_and_git(monkeypatch, tmp_path):
    import send
    root = tmp_path / "local"
    (root / "apps" / "x").mkdir(parents=True)
    (root / "apps" / "x" / "a.py").write_text("a")
    (root / "apps" / "x" / "b.py").write_text("b")
    (root / "env").write_text("T=1")
    monkeypatch.setattr(send, "ROOT", root)
    monkeypatch.setattr(send, "repo_files", lambda: {"apps/x/a.py", "apps/x/b.py"})
    monkeypatch.chdir(root)
    assert send.from_paths(["apps/x"]) == ["apps/x/a.py", "apps/x/b.py"]
    with pytest.raises(SystemExit):
        send.from_paths(["env"])
    with pytest.raises(SystemExit):
        send.from_paths([str(tmp_path)])

    outputs = {
        ("diff",): "M\0apps/x/a.py\0D\0apps/x/old.py\0R100\0apps/x/was.py\0apps/x/b.py\0",
        ("status",): "?? apps/x/new.py\0 D apps/x/c.py\0",
    }
    (root / "apps" / "x" / "new.py").write_text("n")
    monkeypatch.setattr(send, "repo_files", lambda: {"apps/x/a.py", "apps/x/b.py", "apps/x/new.py"})
    monkeypatch.setattr(send, "_git", lambda *a: outputs[(a[0],)])
    files, deleted = send.from_git("origin/main")
    assert files == ["apps/x/a.py", "apps/x/b.py", "apps/x/new.py"]
    assert deleted == ["apps/x/c.py", "apps/x/old.py", "apps/x/was.py"]


def test_build_zip_partial_manifest(tmp_path, monkeypatch):
    monkeypatch.setattr(pk, "ROOT", tmp_path)
    (tmp_path / "a.py").write_text("a")
    out = pk.build_zip(["a.py"], tmp_path / "o" / "s.zip", {"commit": "c"}, kind="partial", deleted=["b.py"])
    meta = up.zip_meta(zipfile.ZipFile(out))
    assert meta["kind"] == "partial" and meta["deleted"] == ["b.py"] and meta["origin"]


def test_full_package_removes_deleted_files(tmp_path):
    root = tmp_path / "ops"
    (root / "apps" / "announcer" / "__pycache__").mkdir(parents=True)
    (root / "apps" / "announcer" / "main.py").write_text("old")
    (root / "apps" / "announcer" / "__pycache__" / "main.cpython-312.pyc").write_text("x")
    (root / "apps" / "keep").mkdir(parents=True)
    (root / "apps" / "keep" / "mine.py").write_text("user file")       # 설치 기록·삭제 목록에 없음 → 유지
    (root / ".env").write_text("S=1")
    full = make_pkg(tmp_path / "hmg_repo.zip", {"apps/a/main.py": "a"}, kind="full",
                    deleted=["apps/announcer/main.py", ".env"])
    assert up.main([str(full), "--dest", str(root), "--yes"]) == 0
    assert not (root / "apps" / "announcer").exists()                  # 파일 + 빈 폴더 정리
    assert (root / "apps" / "keep" / "mine.py").exists() and (root / ".env").exists()
    bak = list((root / "local" / "backup_repo").glob("*.zip"))
    assert bak and "apps/announcer/main.py" in zipfile.ZipFile(bak[0]).namelist()
    # --keep-removed 면 남김
    (root / "apps" / "announcer").mkdir(parents=True)
    (root / "apps" / "announcer" / "main.py").write_text("old")
    assert up.main([str(full), "--dest", str(root), "--yes", "--keep-removed"]) == 0
    assert (root / "apps" / "announcer" / "main.py").exists()


def test_deleted_in_history_parses_renames(monkeypatch):
    out = "\nD\0apps/announcer/main.py\0R100\0env.example\0.env.example\0\nD\0apps/x/still.py\0"
    monkeypatch.setattr(pk, "git", lambda *a: out)
    monkeypatch.setattr(pk, "ROOT", Path("/nonexistent-root"))
    assert pk.deleted_in_history([".env.example", "apps/x/still.py"]) == ["apps/announcer/main.py", "env.example"]
