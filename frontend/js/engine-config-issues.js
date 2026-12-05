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
    <button type="button" class="outline" id="engineIssueResumeDraft" hidden>返回工艺草稿</button>
    <button type="button" class="outline" id="engineIssueCheck">重新校验</button>
    <button type="button" class="primary" id="engineIssueRunReady" hidden>仅排通过校验的订单</button>
    <button type="button" class="primary" id="engineIssueReturn">返回排产引擎</button></footer>`;
  const tracker=document.createElement('aside');
  tracker.id='engineIssueTracker';
  tracker.hidden=true;
  tracker.innerHTML='<div role="status"><b></b><small></small></div><button type="button" class="outline">查看清单</button>';
  document.body.append(dialog,tracker);
  const entry=$('engineIssueEntry');
  let session=null,groups=[],pendingCheck,revision=0,opening=false;

  const storageKey='bz.schedule.repair';
  const owner=()=>window.BZCurrentUser?.id;
  const page=()=>document.querySelector('.page.show')?.id;
  function persist(){
    if(session&&owner())sessionStorage.setItem(storageKey,JSON.stringify({...session,owner:owner(),checking:false}));
  }
  function targetLabel(target){
    if(target.tab==='association')return '关联工艺路线 · '+target.productId;
    if(target.kind==='device'&&target.tab==='takt')return '填写 '+(target.code||target.id)+' 节拍';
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
        productId:context.productId,orderNo:context.orderNo,processId:context.processId,processCode:context.processCode,processName:context.processName,
        routeId:context.routeId||context.effectiveRouteId||context.routeCode,variantCode:context.routeVariant,
        orderId,...target
      }));
      const machine=actions.find(target=>target.kind==='device' && (target.id||target.code));
      const key=JSON.stringify(machine && issue.code==='ROUTE_DURATION_MISSING'
        ? [issue.code,machine.id||machine.code,machine.bindingProcessCode||machine.processCode]
        : [issue.code,issue.message,context.processCode,actions.map(t=>[t.kind,t.id||t.code,t.routeId,t.variantCode,t.tab,t.instanceCode])]);
      let group=collected.get(key);
      if(!group){
        group={key,code:issue.code,periods:issue.occupiedPeriods||[],orderIds:new Set(),message:issue.message||issue.reason||'排产条件未满足',contexts:new Set(),actions:[],required:false,runtime:false};
        collected.set(key,group);
      }
      if(orderId)group.orderIds.add(orderId);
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
    const required=groups.filter(g=>g.required);
    const affected=new Set(required.flatMap(g=>[...g.orderIds]));
    if(required.some(group=>group.code==='SOLVER_TIMEOUT'))return `本批 ${session.orders.length} 张订单未生成排程方案`;
    if(session.allowReadySubset){
      const ready=session.items.filter(item=>item.ready).length;
      return `${session.orders.length} 条订单明细 · ${ready} 条通过校验${affected.size?` · ${affected.size} 条待处理`:''}`;
    }
    return required.length?session.orders.length+' 张已选，'+required.length+' 项待处理，影响 '+affected.size+' 张订单':
      session.orders.length+' 张已选，排产条件已满足';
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
    tracker.querySelector('small').textContent=session.target?'正在处理 '+(session.target.orderNo||session.target.orderId||'')+' · '+targetLabel(session.target):groups.slice(0,2).map(group=>group.message).join('；')||'返回引擎可再次执行排产';
    $('engineIssueSummary').textContent=caption;
    $('engineIssueStatus').textContent=status;
    $('engineIssueCheck').disabled=session.checking||opening;
    $('engineIssueResumeDraft').hidden=!session.processDraftBlocked;
    const readyCount=session.items.filter(item=>item.ready).length;
    $('engineIssueRunReady').hidden=page!=='engine'||!(session.retryAll?session.orders.length:session.allowReadySubset&&readyCount);
    $('engineIssueRunReady').disabled=session.checking||opening;
    $('engineIssueRunReady').textContent=session.retryAll?'重新生成候选':
      readyCount===session.orders.length?'排程本批订单':`仅排通过校验的订单（${readyCount}）`;
    const mayEdit=window.BZAccess?.state.ready && window.BZAccess.can('MASTER_DATA_WRITE','write');
    $('engineIssueList').innerHTML=groups.map((group,index)=>{
      const contexts=[...group.contexts].filter(Boolean).map(esc);
      const context=contexts.length>1?`<details><summary>${contexts.length} 条关联订单或工序</summary>${contexts.join('<br>')}</details>`:contexts[0]||'';
      const routes=group.actions.filter(a=>a.kind==='process');
      const buttonLabel=action=>targetLabel(action)+(action.kind==='process' && routes.length>1?' · '+(action.variantCode||action.routeId||action.orderId):'');
      const canOpen=action=>action.kind==='pool'?(!window.BZAccess?.state.ready || window.BZAccess.can('ORDER_POOL_VIEW')):mayEdit;
      const buttons=group.actions.map((action,i)=>{
        if(!canOpen(action))return '<button type="button" class="outline" data-read="'+index+'">查看'+esc(labels[action.kind])+'</button>';
        return '<button type="button" class="outline" data-group="'+index+'" data-action="'+i+'" '+(opening?'disabled':'')+'>'+esc(buttonLabel(action))+' ↗</button>'
      }).join('')+(!mayEdit?'<button class="outline" data-copy="'+index+'">复制问题说明</button>':'');
      const capacity=['HARD_CONSTRAINT_INFEASIBLE','OUTSOURCE_PLAN_INFEASIBLE'].includes(group.code)
        ? (group.periods.length?'<details><summary>查看已占用时段</summary>'+group.periods.map((p,i)=>
          '<p>'+esc(p.workshop)+' · '+esc(p.device)+' · '+esc(p.start)+' — '+esc(p.end)+
          ' <button class="outline" data-capacity="'+i+'" data-period-group="'+index+'">查看设备时段</button></p>').join('')+'</details>':
          '<button class="outline" data-capacity>查看设备时段</button>')+' <button class="outline" data-selection>调整本次选单</button>':'';
      const note=group.runtime?'需重新执行排产确认':group.required?'':'备选配置，可继续排产';
      return `<article><h3>${esc(group.message)}</h3><div class="engine-issue-context">${context}</div>
        ${note?`<small>${note}</small>`:''}${buttons?`<div class="engine-issue-actions">${buttons}</div>`:''}${capacity}</article>`;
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
    sessionStorage.removeItem(storageKey);
    session=null;groups=[];opening=false;
    if(dialog.open)dialog.close();
    render();
  }
  function track(orders,items,conflicts=[],{allowReadySubset=false,sourceVersionId=null,retryAll=false}={}){
    reset();
    const formalTaskIds=[...new Set(conflicts.flatMap(c=>[c.formalToolingTaskId,...(c.configIssues||[]).map(i=>i.formalToolingTaskId)]).filter(Boolean))];
    session={orders:orders.map(r=>({c_order_id:r.c_order_id,c_order_no:r.c_order_no,c_product_id:r.c_product_id})),
      conflicts,items,formalTaskIds,allowReadySubset,sourceVersionId,retryAll,source:page()||'engine',scroll:window.scrollY,sourceControl:document.activeElement?.id,checking:false,error:'',id:operationId()};
    persist();
    groups=normalize(items,conflicts);
    if(!groups.length){reset();return false}
    showList();
    return true;
  }
  async function check(seq){
    if(!session || seq!==revision)return;
    try{
      if(session.outsourceDraft){
        const draft=session.outsourceDraft, target=session.target;
        await window.BZApi.request('/aps/outsource-tasks/available?'+new URLSearchParams({order_id:draft.orderId,process:draft.process}));
        if(seq!==revision)return;
        if(session.restoring&&!session.saved&&target&&window.BZAccess.can('MASTER_DATA_WRITE','write')){
          session.restoring=false;await openTarget(target)
        }else returnToSource();
        return
      }
      const result=await window.BZApi.scheduleReadiness(session.orders.map(row=>row.c_order_id),session.formalTaskIds);
      if(seq!==revision)return;
      if(!Array.isArray(result.items)||(!result.selectionChanged&&result.items.length!==session.orders.length))throw new Error('复查结果不完整');
      const visible=new Set(result.items.filter(r=>r.reasonCode!=='ORDER_NOT_FOUND').map(r=>r.orderId));
      const removed=new Set(session.orders.map(r=>r.c_order_id).filter(id=>!visible.has(id)));
      session.orders=session.orders.filter(r=>visible.has(r.c_order_id));
      if(removed.size&&session.source==='engine'){
        const selection=JSON.parse(sessionStorage.getItem('bz.engine.selection')||'null');
        if(selection?.owner===owner())sessionStorage.setItem('bz.engine.selection',JSON.stringify({...selection,ids:selection.ids.filter(id=>!removed.has(id))}))
      }
      session.items=result.items.filter(r=>visible.has(r.orderId));
      if(session.allowReadySubset)window.dispatchEvent(new CustomEvent('bz:engine-readiness-checked',{detail:{items:session.items}}));
      const retained=session.conflicts.filter(c=>!removed.has(c.orderId)&&c.rerunRequired!==false);
      groups=normalize(session.items,retained);
      const target=session.target;
      if(session.restoring){
        session.restoring=false;
        const group=target&&groups.find(g=>g.key===target.groupKey);
        const next=group?.actions.find(a=>a.kind===target.kind&&a.code===target.code&&a.tab===target.tab&&a.id===target.id);
        if(next&&window.BZAccess.can('MASTER_DATA_WRITE','write'))await openTarget({...next,groupKey:group.key,orderIds:[...group.orderIds]});
        else returnToSource();
      }else if(session.saved&&target&&page()===target.kind){
        session.saved=false;
        if(groups.some(g=>g.key===target.groupKey&&g.required&&!g.runtime)){
          session.error='已保存，此配置仍有缺项。请核对 '+targetLabel(target);
          await openTarget(target);
        }else returnToSource();
      }
      persist();
    }catch(error){
      if(seq===revision){session.error=(session.saved?'配置已保存，复查暂时失败。':'复查失败。')+(error.message||'');if(page()===session.source||page()===session.target?.kind)showList()}
    }finally{
      if(seq===revision&&session){session.checking=false;render()}
    }
  }
  function requestCheck(delay=0){
    if(!session||!session.orders.length)return;
    const seq=++revision;
    clearTimeout(pendingCheck);
    session.checking=true;session.error='';session.processDraftBlocked=false;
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
  function operationId(){return Array.from(crypto.getRandomValues(new Uint32Array(3))).join('-')}
  function returnToSource(){
    if(!session)return;
    const source=session.source,scroll=session.scroll,draft=session.outsourceDraft;
    session.target=null;session.saved=false;
    closeEditors();goTo(source);window.scrollTo(0,scroll);
    if(draft){reset();window.BZOutsourceFlow.restoreDraft(draft);return}
    if(groups.some(g=>g.required)){showList();dialog.querySelector('[data-action]')?.focus();persist()}
    else{const message=summary();reset();window.promiseUI?.notify(message);
      const run=$('run');
      if(run?.disabled)window.addEventListener('bz:engine-selection-ready',()=>{
        if(page()===source&&document.activeElement===document.body)run.focus()
      },{once:true});else run?.focus()}
  }
  function capture(kind,id,process,variant,stepId){
    const target=session?.target;
    if(!target||page()!==kind||target.kind!==kind)return null;
    const processCodes=Array.isArray(process)?process:process?[process]:[];
    const bindingCode=target.bindingProcessCode||target.processCode;
    const genericDevice=kind==='device'&&!target.id&&!target.code;
    const matchesId=[target.id,target.code,target.routeId,target.productId].includes(id);
    if(genericDevice ? !processCodes.includes(bindingCode) : !matchesId)return null;
    if((variant&&target.variantCode&&target.variantCode!==variant)||
        (stepId&&target.processId&&target.processId!==stepId)||
        (!Array.isArray(process)&&process&&bindingCode&&process!==bindingCode))return null;
    return {sessionId:session.id,operationId:target.operationId};
  }
  async function associate(target){
    const response=await window.BZApi.request('/aps/routes');
    const routes=response.items.filter(r=>r.c_route_status==='active');
    const picker=document.createElement('dialog');
    picker.innerHTML='<h2>关联工艺路线</h2><p>产品 '+esc(target.productId)+'</p><label>工艺路线 <select>'+
      routes.map(r=>'<option value="'+esc(r.c_route_id)+'">'+esc(r.c_route_code)+' · '+esc(r.c_route_version)+'</option>').join('')+
      '</select></label><p role="status"></p><button class="primary">保存并返回</button> <button class="outline">取消并返回</button>';
    document.body.append(picker);picker.showModal();picker.onclose=()=>picker.remove();
    picker.querySelector('.outline').onclick=()=>{picker.close();returnToSource()};
    const button=picker.querySelector('.primary');
    if(!routes.length){
      button.textContent='维护路线工序';
      picker.querySelector('[role="status"]').textContent='暂无可选路线';
      button.onclick=()=>{picker.close();goTo('process');render()};return true
    }
    button.onclick=async()=>{
      const ticket=capture('process',target.productId);button.disabled=true;
      try{await window.BZApi.request('/aps/products/'+encodeURIComponent(target.productId)+'/schedule-route',{method:'PUT',
        body:JSON.stringify({routeId:picker.querySelector('select').value,orderIds:target.orderIds})});
        picker.close();saved(ticket);
      }catch(error){button.disabled=false;picker.querySelector('[role="status"]').textContent=error.message}
    };return true;
  }
  function saved(ticket){
    if(ticket)window.dispatchEvent(new CustomEvent('bz:schedule-config-saved',{detail:ticket}));
  }
  async function openTarget(target){
    if(opening || !target)return;
    opening=true;
    const active=session,previousTarget=session.target;
    session.error='';session.processDraftBlocked=false;
    render();
    try{
      closeEditors();
      session.target={...target,operationId:operationId()};persist();
      goTo(target.kind);
      let opened;
      if(target.kind==='device')opened=await window.BZDevicePage.openConfiguration(target);
      if(target.tab==='association')opened=await associate(target);
      else if(target.kind==='process')opened=await window.BZProcessModel.openRouteAtStep(target.routeId||target.routeCode,target.variantCode,target.processCode,target.processName,target.orderId,target.tab,target.processId);
      if(target.kind==='tooling')opened=await window.JGTooling.openConfiguration(target);
      if(target.kind==='pool')opened=await window.BZPrototypeState.openMaterialDetail(target.id,target.code);
      if(target.kind==='calendar')opened=await window.BZCalendarPage.openWorkshop(target.code,target.date||target.start);
      if(!opened)throw new Error('未定位到该记录，请重新检查');
      if(session===active){dialog.close();render()}

    }catch(error){
      if(session===active){
        goTo(session.source);
        session.processDraftBlocked=error.code==='PROCESS_DRAFT_OPEN';
        session.target=session.processDraftBlocked?previousTarget:null;
        session.error=error.message||'配置项打开失败，请重新校验';
        persist();
        showList();
      }
    }finally{
      opening=false;render();
    }
  }
  dialog.addEventListener('click',async event=>{
    if(event.target.closest('[data-capacity]')){
      if(!window.BZAccess?.can('SCHEDULE_VERSION_VIEW'))return;
      const control=event.target.closest('[data-capacity]');
      const period=groups[control.dataset.periodGroup]?.periods[control.dataset.capacity];
      dialog.close();goTo('result');
      if(period)window.BZResultData?.openCapacityPeriod(period);else window.BZResultData?.returnCurrentResult?.();
      const back=document.createElement('button');back.className='outline';back.textContent='返回排产待处理项';
      $('result').prepend(back);back.onclick=()=>{back.remove();if(session){goTo(session.source);showList()}};return
    }
    if(event.target.closest('[data-selection]')){
      dialog.close();goTo('engine');window.BZEngineSelectOrders(session.orders.map(r=>r.c_order_id));return
    }
    const control=event.target.closest('[data-read],[data-copy]');
    if(control){
      const group=groups[control.dataset.read??control.dataset.copy];
      const description=[group.message,...group.contexts,...group.actions.map(targetLabel)].join('、');
      if(control.hasAttribute('data-read'))$('engineIssueStatus').textContent=description+'。当前账号可查看，请联系资料维护人员。';
      else {try{await navigator.clipboard.writeText(description);$('engineIssueStatus').textContent='问题说明已复制'}catch{$('engineIssueStatus').textContent=description}}
      return;
    }
    const button=event.target.closest('[data-group]');
    if(button){
      const group=groups[button.dataset.group];
      openTarget({...group.actions[button.dataset.action],orderIds:[...group.orderIds],groupKey:group.key});
    }
  });
  dialog.querySelector('.engine-issue-close').onclick=()=>dialog.close();
  dialog.addEventListener('close',render);
  $('engineIssueResumeDraft').onclick=()=>{
    if(!session?.processDraftBlocked)return;
    goTo('process');
    session.processDraftBlocked=false;session.error='';
    dialog.close();
  };
  $('engineIssueCheck').onclick=()=>requestCheck();
  $('engineIssueRunReady').onclick=()=>{
    if(!session||(!session.retryAll&&!session.allowReadySubset)||session.checking||opening)return;
    const ids=session.retryAll?session.orders.map(row=>row.c_order_id):session.items.filter(item=>item.ready).map(item=>item.orderId);
    if(ids.length){dialog.close();window.BZEngineRunReadyOrders?.(ids,session.sourceVersionId)}
  };
  $('engineIssueReturn').onclick=()=>{closeEditors();goTo(session.source);dialog.close()};
  entry.onclick=showList;
  tracker.querySelector('button').onclick=showList;
  window.addEventListener('bz:schedule-config-saved',event=>{
    if(!session?.target||event.detail?.sessionId!==session.id||event.detail.operationId!==session.target.operationId)return;
    session.saved=true;persist();requestCheck();
  });
  window.addEventListener('bz:order-state-changed',()=>requestCheck(120));
  window.addEventListener('bz:page-shown',event=>{
    if(session?.target&&!opening&&!session.restoring&&event.detail?.page!==session.target.kind){
      ++revision;clearTimeout(pendingCheck);session.target=null;session.saved=false;session.checking=false;persist()
    }
    render();
    if(session && !opening && event.detail?.page==='engine')requestCheck();
  });
  window.addEventListener('bz:auth-expired',reset);
  window.addEventListener('bz:login-success',reset);
  $('bzAccountLogout')?.addEventListener('click',reset);
  window.addEventListener('bz:access-updated',()=>{
    if(session||!owner())return;
    const last=JSON.parse(sessionStorage.getItem(storageKey)||'null');
    if(!last)return;
    if(last.owner!==owner()){sessionStorage.removeItem(storageKey);return}
    session={...last,restoring:true};groups=[];requestCheck();
  });
  window.BZEngineIssues={async outsource(draft,target){
    reset();session={id:operationId(),source:'pool',scroll:window.scrollY,outsourceDraft:draft,
      orders:[{c_order_id:draft.orderId}],items:[],conflicts:[],formalTaskIds:[],checking:false};
    await openTarget(target)
  },track,reset,capture,saved,returnToSource,get target(){return session?.target}};

})();
