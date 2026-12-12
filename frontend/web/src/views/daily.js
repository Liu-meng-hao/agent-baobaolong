/* 日报视图：源+写入层全量明细，按身份行过滤；补报 / 修订重提 / 提交 / 审核 / 退回。
   所有写操作走后端状态机，前端只摆「谁在什么状态下能点哪个按钮」。 */
import { state, set, loadDaily, me, can, isSup } from '../store.js';
import { api } from '../api.js';
import { esc, pct, statusBadge, toast, openModal, closeModal, errbar } from '../ui.js';

const QTY = [['planned_qty', '计划量'], ['completed_qty', '完工量'], ['inspected_qty', '检验量'], ['qualified_qty', '合格量']];

function filtered() {
  let rows = state.daily;
  if (isSup() && state.dailyLine !== 'all') rows = rows.filter((r) => r.line_id === state.dailyLine);
  const q = state.dailyQuery.trim().toLowerCase();
  if (q) rows = rows.filter((r) => (r.date || '').includes(q) || (r.report_id || '').toLowerCase().includes(q));
  return rows;
}

export function dailyView() {
  const rows = filtered();
  const filler = can('daily.write');
  const myLine = me() && me().line;
  let h = `<div class="content wide"><div class="pagehead"><h1>日报明细</h1><p>源视图 + 写入层叠加（写入层整键覆盖源）；行过滤按身份产线。比率按本条，分母零→不适用。</p></div>`;
  if (state.error) h += errbar(state.error, 'data-retry="1"');
  h += `<div class="panel dailybar">
    <div class="seg">${['all', 'draft', 'submitted', 'approved', 'returned'].map((s) => `<div data-st="${s}" class="${state.dailyStatus === s ? 'on' : ''}">${{ all: '全部', draft: '草稿', submitted: '待审核', approved: '已通过', returned: '已退回' }[s]}</div>`).join('')}</div>`;
  if (isSup()) h += `<div class="seg">${['all', 'A', 'B'].map((l) => `<div data-ln="${l}" class="${state.dailyLine === l ? 'on' : ''}">${l === 'all' ? '两线' : l + ' 线'}</div>`).join('')}</div>`;
  else if (myLine) h += `<span class="hint">仅 ${myLine} 线（身份绑定）</span>`;
  h += `<input class="txt" id="dq" placeholder="按日期 / 编号筛选" value="${esc(state.dailyQuery)}" style="width:200px">
    <span class="spacer"></span><span class="hint">${rows.length} 条</span>
    ${filler ? '<button class="btn primary" id="newdraft">补报日报…</button>' : ''}
    <button class="btn" id="drefresh">刷新</button></div>`;

  h += `<div class="panel"><table class="grid"><tr><th>编号</th><th>日期</th><th>线</th><th class="num">计划</th><th class="num">完工</th><th class="num">检验</th><th class="num">合格</th><th class="num">完成率</th><th class="num">合格率</th><th>状态</th><th>来源</th><th>备注 / 退回理由</th><th>操作</th></tr>`;
  if (!rows.length) h += `<tr><td colspan="13"><div class="empty">无符合条件的日报</div></td></tr>`;
  rows.forEach((o) => {
    const note = o.status === 'returned' && o.audit_note
      ? `<span class="reason">退回：${esc(o.audit_note)}</span>`
      : `<span class="muted">${esc(o.note || '')}</span>`;
    h += `<tr><td class="mono small">${esc(o.report_id)}</td><td class="mono">${esc(o.date)}</td><td>${esc(o.line_id)}</td>
      <td class="num">${o.planned_qty}</td><td class="num">${o.completed_qty}</td><td class="num">${o.inspected_qty}</td><td class="num">${o.qualified_qty}</td>
      <td class="num">${pct(o.completed_qty, o.planned_qty)}</td><td class="num">${pct(o.qualified_qty, o.inspected_qty)}</td>
      <td>${statusBadge(o.status)}</td><td><span class="src-tag">${o.source_layer === 'source' ? '源' : '写入'}</span></td>
      <td class="wrap">${note}</td><td>${actions(o)}</td></tr>`;
  });
  h += `</table></div></div>`;
  return h;
}

function actions(o) {
  const b = [];
  if (can('daily.write')) {
    if (o.status === 'returned') b.push(`<button class="link" data-rev="${esc(o.date)}|${esc(o.line_id)}">修订重提</button>`);
    if (o.status === 'draft') b.push(`<button class="link" data-sub="${esc(o.date)}|${esc(o.line_id)}">提交</button>`);
  }
  if (isSup() && o.status === 'submitted') {
    b.push(`<button class="link" data-ap="${esc(o.date)}|${esc(o.line_id)}">通过</button>`);
    b.push(`<button class="link" style="color:var(--warn)" data-rt="${esc(o.date)}|${esc(o.line_id)}">退回</button>`);
  }
  return b.join(' ') || '<span class="faint">—</span>';
}

function qtyInputs(o) {
  return QTY.map(([k, l]) => `<div><label class="lbl">${l}</label><input class="txt" type="number" min="0" id="q_${k}" value="${o ? o[k] : ''}" placeholder="必填"></div>`).join('');
}

function openDraftModal(o) {
  const myLine = me() && me().line;
  const revise = !!o;
  const line = o ? o.line_id : (myLine || 'A');
  const date = o ? o.date : '';
  openModal(`<h4>${revise ? '修订重提 ' + esc(o.report_id) : '补报日报'}</h4>
    <div class="meta" style="margin-bottom:6px">${revise ? '沿用原编号与原始提交人，修订后重新提交待审。' : '缺必填不落 0 占位；保存为草稿后在列表点「提交」。'} 出处 KN-02 v1 §2.1/2.2。</div>
    <div class="kv cols2" style="margin-bottom:6px">
      <div><i>业务日期</i>${revise ? `<b>${esc(date)}</b>` : `<input class="txt" type="date" id="d_date" value="${esc(date)}" style="margin-top:2px">`}</div>
      <div><i>产线</i>${myLine ? `<b>${esc(line)}（身份绑定）</b>` : `<select class="txt" id="d_line" style="margin-top:2px"><option value="A" ${line === 'A' ? 'selected' : ''}>A 线</option><option value="B" ${line === 'B' ? 'selected' : ''}>B 线</option></select>`}</div>
    </div>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:0 14px">${qtyInputs(o)}</div>
    <label class="lbl">备注</label><input class="txt" id="d_note" value="${esc(o ? o.note : '')}" placeholder="可选">
    <div class="btnrow" style="margin-top:16px">
      <button class="btn primary" id="d_save">${revise ? '保存修订' : '保存草稿'}</button>
      ${revise ? '<button class="btn primary" id="d_save_sub">保存并提交</button>' : ''}
      <button class="btn" id="d_x">取消</button>
    </div>`);
  const readBody = () => {
    const dateEl = document.getElementById('d_date');
    const lineEl = document.getElementById('d_line');
    const body = {
      date: dateEl ? dateEl.value : date,
      line: lineEl ? lineEl.value : line,
      note: document.getElementById('d_note').value,
    };
    for (const [k] of QTY) {
      const v = document.getElementById('q_' + k).value;
      if (v === '') { toast('请填写' + QTY.find((x) => x[0] === k)[1], true); return null; }
      body[k] = parseInt(v, 10);
    }
    if (!body.date) { toast('请选择业务日期', true); return null; }
    return body;
  };
  document.getElementById('d_x').onclick = closeModal;
  document.getElementById('d_save').onclick = async () => {
    const body = readBody(); if (!body) return;
    try {
      const r = revise ? await api.dailyRevise(body) : await api.dailyDraft(body);
      closeModal(); toast(revise ? '已修订，待提交' : '草稿已保存 ' + r.fields.report_id); loadDaily();
    } catch (e) { toast('被拒：' + e.message, true); }
  };
  const ss = document.getElementById('d_save_sub');
  if (ss) ss.onclick = async () => {
    const body = readBody(); if (!body) return;
    try {
      await api.dailyRevise(body);
      await api.dailySubmit({ date: body.date, line: body.line });
      closeModal(); toast('已修订并重新提交待审'); loadDaily();
    } catch (e) { toast('被拒：' + e.message, true); }
  };
}

function openReturnModal(date, line) {
  openModal(`<h4>退回 ${esc(date)} ${esc(line)} 线</h4>
    <div class="meta" style="margin-bottom:8px">理由必填，关联原日报；沿用原编号修订重提。出处 KN-02 v1 §2.2/2.3。</div>
    <textarea class="txt" id="r_reason" placeholder="退回理由（必填）"></textarea>
    <div class="btnrow" style="margin-top:14px"><button class="btn danger" id="r_ok">确认退回</button><button class="btn" id="r_x">取消</button></div>`);
  document.getElementById('r_x').onclick = closeModal;
  document.getElementById('r_ok').onclick = async () => {
    const reason = document.getElementById('r_reason').value.trim();
    if (!reason) { toast('退回理由必填', true); return; }
    try { await api.dailyReturn({ date, line, reason }); closeModal(); toast('已退回'); loadDaily(); }
    catch (e) { toast('被拒：' + e.message, true); }
  };
}

export function bindDaily(root) {
  root.querySelectorAll('[data-retry]').forEach((b) => b.onclick = () => loadDaily());
  root.querySelectorAll('[data-st]').forEach((d) => d.onclick = () => { state.dailyStatus = d.dataset.st; loadDaily(); });
  root.querySelectorAll('[data-ln]').forEach((d) => d.onclick = () => set({ dailyLine: d.dataset.ln }));
  const dq = root.querySelector('#dq');
  if (dq) dq.oninput = () => set({ dailyQuery: dq.value });
  const rf = root.querySelector('#drefresh'); if (rf) rf.onclick = () => loadDaily();
  const nd = root.querySelector('#newdraft'); if (nd) nd.onclick = () => openDraftModal(null);
  root.querySelectorAll('[data-rev]').forEach((b) => b.onclick = () => {
    const [date, line] = b.dataset.rev.split('|');
    openDraftModal(state.daily.find((r) => r.date === date && r.line_id === line));
  });
  root.querySelectorAll('[data-sub]').forEach((b) => b.onclick = async () => {
    const [date, line] = b.dataset.sub.split('|');
    try { await api.dailySubmit({ date, line }); toast('已提交待审核'); loadDaily(); }
    catch (e) { toast('被拒：' + e.message, true); }
  });
  root.querySelectorAll('[data-ap]').forEach((b) => b.onclick = async () => {
    const [date, line] = b.dataset.ap.split('|');
    try { await api.dailyApprove({ date, line }); toast('审核通过并锁定'); loadDaily(); }
    catch (e) { toast('被拒：' + e.message, true); }
  });
  root.querySelectorAll('[data-rt]').forEach((b) => b.onclick = () => {
    const [date, line] = b.dataset.rt.split('|');
    openReturnModal(date, line);
  });
}