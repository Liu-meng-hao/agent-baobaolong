/* 入口:路由 + shell 渲染 + 订阅状态。无 mock,全真数据。 */
import { state, set, subscribe, boot, loadTab, tabsFor, TABNAME, IDS, switchIdentity, logout, login } from './store.js';
import { $, toast } from './ui.js';
import { chatView, bindChat, graphView, bindGraph, traceView, bindTrace, fit } from './views/chat.js';
import { dailyView, reportView, oaView, knView, bindData } from './views/data.js';
import { loginView, bindLogin, settingsView, bindSettings } from './views/admin.js';

const DATA_TABS = ['daily', 'report', 'oa', 'kn', 'settings'];

function renderShell() {
  const tabs = $('tabs');
  const useg = $('useg');
  const lo = $('logoutbtn');
  if (!state.logged) {
    tabs.innerHTML = ''; useg.innerHTML = ''; lo.style.display = 'none';
    $('cutoff').textContent = '';
    return;
  }
  tabs.innerHTML = tabsFor().map((k) => `<div data-tab="${k}" class="${k === state.tab ? 'on' : ''}">${TABNAME[k]}</div>`).join('');
  tabs.querySelectorAll('[data-tab]').forEach((el) => el.onclick = () => set({ tab: el.dataset.tab, loadedKey: null }));
  useg.innerHTML = IDS.map((i) => `<div data-id="${i.id}" class="${i.id === state.identity ? 'on' : ''}">${i.name}</div>`).join('');
  useg.querySelectorAll('[data-id]').forEach((el) => el.onclick = () => switchIdentity(el.dataset.id));
  lo.style.display = '';
  const cl = state.settings && state.settings.clock;
  $('cutoff').textContent = cl ? `业务时点 ${(cl.now || '').slice(0, 16)}` : '统计截止 2026-12-06';
}

function render() {
  document.body.className = 'tab-' + state.tab;
  renderShell();
  const m = $('main');
  if (!state.logged) {
    m.innerHTML = loginView();
    bindLogin(m);
    return;
  }
  const t = state.tab;
  if (t === 'chat') { m.innerHTML = chatView(); bindChat(m); }
  else if (t === 'graph') { m.innerHTML = graphView(); bindGraph(m); }
  else if (t === 'trace') { m.innerHTML = traceView(); bindTrace(m); }
  else if (t === 'daily') { m.innerHTML = dailyView(); bindData(m); }
  else if (t === 'report') { m.innerHTML = reportView(); bindData(m); }
  else if (t === 'oa') { m.innerHTML = oaView(); bindData(m); }
  else if (t === 'kn') { m.innerHTML = knView(); bindData(m); }
  else if (t === 'settings') { m.innerHTML = settingsView(); bindSettings(m); }
  if (DATA_TABS.includes(t)) {
    const key = [t, state.identity, state.period, state.scope].join('|');
    if (state.loadedKey !== key) {
      set({ loadedKey: key });
      loadTab();
    }
  }
}

subscribe(render);
$('logoutbtn').onclick = () => logout();
$('dclose').onclick = () => $('drawer').classList.remove('open');
window.addEventListener('resize', () => { if (state.tab === 'graph') fit(); });
document.addEventListener('click', (e) => {
  const pop = document.querySelector('.pathpop');
  if (pop && !pop.contains(e.target) && e.target.id !== 'pell') pop.remove();
});
/* 演示/录屏快捷入口:#as=<身份> 自动登录(等价于登录页选身份点进入) */
const m = location.hash.match(/as=([a-z_]+)/);
const mt = location.hash.match(/tab=([a-z]+)/);
if (m && IDS.some((i) => i.id === m[1])) {
  boot().then(() => { if (!state.logged) return login(m[1], '', ''); })
    .then(() => { if (mt && tabsFor().includes(mt[1])) set({ tab: mt[1], loadedKey: null }); });
} else {
  boot();
}