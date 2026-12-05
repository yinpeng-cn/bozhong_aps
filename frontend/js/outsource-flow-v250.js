/* V1.9.250：订单级委外任务闭环。
 * 委外规则只定义可用能力；订单上的委外任务必须单独确认，回厂验收后才释放后续工序。
 */
(()=>{
  const state=new Map(), listeners=new Set();
  async function hydrate(){
    const token=window.BZApi?.accessToken();
    if(!token)return;
    const result=await window.BZApi.request('/aps/outsource-tasks');
    if(token!==window.BZApi.accessToken())return;
    state.clear();
    for(const row of result.items||[]){
      const data=row.j_extra_data||{};
      const task={id:row.c_task_id,order:row.c_order_id,process:data.processLabel||row.c_process,
        processCode:row.c_process,product:row.c_product,spec:row.c_specification,
        qty:Number(row.n_quantity),selfQty:Number(row.n_self_quantity),
        outsourceQty:Number(data.outsourceQty??row.n_quantity),returnedQty:Number(row.n_returned_quantity),
        supplier:row.c_supplier,leadTimeDays:Number(row.n_lead_time_days),status:row.c_task_status,
        returnedAt:row.d_returned_time,createdAt:row.d_create_time};
      for(const order of new Set([row.c_order_id,...(data.orderAliases||[])])){
        state.set(key(order,task.process),task);
        state.set(key(order,task.processCode),task);
      }
    }
    emit();
  }
  const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const qty=v=>Number(String(v??0).replace(/,/g,''))||0;
  const now=()=>new Date();
  const stamp=()=>{const d=now(),z=n=>String(n).padStart(2,'0');return `${d.getFullYear()}-${z(d.getMonth()+1)}-${z(d.getDate())} ${z(d.getHours())}:${z(d.getMinutes())}`};
  const orderInfo=order=>{const id=typeof order==='string'?order:(order?._backendId||order?.orderId||order?.order);const live=window.BZPoolState?.getOrder?.(id)||{};return {...live,...(typeof order==='object'?order:{}),order:id,qty:qty((typeof order==='object'?order.qty:0)||live.qty)};};
  const canonical=s=>String(s||'').trim();
  function routeFor(o){const pm=window.BZProcessModel,p=String(o.product||'');return pm?.routeForOrder?.(o.order)||pm?.routeForProduct?.(p)||pm?.routes?.find(r=>r.products?.some(x=>p.includes(x)||x.includes(p)))||null}
  function variantFor(o,r){return window.BZProcessModel?.variantForOrder?.(o.order,r)||null}
  function ruleFor(o,process){const r=routeFor(o),v=variantFor(o,r);return window.BZProcessModel?.getOutsourceRule?.(process,v)||{mode:'自制',capacityPerDay:0,maxQty:0,supplier:'未维护外协渠道',sizeLimit:'按自有设备能力',processLimit:'当前工序暂无委外限制',approvalRequired:true,leadTimeDays:0}}
  function parseLimit(text){const m=String(text||'').match(/[≤<]\s*(\d+)\s*[×x*]\s*(\d+)(?:\s*[×x*]\s*(\d+))?/i);return m?m.slice(1).filter(Boolean).map(Number):null}
  function parseSpec(text){const m=String(text||'').match(/(\d+)\s*[×x*]\s*(\d+)(?:\s*[×x*]\s*(\d+))?/i);return m?m.slice(1).filter(Boolean).map(Number):null}
  function sizeOK(o,rule){const lim=parseLimit(rule.sizeLimit),spec=parseSpec(o.spec);if(!lim||!spec)return true;return spec.slice(0,lim.length).every((v,i)=>v<=lim[i])}
  function total(o){return qty(o.qty)}
  function key(id,process){return `${id}::${canonical(process)}`}
  function emit(){listeners.forEach(fn=>{try{fn()}catch(e){}});window.dispatchEvent(new CustomEvent('bz:outsource-change'))}
  function validate(o,process,requested){const r=ruleFor(o,process),n=qty(requested??total(o)),reasons=[];if(n<=0||n>total(o))reasons.push('委外数量必须大于零且不能超过订单数量');if(r.mode==='自制')reasons.push('当前工序规则为自制，不能创建委外任务');if(r.mode!=='自制'&&n>Number(r.maxQty||0))reasons.push(`委外数量 ${n.toLocaleString()} 超过单次上限 ${Number(r.maxQty||0).toLocaleString()}`);if(r.mode!=='自制'&&Number(r.capacityPerDay||0)>0&&n>Number(r.capacityPerDay||0)*Math.max(1,Number(r.leadTimeDays||1)))reasons.push('委外数量超过当前渠道在提前期内的可承接能力');if(r.mode!=='自制'&&!sizeOK(o,r))reasons.push(`订单规格 ${o.spec||'未维护'} 超出外协适用尺寸 ${r.sizeLimit||'未维护'}`);if(r.mode==='必须委外'&&n!==total(o))reasons.push('必须委外工序的委外数量必须覆盖整单数量');return {ok:!reasons.length,rule:r,reasons,total:total(o),requested:n}}
  function orderKeys(order){const id=typeof order==='string'?order:orderInfo(order).order;return [id,window.BZProcessModel?.orderMeta?.[id]?.legacyKey].filter(Boolean)}
  function getTask(order,process){for(const id of orderKeys(order)){const task=state.get(key(id,process));if(task)return task}return null}
  function getTasks(order){const keys=orderKeys(order);return [...new Set(state.values())].filter(t=>keys.includes(t.order))}
  async function create(input={}){const o=orderInfo(input.order||input.orderId),process=canonical(input.process),check=validate(o,process,input.outsourceQty??input.qty);if(check.requested>0&&!sizeOK(o,check.rule))return {ok:false,reasons:check.reasons,rule:check.rule};if(check.requested<=0)return {ok:false,reasons:['请输入大于零的委外数量'],rule:check.rule};const existing=getTask(o,process);const task={id:existing?.id,order:existing?.order||o.order,product:o.product,spec:o.spec,process,qty:check.total,selfQty:Math.max(0,check.total-check.requested),outsourceQty:check.requested,supplier:check.rule.supplier,leadTimeDays:Number(check.rule.leadTimeDays||0),status:existing?.status||'待确认',returnedQty:existing?.returnedQty||0};await window.BZApi.request('/aps/outsource-tasks',{method:'POST',body:JSON.stringify(task)});await hydrate();return {ok:true,task:getTask(o,process)}}
  async function confirm(order,process){const task=getTask(order,process);if(!task)return {ok:false,reasons:['请先创建委外任务']};await window.BZApi.request(`/aps/outsource-tasks/${encodeURIComponent(task.id)}/confirm`,{method:'POST',body:'{}'});await hydrate();return {ok:true,task:getTask(order,process)}}
  async function receive(order,process,returnedQty,returnedAt){const task=getTask(order,process);if(!task)return {ok:false,reasons:['未找到委外任务']};const n=qty(returnedQty??task.outsourceQty);if(n!==task.outsourceQty)return {ok:false,reasons:[`回厂数量 ${n.toLocaleString()} 与本批确认数量不符：${task.outsourceQty.toLocaleString()}，后续工序保持锁定`]};await window.BZApi.request(`/aps/outsource-tasks/${encodeURIComponent(task.id)}/receive`,{method:'POST',body:JSON.stringify({returnedQty:n,returnedAt})});await hydrate();return {ok:true,task:getTask(order,process)}}
  function isOrderBlocked(order){const o=orderInfo(order);return getTasks(o).some(t=>t.status!=='已回厂验收'&&t.status!=='已完成'&&ruleFor(o,t.process).mode==='必须委外')}
  function isReturned(order,process){const t=getTask(order,process);return !t||t.status==='已回厂验收'||t.status==='已完成'}
  function snapshot(order){return getTasks(order).map(t=>({...t}))}
  function statusText(t){return t?.status||'未配置'}
  function orderSection(order){const o=orderInfo(order),r=routeFor(o),steps=r?.structure||r?.steps||[];const configured=(Array.isArray(steps)?steps:[]).map(x=>Array.isArray(x)?x[0]:x).filter(Boolean);const rows=configured.map(process=>{const rule=ruleFor(o,process),t=getTask(o,process),mode=rule.mode||'自制';return `<tr><td>${esc(process)}</td><td>${esc(mode)}</td><td>${t?`${t.outsourceQty.toLocaleString()} 件 · ${esc(statusText(t))}`:'—'}</td><td>${esc(rule.supplier||'—')}</td><td><button class="outline outsource-task-btn" ${!t&&mode==='自制'?'disabled title="当前工序仅在厂内生产"':''} data-outsource-order="${esc(o.order)}" data-outsource-process="${esc(process)}">${t?'查看 / 更新':'创建任务'}</button></td></tr>`}).join('');return `<section class="detail outsource-order-detail"><h3>订单委外任务</h3><p class="outsource-flow-note">委外任务与工序绑定；未确认的委外不释放下游排程，只有回厂数量完成验收后才允许后续工序进入设备排程。</p><div class="material-table"><table><thead><tr><th>工序</th><th>规则</th><th>委外任务</th><th>外协渠道</th><th>操作</th></tr></thead><tbody>${rows||'<tr><td colspan="5">当前工艺路线未维护工序</td></tr>'}</tbody></table></div></section>`}
  function bindOrderSection(order){document.querySelectorAll('.outsource-task-btn').forEach(btn=>btn.onclick=()=>openTaskDialog(order,btn.dataset.outsourceProcess))}
  function openTaskDialog(order,process,draft){
    const o=orderInfo(order), task=getTask(o,process), rule=ruleFor(o,process);
    const host=document.querySelector('#drawerBody');
    if(!host)return;
    host.querySelectorAll('.outsource-task-editor').forEach(el=>el.remove());
    const editing=!task||task.status==='待确认', receiving=task?.status==='已确认待发出';
    const box=document.createElement('section');
    box.className='detail outsource-task-editor';
    box.innerHTML=`<h3>${esc(process)} · ${esc(task?.status||'新建委外任务')}</h3>
      <p>订单 ${esc(o.order)} · 订单数量 ${total(o).toLocaleString()} 件 · 渠道 ${esc(rule.supplier||'未维护')}</p>
      <label class="outsource-editor-label">委外数量<input type="number" step="any" min="0" max="${total(o)}"
        id="outsourceQtyInput" value="${esc(draft??task?.outsourceQty??total(o))}" ${editing?'':'readonly'}></label>
      ${receiving?`<label class="outsource-editor-label">本次回厂验收数量<input type="number" step="any" min="0" id="outsourceReceiptQty" value="${task.outsourceQty}"></label>`:''}
      <div class="outsource-editor-actions">
        ${editing?'<button class="primary" data-action="save">保存委外数量</button>':''}
        ${task?.status==='待确认'?'<button class="outline" data-action="confirm">确认已保存的委外单</button>':''}
        ${receiving?'<button class="primary" data-action="receive">确认回厂验收</button>':''}
      </div><p role="status" class="outsource-task-feedback"></p>`;
    host.appendChild(box);
    const feedback=box.querySelector('[role=status]');
    feedback.textContent=receiving?'请按实收数量核对，验收完成后释放后序工序。':
      editing?'确认前可修改数量。':`已回厂 ${task.returnedQty.toLocaleString()} 件`;
    function suggestQuantity(available){
      feedback.textContent='本工序剩余可委外 '+available+' 件。';
      const use=document.createElement('button');use.type='button';use.textContent='使用 '+available+' 件';
      use.onclick=()=>{box.querySelector('#outsourceQtyInput').value=available;box.querySelector('#outsourceQtyInput').focus();feedback.textContent='请核对数量后保存。'};
      feedback.append(use)
    }
    if(editing){
      const params=new URLSearchParams({order_id:o.order,process});
      window.BZApi.request('/aps/outsource-tasks/available?'+params).then(result=>{
        if(!box.isConnected)return;
        box.querySelector('#outsourceQtyInput').max=result.availableQuantity;
        feedback.textContent='本工序剩余可委外 '+result.availableQuantity+' 件。';
        const rule=result.rule||{};
        if(rule.mode&&rule.mode!=='自制'&&(!(Number(rule.maxQty)>0)||!(Number(rule.capacityPerDay)>0)||rule.leadTimeDays==null)){
          feedback.textContent='本工序的委外参数尚未配置。';
          if(window.BZAccess?.can('MASTER_DATA_WRITE','write')){
            const fix=document.createElement('button');fix.textContent='配置委外参数';feedback.append(fix);
            fix.onclick=()=>{const route=routeFor(o),variant=variantFor(o,route);
              window.BZEngineIssues?.outsource({orderId:o.order,process,quantity:box.querySelector('#outsourceQtyInput').value},
                {kind:'process',orderId:o.order,routeId:route?.id,variantCode:variant?.code,processCode:result.processCode,processName:process,tab:'outsource'})}
          }
        }
      }).catch(error=>{if(box.isConnected)feedback.textContent=error.message})
    }
    const actions=[...box.querySelectorAll('[data-action]')];
    box.onclick=async event=>{
      const action=event.target.closest('[data-action]')?.dataset.action;
      if(!action)return;
      const quantity=box.querySelector('#outsourceQtyInput').value;
      if(action==='confirm'&&Number(quantity)!==task.outsourceQty){
        feedback.textContent='数量已修改，请先保存再确认。';return;
      }
      actions.forEach(button=>button.disabled=true);
      try{
        const res=action==='save'?await create({order:o,process,qty:quantity}):
          action==='confirm'?await confirm(o,process):await receive(o,process,box.querySelector('#outsourceReceiptQty').value);
        if(!res.ok){
          feedback.textContent=res.reasons.join('，');
          if(action==='receive'){
            const original=document.createElement('button');original.type='button';original.textContent='查看原委外单';
            original.onclick=()=>{feedback.textContent='委外单 '+task.id+' · '+task.process+' · 确认 '+task.outsourceQty+' 件 · '+task.status};
            feedback.append(original)
          }
          return
        }
        const table=host.querySelector('.outsource-order-detail');
        if(table)table.outerHTML=orderSection(o);
        bindOrderSection(o);openTaskDialog(o,process);
      }catch(error){if(error.detail?.availableQuantity!=null)suggestQuantity(error.detail.availableQuantity);else feedback.textContent=error.message||'保存失败，请核对委外记录后重试'}
      finally{actions.forEach(button=>button.disabled=false)}
    };
  }
  // 委外任务只从后端加载；没有后端记录时保持空状态。
  const refresh=()=>hydrate().catch(()=>{});
  refresh(); window.addEventListener('bz:backend-data-refreshed', refresh);
  window.BZOutsourceFlow={openTaskDialog,restoreDraft(draft){if(window.BZPrototypeState.openOrderById(draft.orderId))openTaskDialog(draft.orderId,draft.process,draft.quantity)},getRule:ruleFor,getTask,getTasks,create,confirm,receive,isOrderBlocked,isReturned,snapshot,orderSection,bindOrderSection};
})();
