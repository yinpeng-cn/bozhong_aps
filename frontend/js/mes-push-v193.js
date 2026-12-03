(()=>{
  const $=(s,r=document)=>r.querySelector(s),$$=(s,r=document)=>[...r.querySelectorAll(s)];
  let tasks=[],records=[],selected=new Set(),tab='pending',pendingPush=[],backendVersionId='';
  const stateText={pending:'待推送',pushed:'已推送',failed:'推送失败',changed:'计划已变更'};
  const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const notify=message=>window.promiseUI?.notify?.(message);
  function source(){return window.BZResultData?.getState?.()||{version:'—',days:[],tasks:[],devices:[]}}
  function fmtDate(value){return value?String(value).replace('T',' ').slice(0,16):'—'}
  function backendDispatchState(task){
    if(task.c_mes_dispatch_status==='success'||['dispatched','running','completed'].includes(task.c_task_status))return {status:'pushed',valid:true,reason:''};
    if(task.c_mes_dispatch_status)return {status:'failed',valid:false,reason:'已有下发记录，请到接口补偿队列核对'};
    if(task.mesBlockReason)return {status:'pending',valid:false,reason:task.mesBlockReason};
    if(['planned','ready'].includes(task.c_task_status))return {status:'pending',valid:true,reason:''};
    return {status:'failed',valid:false,reason:'任务当前状态不可下发'};
  }
  function buildTasks(reset=false){const s=source();if(tasks.length&&!reset)return;tasks=s.tasks.filter(t=>t.mode!=='委外').map((t,i)=>({id:t.backendId||t.id,version:s.version,expectedVersion:Number(t.expectedVersion||t.n_expected_version||t.backend?.n_expected_version||1),order:t.order,product:t.product||'—',process:t.process||'—',device:t.device||'—',qty:Number(t.qty)||0,start:fmtDate(t.planStart),end:fmtDate(t.planEnd),priority:i+1,operation:'CREATE',status:['dispatched','running','completed'].includes(t.status)?'pushed':'pending',valid:true,reason:'',backend:t})).filter(t=>t.id);selected.clear()}
  let loadId=0;
  async function loadBackend(snapshot){
    const id=++loadId;
    try {
      const formal=snapshot ? snapshot.version : (await window.BZApi.versions()).items?.find(v=>v.c_schedule_status==='formal');
      if(id!==loadId)return;
      if(!formal){tasks=[];records=[];backendVersionId='';return render()}
      const backendTasks=(snapshot ? snapshot.tasks : (await window.BZApi.request(`/aps/schedule-versions/${encodeURIComponent(formal.c_schedule_version_id)}/tasks`)).items||[])
        .filter(t=>t.j_schedule_details?.processingMode!=='outsource');
      if(id!==loadId)return;
      if(backendVersionId!==formal.c_schedule_version_id)records=[];
      backendVersionId=formal.c_schedule_version_id;
      tasks=backendTasks.map((t,i)=>({id:t.c_task_id,version:formal.c_schedule_version_no,expectedVersion:Number(t.n_expected_version||1),order:t.c_order_no||t.c_order_id,product:t.c_product_id||'—',process:t.c_process_name||t.c_order_process_id||'—',device:t.c_resource_id||'—',qty:Number(t.n_plan_quantity)||0,start:fmtDate(t.d_plan_start_time),end:fmtDate(t.d_plan_end_time),priority:i+1,operation:'CREATE',...backendDispatchState(t),backend:t}));
      selected.clear();render();
      const logResult=await window.BZApi.integrationLogs();
      if(id!==loadId)return;
      records=(logResult.items||[]).filter(x=>x.c_interface_no==='IF-MES-003').map(x=>{const r=x.j_response_summary||{};return {no:x.c_business_batch_id||x.c_log_id,version:formal.c_schedule_version_no,time:fmtDate(x.d_request_time),user:x.c_operator_id||'—',count:Number(r.total)||Number(r.success)||0,success:Number(r.success)||0,failed:Number(r.failed)||0}});
      if(tab==='records')renderRecords();
      $('#mesRecordCount').textContent=records.length;
    } catch(error){if(id===loadId&&error.status!==401&&error.status!==403)notify(error.message||'MES数据加载失败')}
  }
  function ensure(){if($('#mesPushCenter'))return;document.body.insertAdjacentHTML('beforeend',`<div class="mes-mask" id="mesMask"></div><section class="mes-center" id="mesPushCenter"><header class="mes-head"><div><h2>MES 推送中心</h2><p>将当前正式采用版本按设备工序任务推送至 MES，作为现场派工与执行基线</p></div><div><span class="mes-version" id="mesVersion"></span><button class="mes-close" id="mesClose">×</button></div></header><nav class="mes-tabs" id="mesTabs"><button data-tab="all">全部 <em id="mesAllCount">0</em></button><button class="on" data-tab="pending">待推送 <em id="mesPendingCount">0</em></button><button data-tab="pushed">已推送 <em id="mesPushedCount">0</em></button><button data-tab="failed">失败/变更 <em id="mesFailedCount">0</em></button><button data-tab="records">推送记录 <em id="mesRecordCount">0</em></button></nav><div class="mes-body"><div class="mes-task-area" id="mesTaskArea"><div class="mes-filters"><label>生产订单 / 产品<input id="mesSearch" placeholder="输入关键字"></label><label>设备<select id="mesDevice"><option value="">全部设备</option></select></label><label>操作类型<select id="mesOperation"><option value="">全部类型</option><option>CREATE</option><option>UPDATE</option><option>CANCEL</option></select></label><button class="outline" id="mesReset">重置</button></div><div class="mes-kpis" id="mesKpis"></div><section class="mes-card"><div class="mes-card-head"><label><input type="checkbox" id="mesSelectAll"> 全选当前可推送任务</label><span>唯一键：APS任务ID＋排程版本</span></div><div class="mes-table-wrap"><table class="mes-table"><thead><tr><th></th><th>状态</th><th>APS任务 / 操作</th><th>生产订单 / 产品</th><th>工序 / 设备</th><th>计划数量</th><th>计划时间窗</th><th>优先顺序</th><th>校验结果</th></tr></thead><tbody id="mesRows"></tbody></table></div><footer class="mes-card-foot"><span id="mesSelected">已选择 0 条</span><div><button class="outline" id="mesRetry">仅选择失败任务</button><button class="primary" id="mesValidate">校验并推送</button></div></footer></section></div><div class="mes-records" id="mesRecords"><table><thead><tr><th>推送批次</th><th>排程版本</th><th>时间</th><th>推送人</th><th>任务数</th><th>成功 / 失败</th><th>结果</th></tr></thead><tbody id="mesRecordRows"></tbody></table></div></div></section><section class="mes-confirm" id="mesConfirm"><header><h3>推送前校验</h3><p>只推送通过校验且未重复下发的设备工序任务</p></header><div class="mes-confirm-body" id="mesConfirmBody"></div><footer><button class="outline" id="mesConfirmCancel">取消</button><button class="primary" id="mesConfirmPush">推送通过校验任务</button></footer></section>`);bindSurface()}
  function counts(){return{all:tasks.length,pending:tasks.filter(t=>t.status==='pending').length,pushed:tasks.filter(t=>t.status==='pushed').length,failed:tasks.filter(t=>t.status==='failed'||t.status==='changed').length,records:records.length}}
  function filtered(){const q=($('#mesSearch')?.value||'').trim().toLowerCase(),dev=$('#mesDevice')?.value||'',op=$('#mesOperation')?.value||'';return tasks.filter(t=>(tab==='all'||tab==='records'||tab==='failed'?(tab!=='failed'||['failed','changed'].includes(t.status)):t.status===tab)&&(!q||[t.id,t.order,t.product,t.process,t.device].join(' ').toLowerCase().includes(q))&&(!dev||t.device===dev)&&(!op||t.operation===op))}
  function batchButtons(task){
    const batch=task.backend?.c_mes_first_batch_id;
    if(!batch)return '';
    const button=(kind,label)=>'<button class="op" data-mes-record="'+kind+'" data-batch="'+esc(batch)+'">'+label+'</button>';
    return (window.BZAccess?.can('INTERFACE_LOG_VIEW')?button('log','查看原批次'):'')+
      (task.status==='failed'&&window.BZAccess?.can('MES_COMPENSATION_VIEW')?button('comp','查看处理记录'):'')
  }
  function render(){const s=source(),c=counts();$('#mesVersion').textContent=`当前采用 ${s.version}`;$('#mesAllCount').textContent=c.all;$('#mesPendingCount').textContent=c.pending;$('#mesPushedCount').textContent=c.pushed;$('#mesFailedCount').textContent=c.failed;$('#mesRecordCount').textContent=c.records;$('#pushMesBadge').textContent=c.pending+c.failed;$$('#mesTabs button').forEach(b=>b.classList.toggle('on',b.dataset.tab===tab));$('#mesTaskArea').classList.toggle('hide',tab==='records');$('#mesRecords').classList.toggle('show',tab==='records');if(tab==='records'){renderRecords();return}const list=filtered();$('#mesKpis').innerHTML=`<article><small>当前正式版本</small><b>${esc(s.version)}</b></article><article><small>设备工序任务</small><b>${tasks.length}</b></article><article><small>待推送</small><b>${c.pending}</b></article><article><small>已推送</small><b>${c.pushed}</b></article><article><small>失败 / 变更</small><b>${c.failed}</b></article>`;$('#mesRows').innerHTML=list.map(t=>`<tr><td><input class="mes-check" type="checkbox" data-id="${t.id}" ${selected.has(t.id)?'checked':''} ${t.status==='pushed'?'disabled':''}></td><td><span class="mes-state ${t.status}">${stateText[t.status]}</span></td><td><b>${t.id}</b><small class="mes-op">${t.operation}</small></td><td><b>${t.order}</b><small>${t.product}</small></td><td><b>${t.process}</b><small>${t.device}</small></td><td>${t.qty.toLocaleString()} 件</td><td><b>${t.start}</b><small>至 ${t.end}</small></td><td>${t.priority}</td><td>${t.valid?'<b class="mes-state pushed">通过</b>':`<b class="mes-invalid">${esc(t.reason)}</b>`}${batchButtons(t)}</td></tr>`).join('')||'<tr><td colspan="9" style="padding:40px;text-align:center;color:#8793a5">暂无符合条件的任务</td></tr>';$$('.mes-check').forEach(i=>i.onchange=()=>{i.checked?selected.add(i.dataset.id):selected.delete(i.dataset.id);renderSelected()});renderSelected()}
  function renderSelected(){$('#mesSelected').textContent=`已选择 ${selected.size} 条`;const list=filtered().filter(t=>t.status!=='pushed');$('#mesSelectAll').checked=!!list.length&&list.every(t=>selected.has(t.id))}
  function renderRecords(){$('#mesRecordRows').innerHTML=records.length?records.map(r=>`<tr><td><b>${r.no}</b></td><td>${r.version}</td><td>${r.time}</td><td>${r.user}</td><td>${r.count}</td><td>${r.success} / ${r.failed}</td><td><span class="mes-state ${r.failed?'failed':'pushed'}">${r.failed?'部分失败':'全部成功'}</span></td></tr>`).join(''):'<tr><td colspan="7" style="padding:50px;text-align:center;color:#8793a5">暂无推送记录</td></tr>'}
  function open(){ensure();buildTasks();const current=$('#resultVersionLabel')?.textContent||'';if(current!=='当前采纳版本'){notify('历史版本仅供查看，不能推送 MES');return}$('#mesMask').classList.add('show');$('#mesPushCenter').classList.add('show');render()}
  function close(){$('#mesMask')?.classList.remove('show');$('#mesPushCenter')?.classList.remove('show');$('#mesConfirm')?.classList.remove('show')}
  function validate(){const list=tasks.filter(t=>selected.has(t.id)&&t.status!=='pushed');if(!list.length){notify('请先选择待推送、失败或变更任务');return}pendingPush=list;const valid=list.filter(t=>t.valid),blocked=list.filter(t=>!t.valid);$('#mesConfirmBody').innerHTML=`<div class="mes-confirm-summary"><div><span>已选择</span><b>${list.length}</b></div><div><span>通过校验</span><b>${valid.length}</b></div><div><span>新增 CREATE</span><b>${valid.filter(t=>t.operation==='CREATE').length}</b></div><div><span>校验阻断</span><b>${blocked.length}</b></div></div><div class="mes-check-list"><div><span>当前正式采用版本</span><b class="ok">${esc(source().version)} · 通过</b></div><div><span>订单、工序、设备、数量和时间窗</span><b class="ok">必填字段完整</b></div><div><span>生产订单号与设备编码映射</span><b class="ok">通过</b></div>${blocked.map(t=>`<div><span>${t.order} / ${t.process}</span><b class="bad">${esc(t.reason)}</b></div>`).join('')}</div><div class="mes-idempotent">网络重试和重复点击不会在 MES 重复建单。系统使用“APS任务ID＋排程版本”作为幂等唯一键；已推送且计划未变化的任务不允许再次 CREATE。</div>`;$('#mesConfirm').classList.add('show');$('#mesConfirmPush').disabled=!valid.length}
  let pushing=false;
  async function commit(){
    if(pushing)return;
    const valid=pendingPush.filter(t=>t.valid);if(!valid.length)return;
    pushing=true;$('#mesConfirmPush').disabled=true;
    try{
      const result=await window.BZApi.mesPush({scheduleVersionId:backendVersionId,batchId:`PUSH-${Date.now()}`,taskIds:valid.map(t=>t.id)});
      await window.BZBackendHydration?.refresh?.();selected.clear();pendingPush=[];
      $('#mesConfirm').classList.remove('show');tab=result.failed?'failed':'pushed';render();
      notify(`MES已确认 ${result.success||0} 条，未确认或拒绝 ${result.failed||0} 条${result.compensationRequired?'，请到接口补偿队列核对':''}`);
    }catch(error){notify(error.message||'MES推送失败')}
    finally{pushing=false;$('#mesConfirmPush').disabled=false}
  }
  function bindSurface(){$('#mesRows').addEventListener('click',event=>{
    const button=event.target.closest('[data-mes-record]');if(!button)return;
    close();window.BZOpenDispatchRecord(button.dataset.batch,button.dataset.mesRecord==='comp')
  });$('#mesClose').onclick=close;$('#mesMask').onclick=close;$$('#mesTabs button').forEach(b=>b.onclick=()=>{tab=b.dataset.tab;selected.clear();render()});$('#mesSearch').oninput=render;$('#mesDevice').onchange=render;$('#mesOperation').onchange=render;$('#mesReset').onclick=()=>{$('#mesSearch').value='';$('#mesDevice').value='';$('#mesOperation').value='';render()};$('#mesSelectAll').onchange=e=>{filtered().filter(t=>t.status!=='pushed').forEach(t=>e.target.checked?selected.add(t.id):selected.delete(t.id));render()};$('#mesRetry').onclick=()=>{selected=new Set(tasks.filter(t=>t.status==='failed').map(t=>t.id));tab='failed';render()};$('#mesValidate').onclick=validate;$('#mesConfirmCancel').onclick=()=>$('#mesConfirm').classList.remove('show');$('#mesConfirmPush').onclick=commit;const devs=[...new Set(tasks.map(t=>t.device))];$('#mesDevice').innerHTML='<option value="">全部设备</option>'+devs.map(d=>`<option>${d}</option>`).join('')}
  function updateEntry(){const current=$('#resultVersionLabel')?.textContent||'',allowed=current==='当前采纳版本';$('#pushMesBtn').disabled=!allowed;$('#pushMesBtn').title=allowed?'将当前正式采用版本推送至MES':'历史版本不能推送MES'}
  function statusForTask(task){buildTasks();const hit=tasks.find(t=>t.order===task?.order&&t.process===task?.process&&t.device===task?.device)||tasks.find(t=>t.order===task?.order&&t.process===task?.process);return hit?.status||'pending'}
  window.BZMesPushState={reopen:()=>{open();loadBackend()},statusForTask,isPushed:task=>statusForTask(task)==='pushed',getCounts:()=>counts()};
  $('#pushMesBtn')?.addEventListener('click',open);
  window.addEventListener('bz:result-context-changed',updateEntry);
  window.addEventListener('bz:accepted-version-changed',event=>{
    if(event.detail?.reason==='人工甘特调整')loadBackend();
    updateEntry();
  });
  window.addEventListener('bz:schedule-tasks-refreshed',event=>loadBackend(event.detail));
  ensure();updateEntry();
})();
