(()=>{
  const $=(s,r=document)=>r.querySelector(s), $$=(s,r=document)=>[...r.querySelectorAll(s)];
  const esc=v=>String(v??'').replace(/[&<>"']/g,m=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
  let toolResources=[];
  let routes=[];
  let orderMeta={};
  let processDevices=[];
  const deviceMap={};
  function matchedDeviceRows(step,route=currentRoute){
    const processRow=(route?.processes||[]).find(row=>String(row.processName||row.name||'')===String(step)||String(row.processCode||row.code||'')===String(step));
    const aliases=new Set([String(step),String(processRow?.processCode||'')].filter(Boolean));
    return processDevices.filter(d=>[...(d.processCodes||[]),...String(d.process||'').split('/').map(x=>x.trim())].some(value=>aliases.has(value)));
  }
  function deviceLabel(device){return `${device.code} ${device.name}`}
  function capabilityDevices(step,route=currentRoute){return matchedDeviceRows(step,route).map(deviceLabel)}
  function taktKey(route,index){
    const name=route.structure[index];
    return route.structure.indexOf(name)!==route.structure.lastIndexOf(name)
      ? String(route.processes?.[index]?.processCode||name) : name;
  }
  function readTakt(route,config,index){
    const key=taktKey(route,index),code=route.processes?.[index]?.processCode;
    return config.takt?.[code]||config.takt?.[key]||config.takt?.[route.structure[index]]||{};
  }
  function rateParts(takt){
    const match=String(takt.rate||'').replace(/[,，]/g,'').trim().match(/^(\d+(?:\.\d+)?)(?:\s*([^\d\s/]+)\/(?:小时|h))?$/i);
    return {rate:match?Number(match[1]):0,unit:match?.[2]||'件'};
  }
  function taktLabel(takt){
    const {rate,unit}=rateParts(takt);
    return rate>0?`${rate.toLocaleString('zh-CN',{maximumFractionDigits:12})} ${unit}/小时`:'未设置';
  }
  function defaultDeviceRule(){return {mode:'不限设备',devices:[],preferred:''}}
  function defaultOutsourceRule(step){
    const configured={};
    return {mode:configured[step]?.mode||'自制',approvalRequired:true,note:'',...(configured[step]||{})};
  }
  function normalizeOutsourceRule(config,step){return {...defaultOutsourceRule(step),...(config?.outsourceRules?.[step]||{})}}
  function normalizeDeviceRule(config,step){return config?.deviceRules?.[step]||defaultDeviceRule()}
  function getOutsourceRule(step,variant=currentVariant){return normalizeOutsourceRule(variant?.config||variant||{},step)}
  function devicesForRule(all,rule){
    const picked=rule.devices||[];
    if(rule.mode==='限定设备')return all.filter(x=>picked.includes(x));
    if(rule.mode==='排除设备')return all.filter(x=>!picked.includes(x));
    return all;
  }
  function effectiveDevices(config,step){return devicesForRule(capabilityDevices(step),normalizeDeviceRule(config,step))}
  function qualityEnabled(){return !!document.querySelector('#qualityMakeupEnabled')?.checked}
  function defaultQualityThreshold(){const n=Number(document.querySelector('#qualityDefaultThreshold')?.value||5);return Number.isFinite(n)?n:5}

  const clone=value=>value==null?value:JSON.parse(JSON.stringify(value));
  const same=(a,b)=>JSON.stringify(a??null)===JSON.stringify(b??null);
  const toolByCode=key=>toolResources.find(tool=>tool.code===key||tool.id===key);
  function toolRows(route,config,index){
    const process=route?.processes?.[index],step=route?.structure[index],code=process?.processCode;
    const stored=config?.tools||{};
    const source=(code!=null?stored[code]:undefined)??stored[step]??process?.constraints??{};
    const refs=values=>Array.isArray(values)?[...new Set(values.filter(v=>typeof v==='string'&&v))]:[];
    const items=Array.isArray(source)?source:[source.toolIds,source.toolCodes,source.tool_ids].find(keys=>Array.isArray(keys)&&keys.length);
    const rows=refs(items).map(key=>({mode:'AND',tools:[key]}));
    const groups=source.toolGroups||source.tool_groups;
    for(const group of Array.isArray(groups)?groups:[]){
      const keys=refs(group?.tools);
      if(!keys.length)continue;
      if(String(group?.mode).toUpperCase()==='OR')rows.push({mode:'OR',tools:keys});
      else rows.push(...keys.map(key=>({mode:'AND',tools:[key]})));
    }
    return rows;
  }
  function toolSummary(rows){
    return rows.map(row=>row.tools.map(key=>toolByCode(key)?.name||key).join(' 或 ')).join('、')||'未配置';
  }

  // Route master data can be refreshed by several independent page events
  // (login, ERP refresh and the shared backend snapshot refresh).  Keep the
  // last requested snapshot authoritative so an older response can never
  // replace a newer, already persisted takt configuration.
  let masterDataRefreshSeq=0;
  let pendingMasterLoad=null;
  let masterSession=null;
  let routeLoadState='loading';
  let routePage=1;
  const routesPerPage=50;
  function sessionToken(){return localStorage.getItem('bz.accessToken')||sessionStorage.getItem('bz.accessToken')}

  function parseRouteData(value){
    if(value&&typeof value==='object')return value;
    if(typeof value==='string'){
      try{const parsed=JSON.parse(value);return parsed&&typeof parsed==='object'?parsed:{}}catch{}
    }
    return {};
  }

  function mergeConfigDefaults(route,config){
    const defaults=baseConfigForRoute(route);
    const stored=config&&typeof config==='object'?config:{};
    const result={...defaults,...stored,takt:{...defaults.takt,...(stored.takt||{})},devices:{...defaults.devices,...(stored.devices||{})},deviceRules:{...defaults.deviceRules,...(stored.deviceRules||{})},outsourceRules:{...defaults.outsourceRules,...(stored.outsourceRules||{})},quality:{...defaults.quality,...(stored.quality||{})},tools:{...defaults.tools,...(stored.tools||{})}};
    route.structure.forEach((step,index)=>{
      const key=taktKey(route,index);
      const code=route.processes?.[index]?.processCode;
      const existing=stored.takt?.[code]||stored.takt?.[key]||stored.takt?.[step]||{};
      const hasRate=rateParts(existing).rate>0;
      const timing={...defaults.takt[key],...existing};
      if(!hasRate)timing.rate=defaults.takt[key].rate;
      if(!hasRate&&!existing.configured&&!Number(existing.prep))timing.prep=defaults.takt[key].prep;
      if(hasRate&&timing.prep==null)timing.prep=0;
      result.takt[key]=timing;
      if(code&&Object.hasOwn(stored.takt||{},code))result.takt[code]=timing;
      result.devices[step]=Array.isArray(result.devices[step])?result.devices[step]:clone(defaults.devices[step]||[]);
      result.deviceRules[step]=result.deviceRules[step]||clone(defaults.deviceRules[step]);
      result.outsourceRules[step]=result.outsourceRules[step]||clone(defaults.outsourceRules[step]);
      result.quality[step]=result.quality[step]||clone(defaults.quality[step]);
    });
    return result;
  }

  function baseConfigForRoute(route){
    const config={takt:{},devices:{},deviceRules:{},outsourceRules:{},quality:{},tools:{}};
    route.structure.forEach((step,index)=>{
      const processRow=route.processes?.[index];
      const constraints=processRow?.constraints||{};
      const rate=Number(constraints.ratePerHour||0);
      const prep=constraints.processPrepMinutes??(rate>0||Number(constraints.setupMinutes)>0?Number(constraints.setupMinutes||0):null);
      config.takt[taktKey(route,index)]={rate:rate>0?`${rate} 件/小时`:'',prep:prep==null?null:Number(prep)};
      config.deviceRules[step]=defaultDeviceRule();
      config.outsourceRules[step]=defaultOutsourceRule(step);
      config.devices[step]=clone(capabilityDevices(step,route));
      config.quality[step]={thresholdSource:'继承系统默认',defectThreshold:defaultQualityThreshold()};
    });
    return config;
  }
  function standardVariant(route,code,name='标准配置',orders=route.orders.slice(),products=route.products.slice(),spec=''){
    const firstOrder=orders[0]||route.orders[0];
    // The list uses variant counts. Build per-step device and tool settings
    // when a detail or scheduling view first reads this variant's config.
    let config;
    return {code,name,state:'已确认',orders:orders.slice(),products:products.slice(),
      spec:spec||orderMeta[firstOrder]?.spec||'—',note:'基准工艺配置',
      get config(){return config??=baseConfigForRoute(route)},
      set config(value){config=value},
      mergeReviewPending:false,version:'V1.0'};
  }

  const variants={};
  routes.forEach(route=>{
    const code=`VAR-${route.code.replace(/^RT-/,'')}-STD`;
    variants[route.id||route.code]=[standardVariant(route,code)];
  });
  function syncVariantCounts(){routes.forEach(r=>r.variantCount=Math.max(0,(variants[r.id||r.code]||[]).length-1))}
  syncVariantCounts();

  const orderLabel=key=>orderMeta[key]?.display||key;
  function routeForOrder(order){
    const meta=orderMeta[order];
    const route=meta&&(routes.find(r=>r.id===meta.routeId)||routes.find(r=>r.code===meta.route));
    return route&&routeForVariant(route,variantForOrder(order,route));
  }
  const routeForProduct=product=>routes.find(r=>String(r.productId||'')===String(product||''))||routes.find(r=>r.products.some(p=>String(product||'').includes(p)||p.includes(String(product||''))))||routes.find(r=>r.structure.includes(String(product||'')));
  function variantForOrder(order,route){
    if(!route)return null;
    const list=listForRoute(route),specific=list.slice(1);
    return specific.find(v=>v.orders?.includes(orderMeta[order]?.id||order))
      ||specific.find(v=>v.orders?.includes(orderMeta[order]?.legacyKey||order))||list[0]||null;
  }
  function canonicalProcessName(value){const name=String(value||'');return name.includes('印刷')?'印刷':name}
  function taskTools(task){
    const meta=orderMeta[task?.order]; let route=meta?routes.find(r=>r.code===meta.route):null;
    if(!route){const p=String(task?.product||'');route=p.includes('笔记本')?routes.find(r=>r.code===(p.includes('活页')?'RT-NOTE-LOOSE':'RT-NOTE-LOCK')):p.includes('盒')?routes.find(r=>r.code==='RT-BOX-SURFACE'):routes.find(r=>r.code===(p.includes('烫金')?'RT-BAG-FOIL':'RT-BAG-STD'));}
    const variant=variantForOrder(task?.order,route);
    if(!route)return [];
    const effective=routeForVariant(route,variant),name=task?.process;
    let index=effective.structure.findIndex((step,i)=>step===name||effective.processes?.[i]?.processCode===name);
    if(index<0)index=effective.structure.findIndex(step=>canonicalProcessName(step)===canonicalProcessName(name));
    if(index<0)return [];
    return toolRows(effective,variant?.config,index).map(row=>row.tools.map(toolByCode).find(tool=>tool?.available>0)).filter(Boolean);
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

  let selectedStepIndex=0, sourceProcesses=null, formChanged=false, saving=false, contextOrderId='';
  const savedRoute=()=>routes.find(r=>r.id===currentRoute?.id&&r.code===currentRoute?.code);
  function withProcesses(route,rows){
    return {...route,processes:rows,structure:rows.map(row=>row.processName||row.name||row.processCode)};
  }
  function routeForVariant(route,variant){
    return Array.isArray(variant?.processes)?withProcesses(route,variant.processes):route;
  }
  function orderRefs(route,variant){
    return variant===baseVariant(route)?route.orders.filter(id=>variantForOrder(id,route)===variant):(variant.orders||[]);
  }
  let currentRoute=routes[0]||null, currentVariant=currentRoute?(variants[currentRoute.id||currentRoute.code]||[])[0]||null:null, currentStep=currentRoute?.structure?.[0]||'', editSnapshot=null, currentReturnView='routes';
  function toast(msg){if(window.promiseUI?.notify)window.promiseUI.notify(msg);else{const t=$('#toast');if(t){t.textContent=msg;t.classList.add('show');setTimeout(()=>t.classList.remove('show'),2200)}}}
  function setProcessCrumb(text){const crumb=$('#crumb');if(crumb)crumb.textContent=text}
  function listForRoute(route){return variants[route.id||route.code]||[]}
  function baseVariant(route){return listForRoute(route)[0]||null}
  function artificialCount(route){return Math.max(0,listForRoute(route).length-1)}
  function variantConfigSummary(v){
    const route=routes.find(r=>listForRoute(r).includes(v));if(!route)return '—';
    const base=baseVariant(route);if(!base||base===v)return '基准变体';
    const labels=[];
    if(!same(route.structure,routeForVariant(route,v).structure))labels.push('工序顺序：'+routeForVariant(route,v).structure.join(' → '));
    route.structure.forEach((step,index)=>{
      const bt=readTakt(route,base.config,index),vt=readTakt(route,v.config,index);
      if(!same(bt,vt))labels.push(`节拍：${step}`);
      if(!same(base.config.devices[step],v.config.devices[step])||!same(base.config.deviceRules?.[step],v.config.deviceRules?.[step]))labels.push(`设备：${step}`);
      if(!same(normalizeOutsourceRule(base.config,step),normalizeOutsourceRule(v.config,step)))labels.push(`委外：${step}`);
      if(qualityEnabled()&&!same(base.config.quality?.[step],v.config.quality?.[step]))labels.push(`质量：${step}`);
      if(!same(toolRows(route,base.config,index),toolRows(routeForVariant(route,v),v.config,index)))labels.push(`工装：${step}`);
    });
    return labels.length?labels.join('；'):'其他属性差异';
  }
  function configFingerprint(v){
    const clean={takt:{},devices:{},deviceRules:{},outsourceRules:{},quality:{},tools:{}};
    Object.keys(v.config.takt||{}).sort().forEach(k=>{const t=v.config.takt[k]||{};clean.takt[k]={rate:t.rate,prep:t.prep??null}});
    Object.keys(v.config.devices||{}).sort().forEach(k=>clean.devices[k]=[...(v.config.devices[k]||[])].sort());
    Object.keys(v.config.deviceRules||{}).sort().forEach(k=>clean.deviceRules[k]=v.config.deviceRules[k]);
    Object.keys(v.config.takt||{}).sort().forEach(k=>clean.outsourceRules[k]=normalizeOutsourceRule(v.config,k));
    if(qualityEnabled())Object.keys(v.config.quality||{}).sort().forEach(k=>clean.quality[k]=v.config.quality[k]);
    const route=routes.find(r=>listForRoute(r).includes(v));
    const effective=routeForVariant(route,v);
    clean.tools=effective.structure.map((_,index)=>toolRows(effective,v.config,index)
      .map(row=>JSON.stringify([row.mode,[...row.tools].sort()])).sort());
    clean.processes=routeProcessRows(effective).map(({processCode,processName,standardDuration,required,constraints})=>[processCode,processName,standardDuration,required,constraints]);
    return JSON.stringify(clean);
  }
  function findIdenticalVariant(route,source){return source===baseVariant(route)?null:listForRoute(route).find(v=>v!==source&&configFingerprint(v)===configFingerprint(source))||null}
  function nextVariantCode(route){
    const used=new Set(listForRoute(route).map(v=>v.code));let n=1,code='';
    do{code=`VAR-${route.code.replace(/^RT-/,'')}-${String(n++).padStart(2,'0')}`}while(used.has(code));
    return code;
  }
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
      const display=String(order.c_order_no||order.c_order_display_no||order.c_order_id||'').trim();
      if(!display)return;
      const meta={
        id:String(order.c_order_id||display),
        legacyKey:String(order.legacy_route_order_key||order.c_order_display_no||display),
        route:String(order.c_route_code||order.c_route_id||'').trim(),
        routeId:String(order.c_route_id||'').trim(),
        routeCode:String(order.c_route_code||'').trim(),
        product:masterDisplayName(order.c_product_display_name||order.c_product_name,order.c_product_id),
        productCode:String(order.c_product_id||'').trim(),
        spec:String(order.c_specification||'').trim()||'—',
        status:String(order.c_order_status||'').trim(),
        display
      };
      orderMeta[meta.legacyKey]=meta;
      orderMeta[meta.id]=meta;
      // 工艺配置需要能定位到计划池中的锁定订单；之前这里只收集
      // scheduled/dispatched/completed，导致待排产订单在路线页显示为
      // “当前无排产工单”，用户无法为这张订单找到对应的路线和工时。
      const routeKeys=order.c_route_id?[`id:${order.c_route_id}`]:orderRouteKeys(order).map(key=>`code:${key}`);
      routeKeys.forEach(key=>{
        if(!byRoute.has(key))byRoute.set(key,[]);
        const list=byRoute.get(key);
        if(!list.includes(meta.id))list.push(meta.id);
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
    const steps=(route.structure||[]).map(name=>{
      const processIndex=processes.findIndex((row,i)=>!used.has(i)&&[row.processName,row.name,row.processCode,row.code].some(value=>String(value||'')===String(name)));
      if(processIndex>=0)used.add(processIndex);
      const process=processes[processIndex];
      const code=String(process?.processCode||process?.code||'').trim();
      return {name,code};
    });
    return window.BZRouteFlow.render(steps)||'<span class="tag warn">待补充工序</span>';
  }
  function renderRoutes(){
    const body=$('#processRouteRows'); if(!body)return;
    syncRouteCategories();
    const q=($('#processRouteSearch')?.value||'').trim().toLowerCase(),cat=$('#processRouteCategory')?.value||'';
    const list=routes.filter(r=>(!cat||routeCategoryLabel(r)===cat)&&(!q||[r.code,r.name,r.productId,routeCategoryLabel(r),...r.products,...r.orders.map(orderLabel),...r.structure,...(r.processes||[]).map(p=>p.processCode)].join(' ').toLowerCase().includes(q)));
    const pages=Math.ceil(list.length/routesPerPage);
    routePage=Math.max(1,Math.min(routePage,pages));
    const offset=(routePage-1)*routesPerPage;
    const pager=$('#processRoutePager');
    pager.hidden=pages<=1;
    if(pages>1){
      const select=$('#processRoutePage');
      if(select.options.length!==pages)select.innerHTML=Array.from({length:pages},(_,i)=>`<option value="${i+1}">第 ${i+1} / ${pages} 页</option>`).join('');
      select.value=String(routePage);
      $('#processRoutePrev').disabled=routePage===1;
      $('#processRouteNext').disabled=routePage===pages;
    }
    body.innerHTML=list.slice(offset,offset+routesPerPage).map((r,index)=>{const state=routeStatus(r),category=routeCategoryLabel(r),products=(r.products||[]).length?(r.products||[]).map(p=>`<span class="process-source-chip">${esc(p)}</span>`).join(' '):'<span class="process-muted">暂无关联产品</span>',orders=(r.linkedOrders||r.scheduledOrders||[]),structure=renderRouteStructure(r),routeAction=`<button class="op process-open-route" data-route="${esc(r.id||r.code)}">${r.structure.length?'配置工序属性':'补充工序'}</button>`;return `<tr><td class="process-route-seq">${offset+index+1}</td><td class="process-route-name"><b>${esc(r.name||r.code)}</b><small>${esc(r.code)}${category?` · ${esc(category)}`:''}</small></td><td class="process-route-products">${products}</td><td class="process-structure process-structure-main"><b>${structure}</b></td><td class="process-order-refs"><b>${orders.length} 单</b><small>${orders.length?esc(orders.map(orderLabel).join('、')):'当前无关联生产订单'}</small></td><td><button class="process-count process-view-variants" data-route="${esc(r.id||r.code)}" title="管理该路线的工艺变体">${artificialCount(r)} 个变体</button></td><td><span class="tag ${state.className}">${state.label}</span></td><td><div class="process-route-actions">${routeAction}<button class="op process-view-variants" data-route="${esc(r.id||r.code)}">变体管理</button></div></td></tr>`}).join('')||'<tr><td colspan="8" class="empty-row">暂无符合条件的工艺路线</td></tr>';
    $$('.process-open-route',body).forEach(b=>b.onclick=()=>openRoute(b.dataset.route));
    $$('.process-view-variants',body).forEach(b=>b.onclick=()=>openVariantList(b.dataset.route));
    const total=$('#processRouteCount');
    total.textContent=`${list.length} 条路线`;
    if(routeLoadState==='loading'&&!routes.length){
      total.textContent='加载中…';
      body.innerHTML='<tr><td colspan="8" class="empty-row">正在加载工艺路线…</td></tr>';
    }else if(routeLoadState==='error'){
      total.textContent=routes.length?`${list.length} 条路线 · 刷新失败`:'加载失败';
      if(!routes.length)body.innerHTML='<tr><td colspan="8" class="empty-row">工艺路线加载失败　<button type="button" class="op" id="processRetryRoutes">重试</button></td></tr>';
      const retry=$('#processRetryRoutes');if(retry)retry.onclick=()=>window.BZProcessModel.refresh();
    }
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
    mask.onclick=e=>{if(e.target===mask&&!saving)closePtModal()};mask.classList.add('show');modal.classList.add('show');
  }

  function routeProcessRows(route=currentRoute){
    if(!route)return [];
    return (route.processes?.length?route.processes:(route.structure||[])).map((item,index)=>{
      const row=typeof item==='string'?{processName:item}:item||{};
      const fallbackCode=`OP-${String(index+1).padStart(3,'0')}`;return {...row,processId:row.processId||`${route.id||route.code}-${row.processCode||fallbackCode}`,processCode:row.processCode||fallbackCode,processName:row.processName||row.name||String(item||''),sequenceNo:Number(row.sequenceNo||index+1),required:row.required!==false,standardDuration:Number(row.standardDuration||row.durationMinutes||0),durationUnit:row.durationUnit||'minute',constraints:row.constraints||{}};
    });
  }

  function openProcessStructureEditor(){
    if(!currentRoute)return;
    if(editSnapshot&&!captureStep())return;
    const original=routeProcessRows(currentRoute);
    const catalog=new Map(routes.flatMap(route=>(route.processes||[]).map(p=>[p.processCode,p.processName])));
    const rowHtml=(row,index)=>`<tr data-index="${index}"><td class="seq"></td><td>${row?esc(row.processCode):'<input class="route-process-code" maxlength="128" list="processCatalog" aria-label="工序编码" placeholder="选择或输入编码">'}</td><td>${row?esc(row.processName):'<input class="route-process-name" maxlength="255" aria-label="工序名称" placeholder="工序名称">'}</td><td><button type="button" class="op" data-action="up" aria-label="上移工序">上移</button><button type="button" class="op" data-action="down" aria-label="下移工序">下移</button><button type="button" class="op" data-action="delete">移除</button></td></tr>`;
    showPtModal('管理路线工序',currentVariant.name,`<div class="variant-table-wrap"><table class="variant-table route-process-editor"><thead><tr><th>顺序</th><th>工序编码</th><th>工序名称</th><th>操作</th></tr></thead><tbody id="routeProcessEditorBody">${original.map(rowHtml).join('')}</tbody></table></div><datalist id="processCatalog">${[...catalog].map(([code,name])=>`<option value="${esc(code)}">${esc(name)}</option>`).join('')}</datalist><button type="button" class="outline" id="routeProcessAdd">＋ 新增工序</button>`,[
      {text:'取消',onClick:closePtModal},
      {text:'应用到草稿',primary:true,onClick:()=>{
        const items=[...body.rows].map((row,index)=>{
          const source=original[Number(row.dataset.index)];
          return {...(source||{processId:'op-'+Array.from(crypto.getRandomValues(new Uint32Array(4)),n=>n.toString(16).padStart(8,'0')).join(''),required:true,standardDuration:0,durationUnit:'minute',constraints:{}}),
            processCode:source?.processCode||$('.route-process-code',row).value.trim(),
            processName:source?.processName||$('.route-process-name',row).value.trim(),sequenceNo:index+1};
        });
        if(!items.length){toast('至少保留一道工序');return}
        if(items.some(row=>!row.processCode||!row.processName)){toast('请填写新增工序的编码和名称');return}
        if(!editSnapshot)enterEdit();
        const added=items.find(row=>!original.some(old=>old.processId===row.processId));
        const previous=currentRoute.processes?.[selectedStepIndex]?.processId;
        currentRoute=withProcesses(currentRoute,items);
        currentVariant.config=mergeConfigDefaults(currentRoute,currentVariant.config);
        selectedStepIndex=Math.max(0,items.findIndex(row=>row.processId===(added?.processId||previous)));
        currentStep=currentRoute.structure[selectedStepIndex];
        closePtModal();renderRouteWorkbench();toast('工序已加入草稿，可继续配置节拍或保存工艺配置');
      }}
    ]);
    const body=$('#routeProcessEditorBody');
    const options=$('#processCatalog');
    window.BZApi.request('/aps/processes').then(({items})=>{
      if(!options.isConnected)return;
      for(const item of items||[])catalog.set(item.c_process_code,item.c_process_name);
      options.innerHTML=[...catalog].map(([code,name])=>`<option value="${esc(code)}">${esc(name)}</option>`).join('');
    }).catch(()=>{}); // Manual entry and the already loaded route catalog remain available.
    function renumber(){
      [...body.rows].forEach((row,i)=>{
        $('.seq',row).textContent=i+1;
        $('[data-action="up"]',row).disabled=i===0;
        $('[data-action="down"]',row).disabled=i===body.rows.length-1;
      });
    }
    body.onclick=e=>{
      const btn=e.target.closest('[data-action]');if(!btn)return;
      const row=btn.closest('tr');
      if(btn.dataset.action==='up'&&row.previousElementSibling)body.insertBefore(row,row.previousElementSibling);
      if(btn.dataset.action==='down'&&row.nextElementSibling)body.insertBefore(row.nextElementSibling,row);
      if(btn.dataset.action==='delete')row.remove();
      renumber();
    };
    body.oninput=e=>{if(e.target.matches('.route-process-code')&&catalog.has(e.target.value))$('.route-process-name',e.target.closest('tr')).value=catalog.get(e.target.value)};
    $('#routeProcessAdd').onclick=()=>{body.insertAdjacentHTML('beforeend',rowHtml(null,-1));renumber();$('.route-process-code',body.lastElementChild).focus()};
    renumber();
  }

  function variantAttributeSummary(v,route){
    route=routeForVariant(route,v);
    const device=route.structure.flatMap(step=>v.config?.devices?.[step]||[])[0]||'';
    const toolCode=route.structure.flatMap((_,index)=>toolRows(route,v.config,index).flatMap(row=>row.tools))[0];
    const tool=toolCode?toolByCode(toolCode):null;
    return [device,tool?.name].filter(Boolean).join(' · ')||'待维护';
  }
  function variantCompleteness(v,route){
    route=routeForVariant(route,v);
    const done=route.structure.filter((step,index)=>rateParts(readTakt(route,v.config,index)).rate>0&&(v.config?.devices?.[step]||[]).length).length;
    return `${done}/${route.structure.length}`;
  }
  function showVariantProducts(routeCode,variantCode){
    const route=routes.find(r=>r.id===routeCode||r.code===routeCode),v=route&&listForRoute(route).find(x=>x.code===variantCode);if(!route||!v)return;
    const rows=(v.products||[]).map((product,i)=>{const refs=orderRefs(route,v).filter(o=>orderMeta[o]?.product===product);return `<tr><td>${i+1}</td><td><b>${esc(product)}</b><small>${esc(v.spec||'—')}</small></td><td>${refs.length?refs.map(o=>`<span class="process-order-chip">${esc(orderLabel(o))}</span>`).join(''):'<span class="variant-empty">当前无工单引用</span>'}</td></tr>`}).join('')||'<tr><td colspan="3">暂无关联产品</td></tr>';
    showPtModal('关联产品',`${v.code} · ${v.name}`,`<div class="variant-table-wrap"><table class="variant-table"><thead><tr><th>序号</th><th>产品 / 规格</th><th>当前排产工单</th></tr></thead><tbody>${rows}</tbody></table></div><div class="variant-rule-note"><b>关联口径：</b>产品引用完整的标准/变体工艺配置；博众APS仅将设备、节拍、工装和换型时间用于设备级排程，不安排人员。</div>`,[{text:'关闭',primary:true,onClick:closePtModal}]);
  }
  function renderVariantPage(route=currentRoute){
    const host=$('#processVariantWorkbench');if(!host||!route)return;
    route=routes.find(r=>r.id===route.id)||route;
    const rows=listForRoute(route),base=baseVariant(route);
    $('#processVariantPath').textContent=`${route.code} ${route.name}`;
    $('#processVariantStrip').innerHTML=`<div><span>路线结构</span><b title="${esc(route.structure.join(' → '))}">${esc(route.structure.join(' → '))}</b></div><div><span>完整变体</span><b>${rows.length} 个</b></div><div><span>关联产品</span><b>${new Set(rows.flatMap(v=>v.products||[])).size} 个</b></div><div><span>排产取用</span><b>订单绑定变体优先</b></div>`;
    $('#processVariantTotal').textContent=`${rows.length} 条`;
    $('#processVariantRows').innerHTML=rows.map(v=>`<tr><td class="process-variant-main"><b>${esc(v.code)}</b><small>${esc(v.name)} · ${esc(v.version||'V1.0')}</small>${v===base?'<span class="process-variant-base">标准配置</span>':''}${v.mergeReviewPending?'<span class="process-variant-review">待合并复核</span>':''}</td><td class="process-variant-config"><b>${esc(variantAttributeSummary(v,route))}</b><small>${esc(v!==base?routeForVariant(route,v).structure.join(' → '):v.note||variantConfigSummary(v))}</small></td><td class="process-variant-products"><button type="button" data-products-route="${esc(route.id||route.code)}" data-products-variant="${esc(v.code)}">${(v.products||[]).length} 个产品</button><small>${esc(v.spec||'—')}</small></td><td class="process-variant-orders">${orderRefs(route,v).length?orderRefs(route,v).map(o=>`<span class="process-order-chip">${esc(orderLabel(o))}</span>`).join(''):'<span class="process-variant-empty">当前无引用</span>'}</td><td><b>${variantCompleteness(v,route)}</b></td><td><span class="tag ok">${esc(v.state||'已确认')}</span></td><td><div class="process-variant-actions"><button class="op variant-open-config" data-route="${esc(route.id||route.code)}" data-variant="${esc(v.code)}" type="button">查看配置</button>${v!==base?`<button class="op variant-bind-orders" data-variant="${esc(v.code)}">关联订单</button>`:''}<button class="op secondary variant-products" data-route="${esc(route.id||route.code)}" data-variant="${esc(v.code)}" type="button">关联产品</button>${v.mergeReviewPending?`<button class="op variant-review-merge" data-route="${esc(route.id||route.code)}" data-variant="${esc(v.code)}" type="button">处理合并</button>`:''}</div></td></tr>`).join('');
    $$('.variant-open-config',host).forEach(btn=>btn.onclick=()=>openRoute(btn.dataset.route,btn.dataset.variant,'variants'));
    $$('.variant-bind-orders',host).forEach(btn=>btn.onclick=()=>manageVariantOrders(route,rows.find(v=>v.code===btn.dataset.variant)));
    $$('.variant-products',host).forEach(btn=>btn.onclick=()=>showVariantProducts(btn.dataset.route,btn.dataset.variant));
    $$('[data-products-route]',host).forEach(btn=>btn.onclick=()=>showVariantProducts(btn.dataset.productsRoute,btn.dataset.productsVariant));
    $$('.variant-review-merge',host).forEach(btn=>btn.onclick=()=>{const r=routes.find(x=>x.id===btn.dataset.route||x.code===btn.dataset.route),v=r&&listForRoute(r).find(x=>x.code===btn.dataset.variant),dup=v&&findIdenticalVariant(r,v);if(dup)promptIdenticalMerge(r,v,dup);else toast('当前已不存在完全相同的变体')});
  }

  function openVariantList(code){
    const route=routes.find(r=>r.id===code||r.code===code);if(!route)return;
    if(editSnapshot){toast('请先保存或取消当前工艺配置');return}
    currentRoute=route;currentVariant=baseVariant(route);selectedStepIndex=0;currentStep=route.structure[0];currentReturnView='variants';
    $('#processRoutePanel')?.classList.add('hide');$('#processModelWorkbench')?.classList.remove('show');$('#processVariantWorkbench')?.classList.add('show');
    setProcessCrumb(`基础数据 / 产品排产工艺 / ${route.name}`);renderVariantPage(route);setTimeout(()=>$('#processVariantWorkbench')?.scrollIntoView({block:'start',behavior:'smooth'}),0);
  }

  function openRoute(code,variantCode,fromView='routes'){
    currentRoute=routes.find(r=>r.id===code||r.code===code)||routes[0];
    currentVariant=listForRoute(currentRoute).find(v=>v.code===variantCode)||baseVariant(currentRoute);
    currentRoute=routeForVariant(currentRoute,currentVariant);contextOrderId='';
    selectedStepIndex=0;currentStep=currentRoute.structure[0];editSnapshot=null;currentReturnView=fromView;
    $('#processRoutePanel')?.classList.add('hide');$('#processVariantWorkbench')?.classList.remove('show');$('#processModelWorkbench')?.classList.add('show');
    const back=$('#processBackBtn');if(back)back.textContent=fromView==='variants'?'‹ 返回变体列表':'‹ 返回路线列表';
    setProcessCrumb(`基础数据 / 产品排产工艺 / ${currentRoute.name} / ${currentVariant.name}`);renderRouteWorkbench();setEdit(false);setTimeout(()=>$('#processModelWorkbench')?.scrollIntoView({block:'start',behavior:'smooth'}),0);
  }
  function focusProcessConfig(tab){
    const fields={takt:'#processTaktMetrics',devices:'#processDeviceList',tools:'#processToolRequirementBody',outsource:'#processOutsourceBody'};
    requestAnimationFrame(()=>{
      const field=$(fields[tab]||'#processStepTitle');
      field?.scrollIntoView({block:'center'});
      field?.querySelector('input,select,button')?.focus();
    });
  }
  async function openRouteAtStep(routeKey,variantCode,processCode,processName,orderId,tab,processId){
    if(saving)throw new Error('工艺配置正在保存，请稍后重试');
    if(editSnapshot){
      if(formChanged||changeRows(editSnapshot,currentVariant.config).length||!same(sourceProcesses,routeProcessRows(currentRoute))){
        const master=savedRoute(),step=currentRoute.processes?.[selectedStepIndex];
        const sameRoute=master&&(master.id===routeKey||master.code===routeKey);
        const sameVariant=sameRoute&&(variantCode||variantForOrder(orderId,master)?.code)===currentVariant.code;
        const sameStep=processId?step?.processId===processId:processCode?step?.processCode===processCode:currentStep===processName;
        if(sameVariant&&(tab==='structure'||sameStep)){
          setEdit(true);
          if(tab==='structure'){
            if(!$('#ptModal.show'))openProcessStructureEditor();
          }else focusProcessConfig(tab);
          return true;
        }
        throw Object.assign(new Error('另一项工艺配置还有未保存的修改，请先保存或取消。'),{code:'PROCESS_DRAFT_OPEN'});
      }
      cancelEdit();
    }
    const findRoute=()=>routes.find(r=>r.id===routeKey)
      || (orderId && routeForOrder(String(orderId)))
      || (routeKey && routes.find(r=>r.code===routeKey || r.routeCode===routeKey));
    let route=findRoute();
    if(!route || tab){
      await ((masterSession===sessionToken() && pendingMasterLoad) || window.BZProcessModel.refresh());
      route=findRoute();
    }
    if(!route)throw new Error('未找到该订单对应的工艺路线，请核对订单的路线绑定');
    if(!$('#process.show'))return false;
    const variant=variantCode ? listForRoute(route).find(v=>v.code===variantCode) : variantForOrder(orderId,route);
    if(!variant)throw new Error('该工艺变体已变更，请重新校验');
    const effective=routeForVariant(route,variant);
    let index=effective.processes?.findIndex(row=>processId && row.processId===processId) ?? -1;
    if(processId&&index<0&&tab!=='structure')throw new Error('该路线版本中的工序已变更，请重新检查');
    if(index<0 && processCode)index=effective.processes?.findIndex(row=>row.processCode===processCode) ?? -1;
    if(index<0 && processName)index=effective.structure.indexOf(processName);
    if(index<0 && (processCode || processName) && tab!=='structure')throw new Error('该工序已变更，请重新校验');
    openRoute(route.id||route.code,variant?.code,'routes');
    contextOrderId=orderMeta[orderId]?.id||'';
    selectedStepIndex=Math.max(0,index);
    currentStep=currentRoute.structure[selectedStepIndex];
    renderRouteWorkbench();
    if(tab==='structure')openProcessStructureEditor();
    else if(tab){
      enterEdit();
      focusProcessConfig(tab);
    }
    return true;
  }
  function renderRouteWorkbench(){
    const title=$('#processRouteTitle'),sub=$('#processRouteSub');if(title)title.textContent=currentRoute.name;if(sub)sub.textContent=`${currentRoute.code} · 当前配置：${currentVariant.name}（${currentVariant.code}） · 变体由人工确认`;
    const flow=$('#processRouteFlow');if(flow)flow.innerHTML=renderRouteStructure(currentRoute);
    const steps=$('#processStepList');if(steps)steps.innerHTML=currentRoute.structure.map((x,i)=>{const complete=(currentVariant.config.devices[x]||[]).length>0;return `<button class="process-step-btn ${i===selectedStepIndex?'on':''}" data-step="${esc(x)}" data-index="${i}"><i>${String(i+1).padStart(2,'0')}</i><b>${esc(x)}</b><em class="${complete?'':'warn'}">${complete?'已建模':'待补充'}</em></button>`}).join('');
    $$('.process-step-btn',steps).forEach(b=>b.onclick=()=>{if(editSnapshot&&!captureStep())return;selectedStepIndex=Number(b.dataset.index);currentStep=b.dataset.step;renderRouteWorkbench()});
    renderStep();
  }

  function deviceSelectHtml(id,options,value,placeholder){return `<select id="${id}"><option value="">${esc(placeholder||'无需选择')}</option>${options.map(d=>`<option value="${esc(d)}" ${d===value?'selected':''}>${esc(d)}</option>`).join('')}</select>`}
  function deviceAvailabilityReasons(device){
    const reasons=[];
    if(!device.enabled)reasons.push('已停用');
    else if(device.status!=='available')reasons.push(device.status==='maintenance'?'维修中':device.status==='offline'?'已关机':'设备状态不可排产');
    if(!device.workshopConfigured)reasons.push('未配置所属车间');
    return reasons;
  }
  function deviceRosterContent(rows,effective,mode){
    const inRule=new Set(effective);
    let enabledInRule=0;
    const items=rows.map(device=>{
      const selected=inRule.has(deviceLabel(device));
      const reasons=deviceAvailabilityReasons(device);
      if(selected&&!reasons.length)enabledInRule++;
      const label=reasons.join('、')||(selected?'':mode==='排除设备'?'已排除':'未选用');
      const status=label?`<span class="device-roster-status">${esc(label)}</span>`:'';
      return `<li><div><b>${esc(device.name)}</b><small>${esc(device.code)}</small></div>${status}</li>`;
    }).join('');
    return `<summary>
      <span class="device-roster-count"><span>规则内可用设备</span><strong>${enabledInRule} 台</strong><small>${rows.length} 台匹配工序</small></span>
    </summary><ul aria-label="匹配工序的设备" tabindex="0">${items}</ul>`;
  }
  function deviceRuleHtml(rows,rule,effective,editing){
    if(!rows.length)return '<div class="process-change-rule">“设备与能力”尚未绑定该工序的设备。</div>';
    const roster=`<details class="device-roster" open>${deviceRosterContent(rows,effective,rule.mode)}</details>`;
    if(!editing)return `<div class="process-device-rule-card">${roster}
      <div class="process-device-read-row"><span>使用范围</span><b>${esc(rule.mode)}</b></div>
      <div class="process-device-read-row"><span>首选设备</span><b>${esc(rule.preferred||'无首选')}</b></div>
    </div>`;
    const all=rows.map(deviceLabel),picked=(rule.devices||[]).filter(device=>all.includes(device));
    return `<div class="process-device-rule-card">${roster}
      <label><span>使用范围</span><select id="editDeviceRuleMode">${['不限设备','限定设备','排除设备'].map(mode=>`<option ${mode===rule.mode?'selected':''}>${mode}</option>`).join('')}</select></label>
      <label><span></span>${deviceSelectHtml('editRuleDevice1',all,picked[0],'无需选择')}</label>
      <label><span></span>${deviceSelectHtml('editRuleDevice2',all,picked[1],'无需选择')}</label>
      <label><span>首选设备</span>${deviceSelectHtml('editPreferredDevice',effective,rule.preferred,'无首选')}</label>
      <label><span>规则说明</span><input id="editDeviceRuleNote" value="${esc(rule.note||'')}" placeholder="没有可不填"></label>
    </div>`;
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
    return `<div class="outsource-rule-editor"><div class="outsource-rule-callout"><b>排产使用边界</b><span>可委外优先安排厂内按期交付；厂内排不及时才考虑外协。必须委外按填写的提前期预计回厂。实际发出仍需授权确认。</span></div><div class="outsource-rule-form"><label><span>加工方式</span><select id="editOutsourceMode"><option ${mode==='自制'?'selected':''}>自制</option><option ${mode==='可委外'?'selected':''}>可委外</option><option ${mode==='必须委外'?'selected':''}>必须委外</option></select></label><label><span>委外提前期</span><div class="process-input-unit"><input id="editOutsourceLeadTime" type="number" min="0" step="0.5" value="${esc(rule.leadTimeDays||0)}"><span>天</span></div></label><label><span>可承接能力</span><div class="process-input-unit"><input id="editOutsourceCapacity" type="number" min="0" step="1" value="${esc(rule.capacityPerDay||0)}"><span>件/日</span></div></label><label><span>单次委外上限</span><div class="process-input-unit"><input id="editOutsourceMaxQty" type="number" min="0" step="1" value="${esc(rule.maxQty||0)}"><span>件</span></div></label><label class="full"><span>备注</span><textarea id="editOutsourceNote" placeholder="填写加工类型适用场景、交接要求或例外条件">${esc(rule.note||'')}</textarea></label><label class="outsource-approval full"><input id="editOutsourceApproval" type="checkbox" checked disabled><span>实际发出前须由授权用户确认委外数量和交期</span></label></div></div>`;
  }
  function bindOutsourceRuleEditor(){
    const mode=$('#editOutsourceMode'),external=['#editOutsourceLeadTime','#editOutsourceCapacity','#editOutsourceMaxQty'].map(s=>$(s)).filter(Boolean);
    if(!mode)return;
    const sync=()=>{const own=mode.value==='自制';external.forEach(el=>{el.disabled=own;el.classList.toggle('outsource-disabled',own)});};
    mode.onchange=sync;sync();
  }
  function bindDeviceRuleEditor(rows){
    const mode=$('#editDeviceRuleMode');
    if(!mode)return;
    const selects=[$('#editRuleDevice1'),$('#editRuleDevice2')],preferred=$('#editPreferredDevice');
    const all=rows.map(deviceLabel),roster=$('#processDeviceList .device-roster');
    function sync(){
      const unlimited=mode.value==='不限设备';
      selects.forEach((select,index)=>{
        select.disabled=unlimited;
        select.closest('label').hidden=unlimited;
        select.previousElementSibling.textContent=`${mode.value} ${index+1}`;
        if(unlimited)select.value='';
      });
      const valid=devicesForRule(all,{mode:mode.value,devices:selects.map(select=>select.value)});
      const previous=preferred.value;
      preferred.innerHTML=`<option value="">无首选</option>${valid.map(item=>`<option value="${esc(item)}">${esc(item)}</option>`).join('')}`;
      preferred.value=valid.includes(previous)?previous:'';
      roster.innerHTML=deviceRosterContent(rows,valid,mode.value);
    }
    [mode,...selects].forEach(select=>select.onchange=sync);
    sync();
  }
  function toolSupportsProcess(tool,name,code){
    return tool.processCodes.includes(code)||tool.processCodes.includes(name)||(!code&&tool.processNames.includes(name));
  }
  function currentStepToolOptions(){
    const code=currentRoute.processes?.[selectedStepIndex]?.processCode;
    return toolResources.filter(tool=>toolSupportsProcess(tool,currentStep,code));
  }
  function toolName(key){
    const tool=toolByCode(key);
    return tool?`${tool.code} · ${tool.name}`:key;
  }
  function toolSelect(mode,keys){
    const available=currentStepToolOptions();
    const selectedMasters=new Set(keys.map(toolByCode).filter(Boolean));
    const options=[...keys,...available.filter(tool=>!selectedMasters.has(tool)).map(tool=>tool.code)];
    const group=mode==='OR';
    return `<select class="process-tool-resource" aria-label="${group?'备选工装（可多选）':'指定工装'}" ${group?'multiple size="3"':''}>
      ${group?'':'<option value="">请选择工装</option>'}${options.map(key=>`<option value="${esc(key)}" ${keys.includes(key)?'selected':''}>${esc(toolName(key))}</option>`).join('')}</select>${group?'<small class="process-tool-multiselect-help">按住 Ctrl 或 ⌘ 可多选</small>':''}`;
  }
  function toolType(keys){
    return [...new Set(keys.map(key=>toolByCode(key)?.type).filter(Boolean))].join('、')||'—';
  }
  function toolRowHtml(row,editing){
    const group=row.mode==='OR';
    const mode=editing?`<select class="process-tool-mode" aria-label="资源选择方式"><option value="AND">指定工装</option><option value="OR" ${group?'selected':''}>组内任选</option></select>`:group?'组内任选':'指定工装';
    const refs=editing?toolSelect(row.mode,row.tools):row.tools.map(key=>esc(toolName(key))).join(' 或 ');
    const action=editing?'<button class="tool-row-delete" type="button">删除</button>':row.tools.filter(toolByCode).map(key=>`<button class="op process-jump-tool" data-tool="${esc(key)}" type="button">${group?esc(toolByCode(key).code):'工装主档'}</button>`).join(' ');
    return `<tr data-tool-req-row><td class="process-tool-type">${esc(toolType(row.tools))}</td><td>${mode}</td><td>${refs}</td><td>1</td><td>整个工序</td><td>${action}</td></tr>`;
  }
  const noToolRow='<tr class="process-tool-empty-row"><td colspan="6">当前工序未配置工装。</td></tr>';
  function renderToolRequirements(rows,editing){
    const add=editing?'<div class="tooling-card-title"><button class="small-btn primary" id="processAddToolRequirement" type="button">＋ 添加工装</button></div>':'';
    return `${add}<div class="tool-requirement-table-wrap"><table class="tool-requirement-table optional-tool-table"><thead><tr><th>工装类型</th><th>资源选择方式</th><th>工装资源</th><th>数量</th><th>使用阶段</th><th>操作</th></tr></thead><tbody id="processToolRequirementBody">${rows.map(row=>toolRowHtml(row,editing)).join('')||noToolRow}</tbody></table></div>`;
  }
  function selectedTools(select){return [...select.selectedOptions].map(option=>option.value).filter(Boolean)}
  function bindToolRequirementEditor(){
    const body=$('#processToolRequirementBody');
    $('#processAddToolRequirement').onclick=()=>{
      $('.process-tool-empty-row',body)?.remove();
      body.insertAdjacentHTML('beforeend',toolRowHtml({mode:'AND',tools:[]},true));
      $('.process-tool-resource',body.lastElementChild).focus();
    };
    body.onclick=event=>{
      const remove=event.target.closest('.tool-row-delete');
      if(!remove)return;
      remove.closest('tr').remove();
      if(!body.rows.length)body.innerHTML=noToolRow;
    };
    body.onchange=event=>{
      const row=event.target.closest('tr');
      let select=$('.process-tool-resource',row);
      if(event.target.matches('.process-tool-mode')){
        const mode=event.target.value,keys=selectedTools(select);
        select.parentElement.innerHTML=toolSelect(mode,mode==='OR'?keys:keys.slice(0,1));
        select=$('.process-tool-resource',row);
      }
      $('.process-tool-type',row).textContent=toolType(selectedTools(select));
    };
  }
  function saveToolSelection(draft){
    const rows=$$('#processToolRequirementBody [data-tool-req-row]').map(row=>({
      mode:$('.process-tool-mode',row).value,tools:selectedTools($('.process-tool-resource',row))
    })).filter(row=>row.tools.length);
    if(same(toolRows(currentRoute,draft,selectedStepIndex),rows))return;
    const code=currentRoute.processes[selectedStepIndex]?.processCode;
    const key=code&&(Object.hasOwn(draft.tools,code)||currentRoute.structure.indexOf(currentStep)!==currentRoute.structure.lastIndexOf(currentStep))
      ?code:currentStep;
    const toolIds=[...new Set(rows.filter(row=>row.mode!=='OR').flatMap(row=>row.tools))];
    const toolGroups=rows.filter(row=>row.mode==='OR');
    draft.tools[key]=toolGroups.length?{toolIds,toolGroups}:toolIds;
  }
  function renderStep(){
    formChanged=false;
    const empty=!currentRoute.structure.length;
    $('.process-config-grid').hidden=empty;
    $('#processEditConfig').disabled=empty;
    if(empty){$('#processStepTitle').textContent='暂无工序';$('#processStepState').textContent='待补充';return}
    const takt=readTakt(currentRoute,currentVariant.config,selectedStepIndex),rule=normalizeDeviceRule(currentVariant.config,currentStep),outsourceRule=normalizeOutsourceRule(currentVariant.config,currentStep),deviceRows=matchedDeviceRows(currentStep),devs=devicesForRule(deviceRows.map(deviceLabel),rule),editing=!!editSnapshot;
    currentVariant.config.devices[currentStep]=devs.slice();currentVariant.config.outsourceRules=currentVariant.config.outsourceRules||{};currentVariant.config.outsourceRules[currentStep]=outsourceRule;
    const available=deviceRows.some(device=>devs.includes(deviceLabel(device))&&!deviceAvailabilityReasons(device).length);
    $('#processStepTitle').textContent=currentStep;$('#processStepState').textContent=available?'已配置设备':'设备待补充';$('#processStepState').className=`tag ${available?'ok':'warn'}`;
    const {rate,unit}=rateParts(takt);
    const prep=takt.prep==null?null:Number(takt.prep);
    $('#processTaktMetrics').innerHTML=editing
      ? `<label class="process-takt-config-field"><span>标准节拍</span><input id="editStepRate" type="number" min="0" step="any" value="${rate||''}" placeholder="未设置"><i>${esc(unit)}/小时</i></label>
         <label class="process-takt-config-field"><span>工序准备时间</span><input id="editStepPrep" type="number" min="0" step="1" value="${prep??''}" placeholder="未设置"><i>分钟</i></label>`
      : `<div class="process-takt-focus-item"><span>标准节拍</span><b>${esc(taktLabel(takt))}</b></div>
         <div class="process-takt-focus-item"><span>工序准备时间</span><b>${prep==null?'未设置':`${prep} 分钟`}</b></div>`;
    $('#processDeviceList').innerHTML=deviceRuleHtml(deviceRows,rule,devs,editing);
    const outsourceBody=$('#processOutsourceBody');if(outsourceBody)outsourceBody.innerHTML=editing?editOutsourceHtml(outsourceRule):outsourceViewHtml(outsourceRule);
    const qCard=$('#processQualityCard'),qBody=$('#processQualityBody'),q=currentVariant.config.quality?.[currentStep]||{thresholdSource:'继承系统默认',defectThreshold:defaultQualityThreshold()},qualityOn=qualityEnabled(),configGrid=$('.process-config-grid');
    if(configGrid)configGrid.classList.toggle('has-quality',qualityOn);
    if(qCard)qCard.style.display=qualityOn?'':'none';
    if(qBody&&qualityOn)qBody.innerHTML=editing?`<div class="quality-config-grid"><label><span>阈值来源</span><select id="editThresholdSource"><option ${q.thresholdSource!=='单独设置'?'selected':''}>继承系统默认</option><option ${q.thresholdSource==='单独设置'?'selected':''}>单独设置</option></select></label><label><span>工序阈值</span><div class="process-input-unit"><input id="editDefectThreshold" type="number" min="0" max="100" step="0.1" value="${esc(q.thresholdSource==='单独设置'?q.defectThreshold:defaultQualityThreshold())}"><span>%</span></div></label><p>继承系统默认时使用排产参数中的 ${defaultQualityThreshold()}%；单独设置优先于系统默认，用于质量补产判断。</p></div>`:`<div class="quality-view-grid"><div><small>阈值来源</small><b>${esc(q.thresholdSource||'继承系统默认')}</b></div><div><small>有效不良率阈值</small><b>${q.thresholdSource==='单独设置'?Number(q.defectThreshold||0):defaultQualityThreshold()}%</b></div></div><div class="quality-card-note">仅在“排产参数 → 质量补产”开启时参与排产条件；关闭后本卡片隐藏且阈值不参与计算。</div>`;
    $('#processToolList').innerHTML=renderToolRequirements(toolRows(currentRoute,currentVariant.config,selectedStepIndex),editing);
    if(editing){bindToolRequirementEditor();bindDeviceRuleEditor(deviceRows);bindOutsourceRuleEditor();}
    $$('.process-jump-tool').forEach(button=>button.onclick=async()=>{
      const tool=toolByCode(button.dataset.tool);
      document.querySelector('[data-page="tooling"]')?.click();
      try{
        if(window.JGTooling)await window.JGTooling.openConfiguration({id:tool.id,code:tool.code});
        else openTool(tool.code);
      }catch(error){toast(error.message||'工装主档打开失败')}
    });
    $('#processChangeRule').innerHTML=`<b>切换/调机时间计算：</b>每道厂内任务按本工序的准备时间预留设备，再按标准节拍计算加工时间。设备调试和工装换型按实际切换条件另计。`;
  }
  function setEdit(on){
    const repairing=window.BZEngineIssues?.target?.kind==='process';
    $('#processSaveConfig').textContent=repairing?'保存并返回':'保存配置';
    $('#processCancelConfig').textContent=repairing?'取消并返回':'取消';
    const main=$('#processModelMain');main?.classList.toggle('process-editing',on);$('#processEditConfig').style.display=on?'none':'';$('#processSaveConfig').style.display=on?'':'none';$('#processCancelConfig').style.display=on?'':'none'}

  function compactValue(type,value){
    if(type==='takt')return `${taktLabel(value||{})} · 准备 ${value?.prep==null?'未设置':`${Number(value.prep)} 分钟`}`;
    if(type==='devices')return (value||[]).join('、')||'未配置';
    if(type==='deviceRule')return `${value?.mode||'不限设备'}${value?.devices?.length?`：${value.devices.join('、')}`:''}${value?.preferred?`；首选 ${value.preferred}`:''}`;
    if(type==='outsource')return outsourceRuleSummary(value);
    if(type==='quality')return `${value?.thresholdSource||'继承系统默认'} · ${value?.defectThreshold??defaultQualityThreshold()}%`;
    return String(value??'—');
  }
  function changeRows(before,after){
    const rows=[];
    currentRoute.structure.forEach((step,index)=>{
      const oldTakt=readTakt(currentRoute,before,index),newTakt=readTakt(currentRoute,after,index);
      if(!same(oldTakt,newTakt))rows.push({step,field:'节拍/准备时间',before:compactValue('takt',oldTakt),after:compactValue('takt',newTakt)});
      if(!same(before.devices[step],after.devices[step]))rows.push({step,field:'候选设备',before:compactValue('devices',before.devices[step]),after:compactValue('devices',after.devices[step])});
      if(!same(before.deviceRules?.[step],after.deviceRules?.[step]))rows.push({step,field:'设备使用规则',before:compactValue('deviceRule',before.deviceRules?.[step]),after:compactValue('deviceRule',after.deviceRules?.[step])});
      if(!same(normalizeOutsourceRule(before,step),normalizeOutsourceRule(after,step)))rows.push({step,field:'委外规则',before:compactValue('outsource',normalizeOutsourceRule(before,step)),after:compactValue('outsource',normalizeOutsourceRule(after,step))});
      if(qualityEnabled()&&!same(before.quality?.[step],after.quality?.[step]))rows.push({step,field:'不良率阈值',before:compactValue('quality',before.quality?.[step]),after:compactValue('quality',after.quality?.[step])});
      const oldTools=toolRows(currentRoute,before,index),newTools=toolRows(currentRoute,after,index);
      if(!same(oldTools,newTools))rows.push({step,field:'工装资源',before:toolSummary(oldTools),after:toolSummary(newTools)});
    });
    return rows;
  }
  function collectDraft(){
    const draft=clone(currentVariant.config);
    if(!formChanged||!currentStep)return draft;
    const oldTakt=readTakt(currentRoute,draft,selectedStepIndex), oldRate=rateParts(oldTakt);
    const rateInput=$('#editStepRate'),prepInput=$('#editStepPrep');
    const rate=rateInput.valueAsNumber;
    const prep=prepInput.value===''&&oldTakt.prep==null?(rate>0?0:null):prepInput.valueAsNumber;
    if(rateInput.validity.badInput||((oldRate.rate||rateInput.value)&&!(Number.isFinite(rate)&&rate>0))){
      toast('标准节拍必须大于 0');rateInput.focus();return null;
    }
    if(prepInput.validity.badInput||(prep!==null&&(!Number.isFinite(prep)||prep<0))){toast('工序准备时间须为非负分钟数');prepInput.focus();return null}
    if((rate||0)!==oldRate.rate||prep!==(oldTakt.prep==null?null:Number(oldTakt.prep))){
      const key=taktKey(currentRoute,selectedStepIndex);
      const code=currentRoute.processes?.[selectedStepIndex]?.processCode;
      const storageKey=code&&Object.hasOwn(draft.takt,code)?code:key;
      draft.takt[storageKey]={rate:rate?`${rate} ${oldRate.unit}/小时`:'',prep,configured:true};
    }
    draft.deviceRules=draft.deviceRules||{};draft.quality=draft.quality||{};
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
    saveToolSelection(draft);
    if(qualityEnabled()){
      const thresholdSource=$('#editThresholdSource')?.value||'继承系统默认',defectThreshold=thresholdSource==='单独设置'?Number($('#editDefectThreshold')?.value||0):defaultQualityThreshold();
      if(defectThreshold<0||defectThreshold>100){toast('不良率阈值需在 0%~100% 之间');return null}
      draft.quality[currentStep]={thresholdSource,defectThreshold};
    }
    return draft;
  }
  function enterEdit(){
    editSnapshot=clone(currentVariant.config);
    sourceProcesses=clone(routeProcessRows(currentRoute));
    currentVariant=clone(currentVariant);
    currentRoute=withProcesses(currentRoute,clone(sourceProcesses));
    setEdit(true);renderStep();
  }
  function captureStep(){
    const config=collectDraft();
    if(!config)return false;
    currentVariant.config=config;formChanged=false;return true;
  }
  function cancelEdit(){
    const master=savedRoute();
    currentVariant=listForRoute(master).find(v=>v.code===currentVariant.code);
    currentRoute=routeForVariant(master,currentVariant);
    selectedStepIndex=Math.min(selectedStepIndex,Math.max(0,currentRoute.structure.length-1));
    currentStep=currentRoute.structure[selectedStepIndex];
    editSnapshot=null;sourceProcesses=null;setEdit(false);renderRouteWorkbench();
  }

  function normalizeVariants(master,stored){
    variants[master.id||master.code]=stored.length?stored:[standardVariant(master,`VAR-${master.code}-STD`)];
    stored.forEach(v=>{v.config=mergeConfigDefaults(routeForVariant(master,v),v.config)});
  }
  async function persistRoute(master,list,standard,structureManaged,activeCode,writeStandard=false){
    if(saving)return false;
    const refreshed=routes.find(r=>r.id===master.id);
    if(!refreshed||refreshed.configRevision!==master.configRevision){toast('工艺配置已更新，请重新打开后保存');return false}
    master=refreshed;
    saving=true;
    const session=sessionToken();
    const buttons=$$('#ptModal footer button');buttons.forEach(b=>b.disabled=true);
    try{
      for(const variant of list.slice(1)){
        variant.orders=[...new Set((variant.orders||[]).map(key=>orderMeta[key]?.routeId===master.id?orderMeta[key].id:key))];
      }
      const payload={writeStandard,expectedRevision:master.configRevision||0,
        routeData:{structureManaged,structure:standard.map(p=>p.processName),processes:standard,variants:list,allowIncomplete:true}};
      const ticket=window.BZEngineIssues?.capture('process',master.id,currentRoute?.processes?.[selectedStepIndex]?.processCode,activeCode,currentRoute?.processes?.[selectedStepIndex]?.processId);
      const result=await window.BZApi.request(`/aps/routes/${encodeURIComponent(master.id)}`,{method:'PUT',body:JSON.stringify(payload)});
      if(session!==sessionToken())return false;
      const data=result.routeData;
      ++masterDataRefreshSeq;routeLoadState='ready';
      Object.assign(master,{processes:data.processes,structure:data.structure,configRevision:data.configRevision,
        structureManaged:data.structureManaged,variants:data.variants});
      normalizeVariants(master,data.variants);syncVariantCounts();
      currentVariant=listForRoute(master).find(v=>v.code===activeCode)||baseVariant(master);
      currentRoute=routeForVariant(master,currentVariant);
      selectedStepIndex=Math.min(selectedStepIndex,Math.max(0,currentRoute.structure.length-1));
      currentStep=currentRoute.structure[selectedStepIndex];
      sourceProcesses=null;editSnapshot=null;setEdit(false);closePtModal();
      renderRoutes();renderRouteWorkbench();renderVariantPage(master);
      setProcessCrumb(`基础数据 / 产品排产工艺 / ${master.name} / ${currentVariant.name}`);
      window.dispatchEvent(new CustomEvent('bz:backend-refresh'));
      window.BZEngineIssues?.saved(ticket);
      return true;
    }catch(error){toast(error.message||'工艺配置保存失败');return false}
    finally{saving=false;buttons.forEach(b=>b.disabled=false)}
  }
  function bindOrders(list,target,master,ids){
    const selected=new Set(ids);
    list.slice(1).forEach(v=>{
      const keep=(v.orders||[]).filter(key=>{
        const id=orderMeta[key]?.id||key;
        return !selected.has(id)&&(v!==target||!master.orders.includes(id));
      });
      v.orders=[...new Set([...keep,...(v===target?ids:[])])];
    });
  }
  function chooseOrders(master,initial,onConfirm,onBack){
    const selected=new Set(initial);
    const rows=master.orders.map(id=>{
      const v=variantForOrder(id,master);
      return `<label><input type="checkbox" value="${esc(id)}" ${selected.has(id)?'checked':''}><span><b>${esc(orderLabel(id))}</b><small>${esc(orderMeta[id]?.product||'')} · ${esc(v.name)}</small></span></label>`;
    }).join('');
    showPtModal('选择生效订单',master.name,`<p class="process-edit-note">勾选的订单在下次排产时使用此变体。已绑定其他变体的订单会转入此变体。也可先保存变体，稍后关联订单。</p><div class="process-choice-list variant-order-picker">${rows||'当前没有关联订单'}</div>`,[
      {text:'返回',onClick:onBack},
      {text:'确认保存',primary:true,onClick:()=>onConfirm($$('.variant-order-picker input:checked').map(el=>el.value))}
    ]);
  }
  function manageVariantOrders(master,source){
    const initial=master.orders.filter(id=>variantForOrder(id,master)===source);
    chooseOrders(master,initial,async ids=>{
      const list=clone(listForRoute(master)),target=list.find(v=>v.code===source.code);
      bindOrders(list,target,master,ids);
      if(await persistRoute(master,list,routeProcessRows(master),!!master.structureManaged,target.code))toast('已保存变体的生效订单');
    },closePtModal);
  }
  async function saveDraft(create,ids=[]){
    const master=savedRoute(),list=clone(listForRoute(master)),source=list.find(v=>v.code===currentVariant.code);
    const target=create?{...clone(source),code:nextVariantCode(master),name:`人工变体${String(artificialCount(master)+1).padStart(2,'0')}`,
      orders:[],mergeReviewPending:false,note:`由 ${source.name} 生成`}:source;
    const edited=routeProcessRows(currentRoute);
    const updateStandard=!create&&target===list[0];
    target.config=clone(currentVariant.config);
    if(!updateStandard)target.processes=edited;
    if(create){list.push(target);bindOrders(list,target,master,ids)}
    const managed=!!master.structureManaged||(updateStandard&&!same(sourceProcesses,edited));
    if(await persistRoute(master,list,updateStandard?edited:routeProcessRows(master),managed,target.code,updateStandard)){
      toast(create?`已生成 ${target.name}，关联 ${ids.length} 张订单`:'工艺配置已保存');
      const duplicate=findIdenticalVariant(master,currentVariant);
      if(duplicate)promptIdenticalMerge(master,currentVariant,duplicate);
    }
  }
  function promptIdenticalMerge(master,source,target){
    showPtModal('发现相同的工艺变体',master.name,`<p>工序顺序和排产配置与 ${esc(target.name)} 相同。合并后，${esc(source.name)} 的订单将使用 ${esc(target.name)}。</p>`,[
      {text:'暂不合并',onClick:async()=>{
        const list=clone(listForRoute(master));
        list.find(v=>v.code===source.code).mergeReviewPending=true;
        if(await persistRoute(master,list,routeProcessRows(master),!!master.structureManaged,source.code))toast('已保留变体，后续可在变体管理中复核');
      }},
      {text:'确认合并',primary:true,onClick:async()=>{
        const list=clone(listForRoute(master)).filter(v=>v.code!==source.code);
        const kept=list.find(v=>v.code===target.code);
        kept.orders=[...new Set([...(kept.orders||[]),...(source.orders||[])])];
        kept.products=[...new Set([...(kept.products||[]),...(source.products||[])])];
        if(await persistRoute(master,list,routeProcessRows(master),!!master.structureManaged,kept.code))toast('工艺变体已合并');
      }}
    ]);
  }
  function promptSaveDecision(){
    if(!captureStep())return;
    const rows=changeRows(editSnapshot,currentVariant.config);
    const describe=steps=>steps.map(p=>`${p.processName}（${p.processCode}）`).join(' → ')||'暂无工序';
    const edited=routeProcessRows(currentRoute);
    if(!same(sourceProcesses,edited))rows.unshift({step:'整条路线',field:'工序及顺序',before:describe(sourceProcesses),after:describe(edited)});
    if(!rows.length){cancelEdit();toast('工艺配置未发生变化');return}
    const master=savedRoute();
    const scope=currentVariant.code===baseVariant(master).code?'更新标准配置后，未绑定变体的订单在下次排产时使用此配置。':'更新当前变体后，已绑定该变体的订单在下次排产时使用此配置。';
    showPtModal('保存工艺配置',currentVariant.name,`<div class="variant-compare-table-wrap"><table class="variant-compare-table"><thead><tr><th>工序</th><th>变更项</th><th>修改前</th><th>修改后</th></tr></thead><tbody>${rows.map(r=>`<tr><td>${esc(r.step)}</td><td>${esc(r.field)}</td><td>${esc(r.before)}</td><td class="current-value">${esc(r.after)}</td></tr>`).join('')}</tbody></table></div><p class="variant-rule-note">${scope}生成新变体时可选择生效订单。</p>`,[
      {text:'继续编辑',onClick:closePtModal},
      {text:'更新当前配置',onClick:()=>saveDraft(false)},
      {text:'生成工艺变体',primary:true,onClick:()=>chooseOrders(master,contextOrderId?[contextOrderId]:master.orders.length===1?master.orders:[],ids=>saveDraft(true,ids),promptSaveDecision)}
    ]);
  }

  function renderTooling(){const body=$('#toolingRows');if(!body)return;const q=($('#toolingSearch')?.value||'').trim().toLowerCase(),type=$('#toolingType')?.value||'',list=toolResources.filter(t=>(!type||t.type===type)&&(!q||Object.values(t).join(' ').toLowerCase().includes(q)));body.innerHTML=list.map(t=>`<tr><td><b>${esc(t.code)}</b></td><td class="tooling-name"><b>${esc(t.name)}</b><small>${esc(t.group)}</small></td><td>${esc(t.type)}</td><td>${esc(t.shop)}</td><td>${esc(t.process)}</td><td>${esc(t.spec)}</td><td>${t.available} / ${t.qty}</td><td class="tooling-time ${t.changeover?'':'zero'}">${t.changeover?`${t.changeover} 分钟`:'0 · 不计时'}</td><td><span class="tooling-status ${t.status==='紧张'?'warn':t.status==='不可用'?'off':''}">${esc(t.status)}</span></td><td>${esc(t.source)}</td><td><button class="op tooling-detail" data-tool="${t.code}">详情</button></td></tr>`).join('');$$('.tooling-detail',body).forEach(b=>b.onclick=()=>openTool(b.dataset.tool));$('#toolingShown').textContent=`${list.length} / ${toolResources.length} 项`}
  function openTool(code){const t=toolByCode(code);if(!t)return;const box=$('#toolingDetailBox');if(!box)return;box.classList.add('show');$('#toolingDetailTitle').textContent=`${t.code} · ${t.name}`;$('#toolingDetailGrid').innerHTML=`<div><small>工装类型</small><b>${esc(t.type)}</b></div><div><small>所属车间</small><b>${esc(t.shop)}</b></div><div><small>适用工序</small><b>${esc(t.process)}</b></div><div><small>资源组</small><b>${esc(t.group)}</b></div><div><small>规格范围</small><b>${esc(t.spec)}</b></div><div><small>可用 / 总数</small><b>${t.available} / ${t.qty}</b></div><div><small>默认换型时间</small><b>${t.changeover} 分钟</b></div><div><small>参数来源</small><b>${esc(t.source)} · 待现场确认</b></div>`;$('#toolingRelations').innerHTML=`<h4>与工艺建模的关联</h4><p><b>使用规则：</b>${esc(t.note)}</p><p><b>排程规则：</b>工艺变体引用该工装资源；相邻任务比较实际分配工装，资源发生变化才带出 ${t.changeover} 分钟换型时间，未变化不重复计时。</p><p><b>排程边界：</b>本页面不维护人员、技能或班组，APS仅校验设备、工装、工序与时间资源。</p>`;box.scrollIntoView({block:'nearest',behavior:'smooth'})}

  if($('#processRouteRows')){
    renderRoutes();
    const showPage=page=>{routePage=page;renderRoutes();$('#processRoutePanel .tablebox').scrollTop=0};
    $('#processRouteSearch').oninput=()=>showPage(1);
    $('#processRouteCategory').onchange=()=>showPage(1);
    $('#processRoutePrev').onclick=()=>showPage(routePage-1);
    $('#processRouteNext').onclick=()=>showPage(routePage+1);
    $('#processRoutePage').onchange=e=>showPage(Number(e.target.value));
    $('#processValidateBtn').onclick=async()=>{try{const [routesResult,resourcesResult]=await Promise.all([window.BZApi.request('/aps/routes?pool_only=true'),window.BZApi.request('/aps/resources')]);const routeCount=(routesResult.items||[]).length,resourceCount=(resourcesResult.items||[]).length;toast(`后端数据校验完成：${routeCount} 条计划池工艺路线，${resourceCount} 个设备资源`);}catch(error){toast(error.message||'工艺数据校验失败')}};
    $('#processVariantBackBtn').onclick=()=>{if(editSnapshot){toast('请先保存或取消当前工艺配置');return}$('#processVariantWorkbench').classList.remove('show');$('#processModelWorkbench').classList.remove('show');$('#processRoutePanel').classList.remove('hide');setProcessCrumb('基础数据 / 产品排产工艺');renderRoutes()};
    $('#processBackBtn').onclick=()=>{if(editSnapshot){toast('请先保存或取消当前工艺配置');return}$('#processModelWorkbench').classList.remove('show');if(currentReturnView==='variants'){currentReturnView='variants';$('#processVariantWorkbench').classList.add('show');setProcessCrumb(`基础数据 / 产品排产工艺 / ${currentRoute.name}`);renderVariantPage(currentRoute)}else{$('#processRoutePanel').classList.remove('hide');setProcessCrumb('基础数据 / 产品排产工艺');renderRoutes()}};
    $('#processEditConfig').onclick=enterEdit;
    $('#processCancelConfig').onclick=()=>{
      const repair=window.BZEngineIssues?.target?.kind==='process';
      if(repair&&!confirm('放弃本次编辑并返回排产？'))return;
      cancelEdit();if(repair)window.BZEngineIssues.returnToSource();
    };
    $('#processSaveConfig').onclick=promptSaveDecision;
    const main=$('#processModelMain');
    for(const event of ['input','change'])main.addEventListener(event,()=>{formChanged=true});
    main.addEventListener('click',e=>{if(e.target.closest('.tool-row-delete'))formChanged=true},true);
    if($('#processManageSteps'))$('#processManageSteps').onclick=openProcessStructureEditor;
  }
  window.BZProcessModel.openRouteAtStep=openRouteAtStep;
  const qualitySwitch=document.querySelector('#qualityMakeupEnabled'),qualityDefault=document.querySelector('#qualityDefaultThreshold'),qualityState=document.querySelector('#qualityMakeupParamState');
  function syncQualityParamUi(){const on=qualityEnabled();if(qualityDefault)qualityDefault.disabled=!on;if(qualityState)qualityState.value=on?'开启 · 阈值参与质量补产判断':'关闭时不参与排产条件';if(currentRoute&&currentStep)renderStep()}
  if(qualitySwitch)qualitySwitch.addEventListener('change',syncQualityParamUi);if(qualityDefault)qualityDefault.addEventListener('change',syncQualityParamUi);syncQualityParamUi();
  if($('#toolingRows')){
    renderTooling();$('#toolingSearch').oninput=renderTooling;$('#toolingType').onchange=renderTooling;
    $('#toolingSyncBtn').onclick=async()=>{try{const [routes,resources]=await Promise.all([window.BZApi.request('/aps/routes'),window.BZApi.request('/aps/resources')]);window.__BZProcessMaster={routes:routes.items||[],resources:resources.items||[]};renderTooling();toast(`工艺资源已从后端同步：${(routes.items||[]).length} 条路线、${(resources.items||[]).length} 台设备`)}catch(error){toast(error.message||'工艺资源同步失败')}};
    $('#toolingCheckBtn').onclick=async()=>{try{const [routes,resources]=await Promise.all([window.BZApi.request('/aps/routes'),window.BZApi.request('/aps/resources')]);const routeCount=(routes.items||[]).length,resourceCount=(resources.items||[]).length;if(!routeCount||!resourceCount){toast('后端基础数据不完整，无法完成工艺资源校验');return}toast(`工艺资源校验完成：已核对 ${routeCount} 条路线、${resourceCount} 台设备`)}catch(error){toast(error.message||'工艺资源校验失败')}};
    $('#toolingDetailClose').onclick=()=>$('#toolingDetailBox').classList.remove('show')
  }
  async function hydrateMasterData(resourceLoad){
    if(!window.BZApi)return;
    const session=sessionToken();
    if(masterSession===session&&(editSnapshot||saving)){
      if(resourceLoad)await resourceLoad.catch(()=>{});
      return;
    }
    if(masterSession!==session){
      masterSession=session;
      routes.splice(0);clearOrderMeta();toolResources.splice(0);processDevices=[];
      Object.keys(variants).forEach(code=>delete variants[code]);
      currentRoute=null;currentVariant=null;currentStep='';editSnapshot=null;routePage=1;
      $('#processModelWorkbench')?.classList.remove('show');
      $('#processVariantWorkbench')?.classList.remove('show');
      $('#processRoutePanel')?.classList.remove('hide');
    }
    routeLoadState='loading';
    if(!routes.length)renderRoutes();
    const refreshSeq=++masterDataRefreshSeq;
    try{
      const [routeResult,resourceResult,toolingResult]=await Promise.all([window.BZApi.request('/aps/routes?pool_only=true'),resourceLoad||window.BZApi.request('/aps/resources'),window.BZApi.request('/aps/tooling')]);
      if(refreshSeq!==masterDataRefreshSeq||session!==sessionToken()||editSnapshot||saving)return;
      const selectedRouteKey=String(currentRoute?.id||currentRoute?.code||'');
      const selectedVariantCode=currentVariant?.code||'';
      const selectedStep=currentStep||'',selectedCode=currentRoute?.processes?.[selectedStepIndex]?.processCode;
      const wasWorkbenchVisible=!!$('#processModelWorkbench')?.classList.contains('show');
      const hydratedRoutes=(routeResult.items||[]).map(x=>{
        const d=parseRouteData(x.j_route_data);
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
        const bindings=item.processBindings||[];
        const legacyCodes=Array.isArray(item.j_processes)&&item.j_processes.length?item.j_processes:[extra.processCode].filter(Boolean);
        const processCodes=bindings.length?bindings.map(row=>row.c_process_code):legacyCodes;
        const processNames=processCodes.map((code,index)=>bindings[index]?.c_process_name||processNamesByCode.get(code)||code);
        return {id:item.c_tool_id,code:item.c_tool_code||item.c_tool_id,name:item.c_tool_name||'—',type:item.c_tool_type||'通用工装',shop:item.c_workshop_code||'—',process:processNames.join('、')||extra.processName||'—',processCode:processCodes[0]||'',processCodes,processNames,group:extra.group||'APS本地工装',spec:item.c_specification||'—',qty:Number(item.n_total_quantity||0),available:Number(item.n_available_quantity||0),changeover:Number(item.n_changeover_minutes||0),status:item.c_tool_status||'available',note:'APS本地配置'};
      }));
      const deviceCapabilities=(resourceResult.items||[]).map(item=>{
        const capability=item.j_capability_data&&typeof item.j_capability_data==='object'?item.j_capability_data:{};
        const bindings=Array.isArray(item.process_bindings)?item.process_bindings:[];
        const names=bindings.map(binding=>binding.processName||binding.c_process_name||binding.processCode||binding.c_process_code).filter(Boolean);
        const processCodes=bindings.length?bindings.map(b=>b.processCode||b.c_process_code).filter(Boolean):capability.processCodes||[];
        const process=names.length?names.join('/'):(Array.isArray(capability.process)?capability.process.join('/'):String(capability.process||''));
        return {code:item.c_resource_code||item.c_resource_id,name:item.c_resource_name||'—',shop:item.c_workshop_code||'—',process,processCodes:Array.isArray(processCodes)?processCodes:[processCodes],processBindings:bindings.map(binding=>({bindingId:binding.bindingId||binding.c_binding_id,processId:binding.processId||binding.c_process_id,processCode:binding.processCode||binding.c_process_code,processName:binding.processName||binding.c_process_name,standardTakt:binding.standardTakt??binding.n_standard_takt,taktUnit:binding.taktUnit||binding.c_takt_unit||'piece/hour',prepMinutes:binding.prepMinutes??binding.n_setup_minutes??0})),range:capability.range||'',capacity:capability.capacity||'',changeover:capability.changeover||0,status:item.c_resource_status||'available',enabled:item.b_enabled!==false,workshopConfigured:item.workshopBindingStatus==='active',load:capability.load||0};
      });
      processDevices=deviceCapabilities;
      window.BZDeviceCapability=deviceCapabilities;
      Object.keys(variants).forEach(key=>delete variants[key]);
      routes.forEach(route=>{
        const stored=Array.isArray(route.variants)?route.variants.filter(item=>item&&item.code):[];
        normalizeVariants(route,stored);
      });
      syncVariantCounts();
      // The scoped response already includes all pool associations; no paged
      // order crawl or intermediate display of historical routes is needed.
      routeLoadState='ready';renderRoutes();renderTooling();
      const missing=Number(routeResult.unmatchedOrderCount||0);
      if(missing)toast(`计划池中有 ${missing} 条订单未关联工艺路线，请补充对应物料的工艺`);
      // Rebind the active workbench to the newly hydrated objects.  Keeping
      // the old object reference here is what made a visible configuration
      // jump back to defaults after a shared refresh event.
      if(selectedRouteKey){
        const refreshedRoute=routes.find(route=>String(route.id||route.code||'')===selectedRouteKey||String(route.code||'')===selectedRouteKey);
        if(refreshedRoute){
          currentRoute=refreshedRoute;
          currentVariant=listForRoute(refreshedRoute).find(variant=>variant.code===selectedVariantCode)||baseVariant(refreshedRoute);
          currentRoute=routeForVariant(refreshedRoute,currentVariant);
          const refreshedIndex=currentRoute.processes?.findIndex(row=>row.processCode===selectedCode)??-1;
          selectedStepIndex=refreshedIndex>=0?refreshedIndex:Math.max(0,currentRoute.structure.indexOf(selectedStep));
          currentStep=currentRoute.structure[selectedStepIndex]||'';
          if(wasWorkbenchVisible){renderRouteWorkbench();setEdit(!!editSnapshot);}
          if($('#processVariantWorkbench')?.classList.contains('show'))renderVariantPage(refreshedRoute);
        }
      }
    }catch(error){
      if(refreshSeq!==masterDataRefreshSeq||session!==sessionToken()||editSnapshot||saving)return;
      routeLoadState='error';renderRoutes();toast(error.message||'工艺与工装数据加载失败');
    }
  }
  window.BZProcessModel.refresh=resourceLoad=>{
    const load=hydrateMasterData(resourceLoad);
    pendingMasterLoad=load;
    return load.finally(()=>{if(pendingMasterLoad===load)pendingMasterLoad=null});
  };
  window.addEventListener('bz:page-shown',event=>{
    if(event.detail?.page==='process'&&routeLoadState==='error'&&sessionToken())window.BZProcessModel.refresh();
  });
})();
