(()=>{
  const $=(s,r=document)=>r.querySelector(s), $$=(s,r=document)=>[...r.querySelectorAll(s)];
  const esc=v=>String(v??'').replace(/[&<>"']/g,m=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
  let toolResources=[];
  let routes=[];
  let orderMeta={};
  const deviceMap={};
  function capabilityDevices(step){
    const rows=Array.isArray(window.BZDeviceCapability)?window.BZDeviceCapability:[];
    const processRow=(currentRoute?.processes||[]).find(row=>String(row.processName||row.name||'')===String(step)||String(row.processCode||row.code||'')===String(step));
    const aliases=new Set([String(step),String(processRow?.processCode||'')].filter(Boolean));
    const matched=rows.filter(d=>String(d.process||'').split('/').map(x=>x.trim()).some(value=>aliases.has(value)));
    const values=matched.map(d=>`${d.code} ${d.name}`);
    return values;
  }
  function defaultDeviceRule(){return {mode:'不限设备',devices:[],preferred:''}}
  function defaultOutsourceRule(step){
    const configured={};
    return {mode:configured[step]?.mode||'自制',approvalRequired:true,note:'',...(configured[step]||{})};
  }
  function normalizeOutsourceRule(config,step){return {...defaultOutsourceRule(step),...(config?.outsourceRules?.[step]||{})}}
  function normalizeDeviceRule(config,step){return config?.deviceRules?.[step]||defaultDeviceRule()}
  function getOutsourceRule(step,variant=currentVariant){return normalizeOutsourceRule(variant?.config||variant||{},step)}
  function effectiveDevices(config,step){
    const all=capabilityDevices(step),rule=normalizeDeviceRule(config,step),picked=(rule.devices||[]).filter(x=>all.includes(x));
    if(rule.mode==='限定设备')return all.filter(x=>picked.includes(x));
    if(rule.mode==='排除设备')return all.filter(x=>!picked.includes(x));
    return all;
  }
  function qualityEnabled(){return !!document.querySelector('#qualityMakeupEnabled')?.checked}
  function defaultQualityThreshold(){const n=Number(document.querySelector('#qualityDefaultThreshold')?.value||5);return Number.isFinite(n)?n:5}
  function parseRateText(rate){const text=String(rate||'').trim();const m=text.match(/^([\d,.]+)\s*(.*)$/);return m?{value:m[1].replace(/,/g,''),unit:m[2]||'件/小时'}:{value:'',unit:text&&text!=='按设备能力'?text:'件/小时'}}
  function parseBatchText(batch){const text=String(batch??'').trim();const m=text.match(/^([\d,.]+)\s*(.*)$/);return m?{value:m[1].replace(/,/g,''),unit:'小时'}:{value:'0',unit:'小时'}}
  function formatNumberText(v){const n=Number(v);return Number.isFinite(n)?n.toLocaleString('zh-CN',{maximumFractionDigits:2}):String(v||'')}
  // APS stores the canonical operation duration as minutes per order unit.
  // The existing prototype input remains pieces/hour and is converted only
  // when the route is persisted.
  function rateToMinutes(rate){
    const info=parseRateText(rate), value=Number(info.value);
    if(!Number.isFinite(value)||value<=0)return null;
    const unit=String(info.unit||'件/小时').replace(/\s/g,'').toLowerCase();
    if(['分钟','分','minute','minutes','min','m'].includes(unit))return value;
    if(['小时','时','hour','hours','h'].includes(unit))return value*60;
    return 60/value;
  }

  const taktMap={};
  const routeTools={};
  // 同一路线的规格差异可通过人工变体覆盖指定工装，不由同步自动拆分。
  const orderToolOverrides={};
  const clone=value=>value==null?value:JSON.parse(JSON.stringify(value));
  const same=(a,b)=>JSON.stringify(a??null)===JSON.stringify(b??null);
  const toolByCode=code=>toolResources.find(t=>t.code===code);

  function baseConfigForRoute(route){
    const config={takt:{},devices:{},deviceRules:{},outsourceRules:{},quality:{},tools:{}};
    route.structure.forEach(step=>{
      const processRow=(route.processes||[]).find(row=>String(row.processName||row.name||'')===String(step)||String(row.processCode||row.code||'')===String(step));
      const minutes=Number(processRow?.standardDuration||processRow?.durationMinutes||0);
      const persistedRate=minutes>0?`${formatNumberText(60/minutes)} 件/小时`:'按设备能力';
      config.takt[step]=clone(taktMap[step]||{rate:persistedRate,prep:0,batch:'0 小时'});
      config.deviceRules[step]=defaultDeviceRule();
      config.outsourceRules[step]=defaultOutsourceRule(step);
      config.devices[step]=clone(capabilityDevices(step));
      config.quality[step]={thresholdSource:'继承系统默认',defectThreshold:defaultQualityThreshold()};
      config.tools[step]=clone(routeTools[route.code]?.[step]||[]);
    });
    return config;
  }
  function standardVariant(route,code,name='标准配置',orders=route.orders.slice(),products=route.products.slice(),spec=''){
    const firstOrder=orders[0]||route.orders[0];
    return {code,name,state:'已确认',orders:orders.slice(),products:products.slice(),spec:spec||orderMeta[firstOrder]?.spec||'—',note:'基准工艺配置',config:baseConfigForRoute(route),mergeReviewPending:false,version:'V1.0'};
  }

  const variants={};
  routes.forEach(route=>{
    const code=`VAR-${route.code.replace(/^RT-/,'')}-STD`;
    variants[route.code]=[standardVariant(route,code)];
  });
  function syncVariantCounts(){routes.forEach(r=>r.variantCount=Math.max(0,(variants[r.code]||[]).length-1))}
  syncVariantCounts();

  const routeForOrder=order=>routes.find(r=>r.code===orderMeta[order]?.route);
  const routeForProduct=product=>routes.find(r=>String(r.productId||'')===String(product||''))||routes.find(r=>r.products.some(p=>String(product||'').includes(p)||p.includes(String(product||''))))||routes.find(r=>r.structure.includes(String(product||'')));
  function variantForOrder(order,route){
    const list=variants[route?.code]||[];
    return list.find(v=>(v.orders||[]).includes(order))||list[0]||null;
  }
  function canonicalProcessName(value){const name=String(value||'');return name.includes('印刷')?'印刷':name}
  function taskTools(task){
    const meta=orderMeta[task?.order]; let route=meta?routes.find(r=>r.code===meta.route):null;
    if(!route){const p=String(task?.product||'');route=p.includes('笔记本')?routes.find(r=>r.code===(p.includes('活页')?'RT-NOTE-LOOSE':'RT-NOTE-LOCK')):p.includes('盒')?routes.find(r=>r.code==='RT-BOX-SURFACE'):routes.find(r=>r.code===(p.includes('烫金')?'RT-BAG-FOIL':'RT-BAG-STD'));}
    const variant=variantForOrder(task?.order,route),process=canonicalProcessName(task?.process);
    const codes=variant?.config?.tools?.[process]||routeTools[route?.code]?.[process]||[];
    return codes.map(toolByCode).filter(Boolean);
  }
  function getChangeover(prev,next,device){
    if(!prev||!next)return {minutes:0,reason:'',short:'',changes:[]};
    const prevTools=taskTools(prev),nextTools=taskTools(next),prevCodes=new Set(prevTools.map(t=>t.code));
    const changes=nextTools.filter(t=>t.changeover>0&&!prevCodes.has(t.code));
    if(!changes.length)return {minutes:0,reason:'前后任务所需计时工装一致，不重复计算换型时间',short:'同工装',changes:[]};
    const minutes=changes.reduce((s,t)=>s+Number(t.changeover||0),0);
    const short=changes.length===1?`换${changes[0].type}`:`换工装×${changes.length}`;
    const reason=changes.map(t=>`${t.type}「${t.name}」${t.changeover}分钟`).join('；');
    return {minutes,short,reason,changes,prevTools,nextTools,device};
  }

  window.BZProcessModel={toolResources,routes,orderMeta,variants,taskTools,getChangeover,getToolResource:toolByCode,routeForOrder,routeForProduct,variantForOrder,getOutsourceRule:(step,variant)=>getOutsourceRule(step,variant)};

  let currentRoute=routes[0]||null, currentVariant=currentRoute?(variants[currentRoute.code]||[])[0]||null:null, currentStep=currentRoute?.structure?.[0]||'', editSnapshot=null, draftConfig=null, currentReturnView='routes';
  function toast(msg){if(window.promiseUI?.notify)window.promiseUI.notify(msg);else{const t=$('#toast');if(t){t.textContent=msg;t.classList.add('show');setTimeout(()=>t.classList.remove('show'),2200)}}}
  function setProcessCrumb(text){const crumb=$('#crumb');if(crumb)crumb.textContent=text}
  function listForRoute(route){return variants[route.code]||[]}
  function baseVariant(route){return listForRoute(route)[0]||null}
  function artificialCount(route){return Math.max(0,listForRoute(route).length-1)}
  function variantConfigSummary(v){
    const route=routes.find(r=>listForRoute(r).includes(v));if(!route)return '—';
    const base=baseVariant(route);if(!base||base===v)return '基准变体';
    const labels=[];
    route.structure.forEach(step=>{
      const bt=base.config.takt[step],vt=v.config.takt[step];
      if(!same(bt,vt))labels.push(`节拍：${step}`);
      if(!same(base.config.devices[step],v.config.devices[step])||!same(base.config.deviceRules?.[step],v.config.deviceRules?.[step]))labels.push(`设备：${step}`);
      if(!same(normalizeOutsourceRule(base.config,step),normalizeOutsourceRule(v.config,step)))labels.push(`委外：${step}`);
      if(qualityEnabled()&&!same(base.config.quality?.[step],v.config.quality?.[step]))labels.push(`质量：${step}`);
      if(!same(base.config.tools[step],v.config.tools[step]))labels.push(`工装：${step}`);
    });
    return labels.length?labels.join('；'):'其他属性差异';
  }
  function configFingerprint(v){
    const clean={takt:{},devices:{},deviceRules:{},outsourceRules:{},quality:{},tools:{}};
    Object.keys(v.config.takt||{}).sort().forEach(k=>{const t=v.config.takt[k]||{};clean.takt[k]={rate:t.rate,prep:Number(t.prep||0),batch:t.batch}});
    Object.keys(v.config.devices||{}).sort().forEach(k=>clean.devices[k]=[...(v.config.devices[k]||[])].sort());
    Object.keys(v.config.deviceRules||{}).sort().forEach(k=>clean.deviceRules[k]=v.config.deviceRules[k]);
    Object.keys(v.config.takt||{}).sort().forEach(k=>clean.outsourceRules[k]=normalizeOutsourceRule(v.config,k));
    if(qualityEnabled())Object.keys(v.config.quality||{}).sort().forEach(k=>clean.quality[k]=v.config.quality[k]);
    Object.keys(v.config.tools||{}).sort().forEach(k=>clean.tools[k]=[...(v.config.tools[k]||[])].sort());
    return JSON.stringify(clean);
  }
  function findIdenticalVariant(route,source){return listForRoute(route).find(v=>v!==source&&configFingerprint(v)===configFingerprint(source))||null}
  function nextVariantCode(route){
    const used=new Set(listForRoute(route).map(v=>v.code));let n=1,code='';
    do{code=`VAR-${route.code.replace(/^RT-/,'')}-${String(n++).padStart(2,'0')}`}while(used.has(code));
    return code;
  }
  function routeOrdersForVariant(v){return v?.orders||[]}
  function routeProductsForVariant(v){return v?.products||[]}
  const technicalRouteCategories=new Set(['k3cloud','k3','erp','金蝶','金蝶erp']);
  function bomRouteDisplayName(route,fallback=''){
    const hasBomLabels=['bomUseCode','bomUseName','bomGroupName'].some(key=>Object.prototype.hasOwnProperty.call(route,key));
    if(!hasBomLabels)return route.name||fallback;
    const use=route.bomUseName||(route.bomUseCode?`用途${route.bomUseCode}`:'未维护用途');
    return `${use}＋${route.bomGroupName||'未维护分组'}`;
  }
  function routeCategoryLabel(route){
    const value=String(route?.category||'').trim();
    return technicalRouteCategories.has(value.toLowerCase())?'':value;
  }

  function syncRouteCategories(){
    const select=$('#processRouteCategory');
    if(!select)return;
    const selected=select.value||'';
    const categories=Array.from(new Set(routes.map(route=>routeCategoryLabel(route)).filter(Boolean))).sort((a,b)=>a.localeCompare(b,'zh-CN'));
    select.innerHTML='<option value="">全部品类</option>'+categories.map(category=>`<option value="${esc(category)}">${esc(category)}</option>`).join('');
    select.value=categories.includes(selected)?selected:'';
  }
  function routeStatus(route){
    const steps=Array.isArray(route?.structure)?route.structure:[];
    const processes=Array.isArray(route?.processes)?route.processes:[];
    if(!steps.length)return {label:'待补充工序',className:'warn'};
    const complete=steps.every(step=>{
      const row=processes.find(item=>String(item.processName||item.name||'')===String(step)||String(item.processCode||item.code||'')===String(step));
      return !!row&&Number(row.standardDuration||row.durationMinutes||0)>0;
    });
    return complete?{label:'工艺可用',className:'ok'}:{label:'待补齐工时',className:'warn'};
  }
  // 金蝶物料名称可以是英文型号；优先展示名称，再以编码兜底。
  function masterDisplayName(name,code){
    const text=String(name||'').trim();
    return text||String(code||'—');
  }
  function clearOrderMeta(){Object.keys(orderMeta).forEach(key=>delete orderMeta[key]);}
  function orderRouteKeys(order){
    return [order?.c_route_id,order?.c_route_code,order?.routeId,order?.routeCode].map(value=>String(value||'').trim()).filter(Boolean);
  }
  function hydrateRouteOrders(items){
    clearOrderMeta();
    const byRoute=new Map();
    (items||[]).forEach(order=>{
      const display=String(order.c_order_display_no||order.c_order_no||order.c_order_id||'').trim();
      if(!display)return;
      const meta={
        route:String(order.c_route_code||order.c_route_id||'').trim(),
        routeId:String(order.c_route_id||'').trim(),
        routeCode:String(order.c_route_code||'').trim(),
        product:masterDisplayName(order.c_product_display_name||order.c_product_name,order.c_product_id),
        productCode:String(order.c_product_id||'').trim(),
        spec:String(order.c_specification||'').trim()||'—',
        status:String(order.c_order_status||'').trim(),
        display
      };
      [display,order.c_order_id,order.c_order_no].filter(Boolean).forEach(key=>{orderMeta[String(key)]=meta});
      // 工艺配置需要能定位到计划池中的锁定订单；之前这里只收集
      // scheduled/dispatched/completed，导致待排产订单在路线页显示为
      // “当前无排产工单”，用户无法为这张订单找到对应的路线和工时。
      const routeKeys=order.c_route_id?[`id:${order.c_route_id}`]:orderRouteKeys(order).map(key=>`code:${key}`);
      routeKeys.forEach(key=>{
        if(!byRoute.has(key))byRoute.set(key,[]);
        const list=byRoute.get(key);
        if(!list.includes(display))list.push(display);
      });
    });
    routes.forEach(route=>{
      const keys=[route.id?`id:${route.id}`:'',route.code?`code:${route.code}`:''].filter(Boolean);
      const linkedOrders=[];
      keys.forEach(key=>(byRoute.get(key)||[]).forEach(order=>{if(!linkedOrders.includes(order))linkedOrders.push(order)}));
      route.linkedOrders=linkedOrders;
      // 保留旧字段供现有变体逻辑使用，但它现在代表该路线关联的
      // 全部生产订单（含未锁定、已锁定和已排产订单）。
      route.scheduledOrders=linkedOrders;
      // Display names are labels only. Keep productId separate for writes.
      route.products=[...new Set(linkedOrders.map(order=>orderMeta[order]?.product).filter(Boolean))];
      route.orders=linkedOrders.slice();
    });
  }
  function renderRouteStructure(route){
    const processes=(route.processes||[]).slice().sort((a,b)=>Number(a.sequenceNo||0)-Number(b.sequenceNo||0));
    const used=new Set();
    return (route.structure||[]).map((name,index)=>{
      const processIndex=processes.findIndex((row,i)=>!used.has(i)&&[row.processName,row.name,row.processCode,row.code].some(value=>String(value||'')===String(name)));
      if(processIndex>=0)used.add(processIndex);
      const process=processes[processIndex];
      const code=String(process?.processCode||process?.code||'').trim();
      return `${index?'<i class="process-flow-arrow"> → </i>':''}<span class="process-flow-step"><span class="process-flow-name">${esc(name)}</span><small class="process-flow-code">${esc(code||'未维护编号')}</small></span>`;
    }).join(' ')||'<span class="tag warn">待补充工序</span>';
  }
  function renderRoutes(){
    const body=$('#processRouteRows'); if(!body)return;
    syncRouteCategories();
    const q=($('#processRouteSearch')?.value||'').trim().toLowerCase(),cat=$('#processRouteCategory')?.value||'';
    const list=routes.filter(r=>(!cat||routeCategoryLabel(r)===cat)&&(!q||[r.code,r.name,r.productId,routeCategoryLabel(r),...r.products,...r.orders,...r.structure,...(r.processes||[]).map(p=>p.processCode)].join(' ').toLowerCase().includes(q)));
    body.innerHTML=list.map((r,index)=>{const state=routeStatus(r),category=routeCategoryLabel(r),products=(r.products||[]).length?(r.products||[]).map(p=>`<span class="process-source-chip">${esc(p)}</span>`).join(' '):'<span class="process-muted">暂无关联产品</span>',orders=(r.linkedOrders||r.scheduledOrders||[]),structure=renderRouteStructure(r),routeAction=r.structure.length?`<button class="op process-open-route" data-route="${esc(r.code)}">配置工序属性</button>`:'<span class="process-disabled-action">待补充工序</span>';return `<tr><td class="process-route-seq">${index+1}</td><td class="process-route-name"><b>${esc(r.name||r.code)}</b><small>${esc(r.code)}${category?` · ${esc(category)}`:''}</small></td><td class="process-route-products">${products}</td><td class="process-structure process-structure-main"><b>${structure}</b></td><td class="process-order-refs"><b>${orders.length} 单</b><small>${orders.length?esc(orders.join('、')):'当前无关联生产订单'}</small></td><td><button class="process-count process-view-variants" data-route="${esc(r.code)}" title="管理该路线的工艺变体">${artificialCount(r)} 个变体</button></td><td><span class="tag ${state.className}">${state.label}</span></td><td><div class="process-route-actions">${routeAction}<button class="op process-view-variants" data-route="${esc(r.code)}">变体管理</button></div></td></tr>`}).join('')||'<tr><td colspan="8" class="empty-row">暂无符合条件的工艺路线</td></tr>';
    $$('.process-open-route',body).forEach(b=>b.onclick=()=>openRoute(b.dataset.route));
    $$('.process-view-variants',body).forEach(b=>b.onclick=()=>openVariantList(b.dataset.route));
    const total=$('#processRouteCount'); if(total)total.textContent=`${list.length} 条路线`;
  }

  function closePtModal(){const mask=$('#ptModalMask'),modal=$('#ptModal');mask?.classList.remove('show');modal?.classList.remove('show')}
  function setModalFooter(buttons){
    const footer=$('#ptModal footer');if(!footer)return;
    footer.innerHTML=buttons.map((b,i)=>`<button class="${b.primary?'primary':'outline'}" id="ptAction${i}" type="button">${esc(b.text)}</button>`).join('');
    buttons.forEach((b,i)=>{const el=$(`#ptAction${i}`);if(el)el.onclick=b.onClick});
  }
  function showPtModal(title,sub,body,buttons){
    const mask=$('#ptModalMask'),modal=$('#ptModal');if(!mask||!modal)return;
    $('#ptModalTitle').textContent=title;$('#ptModalSub').textContent=sub||'';$('#ptModalBody').innerHTML=body;setModalFooter(buttons||[{text:'关闭',primary:true,onClick:closePtModal}]);
    mask.onclick=e=>{if(e.target===mask)closePtModal()};mask.classList.add('show');modal.classList.add('show');
  }

  function routeProcessRows(route=currentRoute){
    if(!route)return [];
    return (route.processes||route.structure||[]).map((item,index)=>{
      const row=typeof item==='string'?{processName:item}:item||{};
      const fallbackCode=`OP-${String(index+1).padStart(3,'0')}`;return {processId:row.processId||`${route.id||route.code}-${row.processCode||fallbackCode}`,processCode:row.processCode||fallbackCode,processName:row.processName||row.name||String(item||''),sequenceNo:Number(row.sequenceNo||index+1),required:row.required!==false,standardDuration:Number(row.standardDuration||row.durationMinutes||0),durationUnit:row.durationUnit||'minute',constraints:row.constraints||{}};
    });
  }

  function openProcessStructureEditor(){
    if(!currentRoute)return;
    if(editSnapshot){toast('请先保存或取消当前工艺配置');return}
    const rows=routeProcessRows(currentRoute);
    const rowHtml=(row,index)=>`<tr data-process-row><td><input class="route-process-seq" type="number" min="1" value="${index+1}"></td><td><input class="route-process-code" value="${esc(row.processCode||'')}" placeholder="例如 OP-001"></td><td><input class="route-process-name" value="${esc(row.processName||'')}" placeholder="例如 印刷"></td><td><input class="route-process-duration" type="number" min="0.01" step="0.01" value="${row.standardDuration||''}" placeholder="分钟/工单"></td><td><button type="button" class="route-process-delete">删除</button></td></tr>`;
    showPtModal('维护工序结构',`${currentRoute.code} · ${currentRoute.name}`,
      `<p class="process-edit-note">客户在实施阶段补录工序时，填写工序编码、名称和标准工时（分钟/工单）。标准工时会写入排程工序主数据，排程引擎按同一数据计算。</p><div class="variant-table-wrap"><table class="variant-table route-process-editor"><thead><tr><th>顺序</th><th>工序编码</th><th>工序名称</th><th>标准工时</th><th>操作</th></tr></thead><tbody id="routeProcessEditorBody">${rows.map(rowHtml).join('')}</tbody></table></div><button type="button" class="outline" id="routeProcessAdd">＋ 新增工序</button>`,[
        {text:'取消',onClick:closePtModal},
        {text:'保存工序结构',primary:true,onClick:async()=>{
          const body=$('#routeProcessEditorBody'),items=[...body.querySelectorAll('[data-process-row]')].map((row,index)=>({processCode:row.querySelector('.route-process-code')?.value.trim(),processName:row.querySelector('.route-process-name')?.value.trim(),sequenceNo:Number(row.querySelector('.route-process-seq')?.value||index+1),standardDuration:Number(row.querySelector('.route-process-duration')?.value||0),required:true,durationUnit:'minute',constraints:{durationSource:'APS_IMPLEMENTATION'}}));
          if(!items.length){toast('至少保留一道工序');return}
          if(items.some(item=>!item.processCode||!item.processName||!Number.isFinite(item.standardDuration)||item.standardDuration<=0)){toast('工序编码、名称和标准工时均必填，标准工时必须大于0');return}
          const codes=new Set(items.map(item=>item.processCode));if(codes.size!==items.length){toast('工序编码不能重复');return}
          items.sort((a,b)=>a.sequenceNo-b.sequenceNo||a.processCode.localeCompare(b.processCode));items.forEach((item,index)=>{item.sequenceNo=index+1;item.processId=`${currentRoute.id||currentRoute.code}-${item.processCode}`});
          const before=currentRoute.processes||[];currentRoute.processes=items;currentRoute.structure=items.map(item=>item.processName);
          variants[currentRoute.code]=[standardVariant(currentRoute,`VAR-${currentRoute.code.replace(/^RT-/,'')}-STD`)];currentVariant=variants[currentRoute.code][0];currentStep=currentRoute.structure[0];
          try{await persistRoute(currentRoute);closePtModal();renderRoutes();renderRouteWorkbench();toast(`已保存 ${items.length} 道工序，排程主数据已同步`)}catch(error){currentRoute.processes=before;currentRoute.structure=routeProcessRows({...currentRoute,processes:before}).map(item=>item.processName);toast(error.message||'工序结构保存失败')}
        }}
      ]);
    const editorBody=$('#routeProcessEditorBody');if(editorBody)editorBody.onclick=event=>{const button=event.target.closest('.route-process-delete');if(!button)return;if(editorBody.children.length<=1){toast('至少保留一道工序');return}button.closest('tr')?.remove()};
    const add=$('#routeProcessAdd');if(add)add.onclick=()=>{$('#routeProcessEditorBody')?.insertAdjacentHTML('beforeend',rowHtml({processCode:'',processName:'',standardDuration:0},$('#routeProcessEditorBody').children.length));};
  }

  function variantAttributeSummary(v,route){
    const firstStep=route.structure.find(step=>v.config?.takt?.[step]);
    const takt=firstStep?v.config.takt[firstStep]:null;
    const device=route.structure.flatMap(step=>v.config?.devices?.[step]||[])[0]||'';
    const toolCode=route.structure.flatMap(step=>v.config?.tools?.[step]||[])[0]||'';
    const tool=toolCode?toolByCode(toolCode):null;
    return [takt?.batch,takt?.rate,device,tool?.name].filter(Boolean).join(' · ')||'待维护';
  }
  function variantCompleteness(v,route){
    const done=route.structure.filter(step=>v.config?.takt?.[step]?.rate&&(v.config?.devices?.[step]||[]).length).length;
    return `${done}/${route.structure.length}`;
  }
  function showVariantProducts(routeCode,variantCode){
    const route=routes.find(r=>r.code===routeCode),v=route&&listForRoute(route).find(x=>x.code===variantCode);if(!route||!v)return;
    const rows=(v.products||[]).map((product,i)=>{const refs=(v.orders||[]).filter(o=>orderMeta[o]?.product===product);return `<tr><td>${i+1}</td><td><b>${esc(product)}</b><small>${esc(v.spec||'—')}</small></td><td>${refs.length?refs.map(o=>`<span class="process-order-chip">${esc(o)}</span>`).join(''):'<span class="variant-empty">当前无工单引用</span>'}</td></tr>`}).join('')||'<tr><td colspan="3">暂无关联产品</td></tr>';
    showPtModal('关联产品',`${v.code} · ${v.name}`,`<div class="variant-table-wrap"><table class="variant-table"><thead><tr><th>序号</th><th>产品 / 规格</th><th>当前排产工单</th></tr></thead><tbody>${rows}</tbody></table></div><div class="variant-rule-note"><b>关联口径：</b>产品引用完整的标准/变体工艺配置；博众APS仅将设备、节拍、工装和换型时间用于设备级排程，不安排人员。</div>`,[{text:'关闭',primary:true,onClick:closePtModal}]);
  }
  function renderVariantPage(route=currentRoute){
    const host=$('#processVariantWorkbench');if(!host||!route)return;
    const rows=listForRoute(route),base=baseVariant(route);
    $('#processVariantPath').textContent=`${route.code} ${route.name}`;
    $('#processVariantStrip').innerHTML=`<div><span>路线结构</span><b title="${esc(route.structure.join(' → '))}">${esc(route.structure.join(' → '))}</b></div><div><span>完整变体</span><b>${rows.length} 个</b></div><div><span>关联产品</span><b>${new Set(rows.flatMap(v=>v.products||[])).size} 个</b></div><div><span>识别规则</span><b>物料/产品＋工序＋顺序</b></div>`;
    $('#processVariantTotal').textContent=`${rows.length} 条`;
    $('#processVariantRows').innerHTML=rows.map(v=>`<tr><td class="process-variant-main"><b>${esc(v.code)}</b><small>${esc(v.name)} · ${esc(v.version||'V1.0')}</small>${v===base?'<span class="process-variant-base">标准配置</span>':''}${v.mergeReviewPending?'<span class="process-variant-review">待合并复核</span>':''}</td><td class="process-variant-config"><b>${esc(variantAttributeSummary(v,route))}</b><small>${esc(v.note||variantConfigSummary(v))}</small></td><td class="process-variant-products"><button type="button" data-products-route="${esc(route.code)}" data-products-variant="${esc(v.code)}">${(v.products||[]).length} 个产品</button><small>${esc(v.spec||'—')}</small></td><td class="process-variant-orders">${(v.orders||[]).length?(v.orders||[]).map(o=>`<span class="process-order-chip">${esc(o)}</span>`).join(''):'<span class="process-variant-empty">当前无引用</span>'}</td><td><b>${variantCompleteness(v,route)}</b></td><td><span class="tag ok">${esc(v.state||'已确认')}</span></td><td><div class="process-variant-actions"><button class="op variant-open-config" data-route="${esc(route.code)}" data-variant="${esc(v.code)}" type="button">查看配置</button><button class="op secondary variant-products" data-route="${esc(route.code)}" data-variant="${esc(v.code)}" type="button">关联产品</button>${v.mergeReviewPending?`<button class="op variant-review-merge" data-route="${esc(route.code)}" data-variant="${esc(v.code)}" type="button">处理合并</button>`:''}</div></td></tr>`).join('');
    $$('.variant-open-config',host).forEach(btn=>btn.onclick=()=>openRoute(btn.dataset.route,btn.dataset.variant,'variants'));
    $$('.variant-products',host).forEach(btn=>btn.onclick=()=>showVariantProducts(btn.dataset.route,btn.dataset.variant));
    $$('[data-products-route]',host).forEach(btn=>btn.onclick=()=>showVariantProducts(btn.dataset.productsRoute,btn.dataset.productsVariant));
    $$('.variant-review-merge',host).forEach(btn=>btn.onclick=()=>{const r=routes.find(x=>x.code===btn.dataset.route),v=r&&listForRoute(r).find(x=>x.code===btn.dataset.variant),dup=v&&findIdenticalVariant(r,v);if(dup)promptIdenticalMerge(r,v,dup);else toast('当前已不存在完全相同的变体')});
  }
  function openVariantList(code){
    const route=routes.find(r=>r.code===code);if(!route)return;
    if(editSnapshot){toast('请先保存或取消当前工艺配置');return}
    currentRoute=route;currentVariant=baseVariant(route);currentStep=route.structure[0];currentReturnView='variants';
    $('#processRoutePanel')?.classList.add('hide');$('#processModelWorkbench')?.classList.remove('show');$('#processVariantWorkbench')?.classList.add('show');
    setProcessCrumb(`基础数据 / 产品排产工艺 / ${route.name}`);renderVariantPage(route);setTimeout(()=>$('#processVariantWorkbench')?.scrollIntoView({block:'start',behavior:'smooth'}),0);
  }

  function openRoute(code,variantCode,fromView='routes'){
    currentRoute=routes.find(r=>r.code===code)||routes[0];
    currentVariant=listForRoute(currentRoute).find(v=>v.code===variantCode)||baseVariant(currentRoute);
    currentStep=currentRoute.structure[0];editSnapshot=null;draftConfig=null;currentReturnView=fromView;
    $('#processRoutePanel')?.classList.add('hide');$('#processVariantWorkbench')?.classList.remove('show');$('#processModelWorkbench')?.classList.add('show');
    const back=$('#processBackBtn');if(back)back.textContent=fromView==='variants'?'‹ 返回变体列表':'‹ 返回路线列表';
    setProcessCrumb(`基础数据 / 产品排产工艺 / ${currentRoute.name} / ${currentVariant.name}`);renderRouteWorkbench();setEdit(false);setTimeout(()=>$('#processModelWorkbench')?.scrollIntoView({block:'start',behavior:'smooth'}),0);
  }
  function renderRouteWorkbench(){
    const title=$('#processRouteTitle'),sub=$('#processRouteSub');if(title)title.textContent=currentRoute.name;if(sub)sub.textContent=`${currentRoute.code} · 当前配置：${currentVariant.name}（${currentVariant.code}） · 变体由人工确认`;
    const flow=$('#processRouteFlow');if(flow)flow.innerHTML=renderRouteStructure(currentRoute);
    const synced=null;
    const steps=$('#processStepList');if(steps)steps.innerHTML=currentRoute.structure.map((x,i)=>{const complete=(currentVariant.config.devices[x]||[]).length>0;return `<button class="process-step-btn ${x===currentStep?'on':''}" data-step="${esc(x)}"><i>${String(i+1).padStart(2,'0')}</i><b>${esc(x)}</b><em class="${complete?'':'warn'}">${complete?'已建模':'待补充'}</em></button>`}).join('');
    $$('.process-step-btn',steps).forEach(b=>b.onclick=()=>{if(editSnapshot){toast('请先保存或取消当前工艺配置');return}currentStep=b.dataset.step;renderRouteWorkbench()});
    renderStep();
  }

  function stepTools(config=currentVariant.config){return (config.tools[currentStep]||[]).map(toolByCode).filter(Boolean)}
  function deviceSelectHtml(id,options,value,placeholder){return `<select id="${id}"><option value="">${esc(placeholder||'无需选择')}</option>${options.map(d=>`<option value="${esc(d)}" ${d===value?'selected':''}>${esc(d)}</option>`).join('')}</select>`}
  function editDeviceHtml(){
    const all=capabilityDevices(currentStep),rule=normalizeDeviceRule(currentVariant.config,currentStep),ruleDevices=(rule.devices||[]).filter(x=>all.includes(x));
    if(!all.length)return '<div class="process-change-rule">“设备与能力”尚未绑定该工序的可选设备。</div>';
    return `<div class="process-device-rule-card"><div class="process-device-rule-title"><span class="process-device-badge">设备</span><b>设备使用规则</b></div><div class="device-source-tip"><span>设备管理适配</span><b>${esc(all.join('、')||'未配置')}</b></div><label><span>使用范围</span><select id="editDeviceRuleMode"><option ${rule.mode==='不限设备'?'selected':''}>不限设备</option><option ${rule.mode==='限定设备'?'selected':''}>限定设备</option><option ${rule.mode==='排除设备'?'selected':''}>排除设备</option></select></label><label><span>例外设备1</span>${deviceSelectHtml('editRuleDevice1',all,ruleDevices[0]||'','无需选择')}</label><label><span>例外设备2</span>${deviceSelectHtml('editRuleDevice2',all,ruleDevices[1]||'','无需选择')}</label><label><span>首选设备</span>${deviceSelectHtml('editPreferredDevice',all,rule.preferred||'','无首选')}</label><label><span>规则说明</span><input id="editDeviceRuleNote" value="${esc(rule.note||'')}" placeholder="没有可不填"></label><div class="process-device-rule-tip">默认使用“设备与能力”中与本工序适配的全部设备；这里只维护限定、排除或首选例外。</div></div>`;
  }
  function outsourceRuleSummary(rule){
    const mode=rule?.mode||'自制';
    if(mode==='自制')return '仅使用自有设备；不调用委外能力';
    const cap=Number(rule.capacityPerDay||0).toLocaleString('zh-CN');
    const qty=Number(rule.maxQty||0).toLocaleString('zh-CN');
    return `${mode} · 提前期 ${rule.leadTimeDays||0} 天 · ${cap} 件/日 · 单次上限 ${qty} 件`;
  }
  function outsourceViewHtml(rule){
    const mode=rule.mode||'自制',tone=mode==='必须委外'?'danger':mode==='可委外'?'warn':'ok';
    return `<div class="outsource-rule-card readonly ${tone}"><div class="outsource-rule-banner"><span class="outsource-rule-badge">加工</span><small>${mode==='自制'?'当前工序只使用自有设备':mode==='必须委外'?'当前工序不占用自有设备，须匹配外部加工能力':'自有能力不足或受限时可切换外部加工'}</small></div><div class="outsource-rule-grid"><div><small>加工方式</small><b>${esc(mode)}</b></div><div><small>委外提前期</small><b>${Number(rule.leadTimeDays||0)} 天</b></div><div><small>可承接能力</small><b>${Number(rule.capacityPerDay||0).toLocaleString('zh-CN')} 件/日</b></div><div><small>单次委外上限</small><b>${Number(rule.maxQty||0).toLocaleString('zh-CN')} 件</b></div></div><div class="outsource-rule-detail"><p><span>备注</span><b>${esc(rule.note||'—')}</b></p><p><span>授权确认</span><b>${rule.approvalRequired===false?'无需授权':'需授权确认'}</b></p></div></div>`;
  }
  function editOutsourceHtml(rule){
    const mode=rule.mode||'自制';
    return `<div class="outsource-rule-editor"><div class="outsource-rule-callout"><b>排产使用边界</b><span>加工类型只作为已维护能力的候选路径；系统不会自动确认外协，必须经过授权确认后才能释放对应自有设备负荷。</span></div><div class="outsource-rule-form"><label><span>加工方式</span><select id="editOutsourceMode"><option ${mode==='自制'?'selected':''}>自制</option><option ${mode==='可委外'?'selected':''}>可委外</option><option ${mode==='必须委外'?'selected':''}>必须委外</option></select></label><label><span>委外提前期</span><div class="process-input-unit"><input id="editOutsourceLeadTime" type="number" min="0" step="0.5" value="${esc(rule.leadTimeDays||0)}"><span>天</span></div></label><label><span>可承接能力</span><div class="process-input-unit"><input id="editOutsourceCapacity" type="number" min="0" step="1" value="${esc(rule.capacityPerDay||0)}"><span>件/日</span></div></label><label><span>单次委外上限</span><div class="process-input-unit"><input id="editOutsourceMaxQty" type="number" min="0" step="1" value="${esc(rule.maxQty||0)}"><span>件</span></div></label><label class="full"><span>备注</span><textarea id="editOutsourceNote" placeholder="填写加工类型适用场景、交接要求或例外条件">${esc(rule.note||'')}</textarea></label><label class="outsource-approval full"><input id="editOutsourceApproval" type="checkbox" checked disabled><span>采用委外前必须由授权用户确认，并保留委外能力、数量和交期依据</span></label></div></div>`;
  }
  function bindOutsourceRuleEditor(){
    const mode=$('#editOutsourceMode'),external=['#editOutsourceLeadTime','#editOutsourceCapacity','#editOutsourceMaxQty'].map(s=>$(s)).filter(Boolean);
    if(!mode)return;
    const sync=()=>{const own=mode.value==='自制';external.forEach(el=>{el.disabled=own;el.classList.toggle('outsource-disabled',own)});};
    mode.onchange=sync;sync();
  }
  function bindDeviceRuleEditor(){
    const mode=$('#editDeviceRuleMode'),d1=$('#editRuleDevice1'),d2=$('#editRuleDevice2'),preferred=$('#editPreferredDevice');if(!mode||!d1||!d2||!preferred)return;
    const sync=()=>{const unlimited=mode.value==='不限设备';d1.disabled=unlimited;d2.disabled=unlimited;if(unlimited){d1.value='';d2.value=''}const excluded=new Set(mode.value==='排除设备'?[d1.value,d2.value].filter(Boolean):[]);[...preferred.options].forEach(o=>o.disabled=excluded.has(o.value));if(excluded.has(preferred.value))preferred.value=''};mode.onchange=sync;d1.onchange=sync;d2.onchange=sync;sync();
  }
  function toolRequirementRowsHtml(codes){
    const rows=(codes||[]).map((code,i)=>{const t=toolByCode(code)||{};return `<tr data-tool-req-row="${i}"><td>${esc(t.type||'通用工装')}</td><td><select class="process-tool-mode"><option selected>指定工装</option><option>工装资源组</option></select></td><td><select class="process-tool-resource"><option value="">请选择</option>${toolResources.filter(x=>x.process===currentStep||x.processCode===currentStep).map(x=>`<option value="${esc(x.code)}" ${x.code===code?'selected':''}>${esc(x.code)} · ${esc(x.name)}</option>`).join('')}</select></td><td><input class="process-tool-qty" type="number" min="1" value="1"></td><td><select class="process-tool-stage"><option>整个工序</option><option>首件准备</option><option>换型时</option></select></td><td><select class="process-tool-required"><option>必须</option><option>可选</option></select></td><td><button class="tool-row-delete" type="button">删除</button></td></tr>`}).join('');
    return rows||`<tr class="process-tool-empty-row"><td colspan="7">当前工序未配置工装资源，可点击“添加工装要求”。</td></tr>`;
  }
  function bindToolRequirementEditor(){
    document.querySelectorAll('.tool-row-delete').forEach(b=>b.onclick=()=>{b.closest('tr')?.remove();if(!document.querySelector('.process-tool-resource'))document.querySelector('#processToolRequirementBody')?.insertAdjacentHTML('beforeend','<tr class="process-tool-empty-row"><td colspan="7">当前工序未配置工装资源，可点击“添加工装要求”。</td></tr>')});
    const add=document.querySelector('#processAddToolRequirement');if(add)add.onclick=()=>{document.querySelector('.process-tool-empty-row')?.remove();const body=document.querySelector('#processToolRequirementBody'),all=toolResources.filter(x=>x.process===currentStep||x.processCode===currentStep);body?.insertAdjacentHTML('beforeend',`<tr><td>${esc(all[0]?.type||'通用工装')}</td><td><select class="process-tool-mode"><option selected>指定工装</option><option>工装资源组</option></select></td><td><select class="process-tool-resource"><option value="">请选择</option>${all.map(x=>`<option value="${esc(x.code)}">${esc(x.code)} · ${esc(x.name)}</option>`).join('')}</select></td><td><input class="process-tool-qty" type="number" min="1" value="1"></td><td><select class="process-tool-stage"><option>整个工序</option><option>首件准备</option><option>换型时</option></select></td><td><select class="process-tool-required"><option>必须</option><option>可选</option></select></td><td><button class="tool-row-delete" type="button">删除</button></td></tr>`);bindToolRequirementEditor()};
  }
  function editToolHtml(){
    const codes=currentVariant.config.tools[currentStep]||[];
    return `<div class="tooling-card-title"><div><b>工装资源需求清单</b><small>多行需求默认同时满足（AND）；工装资源组内任一可用资源可满足该行（OR）</small></div><button class="small-btn primary" id="processAddToolRequirement" type="button">＋ 添加工装要求</button></div><div class="tool-requirement-table-wrap"><table class="tool-requirement-table"><thead><tr><th>工装类型</th><th>资源选择方式</th><th>指定资源/资源组</th><th>数量</th><th>使用阶段</th><th>是否必须</th><th>操作</th></tr></thead><tbody id="processToolRequirementBody">${toolRequirementRowsHtml(codes)}</tbody></table></div><div class="process-edit-note">换型时长不在此重复录入，统一从“工装资源”主档带出。</div>`;
  }
  function renderStep(){
    const takt=currentVariant.config.takt[currentStep]||{rate:'按设备能力',prep:0,batch:'0 小时'},rule=normalizeDeviceRule(currentVariant.config,currentStep),outsourceRule=normalizeOutsourceRule(currentVariant.config,currentStep),devs=effectiveDevices(currentVariant.config,currentStep),tools=stepTools(),rate=parseRateText(takt.rate),batch=parseBatchText(takt.batch),editing=!!editSnapshot;
    currentVariant.config.devices[currentStep]=devs.slice();currentVariant.config.outsourceRules=currentVariant.config.outsourceRules||{};currentVariant.config.outsourceRules[currentStep]=outsourceRule;
    $('#processStepTitle').textContent=currentStep;$('#processStepState').textContent=devs.length?'配置完整':'待补充';$('#processStepState').className=`tag ${devs.length?'ok':'warn'}`;
    if(editing){
      $('#processTaktMetrics').innerHTML=`<label class="process-takt-config-field"><span>标准节拍</span><input id="editTaktValue" type="number" min="0" step="0.01" value="${esc(rate.value)}" placeholder="请输入数值"><i>${esc(rate.unit)}</i></label><label class="process-takt-config-field"><span>工序准备时间</span><input id="editPrepTime" type="number" min="0" value="${Number(takt.prep||0)}"><i>分钟</i></label><label class="process-takt-config-field"><span>批量节拍</span><input id="editBatchValue" type="number" min="0" step="0.1" value="${esc(batch.value||0)}"><i>小时</i></label>`;
    }else{
      $('#processTaktMetrics').innerHTML=`<div class="process-takt-focus-item"><span>标准节拍</span><b>${esc(takt.rate)}</b></div><div class="process-takt-focus-item"><span>工序准备时间</span><b>${Number(takt.prep||0)} 分钟</b></div><div class="process-takt-focus-item"><span>批量节拍</span><b>${esc(takt.batch||'0 小时')}</b></div>`;
    }
    $('#processDeviceList').innerHTML=editing?editDeviceHtml():(capabilityDevices(currentStep).length?`<div class="process-device-rule-card readonly"><div class="process-device-rule-title"><span class="process-device-badge">设备</span><b>设备使用规则</b></div><div class="device-source-tip"><span>设备管理适配</span><b>${esc(capabilityDevices(currentStep).join('、'))}</b></div><div class="process-device-read-row"><span>使用范围</span><b>${esc(rule.mode)}</b></div><div class="process-device-read-row"><span>例外设备</span><b>${esc(rule.devices?.join('、')||'—')}</b></div><div class="process-device-read-row"><span>首选设备</span><b>${esc(rule.preferred||'—')}</b></div><div class="process-device-read-row"><span>当前有效设备</span><b>${esc(devs.join('、')||'无')}</b></div><div class="process-device-rule-tip">默认使用“设备与能力”中与本工序适配的全部设备；限定设备只保留指定设备，排除设备从默认候选中剔除指定设备。</div></div>`:'<div class="process-change-rule">“设备与能力”未绑定该工序的候选设备，不能进入正式排程。</div>');
    const outsourceBody=$('#processOutsourceBody');if(outsourceBody)outsourceBody.innerHTML=editing?editOutsourceHtml(outsourceRule):outsourceViewHtml(outsourceRule);
    const qCard=$('#processQualityCard'),qBody=$('#processQualityBody'),q=currentVariant.config.quality?.[currentStep]||{thresholdSource:'继承系统默认',defectThreshold:defaultQualityThreshold()},qualityOn=qualityEnabled(),configGrid=$('.process-config-grid');
    if(configGrid)configGrid.classList.toggle('has-quality',qualityOn);
    if(qCard)qCard.style.display=qualityOn?'':'none';
    if(qBody&&qualityOn)qBody.innerHTML=editing?`<div class="quality-config-grid"><label><span>阈值来源</span><select id="editThresholdSource"><option ${q.thresholdSource!=='单独设置'?'selected':''}>继承系统默认</option><option ${q.thresholdSource==='单独设置'?'selected':''}>单独设置</option></select></label><label><span>工序阈值</span><div class="process-input-unit"><input id="editDefectThreshold" type="number" min="0" max="100" step="0.1" value="${esc(q.thresholdSource==='单独设置'?q.defectThreshold:defaultQualityThreshold())}"><span>%</span></div></label><p>继承系统默认时使用排产参数中的 ${defaultQualityThreshold()}%；单独设置优先于系统默认，用于质量补产判断。</p></div>`:`<div class="quality-view-grid"><div><small>阈值来源</small><b>${esc(q.thresholdSource||'继承系统默认')}</b></div><div><small>有效不良率阈值</small><b>${q.thresholdSource==='单独设置'?Number(q.defectThreshold||0):defaultQualityThreshold()}%</b></div></div><div class="quality-card-note">仅在“排产参数 → 质量补产”开启时参与排产条件；关闭后本卡片隐藏且阈值不参与计算。</div>`;
    $('#processToolList').innerHTML=editing?editToolHtml():(tools.length?`<div class="tool-requirement-table-wrap"><table class="tool-requirement-table"><thead><tr><th>工装类型</th><th>资源选择方式</th><th>指定资源/资源组</th><th>数量</th><th>使用阶段</th><th>是否必须</th><th>操作</th></tr></thead><tbody>${tools.map(t=>`<tr><td>${esc(t.type)}</td><td>指定工装</td><td><b>${esc(t.code)} · ${esc(t.name)}</b></td><td>1</td><td>整个工序</td><td>必须</td><td><button class="op process-jump-tool" data-tool="${t.code}">工装主档</button></td></tr>`).join('')}</tbody></table></div>`:'<div class="process-change-rule">当前工序未配置工装资源。</div>');
    if(editing){bindToolRequirementEditor();bindDeviceRuleEditor();bindOutsourceRuleEditor();}
    $$('.process-jump-tool').forEach(b=>b.onclick=()=>{document.querySelector('[data-page="tooling"]')?.click();setTimeout(()=>openTool(b.dataset.tool),60)});
    $('#processChangeRule').innerHTML=`<b>切换/调机时间计算：</b>产品或工序参数发生变化时，使用本工序“准备时间”作为调机占用；工装变化时叠加“工装资源”主档换型时间；同产品、同工序、同工装连续生产不重复计时。`;
  }
  function setEdit(on){const main=$('#processModelMain');main?.classList.toggle('process-editing',on);$('#processEditConfig').style.display=on?'none':'';$('#processSaveConfig').style.display=on?'':'none';$('#processCancelConfig').style.display=on?'':'none'}

  function compactValue(type,value){
    if(type==='takt')return `${value.rate||'—'}；准备${Number(value.prep||0)}分钟；${value.batch||'0 小时'}`;
    if(type==='devices')return (value||[]).join('、')||'未配置';
    if(type==='deviceRule')return `${value?.mode||'不限设备'}${value?.devices?.length?`：${value.devices.join('、')}`:''}${value?.preferred?`；首选 ${value.preferred}`:''}`;
    if(type==='outsource')return outsourceRuleSummary(value);
    if(type==='quality')return `${value?.thresholdSource||'继承系统默认'} · ${value?.defectThreshold??defaultQualityThreshold()}%`;
    if(type==='tools')return (value||[]).map(code=>toolByCode(code)?.name||code).join('、')||'未配置';
    return String(value??'—');
  }
  function changeRows(before,after){
    const rows=[];
    currentRoute.structure.forEach(step=>{
      if(!same(before.takt[step],after.takt[step]))rows.push({step,field:'节拍/准备时间',before:compactValue('takt',before.takt[step]),after:compactValue('takt',after.takt[step])});
      if(!same(before.devices[step],after.devices[step]))rows.push({step,field:'候选设备',before:compactValue('devices',before.devices[step]),after:compactValue('devices',after.devices[step])});
      if(!same(before.deviceRules?.[step],after.deviceRules?.[step]))rows.push({step,field:'设备使用规则',before:compactValue('deviceRule',before.deviceRules?.[step]),after:compactValue('deviceRule',after.deviceRules?.[step])});
      if(!same(normalizeOutsourceRule(before,step),normalizeOutsourceRule(after,step)))rows.push({step,field:'委外规则',before:compactValue('outsource',normalizeOutsourceRule(before,step)),after:compactValue('outsource',normalizeOutsourceRule(after,step))});
      if(qualityEnabled()&&!same(before.quality?.[step],after.quality?.[step]))rows.push({step,field:'不良率阈值',before:compactValue('quality',before.quality?.[step]),after:compactValue('quality',after.quality?.[step])});
      if(!same(before.tools[step],after.tools[step]))rows.push({step,field:'工装资源',before:compactValue('tools',before.tools[step]),after:compactValue('tools',after.tools[step])});
    });
    return rows;
  }
  function collectDraft(){
    const draft=clone(currentVariant.config),t=draft.takt[currentStep]||{},rateInfo=parseRateText(t.rate);
    draft.deviceRules=draft.deviceRules||{};draft.quality=draft.quality||{};
    const rateValue=Number($('#editTaktValue')?.value||0),prep=Number($('#editPrepTime')?.value||0),batchValue=Number($('#editBatchValue')?.value||0);
    if(!Number.isFinite(rateValue)||rateValue<=0){toast('请填写有效的标准节拍数值');$('#editTaktValue')?.focus();return null}
    if(!Number.isFinite(prep)||prep<0){toast('工序准备时间不能小于0');$('#editPrepTime')?.focus();return null}
    if(!Number.isFinite(batchValue)||batchValue<0){toast('批量节拍不能小于0小时');$('#editBatchValue')?.focus();return null}
    const rate=`${formatNumberText(rateValue)} ${rateInfo.unit}`.trim(),batch=`${formatNumberText(batchValue)} 小时`;
    const mode=$('#editDeviceRuleMode')?.value||'不限设备',ruleDevices=[...new Set([$('#editRuleDevice1')?.value,$('#editRuleDevice2')?.value].filter(Boolean))],preferred=$('#editPreferredDevice')?.value||'',note=$('#editDeviceRuleNote')?.value?.trim()||'';
    if(mode==='限定设备'&&!ruleDevices.length){toast('限定设备时请至少选择一台设备');$('#editRuleDevice1')?.focus();return null}
    draft.deviceRules[currentStep]={mode,devices:mode==='不限设备'?[]:ruleDevices,preferred,note};
    draft.devices[currentStep]=effectiveDevices(draft,currentStep);
    if(capabilityDevices(currentStep).length&&!draft.devices[currentStep].length){toast('当前设备限定/排除规则导致无可用设备，请调整');return null}
    if(preferred&&!draft.devices[currentStep].includes(preferred)){toast('首选设备必须属于当前有效候选设备');return null}
    const outsourceMode=$('#editOutsourceMode')?.value||'自制',leadTimeDays=Number($('#editOutsourceLeadTime')?.value||0),capacityPerDay=Number($('#editOutsourceCapacity')?.value||0),maxQty=Number($('#editOutsourceMaxQty')?.value||0),savedOutsourceRule=draft.outsourceRules?.[currentStep]||{},supplier=savedOutsourceRule.supplier||'',sizeLimit=savedOutsourceRule.sizeLimit||'',processLimit=savedOutsourceRule.processLimit||'',outsourceNote=$('#editOutsourceNote')?.value?.trim()||savedOutsourceRule.note||'',approvalRequired=true;
    if(!Number.isFinite(leadTimeDays)||leadTimeDays<0){toast('委外提前期不能小于0');$('#editOutsourceLeadTime')?.focus();return null}
    if(!Number.isFinite(capacityPerDay)||capacityPerDay<0||!Number.isFinite(maxQty)||maxQty<0){toast('委外能力和数量上限不能小于0');return null}
    if(outsourceMode!=='自制'&&capacityPerDay<=0){toast('可委外或必须委外时，请填写可承接能力');$('#editOutsourceCapacity')?.focus();return null}
    if(outsourceMode!=='自制'&&maxQty<=0){toast('可委外或必须委外时，请填写单次委外上限');$('#editOutsourceMaxQty')?.focus();return null}
    draft.outsourceRules=draft.outsourceRules||{};draft.outsourceRules[currentStep]={mode:outsourceMode,leadTimeDays,capacityPerDay,maxQty,supplier,sizeLimit,processLimit,approvalRequired,note:outsourceNote};
    const tools=$$('.process-tool-resource').map(x=>x.value).filter(Boolean);
    draft.takt[currentStep]={rate,prep,batch};
    const standardDuration=rateToMinutes(rate);
    if(!Number.isFinite(standardDuration)||standardDuration<=0){toast('标准节拍必须能够换算为大于0的分钟/工单');return null}
    // Keep the route process master in lockstep with the value the user just
    // edited.  Saving only the visual variant JSON would leave the scheduler
    // reading the previous duration from t_mst_route_process.
    const processRow=(currentRoute.processes||[]).find(row=>String(row.processName||row.name||'')===String(currentStep)||String(row.processCode||row.code||'')===String(currentStep));
    if(processRow){processRow.standardDuration=standardDuration;processRow.durationMinutes=standardDuration;processRow.durationUnit='minute';processRow.constraints={...(processRow.constraints||{}),setupMinutes:prep,durationSource:'APS_TAKT_RATE',durationSourceUnit:rateInfo.unit||'件/小时'};}
    draft.tools[currentStep]=[...new Set(tools)];
    if(qualityEnabled()){
      const thresholdSource=$('#editThresholdSource')?.value||'继承系统默认',defectThreshold=thresholdSource==='单独设置'?Number($('#editDefectThreshold')?.value||0):defaultQualityThreshold();
      if(defectThreshold<0||defectThreshold>100){toast('不良率阈值需在 0%~100% 之间');return null}
      draft.quality[currentStep]={thresholdSource,defectThreshold};
    }
    return draft;
  }
  function enterEdit(){editSnapshot=clone(currentVariant.config);draftConfig=null;setEdit(true);renderStep();toast('已进入编辑：节拍、设备规则、委外规则、质量阈值和工装资源可一次保存')}
  function cancelEdit(){editSnapshot=null;draftConfig=null;setEdit(false);renderStep();toast('已取消本次工艺配置修改')}
  function applyDraftToCurrent(){currentVariant.config=clone(draftConfig);currentVariant.note=`${currentStep}配置于当前版本更新`;currentVariant.state='已确认';}
  async function persistRoute(route){
    if(!window.BZApi||!route?.code)return;
    const processes=routeProcessRows(route).map(process=>{
      const duration=Number(process.standardDuration||process.durationMinutes||0);
      const step=process.processName||process.processCode;
      const variant=currentVariant&&currentVariant.config ? currentVariant : ((variants[route.code]||[])[0]||{});
      const takt=variant.config?.takt?.[step];
      const prepMinutes=takt && Object.prototype.hasOwnProperty.call(takt,'prep') ? Math.max(0,Number(takt.prep)||0) : null;
      const configured=(variant.config?.devices?.[step]||[]).filter(Boolean);
      const explicit=(variant.config?.deviceRules?.[step]?.devices||[]).filter(Boolean);
      // The editor stores the display label as `CODE NAME`, while the
      // scheduler constraint contract expects the resource code/id only.
      // Persisting the label makes the solver report a capability mismatch
      // even though the same equipment is configured in the UI.
      const resourceCandidates=[...new Set((explicit.length?explicit:configured)
        .map(value=>String(value).trim().split(/\s+/)[0])
        .filter(Boolean))];
      return {
        ...process,
        standardDuration:duration,
        durationMinutes:duration,
        durationUnit:'minute',
        constraints:{...(process.constraints||{}),...(prepMinutes!==null?{setupMinutes:prepMinutes}:{}),...(resourceCandidates.length?{resourceCandidates}: {})}
      };
    });
    const payload={routeCode:route.code,productId:route.productId||null,status:route.status||'active',routeData:{bomId:route.bomId,bomNumber:route.bomNumber,bomUseCode:route.bomUseCode,bomUseName:route.bomUseName,bomGroupCode:route.bomGroupCode,bomGroupName:route.bomGroupName,name:route.name,category:route.category,structure:route.structure,processes,products:route.products,orders:route.orders,variants:variants[route.code]||[],allowIncomplete:true}};
    const existing=route.id||route.routeId;
    if(existing) await window.BZApi.request(`/aps/routes/${encodeURIComponent(existing)}`,{method:'PUT',body:JSON.stringify(payload)});
    else await window.BZApi.request('/aps/routes',{method:'POST',body:JSON.stringify(payload)});
  }
  function createVariantFromDraft(){
    const source=currentVariant,created={code:nextVariantCode(currentRoute),name:`人工变体${String(artificialCount(currentRoute)+1).padStart(2,'0')}`,state:'已确认',orders:[],products:(source.products||currentRoute.products).slice(),spec:source.spec||orderMeta[currentRoute.orders[0]]?.spec||'—',note:`由 ${source.name} 人工调整生成`,config:clone(draftConfig),mergeReviewPending:false,version:'V1.0'};
    listForRoute(currentRoute).push(created);syncVariantCounts();return created;
  }
  function mergeVariant(source,target){
    target.orders=[...new Set([...(target.orders||[]),...(source.orders||[])])];target.products=[...new Set([...(target.products||[]),...(source.products||[])])];
    const list=listForRoute(currentRoute),idx=list.indexOf(source);if(idx>=0)list.splice(idx,1);syncVariantCounts();currentVariant=target;
  }
  function promptIdenticalMerge(route,source,target){
    showPtModal('发现完全相同的工艺变体',`${source.code} 与 ${target.code} 的设备级排产配置完全一致`,`<div class="variant-merge-alert"><span>!</span><div><b>当前配置不再构成独立变体</b><p>节拍、候选设备与工装资源均与 <strong>${esc(target.code)} ${esc(target.name)}</strong> 相同。建议合并，避免维护两份相同配置。</p></div></div><div class="variant-merge-grid"><div><span>当前变体</span><b>${esc(source.code)} ${esc(source.name)}</b><small>${(source.products||[]).length}个产品 · ${(source.orders||[]).length}张当前工单引用</small></div><div class="merge-arrow">→</div><div><span>合并目标</span><b>${esc(target.code)} ${esc(target.name)}</b><small>${(target.products||[]).length}个产品 · ${(target.orders||[]).length}张当前工单引用</small></div></div><div class="variant-rule-note"><b>合并后：</b>当前变体的产品与工单引用迁移到目标变体，重复变体删除；历史排产结果按当时快照追溯，不随当前配置改变。</div>`,[
      {text:'暂不合并',onClick:()=>{source.mergeReviewPending=true;closePtModal();renderRoutes();renderRouteWorkbench();toast('已保留两条变体，并标记为待合并复核')}},
      {text:'确认合并',primary:true,onClick:async()=>{const before=clone(variants[route.code]||[]);mergeVariant(source,target);try{await persistRoute(route)}catch(error){variants[route.code]=before;currentVariant=listForRoute(route).find(item=>item.code===source.code)||listForRoute(route)[0];renderRoutes();renderRouteWorkbench();toast(error.message||'工艺变体合并保存失败');return}closePtModal();renderRoutes();renderRouteWorkbench();toast(`已合并至 ${target.code}`)}}
    ]);
  }
  function promptSaveDecision(){
    const rows=changeRows(editSnapshot,draftConfig);
    if(!rows.length){editSnapshot=null;draftConfig=null;setEdit(false);renderStep();toast('工序属性未发生变化');return}
    showPtModal('工序属性已调整','请确认是否生成工艺变体',`<div class="variant-merge-alert"><span>!</span><div><b>本次修改不改变物料/产品、工序及顺序</b><p>系统仍判定为同一条工艺路线。以下设备级排产属性发生变化，请决定如何保存。</p></div></div><div class="variant-compare-table-wrap"><table class="variant-compare-table"><thead><tr><th>工序</th><th>变更属性</th><th>修改前</th><th>修改后</th></tr></thead><tbody>${rows.map(r=>`<tr><td><b>${esc(r.step)}</b></td><td>${esc(r.field)}</td><td>${esc(r.before)}</td><td class="current-value">${esc(r.after)}</td></tr>`).join('')}</tbody></table></div><div class="variant-rule-note"><b>与金工一致：</b>“生成工艺变体”会保留当前配置不动，并把修改后的整套工艺属性保存为新的完整变体；同步工单不会自动生成变体。</div>`,[
      {text:'取消保存',onClick:()=>{closePtModal();editSnapshot=null;draftConfig=null;setEdit(false);renderStep();toast('已取消，本次属性修改未保存')}},
      {text:'更新当前配置',onClick:async()=>{const before=clone(currentVariant.config),beforeProcesses=clone(currentRoute.processes||[]);applyDraftToCurrent();const updated=currentVariant;try{await persistRoute(currentRoute)}catch(error){currentVariant.config=before;currentRoute.processes=beforeProcesses;renderStep();toast(error.message||'工艺路线保存失败');return}editSnapshot=null;draftConfig=null;setEdit(false);closePtModal();const dup=findIdenticalVariant(currentRoute,updated);if(dup){promptIdenticalMerge(currentRoute,updated,dup);return}renderRoutes();renderRouteWorkbench();toast('工艺配置已保存到后端')}},
      {text:'生成工艺变体',primary:true,onClick:async()=>{const before=clone(variants[currentRoute.code]||[]),beforeProcesses=clone(currentRoute.processes||[]),created=createVariantFromDraft();currentVariant=created;try{await persistRoute(currentRoute)}catch(error){variants[currentRoute.code]=before;currentRoute.processes=beforeProcesses;currentVariant=listForRoute(currentRoute)[0]||null;renderRoutes();renderRouteWorkbench();toast(error.message||'工艺变体保存失败');return}editSnapshot=null;draftConfig=null;setEdit(false);closePtModal();const dup=findIdenticalVariant(currentRoute,created);if(dup){promptIdenticalMerge(currentRoute,created,dup);return}renderRoutes();renderRouteWorkbench();toast(`已生成 ${created.name} 并保存到后端`);}}
    ]);
  }

  function renderTooling(){const body=$('#toolingRows');if(!body)return;const q=($('#toolingSearch')?.value||'').trim().toLowerCase(),type=$('#toolingType')?.value||'',list=toolResources.filter(t=>(!type||t.type===type)&&(!q||Object.values(t).join(' ').toLowerCase().includes(q)));body.innerHTML=list.map(t=>`<tr><td><b>${esc(t.code)}</b></td><td class="tooling-name"><b>${esc(t.name)}</b><small>${esc(t.group)}</small></td><td>${esc(t.type)}</td><td>${esc(t.shop)}</td><td>${esc(t.process)}</td><td>${esc(t.spec)}</td><td>${t.available} / ${t.qty}</td><td class="tooling-time ${t.changeover?'':'zero'}">${t.changeover?`${t.changeover} 分钟`:'0 · 不计时'}</td><td><span class="tooling-status ${t.status==='紧张'?'warn':t.status==='不可用'?'off':''}">${esc(t.status)}</span></td><td>${esc(t.source)}</td><td><button class="op tooling-detail" data-tool="${t.code}">详情</button></td></tr>`).join('');$$('.tooling-detail',body).forEach(b=>b.onclick=()=>openTool(b.dataset.tool));$('#toolingShown').textContent=`${list.length} / ${toolResources.length} 项`}
  function openTool(code){const t=toolByCode(code);if(!t)return;const box=$('#toolingDetailBox');if(!box)return;box.classList.add('show');$('#toolingDetailTitle').textContent=`${t.code} · ${t.name}`;$('#toolingDetailGrid').innerHTML=`<div><small>工装类型</small><b>${esc(t.type)}</b></div><div><small>所属车间</small><b>${esc(t.shop)}</b></div><div><small>适用工序</small><b>${esc(t.process)}</b></div><div><small>资源组</small><b>${esc(t.group)}</b></div><div><small>规格范围</small><b>${esc(t.spec)}</b></div><div><small>可用 / 总数</small><b>${t.available} / ${t.qty}</b></div><div><small>默认换型时间</small><b>${t.changeover} 分钟</b></div><div><small>参数来源</small><b>${esc(t.source)} · 待现场确认</b></div>`;$('#toolingRelations').innerHTML=`<h4>与工艺建模的关联</h4><p><b>使用规则：</b>${esc(t.note)}</p><p><b>排程规则：</b>工艺变体引用该工装资源；相邻任务比较实际分配工装，资源发生变化才带出 ${t.changeover} 分钟换型时间，未变化不重复计时。</p><p><b>排程边界：</b>本页面不维护人员、技能或班组，APS仅校验设备、工装、工序与时间资源。</p>`;box.scrollIntoView({block:'nearest',behavior:'smooth'})}

  if($('#processRouteRows')){
    renderRoutes();
    $('#processRouteSearch').oninput=renderRoutes;$('#processRouteCategory').onchange=renderRoutes;
    $('#processValidateBtn').onclick=async()=>{try{const [routesResult,resourcesResult]=await Promise.all([window.BZApi.request('/aps/routes?pool_only=true'),window.BZApi.request('/aps/resources')]);const routeCount=(routesResult.items||[]).length,resourceCount=(resourcesResult.items||[]).length;toast(`后端数据校验完成：${routeCount} 条计划池工艺路线，${resourceCount} 个设备资源`);}catch(error){toast(error.message||'工艺数据校验失败')}};
    $('#processVariantBackBtn').onclick=()=>{if(editSnapshot){toast('请先保存或取消当前工艺配置');return}$('#processVariantWorkbench').classList.remove('show');$('#processModelWorkbench').classList.remove('show');$('#processRoutePanel').classList.remove('hide');setProcessCrumb('基础数据 / 产品排产工艺');renderRoutes()};
    $('#processBackBtn').onclick=()=>{if(editSnapshot){toast('请先保存或取消当前工艺配置');return}$('#processModelWorkbench').classList.remove('show');if(currentReturnView==='variants'){currentReturnView='variants';$('#processVariantWorkbench').classList.add('show');setProcessCrumb(`基础数据 / 产品排产工艺 / ${currentRoute.name}`);renderVariantPage(currentRoute)}else{$('#processRoutePanel').classList.remove('hide');setProcessCrumb('基础数据 / 产品排产工艺');renderRoutes()}};
    $('#processEditConfig').onclick=enterEdit;
    $('#processCancelConfig').onclick=cancelEdit;
    $('#processSaveConfig').onclick=()=>{draftConfig=collectDraft();if(draftConfig)promptSaveDecision()};
    if($('#processManageSteps'))$('#processManageSteps').onclick=openProcessStructureEditor;
  }
  const qualitySwitch=document.querySelector('#qualityMakeupEnabled'),qualityDefault=document.querySelector('#qualityDefaultThreshold'),qualityState=document.querySelector('#qualityMakeupParamState');
  function syncQualityParamUi(){const on=qualityEnabled();if(qualityDefault)qualityDefault.disabled=!on;if(qualityState)qualityState.value=on?'开启 · 阈值参与质量补产判断':'关闭时不参与排产条件';if(currentRoute&&currentStep)renderStep()}
  if(qualitySwitch)qualitySwitch.addEventListener('change',syncQualityParamUi);if(qualityDefault)qualityDefault.addEventListener('change',syncQualityParamUi);syncQualityParamUi();
  if($('#toolingRows')){
    renderTooling();$('#toolingSearch').oninput=renderTooling;$('#toolingType').onchange=renderTooling;
    $('#toolingSyncBtn').onclick=async()=>{try{const [routes,resources]=await Promise.all([window.BZApi.request('/aps/routes'),window.BZApi.request('/aps/resources')]);window.__BZProcessMaster={routes:routes.items||[],resources:resources.items||[]};renderTooling();toast(`工艺资源已从后端同步：${(routes.items||[]).length} 条路线、${(resources.items||[]).length} 台设备`)}catch(error){toast(error.message||'工艺资源同步失败')}};
    $('#toolingCheckBtn').onclick=async()=>{try{const [routes,resources]=await Promise.all([window.BZApi.request('/aps/routes'),window.BZApi.request('/aps/resources')]);const routeCount=(routes.items||[]).length,resourceCount=(resources.items||[]).length;if(!routeCount||!resourceCount){toast('后端基础数据不完整，无法完成工艺资源校验');return}toast(`工艺资源校验完成：已核对 ${routeCount} 条路线、${resourceCount} 台设备`)}catch(error){toast(error.message||'工艺资源校验失败')}};
    $('#toolingDetailClose').onclick=()=>$('#toolingDetailBox').classList.remove('show')
  }
  async function hydrateMasterData(){
    if(!window.BZApi)return;
    try{
      const [routeResult,resourceResult,toolingResult]=await Promise.all([window.BZApi.request('/aps/routes?pool_only=true'),window.BZApi.request('/aps/resources'),window.BZApi.request('/aps/tooling')]);
      const hydratedRoutes=(routeResult.items||[]).map(x=>{
        const d=x.j_route_data&&typeof x.j_route_data==='object'?x.j_route_data:{};
        const processes=Array.isArray(d.processes)?d.processes.slice().sort((a,b)=>Number(a.sequenceNo||0)-Number(b.sequenceNo||0)):[];
        const structure=processes.length?processes.map(p=>p.processName||p.name||p.processCode).filter(Boolean):(Array.isArray(d.structure)?d.structure:[]);
        return {...d,id:x.c_route_id,code:x.c_route_code||x.c_route_id,productId:x.c_product_id||null,name:bomRouteDisplayName(d,x.c_route_code||x.c_route_id),category:d.category||'未分类',processes,structure,orders:[],products:[],status:x.c_route_status||'active'};
      });
      routes.splice(0,routes.length,...hydratedRoutes);
      hydrateRouteOrders(routeResult.orders||[]);
      const processNamesByCode=new Map(hydratedRoutes.flatMap(route=>(route.processes||[]).map(process=>[String(process.processCode||process.code||''),String(process.processName||process.name||'')])).filter(([code,name])=>code&&name));
      const toolingItems=toolingResult.items||[];
      toolResources.splice(0,toolResources.length,...toolingItems.map(item=>{
        const extra=item.j_extra_data&&typeof item.j_extra_data==='object'?item.j_extra_data:{};
        const binding=(item.processBindings||[])[0]||{};
        const processCode=String(binding.c_process_code||extra.processCode||((item.j_processes||[])[0]||''));
        return {code:item.c_tool_code||item.c_tool_id,name:item.c_tool_name||'—',type:item.c_tool_type||'通用工装',shop:item.c_workshop_code||'—',process:String(binding.c_process_name||extra.processName||processNamesByCode.get(processCode)||processCode||'—'),processCode,group:extra.group||'APS本地工装',spec:item.c_specification||'—',qty:Number(item.n_total_quantity||0),available:Number(item.n_available_quantity||0),changeover:Number(item.n_changeover_minutes||0),status:item.c_tool_status||'available',note:'APS本地配置'};
      }));
      const deviceCapabilities=(resourceResult.items||[]).map(item=>{
        const capability=item.j_capability_data&&typeof item.j_capability_data==='object'?item.j_capability_data:{};
        const bindings=Array.isArray(item.process_bindings)?item.process_bindings:[];
        const names=bindings.map(binding=>binding.processName||binding.processCode).filter(Boolean);
        const process=names.length?names.join('/'):(Array.isArray(capability.process)?capability.process.join('/'):String(capability.process||''));
        return {code:item.c_resource_code||item.c_resource_id,name:item.c_resource_name||'—',shop:item.c_workshop_code||'—',process,range:capability.range||'',capacity:capability.capacity||'',changeover:capability.changeover||0,status:item.c_resource_status||'available',load:capability.load||0};
      });
      window.BZDeviceCapability=deviceCapabilities;
      Object.keys(routeTools).forEach(key=>delete routeTools[key]);
      hydratedRoutes.forEach(route=>{routeTools[route.code]={};(route.structure||[]).forEach(step=>{const process=(route.processes||[]).find(item=>String(item.processName||item.name||'')===String(step)||String(item.processCode||item.code||'')===String(step));const code=String(process?.processCode||'');const candidates=toolResources.filter(tool=>tool.process===step||tool.processCode===code).map(tool=>tool.code);routeTools[route.code][step]=candidates.slice(0,1);});});
      const applyRouteToolDefaults=route=>{variants[route.code].forEach(variant=>{variant.config=variant.config||baseConfigForRoute(route);variant.config.tools=variant.config.tools||{};route.structure.forEach(step=>{if(!Array.isArray(variant.config.tools[step])||!variant.config.tools[step].length)variant.config.tools[step]=clone(routeTools[route.code]?.[step]||[]);});});};
      Object.keys(variants).forEach(key=>delete variants[key]);
      routes.forEach(route=>{
        const stored=Array.isArray(route.variants)?route.variants.filter(item=>item&&item.code):[];
        variants[route.code]=stored.length?stored:[standardVariant(route,`VAR-${route.code}-STD`)];
        applyRouteToolDefaults(route);
      });
      syncVariantCounts();
      // The scoped response already includes all pool associations; no paged
      // order crawl or intermediate display of historical routes is needed.
      renderRoutes();renderTooling();
      const missing=Number(routeResult.unmatchedOrderCount||0);
      if(missing)toast(`计划池中有 ${missing} 条订单未关联工艺路线，请补充对应物料的工艺`);
    }catch(error){routes.splice(0);clearOrderMeta();toolResources.splice(0);renderRoutes();renderTooling();toast(error.message||'工艺与工装数据加载失败')}
  }
  // The first page load happens before authentication in the real prototype.
  // Expose a refresh hook and run it after login/sync so route and capability
  // screens always use the persisted backend snapshot.
  window.BZProcessModel.refresh=hydrateMasterData;
  window.addEventListener('bz:login-success',()=>hydrateMasterData());
  window.addEventListener('bz:backend-refresh',()=>{if(window.localStorage.getItem('bz.accessToken'))hydrateMasterData()});
  window.addEventListener('bz:backend-data-refreshed',()=>{if(window.localStorage.getItem('bz.accessToken'))hydrateMasterData()});
  hydrateMasterData();
})();
