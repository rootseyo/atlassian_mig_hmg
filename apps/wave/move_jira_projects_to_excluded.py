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
TARGET_SECTION_KEYWORDS = ("제외 (내년 이관으로 변경)", "내년 이관으로 변경")

TARGET_KEYS = [
    "APCCSMO", "APITOOL", "APPTRACK", "AUTH", "AWSCCS", "C2DEV", "CALENDAR",
    "CAP", "CCDEV", "CCSAUTH", "CCSAUTHSPT", "CCSCONFIG", "CCSDP", "CCSGATEWAY",
    "CCSGCM", "CCSGOP", "CCSICTIF", "CCSIM", "CCSINFRA", "CCSISSUE", "CCSLMS",
    "CCSLOC", "CCSMD", "CCSMO", "CCSO11Y", "CCSOPDEV", "CCSOPS", "CCSOPSPART",
    "CCSPJTMNG", "CCSPORTAL", "CCSPRJMGT", "CCSQA", "CCSRTM", "CCSSERVER",
    "CCSSREWG", "CCSSUPPORT", "CCSVCRM", "CCSVLOPS", "CD", "CINEMODEV",
    "CINEMOOPS", "CM", "CNC", "CPX2", "CSAP", "CSAS", "CUS", "DCVOC", "DKC2G",
    "DPTHEME", "DVS", "EPG", "EVS2", "FCS2", "FDSEFS", "FRONTEND", "GASOPSISSU",
    "GCI", "GLOBALCM", "GOAGSPA", "GPSS", "GSPA", "GSPAISSUE", "HHSDEV",
    "ICCTRACK", "IDCCS", "INDCCS", "INFOCONTEN", "JPCCS", "KRNMS", "LAMP",
    "LMS2", "LSC", "MQTT", "NCCP", "PLS2", "PNCSVR", "RETS2", "RGC",
    "STR3AMING", "SVCHUB", "SVCHUBADM", "SVRTRACK", "TFS2", "TMO", "VNS",
    "WTS2", "CHNP", "CHNUPDATE", "CHTC", "HMTCPASS01", "CNCCU", "DEVCCCP",
]
TARGET_KEY_SET = set(TARGET_KEYS)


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


def find_row_project_key(tr_html):
    """Return matched project key from a <tr> row, or None if not in TARGET_KEY_SET."""
    tds = re.findall(r"<td\b[^>]*>(.*?)</td>", tr_html, re.DOTALL)
    if not tds:
        return None

    # Check 3rd column first (standard Jira project table layout), then all cells.
    if len(tds) >= 3:
        candidate = clean_cell_text(tds[2])
        if candidate in TARGET_KEY_SET:
            return candidate

    for td in tds:
        candidate = clean_cell_text(td)
        if candidate in TARGET_KEY_SET:
            return candidate

    return None


def find_destination_table_index(body_html, tables):
    """Find the index of the table immediately following the target exclusion heading."""
    heading_pos = -1
    for keyword in TARGET_SECTION_KEYWORDS:
        heading_pos = body_html.find(keyword)
        if heading_pos != -1:
            break

    if heading_pos == -1:
        raise ValueError(
            f"대상 섹션 제목을 찾을 수 없습니다: {TARGET_SECTION_KEYWORDS}"
        )

    for idx, (t_start, _, _) in enumerate(tables):
        if t_start > heading_pos:
            return idx

    raise ValueError("대상 섹션 제목 이후의 <table>을 찾을 수 없습니다.")


def adapt_row_to_dest_columns(tr_html, dest_col_count):
    """Adapt a <tr> row's <td> count to match the destination table column count."""
    td_matches = list(re.finditer(r"<td\b[^>]*>.*?</td>", tr_html, re.DOTALL))
    if len(td_matches) == dest_col_count:
        return tr_html
    if len(td_matches) == 10 and dest_col_count == 9:
        # Source table has an extra 'Last Updated' column at index 8; drop it.
        drop_match = td_matches[8]
        return tr_html[:drop_match.start()] + tr_html[drop_match.end():]
    return tr_html


def renumber_rows(rows):
    """Update <td class="numberingColumn">...</td> sequentially if present."""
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
        description="Confluence 페이지에서 지정된 Jira 프로젝트들을 '제외 (내년 이관으로 변경)' 테이블로 이동합니다."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="실제 페이지를 수정하지 않고 이동 대상만 확인합니다.",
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

    dest_idx = find_destination_table_index(body, tables)
    print(f"대상 테이블 인덱스: {dest_idx} (전체 테이블 수: {len(tables)})")

    dest_trs = extract_direct_trs(tables[dest_idx][2])
    dest_col_count = len(re.findall(r"<t[hd]\b[^>]*>.*?</t[hd]>", dest_trs[0][2], re.DOTALL))
    dest_existing_keys = set()
    for _, _, tr_html in dest_trs[1:]:
        k = find_row_project_key(tr_html)
        if k:
            dest_existing_keys.add(k)

    moved_rows = []
    moved_keys = []
    already_in_dest_keys = sorted(dest_existing_keys)
    table_replacements = {}

    for idx, (t_start, t_end, t_html) in enumerate(tables):
        if idx == dest_idx:
            continue

        trs = extract_direct_trs(t_html)
        if len(trs) <= 1:
            continue

        kept_rows = []
        removed_in_this_table = 0
        for _, _, tr_html in trs[1:]:
            matched_key = find_row_project_key(tr_html)
            if matched_key:
                removed_in_this_table += 1
                if matched_key not in dest_existing_keys and matched_key not in moved_keys:
                    moved_rows.append(adapt_row_to_dest_columns(tr_html, dest_col_count))
                    moved_keys.append(matched_key)
            else:
                kept_rows.append(tr_html)

        if removed_in_this_table > 0:
            table_replacements[idx] = rebuild_table_with_rows(t_html, trs, kept_rows)

    dest_data_rows = [tr_html for _, _, tr_html in dest_trs[1:]] + moved_rows
    table_replacements[dest_idx] = rebuild_table_with_rows(
        tables[dest_idx][2], dest_trs, dest_data_rows
    )

    found_keys = set(moved_keys) | dest_existing_keys
    not_found_keys = [k for k in TARGET_KEYS if k not in found_keys]

    print("-" * 60)
    print(f"요청 프로젝트 수      : {len(TARGET_KEYS)}개")
    print(f"이동 예정 프로젝트 수 : {len(moved_keys)}개")
    print(f"이미 제외 테이블에 있음: {len(already_in_dest_keys)}개")
    print(f"미발견 프로젝트 수    : {len(not_found_keys)}개")
    if moved_keys:
        print(f"이동 목록: {', '.join(moved_keys)}")
    if already_in_dest_keys:
        print(f"기존 존재: {', '.join(already_in_dest_keys)}")
    if not_found_keys:
        print(f"미발견 목록: {', '.join(not_found_keys)}")
    print("-" * 60)

    if not moved_rows:
        print("이동할 행이 없어 페이지 업데이트를 건너뜁니다.")
        return

    if args.dry_run:
        print("[DRY-RUN] 실제 Confluence 페이지 업데이트는 수행하지 않았습니다.")
        return

    # Apply table replacements from right to left so offsets stay valid.
    new_body = body
    for idx in sorted(table_replacements.keys(), reverse=True):
        t_start, t_end, _ = tables[idx]
        new_body = new_body[:t_start] + table_replacements[idx] + new_body[t_end:]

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
            "message": f"Move {len(moved_keys)} projects to '제외 (내년 이관으로 변경)'",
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
