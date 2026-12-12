/* UI 工具：DOM / 转义 / toast / modal / 受限 markdown / 图标 / 格式化。无第三方依赖。 */
export const $ = (id) => document.getElementById(id);

export const esc = (t) => String(t ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

export function toast(t, isErr) {
  const el = $('toast');
  el.textContent = t;
  el.className = 'toast show' + (isErr ? ' err' : '');
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove('show'), 2600);
}

export function openModal(html) {
  $('modal').innerHTML = html;
  $('mask').classList.add('open');
}
export function closeModal() { $('mask').classList.remove('open'); }

/* 服务端 a_markdown 的受限子集：表格 / 列表 / 引用 / 加粗 / 段落。先转义再格式化。 */
export function md2html(s) {
  if (!s) return '';
  const bold = (t) => esc(t).replace(/\*\*(.+?)\*\*/g, '<b>$1</b>');
  const lines = String(s).split('\n');
  let out = '', inTable = false;
  for (const ln of lines) {
    const t = ln.trim();
    if (t.startsWith('|')) {
      const cells = t.replace(/^\||\|$/g, '').split('|').map((c) => c.trim());
      if (cells.every((c) => /^[-: ]+$/.test(c))) continue;
      if (!inTable) { out += '<table class="md">'; inTable = true; }
      out += '<tr>' + cells.map((c) => `<td>${bold(c)}</td>`).join('') + '</tr>';
      continue;
    }
    if (inTable) { out += '</table>'; inTable = false; }
    if (t.startsWith('- ')) out += `<div>· ${bold(t.slice(2))}</div>`;
    else if (t.startsWith('> ')) out += `<div class="meta">${bold(t.slice(2))}</div>`;
    else if (t) out += `<p>${bold(t)}</p>`;
  }
  if (inTable) out += '</table>';
  return out;
}

/* 数字 / 比率 / 时间格式化。缺失就是缺失：null → 「不适用」，绝不补 0。 */
export const num = (v) => (v === null || v === undefined) ? '—' : String(v);
export const pct = (a, b) => (b === 0 || b === null || b === undefined) ? '不适用' : (a / b * 100).toFixed(2) + '%';
export const rate = (v) => (v === null || v === undefined) ? '不适用' : Number(v).toFixed(2) + '%';
export const hm = (iso) => (iso || '').slice(11, 16) || '--:--';
export const dt = (iso) => (iso || '').slice(0, 16).replace('T', ' ') || '—';
export const dataTime = (iso) => '取数 ' + ((iso || '').slice(5, 16).replace('T', ' ') || '—');

export const badge = (b) => {
  if (!b) return '';
  const cls = { '部分数据': 'warn', '已拒绝': 'deny', '待发布': 'warn', '正式快照': 'ok', '待补齐': 'warn', '待确认': 'brand', '已提交': 'ok', '已退回': 'deny' }[b] || 'plain';
  return `<span class="badge ${cls}">${esc(b)}</span>`;
};
export const cite = (s) => `<span class="cite">${esc(s)}</span>`;
export const tag = (s) => `<span class="tag">${esc(s)}</span>`;

export const KIND = { fill: '#1f5ebf', report: '#1a7f37', oa: '#9a6700', kn: '#6b4fc5', deny: '#cf222e', sys: '#8b949e' };
export const KNAME = { fill: '补报/日报', report: '报表', oa: '审签', kn: '制度', deny: '拒绝', sys: '会话' };

export const STATUS = {
  draft: { label: '草稿', cls: 'plain' },
  submitted: { label: '待审核', cls: 'warn' },
  approved: { label: '已通过', cls: 'ok' },
  returned: { label: '已退回', cls: 'deny' },
};
export const statusBadge = (s) => {
  const m = STATUS[s] || { label: s, cls: 'plain' };
  return `<span class="badge ${m.cls}">${esc(m.label)}</span>`;
};

export function errbar(e, retryAttr) {
  const msg = e && e.message ? e.message : String(e);
  return `<div class="errbar"><span>⚠ ${esc(msg)}</span><span class="spacer"></span>${retryAttr ? `<button class="btn sm" ${retryAttr}>重试</button>` : ''}</div>`;
}

/* 侧栏图标（1.6px 细线 SVG，无 emoji） */
const ic = (p) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">${p}</svg>`;
export const ICONS = {
  chat: ic('<path d="M21 12a8 8 0 0 1-8 8H5l-2 2V12a8 8 0 0 1 8-8h2a8 8 0 0 1 8 8z"/>'),
  graph: ic('<circle cx="5" cy="6" r="2.2"/><circle cx="19" cy="6" r="2.2"/><circle cx="12" cy="18" r="2.2"/><path d="M7 7.5 10.5 16M17 7.5 13.5 16M7.4 6h9.2"/>'),
  trace: ic('<path d="M10 14a5 5 0 0 0 7 0l3-3a5 5 0 0 0-7-7l-1.5 1.5M14 10a5 5 0 0 0-7 0l-3 3a5 5 0 0 0 7 7L12.5 19"/>'),
  daily: ic('<rect x="4" y="3" width="16" height="18" rx="1.5"/><path d="M8 8h8M8 12h8M8 16h5"/>'),
  report: ic('<path d="M4 20V10M10 20V4M16 20v-8M2 20h20"/>'),
  kn: ic('<path d="M4 19V5a2 2 0 0 1 2-2h13v16H6a2 2 0 0 0-2 2zm0 0a2 2 0 0 0 2 2h13"/>'),
  audit: ic('<path d="M6 2h12v20l-3-2-3 2-3-2-3 2zM9 7h6M9 11h6"/>'),
  settings: ic('<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M19.1 4.9 17 7M7 17l-2.1 2.1"/>'),
};