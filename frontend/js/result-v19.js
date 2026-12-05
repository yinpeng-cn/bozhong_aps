(()=>{
  const $=(s,r=document)=>r.querySelector(s),$$=(s,r=document)=>[...r.querySelectorAll(s)];
  const days=[],dayKeys=[];
  const dateForDay=day=>dayKeys[days.indexOf(day)];
  const devices=[];
  let version='—';
  // 展示用版本号与后端边界用版本 ID 是两个不同字段；滚动对比接口只接受 ID。
  let versionId='';
  let resultWorkshopMode='front';
  let resultDeviceFilter='';
  let resultViewMode='list';
  let resultListOrderNo='',resultListDeviceCode='';
  const resultStatusFilters=$('#resultStatusFilters');
  const allResultStatuses=$('input[value="all"]',resultStatusFilters);
  const resultStatusOptions=new Map($$('input:not([value="all"])',resultStatusFilters).map(input=>[input.value,input]));
  const resultStatusMatches=key=>allResultStatuses.checked||resultStatusOptions.get(key)?.checked===true;
  function showAllResultStatuses(){
    allResultStatuses.checked=true;
    for(const input of resultStatusOptions.values())input.checked=false;
  }
  function bindResultStatusFilters(){
    showAllResultStatuses();
    resultStatusFilters.addEventListener('change',({target})=>{
      if(target!==allResultStatuses&&resultStatusOptions.get(target.value)!==target)return;
      if(target===allResultStatuses||![...resultStatusOptions.values()].some(input=>input.checked)){
        showAllResultStatuses();
      }else allResultStatuses.checked=false;
      const board=$('#loadGantt'),{scrollLeft,scrollTop}=board;
      renderLoad();
      if(resultViewMode==='gantt'){board.scrollLeft=scrollLeft;board.scrollTop=scrollTop}
    });
  }
  let resultAdjustMode=false;
  let resultAdjustBase=null;
  let resultAdjustUndo=[];
  let resultAdjustRedo=[];
  let resultAdjustDirty=false;
  let resultAdjustImpact=null, resultNoticeTimer=null;
  let resultHighlightOrder='';
  let resultDragState=null;
  let resultPendingCalendarRules={};
  let resultAdjustLogClock=30;
  const resultAdjustmentLogs=[];  // V1.9.135：后道三个车间班次独立，不再共用一个“后道车间”时间轴。
  // V1.9.137：上一版未开始任务不再形成“已发布保护”；除已下发MES/已开工/人工锁定外，统一进入下一版正式排产参与重算。
  // V1.9.141：用户可见任务状态收敛为未开始 / 延期风险 / 已下发MES；已开工任务继续保留冻结业务规则，但视觉状态与已下发MES合并。维护/保养与任务相邻时使用与正常任务一致的无缝衔接样式。
  // V1.9.142：维护/保养详情明确显示时间段与时长；设备列缩窄20%，设备标题与数量上下居中，搜索框固定贴底对齐。
  // V1.9.143：维护/保养详情卡片将时间信息独立成区块，明确显示完整时间段与总时长，避免与基础事件信息混在一起造成用户看不到。
  // V1.9.144：维护/保养详情卡片删除“设备事件”前缀与“事件信息”区块，仅保留维护时间、维护内容和排产影响。
  // 每个车间单独渲染日期列、小时刻度、特殊班次与非连续边界，避免不同班次的任务条与表头刻度错位。
  const resultWorkshopConfig={
    front:{name:'印刷车间',shop:'印刷车间'},
    notebook:{name:'机械车间',shop:'机械车间'},
    box:{name:'包装车间',shop:'包装车间'},
    bag:{name:'制袋车间',shop:'制袋车间'},
    notebooks:{name:'笔记本车间',shop:'笔记本车间'},
    giftboxes:{name:'礼品盒车间',shop:'礼品盒车间'},
    punching:{name:'打孔车间',shop:'打孔车间'}
  };
  function registerActualWorkshops(resources){
    const host=document.querySelector('[data-result-workshop="front"]')?.parentElement;
    const labels=[...new Set(resources.map(r=>r.c_workshop_code).filter(w=>w&&w!=='待配置'))];
    host?.querySelectorAll('[data-result-workshop^="actual-"]').forEach(button=>{
      button.hidden=!labels.includes(resultWorkshopConfig[button.dataset.resultWorkshop]?.shop);
    });
    if(resultWorkshopMode.startsWith('actual-')&&!labels.includes(resultWorkshopConfig[resultWorkshopMode]?.shop))resultWorkshopMode='front';
    labels.forEach(name=>{
      if(Object.values(resultWorkshopConfig).some(x=>x.shop===name))return;
      const key=`actual-${Object.keys(resultWorkshopConfig).length}`;
      resultWorkshopConfig[key]={name,shop:name};
      if(host){
        const button=document.createElement('button');button.dataset.resultWorkshop=key;button.textContent=name;
        button.onclick=openResultWorkshop;
        host.appendChild(button);
      }
    });
  }
  const resultWorkshopInfo=()=>resultWorkshopConfig[resultWorkshopMode]||resultWorkshopConfig.front;
  const resultWorkshopName=()=>resultWorkshopInfo().name;
  const resultWorkshopShop=()=>resultWorkshopInfo().shop;
  const resultDeviceMatch=d=>d.shop===resultWorkshopShop();
  const hasResultListFilter=()=>Boolean(resultListOrderNo||resultListDeviceCode);
  const isFilteredResultList=()=>resultViewMode==='list'&&hasResultListFilter();
  let elapsedSegments=[];
  function resultDisplayDevices(tasksByDevice,elapsedByDevice){
    const firstTime=device=>tasksByDevice.get(device.code)?.[0]?.task.start
      ??elapsedByDevice.get(device.code)?.[0]?.start??Infinity;
    return devices.filter(resultDeviceMatch).sort((a,b)=>
      Number(tasksByDevice.has(b.code))-Number(tasksByDevice.has(a.code))||firstTime(a)-firstTime(b)||0);
  }

  const resultOrderMeta={};
  const resultGapDetails=new Map();
  // V1.9.131：维护事件与智能排程共用同一份设备不可用窗口，避免“甘特显示维护但算法仍排任务”的数据口径不一致。
  const maintenanceEvents=(window.BZMaintenanceSchedule?.events||[]).map(event=>({
    ...event,
    id:event.id||`MNT-${String(event.date||'').replace('-','')}-${event.device}-${event.start}`,
    content:event.content||({temporary:'设备临时停机检查与恢复确认。',planned:'按设备维护计划执行计划维护。',upkeep:'执行周期保养、清洁、润滑与点检。'}[event.type]||'设备不可用窗口。'),
    reason:event.reason||({temporary:'设备运行状态异常触发临时停机',planned:'设备维护计划',upkeep:'周期保养到期'}[event.type]||'设备不可用'),
    source:event.source||({temporary:'MES 设备状态 / 现场异常上报',planned:'设备维护计划',upkeep:'设备保养计划'}[event.type]||'设备台账'),
    status:event.status||({temporary:'临时停机',planned:'计划停机',upkeep:'保养停机'}[event.type]||'不可用')
  }));
  let loadTasks=[];
  const engineDefaultSnapshot=null;
  let historicalResultVersion='',officialResultSnapshot=null,officialBackendSnapshot=null;
  const resultMode=()=>$('#result')?.dataset.resultMode||'current';
  const isSnapshotView=()=>resultMode()!=='current';
  const usesSnapshotTime=()=>isSnapshotView()&&!!versionId;
  const resultVersionKind=()=>resultMode()==='preview'?'未采纳预排':isSnapshotView()?'历史已采纳':'当前已采纳';
  function cloneResultSnapshot(){return {version,versionId,days:[...days],dayKeys:[...dayKeys],devices:devices.map(d=>({...d})),orderMeta:structuredClone(resultOrderMeta),loadTasks:loadTasks.map(t=>({...t})),deviceLoads:Object.fromEntries(devices.map(d=>[d.code,d.load])),period:$('#resultPeriod')?.textContent||'',workshopMode:resultWorkshopMode}}
  function ensureHistoricalReturn(){let btn=$('#returnCurrentResultBtn');if(btn)return btn;btn=document.createElement('button');btn.id='returnCurrentResultBtn';btn.className='outline';btn.textContent='返回当前正式结果';btn.style.display='none';const host=$('.result-tools>div:last-child');host?.insertBefore(btn,$('#exportResultBtn'));btn.onclick=returnCurrentResult;return btn}
  function updateResultNavigation(){const filtered=isFilteredResultList(),name=filtered?'筛选结果':resultWorkshopName();const label=$('#resultWorkshopLabel');if(label)label.textContent=name;$$('[data-result-workshop]').forEach(b=>b.classList.toggle('on',!filtered&&b.dataset.resultWorkshop===resultWorkshopMode));if($('#result')?.classList.contains('show')){const tab=$('#tab'),crumb=$('#crumb');if(tab)tab.textContent='排产结果';if(crumb)crumb.textContent=`排产工作台 / 排产结果 / ${name}`}}
  function updateResultHeader(){
    const historical=isSnapshotView(),preview=resultMode()==='preview';
    const title=$('#resultPanelTitle')||$('.load-board .panel-title b'),sub=$('#resultPanelSub')||$('.load-board .panel-title>span'),gapNote=$('#resultGapExplain');
    if(title)title.textContent=preview?'未采纳预排任务':historical?'已采纳排产任务快照':'当前正式排产任务';
    if(sub)sub.textContent=preview?'预排结果仅供复核；采纳后才能成为正式排产并推送 MES':historical?'读取已采纳版本快照；仅供只读查看，不使用当前数据重新计算':resultAdjustMode?'调整模式：仅未推送 MES、未开工任务可拖动；APS 只调整设备与时间，不安排人员':'仅展示当前正式采纳版本的排产任务；推送 MES 前可进入调整模式';
    if(gapNote)gapNote.style.display=resultWorkshopMode==='front'?'flex':'none';
    updateResultNavigation();
  }
  function setResultWorkshop(mode,render=true){const normalized=mode==='back'?'notebook':mode,nextMode=resultWorkshopConfig[normalized]?normalized:'front';if(nextMode!==resultWorkshopMode)resultDeviceFilter='';resultListOrderNo='';resultListDeviceCode='';resultWorkshopMode=nextMode;updateResultHeader();if(render)renderLoad({focusTimeline:true})}
  function openResultWorkshop(event){
    event.preventDefault();
    event.stopPropagation();
    const button=event.currentTarget,group=button.closest('.side-nav-group'),parent=group?.querySelector('.result-nav-parent');
    if(!$('#result')?.classList.contains('show'))parent?.onclick?.();
    group?.classList.remove('collapsed');
    parent?.setAttribute('aria-expanded','true');
    setResultWorkshop(button.dataset.resultWorkshop);
  }
  // V1.9.119：非连续跨日边界保留 10px + 日期分隔线 + 10px 的纯视觉间隔。
  // 时间刻度、任务/换型/维护甘特、当前时间线、拖拽预览全部共用同一套“时间 -> X 坐标”换算。
  // 视觉间隔本身不代表生产时间；只有前一日有效结束时刻与次日有效开始时刻业务上连续时，甘特才允许视觉穿过该间隔。
  const AXIS_DAY_GAP_SIDE_PX=10;
  // V1.9.119：统一时间刻度物理密度。正常白班 08:00—18:00 为 10 小时 / 520px，
  // 即 52px/小时；临时延时班次、跨天连续生产同样按 52px/小时扩展日列宽，
  // 不再把 08:00—24:00 或 00:00—18:00 等连续生产时段压缩回固定 520px。
  const AXIS_NORMAL_SHIFT_MINUTES=600;
  const AXIS_NORMAL_DAY_WIDTH_PX=520;
  const AXIS_PX_PER_MINUTE=AXIS_NORMAL_DAY_WIDTH_PX/AXIS_NORMAL_SHIFT_MINUTES;
  let renderingAxis=null,snapshotGanttRange=null;
  const AXIS_STOP_DAY_WIDTH_PX=96;
  function axisDayTimeWidthPx(dayIndex,workshop=''){
    const meta=axisCalendarTicks(days[dayIndex],workshop);
    // 停产日保留日期栏；固定宽度仅用于显示，不代表工时。
    return calendarAvailable(meta)?Math.max(1,meta.end-meta.start)*AXIS_PX_PER_MINUTE:AXIS_STOP_DAY_WIDTH_PX;
  }
  function axisDayWidthPx(dayIndex,workshop=''){
    return axisDayTimeWidthPx(dayIndex,workshop)+axisBoundaryPad(dayIndex,workshop)+axisBoundaryPad(dayIndex+1,workshop);
  }
  function axisTotalWidthPx(workshop=''){let total=0;for(let i=0;i<days.length;i++)total+=axisDayWidthPx(i,workshop);return Math.max(1,total)}
  function axisPct(point,workshop=''){
    const numeric=Math.max(0,Math.min(days.length,Number(point)||0));
    if(usesSnapshotTime()||workshop==='委外加工'){
      const range=snapshotGanttRange?.workshop===workshop?snapshotGanttRange:null;
      return Math.max(0,Math.min(100,(numeric-(range?.first??0))/Math.max(1,range?range.last-range.first:days.length)*100));
    }
    if(renderingAxis?.workshop===workshop){
      const day=Math.floor(numeric);
      return day===days.length?100:(renderingAxis.offsets[day]+renderingAxis.widths[day]*(numeric-day))/renderingAxis.trackWidth*100;
    }
    if(numeric>=days.length)return 100;
    const dayIndex=Math.max(0,Math.min(days.length-1,Math.floor(numeric))),fraction=Math.max(0,Math.min(1,numeric-dayIndex));
    let before=0;for(let i=0;i<dayIndex;i++)before+=axisDayWidthPx(i,workshop);
    return (before+axisDayWidthPx(dayIndex,workshop)*fraction)/axisTotalWidthPx(workshop)*100;
  }
  function axisLayoutMetrics(workshop='',first=0,last=days.length){
    const widths=days.slice(first,last).map((_,i)=>axisDayWidthPx(i+first,workshop)),offsets=[];
    let trackWidth=0;
    for(const width of widths){offsets.push(trackWidth);trackWidth+=width}
    return {workshop,widths,offsets,trackWidth,boardWidth:152+trackWidth,columns:widths.map(w=>`${Number(w.toFixed(3))}px`).join(' ')};
  }
  function axisBoundaryContinuous(boundaryIndex,workshop=''){
    if(boundaryIndex<=0||boundaryIndex>=days.length)return false;
    if(usesSnapshotTime()||workshop==='委外加工')return true;
    const prev=calendarTicks(days[boundaryIndex-1],workshop),next=calendarTicks(days[boundaryIndex],workshop);
    return calendarAvailable(prev)&&calendarAvailable(next)&&Math.abs(prev.end-1440)<.001&&Math.abs(next.start)<.001;
  }
  function axisBoundaryPad(boundaryIndex,workshop=''){
    return boundaryIndex>0&&boundaryIndex<days.length&&!axisBoundaryContinuous(boundaryIndex,workshop)?AXIS_DAY_GAP_SIDE_PX:0;
  }
  function axisPointComponents(point,workshop='',preferPreviousEnd=false){
    const numeric=Math.max(0,Math.min(days.length,Number(point)||0)),exactBoundary=numeric>0&&numeric<days.length&&Math.abs(numeric-Math.round(numeric))<.000001;
    let dayIndex,logicalFraction;
    if(exactBoundary&&preferPreviousEnd){dayIndex=Math.round(numeric)-1;logicalFraction=1}
    else if(exactBoundary){dayIndex=Math.round(numeric);logicalFraction=0}
    else{dayIndex=Math.max(0,Math.min(days.length-1,Math.floor(Math.min(days.length-.000001,numeric))));logicalFraction=Math.max(0,Math.min(1,numeric-dayIndex))}
    const work=calendarTicks(days[dayIndex],workshop),axis=axisCalendarTicks(days[dayIndex],workshop),workSpan=Math.max(1,work.end-work.start),axisSpan=Math.max(1,axis.end-axis.start),minute=work.start+logicalFraction*workSpan,visualFraction=Math.max(0,Math.min(1,(minute-axis.start)/axisSpan));
    const leftPad=axisBoundaryPad(dayIndex,workshop),rightPad=axisBoundaryPad(dayIndex+1,workshop);
    return {dayIndex,fraction:visualFraction,logicalFraction,percent:axisPct(dayIndex+visualFraction,workshop),px:leftPad*(1-visualFraction)-rightPad*visualFraction};
  }
  function axisCss(point,workshop='',preferPreviousEnd=false){const c=axisPointComponents(point,workshop,preferPreviousEnd);return `calc(${c.percent}% ${c.px>=0?'+':'-'} ${Math.abs(c.px)}px)`}
  function axisSpanCss(start,end,workshop=''){const a=axisPointComponents(start,workshop,false),b=axisPointComponents(end,workshop,true),pct=Math.max(0,b.percent-a.percent),px=b.px-a.px;return `calc(${pct}% ${px>=0?'+':'-'} ${Math.abs(px)}px)`}
  function axisClientX(point,workshop,rect,preferPreviousEnd=false){const c=axisPointComponents(point,workshop,preferPreviousEnd);return rect.left+rect.width*c.percent/100+c.px}
  function dayLocalAxisCss(dayIndex,fraction,workshop=''){const f=Math.max(0,Math.min(1,Number(fraction)||0)),leftPad=axisBoundaryPad(dayIndex,workshop),rightPad=axisBoundaryPad(dayIndex+1,workshop),px=leftPad*(1-f)-rightPad*f;return `calc(${f*100}% ${px>=0?'+':'-'} ${Math.abs(px)}px)`}
  function axisVisualCss(dayIndex,fraction,workshop=''){const f=Math.max(0,Math.min(1,Number(fraction)||0)),leftPad=axisBoundaryPad(dayIndex,workshop),rightPad=axisBoundaryPad(dayIndex+1,workshop),percent=axisPct(dayIndex+f,workshop),px=leftPad*(1-f)-rightPad*f;return `calc(${percent}% ${px>=0?'+':'-'} ${Math.abs(px)}px)`}
  function axisPointFromClientX(clientX,rect,workshop=''){
    const width=Math.max(1,rect.width),x=Math.max(0,Math.min(width,clientX-rect.left));
    for(let boundary=1;boundary<days.length;boundary++){
      if(axisBoundaryContinuous(boundary,workshop))continue;
      const center=width*axisPct(boundary,workshop)/100,left=center-AXIS_DAY_GAP_SIDE_PX,right=center+AXIS_DAY_GAP_SIDE_PX;
      if(x>=left&&x<=right)return x<center?Math.max(0,boundary-.000001):Math.min(days.length-.000001,boundary);
    }
    let dayIndex=days.length-1;
    for(let i=0;i<days.length;i++){const end=width*axisPct(i+1,workshop)/100;if(x<end-.000001||i===days.length-1){dayIndex=i;break}}
    const slotStart=width*axisPct(dayIndex,workshop)/100,slotEnd=width*axisPct(dayIndex+1,workshop)/100,leftPad=axisBoundaryPad(dayIndex,workshop),rightPad=axisBoundaryPad(dayIndex+1,workshop),startX=slotStart+leftPad,endX=slotEnd-rightPad,visualFraction=Math.max(0,Math.min(1,(x-startX)/Math.max(1,endX-startX)));
    const work=calendarTicks(days[dayIndex],workshop),axis=axisCalendarTicks(days[dayIndex],workshop),visualMinute=axis.start+visualFraction*Math.max(1,axis.end-axis.start),minute=Math.max(work.start,Math.min(work.end,visualMinute)),logicalFraction=Math.max(0,Math.min(1,(minute-work.start)/Math.max(1,work.end-work.start)));
    return dayIndex+logicalFraction;
  }
  function canLoadResultSnapshot(){
    if(resultAdjustMode&&resultAdjustDirty){toast('请先保存或取消当前排程调整，再加载其他版本');return false}
    return true;
  }
  function setResultContext(mode,displayVersion,generatedAt='',keepListFilters=false){
    const resultPage=$('#result');if(resultPage)resultPage.dataset.resultMode=mode;
    historicalResultVersion=mode==='current'?'':displayVersion;
    resultAdjustMode=false;resultAdjustBase=null;resultAdjustUndo=[];resultAdjustRedo=[];resultAdjustDirty=false;resultAdjustImpact=null;resultDragState=null;resultPendingCalendarRules={};
    resultDeviceFilter='';snapshotGanttRange=null;
    if(!keepListFilters){resultListOrderNo='';resultListDeviceCode=''}
    $('#resultVersionLabel').textContent=mode==='preview'?'预排版本（未采纳）':mode==='historical'?'已采纳排产版本':'当前采纳版本';
    $('#resultVersionText').textContent=displayVersion;
    $('#exportResultBtn').textContent=mode==='preview'?'导出预排结果':'导出排产结果';
    if(mode!=='current')$('#resultPeriod').textContent=`${mode==='preview'?'预排':'排产'}快照 · 生成时间 ${generatedAt||'—'}`;
    const back=ensureHistoricalReturn();if(back)back.style.display=mode==='current'?'none':'';
    const push=$('#pushMesBtn');if(push){push.disabled=mode!=='current';push.title=mode==='preview'?'预排结果尚未采纳，不能推送 MES':mode==='historical'?'版本快照仅供查看，不能推送 MES':'将当前正式采纳版本推送至 MES'}
  }
  function loadBackendSnapshot(items,backendVersion,resources=[],orders=[]){
    if(!backendVersion?.c_schedule_version_id||!Array.isArray(items)||!canLoadResultSnapshot())return false;
    const adopted=backendVersion.c_schedule_status==='formal'||!!backendVersion.d_adopted_time;
    hydrateBackendTasks(items,backendVersion,[],resources,{viewMode:adopted?'historical':'preview',orders});
    return true;
  }
  function returnCurrentResult(){
    if(officialBackendSnapshot){
      const saved=officialBackendSnapshot;
      hydrateBackendTasks(saved.items,saved.backendVersion,saved.actualItems,saved.resources,{activateCurrent:true,elapsedSegments:saved.elapsedSegments});
    }else if(officialResultSnapshot){
      version=officialResultSnapshot.version;versionId=officialResultSnapshot.versionId;
      days.splice(0,days.length,...officialResultSnapshot.days);
      dayKeys.splice(0,dayKeys.length,...officialResultSnapshot.dayKeys);
      devices.splice(0,devices.length,...officialResultSnapshot.devices.map(d=>({...d})));
      loadTasks=officialResultSnapshot.loadTasks.map(t=>({...t}));
      Object.keys(resultOrderMeta).forEach(key=>delete resultOrderMeta[key]);Object.assign(resultOrderMeta,officialResultSnapshot.orderMeta);
      resultWorkshopMode=officialResultSnapshot.workshopMode;
      setResultContext('current',version);$('#resultPeriod').textContent=officialResultSnapshot.period;
      updateResultHeader();renderLoad();window.dispatchEvent(new CustomEvent('bz:result-context-changed'));
    }else return;
    toast('已返回当前正式排产结果');
  }
  let actualTasks=[],actualVersionId='',actualStatusSaving=false,rollingReplanBusy=false;
  const selected=new Set();
  function toast(message){
    if(window.promiseUI?.notify) window.promiseUI.notify(message);
    else if(window.toast) window.toast(message);
  }
  function status(row){
    if(row.paused)return '已暂停';
    if(row.pendingSchedule)return '待排产';
    if(row.taskStatus==='completed')return '已完成';
    if(['running','in_progress'].includes(row.taskStatus)||row.actual>0)return '执行中';
    if(row.taskStatus==='dispatched'||row.dispatchStatus==='success')return '已下发';
    if(['planned','ready','delayed'].includes(row.taskStatus))return '未开工';
    return '状态待确认';
  }
  function rolling(row){return row.canRoll&&!row.paused?row.rollingQuantity??Math.max(0,row.plan-(row.actual??0)):0}
  function quantityGap(row){return row.actual===null?'尚未报工':row.plan>row.actual?'距计划 '+(row.plan-row.actual).toLocaleString():row.plan<row.actual?'超产 '+(row.actual-row.plan).toLocaleString():'与计划相符'}
  const hasCurrentActuals=()=>!!actualVersionId&&actualVersionId===officialBackendSnapshot?.backendVersion?.c_schedule_version_id;
  const mayReplanActual=()=>window.BZAccess?.can('SCHEDULE_RUN','write')&&window.BZAccess.can('SCHEDULE_ADOPT','write');
  const mayChangeActualStatus=()=>window.BZAccess?.can('TASK_ADJUST','write');
  const canManageActual=row=>hasCurrentActuals()&&mayChangeActualStatus()&&row.canChangePlanStatus;
  function pruneActualSelection(rows=filteredActual()){
    const eligible=new Set(rows.filter(canManageActual).map(row=>row.id));
    for(const id of selected)if(!eligible.has(id))selected.delete(id);
  }
  function ensureSurfaces(){if($('#v19Mask'))return;document.body.insertAdjacentHTML('beforeend',`<div class="v19-mask" id="v19Mask"></div><aside class="v19-drawer" id="v19Drawer"><header><div><h2 id="v19DrawerTitle"></h2><p id="v19DrawerSub"></p></div><button id="v19DrawerClose">×</button></header><div class="v19-drawer-body" id="v19DrawerBody"></div></aside><section class="v19-dialog" id="v19Dialog"><header><h3 id="v19DialogTitle"></h3><p id="v19DialogSub"></p></header><div class="v19-dialog-body" id="v19DialogBody"></div><footer><button class="outline" id="v19DialogCancel">取消</button><button class="primary" id="v19DialogConfirm">确认并滚动重排</button></footer></section><section class="v19-notice" id="v19Notice"><header><span class="v19-notice-icon">✓</span><div><h3 id="v19NoticeTitle">操作完成</h3><p>排产调整结果已更新</p></div><button type="button" id="v19NoticeClose" aria-label="关闭">×</button></header><div class="v19-notice-body"><div id="v19NoticeText"></div><p>窗口将在 <b id="v19NoticeCountdown">5</b> 秒后自动关闭</p></div><footer><button class="primary" type="button" id="v19NoticeCloseBtn">关闭</button></footer></section>`);$('#v19Mask').onclick=closeSurface;$('#v19DrawerClose').onclick=closeSurface;$('#v19DialogCancel').onclick=closeSurface;$('#v19NoticeClose').onclick=closeSurface;$('#v19NoticeCloseBtn').onclick=closeSurface}
  function closeSurface(){if(resultNoticeTimer){clearInterval(resultNoticeTimer);resultNoticeTimer=null}$('#v19Mask').classList.remove('show');$('#v19Drawer').classList.remove('show');$('#v19Dialog').classList.remove('show');$('#v19Notice')?.classList.remove('show')}
  function adjustmentTaskNoticeMarkup(tasks=[]){const unique=[];const seen=new Set();(tasks||[]).forEach(t=>{if(!t||!t.order||!t.process)return;const key=`${t.order}|${t.process}|${t.device}`;if(seen.has(key))return;seen.add(key);unique.push(t)});if(!unique.length)return '';const rows=unique.map(t=>{const device=devices.find(d=>d.code===t.device),interval=device?displayedTaskInterval(t,device):{start:Number(t.start)||0,end:Number(t.start)||0},start=device?pointText(interval.start,device.shop):'—',end=device?pointText(interval.end,device.shop,true):'—';return `<div class=\"v19-notice-task\"><b>${esc(t.order)}</b><span>工序：${esc(t.process)} · 设备：${esc(device?`${device.code} ${device.name}`:t.device||'—')} · 时间：${esc(start)}—${esc(end)}</span></div>`}).join('');return `<div class=\"v19-notice-task-list\"><strong>本次调整任务</strong>${rows}</div>`}
  function taskContextSuffix(task){const device=devices.find(d=>d.code===task?.device);if(!task||!device)return '';return `（${taskDateLabel(task,device)}，${device.code} ${device.name}）`}
  function decorateNoticeMessage(message){let out=String(message??'');if(!out)return out;for(const task of loadTasks){const needle=`${task.order} · ${task.process}`,suffix=taskContextSuffix(task);if(suffix&&out.includes(needle)&&!out.includes(`${needle}（`))out=out.replace(needle,`${needle}${suffix}`)}return out}
  function adjustNotice(message,kind='success',detailHtml=''){closeSurface();ensureSurfaces();if(resultNoticeTimer)clearInterval(resultNoticeTimer);resultNoticeTimer=null;const panel=$('#v19Notice');const title=$('#v19NoticeTitle');const text=$('#v19NoticeText');const countdown=$('#v19NoticeCountdown');if(!panel)return;if(title)title.textContent=kind==='error'?'调整未完成':'调整操作完成';const displayMessage=decorateNoticeMessage(message);if(text)text.innerHTML=detailHtml?`<div class="v19-notice-summary">${esc(displayMessage)}</div>${detailHtml}`:esc(displayMessage);if(countdown)countdown.parentElement.style.display='none';$('#v19Mask').classList.add('show');panel.classList.add('show')}
  function drawer(title,sub,html){ensureSurfaces();$('#v19DrawerTitle').textContent=title;$('#v19DrawerSub').textContent=sub;$('#v19DrawerBody').innerHTML=html;$('#v19Mask').classList.add('show');$('#v19Drawer').classList.add('show')}
  function dialog(title,sub,html,confirm){
    ensureSurfaces();
    const panel=$('#v19Dialog'),body=$('#v19DialogBody'),cancel=$('#v19DialogCancel'),confirmButton=$('#v19DialogConfirm');
    panel.classList.remove('rolling-orders-dialog');
    panel.classList.toggle('recalc-impact-dialog',title==='重算后续影响预览');
    panel.classList.toggle('mes-reports-dialog',title==='报工明细'||title==='MES 报工核对');
    $('#v19DialogTitle').textContent=title;$('#v19DialogSub').textContent=sub;
    body.innerHTML=html;body.scrollTop=0;
    cancel.textContent='取消';cancel.onclick=closeSurface;cancel.disabled=false;
    confirmButton.textContent='确认并滚动重排';confirmButton.style.display=confirm?'':'none';
    confirmButton.onclick=confirm||(()=>{});confirmButton.disabled=false;
    $('#v19Mask').classList.add('show');panel.classList.add('show');
  }
  function minuteOf(text){const [h,m]=String(text||'00:00').split(':').map(Number);return h*60+(m||0)}
  function timeText(minutes){const m=Math.max(0,Math.round(minutes));return `${String(Math.floor(m/60)).padStart(2,'0')}:${String(m%60).padStart(2,'0')}`}
  function taskDateLabel(task,device){const value=pointText(task?.start||0,device?.shop||'');const m=String(value).match(/^(?:\d{4}-)?(\d{2})-(\d{2})/);return m?`${Number(m[1])}月${Number(m[2])}日`:'—'}
  function taskOrderLabel(task){const device=devices.find(x=>x.code===task?.device);return task?`${task.order}（${taskDateLabel(task,device)}）`:'—'}
  function baseCalendarWindow(dayMeta,workshop=''){if(workshop==='委外加工')return {start:'00:00',end:'24:00',available:true,type:'snapshot',label:'自然时间轴'};const date=dateForDay(dayMeta);return window.BZWorkshopCalendar?.get(date,workshop)||{}}
  function calendarWindow(dayMeta,workshop=''){
    // 版本快照按保存的绝对时间展示，不能套用今天的班次重新解释历史任务。
    if(usesSnapshotTime())return {start:'00:00',end:'24:00',available:true,type:'snapshot',label:'自然时间轴'};
    const date=dateForDay(dayMeta),pending=resultPendingCalendarRules?.[workshop]?.[date];
    return pending?{...baseCalendarWindow(dayMeta,workshop),...pending}:baseCalendarWindow(dayMeta,workshop);
  }
  function calendarTicks(dayMeta,workshop=''){
    const win=calendarWindow(dayMeta,workshop),start=minuteOf(win.start),end=minuteOf(win.end),ticks=[];
    for(let m=start;m<=end;m+=60)ticks.push(m);
    if(!ticks.length||ticks[ticks.length-1]!==end)ticks.push(end);
    return {win,start,end,ticks};
  }
  // V1.9.125：X轴只按整点显示，固定 1 小时刻度。
  // 若实际班次/人工加班结束在非整点（例如 21:01），仅将“显示轴”向上补齐到下一整点（22:00）；
  // 真实可生产时间仍截止 21:01，补出来的 59 分钟只是时间轴留白，不新增产能。
  function axisCalendarTicks(dayMeta,workshop=''){
    const work=calendarTicks(dayMeta,workshop),axisEnd=Math.min(1440,Math.max(work.start,Math.ceil(work.end/60)*60)),ticks=[];
    if(work.start%60===0)ticks.push(work.start);
    else ticks.push(work.start);
    let next=Math.ceil(work.start/60)*60;
    if(next<=work.start+.0001)next+=60;
    for(let m=next;m<=axisEnd+.0001;m+=60)ticks.push(m);
    if(!ticks.length||Math.abs(ticks[ticks.length-1]-axisEnd)>.0001)ticks.push(axisEnd);
    return {...work,workEnd:work.end,end:axisEnd,ticks};
  }
  // V1.9.122：重算后续自动任务仅使用正式班次；前置换型从最早可用时刻起算，任务紧接换型结束。
  // resultPendingCalendarRules 仅用于人工调整锚点的临时加班预览，不能被自动重排任务当作新增产能。
  function baseCalendarTicks(dayMeta,workshop=''){
    const win=baseCalendarWindow(dayMeta,workshop),start=minuteOf(win.start),end=minuteOf(win.end),ticks=[];
    for(let m=start;m<=end;m+=60)ticks.push(m);
    if(!ticks.length||ticks[ticks.length-1]!==end)ticks.push(end);
    return {win,start,end,ticks};
  }
  function shiftDisplay(dayMeta,workshop=''){
    const meta=calendarTicks(dayMeta,workshop),win=meta.win||{},name=win.type==='snapshot'?'自然时间轴':win.type==='special'?(win.label||'特殊班次'):'白班';
    return `${name} ${win.start||timeText(meta.start)}—${win.end||timeText(meta.end)}`;
  }
  function resultShiftHeader(dayMeta,workshop=''){
    const date=dateForDay(dayMeta),weekday=dayMeta.split(' ')[1]||'';
    if(usesSnapshotTime()||workshop==='委外加工')return {date,weekday,text:'自然时间轴 00:00—24:00',className:'normal'};
    if(workshop){
      const win=calendarWindow(dayMeta,workshop);
      if(!calendarAvailable({win})){
        const caption=win.type==='holiday'?'节假日':win.type==='stop'?'停产':'不可排产';
        return {date,weekday,text:win.label||caption,caption,className:'stop'};
      }
      const isSpecial=win.type==='special',name=isSpecial?'特殊班次':'白班';
      const time=isSpecial&&win.specialStart?`${win.specialStart}—${win.specialEnd||win.end||'18:00'}`:`${win.start||'08:00'}—${win.end||'18:00'}`;
      return {date,weekday,text:`${name} ${time}`,className:isSpecial?'special':'normal'};
    }
    const backShops=['机械车间','包装车间','制袋车间'],wins=backShops.map(shop=>calendarWindow(dayMeta,shop));
    const stopped=wins.filter(win=>win.available===false||win.type==='stop'||win.type==='holiday'),special=wins.filter(win=>win.type==='special');
    if(stopped.length)return {date,weekday,text:`部分车间停产`,className:'stop'};
    if(special.length){
      const unique=[...new Set(special.map(win=>`${win.start||'08:00'}—${win.end||'18:00'}`))];
      return {date,weekday,text:`部分车间特殊 ${unique.join(' / ')}`,className:'special'};
    }
    return {date,weekday,text:'白班 08:00—18:00',className:'normal'};
  }
  function demoNow(){return new Date()}
  function naturalNow(){
    const now=demoNow(),value=resultTimeFormatter.format(now),label=value.slice(11);
    return {date:value.slice(0,10),minute:minuteOf(label)+now.getUTCSeconds()/60,label};
  }
  function nowLineState(workshop=''){
    const now=naturalNow(),dayIndex=dayKeys.indexOf(now.date),range=snapshotGanttRange?.workshop===workshop?snapshotGanttRange:null;
    if(dayIndex<0||(range&&(dayIndex<range.first||dayIndex>=range.last)))return {dayIndex:-1,visible:false};
    const work=calendarTicks(days[dayIndex],workshop),axis=axisCalendarTicks(days[dayIndex],workshop),visible=calendarAvailable(work)&&now.minute>=work.start&&now.minute<=work.end,visualFraction=Math.max(0,Math.min(1,(now.minute-axis.start)/Math.max(1,axis.end-axis.start))),logicalFraction=Math.max(0,Math.min(1,(now.minute-work.start)/Math.max(1,work.end-work.start)));
    return {dayIndex,visible,label:now.label,boardLeft:axisCss(dayIndex+logicalFraction,workshop),localLeft:dayLocalAxisCss(dayIndex,visualFraction,workshop)};
  }
  function nowLineTrackHtml(st,workshop){
    return `<i class="v20-now-line" data-now-track data-workshop="${workshop}" style="left:${st.boardLeft||'0'};display:${st.visible?'block':'none'}"></i>`;
  }
  function refreshNaturalTimeLines(){
    const states=new Map();
    for(const line of $$('[data-now-track],[data-now-head]')){
      const workshop=line.dataset.workshop||'';
      if(!states.has(workshop))states.set(workshop,nowLineState(workshop));
      const state=states.get(workshop),head=line.hasAttribute('data-now-head');
      line.style.left=(head?state.localLeft:state.boardLeft)||'0';
      line.style.display=state.visible?'block':'none';
      if(head&&state.visible)$('b',line).textContent=`当前 ${state.label}`;
    }
  }
  function pointText(point,workshop='',preferPreviousEnd=false){const exactBoundary=preferPreviousEnd&&point>0&&Math.abs(point-Math.round(point))<.000001,idx=Math.max(0,Math.min(days.length-1,exactBoundary?Math.round(point)-1:Math.floor(point))),fraction=exactBoundary?1:Math.max(0,Math.min(.999,point-Math.floor(point))),meta=calendarTicks(days[idx],workshop),minutes=exactBoundary?meta.end:meta.start+fraction*(meta.end-meta.start);return `${dayKeys[idx]} ${timeText(minutes)}`}
  function taskLifecycle(t){
    const mes=taskMesStatus(t),started=t.tone==='started';
    if(t.status==='paused')return {key:'paused',label:'已暂停'};
    if(t.dispatchBlockReason?.startsWith('前序工序'))return {key:'blocked',label:'待前序'};
    if(t.blocked||t.dispatchBlockReason?.startsWith('前序委外'))return {key:'blocked',label:'待回厂'};
    // V1.9.141：已开工任务仍按执行冻结规则处理，但用户可见状态不再单列“执行中”，统一归入“已下发 MES”。
    if(started||mes==='pushed')return {key:'dispatched',label:'已下发 MES'};
    if(t.tone==='risk')return {key:'risk',label:'延期风险'};
    return {key:'normal',label:'未开始'};
  }
  function resultTaskStatus(task){
    const state=taskLifecycle(task);
    if(task.mode==='委外'&&state.key!=='blocked'&&state.key!=='paused')return {key:'external',label:'委外'};
    return state;
  }
  function deviceTaskState(t){return taskLifecycle(t).label}
  function deviceTaskStateClass(t){return taskLifecycle(t).key}
  function taskColorClass(t){
    const text=String(t?.process||'').toLowerCase();
    if(/印刷|uv|a1|a9|1056/.test(text))return 'process-print';
    if(/覆膜|1082/.test(text))return 'process-laminate';
    if(/压纹|g(?:\b|$)/i.test(text))return 'process-emboss';
    if(/装opp|1099/.test(text))return 'process-pack';
    if(/f(?:\b|$)/i.test(text))return 'process-finish';
    return 'process-default';
  }
  function buildDeviceTaskDrawerHtml(device){
    const tasks=loadTasks.filter(t=>t.device===device.code).sort((a,b)=>a.start-b.start);
    const touchedDays=new Set();
    tasks.forEach(t=>{const first=Math.max(0,Math.floor(t.start)),last=Math.min(days.length-1,Math.ceil(t.start+t.len)-1);for(let i=first;i<=last;i++)touchedDays.add(i)});
    const totalHours=tasks.reduce((sum,t)=>sum+scheduledGapMinutes(t.start,t.start+t.len,device.shop)/60,0);
    const totalQty=tasks.reduce((sum,t)=>sum+(Number(t.qty)||0),0);
    const dateSections=days.map((dayMeta,dayIndex)=>{
      const dayTasks=tasks.filter(t=>Math.floor(t.start)===dayIndex);
      const dayHours=dayTasks.reduce((sum,t)=>sum+scheduledGapMinutes(t.start,t.start+t.len,device.shop)/60,0);
      const dayQty=dayTasks.reduce((sum,t)=>sum+(Number(t.qty)||0),0);
      const rows=dayTasks.map(t=>`<tr>
        <td class="device-task-time" title="${pointText(t.start,device.shop)} 至 ${pointText(t.start+t.len,device.shop,true)}"><b>${pointText(t.start,device.shop)}</b><small>至 ${pointText(t.start+t.len,device.shop,true)}${t.len>1?' · 跨天':''}</small></td>
        <td><span class="device-process-cell"><i></i><b>${t.process}</b></span><small>${t.before} → ${t.after}</small></td>
        <td><b>${t.order}</b></td>
        <td>${t.qty.toLocaleString()} 件</td>
        <td title="${t.product}">${t.product}</td>
        <td><span class="device-task-state ${deviceTaskStateClass(t)}">${deviceTaskState(t)}</span></td>
      </tr>`).join('');
      return `<section class="device-task-day">
        <div class="device-task-day-head"><div><b>${dateForDay(dayMeta)} ${dayMeta.split(' ')[1]}</b><small>设备任务明细</small></div><div class="device-task-day-metrics"><span>工时 <b>${dayHours.toFixed(1)}</b> h</span><span>数量 <b>${dayQty.toLocaleString()}</b> 件</span><span>设备任务 <b>${dayTasks.length}</b> 项</span></div></div>
        ${dayTasks.length?`<div class="device-task-table-wrap"><table class="device-task-table"><colgroup><col style="width:25%"><col style="width:17%"><col style="width:15%"><col style="width:11%"><col style="width:20%"><col style="width:12%"></colgroup><thead><tr><th>时间段</th><th>工序</th><th>关联订单</th><th>数量</th><th>产品</th><th>状态</th></tr></thead><tbody>${rows}</tbody></table></div>`:'<div class="device-task-empty">当日无排产任务</div>'}
      </section>`;
    }).join('');
    return `<div class="device-task-summary">
      <div><small>所属车间</small><b>${device.shop}</b></div>
      <div><small>排产日期</small><b>${touchedDays.size}/${days.length} 天</b></div>
      <div><small>风险任务</small><b>${tasks.filter(t=>t.tone==='risk').length} 项</b></div>
      <div class="focus"><small>总工时</small><b>${totalHours.toFixed(1)} h</b></div>
      <div class="focus"><small>总数量</small><b>${totalQty.toLocaleString()} 件</b></div>
      <div><small>设备任务</small><b>${tasks.length} 项</b></div>
    </div><div class="device-task-days">${dateSections}</div>`;
  }
  function openDeviceTaskDrawer(deviceCode){const device=devices.find(d=>d.code===deviceCode);if(!device)return;drawer(`${device.code} · ${device.name} · 此次排产任务`,`${device.shop}｜当前已采纳 ${version}`,buildDeviceTaskDrawerHtml(device))}
  function renderDayTimeScale(dayMeta,dayIndex,workshop,now){
    const meta=axisCalendarTicks(dayMeta,workshop),span=Math.max(1,meta.end-meta.start),nowHtml=dayIndex===now.dayIndex?`<i class="v20-now-line-head" data-now-head data-workshop="${workshop}" style="left:${now.localLeft};display:${now.visible?'block':'none'}"><b>当前 ${now.label}</b></i>`:'',rightBreak=dayIndex<days.length-1&&!axisBoundaryContinuous(dayIndex+1,workshop),boundaryHtml=rightBreak?'<b class="v20-time-day-boundary" aria-hidden="true"></b>':'';
    const lastDay=snapshotGanttRange?.last??days.length;
    const continuous=dayIndex+1<lastDay&&axisBoundaryContinuous(dayIndex+1,workshop);
    const ticks=calendarAvailable(meta)?(continuous?meta.ticks.slice(0,-1):meta.ticks):[];
    return `<span class="v20-time-scale">${ticks.map((minute,index)=>{const fraction=(minute-meta.start)/span,edge=index===0?'edge-start':minute===meta.end?'edge-end':'',left=dayLocalAxisCss(dayIndex,fraction,workshop);return `<i class="${edge}" style="--axis-left:${left};left:${left}"><span>${timeText(minute)}</span></i>`}).join('')}${boundaryHtml}${nowHtml}</span>`
  }
  function renderCalendarGrid(workshop=''){
    const count=days.length,parts=[];
    for(let i=0;i<=count;i++)parts.push(`<i class="calendar-day-line" style="left:${axisPct(i,workshop)}%"></i>`);
    days.forEach((dayMeta,dayIndex)=>{
      const meta=axisCalendarTicks(dayMeta,workshop);
      if(!calendarAvailable(meta)){
        const left=axisPct(dayIndex,workshop),right=axisPct(dayIndex+1,workshop);
        parts.push(`<span class="calendar-stop-band" aria-hidden="true" style="left:${left}%;width:${right-left}%"></span>`);
        return;
      }
      const span=Math.max(1,meta.end-meta.start);
      for(const minute of meta.ticks){
        const left=axisVisualCss(dayIndex,(minute-meta.start)/span,workshop);
        parts.push(`<i class="calendar-time-line${minute===meta.start||minute===meta.end?' calendar-edge-time':''}" style="left:${left}"></i>`);
      }
    });
    return `<span class="v20-calendar-grid">${parts.join('')}</span>`
  }
  function renderCalendarGapMasks(workshop=''){
    // V1.9.119：仅在跨日时间不连续时保留 10px + 实线 + 10px 视觉间隔；连续时间边界不留空白。遮罩仍不覆盖两侧小时虚线。
    const masks=[],maskSide=Math.max(0,AXIS_DAY_GAP_SIDE_PX-1);
    for(let i=1;i<days.length;i++){if(axisBoundaryContinuous(i,workshop))continue;const center=axisPct(i,workshop);masks.push(`<i class="calendar-day-gap-mask" style="left:calc(${center}% - ${maskSide}px);width:${maskSide*2}px"><b></b></i>`)}return `<span class="v20-calendar-gap-masks">${masks.join('')}</span>`
  }
  function esc(value){return String(value??'—').replace(/[&<>"']/g,ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]))}
  function ensureTaskContextMenu(){
    let menu=$('#resultTaskContextMenu');
    if(menu)return menu;
    document.body.insertAdjacentHTML('beforeend','<div class="result-task-context-menu" id="resultTaskContextMenu" role="menu"></div>');
    if(!window.__BZ_RESULT_TASK_CONTEXT_BOUND__){window.__BZ_RESULT_TASK_CONTEXT_BOUND__=true;document.addEventListener('mousedown',evt=>{if(!evt.target.closest('#resultTaskContextMenu'))closeTaskContextMenu()});document.addEventListener('keydown',evt=>{if(evt.key==='Escape')closeTaskContextMenu()})}
    return $('#resultTaskContextMenu');
  }
  function closeTaskContextMenu(){const menu=$('#resultTaskContextMenu');if(menu){menu.classList.remove('show');menu.innerHTML='';}}
  function openTaskContextMenu(task,evt){
    const menu=ensureTaskContextMenu();if(!menu||!task)return;
    const checked=resultHighlightOrder===task.order;
    menu.innerHTML=`<div class="result-task-context-title"><span>生产订单</span><b>${esc(task.order)}</b></div><div class="result-task-context-divider"></div><label class="result-task-context-item"><input type="checkbox" id="resultTaskHighlightCheck" ${checked?'checked':''}><span>突出显示此生产订单</span><i class="result-task-context-checkmark">✓</i></label><button type="button" class="result-task-context-item result-task-context-adjust" id="resultTaskContextAdjust"><i class="result-task-context-icon">↗</i><span>调整排程</span></button><div class="result-task-context-hint">其他生产订单、换型、维护及保养条将半透明</div>`;
    menu.classList.add('show');
    const width=menu.offsetWidth||286,height=menu.offsetHeight||90;
    menu.style.left=Math.min(evt.clientX,window.innerWidth-width-12)+'px';menu.style.top=Math.min(evt.clientY,window.innerHeight-height-12)+'px';
    const check=$('#resultTaskHighlightCheck',menu);if(check)check.onchange=()=>{resultHighlightOrder=check.checked?task.order:'';closeTaskContextMenu();renderLoad()};const adjust=$('#resultTaskContextAdjust',menu);if(adjust)adjust.onclick=e=>{e.stopPropagation();closeTaskContextMenu();hideResultDetailCard();if(!resultAdjustMode)enterResultAdjustMode()};
  }
  function ensureResultDetailPopover(){
    let card=$('#resultProcessDetailPopover');
    if(card)return card;
    document.body.insertAdjacentHTML('beforeend','<div class="process-detail-popover result-process-detail-popover" id="resultProcessDetailPopover" aria-hidden="true"></div>');
    card=$('#resultProcessDetailPopover');
    if(!window.__BZ_RESULT_POPOVER_BOUND__){
      window.__BZ_RESULT_POPOVER_BOUND__=true;
      document.addEventListener('click',evt=>{
        if(evt.target.closest('#resultProcessDetailPopover')||evt.target.closest('#resultTaskContextMenu')||evt.target.closest('.v20-task')||evt.target.closest('.v20-gap-segment')||evt.target.closest('.v20-maintenance'))return;closeTaskContextMenu();
        hideResultDetailCard();
      });
      window.addEventListener('resize',hideResultDetailCard);
    }
    return card;
  }
  function hideResultDetailCard(){
    closeTaskContextMenu();
    const card=$('#resultProcessDetailPopover');
    if(!card)return;
    card.classList.remove('show','arrow-top','arrow-bottom');
    card.setAttribute('aria-hidden','true');
    card.innerHTML='';
    $$('.v20-task.active,.v20-gap-segment.active,.v20-maintenance.active').forEach(el=>el.classList.remove('active'));
  }
  function showResultDetailCard(title,sections,anchorEl){
    const card=ensureResultDetailPopover();
    if(!card||!anchorEl)return;
    const normalized=Array.isArray(sections)&&sections.length&&sections[0]?.rows?sections:[{title:'',rows:Array.isArray(sections)?sections:[]}];
    const sectionHtml=normalized.map(section=>{
      const rows=(section.rows||[]).map(row=>{
        const rowClass=['process-detail-card-row',row.wide?'wide':'',row.noWrap?'no-wrap':'',row.strong?'strong':''].filter(Boolean).join(' ');
        return `<div class="${rowClass}"><span class="process-detail-card-label">${esc(row.label)}</span><span class="process-detail-card-value${row.wrap?' wrap':''}"${row.title?` title="${esc(row.title)}"`:''}>${esc(row.value)}</span></div>`;
      }).join('');
      const kind=section.kind?` ${esc(section.kind)}`:'';
      return `<section class="result-detail-section${kind}">${section.title?`<div class="result-detail-section-title">${esc(section.title)}</div>`:''}<div class="result-detail-section-grid">${rows}</div></section>`;
    }).join('');
    card.innerHTML=`
      <div class="process-detail-card-head">
        <span>${esc(title)}</span>
        <button type="button" class="process-detail-card-close" id="resultProcessDetailCloseBtn">×</button>
      </div>
      <div class="process-detail-card-body result-detail-card-body">${sectionHtml}</div>`;
    $$('.v20-task.active,.v20-gap-segment.active,.v20-maintenance.active').forEach(el=>el.classList.remove('active'));
    anchorEl.classList.add('active');
    card.classList.add('show');
    card.setAttribute('aria-hidden','false');
    const rect=anchorEl.getBoundingClientRect(),cardWidth=card.offsetWidth||560,cardHeight=card.offsetHeight||420,gap=12,anchorCenter=rect.left+rect.width/2;
    let left=anchorCenter-cardWidth/2;
    left=Math.max(12,Math.min(left,window.innerWidth-cardWidth-12));
    const canShowBelow=rect.bottom+gap+cardHeight<=window.innerHeight-12;
    let top;
    card.classList.remove('arrow-top','arrow-bottom');
    if(canShowBelow){top=rect.bottom+gap;card.classList.add('arrow-top')}
    else{top=Math.max(12,rect.top-cardHeight-gap);card.classList.add('arrow-bottom')}
    const arrowLeft=Math.max(18,Math.min(anchorCenter-left,cardWidth-18));
    card.style.setProperty('--arrow-left',arrowLeft+'px');
    card.style.left=left+'px';card.style.top=top+'px';
    $('#resultProcessDetailCloseBtn')?.addEventListener('click',evt=>{evt.stopPropagation();hideResultDetailCard()});
  }
  function calendarAvailable(meta){const win=meta?.win||{};return win.available!==false&&win.type!=='stop'&&win.type!=='holiday'}
  function pointInfo(point,workshop='',preferPreviousEnd=false){
    const numeric=Math.max(0,Number(point)||0),exactBoundary=preferPreviousEnd&&numeric>0&&Math.abs(numeric-Math.round(numeric))<.000001;
    const raw=Math.max(0,Math.min(days.length-.000001,numeric)),dayIndex=Math.max(0,Math.min(days.length-1,exactBoundary?Math.round(numeric)-1:Math.floor(raw))),fraction=exactBoundary?1:Math.max(0,Math.min(1,raw-dayIndex)),meta=calendarTicks(days[dayIndex],workshop),minute=meta.start+fraction*(meta.end-meta.start);
    return {dayIndex,fraction,meta,minute};
  }
  function pointFromDayMinute(dayIndex,minute,workshop=''){
    const idx=Math.max(0,Math.min(days.length-1,dayIndex)),meta=calendarTicks(days[idx],workshop),span=Math.max(1,meta.end-meta.start),fraction=Math.max(0,Math.min(1,(minute-meta.start)/span));
    return idx+fraction;
  }
  function snapPointToBaseShiftStep(rawPoint,workshop='',step=15){
    let info=pointInfo(Math.max(0,Math.min(days.length-.00001,rawPoint)),workshop),day=info.dayIndex,minute=info.minute,guard=0;
    while(day<days.length&&guard++<days.length*2){
      const meta=baseCalendarTicks(days[day],workshop);
      if(calendarAvailable(meta)){
        minute=Math.max(meta.start,minute);
        minute=Math.ceil((minute-.00001)/step)*step;
        if(minute<meta.end-.00001)return pointFromDayMinute(day,minute,workshop);
      }
      day++;if(day>=days.length)break;minute=baseCalendarTicks(days[day],workshop).start;
    }
    return days.length-.00001;
  }
  // V1.9.123：用于“重算后续”的真实最早可用点。与15分钟吸附不同，
  // 有前置换型时必须从上一任务实际结束点直接开始换型，不能先把游标抬到下一个15分钟刻度而制造空白。
  function baseShiftPointAtOrAfter(rawPoint,workshop=''){
    let info=pointInfo(Math.max(0,Math.min(days.length-.00001,rawPoint)),workshop),day=info.dayIndex,minute=info.minute,guard=0;
    while(day<days.length&&guard++<days.length*2){
      const meta=baseCalendarTicks(days[day],workshop);
      if(calendarAvailable(meta)){
        minute=Math.max(meta.start,minute);
        if(minute<meta.end-.00001)return pointFromDayMinute(day,minute,workshop);
      }
      day++;if(day>=days.length)break;minute=baseCalendarTicks(days[day],workshop).start;
    }
    return days.length-.00001;
  }
  function taskWithinBaseShiftInterval(t,device){
    if(!t||!device)return {ok:false,reason:'任务或设备不存在'};
    const start=Number(t.start),end=start+Math.max(.00001,Number(t._baseLen!=null?t._baseLen:t.len)||0),a=pointInfo(start,device.shop),b=pointInfo(end,device.shop,true),meta=baseCalendarTicks(days[a.dayIndex],device.shop);
    if(!calendarAvailable(meta))return {ok:false,reason:`${t.order} · ${t.process} 落在非生产日期`};
    if(a.dayIndex!==b.dayIndex||a.minute<meta.start-.01||b.minute>meta.end+.01)return {ok:false,reason:`${t.order} · ${t.process} 自动重排后进入非班次时间；后续任务只能排在 ${timeText(meta.start)}—${timeText(meta.end)} 有效班次内`};
    return {ok:true,startMinute:a.minute,endMinute:b.minute,meta};
  }
  function captureAdjustTasks(){return loadTasks.map(t=>({...t}))}
  function restoreAdjustTasks(snapshot){loadTasks=(snapshot||[]).map(t=>({...t}))}
  function captureCalendarRules(){try{return JSON.parse(JSON.stringify(resultPendingCalendarRules||{}))}catch(_){return {}}}
  function restoreCalendarRules(snapshot){resultPendingCalendarRules=JSON.parse(JSON.stringify(snapshot||{}))}
  function captureAdjustState(){return {tasks:captureAdjustTasks(),calendar:captureCalendarRules(),logs:resultAdjustmentLogs.map(x=>({...x}))}}
  function restoreAdjustState(snapshot){if(!snapshot)return;restoreCalendarRules(snapshot.calendar||{});restoreAdjustTasks(snapshot.tasks||snapshot);if(Array.isArray(snapshot.logs)){resultAdjustmentLogs.splice(0,resultAdjustmentLogs.length,...snapshot.logs.map(x=>({...x})))}}
  function taskSnapshotsEqual(a,b){
    const aa=a?.tasks||a,bb=b?.tasks||b;if(!Array.isArray(aa)||!Array.isArray(bb)||aa.length!==bb.length)return false;
    const taskEqual=aa.every((t,i)=>{const x=bb[i]||{};return t.device===x.device&&Math.abs((t._baseStart??t.start)-(x._baseStart??x.start))<.00001&&Math.abs((Number(t._durationMinutes)||0)-(Number(x._durationMinutes)||0))<.01});
    if(!taskEqual)return false;
    try{return JSON.stringify(a?.calendar||{})===JSON.stringify(b?.calendar||{})}catch(_){return true}
  }
  function pointToken(point,workshop='',preferPreviousEnd=false){const info=pointInfo(point,workshop,preferPreviousEnd);return {dayIndex:info.dayIndex,minute:info.minute}}
  function captureWorkshopPointTokens(workshop){
    return loadTasks.map((t,index)=>{const d=devices.find(x=>x.code===t.device);if(!d||d.shop!==workshop)return null;const start=taskBaseStart(t),len=Number(t._baseLen!=null?t._baseLen:t.len)||0;return {index,start:pointToken(start,workshop,false),end:pointToken(start+len,workshop,true),duration:Number(t._durationMinutes)||taskDurationMinutes(t,workshop)}}).filter(Boolean);
  }
  function remapWorkshopPointTokens(workshop,tokens){
    (tokens||[]).forEach(token=>{const t=loadTasks[token.index];if(!t)return;const start=pointFromDayMinute(token.start.dayIndex,token.start.minute,workshop),end=pointFromDayMinute(token.end.dayIndex,token.end.minute,workshop);t._baseStart=start;t._baseLen=Math.max(.00001,end-start);t._durationMinutes=token.duration;t.start=start;t.len=t._baseLen;});
  }
  function adjustmentTimeText(){resultAdjustLogClock=(resultAdjustLogClock+1)%60;return new Date().toISOString().slice(0,16).replace('T',' ')}
  function applyOvertimeCalendarRule(workshop,dayIndex,newEndMinute,meta={}){
    const idx=Math.max(0,Math.min(days.length-1,dayIndex)),date=dayKeys[idx],base=baseCalendarWindow(days[idx],workshop),baseStart=minuteOf(base.start||'08:00'),baseEnd=minuteOf(base.end||'18:00'),current=calendarTicks(days[idx],workshop),newEnd=Math.min(1440,Math.max(baseEnd,newEndMinute));
    if(newEnd<=baseEnd+.01)return {changed:false,date,oldEnd:baseEnd,newEnd:baseEnd,oldEndText:timeText(baseEnd),newEndText:timeText(baseEnd),startText:timeText(baseStart)};
    const tokens=captureWorkshopPointTokens(workshop),endText=timeText(newEnd),startText=timeText(baseStart);
    if(!resultPendingCalendarRules[workshop])resultPendingCalendarRules[workshop]={};
    resultPendingCalendarRules[workshop][date]={start:startText,end:endText,type:'special',label:'特殊班次',specialStart:meta.specialStart||timeText(baseEnd),specialEnd:endText,available:true,source:'result-adjust-pending',remark:`排产调整暂存加班：${meta.order||'任务'} ${meta.process||''}`.trim(),shiftName:'特殊班次'};
    remapWorkshopPointTokens(workshop,tokens);
    return {changed:true,date,oldEnd:baseEnd,newEnd,oldEndText:timeText(baseEnd),newEndText:endText,startText,previousEnd:current.end};
  }
  function applyCrossDayOvertimeCalendarRules(workshop,overtime,meta={}){
    const startDay=Math.max(0,Math.min(days.length-1,overtime.dayIndex)),finalDay=Math.max(startDay,Math.min(days.length-1,overtime.finalDayIndex));
    const tokens=captureWorkshopPointTokens(workshop),group=`CROSS-${startDay}-${finalDay}-${String(meta.order||'TASK').replace(/[^A-Za-z0-9_-]/g,'')}`;
    if(!resultPendingCalendarRules[workshop])resultPendingCalendarRules[workshop]={};
    const entries=[];
    for(let d=startDay;d<=finalDay;d++){
      const date=dayKeys[d],base=baseCalendarWindow(days[d],workshop),baseStart=minuteOf(base.start||'08:00'),baseEnd=minuteOf(base.end||'18:00');
      const start=d===startDay?baseStart:0;
      const end=d<finalDay?1440:Math.max(baseEnd,overtime.finalMinute);
      const rule={start:timeText(start),end:timeText(end),type:'special',label:'跨天连续加班（待保存）',available:true,source:'result-adjust-pending',remark:`跨天连续生产：${meta.order||'任务'} ${meta.process||''}`.trim(),shiftName:'跨天加班',crossDayContinuous:true,crossDayGroup:group,crossDayOrder:meta.order||'',crossDayProcess:meta.process||'',crossDayDevice:meta.device||'',crossDayStartDay:startDay,crossDayFinalDay:finalDay,crossDayFinalMinute:overtime.finalMinute};
      resultPendingCalendarRules[workshop][date]=rule;entries.push({workshop,date,rule,dayIndex:d});
    }
    remapWorkshopPointTokens(workshop,tokens);
    return {group,entries,startDate:entries[0]?.date||'',finalDate:entries[entries.length-1]?.date||'',finalEnd:timeText(overtime.finalMinute)};
  }
  function pendingCalendarEntries(){
    const out=[];Object.entries(resultPendingCalendarRules||{}).forEach(([workshop,rules])=>Object.entries(rules||{}).forEach(([date,rule])=>out.push({workshop,date,rule})));return out;
  }
  function removePendingCalendarRule(workshop,date){
    if(!resultPendingCalendarRules?.[workshop]?.[date])return false;
    const tokens=captureWorkshopPointTokens(workshop);delete resultPendingCalendarRules[workshop][date];if(!Object.keys(resultPendingCalendarRules[workshop]).length)delete resultPendingCalendarRules[workshop];remapWorkshopPointTokens(workshop,tokens);return true;
  }
  function reconcilePendingOvertimeRules({logRevert=false}={}){
    const removed=[],entries=pendingCalendarEntries(),crossGroups=new Map();
    entries.filter(x=>x.rule?.crossDayContinuous&&x.rule?.crossDayGroup).forEach(x=>{const g=x.rule.crossDayGroup;if(!crossGroups.has(g))crossGroups.set(g,[]);crossGroups.get(g).push(x)});
    crossGroups.forEach((groupEntries,group)=>{
      const sample=groupEntries[0],rule=sample.rule,task=loadTasks.find(t=>t.order===rule.crossDayOrder&&t.process===rule.crossDayProcess&&(!rule.crossDayDevice||t.device===rule.crossDayDevice)),device=task?devices.find(d=>d.code===task.device):null;
      let needed=false;
      if(task&&device&&device.shop===sample.workshop){
        const startInfo=pointInfo(task.start,sample.workshop),endInfo=pointInfo(task.start+task.len,sample.workshop,true),base=baseCalendarWindow(days[startInfo.dayIndex],sample.workshop),baseEnd=minuteOf(base.end||'18:00');
        needed=endInfo.dayIndex>startInfo.dayIndex||(endInfo.dayIndex===startInfo.dayIndex&&endInfo.minute>baseEnd+.01);
      }
      if(!needed){
        const tokens=captureWorkshopPointTokens(sample.workshop);groupEntries.forEach(({workshop,date,rule:r})=>{delete resultPendingCalendarRules?.[workshop]?.[date];removed.push({workshop,date,oldEnd:r.end,crossDay:true})});if(resultPendingCalendarRules[sample.workshop]&&!Object.keys(resultPendingCalendarRules[sample.workshop]).length)delete resultPendingCalendarRules[sample.workshop];remapWorkshopPointTokens(sample.workshop,tokens);
      }
    });
    pendingCalendarEntries().filter(x=>!x.rule?.crossDayContinuous).forEach(({workshop,date,rule})=>{
      const dayIndex=dayKeys.indexOf(date);if(dayIndex<0)return;
      const base=baseCalendarWindow(days[dayIndex],workshop),baseEnd=minuteOf(base.end||'18:00');let maxEnd=baseEnd;
      loadTasks.forEach(t=>{const device=devices.find(d=>d.code===t.device);if(!device||device.shop!==workshop)return;const endInfo=pointInfo(t.start+t.len,workshop,true);if(endInfo.dayIndex===dayIndex)maxEnd=Math.max(maxEnd,endInfo.minute)});
      const needed=Math.ceil(maxEnd/15)*15;
      if(needed<=baseEnd+.01){const oldEnd=rule.end;removePendingCalendarRule(workshop,date);removed.push({workshop,date,oldEnd});return}
      const neededText=timeText(Math.min(1440,needed));if(rule.end!==neededText){const tokens=captureWorkshopPointTokens(workshop);rule.end=neededText;remapWorkshopPointTokens(workshop,tokens)}
    });
    if(logRevert&&removed.length){removed.forEach(x=>resultAdjustmentLogs.unshift({time:adjustmentTimeText().slice(0,16),order:'车间日历',process:x.workshop,mode:'取消加班建议',beforeDevice:'—',afterDevice:'—',beforeTime:'—',afterTime:'—',reason:'任务已调整回常规班次范围',impact:`${x.date} ${x.workshop} 不再需要${x.crossDay?'跨天连续加班':'延时班次'}，时间轴恢复原车间日历`,calendar:`撤销待写入特殊班次（原计划至 ${x.oldEnd}）`,operator:(window.BZCurrentUser?.displayName||'—'),version:'待保存',status:'未保存'}))}
    return removed;
  }
  function persistPendingCalendarRules(){
    const entries=pendingCalendarEntries();
    entries.forEach(({workshop,date,rule})=>{
      const label=rule.crossDayContinuous?'跨天连续加班':'排产调整加班',remark=rule.crossDayContinuous?'排产结果人工确认跨天连续生产后回写':'排产结果人工调整保存并校验通过后回写';
      window.BZCalendarPage?.applyAdjustmentOvertime?.(workshop,date,rule.start,rule.end,{label,order:rule.crossDayOrder||'人工排程调整',process:rule.crossDayProcess||'',user:(window.BZCurrentUser?.displayName||'—'),time:adjustmentTimeText(),remark});
      if(!window.BZCalendarPage?.applyAdjustmentOvertime)window.BZWorkshopCalendar?.setDateRule?.(workshop,date,{...rule,label,source:'result-adjust'});
    });
    return entries;
  }
  function taskMesStatus(t){return window.BZMesPushState?.statusForTask?.(t)||'pending'}
  function taskAdjustLockReason(t){
    if(isSnapshotView())return resultMode()==='preview'?'预排结果只读':'历史版本只读';
    if(devices.find(device=>device.code===t.device)?.retired)return '原设备已停用';
    if(t.dispatchStatus)return `已关联 MES 派工批次 ${t.dispatchBatch||''}，请到下发记录核对`;
    if(t.tone==='started'||['running','in_progress'].includes(t.status))return '任务正在生产，已保留设备和计划时段';
    if(taskMesStatus(t)==='pushed')return '已下发 MES：已进入现场执行链路，如需调整应通过 MES 计划变更流程处理';
    return '';
  }
  function taskEditableForAdjust(t){return !taskAdjustLockReason(t)}
  function taskBaseStart(t){return Number(t._baseStart!=null?t._baseStart:t.start)||0}
  function taskDurationMinutes(t,workshop=''){
    const own=Number(t._durationMinutes);
    return Math.max(1,Math.round(Number.isFinite(own)&&own>0?own:scheduledGapMinutes(taskBaseStart(t),taskBaseStart(t)+(Number(t._baseLen)||Number(t.len)||0),workshop)||scheduledGapMinutes(t.start,t.start+t.len,workshop)||1));
  }
  function taskTaktConfig(t){
    const model=window.BZProcessModel,route=model?.routeForOrder?.(t.order),variant=model?.variantForOrder?.(t.order,route),map=variant?.config?.takt||{};
    const raw=String(t.process||''),simple=raw.replace(/正面|反面|单面|双面|自动|复合|高速/g,'');
    const key=Object.keys(map).find(k=>raw===k||raw.includes(k)||k.includes(raw)||simple.includes(k)||k.includes(simple));
    return key?{key,takt:map[key],route,variant}:null;
  }
  function taskDurationFromTakt(t,device){
    const cfg=taskTaktConfig(t),fallback=taskDurationMinutes(t,device?.shop||'');
    if(!cfg?.takt)return {minutes:fallback,rate:'未维护',prep:0,source:'当前排程时长',key:String(t.process||'')};
    const rateText=String(cfg.takt.rate||''),prep=Math.max(0,Number(cfg.takt.prep)||0),match=rateText.replace(/,/g,'').match(/([0-9]+(?:\.[0-9]+)?)/),rate=match?Number(match[1]):0;
    if(!rate||!rateText.includes('/小时'))return {minutes:fallback,rate:rateText||'按设备能力',prep,source:cfg.takt.source||'工艺模型',key:cfg.key};
    let workMinutes;
    if(rateText.includes('款/小时'))workMinutes=60/rate;
    else workMinutes=(Math.max(0,Number(t.qty)||0)/rate)*60;
    if(!Number.isFinite(workMinutes)||workMinutes<=0)return {minutes:fallback,rate:rateText,prep,source:cfg.takt.source||'工艺模型',key:cfg.key};
    const minutes=Math.max(15,Math.ceil((workMinutes+prep)/15)*15);
    return {minutes,rate:rateText,prep,source:cfg.takt.source||'工艺模型',key:cfg.key};
  }
  function configuredCandidateDevices(t){
    const current=devices.find(d=>d.code===t.device),sameShop=devices.filter(d=>!d.retired&&(!current||d.shop===current.shop));
    const model=window.BZProcessModel;
    const route=model?.routeForOrder?.(t.order),variant=model?.variantForOrder?.(t.order,route),map=variant?.config?.devices||{};
    const process=String(t.process||'').replace(/正面|反面|单面|双面|自动|复合|高速/g,'');
    let key=Object.keys(map).find(k=>t.process===k||String(t.process||'').includes(k)||k.includes(String(t.process||''))||process.includes(k)||k.includes(process));
    let codes=key?[...(map[key]||[])]:[];
    if(!codes.length){
      codes=[...new Set(loadTasks.filter(x=>x.process===t.process||String(x.process||'').includes(process)||process.includes(String(x.process||''))).map(x=>x.device))];
    }
    if(!codes.includes(t.device))codes.unshift(t.device);
    const allowed=new Set(codes);
    const list=sameShop.filter(d=>allowed.has(d.code));
    return list.length?list:[current].filter(device=>device&&!device.retired);
  }
  function snapPointToStep(rawPoint,workshop='',step=15){
    let info=pointInfo(Math.max(0,Math.min(days.length-.00001,rawPoint)),workshop),day=info.dayIndex,meta=info.meta;
    while(day<days.length&&!calendarAvailable(meta)){day++;if(day>=days.length)return days.length-.00001;meta=calendarTicks(days[day],workshop)}
    let minute=Math.round(info.minute/step)*step;
    minute=Math.max(meta.start,Math.min(meta.end-step,minute));
    if(minute<meta.start)minute=meta.start;
    return pointFromDayMinute(day,minute,workshop);
  }
  function placementPredecessor(task,device,startPoint){
    if(!task||!device)return null;
    const list=loadTasks.filter(t=>t!==task&&t.device===device.code).sort((a,b)=>taskBaseStart(a)-taskBaseStart(b));
    let prev=null;
    for(const item of list){
      if(taskBaseStart(item)<=startPoint+.000001)prev=item;else break;
    }
    return prev;
  }
  function swapPlacementPredecessor(task,anchor,device){
    if(!task||!anchor||!device)return null;
    const order=loadTasks.filter(t=>t.device===device.code).sort((a,b)=>taskBaseStart(a)-taskBaseStart(b)),a=order.indexOf(task),b=order.indexOf(anchor);
    if(a<0||b<0)return placementPredecessor(task,device,anchor.start);
    [order[a],order[b]]=[order[b],order[a]];
    const pos=order.indexOf(task);
    return pos>0?order[pos-1]:null;
  }
  /*
    V1.9.111：加班预览按“换型节点 + 任务”作为一个排程块计算。
    这里故意使用当天原始分钟数，不先调用 advanceWorkingMinutes 跨到次日；
    因为用户把任务拖到当日班次尾部时，系统应先判断“是否建议当天加班”，
    而不是因为前置换型占时就提前滚到第二天，导致临时预览班次、换型条和任务条不一致。
  */
  function placementPreview(task,startPoint,device,options={}){
    if(!task||!device)return null;
    const requested=pointInfo(startPoint,device.shop),meta=requested.meta,duration=Math.max(1,Math.round(Number(options.durationMinutes)||taskDurationMinutes(task,device.shop)));
    const predecessor=options.predecessor===undefined?placementPredecessor(task,device,startPoint):options.predecessor;
    const setupMinutes=changeoverMinutesBetween(predecessor,task,device,true,startPoint,'placement');
    let dayIndex=requested.dayIndex,startMinute=requested.minute,setupDayIndex=null,setupStartMinute=null,setupEndMinute=null;
    if(!predecessor&&setupMinutes>0){
      startMinute=Math.max(startMinute,calendarTicks(days[dayIndex],device.shop).start+setupMinutes);
      setupDayIndex=dayIndex;setupEndMinute=startMinute;setupStartMinute=startMinute-setupMinutes;
    }else if(predecessor&&setupMinutes>0){
      const prevEnd=pointInfo(predecessor.start+predecessor.len,device.shop,true);
      if(prevEnd.dayIndex===dayIndex){
        startMinute=Math.max(startMinute,prevEnd.minute+setupMinutes);
        setupDayIndex=dayIndex;setupEndMinute=startMinute;setupStartMinute=startMinute-setupMinutes;
      }else if(prevEnd.dayIndex<dayIndex){
        const targetMeta=calendarTicks(days[dayIndex],device.shop),lead=Math.max(0,startMinute-targetMeta.start),prevMeta=calendarTicks(days[prevEnd.dayIndex],device.shop),prevRemain=calendarAvailable(prevMeta)?Math.max(0,prevMeta.end-prevEnd.minute):0;
        if(lead>=setupMinutes){
          setupDayIndex=dayIndex;setupEndMinute=startMinute;setupStartMinute=startMinute-setupMinutes;
        }else if(prevRemain>=setupMinutes){
          setupDayIndex=prevEnd.dayIndex;setupStartMinute=prevEnd.minute;setupEndMinute=prevEnd.minute+setupMinutes;
        }else{
          let intermediate=-1;
          for(let d=prevEnd.dayIndex+1;d<dayIndex;d++){const m=calendarTicks(days[d],device.shop);if(calendarAvailable(m)&&m.end-m.start>=setupMinutes){intermediate=d;break}}
          if(intermediate>=0){const im=calendarTicks(days[intermediate],device.shop);setupDayIndex=intermediate;setupStartMinute=im.start;setupEndMinute=im.start+setupMinutes}
          else{startMinute=targetMeta.start+setupMinutes;setupDayIndex=dayIndex;setupStartMinute=targetMeta.start;setupEndMinute=startMinute}
        }
      }
    }
    return {dayIndex,startMinute,duration,requiredEnd:startMinute+duration,meta:calendarTicks(days[dayIndex],device.shop),predecessor,setupMinutes,setupDayIndex,setupStartMinute,setupEndMinute};
  }
  function placementOvertimeRequirement(task,startPoint,device,options={}){
    const placement=placementPreview(task,startPoint,device,options);if(!placement)return null;
    const {dayIndex,startMinute,duration,requiredEnd,meta}=placement;
    if(!calendarAvailable(meta)||requiredEnd<=meta.end+.01)return null;
    const newEnd=Math.ceil(requiredEnd/15)*15,base={blocked:false,dayIndex,startMinute,oldEnd:meta.end,newEnd,duration,date:dayKeys[dayIndex],oldEndText:timeText(meta.end),newEndText:timeText(Math.min(1440,newEnd)),requiredEnd,anchorBased:!!options.anchorBased,anchorOrder:options.anchor?.order||'',anchorProcess:options.anchor?.process||'',anchorEndMinute:options.anchorEndMinute,setupMinutes:placement.setupMinutes,setupDayIndex:placement.setupDayIndex,setupStartMinute:placement.setupStartMinute,setupEndMinute:placement.setupEndMinute,predecessorOrder:placement.predecessor?.order||'',predecessorProcess:placement.predecessor?.process||'',intent:options.intent||'time'};
    if(newEnd>1440){
      if(!options.anchorBased&&!options.allowCrossDay)return {...base,blocked:true,reason:'该任务连同前置换型在当天 24:00 前仍无法完成，请改到下一可用日期或确认跨天连续生产'};
      const offset=Math.floor((newEnd-.0001)/1440),finalDayIndex=dayIndex+offset,finalMinute=newEnd-offset*1440;
      if(finalDayIndex>=days.length)return {...base,blocked:true,reason:'按任务锚点和前置换型计算后需要跨出当前排程周期，无法直接生成跨天连续加班'};
      return {...base,crossDay:true,blocked:false,finalDayIndex,finalMinute,finalDate:dayKeys[finalDayIndex],newEndText:`${dayKeys[finalDayIndex]} ${timeText(finalMinute)}`,reason:'按任务锚点和前置换型计算后，当天 24:00 前仍无法完成，需要确认是否跨天加班连续生产'};
    }
    return base;
  }
  function overtimeRequirement(task,startPoint,device){
    // V1.9.130：自由拖动与任务锚点使用同一套加班/跨天预判。
    // 自由落点如果只是超出常规班次，或需要跨 24:00 连续生产，不再先判红色；
    // 只要资源硬约束允许，就保持为可放置状态，松开后再由用户确认加班/跨天连续生产。
    return placementOvertimeRequirement(task,startPoint,device,{anchorBased:false,allowCrossDay:true});
  }
  function predictedAnchoredStart(task,anchor,device,intent){
    if(!task||!anchor||!device)return taskBaseStart(task);
    const predecessor=intent==='swap'?swapPlacementPredecessor(task,anchor,device):anchor;
    const requested=intent==='swap'?anchor.start:anchor.start+anchor.len;
    const placement=placementPreview(task,requested,device,{predecessor});
    if(!placement)return requested;
    const meta=calendarTicks(days[placement.dayIndex],device.shop);
    if(placement.startMinute<=meta.end+.01)return avoidMaintenanceStart(task,pointFromDayMinute(placement.dayIndex,placement.startMinute,device.shop),device);
    return requested;
  }
  function taskAnchorOvertimeRequirement(task,anchor,device,intent){
    if(!task||!anchor||!device||intent==='time')return null;
    const predecessor=intent==='swap'?swapPlacementPredecessor(task,anchor,device):anchor,requested=intent==='swap'?anchor.start:anchor.start+anchor.len,anchorInfo=intent==='swap'?pointInfo(anchor.start,device.shop):pointInfo(anchor.start+anchor.len,device.shop,true);
    return placementOvertimeRequirement(task,requested,device,{anchorBased:true,anchor,anchorEndMinute:anchorInfo.minute,predecessor,intent});
  }
  function datetimeValueForTask(task,device){return pointText(taskBaseStart(task),device?.shop||'').replace(' ','T')}
  function parseAdjustDateTime(value,workshop=''){
    const m=String(value||'').match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/);if(!m)return {ok:false,reason:'请选择有效的计划开始时间'};
    const date=`${m[1]}-${m[2]}-${m[3]}`,dayIndex=dayKeys.indexOf(date);if(dayIndex<0)return {ok:false,reason:'计划开始时间超出当前排程周期'};
    const minute=Number(m[4])*60+Number(m[5]),meta=calendarTicks(days[dayIndex],workshop);if(!calendarAvailable(meta))return {ok:false,reason:`${m[2]}-${m[3]} 当前为不可排产日期`};
    if(minute<meta.start)return {ok:false,reason:`计划开始不能早于当天班次 ${timeText(meta.start)}`};
    return {ok:true,dayIndex,minute,meta,date};
  }
  function intervalOverlaps(aStart,aEnd,bStart,bEnd){return aStart<bEnd-.000001&&aEnd>bStart+.000001}
  function maintenanceConflict(deviceCode,start,end){
    const device=devices.find(d=>d.code===deviceCode);if(!device)return null;
    return maintenanceEvents.map(event=>({event,layout:event.device===deviceCode?maintenanceLayout(event,device):null})).find(x=>x.layout&&intervalOverlaps(start,end,x.layout.start,x.layout.end))||null;
  }
  function avoidMaintenanceStart(t,start,device){
    if(!device)return start;
    const duration=taskDurationMinutes(t,device.shop);let current=start,guard=0;
    while(guard++<12){
      const end=advanceWorkingMinutes(current,duration,device.shop),hit=maintenanceConflict(device.code,current,end);
      if(!hit)return current;
      current=snapPointToStep(hit.layout.end,device.shop,15);
    }
    return current;
  }
  function setTaskBase(t,start,device){
    const duration=taskDurationMinutes(t,device?.shop||''),safeStart=avoidMaintenanceStart(t,start,device),end=advanceWorkingMinutes(safeStart,duration,device?.shop||'');
    t._baseStart=safeStart;t._baseLen=Math.max(.00001,end-safeStart);t._durationMinutes=duration;t.start=safeStart;t.len=t._baseLen;
    return {start:safeStart,end};
  }
  function reflowDeviceSchedule(deviceCode,preferredOrder=null){
    const device=devices.find(d=>d.code===deviceCode);if(!device)return {ok:false,reason:'目标设备不存在'};
    const all=loadTasks.filter(t=>t.device===deviceCode),defaultOrder=[...all].sort((a,b)=>taskBaseStart(a)-taskBaseStart(b));
    let list=defaultOrder;
    if(Array.isArray(preferredOrder)&&preferredOrder.length){
      const seen=new Set();list=[];
      preferredOrder.forEach(t=>{if(t&&t.device===deviceCode&&!seen.has(t)){seen.add(t);list.push(t)}});
      defaultOrder.forEach(t=>{if(!seen.has(t)){seen.add(t);list.push(t)}});
    }
    let cursor=0;
    for(const t of list){
      const original=taskBaseStart(t),duration=taskDurationMinutes(t,device.shop),fixed=!taskEditableForAdjust(t);
      if(fixed){
        if(cursor>original+.00001)return {ok:false,reason:`${t.order} · ${t.process} 已冻结，调整会与其时段冲突`};
        const end=advanceWorkingMinutes(original,duration,device.shop);cursor=Math.max(cursor,end);continue;
      }
      let start=Math.max(original,cursor);start=avoidMaintenanceStart(t,start,device);
      const end=advanceWorkingMinutes(start,duration,device.shop);
      t._baseStart=start;t._baseLen=Math.max(.00001,end-start);t._durationMinutes=duration;t.start=start;t.len=t._baseLen;cursor=end;
    }
    return {ok:true};
  }
  function displayedTaskInterval(t,device){
    if(usesSnapshotTime()||t?.mode==='委外'){const start=Number(t.start)||0,end=start+Math.max(0,Number(t.len)||0);return {start,end,duration:Number(t._durationMinutes)||Math.round((end-start)*1440)}}
    const start=Number(t?.start);if(!Number.isFinite(start))return {start:taskBaseStart(t||{}),end:taskBaseStart(t||{})};
    const duration=taskDurationMinutes(t,device?.shop||'');
    // 自动“重算后续”任务已经按正式班次算出真实结束点，不能再用临时加班日历把结束点向非班次时间延伸。
    const end=t?._recalcShiftOnly?start+Math.max(.00001,Number(t._baseLen!=null?t._baseLen:t.len)||0):advanceWorkingMinutes(start,duration,device?.shop||'');
    return {start,end,duration};
  }
  function strictCandidateDeviceCodes(t){
    const model=window.BZProcessModel,route=model?.routeForOrder?.(t.order),variant=model?.variantForOrder?.(t.order,route),map=variant?.config?.devices||{};
    const raw=String(t.process||''),simple=raw.replace(/正面|反面|单面|双面|自动|复合|高速/g,''),key=Object.keys(map).find(k=>raw===k||raw.includes(k)||k.includes(raw)||simple.includes(k)||k.includes(simple));
    const codes=(key?(map[key]||[]):[]).map(v=>String(v||'').trim().split(/\s+/)[0]).filter(code=>devices.some(d=>d.code===code));
    if(codes.length)return [...new Set(codes)];
    const fallback=[...new Set(loadTasks.filter(x=>x===t||x.process===t.process||String(x.process||'').includes(simple)||simple.includes(String(x.process||''))).map(x=>x.device).filter(Boolean))];
    return fallback.length?fallback:[t.device].filter(Boolean);
  }
  function validateTaskDeviceMatch(t){
    const codes=strictCandidateDeviceCodes(t);if(!codes.length||codes.includes(t.device))return {ok:true,codes};
    return {ok:false,codes,reason:`${t.order} · ${t.process} 当前设备 ${t.device} 不在候选设备范围（${codes.join('、')}）`};
  }
  function validateAdjustedDevices(deviceCodes){
    const codes=[...new Set((deviceCodes||[]).filter(Boolean))];
    for(const code of codes){
      const device=devices.find(d=>d.code===code),list=loadTasks.filter(t=>t.device===code).sort((a,b)=>Number(a.start)-Number(b.start));if(!device)continue;
      let prev=null;
      for(const t of list){
        const compat=validateTaskDeviceMatch(t);if(!compat.ok)return compat;
        if(t._recalcShiftOnly){const shiftValid=taskWithinBaseShiftInterval(t,device);if(!shiftValid.ok)return shiftValid}
        const current=displayedTaskInterval(t,device),hit=maintenanceConflict(code,current.start,current.end);
        if(hit)return {ok:false,reason:`${code} 的 ${t.order} · ${t.process} 与${hit.event.label}时段冲突`};
        if(prev&&current.start<prev.end-.00001)return {ok:false,reason:`${code} 的 ${prev.task.order} · ${prev.task.process} 与 ${t.order} · ${t.process} 时间重叠`};
        prev={task:t,...current};
      }
    }
    return {ok:true};
  }
  function validateDeviceChangeoverCapacity(deviceCodes){
    const codes=[...new Set((deviceCodes||[]).filter(Boolean))];
    for(const code of codes){
      const device=devices.find(d=>d.code===code);if(!device||device.shop!=='印刷车间')continue;
      const list=loadTasks.filter(t=>t.device===code).sort((a,b)=>Number(a.start)-Number(b.start));
      for(let i=0;i<list.length-1;i++){
        const prev=list[i],next=list[i+1];
        // 已开工任务及在制缓冲占用的既有换型不在本次人工调整中重新制造；上一版未开始任务按普通未开始任务参与换型校验。
        if(next.tone==='started'||prev.backlogFill||next.backlogFill)continue;
        const model=resultChangeoverModel(prev,next,device),minutes=Math.max(0,Math.round(Number(model?.minutes||0)));if(!minutes)continue;
        const prevInterval=displayedTaskInterval(prev,device),placement=changeoverPlacement(prevInterval.end,next.start,minutes,device.shop);
        if(!placement.fit)return {ok:false,reason:`${code} 的 ${prev.order} · ${prev.process} → ${next.order} · ${next.process} 需要 ${minutes} 分钟前置换型，但当前任务间隙不足`};
      }
    }
    return {ok:true};
  }
  function validateAllProcessDependencies(indexes=null){
    const list=Array.isArray(indexes)?indexes:loadTasks.map((_,i)=>i);
    for(const index of list){const t=loadTasks[index];if(!t)continue;const valid=validateTaskProcessDependency(index);if(!valid.ok)return valid}
    return {ok:true};
  }
  function validateSaveAdjustmentConstraints(){
    const anchors=resultRecalcAnchorIndexes(),scope=anchors.length?resultRecalcScope(anchors):null;
    if(scope){const anchorValid=validateRecalcAnchors(scope);if(!anchorValid.ok)return anchorValid}
    const deviceValid=validateAdjustedDevices(devices.map(d=>d.code));if(!deviceValid.ok)return deviceValid;
    const processValid=validateAllProcessDependencies();if(!processValid.ok)return processValid;
    const setupValid=validateDeviceChangeoverCapacity(devices.map(d=>d.code));if(!setupValid.ok)return setupValid;
    const anchorSet=new Set(anchors);
    for(let i=0;i<loadTasks.length;i++){
      const t=loadTasks[i],device=devices.find(d=>d.code===t?.device);if(!t||!device||!taskEditableForAdjust(t)||anchorSet.has(i))continue;
      // 保存时，非人工锚点任务与“重算后续”口径一致：只能位于正式有效班次，不能借用人工临时加班。
      const shiftValid=taskWithinBaseShiftInterval(t,device);if(!shiftValid.ok)return shiftValid;
    }
    return {ok:true,anchors,scope};
  }
  function validateManualAdjustmentAnchors(extraIndexes=[]){
    const anchors=new Set([...resultRecalcAnchorIndexes(),...(extraIndexes||[]).map(Number).filter(Number.isInteger)]),list=[...anchors];
    for(const index of list){
      const t=loadTasks[index],device=devices.find(d=>d.code===t?.device);if(!t||!device)return {ok:false,reason:'人工调整任务或目标设备不存在'};
      const compat=validateTaskDeviceMatch(t);if(!compat.ok)return compat;
      const interval=displayedTaskInterval(t,device),hit=maintenanceConflict(device.code,interval.start,interval.end);if(hit)return {ok:false,reason:`${t.order} · ${t.process} 与 ${device.code} 的${hit.event.label}时段冲突`};
      const frozen=loadTasks.find((x,j)=>j!==index&&x.device===t.device&&!taskEditableForAdjust(x)&&intervalOverlaps(interval.start,interval.end,...Object.values(displayedTaskInterval(x,device)).slice(0,2)));
      if(frozen)return {ok:false,reason:`${t.order} · ${t.process} 调整后占用了冻结任务 ${frozen.order} · ${frozen.process} 的时段`};
    }
    for(let a=0;a<list.length;a++)for(let b=a+1;b<list.length;b++){
      const x=loadTasks[list[a]],y=loadTasks[list[b]];if(!x||!y||x.device!==y.device)continue;const device=devices.find(d=>d.code===x.device),xi=displayedTaskInterval(x,device),yi=displayedTaskInterval(y,device);
      if(intervalOverlaps(xi.start,xi.end,yi.start,yi.end))return {ok:false,reason:`人工调整锚点 ${x.order} · ${x.process} 与 ${y.order} · ${y.process} 在 ${x.device} 上时间重叠`};
    }
    // 与尚未人工调整、仍可重算的普通任务临时重叠不在此处自动顺延；交给“重算后续”统一处理。
    return {ok:true};
  }
  function syncAdjustDirty(){resultAdjustDirty=!!resultAdjustBase&&!taskSnapshotsEqual(captureAdjustState(),resultAdjustBase)}
  function nextManualVersion(current){
    const m=String(current||'').match(/^(.*-)(\d+)$/);if(!m)return `${current||'V'}-A1`;
    return `${m[1]}${String(Number(m[2])+1).padStart(m[2].length,'0')}`;
  }
  function snapshotTasks(snapshot){return snapshot?.tasks||snapshot||[]}
  function summarizeAdjustment(before,index,fromDevice){
    const oldTasks=snapshotTasks(before),t=loadTasks[index],old=oldTasks[index]||{},device=devices.find(d=>d.code===t.device),oldDevice=devices.find(d=>d.code===fromDevice),changed=loadTasks.reduce((n,x,i)=>{const y=oldTasks[i]||{};return n+((x.device!==y.device||Math.abs(taskBaseStart(x)-(y._baseStart??y.start??0))>.00001)?1:0)},0),otherManual=Math.max(0,changed-1);
    const movedDevice=fromDevice!==t.device,primary=movedDevice?`${t.order} 已由 ${oldDevice?.code||fromDevice} 调整至 ${device?.code||t.device}`:`${t.order} 已调整至 ${pointText(t.start,device?.shop||'')}`;
    return `${primary}${otherManual?` · 当前另有 ${otherManual} 个人工任务锚点`:''} · 其余任务保持原位，待“重算后续”统一校验重排`;
  }
  function addResultAdjustmentLog({index,before,mode='拖动调整',calendar='—',impact=''}){
    const oldTasks=snapshotTasks(before),t=loadTasks[index],old=oldTasks[index]||{},newDevice=devices.find(d=>d.code===t.device),oldDevice=devices.find(d=>d.code===old.device),oldShop=oldDevice?.shop||newDevice?.shop||'',newShop=newDevice?.shop||oldShop;
    const beforeStart=pointText(old._baseStart??old.start??0,oldShop),afterStart=pointText(taskBaseStart(t),newShop);
    const reason=calendar&&calendar!=='—'?'调整后任务超出当天常规班次，生成待保存加班建议':mode.includes('任务互换')?'人工互换同设备任务顺序':mode.includes('插入后排')?'按目标任务锚点插入后排':mode.includes('快速')?'跨日期/资源快速调整':'人工调整时间或资源';
    resultAdjustmentLogs.unshift({time:adjustmentTimeText().slice(0,16),order:t.order,process:t.process,mode,beforeDevice:old.device||'—',afterDevice:t.device||'—',beforeTime:beforeStart,afterTime:afterStart,impact:impact||summarizeAdjustment(before,index,old.device||t.device),calendar,reason,operator:(window.BZCurrentUser?.displayName||'—'),version:'待保存',status:'未保存'});
  }
  function openResultAdjustmentLog(){
    const renderRows=items=>items.map(x=>`<tr><td>${esc(x.time||x.d_create_time||'—')}</td><td><b>${esc(x.order||x.c_business_id||'—')}</b><small>${esc(x.process||'')}</small></td><td>${esc(x.mode||x.c_action_code||'—')}</td><td><b>${esc(x.beforeDevice||'—')}</b><span> → </span><b>${esc(x.afterDevice||'—')}</b></td><td><small>${esc(x.beforeTime||'—')}</small><br><b>${esc(x.afterTime||'—')}</b></td><td>${esc(x.reason||x.c_result_status||'—')}</td><td>${esc(x.impact||'')}</td><td>${esc(x.calendar||'—')}</td><td>${esc(x.operator||x.c_operator_id||'—')}</td><td><span class="result-adjust-log-status saved">${esc(x.status||x.c_result_status||'已保存')}</span><small>${esc(x.version||'—')}</small></td></tr>`).join('');
    // 已保存历史只读取服务端审计；resultAdjustmentLogs 仅用于当前未提交草稿。
    const rows=renderRows([]);
    drawer('排程调整日志','记录每一次人工调整的对象、资源、时间、影响范围以及车间日历回写',`<div class="result-adjust-log-wrap"><table class="result-adjust-log-table"><thead><tr><th>时间</th><th>任务</th><th>调整方式</th><th>资源变化</th><th>计划开始变化</th><th>调整原因</th><th>影响范围</th><th>日历变更</th><th>操作人</th><th>状态/版本</th></tr></thead><tbody>${rows||'<tr><td colspan="10">暂无人工调整记录</td></tr>'}</tbody></table></div>`);
    window.BZApi?.request?.('/aps/audit').then(data=>{const items=(data.items||[]).filter(x=>['TASK_ADJUST','TASK_ROLLBACK','TASK_ADJUST_REQUEST','TASK_ADJUST_APPROVE','TASK_ADJUST_REJECT'].some(code=>String(x.c_action_code||'').includes(code)));const body=document.querySelector('.result-adjust-log-table tbody');if(body&&items.length)body.innerHTML=renderRows(items)}).catch(()=>{});
    if(window.BZApi?.listAdjustmentRequests && (window.BZAccess?.can('TASK_ADJUST_REQUEST') || window.BZAccess?.can('TASK_ADJUST_APPROVE') || !window.BZAccess)){
      window.BZApi.listAdjustmentRequests('pending').then(result=>{
        const requests=result.items||[],host=document.querySelector('#v19DrawerBody');if(!host||!requests.length)return;
        const canApprove=!window.BZAccess||window.BZAccess.can('TASK_ADJUST_APPROVE');
        const rows=requests.map(item=>{const after=typeof item.j_after_data==='string'?(()=>{try{return JSON.parse(item.j_after_data)}catch{return{}}})():item.j_after_data||{};return `<tr><td>${esc(item.d_requested_time||'—')}</td><td><b>${esc(item.c_order_id||'—')}</b><small>${esc(item.c_task_id||'')}</small></td><td>${esc(after.resourceId||'—')}</td><td>${esc(String(after.planStartTime||item.d_requested_start_time||'—').replace('T',' ').slice(0,16))} — ${esc(String(after.planEndTime||item.d_requested_end_time||'—').replace('T',' ').slice(0,16))}</td><td>${esc(item.c_reason||'—')}</td><td>${canApprove?`<button type="button" class="op adjustment-approve" data-id="${esc(item.c_request_id)}">批准</button> <button type="button" class="op adjustment-reject" data-id="${esc(item.c_request_id)}">驳回</button>`:'待计划管理员审批'}</td></tr>`}).join('');
        host.insertAdjacentHTML('afterbegin',`<section class="result-adjust-request-panel"><h3>待审批人工调整</h3><div class="result-adjust-request-table"><table><thead><tr><th>申请时间</th><th>生产订单 / 任务</th><th>设备</th><th>调整时间</th><th>申请原因</th><th>处理</th></tr></thead><tbody>${rows}</tbody></table></div></section>`);
        host.querySelectorAll('.adjustment-approve').forEach(button=>button.onclick=async()=>{button.disabled=true;try{await window.BZApi.approveAdjustment(button.dataset.id,{});toast('人工调整申请已批准并生成正式版本');await window.BZBackendHydration?.refresh?.();closeSurface()}catch(error){button.disabled=false;toast(error.message||'批准人工调整失败')}});
        host.querySelectorAll('.adjustment-reject').forEach(button=>button.onclick=async()=>{const remark=window.prompt('请输入驳回原因（必填）','当前资源或时间不满足生产约束')?.trim();if(!remark)return;button.disabled=true;try{await window.BZApi.rejectAdjustment(button.dataset.id,{remark});toast('人工调整申请已驳回并记录审计');button.closest('tr')?.remove()}catch(error){button.disabled=false;toast(error.message||'驳回人工调整失败')}});
      }).catch(()=>{});
    }
  }
  function enterResultAdjustMode(){
    if(isSnapshotView()){toast(resultMode()==='preview'?'预排结果仅供查看，采纳后可调整正式排产':'历史采纳版本仅供查看，不能调整');return}
    if(window.BZAccess && !window.BZAccess.can('TASK_ADJUST') && !window.BZAccess.can('TASK_ADJUST_REQUEST')){toast('当前账号没有人工调整权限');return}
    resultPendingCalendarRules={};resultViewMode='gantt';normalizeFrontChangeoverSchedule({allowShift:false});resultAdjustMode=true;resultAdjustBase=captureAdjustState();resultAdjustUndo=[];resultAdjustRedo=[];resultAdjustDirty=false;resultAdjustImpact=null;hideResultDetailCard();updateResultHeader();renderLoad();toast('已进入调整排程模式：可拖动任务，也可点击任务直接修改设备与计划开始时间')
  }
  function exitResultAdjustMode(revert=true){
    const hasDraftLogs=resultAdjustmentLogs.some(x=>x.status==='未保存'),hasPendingCalendar=pendingCalendarEntries().length>0;
    if(revert&&resultAdjustBase&&(resultAdjustDirty||hasDraftLogs||hasPendingCalendar)){restoreAdjustState(resultAdjustBase);normalizeFrontChangeoverSchedule({allowShift:false});toast('未保存的排程调整、调整日志及临时加班刻度已撤销，车间日历未发生写入')}
    resultPendingCalendarRules={};resultAdjustMode=false;resultAdjustBase=null;resultAdjustUndo=[];resultAdjustRedo=[];resultAdjustDirty=false;resultAdjustImpact=null;resultDragState=null;updateResultHeader();renderLoad();
  }
  function undoResultAdjust(){
    if(!resultAdjustUndo.length)return;resultAdjustRedo.push(captureAdjustState());restoreAdjustState(resultAdjustUndo.pop());reconcilePendingOvertimeRules();normalizeFrontChangeoverSchedule({allowShift:false});syncAdjustDirty();resultAdjustImpact={text:'已撤销上一步调整；无任务占用的临时加班刻度已自动恢复',kind:'info'};renderLoad();
  }
  function redoResultAdjust(){
    if(!resultAdjustRedo.length)return;resultAdjustUndo.push(captureAdjustState());restoreAdjustState(resultAdjustRedo.pop());reconcilePendingOvertimeRules();normalizeFrontChangeoverSchedule({allowShift:false});syncAdjustDirty();resultAdjustImpact={text:'已恢复上一步调整',kind:'info'};renderLoad();
  }
  function resetResultAdjust(){
    if(!resultAdjustBase)return;resultAdjustUndo.push(captureAdjustState());resultAdjustRedo=[];restoreAdjustState(resultAdjustBase);reconcilePendingOvertimeRules();normalizeFrontChangeoverSchedule({allowShift:false});syncAdjustDirty();resultAdjustImpact={text:'已恢复进入调整模式时的原排程；临时加班刻度已清除，车间日历未写入',kind:'info'};renderLoad();
  }
  function resultRecalcAnchorIndexes(){
    const indexes=new Set();
    resultAdjustmentLogs.filter(x=>x.status==='未保存'&&x.order&&x.order!=='多任务'&&x.order!=='车间日历'&&x.mode!=='重算后续'&&!String(x.mode||'').includes('取消加班')).forEach(log=>{
      const idx=loadTasks.findIndex(t=>t.order===log.order&&t.process===log.process);if(idx>=0)indexes.add(idx);
    });
    // V1.9.126：人工调整锚点以“当前结果相对进入调整模式时的真实差异”为准，
    // 不只依赖日志。这样任务互换/连续多次调整时，所有真正被人工改变的任务都会成为重算锚点。
    if(resultAdjustBase){
      const base=snapshotTasks(resultAdjustBase);loadTasks.forEach((t,i)=>{const b=base[i]||{};if(t.device!==b.device||Math.abs(taskBaseStart(t)-(b._baseStart??b.start??0))>.00001||Math.abs(taskDurationMinutes(t,devices.find(d=>d.code===t.device)?.shop||'')-(Number(b._durationMinutes)||0))>.01)indexes.add(i)});
    }
    return [...indexes];
  }
  // V1.9.130：重算范围按“全部人工调整锚点 → 原/新设备后续 → 同订单后续工序 → 相关设备后续”递归传播。
  // 不再把重算范围限制在最后一次拖动所在设备，也不限制在当前前道/后道视图。
  function resultOrderChainIndexes(order){
    const indexes=loadTasks.map((t,i)=>t?.order===order?i:-1).filter(i=>i>=0);if(indexes.length<2)return indexes;
    // 工艺顺序以标准路线为主；若在制承接任务缺少某道工序（例如覆膜购物袋的烫金补充任务），再用标准工序序号补齐，不能仅依赖展示用 before/after 文本。
    const canonical=['分切','印刷','覆膜','烫金','压痕','折页','配页','锁线','打孔','精装装订','活页装配','制袋','穿绳','裱盒','礼盒成型'];
    const rank=new Map(canonical.map((name,i)=>[name,i]));
    const processRank=process=>{const raw=String(process||'');if(rank.has(raw))return rank.get(raw);const hit=canonical.find(name=>raw.includes(name)||name.includes(raw));return hit?rank.get(hit):999};
    return [...indexes].sort((a,b)=>{const ra=processRank(loadTasks[a]?.process),rb=processRank(loadTasks[b]?.process);return ra-rb||taskBaseStart(loadTasks[a])-taskBaseStart(loadTasks[b])||a-b});
  }
  function resultTaskPredecessorIndex(index){const t=loadTasks[index];if(!t)return -1;const chain=resultOrderChainIndexes(t.order),pos=chain.indexOf(index);return pos>0?chain[pos-1]:-1}
  function resultTaskDownstreamIndexes(index){const t=loadTasks[index];if(!t)return[];const chain=resultOrderChainIndexes(t.order),pos=chain.indexOf(index);return pos>=0?chain.slice(pos+1):[]}
  function resultTaskAbsoluteMinute(index,kind='start'){
    const t=loadTasks[index],device=devices.find(d=>d.code===t?.device);if(!t||!device)return null;const interval=displayedTaskInterval(t,device),point=kind==='end'?interval.end:interval.start,info=pointInfo(point,device.shop,kind==='end');return info.dayIndex*1440+info.minute;
  }
  function resultTaskDependencyPoint(index,device){
    const predecessorIndex=resultTaskPredecessorIndex(index);if(predecessorIndex<0||!device)return 0;const predecessor=loadTasks[predecessorIndex],predDevice=devices.find(d=>d.code===predecessor?.device);if(!predecessor||!predDevice)return 0;
    const end=displayedTaskInterval(predecessor,predDevice).end,info=pointInfo(end,predDevice.shop,true),mapped=pointFromDayMinute(info.dayIndex,info.minute,device.shop);return baseShiftPointAtOrAfter(mapped,device.shop);
  }
  function validateTaskProcessDependency(index){
    const predecessorIndex=resultTaskPredecessorIndex(index);if(predecessorIndex<0)return {ok:true};const t=loadTasks[index],predecessor=loadTasks[predecessorIndex],start=resultTaskAbsoluteMinute(index,'start'),predEnd=resultTaskAbsoluteMinute(predecessorIndex,'end');
    if(start==null||predEnd==null)return {ok:true};if(start+0.01<predEnd)return {ok:false,reason:`${t.order} · ${t.process} 早于前道工序 ${predecessor.process} 完成时间，违反工艺先后约束`};return {ok:true};
  }
  function resultRecalcScope(anchorIndexes){
    const base=snapshotTasks(resultAdjustBase),anchors=new Set(anchorIndexes||[]),cutoffs=new Map(),affectedDevices=new Set(),affectedTasks=new Set(anchors),taskQueue=[...anchors],deviceQueue=[],queuedDevices=new Set(),orderRank=new Map(loadTasks.map((t,i)=>[i,taskBaseStart(t)]));
    const addTask=i=>{if(!Number.isInteger(i)||i<0||i>=loadTasks.length||affectedTasks.has(i))return false;affectedTasks.add(i);taskQueue.push(i);return true};
    const addDevice=(code,point)=>{if(!code||!devices.some(d=>d.code===code)||!Number.isFinite(Number(point)))return;const p=Number(point),old=cutoffs.get(code),lower=old==null||p<old-.00001;if(old==null||lower)cutoffs.set(code,old==null?p:Math.min(old,p));affectedDevices.add(code);if((old==null||lower)&&!queuedDevices.has(code)){deviceQueue.push(code);queuedDevices.add(code)}};
    (anchorIndexes||[]).forEach(i=>{const t=loadTasks[i],b=base[i]||{};if(t)addDevice(t.device,taskBaseStart(t));if(b.device)addDevice(b.device,Number(b._baseStart??b.start??0))});
    let guard=0;
    while((taskQueue.length||deviceQueue.length)&&guard++<loadTasks.length*12+100){
      while(taskQueue.length){
        const i=taskQueue.shift(),t=loadTasks[i];if(!t)continue;addDevice(t.device,taskBaseStart(t));resultTaskDownstreamIndexes(i).forEach(addTask);
      }
      if(deviceQueue.length){
        const code=deviceQueue.shift();queuedDevices.delete(code);const cutoff=cutoffs.get(code)??0;
        loadTasks.forEach((t,i)=>{if(t.device!==code||anchors.has(i)||taskBaseStart(t)<cutoff-.00001)return;addTask(i)});
      }
    }
    const deviceCodes=[...affectedDevices],followerIndexes=[...affectedTasks].filter(i=>!anchors.has(i)&&taskEditableForAdjust(loadTasks[i])).sort((a,b)=>(orderRank.get(a)??0)-(orderRank.get(b)??0)),frozenIndexes=[...affectedTasks].filter(i=>!anchors.has(i)&&!taskEditableForAdjust(loadTasks[i])).sort((a,b)=>(orderRank.get(a)??0)-(orderRank.get(b)??0));
    return {base,anchors,cutoffs,deviceCodes,followerIndexes,frozenIndexes,affectedIndexes:[...affectedTasks],orderRank};
  }
  function promoteRecalcAnchorsToVisiblePlacement(anchorIndexes){
    (anchorIndexes||[]).forEach(i=>{const t=loadTasks[i],device=devices.find(d=>d.code===t?.device);if(!t||!device)return;delete t._recalcShiftOnly;const start=Number.isFinite(Number(t.start))?Number(t.start):taskBaseStart(t),duration=taskDurationMinutes(t,device.shop),end=advanceWorkingMinutes(start,duration,device.shop);t._baseStart=start;t._baseLen=Math.max(.00001,end-start);t._durationMinutes=duration;t.start=start;t.len=t._baseLen});
  }
  function recalcFixedBlocks(deviceCode,scope,movableSet){
    const device=devices.find(d=>d.code===deviceCode),blocks=[];if(!device)return blocks;
    loadTasks.forEach((t,index)=>{if(t.device!==deviceCode||movableSet.has(index))return;const interval=displayedTaskInterval(t,device);blocks.push({kind:'task',task:t,index,start:interval.start,end:interval.end})});
    maintenanceEvents.forEach(event=>{if(event.device!==deviceCode)return;const layout=maintenanceLayout(event,device);if(layout)blocks.push({kind:'maintenance',event,start:layout.start,end:layout.end})});
    return blocks.sort((a,b)=>a.start-b.start||a.end-b.end);
  }
  function previousTaskBlock(blocks,point){let prev=null;for(const b of blocks){if(b.kind==='task'&&b.end<=point+.00001)prev=b;else if(b.start>point+.00001)break}return prev}
  function firstBlockingInterval(blocks,start,end){return blocks.find(b=>intervalOverlaps(start,end,b.start,b.end))||null}
  function firstTaskAtOrAfter(blocks,point){return blocks.find(b=>b.kind==='task'&&b.start>=point-.00001)||null}
  function fitTaskIntoAdjustedGaps(t,device,cutoff,blocks,cursor,index=-1){
    // V1.9.130：除设备可用游标外，同时受同订单前道工序完成时间约束；跨设备也必须先等前道完成。
    const dependencyPoint=index>=0?resultTaskDependencyPoint(index,device):0,duration=taskDurationMinutes(t,device.shop);let probe=baseShiftPointAtOrAfter(Math.max(cutoff,cursor,dependencyPoint),device.shop),guard=0;
    while(guard++<240&&probe<days.length-.00001){
      const probeInfo=pointInfo(probe,device.shop),day=probeInfo.dayIndex,meta=baseCalendarTicks(days[day],device.shop);
      if(!calendarAvailable(meta)){probe=baseShiftPointAtOrAfter(day+1,device.shop);continue}
      let taskStartMinute=Math.max(meta.start,probeInfo.minute),prevBlock=previousTaskBlock(blocks,probe),predecessor=prevBlock?.task||null,setupMinutes=changeoverMinutesBetween(predecessor,t,device,true,probe,'setup'),setupStartMinute=taskStartMinute;
      if(predecessor&&prevBlock){
        const prevEnd=pointInfo(prevBlock.end,device.shop,true);
        if(prevEnd.dayIndex===day){
          if(prevEnd.minute>meta.end+.01){probe=baseShiftPointAtOrAfter(day+1,device.shop);continue}
          if(setupMinutes>0){
            // V1.9.122：有前置换型时，以“换型开始”作为最早占用点，不再先把任务开始吸附到15分钟刻度后反推换型。
            // 例如班次08:00开始、换型50分钟：应排为08:00—08:50，任务08:50开始，而不是任务吸附09:00后反推成08:10—09:00。
            setupStartMinute=Math.max(meta.start,probeInfo.minute,prevEnd.minute);
            taskStartMinute=setupStartMinute+setupMinutes;
          }else{
            taskStartMinute=Math.max(taskStartMinute,prevEnd.minute);
          }
        }else if(setupMinutes>0){
          // 前一任务在更早日期完成时，换型从当前正式班次最早可用点开始，不占用临时加班/非班次时间。
          setupStartMinute=Math.max(meta.start,probeInfo.minute);
          taskStartMinute=setupStartMinute+setupMinutes;
        }
      }else if(setupMinutes>0){
        setupStartMinute=Math.max(meta.start,probeInfo.minute);
        taskStartMinute=setupStartMinute+setupMinutes;
      }
      // V1.9.124：重算后续统一采用分钟级连续计算，不再做15分钟刻度吸附。
      // 无前置换型时，从设备/班次/冻结资源校验后的真实最早可用分钟立即开始；
      // 有前置换型时保持“上一任务结束 → 换型 → 后续任务”连续衔接。
      if(setupMinutes<=0)setupStartMinute=taskStartMinute;
      const taskEndMinute=taskStartMinute+duration;
      // 自动重排任务（含其前置换型占用）必须完整落在同一正式班次内；放不下就跳到下一生产日。
      if(setupStartMinute<meta.start-.01||taskEndMinute>meta.end+.01){probe=baseShiftPointAtOrAfter(day+1,device.shop);continue}
      const setupStart=pointFromDayMinute(day,setupStartMinute,device.shop),start=pointFromDayMinute(day,taskStartMinute,device.shop),end=pointFromDayMinute(day,taskEndMinute,device.shop);
      const hit=firstBlockingInterval(blocks,setupStart,end);
      if(hit){probe=baseShiftPointAtOrAfter(Math.max(hit.end,probe+.00001),device.shop);continue}
      const nextTask=firstTaskAtOrAfter(blocks,end),setupToNext=nextTask?changeoverMinutesBetween(t,nextTask.task,device,false):0;
      if(nextTask&&setupToNext>0){
        const nextInfo=pointInfo(nextTask.start,device.shop),nextMeta=baseCalendarTicks(days[nextInfo.dayIndex],device.shop);let setupFits=false;
        if(nextInfo.dayIndex===day)setupFits=nextInfo.minute-taskEndMinute+.01>=setupToNext;
        else{
          const remainToday=Math.max(0,meta.end-taskEndMinute),leadNext=calendarAvailable(nextMeta)?Math.max(0,nextInfo.minute-nextMeta.start):0;
          setupFits=remainToday+.01>=setupToNext||leadNext+.01>=setupToNext;
          if(!setupFits){for(let d=day+1;d<nextInfo.dayIndex;d++){const mid=baseCalendarTicks(days[d],device.shop);if(calendarAvailable(mid)&&mid.end-mid.start+.01>=setupToNext){setupFits=true;break}}}
        }
        if(!setupFits){probe=baseShiftPointAtOrAfter(Math.max(nextTask.end,probe+.00001),device.shop);continue}
      }
      t.setupMinutes=setupMinutes;t.setupStart=setupStart;t.setupResource=device.code;t.setupPredecessorTaskId=predecessor?.taskId;
      if(t.replanPreparation)t.setupReason='重排工装准备';
      t._recalcShiftOnly=true;t._baseStart=start;t._baseLen=Math.max(.00001,end-start);t._durationMinutes=duration;t.start=start;t.len=t._baseLen;
      return {ok:true,start,end};
    }
    return {ok:false,reason:`${t.order} · ${t.process} 在当前排程周期内找不到满足设备、维护、换型及正式班次约束的可排间隙；自动重排任务不允许进入非班次时间`};
  }
  function validateRecalcAnchors(scope){
    const anchors=[...scope.anchors];
    for(const index of anchors){
      const t=loadTasks[index],device=devices.find(d=>d.code===t?.device);if(!t||!device)return {ok:false,reason:`人工调整锚点资源不存在`};
      const compat=validateTaskDeviceMatch(t);if(!compat.ok)return compat;const dependency=validateTaskProcessDependency(index);if(!dependency.ok)return dependency;
      const interval=displayedTaskInterval(t,device),hit=maintenanceConflict(device.code,interval.start,interval.end);if(hit)return {ok:false,reason:`${t.order} · ${t.process} 调整后与 ${device.code} 的${hit.event.label}时段冲突`};
      const other=loadTasks.find((x,j)=>j!==index&&x.device===t.device&&!taskEditableForAdjust(x)&&intervalOverlaps(interval.start,interval.end,...Object.values(displayedTaskInterval(x,device)).slice(0,2)));
      if(other)return {ok:false,reason:`${t.order} · ${t.process} 调整后占用了冻结任务 ${other.order} · ${other.process} 的时段`};
    }
    for(let a=0;a<anchors.length;a++)for(let b=a+1;b<anchors.length;b++){
      const x=loadTasks[anchors[a]],y=loadTasks[anchors[b]];if(!x||!y||x.device!==y.device)continue;const device=devices.find(d=>d.code===x.device),xi=displayedTaskInterval(x,device),yi=displayedTaskInterval(y,device);if(intervalOverlaps(xi.start,xi.end,yi.start,yi.end))return {ok:false,reason:`人工调整锚点 ${x.order} · ${x.process} 与 ${y.order} · ${y.process} 在 ${x.device} 上时间重叠`};
    }
    return {ok:true};
  }
  function reflowDeviceScheduleAfterCutoff(deviceCode,scope){
    const device=devices.find(d=>d.code===deviceCode);if(!device)return {ok:false,reason:'目标设备不存在'};
    const cutoff=scope.cutoffs.get(deviceCode)??0,movable=scope.followerIndexes.filter(i=>loadTasks[i]?.device===deviceCode&&taskEditableForAdjust(loadTasks[i])&&!scope.anchors.has(i)).sort((a,b)=>(scope.orderRank?.get(a)??Number(loadTasks[a]?.start))-(scope.orderRank?.get(b)??Number(loadTasks[b]?.start))),movableSet=new Set(movable),blocks=recalcFixedBlocks(deviceCode,scope,movableSet);
    let cursor=cutoff;
    for(const index of movable){
      const t=loadTasks[index],compat=validateTaskDeviceMatch(t);if(!compat.ok)return compat;
      const placed=fitTaskIntoAdjustedGaps(t,device,cutoff,blocks,cursor,index);if(!placed.ok)return placed;
      const interval=displayedTaskInterval(t,device);blocks.push({kind:'task',task:t,index,start:interval.start,end:interval.end});blocks.sort((a,b)=>a.start-b.start||a.end-b.end);cursor=interval.end;
    }
    return {ok:true};
  }
  function validateRecalcProcessDependencies(scope){
    for(const index of (scope.affectedIndexes||[])){const valid=validateTaskProcessDependency(index);if(!valid.ok)return valid}return {ok:true};
  }
  function reflowAllAffectedSchedules(scope){
    const maxPass=Math.max(2,scope.deviceCodes.length+2);let lastSignature='';
    for(let pass=0;pass<maxPass;pass++){
      for(const code of scope.deviceCodes){const r=reflowDeviceScheduleAfterCutoff(code,scope);if(!r.ok)return r}
      const signature=scope.followerIndexes.map(i=>{const t=loadTasks[i];return `${i}:${t?.device||''}:${Number(t?.start||0).toFixed(6)}:${Number(t?._baseLen??t?.len??0).toFixed(6)}`}).join('|');
      if(signature===lastSignature)break;lastSignature=signature;
    }
    return validateRecalcProcessDependencies(scope);
  }
  function resultRecalcStats(before,after,scope){
    const a=snapshotTasks(before),b=snapshotTasks(after),changed=[],advanced=[],delayed=[];
    scope.followerIndexes.forEach(i=>{const x=a[i],y=b[i];if(!x||!y)return;const xs=Number(x._baseStart??x.start??0),ys=Number(y._baseStart??y.start??0);if(x.device!==y.device||Math.abs(xs-ys)>.00001){changed.push(i);if(ys<xs-.00001)advanced.push(i);else if(ys>xs+.00001)delayed.push(i)}});
    const calendarBefore=Object.values(before.calendar||{}).reduce((n,r)=>n+Object.keys(r||{}).length,0),calendarAfter=Object.values(after.calendar||{}).reduce((n,r)=>n+Object.keys(r||{}).length,0);
    const changedRisk=changed.filter(i=>loadTasks[i]?.tone==='risk').length;
    return {changed,advanced,delayed,unchanged:Math.max(0,scope.followerIndexes.length-changed.length),calendarBefore,calendarAfter,changedRisk};
  }
  function recalcResultAdjust(){
    if(!resultAdjustMode)return;
    if(!resultAdjustDirty){adjustNotice('请先调整任务，再重算后续');return}
    normalizeFrontChangeoverSchedule({allowShift:false});
    const anchorIndexes=resultRecalcAnchorIndexes();if(!anchorIndexes.length){adjustNotice('未识别到本次人工调整锚点，暂无可重算的后续范围');return}
    const scope=resultRecalcScope(anchorIndexes);if(!scope.deviceCodes.length){adjustNotice('当前车间没有需要重算的受影响设备');return}
    const before=captureAdjustState();
    // V1.9.121：以“用户当前看到的调整结果”作为重算基线。人工调整任务先固化为锚点；自动后续任务严格限制在正式班次内，
    // 后续可调整任务再围绕锚点、冻结任务和维护窗口寻找班次内可排间隙，而不是把人工临时加班当作自动可用产能。
    promoteRecalcAnchorsToVisiblePlacement(anchorIndexes);
    const anchorState=new Map(anchorIndexes.map(i=>[i,{device:loadTasks[i]?.device,start:Number(loadTasks[i]?.start)}]));
    const anchorValid=validateRecalcAnchors(scope);if(!anchorValid.ok){restoreAdjustState(before);normalizeFrontChangeoverSchedule({allowShift:false});adjustNotice(`重算资源校验未通过：${anchorValid.reason}`);return}
    const reflowed=reflowAllAffectedSchedules(scope);if(!reflowed.ok){restoreAdjustState(before);normalizeFrontChangeoverSchedule({allowShift:false});adjustNotice(`重算资源/工艺链校验未通过：${reflowed.reason}`);return}
    reconcilePendingOvertimeRules();normalizeFrontChangeoverSchedule({allowShift:false});
    for(const [i,anchor] of anchorState){const t=loadTasks[i];if(!t||t.device!==anchor.device||Math.abs(Number(t.start)-anchor.start)>.00001){restoreAdjustState(before);normalizeFrontChangeoverSchedule({allowShift:false});adjustNotice(`${t?.order||'已调整任务'} 的人工调整锚点在重算中发生变化，本次重算已取消`);return}}
    const valid=validateAdjustedDevices(scope.deviceCodes);if(!valid.ok){restoreAdjustState(before);normalizeFrontChangeoverSchedule({allowShift:false});adjustNotice(`重算校验未通过：${valid.reason}`);return}
    const candidate=captureAdjustState(),stats=resultRecalcStats(before,candidate,scope);restoreAdjustState(before);normalizeFrontChangeoverSchedule({allowShift:false});
    const deviceNames=scope.deviceCodes.map(code=>{const d=devices.find(x=>x.code===code);return d?`${d.code} ${d.name}`:code}).join('、'),anchorNames=anchorIndexes.map(i=>{const t=loadTasks[i];return t?`${taskOrderLabel(t)} · ${t.process}`:''}).filter(Boolean).join('、');
    const calendarChange=stats.calendarBefore===stats.calendarAfter?`${stats.calendarAfter} 条待保存加班规则保持不变`:`${stats.calendarBefore} → ${stats.calendarAfter} 条待保存加班规则`;
    dialog('重算后续影响预览',`基于全部人工调整锚点递归重算受影响任务 · ${scope.deviceCodes.length} 台设备`,
      `<div class="impact-grid"><div><b>${anchorIndexes.length}</b><span>任务锚点</span></div><div><b>${scope.followerIndexes.length}</b><span>后续可重算任务</span></div><div><b>${stats.changed.length}</b><span>计划时间变化</span></div><div><b>${scope.frozenIndexes.length}</b><span>冻结任务</span></div></div><div class="impact-list"><div><span>重算锚点</span><b>${esc(anchorNames||'—')}</b></div><div><span>影响设备</span><b>${esc(deviceNames||'—')}</b></div><div><span>时间变化</span><b>前移 ${stats.advanced.length} 项 · 后移 ${stats.delayed.length} 项 · 不变 ${stats.unchanged} 项</b></div><div><span>冻结边界</span><b>仅已开工 / 已推送 MES（以及明确人工锁定）的任务保持原位置；上一版未开始任务自动进入本次重算</b></div><div><span>重算基线</span><b>以当前整张甘特图的全部人工调整结果为基线；上一版未开始任务与新增/插单任务统一作为可重排对象，只有已下发 MES 或已开工任务形成执行冻结边界</b></div><div><span>影响传播</span><b>从全部人工锚点同时向原设备、新设备及同订单后续工序递归传播；后续工序所在设备及其后续任务继续纳入重算，直到没有新的受影响任务</b></div><div><span>资源口径</span><b>校验工序候选设备、任务间可用间隙、冻结占用、维护窗口、车间日历与跨设备工艺先后；后续任务保持当前设备与相对顺序，不自动改变工艺顺序</b></div><div><span>班次边界</span><b>除本次人工调整任务锚点外，其余自动重排任务必须完整落在正式有效班次内，不得占用非班次时间或本次临时加班时段</b></div><div><span>约束重算</span><b>优先利用调整后形成的班次内可排间隙，并重新计算设备占用及前置/后续换型时间；所有后续自动任务均按分钟级连续计算，不做15分钟刻度吸附，不人为制造设备空闲</b></div><div><span>风险任务</span><b>${stats.changedRisk} 项风险任务时间发生变化</b></div><div><span>临时加班</span><b>${calendarChange}；临时加班仅服务人工调整锚点，不作为后续任务自动可用产能</b></div><div><span>版本处理</span><b>确认后仅形成待保存调整；点击“保存调整”才生成新排程版本并正式回写加班日历</b></div></div>`,()=>{
        resultAdjustUndo.push(before);if(resultAdjustUndo.length>30)resultAdjustUndo.shift();resultAdjustRedo=[];restoreAdjustState(candidate);
        const impact=stats.changed.length?`已基于全部人工调整锚点重算 ${scope.deviceCodes.length} 台受影响设备：${stats.changed.length} 项时间变化（前移 ${stats.advanced.length} / 后移 ${stats.delayed.length}）`:`全部人工调整影响链已重新校验，当前任务位置无需变化`;const noticeOrders=anchorNames?`生产订单：${anchorNames}`:'';
        resultAdjustmentLogs.unshift({time:adjustmentTimeText().slice(0,16),order:'多任务',process:'后续任务',mode:'重算后续',beforeDevice:'—',afterDevice:'—',beforeTime:'—',afterTime:'—',reason:'人工确认后续计划重新计算',impact:`${impact}；以当前整张甘特图全部人工调整结果为基线，保持人工任务锚点；上一版未开始任务与新增/插单任务统一参与后续优化，影响范围沿原/新设备及同订单后续工序递归传播；仅已下发 MES、已开工或人工锁定任务不移动，其余任务在正式班次内按分钟级可用间隙、候选设备、维护窗口、工艺先后与工装换型连续重算，不做15分钟刻度吸附，不占用临时加班/非班次时间`,calendar:calendarChange,operator:(window.BZCurrentUser?.displayName||'—'),version:'待保存',status:'未保存'});
        const noticeTasks=[...new Set([...anchorIndexes,...stats.changed])].map(i=>loadTasks[i]).filter(Boolean);const noticeHtml=adjustmentTaskNoticeMarkup(noticeTasks);syncAdjustDirty();resultAdjustImpact={text:impact,kind:stats.changed.length?'success':'info'};closeSurface();renderLoad();adjustNotice(`${stats.changed.length?`重算完成：${stats.changed.length} 个后续任务时间已更新，保存调整后生效`:'重算完成：后续任务已校验，无需移动'}${noticeOrders?`；${noticeOrders}`:''}`,'success',noticeHtml);
      });
    const c=$('#v19DialogConfirm');if(c)c.textContent='确认重算后续';
  }
  async function saveResultAdjust(){
    if(!resultAdjustDirty){adjustNotice('当前没有需要保存的排程调整');return}
    reconcilePendingOvertimeRules();normalizeFrontChangeoverSchedule({allowShift:false});
    // V1.9.132：保存调整与“重算后续”使用同一套硬约束校验，不允许仅凭画面位置直接落版。
    // 校验设备候选、设备重叠、维护/冻结占用、正式班次、前置换型空间以及跨设备工艺前后顺序。
    const valid=validateSaveAdjustmentConstraints();if(!valid.ok){adjustNotice(`保存校验未通过：${valid.reason}；请修正任务位置或先执行“重算后续”`);return}
    const pending=pendingCalendarEntries();
    const backendChanges=loadTasks.filter(t=>t.taskId&&t._adjusted);
    const hasDirectAdjust=!window.BZAccess || window.BZAccess.can('TASK_ADJUST');
    const hasAdjustmentRequest=!!window.BZAccess?.can('TASK_ADJUST_REQUEST');
    const backendTime=value=>{const text=String(value||'').trim();return text.includes('T')?text:(text.replace(' ','T').length===16?`${text.replace(' ','T')}:00+08:00`:text)};
    if(!hasDirectAdjust && hasAdjustmentRequest && !backendChanges.length){ adjustNotice('当前调整没有关联到后端任务，无法提交审批申请；请刷新当前正式排产后重试','error'); return; }
    if(backendChanges.length && !hasDirectAdjust && hasAdjustmentRequest){
      const requestedTasks=backendChanges.map(task=>({...task}));
      try {
        for(const task of backendChanges){
          const log=resultAdjustmentLogs.find(item=>item.status==='未保存'&&item.order===task.order&&item.process===task.process);
          await window.BZApi.requestTaskAdjustment(task.taskId,{planStartTime:backendTime(pointText(task.start,task.device||'')),planEndTime:backendTime(pointText(task.start+task.len,task.device||'',true)),resourceId:task.device,reason:log?.reason||`申请调整 ${task.order||'任务'} ${task.process||''}`.trim()});
        }
      } catch(error){ adjustNotice(`调整申请提交失败：${error.message||'人工调整申请接口错误'}`,'error'); return; }
      const requestedNotice=adjustmentTaskNoticeMarkup(requestedTasks);
      // 申请只进入待审批队列，不能把浏览器里的草稿误当作正式排产；恢复到正式快照后退出调整模式。
      restoreAdjustState(resultAdjustBase);
      resultPendingCalendarRules={};resultAdjustMode=false;resultAdjustBase=null;resultAdjustUndo=[];resultAdjustRedo=[];resultAdjustDirty=false;resultAdjustImpact=null;resultDragState=null;updateResultHeader();renderLoad();
      adjustNotice(`已提交 ${requestedTasks.length} 条人工调整申请，等待计划管理员审批；当前正式排产未改变`,'success',requestedNotice);
      return;
    }
    if(backendChanges.length && !hasDirectAdjust){ adjustNotice('当前账号没有保存人工调整的权限；请提交人工调整申请或联系计划管理员','error'); return; }
    if(backendChanges.length&&window.BZApi?.adjustTask){
      try {
        await Promise.all(backendChanges.map(t=>window.BZApi.adjustTask(t.taskId,{planStartTime:backendTime(pointText(t.start,t.device||'')),planEndTime:backendTime(pointText(t.start+t.len,t.device||'',true)),resourceId:t.device,expectedVersion:Number(t.expectedVersion||t.backend?.n_expected_version||1),preview:false})));
      } catch(error){ adjustNotice(`后端保存失败：${error.message||'任务调整接口错误'}`,'error'); return; }
    }
    const savedCalendar=persistPendingCalendarRules();
    version=nextManualVersion(version);const versionText=$('#resultVersionText');if(versionText)versionText.textContent=version;
    loadTasks.forEach(t=>{const d=devices.find(x=>x.code===t.device);if(d&&t._baseStart==null){t._baseStart=t.start;t._baseLen=t.len;t._durationMinutes=taskDurationMinutes(t,d.shop)}});
    const savedLogs=resultAdjustmentLogs.filter(x=>x.status==='未保存');const savedOrderSummary=[...new Set(savedLogs.map(log=>{const task=loadTasks.find(t=>t.order===log.order&&t.process===log.process);return task?taskOrderLabel(task):log.order}).filter(Boolean))].join('、');savedLogs.forEach(x=>{x.status='已保存';x.version=version});
    resultPendingCalendarRules={};officialResultSnapshot=cloneResultSnapshot();resultAdjustMode=false;resultAdjustBase=null;resultAdjustUndo=[];resultAdjustRedo=[];resultAdjustDirty=false;resultAdjustImpact=null;resultDragState=null;updateResultHeader();renderLoad();window.dispatchEvent(new CustomEvent('bz:accepted-version-changed',{detail:{version,reason:'人工甘特调整',adjustmentCount:savedLogs.length}}));window.dispatchEvent(new CustomEvent('bz:result-adjustment-saved',{detail:{version,logs:savedLogs.map(x=>({...x})),calendar:savedCalendar}}));window.dispatchEvent(new CustomEvent('bz:result-context-changed'));const savedNoticeTasks=savedLogs.map(log=>loadTasks.find(t=>t.order===log.order&&t.process===log.process)).filter(Boolean);resultAdjustmentLogs.splice(0,resultAdjustmentLogs.length);adjustNotice(`人工调整已通过资源/工艺硬约束校验并保存为 ${version}；${savedLogs.length} 条调整日志已归档${pending.length?`，${pending.length} 条加班日历已校验并回写`:''}${savedOrderSummary?`；生产订单：${savedOrderSummary}`:''}`,'success',adjustmentTaskNoticeMarkup(savedNoticeTasks));
  }
  function maintenanceLayout(event,device){
    const dayIndex=days.findIndex(day=>day.startsWith(event.date));
    if(dayIndex<0||!device)return null;
    const meta=calendarTicks(days[dayIndex],device.shop),startMinute=minuteOf(event.start),endMinute=minuteOf(event.end);
    if(endMinute<=startMinute)return null;
    const start=pointFromDayMinute(dayIndex,startMinute,device.shop),end=pointFromDayMinute(dayIndex,endMinute,device.shop);
    return {start,end,minutes:Math.max(1,Math.round(endMinute-startMinute)),startMinute,endMinute};
  }
  function maintenanceDurationText(minutes){
    const total=Math.max(0,Math.round(Number(minutes)||0)),h=Math.floor(total/60),m=total%60;
    return h&&m?`${h}小时${m}分`:h?`${h}小时`:`${m}分钟`;
  }
  function durationDisplayText(minutes){
    const total=Math.max(0,Math.round(Number(minutes)||0)),h=Math.floor(total/60),m=total%60;
    const text=h&&m?`${h}小时${m}分`:h?`${h}小时`:`${m}分钟`;
    return `${text}（${total} 分钟）`;
  }
  // V1.9.133：维护/保养甘特条仅显示事件类型；时间段与总时长统一移入详情卡片，避免窄甘特条文字拥挤。
  function renderMaintenanceEvents(device,deviceTasks,layouts){
    return layouts.map(({event,layout})=>{
      const left=axisCss(layout.start,device.shop),width=axisSpanCss(layout.start,layout.end,device.shop);
      const joinsPrev=deviceTasks.some(t=>Math.abs((t.start+t.len)-layout.start)<.0005);
      const joinsNext=deviceTasks.some(t=>Math.abs(t.start-layout.end)<.0005);
      const joinClass=`${joinsPrev?' joins-prev':''}${joinsNext?' joins-next':''}`,dimClass=resultHighlightOrder?' result-maintenance-dimmed':'';
      return `<button type="button" class="v20-maintenance ${event.type}${joinClass}${dimClass}" style="left:${left};width:${width}" data-maintenance-id="${event.id}" title="${event.label} · 点击查看详情" aria-label="${event.label}，点击查看维护详情"><b>${event.label}</b></button>`;
    }).join('');
  }
  function openMaintenanceDetail(event,anchorEl){
    const device=devices.find(d=>d.code===event.device),layout=maintenanceLayout(event,device);if(!device||!layout)return;
    const date=dayKeys[Math.floor(layout.start)],fullStart=`${date} ${event.start}`,fullEnd=`${date} ${event.end}`;
    showResultDetailCard(`${event.label}`,[
      {title:'维护时间',kind:'maintenance-time',rows:[
        {label:'时间段',value:`${fullStart} — ${fullEnd}`,wide:true,noWrap:true,strong:true},
        {label:'总时长',value:`${durationDisplayText(layout.minutes)}`,wide:true,strong:true}
      ]},
      {title:'维护内容',rows:[
        {label:'维护内容',value:event.content,wide:true,wrap:true},
        {label:'触发原因',value:event.reason,wide:true,wrap:true},
        {label:'数据来源',value:event.source,wide:true,wrap:true}
      ]},
      {title:'排产影响',kind:'secondary',rows:[
        {label:'资源约束',value:'该维护时间窗内设备不可排产；生产任务需避开该时段，不与维护事件重叠。',wide:true,wrap:true},
        {label:'排产版本',value:`${resultVersionKind()} ${version}`,wide:true}
      ]}
    ],anchorEl);
  }
  function bindMaintenanceDetails(root){
    $$('[data-maintenance-id]',root).forEach(button=>button.onclick=event=>{
      event.stopPropagation();
      const maintenance=maintenanceEvents.find(item=>item.id===button.dataset.maintenanceId);
      if(maintenance)openMaintenanceDetail(maintenance,button);
    });
  }
  function advanceWorkingMinutes(point,minutes,workshop=''){
    let remain=Math.max(0,Number(minutes)||0),info=pointInfo(point,workshop),day=info.dayIndex,minute=info.minute,guard=0;
    while(remain>.0001&&day<days.length&&guard++<days.length*3){
      const meta=calendarTicks(days[day],workshop);
      if(!calendarAvailable(meta)){day++;if(day>=days.length)return days.length-.000001;minute=calendarTicks(days[day],workshop).start;continue}
      minute=Math.max(meta.start,Math.min(minute,meta.end));
      const available=Math.max(0,meta.end-minute);
      if(remain<=available+.0001)return pointFromDayMinute(day,minute+remain,workshop);
      remain-=available;day++;
      if(day>=days.length)return days.length-.000001;
      minute=calendarTicks(days[day],workshop).start;
    }
    return pointFromDayMinute(day,minute,workshop);
  }
  // 准备时间属于设备占用的一部分。后端同时保存生产开始时间和准备起点；
  // 结果列表的“实际开始/结束”统一展示设备占用起止（准备＋生产），
  // 生产加工起止和分项时长放在次级说明中，避免主时间范围漏掉准备时间。
  function retreatWorkingMinutes(point,minutes,workshop=''){
    let remain=Math.max(0,Number(minutes)||0),info=pointInfo(point,workshop),day=info.dayIndex,minute=info.minute,guard=0;
    while(remain>.0001&&day>=0&&guard++<days.length*3){
      const meta=calendarTicks(days[day],workshop);
      if(!calendarAvailable(meta)){day--;if(day<0)return pointFromDayMinute(0,meta.start,workshop);minute=calendarTicks(days[day],workshop).end;continue}
      minute=Math.min(meta.end,Math.max(meta.start,minute));
      const available=Math.max(0,minute-meta.start);
      if(remain<=available+.0001)return pointFromDayMinute(day,minute-remain,workshop);
      remain-=available;day--;
      if(day<0)return pointFromDayMinute(0,meta.start,workshop);
      minute=calendarTicks(days[day],workshop).end;
    }
    return pointFromDayMinute(day,minute,workshop);
  }
  function startsAtShiftOpening(prev,device,point,prepMinutes,timing){
    if(!Number.isFinite(point))return false;
    const info=pointInfo(point,device.shop),win=baseCalendarWindow(days[info.dayIndex],device.shop);
    if(!win.start||win.available===false)return false;
    const opening=pointFromDayMinute(info.dayIndex,minuteOf(win.start),device.shop);
    if(prev&&prev.start+prev.len>opening+.00001)return false;
    const ready=advanceWorkingMinutes(opening,prepMinutes,device.shop);
    if(timing==='setup')return Math.abs(point-opening)<.00001;
    if(timing==='placement')return point>=opening-.00001&&point<=ready+.00001;
    return Math.abs(point-ready)<.00001;
  }
  function taskOccupiedInterval(t,device){
    const shop=device?.shop||'',productionStart=Number(t?.start),productionEnd=productionStart+Math.max(.00001,Number(t?._baseLen!=null?t._baseLen:t?.len)||0);
    const editing=t?._adjusted&&t.replanPreparation&&!t._recalcShiftOnly;
    const setupMinutes=editing?changeoverMinutesBetween(placementPredecessor(t,device,productionStart),t,device):Math.max(0,Math.round(Number(t?.setupMinutes)||0));
    if(!Number.isFinite(productionStart)||!setupMinutes)return {start:productionStart,end:productionEnd,productionStart,productionEnd,setupMinutes:0,productionMinutes:taskDurationMinutes(t,shop),occupiedMinutes:taskDurationMinutes(t,shop)};
    const samePlacement=t?._recalcShiftOnly||(t?.setupResource===device?.code&&Math.abs(productionStart-t.persistedStart)<.00001);
    const savedStart=samePlacement&&!editing?t?.setupStart:undefined;
    const start=Number.isFinite(savedStart)&&savedStart<=productionStart?savedStart:retreatWorkingMinutes(productionStart,setupMinutes,shop),productionMinutes=taskDurationMinutes(t,shop);
    return {start,end:productionEnd,productionStart,productionEnd,setupMinutes,productionMinutes,occupiedMinutes:productionMinutes+setupMinutes};
  }
  function scheduledGapMinutes(startPoint,endPoint,workshop=''){
    if(endPoint<=startPoint)return 0;
    const startRaw=Math.max(0,Number(startPoint)||0),endRaw=Math.max(0,Number(endPoint)||0),endBoundary=endRaw>0&&Math.abs(endRaw-Math.round(endRaw))<.000001;
    const startDay=Math.max(0,Math.min(days.length-1,Math.floor(Math.min(days.length-.000001,startRaw)))),endDay=Math.max(0,Math.min(days.length-1,endBoundary?Math.round(endRaw)-1:Math.floor(Math.min(days.length-.000001,endRaw))));
    const startFraction=Math.max(0,Math.min(1,startRaw-Math.floor(startRaw))),endFraction=endBoundary?1:Math.max(0,Math.min(1,endRaw-Math.floor(endRaw)));
    if(startDay===endDay){const meta=calendarTicks(days[startDay],workshop);return calendarAvailable(meta)?Math.max(0,(endFraction-startFraction)*(meta.end-meta.start)):0}
    let minutes=0;
    const startMeta=calendarTicks(days[startDay],workshop);if(calendarAvailable(startMeta))minutes+=(1-startFraction)*(startMeta.end-startMeta.start);
    for(let day=startDay+1;day<endDay;day++){const meta=calendarTicks(days[day],workshop);if(calendarAvailable(meta))minutes+=meta.end-meta.start}
    const endMeta=calendarTicks(days[endDay],workshop);if(calendarAvailable(endMeta))minutes+=endFraction*(endMeta.end-endMeta.start);
    return Math.max(0,minutes);
  }
  function changeoverPlacement(prevEnd,nextStart,setupMinutes,workshop=''){
    const a=pointInfo(prevEnd,workshop,true),b=pointInfo(nextStart,workshop);
    if(a.dayIndex===b.dayIndex){
      const gap=Math.max(0,b.minute-a.minute);
      if(gap+0.01<setupMinutes)return {fit:false,shiftMinutes:setupMinutes-gap};
      const start=pointFromDayMinute(b.dayIndex,b.minute-setupMinutes,workshop);
      return {fit:true,start,end:nextStart,touchesPrev:Math.abs(gap-setupMinutes)<.51,touchesNext:true};
    }
    const nextLead=calendarAvailable(b.meta)?Math.max(0,b.minute-b.meta.start):0;
    if(nextLead+0.01>=setupMinutes){
      const start=pointFromDayMinute(b.dayIndex,b.minute-setupMinutes,workshop);
      return {fit:true,start,end:nextStart,touchesPrev:false,touchesNext:true};
    }
    const prevRemain=calendarAvailable(a.meta)?Math.max(0,a.meta.end-a.minute):0;
    if(prevRemain+0.01>=setupMinutes){
      const end=pointFromDayMinute(a.dayIndex,a.minute+setupMinutes,workshop);
      return {fit:true,start:prevEnd,end,touchesPrev:true,touchesNext:false};
    }
    for(let day=a.dayIndex+1;day<b.dayIndex;day++){
      const meta=calendarTicks(days[day],workshop);
      if(calendarAvailable(meta)&&meta.end-meta.start>=setupMinutes){
        const end=pointFromDayMinute(day,meta.start+setupMinutes,workshop);
        return {fit:true,start:pointFromDayMinute(day,meta.start,workshop),end,touchesPrev:false,touchesNext:false};
      }
    }
    return {fit:false,shiftMinutes:Math.max(0,setupMinutes-nextLead)};
  }
  function resetChangeoverBase(){
    const shop='印刷车间',deviceCodes=new Set(devices.filter(device=>device.shop===shop).map(device=>device.code));
    loadTasks.forEach(t=>{
      if(!deviceCodes.has(t.device))return;
      if(t._baseStart==null){t._baseStart=t.start;t._baseLen=t.len;t._durationMinutes=Math.max(1,Math.round(scheduledGapMinutes(t.start,t.start+t.len,shop)))}
      const duration=Math.max(1,Math.round(Number(t._durationMinutes)||scheduledGapMinutes(t._baseStart,t._baseStart+(Number(t._baseLen)||0),shop)||1)),end=advanceWorkingMinutes(t._baseStart,duration,shop);
      t._durationMinutes=duration;t._baseLen=Math.max(.00001,end-t._baseStart);t.start=t._baseStart;t.len=t._baseLen;t._changeoverShiftMinutes=0;
    });
  }
  function shiftTasksForSetup(tasks,fromIndex,minutes,workshop=''){
    const delta=Math.max(0,Math.round(minutes));if(!delta)return;
    for(let i=fromIndex;i<tasks.length;i++){
      const t=tasks[i],duration=Math.max(1,Number(t._durationMinutes)||Math.round(scheduledGapMinutes(t.start,t.start+t.len,workshop))||1),device=devices.find(d=>d.code===t.device);
      let start=advanceWorkingMinutes(t.start,delta,workshop);start=avoidMaintenanceStart(t,start,device);const end=advanceWorkingMinutes(start,duration,workshop);
      t.start=start;t.len=Math.max(.00001,end-start);t._changeoverShiftMinutes=(t._changeoverShiftMinutes||0)+delta;
    }
  }
  function normalizeFrontChangeoverSchedule(options={}){
    if(usesSnapshotTime())return;
    resetChangeoverBase();
    if(options.allowShift===false)return;
    devices.filter(d=>d.shop===resultWorkshopShop()).forEach(device=>{
      const tasks=loadTasks.filter(t=>t.device===device.code).sort((a,b)=>a.start-b.start);
      for(let i=0;i<tasks.length-1;i++){
        const prev=tasks[i],next=tasks[i+1];
        if(next.tone==='started'||prev.backlogFill||next.backlogFill)continue; // 已开工/在制缓冲任务的换型属于既成事实；上一版未开始任务不再按“已发布保护”跳过
        const model=resultChangeoverModel(prev,next,device);
        if(!model||!model.minutes||model.minutes<=0)continue;
        const setupMinutes=Math.max(1,Math.round(model.minutes)),placement=changeoverPlacement(prev.start+prev.len,next.start,setupMinutes,device.shop);
        // V1.9.126：调整模式只识别换型需求，不允许“查看/刷新甘特图”顺带移动未人工调整任务。
        // 只有明确允许自动整理时才可补齐换型缺口；人工调整后的真正后续顺延必须由“重算后续”触发。
        if(!placement.fit&&placement.shiftMinutes>0)shiftTasksForSetup(tasks,i+1,placement.shiftMinutes,device.shop);
      }
    });
  }
  function resultChangeoverModel(prev,next,device,replanning=next?._adjusted||next?._recalcShiftOnly,point=next?.start,timing='production'){
    const prep=next?.replanPreparation;
    if(replanning&&prep){
      const originalSequence=device?.code===prep.originalResource&&(prev?.taskId??null)===prep.originalPredecessor;
      const priorSetupKey=prev?.replanPreparation?.setupKey;
      if(prep.setupKey&&prep.setupKey===priorSetupKey){
        return {minutes:0,short:'无需额外准备',reason:'同产品、同尺寸、同工序连续生产',source:'沿用前一任务的设备设置。',changes:[]};
      }
      const model=originalSequence?null:window.BZProcessModel?.getChangeover?.(prev,next,device);
      const processMinutes=Math.max(0,Math.ceil(Number(prep.processMinutes)||0));
      const switched=prep.hasTooling||!prev||prev.product!==next.product||prev.process!==next.process||
        Boolean(prep.setupKey&&priorSetupKey&&prep.setupKey!==priorSetupKey);
      const deviceMinutes=switched?(Number(prep.equipmentChangeovers?.[device?.code])||0):0;
      const regular=originalSequence?prep.sameSequenceMinutes:processMinutes+Math.max(deviceMinutes,Number(prep.toolMinutes)||0,Number(model?.minutes)||0);
      const opening=originalSequence?(prep.sameSequenceOpeningMinutes??0):0;
      const atOpening=startsAtShiftOpening(prev,device,point,opening,timing);
      const minutes=atOpening?opening:regular;
      const source=atOpening?'开班首项任务免计工序准备和换膜时间。':'工序准备与本次换膜切换用时相加。';
      return {minutes,short:'重排准备',reason:`准备 ${minutes} 分钟`,source,changes:model?.changes||[]};
    }
    // Use the same persisted operation/resource transition rules as CP-SAT.
    // Only use the hydrated value while its original predecessor is intact.
    if(prev&&(next?.setupPredecessorTaskId===prev?.taskId||prev?._initialSetup&&!next?.setupPredecessorTaskId)&&next?.setupResource===device?.code&&Number.isFinite(next.setupMinutes)){
      const minutes=Math.max(0,next.setupMinutes);
      const short=next.setupReason||(prev?._initialSetup?'首次准备':prev?.product!==next?.product?'产品切换调试':'工装/工艺切换');
      const products=prev?._initialSetup?`产品 ${next.product}`:`产品 ${prev.product} → ${next.product}`;
      return {minutes,short,reason:`${short}：${minutes}分钟；${products}`,source:'APS 排程记录，包含本次任务所需的工序准备和工装准备。',changes:[]};
    }
    return window.BZProcessModel?.getChangeover?.(prev,next,device);
  }
  function frontChangeoverLayout(device,prev,next){
    if(device.shop!==resultWorkshopShop()||!prev||!next||next.tone==='started'||prev.backlogFill||next.backlogFill)return null;
    const model=resultChangeoverModel(prev,next,device);
    if(!model||!model.minutes||model.minutes<=0)return null;
    const setupMinutes=Math.max(1,Math.round(model.minutes)),prevEnd=prev.start+prev.len;
    if(!next._adjusted&&Number.isFinite(next.setupStart)&&next.setupResource===device.code&&Math.abs(next.start-next.persistedStart)<.00001&&
       (prev._initialSetup||next.setupPredecessorTaskId===prev.taskId)){
      const setupStart=next.setupStart,setupEnd=next.start,intervalMinutes=Math.round(scheduledGapMinutes(setupStart,setupEnd,device.shop));
      return {prevEnd,gap:setupEnd-prevEnd,intervalMinutes,model,setupMinutes,setupWidth:setupEnd-setupStart,setupStart,setupEnd,
        touchesPrev:Math.abs(setupStart-prevEnd)<.0005,touchesNext:true};
    }
    const placement=changeoverPlacement(prevEnd,next.start,setupMinutes,device.shop);
    const intervalMinutes=Math.max(0,Math.round(scheduledGapMinutes(prevEnd,next.start,device.shop)));
    if(!placement.fit){
      // 调整后尚未重算时，不通过移动后续任务来“制造”换型空间；但换型需求本身必须继续可见。
      // 用紧贴后任务起点的冲突条表示“所需换型尚未腾出空间”，重算后再落到真实连续时段。
      const nextInfo=pointInfo(next.start,device.shop),meta=calendarTicks(days[nextInfo.dayIndex],device.shop),lead=Math.max(0,nextInfo.minute-meta.start),visibleMinutes=Math.max(1,Math.min(setupMinutes,Math.max(1,lead))),setupEnd=next.start;
      let setupStart=lead>0?pointFromDayMinute(nextInfo.dayIndex,Math.max(meta.start,nextInfo.minute-visibleMinutes),device.shop):next.start;
      if(Math.abs(setupEnd-setupStart)<.000001)setupStart=Math.max(0,next.start-.0001);
      return {prevEnd,gap:next.start-prevEnd,intervalMinutes,model,setupMinutes,setupWidth:Math.max(.00001,setupEnd-setupStart),setupStart,setupEnd,touchesPrev:false,touchesNext:true,insufficient:true};
    }
    // V1.9.123：只要相邻任务工装确实发生变化，前置换型节点就必须可见。
    // 不能因为任务之间存在较长空档/跨班次间隔就把换型条隐藏，否则人工调整后会出现“换型消失”。
    const setupStart=placement.start,setupEnd=placement.end,setupWidth=Math.max(.00001,setupEnd-setupStart);
    return {prevEnd,gap:next.start-prevEnd,intervalMinutes,model,setupMinutes,setupWidth,setupStart,setupEnd,touchesPrev:placement.touchesPrev,touchesNext:placement.touchesNext};
  }
  function renderFrontTaskGaps(device,tasks){
    if(device.shop!==resultWorkshopShop()||!tasks.length)return '';
    const sorted=tasks.slice(),parts=[];
    const first=sorted[0];
    if(!first.setupPredecessorTaskId&&first.setupMinutes>0&&Number.isFinite(first.setupStart))sorted.unshift({_initialSetup:true,order:'首次准备',product:first.product,process:first.process,start:first.setupStart,len:0});
    for(let i=0;i<sorted.length-1;i++){
      const prev=sorted[i],next=sorted[i+1];
      if(!resultStatusMatches(resultTaskStatus(next).key))continue;
      const layout=frontChangeoverLayout(device,prev,next);
      if(!layout)continue;
      const {prevEnd,intervalMinutes,model,setupMinutes,setupWidth,setupStart,setupEnd,touchesPrev,touchesNext}=layout;
      const left=axisCss(setupStart,device.shop),width=axisSpanCss(setupStart,setupEnd,device.shop),key=`${device.code}__${i}`;
      const changes=(model.changes||[]).map(t=>`${t.code} · ${t.name}`).join('；');
      const gapPrevEdge=touchesPrev||setupStart<=prevEnd+.000001;
      // 着色只突出生产订单任务；换型节点独立于订单，无论两侧订单是否相同都必须弱化。
      const joinClass=`${touchesPrev?' joins-prev-task':''}${touchesNext?' joins-next-task':''}${gapPrevEdge?' gap-prev-edge':''}`;
      // 换型节点本身不属于生产订单任务。启用订单着色后，所有换型节点都必须透明化，
      // 即使换型节点两侧恰好都是当前着色订单，也不能跟随订单保持正常色。
      const gapDimClass=resultHighlightOrder?' gap-dimmed':'';
      resultGapDetails.set(key,{device,prev,next,start:setupStart,end:setupEnd,minutes:setupMinutes,intervalMinutes,reason:model.reason,short:model.short,source:model.source,changes,resources:model.changes||[],insufficient:intervalMinutes<setupMinutes});
      parts.push(`<button type="button" class="v20-gap-segment${joinClass}${gapDimClass} ${intervalMinutes<setupMinutes?'risk-gap':''}" style="left:${left};width:${width}" data-result-gap="${key}" title="点击查看换型节点：${model.short}｜${setupMinutes} 分钟" aria-label="换型节点：${model.short}，${setupMinutes}分钟"></button>`);
    }
    return parts.join('');
  }
  function resultShiftSummary(){
    const shop=resultWorkshopShop();
    if(usesSnapshotTime())return `${shop} · 按版本保存的任务时间展示（自然时间轴）`;
    return `${shop} · ${shiftDisplay(days[0],shop)} · 设备按首个上班至最后下班连续工作，午间不关机 · 特殊日期自动覆盖`;
  }
  function resultViewSwitchHtml(){
    const ganttOn=resultViewMode==='gantt',listOn=resultViewMode==='list';
    return `<div class="result-view-switch" role="group" aria-label="排产结果显示方式">
      <button type="button" class="result-view-btn ${ganttOn?'on':''}" data-result-view="gantt" title="甘特显示" aria-label="甘特显示" aria-pressed="${ganttOn?'true':'false'}">
        <svg viewBox="0 0 18 18" aria-hidden="true"><path d="M3 3.5h5v3H3zM7 7.5h8v3H7zM4 11.5h7v3H4z"></path></svg>
      </button>
      <button type="button" class="result-view-btn ${listOn?'on':''}" data-result-view="list" title="列表显示" aria-label="列表显示" aria-pressed="${listOn?'true':'false'}">
        <svg viewBox="0 0 18 18" aria-hidden="true"><path d="M3 3.5h2v2H3zM7 3.5h8v2H7zM3 8h2v2H3zM7 8h8v2H7zM3 12.5h2v2H3zM7 12.5h8v2H7z"></path></svg>
      </button>
    </div>`;
  }
  function resultAdjustToolbarHtml(){
    if(!resultAdjustMode)return '';
    return `<div class="result-adjust-toolbar">
      <div class="result-adjust-guide"><span class="result-adjust-chip">调整中</span><b>拖动或点击任务快速调整</b><small>拖动改时间/设备；人工调整只改变所选任务锚点，不自动顺延其他普通任务；上一版未开始任务不形成保护占位，可与新增/插单任务一起参与重算；拖到同设备任务左半区＝吸附开端并互换，右半区＝吸附末端后排；跨多天可直接改资源/时间；加班仅临时预览；调整完成后点击“重算后续”，系统再按当前锚点统一校验间隙、设备、维护、班次、工艺先后与换型；保存校验通过后才回写车间日历</small></div>
      <div class="result-adjust-actions"><button type="button" data-result-adjust-action="undo" ${resultAdjustUndo.length?'':'disabled'}>撤销</button><button type="button" data-result-adjust-action="redo" ${resultAdjustRedo.length?'':'disabled'}>重做</button><button type="button" data-result-adjust-action="reset" ${resultAdjustDirty?'':'disabled'}>恢复原排程</button><button type="button" data-result-adjust-action="recalc">重算后续</button><button type="button" class="primary" data-result-adjust-action="save" ${resultAdjustDirty?'':'disabled'}>保存调整</button></div>
      <div class="result-adjust-live-hint" id="resultAdjustLiveHint">拖动任务后，这里会实时显示可放置位置和冲突原因</div>
    </div>`;
  }
  function resultAdjustImpactHtml(){
    if(!resultAdjustMode||!resultAdjustImpact)return '';
    return `<div class="result-adjust-impact ${resultAdjustImpact.kind||''}"><span>${esc(resultAdjustImpact.text||'')}</span><div><button type="button" data-result-impact-action="undo">撤销本次</button><button type="button" class="primary" data-result-impact-action="confirm">确认调整</button></div></div>`;
  }
  function resultShiftStripHtml(){
    const historical=isSnapshotView();
    const adjustText=resultAdjustMode?'退出调整':'调整排程';
    const filtered=isFilteredResultList();
    return `<div class="v20-workshop-shift-strip"><b>${filtered?'筛选范围':'车间班次'}</b><span>${filtered?'当前版本 · 全部车间':resultShiftSummary()}</span><em>${resultViewMode==='gantt'?(usesSnapshotTime()?'时间轴按版本保存的任务起止时间绘制':'时间轴按每日有效班次起止时间绘制'):'列表按设备占用开始时间排序 · 设备占用=准备＋生产'}</em>${resultViewMode==='gantt'&&!historical?'<button type="button" class="result-adjust-log-entry" data-result-today>今天</button>':''}<button type="button" class="result-adjust-log-entry" data-result-adjust-log title="查看人工调整日志">调整日志</button><button type="button" class="result-adjust-entry ${resultAdjustMode?'on':''}" data-result-adjust-toggle ${historical?'disabled':''}>${adjustText}</button>${resultViewSwitchHtml()}</div>${resultAdjustToolbarHtml()}${resultAdjustImpactHtml()}`;
  }
  function bindResultViewSwitch(root){
    $$('[data-result-view]',root).forEach(button=>button.onclick=()=>{
      const next=button.dataset.resultView==='list'?'list':'gantt';
      if(next===resultViewMode)return;
      if(resultAdjustMode&&next==='list'){toast('调整排程模式仅支持甘特显示');return}
      hideResultDetailCard();resultViewMode=next;renderLoad({focusTimeline:true});
    });
    const today=$('[data-result-today]',root);if(today)today.onclick=focusResultToday;
    const adjustToggle=$('[data-result-adjust-toggle]',root);if(adjustToggle)adjustToggle.onclick=()=>resultAdjustMode?exitResultAdjustMode(true):enterResultAdjustMode();const logBtn=$('[data-result-adjust-log]',root);if(logBtn)logBtn.onclick=openResultAdjustmentLog;
    $$('[data-result-adjust-action]',root).forEach(button=>button.onclick=()=>{
      const action=button.dataset.resultAdjustAction;if(action==='undo')undoResultAdjust();else if(action==='redo')redoResultAdjust();else if(action==='reset')resetResultAdjust();else if(action==='recalc')recalcResultAdjust();else if(action==='save')saveResultAdjust();
    });
    $$('[data-result-impact-action]',root).forEach(button=>button.onclick=()=>{if(button.dataset.resultImpactAction==='undo')undoResultAdjust();else{resultAdjustImpact=null;renderLoad()}});
  }
  function clearResultDragVisuals(root){
    $$('[data-result-device-row]',root).forEach(row=>row.classList.remove('adjust-candidate','adjust-unavailable','adjust-target'));
    $$('.result-drop-marker',root).forEach(marker=>{marker.classList.remove('show','valid','invalid');marker.style.left='0'});
    $$('.v20-task',root).forEach(task=>task.classList.remove('adjust-anchor-swap','adjust-anchor-after'));
    const hint=$('#resultAdjustLiveHint',root);if(hint){hint.classList.remove('valid','invalid');hint.textContent='拖动任务后，这里会实时显示可放置位置和冲突原因'}
  }
  function setAdjustLiveHint(root,text,valid=true){const hint=$('#resultAdjustLiveHint',root);if(!hint)return;hint.textContent=text;hint.classList.toggle('valid',valid);hint.classList.toggle('invalid',!valid)}
  function fixedOverlapAt(deviceCode,start,end,task){
    return loadTasks.find(other=>other!==task&&other.device===deviceCode&&!taskEditableForAdjust(other)&&intervalOverlaps(start,end,other.start,other.start+other.len));
  }
  function previewWallInterval(task,start,device,overtime){
    if(!task||!device)return null;
    if(overtime&&!overtime.blocked){
      const startAbs=(Number(overtime.dayIndex)||0)*1440+(Number(overtime.startMinute)||0);
      const endAbs=overtime.crossDay
        ?(Number(overtime.finalDayIndex)||0)*1440+(Number(overtime.finalMinute)||0)
        :(Number(overtime.dayIndex)||0)*1440+(Number(overtime.requiredEnd)||Number(overtime.startMinute)||0);
      return {start:startAbs,end:Math.max(startAbs,endAbs)};
    }
    const end=advanceWorkingMinutes(start,taskDurationMinutes(task,device.shop),device.shop),a=pointInfo(start,device.shop),b=pointInfo(end,device.shop,true);
    return {start:a.dayIndex*1440+a.minute,end:b.dayIndex*1440+b.minute};
  }
  function taskWallInterval(task,device){
    if(!task||!device)return null;
    const interval=displayedTaskInterval(task,device),a=pointInfo(interval.start,device.shop),b=pointInfo(interval.end,device.shop,true);
    return {start:a.dayIndex*1440+a.minute,end:b.dayIndex*1440+b.minute};
  }
  function fixedOverlapForPreview(deviceCode,start,task,device,overtime){
    const preview=previewWallInterval(task,start,device,overtime);if(!preview)return null;
    return loadTasks.find(other=>{
      if(other===task||other.device!==deviceCode||taskEditableForAdjust(other))return false;
      const otherInterval=taskWallInterval(other,device);return !!otherInterval&&intervalOverlaps(preview.start,preview.end,otherInterval.start,otherInterval.end);
    });
  }
  function findDropAnchor(track,task,deviceCode,pointerClientX,fromDevice,state,freeMarkerClientX){
    // V1.9.109：拖拽预览与最终落点共用同一套“任务锚点”语义。
    // 只要自由绿色落点线会进入某个已有任务的可视范围，就立即提升为任务锚点，
    // 绿色线只能出现在目标任务左/右边界，绝不允许停留在任务条内部。
    const trackRect=track?.getBoundingClientRect?.();if(!trackRect)return null;
    const projectedLeft=pointerClientX-(Number(state?.pointerOffsetPx)||0),projectedRight=projectedLeft+(Number(state?.dragWidthPx)||0),projectedCenter=(projectedLeft+projectedRight)/2;
    const markerX=Number.isFinite(freeMarkerClientX)?freeMarkerClientX:projectedLeft;
    let best=null;
    $$('[data-load-task-index]',track).forEach(btn=>{
      const idx=Number(btn.dataset.loadTaskIndex),other=loadTasks[idx];if(!other||other===task||other.device!==deviceCode)return;
      const rect=btn.getBoundingClientRect();if(rect.width<=0)return;
      const pointerInside=pointerClientX>=rect.left&&pointerClientX<=rect.right;
      const markerInside=markerX>rect.left+.5&&markerX<rect.right-.5;
      const leadingInside=projectedLeft>rect.left+.5&&projectedLeft<rect.right-.5;
      const overlapPx=Math.max(0,Math.min(projectedRight,rect.right)-Math.max(projectedLeft,rect.left));
      const denom=Math.max(1,Math.min(Math.max(1,Number(state?.dragWidthPx)||1),rect.width)),ratio=overlapPx/denom;
      // markerInside 优先级最高：这是页面真正要画绿色竖线的位置，若它落在任务内部必须强制吸附边界。
      // pointerInside/leadingInside 其次；其余仅在拖动条已经形成明显重合时才视作“拖到任务上”。
      if(!markerInside&&!pointerInside&&!leadingInside&&ratio<.20)return;
      const score=(markerInside?8:0)+(leadingInside?5:0)+(pointerInside?4:0)+ratio;
      if(!best||score>best.score)best={target:other,targetIndex:idx,button:btn,rect,ratio,pointerInside,markerInside,leadingInside,score,start:other.start,end:other.start+other.len};
    });
    if(!best)return null;
    const sameDevice=deviceCode===fromDevice,canSwap=sameDevice&&taskEditableForAdjust(best.target),midPx=(best.rect.left+best.rect.right)/2;
    // 同设备可编辑任务：左半区=吸附开端并互换；右半区=吸附末端并后排。
    // 跨设备或目标不可互换时，只允许吸附末端后排。
    const sideX=best.markerInside?markerX:(best.leadingInside?projectedLeft:(best.pointerInside?pointerClientX:projectedCenter));
    best.intent=canSwap&&sideX<=midPx?'swap':'after';
    best.boundaryPoint=best.intent==='swap'?best.start:best.end;
    best.boundaryPx=(best.intent==='swap'?best.rect.left:best.rect.right)-trackRect.left;
    return best;
  }
  function anchorDropBoundary(anchor){
    if(!anchor||!anchor.target)return null;
    const point=Number(anchor.boundaryPoint!=null?anchor.boundaryPoint:(anchor.intent==='swap'?anchor.target.start:anchor.target.start+anchor.target.len));
    return Number.isFinite(point)?point:null;
  }
  function changeoverMinutesBetween(prev,next,device,replanning=true,point=next?.start,timing='production'){
    if(!next||!device||next.mode==='委外')return 0;
    const model=resultChangeoverModel(prev,next,device,replanning,point,timing);
    return Math.max(0,Math.ceil(Number(model?.minutes)||0));
  }
  function previewAnchorStart(task,anchor,device,intent){
    if(!anchor||!device)return taskBaseStart(task);
    return predictedAnchoredStart(task,anchor,device,intent);
  }
  function setDropAnchorVisual(root,anchor,intent){
    $$('.v20-task',root).forEach(x=>x.classList.remove('adjust-anchor-swap','adjust-anchor-after'));
    if(!anchor)return;const idx=loadTasks.indexOf(anchor),btn=$(`[data-load-task-index="${idx}"]`,root);if(btn)btn.classList.add(intent==='swap'?'adjust-anchor-swap':'adjust-anchor-after');
  }
  function commitResultTaskAdjustment(index,targetDeviceCode,startPoint,before,options={}){
    const task=loadTasks[index],targetDevice=devices.find(d=>d.code===targetDeviceCode);if(!task||!targetDevice)return {ok:false,reason:'任务或目标设备不存在'};
    const oldTasks=snapshotTasks(before),oldTask=oldTasks[index]||{},fromDevice=oldTask.device||task.device,from=devices.find(d=>d.code===fromDevice);
    if(fromDevice===targetDeviceCode&&Math.abs((oldTask._baseStart??oldTask.start??taskBaseStart(task))-startPoint)<.00001&&!options.durationMinutes)return {ok:false,reason:'任务位置和设备没有变化'};
    task.device=targetDeviceCode;delete task._recalcShiftOnly;
    task._adjusted=true;
    if(Number(options.durationMinutes)>0)task._durationMinutes=Math.max(1,Math.round(Number(options.durationMinutes)));
    setTaskBase(task,startPoint,targetDevice);
    // V1.9.126：人工调整阶段只移动当前任务本身，不再隐式调用设备级 reflow。
    // 其他普通任务即使形成临时间隙/占位冲突，也保持原计划位置，统一交给“重算后续”处理。
    normalizeFrontChangeoverSchedule({allowShift:false});
    let valid=validateManualAdjustmentAnchors([index]);if(!valid.ok)return {ok:false,reason:valid.reason};
    reconcilePendingOvertimeRules({logRevert:true});normalizeFrontChangeoverSchedule({allowShift:false});valid=validateManualAdjustmentAnchors([index]);if(!valid.ok)return {ok:false,reason:valid.reason};
    const impact=summarizeAdjustment(before,index,fromDevice);
    addResultAdjustmentLog({index,before,mode:options.mode||'拖动调整',calendar:options.calendar||'—',impact});
    syncAdjustDirty();resultAdjustImpact={text:impact+(options.calendar&&options.calendar!=='—'?` · ${options.calendar}`:''),kind:'success'};
    return {ok:true,impact};
  }
  function commitResultTaskAfter(index,anchorIndex,before,options={}){
    const task=loadTasks[index],anchor=loadTasks[anchorIndex];if(!task||!anchor)return {ok:false,reason:'未找到目标任务'};
    const targetDevice=devices.find(d=>d.code===anchor.device),oldTasks=snapshotTasks(before),oldTask=oldTasks[index]||{},fromDevice=oldTask.device||task.device;if(!targetDevice)return {ok:false,reason:'目标设备不存在'};
    if(!configuredCandidateDevices(task).some(d=>d.code===targetDevice.code))return {ok:false,reason:'该设备未配置为此工序的候选设备'};
    task.device=targetDevice.code;delete task._recalcShiftOnly;task._adjusted=true;const anchoredStart=predictedAnchoredStart(task,anchor,targetDevice,'after');setTaskBase(task,anchoredStart,targetDevice);
    // 只建立“排在该任务之后”的人工锚点，不立即挪动后续普通任务。
    normalizeFrontChangeoverSchedule({allowShift:false});let valid=validateManualAdjustmentAnchors([index]);if(!valid.ok)return {ok:false,reason:valid.reason};
    reconcilePendingOvertimeRules({logRevert:true});normalizeFrontChangeoverSchedule({allowShift:false});valid=validateManualAdjustmentAnchors([index]);if(!valid.ok)return {ok:false,reason:valid.reason};
    const impact=`${task.order} 已锚定在 ${anchor.order} · ${anchor.process} 之后，起点按前任务实际结束时间${changeoverMinutesBetween(anchor,task,targetDevice)?' + 换型时间':''}计算；其余后续任务保持原位，待“重算后续”统一重排`;
    addResultAdjustmentLog({index,before,mode:options.mode||'插入后排',calendar:options.calendar||'—',impact});syncAdjustDirty();resultAdjustImpact={text:impact+(options.calendar&&options.calendar!=='—'?` · ${options.calendar}`:''),kind:'success'};return {ok:true,impact};
  }
  function commitResultTaskSwap(index,anchorIndex,before,options={}){
    const task=loadTasks[index],anchor=loadTasks[anchorIndex];if(!task||!anchor)return {ok:false,reason:'未找到互换任务'};if(task.device!==anchor.device)return {ok:false,reason:'跨设备调整请使用“排在后面”或直接修改资源'};if(!taskEditableForAdjust(anchor))return {ok:false,reason:`${anchor.order} 已冻结，不能互换`};
    task._adjusted=true;anchor._adjusted=true; const device=devices.find(d=>d.code===task.device);if(!device)return {ok:false,reason:'目标设备不存在'};
    const order=loadTasks.filter(t=>t.device===device.code).sort((a,b)=>taskBaseStart(a)-taskBaseStart(b)),aPos=order.indexOf(task),bPos=order.indexOf(anchor);if(aPos<0||bPos<0)return {ok:false,reason:'互换任务已发生变化，请重新操作'};
    const aStart=taskBaseStart(task),bStart=taskBaseStart(anchor),firstStart=Math.min(aStart,bStart);delete task._recalcShiftOnly;delete anchor._recalcShiftOnly;const first=aPos<bPos?anchor:task,second=aPos<bPos?task:anchor;const firstPlacement=setTaskBase(first,firstStart,device);const firstEnd=advanceWorkingMinutes(taskBaseStart(first),taskDurationMinutes(first,device.shop),device.shop);const setupMinutes=changeoverMinutesBetween(first,second,device);const secondStart=advanceWorkingMinutes(firstEnd,setupMinutes,device.shop);setTaskBase(second,secondStart,device);[order[aPos],order[bPos]]=[order[bPos],order[aPos]];
    normalizeFrontChangeoverSchedule({allowShift:false});let valid=validateManualAdjustmentAnchors([index,anchorIndex]);if(!valid.ok)return {ok:false,reason:valid.reason};
    reconcilePendingOvertimeRules({logRevert:true});normalizeFrontChangeoverSchedule({allowShift:false});valid=validateManualAdjustmentAnchors([index,anchorIndex]);if(!valid.ok)return {ok:false,reason:valid.reason};
    const impact=`${task.order} 与 ${anchor.order} · ${anchor.process} 已互换顺序；两条任务按各自节拍与换型时间重新连续定位，其余后续任务待“重算后续”统一处理`;
    addResultAdjustmentLog({index,before,mode:options.mode||'任务互换',calendar:options.calendar||'—',impact});syncAdjustDirty();resultAdjustImpact={text:impact+(options.calendar&&options.calendar!=='—'?` · ${options.calendar}`:''),kind:'success'};return {ok:true,impact};
  }
  function applyAnchoredTaskDrop(index,anchorIndex,intent,options={}){
    const before=options.before||captureAdjustState();resultAdjustUndo.push(before);if(resultAdjustUndo.length>30)resultAdjustUndo.shift();resultAdjustRedo=[];
    const result=intent==='swap'?commitResultTaskSwap(index,anchorIndex,before,{...options,mode:options.mode||'任务互换'}):commitResultTaskAfter(index,anchorIndex,before,{...options,mode:options.mode||'插入后排'});
    if(!result.ok){restoreAdjustState(before);resultAdjustUndo.pop();normalizeFrontChangeoverSchedule({allowShift:false});toast(result.reason||'该位置无法放置任务');renderLoad();return false}renderLoad();return true;
  }
  function applyResultTaskDrop(index,targetDeviceCode,startPoint,options={}){
    const before=options.before||captureAdjustState();resultAdjustUndo.push(before);if(resultAdjustUndo.length>30)resultAdjustUndo.shift();resultAdjustRedo=[];
    const result=commitResultTaskAdjustment(index,targetDeviceCode,startPoint,before,options);
    if(!result.ok){restoreAdjustState(before);resultAdjustUndo.pop();normalizeFrontChangeoverSchedule({allowShift:false});toast(result.reason||'该位置无法放置任务');renderLoad();return false}
    renderLoad();return true;
  }
  function requestCrossDayOvertimeAdjustment(index,targetDeviceCode,startData,overtime,mode='拖动调整',options={}){
    const task=loadTasks[index],device=devices.find(d=>d.code===targetDeviceCode),anchor=options.anchorIndex!=null?loadTasks[options.anchorIndex]:null;if(!task||!device||!overtime?.crossDay)return;
    const startMinute=overtime.startMinute??startData.startMinute,startText=timeText(startMinute),anchorBasis=overtime.anchorBased&&anchor,duration=overtime.duration||taskDurationMinutes(task,device.shop),finalText=`${overtime.finalDate} ${timeText(overtime.finalMinute)}`;
    const basisHtml=anchorBasis?`<div><span>任务锚点</span><b>${options.intent==='swap'?`${esc(anchor.order)} 的计划开始 ${timeText(overtime.anchorEndMinute)}`:`${esc(anchor.order)} 的实际结束 ${timeText(overtime.anchorEndMinute)}`}</b></div>`:'';
    const setupDate=overtime.setupDayIndex!=null?dayKeys[overtime.setupDayIndex]:'',setupHtml=overtime.setupMinutes?`<div><span>前置换型</span><b>${overtime.predecessorOrder?`${esc(overtime.predecessorOrder)} → ${esc(task.order)} · `:''}${overtime.setupMinutes} 分钟${overtime.setupStartMinute!=null?` · ${setupDate} ${timeText(overtime.setupStartMinute)}—${timeText(overtime.setupEndMinute)}`:''}</b></div>`:'';
    const extra=Math.max(0,overtime.newEnd-overtime.oldEnd),spanDays=overtime.finalDayIndex-overtime.dayIndex;
    dialog('是否跨天加班连续生产',`${device.shop} · ${overtime.date} → ${overtime.finalDate} · 人工排程调整`,
      `<div class="overtime-cross-warning"><b>当天 24:00 前仍无法完成</b><span>系统已按任务锚点、前置换型和任务节拍计算。若继续调整，需要将该任务按同一生产批次跨过 24:00 连续生产。</span></div><div class="overtime-suggest"><div class="overtime-suggest-main"><span>当前常规班次</span><b>${overtime.oldEndText} 下班</b></div><i>→</i><div class="overtime-suggest-main special"><span>跨天连续加班</span><b>${overtime.date} ${overtime.oldEndText} → ${finalText}</b></div></div><div class="impact-list"><div><span>调整任务</span><b>${esc(task.order)} · ${esc(task.process)}</b></div>${anchor?`<div><span>落点语义</span><b>${options.intent==='swap'?`与 ${esc(anchor.order)} 互换顺序`:`排在 ${esc(anchor.order)} 之后`}</b></div>`:''}${basisHtml}${setupHtml}<div><span>计划开始</span><b>${overtime.date} ${startText}</b></div><div><span>预计完成</span><b>${finalText}</b></div><div><span>连续跨天</span><b>${spanDays} 个日期边界 · 不在 24:00 中断任务</b></div><div><span>需增加加班</span><b>${extra} 分钟（相对当天常规下班）</b></div><div><span>调整口径</span><b>用户确认后，当前日临时延长至 24:00，后续日期从 00:00 接续；连续边界不保留 10px 空白，任务与换型使用同一时间轴</b></div><div><span>正式写入</span><b>仅在点击“保存调整”并通过冲突校验后，跨天加班日历才正式回写</b></div></div>`,()=>{
        const before=captureAdjustState();resultAdjustUndo.push(before);if(resultAdjustUndo.length>30)resultAdjustUndo.shift();resultAdjustRedo=[];
        const cal=applyCrossDayOvertimeCalendarRules(device.shop,overtime,{order:task.order,process:task.process,device:device.code});
        const newStart=pointFromDayMinute(overtime.dayIndex,startMinute,device.shop),calendarText=`${device.shop} ${cal.startDate} ${overtime.oldEndText}→24:00 → ${cal.finalDate} 00:00→${cal.finalEnd}（待保存跨天连续加班）`;
        let result;
        if(options.intent==='swap'&&options.anchorIndex!=null)result=commitResultTaskSwap(index,options.anchorIndex,before,{mode:'任务互换 + 跨天连续加班',calendar:calendarText});
        else if(options.intent==='after'&&options.anchorIndex!=null)result=commitResultTaskAfter(index,options.anchorIndex,before,{mode:'插入后排 + 跨天连续加班',calendar:calendarText});
        else result=commitResultTaskAdjustment(index,targetDeviceCode,newStart,before,{mode:`${mode} + 跨天连续加班`,calendar:calendarText,durationMinutes:options.durationMinutes});
        if(!result.ok){restoreAdjustState(before);resultAdjustUndo.pop();normalizeFrontChangeoverSchedule({allowShift:false});closeSurface();toast(result.reason||'跨天连续加班调整失败');renderLoad();return}
        const finalInfo=pointInfo(task.start,device.shop),strictIntent=options.intent==='after'||!options.intent||options.intent==='time';
        if(strictIntent&&(finalInfo.dayIndex!==overtime.dayIndex||Math.abs(finalInfo.minute-startMinute)>1.01)){restoreAdjustState(before);resultAdjustUndo.pop();normalizeFrontChangeoverSchedule({allowShift:false});closeSurface();toast('调整后的任务开始时间与任务锚点计算不一致，本次调整已撤销');renderLoad();return}
        normalizeFrontChangeoverSchedule({allowShift:false});syncAdjustDirty();const newest=resultAdjustmentLogs.find(x=>x.status==='未保存'&&x.order===task.order);if(newest)newest.calendar=calendarText;
        closeSurface();renderLoad();toast(`已按跨天连续生产临时调整：${cal.startDate} 至 ${cal.finalDate}；保存调整后才正式写入车间日历`);if(options.reopenDetail)reopenTaskDetail(index);
      });
    const c=$('#v19DialogConfirm');if(c)c.textContent='同意跨天连续生产并调整';
  }
  function requestOvertimeAdjustment(index,targetDeviceCode,startData,overtime,mode='拖动调整',options={}){
    const task=loadTasks[index],device=devices.find(d=>d.code===targetDeviceCode);if(!task||!device||!overtime)return;
    const anchor=options.anchorIndex!=null?loadTasks[options.anchorIndex]:null;
    const anchored=overtime.anchorBased?overtime:(anchor&&options.intent&&options.intent!=='time'?taskAnchorOvertimeRequirement(task,anchor,device,options.intent):null)||overtime;
    if(anchored.crossDay){requestCrossDayOvertimeAdjustment(index,targetDeviceCode,startData,anchored,mode,options);return}
    if(anchored.blocked){toast(anchored.reason);return}
    const startMinute=anchored.startMinute??startData.startMinute,startText=timeText(startMinute),dateLabel=anchored.date,extra=Math.max(0,anchored.newEnd-anchored.oldEnd),anchorBasis=anchored.anchorBased&&anchor,duration=anchored.duration||taskDurationMinutes(task,device.shop),plannedEnd=Math.min(1440,anchored.requiredEnd||startMinute+duration);
    const basisHtml=anchorBasis?`<div><span>任务锚点</span><b>${options.intent==='swap'?`${esc(anchor.order)} 的计划开始 ${timeText(anchored.anchorEndMinute)}`:`${esc(anchor.order)} 的实际结束 ${timeText(anchored.anchorEndMinute)}`}</b></div>`:'';
    const setupDate=anchored.setupDayIndex!=null?dayKeys[anchored.setupDayIndex]:'',setupHtml=anchored.setupMinutes?`<div><span>前置换型</span><b>${anchored.predecessorOrder?`${esc(anchored.predecessorOrder)} → ${esc(task.order)} · `:''}${anchored.setupMinutes} 分钟${anchored.setupStartMinute!=null?` · ${setupDate} ${timeText(anchored.setupStartMinute)}—${timeText(anchored.setupEndMinute)}`:''}</b></div>`:'';
    dialog('建议新增当天车间加班',`${device.shop} · ${dateLabel} · 人工排程调整`,
      `<div class="overtime-suggest"><div class="overtime-suggest-main"><span>当前可排时间</span><b>${anchored.oldEndText} 下班</b></div><i>→</i><div class="overtime-suggest-main special"><span>临时预览班次</span><b>${timeText(calendarTicks(days[anchored.dayIndex],device.shop).start)}—${anchored.newEndText}</b></div></div><div class="impact-list"><div><span>调整任务</span><b>${esc(task.order)} · ${esc(task.process)}</b></div>${anchor?`<div><span>落点语义</span><b>${options.intent==='swap'?`与 ${esc(anchor.order)} 互换顺序`:`排在 ${esc(anchor.order)} 之后`}</b></div>`:''}${basisHtml}${setupHtml}<div><span>计划开始</span><b>${dateLabel} ${startText}</b></div><div><span>预计结束</span><b>${dateLabel} ${timeText(plannedEnd)}</b></div><div><span>需增加加班</span><b>${extra} 分钟</b></div><div><span>预览口径</span><b>${anchored.setupMinutes?'先占用换型时间，再按任务节拍计算加工结束；换型与任务共用同一临时加班时间轴':'按任务实际开始与节拍计算加工结束'}</b></div><div><span>当前确认</span><b>先在本次调整页面扩展时间轴并显示特殊刻度，不立即写入车间日历</b></div><div><span>正式写入</span><b>点击“保存调整”并通过冲突校验后，才回写车间日历</b></div></div>`,()=>{
        const before=captureAdjustState();resultAdjustUndo.push(before);if(resultAdjustUndo.length>30)resultAdjustUndo.shift();resultAdjustRedo=[];
        const cal=applyOvertimeCalendarRule(device.shop,anchored.dayIndex,anchored.newEnd,{order:task.order,process:task.process});
        const newStart=pointFromDayMinute(anchored.dayIndex,startMinute,device.shop),calendarText=`${cal.date} ${device.shop} ${cal.oldEndText}→${cal.newEndText}（待保存加班）`;
        let result;
        if(options.intent==='swap'&&options.anchorIndex!=null)result=commitResultTaskSwap(index,options.anchorIndex,before,{mode:`任务互换 + 加班`,calendar:calendarText});
        else if(options.intent==='after'&&options.anchorIndex!=null)result=commitResultTaskAfter(index,options.anchorIndex,before,{mode:`插入后排 + 加班`,calendar:calendarText});
        else result=commitResultTaskAdjustment(index,targetDeviceCode,newStart,before,{mode:`${mode} + 加班`,calendar:calendarText,durationMinutes:options.durationMinutes});
        if(!result.ok){restoreAdjustState(before);resultAdjustUndo.pop();normalizeFrontChangeoverSchedule({allowShift:false});closeSurface();toast(result.reason||'调整失败');renderLoad();return}
        const finalInfo=pointInfo(task.start,device.shop),strictIntent=options.intent==='after'||!options.intent||options.intent==='time';
        if(strictIntent&&(finalInfo.dayIndex!==anchored.dayIndex||Math.abs(finalInfo.minute-startMinute)>1.01)){
          restoreAdjustState(before);resultAdjustUndo.pop();normalizeFrontChangeoverSchedule({allowShift:false});closeSurface();toast('调整后的任务开始时间与任务锚点计算不一致，本次调整已撤销，请重新选择落点');renderLoad();return;
        }
        reconcilePendingOvertimeRules({logRevert:true});normalizeFrontChangeoverSchedule({allowShift:false});syncAdjustDirty();
        const date=dayKeys[finalInfo.dayIndex],draft=resultPendingCalendarRules?.[device.shop]?.[date],draftEnd=draft?.end||timeText(baseCalendarWindow(days[finalInfo.dayIndex],device.shop).end||'18:00');
        const newest=resultAdjustmentLogs.find(x=>x.status==='未保存'&&x.order===task.order);if(newest)newest.calendar=draft?`${date} ${device.shop} ${baseCalendarWindow(days[finalInfo.dayIndex],device.shop).end||'18:00'}→${draftEnd}（待保存加班）`:'—';
        closeSurface();renderLoad();toast(draft?`已临时扩展 ${date} 时间轴至 ${draftEnd}；仅当前页面生效，保存调整后才写入车间日历`:`任务已落回常规班次，临时加班刻度已自动恢复`);if(options.reopenDetail)reopenTaskDetail(index);
      });
    const c=$('#v19DialogConfirm');if(c)c.textContent='临时加班并调整';
  }
  function bindResultDrag(root){
    if(!resultAdjustMode)return;
    const rows=$$('[data-result-device-row]',root),tracks=$$('[data-result-drop-device]',root),taskButtons=$$('[data-load-task-index].adjust-editable',root);
    taskButtons.forEach(button=>{
      button.addEventListener('dragstart',e=>{
        const index=Number(button.dataset.loadTaskIndex),task=loadTasks[index];if(!task||!taskEditableForAdjust(task)){e.preventDefault();return}
        const track=button.closest('.v20-track'),trackRect=track?.getBoundingClientRect(),buttonRect=button.getBoundingClientRect(),currentDevice=devices.find(d=>d.code===task.device),pointerPoint=trackRect?axisPointFromClientX(e.clientX,trackRect,currentDevice?.shop||''):taskBaseStart(task),offsetPoint=pointerPoint-(Number(task.start)||0),candidates=configuredCandidateDevices(task),candidateCodes=new Set(candidates.map(d=>d.code));
        const pointerOffsetPx=Math.max(0,Math.min(buttonRect.width,(Number.isFinite(e.clientX)?e.clientX:buttonRect.left+buttonRect.width/2)-buttonRect.left));
        resultDragState={index,offsetPoint,pointerOffsetPx,dragWidthPx:buttonRect.width,candidateCodes,preview:null,fromDevice:task.device};
        button.classList.add('dragging');e.dataTransfer.effectAllowed='move';try{e.dataTransfer.setData('text/plain',String(index))}catch(_){ }
        rows.forEach(row=>{const code=row.dataset.resultDeviceRow,allowed=candidateCodes.has(code);row.classList.toggle('adjust-candidate',allowed);row.classList.toggle('adjust-unavailable',!allowed)});
        setAdjustLiveHint(root,`正在调整 ${task.order} · ${task.process}；拖到任务左半区＝吸附任务开端并互换顺序；拖到右半区＝吸附任务结束并排在其后`,true);
      });
      button.addEventListener('dragend',()=>{resultDragState=null;clearResultDragVisuals(root);button.classList.remove('dragging')});
    });
    tracks.forEach(track=>{
      track.addEventListener('dragover',e=>{
        if(!resultDragState)return;e.preventDefault();
        const state=resultDragState,task=loadTasks[state.index],deviceCode=track.dataset.resultDropDevice,device=devices.find(d=>d.code===deviceCode),row=track.closest('[data-result-device-row]'),marker=$('.result-drop-marker',track);if(!task||!device)return;
        rows.forEach(r=>r.classList.toggle('adjust-target',r===row));
        const allowed=state.candidateCodes.has(deviceCode),rect=track.getBoundingClientRect(),pointerPoint=axisPointFromClientX(e.clientX,rect,device.shop),raw=pointerPoint-state.offsetPoint;
        let start=snapPointToStep(raw,device.shop,15),provisionalEnd=advanceWorkingMinutes(start,taskDurationMinutes(task,device.shop),device.shop);
        // 自由落点最终会画在 snapped start 对应位置；先拿这个真实预览位置参与命中判断。
        // 只要该位置进入已有任务条，就立刻切换为“任务前/任务后”锚点预览。
        const freeMarkerClientX=axisClientX(start,device.shop,rect);
        let anchor=findDropAnchor(track,task,deviceCode,e.clientX,state.fromDevice,state,freeMarkerClientX),intent=anchor?.intent||'time';
        setDropAnchorVisual(root,anchor?.target||null,intent);
        if(anchor){start=previewAnchorStart(task,anchor.target,device,intent)}
        else{
          const freePlacement=placementPreview(task,start,device);
          if(freePlacement&&freePlacement.startMinute<=freePlacement.meta.end+.01)start=pointFromDayMinute(freePlacement.dayIndex,freePlacement.startMinute,device.shop);
        }
        const beforeMaintenance=start;start=avoidMaintenanceStart(task,start,device);
        const anchorOvertime=anchor?taskAnchorOvertimeRequirement(task,anchor.target,device,intent):null;
        const overtime=anchorOvertime||overtimeRequirement(task,start,device),previewEnd=overtime&&!overtime.blocked?start:advanceWorkingMinutes(start,taskDurationMinutes(task,device.shop),device.shop),fixed=fixedOverlapForPreview(deviceCode,start,task,device,overtime);
        // V1.9.130：自由落点与任务锚点统一按“最终实际任务区间”校验。
        // 旧逻辑在出现加班建议时把 previewEnd 直接扩大到当天末尾，导致拖动条明明未与冻结任务重叠也被误判为红色；
        // 靠近已有任务切换为锚点后又走另一套区间计算，因此颜色会突然变绿。现在统一改为分钟级墙钟区间校验。
        let valid=allowed&&!fixed&&!(overtime?.blocked)&&start<days.length-.00001,reason='';
        if(intent==='swap'&&anchor&&!taskEditableForAdjust(anchor.target)){valid=false;reason=`${anchor.target.order} 已冻结，不能互换`}
        if(!allowed)reason='该设备未配置为此工序的候选设备';else if(fixed)reason=`与已冻结任务 ${fixed.order} · ${fixed.process} 冲突`;else if(overtime?.blocked)reason=overtime.reason;else if(start>=days.length-.00001)reason='超出当前排程时间范围';
        const maintenanceShifted=Math.abs(start-beforeMaintenance)>.00001;
        const boundaryPoint=anchorDropBoundary(anchor),markerPoint=boundaryPoint!=null?boundaryPoint:start;
        state.preview={deviceCode,start,end:previewEnd,valid,reason,overtime,startMinute:overtime?.startMinute??pointInfo(start,device.shop).minute,anchorIndex:anchor?.targetIndex??null,intent,markerPoint};
        if(marker){
          const markerInfo=pointInfo(markerPoint,device.shop,intent==='after');
          // 锚定到已有任务时直接使用目标甘特条真实像素边界，杜绝绿色竖线落在任务条内部。
          if(anchor&&Number.isFinite(anchor.boundaryPx))marker.style.left=`${Math.max(0,Math.min(rect.width,anchor.boundaryPx))}px`;
          else marker.style.left=axisCss(markerPoint,device.shop,intent==='after');
          marker.innerHTML=`<b>${anchor?(intent==='swap'?'任务前 ':'任务后 '):''}${timeText(markerInfo.minute)}</b>`;
          marker.classList.add('show');marker.classList.toggle('valid',valid);marker.classList.toggle('invalid',!valid)
        }
        e.dataTransfer.dropEffect=valid?'move':'none';
        const overtimeHint=overtime&&!overtime.blocked?(overtime.crossDay?` · ${overtime.setupMinutes?`含前置换型 ${overtime.setupMinutes} 分钟，`:''}当天24:00前无法完成，松开后确认是否跨天连续生产至 ${overtime.newEndText}`:` · ${overtime.setupMinutes?`含前置换型 ${overtime.setupMinutes} 分钟，`:''}超出常规班次，先临时显示加班至 ${overtime.newEndText}`):'',anchorHint=anchor?(intent==='swap'?`落在 ${anchor.target.order} 开端：与该任务互换顺序`:`落在 ${anchor.target.order} 结束：排在该任务后面，实际起点按结束时间${changeoverMinutesBetween(anchor.target,task,device)?' + 换型时间':''}计算`):`${device.code} · ${pointText(start,device.shop)}`;
        setAdjustLiveHint(root,valid?`${anchorHint}${maintenanceShifted?' · 已自动避开设备维护时段':''}${overtimeHint} · 松开确认`:`不可放置 · ${reason}`,valid);
      });
      track.addEventListener('drop',e=>{
        if(!resultDragState)return;e.preventDefault();const state=resultDragState,preview=state.preview;
        if(!preview||preview.deviceCode!==track.dataset.resultDropDevice||!preview.valid){toast(preview?.reason||'当前位置不可放置');clearResultDragVisuals(root);return}
        const index=state.index;resultDragState=null;clearResultDragVisuals(root);
        if(preview.overtime){requestOvertimeAdjustment(index,preview.deviceCode,{startMinute:preview.startMinute},preview.overtime,preview.intent==='time'?'拖动调整':preview.intent==='swap'?'任务互换':'插入后排',{intent:preview.intent,anchorIndex:preview.anchorIndex});return}
        if(preview.anchorIndex!=null&&preview.intent!=='time'){applyAnchoredTaskDrop(index,preview.anchorIndex,preview.intent,{mode:preview.intent==='swap'?'任务互换':'插入后排'});return}
        applyResultTaskDrop(index,preview.deviceCode,preview.start,{mode:'拖动调整'});
      });
    });
  }
  let scheduleLoadStatus='loading';
  function renderLoad({focusTimeline=false}={}){
    snapshotGanttRange=null;
    updateResultNavigation();
    if(!days.length&&scheduleLoadStatus!=='ready'&&!isSnapshotView()){
      $('#loadGantt').innerHTML=`<div class="load-empty" role="status">${scheduleLoadStatus==='loading'?'加载中':'排产结果加载失败，请刷新重试'}</div>`;
      return;
    }
    if(!days.length){ const root=$('#loadGantt'); if(root) root.innerHTML=`<div class="load-empty">${resultMode()==='preview'?'该预排版本暂无排产任务':isSnapshotView()?'该排产版本暂无排产任务':'当前正式版本暂无排产任务'}</div>`; return; }
    if(resultViewMode==='list')return renderLoadList();
    return renderLoadGantt(focusTimeline);
  }
  function focusResultToday(){
    const root=$('#loadGantt'),day=$(`[data-result-day="${naturalNow().date}"]`,root);
    if(!day)return;
    const lane=$('.device-head',root).getBoundingClientRect().width;
    root.scrollLeft+=day.getBoundingClientRect().left-root.getBoundingClientRect().left-lane;
  }
  function focusFirstResultTask(){
    const root=$('#loadGantt'),first=root?.querySelector('[data-load-task-index]');
    if(!root||!first||root.scrollWidth<=root.clientWidth)return;
    const rootRect=root.getBoundingClientRect(),taskRect=first.getBoundingClientRect();
    const target=Math.max(0,taskRect.left-rootRect.left-root.clientWidth*.35+root.scrollLeft);
    root.scrollLeft=Math.min(root.scrollWidth-root.clientWidth,target);
  }
  const resultTimeFormatter=new Intl.DateTimeFormat('sv-SE',{
    timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'
  });
  function resultTaskTimes(task,device,occupied){
    const saved=resultAdjustMode?null:task.planTimes,shop=device?.shop||'';
    const format=(at,point,end=false)=>at?resultTimeFormatter.format(new Date(at)):pointText(point,shop,end);
    const setup=saved?.setup||(!occupied.setupMinutes?saved?.start:null);
    return {start:format(setup,occupied.start),end:format(saved?.end,occupied.end,true),
      productionStart:format(saved?.start,occupied.productionStart),productionEnd:format(saved?.end,occupied.productionEnd,true)};
  }
  function resultTaskRows(filterList){
    const byCode=new Map(devices.map(device=>[device.code,device]));
    const filtered=filterList&&hasResultListFilter();
    const workshopCodes=filtered?null:new Set(devices.filter(resultDeviceMatch).map(device=>device.code));
    return loadTasks.flatMap((task,index)=>{
      const state=resultTaskStatus(task);
      if(!resultStatusMatches(state.key))return [];
      if(workshopCodes&&!workshopCodes.has(task.device))return [];
      if(filtered&&((resultListOrderNo&&task.order!==resultListOrderNo)||
          (resultListDeviceCode&&task.device!==resultListDeviceCode)))return [];
      const device=byCode.get(task.device);
      const occupied=taskOccupiedInterval(task,device);
      return [{task,index,device,state,occupied,times:resultTaskTimes(task,device,occupied)}];
    }).sort((a,b)=>a.times.start.localeCompare(b.times.start)||String(a.task.device).localeCompare(String(b.task.device)));
  }
  function resultColumnFilter(id,label,allLabel,placeholder,values,selected,labelFor=value=>value){
    const title=selected?`${label}：${labelFor(selected)}`:`筛选${label}`;
    const panelId=`${id}Menu`;
    const choice=(value,text)=>`<button type="button" data-result-filter-value="${esc(value)}" aria-pressed="${value===selected}" title="${esc(text)}">${esc(text)}</button>`;
    return `${label}<button type="button" id="${id}" class="result-column-filter${selected?' is-active':''}" popovertarget="${panelId}" aria-label="${esc(title)}" title="${esc(title)}"></button>
      <div id="${panelId}" class="result-column-filter-menu" popover>
        <input type="search" aria-label="${placeholder}" placeholder="${placeholder}" autocomplete="off" autofocus>
        <div class="result-column-filter-choices">${choice('',allLabel)}${values.map(value=>choice(value,labelFor(value))).join('')}
          <p class="result-column-filter-empty" role="status" hidden>没有匹配结果</p>
        </div>
      </div>`;
  }
  function bindResultColumnFilters(root){
    const closeMenus=()=>$$('.result-column-filter-menu:popover-open',root).forEach(menu=>menu.hidePopover());
    $('.result-list-table-wrap',root).onscroll=closeMenus;
    $$('.result-column-filter-menu',root).forEach(menu=>{
      const trigger=$(`[popovertarget="${menu.id}"]`,root);
      const input=$('input',menu),choices=$$('[data-result-filter-value]',menu);
      const empty=$('.result-column-filter-empty',menu);
      function search(){
        const terms=input.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
        let matches=0;
        for(const option of choices.slice(1)){
          option.hidden=!terms.every(term=>option.textContent.toLowerCase().includes(term));
          if(!option.hidden)matches++;
        }
        empty.hidden=matches>0;
        empty.textContent=input.value.trim()?'没有匹配结果':'当前版本没有可筛选的任务';
        $('.result-column-filter-choices',menu).scrollTop=0;
      }
      function choose(value){
        if(trigger.id==='resultListOrderFilter')resultListOrderNo=value;
        else resultListDeviceCode=value;
        renderLoad();
        $(`#${trigger.id}`,root)?.focus({preventScroll:true});
      }
      menu.addEventListener('beforetoggle',event=>{
        if(event.newState!=='open')return;
        input.value='';
        search();
        const rect=trigger.getBoundingClientRect();
        const {clientWidth:width,clientHeight:height}=document.documentElement;
        const below=height-rect.bottom-12,above=rect.top-12,up=below<240&&above>below;
        menu.style.left=`${Math.max(8,Math.min(rect.left,width-276))}px`;
        menu.style.top=up?'auto':`${rect.bottom+4}px`;
        menu.style.bottom=up?`${height-rect.top+4}px`:'auto';
        menu.style.maxHeight=`${Math.max(76,up?above:below)}px`;
      });
      input.oninput=search;
      choices.forEach(option=>option.onclick=()=>choose(option.dataset.resultFilterValue));
      menu.onkeydown=event=>{
        if(event.isComposing||event.keyCode===229)return;
        const available=choices.filter(option=>!option.hidden);
        const index=available.indexOf(event.target);
        if(event.key==='Escape'){
          event.preventDefault();
          menu.hidePopover();
          trigger.focus({preventScroll:true});
        }else if(event.key==='ArrowDown'||event.key==='ArrowUp'){
          event.preventDefault();
          const next=index<0?(event.key==='ArrowDown'?0:available.length-1):index+(event.key==='ArrowDown'?1:-1);
          (available[next]||(next<0?input:available[index]))?.focus();
        }else if(event.key==='Enter'&&event.target===input){
          event.preventDefault();
          const match=input.value.trim()?available[1]:available.find(option=>option.getAttribute('aria-pressed')==='true');
          match?.click();
        }
      };
    });
  }
  function renderLoadList(){
    const root=$('#loadGantt');if(!root)return;
    root.onclick=null;
    hideResultDetailCard();resultGapDetails.clear();
    if(resultAdjustMode)normalizeFrontChangeoverSchedule({allowShift:false});
    const taskRows=resultTaskRows(true),filtered=hasResultListFilter();
    const byCode=new Map(devices.map(device=>[device.code,device]));
    const maintenanceRows=resultStatusMatches('maintenance')&&!resultListOrderNo?maintenanceEvents.flatMap(event=>{
      const device=byCode.get(event.device);
      if(!device||(resultListDeviceCode?device.code!==resultListDeviceCode:!resultDeviceMatch(device)))return [];
      const layout=maintenanceLayout(event,device);
      if(!layout)return [];
      const date=dayKeys[Math.floor(layout.start)];
      return [{event,device,times:{start:`${date} ${event.start}`,end:`${date} ${event.end}`}}];
    }):[];
    const rows=[...taskRows,...maintenanceRows].sort((a,b)=>a.times.start.localeCompare(b.times.start));
    const orderNumbers=[...new Set(loadTasks.map(task=>task.order).filter(order=>order&&order!=='—'))].sort();
    const deviceCodes=[...new Set(loadTasks.map(task=>task.device).filter(code=>code&&code!=='—'))].sort();
    const orderHeader=resultColumnFilter('resultListOrderFilter','生产订单','全部订单','搜索生产订单号',orderNumbers,resultListOrderNo);
    const deviceHeader=resultColumnFilter('resultListDeviceFilter','设备','全部设备','搜索设备编码或名称',deviceCodes,resultListDeviceCode,code=>{
      const name=byCode.get(code)?.name;
      return name&&name!==code?`${code} · ${name}`:code;
    });
    const riskCount=taskRows.filter(row=>row.state.key==='risk').length,dispatchedCount=taskRows.filter(row=>row.state.key==='dispatched').length;
    root.innerHTML=`${resultShiftStripHtml()}<div class="result-list-shell">
      <div class="result-list-toolbar">
        <div class="result-list-summary"><b>${taskRows.length}</b><span>项排产任务</span><i></i><span>延期风险 <b class="risk-num">${riskCount}</b></span><i></i><span>已下发 MES <b class="dispatched-num">${dispatchedCount}</b></span>${maintenanceRows.length?`<i></i><span>维护 / 保养 <b>${maintenanceRows.length}</b></span>`:''}</div>
      </div>
      <div class="result-list-table-wrap">
        <table class="result-list-table"><colgroup><col style="width:12%"><col style="width:14%"><col style="width:18%"><col style="width:10%"><col style="width:14%"><col style="width:8%"><col style="width:11%"><col style="width:11%"><col style="width:8%"><col style="width:6%"></colgroup>
          <thead><tr><th>派工号</th><th>${orderHeader}</th><th>物料名称</th><th>工序</th><th>${deviceHeader}</th><th>计划数量</th><th>计划占用开始（含准备）</th><th>计划占用结束</th><th>状态</th><th>操作</th></tr></thead>
          <tbody>${rows.map(({task:t,event,index:taskIndex,device:d,state,occupied,times})=>{
            if(event)return `<tr class="result-list-row">
            <td colspan="3">—</td><td><b>${esc(event.label)}</b></td>
            <td><b>${esc(d.code)}</b><small>${esc(d.name)}</small></td><td>—</td>
            <td class="time-cell"><b>${esc(times.start)}</b></td><td class="time-cell"><b>${esc(times.end)}</b></td>
            <td><span class="result-list-state maintenance">维护 / 保养</span></td>
            <td><button type="button" class="result-list-detail" data-maintenance-id="${esc(event.id)}">详情</button></td></tr>`;
            const materialName=t.materialName||'暂无物料名称';
            const deviceDetails=[d?.name,filtered&&d?.shop].filter(Boolean).join(' · ')||'—';
            return `<tr class="result-list-row ${state.key==='risk'?'risk-row':state.key==='dispatched'?'dispatched-row':''}" data-list-task-row="${taskIndex}">
            <td><b class="dispatch-no">${resultDispatchNo(t)}</b></td>
            <td><b title="${esc(t.order)}">${esc(t.order)}</b></td>
            <td class="result-list-materials" title="${esc(materialName)}">${esc(materialName)}</td>
            <td><b>${esc(t.process)}</b><small>${esc(`${t.before||'—'} → ${t.after||'—'}`)}</small></td>
            <td><b>${esc(d?.code||t.device)}</b><small title="${esc(deviceDetails)}">${esc(deviceDetails)}</small></td>
            <td class="num">${Number(t.qty||0).toLocaleString()} 件</td>
            <td class="time-cell" title="设备占用开始：${esc(times.start)}；生产加工开始：${esc(times.productionStart)}"><b>${esc(times.start)}</b><small>${occupied.setupMinutes?`准备 ${occupied.setupMinutes} 分钟后生产 ${esc(times.productionStart)}`:'生产加工立即开始'}</small></td>
            <td class="time-cell" title="设备占用结束：${esc(times.end)}；生产加工结束：${esc(times.productionEnd)}"><b>${esc(times.end)}</b><small>${occupied.setupMinutes?`设备占用 ${occupied.occupiedMinutes} 分钟（准备 ${occupied.setupMinutes}＋生产 ${occupied.productionMinutes}）`:`设备占用 ${occupied.occupiedMinutes} 分钟`}</small></td>
            <td><span class="result-list-state ${state.key}">${state.label}</span></td>
            <td><button type="button" class="result-list-detail" data-list-task-detail="${taskIndex}">详情</button></td>
          </tr>`}).join('')||`<tr><td colspan="10"><div class="result-list-empty" role="status">${filtered||!allResultStatuses.checked?'未找到符合筛选条件的排产记录':esc(resultWorkshopName())+'暂无排产任务'}</div></td></tr>`}</tbody>
        </table>
      </div>
    </div>`;
    bindResultViewSwitch(root);
    root.scrollLeft=0;
    bindResultColumnFilters(root);
    bindMaintenanceDetails(root);
    $$('[data-list-task-detail]',root).forEach(button=>button.onclick=evt=>{evt.stopPropagation();const task=loadTasks[Number(button.dataset.listTaskDetail)];if(task)openLoadTask(task,button)});
  }
  function renderLoadGantt(focusTimeline){
    const root=$('#loadGantt');if(!root)return;
    hideResultDetailCard();resultGapDetails.clear();
    if(resultAdjustMode)normalizeFrontChangeoverSchedule({allowShift:false});
    const tasksByDevice=new Map(),elapsedByDevice=new Map();
    loadTasks.forEach((task,index)=>{
      if(!tasksByDevice.has(task.device))tasksByDevice.set(task.device,[]);
      tasksByDevice.get(task.device).push({task,index});
    });
    elapsedSegments.forEach(segment=>{
      if(!elapsedByDevice.has(segment.device))elapsedByDevice.set(segment.device,[]);
      elapsedByDevice.get(segment.device).push(segment);
    });
    for(const batch of tasksByDevice.values())batch.sort((a,b)=>a.task.start-b.task.start);
    for(const batch of elapsedByDevice.values())batch.sort((a,b)=>a.start-b.start);
    const baseList=resultDisplayDevices(tasksByDevice,elapsedByDevice);
    if(!baseList.length){root.innerHTML=`<div class="load-empty">${resultWorkshopName()}暂无排产任务</div>`;return}
    const deviceKeyword=(resultDeviceFilter||'').trim().toLowerCase();
    const deviceMatch=d=>!deviceKeyword||[d.code,d.name,d.shop].join(' ').toLowerCase().includes(deviceKeyword);
    const filteredList=baseList.filter(deviceMatch);
    const scaleWorkshop=resultWorkshopShop(),naturalAxis=usesSnapshotTime()||scaleWorkshop==='委外加工';
    let firstDay=0,lastDay=days.length;
    if(usesSnapshotTime()){
      let start=Infinity,end=-Infinity;
      for(const device of baseList){
        for(const {task} of tasksByDevice.get(device.code)||[]){
          start=Math.min(start,task.start,task.setupStart??task.start);
          end=Math.max(end,task.start+task.len);
        }
      }
      if(Number.isFinite(start)){
        firstDay=Math.max(0,Math.min(days.length-1,Math.floor(start+.000001)));
        lastDay=Math.max(firstDay+1,Math.min(days.length,Math.ceil(end-.000001)));
      }else lastDay=1;
      snapshotGanttRange={workshop:scaleWorkshop,first:firstDay,last:lastDay};
    }
    const axisLayout=axisLayoutMetrics(scaleWorkshop,firstDay,lastDay);
    renderingAxis=axisLayout;
    try{
      const now=nowLineState(scaleWorkshop);
      const calendarGrid=naturalAxis
        ?`<span class="v20-calendar-grid result-natural-grid" style="--result-hour-width:${60*AXIS_PX_PER_MINUTE}px;--result-day-width:${1440*AXIS_PX_PER_MINUTE}px"></span>`
        :renderCalendarGrid(scaleWorkshop);
      const calendarGaps=naturalAxis?'':renderCalendarGapMasks(scaleWorkshop),nowLine=nowLineTrackHtml(now,scaleWorkshop);
      root.innerHTML=`${resultShiftStripHtml()}<div class="v20-load-board" style="--result-day-columns:${axisLayout.columns};--result-track-width:${Number(axisLayout.trackWidth.toFixed(3))}px;--result-board-width:${Number(axisLayout.boardWidth.toFixed(3))}px"><div class="v20-load-head"><div class="v20-day device-head"><div class="result-device-head-title"><b>设备</b><span id="resultDeviceFilterCount">${filteredList.length}/${baseList.length}</span></div><div class="result-device-search"><span class="result-device-search-icon">⌕</span><input id="resultDeviceFilter" class="result-device-filter" aria-label="设备过滤" autocomplete="off" placeholder="搜索设备编码 / 名称" value="${esc(resultDeviceFilter)}"><button type="button" id="resultDeviceFilterClear" class="result-device-filter-clear ${resultDeviceFilter?'show':''}" title="清空搜索">×</button><div class="result-device-suggest" id="resultDeviceSuggest"></div></div></div>${days.slice(firstDay,lastDay).map((d,i)=>{const meta=resultShiftHeader(d,scaleWorkshop);return `<div data-result-day="${esc(meta.date)}" class="v20-day ${meta.className==='special'?'special-shift':meta.className==='stop'?'stop-shift':''}"><div class="v20-day-meta"><b>${meta.date}</b><em>${meta.weekday}</em><span class="v20-shift-chip ${meta.className}" title="${esc(meta.text)}">${esc(meta.caption||meta.text)}</span></div>${renderDayTimeScale(d,i+firstDay,scaleWorkshop,now)}</div>`}).join('')}</div><div class="result-device-no-match" id="resultDeviceNoMatch" style="display:${filteredList.length?'none':'flex'}">未找到匹配设备，请调整关键字</div>${baseList.map(d=>{
        const entries=tasksByDevice.get(d.code)||[],tasks=entries.map(entry=>entry.task);
        const gaps=renderFrontTaskGaps(d,tasks);
        const maintenanceLayouts=maintenanceEvents.filter(event=>event.device===d.code).map(event=>({event,layout:maintenanceLayout(event,d)}))
          .filter(x=>x.layout&&x.layout.start<lastDay&&x.layout.end>firstDay);
        const maintenanceHtml=resultStatusMatches('maintenance')?renderMaintenanceEvents(d,tasks,maintenanceLayouts):'';
        const elapsedHtml=(allResultStatuses.checked?elapsedByDevice.get(d.code)||[]:[]).filter(s=>s.end>s.start).map(s=>
          '<span class="v20-task" title="金蝶状态变更前的计划段" style="left:'+axisCss(s.start,d.shop)+';width:'+axisSpanCss(s.start,s.end,d.shop)+'"><b>'+esc(s.order)+'</b><small>历史计划段</small></span>').join('');
        const taskHtml=entries.map(({task:t,index:globalIndex},taskIndex)=>{
          const lifecycle=resultTaskStatus(t);
          if(!resultStatusMatches(lifecycle.key))return '';
          const taskEnd=t.start+t.len,cross=Math.floor(t.start+.000001)<Math.ceil(taskEnd-.000001)-1?' cross-day':'';
          const prev=tasks[taskIndex-1],next=tasks[taskIndex+1];
          const riskSuggestedDraft=!!t._riskSuggestedDraft,prevRiskSuggestedDraft=!!prev?!!prev._riskSuggestedDraft:false,nextRiskSuggestedDraft=!!next?!!next._riskSuggestedDraft:false;
          const prevDirect=!!(prev&&!riskSuggestedDraft&&!prevRiskSuggestedDraft&&Math.abs(t.start-(prev.start+prev.len))<.0005),nextDirect=!!(next&&!riskSuggestedDraft&&!nextRiskSuggestedDraft&&Math.abs(next.start-(t.start+t.len))<.0005);
          const prevChangeover=prev&&!riskSuggestedDraft&&!prevRiskSuggestedDraft?frontChangeoverLayout(d,prev,t):null,nextChangeover=next&&!riskSuggestedDraft&&!nextRiskSuggestedDraft?frontChangeoverLayout(d,t,next):null;
          const prevMaintenance=!riskSuggestedDraft&&maintenanceLayouts.some(x=>Math.abs(x.layout.end-t.start)<.0005);
          const nextMaintenance=!riskSuggestedDraft&&maintenanceLayouts.some(x=>Math.abs(x.layout.start-(t.start+t.len))<.0005);
          // 换型节点是独立的甘特条。即使任务时间连续，只要存在换型节点，
          // 任务仍保持自身圆角，避免悬浮任务与换型条视觉合并。
          const joinPrev=!riskSuggestedDraft&&((prevDirect&&!prevChangeover)||prevMaintenance),joinNext=!riskSuggestedDraft&&((nextDirect&&!nextChangeover)||nextMaintenance);
          // 保留任务与相邻节点之间的白色分隔线，但不再借助 joins-next 去除任务圆角。
          const taskNextDivider=!riskSuggestedDraft&&(nextDirect||!!(nextChangeover&&nextChangeover.touchesPrev)||nextMaintenance);
          const changeoverPrevEdge=!riskSuggestedDraft&&!!(prevChangeover&&prevChangeover.touchesNext);
          const joinClass=`${joinPrev?' joins-prev':''}${joinNext?' joins-next':''}${taskNextDivider?' task-next-divider':''}${changeoverPrevEdge?' changeover-prev-edge':''}${riskSuggestedDraft?' risk-suggested-draft':''}`;
          const editable=resultAdjustMode&&taskEditableForAdjust(t),lockReason=resultAdjustMode?taskAdjustLockReason(t):'',changed=resultAdjustMode&&resultAdjustBase&&snapshotTasks(resultAdjustBase)[globalIndex]&&(t.device!==snapshotTasks(resultAdjustBase)[globalIndex].device||Math.abs(taskBaseStart(t)-taskBaseStart(snapshotTasks(resultAdjustBase)[globalIndex]))>.00001);
          const editClass=resultAdjustMode?(editable?' adjust-editable':' adjust-locked'):'',changedClass=changed?' adjust-changed':'',dimClass=resultHighlightOrder&&t.order!==resultHighlightOrder?' result-task-dimmed':'';
          const title=resultAdjustMode?(editable?`${lifecycle.label}｜可拖动调整时间 / 设备；点击查看详情`:`${lifecycle.label}｜${lockReason}`):`${lifecycle.label}｜点击查看任务详情`;
          const stateClass=lifecycle.key==='risk'?'risk':lifecycle.key==='dispatched'?'dispatched':lifecycle.key==='blocked'?'blocked':'';
          const lockedState=resultAdjustMode&&!editable?`<i class="result-task-lock" aria-label="${esc(lifecycle.label)}" title="${esc(lifecycle.label)}">⌑</i>`:'';
          const segments=[];
          const times=t.workSegments?.length&&!t._adjusted?t.workSegments:[[t.start,taskEnd]];
          for(const [begin,end] of times)for(let day=Math.floor(begin+.000001);day<Math.ceil(end-.000001);day++){
            const segmentStart=Math.max(begin,day),segmentEnd=Math.min(end,day+1);
            if(segmentEnd-segmentStart<.000001)continue;
            const left=axisCss(segmentStart,d.shop),width=axisSpanCss(segmentStart,segmentEnd,d.shop),continued=segmentStart>t.start+.00001;
            const detailTitle=t.mode==='委外'?`${title}｜委外开始 ${new Date(t.externalStart).toLocaleString()}｜预计回厂 ${new Date(t.externalEnd).toLocaleString()}`:`${title}｜产品 ${t.product}｜本段 ${pointText(segmentStart,d.shop)}—${pointText(segmentEnd,d.shop,true)}`;
            segments.push(`<button class="v20-task ${stateClass} ${taskColorClass(t)}${t.mode==='委外'?' external':''}${cross}${joinClass}${editClass}${changedClass}${dimClass}" style="left:${left};width:${width}" data-load-task-index="${globalIndex}" data-task-segment="${day}" data-task-status="${esc(lifecycle.label)}" draggable="${editable?'true':'false'}" title="${esc(detailTitle)}"><b>${esc(t.order)}</b><small>${esc(t.process)}${t.mode==='委外'?' · 委外':''}${lifecycle.key==='blocked'?' · '+esc(lifecycle.label):''} · ${t.qty.toLocaleString()}件${continued?' · 续产':''}</small>${lockedState}</button>`);
          }
          return segments.join('');
        }).join('');
        const rowSearch=[d.code,d.name,d.shop].join(' ').toLowerCase();
        return `<div class="v20-load-row" data-result-device-row="${d.code}" data-result-device-search="${esc(rowSearch)}" style="display:${deviceMatch(d)?'grid':'none'}"><button class="v20-device v20-device-button" type="button" data-device-open="${d.code}" title="查看 ${d.code} 此次排产全部任务"><b>${d.code}</b><small>${d.name}</small></button><div class="v20-track${resultHighlightOrder?' result-highlight-on':''}" data-result-drop-device="${d.code}">${calendarGrid}${nowLine}${resultAdjustMode?'<i class="result-drop-marker"></i>':''}${gaps}${maintenanceHtml}${elapsedHtml}${taskHtml}${calendarGaps}</div></div>`
      }).join('')}</div>`;
    }finally{renderingAxis=null}
    bindResultViewSwitch(root);
    const deviceFilter=$('#resultDeviceFilter',root),deviceClear=$('#resultDeviceFilterClear',root),deviceSuggest=$('#resultDeviceSuggest',root),deviceCount=$('#resultDeviceFilterCount',root),deviceNoMatch=$('#resultDeviceNoMatch',root);
    const deviceRows=$$('[data-result-device-row]',root);
    deviceNoMatch.insertAdjacentHTML('afterend','<div id="resultStatusNoMatch" class="result-device-no-match" role="status">未找到符合筛选条件的排产记录</div>');
    const statusNoMatch=$('#resultStatusNoMatch',root);
    const updateStatusEmpty=()=>{
      const visibleRows=deviceRows.filter(row=>row.style.display!=='none');
      statusNoMatch.style.display=!allResultStatuses.checked&&visibleRows.length&&
        !visibleRows.some(row=>$('.v20-task,.v20-maintenance',row))?'flex':'none';
    };
    updateStatusEmpty();
    const applyDeviceKeyword=()=>{
      const q=(deviceFilter?.value||'').trim().toLowerCase();resultDeviceFilter=deviceFilter?.value||'';let shown=0;
      deviceRows.forEach(row=>{const hit=!q||(row.dataset.resultDeviceSearch||'').includes(q);row.style.display=hit?'grid':'none';if(hit)shown++});
      if(deviceCount)deviceCount.textContent=`${shown}/${baseList.length}`;
      if(deviceNoMatch)deviceNoMatch.style.display=shown?'none':'flex';
      updateStatusEmpty();
      if(deviceClear)deviceClear.classList.toggle('show',!!q);
      if(deviceSuggest){
        const hits=baseList.filter(d=>!q||[d.code,d.name,d.shop].join(' ').toLowerCase().includes(q)).slice(0,8);
        deviceSuggest.innerHTML=hits.length?hits.map(d=>`<button type="button" data-device-pick="${d.code}"><b>${d.code}</b><span>${d.name}</span></button>`).join(''):`<div class="result-device-suggest-empty">无匹配设备</div>`;
        $$('[data-device-pick]',deviceSuggest).forEach(btn=>btn.onclick=evt=>{evt.stopPropagation();const dev=baseList.find(d=>d.code===btn.dataset.devicePick);if(!dev)return;deviceFilter.value=dev.code;applyDeviceKeyword();deviceSuggest.classList.remove('open');deviceFilter.focus()});
      }
    };
    if(deviceFilter){
      deviceFilter.oninput=()=>{applyDeviceKeyword();const hasKeyword=!!deviceFilter.value.trim();deviceSuggest?.classList.toggle('open',hasKeyword)};
      deviceFilter.onfocus=()=>{applyDeviceKeyword();deviceSuggest?.classList.remove('open')};
      deviceFilter.onkeydown=e=>{if(e.key==='Escape')deviceSuggest?.classList.remove('open');if(e.key==='Enter'&&deviceFilter.value.trim()){e.preventDefault();deviceSuggest?.querySelector('[data-device-pick]')?.click()}}
    }
    if(deviceClear)deviceClear.onclick=e=>{e.stopPropagation();deviceFilter.value='';applyDeviceKeyword();deviceSuggest?.classList.remove('open');deviceFilter.focus()};
    root.onclick=e=>{if(!e.target.closest('.result-device-search'))deviceSuggest?.classList.remove('open')};
    applyDeviceKeyword();
    $$('[data-device-open]',root).forEach(button=>button.onclick=()=>{hideResultDetailCard();openDeviceTaskDrawer(button.dataset.deviceOpen)});
    $$('[data-load-task-index]',root).forEach(button=>button.onclick=evt=>{evt.stopPropagation();closeTaskContextMenu();const task=loadTasks[Number(button.dataset.loadTaskIndex)];if(task)openLoadTask(task,button)});
    $$('[data-load-task-index]',root).forEach(button=>button.oncontextmenu=evt=>{evt.preventDefault();evt.stopPropagation();const task=loadTasks[Number(button.dataset.loadTaskIndex)];if(task)openTaskContextMenu(task,evt)});
    $$('[data-result-gap]',root).forEach(button=>button.onclick=evt=>{evt.stopPropagation();const detail=resultGapDetails.get(button.dataset.resultGap);if(detail)openGapDetail(detail,button)});
    bindMaintenanceDetails(root);
    bindResultDrag(root);
    root.addEventListener('scroll',hideResultDetailCard,{passive:true,once:true});
    root.scrollTop=0;
    if(focusTimeline){
      if(isSnapshotView())focusFirstResultTask();
      else focusResultToday();
    }
  }
  function resultDispatchNo(t){
    const idx=Math.max(0,loadTasks.findIndex(x=>x===t||(x.device===t.device&&x.order===t.order&&x.process===t.process&&x.start===t.start)));
    const versionKey=(version||'').replace(/\D/g,'').slice(-6)||'000000';
    return `APS-${versionKey}-${String(idx+1).padStart(3,'0')}`;
  }
  function quickAdjustHtml(t,index){
    if(!resultAdjustMode||!taskEditableForAdjust(t))return '';const current=devices.find(d=>d.code===t.device),candidates=configuredCandidateDevices(t),calc=taskDurationFromTakt(t,current),endPoint=advanceWorkingMinutes(taskBaseStart(t),calc.minutes,current?.shop||'');
    return `<section class="result-detail-section quick-adjust is-collapsed"><button type="button" class="result-detail-section-title result-quick-adjust-toggle" data-quick-adjust-toggle aria-expanded="false"><span>快速调整</span><i>⌄</i></button><div class="result-quick-adjust-body" hidden><div class="result-quick-adjust-form"><label><span>目标设备</span><select id="resultQuickDevice">${candidates.map(d=>`<option value="${esc(d.code)}" ${d.code===t.device?'selected':''}>${esc(d.code)} · ${esc(d.name)}</option>`).join('')}</select></label><label><span>计划开始</span><input id="resultQuickStart" type="datetime-local" step="900" value="${datetimeValueForTask(t,current)}"></label><button type="button" id="resultQuickApply" data-index="${index}">应用调整</button></div><div class="result-quick-adjust-preview"><span>节拍计算 <b id="resultQuickDuration">${calc.minutes} 分钟</b></span><span>前置换型 <b id="resultQuickSetup">—</b></span><span>预计结束 <b id="resultQuickEnd">${pointText(endPoint,current?.shop||'',true)}</b></span></div><small class="result-quick-adjust-tip">结束时间由计划数量 + 当前工艺节拍自动计算；若前序任务与当前任务工装不同，预览会先计入换型时间。调整先校验设备、日历、维护及冻结任务；普通后续任务不在人工调整阶段自动移动，需点击“重算后续”后统一校验重排；保存调整时还会再次按与“重算后续”一致的资源、维护、班次、换型及工艺先后硬约束做全量校验，通过后才形成正式版本。</small></div></section>`;
  }
  function reopenTaskDetail(index){
    requestAnimationFrame(()=>{const root=$('#loadGantt'),anchor=root?.querySelector(`[data-load-task-index="${index}"]`),task=loadTasks[index];if(task&&anchor)openLoadTask(task,anchor)});
  }
  function bindQuickAdjust(t,index){
    const card=$('#resultProcessDetailPopover');if(!card||!resultAdjustMode||!taskEditableForAdjust(t))return;const body=$('.result-detail-card-body',card);if(!body)return;body.insertAdjacentHTML('beforeend',quickAdjustHtml(t,index));const quickCard=$('.quick-adjust',card),quickToggle=$('[data-quick-adjust-toggle]',card),quickBody=$('.result-quick-adjust-body',card);if(quickToggle&&quickBody){quickToggle.onclick=e=>{e.stopPropagation();const expanded=!quickCard.classList.contains('is-collapsed');quickCard.classList.toggle('is-collapsed',expanded);quickToggle.setAttribute('aria-expanded',String(!expanded));quickBody.hidden=expanded;}}
    const deviceSel=$('#resultQuickDevice',card),startInput=$('#resultQuickStart',card),durationEl=$('#resultQuickDuration',card),setupEl=$('#resultQuickSetup',card),endEl=$('#resultQuickEnd',card);
    const preview=()=>{const targetCode=deviceSel?.value||t.device,target=devices.find(d=>d.code===targetCode),calc=taskDurationFromTakt(t,target);if(durationEl)durationEl.textContent=`${calc.minutes} 分钟`;const parsed=parseAdjustDateTime(startInput?.value,target?.shop||'');if(!parsed.ok){if(setupEl)setupEl.textContent='—';if(endEl)endEl.textContent='待校验';return}const requested=pointFromDayMinute(parsed.dayIndex,parsed.minute,target.shop),placement=placementPreview(t,requested,target,{durationMinutes:calc.minutes});if(!placement){if(setupEl)setupEl.textContent='—';if(endEl)endEl.textContent='待校验';return}if(setupEl)setupEl.textContent=placement.setupMinutes?`${placement.setupMinutes} 分钟${placement.predecessor?` · ${placement.predecessor.order}之后`:''}`:'无需换型';if(endEl)endEl.textContent=placement.requiredEnd<=1440?`${parsed.date} ${timeText(placement.requiredEnd)}`:'跨日，需校验'};
    deviceSel?.addEventListener('change',preview);startInput?.addEventListener('input',preview);preview();
    const apply=$('#resultQuickApply',card);if(!apply)return;apply.onclick=e=>{e.stopPropagation();const targetCode=deviceSel?.value||t.device,target=devices.find(d=>d.code===targetCode);if(!target){toast('请选择有效设备');return}const parsed=parseAdjustDateTime(startInput?.value,target.shop);if(!parsed.ok){toast(parsed.reason);return}const calc=taskDurationFromTakt(t,target),duration=calc.minutes,requested=pointFromDayMinute(parsed.dayIndex,parsed.minute,target.shop),placement=placementPreview(t,requested,target,{durationMinutes:duration});if(!placement){toast('无法计算当前任务的调整预览');return}const overtime=placementOvertimeRequirement(t,requested,target,{durationMinutes:duration});
      if(overtime){hideResultDetailCard();requestOvertimeAdjustment(index,targetCode,{startMinute:overtime.startMinute},overtime,'快速调整',{durationMinutes:duration,reopenDetail:true});return}
      const point=pointFromDayMinute(placement.dayIndex,placement.startMinute,target.shop),ok=applyResultTaskDrop(index,targetCode,point,{mode:'快速调整',durationMinutes:duration});if(ok){toast(`快速调整校验通过：${target.code} · ${calc.rate} · ${duration} 分钟${placement.setupMinutes?`，已计入前置换型 ${placement.setupMinutes} 分钟`:''}`);reopenTaskDetail(index)}
    };
  }
  function openLoadTask(t,anchorEl){
    const d=devices.find(x=>x.code===t.device),occupied=taskOccupiedInterval(t,d),meta=resultOrderMeta[t.order]||{sales:t.sales||'—',customer:t.customer||'—',due:t.due||'—'};
    const times=resultTaskTimes(t,d,occupied);
    const lifecycle=taskLifecycle(t),statusText=lifecycle.label,titleStatus=statusText;
    const splitProcessing=t.workSegments?.length>1&&!t._adjusted;
    const sections=[
      {title:'',kind:'primary',rows:[
        {label:'生产订单',value:taskOrderLabel(t),strong:true},{label:'派工号',value:resultDispatchNo(t),strong:true},
        {label:'任务状态',value:statusText,strong:true},{label:'产品',value:t.product,title:t.product,strong:true}
      ]}
    ];
    if(t.tone==='risk')sections.push({title:'风险说明',kind:'risk',rows:[
      {label:'风险类型',value:'交期风险',strong:true},{label:'客户交期',value:meta.due,strong:true},
      {label:'当前工序结束',value:times.productionEnd,wide:true,noWrap:true},
      {label:'说明',value:'当前工序计划日期已超过客户交期，甘特条以橙色标识；橙色仅表示交期风险，不代表设备异常。',wide:true,wrap:true}
    ]});
    if(t.mesInProgress){
      const progress=t.mesInProgress;
      sections.push({title:'MES 续排依据',rows:[
        {label:'已报工工序',value:progress.processName},
        {label:'报工量 / 余量',value:`${progress.actualQuantity} / ${progress.remainingQuantity}`},
        {label:'估算余量工时',value:`${progress.remainingMinutes} 分钟`},
        {label:'预计交接时间',value:resultTimeFormatter.format(new Date(progress.estimatedFinishAt))},
        ...(progress.completedBefore?.length?[{label:'按报工推断已完成的前序',value:progress.completedBefore.join('、'),wide:true,wrap:true}]:[])
      ]});
    }
    sections.push(
      {title:'计划安排',rows:[
        {label:'生产加工时段',value:`${times.productionStart} - ${times.productionEnd}`,wide:true,noWrap:true},
        ...(splitProcessing?[{label:'实际加工段',value:t.workSegments.map(([a,b])=>pointText(a,d?.shop||'')+' — '+pointText(b,d?.shop||'',true)).join('、'),wide:true,wrap:true}]:[]),
        ...(t.toolingDisplay?.length?[{label:'工装',value:t.toolingDisplay.join('、')}]:[]),
        ...(t.erpStatus?[{label:'金蝶状态',value:t.erpStatus}]:[]),
        {label:'生产加工时长',value:`${durationDisplayText(taskDurationMinutes(t,d?.shop||''))}`,strong:true},
        ...(occupied.setupMinutes?[{label:'生产前准备时段',value:`${times.start} - ${times.productionStart}`,wide:true,noWrap:true}]:[]),
        {label:'准备时长',value:occupied.setupMinutes?`${occupied.setupMinutes} 分钟 · ${t._adjusted&&t.replanPreparation?'重排工装准备':t.setupReason||'设备准备'}`:'无需额外准备',strong:!!occupied.setupMinutes},
        {label:splitProcessing?'设备占用起止（含班次间隔）':'设备总占用时段',value:occupied.setupMinutes?`${times.start} - ${times.end}`:`与生产时段一致`,wide:true,noWrap:true},
        {label:'设备总占用时长',value:`${durationDisplayText(taskDurationMinutes(t,d?.shop||'')+occupied.setupMinutes)}`,strong:true},
        {label:'工序',value:t.process},
        {label:'计划数量',value:`${t.qty.toLocaleString()} 件`},{label:'设备',value:`${d?.code||t.device} · ${d?.name||'—'}`,wide:true},
        {label:'所属车间',value:d?.shop||'—'}
      ]},
      {title:'订单信息',kind:'secondary',rows:[
        {label:'销售订单',value:meta.sales},{label:'客户交期',value:meta.due},
        {label:'客户',value:meta.customer,wide:true},{label:'前 / 后工序',value:`${t.before||'—'} → ${t.after||'—'}`,wide:true,wrap:true}
      ]},
      {title:'版本追溯',kind:'trace',rows:[
        {label:'排产版本',value:`${resultVersionKind()} ${version}`,wide:true}
      ]}
    );
    const index=loadTasks.indexOf(t);showResultDetailCard(`任务详情 · ${titleStatus}`,sections,anchorEl);bindQuickAdjust(t,index);
  }
  function openGapDetail(detail,anchorEl){
    const d=detail.device,resourceText=detail.changes||'—';
    showResultDetailCard(`${detail.short||'生产准备'} · 核心时间`,[
      {title:'',kind:'primary',rows:[
        {label:'计划准备时段',value:`${pointText(detail.start,d.shop)} - ${pointText(detail.end,d.shop,true)}`,wide:true,noWrap:true,strong:true},
        {label:'准备时间',value:`${detail.minutes} 分钟`,noWrap:true,strong:true},
        {label:'排程预留间隔',value:`${detail.intervalMinutes} 分钟`,noWrap:true,strong:true}
      ]},
      {title:'任务衔接',rows:[
        {label:'设备',value:`${d.code} · ${d.name}`,wide:true},
        {label:'上一任务',value:`${taskOrderLabel(detail.prev)} · ${detail.prev.process}`,wide:true},
        {label:'下一任务',value:`${taskOrderLabel(detail.next)} · ${detail.next.process}`,wide:true}
      ]},
      {title:'换型依据',kind:'secondary',rows:[
        {label:'变化工装',value:resourceText,wide:true,wrap:true},{label:'换型原因',value:detail.reason,wide:true,wrap:true},
        {label:'参数来源',value:detail.source||'工艺关联工装资源 → 读取工装资源主档维护的换型时间。',wide:true,wrap:true}
      ]},
      {title:'校验与追溯',kind:detail.insufficient?'danger':'success',rows:[
        {label:'排程校验',value:detail.insufficient?'预留间隔不足，需要重新排程':'预留间隔满足准备时间',wide:true,strong:true},
        {label:'排产版本',value:`${resultVersionKind()} ${version}`,wide:true}
      ]}
    ],anchorEl);
  }
  function filteredActual(){const date=$('#actualDateFilter')?.value||'',st=$('#actualStatusFilter')?.value||'',q=($('#actualSearch')?.value||'').trim().toLowerCase();return actualTasks.filter(r=>(!date||r.date===date)&&(!st||status(r)===st)&&(!q||[r.order,r.product,r.process,r.device].join(' ').toLowerCase().includes(q)))}
  function updateActualSelection(rows){
    const eligible=rows.filter(canManageActual),chosen=eligible.filter(row=>selected.has(row.id));
    const all=$('#selectAllActual');
    all.checked=eligible.length>0&&chosen.length===eligible.length;
    all.indeterminate=chosen.length>0&&chosen.length<eligible.length;
    all.disabled=actualStatusSaving||!eligible.length;
    for(const [id,label,count] of [
      ['pauseSelectedActual','批量暂停',chosen.filter(row=>!row.paused).length],
      ['resumeSelectedActual','批量恢复',chosen.filter(row=>row.paused).length]
    ]){
      const button=$('#'+id);
      button.hidden=!mayChangeActualStatus();
      button.textContent=count?`${label}（${count}）`:label;
      button.disabled=actualStatusSaving||!count;
    }
    const replan=$('#buildRollingBtn');
    replan.hidden=window.BZAccess?.state.ready&&!mayReplanActual();
    replan.disabled=rollingReplanBusy||actualStatusSaving||!mayReplanActual()||!hasCurrentActuals();
    replan.setAttribute('aria-busy',String(rollingReplanBusy));
    renderActualSummary();
  }
  function openActualStatusDialog(action,rows){
    if(actualStatusSaving||!rows.length)return;
    const pause=action==='pause',label=pause?'暂停':'恢复';
    const source=actualVersionId,ids=rows.map(row=>row.id);
    const summary=rows.length===1
      ?`<p>${esc(rows[0].order)} · ${esc(rows[0].process)} / ${esc(rows[0].device)}</p>`
      :`<p>将${label} ${rows.length} 条任务。</p>`;
    const remark=pause?'<label class="pause-remark-field"><span>暂停备注（选填，最多64字）</span><textarea id="pauseRemarkInput" maxlength="64" rows="3"></textarea></label>':'';
    dialog(label+'计划任务',pause?'暂停后的任务释放原排程时段。':'恢复后进入待排产，生成滚动版本时与所有未暂停的待执行任务一起重排。',summary+remark,
      ()=>saveActualStatus(action,source,ids));
    $('#v19DialogConfirm').textContent='确认'+label;
  }
  async function saveActualStatus(action,source,ids){
    if(actualStatusSaving)return;
    const confirm=$('#v19DialogConfirm');
    const pause=action==='pause',label=pause?'暂停':'恢复';
    const current=new Set(actualTasks.filter(row=>canManageActual(row)&&row.paused!==pause).map(row=>row.id));
    if(source!==actualVersionId||ids.some(id=>!current.has(id))){
      closeSurface();toast('任务状态已变更，请重新勾选');return;
    }
    const remark=$('#pauseRemarkInput')?.value.trim()||'';
    actualStatusSaving=confirm.disabled=true;
    renderActual();
    try{
      const result=await persistActualStatus(action,source,ids,remark);
      closeSurface();
      const changed=result.items.length;
      toast(`已${label} ${changed} 条任务`+(pause?'':'，状态为待排产')+(hasCurrentActuals()?'':'，请刷新查看最新任务状态'));
    }catch(error){
      if(error.status===409){closeSurface();await window.BZBackendHydration?.refresh?.()}
      toast(error.message||`${label}任务失败`);
    }finally{
      actualStatusSaving=confirm.disabled=false;
      renderActual();
    }
  }
  async function persistActualStatus(action,source,ids,remark=''){
    const result=await window.BZApi.batchTaskStatus({action,scheduleVersionId:source,taskIds:ids,remark});
    selected.clear();actualVersionId='';
    await window.BZBackendHydration?.refresh?.();
    return result;
  }
  function renderActual() {
    const rows = filteredActual(), body = $('#actualRows');
    pruneActualSelection(rows);
    if (!body) return;
    body.innerHTML = rows.map(row => {
      const state = status(row), selectable=canManageActual(row)&&!actualStatusSaving;
      const qty = rolling(row);
      return `<tr data-id="${esc(row.id)}" class="${row.paused?'actual-paused':''}">
        <td><input class="actual-check" type="checkbox" aria-label="选择 ${esc(row.order)} ${esc(row.process)}" ${selected.has(row.id)?'checked':''} ${selectable?'':'disabled'}></td>
        <td><span class="actual-state ${state==='已完成'?'done':state==='执行中'?'gap':'missing'}">${esc(state)}</span>
          <small class="actual-erp-status">金蝶：${esc(row.erpStatus||'待同步')}</small></td>
        <td><b>${esc(row.order)}</b><small>${esc(row.product)}</small></td>
        <td><b>${esc(row.process)}</b><small>${esc(row.device)}</small></td>
        <td><b>${esc(row.date||'—')}</b><small>${esc(row.time)}</small></td>
        <td>${row.plan.toLocaleString()}</td><td>${row.actual===null?'尚未报工':row.actual.toLocaleString()}${row.actual>row.plan?`<small>超产 ${(row.actual-row.plan).toLocaleString()} 件</small>`:''}</td>
        <td><b class="rolling-qty ${qty?'':'zero'}">${qty?qty.toLocaleString()+' 件':'—'}</b></td>
        <td class="actual-remark">${esc(row.remark||(row.dispatchBatch?'MES 批次 '+row.dispatchBatch:'—'))}</td>
        <td><div class="actual-actions"><button class="actual-link" data-history="${esc(row.id)}">查看报工明细</button><button class="actual-link ${row.paused?'paused':''}" data-detail="${esc(row.id)}" ${mayChangeActualStatus()?'':'hidden'} ${canManageActual(row)&&!actualStatusSaving?'':'disabled title="当前任务状态不支持操作"'}>${row.paused?'恢复':'暂停'}</button></div></td>
      </tr>`;
    }).join('');
    body.querySelectorAll('[data-history]').forEach(btn=>btn.onclick=()=>openActualDetail(btn.dataset.history));
    const empty = $('#actualEmpty');
    empty.style.display = rows.length ? 'none' : 'block';
    empty.textContent = actualTasks.length ? '暂无符合条件的计划实绩' : '暂无正式排产任务';
    $$('.actual-check',body).forEach(input => input.onchange = () => {
      const id = input.closest('tr').dataset.id;
      if(input.checked)selected.add(id);
      else selected.delete(id);
      updateActualSelection(rows);
    });
    $$('[data-detail]',body).forEach(button=>button.onclick=()=>{
      const row=rows.find(item=>item.id===button.dataset.detail);
      if(row&&canManageActual(row))openActualStatusDialog(row.paused?'resume':'pause',[row]);
    });
    updateActualSelection(rows);
    renderBars(rows);
  }
  function renderActualSummary(){
    const plan=actualTasks.reduce((sum,row)=>sum+row.plan,0),reported=actualTasks.filter(row=>row.actual!==null);
    const actual=reported.reduce((sum,row)=>sum+row.actual,0),reportedPlan=reported.reduce((sum,row)=>sum+row.plan,0);
    const total=actualTasks.reduce((sum,row)=>sum+rolling(row),0),reportedRemaining=reported.reduce((sum,row)=>sum+rolling(row),0);
    $('#planQtyKpi').textContent=plan.toLocaleString();
    $('#actualQtyKpi').textContent=actual.toLocaleString();
    $('#actualRateKpi').textContent=reportedPlan>0?((actual/reportedPlan)*100).toFixed(1)+'%':'0%';
    $('#deviationKpi').textContent=reported.filter(row=>row.actual!==row.plan).length;
    $('#rollingQtyKpi').textContent=total.toLocaleString();
    $('#defaultRollingQty').textContent=total.toLocaleString();
    $('#progressUnfinishedQty').textContent=reportedRemaining.toLocaleString()+'件';
    $('#unreportedTasks').textContent=actualTasks.filter(row=>row.actual===null&&rolling(row)>0).length+'项';
  }
  function renderBars(rows){$('#actualBars').innerHTML=`<div class="actual-bars">${rows.map(r=>{const pct=r.actual===null||r.plan<=0?0:Math.min(100,r.actual/r.plan*100),gap=r.plan>0?rolling(r)/r.plan*100:0;return `<div class="actual-bar-row"><label><b>${r.order} · ${r.process}</b><small>${r.device}</small></label><div class="bar-stack"><span class="bar-track plan"><i style="width:100%"></i></span><span class="bar-track actual"><i style="width:${pct}%"></i></span><span class="bar-track gap"><i style="width:${gap}%"></i></span></div><span>${r.actual===null?'待报工':pct.toFixed(0)+'%'}</span></div>`}).join('')}</div>`}
  async function openActualDetail(id){
    const r=actualTasks.find(x=>x.id===id);if(!r)return;
    drawer(r.order+' · 报工明细',r.process+' / '+r.device,'<p>'+esc(status(r))+'　计划 '+r.plan.toLocaleString()+'　实报 '+
      (r.actual===null?'尚未报工':r.actual.toLocaleString())+'　'+quantityGap(r)+'</p><div id="reportEvents" role="status">正在读取报工明细…</div>');
    const panel=$('#reportEvents');
    try{
      const result=await window.BZApi.request('/aps/schedule-tasks/'+encodeURIComponent(r.taskId)+'/reports');
      panel.innerHTML=result.items.map(e=>'<p>'+esc(e.d_event_time)+'　'+esc(e.source||e.c_event_type)+'　'+esc(e.n_report_quantity)+' 件</p>').join('')||'尚未报工';
    }catch(error){panel.textContent=error.message}
  }
  async function buildRolling(excludedOrders=[]){
    if(rollingReplanBusy||!mayReplanActual()||!hasCurrentActuals())return;
    const request={schedule_version_id:actualVersionId,excluded_order_ids:excludedOrders};
    rollingReplanBusy=true;updateActualSelection(filteredActual());
    try{
      const preview=await window.BZApi.replanRolling({...request,preview:true});
      if(preview.blockedOrderCount){
        showRollingPreview(request,preview);
      }else if(!preview.affectedTaskCount){
        toast(preview.pausedTaskCount?'当前没有可重排的任务，请在计划实绩对比中恢复需要排产的工序':'当前正式计划没有可重排的任务');
      }else if(preview.orderGroups?.some(group=>group.tasks.some(task=>task.status==='paused'))){
        showRollingOrders(request,preview);
      }else{
        showRollingPreview(request,preview);
      }
    }catch(error){
      if(error.status===409)await window.BZBackendHydration?.refresh?.();
      toast(error.message||'读取重排范围失败');
    }finally{rollingReplanBusy=false;updateActualSelection(filteredActual())}
  }
  function showRollingOrders(request,preview,view={}){
    const groups=preview.orderGroups.map(group=>({...group,pausedCount:group.tasks.filter(task=>task.status==='paused').length}));
    groups.sort((a,b)=>Number(b.pausedCount>0)-Number(a.pausedCount>0));
    const expanded=view.expanded||new Set(groups.slice(0,1).map(group=>group.orderNo));
    const actualById=new Map(actualTasks.map(task=>[task.id,task]));
    const orders=groups.map(group=>{
      const tasks=group.tasks.map(task=>{
        const paused=task.status==='paused',actual=actualById.get(task.taskId);
        const state=paused?'已暂停':task.status==='pending_schedule'?'待排产':'待重排';
        const canResume=paused&&actual?.paused&&canManageActual(actual);
        const reference=[task.productId,task.orderLineNo].filter(Boolean).join(' · ');
        return `<li class="rolling-order-task" data-rolling-task="${esc(task.taskId)}">
          <div><strong>${esc(task.processName||'工序待确认')}</strong>
          ${reference?`<small>${esc(reference)}</small>`:''}</div>
          <span class="rolling-order-state ${paused?'is-paused':''}">${state}</span>
          <span class="rolling-order-quantity">${Number(task.remainingQuantity).toLocaleString()} 件</span>
          <div class="rolling-order-actions">${paused?`
            <button class="link blue" type="button" data-rolling-locate="${esc(task.taskId)}">定位</button>
            ${canResume?`<button class="outline" type="button" data-rolling-resume="${esc(task.taskId)}" aria-label="恢复 ${esc(group.orderNo)} ${esc(task.processName||'工序')}">恢复</button>`:''}`:''}</div>
        </li>`;
      }).join('');
      return `<details class="rolling-order-group" data-rolling-order="${esc(group.orderNo)}" ${expanded.has(group.orderNo)?'open':''}>
        <summary><b>${esc(group.orderNo)}</b><span>${group.tasks.length} 项工序${group.pausedCount?` · ${group.pausedCount} 项暂停`:''}</span></summary>
        <ul class="rolling-order-tasks">${tasks}</ul>
      </details>`;
    }).join('');
    dialog(preview.pausedPredecessors?.length?'前序工序已暂停':'本次重排任务','展开订单查看工序，可恢复同一链路中已暂停的工序。',
      `<div id="rollingOrderList"><p id="rollingReplanError" role="alert" ${view.error?'':'hidden'}>${esc(view.error||'')}</p>${orders}</div>`,
      ()=>showRollingPreview(request,preview));
    $('#v19Dialog').classList.add('rolling-orders-dialog');
    $('#v19DialogConfirm').textContent='继续重排';
    $('#v19DialogBody').scrollTop=view.scrollTop||0;
    const panel=$('#rollingOrderList');
    $$('[data-rolling-resume]',panel).forEach(button=>button.onclick=()=>resumeRollingTask(request,panel,button.dataset.rollingResume));
    $$('[data-rolling-locate]',panel).forEach(button=>button.onclick=()=>locatePausedTask(button.dataset.rollingLocate));
  }
  async function resumeRollingTask(request,panel,taskId){
    if(actualStatusSaving||rollingReplanBusy)return;
    const controls=[...$$('button:not(:disabled)',panel),$('#v19DialogConfirm'),$('#v19DialogCancel')].filter(button=>!button.disabled);
    const view={expanded:new Set($$('details[open]',panel).map(group=>group.dataset.rollingOrder)),scrollTop:$('#v19DialogBody').scrollTop};
    const stillOpen=()=>$('#v19Dialog.show')&&$('#rollingOrderList')===panel;
    const task=actualTasks.find(row=>row.id===taskId);
    actualStatusSaving=true;
    controls.forEach(control=>control.disabled=true);
    updateActualSelection(filteredActual());
    let nextRequest,nextPreview,restored=false;
    try{
      if(request.schedule_version_id===actualVersionId&&task?.paused&&canManageActual(task)){
        try{
          await persistActualStatus('resume',actualVersionId,[taskId]);
          restored=true;
        }catch(error){
          if(error.status!==409)throw error;
          view.error=error.message;
          await window.BZBackendHydration?.refresh?.();
        }
      }else{
        view.error='任务状态已更新，请核对后再恢复。';
        await window.BZBackendHydration?.refresh?.();
      }
      if(!hasCurrentActuals())throw new Error('请刷新页面后查看最新排程任务。');
      nextRequest={...request,schedule_version_id:actualVersionId};
      nextPreview=await window.BZApi.replanRolling({...nextRequest,preview:true});
    }catch(error){
      view.error=error.message||'恢复任务失败';
    }finally{
      actualStatusSaving=false;
      controls.forEach(control=>control.disabled=false);
      renderActual();
    }
    if(restored)toast('已恢复 1 条任务，状态为待排产');
    if(!stillOpen())return;
    if(nextPreview){
      if(nextPreview.blockedOrderCount)showRollingPreview(nextRequest,nextPreview);
      else if(nextPreview.orderGroups?.length)showRollingOrders(nextRequest,nextPreview,view);
      else if(nextPreview.affectedTaskCount)showRollingPreview(nextRequest,nextPreview);
      else{closeSurface();toast(view.error||'当前没有可重排的任务')}
    }else{
      const message=$('#rollingReplanError',panel);
      message.textContent=view.error||'当前没有可重排的任务。';
      message.hidden=false;
      if(request.schedule_version_id!==actualVersionId)$('#v19DialogConfirm').disabled=true;
    }
  }
  function locatePausedTask(taskId){
    closeSurface();
    const task=actualTasks.find(row=>row.id===taskId&&row.paused);
    if(!task){toast('该任务的状态已更新，请重新查看重排范围');return}
    if(!$('#rolling.show'))$('.side [data-page="rolling"]')?.click();
    $('#actualSearch').value=task.order;
    $('#actualDateFilter').value='';
    $('#actualStatusFilter').value='';
    renderActual();
    const row=$('#actualRows tr[data-id="'+CSS.escape(taskId)+'"]');
    if(!row)return;
    row.classList.add('actual-row-located');
    const control=$('[data-detail]:not([hidden]):not(:disabled)',row)||row;
    if(control===row)row.tabIndex=-1;
    control.scrollIntoView({block:'center',inline:'nearest'});control.focus({preventScroll:true});
  }
  function showRollingPreview(request,preview){
    const reportAt=preview.latestReportAt?new Date(preview.latestReportAt).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false}):'暂无已入账报工';
    const blocked=Boolean(preview.blockedOrderCount);
    const issues=preview.conflicts||[];
    const blockedOrders=new Set(issues.map(issue=>issue.orderId));
    const canDefer=blocked&&preview.readyTaskCount>0&&blockedOrders.size===preview.blockedOrderCount;
    const deferred=request.excluded_order_ids.length;
    const scope=deferred?'重排当前正式计划内本次确认的待执行任务和可重排余量':'重排当前正式计划中所有未暂停的待执行任务和可重排余量';
    dialog(blocked?'滚动排产待核对':'确认生成滚动版本',scope,`
        <div class="impact-grid">
          <div><b>${preview.readyTaskCount??preview.affectedTaskCount}</b><span>可重排任务</span></div>
          ${blocked?`<div><b>${preview.blockedOrderCount}</b><span>待核对订单明细</span></div>`:
            `<div><b>${Number(preview.remainingQuantity).toLocaleString()}</b><span>待重排件数</span></div>`}
          <div><b>${preview.affectedProductionOrderCount??preview.affectedOrderCount}</b><span>${preview.affectedProductionOrderCount==null?'涉及订单明细':'涉及订单'}</span>
            ${preview.affectedProductionOrderCount==null?'':`<small>${preview.affectedOrderCount} 条订单明细</small>`}</div>
          <div><b>${preview.pausedTaskCount}</b><span>已暂停</span></div>
        </div>
        <div class="impact-list">
          <div><span>来源版本</span><b>${esc(preview.sourceVersionNo)}</b></div>
          ${deferred?`<div><span>本轮暂缓</span><b>${deferred} 条订单明细</b></div>`:''}
          <div><span>MES 基线</span><b>${esc(reportAt)}</b></div>
          <div><span>计算口径</span><b>未开工按计划数量，已报工按可重排的余量</b></div>
          <div><span>重排起点</span><b>确认后的首个可排时段</b></div>
          <div><span>优先级</span><b>当前生效的排程规则</b></div>
          <div><span>生效方式</span><b>校验通过后更新正式排程结果</b></div>
        </div>
        ${blocked?`<div role="alert">
          ${issues.length?`<p>请处理以下工序后重新核对。同一订单明细的后续工序一并等待。</p>
          <ul>${issues.map(issue=>`<li>
            <strong>${esc([issue.orderNo||issue.orderId,issue.orderLineNo,issue.productId].filter(Boolean).join(' · '))}</strong>
            <span>${esc([issue.processCode,issue.processName].filter(Boolean).join(' '))}　${esc(issue.message)}</span>
          </li>`).join('')}</ul>`:''}
          ${blockedOrders.size<preview.blockedOrderCount?'<p>部分受阻明细超出可查看范围，请由有权限的人员核对。</p>':''}
        </div>
        ${canDefer?'<p>也可保留受阻明细的原安排，只重排其余任务。</p>':''}
        <button id="rollingCheckAgain" class="outline" type="button">重新核对</button>
        ${canDefer?'<button id="rollingDeferOrders" class="outline" type="button">暂缓受阻明细并核对其余任务</button>':''}`:''}
        <p id="rollingReplanError" role="alert" hidden></p>
        <button id="rollingExcludeBlocked" class="outline" type="button" hidden>暂缓受阻明细并核对其余任务</button>`,
      blocked?null:()=>commitRolling(request,preview));
    if(blocked){
      const rebuild=excluded=>{
        closeSurface();buildRolling(excluded);
      };
      $('#rollingCheckAgain').onclick=()=>rebuild(request.excluded_order_ids);
      if(canDefer)$('#rollingDeferOrders').onclick=()=>rebuild([...new Set([...request.excluded_order_ids,...blockedOrders])]);
    }
  }
  async function commitRolling(request,preview){
    const button=$('#v19DialogConfirm');
    if(button.disabled||rollingReplanBusy)return;
    if(actualVersionId!==request.schedule_version_id){
      closeSurface();toast('正式计划已变更，请重新核对重排范围');return;
    }
    const errorMessage=$('#rollingReplanError');
    const exclude=$('#rollingExcludeBlocked');
    let checkAgain=false;
    errorMessage.hidden=true;
    exclude.hidden=true;
    rollingReplanBusy=button.disabled=true;updateActualSelection(filteredActual());
    button.textContent='正在滚动重排…';
    try{
      const result=await window.BZApi.replanRolling({...request,selection_token:preview.selectionToken});
      closeSurface();selected.clear();actualVersionId='';
      await window.BZBackendHydration?.refresh?.({activateCurrent:true});
      const repush=result.mesRevisionPush;
      const message=repush?(repush.status==='success'?`，已更新 MES ${repush.success} 项`:`，MES 更新待确认${repush.message?`（${repush.message}）`:''}`):'';
      toast(`重排完成，正式排程结果已更新为 ${result.scheduleVersionNo}`+
        message+(actualVersionId===result.scheduleVersionId?'':'，请刷新页面查看'));
    }catch(error){
      const code=error.detail?.code;
      if(code==='ROLLING_INPUT_NOT_READY'){
        checkAgain=true;
        closeSurface();
      }else if(['CANDIDATE_ORDERS_CHANGED','CANDIDATE_BASELINE_STALE','ROLLING_PREVIEW_CHANGED','ROLLING_SOURCE_NOT_FORMAL','ROLLING_TASK_FROZEN','TASK_DISPATCH_PROTECTED','ORDER_TASKS_PAUSED','ORDER_PRODUCTION_IN_PROGRESS'].includes(code)){
        closeSurface();await window.BZBackendHydration?.refresh?.();toast(error.message);
      }else{
        const issues=error.detail?.conflicts||[];
        const detail=issues.find(issue=>issue.orderNo&&issue.message)||issues.find(issue=>issue.message);
        const task=detail&&[detail.orderNo,detail.processName].filter(Boolean).join(' · ');
        errorMessage.textContent=detail?[task,detail.message].filter(Boolean).join('：'):error.message||'滚动重排失败';
        errorMessage.hidden=false;
        const blockedOrders=new Set(issues.map(issue=>issue.orderId).filter(Boolean));
        if(code==='ROLLING_INFEASIBLE'&&blockedOrders.size&&blockedOrders.size<preview.affectedOrderCount){
          exclude.hidden=false;
          exclude.onclick=()=>{
            closeSurface();buildRolling([...new Set([...request.excluded_order_ids,...blockedOrders])]);
          };
        }
        toast(errorMessage.textContent);
      }
    }finally{
      rollingReplanBusy=button.disabled=false;
      button.textContent='确认并滚动重排';renderActual();
    }
    if(checkAgain)await buildRolling(request.excluded_order_ids);
  }
  const reportEventLabels={report:'报工',completed:'完工报工',scrap:'废品报工'};
  const reportSourceLabels={'aps-quantity-report':'APS 手工报工','mes-report-openapi':'MES 同步入账'};
  const reportLogTime=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',dateStyle:'short',timeStyle:'medium',hour12:false});
  async function showMesReportLogs(page=1){
    const {items,total,totalPages}=await window.BZApi.mesReportLogs(page);
    const pages=Math.max(1,totalPages);
    if(page>pages)return showMesReportLogs(pages);
    closeSurface();
    const rows=items.map(log=>`<tr>
      <td><b>${esc(reportLogTime.format(new Date(log.eventTime)))}</b>${log.timeBasis==='booking'?'<small>入账时间</small>':''}</td>
      <td title="${esc(log.reportCode||log.eventId)}"><b>${esc(log.reportCode||log.eventId)}</b><small>${esc(reportSourceLabels[log.source]||'MES 回传')}</small></td>
      <td><b>${esc(log.orderNo||'—')}</b>${log.manufactureOrderId?`<small>工单 ID ${esc(log.manufactureOrderId)}</small>`:''}<small title="${esc(log.orderLine||'')}">${esc(log.productId||'—')}</small></td>
      <td><b>${esc(log.processName||log.processCode||'—')}</b><small>${esc(log.versionNo||'—')}</small></td>
      <td>${esc(reportEventLabels[log.eventType])}</td><td>${esc(log.reportQuantity??'—')}</td>
    </tr>`).join('');
    const mayReview=window.BZAccess?.can('MES_PUSH','write');
    const reportTable=rows?`
      <div class="tablebox mes-reports-tablebox"><table class="actual-table"><thead><tr><th>记录时间</th><th>单号 / 来源</th><th>工单 / 物料</th><th>工序 / 版本</th><th>类型</th><th>数量</th></tr></thead><tbody>${rows}</tbody></table></div>`:'<p>暂无已入账报工日志。</p>';
    dialog('报工明细',`共 ${total} 笔报工日志`,`${reportTable}
      <div class="tools">${mayReview?'<button class="link blue" type="button" id="openMesReportReview">核对待入账报工</button>':''}
        ${pages>1?`<button class="outline" type="button" id="mesReportsPrev" ${page<=1?'disabled':''}>上一页</button><span>第 ${page} / ${pages} 页</span><button class="outline" type="button" id="mesReportsNext" ${page>=pages?'disabled':''}>下一页</button>`:''}</div>`,null);
    $('#v19DialogCancel').textContent='关闭';
    const changePage=p=>showMesReportLogs(p).catch(error=>toast(error.message||'加载报工日志失败'));
    if($('#mesReportsPrev'))$('#mesReportsPrev').onclick=()=>changePage(page-1);
    if($('#mesReportsNext'))$('#mesReportsNext').onclick=()=>changePage(page+1);
    if($('#openMesReportReview'))$('#openMesReportReview').onclick=()=>showMesReportReview().catch(error=>toast(error.message||'加载 MES 报工核对清单失败'));
  }
  const mesReportStatus={pending:'待确认',imported:'已入账',scheduled:'已用于续排，待入账',conflict:'源明细冲突',absent:'源端已不可见'};
  async function showMesReportReview(page=1,summary=''){
    const mayIntake=window.BZAccess?.can('ORDER_LOCK','write')&&window.BZAccess?.can('SCHEDULE_RUN','write');
    const [{items,total,pageSize},intake]=await Promise.all([
      window.BZApi.mesReports(page),
      mayIntake?window.BZApi.mesScheduleIntake().catch(error=>({error:error.message})):null
    ]);
    const pending=intake?.items||[];
    const orderNos=[...new Set(pending.map(row=>row.orderNo))];
    const pages=Math.max(1,Math.ceil(total/pageSize));
    if(page>pages)return showMesReportReview(pages,summary);
    closeSurface();
    const rows=items.map(({sourceKey,report,status,versionNo,taskId,matchIssue})=>`<tr>
      <td title="${esc(report.reportCode)}"><b>${esc(report.reportCode)}</b><small>${esc(report.voucherDate)}</small></td>
      <td><b>${esc(report.manufactureOrderCode||'—')}</b><small>工单 ID ${esc(report.manufactureOrderId||'—')}</small><small>${esc(report.itemCode||'—')}</small></td>
      <td>${esc(report.processName||report.processCode)}<small>${esc(report.processCode)}</small></td>
      <td>${esc(report.qty)}</td><td>${taskId?`<b>${esc(versionNo||'—')}</b><small title="${esc(taskId)}">${esc(taskId)}</small>`:'—'}</td>
      <td>${esc(matchIssue&&status==='pending'?'待关联':mesReportStatus[status]||status)}${matchIssue?`<small title="${esc(matchIssue)}">${esc(matchIssue)}</small>`:''}</td>
      <td>${['pending','scheduled'].includes(status)?`<button type="button" class="link blue" data-report-key="${esc(sourceKey)}">${matchIssue?'查看原因':'核对入账'}</button>`:''}</td>
    </tr>`).join('');
    dialog('MES 报工核对',summary||`共 ${total} 条 MES 报工明细`,rows?`
      ${pending.length?`<div class="v19-note mes-intake-notice">
        <strong>报工中发现 ${orderNos.length} 张工单尚未排产（${pending.length} 条明细）</strong>
        <p>${esc(orderNos.slice(0,4).join('、'))}${orderNos.length>4?' 等' : ''}。是否锁定并加入生产计划池？</p>
        <details><summary>查看订单明细</summary><ul>${pending.map(row=>`<li>${esc(row.orderNo)} · ${esc(row.productId)} · ${row.reportCount} 笔报工</li>`).join('')}</ul></details>
        <button type="button" class="primary" id="mesScheduleIntake">加入已锁计划池</button>
        <button type="button" class="outline" id="mesScheduleIntakeDismiss">暂不加入</button>
        <p id="mesScheduleIntakeStatus" role="status" hidden></p>
      </div>`:`<div class="v19-note">匹配排产任务或已加入计划池的 MES 原工序后，可核对入账。${intake?.error?' 未排产工单检查失败，请刷新重试。':''}</div>`}
      <div class="tablebox mes-reports-tablebox"><table class="actual-table"><thead><tr><th>报工单号</th><th>生产工单 / 物料</th><th>工序</th><th>报工量</th><th>绑定版本 / 任务</th><th>状态</th><th>操作</th></tr></thead><tbody>${rows}</tbody></table></div>
      <div class="tools"><button class="outline" type="button" id="mesReportsPrev" ${page<=1?'disabled':''}>上一页</button><span>第 ${page} / ${pages} 页</span><button class="outline" type="button" id="mesReportsNext" ${page>=pages?'disabled':''}>下一页</button></div>
    `:'<p>暂无报工记录。</p>',null);
    $('#v19DialogCancel').textContent='关闭';
    const changePage=p=>showMesReportReview(p,summary).catch(error=>toast(error.message||'加载 MES 报工核对清单失败'));
    if($('#mesReportsPrev'))$('#mesReportsPrev').onclick=()=>changePage(page-1);
    if($('#mesReportsNext'))$('#mesReportsNext').onclick=()=>changePage(page+1);
    const dismiss=$('#mesScheduleIntakeDismiss');
    if(dismiss)dismiss.onclick=()=>dismiss.closest('.mes-intake-notice').hidden=true;
    const add=$('#mesScheduleIntake');
    if(add)add.onclick=async()=>{
      add.disabled=true;
      let orderIds;
      try{
        ({orderIds}=await window.BZApi.confirmMesScheduleIntake(pending.map(row=>row.orderId)));
      }catch(error){
        const status=add.closest('.mes-intake-notice').querySelector('#mesScheduleIntakeStatus');
        status.hidden=false;status.textContent=error.message||'加入已锁计划池失败';
        add.disabled=false;
        return;
      }
      closeSurface();
      window.BZEngineUseCurrentPool(orderIds);
      window.dispatchEvent(new Event('bz:order-state-changed'));
      try{
        await window.BZPoolState.openLocked();
        toast(`已加入 ${orderIds.length} 条订单明细，可从 APS 智能排程执行排产`);
      }catch(error){
        toast(`订单已锁定，${error.message||'请刷新生产计划池查看'}`);
      }
    };
    $$('[data-report-key]',$('#v19DialogBody')).forEach(button=>button.onclick=async()=>{
      button.disabled=true;
      const key=button.dataset.reportKey;
      try{await showMesReportConfirmation(items.find(item=>item.sourceKey===key),page,summary)}
      catch(error){toast(error.message||'加载匹配任务失败')}
      finally{button.disabled=false}
    });
  }
  const reportPlanTime=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});
  async function showMesReportConfirmation(item,page,summary){
    const {items:tasks,intakeTarget}=await window.BZApi.mesReportTasks(item.sourceKey);
    const report=item.report;
    const taskText = t => [t.versionNo, t.orderLine, t.processName, t.resourceCode,
      t.planStart && reportPlanTime.format(new Date(t.planStart)), t.taskId].filter(Boolean).join(' · ');
    const taskControl = intakeTarget
      ? `<div><small>入账到原工单工序</small><b>${esc([intakeTarget.orderNo,intakeTarget.orderLine,intakeTarget.processName||intakeTarget.processCode].filter(Boolean).join(' · '))}</b></div>`
      : !tasks.length
      ? `<div class="v19-note" role="status">${esc(item.matchIssue||'未找到可入账的排产任务或原工单工序，请核对工单和工艺路线。')} 报工已保存在核对清单。</div>`
      : tasks.length === 1
      ? `<div><small>已匹配排产任务</small><b>${esc(taskText(tasks[0]))}</b></div>`
      : `<label><small>匹配到多条任务，请选择本次报工对应的任务</small><select id="mesReportTask">
          <option value="">选择排产任务</option>
          ${tasks.map(t=>`<option value="${esc(t.taskId)}">${esc(taskText(t))}</option>`).join('')}</select></label>`;
    dialog('核对 MES 报工',`${report.reportCode} · ${report.manufactureOrderCode}`,`
      <div class="v19-grid"><div><small>本次报工数量</small><b>${esc(report.qty??'—')}</b></div>
        <div><small>工单 ID</small><b>${esc(report.manufactureOrderId||'—')}</b></div>
        <div><small>物料 / 工序</small><b>${esc(report.itemCode)} · ${esc(report.processName||report.processCode)}</b></div></div>
      <div class="task-quantity-field">${taskControl}</div>
      <button type="button" class="link blue" id="mesReportsBack">返回 MES 报工核对</button>
    `,(tasks.length||intakeTarget)?async()=>{
      const taskId=tasks.length===1?tasks[0].taskId:$('#mesReportTask')?.value;
      if(!intakeTarget&&!taskId){toast('请选择对应的排产任务');return}
      const confirm=$('#v19DialogConfirm');
      confirm.disabled=true;
      try{
        const result=await window.BZApi.confirmMesReport(item.sourceKey,intakeTarget?{orderId:intakeTarget.orderId}:{taskId});
        await showMesReportReview(page,result.duplicate?'此明细已入账，无需重复处理':intakeTarget?'报工已记入原工单工序':'报工已入账，计划实绩正在刷新');
        await window.BZBackendHydration?.refresh?.();
      }catch(error){
        if(error.detail?.code==='REPORT_PLAN_CHANGED'||error.detail?.code==='MES_REPORT_TASK_MISMATCH'){
          closeSurface();toast(error.message);
          await Promise.all([showMesReportReview(page,error.message),window.BZBackendHydration?.refresh?.()])
            .catch(refreshError=>toast(refreshError.message||'报工清单刷新失败'));
        }else toast(error.message||'报工入账或页面刷新失败')
      }
      finally{confirm.disabled=false}
    }:null);
    $('#v19DialogConfirm').textContent='确认入账';
    $('#mesReportsBack').onclick=()=>showMesReportReview(page,summary).catch(error=>toast(error.message||'加载 MES 报工核对清单失败'));
  }
  async function syncActual(){
    const button=$('#syncActualBtn');
    if(button?.disabled)return;
    if(button){button.disabled=true;button.textContent='同步中…'}
    try{
      const result=await window.BZApi.syncMesActual();
      if(result.transport==='mes-openapi'){
        const summary=result.complete===false
          ? `MES 仅返回首批 ${result.fetched}${result.expected!=null?`/${result.expected}`:''} 条（接口分页未生效，历史数据未被覆盖）· 新增 ${result.new} 条 · 已存在 ${result.unchanged} 条 · 冲突 ${result.conflicts} 条`
          : `拉取 ${result.fetched} 条 · 新增 ${result.new} 条 · 已存在 ${result.unchanged} 条 · 冲突 ${result.conflicts} 条 · 缺少标识 ${result.missingIdentity} 条`;
        await showMesReportReview(1,summary);
      }else{
        toast('Node-RED 已受理 MES 报工同步');
        window.setTimeout(()=>window.BZBackendHydration?.refresh?.(),3000);
      }
    }catch(error){toast(error.message||'MES 报工同步失败')}
    finally{if(button){button.disabled=false;button.textContent='↻ 同步 MES 报工'}}
  }
  function exportResult(){
    const label=isFilteredResultList()?'筛选结果':resultWorkshopName();
    const lines=[['排产版本','车间分组','设备','设备名称','生产订单','产品','工序','计划数量','设备占用开始','设备占用结束','生产开始','生产结束','准备分钟','生产分钟','设备总占用分钟','任务状态']];
    for(const {task,device,occupied,times,state} of resultTaskRows(resultViewMode==='list')){
      const shop=device?.shop||'';
      const processing=Math.max(1,Math.round(occupied.productionMinutes));
      lines.push([version,shop||'—',device?.code||task.device,device?.name||'—',task.order,task.product,task.process,task.qty,
        times.start,times.end,times.productionStart,times.productionEnd,occupied.setupMinutes,processing,occupied.setupMinutes+processing,state.label]);
    }
    const csv='\ufeff'+lines.map(row=>row.map(value=>`"${String(value??'').replace(/"/g,'""')}"`).join(',')).join('\n');
    const link=document.createElement('a');
    link.href=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'}));
    link.download=`${resultMode()==='preview'?'预排结果':'排产结果'}_${label}_${version}.csv`;
    link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),500);
    toast(`${label}已导出`);
  }
  const naturalTimeTimer=window.setInterval(refreshNaturalTimeLines,30000);
  window.addEventListener('beforeunload',()=>window.clearInterval(naturalTimeTimer),{once:true});
  function workshopModeByName(name){const hit=Object.entries(resultWorkshopConfig).find(([,v])=>v.name===name||v.shop===name);return hit?hit[0]:'front'}
  function clearRiskAdjustmentFocus(){$$('.risk-adjust-focus-task,.risk-adjust-focus-time').forEach(el=>el.classList.remove('risk-adjust-focus-task','risk-adjust-focus-time'))}
  function focusRiskAdjustmentTarget(target={}){
    clearRiskAdjustmentFocus();
    const candidates=loadTasks.map((t,index)=>({t,index})).filter(x=>x.t.order===target.order);
    const processText=String(target.process||'').trim();
    const taskHit=candidates.find(x=>processText&&(String(x.t.process||'').includes(processText)||processText.includes(String(x.t.process||''))))||candidates.find(x=>target.currentDevice&&x.t.device===target.currentDevice)||candidates[0];
    if(taskHit){
      const el=$(`[data-load-task-index="${taskHit.index}"]`);
      if(el){el.classList.add('risk-adjust-focus-task');el.scrollIntoView({behavior:'smooth',block:'center',inline:'center'});setTimeout(()=>el.classList.remove('risk-adjust-focus-task'),5200);el.click()}
      const extra=target.action==='overtime'?`；${target.date} 已加载特殊班次 ${target.startTime||'18:00'}—${target.endTime||''}`:target.action==='device'?(target.targetDevice?`；建议调整至 ${target.targetDevice}`:''):'';
      toast(`已定位 ${target.order} 对应甘特任务；当前为调整排产状态${extra}`);return;
    }
    toast(`已进入调整排产状态；未找到 ${target.order} 的可见甘特任务，请按订单/设备定位`)
  }
  function applyRiskOvertimeToScale(target={}){
    if(target.action!=='overtime'||!target.date||!target.workshop)return;
    const dayIndex=dayKeys.indexOf(String(target.date));if(dayIndex<0)return;
    const startText=target.startTime||'18:00',endText=target.endTime||timeText(minuteOf(startText)+(Number(target.hours)||0)*60),endMinute=minuteOf(endText);
    applyOvertimeCalendarRule(target.workshop,dayIndex,endMinute,{order:target.order,process:target.process,specialStart:startText});
    const processText=String(target.process||'').trim(),exact=loadTasks.find(t=>t.order===target.order&&processText&&(String(t.process||'').includes(processText)||processText.includes(String(t.process||''))));
    if(!exact&&target.currentDevice&&devices.some(d=>d.code===target.currentDevice)){
      const source=loadTasks.find(t=>t.order===target.order),actual=actualTasks.find(t=>t.order===target.order&&String(t.process||'').includes(processText));
      const start=pointFromDayMinute(dayIndex,minuteOf(startText),target.workshop),end=pointFromDayMinute(dayIndex,endMinute,target.workshop);
      loadTasks.push({device:target.currentDevice,start,len:Math.max(.00001,end-start),order:target.order,product:source?.product||actual?.product||'当前生产订单',process:processText||actual?.process||'待调整任务',qty:Number(actual?.plan||source?.qty||0),tone:'risk',before:source?.process?`${source.process}(已完成)`:'—',after:'完工',_riskSuggestedDraft:true});
    }
    resultAdjustDirty=true;
  }
  function openAdjustmentTarget(target={}){
    if(isSnapshotView())returnCurrentResult();
    showAllResultStatuses();
    resultWorkshopMode=workshopModeByName(target.workshop);resultDeviceFilter='';resultViewMode='gantt';
    if(!resultAdjustMode)enterResultAdjustMode();
    if(target.action==='overtime')applyRiskOvertimeToScale(target);
    updateResultHeader();renderLoad();
    setTimeout(()=>focusRiskAdjustmentTarget(target),100);
  }

  function hydrateActualItems(items,sourceId){
    actualVersionId=sourceId;
    const codes = new Map((officialBackendSnapshot?.resources || []).map(r => [r.c_resource_id, r.c_resource_code]));
    actualTasks=(items||[]).filter(item=>item.c_task_status!=='cancelled').map((item,i)=>{
      const start=String(item.d_plan_start_time||item.planStart||''),end=String(item.d_plan_end_time||'');
      return {
        id:item.c_task_id||item.id||`backend-${i}`,taskId:item.c_task_id,
        date:start.slice(0,10),time:start&&end?`${start.slice(11,16)}—${end.slice(11,16)}`:'',
        order:item.c_order_no||item.c_order_id||item.order||'—',
        product:item.c_product_id||item.product||'—',
        process:item.c_process_name||item.c_process_code||item.process||item.c_order_process_id||'—',
        device:codes.get(item.c_resource_id)||item.c_resource_id||item.device||'—',
        plan:Number(item.n_plan_quantity||item.plan||0),
        actual:item.has_report===false||item.actual_quantity==null?null:Number(item.actual_quantity),
        erpStatus:item.erp_business_status,taskStatus:item.c_task_status,dispatchStatus:item.dispatch_status,canRoll:item.can_roll_default===true,
        canChangePlanStatus:item.can_change_plan_status===true,dispatchBatch:item.dispatch_batch,
        rollingQuantity:item.rolling_quantity==null?null:Number(item.rolling_quantity),
        paused:item.c_task_status==='paused',pendingSchedule:item.c_task_status==='pending_schedule',
        remark:item.c_task_status==='paused'?(item.c_freeze_reason||''):''
      };
    });
    const filterDates=[...new Set(actualTasks.map(task=>task.date).filter(Boolean))].sort();
    const dateSelect=$('#actualDateFilter'),previousDate=dateSelect.value;
    dateSelect.replaceChildren(new Option('全部日期',''),...filterDates.map(date=>new Option(date,date)));
    if(filterDates.includes(previousDate))dateSelect.value=previousDate;
  }
  function hydrateBackendActuals(scheduleVersionId, items){
    const backendVersion=officialBackendSnapshot?.backendVersion;
    if(!backendVersion||backendVersion.c_schedule_version_id!==scheduleVersionId)return;
    officialBackendSnapshot.actualItems=items.map(item=>({...item}));
    $('#actualBaseline').textContent=`当前计划 ${backendVersion.c_schedule_version_no||'—'} · 后端正式版本`;
    hydrateActualItems(items,scheduleVersionId);
    renderActual();
  }
  function showLoadError(){
    if(scheduleLoadStatus==='ready')return;
    scheduleLoadStatus='error';
    renderLoad();
  }
  function hydrateBackendTasks(items, backendVersion, actualItems=[], resources=[], options={}){
    scheduleLoadStatus='ready';
    const mode=options.viewMode||'current';
    const incomingVersionId=backendVersion?.c_schedule_version_id||'';
    const focusTimeline=versionId!==incomingVersionId||mode!==resultMode();
    const keepListFilters=mode==='current'&&resultMode()==='current'&&Boolean(versionId);
    const keepingActuals=mode==='current'&&options.deferActuals&&Boolean(incomingVersionId)&&
      officialBackendSnapshot?.backendVersion?.c_schedule_version_id===incomingVersionId;
    if(mode==='current'){
      if(keepingActuals)actualItems=officialBackendSnapshot.actualItems;
      // 正式数据刷新只更新返回缓存，不能覆盖用户正在查看的候选或历史版本。
      officialBackendSnapshot={elapsedSegments:options.elapsedSegments||[],items:(items||[]).map(x=>({...x})),backendVersion,actualItems:(actualItems||[]).map(x=>({...x})),resources:(resources||[]).map(x=>({...x}))};
      if(!keepingActuals)$('#actualBaseline').textContent=`当前计划 ${backendVersion?.c_schedule_version_no||'—'} · 后端正式版本`;
      if(options.deferActuals&&resultAdjustDirty)return;
      if(isSnapshotView()&&!options.activateCurrent){
        if(!keepingActuals){hydrateActualItems(actualItems,incomingVersionId);renderActual()}
        return;
      }
      if(options.activateCurrent&&isSnapshotView()&&officialResultSnapshot){
        resultWorkshopMode=officialResultSnapshot.workshopMode;
        Object.keys(resultOrderMeta).forEach(key=>delete resultOrderMeta[key]);
        Object.assign(resultOrderMeta,officialResultSnapshot.orderMeta);
      }
    }
    version=backendVersion?.c_schedule_version_no||backendVersion||'—';
    versionId=incomingVersionId;
    setResultContext(mode,version,backendVersion?.d_create_time,keepListFilters);
    // 每次正式版本刷新都重建日期轴。旧逻辑只在首次加载时填充 days，
    // 导致采纳新版本后仍沿用旧日期范围，后续日期的任务被压到时间轴末端。
    days.splice(0, days.length);
    dayKeys.splice(0,dayKeys.length);
    const localDateKey=d=>resultTimeFormatter.format(d).slice(0,10);
    const elapsed=mode==='current'?(options.elapsedSegments||[]):[];
    const dates=[...(items||[]),...elapsed.map(s=>({d_plan_start_time:s.start,d_plan_end_time:s.end}))].flatMap(row=>[row.d_plan_start_time,row.d_plan_end_time,row.d_setup_start_time])
      .filter(Boolean).map(value=>new Date(value)).filter(d=>Number.isFinite(d.getTime())).map(localDateKey);
    if(mode==='current'&&dates.length)dates.push(localDateKey(demoNow()));
    dates.sort();
    const dayOffsets=new Map();
    if(dates.length){
      const last=dates[dates.length-1];
      for(const cursor=new Date(`${dates[0]}T00:00:00Z`);cursor.toISOString().slice(0,10)<=last;cursor.setUTCDate(cursor.getUTCDate()+1)){
        const key=cursor.toISOString().slice(0,10);
        dayOffsets.set(key,days.length);
        dayKeys.push(key);
        days.push(`${key.slice(5)} ${['周日','周一','周二','周三','周四','周五','周六'][cursor.getUTCDay()]}`);
      }
    }
    const externalItems=(items||[]).filter(item=>item.j_schedule_details?.processingMode==='outsource');
    const externalLane=item=>`委外 · ${item.c_order_no||item.c_order_id} · ${item.c_process_name||item.c_order_process_id}`;
    const externalResources=externalItems.map(item=>({c_resource_code:externalLane(item),
      c_resource_name:item.j_schedule_details.outsourceRule?.supplier||item.c_process_name,c_workshop_code:'委外加工'}));
    const referenced=new Set((items||[]).map(item=>item.c_resource_id));
    const scheduledResources=(resources||[]).filter(row=>row.b_enabled!==false||referenced.has(row.c_resource_id));
    const planResources=[...scheduledResources,...new Map(externalResources.map(r=>[r.c_resource_code,r])).values()];
    registerActualWorkshops(planResources);
    devices.splice(0,devices.length,...planResources.map(r=>({code:r.c_resource_code||r.c_resource_id,
      name:r.c_resource_name||r.c_resource_code,shop:r.c_workshop_code||'—',retired:r.b_enabled===false,load:0})));
    // Backend timestamps are absolute instants; the Gantt point is a
    // calendar-aware position. Converting to a plain 24-hour day fraction
    // made an 08:00—11:00 task occupy only 3/24 of a 08:00—18:00 column.
    const toPoint=(value,deviceCode)=>{
      const d=new Date(value);if(Number.isNaN(d.getTime()))return 0;
      const time=resultTimeFormatter.format(d),dayIndex=dayOffsets.get(time.slice(0,10));
      if(dayIndex==null)return 0;
      const shop=devices.find(device=>device.code===deviceCode)?.shop||resultWorkshopShop();
      return pointFromDayMinute(dayIndex,minuteOf(time.slice(11,16))+d.getUTCSeconds()/60,shop);
    };
    const stagesByOrder=new Map(),stageRanks=new Map();
    for(const item of items||[]){
      if(!item.c_order_process_id||item.n_sequence_no==null)continue;
      if(!stagesByOrder.has(item.c_order_id))stagesByOrder.set(item.c_order_id,new Map());
      stagesByOrder.get(item.c_order_id).set(item.c_order_process_id,item);
    }
    for(const steps of stagesByOrder.values()){
      [...steps.values()].sort((a,b)=>a.n_sequence_no-b.n_sequence_no).forEach((step,index)=>{
        stageRanks.set(step.c_order_process_id,index);
      });
    }
    function positionInPath(item,path,name){
      const rank=stageRanks.get(item.c_order_process_id);
      if(stagesByOrder.get(item.c_order_id)?.size===path.length&&path[rank]===name)return rank;
      const ordinal=Number(item.n_sequence_no)-1;
      if(path[ordinal]===name)return ordinal;
      const index=path.indexOf(name);
      return index===path.lastIndexOf(name)?index:-1;
    }
    const taskRows=(items||[]).filter(item=>item.c_task_status!=='cancelled'&&item.d_plan_start_time&&item.d_plan_end_time).map(item=>{const processPath=(item.c_route_process_path||'').split(' → ').map(value=>String(value||'').trim()).filter(Boolean);const resource=(resources||[]).find(r=>r.c_resource_id===item.c_resource_id);const external=item.j_schedule_details?.processingMode==='outsource';const device=external?externalLane(item):(item.c_resource_code||resource?.c_resource_code||item.c_resource_id||'—');const start=toPoint(item.d_plan_start_time,device),end=toPoint(item.d_plan_end_time,device);const process=item.c_process_name||item.c_order_process_id||'—';const pathIndex=positionInPath(item,processPath,process);return {order:item.c_order_no||item.c_order_id||'—',orderId:item.c_order_id||'',sales:item.c_sales_order_no||'—',customer:item.c_customer_name||item.c_customer_id||'—',due:item.d_customer_due_time||'—',product:item.c_product_id||'—',materialName:item.c_product_name||'',process,processPath,mode:external?'委外':'自制',externalStart:external?item.d_plan_start_time:null,externalEnd:external?item.d_plan_end_time:null,before:pathIndex>0?processPath[pathIndex-1]:'—',after:pathIndex<0?'—':processPath[pathIndex+1]||'完工',device,qty:Number(item.n_plan_quantity||item.n_order_quantity||0),start,len:Math.max(1/1440,end-start),tone:item.c_task_status==='delayed'?'risk':'normal',status:item.c_task_status||'pending',taskId:item.c_task_id,dispatchStatus:item.c_mes_dispatch_status,dispatchBatch:item.c_mes_first_batch_id,dispatchBlockReason:item.mesBlockReason,mesInProgress:item.j_schedule_details?.mesInProgress,_durationMinutes:item.n_processing_minutes==null?undefined:Number(item.n_processing_minutes),persistedStart:start,planTimes:{start:item.d_plan_start_time,end:item.d_plan_end_time,setup:item.d_setup_start_time},setupStart:item.d_setup_start_time?toPoint(item.d_setup_start_time,device):undefined,toolingDisplay:item.j_schedule_details?.toolingDisplay||item.j_schedule_details?.toolInstanceIds||[],workSegments:(item.j_work_segments||[]).map(s=>[toPoint(s.start,device),toPoint(s.end,device)]),erpStatus:item.erp_business_status,replanPreparation:item.replanPreparation,setupReason:item.c_setup_reason,setupMinutes:Number(item.n_setup_minutes||0),setupPredecessorTaskId:item.c_setup_predecessor_task_id,setupResource:device}});
    // 当前正式结果也要从任务接口回填订单主档信息，不能只在历史快照里显示销售订单/客户/交期。
    taskRows.forEach(item=>{if(!item.order)return;const current=resultOrderMeta[item.order]||{};resultOrderMeta[item.order]={sales:item.sales&&item.sales!=='—'?item.sales:(current.sales||'—'),customer:item.customer&&item.customer!=='—'?item.customer:(current.customer||'—'),due:item.due&&item.due!=='—'?item.due:(current.due||'—')}});
    elapsedSegments=elapsed.map(s=>({device:s.c_resource_code,order:s.c_order_no,
      start:toPoint(s.start,s.c_resource_code),end:toPoint(s.end,s.c_resource_code)}));
    loadTasks=taskRows;
    if(resultListOrderNo&&!loadTasks.some(task=>task.order===resultListOrderNo))resultListOrderNo='';
    if(resultListDeviceCode&&!loadTasks.some(task=>task.device===resultListDeviceCode))resultListDeviceCode='';
    if(mode==='current'&&!keepingActuals)hydrateActualItems(actualItems,incomingVersionId);
    version=backendVersion?.c_schedule_version_no||backendVersion||'—';
    versionId=backendVersion?.c_schedule_version_id||'';
    if(mode!=='current'){
      Object.keys(resultOrderMeta).forEach(key=>delete resultOrderMeta[key]);
      (options.orders||[]).forEach(order=>{resultOrderMeta[order.order]={sales:order.sales||'—',customer:order.customer||'—',due:order.dueFull||order.due||'—'}});
      const firstDevice=devices.find(d=>loadTasks.some(t=>t.device===d.code));
      if(firstDevice)resultWorkshopMode=workshopModeByName(firstDevice.shop);
    }
    if(mode==='current'){
      const periods=(items||[]).flatMap(t=>[t.d_plan_start_time,t.d_plan_end_time]).map(at=>Date.parse(at)).filter(Number.isFinite).sort((a,b)=>a-b);
      $('#resultPeriod').textContent=periods.length?`排程周期：${resultTimeFormatter.format(periods[0])} — ${resultTimeFormatter.format(periods[periods.length-1])}`:'排程周期：暂无排产任务';
      officialResultSnapshot=cloneResultSnapshot();
    }
    updateResultHeader();renderLoad({focusTimeline});
    if(mode==='current'&&!keepingActuals)renderActual();
    window.dispatchEvent(new CustomEvent('bz:result-context-changed'));
  }
  window.addEventListener('bz:calendar-runtime-updated',()=>{
    // 班次改变后，从保存的绝对时间重新换算正式任务位置。
    if(isSnapshotView()||resultAdjustMode||!officialBackendSnapshot?.backendVersion)return;
    const {items,backendVersion,resources,elapsedSegments}=officialBackendSnapshot;
    hydrateBackendTasks(items,backendVersion,undefined,resources,{deferActuals:true,elapsedSegments});
  });
  function openCapacityPeriod(period){
    if(isSnapshotView())returnCurrentResult();
    showAllResultStatuses();
    resultWorkshopMode=workshopModeByName(period.workshop);resultViewMode='gantt';resultDeviceFilter=period.device;
    updateResultHeader();renderLoad();
    const row=Array.from(document.querySelectorAll('[data-result-device-row]')).find(node=>node.dataset.resultDeviceRow===period.device);
    const index=loadTasks.findIndex(task=>task.taskId===period.taskId);
    const target=index>=0?row?.querySelector('[data-load-task-index="'+index+'"]'):null;
    (target||row)?.scrollIntoView({block:'center',inline:'center'});target?.focus()
  }
  window.BZResultData=Object.freeze({openCapacityPeriod,getState:()=>({version,versionId,mode:resultMode(),days:[...days],tasks:loadTasks.map(t=>({...t})),devices:devices.map(d=>({...d})),workshop:resultWorkshopMode}),loadBackendSnapshot,getLoadedHistoricalVersion:()=>historicalResultVersion,returnCurrentResult,getWorkshopLabel:resultWorkshopName,setWorkshop:setResultWorkshop,hydrateBackendTasks,hydrateBackendActuals,showLoadError,refresh:()=>{updateResultHeader();renderLoad();renderActual();},openAdjustmentTarget});
  function openRollingParams(){const settings=$('[data-page="settings"]');settings?.click();setTimeout(()=>document.querySelector('[data-rule-target="rolling"]')?.click(),0)}
  function bind(){ensureSurfaces();ensureHistoricalReturn();$$('[data-result-workshop]').forEach(btn=>btn.onclick=openResultWorkshop);$('.result-nav-parent')?.addEventListener('click',()=>setTimeout(updateResultNavigation,0));$('#exportResultBtn')&&($('#exportResultBtn').onclick=exportResult);$('#actualDateFilter').onchange=renderActual;$('#actualStatusFilter').onchange=renderActual;$('#actualSearch').oninput=renderActual;const actualReset=$('#actualFilterReset');if(actualReset)actualReset.onclick=()=>{$('#actualDateFilter').value='';$('#actualStatusFilter').value='';$('#actualSearch').value='';renderActual()};$('#syncActualBtn').onclick=syncActual;if($('#viewMesReportsBtn'))$('#viewMesReportsBtn').onclick=()=>showMesReportLogs().catch(error=>toast(error.message||'加载报工日志失败'));$('#rollingParamBtn')&&($('#rollingParamBtn').onclick=openRollingParams);$('#buildRollingBtn').onclick=()=>buildRolling();$('#selectAllActual').onchange=e=>{
    for(const row of filteredActual().filter(canManageActual)){
      if(e.target.checked)selected.add(row.id);else selected.delete(row.id);
    }
    renderActual();
  };
  for(const [id,action,paused] of [['pauseSelectedActual','pause',false],['resumeSelectedActual','resume',true]]){
    $('#'+id).onclick=()=>openActualStatusDialog(action,filteredActual().filter(row=>selected.has(row.id)&&canManageActual(row)&&row.paused===paused));
  }}
  let lastActualPermissions;
  window.addEventListener('bz:access-updated',()=>{
    const allowed=[mayChangeActualStatus(),mayReplanActual()].join(',');
    if(allowed===lastActualPermissions)return;
    lastActualPermissions=allowed;
    if(actualTasks.length)renderActual();
  });

  bind();bindResultStatusFilters();const initialVersionText=$('#resultVersionText');if(initialVersionText)initialVersionText.textContent=version;const initialBadge=$('#pushMesBadge');if(initialBadge)initialBadge.textContent='0';updateResultHeader();renderLoad();renderActual();
})();
