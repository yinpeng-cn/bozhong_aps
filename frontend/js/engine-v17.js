(()=>{
  const $=(s,r=document)=>r.querySelector(s),$$=(s,r=document)=>[...r.querySelectorAll(s)];
  const esc=v=>String(v??'').replace(/[&<>"']/g,m=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
  const engine=$('#engine');
  if(!engine)return;
  const brand=$('.brand small');if(brand)brand.textContent='智能生产调度系统';

  const scheduleBusinessDate=new Date().toISOString().slice(0,10);
  const baseVersionName=()=>`V${scheduleBusinessDate.replace(/-/g,'').slice(2)}`;
  let records=[];
  let backendRecordsRequest=null,backendRecordsError='',backendRecordsSession=null;
  let backendRecordsLoadedAt=0;
  const recordFreshMs=15000,recordTimeoutMs=5000;
  let selectedRecordBase='',recordBaseKeyword='',recordBaseExpanded=false;
  let engineOpPage=1,engineOpPageSize=20,engineOpKeyword='';
  let engineRunning=false;
  let loadedBaseline=null;
  let activeBatch=null;
  const batchSessionKey='bz.engine.activeBatch';
  let backendCurrentLockedOrders=null;
  let readinessByOrder=new Map();
  let lockedOrdersLoading=false,lockedOrdersError=false;
  let lockedOrdersHydrationSeq=0;
  let engineEditMode=false,engineEditSnapshot=null,engineDraftOrder=[],engineDraftUrgent={},engineDragId='';
  const excludedOrdersKey='bz.engine.excludedOrders';
  const excludedOrders=new Set();
  let excludedOrdersOwner='';
  // Several order lines can share a production order number.
  const engineOrderKey=order=>String(order?.orderId||order?.order||'');
  function engineExcludedOrders(){
    const owner=window.BZApi?.accessToken()?window.BZCurrentUser?.id:'';
    const account=owner&&owner!=='—'?owner:'';
    if(account===excludedOrdersOwner)return excludedOrders;
    excludedOrdersOwner=account;
    excludedOrders.clear();
    if(account){
      try{
        const saved=JSON.parse(sessionStorage.getItem(excludedOrdersKey)||'null');
        if(saved?.owner===account&&Array.isArray(saved.ids)){
          for(const id of saved.ids)if(typeof id==='string'&&id)excludedOrders.add(id);
        }
      }catch{sessionStorage.removeItem(excludedOrdersKey)}
    }
    return excludedOrders;
  }
  function saveEngineExcludedOrders(){
    if(excludedOrdersOwner&&excludedOrders.size){
      sessionStorage.setItem(excludedOrdersKey,JSON.stringify({owner:excludedOrdersOwner,ids:[...excludedOrders]}));
    }else sessionStorage.removeItem(excludedOrdersKey);
  }
  const selectionKey='bz.engine.selection';
  function selectedIds(){
    try{
      const saved=JSON.parse(sessionStorage.getItem(selectionKey)||'null');
      // Earlier pool actions wrote this key when they opened the engine automatically.
      if(saved&&(saved.kind!=='explicit'||!Array.isArray(saved.ids)))sessionStorage.removeItem(selectionKey);
      return saved?.kind==='explicit'&&Array.isArray(saved.ids)&&saved.owner===window.BZCurrentUser?.id?saved.ids:null;
    }catch{
      sessionStorage.removeItem(selectionKey);
      return null;
    }
  }
  function saveSelectedIds(ids){
    sessionStorage.setItem(selectionKey,JSON.stringify({kind:'explicit',ids,owner:window.BZCurrentUser?.id}));
  }
  window.BZEngineSelectOrders=ids=>{
    saveSelectedIds(ids);
    rememberBatch(null);loadedBaseline=null;
    hydrateCurrentLockedOrders();
  };
  const engineOperationLogs=[];
  let backendRecordsLoaded=false;
  let latestRunVersionId='';

  function rememberBatch(batch){
    activeBatch=batch;
    if(batch)sessionStorage.setItem(batchSessionKey,JSON.stringify(batch));
    else sessionStorage.removeItem(batchSessionKey);
  }
  function recoverBatch(){
    if(!localStorage.getItem('bz.accessToken')&&!sessionStorage.getItem('bz.accessToken'))return;
    try{
      const user=JSON.parse(localStorage.getItem('bz.currentUser')||'null');
      const owner=window.BZCurrentUser?.id||user?.c_user_id||user?.userId||user?.sub;
      if(!owner||owner==='—')return;
      const saved=JSON.parse(sessionStorage.getItem(batchSessionKey)||'null');
      activeBatch=saved?.owner===owner?saved:null;
    }catch{rememberBatch(null)}
  }

  function engineAuditNow(){const d=new Date(),z=n=>String(n).padStart(2,'0');return`${d.getFullYear()}-${z(d.getMonth()+1)}-${z(d.getDate())} ${z(d.getHours())}:${z(d.getMinutes())}`}
  function engineAuditBatch(prefix='SYS'){const stamp=engineAuditNow().replace(/[- :]/g,'').slice(2,12);return`${prefix}-${stamp}-${String(engineOperationLogs.length+1).padStart(3,'0')}`}
  function logEngineSystem(item,action,batch){engineOperationLogs.unshift({kind:'system',time:engineAuditNow(),order:'',item,action,operator:window.BZCurrentUser?.displayName||'—',batch:batch||engineAuditBatch('SYS')})}
  function logEngineOrder(order,item,before,after,batch){engineOperationLogs.unshift({kind:'order',time:engineAuditNow(),order,item,before,after,operator:window.BZCurrentUser?.displayName||'—',batch:batch||engineAuditBatch('ORD')})}
  // 排产记录必须能在刷新后恢复订单集合。后端任务接口可能因为数据范围
  // 或历史版本缺少订单主档而无法补齐订单信息，因此统一从任务和运行快照
  // 生成一个可用于 APS 复核的订单列表，避免“计划数量有值但加载后 0 单”。
  function orderSnapshotFromTasks(tasks=[],snapshot=[]){
    const rows=[],byId=new Map();
    const add=(source={})=>{
      const id=String(source.orderId||source.c_order_id||source.order_id||source.c_order_no||source.order||'').trim();
      if(!id)return;
      const due=source.dueFull||source.due||source.d_customer_due_time||'';
      const order=source.c_order_no||source.order_no||source.order||id;
      const displayOrder=source.c_order_no||source.order_no||source.order||source.c_order_display_no||source.displayOrder||source.order_display_no||id;
      const quantity=Number(source.qty??source.quantity??source.n_order_quantity??source.n_plan_quantity??0);
      const material=String(source.c_material_ready_status||source.material||'').trim();
      const current=byId.get(id);
      if(current){
        // 输入快照只保存生产行 ID，任务/订单主档才带可读的生产订单号。
        // 后来的丰富数据优先覆盖占位 ID，避免记录只能看到 UUID。
        if(source.c_order_no||source.order_no)current.order=order;
        if(source.c_order_no||source.order_no||source.c_order_display_no||source.order_display_no)current.displayOrder=displayOrder;
        if(source.c_sales_order_no)current.sales=source.c_sales_order_no,current.displaySales=source.c_sales_order_no;
        if(source.c_customer_name||source.c_customer_id)current.customer=source.c_customer_name||source.c_customer_id;
        if(source.c_product_id)current.product=source.c_product_id;
        if(source.c_specification)current.spec=source.c_specification;
        if(quantity>0)current.qty=quantity;
        if(due){current.due=String(due).slice(5,10);current.dueFull=String(due).slice(0,10)}
        if(source.c_customer_grade_snapshot)current.grade=source.c_customer_grade_snapshot;
        if(material){
          current.material=material;
          current.materialComplete=scheduleMaterialReady(material);
        }
        return;
      }
      const row={
        orderId:id,
        order,
        displayOrder,
        sales:source.sales||source.c_sales_order_no||'—',displaySales:source.displaySales||source.c_sales_order_no||'—',
        customer:source.customer||source.c_customer_name||source.c_customer_id||'—',
        grade:source.grade||source.c_customer_grade_snapshot||'—',product:source.product||source.c_product_id||'—',
        spec:source.spec||source.c_specification||'—',qty:quantity,
        due:due?String(due).slice(5,10):'—',dueFull:due?String(due).slice(0,10):'',
        urgent:(source.urgent==='是'||source.urgent===true||source.b_urgent===true)?'是':'否',
        material:material||'—',materialComplete:material?scheduleMaterialReady(material):null
      };
      rows.push(row);byId.set(id,row);
    };
    (Array.isArray(snapshot)?snapshot:[]).forEach(add);
    (Array.isArray(tasks)?tasks:[]).forEach(add);
    return rows;
  }
  function orderSnapshotId(row={}){return String(row.orderId||row.c_order_id||row.order_id||row.order||'').trim()}
  function recordInputOrders(record){
    if(!record)return[];
    const input=Array.isArray(record.inputOrders)?record.inputOrders:[];
    const rows=recordOrders(record);
    if(!input.length)return rows;
    const ids=new Set(input.map(orderSnapshotId).filter(Boolean));
    const matched=rows.filter(row=>ids.has(orderSnapshotId(row)));
    return matched.length?matched:rows;
  }
  function recordOrderLabels(record){
    const labels=[...new Set(recordInputOrders(record).map(row=>String(row.order||row.c_order_no||row.displayOrder||row.orderId||'').trim()).filter(Boolean))];
    if(!labels.length)return '订单号未关联';
    const shown=labels.slice(0,2).join('、');
    return labels.length>2?`${shown} 等${labels.length}单`:shown;
  }
  function shortRecordId(value){
    const text=String(value||'—');
    return text.length>24?`${text.slice(0,16)}…${text.slice(-6)}`:text;
  }
  function recordIdLabel(value, tag = 'b', className = ''){
    const fullId = String(value || '—');
    const displayId = shortRecordId(fullId);
    const tooltipAttribute = displayId === fullId ? 'title' : 'data-full-text';
    return `<${tag}${className ? ` class="${className}"` : ''} ${tooltipAttribute}="${esc(fullId)}">${esc(displayId)}</${tag}>`;
  }
  function recordOrders(record){
    if(!record)return[];
    const current=Array.isArray(record.orders)?record.orders:[];
    return current.length?current:orderSnapshotFromTasks(record.tasks||[],record.inputOrders||[]);
  }
  function recordHasExecutableTasks(record){
    const version=record?.backendVersion||{};
    return !version.b_legacy_snapshot_missing
      && Number(version.n_invalid_duration_count||0)<=0
      && Number(record?.taskCount??version.n_task_count??record?.tasks?.length??0)>0;
  }
  function scheduleMaterialReady(status){return ['READY','EXPECTED','预计齐套','齐套','已齐套'].includes(String(status||'').trim())}
  function materialEligible(order){
    if(order?.materialComplete===true||order?.materialExceptionAuthorized===true)return true;
    if(order?.materialComplete===false)return false;
    const live=window.BZPoolState?.getMaterialDecision?.(engineOrderKey(order));
    if(live)return !!(live.complete||live.authorized);
    return String(order?.material||'').includes('已齐套');
  }
  function materialLabel(order, eligible, reviewingVersion){
    if(['EXPECTED','预计齐套'].includes(order.material))return '预计齐套';
    if(eligible)return '已齐套';
    const status=String(order.material||'').trim().toUpperCase();
    const shortage=status==='SHORTAGE'||status==='未齐套'||status.startsWith('缺料');
    const label=shortage?'缺料':'物料待核实';
    return reviewingVersion?label:`${label} · 暂不可排`;
  }
  function candidateLockedOrders(){
    if(loadedBaseline?.orders?.length)return loadedBaseline.orders.map(order=>({...order}));
    const selected=selectedIds();
    const rows=(backendCurrentLockedOrders||[]).filter(row=>!selected||selected.includes(engineOrderKey(row)));
    return (activeBatch?.pendingIds?rows.filter(order=>activeBatch.pendingIds.includes(engineOrderKey(order))):rows).map(order=>({...order}));
  }
  function visibleLockedOrders(){
    const rows=candidateLockedOrders();
    if(loadedBaseline||activeBatch)return rows;
    const excluded=engineExcludedOrders();
    return rows.filter(order=>!excluded.has(engineOrderKey(order)));
  }
  function lockedOrders(){return visibleLockedOrders().filter(materialEligible);}
  function engineReadinessCell(order, reviewingVersion){
    const item=loadedBaseline||activeBatch?null:readinessByOrder.get(engineOrderKey(order));
    const materialReady=materialEligible(order);
    const reason=item?.ready===false&&item.reasonCode!=='MATERIAL_NOT_READY'?item.reason:'';
    if(reason){
      const canConfigure=item.configIssues?.some(issue=>issue.targets?.length);
      const status=canConfigure?'<button type="button" class="engine-material-status shortage engine-config-open">待配置</button>':
        '<span class="engine-material-status shortage">待处理</span>';
      return status+`<small class="engine-readiness-reason" title="${esc(reason)}">${esc(reason)}</small>`;
    }
    const label=item?.ready?'可排产':materialLabel(order,materialReady,reviewingVersion);
    const progress=item?.mesInProgress;
    const finish=progress?.estimatedFinishAt?new Date(progress.estimatedFinishAt).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false}):'';
    return `<span class="engine-material-status ${materialReady?'ready':'shortage'}">${esc(label)}</span>${progress?`
      <small class="engine-readiness-reason">MES ${esc(progress.processName)}余量 ${esc(progress.remainingQuantity)} · 预计 ${esc(finish)} 交接</small>`:''}`;
  }
  function queueOrderRefs(){
    const rows=visibleLockedOrders().map(order=>({c_order_id:engineOrderKey(order),c_order_no:order.order,c_product_id:order.product}));
    const explicit=selectedIds();
    if(!explicit)return rows;
    const byId=new Map(rows.map(row=>[row.c_order_id,row]));
    return explicit.map(id=>byId.get(id)).filter(Boolean);
  }
  function readyQueueCount(rows){
    return rows.filter(row=>readinessByOrder.get(engineOrderKey(row))?.ready===true).length;
  }
  function showQueueIssues(){
    const rows=queueOrderRefs();
    const items=rows.map(row=>readinessByOrder.get(row.c_order_id)).filter(Boolean);
    window.BZEngineIssues.track(rows,items,[],{allowReadySubset:true});
  }
  function showScheduleInputIssues(detail,sourceVersionId){
    const conflicts=detail.conflicts||[];
    const byOrder=new Map(conflicts.map(conflict=>[conflict.orderId,conflict]));
    const rows=(detail.orderIds||[]).map(id=>({c_order_id:id,c_order_no:byOrder.get(id)?.orderNo}));
    const items=rows.map(row=>{
      const conflict=byOrder.get(row.c_order_id);
      return {orderId:row.c_order_id,ready:!conflict,reasonCode:conflict?.code,
        reason:conflict?.reason||conflict?.message,configIssues:conflict?.configIssues};
    });
    return window.BZEngineIssues.track(rows,items,[],{allowReadySubset:true,sourceVersionId});
  }
  const engineDisplayOrder=order=>String(order?.displayOrder||order?.order||'—');
  const engineDisplaySales=order=>String(order?.displaySales||order?.sales||'—');
  function orderedLockedOrders(){
    const rows=visibleLockedOrders();
    if(!engineEditMode)return rows;
    const rank=new Map(engineDraftOrder.map((id,i)=>[id,i]));
    return [...rows].sort((a,b)=>(rank.get(a.order)??9999)-(rank.get(b.order)??9999));
  }
  function moveEngineOrderBefore(sourceId,targetId){if(!sourceId||!targetId||sourceId===targetId)return;const next=[...engineDraftOrder],from=next.indexOf(sourceId);if(from<0)return;next.splice(from,1);const to=next.indexOf(targetId);next.splice(to<0?next.length:to,0,sourceId);engineDraftOrder=next}
  function buildEngineEditLogs(){
    if(!engineEditSnapshot)return[];
    const time=engineAuditNow(),batch=`ENGADJ${time.replace(/[- :]/g,'').slice(2,12)}-${String(engineOperationLogs.length+1).padStart(3,'0')}`;
    const beforeRank=new Map(engineEditSnapshot.order.map((id,i)=>[id,i+1])),afterRank=new Map(engineDraftOrder.map((id,i)=>[id,i+1])),rows=[];
    engineDraftOrder.forEach(id=>{const items=[],before=[],after=[],oldSeq=beforeRank.get(id),newSeq=afterRank.get(id),oldUrgent=engineEditSnapshot.urgent[id]||'否',newUrgent=engineDraftUrgent[id]||'否';if(oldSeq!==newSeq){items.push('生产顺序');before.push(`第 ${oldSeq} 位`);after.push(`第 ${newSeq} 位`)}if(oldUrgent!==newUrgent){items.push('急单标识');before.push(oldUrgent);after.push(newUrgent)}if(items.length)rows.push({time,order:id,item:items.join('＋'),before:before.join('；'),after:after.join('；'),operator:window.BZCurrentUser?.displayName||'—',batch})});
    return rows;
  }
  function setEngineEditUi(){
    const edit=$('#engineEdit'),save=$('#engineSaveEdit'),cancel=$('#engineCancelEdit'),runBtn=$('#run');
    edit?.classList.toggle('hide',engineEditMode);save?.classList.toggle('hide',!engineEditMode);cancel?.classList.toggle('hide',!engineEditMode);
    if(edit)edit.disabled=engineRunning||!!activeBatch||!!loadedBaseline;
    if(runBtn){
      const batch=loadedBaseline?.type==='initial'?loadedBaseline.batchSourceId:!loadedBaseline&&activeBatch?.versionId;
      const reviewOnly=loadedBaseline&&loadedBaseline.type!=='initial';
      runBtn.disabled=engineRunning||engineEditMode||!!reviewOnly||(!batch&&(lockedOrdersLoading||lockedOrdersError||!visibleLockedOrders().length));
      runBtn.textContent='智能排程';
      runBtn.title=reviewOnly?'该版本用于复核。重新排产请加载对应的初始版本':'';
    }
    engine?.classList.toggle('engine-editing',engineEditMode);
  }
  function beginEngineEdit(){
    const rows=lockedOrders();if(!rows.length){window.promiseUI?.notify('暂无待排产订单可编辑');return}
    engineEditSnapshot={order:rows.map(o=>o.order),urgent:Object.fromEntries(rows.map(o=>[o.order,o.urgent||'否']))};
    engineDraftOrder=[...engineEditSnapshot.order];engineDraftUrgent={...engineEditSnapshot.urgent};engineEditMode=true;setEngineEditUi();refresh();window.promiseUI?.notify('已进入编辑模式：拖动整行调整生产先后，可直接维护急单标识');
  }
  function cancelEngineEdit(){engineEditMode=false;engineEditSnapshot=null;engineDraftOrder=[];engineDraftUrgent={};setEngineEditUi();refresh();window.promiseUI?.notify('已取消本次智能排程顺序与急单标识调整')}
  async function saveEngineEdit(){
    const logs=buildEngineEditLogs();
    // 当前智能排程页编辑的是已锁定但尚未进入执行链路的订单。
    // 先写回后端，保存成功后才退出编辑模式，避免刷新恢复旧值。
    if(!loadedBaseline && window.BZApi?.request){
      if(!Array.isArray(backendCurrentLockedOrders)){
        window.promiseUI?.notify('后端订单尚未加载完成，请刷新后重试');
        return;
      }
      const editableKeys=new Set(engineEditSnapshot?.order||[]);
      const rank=new Map(engineDraftOrder.map((id,index)=>[id,index+1]));
      const items=backendCurrentLockedOrders
        .filter(row=>editableKeys.has(row.order))
        .map((row,index)=>({
          orderId:row.orderId||row.order,
          sequence:rank.get(row.order)||index+1,
          urgent:(engineDraftUrgent[row.order]||row.urgent||'否')==='是',
          expectedVersion:Number(row.expectedVersion||1)
        }));
      if(items.length){
        try{
          const result=await window.BZApi.request('/aps/orders/pool-edit',{method:'POST',body:JSON.stringify({items})});
          if(Number(result.updated||0)!==items.length)throw new Error(`仅保存 ${result.updated||0}/${items.length} 条订单`);
          items.forEach(item=>{
            const row=backendCurrentLockedOrders.find(candidate=>String(candidate.orderId||candidate.order)===String(item.orderId));
            if(row){row.urgent=item.urgent?'是':'否';row.expectedVersion=item.expectedVersion+1;}
          });
        }catch(error){
          window.promiseUI?.notify(error.message||'急单标识保存失败，请刷新后重试');
          return;
        }
      }
    }
    if(loadedBaseline?.orders?.length){
      const byId=new Map(loadedBaseline.orders.map(o=>[o.order,o]));
      loadedBaseline.orders=engineDraftOrder.map(id=>byId.get(id)).filter(Boolean).map(o=>({...o,urgent:engineDraftUrgent[o.order]||o.urgent||'否'}));
    }else{
      window.BZPoolState?.applyEngineEdits?.(engineDraftOrder,engineDraftUrgent,{operator:window.BZCurrentUser?.displayName||'—'});
    }
    engineOperationLogs.splice(0,engineOperationLogs.length);engineEditMode=false;engineEditSnapshot=null;engineDraftOrder=[];engineDraftUrgent={};setEngineEditUi();refresh();window.promiseUI?.notify(logs.length?`调整已保存，共形成 ${logs.length} 条操作日志`:'未检测到实际调整，本次未生成操作日志');
  }
  function engineOpPageButtons(page,total){
    if(total<=1)return[1];
    const set=new Set([1,total,page-1,page,page+1].filter(n=>n>=1&&n<=total)),nums=[...set].sort((a,b)=>a-b),out=[];
    nums.forEach((n,i)=>{if(i&&n-nums[i-1]>1)out.push('…');out.push(n)});return out;
  }
  function renderEngineOperationLog(q=engineOpKeyword){
    engineOpKeyword=String(q||'');
    const key=engineOpKeyword.trim().toLowerCase(),rows=[...engineOperationLogs].sort((a,b)=>b.time.localeCompare(a.time)),list=rows.filter(r=>!key||Object.values(r).join(' ').toLowerCase().includes(key)),tbody=$('#engineOpBody');
    const totalPages=Math.max(1,Math.ceil(list.length/engineOpPageSize));
    engineOpPage=Math.min(Math.max(1,engineOpPage),totalPages);
    const start=(engineOpPage-1)*engineOpPageSize,pageRows=list.slice(start,start+engineOpPageSize);
    if(tbody)tbody.innerHTML=pageRows.length?pageRows.map(r=>r.kind==='system'?`<tr class="engine-op-system"><td>${esc(r.time)}</td><td><span class="engine-op-system-tag">系统级操作</span></td><td><span class="engine-op-inline"><b>${esc(r.item)}</b><em>：${esc(r.action||'')}</em></span></td><td>${esc(r.operator)}</td><td><small>${esc(r.batch||'—')}</small></td></tr>`:`<tr><td>${esc(r.time)}</td><td><b>${esc(r.order)}</b></td><td><span class="engine-op-inline"><b>${esc(r.item)}</b><em>：${esc(r.before)} → ${esc(r.after)}</em></span></td><td>${esc(r.operator)}</td><td><small>${esc(r.batch)}</small></td></tr>`).join(''):`<tr><td colspan="5" class="engine-empty">暂无操作日志</td></tr>`;
    const pager=$('#engineOpPager');
    if(pager){
      const from=list.length?start+1:0,to=Math.min(start+engineOpPageSize,list.length),buttons=engineOpPageButtons(engineOpPage,totalPages).map(n=>n==='…'?`<span class="engine-op-page-ellipsis">…</span>`:`<button type="button" class="engine-op-page ${n===engineOpPage?'on':''}" data-page="${n}">${n}</button>`).join('');
      pager.innerHTML=`<div class="engine-op-page-meta"><label>每页 <select id="engineOpPageSizeSelect"><option value="10" ${engineOpPageSize===10?'selected':''}>10</option><option value="20" ${engineOpPageSize===20?'selected':''}>20</option><option value="50" ${engineOpPageSize===50?'selected':''}>50</option><option value="100" ${engineOpPageSize===100?'selected':''}>100</option></select> 条</label><span>${from}-${to} / ${list.length} 条</span></div><div class="engine-op-page-actions"><button type="button" class="engine-op-prev" ${engineOpPage<=1?'disabled':''}>上一页</button>${buttons}<button type="button" class="engine-op-next" ${engineOpPage>=totalPages?'disabled':''}>下一页</button></div>`;
      $$('.engine-op-page',pager).forEach(b=>b.onclick=()=>{engineOpPage=+b.dataset.page;renderEngineOperationLog()});
      const prev=$('.engine-op-prev',pager),next=$('.engine-op-next',pager),size=$('#engineOpPageSizeSelect');if(prev)prev.onclick=()=>{if(engineOpPage>1){engineOpPage--;renderEngineOperationLog()}};if(next)next.onclick=()=>{if(engineOpPage<totalPages){engineOpPage++;renderEngineOperationLog()}};if(size)size.onchange=()=>{engineOpPageSize=+size.value;engineOpPage=1;renderEngineOperationLog()};
    }
  }
  async function hydrateEngineOperationLogs(){
    if(!window.BZApi?.request)return;
    try{
      const data=await window.BZApi.request('/aps/audit');
      const rows=(data.items||[]).filter(x=>String(x.c_action_code||'').includes('TASK_')||String(x.c_action_code||'').includes('SCHEDULE_')).map(x=>{
        const a=x.j_after_data||{},version=a.scheduleVersionNo||a.version||x.c_business_id||'';
        const outcome=a.taskCount!=null?`${a.taskCount} 个任务 · ${a.orderCount||0} 单`:x.c_result_status||'—';
        return {kind:'system',time:x.d_create_time||'—',order:version,item:x.c_action_code||'—',action:outcome,operator:x.c_operator_id||'—',batch:a.algorithmRunId||a.batchId||x.c_log_id||'—',source:'backend'};
      });
      const local=engineOperationLogs.filter(row=>row.source!=='backend');
      engineOperationLogs.splice(0,engineOperationLogs.length,...rows,...local);
      renderEngineOperationLog();
    }catch(error){console.warn('[APS] operation log query failed',error)}
  }
  function openEngineOperationLog(){engineOpPage=1;engineOpKeyword='';engineOperationLogs.splice(0,engineOperationLogs.length);renderEngineOperationLog();$('#engineOpMask').classList.add('show');$('#engineOpDrawer').classList.add('show');const input=$('#engineOpSearch');if(input){input.value='';input.oninput=e=>{engineOpPage=1;renderEngineOperationLog(e.target.value)}};hydrateEngineOperationLogs()}
  function closeEngineOperationLog(){$('#engineOpMask').classList.remove('show');$('#engineOpDrawer').classList.remove('show')}
  function refresh(){
    const rows=orderedLockedOrders(),reviewingVersion=Boolean(loadedBaseline&&loadedBaseline.type!=='initial');
    if(records.length===1&&!records[0].backendVersionId&&!records[0].orders.length)records[0].orders=rows.slice(0,2).map(order=>({...order}));
    const summary=$('#engineOrderSummary'),count=$('#engineOrderCount'),returnBtn=$('#engineReturnCurrent');
    const pending=candidateLockedOrders().length,removed=pending-rows.length;
    const readyCount=readyQueueCount(rows);
    const blockedCount=rows.filter(order=>readinessByOrder.get(engineOrderKey(order))?.ready===false).length;
    const readinessReview=$('#engineReadinessReview');
    readinessReview.hidden=!!loadedBaseline||!!activeBatch||lockedOrdersLoading||lockedOrdersError||!blockedCount;
    readinessReview.disabled=engineRunning||engineEditMode;
    readinessReview.textContent=`待处理订单（${blockedCount}）`;
    const restoreBtn=$('#engineRestoreExcluded');
    if(restoreBtn){
      restoreBtn.classList.toggle('hide',!removed&&!lockedOrdersError);
      restoreBtn.textContent=lockedOrdersError?'重试加载订单':`恢复已移出 ${removed} 单`;
      restoreBtn.disabled=engineRunning||engineEditMode||lockedOrdersLoading;
    }
    const countText=lockedOrdersLoading?'正在同步已锁订单…':lockedOrdersError?'已锁订单加载失败':
      backendCurrentLockedOrders===null?'待排产 — · 可排产 —':`待排产 ${rows.length} · 可排产 ${readyCount}`;
    if(summary)summary.textContent=loadedBaseline?`已加载 ${loadedBaseline.sourceVersion} · ${reviewingVersion?'版本任务复核':'按原批次重排'}`:activeBatch?`上次同批 ${activeBatch.orderCount} 单 · 已安排 ${activeBatch.orderCount-activeBatch.pendingCount} 单 · 待处理 ${activeBatch.pendingCount} 单`:engineEditMode||lockedOrdersLoading||lockedOrdersError?'':`当前 ${rows.length} 条订单等待排产${blockedCount?` · ${blockedCount} 条待处理`:''}`;
    if(count)count.textContent=loadedBaseline?`已加载 ${rows.length}`:activeBatch?`本批待处理 ${activeBatch.pendingCount} 单`:countText;
    const scopedSelection=selectedIds()!==null;
    if(returnBtn)returnBtn.classList.toggle('hide',!loadedBaseline&&!activeBatch&&!scopedSelection);
    $('#engineOrderBody').innerHTML=rows.length?rows.map((o,i)=>{const key=engineOrderKey(o),urgent=engineEditMode?(engineDraftUrgent[o.order]||'否'):(o.urgent||'否'),blocked=!materialEligible(o),displaySales=engineDisplaySales(o),seqCell=engineEditMode&&!blocked?`<span class="engine-seq-edit"><i class="engine-drag-handle" title="按住拖动调整生产顺序">⋮⋮</i><em>${i+1}</em></span>`:`${i+1}`,urgentCell=engineEditMode&&!blocked?`<select class="engine-urgent-edit ${urgent==='是'?'is-urgent':''}" data-order="${esc(o.order)}"><option value="否" ${urgent==='是'?'':'selected'}>否</option><option value="是" ${urgent==='是'?'selected':''}>是</option></select>`:`<span class="urgent-chip ${urgent==='是'?'yes':'no'}">${urgent}</span>`,materialCell=engineReadinessCell(o,reviewingVersion),predict=o.predicted?`<span class="engine-predict ${o.dueFull&&o.predicted.slice(0,10)>o.dueFull?'late':'ontime'}" title="${esc(o.predicted)}">${esc(o.predicted.slice(5))}</span>`:'<span class="engine-predict empty">—</span>';return `<tr data-order="${esc(key)}" class="${blocked?'engine-material-blocked':''} ${engineEditMode&&!blocked?'engine-drag-row':''}" ${engineEditMode&&!blocked?'draggable="true"':''}><td>${seqCell}</td><td tabindex="0"><b>${esc(o.order||'—')}</b></td><td>${esc(displaySales)}</td><td>${esc(o.customer)}</td><td><span class="grade-chip ${esc(o.grade.toLowerCase())}">${esc(o.grade)}</span></td><td>${esc(o.product)}</td><td>${esc(o.spec)}</td><td>${esc(o.qty)}</td><td><b>${esc(o.due)}</b></td><td>${urgentCell}</td><td>${materialCell}</td><td>${predict}</td><td><button class="op engine-remove" data-order="${esc(key)}" ${engineEditMode?'disabled':''}>移出</button></td></tr>`}).join(''):`<tr><td colspan="13" class="engine-empty">${lockedOrdersLoading?'正在读取待排产订单…':lockedOrdersError?'待排产订单读取失败':removed?'本次订单已全部移出，可点击“恢复已移出”':scopedSelection?'所选订单已无待排产项，可返回当前待排产查看全部订单':'暂无待排产订单'}</td></tr>`;
    $$('.engine-urgent-edit').forEach(sel=>sel.onchange=()=>{engineDraftUrgent[sel.dataset.order]=sel.value;sel.classList.toggle('is-urgent',sel.value==='是')});
    if(engineEditMode){$$('#engineOrderBody .engine-drag-row').forEach(row=>{row.ondragstart=e=>{engineDragId=row.dataset.order;row.classList.add('dragging');if(e.dataTransfer){e.dataTransfer.effectAllowed='move';e.dataTransfer.setData('text/plain',engineDragId)}};row.ondragend=()=>{row.classList.remove('dragging');$$('#engineOrderBody .drag-over').forEach(x=>x.classList.remove('drag-over'));engineDragId=''};row.ondragover=e=>{e.preventDefault();if(row.dataset.order!==engineDragId){$$('#engineOrderBody .drag-over').forEach(x=>x.classList.remove('drag-over'));row.classList.add('drag-over')}};row.ondragleave=()=>row.classList.remove('drag-over');row.ondrop=e=>{e.preventDefault();const source=engineDragId||(e.dataTransfer&&e.dataTransfer.getData('text/plain')),target=row.dataset.order;row.classList.remove('drag-over');if(source&&target&&source!==target){moveEngineOrderBefore(source,target);refresh()}}})}
    $$('.engine-remove').forEach(button=>button.onclick=()=>{
      if(engineRunning||engineEditMode||loadedBaseline||activeBatch)return;
      const id=button.dataset.order,excluded=engineExcludedOrders();
      if(excluded.has(id))return;
      const row=candidateLockedOrders().find(order=>engineOrderKey(order)===id),label=engineDisplayOrder(row)||id;
      excluded.add(id);
      saveEngineExcludedOrders();
      logEngineOrder(label,'移出工单','参与本次排程','已移出本次排程范围',engineAuditBatch('REMOVE'));
      refresh();
      window.promiseUI?.notify(`${label} 已从本次排程范围移出，不影响生产计划池锁定状态`);
    });
    $$('.engine-config-open').forEach(button=>{button.disabled=engineRunning||engineEditMode;button.onclick=showQueueIssues});
    if(activeBatch||loadedBaseline)$$('.engine-remove').forEach(button=>{button.disabled=true});
    setEngineEditUi();
  }
  engine.innerHTML=`
    <div class="tools engine-toolbar"><div class="engine-toolbar-primary"><button class="primary" id="run">智能排程</button><button type="button" class="outline" id="engineIssueEntry" hidden>配置清单</button><button type="button" class="outline" id="engineReadinessReview" hidden>待处理订单</button></div><div class="engine-toolbar-actions"><button class="link" id="engineRecords">▤ 排产记录</button><button class="link" id="engineOperationLog">◴ 操作日志</button><button class="link" id="engineEdit">编辑</button><button class="outline hide" id="engineCancelEdit">取消</button><button class="primary hide" id="engineSaveEdit">保存</button><button class="link" id="engineExport">⇩ 导出列表</button></div></div>
    <div class="engine-v17-body">
      <section class="panel engine-orders-card">
        <div class="panel-title"><b>本次排程订单</b><span id="engineOrderSummary">当前已锁待排产订单参与本次排程</span><nav><button class="engine-return-current hide" id="engineReturnCurrent">返回当前待排产</button><button type="button" class="engine-return-current hide" id="engineRestoreExcluded">恢复已移出</button><button class="on" id="engineOrderCount">待排产 0</button></nav></div>
        <div class="tablebox"><table data-column-widths="bz.engineOrderColumnWidths.v1"><thead><tr>
          <th id="engineSeqHeader" data-min-width="60">序号</th>
          <th id="engineOrderHeader">生产订单</th>
          <th id="engineSalesHeader">销售订单</th>
          <th id="engineCustomerHeader">客户</th>
          <th id="engineGradeHeader">等级</th>
          <th id="engineProductHeader" data-fill-width>产品</th>
          <th id="engineSpecHeader">规格</th>
          <th id="engineQuantityHeader">计划数量</th>
          <th id="engineDueHeader">客户交期</th>
          <th id="engineUrgentHeader" data-min-width="60">急单标识</th>
          <th id="engineMaterialHeader">物料与排产条件</th>
          <th id="enginePredictionHeader">预测交期</th>
          <th id="engineActionHeader" data-resize-edge="left">操作</th>
        </tr></thead><tbody id="engineOrderBody"></tbody></table></div>
      </section>
    </div>`;

  const overlay=document.createElement('div');overlay.innerHTML=`
    <div class="engine-run-mask" id="engineRunMask"><section class="engine-run-card"><header><i>APS</i><span><b id="engineRunTitle">排产引擎执行中</b><small id="engineRunSub">正在处理全部已锁生产订单，请勿关闭页面</small></span><button type="button" class="outline" id="engineRunClose" hidden>关闭</button></header><div class="engine-run-progress"><i id="engineRunBar"></i></div><ol id="engineRunSteps"><li><i>1</i><span><b>订单与齐套校验</b><small>等待执行</small></span></li><li><i>2</i><span><b>工艺路线展开</b><small>等待执行</small></span></li><li><i>3</i><span><b>设备与时窗分配</b><small>等待执行</small></span></li><li><i>4</i><span><b>结果校验与版本生成</b><small>等待执行</small></span></li></ol></section></div>
    <div class="engine-drawer-mask" id="recordMask"></div><aside class="engine-record-drawer" id="recordDrawer"><header><div><h2>排产记录</h2><p>左侧选择初始版本，右侧展示该批次版本；“加载APS排程”用于列表复核，未采纳版本可“加载预排结果”，采纳后可“加载排产结果”；均可进入结果页查看</p></div><button class="engine-close">×</button></header><div class="engine-drawer-body"><div class="record-summary"><span><small>当前初始版本</small><b id="baseVersion">待生成</b></span><span><small>初始版本数量</small><b id="recordGroupCount">0 个</b></span><span><small>采纳额度</small><b id="adoptQuotaSummary">每个初始版本 1 个</b></span></div><div class="record-browser"><aside class="record-base-panel"><div class="record-base-search"><span>⌕</span><input id="recordBaseSearch" placeholder="搜索订单号 / 初始版本 / 日期 / 操作人" autocomplete="off"></div><div class="record-base-list" id="recordBaseList"></div></aside><section class="record-group-panel"><div class="record-selected-head"><div><small>当前查看</small><b id="recordSelectedBase">—</b><span id="recordSelectedMeta">请选择初始版本</span></div><em id="recordSelectedQuota" class="record-quota free">采纳额度 0/1 可用</em></div><div class="record-table"><table><thead><tr><th>序号</th><th>排产版本</th><th>排产简要</th><th>排产操作时间</th><th>预计完成时间</th><th>操作人</th><th>状态</th><th>功能</th></tr></thead><tbody id="recordBody"></tbody></table></div></section></div></div></aside>
    <div class="engine-drawer-mask" id="engineOpMask"></div><aside class="engine-record-drawer engine-op-drawer" id="engineOpDrawer"><header><div><h2>APS 智能排程 · 操作日志</h2><p>记录加载、排产、采纳、导出、移出工单及订单级调整等关键操作</p></div><button class="engine-op-close">×</button></header><div class="engine-drawer-body"><div class="engine-op-toolbar"><label>⌕<input id="engineOpSearch" placeholder="搜索生产订单 / 调整项 / 操作人 / 批次"></label></div><div class="record-table engine-op-table"><table><thead><tr><th>操作时间</th><th>生产订单</th><th>调整内容</th><th>操作人</th><th>操作批次</th></tr></thead><tbody id="engineOpBody"></tbody></table></div><div class="engine-op-pager" id="engineOpPager"></div></div></aside>
    <div class="engine-confirm" id="engineConfirm"><section><h3 id="confirmTitle">加载历史排产版本</h3><p id="confirmText">请选择加载方式。</p><div class="engine-load-summary" id="loadSummary"></div><div><button class="outline" id="confirmCancel">取消</button><button class="primary" id="confirmOk">确认加载</button></div></section></div>
`;
  document.body.append(...overlay.children);

  function recordBaseNames(){
    const times=new Map();
    for(const row of records){
      const base=row.base||row.version;
      if(base)times.set(base,Math.max(times.get(base)||0,Date.parse(row.time)||0));
    }
    return [...times.keys()].sort((a,b)=>times.get(b)-times.get(a));
  }
  function recordBaseInfo(base){
    const initial=records.find(r=>r.type==='initial'&&(r.version===base||r.base===base));
    const schedules=records.filter(r=>r.type!=='initial'&&r.base===base).sort((a,b)=>String(b.version).localeCompare(String(a.version),undefined,{numeric:true}));
    const adopted=schedules.find(r=>r.everAdopted||r.status==='已采纳');
    return {base,initial,schedules,adopted,quotaUsed:!!adopted};
  }
  const recordTimeFormat=new Intl.DateTimeFormat('sv-SE',{
    timeZone:'Asia/Shanghai',dateStyle:'short',timeStyle:'medium',hourCycle:'h23'
  });
  function formatRecordTime(value){
    const timestamp=value?Date.parse(value):NaN;
    return Number.isFinite(timestamp)?recordTimeFormat.format(timestamp):'—';
  }
  function renderRecordBaseList(baseNames){
    const list=$('#recordBaseList');if(!list)return;
    const keyword=recordBaseKeyword.trim().toLowerCase();
    const filtered=baseNames.filter(base=>{
      if(!keyword)return true;
      const group=recordBaseInfo(base);
      const orders=[group.initial,...group.schedules].flatMap(record=>recordOrders(record));
      const fields=[base,group.initial?.time,group.initial?.operator,...group.schedules.map(record=>record.version),
        ...orders.flatMap(order=>[order.order,order.displayOrder,order.orderId])];
      return fields.some(value=>String(value||'').toLowerCase().includes(keyword));
    });
    if(!filtered.length){
      const empty=baseNames.length?'未找到匹配的初始版本':recordEmptyMessage();
      const retry=!baseNames.length&&backendRecordsError
        ?'<button type="button" class="record-base-more record-retry">重试</button>':'';
      list.innerHTML=`<div class="record-base-empty">${esc(empty)}</div>${retry}`;
      const retryButton=$('.record-retry',list);
      if(retryButton)retryButton.onclick=()=>{hydrateBackendRecords(true);renderRecords()};
      return;
    }
    const shouldLimit=!keyword&&filtered.length>20,visible=shouldLimit&&!recordBaseExpanded?filtered.slice(0,20):filtered;
    const more=shouldLimit?`<button type="button" class="record-base-more">${recordBaseExpanded?'收起':'更多（'+(filtered.length-20)+'）'}</button>`:'';
    list.innerHTML=visible.map(base=>{const g=recordBaseInfo(base),time=g.initial?formatRecordTime(g.initial.time):'初始快照未找到',op=g.initial?.operator||'—',active=base===selectedRecordBase,orderLabel=recordOrderLabels(g.initial||g.schedules[0]);return `<button type="button" class="record-base-item ${active?'on':''}" data-base="${esc(base)}"><span>${recordIdLabel(base)}<small class="record-base-orders" title="${esc(orderLabel)}">${esc(orderLabel)}</small><small class="record-base-meta">${esc(time)} · ${esc(op)}</small></span><em class="${g.quotaUsed?'used':'free'}">${g.quotaUsed?'已采纳':g.schedules.some(recordHasExecutableTasks)?'可采纳':'无可采纳版本'}</em><i>${g.schedules.length} 个排产版本</i></button>`}).join('')+more;
    $$('.record-base-item',list).forEach(btn=>btn.onclick=()=>{selectedRecordBase=btn.dataset.base;renderRecords()});
    const moreBtn=$('.record-base-more',list);if(moreBtn)moreBtn.onclick=()=>{recordBaseExpanded=!recordBaseExpanded;renderRecordBaseList(baseNames)};
  }
  function recordWasAdopted(record){return !!(record&&(record.status==='已采纳'||record.everAdopted||record.backendVersion?.d_adopted_time||record.backendVersion?.c_schedule_status==='formal'))}
  function renderRecords(){
    const currentBase=baseVersionName(),currentInitial=records.find(r=>r.type==='initial'&&r.version===currentBase);
    $('#baseVersion').textContent=currentInitial?.version||'待生成';
    const baseNames=recordBaseNames();
    const adoptedBases=baseNames.filter(base=>recordBaseInfo(base).quotaUsed);
    const waiting=!backendRecordsLoaded&&!baseNames.length;
    if($('#recordGroupCount'))$('#recordGroupCount').textContent=waiting?'—':`${baseNames.length} 个`;
    if($('#adoptQuotaSummary'))$('#adoptQuotaSummary').textContent=waiting?'—':`${adoptedBases.length}/${baseNames.length} 已使用 · 每个 1 个`;
    if(!selectedRecordBase||!baseNames.includes(selectedRecordBase))selectedRecordBase=(currentInitial?currentBase:(baseNames[0]||''));
    renderRecordBaseList(baseNames);
    const selected=selectedRecordBase?recordBaseInfo(selectedRecordBase):null;
    const selectedBase=$('#recordSelectedBase'),selectedMeta=$('#recordSelectedMeta'),selectedQuota=$('#recordSelectedQuota');
    if(selectedBase){const orderLabel=recordOrderLabels(selected?.initial||selected?.schedules[0]);selectedBase.innerHTML=`${recordIdLabel(selected?.base, 'span', 'record-selected-id')}<span class="record-selected-order" title="${esc(orderLabel)}">${esc(orderLabel)}</span>`}
    if(selectedMeta)selectedMeta.textContent=selected?`${selected.initial?formatRecordTime(selected.initial.time):'未找到初始快照'} · ${selected.schedules.length} 个排产版本${selected.adopted?` · 已采纳 ${selected.adopted.version}`:''}`:'请选择初始版本';
    if(selectedQuota){selectedQuota.className=`record-quota ${selected?.quotaUsed?'used':'free'}`;selectedQuota.textContent=selected?.quotaUsed?`采纳额度 1/1 已使用 · ${selected.adopted?.version||''}`:'采纳额度 0/1 可用'}
    const groupRecords=[];if(selected?.initial)groupRecords.push(selected.initial);if(selected)groupRecords.push(...selected.schedules);
    const rows=groupRecords.map((r,idx)=>{
      const i=records.indexOf(r),isInitial=r.type==='initial',isApsLoaded=loadedBaseline?.sourceVersion===r.version;
      const orderRows=recordOrders(r),hasTasks=isInitial||recordHasExecutableTasks(r),failed=!isInitial&&(!hasTasks||r.backendVersion?.c_solver_status==='infeasible');
      const resultLoadedVersion=window.BZResultData?.getLoadedHistoricalVersion?.()||'';
      const isAdopted=recordWasAdopted(r),resultMode=isAdopted?'historical':'preview';
      const isResultLoaded=resultLoadedVersion===r.version&&window.BZResultData?.getState?.().mode===resultMode;
      const statusClass=isInitial?'neutral':failed?'danger':r.status==='已采纳'?'ok':'warn';
      const loadedMarks=`${isApsLoaded?'<small class="record-loaded-mark">APS排程已加载</small>':''}${isResultLoaded?`<small class="record-loaded-mark result-loaded">${isAdopted?'排产':'预排'}结果已加载</small>`:''}`;
      const orderLabel=recordOrderLabels(r);
      const versionCell=isInitial?`<span class="record-initial-label">初始快照</span><small class="record-order-ref" title="${esc(orderLabel)}">${esc(orderLabel)}</small>${loadedMarks}`:`${recordIdLabel(r.version)}<small class="record-order-ref" title="${esc(orderLabel)}">${esc(orderLabel)}</small>${loadedMarks}`;
      const detailLine=isInitial?'执行排产引擎前的订单、生产顺序及急单标识快照':`按期率 ${esc(r.onTime)} · 换模 ${esc(r.switches)} 次`;
      // 滚动候选版本用于替换当前正式版本，允许在原始基线已有正式版本时再次采纳。
      // 初始排产候选仍遵守“每个初始版本仅采纳一次”的额度约束。
      const isRollingCandidate=!isInitial&&(r.backendVersion?.c_schedule_version_type==='rolling'||String(r.version||'').startsWith('ROLL-'));
      const baseHasAdopted=!isInitial&&selected?.quotaUsed&&!isRollingCandidate;
      const baselineMissing=r.backendVersion?.b_adoption_baseline_available===false;
      const adoptLabel=isAdopted?'已采纳':baselineMissing?'需重新预排':'采纳';
      const adoptBtn=isInitial?'':`<button class="op record-adopt" data-version-id="${esc(r.backendVersionId||r.backendVersion?.c_schedule_version_id||'')}" data-i="${i}" ${(baseHasAdopted||isAdopted||r.adopting||baselineMissing||failed||r.backendVersion?.c_schedule_status!=='candidate')?'disabled':''}>${adoptLabel}</button>`;
      const apsLoadTitle=isInitial?'加载执行排产前的初始订单快照到APS智能排程':'加载该排产版本到APS智能排程，以列表形式复核排产结论';
      const resultLoadTitle=isInitial?'初始版本没有排产结果':(isAdopted?'加载已采纳版本的排产结果，可查看列表和甘特图':'查看该版本的预排列表和甘特图，不采纳、不改变正式排产');
      const storedConflicts = r.backendVersion?.j_conflict_summary;
      const conflicts = Array.isArray(storedConflicts) ? storedConflicts : [];
      const conflict = conflicts[0] || r.backendVersion?.c_conflict_summary?.[0];
      const failureReason=r.backendVersion?.b_legacy_snapshot_missing?'该版本由旧排程逻辑生成，缺少输入快照，已禁止继续加载；请重新执行排产':Number(r.backendVersion?.n_invalid_duration_count||0)>0?'该版本包含缺少标准工时的任务，已禁止继续加载；请补齐工艺路线时间后重新排产':(conflict?.reason||conflict?.message||'未生成可执行任务，请检查排程约束');
      const missingCalendars = conflicts.filter(item => item?.code === 'WORKSHOP_CALENDAR_UNAVAILABLE');
      const missingShops = [...new Set(missingCalendars.flatMap(item => item.workshopCodes || []).filter(Boolean))];
      const missingTools=new Map();
      for(const issue of conflicts.filter(item=>item?.code==='TOOLING_UNAVAILABLE')){
        const orderId=issue.orderId||String(issue.taskId||'').split(':')[0];
        const order=orderRows.find(row=>row.orderId===orderId);
        for(const tool of (issue.toolDetails?.map(item=>item.label||item.key)||issue.toolIds||[])){
          if(!missingTools.has(tool))missingTools.set(tool,new Set());
          if(order)missingTools.get(tool).add(order.displayOrder||order.order||orderId);
        }
      }
      const toolingDetails=missingTools.size?`<details class="record-failure-note"><summary>查看所需工装（${missingTools.size}）</summary>
        ${[...missingTools].map(([tool,orders])=>`<div>${esc(tool)} ${[...orders].map(esc).join('、')}</div>`).join('')}</details>`:'';
      const failureText=failed?`<small class="record-failure-note">${esc(failureReason)}${missingShops.length?`（缺少日历：${esc(missingShops.join('、'))}）`:''}</small>${toolingDetails}`:'';
      const apsLoadBtn=`<button class="op record-load-aps" data-i="${i}" title="${failed?'该版本没有可加载的排程任务':apsLoadTitle}" ${(isApsLoaded||failed)?'disabled':''}>${isApsLoaded?'APS已加载':failed?'无可加载任务':'加载APS排程'}</button>`;
      const resultLoadBtn=isInitial?'':`<button class="op record-load-result" data-i="${i}" title="${failed?'该版本没有预排任务':resultLoadTitle}" ${(isResultLoaded||failed)?'disabled':''}>${isResultLoaded?(isAdopted?'结果已加载':'预排已加载'):(failed?'无预排结果':isAdopted?'加载排产结果':'加载预排结果')}</button>`;
      return `<tr class="${isApsLoaded?'record-loaded-row ':''}${isInitial?'record-initial-row':''}${failed?' record-failed-row':''}"><td>${idx+1}</td><td>${versionCell}</td><td>${esc(r.summary)}<small>${detailLine}</small>${failureText}</td><td class="record-time">${formatRecordTime(r.time)}</td><td class="record-time">${formatRecordTime(r.expectedCompletionTime)}</td><td>${esc(r.operator)}</td><td><span class="tag ${statusClass}">${esc(failed?'排程失败':r.status)}</span></td><td><div class="record-actions">${adoptBtn}${apsLoadBtn}${resultLoadBtn}</div></td></tr>`;
    });
    $('#recordBody').innerHTML=rows.length?rows.join(''):`<tr><td colspan="8" class="record-no-data">${baseNames.length?'请选择左侧初始版本查看排产记录':recordEmptyMessage()}</td></tr>`;
    $$('.record-adopt').forEach(b=>b.onclick=e=>{e.stopPropagation();showAdoptionPreview(records[+b.dataset.i])});
    $$('.record-load-aps').forEach(b=>b.onclick=()=>confirmLoad(records[+b.dataset.i],'aps'));
    $$('.record-load-result').forEach(b=>b.onclick=()=>confirmLoad(records[+b.dataset.i],'result'));
  }

  function recordEmptyMessage(){
    if(backendRecordsRequest)return '正在加载排产记录…';
    if(backendRecordsError)return backendRecordsError;
    return backendRecordsLoaded?'暂无排产记录':'—';
  }

  function openRecords(record){
    recordBaseExpanded=false;
    if(record){
      selectedRecordBase=record.base;
      recordBaseKeyword='';
      $('#recordBaseSearch').value='';
    }
    $('#recordMask').classList.add('show');
    $('#recordDrawer').classList.add('show');
    // 记录抽屉可能在滚动版本刚生成后打开；先显示现有快照，再从后端重载，
    // 确保候选滚动版本和正式版本不会停留在旧的内存列表。
    hydrateBackendRecords();
    renderRecords();
    const search=$('#recordBaseSearch');
    if(search&&!search.dataset.bound){search.dataset.bound='1';search.oninput=()=>{recordBaseKeyword=search.value;recordBaseExpanded=false;renderRecordBaseList(recordBaseNames())}}
  }
  function closeRecords(){$('#recordMask').classList.remove('show');$('#recordDrawer').classList.remove('show')}
  async function showAdoptionPreview(record){
    if(!record?.backendVersionId||record.adopting||document.querySelector('.engine-adoption-dialog[open]'))return;
    const panel=document.createElement('dialog');
    panel.className='engine-adoption-dialog';
    panel.setAttribute('aria-labelledby','engineAdoptionTitle');
    panel.innerHTML=`<header><h2 id="engineAdoptionTitle">确认采纳排产方案</h2></header>
      <div class="engine-adoption-body"><p role="status">正在读取两个版本的任务差异…</p></div>
      <footer><button type="button" class="outline" autofocus>取消</button><button type="button" class="primary" disabled>确认采纳</button></footer>`;
    document.body.append(panel);
    panel.onclose=()=>panel.remove();
    panel.querySelector('.outline').onclick=()=>panel.close();
    panel.showModal();
    const body=panel.querySelector('.engine-adoption-body'),confirm=panel.querySelector('.primary');
    try{
      const impact=await window.BZApi.request(`/aps/schedule-versions/${encodeURIComponent(record.backendVersionId)}/adoption-preview`);
      if(!panel.open)return;
      const current=impact.currentVersionNo||(impact.scopeFiltered?'当前范围内无可见正式版本':'暂无');
      body.innerHTML=`<dl class="engine-adoption-versions"><dt>当前正式版本</dt><dd>${esc(current)}</dd>
        <dt>准备采纳的版本</dt><dd>${esc(impact.candidateVersionNo)}</dd></dl>
        <div class="engine-adoption-counts">
          ${[['新增任务',impact.addedTaskCount],['调整任务',impact.changedTaskCount],['继承任务',impact.inheritedTaskCount],['移除任务',impact.removedTaskCount]].map(([label,count])=>`<div><b>${Number(count).toLocaleString()}</b><span>${label}</span></div>`).join('')}
        </div><p>按设备、时段、数量和工序状态比较${impact.scopeFiltered?'当前授权范围内的任务':''}。采纳后会更新正式排产。</p>`;
      confirm.disabled=false;
      confirm.onclick=()=>{panel.close();adopt(record,impact.expectedVersion)};
    }catch(error){
      if(panel.open)body.querySelector('[role="status"]').textContent=error.message||'无法读取采纳影响，请刷新排产记录后重试';
    }
  }
  async function adopt(record,expectedVersion){
    if(!record||record.type==='initial'){window.promiseUI?.notify('初始版本不支持采纳');return}
    if(record.backendVersion?.c_schedule_status!=='candidate'){window.promiseUI?.notify('仅候选方案可以采纳');return}
    const isRollingCandidate=record.backendVersion?.c_schedule_version_type==='rolling'||String(record.version||'').startsWith('ROLL-');
    const adoptedSibling=records.find(r=>r!==record&&r.type!=='initial'&&r.base===record.base&&r.everAdopted);
    if(adoptedSibling&&!isRollingCandidate){window.promiseUI?.notify(`初始版本 ${record.base} 的采纳额度已使用：${adoptedSibling.version}。每个初始版本仅允许采纳 1 个排产版本`);return}
    const versionId=record.backendVersionId||record.backendVersion?.c_schedule_version_id;
    if(!versionId){window.promiseUI?.notify('该排产版本没有后端版本编号，不能采纳');return}
    if(record.adopting)return;
    record.adopting=true;renderRecords();
    let adoption;
    try{
      adoption=await window.BZApi.request(`/aps/schedule-versions/${encodeURIComponent(versionId)}/adopt`,{method:'POST',body:JSON.stringify({expected_version:expectedVersion})});
    }catch(error){
      const detail=error.detail;
      if(detail?.code==='CANDIDATE_ORDERS_CHANGED')showChangedCandidate(record,detail);
      else if(detail?.code==='CANDIDATE_CONSTRAINT_VIOLATION'||['CANDIDATE_BASELINE_STALE','CANDIDATE_BASELINE_MISSING'].includes(detail?.code)){
        showChangedCandidate(record,{...detail,remainingOrderIds:detail.remainingOrderIds??(record.inputOrders||[]).map(orderSnapshotId).filter(Boolean)});
      }else if(['VERSION_NOT_CANDIDATE','VERSION_CONFLICT'].includes(detail?.code)){
        const dialog=document.createElement('dialog'),message=document.createElement('p'),latest=document.createElement('button'),back=document.createElement('button');
        message.textContent=record.version+' 已发生变化，请核对最新版本。';latest.textContent='查看最新版本';back.textContent='查看原候选';
        latest.onclick=async()=>{
          latest.disabled=true;await hydrateBackendRecords(true);
          const next=records.find(r=>r.backendVersionId&&r.base===record.base&&r.status==='待采纳')||
            records.find(r=>r.backendVersionId&&r.backendVersion?.c_schedule_status==='formal');
          if(next){dialog.close();openRecords(next)}else{message.textContent='当前没有可见的新版本，请重试。';latest.disabled=false}
        };
        back.onclick=()=>{dialog.close();openRecords(record)};dialog.append(message,latest,back);
        document.body.append(dialog);dialog.onclose=()=>dialog.remove();dialog.showModal()
      }else window.promiseUI?.notify(error.message||'排产版本采纳失败');
      return;
    }
    finally{record.adopting=false;renderRecords()}
    records.filter(r=>r!==record&&r.type!=='initial'&&r.base===record.base).forEach(r=>{if(r.status==='待采纳')r.status='历史版本'});
    record.status='已采纳';record.everAdopted=true;
    if(record.backendVersion)record.backendVersion.c_schedule_status='formal';
    logEngineSystem('采纳排产版本',`${isRollingCandidate?'滚动版本':'初始版本'} ${record.version} 切换为正式排产版本`,engineAuditBatch('ADOPT'));
    renderRecords();
    hydrateBackendRecords(true);
    window.dispatchEvent(new CustomEvent('bz:accepted-version-changed',{detail:{version:record.version}}));
    window.dispatchEvent(new CustomEvent('bz:backend-refresh',{detail:{activateCurrent:true}}));
    const repush=adoption?.mesRevisionPush;
    const message=repush?(repush.status==='success'?`，已更新 MES ${repush.success} 项`:`，MES 更新待确认${repush.message?`（${repush.message}）`:''}`):'';
    window.promiseUI?.notify(`已采纳 ${record.version}，已生成正式排产版本${message}`);
  }
  function showChangedCandidate(record,detail){
    const panel=document.createElement('dialog'), ids=detail.remainingOrderIds||[], conflicts=detail.conflicts||[];
    const reselect=detail.reselectRolling;
    const constraintChanged=detail.code==='CANDIDATE_CONSTRAINT_VIOLATION';
    const reviewConfiguration=conflicts.some(issue=>issue.configIssues?.some(item=>item.targets?.length));
    if(!record.backendVersionId&&!detail.sourceVersionId&&selectedIds()){
      saveSelectedIds(ids);
      hydrateCurrentLockedOrders();
    }
    panel.innerHTML='<h2>'+esc(detail.message)+'</h2><p>'+esc(record.version)+'</p>'+
      conflicts.map((r,index)=>'<p>'+esc([r.orderNo,r.productId,r.processCode,r.processName,r.message,r.workshopCode,r.resourceId,r.start,r.end].filter(Boolean).join(' · '))+(r.workshopCode&&r.start?'<button data-calendar-conflict="'+index+'">查看当日日历</button>':'')+'</p>').join('')+
      '<p role="status">'+(reselect?'请在当前滚动计划重新选择任务。':constraintChanged?'请核对上面的工序和生产约束。':'本次可重新核对 '+ids.length+' 条订单明细')+'</p>'+
      (reviewConfiguration?'<button type="button" class="outline" data-config-review>查看并配置</button> ':'')+'<button class="primary">'+
      (reselect?'返回滚动计划':ids.length?(constraintChanged?'重新生成候选':'按剩余 '+ids.length+' 条重新排程'):'返回计划池')+'</button> <button class="outline" data-keep-candidate>查看原候选</button>';
    if(!record.backendVersionId)panel.querySelector('[data-keep-candidate]').textContent='返回选单';
    document.body.append(panel);panel.showModal();panel.onclose=()=>panel.remove();
    const configButton=panel.querySelector('[data-config-review]');
    if(configButton)configButton.onclick=()=>{
      panel.close();closeRecords();
      window.BZEngineIssues.track(ids.map(id=>({c_order_id:id})),[],conflicts,
        {retryAll:!!record.backendVersionId&&!detail.sourceVersionId&&ids.length>0,sourceVersionId:record.backendVersionId});
    };
    panel.querySelectorAll('[data-calendar-conflict]').forEach(button=>button.onclick=async()=>{
      const issue=conflicts[button.dataset.calendarConflict];panel.close();closeRecords();
      document.querySelector('.side [data-page="calendar"]')?.click();
      try{await window.BZCalendarPage.openWorkshop(issue.workshopCode,issue.start)}catch(error){window.promiseUI?.notify(error.message)}
      const back=document.createElement('button');back.textContent='返回候选 '+record.version;back.className='outline';
      document.getElementById('calendar').prepend(back);back.onclick=()=>{back.remove();document.querySelector('.side [data-page="engine"]')?.click();showChangedCandidate(record,detail)}
    });
    panel.querySelector('[data-keep-candidate]').onclick=()=>{panel.close();if(record.backendVersionId)openRecords(record)};
    panel.querySelector('.primary').onclick=async event=>{
      if(reselect||!ids.length){
        panel.close();closeRecords();
        document.querySelector(reselect?'.side [data-page="rolling"]':'.side [data-page="pool"]')?.click();
        return
      }
      if(constraintChanged&&record.backendVersionId&&!detail.sourceVersionId){
        panel.close();closeRecords();await run(ids,record.backendVersionId);
        return;
      }
      const btn=event.currentTarget;btn.disabled=true;btn.textContent='正在生成候选';
      try{
        let next;
        if(detail.sourceVersionId){
          next=await window.BZApi.createRollingVersion(detail.sourceVersionId,detail.remainingTaskIds);
        }else{
          const ready=await window.BZApi.scheduleReadiness(ids);
          if(ready.selectionChanged){
            panel.close();showChangedCandidate(record,{message:'候选需要更新',remainingOrderIds:ready.remainingOrderIds});return
          }
          if(!ready.ready){panel.close();window.BZEngineIssues.track(ids.map(c_order_id=>({c_order_id})),ready.items,[],{allowReadySubset:true});return}
          next=await window.BZApi.schedule(ids,undefined,{requireReady:true});
        }
        if(!next.taskCount)throw new Error(next.conflicts?.[0]?.reason||next.conflicts?.[0]?.message||'未生成可执行任务');
        await hydrateBackendRecords(true);
        const found=records.find(r=>r.backendVersionId===next.scheduleVersionId&&r.type!=='initial');
        if(!found)throw new Error('候选已生成，请刷新排产记录');
        panel.close();openRecords(found);
      }catch(error){
        if(error.detail?.code==='CANDIDATE_ORDERS_CHANGED'){panel.close();showChangedCandidate(record,error.detail);return}
        if(error.detail?.code==='SCHEDULE_INPUT_NOT_READY'&&showScheduleInputIssues(error.detail)){
          panel.close();closeRecords();return;
        }
        if(error.detail?.code==='ROLLING_SOURCE_NOT_FORMAL'){
          panel.close();showChangedCandidate(record,{message:error.message,reselectRolling:true});return
        }
        panel.querySelector('[role="status"]').textContent=error.message;btn.disabled=false;btn.textContent='重试生成候选'}
    };
  }
  let pendingLoadMode='aps',pendingLoadRecord=null;
  function confirmLoad(record,mode='aps'){
    if(!record)return;
    if(mode==='result'&&record.type==='initial'){window.promiseUI?.notify('初始版本没有排产结果');return}
    pendingLoadMode=mode;pendingLoadRecord=record;
    const title=$('#confirmTitle');
    if(mode==='aps'){
      if(title)title.textContent='加载到 APS 智能排程';
      $('#confirmText').textContent=record.type==='initial'
        ?`确认加载初始版本 ${record.version} 到 APS 智能排程？将恢复执行排产前的订单集合、生产顺序和急单标识，用于复核或重新排产。`
        :`确认加载排产版本 ${record.version} 到 APS 智能排程？将按该版本恢复订单顺序、急单标识和预测交期，以列表形式复核排产结论；不会改变历史版本。`;
    }else{
      const adopted=recordWasAdopted(record);
      if(title)title.textContent=adopted?'加载排产结果':'加载预排结果';
      $('#confirmText').textContent=adopted?`确认加载已采纳版本 ${record.version} 的排产结果？将进入结果页，只读查看该版本保存的任务列表和设备甘特图。`:`确认加载未采纳版本 ${record.version} 的预排结果？将进入结果页查看任务列表和设备甘特图；当前正式排产保持不变，预排结果不会自动采纳或推送 MES。`;
    }
    const summary=$('#loadSummary');if(summary)summary.innerHTML=`<span><small>${record.type==='initial'?'初始版本':'排产版本'}</small><b>${esc(record.version)}</b></span><span><small>订单数量</small><b>${record.orders?.length||0} 单</b></span><span><small>${mode==='result'?'加载目标':record.type==='initial'?'版本类型':'按期率'}</small><b>${mode==='result'?(recordWasAdopted(record)?'排产结果 · 列表 / 甘特图':'预排结果 · 列表 / 甘特图'):record.type==='initial'?'算法执行前快照':esc(record.onTime)}</b></span><span><small>生成时间</small><b>${esc(record.time)}</b></span>`;
    $('#engineConfirm').classList.add('show')
  }
  function loadToAps(record){
    if(!record)return;
    const orders=recordOrders(record);
    if(record.type!=='initial'&&!recordHasExecutableTasks(record)){
      window.promiseUI?.notify('该排产版本没有可加载的任务，请重新执行排产');
      return;
    }
    if(!orders.length){
      window.promiseUI?.notify('当前没有可恢复的有效订单');
      return;
    }
    loadedBaseline={...record,sourceVersion:record.version,orders:orders.map(o=>({...o}))};
    engineEditMode=false;engineEditSnapshot=null;engineDraftOrder=[];engineDraftUrgent={};
    logEngineSystem('加载到APS排程',`加载 ${record.type==='initial'?'初始版本':'排产版本'} ${record.version} 到 APS 智能排程，恢复 ${loadedBaseline.orders.length} 条订单用于列表复核${record.type==='initial'?'与重新排产':'排产结论'}`,engineAuditBatch('LOADAPS'));
    setEngineEditUi();refresh();renderRecords();closeRecords();
    window.promiseUI?.notify(`已加载 ${record.version} 到 APS 智能排程：${loadedBaseline.orders.length} 条订单已恢复`);
  }
  function loadToResult(record){
    if(!record||record.type==='initial'){window.promiseUI?.notify('初始版本没有排产结果');return}
    if(!recordHasExecutableTasks(record)){window.promiseUI?.notify('该排产版本没有可展示的预排任务，请重新执行排产');return}
    const adopted=recordWasAdopted(record),label=adopted?'排产结果':'预排结果';
    const result=window.BZResultData;
    if(!result){window.promiseUI?.notify('排产结果页面尚未就绪，请刷新后重试');return}
    const loaded=result.loadBackendSnapshot?.(record.tasks||[],record.backendVersion,record.resources||[],record.orders||[]);
    if(!loaded)return;
    logEngineSystem(`加载${label}`,`加载版本 ${record.version} 到结果页，只读查看${label}`,engineAuditBatch('LOADRESULT'));
    renderRecords();closeRecords();
    document.querySelector('[data-page="result"]')?.click();
    window.promiseUI?.notify(`已加载 ${record.version} 的${label}，可查看列表和甘特图`);
  }
  function clearLoadedBaseline({silent=false}={}){
    if(!loadedBaseline)return;
    const source=loadedBaseline.sourceVersion||loadedBaseline.version||'历史版本';
    loadedBaseline=null;engineEditMode=false;engineEditSnapshot=null;engineDraftOrder=[];engineDraftUrgent={};
    if(!silent){logEngineSystem('返回当前待排产',`退出已加载版本 ${source}，恢复生产计划池当前已锁待排产订单`,engineAuditBatch('RETURN'));window.promiseUI?.notify('已返回生产计划池当前已锁待排产订单')}
    refresh();renderRecords();
  }
  function fetchPendingLockedOrders(){
    const filters={lock_status:'locked',stage_status:'engine_pending'};
    return window.BZApi.allOrders
      ?window.BZApi.allOrders(filters)
      :window.BZApi.orders({...filters,page:1,page_size:100});
  }
  async function hydrateCurrentLockedOrders(){
    const hasSession=()=>!!(window.localStorage.getItem('bz.accessToken')||window.sessionStorage.getItem('bz.accessToken'));
    if(!window.BZApi||!hasSession())return;
    if(loadedBaseline){
      const previous=loadedBaseline;
      try{
        const current=await fetchRecordDetails(previous,'aps');
        if(previous!==loadedBaseline)return;
        if(!current.orders.length){clearLoadedBaseline({silent:true});return hydrateCurrentLockedOrders()}
        loadedBaseline=current;refresh();
      }catch(error){window.promiseUI?.notify(error.message||'订单刷新失败')}
      return
    }
    const requestSeq=++lockedOrdersHydrationSeq;
    lockedOrdersLoading=true;
    lockedOrdersError=false;
    refresh();
    try{
      const result=await fetchPendingLockedOrders();
      if(requestSeq!==lockedOrdersHydrationSeq)return;
      backendCurrentLockedOrders=(result.items||[]).map(row=>{
        const due=row.d_customer_due_time||'';
        return {order:row.c_order_no||row.c_order_id,orderId:String(row.c_order_id||row.c_order_no||''),expectedVersion:Number(row.n_expected_version||1),displayOrder:row.c_order_no||row.c_order_display_no||row.c_order_id,sales:row.c_sales_order_no||'—',displaySales:row.c_sales_order_no||'—',customer:row.c_customer_id||'—',grade:row.c_customer_grade_snapshot||'—',product:row.c_product_id||'—',spec:row.c_specification||'—',qty:Number(row.n_order_quantity||0),due:due?String(due).slice(5,10):'—',dueFull:due?String(due).slice(0,10):'',urgent:row.b_urgent?'是':'否',material:row.c_material_ready_status||'—',materialComplete:scheduleMaterialReady(row.c_material_ready_status)};
      });
      readinessByOrder=new Map();
      if(!activeBatch&&backendCurrentLockedOrders.length){
        const readiness=await window.BZApi.scheduleReadiness(backendCurrentLockedOrders.map(engineOrderKey));
        if(requestSeq!==lockedOrdersHydrationSeq)return;
        readinessByOrder=new Map(readiness.items.map(item=>[item.orderId,item]));
      }
    }catch(error){
      if(requestSeq!==lockedOrdersHydrationSeq)return;
      lockedOrdersError=true;
      console.warn('[APS] locked orders hydration failed',error);
    }finally{
      if(requestSeq===lockedOrdersHydrationSeq){
        lockedOrdersLoading=false;
        refresh();
        window.dispatchEvent(new Event('bz:engine-selection-ready'));
      }
    }
  }
  function hydrateBackendRecords(force=false){
    const token=window.localStorage.getItem('bz.accessToken')||window.sessionStorage.getItem('bz.accessToken');
    if(!window.BZApi||!token)return Promise.resolve();
    if(backendRecordsSession!==token){
      backendRecordsSession=token;
      backendRecordsRequest=null;
      backendRecordsLoaded=false;
      backendRecordsLoadedAt=0;
      records=[];
    }
    if(backendRecordsRequest){
      return force?backendRecordsRequest.then(()=>hydrateBackendRecords(true)):backendRecordsRequest;
    }
    if(!force&&backendRecordsLoadedAt&&Date.now()-backendRecordsLoadedAt<recordFreshMs)return Promise.resolve();
    backendRecordsError='';
    const controller=new AbortController();
    const timer=setTimeout(()=>controller.abort(),recordTimeoutMs);
    const request=window.BZApi.request('/aps/schedule-versions?limit=30&history=true',{priority:'high',signal:controller.signal}).then(result=>{
      if(backendRecordsRequest!==request)return;
      const initialByBase=new Map();
      const hydrated=(result.items||[]).map(version=>{
        const inputOrders=Array.isArray(version.j_input_summary?.orders)?version.j_input_summary.orders:[];
        const orders=orderSnapshotFromTasks(version.j_record_orders,inputOrders);
        const status=version.c_schedule_status;
        const id=version.c_schedule_version_id,number=version.c_schedule_version_no||id;
        const base=version.c_data_baseline_id||number,time=version.d_create_time||'—',operator=version.c_created_by||'—';
        const taskCount=Number(version.n_task_count||0),orderCount=Number(version.n_order_count??orders.length);
        if(inputOrders.length&&!initialByBase.has(base)){
          initialByBase.set(base,{type:'initial',base,version:base,time,operator,status:'初始版本',
            summary:`${inputOrders.length} 单 · 执行排产前快照`,orders:orderSnapshotFromTasks([],inputOrders),
            inputOrders,batchSourceId:id,score:'—',onTime:'—',switches:'—',load:'—'});
        }
        const output=version.j_output_summary;
        const totals=`版本共 ${orderCount} 条订单明细 · ${taskCount} 项任务`;
        return {backendVersionId:id,backendVersion:version,version:number,base,time,operator,
          expectedCompletionTime:version.d_expected_completion_time,
          status:status==='formal'?'已采纳':status==='candidate'?'待采纳':'历史版本',
          everAdopted:status==='formal'||!!version.d_adopted_time,type:'backend',
          summary:output?.pendingOrderIds?.length
            ?`本批 ${inputOrders.length} 单 · 待处理 ${output.pendingOrderIds.length} 单`
            :output?.taskCount&&version.c_schedule_version_type==='candidate'?`本次生成 ${output.taskCount} 项任务 · ${totals}`:totals,orders,inputOrders,taskCount,
          score:'—',onTime:'—',switches:'—',load:'—'};
      });
      records=[...initialByBase.values(),...hydrated];
      const fresh=latestRunVersionId&&hydrated.find(record=>record.backendVersionId===latestRunVersionId);
      if(fresh){selectedRecordBase=fresh.base;latestRunVersionId='';}
      backendRecordsLoaded=true;
      backendRecordsLoadedAt=Date.now();
    }).catch(error=>{
      if(backendRecordsRequest!==request)return;
      backendRecordsLoadedAt=0;
      backendRecordsError=controller.signal.aborted?'排产记录加载超时':'排产记录加载失败';
      console.warn('[APS] schedule records failed',error);
    }).finally(()=>{
      clearTimeout(timer);
      if(backendRecordsRequest!==request)return;
      backendRecordsRequest=null;
      if($('#recordDrawer').classList.contains('show'))renderRecords();
    });
    backendRecordsRequest=request;
    return request;
  }

  async function fetchRecordDetails(record,mode){
    if(!record.backendVersionId&&!record.inputOrders?.length)return record;
    const [result,resources]=await Promise.all([
      record.backendVersionId
        ?window.BZApi.request(`/aps/schedule-versions/${encodeURIComponent(record.backendVersionId)}/tasks${mode==='result'?'?history=true':'?effective_only=true'}`)
        :{items:[]},
      mode==='result'?window.BZApi.request('/aps/resources'):{items:[]},
    ]);
    const tasks=result.items||[];
    if(mode==='result'&&record.backendVersionId&&!tasks.length)throw new Error('该排产版本暂无可加载任务，请刷新排产记录');
    const inputOrders=record.inputOrders||[];
    const orderIds=[...new Set([...inputOrders,...tasks].map(orderSnapshotId).filter(Boolean))];
    const lookups=[];
    for(let index=0;index<orderIds.length;index+=32){
      const query=new URLSearchParams({page_size:'100',include_readiness:'false'});
      orderIds.slice(index,index+32).forEach(id=>query.append('order_ids',id));
      lookups.push(window.BZApi.request(`/aps/orders?${query}`));
    }
    const pages=await Promise.all(lookups);
    const orderMap=new Map(pages.flatMap(page=>(page.items||[]).map(row=>[String(row.c_order_id),row])));
    const taskRows=tasks.map(task=>{
      const source=orderMap.get(String(task.c_order_id||''))||{};
      return {...source,...task,orderId:task.c_order_id||source.c_order_id};
    });
    const visibleInput=mode==='aps'?inputOrders.filter(o=>orderMap.has(orderSnapshotId(o))):inputOrders;
    const inputRows=visibleInput.map(input=>({...input,...(orderMap.get(orderSnapshotId(input))||{})}));
    return {...record,tasks,inputOrders:visibleInput,orders:orderSnapshotFromTasks(taskRows,inputRows),resources:resources.items||[]};
  }

  async function confirmRecordDetails(){
    const record=pendingLoadRecord,mode=pendingLoadMode,dialog=$('#engineConfirm'),button=$('#confirmOk');
    if(!record||button.disabled)return;
    button.disabled=true;
    button.textContent='正在加载…';
    try{
      const loaded=await fetchRecordDetails(record,mode);
      if(!dialog.classList.contains('show')||pendingLoadRecord!==record||pendingLoadMode!==mode)return;
      dialog.classList.remove('show');
      if(mode==='result')loadToResult(loaded);
      else loadToAps(loaded);
    }catch(error){
      if(dialog.classList.contains('show'))window.promiseUI?.notify(error.message||'排产版本详情加载失败，请重试');
    }finally{
      button.disabled=false;
      button.textContent='确认加载';
    }
  }
  // 页面记录抽屉在联试后可显式刷新后端版本，仍复用同一套页面渲染与权限边界。
  window.BZEngineRecordsRefresh=hydrateBackendRecords;
  const runFailureNoticeMs=5000;
  let runDismissTimer;
  function dismissEngineRun(){
    clearTimeout(runDismissTimer);
    $('#engineRunMask')?.classList.remove('show');
  }
  const notifyRunFailure=message=>window.promiseUI?.notify(message,runFailureNoticeMs);
  async function run(orderIds=null,retrySourceVersionId=null){
    if(engineEditMode){notifyRunFailure('请先保存或取消当前编辑，再执行排产引擎');return}
    if(engineRunning||(!retrySourceVersionId&&loadedBaseline&&loadedBaseline.type!=='initial'))return;
    if(!window.BZApi){notifyRunFailure('后端接口未连接，无法执行排产');return}
    clearTimeout(runDismissTimer);
    engineRunning=true;
    refresh();
    const mask=$('#engineRunMask'),bar=$('#engineRunBar'),steps=$$('#engineRunSteps li');
    const close=$('#engineRunClose');
    const title=$('#engineRunTitle'),sub=$('#engineRunSub');
    let keepFailure=false,tracked=false;
    let readinessItems=[];
    close.hidden=true;
    window.BZEngineIssues.reset();
    const stage=(index,state,message,progress)=>{
      const step=steps[index];
      if(step){step.className=state;$('small',step).textContent=message}
      if(bar&&progress!=null)bar.style.width=`${progress}%`;
      if(state==='error')keepFailure=true;
      if(title)title.textContent=state==='error'?'排产未完成':'排产引擎执行中';
      if(sub)sub.textContent=state==='error'?'请先处理提示中的数据问题后重新执行':message;
    };
    // Show the progress card before the first network call.  The order list
    // is a live database query; previously it ran while the page looked idle,
    // which made a slow request indistinguishable from a stopped backend.
    mask?.classList.add('show');
    steps.forEach((step,index)=>{step.className=index===0?'running':'';$('small',step).textContent=index===0?'正在读取锁定订单…':'等待执行'});
    if(bar)bar.style.width='8%';
    const sourceVersionId=retrySourceVersionId||(loadedBaseline?loadedBaseline.batchSourceId:activeBatch?.versionId);
    try{
      const requested=orderIds&&new Set(orderIds);
      const rows=sourceVersionId?[]:queueOrderRefs().filter(row=>!requested||requested.has(row.c_order_id));
      const orderCount=sourceVersionId?(requested?.size??loadedBaseline?.orders?.length??activeBatch?.orderCount??0):rows.length;
      if(!sourceVersionId&&!rows.length){
        const message='当前没有待排产订单';
        stage(1,'error',message,100);notifyRunFailure(message);return;
      }
      stage(0,'done',`本批 ${orderCount} 单`,28);
      if(!sourceVersionId){
        stage(1,'running','正在复查所选订单的排产条件…',42);
        const ready=await window.BZApi.scheduleReadiness(rows.map(row=>row.c_order_id));
        for(const item of ready.items)readinessByOrder.set(item.orderId,item);
        if(ready.selectionChanged){
          tracked=true;showChangedCandidate({version:'本次选单'},{message:'选单状态已更新',remainingOrderIds:ready.remainingOrderIds});
          return;
        }
        if(!ready.ready){tracked=window.BZEngineIssues.track(rows,ready.items,[],{allowReadySubset:true});return}
      }
      stage(1,'running','正在把新订单与当前计划一起重排…',42);
      const runIds=sourceVersionId?[...(requested||[])]:rows.map(row=>row.c_order_id);
      const runResult=await window.BZApi.schedule(runIds,undefined,{pendingOnly:!sourceVersionId,sourceVersionId,requireReady:true});
      latestRunVersionId=runResult.scheduleVersionId||'';
      if($('#recordDrawer').classList.contains('show'))hydrateBackendRecords(true);
      const solved=['optimal','feasible','timeout_with_solution'].includes(runResult.solverStatus)&&Number(runResult.taskCount)>0;
      const pendingIds=runResult.pendingOrderIds||[];
      const total=runResult.batchOrderCount??orderCount;
      rememberBatch(pendingIds.length?{versionId:runResult.scheduleVersionId,orderCount:total,pendingCount:pendingIds.length,pendingIds,owner:window.BZCurrentUser?.id}:null);
      if(loadedBaseline)clearLoadedBaseline({silent:true});
      if(solved){
        sessionStorage.removeItem(selectionKey);
        const scheduledIds=new Set(runResult.scheduledOrderIds||[]);
        if(backendCurrentLockedOrders){
          backendCurrentLockedOrders=backendCurrentLockedOrders.filter(order=>!scheduledIds.has(engineOrderKey(order)));
        }
      }
      stage(1,'done',pendingIds.length?`待处理 ${pendingIds.length} 单`:'工艺路线与排产前置条件已通过',55);
      if(!solved&&!pendingIds.length&&runResult.retainedOrderIds?.length){
        stage(2,'done','本批订单均已在正式计划中',88);
        stage(3,'done','已保留本批正式任务',100);
        window.promiseUI?.notify('本批均为保留任务');
        return;
      }
      stage(2,solved?'done':'error',solved?'设备与时窗分配已完成':'设备与时窗分配未生成',solved?88:100);
      if(solved)stage(3,'done','排产版本已生成',100);
      // 排程结果已由后端保存；页面数据刷新放到后台，不能阻塞按钮反馈。
      // backend-refresh 会同时刷新订单池、风险和排产记录，避免这里重复等待一次完整刷新。
      window.dispatchEvent(new CustomEvent('bz:backend-refresh'));
      if(solved&&!pendingIds.length){
        await hydrateBackendRecords(true);
        const record=records.find(r=>r.backendVersionId===runResult.scheduleVersionId);
        if(engine.classList.contains('show')){
          dismissEngineRun();
          openRecords(record);
        }
      }
      if(solved){
        const adjusted=Number(runResult.adjustedOrderCount||0);
        const reflow=Number(runResult.reflowOrderCount||0);
        const insertion=reflow?`，联排已有订单 ${reflow} 单，其中 ${adjusted} 单有调整`:'';
        window.promiseUI?.notify(`本批 ${total} 单，已安排 ${total-pendingIds.length} 单${pendingIds.length?`，待处理 ${pendingIds.length} 单`:''}${insertion}`);
      }
      if(pendingIds.length||!solved){
        const warnings=new Set((runResult.warnings||[]).map(w=>w.code));
        const conflicts=(runResult.conflicts||[]).filter(c=>!warnings.has(c.code));
        const orderRefs=new Map(rows.map(row=>[row.c_order_id,row]));
        for(const conflict of conflicts){
          if(!conflict.orderId)continue;
          orderRefs.set(conflict.orderId,{...orderRefs.get(conflict.orderId),c_order_id:conflict.orderId,c_order_no:conflict.orderNo||orderRefs.get(conflict.orderId)?.c_order_no});
        }
        readinessItems=conflicts.filter(c=>c.orderId&&(c.configIssues?.some(i=>i.rerunRequired===false)||['ORDER_NOT_FOUND','ORDER_NOT_LOCKED','ORDER_STATE_BLOCKED','MATERIAL_NOT_READY','ORDER_QUANTITY_BELOW_MINIMUM','ROUTE_DATA_MISSING'].includes(c.code)))
          .map(c=>({...c,ready:false,reasonCode:c.code}));
        const runtime=conflicts.filter(c=>!readinessItems.some(item=>item.orderId===c.orderId&&item.code===c.code));
        const issueOrders=[...new Set([...pendingIds,...conflicts.map(c=>c.orderId).filter(Boolean)])];
        tracked=window.BZEngineIssues.track(issueOrders.map(id=>orderRefs.get(id)||{c_order_id:id}),readinessItems,runtime);
        if(solved)return;
        const conflict=conflicts[0]||{};
        const reason=conflict.reason||conflict.message||'存在未满足的工艺、设备或物料约束';
        const order=orderRefs.get(conflict.orderId);
        const ref=order?.c_order_no?`（订单 ${order.c_order_no}）`:'';
        stage(3,'error',`${reason}${ref}`,100);
        notifyRunFailure(`排程未生成：${reason}${ref}`);
      }
    }catch(error){
      if(error.status===409)hydrateCurrentLockedOrders();
      if(error.detail?.code==='CANDIDATE_ORDERS_CHANGED'){
        dismissEngineRun();tracked=true;showChangedCandidate({version:'本次选单'},error.detail);return
      }
      if(error.detail?.code==='SCHEDULE_INPUT_NOT_READY'&&showScheduleInputIssues(error.detail,sourceVersionId)){
        tracked=true;return;
      }
      const message=error.message||'排程执行失败';
      stage(steps.findIndex(step=>step.classList.contains('running')),'error',message,100);
      notifyRunFailure(message);
    }
    finally{
      engineRunning=false;
      refresh();
      close.hidden=!keepFailure;
      if(tracked)dismissEngineRun();
      else {
        runDismissTimer=setTimeout(dismissEngineRun,keepFailure?runFailureNoticeMs:300);
      }
    }
  }
  $('#engineRecords').onclick=()=>openRecords();
  $('#engineOperationLog').onclick=openEngineOperationLog;
  $('#engineEdit').onclick=beginEngineEdit;
  $('#engineCancelEdit').onclick=cancelEngineEdit;
  $('#engineSaveEdit').onclick=saveEngineEdit;
  $('#engineExport').onclick=()=>{const rows=lockedOrders();logEngineSystem('导出列表',`导出当前智能排程订单明细，共 ${rows.length} 条订单`,engineAuditBatch('EXPORT'));window.promiseUI?.notify('排产引擎订单明细已导出')};
  $('#run').onclick=()=>run();
  $('#engineReadinessReview').onclick=showQueueIssues;
  window.BZEngineRunReadyOrders=(ids,sourceVersionId)=>run(ids,sourceVersionId);
  window.addEventListener('bz:engine-readiness-checked',event=>{
    for(const item of event.detail.items)readinessByOrder.set(item.orderId,item);
    refresh();
  });
  $('#engineRunClose').onclick=dismissEngineRun;
  function useCurrentPool({restoreIds=[],silent=false}={}){
    if(restoreIds.length){
      const excluded=engineExcludedOrders();
      for(const id of restoreIds)excluded.delete(id);
      saveEngineExcludedOrders();
    }
    sessionStorage.removeItem(selectionKey);
    rememberBatch(null);
    window.BZEngineIssues.reset();
    clearLoadedBaseline({silent});
    if(engine.classList.contains('show'))hydrateCurrentLockedOrders();
  }
  window.BZEngineUseCurrentPool=ids=>useCurrentPool({restoreIds:ids,silent:true});
  $('#engineReturnCurrent').onclick=()=>useCurrentPool();
  $('#engineRestoreExcluded').onclick=()=>{
    if(lockedOrdersError){hydrateCurrentLockedOrders();return;}
    const excluded=engineExcludedOrders();
    for(const order of candidateLockedOrders())excluded.delete(engineOrderKey(order));
    saveEngineExcludedOrders();
    refresh();
  };
  $('#recordMask').onclick=closeRecords;$('.engine-close').onclick=closeRecords;
  $('#engineOpMask').onclick=closeEngineOperationLog;$('.engine-op-close').onclick=closeEngineOperationLog;
  $('#confirmCancel').onclick=()=>$('#engineConfirm').classList.remove('show');
  $('#confirmOk').onclick=confirmRecordDetails;
  function loadEnginePage(){
    recoverBatch();
    hydrateBackendRecords();
    hydrateCurrentLockedOrders();
  }
  window.addEventListener('bz:page-shown',event=>{
    if(event.detail?.page!=='engine')return;
    loadEnginePage();
  });
  window.addEventListener('bz:backend-refresh',()=>{
    backendRecordsLoadedAt=0;
    if(document.querySelector('#engine.show'))hydrateCurrentLockedOrders();
    if($('#recordDrawer').classList.contains('show'))hydrateBackendRecords();
  });
  window.addEventListener('bz:order-state-changed',()=>{if(engine.classList.contains('show'))hydrateCurrentLockedOrders()});
  window.addEventListener('bz:login-success',()=>{recoverBatch();if(engine.classList.contains('show'))loadEnginePage()});
  window.addEventListener('bz:auth-expired',()=>{rememberBatch(null);++lockedOrdersHydrationSeq;lockedOrdersLoading=false;backendCurrentLockedOrders=null;readinessByOrder.clear();refresh()});
  $('#bzAccountLogout')?.addEventListener('click',()=>{
    sessionStorage.removeItem(excludedOrdersKey);
    excludedOrders.clear();
    excludedOrdersOwner='';
    rememberBatch(null);
    ++lockedOrdersHydrationSeq;
    lockedOrdersLoading=false;
    backendCurrentLockedOrders=null;
    readinessByOrder.clear();
    refresh();
  });
  refresh();renderRecords();
  if(engine.classList.contains('show'))loadEnginePage();
})();
