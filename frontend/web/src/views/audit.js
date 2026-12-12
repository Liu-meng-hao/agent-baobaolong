/* 办理记录：审计表留痕（仅主管可查，服务端 daily.audit 把关）。越权 / 签发 / 退回均可在此自证。 */
import { state, set, loadAudit } from '../store.js';
import { esc, dt, errbar, tag } from '../ui.js';

const DEC = {
  ok: ['ok', '通过'], denied: ['deny', '拒绝'], pending: ['warn', '待确认'],
  published: ['brand', '已签发'], returned: ['warn', '退回'],
};

export function auditView() {
  let rows = state.audit;
  if (state.auditFilter !== 'all') rows = rows.filter((r) => r.decision === state.auditFilter);
  let h = `<div class="content wide"><div class="pagehead"><h1>办理记录</h1><p>审计留痕：谁在什么时点对什么对象做了什么、决定如何。越权不生效但留痕，可自证拦截发生过。</p></div>`;
  if (state.error) h += errbar(state.error, 'data-retry="1"');
  h += `<div class="panel dailybar"><div class="seg">${['all', 'denied', 'published', 'returned', 'ok'].map((d) => `<div data-af="${d}" class="${state.auditFilter === d ? 'on' : ''}">${{ all: '全部', denied: '拒绝', published: '签发', returned: '退回', ok: '通过' }[d]}</div>`).join('')}</div>
    <span class="spacer"></span><span class="hint">${rows.length} 条</span><button class="btn" id="arefresh">刷新</button></div>`;
  h += `<div class="panel"><table class="grid"><tr><th>时间</th><th>操作者</th><th>角色</th><th>事件</th><th>决定</th><th>对象 / 工具</th><th>明细</th></tr>`;
  if (!rows.length) h += `<tr><td colspan="7"><div class="empty">暂无记录</div></td></tr>`;
  rows.forEach((r) => {
    const d = DEC[r.decision] || ['plain', r.decision];
    let detail = r.detail;
    if (typeof detail === 'object') detail = JSON.stringify(detail);
    detail = String(detail || '');
    h += `<tr><td class="mono small">${esc(dt(r.ts))}</td><td>${esc(r.actor || '')}</td><td class="muted">${esc(r.role || '')}</td>
      <td>${tag(r.event || '')}</td><td><span class="state ${d[0]}">${d[1]}</span></td>
      <td class="mono small">${esc(r.tool || '')}</td>
      <td class="wrap muted small" title="${esc(detail)}">${esc(detail.slice(0, 80))}${detail.length > 80 ? '…' : ''}</td></tr>`;
  });
  h += `</table></div></div>`;
  return h;
}
export function bindAudit(root) {
  root.querySelectorAll('[data-retry]').forEach((b) => b.onclick = () => loadAudit());
  root.querySelectorAll('[data-af]').forEach((d) => d.onclick = () => set({ auditFilter: d.dataset.af }));
  const rf = root.querySelector('#arefresh'); if (rf) rf.onclick = () => loadAudit();
}