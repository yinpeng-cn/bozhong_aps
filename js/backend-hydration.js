/* 将后端正式版本、任务、风险和滚动数据灌入博众原型页面。 */
(function () {
  const api = () => window.BZApi;
  const hasToken = () => !!window.localStorage.getItem('bz.accessToken');
  const esc = value => String(value ?? '—').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const fmt = value => value ? String(value).replace('T', ' ').slice(0, 16) : '—';
  const shortDateTime = value => {
    const match = String(value || '').match(/(?:\d{4}-)?(\d{2})-(\d{2})T?(\d{2}):(\d{2})/);
    return match ? `${Number(match[1])}/${Number(match[2])} ${match[3]}:${match[4]}` : (value || '—');
  };
  const riskReason = item => {
    const data = item?.j_impact_data || {};
    if (item?.c_reason_code === 'DUE_LATE' && (data.plannedEnd || data.dueTime)) {
      return `晚于客户交期（${shortDateTime(data.plannedEnd)} > ${shortDateTime(data.dueTime)}）`;
    }
    return data.reasonText || ({
      SCHEDULE_CONFLICT: '排程约束未满足',
    }[item?.c_reason_code] || item?.c_reason_code || '—');
  };
  const riskImpact = item => {
    const label = item?.c_process_name || item?.c_resource_id;
    if (label) return label;
    const process = String(item?.c_order_process_id || '');
    const task = String(item?.c_task_id || '');
    return [process ? `工序…${process.slice(-8)}` : '', task ? `任务…${task.slice(-8)}` : ''].filter(Boolean).join(' / ') || '—';
  };
  const riskRecommendation = item => {
    const process = item?.c_process_name || '该工序';
    const resource = item?.c_resource_id;
    const materialReady = String(item?.c_material_ready_status || '').toUpperCase();
    const resourceCheck = resource ? `校验${resource}能力/工装占用` : '校验设备能力/工装占用';
    const calendarCheck = '按车间班次重排';
    if (materialReady && !['READY', '齐套', '已齐套'].includes(materialReady)) return `先处理缺料并完成齐套；${resourceCheck}；${calendarCheck}`;
    if (item?.c_reason_code === 'DUE_LATE') return `前移${process}；${resourceCheck}；${calendarCheck}，必要时启用加班`;
    if (item?.c_reason_code === 'SCHEDULE_CONFLICT') return `${resourceCheck}；校验工序先后；${calendarCheck}`;
    if (item?.c_reason_code === 'MATERIAL_SHORTAGE') return `先处理缺料并完成齐套；${resourceCheck}；${calendarCheck}`;
    return item?.j_impact_data?.reasonText || '查看约束明细后调整排产';
  };
  const riskRecommendationLines = item => {
    const process = item?.c_process_name || '该工序';
    const resource = item?.c_resource_id;
    const materialReady = String(item?.c_material_ready_status || '').toUpperCase();
    if (materialReady && !['READY', '齐套', '已齐套'].includes(materialReady)) return ['物料：先处理缺料并完成齐套', `资源：${resource || '设备'}能力与工装占用校验`, '排程：按车间班次重新计算'];
    if (item?.c_reason_code === 'DUE_LATE') return [`工序：前移${process}`, `资源：${resource || '设备'}能力与工装占用校验`, '日历：按车间有效班次重排', '交期：必要时启用加班'];
    if (item?.c_reason_code === 'SCHEDULE_CONFLICT') return [`资源：${resource || '设备'}能力与工装占用校验`, `工艺：校验${process}前后工序`, '日历：按车间有效班次重排'];
    if (item?.c_reason_code === 'MATERIAL_SHORTAGE') return ['物料：先处理缺料并完成齐套', `资源：${resource || '设备'}能力与工装占用校验`, '排程：按车间班次重新计算'];
    return ['查看约束明细后调整排产'];
  };
  const riskRecommendationHtml = item => {
    const lines = riskRecommendationLines(item);
    const rows = [lines.slice(0, 2), lines.slice(2)].filter(row => row.length);
    return rows.map(row => esc(row.join('；'))).join('<br>');
  };
  const riskActionOptions = item => {
    const code=String(item?.c_reason_code||'').toUpperCase();
    const type=String(item?.c_risk_type||'');
    if (code==='DUE_LATE' || type.includes('交期')) return [{type:'overtime',label:'设置加班'},{type:'device',label:'增加设备'}];
    if (code==='MATERIAL_SHORTAGE' || type.includes('物料')) return [{type:'material',label:'催料跟踪'},{type:'material-release',label:'授权缺料排程'}];
    if (type.includes('报工')) return [{type:'report',label:'催报工'},{type:'rolling',label:'进入滚动计划'}];
    return [{type:'device',label:'增加设备'},{type:'sequence',label:'调整顺序'}];
  };
  const notify = message => window.toast?.(message);

  function renderRisk(items, version) {
    const body = document.querySelector('#risks');
    if (!body) return;
    const scoped = (items || []).filter(item => !version || item.c_schedule_version_id === version.c_schedule_version_id);
    window.BZBackendRiskSnapshot = {items: scoped, version};
    window.BZBackendRiskRenderer = () => renderRisk(scoped, version);
    const q=(document.querySelector('#riskSearch')?.value||'').trim().toLowerCase();
    const level=document.querySelector('#riskLevelFilter')?.value||'';
    const type=document.querySelector('#riskTypeFilter')?.value||'';
    const visible=scoped.filter(item=>(!level||item.c_risk_level===level)&&(!type||item.c_risk_type===type)&&(!q||[item.c_risk_type,item.c_order_id,item.c_order_process_id,item.c_reason_code,item.c_owner_id,JSON.stringify(item.j_impact_data||{})].join(' ').toLowerCase().includes(q)));
    const riskNav = document.querySelector('#riskNavCount');
    if (riskNav) riskNav.textContent = String(scoped.filter(item => item.c_risk_status === 'open').length);
    body.innerHTML = visible.length ? visible.map(item => `<tr data-risk-id="${esc(item.c_risk_id)}">
      <td><span class="tag ${item.c_risk_level === '高' ? 'danger' : 'warn'}">${esc(item.c_risk_level)}</span></td>
      <td>${esc(item.c_risk_type)}</td><td>${esc(item.c_order_id)}</td>
      <td title="${esc(`${item.c_process_name || ''}${item.c_resource_id ? ` / ${item.c_resource_id}` : ''}`)}">${esc(riskImpact(item))}</td>
      <td>${esc(riskReason(item))}</td><td>${esc(shortDateTime(item.j_impact_data?.plannedEnd))}</td>
      <td class="risk-recommendation" title="${esc(riskRecommendation(item))}">${riskRecommendationHtml(item)}</td><td>${esc(item.c_owner_id || '待分派')}</td>
      <td>${esc(fmt(item.d_closed_time))}</td><td>${item.c_risk_status === 'closed' ? '已关闭' : item.c_risk_status === 'processing' ? '处理中' : '待确认'}</td>
      <td><div class="risk-backend-actions">${item.c_risk_status !== 'closed' ? riskActionOptions(item).map(action=>`<button class="op risk-backend-action" data-risk-id="${esc(item.c_risk_id)}" data-risk-action="${esc(action.type)}">${esc(action.label)}</button>`).join('') : ''}${item.c_risk_status === 'open' ? `<button class="text-btn bz-close-risk" data-risk-id="${esc(item.c_risk_id)}">关闭</button>` : ''}</div></td>
    </tr>`).join('') : '<tr><td colspan="12" class="risk-empty">当前后端正式排产版本暂无风险数据</td></tr>';
    document.querySelector('#riskFilterCount')?.replaceChildren(document.createTextNode(`当前显示 ${visible.length} / ${scoped.length} 条`));
    document.querySelector('#riskVersionText')?.replaceChildren(document.createTextNode(version?.c_schedule_version_no || '—'));
    document.querySelector('#riskVersionScope')?.replaceChildren(document.createTextNode(`仅展示当前采纳版本 ${version?.c_schedule_version_no || '—'} 对应风险`));
    body.querySelectorAll('.bz-close-risk').forEach(button => button.addEventListener('click', async () => {
      try { await api().request(`/aps/risks/${button.dataset.riskId}/close`, {method: 'POST', body: '{}'}); notify('风险已关闭'); await refresh(); }
      catch (error) { notify(error.message || '关闭风险失败'); }
    }));
    body.querySelectorAll('.risk-backend-action').forEach(button => button.addEventListener('click', () => {
      const item=scoped.find(row=>String(row.c_risk_id)===String(button.dataset.riskId));
      if (item) window.BZRiskActions?.openBackend?.(item, {type:button.dataset.riskAction,label:button.textContent.trim()});
    }));
  }

  function renderTasks(tasks, version, actualItems = []) {
    document.querySelector('#resultVersionText')?.replaceChildren(document.createTextNode(version?.c_schedule_version_no || '—'));
    const periodValues=(tasks||[]).flatMap(task=>[task.d_plan_start_time,task.d_plan_end_time]).filter(Boolean).map(value=>String(value).replace('T',' ').slice(0,16)).sort();
    document.querySelector('#resultPeriod')?.replaceChildren(document.createTextNode(periodValues.length ? `排程周期：${periodValues[0]} — ${periodValues[periodValues.length-1]}` : '排程周期：暂无排产任务'));
    const gantt = document.querySelector('#loadGantt');
    if (gantt) {
      gantt.innerHTML = tasks?.length ? tasks.map(task => `<div class="load-gantt-row bz-backend-task" data-task-id="${esc(task.c_task_id)}" data-expected-version="${esc(task.n_expected_version || 1)}">
        <div class="load-gantt-label"><b>${esc(task.c_order_no || task.c_order_id)}</b><small>${esc(task.c_route_process_path || task.c_process_name || task.c_order_process_id)}</small></div>
        <div class="load-gantt-track"><span class="task-bar normal" style="min-width:120px"><b>${esc(task.c_resource_id || '待分配')}</b><small>${esc(fmt(task.d_plan_start_time))} — ${esc(fmt(task.d_plan_end_time))}</small></span></div>
      </div>`).join('') : '<div class="empty-row">当前后端正式排产版本暂无任务</div>';
    }
    const actual = document.querySelector('#actualRows');
    if (actual) {
        const actualByTask = new Map((actualItems || []).map(item => [item.c_task_id, item]));
        actual.innerHTML = tasks?.length ? tasks.map(task => { const item=actualByTask.get(task.c_task_id)||{}; const plan=Number(item.n_plan_quantity ?? task.n_plan_quantity ?? 0); const done=item.has_report===false||item.actual_quantity == null ? null : Number(item.actual_quantity); const completed=(item.c_task_status||task.c_task_status)==='completed'||(done!==null&&plan>0&&plan-done<=300); const rolling=completed||done===null?0:item.rolling_quantity == null ? Math.max(0,plan-done) : Number(item.rolling_quantity); const status=completed?'按计划完成':done==null?'待报工':'未完成'; return `<tr><td><input type="checkbox" data-task-id="${esc(task.c_task_id)}" ${rolling>0?'':'disabled'}></td><td>${esc(status)}</td><td>${esc(task.c_order_no || task.c_order_id)}</td><td>${esc(task.c_route_process_path || task.c_process_name || task.c_order_process_id)} / ${esc(task.c_resource_id || '—')}</td><td>${esc(fmt(task.d_plan_start_time))} — ${esc(fmt(task.d_plan_end_time))}</td><td>${plan.toLocaleString()}</td><td>${done==null?'待确认':done.toLocaleString()}</td><td>${rolling?rolling.toLocaleString():'—'}</td><td>${done==null?'等待执行实绩':status}</td><td>${rolling?'可滚动':'已冻结'}</td></tr>`; }).join('') : '<tr><td colspan="10" class="empty-row">当前后端正式排产版本暂无任务</td></tr>';
    }
    document.querySelector('#actualBaseline')?.replaceChildren(document.createTextNode(`当前计划 ${version?.c_schedule_version_no || '—'} · 后端正式版本`));
  }

  let auditItems=[];
  const actionMatch=(row,filter)=>{
    if(!filter)return true;
    const code=String(row.c_action_code||'').toLowerCase();
    if(filter==='publish')return code.includes('publish')||code.includes('adopt');
    if(filter==='adjust')return code.includes('adjust')||code.includes('rollback');
    if(filter==='lock')return code.includes('lock')||code.includes('unlock');
    if(filter==='push')return code.includes('push')||code.includes('dispatch');
    if(filter==='compensate')return code.includes('compensation')||code.includes('retry');
    if(filter==='permission')return code.includes('permission')||String(row.c_business_type||'').toLowerCase().includes('permission');
    return true;
  };
  function renderAudit(items=auditItems) {
    auditItems=Array.isArray(items)?items:auditItems;
    const body=document.querySelector('#auditRows'); if(!body)return;
    const module=document.querySelector('#auditModuleFilter')?.value||'';
    const action=document.querySelector('#auditActionFilter')?.value||'';
    const keyword=(document.querySelector('#auditSearch')?.value||'').trim().toLowerCase();
    const filtered=auditItems.filter(row=>{
      const type=String(row.c_business_type||'').toLowerCase();
      const text=[row.c_business_type,row.c_action_code,row.c_business_id,row.c_operator_id,JSON.stringify(row.j_after_data||{})].join(' ').toLowerCase();
      return (!module||type===module||type.includes(module))&&actionMatch(row,action)&&(!keyword||text.includes(keyword));
    });
    body.innerHTML=filtered.length?filtered.map(row=>`<tr><td>${esc(fmt(row.d_create_time))}</td><td>${esc(row.c_business_type||'—')}</td><td>${esc(row.c_action_code||'—')}</td><td>${esc(row.c_business_id||'—')}</td><td>${esc(JSON.stringify(row.j_after_data||{}))}</td><td>${esc(row.c_operator_id||'—')}</td><td><span class="tag ${row.c_result_status==='success'?'ok':'warn'}">${row.c_result_status==='success'?'成功':'失败'}</span></td></tr>`).join(''):'<tr><td colspan="7" class="empty-row">当前筛选条件下暂无审计记录</td></tr>';
  }
  ['#auditModuleFilter','#auditActionFilter','#auditSearch'].forEach(selector=>{
    const node=document.querySelector(selector); if(!node||node.dataset.auditBound)return;
    node.dataset.auditBound='1'; node.addEventListener(node.tagName==='INPUT'?'input':'change',()=>renderAudit());
  });

  // 生产计划池按目标页读取；排程等业务动作仍保留 page_size:100 的全量读取。
  const poolState = {page: 0, total: 0, overallTotal: 0, unlockedTotal: 0, lockedTotal: 0, lockStatus: 'unlocked', search: '', pageSize: 20, loading: false, hasMore: true, resetToken: 0};
  const poolTotal = () => poolState.total;
  const poolTable = () => document.querySelector('#pool .tablebox');
  async function loadPoolPage(page = 1, pageSize = poolState.pageSize) {
    // 每次导航拥有独立序号，较早请求的晚到响应不能覆盖最新页。
    const token = ++poolState.resetToken;
    poolState.loading = true;
    try {
      const result = await api().orders({page, page_size: pageSize, ...(poolState.lockStatus ? {lock_status: poolState.lockStatus} : {}), ...(poolState.search ? {search: poolState.search} : {})});
      if (token !== poolState.resetToken) return;
      const items = Array.isArray(result.items) ? result.items : [];
      poolState.page = page;
      poolState.pageSize = pageSize;
      poolState.total = Number(result.total ?? items.length) || 0;
      poolState.overallTotal = Number(result.overallTotal ?? poolState.total) || 0;
      poolState.unlockedTotal = Number(result.unlockedTotal ?? poolState.unlockedTotal) || 0;
      poolState.lockedTotal = Number(result.lockedTotal ?? poolState.lockedTotal) || 0;
      poolState.hasMore = page * pageSize < poolState.total;
      window.BZPrototypeState?.hydrateOrders?.(items, {page, pageSize});
      const table = poolTable(); if (table) table.scrollTop = 0;
      window.dispatchEvent(new CustomEvent('bz:pool-visible-page', {detail: {page}}));
      const navNode=document.querySelector('#poolNavCount'); if(navNode) navNode.textContent=String(poolState.unlockedTotal);
      return result;
    } catch (error) {
      if (token === poolState.resetToken) throw error;
    } finally {
      if (token === poolState.resetToken) poolState.loading = false;
    }
  }
  async function resetPoolOrders(lockStatus = poolState.lockStatus) {
    poolState.lockStatus = lockStatus || '';
    return loadPoolPage(1);
  }
  async function setPoolSearch(search = '') {
    const next = String(search || '').trim();
    if (next === poolState.search) return;
    poolState.search = next;
    return resetPoolOrders(poolState.lockStatus);
  }
  async function setPoolPageSize(size) {
    const next = Number(size);
    if (![10, 20, 30, 50].includes(next)) return;
    return loadPoolPage(1, next);
  }
  async function goToPoolPage(page) {
    const totalPages = Math.max(1, Math.ceil(poolState.total / poolState.pageSize));
    const target = Math.max(1, Math.min(totalPages, Math.trunc(Number(page)) || 1));
    try { return await loadPoolPage(target); }
    catch (error) { notify(error.message || '生产订单加载失败'); }
  }
  // 页码是唯一导航入口，滚动只移动当前页，不追加下一页的数据。
  window.BZPoolLoader = {total: poolTotal, overallTotal: () => poolState.overallTotal, unlockedTotal: () => poolState.unlockedTotal, lockedTotal: () => poolState.lockedTotal, loadMore: () => goToPoolPage(poolState.page + 1), reset: resetPoolOrders, setSearch: setPoolSearch, setPageSize: setPoolPageSize, setLockStatus: status => resetPoolOrders(status || ''), goToPage: goToPoolPage, state: poolState};

  async function refresh() {
    if (!hasToken() || !api()) return;
    try {
      // 风险页首屏只依赖正式版本、任务和风险；订单池分页在后台继续加载，
      // 避免全量订单请求阻塞用户先查看异常。
      const riskPage = document.querySelector('#risk.show');
      const poolLoad = resetPoolOrders(poolState.lockStatus);
      if (!riskPage) await poolLoad;
      const evaluationPromise = api().evaluations();
      const [evaluationResult, customerResult, resourceResult, auditResult, permissionResult, ruleResult, versions] = await Promise.all([evaluationPromise, api().request('/aps/customers'), api().request('/aps/resources'), api().request('/aps/audit'), api().permissionSummary(), api().rules(), api().versions()]);
      window.BZPrototypeState?.hydrateEvaluations?.(evaluationResult.items || []);
      ['#promiseTotal','#promiseNavCount'].forEach(id=>{const n=document.querySelector(id);if(n)n.textContent=String((evaluationResult.items||[]).length)});
      window.BZPrototypeState?.hydrateMaster?.({customers:customerResult.items || [], resources:resourceResult.items || []});
      window.BZCustomerGrade?.hydrate?.(customerResult.items || []);
      renderAudit(auditResult.items || []);
      const activeRule=(ruleResult.items||[]).find(item=>item.c_rule_status==='published')||(ruleResult.items||[])[0];
      const ruleVersion=activeRule?.c_rule_version_no||activeRule?.c_rule_version_id||'—';
      document.querySelector('#promiseBaselineSummary')?.replaceChildren(document.createTextNode(`评估基线：后端订单/工艺/物料数据 · 可承诺规则 ${ruleVersion}`));
      document.querySelector('#scheduleRuleVersion')?.replaceChildren(document.createTextNode(ruleVersion));
      document.querySelector('#scheduleRuleEffective')?.replaceChildren(document.createTextNode(activeRule?.d_published_time||activeRule?.d_create_time||'—'));
      document.querySelector('#scheduleRulePublisher')?.replaceChildren(document.createTextNode(activeRule?.c_created_by||'—'));
      document.querySelector('#scheduleRuleState')?.replaceChildren(document.createTextNode(`当前生效 · ${ruleVersion}`));
      document.querySelector('#promiseParamVersion')?.replaceChildren(document.createTextNode(ruleVersion));
      document.querySelector('#promiseParamEffective')?.replaceChildren(document.createTextNode(activeRule?.d_published_time||activeRule?.d_create_time||'—'));
      document.querySelector('#promiseParamState')?.replaceChildren(document.createTextNode(`当前生效 · ${ruleVersion}`));
      const cutoff=document.querySelector('#reportCutoffTime')?.value||'17:30';
      const replan=document.querySelector('#fixedReplanTime')?.value||'18:00';
      document.querySelector('#rollingNextReplan')?.replaceChildren(document.createTextNode(`下一次固定重排：${replan}`));
      document.querySelector('#rollingReportCutoff')?.replaceChildren(document.createTextNode(`报工截止：${cutoff}`));
      window.dispatchEvent(new CustomEvent('bz:rule-meta',{detail:{version:ruleVersion,effective:activeRule?.d_published_time||activeRule?.d_create_time||'—',publisher:activeRule?.c_created_by||'—'}}));
      const permissionText=(id,value)=>document.querySelector(id)?.replaceChildren(document.createTextNode(value == null || value === '' ? '—' : String(value)));
      permissionText('#permissionRoleCount', permissionResult.roleCount);
      permissionText('#permissionUserCount', permissionResult.userCount);
      permissionText('#permissionRiskCount', permissionResult.highRiskPermissionCount);
      permissionText('#permissionLastChange', permissionResult.lastPermissionChange ? fmt(permissionResult.lastPermissionChange) : '暂无');
      // 结果、风险和实绩只能展示当前正式版本，候选版本不能冒充生产基线。
      const formal = versions.items?.find(item => item.c_schedule_status === 'formal');
      if (!formal) {
        renderTasks([], null);
        renderRisk([], null);
        window.dispatchEvent(new CustomEvent('bz:backend-data-refreshed', {detail: {version: null, tasks: [], actualItems: [], resources: resourceResult.items || [], risks: [], evaluations: evaluationResult.items || []}}));
        return;
      }
      const [taskResult, riskResult, actualResult] = await Promise.all([
        api().request(`/aps/schedule-versions/${encodeURIComponent(formal.c_schedule_version_id)}/tasks`),
        api().risks(),
        api().request(`/aps/rolling-comparison?version_id=${encodeURIComponent(formal.c_schedule_version_id)}`)
      ]);
      const formalRisks = (riskResult.items || []).filter(item => item.c_schedule_version_id === formal.c_schedule_version_id);
      renderTasks(taskResult.items || [], formal, actualResult.items || []);
      renderRisk(formalRisks, formal);
      const setText=(id,value)=>{const node=document.querySelector(id);if(node)node.textContent=String(value)};
      setText('#planQtyKpi',actualResult.totalPlanQuantity || 0);
      setText('#actualQtyKpi',actualResult.totalActualQuantity || 0);
      setText('#rollingQtyKpi',actualResult.totalRollingQuantity || 0);
      setText('#actualRateKpi',actualResult.totalPlanQuantity ? `${((actualResult.totalActualQuantity/actualResult.totalPlanQuantity)*100).toFixed(1)}%` : '0%');
      setText('#deviationKpi',(actualResult.items || []).filter(item=>Number(item.rolling_quantity)>0).length);
      window.dispatchEvent(new CustomEvent('bz:backend-data-refreshed', {detail: {version: formal, tasks: taskResult.items || [], actualItems: actualResult.items || [], resources: resourceResult.items || [], risks: formalRisks, evaluations: evaluationResult.items || []}}));
      if (riskPage) poolLoad.catch(error => notify(error.message || '生产订单加载失败'));
    } catch (error) {
      // 任一关键接口失败时清空本次业务快照，避免旧数据与新时间点混合展示。
      poolState.page = 0; poolState.total = 0; poolState.hasMore = false;
      window.BZPrototypeState?.hydrateOrders?.([]);
      window.BZPrototypeState?.hydrateEvaluations?.([]);
      window.BZPrototypeState?.hydrateMaster?.({customers:[], resources:[]});
      ['#poolTotal','#promiseTotal','#promiseNavCount','#riskNavCount'].forEach(id=>document.querySelector(id)?.replaceChildren(document.createTextNode('0')));
      document.querySelector('#poolNavCount')?.replaceChildren(document.createTextNode('0'));
      renderTasks([], null);
      renderRisk([], null);
      notify(error.message || '后端数据加载失败');
    }
  }

  window.BZBackendHydration = {refresh};
  window.addEventListener('bz:login-success', refresh);
  window.addEventListener('bz:backend-refresh', refresh);
  if (hasToken()) window.setTimeout(refresh, 0);
})();
