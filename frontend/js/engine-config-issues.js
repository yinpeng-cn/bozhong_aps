(()=>{
  const $=id=>document.getElementById(id);
  const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const labels={device:'机台',process:'工艺',tooling:'工装',calendar:'车间日历',pool:'物料齐套'};
  const tabNames={takt:'节拍',devices:'设备适配',tools:'工装要求',structure:'路线工序',outsource:'加工类型'};
  const dialog=document.createElement('dialog');
  dialog.id='engineIssueDialog';
  dialog.setAttribute('aria-labelledby','engineIssueTitle');
  dialog.innerHTML=`<header><div><h2 id="engineIssueTitle">排产待处理项</h2><p id="engineIssueSummary" role="status"></p></div>
    <button type="button" class="engine-issue-close" aria-label="关闭清单">×</button></header>
    <div id="engineIssueList"></div><footer><span id="engineIssueStatus" role="status"></span>
    <button type="button" class="outline" id="engineIssueCheck">重新校验</button>
    <button type="button" class="primary" id="engineIssueReturn">返回排产引擎</button></footer>`;
  const tracker=document.createElement('aside');
  tracker.id='engineIssueTracker';
  tracker.hidden=true;
  tracker.innerHTML='<div role="status"><b></b><small></small></div><button type="button" class="outline">查看清单</button>';
  document.body.append(dialog,tracker);
  const entry=$('engineIssueEntry');
  let session=null,groups=[],pendingCheck,revision=0,opening=false;

  function targetLabel(target){
    const type=labels[target.kind];
    const name=target.name && target.name!==target.code ? target.name : '';
    const ref=[name,target.code||target.id].filter(Boolean).join(' · ');
    if(target.kind==='process')return [target.processName||target.name||'工艺',tabNames[target.tab]||'工艺配置'].join(' · ');
    if(target.kind==='device' && !ref)return '选择机台';
    return [target.missing?'新增'+type:type,ref,target.instanceCode].filter(Boolean).join(' · ');
  }
  function normalize(readiness,conflicts){
    const byOrder=new Map(session.orders.map(row=>[row.c_order_id,row]));
    const info=new Map(readiness.map(item=>[item.orderId,item]));
    const collected=new Map();
    function add(owner,issue,runtime){
      const orderId=issue.orderId||owner.orderId;
      const item=info.get(orderId)||{},row=byOrder.get(orderId)||{};
      const context={...item,...owner,...issue,orderId};
      const targets=issue.code==='MATERIAL_NOT_READY' && orderId
        ? [{kind:'pool',id:orderId,code:context.orderNo||row.c_order_no||orderId}]:issue.targets||[];
      const actions=targets.filter(target=>labels[target.kind]).map(target=>({
        processId:context.processId,processCode:context.processCode,processName:context.processName,
        routeId:context.routeId||context.effectiveRouteId||context.routeCode,variantCode:context.routeVariant,
        orderId,...target
      }));
      const machine=actions.find(target=>target.kind==='device' && (target.id||target.code));
      const key=JSON.stringify(machine && issue.code==='ROUTE_DURATION_MISSING'
        ? [issue.code,machine.id||machine.code,machine.bindingProcessCode||machine.processCode]
        : [issue.code,issue.message,context.processCode,actions.map(t=>[t.kind,t.id||t.code,t.routeId,t.variantCode,t.tab,t.instanceCode])]);
      let group=collected.get(key);
      if(!group){
        group={message:issue.message||issue.reason||'排产条件未满足',contexts:new Set(),actions:[],required:false,runtime:false};
        collected.set(key,group);
      }
      group.required ||= issue.required!==false;
      group.runtime ||= issue.rerunRequired ?? runtime;
      const order=context.orderNo||row.c_order_no||orderId, product=context.productId||row.c_product_id;
      group.contexts.add([order && '订单 '+order,product && '产品 '+product,context.processName||context.processCode].filter(Boolean).join(' · '));
      for(const action of actions){
        const same=a=>a.kind===action.kind && a.id===action.id && a.code===action.code && a.tab===action.tab &&
          a.instanceCode===action.instanceCode && a.processCode===action.processCode && (a.kind!=='process' ||
          (a.routeId===action.routeId && a.variantCode===action.variantCode && (a.routeId||a.orderId===action.orderId)));
        if(!group.actions.some(same))group.actions.push(action);
      }
    }
    for(const item of readiness){
      if(item.configIssues?.length)item.configIssues.forEach(issue=>add(item,issue,false));
      else if(item.ready===false)add(item,{code:item.reasonCode,message:item.reason},false);
    }
    for(const conflict of conflicts){
      if(conflict.configIssues?.length)conflict.configIssues.forEach(issue=>add(conflict,issue,true));
      else add(conflict,conflict,true);
    }
    return [...collected.values()].sort((a,b)=>Number(b.required)-Number(a.required));
  }

  function summary(){
    if(!groups.length)return '前置校验已通过，可以重新执行排产引擎';
    const optional=groups.filter(group=>!group.required).length;
    if(optional===groups.length)return `前置校验已通过，仍有 ${optional} 项可完善`;
    return `还剩 ${groups.length} 项待处理${optional?'，其中 '+optional+' 项可完善':''}`;
  }
  function render(){
    const page=document.querySelector('.page.show')?.id;
    tracker.hidden=!session || !Object.hasOwn(labels,page) || dialog.open;
    entry.hidden=!session;
    if(!session)return;
    const status=session.error || (session.checking?'正在重新校验…':'');
    const caption=summary();
    entry.textContent=`配置清单（${groups.length}）`;
    tracker.querySelector('b').textContent=status||caption;
    tracker.querySelector('small').textContent=groups.slice(0,2).map(group=>group.message).join('；')||'返回引擎可再次执行排产';
    $('engineIssueSummary').textContent=caption;
    $('engineIssueStatus').textContent=status;
    $('engineIssueCheck').disabled=session.checking||opening;
    const mayEdit=!window.BZAccess?.state.ready || window.BZAccess.can('MASTER_DATA_WRITE','write');
    $('engineIssueList').innerHTML=groups.map((group,index)=>{
      const contexts=[...group.contexts].filter(Boolean).map(esc);
      const context=contexts.length>1?`<details><summary>${contexts.length} 条关联订单或工序</summary>${contexts.join('<br>')}</details>`:contexts[0]||'';
      const routes=group.actions.filter(a=>a.kind==='process');
      const buttonLabel=action=>targetLabel(action)+(action.kind==='process' && routes.length>1?' · '+(action.variantCode||action.routeId||action.orderId):'');
      const canOpen=action=>action.kind==='pool'?(!window.BZAccess?.state.ready || window.BZAccess.can('ORDER_POOL_VIEW')):mayEdit;
      const buttons=group.actions.map((action,i)=>`<button type="button" class="outline" data-group="${index}" data-action="${i}" ${opening||!canOpen(action)?'disabled':''}>${esc(buttonLabel(action))} ↗</button>`).join('');
      const note=group.runtime?'需重新执行排产确认':group.required?'':'备选配置，可继续排产';
      return `<article><h3>${esc(group.message)}</h3><div class="engine-issue-context">${context}</div>
        ${note?`<small>${note}</small>`:''}${buttons?`<div class="engine-issue-actions">${buttons}</div>`:''}</article>`;
    }).join('');
  }
  function showList(){
    if(!session)return;
    if(!dialog.open)dialog.showModal();
    render();
  }
  function reset(){
    ++revision;
    clearTimeout(pendingCheck);
    session=null;groups=[];opening=false;
    if(dialog.open)dialog.close();
    render();
  }
  function track(orders,items,conflicts=[]){
    reset();
    const formalTaskIds=[...new Set(conflicts.flatMap(c=>[c.formalToolingTaskId,...(c.configIssues||[]).map(i=>i.formalToolingTaskId)]).filter(Boolean))];
    session={orders,conflicts,formalTaskIds,checking:false,error:''};
    groups=normalize(items,conflicts);
    if(!groups.length){reset();return false}
    showList();
    return true;
  }
  async function check(seq){
    if(!session || seq!==revision)return;
    try{
      const result=await window.BZApi.scheduleReadiness(session.orders.map(row=>row.c_order_id),session.formalTaskIds);
      if(seq!==revision)return;
      if(!Array.isArray(result.items) || result.items.length!==session.orders.length)throw new Error('复查结果不完整');
      const rechecked=session.formalTaskIds.length>0;
      if(rechecked && !Array.isArray(result.formalToolingIssues))throw new Error('工装复查结果不完整');
      const retained=session.conflicts.filter(c=>!c.formalToolingTaskId).flatMap(c=>{
        if(!c.configIssues?.length)return [c];
        const issues=c.configIssues.filter(issue=>!issue.formalToolingTaskId);
        return issues.length?[{...c,configIssues:issues}]:[];
      });
      groups=normalize(result.items,[...retained,...(result.formalToolingIssues||[])]);
    }catch(error){
      if(seq===revision)session.error='复查失败，请重试。'+(error.message||'');
    }finally{
      if(seq===revision){session.checking=false;render()}
    }
  }
  function requestCheck(delay=0){
    if(!session)return;
    const seq=++revision;
    clearTimeout(pendingCheck);
    session.checking=true;session.error='';
    render();
    pendingCheck=setTimeout(()=>check(seq),delay);
  }
  function goTo(page){
    const nav=document.querySelector(`.side [data-page="${page}"]`);
    if(!nav || nav.disabled)throw new Error('当前账号无法打开该配置页');
    if(!$(page).classList.contains('show'))nav.click();
    if(!$(page).classList.contains('show'))throw new Error('配置页未打开，请重试');
  }
  function closeEditors(){
    if($('drawer').classList.contains('show'))$('mask').click();
    if($('toolingModal').classList.contains('open'))$('toolingModalClose').click();
    if($('toolingDrawer').classList.contains('open'))$('toolingDrawerClose').click();
  }
  async function openTarget(target){
    if(opening || !target)return;
    opening=true;
    const active=session;
    render();
    try{
      closeEditors();
      goTo(target.kind);
      let opened;
      if(target.kind==='device')opened=await window.BZDevicePage.openConfiguration(target);
      if(target.kind==='process')opened=await window.BZProcessModel.openRouteAtStep(target.routeId||target.routeCode,target.variantCode,target.processCode,target.processName,target.orderId,target.tab,target.processId);
      if(target.kind==='tooling')opened=await window.JGTooling.openConfiguration(target);
      if(target.kind==='pool')opened=await window.BZPrototypeState.openMaterialDetail(target.id,target.code);
      if(target.kind==='calendar')opened=await window.BZCalendarPage.openWorkshop(target.code);
      if(session===active && opened)dialog.close();
    }catch(error){
      if(session===active)session.error=error.message||'配置项打开失败，请重新校验';
    }finally{
      opening=false;render();
    }
  }
  dialog.addEventListener('click',event=>{
    const button=event.target.closest('[data-group]');
    if(button)openTarget(groups[button.dataset.group]?.actions[button.dataset.action]);
  });
  dialog.querySelector('.engine-issue-close').onclick=()=>dialog.close();
  dialog.addEventListener('close',render);
  $('engineIssueCheck').onclick=()=>requestCheck();
  $('engineIssueReturn').onclick=()=>{closeEditors();goTo('engine');dialog.close()};
  entry.onclick=showList;
  tracker.querySelector('button').onclick=showList;
  window.addEventListener('bz:schedule-config-saved',()=>requestCheck(120));
  window.addEventListener('bz:order-state-changed',()=>requestCheck(120));
  window.addEventListener('bz:page-shown',event=>{
    render();
    if(session && !opening && event.detail?.page==='engine')requestCheck();
  });
  window.addEventListener('bz:auth-expired',reset);
  window.addEventListener('bz:login-success',reset);
  $('bzAccountLogout')?.addEventListener('click',reset);
  window.BZEngineIssues={track,reset};
})();
