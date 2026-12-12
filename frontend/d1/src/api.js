/* API 层:唯一与后端通信处。错误统一抛出 {status, body},视图层决定呈现。 */
const BASE = '/api';

export async function j(path, opt = {}) {
  const r = await fetch(BASE + path, {
    headers: { 'Content-Type': 'application/json' },
    ...opt,
  });
  if (!r.ok) {
    let body;
    try { body = await r.json(); } catch { body = { error: String(r.status) }; }
    const err = new Error(body.error || body.detail || `HTTP ${r.status}`);
    err.status = r.status;
    err.body = body;
    throw err;
  }
  return r.json();
}

const post = (b) => ({ method: 'POST', body: JSON.stringify(b) });

export const api = {
  session: () => j('/session'),
  login: (b) => j('/auth/login', post(b)),
  logout: () => j('/auth/logout', post({})),
  setRole: (b) => j('/session/role', post(b)),
  roles: () => j('/roles'),
  sessions: (id) => j('/chat/sessions?identity=' + encodeURIComponent(id)),
  bootstrap: (id) => j('/chat/bootstrap?identity=' + encodeURIComponent(id)),
  newSession: (id) => j('/chat/sessions?identity=' + encodeURIComponent(id) + '&new=1'),
  tree: (sid) => j('/chat/tree?session_id=' + encodeURIComponent(sid)),
  send: (b) => j('/chat/send', post(b)),
  append: (b) => j('/chat/append', post(b)),
  trace: (id) => j('/traces/' + encodeURIComponent(id)),
  daily: () => j('/daily?limit=60'),
  dailyDraft: (b) => j('/daily/draft', post(b)),
  dailySubmit: (b) => j('/daily/submit', post(b)),
  dailyApprove: (b) => j('/daily/approve', post(b)),
  dailyReturn: (b) => j('/daily/return', post(b)),
  report: (b) => j('/report', post(b)),
  publications: (k) => j('/publications?limit=20' + (k ? '&kind=' + k : '')),
  publish: (b) => j('/publish', post(b)),
  policyList: () => j('/policy/list'),
  policySearch: (b) => j('/policy/search', post(b)),
  audit: (n) => j('/audit?limit=' + n),
  models: () => j('/models?discover=false'),
  setModel: (id) => j('/model', post({ model_id: id })),
  modelCustom: () => j('/model/custom'),
  setModelCustom: (b) => j('/model/custom', post(b)),
  clock: () => j('/clock'),
  setClock: (b) => j('/clock', post(b)),
  agentCfg: () => j('/agent/config'),
  setAgentCfg: (b) => j('/agent/config', post(b)),
};