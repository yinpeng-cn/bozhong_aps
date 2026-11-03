(function(){
  'use strict';

  let tools = [];
  let categories = [];
  // Keep the navigation categories available even when the current backend
  // snapshot has no row of that type. Selecting an empty category must show an
  // explicit empty state, rather than silently falling back to all tooling.
  const knownCategories = ['印版','烫金版','刀模','治具','定位工装','通用工装','模板'];
  const state = { page:1, pageSize:15, query:'', type:'', status:'', mode:'', selected:new Set(), currentTool:null, currentTab:'basic', modalAction:'' };
  // 博众 APS 仅维护工装与工序的适用绑定，不维护联产方案或产品产出关系。
  const customJointPlans = [];
  const $ = (id) => document.getElementById(id);
  const tbody = $('toolingTbody');
  const searchInput = $('toolingSearchInput');
  const clearSearch = $('toolingClearSearch');
  let toastTimer = 0;
  const backendActive=()=>!!(window.BZApi&&window.localStorage?.getItem('bz.accessToken'));

  // 主列表的关联工序与详情中的绑定关系共用同一份数据，避免出现列表与详情不一致。
  let fixtureRelations = [];
  let workshopOptions=['印刷车间','机械车间','制袋车间','包装车间'];
  const workshopSelect=(id,value='')=>`<select class="form-control" id="${id}"><option value="">请选择所属车间</option>${[...new Set([...workshopOptions,'全厂共享',value].filter(Boolean))].map(w=>`<option ${w===value?'selected':''}>${escapeHtml(w)}</option>`).join('')}</select>`;
  const sharedScope=(id,values=[])=>`<div id="${id}" class="form-tip">共享工装适用车间：${workshopOptions.map(w=>`<label><input type="checkbox" value="${w}" ${values.includes(w)?'checked':''}>${w}</label>`).join('')}</div>`;
  let processCatalog = [];
  const fixtureRelationsSeed = tools.flatMap((tool,index)=>(tool.processes||[]).filter(process=>process&&process!=='未绑定标准工序').map((process,offset)=>({id:(index+1)*100+offset+1,toolId:tool.id,process,status:'生效'})));
  tools.forEach(tool=>{tool.unavailablePeriods=tool.unavailablePeriods||[];});
  async function loadJointPlans(){ try { const r=await window.BZApi?.request('/aps/tooling/joint-plans'); customJointPlans.splice(0,customJointPlans.length,...(r?.items||[])); } catch(e){ showToast(e.message||'联产方案加载失败'); } }
  async function loadProcesses(){ try { const r=await window.BZApi?.request('/aps/processes'); processCatalog=r?.items||[]; if(r?.workshops?.length)workshopOptions=r.workshops; } catch(e){ processCatalog=[]; showToast(e.message||'工序主数据加载失败'); } }
  async function loadTooling(){ try { await Promise.all([loadJointPlans(),loadProcesses()]); const result=await window.BZApi?.request('/aps/tooling');
    const base=result?.items||[];
    const detailRows=await Promise.all(base.map(async t=>{const [instances,bindings,unavailable,occupancy,changes]=await Promise.all([
      window.BZApi.request(`/aps/tooling/${encodeURIComponent(t.c_tool_id)}/instances`),window.BZApi.request(`/aps/tooling/${encodeURIComponent(t.c_tool_id)}/bindings`),window.BZApi.request(`/aps/tooling/${encodeURIComponent(t.c_tool_id)}/unavailability`),window.BZApi.request(`/aps/tooling/${encodeURIComponent(t.c_tool_id)}/occupancy`),window.BZApi.request(`/aps/tooling/${encodeURIComponent(t.c_tool_id)}/changes`)]);return {t,instances:instances?.items||[],bindings:bindings?.items||[],unavailable:unavailable?.items||[],occupancy:occupancy?.items||[],changes:changes?.items||[]};}));
    tools=detailRows.map(({t,instances,bindings,unavailable,occupancy,changes})=>{const extra=t.j_extra_data&&typeof t.j_extra_data==='object'?t.j_extra_data:{};const statuses=s=>instances.filter(i=>String(i.c_tool_status||'').toLowerCase()===s).length;return {id:t.c_tool_id,code:t.c_tool_code,name:t.c_tool_name,type:t.c_tool_type||'通用工装',spec:t.c_specification||'',workshop:t.c_workshop_code||'',location:t.c_location||'',mode:extra.mode||'数量型',total:Number(t.n_total_quantity)||instances.length,available:instances.length?statuses('available'):Number(t.n_available_quantity)||0,planned:occupancy.length,actual:instances.filter(i=>['occupied','actual','实际占用'].includes(String(i.c_tool_status))).length,repair:instances.filter(i=>['repair','unavailable','不可用','维修'].includes(String(i.c_tool_status))).length,calibration:instances.filter(i=>['calibration','待校准'].includes(String(i.c_tool_status))).length,processes:bindings.map(b=>b.c_process_code||b.c_process_name).filter(Boolean),bindings,instances,occupancy,changes,changeover:Number(t.n_changeover_minutes)||0,status:({available:'正常',maintenance:'维修',unavailable:'不可用',frozen:'冻结'}[String(t.c_tool_status||'').toLowerCase()]||t.c_tool_status||'正常'),allowedWorkshops:extra.allowedWorkshops||[],source:extra.simulated?'APS模拟资源':'APS本地配置',sync:'本地已保存',calibrationRequired:instances.some(i=>i.d_calibration_due_time),deviceScope:extra.deviceScope||'',products:Array.isArray(extra.products)?extra.products:[],unavailablePeriods:unavailable.map(u=>({id:u.c_unavailable_id,start:String(u.d_start_time||'').replace('T',' ').slice(0,16),end:String(u.d_end_time||'').replace('T',' ').slice(0,16),reason:u.c_reason||'',instanceId:u.c_tool_instance_id})),note:extra.note||''};});
    categories=[...new Set(tools.map(t=>t.type).filter(Boolean))];fixtureRelations=tools.flatMap(tool=>(tool.bindings||[]).map(b=>({id:b.c_binding_id,toolId:tool.id,process:b.c_process_code||b.c_process_name,status:b.c_status==='active'?'生效':b.c_status})));syncToolProcessFields();syncCategoryOptions();render();
  } catch(error){tools=[];fixtureRelations=[];categories=[];render();showToast(error.message||'工装数据加载失败');} }

  async function persistToolState(tool, overrides={}){
    if(!backendActive()) return;
    const next={...tool,...overrides};
    await window.BZApi.request(`/aps/tooling/${encodeURIComponent(next.id)}`,{method:'PUT',body:JSON.stringify({
      workshop:next.workshop,status:next.status,available:Number(next.available||0),total:Number(next.total||0),changeover:Number(next.changeover||0),processes:fixtureRelations.filter(r=>String(r.toolId)===String(next.id)).map(r=>r.process),
      extra:{allowedWorkshops:next.allowedWorkshops||[],products:next.products||[],unavailablePeriods:next.unavailablePeriods||[],deviceScope:next.deviceScope||'',note:next.note||''}
    })});
  }

  function syncToolProcessFields(){
    tools.forEach(tool=>{
      tool.processes=fixtureRelations.filter(relation=>relation.toolId===tool.id).map(relation=>relation.process);
    });
  }
  syncToolProcessFields();
  function escapeHtml(value){
    return String(value == null ? '' : value).replace(/[&<>"]/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[ch]));
  }

  function showToast(message){
    const toast = $('toolingToast');
    if(!toast) return;
    toast.textContent = message;
    toast.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toast.classList.remove('show'), 1800);
  }

  function jointTypeLabel(moldType){
    return ({'左右双腔模':'左右件联产','一模多品':'多产品联产','家族模':'家族产品联产'})[moldType] || moldType || '待确认';
  }

  function filteredTools(){
    const q = state.query.trim().toLowerCase();
    return tools.filter(tool => {
      const matchesQ = !q || [tool.code,tool.name,tool.type,tool.spec,tool.workshop,tool.location,tool.processes.join(' ')].join(' ').toLowerCase().includes(q);
      return matchesQ && (!state.type || tool.type === state.type) && (!state.status || tool.status === state.status) && (!state.mode || tool.mode === state.mode);
    });
  }

  function statusClass(status){
    if(status === '正常') return 'status-normal';
    if(status === '紧张') return 'status-tight';
    if(status === '不可用') return 'status-block';
    return 'status-frozen';
  }

  function render(){
    const data = filteredTools();
    const pageCount = Math.max(1, Math.ceil(data.length/state.pageSize));
    state.page = Math.min(state.page, pageCount);
    const start = (state.page-1)*state.pageSize;
    const rows = data.slice(start,start+state.pageSize);
    tbody.innerHTML = rows.map((tool,index) => {
      const selected = state.selected.has(tool.id);
      const boundProcesses = fixtureRelations.filter(relation=>relation.toolId===tool.id).map(relation=>relation.process);
      const extraProcess = boundProcesses.length > 1 ? `<div class="process-more">另 ${boundProcesses.length-1} 项</div>` : '';
      return `<tr data-id="${tool.id}" class="${selected?'selected':''}">
        <td class="col-check"><input class="table-check row-check" type="checkbox" data-id="${tool.id}" ${selected?'checked':''}></td>
        <td class="col-seq">${start+index+1}</td>
        <td><div class="tool-code">${escapeHtml(tool.code)}</div><div class="tool-name">${escapeHtml(tool.name)}</div></td>
        <td><div>${escapeHtml(tool.type)}</div><div class="subtle">${escapeHtml(tool.spec)}</div></td>
        <td><span class="mode-pill ${tool.mode==='单件型'?'single':''}">${escapeHtml(tool.mode)}</span></td>
        <td><div class="count-pair"><span class="count-main">${tool.total}</span><span class="count-sep">/</span><span class="count-available">${tool.available}可用</span></div><div class="subtle">${escapeHtml(tool.workshop)}</div></td>
        <td><div class="count-pair"><span>${tool.planned}计划</span><span class="count-sep">/</span><span>${tool.actual}实际</span></div><div class="subtle">未来占用不计入库存合计</div></td>
        <td><div class="count-pair"><span class="${tool.repair?'count-alert':''}">${tool.repair}维修</span><span class="count-sep">/</span><span class="${tool.calibration?'count-alert':''}">${tool.calibration}待校准</span></div><div class="subtle">${escapeHtml(tool.location)}</div></td>
        <td><div class="process-list"><div class="process-main">${escapeHtml(boundProcesses[0]||'未绑定')}</div>${extraProcess}</div></td>
        <td>${tool.changeover?tool.changeover+' 分钟':'不计时（需到位）'}</td>
        <td><span class="status-pill ${statusClass(tool.status)}">${escapeHtml(tool.status)}</span></td>
        <td><button class="action-link detail-btn" data-id="${tool.id}" type="button">详情</button></td>
      </tr>`;
    }).join('') || '<tr><td colspan="12" style="height:160px;text-align:center;color:#909399">未找到符合条件的工装</td></tr>';

    $('toolingSearchMeta').textContent = `当前显示 ${data.length} 类工装`;
    $('toolingPagerInfo').textContent = `共 ${data.length} 条，第 ${state.page}/${pageCount} 页`;
    const pager = $('toolingPagerButtons');
    let pagerHtml=`<button class="page-btn" data-page="${state.page-1}" ${state.page===1?'disabled':''}>‹</button>`;
    for(let i=1;i<=pageCount;i++)pagerHtml+=`<button class="page-btn ${i===state.page?'active':''}" data-page="${i}">${i}</button>`;
    pagerHtml+=`<button class="page-btn" data-page="${state.page+1}" ${state.page===pageCount?'disabled':''}>›</button>`;
    pager.innerHTML=pagerHtml;
    pager.querySelectorAll('.page-btn:not(:disabled)').forEach(btn=>btn.addEventListener('click',()=>{state.page=Number(btn.dataset.page);render();}));
    $('toolingPageJump').value=state.page;
    $('selectAllTools').checked = rows.length>0 && rows.every(tool=>state.selected.has(tool.id));
    $('toolingSearchWrap').classList.toggle('has-value', Boolean(state.query));
    clearSearch.style.visibility = state.query ? 'visible' : 'hidden';
    const categoryName = state.type || '全部工装';
    const location = document.querySelector('.top-location-path');
    if(location) location.textContent = `基础数据 / 工装管理 / ${categoryName}`;
    const compoundSchemeBtn=$('compoundSchemeBtn'); if(compoundSchemeBtn) compoundSchemeBtn.hidden = true;
  }

  function syncCategoryOptions(){
    const select = $('toolTypeFilter');
    const options = [...new Set([...knownCategories,...categories])];
    select.innerHTML = '<option value="">全部类型</option>' + options.map(x=>`<option>${escapeHtml(x)}</option>`).join('');
    select.value = options.includes(state.type) ? state.type : '';
  }

  function setCategory(category){
    state.type = String(category || '').trim();
    state.page = 1;
    syncCategoryOptions();
    render();
  }

  function syncCategories(nextCategories, activeCategory){
    categories = Array.from(new Set((nextCategories || []).map(x=>String(x).trim()).filter(Boolean)));
    setCategory(activeCategory || '');
  }

  function toolDefinesOutput(tool){
    return (tool.products||[]).some(p=>p.definesOutput===true||(p.definesOutput==null&&tool.type==='模具'));
  }

  function openDrawer(tool){
    state.currentTool = tool;
    state.currentTab = 'basic';
    $('toolingDrawerTitle').textContent = `${tool.name} · ${tool.code}`;
    $('toolingDrawerSubtitle').textContent = `${tool.type} / ${tool.spec} / ${tool.mode}`;
    const outputTab=document.querySelector('#toolingDrawerTabs [data-tab="outputs"]');
    if(outputTab){outputTab.hidden=!toolDefinesOutput(tool);outputTab.title=outputTab.hidden?'该工装仅维护工艺适用关系，不定义产品产出':'';}
    document.querySelectorAll('#toolingDrawerTabs .drawer-tab').forEach(btn=>btn.classList.toggle('active',btn.dataset.tab==='basic'));
    renderDrawerBody();
    $('toolingDrawer').classList.add('open');
    $('toolingDrawerMask').classList.add('open');
    $('toolingDrawer').setAttribute('aria-hidden','false');
  }

  function closeDrawer(){
    $('toolingDrawer').classList.remove('open');
    $('toolingDrawerMask').classList.remove('open');
    $('toolingDrawer').setAttribute('aria-hidden','true');
  }

  function renderDrawerBody(){
    const t = state.currentTool;
    if(!t) return;
    const body = $('toolingDrawerBody');
    if(state.currentTab==='basic'){
      const pairedField = t.pairedMold ? detail('配对模具',t.pairedMold,true) : '';
      const moldFields = t.type==='模具' ? `<div class="section-title mold-section-title">模具生产属性 <span>同步主档，只读</span></div><div class="detail-grid">
        ${detail('模具生产类型',t.moldType||'待同步',true)}${detail('左右属性',t.handedness||'不区分',true)}${pairedField}
        ${detail('设计腔数',t.designCavities??'待同步',true)}${detail('当前有效腔数',t.effectiveCavities??'待同步',true)}
        ${detail('是否允许封腔',t.partialCavity?'是':'否',true)}${detail('适用设备范围',t.deviceScope||'待补充',true)}
      </div>` : '';
      body.innerHTML = `<div class="section-title">基本信息</div>
      <div class="detail-grid">
        ${detail('工装编码',t.code,true)}${detail('工装名称',t.name,true)}
        ${detail('工装类型',t.type,true)}${detail('规格型号',t.spec,true)}
        ${detail('归属车间',workshopSelect('toolWorkshopEdit',t.workshop))}${detail('默认存放区域',t.location,true)}
        ${detail('管理方式',t.mode,true)}${detail('是否需要校准',t.calibrationRequired?'是':'否',true)}
        ${detail('主数据来源',t.source,true)}${detail('最后同步时间',t.sync,true)}
      </div>${sharedScope('toolSharedEdit',t.allowedWorkshops||[])}${moldFields}<div class="section-title aps-section-title">APS排产设置</div><div class="detail-grid">
        ${detail('默认工装切换时间（分钟）',`<input class="detail-input" type="number" min="0" value="${t.changeover}">`)}
        ${detail('是否参与APS排产',`<select class="detail-select"><option>是</option><option>否</option></select>`)}
        ${t.type==='模具'?detail('默认使用优先级','<select class="detail-select"><option>主用</option><option>次选</option><option>备用</option></select>'):''}
      </div><div class="readonly-note">工装主档、工序绑定、切换时间、使用优先级和不可用时段均由 APS 本地维护并保存到数据库。</div>`;
      return;
    }
    if(state.currentTab==='quantity'){
      const metrics = [['总数量',t.total,''],['可用数量',t.available,'good'],['实际占用',t.actual,''],['不可用数量',t.repair,t.repair?'danger':''],['待校准',t.calibration,t.calibration?'warn':'']];
      const instances = (t.instances||[]).map(i=>{const raw=String(i.c_tool_status||'available').toLowerCase();const status={available:'可用',occupied:'实际占用',actual:'实际占用',repair:'维修',unavailable:'不可用',calibration:'待校准'}[raw]||i.c_tool_status;return `<tr><td>${escapeHtml(i.c_instance_code)}</td><td><span class="instance-status ${raw}">${escapeHtml(status)}</span></td><td>${escapeHtml(i.c_workshop_code||t.location||'—')}</td><td>${escapeHtml(i.c_resource_code||'—')}</td><td>${escapeHtml(i.current_task_id||'—')}</td>${t.type==='模具'?`<td>${t.effectiveCavities??'-'} / ${t.designCavities??'-'}</td>`:''}<td>${escapeHtml(i.d_update_time||t.sync)}</td></tr>`}).join('')||'<tr><td colspan="7" class="empty-selection">暂无工装实例，请新增实例后查看实体状态</td></tr>';
      body.innerHTML = `<div class="section-title">数量与实体</div><div class="metric-grid">${metrics.map(m=>`<div class="metric-box"><div class="metric-label">${m[0]}</div><div class="metric-value ${m[2]}">${m[1]}</div></div>`).join('')}</div>
      <div class="drawer-note info"><b>数量校验：</b>总数量 = 可用 + 实际占用 + 不可用 + 待校准。计划占用表示未来时间窗，不重复计入实体状态合计。</div>
      ${t.mode==='单件型'?`<div class="section-title" style="margin-top:16px">工装实例</div><table class="mini-table"><thead><tr><th>实例编号</th><th>状态</th><th>当前区域</th><th>当前设备</th><th>当前任务</th>${t.type==='模具'?'<th>有效/设计腔数</th>':''}<th>更新时间</th></tr></thead><tbody>${instances}</tbody></table>`:`<div class="section-title" style="margin-top:16px">数量台账</div><table class="mini-table"><thead><tr><th>状态</th><th>数量</th><th>来源</th><th>更新时间</th></tr></thead><tbody><tr><td>可用</td><td>${t.available}</td><td>${t.source}</td><td>${t.sync}</td></tr><tr><td>计划占用</td><td>${t.planned}</td><td>APS排程任务</td><td>后端实时</td></tr><tr><td>实际占用</td><td>${t.actual}</td><td>工装实例台账</td><td>后端实时</td></tr><tr><td>不可用</td><td>${t.repair}</td><td>工装实例台账</td><td>后端实时</td></tr><tr><td>待校准</td><td>${t.calibration}</td><td>工装实例台账</td><td>后端实时</td></tr></tbody></table>`}`;
      return;
    }
    if(state.currentTab==='applicability'){
      const processRelations=fixtureRelations.filter(r=>r.toolId===t.id);
      const processCards=processRelations.map(r=>`<div class="tool-route-relation"><div><b>${escapeHtml(r.process||'未绑定工序')}</b><span>工装可用于该工序</span></div><div class="tool-route-stats"><em>${escapeHtml(r.status||'生效')}</em><button class="table-action" type="button" data-edit-process-binding="${r.id}">修改</button></div></div>`).join('');
      body.innerHTML = `<div class="section-title">工装工序绑定 <button class="section-action" type="button" data-drawer-action="add-binding">+ 新增工序绑定</button></div>${processCards||'<div class="empty-selection compact">尚未绑定工序，请新增工序绑定。</div>'}<div class="drawer-note info"><b>绑定规则：</b>博众 APS 只维护“工装 → 工序”的适用关系；工装不绑定联产方案，也不在此维护产品产出关系。</div><div class="drawer-note"><b>排产使用：</b>排程时仅将绑定工序作为工装候选过滤条件，产品、设备和工艺顺序仍以对应基础数据为准。</div>`;
      return;
    }
    if(state.currentTab==='outputs'){
      const products=(t.products||[]).filter(p=>p.definesOutput===true||(p.definesOutput==null&&t.type==='模具'));
      const relationCards=products.map(p=>`<div class="tool-product-relation"><div class="tool-product-head"><div><b>${escapeHtml(p.code)} · ${escapeHtml(p.name)}</b><span>${escapeHtml(t.processes[0]||'未绑定工序')}</span></div><div><span class="mini-tag ${p.required===false?'gray':'green'}">${p.required===false?'可选产出':'必需产出'}</span><span class="mini-tag">${escapeHtml(p.specialization||'专用')}</span></div></div><div class="tool-product-meta"><div><span>产出关系</span><b>${escapeHtml(p.relationType||(t.type==='模具'?'成型生产':'组合加工'))}</b></div><div><span>作用范围</span><b>${escapeHtml(p.relationScope||(t.type==='模具'?'组合共享':'产品专用'))}</b></div><div><span>每循环产出</span><b>${p.output||1}件</b></div><div><span>数据来源</span><b>${escapeHtml(p.source||(t.type==='模具'?'模具生产关系':'APS产出定义'))}</b></div></div></div>`).join('');
      const pairedNote=t.pairedMold?`<div class="drawer-note info"><b>独立左右模：</b>与 ${escapeHtml(t.pairedMold)} 为同级配对关系，两副模具均可单独生产、单独占用和单独维护状态，不建立联产方案。</div>`:'';
      body.innerHTML=`<div class="section-title production-relation-title">产品产出关系</div>${relationCards||'<div class="empty-selection compact">该工装不定义产品产出，只需维护“工艺适用关系”。</div>'}${pairedNote}<div class="drawer-note info"><b>显示条件：</b>本页只用于能够直接决定产品产出的模具或组合工装。普通夹具、刀具、量检具和辅具不显示本页，也不要求逐个绑定产品。</div><div class="drawer-note"><b>关系边界：</b>工艺适用关系证明“可以使用”；产品产出关系定义“每个加工循环产生什么、产生多少”，仅供产出计算和联产判断使用。</div>`;
      return;
    }
    if(state.currentTab==='availability'){
      const periods=t.unavailablePeriods||[];
      const localPeriods=periods.map((period,index)=>`<div class="time-item warn local-unavailable"><div class="time-main">${escapeHtml(period.start)}—${escapeHtml(period.end)} · APS临时不可用 <button class="time-action" data-remove-unavailable="${index}" type="button">删除</button></div><div class="time-sub">来源：APS本地 · 原因：${escapeHtml(period.reason)}</div></div>`).join('');
      body.innerHTML = `<div class="section-title">不可用性时间段 <button class="section-action" type="button" data-drawer-action="add-unavailable">+ 设置不可用时段</button></div>
      <div class="time-list"><div class="time-item"><div class="time-main">当前可用数量 ${t.available}</div><div class="time-sub">实时状态 · 来源 ${t.source} · ${t.sync}</div></div>${''}${localPeriods||'<div class="empty-selection compact">暂无 APS 本地不可用时段</div>'}</div>
      <div class="drawer-note info">设置未来不可用时间前，系统会检查已预排和已正式排产任务；存在影响时只标记冲突并纳入下一次滚动重排或人工调整，不会静默删除计划。</div>`;
      return;
    }
    if(state.currentTab==='occupancy'){
      const outputText=t.type==='模具'?(t.products||[]).map(p=>`${p.name} ${p.output*100}`).join('；'):`${Math.max(1,t.planned)} ${t.mode==='数量型'?'件':'套'}`;
      const occupancyRows=(t.occupancy||[]).map(x=>`<tr><td>${escapeHtml(x.c_schedule_version_id||'—')}</td><td>${escapeHtml(x.c_order_id||'—')}</td><td>${escapeHtml(x.c_order_process_id||'—')}</td><td>${escapeHtml(x.c_resource_id||'—')}</td><td>${escapeHtml(x.d_plan_start_time||'—')} — ${escapeHtml(x.d_plan_end_time||'—')}</td><td>${Number(x.n_plan_quantity||0).toLocaleString()}</td><td>${escapeHtml(x.c_task_status||'—')}</td></tr>`).join('')||'<tr><td colspan="7" class="empty-selection">当前没有后端排产占用记录</td></tr>';
      body.innerHTML = `<div class="section-title">未来排产占用</div><table class="mini-table"><thead><tr><th>排产版本</th><th>工单/子批次</th><th>工序</th><th>设备</th><th>占用时间</th><th>${t.type==='模具'?'产出数量':'占用数量'}</th><th>状态</th></tr></thead><tbody>${occupancyRows}</tbody></table><div class="drawer-note">${t.type==='模具'?'联产模具的一次占用对应一个排产任务，多项产品作为同一任务的产出明细展示；不会重复占用模具、设备或换模时间。':'本页面从工装视角查看未来占用；任务级完整结果仍由排产结果页面负责。'}</div>`;
      return;
    }
    const logs=(t.changes||[]).map(x=>`<div class="log-item"><div><b>${escapeHtml(x.c_action_code||'工装变更')}</b><span>${escapeHtml(x.c_operator_id||'—')}</span></div><p>${escapeHtml(JSON.stringify(x.j_after_data||{}))}</p><small>${escapeHtml(x.d_create_time||'—')}</small></div>`).join('')||'<div class="empty-selection compact">暂无工装变更记录</div>';
    body.innerHTML = `<div class="section-title">变更记录</div><div class="log-list">${logs}</div>`;
  }

  function detail(label,value,readonly,full){
    return `<div class="detail-item ${full?'full':''}"><div class="detail-label">${label}</div><div class="detail-value ${readonly?'readonly':''}">${value}</div></div>`;
  }

  function openModal(title,action,html){
    state.modalAction = action;
    $('toolingModalTitle').textContent = title;
    $('toolingModalBody').innerHTML = html;
    $('toolingModal').classList.add('open');
    $('toolingModalMask').classList.add('open');
    $('toolingModal').setAttribute('aria-hidden','false');
  }

  function closeModal(){
    $('toolingModal').classList.remove('open');
    $('toolingModalMask').classList.remove('open');
    $('toolingModal').setAttribute('aria-hidden','true');
  }

  function selectedCount(){ return state.selected.size; }
  function requireSelection(){ if(!selectedCount()){ showToast('请先选择至少一条工装数据'); return false; } return true; }

  async function handleModalConfirm(){
    if(['fixture-relations','fixture-relation-editor'].includes(state.modalAction))return;
    if(state.modalAction==='add-unavailable'){
      const start=$('unavailableStart')?.value||'',end=$('unavailableEnd')?.value||'',reason=$('unavailableReason')?.value||'';
      if(!start||!end){showToast('请填写开始时间和结束时间');return;}
      if(new Date(end)<=new Date(start)){showToast('结束时间必须晚于开始时间');return;}
      const format=v=>v.replace('T',' ');
      const periods=[...(state.currentTool.unavailablePeriods||[]),{start:format(start),end:format(end),reason}];
      try{await window.BZApi.request(`/aps/tooling/${encodeURIComponent(state.currentTool.id)}/unavailability`,{method:'POST',body:JSON.stringify({startTime:start,endTime:end,reason})});}catch(error){showToast(error.message||'不可用时段保存失败');return;}
      state.currentTool.unavailablePeriods=periods;
      closeModal();renderDrawerBody();showToast('不可用时段已保存');return;
    }
    if(state.modalAction==='joint-wizard') return;
    if(state.modalAction==='create-joint-plan'){
      const mold=tools.find(t=>t.id===Number($('newJointMold')?.value));
      const selected=Array.from(document.querySelectorAll('[data-relation-index]:checked')).map(x=>(mold?.products||[])[Number(x.dataset.relationIndex)]).filter(Boolean);
      const name=$('newJointName')?.value.trim();
      const cycle=Number($('newJointCycle')?.value||0);
      if(!name){showToast('请填写方案名称');return;}
      if(selected.length<2){showToast('至少选择两条产品产出关系');return;}
      if(!cycle){showToast('请填写大于0的组合单模周期');return;}
      const combinationKey=`${mold.code}|${selected.map(x=>x.code).sort().join('|')}`;
      const baseKeys=[];
      const duplicate=baseKeys.includes(combinationKey)||customJointPlans.some(p=>`${p.mold.split(' ')[0]}|${p.outputs.map(x=>x[0].split(' ')[0]).sort().join('|')}`===combinationKey);
      if(duplicate){showToast('相同模具、工序和产品组合的方案已存在，不能重复新增');return;}
      const primary=document.querySelector('input[name="jointPrimary"]:checked')?.value||selected[0].code;
      const combinationTools=(mold.combinationToolIds||[mold.id]).map(id=>tools.find(t=>t.id===id)).filter(Boolean);
      const plan={code:`JCP-${String(Math.max(0,...customJointPlans.map(p=>Number((p.code.match(/(\d+)$/)||[])[1]||0)))+1).padStart(3,'0')}`,name,mold:mold.type==='模具'?`${mold.code} ${mold.name}`:'',tooling:combinationTools.map((t,i)=>({code:t.code,name:t.name,type:t.type,role:i===0?'主工装':'配套工装',qty:1,required:true,occupancy:'全程占用'})),toolingSummary:combinationTools.length===1?`${mold.code} ${mold.name}`:`${combinationTools.length}件组合工装`,type:mold.combinationToolIds?'多工装组合':jointTypeLabel(mold.moldType),process:mold.processes[0],device:$('newJointDevice')?.value||mold.deviceScope,cycle:cycle.toFixed(2),changeover:combinationTools.reduce((n,t)=>n+Number(t.changeover||0),0),rule:$('newJointRule')?.value||'排产时人工确认',status:$('newJointStatus')?.value||'启用',outputs:selected.map(p=>[`${p.code} ${p.name}`,p.role,String(p.output),p.code===primary?'是':'否'])};
      try { if(backendActive()) await window.BZApi.request('/aps/tooling/joint-plans',{method:'POST',body:JSON.stringify(plan)}); }
      catch(error){showToast(error.message||'联产方案保存失败');return;}
      customJointPlans.push(plan);
      closeModal();showToast(`联产方案 ${name} 已保存`);return;
    }
    if(state.modalAction==='add-product-relation'){
      const fields=Array.from(document.querySelectorAll('#toolingModalBody .form-control'));
      const raw=fields[0]?.value.trim()||'';
      if(!raw){showToast('请选择产品');return;}
      const parts=raw.split(/\s+/),code=parts.shift(),name=parts.join(' ')||`产品${code}`;
      const relationType=fields[2]?.value||'适用',definesOutput=(fields[6]?.value||'否')==='是';
      state.currentTool.products=state.currentTool.products||[];
      if(state.currentTool.products.some(p=>p.code===code)){showToast('该产品适用关系已存在');return;}
      const relation={code,name,role:relationType,output:Math.max(1,Number(fields[7]?.value||1)),simultaneous:false,cycle:1,relationType,specialization:fields[3]?.value||'专用',required:(fields[4]?.value||'是')==='是',relationScope:fields[5]?.value||'产品专用',definesOutput,source:'APS本地补充'};
      try{await persistToolState(state.currentTool,{products:[...(state.currentTool.products||[]),relation]});}catch(error){showToast(error.message||'产品适用关系保存失败');return;}
      state.currentTool.products.push(relation);
      closeModal();renderDrawerBody();showToast(`已新增 ${state.currentTool.type} 产品适用关系`);return;
    }
    if(state.modalAction==='add'){
      const code = $('modalToolCode')?.value.trim();
      const name = $('modalToolName')?.value.trim();
      if(!code || !name){ showToast('请填写工装编码和名称'); return; }
      try { await window.BZApi.request('/aps/tooling',{method:'POST',body:JSON.stringify({code,name,type:$('modalToolType').value,spec:$('modalToolSpec').value||'',workshop:$('modalToolWorkshop').value,mode:$('modalToolMode').value,extra:{allowedWorkshops:Array.from(document.querySelectorAll('#modalToolShared input:checked')).map(x=>x.value)},location:'待分配',total:Number($('modalToolTotal').value||1),available:Number($('modalToolTotal').value||1),processes:[],changeover:Number($('modalToolChange').value||0),status:'available'})}); await loadTooling(); state.page=1; render(); closeModal(); showToast('工装已保存到后端'); } catch(error){showToast(error.message||'工装保存失败');} return;
    }
    if(state.modalAction==='categories'){
      const rows = Array.from(document.querySelectorAll('.category-maintain-row'));
      const next = rows.filter(row=>row.querySelector('.category-enabled').checked).map(row=>row.querySelector('.category-name').value.trim()).filter(Boolean);
      if(!next.length){showToast('至少保留一个启用分类');return;}
      categories = Array.from(new Set(next));
      if(state.type && !categories.includes(state.type)) state.type='';
      syncCategoryOptions();
      render();
      closeModal();
      parent.JGScheduler?.updateToolingCategories?.(categories);
      showToast('工装分类及二级菜单已更新');
      return;
    }
    if(state.modalAction==='batch-status'){
      const next = $('modalBatchStatus').value;
      const selected=tools.filter(t=>state.selected.has(t.id));
      try{await Promise.all(selected.map(t=>persistToolState(t,{status:next,available:next==='不可用'?0:t.available})));}catch(error){showToast(error.message||'工装状态保存失败');return;}
      selected.forEach(t=>{t.status=next; if(next==='不可用')t.available=0;});
      render(); closeModal(); showToast(`已批量设置 ${selectedCount()} 条工装状态`); return;
    }
    if(state.modalAction==='batch-change'){
      const value = Number($('modalBatchChange').value||0);
      const selected=tools.filter(t=>state.selected.has(t.id));
      try{await Promise.all(selected.map(t=>persistToolState(t,{changeover:value})));}catch(error){showToast(error.message||'工装切换时间保存失败');return;}
      selected.forEach(t=>{t.changeover=value;});
      render(); closeModal(); showToast(`已批量更新 ${selectedCount()} 条工装切换时间`); return;
    }
    closeModal(); showToast('设置已保存');
  }

  function exportCsv(){
    const rows = [['工装编码','工装名称','类型','规格','管理方式','总数量','可用数量','计划占用','实际占用','维修','待校准','关联工序','默认工装切换时间（分钟）','状态','数据来源']]
      .concat(filteredTools().map(t=>[t.code,t.name,t.type,t.spec,t.mode,t.total,t.available,t.planned,t.actual,t.repair,t.calibration,t.processes.join('|'),t.changeover,t.status,t.source]));
    const csv='\ufeff'+rows.map(row=>row.map(v=>`"${String(v).replace(/"/g,'""')}"`).join(',')).join('\n');
    const url=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'}));
    const a=document.createElement('a');a.href=url;a.download='工装管理导出.csv';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);showToast('已导出当前筛选结果');
  }

  searchInput.addEventListener('input',()=>{state.query=searchInput.value;state.page=1;render();});
  clearSearch.addEventListener('click',()=>{searchInput.value='';state.query='';state.page=1;searchInput.focus();render();});
  $('toolTypeFilter').addEventListener('change',e=>{state.type=e.target.value;state.page=1;render();});
  $('toolStatusFilter').addEventListener('change',e=>{state.status=e.target.value;state.page=1;render();});
  $('toolModeFilter').addEventListener('change',e=>{state.mode=e.target.value;state.page=1;render();});
  $('toolingPageSize').addEventListener('change',e=>{state.pageSize=Number(e.target.value);state.page=1;render();});
  function jumpToolingPage(){const total=Math.max(1,Math.ceil(filteredTools().length/state.pageSize));state.page=Math.max(1,Math.min(total,Number($('toolingPageJump').value)||state.page));render();}
  $('toolingPageJump').addEventListener('keydown',e=>{if(e.key==='Enter')jumpToolingPage();});
  $('toolingPageJump').addEventListener('blur',jumpToolingPage);
  $('selectAllTools').addEventListener('change',e=>{filteredTools().slice((state.page-1)*state.pageSize,state.page*state.pageSize).forEach(t=>e.target.checked?state.selected.add(t.id):state.selected.delete(t.id));render();});
  tbody.addEventListener('click',e=>{
    const check=e.target.closest('.row-check');
    if(check){const id=String(check.dataset.id);check.checked?state.selected.add(id):state.selected.delete(id);render();return;}
    const btn=e.target.closest('.detail-btn');
    const id=String(btn?.dataset.id||'');
    if(id){const tool=tools.find(t=>t.id===id);if(tool)openDrawer(tool);}
  });
  tbody.addEventListener('dblclick',e=>{
    if(e.target.closest('.row-check,.detail-btn'))return;
    const row=e.target.closest('tr[data-id]');
    const id=String(row?.dataset.id||'');
    if(id){const tool=tools.find(t=>t.id===id);if(tool)openDrawer(tool);}
  });
  $('toolingDrawerTabs').addEventListener('click',e=>{const btn=e.target.closest('.drawer-tab');if(!btn)return;state.currentTab=btn.dataset.tab;document.querySelectorAll('#toolingDrawerTabs .drawer-tab').forEach(x=>x.classList.toggle('active',x===btn));renderDrawerBody();});
  $('toolingDrawerBody').addEventListener('click',e=>{
    const editRelationId=Number(e.target.closest('[data-edit-process-binding]')?.dataset.editProcessBinding);
    if(editRelationId){openFixtureProductRelations(state.currentTool?.id,editRelationId,'edit');return;}
    const action=e.target.closest('[data-drawer-action]')?.dataset.drawerAction;
    if(action==='add-binding'){
      const type=state.currentTool?.type||'工装';
      if(state.currentTool){openFixtureProductRelations(state.currentTool.id,null,'edit');return;}
    }
    if(action==='add-unavailable')openModal('设置APS本地不可用时段','add-unavailable','<div class="form-grid"><div class="form-row"><label class="form-label">开始时间</label><input class="form-control" id="unavailableStart" type="datetime-local"></div><div class="form-row"><label class="form-label">结束时间</label><input class="form-control" id="unavailableEnd" type="datetime-local"></div><div class="form-row full"><label class="form-label">原因</label><select class="form-control" id="unavailableReason"><option>临时冻结</option><option>计划外借</option><option>其他排产限制</option></select></div></div><div class="form-tip">仅维护 APS 本地不可用限制；维修、保养和校准由外部系统维护。保存前检查受影响任务。</div>');
    const removeUnavailable=e.target.closest('[data-remove-unavailable]');
    if(removeUnavailable){const index=Number(removeUnavailable.dataset.removeUnavailable),tool=state.currentTool;if(!tool)return;const period=(tool.unavailablePeriods||[])[index];if(!period)return;window.BZApi.request(`/aps/tooling/unavailability/${encodeURIComponent(period.id)}`,{method:'DELETE'}).then(()=>{const periods=[...(tool.unavailablePeriods||[])];periods.splice(index,1);tool.unavailablePeriods=periods;renderDrawerBody();showToast('APS本地不可用时段已删除')}).catch(error=>showToast(error.message||'不可用时段删除失败'));}
  });
  ['toolingDrawerClose','toolingDrawerCancel','toolingDrawerMask'].forEach(id=>$(id).addEventListener('click',closeDrawer));
  $('toolingDrawerSave').addEventListener('click',async()=>{
    const tool=state.currentTool;if(!tool)return;
    const changeover=Number(document.querySelector('#toolingDrawerBody .detail-input')?.value||tool.changeover||0);
    const processes=fixtureRelations.filter(r=>String(r.toolId)===String(tool.id)).map(r=>r.process);
    try{
      await window.BZApi.request(`/aps/tooling/${encodeURIComponent(tool.id)}`,{method:'PUT',body:JSON.stringify({changeover,processes,workshop:$('toolWorkshopEdit')?.value||tool.workshop,extra:{allowedWorkshops:$('toolSharedEdit')?Array.from(document.querySelectorAll('#toolSharedEdit input:checked')).map(x=>x.value):(tool.allowedWorkshops||[]),products:tool.products||[],unavailablePeriods:tool.unavailablePeriods||[],deviceScope:tool.deviceScope||'',note:tool.note||''}})});
      await loadTooling();state.currentTool=tools.find(t=>String(t.id)===String(tool.id))||null;renderDrawerBody();showToast('APS工装设置已保存到后端');
    }catch(error){showToast(error.message||'APS工装设置保存失败')}
  });
  ['toolingModalClose','toolingModalMask'].forEach(id=>$(id).addEventListener('click',closeModal));
  $('toolingModalCancel').addEventListener('click',()=>{if(state.modalAction==='joint-wizard'&&$('toolingModalCancel').textContent==='上一步')return;closeModal();});
  $('toolingModalConfirm').addEventListener('click',handleModalConfirm);

  function openJointWizardLegacy(){
    const wizard={step:1,type:'左右件联产',mold:null,selected:new Set(),primary:'',name:'',cycle:'',rule:'排产时人工确认',status:'启用'};
    const body=$('toolingModalBody'),confirm=$('toolingModalConfirm'),cancel=$('toolingModalCancel');
    $('toolingModalTitle').textContent='新增联产方案';
    state.modalAction='joint-wizard';
    const eligible=()=>wizard.type==='多工装组合'?tools.filter(t=>Array.isArray(t.combinationToolIds)):
      tools.filter(t=>t.type==='模具'&&(t.products||[]).length>1&&jointTypeLabel(t.moldType)===wizard.type);
    const steps=()=>`<div class="joint-wizard-steps"><div class="${wizard.step>=1?'active':''}"><i>1</i><span>选择方案属性</span></div><b></b><div class="${wizard.step>=2?'active':''}"><i>2</i><span>选择模具与产品</span></div><b></b><div class="${wizard.step>=3?'active':''}"><i>3</i><span>补充规则并确认</span></div></div>`;
    const setFooter=(backText,nextText)=>{cancel.textContent=backText;confirm.textContent=nextText;cancel.onclick=wizard.step===1?null:()=>{wizard.step--;renderWizard();};confirm.onclick=()=>{if(wizard.step===1){wizard.step=2;renderWizard();return;}if(wizard.step===2){if(!wizard.mold){showToast(wizard.type==='多工装组合'?'请选择一套组合工装':'请选择一副适用模具');return;}if(wizard.selected.size<2){showToast('至少选择两个联产产品');return;}wizard.step=3;renderWizard();return;}state.modalAction='create-joint-plan';confirm.onclick=null;handleModalConfirm();};};
    const renderWizard=()=>{
      if(wizard.step===1){
        body.innerHTML=`${steps()}<div class="wizard-question"><b>本方案通过什么方式形成共同联产任务？</b><span>联产可以由单件多品工装形成，也可以由多件工装组合形成。</span></div><div class="joint-type-cards"><button class="${wizard.type==='左右件联产'?'selected':''}" data-joint-type="左右件联产"><i>左＋右</i><b>左右件联产</b><span>一副模具同时产出左件和右件，不能拆开生产。</span><small>例：左支架＋右支架</small></button><button class="${wizard.type==='多产品联产'?'selected':''}" data-joint-type="多产品联产"><i>1＋N</i><b>单工装多品</b><span>一件模具或夹具一次同时产出多个产品。</span><small>例：泵体＋密封压圈</small></button><button class="${wizard.type==='家族产品联产'?'selected':''}" data-joint-type="家族产品联产"><i>同系列</i><b>家族产品联产</b><span>一件家族工装同时产出多个同系列产品。</span><small>例：安装板＋加强片＋固定耳</small></button><button class="${wizard.type==='多工装组合'?'selected':''}" data-joint-type="多工装组合"><i>工装组</i><b>多工装组合</b><span>多件夹具、刀具或模具在同一设备和循环内共同使用。</span><small>例：组合底板＋定位夹具＋成型刀具</small></button></div>`;
        body.querySelectorAll('[data-joint-type]').forEach(btn=>btn.addEventListener('click',()=>{wizard.type=btn.dataset.jointType;wizard.mold=null;wizard.selected.clear();renderWizard();}));setFooter('取消','下一步');return;
      }
      if(wizard.step===2){
        const list=eligible();if(!wizard.mold&&list.length){wizard.mold=list[0];wizard.selected=new Set((wizard.mold.products||[]).map((_,i)=>i));wizard.primary=wizard.mold.products[0]?.code||'';}
        const products=wizard.mold?.products||[];const fixed=wizard.type==='左右件联产';
        const isCombo=wizard.type==='多工装组合',resourceLabel=isCombo?'组合工装':'适用模具';
        body.innerHTML=`${steps()}<div class="wizard-question"><b>选择${resourceLabel}和本方案联产产品</b><span>${isCombo?'仅显示已校验同设备、同工序的工装组合；全部必需工装将同时占用。':`${wizard.type}仅显示符合条件的模具；每循环产出从生产关系自动带出。`}</span></div><div class="mold-pick-search"><input class="form-control" id="wizardMoldSearch" placeholder="搜索${resourceLabel}编码或名称"></div><div class="wizard-mold-list">${list.map(t=>`<label class="${wizard.mold?.id===t.id?'selected':''}" data-mold-row="${t.id}"><input type="radio" name="wizardMold" ${wizard.mold?.id===t.id?'checked':''}><span><b>${isCombo?'组合：':''}${t.code} ${t.name}</b><small>${t.processes[0]} · ${isCombo?`${t.combinationToolIds.length}件工装`:`${(t.products||[]).length}项生产关系`} · ${t.status}</small></span></label>`).join('')||`<div class="empty-selection">当前方案属性没有符合条件的${resourceLabel}</div>`}</div>${wizard.mold&&isCombo?`<div class="joint-preview"><h4>组合工装明细</h4><dl>${wizard.mold.combinationToolIds.map(id=>tools.find(t=>t.id===id)).filter(Boolean).map((t,i)=>`<div><dt>${i===0?'主工装':'配套工装'}</dt><dd>${t.code} ${t.name}（${t.type}）</dd></div>`).join('')}</dl></div>`:''}${wizard.mold?`<div class="section-title joint-output-title">联产产品及产出关系 <span class="selection-count">已选 ${wizard.selected.size} 项</span></div><div class="wizard-product-list">${products.map((p,i)=>`<label class="${wizard.selected.has(i)?'selected':''}"><input type="checkbox" data-wizard-product="${i}" ${wizard.selected.has(i)?'checked':''} ${fixed||isCombo?'disabled':''}><span><b>${p.code} ${p.name}</b><small>${p.role} · 每循环产出 ${p.output}</small></span><em>${fixed||isCombo?'必须联产':'可选'}</em></label>`).join('')}</div>`:''}`;
        body.querySelectorAll('[data-mold-row]').forEach(row=>row.addEventListener('click',()=>{wizard.mold=list.find(t=>t.id===Number(row.dataset.moldRow));wizard.selected=new Set((wizard.mold.products||[]).map((_,i)=>i));wizard.primary=wizard.mold.products[0]?.code||'';renderWizard();}));
        body.querySelectorAll('[data-wizard-product]').forEach(input=>input.addEventListener('change',e=>{const i=Number(e.target.dataset.wizardProduct);e.target.checked?wizard.selected.add(i):wizard.selected.delete(i);renderWizard();}));
        $('wizardMoldSearch')?.addEventListener('input',e=>{const q=e.target.value.trim().toLowerCase();body.querySelectorAll('[data-mold-row]').forEach(row=>row.hidden=q&&!row.textContent.toLowerCase().includes(q));});setFooter('上一步','下一步');return;
      }
      const selected=Array.from(wizard.selected).map(i=>wizard.mold.products[i]).filter(Boolean);wizard.name=wizard.name||`${wizard.mold.name.replace('模','')}联产`;wizard.cycle=wizard.cycle||String(selected[0]?.cycle||'');
      const comboTools=(wizard.mold.combinationToolIds||[wizard.mold.id]).map(id=>tools.find(t=>t.id===id)).filter(Boolean);
      const toolingText=comboTools.map(t=>`${t.code} ${t.name}`).join(' ＋ ');
      body.innerHTML=`${steps()}<div class="wizard-question"><b>补充APS排产规则并确认方案结果</b><span>系统已带出组合工装、联产工序和每循环产出。</span></div><div class="form-grid"><div class="form-row"><label class="form-label">方案名称</label><input class="form-control" id="newJointName" value="${wizard.name}"></div><div class="form-row"><label class="form-label">状态</label><select class="form-control" id="newJointStatus"><option ${wizard.status==='启用'?'selected':''}>启用</option><option>停用</option></select></div><div class="form-row"><label class="form-label">可用设备范围</label><select class="form-control" id="newJointDevice"><option>${wizard.mold.deviceScope}</option></select></div><div class="form-row"><label class="form-label">组合循环节拍（分钟）</label><input class="form-control" id="newJointCycle" type="number" min="0.01" step="0.01" value="${wizard.cycle}"></div><div class="form-row"><label class="form-label">伴随超产规则</label><select class="form-control" id="newJointRule"><option>排产时人工确认</option><option>允许伴随超产</option><option>禁止无工单超产</option></select></div><div class="form-row"><label class="form-label">生效日期</label><input class="form-control" id="newJointDate" type="date" value=""></div></div><input id="newJointMold" type="hidden" value="${wizard.mold.id}">${selected.map((p,i)=>`<input type="checkbox" data-relation-index="${wizard.mold.products.indexOf(p)}" checked hidden><input type="radio" name="jointPrimary" value="${p.code}" ${i===0?'checked':''} hidden>`).join('')}<div class="joint-preview"><h4>方案结果预览</h4><dl><div><dt>方案属性</dt><dd>${wizard.type}</dd></div><div><dt>组合工装</dt><dd>${toolingText}</dd></div><div><dt>联产工序</dt><dd>${wizard.mold.processes[0]}</dd></div><div><dt>每循环产出</dt><dd>${selected.map(p=>`${p.name}${p.output}件`).join(' ＋ ')}</dd></div><div><dt>可用设备范围</dt><dd>${wizard.mold.deviceScope}</dd></div><div><dt>组合循环节拍</dt><dd id="previewCycle">${wizard.cycle}分钟</dd></div></dl></div><div class="joint-validation pass">✓ 保存时将继续检查工装同时可用、同设备同工序、重复方案和每循环产出完整性。</div>`;
      $('newJointName').addEventListener('input',e=>wizard.name=e.target.value);$('newJointCycle').addEventListener('input',e=>{wizard.cycle=e.target.value;$('previewCycle').textContent=`${e.target.value||'-'}分钟`;});setFooter('上一步','保存方案');
    };
    renderWizard();
  }

  function openJointWizard(){
    const wizard={step:1,masterToolId:null,selectedTools:new Set(),selectedProducts:new Set(),outputs:{},name:'',cycle:'',rule:'排产时人工确认',status:'启用'};
    const body=$('toolingModalBody'),confirm=$('toolingModalConfirm'),cancel=$('toolingModalCancel');
    const resourceTools=()=>tools.filter(t=>['模具','夹具','刀具','辅具'].includes(t.type));
    const selectedToolRows=()=>resourceTools().filter(t=>wizard.selectedTools.has(t.id)).sort((a,b)=>(a.id===wizard.masterToolId?-1:b.id===wizard.masterToolId?1:0));
    const commonProcesses=()=>{
      const rows=selectedToolRows();
      if(!rows.length)return [];
      return rows[0].processes.filter(p=>rows.every(t=>(t.processes||[]).includes(p)));
    };
    const commonDevice=()=>{
      const values=selectedToolRows().map(t=>t.deviceScope).filter(Boolean);
      return values.length&&values.every(x=>x===values[0])?values[0]:'';
    };
    const derivedProducts=()=>{
      const selected=selectedToolRows(),map=new Map(),outputCodes=new Set();
      selected.forEach(tool=>(tool.products||[]).forEach(p=>{
        const defines=p.definesOutput??(tool.type==='模具');
        const row=map.get(p.code)||{...p,sources:[],sourceDetails:[],outputDefined:false,outputSources:[]};
        if(!row.sources.includes(tool.code))row.sources.push(tool.code);
        row.sourceDetails.push({tool:tool.code,type:p.relationType||(tool.type==='模具'?'成型生产':'适用'),scope:p.relationScope||(tool.type==='模具'?'组合共享':'产品专用'),definesOutput:defines});
        if(defines){row.outputDefined=true;row.output=Number(p.output||1);row.outputSources.push(tool.code);outputCodes.add(p.code);}
        else if(!row.output)row.output=Number(p.output||1);
        map.set(p.code,row);
      }));
      let candidates=Array.from(map.values()).filter(p=>!outputCodes.size||outputCodes.has(p.code));
      const sharedTools=selected.filter(tool=>(tool.products||[]).some(p=>(p.required??true)&&(p.relationScope||(tool.type==='模具'?'组合共享':'产品专用'))==='组合共享'));
      if(sharedTools.length)candidates=candidates.filter(product=>sharedTools.every(tool=>(tool.products||[]).some(p=>p.code===product.code)));
      return candidates;
    };
    const unavailableReason=(tool)=>{
      const reasons=[];
      if(tool.status==='不可用')reasons.push('状态为不可用');
      if(Number(tool.available||0)<=0)reasons.push('当前可用数量为0');
      if(reasons.length&&Number(tool.repair||0)>0)reasons.push(`${tool.repair}件维修中`);
      if(reasons.length&&Number(tool.calibration||0)>0)reasons.push(`${tool.calibration}件待校准`);
      return reasons.join('；');
    };
    const suggestedToolIds=()=>{
      const ids=new Set();
      const selected=selectedToolRows();
      selected.forEach(t=>(t.combinationToolIds||[]).forEach(id=>ids.add(id)));
      tools.forEach(t=>{if((t.combinationToolIds||[]).some(id=>wizard.selectedTools.has(id)))(t.combinationToolIds||[]).forEach(id=>ids.add(id));});
      selected.forEach(t=>ids.delete(t.id));
      return ids;
    };
    const resourceRelation=(tool)=>{
      if(wizard.selectedTools.has(tool.id))return {state:'selected',rank:0,label:tool.id===wizard.masterToolId?'主工装':'已选择',reason:tool.id===wizard.masterToolId?'首件选择，作为组合匹配基准':'已加入当前组合'};
      const unavailable=unavailableReason(tool);
      if(unavailable)return {state:'blocked',rank:4,label:'不可用',reason:unavailable};
      const selected=selectedToolRows();
      if(!selected.length)return {state:'start',rank:1,label:'可选主工装',reason:(tool.products||[]).length?`可带出 ${(tool.products||[]).map(p=>p.code).join('、')}`:'尚未维护关联产品'};
      const rows=[...selected,tool];
      const processes=rows[0].processes.filter(p=>rows.every(t=>(t.processes||[]).includes(p)));
      if(!processes.length)return {state:'blocked',rank:4,label:'不可组合',reason:`工序不一致：${(tool.processes||[]).join('、')||'未维护工序'}`};
      const selectedDevice=selected.map(t=>t.deviceScope).filter(Boolean)[0]||'';
      if(selectedDevice&&!tool.deviceScope)return {state:'blocked',rank:4,label:'不可组合',reason:'设备适配范围未维护，无法确认能否在同一设备联产'};
      if(selectedDevice&&tool.deviceScope&&selectedDevice!==tool.deviceScope)return {state:'blocked',rank:4,label:'不可组合',reason:`设备范围不一致：${tool.deviceScope}`};
      const currentProducts=new Set(derivedProducts().map(p=>p.code));
      const additions=(tool.products||[]).map(p=>p.code).filter(code=>!currentProducts.has(code));
      const tightNote=tool.status==='紧张'?`；资源紧张，当前可用${tool.available}件`:'';
      if(suggestedToolIds().has(tool.id))return {state:'recommended',rank:1,label:'推荐配套',reason:`同属已维护资源组；共同工序 ${processes[0]}${tightNote}`};
      if(additions.length)return {state:'recommended',rank:1,label:'推荐配套',reason:`可补充联产产品 ${additions.join('、')}；共同工序 ${processes[0]}${tightNote}`};
      return {state:'compatible',rank:2,label:tool.status==='紧张'?'可组合·紧张':'可组合',reason:`共同工序 ${processes[0]}${tool.deviceScope?`；${tool.deviceScope}`:''}${tightNote}`};
    };
    const resourceCheck=()=>{
      const rows=selectedToolRows(),products=derivedProducts(),processes=commonProcesses();
      if(!rows.length)return {ok:false,message:'请至少选择一件工装资源'};
      if(rows.some(t=>t.status==='不可用'))return {ok:false,message:'所选资源中存在不可用工装'};
      if(rows.length>1&&!commonDevice())return {ok:false,message:'所选工装不属于同一可用设备范围'};
      if(!processes.length)return {ok:false,message:'所选工装没有共同适用工序'};
      if(products.length<2)return {ok:false,message:'当前组合只能带出一个联产产品，请继续选择关联其他产品的工装'};
      if(rows.length===1&&!products.some(p=>p.outputDefined))return {ok:false,message:'当前仅有产品适用关系，不能证明同时产出；请继续选择产出型工装或其他配套工装'};
      return {ok:true,message:`已形成 ${products.length} 个有效联产产品${products.some(p=>p.outputDefined)?'，产出关系可追溯':'，每循环产出需在下一步人工确认'}`};
    };
    const steps=()=>`<div class="joint-wizard-steps"><div class="${wizard.step>=1?'active':''}"><i>1</i><span>组装工装资源</span></div><b></b><div class="${wizard.step>=2?'active':''}"><i>2</i><span>确认联产产品</span></div><b></b><div class="${wizard.step>=3?'active':''}"><i>3</i><span>生成新方案</span></div></div>`;
    const setFooter=(backText,nextText,disabled=false)=>{
      cancel.textContent=backText;confirm.textContent=nextText;confirm.disabled=disabled;
      cancel.onclick=wizard.step===1?null:()=>{wizard.step--;renderWizard();};
      confirm.onclick=()=>{
        if(disabled)return;
        if(wizard.step===1){const products=derivedProducts();wizard.selectedProducts=new Set(products.map(p=>p.code));products.forEach(p=>wizard.outputs[p.code]=Number(p.output||1));wizard.step=2;renderWizard();return;}
        if(wizard.step===2){if(wizard.selectedProducts.size<2){showToast('至少保留两个联产产品');return;}wizard.step=3;renderWizard();return;}
        savePlan();
      };
    };
    const savePlan=async()=>{
      const selected=selectedToolRows(),process=commonProcesses()[0],device=commonDevice()||selected[0]?.deviceScope||'待APS匹配';
      const products=derivedProducts().filter(p=>wizard.selectedProducts.has(p.code));
      const name=$('newJointName')?.value.trim(),cycle=Number($('newJointCycle')?.value||0);
      if(!name){showToast('请填写方案名称');return;}
      if(!cycle){showToast('请填写大于0的组合循环节拍');return;}
      const toolKey=selected.map(t=>t.code).sort().join('|');
      const duplicate=customJointPlans.some(p=>(p.tooling||[]).map(t=>t.code).sort().join('|')===toolKey&&p.process===process);
      if(duplicate){showToast('相同工装组合和工序的联产方案已存在');return;}
      const existingProducts=new Map();
      customJointPlans.forEach(plan=>(plan.products||[]).forEach(p=>{if(!existingProducts.has(p.code))existingProducts.set(p.code,p);}));
      const nextNumber=Math.max(0,...customJointPlans.map(p=>Number((p.code.match(/(\d+)$/)||[])[1]||0)))+1;
      const planProducts=products.map((p,i)=>({code:p.code,name:p.name,role:p.role||`联产产品${i+1}`,output:Number(wizard.outputs[p.code]||1),orders:(existingProducts.get(p.code)?.orders||[]).map(o=>({...o}))}));
      const plan={code:`JCP-${String(nextNumber).padStart(3,'0')}`,name,mold:selected.length===1&&selected[0].type==='模具'?`${selected[0].code} ${selected[0].name}`:'',tooling:selected.map((t,i)=>({code:t.code,name:t.name,type:t.type,role:i===0?'主工装':'配套工装',qty:1,required:true,occupancy:'全程占用'})),toolingSummary:selected.length===1?`${selected[0].code} ${selected[0].name}`:`${selected.length}件组合工装（${selected.map(t=>t.type).join('＋')}）`,type:selected.length===1?'单工装多品':'多工装组合',process,device,cycle:cycle.toFixed(2),changeover:selected.reduce((n,t)=>n+Number(t.changeover||0),0),rule:$('newJointRule')?.value||wizard.rule,status:$('newJointStatus')?.value||wizard.status,complete:true,matchReady:planProducts.every(p=>p.orders.length>0),products:planProducts,outputs:planProducts.map((p,i)=>[`${p.code} ${p.name}`,p.role,String(p.output),i===0?'是':'否']),output:planProducts.map(p=>`${p.name}×${p.output}`).join('＋')+'/循环'};
      try { if(backendActive()) await window.BZApi.request('/aps/tooling/joint-plans',{method:'POST',body:JSON.stringify(plan)}); }
      catch(error){showToast(error.message||'联产方案保存失败');return;}
      customJointPlans.push(plan);
      closeModal();showToast(`已生成新联产方案 ${plan.code}`);
    };
    const renderWizard=()=>{
      state.modalAction='joint-wizard';$('toolingModalTitle').textContent='新增联产方案';
      if(wizard.step===1){
        const check=resourceCheck(),suggestions=resourceTools().filter(t=>resourceRelation(t).state==='recommended').reduce((list,t)=>{const rows=[...selectedToolRows(),...list,t],processOk=rows[0].processes.some(p=>rows.every(x=>(x.processes||[]).includes(p))),devices=rows.map(x=>x.deviceScope).filter(Boolean),deviceOk=!devices.length||devices.every(x=>x===devices[0]);if(processOk&&deviceOk)list.push(t);return list;},[]);
        const ordered=resourceTools().slice().sort((a,b)=>resourceRelation(a).rank-resourceRelation(b).rank||a.code.localeCompare(b.code));
        body.innerHTML=`${steps()}<div class="wizard-question"><b>${wizard.masterToolId?'系统已按主工装推荐配套资源':'先选择一件主工装作为组合起点'}</b><span>${wizard.masterToolId?'推荐依据：共同工序、设备适配范围、既有资源组和关联产品互补性。用户只需核对，不需要从整张清单盲目猜选。':'选择后，系统会自动把最适合共同使用的模具、夹具、刀具或辅具排到前面，并说明推荐理由。'}</span></div>${wizard.masterToolId?`<div class="joint-guide-summary"><div><span>当前主工装</span><b>${selectedToolRows()[0].code} ${selectedToolRows()[0].name}</b></div><div><span>已选资源</span><b>${selectedToolRows().length}件</b></div><div><span>已带出产品</span><b>${derivedProducts().map(p=>p.code).join('、')||'暂未带出'}</b></div>${suggestions.length?`<button class="drawer-btn primary" id="applyRecommendedTools" type="button">一键采用 ${suggestions.length} 件推荐配套</button>`:''}</div>`:''}<div class="joint-resource-legend"><span class="recommended">推荐配套</span><span class="compatible">可组合</span><span class="blocked">不可组合／不可用</span></div><div class="mold-pick-search"><input class="form-control" id="wizardToolSearch" placeholder="搜索工装编码、名称、类型、产品或工序"></div><div class="wizard-mold-list joint-resource-list">${ordered.map(t=>{const relation=resourceRelation(t),blocked=relation.state==='blocked';return `<label class="${wizard.selectedTools.has(t.id)?'selected ':''}${relation.state}" data-tool-row="${t.id}" data-blocked="${blocked?'1':'0'}"><input type="checkbox" ${wizard.selectedTools.has(t.id)?'checked':''} ${blocked?'disabled':''}><span><b>${t.code} ${t.name}</b><small>${t.type} · ${(t.processes||[]).join('、')} · ${t.deviceScope||'设备范围待维护'}</small><small>适用产品：${(t.products||[]).map(p=>p.code).join('、')||'暂无生产关系'}</small><small class="resource-reason">${relation.reason}</small></span><em class="resource-state">${relation.label}</em></label>`}).join('')}</div><div class="joint-validation ${check.ok?'pass':'warn'}">${check.ok?'✓':'!'} ${check.message}</div>`;
        body.querySelectorAll('[data-tool-row]').forEach(row=>row.addEventListener('click',e=>{e.preventDefault();const id=Number(row.dataset.toolRow),tool=tools.find(t=>t.id===id),relation=resourceRelation(tool);if(row.dataset.blocked==='1'){showToast(relation.reason);return;}if(wizard.selectedTools.has(id)){wizard.selectedTools.delete(id);if(wizard.masterToolId===id)wizard.masterToolId=selectedToolRows()[0]?.id||null;}else{wizard.selectedTools.add(id);if(!wizard.masterToolId)wizard.masterToolId=id;}renderWizard();}));
        $('applyRecommendedTools')?.addEventListener('click',()=>{suggestions.forEach(t=>wizard.selectedTools.add(t.id));renderWizard();});
        $('wizardToolSearch')?.addEventListener('input',e=>{const q=e.target.value.trim().toLowerCase();body.querySelectorAll('[data-tool-row]').forEach(row=>row.hidden=q&&!row.textContent.toLowerCase().includes(q));});
        setFooter('取消','下一步：确认产品',!check.ok);return;
      }
      const products=derivedProducts();
      if(wizard.step===2){
        body.innerHTML=`${steps()}<div class="wizard-question"><b>根据工装适用关系形成有效联产产品</b><span>系统先读取产出型工装，再校验组合共享资源的产品交集；产品专用夹具只验证对应产品，不会错误排除同组其他产品。</span></div><div class="joint-preview"><h4>已组装工装（${selectedToolRows().length}件）</h4><dl>${selectedToolRows().map((t,i)=>`<div><dt>${i===0?'主工装':'配套工装'}</dt><dd>${t.code} ${t.name}（${t.type}）</dd></div>`).join('')}</dl></div><div class="section-title joint-output-title">有效联产产品 <span class="selection-count">已选 ${wizard.selectedProducts.size} 项</span></div><div class="wizard-product-list">${products.map(p=>`<label class="${wizard.selectedProducts.has(p.code)?'selected':''}"><input type="checkbox" data-derived-product="${p.code}" ${wizard.selectedProducts.has(p.code)?'checked':''}><span><b>${p.code} ${p.name}</b><small>适用来源：${p.sourceDetails.map(s=>`${s.tool}（${s.type}/${s.scope}）`).join('、')}</small><small class="${p.outputDefined?'output-defined':'output-manual'}">${p.outputDefined?`产出来源：${p.outputSources.join('、')}`:'所选资源仅证明适用，每循环产出需人工确认'}</small></span><em>每循环 <input class="joint-output-input" data-output-code="${p.code}" type="number" min="1" value="${wizard.outputs[p.code]||p.output||1}"> 件</em></label>`).join('')}</div><div class="form-tip">刀具、普通夹具和辅具的产品绑定用于适配校验，不自动定义产出；只有“定义产出”的关系提供默认每循环产出。</div>`;
        body.querySelectorAll('[data-derived-product]').forEach(input=>input.addEventListener('change',()=>{input.checked?wizard.selectedProducts.add(input.dataset.derivedProduct):wizard.selectedProducts.delete(input.dataset.derivedProduct);renderWizard();}));
        body.querySelectorAll('[data-output-code]').forEach(input=>input.addEventListener('click',e=>e.stopPropagation()));
        body.querySelectorAll('[data-output-code]').forEach(input=>input.addEventListener('input',()=>wizard.outputs[input.dataset.outputCode]=Math.max(1,Number(input.value||1))));
        setFooter('上一步','下一步：生成方案',wizard.selectedProducts.size<2);return;
      }
      const chosen=products.filter(p=>wizard.selectedProducts.has(p.code));
      wizard.name=wizard.name||`${chosen.map(p=>p.name).join('/') }联产`;
      wizard.cycle=wizard.cycle||String(Math.max(...chosen.map(p=>Number(p.cycle||0)),0)||1);
      body.innerHTML=`${steps()}<div class="wizard-question"><b>生成一个全新的联产方案</b><span>工装组合和产品关系已固定；保存后，APS将按该方案识别可建立的联产任务。</span></div><div class="form-grid"><div class="form-row full"><label class="form-label">方案名称</label><input class="form-control" id="newJointName" value="${wizard.name}"></div><div class="form-row"><label class="form-label">联产工序</label><div class="form-control readonly-control">${commonProcesses()[0]}</div></div><div class="form-row"><label class="form-label">可用设备范围</label><div class="form-control readonly-control">${commonDevice()||selectedToolRows()[0]?.deviceScope||'待APS匹配'}</div></div><div class="form-row"><label class="form-label">组合循环节拍（分钟）</label><input class="form-control" id="newJointCycle" type="number" min="0.01" step="0.01" value="${wizard.cycle}"></div><div class="form-row"><label class="form-label">组合准备时间</label><div class="form-control readonly-control">${selectedToolRows().reduce((n,t)=>n+Number(t.changeover||0),0)}分钟</div></div><div class="form-row"><label class="form-label">伴随超产规则</label><select class="form-control" id="newJointRule"><option>排产时人工确认</option><option>允许伴随超产</option><option>禁止无工单超产</option></select></div><div class="form-row"><label class="form-label">状态</label><select class="form-control" id="newJointStatus"><option>启用</option><option>停用</option></select></div></div><div class="joint-preview"><h4>新方案数据链</h4><dl><div><dt>工装组合</dt><dd>${selectedToolRows().map(t=>`${t.code} ${t.name}`).join(' ＋ ')}</dd></div><div><dt>联产产品</dt><dd>${chosen.map(p=>`${p.code}×${wizard.outputs[p.code]||1}`).join(' ＋ ')}</dd></div><div><dt>共同工序</dt><dd>${commonProcesses()[0]}</dd></div><div><dt>同时占用</dt><dd>${selectedToolRows().length}件工装全程占用</dd></div></dl></div><div class="joint-validation pass">✓ 保存后生成新方案编码，不修改原工装台账和既有联产方案。</div>`;
      $('newJointName')?.addEventListener('input',e=>wizard.name=e.target.value);$('newJointCycle')?.addEventListener('input',e=>wizard.cycle=e.target.value);setFooter('上一步','保存并生成方案');
    };
    renderWizard();
  }

  function openJointPlanModal(){
    const plans=[...customJointPlans];
    const planOptions=plans.map((p,i)=>`<option value="${i}">${p.code} · ${p.name}</option>`).join('');
    openModal('联产方案','compound-scheme',`<div class="joint-plan-switch"><label>方案</label><select class="form-control" id="jointPlanSelect">${planOptions}</select><button class="drawer-btn" type="button" id="newJointPlanBtn">+ 新增方案</button></div><div class="form-tip">联产方案独立于工装类型，可引用一件或多件模具、夹具、刀具和辅具；所有必需工装将在联产任务时窗内统一占用。</div><div id="jointPlanDetail"></div>`);
    const renderPlan=(index)=>{
      const p=plans[index];
      const tooling=p.tooling||[{code:(p.mold||'').split(' ')[0],name:(p.mold||'').split(' ').slice(1).join(' '),type:'模具',role:'主工装',qty:1,required:true,occupancy:'全程占用'}];
      $('jointPlanDetail').innerHTML=`<div class="joint-plan-head"><div><b>${p.code} · ${p.name}</b><span>方案编码自动生成 · 引用工装台账和产品产出关系</span></div><span class="mini-tag ${p.status==='启用'?'green':'gray'}">${p.status}</span></div><div class="form-grid"><div class="form-row"><label class="form-label">联产方式</label><div class="form-control readonly-control">${p.type}</div></div><div class="form-row"><label class="form-label">联产工序</label><div class="form-control readonly-control">${p.process}</div></div><div class="form-row"><label class="form-label">可用设备范围</label><select class="form-control"><option>${p.device}</option></select></div><div class="form-row"><label class="form-label">组合循环节拍（分钟）</label><input class="form-control" type="number" value="${p.cycle}"></div><div class="form-row"><label class="form-label">组合准备时间（分钟）</label><input class="form-control" type="number" value="${p.changeover||0}"></div><div class="form-row"><label class="form-label">伴随超产规则</label><select class="form-control"><option>${p.rule}</option><option>排产时人工确认</option><option>允许伴随超产</option><option>禁止无工单超产</option></select></div></div><div class="section-title joint-output-title">组合工装（${tooling.length}件） <button class="section-action" type="button">+ 选择工装</button></div><table class="mini-table"><thead><tr><th>工装编码/名称</th><th>类型</th><th>组合角色</th><th>数量</th><th>占用方式</th></tr></thead><tbody>${tooling.map(t=>`<tr><td>${t.code} ${t.name}</td><td>${t.type}</td><td>${t.role}</td><td>${t.qty||1}</td><td>${t.occupancy||'全程占用'}</td></tr>`).join('')}</tbody></table><div class="section-title joint-output-title">联产产品及产出关系 <button class="section-action" type="button">+ 选择产品关系</button></div><table class="mini-table"><thead><tr><th>产品编码/名称</th><th>产出属性</th><th>每循环产出</th><th>主产品</th><th>来源</th></tr></thead><tbody>${p.outputs.map(row=>`<tr><td>${row[0]}</td><td>${row[1]}</td><td>${row[2]}</td><td>${row[3]}</td><td><span class="mini-tag">产品产出关系</span></td></tr>`).join('')}</tbody></table><div class="form-tip">联产必须发生在同一设备、同一任务时间窗和同一加工循环中；仅共用工装或连续安排的任务不属于联产。</div>`;
    };
    $('jointPlanSelect').addEventListener('change',e=>renderPlan(Number(e.target.value)));
    $('newJointPlanBtn').addEventListener('click',openJointWizard);
    renderPlan(0);
  }

  function openFixtureProductRelations(directToolId,directRelationId,directMode){
    const directTool=tools.find(t=>String(t.id)===String(directToolId));
    const renderEditor=(id,preferredToolId)=>{
      const relation=fixtureRelations.find(x=>x.id===id);
      const selectedToolId=relation?.toolId||preferredToolId||directToolId||tools[0]?.id;
      const selectedTool=tools.find(t=>String(t.id)===String(selectedToolId))||tools[0];
      const processes=Array.from(new Set([...processCatalog.map(item=>item.c_process_code||item.c_process_name), ...(selectedTool?.processes||[]), ...tools.flatMap(t=>t.processes||[]).filter(x=>x&&x!=='未绑定标准工序')])).filter(Boolean);
      const selectedProcess=relation?.process||selectedTool?.processes?.[0]||processes[0]||'';
      state.modalAction='fixture-relation-editor';
      $('toolingModalTitle').textContent=id?'修改工装工序绑定':'新增工装工序绑定';
      $('toolingModalBody').innerHTML=`<div class="fixture-editor-steps"><span class="active">1 选择工装</span><i>→</i><span class="active">2 绑定工序</span></div><div class="form-grid fixture-editor-grid"><div class="form-row full"><label class="form-label">工装资源</label><select class="form-control" id="fixtureRelationTool">${tools.map(t=>`<option value="${t.id}" ${String(t.id)===String(selectedToolId)?'selected':''}>${escapeHtml(t.type)} · ${escapeHtml(t.code)} · ${escapeHtml(t.name)}</option>`).join('')}</select></div><div class="form-row full"><label class="form-label">适用工序</label><select class="form-control" id="fixtureRelationOp">${processes.map(op=>{const master=processCatalog.find(item=>(item.c_process_code||item.c_process_name)===op);return `<option value="${escapeHtml(op)}" ${op===selectedProcess?'selected':''}>${escapeHtml(master?`${master.c_process_code} · ${master.c_process_name}`:op)}</option>`}).join('')}</select><div class="form-tip">工序选项来自 APS 数据库 active 工艺路线；金蝶同步有绑定时会自动带入，没有时可在此保存客户维护关系。</div></div></div><div class="fixture-auto-result"><span>绑定后排产用途</span><b>作为该工序的候选工装</b><small>排程时按工序匹配工装，并校验状态、数量与不可用时段。</small></div>`;
      $('toolingModalCancel').hidden=false;$('toolingModalCancel').textContent='取消';$('toolingModalConfirm').textContent='保存绑定';
      $('fixtureRelationTool').onchange=()=>renderEditor(id,$('fixtureRelationTool').value);
      $('toolingModalCancel').onclick=()=>{if(directToolId)closeModal();else renderList();};
      $('toolingModalConfirm').onclick=async()=>{
        const toolId=$('fixtureRelationTool').value,process=$('fixtureRelationOp').value;
        const duplicate=fixtureRelations.some(x=>x.id!==id&&x.toolId===toolId&&x.process===process);
        if(duplicate){showToast('该工装已绑定此工序');return;}
        const nextRelations=fixtureRelations.filter(item=>item.id!==id);
        const nextRelation={id:id||Date.now(),toolId,process,status:'生效'};
        nextRelations.push(nextRelation);
        try{
          const tool=tools.find(t=>String(t.id)===String(toolId));
          if(backendActive()) { if(id) await window.BZApi.request(`/aps/tooling/bindings/${encodeURIComponent(id)}`,{method:'DELETE'}); await window.BZApi.request(`/aps/tooling/${encodeURIComponent(toolId)}/bindings`,{method:'POST',body:JSON.stringify({processCode:process,processName:process})}); }
        }catch(error){showToast(error.message||'工装工序绑定保存失败');return}
        fixtureRelations=nextRelations;
        syncToolProcessFields();
        showToast('工装工序绑定已保存到后端');
        if(directToolId){closeModal();renderDrawerBody();}else renderList();
      };
    };
    const renderList=()=>{
      const rows=(directToolId?fixtureRelations.filter(r=>r.toolId===directToolId):fixtureRelations).map((relation,index)=>{const tool=tools.find(t=>t.id===relation.toolId);return `<tr><td>${index+1}</td><td><b>${escapeHtml(tool?.code||'-')}</b><div class="subtle">${escapeHtml(tool?.name||'工装不存在')}</div></td><td><span class="mini-tag">${escapeHtml(tool?.type||'-')}</span></td><td>${escapeHtml(relation.process||'未绑定')}</td><td><span class="mini-tag green">${escapeHtml(relation.status||'生效')}</span></td><td><button class="table-action fixture-edit-relation" data-relation-edit="${relation.id}">修改</button></td></tr>`}).join('');
      state.modalAction='fixture-relations';
      $('toolingModalTitle').textContent=directToolId?'维护工装工序绑定':'工装工序绑定';
      $('toolingModalBody').innerHTML=`<div class="fixture-relation-head"><div><b>工装与工序绑定</b><span>绑定后，APS仅在对应工序的候选工装中使用该工装。</span></div><button class="drawer-btn primary" id="newFixtureRelationBtn" type="button">+ 新增工序绑定</button></div><div class="fixture-flow-note"><b>维护逻辑：</b>选择工装 → 选择工序 → 保存绑定。博众没有联产方案，产品关系与产出规则不在本页维护。</div><div class="fixture-relation-search"><input class="form-control" id="fixtureRelationSearch" placeholder="搜索工装编码、名称、类型或工序"><span>共 ${(directToolId?fixtureRelations.filter(r=>r.toolId===directToolId):fixtureRelations).length} 条绑定</span></div><div class="fixture-relation-table-wrap"><table class="mini-table fixture-relation-table"><thead><tr><th>序号</th><th>工装编码/名称</th><th>类型</th><th>适用工序</th><th>状态</th><th>操作</th></tr></thead><tbody>${rows||'<tr><td colspan="6" class="empty-selection">暂无工序绑定</td></tr>'}</tbody></table></div>`;
      $('toolingModalConfirm').textContent='关闭';$('toolingModalCancel').hidden=true;
      $('newFixtureRelationBtn').onclick=()=>renderEditor(null,directToolId);
      $('fixtureRelationSearch').oninput=e=>{const q=e.target.value.trim().toLowerCase();document.querySelectorAll('.fixture-relation-table tbody tr').forEach(tr=>tr.hidden=q&&!tr.textContent.toLowerCase().includes(q));};
      document.querySelectorAll('[data-relation-edit]').forEach(btn=>btn.onclick=()=>renderEditor(Number(btn.dataset.relationEdit),directToolId));
      $('toolingModalConfirm').onclick=()=>{if(directToolId){closeModal();renderDrawerBody();}else closeModal();};
    };
    if(directMode==='edit' || directMode===undefined)renderEditor(directRelationId,directToolId);
    else renderList();
  }

  $('syncToolingBtn').addEventListener('click',async()=>{try{await loadTooling();tools.forEach(t=>t.sync='刚刚刷新');render();showToast('工装数据已从 APS 数据库刷新');}catch(error){showToast(error.message||'工装刷新失败');}});
  $('addToolingBtn').addEventListener('click',()=>openModal('新增APS本地补充工装','add',`<div class="form-grid"><div class="form-row"><label class="form-label">工装编码</label><input class="form-control" id="modalToolCode" placeholder="例如 BZ-GZ-020"></div><div class="form-row"><label class="form-label">工装名称</label><input class="form-control" id="modalToolName" placeholder="请输入名称"></div><div class="form-row"><label class="form-label">工装类型</label><select class="form-control" id="modalToolType"><option>印版</option><option>烫金版</option><option>刀模</option><option>治具</option><option>定位工装</option><option>通用工装</option><option>模板</option></select></div><div class="form-row"><label class="form-label">规格型号</label><input class="form-control" id="modalToolSpec"></div><div class="form-row"><label class="form-label">所属车间</label>${workshopSelect("modalToolWorkshop")}</div><div class="form-row full">${sharedScope("modalToolShared")}</div><div class="form-row"><label class="form-label">管理方式</label><select class="form-control" id="modalToolMode"><option>数量型</option><option>单件型</option></select></div><div class="form-row"><label class="form-label">总数量</label><input class="form-control" id="modalToolTotal" type="number" min="1" value="1"></div><div class="form-row full"><label class="form-label">默认工装切换时间（分钟）</label><input class="form-control" id="modalToolChange" type="number" min="0" value="15"></div></div><div class="form-tip">仅用于第三方系统未覆盖的APS本地补充工装；采购、入库和领用仍由外部系统负责。</div>`));
  $('compoundSchemeBtn')?.addEventListener('click',openJointPlanModal);
  $('batchToolStatusBtn').addEventListener('click',()=>{if(requireSelection())openModal('批量设置工装状态','batch-status',`<div class="form-row"><label class="form-label">已选择 ${selectedCount()} 条工装</label><select class="form-control" id="modalBatchStatus"><option>正常</option><option>紧张</option><option>不可用</option><option>冻结</option></select></div><div class="form-tip">已存在未来排产占用时，实际系统应先展示受影响任务并要求二次确认。</div>`);});
  $('batchChangeoverBtn').addEventListener('click',()=>{if(requireSelection())openModal('批量设置默认工装切换时间','batch-change',`<div class="form-row"><label class="form-label">默认工装切换时间（分钟）</label><input class="form-control" id="modalBatchChange" type="number" min="0" value="20"></div><div class="form-tip">工序—工装绑定或工装—设备组合已设置专用时间时，专用时间优先。</div>`);});
  $('manageToolCategoryBtn').addEventListener('click',()=>{
    const rows = categories.map((name,index)=>`<div class="category-maintain-row"><span class="category-order">${index+1}</span><input class="form-control category-name" value="${escapeHtml(name)}"><label class="category-toggle"><input class="category-enabled" type="checkbox" checked>启用</label><button class="category-remove" type="button">删除</button></div>`).join('');
    openModal('工装分类维护','categories',`<div class="category-maintain-head"><span>顺序</span><span>分类名称</span><span>状态</span><span>操作</span></div><div id="categoryMaintainList">${rows}</div><button class="drawer-btn category-add" id="addCategoryRow" type="button">+ 新增分类</button><div class="form-tip">分类保存后自动生成左侧二级目录。已有工装的分类应先迁移再停用；分类只维护一级，不继续建立下级分类。</div>`);
    $('addCategoryRow').addEventListener('click',()=>{const list=$('categoryMaintainList');const row=document.createElement('div');row.className='category-maintain-row';row.innerHTML=`<span class="category-order">${list.children.length+1}</span><input class="form-control category-name" placeholder="请输入分类名称"><label class="category-toggle"><input class="category-enabled" type="checkbox" checked>启用</label><button class="category-remove" type="button">删除</button>`;list.appendChild(row);});
    $('categoryMaintainList').addEventListener('click',e=>{if(!e.target.closest('.category-remove'))return;const row=e.target.closest('.category-maintain-row');const name=row.querySelector('.category-name').value.trim();if(tools.some(t=>t.type===name)){row.querySelector('.category-enabled').checked=false;showToast('该分类已有工装，已改为停用');return;}row.remove();Array.from($('categoryMaintainList').children).forEach((x,i)=>x.querySelector('.category-order').textContent=i+1);});
  });
  $('addToolingBtn').addEventListener('click',()=>{
    const select=$('modalToolType');
    if(!select)return;
    select.innerHTML=categories.map(x=>`<option>${escapeHtml(x)}</option>`).join('');
    select.value=categories.includes(state.type)?state.type:categories[0];
    select.disabled=Boolean(state.type);
    if(state.type){
      select.title=`当前从“${state.type}”分类进入，工装类型已锁定`;
      const tip=document.createElement('div');
      tip.className='locked-category-tip';
      tip.textContent=`当前从“${state.type}”分类新增，工装类型固定为“${state.type}”。如需选择其他类型，请从“全部工装”进入。`;
      select.closest('.form-row')?.appendChild(tip);
    }
  });
  $('exportToolingBtn').addEventListener('click',exportCsv);
  $('refreshToolingBtn').addEventListener('click',async()=>{try{await loadTooling();showToast('工装列表已从后端刷新')}catch(error){showToast(error.message||'工装列表刷新失败')}});

  window.JGTooling = Object.freeze({setCategory,syncCategories});
  const toolingNavGroup=document.querySelector('.tooling-nav-group');
  const toolingNavParent=toolingNavGroup?.querySelector('.result-nav-parent');
  document.querySelectorAll('[data-tooling-category]').forEach(btn=>btn.addEventListener('click',e=>{
    e.preventDefault(); e.stopPropagation();
    document.querySelectorAll('[data-tooling-category]').forEach(x=>x.classList.toggle('on',x===btn));
    if(toolingNavGroup?.classList.contains('collapsed')) toolingNavGroup.classList.remove('collapsed');
    toolingNavParent?.setAttribute('aria-expanded','true');
    toolingNavParent?.click();
    if(toolingNavGroup?.classList.contains('collapsed')) toolingNavGroup.classList.remove('collapsed');
    setCategory(btn.dataset.toolingCategory||'');
  }));
  syncCategoryOptions();
  render();
  window.addEventListener('bz:login-success',loadTooling);
  window.addEventListener('bz:backend-refresh',loadTooling);
  if(window.localStorage.getItem('bz.accessToken')) loadTooling();
})();
