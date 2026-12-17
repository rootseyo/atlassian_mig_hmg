#!/usr/bin/env python3
"""Confluence 페이지의 댓글을 콘솔에 출력하고 삭제하는 스크립트 (send_text.py 짝꿍).

사용법:
  ./receive_text.py                  # 기본 페이지 댓글 출력 후 모두 삭제
  ./receive_text.py --view-only      # 삭제하지 않고 조회만
  ./receive_text.py --raw            # 본문 텍스트만 출력 후 삭제 (파이프/리다이렉션용)
  ./receive_text.py --page-id 12345  # 커스텀 페이지 지정
"""

import argparse
import base64
import html
import json
import os
import re
import ssl
import sys
import urllib.request

# Windows CMD / PowerShell 한글 및 유니코드 인코딩 호환 처리
if sys.platform == "win32":
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# ================= 변수 설정 구역 =================
def _load_env():
    """repo의 env.py(루트 .env)가 있으면 사용하고, 없으면 근처 .env/env 파일을 읽습니다 (파일 하나만 복사해 실행해도 동작)."""
    from pathlib import Path
    here = Path(__file__).resolve()
    for p in here.parents:
        if (p / "env.py").is_file():
            import sys
            sys.path.insert(0, str(p))
            import env  # noqa: F401  (import 시 env 파일을 os.environ에 올림)
            return
    for p in [here.parent, *here.parents]:
        for name in (".env", "env"):
            f = p / name
            if f.is_file():
                for line in f.read_text(encoding="utf-8-sig").splitlines():
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        os.environ.setdefault(k.strip(), v.strip().strip("\"'"))
                return


_load_env()
try:  # 계정이 없으면 한 번 묻고 설정 파일에 저장할지 확인 (download.py 와 공용, 다음부터 묻지 않음)
    import download as _dl
    _dl.credentials()
except ImportError:
    pass
EMAIL = os.getenv("CONF_EMAIL") or os.getenv("CONFLUENCE_EMAIL")
API_TOKEN = (
    os.getenv("CONF_API_TOKEN")
    or os.getenv("CONFLUENCE_API_TOKEN")
)
DOMAIN = os.getenv("CONF_DOMAIN") or os.getenv("CONFLUENCE_DOMAIN") or "cloud-osci.atlassian.net"
if not EMAIL:
    EMAIL = input("Confluence 계정 이메일 (CONF_EMAIL): ").strip()
if not API_TOKEN:
    import getpass
    API_TOKEN = getpass.getpass("Confluence API 토큰 (CONF_API_TOKEN, 입력 내용은 표시되지 않음): ").strip()
DEFAULT_PAGE_ID = "24460984448"  # send_file.py / send_text.py와 동일한 기본 페이지 ID
# =================================================


def get_headers():
    auth_str = f"{EMAIL}:{API_TOKEN}"
    auth_encoded = base64.b64encode(auth_str.encode("utf-8")).decode("utf-8")
    return {
        "Authorization": f"Basic {auth_encoded}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def storage_to_plain(html_text: str) -> str:
    """Confluence storage XHTML을 원본 텍스트에 가깝게 복원합니다."""
    if not html_text:
        return ""
    # <pre>...</pre> 블록이면 내부 공백/줄바꿈을 그대로 유지
    m_pre = re.fullmatch(r"\s*<pre[^>]*>(.*)</pre>\s*", html_text, flags=re.S | re.I)
    if m_pre:
        return html.unescape(m_pre.group(1))

    text = re.sub(r"<br\s*/?>", "\n", html_text, flags=re.I)
    text = re.sub(r"</p>\s*<p[^>]*>", "\n", text, flags=re.I)
    text = re.sub(r"</p>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text).strip()


def fetch_comments(page_id: str) -> list:
    """페이지의 모든 footer 댓글을 페이지네이션 포함하여 조회합니다."""
    ssl_context = ssl._create_unverified_context()
    headers = get_headers()
    comments = []

    # 1. Confluence REST API v2
    next_url = f"https://{DOMAIN}/wiki/api/v2/pages/{page_id}/footer-comments?body-format=storage&limit=50"
    try:
        while next_url:
            req = urllib.request.Request(next_url, headers=headers)
            with urllib.request.urlopen(req, context=ssl_context, timeout=30) as res:
                data = json.loads(res.read().decode("utf-8"))
                for item in data.get("results", []):
                    body_html = item.get("body", {}).get("storage", {}).get("value", "")
                    comments.append({
                        "id": str(item.get("id", "")),
                        "created_at": item.get("createdAt", "N/A"),
                        "body_plain": storage_to_plain(body_html),
                        "body_html": body_html,
                    })
                next_link = data.get("_links", {}).get("next")
                if next_link:
                    next_url = next_link if next_link.startswith("http") else f"https://{DOMAIN}{next_link}"
                else:
                    next_url = None
        return comments
    except Exception:
        pass

    # 2. v1 API fallback
    url_v1 = f"https://{DOMAIN}/wiki/rest/api/content/{page_id}/child/comment?expand=body.storage,history&limit=100"
    req_v1 = urllib.request.Request(url_v1, headers=headers)
    with urllib.request.urlopen(req_v1, context=ssl_context, timeout=30) as res:
        data = json.loads(res.read().decode("utf-8"))
        for item in data.get("results", []):
            body_html = item.get("body", {}).get("storage", {}).get("value", "")
            comments.append({
                "id": str(item.get("id", "")),
                "created_at": item.get("history", {}).get("createdDate", "N/A"),
                "body_plain": storage_to_plain(body_html),
                "body_html": body_html,
            })
    return comments


def delete_comment(comment_id: str) -> bool:
    """댓글 단건 삭제 (v2 -> v1 fallback)."""
    ssl_context = ssl._create_unverified_context()
    headers = get_headers()

    for url in (
        f"https://{DOMAIN}/wiki/api/v2/footer-comments/{comment_id}",
        f"https://{DOMAIN}/wiki/rest/api/content/{comment_id}",
    ):
        req = urllib.request.Request(url, headers=headers, method="DELETE")
        try:
            with urllib.request.urlopen(req, context=ssl_context, timeout=30):
                return True
        except Exception:
            continue
    return False


def parse_args():
    parser = argparse.ArgumentParser(
        description="Confluence 페이지 댓글을 콘솔에 출력하고 삭제합니다."
    )
    parser.add_argument(
        "page_id",
        nargs="?",
        default=None,
        help=f"Confluence 페이지 ID (기본값: {DEFAULT_PAGE_ID})",
    )
    parser.add_argument(
        "-p", "--page-id",
        dest="page_id_opt",
        default=None,
        help=f"Confluence 페이지 ID 옵션 (기본값: {DEFAULT_PAGE_ID})",
    )
    parser.add_argument(
        "--view-only", "--keep",
        dest="view_only",
        action="store_true",
        help="댓글을 삭제하지 않고 출력만 수행",
    )
    parser.add_argument(
        "--raw",
        action="store_true",
        help="헤더/구분선 없이 댓글 본문 텍스트만 stdout으로 출력",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    page_id = args.page_id_opt or args.page_id or DEFAULT_PAGE_ID

    try:
        comments = fetch_comments(page_id)
    except Exception as e:
        print(f"오류: 댓글 조회 실패: {e}", file=sys.stderr)
        sys.exit(1)

    if not comments:
        if not args.raw:
            print(f"[{page_id}] 페이지에 수신할 댓글이 없습니다.")
        return

    if args.raw:
        for idx, c in enumerate(comments):
            if idx > 0:
                print("")
            print(c["body_plain"])
    else:
        print("=" * 70)
        print(f"[{page_id}] 페이지 수신 댓글 (총 {len(comments)}개)")
        print("=" * 70)
        for idx, c in enumerate(comments, 1):
            print(f"--- [댓글 #{idx}] ID: {c['id']} | 생성일시: {c['created_at']} ---")
            print(c["body_plain"])
            print("")
        print("=" * 70)

    if args.view_only:
        if not args.raw:
            print("--view-only 옵션이 지정되어 댓글을 삭제하지 않았습니다.")
        return

    deleted = 0
    for c in comments:
        if delete_comment(c["id"]):
            deleted += 1
        else:
            print(f"경고: 댓글 삭제 실패 (ID: {c['id']})", file=sys.stderr)

    if not args.raw:
        print(f"삭제 완료: {deleted}/{len(comments)}개 댓글 삭제됨")


if __name__ == "__main__":
    main()
