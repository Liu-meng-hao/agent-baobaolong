/* 登录 gate：身份来自 /api/roles（动态），署名按 needs_actor，演示密码若配置则校验。 */
import { state, set, login } from '../store.js';
import { esc, errbar } from '../ui.js';

const DESC = {
  daily: '本线日报 / 补报',
  audit: '两线审核 / 签发',
  report: '报表查询 / 签发',
  policy: '制度查阅',
};
function roleDesc(r) {
  const parts = [];
  if (r.line) parts.push(`仅 ${r.line} 线`);
  if (r.scopes.includes('daily.write')) parts.push('补报');
  if (r.scopes.includes('daily.audit')) parts.push('审核 / 退回');
  if (r.scopes.includes('report.write')) parts.push('签发');
  if (r.scopes.includes('report.read')) parts.push('报表');
  if (r.scopes.includes('policy.read.lead')) parts.push('主管制度');
  return parts.join(' · ') || '只读';
}

export function loginView() {
  const roles = state.roles.length ? state.roles : [];
  let h = `<div class="loginwrap"><div class="logincard">
    <h1>万新电气 · 生产运营智能体</h1>
    <div class="sub">选择身份登录。权限在服务端编译期生效，越权不生效且留痕；受限信息不进入该身份上下文。</div>`;
  if (state.loginErr) h += errbar(state.loginErr);
  if (state.error) h += errbar(state.error);
  if (!roles.length) {
    h += `<div class="empty">无法获取身份列表，请确认后端服务已启动。</div>`;
  } else {
    h += `<div class="idgrid">${roles.map((r) => `<div class="idcard${state.loginRole === r.id ? ' on' : ''}" data-lr="${esc(r.id)}"><div class="t">${esc(r.label)}</div><div class="d">${esc(roleDesc(r))}</div></div>`).join('')}</div>`;
    const sel = roles.find((r) => r.id === state.loginRole);
    if (sel && sel.needs_actor) h += `<label class="lbl">署名（该身份必填）</label><input class="txt" id="lactor" placeholder="如：刘洋">`;
    h += `<label class="lbl">演示密码（未配置可留空）</label><input class="txt" id="lpw" type="password" placeholder="留空">
      <div class="btnrow" style="margin-top:18px"><button class="btn primary" id="lgo" style="flex:1">进入系统</button></div>`;
  }
  h += `<div class="hint" style="margin-top:14px">竞赛仿真身份，无需真实账号。登录后右上角可切换身份。</div></div></div>`;
  return h;
}

export function bindLogin(root) {
  root.querySelectorAll('[data-lr]').forEach((el) => el.onclick = () => set({ loginRole: el.dataset.lr, loginErr: null }));
  const go = root.querySelector('#lgo');
  if (go) go.onclick = async () => {
    const role = state.loginRole || (state.roles[0] && state.roles[0].id);
    if (!role) return;
    const actor = (root.querySelector('#lactor') || {}).value || '';
    const pw = (root.querySelector('#lpw') || {}).value || '';
    go.disabled = true;
    try { await login(role, actor, pw); }
    catch (e) { set({ loginErr: e.message }); }
    go.disabled = false;
  };
}