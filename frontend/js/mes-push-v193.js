(()=>{
  const $=(s,r=document)=>r.querySelector(s),$$=(s,r=document)=>[...r.querySelectorAll(s)];
  let tasks=[],records=[],selected=new Set(),tab='pending',pendingPush=[],backendVersionId='';
  const stateText={pending:'待推送',blocked:'暂不可推送',pushed:'已推送',failed:'推送失败',changed:'计划已变更'};
  const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const notify=message=>window.promiseUI?.notify?.(message);
  function source(){return window.BZResultData?.getState?.()||{version:'—',days:[],tasks:[],devices:[]}}
  function fmtDate(value){return value?String(value).replace('T',' ').slice(0,16):'—'}
  function backendDispatchState(task){
    if(task.c_mes_dispatch_status==='success'||['dispatched','running','completed'].includes(task.c_task_status))return {status:'pushed',reason:''};
    if(task.c_mes_dispatch_status)return {status:'failed',reason:'已有下发记录，请到接口补偿队列核对'};
    if(task.mesBlockReason)return {status:'blocked',reason:task.mesBlockReason};
    if(['planned','ready'].includes(task.c_task_status)){
      if(!task.c_resource_id||!task.d_plan_start_time||!task.d_plan_end_time)return {status:'blocked',reason:'设备或计划时间不完整，请重新排产'};
      return {status:'pending',reason:''};
    }
    return {status:'blocked',reason:task.c_task_status==='paused'?'工序已暂停':'任务当前状态不可下发'};
  }
  const canPush=task=>task.status==='pending';
  const isFailed=task=>task.status==='failed'||task.status==='changed';
  let loadId=0;
  async function loadBackend(snapshot){
    const id=++loadId;
    try {
      const formal=snapshot ? snapshot.version : (await window.BZApi.versions()).items?.find(v=>v.c_schedule_status==='formal');
      if(id!==loadId)return;
      if(!formal){tasks=[];records=[];backendVersionId='';selected.clear();pendingPush=[];return render()}
      const backendTasks=(snapshot ? snapshot.tasks : (await window.BZApi.request(`/aps/schedule-versions/${encodeURIComponent(formal.c_schedule_version_id)}/tasks`)).items||[])
        .filter(t=>t.j_schedule_details?.processingMode!=='outsource');
      if(id!==loadId)return;
      if(backendVersionId!==formal.c_schedule_version_id)records=[];
      backendVersionId=formal.c_schedule_version_id;
      tasks=backendTasks.map((t,i)=>({id:t.c_task_id,version:formal.c_schedule_version_no,expectedVersion:Number(t.n_expected_version||1),order:t.c_order_no||t.c_order_id,product:t.c_product_id||'—',process:t.c_process_name||t.c_order_process_id||'—',device:t.c_resource_id||'—',qty:Number(t.n_plan_quantity)||0,start:fmtDate(t.d_plan_start_time),end:fmtDate(t.d_plan_end_time),priority:i+1,operation:'CREATE',...backendDispatchState(t),backend:t}));
      selected.clear();pendingPush=[];$('#mesConfirm').classList.remove('show');render();
      const logResult=await window.BZApi.integrationLogs();
      if(id!==loadId)return;
      records=(logResult.items||[]).filter(x=>x.c_interface_no==='IF-MES-003').map(x=>{const r=x.j_response_summary||{};return {no:x.c_business_batch_id||x.c_log_id,version:formal.c_schedule_version_no,time:fmtDate(x.d_request_time),user:x.c_operator_id||'—',count:Number(r.total)||Number(r.success)||0,success:Number(r.success)||0,failed:Number(r.failed)||0}});
      if(tab==='records')renderRecords();
      $('#mesRecordCount').textContent=records.length;
    } catch(error){if(id===loadId&&error.status!==401&&error.status!==403)notify(error.message||'MES数据加载失败')}
  }
  function ensure(){if($('#mesPushCenter'))return;document.body.insertAdjacentHTML('beforeend',`<div class="mes-mask" id="mesMask"></div><section class="mes-center" id="mesPushCenter"><header class="mes-head"><div><h2>MES 推送中心</h2><p>将当前正式采用版本按设备工序任务推送至 MES，作为现场派工与执行基线</p></div><div><span class="mes-version" id="mesVersion"></span><button class="mes-close" id="mesClose">×</button></div></header><nav class="mes-tabs" id="mesTabs"><button data-tab="all">全部 <em id="mesAllCount">0</em></button><button class="on" data-tab="pending">待推送 <em id="mesPendingCount">0</em></button><button data-tab="blocked">暂不可推送 <em id="mesBlockedCount">0</em></button><button data-tab="pushed">已推送 <em id="mesPushedCount">0</em></button><button data-tab="failed">失败/变更 <em id="mesFailedCount">0</em></button><button data-tab="records">推送记录 <em id="mesRecordCount">0</em></button></nav><div class="mes-body"><div class="mes-task-area" id="mesTaskArea"><div class="mes-filters"><label>生产订单 / 产品<input id="mesSearch" placeholder="输入关键字"></label><label>设备<select id="mesDevice"><option value="">全部设备</option></select></label><label>操作类型<select id="mesOperation"><option value="">全部类型</option><option>CREATE</option><option>UPDATE</option><option>CANCEL</option></select></label><button class="outline" id="mesReset">重置</button></div><div class="mes-kpis" id="mesKpis"></div><section class="mes-card"><div class="mes-card-head"><label><input type="checkbox" id="mesSelectAll"> 全选当前可推送任务</label><span>唯一键：APS任务ID＋排程版本</span></div><div class="mes-table-wrap"><table class="mes-table"><thead><tr><th></th><th>状态</th><th>APS任务 / 操作</th><th>生产订单 / 产品</th><th>工序 / 设备</th><th>计划数量</th><th>计划时间窗</th><th>优先顺序</th><th>校验结果</th></tr></thead><tbody id="mesRows"></tbody></table></div><footer class="mes-card-foot"><span id="mesSelected">已选择 0 条</span><div><button class="primary" id="mesValidate">校验并推送</button></div></footer></section></div><div class="mes-records" id="mesRecords"><table><thead><tr><th>推送批次</th><th>排程版本</th><th>时间</th><th>推送人</th><th>任务数</th><th>成功 / 失败</th><th>结果</th></tr></thead><tbody id="mesRecordRows"></tbody></table></div></div></section><section class="mes-confirm" id="mesConfirm"><header><h3>推送前校验</h3><p>只推送通过校验且未重复下发的设备工序任务</p></header><div class="mes-confirm-body" id="mesConfirmBody"></div><footer><button class="outline" id="mesConfirmCancel">取消</button><button class="primary" id="mesConfirmPush">推送通过校验任务</button></footer></section>`);bindSurface()}
  function counts(){
    return {all:tasks.length,pending:tasks.filter(canPush).length,blocked:tasks.filter(t=>t.status==='blocked').length,
      pushed:tasks.filter(t=>t.status==='pushed').length,failed:tasks.filter(isFailed).length,records:records.length};
  }
  function filtered(){
    const q=($('#mesSearch')?.value||'').trim().toLowerCase(),dev=$('#mesDevice')?.value||'',op=$('#mesOperation')?.value||'';
    return tasks.filter(t=>(tab==='all'||(tab==='failed'?isFailed(t):t.status===tab))
      &&(!q||[t.id,t.order,t.product,t.process,t.device].join(' ').toLowerCase().includes(q))
      &&(!dev||t.device===dev)&&(!op||t.operation===op));
  }
  function batchButtons(task){
    const batch=task.backend?.c_mes_first_batch_id;
    if(!batch)return '';
    const button=(kind,label)=>'<button class="op" data-mes-record="'+kind+'" data-batch="'+esc(batch)+'">'+label+'</button>';
    return (window.BZAccess?.can('INTERFACE_LOG_VIEW')?button('log','查看原批次'):'')+
      (task.status==='failed'&&window.BZAccess?.can('MES_COMPENSATION_VIEW')?button('comp','查看处理记录'):'')
  }
  function render(){
    const s=source(),c=counts();
    $('#mesVersion').textContent=`当前采用 ${s.version}`;
    $('#mesAllCount').textContent=c.all;$('#mesPendingCount').textContent=c.pending;$('#mesBlockedCount').textContent=c.blocked;
    $('#mesPushedCount').textContent=c.pushed;$('#mesFailedCount').textContent=c.failed;$('#mesRecordCount').textContent=c.records;
    $('#pushMesBadge').textContent=c.pending;
    $$('#mesTabs button').forEach(b=>b.classList.toggle('on',b.dataset.tab===tab));
    $('#mesTaskArea').classList.toggle('hide',tab==='records');$('#mesRecords').classList.toggle('show',tab==='records');
    if(tab==='records'){renderRecords();return}
    const list=filtered();
    $('#mesKpis').innerHTML=`<article><small>当前正式版本</small><b>${esc(s.version)}</b></article><article><small>设备工序任务</small><b>${c.all}</b></article><article><small>待推送</small><b>${c.pending}</b></article><article><small>已推送</small><b>${c.pushed}</b></article><article><small>暂不可推送 / 失败</small><b>${c.blocked} / ${c.failed}</b></article>`;
    $('#mesRows').innerHTML=list.map(t=>`<tr>
      <td><input class="mes-check" type="checkbox" data-id="${esc(t.id)}" aria-label="选择 ${esc(t.order)} ${esc(t.process)}" ${selected.has(t.id)?'checked':''} ${canPush(t)?'':'disabled'}></td>
      <td><span class="mes-state ${t.status}">${stateText[t.status]}</span></td>
      <td><b>${esc(t.id)}</b><small class="mes-op">${esc(t.operation)}</small></td>
      <td><b>${esc(t.order)}</b><small>${esc(t.product)}</small></td>
      <td><b>${esc(t.process)}</b><small>${esc(t.device)}</small></td>
      <td>${t.qty.toLocaleString()} 件</td><td><b>${esc(t.start)}</b><small>至 ${esc(t.end)}</small></td><td>${t.priority}</td>
      <td>${t.reason?`<b class="mes-invalid">${esc(t.reason)}</b>`:canPush(t)?'<b class="mes-state pushed">通过</b>':'—'}${batchButtons(t)}</td>
    </tr>`).join('')||'<tr><td colspan="9" style="padding:40px;text-align:center;color:#8793a5">暂无符合条件的任务</td></tr>';
    $$('.mes-check').forEach(input=>input.onchange=()=>{input.checked?selected.add(input.dataset.id):selected.delete(input.dataset.id);renderSelected()});
    renderSelected();
  }
  function renderSelected(){
    const list=filtered().filter(canPush),count=list.filter(t=>selected.has(t.id)).length;
    const all=$('#mesSelectAll');
    all.disabled=!list.length;
    all.checked=!!list.length&&count===list.length;
    all.indeterminate=count>0&&count<list.length;
    $('#mesSelected').textContent=`已选择 ${selected.size} 条`;
    $('#mesValidate').disabled=!selected.size;
  }
  function renderRecords(){$('#mesRecordRows').innerHTML=records.length?records.map(r=>`<tr><td><b>${r.no}</b></td><td>${r.version}</td><td>${r.time}</td><td>${r.user}</td><td>${r.count}</td><td>${r.success} / ${r.failed}</td><td><span class="mes-state ${r.failed?'failed':'pushed'}">${r.failed?'部分失败':'全部成功'}</span></td></tr>`).join(''):'<tr><td colspan="7" style="padding:50px;text-align:center;color:#8793a5">暂无推送记录</td></tr>'}
  function open(){
    ensure();
    if($('#resultVersionLabel')?.textContent!=='当前采纳版本'){notify('历史版本仅供查看，不能推送 MES');return}
    $('#mesMask').classList.add('show');$('#mesPushCenter').classList.add('show');render();
    if(!backendVersionId)loadBackend();
  }
  function close(){$('#mesMask')?.classList.remove('show');$('#mesPushCenter')?.classList.remove('show');$('#mesConfirm')?.classList.remove('show')}
  function validate(){
    pendingPush=tasks.filter(t=>selected.has(t.id)&&canPush(t));
    if(!pendingPush.length){notify('请先选择可推送任务');return}
    $('#mesConfirmBody').innerHTML=`<div class="mes-confirm-summary"><div><span>当前正式版本</span><b>${esc(source().version)}</b></div><div><span>待推送任务</span><b>${pendingPush.length}</b></div></div>`;
    $('#mesConfirm').classList.add('show');$('#mesConfirmPush').disabled=false;
  }
  let pushing=false;
  async function commit(){
    if(pushing)return;
    const chosen=pendingPush;if(!chosen.length||!backendVersionId)return;
    pushing=true;$('#mesConfirmPush').disabled=true;
    try{
      const result=await window.BZApi.mesPush({scheduleVersionId:backendVersionId,batchId:`PUSH-${Date.now()}`,taskIds:chosen.map(t=>t.id)});
      await window.BZBackendHydration?.refresh?.();selected.clear();pendingPush=[];
      $('#mesConfirm').classList.remove('show');tab=result.failed?'failed':'pushed';render();
      notify(`MES已确认 ${result.success||0} 条，未确认或拒绝 ${result.failed||0} 条${result.compensationRequired?'，请到接口补偿队列核对':''}`);
    }catch(error){notify(error.message||'MES推送失败')}
    finally{pushing=false;$('#mesConfirmPush').disabled=false}
  }
  function bindSurface(){$('#mesRows').addEventListener('click',event=>{
    const button=event.target.closest('[data-mes-record]');if(!button)return;
    close();window.BZOpenDispatchRecord(button.dataset.batch,button.dataset.mesRecord==='comp')
  });$('#mesClose').onclick=close;$('#mesMask').onclick=close;$$('#mesTabs button').forEach(b=>b.onclick=()=>{tab=b.dataset.tab;selected.clear();render()});$('#mesSearch').oninput=render;$('#mesDevice').onchange=render;$('#mesOperation').onchange=render;$('#mesReset').onclick=()=>{$('#mesSearch').value='';$('#mesDevice').value='';$('#mesOperation').value='';render()};$('#mesSelectAll').onchange=e=>{filtered().filter(canPush).forEach(t=>e.target.checked?selected.add(t.id):selected.delete(t.id));render()};$('#mesValidate').onclick=validate;$('#mesConfirmCancel').onclick=()=>$('#mesConfirm').classList.remove('show');$('#mesConfirmPush').onclick=commit;const devs=[...new Set(tasks.map(t=>t.device))];$('#mesDevice').innerHTML='<option value="">全部设备</option>'+devs.map(d=>`<option>${d}</option>`).join('')}
  function updateEntry(){const current=$('#resultVersionLabel')?.textContent||'',allowed=current==='当前采纳版本';$('#pushMesBtn').disabled=!allowed;$('#pushMesBtn').title=allowed?'将当前正式采用版本推送至MES':'历史版本不能推送MES'}
  function statusForTask(task){
    const id=task?.taskId||task?.backendId||task?.id;
    return tasks.find(t=>t.id===id)?.status||backendDispatchState({
      c_task_status:task?.status,c_mes_dispatch_status:task?.dispatchStatus,mesBlockReason:task?.dispatchBlockReason
    }).status;
  }
  window.BZMesPushState={reopen:open,statusForTask,isPushed:task=>statusForTask(task)==='pushed',getCounts:()=>counts()};
  $('#pushMesBtn')?.addEventListener('click',open);
  window.addEventListener('bz:result-context-changed',updateEntry);
  window.addEventListener('bz:accepted-version-changed',event=>{
    if(event.detail?.reason==='人工甘特调整')loadBackend();
    updateEntry();
  });
  window.addEventListener('bz:schedule-tasks-refreshed',event=>loadBackend(event.detail));
  ensure();updateEntry();
})();
