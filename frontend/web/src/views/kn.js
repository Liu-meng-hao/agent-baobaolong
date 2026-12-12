/* 制度视图：检索（policy_search）+ 清单（policy_list）+ 条款原文展开（policy_clause）。
   可见范围由服务端按身份收窄；停用版默认排除，可显式开启。 */
import { state, set, loadKn, searchKn } from '../store.js';
import { api } from '../api.js';
import { esc, toast, errbar } from '../ui.js';

const clauseCache = {};

function docOf(key) { const m = String(key).match(/^([^.]+?)(\(|\.|$)/); return m ? m[1] : key; }

function clauseRow(c, withScore) {
  const lead = c.audience === 'lead' ? '<span class="badge brand">仅主管</span>' : '';
  const dep = c.status === 'historical' ? '<span class="badge plain">已停用</span>' : '<span class="badge ok">现行</span>';
  return `<div class="kncl" data-key="${esc(c.key)}">
    <div><span class="no">${esc(c.key)}</span><span class="hd">${esc(c.heading || '')}</span> ${dep} ${lead}${withScore && c.score !== undefined ? ` <span class="faint small">相关度 ${c.score}</span>` : ''}</div>
    <div class="tx">${esc(c.cite || '')}</div>
    <details data-cl="${esc(c.key)}"><summary>展开原文</summary><pre class="cltext">加载中…</pre></details></div>`;
}

export function knView() {
  let h = `<div class="content"><div class="pagehead"><h1>制度知识库</h1><p>仅检索当前身份有权访问的现行制度；回答口径问题须注明条款出处。停用版默认不参与检索。</p></div>`;
  if (state.error) h += errbar(state.error, 'data-retry="1"');
  h += `<div class="knsearch"><input class="txt" id="knq" placeholder="检索口径 / 制度关键词，如「计划完成率」「退回」「发布版本」" value="${esc(state.knQuery)}"><button class="btn primary" id="knsearch">检索</button><button class="btn" id="knclear">清空</button>
    <label class="switch" style="margin-left:6px"><input type="checkbox" id="knhist" ${state.knHistorical ? 'checked' : ''}>含停用版</label></div>`;

  if (state.knResults) {
    const r = state.knResults;
    if (r.error) {
      h += `<div class="notice info">${esc(r.error)}${r.hint ? '　' + esc(r.hint) : ''}</div>`;
    } else {
      h += `<div class="panel pad kncard"><h3 style="font-size:14px;margin-bottom:8px">检索结果 · ${r.count} 条</h3>`;
      (r.clauses || []).forEach((c) => { h += clauseRow(c, true); });
      h += `</div>`;
    }
    return h + `</div>`;
  }

  const groups = {};
  state.kn.forEach((c) => { const k = docOf(c.key); (groups[k] = groups[k] || []).push(c); });
  const keys = Object.keys(groups);
  if (!keys.length) h += `<div class="panel"><div class="empty">加载中…</div></div>`;
  keys.forEach((k) => {
    const items = groups[k];
    const dep = items[0].status === 'historical';
    h += `<div class="panel pad kncard${dep ? ' dep' : ''}"><h3 style="font-size:14.5px;margin-bottom:6px">${esc(k)} <span class="faint small">${items.length} 条</span></h3>`;
    items.forEach((c) => { h += clauseRow(c, false); });
    h += `</div>`;
  });
  return h + `</div>`;
}

async function expandClause(key, pre) {
  if (clauseCache[key]) { pre.textContent = clauseCache[key]; return; }
  try {
    const c = await api.policyClause(key);
    const text = `${c.cite}\n\n${c.text}`;
    clauseCache[key] = text;
    pre.textContent = text;
  } catch (e) { pre.textContent = '无法加载：' + e.message; }
}

export function bindKn(root) {
  root.querySelectorAll('[data-retry]').forEach((b) => b.onclick = () => loadKn());
  const q = root.querySelector('#knq');
  const doSearch = () => searchKn(q ? q.value : '');
  const sb = root.querySelector('#knsearch'); if (sb) sb.onclick = doSearch;
  if (q) q.addEventListener('keydown', (e) => { if (e.key === 'Enter') doSearch(); });
  const cl = root.querySelector('#knclear'); if (cl) cl.onclick = () => { if (q) q.value = ''; searchKn(''); };
  const hist = root.querySelector('#knhist'); if (hist) hist.onchange = () => { state.knHistorical = hist.checked; loadKn(); };
  root.querySelectorAll('details[data-cl]').forEach((d) => {
    d.addEventListener('toggle', () => {
      if (d.open) { const pre = d.querySelector('.cltext'); expandClause(d.dataset.cl, pre); }
    });
  });
}