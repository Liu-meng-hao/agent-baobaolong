/* 状态层：唯一数据源。视图只读 state；动作经此层调 API 后 emit。
   权限以服务端 scopes 为准（can()），前端不自行放大权限。缺失值保持 null，不补 0。 */
import { api } from './api.js';

export const TABNAME = {
  chat: '对话', graph: '对话图', trace: '调用链', daily: '日报',
  report: '报表中心', kn: '制度', audit: '办理记录', settings: '设置',
};

export const state = {
  logged: false, role: 'guest', label: '', scopes: [], identity: '', actor: '',
  roles: [],
  tab: 'chat',
  sid: null, sessions: [], nodes: [], sel: null,
  traceSel: null, trace: null, drawer: false,
  daily: [], dailyStatus: 'all', dailyLine: 'all', dailyQuery: '',
  report: { kind: 'week', weekDate: '', month: '', line: 'AB' },
  reportData: null, reportErr: null,
  publications: [], pubSel: null, pubPayload: null, compare: [],
  kn: [], knQuery: '', knResults: null, knHistorical: false,
  audit: [], auditFilter: 'all',
  settings: null,
  clock: { now: '', business_date: '' }, dataTime: '', dataVersion: '',
  loginRole: '', loginErr: null,
  error: null,
};

const subs = [];
export const subscribe = (f) => subs.push(f);
export const emit = () => subs.forEach((f) => f());
export const set = (p) => { Object.assign(state, p); emit(); };
export const can = (scope) => state.scopes.includes(scope);
export const isSup = () => can('daily.audit');
export const me = () => state.roles.find((r) => r.id === state.identity) || null;

export function tabsFor() {
  const t = ['chat', 'graph', 'trace'];
  if (can('daily.read')) t.push('daily');
  if (can('report.read')) t.push('report');
  if (can('policy.read')) t.push('kn');
  if (can('daily.audit')) t.push('audit');
  t.push('settings');
  return t;
}

export function convNode(n) {
  return {
    id: n.node_id, parent: n.parent_id, kind: n.kind || 'sys', title: n.title || '节点',
    time: (n.time || '').slice(11, 16) || '--:--',
    dataTime: n.data_time || '', q: n.q || null,
    refs: n.refs || [], draft: n.draft || null, target: n.target || null,
    confirm: n.confirm || null, badge: n.badge || null, partial: n.partial || null,
    html: n.a_markdown || '', tools: n.tools || [], traceId: n.trace_id || null,
    reject: n.kind === 'deny',
  };
}

export async function boot() {
  try {
    const roles = await api.roles().catch(() => ({ roles: [] }));
    const s = await api.session();
    if (s.role === 'guest') {
      set({ logged: false, role: 'guest', roles: roles.roles || [], loginRole: state.loginRole || (roles.roles[0] && roles.roles[0].id) || '', error: null });
      return;
    }
    const b = await api.bootstrap(s.role);
    const nodes = (b.tree.nodes || []).map(convNode);
    set({
      logged: true, role: s.role, identity: s.role, label: s.label, scopes: s.scopes || [],
      actor: '', roles: roles.roles || [],
      sid: b.tree.session_id, sessions: b.sessions || [], nodes,
      sel: nodes.length ? nodes[nodes.length - 1].id : null,
      clock: { now: s.as_of, business_date: s.stat_date },
      dataTime: s.data_time || '', dataVersion: s.data_version || '',
      report: { ...state.report, weekDate: s.stat_date || '', month: (s.stat_date || '').slice(0, 7) },
      error: null,
    });
  } catch (e) {
    set({ logged: false, error: '服务不可达：' + e.message });
  }
}

export async function login(role, actor, password) {
  await api.login({ role, actor, password });
  await boot();
}
export async function logout() {
  await api.logout().catch(() => {});
  set({ logged: false, role: 'guest', scopes: [], nodes: [], sid: null, sel: null, trace: null, drawer: false, settings: null });
}
export async function switchIdentity(id) {
  // 走与登录相同的鉴权路径（校验角色 / 署名 / 演示密码），失败回到登录页
  try {
    await api.login({ role: id, actor: '', password: '' });
  } catch (e) {
    set({ logged: false, loginRole: id, loginErr: e.message });
    return;
  }
  set({ tab: 'chat', sel: null, traceSel: null, trace: null, drawer: false, pubSel: null, pubPayload: null, compare: [] });
  await boot();
}

export function selectTab(tab) { set({ tab, error: null }); }

export async function selectSession(sid) {
  const t = await api.tree(sid);
  const nodes = (t.nodes || []).map(convNode);
  set({ sid, nodes, sel: nodes.length ? nodes[nodes.length - 1].id : null });
}
export async function newSession() {
  const c = await api.newSession(state.identity);
  const sid = c.items[0].session_id;
  await selectSession(sid);
  const s = await api.sessions(state.identity);
  set({ sessions: s.items || [] });
}

export const pathOf = (id) => {
  const p = []; let n = state.nodes.find((x) => x.id === id);
  while (n) { p.unshift(n); n = n.parent ? state.nodes.find((x) => x.id === n.parent) : null; }
  return p;
};

export async function send(text) {
  const tmpId = 'tmp-' + Math.random().toString(36).slice(2, 8);
  const parent = state.sel;
  const tmp = { id: tmpId, parent, kind: 'fill', title: text.slice(0, 12), time: '--:--', dataTime: '', q: text, html: '', tools: [], refs: [], pending: true };
  set({ nodes: [...state.nodes, tmp], sel: tmpId });
  try {
    const r = await api.send({ session_id: state.sid, parent_node_id: parent, text });
    const n = convNode(r.node);
    set({ nodes: state.nodes.map((x) => x.id === tmpId ? n : x), sel: n.id });
    return n;
  } catch (e) {
    set({ nodes: state.nodes.filter((x) => x.id !== tmpId), sel: parent });
    throw e;
  }
}

const S = (seq, t, tool, desc, ms, params, result, deny) =>
  ({ seq, t, tool, desc, ms: Math.round(ms * 10) / 10, params: params || {}, result: result || {}, deny: !!deny });
const timed = async (fn) => { const t = performance.now(); const r = await fn(); return { r, ms: performance.now() - t }; };

async function appendNode(kind, title, md, tools, refs, steps) {
  const trace = steps ? {
    trace_id: 'tr-' + Math.random().toString(36).slice(2, 8),
    total_ms: Math.round(steps.reduce((a, s) => a + (s.ms || 0), 0) * 10) / 10,
    tools, steps,
  } : null;
  const r = await api.append({
    session_id: state.sid, parent_node_id: state.sel, kind, title,
    a_markdown: md, tools, refs: refs || [], trace,
  });
  const n = convNode(r.node);
  set({ nodes: [...state.nodes, n], sel: n.id });
  return n;
}

/* 确认闭环：数字一律来自后端草稿/回执，前端不编造。 */
export async function confirmAction(kind, node, extra) {
  if (kind === 'submit_daily') {
    const d = node.draft;
    if (!d) throw new Error('缺少草稿数据，无法提交');
    const b = await timed(() => api.dailySubmit({ date: d.date, line: d.line_id }));
    await appendNode('oa', '已提交 ' + d.report_id,
      `补报草稿经确认后提交，状态 **待审核**；主管审核通过后计入实绩。出处 KN-02 v1 §2.2。`,
      ['daily_submit'], [d.report_id],
      [S(1, '确认提交', 'daily_submit', 'draft→submitted，幂等留痕；执行者是人的确认动作', b.ms, { date: d.date, line: d.line_id }, b.r)]);
  } else if (kind === 'approve') {
    const tg = node.target || {};
    const a = await timed(() => api.dailyApprove({ date: tg.date, line: tg.line }));
    await appendNode('oa', '审核通过 · 已锁定',
      `${tg.date} ${tg.line} 线审核通过并锁定，计入实绩。出处 KN-02 v1 §2.2 / KN-04 v1 §4.1。`,
      ['daily_approve'], [a.r.report_id || ''],
      [S(1, '审核通过', 'daily_approve', 'submitted→approved，锁定原记录', a.ms, { date: tg.date, line: tg.line }, a.r)]);
  } else if (kind === 'return_daily') {
    const tg = node.target || {};
    const reason = (extra && extra.reason) || '';
    const a = await timed(() => api.dailyReturn({ date: tg.date, line: tg.line, reason }));
    await appendNode('oa', '已退回 ' + (a.r.report_id || ''),
      `${tg.date} ${tg.line} 线已退回，理由：${reason}。沿用原编号修订重提。出处 KN-02 v1 §2.2/2.3。`,
      ['daily_return'], [a.r.report_id || ''],
      [S(1, '退回', 'daily_return', 'submitted→returned，必须填理由', a.ms, { date: tg.date, line: tg.line, reason }, a.r)]);
  } else if (kind === 'publish') {
    const tg = node.target || {};
    const ck = tg.kind || 'week';
    const body = ck === 'week'
      ? { kind: 'weekly', date: tg.value, line: null }
      : { kind: 'monthly', period: tg.value, line: null };
    const a = await timed(() => api.publish(body));
    await appendNode('oa', '已签发 v' + a.r.version,
      `确认时统计已定格为正式版 v${a.r.version}；历史版本保留原统计，管理人员可回查。出处 KN-03 v1 §3.2/3.3。`,
      ['publish'], [String(a.r.version)],
      [S(1, '签发冻结', 'publish', '实时算→确认→冻结快照，只追加版本', a.ms, body, a.r)]);
  }
}

export async function openTrace(id) {
  set({ traceSel: id, trace: null, drawer: true });
  try { set({ trace: await api.trace(id) }); }
  catch (e) { set({ error: e.message }); }
}
export const closeDrawer = () => set({ drawer: false });

/* ---------- 数据加载 ---------- */
export async function loadDaily() {
  try {
    const d = await api.daily({ status: state.dailyStatus === 'all' ? '' : state.dailyStatus });
    set({ daily: d.items || [], error: null });
  } catch (e) { set({ error: e.message }); }
}

export async function loadReport() {
  const r = state.report;
  const line = can('daily.write') && me() && me().line ? null : (r.line === 'AB' ? null : r.line);
  const body = r.kind === 'week'
    ? { kind: 'weekly', date: r.weekDate, line, detail_limit: 50 }
    : { kind: 'monthly', period: r.month, line, detail_limit: 50 };
  try {
    const rep = await api.report(body);
    set({ reportData: rep, reportErr: null });
  } catch (e) {
    set({ reportData: null, reportErr: e });
  }
}

export async function loadPublications() {
  try {
    const p = await api.publications();
    set({ publications: p.items || [] });
  } catch (e) { set({ error: e.message }); }
}
export async function loadPublication(row) {
  set({ pubSel: row, pubPayload: null });
  try {
    const p = await api.publication(row.kind, row.period_key, row.version);
    set({ pubPayload: p });
  } catch (e) { set({ error: e.message }); }
}

export async function loadKn() {
  try {
    const p = await api.policyList(state.knHistorical);
    set({ kn: p.items || [], error: null });
  } catch (e) { set({ error: e.message }); }
}
export async function searchKn(query) {
  set({ knQuery: query });
  if (!query.trim()) { set({ knResults: null }); return; }
  try {
    const r = await api.policySearch({ query, top_k: 8 });
    set({ knResults: r });
  } catch (e) { set({ knResults: { error: e.message } }); }
}

export async function loadAudit() {
  try {
    const p = await api.audit(150);
    set({ audit: p.items || [], error: null });
  } catch (e) { set({ error: e.message }); }
}

export async function loadSettings() {
  try {
    const [si, mo, cl, ro, ac, mc] = await Promise.all([
      api.session(), api.models(), api.clock(), api.roles(), api.agentCfg(), api.modelCustom(),
    ]);
    set({ settings: { session: si, models: mo, clock: cl, roles: ro, ac, mc }, error: null });
  } catch (e) { set({ error: e.message }); }
}

/* 报表指标取值：保留 null（缺失就是缺失） */
export function metricOf(rep, id) {
  for (const s of rep.sections || []) for (const m of s.metrics || []) if (m.metric_id === id) return m;
  return null;
}
export const valOf = (rep, id) => { const m = metricOf(rep, id); return m ? m.value : null; };