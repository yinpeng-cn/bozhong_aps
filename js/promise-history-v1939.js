(() => {
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const ui = window.promiseUI;
  if (!ui) return;

  const records = ui.records();
  const clone = r => JSON.parse(JSON.stringify(r));
  const esc = v => String(v ?? '').replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
  const workflowTone = s => s === '待确认' ? 'ok' : s === '待评估' ? 'neutral' : s === '评估中' ? 'blue' : 'warn';
  const dataTone = s => s === '结果有效' ? 'ok' : s === '数据已变化' ? 'warn' : 'neutral';
  const workflowOf = r => {
    if (r[17]) return r[17];
    if (r[13] === '数据已变化') return '需重新评估';
    if (r[8] === '未试排' && /尚未|待系统校验|待评估/.test(`${r[7]} ${r[12]}`)) return '待评估';
    return '待确认';
  };
  const versionOf = r => r[18] || 'V1';
  const evaluationIdOf = r => r.evaluationId || '';
  const setWorkflow = (r, state) => { r[17] = state; };
  const nextVersion = v => `V${Math.max(1, Number(String(v || 'V1').replace(/\D/g, '')) + 1)}`;
  const pad = n => String(n).padStart(2, '0');
  const nowText = () => {
    const clock = new Date();
    return `${clock.getFullYear()}-${pad(clock.getMonth()+1)}-${pad(clock.getDate())} ${pad(clock.getHours())}:${pad(clock.getMinutes())}`;
  };
  const shortDueFinish = due => {
    const m = String(due || '').match(/^(\d{2})-(\d{2})$/);
    if (!m) return '—';
    const d = new Date(new Date().getFullYear(), +m[1]-1, +m[2], 16, 0, 0);
    d.setDate(d.getDate()-1);
    return `${pad(d.getMonth()+1)}-${pad(d.getDate())} 16:00`;
  };

  records.forEach(r => {
    r[17] = workflowOf(r);
    r[18] = versionOf(r);
  });

  const mkArchived = (id, customer, grade, product, qty, due, result, finish, reason, created, version, status, archivedAt, linkedOrder = '—', closeReason = '—') => ({
    record:[id, customer, grade, product, qty, due, '可制造', '已齐套', result === '可生产但会延期' ? '延期1天' : '可按期', result, finish, due, reason, '结果有效', created, `X${id.replace(/\D/g,'').slice(-8)}`, '历史询单', status, version],
    version, status, archivedAt, linkedOrder, closeReason, evaluator:(window.BZCurrentUser?.displayName||'—')
  });

  const history = [];

  function archiveSnapshot(r, status, extra = {}) {
    history.unshift({
      record: clone(r),
      version: versionOf(r),
      status,
      archivedAt: extra.archivedAt || nowText(),
      linkedOrder: extra.linkedOrder || '—',
      closeReason: extra.closeReason || '—',
      evaluator: extra.evaluator || (window.BZCurrentUser?.displayName||'—')
    });
  }

  function removeActive(r) {
    const i = records.indexOf(r);
    if (i >= 0) records.splice(i, 1);
    ui.metrics?.();
    ui.filter?.();
  }

  function patchHeader() {
    const th = $('#promise .promise-list thead th');
    if (th) th.textContent = '评估单号 / 状态';
    const historyBtn = $$('#promise .tools button').find(b => b.textContent.trim() === '评估记录');
    if (historyBtn) {
      historyBtn.id = 'promiseHistoryBtn';
      historyBtn.onclick = openHistory;
    }
  }

  function patchRows() {
    const tbody = $('#promiseOrders');
    if (!tbody) return;
    $$('#promiseOrders tr').forEach(tr => {
      const id = tr.querySelector('td:first-child b')?.textContent?.trim();
      if (!id) return;
      const r = records.find(x => x[0] === id);
      if (!r) return;
      const wf = workflowOf(r);
      const firstSmall = tr.querySelector('td:first-child small');
      const key = `${wf}|${r[13]}|${versionOf(r)}`;
      if (firstSmall && firstSmall.dataset.workflowKey !== key) {
        firstSmall.dataset.workflowKey = key;
        firstSmall.innerHTML = `<span class="workflow-chip ${workflowTone(wf)}">${esc(wf)}</span><span class="tag ${dataTone(r[13])}">${esc(r[13])}</span><em class="eval-version">${esc(versionOf(r))}</em>`;
      }
      const action = tr.querySelector('.reevaluate');
      if (!action) return;
      let mode = 'process', label = '业务处理';
      if (wf === '待评估') { mode = 'evaluate'; label = '评估'; }
      if (wf === '需重新评估') { mode = 'reevaluate'; label = '重评'; }
      if (wf === '评估中') { mode = 'running'; label = '评估中'; }
      if (action.dataset.workflowMode !== mode) {
        action.dataset.workflowMode = mode;
        action.textContent = label;
        action.disabled = mode === 'running';
        action.onclick = e => {
          e.preventDefault(); e.stopPropagation();
          if (mode === 'process') openProcess(r);
          else if (mode !== 'running') runEvaluation([r]);
        };
      }
    });
    updateTabCounts();
  }

  function updateTabCounts() {
    const total = records.length;
    const action = records.filter(r => workflowOf(r) !== '待确认' || r[9] !== '可按期生产').length;
    const changed = records.filter(r => r[13] === '数据已变化').length;
    if ($('#promiseTotal')) $('#promiseTotal').textContent = total;
    if ($('#promiseActionCount')) $('#promiseActionCount').textContent = action;
    if ($('#promiseChangedCount')) $('#promiseChangedCount').textContent = changed;
  }

  function ensureHistoryUI() {
    if ($('#promiseHistoryDrawer')) return;
    document.body.insertAdjacentHTML('beforeend', `
      <div class="promise-history-mask" id="promiseHistoryMask"></div>
      <aside class="promise-history-drawer" id="promiseHistoryDrawer">
        <header><div><h2>评估记录</h2><p>保存历史评估版本及已闭环询单；主列表仅保留当前待处理评估单。</p></div><button class="promise-history-close">×</button></header>
        <div class="promise-history-tabs" id="promiseHistoryTabs"><button class="on" data-status="">全部</button><button data-status="历史版本">历史版本</button><button data-status="已转订单">已转订单</button><button data-status="已关闭">已关闭</button></div>
        <div class="promise-history-body"><div class="history-note"><b>归档规则</b><span>重新评估：旧版本自动进入记录；ERP正式订单关联完成：状态变为“已转订单”并从主列表退出；客户取消/业务终止：状态变为“已关闭”并从主列表退出。</span></div><div class="tablebox"><table class="promise-history-table"><thead><tr><th>评估单号 / 版本</th><th>客户 / 产品</th><th>评估结论</th><th>最早完工 / 客户交期</th><th>评估时间</th><th>归档状态</th><th>关联订单 / 关闭原因</th><th>操作</th></tr></thead><tbody id="promiseHistoryRows"></tbody></table></div></div>
      </aside>
      <div class="promise-process-mask" id="promiseProcessMask"></div>
      <section class="promise-process-dialog" id="promiseProcessDialog"></section>
      <div class="promise-history-detail-mask" id="promiseHistoryDetailMask"></div>
      <section class="promise-history-detail" id="promiseHistoryDetail"></section>`);
    $('.promise-history-close').onclick = closeHistory;
    $('#promiseHistoryMask').onclick = closeHistory;
    $$('#promiseHistoryTabs button').forEach(b => b.onclick = () => {
      $$('#promiseHistoryTabs button').forEach(x => x.classList.remove('on')); b.classList.add('on'); renderHistory(b.dataset.status);
    });
    $('#promiseProcessMask').onclick = closeProcess;
    $('#promiseHistoryDetailMask').onclick = closeHistoryDetail;
  }

  function openHistory() {
    ensureHistoryUI();
    renderHistory('');
    $('#promiseHistoryMask').classList.add('show');
    $('#promiseHistoryDrawer').classList.add('show');
  }
  function closeHistory() {
    $('#promiseHistoryMask')?.classList.remove('show');
    $('#promiseHistoryDrawer')?.classList.remove('show');
  }
  function renderHistory(status = '') {
    ensureHistoryUI();
    const list = history.filter(h => !status || h.status === status).sort((a,b) => String(b.archivedAt).localeCompare(String(a.archivedAt)));
    $('#promiseHistoryRows').innerHTML = list.length ? list.map((h,i) => {
      const r = h.record;
      const idx = history.indexOf(h);
      const linkText = h.status === '已转订单' ? h.linkedOrder : h.status === '已关闭' ? h.closeReason : '—';
      return `<tr><td><b>${esc(r[0])}</b><small>${esc(h.version)}</small></td><td>${esc(r[1])}<small>${esc(r[3])} · ${esc(r[4])}件</small></td><td><span class="tag ${r[9] === '可按期生产' ? 'ok' : r[9] === '条件可生产' ? 'warn' : r[9] === '暂无法判断' ? 'neutral' : 'danger'}">${esc(r[9])}</span></td><td>${esc(r[10])}<small>要求 ${esc(r[5])}</small></td><td>${esc(r[14] || '—')}<small>归档 ${esc(h.archivedAt)}</small></td><td><span class="history-status ${h.status === '已转订单' ? 'done' : h.status === '已关闭' ? 'closed' : 'version'}">${esc(h.status)}</span></td><td>${esc(linkText)}</td><td><button class="op history-detail-btn" data-index="${idx}">查看快照</button></td></tr>`;
    }).join('') : '<tr><td colspan="8" class="empty-row">暂无符合条件的评估记录</td></tr>';
    $$('.history-detail-btn').forEach(b => b.onclick = () => openHistoryDetail(history[+b.dataset.index]));
  }

  function openHistoryDetail(entry) {
    ensureHistoryUI();
    const r = entry.record;
    const title = entry.status === '已转订单' ? `关联生产订单 ${entry.linkedOrder}` : entry.status === '已关闭' ? `关闭原因：${entry.closeReason}` : '重新评估产生的历史版本';
    $('#promiseHistoryDetail').innerHTML = `<header><div><h2>${esc(r[0])} · ${esc(entry.version)}</h2><p>${esc(entry.status)} · ${esc(entry.archivedAt)}</p></div><button class="history-detail-close">×</button></header><div class="history-detail-body"><section class="history-summary"><span><small>客户 / 等级</small><b>${esc(r[1])} · ${esc(r[2])}级</b></span><span><small>产品 / 数量</small><b>${esc(r[3])} · ${esc(r[4])}件</b></span><span><small>评估结论</small><b>${esc(r[9])}</b></span><span><small>最早完工 / 客户交期</small><b>${esc(r[10])} / ${esc(r[5])}</b></span></section><section class="history-snapshot"><h3>当时评估快照</h3><div><p><small>制造可行性</small><b>${esc(r[6])}</b></p><p><small>物料状态</small><b>${esc(r[7])}</b></p><p><small>有限产能试排</small><b>${esc(r[8])}</b></p><p><small>数据状态</small><b>${esc(r[13])}</b></p><p class="full"><small>主要原因</small><b>${esc(r[12])}</b></p><p class="full"><small>归档说明</small><b>${esc(title)}</b></p></div></section><p class="history-lock-note">历史记录只读，不覆盖当前执行数据；重新评估、转订单或关闭均形成新的可追溯节点。</p></div>`;
    $('.history-detail-close').onclick = closeHistoryDetail;
    $('#promiseHistoryDetailMask').classList.add('show');
    $('#promiseHistoryDetail').classList.add('show');
  }
  function closeHistoryDetail() {
    $('#promiseHistoryDetailMask')?.classList.remove('show');
    $('#promiseHistoryDetail')?.classList.remove('show');
  }

  async function openProcess(r) {
    ensureHistoryUI();
    const wf = workflowOf(r);
    if (wf !== '待确认') { window.promiseUI.notify?.('当前评估单尚未进入业务确认节点'); return; }
    $('#promiseProcessDialog').innerHTML = `<header><div><h2>${esc(r[0])} · 业务确认</h2><p>评估已完成，只有业务闭环后才从主列表移入“评估记录”。</p></div><button class="process-close">×</button></header><div class="process-body"><div class="process-summary"><span><small>客户</small><b>${esc(r[1])}</b></span><span><small>评估结论</small><b>${esc(r[9])}</b></span><span><small>客户要求交期</small><b>${esc(r[5])}</b></span></div><label class="process-choice on"><input type="radio" name="promiseOutcome" value="order" checked><span><b>客户确认下单 / 已转订单</b><small>ERP已生成正式生产订单并同步到APS后，关联订单号并归档。</small></span></label><div class="process-fields" id="orderFields"><label>ERP生产订单号 <em>*</em><input id="linkedProductionOrder" list="linkedProductionOrderOptions" placeholder="输入订单号、产品或客户搜索"></label><datalist id="linkedProductionOrderOptions"></datalist><p>输入关键词后从后端已同步订单中选择；尚未同步的 ERP 订单可直接输入。</p></div><label class="process-choice"><input type="radio" name="promiseOutcome" value="close"><span><b>客户取消 / 业务终止</b><small>询单不再继续推进，填写关闭原因后归档。</small></span></label><div class="process-fields hide" id="closeFields"><label>关闭原因 <em>*</em><select id="promiseCloseReason"><option value="">请选择</option><option>客户取消</option><option>价格原因</option><option>交期无法接受</option><option>工艺不可制造</option><option>重复询单</option><option>其他</option></select></label></div></div><footer><button class="outline process-close">取消</button><button class="primary" id="confirmPromiseProcess">确认并归档</button></footer>`;
    try {
      const result = await (window.BZApi?.allOrders ? window.BZApi.allOrders() : window.BZApi?.orders?.({page:1,page_size:100}));
      const picker = $('#linkedProductionOrderOptions');
      const related = (result?.items || []).filter(o => !r[3] || String(o.c_product_id || '').includes(String(r[3])) || String(o.c_customer_id || '').includes(String(r[1])));
      if (picker) picker.innerHTML = related.map(o => `<option value="${esc(o.c_order_no || o.c_order_id)}" label="${esc(o.c_product_id || '')} · ${esc(o.n_order_quantity || '')}件"></option>`).join('');
    } catch (error) {
      const picker = $('#linkedProductionOrderOptions');
      if (picker) picker.innerHTML = '';
    }
    $$('.process-close').forEach(b => b.onclick = closeProcess);
    $$('input[name="promiseOutcome"]').forEach(input => input.onchange = () => {
      const order = $('input[name="promiseOutcome"]:checked').value === 'order';
      $('#orderFields').classList.toggle('hide', !order); $('#closeFields').classList.toggle('hide', order);
      $$('.process-choice').forEach(x => x.classList.toggle('on', x.querySelector('input').checked));
    });
    $('#confirmPromiseProcess').onclick = async () => {
      const outcome = $('input[name="promiseOutcome"]:checked').value;
      if (outcome === 'order') {
        const orderNo = $('#linkedProductionOrder').value.trim();
        if (!orderNo) { window.promiseUI.notify?.('请先填写ERP生产订单号'); $('#linkedProductionOrder').focus(); return; }
        archiveSnapshot(r, '已转订单', {linkedOrder: orderNo});
        try { const evaluationId=evaluationIdOf(r); if (evaluationId) await window.BZApi?.request(`/aps/evaluations/${encodeURIComponent(evaluationId)}/archive`, {method:'POST', body:JSON.stringify({status:'已转订单',linkedOrder:orderNo})}); await window.BZBackendHydration?.refresh?.(); } catch (error) { window.promiseUI.notify?.(error.message||'归档失败'); return; }
        removeActive(r); closeProcess(); window.promiseUI.notify?.(`${r[0]} 已关联 ${orderNo}，并移入评估记录`);
      } else {
        const reason = $('#promiseCloseReason').value;
        if (!reason) { window.promiseUI.notify?.('请选择关闭原因'); return; }
        archiveSnapshot(r, '已关闭', {closeReason: reason});
        try { const evaluationId=evaluationIdOf(r); if (evaluationId) await window.BZApi?.request(`/aps/evaluations/${encodeURIComponent(evaluationId)}/archive`, {method:'POST', body:JSON.stringify({status:'已关闭',closeReason:reason})}); await window.BZBackendHydration?.refresh?.(); } catch (error) { window.promiseUI.notify?.(error.message||'归档失败'); return; }
        removeActive(r); closeProcess(); window.promiseUI.notify?.(`${r[0]} 已关闭并移入评估记录`);
      }
    };
    $('#promiseProcessMask').classList.add('show'); $('#promiseProcessDialog').classList.add('show');
  }
  function closeProcess() { $('#promiseProcessMask')?.classList.remove('show'); $('#promiseProcessDialog')?.classList.remove('show'); }

  function prepareEvaluation(r) {
    const wf = workflowOf(r);
    if (wf !== '待评估') {
      archiveSnapshot(r, '历史版本');
      const evaluationId=evaluationIdOf(r); if (evaluationId) window.BZApi?.request(`/aps/evaluations/${encodeURIComponent(evaluationId)}/archive`, {method:'POST', body:JSON.stringify({status:'历史版本'})}).catch(()=>{});
      r[18] = nextVersion(versionOf(r));
    }
    setWorkflow(r, '评估中');
  }
  window.addEventListener('bz:backend-data-refreshed', e => {
    const items = e.detail?.evaluations || [];
    history.splice(0, history.length, ...items.filter(x=>x.archive_status).map(x=>({record:x.record||[],version:x.version||'V1',status:x.archive_status,archivedAt:x.archived_at||x.d_create_time,linkedOrder:x.linked_order||'—',closeReason:x.close_reason||'—',evaluator:x.evaluator||'—'})));
    renderHistory?.('');
  });
  function completeEvaluation(r) {
    if (r[7] === '待系统校验') r[7] = '已齐套';
    if (r[8] === '未试排' && r[6] === '可制造' && r[7] === '已齐套') {
      r[8] = '可按期'; r[9] = '可按期生产'; r[10] = shortDueFinish(r[5]); r[11] = r[5];
      r[12] = '系统已完成制造、物料、有限产能和交期四层评估，当前约束满足客户要求交期';
    }
    r[13] = r[13] === '数据已变化' ? '结果有效' : r[13];
    setWorkflow(r, '待确认');
  }
  function runEvaluation(targets) {
    targets = (targets || []).filter(Boolean);
    if (!targets.length) { window.promiseUI.notify?.('当前没有需要评估或重新评估的记录'); return; }
    targets.forEach(prepareEvaluation);
    ui.filter?.();
    const modal = $('#modal'), view = $('#view');
    modal.classList.add('show'); view.classList.add('hide');
    $('#modalTitle').textContent = targets.length > 1 ? `批量可承诺评估中 · ${targets.length}单` : `${targets[0][0]} 可承诺评估中`;
    $('#modalText').textContent = '正在校验工艺、物料、有限产能和交期承诺，并保存版本快照';
    let p = 0; $('#bar').style.width = '0';
    const timer = setInterval(() => {
      p += 25; $('#bar').style.width = p + '%';
      if (p >= 100) {
        clearInterval(timer); targets.forEach(completeEvaluation);
        $('#modalTitle').textContent = '可承诺评估已完成';
        $('#modalText').textContent = '新评估版本已生成；原评估版本已保留在“评估记录”中';
        ui.metrics?.(); ui.filter?.();
        setTimeout(() => { modal.classList.remove('show'); window.promiseUI.notify?.('评估完成，当前版本进入待确认；旧版本已归档'); }, 500);
      }
    }, 180);
  }

  const oldAdd = ui.addRecord;
  ui.addRecord = r => {
    if (!r[17]) r[17] = (r[8] === '未试排' && /尚未|待系统校验/.test(`${r[7]} ${r[12]}`)) ? '待评估' : '待确认';
    if (!r[18]) r[18] = 'V1';
    oldAdd(r);
    setTimeout(patchRows, 0);
  };

  function overrideBatch() {
    const btn = $('#batchEvaluate');
    if (!btn) return;
    btn.onclick = () => runEvaluation(records.filter(r => ['待评估','需重新评估'].includes(workflowOf(r))));
  }

  const tbody = $('#promiseOrders');
  if (tbody) new MutationObserver(() => setTimeout(patchRows, 0)).observe(tbody, {childList:true, subtree:true});
  const drawerBody = $('#drawerBody');
  if (drawerBody) new MutationObserver(() => {
    const btn = $('.drawer .reevaluate');
    if (!btn) return;
    const id = ($('#drawerTitle')?.textContent || '').split('·')[0].trim();
    const r = records.find(x => x[0] === id);
    if (r && btn.dataset.historyPatchId !== id) {
      btn.dataset.historyPatchId = id;
      if (btn.textContent !== '重新评估并保留旧版本') btn.textContent = '重新评估并保留旧版本';
      btn.onclick = () => runEvaluation([r]);
    }
  }).observe(drawerBody, {childList:true, subtree:true});

  patchHeader(); overrideBatch(); ensureHistoryUI(); patchRows();
})();
