/* 对话图：血缘树（SVG）+ 按域分组视图。点节点选锚点；蓝边为当前路径。分类只是视图，血缘与时间序不改写。 */
import { state, set, pathOf, openTrace } from '../store.js';
import { esc, KIND, KNAME } from '../ui.js';

const NW = 176, NH = 52, GX = 214, GY = 72;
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
  state.nodes.forEach((n) => {
    let d = 0, p = n;
    while (p && p.parent) { d++; p = state.nodes.find((x) => x.id === p.parent); }
    if (pos[n.id]) pos[n.id].x = d;
  });
  return pos;
}
const matchF = (n) => state.filter === 'all' || n.kind === state.filter;

export function graphView() {
  if (!state.filter) state.filter = 'all';
  if (!state.lens) state.lens = 'tree';
  return `<div class="graphwrap"><div class="ghead"><span class="ti">对话图 · ${state.nodes.length} 节点</span>
    <div class="seg"><div data-l="tree" class="${state.lens === 'tree' ? 'on' : ''}">血缘图</div><div data-l="group" class="${state.lens === 'group' ? 'on' : ''}">按域分组</div></div>
    <div class="fchips">${['all', 'fill', 'report', 'oa', 'kn', 'deny'].map((k) => `<button class="fchip${state.filter === k ? ' on' : ''}" data-f="${k}">${k === 'all' ? '全部' : `<i style="background:${KIND[k]}"></i>${KNAME[k]}`}</button>`).join('')}</div>
    <span class="spacer"></span><button class="btn sm" id="g2c">就此节点对话</button><button class="btn sm" id="g2t">看调用链</button></div>
    <div class="mapbody" id="mapbody"><div class="mtools"><button id="fitbtn" title="适应">⤢</button><button id="zin">＋</button><button id="zout">－</button></div>
    <svg id="msvg"><defs><marker id="arw" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L8,4 L0,8" fill="none" stroke="#d2d6da" stroke-width="1.4"/></marker><marker id="arwOn" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L8,4 L0,8" fill="none" stroke="#1f5ebf" stroke-width="1.6"/></marker></defs><g id="mg"></g></svg>
    <div class="mlist" id="mlist" style="display:none"></div>
    <div class="mlegend">${Object.keys(KNAME).map((k) => `<span><i style="background:${KIND[k]}"></i>${KNAME[k]}</span>`).join('')}</div></div>
    <div class="gfoot">点节点＝选锚点；蓝边＝当前路径；滚轮缩放 / 拖拽平移。分类只是视图，血缘与时间顺序永不改写。</div></div>`;
}

function renderMap() {
  const svg = document.getElementById('msvg'); if (!svg) return;
  const list = document.getElementById('mlist');
  if (state.lens === 'group') {
    svg.style.display = 'none'; list.style.display = 'block'; list.innerHTML = '';
    ['fill', 'report', 'oa', 'kn', 'deny', 'sys'].forEach((k) => {
      if (state.filter !== 'all' && state.filter !== k) return;
      const items = state.nodes.filter((n) => n.kind === k);
      if (!items.length) return;
      const h = document.createElement('div'); h.className = 'gsec';
      h.innerHTML = `<span class="dot" style="background:${KIND[k]}"></span>${KNAME[k]}<span class="ct">${items.length}</span>`;
      list.appendChild(h);
      items.forEach((n) => {
        const r = document.createElement('div'); r.className = 'tnode' + (n.id === state.sel ? ' sel' : '');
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
    if (!n.parent || !pos[n.parent] || !pos[n.id]) return;
    const a = pos[n.parent], b = pos[n.id];
    const x1 = a.x * GX + NW, y1 = a.y * GY + NH / 2, x2 = b.x * GX - 6, y2 = b.y * GY + NH / 2, mx = (x1 + x2) / 2;
    const on = path.has(n.id) && path.has(n.parent);
    html += `<path class="edge${on ? ' onpath' : ''}${matchF(n) ? '' : ' dim'}" marker-end="url(#${on ? 'arwOn' : 'arw'})" d="M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}"/>`;
  });
  state.nodes.forEach((n) => {
    const p = pos[n.id]; if (!p) return;
    html += `<g class="gnode${n.id === state.sel ? ' sel' : ''}${matchF(n) ? '' : ' dim'}" data-id="${n.id}" transform="translate(${p.x * GX},${p.y * GY})">
      <rect class="body" width="${NW}" height="${NH}" rx="6"/><rect x="0" y="9" width="3.5" height="${NH - 18}" rx="2" fill="${KIND[n.kind]}"/>
      <text x="15" y="22" font-size="12.5" font-weight="600" fill="#24292f">${esc(n.title.length > 12 ? n.title.slice(0, 12) + '…' : n.title)}</text>
      <text x="15" y="40" font-size="11" fill="#8b949e">${n.time} · ${KNAME[n.kind]}</text></g>`;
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
  const xs = state.nodes.map((n) => pos[n.id]).filter(Boolean);
  if (!xs.length) return;
  const maxX = Math.max(...xs.map((p) => p.x)) * GX + NW + 30;
  const maxY = Math.max(...xs.map((p) => p.y)) * GY + NH + 30;
  const k = Math.min((c.clientWidth - 24) / maxX, (c.clientHeight - 60) / maxY, 1.25);
  view = { k, x: (c.clientWidth - maxX * k) / 2, y: (c.clientHeight - maxY * k) / 2 + 6 };
  applyView();
}
export function bindGraph(root) {
  root.querySelectorAll('[data-l]').forEach((el) => el.onclick = () => { state.lens = el.dataset.l; renderMap(); if (state.lens === 'tree') fit(); set({}); });
  root.querySelectorAll('[data-f]').forEach((el) => el.onclick = () => { state.filter = el.dataset.f; renderMap(); set({}); });
  const g2c = root.querySelector('#g2c'); if (g2c) g2c.onclick = () => set({ tab: 'chat' });
  const g2t = root.querySelector('#g2t'); if (g2t) g2t.onclick = () => { const n = state.nodes.find((x) => x.id === state.sel); set({ tab: 'trace' }); if (n && n.traceId) openTrace(n.traceId); };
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