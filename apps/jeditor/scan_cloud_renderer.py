"""Cloud 여러 줄 사용자 정의 필드 설정과 값을 프로젝트별 최근 생성 이슈 최대 1,000건으로 점검한다."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime
from html import escape
import json
from pathlib import Path
import re
import sys
from threading import Event, Lock
import warnings

from requests.exceptions import RequestException
from urllib3.exceptions import InsecureRequestWarning

from adf_validation import SUPPORTED_CUSTOM_ADF_TYPES
from convert_adf import CloudClient, cloud_config, load_environment, ssl_verification
from default_value_policy import build_cloud_custom_field_url, build_cloud_project_fields_url
from scan_cloud_html import get_json, issues, read_projects

SAMPLE_SIZE = 1000
ERRORS = (ValueError, RuntimeError, RequestException, KeyError, TypeError)
WIKI = {'wiki-renderer', 'atlassian-wiki-renderer'}
PLAIN = {'text-renderer', 'jira-text-renderer'}


def pages(client, path, **params):
    start = 0
    while True:
        page = get_json(client, path, startAt=start, maxResults=100, **params)
        values = page['values']
        if not isinstance(values, list) or page.get('startAt', start) != start:
            raise ValueError(f'{path} 페이지 응답 오류')
        yield from values
        start += len(values)
        if page.get('isLast') or start >= page.get('total', float('inf')):
            return
        if 'isLast' not in page and 'total' not in page:
            raise ValueError(f'{path} 페이지 종료 정보 누락')
        if not values:
            if page.get('isLast') is False or 'total' in page:
                raise ValueError(f'{path} 페이지 누락')
            return


def resolve_renderer(item, tid, modern):
    if not item:
        return None, None, None
    if not modern:
        return item.get('renderer'), item.get('isHidden'), None
    params = item.get('parameters') or {}
    override = next((p for p in item.get('workTypeParameters') or []
                     if str(p['workTypeId']) == tid), {})
    allowed = item.get('restrictedToWorkTypes') or []
    return (override.get('rendererType') or params.get('rendererType'),
            override.get('isHidden', params.get('isHidden', item.get('isHidden'))),
            not allowed or tid in map(str, allowed))


def has_content(node):
    if node.get('type') == 'text':
        return bool(node.get('text', '').strip())
    if node.get('type') in {'media', 'mention', 'emoji', 'inlineCard', 'blockCard', 'date', 'status', 'rule'}:
        return True
    return any(has_content(child) for child in node.get('content') or [])


def diagnose(row):
    alerts, unknown = [], []
    if row['renderer'] in PLAIN:
        alerts.append('일반 텍스트 렌더러')
    elif row['renderer'] not in WIKI:
        unknown.append('렌더러')
    for key, label in [('context', 'Context'), ('view', 'View'), ('edit', 'Edit')]:
        if row[key] is False:
            alerts.append(label + ' 제외')
        elif row[key] is None:
            unknown.append(label)
    if row['hidden'] is True:
        alerts.append('필드 숨김')
    if row['allowed'] is False:
        alerts.append('유형 적용 제외')
    if row['hidden'] is None and row['allowed'] is None:
        unknown.append('필드 표시 설정')
    if row['other']:
        alerts.append('비ADF 값')
    row['status'] = '점검 대상' if alerts else '확인 필요' if unknown else '조회 항목 이상 없음'
    row['reasons'] = alerts + ([', '.join(unknown) + ' 미확인'] if unknown else [])


class Audit:
    def __init__(self, client, fields, selected=()):
        self.client = client
        self.fields = fields
        self.selected = set(selected)
        self.cache = {}
        self.errors = {}
        self.fallbacks = {}
        self.lock = Lock()
        self.key_locks = defaultdict(Lock)
        self.stop = Event()

    def cached(self, key, load):
        # 동일 설정의 첫 조회만 직렬화한다. 네트워크 대기 중 다른 키는 진행한다.
        with self.lock:
            if key in self.cache:
                return self.cache[key]
            key_lock = self.key_locks[key]
        with key_lock:
            with self.lock:
                if key in self.cache:
                    return self.cache[key]
            value = load()
            with self.lock:
                self.cache[key] = value
                del self.key_locks[key]
            return value

    def fetch(self, path, *, single=False, **params):
        key = (path, single, tuple(params.items()))

        def load():
            if self.stop.is_set():
                raise RuntimeError('중단')
            try:
                if single:
                    value = get_json(self.client, path, **params)
                    if not isinstance(value, list):
                        raise ValueError('목록 응답 누락')
                else:
                    value = list(pages(self.client, path, **params))
            except ERRORS as exc:
                if getattr(exc, 'status_code', None) == 401:
                    raise
                log = self.fallbacks if path.startswith('config/fieldschemes/') else self.errors
                with self.lock:
                    log[str(key)] = str(exc)[:300]
                return None
            return value
        return self.cached(key, load)

    def context(self, fid, pid, tid):
        base = f'field/{fid}/context/'
        projects = self.fetch(base + 'projectmapping')
        types = self.fetch(base + 'issuetypemapping')
        if not projects or not types:
            return None
        project_ids = {str(p['contextId']) for p in projects
                       if p.get('isGlobalContext') or str(p.get('projectId')) == pid}
        return any(str(t['contextId']) in project_ids and
                   (t.get('isAnyIssueType') or str(t.get('issueTypeId')) == tid) for t in types)

    def route(self, pid, tid, screen):
        prefix = 'issuetypescreenscheme' if screen else 'fieldconfigurationscheme'
        name = 'issueTypeScreenScheme' if screen else 'fieldConfigurationScheme'
        target = 'screenSchemeId' if screen else 'fieldConfigurationId'
        links = self.fetch(prefix + '/project', projectId=pid)
        if links is None:
            return None
        link = next((p for p in links if pid in map(str, p['projectIds'])), None)
        if not link:
            return None
        if not link.get(name):
            if not screen:
                default = self.fetch('fieldconfiguration', isDefault='true')
                return next((str(c['id']) for c in default or [] if c.get('isDefault')), None)
            return None
        sid = str(link[name]['id'])
        routes = self.fetch(prefix + '/mapping', **{name + 'Id': sid})
        by_type = {str(r['issueTypeId']): str(r[target]) for r in routes or []
                   if str(r[name + 'Id']) == sid}
        return by_type.get(tid, by_type.get('default'))

    def configuration(self, pid, tid):
        links = self.fetch('config/fieldschemes/projects', projectId=pid)
        sid = next((str(p['schemeId']) for p in links or [] if str(p['projectId']) == pid), None)
        if sid:
            fields = self.fetch(f'config/fieldschemes/{sid}/fields')
            if fields is not None:
                return 'scheme', sid, {f['fieldId']: f for f in fields}
        cid = self.route(pid, tid, False)
        fields = self.fetch(f'fieldconfiguration/{cid}/fields') if cid else None
        if not fields:
            with self.lock:
                self.errors[f'field configuration {pid}/{tid}'] = '적용 필드 설정을 확인할 수 없습니다.'
        return 'legacy', cid, {f['id']: f for f in fields or []}

    def screen_fields(self, sid):
        if not sid:
            return None
        key = ('screen_fields', sid)

        def load():
            tabs = self.fetch(f'screens/{sid}/tabs', single=True)
            fields = set()
            for tab in tabs or []:
                items = self.fetch(f"screens/{sid}/tabs/{tab['id']}/fields", single=True)
                if items is None:
                    return None
                fields.update(i['id'] for i in items)
            return fields if tabs else None
        return self.cached(key, load)

    def screens(self, pid, tid):
        sid = self.route(pid, tid, True)
        schemes = self.fetch('screenscheme', id=sid) if sid else []
        mapping = next((s['screens'] for s in schemes or [] if str(s['id']) == sid), {})
        if not mapping:
            with self.lock:
                self.errors[f'screen scheme {pid}/{tid}'] = '적용 화면을 확인할 수 없습니다.'
        return {op: mapping.get(op) or mapping.get('default') for op in ('view', 'edit')}

    def project(self, key, issue_key, page_size, summary):
        project = get_json(self.client, f'project/{key}', expand='issueTypes')
        if project['key'] != key:
            raise ValueError('프로젝트 키 불일치')
        pid = str(project['id'])
        types = {} if issue_key else {str(t['id']): t['name'] for t in project.get('issueTypes') or []}
        observations = defaultdict(dict)
        for issue in issues(self.client, key, page_size, issue_key, latest=SAMPLE_SIZE):
            if self.stop.is_set():
                raise RuntimeError('중단')
            fields = issue['fields']
            kind = fields['issuetype']
            tid = str(kind['id'])
            types[tid] = kind['name']
            summary['issues'] += 1
            for fid in fields.keys() & self.fields.keys():
                value = fields[fid]
                if value is None or (isinstance(value, str) and not value.strip()):
                    continue
                adf = isinstance(value, dict) and value.get('type') == 'doc'
                if adf and not has_content(value):
                    continue
                counts = observations[tid].setdefault(fid, dict(adf=0, other=0, example=None))
                if not counts['example'] or (adf and not counts['adf']):
                    counts['example'] = issue['key']
                counts['adf' if adf else 'other'] += 1
        if not types:
            raise ValueError('조회 가능한 이슈 유형 없음')
        team = project.get('style') in ('next-gen', 'team-managed') or project.get('simplified') is True
        for tid, name in types.items():
            if team:
                api, cid, config = 'team-managed', None, {}
                screens = dict(view=None, edit=None)
            else:
                api, cid, config = self.configuration(pid, tid)
                screens = self.screens(pid, tid)
            view, edit = (self.screen_fields(screens[k]) for k in ('view', 'edit'))
            observed = observations[tid]
            candidates = (set(observed) | (view or set()) | (edit or set()) | self.selected)
            for fid in sorted(self.fields.keys() & (candidates | config.keys())):
                renderer, hidden, allowed = resolve_renderer(config.get(fid), tid, api == 'scheme')
                if fid not in candidates and not (hidden or renderer in PLAIN):
                    continue
                context = self.context(fid, pid, tid)
                if fid not in candidates and (context is False or allowed is False):
                    continue
                row = dict(project=key, issue_type=name, issue_type_id=tid, field_id=fid,
                           field_name=self.fields[fid], api=api, configuration=cid,
                           renderer=renderer, hidden=hidden, allowed=allowed, context=context,
                           view_id=screens['view'], edit_id=screens['edit'],
                           view=None if view is None else fid in view,
                           edit=None if edit is None else fid in edit,
                           layout='수동 확인', adf=0, other=0, example=None)
                row.update(observed.get(fid, {}))
                diagnose(row)
                yield row


def write_report(directory, base, summaries, errors, totals, scope):
    # 본문과 인증 정보는 저장하지 않는다. 대량 결과는 한 페이지씩 그린다.
    def js(value):
        return json.dumps(value, ensure_ascii=False).replace('<', '\\u003c')

    with (directory / 'report.html').open('w', encoding='utf-8') as out:
        out.write("""<!doctype html><html lang="ko"><meta charset="utf-8">
<title>Cloud 필드 표시 점검</title>
<style>body{font:14px/1.55 system-ui;color:#18324b;margin:24px;background:#f7f9fc}
table{border-collapse:collapse;width:100%;background:white}td,th{padding:9px;text-align:left;border-bottom:1px solid #dde5ef}
th{background:#e4edf7;position:sticky;top:0}small{display:block;color:#49647d}
a{color:#0052ac}input,select,button{font:inherit;padding:6px;margin:6px 4px}
details{margin:12px 0}summary{cursor:pointer}td:first-child{border-left:4px solid #7391a9}
.alert td:first-child{border-color:#d04c25}.unknown td:first-child{border-color:#c18b16}
td:last-child{min-width:160px}td{overflow-wrap:anywhere}input[type=search]{width:290px}</style>
<h1>Jira Cloud 필드 표시 점검</h1>""")
        out.write(f'{escape(base)} · {escape(directory.name)}<h3>프로젝트 {len(summaries):,}개 · '
                  f'조회 이슈 {sum(s["issues"] for s in summaries):,}건 · '
                  f'점검 대상 {totals["점검 대상"]:,} · 확인 필요 {totals["확인 필요"]:,} · '
                  f'조회 항목 이상 없음 {totals["조회 항목 이상 없음"]:,}</h3>')
        out.write(f'<p>이슈 조회 범위 · {escape(scope)}</p>')
        incomplete = sum(bool(s['error']) for s in summaries)
        if incomplete:
            out.write(f'<strong>미완료 프로젝트 {incomplete}개 · 아래 조회 결과에서 원인을 확인하세요.</strong><br>')
        out.write("""한 행은 프로젝트·이슈 유형·필드 조합입니다. ADF는 내용이 있는 문서의 수입니다.
0건은 조회된 값이 없다는 뜻입니다. API에 반환되지 않은 값은 확인할 수 없습니다.<br>
렌더러는 표시 형식에 관한 설정입니다. 실제 노출 여부는 예시 이슈의 <b>… → Find your field</b>와
레이아웃에서 확인하세요. ?는 미확인, —는 해당 정보가 없음을 뜻합니다.
<details><summary>프로젝트별 조회 결과</summary><table><tr><th>프로젝트<th>이슈<th>필드 조합<th>조회 상태</tr>""")
        for s in summaries:
            out.write(f'<tr><td>{escape(s["project"])}<td>{s["issues"]}<td>{s["rows"]}'
                      f'<td>{escape(s["error"] or "조회 완료")}</tr>')
        out.write(f'</table></details><details><summary>API 오류 및 대체 조회 내역 {len(errors)}건</summary>')
        for path, message in errors.items():
            out.write(f'<p>{escape(path)} · {escape(message)}</p>')
        out.write("""</details><input id="q" type="search" placeholder="프로젝트, 필드, 이슈, 렌더러 검색">
<select id="status"><option value="">전체 판정</option><option>점검 대상</option><option>확인 필요</option>
<option>조회 항목 이상 없음</option></select><label><input id="adf" type="checkbox">ADF 값 있음</label>
<label><input id="plain" type="checkbox">일반 텍스트 렌더러</label>
<button id="prev">이전</button><span id="count"></span><button id="next">다음</button>
<table><thead><tr><th>프로젝트 / 유형<th>필드 / ID<th>ADF / 기타<th>예시 이슈<th>렌더러 / 구성
<th>숨김<th>유형 허용<th>Context<th>View<th>Edit<th>판정</tr></thead><tbody id="body"></tbody></table>
<script>const rows=[
""")
        with (directory / 'results.jsonl').open(encoding='utf-8') as data:
            for line in data:
                r = json.loads(line)
                values = [r[k] for k in ('project', 'issue_type', 'field_name', 'field_id', 'adf',
                                         'other', 'example', 'renderer', 'api', 'configuration', 'hidden',
                                         'allowed', 'context', 'view', 'edit', 'status', 'reasons')]
                out.write(js(values) + ',\n')
        out.write('];const base=' + js(base) + ';\n')
        out.write("""const $=id=>document.getElementById(id), size=100;
let page=0, filtered=rows;
function draw(){
 const start=page*size; $('body').replaceChildren();
 $('count').textContent=(filtered.length?start+1:0)+'–'+Math.min(start+size,filtered.length)+' / '+filtered.length;
 $('prev').disabled=!page; $('next').disabled=start+size>=filtered.length;
 for(const r of filtered.slice(start,start+size)){
  const tr=$('body').insertRow(); tr.className=r[15]==='점검 대상'?'alert':r[15]==='확인 필요'?'unknown':'';
  function cell(value,sub,url){
   const td=tr.insertCell(), e=document.createElement(url?'a':'span');
   if(url){e.href=base+url;e.target='_blank';e.rel='noopener'}
   e.textContent=value;td.append(e);
   if(sub){const s=document.createElement('small');s.textContent=sub;td.append(s)}
  }
  cell(r[0],r[1],'/jira/software/c/projects/'+encodeURIComponent(r[0])+'/settings/fields');
  cell(r[2],r[3],'/secure/admin/ConfigureCustomField!default.jspa?customFieldId='+r[3].split('_')[1]);
  cell(r[4]+' / '+r[5]); cell(r[6]||'—','',r[6]?'/browse/'+encodeURIComponent(r[6]):null);
  cell(r[7]||'?',r[8]+' '+(r[9]||''));
  for(let i=10;i<=14;i++)cell(r[i]==null?'?':r[i]?'예':'아니요');
  cell(r[15],r[16].join(' · '));
 }
}
function filter(){
 const q=$('q').value.toLowerCase(),status=$('status').value;
 filtered=rows.filter(r=>(!status||r[15]===status)&&(!$('adf').checked||r[4]>0)&&
 (!$('plain').checked||['text-renderer','jira-text-renderer'].includes(r[7]))&&
 (!q||r.join(' ').toLowerCase().includes(q)));
 page=0;draw();
}
for(const id of ['q','status','adf','plain'])$(id).oninput=filter;
$('prev').onclick=()=>{page--;draw()};$('next').onclick=()=>{page++;draw()};draw();
</script></html>""")


def collect_project(audit, summary, issue_key, page_size):
    key = summary['project']
    rows = []
    error = ''
    try:
        rows.extend(audit.project(key, issue_key, page_size, summary))
    except ERRORS as exc:
        error = str(exc)[:300] or type(exc).__name__
        if getattr(exc, 'status_code', None) == 401:
            summary['error'] = error
            audit.stop.set()
            raise
    return rows, error


def completed_projects(audit, summaries, issue_key, page_size, workers):
    # 대형 프로젝트가 진행 중이어도 먼저 끝난 결과부터 기록한다.
    if workers == 1:
        for summary in summaries:
            print(f'{summary["project"]} 조회 중', flush=True)
            summary['error'] = '중단'
            yield summary, collect_project(audit, summary, issue_key, page_size)
        return

    remaining = iter(summaries)
    pending = {}
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='renderer') as pool:
        try:
            while True:
                while len(pending) < workers and not audit.stop.is_set():
                    summary = next(remaining, None)
                    if summary is None:
                        break
                    print(f'{summary["project"]} 조회 중', flush=True)
                    summary['error'] = '중단'
                    job = pool.submit(collect_project, audit, summary, issue_key, page_size)
                    pending[job] = summary
                if not pending:
                    break
                done, _ = wait(pending, return_when=FIRST_COMPLETED)
                for job in done:
                    yield pending.pop(job), job.result()
        finally:
            if pending:
                audit.stop.set()
                for job in pending:
                    job.cancel()


def run(client, projects, directory, issue_key=None, selected=(), page_size=50, workers=4):
    workers = min(workers, len(projects))
    if workers < 1:
        raise ValueError('프로젝트와 작업 스레드가 필요합니다.')
    scope = issue_key or f'프로젝트별 생성일 기준 최신 이슈 최대 {SAMPLE_SIZE:,}건'
    print(f'프로젝트 {len(projects)}개 · 동시 조회 {workers}개 · {scope}', flush=True)
    fields = {f['id']: f['name'] for f in get_json(client, 'field')
              if re.fullmatch(r'customfield_\d+', f['id'])
              and (f.get('schema') or {}).get('custom') in SUPPORTED_CUSTOM_ADF_TYPES}
    if not fields or set(selected) - fields.keys():
        raise ValueError('여러 줄 커스텀 필드를 확인할 수 없습니다. 필드 ID와 조회 권한을 확인하세요.')
    if selected:
        fields = {fid: fields[fid] for fid in selected}
    audit = Audit(client, fields, selected)
    summaries = [dict(project=p, issues=0, rows=0, error='미실행') for p in projects]
    totals = Counter()
    try:
        with (directory / 'results.jsonl').open('w', encoding='utf-8') as data:
            completed = completed_projects(audit, summaries, issue_key, page_size, workers)
            try:
                for index, (summary, (rows, error)) in enumerate(completed, 1):
                    key = summary['project']
                    for row in rows:
                        row['field_url'] = build_cloud_custom_field_url(client.base_url, row['field_id'])
                        row['project_url'] = build_cloud_project_fields_url(client.base_url, key)
                        row['issue_url'] = client.base_url + '/browse/' + row['example'] if row['example'] else None
                        data.write(json.dumps(row, ensure_ascii=False) + '\n')
                        totals[row['status']] += 1
                        summary['rows'] += 1
                    data.flush()
                    summary['error'] = error
                    print(f'[{index}/{len(projects)}] {key} 이슈 {summary["issues"]}건 · '
                          f'필드 조합 {summary["rows"]}개 {summary["error"]}', flush=True)
            finally:
                completed.close()
    finally:
        info = dict(projects=summaries, workers=workers, totals=totals, api_errors=audit.errors,
                    fallback_requests=audit.fallbacks, issue=issue_key, issue_scope=scope)
        (directory / 'summary.json').write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding='utf-8')
        write_report(directory, client.base_url, summaries, {**audit.fallbacks, **audit.errors}, totals, scope)
    incomplete = sum(bool(s['error']) for s in summaries)
    print(f'{directory / "report.html"} · {dict(totals)} · 미완료 프로젝트 {incomplete}개 · '
          f'API 오류 {len(audit.errors)}건 · 대체 조회 {len(audit.fallbacks)}건')
    return int(any(s['error'] for s in summaries) or bool(audit.errors))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env', type=str.upper, choices=['OPS', 'SANDBOX'], required=True)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument('--projects', type=Path, default=Path(__file__).resolve().parent.parent.parent / 'data' / 'projects.txt')
    scope.add_argument('--project', type=str.upper)
    scope.add_argument('--issue', type=str.upper)
    parser.add_argument('--field', action='append', default=[], help='customfield_12345 형식, 반복 지정 가능')
    parser.add_argument('--output-dir', type=Path, default=Path('cloud_renderer_reports'))
    parser.add_argument('--workers', type=int, default=4, help='프로젝트 동시 조회 수 (1~16, 기본 4)')
    parser.add_argument('--page-size', type=int, default=50)
    tls = parser.add_mutually_exclusive_group()
    tls.add_argument('--ca-bundle')
    tls.add_argument('--insecure', action='store_true', help='서버 인증서 검증 생략 (진단용)')
    args = parser.parse_args()
    if args.issue is not None and not re.fullmatch(r'[A-Z][A-Z0-9_]*-[1-9]\d*', args.issue):
        parser.error('이슈 키 오류')
    if args.project is not None and not re.fullmatch(r'[A-Z][A-Z0-9_]*', args.project):
        parser.error('프로젝트 키 오류')
    if not 1 <= args.workers <= 16:
        parser.error('--workers 범위는 1~16입니다')
    if not 1 <= args.page_size <= 100:
        parser.error('--page-size 범위는 1~100입니다')
    key = args.issue.split('-')[0] if args.issue else args.project
    projects = [key] if key else read_projects(args.projects)
    load_environment()
    url, auth = cloud_config(args.env)
    verify = ssl_verification(args) if args.ca_bundle else not args.insecure
    directory = args.output_dir / datetime.now().strftime(f'{args.env}-%Y%m%d-%H%M%S-%f')
    directory.mkdir(mode=0o700, parents=True)
    print(f'{url} · {args.issue or key or str(len(projects)) + "개 프로젝트"} → {directory}', flush=True)
    client = CloudClient(url, auth, verify=verify)
    try:
        with warnings.catch_warnings():
            if args.insecure:
                warnings.simplefilter('ignore', InsecureRequestWarning)
            return run(client, projects, directory, args.issue, args.field, args.page_size, args.workers)
    finally:
        client.close()


if __name__ == '__main__':
    sys.exit(main())
