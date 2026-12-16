"""Field schema validation, official Atlassian ADF schema validation, and content preservation checks."""
from __future__ import annotations

from collections import Counter
import html
import json
from pathlib import Path
import re
import threading
from urllib.parse import urlsplit


# 일부 원본은 Word/Office 에서 붙여넣어 <?xml ...?> 선언으로 시작한다. html.parser 로 파싱하는 것이 의도이고
# 선언은 아래에서 제거하므로, bs4 의 XMLParsedAsHTMLWarning (화면에 긴 경고가 반복 출력됨)은 끈다.
try:
    import warnings as _warnings
    from bs4 import XMLParsedAsHTMLWarning as _XMLParsedAsHTMLWarning
    _warnings.filterwarnings('ignore', category=_XMLParsedAsHTMLWarning)
except ImportError:      # bs4 4.11 미만 또는 미설치
    pass

_XML_DECLARATION = re.compile(r'<\?xml\b[^>]*>', re.I)

SCRIPT_DIR = Path(__file__).resolve().parent
ADF_SCHEMA_PATH = SCRIPT_DIR / 'adf_schema.json'

SUPPORTED_SYSTEM_ADF_FIELDS = frozenset({'description', 'environment'})
SUPPORTED_CUSTOM_ADF_TYPES = frozenset({
    'com.atlassian.jira.plugin.system.customfieldtypes:textarea',
    'textarea',
})

FAILURE_STAGES = frozenset({
    'FIELD_READ',
    'FIELD_VALIDATION',
    'SOURCE_CONVERSION',
    'ATTACHMENT_MIGRATION',
    'ADF_VALIDATION',
    'CONTENT_PRESERVATION',
    'CLOUD_WRITE',
    'CLOUD_VERIFICATION',
    'COMMENT_READ',
    'COMMENT_MATCH',
})

UUID_RE = re.compile(
    r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$',
    re.IGNORECASE,
)

LIST_ITEM_ALLOWED_CHILDREN = frozenset({
    'paragraph',
    'bulletList',
    'orderedList',
    'taskList',
    'mediaSingle',
    'codeBlock',
    'extension',
})

INLINE_NODE_TYPES = frozenset({
    'text',
    'hardBreak',
    'mention',
    'emoji',
    'date',
    'status',
    'inlineCard',
    'mediaInline',
    'inlineExtension',
    'placeholder',
})

SUPPORTED_NODE_TYPES = frozenset({
    'doc',
    'paragraph',
    'heading',
    'text',
    'hardBreak',
    'bulletList',
    'orderedList',
    'listItem',
    'taskList',
    'taskItem',
    'decisionList',
    'decisionItem',
    'blockquote',
    'codeBlock',
    'panel',
    'rule',
    'table',
    'tableRow',
    'tableCell',
    'tableHeader',
    'mediaSingle',
    'mediaGroup',
    'media',
    'mediaInline',
    'caption',
    'expand',
    'nestedExpand',
    'mention',
    'emoji',
    'date',
    'status',
    'inlineCard',
    'blockCard',
    'embedCard',
    'layoutSection',
    'layoutColumn',
    'extension',
    'bodiedExtension',
    'inlineExtension',
    'placeholder',
})

SUPPORTED_MARK_TYPES = frozenset({
    'strong',
    'em',
    'underline',
    'strike',
    'code',
    'subsup',
    'textColor',
    'backgroundColor',
    'link',
    'alignment',
    'indentation',
    'annotation',
    'border',
    'breakout',
    'dataConsumer',
    'fragment',
    'fontSize',
})

_SCHEMA_LOCK = threading.Lock()
_CACHED_VALIDATOR = None
_CACHED_FAST_VALIDATOR = None


class MigrationStageError(RuntimeError):
    """Structured migration error carrying failure stage, error code, and diagnostic metadata."""

    def __init__(
        self,
        message: str,
        *,
        failure_stage: str,
        error_type: str,
        details: dict | None = None,
        status_code: int | None = None,
        jira_errors: dict | None = None,
    ):
        super().__init__(message)
        self.failure_stage = failure_stage
        self.error_type = error_type
        self.details = details or {}
        self.status_code = status_code
        self.jira_errors = jira_errors


def _safe_link_url(href: str) -> bool:
    if not isinstance(href, str) or not href or re.search(r'[\x00-\x20\x7f]', href):
        return False
    scheme = urlsplit(href).scheme.lower()
    return scheme in ('', 'http', 'https', 'mailto', 'tel')


def count_adf_nodes(node) -> dict[str, int]:
    """Count occurrences of every ADF node type in a document."""
    counts: Counter[str] = Counter()

    def _walk(cur):
        if isinstance(cur, dict):
            ntype = cur.get('type')
            if isinstance(ntype, str):
                counts[ntype] += 1
            for child in cur.get('content', []) or []:
                _walk(child)
        elif isinstance(cur, list):
            for item in cur:
                _walk(item)

    _walk(node)
    return dict(counts)


def validate_cloud_adf_field(
    target_field: str,
    schema: dict | None,
    *,
    schemas_available: bool = True,
) -> dict:
    """Validate that the target Jira Cloud field supports Atlassian Document Format (ADF).

    In Jira Cloud REST API v3, rich-text custom fields report `type: "string"` with
    `custom: "com.atlassian.jira.plugin.system.customfieldtypes:textarea"`, and still
    require an ADF JSON object payload.
    """
    if target_field in SUPPORTED_SYSTEM_ADF_FIELDS:
        if isinstance(schema, dict) and schema.get('custom'):
            raise MigrationStageError(
                f'UNSUPPORTED_ADF_FIELD: {target_field} has unexpected custom schema {schema.get("custom")}',
                failure_stage='FIELD_VALIDATION',
                error_type='UNSUPPORTED_ADF_FIELD',
                details={'field': target_field, 'schema': schema},
            )
        return {'supported': True, 'field': target_field, 'schema': schema}

    if not target_field.startswith('customfield_'):
        raise MigrationStageError(
            f'UNSUPPORTED_ADF_FIELD: {target_field} does not support ADF',
            failure_stage='FIELD_VALIDATION',
            error_type='UNSUPPORTED_ADF_FIELD',
            details={'field': target_field, 'schema': schema},
        )

    if not schemas_available:
        # Mocked test clients that did not populate field_schemas dict
        return {'supported': True, 'field': target_field, 'schema': schema}

    if not isinstance(schema, dict) or not schema:
        raise MigrationStageError(
            f'FIELD_SCHEMA_UNKNOWN: schema metadata missing for {target_field}',
            failure_stage='FIELD_VALIDATION',
            error_type='FIELD_SCHEMA_UNKNOWN',
            details={'field': target_field, 'schema': schema},
        )

    custom_type = schema.get('custom')
    if not custom_type:
        raise MigrationStageError(
            f'FIELD_SCHEMA_UNKNOWN: custom type missing in schema for {target_field}',
            failure_stage='FIELD_VALIDATION',
            error_type='FIELD_SCHEMA_UNKNOWN',
            details={'field': target_field, 'schema': schema},
        )

    if custom_type not in SUPPORTED_CUSTOM_ADF_TYPES:
        raise MigrationStageError(
            f'UNSUPPORTED_ADF_FIELD: {target_field} ({custom_type}) does not accept ADF JSON objects',
            failure_stage='FIELD_VALIDATION',
            error_type='UNSUPPORTED_ADF_FIELD',
            details={'field': target_field, 'schema': schema},
        )

    return {'supported': True, 'field': target_field, 'schema': schema}


def _get_jsonschema_validator():
    global _CACHED_VALIDATOR
    if _CACHED_VALIDATOR is not None:
        return _CACHED_VALIDATOR
    with _SCHEMA_LOCK:
        if _CACHED_VALIDATOR is not None:
            return _CACHED_VALIDATOR
        if not ADF_SCHEMA_PATH.is_file():
            return None
        try:
            import jsonschema
            schema_data = json.loads(ADF_SCHEMA_PATH.read_text(encoding='utf-8'))
            cls = jsonschema.validators.validator_for(schema_data)
            _CACHED_VALIDATOR = cls(schema_data)
        except ImportError:
            _CACHED_VALIDATOR = None
        return _CACHED_VALIDATOR


def _mandatory_types(schema, root, seen=()):
    """이 스키마를 통과하려면 노드 'type' 이 반드시 속해야 하는 값 집합. 알 수 없으면 None.

    properties.type 의 enum/const 와, 반드시 모두 통과해야 하는 allOf/$ref 만 따라간다
    (anyOf/oneOf 안쪽은 '반드시'가 아니므로 보지 않는다).
    """
    if not isinstance(schema, dict):
        return None
    ref = schema.get('$ref')
    if isinstance(ref, str) and ref.startswith('#/definitions/') and ref not in seen:
        target = root.get('definitions', {}).get(ref.split('/')[-1])
        found = _mandatory_types(target, root, seen + (ref,))
        if found is not None:
            return found
    type_schema = (schema.get('properties') or {}).get('type')
    if isinstance(type_schema, dict):
        if isinstance(type_schema.get('enum'), list):
            return frozenset(type_schema['enum'])
        if 'const' in type_schema:
            return frozenset([type_schema['const']])
    for sub in schema.get('allOf') or []:
        found = _mandatory_types(sub, root, seen)
        if found is not None:
            return found
    return None


def _build_fast_validator(cls, schema_data):
    """anyOf 를 노드 type 으로 먼저 거르는 검사기.

    ADF 스키마는 content 항목마다 anyOf 로 노드 정의 20~30개를 나열한다. 기본 검사기는 항목마다 그 정의를
    전부 대입해 보고, 실패할 때마다 오류 객체와 노드 전체의 repr 문자열을 만든다. 그래서 큰 표 문서 하나에 수십 초가 걸린다.
    여기서는 노드의 type 값과 맞지 않아 '반드시 실패하는' 분기만 건너뛴다. 남은 분기는 원래대로 검사하므로,
    통과/실패 판정은 원래 검사기와 같다. 오류 메시지는 실패할 때 원래 검사기로 다시 만든다.
    """
    import jsonschema

    branch_types = {}

    def types_for(branches):
        key = id(branches)
        cached = branch_types.get(key)
        if cached is None or cached[0] is not branches:
            cached = (branches, [_mandatory_types(branch, schema_data) for branch in branches])
            branch_types[key] = cached
        return cached[1]

    def any_of(validator, branches, instance, schema):
        if isinstance(instance, dict) and isinstance(instance.get('type'), str):
            node_type = instance['type']
            candidates = [(index, branch) for (index, branch), types in zip(enumerate(branches), types_for(branches))
                          if types is None or node_type in types]
            if not candidates:
                yield jsonschema.ValidationError(f'node type {node_type!r} is not allowed here')
                return
        else:
            candidates = list(enumerate(branches))
        errors = []
        for index, branch in candidates:
            found = list(validator.descend(instance, branch, schema_path=index))
            if not found:
                return
            errors.extend(found)
        yield jsonschema.ValidationError('is not valid under any of the given schemas', context=errors)

    fast_cls = jsonschema.validators.extend(cls, {'anyOf': any_of})
    return fast_cls(schema_data)


def _get_fast_validator():
    global _CACHED_FAST_VALIDATOR
    if _CACHED_FAST_VALIDATOR is not None:
        return _CACHED_FAST_VALIDATOR
    slow = _get_jsonschema_validator()
    if slow is None:
        return None
    with _SCHEMA_LOCK:
        if _CACHED_FAST_VALIDATOR is None:
            try:
                _CACHED_FAST_VALIDATOR = _build_fast_validator(type(slow), slow.schema)
            except Exception:
                _CACHED_FAST_VALIDATOR = False      # 만들 수 없으면 원래 검사기만 쓴다
    return _CACHED_FAST_VALIDATOR


def _format_json_path(parts) -> str:
    out = '$'
    for p in parts:
        if isinstance(p, int):
            out += f'[{p}]'
        else:
            out += f'.{p}'
    return out


def _resolve_node_at_path(doc, path_parts):
    cur = doc
    parent = None
    for part in path_parts:
        if isinstance(cur, dict) and cur.get('type'):
            parent = cur
        try:
            cur = cur[part]
        except (KeyError, IndexError, TypeError):
            return cur, parent
    return cur, parent


def validate_adf_document(
    document: dict,
    *,
    issue_key: str = '',
    field_id: str = '',
    require_media_uuid: bool = True,
    schema: bool = True,
) -> dict:
    """Validate an ADF document against Jira Cloud structural constraints and official ADF JSON Schema.

    schema=False: 구조 검사만 하고 JSON Schema 검사(느림: 노드마다 anyOf 30여 개 분기)를 생략한다.
    Cloud 에 이미 같은 값이 있어 저장하지 않는 경우처럼 스키마 검사가 의미 없을 때만 쓴다.
    """

    def _fail(node_path: str, parent_type: str | None, node_type: str | None, message: str):
        err_obj = {
            'error_type': 'INVALID_ADF_STRUCTURE',
            'issue': issue_key,
            'field': field_id,
            'node_path': node_path,
            'parent_type': parent_type,
            'node_type': node_type,
            'message': message,
        }
        raise MigrationStageError(
            f'INVALID_ADF_STRUCTURE at {node_path} ({parent_type} -> {node_type}): {message}',
            failure_stage='ADF_VALIDATION',
            error_type='INVALID_ADF_STRUCTURE',
            details=err_obj,
        )

    if not isinstance(document, dict):
        _fail('$', None, type(document).__name__, 'ADF document must be a JSON object')
    if document.get('type') != 'doc':
        _fail('$', None, str(document.get('type')), 'Root node type must be "doc"')
    if document.get('version') != 1:
        _fail('$.version', 'doc', 'doc', 'Root ADF version must be 1')
    content = document.get('content')
    if not isinstance(content, list):
        _fail('$.content', 'doc', type(content).__name__, 'Root doc.content must be a list')

    def _validate_table_grid(table_node: dict, path: str):
        rows = table_node.get('content')
        if not isinstance(rows, list) or not rows:
            _fail(path + '.content', 'table', 'table', 'table must contain at least one tableRow')
        total_rows = len(rows)
        occupied: set[tuple[int, int]] = set()
        row_widths: list[int] = []

        for r_idx, row in enumerate(rows):
            r_path = f'{path}.content[{r_idx}]'
            if not isinstance(row, dict) or row.get('type') != 'tableRow':
                _fail(r_path, 'table', row.get('type') if isinstance(row, dict) else type(row).__name__, 'table children must be tableRow')
            cells = row.get('content')
            if not isinstance(cells, list) or not cells:
                _fail(r_path + '.content', 'tableRow', 'tableRow', 'tableRow must contain at least one cell')
            col = 0
            for c_idx, cell in enumerate(cells):
                c_path = f'{r_path}.content[{c_idx}]'
                ctype = cell.get('type') if isinstance(cell, dict) else None
                if ctype not in ('tableCell', 'tableHeader'):
                    _fail(c_path, 'tableRow', str(ctype), 'tableRow children must be tableCell or tableHeader')
                cell_content = cell.get('content')
                if not isinstance(cell_content, list) or not cell_content:
                    _fail(c_path + '.content', ctype, ctype, f'{ctype} must have non-empty content')
                attrs = cell.get('attrs') or {}
                if not isinstance(attrs, dict):
                    _fail(c_path + '.attrs', ctype, ctype, f'{ctype}.attrs must be an object')
                cs = attrs.get('colspan', 1)
                rs = attrs.get('rowspan', 1)
                if not isinstance(cs, int) or isinstance(cs, bool) or cs < 1:
                    _fail(c_path + '.attrs.colspan', ctype, ctype, f'Invalid colspan: {cs}')
                if not isinstance(rs, int) or isinstance(rs, bool) or rs < 1:
                    _fail(c_path + '.attrs.rowspan', ctype, ctype, f'Invalid rowspan: {rs}')
                if r_idx + rs > total_rows:
                    _fail(c_path + '.attrs.rowspan', ctype, ctype, f'rowspan {rs} at row {r_idx} exceeds total rows {total_rows}')
                while (r_idx, col) in occupied:
                    col += 1
                for dr in range(rs):
                    for dc in range(cs):
                        coord = (r_idx + dr, col + dc)
                        if coord in occupied:
                            _fail(c_path, ctype, ctype, f'Overlapping colspan/rowspan at row {r_idx + dr}, col {col + dc}')
                        occupied.add(coord)
                col += cs
            while (r_idx, col) in occupied:
                col += 1
            row_widths.append(col)

        expected_cols = row_widths[0]
        for r_idx in range(total_rows):
            row_cols = [c for (r, c) in occupied if r == r_idx]
            actual_width = (max(row_cols) + 1) if row_cols else 0
            if actual_width != expected_cols or len(row_cols) != expected_cols:
                _fail(
                    f'{path}.content[{r_idx}]',
                    'table',
                    'tableRow',
                    f'tableRow logical column count mismatch: expected {expected_cols}, got {len(row_cols)}',
                )

    def _walk(node, path: str, parent_type: str | None, in_table: bool = False):
        if not isinstance(node, dict):
            _fail(path, parent_type, type(node).__name__, 'ADF node must be an object')
        ntype = node.get('type')
        if not isinstance(ntype, str) or ntype not in SUPPORTED_NODE_TYPES:
            _fail(path, parent_type, str(ntype), f'Unsupported ADF node type: {ntype}')

        # Marks validation
        marks = node.get('marks')
        if marks is not None:
            if not isinstance(marks, list):
                _fail(path + '.marks', parent_type, ntype, 'marks must be a list')
            for m_idx, mark in enumerate(marks):
                m_path = f'{path}.marks[{m_idx}]'
                if not isinstance(mark, dict) or mark.get('type') not in SUPPORTED_MARK_TYPES:
                    _fail(m_path, ntype, str(mark.get('type') if isinstance(mark, dict) else mark), f'Unsupported mark: {mark}')
                if mark['type'] == 'link':
                    href = (mark.get('attrs') or {}).get('href')
                    if not _safe_link_url(href):
                        _fail(m_path + '.attrs.href', ntype, 'link', f'Invalid link href: {href!r}')

        if ntype == 'text':
            txt = node.get('text')
            if not isinstance(txt, str) or txt == '':
                _fail(path, parent_type, 'text', 'text node must have a non-empty string')
            if 'content' in node:
                _fail(path + '.content', parent_type, 'text', 'text node cannot contain child content')
            return

        if ntype in ('paragraph', 'heading'):
            if ntype == 'heading':
                level = (node.get('attrs') or {}).get('level')
                if not isinstance(level, int) or isinstance(level, bool) or not (1 <= level <= 6):
                    _fail(path + '.attrs.level', parent_type, 'heading', f'heading level must be 1..6, got {level!r}')
            children = node.get('content', [])
            if not isinstance(children, list):
                _fail(path + '.content', parent_type, ntype, f'{ntype}.content must be a list')
            for idx, child in enumerate(children):
                c_path = f'{path}.content[{idx}]'
                c_type = child.get('type') if isinstance(child, dict) else type(child).__name__
                if c_type not in INLINE_NODE_TYPES:
                    _fail(c_path, ntype, str(c_type), f'{ntype} cannot contain block node {c_type}')
                _walk(child, c_path, ntype, in_table=in_table)
            return

        if ntype in ('orderedList', 'bulletList'):
            if ntype == 'orderedList' and 'attrs' in node:
                order = (node.get('attrs') or {}).get('order')
                if order is not None and (not isinstance(order, int) or isinstance(order, bool) or order < 0):
                    _fail(path + '.attrs.order', parent_type, 'orderedList', f'Invalid orderedList order: {order!r}')
            items = node.get('content')
            if not isinstance(items, list) or not items:
                _fail(path + '.content', parent_type, ntype, f'{ntype} must contain at least one listItem')
            for idx, item in enumerate(items):
                i_path = f'{path}.content[{idx}]'
                i_type = item.get('type') if isinstance(item, dict) else type(item).__name__
                if i_type != 'listItem':
                    _fail(i_path, ntype, str(i_type), f'{ntype} children must be listItem, got {i_type}')
                _walk(item, i_path, ntype, in_table=in_table)
            return

        if ntype == 'listItem':
            children = node.get('content')
            if not isinstance(children, list) or not children:
                _fail(path + '.content', parent_type, 'listItem', 'listItem must have non-empty content')
            first_type = children[0].get('type') if isinstance(children[0], dict) else type(children[0]).__name__
            for idx, child in enumerate(children):
                c_path = f'{path}.content[{idx}]'
                c_type = child.get('type') if isinstance(child, dict) else type(child).__name__
                if c_type not in LIST_ITEM_ALLOWED_CHILDREN:
                    _fail(c_path, 'listItem', str(c_type), f'listItem cannot contain {c_type}')
            if first_type != 'paragraph':
                _fail(f'{path}.content[0]', 'listItem', str(first_type), f'First child of listItem must be paragraph, got {first_type}')
            for idx, child in enumerate(children):
                _walk(child, f'{path}.content[{idx}]', 'listItem', in_table=in_table)
            return

        if ntype == 'table':
            if in_table:
                _fail(path, parent_type, 'table', 'Nested table inside table is not supported in ADF')
            _validate_table_grid(node, path)
            for r_idx, row in enumerate(node.get('content', [])):
                for c_idx, cell in enumerate(row.get('content', [])):
                    c_type = cell.get('type')
                    for b_idx, blk in enumerate(cell.get('content', [])):
                        _walk(blk, f'{path}.content[{r_idx}].content[{c_idx}].content[{b_idx}]', c_type, in_table=True)
            return

        if ntype == 'mediaSingle':
            children = node.get('content')
            if not isinstance(children, list) or not (1 <= len(children) <= 2):
                _fail(path + '.content', parent_type, 'mediaSingle', 'mediaSingle must contain a media node (and optional caption)')
            media_nodes = [c for c in children if isinstance(c, dict) and c.get('type') == 'media']
            if len(media_nodes) != 1:
                _fail(path + '.content', parent_type, 'mediaSingle', 'mediaSingle must contain exactly one media child')
            for idx, child in enumerate(children):
                _walk(child, f'{path}.content[{idx}]', 'mediaSingle', in_table=in_table)
            return

        if ntype == 'media':
            attrs = node.get('attrs')
            if not isinstance(attrs, dict):
                _fail(path + '.attrs', parent_type, 'media', 'media.attrs must be an object')
            if attrs.get('type') not in ('file', 'link', 'external'):
                _fail(path + '.attrs.type', parent_type, 'media', f'Invalid media.attrs.type: {attrs.get("type")!r}')
            if attrs.get('type') == 'file':
                media_id = attrs.get('id')
                if not isinstance(media_id, str) or not media_id:
                    _fail(path + '.attrs.id', parent_type, 'media', 'media.attrs.id must be a non-empty string')
                if require_media_uuid and not UUID_RE.match(media_id):
                    _fail(path + '.attrs.id', parent_type, 'media', f'media.attrs.id must be a valid UUID, got {media_id!r}')
                if 'collection' not in attrs or not isinstance(attrs.get('collection'), str):
                    _fail(path + '.attrs.collection', parent_type, 'media', 'media.attrs.collection must be a string')
            return

        children = node.get('content')
        if isinstance(children, list):
            for idx, child in enumerate(children):
                _walk(child, f'{path}.content[{idx}]', ntype, in_table=in_table)

    _walk(document, '$', None, in_table=False)

    validator = _get_jsonschema_validator() if schema else None
    fast = _get_fast_validator() if validator is not None else None
    if validator is not None and not (fast and fast.is_valid(document)):
        # 오류 위치/메시지도 빠른 검사기로 만든다. 원래 검사기는 실패한 문서에서 분기마다 오류를 쌓아
        # 작은 문서 하나에도 수백 초·수 GB 메모리를 쓴다 (실측: 1,435자 문서 430초, 6.5GB → 윈도우 재시작).
        import itertools
        checker = fast or validator
        errors = sorted(itertools.islice(checker.iter_errors(document), 50), key=lambda e: list(e.absolute_path))
        if errors:
            first = errors[0]
            # anyOf/oneOf failures otherwise print the whole node; show the deepest real cause.
            import jsonschema
            for _ in range(30):
                if not first.context:
                    break
                first = jsonschema.exceptions.best_match(first.context) or first
            path_parts = list(first.absolute_path)
            offending, parent = _resolve_node_at_path(document, path_parts)
            node_type = offending.get('type') if isinstance(offending, dict) else type(offending).__name__
            parent_type = parent.get('type') if isinstance(parent, dict) else None
            _fail(_format_json_path(path_parts), parent_type, node_type, first.message)

    return {
        'valid': True,
        'schema_checked': validator is not None,
        **({} if schema else {'schema_skipped': 'same_as_cloud'}),
        'node_counts': count_adf_nodes(document),
    }


def _extract_visible_adf_text(node) -> str:
    parts: list[str] = []

    def _visit(cur):
        if isinstance(cur, dict):
            if cur.get('type') == 'text':
                parts.append(cur.get('text', ''))
            for child in cur.get('content', []) or []:
                _visit(child)
        elif isinstance(cur, list):
            for item in cur:
                _visit(item)

    _visit(node)
    return ''.join(parts)


def check_content_preservation(
    source_html: str,
    document: dict,
    attachment_actions: list[dict] | None = None,
    *,
    dry_run: bool = False,
    warnings: list[str] | None = None,
    compacted: bool = False,
    custom_resolver_used: bool = False,
) -> dict:
    """Verify that converting `source_html` into `document` did not silently lose images, attachments, or text."""
    from bs4 import BeautifulSoup, Comment, Doctype, Declaration, ProcessingInstruction
    from html_checkbox import checkbox_inputs_to_symbols

    actions = list(attachment_actions or [])
    warn_list = warnings if warnings is not None else []

    normalized_html = checkbox_inputs_to_symbols(source_html or '')
    normalized_html = re.sub(r'</br\s*>', '<br/>', normalized_html, flags=re.I)
    normalized_html = re.sub(
        r'\{code(?::([^}\n]+))?\}(.*?)\{code\}',
        lambda m: '<pre data-language="' + html.escape(m[1] or '', quote=True) + '"><code>' + html.escape(m[2].strip('\n')) + '</code></pre>',
        normalized_html,
        flags=re.S,
    )
    normalized_html = _XML_DECLARATION.sub('', normalized_html)
    soup = BeautifulSoup(normalized_html, 'html.parser')
    for tag in list(soup.find_all(['script', 'style', 'head', 'iframe', 'object'])):
        if tag.parent is not None:
            tag.decompose()
    for tag in list(soup.find_all()):
        if tag.attrs is not None and (
            re.search(r'display\s*:\s*none', tag.get('style', ''), re.I)
            or 'jeditor-template-watermark' in (tag.get('class') or [])
        ):
            tag.decompose()
    for node in list(soup.find_all(string=lambda v: isinstance(v, (Comment, Doctype, Declaration, ProcessingInstruction)))):
        node.extract()

    discovered_images: list[str] = []
    discovered_files: list[str] = []
    discovered_links: list[str] = []

    for img in soup.find_all(['img', 'migration-image']):
        src = (img.get('src') or img.get('data-ref') or '').strip()
        if src:
            discovered_images.append(src)

    for mfile in soup.find_all('migration-file'):
        ref = (mfile.get('src') or mfile.get('data-ref') or '').strip()
        if ref:
            discovered_files.append(ref)

    for a_tag in soup.find_all('a'):
        href = (a_tag.get('href') or '').strip()
        if not href:
            continue
        if ('jeditor_file_provider' in href or '/secure/attachment/' in href) and a_tag.find('img') is None:
            discovered_files.append(href)
        else:
            discovered_links.append(href)

    wiki_pattern = re.compile(
        r'!\[[^\]\n]*\]\((?P<markdown_url>https?://[^)\s]+)\)|!(?P<wiki>[^!\n]+)!|\[\^(?P<file>[^\]\n]+)\]'
    )
    for text_node in list(soup.find_all(string=True)):
        if text_node.find_parent(['pre', 'code']):
            continue
        val = str(text_node)
        for m in wiki_pattern.finditer(val):
            if m.group('file') is not None:
                discovered_files.append(m.group('file').strip())
            elif m.group('markdown_url') is not None:
                ref = m.group('markdown_url').partition('|')[0].strip()
                discovered_images.append(ref)
            elif m.group('wiki') is not None:
                ref = m.group('wiki').partition('|')[0].strip()
                if ref.startswith(('https://', 'http://', '/')) or re.search(r'\.[A-Za-z0-9]{1,8}$', ref):
                    discovered_images.append(ref)

    html_leaf_tables = sum(
        1 for tbl in soup.find_all('table')
        if tbl.find(['td', 'th']) is not None and tbl.find('table') is None
    )
    html_list_items = len(soup.find_all('li'))
    raw_source_text = soup.get_text(' ', strip=True)
    soup.decompose()

    node_counts = count_adf_nodes(document)
    adf_media_count = node_counts.get('mediaSingle', 0)
    adf_table_count = node_counts.get('table', 0)
    adf_list_items = node_counts.get('listItem', 0)

    adf_links: list[str] = []

    def _collect_links(cur):
        if isinstance(cur, dict):
            for m in cur.get('marks', []) or []:
                if isinstance(m, dict) and m.get('type') == 'link':
                    href = (m.get('attrs') or {}).get('href')
                    if href:
                        adf_links.append(href)
            for child in cur.get('content', []) or []:
                _collect_links(child)
        elif isinstance(cur, list):
            for item in cur:
                _collect_links(item)

    _collect_links(document)
    adf_attachment_links = sum(1 for href in adf_links if '/rest/api/3/attachment/content/' in href)

    action_counts = Counter(a.get('action', 'unknown') for a in actions if isinstance(a, dict))
    fallback_count = action_counts.get('missing_404', 0) + action_counts.get('fallback_text', 0)
    planned_count = action_counts.get('planned', 0)
    migrated_count = action_counts.get('reused', 0) + action_counts.get('uploaded', 0)

    preservation_warnings: list[str] = []
    if fallback_count > 0:
        msg = (
            f'ATTACHMENT_FALLBACK_APPLIED: {fallback_count} attachment/image reference(s) '
            f'replaced with text fallback (missing_404={action_counts.get("missing_404", 0)}, '
            f'fallback_text={action_counts.get("fallback_text", 0)})'
        )
        preservation_warnings.append(msg)
        if msg not in warn_list:
            warn_list.append(msg)

    report = {
        'discovered_images': len(discovered_images),
        'discovered_files': len(discovered_files),
        'discovered_links': len(discovered_links),
        'html_leaf_tables': html_leaf_tables,
        'html_list_items': html_list_items,
        'action_counts': dict(action_counts),
        'adf_media_single': adf_media_count,
        'adf_attachment_links': adf_attachment_links,
        'adf_links': len(adf_links),
        'adf_tables': adf_table_count,
        'adf_list_items': adf_list_items,
        'fallback_count': fallback_count,
        'warnings': preservation_warnings,
    }

    if custom_resolver_used:
        return report

    # 1) Check silent image loss
    if discovered_images:
        if dry_run:
            accounted_images = planned_count + adf_media_count + fallback_count
        else:
            accounted_images = adf_media_count + fallback_count
        if accounted_images < len(discovered_images):
            raise MigrationStageError(
                f'IMAGE_LOSS_DETECTED: discovered {len(discovered_images)} image(s) in source HTML, '
                f'but only {accounted_images} accounted for in ADF/actions (mediaSingle={adf_media_count}, '
                f'fallback={fallback_count}, planned={planned_count}, actions={dict(action_counts)})',
                failure_stage='CONTENT_PRESERVATION',
                error_type='IMAGE_LOSS_DETECTED',
                details=report,
            )

    # 2) Check silent attachment link loss
    if discovered_files:
        if dry_run:
            accounted_files = planned_count + adf_attachment_links + fallback_count
        else:
            accounted_files = adf_attachment_links + fallback_count
        if accounted_files < len(discovered_files):
            raise MigrationStageError(
                f'ATTACHMENT_LOSS_DETECTED: discovered {len(discovered_files)} file link(s) in source HTML, '
                f'but only {accounted_files} accounted for in ADF/actions',
                failure_stage='CONTENT_PRESERVATION',
                error_type='ATTACHMENT_LOSS_DETECTED',
                details=report,
            )

    # 3) Check silent text wipeout (ignoring wiki/markdown syntax tokens and intentional compaction)
    cleaned_src_text = wiki_pattern.sub('', raw_source_text)
    cleaned_src_text = re.sub(r'\{color(?::[^}\n]+)?\}', '', cleaned_src_text)
    src_alnum = re.sub(r'[\W_]+', '', cleaned_src_text, flags=re.UNICODE)
    adf_text = _extract_visible_adf_text(document)
    adf_alnum = re.sub(r'[\W_]+', '', adf_text, flags=re.UNICODE)
    if not compacted and len(src_alnum) >= 5 and len(adf_alnum) == 0:
        raise MigrationStageError(
            f'TEXT_LOSS_DETECTED: source had {len(src_alnum)} alphanumeric/Korean chars but ADF has 0',
            failure_stage='CONTENT_PRESERVATION',
            error_type='TEXT_LOSS_DETECTED',
            details=report,
        )

    return report
