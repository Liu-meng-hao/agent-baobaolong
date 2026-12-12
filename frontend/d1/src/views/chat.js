/* 视图:对话 / 对话图 / 调用链 */
import { state, set, pathOf, send, confirmAction, openTrace, loadTab, isSup } from '../store.js';
import { $, md2html, badge, tag, toast, esc, KIND, KNAME, errbar } from '../ui.js';
import { api } from '../api.js';

/* ---------- 对话 ---------- */
export function chatView() {
  const path = pathOf(state.sel);
  const seg = (n) => `<span class="seg" title="${esc(n.title)}">${esc(n.title)}</span>`;
  const sep = '<span class="sep">›</span>';
  const crumb = path.length <= 3 ? path.map(seg).join(sep)
    : seg(path[0]) + sep + `<button class="pathell" id="pell">… 中间 ${path.length - 3} 节</button>` + sep + path.slice(-2).map(seg).join(sep);
  let h = `<div class="chatcol"><div class="chead"><div class="scope">当前身份 <b>${esc(state.label || state.identity)}</b> · 锚点追问,新节点挂选中节点下</div><div class="crumb" id="crumb">锚点路径 ${crumb || '(空)'}</div></div><div class="msgs">`;
  if (state.error) h += errbar(state.error, 'data-retry="1"');
  for (const n of path) {
    if (n.q) h += `<div class="msg q"><div class="qb">${esc(n.q)}</div><div class="qm">${esc(state.label || state.identity)} · ${n.time}</div></div>`;
    h += `<div class="msg a${n.reject ? ' reject' : ''}"><div class="avatar">${n.reject ? '!' : '⚙'}</div><div class="ac"><div class="t">${esc(n.title)} ${badge(n.badge)}</div>${md2html(n.html)}
      <div class="row"><button class="ghost tbtn" data-tr="${n.id}">⛓ 调用链</button><button class="ghost" data-gc="${n.id}">🗺 图上定位</button>${n.tools.map(tag).join('')}<span class="meta">${n.dataTime}</span></div>
      ${n.confirm ? `<div class="row"><button class="pill" data-cf="${n.confirm}" data-n="${n.id}">确认${n.confirm === 'submit_daily' ? '提交' : n.confirm === 'approve' ? '审核通过' : '签发'}</button><button class="ghost" data-cancel="1">取消</button></div>` : ''}
    </div></div>`;
  }
  if (path.length && path[path.length - 1].pending) {
    h += `<div class="msg a"><div class="avatar">⚙</div><div class="ac"><div class="t">思考中…</div><div class="meta">正在按当前身份取数/检索,数字来自工具返回</div></div></div>`;
  }
  h += `</div><div class="inputbar"><div class="anchor">⚓ 锚定:${esc(path.length ? path[path.length - 1].title : '无')}</div><input id="cin" placeholder="接着这个节点追问…(回车发送)"><button class="pill" id="csend">发送</button></div></div>`;
  return h;
}

export function bindChat(root) {
  root.querySelectorAll('[data-tr]').forEach((b) => b.onclick = () => { set({ tab: 'trace' }); openTrace(b.dataset.tr); });
  root.querySelectorAll('[data-gc]').forEach((b) => b.onclick = () => { set({ sel: b.dataset.gc, tab: 'graph' }); });
  root.querySelectorAll('[data-cf]').forEach((b) => b.onclick = async () => {
    const n = state.nodes.find((x) => x.id === b.dataset.n);
    b.disabled = true;
    try { await confirmAction(b.dataset.cf, n); toast('办理完成'); } catch (e) { toast('办理被拒:' + e.message); }
    set({});
  });
  root.querySelectorAll('[data-cancel]').forEach((b) => b.onclick = () => toast('已取消,未写入'));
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
    try { await send(q); const m = root.querySelector('.msgs'); if (m) m.scrollTop = m.scrollHeight; } catch (e) { toast('发送失败:' + e.message); }
  };
  const cs = root.querySelector('#csend'); if (cs) cs.onclick = sendIt;
  const ci = root.querySelector('#cin'); if (ci) ci.addEventListener('keydown', (e) => { if (e.key === 'Enter') sendIt(); });
  const rt = root.querySelector('[data-retry]'); if (rt) rt.onclick = () => loadTab();
  const msgs = root.querySelector('.msgs'); if (msgs) msgs.scrollTop = msgs.scrollHeight;
}

/* ---------- 对话图 ---------- */
const NW = 176, NH = 54, GX = 216, GY = 74;
let view = { x: 20, y: 20, k: 1 };
let dragging = false, dragMoved = false, sx = 0, sy = 0;

function layout() {
  const kids = {};
  state.nodes.forEach((n) => { (kids[n.parent || '@'] = kids[n.parent || '@'] || []).push(n.id); });
  const pos = {}; let leaf = 0;
  (function walk(id) {
    const ks = kids[id] || [];
    if (!ks.length) pos[id] = { y: leaf++ };
    else { ks.forEach(walk); pos[id] = { y: (pos[ks[0]].y + pos[ks[ks.length - 1]].y) / 2 }; }
  })('@');
  state.nodes.forEach((n) => { let d = 0, p = n; while (p.parent) { d++; p = state.nodes.find((x) => x.id === p.parent); } pos[n.id].x = d; });
  return pos;
}
const matchF = (n) => state.filter === 'all' || n.kind === state.filter;

export function graphView() {
  return `<div class="graphwrap"><div class="ghead"><span class="ti">🗺 对话图 · ${state.nodes.length} 节点</span>
  <div class="lensseg"><div data-l="tree" class="${state.lens === 'tree' ? 'on' : ''}">血缘图</div><div data-l="group" class="${state.lens === 'group' ? 'on' : ''}">按域分组</div></div>
  <div class="fchips">${['all', 'fill', 'report', 'oa', 'kn', 'deny'].map((k) => `<button class="fchip${state.filter === k ? ' on' : ''}" data-f="${k}">${k === 'all' ? '全部' : `<i style="background:${KIND[k]}"></i>${KNAME[k]}`}</button>`).join('')}</div>
  <span class="sp"><button class="ghost tbtn" id="g2c">💬 就此节点对话</button><button class="ghost tbtn" id="g2t">⛓ 看调用链</button></span></div>
  <div class="mapbody" id="mapbody"><div class="mtools"><button id="fitbtn">⤢ 适应</button><button id="zin">＋</button><button id="zout">－</button></div>
  <svg id="msvg"><defs><marker id="arw" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L8,4 L0,8" fill="none" stroke="#d2d2d7" stroke-width="1.4"/></marker><marker id="arwOn" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L8,4 L0,8" fill="none" stroke="#0b57d0" stroke-width="1.6"/></marker></defs><g id="mg"></g></svg>
  <div class="mlist" id="mlist" style="display:none"></div>
  <div class="mlegend">${Object.keys(KNAME).map((k) => `<span><i style="background:${KIND[k]}"></i>${KNAME[k]}</span>`).join('')}</div></div>
  <div class="gfoot">点节点=选锚点;蓝边=当前路径;滚轮缩放/拖拽平移。分类只是视图,血缘与时间顺序永不改写。</div></div>`;
}

export function renderMap() {
  const svg = document.getElementById('msvg'); if (!svg) return;
  const list = document.getElementById('mlist');
  if (state.lens === 'group') {
    svg.style.display = 'none'; list.style.display = 'block'; list.innerHTML = '';
    ['fill', 'report', 'oa', 'kn', 'deny'].forEach((k) => {
      if (state.filter !== 'all' && state.filter !== k) return;
      const items = state.nodes.filter((n) => n.kind === k).sort((a, b) => a.time < b.time ? -1 : 1);
      if (!items.length) return;
      const h = document.createElement('div'); h.className = 'gsec';
      h.innerHTML = `<span class="dot" style="background:${KIND[k]}"></span>${KNAME[k]}<span class="ct">${items.length}</span>`;
      list.appendChild(h);
      items.forEach((n) => {
        const r = document.createElement('div'); r.className = 'tnode' + (n.id === state.sel ? ' sel' : '') + (matchF(n) ? '' : ' dim');
        r.innerHTML = `<span class="dot" style="background:${KIND[n.kind]}"></span><span class="t">${esc(n.title)}</span><span class="tm">${n.time}</span>`;
        r.onclick = () => set({ sel: n.id });
        list.appendChild(r);
      });
    });
    return;
  }
  svg.style.display = 'block'; list.style.display = 'none';
  const pos = layout(); const path = new Set(pathOf(state.sel).map((n) => n.id));
  let html = '';
  state.nodes.forEach((n) => {
    if (!n.parent) return;
    const a = pos[n.parent], b = pos[n.id];
    const x1 = a.x * GX + NW, y1 = a.y * GY + NH / 2, x2 = b.x * GX - 6, y2 = b.y * GY + NH / 2, mx = (x1 + x2) / 2;
    const on = path.has(n.id) && path.has(n.parent);
    html += `<path class="edge${on ? ' onpath' : ''}${matchF(n) ? '' : ' dim'}" marker-end="url(#${on ? 'arwOn' : 'arw'})" d="M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}"/>`;
  });
  state.nodes.forEach((n) => {
    const p = pos[n.id];
    html += `<g class="gnode${n.id === state.sel ? ' sel' : ''}${matchF(n) ? '' : ' dim'}" data-id="${n.id}" transform="translate(${p.x * GX},${p.y * GY})">
      <rect class="body" width="${NW}" height="${NH}" rx="12"/><rect x="0" y="10" width="3.5" height="${NH - 20}" rx="2" fill="${KIND[n.kind]}"/>
      <text x="17" y="23" font-size="13" font-weight="600" fill="#1d1d1f">${esc(n.title.length > 11 ? n.title.slice(0, 11) + '…' : n.title)}</text>
      <text x="17" y="41" font-size="11" fill="#6e6e73">${n.time} · ${KNAME[n.kind]}</text></g>`;
  });
  const g = document.getElementById('mg');
  g.innerHTML = html;
  g.querySelectorAll('.gnode').forEach((el) => el.addEventListener('click', () => { if (!dragMoved) set({ sel: el.dataset.id }); }));
  applyView();
}
function applyView() { const g = document.getElementById('mg'); if (g) g.setAttribute('transform', `translate(${view.x},${view.y}) scale(${view.k})`); }
export function fit() {
  const c = document.getElementById('mapbody'); if (!c || !state.nodes.length) return;
  const pos = layout();
  const maxX = Math.max(...state.nodes.map((n) => pos[n.id].x)) * GX + NW + 30;
  const maxY = Math.max(...state.nodes.map((n) => pos[n.id].y)) * GY + NH + 30;
  const k = Math.min((c.clientWidth - 24) / maxX, (c.clientHeight - 70) / maxY, 1.25);
  view = { k, x: (c.clientWidth - maxX * k) / 2, y: (c.clientHeight - maxY * k) / 2 + 6 };
  applyView();
}
export function bindGraph(root) {
  root.querySelectorAll('[data-l]').forEach((el) => el.onclick = () => set({ lens: el.dataset.l }));
  root.querySelectorAll('[data-f]').forEach((el) => el.onclick = () => set({ filter: el.dataset.f }));
  const g2c = root.querySelector('#g2c'); if (g2c) g2c.onclick = () => set({ tab: 'chat' });
  const g2t = root.querySelector('#g2t'); if (g2t) g2t.onclick = () => { set({ tab: 'trace' }); openTrace(state.sel); };
  const fb = root.querySelector('#fitbtn'); if (fb) fb.onclick = fit;
  const zi = root.querySelector('#zin'); if (zi) zi.onclick = () => { view.k = Math.min(2.5, view.k * 1.2); applyView(); };
  const zo = root.querySelector('#zout'); if (zo) zo.onclick = () => { view.k = Math.max(.3, view.k / 1.2); applyView(); };
  const svg = root.querySelector('#msvg');
  if (svg && !svg._bound) {
    svg._bound = true;
    svg.addEventListener('pointerdown', (e) => { dragging = true; dragMoved = false; sx = e.clientX; sy = e.clientY; svg.classList.add('drag'); });
    window.addEventListener('pointermove', (e) => { if (!dragging) return; const dx = e.clientX - sx, dy = e.clientY - sy; if (Math.abs(dx) + Math.abs(dy) > 4) dragMoved = true; view.x += dx; view.y += dy; sx = e.clientX; sy = e.clientY; applyView(); });
    window.addEventListener('pointerup', () => { dragging = false; svg.classList.remove('drag'); setTimeout(() => dragMoved = false, 0); });
    const mb = root.querySelector('#mapbody');
    mb.addEventListener('wheel', (e) => {
      e.preventDefault();
      const r = mb.getBoundingClientRect(), mx = e.clientX - r.left, my = e.clientY - r.top;
      const nk = Math.min(2.5, Math.max(.3, view.k * (e.deltaY < 0 ? 1.12 : 0.89)));
      view.x = mx - (mx - view.x) * nk / view.k; view.y = my - (my - view.y) * nk / view.k; view.k = nk; applyView();
    }, { passive: false });
  }
  renderMap(); fit();
}

/* ---------- 调用链 ---------- */
export function traceView() {
  let h = `<div class="tracewrap"><div class="trlist"><div class="hd">本会话节点 · 点选看链路</div>`;
  state.nodes.forEach((n) => { h += `<div class="tnode${n.id === state.traceSel ? ' sel' : ''}" data-ts="${n.id}"><span class="dot" style="background:${KIND[n.kind]}"></span><span class="t">${esc(n.title)}</span><span class="tm">${n.time}</span></div>`; });
  h += `</div><div class="trmain"><div class="inner" id="trinner">`;
  const n = state.nodes.find((x) => x.id === state.traceSel);
  if (!n) h += `<div class="empty">左选一个节点查看其调用链</div>`;
  else if (!state.trace) h += `<div class="empty">加载中…</div>`;
  else {
    const tr = state.trace;
    h += `<div class="scope"><b style="font-size:16px">⛓ ${esc(n.title)}</b>${badge(n.badge)}<span class="meta">${n.time} · ${n.dataTime}</span></div>
    <div class="tsummary">本次调用 <b>${tr.tools.length}</b> 个工具 · 总耗时 <b>${tr.total_ms}ms</b><br>${tr.tools.map(tag).join(' ') || tag('纯模型步骤')}</div>`;
    tr.steps.forEach((s, i) => {
      if (i > 0) h += `<div class="arrow">▼</div>`;
      h += `<div class="step${s.deny ? ' deny' : ''}"><div class="r1"><span class="num">${s.seq}</span><span class="st">${esc(s.t)}</span>${s.tool ? tag(s.tool) : ''}<span class="ms">${s.ms}ms</span></div><div class="desc">${esc(s.desc)}</div><details><summary>技术细节(参数/返回)</summary><pre>${esc(JSON.stringify({ params: s.params, result: s.result }, null, 1))}</pre></details></div>`;
    });
    h += `<div class="meta" style="margin-top:14px">每步留痕(KN-04 v1 §4.1)· 数字来自工具返回,模型不改数</div>`;
  }
  h += `</div></div></div>`;
  return h;
}
export function bindTrace(root) {
  root.querySelectorAll('[data-ts]').forEach((el) => el.onclick = () => openTrace(el.dataset.ts));
}