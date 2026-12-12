/* 视图:登录 gate / 设置(账号·模型·时钟·Agent开关·权限矩阵·追踪) */
import { state, set, login, logout, switchIdentity, IDS, isSup, loadTab } from '../store.js';
import { $, esc, tag, toast, errbar } from '../ui.js';
import { api } from '../api.js';

export function loginView() {
  let h = `<div class="loginwrap"><div class="logincard"><h1>万新电气 · 生产运营智能体</h1><div class="sub">选择演示身份登录(题面约定:无需真实密码;若配置了演示密码则校验)。权限在编译期生效,越权不生效且留痕。</div>`;
  if (state.error) h += errbar(state.error);
  h += `<div class="idgrid">${IDS.map((i) => `<div class="idcard${state.loginRole === i.id ? ' on' : ''}" data-lr="${i.id}"><div class="t">${i.name}</div><div class="d">${i.desc}</div></div>`).join('')}</div>
  <input class="logininput" id="lactor" placeholder="署名(需署名的身份必填,如:刘洋)">
  <input class="logininput" id="lpw" type="password" placeholder="演示密码(未配置可留空)">
  <div class="row"><button class="pill" id="lgo" style="width:100%;justify-content:center">进入系统</button></div>
  <div class="meta" style="margin-top:10px">登录后右上角可切换身份;退出回到本页。</div></div></div>`;
  return h;
}
export function bindLogin(root) {
  root.querySelectorAll('[data-lr]').forEach((el) => el.onclick = () => set({ loginRole: el.dataset.lr }));
  const go = root.querySelector('#lgo');
  if (go) go.onclick = async () => {
    go.disabled = true;
    try { await login(state.loginRole, (root.querySelector('#lactor') || {}).value || '', (root.querySelector('#lpw') || {}).value || ''); }
    catch (e) { toast('登录失败:' + e.message); set({ error: e.message }); }
    go.disabled = false;
  };
}

export function settingsView() {
  const S = state.settings || {};
  const si = S.session || {}, mo = S.models || { models: [], selected: null }, cl = S.clock || {}, ro = S.roles || { roles: [] }, ac = S.ac || {};
  const sup = isSup();
  let h = `<div class="scope" style="margin-bottom:12px">当前身份 <b>${esc(state.label || state.identity)}</b> · 设置${sup ? '' : '(非主管:只读)'}</div>`;
  if (state.error) h += errbar(state.error, 'data-retry="1"');
  h += `<div class="card"><h3>账号与身份</h3><div class="meta">当前:${esc(si.label || state.label)} · 角色 ${esc(si.role || state.identity)} · 领域包 ${esc(si.pack || '')}</div><div class="row">${(si.scopes || []).map(tag).join('')}</div><div class="row">${IDS.map((i) => `<button class="ghost${i.id === state.identity ? ' tbtn' : ''}" data-role="${i.id}">${i.name}</button>`).join('')}</div><div class="row"><input id="actorinp" placeholder="署名(需署名的身份必填)" style="border:1px solid var(--line);border-radius:8px;padding:7px 10px;font-size:13px"><button class="pill" id="actorsave">保存身份</button><button class="ghost" id="logout2">退出登录</button></div></div>`;
  h += `<div class="card"><h3>模型槽位</h3><div class="meta">主模型:${esc(mo.selected || '未配置')} · 只影响 Agent 车道推理;报表数字走语义层,不受模型影响 · 所有登录用户可切换</div><div class="row">${(mo.models || []).map((x) => `<button class="ghost${x.id === mo.selected ? ' tbtn' : ''}" data-model="${esc(x.id)}" ${!x.available ? 'disabled' : ''}>${esc(x.label || x.id)}${x.available ? '' : '(不可用)'}</button>`).join('') || '<span class="meta">无内置可用模型;可在下方自配端点</span>'}</div></div>`;
  const mc = S.mc || {};
  h += `<div class="card"><h3>自定义模型端点</h3><div class="meta">OpenAI 兼容协议;保存后优先于 .env,落 var/llm_override.json 并留痕。当前:${esc(mc.base_url || '未配置')} / ${esc(mc.model || '—')} ${mc.has_key ? '(key 已存)' : '(无 key)'}</div><div class="row"><input id="mcurl" placeholder="base_url,如 https://api.deepseek.com/v1" value="${esc(mc.base_url || '')}" style="flex:2;border:1px solid var(--line);border-radius:8px;padding:7px 10px;font-size:13px"><input id="mcmodel" placeholder="model,如 deepseek-chat" value="${esc(mc.model || '')}" style="flex:1;border:1px solid var(--line);border-radius:8px;padding:7px 10px;font-size:13px"></div><div class="row"><input id="mckey" type="password" placeholder="api_key(留空沿用已存)" style="flex:2;border:1px solid var(--line);border-radius:8px;padding:7px 10px;font-size:13px"><button class="pill" id="mcsave">保存自定义模型</button></div></div>`;
  h += `<div class="card"><h3>业务时钟</h3><div class="meta">现在:${esc(cl.now || '')} · 统计日 ${esc(cl.business_date || '')} · 推进只影响演示,不改源数据</div><div class="row"><button class="ghost" data-adv="8" ${sup ? '' : 'disabled'}>+8h</button><button class="ghost" data-adv="24" ${sup ? '' : 'disabled'}>+1d</button><input id="clockinp" type="datetime-local" style="border:1px solid var(--line);border-radius:8px;padding:6px 10px;font-size:13px"><button class="pill" id="clockset" ${sup ? '' : 'disabled'}>设定</button></div></div>`;
  h += `<div class="card"><h3>Agent 开关</h3><div class="row">${[['with_agent', '通用Agent兜底'], ['with_skills', '技能注入'], ['with_memory', '记忆注入']].map(([k, l]) => `<label style="display:flex;gap:6px;align-items:center;font-size:13px"><input type="checkbox" data-ac="${k}" ${ac[k] ? 'checked' : ''} ${sup ? '' : 'disabled'}>${l}</label>`).join('')}</div><div class="meta">关闭后追问只走确定性快车道;配置落 var/agent_config.json,仅主管可改</div></div>`;
  h += `<div class="card"><h3>权限矩阵(${esc(ro.pack || '')})</h3><table><tr><th>身份</th><th>产线</th><th>scopes</th></tr>${(ro.roles || []).map((r) => `<tr><td>${esc(r.label)}(${esc(r.id)})</td><td>${esc(r.line || '—')}</td><td class="meta">${r.scopes.map(esc).join(' ')}</td></tr>`).join('')}</table><div class="meta" style="margin-top:6px">manager 不含 daily.read:原始日报在编译期被否决,非前端隐藏</div></div>`;
  h += `<div class="card"><h3>追踪与可视化</h3><div class="meta">调用链本地落库,「调用链」tab 可查每步工具/参数/耗时;LangSmith 云追踪为可选(.env LANGSMITH_*),离线不影响本地链路。</div></div>`;
  return h;
}
export function bindSettings(root) {
  root.querySelectorAll('[data-retry]').forEach((b) => b.onclick = () => loadTab());
  root.querySelectorAll('[data-role]').forEach((el) => el.onclick = () => switchIdentity(el.dataset.role));
  const as = root.querySelector('#actorsave');
  if (as) as.onclick = async () => {
    const v = (root.querySelector('#actorinp') || {}).value || '';
    try { await api.setRole({ role: state.identity, actor: v }); toast('身份已保存'); set({ loadedKey: null }); } catch (e) { toast('保存失败:' + e.message); }
  };
  const lo = root.querySelector('#logout2'); if (lo) lo.onclick = () => logout();
  root.querySelectorAll('[data-model]').forEach((el) => el.onclick = async () => {
    try { await api.setModel(el.dataset.model); toast('主模型已切换'); set({ loadedKey: null }); } catch (e) { toast('切换失败:' + e.message); }
  });
  const mcs = root.querySelector('#mcsave');
  if (mcs) mcs.onclick = async () => {
    const b = { base_url: (root.querySelector('#mcurl') || {}).value || '', model: (root.querySelector('#mcmodel') || {}).value || '', api_key: (root.querySelector('#mckey') || {}).value || '' };
    try { await api.setModelCustom(b); toast('自定义模型已保存'); set({ loadedKey: null }); } catch (e) { toast('保存失败:' + e.message); }
  };
  root.querySelectorAll('[data-adv]').forEach((el) => el.onclick = async () => {
    try { await api.setClock({ hours: parseFloat(el.dataset.adv) }); toast('时钟已推进'); set({ loadedKey: null }); } catch (e) { toast('推进失败:' + e.message); }
  });
  const cs = root.querySelector('#clockset');
  if (cs) cs.onclick = async () => {
    const v = (root.querySelector('#clockinp') || {}).value; if (!v) { toast('先选时间'); return; }
    try { await api.setClock({ when: v + ':00+08:00' }); toast('时钟已设定'); set({ loadedKey: null }); } catch (e) { toast('设定失败:' + e.message); }
  };
  root.querySelectorAll('[data-ac]').forEach((el) => el.onchange = async () => {
    try { await api.setAgentCfg({ [el.dataset.ac]: el.checked }); toast('Agent 配置已保存'); set({ loadedKey: null }); } catch (e) { toast('仅主管可改'); }
  });
}