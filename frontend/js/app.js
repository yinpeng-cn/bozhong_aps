(()=>{const $=(s,r=document)=>r.querySelector(s),$$=(s,r=document)=>[...r.querySelectorAll(s)];const promiseAvailable=!!$('#promise');const names={promise:['订单可承诺评估','排产工作台 / 订单可承诺评估'],pool:['生产计划池','排产工作台 / 生产计划池'],engine:['APS 智能排程','排产工作台 / APS 智能排程'],result:['排产结果','排产工作台 / 排产结果 / 印刷车间'],rolling:['计划实绩对比','排产工作台 / 滚动计划 / 计划实绩对比'],risk:['风险与异常','排产工作台 / 风险与异常'],process:['产品排产工艺','基础数据 / 产品排产工艺'],device:['设备与能力','基础数据 / 设备与能力'],tooling:['工装资源','基础数据 / 工装资源'],calendar:['车间日历','基础数据 / 车间日历'],priority:['客户等级','系统设置 / 客户等级'],settings:['系统设置','系统设置 / 排产参数']};
const orders=[];
function poolKey(o){return String(o?._backendId||o?.[0]||'')}
function poolDisplayNo(o){return String(o?._displayNo||o?.[0]||'—')}
function poolReadable(value,source){const label=String(value||'未维护中文名称'),code=String(source||'').trim();return label==='未维护中文名称'&&code?`<span class="pool-missing-name">${label}<small>编码：${poolEscape(code)}</small></span>`:label}
function poolProductName(row){return String(row.c_product_display_name||row.c_product_name||row.c_product_name_source||row.c_product_id||'—')}
function poolSalesReadable(o){return String(o?.[1]||o?._salesSource||'—')}
function poolFindOrder(id){const key=String(id||'');return orders.find(x=>poolKey(x)===key||x[0]===key||x._displayNo===key)}
const poolMeta={};
const materialLines={};
const gradeRank={S:0,A:1,B:2,C:3};
let poolSort='default',poolSortAsc=true,lockFilter='unlocked',stageFilter='',poolEditMode=false,poolDragId='',poolEditSnapshot=null,poolProductFilter=null,poolDueFilter=null,poolActivePopup=null,poolPage=1,poolPageSize=20;
const poolSelectedOrders=new Map();
let poolBatchSaving=false;
let poolLockedSelection=null;
const poolCanEditDetails=()=>poolEditMode&&lockFilter!=='locked';
function lockedOrderActions(locked,status,ready){
  const active=locked&&!['completed','cancelled','source_excluded'].includes(status);
  return {unlock:active&&!['scheduled','dispatched','partially_dispatched','running'].includes(status),force:active&&!ready};
}
function rowActions(order){
  return lockedOrderActions(poolMeta[poolKey(order)]?.locked,order[12],poolMaterialEligible(poolKey(order)));
}
function poolOrderSelectable(order){
  if(lockFilter!=='locked')return poolStageOf(poolKey(order))==='unlocked';
  const actions=rowActions(order);
  return actions.force||actions.unlock;
}
function selectPoolRow(id){
  poolSelectedOrders.set(id,lockFilter==='locked'?rowActions(poolFindOrder(id)):null);
}
function selectedFor(action){
  return [...poolSelectedOrders].filter(([,actions])=>actions?.[action]).map(([id])=>id);
}
const poolGradeDrafts=new Map();
const poolOperationLogs=[];let poolCurrentOperator='—';
let poolAuditPage=1,poolAuditPageSize=20,poolAuditKeyword='';
function poolAuditPageButtons(page,total){if(total<=1)return[1];const set=new Set([1,total,page-1,page,page+1].filter(n=>n>=1&&n<=total)),nums=[...set].sort((a,b)=>a-b),out=[];nums.forEach((n,i)=>{if(i&&n-nums[i-1]>1)out.push('…');out.push(n)});return out}
function poolAuditNow(){const d=new Date(),z=n=>String(n).padStart(2,'0');return`${d.getFullYear()}-${z(d.getMonth()+1)}-${z(d.getDate())} ${z(d.getHours())}:${z(d.getMinutes())}`}
const poolStageTextMap={unlocked:'未锁',locked:'已锁',previewed:'已预排',scheduled:'已排产',dispatched:'已下发'};
const poolStageRank={unlocked:0,locked:1,previewed:2,scheduled:3,dispatched:4};
function poolStageOf(id){const m=poolMeta[id]||{};if(!m.locked)return'unlocked';return m.stage&&m.stage!=='unlocked'?m.stage:'locked'}
function poolStageText(idOrStage){const stage=poolMeta[idOrStage]?poolStageOf(idOrStage):idOrStage;return poolStageTextMap[stage]||stage||'未锁'}
function isMaterialCompleteValue(value){return ['100%','READY','齐套','已齐套'].includes(String(value||'').trim().toUpperCase())}
function poolMaterialEligible(id){const o=poolFindOrder(id),m=poolMeta[id]||{};return !!o&&(o[9]==='EXPECTED'||isMaterialCompleteValue(o[9])||!!m.forcedComplete||!!m.materialExceptionAuthorized)}
function poolMaterialTreatment(id){const o=poolFindOrder(id),m=poolMeta[id]||{};if(!o)return'—';if(o[9]==='EXPECTED')return'可自动排程，开工不早于预计齐套时间';if(isMaterialCompleteValue(o[9])||m.forcedComplete)return'可进入执行排程';if(m.materialExceptionAuthorized)return'已授权例外放行，保留物料风险标识';return'保留在计划池，暂不进入执行排程'}
function poolStageCounts(){const c={unlocked:0,locked:0,previewed:0,scheduled:0,dispatched:0};orders.forEach(o=>{const s=poolStageOf(poolKey(o));c[s]=(c[s]||0)+1});return c}
function recordPoolStageOperation(orderId,beforeStage,afterStage,context={}){if(beforeStage===afterStage)return;const time=context.time||poolAuditNow(),prefix=context.prefix||'STA',batch=context.batch||`${prefix}${time.replace(/[- :]/g,'').slice(2,12)}-${String(poolOperationLogs.length+1).padStart(3,'0')}`,item=context.item||'计划状态';poolOperationLogs.unshift({time,order:orderId,item,before:poolStageText(beforeStage),after:poolStageText(afterStage),operator:context.operator||poolCurrentOperator,batch})}
function poolRefreshVisible(){if(document.getElementById('pool'))applyPoolFilters()}
window.BZPoolState={
  getOrder:id=>{const o=poolFindOrder(id);if(!o)return null;const m=poolMeta[id]||{};return{order:o[0],sales:o[1],product:o[2],customer:o[3],category:o[4],material:o[5],qty:o[6],due:o[7],dueFull:m.dueFull||'',grade:o[13],spec:m.spec||'',type:o[14],urgent:o[15]||'否'}},
  getPendingLockedOrders:()=>orders.filter(o=>poolStageOf(poolKey(o))==='locked').sort((a,b)=>{const ma=poolMeta[poolKey(a)]||{},mb=poolMeta[poolKey(b)]||{};return (ma.engineSeq??poolSequence(poolKey(a)))-(mb.engineSeq??poolSequence(poolKey(b)))}).map((o,i)=>{const m=poolMeta[poolKey(o)],dueFull=m.dueFull||'';return{seq:i+1,order:String(o._backendId||o[0]),orderId:String(o._backendId||o[0]),displayOrder:poolDisplayNo(o),sales:o[1],displaySales:poolSalesReadable(o),customer:o[3],grade:o[13],product:o[2],spec:m.spec,qty:o[6],due:o[7],dueFull,predicted:'',urgent:o[15]||'否',material:materialState(o),materialComplete:o[9]==='EXPECTED'||isMaterialCompleteValue(o[9])||!!m.forcedComplete,materialExceptionAuthorized:!!m.materialExceptionAuthorized,materialExceptionReason:m.materialException?.reason||''}}),
  applyEngineEdits:(ids,urgentMap={},context={})=>{const ordered=[...new Set(ids||[])];ordered.forEach((id,i)=>{const m=poolMeta[id];if(m&&poolStageOf(id)==='locked')m.engineSeq=i+1});Object.entries(urgentMap||{}).forEach(([id,value])=>{const o=poolFindOrder(id);if(o&&poolStageOf(id)==='locked')o[15]=value==='是'?'是':'否'});poolRefreshVisible();return ordered.length},
  markScheduled:(ids,context={})=>{let changed=0,blocked=0;[...new Set(ids||[])].forEach(id=>{const m=poolMeta[id];if(!m||poolStageOf(id)!=='locked')return;if(!poolMaterialEligible(id)){blocked++;return}const before=poolStageOf(id);m.locked=true;m.stage='scheduled';if(context.predictions&&context.predictions[id])m.predicted=context.predictions[id];recordPoolStageOperation(id,before,'scheduled',{...context,prefix:'SCH',item:'计划状态 · 排产引擎'});changed++});if(changed)poolRefreshVisible();if(blocked)toast(`${blocked} 条缺料订单未进入排产，需齐套或完成授权放行`);return changed},
  markDispatched:(ids,context={})=>{let changed=0;[...new Set(ids||[])].forEach(id=>{const m=poolMeta[id];if(!m||poolStageOf(id)!=='scheduled')return;const before=poolStageOf(id);m.locked=true;m.stage='dispatched';recordPoolStageOperation(id,before,'dispatched',{...context,prefix:'PUSH',item:'计划状态 · 下发MES'});changed++});if(changed)poolRefreshVisible();return changed},
  getStage:id=>poolStageOf(id),
  getMaterialDecision:id=>{const o=poolFindOrder(id);return o?{complete:o[9]==='EXPECTED'||isMaterialCompleteValue(o[9])||!!poolMeta[id]?.forcedComplete,authorized:!!poolMeta[id]?.materialExceptionAuthorized,material:materialState(o)}:null},
  openLocked:async()=>{
    if(poolEditMode||poolBatchSaving){
      show('pool');
      throw new Error('请保存或取消当前编辑后切到「已锁」查看');
    }
    clearPoolFilters();
    const loading=selectPoolLockTab('locked');
    show('pool');
    await loading;
  },
  refresh:poolRefreshVisible
};
function buildPoolOperationLogs(snapshot){if(!snapshot)return[];const time=poolAuditNow(),batch=`ADJ${time.replace(/[- :]/g,'').slice(2,12)}-${String(poolOperationLogs.length+1).padStart(3,'0')}`,beforeRank=new Map(snapshot.order.map((id,i)=>[id,i+1])),afterRank=new Map(poolSequenceOrder.map((id,i)=>[id,i+1])),rows=[];orders.forEach(o=>{const id=poolKey(o),oldSeq=beforeRank.get(id),newSeq=afterRank.get(id),oldUrgent=snapshot.urgent[id]??'否',newUrgent=o[15]??'否',items=[],before=[],after=[];if(oldSeq!==newSeq){items.push('生产顺序');before.push(`第 ${oldSeq} 位`);after.push(`第 ${newSeq} 位`)}if(oldUrgent!==newUrgent){items.push('急单标识');before.push(oldUrgent);after.push(newUrgent)}if(items.length)rows.push({time,order:poolDisplayNo(o),item:items.join('＋'),before:before.join('；'),after:after.join('；'),operator:poolCurrentOperator,batch})});return rows}
function recordPoolLockOperation(orderId,beforeLocked,afterLocked){if(beforeLocked===afterLocked)return;const time=poolAuditNow(),batch=`LCK${time.replace(/[- :]/g,'').slice(2,12)}-${String(poolOperationLogs.length+1).padStart(3,'0')}`;poolOperationLogs.unshift({time,order:orderId,item:afterLocked?'锁定操作':'解锁操作',before:beforeLocked?'已锁':'未锁',after:afterLocked?'已锁':'未锁',operator:poolCurrentOperator,batch})}
function openPoolOperationLog(){
  // 正式历史只来自服务端审计；poolOperationLogs 仅保存尚未提交的草稿。
  let rows=[];
  poolAuditPage=1;poolAuditKeyword='';
  openDrawer('生产计划池 · 操作日志',`<section class="detail pool-audit-detail"><div class="pool-audit-head"><label class="pool-audit-search">⌕<input id="poolAuditSearch" placeholder="搜索生产订单 / 调整项 / 操作人 / 批次"></label></div><div class="material-table pool-audit-table"><table><thead><tr><th>操作时间</th><th>生产订单</th><th>调整内容</th><th>操作人</th><th>操作批次</th></tr></thead><tbody id="poolAuditRows"></tbody></table></div><div class="pool-audit-pager" id="poolAuditPager"></div></section>`,{hidePrimary:true,poolAudit:true});
  const render=(q=poolAuditKeyword)=>{
    poolAuditKeyword=String(q||'');
    const key=poolAuditKeyword.trim().toLowerCase(),list=rows.filter(r=>!key||Object.values(r).join(' ').toLowerCase().includes(key)),totalPages=Math.max(1,Math.ceil(list.length/poolAuditPageSize));
    poolAuditPage=Math.min(Math.max(1,poolAuditPage),totalPages);
    const start=(poolAuditPage-1)*poolAuditPageSize,pageRows=list.slice(start,start+poolAuditPageSize),body=$('#poolAuditRows');
    body.innerHTML=pageRows.length?pageRows.map(r=>`<tr><td><span class="pool-audit-time">${poolEscape(r.time)}</span></td><td><b class="pool-audit-order">${poolEscape(r.order)}</b></td><td><span class="pool-audit-inline"><b>${poolEscape(r.item)}</b><em>：${poolEscape(r.before)} → ${poolEscape(r.after)}</em></span></td><td><span class="pool-audit-operator">${poolEscape(r.operator)}</span></td><td><small class="pool-audit-batch">${poolEscape(r.batch)}</small></td></tr>`).join(''):`<tr><td colspan="5" class="empty-row">暂无符合条件的操作日志</td></tr>`;
    const pager=$('#poolAuditPager');
    if(pager){
      const from=list.length?start+1:0,to=Math.min(start+poolAuditPageSize,list.length),buttons=poolAuditPageButtons(poolAuditPage,totalPages).map(n=>n==='…'?`<span class="pool-audit-page-ellipsis">…</span>`:`<button type="button" class="pool-audit-page ${n===poolAuditPage?'on':''}" data-page="${n}">${n}</button>`).join('');
      pager.innerHTML=`<div class="pool-audit-page-meta"><label>每页 <select id="poolAuditPageSize"><option value="10" ${poolAuditPageSize===10?'selected':''}>10</option><option value="20" ${poolAuditPageSize===20?'selected':''}>20</option><option value="50" ${poolAuditPageSize===50?'selected':''}>50</option><option value="100" ${poolAuditPageSize===100?'selected':''}>100</option></select> 条</label><span>${from}-${to} / ${list.length} 条</span></div><div class="pool-audit-page-actions"><button type="button" class="pool-audit-prev" ${poolAuditPage<=1?'disabled':''}>上一页</button>${buttons}<button type="button" class="pool-audit-next" ${poolAuditPage>=totalPages?'disabled':''}>下一页</button></div>`;
      $$('.pool-audit-page',pager).forEach(b=>b.onclick=()=>{poolAuditPage=+b.dataset.page;render()});
      const prev=$('.pool-audit-prev',pager),next=$('.pool-audit-next',pager),size=$('#poolAuditPageSize');
      if(prev)prev.onclick=()=>{if(poolAuditPage>1){poolAuditPage--;render()}};
      if(next)next.onclick=()=>{if(poolAuditPage<totalPages){poolAuditPage++;render()}};
      if(size)size.onchange=()=>{poolAuditPageSize=+size.value;poolAuditPage=1;render()};
    }
  };
  render();
  // 审计以数据库为唯一事实来源；本地数组仅作为请求失败时的空态兜底，
  // 不再作为刷新后的历史记录来源。
  window.BZApi?.request?.('/aps/audit').then(data=>{
    const items=(data.items||[]).map(x=>{const after=x.j_after_data||{};return {time:x.d_create_time||'—',order:x.c_business_id||'—',item:x.c_action_code||'—',before:JSON.stringify(x.j_before_data||{}),after:JSON.stringify(after),operator:x.c_operator_id||'—',batch:after.batchId||x.c_log_id||'—'};});
    if(items.length){rows=items;poolAuditPage=1;render();}
  }).catch(()=>{});
  const input=$('#poolAuditSearch');if(input)input.oninput=e=>{poolAuditPage=1;render(e.target.value)};
}
let poolSequenceOrder=[...orders].sort((a,b)=>gradeRank[a[13]]-gradeRank[b[13]]||a[7].localeCompare(b[7])).map(o=>o[0]);
function poolSequence(id){const i=poolSequenceOrder.indexOf(id);return i<0?poolSequenceOrder.length+1:i+1}
function poolNumericQty(v){return Number(String(v||'0').replace(/,/g,''))||0}
function poolSortValue(o,key){const m=poolMeta[poolKey(o)]||{};switch(key){case'seq':return m.engineSeq||poolSequence(poolKey(o));case'order':return o[0]||'';case'customer':return o[3]||'';case'grade':return gradeRank[o[13]]??99;case'product':return o[2]||'';case'route':return m.routeDisplay||'';case'spec':return m.spec||'';case'qty':{const quantities=(m.operationPlans||[]).flatMap(step=>step.quantity==null?[]:[Number(step.quantity)]);return quantities.length?Math.max(...quantities):poolNumericQty(o[6])}case'due':return o[7]||'';case'urgent':return o[15]==='是'?1:0;case'remark':return o[18]||'';case'material':return Number(String(o[9]||'0').replace('%',''))||0;case'stage':return poolStageRank[poolStageOf(poolKey(o))]??0;default:return''}}
function poolCompare(a,b,key){const va=poolSortValue(a,key),vb=poolSortValue(b,key);if(typeof va==='number'&&typeof vb==='number')return va-vb;return String(va).localeCompare(String(vb),'zh-CN',{numeric:true,sensitivity:'base'})}
function sortPool(list){if(poolSort==='manual'||poolCanEditDetails()){const rank=new Map(poolSequenceOrder.map((id,i)=>[id,i]));return [...list].sort((a,b)=>(rank.get(poolKey(a))??9999)-(rank.get(poolKey(b))??9999))}if(poolSort==='default'){
    const due=order=>order[7]==='未维护'?'':String(order[7]||'');
    return [...list].sort((a,b)=>Number(b[15]==='是')-Number(a[15]==='是')||due(b).localeCompare(due(a)));
  }return [...list].sort((a,b)=>poolCompare(a,b,poolSort)*(poolSortAsc?1:-1))}
function editPoolOrder(order,sequence,urgent){
  const id=poolKey(order),edits=poolEditSnapshot.items;
  if(sequence===Number(order[11])&&urgent===(order[15]==='是'))edits.delete(id);
  else edits.set(id,{orderId:id,sequence,urgent,expectedVersion:edits.get(id)?.expectedVersion??order[19]});
}
function movePoolOrder(sourceId,targetId,after){
  const from=poolSequenceOrder.indexOf(sourceId),to=poolSequenceOrder.indexOf(targetId);
  if(from<0||to<0||from===to)return;
  const next=[...poolSequenceOrder];
  next.splice(from,1);
  next.splice(next.indexOf(targetId)+Number(after),0,sourceId);
  if(next[from]===sourceId)return;
  next.forEach((id,i)=>{
    if(id===poolSequenceOrder[i])return;
    const order=poolFindOrder(id);
    editPoolOrder(order,(poolPage-1)*poolPageSize+i+1,poolEditSnapshot.items.get(id)?.urgent??(order[15]==='是'));
  });
  poolEditSnapshot.reordered=true;poolSequenceOrder=next;
}
function setPoolEditUi(){
  const lockedView=lockFilter==='locked', edit=$('#poolEdit');
  $('#pool').classList.toggle('pool-editing',poolEditMode);
  edit.classList.toggle('hide',poolEditMode);
  edit.title=lockedView?'批量解锁或处理缺料订单':'';
  $('#poolEditHint').textContent=lockedView?'勾选后可批量解锁或强制齐套，按钮显示各自可处理的数量':'拖动调整顺序，修改等级将应用到同一客户的订单';
  for(const id of ['poolCancelEdit','poolEditHint','poolSelectPage','poolSelectionActions']){
    $('#'+id)?.classList.toggle('hide',!poolEditMode);
  }
  $('#poolSaveEdit').classList.toggle('hide',!poolCanEditDetails());
  $('#poolLockSelected').classList.toggle('hide',lockedView);
  $('#poolForceMaterial').classList.toggle('hide',!lockedView);
  $('#poolUnlockSelected').classList.toggle('hide',!lockedView);
  $$('#pool th[data-sort]').forEach(th=>th.classList.toggle('sort-disabled',poolEditMode));
  if(poolEditMode)closePoolFilterPopup();
  updatePoolSortUI();
}
const promiseRecords=[];
const promisePad=n=>String(n).padStart(2,'0');
promiseRecords.forEach((r,i)=>{if(!r[14]){const d=new Date();d.setMinutes(d.getMinutes()+i);r[14]=new Date().toISOString();r[15]='';r[16]='系统存量'}});
function promiseNextCreatedAt(){let latest=promiseRecords.reduce((m,r)=>String(r[14]||'')>m?String(r[14]):m,'');let d=latest?new Date(latest.includes('T')?latest:latest.replace(' ','T')):new Date();if(Number.isNaN(d.getTime()))d=new Date();d.setMinutes(d.getMinutes()+1);return `${d.getFullYear()}-${promisePad(d.getMonth()+1)}-${promisePad(d.getDate())} ${promisePad(d.getHours())}:${promisePad(d.getMinutes())}`}
function promiseNextNo(){let max=0;promiseRecords.forEach(r=>{const m=String(r[0]||'').match(/^ATP260813(\d{3})$/);if(m)max=Math.max(max,+m[1])});return `ATP-${Date.now()}-${max+1}`}
function promiseNextInquiryNo(){const created=promiseNextCreatedAt(),date=created.slice(0,10).replace(/-/g,'');let max=0;promiseRecords.forEach(r=>{const m=String(r[15]||'').match(new RegExp(`^X${date}(\\d{3})$`));if(m)max=Math.max(max,+m[1])});return `X${date}${String(max+1).padStart(3,'0')}`}
function promiseSortByCreated(list){return [...list].sort((a,b)=>String(b[14]||'').localeCompare(String(a[14]||''))||String(b[0]).localeCompare(String(a[0])))}
const promiseStageWindows={};
function promiseDateShift(v,days){const m=String(v||'').match(/^(\d{2})-(\d{2})(?:\s+(\d{2}):(\d{2}))?$/);if(!m)return'—';const d=new Date(new Date().getFullYear(),+m[1]-1,+m[2],+(m[3]||0),+(m[4]||0));d.setDate(d.getDate()+days);const z=n=>String(n).padStart(2,'0');return`${z(d.getMonth()+1)}-${z(d.getDate())}${m[3]?` ${z(d.getHours())}:${z(d.getMinutes())}`:''}`}
function promiseStage(r){const n=Math.max(0,Number(document.querySelector('#ppBuffer')?.value||1));let w=promiseStageWindows[r[0]];if(!w&&r[10]!=='—'){const day=r[10].slice(0,5),prev=promiseDateShift(`${day} 17:00`,-1);w=[`${prev.slice(0,5)} 08:00 ~ ${prev}`,`${day} 08:00 ~ ${r[10]}`]}w=w||['—','—'];const end=r[10]==='—'?'—':promiseDateShift(r[10],n);return{front:w[0],back:w[1],packHtml:end==='—'?'—':`后道完工后 +${n}天<small>预计 ${end}</small>`,packText:end==='—'?'—':`+${n}天 · 预计 ${end}`}};

let devices=[];
window.BZDeviceCapability=devices.map(d=>({code:d[0],name:d[1],shop:d[2],process:d[3],range:d[4],capacity:d[5],changeover:d[6],status:d[7],load:d[8]}));
let currentRiskVersion='—';
const riskTemplates=[];
const tag=(t,c='')=>`<span class="tag ${c}">${t}</span>`;

let promiseRuleVersion='后端加载中';
window.addEventListener('bz:rule-meta',e=>{const d=e.detail||{};promiseRuleVersion=d.version||promiseRuleVersion;const v=document.querySelector('#promiseParamVersion');if(v)v.textContent=promiseRuleVersion;const state=document.querySelector('#promiseParamState');if(state)state.textContent=`当前生效 · ${promiseRuleVersion}`});
let promiseTab='all';
function promiseClass(result){return result==='可按期生产'?'ok':result==='条件可生产'?'warn':result==='可生产但会延期'||result==='当前不可生产'?'danger':'neutral'}
function promiseWorkflow(r){if(r[17])return r[17];if(r[13]==='数据已变化')return'需重新评估';if(r[8]==='未试排'&&/尚未|待系统校验|待评估/.test(`${r[7]} ${r[12]}`))return'待评估';return'待确认'}
function promiseNeedAction(r){return promiseWorkflow(r)!=='待确认'||r[9]!=='可按期生产'||r[13]!=='结果有效'}
function promiseTone(v,type='normal'){
  const x=String(v||'');
  if(type==='make')return x==='可制造'?'ok':x==='不可制造'?'danger':'warn';
  if(type==='material')return x==='已齐套'?'ok':x.startsWith('待到料')?'warn':x.includes('缺失')||x.includes('缺料')?'danger':'neutral';
  if(type==='capacity')return x==='可按期'?'ok':x==='未试排'?'neutral':x.includes('延期')?'danger':'warn';
  if(type==='data')return x==='结果有效'?'ok':x==='数据已变化'?'warn':'neutral';
  return promiseClass(x);
}
function promiseEsc(v){return String(v??'').replace(/[&<>"']/g,m=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]))}
function promiseCurrentList(){
  const q=String($('#promiseSearch')?.value||'').trim().toLowerCase(),status=$('#promiseStatus')?.value||'',grade=$('#promiseGrade')?.value||'',dataState=$('#promiseDataState')?.value||'';
  return promiseSortByCreated(promiseRecords.filter(r=>{
    const hit=!q||[r[0],r[1],r[3],r[15],r[16]].some(v=>String(v||'').toLowerCase().includes(q));
    if(!hit||status&&r[9]!==status||grade&&r[2]!==grade||dataState&&r[13]!==dataState)return false;
    if(promiseTab==='action'&&!promiseNeedAction(r))return false;
    if(promiseTab==='changed'&&r[13]!=='数据已变化')return false;
    return true;
  }));
}
function updatePromiseMetrics(){
  const total=promiseRecords.length,action=promiseRecords.filter(promiseNeedAction).length,changed=promiseRecords.filter(r=>r[13]==='数据已变化').length;
  if($('#promiseTotal'))$('#promiseTotal').textContent=total;
  if($('#promiseActionCount'))$('#promiseActionCount').textContent=action;
  if($('#promiseChangedCount'))$('#promiseChangedCount').textContent=changed;
  const badge=$('.side button[data-page="promise"] em');if(badge)badge.textContent=total;
}
function promiseWindowHtml(value,kind='front'){
  const text=String(value||'—'),parts=text.split(/\s*~\s*/);
  if(parts.length!==2||parts.some(v=>!v||v==='—'))return `<span class="window-empty">${promiseEsc(text)}</span>`;
  return `<div class="window-pair ${kind==='back'?'back':''}"><span class="window-side start">${promiseEsc(parts[0])}</span><i class="window-arrow">→</i><span class="window-side end">${promiseEsc(parts[1])}</span></div>`;
}
function renderPromise(){
  const tbody=$('#promiseOrders');if(!tbody)return;
  const list=promiseCurrentList();
  tbody.innerHTML=list.length?list.map(r=>{
    const w=promiseStage(r),wf=promiseWorkflow(r),ver=r[18]||'V1';
    const workflowTone=wf==='待确认'?'ok':wf==='评估中'?'blue':wf==='待评估'?'neutral':'warn';
    return `<tr data-promise-id="${promiseEsc(r[0])}">
      <td><b>${promiseEsc(r[0])}</b><small><span class="workflow-chip ${workflowTone}">${promiseEsc(wf)}</span><span class="tag ${promiseTone(r[13],'data')}">${promiseEsc(r[13])}</span><em class="eval-version">${promiseEsc(ver)}</em></small></td>
      <td class="promise-customer-cell"><b>${promiseEsc(r[1])}</b><small><span class="grade-chip ${promiseEsc(String(r[2]||'').toLowerCase())}">${promiseEsc(r[2])}</span></small></td>
      <td class="promise-product-cell"><b>${promiseEsc(r[3])}</b><small>${promiseEsc(r[4])} 件</small></td>
      <td class="window-cell">${promiseWindowHtml(w.front,'front')}</td>
      <td class="window-cell">${promiseWindowHtml(w.back,'back')}</td>
      <td class="package-cell">${w.packHtml}</td>
      <td>${tag(promiseEsc(r[6]),promiseTone(r[6],'make'))}</td>
      <td>${tag(promiseEsc(r[7]),promiseTone(r[7],'material'))}</td>
      <td>${tag(promiseEsc(r[8]),promiseTone(r[8],'capacity'))}</td>
      <td>${tag(promiseEsc(r[9]),promiseClass(r[9]))}</td>
      <td><b>${promiseEsc(r[10])}</b></td>
      <td><b>${promiseEsc(r[5])}</b></td>
      <td class="reason-cell"><span class="promise-reason-text">${promiseEsc(r[12])}</span></td>
      <td class="promise-op-cell"><button class="op promise-view" type="button" data-id="${promiseEsc(r[0])}">查看</button><button class="op reevaluate" type="button" data-id="${promiseEsc(r[0])}">业务处理</button></td>
    </tr>`;
  }).join(''):'<tr><td colspan="14" class="empty-row">暂无符合条件的评估单</td></tr>';
  $$('.promise-view',tbody).forEach(b=>b.onclick=e=>{e.stopPropagation();openPromiseById(b.dataset.id)});
  $$('.reevaluate',tbody).forEach(b=>b.onclick=e=>{e.stopPropagation();openPromiseById(b.dataset.id)});
  $$('#promiseOrders tr[data-promise-id]').forEach(tr=>tr.ondblclick=()=>openPromiseById(tr.dataset.promiseId));
  if($('#promiseShown'))$('#promiseShown').textContent=`当前显示 ${list.length} / ${promiseRecords.length} 条`;
  updatePromiseMetrics();
}
function setPromiseTab(tab){promiseTab=['all','action','changed'].includes(tab)?tab:'all';renderPromise()}
window.promiseUI=promiseAvailable?{
  records:()=>promiseRecords,
  render:renderPromise,
  filter:renderPromise,
  metrics:updatePromiseMetrics,
  setTab:setPromiseTab,
  run:()=>runPromise(),
  notify:toast,
  nextNo:promiseNextNo,
  nextCreatedAt:promiseNextCreatedAt,
  nextInquiryNo:promiseNextInquiryNo,
  addRecord:r=>{promiseRecords.push(r);renderPromise()}
}:{notify:toast};

function materialState(o){const m=poolMeta[poolKey(o)];return m.forcedComplete?'已齐套（人工）':o[9]==='EXPECTED'?'预计齐套':isMaterialCompleteValue(o[9])?'已齐套':`缺料 · ${o[9]}`}
function renderPoolPager(total, loadedTotal=total){
  const pager=$('#poolPager');if(!pager)return;
  const totalPages=Math.max(1,Math.ceil(total/Math.max(1,poolPageSize)));
  poolPage=Math.max(1,Math.min(poolPage,totalPages));
  const from=total&&loadedTotal?(poolPage-1)*poolPageSize+1:0;
  const to=total&&loadedTotal?Math.min(from+loadedTotal-1,total):0;
  const pages=poolAuditPageButtons(poolPage,totalPages).map(n=>n==='…'?`<span class="pool-page-ellipsis">…</span>`:`<button type="button" class="pool-page ${n===poolPage?'on':''}" data-page="${n}">${n}</button>`).join('');
  pager.innerHTML=`<div class="pool-page-meta"><span>当前显示 ${from}-${to} / ${total} 条</span><label>每页 <select id="poolPageSize"><option value="10" ${poolPageSize===10?'selected':''}>10</option><option value="20" ${poolPageSize===20?'selected':''}>20</option><option value="30" ${poolPageSize===30?'selected':''}>30</option><option value="50" ${poolPageSize===50?'selected':''}>50</option></select> 条</label></div><div class="pool-page-actions"><button type="button" class="pool-page-prev" ${poolPage<=1?'disabled':''}>上一页</button>${pages}<button type="button" class="pool-page-next" ${poolPage>=totalPages?'disabled':''}>下一页</button><label class="pool-page-jump">跳至 <input id="poolPageJump" inputmode="numeric" aria-label="跳转页码"> 页</label></div>`;
  $$('.pool-page',pager).forEach(b=>b.onclick=()=>{const page=Number(b.dataset.page)||1;if(window.BZPoolLoader?.goToPage)window.BZPoolLoader.goToPage(page);else{poolPage=page;applyPoolFilters(false)}});
  const prev=$('.pool-page-prev',pager),next=$('.pool-page-next',pager),size=$('#poolPageSize'),jump=$('#poolPageJump');
  if(prev)prev.onclick=()=>{if(poolPage>1){const page=poolPage-1;if(window.BZPoolLoader?.goToPage)window.BZPoolLoader.goToPage(page);else{poolPage=page;applyPoolFilters(false)}}};
  if(next)next.onclick=()=>{if(poolPage<totalPages){const page=poolPage+1;if(window.BZPoolLoader?.goToPage)window.BZPoolLoader.goToPage(page);else{poolPage=page;applyPoolFilters(false)}}};
  if(size)size.onchange=()=>{const nextSize=Number(size.value)||20;if(window.BZPoolLoader?.setPageSize){window.BZPoolLoader.setPageSize(nextSize).catch(error=>toast(error.message||'生产订单加载失败'))}else{poolPageSize=nextSize;poolPage=1;applyPoolFilters(false)}};
  if(jump)jump.onkeydown=e=>{if(e.key==='Enter'){const page=Math.max(1,Math.min(totalPages,Number(jump.value)||1));if(window.BZPoolLoader?.goToPage)window.BZPoolLoader.goToPage(page);else{poolPage=page;applyPoolFilters(false)}}};
}

function poolRouteSteps(namePath,codePath){
  const names=namePath?namePath.split(' → '):[];
  const codes=codePath?codePath.split(' → '):[];
  return Array.from({length:Math.max(names.length,codes.length)},(_,index)=>({
    name:names[index]||codes[index]||'未维护工序',
    code:codes[index]
  }));
}

function renderPoolRoute(meta){
  if(!meta.routeSteps?.length)return poolEscape(meta.routeDisplay||'未维护路线');
  const route=meta.routeSteps.map(({name,code})=>code&&code!==name?`${name}（${code}）`:name).join(' → ');
  return `<span class="pool-route-line">${poolEscape(route)}</span>`;
}

function renderPoolPlanQuantity(plans, productQuantity){
  if(!plans?.length)return poolEscape(productQuantity);
  const groups=new Map();
  for(const step of plans){
    const label=step.issue?'待核对':Number(step.quantity).toLocaleString('zh-CN');
    if(!groups.has(label))groups.set(label,[]);
    groups.get(label).push(step);
  }
  if(groups.size===1&&!groups.has('待核对'))return poolEscape(groups.keys().next().value);
  return Array.from(groups,([label,steps])=>{
    const names=steps.map(step=>step.processName||step.processCode||'未维护工序');
    const summary=names.length>2?names.slice(0,2).join('、')+'等':names.join('、');
    const detail=steps.map((step,i)=>names[i]+' '+(step.issue||label)).join('，');
    return '<div title="'+poolEscape(detail)+'"><b>'+poolEscape(label)+'</b> <small>'+poolEscape(summary)+'</small></div>';
  }).join('');
}

function poolGradeCell(order){
  const customerId=order._gradeCustomerId;
  if(!poolCanEditDetails()||!customerId||!window.BZAccess?.can('MASTER_DATA_WRITE','write')){
    return `<span class="grade-chip ${poolEscape(order[13].toLowerCase())}">${poolEscape(order[13])}</span>`;
  }
  const grade=poolGradeDrafts.get(customerId)?.grade||order[13];
  const options=['S','A','B','C'].map(value=>`<option ${value===grade?'selected':''}>${value}</option>`).join('');
  return `<select class="pool-grade-edit" aria-label="${poolEscape(customerId)} 客户等级" data-customer="${poolEscape(customerId)}">${options}</select>`;
}

async function refreshPoolAfterOrderChange({showReady=false}={}){
  window.dispatchEvent(new CustomEvent('bz:order-state-changed'));
  try{
    const filter=$('#materialFilter');
    if(showReady&&$('#pool.show')&&lockFilter==='locked'&&filter.value==='shortage'){
      filter.value='ready';
      await window.BZPoolLoader?.setMaterialGroup('ready');
    }else await window.BZPoolLoader?.reset?.();
  }catch(error){
    console.warn('[APS] order count refresh failed',error);
    toast('订单状态已保存，请刷新计划池查看最新数量');
  }
}

const poolSelectionInputs=()=>$$('#orders .pool-order-select');
function syncPoolLockedSelection(){
  if(!poolEditMode||lockFilter!=='locked'){
    poolLockedSelection=null;
    return null;
  }
  const search=$('#search').value.trim(),grade=$('#customerGrade').value;
  const material=$('#materialFilter').value;
  const criteria={
    query:{lock_status:'locked',include_readiness:false,...(material?{material_group:material}:{}),
      ...(stageFilter?{stage_status:stageFilter}:{}),...(search?{search,search_mode:'order_no'}:{}),...(grade?{grade}:{})},
    category:$('#category').value,
    products:[...(poolProductFilter||[])],
    due:poolDueFilter
  };
  const key=JSON.stringify(criteria);
  if(poolLockedSelection?.key!==key){
    poolSelectedOrders.clear();
    poolLockedSelection={key,criteria,matches:null,pending:false};
  }
  return poolLockedSelection;
}

function updatePoolSelectionUi(){
  const lockedScope=syncPoolLockedSelection();
  const inputs=poolSelectionInputs();
  let checked=0;
  for(const input of inputs){
    const row=input.closest('tr');
    input.checked=poolSelectedOrders.has(row.dataset.order);
    input.disabled=poolBatchSaving||!!lockedScope?.pending;
    row.classList.toggle('pool-row-selected',input.checked);
    if(input.checked)checked++;
  }
  const selectPage=$('#poolSelectPage'),clear=$('#poolClearSelection'),lock=$('#poolLockSelected'),force=$('#poolForceMaterial');
  const count=poolSelectedOrders.size,busy=poolBatchSaving||!!lockedScope?.pending||$('#poolSaveEdit').disabled;
  if(lockedScope){
    const total=window.BZPoolLoader?.total?.()??orders.length;
    const allRowsLoaded=total<=orders.length;
    const matches=allRowsLoaded?inputs.map(input=>input.closest('tr').dataset.order):lockedScope.matches;
    selectPage.checked=!!matches?.length&&checked===inputs.length&&matches.every(id=>poolSelectedOrders.has(id));
    selectPage.indeterminate=count>0&&!selectPage.checked;
    selectPage.disabled=busy||!!window.BZPoolLoader?.state.loading||!total||(allRowsLoaded&&!inputs.length);
  }else{
    selectPage.checked=inputs.length>0&&checked===inputs.length;
    selectPage.indeterminate=checked>0&&checked<inputs.length;
    selectPage.disabled=busy||!inputs.length;
  }
  const scopeLabel=lockedScope?'筛选结果':'本页';
  const selectLabel=lockedScope?.pending?'正在全选筛选结果':(selectPage.checked?'取消全选':'全选')+scopeLabel;
  selectPage.setAttribute('aria-label',selectLabel);
  selectPage.title=selectLabel;
  clear.disabled=lock.disabled=busy||!count;
  lock.textContent=count?`全部锁定（${count}）`:'全部锁定';
  const unlock=$('#poolUnlockSelected'),unlockCount=selectedFor('unlock').length,forceCount=selectedFor('force').length;
  unlock.disabled=busy||!unlockCount;
  unlock.textContent=unlockCount?`批量解锁（${unlockCount}）`:'批量解锁';
  force.disabled=busy||!forceCount;
  force.textContent=forceCount?`强制齐套（${forceCount}）`:'强制齐套';
}

async function selectPoolLockedResults(scope){
  const allRowsLoaded=(window.BZPoolLoader?.total?.()??orders.length)<=orders.length;
  scope.pending=!allRowsLoaded;
  if(scope.pending)updatePoolSelectionUi();
  const {query,category,products,due}=scope.criteria;
  try{
    const matches=new Map();
    if(allRowsLoaded){
      for(const input of poolSelectionInputs()){
        const id=input.closest('tr').dataset.order;
        matches.set(id,rowActions(poolFindOrder(id)));
      }
    }else{
      const result=await window.BZApi.allOrders(query);
      for(const row of result.items||[]){
        const actions=lockedOrderActions(row.b_locked,row.c_order_status,row.c_material_ready_status==='EXPECTED'||isMaterialCompleteValue(row.c_material_ready_status));
        if((actions.unlock||actions.force)&&(!category||String(row.c_product_category||'未分类')===category)&&
            (!products.length||products.includes(poolProductName(row)))&&poolDueMatches(row.d_customer_due_time,due)){
          matches.set(row.c_order_id,actions);
        }
      }
    }
    if(syncPoolLockedSelection()!==scope)return;
    scope.matches=[...matches.keys()];
    poolSelectedOrders.clear();
    for(const [id,actions] of matches)poolSelectedOrders.set(id,actions);
    if(!matches.size)toast('当前筛选结果没有可批量处理的订单');
  }catch(error){
    if(syncPoolLockedSelection()===scope)reportPoolLoadError(error);
  }finally{
    if(poolLockedSelection===scope){
      scope.pending=false;
      updatePoolSelectionUi();
    }
  }
}

function bindPoolRowDragging(){
  const clearDrop=()=>$$('#orders .drop-before,#orders .drop-after').forEach(row=>row.classList.remove('drop-before','drop-after'));
  const isAfter=(event,row)=>{
    const bounds=row.getBoundingClientRect();
    return event.clientY>=bounds.top+bounds.height/2;
  };
  for(const row of $$('#orders .pool-drag-row')){
    row.onpointerdown=event=>{
      row.draggable=event.button===0&&!event.target.closest('button,input,select,textarea,label,a,[role="button"]');
    };
    row.ondragstart=event=>{
      if(event.target!==row||!row.draggable){event.preventDefault();return;}
      poolDragId=row.dataset.order;
      row.classList.add('dragging');
      if(event.dataTransfer){
        event.dataTransfer.effectAllowed='move';
        event.dataTransfer.setData('text/plain',poolDragId);
      }
    };
    row.ondragover=event=>{
      if(!poolDragId)return;
      event.preventDefault();
      clearDrop();
      if(row.dataset.order!==poolDragId)row.classList.add(isAfter(event,row)?'drop-after':'drop-before');
    };
    row.ondragleave=event=>{
      if(!row.contains(event.relatedTarget))row.classList.remove('drop-before','drop-after');
    };
    row.ondrop=event=>{
      if(!poolDragId)return;
      event.preventDefault();
      clearDrop();
      movePoolOrder(poolDragId,row.dataset.order,isAfter(event,row));
      poolDragId='';
      applyPoolFilters(false);
    };
    row.ondragend=()=>{
      row.draggable=false;
      row.classList.remove('dragging');
      clearDrop();
      poolDragId='';
    };
  }
}

function renderOrders(list){
  const pageRows=sortPool(list),filteredTotal=pageRows.length;
  for(const order of orders){
    const id=poolKey(order);
    if(!poolSelectedOrders.has(id))continue;
    if(!poolOrderSelectable(order))poolSelectedOrders.delete(id);
    else if(lockFilter==='locked')poolSelectedOrders.set(id,rowActions(order));
  }
  const loadedTotal=orders.length,hasServerSearch=!!window.BZPoolLoader?.state?.search,backendTotal=Number((hasServerSearch?window.BZPoolLoader?.total?.():window.BZPoolLoader?.overallTotal?.())||window.BZPoolLoader?.total?.()||0),total=backendTotal||loadedTotal;
  const loadedCounts=poolStageCounts(),serverStageCounts=window.BZPoolLoader?.stageCounts?.()||{};
  const counts=lockFilter==='locked'&&Object.keys(serverStageCounts).length
    ?{...loadedCounts,...serverStageCounts,locked:Math.max(0,serverStageCounts.locked-serverStageCounts.previewed)}
    :loadedCounts;
  const locked=Number(window.BZPoolLoader?.lockedTotal?.()||0)||loadedTotal-loadedCounts.unlocked;
  const totalEl=$('#poolTotal');if(totalEl)totalEl.textContent=total;
  const poolNavBadge=$('.side button[data-page="pool"] em');if(poolNavBadge)poolNavBadge.textContent=String(window.BZPoolLoader?.unlockedTotal?.()||counts.unlocked);
  const allTab=$('#lockTabs button[data-lock=""]'),unlockedTab=$('#lockTabs button[data-lock="unlocked"]'),lockedTab=$('#lockTabs button[data-lock="locked"]');
  if(allTab)allTab.textContent=`全部 ${total} 单`;if(unlockedTab)unlockedTab.textContent=`未锁 ${Number(window.BZPoolLoader?.unlockedTotal?.()||counts.unlocked)} 单`;if(lockedTab)lockedTab.textContent=`已锁 ${locked} 单`;
  const stageBox=$('#poolStageTabs');
  if(stageBox){
    const showLockedStages=lockFilter==='locked';
    stageBox.hidden=!showLockedStages;
    stageBox.classList.toggle('hide',!showLockedStages);
    const labels={'':`全部 ${locked}`,engine_pending:`待排产 ${counts.locked}`,previewed:`已预排 ${counts.previewed}`,
      scheduled:`已排产 ${counts.scheduled}`,dispatched:`已下发 ${counts.dispatched}`};
    for(const button of stageBox.querySelectorAll('button[data-stage]')){
      button.textContent=labels[button.dataset.stage];
      button.classList.toggle('on',button.dataset.stage===stageFilter);
    }
  }
  const mode=$('#poolSequenceMode');if(mode)mode.textContent=poolCanEditDetails()?'编辑模式：按住行内空白处拖动调序':poolEditMode?'编辑模式：批量处理已锁订单':poolSort==='manual'?'当前按人工生产顺序显示':'急单优先，同组按客户交期从晚到早';
  $('#orders').innerHTML=pageRows.map(o=>{const m=poolMeta[poolKey(o)],complete=materialState(o).startsWith('已齐套'),material=materialState(o),stage=poolStageOf(poolKey(o)),summaryStage=stage==='unlocked'?'unlocked':'locked',displayStage=lockFilter==='locked'?stage:summaryStage,draft=poolEditSnapshot?.items.get(poolKey(o)),seq=draft?.sequence??(m.engineSeq||poolSequence(poolKey(o))),urgent=draft?.urgent??(o[15]==='是');const checkbox=poolEditMode&&poolOrderSelectable(o)?`<input type="checkbox" class="pool-order-select" aria-label="选择订单 ${poolEscape(poolKey(o))}">`:'';const seqCell=`<span class="pool-select-seq${poolEditMode?' editing':''}">${checkbox}<em>${seq}</em></span>`;const urgentCell=poolCanEditDetails()?`<select class="urgent-edit ${urgent?'is-urgent':''}" data-id="${poolKey(o)}"><option value="否" ${urgent?'':'selected'}>否</option><option value="是" ${urgent?'selected':''}>是</option></select>`:`<span class="urgent-chip ${urgent?'yes':'no'}">${urgent?'是':'否'}</span>`;const customer=poolReadable(o[3],o._customerSource),product=poolReadable(o[2],o._productSource);let statusCell='';if(stage==='unlocked'){statusCell=`<button class="plan-state-chip unlocked lock-toggle" data-id="${poolKey(o)}" title="点击锁定订单">未锁</button>`}else if(stage==='locked'||stage==='previewed'){
    const chip=lockFilter==='locked'?stage:'locked';
    const title=chip==='previewed'?'已生成预排，采纳后进入已排产。点击可解锁':'已锁定，点击可解锁';
    statusCell=`<button class="plan-state-chip ${chip} lock-toggle" data-id="${poolKey(o)}" title="${title}">${poolStageText(chip)}</button>`;
  }else if(lockFilter==='locked'){
    statusCell=`<span class="plan-state-chip ${stage}" title="${stage==='scheduled'?'采纳预排版本后进入已排产':'MES 下发成功后进入已下发'}">${poolStageText(stage)}</span>`;
  }else{statusCell=`<span class="plan-state-chip locked" title="已锁订单，进入“已锁”页签可查询详细状态">已锁</span>`}const rowClasses=[`pool-status-${displayStage}`];if(stage!=='unlocked')rowClasses.push('pool-row-locked');if(poolCanEditDetails())rowClasses.push('pool-drag-row');return `<tr data-order="${poolKey(o)}" class="${rowClasses.join(' ')}"><td>${seqCell}</td><td class="pool-order-cell" data-order-id="${poolKey(o)}" tabindex="0" role="button" title="点击查看生产订单详情"><b>${poolEscape(o[0]||'—')}</b></td><td>${customer}</td><td>${poolGradeCell(o)}</td><td>${product}</td><td class="pool-route-cell">${renderPoolRoute(m)}</td><td>${m.spec}</td><td>${renderPoolPlanQuantity(m.operationPlans,o[6])}</td><td><b>${o[7]}</b></td><td class="pool-urgent-cell">${urgentCell}</td><td>${statusCell}</td><td class="pool-remark">${o[18]||'—'}</td><td><button class="material-link ${complete?'complete':'short'}" data-id="${poolKey(o)}">${material}<small>点击查看齐套详情</small></button></td></tr>`}).join('')||'<tr><td colspan="13" class="pool-empty-row">暂无符合条件的生产订单</td></tr>';
  const poolTotal=Number(window.BZPoolLoader?.total?.()||filteredTotal);renderPoolPager(Math.max(filteredTotal,poolTotal),orders.length);
  $$('.pool-order-cell').forEach(cell=>{const open=()=>{const index=orders.findIndex(o=>poolKey(o)===cell.dataset.orderId);if(index>=0)openOrder(index)};cell.onclick=e=>{e.stopPropagation();open()};cell.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();open()}}});
  $$('#orders tr[data-order]').forEach(row=>row.ondblclick=e=>{if(e.target.closest('button,select,input,label'))return;const index=orders.findIndex(o=>poolKey(o)===row.dataset.order);if(index>=0)openOrder(index)});
  $$('.material-link').forEach(b=>b.onclick=()=>openMaterialDetail(b.dataset.id));
  $$('.lock-toggle').forEach(b=>b.onclick=async()=>{const id=b.dataset.id,m=poolMeta[id],stage=poolStageOf(id);if(stage==='scheduled'||stage==='dispatched'){toast('已排产或已下发订单不能直接解锁，请通过版本调整流程处理');return}const beforeLocked=stage!=='unlocked';try{await window.BZApi.request(`/aps/orders/${encodeURIComponent(id)}/lock?locked=${!beforeLocked}`,{method:'POST'});if(beforeLocked){m.locked=false;m.stage='unlocked';delete m.engineSeq;delete m.predicted}else{m.locked=true;m.stage='locked';delete m.predicted}recordPoolLockOperation(id,beforeLocked,!beforeLocked);await refreshPoolAfterOrderChange();toast('订单锁定状态已保存到后端')}catch(error){toast(error.message||'订单锁定操作失败')}});
  $$('#orders .pool-grade-edit').forEach(select=>select.onchange=()=>{
    const customerId=select.dataset.customer;
    const expectedGrade=poolGradeDrafts.get(customerId)?.expectedGrade||orders.find(o=>o._gradeCustomerId===customerId)[13];
    if(select.value===expectedGrade)poolGradeDrafts.delete(customerId);
    else poolGradeDrafts.set(customerId,{customerId,grade:select.value,expectedGrade});
    for(const other of $$('#orders .pool-grade-edit')){
      if(other.dataset.customer===customerId)other.value=select.value;
    }
  });
  $$('.urgent-edit').forEach(sel=>sel.onchange=()=>{const o=poolFindOrder(sel.dataset.id);if(!o)return;const draft=poolEditSnapshot.items.get(poolKey(o));editPoolOrder(o,draft?.sequence??(Number(o[11])||poolSequence(poolKey(o))),sel.value==='是');sel.classList.toggle('is-urgent',sel.value==='是')});
  if(poolEditMode){
    for(const input of poolSelectionInputs()){
      input.onchange=()=>{
        const id=input.closest('tr').dataset.order;
        if(input.checked)selectPoolRow(id);else poolSelectedOrders.delete(id);
        updatePoolSelectionUi();
      };
    }
    if(poolCanEditDetails())bindPoolRowDragging();
  }
  updatePoolSelectionUi();
}

function renderDevices(){if(!$('#devices'))return;$('#devices').innerHTML=devices.map(d=>`<tr><td><b>${d[0]}</b></td><td>${d[1]}</td><td>${d[2]}</td><td>${d[3]}</td><td>${d[4]}</td><td>${d[5]}</td><td>${d[6]}</td><td>${tag(d[7],d[7]==='运行'?'ok':'warn')}</td><td class="${parseInt(d[8])>90?'redtext':''}"><b>${d[8]}</b></td><td><button class="op">详情</button> <button class="op">能力</button></td></tr>`).join('')}
const riskActionTemplates=[];
let risks=riskTemplates.map(r=>[...r]);
let riskActionConfigs=riskActionTemplates.map(c=>({...c,actions:(c.actions||[]).map(a=>({...a}))}));
function riskDateFromTask(task,state){const dayIndex=Math.max(0,Math.min((state.days||[]).length-1,Math.floor(Number(task.start)||0))),day=String(state.days?.[dayIndex]||`${String(new Date().getMonth()+1).padStart(2,'0')}-${String(new Date().getDate()).padStart(2,'0')}`).slice(0,5);return `${new Date().getFullYear()}-${day}`}
function riskWorkshopFromDevice(code,state){return state.devices?.find(d=>d.code===code)?.shop||'待配置'}
function riskTemplateIndex(task){return riskTemplates.findIndex(r=>r[2]===task.order&&String(r[3]||'').includes(String(task.process||'')))}
// V1.9.176：进度偏差属于滚动计划输入，不进入风险与异常清单；风险页仅保留排产结果中的其他风险/异常。
// V1.9.174：风险清单严格跟随当前排产结果中的风险任务。仅当生产订单+工序同时匹配时复用异常模板，禁止按订单号兜底匹配，避免人工计划调整后把新的排产风险误覆盖成历史进度偏差/报工异常数据。
function syncRisksFromResult(){const state=window.BZResultData?.getState?.();if(!state||!Array.isArray(state.tasks))return false;currentRiskVersion=state.version||currentRiskVersion;const source=state.tasks.filter(t=>{if(t.tone!=='risk'||t._riskSuggestedDraft)return false;const ti=riskTemplateIndex(t);return !(ti>=0&&riskTemplates[ti]?.[1]==='进度偏差')});risks=source.map(task=>{const ti=riskTemplateIndex(task),tpl=ti>=0?riskTemplates[ti]:null,order=orders.find(o=>o[0]===task.order),due=order?.[7]||'—',device=task.device||'—',process=task.process||'排产任务';return tpl?[tpl[0],tpl[1],task.order,`${process} / ${device}`,tpl[4],tpl[5],tpl[6],tpl[7],tpl[8],tpl[9]||'—',currentRiskVersion]:['高','交期风险',task.order,`${process} / ${device}`,`当前采纳排产结果中该任务已标记为延期风险`,`客户交期 ${due}`,`调整任务顺序或扩展可用产能`,poolCurrentOperator,'待处理','—',currentRiskVersion]});riskActionConfigs=source.map(task=>{const ti=riskTemplateIndex(task);if(ti>=0&&riskActionTemplates[ti]){const c=riskActionTemplates[ti];return {...c,date:riskDateFromTask(task,state),workshop:riskWorkshopFromDevice(task.device,state),actions:(c.actions||[]).map(a=>({...a}))}}return {date:riskDateFromTask(task,state),workshop:riskWorkshopFromDevice(task.device,state),actions:[{type:'sequence',label:'调整任务顺序'}]}});return true}
const riskSystemActionTypes=new Set(['device','overtime','sequence','rolling']);
function riskSystemActions(i){const cfg=riskActionConfigs[i],actions=cfg?.actions||[];return actions.filter(a=>riskSystemActionTypes.has(a.type))}
function riskActionLabel(i){const actions=riskSystemActions(i);return actions.length===1?actions[0].label:actions.length>1?'处理':'—'}
function riskStatusTag(status){const tone=status==='处理中'?'blue':status==='待确认'?'warn':'neutral';return tag(status,tone)}
function renderBackendRisks(){
  if(window.BZBackendRiskRenderer) { window.BZBackendRiskRenderer(); return true; }
  const snapshot=window.BZBackendRiskSnapshot;
  if(!snapshot)return false;
  const q=($('#riskSearch')?.value||'').trim().toLowerCase();
  const level=$('#riskLevelFilter')?.value||'';
  const type=$('#riskTypeFilter')?.value||'';
  const items=snapshot.items||[];
  const visible=items.filter(item=>(!level||item.c_risk_level===level)&&(!type||item.c_risk_type===type)&&(!q||[item.c_risk_type,item.c_order_id,item.c_order_process_id,item.c_reason_code,item.c_owner_id,JSON.stringify(item.j_impact_data||{})].join(' ').toLowerCase().includes(q)));
  const version=snapshot.version?.c_schedule_version_no||'—';
  $('#riskVersionText')?.replaceChildren(document.createTextNode(version));
  $('#riskVersionScope')?.replaceChildren(document.createTextNode(`仅展示当前采纳版本 ${version} 对应风险 · 按影响等级排序`));
  $('#riskFilterCount')?.replaceChildren(document.createTextNode(`当前显示 ${visible.length} / ${items.length} 条`));
  document.querySelector('.side [data-page="risk"] em')?.replaceChildren(document.createTextNode(String(items.length)));
  const body=$('#risks');
  if(body)body.innerHTML=visible.length?visible.map(item=>`<tr data-risk-id="${item.c_risk_id}"><td>${tag(item.c_risk_level,item.c_risk_level==='高'?'danger':'warn')}</td><td>${item.c_risk_type||'—'}</td><td><b>${item.c_order_id||item.j_impact_data?.orderId||'—'}</b></td><td>${item.c_order_process_id||item.c_task_id||'—'}</td><td>${item.c_reason_code||'—'}</td><td>${item.j_impact_data?.plannedEnd||'—'}</td><td>查看影响并调整排产</td><td>${item.c_owner_id||'待分派'}</td><td>${item.d_closed_time||'—'}</td><td>${item.c_risk_status==='closed'?'已关闭':'待处理'}</td><td>${item.c_risk_status==='open'?`<button class="text-btn bz-close-risk" data-risk-id="${item.c_risk_id}">关闭</button>`:'—'}</td></tr>`).join(''):`<tr><td colspan="11" class="risk-empty">当前筛选条件下暂无风险与异常数据</td></tr>`;
  body?.querySelectorAll('.bz-close-risk').forEach(button=>button.onclick=async()=>{try{await window.BZApi.request(`/aps/risks/${encodeURIComponent(button.dataset.riskId)}/close`,{method:'POST',body:'{}'});toast('风险已关闭');await window.BZBackendHydration?.refresh?.()}catch(error){toast(error.message||'关闭风险失败')}});
  return true;
}

function renderRisks(){if(renderBackendRisks())return;syncRisksFromResult;const q=($('#riskSearch')?.value||'').trim().toLowerCase(),level=$('#riskLevelFilter')?.value||'',type=$('#riskTypeFilter')?.value||'';const current=risks.map((r,i)=>({r,i})).filter(x=>x.r[10]===currentRiskVersion&&x.r[1]!=='进度偏差');const visible=current.filter(({r})=>(!level||r[0]===level)&&(!type||r[1]===type)&&(!q||[r[1],r[2],r[3],r[4],r[5],r[6],r[7],r[8],r[9]].join(' ').toLowerCase().includes(q)));const versionText=$('#riskVersionText'),scope=$('#riskVersionScope'),count=$('#riskFilterCount');if(versionText)versionText.textContent=currentRiskVersion;if(scope)scope.textContent=`仅展示当前采纳版本 ${currentRiskVersion} 对应风险 · 按影响等级排序`;if(count)count.textContent=`当前显示 ${visible.length} / ${current.length} 条`;const badge=document.querySelector('.side [data-page="risk"] em');if(badge)badge.textContent=String(current.length);$('#risks').innerHTML=visible.length?visible.map(({r,i})=>{const actions=riskSystemActions(i),offlineOnly=!actions.length,actionCell=actions.length?`<button class="op rdetail" data-id="${i}">${riskActionLabel(i)}</button>`:'—',statusCell=offlineOnly?'—':riskStatusTag(r[8]);return `<tr><td>${tag(r[0],r[0]==='高'?'danger':'warn')}</td><td>${r[1]}</td><td><b>${r[2]}</b></td><td>${r[3]}</td><td>${r[4]}</td><td class="${r[0]==='高'?'redtext':''}">${r[5]}</td><td>${r[6]}</td><td>${r[7]}</td><td>${r[9]||'—'}</td><td>${statusCell}</td><td>${actionCell}</td></tr>`}).join(''):`<tr><td colspan="11" class="risk-empty">当前筛选条件下暂无风险与异常数据</td></tr>`;$$('.rdetail').forEach(b=>b.onclick=()=>openRisk(+b.dataset.id))}
function bindRiskFilters(){const search=$('#riskSearch'),level=$('#riskLevelFilter'),type=$('#riskTypeFilter'),reset=$('#riskFilterReset');if(search)search.oninput=renderRisks;if(level)level.onchange=renderRisks;if(type)type.onchange=renderRisks;if(reset)reset.onclick=()=>{if(search)search.value='';if(level)level.value='';if(type)type.value='';renderRisks()}}

window.addEventListener('bz:accepted-version-changed',e=>{const v=e?.detail?.version;if(!v)return;currentRiskVersion=v;renderRisks();});
window.addEventListener('bz:result-context-changed',()=>renderRisks());
window.setTimeout(()=>renderRisks(),0);
function renderCapacity(){if(!$('#capacity'))return;$('#capacity').innerHTML='<div class=\"empty-row\">暂无后端产能数据</div>'}
function renderIssues(){if(!$('#issues'))return;$('#issues').innerHTML='<div class=\"empty-row\">暂无后端异常数据</div>'}
function renderInterfaceRows(rows,{compensation=false}={}){
  const root=$('#interfaces');if(!root)return;
  root.replaceChildren();
  if(!rows.length){
    const cell=root.insertRow().insertCell();cell.colSpan=9;cell.className='empty-row';
    cell.textContent=compensation?'暂无 MES 补偿记录':'暂无接口日志';return
  }
  for(const item of rows){
    const row=root.insertRow(),status=item.c_status||item.c_request_status||'—';
    const time=item.d_last_attempt_time||item.d_request_time||'';
    for(const value of [item.c_interface_no||'MES补偿',item.c_direction||'OUT',item.c_batch_id||item.c_business_batch_id,
      String(time).replace('T',' ').slice(0,16),item.n_http_status,item.n_retry_count??0,status,item.c_reason||item.c_error_message]){
      row.insertCell().textContent=value??'—'
    }
    const cell=row.insertCell(),button=document.createElement('button');button.className='op';
    if(compensation){
      if(status==='closed'||!window.BZAccess?.can('MES_COMPENSATION_RETRY','write'))continue;
      const done=status==='success';button.textContent=done?'关闭':'重试';
      button.classList.add(done?'interface-comp-close':'interface-comp-retry');button.dataset.id=item.c_compensation_id
    }else{
      button.textContent='日志';button.onclick=()=>{
        const dialog=document.createElement('dialog'),heading=document.createElement('h3'),summary=document.createElement('pre'),back=document.createElement('button');
        heading.textContent='批次 '+(item.c_business_batch_id||'—');summary.textContent=JSON.stringify(item.j_response_summary||{},null,2);
        back.textContent='返回';back.onclick=()=>dialog.close();dialog.append(heading,summary,back);
        document.body.append(dialog);dialog.onclose=()=>dialog.remove();dialog.showModal()
      }
    }
    cell.append(button)
  }
}
async function renderInterfaces(batch){const root=$('#interfaces');if(!root||!window.BZApi?.accessToken())return;try{const result=await window.BZApi?.integrationLogs?.(batch);renderInterfaceRows(result?.items||[]);}catch(error){root.innerHTML='<tr><td colspan="9" class="empty-row">接口日志加载失败</td></tr>';}}
async function renderCompensations(batch){try{const result=await window.BZApi?.mesCompensations?.('',batch);renderInterfaceRows(result?.items||[],{compensation:true});const root=$('#interfaces');root?.querySelectorAll('.interface-comp-retry').forEach(button=>button.onclick=async()=>{button.disabled=true;try{const result=await window.BZApi.retryMesCompensation(button.dataset.id);toast(`补偿重试完成：${result.status||'已处理'}`);if(batch&&result.status==='success')return returnToDispatch();await renderCompensations(batch);}catch(error){button.disabled=false;toast(error.message||'补偿重试失败')}});root?.querySelectorAll('.interface-comp-close').forEach(button=>button.onclick=async()=>{button.disabled=true;try{await window.BZApi.closeMesCompensation(button.dataset.id);toast('补偿任务已关闭并记录审计');if(batch)return returnToDispatch();await renderCompensations();}catch(error){button.disabled=false;toast(error.message||'关闭补偿失败')}});}catch(error){const root=$('#interfaces');if(root)root.innerHTML='<tr><td colspan="9" class="empty-row">补偿队列加载失败</td></tr>';toast(error.message||'补偿队列加载失败')}}
function returnToDispatch(){
  document.getElementById('returnDispatch')?.remove();
  show('result');window.BZMesPushState?.reopen()
}
window.BZOpenDispatchRecord=async(batch,compensation)=>{
  if(!batch||!window.BZAccess?.can(compensation?'MES_COMPENSATION_VIEW':'INTERFACE_LOG_VIEW'))return;
  show('settings');showSettingsView('interface');
  let back=document.getElementById('returnDispatch');
  if(!back){back=document.createElement('button');back.id='returnDispatch';back.className='outline';
    document.querySelector('.interface-subtools').append(back)}
  back.textContent='返回派工';back.onclick=returnToDispatch;
  if(compensation)await renderCompensations(batch);else await renderInterfaces(batch)
};
function renderCal(){const root=$('#cal');if(root)root.innerHTML='<div class=\"empty-row\">暂无后端日历数据</div>'}
function renderGantt(){if(!$('#gantt'))return}
const activePageStorageKey='bz.activePage';
$('#globalRefreshBtn')?.addEventListener('click',({currentTarget})=>{
  currentTarget.disabled=true;
  window.location.reload();
});
function show(name){
  if(!names[name] || (name==='promise' && !promiseAvailable))name='pool';
  $$('.page').forEach(p=>p.classList.toggle('show',p.id===name));
  $$('.side [data-page]').forEach(b=>b.classList.toggle('on',b.dataset.page===name));
  $('#tab').textContent=names[name][0];$('#crumb').textContent=names[name][1];
  try{window.localStorage.setItem(activePageStorageKey,name)}catch{}
  window.dispatchEvent(new CustomEvent('bz:page-shown',{detail:{page:name}}));
}
// 统一切换系统设置的外层子页面。排产参数内部页由 rule-settings-v1920.js
// 继续管理；其它设置页必须经过这里切换，避免导航按钮因缺少全局函数而失效。
function showSettingsView(target){
  const allowed=new Set(['rules','promise','priority','interface','audit','permission']);
  const view=allowed.has(String(target)) && (target!=='promise' || promiseAvailable)?String(target):'rules';
  $$('[data-settings-view]').forEach(node=>node.classList.toggle('show',node.dataset.settingsView===view));
  $$('.settings-menu [data-settings-target],.settings-menu [data-rule-target]').forEach(node=>{
    const active=node.dataset.settingsTarget===view || (view==='rules' && node.dataset.ruleTarget==='sort');
    node.classList.toggle('on',active);
  });
  const context=$('#settingsContextText');
  const labels={rules:'排产参数',promise:'评估参数 / 可承诺评估',priority:'客户与排产 / 客户等级',interface:'接口与数据 / 接口监控',audit:'审计 / 操作审计',permission:'权限 / 角色与权限'};
  if(context && view!=='rules') context.textContent=labels[view];
  const save=$('#saveSettingsRule');
  if(save) save.style.display=view==='rules'?'':'none';
}
function downloadCsv(filename,headers,rows){const csv='\ufeff'+[headers,...rows].map(row=>row.map(value=>`"${String(value??'').replace(/"/g,'""')}"`).join(',')).join('\n');const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'}));a.download=filename;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),500)}
async function importPoolSupplement(){
  let input=$('#poolSupplementFile');
  if(!input){input=document.createElement('input');input.type='file';input.id='poolSupplementFile';input.accept='.csv,.tsv,.txt';input.hidden=true;document.body.appendChild(input);}
  input.onchange=async()=>{const file=input.files?.[0];if(!file)return;try{const lines=String(await file.text()).split(/\r?\n/).map(x=>x.trim()).filter(Boolean);if(lines.length<2){toast('导入文件没有可用数据');return}const split=line=>line.split(line.includes('\t')?'\t':',');const rows=lines.slice(1).map(split).filter(r=>r[0]);let created=0;for(const r of rows){await window.BZApi.request('/aps/orders',{method:'POST',body:JSON.stringify({order_no:String(r[0]).trim(),order_line_no:String(r[1]||'1'),customer_id:String(r[3]||'待补充客户'),product_id:String(r[2]||'待补充产品'),order_quantity:Number(String(r[4]||0).replace(/,/g,'')),quantity_unit:'件',customer_due_time:r[5]?`${r[5]}T23:59:59+08:00`:null,material_ready_status:String(r[6]||'UNKNOWN')})});created++}await window.BZBackendHydration?.refresh?.();toast(`补充数据已写入后端，新增 ${created} 条订单`)}catch(error){toast(error.message||'补充数据导入失败，未写入后端')}finally{input.value=''}};input.click()
}
function exportRisks(){const current=risks.filter(r=>r[10]===currentRiskVersion&&r[1]!=='进度偏差');downloadCsv(`风险异常_${currentRiskVersion}.csv`,['风险等级','异常类型','生产订单','影响工序/设备','异常原因','交期影响','建议措施','责任人','关闭时间','状态'],current.map(r=>r.slice(0,10)));toast(`已导出 ${current.length} 条风险异常`)}
function locateOrderInResult(order){const orderNo=String(order||'').trim();if(!orderNo)return;const state=window.BZResultData?.getState?.()||{},task=state.tasks?.find(t=>String(t.order)===orderNo),device=state.devices?.find(d=>d.code===task?.device);close();document.querySelector('[data-page="result"]')?.click();if(window.BZResultData?.openAdjustmentTarget){window.BZResultData.openAdjustmentTarget({order:orderNo,process:task?.process||'',currentDevice:task?.device||'',workshop:device?.shop||'待配置'});if(!task)toast(`已打开排产结果，但订单 ${orderNo} 尚未生成甘特任务`)}else toast(`已打开排产结果，订单 ${orderNo} 暂无可定位的甘特任务`)}
function openDrawer(title,html,options={}){$('#drawerTitle').textContent=title;$('#drawerBody').innerHTML=html;const drawer=$('#drawer'),footer=$('.drawer>footer'),footerPrimary=$('.drawer>footer .primary');if(footer)footer.style.display=options.hideFooter?'none':'';if(footerPrimary){footerPrimary.style.display=options.hidePrimary?'none':'';footerPrimary.onclick=typeof options.primaryHandler==='function'?options.primaryHandler:null}drawer.classList.toggle('promise-evidence-drawer',!!options.promiseEvidence);drawer.classList.toggle('pool-audit-drawer',!!options.poolAudit);$('#mask').classList.add('show');drawer.classList.add('show')}function close(){$('#mask').classList.remove('show');const drawer=$('#drawer');drawer.classList.remove('show');drawer.classList.remove('promise-evidence-drawer');drawer.classList.remove('pool-audit-drawer')}
function capacityEvidence(r,w){
const id=r[0],result=r[9],trial=r[8],due=r[5],finish=r[10],reason=r[12],product=r[3];
let title='为什么可以生产',tone='ok',summary='有限产能试排已找到满足当前约束的可执行时间窗。',rows=[];
const commonPass=()=>{
  const resource=product.includes('笔记本')?'前道印刷 + 后道锁线/装订候选资源完整':product.includes('礼盒')?'前道印刷、覆膜、烫金/压痕 + 后道礼盒资源均有候选设备':'前道印刷、覆膜/烫金/压痕 + 后道制袋资源均有候选设备';
  return [
    ['资源匹配',resource,'满足'],
    ['冻结计划后时窗',`前道 ${w.front}；后道 ${w.back}`,'有可用窗口'],
    ['有限产能',`已扣除锁定任务、班次停机与切换时间，试排结果：${trial}`,'产能满足'],
    ['交期校验',`最早完工 ${finish}；客户要求交期 ${due}`,'可按期']
  ];
};
if(result==='可按期生产'){
  rows=commonPass();
}else if(result==='可生产但会延期'){
  title='为什么会延期';tone='danger';summary='工艺和设备均可生产，但交期前的可用产能不足，最早完工时间晚于客户要求交期。';
  rows=[['资源匹配','工艺路线与候选设备匹配成功','可生产'],['产能证据',reason,'交期前不足'],['试排时间窗',`前道 ${w.front}；后道 ${w.back}`,'已顺延'],['交期校验',`最早完工 ${finish}；客户要求 ${due}`,'延期']];
}else if(result==='条件可生产'){
  tone='warn';
  if(String(trial).includes('委外')){
    title='为什么要委外';summary='自有资源无法在目标时间窗内闭环，但已维护可用委外路径，采用委外后可以满足交期。';
    rows=[['受限工序','局部 UV 工序','需外部能力'],['自有资源证据','当前自有资源在目标时间窗内无满足该工艺的可用能力','自制不可行'],['委外规则','该工序已配置“可委外”，存在经确认的外部承接能力','允许委外'],['委外后结果',`委外后最早完工 ${finish}；客户要求 ${due}`,'可按期']];
  }else if(String(trial).includes('加班')){
    title='为什么需要加班';summary='标准班次下关键设备时窗不足，增加明确的加班能力后才能满足客户交期。';
    rows=[['关键设备','HJ-02 复合烫金压痕机','可生产'],['标准班次','扣除锁定任务和切换后，交期前仍缺少约 2 小时','产能缺口'],['改善条件','增加 HJ-02 晚班加班 2 小时','补足缺口'],['加班后结果',`最早完工 ${finish}；客户要求 ${due}`,'可按期']];
  }else if(String(trial).includes('到料')){
    title='为什么要等待到料';summary='设备能力本身可满足，但物料最早可用时间限制了试排起点；到料后仍存在可执行产能窗口。';
    rows=[['物料前置条件',r[7],'限制开工'],['产能校验','从确认到料时间开始重新试排，前后道均可找到连续窗口','产能满足'],['试排时间窗',`前道 ${w.front}；后道 ${w.back}`,'可执行'],['交期校验',`最早完工 ${finish}；客户要求 ${due}`,'到料后按期']];
  }else if(String(trial).includes('替代料')){
    title='为什么需要替代料';summary='原物料条件阻断开工，采用已验证替代料并完成审批后，当前有限产能可以承接。';
    rows=[['原物料条件',r[7],'暂不满足'],['替代条件','已验证替代膜 + 审批','可解除物料阻断'],['产能校验',`解除物料阻断后，前道 ${w.front}；后道 ${w.back}`,'有可用窗口'],['试排结果',`最早完工 ${finish}；客户要求 ${due}`,'条件满足后按期']];
  }else rows=[['条件来源',reason,'需先满足'],['资源匹配','工艺与设备基础条件可满足','可生产'],['试排时间窗',`前道 ${w.front}；后道 ${w.back}`,'条件满足后可排'],['交期校验',`最早完工 ${finish}；客户要求 ${due}`,'条件生产']];
}else if(result==='当前不可生产'){
  title='为什么不能做';tone='danger';summary='存在制造硬阻断，有限产能试排无法形成可执行资源链，因此不是“排晚了”，而是当前没有可落地的生产路径。';
  rows=[['制造阻断',reason,'硬阻断'],['候选设备','无法形成完整候选设备集合','不可试排'],['替代路径','无已确认的替代设备或委外能力','无替代'],['试排结果','无法生成有效时间窗','当前不可生产']];
}else{
  title='为什么暂无法判断';tone='neutral';summary='关键输入数据不完整，系统不能构造完整的候选资源或最早开工时间，因此不把“数据不足”误判为“不能生产”。';
  rows=[['物料数据','关键再生纸缺少确认到料时间','数据缺失'],['最早开工','无法确定物料最早可用时间','无法计算'],['有限产能','无法确定试排起点，暂不占用未来设备时窗','未试排'],['需要补齐','确认到料时间','补齐后重评']];
}
return{title,tone,summary,rows};
}
function capacityEvidenceHtml(cap){return `<div class="capacity-evidence ${cap.tone}"><div class="capacity-evidence-head"><span><b>试排证据 · ${cap.title}</b><small>${cap.summary}</small></span>${tag('证据快照',cap.tone)}</div><div class="capacity-evidence-table"><div class="capacity-evidence-row head"><b>证据项</b><b>本次试排事实</b><b>判断</b></div>${cap.rows.map(x=>`<div class="capacity-evidence-row"><em>${x[0]}</em><span>${x[1]}</span><strong>${x[2]}</strong></div>`).join('')}</div></div>`}
function promiseStep(no,titleText,status,detail,tone='ok',extra=''){return `<article class="${extra?'capacity-step':''}"><i>${no}</i><span><b>${titleText}</b><small>${detail}</small>${extra}</span>${tag(status,tone)}</article>`}
function openPromiseById(id){const i=promiseRecords.findIndex(r=>r[0]===id);if(i<0){toast('未找到该评估单，列表可能已刷新，请重新打开');return}openPromise(i)}
function openPromise(i){const r=promiseRecords[i];if(!r){toast('评估单数据不存在，请刷新列表后重试');return}const w=promiseStage(r),cap=capacityEvidence(r,w);const stepHtml=promiseStep(1,'产品与工艺可制造性',r[6],r[6]==='可制造'?'路线与候选设备匹配完成':r[12],r[6]==='可制造'?'ok':r[6]==='待确认'?'warn':'danger')+promiseStep(2,'物料可满足性',r[7],r[7]==='已齐套'?'关键物料满足计划开工需求':r[12],r[7]==='已齐套'?'ok':r[7].startsWith('待到料')?'warn':'danger')+promiseStep(3,'有限产能试排',r[8],cap.summary,cap.tone,capacityEvidenceHtml(cap))+promiseStep(4,'交期承诺计算',r[9],`前道 ${w.front}；后道 ${w.back}；包装按后道完工后 +N天计算`,promiseClass(r[9]));openDrawer(`${r[0]} · 可承诺评估详情`,`<section class="promise-result ${promiseClass(r[9])}"><span><small>评估结论</small><b>${r[9]}</b></span><span><small>客户要求交期</small><b>${r[5]}</b></span><span><small>最早完工</small><b>${r[10]}</b></span><span><small>包装车间</small><b>${w.packText}</b></span></section><section class="detail"><h3>评估单信息与评估快照</h3><div><p><small>客户 / 等级</small><b>${r[1]} · ${r[2]}级</b></p><p><small>产品 / 数量</small><b>${r[3]} · ${r[4]}件</b></p><p><small>创建时间</small><b>${r[14]||'—'}</b></p><p><small>来源 / 系统询单号</small><b>${r[16]||'系统存量'}${r[15]?` · ${r[15]}`:''}</b></p><p><small>数据基线</small><b>${r[18]||'后端加载中'}</b></p><p><small>规则版本</small><b>可承诺规则 ${promiseRuleVersion}</b></p></div></section><section class="detail"><h3>四层评估过程</h3><div class="promise-steps">${stepHtml}</div></section><section class="detail"><h3>主要原因与处理方案</h3><div class="promise-action"><b>${r[12]}</b><p>${r[9]==='可按期生产'?'当前条件下可直接承诺客户交期。':r[9]==='可生产但会延期'?'当前试排存在延期，建议采用加班、替代设备或顺序调整后重新评估，并明确新的前后道时间窗。':r[9]==='条件可生产'?'满足所列条件后可生产，采纳方案后应重新试排并形成新的评估版本。':r[9]==='当前不可生产'?'需补充可用设备能力或确认委外渠道后才能重新判断。':'先补齐工艺路线、设备能力或到料信息，再重新评估。'}</p><button class="primary reevaluate">按改善方案重新评估</button></div></section>`,{promiseEvidence:true});$('.drawer .reevaluate').onclick=()=>runPromise()}
async function runPromise(){
  if(!window.BZApi){toast('后端接口未连接');return}
  const modal=$('#modal'); modal?.classList.add('show'); $('#view')?.classList.add('hide');
  try{ const data=await window.BZApi.evaluations(); window.BZPrototypeState?.hydrateEvaluations?.(data.items||[]); await window.BZBackendHydration?.refresh?.(); modal?.classList.remove('show'); $('#view')?.classList.remove('hide'); toast(`评估数据已从后端刷新：${(data.items||[]).length} 条`); }
  catch(error){ modal?.classList.remove('show'); $('#view')?.classList.remove('hide'); toast(error.message||'可承诺评估失败'); }
}
function materialArrivalInputValue(value){if(!value)return '';const date=new Date(value);return Number.isNaN(date.getTime())?'':date.toLocaleString('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).replace(' ','T');}
function requiredMaterialArrival(){const input=$('#forceArrivalTime'),value=input?.value;if(!value){toast('请填写预计到料时间');input?.focus();return null}const date=new Date(value+'+08:00');if(Number.isNaN(date.getTime())){toast('请填写有效的预计到料时间');input?.focus();return null}return date.toISOString();}
function openPoolBatchMaterial(){
  if(!poolEditMode||lockFilter!=='locked'||poolBatchSaving||syncPoolLockedSelection()?.pending||!poolSelectedOrders.size)return;
  const orderIds=selectedFor('force');
  if(!orderIds.length)return;
  openDrawer('批量强制齐套',`<section class="detail">
    <h3>已选 ${orderIds.length} 条缺料订单</h3>
    <form class="adjust-form" id="poolForceForm">
      <label class="full">预计到料时间（北京时间）<input id="forceArrivalTime" type="datetime-local" step="60" required><small>所选订单的排程开工时间不早于此时间。</small></label>
      <label class="full">强制齐套原因<textarea id="forceReason" maxlength="200" required></textarea></label>
      <button class="primary full" type="submit">确认强制齐套</button>
    </form></section>`,{hidePrimary:true});
  const form=$('#poolForceForm'),submit=$('button[type="submit"]',form);
  form.onsubmit=async event=>{
    event.preventDefault();
    if(poolBatchSaving)return;
    const expectedArrivalTime=requiredMaterialArrival();
    const reason=$('#forceReason').value.trim();
    if(!expectedArrivalTime)return;
    if(!reason){toast('请填写强制齐套原因');$('#forceReason').focus();return}
    poolBatchSaving=submit.disabled=true;
    updatePoolSelectionUi();
    try{
      const result=await window.BZApi.request('/aps/orders/material-exceptions/batch',{
        method:'POST',body:JSON.stringify({orderIds,reason,expectedArrivalTime})
      });
      const updated=new Set(result.updatedOrderIds),already=new Set(result.alreadyReadyOrderIds);
      for(const order of orders){
        const id=poolKey(order);
        if(updated.has(id))poolMeta[id].expectedArrivalTime=expectedArrivalTime;
        if(updated.has(id))order[9]='READY';
      }
      poolSelectedOrders.clear();
      poolEditMode=false;
      setPoolEditUi();
      applyPoolFilters();
      if($('#drawerBody').contains(form))close();
      await refreshPoolAfterOrderChange({showReady:true});
      toast(`已强制齐套 ${updated.size} 单${already.size?`，另有 ${already.size} 单已齐套`:''}`);
    }catch(error){toast(error.message||'批量强制齐套失败')}
    finally{poolBatchSaving=submit.disabled=false;updatePoolSelectionUi()}
  };
  $('#forceArrivalTime').focus();
}
function materialQuantity(value){
  return value==null?'—':Number(value).toLocaleString('zh-CN',{maximumFractionDigits:6});
}
function purchaseQuantityCell(item,sourceField,orderField){
  const purchases=item.purchases||[];
  const allocated=materialQuantity(item[orderField]);
  if(!purchases.length)return allocated;
  const sourceUnit=purchases[0].unit;
  const commonUnit=purchases.every(p=>p.unit===sourceUnit);
  const total=purchases.reduce((sum,p)=>sum+Number(p[sourceField]),0);
  const converted=commonUnit&&sourceUnit!==item.unit;
  const perOrder=commonUnit&&(converted||Math.abs(total-Number(item[orderField]))>0.0000005);
  const lines=purchases.map(p=>`${p.billNo} · ${materialQuantity(p[sourceField])} ${p.unit||''}`);
  const display=commonUnit?materialQuantity(total)+(converted?' '+poolEscape(sourceUnit):''):allocated;
  return `<span title="${poolEscape(lines.join('\n'))}">${display}</span>${perOrder?`<small class="purchase-share">本单 ${allocated} ${converted?poolEscape(item.unit):''}</small>`:''}`;
}
function materialDetailRow(item){
  const available=purchaseQuantityCell(item,'receivedQuantity','availableQuantity');
  const expected=purchaseQuantityCell(item,'requestedQuantity','expectedQuantity');
  const times=(item.arrivalTimes||[]).map(t=>new Date(t).toLocaleString('sv-SE',{timeZone:'Asia/Shanghai'}));
  const overdue=Number(item.overdueQuantity)>0;
  const dates=times.length?times.map(poolEscape).join('<br>'):poolEscape(item.arrivalDate||'—');
  return `<tr><td><b>${poolEscape(item.materialCode||'—')}</b></td><td>${poolEscape(item.materialName||'—')}</td>
    <td>${materialQuantity(item.requiredQuantity)}</td><td>${available}</td>
    <td class="${item.shortage>0?'redtext':''}">${materialQuantity(item.shortage)}</td><td>${expected}</td>
    <td>${dates}${overdue?`<small class="purchase-share">逾期未入库 ${materialQuantity(item.overdueQuantity)}</small>`:''}</td></tr>`;
}
async function openMaterialDetail(id,orderNo){
  const row=poolFindOrder(id);
  if(!row && !orderNo)return false;
  const previous=row?.[9]||'待核实';
  let readiness={status:previous,items:[]};
  try{readiness=await window.BZApi.request(`/aps/orders/${encodeURIComponent(id)}/material-readiness`)}catch(error){if(orderNo)throw error;toast(error.message||'物料齐套明细加载失败')}
  const status=readiness.status||previous,items=Array.isArray(readiness.items)?readiness.items:[],complete=['READY','齐套','已齐套'].includes(status);
  const purchase=readiness.source==='K3_PUR_REQUISITION',expected=status==='EXPECTED';
  const overdue=status==='SHORTAGE'&&items.some(item=>item.overdueQuantity>0);
  const label=readiness.manualRelease?'已齐套（人工放行）':expected?'预计齐套':complete?'已齐套':overdue?'缺料 · 逾期未入库':'缺料 / 数据不完整';
  const treatment=expected?'可自动排程，开工不早于预计齐套时间':complete?'可进入执行排程':overdue?'等待确认入库或更新预计到货时间':'保留在计划池，暂不进入执行排程';
  const rows=items.length?items.map(materialDetailRow).join(''):`<tr><td colspan="7" class="empty-row">${readiness.identityUnresolved?'金蝶生产订单行待核对，暂无法匹配采购申请':purchase?'金蝶暂无该生产明细的用料清单':'BOM 中暂无物料明细'}</td></tr>`;
  const forceSection=complete||expected||!window.BZAccess?.can('ORDER_LOCK','write')?'':`<section class="detail force-complete"><h3>人工调整 · 强制齐套</h3><p class="force-warning"><b>注意：</b>强制齐套只对当前生产订单生效，不修改 ERP 库存、采购结果或物料主数据；必须填写现场确认原因并留痕。</p><div class="adjust-form"><label>覆盖范围<input value="仅当前生产订单" readonly></label><label>原齐套结果<input value="${poolEscape(label)}" readonly></label><label class="full">预计到料时间（北京时间，必填）<input id="forceArrivalTime" type="datetime-local" step="60" required value="${materialArrivalInputValue(readiness.expectedArrivalTime)}"><small>排程开工时间不早于预计到料时间，非工作时段顺延至可用班次。</small></label><label class="full">强制齐套原因<textarea id="forceReason" maxlength="200" placeholder="例如：线下已备料、替代料已确认或库存数据延迟"></textarea></label><button class="primary force-material">确认强制齐套</button></div></section>`;
  openDrawer(`${orderNo||id} · 物料齐套详情`,`<section class="material-summary ${complete?'complete':'short'}"><span><small>系统齐套判定</small><b>${label}</b></span><span><small>物料明细</small><b>${items.length} 项</b></span><span><small>数据来源</small><b>${purchase?'金蝶用料清单 + 采购申请单':'BOM + 库存数据库'}</b></span><span><small>排程处理</small><b>${treatment}</b></span></section><section class="detail material-detail"><h3>订单物料齐套明细</h3><div class="material-table purchase-table"><table><thead><tr><th>物料编码</th><th>物料名称</th><th>需求数量</th><th>当前可用数量</th><th>缺口数量</th><th>预计到料数量</th><th>预计到料时间（北京）</th></tr></thead><tbody>${rows}</tbody></table></div></section>${readiness.expectedArrivalTime?`<section class="detail"><h3>预计齐套与排程限制</h3><p>最早可开工时间：<b>${materialArrivalInputValue(readiness.expectedArrivalTime).replace('T',' ')}</b>（北京时间）</p><p>排程开工时间不早于此时间。</p></section>`:''}${forceSection}`,{hidePrimary:true});
  const forceButton=$('.force-material');
  if(forceButton)forceButton.onclick=async()=>{const ticket=window.BZEngineIssues?.capture('pool',id);const expectedArrivalTime=requiredMaterialArrival();if(!expectedArrivalTime)return;const reason=$('#forceReason')?.value.trim();if(!reason){toast('请先填写强制齐套原因');$('#forceReason')?.focus();return}try{await window.BZApi.request(`/aps/orders/${encodeURIComponent(id)}/material-exception`,{method:'POST',body:JSON.stringify({enabled:true,reason,expectedArrivalTime,lockAfterException:true})});await refreshPoolAfterOrderChange({showReady:true});close();window.BZEngineIssues?.saved(ticket);toast(`${id} 已强制齐套并自动进入已锁订单`)}catch(error){toast(error.message||'强制齐套保存失败')}};
  return true;
}
function openOrder(i){const o=orders[i],m=poolMeta[poolKey(o)],productionNo=poolDisplayNo(o),salesNo=o._salesSame?`无独立销售订单号（源编号：${o._salesSource||o[1]}）`:o[1],outsource=window.BZOutsourceFlow?.orderSection?.(o)||'';openDrawer(`${productionNo} · ${o[2]}`,`<section class="detail"><h3>订单信息</h3><div><p><small>生产订单</small><b>${productionNo}</b></p><p><small>销售订单</small><b>${salesNo}</b></p><p><small>客户 / 等级</small><b>${o[3]} · <span class="grade-chip ${o[13].toLowerCase()}">${o[13]}</span></b></p><p><small>客户交期</small><b>${o[7]}</b></p><p><small>生产单据类型</small><b>${m.billTypeName||'未维护'}</b></p><p><small>计划开工时间</small><b>${m.plannedStartTime||'未维护'}</b></p><p><small>计划完工时间</small><b>${m.plannedFinishTime||'未维护'}</b></p><p><small>产品 / 规格</small><b>${o[2]} · ${m.spec}</b></p><p><small>固定工艺路线</small><b>${m.routeCode||'产品未维护路线'}</b></p><p><small>计划数量</small><b>${o[6]}</b></p><p><small>订单类型</small><b>${o[14]}</b></p><p><small>计划状态</small><b>${poolStageText(poolKey(o))}</b></p></div></section><section class="detail"><h3>物料齐套</h3><div><p><small>齐套状态</small><b>${poolEscape(materialState(o))}</b></p><p><small>数据来源</small><b>${m.materialExceptionAuthorized?'ERP 齐套结果 · 授权例外放行':'订单物料齐套明细'}</b></p><p><small>更新时间</small><b>${m.updatedAt||'—'}</b></p><p><small>排程处理</small><b>${poolMaterialTreatment(poolKey(o))}</b></p></div></section>${outsource}${m.materialExceptionAuthorized?`<section class="detail force-audit"><h3>缺料例外放行记录</h3><div><p><small>授权原因</small><b>${m.materialException?.reason||'授权缺料订单进入本次排程'}</b></p><p><small>操作人</small><b>${m.materialException?.operator||poolCurrentOperator}</b></p><p><small>操作时间</small><b>${m.materialException?.time||'—'}</b></p><p><small>执行边界</small><b>仅当前生产订单；排产结果保留物料风险标识</b></p></div></section>`:''}`,{primaryHandler:()=>locateOrderInResult(o[0])});window.BZOutsourceFlow?.bindOrderSection?.(o);
  const status=document.createElement('p');status.id='openOrderSourceState';status.dataset.orderId=poolKey(o);
  $('#drawerBody').prepend(status);refreshOpenOrderStatus()
}
async function refreshOpenOrderStatus(){
  const node=$('#openOrderSourceState');
  if(!node||!$('#drawer.show')||!$('#pool.show'))return;
  try{
    const row=await window.BZApi.request('/aps/orders/'+encodeURIComponent(node.dataset.orderId)+'/source-status');
    if(node.isConnected&&row.status)node.textContent='金蝶业务状态　'+row.status
  }catch(error){if(node.isConnected)node.textContent=error.message}
}
window.addEventListener('bz:backend-data-refreshed',refreshOpenOrderStatus);
window.addEventListener('focus',refreshOpenOrderStatus);
function openMaterialDetailLegacy(id){const o=poolFindOrder(id),m=poolMeta[id],forced=m.forcedComplete,released=!!m.materialExceptionAuthorized,eligible=poolMaterialEligible(id);const rows=materialLines[id]||[];const original=forced?forced.original:o[9],complete=isMaterialCompleteValue(o[9]);openDrawer(`${id} · 物料齐套详情`,`<section class="material-summary ${complete?'complete':released?'exception':'short'}"><span><small>系统齐套判定</small><b>${materialState(o)}</b></span><span><small>原始齐套率</small><b>${original}</b></span><span><small>数据来源</small><b>${forced?'人工覆盖 ERP 结果':released?'ERP · 授权例外放行':'ERP · 当前生产订单'}</b></span><span><small>排程处理</small><b>${poolMaterialTreatment(id)}</b></span></section><section class="detail material-detail"><h3>订单物料齐套明细</h3><div class="material-table"><table><thead><tr><th>物料</th><th>需求数量</th><th>可用数量</th><th>缺口</th><th>预计到料</th></tr></thead><tbody>${rows.map(r=>`<tr><td><b>${r[0]}</b></td><td>${r[1]}</td><td>${r[2]}</td><td class="${r[3]!=='—'?'redtext':''}">${r[3]}</td><td>${r[4]}</td></tr>`).join('')}</tbody></table></div></section>${forced?`<section class="detail force-audit"><h3>人工强制齐套记录</h3><div><p><small>调整原因</small><b>${forced.reason}</b></p><p><small>覆盖范围</small><b>仅当前生产订单</b></p><p><small>操作人</small><b>${forced.operator}</b></p><p><small>操作时间</small><b>${forced.time}</b></p></div><button class="outline cancel-force">取消强制齐套</button></section>`:released?`<section class="detail force-audit"><h3>缺料例外放行记录</h3><div><p><small>授权原因</small><b>${m.materialException?.reason||'授权缺料订单进入本次排程'}</b></p><p><small>覆盖范围</small><b>仅当前生产订单</b></p><p><small>操作人</small><b>${m.materialException?.operator||poolCurrentOperator}</b></p><p><small>操作时间</small><b>${m.materialException?.time||'—'}</b></p><p><small>执行边界</small><b>允许进入排产，但保留物料风险标识</b></p></div><button class="outline cancel-material-release">撤销例外放行</button></section>`:!complete?`<section class="detail force-complete"><h3>人工调整 · 强制齐套</h3><p class="force-warning"><b>注意：</b>强制齐套后，APS 将把当前生产订单判定为已齐套并允许进入排程；不会修改 ERP 库存、采购结果或物料主数据。</p><div class="adjust-form"><label>覆盖范围<input value="仅当前生产订单" readonly></label><label>原齐套结果<input value="缺料 · ${o[9]}" readonly></label><label class="full">预计到料时间（北京时间，必填）<input id="forceArrivalTime" type="datetime-local" step="60" required value="${materialArrivalInputValue(m.expectedArrivalTime)}"><small>排程开工时间不早于预计到料时间，非工作时段顺延至可用班次。</small></label><label class="full">强制齐套原因<textarea id="forceReason" placeholder="请填写已确认可替代、线下备料、库存数据延迟等具体原因"></textarea></label><button class="primary force-material">确认强制齐套</button></div></section>`:''}`,{hidePrimary:true});if($('.force-material'))$('.force-material').onclick=async()=>{const expectedArrivalTime=requiredMaterialArrival();if(!expectedArrivalTime)return;const reason=$('#forceReason').value.trim();if(!reason){toast('请先填写强制齐套原因');$('#forceReason').focus();return}await window.BZApi.request(`/aps/orders/${encodeURIComponent(id)}/material-exception`,{method:'POST',body:JSON.stringify({enabled:true,reason,expectedArrivalTime})});await window.BZBackendHydration?.refresh?.();close();toast(`${id} 已写入后端缺料例外放行`)};if($('.cancel-force'))$('.cancel-force').onclick=()=>{o[9]=forced.original;delete m.forcedComplete;close();applyPoolFilters();toast(`${id} 已取消强制齐套，恢复 ERP 原始齐套结果`)};if($('.cancel-material-release'))$('.cancel-material-release').onclick=()=>{delete m.materialExceptionAuthorized;delete m.materialException;close();applyPoolFilters();toast(`${id} 已撤销缺料例外放行，恢复为暂不进入执行排程`)}}
function openSortAdjust(id){const o=poolFindOrder(id),m=poolMeta[id];if(!o)return;openDrawer(`${id} · 人工调整排程顺序`,`<section class="detail"><h3>订单信息</h3><div><p><small>客户 / 等级</small><b>${o[3]} · ${o[13]}级</b></p><p><small>客户交期</small><b>${o[7]}</b></p><p><small>产品 / 规格</small><b>${o[2]} · ${m.spec||'—'}</b></p><p><small>计划状态</small><b>${poolStageText(poolKey(o))}</b></p></div></section><section class="detail"><h3>人工调整</h3><div class="adjust-form"><label>调整方式<select><option>上移1位</option><option>置顶</option><option>下移1位</option></select></label><label>有效范围<select><option>仅本次排程</option><option>至计划发布</option></select></label><label>调整原因<textarea></textarea></label><button class="primary save-adjust">保存调整并留痕</button></div></section>`);$('.save-adjust').onclick=async()=>{try{const sequence=Math.max(1,poolSequence(id)-1);await window.BZApi.request('/aps/orders/pool-edit',{method:'POST',body:JSON.stringify({items:[{orderId:id,sequence,urgent:o[15]==='是',expectedVersion:o[19]}]})});close();await window.BZBackendHydration?.refresh?.();toast('人工调整已保存到后端并记录审计')}catch(error){toast(error.message||'人工调整保存失败')}}}
function openSortRule(){openDrawer('排程顺序与少换模规则',`<section class="detail"><h3>计划池显示顺序</h3><div class="sort-explain"><p><i>1</i><b>客户等级</b><span>S → A → B → C</span></p><p><i>2</i><b>客户交期</b><span>同等级内按交期正序</span></p><p><i>3</i><b>人工调整</b><span>作为排程输入，完整留痕</span></p></div></section><section class="detail"><h3>排程引擎优化参数</h3><div class="adjust-form"><label>同产品同规格交期阈值<input value="3 天"></label><label>集中排产目标<input value="减少换模、换型和调机次数" readonly></label><label>跨客户等级集中<select><option>不允许</option><option>允许，但不得影响高等级订单</option></select></label><label>保护规则<input value="不得造成更高等级或更早交期订单延期" readonly></label><button class="primary save-rule">保存并发布 V1.4</button></div></section>`);$('.save-rule').onclick=async()=>{try{const data=await window.BZApi.rules();const draft=(data.items||[]).find(x=>x.c_rule_status!=='published')||(data.items||[])[0];if(!draft){toast('暂无可发布排程规则');return}await window.BZApi.request(`/aps/rules/${encodeURIComponent(draft.c_rule_version_id)}/publish`,{method:'POST'});close();toast(`排程规则 ${draft.c_rule_version_no||draft.c_rule_version_id} 已发布`)}catch(error){toast(error.message||'排程规则发布失败')}}}
function riskActionButtons(i){const cfg=riskActionConfigs[i]||{actions:[]};return cfg.actions.map((a,n)=>({a,n})).filter(x=>riskSystemActionTypes.has(x.a.type)).map((x,k)=>`<button class="${k===0?'primary':'outline'} risk-action-btn" data-risk-index="${i}" data-risk-action-index="${x.n}">${x.a.label}</button>`).join('')}
function openRisk(i){const r=risks[i],cfg=riskActionConfigs[i]||{};openDrawer(`${r[2]} · ${r[1]}`,`<section class="detail"><h3>异常信息</h3><div><p><small>影响工序 / 设备</small><b>${r[3]}</b></p><p><small>责任人</small><b>${r[7]}</b></p><p><small>异常原因</small><b>${r[4]}</b></p><p><small>交期影响</small><b class="redtext">${r[5]}</b></p><p><small>关闭时间</small><b>${r[9]||'—'}</b></p><p><small>计划日期 / 车间</small><b>${cfg.date||'—'} · ${cfg.workshop||'—'}</b></p></div></section><section class="detail risk-handle"><h3>处理建议</h3><div class="risk-suggest-box"><b>${r[6]}</b><p>操作项按建议措施执行，不再统一使用“采纳建议并局部重排”。</p><div class="risk-action-row">${riskActionButtons(i)}</div></div></section>`,{hidePrimary:true,hideFooter:true});$$('.risk-action-btn').forEach(b=>b.onclick=()=>openRiskAction(+b.dataset.riskIndex,+b.dataset.riskActionIndex))}
function riskTimePlus(base,hours){const [hh,mm]=base.split(':').map(Number),total=hh*60+mm+Math.round(hours*60);return `${String(Math.min(23,Math.floor(total/60))).padStart(2,'0')}:${String(total%60).padStart(2,'0')}`}
function riskOrderInfo(order){const o=poolFindOrder(order);return o?`${o[2]} · ${o[6]}件 · 客户交期 ${o[7]}`:'当前生产订单'}
function openRiskAction(i,actionIndex){const r=risks[i],cfg=riskActionConfigs[i],a=cfg.actions[actionIndex];if(!a)return;
  if(a.type==='rolling'){close();show('rolling');const q=$('#actualSearch');if(q){q.value=r[2];q.dispatchEvent(new Event('input',{bubbles:true}))}toast(`${r[2]} 已定位到滚动计划`);return;}
  if(['device','overtime','sequence'].includes(a.type)){
    const process=String(r[3]||'').split('/')[0].trim(),currentDevice=String(r[3]||'').includes('/')?String(r[3]).split('/')[1].trim():'—';
    const common=`<section class="detail"><h3>风险详细情况</h3><div><p><small>生产订单</small><b>${r[2]}</b></p><p><small>订单信息</small><b>${riskOrderInfo(r[2])}</b></p><p><small>影响工序 / 设备</small><b>${r[3]}</b></p><p><small>计划日期 / 车间</small><b>${cfg.date||'—'} · ${cfg.workshop||'—'}</b></p><p><small>异常原因</small><b>${r[4]}</b></p><p><small>交期影响</small><b class="redtext">${r[5]}</b></p></div></section>`;
    let title=a.label,detail='',confirmText='确认并进入调整排产';
    if(a.type==='overtime'){
      const baseEnd=a.start||'18:00',newEnd=riskTimePlus(baseEnd,a.hours||0);
      detail=`<section class="detail risk-overtime"><h3>建议调整内容</h3><div class="risk-overtime-flow"><div><small>计划日期</small><b>${cfg.date}</b></div><i>→</i><div><small>对应车间</small><b>${cfg.workshop}</b></div><i>→</i><div class="special"><small>系统建议特殊班次</small><b id="riskSpecialShiftText">${baseEnd}—${newEnd}</b></div></div><div class="risk-overtime-grid"><p><small>当前日历</small><b>08:00—18:00</b></p><p><small>建议加班</small><b>${a.hours} 小时</b></p><p class="risk-time-edit"><small>特殊班次开始时间</small><input id="riskOvertimeStart" type="time" value="${baseEnd}" step="1800"></p><p class="risk-time-edit"><small>特殊班次结束时间</small><input id="riskOvertimeEnd" type="time" value="${newEnd}" readonly></p><p><small>调整对象</small><b>车间日历 · ${cfg.date.slice(5)}</b></p><p><small>计算规则</small><b>结束时间 = 开始时间 + ${a.hours} 小时</b></p></div><p class="risk-action-note">系统默认推荐 ${baseEnd}—${newEnd}。开始时间允许修改；结束时间由系统按“开始时间 + 加班 ${a.hours} 小时”自动计算，不可手工修改。确认后进入排产结果的“调整排产”状态，定位到 ${r[2]} 对应甘特条，并把特殊班次加载到 ${cfg.date} 对应时间刻度。</p></section>`;
      confirmText='确认并定位甘特任务';
    }else if(a.type==='device'){
      detail=`<section class="detail risk-handle"><h3>建议调整内容</h3><div class="risk-suggest-box"><div class="risk-overtime-grid"><p><small>当前设备</small><b>${currentDevice}</b></p><p><small>建议设备</small><b>${a.target||'候选可用设备'}</b></p><p><small>影响工序</small><b>${process||'—'}</b></p><p><small>调整方式</small><b>甘特任务切换设备</b></p></div><p class="risk-action-note">确认后进入排产结果的“调整排产”状态，并定位到 ${r[2]} 对应甘特条。设备调整需在甘特图中完成并重新校验设备能力、工艺约束与交期影响。</p></div></section>`;
      confirmText='确认并定位甘特任务';
    }else{
      detail=`<section class="detail risk-handle"><h3>建议调整内容</h3><div class="risk-suggest-box"><div class="risk-overtime-grid"><p><small>生产订单</small><b>${r[2]}</b></p><p><small>影响工序</small><b>${process||'—'}</b></p><p><small>当前设备</small><b>${currentDevice}</b></p><p><small>建议措施</small><b>${r[6]}</b></p></div><p class="risk-action-note">确认后进入排产结果的“调整排产”状态，并定位到当前订单对应甘特条。用户可直接拖动任务调整顺序，系统重新校验后续任务和交期影响。</p></div></section>`;
      confirmText='确认并定位甘特任务';
    }
    openDrawer(`${r[2]} · ${title}`,`${common}${detail}<section class="detail risk-confirm-entry"><button class="primary confirm-risk-adjust-entry" type="button">${confirmText}</button></section>`,{hidePrimary:true,hideFooter:true});
    if(a.type==='overtime'){
      const startInput=$('#riskOvertimeStart'),endInput=$('#riskOvertimeEnd'),shiftText=$('#riskSpecialShiftText');
      const syncRiskOvertime=()=>{const start=startInput?.value||a.start||'18:00',end=riskTimePlus(start,a.hours||0);if(endInput)endInput.value=end;if(shiftText)shiftText.textContent=`${start}—${end}`};
      if(startInput){startInput.oninput=syncRiskOvertime;startInput.onchange=syncRiskOvertime}syncRiskOvertime();
    }
    $('.confirm-risk-adjust-entry').onclick=async()=>{const startTime=a.type==='overtime'?($('#riskOvertimeStart')?.value||a.start||'18:00'):'';const endTime=a.type==='overtime'?riskTimePlus(startTime,a.hours||0):'';try{if(r._backendRiskId){await window.BZApi.request(`/aps/risks/${encodeURIComponent(r._backendRiskId)}/actions`,{method:'POST',body:JSON.stringify({action:a.type,payload:{startTime,endTime,targetDevice:a.target||'',hours:a.hours||0}})});}else{await window.BZApi.request(`/aps/risks/by-order/${encodeURIComponent(r[2])}/status`,{method:'POST',body:JSON.stringify({status:'processing'})});}await window.BZBackendHydration?.refresh?.();renderRisks();close();document.querySelector('[data-page="result"]')?.click();window.BZResultData?.openAdjustmentTarget?.({order:r[2],process,currentDevice,date:cfg.date,workshop:cfg.workshop,action:a.type,targetDevice:a.target||'',hours:a.hours||0,startTime,endTime});}catch(error){toast(error.message||'风险处理状态保存失败')}};
    return;
  }
  const copy={material:{title:'催料跟踪',desc:'创建物料催料处理记录，关联当前生产订单、缺料项和预计到料时间；物料状态仍以ERP回传为准。',confirm:'确认发起催料'},'material-release':{title:'授权缺料排程',desc:'仅对当前生产订单创建例外放行记录，不修改ERP库存或齐套事实；进入排程前继续保留物料风险标识。',confirm:'确认授权'},outsource:{title:'确认委外',desc:`将受影响工序创建委外处理记录，数量 ${a.qty||'按剩余量'}，并从自制设备负荷中释放对应产能。`,confirm:'确认委外'},report:{title:'催报工',desc:'向MES执行侧生成补报工待办，关联当前工单、工序与设备；APS在收到有效报工前不把未报工数量按0完成处理。',confirm:'确认催报工'}}[a.type]||{title:a.label,desc:r[6],confirm:'确认处理'};
  openDrawer(`${r[2]} · ${copy.title}`,`<section class="detail"><h3>处理对象</h3><div><p><small>生产订单</small><b>${r[2]}</b></p><p><small>计划日期</small><b>${cfg.date}</b></p><p><small>对应车间</small><b>${cfg.workshop}</b></p><p><small>影响工序 / 设备</small><b>${r[3]}</b></p></div></section><section class="detail risk-handle"><h3>${copy.title}</h3><div class="risk-suggest-box"><b>${r[6]}</b><p>${copy.desc}</p><button class="primary confirm-generic-risk" type="button">${copy.confirm}</button></div></section>`,{hidePrimary:true,hideFooter:true});
  $('.confirm-generic-risk').onclick=async()=>{try{if(r._backendRiskId){await window.BZApi.request(`/aps/risks/${encodeURIComponent(r._backendRiskId)}/actions`,{method:'POST',body:JSON.stringify({action:a.type,payload:{}})});}else{if(a.type==='material-release'){const reason='计划员授权缺料订单进入本次排程';await window.BZApi.request(`/aps/orders/${encodeURIComponent(r[2])}/material-exception`,{method:'POST',body:JSON.stringify({enabled:true,reason})});await window.BZBackendHydration?.refresh?.()}await window.BZApi.request(`/aps/risks/by-order/${encodeURIComponent(r[2])}/status`,{method:'POST',body:JSON.stringify({status:'processing'})});}await window.BZBackendHydration?.refresh?.();renderRisks();close();toast(a.type==='material-release'?`${r[2]} 已授权例外放行并写入后端`:`${r[2]} · ${copy.title}已创建处理记录`)}catch(error){toast(error.message||'风险处理保存失败')}};
}
async function openBackendRiskAction(item, action){
  if(action?.type==='overtime'){
    document.querySelector('.side [data-page="calendar"]')?.click();
    try{
      const opened=await window.BZCalendarPage.openWorkshop(item?.c_workshop_code);
      if(!opened)toast('请在车间日历中设置加班');
    }catch(error){toast(error.message)}
    return;
  }
  if(action?.type==='outsource' && item?.c_order_id && item?.c_process_code){
    openDrawer('订单工序委外', '', {hideFooter:true});
    window.BZOutsourceFlow.openTaskDialog({order:item.c_order_id, product:item.c_product_id,
      spec:item.c_specification, qty:item.n_order_quantity}, item.c_process_code);
    return;
  }
  const impact=item?.j_impact_data||{}, order=item?.c_order_id||impact.orderId||'当前生产订单';
  const planned=impact.plannedEnd||impact.dueTime||'', date=String(planned).slice(0,10)||new Date().toISOString().slice(0,10);
  const process=item?.c_process_name||item?.c_order_process_id||'—', resource=item?.c_resource_id||'—';
  const reason=impact.reasonText||item?.c_reason_code||'排程异常';
  const recommendation=window.BZBackendRiskRecommendation?.(item)||'查看约束明细后调整排产';
  const row=['高',item?.c_risk_type||'排程异常',order,`${process} / ${resource}`,reason,impact.dueTime||impact.plannedEnd||'—',recommendation,item?.c_owner_id||'待分派',item?.c_risk_status||'待处理',item?.d_closed_time||'—',item?.c_schedule_version_id||'—'];
  row._backendRiskId=item?.c_risk_id;
  const index=risks.push(row)-1;
  const code=String(item?.c_reason_code||'').toUpperCase();
  const fallback=code==='DUE_LATE'||String(item?.c_risk_type||'').includes('交期')
    ? [{type:'overtime',label:'设置加班',hours:2,start:'18:00'},{type:'device',label:'增加设备',target:'候选可用设备'}]
    : code==='MATERIAL_SHORTAGE'||String(item?.c_risk_type||'').includes('物料')
      ? [{type:'material',label:'催料跟踪'},{type:'material-release',label:'授权缺料排程'}]
      : [{type:'device',label:'增加设备',target:'候选可用设备'},{type:'sequence',label:'调整任务顺序'}];
  const selected=action?.type?fallback.find(x=>x.type===action.type)||action:fallback[0];
  riskActionConfigs[index]={date,workshop:impact.workshop||'待配置',actions:[selected]};
  openRisk(index);
}
window.BZRiskActions={openBackend:openBackendRiskAction};
window.BZBackendRiskRecommendation=item=>item?.j_impact_data?.reasonText||item?.c_reason_code||'查看约束明细后调整排产';
function toast(x,durationMs=2200){const node=$('#toast');if(!node)return;node.textContent=x;node.classList.add('show');clearTimeout(window.t);window.t=setTimeout(()=>node.classList.remove('show'),durationMs)}window.toast=toast;
async function run(mode){
  if(!window.BZApi){toast('后端接口未连接');return}
  try{
    const result=await (window.BZApi.allOrders?window.BZApi.allOrders({lock_status:'locked'}):window.BZApi.orders({page:1,page_size:100,lock_status:'locked'}));
    const rows=(result.items||[]).filter(x=>x.b_locked&&!['scheduled','dispatched','partially_dispatched','running','completed','cancelled'].includes(x.c_order_status));
    if(mode){ const comparison=await window.BZApi.rollingComparison(); toast(`滚动数据已刷新：${Number(comparison.totalRollingQuantity||0).toLocaleString()} 件未完成数量`); window.BZBackendHydration?.refresh?.(); return; }
    const eligible=rows.filter(x=>isMaterialCompleteValue(x.c_material_ready_status)||(x.c_material_ready_status==='EXPECTED'&&x.d_expected_arrival_time));
    if(!eligible.length){toast(rows.length?'已锁订单均存在物料缺口':'暂无已锁待排产订单');return;}
    const resultData=await window.BZApi.schedule(eligible.map(x=>x.c_order_id));
    await window.BZBackendHydration?.refresh?.();
    toast(`智能排程完成：${resultData.taskCount||0} 个任务，结果已保存到数据库`);
  }catch(error){toast(error.message||'排程执行失败')}
}
$$('[data-page]').forEach(b=>b.onclick=()=>show(b.dataset.page));
$$('.side-nav-group>.result-nav-parent').forEach(parent=>{
  const group=parent.closest('.side-nav-group');
  parent.setAttribute('aria-expanded',String(!group.classList.contains('collapsed')));
  parent.addEventListener('click',()=>{
    group.classList.toggle('collapsed');
    parent.setAttribute('aria-expanded',String(!group.classList.contains('collapsed')));
  });
});
$$('.side-nav-group>.side-subnav button').forEach(child=>child.addEventListener('click',()=>{
  const group=child.closest('.side-nav-group'),parent=group?.querySelector('.result-nav-parent');
  group?.classList.remove('collapsed');
  parent?.setAttribute('aria-expanded','true');
}));
const poolSortLabels={seq:'序号',order:'生产订单',customer:'客户编号',grade:'等级',product:'产品',route:'工艺路线',spec:'规格',qty:'计划数量',due:'客户交期',urgent:'急单标识',remark:'备注',material:'物料齐套',stage:'计划状态'};
function poolDueIso(v){if(!v)return'';const x=String(v);if(/^\d{2}-\d{2}$/.test(x))return `${new Date().getFullYear()}-${x} 00:00`;if(!/^\d{4}-\d{2}-\d{2}/.test(x))return'';return x.length>10?x.replace('T',' ').slice(0,16):`${x} 00:00`}
function poolBaseFilteredRows(){
  const q=$('#search').value.trim().toLowerCase();
  const category=$('#category').value, grade=$('#customerGrade').value;
  const materialFilter=lockFilter==='locked'?$('#materialFilter').value:'';
  return orders.filter(order=>{
    const id=poolKey(order), stage=poolStageOf(id);
    if(lockFilter==='locked'&&stage==='unlocked')return false;
    if(lockFilter==='unlocked'&&stage!=='unlocked')return false;
    if(lockFilter==='locked'&&stageFilter&&stage!==(stageFilter==='engine_pending'?'locked':stageFilter))return false;
    const matchesSearch=!q||String(order[0]||'').toLowerCase().includes(q);
    const material=order[9]==='EXPECTED'?'expected':isMaterialCompleteValue(order[9])?'ready':'shortage';
    return matchesSearch&&(!category||order[4]===category)&&(!grade||order[13]===grade)&&(!materialFilter||material===materialFilter);
  });
}
function poolDueMatches(value,filter){
  if(!filter)return true;
  const {start,end,emptyOnly}=filter,due=poolDueIso(value);
  if(!due)return !!emptyOnly;
  return (!start||due>=start)&&(!end||due<=end);
}
function poolHeaderFilteredRows(list){return list.filter(order=>(!poolProductFilter?.size||poolProductFilter.has(order[2]))&&poolDueMatches(order[7],poolDueFilter))}
function applyPoolFilters(resetPage=true){if(resetPage&&!window.BZPoolLoader)poolPage=1;renderOrders(poolHeaderFilteredRows(poolBaseFilteredRows()));renderPoolFilterTags();updatePoolSortUI()}
function clearPoolSort(){poolSort='default';poolSortAsc=true;applyPoolFilters()}
function renderPoolFilterTags(){const box=$('#poolSortStatus');if(!box)return;let html='';if(!['default','manual'].includes(poolSort)){html+=`<span class="pool-filter-tag"><span>排序：</span><b>${poolSortLabels[poolSort]||poolSort} ${poolSortAsc?'升序':'降序'}</b><button data-clear="sort">×</button></span>`}if(poolProductFilter&&poolProductFilter.size){const vals=[...poolProductFilter];html+=`<span class="pool-filter-tag"><span>产品：</span><b title="${vals.join('、')}">${vals.slice(0,2).join('、')}${vals.length>2?` 等${vals.length}项`:''}</b><button data-clear="product">×</button></span>`}if(poolDueFilter){const parts=[];if(poolDueFilter.start&&poolDueFilter.end)parts.push(`${poolDueFilter.start} ~ ${poolDueFilter.end}`);else if(poolDueFilter.start)parts.push(`≥ ${poolDueFilter.start}`);else if(poolDueFilter.end)parts.push(`≤ ${poolDueFilter.end}`);if(poolDueFilter.emptyOnly)parts.push('空(未填写)');html+=`<span class="pool-filter-tag"><span>客户交期：</span><b>${parts.join('、')}</b><button data-clear="due">×</button></span>`}box.innerHTML=html;box.classList.toggle('show',!!html);$$('button[data-clear]',box).forEach(btn=>btn.onclick=e=>{e.stopPropagation();const t=btn.dataset.clear;if(t==='sort')return clearPoolSort();if(t==='product')poolProductFilter=null;if(t==='due')poolDueFilter=null;syncPoolFilterIcons();applyPoolFilters()})}
function updatePoolSortUI(){$$('#pool th[data-sort]').forEach(th=>{const ind=th.querySelector('.sort-indicator');if(ind)ind.textContent=th.dataset.sort===poolSort?(poolSortAsc?'↑':'↓'):''});syncPoolFilterIcons()}
function syncPoolFilterIcons(){const pi=$('#poolProductHeader .filt-icon'),di=$('#poolDueHeader .filt-icon');pi?.classList.toggle('active',!!(poolProductFilter&&poolProductFilter.size));di?.classList.toggle('active',!!poolDueFilter)}
function closePoolFilterPopup(){if(!poolActivePopup)return;poolActivePopup.classList.remove('open','popup-open','ai-mode','ai-running','ai-result-ready','ai-has-result');$$('#pool .filt-icon').forEach(i=>i.classList.remove('popup-open'));const picker=poolActivePopup.querySelector?.('.delivery-date-picker');picker?.classList.remove('open');poolActivePopup=null}
function poolEscape(v){return String(v??'').replace(/[&<>\"]/g,m=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[m]))}
function positionPoolFilterPopup(pop,header,width){const th=$(header);if(!pop||!th||!pop.classList.contains('open'))return;const r=th.getBoundingClientRect(),vw=window.innerWidth||document.documentElement.clientWidth,vh=window.innerHeight||document.documentElement.clientHeight;if(r.bottom<0||r.top>vh||r.right<0||r.left>vw){closePoolFilterPopup();return}const w=Math.min(width,vw-16);pop.style.position='fixed';pop.style.width=`${w}px`;let left=Math.max(8,Math.min(r.left,vw-w-8)),top=r.bottom+6;pop.classList.remove('popup-above','popup-below');const h=pop.offsetHeight||360;if(top+h>vh-8&&r.top-h-6>8){top=r.top-h-6;pop.classList.add('popup-above')}else pop.classList.add('popup-below');pop.style.left=`${left}px`;pop.style.top=`${Math.max(8,top)}px`;pop.style.setProperty('--popup-arrow-left',`${Math.max(18,Math.min(w-18,r.left+r.width/2-left))}px`)}
function repositionPoolFilterPopups(){const productPop=$('#prodFilterPopup');if(productPop?.classList.contains('open'))positionPoolFilterPopup(productPop,'#poolProductHeader',376);const duePop=$('#deliveryFilterPopup');if(duePop?.classList.contains('open')){positionPoolFilterPopup(duePop,'#poolDueHeader',390);if(duePop.classList.contains('open'))poolPositionDuePicker(duePop)}}

let poolProductPopupKeyword='',poolProductPopupSortOrder='desc',poolProductPopupExcludeLocked=true,poolProductTempSet=new Set(),poolProductAiHistory=['筛选包含“礼品袋”的产品','排除包含“礼盒”的产品','筛选以“商务”开头的产品'];
function poolRowsWithoutProduct(){return poolBaseFilteredRows().filter(order=>poolDueMatches(order[7],poolDueFilter))}
function poolProductItems(){const map=new Map();poolRowsWithoutProduct().forEach(o=>{if(poolProductPopupExcludeLocked&&poolMeta[poolKey(o)]?.locked)return;map.set(o[2],(map.get(o[2])||0)+1)});let items=[...map].map(([name,count])=>({name,count}));const kws=poolProductPopupKeyword.trim().toLowerCase().split(/\s+/).filter(Boolean);if(kws.length)items=items.filter(x=>kws.some(k=>x.name.toLowerCase().includes(k)));items.sort((a,b)=>poolProductPopupSortOrder==='asc'?a.name.localeCompare(b.name,'zh-CN',{numeric:true}):b.name.localeCompare(a.name,'zh-CN',{numeric:true}));return items}
function poolAllProductNames(){const old=poolProductPopupKeyword;poolProductPopupKeyword='';const v=poolProductItems().map(x=>x.name);poolProductPopupKeyword=old;return v}
function poolApplyProductFilter(set,force=false){const all=poolAllProductNames(),chosen=[...set];const allSelected=chosen.length===all.length&&chosen.every(x=>all.includes(x));poolProductFilter=allSelected&&!force?null:new Set(chosen);syncPoolFilterIcons();applyPoolFilters()}
function poolSetProductMode(pop,mode){pop.dataset.filterMode=mode;pop.classList.toggle('ai-mode',mode==='ai');pop.querySelectorAll('.filter-tab[data-tab]').forEach(b=>b.classList.toggle('active',b.dataset.tab===mode))}
function poolUpdateProductSelectAll(pop,items){const mark=pop.querySelector('#productSelectAll .bulk-check'),txt=pop.querySelector('#productSelectAll .bulk-all-text');if(!mark||!txt)return;const n=items.filter(x=>poolProductTempSet.has(x.name)).length;txt.textContent=`全选(共${n}项,${poolRowsWithoutProduct().filter(o=>!(poolProductPopupExcludeLocked&&poolMeta[poolKey(o)]?.locked)).length}条)`;mark.classList.toggle('partial',!!items.length&&n!==items.length)}
function poolRefreshProductPopup(pop){const items=poolProductItems(),box=pop.querySelector('.product-list-container'),sort=pop.querySelector('#productSortNameBtn');if(sort)sort.innerHTML=`名称<span>${poolProductPopupSortOrder==='asc'?'↓':'↑'}</span>`;const lock=pop.querySelector('#filterLockedInPopup');if(lock)lock.checked=poolProductPopupExcludeLocked;box.innerHTML=items.length?items.map(x=>`<div class="product-item"><input type="checkbox" class="prod-checkbox" data-name="${poolEscape(x.name)}" ${poolProductTempSet.has(x.name)?'checked':''}/><span class="product-name" title="${poolEscape(x.name)}">${poolEscape(x.name)}</span><button type="button" class="product-filter-btn" data-name="${poolEscape(x.name)}">仅看此产品</button></div>`).join(''):'<div class="product-empty">无匹配产品</div>';$$('.prod-checkbox',box).forEach(cb=>cb.onchange=()=>{cb.checked?poolProductTempSet.add(cb.dataset.name):poolProductTempSet.delete(cb.dataset.name);poolUpdateProductSelectAll(pop,items)});$$('.product-filter-btn',box).forEach(btn=>btn.onclick=e=>{e.stopPropagation();poolApplyProductFilter(new Set([btn.dataset.name]),true);closePoolFilterPopup()});poolUpdateProductSelectAll(pop,items)}
function poolAiMatchProducts(q){const all=poolAllProductNames(),raw=(q||'').trim(),kw=(raw.match(/[“\"]([^”\"]+)[”\"]/)||[])[1]||raw.replace(/^(筛选|查找|过滤|排除|包含|以)/,'').replace(/(的产品|产品)$/,'').trim();if(!kw)return all;if(/排除/.test(raw))return all.filter(x=>!x.includes(kw));if(/开头|前缀/.test(raw))return all.filter(x=>x.startsWith(kw));return all.filter(x=>x.includes(kw))}
function poolRenderAiResults(pop,names){const list=pop.querySelector('#productAiResultList');poolProductTempSet=new Set(names);list.innerHTML=names.length?names.map(n=>`<div class="ai-result-item"><input type="checkbox" class="prod-checkbox ai-result-checkbox" data-name="${poolEscape(n)}" checked><span class="ai-result-name">${poolEscape(n)}</span><span class="ai-fit-tag">符合</span></div>`).join(''):'<div class="product-empty">无匹配产品</div>';pop.querySelector('#productAiSummary').textContent=`${names.length}项`;pop.querySelector('#productAiLimitTip').textContent=`当前列表 ${poolAllProductNames().length} 项，AI筛选仅对当前产品列表进行筛选`;$$('.ai-result-checkbox',list).forEach(cb=>cb.onchange=()=>{cb.checked?poolProductTempSet.add(cb.dataset.name):poolProductTempSet.delete(cb.dataset.name);cb.closest('.ai-result-item')?.querySelector('.ai-fit-tag')?.classList.toggle('hide',!cb.checked)});pop.classList.remove('ai-running');pop.classList.add('ai-result-ready','ai-has-result')}
function openPoolProductFilter(e){e.stopPropagation();if(poolEditMode){toast('请先保存或取消当前编辑');return}closePoolFilterPopup();const icon=$('#poolProductHeader .filt-icon');let pop=$('#prodFilterPopup');if(!pop){pop=document.createElement('div');pop.id='prodFilterPopup';pop.className='prod-filter-pop';pop.innerHTML=`<div class="product-filter-inner"><div class="filter-tab-bar"><button type="button" class="filter-tab active" data-tab="content">按内容</button><button type="button" class="filter-tab" data-tab="ai">AI筛选</button><button type="button" class="filter-tab clear-filter-tab" data-tab="clear"><span class="tab-clear filter-source-icon" aria-hidden="true"><svg viewBox="0 0 24 24" focusable="false"><path class="filter-funnel" d="M4.6 5.2h14.8c.8 0 1.2.9.7 1.5l-5.7 7.1v4.3l-4.8 2.4v-6.7L3.9 6.7c-.5-.6-.1-1.5.7-1.5Z"></path><path class="filter-lines" d="M16.8 12.2h3.2M16.8 16.2h2.4"></path></svg></span>清除筛选</button></div><div class="filter-search-bar"><span class="search-doc-icon" title="搜索"><svg class="source-search-icon" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true"><path d="M4.7 5.2h10.8c1.7 0 2.8 1.1 2.8 2.8v2.4" stroke="#34496f" stroke-width="2" stroke-linecap="round"/><path d="M4.7 5.2v12.6c0 1.1.9 2 2 2h8" stroke="#34496f" stroke-width="2" stroke-linecap="round"/><path d="M6.4 7.8h9.3" stroke="#34496f" stroke-width="1.8" stroke-linecap="round"/><circle cx="15.1" cy="15.2" r="4.1" stroke="#2f7bff" stroke-width="2.1"/><path d="M18.1 18.2l3 3" stroke="#2f7bff" stroke-width="2.1" stroke-linecap="round"/></svg></span><div class="filter-search-input-wrap"><input id="productFilterSearchInput" class="filter-search-input" placeholder="搜包含任一关键字，空格分隔" autocomplete="off" /></div><button type="button" class="search-sort-btn active" id="productSortNameBtn">名称<span>↑</span></button></div><div class="prod-bulk-bar"><span class="prod-bulk-link select-all-link" id="productSelectAll"><span class="bulk-check">✓</span><span class="bulk-all-text">全选</span></span><span class="prod-bulk-link" id="productInvertSelect">反选</span><span class="prod-bulk-link fuzzy-link" id="productFuzzySelect"><span class="fuzzy-mark">◆</span>模糊筛选</span></div><div class="product-list-container"></div><div class="ai-filter-panel"><div class="ai-query-box"><div class="ai-query-edit-row"><input id="productAiInput" class="ai-query-input" placeholder="请输入筛选条件" autocomplete="off"/><button type="button" class="ai-clear-btn" id="productAiClear" title="清空">×</button><button type="button" class="ai-send-btn" id="productAiSend" title="执行AI筛选"><svg viewBox="0 0 1024 1024"><path d="M934.4 112.8 115.2 438.4c-38.4 15.2-37.6 69.6 1.6 83.2l318.4 108.8 111.2 316c13.6 38.4 67.2 39.2 82.4 1.6L934.4 112.8ZM780 250.4 567.2 812l-83.2-236 296-325.6ZM444 541.6 208 460.8l572-210.4L444 541.6Z"/></svg></button></div><div class="ai-inline-progress"><span class="ai-spinner"></span><span class="ai-inline-text">AI筛选最多能筛选前1w项</span><button type="button" class="ai-stop-btn">▣ <span>停止</span></button></div></div><div class="ai-example-area"><div class="ai-example-head"><span>提示问例</span><span class="ai-refresh-example" id="productAiRefresh">↻ <span>换一换</span></span></div><div class="ai-example-list" id="productAiExamples"></div><div class="ai-history-area"><div class="ai-history-head">历史记录</div><div class="ai-history-list" id="productAiHistoryList"></div></div></div><div class="ai-result-panel"><div class="ai-process-panel"></div><div class="ai-result-head"><span class="prod-bulk-link select-all-link" id="productAiSelectAll"><span class="bulk-check">✓</span><span class="ai-all-text">全选</span><span class="ai-summary-text" id="productAiSummary"></span></span><span class="prod-bulk-link" id="productAiInvertSelect">反选</span><span class="ai-result-title">AI筛选结果</span></div><div class="ai-result-list" id="productAiResultList"></div><div class="ai-note-row"><span>AI 生成的内容仅供参考，请注意甄别</span></div><div class="ai-limit-tip" id="productAiLimitTip"></div><div class="ai-result-footer"><label class="ai-extra-option locked"><input type="checkbox" checked disabled/>AI筛选结果标识</label><div class="ai-result-actions"><button type="button" class="filter-btn-sm primary ai-confirm-btn" id="productAiConfirm">确定</button><button type="button" class="filter-btn-sm" id="productAiCancel">取消</button></div></div></div></div><div class="prod-filter-footer"><div class="prod-filter-footer-left"><label class="filter-locked-label footer-locked-label"><input type="checkbox" id="filterLockedInPopup" checked/>过滤已锁工单</label></div><div class="prod-filter-footer-actions"><button type="button" class="filter-btn-sm primary" id="productFilterConfirm">确定</button><button type="button" class="filter-btn-sm" id="productFilterCancel">取消</button></div></div></div>`;document.body.appendChild(pop);pop.onclick=ev=>ev.stopPropagation();pop.querySelector('#productFilterSearchInput').oninput=ev=>{poolProductPopupKeyword=ev.target.value;poolProductTempSet=new Set(poolProductItems().map(x=>x.name));poolRefreshProductPopup(pop)};pop.querySelector('#productSortNameBtn').onclick=()=>{poolProductPopupSortOrder=poolProductPopupSortOrder==='asc'?'desc':'asc';poolRefreshProductPopup(pop)};pop.querySelector('#filterLockedInPopup').onchange=ev=>{poolProductPopupExcludeLocked=ev.target.checked;poolProductTempSet=new Set(poolAllProductNames());poolRefreshProductPopup(pop)};pop.querySelector('#productSelectAll').onclick=()=>{poolProductItems().forEach(x=>poolProductTempSet.add(x.name));poolRefreshProductPopup(pop)};pop.querySelector('#productInvertSelect').onclick=()=>{poolProductItems().forEach(x=>poolProductTempSet.has(x.name)?poolProductTempSet.delete(x.name):poolProductTempSet.add(x.name));poolRefreshProductPopup(pop)};pop.querySelector('#productFuzzySelect').onclick=()=>{if(!poolProductPopupKeyword.trim()){toast('请先输入产品关键字');return}poolProductTempSet=new Set(poolProductItems().map(x=>x.name));poolRefreshProductPopup(pop)};pop.querySelector('#productFilterConfirm').onclick=()=>{poolApplyProductFilter(poolProductTempSet,true);closePoolFilterPopup()};pop.querySelector('#productFilterCancel').onclick=closePoolFilterPopup;$$('.filter-tab[data-tab]',pop).forEach(btn=>btn.onclick=()=>{if(btn.dataset.tab==='clear'){poolProductFilter=null;syncPoolFilterIcons();applyPoolFilters();closePoolFilterPopup();return}poolSetProductMode(pop,btn.dataset.tab)});const aiIn=pop.querySelector('#productAiInput'),aiClear=pop.querySelector('#productAiClear');aiIn.oninput=()=>aiClear.classList.toggle('show',!!aiIn.value.trim());aiClear.onclick=()=>{aiIn.value='';aiClear.classList.remove('show')};const runAi=()=>{const q=aiIn.value.trim();if(!q){toast('请输入筛选条件');return}poolProductAiHistory=[q,...poolProductAiHistory.filter(x=>x!==q)].slice(0,5);pop.classList.add('ai-running');setTimeout(()=>poolRenderAiResults(pop,poolAiMatchProducts(q)),220)};pop.querySelector('#productAiSend').onclick=runAi;aiIn.onkeydown=ev=>{if(ev.key==='Enter')runAi()};pop.querySelector('#productAiConfirm').onclick=()=>{poolApplyProductFilter(poolProductTempSet,true);closePoolFilterPopup()};pop.querySelector('#productAiCancel').onclick=closePoolFilterPopup;pop.querySelector('#productAiSelectAll').onclick=()=>{poolProductTempSet=new Set(poolAllProductNames());poolRenderAiResults(pop,[...poolProductTempSet])};pop.querySelector('#productAiInvertSelect').onclick=()=>{const all=poolAllProductNames();poolProductTempSet=new Set(all.filter(x=>!poolProductTempSet.has(x)));poolRenderAiResults(pop,[...poolProductTempSet])};}
  poolProductPopupExcludeLocked=true;poolProductPopupKeyword='';poolProductPopupSortOrder='desc';const visible=poolAllProductNames();poolProductTempSet=poolProductFilter?new Set([...poolProductFilter].filter(x=>visible.includes(x))):new Set(visible);if(!poolProductTempSet.size)poolProductTempSet=new Set(visible);const search=pop.querySelector('#productFilterSearchInput');if(search)search.value='';const examples=[];pop.querySelector('#productAiExamples').innerHTML=examples.map(x=>`<div class="ai-example-item" data-text="${poolEscape(x)}"><span class="ai-example-icon">✎</span><span><span class="ai-example-prefix">示例</span>${poolEscape(x)}</span></div>`).join('');$$('.ai-example-item',pop).forEach(x=>x.onclick=()=>{pop.querySelector('#productAiInput').value=x.dataset.text;pop.querySelector('#productAiClear').classList.add('show')});pop.querySelector('#productAiHistoryList').innerHTML=poolProductAiHistory.map((x,i)=>`<div class="ai-history-item" data-text="${poolEscape(x)}"><span class="ai-history-main"><span class="ai-history-icon">◷</span><span class="ai-history-text">${poolEscape(x)}</span></span><span class="ai-history-time">${i?'1小时前':'2分钟前'}</span></div>`).join('');$$('.ai-history-item',pop).forEach(x=>x.onclick=()=>{pop.querySelector('#productAiInput').value=x.dataset.text;pop.querySelector('#productAiClear').classList.add('show')});pop.classList.remove('ai-mode','ai-running','ai-result-ready','ai-has-result');poolSetProductMode(pop,'content');poolRefreshProductPopup(pop);pop.classList.add('open');icon?.classList.add('popup-open');poolActivePopup=pop;requestAnimationFrame(()=>positionPoolFilterPopup(pop,'#poolProductHeader',376))}

const poolDuePicker={active:'start',monthDate:new Date(new Date().getFullYear(),new Date().getMonth(),1),start:'',end:'',hoverEndDate:'',hour:'00',minute:'00'};
function poolPad2(n){return String(n).padStart(2,'0')}
function poolFormatDateObj(d){return `${d.getFullYear()}-${poolPad2(d.getMonth()+1)}-${poolPad2(d.getDate())}`}
function poolNormalizeDateTime(value){if(!value)return'';const str=String(value).trim();if(/^\d{4}-\d{2}-\d{2}$/.test(str))return`${str} 00:00`;if(/^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}$/.test(str))return str;return str}
function poolGetDatePart(value){return value?String(value).slice(0,10):''}
function poolGetTimeParts(value){const m=String(value||'').match(/(\d{2}):(\d{2})$/);return{hour:m?m[1]:'00',minute:m?m[2]:'00'}}
function poolBuildDateTime(dateStr,hour='00',minute='00'){return dateStr?`${dateStr} ${hour}:${minute}`:''}
function poolIsEndDateBeforeStart(dateStr){const startDate=poolGetDatePart(poolDuePicker.start);return poolDuePicker.active==='end'&&!!startDate&&!!dateStr&&dateStr<startDate}
function poolIsEndTimeBeforeStart(dateStr,hour='00',minute='00'){const startVal=poolNormalizeDateTime(poolDuePicker.start);if(poolDuePicker.active!=='end'||!startVal||!dateStr)return false;return poolBuildDateTime(dateStr,hour,minute)<startVal}
function poolGetEndPickerBaseDate(){return poolGetDatePart(poolDuePicker.end)||poolGetDatePart(poolDuePicker.start)||''}
function poolGetAdjustedEndTime(dateStr,hour='00',minute='00'){if(!dateStr||!poolDuePicker.start)return{hour,minute};const startDate=poolGetDatePart(poolDuePicker.start),startTime=poolGetTimeParts(poolDuePicker.start);if(dateStr===startDate&&poolBuildDateTime(dateStr,hour,minute)<poolNormalizeDateTime(poolDuePicker.start))return{hour:startTime.hour,minute:startTime.minute};return{hour,minute}}
function poolGetDueDisplayValue(start,end){return `${start||'开始日期'}     →     ${end||'结束日期'}`}
function poolSyncDueRangeInput(pop){const input=pop.querySelector('#delRangeInput'),start=poolNormalizeDateTime(poolDuePicker.start),end=poolNormalizeDateTime(poolDuePicker.end);if(input){input.value=(start||end)?poolGetDueDisplayValue(start,end):'';input.classList.toggle('has-value',!!(start||end))}pop.querySelectorAll('.delivery-range-segment').forEach(el=>{const isStart=el.dataset.side==='start',value=isStart?start:end;el.textContent=value||(isStart?'开始日期':'结束日期');el.classList.toggle('active',el.dataset.side===poolDuePicker.active)})}
function poolSetDuePickerActive(pop,active){poolDuePicker.active=active==='end'?'end':'start';poolDuePicker.hoverEndDate='';if(poolDuePicker.active==='end'&&poolDuePicker.start&&!poolDuePicker.end){const startDate=poolGetDatePart(poolDuePicker.start),startTime=poolGetTimeParts(poolDuePicker.start),[y,m]=startDate.split('-').map(Number);if(y&&m)poolDuePicker.monthDate=new Date(y,m-1,1);poolDuePicker.hour=startTime.hour;poolDuePicker.minute=startTime.minute}pop.querySelectorAll('.delivery-range-segment').forEach(el=>el.classList.toggle('active',el.dataset.side===poolDuePicker.active));poolRenderDuePicker(pop)}
function poolInitDuePickerMonthByValue(value){const datePart=poolGetDatePart(value);if(datePart){const[y,m]=datePart.split('-').map(Number);if(y&&m)poolDuePicker.monthDate=new Date(y,m-1,1)}else poolDuePicker.monthDate=new Date(new Date().getFullYear(),new Date().getMonth(),1)}
function poolClearDueHoverPreview(pop){const picker=pop?.querySelector('#deliveryDateTimePicker');if(!picker)return;picker.querySelectorAll('.dt-day.range-preview').forEach(day=>{day.classList.remove('range-preview','preview-end');if(!day.classList.contains('range-link'))day.classList.remove('range-start')})}
function poolApplyDueHoverPreview(pop,hoverDate){const picker=pop?.querySelector('#deliveryDateTimePicker');if(!picker||!poolDuePicker.start||poolDuePicker.end||poolDuePicker.active!=='end')return;const startDate=poolGetDatePart(poolDuePicker.start);if(!startDate||!hoverDate||hoverDate<startDate)return;poolClearDueHoverPreview(pop);picker.querySelectorAll('.dt-day').forEach(day=>{const date=day.dataset.date||'';if(!date||date<startDate||date>hoverDate)return;day.classList.add('range-preview');if(date===startDate)day.classList.add('range-start');if(date===hoverDate)day.classList.add('preview-end')})}
function poolRenderDuePicker(pop){const picker=pop.querySelector('#deliveryDateTimePicker');if(!picker)return;const monthDate=poolDuePicker.monthDate||new Date(new Date().getFullYear(),new Date().getMonth(),1),year=monthDate.getFullYear(),month=monthDate.getMonth(),first=new Date(year,month,1),startDay=(first.getDay()+6)%7,daysInMonth=new Date(year,month+1,0).getDate(),prevDays=new Date(year,month,0).getDate(),startDatePart=poolGetDatePart(poolDuePicker.start),endDatePart=poolGetDatePart(poolDuePicker.end),activeValue=poolDuePicker.active==='start'?poolDuePicker.start:(poolDuePicker.end||poolDuePicker.start),timeParts=poolGetTimeParts(activeValue);poolDuePicker.hour=timeParts.hour;poolDuePicker.minute=timeParts.minute;const cells=[];for(let i=0;i<42;i++){let d,other=false,cellDate;if(i<startDay){d=prevDays-startDay+i+1;cellDate=new Date(year,month-1,d);other=true}else if(i>=startDay+daysInMonth){d=i-startDay-daysInMonth+1;cellDate=new Date(year,month+1,d);other=true}else{d=i-startDay+1;cellDate=new Date(year,month,d)}const dateStr=poolFormatDateObj(cellDate),disabled=poolIsEndDateBeforeStart(dateStr),previewEndDatePart=(!endDatePart&&poolDuePicker.active==='end')?poolGetDatePart(poolDuePicker.hoverEndDate):'',hasRangeLink=!!(startDatePart&&endDatePart&&endDatePart>=startDatePart),hasPreviewLink=!hasRangeLink&&!!(startDatePart&&previewEndDatePart&&previewEndDatePart>=startDatePart),inRangeLink=hasRangeLink&&dateStr>=startDatePart&&dateStr<=endDatePart,inPreviewLink=hasPreviewLink&&dateStr>=startDatePart&&dateStr<=previewEndDatePart,rangeStart=(hasRangeLink||hasPreviewLink)&&dateStr===startDatePart,rangeEnd=hasRangeLink&&dateStr===endDatePart,previewEnd=hasPreviewLink&&dateStr===previewEndDatePart,classes=['dt-day',other?'other':'',disabled?'disabled':'',inRangeLink?'range-link':'',inPreviewLink?'range-preview':'',rangeStart?'range-start':'',rangeEnd?'range-end':'',previewEnd?'preview-end':'',dateStr===startDatePart?'selected start':'',dateStr===endDatePart?'selected end':''].filter(Boolean).join(' ');cells.push(`<button type="button" class="${classes}" data-date="${dateStr}" ${disabled?'disabled':''}>${d}</button>`)}const hours=Array.from({length:24},(_,i)=>poolPad2(i)),minutes=Array.from({length:60},(_,i)=>poolPad2(i)),endBaseDate=poolDuePicker.active==='end'?poolGetEndPickerBaseDate():'';picker.innerHTML=`<div class="dt-picker-main"><div class="dt-calendar"><div class="dt-cal-head"><button type="button" class="dt-nav" data-action="prev-year">‹‹</button><button type="button" class="dt-nav" data-action="prev-month">‹</button><div class="dt-title">${year}年&nbsp;&nbsp;${month+1}月</div><button type="button" class="dt-nav" data-action="next-month">›</button><button type="button" class="dt-nav" data-action="next-year">››</button></div><div class="dt-week-row"><span>一</span><span>二</span><span>三</span><span>四</span><span>五</span><span>六</span><span>日</span></div><div class="dt-day-grid">${cells.join('')}</div></div><div class="dt-time-col" data-time="hour">${hours.map(h=>{const disabled=poolDuePicker.active==='end'&&endBaseDate&&poolIsEndTimeBeforeStart(endBaseDate,h,'59');return`<button type="button" class="dt-time-item ${h===poolDuePicker.hour?'active':''} ${disabled?'disabled':''}" data-value="${h}" ${disabled?'disabled':''}>${h}</button>`}).join('')}</div><div class="dt-time-col" data-time="minute">${minutes.map(m=>{const disabled=poolDuePicker.active==='end'&&endBaseDate&&poolIsEndTimeBeforeStart(endBaseDate,poolDuePicker.hour,m);return`<button type="button" class="dt-time-item ${m===poolDuePicker.minute?'active':''} ${disabled?'disabled':''}" data-value="${m}" ${disabled?'disabled':''}>${m}</button>`}).join('')}</div></div><div class="dt-picker-footer"><button type="button" class="dt-picker-ok" id="deliveryPickerOk">确定</button></div>`;picker.querySelectorAll('.dt-nav').forEach(btn=>btn.onclick=()=>{const action=btn.dataset.action;if(action==='prev-month')poolDuePicker.monthDate=new Date(year,month-1,1);if(action==='next-month')poolDuePicker.monthDate=new Date(year,month+1,1);if(action==='prev-year')poolDuePicker.monthDate=new Date(year-1,month,1);if(action==='next-year')poolDuePicker.monthDate=new Date(year+1,month,1);poolRenderDuePicker(pop)});picker.querySelectorAll('.dt-day').forEach(btn=>{btn.onmouseenter=()=>{if(btn.disabled||btn.classList.contains('disabled'))return;if(poolDuePicker.active==='end'&&poolDuePicker.start&&!poolDuePicker.end){poolDuePicker.hoverEndDate=btn.dataset.date||'';poolApplyDueHoverPreview(pop,poolDuePicker.hoverEndDate)}};btn.onmouseleave=()=>{if(poolDuePicker.active==='end'&&!poolDuePicker.end){poolDuePicker.hoverEndDate='';poolClearDueHoverPreview(pop)}};btn.onclick=()=>{if(btn.disabled||btn.classList.contains('disabled'))return;const dateStr=btn.dataset.date,side=poolDuePicker.active;let nextHour=poolDuePicker.hour,nextMinute=poolDuePicker.minute;if(side==='end'){const adjusted=poolGetAdjustedEndTime(dateStr,nextHour,nextMinute);nextHour=adjusted.hour;nextMinute=adjusted.minute;poolDuePicker.hour=nextHour;poolDuePicker.minute=nextMinute}const nextValue=poolBuildDateTime(dateStr,nextHour,nextMinute);if(side==='start'){poolDuePicker.start=nextValue;poolDuePicker.hoverEndDate='';if(poolDuePicker.end&&poolNormalizeDateTime(poolDuePicker.end)<poolNormalizeDateTime(poolDuePicker.start))poolDuePicker.end='';poolSyncDueRangeInput(pop);poolRenderDuePicker(pop)}else{poolDuePicker.end=nextValue;poolDuePicker.hoverEndDate='';poolClearDueHoverPreview(pop);poolSyncDueRangeInput(pop);poolRenderDuePicker(pop)}}});picker.querySelectorAll('.dt-time-item').forEach(btn=>btn.onclick=()=>{if(btn.disabled||btn.classList.contains('disabled'))return;const type=btn.closest('.dt-time-col')?.dataset.time,currentValue=poolDuePicker.active==='start'?poolDuePicker.start:(poolDuePicker.end||poolDuePicker.start),datePart=poolGetDatePart(currentValue);if(type==='hour'){poolDuePicker.hour=btn.dataset.value;if(poolDuePicker.active==='end'){const adjusted=poolGetAdjustedEndTime(datePart,poolDuePicker.hour,poolDuePicker.minute);poolDuePicker.hour=adjusted.hour;poolDuePicker.minute=adjusted.minute}}if(type==='minute')poolDuePicker.minute=btn.dataset.value;if(datePart){const nextValue=poolBuildDateTime(datePart,poolDuePicker.hour,poolDuePicker.minute);if(poolDuePicker.active==='start')poolDuePicker.start=nextValue;else poolDuePicker.end=nextValue;poolSyncDueRangeInput(pop)}poolRenderDuePicker(pop)});const ok=picker.querySelector('#deliveryPickerOk');if(ok)ok.onclick=()=>{if(poolDuePicker.active==='start'&&poolDuePicker.start){poolSetDuePickerActive(pop,'end');picker.classList.add('open');poolPositionDuePicker(pop);return}picker.classList.remove('open')};setTimeout(()=>{picker.querySelectorAll('.dt-time-col').forEach(col=>{const active=col.querySelector('.dt-time-item.active');if(active)col.scrollTop=Math.max(0,active.offsetTop-76)});poolPositionDuePicker(pop)},0)}
function poolOpenDuePicker(pop,activeSide='start'){const picker=pop.querySelector('#deliveryDateTimePicker');if(!picker)return;const reference=activeSide==='end'?poolDuePicker.end:poolDuePicker.start;poolInitDuePickerMonthByValue(reference||poolDuePicker.start||poolDuePicker.end);poolSetDuePickerActive(pop,activeSide);picker.classList.add('open');poolPositionDuePicker(pop)}
function poolCloseDuePicker(pop){const picker=pop?.querySelector('#deliveryDateTimePicker');if(picker)picker.classList.remove('open')}
function poolPositionDuePicker(pop){const picker=pop?.querySelector('#deliveryDateTimePicker'),anchor=pop?.querySelector('#deliveryRangeInputWrap');if(!picker||!anchor||!picker.classList.contains('open'))return;const rect=anchor.getBoundingClientRect(),viewportWidth=window.innerWidth||document.documentElement.clientWidth,viewportHeight=window.innerHeight||document.documentElement.clientHeight,width=Math.min(472,Math.max(320,viewportWidth-16));picker.style.width=`${width}px`;const height=picker.offsetHeight||324;let left=rect.left,top=rect.bottom+6;if(left+width>viewportWidth-8)left=viewportWidth-width-8;if(left<8)left=8;if(top+height>viewportHeight-8&&rect.top-height-6>8)top=rect.top-height-6;if(top+height>viewportHeight-8)top=Math.max(8,viewportHeight-height-8);if(top<8)top=8;picker.style.left=`${left}px`;picker.style.top=`${top}px`}
function poolResetDueRangeInputs(pop){poolDuePicker.start='';poolDuePicker.end='';poolDuePicker.hoverEndDate='';poolDuePicker.active='start';poolSyncDueRangeInput(pop);pop.querySelector('#delEmptyCheck').checked=false;poolCloseDuePicker(pop);pop.querySelectorAll('.delivery-range-segment').forEach(el=>el.classList.toggle('active',el.dataset.side==='start'))}
function openPoolDueFilter(e){e.stopPropagation();if(poolEditMode){toast('请先保存或取消当前编辑');return}closePoolFilterPopup();const icon=$('#poolDueHeader .filt-icon');let pop=$('#deliveryFilterPopup');if(!pop){pop=document.createElement('div');pop.id='deliveryFilterPopup';pop.className='prod-filter-pop delivery-range-pop delivery-datetime-pop';pop.innerHTML=`<div class="delivery-filter-head"><div class="delivery-filter-title"><span class="delivery-filter-icon">▽</span>筛选</div><button type="button" class="delivery-clear-link" id="deliveryClearFilter">清除筛选</button></div><div class="delivery-range-panel"><div class="delivery-range-label">请选择范围</div><div class="delivery-range-input-wrap" id="deliveryRangeInputWrap"><div class="delivery-range-segment active" data-side="start">开始日期</div><span class="delivery-date-arrow">→</span><div class="delivery-range-segment" data-side="end">结束日期</div><input id="delRangeInput" class="delivery-range-input" readonly placeholder="开始日期      →      结束日期"/><span class="delivery-calendar-icon">▣</span></div><div class="delivery-date-picker" id="deliveryDateTimePicker"></div><label class="delivery-empty-label"><input type="checkbox" id="delEmptyCheck"/><span>空(未填写)</span></label></div><div class="delivery-filter-footer"><button type="button" class="filter-btn-sm" id="deliveryFilterCancel">取消</button><button type="button" class="filter-btn-sm primary" id="deliveryFilterConfirm">确定</button></div>`;document.body.appendChild(pop);pop.addEventListener('click',ev=>ev.stopPropagation());pop.querySelector('#deliveryRangeInputWrap').addEventListener('click',ev=>{const segment=ev.target.closest('.delivery-range-segment'),side=segment?segment.dataset.side:poolDuePicker.active||'start';poolOpenDuePicker(pop,side)});pop.querySelector('#deliveryClearFilter').addEventListener('click',()=>{poolDueFilter=null;poolResetDueRangeInputs(pop);syncPoolFilterIcons();applyPoolFilters()});pop.querySelector('#deliveryFilterConfirm').addEventListener('click',()=>{const startVal=poolNormalizeDateTime(poolDuePicker.start),endVal=poolNormalizeDateTime(poolDuePicker.end),emptyChecked=pop.querySelector('#delEmptyCheck').checked;if(startVal&&endVal&&endVal<startVal){toast('结束时间不得早于开始时间');poolOpenDuePicker(pop,'end');return}poolDueFilter=startVal||endVal||emptyChecked?{start:startVal,end:endVal,emptyOnly:emptyChecked}:null;syncPoolFilterIcons();applyPoolFilters();closePoolFilterPopup()});pop.querySelector('#deliveryFilterCancel').addEventListener('click',closePoolFilterPopup)}poolDuePicker.start=poolDueFilter?poolNormalizeDateTime(poolDueFilter.start||''):'';poolDuePicker.end=poolDueFilter?poolNormalizeDateTime(poolDueFilter.end||''):'';poolDuePicker.hoverEndDate='';poolDuePicker.active='start';pop.querySelector('#delEmptyCheck').checked=!!poolDueFilter?.emptyOnly;poolSyncDueRangeInput(pop);poolCloseDuePicker(pop);pop.classList.add('open');icon?.classList.add('popup-open');poolActivePopup=pop;requestAnimationFrame(()=>positionPoolFilterPopup(pop,'#poolDueHeader',390))}
function initPoolHeaderInteractions(){$$('#pool th[data-sort]').forEach(th=>th.onclick=e=>{if(e.target.closest('.filt-icon'))return;if(poolEditMode){toast('请先保存或取消当前编辑');return}const key=th.dataset.sort;if(poolSort===key)poolSortAsc=!poolSortAsc;else{poolSort=key;poolSortAsc=true}applyPoolFilters();toast(`${poolSortLabels[key]||key}已按${poolSortAsc?'升序':'降序'}排列`)});$('#poolProductHeader .filt-icon')?.addEventListener('click',openPoolProductFilter);$('#poolDueHeader .filt-icon')?.addEventListener('click',openPoolDueFilter);document.addEventListener('click',e=>{if(poolActivePopup&&!poolActivePopup.contains(e.target)&&!e.target.closest('#poolProductHeader .filt-icon')&&!e.target.closest('#poolDueHeader .filt-icon'))closePoolFilterPopup()});window.addEventListener('scroll',repositionPoolFilterPopups,true);window.addEventListener('resize',repositionPoolFilterPopups)}
let poolSearchTimer;
const reportPoolLoadError=error=>toast(error.message||'生产订单加载失败');
$('#search').oninput=()=>{
  applyPoolFilters();
  clearTimeout(poolSearchTimer);
  poolSearchTimer=setTimeout(()=>window.BZPoolLoader?.setSearch?.($('#search').value||'').catch(reportPoolLoadError),250);
};
$('#category').onchange=$('#customerGrade').onchange=applyPoolFilters;
$('#materialFilter').onchange=event=>{
  if(window.BZPoolLoader?.setMaterialGroup){
    window.BZPoolLoader.setMaterialGroup(event.target.value).catch(reportPoolLoadError);
    updatePoolSelectionUi();
  }else applyPoolFilters();
};
async function selectPoolLockTab(status){
  clearTimeout(poolSearchTimer);
  lockFilter=status;
  stageFilter='';
  const materialFilter=$('#materialFilter');
  materialFilter.hidden=status!=='locked';
  if(materialFilter.hidden)materialFilter.value='';
  $$('#lockTabs button').forEach(button=>button.classList.toggle('on',button.dataset.lock===status));
  $('#poolStageTabs').hidden=status!=='locked';
  $('#poolStageTabs').classList.toggle('hide',status!=='locked');
  $$('#poolStageTabs button[data-stage]').forEach(button=>button.classList.toggle('on',!button.dataset.stage));
  setPoolEditUi();
  if(window.BZPoolLoader?.setLockStatus){
    const request=window.BZPoolLoader.setLockStatus(status,$('#search').value,materialFilter.value);
    updatePoolSelectionUi();
    await request;
  }else applyPoolFilters();
}
$$('#lockTabs button').forEach(button=>button.onclick=()=>{
  if(poolEditMode){toast('请先保存或取消当前编辑');return}
  selectPoolLockTab(button.dataset.lock).catch(reportPoolLoadError);
});
$$('#poolStageTabs button[data-stage]').forEach(button=>button.onclick=async()=>{
  stageFilter=button.dataset.stage||'';
  $$('#poolStageTabs button[data-stage]').forEach(item=>item.classList.toggle('on',item===button));
  try{
    if(window.BZPoolLoader?.setStageStatus&&lockFilter==='locked'){
      const request=window.BZPoolLoader.setStageStatus(stageFilter);
      updatePoolSelectionUi();
      await request;
    }else applyPoolFilters();
  }catch(error){reportPoolLoadError(error)}
});
function clearPoolFilters(){
  $('#search').value='';
  $('#category').value='';
  $('#customerGrade').value='';
  $('#materialFilter').value='';
  poolProductFilter=null;
  poolDueFilter=null;
  poolSort='default';
  poolSortAsc=true;
  closePoolFilterPopup();
}
if($('#poolReset'))$('#poolReset').onclick=async()=>{
  clearPoolFilters();
  try{
    await selectPoolLockTab(lockFilter==='locked'?'locked':'unlocked');
    toast('生产计划池筛选与临时排序已重置');
  }catch(error){reportPoolLoadError(error)}
};
initPoolHeaderInteractions();
if($('#poolEdit'))$('#poolEdit').onclick=()=>{
  if(window.BZPoolLoader?.state.loading||poolBatchSaving)return;
  poolEditMode=true;
  if(poolCanEditDetails()){
    poolGradeDrafts.clear();
    poolEditSnapshot={items:new Map(),order:[...poolSequenceOrder],sort:poolSort,asc:poolSortAsc};
    poolSort='manual';poolSortAsc=true;
  }
  setPoolEditUi();applyPoolFilters();
};
if($('#poolOperationLog'))$('#poolOperationLog').onclick=()=>openPoolOperationLog();
if($('#poolCancelEdit'))$('#poolCancelEdit').onclick=()=>{if(poolBatchSaving)return;if(poolEditSnapshot){poolSequenceOrder=[...poolEditSnapshot.order];poolSort=poolEditSnapshot.sort;poolSortAsc=poolEditSnapshot.asc}poolGradeDrafts.clear();poolSelectedOrders.clear();poolEditMode=false;poolEditSnapshot=null;setPoolEditUi();applyPoolFilters();toast('已取消本次计划池调整')};
$('#poolSelectPage').onclick=event=>event.stopPropagation();
$('#poolSelectPage').onchange=event=>{
  const lockedScope=syncPoolLockedSelection();
  if(lockedScope){
    if(event.target.checked)selectPoolLockedResults(lockedScope);
    else{
      poolSelectedOrders.clear();
      updatePoolSelectionUi();
    }
    return;
  }
  for(const input of poolSelectionInputs()){
    const id=input.closest('tr').dataset.order;
    if(event.target.checked)selectPoolRow(id);else poolSelectedOrders.delete(id);
  }
  updatePoolSelectionUi();
};
$('#poolClearSelection').onclick=()=>{poolSelectedOrders.clear();updatePoolSelectionUi();};
$('#poolLockSelected').onclick=()=>savePoolEdit([...poolSelectedOrders.keys()]);
$('#poolUnlockSelected').onclick=async()=>{
  if(!poolEditMode||lockFilter!=='locked'||poolBatchSaving||syncPoolLockedSelection()?.pending)return;
  const orderIds=selectedFor('unlock');
  if(!orderIds.length)return;
  poolBatchSaving=true;
  updatePoolSelectionUi();
  try{
    const result=await window.BZApi.request('/aps/orders/unlock/batch',{method:'POST',body:JSON.stringify({orderIds})});
    poolSelectedOrders.clear();
    poolEditMode=false;
    setPoolEditUi();
    applyPoolFilters();
    await refreshPoolAfterOrderChange();
    const changed=result.unlockedOrderIds.length;
    toast(`已解锁 ${changed} 单`+(changed<orderIds.length?`，另有 ${orderIds.length-changed} 单此前已解锁`:''));
  }catch(error){toast(error.message||'批量解锁失败')}
  finally{poolBatchSaving=false;updatePoolSelectionUi()}
};
$('#poolForceMaterial').onclick=openPoolBatchMaterial;
$('#poolSaveEdit').onclick=()=>savePoolEdit();
async function savePoolEdit(lockOrderIds=[]){
  const save=$('#poolSaveEdit'),cancel=$('#poolCancelEdit');
  if(save.disabled||!poolEditSnapshot)return;
  const snapshot=poolEditSnapshot,customerGrades=[...poolGradeDrafts.values()];
  const items=[...snapshot.items.values()];
  const reordered=snapshot.reordered===true;
  const originalUrgency=new Map(orders.map(order=>[poolKey(order),order[15]==='是']));
  const urgencyChanged=items.some(item=>item.urgent!==originalUrgency.get(item.orderId));
  save.disabled=cancel.disabled=true;$('#pool .pool-body').inert=true;
  updatePoolSelectionUi();
  try{
    let lockedOrderIds=[];
    if(items.length||customerGrades.length||lockOrderIds.length){
      const result=await window.BZApi.request('/aps/orders/pool-edit',{method:'POST',body:JSON.stringify({items,customerGrades,lockOrderIds})});
      lockedOrderIds=result.lockedOrderIds||[];
    }
    const savedOrders=new Map(items.map(item=>[item.orderId,item]));
    const requestedLocks=new Set(lockOrderIds), newLocks=new Set(lockedOrderIds);
    for(const order of orders){
      const id=poolKey(order),item=savedOrders.get(id);
      if(item){
        order[19]=Number(item.expectedVersion)+1;
        order[11]=item.sequence;order[15]=item.urgent?'是':'否';
        poolMeta[id].engineSeq=item.sequence;
      }
      if(requestedLocks.has(id)){
        poolMeta[id].locked=true;
        poolMeta[id].stage='locked';
        if(newLocks.has(id))order[19]=Number(order[19])+1;
      }
      const edit=customerGrades.find(g=>g.customerId===order._gradeCustomerId);
      if(edit)order[13]=edit.grade;
    }
    if(urgencyChanged){poolSort='default';poolSortAsc=true;}
    else if(!reordered){poolSort=snapshot.sort;poolSortAsc=snapshot.asc;}
    poolOperationLogs.length=0;poolGradeDrafts.clear();poolSelectedOrders.clear();poolEditSnapshot=null;poolEditMode=false;
    setPoolEditUi();applyPoolFilters();
    if(customerGrades.length)window.BZCustomerGrade?.reflectSavedGrades(customerGrades);
    if(lockOrderIds.length){
      window.dispatchEvent(new CustomEvent('bz:order-state-changed'));
      try{await selectPoolLockTab('locked');}
      catch(error){toast('订单已锁定，已锁列表加载失败，请刷新计划池');return;}
      toast(`选中的 ${lockOrderIds.length} 条订单已锁定`);
      return;
    }
    if(urgencyChanged){
      try{await window.BZPoolLoader?.reset?.(lockFilter);}
      catch(error){toast('调整已保存，刷新排序失败，请重新加载计划池');return;}
    }
    toast('生产计划池调整已保存');
  }catch(error){toast(error.message||(lockOrderIds.length?'批量锁定失败':'计划池保存失败'))}
  finally{save.disabled=cancel.disabled=false;$('#pool .pool-body').inert=false;updatePoolSelectionUi();}
}
if($('#engineRule'))$('#engineRule').onclick=()=>show('settings');
if($('#run'))$('#run').onclick=()=>run(false);if($('.roll'))$('.roll').onclick=()=>run(true);
$('#view').onclick=()=>{$('#modal').classList.remove('show');show('result')};
$('#sync').onclick=async()=>{try{await window.BZBackendHydration?.syncErp?.('orders');await window.BZBackendHydration?.refresh?.();}catch(error){toast(error.message||'K3 全量同步触发失败')}};
if($('#importPoolDataBtn'))$('#importPoolDataBtn').onclick=importPoolSupplement;
if($('#exportRiskBtn'))$('#exportRiskBtn').onclick=exportRisks;
if($('#tabCloseBtn'))$('#tabCloseBtn').onclick=()=>{show('pool');toast('已关闭当前页签，返回生产计划池')};
if($('#report'))$('#report').onclick=async()=>{try{await window.BZBackendHydration?.refresh?.();toast('MES报工数据已从后端刷新')}catch(error){toast(error.message||'MES报工刷新失败')}};
if($('#publish'))$('#publish').onclick=async()=>{try{const versions=await window.BZApi.versions(),formal=versions.items?.find(v=>v.c_schedule_status==='formal');if(!formal){toast('暂无正式排产版本可下发');return}const r=await window.BZApi.mesPush({scheduleVersionId:formal.c_schedule_version_id,batchId:`UI-${Date.now()}`});await window.BZBackendHydration?.refresh?.();toast(`MES已确认 ${r.success||0} 项，未确认或拒绝 ${r.failed||0} 项${r.compensationRequired?'，请到接口补偿队列核对':''}`)}catch(error){toast(error.message||'MES下发失败')}};
if($('#lock'))$('#lock').onclick=async function(){try{const versions=await window.BZApi.versions(),formal=versions.items?.find(v=>v.c_schedule_status==='formal');if(!formal){toast('暂无正式排产版本');return}const locked=this.dataset.locked==='true';const tasks=await window.BZApi.request(`/aps/schedule-versions/${encodeURIComponent(formal.c_schedule_version_id)}/tasks`);for(const t of tasks.items||[])await window.BZApi.request(`/aps/orders/${encodeURIComponent(t.c_order_id)}/lock?locked=${locked?'false':'true'}`,{method:'POST'});this.dataset.locked=String(!locked);this.textContent=locked?'锁定计划':'解锁计划';toast(locked?'当前计划已解锁并记录审计':'当前计划已锁定并记录审计')}catch(error){toast(error.message||'计划锁定失败')}};
$('#close').onclick=$('#cancel').onclick=$('#mask').onclick=close;
document.addEventListener('click',e=>{const button=e.target.closest?.('.drawer>footer .primary');if(!button||button.onclick)return;const order=($('#drawerTitle')?.textContent||'').split('·')[0].trim();const state=window.BZResultData?.getState?.()||{};if(!order||(!orders.some(o=>o[0]===order)&&!(state.tasks||[]).some(t=>String(t.order)===order)))return;e.preventDefault();locateOrderInResult(order)});
if($('#help'))$('#help').onclick=()=>$('#helpbox').classList.add('show');if($('#helpclose'))$('#helpclose').onclick=()=>$('#helpbox').classList.remove('show');
$$('[data-settings-target]').forEach(b=>b.onclick=e=>{e?.preventDefault();show('settings');showSettingsView(b.dataset.settingsTarget)});
$$('.interface-action').forEach(b=>b.onclick=async()=>{
  const action=b.dataset.action;
  if(action==='refresh'){await renderInterfaces();toast('接口状态已从后端刷新');return}
  try{
    if(action==='compensate'){await renderCompensations();toast('已加载 MES 失败补偿队列');return}
    const result=await window.BZApi?.integrationLogs?.();
    const rows=(result?.items||[]);
    renderInterfaceRows(rows);
    toast(action==='logs'?'已加载同步日志':'已加载接口总览');
  }catch(error){toast(error.message||'接口日志加载失败')}
});
$('#saveSettingsRule').onclick=async()=>{try{const rules=await window.BZApi.rules();const published=(rules.items||[]).find(r=>r.c_rule_status==='published')||(rules.items||[])[0];if(!published){toast('后端暂无可发布的排程规则');return}const result=await window.BZApi.request(`/aps/rules/${encodeURIComponent(published.c_rule_version_id)}/publish`,{method:'POST',body:'{}'});promiseRuleVersion=published.c_rule_version_no||published.c_rule_version_id;const state=document.querySelector('#promiseParamState');if(state)state.textContent=`当前生效 · ${promiseRuleVersion}`;toast(`规则 ${promiseRuleVersion} 已由后端发布`)}catch(error){toast(error.message||'规则发布失败')}};$$('.suggestions li button').forEach(b=>b.onclick=function(){if(this.textContent==='采纳'){this.textContent='已采纳';this.disabled=true;toast('已加入滚动排产约束')}});
window.BZPrototypeState={
  openOrderById(id){const index=orders.findIndex(row=>poolKey(row)===id);if(index<0)return false;openOrder(index);return true},
  openMaterialDetail,
  hydrateMaster({customers:customerItems=[],resources:resourceItems=[]}={}){
    devices.splice(0,devices.length,...resourceItems.map(x=>{const c=x.j_capability_data||{},processes=Array.isArray(c.processCodes)?c.processCodes.filter(Boolean).join('/'):(c.process||'—');return [x.c_resource_code||x.c_resource_id,x.c_resource_name||'—',x.c_workshop_code||'—',processes,c.range||'—',c.capacity||'—',c.changeover||'—',x.c_resource_status==='available'?'运行':x.c_resource_status==='maintenance'?'保养':'停机',c.load||'—']}));
    window.BZDeviceCapability=devices.map(d=>({code:d[0],name:d[1],shop:d[2],process:d[3],range:d[4],capacity:d[5],changeover:d[6],status:d[7],load:d[8]}));
    renderDevices();window.BZCustomerGrade?.render?.();
  },
  hydrateEvaluations(items){
    if(!promiseAvailable)return;
    const conclusion={ON_TIME:'可按期生产',DELAY:'可生产但会延期',CONDITIONAL:'条件可生产'};
    const mapped=(items||[]).filter(row=>!row.c_archive_status).map((row)=>{
      const snap=typeof row.j_input_snapshot==='string'?(()=>{try{return JSON.parse(row.j_input_snapshot)}catch{return{}}})():row.j_input_snapshot||{};
      const orderNo=snap.c_order_no||snap.orderNo||row.c_order_id||'—';
      const customer=snap.c_customer_id||snap.customer||'—',product=snap.c_product_id||snap.product||'—';
      const qty=Number(snap.n_order_quantity??snap.quantity??0).toLocaleString('en-US');
      const due=snap.d_customer_due_time?String(snap.d_customer_due_time).slice(5,10):'—';
      const code=row.c_conclusion_code||'CONDITIONAL',result=conclusion[code]||'暂无法判断';
      const workflow = row.c_evaluation_status === 'running' ? '评估中' : row.c_evaluation_status === 'pending' ? '待评估' : '待确认';
      const record=[orderNo,customer,snap.c_customer_grade_snapshot||snap.grade||'C',product,qty,due,'可制造',snap.c_material_ready_status||'信息未确认','已保存',result,row.d_estimated_finish_time?String(row.d_estimated_finish_time).slice(5,16):'—',due,row.j_reason_summary?.items?.[0]?.message||'后端评估结果',row.c_evaluation_status||'valid',row.d_create_time||'',snap.c_inquiry_no||snap.inquiryNo||'', '后端数据库',workflow,row.c_data_baseline_id||snap.c_data_baseline_id||'后端加载中'];
      record.evaluationId=row.c_evaluation_id||'';
      return record;
    });
    promiseRecords.splice(0,promiseRecords.length,...mapped); renderPromise();
  },
  hydrateOrders(items, options={}){
    if(options.page!=null)poolPage=Math.max(1,Number(options.page)||1);
    if(options.pageSize!=null)poolPageSize=Math.max(1,Number(options.pageSize)||20);
    const mapped=(items||[]).map(row=>{const backendId=String(row.c_order_id||row.c_order_no||''),displayNo=row.c_order_no||row.c_order_display_no||backendId,customerCode=String(row.c_customer_id||row.c_customer_name_source||'未提供'),productCode=String(row.c_product_id||row.c_product_name_source||'—'),salesOrderNo=String(row.c_sales_order_no||'—'),arr=[row.c_order_no||backendId,salesOrderNo,poolProductName(row),customerCode,row.c_product_category||'未分类',row.c_material_code||'未维护物料',String(row.n_order_quantity??0),row.d_customer_due_time?String(row.d_customer_due_time).replace('T',' ').slice(0,16):'未维护',row.c_quantity_unit||'件',row.c_material_ready_status||'UNKNOWN',row.c_route_code||'未维护路线',row.n_plan_sequence||'—',row.c_order_status||'待排程',row.c_customer_grade_snapshot||'C',row.c_order_type||'普通订单',row.b_urgent?'是':'否',row.b_locked?'是':'否',row.c_route_id||'—',row.c_order_remark||'—',row.n_expected_version];Object.defineProperties(arr,{_gradeCustomerId:{value:String(row.grade_customer_id||row.c_customer_id||''),enumerable:false},_backendId:{value:backendId,enumerable:false},_displayNo:{value:displayNo,enumerable:false},_customerSource:{value:customerCode,enumerable:false},_productSource:{value:productCode,enumerable:false},_salesSource:{value:row.c_sales_order_source||row.c_sales_order_no||'',enumerable:false},_salesSame:{value:false,enumerable:false}});return arr});
    if(options.append){orders.push(...mapped);poolSequenceOrder.push(...mapped.map(row=>poolKey(row)));}else{orders.splice(0,orders.length,...mapped);poolSequenceOrder=mapped.map(row=>poolKey(row));}
    if(poolEditSnapshot){
      poolEditSnapshot.order=[...poolSequenceOrder];
      if(poolEditSnapshot.reordered){
        const rank=o=>poolEditSnapshot.items.get(poolKey(o))?.sequence??Number(o[11]);
        poolSequenceOrder=[...orders].sort((a,b)=>rank(a)-rank(b)).map(poolKey);
      }
    }
    (items||[]).forEach(row=>{const key=String(row.c_order_id||row.c_order_no||''),meta=poolMeta[key]||{spec:'未维护规格',adjust:'—'};meta.backendId=key;meta.dueFull=row.d_customer_due_time?String(row.d_customer_due_time).slice(0,10):'';meta.expectedArrivalTime=row.d_expected_arrival_time||null;meta.billTypeName=row.c_erp_bill_type_name||'';meta.plannedStartTime=row.d_erp_plan_start_time?String(row.d_erp_plan_start_time).replace('T',' ').slice(0,19):'未维护';meta.plannedFinishTime=row.d_erp_plan_finish_time?String(row.d_erp_plan_finish_time).replace('T',' ').slice(0,19):'未维护';meta.displayNo=row.c_order_no||row.c_order_display_no||key;meta.operationPlans=row.operationPlanQuantities||[];meta.spec=row.c_specification||'未维护规格';meta.routePath=row.c_route_process_path||'';meta.routeCodePath=row.c_route_process_code_path||(row.c_route_id||row.c_route_code?'待补充工序编号':'未维护路线');const billTypeCode=String(row.c_erp_bill_type_code||'').trim(),isPackaging=billTypeCode?billTypeCode==='SCDD031_SYS':String(row.c_erp_bill_type_name||'').trim()==='直接入库-包装普通生产';meta.billTypeRank=(billTypeCode==='SCDD03_SYS'||(!billTypeCode&&String(row.c_erp_bill_type_name||'').trim()==='直接入库-半成品普通生产'))?0:isPackaging?1:2;meta.routeDisplay=isPackaging?'包装单':meta.routeCodePath;meta.routeSteps=isPackaging?[]:poolRouteSteps(meta.routePath,row.c_route_process_code_path);meta.routeCode=row.c_route_code||'未维护路线';meta.routeId=row.c_route_id||'';meta.locked=!!row.b_locked;meta.category=row.c_product_category||'未分类';meta.productName=poolProductName(row);meta.customerName=row.c_customer_id||row.c_customer_name_source||'未提供';meta.salesOrderNo=row.c_sales_order_no||'—';meta.remark=row.c_order_remark||'—';meta.customerSource=row.c_customer_id||'';meta.productSource=row.c_product_id||'';const backendStage={scheduled:'scheduled',dispatched:'dispatched',partially_dispatched:'dispatched',running:'dispatched',completed:'dispatched'}[String(row.c_order_status||'').toLowerCase()];
      meta.stage=backendStage||(row.b_has_candidate_preview?'previewed':row.b_locked?'locked':'unlocked');if(Number(row.n_plan_sequence)>0)meta.engineSeq=Number(row.n_plan_sequence);poolMeta[key]=meta});
    applyPoolFilters(false);
  },
  refresh(){applyPoolFilters(false);if(promiseAvailable)renderPromise();}
};
window.addEventListener('bz:order-state-changed',({detail})=>{
  if(detail?.orderId){
    poolSelectedOrders.delete(detail.orderId);
    if(poolLockedSelection)poolLockedSelection.matches=null;
    updatePoolSelectionUi();
  }
});
window.addEventListener('bz:customer-grade-saved',({detail})=>{
  for(const order of orders){if(order._gradeCustomerId===detail.customerId)order[13]=detail.grade;}
  applyPoolFilters(false);
});
window.addEventListener('bz:pool-visible-page',event=>{const page=Number(event.detail?.page)||1;if(page!==poolPage){poolPage=page;const loaded=orders.length,total=Number(window.BZPoolLoader?.total?.()||loaded);renderPoolPager(Math.max(total,loaded),loaded);}});
window.addEventListener('bz:login-success', () => renderInterfaces());
setPoolEditUi();applyPoolFilters(false);renderDevices();window.BZCustomerGrade?.render?.();bindRiskFilters();renderRisks();renderCapacity();renderIssues();renderInterfaces();renderCal();renderGantt();if(promiseAvailable)renderPromise();
// Restore the last top-level workspace after a full page refresh. The HTML
// default remains the plan pool for first-time visitors, while returning users
// stay on the page they were using before the browser reload.
try{
  const savedPage=window.localStorage.getItem(activePageStorageKey);
  if(savedPage&&names[savedPage]){
    const nav=$$('.side [data-page]').find(button=>button.dataset.page===savedPage);
    if(nav)nav.click();else show(savedPage);
  }
}catch{}
})();
