"""Read-only Jira DC settings snapshot and Default Value-first migration policy."""
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(next(_p for _p in _Path(__file__).resolve().parents if (_p / "env.py").is_file())))
import env as _env  # noqa: E402  접속 정보는 루트 .env 하나 (env.py 가 os.environ 에 올림)
from datetime import datetime, timezone
from hashlib import sha256
from html import escape
from html.parser import HTMLParser
import json
import os
from pathlib import Path
from urllib.parse import quote
import re
import sys
import time
import threading
import xml.etree.ElementTree as ET

POLICY_VERSION = 2
SCRIPT_DIR = Path(__file__).resolve().parent


def load_cloud_field_mapping(mapping_path: Path | str | None = None) -> tuple[dict[str, str], Path | None]:
    """Jira DC customfield ID -> Jira Cloud customfield ID(숫자 문자열) 매핑을 로드합니다.

    Returns:
        tuple[dict[str, str], Path | None]: (매핑 딕셔너리, 로드된 매핑 파일 경로)
    """
    candidates = [
        Path(mapping_path) if mapping_path else None,
        SCRIPT_DIR / "id-mappings-jira-classic-customField.html",
        SCRIPT_DIR.parent / "id-mappings-jira-classic-customField.html",
        SCRIPT_DIR / "id-mappings.html",
        SCRIPT_DIR.parent.parent / "data" / "id-mappings.html",
    ]
    target_path = next((p for p in candidates if p and p.is_file()), None)
    if not target_path:
        return {}, None

    raw_mapping: dict[str, set[str]] = {}
    row_re = re.compile(
        r"jira/classic:customField\s*</td>\s*<td[^>]*>\s*(\d+)\s*</td>\s*<td[^>]*>\s*(\d+)\s*</td>",
        re.IGNORECASE | re.DOTALL,
    )
    try:
        with target_path.open("r", encoding="utf-8", errors="replace") as f:
            tail = ""
            while True:
                chunk = f.read(2 * 1024 * 1024)
                if not chunk:
                    break
                buf = tail + chunk
                for m in row_re.finditer(buf):
                    dc_id, cloud_id = m.group(1), m.group(2)
                    raw_mapping.setdefault(dc_id, set()).add(cloud_id)
                tail = buf[-512:]
    except Exception:
        return {}, target_path

    mapping: dict[str, str] = {}
    for dc_id, cloud_set in raw_mapping.items():
        chosen = sorted(cloud_set)[0]
        mapping[dc_id] = chosen
        mapping[f"customfield_{dc_id}"] = chosen

    return mapping, target_path


def load_cloud_env_urls(env_file: Path | str | None = None) -> dict[str, str]:
    """환경변수 및 루트 .env 에서 Jira Cloud 및 Data Center URL들을 로드합니다."""
    urls: dict[str, str] = {}

    candidates = []
    if env_file:
        candidates.append(Path(env_file))
    candidates.append(_env.env_file_path())  # 루트 .env
    target_keys = (
        "JIRA_CLOUD_SANDBOX_URL",
        "JIRA_CLOUD_OPS_URL",
        "JIRA_CLOUD_URL",
        "JIRA_DC_OPS_URL",
        "JIRA_DC_STG_URL",
        "JIRA_DC_URL",
        "OPS_JIRA_URL",
        "STG_JIRA_URL",
    )
    for cand in candidates:
        if not cand or not cand.is_file():
            continue
        try:
            for line in cand.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, val = line.split("=", 1)
                k = k.strip()
                if k in target_keys and k not in urls:
                    val = val.strip().strip("'").strip('"').rstrip("/")
                    if val.startswith(("https://", "http://")):
                        urls[k] = val
        except Exception:
            pass

    for key in target_keys:
        if key not in urls:
            val = os.getenv(key)
            if val:
                cleaned = val.strip().strip("'").strip('"').rstrip("/")
                if cleaned.startswith(("https://", "http://")):
                    urls[key] = cleaned

    return urls


def resolve_dc_url(urls: dict[str, str], env: str = 'ops', explicit_url: str | None = None) -> str:
    """Jira DC 환경(ops/stg)에 따른 Base URL을 판별합니다."""
    if explicit_url:
        cleaned = explicit_url.strip().strip("'").strip('"').rstrip("/")
        if cleaned.startswith(("https://", "http://")):
            return cleaned
        return explicit_url.strip().rstrip("/")
    env_lower = (env or 'ops').strip().lower()
    if env_lower == 'stg':
        return urls.get('JIRA_DC_STG_URL') or urls.get('STG_JIRA_URL') or urls.get('JIRA_DC_URL') or ''
    return urls.get('JIRA_DC_OPS_URL') or urls.get('OPS_JIRA_URL') or urls.get('JIRA_DC_URL') or ''


def build_dc_custom_field_url(base_url: str | None, field_id: str | None) -> str:
    """Jira Data Center 커스텀 필드 기본값 설정 URL을 생성합니다.

    예: https://jira-ops.example.com/secure/admin/ConfigureCustomField!default.jspa?customFieldId=13164
    """
    if not base_url or not field_id:
        return ""
    num_id = str(field_id).replace("customfield_", "").strip()
    if not num_id.isdigit():
        return ""
    return f"{base_url.rstrip('/')}/secure/admin/ConfigureCustomField!default.jspa?customFieldId={num_id}"


def build_dc_edit_custom_field_url(base_url: str | None, field_id: str | None) -> str:
    """Jira Data Center 커스텀 필드 자체 속성(이름, 설명, 검색 템플릿 등) 수정 URL을 생성합니다.

    예: https://jira-ops.example.com/secure/admin/EditCustomField!default.jspa?id=13164
    """
    if not base_url or not field_id:
        return ""
    num_id = str(field_id).replace("customfield_", "").strip()
    if not num_id.isdigit():
        return ""
    return f"{base_url.rstrip('/')}/secure/admin/EditCustomField!default.jspa?id={num_id}"


def build_dc_edit_renderer_url(base_url: str | None, layout_id: str | int | None, field_id: str | None) -> str:
    """Jira Data Center 필드 구성(Field Layout) 항목 Renderer 수정 화면 URL을 생성합니다.

    예: https://jira-ops.example.com/secure/admin/EditFieldLayoutItemRenderer!default.jspa?id=10000&fieldId=customfield_13164
    """
    if not base_url or not layout_id or not field_id:
        return ""
    lid = str(layout_id).strip()
    fid = str(field_id).strip()
    if not lid or not fid:
        return ""
    return f"{base_url.rstrip('/')}/secure/admin/EditFieldLayoutItemRenderer!default.jspa?id={lid}&fieldId={fid}"


def build_dc_field_layout_url(base_url: str | None, layout_id: str | int | None = None) -> str:
    """Jira Data Center 필드 구성(Field Layout) 설정 화면 URL을 생성합니다.

    layout_id가 제공되면 해당 구성 편집 화면 URL 반환:
    https://jira-ops.example.com/secure/admin/ConfigureFieldLayout!default.jspa?id=10000
    layout_id가 없으면 전체 필드 구성 목록 화면 URL 반환:
    https://jira-ops.example.com/secure/admin/ViewFieldLayouts.jspa
    """
    if not base_url:
        return ""
    if layout_id:
        lid = str(layout_id).strip()
        if lid:
            return f"{base_url.rstrip('/')}/secure/admin/ConfigureFieldLayout!default.jspa?id={lid}"
    return f"{base_url.rstrip('/')}/secure/admin/ViewFieldLayouts.jspa"


def build_cloud_custom_field_url(base_url: str | None, cloud_field_id: str | None) -> str:
    """Jira Cloud 커스텀 필드 기본값 설정 URL을 생성합니다.

    예: https://hmg-mig-test-sandbox3.atlassian.net/secure/admin/ConfigureCustomField!default.jspa?customFieldId=17857
    """
    if not base_url or not cloud_field_id:
        return ""
    num_id = str(cloud_field_id).replace("customfield_", "").strip()
    if not num_id.isdigit():
        return ""
    return f"{base_url.rstrip('/')}/secure/admin/ConfigureCustomField!default.jspa?customFieldId={num_id}"


def build_cloud_edit_renderer_url(base_url: str | None, cloud_field_id: str | None, layout_id: str | int = 10000) -> str:
    """Jira Cloud 필드 구성(Field Configuration) 항목 Renderer 수정 화면 URL을 생성합니다.

    예: https://hmg-mig-test-sandbox3.atlassian.net/secure/admin/EditFieldLayoutItemRenderer!default.jspa?id=10000&fieldId=customfield_17857
    """
    if not base_url or not cloud_field_id:
        return ""
    num_id = str(cloud_field_id).replace("customfield_", "").strip()
    if not num_id.isdigit():
        return ""
    lid = str(layout_id).strip() or "10000"
    return f"{base_url.rstrip('/')}/secure/admin/EditFieldLayoutItemRenderer!default.jspa?id={lid}&fieldId=customfield_{num_id}"


def build_cloud_field_configurations_url(base_url: str | None) -> str:
    """Jira Cloud 필드 구성(Field Configurations) 관리 화면 URL을 생성합니다.

    예: https://hmg-mig-test-sandbox3.atlassian.net/jira/settings/issues/field-configurations
    """
    if not base_url:
        return ""
    return f"{base_url.rstrip('/')}/jira/settings/issues/field-configurations"


def build_cloud_project_fields_url(base_url: str | None, project_key: str | None) -> str:
    """프로젝트의 Cloud 필드 설정 화면 URL을 생성합니다."""
    if not base_url or not project_key or not str(project_key).strip():
        return ""
    return f"{base_url.rstrip('/')}/jira/software/c/projects/{quote(str(project_key).strip(), safe='')}/settings/fields"


def build_cloud_edit_custom_field_url(base_url: str | None, cloud_field_id: str | None) -> str:
    """Jira Cloud 커스텀 필드 자체 속성(이름, 설명 등) 수정 화면 URL을 생성합니다.

    예: https://hmg-mig-test-sandbox3.atlassian.net/secure/admin/EditCustomField!default.jspa?id=17857
    """
    if not base_url or not cloud_field_id:
        return ""
    num_id = str(cloud_field_id).replace("customfield_", "").strip()
    if not num_id.isdigit():
        return ""
    return f"{base_url.rstrip('/')}/secure/admin/EditCustomField!default.jspa?id={num_id}"


def build_layout_and_renderer_resolver(snapshot: dict):
    """스냅샷의 renderer_schemes, renderer_items, default_layout_ids로부터
    (project_key, field_id, issue_type_id)에 해당하는 (layout_id, renderer)를 O(1)로 조회하는 함수를 반환합니다.
    """
    schemes_by_project: dict[str, list] = {}
    for r in snapshot.get('renderer_schemes', []):
        pkey = r.get('project_key')
        if pkey:
            schemes_by_project.setdefault(str(pkey), []).append(r)

    items_by_layout_field: dict[tuple[str, str], list] = {}
    for r in snapshot.get('renderer_items', []):
        lid = str(r.get('layout_id') or '')
        fid = str(r.get('field_id') or '')
        if lid and fid:
            items_by_layout_field.setdefault((lid, fid), []).append(r.get('renderer'))

    default_layouts = [str(x) for x in snapshot.get('default_layout_ids', []) if x is not None]

    def resolver(project_key: str | None, field_id: str | None, issue_type_id=None) -> tuple[str | None, str | None]:
        if not project_key or not field_id:
            return None, None
        rows = schemes_by_project.get(str(project_key), [])
        schemes = {str(r['scheme_id']) for r in rows if r.get('scheme_id') is not None}
        layouts = []
        if not schemes:
            layouts = list(default_layouts)
        else:
            matches = [r for r in rows if str(r.get('issue_type_id') or '') == str(issue_type_id or '')]
            if not matches:
                matches = [r for r in rows if is_all_type(r.get('issue_type_id'))]
            layouts = [str(r['layout_id']) for r in matches if r.get('layout_id') is not None]
            if not layouts:
                layouts = list(default_layouts)

        layout_id = str(layouts[0]) if layouts else None
        renderer = None
        if layout_id and (layout_id, str(field_id)) in items_by_layout_field:
            vals = items_by_layout_field[(layout_id, str(field_id))]
            renderer = vals[0] if vals else None

        return layout_id, renderer

    return resolver


def enrich_snapshot_dc_urls(snapshot: dict, dc_url: str | None = None) -> None:
    """스냅샷의 기본값 행들에 Jira DC 메타데이터(layout/renderer) 및 DC 설정 확인 URL을 주입합니다.
    ※ 주의: DC는 운영 원본 환경이므로 수정하지 않고 조회/확인 용도로만 사용됩니다.
    """
    resolver = build_layout_and_renderer_resolver(snapshot)
    for row in snapshot.get('defaults', []):
        dc_field = row.get('field_id', '')
        pkey = row.get('project_key', '')
        itype = row.get('issue_type_id')

        # layout_id 및 renderer 보강 (DC 원본 상태 확인용)
        if not row.get('layout_id') or not row.get('renderer'):
            lid, rdr = resolver(pkey, dc_field, itype)
            if lid and not row.get('layout_id'):
                row['layout_id'] = lid
            if rdr and not row.get('renderer'):
                row['renderer'] = rdr

        if not dc_url or not dc_field:
            continue

        if not row.get('dc_config_url'):
            row['dc_config_url'] = build_dc_custom_field_url(dc_url, dc_field)


def enrich_snapshot_cloud_urls(snapshot: dict, cloud_info: dict | None = None) -> None:
    """스냅샷의 기본값 행들에 Jira Cloud URL(기본값 설정, 필드 속성 수정, Renderer 수정, 필드 구성)을 주입합니다."""
    info = cloud_info or snapshot.get('cloud_info') or {}
    cloud_env = info.get('env') or ('both' if info.get('sandbox_url') and info.get('ops_url') else ('sandbox' if info.get('sandbox_url') else ('ops' if info.get('ops_url') else 'none')))
    sandbox_url = info.get('sandbox_url', '')
    ops_url = info.get('ops_url', '')
    custom_url = info.get('custom_url', '')
    mapping = info.get('mapping') or {}

    for row in snapshot.get('defaults', []):
        dc_field = row.get('field_id', '')
        cloud_id = row.get('cloud_field_id') or mapping.get(dc_field)
        if not cloud_id:
            continue

        if not row.get('cloud_field_id'):
            row['cloud_field_id'] = f"customfield_{cloud_id}" if not str(cloud_id).startswith("customfield_") else str(cloud_id)
        num_id = str(cloud_id).replace("customfield_", "").strip()
        if not num_id.isdigit():
            continue

        # Sandbox URLs
        if sandbox_url:
            row['cloud_sandbox_url'] = build_cloud_custom_field_url(sandbox_url, num_id)
            row['cloud_sandbox_edit_renderer_url'] = build_cloud_edit_renderer_url(sandbox_url, num_id)
            row['cloud_sandbox_field_layouts_url'] = build_cloud_custom_field_url(sandbox_url, num_id)
            row['cloud_sandbox_edit_field_url'] = build_cloud_edit_custom_field_url(sandbox_url, num_id)

        # Cloud Ops URLs
        if ops_url:
            row['cloud_ops_url'] = build_cloud_custom_field_url(ops_url, num_id)
            row['cloud_ops_edit_renderer_url'] = build_cloud_edit_renderer_url(ops_url, num_id)
            row['cloud_ops_field_layouts_url'] = build_cloud_custom_field_url(ops_url, num_id)
            row['cloud_ops_edit_field_url'] = build_cloud_edit_custom_field_url(ops_url, num_id)

        # Active Primary URLs (for table columns)
        target_base = custom_url if cloud_env == 'custom' else (
            sandbox_url if cloud_env == 'sandbox' else (
                ops_url if cloud_env == 'ops' else (sandbox_url or ops_url or custom_url)
            )
        )
        if target_base:
            if not row.get('cloud_config_url'):
                row['cloud_config_url'] = build_cloud_custom_field_url(target_base, num_id)
            if not row.get('cloud_edit_renderer_url'):
                row['cloud_edit_renderer_url'] = build_cloud_edit_renderer_url(target_base, num_id)
            row['cloud_field_layouts_url'] = build_cloud_custom_field_url(target_base, num_id)
            if not row.get('cloud_edit_field_url'):
                row['cloud_edit_field_url'] = build_cloud_edit_custom_field_url(target_base, num_id)


class SnapshotHtmlParser(HTMLParser):
    """기존 SQL 결과 HTML 테이블을 파싱하여 스냅샷 row 리스트를 복원합니다."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_row = False
        self.cell = None
        self.row = []
        self.headers = None
        self.rows = []

    def handle_starttag(self, tag, attrs):
        if tag == 'tr':
            self.in_row, self.row = True, []
        elif self.in_row and tag in ('th', 'td'):
            self.cell = []
        elif self.cell is not None and tag == 'br':
            self.cell.append('\n')

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ('th', 'td') and self.cell is not None:
            self.row.append(''.join(self.cell).strip())
            self.cell = None
        elif tag == 'tr' and self.in_row:
            if self.row:
                if self.headers is None:
                    row_lower = [c.lower() for c in self.row]
                    if any(k in row_lower for k in ('field_id', 'dc 필드 id', 'default_value_xml', 'project_key')):
                        self.headers = self.row
                elif self.headers and len(self.row) == len(self.headers):
                    self.rows.append(dict(zip(self.headers, self.row)))
            self.in_row = False


def parse_html_to_snapshot(html_path: Path | str, environment: str = 'ops', target_projects=None) -> dict:
    """기존 SQL 결과 HTML 파일로부터 DB 접속 없이 snapshot 딕셔너리를 생성합니다."""
    parser = SnapshotHtmlParser()
    with Path(html_path).open(encoding='utf-8', errors='replace') as f:
        while chunk := f.read(65536):
            parser.feed(chunk)
    parser.close()

    label_map = {
        '프로젝트': 'project_key',
        '프로젝트명': 'project_name',
        'dc 필드 id': 'field_id',
        'field id': 'field_id',
        '필드 id': 'field_id',
        'field_id': 'field_id',
        '필드명': 'field_name',
        'field name': 'field_name',
        'field_name': 'field_name',
        '필드 타입': 'field_type',
        'field type': 'field_type',
        'field_type': 'field_type',
        'cloud 필드 id': 'cloud_field_id',
        'cloud_field_id': 'cloud_field_id',
        '컨텍스트 id': 'context_id',
        'context id': 'context_id',
        'context_id': 'context_id',
        '컨텍스트명': 'context_name',
        'context name': 'context_name',
        'context_name': 'context_name',
        '적용 범위': 'context_scope',
        'context scope': 'context_scope',
        'context_scope': 'context_scope',
        '이슈 유형': 'issue_type_id',
        'issue type': 'issue_type_id',
        'issue_type_id': 'issue_type_id',
        'field config id': 'field_configuration_id',
        'field_configuration_id': 'field_configuration_id',
        'field config명': 'field_configuration_name',
        'field_configuration_name': 'field_configuration_name',
        '기본값 id': 'default_value_id',
        'default value id': 'default_value_id',
        'default_value_id': 'default_value_id',
        '상태': 'value_state',
        'value_state': 'value_state',
        '기본값 xml': 'default_value_xml',
        'default_value_xml': 'default_value_xml',
        'create 화면 포함 여부': 'on_create_screen',
        'create 화면 포함': 'on_create_screen',
        'create 화면': 'on_create_screen',
        'on_create_screen': 'on_create_screen',
        'create 화면명': 'create_screen_name',
        'create_screen_name': 'create_screen_name',
        'create 탭명': 'create_screen_tab',
        'create_screen_tab': 'create_screen_tab',
        '현재 renderer': 'renderer',
        'renderer': 'renderer',
        '렌더러': 'renderer',
        '현재 렌더러': 'renderer',
        'renderer 수정 링크': 'dc_edit_renderer_url',
        'dc_renderer_url': 'dc_edit_renderer_url',
        'jira dc 설정 링크': 'dc_config_url',
        'dc 커스텀 필드 설정': 'dc_config_url',
        'dc_config_url': 'dc_config_url',
        'field layout id': 'layout_id',
        'layout id': 'layout_id',
        'layout_id': 'layout_id',
    }

    target_set = {p.upper() for p in target_projects} if target_projects else None
    normalized_rows = []
    projects = set()
    for raw in parser.rows:
        row = {}
        for k, v in raw.items():
            norm_k = label_map.get(k.strip().lower(), k.strip())
            row[norm_k] = v
        pkey = row.get('project_key')
        if pkey:
            pkey_upper = str(pkey).upper()
            if target_set and pkey_upper not in target_set:
                continue
            projects.add(pkey)
        elif target_set:
            continue

        if 'on_create_screen' in row and row['on_create_screen'] is not None:
            val_s = str(row['on_create_screen']).strip().lower()
            if '포함' in val_s or val_s in ('true', '1', 'yes', 'y'):
                row['on_create_screen'] = True
            elif '누락' in val_s or val_s in ('false', '0', 'no', 'n'):
                row['on_create_screen'] = False
            elif val_s in ('-', '', 'none', 'null'):
                row['on_create_screen'] = None

        if is_non_html_row(row):
            row['value_state'] = 'EMPTY'
        elif 'value_state' not in row or not row['value_state']:
            row['value_state'] = default_state(row)
        normalized_rows.append(row)

    checked = sorted(target_set & {p.upper() for p in projects} if target_set else projects)
    return dict(
        schema_version=1,
        complete=True,
        environment=environment,
        checked_projects=checked,
        defaults=normalized_rows,
        default_layout_ids=[],
        renderer_schemes=[],
        renderer_items=[],
        issue_type_ids=[],
    )


def source_identity(config):
    return sha256(json.dumps([str(config.get(k, '')) for k in ('host', 'port', 'database')]).encode()).hexdigest()


def save_snapshot_json_stream(path, data, progress=None):
    """대용량 스냅샷 데이터를 메모리 폭증 없이 배열 항목 단위로 스트리밍 저장합니다."""
    emit = progress or (lambda msg: None)
    is_large = any(
        key in data and isinstance(data[key], list) and len(data[key]) > 50
        for key in ('defaults', 'renderer_schemes', 'renderer_items', 'create_screen_items')
    )
    if not is_large:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2, default=str)
            f.write('\n')
        return

    keys_order = [
        'schema_version', 'complete', 'environment', 'source_identity',
        'captured_at', 'capture_started_at', 'consistency',
        'checked_projects', 'cloud_info', 'default_layout_ids',
        'issue_type_ids', 'defaults', 'renderer_schemes', 'renderer_items'
    ]
    all_keys = [k for k in keys_order if k in data] + [k for k in data if k not in keys_order]

    with open(path, 'w', encoding='utf-8') as f:
        f.write('{\n')
        total_keys = len(all_keys)
        for k_idx, key in enumerate(all_keys):
            val = data[key]
            comma = ',' if k_idx < total_keys - 1 else ''

            if key in ('defaults', 'renderer_schemes', 'renderer_items', 'create_screen_items') and isinstance(val, list):
                total_items = len(val)
                emit(f"JSON 직렬화 진행 중: {key} ({total_items:,}건) 스트리밍 시작...")
                f.write(f'  "{key}": [\n')
                log_step = max(5000, total_items // 10) if total_items > 0 else 5000
                for item_idx, item in enumerate(val):
                    item_comma = ',' if item_idx < total_items - 1 else ''
                    f.write('    ' + json.dumps(item, ensure_ascii=False, default=str) + item_comma + '\n')
                    if (item_idx + 1) % log_step == 0 or (item_idx + 1) == total_items:
                        pct = (item_idx + 1) / total_items * 100 if total_items > 0 else 100.0
                        emit(f"  └ {key} 기록 진행: {item_idx + 1:,}/{total_items:,}건 ({pct:.1f}%)")
                f.write(f'  ]{comma}\n')
            else:
                dumped = json.dumps(val, ensure_ascii=False, default=str)
                f.write(f'  "{key}": {dumped}{comma}\n')
        f.write('}\n')


def save_snapshot_jsonl(path, data, progress=None):
    """대용량 스냅샷 데이터를 JSONL(JSON Lines) 형식으로 행 단위 스트리밍 저장합니다."""
    emit = progress or (lambda msg: None)
    meta = {k: v for k, v in data.items() if k not in ('defaults', 'renderer_schemes', 'renderer_items', 'create_screen_items')}
    meta['_type'] = 'metadata'

    with open(path, 'w', encoding='utf-8') as f:
        f.write(json.dumps(meta, ensure_ascii=False, default=str) + '\n')
        for key in ('defaults', 'renderer_schemes', 'renderer_items', 'create_screen_items'):
            items = data.get(key, [])
            if not isinstance(items, list) or not items:
                continue
            total_items = len(items)
            emit(f"JSONL 직렬화 진행 중: {key} ({total_items:,}건) 스트리밍 시작...")
            row_type = {'defaults': 'default', 'renderer_schemes': 'renderer_scheme', 'renderer_items': 'renderer_item', 'create_screen_items': 'create_screen_item'}[key]
            log_step = max(5000, total_items // 10) if total_items > 0 else 5000
            for idx, item in enumerate(items):
                item_copy = dict(item)
                item_copy['_type'] = row_type
                f.write(json.dumps(item_copy, ensure_ascii=False, default=str) + '\n')
                if (idx + 1) % log_step == 0 or (idx + 1) == total_items:
                    pct = (idx + 1) / total_items * 100 if total_items > 0 else 100.0
                    emit(f"  └ {key} 기록 진행: {idx + 1:,}/{total_items:,}건 ({pct:.1f}%)")


def save_snapshot(path, data, progress=None, format=None):
    """스냅샷을 지정된 형식(JSON 또는 JSONL)으로 스트리밍 저장하고 진행률 및 최종 크기를 로그에 출력합니다."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    emit = progress or (lambda msg: None)
    temporary = path.with_suffix(path.suffix + '.tmp')

    fmt = (format or ('jsonl' if str(path).lower().endswith('.jsonl') else 'json')).lower()
    start_time = time.monotonic()
    emit(f"스냅샷 저장 시작: {path.name} (형식: {fmt.upper()})")
    if fmt == 'jsonl':
        save_snapshot_jsonl(temporary, data, progress=emit)
    else:
        save_snapshot_json_stream(temporary, data, progress=emit)

    temporary.replace(path)
    file_size_mb = path.stat().st_size / (1024 * 1024)
    elapsed = time.monotonic() - start_time
    emit(f"스냅샷 저장 완료: {path.name} ({file_size_mb:.1f} MB / {elapsed:.1f}초)")


def save_json(path, data, progress=None):
    """기존 save_json 호출과의 완벽한 호환성을 유지하며 스트리밍 저장 및 진행률 로그를 지원합니다."""
    save_snapshot(path, data, progress=progress, format='jsonl' if str(path).lower().endswith('.jsonl') else 'json')


def save_jsonl(path, data, progress=None):
    """스냅샷 데이터를 JSONL(JSON Lines) 형식으로 저장합니다."""
    save_snapshot(path, data, progress=progress, format='jsonl')


class ValueText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.structure = False

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag in ('img', 'table', 'iframe', 'object', 'input', 'hr'):
            self.structure = True


NON_HTML_XML_TAGS = frozenset({
    'long', 'double', 'float', 'integer', 'int', 'short', 'byte',
    'boolean', 'timestamp', 'date', 'null', 'list', 'collection', 'set', 'map',
})

NON_HTML_FIELD_TYPE_KEYWORDS = (
    ':select', ':radiobuttons', ':multicheckboxes', ':multiselect',
    ':cascadingselect', ':float', ':datepicker', ':datetime',
    ':labels', ':version', ':multiversion', ':project',
    ':userpicker', ':multiuserpicker', ':grouppicker', ':multigrouppicker', ':url'
)


def is_non_html_xml(value):
    """Jira Data Center genericconfiguration DefaultValue XML이 non-HTML 타입(long, double 등)인지 판별."""
    if value is None:
        return False
    if isinstance(value, ET.Element):
        root = value
    else:
        text = str(value).strip()
        if not text:
            return False
        try:
            root = ET.fromstring(text)
        except (ET.ParseError, ValueError):
            return False

    tag = root.tag.lower()
    if tag in NON_HTML_XML_TAGS:
        return True

    # 컬렉션 자식 요소 검사 (<list><long>...</long></list> 등)
    children = list(root)
    if children and all(child.tag.lower() in NON_HTML_XML_TAGS for child in children):
        return True

    return False


def is_non_html_row(row):
    """행의 field_type 또는 default_value_xml이 명백히 비-HTML(선택 목록, 숫자 등)인지 판별."""
    if not isinstance(row, dict):
        return False
    ftype = str(row.get('field_type') or '').strip().lower()
    if ftype and any(k in ftype for k in NON_HTML_FIELD_TYPE_KEYWORDS):
        return True
    xml = row.get('default_value_xml')
    if xml and is_non_html_xml(xml):
        return True
    return False


def default_state(row):
    """Do not interpret unknown XML representations as absence of a default,
    but treat recognized non-HTML types (<long>, <double>, etc.) as EMPTY."""
    if is_non_html_row(row):
        return 'EMPTY'
    if row.get('value_state') in ('EMPTY', 'PRESENT', 'UNKNOWN'):
        return row['value_state']
    if row.get('field_configuration_id') is None:
        return 'UNKNOWN'
    if row.get('default_value_id') is None:
        return 'EMPTY'
    value = row.get('default_value_xml')
    if value is None:
        return 'UNKNOWN'
    if not str(value).strip():
        return 'EMPTY'
    try:
        root = ET.fromstring(value)
    except (ET.ParseError, ValueError):
        return 'UNKNOWN'
    if root.tag == 'null' and not list(root) and not (root.text or '').strip():
        return 'EMPTY'
    if is_non_html_xml(root):
        return 'EMPTY'
    if root.tag != 'string' or list(root):
        # Non-text types/custom providers need a type-specific interpretation.
        return 'UNKNOWN'
    text = root.text or ''
    parser = ValueText()
    parser.feed(text)
    return 'PRESENT' if parser.structure or ''.join(parser.parts).replace('\xa0', ' ').strip() else 'EMPTY'


HTML_TAG_NAMES = (
    r"p|br|hr|div|span|h[1-6]|"
    r"table|thead|tbody|tfoot|tr|th|td|caption|colgroup|col|"
    r"ul|ol|li|dl|dt|dd|"
    r"b|strong|i|em|u|s|strike|del|ins|sub|sup|small|big|mark|font|center|"
    r"blockquote|pre|code|kbd|samp|var|q|cite|"
    r"a|img|iframe|video|audio|source|picture|figure|figcaption|"
    r"section|article|header|footer|nav|aside|main|address|"
    r"style|bdo|bdi|ruby|rt|rp|"
    r"jeditor"
)

HTML_CONTENT_RE = re.compile(
    r"(?:"
    r"</?(?:" + HTML_TAG_NAMES + r")(?:\s+[^>]*?>|/?>)|"
    r"&lt;/?(?:" + HTML_TAG_NAMES + r")(?:\s+[^&>]*?&gt;|/?&gt;)|"
    r"jeditor"
    r")",
    re.IGNORECASE | re.DOTALL,
)


def has_html_content(value) -> bool:
    """텍스트 또는 XML 값 내에 실제 HTML 태그나 JEditor 마크업이 포함되어 있는지 판별합니다."""
    if value is None:
        return False
    text = str(value).strip()
    if not text:
        return False
    return bool(HTML_CONTENT_RE.search(text))


def has_default_content(row: dict) -> bool:
    """보고서에서 실제 값이 없는 설정을 제외한다. 스냅샷의 컨텍스트 근거는 보존한다."""
    value = row.get('default_value_xml')
    if value is None or not str(value).strip():
        return False
    text = str(value).strip()
    try:
        root = ET.fromstring(text)
    except (ET.ParseError, ValueError):
        # 알 수 없는 형식은 내용이 없다고 단정하지 않는다.
        return True
    if root.tag == 'null' and not list(root) and not (root.text or '').strip():
        return False
    if root.tag == 'string' and not list(root):
        content = root.text or ''
    elif has_html_content(text):
        content = text
    elif root.tag in NON_HTML_XML_TAGS and not list(root):
        return bool((root.text or '').strip())
    else:
        return True
    parser = ValueText()
    parser.feed(content)
    return bool(parser.structure or ''.join(parser.parts).replace('\xa0', ' ').strip())


def is_html_target_row(row: dict) -> bool:
    """행의 기본값이 실제 HTML/JEditor 콘텐츠를 포함하는 마이그레이션 대상인지 판별합니다."""
    if not isinstance(row, dict):
        return False
    if is_non_html_row(row) or not has_default_content(row):
        return False
    xml = row.get('default_value_xml')
    if not xml or not has_html_content(xml):
        return False
    return default_state(row) != 'EMPTY'


def resolve_target_projects(projects_arg=None, filter_arg=None, default_file=None) -> list[str]:
    """
    프로젝트 키 목록을 해결합니다.
    1. filter_arg 가 지정된 경우 (최우선):
       - 쉼표/세미콜론/공백 구분 문자열 파싱 (예: "ATCU,BDD" 또는 "ATCU BDD")
    2. projects_arg 가 지정된 경우:
       - Path 또는 문자열이 실제 파일로 존재하면 해당 파일 내 라인 파싱 (# 주석 무시)
       - 파일이 아니면 직접 입력한 프로젝트 키(들)로 간주하여 쉼표/세미콜론/공백 구분 파싱
    3. 둘 다 없으면:
       - default_file 이 지정되어 있고 파일로 존재하면 파일 내 라인 파싱
       - 없으면 빈 리스트 [] 반환

    모든 키는 대문자로 변환되고, 정렬되며, 중복이 제거됩니다.
    유효하지 않은 프로젝트 키 형식(영문/숫자/언더스코어/하이픈 외)이 포함된 경우 ValueError를 발생시킵니다.
    """
    raw_projects = []
    if filter_arg:
        raw_projects = re.split(r'[,;\s]+', str(filter_arg).strip())
    elif projects_arg:
        p_path = Path(str(projects_arg))
        if p_path.is_file():
            text = p_path.read_text(encoding='utf-8-sig', errors='replace')
            lines = [line.split('#', 1)[0].strip() for line in text.splitlines()]
            raw_projects = [line for line in lines if line]
        else:
            raw_projects = re.split(r'[,;\s]+', str(projects_arg).strip())
    elif default_file:
        d_path = Path(str(default_file))
        if d_path.is_file():
            text = d_path.read_text(encoding='utf-8-sig', errors='replace')
            lines = [line.split('#', 1)[0].strip() for line in text.splitlines()]
            raw_projects = [line for line in lines if line]

    cleaned = [p.strip().upper() for p in raw_projects if p and p.strip()]
    if not cleaned:
        return []

    # 프로젝트 키 유효성 검증
    invalid = [p for p in cleaned if not re.fullmatch(r'[A-Z0-9_-]+', p)]
    if invalid:
        raise ValueError(f"유효하지 않은 프로젝트 키 형식입니다: {', '.join(invalid)}")

    return sorted(dict.fromkeys(cleaned))


def annotate_create_screen(row, screen_rows, query_ok=True):
    """DC 화면 스킴 평가. 명시적 이슈 유형 설정이 기본 매핑보다 우선한다."""
    row.update(on_create_screen=None, create_screen_name='', create_screen_tab='',
               create_screen_check_version=3, create_screen_check_scope='DC',
               create_screen_check_reason='Create 화면 연결 확인 불가')
    if not query_ok:
        row['create_screen_check_reason'] = 'Create 화면 조회 실패'
        return
    schemes = {str(r['screen_scheme_id']) for r in screen_rows if r.get('screen_scheme_id') is not None}
    if len(schemes) != 1:
        row['create_screen_check_reason'] = '프로젝트 화면 스킴 미연결 또는 중복'
        return
    def type_key(value):
        value = str(value or '').strip().upper()
        return '' if value in ('', '0', '-1', 'ALL') else value
    routes = {}
    for scr in screen_rows:
        if scr.get('route_id') is not None:
            routes.setdefault(type_key(scr.get('issue_type_id')), []).append(scr)
    issue_type = type_key(row.get('issue_type_id'))
    selected = ([routes[issue_type]] if issue_type in routes else [routes['']] if '' in routes else []) if issue_type else list(routes.values())
    if not selected:
        row['create_screen_check_reason'] = '적용할 이슈 유형 화면 매핑 없음'
        return
    states, matched = [], []
    for route in selected:
        route_ids = {str(r['route_id']) for r in route}
        screens = {str(r['screen_id']) for r in route if r.get('screen_id') is not None}
        if len(route_ids) != 1 or len(screens) != 1 or any(r.get('screen_id') is None for r in route):
            states.append(None)
            continue
        found = [r for r in route if r.get('field_id') == row.get('field_id')]
        states.append(bool(found))
        matched.extend(found)
    if all(state is True for state in states):
        row['on_create_screen'] = True
        row['create_screen_check_reason'] = '적용 화면에 배치됨' if issue_type else '화면 스킴의 모든 설정 경로에 배치됨'
    elif all(state is False for state in states):
        row['on_create_screen'] = False
        row['create_screen_check_reason'] = '적용 Create 화면에 필드 없음'
    else:
        row['create_screen_check_reason'] = '일부 화면에만 배치되었거나 화면 연결 확인 불가'
    row['create_screen_name'] = ', '.join(sorted({r['screen_name'] for r in matched if r.get('screen_name')}))
    row['create_screen_tab'] = ', '.join(sorted({r['tab_name'] for r in matched if r.get('tab_name')}))


def is_create_screen_target_row(row):
    return row.get('create_screen_check_version') == 3 and row.get('on_create_screen') is True


def collect_snapshot(config, projects, environment, sql_path=None, *, batch_size=20,
                     cooldown=0.5, query_timeout=120, progress=None):
    import pymysql
    if not projects or batch_size < 1 or cooldown < 0 or query_timeout < 1:
        raise ValueError('프로젝트 및 배치/대기/시간제한 설정을 확인하세요.')
    emit = progress or (lambda message: None)
    sql = Path(sql_path or SCRIPT_DIR / 'jeditor_default_values_all.sql').read_text(encoding='utf-8')
    if '__PROJECT_PLACEHOLDERS__' not in sql:
        raise ValueError('SQL에 프로젝트 범위 마커가 없습니다.')
    start = time.monotonic()
    captured_start = datetime.now(timezone.utc).isoformat()
    emit('DB 연결 시작 (단일 연결, 순차 조회)')
    conn = pymysql.connect(**config, charset='utf8mb4', cursorclass=pymysql.cursors.SSDictCursor,
                           connect_timeout=20, read_timeout=query_timeout + 30, write_timeout=30)
    try:
        with conn.cursor() as cursor:
            def query(label, statement, params=()):
                query_start = time.monotonic()
                rows = []
                done = threading.Event()
                def heartbeat():
                    while not done.wait(10):
                        emit(f'{label}: 진행 중, 수신 {len(rows):,}행 / {time.monotonic() - query_start:.1f}초')
                thread = threading.Thread(target=heartbeat, daemon=True)
                emit(f'{label}: 시작')
                thread.start()
                try:
                    cursor.execute(statement, params)
                    while True:
                        chunk = cursor.fetchmany(500)
                        if not chunk:
                            break
                        rows.extend(chunk)
                except Exception:
                    emit(f'{label}: 실패 ({time.monotonic() - query_start:.1f}초)')
                    raise
                finally:
                    done.set()
                    thread.join()
                emit(f'{label}: 완료 {len(rows):,}행 / {time.monotonic() - query_start:.1f}초')
                return rows

            version = query('DB 버전 확인', 'SELECT VERSION() AS version')[0]['version']
            query('읽기 전용 세션 설정', 'SET SESSION TRANSACTION READ ONLY')
            # Server-side limit actually stops expensive SELECTs; socket timeout alone does not.
            if 'mariadb' in version.lower():
                query('쿼리 시간 제한 설정', 'SET SESSION max_statement_time=%s', (query_timeout,))
            else:
                query('쿼리 시간 제한 설정', 'SET SESSION max_execution_time=%s', (query_timeout * 1000,))
            conn.rollback()
            # Verify renderer metadata before the potentially longer context scan.
            layouts = query('기본 Field Configuration', "SELECT id FROM fieldlayout WHERE layout_type='default'")
            query('Renderer 컬럼 확인', 'SELECT fieldlayout, fieldidentifier, renderertype FROM fieldlayoutitem LIMIT 0')
            conn.rollback()
            defaults, schemes = [], []
            create_screen_items, create_screen_checked_projects = [], []
            batch_count = (len(projects) + batch_size - 1) // batch_size
            for offset in range(0, len(projects), batch_size):
                batch = projects[offset:offset + batch_size]
                number = offset // batch_size + 1
                prefix = f'배치 {number}/{batch_count}'
                emit(f'{prefix}: 프로젝트 {", ".join(batch)}')
                placeholders = ','.join(['%s'] * len(batch))
                conn.begin()
                existing = query(prefix + ' 프로젝트 확인', f'SELECT id, pkey FROM project WHERE pkey IN ({placeholders})', batch)
                missing = set(batch) - {r['pkey'] for r in existing}
                if missing:
                    raise ValueError('DB에 없는 프로젝트: ' + ', '.join(sorted(missing)))
                batch_defaults = query(prefix + ' 기본값/컨텍스트', sql.replace('__PROJECT_PLACEHOLDERS__', placeholders), batch)
                batch_schemes = query(prefix + ' Renderer 스킴', f"""SELECT p.pkey AS project_key, na.sink_node_id AS scheme_id,
                           se.issuetype AS issue_type_id, se.fieldlayout AS layout_id
                    FROM project p
                    LEFT JOIN nodeassociation na ON na.source_node_id=p.id
                      AND na.source_node_entity='Project' AND na.sink_node_entity='FieldLayoutScheme'
                      AND na.association_type='ProjectScheme'
                    LEFT JOIN fieldlayoutschemeentity se ON se.scheme=na.sink_node_id
                    WHERE p.pkey IN ({placeholders})""", batch)

                # Jira operation: Create=0, Edit=1. Create 전용이 없으면 NULL 기본 화면을 사용한다.
                # LEFT JOIN으로 빈 화면/미연결 스킴도 보존한다. 기본 스킴 ID는 추정하지 않는다.
                batch_create_screens = []
                screen_query_ok = False
                try:
                    batch_create_screens = query(prefix + ' Create 화면 레이아웃', f"""
                        SELECT p.pkey AS project_key, na.sink_node_id AS screen_scheme_id,
                            itsse.id AS route_id, itsse.issuetype AS issue_type_id,
                            fss.id AS field_screen_scheme_id, fs.id AS screen_id,
                            fs.name AS screen_name, fst.name AS tab_name,
                            fsli.fieldidentifier AS field_id
                        FROM project p
                        LEFT JOIN nodeassociation na ON na.source_node_id=p.id
                          AND na.source_node_entity='Project'
                          AND na.sink_node_entity='IssueTypeScreenScheme'
                          AND na.association_type='ProjectScheme'
                        LEFT JOIN issuetypescreenschemeentity itsse ON itsse.scheme=na.sink_node_id
                        LEFT JOIN fieldscreenscheme fss ON fss.id=itsse.fieldscreenscheme
                        LEFT JOIN fieldscreenschemeitem fssi ON fssi.fieldscreenscheme=fss.id
                          AND (fssi.operation=0 OR (fssi.operation IS NULL AND NOT EXISTS (
                            SELECT 1 FROM fieldscreenschemeitem explicit_create
                            WHERE explicit_create.fieldscreenscheme=fss.id AND explicit_create.operation=0)))
                        LEFT JOIN fieldscreen fs ON fs.id=fssi.fieldscreen
                        LEFT JOIN fieldscreentab fst ON fst.fieldscreen=fs.id
                        LEFT JOIN fieldscreenlayoutitem fsli ON fsli.fieldscreentab=fst.id
                        WHERE p.pkey IN ({placeholders})
                    """, batch)
                    screen_query_ok = True
                except Exception as screen_err:
                    emit(f'{prefix}: Create 화면 조회 실패 — 배치 여부는 확인 불가 ({screen_err})')

                if screen_query_ok:
                    create_screen_items.extend(batch_create_screens)
                    create_screen_checked_projects.extend(batch)
                conn.rollback()
                emit(prefix + ' 기본값 XML 분석 및 화면 매핑 시작')
                screens_by_project = {}
                for scr in batch_create_screens:
                    screens_by_project.setdefault(scr.get('project_key'), []).append(scr)
                for row in batch_defaults:
                    row['value_state'] = default_state(row)
                    annotate_create_screen(row, screens_by_project.get(row.get('project_key'), []), screen_query_ok)
                defaults.extend(batch_defaults)
                schemes.extend(batch_schemes)
                emit(f'{prefix}: 완료, 프로젝트 {offset + len(batch)}/{len(projects)}, 기본값/컨텍스트 누적 {len(defaults):,}행')
                if offset + len(batch) < len(projects) and cooldown:
                    emit(f'DB 조회 휴식 {cooldown:g}초')
                    time.sleep(cooldown)
            layout_ids = sorted({str(r['layout_id']) for r in schemes if r['layout_id'] is not None} | {str(r['id']) for r in layouts})
            items = []
            for offset in range(0, len(layout_ids), batch_size):
                batch = layout_ids[offset:offset + batch_size]
                items.extend(query(f'Renderer 상세 {offset + 1}~{offset + len(batch)}/{len(layout_ids)}',
                    'SELECT fieldlayout AS layout_id, fieldidentifier AS field_id, renderertype AS renderer FROM fieldlayoutitem WHERE fieldlayout IN (' + ','.join(['%s'] * len(batch)) + ')', batch))
                conn.rollback()
                if offset + len(batch) < len(layout_ids) and cooldown:
                    time.sleep(cooldown)
            types = query('이슈 유형 목록', 'SELECT id FROM issuetype')
            conn.rollback()
        emit(f'DB 조회 완료: 프로젝트 {len(projects)}, 컨텍스트 {len(defaults):,}행, Renderer {len(items):,}행 / {time.monotonic() - start:.1f}초')
        snapshot_result = dict(schema_version=1, complete=True, environment=environment,
                               source_identity=source_identity(config), captured_at=datetime.now(timezone.utc).isoformat(),
                               capture_started_at=captured_start, consistency='per-batch read transactions',
                               checked_projects=sorted(projects), defaults=defaults, renderer_schemes=schemes,
                               default_layout_ids=[str(r['id']) for r in layouts], renderer_items=items,
                               issue_type_ids=[str(r['id']) for r in types],
                               create_screen_inventory_version=3,
                               create_screen_checked_projects=sorted(create_screen_checked_projects),
                               create_screen_items=create_screen_items)
        enrich_snapshot_dc_urls(snapshot_result, None)
        return snapshot_result
    finally:
        try:
            conn.rollback()
        finally:
            conn.close()



def parse_snapshot_stream(fp, target_projects=None, slim=True, progress=None):
    """대용량 기본값 스냅샷 JSON을 64KB 버퍼 스트리밍 방식으로 파싱하여 메모리 사용량을 최소화합니다.

    - 전체 파일 텍스트를 메모리에 한 번에 올리지 않고 스트리밍 방식으로 처리
    - target_projects 지정 시 비대상 프로젝트 행을 즉시 무시하여 힙 할당 방지
    - slim=True 시 default_value_xml 등 대용량 미사용 필드 제거 및 sys.intern 적용
    """
    decoder = json.JSONDecoder()
    buffer = ''
    chunk_size = 65536
    target_set = {str(p).strip().upper() for p in target_projects} if target_projects else None
    emit = progress or (lambda msg: None)

    snapshot = {
        'schema_version': None,
        'complete': False,
        'environment': '',
        'source_identity': '',
        'captured_at': '',
        'consistency': '',
        'checked_projects': [],
        'defaults': [],
        'renderer_schemes': [],
        'default_layout_ids': [],
        'renderer_items': [],
        'create_screen_items': [],
        'issue_type_ids': []
    }

    def refill():
        nonlocal buffer
        chunk = fp.read(chunk_size)
        if chunk:
            buffer += chunk
            return True
        return False

    refill()
    idx = 0
    while idx < len(buffer) and buffer[idx] in ' \t\r\n':
        idx += 1
    if idx >= len(buffer) or buffer[idx] != '{':
        raise ValueError('유효한 JSON 객체 형식이 아닙니다 (시작 { 없음).')
    idx += 1

    total_scanned_defaults = 0
    total_scanned_schemes = 0

    while True:
        while True:
            while idx < len(buffer) and buffer[idx] in ' \t\r\n,':
                idx += 1
            if idx < len(buffer):
                break
            buffer = ''
            idx = 0
            if not refill():
                return snapshot
        if buffer[idx] == '}':
            return snapshot

        # Parse top-level key
        while True:
            try:
                key, next_idx = decoder.raw_decode(buffer, idx)
                idx = next_idx
                break
            except json.JSONDecodeError:
                buffer = buffer[idx:]
                idx = 0
                if not refill():
                    raise ValueError('JSON 키 파싱 중 예기치 않은 파일 끝에 도달했습니다.')

        # Skip whitespace to colon
        while True:
            while idx < len(buffer) and buffer[idx] in ' \t\r\n':
                idx += 1
            if idx < len(buffer):
                break
            buffer = ''
            idx = 0
            if not refill():
                raise ValueError(f'{key} 키 뒤에 콜론이 없습니다.')
        if buffer[idx] != ':':
            raise ValueError(f'{key} 뒤에 콜론(:) 대신 "{buffer[idx]}" 발견')
        idx += 1

        # Skip whitespace to value
        while True:
            while idx < len(buffer) and buffer[idx] in ' \t\r\n':
                idx += 1
            if idx < len(buffer):
                break
            buffer = ''
            idx = 0
            if not refill():
                raise ValueError(f'{key} 값 시작 전 파일 끝에 도달했습니다.')

        # Large streaming arrays
        if buffer[idx] == '[' and key in ('defaults', 'renderer_schemes', 'renderer_items', 'create_screen_items'):
            idx += 1
            out_list = []
            while True:
                while True:
                    while idx < len(buffer) and buffer[idx] in ' \t\r\n,':
                        idx += 1
                    if idx < len(buffer):
                        break
                    buffer = buffer[idx:]
                    idx = 0
                    if not refill():
                        raise ValueError(f'{key} 배열 파싱 중 파일 끝에 도달했습니다.')
                if buffer[idx] == ']':
                    idx += 1
                    break
                while True:
                    try:
                        item, next_idx = decoder.raw_decode(buffer, idx)
                        idx = next_idx
                        break
                    except json.JSONDecodeError:
                        buffer = buffer[idx:]
                        idx = 0
                        if not refill():
                            raise ValueError(f'{key} 항목 디코딩 중 파일 끝에 도달했습니다.')

                if key == 'defaults':
                    total_scanned_defaults += 1
                    pkey = item.get('project_key')
                    if target_set and pkey and pkey.upper() not in target_set:
                        continue
                    if is_non_html_row(item):
                        item['value_state'] = 'EMPTY'
                    elif 'value_state' not in item or not item['value_state']:
                        item['value_state'] = default_state(item)
                    if slim:
                        item.pop('default_value_xml', None)
                        item.pop('cloud_sandbox_url', None)
                        item.pop('cloud_ops_url', None)
                        item.pop('cloud_link', None)
                        item.pop('cloud_info', None)
                    if pkey:
                        item['project_key'] = sys.intern(str(pkey))
                    if 'field_id' in item and item['field_id']:
                        item['field_id'] = sys.intern(str(item['field_id']))
                    if 'value_state' in item and item['value_state']:
                        item['value_state'] = sys.intern(str(item['value_state']))
                    if 'context_scope' in item and item['context_scope']:
                        item['context_scope'] = sys.intern(str(item['context_scope']))
                    out_list.append(item)
                    if total_scanned_defaults % 25000 == 0:
                        emit(f"기본값 스트리밍 로드: {total_scanned_defaults:,}행 스캔 중... (보관 {len(out_list):,}행)")
                elif key == 'renderer_schemes':
                    total_scanned_schemes += 1
                    pkey = item.get('project_key')
                    if target_set and pkey and pkey.upper() not in target_set:
                        continue
                    if pkey:
                        item['project_key'] = sys.intern(str(pkey))
                    out_list.append(item)
                elif key == 'create_screen_items':
                    if target_set and str(item.get('project_key') or '').upper() not in target_set:
                        continue
                    out_list.append(item)
                elif key == 'renderer_items':
                    if slim:
                        if 'renderer' in item and item['renderer']:
                            item['renderer'] = sys.intern(str(item['renderer']))
                        if 'field_id' in item and item['field_id']:
                            item['field_id'] = sys.intern(str(item['field_id']))
                    out_list.append(item)
            snapshot[key] = out_list
            snapshot[f'{key}_scanned_count'] = total_scanned_defaults if key == 'defaults' else (total_scanned_schemes if key == 'renderer_schemes' else len(out_list))
        else:
            # Decode scalar or small array/dict directly
            while True:
                try:
                    val, next_idx = decoder.raw_decode(buffer, idx)
                    idx = next_idx
                    snapshot[key] = val
                    break
                except json.JSONDecodeError:
                    buffer = buffer[idx:]
                    idx = 0
                    if not refill():
                        raise ValueError(f'{key} 값 디코딩 중 파일 끝에 도달했습니다.')


def parse_snapshot_jsonl(fp, target_projects=None, slim=True, progress=None):
    """대용량 기본값 스냅샷 JSONL을 한 줄씩 스트리밍 파싱하여 메모리 사용량을 최소화합니다."""
    emit = progress or (lambda msg: None)
    target_set = {str(p).strip().upper() for p in target_projects} if target_projects else None
    snapshot = {
        'schema_version': None,
        'complete': False,
        'environment': '',
        'source_identity': '',
        'captured_at': '',
        'consistency': '',
        'checked_projects': [],
        'defaults': [],
        'renderer_schemes': [],
        'default_layout_ids': [],
        'renderer_items': [],
        'create_screen_items': [],
        'issue_type_ids': [],
        'cloud_info': {},
    }
    total_scanned_defaults = 0
    total_scanned_schemes = 0

    for line in fp:
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except Exception:
            continue
        row_type = item.pop('_type', None) or item.pop('type', None)
        if row_type == 'metadata':
            for k, v in item.items():
                if k not in ('defaults', 'renderer_schemes', 'renderer_items', 'create_screen_items'):
                    snapshot[k] = v
        elif row_type in ('default', 'defaults'):
            total_scanned_defaults += 1
            pkey = item.get('project_key')
            if target_set and pkey and pkey.upper() not in target_set:
                continue
            if is_non_html_row(item):
                item['value_state'] = 'EMPTY'
            elif 'value_state' not in item or not item['value_state']:
                item['value_state'] = default_state(item)
            if slim:
                item.pop('default_value_xml', None)
                item.pop('cloud_sandbox_url', None)
                item.pop('cloud_ops_url', None)
                item.pop('cloud_link', None)
                item.pop('cloud_info', None)
            if pkey:
                item['project_key'] = sys.intern(str(pkey))
            if 'field_id' in item and item['field_id']:
                item['field_id'] = sys.intern(str(item['field_id']))
            if 'value_state' in item and item['value_state']:
                item['value_state'] = sys.intern(str(item['value_state']))
            if 'context_scope' in item and item['context_scope']:
                item['context_scope'] = sys.intern(str(item['context_scope']))
            snapshot['defaults'].append(item)
            if total_scanned_defaults % 25000 == 0:
                emit(f"기본값 JSONL 로드: {total_scanned_defaults:,}행 스캔 중... (보관 {len(snapshot['defaults']):,}행)")
        elif row_type in ('renderer_scheme', 'renderer_schemes'):
            total_scanned_schemes += 1
            pkey = item.get('project_key')
            if target_set and pkey and pkey.upper() not in target_set:
                continue
            if pkey:
                item['project_key'] = sys.intern(str(pkey))
            snapshot['renderer_schemes'].append(item)
        elif row_type in ('create_screen_item', 'create_screen_items'):
            if target_set and str(item.get('project_key') or '').upper() not in target_set:
                continue
            snapshot.setdefault('create_screen_items', []).append(item)
        elif row_type in ('renderer_item', 'renderer_items'):
            if slim:
                if 'renderer' in item and item['renderer']:
                    item['renderer'] = sys.intern(str(item['renderer']))
                if 'field_id' in item and item['field_id']:
                    item['field_id'] = sys.intern(str(item['field_id']))
            snapshot['renderer_items'].append(item)
        else:
            if 'field_configuration_id' in item or 'default_value_id' in item:
                snapshot['defaults'].append(item)
            elif 'scheme_id' in item:
                snapshot['renderer_schemes'].append(item)
            elif 'renderer' in item:
                snapshot['renderer_items'].append(item)

    snapshot['defaults_scanned_count'] = total_scanned_defaults
    snapshot['renderer_schemes_scanned_count'] = total_scanned_schemes
    return snapshot


def read_snapshot(path, target_projects=None, progress=None):
    """기존 JSON 또는 JSONL 스냅샷 파일을 읽어 snapshot dict 객체로 반환합니다."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"스냅샷 파일을 찾을 수 없습니다: {path}")
    emit = progress or (lambda msg: None)

    is_jsonl = str(path).lower().endswith('.jsonl')
    if not is_jsonl:
        try:
            with open(path, 'r', encoding='utf-8-sig') as f:
                for line in f:
                    line = line.strip()
                    if line:
                        if line.startswith('{"_type"') or line.startswith('{"type"'):
                            is_jsonl = True
                        break
        except Exception:
            pass

    if is_jsonl:
        emit(f"기존 JSONL 스냅샷 로드 중: {path.name}")
        with open(path, 'r', encoding='utf-8-sig') as f:
            return parse_snapshot_jsonl(f, target_projects=target_projects, slim=False, progress=emit)

    file_size_mb = path.stat().st_size / (1024 * 1024)
    emit(f"기존 JSON 스냅샷 로드 중: {path.name} ({file_size_mb:.1f} MB)")
    try:
        with open(path, 'r', encoding='utf-8-sig') as f:
            return parse_snapshot_stream(f, target_projects=target_projects, slim=False, progress=emit)
    except Exception as err:
        emit(f"스트리밍 파서 폴백 ({err}), 표준 json.load 시작...")
        with open(path, 'r', encoding='utf-8-sig') as f:
            data = json.load(f)
            if target_projects and 'defaults' in data and isinstance(data['defaults'], list):
                t_set = {str(p).upper() for p in target_projects}
                data['defaults'] = [r for r in data['defaults'] if str(r.get('project_key') or '').upper() in t_set]
            return data


def load_snapshot(path, environment, config, target_projects=None, slim=True, progress=None):
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"스냅샷 파일이 존재하지 않습니다: {path}")

    emit = progress or (lambda msg: None)
    target_set = {str(p).strip().upper() for p in target_projects} if target_projects else None

    # JSONL 형식 여부 판별 (.jsonl 확장자 또는 첫 줄 _type 식별자)
    is_jsonl = str(path).lower().endswith('.jsonl')
    if not is_jsonl:
        try:
            with open(path, 'r', encoding='utf-8-sig') as f:
                for line in f:
                    line = line.strip()
                    if line:
                        if line.startswith('{"_type"') or line.startswith('{"type"'):
                            is_jsonl = True
                        break
        except Exception:
            pass

    data = None
    if is_jsonl:
        emit(f"JSONL 스트리밍 파서로 스냅샷 로드 시작: {path.name}")
        with open(path, 'r', encoding='utf-8-sig') as f:
            data = parse_snapshot_jsonl(f, target_projects=target_set, slim=slim, progress=emit)
    else:
        # 1. 64KB 스트리밍 파서 우선 시도 (대용량 JSON 로딩 시 메모리 피크 최소화)
        try:
            with open(path, 'r', encoding='utf-8-sig') as f:
                data = parse_snapshot_stream(f, target_projects=target_set, slim=slim, progress=emit)
        except Exception as stream_err:
            emit(f"스트리밍 파서 예외 ({stream_err}), 표준 json.load 폴백 시작...")
            with open(path, 'r', encoding='utf-8-sig') as f:
                data = json.load(f)
            if target_set or slim:
                if 'defaults' in data and isinstance(data['defaults'], list):
                    filtered_defaults = []
                    for row in data['defaults']:
                        pkey = row.get('project_key')
                        if target_set and pkey and pkey.upper() not in target_set:
                            continue
                        if is_non_html_row(row):
                            row['value_state'] = 'EMPTY'
                        elif 'value_state' not in row or not row['value_state']:
                            row['value_state'] = default_state(row)
                        if slim:
                            row.pop('default_value_xml', None)
                            row.pop('cloud_sandbox_url', None)
                            row.pop('cloud_ops_url', None)
                            row.pop('cloud_link', None)
                            row.pop('cloud_info', None)
                        if pkey:
                            row['project_key'] = sys.intern(str(pkey))
                        if 'field_id' in row and row['field_id']:
                            row['field_id'] = sys.intern(str(row['field_id']))
                        if 'value_state' in row and row['value_state']:
                            row['value_state'] = sys.intern(str(row['value_state']))
                        if 'context_scope' in row and row['context_scope']:
                            row['context_scope'] = sys.intern(str(row['context_scope']))
                        filtered_defaults.append(row)
                    data['defaults'] = filtered_defaults

                if 'renderer_schemes' in data and isinstance(data['renderer_schemes'], list):
                    filtered_schemes = []
                    for row in data['renderer_schemes']:
                        pkey = row.get('project_key')
                        if target_set and pkey and pkey.upper() not in target_set:
                            continue
                        if pkey:
                            row['project_key'] = sys.intern(str(pkey))
                        filtered_schemes.append(row)
                    data['renderer_schemes'] = filtered_schemes
        if target_set or slim:
            if 'defaults' in data and isinstance(data['defaults'], list):
                filtered_defaults = []
                for row in data['defaults']:
                    pkey = row.get('project_key')
                    if target_set and pkey and pkey.upper() not in target_set:
                        continue
                    if is_non_html_row(row):
                        row['value_state'] = 'EMPTY'
                    elif 'value_state' not in row or not row['value_state']:
                        row['value_state'] = default_state(row)
                    if slim:
                        row.pop('default_value_xml', None)
                        row.pop('cloud_sandbox_url', None)
                        row.pop('cloud_ops_url', None)
                        row.pop('cloud_link', None)
                        row.pop('cloud_info', None)
                    if pkey:
                        row['project_key'] = sys.intern(str(pkey))
                    if 'field_id' in row and row['field_id']:
                        row['field_id'] = sys.intern(str(row['field_id']))
                    if 'value_state' in row and row['value_state']:
                        row['value_state'] = sys.intern(str(row['value_state']))
                    if 'context_scope' in row and row['context_scope']:
                        row['context_scope'] = sys.intern(str(row['context_scope']))
                    filtered_defaults.append(row)
                data['defaults'] = filtered_defaults

            if 'renderer_schemes' in data and isinstance(data['renderer_schemes'], list):
                filtered_schemes = []
                for row in data['renderer_schemes']:
                    pkey = row.get('project_key')
                    if target_set and pkey and pkey.upper() not in target_set:
                        continue
                    if pkey:
                        row['project_key'] = sys.intern(str(pkey))
                    filtered_schemes.append(row)
                data['renderer_schemes'] = filtered_schemes

    if target_set and isinstance(data.get('create_screen_items'), list):
        data['create_screen_items'] = [row for row in data['create_screen_items']
                                       if str(row.get('project_key') or '').upper() in target_set]

    # 2. 대상 프로젝트 지정 시 renderer_items 도 필요한 레이아웃으로 추가 축소
    if target_set and 'renderer_items' in data and isinstance(data['renderer_items'], list):
        default_layout_ids = {str(lid) for lid in data.get('default_layout_ids', [])}
        scheme_layouts = {str(r.get('layout_id')) for r in data.get('renderer_schemes', []) if r.get('layout_id') is not None}
        needed_layouts = default_layout_ids | scheme_layouts
        if needed_layouts:
            data['renderer_items'] = [r for r in data['renderer_items'] if str(r.get('layout_id')) in needed_layouts]

    # 3. 무결성 및 버전 검증
    if data.get('schema_version') != 1 or data.get('complete') is not True:
        raise ValueError('기본값 조회가 완료된 JSON이 아닙니다. run_default_values.py를 다시 실행하세요.')
    if data.get('environment') != environment:
        raise ValueError('기본값 JSON과 Step 5의 환경이 다릅니다.')
    if config.get('host') and data.get('source_identity') != source_identity(config):
        raise ValueError('기본값 JSON과 Step 5의 원본 DB가 다릅니다.')
    for key in ('checked_projects', 'defaults', 'renderer_schemes', 'default_layout_ids', 'renderer_items', 'issue_type_ids'):
        if not isinstance(data.get(key), list):
            raise ValueError(f'기본값 JSON의 {key} 정보가 없습니다.')
    return data


def is_all_type(value):
    return value is None or str(value).strip().upper() in ('', '0', 'ALL')


class Policy:
    def __init__(self, snapshot, renderer_keys=('jeditor-renderer',)):
        self.data = snapshot
        self.renderer_keys = set(renderer_keys)
        self.defaults = {}
        self.schemes = {}
        self.items = {}
        self.screen_rows = {}
        self.screen_cache = {}
        self.screen_checked = set(snapshot.get('create_screen_checked_projects', []))
        for row in snapshot.get('create_screen_items', []):
            self.screen_rows.setdefault(row.get('project_key'), []).append(row)
        for row in snapshot['defaults']:
            self.defaults.setdefault((row['project_key'], row['field_id']), []).append(row)
        for row in snapshot['renderer_schemes']:
            self.schemes.setdefault(row['project_key'], []).append(row)
        for row in snapshot['renderer_items']:
            self.items.setdefault((str(row['layout_id']), row['field_id']), []).append(row['renderer'])

    def default_for(self, project, field, issue_type):
        if not field.startswith('customfield_'):
            return 'EMPTY', []  # This snapshot covers Jira custom-field DefaultValue settings.
        rows = self.defaults.get((project, field), [])
        candidates = [r for r in rows if is_all_type(r.get('issue_type_id')) or str(r['issue_type_id']) == issue_type]
        if not candidates:
            return 'UNKNOWN', []  # Missing context is not proof of no default.
        # Explicit project/category contexts take precedence over the global context.
        rank = {'Project': 2, 'Category': 1, 'Global': 0}
        highest = max(rank.get(r.get('context_scope'), -1) for r in candidates)
        candidates = [r for r in candidates if rank.get(r.get('context_scope'), -1) == highest]
        explicit = [r for r in candidates if not is_all_type(r.get('issue_type_id'))]
        if explicit:
            candidates = explicit
        ids = {(str(r.get('context_id')), str(r.get('field_configuration_id')), str(r.get('default_value_id'))) for r in candidates}
        if len(ids) != 1:
            return 'UNKNOWN', candidates
        return default_state(candidates[0]), candidates

    def renderer_for(self, project, field, issue_type):
        rows = self.schemes.get(project, [])
        schemes = {str(r['scheme_id']) for r in rows if r.get('scheme_id') is not None}
        if len(schemes) > 1 or not rows:
            return None
        if not schemes:
            layouts = self.data['default_layout_ids']
        else:
            matches = [r for r in rows if str(r.get('issue_type_id')) == issue_type]
            if not matches:
                matches = [r for r in rows if is_all_type(r.get('issue_type_id'))]
            layouts = {str(r['layout_id']) for r in matches if r.get('layout_id') is not None}
        if len(layouts) != 1:
            return None
        values = self.items.get((str(next(iter(layouts))), field), [])
        return values[0] if len(values) == 1 and values[0] else None

    def create_screen_for(self, project, field, issue_type):
        key = (project, field, str(issue_type))
        if key not in self.screen_cache:
            evidence = dict(field_id=field, issue_type_id=issue_type)
            checked = (self.data.get('create_screen_inventory_version') == 3 and
                       project in self.screen_checked)
            annotate_create_screen(evidence, self.screen_rows.get(project, []), checked)
            self.screen_cache[key] = {key: evidence[key] for key in (
                'on_create_screen', 'create_screen_name', 'create_screen_tab',
                'create_screen_check_reason', 'create_screen_check_scope')}
        return self.screen_cache[key]

    def evaluate(self, record):
        result = dict(version=POLICY_VERSION, status='UNKNOWN', reasons=[], checks=[],
                      snapshot_at=self.data['captured_at'], environment=self.data['environment'])
        project = record['project']
        if project not in self.data['checked_projects']:
            result['reasons'] = ['기본값 조회 완료 프로젝트에 포함되지 않음']
            return result
        normalized = record.get('settings_validation', {}).get('normalized', {})
        fields = normalized.get('autofill_fields') or [f.split('(')[0].strip() for f in record.get('fields', []) if f]
        types = normalized.get('autofill_types') or [re.match(r'\d+', str(it)).group() for it in record.get('issue_types', []) if re.match(r'\d+', str(it))]
        if not types and record.get('has_issue_type'):
            types = ['ALL']
        if 'ALL' in types:
            # Conservative superset: every DC issue type, including unused types.
            types = self.data['issue_type_ids']
            result['all_types_basis'] = '전체 DC 이슈 유형 (보수적 검증)'
        if not fields or not types:
            result['reasons'] = ['검증할 필드·이슈 유형 범위 없음']
            return result
        for field in fields:
            for issue_type in types:
                state, defaults = self.default_for(project, field, issue_type)
                renderer = self.renderer_for(project, field, issue_type)
                result['checks'].append(dict(field_id=field, issue_type_id=issue_type,
                    default_state=state, default_values=[{k: r.get(k) for k in ('context_id', 'context_name', 'field_configuration_id', 'default_value_id', 'default_value_xml')} for r in defaults],
                    renderer=renderer, renderer_is_jeditor=renderer in self.renderer_keys,
                    **self.create_screen_for(project, field, issue_type)))
        checks = result['checks']
        present = [c for c in checks if c['default_state'] == 'PRESENT']
        if present:
            full = len(present) == len(checks)
            result.update(status='DEFAULT_VALUE_PRIORITY' if full else 'PARTIAL_DEFAULT_VALUE',
                          reasons=['기본값 우선: 전체 범위 제외' if full else '기본값과 일부 범위 겹침: 템플릿 전체 검토 제외'])
        elif any(c['default_state'] == 'UNKNOWN' for c in checks):
            result['reasons'] = ['기본값 또는 컨텍스트를 확정할 수 없음']
        elif any(c['on_create_screen'] is False for c in checks):
            result.update(status='NOT_ON_CREATE_SCREEN', reasons=['일부 또는 전체 대상 필드가 DC Create 화면에 배치되지 않음'])
        elif any(c['on_create_screen'] is not True for c in checks):
            result.update(status='UNKNOWN_CREATE_SCREEN', reasons=['대상 범위의 DC Create 화면 배치 확인 불가'])
        elif any(c['renderer'] is None for c in checks):
            result.update(status='UNKNOWN_RENDERER', reasons=['적용 Field Configuration / Renderer 확인 불가'])
        elif any(not c['renderer_is_jeditor'] for c in checks):
            result.update(status='NOT_JEDITOR_RENDERER', reasons=['일부 또는 전체 범위에 JEditor Renderer가 적용되지 않음'])
        else:
            result.update(status='PASS', reasons=['기본값 없음, 모든 대상 범위의 DC Create 화면 배치 및 JEditor Renderer 확인'])
        if result['status'] in ('NOT_ON_CREATE_SCREEN', 'UNKNOWN_CREATE_SCREEN'):
            failed = [c for c in checks if c['on_create_screen'] is not True]
            result['reasons'].extend(f"{c['field_id']} / 이슈 유형 {c['issue_type_id']}: {c['create_screen_check_reason']}" for c in failed[:5])
            if len(failed) > 5:
                result['reasons'].append(f'추가 {len(failed) - 5}건은 Export JSON의 migration_policy.checks 참조')
        return result

    def apply(self, records, progress=None):
        emit = progress or (lambda msg: None)
        total = len(records)
        step = max(1, total // 10)
        for idx, record in enumerate(records, 1):
            result = self.evaluate(record)
            record['migration_policy'] = result

            # Resolve and attach renderer name(s) to the record
            renderers = [c['renderer'] for c in result.get('checks', []) if c.get('renderer') is not None]
            unique_renderers = list(dict.fromkeys(renderers))
            if not unique_renderers and record.get('fields'):
                fallback = []
                for f in record['fields']:
                    f_id = f.split('(')[0].strip()
                    r_val = self.renderer_for(record.get('project', ''), f_id, None)
                    if r_val:
                        fallback.append(r_val)
                if fallback:
                    unique_renderers = list(dict.fromkeys(fallback))

            if unique_renderers:
                record['renderer'] = ', '.join(unique_renderers)
                record['renderer_str'] = ', '.join(unique_renderers)
            elif any(c.get('renderer') is None for c in result.get('checks', [])):
                record['renderer'] = '확인 불가 (Layout 없음)'
                record['renderer_str'] = '확인 불가 (Layout 없음)'
            elif record.get('renderer') in (None, "", "-"):
                record['renderer'] = '미지정'
                record['renderer_str'] = '미지정'

            # If already excluded (e.g. no autofill, missing field/itype/content), keep excluded status
            verification_note = ' / 기본값·Create 화면·Renderer 검증: ' + '; '.join(result['reasons'])
            record['verification_msg'] = (record.get('verification_msg') or '') + verification_note
            if not record.get('is_migration_target', False):
                continue

            if result['status'] != 'PASS':
                record['is_migration_target'] = False
                record['migration_status'] = 'EXCLUDED_' + result['status']
                record['migration_status_label'] = '제외: ' + '; '.join(result['reasons'])
            if idx % step == 0 or idx == total:
                emit(f"기본값 우선 & Create 화면 & Renderer 정책 검증: {idx:,}/{total:,}개 ({idx/total*100:.1f}%)")



def write_default_html(path, snapshot, cloud_info=None, html_only=True, create_screen_only=False):
    """Delegate default value HTML report rendering to default_value_report."""
    from default_value_report import write_default_html as _impl
    return _impl(
        path,
        snapshot,
        cloud_info=cloud_info,
        html_only=html_only,
        create_screen_only=create_screen_only,
    )
