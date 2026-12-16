"""HTML report renderer for default_value_policy."""
from __future__ import annotations

from hashlib import sha256
import html
from html import escape
import json
from pathlib import Path

from default_value_policy import (
    build_cloud_custom_field_url,
    build_cloud_project_fields_url,
    enrich_snapshot_cloud_urls,
    enrich_snapshot_dc_urls,
    has_default_content,
    is_create_screen_target_row,
    is_html_target_row,
    load_cloud_env_urls,
    resolve_dc_url,
)


def write_default_html(path, snapshot, cloud_info=None, html_only=True, create_screen_only=False):
    if html_only:
        rows = [r for r in snapshot.get('defaults', []) if is_html_target_row(r)]
    else:
        rows = [r for r in snapshot.get('defaults', [])
                if r.get('value_state') != 'EMPTY' and has_default_content(r)]
    if create_screen_only:
        rows = [row for row in rows if is_create_screen_target_row(row)]
    info = cloud_info or snapshot.get('cloud_info') or {}
    cloud_env = info.get('env') or ('both' if info.get('sandbox_url') and info.get('ops_url') else ('sandbox' if info.get('sandbox_url') else ('ops' if info.get('ops_url') else 'none')))
    sandbox_url = info.get('sandbox_url', '')
    ops_url = info.get('ops_url', '')
    mapping = info.get('mapping') or {}
    mapping_file = info.get('mapping_file', '')

    dc_env = info.get('dc_env') or snapshot.get('dc_env') or snapshot.get('environment') or 'ops'
    dc_url = info.get('dc_url') or snapshot.get('dc_url') or ''
    if not dc_url:
        try:
            loaded_urls = load_cloud_env_urls()
            dc_url = resolve_dc_url(loaded_urls, dc_env)
        except Exception:
            pass

    enrich_snapshot_dc_urls(snapshot, dc_url)
    enrich_snapshot_cloud_urls(snapshot, info)

    has_dc = bool(dc_url or any(r.get('dc_config_url') for r in rows))
    has_cloud = bool(sandbox_url or ops_url or any('cloud_field_id' in r or 'cloud_config_url' in r for r in rows))

    # [핵심] 커스텀 필드(field_id)를 Key로 그룹화
    grouped_fields = {}
    for r in rows:
        fid = r.get('field_id', '')
        if not fid:
            continue
        if fid not in grouped_fields:
            grouped_fields[fid] = {
                'field_id': fid,
                'field_name': r.get('field_name', ''),
                'field_type': r.get('field_type', ''),
                'dc_config_url': r.get('dc_config_url') or (build_dc_custom_field_url(dc_url, fid) if dc_url else ''),
                'cloud_field_id': r.get('cloud_field_id') or '',
                'cloud_sandbox_url': r.get('cloud_sandbox_url') or '',
                'cloud_sandbox_edit_renderer_url': r.get('cloud_sandbox_edit_renderer_url') or '',
                'cloud_sandbox_field_layouts_url': r.get('cloud_sandbox_field_layouts_url') or '',
                'cloud_ops_url': r.get('cloud_ops_url') or '',
                'cloud_ops_edit_renderer_url': r.get('cloud_ops_edit_renderer_url') or '',
                'cloud_ops_field_layouts_url': r.get('cloud_ops_field_layouts_url') or '',
                'cloud_config_url': r.get('cloud_config_url') or '',
                'cloud_edit_renderer_url': r.get('cloud_edit_renderer_url') or '',
                'cloud_field_layouts_url': r.get('cloud_field_layouts_url') or '',
                'projects': {},   # project_key -> project_name
                'contexts': {},   # ctx_key -> dict
                'dc_renderers': set(),
            }
        gf = grouped_fields[fid]
        rdr = r.get('renderer')
        if rdr:
            gf['dc_renderers'].add(rdr)
        pkey = r.get('project_key')
        pname = r.get('project_name', '')
        if pkey:
            gf['projects'][pkey] = pname

        ctx_key = (
            str(r.get('context_id') or ''),
            str(r.get('field_configuration_id') or ''),
            str(r.get('default_value_id') or ''),
            str(r.get('default_value_xml') or ''),
        )
        if ctx_key not in gf['contexts']:
            gf['contexts'][ctx_key] = {
                'context_id': r.get('context_id'),
                'context_name': r.get('context_name'),
                'context_scope': r.get('context_scope'),
                'issue_type_id': r.get('issue_type_id'),
                'field_configuration_id': r.get('field_configuration_id'),
                'field_configuration_name': r.get('field_configuration_name'),
                'default_value_id': r.get('default_value_id'),
                'value_state': r.get('value_state'),
                'default_value_xml': r.get('default_value_xml'),
                'on_create_screen': r.get('on_create_screen'),
                'create_screen_name': r.get('create_screen_name', ''),
                'create_screen_tab': r.get('create_screen_tab', ''),
                'projects': set(),
            }
        else:
            if r.get('on_create_screen') is True:
                gf['contexts'][ctx_key]['on_create_screen'] = True
            if r.get('create_screen_name') and not gf['contexts'][ctx_key].get('create_screen_name'):
                gf['contexts'][ctx_key]['create_screen_name'] = r.get('create_screen_name')
            if r.get('create_screen_tab') and not gf['contexts'][ctx_key].get('create_screen_tab'):
                gf['contexts'][ctx_key]['create_screen_tab'] = r.get('create_screen_tab')
        if pkey:
            gf['contexts'][ctx_key]['projects'].add(pkey)

    # 화면 매핑 정보 및 통계
    has_screen_info = any(r.get('on_create_screen') is not None for r in rows)
    on_screen_count = sum(1 for r in rows if r.get('on_create_screen') is True)
    missing_screen_count = sum(1 for r in rows if r.get('on_create_screen') is False)
    all_report_projects = sorted(dict.fromkeys(r.get('project_key') for r in rows if r.get('project_key')))

    # Flat 테이블 컬럼 정의
    flat_columns = [
        ('progress', '작업 완료'),
        ('field_id', 'DC 필드 ID'),
        ('field_name', '필드명'),
        ('project_key', '프로젝트'),
        ('project_name', '프로젝트명'),
        ('dc_renderer', 'DC Renderer (원본)'),
    ]
    if has_cloud:
        flat_columns.append(('cloud_field_id', 'Cloud 필드 ID'))
        flat_columns.append(('cloud_renderer', 'Cloud 필드 수정 링크 ⚡'))
        flat_columns.append(('cloud_links', 'Cloud 기본값 설정 링크'))
    if has_dc:
        flat_columns.append(('dc_config_url', 'DC 설정 링크 (조회용)'))

    if has_screen_info:
        flat_columns.append(('on_create_screen', 'Create 화면 포함 여부'))
        flat_columns.append(('create_screen_name', 'Create 화면명'))

    flat_columns.extend([
        ('context_id', '컨텍스트 ID'),
        ('context_name', '컨텍스트명'),
        ('context_scope', '적용 범위'),
        ('issue_type_id', '이슈 유형'),
        ('field_configuration_id', 'Field Config ID'),
        ('field_configuration_name', 'Field Config명'),
        ('default_value_id', '기본값 ID'),
        ('value_state', '상태'),
        ('default_value_xml', '기본값 XML'),
    ])

    checked_projects = all_report_projects if create_screen_only else snapshot.get('checked_projects', [])
    unique_mapped_fields = sum(1 for f in grouped_fields.values() if f.get('cloud_field_id'))

    with Path(path).open('w', encoding='utf-8') as out:
        out.write('''<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>커스텀 필드 기본값 설정 리포트</title>
<style>
  :root {
    --bg: #f8fafc;
    --card: #ffffff;
    --border: #e2e8f0;
    --text: #0f172a;
    --muted: #64748b;
    --primary: #0284c7;
    --primary-hover: #0369a1;
    --sandbox: #059669;
    --sandbox-hover: #047857;
    --ops: #4f46e5;
    --ops-hover: #4338ca;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    padding: 24px;
    background: var(--bg);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
    font-size: 13px;
    line-height: 1.5;
  }
  header {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 20px 24px;
    margin-bottom: 20px;
    box-shadow: 0 1px 3px rgba(0,0,0,0.05);
  }
  h1 { margin: 0 0 8px 0; font-size: 22px; font-weight: 700; color: #0f172a; }
  .desc { margin: 0 0 16px 0; color: var(--muted); font-size: 13px; }
  .stats-bar {
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    margin-bottom: 16px;
  }
  .stat-badge {
    background: #f1f5f9;
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 8px 14px;
    display: flex;
    flex-direction: column;
    gap: 2px;
  }
  .stat-label { font-size: 11px; color: var(--muted); text-transform: uppercase; font-weight: 600; }
  .stat-val { font-size: 16px; font-weight: 700; color: #0f172a; }
  .env-info {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 10px;
    padding: 10px 14px;
    background: #eff6ff;
    border: 1px solid #bfdbfe;
    border-radius: 8px;
    font-size: 12px;
    color: #1e40af;
  }
  .env-pill {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    padding: 3px 8px;
    border-radius: 6px;
    font-weight: 600;
    font-size: 11px;
    color: white;
  }
  .env-pill-sandbox { background: var(--sandbox); }
  .env-pill-ops { background: var(--ops); }
  .env-link { color: #1e40af; text-decoration: underline; word-break: break-all; }
  .tab-bar {
    display: flex;
    gap: 8px;
    margin-bottom: 16px;
    border-bottom: 2px solid var(--border);
    padding-bottom: 8px;
  }
  .tab-btn {
    padding: 8px 16px;
    border: 1px solid var(--border);
    border-radius: 8px;
    background: white;
    color: var(--muted);
    font-size: 13px;
    font-weight: 600;
    cursor: pointer;
    transition: all 0.15s ease;
  }
  .tab-btn:hover { background: #f1f5f9; color: var(--text); }
  .tab-btn.active {
    background: var(--primary);
    color: white;
    border-color: var(--primary);
    box-shadow: 0 1px 3px rgba(2, 132, 199, 0.3);
  }
  .toolbar {
    margin-bottom: 16px;
    display: flex;
    gap: 12px;
    align-items: center;
    flex-wrap: wrap;
  }
  .search-input {
    flex: 1;
    max-width: 450px;
    padding: 10px 14px;
    border: 1px solid var(--border);
    border-radius: 8px;
    background: white;
    font-size: 13px;
    outline: none;
    transition: border-color 0.15s ease;
  }
  .search-input:focus { border-color: var(--primary); box-shadow: 0 0 0 3px rgba(2, 132, 199, 0.15); }
  .count-label { color: var(--muted); font-size: 12px; }
  .table-wrap {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 12px;
    overflow-x: auto;
    box-shadow: 0 1px 3px rgba(0,0,0,0.05);
  }
  table {
    border-collapse: collapse;
    width: 100%;
    min-width: 1100px;
    text-align: left;
  }
  th {
    background: #f8fafc;
    color: #475569;
    font-size: 12px;
    font-weight: 600;
    padding: 12px 14px;
    border-bottom: 2px solid var(--border);
    white-space: nowrap;
    position: sticky;
    top: 0;
    z-index: 1;
  }
  td {
    padding: 12px 14px;
    border-bottom: 1px solid var(--border);
    vertical-align: top;
    color: #1e293b;
    overflow-wrap: anywhere;
  }
  tr:hover td { background: #f8fafc; }
  .btn-link {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    padding: 5px 10px;
    font-size: 11px;
    font-weight: 600;
    color: white !important;
    text-decoration: none;
    border-radius: 6px;
    white-space: nowrap;
    margin: 2px 2px 2px 0;
    transition: background 0.15s ease;
  }
  .btn-sandbox { background: var(--sandbox); }
  .btn-sandbox:hover { background: var(--sandbox-hover); }
  .btn-ops { background: var(--ops); }
  .btn-ops:hover { background: var(--ops-hover); }
  .btn-dc { background: #0284c7; }
  .btn-dc:hover { background: #0369a1; }
  .btn-generic { background: var(--primary); }
  .btn-generic:hover { background: var(--primary-hover); }
  .btn-renderer { background: #d97706; }
  .btn-renderer:hover { background: #b45309; }
  .btn-layout { background: #64748b; }
  .btn-layout:hover { background: #475569; }
  .env-pill-dc { background: #0284c7; }
  .badge-tag {
    display: inline-block;
    padding: 2px 7px;
    border-radius: 4px;
    font-size: 11px;
    font-family: monospace;
    background: #e2e8f0;
    color: #334155;
  }
  .badge-cloud { background: #e0f2fe; color: #0369a1; font-weight: 600; }
  .badge-jeditor { background: #fef3c7; color: #b45309; border: 1px solid #fde68a; font-weight: 700; }
  .badge-wiki { background: #e0e7ff; color: #3730a3; border: 1px solid #c7d2fe; font-weight: 700; }
  .badge-nomap { color: #94a3b8; font-size: 11px; }
  .badge-create-ok { background: #dcfce7; color: #15803d; font-weight: 600; }
  .badge-create-warn { background: #fee2e2; color: #b91c1c; font-weight: 600; }
  .select-filter {
    padding: 9px 12px;
    border: 1px solid var(--border);
    border-radius: 8px;
    background: white;
    font-size: 13px;
    color: var(--text);
    outline: none;
    cursor: pointer;
    transition: border-color 0.15s ease;
  }
  .select-filter:focus { border-color: var(--primary); box-shadow: 0 0 0 3px rgba(2, 132, 199, 0.15); }
  .project-pill {
    display: inline-block;
    background: #e8f1ff;
    color: #1557a4;
    border-radius: 4px;
    padding: 2px 6px;
    margin: 2px;
    font-size: 11px;
    font-weight: 500;
  }
  .field-title {
    font-size: 14px;
    font-weight: 700;
    color: #0f172a;
    display: block;
    margin-bottom: 2px;
  }
  .field-sub {
    font-size: 11px;
    color: var(--muted);
    display: block;
  }
  .context-box {
    margin-bottom: 8px;
    padding: 8px 10px;
    background: #f8fafc;
    border: 1px solid var(--border);
    border-radius: 6px;
    font-size: 12px;
  }
  .context-box:last-child { margin-bottom: 0; }
  details { margin-top: 4px; }
  summary { cursor: pointer; color: var(--primary); font-weight: 500; outline: none; }
  summary:hover { text-decoration: underline; }
  pre {
    margin: 6px 0 0 0;
    padding: 8px;
    background: #f1f5f9;
    border: 1px solid var(--border);
    border-radius: 6px;
    font-size: 11px;
    font-family: monospace;
    max-height: 240px;
    overflow-y: auto;
    white-space: pre-wrap;
    word-break: break-all;
  }
  tr[hidden] { display: none !important; }
  .view-panel.hidden { display: none; }
</style>
</head>
<body>
<header>
  <h1>커스텀 필드 기본값 설정 리포트</h1>
  <p class="desc">Default Value가 설정된 커스텀 필드 중심(Key) 현황 및 Jira Data Center / Cloud 바로가기 링크 (''' + ('HTML/JEditor 템플릿 대상 · 비-HTML 제외' if html_only else '전체 필드 대상 · 비-HTML 포함') + (' · DC Create 화면 배치 확인 항목만 · Cloud 화면 별도 확인' if create_screen_only else ' · 화면 미배치/미확인 항목 포함') + ''')</p>
  <div class="stats-bar">
    <div class="stat-badge"><span class="stat-label">기본값 보유 커스텀 필드 (Key)</span><span class="stat-val">''' + str(len(grouped_fields)) + '''개</span></div>
    <div class="stat-badge"><span class="stat-label">적용 대상 프로젝트</span><span class="stat-val">''' + str(len(checked_projects)) + '''개</span></div>
    <div class="stat-badge"><span class="stat-label">전체 기본값 컨텍스트 행</span><span class="stat-val">''' + str(len(rows)) + '''건</span></div>
    <div class="stat-badge"><span class="stat-label">필터링 대상</span><span class="stat-val">''' + ('HTML/JEditor 대상' if html_only else '전체 필드 타입') + '''</span></div>
''')
        jeditor_field_count = sum(1 for f in grouped_fields.values() if any('jeditor' in str(r or '').lower() for r in f.get('dc_renderers', set())))
        if jeditor_field_count > 0:
            out.write(f'''    <div class="stat-badge"><span class="stat-label">DC JEditor 필드 (Cloud 변경 대상)</span><span class="stat-val" style="color:#d97706;">{jeditor_field_count}개 필드</span></div>\n''')
        if has_dc:
            out.write(f'''    <div class="stat-badge"><span class="stat-label">Jira DC 환경</span><span class="stat-val">{escape(dc_env.upper())}</span></div>''')
        if has_cloud:
            out.write(f'''    <div class="stat-badge"><span class="stat-label">Cloud 매핑 성공 필드</span><span class="stat-val">{unique_mapped_fields} / {len(grouped_fields)}개</span></div>''')
        if has_screen_info:
            out.write(f'''    <div class="stat-badge"><span class="stat-label">Create 화면 포함</span><span class="stat-val" style="color:#15803d;">{on_screen_count}건</span></div>\n''')
            out.write(f'''    <div class="stat-badge"><span class="stat-label">Create 화면 누락 (미적용)</span><span class="stat-val" style="color:#b91c1c;">{missing_screen_count}건</span></div>\n''')
        out.write('''  </div>\n''')

        if has_dc or has_cloud:
            out.write('  <div class="env-info">\n')
            if dc_url:
                out.write(f'    <strong>Jira DC 환경:</strong> <span class="env-pill env-pill-dc">DC ({escape(dc_env.upper())})</span> <a class="env-link" href="{escape(dc_url)}" target="_blank" rel="noopener noreferrer">{escape(dc_url)}</a>\n')
            if dc_url and has_cloud:
                out.write('    <span style="margin:0 10px;color:#93c5fd;">|</span>\n')
            if has_cloud:
                out.write('    <strong>Jira Cloud 연동 환경:</strong>\n')
                if sandbox_url:
                    out.write(f'    <span class="env-pill env-pill-sandbox">Sandbox</span> <a class="env-link" href="{escape(sandbox_url)}" target="_blank" rel="noopener noreferrer">{escape(sandbox_url)}</a>\n')
                if ops_url:
                    out.write(f'    <span class="env-pill env-pill-ops">Cloud Ops</span> <a class="env-link" href="{escape(ops_url)}" target="_blank" rel="noopener noreferrer">{escape(ops_url)}</a>\n')
                if mapping_file:
                    out.write(f'    <span style="margin-left:auto;color:#475569;font-size:11px;">매핑 파일: {escape(str(mapping_file))}</span>\n')
            out.write('''    <div style="width:100%;margin-top:8px;font-size:12px;color:#92400e;background:#fffbeb;border:1px solid #fde68a;padding:6px 12px;border-radius:6px;display:flex;align-items:center;gap:6px;">
      <span style="font-weight:700;">⚠️ 주의:</span> Jira DC는 운영 원본 환경이므로 변경하지 않으며(조회 전용), 커스텀 필드 <strong>Renderer 및 기본값 수정은 마이그레이션 대상인 Jira Cloud(Sandbox / Ops)에서 수행</strong>합니다.
    </div>\n''')
            out.write('  </div>\n')

        # 프로젝트 드롭다운 옵션 HTML 생성
        proj_options = ['<option value="">전체 프로젝트 (' + str(len(all_report_projects)) + '개)</option>']
        for pkey in all_report_projects:
            proj_options.append(f'<option value="{escape(pkey)}">{escape(pkey)}</option>')
        proj_options_html = '\n    '.join(proj_options)

        out.write('''</header>
<div class="tab-bar">
  <button id="btnTabGrouped" class="tab-btn active" onclick="switchView('grouped')">커스텀 필드 기준 보기 (Key: Custom Field · ''' + str(len(grouped_fields)) + '''개)</button>
  <button id="btnTabFlat" class="tab-btn" onclick="switchView('flat')">프로젝트별 전체 상세 보기 (Flat Table · ''' + str(len(rows)) + '''행)</button>
</div>
<div class="toolbar">
  <input type="search" id="quickSearch" class="search-input" placeholder="커스텀 필드명, Field ID, Cloud ID, 프로젝트, 화면명, Renderer 검색..." autocomplete="off">
  <select id="projectSelect" class="select-filter" onchange="filter()">
    ''' + proj_options_html + '''
  </select>
  <select id="rendererFilter" class="select-filter" onchange="filter()">
    <option value="">Renderer: 전체</option>
    <option value="jeditor">⚡ DC JEditor 필드만 (Cloud 변경 대상)</option>
    <option value="wiki">📝 DC Wiki 필드만</option>
    <option value="other">기타 / 기본(Default)만</option>
  </select>
  <select id="screenFilter" class="select-filter" onchange="filter()">
    <option value="">Create 화면: 전체</option>
    <option value="ok">✅ Create 화면 포함만</option>
    <option value="warn">⚠️ Create 화면 누락만</option>
  </select>
  <span id="matchCount" class="count-label">전체 ''' + str(len(grouped_fields)) + '''개 필드 표시 중</span>
  <span id="progressCount" class="count-label" aria-live="polite"></span>
  <button type="button" id="copyReport" class="tab-btn">전체 내용 복사</button>
  <span id="copyStatus" class="count-label" role="status"></span>
</div>

<!-- 1. 커스텀 필드 Key 기준 메인 테이블 -->
<div id="viewGrouped" class="table-wrap view-panel">
  <table>
    <thead>
      <tr>
        <th>작업 완료</th>
        <th style="width:26%;">커스텀 필드 (Key)</th>
        <th style="width:36%;">Jira 설정 링크 (Cloud 수정 ⚡ / DC 확인)</th>
        <th style="width:18%;">적용 대상 프로젝트</th>
        <th style="width:20%;">컨텍스트 및 기본값 설정</th>
      </tr>
    </thead>
    <tbody id="groupedTableBody">
''')

        # 동일 필드의 중복 컨텍스트가 아닌 고유 프로젝트 수로 내림차순 정렬한다.
        for fid, f in sorted(grouped_fields.items(), key=lambda item: (-len(item[1]['projects']), item[0])):
            projs_sorted = sorted(f['projects'].items())
            projs_keys = [p[0] for p in projs_sorted]
            search_text = ' '.join([
                fid,
                f['field_name'],
                f['field_type'],
                f['cloud_field_id'],
                ' '.join(sorted(f.get('dc_renderers', set()))),
                ' '.join(projs_keys),
                ' '.join([p[1] for p in projs_sorted]),
            ]).lower()

            # Create 화면 상태 집계
            f_screens = [r.get('on_create_screen') for r in rows if r.get('field_id') == fid and r.get('on_create_screen') is not None]
            if f_screens:
                if all(s is True for s in f_screens):
                    field_screen_status = 'ok'
                    screen_badge = '<span class="badge-tag badge-create-ok" style="margin-top:4px;display:inline-block;">✅ Create 화면 포함</span>'
                elif all(s is False for s in f_screens):
                    field_screen_status = 'warn'
                    screen_badge = '<span class="badge-tag badge-create-warn" style="margin-top:4px;display:inline-block;" title="Create 화면에 필드가 없어 기본값이 자동 적용되지 않습니다!">⚠️ Create 화면 누락</span>'
                else:
                    field_screen_status = 'warn'
                    screen_badge = '<span class="badge-tag badge-create-warn" style="margin-top:4px;display:inline-block;" title="일부 프로젝트/화면에 필드가 누락되어 있습니다.">⚠️ 일부 Create 화면 누락</span>'
            else:
                field_screen_status = 'none'
                screen_badge = ''

            # DC Renderer 상태 뱃지
            dc_renderers_list = sorted(f.get('dc_renderers', set()))
            if dc_renderers_list:
                dc_r_str = ', '.join(dc_renderers_list)
                if any('jeditor' in r.lower() for r in dc_renderers_list):
                    dc_renderer_badge = f'<span class="badge-tag badge-jeditor" style="margin-top:3px;display:inline-block;" title="DC에서 JEditor 사용 중 → Cloud에서 Wiki Style Renderer로 수정 대상">⚡ DC 원본: {escape(dc_r_str)} (Cloud 수정 대상)</span>'
                elif any('wiki' in r.lower() for r in dc_renderers_list):
                    dc_renderer_badge = f'<span class="badge-tag badge-wiki" style="margin-top:3px;display:inline-block;">DC 원본: {escape(dc_r_str)}</span>'
                else:
                    dc_renderer_badge = f'<span class="badge-tag" style="margin-top:3px;display:inline-block;">DC 원본: {escape(dc_r_str)}</span>'
            else:
                dc_renderer_badge = '<span class="badge-tag badge-nomap" style="margin-top:3px;display:inline-block;">DC 원본: 기본(Default)</span>'

            rdr_types = ' '.join(sorted(f.get('dc_renderers', set()))) or 'default'
            out.write(f'      <tr data-field="{escape(str(fid))}" data-search="{escape(search_text)}" data-projects="{escape(" ".join(projs_keys))}" data-screen="{field_screen_status}" data-renderer="{escape(rdr_types)}">\n')
            out.write(f'        <td><input type="checkbox" class="group-progress" aria-label="{escape(str(fid))} 전체 작업 완료"></td>\n')
            # 1열: 커스텀 필드 (Key)
            out.write(f'''        <td>
          <span class="field-title">{escape(f["field_name"])}</span>
          <span class="field-sub">DC: <span class="badge-tag">{escape(fid)}</span></span>
          {dc_renderer_badge}
          <span class="field-sub" style="margin-top:2px;">타입: {escape(f["field_type"])}</span>
          {screen_badge}
        </td>\n''')

            # 2열: Jira 설정 링크 (Cloud 수정 ⚡ / DC 원본 확인)
            cloud_id = f.get('cloud_field_id')
            dc_link = f.get('dc_config_url')

            out.write('        <td>\n')
            # 1) Jira Cloud 영역 (수정 대상 ⚡)
            out.write('          <div style="margin-bottom:8px;padding-bottom:8px;border-bottom:1px dashed var(--border);">\n')
            if cloud_id:
                out.write(f'            <div style="margin-bottom:4px;"><span class="field-sub" style="font-weight:700;color:#0f172a;display:inline-block;width:68px;">Cloud 대상:</span> <span class="badge-tag badge-cloud">{escape(cloud_id)}</span></div>\n')

                # Sandbox
                if sandbox_url:
                    s_cfg_url = f.get('cloud_sandbox_url')
                    s_layout_url = f.get('cloud_sandbox_field_layouts_url')
                    out.write('            <div style="margin-bottom:4px;display:flex;align-items:center;gap:4px;flex-wrap:wrap;">\n')
                    out.write('              <span class="env-pill env-pill-sandbox" style="font-size:10px;padding:2px 5px;">Sandbox</span>\n')
                    for pkey in projs_keys:
                        project_url = build_cloud_project_fields_url(sandbox_url, pkey)
                        out.write(f'              <a class="btn-link btn-renderer" href="{escape(project_url)}" target="_blank" rel="noopener noreferrer">{escape(pkey)} 필드 수정 ↗</a>\n')
                    if s_cfg_url:
                        out.write(f'              <a class="btn-link btn-sandbox" href="{escape(s_cfg_url)}" target="_blank" rel="noopener noreferrer" title="Cloud Sandbox 기본값/컨텍스트 설정">기본값 설정 ↗</a>\n')
                    if s_layout_url:
                        out.write(f'              <a class="btn-link btn-layout" href="{escape(s_layout_url)}" target="_blank" rel="noopener noreferrer" title="Cloud Sandbox 커스텀 필드 구성">필드 구성 ↗</a>\n')
                    out.write('            </div>\n')

                # Ops
                if ops_url:
                    o_cfg_url = f.get('cloud_ops_url')
                    o_layout_url = f.get('cloud_ops_field_layouts_url')
                    out.write('            <div style="display:flex;align-items:center;gap:4px;flex-wrap:wrap;">\n')
                    out.write('              <span class="env-pill env-pill-ops" style="font-size:10px;padding:2px 5px;">Cloud Ops</span>\n')
                    for pkey in projs_keys:
                        project_url = build_cloud_project_fields_url(ops_url, pkey)
                        out.write(f'              <a class="btn-link btn-renderer" href="{escape(project_url)}" target="_blank" rel="noopener noreferrer">{escape(pkey)} 필드 수정 ↗</a>\n')
                    if o_cfg_url:
                        out.write(f'              <a class="btn-link btn-ops" href="{escape(o_cfg_url)}" target="_blank" rel="noopener noreferrer" title="Cloud Ops 기본값/컨텍스트 설정">기본값 설정 ↗</a>\n')
                    if o_layout_url:
                        out.write(f'              <a class="btn-link btn-layout" href="{escape(o_layout_url)}" target="_blank" rel="noopener noreferrer" title="Cloud Ops 커스텀 필드 구성">필드 구성 ↗</a>\n')
                    out.write('            </div>\n')
            elif has_cloud:
                out.write('            <div><span class="field-sub" style="font-weight:700;color:#0f172a;display:inline-block;width:68px;">Cloud:</span> <span class="badge-nomap">매핑 정보 없음</span>')
                out.write('</div>\n')
            else:
                out.write('            <div><span class="badge-nomap">Cloud 연동 미설정</span></div>\n')
            out.write('          </div>\n')

            # 2) Jira DC 영역 (운영 원본 · 조회 전용)
            out.write('          <div style="display:flex;align-items:center;gap:4px;flex-wrap:wrap;">\n')
            out.write('            <span class="field-sub" style="font-weight:600;color:#64748b;min-width:68px;">DC (조회용):</span>\n')
            if dc_link:
                out.write(f'            <a class="btn-link btn-dc" href="{escape(dc_link)}" target="_blank" rel="noopener noreferrer" title="DC 기본값/컨텍스트 설정 확인 (조회 전용 · 수정 금지)">DC 기본값 확인 ↗</a>\n')
            else:
                out.write('            <span class="badge-nomap">-</span>\n')
            out.write('          </div>\n')
            out.write('        </td>\n')

            # 3열: 적용 대상 프로젝트
            out.write('        <td>\n')
            out.write(f'          <strong>{len(projs_sorted)}개 프로젝트</strong><br>\n')
            for pkey, pname in projs_sorted:
                out.write(f'          <span class="project-pill" title="{escape(pname)}">{escape(pkey)}</span>\n')
            out.write('        </td>\n')

            # 4열: 컨텍스트 및 기본값
            out.write('        <td>\n')
            out.write(f'          <details><summary>{len(f["contexts"])}개 컨텍스트 / 기본값 보기</summary>\n')
            for ctx in f['contexts'].values():
                c_name = ctx.get('context_name') or 'Default'
                c_scope = ctx.get('context_scope') or 'Global'
                c_xml = str(ctx.get('default_value_xml') or '')
                ctx_projs = sorted(ctx.get('projects', []))
                out.write('            <div class="context-box">\n')
                out.write(f'              <strong>{escape(str(c_name))}</strong> <span class="field-sub">{escape(str(c_scope))} · 설정 ID: {escape(str(ctx.get("field_configuration_id") or ""))} · 기본값 ID: {escape(str(ctx.get("default_value_id") or ""))}</span>\n')
                if ctx.get('create_screen_name'):
                    tab_str = f' (탭: {escape(ctx["create_screen_tab"])})' if ctx.get('create_screen_tab') else ''
                    out.write(f'              <span class="field-sub" style="color:#15803d;font-weight:600;">✅ Create 화면: {escape(ctx["create_screen_name"])}{tab_str}</span>\n')
                elif ctx.get('on_create_screen') is False:
                    out.write('              <span class="field-sub" style="color:#b91c1c;font-weight:600;">⚠️ Create 화면 누락 (기본값 미동작)</span>\n')
                if ctx_projs:
                    out.write(f'              <span class="field-sub">적용 대상: {escape(", ".join(ctx_projs))}</span>\n')
                if c_xml:
                    out.write(f'              <details><summary>XML 내용 ({len(c_xml):,}자)</summary><pre>{escape(c_xml)}</pre></details>\n')
                out.write('            </div>\n')
            out.write('          </details>\n')
            out.write('        </td>\n')

            out.write('      </tr>\n')

        out.write('''    </tbody>
  </table>
</div>

<!-- 2. 프로젝트별 상세 행 플랫 테이블 -->
<div id="viewFlat" class="table-wrap view-panel hidden">
  <table>
    <thead>
      <tr>
''')
        for col_id, col_label in flat_columns:
            out.write(f'        <th>{escape(col_label)}</th>\n')
        out.write('''      </tr>
    </thead>
    <tbody id="flatTableBody">
''')

        for r in rows:
            r_screen = r.get('on_create_screen')
            r_screen_status = 'ok' if r_screen is True else ('warn' if r_screen is False else 'none')
            rdr_val = str(r.get('renderer') or 'default')
            search_text = ' '.join([
                str(r.get('field_id') or ''),
                str(r.get('field_name') or ''),
                str(r.get('renderer') or ''),
                str(r.get('project_key') or ''),
                str(r.get('project_name') or ''),
                str(r.get('cloud_field_id') or ''),
                str(r.get('context_name') or ''),
                str(r.get('create_screen_name') or ''),
            ]).lower()
            progress_values = [r.get(k) for k in ('field_id', 'project_key', 'context_id', 'issue_type_id', 'field_configuration_id', 'default_value_id', 'default_value_xml')]
            progress_key = sha256(json.dumps(progress_values, ensure_ascii=False, default=str).encode('utf-8')).hexdigest()
            out.write(f'      <tr data-field="{escape(str(r.get("field_id") or ""))}" data-progress-key="{progress_key}" data-search="{escape(search_text)}" data-project="{escape(str(r.get("project_key") or ""))}" data-screen="{r_screen_status}" data-renderer="{escape(rdr_val)}">\n')

            for col_id, _ in flat_columns:
                if col_id == 'progress':
                    out.write('        <td><input type="checkbox" class="row-progress" aria-label="이 행의 작업 완료"></td>\n')
                elif col_id == 'field_id':
                    val = r.get('field_id', '')
                    out.write(f'        <td><span class="badge-tag">{escape(str(val))}</span></td>\n')
                elif col_id == 'dc_renderer':
                    rdr = r.get('renderer')
                    if rdr and 'jeditor' in str(rdr).lower():
                        out.write(f'        <td><span class="badge-tag badge-jeditor" title="DC 원본이 JEditor이므로 Cloud에서 Wiki Style Renderer로 수정 필요">⚡ {escape(str(rdr))}</span></td>\n')
                    elif rdr and 'wiki' in str(rdr).lower():
                        out.write(f'        <td><span class="badge-tag badge-wiki">{escape(str(rdr))}</span></td>\n')
                    elif rdr:
                        out.write(f'        <td><span class="badge-tag">{escape(str(rdr))}</span></td>\n')
                    else:
                        out.write('        <td><span class="badge-nomap">기본(Default)</span></td>\n')
                elif col_id == 'cloud_field_id':
                    val = r.get('cloud_field_id', '')
                    if val:
                        out.write(f'        <td><span class="badge-tag badge-cloud">{escape(str(val))}</span></td>\n')
                    else:
                        out.write('        <td><span class="badge-nomap">매핑 없음</span></td>\n')
                elif col_id == 'cloud_renderer':
                    cid = r.get('cloud_field_id')
                    s_r = build_cloud_project_fields_url(sandbox_url, r.get('project_key'))
                    o_r = build_cloud_project_fields_url(ops_url, r.get('project_key'))
                    s_l = r.get('cloud_sandbox_field_layouts_url')
                    o_l = r.get('cloud_ops_field_layouts_url')
                    links_parts = []
                    if s_r:
                        lbl = "Sandbox 필드 수정 ↗" if o_r else "필드 수정 ↗"
                        links_parts.append(f'<a class="btn-link btn-renderer" href="{escape(s_r)}" target="_blank" rel="noopener noreferrer">{lbl}</a>')
                    if o_r:
                        lbl = "Ops 필드 수정 ↗" if s_r else "필드 수정 ↗"
                        links_parts.append(f'<a class="btn-link btn-renderer" href="{escape(o_r)}" target="_blank" rel="noopener noreferrer">{lbl}</a>')
                    if s_l and not s_r:
                        links_parts.append(f'<a class="btn-link btn-layout" href="{escape(s_l)}" target="_blank" rel="noopener noreferrer">Sandbox 필드 구성 ↗</a>')
                    if o_l and not o_r:
                        links_parts.append(f'<a class="btn-link btn-layout" href="{escape(o_l)}" target="_blank" rel="noopener noreferrer">Ops 필드 구성 ↗</a>')

                    if links_parts:
                        out.write(f'        <td>{" ".join(links_parts)}</td>\n')
                    elif cid:
                        out.write('        <td><span class="badge-nomap">-</span></td>\n')
                    else:
                        out.write('        <td><span class="badge-nomap">Cloud 매핑 없음</span></td>\n')
                elif col_id == 'dc_config_url':
                    d_url = r.get('dc_config_url')
                    if d_url:
                        out.write(f'        <td><a class="btn-link btn-dc" href="{escape(d_url)}" target="_blank" rel="noopener noreferrer" title="DC 기본값/컨텍스트 설정 확인 (조회 전용 · 수정 금지)">DC 기본값 확인 ↗</a></td>\n')
                    else:
                        out.write('        <td><span class="badge-nomap">-</span></td>\n')
                elif col_id == 'cloud_links':
                    links_html = []
                    s_url = r.get('cloud_sandbox_url')
                    o_url = r.get('cloud_ops_url')
                    c_url = r.get('cloud_config_url')
                    if s_url and o_url and (cloud_env == 'both' or not cloud_env or cloud_env in ('sandbox', 'ops')):
                        links_html.append(f'<a class="btn-link btn-sandbox" href="{escape(s_url)}" target="_blank" rel="noopener noreferrer">Sandbox 설정 ↗</a>')
                        links_html.append(f'<a class="btn-link btn-ops" href="{escape(o_url)}" target="_blank" rel="noopener noreferrer">Cloud Ops 설정 ↗</a>')
                    elif cloud_env == 'sandbox' and s_url:
                        links_html.append(f'<a class="btn-link btn-sandbox" href="{escape(s_url)}" target="_blank" rel="noopener noreferrer">Sandbox 설정 ↗</a>')
                    elif cloud_env == 'ops' and o_url:
                        links_html.append(f'<a class="btn-link btn-ops" href="{escape(o_url)}" target="_blank" rel="noopener noreferrer">Cloud Ops 설정 ↗</a>')
                    elif c_url:
                        links_html.append(f'<a class="btn-link btn-generic" href="{escape(c_url)}" target="_blank" rel="noopener noreferrer">기본값 설정 ↗</a>')

                    if links_html:
                        out.write(f'        <td>{"".join(links_html)}</td>\n')
                    else:
                        out.write('        <td><span class="badge-nomap">-</span></td>\n')
                elif col_id == 'on_create_screen':
                    scr_status = r.get('on_create_screen')
                    if scr_status is True:
                        out.write('        <td><span class="badge-tag badge-create-ok">✅ 포함</span></td>\n')
                    elif scr_status is False:
                        out.write('        <td><span class="badge-tag badge-create-warn" title="Create 화면에 필드가 없어 기본값이 동작하지 않습니다.">⚠️ 누락 (미적용)</span></td>\n')
                    else:
                        out.write('        <td><span class="badge-nomap">-</span></td>\n')
                elif col_id == 'create_screen_name':
                    s_name = r.get('create_screen_name') or ''
                    s_tab = r.get('create_screen_tab') or ''
                    if s_name:
                        tab_str = f' <span class="field-sub">(탭: {escape(s_tab)})</span>' if s_tab else ''
                        out.write(f'        <td><strong>{escape(s_name)}</strong>{tab_str}</td>\n')
                    elif r.get('on_create_screen') is False:
                        out.write('        <td><span class="badge-create-warn" style="font-size:11px;padding:2px 6px;border-radius:4px;">화면 미배치</span></td>\n')
                    else:
                        out.write('        <td>-</td>\n')
                elif col_id == 'default_value_xml':
                    val = str(r.get('default_value_xml') or '')
                    if len(val) > 80:
                        out.write(f'        <td><details><summary>XML 보기 ({len(val):,}자)</summary><pre>{escape(val)}</pre></details></td>\n')
                    elif val:
                        out.write(f'        <td><code>{escape(val)}</code></td>\n')
                    else:
                        out.write('        <td>-</td>\n')
                else:
                    val = r.get(col_id)
                    out.write(f'        <td>{escape(str(val if val is not None else ""))}</td>\n')

            out.write('      </tr>\n')

        out.write('''    </tbody>
  </table>
</div>

<script>
  let currentView = 'grouped';
  const q = document.getElementById('quickSearch');
  const projSel = document.getElementById('projectSelect');
  const rdrSel = document.getElementById('rendererFilter');
  const scrSel = document.getElementById('screenFilter');
  const count = document.getElementById('matchCount');

  const groupedRows = Array.from(document.querySelectorAll('#groupedTableBody tr'));
  const flatRows = Array.from(document.querySelectorAll('#flatTableBody tr'));
  const rowsByField = new Map();
  for (const row of flatRows) {
    if (!rowsByField.has(row.dataset.field)) rowsByField.set(row.dataset.field, []);
    rowsByField.get(row.dataset.field).push(row);
  }
  const progressCount = document.getElementById('progressCount');
  const copyStatus = document.getElementById('copyStatus');
  const storageKey = 'default-value-report-progress:' + location.pathname;
  let completed = {};
  try { completed = JSON.parse(localStorage.getItem(storageKey) || '{}') || {}; }
  catch (error) { copyStatus.textContent = '진행 상태 저장소를 사용할 수 없습니다.'; }

  function refreshProgress() {
    for (const row of flatRows) {
      row.querySelector('.row-progress').checked = !!completed[row.dataset.progressKey];
    }
    for (const group of groupedRows) {
      const related = rowsByField.get(group.dataset.field) || [];
      const done = related.filter(row => completed[row.dataset.progressKey]).length;
      const box = group.querySelector('.group-progress');
      box.checked = related.length > 0 && done === related.length;
      box.indeterminate = done > 0 && done < related.length;
    }
    const done = flatRows.filter(row => completed[row.dataset.progressKey]).length;
    progressCount.textContent = `작업 완료 ${done.toLocaleString()} / ${flatRows.length.toLocaleString()}행`;
  }

  function saveProgress() {
    try { localStorage.setItem(storageKey, JSON.stringify(completed)); }
    catch (error) { copyStatus.textContent = '진행 상태를 저장할 수 없습니다. 브라우저 저장 설정을 확인하세요.'; }
    refreshProgress();
  }

  for (const row of flatRows) {
    row.querySelector('.row-progress').addEventListener('change', event => {
      if (event.target.checked) completed[row.dataset.progressKey] = true;
      else delete completed[row.dataset.progressKey];
      saveProgress();
    });
  }
  for (const group of groupedRows) {
    group.querySelector('.group-progress').addEventListener('change', event => {
      for (const row of rowsByField.get(group.dataset.field) || []) {
        if (event.target.checked) completed[row.dataset.progressKey] = true;
        else delete completed[row.dataset.progressKey];
      }
      saveProgress();
    });
  }
  refreshProgress();

  document.getElementById('copyReport').addEventListener('click', async () => {
    // 필터나 현재 보기와 관계없이 상세 표 전체를 복사합니다.
    const table = document.querySelector('#viewFlat table').cloneNode(true);
    for (const row of table.querySelectorAll('tr[hidden]')) row.removeAttribute('hidden');
    for (const box of table.querySelectorAll('.row-progress')) {
      box.replaceWith(document.createTextNode(completed[box.closest('tr').dataset.progressKey] ? '완료' : '미완료'));
    }
    for (const details of table.querySelectorAll('details')) {
      const container = document.createElement('div');
      while (details.firstChild) container.appendChild(details.firstChild);
      details.replaceWith(container);
    }
    const wrapper = document.createElement('div');
    const title = document.createElement('h2');
    title.textContent = '커스텀 필드 기본값 설정 리포트';
    wrapper.append(title, table);
    try {
      if (navigator.clipboard && window.ClipboardItem) {
        await navigator.clipboard.write([new ClipboardItem({
          'text/html': new Blob([wrapper.outerHTML], {type: 'text/html'}),
          'text/plain': new Blob(['커스텀 필드 기본값 설정 리포트\\n' + Array.from(table.rows, row => Array.from(row.cells, cell => cell.textContent.trim()).join('\\t')).join('\\n')], {type: 'text/plain'})
        })]);
      } else {
        wrapper.style.position = 'fixed';
        wrapper.style.left = '-10000px';
        document.body.appendChild(wrapper);
        const selection = window.getSelection();
        const range = document.createRange();
        range.selectNodeContents(wrapper);
        selection.removeAllRanges();
        selection.addRange(range);
        const success = document.execCommand('copy');
        selection.removeAllRanges();
        wrapper.remove();
        if (!success) throw new Error('copy failed');
      }
      copyStatus.textContent = '전체 상세 내용을 복사했습니다. Confluence에 붙여넣으세요.';
    } catch (error) {
      wrapper.remove();
      copyStatus.textContent = '복사하지 못했습니다. 브라우저의 클립보드 권한을 확인하세요.';
    }
  });

  function switchView(mode) {
    currentView = mode;
    document.getElementById('btnTabGrouped').classList.toggle('active', mode === 'grouped');
    document.getElementById('btnTabFlat').classList.toggle('active', mode === 'flat');
    document.getElementById('viewGrouped').classList.toggle('hidden', mode !== 'grouped');
    document.getElementById('viewFlat').classList.toggle('hidden', mode !== 'flat');
    filter();
  }

  function filter() {
    const term = q ? q.value.trim().toLowerCase() : '';
    const selProj = projSel ? projSel.value.trim().toUpperCase() : '';
    const selRenderer = rdrSel ? rdrSel.value.trim() : '';
    const selScreen = scrSel ? scrSel.value.trim() : '';

    const rows = currentView === 'grouped' ? groupedRows : flatRows;
    const label = currentView === 'grouped' ? '필드' : '행';
    let visible = 0;

    for (const r of rows) {
      const matchTerm = !term || (r.dataset.search && r.dataset.search.includes(term));

      let matchProj = true;
      if (selProj) {
        if (currentView === 'grouped') {
          const projs = (r.dataset.projects || '').split(/\\s+/);
          matchProj = projs.includes(selProj);
        } else {
          matchProj = (r.dataset.project || '').toUpperCase() === selProj;
        }
      }

      let matchRenderer = true;
      if (selRenderer) {
        const rdr = (r.dataset.renderer || '').toLowerCase();
        if (selRenderer === 'jeditor') {
          matchRenderer = rdr.includes('jeditor');
        } else if (selRenderer === 'wiki') {
          matchRenderer = rdr.includes('wiki');
        } else if (selRenderer === 'other') {
          matchRenderer = !rdr.includes('jeditor') && !rdr.includes('wiki');
        }
      }

      let matchScreen = true;
      if (selScreen) {
        const scr = r.dataset.screen || '';
        if (selScreen === 'ok') {
          matchScreen = (scr === 'ok');
        } else if (selScreen === 'warn') {
          matchScreen = (scr === 'warn' || scr === 'mixed');
        }
      }

      const match = matchTerm && matchProj && matchRenderer && matchScreen;
      r.hidden = !match;
      if (match) visible++;
    }

    const hasFilter = term || selProj || selRenderer || selScreen;
    if (count) {
      count.textContent = hasFilter
        ? `${visible.toLocaleString()}개 일치 (전체 ${rows.length.toLocaleString()}개 중)`
        : `전체 ${rows.length.toLocaleString()}개 ${label} 표시 중`;
    }
  }

  if (q) q.addEventListener('input', filter);
  if (projSel) projSel.addEventListener('change', filter);
  if (rdrSel) rdrSel.addEventListener('change', filter);
  if (scrSel) scrSel.addEventListener('change', filter);
</script>
</body>
</html>
''')
