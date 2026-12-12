/* 视图:日报 / 报表中心 / 办理记录 / 制度 */
import { state, set, loadTab, isSup, repFromPayload } from '../store.js';
import { $, esc, badge, tag, cite, toast, openModal, closeModal, pct, errbar } from '../ui.js';
import { api } from '../api.js';

const SB = { approved: '<span class="badge ok">审核通过</span>', submitted: '<span class="badge warn">待审核</span>', returned: '<span class="badge deny">退回待改</span>', draft: '<span class="badge">草稿</span>' };

export function dailyView() {
  const m = state.identity;
  const rows = state.daily.filter((o) => (m === 'line_a' || m === 'line_b') ? o.line_id === state.identity.slice(-1).toUpperCase() : true);
  let h = `<div class="scope" style="margin-bottom:12px">当前身份 <b>${esc(state.label || m)}</b> · 日报明细(源视图+写入层叠加)</div>`;
  if (state.error) h += errbar(state.error, 'data-retry="1"');
  h += `<div class="card"><h3>日报明细 <span class="meta">${rows.length} 条</span></h3><table><tr><th>编号</th><th>日期</th><th>线</th><th class="num">计划</th><th class="num">完工</th><th class="num">检验</th><th class="num">合格</th><th class="num">完成率</th><th class="num">合格率</th><th>状态</th><th>备注</th>${isSup() ? '<th>操作</th>' : ''}</tr>`;
  rows.forEach((o) => {
    h += `<tr><td>${esc(o.report_id)}</td><td>${esc(o.date)}</td><td>${esc(o.line_id)}</td><td class="num">${o.planned_qty}</td><td class="num">${o.completed_qty}</td><td class="num">${o.inspected_qty}</td><td class="num">${o.qualified_qty}</td><td class="num">${pct(o.completed_qty, o.planned_qty)}</td><td class="num">${pct(o.qualified_qty, o.inspected_qty)}</td><td>${SB[o.status] || esc(o.status)}</td><td class="meta">${esc(o.note || '')}</td>${isSup() ? `<td>${o.status === 'submitted' ? `<button class="txtlink" data-ap="${esc(o.report_id)}" data-d="${esc(o.date)}" data-l="${esc(o.line_id)}">通过</button> <button class="txtlink" style="color:var(--warn)" data-rt="${esc(o.report_id)}" data-d="${esc(o.date)}" data-l="${esc(o.line_id)}">退回</button>` : ''}</td>` : ''}</tr>`;
  });
  h += `</table><div class="meta" style="margin-top:8px">比率按本条;分母零→不适用;退回沿用原编号。 ${cite('KN-01 v2 · 1.4')} ${cite('KN-02 v1 · 2.3')}</div></div>`;
  return h;
}

function rinner(s) {
  if (!s) return '<div class="meta">该版本快照暂不可读</div>';
  return `<div class="stats"><div class="stat"><div class="n">${s.t.p}</div><div class="l">计划</div></div><div class="stat"><div class="n">${s.t.c}</div><div class="l">完工</div></div><div class="stat"><div class="n">${s.t.i}</div><div class="l">检验</div></div><div class="stat"><div class="n">${s.t.q}</div><div class="l">合格</div></div></div>
  <div class="rates"><div class="rate"><div class="n">${s.pr}</div><div class="l">完成率</div></div><div class="rate"><div class="n">${s.qr}</div><div class="l">合格率</div></div></div>
  <div class="cover"><span>ERP <b>${s.erp_n}张/${s.erp_q}件</b></span><span>覆盖 <b>${s.approved_n}/${s.req}</b></span>${s.partial ? '<span class="badge warn">部分数据</span>' : '<span class="badge ok">全覆盖</span>'}</div>`;
}

export function reportView() {
  const s = state.reports[state.period];
  let h = `<div class="scope" style="margin-bottom:12px">当前身份 <b>${esc(state.label || state.identity)}</b> · ${state.role === 'manager' ? '只读已发布正式版(发布时快照)' : '实时预览,签发后冻结'}</div>`;
  if (state.error) h += errbar(state.error, 'data-retry="1"');
  h += `<div class="rhead"><div class="seg"><div data-p="week" class="${state.period === 'week' ? 'on' : ''}">周报 11-30~12-06</div><div data-p="month" class="${state.period === 'month' ? 'on' : ''}">月报 2026-11</div></div>`;
  if (state.role !== 'manager') h += `<div class="seg"><div data-s="A" class="${state.scope === 'A' ? 'on' : ''}">A线</div><div data-s="B" class="${state.scope === 'B' ? 'on' : ''}">B线</div><div data-s="AB" class="${state.scope === 'AB' ? 'on' : ''}">两线合计</div></div><span class="badge brand">预览</span>${isSup() ? '<button class="pill" id="pubbtn">确认签发…</button>' : ''}`;
  h += `</div>`;
  if (state.role === 'manager') {
    h += `<div class="vlist">` + (state.versions.length ? state.versions.map((v) => `<div class="card"><h3>${esc(String(v.vid))} <span class="badge ok">正式</span></h3><div class="meta">${v.type} · 发布人 ${esc(v.publisher)} · ${esc(v.at)} · 发布时快照</div>${rinner(v.s)}</div>`).join('') : '<div class="empty">暂无正式版本,待主管签发</div>') + `</div>`;
    return h;
  }
  if (!s) return h + `<div class="empty">加载中…</div>`;
  h += `<div class="rgrid"><div class="card"><h3>ERP 到期工单</h3><div class="meta">交期在期内 · active · 取消排除</div><div class="stats"><div class="stat"><div class="n">${s.erp_n}</div><div class="l">有效到期工单数</div></div><div class="stat"><div class="n">${s.erp_q}</div><div class="l">工单量(件)</div></div></div><div class="meta">与 MES 分列不混算。 ${cite('KN-01 v2 · 1.5')}</div></div>
  <div class="card"><h3>MES 生产实绩 ${s.partial ? '<span class="badge warn">部分数据</span>' : '<span class="badge ok">全覆盖</span>'}</h3><div class="meta">${esc(s.title)} · 仅审核通过 ${s.approved_n} 条</div>${rinner(s)}<div class="cover"><span>应报 <b>${s.req}</b></span><span>未报 <b>${s.unrep}</b></span><span>未过审 <b>${s.unappr}</b></span></div><div class="meta" style="margin-top:6px">${(s.rules || []).slice(0, 3).map(cite).join(' ')}</div></div></div>`;
  return h;
}

export function oaView() {
  let h = `<div class="scope" style="margin-bottom:12px">当前身份 <b>${esc(state.label || state.identity)}</b> · 办理留痕(审计表)</div>`;
  if (state.error) h += errbar(state.error, 'data-retry="1"');
  h += `<div class="card"><h3>办理记录 <span class="meta">${state.oa.length} 条</span></h3><table><tr><th>时间</th><th>操作者</th><th>事件</th><th>对象/工具</th><th>决定</th><th>明细</th></tr>`;
  state.oa.forEach((e) => { h += `<tr><td>${esc(e.at)}</td><td>${esc(e.actor)}</td><td>${tag(e.action)}</td><td class="meta">${esc(e.obj)}</td><td>${esc(e.chg)}</td><td class="meta">${esc(e.res)}</td></tr>`; });
  h += `</table><div class="meta" style="margin-top:8px">越权/状态不符:可理解结果,状态不变。 ${cite('KN-04 v1 · 4.1')}</div></div>`;
  return h;
}

export function knView() {
  let h = `<div class="scope" style="margin-bottom:12px">当前身份 <b>${esc(state.label || state.identity)}</b> · 仅检索有权访问的现行制度</div>`;
  if (state.error) h += errbar(state.error, 'data-retry="1"');
  const groups = {};
  state.kn.forEach((c) => { const k = c.doc_id + ' ' + c.version; (groups[k] = groups[k] || { doc: c, items: [] }).items.push(c); });
  Object.values(groups).forEach((g) => {
    const d = g.doc;
    h += `<div class="card kn ${d.status === 'historical' ? 'dep' : ''}"><h3>${esc(d.doc_id)} ${esc(d.version)} · ${esc(d.title || '')} <span class="badge ${d.status === 'historical' ? '' : 'ok'}">${d.status === 'historical' ? '已停用·不参与检索' : '现行'}</span>${d.audience === 'lead' ? '<span class="badge brand">仅主管</span>' : ''}</h3>`;
    g.items.forEach((c) => { h += `<div class="cl"><span class="no">${esc(c.section)}</span>${esc(c.heading || '')} — ${esc((c.text || '').slice(0, 160))}</div>`; });
    h += `</div>`;
  });
  if (!state.kn.length) h += `<div class="empty">加载中…</div>`;
  return h;
}

export function bindData(root) {
  root.querySelectorAll('[data-retry]').forEach((b) => b.onclick = () => loadTab());
  root.querySelectorAll('[data-p]').forEach((d) => d.onclick = () => set({ period: d.dataset.p, loadedKey: null }));
  root.querySelectorAll('[data-s]').forEach((d) => d.onclick = () => set({ scope: d.dataset.s, loadedKey: null }));
  root.querySelectorAll('[data-ap]').forEach((b) => b.onclick = async () => {
    try { await api.dailyApprove({ date: b.dataset.d, line: b.dataset.l }); toast('审核通过并锁定'); loadTab(); } catch (e) { toast('被拒:' + e.message); }
  });
  root.querySelectorAll('[data-rt]').forEach((b) => b.onclick = () => {
    openModal(`<h4>退回 ${esc(b.dataset.rt)}</h4><div class="meta" style="margin-bottom:8px">理由必填,关联原日报;沿用原编号修订重提。 ${cite('KN-02 v1 · 2.2/2.3')}</div><textarea id="rreason" placeholder="退回理由(必填)"></textarea><div class="row"><button class="pill warn" id="rok">确认退回</button><button class="ghost" id="rx">取消</button></div>`);
    $('rx').onclick = closeModal;
    $('rok').onclick = async () => {
      const r = $('rreason').value.trim(); if (!r) { toast('退回理由必填'); return; }
      try { await api.dailyReturn({ date: b.dataset.d, line: b.dataset.l, reason: r }); closeModal(); toast('已退回'); loadTab(); } catch (e) { toast('被拒:' + e.message); }
    };
  });
  const pb = root.querySelector('#pubbtn');
  if (pb) pb.onclick = () => {
    const s = state.reports[state.period];
    openModal(`<h4>签发确认 · ${state.period === 'week' ? '周报' : '月报'}</h4>${rinner(s)}<div class="meta" style="margin:8px 0">确认时保存已审核 MES+当期 ERP 统计,关联 OA;历史保留原统计。 ${cite('KN-03 v1 · 3.2')}</div><div class="row"><button class="pill" id="pok">确认签发</button><button class="ghost" id="px">取消</button></div>`);
    $('px').onclick = closeModal;
    $('pok').onclick = async () => {
      const body = state.period === 'week' ? { kind: 'weekly', date: '2026-12-02', line: state.scope === 'AB' ? null : state.scope } : { kind: 'monthly', period: '2026-11', line: state.scope === 'AB' ? null : state.scope };
      try { const r = await api.publish(body); closeModal(); toast('已签发 v' + r.version); loadTab(); } catch (e) { toast('被拒:' + e.message); }
    };
  };
}