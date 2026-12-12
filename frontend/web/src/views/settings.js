/* 设置：账号与身份 / 模型槽位 / 自定义端点 / 业务时钟 / Agent 开关 / 权限矩阵 / 追踪。
   时钟与 Agent 开关仅主管可改（服务端把关）；模型切换所有登录用户可用。 */
import { state, set, loadSettings, switchIdentity, logout, isSup } from '../store.js';
import { api } from '../api.js';
import { esc, tag, toast, errbar } from '../ui.js';

export function settingsView() {
  const S = state.settings || {};
  const si = S.session || {}, mo = S.models || { models: [], selected: null }, cl = S.clock || {}, ro = S.roles || { roles: [] }, ac = S.ac || {}, mc = S.mc || {};
  const sup = isSup();
  let h = `<div class="content"><div class="pagehead"><h1>设置</h1><p>账号身份、模型接入、演示时钟与权限矩阵。${sup ? '' : '当前身份非主管：时钟与 Agent 开关只读。'}</p></div>`;
  if (state.error) h += errbar(state.error, 'data-retry="1"');
  if (!state.settings) return h + `<div class="panel"><div class="empty">加载中…</div></div></div>`;

  h += `<div class="panel pad setcard"><h3>账号与身份</h3>
    <div class="sub">当前：${esc(si.label || state.label)} · 角色 ${esc(si.role || state.identity)} · 领域包 ${esc(si.pack || '')} · 业务时点 ${esc((si.as_of || '').slice(0, 19).replace('T', ' '))}</div>
    <div class="scope-tags">${(si.scopes || []).map(tag).join('')}</div>
    <div class="setrow">${state.roles.map((r) => `<button class="btn sm${r.id === state.identity ? ' primary' : ''}" data-role="${esc(r.id)}">${esc(r.label)}</button>`).join('')}<span class="spacer"></span><button class="btn danger sm" id="logout2">退出登录</button></div></div>`;

  h += `<div class="panel pad setcard"><h3>模型槽位</h3>
    <div class="sub">主模型：${esc(mo.selected || '未配置')} · 只影响 Agent 车道推理；报表数字走语义层，不受模型影响。所有登录用户可切换。</div>
    <div class="setrow">${(mo.models || []).map((x) => `<button class="btn sm${x.id === mo.selected ? ' primary' : ''}" data-model="${esc(x.id)}" ${x.available ? '' : 'disabled'}>${esc(x.label || x.id)}${x.available ? '' : '（不可用）'}</button>`).join('') || '<span class="hint">无内置可用模型，可在下方自配端点。</span>'}</div></div>`;

  h += `<div class="panel pad setcard"><h3>自定义模型端点</h3>
    <div class="sub">OpenAI 兼容协议；保存后优先于 .env，落 var/llm_override.json 并留痕。当前：${esc(mc.base_url || '未配置')} / ${esc(mc.model || '—')} ${mc.has_key ? '（key 已存）' : '（无 key）'}</div>
    <div class="setrow"><input class="txt" id="mcurl" placeholder="base_url，如 https://api.deepseek.com/v1" value="${esc(mc.base_url || '')}"></div>
    <div class="setrow"><input class="txt" id="mcmodel" placeholder="model，如 deepseek-chat" value="${esc(mc.model || '')}"><input class="txt" id="mckey" type="password" placeholder="api_key（留空沿用已存）"></div>
    <div class="setrow"><button class="btn primary sm" id="mcsave">保存自定义模型</button></div></div>`;

  h += `<div class="panel pad setcard"><h3>业务时钟</h3>
    <div class="sub">现在：${esc(cl.now || '')} · 统计日 ${esc(cl.business_date || '')} · 推进只影响演示，不改源数据。时间唯一来源为业务时钟。</div>
    <div class="setrow"><button class="btn sm" data-adv="8" ${sup ? '' : 'disabled'}>+8 小时</button><button class="btn sm" data-adv="24" ${sup ? '' : 'disabled'}>+1 天</button>
      <input class="txt" type="datetime-local" id="clockinp" style="width:auto" ${sup ? '' : 'disabled'}><button class="btn sm" id="clockset" ${sup ? '' : 'disabled'}>设定</button></div></div>`;

  h += `<div class="panel pad setcard"><h3>Agent 开关</h3>
    <div class="sub">关闭后追问只走确定性快车道；配置落 var/agent_config.json，仅主管可改。</div>
    <div class="setrow">${[['with_agent', '通用 Agent 兜底'], ['with_skills', '技能注入'], ['with_memory', '记忆注入']].map(([k, l]) => `<label class="switch"><input type="checkbox" data-ac="${k}" ${ac[k] ? 'checked' : ''} ${sup ? '' : 'disabled'}>${l}</label>`).join('')}</div></div>`;

  h += `<div class="panel pad setcard"><h3>权限矩阵（${esc(ro.pack || '')}）</h3>
    <div class="sub">权限三层都查：数据层 SQL 行过滤 · 工具层白名单 · 报表层 require。manager 不含 daily.read，原始日报在编译期被否决，非前端隐藏。</div>
    <table class="grid"><tr><th>身份</th><th>产线</th><th>scopes</th></tr>
    ${(ro.roles || []).map((r) => `<tr><td>${esc(r.label)}（${esc(r.id)}）</td><td>${esc(r.line || '—')}</td><td class="muted small">${r.scopes.map(esc).join(' ')}</td></tr>`).join('')}</table></div>`;

  h += `<div class="panel pad setcard"><h3>追踪与可视化</h3>
    <div class="sub">调用链本地落库，「调用链」页可查每步工具 / 参数 / 耗时；LangSmith 云追踪为可选（.env LANGSMITH_*），离线不影响本地链路。</div></div>`;
  return h + `</div>`;
}

export function bindSettings(root) {
  root.querySelectorAll('[data-retry]').forEach((b) => b.onclick = () => loadSettings());
  root.querySelectorAll('[data-role]').forEach((el) => el.onclick = () => switchIdentity(el.dataset.role));
  const lo = root.querySelector('#logout2'); if (lo) lo.onclick = () => logout();
  root.querySelectorAll('[data-model]').forEach((el) => el.onclick = async () => {
    try { await api.setModel(el.dataset.model); toast('主模型已切换'); loadSettings(); }
    catch (e) { toast('切换失败：' + e.message, true); }
  });
  const mcs = root.querySelector('#mcsave');
  if (mcs) mcs.onclick = async () => {
    const b = { base_url: document.getElementById('mcurl').value, model: document.getElementById('mcmodel').value, api_key: document.getElementById('mckey').value };
    try { await api.setModelCustom(b); toast('自定义模型已保存'); loadSettings(); }
    catch (e) { toast('保存失败：' + e.message, true); }
  };
  root.querySelectorAll('[data-adv]').forEach((el) => el.onclick = async () => {
    try { await api.setClock({ hours: parseFloat(el.dataset.adv) }); toast('时钟已推进'); loadSettings(); }
    catch (e) { toast('推进失败：' + e.message, true); }
  });
  const cs = root.querySelector('#clockset');
  if (cs) cs.onclick = async () => {
    const v = document.getElementById('clockinp').value;
    if (!v) { toast('先选时间', true); return; }
    try { await api.setClock({ when: v + ':00+08:00' }); toast('时钟已设定'); loadSettings(); }
    catch (e) { toast('设定失败：' + e.message, true); }
  };
  root.querySelectorAll('[data-ac]').forEach((el) => el.onchange = async () => {
    try { await api.setAgentCfg({ [el.dataset.ac]: el.checked }); toast('Agent 配置已保存'); loadSettings(); }
    catch (e) { toast('仅主管可改', true); loadSettings(); }
  });
}