#!/usr/bin/env python3
"""Wave2 Jira 프로젝트 목록 갱신 — Confluence 페이지 → data/projects.txt.

원본 페이지: https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24743215198/wave+2+Jira+project+key
페이지 구성
  - History : 목록 항목 "<날짜> 제외 - KEY1, KEY2"  (추가 - ... 도 인식)
  - Keys N  : 제목 아래 코드 블록, 한 줄에 프로젝트 키 하나  ← 기준 목록

하는 일
  1. 코드 블록에서 키를 읽고 검사합니다 (키 형식, 중복, 제목의 개수 N 과 실제 개수).
  2. 항상 History 와 대조합니다. '제외'로 적혔는데 목록에 남아 있는 키는 빼고, '추가'로 적혔는데
     목록에 없는 키는 더해서 씁니다 (같은 키는 날짜가 늦은 기록이 이김). 불일치는 경고로 보여 줍니다.
     History 를 무시하려면 --ignore-history (권장 안 함).
  3. 지금 data/projects.txt 와 비교해 추가·삭제된 키를 보여 주고 파일을 갱신합니다 (--dry-run 이면 안 씀).
  4. output/ 에 줄바꿈·쉼표 형식 목록을 저장합니다.
  5. 페이지도 갱신합니다: Keys 코드 블록을 4번 목록으로 바꾸고 제목 'Keys N' 의 개수를 실제 개수로 맞춥니다.
     (바뀐 게 없으면 건너뜀, --no-page-update 로 끔. Confluence 페이지 버전이 올라가므로 이전 버전으로 되돌릴 수 있음)
  6. --comment 를 주면 페이지에 쉼표 형식 댓글을 답니다. 이 스크립트가 예전에 단 댓글만 지우고 다시 답니다.

인자 없이 실행하면 대화형으로 물어봅니다.
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import re
import ssl
import sys
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

sys.path.insert(0, str(next(p for p in Path(__file__).resolve().parents if (p / "env.py").is_file())))
import env  # noqa: E402
from common.cli import command_line, confirm, is_interactive  # noqa: E402

PAGE_ID = "24743215198"
PAGE_URL = "https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24743215198/wave+2+Jira+project+key"
SCRIPT_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = SCRIPT_DIR / "output"
COMMENT_MARKER = "[wave_2_jira_projects]"  # 이 스크립트가 단 댓글 표시 (이 표시가 있는 댓글만 지움)

KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
HISTORY_RE = re.compile(r"(제외|추가|포함)\s*[-:：]\s*(.+)")


# ── 페이지 해석 (네트워크 없음) ──────────────────────────────

def strip_tags(fragment: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", fragment))


def parse_history(storage: str) -> list[dict[str, Any]]:
    """History 제목 다음 목록의 각 항목 → {date, action(exclude|include), keys}."""
    m = re.search(r"<h\d[^>]*>\s*History\s*</h\d>(.*?)(?=<h\d|<ac:structured-macro|$)", storage, re.S | re.I)
    if not m:
        return []
    out = []
    for li in re.findall(r"<li[^>]*>(.*?)</li>", m.group(1), re.S):
        date = re.search(r'<time[^>]*datetime="([^"]+)"', li)
        text = " ".join(strip_tags(li).split())
        hm = HISTORY_RE.search(text)
        if not hm:
            continue
        keys = [k.strip().upper() for k in re.split(r"[,\s]+", hm.group(2)) if k.strip()]
        out.append({"date": date.group(1) if date else "", "action": "exclude" if hm.group(1) == "제외" else "include",
                    "keys": [k for k in keys if KEY_RE.match(k)], "text": text})
    return out


def parse_keys_block(storage: str) -> tuple[int | None, list[str], list[str]]:
    """(제목의 개수 N, 키 목록(페이지 순서), 형식이 맞지 않는 줄)."""
    heading = re.search(r"<h\d[^>]*>\s*Keys\s*(\d+)?\s*</h\d>", storage, re.I)
    rest = storage[heading.end():] if heading else storage
    block = re.search(r'<ac:structured-macro[^>]*ac:name="code".*?<ac:plain-text-body><!\[CDATA\[(.*?)\]\]>',
                      rest, re.S)
    if not block:
        raise ValueError("페이지에서 Keys 코드 블록을 찾지 못했습니다. 페이지 구성이 바뀌었는지 확인해 주세요.")
    keys, bad = [], []
    for raw in re.split(r"[\r\n,]+", block.group(1)):
        k = raw.strip().strip("'\"").strip()
        if not k:
            continue
        (keys if KEY_RE.match(k) else bad).append(k)
    count = int(heading.group(1)) if heading and heading.group(1) else None
    return count, keys, bad


def analyze(storage: str, apply_history: bool) -> dict[str, Any]:
    count, keys, bad = parse_keys_block(storage)
    history = parse_history(storage)
    seen: set[str] = set()
    dups = [k for k in keys if k in seen or seen.add(k)]  # type: ignore[func-returns-value]
    unique = list(dict.fromkeys(keys))
    # 같은 키가 제외 후 다시 추가된 경우 등: 날짜순으로 마지막 기록이 이김
    last: dict[str, tuple[str, str]] = {}
    for h in sorted(history, key=lambda h: h["date"]):
        for k in h["keys"]:
            last[k] = (h["action"], h["date"])
    excluded = {k: d for k, (act, d) in last.items() if act == "exclude"}
    included = {k: d for k, (act, d) in last.items() if act == "include"}
    still_listed = [k for k in unique if k in excluded]
    missing_included = [k for k in included if k not in seen]
    final = unique
    if apply_history:
        final = [k for k in unique if k not in excluded] + missing_included
    return {"heading_count": count, "keys": unique, "bad": bad, "duplicates": dups, "history": history,
            "excluded_but_listed": still_listed, "included_but_missing": missing_included,
            "excluded_dates": excluded, "final": final}


def update_storage(storage: str, final: Sequence[str]) -> str:
    """Keys 제목의 개수와 그 아래 첫 코드 블록 내용만 바꾼 본문 (나머지는 그대로)."""
    heading = re.search(r"(<h\d[^>]*>\s*Keys)(\s*\d+)?(\s*</h\d>)", storage, re.I)
    if not heading:
        raise ValueError("페이지에서 'Keys' 제목을 찾지 못했습니다.")
    start = heading.end()
    block = re.search(r'<ac:structured-macro[^>]*ac:name="code".*?<ac:plain-text-body><!\[CDATA\[(.*?)\]\]>',
                      storage[start:], re.S)
    if not block:
        raise ValueError("페이지에서 Keys 코드 블록을 찾지 못했습니다.")
    body_from, body_to = start + block.start(1), start + block.end(1)
    return (storage[:heading.start()] + f"{heading.group(1)} {len(final)}{heading.group(3)}"
            + storage[start:body_from] + "\n".join(final) + storage[body_to:])


def page_plan(storage: str, final: Sequence[str]) -> list[str]:
    """페이지에서 바뀔 내용 설명 (빈 목록 = 바꿀 것 없음)."""
    count, page_keys, page_bad = parse_keys_block(storage)
    changes = []
    if count != len(final):
        changes.append(f"제목 'Keys {'' if count is None else count}' → 'Keys {len(final)}'")
    if page_keys != list(final) or page_bad:
        p_add, p_del = diff(page_keys, final)
        changes.append(f"코드 블록 {len(page_keys)}줄 → {len(final)}줄"
                       + (f" (빠짐 {', '.join(p_del)})" if p_del else "")
                       + (f" (더함 {', '.join(p_add)})" if p_add else "")
                       + (" (중복·형식 오류 줄 정리)" if not p_add and not p_del else ""))
    return changes


def diff(old: Sequence[str], new: Sequence[str]) -> tuple[list[str], list[str]]:
    o, n = set(old), set(new)
    return [k for k in new if k not in o], [k for k in old if k not in n]


# ── Confluence ───────────────────────────────────────────────

class Conf:
    def __init__(self):
        domain = (env.get("CONF_DOMAIN") or "cloud-osci.atlassian.net").replace("https://", "").rstrip("/")
        email = env.require("CONF_EMAIL", "Confluence 계정 이메일")
        token = env.require("CONF_API_TOKEN", "Confluence API 토큰", secret=True)
        self.base = f"https://{domain}"
        auth = base64.b64encode(f"{email}:{token}".encode()).decode()
        self.headers = {"Authorization": f"Basic {auth}", "Accept": "application/json",
                        "Content-Type": "application/json"}
        self.ctx = ssl._create_unverified_context()

    def call(self, method: str, path: str, body: Any = None) -> Any:
        url = path if path.startswith("http") else self.base + path
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, headers=self.headers, method=method)
        with urllib.request.urlopen(req, context=self.ctx, timeout=60) as res:
            raw = res.read()
            return json.loads(raw) if raw else None

    def page_storage(self, page_id: str) -> tuple[str, str, int]:
        d = self.call("GET", f"/wiki/api/v2/pages/{page_id}?body-format=storage")
        return d["body"]["storage"]["value"], d.get("title", ""), d.get("version", {}).get("number", 0)

    def update_page(self, page_id: str, title: str, version: int, storage: str, message: str) -> int:
        d = self.call("PUT", f"/wiki/api/v2/pages/{page_id}", {
            "id": page_id, "status": "current", "title": title,
            "body": {"representation": "storage", "value": storage},
            "version": {"number": version + 1, "message": message}})
        return (d or {}).get("version", {}).get("number", version + 1)

    def own_comments(self, page_id: str) -> list[str]:
        ids, url = [], f"/wiki/api/v2/pages/{page_id}/footer-comments?body-format=storage&limit=50"
        while url:
            d = self.call("GET", url)
            for c in d.get("results", []):
                if COMMENT_MARKER in (c.get("body", {}).get("storage", {}).get("value", "")):
                    ids.append(c["id"])
            nxt = (d.get("_links") or {}).get("next")
            url = nxt if nxt else None
        return ids

    def replace_comment(self, page_id: str, text: str) -> None:
        for cid in self.own_comments(page_id):
            self.call("DELETE", f"/wiki/api/v2/footer-comments/{cid}")
            print(f"  이전 댓글 삭제 (ID: {cid})")
        content = f"{COMMENT_MARKER} {datetime.now():%Y-%m-%d %H:%M}\n{text}"
        body = ('<ac:structured-macro ac:name="code" ac:schema-version="1">'
                '<ac:parameter ac:name="linenumbers">false</ac:parameter>'
                f"<ac:plain-text-body><![CDATA[{content}]]></ac:plain-text-body></ac:structured-macro>")
        self.call("POST", "/wiki/api/v2/footer-comments",
                  {"pageId": page_id, "body": {"representation": "storage", "value": body}})
        print("  쉼표 형식 댓글을 달았습니다.")


# ── 실행 ─────────────────────────────────────────────────────

def report(a: dict[str, Any], current: list[str], projects_file: Path) -> tuple[list[str], list[str]]:
    print(f"\n페이지 키 {len(a['keys'])}개" + (f" (제목 'Keys {a['heading_count']}')" if a["heading_count"] else ""))
    if a["heading_count"] is not None and a["heading_count"] != len(a["keys"]):
        print(f"  ⚠ 제목의 개수({a['heading_count']})와 실제 키 개수({len(a['keys'])})가 다릅니다.")
    if a["duplicates"]:
        print(f"  ⚠ 중복 {len(a['duplicates'])}개: {', '.join(a['duplicates'])}")
    if a["bad"]:
        print(f"  ⚠ 키 형식이 아닌 줄 {len(a['bad'])}개 (건너뜀): {', '.join(a['bad'][:10])}")
    if a["history"]:
        print(f"\nHistory {len(a['history'])}건")
        for h in a["history"]:
            print(f"  {h['date'] or '-'}  {'제외' if h['action'] == 'exclude' else '추가'}: {', '.join(h['keys'])}")
    if a["excluded_but_listed"]:
        print(f"  ⚠ History 에서 제외됐는데 Keys 목록에 남아 있음 {len(a['excluded_but_listed'])}개: "
              + ", ".join(f"{k}({a['excluded_dates'][k]})" for k in a["excluded_but_listed"]))
    if a["included_but_missing"]:
        print(f"  ⚠ History 에서 추가됐는데 Keys 목록에 없음: {', '.join(a['included_but_missing'])}")
    if a["excluded_but_listed"] or a["included_but_missing"]:
        if a["final"] == a["keys"]:
            print("    → --ignore-history: Keys 목록을 그대로 씁니다.")
        else:
            print("    → History 대로 반영합니다. 페이지의 Keys 코드 블록·개수도 이 목록으로 갱신합니다.")
    elif a["history"]:
        print("  ✔ History 와 Keys 목록이 일치합니다.")

    added, removed = diff(current, a["final"])
    print(f"\n{projects_file.relative_to(env.ROOT) if projects_file.is_relative_to(env.ROOT) else projects_file}: "
          f"{len(current)}개 → {len(a['final'])}개  (추가 {len(added)}, 삭제 {len(removed)})")
    for k in added:
        print(f"  + {k}")
    for k in removed:
        print(f"  - {k}")
    if not added and not removed:
        print("  변경 없음")
    return added, removed


def main(argv: Sequence[str] | None = None, storage: str | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--page-id", default=PAGE_ID, help=f"원본 페이지 ID (기본 {PAGE_ID})")
    ap.add_argument("--projects-file", type=Path, default=env.PROJECTS_FILE)
    ap.add_argument("--ignore-history", action="store_true", help="History 를 반영하지 않고 Keys 목록 그대로 (권장 안 함)")
    ap.add_argument("--comment", action="store_true", help="페이지에 쉼표 형식 댓글 달기 (이 스크립트의 이전 댓글만 교체)")
    ap.add_argument("--no-page-update", action="store_true", help="페이지(Keys 코드 블록·제목 개수)는 고치지 않음")
    ap.add_argument("--dry-run", action="store_true", help="비교만 하고 파일·페이지·댓글을 바꾸지 않음")
    args = ap.parse_args(argv)
    interactive = argv is None and is_interactive()

    conf = None
    title, version = "", 0
    if storage is None:
        conf = Conf()
        print(f"페이지 읽는 중: {PAGE_URL if args.page_id == PAGE_ID else args.page_id}")
        try:
            storage, title, version = conf.page_storage(args.page_id)
        except Exception as exc:  # noqa: BLE001
            print(f"페이지 가져오기 실패: {exc}")
            return 2
        print(f"  '{title}' (버전 {version})")

    try:
        a = analyze(storage, not args.ignore_history)
    except ValueError as exc:
        print(f"[오류] {exc}")
        return 2
    current = env.read_list(args.projects_file)
    added, removed = report(a, current, args.projects_file)
    if not a["final"]:
        print("[오류] 키가 하나도 없습니다. projects 파일을 바꾸지 않습니다.")
        return 2

    page_changes = page_plan(storage, a["final"])
    print("\n페이지 갱신: " + ("; ".join(page_changes) if page_changes else "바꿀 것 없음 (개수·목록 일치)"))

    if interactive:
        args.dry_run = not confirm("projects 파일과 output 목록을 갱신할까요?",
                                   default=bool(added or removed or page_changes))
        if not args.dry_run:
            if page_changes and not args.no_page_update:
                args.no_page_update = not confirm("페이지의 Keys 코드 블록·개수도 갱신할까요?", default=True)
            args.comment = confirm("페이지에 쉼표 형식 댓글도 달까요?", default=False)
    if args.dry_run:
        print("\n미리보기만 했습니다 (파일·페이지·댓글 변경 없음).")
        return 0

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR / "wave2_jira_keys.txt").write_text("\n".join(a["final"]) + "\n", encoding="utf-8")
    (OUTPUT_DIR / "wave2_jira_keys_comma.txt").write_text(", ".join(a["final"]) + "\n", encoding="utf-8")
    if added or removed or not args.projects_file.is_file():
        args.projects_file.parent.mkdir(parents=True, exist_ok=True)
        args.projects_file.write_text("\n".join(a["final"]) + "\n", encoding="utf-8")
        print(f"\n{args.projects_file} 갱신: {len(a['final'])}개")
    print(f"목록 저장: {OUTPUT_DIR / 'wave2_jira_keys.txt'}, wave2_jira_keys_comma.txt")

    if page_changes and not args.no_page_update and conf is not None:
        try:
            new_version = conf.update_page(args.page_id, title, version, update_storage(storage, a["final"]),
                                           f"wave_2_jira_projects: Keys {len(a['final'])}")
            print(f"페이지 갱신: Keys {len(a['final'])} (버전 {version} → {new_version})  {PAGE_URL}")
        except Exception as exc:  # noqa: BLE001
            detail = exc.read().decode("utf-8", "replace")[:300] if hasattr(exc, "read") else ""
            print(f"페이지 갱신 실패: {exc} {detail}")
            if "409" in str(exc):
                print("  → 그 사이 누가 페이지를 고쳤습니다. 다시 실행해 주세요.")
            return 3

    if args.comment and conf is not None:
        try:
            conf.replace_comment(args.page_id, ", ".join(a["final"]))
        except Exception as exc:  # noqa: BLE001
            print(f"댓글 달기 실패: {exc}")
            return 3

    if interactive:
        opts = [("--ignore-history", None)] if args.ignore_history else []
        opts += [("--comment", None)] if args.comment else []
        opts += [("--no-page-update", None)] if args.no_page_update else []
        print("\n다음에는 이 명령으로 바로 실행할 수 있습니다:")
        print("  " + command_line("apps/wave/wave_2_jira_projects.py", opts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
