#!/usr/bin/env python3
"""JCMA 이관 후 중복 Entity((migrated)) 추출 - Wave 대상 프로젝트에 연결된 것만 (조회 전용).

같은 Cloud 사이트에 이전 Wave의 `(migrated)` 항목이 남아 있으므로, 이번 Wave 대상 프로젝트에
실제로 연결된 Entity만 12개 항목별로 추려 Confluence 검증 페이지(항목 | 건수 | 상세 목록)에 옮길
수 있게 만든다. Jira Cloud에는 GET 요청만 보낸다.

입력
  --summary-csv  JCMA Post-migration 리포트의 Summary CSV (Project 컬럼 = 대상 프로젝트 키)
  --mapping      (선택) JCMA ID 매핑 zip/csv/폴더. 있으면 Entity마다 in_wave2_mapping 표시
  --target       Jira Cloud 환경 (SANDBOX | OPS) - env 파일의 JIRA_CLOUD_<target>_* 사용

출력 (기본: apps/verification/output/)
  <label>_duplicate_entities.json / .csv / .md, <label>_duplicate_entities_errors.log

인자 없이 실행하면 대화형으로 물어봅니다.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import random
import re
import sys
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Sequence

sys.path.insert(0, str(next(p for p in Path(__file__).resolve().parents if (p / "env.py").is_file())))
import env  # noqa: E402
from common.cli import command_line, confirm, is_interactive, prompt_menu, prompt_value  # noqa: E402

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT = SCRIPT_DIR / "output"
INPUT_DIR = SCRIPT_DIR / "input"

MIGRATED_RE = re.compile(r"\(migrated", re.IGNORECASE)
RETRY_STATUSES = {429, 500, 502, 503, 504}

# (키, Confluence 표 항목명, ID 매핑 파일에서 찾을 Entity 유형 후보)
CATEGORIES: list[tuple[str, str, tuple[str, ...]]] = [
    ("issuetype", "Issue Type", ("issuetype",)),
    ("customfield", "Custom Field", ("customfield", "field")),
    ("status", "Status", ("status", "issuestatus")),
    ("permissionscheme", "Permission Scheme", ("permissionscheme",)),
    ("issuesecurity", "Issue Security", ("issuesecurityscheme", "issuesecuritylevelscheme", "securityscheme", "issuesecurity")),
    ("workflowscheme", "Workflow Scheme", ("workflowscheme",)),
    ("workflow", "Workflow", ("workflow", "jiraworkflow")),
    ("issuetypescreenscheme", "Issue Type Screen Scheme", ("issuetypescreenscheme",)),
    ("screenscheme", "Screen Scheme", ("screenscheme", "fieldscreenscheme")),
    ("screen", "Screen", ("screen", "fieldscreen")),
    ("priorityscheme", "Priority Scheme", ("priorityscheme",)),
    ("notificationscheme", "Notification Scheme", ("notificationscheme",)),
]
CATEGORY_KEYS = [c[0] for c in CATEGORIES]
TITLES = {c[0]: c[1] for c in CATEGORIES}


def is_migrated(name: str | None) -> bool:
    return bool(name) and bool(MIGRATED_RE.search(name))


def chunks(seq: Sequence[Any], size: int) -> Iterator[list[Any]]:
    for i in range(0, len(seq), size):
        yield list(seq[i:i + size])


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


# ─────────────────────────────────────────────────────────────
#  HTTP: 속도 제한 + 429/5xx 재시도 + 페이지네이션
# ─────────────────────────────────────────────────────────────

class ApiError(Exception):
    def __init__(self, status: int | None, url: str, message: str):
        super().__init__(f"HTTP {status} {url}: {message}")
        self.status, self.url, self.message = status, url, message


class NotFound(ApiError):
    pass


class RateLimiter:
    """모든 스레드가 함께 쓰는 초당 요청 수 제한. 429를 받으면 전체를 잠시 멈춘다."""

    def __init__(self, per_second: float):
        self.interval = 1.0 / per_second if per_second > 0 else 0.0
        self.lock = threading.Lock()
        self.next_at = 0.0
        self.pause_until = 0.0

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            slot = max(now, self.next_at, self.pause_until)
            self.next_at = slot + self.interval
        delay = slot - time.monotonic()
        if delay > 0:
            time.sleep(delay)

    def pause(self, seconds: float) -> None:
        with self.lock:
            self.pause_until = max(self.pause_until, time.monotonic() + seconds)


def parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
        return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return None


def backoff_delay(attempt: int, retry_after: float | None, base: float = 1.0, cap: float = 60.0) -> float:
    """Retry-After가 있으면 그 값, 없으면 지수 백오프(+지터)."""
    if retry_after is not None:
        return min(cap * 2, retry_after) + random.uniform(0, 0.5)
    return min(cap, base * (2 ** attempt)) + random.uniform(0, base)


class CloudClient:
    def __init__(self, base_url: str, email: str, token: str, *, rate: float = 8.0,
                 max_retries: int = 6, timeout: float = 60.0, session_factory: Callable[[], Any] | None = None):
        self.base_url = base_url.rstrip("/")
        self.auth = (email, token)
        self.limiter = RateLimiter(rate)
        self.max_retries = max_retries
        self.timeout = timeout
        self._local = threading.local()
        self._session_factory = session_factory
        self.request_count = 0
        self.retry_count = 0
        self._count_lock = threading.Lock()

    def _session(self):
        s = getattr(self._local, "session", None)
        if s is None:
            if self._session_factory:
                s = self._session_factory()
            else:
                import requests
                s = requests.Session()
                s.auth = self.auth
                s.headers.update({"Accept": "application/json"})
            self._local.session = s
        return s

    def get(self, path: str, params: Iterable[tuple[str, Any]] | None = None) -> Any:
        url = path if path.startswith("http") else f"{self.base_url}{path}"
        params = list(params or [])
        last_error = ""
        for attempt in range(self.max_retries + 1):
            self.limiter.wait()
            with self._count_lock:
                self.request_count += 1
            try:
                resp = self._session().get(url, params=params, timeout=self.timeout)
            except Exception as exc:  # 연결 오류·타임아웃은 재시도
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt >= self.max_retries:
                    raise ApiError(None, url, last_error) from exc
                self._retry_wait(attempt, None, url, last_error)
                continue
            status = resp.status_code
            if status in RETRY_STATUSES and attempt < self.max_retries:
                retry_after = parse_retry_after(resp.headers.get("Retry-After"))
                if status == 429:
                    self.limiter.pause(retry_after if retry_after is not None else backoff_delay(attempt, None))
                self._retry_wait(attempt, retry_after, url, f"HTTP {status}")
                continue
            if status == 204 or not resp.content:
                if 200 <= status < 300:
                    return None
            if status == 404:
                raise NotFound(status, url, _error_text(resp))
            if status >= 400:
                raise ApiError(status, url, _error_text(resp))
            try:
                return resp.json()
            except ValueError as exc:
                raise ApiError(status, url, f"JSON 아님: {resp.text[:200]}") from exc
        raise ApiError(None, url, f"재시도 초과: {last_error}")

    def _retry_wait(self, attempt: int, retry_after: float | None, url: str, reason: str) -> None:
        with self._count_lock:
            self.retry_count += 1
        delay = backoff_delay(attempt, retry_after)
        if attempt >= 2:
            log(f"  재시도 {attempt + 1}/{self.max_retries} ({reason}) {delay:.1f}초 후: {url}")
        time.sleep(delay)

    def paginate(self, path: str, params: Iterable[tuple[str, Any]] | None = None,
                 page_size: int = 50, key: str = "values") -> Iterator[Any]:
        """startAt/maxResults 페이지를 isLast·nextPage·total 기준으로 끝까지 읽는다. 리스트 응답도 처리."""
        base = list(params or [])
        start = 0
        previous = None
        for _ in range(100_000):
            data = self.get(path, base + [("startAt", start), ("maxResults", page_size)])
            if data is None:
                return
            if isinstance(data, list):
                yield from data
                return
            values = data.get(key) or []
            signature = json.dumps(values[:1], sort_keys=True, default=str)
            if values and signature == previous:  # startAt을 무시하는 API면 같은 페이지 반복 방지
                return
            previous = signature
            yield from values
            if data.get("isLast") is True or not values:
                return
            start += len(values)
            total = data.get("total")
            if total is not None and start >= int(total):
                return
            if data.get("isLast") is None and not data.get("nextPage") and total is None and len(values) < page_size:
                return


def _error_text(resp) -> str:
    try:
        body = resp.json()
        msgs = body.get("errorMessages") or []
        errs = body.get("errors") or {}
        text = "; ".join([*msgs, *[f"{k}: {v}" for k, v in errs.items()]])
        return text or json.dumps(body, ensure_ascii=False)[:300]
    except ValueError:
        return (resp.text or "")[:300]


# ─────────────────────────────────────────────────────────────
#  결과 수집
# ─────────────────────────────────────────────────────────────

@dataclass
class Entity:
    id: str
    name: str
    projects: set[str] = field(default_factory=set)
    sources: set[str] = field(default_factory=set)
    in_wave2_mapping: bool | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class Collector:
    """(migrated) 이름만 Entity ID 기준으로 중복 없이 모은다."""

    def __init__(self):
        self.lock = threading.Lock()
        self.data: dict[str, dict[str, Entity]] = {k: {} for k in CATEGORY_KEYS}

    def add(self, category: str, entity_id: Any, name: str | None, projects: Iterable[str] = (),
            source: str | None = None, **extra: Any) -> None:
        if not is_migrated(name):
            return
        eid = str(entity_id if entity_id not in (None, "") else name)
        with self.lock:
            ent = self.data[category].get(eid)
            if ent is None:
                ent = self.data[category][eid] = Entity(eid, name or "")
            ent.projects.update(p for p in projects if p)
            if source:
                ent.sources.add(source)
            for k, v in extra.items():
                if v is not None:
                    ent.extra[k] = v


class ErrorLog:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self.count = 0
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")

    def add(self, category: str, target: str, exc: Exception) -> None:
        rec = {"time": datetime.now().isoformat(timespec="seconds"), "category": category, "target": target,
               "status": getattr(exc, "status", None), "url": getattr(exc, "url", None),
               "message": getattr(exc, "message", None) or str(exc)}
        with self.lock:
            self.count += 1
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


class Progress:
    def __init__(self, label: str, total: int, errors: ErrorLog):
        self.label, self.total, self.errors = label, total, errors
        self.done = 0
        self.lock = threading.Lock()
        self.step = max(1, total // 20)
        self.last = time.monotonic()

    def tick(self) -> None:
        with self.lock:
            self.done += 1
            now = time.monotonic()
            if self.done == self.total or self.done % self.step == 0 or now - self.last > 15:
                self.last = now
                pct = self.done * 100 // max(1, self.total)
                log(f"  [{self.label}] {self.done}/{self.total} ({pct}%)  누적 오류 {self.errors.count}")


def run_parallel(label: str, items: Sequence[Any], fn: Callable[[Any], None], workers: int, errors: ErrorLog) -> None:
    if not items:
        log(f"  [{label}] 대상 없음")
        return
    progress = Progress(label, len(items), errors)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(fn, item): item for item in items}
        for fut in as_completed(futures):
            exc = fut.exception()
            if exc:
                errors.add(label, str(futures[fut]), exc)
            progress.tick()


# ─────────────────────────────────────────────────────────────
#  입력: 대상 프로젝트, ID 매핑
# ─────────────────────────────────────────────────────────────

def read_project_keys(summary_csv: Path) -> list[str]:
    with open(summary_csv, encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        cols = {c.strip().lower(): c for c in (reader.fieldnames or [])}
        col = cols.get("project")
        if not col:
            raise SystemExit(f"'Project' 컬럼이 없습니다: {summary_csv} (컬럼: {reader.fieldnames})")
        keys = {(row.get(col) or "").strip() for row in reader}
    return sorted(k for k in keys if k and k != "-")


def norm_type(raw: str) -> str:
    """'jira/classic:customField' → 'customfield', 'Issue Type' → 'issuetype'."""
    t = re.split(r"[:/]", raw.strip())[-1]
    return re.sub(r"[^a-z0-9]", "", t.lower())


def id_variants(value: Any) -> set[str]:
    s = str(value).strip().lower()
    if not s:
        return set()
    out = {s}
    m = re.fullmatch(r"customfield_(\d+)", s)
    if m:
        out.add(m.group(1))
    elif s.isdigit():
        out.add(f"customfield_{s}")
    return out


_TYPE_HEADERS = {"namespace", "entitytype", "entity", "type", "entitynamespace", "mappingtype"}
_CLOUD_HINTS = ("cloud", "destination", "target", "dest", "new")


def _parse_mapping_rows(rows: list[dict[str, str]], headers: list[str], source_name: str,
                        mapping: dict[str, set[str]]) -> None:
    if not headers or not rows:
        return
    lower = {h: re.sub(r"[^a-z]", "", h.lower()) for h in headers}
    first_val = (rows[0].get(headers[0]) or "")
    type_col = None
    if re.search(r"[:/]", first_val) and not re.fullmatch(r"https?:.*", first_val):
        type_col = headers[0]
    else:
        type_col = next((h for h in headers if lower[h] in _TYPE_HEADERS), None)
    cloud_cols = [h for h in headers if any(k in lower[h] for k in _CLOUD_HINTS)]
    cloud_col = next((h for h in cloud_cols if "id" in lower[h]), cloud_cols[0] if cloud_cols else None)
    if cloud_col is None:
        rest = [h for h in headers if h != type_col]
        cloud_col = rest[-1] if len(rest) >= 2 else None
    if cloud_col is None:
        log(f"  ! 매핑 파일에서 Cloud ID 컬럼을 찾지 못했습니다: {source_name} {headers}")
        return
    file_type = norm_type(Path(source_name).stem)
    for row in rows:
        etype = norm_type(row.get(type_col) or "") if type_col else file_type
        cloud = row.get(cloud_col)
        if etype and cloud not in (None, ""):
            mapping.setdefault(etype, set()).update(id_variants(cloud))


def load_mapping(path: Path) -> dict[str, set[str]]:
    """JCMA ID 매핑(zip/폴더/csv/json) → {정규화된 Entity 유형: Cloud ID 집합}."""
    mapping: dict[str, set[str]] = {}

    def handle(name: str, raw: bytes) -> None:
        text = raw.decode("utf-8-sig", errors="replace")
        lname = name.lower()
        if lname.endswith(".csv"):
            reader = csv.DictReader(io.StringIO(text))
            _parse_mapping_rows(list(reader), list(reader.fieldnames or []), name, mapping)
        elif lname.endswith(".json"):
            data = json.loads(text)
            if isinstance(data, dict):
                data = next((v for v in data.values() if isinstance(v, list)), [])
            rows = [{k: str(v) for k, v in d.items()} for d in data if isinstance(d, dict)]
            _parse_mapping_rows(rows, list(rows[0].keys()) if rows else [], name, mapping)

    if path.is_dir():
        for f in sorted(path.rglob("*")):
            if f.suffix.lower() in {".csv", ".json"}:
                handle(f.name, f.read_bytes())
    elif zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as zf:
            for info in zf.infolist():
                if not info.is_dir() and info.filename.lower().endswith((".csv", ".json")):
                    handle(Path(info.filename).name, zf.read(info))
    else:
        handle(path.name, path.read_bytes())
    return mapping


# ─────────────────────────────────────────────────────────────
#  추출
# ─────────────────────────────────────────────────────────────

@dataclass
class Project:
    id: str
    key: str


class Extractor:
    def __init__(self, client: CloudClient, projects: list[Project], workers: int, errors: ErrorLog,
                 categories: set[str]):
        self.c = client
        self.projects = projects
        self.by_id = {p.id: p.key for p in projects}
        self.keys = {p.key for p in projects}
        self.workers = workers
        self.errors = errors
        self.only = categories
        self.out = Collector()
        # 하위 단계로 넘길 "Wave 대상 프로젝트에 연결된 전체" (이름 필터 전)
        self.workflow_projects: dict[str, set[str]] = {}       # workflow name → projects
        self.workflow_schemes: dict[str, set[str]] = {}        # workflow name → scheme names
        self.itss_projects: dict[str, set[str]] = {}            # ITSS id → projects
        self.screenscheme_projects: dict[str, set[str]] = {}    # screen scheme id → projects
        self.screen_projects: dict[str, set[str]] = {}          # screen id → projects

    def want(self, *cats: str) -> bool:
        return any(c in self.only for c in cats)

    # 1, 3, 4, 5, 12: 프로젝트별 조회 ------------------------------------
    def per_project(self) -> None:
        cats = [c for c in ("issuetype", "status", "permissionscheme", "issuesecurity", "notificationscheme") if c in self.only]
        if not cats:
            return
        log(f"프로젝트별 조회 ({', '.join(TITLES[c] for c in cats)}) - {len(self.projects)}개 프로젝트")

        def scan(p: Project) -> None:
            for cat in cats:
                try:
                    getattr(self, f"_p_{cat}")(p)
                except NotFound:
                    pass  # 스킴 미지정 등
                except Exception as exc:  # noqa: BLE001  항목별로 기록하고 다음 항목 계속
                    self.errors.add(cat, p.key, exc)

        run_parallel("프로젝트별", self.projects, scan, self.workers, self.errors)

    def _p_issuetype(self, p: Project) -> None:
        for it in self.c.get("/rest/api/3/issuetype/project", [("projectId", p.id)]) or []:
            self.out.add("issuetype", it.get("id"), it.get("name"), [p.key], "project")

    def _p_status(self, p: Project) -> None:
        for it in self.c.get(f"/rest/api/3/project/{p.key}/statuses") or []:
            for st in it.get("statuses") or []:
                self.out.add("status", st.get("id"), st.get("name"), [p.key], "project")

    def _scheme(self, cat: str, p: Project, path: str) -> None:
        data = self.c.get(path)
        if data:
            self.out.add(cat, data.get("id"), data.get("name"), [p.key], "project")

    def _p_permissionscheme(self, p: Project) -> None:
        self._scheme("permissionscheme", p, f"/rest/api/3/project/{p.key}/permissionscheme")

    def _p_issuesecurity(self, p: Project) -> None:
        self._scheme("issuesecurity", p, f"/rest/api/3/project/{p.key}/issuesecuritylevelscheme")

    def _p_notificationscheme(self, p: Project) -> None:
        self._scheme("notificationscheme", p, f"/rest/api/3/project/{p.key}/notificationscheme")

    # 6, 7: Workflow Scheme → Workflow ------------------------------------
    def workflows(self) -> None:
        if not self.want("workflowscheme", "workflow"):
            return
        log("Workflow Scheme 배치 조회")
        ids = [p.id for p in self.projects]
        for batch in chunks(ids, 50):
            try:
                data = self.c.get("/rest/api/3/workflowscheme/project", [("projectId", i) for i in batch]) or {}
                for row in data.get("values") or []:  # 페이지 응답이 아님
                    ws = row.get("workflowScheme") or {}
                    keys = [self.by_id.get(str(i)) for i in row.get("projectIds") or []]
                    keys = [k for k in keys if k]
                    self.out.add("workflowscheme", ws.get("id"), ws.get("name"), keys, "project")
                    names = set((ws.get("issueTypeMappings") or {}).values())
                    if ws.get("defaultWorkflow"):
                        names.add(ws["defaultWorkflow"])
                    for wf in names:
                        self.workflow_projects.setdefault(wf, set()).update(keys)
                        self.workflow_schemes.setdefault(wf, set()).add(ws.get("name") or "")
            except Exception as exc:  # noqa: BLE001
                self.errors.add("workflowscheme", f"projectIds {batch[0]}..{batch[-1]}", exc)
        if not self.want("workflow"):
            return
        migrated = sorted(n for n in self.workflow_projects if is_migrated(n))
        log(f"Workflow ID 조회 ({len(migrated)}개)")
        ids: dict[str, str] = {}
        for batch in chunks(migrated, 20):
            try:
                for wf in self.c.paginate("/rest/api/3/workflow/search", [("workflowName", n) for n in batch]):
                    wid = wf.get("id") or {}
                    if wid.get("name"):
                        ids[wid["name"]] = wid.get("entityId") or wid["name"]
            except Exception as exc:  # noqa: BLE001
                self.errors.add("workflow", f"workflow/search {batch[0]}..", exc)
        for name in migrated:
            self.out.add("workflow", ids.get(name, name), name, self.workflow_projects[name], "workflowscheme",
                         workflow_schemes=sorted(self.workflow_schemes.get(name, ())))

    # 8, 9, 10: ITSS → Screen Scheme → Screen ---------------------------
    def screens(self) -> None:
        if not self.want("issuetypescreenscheme", "screenscheme", "screen", "customfield"):
            return
        log("Issue Type Screen Scheme 배치 조회")
        for batch in chunks([p.id for p in self.projects], 50):
            try:
                for row in self.c.paginate("/rest/api/3/issuetypescreenscheme/project", [("projectId", i) for i in batch]):
                    itss = row.get("issueTypeScreenScheme") or {}
                    keys = [k for k in (self.by_id.get(str(i)) for i in row.get("projectIds") or []) if k]
                    iid = str(itss.get("id"))
                    self.itss_projects.setdefault(iid, set()).update(keys)
                    self.out.add("issuetypescreenscheme", iid, itss.get("name"), keys, "project")
            except Exception as exc:  # noqa: BLE001
                self.errors.add("issuetypescreenscheme", f"projectIds {batch[0]}..{batch[-1]}", exc)

        log(f"Screen Scheme 매핑 조회 (ITSS {len(self.itss_projects)}개)")
        for batch in chunks(sorted(self.itss_projects), 50):
            try:
                for m in self.c.paginate("/rest/api/3/issuetypescreenscheme/mapping",
                                         [("issueTypeScreenSchemeId", i) for i in batch]):
                    sid = str(m.get("screenSchemeId"))
                    self.screenscheme_projects.setdefault(sid, set()).update(
                        self.itss_projects.get(str(m.get("issueTypeScreenSchemeId")), ()))
            except Exception as exc:  # noqa: BLE001
                self.errors.add("screenscheme", f"mapping ITSS {batch[0]}..", exc)

        log(f"Screen Scheme 상세 조회 ({len(self.screenscheme_projects)}개)")
        for batch in chunks(sorted(self.screenscheme_projects), 50):
            try:
                for ss in self.c.paginate("/rest/api/3/screenscheme", [("id", i) for i in batch]):
                    sid = str(ss.get("id"))
                    keys = self.screenscheme_projects.get(sid, set())
                    self.out.add("screenscheme", sid, ss.get("name"), keys, "issuetypescreenscheme")
                    for screen_id in (ss.get("screens") or {}).values():
                        if screen_id not in (None, ""):
                            self.screen_projects.setdefault(str(screen_id), set()).update(keys)
            except Exception as exc:  # noqa: BLE001
                self.errors.add("screenscheme", f"screenscheme {batch[0]}..", exc)

        log(f"Screen 이름 조회 ({len(self.screen_projects)}개)")
        for batch in chunks(sorted(self.screen_projects), 50):
            try:
                for sc in self.c.paginate("/rest/api/3/screens", [("id", i) for i in batch], page_size=100):
                    sid = str(sc.get("id"))
                    self.out.add("screen", sid, sc.get("name"), self.screen_projects.get(sid, ()), "screenscheme")
            except Exception as exc:  # noqa: BLE001
                self.errors.add("screen", f"screens {batch[0]}..", exc)

    # 2: Custom Field (Screen 배치 + 컨텍스트 프로젝트 매핑) ----------------
    def custom_fields(self) -> None:
        if not self.want("customfield"):
            return
        screen_ids = sorted(self.screen_projects)
        log(f"Custom Field - Screen 배치 필드 조회 (Screen {len(screen_ids)}개)")

        def scan_screen(sid: str) -> None:
            keys = self.screen_projects.get(sid, set())
            for tab in self.c.get(f"/rest/api/3/screens/{sid}/tabs") or []:
                for f in self.c.get(f"/rest/api/3/screens/{sid}/tabs/{tab.get('id')}/fields") or []:
                    fid = str(f.get("id") or "")
                    if fid.startswith("customfield_"):
                        self.out.add("customfield", fid, f.get("name"), keys, "screen")

        run_parallel("Screen 필드", screen_ids, scan_screen, self.workers, self.errors)

        log("Custom Field - '(migrated' 필드 검색")
        fields = []
        for f in self.c.paginate("/rest/api/3/field/search", [("type", "custom"), ("query", "(migrated")]):
            if is_migrated(f.get("name")):
                fields.append(f)
        log(f"  '(migrated' Custom Field {len(fields)}개 → 컨텍스트 프로젝트 매핑 조회")

        def scan_context(f: dict) -> None:
            fid = str(f.get("id"))
            keys, is_global = set(), False
            for m in self.c.paginate(f"/rest/api/3/field/{fid}/context/projectmapping"):
                if m.get("isGlobalContext"):
                    is_global = True
                key = self.by_id.get(str(m.get("projectId")))
                if key:
                    keys.add(key)
            if keys:
                self.out.add("customfield", fid, f.get("name"), keys, "context")
            elif is_global:
                self.out.add("customfield", fid, f.get("name"), (), "global_context", global_context=True)

        run_parallel("필드 컨텍스트", fields, scan_context, self.workers, self.errors)

    # 11: Priority Scheme ------------------------------------------------
    def priority_schemes(self) -> None:
        if not self.want("priorityscheme"):
            return
        log("Priority Scheme 조회")
        schemes = [s for s in self.c.paginate("/rest/api/3/priorityscheme") if is_migrated(s.get("name"))]
        log(f"  '(migrated' Priority Scheme {len(schemes)}개 → 연결 프로젝트 조회")

        def scan(s: dict) -> None:
            keys = {p.get("key") for p in self.c.paginate(f"/rest/api/3/priorityscheme/{s.get('id')}/projects")}
            hit = keys & self.keys
            if hit:
                self.out.add("priorityscheme", s.get("id"), s.get("name"), hit, "project")

        run_parallel("Priority Scheme", schemes, scan, self.workers, self.errors)

    def run(self) -> Collector:
        self.per_project()
        self.workflows()
        self.screens()
        self.custom_fields()
        self.priority_schemes()
        return self.out


def resolve_projects(client: CloudClient, keys: list[str], errors: ErrorLog) -> list[Project]:
    log(f"대상 프로젝트 ID 조회 ({len(keys)}개)")
    found: dict[str, Project] = {}
    for batch in chunks(keys, 50):
        try:
            for p in client.paginate("/rest/api/3/project/search", [("keys", k) for k in batch]):
                found[p["key"]] = Project(str(p["id"]), p["key"])
        except Exception as exc:  # noqa: BLE001
            errors.add("project", f"{batch[0]}..{batch[-1]}", exc)
    missing = [k for k in keys if k not in found]
    for k in missing:
        errors.add("project", k, ApiError(404, "/rest/api/3/project/search", "Cloud에서 프로젝트를 찾지 못함"))
    if missing:
        log(f"  ! Cloud에서 찾지 못한 프로젝트 {len(missing)}개: {', '.join(missing[:15])}{' ...' if len(missing) > 15 else ''}")
    return [found[k] for k in keys if k in found]


# ─────────────────────────────────────────────────────────────
#  매핑 표시 + 산출물
# ─────────────────────────────────────────────────────────────

def apply_mapping(result: Collector, mapping: dict[str, set[str]] | None) -> dict[str, bool]:
    """Entity마다 in_wave2_mapping 표시. 돌려주는 값: 항목별 매핑 파일 존재 여부."""
    covered = {}
    for key, _title, types in CATEGORIES:
        ids = set().union(*(mapping.get(t, set()) for t in types)) if mapping else set()
        covered[key] = bool(ids)
        for ent in result.data[key].values():
            if not mapping or not ids:
                ent.in_wave2_mapping = None
            else:
                ent.in_wave2_mapping = bool(id_variants(ent.id) & ids) or (key == "workflow" and bool(id_variants(ent.name) & ids))
    return covered


def sorted_items(result: Collector, key: str) -> list[Entity]:
    return sorted(result.data[key].values(), key=lambda e: (e.name.lower(), e.id))


def build_report(result: Collector, *, site: str, label: str, project_count: int, mapping_file: str | None,
                 covered: dict[str, bool], sample: int, errors: int) -> dict[str, Any]:
    cats = {}
    for key, title, _ in CATEGORIES:
        items = sorted_items(result, key)
        cats[key] = {
            "title": title,
            "count": len(items),
            "in_wave2_mapping_count": sum(1 for e in items if e.in_wave2_mapping) if covered.get(key) else None,
            "mapping_available": covered.get(key, False),
            "items": [{
                "id": e.id,
                "name": e.name,
                "in_wave2_mapping": e.in_wave2_mapping,
                "wave2_project_count": len(e.projects),
                "wave2_project_keys": sorted(e.projects)[:sample],
                "sources": sorted(e.sources),
                **e.extra,
            } for e in items],
        }
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "site": site,
        "label": label,
        "project_count": project_count,
        "mapping_file": mapping_file,
        "error_count": errors,
        "categories": cats,
    }


def write_csv(report: dict[str, Any], path: Path) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["category", "entity_id", "entity_name", "in_wave2_mapping", "wave2_project_count",
                    "sample_projects", "sources"])
        for cat in report["categories"].values():
            for it in cat["items"]:
                flag = "" if it["in_wave2_mapping"] is None else str(it["in_wave2_mapping"]).lower()
                w.writerow([cat["title"], it["id"], it["name"], flag, it["wave2_project_count"],
                            " ".join(it["wave2_project_keys"]), " ".join(it["sources"])])


def markdown_table(report: dict[str, Any]) -> str:
    has_mapping = bool(report.get("mapping_file"))
    lines = ["| 항목 | 건수 | 상세 목록 |", "|---|---|---|"]
    for cat in report["categories"].values():
        count = str(cat["count"])
        if has_mapping and cat["mapping_available"]:
            count = f"전체(Wave2 프로젝트 연결) {cat['count']} / Wave2 신규 매핑분 {cat['in_wave2_mapping_count']}"
        elif has_mapping:
            count = f"{cat['count']} (매핑 파일에 해당 유형 없음)"
        names = []
        for it in cat["items"]:
            n = it["name"].replace("|", "\\|")
            if has_mapping and it["in_wave2_mapping"] is False:
                n += " [매핑X]"
            names.append(n)
        lines.append(f"| {cat['title']} | {count} | {', '.join(names) if names else '-'} |")
    out = "\n".join(lines)
    if has_mapping:
        out += "\n\n[매핑X] = Wave2 ID 매핑 파일에 없는 Cloud ID (이전 Wave 잔존분 가능성)"
    return out


def print_summary(report: dict[str, Any]) -> None:
    print()
    print("=" * 72)
    print(f" 중복 Entity 추출 결과  ({report['label']}, 대상 프로젝트 {report['project_count']}개, 오류 {report['error_count']}건)")
    print("=" * 72)
    w = max(len(c["title"]) for c in report["categories"].values())
    for cat in report["categories"].values():
        extra = ""
        if cat["in_wave2_mapping_count"] is not None:
            extra = f"   (Wave2 신규 매핑분 {cat['in_wave2_mapping_count']})"
        print(f"  {cat['title']:<{w}}  {cat['count']:>5}{extra}")
    print("\n--- Confluence 표에 붙여 넣기 (Markdown) ---\n")
    print(markdown_table(report))
    print()


# ─────────────────────────────────────────────────────────────
#  실행
# ─────────────────────────────────────────────────────────────

def find_latest(patterns: Sequence[str]) -> Path | None:
    roots = [INPUT_DIR, Path.cwd(), env.ROOT / "local", env.DATA_DIR]
    hits: list[Path] = []
    for root in roots:
        if root.is_dir():
            for pat in patterns:
                hits += [p for p in root.rglob(pat) if p.is_file()]
    return max(hits, key=lambda p: p.stat().st_mtime) if hits else None


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", choices=["SANDBOX", "OPS"], type=str.upper, default="SANDBOX",
                    help="Jira Cloud 환경 (env의 JIRA_CLOUD_<target>_URL/ADMIN_EMAIL/API_TOKEN)")
    ap.add_argument("--summary-csv", type=Path, help="JCMA Summary_Post-migration report_Jira_*.csv")
    ap.add_argument("--mapping", type=Path, help="(선택) JCMA ID 매핑 zip/csv/폴더 (예: jira_mapping_20261212.zip)")
    ap.add_argument("--label", default="wave2", help="산출물 파일명 앞부분 (기본: wave2)")
    ap.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    ap.add_argument("--workers", type=int, default=6, help="동시 요청 스레드 수 (5~10 권장, 기본 6)")
    ap.add_argument("--rate", type=float, default=8.0, help="초당 최대 요청 수 (기본 8)")
    ap.add_argument("--sample", type=int, default=10, help="Entity별로 기록할 프로젝트 키 샘플 수")
    ap.add_argument("--only", help=f"일부 항목만 실행 (쉼표 구분): {','.join(CATEGORY_KEYS)}")
    return ap


def wizard(args: argparse.Namespace) -> argparse.Namespace:
    print("\n=== JCMA 이관 후 중복 Entity((migrated)) 추출 - 조회 전용 ===")
    args.target = ["SANDBOX", "OPS"][prompt_menu("Jira Cloud 환경", ["SANDBOX", "OPS"], 0)]
    found = find_latest(["Summary_Post-migration report_Jira_*.csv", "Summary_*.csv"])
    args.summary_csv = Path(prompt_value("Summary CSV 경로", str(found) if found else None, required=True)).expanduser()
    mfound = find_latest(["jira_mapping_*.zip", "*mapping*.zip"])
    m = prompt_value("ID 매핑 zip 경로 (없으면 엔터, '-' 입력 시 사용 안 함)", str(mfound) if mfound else None)
    args.mapping = Path(m).expanduser() if m and m != "-" else None
    args.label = prompt_value("산출물 이름 앞부분", args.label)
    args.workers = int(prompt_value("동시 요청 수 (5~10)", str(args.workers)))
    return args


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    interactive = argv is None and is_interactive()
    if interactive:
        args = wizard(args)
    if not args.summary_csv:
        found = find_latest(["Summary_Post-migration report_Jira_*.csv"])
        if not found:
            parser.error("--summary-csv 가 필요합니다 (인자 없이 실행하면 대화형으로 물어봅니다)")
        args.summary_csv = found
    args.summary_csv = args.summary_csv.resolve()
    if not args.summary_csv.is_file():
        parser.error(f"Summary CSV가 없습니다: {args.summary_csv}")
    if args.mapping:
        args.mapping = args.mapping.resolve()
        if not args.mapping.exists():
            parser.error(f"매핑 파일이 없습니다: {args.mapping}")
    args.workers = max(1, min(10, args.workers))
    only = set(CATEGORY_KEYS)
    if args.only:
        only = {s.strip().lower() for s in args.only.split(",") if s.strip()}
        bad = only - set(CATEGORY_KEYS)
        if bad:
            parser.error(f"알 수 없는 항목: {', '.join(sorted(bad))}")

    keys = read_project_keys(args.summary_csv)
    cloud = env.jira_cloud(args.target)
    prefix = f"JIRA_CLOUD_{args.target}"
    url = cloud["url"] or env.require(f"{prefix}_URL", f"Jira Cloud {args.target} URL")
    email = cloud["email"] or env.require(f"{prefix}_ADMIN_EMAIL", f"Jira Cloud {args.target} 관리자 이메일")
    token = cloud["token"] or env.require(f"{prefix}_API_TOKEN", f"Jira Cloud {args.target} API 토큰", secret=True)

    if interactive:
        print(f"\n  사이트       : {url}\n  대상 프로젝트: {len(keys)}개 ({args.summary_csv.name})"
              f"\n  ID 매핑      : {args.mapping or '사용 안 함'}\n  출력 폴더    : {args.output_dir}")
        if not confirm("조회를 시작할까요? (GET 요청만 보냅니다)"):
            return 1

    mapping = None
    if args.mapping:
        mapping = load_mapping(args.mapping)
        log("ID 매핑 파일에서 읽은 Entity 유형: " +
            (", ".join(f"{t}={len(v)}" for t, v in sorted(mapping.items())) or "(없음 - 형식을 확인해 주세요)"))

    args.output_dir.mkdir(parents=True, exist_ok=True)
    base = args.output_dir / f"{args.label}_duplicate_entities"
    errors = ErrorLog(base.with_name(base.name + "_errors.log"))
    client = CloudClient(url, email, token, rate=args.rate)
    started = time.monotonic()

    projects = resolve_projects(client, keys, errors)
    if not projects:
        log("조회할 프로젝트가 없습니다. 인증 정보와 대상 사이트를 확인해 주세요.")
        return 2
    result = Extractor(client, projects, args.workers, errors, only).run()
    covered = apply_mapping(result, mapping)
    report = build_report(result, site=url, label=args.label, project_count=len(projects),
                          mapping_file=str(args.mapping) if args.mapping else None, covered=covered,
                          sample=args.sample, errors=errors.count)
    if args.only:
        report["categories"] = {k: v for k, v in report["categories"].items() if k in only}

    json_path, csv_path, md_path = base.with_suffix(".json"), base.with_suffix(".csv"), base.with_suffix(".md")
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    write_csv(report, csv_path)
    md_path.write_text(markdown_table(report) + "\n", encoding="utf-8")

    print_summary(report)
    log(f"요청 {client.request_count}건 (재시도 {client.retry_count}건), {time.monotonic() - started:.0f}초")
    for p in (json_path, csv_path, md_path):
        log(f"저장: {p}")
    if errors.count:
        log(f"조회 실패 {errors.count}건 → {errors.path}")

    if interactive:
        opts = [("--target", args.target), ("--summary-csv", str(args.summary_csv)),
                ("--mapping", str(args.mapping) if args.mapping else ""), ("--label", args.label),
                ("--workers", str(args.workers))]
        print("\n다음에는 이 명령으로 바로 실행할 수 있습니다:")
        print("  " + command_line(str(Path(__file__).resolve().relative_to(env.ROOT)), opts))
    return 0 if not errors.count else 3


if __name__ == "__main__":
    sys.exit(main())
