/* 调用链独立页：左列本会话节点，右侧步骤详情。与对话抽屉共用 renderSteps。 */
import { state, set, openTrace } from '../store.js';
import { esc, badge, tag, dataTime, KIND } from '../ui.js';
import { renderSteps } from './chat.js';

export function traceView() {
  const withTrace = state.nodes.filter((n) => n.traceId);
  let h = `<div class="content wide"><div class="pagehead"><h1>调用链</h1><p>每次回答的工具调用、参数、返回与耗时；拒绝场景标红留痕。数字来自工具返回，模型不改数。</p></div>`;
  if (!withTrace.length) return h + `<div class="panel"><div class="empty">本会话暂无调用链。先在「对话」里提一个问题。</div></div></div>`;
  h += `<div class="tracelayout"><div class="panel trlist">`;
  withTrace.forEach((n) => {
    h += `<div class="tnode${n.id === state.traceSel ? ' sel' : ''}" data-ts="${n.id}"><span class="dot" style="background:${KIND[n.kind]}"></span><span class="t">${esc(n.title)}</span><span class="tm">${n.time}</span></div>`;
  });
  h += `</div><div class="panel pad" id="trmain">`;
  const n = state.nodes.find((x) => x.id === state.traceSel);
  if (!n) h += `<div class="empty">左选一个节点查看其调用链</div>`;
  else if (!state.trace) h += `<div class="empty">加载中…</div>`;
  else {
    const tr = state.trace;
    h += `<div style="display:flex;align-items:baseline;gap:10px;margin-bottom:6px"><b style="font-size:15px">${esc(n.title)}</b>${badge(n.badge)}<span class="faint small mono">${n.time} · ${dataTime(n.dataTime)}</span></div>
      <div class="muted small" style="margin-bottom:12px">本次调用 <b class="mono">${tr.tools.length}</b> 个工具 · 总耗时 <b class="mono">${tr.total_ms}ms</b>　${tr.tools.map(tag).join(' ')}</div>
      <div class="steps" style="padding:0">${renderSteps(tr)}</div>`;
  }
  h += `</div></div></div>`;
  return h;
}
export function bindTrace(root) {
  root.querySelectorAll('[data-ts]').forEach((el) => el.onclick = () => openTrace(el.dataset.ts));
}