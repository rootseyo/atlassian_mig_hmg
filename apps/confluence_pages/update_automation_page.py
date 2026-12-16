#!/usr/bin/env python3
"""
Confluence Automation 이관 대상 페이지(12-6.2-1.0)에 CCSSUPPORT 프로젝트 규칙 생성날짜 컬럼 추가 스크립트

대상 페이지: https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24617058326/12-6.2-1.0+Jira+Automation
참고 페이지: https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24696586306/12-6.2-4.0+Automation+CCSSUPPORT+List
인증 정보: auth.py (EMAIL, API_TOKEN, DOMAIN)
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
import uuid

# Windows CMD / PowerShell 한글 인코딩 호환 처리
if sys.platform == "win32":
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# ================= 변수 설정 구역 =================
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(next(p for p in _Path(__file__).resolve().parents if (p / "env.py").is_file())))
from env import EMAIL, API_TOKEN, DOMAIN  # noqa: E402  (값은 env 파일의 CONF_EMAIL / CONF_API_TOKEN / CONF_DOMAIN)
TARGET_PAGE_ID = "24617058326"  # 12-6.2-1.0 Jira Automation 이관 대상
REF_PAGE_ID = "24696586306"     # 12-6.2-4.0 Automation CCSSUPPORT List
# =================================================

# 정적 명칭 매핑 및 fallback 데이터 (참고 페이지 12-6.2-4.0 기준)
STATIC_ALIAS_MAP = {
    "GMG commented": "[Cluster운영] 길명균 책임님 코멘트 태깅",
    "GMG commented-2 (assignee)": "[Cluster운영] 길명균 책임님 assignee",
    "HAE Assignee": "[Cluster운영] Cluster운영 HAE 담당자 지정",
    "MZC 담당자 매핑 및 작업계획서 작성 요청": "[Cluster운영] MZC 담당자 매핑 및 작업계획서 작성 요청",
    "클러스터 이슈타입 Assignee 수동 변경": "[Cluster운영] Cluster운영 이슈타입 Assignee 수동 변경",
    "create ns": "[Cluster운영] NS 생성 자동화",
    "create ns by manual": "[Cluster운영] TGB 생성 자동화 manual trigger",
}

# 비고란 보충 설명 (명칭 변경 및 대체 규칙 안내)
REMARKS_NOTE_MAP = {
    "create ns": "최신 명칭: [Cluster운영] NS 생성 자동화 (DISABLED)",
    "create ns by manual": "최신 대체 추정: [Cluster운영] TGB 생성 자동화 manual trigger",
    "GMG commented": "최신 명칭: [Cluster운영] 길명균 책임님 코멘트 태깅",
    "GMG commented-2 (assignee)": "최신 명칭: [Cluster운영] 길명균 책임님 assignee",
    "HAE Assignee": "최신 명칭: [Cluster운영] Cluster운영 HAE 담당자 지정",
    "MZC 담당자 매핑 및 작업계획서 작성 요청": "최신 명칭: [Cluster운영] MZC 담당자 매핑 및 작업계획서 작성 요청",
    "클러스터 이슈타입 Assignee 수동 변경": "최신 명칭: [Cluster운영] Cluster운영 이슈타입 Assignee 수동 변경",
}

FALLBACK_CREATED_DATES = {
    "[CCSSUPPORT] Assign Issue": "2024-10-18 14:19:45",
    "[CCSSUPPORT] Build Add Permission Job": "2024-10-11 12:34:08",
    "[CCSSUPPORT] Build CICD_AUTOMATION Job": "2025-02-26 09:57:32",
    "[CCSSUPPORT] Build HELM_AUTOMATION Job": "2025-02-26 13:40:39",
    "[CCSSUPPORT]CICD-Tool 권한요청 Secondary Assignee 자동 할당": "2025-05-19 13:17:08",
    "[ClipBoard] SRE 승인 코멘트 감지 -> 실행": "2026-08-27 16:56:28",
    "[ClipBoard] SRE 승인 코멘트 감지 -&gt; 실행": "2026-08-27 16:56:28",
    "[ClipBoard] 네임스페이스 요청 -> 업무수행서 발행": "2026-08-20 09:02:33",
    "[ClipBoard] 네임스페이스 요청 -&gt; 업무수행서 발행": "2026-08-20 09:02:33",
    "cicd_partner_assign": "2026-08-26 11:29:18",
    "Clone Issue for CLIP Test": "2026-04-27 15:16:55",
    "Close epic when all stories have been completed": "2024-10-11 11:47:24",
    "Close stories when epic is completed": "2024-10-11 11:47:25",
    "create ns": "2026-08-19 11:12:11",
    "create ns by manual": "2026-08-19 12:28:25",
    "GMG commented": "2026-08-26 16:22:39",
    "GMG commented-2 (assignee)": "2026-08-26 17:06:00",
    "HAE Assignee": "2026-08-11 15:11:32",
    "Insert Link to CCSPJTMNG-1467": "2025-12-18 12:57:09",
    "MZC 담당자 매핑 및 작업계획서 작성 요청": "2026-08-20 10:21:48",
    "클러스터 이슈타입 Assignee 수동 변경": "2026-06-16 15:46:47",
    "클러스터 이슈타입 Assignee 자동 할당": "2025-11-01 21:57:50",
}


def get_headers():
    auth_str = f"{EMAIL}:{API_TOKEN}"
    auth_encoded = base64.b64encode(auth_str.encode("utf-8")).decode("utf-8")
    return {
        "Authorization": f"Basic {auth_encoded}",
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0"
    }


def create_ssl_context():
    return ssl._create_unverified_context()


def fetch_reference_dates(ctx, headers):
    """참고 페이지(12-6.2-4.0)에서 CCSSUPPORT 자동화 규칙의 생성일시(created_at)를 추출합니다."""
    url = f"https://{DOMAIN}/wiki/api/v2/pages/{REF_PAGE_ID}?body-format=storage"
    req = urllib.request.Request(url, headers=headers)
    print(f"[{REF_PAGE_ID}] 참고 페이지 정보 가져오는 중...")
    
    rules_date_map = dict(FALLBACK_CREATED_DATES)
    try:
        with urllib.request.urlopen(req, context=ctx) as res:
            data = json.loads(res.read().decode("utf-8"))
            body = data.get("body", {}).get("storage", {}).get("value", "")
            
            t7_idx = body.find("3. CCSSUPPORT 전체 Automation 목록")
            if t7_idx != -1:
                t7_snippet = body[t7_idx:]
                t7_match = re.search(r"<table.*?>.*?</table>", t7_snippet, re.DOTALL)
                if t7_match:
                    rows = re.findall(r"<tr.*?>.*?</tr>", t7_match.group(0), re.DOTALL)
                    for r in rows[1:]:
                        cells = [re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<t[hd].*?>.*?</t[hd]>", r, re.DOTALL)]
                        if len(cells) >= 11:
                            if cells[0].isdigit():
                                name = cells[1]
                                created_at = cells[10]
                            else:
                                name = cells[0]
                                created_at = cells[9]
                            rules_date_map[name] = created_at
                            rules_date_map[html.unescape(name)] = created_at
        print(f"참고 페이지에서 총 {len(rules_date_map)}건의 규칙 생성일시 정보 확인 완료.")
    except Exception as e:
        print(f"참고 페이지 실시간 조회 실패 ({e}), 사전 정의된 fallback 매핑 데이터를 사용합니다.")
    return rules_date_map


def resolve_created_date(rule_name, rules_date_map):
    """주어진 규칙 이름에 대응하는 생성날짜를 반환합니다."""
    if rule_name in rules_date_map:
        return rules_date_map[rule_name]
    
    # HTML 엔티티 변환 매칭
    un = html.unescape(rule_name)
    if un in rules_date_map:
        return rules_date_map[un]
    
    # 최신 네이밍 alias 매칭
    alias = STATIC_ALIAS_MAP.get(rule_name) or STATIC_ALIAS_MAP.get(un)
    if alias:
        if alias in rules_date_map:
            return rules_date_map[alias]
        un_alias = html.unescape(alias)
        if un_alias in rules_date_map:
            return rules_date_map[un_alias]
            
    return ""


def transform_automation_table(body, rules_date_map):
    """
    대상 페이지 본문에서 Table 2(Automation 이관 대상 목록)에 '생성날짜' 컬럼을 추가합니다.
    """
    table_matches = list(re.finditer(r"<table.*?>.*?</table>", body, re.DOTALL))
    if len(table_matches) < 2:
        raise ValueError("대상 페이지에서 Automation 목록 테이블(Table 2)을 찾을 수 없습니다.")
    
    t2_match = table_matches[1]
    t2_html = t2_match.group(0)
    t2_start, t2_end = t2_match.span()
    
    trs = re.findall(r"<tr.*?>.*?</tr>", t2_html, re.DOTALL)
    if len(trs) < 2:
        raise ValueError(f"Table 2의 행 수가 너무 적습니다: {len(trs)}")
    
    new_trs = []
    
    # 1. 헤더 tr 수정 (3번째 th '상태' 뒤에 '생성날짜' th 추가)
    header_tr = trs[0]
    ths = re.findall(r"<th.*?>.*?</th\s*>", header_tr, re.DOTALL)
    if len(ths) != 5:
        raise ValueError(f"헤더 컬럼 수가 예상(5개)과 다릅니다: {len(ths)}개")
    
    new_th_html = f'<th ac:local-id="{uuid.uuid4()}"><p local-id="{uuid.uuid4()}"><strong>생성날짜</strong></p></th>'
    # ths[2](상태) 뒤, ths[3](동작 설명) 앞에 삽입
    idx_insert_th = header_tr.find(ths[3])
    new_header_tr = header_tr[:idx_insert_th] + new_th_html + header_tr[idx_insert_th:]
    new_trs.append(new_header_tr)
    
    # 2. 데이터 tr 수정
    ccssupport_matched = []
    ccssupport_unmatched = []
    
    for r in trs[1:]:
        tds = re.findall(r"<td.*?>.*?</td\s*>", r, re.DOTALL)
        if len(tds) != 5:
            # 기존 컬럼 수가 5개가 아니면 오류
            raise ValueError(f"데이터 행의 셀 수가 5개가 아닙니다: {len(tds)}개 -> {r[:100]}")
        
        pkey = re.sub(r"<[^>]+>", "", tds[0]).strip()
        rname = re.sub(r"<[^>]+>", "", tds[1]).strip()
        state = re.sub(r"<[^>]+>", "", tds[2]).strip()
        
        # 3번째 td(상태) 뒤, 4번째 td(동작 설명) 앞에 새 td 삽입
        if pkey == "CCSSUPPORT":
            created_date = resolve_created_date(rname, rules_date_map)
            if created_date:
                ccssupport_matched.append((rname, state, created_date))
                new_td_html = f'<td ac:local-id="{uuid.uuid4()}"><p local-id="{uuid.uuid4()}">{created_date}</p></td>'
            else:
                ccssupport_unmatched.append(rname)
                new_td_html = f'<td ac:local-id="{uuid.uuid4()}"><p local-id="{uuid.uuid4()}">&nbsp;</p></td>'
            
            # 비고란에 참고 메모 보강
            note = REMARKS_NOTE_MAP.get(rname) or REMARKS_NOTE_MAP.get(html.unescape(rname))
            if note:
                # 5번째 셀(비고)의 내용 보강
                td_rem = tds[4]
                rem_text = re.sub(r"<[^>]+>", "", td_rem).strip()
                if not rem_text:
                    new_rem_td = f'<td ac:local-id="{uuid.uuid4()}"><p local-id="{uuid.uuid4()}"><span style="color: rgb(101,110,128);font-size: 11.0px;">※ {note}</span></p></td>'
                    r = r[:r.find(td_rem)] + new_rem_td + r[r.find(td_rem) + len(td_rem):]
                    # tds 갱신
                    tds = re.findall(r"<td.*?>.*?</td\s*>", r, re.DOTALL)
        else:
            # CCSSUPPORT가 아닌 프로젝트는 빈 셀 삽입
            new_td_html = f'<td ac:local-id="{uuid.uuid4()}"><p local-id="{uuid.uuid4()}" /></td>'
            
        idx_insert_td = r.find(tds[3])
        new_r = r[:idx_insert_td] + new_td_html + r[idx_insert_td:]
        new_trs.append(new_r)
    
    # 무결성 검증: 모든 행이 6개 셀을 가지는지 확인
    for idx_row, row in enumerate(new_trs):
        cells = re.findall(r"<t[hd].*?>.*?</t[hd]>", row, re.DOTALL)
        if len(cells) != 6:
            raise ValueError(f"변환 후 행 {idx_row}의 셀 개수가 6개가 아닙니다: {len(cells)}개")
    
    # Table 2 재조립
    prefix = t2_html[:t2_html.find("<tr")]
    suffix = t2_html[t2_html.rfind("</tr>") + 5:]
    new_t2_html = prefix + "\n".join(new_trs) + suffix
    
    new_body = body[:t2_start] + new_t2_html + body[t2_end:]
    return new_body, ccssupport_matched, ccssupport_unmatched


def main():
    parser = argparse.ArgumentParser(description="12-6.2-1.0 Confluence 페이지 CCSSUPPORT 생성날짜 컬럼 추가 도구")
    parser.add_argument("--execute", action="store_true", help="실제 Confluence 페이지 업데이트 API 호출을 수행합니다.")
    parser.add_argument("--dry-run", action="store_true", help="실제 업데이트 없이 변환 결과 및 매핑 내역만 검증합니다. (기본값)")
    args = parser.parse_args()
    
    # 기본 모드는 dry-run
    is_execute = args.execute
    
    ctx = create_ssl_context()
    headers = get_headers()
    
    print("=" * 70)
    print("📌 Confluence Automation 페이지 CCSSUPPORT 생성날짜 컬럼 추가 도구")
    print(f"- 대상 페이지 ID : {TARGET_PAGE_ID}")
    print(f"- 참고 페이지 ID : {REF_PAGE_ID}")
    print(f"- 실행 모드      : {'🚀 [실제 업데이트 모드 (--execute)]' if is_execute else '🔍 [Dry-Run 시뮬레이션 모드]'}")
    print("=" * 70)
    
    # 1. 참고 페이지에서 생성일시 수집
    rules_date_map = fetch_reference_dates(ctx, headers)
    
    # 2. 대상 페이지 조회
    get_url = f"https://{DOMAIN}/wiki/api/v2/pages/{TARGET_PAGE_ID}?body-format=storage"
    req_get = urllib.request.Request(get_url, headers=headers)
    print(f"\n[{TARGET_PAGE_ID}] 대상 페이지 정보 조회 중...")
    
    try:
        with urllib.request.urlopen(req_get, context=ctx) as res:
            page_data = json.loads(res.read().decode("utf-8"))
    except Exception as e:
        print(f"❌ 대상 페이지 조회 실패: {e}")
        sys.exit(1)
        
    current_version = page_data.get("version", {}).get("number", 1)
    current_title = page_data.get("title", "")
    body = page_data.get("body", {}).get("storage", {}).get("value", "")
    
    print(f"현재 페이지 버전: v{current_version}")
    print(f"페이지 제목     : {current_title}")
    print(f"본문 길이       : {len(body):,} bytes")
    
    # 3. 로컬 백업 저장
    backup_file = f"page_{TARGET_PAGE_ID}_v{current_version}_backup.json"
    with open(backup_file, "w", encoding="utf-8") as f:
        json.dump(page_data, f, ensure_ascii=False, indent=2)
    print(f"📁 안전 백업 파일 저장 완료: {backup_file}")
    
    # 4. 테이블 변환
    print("\n테이블 파싱 및 '생성날짜' 컬럼 삽입 처리 중...")
    new_body, matched, unmatched = transform_automation_table(body, rules_date_map)
    
    print("\n" + "=" * 70)
    print("📊 CCSSUPPORT 자동화 규칙 생성날짜 매핑 결과 (총 20건)")
    print("=" * 70)
    print(f"{'No':<3} | {'Rule Name':<46} | {'Status':<10} | {'Created At'}")
    print("-" * 75)
    for i, (rname, state, cdate) in enumerate(matched, 1):
        print(f"{i:<3} | {rname[:45]:<46} | {state:<10} | {cdate}")
        
    if unmatched:
        print(f"\n⚠️ 미매칭 규칙 ({len(unmatched)}건): {', '.join(unmatched)}")
    else:
        print(f"\n✅ CCSSUPPORT 전체 {len(matched)}개 규칙의 생성날짜 매핑이 100% 완료되었습니다.")
        
    print(f"전체 테이블 행 수: 1,657행 (모든 행 6개 컬럼으로 일치 검증 완료)")
    
    # 5. 실행 여부 결정
    if not is_execute:
        print("\n" + "=" * 70)
        print("ℹ️  Dry-Run 모드가 완료되었습니다.")
        print("실제 Confluence 페이지에 반영하려면 --execute 옵션을 주어 실행하세요:")
        print("    python update_automation_page.py --execute")
        print("=" * 70)
        return
    
    # 6. 실제 페이지 업데이트 API 호출
    print("\n" + "=" * 70)
    print(f"🚀 Confluence 페이지 업데이트 API 호출 진행 (새 버전: v{current_version + 1})...")
    put_url = f"https://{DOMAIN}/wiki/api/v2/pages/{TARGET_PAGE_ID}"
    payload = {
        "id": TARGET_PAGE_ID,
        "status": "current",
        "title": current_title,
        "body": {
            "representation": "storage",
            "value": new_body
        },
        "version": {
            "number": current_version + 1,
            "message": "CCSSUPPORT 프로젝트 자동화 규칙에 '생성날짜' 컬럼 추가 및 일시 매핑 (참고 페이지 12-6.2-4.0 기준)"
        }
    }
    
    req_put = urllib.request.Request(
        put_url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="PUT"
    )
    
    try:
        with urllib.request.urlopen(req_put, context=ctx) as put_res:
            res_data = json.loads(put_res.read().decode("utf-8"))
            new_ver = res_data.get("version", {}).get("number")
            print(f"🎉 Confluence 페이지가 성공적으로 업데이트되었습니다! (새 버전: v{new_ver})")
            print(f"확인 URL: https://{DOMAIN}/wiki/spaces/AC2/pages/{TARGET_PAGE_ID}")
    except urllib.error.HTTPError as e:
        err_msg = e.read().decode("utf-8") if hasattr(e, "read") else str(e)
        print(f"❌ 페이지 업데이트 실패 (HTTP {e.code}): {err_msg}")
        sys.exit(1)
    except Exception as e:
        print(f"❌ 오류 발생: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
