(()=>{
  const $=(s,r=document)=>r.querySelector(s),$$=(s,r=document)=>[...r.querySelectorAll(s)];
  const esc=v=>String(v??'').replace(/[&<>"']/g,m=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
  const engine=$('#engine');
  if(!engine)return;
  const brand=$('.brand small');if(brand)brand.textContent='智能生产调度系统';

  const virtualLockedOrders=[];
  const scheduleBusinessDate=new Date().toISOString().slice(0,10);
  const baseVersionName=()=>`V${scheduleBusinessDate.replace(/-/g,'').slice(2)}`;
  let records=[];
  let backendRecordsRequest=null,backendRecordsError='',backendRecordsSession=null;
  let backendRecordsLoadedAt=0;
  const recordFreshMs=15000,recordTimeoutMs=5000;
  let selectedRecordBase='',recordBaseKeyword='',recordBaseExpanded=false;
  let engineOpPage=1,engineOpPageSize=20,engineOpKeyword='';
  let detailRecord=null,detailTab='overview',detailView='gantt',runTimer=null,engineRunning=false;
  let pendingRouteFix=null;
  let loadedBaseline=null;
  let backendCurrentLockedOrders=null;
  let lockedOrdersLoading=false,lockedOrdersError=false;
  let lockedOrdersHydrationSeq=0;
  let engineEditMode=false,engineEditSnapshot=null,engineDraftOrder=[],engineDraftUrgent={},engineDragId='';
  function clearEngineExcludedOrders(){engineExcludedOrders.clear()}
  // c_order_no is shared by multiple production lines. Use the backend line
  // id for state changes so removing one line never removes its siblings.
  const engineExcludedOrders=new Set();
  const engineOrderKey=order=>String(order?.orderId||order?.order||'');
  const engineOperationLogs=[];
  let backendRecordsLoaded=false;
  let latestRunVersionId='';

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
      const displayOrder=source.c_order_display_no||source.displayOrder||source.order_display_no||order;
      const quantity=Number(source.qty??source.quantity??source.n_order_quantity??source.n_plan_quantity??0);
      const current=byId.get(id);
      if(current){
        // 输入快照只保存生产行 ID，任务/订单主档才带可读的生产订单号。
        // 后来的丰富数据优先覆盖占位 ID，避免记录只能看到 UUID。
        if(source.c_order_no||source.order_no)current.order=order;
        if(source.c_order_display_no||source.order_display_no)current.displayOrder=displayOrder;
        if(source.c_sales_order_no)current.sales=source.c_sales_order_no,current.displaySales=source.c_sales_order_no;
        if(source.c_customer_name||source.c_customer_id)current.customer=source.c_customer_name||source.c_customer_id;
        if(source.c_product_id)current.product=source.c_product_id;
        if(source.c_specification)current.spec=source.c_specification;
        if(quantity>0)current.qty=quantity;
        if(due){current.due=String(due).slice(5,10);current.dueFull=String(due).slice(0,10)}
        if(source.c_customer_grade_snapshot)current.grade=source.c_customer_grade_snapshot;
        if(source.c_material_ready_status)current.material=source.c_material_ready_status,current.materialComplete=['READY','齐套','已齐套'].includes(String(source.c_material_ready_status));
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
        urgent:(source.urgent==='是'||source.urgent===true||source.b_urgent===true)?'是':'否',material:source.material||source.c_material_ready_status||'—',
        materialComplete:['READY','齐套','已齐套'].includes(String(source.material||source.c_material_ready_status||''))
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
  function scheduleMaterialReady(status){return ['READY','齐套','已齐套'].includes(String(status||'').trim())}
  function materialEligible(order){
    if(order?.materialComplete===true||order?.materialExceptionAuthorized===true)return true;
    if(order?.materialComplete===false)return false;
    const live=window.BZPoolState?.getMaterialDecision?.(order?.order);
    if(live)return !!(live.complete||live.authorized);
    return String(order?.material||'').includes('已齐套');
  }
  function candidateLockedOrders(){
    if(loadedBaseline?.orders?.length)return loadedBaseline.orders.map(order=>({...order}));
    if(Array.isArray(backendCurrentLockedOrders))return backendCurrentLockedOrders.map(order=>({...order}));
    return [];
  }
  function lockedMaterialBlockedOrders(){return candidateLockedOrders().filter(order=>!materialEligible(order)&&!engineExcludedOrders.has(engineOrderKey(order)));}
  function visibleLockedOrders(){return candidateLockedOrders().filter(order=>!engineExcludedOrders.has(engineOrderKey(order)));}
  function lockedOrders(){return candidateLockedOrders().filter(order=>materialEligible(order)&&!engineExcludedOrders.has(engineOrderKey(order)));}
  const engineDisplayOrder=order=>String(order?.displayOrder||order?.order||'—');
  const engineDisplaySales=order=>String(order?.displaySales||order?.sales||'—');
  function orderedLockedOrders(){
    const rows=visibleLockedOrders();
    if(!engineEditMode)return rows;
    const rank=new Map(engineDraftOrder.map((id,i)=>[id,i]));
    return [...rows].sort((a,b)=>(rank.get(a.order)??9999)-(rank.get(b.order)??9999));
  }
  function routeStepsForOrder(order){const model=window.BZProcessModel;const route=model?.routeForOrder?.(order?.order)||model?.routeForProduct?.(order?.product);if(!route)return [];return (route.structure||[]).map(step=>[step,'']);}
  /* 后端排程结果由正式版本接口提供。数据先按原有分组节拍生成“期望时刻”，再统一执行硬约束校正。
     工艺顺序为硬约束：同一工单后工序开始时间不得早于前工序结束时间；
     同一设备任务不得重叠；前置换型占用设备有效班次；自动任务不得进入非班次时间。
     仅向后顺延虚拟任务，不把已经满足约束的任务无故提前，尽量保持原演示节奏。 */
  function rawProcessRows(order,index,sequence=[]){
    const route=routeStepsForOrder(order),seq=Array.isArray(sequence)&&sequence.length?sequence:[order],fmt=min=>`${pad(Math.floor(min/60))}:${pad(min%60)}`;
    const processDayOffset={'分切':0,'印刷':0,'覆膜':0,'烫金':0,'压痕':0,'折页':2,'配页':3,'锁线':4,'打孔':4,'精装装订':5,'活页装配':5,'裱盒':5,'礼盒成型':6,'制袋':5,'穿绳':6};
    const frontDevices=new Set(['FQ-02','YS-01','YS-03','FM-02','HJ-02','YH-01']);
    const qtyOf=o=>Number(String(o?.qty||0).replace(/,/g,''))||10000;
    function setupMinutes(prev,next,process,device){
      if(!prev||!next)return 0;
      const model=window.BZProcessModel?.getChangeover?.({order:prev.order,product:prev.product,process:prev.process||process,device:prev.device||device},{order:next.order,product:next.product,process,device},{code:device});
      return Math.max(0,Number(model?.minutes||0));
    }
    return route.map(([process,device],stage)=>{
      const eligible=seq.filter(candidate=>routeStepsForOrder(candidate).some(([p,d])=>p===process&&d===device));
      let pIndex=eligible.findIndex(candidate=>candidate.order===order.order);if(pIndex<0)pIndex=Math.max(0,index);
      const isFront=frontDevices.has(device),frontGroupSize={分切:2,印刷:2,覆膜:2,烫金:1,压痕:4},groupSize=isFront?(frontGroupSize[process]||2):3,groupStart=Math.floor(pIndex/groupSize)*groupSize,group=eligible.slice(groupStart,groupStart+groupSize);
      const localIndex=Math.max(0,group.findIndex(candidate=>candidate.order===order.order));
      const carryPrev=groupStart===0?[...carryInProcesses].filter(p=>p.device===device).sort((a,b)=>String(b.end).localeCompare(String(a.end)))[0]:null;
      const priorGroupCandidate=groupStart>0?eligible[groupStart-1]:carryPrev;
      const setups=group.map((candidate,i)=>{const prev=i?group[i-1]:priorGroupCandidate;return prev?setupMinutes(prev,candidate,process,device):0});
      const setupTotal=setups.reduce((a,b)=>a+b,0);
      const occupiedMinutes=isFront?590:535;
      const availableProduction=Math.max(group.length*45,occupiedMinutes-setupTotal);
      const rawWeights=group.map(candidate=>Math.max(.55,Math.min(1.45,Math.sqrt(qtyOf(candidate)/22000))));
      const weightTotal=rawWeights.reduce((a,b)=>a+b,0)||1;
      let durations=rawWeights.map(w=>availableProduction*w/weightTotal);
      const minDuration=isFront?82:70;
      if(group.length>1){
        let deficit=0;durations=durations.map(v=>{if(v<minDuration){deficit+=minDuration-v;return minDuration}return v});
        if(deficit>0){const adjustable=durations.map((v,i)=>v>minDuration?i:-1).filter(i=>i>=0),room=adjustable.reduce((sum,i)=>sum+(durations[i]-minDuration),0);if(room>0)adjustable.forEach(i=>durations[i]-=deficit*(durations[i]-minDuration)/room)}
      }
      const productionTotal=durations.reduce((a,b)=>a+b,0)||1;
      if(Math.abs(productionTotal-availableProduction)>.01)durations=durations.map(v=>v*availableProduction/productionTotal);
      let startMinute=8*60;
      for(let i=0;i<localIndex;i++)startMinute+=setups[i]+durations[i];
      startMinute+=setups[localIndex]||0;
      const endMinute=Math.min(18*60,startMinute+(durations[localIndex]||Math.min(availableProduction,180)));
      const processGroup=Math.floor(pIndex/groupSize),baseOffset=processDayOffset[process]??stage,date=new Date(new Date().getFullYear(),new Date().getMonth(),new Date().getDate()+processGroup+baseOffset),day=`${pad(date.getMonth()+1)}-${pad(date.getDate())}`;
      const plannedDate=`${date.getFullYear()}-${day}`;
      const risk=!!(order.dueFull&&plannedDate>order.dueFull);
      return {order:order.order,product:order.product,process,device,start:`${day} ${fmt(Math.round(startMinute))}`,end:`${day} ${fmt(Math.round(endMinute))}`,qty:order.qty,risk};
    });
  }
  const strictScheduleCache={key:'',rows:new Map()};
  const strictBaseUtc=Date.UTC(new Date().getUTCFullYear(),new Date().getUTCMonth(),new Date().getUTCDate());
  function strictAbs(text){const m=String(text||'').match(/^(\d{2})-(\d{2}) (\d{2}):(\d{2})$/);if(!m)return 0;const day=Math.round((Date.UTC(new Date().getUTCFullYear(),+m[1]-1,+m[2])-strictBaseUtc)/86400000);return day*1440+(+m[3])*60+(+m[4])}
  function strictText(abs){const whole=Math.max(0,Math.round(abs)),day=Math.floor(whole/1440),minute=whole-day*1440,d=new Date(strictBaseUtc+day*86400000);return `${pad(d.getUTCMonth()+1)}-${pad(d.getUTCDate())} ${pad(Math.floor(minute/60))}:${pad(minute%60)}`}
  function strictShop(device){return window.BZResultData?.getState?.().devices?.find(d=>String(d.code)===String(device))?.shop||'待配置'}
  function strictMinute(text){const [h,m]=String(text||'00:00').split(':').map(Number);return (h||0)*60+(m||0)}
  function strictWindow(day,device){const d=new Date(strictBaseUtc+day*86400000),date=`${d.getUTCFullYear()}-${pad(d.getUTCMonth()+1)}-${pad(d.getUTCDate())}`,win=window.BZWorkshopCalendar?.get?.(date,strictShop(device))||{};return {available:win.available!==false,start:strictMinute(win.start),end:strictMinute(win.end)}}
  // V1.9.132：基础虚拟排程同样把设备维修/维护/保养作为硬约束。
  // 维护窗内设备产能为 0，任务与前置换型均不得占用；若完整任务块无法避开维护窗，则整体顺延到维护结束后的下一可用连续时段。
  const strictMaintenanceWindows=[];
  window.BZMaintenanceSchedule={events:strictMaintenanceWindows.map(x=>({...x}))};
  function strictMaintenanceIntervals(day,device){
    const d=new Date(strictBaseUtc+day*86400000),key=`${pad(d.getUTCMonth()+1)}-${pad(d.getUTCDate())}`,dayBase=day*1440;
    return strictMaintenanceWindows.filter(x=>x.device===device&&x.date===key).map(x=>({start:dayBase+strictMinute(x.start),end:dayBase+strictMinute(x.end),event:x})).sort((a,b)=>a.start-b.start);
  }
  function strictFitBlock(earliest,minutes,device){
    let cursor=Math.max(0,Number(earliest)||0),need=Math.max(1,Math.ceil(Number(minutes)||1));
    for(let guard=0;guard<180;guard++){
      const day=Math.floor(cursor/1440),win=strictWindow(day,device),dayBase=day*1440;
      if(!win.available||win.end<=win.start){cursor=(day+1)*1440;continue}
      const shiftStart=dayBase+win.start,shiftEnd=dayBase+win.end;
      let start=Math.max(cursor,shiftStart);
      if(start+need>shiftEnd+.0001){cursor=(day+1)*1440;continue}
      const maintenance=strictMaintenanceIntervals(day,device);
      let moved=false;
      for(const block of maintenance){
        if(start<block.end-.0001&&start+need>block.start+.0001){
          start=Math.max(start,block.end);moved=true;break;
        }
      }
      if(moved){
        if(start+need<=shiftEnd+.0001){cursor=start;continue}
        cursor=(day+1)*1440;continue;
      }
      return start;
    }
    return cursor;
  }
  function strictSetupMinutes(prev,next,process,device){if(!prev||!next)return 0;const model=window.BZProcessModel?.getChangeover?.({order:prev.order,product:prev.product,process:prev.process||process,device:prev.device||device},{order:next.order,product:next.product,process,device},{code:device});return Math.max(0,Math.round(Number(model?.minutes||0)))}
  function buildStrictProcessSchedule(sequence=[]){
    const seq=Array.isArray(sequence)&&sequence.length?sequence:[],key=seq.map(o=>`${o.order}:${o.product}:${o.qty}`).join('|');
    if(strictScheduleCache.key===key&&strictScheduleCache.rows.size)return strictScheduleCache.rows;
    const rawByOrder=new Map(seq.map((o,i)=>[o.order,rawProcessRows(o,i,seq)])),rows=new Map(),deviceEnd=new Map(),devicePrev=new Map();
    carryInProcesses.forEach(p=>{const end=strictAbs(p.end),known=deviceEnd.get(p.device);if(known==null||end>known){deviceEnd.set(p.device,end);devicePrev.set(p.device,{order:p.order,product:p.product,process:p.process,device:p.device})}});
    seq.forEach((order,orderIndex)=>{
      const rawRows=rawByOrder.get(order.order)||[],out=[];let predecessorEnd=-1;
      rawRows.forEach((raw,stage)=>{
        const rawStart=strictAbs(raw.start),rawEnd=strictAbs(raw.end),duration=Math.max(1,Math.round(rawEnd-rawStart)),previousDeviceTask=devicePrev.get(raw.device),setup=strictSetupMinutes(previousDeviceTask,{order:order.order,product:order.product,process:raw.process,device:raw.device},raw.process,raw.device),deviceReady=deviceEnd.get(raw.device)??-1;
        const earliest=Math.max(rawStart,predecessorEnd,deviceReady),blockStart=strictFitBlock(earliest,setup+duration,raw.device),start=blockStart,end=blockStart+setup+duration,endDate=strictText(end).slice(0,5),plannedDate=`${new Date().getFullYear()}-${endDate}`,risk=!!(order.dueFull&&plannedDate>order.dueFull);
        const row={...raw,start:strictText(start),end:strictText(end),risk};out.push(row);predecessorEnd=end;deviceEnd.set(raw.device,end);devicePrev.set(raw.device,{order:order.order,product:order.product,process:raw.process,device:raw.device,orderIndex,stage});
      });
      rows.set(order.order,out);
    });
    strictScheduleCache.key=key;strictScheduleCache.rows=rows;return rows;
  }
  function processRows(order,index,sequence=[]){
    const seq=Array.isArray(sequence)&&sequence.length?sequence:[order],map=buildStrictProcessSchedule(seq),rows=map.get(order.order);
    const base=rows?rows.map(r=>({...r})):rawProcessRows(order,index,seq);
    return window.BZOutsourceFlow?.projectRows?window.BZOutsourceFlow.projectRows(order,base,strictFitBlock,strictAbs,strictText):base;
  }
  /* 上一版正式排产遗留任务。V1.9.137 起只把“已开工/已进入 MES 执行链路”的任务视为固定占用；
     尚未开始且未下发 MES 的任务只是下一版排产的输入，不再因为上一版已排好而形成保护顺序。
     这些演示任务仍用于还原前道瓶颈车间的版本承接场景，排产结果页中可参与人工调整与“重算后续”。 */
  const carryInProcesses=[];
  function baselineProcesses(){const d=new Date(),z=n=>String(n).padStart(2,'0'),md=`${z(d.getMonth()+1)}-${z(d.getDate())}`;return carryInProcesses.map(p=>{const started=String(p.start||'').startsWith(md+' ');return {...p,risk:false,carryIn:true,started,frozen:started}})}
  // V1.9.139：前 / 后工序统一显示真实工序名；“是否完成”跟在具体工序名后，不再显示“前序工序已完成 / 后续工序待排”这类抽象状态。
  // 对上一周期承接的前道在制任务，当前工序之前的工序视为已完成；后续工序已进入正式排程，因此直接显示后续工序名，不标“待排”。
  function relationForProcess(row,{carryIn=false}={}){
    const route=routeStepsForOrder(row||{}),raw=String(row?.process||''),sameProcess=(a,b)=>a===b||(a==='印刷'&&String(b).includes('印刷'));
    const idx=route.findIndex(([process,device])=>sameProcess(process,raw)&&(device===row?.device||!row?.device));
    if(idx<0)return {before:'—',after:'—'};
    const prev=idx>0?route[idx-1][0]:'—',next=idx<route.length-1?route[idx+1][0]:'完工';
    return {before:prev==='—'?'—':`${prev}${carryIn?'(已完成)':''}`,after:next};
  }
  // V1.9.132：博众前道车间为瓶颈。除当前版本订单外，现场仍存在上一周期已发布/已完成前序的在制缓冲队列。
  // 演示数据用这些真实“前道在制”填补设备可用空档：只占用空闲产能，不覆盖维护、不与当前任务重叠，且不伪造当前订单的工艺前后关系。
  function frontBottleneckBacklogProcesses(){return []}
  function algorithmPredicted(order,index,sequence){const rows=processRows(order,index,sequence),last=rows[rows.length-1];return last?last.end:''}
  function buildVirtualScheduleRecords(){return []}
  records=[];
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
    if(runBtn){const hasLocked=!!visibleLockedOrders().length;const canRun=!!lockedOrders().length;const reviewOnly=loadedBaseline&&loadedBaseline.type!=='initial';runBtn.disabled=engineRunning||engineEditMode||lockedOrdersLoading||lockedOrdersError||!hasLocked||!!reviewOnly;runBtn.title=reviewOnly?'该版本用于复核。重新排产请加载对应的初始版本':hasLocked&&!canRun?'存在缺料订单，完成齐套或授权放行后才能排产':'';}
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
    const rows=orderedLockedOrders();
    if(records.length===1&&!records[0].backendVersionId&&!records[0].orders.length)records[0].orders=rows.slice(0,2).map(order=>({...order}));
    const summary=$('#engineOrderSummary'),count=$('#engineOrderCount'),returnBtn=$('#engineReturnCurrent');
    const pending=candidateLockedOrders().length,removed=pending-rows.length;
    const blockedMaterial=lockedMaterialBlockedOrders().length;
    const restoreBtn=$('#engineRestoreExcluded');
    if(restoreBtn){
      restoreBtn.classList.toggle('hide',!removed&&!lockedOrdersError);
      restoreBtn.textContent=lockedOrdersError?'重试加载订单':`恢复已移出 ${removed} 单`;
      restoreBtn.disabled=engineRunning||engineEditMode||lockedOrdersLoading;
    }
    const countText=lockedOrdersLoading?'正在同步已锁订单…':lockedOrdersError?'已锁订单加载失败':
      backendCurrentLockedOrders===null?'待排产 — · 可排产 —':`待排产 ${pending} · 可排产 ${lockedOrders().length}`;
    if(summary)summary.textContent=engineEditMode||(!loadedBaseline&&(lockedOrdersLoading||lockedOrdersError))?'':loadedBaseline?`已加载 ${loadedBaseline.sourceVersion} · 订单与顺序按该版本快照恢复${blockedMaterial?` · ${blockedMaterial} 条缺料订单被拦截`:''}`:`当前 ${rows.length} 条订单等待排产${blockedMaterial?` · ${blockedMaterial} 条缺料订单暂不可排产`:''}`;
    if(count)count.textContent=loadedBaseline?`已加载 ${rows.length}`:countText;
    if(returnBtn)returnBtn.classList.toggle('hide',!loadedBaseline);
    $('#engineOrderBody').innerHTML=rows.length?rows.map((o,i)=>{const key=engineOrderKey(o),urgent=engineEditMode?(engineDraftUrgent[o.order]||'否'):(o.urgent||'否'),blocked=!materialEligible(o),displaySales=engineDisplaySales(o),seqCell=engineEditMode&&!blocked?`<span class="engine-seq-edit"><i class="engine-drag-handle" title="按住拖动调整生产顺序">⋮⋮</i><em>${i+1}</em></span>`:`${i+1}`,urgentCell=engineEditMode&&!blocked?`<select class="engine-urgent-edit ${urgent==='是'?'is-urgent':''}" data-order="${esc(o.order)}"><option value="否" ${urgent==='是'?'':'selected'}>否</option><option value="是" ${urgent==='是'?'selected':''}>是</option></select>`:`<span class="urgent-chip ${urgent==='是'?'yes':'no'}">${urgent}</span>`,materialCell=`<span class="engine-material-status ${blocked?'shortage':'ready'}">${blocked?'缺料 · 暂不可排':'已齐套 / 可排产'}</span>`,predict=o.predicted?`<span class="engine-predict ${o.dueFull&&o.predicted.slice(0,10)>o.dueFull?'late':'ontime'}" title="${esc(o.predicted)}">${esc(o.predicted.slice(5))}</span>`:'<span class="engine-predict empty">—</span>';return `<tr data-order="${esc(key)}" class="${blocked?'engine-material-blocked':''} ${engineEditMode&&!blocked?'engine-drag-row':''}" ${engineEditMode&&!blocked?'draggable="true"':''}><td>${seqCell}</td><td tabindex="0"><b>${esc(o.order||'—')}</b></td><td>${esc(displaySales)}</td><td>${esc(o.customer)}</td><td><span class="grade-chip ${esc(o.grade.toLowerCase())}">${esc(o.grade)}</span></td><td>${esc(o.product)}</td><td>${esc(o.spec)}</td><td>${esc(o.qty)}</td><td><b>${esc(o.due)}</b></td><td>${urgentCell}</td><td>${materialCell}</td><td>${predict}</td><td><button class="op engine-remove" data-order="${esc(key)}" ${engineEditMode?'disabled':''}>移出</button></td></tr>`}).join(''):`<tr><td colspan="13" class="engine-empty">${lockedOrdersLoading?'正在读取待排产订单…':lockedOrdersError?'待排产订单读取失败':'暂无待排产订单'}</td></tr>`;
    $$('.engine-urgent-edit').forEach(sel=>sel.onchange=()=>{engineDraftUrgent[sel.dataset.order]=sel.value;sel.classList.toggle('is-urgent',sel.value==='是')});
    if(engineEditMode){$$('#engineOrderBody .engine-drag-row').forEach(row=>{row.ondragstart=e=>{engineDragId=row.dataset.order;row.classList.add('dragging');if(e.dataTransfer){e.dataTransfer.effectAllowed='move';e.dataTransfer.setData('text/plain',engineDragId)}};row.ondragend=()=>{row.classList.remove('dragging');$$('#engineOrderBody .drag-over').forEach(x=>x.classList.remove('drag-over'));engineDragId=''};row.ondragover=e=>{e.preventDefault();if(row.dataset.order!==engineDragId){$$('#engineOrderBody .drag-over').forEach(x=>x.classList.remove('drag-over'));row.classList.add('drag-over')}};row.ondragleave=()=>row.classList.remove('drag-over');row.ondrop=e=>{e.preventDefault();const source=engineDragId||(e.dataTransfer&&e.dataTransfer.getData('text/plain')),target=row.dataset.order;row.classList.remove('drag-over');if(source&&target&&source!==target){moveEngineOrderBefore(source,target);refresh()}}})}
    $$('.engine-remove').forEach(b=>b.onclick=()=>{if(engineEditMode)return;const id=b.dataset.order;if(engineExcludedOrders.has(id))return;const row=candidateLockedOrders().find(order=>engineOrderKey(order)===id),label=engineDisplayOrder(row)||id;engineExcludedOrders.add(id);logEngineOrder(label,'移出工单','参与本次排程','已移出本次排程范围',engineAuditBatch('REMOVE'));refresh();window.promiseUI?.notify(`${label} 已从本次排程范围移出，不影响生产计划池锁定状态`)});
    setEngineEditUi();
  }
  engine.innerHTML=`
    <div class="tools engine-toolbar"><div class="engine-toolbar-primary"><button class="primary" id="run">执行排产引擎</button></div><div class="engine-toolbar-actions"><button class="link" id="engineRecords">▤ 排产记录</button><button class="link" id="engineOperationLog">◴ 操作日志</button><button class="link" id="engineEdit">编辑</button><button class="outline hide" id="engineCancelEdit">取消</button><button class="primary hide" id="engineSaveEdit">保存</button><button class="link" id="engineExport">⇩ 导出列表</button></div></div>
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
          <th id="engineMaterialHeader">物料状态</th>
          <th id="enginePredictionHeader">预测交期</th>
          <th id="engineActionHeader" data-resize-edge="left">操作</th>
        </tr></thead><tbody id="engineOrderBody"></tbody></table></div>
      </section>
    </div>`;

  const overlay=document.createElement('div');overlay.innerHTML=`
    <div class="engine-run-mask" id="engineRunMask"><section class="engine-run-card"><header><i>APS</i><span><b id="engineRunTitle">排产引擎执行中</b><small id="engineRunSub">正在处理全部已锁生产订单，请勿关闭页面</small></span><button type="button" class="outline" id="engineRunClose" hidden>关闭</button></header><div class="engine-run-progress"><i id="engineRunBar"></i></div><ol id="engineRunSteps"><li><i>1</i><span><b>订单与齐套校验</b><small>等待执行</small></span></li><li><i>2</i><span><b>工艺路线展开</b><small>等待执行</small></span></li><li><i>3</i><span><b>设备与时窗分配</b><small>等待执行</small></span></li><li><i>4</i><span><b>结果校验与版本生成</b><small>等待执行</small></span></li></ol></section></div>
    <div class="engine-drawer-mask" id="recordMask"></div><aside class="engine-record-drawer" id="recordDrawer"><header><div><h2>排产记录</h2><p>左侧选择初始版本，右侧展示该批次版本；“加载APS排程”用于列表复核，未采纳版本可“加载预排结果”，采纳后可“加载排产结果”；均可进入结果页查看</p></div><button class="engine-close">×</button></header><div class="engine-drawer-body"><div class="record-summary"><span><small>当前初始版本</small><b id="baseVersion">待生成</b></span><span><small>初始版本数量</small><b id="recordGroupCount">0 个</b></span><span><small>采纳额度</small><b id="adoptQuotaSummary">每个初始版本 1 个</b></span></div><div class="record-browser"><aside class="record-base-panel"><div class="record-base-search"><span>⌕</span><input id="recordBaseSearch" placeholder="搜索订单号 / 初始版本 / 日期 / 操作人" autocomplete="off"></div><div class="record-base-list" id="recordBaseList"></div></aside><section class="record-group-panel"><div class="record-selected-head"><div><small>当前查看</small><b id="recordSelectedBase">—</b><span id="recordSelectedMeta">请选择初始版本</span></div><em id="recordSelectedQuota" class="record-quota free">采纳额度 0/1 可用</em></div><div class="record-table"><table><thead><tr><th>序号</th><th>排产版本</th><th>排产简要</th><th>排产操作时间</th><th>预计完成时间</th><th>操作人</th><th>状态</th><th>功能</th></tr></thead><tbody id="recordBody"></tbody></table></div></section></div></div></aside>
    <div class="engine-drawer-mask" id="engineOpMask"></div><aside class="engine-record-drawer engine-op-drawer" id="engineOpDrawer"><header><div><h2>APS 智能排程 · 操作日志</h2><p>记录加载、排产、采纳、导出、移出工单及订单级调整等关键操作</p></div><button class="engine-op-close">×</button></header><div class="engine-drawer-body"><div class="engine-op-toolbar"><label>⌕<input id="engineOpSearch" placeholder="搜索生产订单 / 调整项 / 操作人 / 批次"></label></div><div class="record-table engine-op-table"><table><thead><tr><th>操作时间</th><th>生产订单</th><th>调整内容</th><th>操作人</th><th>操作批次</th></tr></thead><tbody id="engineOpBody"></tbody></table></div><div class="engine-op-pager" id="engineOpPager"></div></div></aside>
    <div class="engine-drawer-mask detail-mask" id="detailMask"></div><aside class="engine-record-drawer detail-drawer" id="detailDrawer"><header><div><h2 id="detailTitle">排产列表记录</h2><p id="detailSub">完工概览与工序明细</p></div><button class="detail-max" title="最大化">□</button><button class="detail-close">×</button></header><div class="detail-tabs"><button class="on" data-tab="overview">完工概览</button><button data-tab="process">工序明细</button><span></span><button class="view-switch on" data-view="gantt">甘特图</button><button class="view-switch" data-view="list">列表</button></div><div class="engine-drawer-body" id="detailBody"></div><footer><button class="outline detail-close">关闭</button><button class="primary" id="detailAdopt">采纳</button><button class="outline" id="detailCompare">对比</button><button class="outline" id="detailLoad">加载APS排程</button></footer></aside>
    <div class="engine-confirm" id="engineConfirm"><section><h3 id="confirmTitle">加载历史排产版本</h3><p id="confirmText">请选择加载方式。</p><div class="engine-load-summary" id="loadSummary"></div><div><button class="outline" id="confirmCancel">取消</button><button class="primary" id="confirmOk">确认加载</button></div></section></div>
    <div class="engine-route-fix" id="engineRouteFix" aria-hidden="true"><section><header><div><h3>排产前置条件未满足</h3><p id="engineRouteFixSub">请检查工序绑定的设备和标准节拍。</p></div><button type="button" id="engineRouteFixClose" aria-label="关闭">×</button></header><div class="engine-route-fix-body"><div class="engine-route-fix-order" id="engineRouteFixOrder"></div><ul id="engineRouteFixList"></ul><p class="engine-route-fix-note">到设备与能力按工序编码配置设备和节拍，保存后可直接重新执行排产。</p></div><footer><button type="button" class="outline" id="engineRouteFixLater">稍后处理</button><button type="button" class="outline" id="engineRouteFixOpen">打开工艺配置</button><button type="button" class="primary" id="engineRouteFixDevices">打开设备与能力</button></footer></section></div>`;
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
      const orderRows=recordOrders(r),hasTasks=isInitial||recordHasExecutableTasks(r),failed=!isInitial&&(!hasTasks||r.backendVersion?.c_solver_status==='infeasible'||r.backendVersion?.c_schedule_status==='archived');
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
      const adoptBtn=isInitial?'':`<button class="op record-adopt" data-version-id="${esc(r.backendVersionId||r.backendVersion?.c_schedule_version_id||'')}" data-i="${i}" ${(baseHasAdopted||isAdopted||r.adopting||baselineMissing||failed)?'disabled':''}>${adoptLabel}</button>`;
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
        for(const tool of issue.toolIds||[]){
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
    $$('.record-adopt').forEach(b=>b.onclick=e=>{e.stopPropagation();adopt(records[+b.dataset.i])});
    $$('.record-load-aps').forEach(b=>b.onclick=()=>confirmLoad(records[+b.dataset.i],'aps'));
    $$('.record-load-result').forEach(b=>b.onclick=()=>confirmLoad(records[+b.dataset.i],'result'));
  }

  function recordEmptyMessage(){
    if(backendRecordsRequest)return '正在加载排产记录…';
    if(backendRecordsError)return backendRecordsError;
    return backendRecordsLoaded?'暂无排产记录':'—';
  }

  function openRecords(){
    recordBaseExpanded=false;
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
  function parseProcessTime(text){
    const match=String(text||'').match(/^(\d{2})-(\d{2}) (\d{2}):(\d{2})$/);
    if(!match)return null;
    return new Date(new Date().getFullYear(),+match[1]-1,+match[2],+match[3],+match[4],0,0);
  }
  function processDayKey(date){return `${pad(date.getMonth()+1)}-${pad(date.getDate())}`}
  function ganttCalendarDays(processes){
    const times=processes.flatMap(p=>[parseProcessTime(p.start),parseProcessTime(p.end)]).filter(Boolean);
    if(!times.length){const d=new Date();return [`${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`]};
    const start=new Date(Math.min(...times)),end=new Date(Math.max(...times));start.setHours(0,0,0,0);end.setHours(0,0,0,0);
    const days=[];for(let d=new Date(start);d<=end;d.setDate(d.getDate()+1))days.push(processDayKey(d));return days;
  }
  function minuteOf(text){const [h,m]=String(text||'00:00').split(':').map(Number);return h*60+(m||0)}
  function timeText(minutes){const m=Math.max(0,Math.round(minutes));return `${String(Math.floor(m/60)).padStart(2,'0')}:${String(m%60).padStart(2,'0')}`}
  function dayDate(dayKey){return `${new Date().getFullYear()}-${dayKey}`}
  function dayWeek(dayKey){const date=new Date(`${dayDate(dayKey)}T00:00:00`),week=['周日','周一','周二','周三','周四','周五','周六'];return week[date.getDay()]}
  function calendarMeta(dayKey){
    const win=window.BZWorkshopCalendar?.get(dayDate(dayKey),'')||{start:'08:00',end:'18:00'},start=minuteOf(win.start),end=minuteOf(win.end),ticks=[];
    for(let m=start;m<=end;m+=120)ticks.push(m);
    if(!ticks.length||ticks[ticks.length-1]!==end)ticks.push(end);
    return {win,start,end,ticks};
  }
  function taskPosition(task,days){
    const start=parseProcessTime(task.start),end=parseProcessTime(task.end);if(!start||!end)return {left:0,width:0};
    const dayIndex=Math.max(0,days.indexOf(processDayKey(start))),endDayIndex=Math.max(dayIndex,days.indexOf(processDayKey(end)));
    const startMeta=calendarMeta(days[dayIndex]),endMeta=calendarMeta(days[endDayIndex]);
    const startClock=start.getHours()*60+start.getMinutes(),endClock=end.getHours()*60+end.getMinutes();
    const startFraction=Math.min(1,Math.max(0,(startClock-startMeta.start)/Math.max(1,startMeta.end-startMeta.start)));
    const endFraction=Math.min(1,Math.max(0,(endClock-endMeta.start)/Math.max(1,endMeta.end-endMeta.start)));
    const startUnit=dayIndex+startFraction,endUnit=endDayIndex+endFraction;
    return {left:startUnit/days.length*100,width:Math.max(.6,(endUnit-startUnit)/days.length*100)};
  }
  function deviceConflicts(processes){
    const conflicts=new Set();
    [...new Set(processes.map(p=>p.device))].forEach(device=>{
      const list=processes.filter(p=>p.device===device).map(p=>({p,start:parseProcessTime(p.start),end:parseProcessTime(p.end)})).filter(x=>x.start&&x.end).sort((a,b)=>a.start-b.start);
      for(let i=1;i<list.length;i++)if(list[i].start<list[i-1].end){conflicts.add(list[i].p);conflicts.add(list[i-1].p)}
    });
    return conflicts;
  }
  function miniTimeScale(dayKey){const meta=calendarMeta(dayKey),span=Math.max(1,meta.end-meta.start);return `<em class="mini-time-scale">${meta.ticks.map((minute,index)=>{const pct=(minute-meta.start)/span*100,edge=index===0?'edge-start':index===meta.ticks.length-1?'edge-end':'';return `<i class="${edge}" style="left:${pct}%"><span>${timeText(minute)}</span></i>`}).join('')}</em>`}
  function miniCalendarGrid(days){const parts=[];for(let i=0;i<=days.length;i++)parts.push(`<i class="mini-day-line" style="left:${i/days.length*100}%"></i>`);days.forEach((dayKey,dayIndex)=>{const meta=calendarMeta(dayKey),span=Math.max(1,meta.end-meta.start);meta.ticks.slice(1,-1).forEach(minute=>{const pct=(dayIndex+(minute-meta.start)/span)/days.length*100;parts.push(`<i class="mini-time-line" style="left:${pct}%"></i>`)})});return `<span class="mini-calendar-grid">${parts.join('')}</span>`}
  function ganttHtml(processes){
    const groups=[...new Set(processes.map(p=>p.device))],days=ganttCalendarDays(processes),conflicts=deviceConflicts(processes),dayWidth=420,minWidth=145+days.length*dayWidth;
    const warning=conflicts.size?`<div class="mini-conflict-warning"><b>设备时窗冲突</b><span>检测到 ${conflicts.size} 条任务存在同设备时间重叠，请返回排程结果修正；冲突任务已用红色描边标出。</span></div>`:'';
    return `<div class="detail-metrics"><span><small>计划订单</small><b>${detailRecord.orders.length}</b></span><span><small>工序任务</small><b>${processes.length}</b></span><span><small>按期完成率</small><b>${detailRecord.onTime}</b></span><span><small>设备平均负荷</small><b>${detailRecord.load}</b></span><span><small>换模次数</small><b>${detailRecord.switches}</b></span></div>${warning}<div class="mini-gantt" style="min-width:${Math.min(minWidth,900)}px"><div class="mini-gantt-head" style="grid-template-columns:145px repeat(${days.length},${dayWidth}px);min-width:${minWidth}px"><span class="mini-device-head"><b>设备 / 日期</b><small>日期 / 时间刻度</small></span>${days.map(d=>`<span class="mini-day-head"><b><span>${new Date().getFullYear()}-${d}</span><em>${dayWeek(d)}</em></b>${miniTimeScale(d)}</span>`).join('')}</div>${groups.map(g=>{const deviceTasks=processes.filter(p=>p.device===g).sort((a,b)=>parseProcessTime(a.blocked&&a.blockedVisualStart||a.start)-parseProcessTime(b.blocked&&b.blockedVisualStart||b.start));return `<div class="mini-gantt-row" style="grid-template-columns:145px ${days.length*dayWidth}px;min-width:${minWidth}px"><span><b>${g}</b><small>${deviceTasks[0]?.process||''}</small></span><div class="mini-track">${miniCalendarGrid(days)}${deviceTasks.map(p=>{const visualStart=p.blocked&&p.blockedVisualStart?p.blockedVisualStart:p.start,visualEnd=p.blocked&&p.blockedVisualEnd?p.blockedVisualEnd:p.end,pos=taskPosition({...p,start:visualStart,end:visualEnd},days);return `<i class="${p.risk?'risk ':''}${p.mode==='委外'?'external ':''}${p.blocked?'blocked ':''}${conflicts.has(p)?'conflict':''}" style="left:${pos.left}%;width:${pos.width}%" title="${esc(p.order)} · ${esc(p.process)}${p.mode==='委外'?' · 委外':''}${p.blocked?' · '+esc(p.blockedReason||'等待前序完成'):''} · ${esc(p.blocked?`待回厂（${visualStart}—${visualEnd}）`:`${p.start}—${p.end}`)}"><b>${esc(p.order)}</b><small>${esc(p.process)}${p.mode==='委外'?' · 委外':''}${p.blocked?' · 待回厂':''} · ${esc(visualStart.slice(6))}-${esc(visualEnd.slice(6))}</small></i>`}).join('')}</div></div>`}).join('')}</div>`
  }
  function listHtml(processes){if(detailTab==='overview')return `<div class="detail-metrics"><span><small>计划订单</small><b>${detailRecord.orders.length}</b></span><span><small>综合评分</small><b>${detailRecord.score}</b></span><span><small>按期完成率</small><b>${detailRecord.onTime}</b></span><span><small>设备平均负荷</small><b>${detailRecord.load}</b></span><span><small>换模次数</small><b>${detailRecord.switches}</b></span></div><table class="detail-list"><thead><tr><th>序号</th><th>生产订单</th><th>产品</th><th>客户</th><th>数量</th><th>客户交期</th><th>预测交期</th></tr></thead><tbody>${detailRecord.orders.map((o,i)=>`<tr><td>${i+1}</td><td><b>${o.order}</b></td><td>${o.product}</td><td>${o.customer}</td><td>${o.qty}</td><td>${o.due}</td><td class="${o.predicted?.slice(0,10)>o.dueFull?'redtext':''}">${o.predicted?.slice(5)||'—'}</td></tr>`).join('')}</tbody></table>`;return `<div class="process-filter"><select><option>全部工序</option>${[...new Set(processes.map(p=>p.process))].map(p=>`<option>${p}</option>`).join('')}</select><select><option>全部设备</option>${[...new Set(processes.map(p=>p.device))].map(p=>`<option>${p}</option>`).join('')}</select><input placeholder="输入生产订单号"></div><table class="detail-list"><thead><tr><th>工序完工时间段</th><th>工序</th><th>工序数量</th><th>设备</th><th>关联生产订单</th><th>状态</th></tr></thead><tbody>${processes.map(p=>`<tr><td>${p.start}—${p.end}</td><td><b>${p.process}</b></td><td>${p.qty}</td><td>${p.device}</td><td>${p.order}</td><td><span class="tag ${p.risk?'warn':'ok'}">${p.risk?'交期风险':'可行'}</span></td></tr>`).join('')}</tbody></table>`}
  function renderDetail(){const planned=[...baselineProcesses(),...detailRecord.orders.flatMap((o,i)=>processRows(o,i,detailRecord.orders))],processes=[...planned,...frontBottleneckBacklogProcesses(planned)];$('#detailTitle').textContent=`${detailRecord.version} · 排产列表记录`;$('#detailSub').textContent=`初始版本 ${detailRecord.base} · ${detailRecord.summary}`;if($('#detailAdopt'))$('#detailAdopt').classList.toggle('hide',detailRecord.type==='initial');if($('#detailLoad')){$('#detailLoad').disabled=false;$('#detailLoad').title='加载该版本到APS智能排程，以列表形式复核'}$('#detailBody').innerHTML=detailView==='gantt'?ganttHtml(processes):listHtml(processes);$$('.detail-tabs [data-tab]').forEach(b=>b.classList.toggle('on',b.dataset.tab===detailTab));$$('.view-switch').forEach(b=>b.classList.toggle('on',b.dataset.view===detailView))}
  function openDetail(record){detailRecord=record;detailTab='overview';detailView='gantt';renderDetail();$('#detailMask').classList.add('show');$('#detailDrawer').classList.add('show')}
  function closeDetail(){$('#detailMask').classList.remove('show');$('#detailDrawer').classList.remove('show')}
  async function adopt(record){
    if(!record||record.type==='initial'){window.promiseUI?.notify('初始版本不支持采纳');return}
    const isRollingCandidate=record.backendVersion?.c_schedule_version_type==='rolling'||String(record.version||'').startsWith('ROLL-');
    const adoptedSibling=records.find(r=>r!==record&&r.type!=='initial'&&r.base===record.base&&r.everAdopted);
    if(adoptedSibling&&!isRollingCandidate){window.promiseUI?.notify(`初始版本 ${record.base} 的采纳额度已使用：${adoptedSibling.version}。每个初始版本仅允许采纳 1 个排产版本`);return}
    const versionId=record.backendVersionId||record.backendVersion?.c_schedule_version_id;
    if(!versionId){window.promiseUI?.notify('该排产版本没有后端版本编号，不能采纳');return}
    if(record.adopting)return;
    record.adopting=true;renderRecords();
    const expectedVersion=Number(record.backendVersion?.n_expected_version||1);
    try{
      await window.BZApi.request(`/aps/schedule-versions/${encodeURIComponent(versionId)}/adopt`,{method:'POST',body:JSON.stringify({expected_version:expectedVersion})});
    }catch(error){window.promiseUI?.notify(error.message||'排产版本采纳失败');return}
    finally{record.adopting=false;renderRecords()}
    records.filter(r=>r!==record&&r.type!=='initial'&&r.base===record.base).forEach(r=>{if(r.status==='待采纳')r.status='历史版本'});
    record.status='已采纳';record.everAdopted=true;
    if(record.backendVersion)record.backendVersion.c_schedule_status='formal';
    logEngineSystem('采纳排产版本',`${isRollingCandidate?'滚动版本':'初始版本'} ${record.version} 切换为正式排产版本`,engineAuditBatch('ADOPT'));
    renderRecords();if(detailRecord===record)renderDetail();
    hydrateBackendRecords(true);
    window.dispatchEvent(new CustomEvent('bz:accepted-version-changed',{detail:{version:record.version}}));
    window.dispatchEvent(new CustomEvent('bz:backend-refresh'));
    window.promiseUI?.notify(`已采纳 ${record.version}，已生成正式排产版本`);
  }
  let pendingLoadMode='aps';
  function confirmLoad(record,mode='aps'){
    if(!record)return;
    if(mode==='result'&&record.type==='initial'){window.promiseUI?.notify('初始版本没有排产结果');return}
    pendingLoadMode=mode;detailRecord=record;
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
      window.promiseUI?.notify('该排产版本没有可恢复的订单快照，请刷新排产记录后重试');
      return;
    }
    loadedBaseline={...record,sourceVersion:record.version,orders:orders.map(o=>({...o}))};
    clearEngineExcludedOrders();
    engineEditMode=false;engineEditSnapshot=null;engineDraftOrder=[];engineDraftUrgent={};
    logEngineSystem('加载到APS排程',`加载 ${record.type==='initial'?'初始版本':'排产版本'} ${record.version} 到 APS 智能排程，恢复 ${loadedBaseline.orders.length} 条订单用于列表复核${record.type==='initial'?'与重新排产':'排产结论'}`,engineAuditBatch('LOADAPS'));
    setEngineEditUi();refresh();renderRecords();closeRecords();
    window.promiseUI?.notify(`已加载 ${record.version} 到 APS 智能排程：${loadedBaseline.orders.length} 条订单已恢复`);
  }
  function resultSnapshot(record){
    const baseDate=new Date();baseDate.setHours(0,0,0,0);
    const workshopOfDevice=strictShop;
    const toPoint=(text,device)=>{const m=String(text||'').match(/^(\d{2})-(\d{2}) (\d{2}):(\d{2})$/);if(!m)return 0;const d=new Date(new Date().getFullYear(),+m[1]-1,+m[2]),dayOffset=Math.round((d-baseDate)/86400000),date=`${new Date().getFullYear()}-${m[1]}-${m[2]}`,shop=workshopOfDevice(device),win=window.BZWorkshopCalendar?.get(date,shop)||{start:'08:00',end:'18:00'},startMinute=minuteOf(win.start),endMinute=minuteOf(win.end),mins=(+m[3])*60+(+m[4]),span=Math.max(1,endMinute-startMinute),fraction=Math.max(0,Math.min(.999,(mins-startMinute)/span));return Math.max(0,dayOffset+fraction)};
    const tasks=[];
    const carryRows=baselineProcesses(),currentRows=(record.orders||[]).flatMap((order,index)=>processRows(order,index,record.orders||[]).map((p,stage,rows)=>({...p,_orderMeta:order,_stage:stage,_rowCount:rows.length}))),fillerRows=frontBottleneckBacklogProcesses([...carryRows,...currentRows]);
    carryRows.forEach(p=>{const start=toPoint(p.start,p.device),end=toPoint(p.end,p.device),rel=relationForProcess(p,{carryIn:true});tasks.push({device:p.device,start,len:Math.max(.01,end-start),order:p.order,product:p.product,process:p.process,qty:Number(String(p.qty).replace(/,/g,''))||0,tone:p.started?'started':'normal',before:rel.before,after:rel.after,sales:p.sales,customer:p.customer,due:p.dueFull,carryIn:true,backlogFill:!!p.backlogFill,skipChangeover:!!p.backlogFill})});
    currentRows.forEach(p=>{const rows=currentRows.filter(x=>x.order===p.order).sort((a,b)=>a._stage-b._stage),prev=rows[p._stage-1],next=rows[p._stage+1],blocked=!!p.blocked,visualStartText=blocked?(p.blockedVisualStart||''):p.start,visualEndText=blocked?(p.blockedVisualEnd||''):p.end,start=toPoint(visualStartText,p.device),end=toPoint(visualEndText,p.device),now=new Date(),prevDone=prev&&prev.end&&prev.end!=='—'&&new Date(`${new Date().getFullYear()}-${prev.end.replace(' ','T')}:00`)<=now;tasks.push({device:p.device,start,len:Math.max(.01,end-start),order:p.order,product:p.product,process:p.process,qty:Number(String(p.qty).replace(/,/g,''))||0,selfQty:Number(p.selfQty||0),outsourceQty:Number(p.outsourceQty||0),outsourceTaskId:p.outsourceTaskId||'',tone:p.risk?'risk':'normal',mode:p.mode||'自制',supplier:p.supplier||'',blocked,blockedReason:p.blockedReason||'',blockedVisualStart:blocked?visualStartText:'',blockedVisualEnd:blocked?visualEndText:'',before:prev?`${prev.process}${prevDone?'(已完成)':''}`:'—',after:next?.process||'完工'})});
    fillerRows.forEach(p=>{const start=toPoint(p.start,p.device),end=toPoint(p.end,p.device),rel=relationForProcess(p,{carryIn:true});tasks.push({device:p.device,start,len:Math.max(.01,end-start),order:p.order,product:p.product,process:p.process,qty:Number(String(p.qty).replace(/,/g,''))||0,tone:'normal',before:rel.before,after:rel.after,sales:p.sales,customer:p.customer,due:p.dueFull,carryIn:true,backlogFill:true,skipChangeover:true})});
    const carryOrders=[...new Map([...carryRows,...fillerRows].map(p=>[p.order,{order:p.order,sales:p.sales,customer:p.customer,product:p.product,dueFull:p.dueFull,due:p.dueFull}])).values()];
    return {version:record.version,base:record.base,time:record.time,operator:record.operator,orders:[...(record.orders||[]).map(o=>({...o})),...carryOrders],tasks};
  }
  window.BZEngineScheduleData={
    getCurrentAcceptedSnapshot:()=>{
      const record=records.find(r=>r.status==='已采纳')||records.find(r=>r.everAdopted);
      return record?resultSnapshot(record):null;
    }
  };
  function loadToResult(record){
    if(!record||record.type==='initial'){window.promiseUI?.notify('初始版本没有排产结果');return}
    if(!recordHasExecutableTasks(record)){window.promiseUI?.notify('该排产版本没有可展示的预排任务，请重新执行排产');return}
    const adopted=recordWasAdopted(record),label=adopted?'排产结果':'预排结果';
    const viewMode=adopted?'historical':'preview';
    const result=window.BZResultData;
    if(!result){window.promiseUI?.notify('排产结果页面尚未就绪，请刷新后重试');return}
    const loaded=record.backendVersionId
      ?result.loadBackendSnapshot?.(record.tasks||[],record.backendVersion,record.resources||[],record.orders||[])
      :result.loadHistoricalSnapshot?.({...resultSnapshot(record),viewMode});
    if(!loaded)return;
    logEngineSystem(`加载${label}`,`加载版本 ${record.version} 到结果页，只读查看${label}`,engineAuditBatch('LOADRESULT'));
    renderRecords();closeRecords();
    document.querySelector('[data-page="result"]')?.click();
    window.promiseUI?.notify(`已加载 ${record.version} 的${label}，可查看列表和甘特图`);
  }
  function clearLoadedBaseline(){
    if(!loadedBaseline)return;
    const source=loadedBaseline.sourceVersion||loadedBaseline.version||'历史版本';
    loadedBaseline=null;clearEngineExcludedOrders();engineEditMode=false;engineEditSnapshot=null;engineDraftOrder=[];engineDraftUrgent={};logEngineSystem('返回当前待排产',`退出已加载版本 ${source}，恢复生产计划池当前已锁待排产订单`,engineAuditBatch('RETURN'));setEngineEditUi();refresh();renderRecords();window.promiseUI?.notify('已返回生产计划池当前已锁待排产订单');
  }
  async function compareVersions(){
    if(!window.BZApi){window.promiseUI?.notify('后端接口未连接');return}
    try{
      const versions=await window.BZApi.versions(), items=(versions.items||[]).slice(0,2);
      if(items.length<2){window.promiseUI?.notify('暂无两个排产版本可对比');return}
      const data=await window.BZApi.request('/aps/schedule-versions/compare',{method:'POST',body:JSON.stringify({versionIds:items.map(x=>x.c_schedule_version_id)})});
      const rows=data.items||[]; let modal=$('#engineCompareModal');
      if(!modal){modal=document.createElement('div');modal.id='engineCompareModal';modal.className='engine-compare-modal';document.body.appendChild(modal)}
      const cell=(r,key)=>r?.[key]??'—';
      modal.innerHTML=`<section><header><div><h2>排产版本对比</h2><p>数据来自后端排产版本与任务快照</p></div><button>×</button></header><div class="compare-grid"><article><small>对比维度</small><b>任务数</b><b>延期任务</b><b>最新完工</b><b>版本状态</b></article>${rows.slice(0,2).map(r=>`<article class="candidate"><small>${esc(r.c_schedule_version_no||r.c_schedule_version_id)}</small><b>${cell(r,'task_count')}</b><b>${cell(r,'late_count')}</b><b>${cell(r,'latest_end')||'—'}</b><b>${esc(r.c_schedule_status||'—')}</b></article>`).join('')}</div><p class="compare-note">指标由后端实时计算，未加载到的数据以“—”显示。</p><footer><button class="outline compare-close">关闭</button></footer></section>`;
      modal.classList.add('show'); $('header>button',modal).onclick=$('.compare-close',modal).onclick=()=>modal.classList.remove('show');
    }catch(error){window.promiseUI?.notify(error.message||'版本对比加载失败')}
  }
  function ensureInitialVersion(rows){
    const base=loadedBaseline?.base||baseVersionName();
    let initial=records.find(r=>r.type==='initial'&&r.version===base);
    if(initial)return initial;
    const snapshotRows=rows.map((o,i)=>({...o,seq:i+1,predicted:''}));
    initial={type:'initial',base,version:base,time:new Date().toISOString(),operator:window.BZCurrentUser?.displayName||'—',status:'初始版本',summary:`${snapshotRows.length}单 · 执行排产前快照`,orders:snapshotRows,score:'—',onTime:'—',switches:'—',load:'—'};
    records.unshift(initial);renderRecords();return initial;
  }
  function nextScheduleVersion(base){
    const count=records.filter(r=>r.type!=='initial'&&r.base===base).length+1;
    return `${base}-${String(count).padStart(2,'0')}`;
  }
  function logEngineRun(rows,version){
    logEngineSystem('执行排产引擎',`执行排产引擎，生成排产版本 ${version}，本次共排产 ${rows.length} 单`,`SCH-${version}`);
  }
  function fetchPendingLockedOrders(includePreviewed=false){
    const filters={lock_status:'locked',stage_status:includePreviewed?'locked':'engine_pending'};
    return window.BZApi.allOrders
      ?window.BZApi.allOrders(filters)
      :window.BZApi.orders({...filters,page:1,page_size:100});
  }
  async function hydrateCurrentLockedOrders(){
    const hasSession=()=>!!(window.localStorage.getItem('bz.accessToken')||window.sessionStorage.getItem('bz.accessToken'));
    if(!window.BZApi||!hasSession()||loadedBaseline)return;
    const requestSeq=++lockedOrdersHydrationSeq;
    lockedOrdersLoading=true;
    lockedOrdersError=false;
    refresh();
    try{
      const result=await fetchPendingLockedOrders();
      if(requestSeq!==lockedOrdersHydrationSeq)return;
      backendCurrentLockedOrders=(result.items||[]).map(row=>{
        const due=row.d_customer_due_time||'';
        return {order:row.c_order_no||row.c_order_id,orderId:String(row.c_order_id||row.c_order_no||''),expectedVersion:Number(row.n_expected_version||1),displayOrder:row.c_order_display_no||row.c_order_no||row.c_order_id,sales:row.c_sales_order_no||'—',displaySales:row.c_sales_order_no||'—',customer:row.c_customer_id||'—',grade:row.c_customer_grade_snapshot||'—',product:row.c_product_id||'—',spec:row.c_specification||'—',qty:Number(row.n_order_quantity||0),due:due?String(due).slice(5,10):'—',dueFull:due?String(due).slice(0,10):'',urgent:row.b_urgent?'是':'否',material:row.c_material_ready_status||'—',materialComplete:scheduleMaterialReady(row.c_material_ready_status)};
      });
      const pendingIds=new Set(backendCurrentLockedOrders.map(engineOrderKey));
      for(const id of engineExcludedOrders){if(!pendingIds.has(id))engineExcludedOrders.delete(id);}
    }catch(error){
      if(requestSeq!==lockedOrdersHydrationSeq)return;
      lockedOrdersError=true;
      console.warn('[APS] locked orders hydration failed',error);
    }finally{
      if(requestSeq===lockedOrdersHydrationSeq){
        lockedOrdersLoading=false;
        refresh();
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
    const request=window.BZApi.request('/aps/schedule-versions?limit=30',{priority:'high',signal:controller.signal}).then(result=>{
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
            inputOrders,score:'—',onTime:'—',switches:'—',load:'—'});
        }
        return {backendVersionId:id,backendVersion:version,version:number,base,time,operator,
          expectedCompletionTime:version.d_expected_completion_time,
          status:status==='formal'?'已采纳':status==='candidate'?'待采纳':'历史版本',
          everAdopted:status==='formal'||!!version.d_adopted_time,type:'backend',
          summary:`${orderCount} 单 · ${taskCount} 个任务`,orders,inputOrders,taskCount,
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
        ?window.BZApi.request(`/aps/schedule-versions/${encodeURIComponent(record.backendVersionId)}/tasks`)
        :{items:[]},
      mode==='result'?window.BZApi.request('/aps/resources'):{items:[]},
    ]);
    const tasks=result.items||[];
    if(record.backendVersionId&&!tasks.length)throw new Error('该排产版本暂无可加载任务，请刷新排产记录');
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
    const inputRows=inputOrders.map(input=>({...input,...(orderMap.get(orderSnapshotId(input))||{})}));
    return {...record,tasks,orders:orderSnapshotFromTasks(taskRows,inputRows),resources:resources.items||[]};
  }

  async function confirmRecordDetails(){
    const record=detailRecord,mode=pendingLoadMode,dialog=$('#engineConfirm'),button=$('#confirmOk');
    if(!record||button.disabled)return;
    button.disabled=true;
    button.textContent='正在加载…';
    try{
      const loaded=await fetchRecordDetails(record,mode);
      if(!dialog.classList.contains('show')||detailRecord!==record||pendingLoadMode!==mode)return;
      dialog.classList.remove('show');
      closeDetail();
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
  function closeRouteFix(){
    const modal=$('#engineRouteFix');
    modal?.classList.remove('show');
    modal?.setAttribute('aria-hidden','true');
    pendingRouteFix=null;
  }
  function showRouteFix(blocked){
    const first=blocked?.[0];
    if(!first){return}
    const missing=Array.isArray(first.missingProcesses)?first.missingProcesses:[];
    pendingRouteFix={
      orderId:first.orderId||'',orderNo:first.orderNo||first.orderId||'',
      routeId:first.routeId||'',routeCode:first.routeCode||'',variantCode:first.routeVariant||'',
      processCode:missing[0]?.processCode||'',processName:missing[0]?.processName||''
    };
    const order=$('#engineRouteFixOrder'),list=$('#engineRouteFixList'),sub=$('#engineRouteFixSub');
    if(order)order.textContent=`订单：${first.orderNo||first.orderId||'—'} · 路线：${first.routeCode||'未返回路线编码'}`;
    if(sub)sub.textContent=blocked.length>1?`共 ${blocked.length} 条订单需要维护工艺或设备配置，先处理第一条。`:(first.reason||'请检查该工序的设备能力和节拍。');
    if(list)list.innerHTML=missing.length?missing.map(row=>`<li><b>${esc(row.processName||row.processCode||'未命名工序')}</b><span>${esc(row.processCode||'无工序编码')}</span></li>`).join(''):'<li><b>工艺路线数据不完整</b><span>请检查路线结构和工序主数据</span></li>';
    const modal=$('#engineRouteFix');
    modal?.classList.add('show');
    modal?.setAttribute('aria-hidden','false');
  }
  async function openRouteFix(){
    const target=pendingRouteFix;
    closeRouteFix();
    document.querySelector('[data-page="process"]')?.click();
    // Allow the page-shown handler to finish switching the main view before
    // opening the route workbench and selecting the missing operation.
    await new Promise(resolve=>setTimeout(resolve,0));
    const opened=await window.BZProcessModel?.openRouteAtStep?.(
      target?.routeCode||target?.routeId,target?.variantCode,
      target?.processCode,target?.processName,target?.orderId||target?.orderNo
    );
    if(!opened)window.promiseUI?.notify('未能定位对应工艺路线，请在产品排产工艺页搜索订单号');
  }
  const runFailureNoticeMs=5000;
  let runDismissTimer;
  function dismissEngineRun(){
    clearTimeout(runDismissTimer);
    $('#engineRunMask')?.classList.remove('show');
  }
  const notifyRunFailure=message=>window.promiseUI?.notify(message,runFailureNoticeMs);
  async function run(){
    if(engineEditMode){notifyRunFailure('请先保存或取消当前编辑，再执行排产引擎');return}
    if(engineRunning||(loadedBaseline&&loadedBaseline.type!=='initial'))return;
    if(!window.BZApi){notifyRunFailure('后端接口未连接，无法执行排产');return}
    clearTimeout(runDismissTimer);
    engineRunning=true;
    refresh();
    const mask=$('#engineRunMask'),bar=$('#engineRunBar'),steps=$$('#engineRunSteps li');
    const close=$('#engineRunClose');
    const title=$('#engineRunTitle'),sub=$('#engineRunSub');
    let keepFailure=false;
    close.hidden=true;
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
    try{
      // 排产只处理已锁定订单；拉取全部 1700+ 订单会触发多页实时齐套计算，
      // 让按钮在无关订单上等待十几秒。限定 lock_status 后仍保留完整齐套校验。
      const replanIds=loadedBaseline?new Set(loadedBaseline.orders.map(engineOrderKey)):null;
      const result=await fetchPendingLockedOrders(!!replanIds);
      // The visible APS list may have orders explicitly removed for this run.
      // Reuse that same exclusion set when building the backend request; otherwise
      // a removed order is silently sent back to /schedule-runs from the fresh
      // order query and the page result differs from the submitted plan.
      const pending=(result.items||[]).filter(row=>!replanIds||replanIds.has(String(row.c_order_id||row.c_order_no||'')));
      const rows=pending.filter(row=>!engineExcludedOrders.has(String(row.c_order_id||row.c_order_no||'')));
      // Only explicitly verified material-ready orders may enter the engine.
      // UNKNOWN must remain in the pool; sending it together with a READY
      // order makes one stale test order block the whole simulation run.
      const eligible=rows.filter(x=>scheduleMaterialReady(x.c_material_ready_status));
      const removed=pending.length-rows.length,shortage=rows.length-eligible.length;
      const counts=[`待排产 ${pending.length} 单`,`本次校验 ${eligible.length} 单`];
      if(removed)counts.push(`已移出 ${removed} 单`);
      if(shortage)counts.push(`未齐套 ${shortage} 单`);
      stage(0,'done',counts.join(' · '),28);
      if(!eligible.length){
        const message=shortage?'当前订单均未齐套':removed?'本次订单已全部移出，可在列表恢复':'暂无已锁待排产订单';
        stage(1,'error',message,100);notifyRunFailure(message);return;
      }
      stage(1,'running',`正在校验 ${eligible.length} 条订单的工艺路线…`,42);
      if(window.BZApi.scheduleReadiness){
        const readiness=await window.BZApi.scheduleReadiness(eligible.map(x=>x.c_order_id));
        const blocked=(readiness.items||[]).filter(item=>!item.ready);
        if(blocked.length){
          const first=blocked[0],detail=first.reason||'工艺路线或排产前置条件未满足';
          stage(1,'error',`校验未通过：${detail}`,100);
          if(['ROUTE_DURATION_MISSING','RESOURCE_CAPABILITY_MISMATCH'].includes(first.reasonCode)){
            keepFailure=false;
            showRouteFix(blocked);
          }else notifyRunFailure(`排产未生成：${detail}${first.orderNo?`（订单 ${first.orderNo}）`:''}`);
          return;
        }
      }
      stage(1,'done','工艺路线与排产前置条件已通过',55);
      stage(2,'running','正在执行设备与时窗分配…',68);
      const runResult=await window.BZApi.schedule(eligible.map(x=>x.c_order_id),undefined,{pendingOnly:!replanIds});
      latestRunVersionId=runResult.scheduleVersionId||'';
      if($('#recordDrawer').classList.contains('show'))hydrateBackendRecords(true);
      const solved=['optimal','feasible','timeout_with_solution'].includes(runResult.solverStatus)&&Number(runResult.taskCount)>0;
      if(solved){
        const scheduledIds=new Set(runResult.scheduledOrderIds||[]);
        if(backendCurrentLockedOrders){
          backendCurrentLockedOrders=backendCurrentLockedOrders.filter(order=>!scheduledIds.has(engineOrderKey(order)));
        }
        if(loadedBaseline)clearLoadedBaseline();
        clearEngineExcludedOrders();
      }
      stage(2,solved?'done':'error',solved?'设备与时窗分配已完成':'设备与时窗分配未生成',solved?88:100);
      if(solved)stage(3,'done','排产版本已生成',100);
      // 排程结果已由后端保存；页面数据刷新放到后台，不能阻塞按钮反馈。
      // backend-refresh 会同时刷新订单池、风险和排产记录，避免这里重复等待一次完整刷新。
      window.dispatchEvent(new CustomEvent('bz:backend-refresh'));
      if(solved)window.promiseUI?.notify(`排程完成：${runResult.taskCount||0} 个任务，${runResult.solverStatus||'已保存到数据库'}`);
      else {
        const conflict=runResult.conflicts?.[0]||{};
        const reason=conflict.reason||conflict.message||'存在未满足的工艺、设备、工装或物料约束';
        const order=eligible.find(item=>String(item.c_order_id)===String(conflict.orderId));
        const ref=order?.c_order_no?`（订单 ${order.c_order_no}）`:'';
        stage(3,'error',`${reason}${ref}`,100);
        notifyRunFailure(`排程未生成：${reason}${ref}`);
      }
    }catch(error){
      if(error.status===409)hydrateCurrentLockedOrders();
      const message=error.message||'排程执行失败';
      stage(steps.findIndex(step=>step.classList.contains('running')),'error',message,100);
      notifyRunFailure(message);
    }
    finally{
      engineRunning=false;
      refresh();
      close.hidden=!keepFailure;
      runDismissTimer=setTimeout(dismissEngineRun,keepFailure?runFailureNoticeMs:300);
    }
  }
  $('#engineRecords').onclick=openRecords;
  $('#engineOperationLog').onclick=openEngineOperationLog;
  $('#engineEdit').onclick=beginEngineEdit;
  $('#engineCancelEdit').onclick=cancelEngineEdit;
  $('#engineSaveEdit').onclick=saveEngineEdit;
  $('#engineExport').onclick=()=>{const rows=lockedOrders();logEngineSystem('导出列表',`导出当前智能排程订单明细，共 ${rows.length} 条订单`,engineAuditBatch('EXPORT'));window.promiseUI?.notify('排产引擎订单明细已导出')};
  $('#engineRouteFixClose').onclick=closeRouteFix;
  $('#engineRouteFixLater').onclick=closeRouteFix;
  $('#engineRouteFixOpen').onclick=openRouteFix;
  $('#engineRouteFixDevices').onclick=()=>{
    closeRouteFix();
    document.querySelector('[data-page="device"]')?.click();
  };
  $('#run').onclick=run;
  $('#engineRunClose').onclick=dismissEngineRun;
  $('#engineReturnCurrent').onclick=()=>{
    clearLoadedBaseline();
    hydrateCurrentLockedOrders();
  };
  $('#engineRestoreExcluded').onclick=()=>{
    if(lockedOrdersError){hydrateCurrentLockedOrders();return;}
    clearEngineExcludedOrders();
    refresh();
  };
  $('#recordMask').onclick=closeRecords;$('.engine-close').onclick=closeRecords;
  $('#engineOpMask').onclick=closeEngineOperationLog;$('.engine-op-close').onclick=closeEngineOperationLog;
  $('#detailMask').onclick=closeDetail;$$('.detail-close').forEach(b=>b.onclick=closeDetail);$('.detail-max').onclick=()=>$('#detailDrawer').classList.toggle('max');$$('.detail-tabs [data-tab]').forEach(b=>b.onclick=()=>{detailTab=b.dataset.tab;renderDetail()});$$('.view-switch').forEach(b=>b.onclick=()=>{detailView=b.dataset.view;renderDetail()});$('#detailAdopt').onclick=()=>adopt(detailRecord);$('#detailCompare').onclick=compareVersions;$('#detailLoad').onclick=()=>confirmLoad(detailRecord,'aps');$('#confirmCancel').onclick=()=>$('#engineConfirm').classList.remove('show');$('#confirmOk').onclick=confirmRecordDetails;
  function loadEnginePage(){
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
  window.addEventListener('bz:login-success',()=>{if(engine.classList.contains('show'))loadEnginePage()});
  refresh();renderRecords();
  if(engine.classList.contains('show'))loadEnginePage();
})();
