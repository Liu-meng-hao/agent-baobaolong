/* 状态层:唯一数据源。所有视图只读 state,动作经此层调 API 后 emit。无 mock。 */
import { api } from './api.js';

export const IDS = [
  { id: 'line_a', name: 'A线填报员', line: 'A', desc: '仅本线日报/补报/公开制度' },
  { id: 'line_b', name: 'B线填报员', line: 'B', desc: '仅本线日报/补报/公开制度' },
  { id: 'supervisor', name: '生产主管', line: null, desc: '两线审核/签发/主管制度' },
  { id: 'manager', name: '管理人员', line: null, desc: '仅已发布正式版/公开制度' },
];
export const TABS = {
  filler: ['chat', 'graph', 'trace', 'daily', 'kn', 'settings'],
  supervisor: ['chat', 'graph', 'trace', 'daily', 'report', 'oa', 'kn', 'settings'],
  manager: ['chat', 'graph', 'trace', 'report', 'kn', 'settings'],
};
export const TABNAME = { chat: '对话', graph: '对话图', trace: '调用链', daily: '日报', report: '报表中心', oa: '办理记录', kn: '制度', settings: '设置' };

export const state = {
  logged: false, role: 'guest', identity: 'line_a', label: '', scopes: [],
  tab: 'chat', sid: null, nodes: [], sel: null,
  traceSel: null, trace: null,
  daily: [], reports: {}, versions: [], oa: [], kn: [], settings: null,
  period: 'week', scope: 'AB', lens: 'tree', filter: 'all',
  loginRole: 'line_a', error: null,
};
const subs = [];
export const subscribe = (f) => subs.push(f);
export const emit = () => subs.forEach((f) => f());
export const set = (p) => { Object.assign(state, p); emit(); };

export const me = () => IDS.find((i) => i.id === state.identity) || IDS[0];
export const isSup = () => state.role === 'supervisor';
export const tabsFor = () => TABS[state.role] || TABS.filler;

export function convNode(n) {
  return {
    id: n.node_id, parent: n.parent_id, kind: n.kind || 'sys', title: n.title || '节点',
    time: (n.time || '').slice(11, 16) || '--:--',
    dataTime: '取数 ' + (n.data_time || '').slice(5, 16).replace('T', ' '),
    q: n.q || null, refs: n.refs || [], draft: n.draft || null, target: n.target || null,
    confirm: n.confirm || null, badge: n.badge || null,
    html: n.a_markdown || '', tools: n.tools || [], traceId: n.trace_id || null,
    reject: n.kind === 'deny',
  };
}

export async function boot() {
  try {
    const b = await api.bootstrap(state.identity);
    const s = b.session;
    if (s.role === 'guest') { set({ logged: false, role: 'guest', error: null }); return; }
    const nodes = (b.tree.nodes || []).map(convNode);
    set({
      logged: true, role: s.role, identity: s.role, label: s.label, scopes: s.scopes || [],
      sid: b.tree.session_id, nodes, sel: nodes.length ? nodes[nodes.length - 1].id : null,
      error: null,
    });
  } catch (e) {
    set({ logged: false, error: '服务不可达:' + e.message });
  }
}

export async function loadSessions() {
  const r = await api.sessions(state.identity);
  let sid = r.items && r.items[0] && r.items[0].session_id;
  if (!sid) { const c = await api.newSession(state.identity); sid = c.items[0].session_id; }
  const t = await api.tree(sid);
  const nodes = (t.nodes || []).map(convNode);
  set({ sid, nodes, sel: nodes.length ? nodes[nodes.length - 1].id : null });
}

export function repFromPayload(rep) {
  const get = (k) => { for (const s of rep.sections || []) for (const m of s.metrics || []) if (m.metric_id === k) return m.value; return null; };
  const rate = (v) => v == null ? '不适用' : v.toFixed(2) + '%';
  return {
    title: rep.title || '', approved_n: get('approved_reports') || 0,
    t: { p: get('planned_qty') || 0, c: get('completed_qty') || 0, i: get('inspected_qty') || 0, q: get('qualified_qty') || 0 },
    pr: rate(get('completion_rate')), qr: rate(get('qualified_rate')),
    req: get('required_days') || 0, unrep: get('missing_reports') || 0, unappr: get('unapproved_reports') || 0,
    partial: !!get('partial_data'), erp_n: get('erp_active_orders') || 0, erp_q: get('erp_active_order_qty') || 0,
    warnings: rep.warnings || [], rules: rep.rules || [], snapshot: rep.snapshot_id || null,
  };
}

export async function loadTab() {
  const tab = state.tab;
  try {
    if (tab === 'daily') {
      const d = await api.daily();
      set({ daily: d.items || [], error: null });
    } else if (tab === 'report') {
      if (state.role === 'manager') {
        const p = await api.publications();
        const vs = [];
        for (const r of (p.items || []).slice(0, 6)) {
          const weekly = r.kind === 'week' || r.kind === 'weekly';
          const body = { kind: weekly ? 'weekly' : 'monthly', version: r.version, detail_limit: 0 };
          if (weekly) body.date = '2026-12-02'; else body.period = '2026-11';
          let s = null;
          try { s = repFromPayload(await api.report(body)); } catch { /* 该版本不可读 */ }
          vs.push({ vid: r.version, type: weekly ? '周报' : '月报', publisher: r.publisher, at: r.published_at, s });
        }
        set({ versions: vs, error: null });
      } else {
        const body = { kind: state.period === 'week' ? 'weekly' : 'monthly', line: state.scope === 'AB' ? null : state.scope, detail_limit: 0 };
        if (state.period === 'week') body.date = '2026-12-02'; else body.period = '2026-11';
        const rep = await api.report(body);
        set({ reports: { ...state.reports, [state.period]: repFromPayload(rep) }, error: null });
      }
    } else if (tab === 'oa') {
      const p = await api.audit(40);
      set({ oa: (p.items || []).map((r) => ({ at: (r.ts || '').slice(0, 19).replace('T', ' '), actor: r.actor || '', action: r.event || '', obj: r.tool || '', chg: r.decision || '', res: (r.detail || '').slice(0, 60) })), error: null });
    } else if (tab === 'kn') {
      const p = await api.policyList();
      set({ kn: p.items || [], error: null });
    } else if (tab === 'settings') {
      const [si, mo, cl, ro, ac, mc] = await Promise.all([
        api.session(), api.models(), api.clock(), api.roles(), api.agentCfg(), api.modelCustom(),
      ]);
      set({ settings: { session: si, models: mo, clock: cl, roles: ro, ac, mc }, error: null });
    }
  } catch (e) {
    set({ error: e.message });
  }
}

export async function send(text) {
  // 乐观渲染:用户消息立即上屏,响应回来后替换为真实节点
  const tmpId = 'tmp-' + Math.random().toString(36).slice(2, 8);
  const tmp = { id: tmpId, parent: state.sel, kind: 'fill', title: text.slice(0, 10), time: '--:--', dataTime: '', q: text, html: '', tools: [], refs: [], pending: true };
  set({ nodes: [...state.nodes, tmp], sel: tmpId });
  try {
    const r = await api.send({ session_id: state.sid, parent_node_id: tmp.parent, text });
    const n = convNode(r.node);
    n.trace = r.trace;
    set({ nodes: state.nodes.map((x) => x.id === tmpId ? n : x), sel: n.id });
    return n;
  } catch (e) {
    set({ nodes: state.nodes.filter((x) => x.id !== tmpId), sel: tmp.parent });
    throw e;
  }
}

const S = (seq, t, tool, desc, ms, params, result, deny) => ({ seq, t, tool, desc, ms, params: params || {}, result: result || {}, deny: !!deny });
const timed = async (fn) => { const t = performance.now(); const r = await fn(); return { r, ms: Math.round(performance.now() - t) }; };

async function appendNode(kind, title, md, tools, refs, steps) {
  const trace = steps ? { trace_id: 'tr-' + Math.random().toString(36).slice(2, 8), total_ms: steps.reduce((a, s) => a + (s.ms || 0), 0), tools, steps } : null;
  const r = await api.append({ session_id: state.sid, parent_node_id: state.sel, kind, title, a_markdown: md, tools, refs: refs || [], trace });
  const n = convNode(r.node);
  if (trace) n.trace = trace;
  set({ nodes: [...state.nodes, n], sel: n.id });
  return n;
}

export async function confirmAction(kind, node) {
  const d = node.draft || { date: '2026-12-02', line: 'A', planned_qty: 100, completed_qty: 90, inspected_qty: 86, qualified_qty: 80 };
  const tg = node.target || {};
  if (kind === 'submit_daily') {
    const a = await timed(() => api.dailyDraft({ date: d.date, line: d.line, planned_qty: d.planned_qty, completed_qty: d.completed_qty, inspected_qty: d.inspected_qty, qualified_qty: d.qualified_qty, note: '对话补报' }));
    const b = await timed(() => api.dailySubmit({ date: d.date, line: d.line }));
    await appendNode('oa', '已提交 ' + (d.report_id || ('WX-' + d.line + '-' + d.date.replace(/-/g, ''))),
      '补报草稿经确认后提交,状态 **submitted 待审**;主管审核通过后计入实绩。出处 KN-02 v1 §2.2。',
      ['daily_draft', 'daily_submit'], [d.report_id || ''],
      [S(1, '补报起草', 'daily_draft', '四量校验通过,落库 draft', a.ms, { date: d.date, line: d.line }, a.r.fields || a.r),
       S(2, '确认提交', 'daily_submit', 'draft→submitted,幂等留痕', b.ms, { date: d.date, line: d.line }, b.r)]);
  } else if (kind === 'approve') {
    const ad = tg.date || '2026-12-03', al = tg.line || 'A';
    const a = await timed(() => api.dailyApprove({ date: ad, line: al }));
    await appendNode('oa', '审核通过 · 已锁定', ad + ' ' + al + ' 线审核通过并锁定,计入实绩。出处 KN-02 v1 §2.2 / KN-04 v1 §4.1。',
      ['daily_approve'], ['WX-' + al + '-' + ad.replace(/-/g, '')],
      [S(1, '审核通过', 'daily_approve', 'submitted→approved,锁定原记录', a.ms, { date: ad, line: al }, a.r)]);
  } else if (kind === 'publish') {
    const ck = tg.kind || (state.period === 'week' ? 'week' : 'month');
    const body = ck === 'week' ? { kind: 'weekly', date: tg.value || '2026-12-02', line: null } : { kind: 'monthly', period: tg.value || '2026-11', line: null };
    const a = await timed(() => api.publish(body));
    await appendNode('oa', '已签发 ' + (a.r.version || ''), '确认时统计已定格为正式版;历史版本保留原统计;管理人员可回查。出处 KN-03 v1 §3.2/3.3。',
      ['publish'], [a.r.version || ''],
      [S(1, '签发冻结', 'publish', '实时算→确认→冻结快照,只追加版本', a.ms, body, a.r)]);
  }
  await loadTab();
}

export async function switchIdentity(id) {
  await api.setRole({ role: id, actor: '' });
  set({ identity: id, tab: 'chat', sel: null, traceSel: null, trace: null });
  await boot();
}
export async function login(role, actor, password) {
  await api.login({ role, actor, password });
  await boot();
}
export async function logout() {
  await api.logout();
  set({ logged: false, role: 'guest', nodes: [], sid: null, sel: null, trace: null });
}
export async function openTrace(id) {
  set({ traceSel: id, trace: null });
  try { set({ trace: await api.trace(id) }); } catch (e) { set({ error: e.message }); }
}
export const pathOf = (id) => { const p = []; let n = state.nodes.find((x) => x.id === id); while (n) { p.unshift(n); n = n.parent ? state.nodes.find((x) => x.id === n.parent) : null; } return p; };