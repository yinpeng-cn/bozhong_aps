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
  const backendActive=()=>!!(window.BZApi&&(window.localStorage.getItem('bz.accessToken')||window.sessionStorage.getItem('bz.accessToken')));

  // 主列表的关联工序与详情中的绑定关系共用同一份数据，避免出现列表与详情不一致。
  let toolingLoadSeq=0;
  let toolingController=null,toolingNeedsLoad=true;
  let toolingLoading=false,toolingLoaded=false,toolingLoadError='';
  let outageReadSeq=0;
  let occupancyReadSeq=0;
  let bindingEditor=null;
  let workshopOptions=['印刷车间','机械车间','制袋车间','包装车间'];
  const workshopSelect=(id,value='')=>`<select class="form-control" id="${id}"><option value="">请选择所属车间</option>${[...new Set([...workshopOptions,'全厂共享',value].filter(Boolean))].map(w=>`<option ${w===value?'selected':''}>${escapeHtml(w)}</option>`).join('')}</select>`;
  const sharedScope=(id,values=[])=>`<div id="${id}" class="form-tip">共享工装适用车间：${workshopOptions.map(w=>`<label><input type="checkbox" value="${w}" ${values.includes(w)?'checked':''}>${w}</label>`).join('')}</div>`;
  let processCatalog = [];
  tools.forEach(tool=>{tool.unavailablePeriods=tool.unavailablePeriods||[];});
  async function loadJointPlans(signal){
    try{
      const result=await window.BZApi.request('/aps/tooling/joint-plans',{signal});
      if(!signal.aborted)customJointPlans.splice(0,customJointPlans.length,...(result.items||[]));
    }catch(error){
      if(!signal.aborted)showToast(error.message||'联产方案加载失败');
    }
  }
  async function loadProcesses(signal){
    try{
      const result=await window.BZApi.request('/aps/processes',{signal});
      if(signal.aborted)return;
      processCatalog=result.items||[];
      if(result.workshops?.length)workshopOptions=result.workshops;
    }catch(error){
      if(signal.aborted)return;
      processCatalog=[];
      showToast(error.message||'工序主数据加载失败');
    }
  }
  function cancelToolingLoad(){
    if(!toolingController)return;
    ++toolingLoadSeq;
    toolingController.abort();
    toolingController=null;
    toolingLoading=false;
  }
  let pendingToolingLoad=null;
  function loadTooling(){
    const task=readTooling();
    pendingToolingLoad=task;
    return task.finally(()=>{if(pendingToolingLoad===task)pendingToolingLoad=null});
  }
  async function readTooling(){
    if(!backendActive())return;
    cancelToolingLoad();
    const seq=++toolingLoadSeq,controller=new AbortController(),{signal}=controller;
    toolingController=controller;
    toolingNeedsLoad=true;
    toolingLoading=true;
    toolingLoadError='';
    render();
    const timeout=setTimeout(()=>controller.abort(),5000);
    try {
      const [result]=await Promise.all([
        window.BZApi.request('/aps/tooling?include_planned_counts=true&include_details=true',{signal,priority:'high'}),
        loadJointPlans(signal),
        loadProcesses(signal),
      ]);
      if(seq!==toolingLoadSeq)return;
      if(signal.aborted)throw new Error('工装加载超时');
      tools=result.items.map(t=>{
        const extra=t.j_extra_data&&typeof t.j_extra_data==='object'?t.j_extra_data:{};
        const instances=t.instances||[],bindings=t.processBindings||[];
        const countStatuses=(...statuses)=>instances.filter(i=>statuses.includes(String(i.c_tool_status||''))).length;
        return {
          id:t.c_tool_id,code:t.c_tool_code,name:t.c_tool_name,type:t.c_tool_type||'通用工装',spec:t.c_specification||'',
          workshop:t.c_workshop_code||'',location:t.c_location||'',mode:extra.mode||'数量型',
          total:Number(t.n_total_quantity)||instances.length,available:instances.length?countStatuses('available'):Number(t.n_available_quantity)||0,
          planned:Number(t.planned_count||0),actual:countStatuses('occupied','actual','实际占用'),
          repair:countStatuses('repair','unavailable','不可用','维修'),calibration:countStatuses('calibration','待校准'),
          processes:bindings.map(b=>b.c_process_code).filter(Boolean),bindings,instances,
          priority:extra.priority||'主用',changeover:Number(t.n_changeover_minutes)||0,participatesInAps:extra.participatesInAps!==false,
          status:({available:'正常',maintenance:'维修',unavailable:'不可用',frozen:'冻结'}[String(t.c_tool_status||'').toLowerCase()]||t.c_tool_status||'正常'),
          allowedWorkshops:Array.isArray(extra.allowedWorkshops)?extra.allowedWorkshops:[],
          source:extra.simulated?'APS模拟资源':'APS本地配置',sync:'本地已保存',
          calibrationRequired:instances.some(i=>i.d_calibration_due_time),deviceScope:extra.deviceScope||'',
          products:Array.isArray(extra.products)?extra.products:[],unavailablePeriods:(t.unavailability||[]).map(outagePeriod),note:extra.note||''
        };
      });
      categories=[...new Set(tools.map(t=>t.type).filter(Boolean))];
      if(state.currentTool)state.currentTool=tools.find(tool=>tool.id===state.currentTool.id)||null;
      toolingLoading=false;
      toolingLoaded=true;
      syncCategoryOptions();render();
      if(state.currentTool&&['applicability','availability','occupancy','logs'].includes(state.currentTab))renderDrawerBody();
      if(state.currentTool&&state.currentTab==='availability')refreshOutages(state.currentTool);
      toolingNeedsLoad=false;
      return true;
    }catch(error){
      if(seq!==toolingLoadSeq)return;
      toolingLoading=false;
      toolingLoadError=signal.aborted?'工装加载超时':'工装加载失败';
      controller.abort();
      render();
    }finally{
      clearTimeout(timeout);
      if(toolingController===controller)toolingController=null;
    }
  }


  async function persistToolState(tool, overrides={}){
    const {products,...payload}=overrides;
    if(products)payload.extra={products};
    await window.BZApi.request(`/aps/tooling/${encodeURIComponent(tool.id)}`,{method:'PUT',body:JSON.stringify(payload)});
  }

  function processLabel(code,name){
    return name&&code!==name?`${code} · ${name}`:code;
  }
  function escapeHtml(value){
    return String(value == null ? '' : value).replace(/[&<>"]/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[ch]));
  }

  function localMinute(value){
    const date=new Date(value);
    const pad=n=>String(n).padStart(2,'0');
    return `${date.getFullYear()}-${pad(date.getMonth()+1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
  }

  function outagePeriod(row){
    return {id:row.c_unavailable_id,start:row.d_start_time,end:row.d_end_time,
      instanceId:row.c_tool_instance_id,reason:row.c_reason,affectedTasks:row.affectedTasks};
  }

  async function refreshOutages(tool){
    const seq=++outageReadSeq;
    try{
      const data=await window.BZApi.request(`/aps/tooling/${encodeURIComponent(tool.id)}/unavailability`);
      if(seq!==outageReadSeq||state.currentTool!==tool)return;
      tool.unavailablePeriods=data.items.map(outagePeriod);
      if(state.currentTab==='availability')renderDrawerBody();
      render();
    }catch(error){if(seq===outageReadSeq)showToast(error.message||'工装停用时段刷新失败');}
  }

  const toolingClock=new Intl.DateTimeFormat('sv-SE',{
    timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'
  });

  function showChanges(tool,body){
    body.innerHTML = `<div class="section-title">变更记录</div>
      <ol class="log-list tooling-history" aria-label="变更记录"></ol>
      <div class="tooling-history-status" role="status"></div>`;
    const list=body.querySelector('.tooling-history'),footer=body.querySelector('.tooling-history-status');
    let cursor=null;
    function button(label){
      const btn=document.createElement('button');
      btn.type='button';btn.className='table-action';btn.textContent=label;
      btn.onclick=readPage;footer.replaceChildren(btn);
    }
    async function readPage(){
      footer.textContent='正在读取变更记录…';
      const query=new URLSearchParams({limit:'50',include_snapshots:'false'});
      if(cursor)query.set('cursor',cursor);
      try{
        const page=await window.BZApi.request(`/aps/tooling/${encodeURIComponent(tool.id)}/changes?${query}`);
        if(!list.isConnected||state.currentTool!==tool)return;
        const entries=page.items.map(item=>`<li class="log-item">
          <div class="log-time"><time datetime="${escapeHtml(item.d_create_time)}">${escapeHtml(toolingClock.format(new Date(item.d_create_time)))}</time> · ${escapeHtml(item.actor)}</div>
          <p class="log-content">${escapeHtml(item.summary)}</p></li>`).join('');
        list.insertAdjacentHTML('beforeend',entries);
        cursor=page.nextCursor;
        if(cursor)button('加载更早记录');
        else footer.textContent=list.childElementCount?'':'暂无工装变更记录';
      }catch(error){
        if(!list.isConnected||state.currentTool!==tool)return;
        button('重试');
        footer.prepend(document.createTextNode((error.message||'变更记录读取失败')+' '));
      }
    }
    readPage();
  }

  function occupancyPeriod(start,end){
    const from=toolingClock.format(new Date(start)),to=toolingClock.format(new Date(end));
    const sameDay=from.slice(0,10)===to.slice(0,10),sameYear=from.slice(0,4)===to.slice(0,4);
    return {full:`${from} — ${to}（北京时间，含准备）`,
      text:`${sameYear?from.slice(5):from}—${sameDay?to.slice(11):sameYear?to.slice(5):to}`};
  }

  function occupancyRows(items){
    const tasks=new Map();
    for(const item of items){
      let task=tasks.get(item.c_task_id);
      if(!task){task={item,instances:new Set()};tasks.set(item.c_task_id,task)}
      task.instances.add(item.c_tool_instance_id);
    }
    return [...tasks.values()].map(({item,instances})=>{
      const period=occupancyPeriod(item.d_occupied_start_time,item.d_plan_end_time);
      const version=item.c_schedule_version_no||item.c_schedule_version_id;
      const order=item.c_order_no||item.c_order_id;
      const label=item.order_display_line?`${order}-${String(item.order_display_line).padStart(2,'0')}`:order;
      const candidate=item.c_schedule_status==='candidate';
      const status=candidate?'已预排':({running:'占用中',in_progress:'占用中',paused:'已暂停',dispatched:'已下发'}[item.c_task_status]||'已锁定');
      const cells=[version,label,item.c_process_name||item.c_process_code||'—',item.c_resource_code||item.c_resource_id||'设备待分配'];
      return `<tr>${cells.map(value=>`<td title="${escapeHtml(value)}">${escapeHtml(value)}</td>`).join('')}
        <td title="${escapeHtml(period.full)}">${escapeHtml(period.text)}</td><td>${instances.size} 件</td>
        <td><span class="mini-tag ${candidate?'':'green'}" title="${candidate?'候选排产版本':'正式排产版本'}">${status}</span></td></tr>`;
    }).join('');
  }

  async function showOccupancy(tool,body){
    const seq=++occupancyReadSeq;
    body.innerHTML=`<div class="section-title">未来排产占用</div>
      <div class="tool-occupancy-wrap"><table class="mini-table tool-occupancy-table"><thead><tr>
      <th>排产版本</th><th>工单/子批次</th><th>工序</th><th>设备</th><th title="北京时间，含工装准备时间">占用时间</th><th title="该任务分配的本工装实例数">占用数量</th><th>状态</th>
      </tr></thead><tbody><tr><td colspan="7" class="empty-selection">正在读取排产占用…</td></tr></tbody></table></div>`;
    const rows=body.querySelector('tbody');
    try{
      const data=await window.BZApi.request(`/aps/tooling/${encodeURIComponent(tool.id)}/occupancy?include_preplans=true`);
      if(seq!==occupancyReadSeq||!rows.isConnected||state.currentTool!==tool)return;
      rows.innerHTML=occupancyRows(data.items)||'<tr><td colspan="7" class="empty-selection">该工装暂无未来排产占用记录</td></tr>';
    }catch(error){
      if(seq!==occupancyReadSeq||!rows.isConnected||state.currentTool!==tool)return;
      rows.innerHTML=`<tr><td colspan="7" class="empty-selection">${escapeHtml(error.message||'排产占用加载失败')} <button type="button" class="action-link" data-drawer-action="retry-occupancy">重试</button></td></tr>`;
    }
  }

  function availableForAps(tool){
    if(!tool.participatesInAps||!['正常','紧张','ready','就绪','可用'].includes(tool.status))return 0;
    const now=Date.now();
    const active=tool.unavailablePeriods.filter(p=>Date.parse(p.start)<=now&&now<Date.parse(p.end));
    return tool.instances.filter(i=>['available','ready','正常','就绪','可用'].includes(i.c_tool_status)
      &&(!i.d_calibration_due_time||Date.parse(i.d_calibration_due_time)>now)
      &&!active.some(p=>!p.instanceId||p.instanceId===i.c_tool_instance_id)).length;
  }

  function affectedTaskList(tasks){
    if(!tasks)return '';
    if(!tasks.length)return '<div class="time-sub">此时段没有受影响的排产任务</div>';
    const rows=tasks.map(t=>`<li>${escapeHtml(t.orderNo||t.taskId)} · ${escapeHtml(t.processName||'工序未登记')} · ${t.versionStatus==='formal'?'正式':'预排'} ${escapeHtml(t.versionNo)} · ${escapeHtml(t.taskId)}${t.possible?'（实例待核实）':''}</li>`).join('');
    return `<details class="tooling-outage-impact"><summary>受影响任务 ${tasks.length} 项</summary><ul>${rows}</ul></details>`;
  }

  function openOutageEditor(tool){
    const choices=tool.instances.map(i=>`<option value="${escapeHtml(i.c_tool_instance_id)}">${escapeHtml(i.c_instance_code)}</option>`).join('');
    openModal('设置 APS 本地不可用时段','add-unavailable',`<div class="form-grid">
      <div class="form-row full"><label class="form-label" for="unavailableInstance">停用范围</label><select class="form-control" id="unavailableInstance"><option value="">此工装的全部实例</option>${choices}</select></div>
      <div class="form-row"><label class="form-label" for="unavailableStart">停用开始时间</label><input class="form-control" id="unavailableStart" type="datetime-local" value="${localMinute(Date.now())}"></div>
      <div class="form-row"><label class="form-label" for="unavailableEnd">恢复可用时间</label><input class="form-control" id="unavailableEnd" type="datetime-local"></div>
      <div class="form-row full"><label class="form-label" for="unavailableReason">原因</label><select class="form-control" id="unavailableReason"><option>工装故障</option><option>临时冻结</option><option>计划外借</option><option>其他排产限制</option></select></div>
      </div><div class="form-tip" id="unavailableImpact" aria-live="polite">选择恢复可用时间后可查看受影响任务。</div>`);
    const impact=$('unavailableImpact');
    let revision=0;
    async function preview(){
      const token=++revision;
      const payload=outageInput();
      if(!payload){impact.textContent='结束时间须晚于开始时间。';return;}
      impact.textContent='正在检查已排任务…';
      try{
        const data=await window.BZApi.request(`/aps/tooling/${encodeURIComponent(tool.id)}/unavailability/preview`,{method:'POST',body:JSON.stringify(payload)});
        if(token===revision)impact.innerHTML=affectedTaskList(data.affectedTasks);
      }catch(error){if(token===revision)impact.textContent=error.message||'受影响任务查询失败';}
    }
    ['unavailableStart','unavailableEnd','unavailableInstance'].forEach(id=>$(id).addEventListener('change',preview));
  }

  function outageInput(){
    const start=new Date($('unavailableStart').value),end=new Date($('unavailableEnd').value);
    if(!(end>start))return null;
    return {startTime:start.toISOString(),endTime:end.toISOString(),
      instanceId:$('unavailableInstance').value||null,reason:$('unavailableReason').value};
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
    const showStatus=toolingLoading||Boolean(toolingLoadError)||!toolingLoaded;
    const placeholder=toolingLoading
      ? '<span class="tooling-table-status is-loading" role="status">正在加载工装…</span>'
      : toolingLoadError
        ? `<span class="tooling-table-status" role="status">${escapeHtml(toolingLoadError)} <button type="button" class="action-link" data-tooling-retry>重试</button></span>`
        : toolingLoaded
          ? `<span class="tooling-table-status" role="status">${tools.length?'未找到符合条件的工装':'暂无工装'}</span>`
          : '';
    tbody.setAttribute('aria-busy',String(toolingLoading));
    tbody.innerHTML = rows.map((tool,index) => {
      const selected = state.selected.has(tool.id);
      const boundProcesses = tool.processes;
      const extraProcess = boundProcesses.length > 1 ? `<div class="process-more">另 ${boundProcesses.length-1} 项</div>` : '';
      return `<tr data-id="${tool.id}" class="${selected?'selected':''}">
        <td class="col-check"><input class="table-check row-check" type="checkbox" data-id="${tool.id}" ${selected?'checked':''}></td>
        <td class="col-seq">${start+index+1}</td>
        <td><div class="tool-code">${escapeHtml(tool.code)}</div><div class="tool-name">${escapeHtml(tool.name)}</div></td>
        <td><div>${escapeHtml(tool.type)}</div><div class="subtle">${escapeHtml(tool.spec)}</div></td>
        <td><span class="mode-pill ${tool.mode==='单件型'?'single':''}">${escapeHtml(tool.mode)}</span></td>
        <td><div class="count-pair"><span class="count-main">${tool.total}</span><span class="count-sep">/</span><span class="count-available">${availableForAps(tool)}可排</span></div><div class="subtle">${escapeHtml(tool.workshop)}</div></td>
        <td><div class="count-pair"><span title="正式版本中的计划占用">${tool.planned}计划</span><span class="count-sep">/</span><span>${tool.actual}实际</span></div><div class="subtle">未来占用不计入库存合计</div></td>
        <td><div class="count-pair"><span class="${tool.repair?'count-alert':''}">${tool.repair}维修</span><span class="count-sep">/</span><span class="${tool.calibration?'count-alert':''}">${tool.calibration}待校准</span></div><div class="subtle">${escapeHtml(tool.location)}</div></td>
        <td><div class="process-list"><div class="process-main">${escapeHtml(boundProcesses[0]||'未绑定')}</div>${extraProcess}</div></td>
        <td>${tool.changeover?tool.changeover+' 分钟':'不计时（需到位）'}</td>
        <td><span class="status-pill ${statusClass(tool.status)}">${escapeHtml(tool.status)}</span></td>
        <td><button class="action-link detail-btn" data-id="${tool.id}" type="button">详情</button></td>
      </tr>`;
    }).join('') || `<tr><td colspan="12" class="tooling-table-placeholder">${placeholder}</td></tr>`;
    tbody.querySelector('[data-tooling-retry]')?.addEventListener('click',loadTooling);

    const searchMeta=$('toolingSearchMeta');
    searchMeta.innerHTML=showStatus?(rows.length?placeholder:''):`当前显示 ${data.length} 条工装`;
    searchMeta.querySelector('[data-tooling-retry]')?.addEventListener('click',loadTooling);
    $('toolingPagerInfo').textContent = !rows.length&&showStatus?'':`共 ${data.length} 条，第 ${state.page}/${pageCount} 页`;
    const pager = $('toolingPagerButtons');
    pager.hidden=!rows.length&&showStatus;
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
    state.currentTool=null;
    ++occupancyReadSeq;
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
        ${detail('默认换膜时间（分钟）',`<input class="detail-input" id="toolChangeoverEdit" type="number" min="0" step="any" value="${t.changeover}">`)}
        ${detail('工装状态',`<select class="detail-select" id="toolStatusEdit">${[...new Set([t.status,'正常','维修','不可用','冻结','紧张'])].map(status=>`<option ${status===t.status?'selected':''}>${escapeHtml(status)}</option>`).join('')}</select>`)}
        ${detail('是否参与APS排产',`<select class="detail-select" id="toolApsParticipationEdit"><option value="true" ${t.participatesInAps?'selected':''}>是</option><option value="false" ${t.participatesInAps?'':'selected'}>否</option></select>`)}
        ${t.type==='模具'?detail('默认使用优先级',`<select class="detail-select" id="toolPriorityEdit">${['主用','次选','备用'].map(value=>`<option ${value===t.priority?'selected':''}>${value}</option>`).join('')}</select>`):''}
      </div><div class="readonly-note">开班首项任务免计工序准备和换膜时间。班中或加班换膜时，两项用时相加。</div>`;
      return;
    }
    if(state.currentTab==='quantity'){
      const metrics = [['总数量',t.total,''],['可用数量',t.available,'good'],['实际占用',t.actual,''],['不可用数量',t.repair,t.repair?'danger':''],['待校准',t.calibration,t.calibration?'warn':'']];
      const instances = (t.instances||[]).map(i=>{const raw=String(i.c_tool_status||'available').toLowerCase();const status={available:'可用',occupied:'实际占用',actual:'实际占用',repair:'维修',unavailable:'不可用',calibration:'待校准'}[raw]||i.c_tool_status;return `<tr><td>${escapeHtml(i.c_instance_code)}</td><td><span class="instance-status ${raw}">${escapeHtml(status)}</span></td><td>${escapeHtml(i.c_workshop_code||t.location||'—')}</td><td>${escapeHtml(i.current_resource||i.c_resource_code||'—')}</td><td>${escapeHtml(i.current_task_id||'—')}</td>${t.type==='模具'?`<td>${t.effectiveCavities??'-'} / ${t.designCavities??'-'}</td>`:''}<td>${escapeHtml(i.d_update_time||t.sync)}</td></tr>`}).join('')||'<tr><td colspan="7" class="empty-selection">暂无工装实例，请新增实例后查看实体状态</td></tr>';
      body.innerHTML = `<div class="section-title">数量与实体</div><div class="metric-grid">${metrics.map(m=>`<div class="metric-box"><div class="metric-label">${m[0]}</div><div class="metric-value ${m[2]}">${m[1]}</div></div>`).join('')}</div>
      <div class="drawer-note info"><b>数量校验：</b>总数量 = 可用 + 实际占用 + 不可用 + 待校准。计划占用表示未来时间窗，不重复计入实体状态合计。</div>
      ${t.mode==='单件型'?`<div class="section-title" style="margin-top:16px">工装实例</div><table class="mini-table"><thead><tr><th>实例编号</th><th>状态</th><th>当前区域</th><th>当前设备</th><th>当前任务</th>${t.type==='模具'?'<th>有效/设计腔数</th>':''}<th>更新时间</th></tr></thead><tbody>${instances}</tbody></table>`:`<div class="section-title" style="margin-top:16px">数量台账</div><table class="mini-table"><thead><tr><th>状态</th><th>数量</th><th>来源</th><th>更新时间</th></tr></thead><tbody><tr><td>可用</td><td>${t.available}</td><td>${t.source}</td><td>${t.sync}</td></tr><tr><td>计划占用</td><td>${t.planned}</td><td>APS排程任务</td><td>后端实时</td></tr><tr><td>实际占用</td><td>${t.actual}</td><td>工装实例台账</td><td>后端实时</td></tr><tr><td>不可用</td><td>${t.repair}</td><td>工装实例台账</td><td>后端实时</td></tr><tr><td>待校准</td><td>${t.calibration}</td><td>工装实例台账</td><td>后端实时</td></tr></tbody></table>`}`;
      if(window.BZAccess?.can('MASTER_DATA_WRITE','write')){
        const controls=document.createElement('div');controls.className='engine-issue-actions';
        if(t.instances.length){
          const select=document.createElement('select');select.setAttribute('aria-label','选择工装实例');
          t.instances.forEach(i=>select.add(new Option(i.c_instance_code,i.c_tool_instance_id)));
          const edit=document.createElement('button');edit.type='button';edit.className='drawer-btn';edit.textContent='配置实例';
          edit.onclick=()=>openInstanceConfiguration(t,t.instances.find(i=>i.c_tool_instance_id===select.value));
          controls.append(select,edit);
        }
        const add=document.createElement('button');add.type='button';add.className='drawer-btn';add.textContent='新增实例';
        add.onclick=()=>openInstanceConfiguration(t,null);controls.append(add);body.append(controls);
      }
      return;
    }
    if(state.currentTab==='applicability'){
      const processCards=t.bindings.map(row=>`<div class="tool-route-relation"><b>${escapeHtml(processLabel(row.c_process_code,row.c_process_name))}</b><div class="tool-route-stats"><em>生效</em><button class="table-action" type="button" data-edit-process-binding="${escapeHtml(row.c_binding_id)}">修改</button></div></div>`).join('');
      body.innerHTML = `<div class="section-title">工装工序绑定 <button class="section-action" type="button" data-drawer-action="add-binding">+ 新增工序绑定</button></div>${processCards||'<div class="empty-selection compact">尚未绑定工序，请新增工序绑定。</div>'}<div class="drawer-note info"><b>绑定规则：</b>博众 APS 只维护“工装 → 工序”的适用关系；工装不绑定联产方案，也不在此维护产品产出关系。</div><div class="drawer-note"><b>排产使用：</b>工艺未指定工装时，排程从该工序已绑定的可用工装实例中选择。</div>`;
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
      const localPeriods=periods.map(period=>{
        const instance=t.instances.find(i=>i.c_tool_instance_id===period.instanceId);
        const scope=period.instanceId?(instance?.c_instance_code||period.instanceId):'全部实例';
        return `<div class="time-item warn local-unavailable"><div class="time-main">${localMinute(period.start).replace('T',' ')} — ${localMinute(period.end).replace('T',' ')} <button class="time-action" data-remove-unavailable="${escapeHtml(period.id)}" type="button">删除</button></div><div class="time-sub">${escapeHtml(scope)} · ${escapeHtml(period.reason||'临时不可用')}</div>${affectedTaskList(period.affectedTasks)}</div>`;
      }).join('');
      body.innerHTML = `<div class="section-title">不可用时段 <button class="section-action" type="button" data-drawer-action="add-unavailable">+ 设置不可用时段</button></div>
      <div class="time-list"><div class="time-item"><div class="time-main">当前可排工装 ${availableForAps(t)} 件</div></div>${localPeriods||'<div class="empty-selection compact">暂无 APS 本地不可用时段</div>'}</div>
      <div class="drawer-note info">准备和生产都必须避开停用时段。已有任务受到影响时，请滚动重排或人工调整。已下发的任务请与现场协调。</div>`;
      return;
    }
    if(state.currentTab==='occupancy'){
      showOccupancy(t,body);
      return;
    }
    if(state.currentTab==='logs')showChanges(t,body);
  }

  function detail(label,value,readonly,full){
    return `<div class="detail-item ${full?'full':''}"><div class="detail-label">${label}</div><div class="detail-value ${readonly?'readonly':''}">${value}</div></div>`;
  }

  function openModal(title,action,html){
    bindingEditor=null;
    const confirm=$('toolingModalConfirm'),cancel=$('toolingModalCancel');
    confirm.onclick=null;confirm.disabled=false;confirm.textContent='确认';
    cancel.onclick=null;cancel.hidden=false;cancel.textContent='取消';
    state.modalAction = action;
    $('toolingModalTitle').textContent = title;
    $('toolingModalBody').innerHTML = html;
    $('toolingModal').classList.add('open');
    $('toolingModalMask').classList.add('open');
    $('toolingModal').setAttribute('aria-hidden','false');
  }

  function closeModal(){
    bindingEditor=null;
    $('toolingModal').classList.remove('open');
    $('toolingModalMask').classList.remove('open');
    $('toolingModal').setAttribute('aria-hidden','true');
  }

  function selectedCount(){ return state.selected.size; }
  function requireSelection(){ if(!selectedCount()){ showToast('请先选择至少一条工装数据'); return false; } return true; }

  async function handleModalConfirm(){
    if(state.modalAction==='tool-binding'){await saveToolBinding();return;}
    if(state.modalAction==='add-unavailable'){
      const payload=outageInput(),toolId=state.currentTool.id,editor=$('unavailableImpact'),confirm=$('toolingModalConfirm');
      if(!payload){showToast('请填写有效的开始和结束时间，结束时间须晚于开始时间');return;}
      if(confirm.disabled)return;
      confirm.disabled=true;
      try{
        const result=await window.BZApi.request(`/aps/tooling/${encodeURIComponent(toolId)}/unavailability`,{method:'POST',body:JSON.stringify(payload)});
        if(state.currentTool?.id===toolId)++outageReadSeq;
        const tool=tools.find(t=>t.id===toolId);
        if(tool){
          const period=outagePeriod(result.item);
          tool.unavailablePeriods=tool.unavailablePeriods.filter(p=>p.id!==period.id).concat(period).sort((a,b)=>Date.parse(a.start)-Date.parse(b.start));
        }
        if(editor.isConnected)closeModal();
        if(state.currentTool?.id===toolId)renderDrawerBody();
        render();showToast('工装不可用时段已生效');
      }catch(error){showToast(error.message||'不可用时段保存失败');}
      finally{if(editor.isConnected)confirm.disabled=false;}
      return;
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
      try { await window.BZApi.request('/aps/tooling/joint-plans',{method:'POST',body:JSON.stringify(plan)}); }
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
      try { await window.BZApi.request('/aps/tooling',{method:'POST',body:JSON.stringify({code,name,type:$('modalToolType').value,spec:$('modalToolSpec').value||'',workshop:$('modalToolWorkshop').value,mode:$('modalToolMode').value,extra:{allowedWorkshops:Array.from(document.querySelectorAll('#modalToolShared input:checked')).map(x=>x.value)},location:'待分配',total:Number($('modalToolTotal').value||1),available:Number($('modalToolTotal').value||1),processes:$('modalToolProcess')?[$('modalToolProcess').value]:[],changeover:Number($('modalToolChange').value||0),status:'available'})}); await loadTooling(); state.page=1; render(); closeModal(); showToast('工装已保存到后端'); } catch(error){showToast(error.message||'工装保存失败');} return;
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
    const rows = [['工装编码','工装名称','类型','规格','管理方式','总数量','可用数量','计划占用','实际占用','维修','待校准','关联工序','默认换膜时间（分钟）','状态','数据来源']]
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
  $('toolingDrawerTabs').addEventListener('click',e=>{const btn=e.target.closest('.drawer-tab');if(!btn)return;state.currentTab=btn.dataset.tab;document.querySelectorAll('#toolingDrawerTabs .drawer-tab').forEach(x=>x.classList.toggle('active',x===btn));renderDrawerBody();if(state.currentTab==='availability'&&state.currentTool)refreshOutages(state.currentTool);});
  $('toolingDrawerBody').addEventListener('click',e=>{
    const edit=e.target.closest('[data-edit-process-binding]');
    if(edit){
      const binding=state.currentTool?.bindings.find(row=>row.c_binding_id===edit.dataset.editProcessBinding);
      if(binding)openToolBinding(state.currentTool,binding);
      return;
    }
    const action=e.target.closest('[data-drawer-action]')?.dataset.drawerAction;
    if(action==='retry-occupancy'){renderDrawerBody();return;}
    if(action==='add-binding'&&state.currentTool){openToolBinding(state.currentTool);return;}
    if(action==='add-unavailable'&&state.currentTool){openOutageEditor(state.currentTool);return;}
    const remove=e.target.closest('[data-remove-unavailable]');
    if(remove&&!remove.disabled){
      const id=remove.dataset.removeUnavailable,toolId=state.currentTool.id;
      remove.disabled=true;
      window.BZApi.request(`/aps/tooling/unavailability/${encodeURIComponent(id)}`,{method:'DELETE'}).then(()=>{
        if(state.currentTool?.id===toolId)++outageReadSeq;
        const tool=tools.find(t=>t.id===toolId);
        if(tool)tool.unavailablePeriods=tool.unavailablePeriods.filter(p=>p.id!==id);
        if(state.currentTool?.id===toolId)renderDrawerBody();
        render();showToast('工装不可用时段已删除');
      }).catch(error=>{remove.disabled=false;showToast(error.message||'不可用时段删除失败');});
    }
  });
  ['toolingDrawerClose','toolingDrawerCancel','toolingDrawerMask'].forEach(id=>$(id).addEventListener('click',closeDrawer));
  $('toolingDrawerSave').addEventListener('click',async()=>{
    const tool=state.currentTool;if(!tool)return;
    const changeoverInput=$('toolChangeoverEdit'),participation=$('toolApsParticipationEdit');
    if(!changeoverInput||!participation)return;
    const changeover=Number(changeoverInput.value||0);
    if(!changeoverInput.validity.valid||!Number.isFinite(changeover)||changeover<0){showToast('换膜时间必须为非负分钟数');return;}
    const workshop=$('toolWorkshopEdit')?.value||tool.workshop;
    const allowedWorkshops=[...document.querySelectorAll('#toolSharedEdit input:checked')].map(input=>input.value);
    const previousShared=tool.allowedWorkshops||[];
    const payload={changeover,extra:{participatesInAps:participation.value==='true'}};
    const status=$('toolStatusEdit')?.value;
    if(status && status!==tool.status)payload.status=({'正常':'available','维修':'maintenance','不可用':'unavailable','冻结':'frozen'}[status]||status);
    const priority=$('toolPriorityEdit')?.value;
    if(priority&&priority!==tool.priority)payload.extra.priority=priority;
    if(workshop!==tool.workshop)payload.workshop=workshop;
    if($('toolSharedEdit')&&(allowedWorkshops.length!==previousShared.length||allowedWorkshops.some(value=>!previousShared.includes(value)))){
      payload.extra.allowedWorkshops=allowedWorkshops;
    }
    try{
      await window.BZApi.request(`/aps/tooling/${encodeURIComponent(tool.id)}`,{method:'PUT',body:JSON.stringify(payload)});
      await loadTooling();
      if(state.currentTool?.id===tool.id&&state.currentTab==='basic')renderDrawerBody();
      showToast('APS工装设置已保存到后端');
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
      try { await window.BZApi.request('/aps/tooling/joint-plans',{method:'POST',body:JSON.stringify(plan)}); }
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

  function openToolBinding(tool,binding=null){
    const bound=new Set(tool.bindings.filter(row=>row!==binding).map(row=>row.c_process_code));
    const choices=new Map(processCatalog.map(row=>[row.c_process_code,row.c_process_name]));
    if(binding&&!choices.has(binding.c_process_code))choices.set(binding.c_process_code,binding.c_process_name);
    const options=[...choices].filter(([code])=>code&&!bound.has(code)).map(([code,name])=>
      `<label class="tool-binding-option"><input type="radio" name="toolBindingProcess" value="${escapeHtml(code)}" ${code===binding?.c_process_code?'checked':''}><span>${escapeHtml(processLabel(code,name))}</span></label>`);
    openModal(binding?'修改工序绑定':'新增工序绑定','tool-binding',`
      <div class="form-grid"><div class="form-row full"><span class="form-label">工装</span><b>${escapeHtml(tool.code)} · ${escapeHtml(tool.name)}</b></div>
      <fieldset class="form-row full tool-binding-picker" id="fixtureRelationOp"><legend class="form-label">适用工序</legend>
      <input type="search" class="form-control" id="toolBindingSearch" aria-label="搜索适用工序" placeholder="搜索工序编码或名称" autocomplete="off">
      <div class="tool-binding-options">${options.join('')}<p id="toolBindingEmpty" role="status" hidden></p></div>
      <div id="toolBindingMessage" role="status"></div></fieldset></div>`);
    bindingEditor={toolId:tool.id,binding};
    const picker=$('fixtureRelationOp'),search=$('toolBindingSearch'),confirm=$('toolingModalConfirm');
    const list=picker.querySelector('.tool-binding-options'),rows=[...list.querySelectorAll('label')];
    const empty=$('toolBindingEmpty');
    confirm.textContent='保存绑定';
    const sync=()=>{
      const selected=list.querySelector('input:checked');
      confirm.disabled=!selected||selected.closest('label').hidden||selected.value===binding?.c_process_code;
    };
    const filter=()=>{
      const query=search.value.trim().toLowerCase();
      for(const row of rows)row.hidden=!row.textContent.toLowerCase().includes(query);
      empty.hidden=rows.some(row=>!row.hidden);
      empty.textContent=rows.length?'没有匹配的工序':'暂无可选工序';
      const checked=list.querySelector('input:checked')?.closest('label');
      list.scrollTop=checked&&!checked.hidden?checked.offsetTop-(list.clientHeight-checked.offsetHeight)/2:0;
      sync();
    };
    search.disabled=!rows.length;
    search.oninput=filter;list.onchange=sync;filter();search.focus({preventScroll:true});
  }

  async function saveToolBinding(){
    const editor=bindingEditor,picker=$('fixtureRelationOp'),confirm=$('toolingModalConfirm');
    const selected=picker?.querySelector('input:checked');
    if(!editor||confirm.disabled||!selected||selected.closest('label').hidden)return;
    const {toolId,binding}=editor,processCode=selected.value;
    const base=`/aps/tooling/${encodeURIComponent(toolId)}/bindings`;
    const url=binding?`${base}/${encodeURIComponent(binding.c_binding_id)}`:base;
    const payload=binding?{processCode,previousProcessCode:binding.c_process_code}:{processCode};
    confirm.disabled=true;picker.disabled=true;
    try{
      const result=await window.BZApi.request(url,{method:binding?'PUT':'POST',body:JSON.stringify(payload)});
      cancelToolingLoad();
      const tool=tools.find(item=>item.id===toolId);
      if(tool){
        tool.bindings=result.items;
        tool.processes=result.items.map(row=>row.c_process_code);
        render();
        if(state.currentTool?.id===toolId && state.currentTab==='applicability'){state.currentTool=tool;renderDrawerBody();}
      }
      if(bindingEditor===editor)closeModal();
      showToast('工序绑定已保存');
      window.BZProcessModel?.refresh();
    }catch(error){
      if(bindingEditor===editor){
        $('toolBindingMessage').textContent=error.message||'工序绑定保存失败';
        picker.disabled=false;confirm.disabled=false;
      }
    }
  }

  $('syncToolingBtn').addEventListener('click',async()=>{
    if(await loadTooling()){tools.forEach(t=>t.sync='刚刚刷新');render();showToast('工装数据已从 APS 数据库刷新');}
  });
  $('addToolingBtn').addEventListener('click',()=>openModal('新增APS本地补充工装','add',`<div class="form-grid"><div class="form-row"><label class="form-label">工装编码</label><input class="form-control" id="modalToolCode" placeholder="例如 BZ-GZ-020"></div><div class="form-row"><label class="form-label">工装名称</label><input class="form-control" id="modalToolName" placeholder="请输入名称"></div><div class="form-row"><label class="form-label">工装类型</label><select class="form-control" id="modalToolType"><option>印版</option><option>烫金版</option><option>刀模</option><option>治具</option><option>定位工装</option><option>通用工装</option><option>模板</option></select></div><div class="form-row"><label class="form-label">规格型号</label><input class="form-control" id="modalToolSpec"></div><div class="form-row"><label class="form-label">所属车间</label>${workshopSelect("modalToolWorkshop")}</div><div class="form-row full">${sharedScope("modalToolShared")}</div><div class="form-row"><label class="form-label">管理方式</label><select class="form-control" id="modalToolMode"><option>数量型</option><option>单件型</option></select></div><div class="form-row"><label class="form-label">总数量</label><input class="form-control" id="modalToolTotal" type="number" min="1" value="1"></div><div class="form-row full"><label class="form-label">默认换膜时间（分钟）</label><input class="form-control" id="modalToolChange" type="number" min="0" value="15"></div></div><div class="form-tip">仅用于第三方系统未覆盖的APS本地补充工装；采购、入库和领用仍由外部系统负责。</div>`));
  $('compoundSchemeBtn')?.addEventListener('click',openJointPlanModal);
  $('batchToolStatusBtn').addEventListener('click',()=>{if(requireSelection())openModal('批量设置工装状态','batch-status',`<div class="form-row"><label class="form-label">已选择 ${selectedCount()} 条工装</label><select class="form-control" id="modalBatchStatus"><option>正常</option><option>紧张</option><option>不可用</option><option>冻结</option></select></div><div class="form-tip">已存在未来排产占用时，实际系统应先展示受影响任务并要求二次确认。</div>`);});
  $('batchChangeoverBtn').addEventListener('click',()=>{if(requireSelection())openModal('批量设置默认换膜时间','batch-change',`<div class="form-row"><label class="form-label">默认换膜时间（分钟）</label><input class="form-control" id="modalBatchChange" type="number" min="0" value="20"></div><div class="form-tip">工序—工装绑定或工装—设备组合已设置专用时间时，专用时间优先。</div>`);});
  $('manageToolCategoryBtn').addEventListener('click',()=>{
    const rows = categories.map((name,index)=>`<div class="category-maintain-row"><span class="category-order">${index+1}</span><input class="form-control category-name" value="${escapeHtml(name)}"><label class="category-toggle"><input class="category-enabled" type="checkbox" checked>启用</label><button class="category-remove" type="button">删除</button></div>`).join('');
    openModal('工装分类维护','categories',`<div class="category-maintain-head"><span>顺序</span><span>分类名称</span><span>状态</span><span>操作</span></div><div id="categoryMaintainList">${rows}</div><button class="drawer-btn category-add" id="addCategoryRow" type="button">+ 新增分类</button><div class="form-tip">分类保存后自动生成左侧二级目录。已有工装的分类应先迁移再停用；分类只维护一级，不继续建立下级分类。</div>`);
    $('addCategoryRow').addEventListener('click',()=>{const list=$('categoryMaintainList');const row=document.createElement('div');row.className='category-maintain-row';row.innerHTML=`<span class="category-order">${list.children.length+1}</span><input class="form-control category-name" placeholder="请输入分类名称"><label class="category-toggle"><input class="category-enabled" type="checkbox" checked>启用</label><button class="category-remove" type="button">删除</button>`;list.appendChild(row);});
    $('categoryMaintainList').addEventListener('click',e=>{if(!e.target.closest('.category-remove'))return;const row=e.target.closest('.category-maintain-row');const name=row.querySelector('.category-name').value.trim();if(tools.some(t=>t.type===name)){row.querySelector('.category-enabled').checked=false;showToast('该分类已有工装，已改为停用');return;}row.remove();Array.from($('categoryMaintainList').children).forEach((x,i)=>x.querySelector('.category-order').textContent=i+1);});
  });
  $('addToolingBtn').addEventListener('click',()=>{
    const select=$('modalToolType');
    if(!select)return;
    const types=[...new Set([...knownCategories,...categories])];
    select.innerHTML=types.map(x=>`<option>${escapeHtml(x)}</option>`).join('');
    select.value=types.includes(state.type)?state.type:types[0];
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
  $('refreshToolingBtn').addEventListener('click',async()=>{if(await loadTooling())showToast('工装列表已从后端刷新')});

  function openInstanceConfiguration(tool,instance){
    const states={available:'可用',repair:'维修',unavailable:'不可用',calibration:'待校准',occupied:'实际占用'};
    const status=instance?.c_tool_status||'available';
    const time=instance?.d_calibration_due_time ? localMinute(instance.d_calibration_due_time) : '';
    openModal(instance?'配置工装实例':'新增工装实例','instance',`<div class="form-grid">
      <div class="form-row full"><b>${escapeHtml(tool.name)} · ${escapeHtml(tool.code)}</b></div>
      <label class="form-row">实例编号<input class="form-control" id="repairInstanceCode" value="${escapeHtml(instance?.c_instance_code)}" ${instance?'readonly':''}></label>
      <label class="form-row">状态<select class="form-control" id="repairInstanceStatus">${[...new Set([status,...Object.keys(states)])].map(key=>`<option value="${escapeHtml(key)}" ${key===status?'selected':''}>${escapeHtml(states[key]||key)}</option>`).join('')}</select></label>
      <label class="form-row">专用设备编码<input class="form-control" id="repairInstanceDevice" placeholder="留空表示通用" value="${escapeHtml(instance?.c_resource_code)}"></label>
      <label class="form-row">校准到期时间<input class="form-control" id="repairInstanceExpiry" type="datetime-local" value="${time}"></label>
      <div class="form-row full" id="repairInstanceMessage" role="status"></div></div>`);
    const confirm=$('toolingModalConfirm'),message=$('repairInstanceMessage');
    confirm.textContent='保存实例';
    confirm.onclick=async()=>{
      if(confirm.disabled)return;
      const code=$('repairInstanceCode').value.trim();
      if(!code){message.textContent='请填写实例编号';return}
      const payload={};
      const device=$('repairInstanceDevice').value.trim(),expiry=$('repairInstanceExpiry').value;
      if(!instance)payload.instanceCode=code;
      if(!instance || status!==$('repairInstanceStatus').value)payload.status=$('repairInstanceStatus').value;
      if(device!==(instance?.c_resource_code||''))payload.resourceCode=device||null;
      if(expiry!==time)payload.calibrationDueTime=expiry?new Date(expiry).toISOString():null;
      if(!Object.keys(payload).length){closeModal();return}
      const path=instance?`/aps/tooling/instances/${encodeURIComponent(instance.c_tool_instance_id)}`:`/aps/tooling/${encodeURIComponent(tool.id)}/instances`;
      confirm.disabled=true;
      try{
        await window.BZApi.request(path,{method:instance?'PUT':'POST',body:JSON.stringify(payload)});
        if(message.isConnected)closeModal();
        await loadTooling();
        if(state.currentTool?.id===tool.id)renderDrawerBody();
        showToast('工装实例已保存');
      }catch(error){if(message.isConnected){message.textContent=error.message||'工装实例保存失败';confirm.disabled=false}}
    };
  }
  async function openToolConfiguration(target){
    if(toolingNeedsLoad || !toolingLoaded){
      if(!await (pendingToolingLoad || loadTooling()))throw new Error(toolingLoadError || '工装台账未加载，请重试');
    }
    if(!$('tooling').classList.contains('show'))return false;
    const tool=tools.find(item=>item.id===target.id || item.code===(target.code||target.id));
    if(!tool){
      if(!target.missing)throw new Error('该工装已移出台账，请重新校验');
      if($('addToolingBtn').disabled)throw new Error('当前账号没有新增工装权限');
      setCategory('');
      $('addToolingBtn').click();
      $('modalToolCode').value=target.code||target.id;
      if(target.processCode){
        $('toolingModalBody').querySelector('.form-grid').insertAdjacentHTML('beforeend',
          `<div class="form-row full"><label class="form-label" for="modalToolProcess">适用工序</label><select class="form-control" id="modalToolProcess"><option value="${escapeHtml(target.processCode)}">${escapeHtml(processLabel(target.processCode,target.processName))}</option></select></div>`);
      }
      $('modalToolName').focus();
      return true;
    }
    openDrawer(tool);
    const missingBinding=target.processCode && !tool.processes.includes(target.processCode);
    const tab=target.tab || (!tool.participatesInAps?'basic':missingBinding?'applicability':target.instanceCode||!tool.instances.length?'quantity':'basic');
    const button=[...$('toolingDrawerTabs').querySelectorAll('[data-tab]')].find(item=>item.dataset.tab===tab);
    button?.click();
    if(tab==='quantity' && (target.instanceId||target.instanceCode)){
      const instance=tool.instances.find(i=>i.c_tool_instance_id===target.instanceId || i.c_instance_code===target.instanceCode);
      if(instance)openInstanceConfiguration(tool,instance);
    }
    if(tab==='applicability' && target.processCode && !tool.processes.includes(target.processCode)){
      openToolBinding(tool);
      [...$('fixtureRelationOp').querySelectorAll('input[type=radio]')].find(input=>input.value===target.processCode)?.click();
    }
    return true;
  }
  window.JGTooling = Object.freeze({setCategory,syncCategories,openConfiguration:openToolConfiguration});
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
  function refreshVisibleTooling(){
    toolingNeedsLoad=true;
    if($('tooling')?.classList.contains('show'))loadTooling();
  }
  window.addEventListener('bz:login-success',refreshVisibleTooling);
  window.addEventListener('bz:backend-refresh',refreshVisibleTooling);
  window.addEventListener('bz:auth-expired',cancelToolingLoad);
  window.addEventListener('bz:page-shown',event=>{
    if(event.detail?.page!=='tooling')cancelToolingLoad();
    else if(toolingNeedsLoad&&!toolingController)loadTooling();
  });
  if($('tooling')?.classList.contains('show'))loadTooling();
})();
