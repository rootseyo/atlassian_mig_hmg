#!/usr/bin/env python3
"""Jira DC / Jira Cloud 대시보드 및 필터 프로젝트 공유 권한 대화형 관리 CLI.

기능 (총 4가지 + 조회):
  1. Jira DC   권한 추가  (ScriptRunner Custom REST Endpoint 호출)
  2. Jira DC   권한 원복  (ScriptRunner Custom REST Endpoint 호출)
  3. Jira Cloud 권한 추가 (Jira Cloud REST API v3 호출)
  4. Jira Cloud 권한 원복 (Jira Cloud REST API v3 호출)
  5. 현재 권한 조회       (Inspect)

사전 준비 (Jira DC):
  scriptrunner_share_permission_endpoint.groovy 를 Jira DC ScriptRunner REST Endpoints에
  Custom endpoint(이름: sharePermission)로 1회 등록해야 합니다.

사용법:
  python3 manage_share_permissions.py
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import os
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


def load_env_file(base_dir: Path) -> Path | None:
    for parent in (base_dir, base_dir.parent, Path.cwd()):
        for name in ("env", ".env"):
            p = parent / name
            if p.is_file():
                for line in p.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    k, v = k.strip(), v.strip().strip('"').strip("'")
                    if k and k not in os.environ:
                        os.environ[k] = v
                return p
    return None


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip().strip('"').strip("'")


def _ssl_context() -> ssl.SSLContext | None:
    verify = _env("JIRA_SSL_VERIFY", "True").lower()
    if verify in ("false", "0", "no"):
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    return None


def http_json(
    method: str,
    url: str,
    headers: dict[str, str],
    payload: Any | None = None,
    timeout: int = 30,
) -> tuple[int, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_headers = {"Accept": "application/json", **headers}
    if payload is not None:
        req_headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    ctx = _ssl_context()
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, (json.loads(raw) if raw.strip() else None)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw) if raw.strip() else raw
        except json.JSONDecodeError:
            parsed = raw
        return e.code, parsed


class JiraDCClient:
    """Jira DC ScriptRunner Custom REST Endpoint 클라이언트."""

    def __init__(self, base_url: str, auth_header: dict[str, str], endpoint_path: str):
        self.base_url = base_url.rstrip("/")
        self.headers = auth_header
        self.endpoint_url = f"{self.base_url}/{endpoint_path.lstrip('/')}"

    def call_endpoint(
        self,
        action: str,
        entity_type: str,
        items: list[dict[str, Any]],
        dry_run: bool = False,
    ) -> dict[str, Any]:
        status, resp = http_json(
            "POST",
            self.endpoint_url,
            self.headers,
            {
                "action": action,
                "entityType": entity_type,
                "items": items,
                "dryRun": dry_run,
            },
            timeout=60,
        )
        if status >= 400:
            raise RuntimeError(f"DC Endpoint 호출 실패 (HTTP {status}): {resp}")
        return resp


class JiraCloudClient:
    """Jira Cloud REST API v3 클라이언트."""

    def __init__(self, base_url: str, email: str, api_token: str):
        self.base_url = base_url.rstrip("/")
        cred = base64.b64encode(f"{email}:{api_token}".encode("utf-8")).decode("ascii")
        self.headers = {"Authorization": f"Basic {cred}"}
        self._project_id_cache: dict[str, str] = {}

    def get_project_id(self, project_key: str) -> str:
        if project_key in self._project_id_cache:
            return self._project_id_cache[project_key]
        status, resp = http_json(
            "GET", f"{self.base_url}/rest/api/3/project/{project_key}", self.headers
        )
        if status >= 400 or not isinstance(resp, dict) or "id" not in resp:
            raise RuntimeError(f"Cloud 프로젝트 조회 실패 ({project_key}, HTTP {status}): {resp}")
        pid = str(resp["id"])
        self._project_id_cache[project_key] = pid
        return pid

    def run_items(
        self,
        action: str,
        entity_type: str,
        items: list[dict[str, Any]],
        dry_run: bool = False,
    ) -> dict[str, Any]:
        results: list[dict[str, Any]] = []
        ok = skip = fail = 0

        for item in items:
            eid = int(item["id"])
            pkey = item.get("projectKey", "")
            try:
                if entity_type == "filter":
                    r = self._handle_filter(action, eid, pkey, dry_run)
                else:
                    r = self._handle_dashboard(action, eid, pkey, dry_run)
            except Exception as e:
                r = {"id": eid, "projectKey": pkey, "status": "FAIL", "message": str(e)}

            results.append(r)
            if r["status"] in ("OK", "DRY_RUN"):
                ok += 1
            elif r["status"] == "SKIP":
                skip += 1
            else:
                fail += 1

        return {
            "action": action,
            "entityType": entity_type,
            "dryRun": dry_run,
            "summary": {"ok": ok, "skip": skip, "fail": fail, "total": len(items)},
            "results": results,
        }

    def _handle_filter(self, action: str, fid: int, pkey: str, dry_run: bool) -> dict[str, Any]:
        status, perms = http_json(
            "GET", f"{self.base_url}/rest/api/3/filter/{fid}/permission", self.headers
        )
        if status >= 400:
            return {"id": fid, "projectKey": pkey, "status": "FAIL", "message": f"조회 실패 HTTP {status}: {perms}"}

        if action == "inspect":
            return {"id": fid, "status": "OK", "permissions": perms}

        pid = self.get_project_id(pkey)
        matched = [
            p for p in (perms or [])
            if p.get("type") == "project" and str((p.get("project") or {}).get("id", "")) == pid
        ]

        if action == "add":
            if matched:
                return {"id": fid, "projectKey": pkey, "status": "SKIP", "message": "이미 프로젝트 권한 존재"}
            if dry_run:
                return {"id": fid, "projectKey": pkey, "status": "DRY_RUN", "message": "추가 예정"}
            st, resp = http_json(
                "POST",
                f"{self.base_url}/rest/api/3/filter/{fid}/permission",
                self.headers,
                {"type": "project", "projectId": pid},
            )
            if st >= 400:
                return {"id": fid, "projectKey": pkey, "status": "FAIL", "message": f"추가 실패 HTTP {st}: {resp}"}
            return {"id": fid, "projectKey": pkey, "status": "OK", "message": "Cloud 필터 권한 추가 완료"}

        # remove
        if not matched:
            return {"id": fid, "projectKey": pkey, "status": "SKIP", "message": "해당 프로젝트 권한 없음"}
        if dry_run:
            return {"id": fid, "projectKey": pkey, "status": "DRY_RUN", "message": "제거 예정"}
        for p in matched:
            perm_id = p["id"]
            st, resp = http_json(
                "DELETE",
                f"{self.base_url}/rest/api/3/filter/{fid}/permission/{perm_id}",
                self.headers,
            )
            if st >= 400:
                return {"id": fid, "projectKey": pkey, "status": "FAIL", "message": f"제거 실패 HTTP {st}: {resp}"}
        return {"id": fid, "projectKey": pkey, "status": "OK", "message": "Cloud 필터 권한 제거 완료"}

    def _handle_dashboard(self, action: str, did: int, pkey: str, dry_run: bool) -> dict[str, Any]:
        status, dash = http_json(
            "GET", f"{self.base_url}/rest/api/3/dashboard/{did}", self.headers
        )
        if status >= 400 or not isinstance(dash, dict):
            return {"id": did, "projectKey": pkey, "status": "FAIL", "message": f"조회 실패 HTTP {status}: {dash}"}

        perms = dash.get("sharePermissions") or []
        if action == "inspect":
            return {
                "id": did,
                "name": dash.get("name"),
                "owner": (dash.get("owner") or {}).get("displayName"),
                "status": "OK",
                "permissions": perms,
            }

        pid = self.get_project_id(pkey)
        matched = [
            p for p in perms
            if p.get("type") == "project" and str((p.get("project") or {}).get("id", "")) == pid
        ]

        if action == "add":
            if matched:
                return {"id": did, "name": dash.get("name"), "projectKey": pkey, "status": "SKIP", "message": "이미 프로젝트 권한 존재"}
            if dry_run:
                return {"id": did, "name": dash.get("name"), "projectKey": pkey, "status": "DRY_RUN", "message": "추가 예정"}
            new_perms = perms + [{"type": "project", "project": {"id": pid}}]
        else:
            if not matched:
                return {"id": did, "name": dash.get("name"), "projectKey": pkey, "status": "SKIP", "message": "해당 프로젝트 권한 없음"}
            if dry_run:
                return {"id": did, "name": dash.get("name"), "projectKey": pkey, "status": "DRY_RUN", "message": "제거 예정"}
            new_perms = [
                p for p in perms
                if not (p.get("type") == "project" and str((p.get("project") or {}).get("id", "")) == pid)
            ]

        payload = {
            "name": dash.get("name"),
            "description": dash.get("description", ""),
            "sharePermissions": new_perms,
            "editPermissions": dash.get("editPermissions") or [],
        }
        st, resp = http_json(
            "PUT", f"{self.base_url}/rest/api/3/dashboard/{did}", self.headers, payload
        )
        if st >= 400:
            return {
                "id": did,
                "name": dash.get("name"),
                "projectKey": pkey,
                "status": "FAIL",
                "message": f"수정 실패 HTTP {st} (소유자 권한 확인 필요): {resp}",
            }
        msg = "Cloud 대시보드 권한 추가 완료" if action == "add" else "Cloud 대시보드 권한 제거 완료"
        return {"id": did, "name": dash.get("name"), "projectKey": pkey, "status": "OK", "message": msg}


def prompt_choice(title: str, options: list[tuple[str, str]]) -> str:
    print(f"\n=== {title} ===")
    for idx, (_, label) in enumerate(options, 1):
        print(f"  [{idx}] {label}")
    while True:
        raw = input("선택 번호: ").strip()
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return options[int(raw) - 1][0]
        print("올바른 번호를 입력하세요.")


def build_dc_client() -> tuple[str, JiraDCClient]:
    env_choice = prompt_choice(
        "Jira DC 대상 환경 선택",
        [
            ("STG", f"Staging ({_env('JIRA_DC_STG_URL') or '미설정'})"),
            ("OPS", f"Operations ({_env('JIRA_DC_OPS_URL') or '미설정'})"),
            ("CUSTOM", "직접 URL / 토큰 입력"),
        ],
    )
    if env_choice in ("STG", "OPS"):
        prefix = f"JIRA_DC_{env_choice}"
        url = _env(f"{prefix}_URL")
        token = _env(f"{prefix}_API_TOKEN") or _env(f"{prefix}_TOKEN")
        user = _env(f"{prefix}_USERNAME")
        pw = _env(f"{prefix}_PASSWORD")
    else:
        url = input("Jira DC URL (예: https://jira.hmg-corp.io): ").strip()
        token = input("PAT 토큰 (Basic 인증 사용 시 엔터): ").strip()
        user = "" if token else input("Username: ").strip()
        pw = "" if token else input("Password: ").strip()

    if not url:
        raise RuntimeError("Jira DC URL이 비어 있습니다.")

    if token:
        headers = {"Authorization": f"Bearer {token}"}
    else:
        cred = base64.b64encode(f"{user}:{pw}".encode("utf-8")).decode("ascii")
        headers = {"Authorization": f"Basic {cred}"}

    ep = _env("SCRIPTRUNNER_SHARE_ENDPOINT", "rest/scriptrunner/latest/custom/sharePermission")
    return f"DC_{env_choice}", JiraDCClient(url, headers, ep)


def build_cloud_client() -> tuple[str, JiraCloudClient]:
    env_choice = prompt_choice(
        "Jira Cloud 대상 환경 선택",
        [
            ("SANDBOX", f"Sandbox ({_env('JIRA_CLOUD_SANDBOX_URL') or '미설정'})"),
            ("OPS", f"Operations ({_env('JIRA_CLOUD_OPS_URL') or '미설정'})"),
            ("CUSTOM", "직접 URL / Email / API Token 입력"),
        ],
    )
    if env_choice in ("SANDBOX", "OPS"):
        prefix = f"JIRA_CLOUD_{env_choice}"
        url = _env(f"{prefix}_URL")
        email = _env(f"{prefix}_ADMIN_EMAIL")
        token = _env(f"{prefix}_API_TOKEN")
    else:
        url = input("Jira Cloud URL (예: https://site.atlassian.net): ").strip()
        email = input("Admin Email: ").strip()
        token = input("API Token: ").strip()

    if not (url and email and token):
        raise RuntimeError("Jira Cloud 접속 정보(URL/Email/Token)가 부족합니다.")
    return f"CLOUD_{env_choice}", JiraCloudClient(url, email, token)


def parse_items(action: str) -> list[dict[str, Any]]:
    if action == "inspect":
        raw = input("\n조회할 ID 입력 (쉼표 구분 또는 파일 경로, 예: 68403,77904): ").strip()
        if not raw:
            raise RuntimeError("대상 ID가 입력되지 않았습니다.")
        p = Path(raw)
        if p.is_file():
            tokens = [
                line.split("#", 1)[0].strip()
                for line in p.read_text(encoding="utf-8").splitlines()
                if line.split("#", 1)[0].strip()
            ]
        else:
            tokens = [t.strip() for t in raw.split(",") if t.strip()]
        return [{"id": int(t.split(":", 1)[0].strip()), "projectKey": ""} for t in tokens]

    mode = prompt_choice(
        "대상 입력 방식 선택",
        [
            ("one_to_many", "프로젝트 1개 -> ID N개 입력 (1:N, 다른 프로젝트 추가 가능)"),
            ("pair_or_file", "ID:PROJECT_KEY 목록 또는 파일 경로 입력"),
        ],
    )

    items: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()

    def add_pair(eid: int, pk: str) -> None:
        key = (eid, pk)
        if key not in seen:
            seen.add(key)
            items.append({"id": eid, "projectKey": pk})

    if mode == "one_to_many":
        while True:
            pkey = input("\n프로젝트 키 입력 (예: CWTRACK): ").strip().upper()
            if not pkey:
                raise RuntimeError("프로젝트 키가 입력되지 않았습니다.")
            ids_raw = input(f"[{pkey}] 적용할 ID 입력 (쉼표 구분, 예: 102110,108911): ").strip()
            if not ids_raw:
                raise RuntimeError("대상 ID가 입력되지 않았습니다.")
            for tok in ids_raw.split(","):
                tok = tok.strip()
                if tok:
                    add_pair(int(tok), pkey)
            more = input("다른 프로젝트도 추가로 입력하시겠습니까? [y/N]: ").strip().lower()
            if more not in ("y", "yes"):
                break
        return items

    print("\nID:PROJECT_KEY 입력 (쉼표 구분 또는 파일 경로):")
    print("  - 예) 102110:CWTRACK,97423:UPDATECARE")
    raw = input("입력: ").strip()
    if not raw:
        raise RuntimeError("대상이 입력되지 않았습니다.")

    p = Path(raw)
    if p.is_file():
        tokens = [
            line.split("#", 1)[0].strip()
            for line in p.read_text(encoding="utf-8").splitlines()
            if line.split("#", 1)[0].strip()
        ]
    else:
        tokens = [t.strip() for t in raw.split(",") if t.strip()]

    for tok in tokens:
        if ":" not in tok:
            raise RuntimeError(f"ID:PROJECT_KEY 형식이 아닙니다: {tok}")
        id_s, pk = tok.split(":", 1)
        add_pair(int(id_s.strip()), pk.strip().upper())
    return items


def save_backup(env_label: str, entity_type: str, inspect_res: dict[str, Any]) -> Path:
    ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = Path.cwd() / f"share_perm_backup_{env_label}_{entity_type}_{ts}.json"
    out_path.write_text(json.dumps(inspect_res, ensure_ascii=False, indent=2), encoding="utf-8")
    return out_path


def print_results(title: str, res: dict[str, Any]) -> None:
    s = res.get("summary", {})
    print(f"\n--- {title} (OK={s.get('ok', 0)}, SKIP={s.get('skip', 0)}, FAIL={s.get('fail', 0)}) ---")
    for r in res.get("results", []):
        pk = f":{r['projectKey']}" if r.get("projectKey") else ""
        name = f" | {r['name']}" if r.get("name") else ""
        msg = r.get("message") or json.dumps(r.get("permissions", []), ensure_ascii=False)
        print(f"  [{r.get('status')}] {r.get('id')}{pk}{name} -> {msg}")


def main() -> int:
    load_env_file(Path(__file__).resolve().parent)

    op = prompt_choice(
        "수행할 작업 선택",
        [
            ("dc_add", "Jira DC 권한 추가"),
            ("dc_remove", "Jira DC 권한 원복 (제거)"),
            ("cloud_add", "Jira Cloud 권한 추가"),
            ("cloud_remove", "Jira Cloud 권한 원복 (제거)"),
            ("inspect", "현재 권한 조회 (Inspect)"),
        ],
    )

    if op == "inspect":
        platform = prompt_choice("조회 대상 플랫폼", [("dc", "Jira DC"), ("cloud", "Jira Cloud")])
        is_dc = platform == "dc"
        action = "inspect"
    else:
        is_dc = op.startswith("dc_")
        action = "add" if op.endswith("_add") else "remove"

    entity_type = prompt_choice(
        "대상 유형 선택",
        [("dashboard", "Dashboard (대시보드)"), ("filter", "Filter (필터)")],
    )

    env_label, client = build_dc_client() if is_dc else build_cloud_client()
    items = parse_items(action)

    if action == "inspect":
        res = (
            client.call_endpoint("inspect", entity_type, items, False)
            if is_dc
            else client.run_items("inspect", entity_type, items, False)
        )
        print_results("현재 권한 조회 결과", res)
        return 0

    # 1. Dry-run 미리보기
    dry_res = (
        client.call_endpoint(action, entity_type, items, True)
        if is_dc
        else client.run_items(action, entity_type, items, True)
    )
    print_results("Dry-run 미리보기", dry_res)

    confirm = input("\n위 내용대로 실제 실행할까요? (변경 전 권한 자동 백업) [y/N]: ").strip().lower()
    if confirm not in ("y", "yes"):
        print("취소되었습니다.")
        return 0

    # 2. 변경 전 현재 권한 스냅샷 백업
    unique_ids = [{"id": i} for i in sorted({x["id"] for x in items})]
    snap = (
        client.call_endpoint("inspect", entity_type, unique_ids, False)
        if is_dc
        else client.run_items("inspect", entity_type, unique_ids, False)
    )
    backup_path = save_backup(env_label, entity_type, snap)
    print(f"변경 전 권한 백업 저장: {backup_path}")

    # 3. 실제 실행
    exec_res = (
        client.call_endpoint(action, entity_type, items, False)
        if is_dc
        else client.run_items(action, entity_type, items, False)
    )
    print_results("실행 결과", exec_res)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n중단되었습니다.")
        sys.exit(130)
    except Exception as exc:
        print(f"\n오류: {exc}", file=sys.stderr)
        sys.exit(1)
