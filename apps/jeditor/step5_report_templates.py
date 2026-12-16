"""HTML and Confluence report builders for step5_check_jeditor_templates_sql."""
from __future__ import annotations

from datetime import datetime
import html
import json
from pathlib import Path
import time

from common_utils import format_size as _format_size


def format_size(size_bytes: int | float) -> str:
    return _format_size(size_bytes, precision=1)


def _core():
    import step5_check_jeditor_templates_sql as core
    return core

def write_confluence_report(
    records: list[dict],
    output_path: Path | None = None,
) -> None:
    """Writes a dedicated, clean standalone HTML page with the Confluence-ready table.
    Opening this file in any browser allows 1-click clipboard copying of the full or filtered table to Confluence.
    """
    core = _core()
    if output_path is None:
        output_path = core.DEFAULT_CONFLUENCE_REPORT
    core.log_progress(f"📄 Confluence 전용 리포트 생성 시작 (총 {len(records):,}개 항목)...")
    c_start = time.monotonic()
    total_templates = len(records)
    target_records = [r for r in records if r.get("is_migration_target", False)]
    excluded_records = [r for r in records if not r.get("is_migration_target", False)]
    target_count = len(target_records)
    excluded_count = len(excluded_records)

    unique_projects = sorted(list({r.get("project") for r in records if r.get("project")}))
    projects_count = len(unique_projects)

    project_options = ['<option value="">모든 프로젝트 (전체)</option>']
    for p in unique_projects:
        project_options.append(f'<option value="{html.escape(p)}">{html.escape(p)}</option>')
    project_options_html = "\n        ".join(project_options)

    table_html = core.generate_confluence_table_html(records)
    json_records_str = json.dumps(records, ensure_ascii=False)

    page_html = f"""<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>JEditor 템플릿 현황 리포트 (Confluence 복사용)</title>
  <style>
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
      background-color: #f4f5f7;
      color: #172b4d;
      margin: 0;
      padding: 32px 40px;
    }}
    .container {{
      max-width: 1400px;
      margin: 0 auto;
      background: #ffffff;
      border: 1px solid #dfe1e6;
      border-radius: 8px;
      box-shadow: 0 1px 3px rgba(9, 30, 66, 0.08);
      padding: 28px 36px;
    }}
    .header {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      border-bottom: 2px solid #ebecf0;
      padding-bottom: 18px;
      margin-bottom: 20px;
    }}
    .header h1 {{
      font-size: 22px;
      margin: 0 0 6px 0;
      color: #172b4d;
    }}
    .header p {{
      margin: 0;
      font-size: 13px;
      color: #6b778c;
    }}
    .actions {{
      display: flex;
      gap: 10px;
      align-items: center;
    }}
    .btn {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 8px 16px;
      font-size: 13px;
      font-weight: 600;
      border-radius: 4px;
      border: 1px solid #dfe1e6;
      background: #ffffff;
      color: #172b4d;
      cursor: pointer;
      transition: all 0.15s ease;
    }}
    .btn:hover {{ background: #ebecf0; }}
    .btn-primary {{
      background: #0052cc;
      color: #ffffff;
      border-color: #0052cc;
    }}
    .btn-primary:hover {{ background: #0747a6; }}
    .guide-banner {{
      background: #deebff;
      border-left: 4px solid #0052cc;
      padding: 12px 16px;
      border-radius: 4px;
      margin-bottom: 20px;
      font-size: 13px;
      line-height: 1.5;
    }}
    .guide-banner strong {{ color: #0747a6; }}
    .filter-card {{
      background: #f4f5f7;
      border: 1px solid #dfe1e6;
      border-radius: 6px;
      padding: 12px 16px;
      margin-bottom: 20px;
      display: flex;
      flex-wrap: wrap;
      gap: 12px;
      align-items: center;
    }}
    .search-box {{
      flex: 1 1 220px;
    }}
    .search-box input {{
      width: 100%;
      padding: 8px 12px;
      font-size: 13px;
      border: 1px solid #dfe1e6;
      border-radius: 4px;
      box-sizing: border-box;
      outline: none;
      background: #ffffff;
    }}
    .search-box input:focus {{
      border-color: #0052cc;
    }}
    .filter-select {{
      padding: 7px 12px;
      font-size: 13px;
      border: 1px solid #dfe1e6;
      border-radius: 4px;
      background: #ffffff;
      cursor: pointer;
      color: #172b4d;
      outline: none;
    }}
    .filter-select:focus {{
      border-color: #0052cc;
    }}
    .stats-info {{
      font-size: 13px;
      color: #42526e;
    }}
    .stats-info strong {{
      color: #0052cc;
    }}
    .filter-btns {{
      display: flex;
      gap: 8px;
      margin-left: auto;
    }}
    .filter-chips-row {{
      display: flex;
      gap: 8px;
      margin-bottom: 16px;
      align-items: center;
    }}
    .chip-btn {{
      padding: 5px 12px;
      font-size: 12px;
      font-weight: 600;
      border-radius: 14px;
      border: 1px solid #dfe1e6;
      background: #ffffff;
      color: #42526e;
      cursor: pointer;
      transition: all 0.15s;
    }}
    .chip-btn:hover {{ background: #ebecf0; }}
    .chip-btn.active {{
      background: #0052cc;
      color: #ffffff;
      border-color: #0052cc;
    }}
    .chip-btn.chip-target.active {{
      background: #00875a;
      color: #ffffff;
      border-color: #00875a;
    }}
    .chip-btn.chip-excluded.active {{
      background: #de350b;
      color: #ffffff;
      border-color: #de350b;
    }}
    .table-wrapper {{
      overflow-x: auto;
      margin-top: 10px;
      border: 1px solid #dfe1e6;
      border-radius: 4px;
    }}
    .toast {{
      position: fixed;
      bottom: 24px;
      right: 24px;
      background: #172b4d;
      color: #ffffff;
      padding: 12px 20px;
      border-radius: 6px;
      font-size: 13px;
      font-weight: 600;
      box-shadow: 0 4px 12px rgba(9, 30, 66, 0.25);
      z-index: 1000;
      opacity: 0;
      transform: translateY(10px);
      transition: all 0.25s ease;
      pointer-events: none;
    }}
    .toast.show {{
      opacity: 1;
      transform: translateY(0);
    }}
  </style>
</head>
<body>
  <div class="container">
    <div class="header">
      <div>
        <h1>📋 JEditor 템플릿 현황 리포트 (Confluence 복사용)</h1>
        <p>생성 시각: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")} &middot; Jira Active Objects (AO_BF4748_PROJECT_TEMPLATE) 기반</p>
      </div>
      <div class="actions">
        <a href="template_report.html" class="btn" style="text-decoration:none;">
          📊 인터랙티브 대시보드 ↗
        </a>
      </div>
    </div>

    <div class="guide-banner">
      💡 <strong>Confluence 표 전체 복사 및 붙여넣기 팁:</strong><br>
      하단의 <strong>[🎯 마이그레이션 대상만 ({target_count}건)]</strong>을 선택한 후 <strong>[📋 필터 결과 표 전체 복사]</strong> 버튼을 누르고 Confluence 편집 창에서 <strong>붙여넣기(Ctrl+V / Cmd+V)</strong>하면 <strong>이슈 타입 및 필드가 정상 설정된 마이그레이션 대상 표만</strong> 즉시 들어갑니다.
    </div>

    <div class="filter-chips-row">
      <span style="font-size:12px;font-weight:bold;color:#6b778c;">빠른 필터:</span>
      <button type="button" class="chip-btn active" data-filter="all" onclick="setTargetFilter('all', this)">
        📋 전체 ({total_templates})
      </button>
      <button type="button" class="chip-btn chip-target" data-filter="target" onclick="setTargetFilter('target', this)">
        🎯 마이그레이션 대상만 ({target_count})
      </button>
      <button type="button" class="chip-btn chip-excluded" data-filter="excluded" onclick="setTargetFilter('excluded', this)">
        ⚠️ 미설정/제외 대상만 ({excluded_count})
      </button>
    </div>

    <div class="filter-card">
      <div class="search-box">
        <input type="text" id="searchInput" placeholder="프로젝트, 템플릿명, 필드명, 키워드 검색..." oninput="applyFilters()" />
      </div>
      <select id="targetFilter" class="filter-select font-bold" onchange="applyFilters()">
        <option value="all">📋 전체 템플릿 ({total_templates}건)</option>
        <option value="target">🎯 마이그레이션 대상만 ({target_count}건)</option>
        <option value="excluded">⚠️ 미설정/제외 대상만 ({excluded_count}건)</option>
        <option value="cloud_mapped">☁️ Cloud 설정 링크 있음 (매핑 완료)</option>
        <option value="cloud_unmapped">⚪ Cloud 설정 링크 없음 (미매핑/시스템필드)</option>
        <option value="jeditor_renderer">🎨 JEditor Renderer 적용 건만</option>
        <option value="non_jeditor_renderer">⚠️ 비-JEditor Renderer 건만</option>
        <option value="missing_autofill">🚫 Autofill 미설정 건만</option>
        <option value="missing_field">🚫 필드 미지정 건만</option>
        <option value="missing_itype">🚫 이슈 타입 미지정 건만</option>
      </select>
      <select id="projectFilter" class="filter-select" onchange="applyFilters()">
        {project_options_html}
      </select>
      <div class="stats-info">
        표시: <strong id="visibleCount">{total_templates}</strong> / {total_templates} 건
      </div>
      <div class="filter-btns">
        <button type="button" class="btn btn-primary" id="btnCopyFiltered" onclick="copyConfluenceTable()">
          📋 필터 결과 표 전체 복사 (<span id="btnCopyCount">{total_templates}</span>건)
        </button>
        <button type="button" class="btn" onclick="copyMarkdownTable()">
          📝 Markdown 표 복사
        </button>
      </div>
    </div>

    <div class="table-wrapper" id="tableContainer">
      {table_html}
    </div>
  </div>

  <div id="toast" class="toast"></div>

  <script>
    const TEMPLATES_DATA = {json_records_str};

    function showToast(message) {{
      const t = document.getElementById('toast');
      t.textContent = message;
      t.classList.add('show');
      setTimeout(() => t.classList.remove('show'), 2800);
    }}

    function escapeHtml(value) {{
      return String(value ?? '').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}})[c]);
    }}

    function getVisibleTemplates() {{
      const search = (document.getElementById('searchInput')?.value || '').toLowerCase().trim();
      const proj = (document.getElementById('projectFilter')?.value || '').toLowerCase().trim();
      const target = (document.getElementById('targetFilter')?.value || 'all');

      return TEMPLATES_DATA.filter(t => {{
        const text = `${{t.project}} ${{t.project_name || ''}} ${{t.name}} ${{t.description || ''}} ${{t.fields_str || ''}} ${{t.renderer_str || t.renderer || ''}} ${{t.issue_types_str || ''}} ${{t.code || ''}}`.toLowerCase();
        const matchSearch = !search || text.includes(search);
        const matchProj = !proj || (t.project || '').toLowerCase() === proj;

        const rRenderer = (t.renderer_str || t.renderer || '').toLowerCase();
        let matchTarget = true;
        if (target === 'target') matchTarget = t.is_migration_target;
        else if (target === 'excluded') matchTarget = !t.is_migration_target;
        else if (target === 'cloud_mapped') matchTarget = Boolean(t.cloud_url);
        else if (target === 'cloud_unmapped') matchTarget = !Boolean(t.cloud_url);
        else if (target === 'jeditor_renderer') matchTarget = rRenderer.includes('jeditor');
        else if (target === 'non_jeditor_renderer') matchTarget = !rRenderer.includes('jeditor');
        else if (target === 'missing_autofill') matchTarget = !t.has_autofill;
        else if (target === 'missing_field') matchTarget = !t.has_field;
        else if (target === 'missing_itype') matchTarget = !t.has_issue_type;

        return matchSearch && matchProj && matchTarget;
      }});
    }}

    function generateConfluenceHtml(records) {{
      let rows = records.map((r, idx) => {{
        const pkey = r.project || '';
        const pname = r.project_name || '';
        const pnameSub = (pname && pname !== pkey) ? `<br/><span style="color:#6b778c;font-size:11px;">${{escapeHtml(pname)}}</span>` : '';
        const desc = r.description ? escapeHtml(r.description) : '-';

        let linkParts = [];
        if (r.url && r.url !== '#') {{
          linkParts.push(`<a href="${{escapeHtml(r.url)}}" target="_blank" rel="noopener noreferrer" style="color:#0052cc;text-decoration:none;font-weight:bold;display:block;margin-bottom:3px;">DC 설정 ↗</a>`);
        }}
        if (r.cloud_url) {{
          const cloudTitle = `Cloud 기본값 설정 (${{r.cloud_field_id || ''}})`;
          linkParts.push(`<a href="${{escapeHtml(r.cloud_url)}}" target="_blank" rel="noopener noreferrer" style="color:#00875a;text-decoration:none;font-weight:bold;display:block;" title="${{escapeHtml(cloudTitle)}}">Cloud 설정 ↗</a>`);
        }}
        const linkHtml = linkParts.length > 0 ? linkParts.join('') : '-';
        const contentHtml = r.cleaned_content || '(내용 없음)';

        const fieldHtml = r.has_field
          ? `<span style="background-color:#deebff;color:#0747a6;padding:2px 6px;border-radius:3px;font-weight:bold;font-size:11px;">${{escapeHtml(r.fields_str || 'Description')}}</span>`
          : `<span style="background-color:#ffebe6;color:#de350b;padding:2px 6px;border-radius:3px;font-weight:bold;font-size:11px;">${{escapeHtml(r.fields_str || '미지정 (필드 없음)')}}</span>`;

        const rendererStr = r.renderer_str || r.renderer || '-';
        const rendererHtml = rendererStr.toLowerCase().includes('jeditor')
          ? `<span style="background-color:#e3fcef;color:#006644;padding:2px 6px;border-radius:3px;font-weight:bold;font-size:11px;">${{escapeHtml(rendererStr)}}</span>`
          : (rendererStr === '-' || rendererStr.includes('미지정') || rendererStr.includes('확인 불가') || rendererStr.includes('미확인')
            ? `<span style="color:#6b778c;font-size:11px;">${{escapeHtml(rendererStr)}}</span>`
            : `<span style="background-color:#fff0b3;color:#172b4d;padding:2px 6px;border-radius:3px;font-weight:bold;font-size:11px;">⚠️ ${{escapeHtml(rendererStr)}}</span>`);

        const itypesHtml = r.has_issue_type
          ? `<span style="font-family:monospace;font-size:12px;color:#172b4d;">${{escapeHtml(r.issue_types_str || 'all')}}</span>`
          : `<span style="background-color:#ffebe6;color:#de350b;padding:2px 6px;border-radius:3px;font-weight:bold;font-size:11px;">${{escapeHtml(r.issue_types_str || '미지정 (이슈 타입 없음)')}}</span>`;

        return `    <tr style="border-bottom:1px solid #dfe1e6;">
      <td style="border:1px solid #dfe1e6;padding:8px 10px;text-align:center;font-family:monospace;color:#6b778c;">${{idx + 1}}</td>
      <td style="border:1px solid #dfe1e6;padding:8px 10px;"><strong>${{escapeHtml(pkey)}}</strong>${{pnameSub}}</td>
      <td style="border:1px solid #dfe1e6;padding:8px 10px;font-weight:bold;color:#172b4d;">${{escapeHtml(r.name)}}</td>
      <td style="border:1px solid #dfe1e6;padding:8px 10px;color:#172b4d;">${{desc}}</td>
      <td style="border:1px solid #dfe1e6;padding:8px 10px;">${{fieldHtml}}</td>
      <td style="border:1px solid #dfe1e6;padding:8px 10px;">${{rendererHtml}}</td>
      <td style="border:1px solid #dfe1e6;padding:8px 10px;">${{itypesHtml}}</td>
      <td style="border:1px solid #dfe1e6;padding:8px 10px;vertical-align:top;color:#172b4d;">
        <div style="line-height:1.45;font-size:12.5px;">
          ${{contentHtml}}
        </div>
      </td>
      <td style="border:1px solid #dfe1e6;padding:8px 10px;text-align:center;">${{linkHtml}}</td>
    </tr>`;
      }}).join('\\n');

      return `<table class="confluenceTable" border="1" style="border-collapse:collapse;width:100%;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;font-size:13px;color:#172b4d;border:1px solid #dfe1e6;">
  <thead>
    <tr style="background-color:#f4f5f7;border-bottom:2px solid #dfe1e6;text-align:left;">
      <th style="border:1px solid #dfe1e6;padding:10px 8px;text-align:center;width:40px;background-color:#f4f5f7;font-weight:bold;">#</th>
      <th style="border:1px solid #dfe1e6;padding:10px;text-align:left;width:140px;background-color:#f4f5f7;font-weight:bold;">프로젝트</th>
      <th style="border:1px solid #dfe1e6;padding:10px;text-align:left;min-width:180px;background-color:#f4f5f7;font-weight:bold;">템플릿명</th>
      <th style="border:1px solid #dfe1e6;padding:10px;text-align:left;min-width:150px;background-color:#f4f5f7;font-weight:bold;">설명</th>
      <th style="border:1px solid #dfe1e6;padding:10px;text-align:left;width:130px;background-color:#f4f5f7;font-weight:bold;">적용 필드</th>
      <th style="border:1px solid #dfe1e6;padding:10px;text-align:left;width:120px;background-color:#f4f5f7;font-weight:bold;">렌더러</th>
      <th style="border:1px solid #dfe1e6;padding:10px;text-align:left;width:110px;background-color:#f4f5f7;font-weight:bold;">적용 이슈 유형</th>
      <th style="border:1px solid #dfe1e6;padding:10px;text-align:left;min-width:260px;background-color:#f4f5f7;font-weight:bold;">템플릿 내용</th>
      <th style="border:1px solid #dfe1e6;padding:10px;text-align:center;width:90px;background-color:#f4f5f7;font-weight:bold;">Jira 설정</th>
    </tr>
  </thead>
  <tbody>
${{rows || '<tr><td colspan="9" style="text-align:center;padding:24px;color:#6b778c;">필터 조건에 맞는 JEditor 템플릿이 없습니다.</td></tr>'}}
  </tbody>
</table>`;
    }}

    function generateConfluenceMarkdown(records) {{
      const lines = [
        '| # | 프로젝트 | 템플릿명 | 설명 | 적용 필드 | 렌더러 | 적용 이슈 유형 | 템플릿 내용 | Jira 설정 |',
        '|:---:|:---|:---|:---|:---|:---|:---|:---|:---:|'
      ];
      records.forEach((r, idx) => {{
        const pkey = r.project || '';
        const pname = r.project_name || '';
        const projCell = (pname && pname !== pkey) ? `${{pkey}} (${{pname}})` : pkey;
        const desc = (r.description || '-').replace(/\\|/g, '\\\\|').replace(/\\n/g, ' ');
        const name = (r.name || '').replace(/\\|/g, '\\\\|');
        const field = (r.has_field ? (r.fields_str || 'Description') : `⚠️ ${{r.fields_str || '미지정'}}`).replace(/\\|/g, '\\\\|');
        const rendererVal = (r.renderer_str || r.renderer || '-').replace(/\\|/g, '\\\\|');
        const itypes = (r.has_issue_type ? (r.issue_types_str || 'all') : `⚠️ ${{r.issue_types_str || '미지정'}}`).replace(/\\|/g, '\\\\|');
        let mdLinks = [];
        if (r.url && r.url !== '#') {{
          mdLinks.push(`[DC 설정](${{r.url}})`);
        }}
        if (r.cloud_url) {{
          mdLinks.push(`[Cloud 설정](${{r.cloud_url}})`);
        }}
        const link = mdLinks.length > 0 ? mdLinks.join('<br/>') : '-';
        const content = (r.cleaned_content || '(내용 없음)').replace(/\\|/g, '\\\\|').replace(/\\r?\\n/g, '<br/>');
        lines.push(`| ${{idx + 1}} | ${{projCell}} | ${{name}} | ${{desc}} | ${{field}} | ${{rendererVal}} | ${{itypes}} | ${{content}} | ${{link}} |`);
      }});
      return lines.join('\\n');
    }}

    function applyFilters() {{
      const records = getVisibleTemplates();
      document.getElementById('visibleCount').textContent = records.length;
      document.getElementById('btnCopyCount').textContent = records.length;
      const btn = document.getElementById('btnCopyFiltered');
      if (btn) {{
        btn.disabled = (records.length === 0);
        btn.style.opacity = (records.length === 0) ? '0.5' : '1';
      }}
      document.getElementById('tableContainer').innerHTML = generateConfluenceHtml(records);

      const targetVal = document.getElementById('targetFilter')?.value || 'all';
      document.querySelectorAll('.chip-btn').forEach(c => {{
        c.classList.toggle('active', c.getAttribute('data-filter') === targetVal);
      }});
    }}

    function setTargetFilter(type, btn) {{
      const sel = document.getElementById('targetFilter');
      if (sel) sel.value = type;
      applyFilters();
    }}

    async function copyConfluenceTable() {{
      const records = getVisibleTemplates();
      if (!records.length) {{
        showToast('⚠️ 복사할 템플릿이 없습니다. (필터 조건에 맞는 행 없음)');
        return;
      }}
      const tableHtml = generateConfluenceHtml(records);
      const tableMd = generateConfluenceMarkdown(records);
      try {{
        if (navigator.clipboard && window.ClipboardItem) {{
          const blobHtml = new Blob([tableHtml], {{ type: 'text/html' }});
          const blobText = new Blob([tableMd], {{ type: 'text/plain' }});
          await navigator.clipboard.write([
            new ClipboardItem({{ 'text/html': blobHtml, 'text/plain': blobText }})
          ]);
          showToast(`✅ 필터 결과 ${{records.length}}개 템플릿의 전체 표가 복사되었습니다! Confluence 편집창에서 붙여넣기(Ctrl+V)하세요.`);
          return;
        }}
      }} catch (_) {{}}

      // Fallback
      const tempDiv = document.createElement('div');
      tempDiv.innerHTML = tableHtml;
      tempDiv.style.position = 'fixed';
      tempDiv.style.left = '-9999px';
      document.body.appendChild(tempDiv);
      const sel = window.getSelection();
      sel.removeAllRanges();
      const range = document.createRange();
      range.selectNodeContents(tempDiv);
      sel.addRange(range);
      try {{
        document.execCommand('copy');
        showToast(`✅ 필터 결과 ${{records.length}}개 템플릿의 전체 표가 복사되었습니다!`);
      }} catch (_) {{
        showToast('❌ 복사 실패');
      }}
      sel.removeAllRanges();
      document.body.removeChild(tempDiv);
    }}

    async function copyMarkdownTable() {{
      const records = getVisibleTemplates();
      if (!records.length) {{
        showToast('⚠️ 복사할 템플릿이 없습니다.');
        return;
      }}
      const tableMd = generateConfluenceMarkdown(records);
      try {{
        await navigator.clipboard.writeText(tableMd);
        showToast(`✅ 필터 결과 ${{records.length}}개 템플릿의 Markdown 표가 복사되었습니다.`);
      }} catch (_) {{
        showToast('❌ 복사 실패');
      }}
    }}
  </script>
</body>
</html>
"""
    output_path.write_text(page_html, encoding="utf-8")
    core.log_progress(f"✅ Confluence 전용 리포트 저장 완료: {output_path.resolve()} ({format_size(output_path.stat().st_size)}, {time.monotonic() - c_start:.2f}초)")


# ==============================================================================
# Interactive Dashboard Report Generation
# ==============================================================================

def load_adf_text_renderers() -> str:
    """보고서에 동일한 Markdown/Wiki 출력 함수를 내장한다. 생성 후에는 외부 파일 불필요."""
    path = _core().SCRIPT_DIR / 'html_to_adf_preview.html'
    source = path.read_text(encoding='utf-8')
    start = source.index('      function mergeOutputInlines(')
    end = source.index('      function adfToVisualHtml(', start)
    code = source[start:end]
    if '</script' in code.lower() or 'function adfToMarkdown(' not in code or 'function adfToJiraWiki(' not in code:
        raise ValueError('html_to_adf_preview.html의 텍스트 변환 함수 구성을 확인하세요.')
    return code


def write_template_report(
    records: list[dict],
    report_path: Path | None = None,
    filter_autofill: bool = False,
    confluence_path: Path | None = None,
) -> None:
    """Generate the rich interactive dashboard HTML report with direct Confluence copy tools."""
    core = _core()
    if report_path is None:
        report_path = core.DEFAULT_OUTPUT_REPORT
    core.attach_content_and_adf(records)

    if filter_autofill:
        filtered_records = [r for r in records if r.get("has_autofill", False)]
    else:
        filtered_records = records

    total_candidates = len(filtered_records)
    projects_set = {r["project"] for r in filtered_records}
    total_projects = len(projects_set)

    target_records = [r for r in filtered_records if r.get("is_migration_target", False)]
    excluded_records = [r for r in filtered_records if not r.get("is_migration_target", False)]
    target_count = len(target_records)
    excluded_count = len(excluded_records)
    cloud_mapped_records = [r for r in filtered_records if r.get("cloud_url")]
    cloud_mapped_count = len(cloud_mapped_records)

    def esc(value: str | None) -> str:
        return html.escape(str(value or ""), quote=True)

    unique_projects = sorted(list({r.get("project") for r in filtered_records if r.get("project")}))
    project_options = ['<option value="">모든 프로젝트 (전체)</option>']
    for p in unique_projects:
        project_options.append(f'<option value="{esc(p)}">{esc(p)}</option>')
    project_options_html = "\n            ".join(project_options)

    core.log_progress(f"📊 대시보드 리포트 생성 시작 (총 {total_candidates:,}개 템플릿 행 조립 중)...")
    r_start = time.monotonic()
    rows_html = []
    step = max(1, total_candidates // 10)
    for idx, rec in enumerate(filtered_records, 1):
        if total_candidates >= 50 and (idx % step == 0 or idx == total_candidates):
            log_progress(f"  └ 대시보드 행 조립 진행 중: {idx:,}/{total_candidates:,}행 ({idx/total_candidates*100:5.1f}%)")
        fields_str = rec.get("fields_str", "") or ", ".join(rec.get("fields", [])) or "미지정 (필드 없음)"
        it_str = rec.get("issue_types_str", "") or ", ".join(rec.get("issue_types", [])) or "미지정 (이슈 타입 없음)"
        cleaned_content = rec.get("cleaned_content") or core.clean_template_content_html(rec.get("code", ""))

        renderer_str = rec.get("renderer_str") or rec.get("renderer") or "-"
        if "jeditor" in renderer_str.lower():
            renderer_badge = f'<span class="badge badge-renderer-jeditor font-bold" title="JEditor Renderer 확인">{esc(renderer_str)}</span>'
        elif renderer_str in ("-", "미지정", "확인 불가", "확인 불가 (Layout 없음)", "미확인"):
            renderer_badge = f'<span class="badge badge-missing text-muted" title="{esc(renderer_str)}">{esc(renderer_str)}</span>'
        else:
            renderer_badge = f'<span class="badge badge-renderer-other font-bold" title="비-JEditor Renderer ({esc(renderer_str)})">⚠️ {esc(renderer_str)}</span>'

        has_field = rec.get("has_field", True)
        has_itype = rec.get("has_issue_type", True)
        is_target = rec.get("is_migration_target", False)

        if has_field:
            field_badge = f'<span class="badge badge-field font-bold">{esc(fields_str)}</span>'
        else:
            field_badge = f'<span class="badge badge-missing font-bold" title="적용 필드가 설정되어 있지 않습니다">⚠️ {esc(fields_str)}</span>'

        if has_itype:
            it_items = rec.get("issue_types") or [it_str]
            tags = [f'<span class="spec-tag">{esc(item)}</span>' for item in it_items if item]
            itype_badge = " ".join(tags) if tags else f'<span class="spec-tag">{esc(it_str)}</span>'
        else:
            itype_badge = f'<span class="badge badge-missing font-bold" title="적용 이슈 유형이 설정되어 있지 않습니다">⚠️ {esc(it_str)}</span>'

        target_badge = (
            '<span class="badge-target-pill">🎯 대상</span>'
            if is_target
            else f'<span class="badge-excluded-pill" title="{esc(rec.get("migration_status_label"))}">⚠️ 제외</span><div class="text-tiny text-muted">{esc(rec.get("migration_status_label"))}</div>'
        )

        pkey = esc(rec["project"])
        pname = esc(rec.get("project_name") or "")
        project_subtext = (
            f'<div class="text-tiny text-muted project-name">{pname}</div>'
            if pname and pname != pkey
            else ""
        )

        url = rec.get("url") or "#"
        cloud_url = rec.get("cloud_url") or ""
        cloud_fid = rec.get("cloud_field_id") or ""

        dc_btn = (
            f'<a href="{esc(url)}" target="_blank" rel="noopener noreferrer" class="btn-open-jira" title="Jira DC 템플릿 설정 화면 열기"><span>DC 설정 ↗</span></a>'
            if url and url != "#"
            else ""
        )
        cloud_btn = (
            f'<a href="{esc(cloud_url)}" target="_blank" rel="noopener noreferrer" class="btn-open-cloud" title="Jira Cloud 커스텀 필드 기본값 설정 열기 ({esc(cloud_fid)})"><span>Cloud 설정 ☁️ ↗</span></a>'
            if cloud_url
            else ""
        )
        if dc_btn and cloud_btn:
            settings_cell_html = f'<div class="settings-links-cell">{dc_btn}{cloud_btn}</div>'
        elif dc_btn:
            settings_cell_html = dc_btn
        elif cloud_btn:
            settings_cell_html = cloud_btn
        else:
            settings_cell_html = '<span class="text-muted">-</span>'

        dc_meta = f'<span class="meta-item">🌐 <strong>DC 설정:</strong> <a href="{esc(url)}" target="_blank" rel="noopener noreferrer" class="text-primary font-bold">열기 ↗</a></span>' if url and url != "#" else ""
        cloud_meta = f'<span class="meta-item">☁️ <strong>Cloud 설정:</strong> <a href="{esc(cloud_url)}" target="_blank" rel="noopener noreferrer" class="meta-link-cloud font-bold">열기 ({esc(cloud_fid)}) ↗</a></span>' if cloud_url else ""

        row = f"""
        <tr class="template-row" data-id="{esc(rec['template_id'])}" data-env="{esc(rec['environment'])}" data-project="{pkey}" data-target="{'1' if is_target else '0'}" data-has-field="{'1' if has_field else '0'}" data-has-itype="{'1' if has_itype else '0'}" data-has-autofill="{'1' if rec.get('has_autofill', False) else '0'}" data-has-cloud="{'1' if cloud_url else '0'}" data-renderer="{esc(renderer_str)}" data-status="{esc(rec.get('migration_status'))}">
            <td class="text-center font-mono text-muted">{idx}</td>
            <td>
                <strong class="font-bold text-primary">{pkey}</strong>
                {project_subtext}
                <div class="project-review-checks no-confluence" data-template-id="{esc(rec['template_id'])}">
                    <label class="project-review-check">
                        <input type="checkbox" class="review-status-checkbox" data-review-state="reviewing" onchange="saveProjectReviewState(this)">
                        <span>검토 중</span>
                    </label>
                    <label class="project-review-check">
                        <input type="checkbox" class="review-status-checkbox" data-review-state="done" onchange="saveProjectReviewState(this)">
                        <span>완료</span>
                    </label>
                </div>
            </td>
            <td>
                <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                    <strong class="template-name">{esc(rec['name'])}</strong>
                    {target_badge}
                </div>
            </td>
            <td>
                <div class="template-desc text-muted">{esc(rec.get('description') or '-')}</div>
            </td>
            <td>
                {field_badge}
            </td>
            <td>
                {renderer_badge}
            </td>
            <td>
                {itype_badge}
            </td>
            <td class="content-cell" style="vertical-align: top;">
                <div class="content-cell-container">
                    <div class="content-cell-header no-confluence">
                        <span class="text-tiny text-muted font-mono">{len(rec.get('code', ''))} chars</span>
                        <button type="button" class="btn-copy-tiny" onclick="copyContentText('{esc(rec['template_id'])}', this)" title="템플릿 본문 내용 복사">Copy 내용</button>
                    </div>
                    <div class="template-content-preview">
                        {cleaned_content}
                    </div>
                </div>
            </td>
            <td class="text-center">
                {settings_cell_html}
            </td>
            <td class="text-center no-confluence">
                <button type="button" class="btn-toggle-preview" onclick="togglePreview(this)" title="템플릿 원본 및 ADF 미리보기">
                    <span>Preview</span>
                    <svg class="chevron-icon" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="6 9 12 15 18 9"></polyline></svg>
                </button>
            </td>
            <td class="text-center no-confluence">
                <button type="button" class="btn-copy-row" onclick="copySingleRow('{esc(rec['template_id'])}')" title="이 템플릿 행을 Confluence용으로 복사">
                    📋
                </button>
            </td>
        </tr>
        <tr class="preview-row no-confluence" data-preview-for="{esc(rec['template_id'])}" data-open="false" style="display:none;">
            <td colspan="11">
                <div class="preview-expandable-container">
                    <div class="template-metadata-bar">
                        <span class="meta-item">🎯 <strong>Target Field:</strong> <span class="badge badge-field">{esc(fields_str)}</span></span>
                        <span class="meta-item">🎨 <strong>Renderer:</strong> {renderer_badge}</span>
                        <span class="meta-item">📋 <strong>Issue Types:</strong> {esc(it_str)}</span>
                        <span class="meta-item">⚡ <strong>Autofill:</strong> {esc(rec.get('autofill', 'None'))}</span>
                        <span class="meta-item">👁️ <strong>Visibility:</strong> {esc(rec.get('visibility', 'None'))}</span>
                        {dc_meta}
                        {cloud_meta}
                    </div>
                    <div class="code-preview-grid">
                        <section class="preview-panel">
                            <div class="panel-header">
                                <span>Original JEditor HTML ({len(rec.get('code', ''))} chars)</span>
                                <button type="button" class="btn-copy" onclick="copyPanelCode(this, '.raw-code')">Copy HTML</button>
                            </div>
                            <pre><code class="raw-code">{esc(rec.get('code', ''))}</code></pre>
                        </section>
                        <section class="preview-panel">
                            <div class="panel-header">
                                <span>ADF Markdown</span>
                                <select class="adf-text-format" aria-label="ADF 텍스트 출력 형식" onchange="updateAdfText(this)">
                                    <option value="markdown">Markdown</option>
                                    <option value="wiki">Jira 기본값 (Wiki)</option>
                                </select>
                                <button type="button" class="btn-copy" onclick="copyAdfText(this)">결과 복사</button>
                            </div>
                            <p class="text-tiny text-muted">Jira 기본값 입력 시 Wiki 형식 선택</p>
                            <pre><code class="adf-markdown"></code></pre>
                        </section>
                        <section class="preview-panel">
                            <div class="panel-header">
                                <span>Rendered Preview</span>
                                <button type="button" class="btn-copy btn-copy-primary" onclick="copyTemplateBodyForConfluence('{esc(rec['template_id'])}')">📋 본문 HTML 복사</button>
                            </div>
                            <iframe class="preview-iframe" sandbox="" referrerpolicy="no-referrer" loading="lazy"></iframe>
                        </section>
                    </div>
                </div>
            </td>
        </tr>
        """
        rows_html.append(row)

    adf_text_renderers = load_adf_text_renderers()
    json_records_str = json.dumps(filtered_records, ensure_ascii=False).replace('<', r'\u003c')

    html_page = f"""<!doctype html>
<html lang="ko">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>JEditor Template SQL Extraction Report</title>
    <style>
        :root {{
            --primary: #0052cc;
            --primary-light: #deebff;
            --primary-dark: #0747a6;
            --success: #36b37e;
            --success-bg: #e3fcef;
            --danger: #ff5630;
            --danger-bg: #ffebe6;
            --warning: #ffab00;
            --warning-bg: #fff0b3;
            --neutral: #6b778c;
            --neutral-bg: #ebecf0;
            --bg-page: #f4f5f7;
            --bg-surface: #ffffff;
            --border-color: #dfe1e6;
            --text-dark: #172b4d;
            --text-muted: #6b778c;
            --shadow-sm: 0 1px 2px rgba(9, 30, 66, 0.08);
            --shadow-md: 0 4px 12px rgba(9, 30, 66, 0.12);
            --shadow-lg: 0 12px 24px -6px rgba(9, 30, 66, 0.25);
            --radius-sm: 4px;
            --radius-md: 8px;
            --radius-lg: 12px;
        }}

        * {{ box-sizing: border-box; margin: 0; padding: 0; }}
        body {{
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
            background-color: var(--bg-page);
            color: var(--text-dark);
            font-size: 13px;
            line-height: 1.5;
            padding: 24px 32px;
        }}

        .dashboard-header {{
            display: flex;
            justify-content: space-between;
            align-items: center;
            background: var(--bg-surface);
            padding: 20px 24px;
            border-radius: var(--radius-lg);
            border: 1px solid var(--border-color);
            box-shadow: var(--shadow-sm);
            margin-bottom: 20px;
        }}
        .header-title-area h1 {{
            font-size: 20px;
            font-weight: 700;
            color: var(--text-dark);
            display: flex;
            align-items: center;
            gap: 10px;
        }}
        .header-title-area p {{
            font-size: 13px;
            color: var(--text-muted);
            margin-top: 4px;
        }}
        .header-actions {{
            display: flex;
            gap: 8px;
            align-items: center;
            flex-wrap: wrap;
        }}
        .btn-action {{
            display: inline-flex;
            align-items: center;
            gap: 6px;
            padding: 7px 12px;
            font-size: 12px;
            font-weight: 600;
            border-radius: var(--radius-sm);
            border: 1px solid var(--border-color);
            background: var(--bg-surface);
            color: var(--text-dark);
            cursor: pointer;
            transition: all 0.15s ease;
            white-space: nowrap;
        }}
        .btn-action:hover {{
            background: var(--neutral-bg);
            border-color: #c1c7d0;
        }}
        .btn-confluence {{
            background: var(--primary);
            color: #ffffff;
            border-color: var(--primary);
            box-shadow: 0 1px 2px rgba(0, 82, 204, 0.2);
        }}
        .btn-confluence:hover {{
            background: var(--primary-dark);
            border-color: var(--primary-dark);
            color: #ffffff;
        }}
        .btn-confluence-secondary {{
            background: var(--primary-light);
            color: var(--primary-dark);
            border-color: #b3d4ff;
        }}
        .btn-confluence-secondary:hover {{
            background: #cce0ff;
        }}

        .confluence-tip-banner {{
            background: #e6fcff;
            border: 1px solid #b3f5ff;
            border-left: 4px solid #00a3bf;
            padding: 10px 16px;
            border-radius: var(--radius-sm);
            margin-bottom: 18px;
            display: flex;
            align-items: center;
            justify-content: space-between;
            font-size: 12.5px;
            color: #0052cc;
        }}
        .confluence-tip-banner strong {{ color: #0049b0; }}
        .confluence-tip-banner .tip-links {{
            display: flex;
            gap: 10px;
        }}
        .confluence-tip-banner a {{
            color: var(--primary);
            font-weight: 600;
            text-decoration: underline;
            cursor: pointer;
        }}

        .kpi-grid {{
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
            gap: 16px;
            margin-bottom: 20px;
        }}
        .kpi-card {{
            background: var(--bg-surface);
            border: 1px solid var(--border-color);
            border-radius: var(--radius-md);
            padding: 16px 20px;
            box-shadow: var(--shadow-sm);
            display: flex;
            flex-direction: column;
            justify-content: space-between;
        }}
        .kpi-card.kpi-total {{ border-left: 4px solid var(--primary); }}
        .kpi-card.kpi-success {{ border-left: 4px solid var(--success); }}
        .kpi-card.kpi-warning {{ border-left: 4px solid var(--warning); }}

        .kpi-label {{
            font-size: 12px;
            font-weight: 600;
            color: var(--text-muted);
            text-transform: uppercase;
            letter-spacing: 0.5px;
        }}
        .kpi-value {{
            font-size: 28px;
            font-weight: 700;
            color: var(--text-dark);
            margin: 6px 0 2px 0;
        }}
        .kpi-subtext {{
            font-size: 11px;
            color: var(--text-muted);
        }}

        .filter-bar {{
            background: var(--bg-surface);
            border: 1px solid var(--border-color);
            border-radius: var(--radius-md);
            padding: 12px 18px;
            box-shadow: var(--shadow-sm);
            margin-bottom: 20px;
            display: flex;
            flex-wrap: wrap;
            gap: 12px;
            align-items: center;
        }}
        .search-box {{
            flex: 1 1 240px;
            position: relative;
        }}
        .search-box input {{
            width: 100%;
            padding: 8px 12px 8px 34px;
            font-size: 13px;
            border: 1px solid var(--border-color);
            border-radius: var(--radius-sm);
            background: var(--bg-surface);
            outline: none;
            transition: border-color 0.2s;
        }}
        .search-box input:focus {{
            border-color: var(--primary);
            box-shadow: 0 0 0 2px var(--primary-light);
        }}
        .search-icon {{
            position: absolute;
            left: 10px;
            top: 50%;
            transform: translateY(-50%);
            color: var(--text-muted);
        }}
        .filter-select {{
            padding: 7px 12px;
            font-size: 13px;
            border: 1px solid var(--border-color);
            border-radius: var(--radius-sm);
            background: var(--bg-surface);
            color: var(--text-dark);
            outline: none;
            cursor: pointer;
            transition: border-color 0.2s;
        }}
        .filter-select:focus {{
            border-color: var(--primary);
            box-shadow: 0 0 0 2px var(--primary-light);
        }}
        .result-count {{
            font-size: 12.5px;
            color: var(--text-muted);
            font-weight: 500;
            padding: 0 4px;
        }}
        .filter-actions {{
            display: flex;
            align-items: center;
            gap: 8px;
            margin-left: auto;
        }}

        .table-card {{
            background: var(--bg-surface);
            border: 1px solid var(--border-color);
            border-radius: var(--radius-lg);
            box-shadow: var(--shadow-sm);
            overflow-x: auto;
        }}
        table {{
            width: 100%;
            border-collapse: collapse;
            text-align: left;
        }}
        thead th {{
            background: #fafbfc;
            border-bottom: 2px solid var(--border-color);
            padding: 12px 10px;
            font-size: 12px;
            font-weight: 700;
            color: var(--text-dark);
            text-transform: uppercase;
            letter-spacing: 0.4px;
            position: sticky;
            top: 0;
            z-index: 10;
        }}
        tbody td {{
            padding: 11px 10px;
            border-bottom: 1px solid var(--border-color);
            vertical-align: middle;
        }}
        tbody tr.template-row:hover {{
            background-color: #f7f9fc;
        }}

        .badge {{
            display: inline-flex;
            align-items: center;
            gap: 5px;
            padding: 3px 8px;
            border-radius: 12px;
            font-size: 11px;
            font-weight: 600;
            white-space: nowrap;
        }}
        .template-name {{
            font-size: 13px;
            color: var(--text-dark);
            display: block;
        }}
        .template-desc {{
            font-size: 11.5px;
            color: var(--text-muted);
            max-width: 200px;
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
        }}

        .spec-tag {{
            display: inline-block;
            background: #ebecf0;
            color: #42526e;
            padding: 2px 6px;
            border-radius: 3px;
            font-size: 11px;
            font-family: SFMono-Medium, Menlo, Consolas, monospace;
        }}
        .badge-field {{
            background: #deebff;
            color: #0747a6;
            font-weight: 700;
            padding: 2px 8px;
            border-radius: 4px;
            border: 1px solid #b3d4ff;
        }}
        .badge-renderer-jeditor {{
            background: #e3fcef;
            color: #006644;
            font-weight: 700;
            padding: 2px 8px;
            border-radius: 4px;
            border: 1px solid #abf5d1;
        }}
        .badge-renderer-other {{
            background: #fff0b3;
            color: #172b4d;
            font-weight: 700;
            padding: 2px 8px;
            border-radius: 4px;
            border: 1px solid #ffe380;
        }}
        .badge-missing {{
            background: #ffebe6;
            color: #de350b;
            padding: 2px 6px;
            border-radius: 3px;
            font-size: 11px;
            border: 1px dashed #ff8f73;
        }}
        .badge-target-pill {{
            display: inline-flex;
            align-items: center;
            padding: 1px 6px;
            font-size: 10px;
            font-weight: 700;
            border-radius: 10px;
            background: #e3fcef;
            color: #006644;
            border: 1px solid #abf5d1;
        }}
        .badge-excluded-pill {{
            display: inline-flex;
            align-items: center;
            padding: 1px 6px;
            font-size: 10px;
            font-weight: 700;
            border-radius: 10px;
            background: #ffebe6;
            color: #bf2600;
            border: 1px solid #ffbdad;
        }}
        .filter-chips-row {{
            display: flex;
            gap: 8px;
            margin-bottom: 16px;
            align-items: center;
        }}
        .chip-btn {{
            padding: 5px 12px;
            font-size: 12px;
            font-weight: 600;
            border-radius: 14px;
            border: 1px solid var(--border-color);
            background: var(--bg-surface);
            color: var(--text-dark);
            cursor: pointer;
            transition: all 0.15s;
        }}
        .chip-btn:hover {{ background: var(--neutral-bg); }}
        .chip-btn.active {{
            background: var(--primary);
            color: #ffffff;
            border-color: var(--primary);
        }}
        .chip-btn.chip-target.active {{
            background: #00875a;
            color: #ffffff;
            border-color: #00875a;
        }}
        .chip-btn.chip-excluded.active {{
            background: #de350b;
            color: #ffffff;
            border-color: #de350b;
        }}

        /* Content Cell Styles */
        .content-cell-container {{
            display: flex;
            flex-direction: column;
            gap: 4px;
            min-width: 260px;
            max-width: 440px;
        }}
        .content-cell-header {{
            display: flex;
            justify-content: space-between;
            align-items: center;
        }}
        .btn-copy-tiny {{
            padding: 2px 6px;
            font-size: 10.5px;
            font-weight: 600;
            background: #ffffff;
            border: 1px solid var(--border-color);
            border-radius: 3px;
            cursor: pointer;
            transition: background 0.15s;
        }}
        .btn-copy-tiny:hover {{ background: #ebecf0; }}
        .template-content-preview {{
            max-height: 160px;
            overflow-y: auto;
            font-size: 12px;
            line-height: 1.45;
            background: #fafbfc;
            border: 1px solid var(--border-color);
            border-radius: var(--radius-sm);
            padding: 8px 10px;
            color: var(--text-dark);
        }}
        .template-content-preview p {{
            margin: 0 0 6px 0;
        }}
        .template-content-preview p:last-child {{
            margin-bottom: 0;
        }}
        .template-content-preview ul, .template-content-preview ol {{
            padding-left: 18px;
            margin: 4px 0 6px 0;
        }}
        .template-content-preview table {{
            border-collapse: collapse;
            width: 100%;
            margin: 4px 0;
            font-size: 11px;
        }}
        .template-content-preview td, .template-content-preview th {{
            border: 1px solid #c1c7d0;
            padding: 3px 6px;
        }}

        .template-metadata-bar {{
            display: flex;
            flex-wrap: wrap;
            gap: 16px;
            align-items: center;
            padding: 8px 12px;
            margin-bottom: 12px;
            background: #ffffff;
            border: 1px solid var(--border-color);
            border-radius: var(--radius-sm);
            font-size: 12px;
            color: var(--text-dark);
        }}

        .btn-toggle-preview {{
            display: inline-flex;
            align-items: center;
            gap: 5px;
            padding: 4px 8px;
            font-size: 11px;
            font-weight: 600;
            border-radius: var(--radius-sm);
            border: 1px solid var(--border-color);
            background: var(--bg-surface);
            color: var(--text-dark);
            cursor: pointer;
            transition: all 0.15s ease;
        }}
        .btn-toggle-preview:hover {{
            background: var(--neutral-bg);
        }}
        .btn-toggle-preview .chevron-icon {{
            transition: transform 0.2s ease;
        }}
        .btn-toggle-preview.active .chevron-icon {{
            transform: rotate(180deg);
        }}

        .btn-copy-row {{
            background: #ffffff;
            border: 1px solid var(--border-color);
            border-radius: var(--radius-sm);
            padding: 4px 8px;
            cursor: pointer;
            font-size: 12px;
            transition: background 0.15s;
        }}
        .btn-copy-row:hover {{
            background: var(--neutral-bg);
        }}

        .btn-open-jira {{
            display: inline-flex;
            align-items: center;
            color: var(--primary);
            text-decoration: none;
            font-weight: 600;
            font-size: 11px;
            padding: 2px 6px;
            border-radius: var(--radius-sm);
            white-space: nowrap;
        }}
        .btn-open-jira:hover {{
            background: var(--primary-light);
            text-decoration: underline;
        }}
        .btn-open-cloud {{
            display: inline-flex;
            align-items: center;
            color: #00875a;
            background: #e3fcef;
            border: 1px solid #abf5d1;
            text-decoration: none;
            font-weight: 600;
            font-size: 11px;
            padding: 2px 6px;
            border-radius: var(--radius-sm);
            white-space: nowrap;
        }}
        .btn-open-cloud:hover {{
            background: #abf5d1;
            color: #006644;
            text-decoration: underline;
        }}
        .settings-links-cell {{
            display: flex;
            flex-direction: column;
            align-items: center;
            gap: 3px;
        }}
        .meta-link-cloud {{
            color: #00875a !important;
            font-weight: 600;
        }}
        .chip-btn.chip-cloud.active {{
            background: #00875a;
            color: #ffffff;
            border-color: #00875a;
        }}

        .preview-row > td {{
            padding: 0 14px 14px;
            background: #f7f9fa;
        }}
        .preview-expandable-container {{
            width: 100%;
            padding: 14px;
            background: #f7f9fa;
            border: 1px solid var(--border-color);
            border-radius: var(--radius-md);
        }}
        .code-preview-grid {{
            display: grid;
            grid-template-columns: repeat(3, minmax(0, 1fr));
            gap: 14px;
        }}
        .preview-panel {{
            display: flex;
            flex-direction: column;
            background: #ffffff;
            border: 1px solid var(--border-color);
            border-radius: var(--radius-sm);
            overflow: hidden;
        }}
        .panel-header {{
            display: flex;
            justify-content: space-between;
            align-items: center;
            padding: 8px 12px;
            background: #f4f5f7;
            border-bottom: 1px solid var(--border-color);
            font-size: 11px;
            font-weight: 700;
            color: var(--text-dark);
        }}
        .btn-copy {{
            padding: 2px 8px;
            font-size: 11px;
            font-weight: 600;
            background: #ffffff;
            border: 1px solid var(--border-color);
            border-radius: 3px;
            cursor: pointer;
            transition: background 0.15s;
        }}
        .btn-copy:hover {{ background: #ebecf0; }}
        .btn-copy-primary {{
            background: var(--primary);
            color: #ffffff;
            border-color: var(--primary);
        }}
        .btn-copy-primary:hover {{
            background: var(--primary-dark);
            color: #ffffff;
        }}

        .preview-panel pre {{
            height: 320px;
            overflow: auto;
            padding: 10px;
            font-family: SFMono-Medium, Menlo, Consolas, monospace;
            font-size: 11.5px;
            line-height: 1.45;
            background: #fafbfc;
        }}
        .preview-iframe {{
            width: 100%;
            height: 320px;
            border: none;
            background: #ffffff;
        }}

        /* Toast Notifications */
        .toast-notification {{
            position: fixed;
            bottom: 24px;
            right: 24px;
            background: #172b4d;
            color: #ffffff;
            padding: 12px 20px;
            border-radius: 6px;
            font-size: 13px;
            font-weight: 600;
            box-shadow: var(--shadow-lg);
            z-index: 10000;
            opacity: 0;
            transform: translateY(12px);
            transition: all 0.25s cubic-bezier(0.16, 1, 0.3, 1);
            pointer-events: none;
            max-width: 420px;
            line-height: 1.4;
        }}
        .toast-notification.show {{
            opacity: 1;
            transform: translateY(0);
        }}

        /* Modal Styles */
        .modal-overlay {{
            position: fixed;
            top: 0;
            left: 0;
            width: 100%;
            height: 100%;
            background: rgba(9, 30, 66, 0.54);
            display: flex;
            align-items: center;
            justify-content: center;
            z-index: 9999;
        }}
        .modal-card {{
            background: #ffffff;
            border-radius: var(--radius-lg);
            width: 90%;
            max-width: 840px;
            max-height: 85vh;
            display: flex;
            flex-direction: column;
            box-shadow: var(--shadow-lg);
            overflow: hidden;
        }}
        .modal-header {{
            display: flex;
            justify-content: space-between;
            align-items: center;
            padding: 16px 20px;
            border-bottom: 1px solid var(--border-color);
        }}
        .modal-header h3 {{
            font-size: 16px;
            color: var(--text-dark);
            margin: 0;
        }}
        .modal-close {{
            background: none;
            border: none;
            font-size: 18px;
            cursor: pointer;
            color: var(--text-muted);
        }}
        .modal-body {{
            padding: 20px;
            overflow-y: auto;
            flex: 1;
        }}
        .modal-tabs {{
            display: flex;
            gap: 8px;
            margin-bottom: 16px;
            border-bottom: 1px solid var(--border-color);
            padding-bottom: 8px;
        }}
        .modal-tab-btn {{
            padding: 6px 12px;
            font-size: 12px;
            font-weight: 600;
            border: 1px solid transparent;
            background: none;
            border-radius: var(--radius-sm);
            cursor: pointer;
            color: var(--text-muted);
        }}
        .modal-tab-btn.active {{
            background: var(--primary-light);
            color: var(--primary-dark);
            border-color: #b3d4ff;
        }}
        .modal-preview-box {{
            width: 100%;
            height: 280px;
            font-family: SFMono-Medium, Menlo, Consolas, monospace;
            font-size: 12px;
            padding: 12px;
            border: 1px solid var(--border-color);
            border-radius: var(--radius-sm);
            background: #fafbfc;
            overflow: auto;
            white-space: pre-wrap;
            word-break: break-all;
        }}
        .modal-footer {{
            display: flex;
            justify-content: flex-end;
            gap: 10px;
            padding: 14px 20px;
            border-top: 1px solid var(--border-color);
            background: #fafbfc;
        }}

        .text-center {{ text-align: center; }}
        .font-mono {{ font-family: SFMono-Medium, Menlo, Consolas, monospace; }}
        .font-bold {{ font-weight: 700; }}
        .text-primary {{ color: var(--primary); }}
        .text-muted {{ color: var(--text-muted); }}
        .text-small {{ font-size: 11.5px; }}
        .text-tiny {{ font-size: 11px; }}
        .project-review-checks {{
            display: flex;
            flex-direction: column;
            gap: 3px;
            margin-top: 6px;
        }}
        .project-review-check {{
            display: inline-flex;
            align-items: center;
            gap: 5px;
            font-size: 11.5px;
            color: var(--text-dark);
            cursor: pointer;
            user-select: none;
        }}
        .project-review-check input[type="checkbox"] {{
            margin: 0;
            cursor: pointer;
            accent-color: var(--primary);
        }}

        /* When copying or printing, hide interactive buttons */
        .no-confluence {{
            user-select: none;
        }}
        @media print {{
            .no-confluence, .header-actions, .filter-bar, .confluence-tip-banner {{
                display: none !important;
            }}
        }}

        @media (max-width: 1024px) {{
            .code-preview-grid {{ grid-template-columns: 1fr; }}
        }}
    </style>
</head>
<body>

    <header class="dashboard-header">
        <div class="header-title-area">
            <h1>
                <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path><polyline points="14 2 14 8 20 8"></polyline><line x1="16" y1="13" x2="8" y2="13"></line><line x1="16" y1="17" x2="8" y2="17"></line><polyline points="10 9 9 9 8 9"></polyline></svg>
                JEditor Template SQL Extraction Report
            </h1>
            <p>Jira Active Objects (AO_BF4748_PROJECT_TEMPLATE) 기반 추출 리포트 &middot; 생성 시각: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}</p>
        </div>
        <div class="header-actions">
            <button type="button" class="btn-action btn-confluence" onclick="copyConfluenceTable('html')" title="현재 표시된 표(템플릿 내용 서식 포함)를 Confluence에 바로 붙여넣을 수 있는 네이티브 표로 복사합니다">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>
                <span>📋 Confluence 표 복사</span>
            </button>
            <button type="button" class="btn-action btn-confluence-secondary" onclick="copyConfluenceTable('markdown')" title="마크다운(GFM) 표 형식으로 복사">
                <span>📝 Markdown 복사</span>
            </button>
            <button type="button" class="btn-action" onclick="openConfluenceModal()" title="포맷 선택 및 커스텀 컬럼 설정">
                <span>⚙️ 복사 옵션</span>
            </button>
            <button type="button" class="btn-action" id="toggleAllPreviews" onclick="toggleAllPreviews()">모든 Preview 펼치기</button>
            <button type="button" class="btn-action" onclick="exportJSON()">Export JSON</button>
            <button type="button" class="btn-action" onclick="window.print()">Print</button>
        </div>
    </header>

    <div class="confluence-tip-banner">
        <span>💡 <strong>Confluence 복사 안내:</strong> 상단의 <strong>[📋 Confluence 표 복사]</strong> 버튼을 클릭한 뒤, Confluence 편집창에서 <strong>Ctrl+V (Cmd+V)</strong>로 붙여넣으면 <strong>템플릿 내용 서식(굵은 글씨, 목록, 문단)</strong>이 적용된 완벽한 네이티브 표가 생성됩니다.</span>
        <div class="tip-links">
            <a onclick="openConfluenceModal()">세부 옵션 선택 ↗</a>
        </div>
    </div>

    <section class="kpi-grid">
        <div class="kpi-card kpi-total" onclick="setMigrationFilter('all')" style="cursor:pointer;" title="클릭 시 전체 템플릿 표시">
            <div class="kpi-label">Total Templates</div>
            <div class="kpi-value">{total_candidates}</div>
            <div class="kpi-subtext">추출된 전체 JEditor 템플릿 (클릭 시 전체)</div>
        </div>
        <div class="kpi-card kpi-success" onclick="setMigrationFilter('target')" style="cursor:pointer;" title="클릭 시 마이그레이션 대상만 필터링">
            <div class="kpi-label">🎯 Migration Targets</div>
            <div class="kpi-value">{target_count}</div>
            <div class="kpi-subtext">필드 및 이슈 타입 설정 완료 (클릭 필터)</div>
        </div>
        <div class="kpi-card kpi-warning" onclick="setMigrationFilter('excluded')" style="cursor:pointer;" title="클릭 시 제외/미설정 대상만 필터링">
            <div class="kpi-label">⚠️ Excluded / Incomplete</div>
            <div class="kpi-value">{excluded_count}</div>
            <div class="kpi-subtext">필드 또는 이슈 타입 미지정 (클릭 필터)</div>
        </div>
        <div class="kpi-card" style="border-left-color: #6554c0;">
            <div class="kpi-label">Target Projects</div>
            <div class="kpi-value">{total_projects}</div>
            <div class="kpi-subtext">템플릿 보유 프로젝트 수</div>
        </div>
    </section>

    <div class="filter-chips-row">
        <span style="font-size:12px;font-weight:700;color:var(--text-muted);">빠른 필터:</span>
        <button type="button" class="chip-btn active" data-filter="all" onclick="setMigrationFilter('all')">
            📋 전체 ({total_candidates})
        </button>
        <button type="button" class="chip-btn chip-target" data-filter="target" onclick="setMigrationFilter('target')">
            🎯 마이그레이션 대상만 ({target_count})
        </button>
        <button type="button" class="chip-btn chip-excluded" data-filter="excluded" onclick="setMigrationFilter('excluded')">
            ⚠️ 미설정/제외 대상만 ({excluded_count})
        </button>
        <button type="button" class="chip-btn chip-cloud" data-filter="cloud_mapped" onclick="setMigrationFilter('cloud_mapped')">
            ☁️ Cloud 링크 있음 ({cloud_mapped_count})
        </button>
    </div>

    <section class="filter-bar">
        <div class="search-box">
            <svg class="search-icon" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="8"></circle><line x1="21" y1="21" x2="16.65" y2="16.65"></line></svg>
            <input type="text" id="searchInput" placeholder="프로젝트, 템플릿명, 필드명, 본문 키워드 검색..." oninput="applyFilters()" />
        </div>
        <select id="targetFilter" class="filter-select font-bold" onchange="applyFilters()" title="마이그레이션 대상 여부 필터">
            <option value="all">📋 전체 템플릿 ({total_candidates}건)</option>
            <option value="target">🎯 마이그레이션 대상만 ({target_count}건)</option>
            <option value="excluded">⚠️ 미설정/제외 대상만 ({excluded_count}건)</option>
            <option value="cloud_mapped">☁️ Cloud 설정 링크 있음 (매핑 완료, {cloud_mapped_count}건)</option>
            <option value="cloud_unmapped">⚪ Cloud 설정 링크 없음 (미매핑/시스템필드)</option>
            <option value="jeditor_renderer">🎨 JEditor Renderer 적용 건만</option>
            <option value="non_jeditor_renderer">⚠️ 비-JEditor Renderer 건만</option>
            <option value="missing_autofill">🚫 Autofill 미설정 건만</option>
            <option value="missing_field">🚫 필드 미지정 건만</option>
            <option value="missing_itype">🚫 이슈 타입 미지정 건만</option>
        </select>
        <select id="projectFilter" class="filter-select" onchange="applyFilters()" title="프로젝트별 필터">
            {project_options_html}
        </select>
        <div class="result-count">
            표시: <strong id="visibleCount" class="text-primary">{len(filtered_records)}</strong> / {len(filtered_records)} 건
        </div>
        <div class="filter-actions">
            <button type="button" class="btn-action btn-confluence" id="btnCopyFilteredTable" onclick="copyConfluenceTable('html')" title="검색/필터된 결과 전체를 Confluence에 붙여넣을 수 있는 표로 복사합니다">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>
                <span>📋 필터 결과 표 전체 복사 (<span id="btnCopyFilteredCount">{len(filtered_records)}</span>건)</span>
            </button>
            <button type="button" class="btn-action btn-confluence-secondary" onclick="copyConfluenceTable('markdown')" title="마크다운(GFM) 표 형식으로 복사">
                <span>📝 Markdown 전체 복사</span>
            </button>
        </div>
    </section>

    <main class="table-card">
        <table id="templatesTable">
            <thead>
                <tr>
                    <th style="width: 44px;" class="text-center">#</th>
                    <th style="width: 140px;">프로젝트</th>
                    <th style="width: 180px;">템플릿명</th>
                    <th style="width: 150px;">설명</th>
                    <th style="width: 130px;">적용 필드</th>
                    <th style="width: 120px;">렌더러</th>
                    <th style="width: 110px;">적용 이슈 유형</th>
                    <th style="min-width: 260px;">템플릿 내용</th>
                    <th style="width: 85px;" class="text-center">Jira 설정</th>
                    <th style="width: 90px;" class="text-center no-confluence">미리보기</th>
                    <th style="width: 50px;" class="text-center no-confluence" title="Confluence용 행 복사">복사</th>
                </tr>
            </thead>
            <tbody>
                {''.join(rows_html) if rows_html else '<tr><td colspan="11" class="text-center text-muted" style="padding: 40px;">추출된 JEditor 템플릿이 없습니다.</td></tr>'}
            </tbody>
        </table>
    </main>

    <!-- Confluence Copy Options Modal -->
    <div id="confluenceModal" class="modal-overlay" style="display:none;" onclick="handleModalBackdropClick(event)">
        <div class="modal-card" onclick="event.stopPropagation()">
            <div class="modal-header">
                <h3>📋 Confluence 복사 마법사 (템플릿 내용 포함)</h3>
                <button type="button" class="modal-close" onclick="closeConfluenceModal()">&times;</button>
            </div>
            <div class="modal-body">
                <div class="modal-tabs">
                    <button type="button" class="modal-tab-btn active" onclick="switchModalTab('html', this)">HTML (Confluence 에디터)</button>
                    <button type="button" class="modal-tab-btn" onclick="switchModalTab('markdown', this)">Markdown (마크다운 표)</button>
                    <button type="button" class="modal-tab-btn" onclick="switchModalTab('storage', this)">Storage Format (XHTML)</button>
                    <button type="button" class="modal-tab-btn" onclick="switchModalTab('tsv', this)">TSV (엑셀/스프레드시트)</button>
                </div>
                <div style="font-size:12px;color:var(--text-muted);margin-bottom:10px;">
                    현재 검색/필터가 적용된 <strong id="modalRowCount">0</strong>개의 템플릿을 선택한 서식으로 복사합니다.
                </div>
                <textarea id="modalPreviewBox" class="modal-preview-box" readonly></textarea>
            </div>
            <div class="modal-footer">
                <button type="button" class="btn-action" onclick="downloadModalContent()">💾 파일 다운로드</button>
                <button type="button" class="btn-action btn-confluence" onclick="copyModalContent()">📋 클립보드에 복사</button>
                <button type="button" class="btn-action" onclick="closeConfluenceModal()">닫기</button>
            </div>
        </div>
    </div>

    <!-- Toast Notification -->
    <div id="toastNotification" class="toast-notification"></div>

    <script>
    {adf_text_renderers}
    const TEMPLATES_DATA = {json_records_str};
    let currentModalFormat = 'html';

    function showToast(msg) {{
        const toast = document.getElementById('toastNotification');
        toast.textContent = msg;
        toast.classList.add('show');
        setTimeout(() => toast.classList.remove('show'), 2800);
    }}

    function getVisibleTemplates() {{
        const visibleRows = [...document.querySelectorAll('#templatesTable tbody tr.template-row')]
            .filter(r => r.style.display !== 'none');
        return visibleRows.map(r => {{
            const id = r.getAttribute('data-id');
            return TEMPLATES_DATA.find(t => String(t.template_id) === String(id));
        }}).filter(Boolean);
    }}

    function generateConfluenceHtml(records) {{
        let rows = records.map((r, idx) => {{
            const pkey = r.project || '';
            const pname = r.project_name || '';
            const pnameSub = (pname && pname !== pkey) ? `<br/><span style="color:#6b778c;font-size:11px;">${{escapeHtml(pname)}}</span>` : '';
            const desc = r.description ? escapeHtml(r.description) : '-';
            let linkParts = [];
            if (r.url && r.url !== '#') {{
                linkParts.push(`<a href="${{escapeHtml(r.url)}}" target="_blank" rel="noopener noreferrer" style="color:#0052cc;text-decoration:none;font-weight:bold;display:block;margin-bottom:3px;">DC 설정 ↗</a>`);
            }}
            if (r.cloud_url) {{
                const cloudTitle = `Cloud 기본값 설정 (${{r.cloud_field_id || ''}})`;
                linkParts.push(`<a href="${{escapeHtml(r.cloud_url)}}" target="_blank" rel="noopener noreferrer" style="color:#00875a;text-decoration:none;font-weight:bold;display:block;" title="${{escapeHtml(cloudTitle)}}">Cloud 설정 ↗</a>`);
            }}
            const linkHtml = linkParts.length > 0 ? linkParts.join('') : '-';
            const contentHtml = r.cleaned_content || '(내용 없음)';

            const fieldHtml = r.has_field
                ? `<span style="background-color:#deebff;color:#0747a6;padding:2px 6px;border-radius:3px;font-weight:bold;font-size:11px;">${{escapeHtml(r.fields_str || 'Description')}}</span>`
                : `<span style="background-color:#ffebe6;color:#de350b;padding:2px 6px;border-radius:3px;font-weight:bold;font-size:11px;">${{escapeHtml(r.fields_str || '미지정 (필드 없음)')}}</span>`;

            const rendererStr = r.renderer_str || r.renderer || '-';
            const rendererHtml = rendererStr.toLowerCase().includes('jeditor')
                ? `<span style="background-color:#e3fcef;color:#006644;padding:2px 6px;border-radius:3px;font-weight:bold;font-size:11px;">${{escapeHtml(rendererStr)}}</span>`
                : (rendererStr === '-' || rendererStr.includes('미지정') || rendererStr.includes('확인 불가') || rendererStr.includes('미확인')
                    ? `<span style="color:#6b778c;font-size:11px;">${{escapeHtml(rendererStr)}}</span>`
                    : `<span style="background-color:#fff0b3;color:#172b4d;padding:2px 6px;border-radius:3px;font-weight:bold;font-size:11px;">⚠️ ${{escapeHtml(rendererStr)}}</span>`);

            const itypesHtml = r.has_issue_type
                ? `<span style="font-family:monospace;font-size:12px;color:#172b4d;">${{escapeHtml(r.issue_types_str || 'all')}}</span>`
                : `<span style="background-color:#ffebe6;color:#de350b;padding:2px 6px;border-radius:3px;font-weight:bold;font-size:11px;">${{escapeHtml(r.issue_types_str || '미지정 (이슈 타입 없음)')}}</span>`;

            return `    <tr style="border-bottom:1px solid #dfe1e6;">
      <td style="border:1px solid #dfe1e6;padding:8px 10px;text-align:center;font-family:monospace;color:#6b778c;">${{idx + 1}}</td>
      <td style="border:1px solid #dfe1e6;padding:8px 10px;"><strong>${{escapeHtml(pkey)}}</strong>${{pnameSub}}</td>
      <td style="border:1px solid #dfe1e6;padding:8px 10px;font-weight:bold;color:#172b4d;">${{escapeHtml(r.name)}}</td>
      <td style="border:1px solid #dfe1e6;padding:8px 10px;color:#172b4d;">${{desc}}</td>
      <td style="border:1px solid #dfe1e6;padding:8px 10px;">${{fieldHtml}}</td>
      <td style="border:1px solid #dfe1e6;padding:8px 10px;">${{rendererHtml}}</td>
      <td style="border:1px solid #dfe1e6;padding:8px 10px;">${{itypesHtml}}</td>
      <td style="border:1px solid #dfe1e6;padding:8px 10px;vertical-align:top;color:#172b4d;">
        <div style="line-height:1.45;font-size:12.5px;">
          ${{contentHtml}}
        </div>
      </td>
      <td style="border:1px solid #dfe1e6;padding:8px 10px;text-align:center;">${{linkHtml}}</td>
    </tr>`;
        }}).join('\\n');

        return `<table class="confluenceTable" border="1" style="border-collapse:collapse;width:100%;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;font-size:13px;color:#172b4d;border:1px solid #dfe1e6;">
  <thead>
    <tr style="background-color:#f4f5f7;border-bottom:2px solid #dfe1e6;text-align:left;">
      <th style="border:1px solid #dfe1e6;padding:10px 8px;text-align:center;width:40px;background-color:#f4f5f7;font-weight:bold;">#</th>
      <th style="border:1px solid #dfe1e6;padding:10px;text-align:left;width:140px;background-color:#f4f5f7;font-weight:bold;">프로젝트</th>
      <th style="border:1px solid #dfe1e6;padding:10px;text-align:left;min-width:180px;background-color:#f4f5f7;font-weight:bold;">템플릿명</th>
      <th style="border:1px solid #dfe1e6;padding:10px;text-align:left;min-width:150px;background-color:#f4f5f7;font-weight:bold;">설명</th>
      <th style="border:1px solid #dfe1e6;padding:10px;text-align:left;width:130px;background-color:#f4f5f7;font-weight:bold;">적용 필드</th>
      <th style="border:1px solid #dfe1e6;padding:10px;text-align:left;width:120px;background-color:#f4f5f7;font-weight:bold;">렌더러</th>
      <th style="border:1px solid #dfe1e6;padding:10px;text-align:left;width:110px;background-color:#f4f5f7;font-weight:bold;">적용 이슈 유형</th>
      <th style="border:1px solid #dfe1e6;padding:10px;text-align:left;min-width:260px;background-color:#f4f5f7;font-weight:bold;">템플릿 내용</th>
      <th style="border:1px solid #dfe1e6;padding:10px;text-align:center;width:90px;background-color:#f4f5f7;font-weight:bold;">Jira 설정</th>
    </tr>
  </thead>
  <tbody>
${{rows || '<tr><td colspan="9" style="text-align:center;padding:24px;color:#6b778c;">필터 조건에 맞는 JEditor 템플릿이 없습니다.</td></tr>'}}
  </tbody>
</table>`;
    }}

    function generateConfluenceMarkdown(records) {{
        const lines = [
            '| # | 프로젝트 | 템플릿명 | 설명 | 적용 필드 | 렌더러 | 적용 이슈 유형 | 템플릿 내용 | Jira 설정 |',
            '|:---:|:---|:---|:---|:---|:---|:---|:---|:---:|'
        ];
        records.forEach((r, idx) => {{
            const pkey = r.project || '';
            const pname = r.project_name || '';
            const projCell = (pname && pname !== pkey) ? `${{pkey}} (${{pname}})` : pkey;
            const desc = (r.description || '-').replace(/\\|/g, '\\\\|').replace(/\\n/g, ' ');
            const name = (r.name || '').replace(/\\|/g, '\\\\|');
            const field = (r.has_field ? (r.fields_str || 'Description') : `⚠️ ${{r.fields_str || '미지정'}}`).replace(/\\|/g, '\\\\|');
            const rendererVal = (r.renderer_str || r.renderer || '-').replace(/\\|/g, '\\\\|');
            const itypes = (r.has_issue_type ? (r.issue_types_str || 'all') : `⚠️ ${{r.issue_types_str || '미지정'}}`).replace(/\\|/g, '\\\\|');
            let mdLinks = [];
        if (r.url && r.url !== '#') {{
          mdLinks.push(`[DC 설정](${{r.url}})`);
        }}
        if (r.cloud_url) {{
          mdLinks.push(`[Cloud 설정](${{r.cloud_url}})`);
        }}
        const link = mdLinks.length > 0 ? mdLinks.join('<br/>') : '-';
            const content = (r.cleaned_content || '(내용 없음)').replace(/\\|/g, '\\\\|').replace(/\\r?\\n/g, '<br/>');
            lines.push(`| ${{idx + 1}} | ${{projCell}} | ${{name}} | ${{desc}} | ${{field}} | ${{rendererVal}} | ${{itypes}} | ${{content}} | ${{link}} |`);
        }});
        return lines.join('\\n');
    }}

    function generateConfluenceStorageFormat(records) {{
        let xml = '<table class="wrapped"><colgroup>' + '<col/>'.repeat(8) + '</colgroup><tbody>\\n';
        xml += '<tr><th><p><strong>#</strong></p></th><th><p><strong>프로젝트</strong></p></th><th><p><strong>템플릿명</strong></p></th><th><p><strong>설명</strong></p></th><th><p><strong>적용 필드</strong></p></th><th><p><strong>이슈 유형</strong></p></th><th><p><strong>템플릿 내용</strong></p></th><th><p><strong>Jira 설정</strong></p></th></tr>\\n';
        records.forEach((r, idx) => {{
            let linkParts = [];
            if (r.url && r.url !== '#') {{
                linkParts.push(`<a href="${{escapeXml(r.url)}}">DC 설정</a>`);
            }}
            if (r.cloud_url) {{
                linkParts.push(`<a href="${{escapeXml(r.cloud_url)}}">Cloud 설정</a>`);
            }}
            const link = linkParts.length > 0 ? linkParts.join('<br/>') : '-';
            const content = r.cleaned_content || '<p>(내용 없음)</p>';
            xml += `<tr><td><p>${{idx + 1}}</p></td><td><p><strong>${{escapeXml(r.project)}}</strong>${{r.project_name && r.project_name !== r.project ? '<br/>' + escapeXml(r.project_name) : ''}}</p></td><td><p><strong>${{escapeXml(r.name)}}</strong></p></td><td><p>${{escapeXml(r.description || '-')}}</p></td><td><p>${{escapeXml(r.fields_str || 'Description')}}</p></td><td><p>${{escapeXml(r.issue_types_str || 'all')}}</p></td><td>${{content}}</td><td><p>${{link}}</p></td></tr>\\n`;
        }});
        xml += '</tbody></table>';
        return xml;
    }}

    function generateTsvFormat(records) {{
        const header = ['#', '프로젝트', '프로젝트명', '템플릿명', '설명', '적용 필드', '이슈 유형', '템플릿 내용', 'Jira DC URL', 'Jira Cloud URL'].join('\\t');
        const lines = [header];
        records.forEach((r, idx) => {{
            const textContent = (r.code || '').replace(/<[^>]+>/g, ' ').replace(/\\t|\\r|\\n/g, ' ').trim();
            lines.push([
                idx + 1,
                r.project || '',
                r.project_name || '',
                (r.name || '').replace(/\\t|\\r|\\n/g, ' '),
                (r.description || '').replace(/\\t|\\r|\\n/g, ' '),
                r.fields_str || 'Description',
                r.issue_types_str || 'all',
                JSON.stringify(textContent),
                r.url || '',
                r.cloud_url || ''
            ].join('\\t'));
        }});
        return lines.join('\\n');
    }}

    async function writeClipboardData(htmlText, plainText) {{
        if (navigator.clipboard && window.ClipboardItem) {{
            try {{
                const blobHtml = new Blob([htmlText], {{ type: 'text/html' }});
                const blobText = new Blob([plainText], {{ type: 'text/plain' }});
                await navigator.clipboard.write([
                    new ClipboardItem({{ 'text/html': blobHtml, 'text/plain': blobText }})
                ]);
                return true;
            }} catch (err) {{
                console.warn('ClipboardItem write failed, fallback to execCommand', err);
            }}
        }}

        // Fallback for rich text
        const tempDiv = document.createElement('div');
        tempDiv.innerHTML = htmlText;
        tempDiv.style.position = 'fixed';
        tempDiv.style.left = '-9999px';
        tempDiv.style.top = '-9999px';
        document.body.appendChild(tempDiv);
        const sel = window.getSelection();
        sel.removeAllRanges();
        const range = document.createRange();
        range.selectNodeContents(tempDiv);
        sel.addRange(range);
        let ok = false;
        try {{
            ok = document.execCommand('copy');
        }} catch (_) {{}}
        sel.removeAllRanges();
        document.body.removeChild(tempDiv);

        if (!ok && navigator.clipboard && navigator.clipboard.writeText) {{
            await navigator.clipboard.writeText(plainText);
            ok = true;
        }}
        return ok;
    }}

    async function copyConfluenceTable(format) {{
        const records = getVisibleTemplates();
        if (!records.length) {{
            showToast('⚠️ 복사할 템플릿이 없습니다. (현재 필터 조건에 일치하는 결과 없음)');
            return;
        }}

        if (format === 'markdown') {{
            const md = generateConfluenceMarkdown(records);
            await navigator.clipboard.writeText(md);
            showToast(`✅ 필터 결과 ${{records.length}}개 템플릿의 전체 Markdown 표가 복사되었습니다!`);
            return;
        }}

        const htmlData = generateConfluenceHtml(records);
        const mdData = generateConfluenceMarkdown(records);
        const ok = await writeClipboardData(htmlData, mdData);
        if (ok) {{
            showToast(`✅ 필터 결과 ${{records.length}}개 템플릿의 전체 표가 복사되었습니다! Confluence 편집창에서 Ctrl+V(Cmd+V)로 붙여넣으세요.`);
        }} else {{
            showToast('❌ 클립보드 복사 실패');
        }}
    }}

    async function copySingleRow(templateId) {{
        const record = TEMPLATES_DATA.find(t => String(t.template_id) === String(templateId));
        if (!record) return;
        const htmlData = generateConfluenceHtml([record]);
        const mdData = generateConfluenceMarkdown([record]);
        await writeClipboardData(htmlData, mdData);
        showToast(`✅ [${{record.name}}] 템플릿 정보가 Confluence용으로 복사되었습니다.`);
    }}

    async function copyContentText(templateId, btn) {{
        const record = TEMPLATES_DATA.find(t => String(t.template_id) === String(templateId));
        if (!record || !record.cleaned_content) {{
            showToast('⚠️ 템플릿 내용이 없습니다.');
            return;
        }}
        try {{
            const plain = record.code ? record.code.replace(/<[^>]+>/g, '') : '';
            await writeClipboardData(record.cleaned_content, plain);
            if (btn) {{
                btn.textContent = 'Copied!';
                setTimeout(() => btn.textContent = 'Copy 내용', 1500);
            }}
            showToast(`✅ [${{record.name}}] 템플릿 본문 내용이 클립보드에 복사되었습니다.`);
        }} catch (_) {{
            showToast('❌ 복사 실패');
        }}
    }}

    async function copyTemplateBodyForConfluence(templateId) {{
        const record = TEMPLATES_DATA.find(t => String(t.template_id) === String(templateId));
        if (!record || !record.code) {{
            showToast('⚠️ 템플릿 본문이 없습니다.');
            return;
        }}
        const normalized = normalizeJeditorHtml(record.code);
        await writeClipboardData(normalized, record.code);
        showToast(`✅ [${{record.name}}] 템플릿 본문이 Confluence용 HTML로 복사되었습니다.`);
    }}

    function openConfluenceModal() {{
        const records = getVisibleTemplates();
        document.getElementById('modalRowCount').textContent = records.length;
        renderModalContent();
        document.getElementById('confluenceModal').style.display = 'flex';
    }}

    function closeConfluenceModal() {{
        document.getElementById('confluenceModal').style.display = 'none';
    }}

    function handleModalBackdropClick(e) {{
        if (e.target.id === 'confluenceModal') closeConfluenceModal();
    }}

    function switchModalTab(format, btn) {{
        currentModalFormat = format;
        document.querySelectorAll('.modal-tab-btn').forEach(b => b.classList.remove('active'));
        if (btn) btn.classList.add('active');
        renderModalContent();
    }}

    function renderModalContent() {{
        const records = getVisibleTemplates();
        const box = document.getElementById('modalPreviewBox');
        if (currentModalFormat === 'html') {{
            box.value = generateConfluenceHtml(records);
        }} else if (currentModalFormat === 'markdown') {{
            box.value = generateConfluenceMarkdown(records);
        }} else if (currentModalFormat === 'storage') {{
            box.value = generateConfluenceStorageFormat(records);
        }} else if (currentModalFormat === 'tsv') {{
            box.value = generateTsvFormat(records);
        }}
    }}

    async function copyModalContent() {{
        const box = document.getElementById('modalPreviewBox');
        const text = box.value;
        if (currentModalFormat === 'html') {{
            const records = getVisibleTemplates();
            await writeClipboardData(text, generateConfluenceMarkdown(records));
            showToast('✅ Confluence 표 서식이 복사되었습니다! Confluence 편집창에 붙여넣으세요.');
        }} else {{
            await navigator.clipboard.writeText(text);
            showToast(`✅ ${{currentModalFormat.toUpperCase()}} 서식이 클립보드에 복사되었습니다.`);
        }}
    }}

    function downloadModalContent() {{
        const text = document.getElementById('modalPreviewBox').value;
        const ext = currentModalFormat === 'html' ? 'html' : (currentModalFormat === 'markdown' ? 'md' : (currentModalFormat === 'tsv' ? 'tsv' : 'xml'));
        const mime = currentModalFormat === 'html' ? 'text/html' : 'text/plain';
        const blob = new Blob([text], {{ type: mime }});
        const a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = `jeditor_templates_confluence_${{new Date().toISOString().slice(0,10)}}.${{ext}}`;
        a.click();
    }}

    // Intercept native Ctrl+C / Cmd+C when selecting table contents
    document.addEventListener('copy', function(e) {{
        const selection = window.getSelection();
        if (!selection || !selection.rangeCount || selection.isCollapsed) return;
        const anchorNode = selection.anchorNode;
        const table = anchorNode ? (anchorNode.closest ? anchorNode.closest('#templatesTable') : anchorNode.parentElement?.closest('#templatesTable')) : null;
        if (!table) return;

        // User is selecting content inside templates table
        const range = selection.getRangeAt(0);
        const fragment = range.cloneContents();
        fragment.querySelectorAll('.no-confluence').forEach(el => el.remove());

        const div = document.createElement('div');
        div.appendChild(fragment);
        const cleanHtml = div.innerHTML;
        if (cleanHtml && cleanHtml.includes('<tr')) {{
            e.preventDefault();
            e.clipboardData.setData('text/html', cleanHtml);
            e.clipboardData.setData('text/plain', div.textContent);
            showToast('📋 선택된 표 내용이 Confluence용 서식으로 복사되었습니다.');
        }}
    }});

    function escapeHtml(value) {{
        return String(value ?? '').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}})[c]);
    }}

    function escapeXml(value) {{
        return escapeHtml(value);
    }}

    function applyFilters() {{
        const search = (document.getElementById('searchInput')?.value || '').toLowerCase().trim();
        const projectFilter = (document.getElementById('projectFilter')?.value || '').toLowerCase().trim();
        const targetFilter = (document.getElementById('targetFilter')?.value || 'all');

        const rows = document.querySelectorAll('#templatesTable tbody tr.template-row');
        let visible = 0;

        rows.forEach(r => {{
            const rText = r.textContent.toLowerCase();
            const rProject = (r.getAttribute('data-project') || '').toLowerCase();
            const isTarget = r.getAttribute('data-target') === '1';
            const hasField = r.getAttribute('data-has-field') === '1';
            const hasItype = r.getAttribute('data-has-itype') === '1';
            const hasAutofill = r.getAttribute('data-has-autofill') === '1';
            const hasCloud = r.getAttribute('data-has-cloud') === '1';
            const rRenderer = (r.getAttribute('data-renderer') || '').toLowerCase();

            const matchSearch = !search || rText.includes(search);
            const matchProject = !projectFilter || rProject === projectFilter;

            let matchTarget = true;
            if (targetFilter === 'target') matchTarget = isTarget;
            else if (targetFilter === 'excluded') matchTarget = !isTarget;
            else if (targetFilter === 'cloud_mapped') matchTarget = hasCloud;
            else if (targetFilter === 'cloud_unmapped') matchTarget = !hasCloud;
            else if (targetFilter === 'jeditor_renderer') matchTarget = rRenderer.includes('jeditor');
            else if (targetFilter === 'non_jeditor_renderer') matchTarget = !rRenderer.includes('jeditor');
            else if (targetFilter === 'missing_autofill') matchTarget = !hasAutofill;
            else if (targetFilter === 'missing_field') matchTarget = !hasField;
            else if (targetFilter === 'missing_itype') matchTarget = !hasItype;

            const shouldShow = matchSearch && matchProject && matchTarget;

            r.style.display = shouldShow ? '' : 'none';

            const nextRow = r.nextElementSibling;
            if (nextRow && nextRow.classList.contains('preview-row')) {{
                if (!shouldShow) {{
                    nextRow.style.display = 'none';
                    nextRow.dataset.open = 'false';
                    const btn = r.querySelector('.btn-toggle-preview');
                    if (btn) btn.classList.remove('active');
                }}
            }}

            if (shouldShow) visible++;
        }});

        document.getElementById('visibleCount').textContent = visible;
        const countSpan = document.getElementById('btnCopyFilteredCount');
        if (countSpan) countSpan.textContent = visible;
        const copyBtn = document.getElementById('btnCopyFilteredTable');
        if (copyBtn) {{
            copyBtn.disabled = (visible === 0);
            copyBtn.style.opacity = (visible === 0) ? '0.5' : '1';
        }}
        syncToggleAllPreviewsButton();

        // Sync filter chips
        document.querySelectorAll('.chip-btn').forEach(c => {{
            c.classList.toggle('active', c.getAttribute('data-filter') === targetFilter);
        }});
    }}

    function setMigrationFilter(type) {{
        const sel = document.getElementById('targetFilter');
        if (sel) {{
            sel.value = type;
            applyFilters();
        }}
    }}

    function normalizeJeditorHtml(rawHtml) {{
        if (!rawHtml) return '';
        const parser = new DOMParser();
        const doc = parser.parseFromString(rawHtml, 'text/html');

        doc.querySelectorAll('.jeditor-tabs').forEach(tabs => {{
            const expanded = doc.createElement('div');
            tabs.querySelectorAll('.jeditor-tab-panel').forEach(panel => {{
                const title = panel.getAttribute('data-tab-title') || panel.getAttribute('data-title');
                const heading = doc.createElement('h3');
                heading.textContent = title || 'Tab';
                expanded.append(heading);
                const content = doc.createElement('div');
                content.innerHTML = panel.innerHTML;
                expanded.append(content);
            }});
            if (expanded.children.length) tabs.replaceWith(expanded);
        }});

        doc.querySelectorAll('input').forEach(input => {{
            if ((input.getAttribute('type') || '').trim().toLowerCase() !== 'checkbox') return;
            if (input.hasAttribute('hidden') || /(?:^|;)\\s*display\\s*:\\s*none\\b/i.test(input.getAttribute('style') || '')) {{
                input.remove();
            }} else {{
                input.replaceWith(doc.createTextNode('• '));
            }}
        }});

        doc.querySelectorAll('script,style,iframe,object,embed,form,input,button,select,textarea,svg').forEach(el => el.remove());
        return doc.body.innerHTML.trim();
    }}

    function togglePreview(btn) {{
        const mainRow = btn.closest('tr.template-row');
        const previewRow = mainRow ? mainRow.nextElementSibling : null;
        if (!previewRow || !previewRow.classList.contains('preview-row')) return;
        setPreviewOpen(btn, previewRow, previewRow.dataset.open !== 'true');
        syncToggleAllPreviewsButton();
    }}

    function getPreviewAdfDoc(previewRow) {{
        const record = TEMPLATES_DATA.find(item => String(item.template_id) === String(previewRow.dataset.previewFor));
        if (record?.adf_doc) return record.adf_doc;
        try {{ return JSON.parse(record?.adf_json || '{{}}'); }}
        catch (_) {{ return {{type: 'doc', version: 1, content: []}}; }}
    }}

    function updateAdfText(element) {{
        const previewRow = element.closest('.preview-row');
        if (!previewRow) return;
        const format = previewRow.querySelector('.adf-text-format')?.value || 'markdown';
        const output = previewRow.querySelector('.adf-markdown');
        const doc = getPreviewAdfDoc(previewRow);
        if (output) output.textContent = format === 'wiki' ? adfToJiraWiki(doc) : adfToMarkdown(doc);
    }}

    function setPreviewOpen(btn, previewRow, open) {{
        const container = previewRow.querySelector('.preview-expandable-container');
        previewRow.dataset.open = open ? 'true' : 'false';
        previewRow.style.display = open ? 'table-row' : 'none';
        btn.classList.toggle('active', open);
        if (open && !container.dataset.initialized) {{
            const iframeEl = container.querySelector('.preview-iframe');
            const doc = getPreviewAdfDoc(previewRow);
            updateAdfText(container);
            if (iframeEl) iframeEl.srcdoc = renderAdfDocument(doc);
            container.dataset.initialized = 'true';
        }}
    }}

    function toggleAllPreviews() {{
        const visibleRows = [...document.querySelectorAll('#templatesTable tbody tr.template-row')]
            .filter(row => row.style.display !== 'none');
        const expand = !visibleRows.length || visibleRows.some(row => row.nextElementSibling?.dataset.open !== 'true');
        visibleRows.forEach(row => {{
            const previewRow = row.nextElementSibling;
            const button = row.querySelector('.btn-toggle-preview');
            if (previewRow?.classList.contains('preview-row') && button) setPreviewOpen(button, previewRow, expand);
        }});
        syncToggleAllPreviewsButton();
    }}

    function syncToggleAllPreviewsButton() {{
        const button = document.getElementById('toggleAllPreviews');
        if (!button) return;
        const visibleRows = [...document.querySelectorAll('#templatesTable tbody tr.template-row')]
            .filter(row => row.style.display !== 'none');
        const allOpen = visibleRows.length > 0 && visibleRows.every(row => row.nextElementSibling?.dataset.open === 'true');
        button.textContent = allOpen ? '모든 Preview 접기' : '모든 Preview 펼치기';
    }}

    function escapePreviewText(value) {{
        return String(value ?? '').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}})[c]);
    }}

    function renderAdfNode(node) {{
        if (!node) return '';
        const children = (node.content || []).map(renderAdfNode).join('');
        const tag = (name, body, attrs='') => `<${{name}}${{attrs}}>${{body}}</${{name}}>`;
        if (node.type === 'text') {{
            let value = escapePreviewText(node.text || '');
            for (const mark of node.marks || []) {{
                const markTags = {{strong:'strong', em:'em', underline:'u', strike:'s', code:'code'}};
                if (mark.type === 'link') {{
                    const href = String(mark.attrs?.href || '');
                    value = /^(https?:|mailto:|tel:)/i.test(href) ? tag('a', value, ` href="${{escapePreviewText(href)}}" rel="noopener noreferrer"`) : value;
                }} else if (markTags[mark.type]) value = tag(markTags[mark.type], value);
            }}
            return value;
        }}
        switch (node.type) {{
            case 'doc': return children;
            case 'paragraph': return tag('p', children);
            case 'heading': return tag(`h${{Math.min(6, Math.max(1, Number(node.attrs?.level) || 1))}}`, children);
            case 'hardBreak': return '<br>';
            case 'bulletList': return tag('ul', children);
            case 'orderedList': return tag('ol', children, node.attrs?.order > 1 ? ` start="${{Number(node.attrs.order)}}"` : '');
            case 'listItem': return tag('li', children);
            case 'blockquote': return tag('blockquote', children);
            case 'codeBlock': return tag('pre', tag('code', children));
            case 'rule': return '<hr>';
            case 'table': return tag('table', tag('tbody', children));
            case 'tableRow': return tag('tr', children);
            case 'tableCell': return tag('td', children);
            case 'tableHeader': return tag('th', children);
            case 'mediaSingle':
                const media = (node.content || []).find(child => child.type === 'media');
                return tag('div', `🖼 ${{escapePreviewText(media?.attrs?.alt || 'Image attachment')}} (binary not included in preview)`, ' class="attachment-placeholder"');
            default: return children || (node.text ? escapePreviewText(node.text) : '');
        }}
    }}

    function renderAdfDocument(doc) {{
        const body = renderAdfNode(doc);
        return `<!doctype html><html><head><meta charset="utf-8"><style>body{{font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:#172b4d;padding:16px;margin:0}}p{{margin:0 0 12px}}table{{border-collapse:collapse;width:100%;margin:12px 0}}td,th{{border:1px solid #c1c7d0;padding:7px;text-align:left;vertical-align:top}}blockquote{{border-left:3px solid #8590a2;padding-left:12px;margin:10px 0;color:#505f79}}pre,code{{font-family:monospace;background:#f4f5f7;padding:2px 4px}}pre{{padding:10px;overflow:auto}}.attachment-placeholder{{border:1px dashed #97a0af;background:#f4f5f7;padding:10px;margin:8px 0;color:#505f79}}</style></head><body>${{body}}</body></html>`;
    }}

    async function copyPanelCode(btn, selector) {{
        const pre = btn.closest('.preview-panel').querySelector(selector);
        const text = pre ? pre.textContent : '';
        try {{
            await navigator.clipboard.writeText(text);
            btn.textContent = 'Copied!';
            setTimeout(() => btn.textContent = 'Copy HTML', 1500);
        }} catch (_) {{
            btn.textContent = 'Failed';
        }}
    }}

    async function copyAdfText(button) {{
        updateAdfText(button);
        const pre = button.closest('.preview-row').querySelector('.adf-markdown');
        const text = pre ? pre.textContent : '';
        try {{
            await navigator.clipboard.writeText(text);
            button.textContent = 'Copied!';
            setTimeout(() => button.textContent = '결과 복사', 1500);
        }} catch (_) {{
            button.textContent = 'Copy Failed';
        }}
    }}

    function exportJSON() {{
        const records = getVisibleTemplates();
        const blob = new Blob([JSON.stringify(records, null, 2)], {{ type: 'application/json' }});
        const a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = `jeditor_templates_report_${{new Date().toISOString().slice(0,10)}}.json`;
        a.click();
    }}

    const PROJECT_REVIEW_STORAGE_KEY = 'jeditor_template_review_states_v1';

    function loadProjectReviewStates() {{
        try {{
            const raw = localStorage.getItem(PROJECT_REVIEW_STORAGE_KEY);
            return raw ? JSON.parse(raw) : {{}};
        }} catch (_) {{
            return {{}};
        }}
    }}

    function saveProjectReviewState(checkbox) {{
        const container = checkbox.closest('.project-review-checks');
        const templateId = container?.dataset.templateId;
        const stateKey = checkbox.dataset.reviewState;
        if (!templateId || !stateKey) return;
        const states = loadProjectReviewStates();
        if (!states[templateId] || typeof states[templateId] !== 'object') {{
            states[templateId] = {{}};
        }}
        states[templateId][stateKey] = checkbox.checked;
        try {{
            localStorage.setItem(PROJECT_REVIEW_STORAGE_KEY, JSON.stringify(states));
        }} catch (_) {{}}
    }}

    function restoreProjectReviewStates() {{
        const states = loadProjectReviewStates();
        document.querySelectorAll('.project-review-checks').forEach(container => {{
            const templateId = container.dataset.templateId;
            const saved = states[templateId];
            if (!saved) return;
            container.querySelectorAll('.review-status-checkbox').forEach(cb => {{
                const key = cb.dataset.reviewState;
                if (key && typeof saved[key] === 'boolean') {{
                    cb.checked = saved[key];
                }}
            }});
        }});
    }}

    document.addEventListener('DOMContentLoaded', restoreProjectReviewStates);
    </script>
</body>
</html>
"""

    report_path.write_text(html_page, encoding="utf-8")
    core.log_progress(f"✅ 최종 대시보드 리포트 저장 완료: {report_path.resolve()} ({format_size(report_path.stat().st_size)}, {time.monotonic() - r_start:.2f}초)")

    # Also automatically generate the companion Confluence-dedicated table report
    if confluence_path is None:
        confluence_path = report_path.parent / f"{report_path.stem}_confluence.html"
    write_confluence_report(filtered_records, output_path=confluence_path)


