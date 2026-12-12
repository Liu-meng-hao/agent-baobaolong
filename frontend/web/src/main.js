/* 入口：shell 渲染 + 路由 + 数据加载编排 + 订阅状态。零构建 ES modules，全真数据。 */
import { state, set, subscribe, boot, tabsFor, TABNAME, switchIdentity, logout, selectTab, loadDaily, loadReport, loadPublications, loadKn, loadAudit, loadSettings } from './store.js';
import { $, ICONS, esc } from './ui.js';
import { loginView, bindLogin } from './views/login.js';
import { chatView, bindChat } from './views/chat.js';
import { graphView, bindGraph, fit } from './views/graph.js';
import { traceView, bindTrace } from './views/trace.js';
import { dailyView, bindDaily } from './views/daily.js';
import { reportView, bindReport } from './views/report.js';
import { knView, bindKn } from './views/kn.js';
import { auditView, bindAudit } from './views/audit.js';
import { settingsView, bindSettings } from './views/settings.js';

const NAVGROUP = { chat: '', graph: '', trace: '', daily: '业务', report: '业务', kn: '业务', audit: '业务', settings: '系统' };
const DATA_TABS = ['daily', 'report', 'kn', 'audit', 'settings'];
let loadedKey = null;

function navHtml() {
  const tabs = tabsFor();
  let h = '', lastGroup = null;
  tabs.forEach((k) => {
    const g = NAVGROUP[k];
    if (g && g !== lastGroup) { h += `<div class="navgroup">${g}</div>`; lastGroup = g; }
    if (!g && lastGroup !== null && lastGroup !== '') { /* top group */ }
    h += `<div class="nav${k === state.tab ? ' on' : ''}" data-tab="${k}">${ICONS[k] || ''}${TABNAME[k]}</div>`;
  });
  return h;
}

function renderShell() {
  const side = $('side'), top = $('top');
  if (!state.logged) { side.style.display = 'none'; top.style.display = 'none'; return; }
  side.style.display = ''; top.style.display = '';
  $('nav').innerHTML = navHtml();
  $('nav').querySelectorAll('[data-tab]').forEach((el) => el.onclick = () => { loadedKey = null; selectTab(el.dataset.tab); });
  $('sidefoot').innerHTML = `<b>${esc(state.label || state.identity)}</b>${esc(roleDesc())}`;
  $('ptitle').textContent = TABNAME[state.tab] || '';
  $('topmeta').innerHTML = `<span>业务时点 <b>${esc((state.clock.now || '').slice(0, 16).replace('T', ' '))}</b></span><span>数据截至 <b>${esc(state.dataTime || '—')}</b></span><span>数据版本 <b>${esc((state.dataVersion || '').slice(0, 8))}</b></span>`;
  $('useg').innerHTML = state.roles.map((r) => `<div data-id="${esc(r.id)}" class="${r.id === state.identity ? 'on' : ''}">${esc(r.label)}</div>`).join('');
  $('useg').querySelectorAll('[data-id]').forEach((el) => el.onclick = () => { loadedKey = null; switchIdentity(el.dataset.id); });
}
function roleDesc() {
  const r = state.roles.find((x) => x.id === state.identity);
  if (!r) return '';
  if (r.line) return `仅 ${r.line} 线 · 补报 / 公开制度`;
  if (r.scopes.includes('daily.audit')) return '两线审核 · 签发 · 主管制度';
  return '已发布正式版 · 公开制度';
}

function ensureData() {
  const t = state.tab;
  if (!DATA_TABS.includes(t)) return;
  const key = t + '|' + state.identity;
  if (loadedKey === key) return;
  loadedKey = key;
  if (t === 'daily') loadDaily();
  else if (t === 'report') { loadPublications(); if (state.scopes.includes('report.write')) loadReport(); }
  else if (t === 'kn') loadKn();
  else if (t === 'audit') loadAudit();
  else if (t === 'settings') loadSettings();
}

function render() {
  renderShell();
  const m = $('main');
  if (!state.logged) { m.innerHTML = loginView(); bindLogin(m); return; }
  const t = state.tab;
  if (t === 'chat') { m.innerHTML = chatView(); bindChat(m); }
  else if (t === 'graph') { m.innerHTML = graphView(); bindGraph(m); }
  else if (t === 'trace') { m.innerHTML = traceView(); bindTrace(m); }
  else if (t === 'daily') { m.innerHTML = dailyView(); bindDaily(m); }
  else if (t === 'report') { m.innerHTML = reportView(); bindReport(m); }
  else if (t === 'kn') { m.innerHTML = knView(); bindKn(m); }
  else if (t === 'audit') { m.innerHTML = auditView(); bindAudit(m); }
  else if (t === 'settings') { m.innerHTML = settingsView(); bindSettings(m); }
  ensureData();
}

subscribe(render);
$('logoutbtn').onclick = () => logout();
$('mask').addEventListener('click', (e) => { if (e.target.id === 'mask') $('mask').classList.remove('open'); });
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') { $('mask').classList.remove('open'); if (state.drawer) set({ drawer: false }); }
});
document.addEventListener('click', (e) => {
  const pop = document.querySelector('.pathpop');
  if (pop && !pop.contains(e.target) && !e.target.closest('#pell')) pop.remove();
});
window.addEventListener('resize', () => { if (state.tab === 'graph') fit(); });

/* 演示 / 录屏快捷入口：#as=<身份>&tab=<页签> 自动登录 */
const asM = location.hash.match(/as=([a-z_]+)/);
const tabM = location.hash.match(/tab=([a-z]+)/);
if (asM) {
  boot().then(() => {
    if (!state.logged) { set({ loginRole: asM[1] }); return login(asM[1], '', ''); }
  }).then(() => {
    if (state.logged && tabM && tabsFor().includes(tabM[1])) { loadedKey = null; selectTab(tabM[1]); }
  }).catch(() => {});
} else {
  boot();
}