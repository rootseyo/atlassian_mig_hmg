import argparse
import base64
import html
import json
import os
import re
import ssl
import urllib.error
import urllib.request

import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(next(p for p in _Path(__file__).resolve().parents if (p / "env.py").is_file())))
import env as auth  # noqa: E402  (예전 auth.py → env.py)

PAGE_ID = "24510726184"

MOVE_KEYS = [
    "CHNP",
    "CHNUPDATE",
    "CHTC",
    "HMTCPASS01",
    "CNCCU",
    "DEVCCCP",
]
MOVE_KEY_SET = set(MOVE_KEYS)


def build_headers():
    """Build Basic Auth headers from auth.py."""
    auth_str = f"{auth.EMAIL}:{auth.API_TOKEN}"
    encoded = base64.b64encode(auth_str.encode("utf-8")).decode("utf-8")
    return {
        "Authorization": f"Basic {encoded}",
        "Content-Type": "application/json",
    }


def find_top_level_tables(body_html):
    """Return list of (start_idx, end_idx, table_html) for top-level <table> blocks."""
    tables = []
    pos = 0
    depth = 0
    table_start = -1
    length = len(body_html)

    while pos < length:
        if body_html.startswith("<table", pos):
            if depth == 0:
                table_start = pos
            depth += 1
            pos += 6
        elif body_html.startswith("</table>", pos):
            depth -= 1
            pos += 8
            if depth == 0 and table_start != -1:
                tables.append((table_start, pos, body_html[table_start:pos]))
                table_start = -1
        else:
            pos += 1

    return tables


def extract_direct_trs(table_html):
    """Extract direct child <tr>...</tr> spans (start, end, html) at table depth 1."""
    trs = []
    pos = 0
    depth = 0
    tr_start = -1
    length = len(table_html)

    while pos < length:
        if table_html.startswith("<table", pos):
            depth += 1
            pos += 6
        elif table_html.startswith("</table>", pos):
            depth -= 1
            pos += 8
        elif table_html.startswith("<tr", pos) and depth == 1:
            tr_start = pos
            pos += 3
        elif table_html.startswith("</tr>", pos) and depth == 1 and tr_start != -1:
            end_pos = pos + 5
            trs.append((tr_start, end_pos, table_html[tr_start:end_pos]))
            tr_start = -1
            pos = end_pos
        else:
            pos += 1

    return trs


def clean_cell_text(cell_html):
    """Strip HTML tags and unescape entities from a cell."""
    text = re.sub(r"<[^>]+>", "", cell_html)
    return html.unescape(text).strip()


def find_row_project_key(tr_html, target_key_set):
    """Return matched project key from a <tr> row, or None if not in target_key_set."""
    tds = re.findall(r"<td\b[^>]*>(.*?)</td>", tr_html, re.DOTALL)
    if not tds:
        return None

    if len(tds) >= 3:
        candidate = clean_cell_text(tds[2])
        if candidate in target_key_set:
            return candidate

    for td in tds:
        candidate = clean_cell_text(td)
        if candidate in target_key_set:
            return candidate

    return None


def find_heading_and_table_index(body_html, tables, heading_pattern):
    """Find heading match and the index of the <table> immediately following it."""
    match = re.search(heading_pattern, body_html)
    if not match:
        raise ValueError(f"섹션 제목을 찾을 수 없습니다: {heading_pattern}")

    heading_pos = match.start()
    for idx, (t_start, _, _) in enumerate(tables):
        if t_start > heading_pos:
            return match, idx

    raise ValueError(f"섹션 제목 이후의 <table>을 찾을 수 없습니다: {heading_pattern}")


def adapt_row_to_dest_columns(tr_html, dest_col_count):
    """Adapt a 9- or 11-column row from '제외 (내년 이관으로 변경)' to the 10-column '제외' table."""
    td_matches = list(re.finditer(r"<td\b[^>]*>.*?</td>", tr_html, re.DOTALL))
    if len(td_matches) == dest_col_count:
        return tr_html
    if len(td_matches) == 9 and dest_col_count == 10:
        # Insert an empty 'user_count' cell at index 6 (after issue_count) to align with 10 columns.
        insert_pos = td_matches[6].start()
        return tr_html[:insert_pos] + "<td><p /></td>" + tr_html[insert_pos:]
    if len(td_matches) == 11 and dest_col_count == 10:
        # 11-col layout: [0..5]=base, [6]=mb, [7]=gb, [8]=last_updated, [9]=empty, [10]=empty
        # 10-col layout: [0..5]=base, [6]=user_count(empty), [7]=mb, [8]=gb, [9]=note(empty)
        tr_open = tr_html[: td_matches[0].start()]
        tr_close = tr_html[td_matches[-1].end() :]
        cells = [m.group(0) for m in td_matches]
        reordered = cells[:6] + ["<td><p /></td>", cells[6], cells[7], cells[9]]
        return tr_open + "".join(reordered) + tr_close
    return tr_html


def renumber_rows(rows):
    """Update <td class="numberingColumn">...</td> sequentially."""
    renumbered = []
    for idx, row in enumerate(rows, 1):
        updated = re.sub(
            r'(<td\b[^>]*class="[^"]*numberingColumn[^"]*"[^>]*>).*?(</td>)',
            rf"\g<1>{idx}\g<2>",
            row,
            count=1,
            flags=re.DOTALL,
        )
        renumbered.append(updated)
    return renumbered


def rebuild_table_with_rows(table_html, tr_spans, new_data_rows):
    """Rebuild a <table> replacing data <tr> rows while preserving header/colgroup."""
    if not tr_spans:
        raise ValueError("테이블에 <tr> 행이 없습니다.")

    header_end = tr_spans[0][1]
    last_tr_end = tr_spans[-1][1]

    prefix = table_html[:header_end]
    suffix = table_html[last_tr_end:]
    numbered_rows = renumber_rows(new_data_rows)
    rows_block = ("\n" + "\n".join(numbered_rows) + "\n") if numbered_rows else "\n"
    return prefix + rows_block + suffix


def update_heading_count(body_html, heading_pattern, new_count):
    """Update the '- N건' count inside a section heading."""
    def _repl(m):
        return re.sub(r"-\s*\d+\s*건", f"- {new_count}건", m.group(0), count=1)

    updated, count = re.subn(heading_pattern, _repl, body_html, count=1)
    if count == 0:
        raise ValueError(f"건수 업데이트 대상 제목을 찾을 수 없습니다: {heading_pattern}")
    return updated


def update_history_li(li_html, keys_to_remove, added_keys, is_fallback=False):
    """Remove keys_to_remove from the 2026-11-23 '제외 (내년 이관으로 변경)' <li> and append a new '이관 제외' <li>."""
    def _remove_from_code_or_text(segment):
        tokens = [t.strip() for t in segment.split(",") if t.strip()]
        remaining = [t for t in tokens if t not in keys_to_remove]
        return ", ".join(remaining), len(tokens) - len(remaining), len(remaining)

    removed_count = 0
    remaining_count = None

    code_match = re.search(r"(<code\b[^>]*>)(.*?)(</code>)", li_html, re.DOTALL)
    if code_match:
        new_inner, removed_count, remaining_count = _remove_from_code_or_text(code_match.group(2))
        updated_li = (
            li_html[:code_match.start(2)]
            + new_inner
            + li_html[code_match.end(2):]
        )
    else:
        arrow_match = re.search(r"((?:&rarr;|→)\s*)(.+?)(</p></li>)", li_html, re.DOTALL)
        if not arrow_match:
            return li_html, False
        new_inner, removed_count, remaining_count = _remove_from_code_or_text(arrow_match.group(2))
        updated_li = (
            li_html[:arrow_match.start(2)]
            + new_inner
            + li_html[arrow_match.end(2):]
        )

    if removed_count == 0 or remaining_count is None:
        return li_html, False

    updated_li = re.sub(
        r"(프로젝트\s*)\d+(\s*개)",
        rf"\g<1>{remaining_count}\g<2>",
        updated_li,
        count=1,
    )

    time_tag = (
        '<time datetime="2026-11-23" class="date-past">2026. 11. 23.</time>'
        if is_fallback
        else '<time datetime="2026-11-23" />'
    )
    keys_str = ", ".join(added_keys)
    new_li = (
        f'<li><p>{time_tag} 프로젝트 {len(added_keys)}개 이관 제외 '
        f"&rarr; <code>{keys_str}</code></p></li>"
    )
    return updated_li + new_li, True


def update_history_panel(body_html, keys_to_remove, added_keys):
    """Update the 2026-11-23 entry in '대상 리스트 변경 히스토리' (both adf-content and adf-fallback)."""
    li_pattern = re.compile(r"<li\b[^>]*>.*?</li>", re.DOTALL)
    updated_count = 0

    def _replace_li(match):
        nonlocal updated_count
        li_html = match.group(0)
        is_target_date = ("2026-11-23" in li_html) or ("2026년 11월 23일" in li_html) or ("2026. 11. 23." in li_html)
        if not is_target_date or "내년 이관으로 변경" not in li_html:
            return li_html

        # Detect fallback section by checking if <time ... class="date-past"> is used.
        is_fallback = 'class="date-past"' in li_html or "2026. 11. 23." in li_html
        new_li, changed = update_history_li(li_html, keys_to_remove, added_keys, is_fallback=is_fallback)
        if changed:
            updated_count += 1
        return new_li

    new_body = li_pattern.sub(_replace_li, body_html)
    return new_body, updated_count


def save_backup(page_data, version):
    """Save a backup JSON of the current page before updating."""
    script_dir = os.path.dirname(os.path.abspath(__file__))
    backup_dir = os.path.join(script_dir, "backup_confluence")
    os.makedirs(backup_dir, exist_ok=True)
    backup_path = os.path.join(backup_dir, f"page_{PAGE_ID}_v{version}.json")
    with open(backup_path, "w", encoding="utf-8") as f:
        json.dump(page_data, f, ensure_ascii=False, indent=2)
    return backup_path


def main():
    parser = argparse.ArgumentParser(
        description="Confluence 페이지에서 지정된 6개 프로젝트를 '제외 (내년 이관으로 변경)'에서 '제외' 테이블로 이동하고 히스토리를 수정합니다."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="실제 페이지를 수정하지 않고 변경 예정 내용만 확인합니다.",
    )
    args = parser.parse_args()

    ctx = ssl._create_unverified_context()
    headers = build_headers()

    get_url = f"https://{auth.DOMAIN}/wiki/api/v2/pages/{PAGE_ID}?body-format=storage"
    req_get = urllib.request.Request(get_url, headers=headers)
    with urllib.request.urlopen(req_get, context=ctx) as res:
        page_data = json.loads(res.read().decode("utf-8"))

    current_version = page_data.get("version", {}).get("number", 1)
    current_title = page_data.get("title", "")
    body = page_data.get("body", {}).get("storage", {}).get("value", "")

    print(f"페이지 제목: {current_title} (ID: {PAGE_ID}, 버전: {current_version})")

    backup_path = save_backup(page_data, current_version)
    print(f"백업 저장 완료: {backup_path}")

    tables = find_top_level_tables(body)
    if not tables:
        raise ValueError("페이지 본문에서 테이블을 찾을 수 없습니다.")

    src_heading_pat = r"<h[1-6][^>]*>[^<]*\|\s*제외\s*\(내년 이관으로 변경\)\s*-\s*\d+\s*건[^<]*</h[1-6]>"
    dest_heading_pat = r"<h[1-6][^>]*>[^<]*\|\s*제외\s*-\s*\d+\s*건[^<]*</h[1-6]>"

    _, src_idx = find_heading_and_table_index(body, tables, src_heading_pat)
    _, dest_idx = find_heading_and_table_index(body, tables, dest_heading_pat)

    src_trs = extract_direct_trs(tables[src_idx][2])
    dest_trs = extract_direct_trs(tables[dest_idx][2])
    dest_col_count = len(re.findall(r"<t[hd]\b[^>]*>.*?</t[hd]>", dest_trs[0][2], re.DOTALL))

    dest_existing_keys = set()
    for _, _, tr_html in dest_trs[1:]:
        k = find_row_project_key(tr_html, MOVE_KEY_SET)
        if k:
            dest_existing_keys.add(k)

    src_kept_rows = []
    moved_rows = []
    moved_keys = []

    for _, _, tr_html in src_trs[1:]:
        matched_key = find_row_project_key(tr_html, MOVE_KEY_SET)
        if matched_key:
            if matched_key not in dest_existing_keys and matched_key not in moved_keys:
                moved_rows.append(adapt_row_to_dest_columns(tr_html, dest_col_count))
                moved_keys.append(matched_key)
        else:
            src_kept_rows.append(tr_html)

    new_dest_rows = [tr_html for _, _, tr_html in dest_trs[1:]] + moved_rows
    not_found_keys = [k for k in MOVE_KEYS if k not in moved_keys and k not in dest_existing_keys]

    print("-" * 60)
    print(f"이동 대상 키 ({len(MOVE_KEYS)}개)  : {', '.join(MOVE_KEYS)}")
    print(f"이동 예정 키 ({len(moved_keys)}개)  : {', '.join(moved_keys) if moved_keys else '없음'}")
    if dest_existing_keys:
        print(f"이미 제외 테이블에 있음 : {', '.join(sorted(dest_existing_keys))}")
    if not_found_keys:
        print(f"미발견 키              : {', '.join(not_found_keys)}")
    print(f"'제외 (내년 이관으로 변경)' 행 수: {len(src_trs) - 1} -> {len(src_kept_rows)}")
    print(f"'제외' 테이블 행 수               : {len(dest_trs) - 1} -> {len(new_dest_rows)}")
    print("-" * 60)

    table_replacements = {}
    if moved_rows:
        table_replacements[src_idx] = rebuild_table_with_rows(
            tables[src_idx][2], src_trs, src_kept_rows
        )
        table_replacements[dest_idx] = rebuild_table_with_rows(
            tables[dest_idx][2], dest_trs, new_dest_rows
        )

    new_body = body
    for idx in sorted(table_replacements.keys(), reverse=True):
        t_start, t_end, _ = tables[idx]
        new_body = new_body[:t_start] + table_replacements[idx] + new_body[t_end:]

    if moved_rows:
        new_body = update_heading_count(new_body, src_heading_pat, len(src_kept_rows))
        new_body = update_heading_count(new_body, dest_heading_pat, len(new_dest_rows))

    keys_for_history = moved_keys if moved_keys else MOVE_KEYS
    new_body, history_updates = update_history_panel(new_body, set(keys_for_history), keys_for_history)
    print(f"히스토리 패널 업데이트 블록 수: {history_updates}개")

    if not moved_rows and history_updates == 0:
        print("변경 사항이 없어 페이지 업데이트를 건너뜁니다.")
        return

    if args.dry_run:
        print("[DRY-RUN] 실제 Confluence 페이지 업데이트는 수행하지 않았습니다.")
        return

    put_url = f"https://{auth.DOMAIN}/wiki/api/v2/pages/{PAGE_ID}"
    payload = {
        "id": PAGE_ID,
        "status": "current",
        "title": current_title,
        "body": {
            "representation": "storage",
            "value": new_body,
        },
        "version": {
            "number": current_version + 1,
            "message": f"Move {len(keys_for_history)} projects from '내년 이관' to '제외' and update history",
        },
    }

    req_put = urllib.request.Request(
        put_url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="PUT",
    )

    try:
        with urllib.request.urlopen(req_put, context=ctx) as res:
            resp_data = json.loads(res.read().decode("utf-8"))
            new_ver = resp_data.get("version", {}).get("number")
            print(f"Confluence 페이지 업데이트 완료 (새 버전: {new_ver})")
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"페이지 업데이트 실패 (HTTP {e.code}): {err_body}") from e


if __name__ == "__main__":
    main()
