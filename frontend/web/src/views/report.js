/* 报表中心：主管实时预览 + 签发；管理人员正式版回查 + 历史版本对比。
   报表渲染为「正式单据」：报表头 / 眉栏 / 分列带框表格 / 编号脚注 / 签字栏。缺失值保持「不适用」。 */
import { state, set, loadReport, loadPublications, loadPublication, can, me, valOf, metricOf } from '../store.js';
import { api } from '../api.js';
import { esc, num, rate, toast, openModal, closeModal, errbar, dt } from '../ui.js';

const CN = ['一', '二', '三', '四'];
const kindLabel = (k) => (k === 'week' || k === 'weekly') ? '生产运营周报' : '生产运营月报';

function fmt(m) {
  if (!m || m.value === null || m.value === undefined) return '不适用';
  if (m.unit === '%' || m.unit === 'percent') return Number(m.value).toFixed(2);
  if (m.unit === 'bool') return m.value ? '是' : '否';
  return String(m.value);
}

function renderDoc(rep, opt = {}) {
  const partial = valOf(rep, 'partial_data');
  const isPartial = partial === 1 || partial === 1.0 || partial === true;
  const lineScope = opt.lineScope || (rep.title.match(/（([^）]+)）/) || [])[1] || '两线合计';
  let h = '';
  (rep.warnings || []).forEach((w) => { h += `<div class="notice"><b>${isPartial ? '部分数据' : '提示'}</b>　${esc(w)}</div>`; });
  h += `<div class="panel doc">
    <div class="dochead"><h2>${kindLabel(rep.kind)}</h2><div class="docno">${esc(rep.title)}${opt.frozen ? ' · 正式版快照' : ' · 实时预览'}</div></div>
    <div class="docmeta">
      <div><i>产线范围</i><b>${esc(lineScope)}</b></div>
      <div><i>数据截至</i><b>${esc(rep.data_time || '—')}</b></div>
      <div><i>业务时点</i><b>${esc((rep.as_of || '').slice(0, 19).replace('T', ' '))}</b></div>
      <div><i>报表状态</i><b class="${isPartial ? 'flag' : ''}">${opt.frozen ? '正式版 v' + esc(opt.version) : (isPartial ? '部分数据 · 未签发' : '数据完整 · 未签发')}</b></div>
    </div>`;

  const sec = (title, no, rows) => {
    h += `<div class="sec"><h3><span class="no">${no}</span>${title}</h3><table class="rep"><tr><th style="width:38%">指标</th><th class="num">数值</th><th style="width:10%">单位</th><th style="width:30%">口径依据</th></tr>${rows}</table></div>`;
  };
  const mrow = (id, label, unit, total) => {
    const m = metricOf(rep, id);
    const src = m && m.rule_id ? esc(m.rule_id) : '—';
    return `<tr${total ? ' class="total"' : ''}><td>${label}</td><td class="num">${fmt(m)}</td><td>${unit}</td><td class="src">${src}</td></tr>`;
  };
  sec('MES 生产实绩（仅审核通过日报 ' + num(valOf(rep, 'approved_reports')) + ' 条）', CN[0],
    mrow('planned_qty', '计划量', '件') + mrow('completed_qty', '完工量', '件') +
    mrow('inspected_qty', '检验量', '件') + mrow('qualified_qty', '合格量', '件') +
    mrow('completion_rate', '计划完成率（完工 ÷ 计划）', '%', true) +
    mrow('qualified_rate', '检验合格率（合格 ÷ 检验）', '%', true));
  sec('ERP 到期工单（与 MES 分列，不做合并口径）', CN[1],
    mrow('erp_active_orders', '有效到期工单数（交期在期内 · active）', '张') +
    mrow('erp_active_order_qty', '工单量', '件'));
  h += `<div class="sec"><h3><span class="no">${CN[2]}</span>覆盖情况（应报数取自应报日历）</h3>
    <table class="rep"><tr><th>已通过</th><th>应报</th><th>未报</th><th>未通过审核</th><th style="width:34%">标注</th></tr>
    <tr><td class="num">${num(valOf(rep, 'approved_reports'))}</td><td class="num">${num(valOf(rep, 'required_days'))}</td><td class="num">${num(valOf(rep, 'missing_reports'))}</td><td class="num">${num(valOf(rep, 'unapproved_reports'))}</td>
    <td class="${isPartial ? 'flag' : ''}">${isPartial ? '部分数据（已通过 &lt; 应报）' : '数据完整'}</td></tr></table></div>`;

  if (rep.rows && rep.rows.length) {
    h += `<div class="sec"><h3><span class="no">${CN[3]}</span>缺报 / 未过审明细</h3><table class="rep"><tr><th>日期</th><th>线</th><th>编号</th><th>状态</th><th>类别</th></tr>`;
    rep.rows.forEach((r) => {
      h += `<tr><td class="mono">${esc(r.date)}</td><td>${esc(r.line_id)}</td><td class="mono small">${esc(r.report_id || '—')}</td><td>${esc(r.status)}</td><td>${esc(r.tag)}</td></tr>`;
    });
    h += `</table></div>`;
  }

  h += `<div class="docfoot"><div class="notes">`;
  (rep.rules || []).forEach((r, i) => { h += `<div><span class="n">[${i + 1}]</span>${esc(r)}</div>`; });
  h += `</div><div class="sign"><span>编制：<b>系统取数（语义层）</b></span>`;
  if (opt.frozen) h += `<span>签发：<b>${esc(opt.publisher || '')}</b>（${esc(dt(opt.publishedAt))}）</span>`;
  else h += `<span>审核：<span class="blank"></span></span><span>签发：<span class="blank"></span>（待主管确认）</span>`;
  h += `</div><div class="docstate"><span>数据版本 <b>${esc(rep.data_version || '')}</b></span><span>取数入口 <b>build_period_report</b></span><span>快照 <b>${opt.frozen ? '已冻结 v' + esc(opt.version) : '未冻结（实时预览）'}</b></span></div></div></div>`;
  return h;
}

/* ---------- 主管：实时预览 + 签发 ---------- */
function supervisorView() {
  const r = state.report;
  const myLine = me() && me().line;
  let h = `<div class="content"><div class="pagehead"><h1>生产运营报表</h1><p>按自然周 / 自然月查询；ERP 到期工单与 MES 生产实绩分列。数字来自语义层取数，签发后冻结为发布时快照。</p></div>`;
  if (state.reportErr) h += errbar(state.reportErr, 'data-retry="1"');
  h += `<div class="panel controls">
    <div class="field">报表类型 <div class="seg"><div data-k="week" class="${r.kind === 'week' ? 'on' : ''}">周报</div><div data-k="month" class="${r.kind === 'month' ? 'on' : ''}">月报</div></div></div>`;
  if (r.kind === 'week') h += `<div class="field">统计周 <input type="date" id="rweek" value="${esc(r.weekDate)}"> <span class="hint">周内任意一天，自动归到周一~周日</span></div>`;
  else h += `<div class="field">统计月 <input type="month" id="rmonth" value="${esc(r.month)}"></div>`;
  if (!myLine) h += `<div class="field">产线 <div class="seg"><div data-s="A" class="${r.line === 'A' ? 'on' : ''}">A线</div><div data-s="B" class="${r.line === 'B' ? 'on' : ''}">B线</div><div data-s="AB" class="${r.line === 'AB' ? 'on' : ''}">两线合计</div></div></div>`;
  else h += `<span class="hint">仅 ${myLine} 线（身份绑定）</span>`;
  h += `<span class="spacer"></span><button class="btn primary" id="pubbtn">签发正式版…</button></div>`;

  if (!state.reportData) h += `<div class="panel"><div class="empty">加载中…</div></div>`;
  else {
    const rep = state.reportData;
    const pubs = state.publications.filter((p) => p.period_key === currentPeriodKey(rep));
    const latest = pubs[0];
    h += `<div class="panel pubbar"><span>${latest ? `<b>本期正式版：v${latest.version}</b>　签发人 ${esc(latest.publisher)} · ${esc(dt(latest.published_at))}　<span class="link" data-viewpub="${latest.kind}|${latest.period_key}|${latest.version}">回查快照</span>` : '<b>本期正式版：尚未签发</b>　签发后统计定格，管理人员回查发布时快照；历史版本只追加、保留原统计。'}</span><span class="cite">KN-03 v1 §3.2 / §3.3</span></div>`;
    h += renderDoc(rep, { lineScope: myLine ? myLine + ' 线' : (r.line === 'AB' ? '两线合计（A / B）' : r.line + ' 线') });
  }
  h += `</div>`;
  return h;
}

function currentPeriodKey(rep) {
  const m = (rep.title || '').match(/（(\d{4}-W\d{2})）/);
  if (m) return m[1];
  const mm = (rep.title || '').match(/(\d{4}-\d{2})-\d{2} ~ (\d{4}-\d{2})-\d{2}/);
  if (mm) return mm[1];
  return '';
}

/* ---------- 管理人员：正式版回查 + 版本对比 ---------- */
function managerView() {
  let h = `<div class="content"><div class="pagehead"><h1>正式报表回查</h1><p>管理人员只读已发布正式版（发布时冻结快照），不重算实时数。可勾选两个版本对比变动。</p></div>`;
  if (state.error) h += errbar(state.error, 'data-retry="1"');
  if (!state.publications.length) return h + `<div class="panel"><div class="empty">暂无正式版本，待主管签发。</div></div></div>`;
  h += `<div class="panel" style="margin-bottom:14px"><div class="vrow" style="border-bottom:1px solid var(--line);font-weight:600;color:var(--muted);font-size:12px"><span style="width:24px"></span><span style="width:70px">版本</span><span style="width:90px">类型</span><span style="width:110px">期间</span><span>签发人 / 时间</span><span class="spacer"></span><span>操作</span></div>`;
  state.publications.forEach((p) => {
    const checked = state.compare.includes(p.version + '|' + p.period_key + '|' + p.kind);
    const sel = state.pubSel && state.pubSel.version === p.version && state.pubSel.period_key === p.period_key;
    h += `<div class="vrow${sel ? ' sel' : ''}"><input type="checkbox" class="ck" data-cmp="${p.kind}|${p.period_key}|${p.version}" ${checked ? 'checked' : ''}>
      <span class="vno" style="width:70px">v${p.version}</span><span style="width:90px">${p.kind === 'weekly' ? '周报' : '月报'}</span>
      <span class="mono" style="width:110px">${esc(p.period_key)}</span><span class="muted">${esc(p.publisher)} · ${esc(dt(p.published_at))}</span>
      <span class="spacer"></span><button class="link" data-viewpub="${p.kind}|${p.period_key}|${p.version}">查看</button></div>`;
  });
  h += `</div>`;
  if (state.compare.length === 2) h += `<div class="btnrow" style="margin-bottom:14px"><button class="btn primary" id="dobtn">对比所选两个版本</button><button class="btn" id="clrbtn">清除选择</button></div>`;
  if (state.pubPayload) {
    const p = state.pubPayload;
    h += renderDoc(p.payload, { frozen: true, version: p.version, publisher: p.publisher, publishedAt: p.published_at });
  }
  h += `</div>`;
  return h;
}

function compareView(a, b) {
  const ma = {}, mb = {};
  (a.payload.sections || []).forEach((s) => (s.metrics || []).forEach((m) => { ma[m.metric_id] = m; }));
  (b.payload.sections || []).forEach((s) => (s.metrics || []).forEach((m) => { mb[m.metric_id] = m; }));
  const ids = [...new Set([...Object.keys(ma), ...Object.keys(mb)])];
  let h = `<div class="panel doc"><div class="dochead"><h2>版本对比</h2><div class="docno">${esc(a.period_key)} · v${a.version} → v${b.version}</div></div>
    <div class="sec"><table class="rep"><tr><th style="width:40%">指标</th><th class="num">v${a.version}</th><th class="num">v${b.version}</th><th class="num">变动</th></tr>`;
  ids.forEach((id) => {
    const va = ma[id] ? ma[id].value : null, vb = mb[id] ? mb[id].value : null;
    const name = (ma[id] || mb[id]).name;
    let delta = '—', cls = '';
    if (typeof va === 'number' && typeof vb === 'number') {
      const d = vb - va;
      delta = (d > 0 ? '+' : '') + (Number.isInteger(d) ? d : d.toFixed(2));
      cls = d > 0 ? 'diff-up' : (d < 0 ? 'diff-down' : '');
    }
    h += `<tr><td>${esc(name)}</td><td class="num">${va === null ? '不适用' : fmt(ma[id])}</td><td class="num">${vb === null ? '不适用' : fmt(mb[id])}</td><td class="num ${cls}">${delta}</td></tr>`;
  });
  h += `</table></div><div class="docfoot"><div class="notes"><div>对比基于两个发布时冻结快照，不重算。变动＝后版 − 前版。</div></div></div></div>`;
  return h;
}

export function reportView() {
  return can('report.write') ? supervisorView() : managerView();
}

function openPublishModal() {
  const rep = state.reportData;
  if (!rep) { toast('请先查询报表', true); return; }
  const r = state.report;
  const partial = valOf(rep, 'partial_data');
  openModal(`<h4>签发确认 · ${kindLabel(r.kind)}</h4>
    <div class="meta" style="margin-bottom:8px">确认时保存已审核 MES + 当期 ERP 统计为正式版，关联 OA；历史保留原统计。出处 KN-03 v1 §3.2。</div>
    <div class="kv cols2" style="margin-bottom:8px">
      <div><i>期间</i><b>${esc(r.kind === 'week' ? r.weekDate : r.month)}</b></div>
      <div><i>产线</i><b>${esc(r.line === 'AB' ? '两线合计' : r.line + ' 线')}</b></div>
      <div><i>计划完成率</i><b>${rate(valOf(rep, 'completion_rate'))}</b></div>
      <div><i>检验合格率</i><b>${rate(valOf(rep, 'qualified_rate'))}</b></div>
    </div>
    ${partial ? '<div class="notice" style="margin-bottom:8px"><b>部分数据</b>　当前为部分数据，签发后仍按发布时快照定格。</div>' : ''}
    <label class="lbl">签发备注（可选）</label><input class="txt" id="pub_note" placeholder="如：第49周生产例会版">
    <div class="btnrow" style="margin-top:16px"><button class="btn primary" id="pub_ok">确认签发</button><button class="btn" id="pub_x">取消</button></div>`);
  document.getElementById('pub_x').onclick = closeModal;
  document.getElementById('pub_ok').onclick = async () => {
    const body = r.kind === 'week'
      ? { kind: 'weekly', date: r.weekDate, line: r.line === 'AB' ? null : r.line, note: document.getElementById('pub_note').value }
      : { kind: 'monthly', period: r.month, line: r.line === 'AB' ? null : r.line, note: document.getElementById('pub_note').value };
    try {
      const res = await api.publish(body);
      closeModal(); toast(res.created ? '已签发 v' + res.version : '内容与最新版一致，未产生新版本（v' + res.version + '）');
      loadPublications(); loadReport();
    } catch (e) { toast('签发被拒：' + e.message, true); }
  };
}

async function doCompare() {
  const [ka, pa, va] = state.compare[0].split('|');
  const [kb, pb, vb] = state.compare[1].split('|');
  try {
    const [a, b] = await Promise.all([api.publication(ka, pa, +va), api.publication(kb, pb, +vb)]);
    openModal(`<div style="max-height:70vh;overflow-y:auto">${compareView(a, b)}</div><div class="btnrow" style="margin-top:14px"><button class="btn" id="cmp_x">关闭</button></div>`);
    document.getElementById('cmp_x').onclick = closeModal;
  } catch (e) { toast('对比失败：' + e.message, true); }
}

export function bindReport(root) {
  root.querySelectorAll('[data-retry]').forEach((b) => b.onclick = () => loadReport());
  root.querySelectorAll('[data-k]').forEach((d) => d.onclick = () => { state.report.kind = d.dataset.k; loadReport(); set({}); });
  root.querySelectorAll('[data-s]').forEach((d) => d.onclick = () => { state.report.line = d.dataset.s; loadReport(); set({}); });
  const rw = root.querySelector('#rweek'); if (rw) rw.onchange = () => { state.report.weekDate = rw.value; loadReport(); };
  const rm = root.querySelector('#rmonth'); if (rm) rm.onchange = () => { state.report.month = rm.value; loadReport(); };
  const pb = root.querySelector('#pubbtn'); if (pb) pb.onclick = openPublishModal;
  root.querySelectorAll('[data-viewpub]').forEach((b) => b.onclick = () => {
    const [kind, key, ver] = b.dataset.viewpub.split('|');
    loadPublication({ kind, period_key: key, version: +ver });
  });
  root.querySelectorAll('[data-cmp]').forEach((c) => c.onchange = () => {
    const key = c.dataset.cmp;
    let arr = state.compare.filter((x) => x !== key);
    if (c.checked) arr.push(key);
    if (arr.length > 2) arr = arr.slice(-2);
    set({ compare: arr });
  });
  const doBtn = root.querySelector('#dobtn'); if (doBtn) doBtn.onclick = doCompare;
  const clr = root.querySelector('#clrbtn'); if (clr) clr.onclick = () => set({ compare: [] });
}