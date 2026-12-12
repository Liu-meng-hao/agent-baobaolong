/* API 层：唯一与后端通信处。同源 /api，错误统一抛 {status, body}。
   所有契约以后端真实路由为准（api/app.py + api/chat.py）。 */
const BASE = '/api';

export async function j(path, opt = {}) {
  const r = await fetch(BASE + path, {
    headers: { 'Content-Type': 'application/json' },
    credentials: 'same-origin',
    ...opt,
  });
  if (!r.ok) {
    let body;
    try { body = await r.json(); } catch { body = { error: `HTTP ${r.status}` }; }
    const err = new Error(body.error || body.detail || `HTTP ${r.status}`);
    err.status = r.status;
    err.body = body;
    throw err;
  }
  return r.json();
}

const post = (b) => ({ method: 'POST', body: JSON.stringify(b) });
const qs = (o) => Object.entries(o).filter(([, v]) => v !== undefined && v !== null && v !== '')
  .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`).join('&');

export const api = {
  // 会话 / 身份
  session: () => j('/session'),
  roles: () => j('/roles'),
  login: (b) => j('/auth/login', post(b)),
  logout: () => j('/auth/logout', post({})),
  setRole: (b) => j('/session/role', post(b)),

  // 对话会话树 / 追问 / 调用链
  bootstrap: (identity) => j('/chat/bootstrap?identity=' + encodeURIComponent(identity || '')),
  sessions: (identity) => j('/chat/sessions?identity=' + encodeURIComponent(identity || '')),
  newSession: (identity) => j('/chat/sessions?identity=' + encodeURIComponent(identity || '') + '&new=1'),
  tree: (sid) => j('/chat/tree?session_id=' + encodeURIComponent(sid)),
  send: (b) => j('/chat/send', post(b)),
  append: (b) => j('/chat/append', post(b)),
  trace: (id) => j('/traces/' + encodeURIComponent(id)),

  // 日报状态机
  daily: (o = {}) => j('/daily?' + qs({ limit: 300, include_source: 1, ...o })),
  dailyGet: (date, line) => j(`/daily/${encodeURIComponent(date)}/${encodeURIComponent(line)}`),
  dailyDraft: (b) => j('/daily/draft', post(b)),
  dailyRevise: (b) => j('/daily/revise', post(b)),
  dailySubmit: (b) => j('/daily/submit', post(b)),
  dailyApprove: (b) => j('/daily/approve', post(b)),
  dailyReturn: (b) => j('/daily/return', post(b)),

  // 报表 / 发布
  report: (b) => j('/report', post(b)),
  publish: (b) => j('/publish', post(b)),
  publications: (o = {}) => j('/publications?' + qs({ limit: 50, ...o })),
  publication: (kind, periodKey, version) =>
    j('/publication?' + qs({ kind, period_key: periodKey, version })),

  // 制度
  policyList: (includeHistorical) => j('/policy/list' + (includeHistorical ? '?include_historical=1' : '')),
  policySearch: (b) => j('/policy/search', post(b)),
  policyClause: (key) => j('/policy/clause?key=' + encodeURIComponent(key)),

  // 办理留痕
  audit: (limit = 100) => j('/audit?limit=' + limit),

  // 模型 / 时钟 / Agent 配置
  models: () => j('/models?discover=false'),
  setModel: (id) => j('/model', post({ model_id: id })),
  modelCustom: () => j('/model/custom'),
  setModelCustom: (b) => j('/model/custom', post(b)),
  clock: () => j('/clock'),
  setClock: (b) => j('/clock', post(b)),
  agentCfg: () => j('/agent/config'),
  setAgentCfg: (b) => j('/agent/config', post(b)),
};