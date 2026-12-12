# -*- coding: utf-8 -*-
"""D1 数据准备:按数据字典清洗 MES 日报 + 提取制度条款 → 前端数据底(工作副本,源只读)"""
import json, os, re, datetime
from openpyxl import load_workbook
from docx import Document

SRC = r'E:\laji\项目\工具开发\红旗项目\专业级\D1_智能体开发_万新电气\选手素材\生产运营数据包（竞赛仿真版）'
OUT = r'E:\laji\项目\工具开发\红旗项目\D1_workdir'
os.makedirs(OUT, exist_ok=True)

def norm_date(v):
    if isinstance(v, datetime.datetime):
        return v.strftime('%Y-%m-%d')
    if isinstance(v, datetime.date):
        return v.strftime('%Y-%m-%d')
    s = str(v).strip()
    m = re.match(r'^(\d{4})[/-](\d{1,2})[/-](\d{1,2})', s)
    if m:
        return '%04d-%02d-%02d' % tuple(int(x) for x in m.groups())
    return s

def norm_line(v):
    s = str(v).strip()
    return {'A线': 'A', 'B线': 'B', 'A': 'A', 'B': 'B'}.get(s, s)

def norm_status(v):
    s = str(v).strip()
    return {'已审核': 'approved', '待审核': 'submitted'}.get(s, s)

wb = load_workbook(os.path.join(SRC, '01_产线日报与日历', '产线日报与应报日历.xlsx'), read_only=True)
ws = wb['产线日报']
rows = list(ws.iter_rows(values_only=True))
header = list(rows[0])
raw = [dict(zip(header, r)) for r in rows[1:] if any(c is not None for c in r)]
clean_log = {'raw_rows': len(raw), 'dedup_removed': 0, 'normalized': {'date': 0, 'line': 0, 'status': 0},
             'conflicts': [], 'missing': [], 'pending_review': []}
seen = set()
dedup = []
for r in raw:
    key = tuple(str(r.get(k)) for k in header)
    if key in seen:
        clean_log['dedup_removed'] += 1
        continue
    seen.add(key)
    dedup.append(r)
norm = []
for r in dedup:
    o = dict(r)
    d0, l0, s0 = r.get('date'), r.get('line_id'), r.get('status')
    o['date'] = norm_date(d0)
    o['line_id'] = norm_line(l0)
    o['status'] = norm_status(s0)
    if str(d0) != o['date'] and not isinstance(d0, (datetime.datetime, datetime.date)):
        clean_log['normalized']['date'] += 1
    if isinstance(d0, (datetime.datetime, datetime.date)):
        clean_log['normalized']['date'] += 1
    if str(l0) != o['line_id']:
        clean_log['normalized']['line'] += 1
    if str(s0) != o['status']:
        clean_log['normalized']['status'] += 1
    for k in ('planned_qty', 'completed_qty', 'inspected_qty', 'qualified_qty'):
        o[k] = int(o[k]) if o[k] is not None else None
    o['report_id'] = str(o['report_id'])
    norm.append(o)
by_key = {}
for o in norm:
    k = (o['date'], o['line_id'])
    if k in by_key:
        a = by_key[k]
        same = all(a.get(f) == o.get(f) for f in ('planned_qty', 'completed_qty', 'inspected_qty', 'qualified_qty', 'note', 'status'))
        if not same:
            clean_log['conflicts'].append({'key': list(k), 'a': a['report_id'], 'b': o['report_id']})
            clean_log['pending_review'].append(o['report_id'])
            continue
    else:
        by_key[k] = o
daily = [o for o in norm if o['report_id'] not in clean_log['pending_review']]
cal = []
for r in list(wb['应报日历'].iter_rows(values_only=True))[1:]:
    if r[0] is None:
        continue
    cal.append({'date': norm_date(r[0]), 'line_id': norm_line(r[1]), 'required': bool(r[2])})
wb.close()
have = {(o['date'], o['line_id']) for o in daily if o['status'] != 'draft'}
for c in cal:
    if c['required'] and (c['date'], c['line_id']) not in have:
        clean_log['missing'].append({'date': c['date'], 'line_id': c['line_id']})

wb = load_workbook(os.path.join(SRC, '05_ERP工单与交期', 'ERP工单计划.xlsx'), read_only=True)
erows = list(wb['工单计划'].iter_rows(values_only=True))
erp = []
for r in erows[1:]:
    if r[0] is None:
        continue
    erp.append({'order_id': str(r[0]), 'line_id': norm_line(r[1]), 'due_date': norm_date(r[2]),
                'order_qty': int(r[3]), 'status': str(r[4]).strip()})
wb.close()
wb = load_workbook(os.path.join(SRC, '06_OA审核与发布', 'OA流程配置.xlsx'), read_only=True)
orows = list(wb['流程路由'].iter_rows(values_only=True))
routes = [{'action': str(r[0]).strip(), 'actor_role': str(r[1]).strip(), 'object_type': str(r[2]).strip()}
          for r in orows[1:] if r[0] is not None]
wb.close()

policies = []
for fn in sorted(os.listdir(os.path.join(SRC, '03_制度知识库'))):
    if not fn.endswith('.docx'):
        continue
    doc = Document(os.path.join(SRC, '03_制度知识库', fn))
    paras = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
    pid = fn.split('_')[0]
    ver = re.search(r'_v(\d+)', fn)
    deprecated = '已停用' in fn
    audience = 'supervisor' if '仅生产主管' in '\n'.join(paras[:3]) or pid == 'KN-04' else 'all'
    clauses = []
    for t in paras:
        m = re.match(r'^(\d+\.\d+)\s*(.*)$', t)
        if m:
            clauses.append({'no': m.group(1), 'title': m.group(2), 'text': t})
        elif clauses:
            clauses[-1]['text'] += '\n' + t
    policies.append({'id': pid, 'version': 'v' + (ver.group(1) if ver else '1'), 'file': fn,
                     'status': 'deprecated' if deprecated else 'current',
                     'audience': audience, 'title': paras[0] if paras else fn, 'clauses': clauses})

data = {'snapshot_cutoff': '2026-12-06', 'daily': daily, 'calendar': cal, 'erp': erp,
        'oa_routes': routes, 'cleaning': clean_log,
        'identities': [
            {'id': 'line_a', 'role': 'filler', 'line': 'A', 'name': 'A线填报员'},
            {'id': 'line_b', 'role': 'filler', 'line': 'B', 'name': 'B线填报员'},
            {'id': 'supervisor', 'role': 'supervisor', 'line': None, 'name': '生产主管'},
            {'id': 'manager', 'role': 'manager', 'line': None, 'name': '管理人员'}]}
with open(os.path.join(OUT, 'data.json'), 'w', encoding='utf-8') as f:
    json.dump(data, f, ensure_ascii=False, indent=1)
with open(os.path.join(OUT, 'policies.json'), 'w', encoding='utf-8') as f:
    json.dump(policies, f, ensure_ascii=False, indent=1)
print('daily rows:', len(daily), '| dedup removed:', clean_log['dedup_removed'],
      '| conflicts:', len(clean_log['conflicts']), '| missing:', len(clean_log['missing']))
print('status dist:', {s: sum(1 for o in daily if o['status'] == s) for s in ('draft', 'submitted', 'returned', 'approved')})
print('erp:', len(erp), 'routes:', len(routes), 'policies:', [(p['id'], p['version'], p['status'], p['audience'], len(p['clauses'])) for p in policies])
print('missing sample:', clean_log['missing'][:6])
print('conflicts:', clean_log['conflicts'][:4])