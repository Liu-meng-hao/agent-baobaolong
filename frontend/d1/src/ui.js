/* UI 工具:渲染辅助 / toast / modal / markdown(受限子集) */
export const $ = (id) => document.getElementById(id);

export function toast(t) {
  const el = $('toast');
  el.textContent = t;
  el.classList.add('show');
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove('show'), 2400);
}

export function openModal(html) {
  $('modal').innerHTML = html;
  $('mask').classList.add('open');
}
export function closeModal() { $('mask').classList.remove('open'); }

export const esc = (t) => String(t ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
export const bold = (t) => esc(t).replace(/\*\*(.+?)\*\*/g, '<b>$1</b>');

/* 服务端 a_markdown 的受限子集:表格 / 列表 / 加粗 / 段落 */
export function md2html(s) {
  if (!s) return '';
  const lines = String(s).split('\n');
  let out = '', inTable = false;
  for (const ln of lines) {
    const t = ln.trim();
    if (t.startsWith('|')) {
      const cells = t.replace(/^\||\|$/g, '').split('|').map((c) => c.trim());
      if (cells.every((c) => /^[-: ]+$/.test(c))) continue;
      if (!inTable) { out += '<table>'; inTable = true; }
      out += '<tr>' + cells.map((c) => '<td>' + bold(c) + '</td>').join('') + '</tr>';
      continue;
    }
    if (inTable) { out += '</table>'; inTable = false; }
    if (t.startsWith('- ')) out += '<div>· ' + bold(t.slice(2)) + '</div>';
    else if (t.startsWith('> ')) out += '<div class="meta">' + bold(t.slice(2)) + '</div>';
    else if (t) out += '<div>' + bold(t) + '</div>';
  }
  if (inTable) out += '</table>';
  return out;
}

export const BADGE_CLS = { '部分数据': 'warn', '已拒绝': 'deny', '待发布': 'warn', '正式快照': 'ok', '待补齐': 'warn', '待确认': 'brand' };
export const badge = (b) => b ? `<span class="badge ${BADGE_CLS[b] || ''}">${esc(b)}</span>` : '';
export const cite = (s) => `<span class="cite">${esc(s)}</span>`;
export const tag = (s) => `<span class="tag">${esc(s)}</span>`;
export const pct = (a, b) => (b === 0 || b == null) ? '不适用' : (a / b * 100).toFixed(2) + '%';

export const KIND = { fill: '#0b57d0', report: '#1a7f37', oa: '#b26a00', kn: '#6b4fc5', deny: '#c5221f', sys: '#a1a1a6' };
export const KNAME = { fill: '补报/日报', report: '报表', oa: '审签', kn: '制度', deny: '拒绝', sys: '会话' };

export function errbar(e, retryAttr) {
  return `<div class="errbar">⚠ ${esc(e.message || e)}${retryAttr ? `<button class="ghost" ${retryAttr}>重试</button>` : ''}</div>`;
}