/* 对话视图：锚点追问 / 确认卡（提交·审核·退回·签发）/ 调用链抽屉。数字来自后端，前端不编造。 */
import { state, set, pathOf, send, confirmAction, openTrace, loadDaily, loadReport, loadPublications } from '../store.js';
import { esc, md2html, badge, tag, toast, openModal, closeModal, dataTime, KIND, KNAME } from '../ui.js';

function confirmPanel(n) {
  const c = n.confirm;
  if (c === 'submit_daily' && n.draft) {
    const d = n.draft;
    return `<div class="confirm"><div class="t">补报提交确认<small>写入前需人工确认 · 智能体无提交权</small></div>
      <div class="kv">
        <div><i>业务日期</i><b>${esc(d.date)}</b></div>
        <div><i>产线</i><b>${esc(d.line_id)}</b></div>
        <div><i>日报编号</i><b>${esc(d.report_id)}</b></div>
        <div><i>计划量</i><b>${esc(d.planned_qty)}</b></div>
        <div><i>完工量</i><b>${esc(d.completed_qty)}</b></div>
        <div><i>检验量</i><b>${esc(d.inspected_qty)}</b></div>
        <div><i>合格量</i><b>${esc(d.qualified_qty)}</b></div>
        <div><i>备注</i><b style="font-family:inherit">${esc(d.note || '—')}</b></div>
        <div><i>提交后状态</i><b style="font-family:inherit">待审核</b></div>
      </div>
      <div class="note">四量校验：合格 ≤ 检验 ≤ 完工，允许超产。出处 KN-02 v1 §2.2。</div>
      <div class="btnrow"><button class="btn primary" data-cf="submit_daily" data-n="${n.id}">确认提交</button><button class="btn" data-cancel="1">取消</button></div></div>`;
  }
  if (c === 'approve' && n.target) {
    const t = n.target;
    return `<div class="confirm"><div class="t">审核确认<small>通过后锁定并计入实绩</small></div>
      <div class="kv cols2"><div><i>业务日期</i><b>${esc(t.date)}</b></div><div><i>产线</i><b>${esc(t.line)}</b></div></div>
      <div class="note">仅「待审核」可通过；通过后锁定原记录。出处 KN-02 v1 §2.2 / KN-04 v1 §4.1。</div>
      <div class="btnrow"><button class="btn primary" data-cf="approve" data-n="${n.id}">确认审核通过</button><button class="btn" data-cancel="1">取消</button></div></div>`;
  }
  if (c === 'return_daily' && n.target) {
    const t = n.target;
    return `<div class="confirm"><div class="t">退回确认<small>退回必须填写理由</small></div>
      <div class="kv cols2"><div><i>业务日期</i><b>${esc(t.date)}</b></div><div><i>产线</i><b>${esc(t.line)}</b></div></div>
      <div class="note">退回后沿用原编号修订重提。出处 KN-02 v1 §2.2/2.3。</div>
      <div class="btnrow"><button class="btn danger" data-cf="return_daily" data-n="${n.id}">填写理由并退回…</button><button class="btn" data-cancel="1">取消</button></div></div>`;
  }
  if (c === 'publish' && n.target) {
    const t = n.target;
    return `<div class="confirm"><div class="t">发布确认 · ${t.kind === 'week' ? '周报' : '月报'}<small>确认时定格为正式版</small></div>
      <div class="kv cols2"><div><i>期间</i><b>${esc(t.value)}</b></div><div><i>类型</i><b style="font-family:inherit">${t.kind === 'week' ? '周报' : '月报'}</b></div></div>
      <div class="note">历史版本保留原统计，只追加。出处 KN-03 v1 §3.2/3.3。</div>
      <div class="btnrow"><button class="btn primary" data-cf="publish" data-n="${n.id}">确认签发</button><button class="btn" data-cancel="1">取消</button></div></div>`;
  }
  return '';
}

export function chatView() {
  const path = pathOf(state.sel);
  const seg = (n) => `<a data-anchor="${n.id}" title="${esc(n.title)}">${esc(n.title.length > 14 ? n.title.slice(0, 14) + '…' : n.title)}</a>`;
  const sep = ' › ';
  const crumb = path.length <= 3 ? path.map(seg).join(sep)
    : seg(path[0]) + sep + `<button class="ell" id="pell">… 中间 ${path.length - 3} 节</button>` + sep + path.slice(-2).map(seg).join(sep);
  let h = `<div class="chatlayout"><div class="chatcol"><div class="chead">当前身份 <b>${esc(state.label || state.identity)}</b> · 追问挂在选中节点下，消息只追加、血缘不改写
    <div class="crumb" id="crumb">锚点路径：${crumb || '（空）'}</div></div><div class="msgs" id="msgs">`;
  for (const n of path) {
    if (n.q) h += `<div class="node"><div class="nhead"><span class="who">${esc(state.label || state.identity)}</span><span class="tm">${n.time}</span><span class="kind">${KNAME[n.kind] || ''}</span></div><div class="qtext">${esc(n.q)}</div></div>`;
    if (n.pending) {
      h += `<div class="node"><div class="nhead"><span class="who">智能体</span></div><div class="abody"><div class="pending">正在按当前身份取数 / 检索，数字来自工具返回…</div></div></div>`;
      continue;
    }
    h += `<div class="node"><div class="nhead"><span class="who">智能体</span><span class="tm">${n.time}</span><span class="kind">${KNAME[n.kind] || ''}</span>${badge(n.badge)}</div>
      <div class="abody${n.reject ? ' reject' : ''}"><div class="t">${esc(n.title)}</div>${md2html(n.html)}${confirmPanel(n)}
      <div class="nfoot">${n.tools.map(tag).join('')}${n.traceId ? `<a data-tr="${n.id}">调用链</a>` : ''}<a data-gc="${n.id}">图上定位</a><span class="dt">${dataTime(n.dataTime)}</span></div>
      </div></div>`;
  }
  if (!path.length) h += `<div class="empty">输入第一个问题，从这里长出分支。</div>`;
  h += `</div><div class="inputbar"><div class="anchor">锚定节点：<b>${esc(path.length ? path[path.length - 1].title : '无')}</b>　追问将挂在它下面</div>
    <div class="inrow"><input id="cin" placeholder="接着这个节点追问…（回车发送）"><button class="btn primary" id="csend">发送</button></div></div></div>`;
  h += traceDrawer();
  h += `</div>`;
  return h;
}

export function traceDrawer() {
  const n = state.nodes.find((x) => x.id === state.traceSel);
  let inner = '';
  if (!state.trace) inner = `<div class="empty">加载中…</div>`;
  else inner = renderSteps(state.trace);
  return `<div class="drawer${state.drawer ? ' open' : ''}" id="drawer">
    <div class="dhead">调用链 · 执行记录<small>${esc(state.traceSel || '')}</small><button class="x" id="dclose">✕</button></div>
    ${state.trace ? `<div class="dsum">本次调用 <b>${state.trace.tools.length}</b> 个工具 · 总耗时 <b>${state.trace.total_ms}ms</b></div>` : ''}
    <div class="steps" id="dsteps">${inner}</div>
    <div class="dfoot">每步留痕（KN-04 v1 §4.1）· 拒绝场景同样返回链路并标红</div></div>`;
}

export function renderSteps(tr) {
  let h = '';
  (tr.steps || []).forEach((s, i) => {
    h += `<div class="step${s.deny ? ' deny' : ''}"><span class="num">${s.seq}</span>
      <div class="r1"><span class="st">${esc(s.t)}</span>${s.tool ? tag(s.tool) : ''}<span class="ms">${s.ms}ms</span></div>
      <div class="desc">${esc(s.desc)}</div>
      <details><summary>技术细节（参数 / 返回）</summary><pre>${esc(JSON.stringify({ params: s.params, result: s.result }, null, 1))}</pre></details></div>`;
  });
  return h || '<div class="empty">无步骤</div>';
}

async function afterConfirm() {
  await Promise.all([loadDaily().catch(() => {}), loadReport().catch(() => {}), loadPublications().catch(() => {})]);
}

function handleConfirm(kind, node, btn) {
  if (kind === 'return_daily') {
    const t = node.target || {};
    openModal(`<h4>退回 ${esc(t.date)} ${esc(t.line)} 线</h4>
      <div class="meta" style="margin-bottom:8px">理由必填，关联原日报；沿用原编号修订重提。出处 KN-02 v1 §2.2/2.3。</div>
      <textarea class="txt" id="rreason" placeholder="退回理由（必填，说明哪里不对、需要怎么改）"></textarea>
      <div class="btnrow" style="margin-top:14px"><button class="btn danger" id="rok">确认退回</button><button class="btn" id="rx">取消</button></div>`);
    document.getElementById('rx').onclick = closeModal;
    document.getElementById('rok').onclick = async () => {
      const reason = document.getElementById('rreason').value.trim();
      if (!reason) { toast('退回理由必填', true); return; }
      closeModal();
      try { await confirmAction('return_daily', node, { reason }); toast('已退回'); await afterConfirm(); set({}); }
      catch (e) { toast('办理被拒：' + e.message, true); }
    };
    return;
  }
  btn.disabled = true;
  confirmAction(kind, node).then(async () => { toast('办理完成'); await afterConfirm(); set({}); })
    .catch((e) => { toast('办理被拒：' + e.message, true); btn.disabled = false; });
}

export function bindChat(root) {
  root.querySelectorAll('[data-tr]').forEach((b) => b.onclick = () => openTrace(b.dataset.tr));
  root.querySelectorAll('[data-gc]').forEach((b) => b.onclick = () => set({ sel: b.dataset.gc, tab: 'graph' }));
  root.querySelectorAll('[data-anchor]').forEach((b) => b.onclick = () => set({ sel: b.dataset.anchor }));
  root.querySelectorAll('[data-cf]').forEach((b) => b.onclick = () => {
    const n = state.nodes.find((x) => x.id === b.dataset.n);
    if (n) handleConfirm(b.dataset.cf, n, b);
  });
  root.querySelectorAll('[data-cancel]').forEach((b) => b.onclick = () => toast('已取消，未写入'));
  const dc = root.querySelector('#dclose'); if (dc) dc.onclick = () => set({ drawer: false });
  const pe = root.querySelector('#pell');
  if (pe) pe.onclick = (e) => {
    e.stopPropagation();
    let pop = root.querySelector('.pathpop');
    if (pop) { pop.remove(); return; }
    pop = document.createElement('div'); pop.className = 'pathpop';
    pop.innerHTML = pathOf(state.sel).map((n) => `<div class="pi${n.id === state.sel ? ' cur' : ''}" data-id="${n.id}"><span class="dot" style="background:${KIND[n.kind]}"></span><span class="t">${esc(n.title)}</span><span class="tm">${n.time}</span></div>`).join('');
    pop.querySelectorAll('.pi').forEach((el) => el.onclick = () => { set({ sel: el.dataset.id }); });
    root.querySelector('#crumb').appendChild(pop);
  };
  const sendIt = async () => {
    const ci = root.querySelector('#cin'); const q = ci.value.trim(); if (!q) return;
    ci.value = '';
    try { await send(q); const m = root.querySelector('#msgs'); if (m) m.scrollTop = m.scrollHeight; }
    catch (e) { toast('发送失败：' + e.message, true); }
  };
  const cs = root.querySelector('#csend'); if (cs) cs.onclick = sendIt;
  const ci = root.querySelector('#cin'); if (ci) ci.addEventListener('keydown', (e) => { if (e.key === 'Enter') sendIt(); });
  const msgs = root.querySelector('#msgs'); if (msgs) msgs.scrollTop = msgs.scrollHeight;
}