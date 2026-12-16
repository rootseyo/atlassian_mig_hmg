import base64
import csv
import html
import io
import json
import os
import re
import ssl
import urllib.error
import urllib.request
import uuid

import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(next(p for p in _Path(__file__).resolve().parents if (p / "env.py").is_file())))
import env as auth  # noqa: E402  (예전 auth.py → env.py)
from move_jira_projects_to_excluded import PAGE_ID

SOURCE_CSV_NAME = "Wave2_Jira_20261110.csv"
SOURCE_ATT_ID = "att24697864309"
TARGET_CSV_NAME = "Wave2_Jira_20261123.csv"


def build_auth_header():
    auth_str = f"{auth.EMAIL}:{auth.API_TOKEN}"
    encoded = base64.b64encode(auth_str.encode("utf-8")).decode("utf-8")
    return f"Basic {encoded}"


def fetch_wave2_table_keys(ctx, auth_header):
    """Fetch current project keys from the '| Wave 2' table on the Confluence page."""
    headers = {"Authorization": auth_header, "Content-Type": "application/json"}
    url = f"https://{auth.DOMAIN}/wiki/api/v2/pages/{PAGE_ID}?body-format=storage"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), context=ctx) as res:
        page_data = json.loads(res.read().decode("utf-8"))

    body = page_data["body"]["storage"]["value"]
    pos = body.find("| Wave 2")
    if pos == -1:
        raise ValueError("페이지 본문에서 '| Wave 2' 섹션을 찾을 수 없습니다.")
    t_start = body.find("<table", pos)
    t_end = body.find("</table>", t_start) + len("</table>")
    trs = re.findall(r"<tr\b[^>]*>.*?</tr>", body[t_start:t_end], re.DOTALL)

    keys = set()
    for tr in trs[1:]:
        tds = re.findall(r"<td\b[^>]*>(.*?)</td>", tr, re.DOTALL)
        if len(tds) >= 3:
            key = html.unescape(re.sub(r"<[^>]+>", "", tds[2])).strip()
            if key:
                keys.add(key)
    return keys


def download_source_csv(ctx, auth_header):
    url = f"https://{auth.DOMAIN}/wiki/rest/api/content/{PAGE_ID}/child/attachment/{SOURCE_ATT_ID}/download"
    req = urllib.request.Request(url, headers={"Authorization": auth_header})
    with urllib.request.urlopen(req, context=ctx) as res:
        return res.read()


def filter_csv_bytes(raw_bytes, valid_keys):
    has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
    text = raw_bytes.decode("utf-8-sig" if has_bom else "utf-8")

    reader = csv.reader(io.StringIO(text))
    header = next(reader)
    rows = list(reader)

    pkey_idx = header.index("pkey")
    kept_rows = []
    removed_keys = []
    for row in rows:
        pkey = row[pkey_idx].strip() if len(row) > pkey_idx else ""
        if pkey in valid_keys:
            kept_rows.append(row)
        else:
            removed_keys.append(pkey)

    out_buf = io.StringIO()
    writer = csv.writer(out_buf, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(kept_rows)
    out_bytes = out_buf.getvalue().encode("utf-8-sig" if has_bom else "utf-8")
    return out_bytes, len(rows), len(kept_rows), removed_keys


def upload_attachment(ctx, auth_header, filename, file_bytes):
    boundary = f"----WebKitFormBoundary{uuid.uuid4().hex}"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: text/csv\r\n\r\n"
    ).encode("utf-8") + file_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

    url = f"https://{auth.DOMAIN}/wiki/rest/api/content/{PAGE_ID}/child/attachment"
    headers = {
        "Authorization": auth_header,
        "X-Atlassian-Token": "nocheck",
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Content-Length": str(len(body)),
    }
    req = urllib.request.Request(url, data=body, headers=headers, method="PUT")
    try:
        with urllib.request.urlopen(req, context=ctx) as res:
            return json.loads(res.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"첨부파일 업로드 실패 (HTTP {e.code}): {err}") from e


def append_csv_to_page_body(ctx, auth_header, filename):
    headers = {
        "Authorization": auth_header,
        "Content-Type": "application/json",
    }
    get_url = f"https://{auth.DOMAIN}/wiki/api/v2/pages/{PAGE_ID}?body-format=storage"
    with urllib.request.urlopen(urllib.request.Request(get_url, headers=headers), context=ctx) as res:
        page_data = json.loads(res.read().decode("utf-8"))

    current_version = page_data["version"]["number"]
    current_title = page_data["title"]
    body = page_data["body"]["storage"]["value"]

    if filename in body:
        print(f"본문에 이미 '{filename}' 항목이 존재하여 본문 수정을 건너뜁니다.")
        return current_version

    anchor = f'ri:filename="{SOURCE_CSV_NAME}"'
    anchor_idx = body.find(anchor)
    if anchor_idx == -1:
        raise ValueError(f"본문에서 '{SOURCE_CSV_NAME}' 항목을 찾을 수 없습니다.")

    li_end_idx = body.find("</li>", anchor_idx)
    if li_end_idx == -1:
        raise ValueError("목록 항목 종료 태그(</li>)를 찾을 수 없습니다.")
    insert_pos = li_end_idx + len("</li>")

    macro_id = str(uuid.uuid4())
    local_id_li = uuid.uuid4().hex[:12]
    local_id_p = uuid.uuid4().hex[:12]
    local_id_macro = uuid.uuid4().hex[:12]
    new_li = (
        f'<li local-id="{local_id_li}">'
        f'<p local-id="{local_id_p}">'
        f'<ac:structured-macro ac:name="view-file" ac:schema-version="1" '
        f'ac:local-id="{local_id_macro}" ac:macro-id="{macro_id}">'
        f'<ac:parameter ac:name="name">'
        f'<ri:attachment ri:filename="{filename}" ri:version-at-save="1" />'
        f'</ac:parameter>'
        f'</ac:structured-macro></p></li>'
    )

    new_body = body[:insert_pos] + new_li + body[insert_pos:]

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
            "message": f"Attach {filename} and add to CSV list",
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
            resp = json.loads(res.read().decode("utf-8"))
            return resp["version"]["number"]
    except urllib.error.HTTPError as e:
        err = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"페이지 본문 업데이트 실패 (HTTP {e.code}): {err}") from e


def main():
    ctx = ssl._create_unverified_context()
    auth_header = build_auth_header()

    valid_keys = fetch_wave2_table_keys(ctx, auth_header)
    print(f"현재 Wave 2 테이블 프로젝트 수: {len(valid_keys)}개")

    raw_bytes = download_source_csv(ctx, auth_header)
    out_bytes, total_rows, kept_rows, removed_keys = filter_csv_bytes(raw_bytes, valid_keys)

    local_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), TARGET_CSV_NAME)
    with open(local_path, "wb") as f:
        f.write(out_bytes)
    print(
        f"CSV 생성 완료: {local_path} "
        f"(기존 {total_rows}행 -> 제외 {len(removed_keys)}행 -> 남은 {kept_rows}행)"
    )

    att_resp = upload_attachment(ctx, auth_header, TARGET_CSV_NAME, out_bytes)
    results = att_resp.get("results", [att_resp])
    att_id = results[0].get("id") if results else None
    print(f"Confluence 첨부 완료: {TARGET_CSV_NAME} (attachmentId: {att_id})")

    new_ver = append_csv_to_page_body(ctx, auth_header, TARGET_CSV_NAME)
    print(f"Confluence 페이지 본문 업데이트 완료 (새 버전: {new_ver})")


if __name__ == "__main__":
    main()
