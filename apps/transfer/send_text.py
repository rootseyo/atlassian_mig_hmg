#!/usr/bin/env python3
"""Confluence 페이지에 텍스트를 댓글(Footer Comment)로 전송하는 스크립트.

사용법:
  ./send_text.py "전송할 메시지"
  ./send_text.py -f result.txt
  echo "파이프 입력" | ./send_text.py
  ./send_text.py "메시지" --page-id 12345678
"""

import argparse
import base64
import html
import json
import os
import ssl
import sys
import urllib.error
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
DEFAULT_PAGE_ID = "24460984448"  # send_file.py와 동일한 기본 Confluence 페이지 ID
# =================================================


def get_headers():
    auth_str = f"{EMAIL}:{API_TOKEN}"
    auth_encoded = base64.b64encode(auth_str.encode("utf-8")).decode("utf-8")
    return {
        "Authorization": f"Basic {auth_encoded}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def text_to_storage_html(text: str) -> str:
    """줄바꿈·공백·특수문자를 보존하도록 Confluence storage XHTML로 변환합니다."""
    escaped = html.escape(text, quote=False)
    if "\n" in text or "  " in text:
        return f"<pre>{escaped}</pre>"
    return f"<p>{escaped}</p>"


def post_comment(text: str, page_id: str) -> dict:
    ssl_context = ssl._create_unverified_context()
    headers = get_headers()
    storage_value = text_to_storage_html(text)

    # 1. Confluence REST API v2 footer-comments
    url_v2 = f"https://{DOMAIN}/wiki/api/v2/footer-comments"
    payload_v2 = {
        "pageId": str(page_id),
        "body": {
            "representation": "storage",
            "value": storage_value,
        },
    }
    req_v2 = urllib.request.Request(
        url_v2,
        data=json.dumps(payload_v2).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req_v2, context=ssl_context, timeout=30) as res:
            return json.loads(res.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        v2_err = e.read().decode("utf-8", errors="replace")
        # 2. v1 API fallback
        url_v1 = f"https://{DOMAIN}/wiki/rest/api/content"
        payload_v1 = {
            "type": "comment",
            "container": {"id": str(page_id), "type": "page"},
            "body": {
                "storage": {
                    "value": storage_value,
                    "representation": "storage",
                }
            },
        }
        req_v1 = urllib.request.Request(
            url_v1,
            data=json.dumps(payload_v1).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req_v1, context=ssl_context, timeout=30) as res:
                return json.loads(res.read().decode("utf-8"))
        except Exception as e2:
            v1_err = e2.read().decode("utf-8", errors="replace") if hasattr(e2, "read") else str(e2)
            raise RuntimeError(f"댓글 등록 실패 (v2: HTTP {e.code} {v2_err[:200]} | v1: {v1_err[:200]})") from None


def parse_args():
    parser = argparse.ArgumentParser(
        description="Confluence 페이지에 텍스트를 댓글로 추가합니다 (send_file.py와 동일 페이지)."
    )
    parser.add_argument(
        "text",
        nargs="*",
        help="전송할 텍스트 (생략 시 표준입력(stdin)에서 읽음)",
    )
    parser.add_argument(
        "-f", "--file",
        dest="file_path",
        default=None,
        help="텍스트를 읽어올 파일 경로",
    )
    parser.add_argument(
        "-p", "--page-id",
        default=DEFAULT_PAGE_ID,
        help=f"Confluence 페이지 ID (기본값: {DEFAULT_PAGE_ID})",
    )
    return parser.parse_args()


def main():
    args = parse_args()

    if args.file_path:
        if not os.path.isfile(args.file_path):
            print(f"오류: 파일을 찾을 수 없습니다: {args.file_path}", file=sys.stderr)
            sys.exit(1)
        with open(args.file_path, "r", encoding="utf-8-sig", errors="replace") as f:
            content = f.read()
    elif args.text:
        content = " ".join(args.text)
    elif not sys.stdin.isatty():
        content = sys.stdin.read()
    else:
        print("사용법: ./send_text.py \"전송할 메시지\" [--page-id <페이지ID>]", file=sys.stderr)
        print("        ./send_text.py -f <파일경로>", file=sys.stderr)
        print("        echo \"메시지\" | ./send_text.py", file=sys.stderr)
        sys.exit(1)

    if not content.strip():
        print("오류: 전송할 텍스트가 비어 있습니다.", file=sys.stderr)
        sys.exit(1)

    print(f"[{args.page_id}] 페이지에 댓글 전송 중 ({len(content)}자)...")
    try:
        res = post_comment(content, args.page_id)
        comment_id = res.get("id", "N/A")
        print("========================================")
        print("Confluence 댓글 전송 성공!")
        print(f"- 페이지 ID: {args.page_id}")
        print(f"- 댓글 ID: {comment_id}")
        print(f"- 길이: {len(content)}자")
        print("========================================")
    except Exception as e:
        print(f"Confluence 댓글 전송 실패: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
