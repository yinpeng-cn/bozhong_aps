/* 博众 APS 关键动作统一通过后端接口完成。
 * ERP 订单同步接口契约为 /integration/erp/orders/sync；浏览器不直接调用它，
 * 而是通过 /integration/erp/k3/full-sync 触发 Node-RED 顺序流，避免绕过同步链路。
 */
(function(){
  function active(){return !!window.localStorage.getItem('bz.accessToken') && !!window.BZApi}
  function toast(message){window.toast?.(message)}
  async function orders(){return window.BZApi.allOrders ? window.BZApi.allOrders() : window.BZApi.request('/aps/orders?page=1&page_size=100')}
  // 列表刷新复用分页入口，业务操作的全量读取不灌回计划池。登录由 hydration 统一处理。
  async function hydrate(){if(window.BZPoolLoader)return window.BZPoolLoader.reset();const result=await orders();window.BZPrototypeState?.hydrateOrders?.(result.items);return result}
  document.addEventListener('click', async function(event){
    const lockButton=event.target.closest?.('.lock-toggle');
    if(lockButton&&active()){
      event.preventDefault(); event.stopImmediatePropagation();
      try{
        const id=lockButton.dataset.id;
        const currentlyLocked=lockButton.classList.contains('locked');
        await window.BZApi.request(`/aps/orders/${encodeURIComponent(id)}/lock?locked=${currentlyLocked?'false':'true'}`,{method:'POST'});
        toast(currentlyLocked?'订单已解锁并记录审计':'订单已锁定并记录审计');
        window.dispatchEvent(new CustomEvent('bz:backend-refresh'));
      }catch(error){toast(error.message||'订单锁定操作失败')}
      return;
    }
    const adoptButton=event.target.closest?.('.record-adopt');
    if(adoptButton&&active()){
      event.preventDefault(); event.stopImmediatePropagation();
      try{
        const versions=await window.BZApi.versions();
        const candidate=versions.items?.find(v=>v.c_schedule_status==='candidate');
        if(!candidate){toast('暂无可采纳的候选版本');return}
        await window.BZApi.request(`/aps/schedule-versions/${encodeURIComponent(candidate.c_schedule_version_id)}/adopt`,{method:'POST',body:JSON.stringify({expected_version:Number(candidate.n_expected_version||1)})});
        toast(`已采纳 ${candidate.c_schedule_version_no}`); window.dispatchEvent(new CustomEvent('bz:backend-refresh'));
      }catch(error){toast(error.message||'采纳排产版本失败')}
      return;
    }
    const task=event.target.closest?.('.bz-backend-task');
    if(task&&active()&&event.detail===2){
      event.preventDefault(); event.stopImmediatePropagation();
        const taskId=task.dataset.taskId;
        const expectedVersion=Number(task.dataset.expectedVersion||1);
      const start=window.prompt('请输入新的开始时间（ISO 8601，可取消）');
      if(!start)return;
      const end=window.prompt('请输入新的结束时间（ISO 8601，可取消）');
      if(!end)return;
      try{
        const preview=await window.BZApi.request(`/aps/tasks/${encodeURIComponent(taskId)}/adjust`,{method:'POST',body:JSON.stringify({planStartTime:start,planEndTime:end,expectedVersion,preview:true})});
        if(!preview.valid){
          const conflict=preview.conflict||{};
          const detail=conflict.message||conflict.reason||'后端约束校验未通过';
          toast(`调整冲突：${detail}`);
          return;
        }
        await window.BZApi.request(`/aps/tasks/${encodeURIComponent(taskId)}/adjust`,{method:'POST',body:JSON.stringify({planStartTime:start,planEndTime:end,expectedVersion,preview:false})});
        toast('任务调整已保存并记录审计'); window.dispatchEvent(new CustomEvent('bz:backend-refresh'));
      }catch(error){toast(error.message||'任务调整失败')}
      return;
    }
    if(event.target.closest?.('#saveSettingsRule')&&active()&&document.querySelector('[data-settings-view="rules"]')?.classList.contains('show')){
      event.preventDefault(); event.stopImmediatePropagation();
      try{
        const rules=await window.BZApi.request('/aps/rules');
        const draft=rules.items?.find(r=>r.c_rule_status!=='published')||rules.items?.[0];
        if(!draft){toast('暂无可发布规则版本');return}
        await window.BZApi.request(`/aps/rules/${encodeURIComponent(draft.c_rule_version_id)}/publish`,{method:'POST'});
        toast(`规则 ${draft.c_rule_version_no} 已发布并记录审计`); window.dispatchEvent(new CustomEvent('bz:backend-refresh'));
      }catch(error){toast(error.message||'规则发布失败')}
      return;
    }
    if(event.target.closest?.('#saveSettingsRule')&&active()&&document.querySelector('[data-settings-view="promise"]')?.classList.contains('show')){
      event.preventDefault(); event.stopImmediatePropagation();
      try{
        const rules=await window.BZApi.request('/aps/rules');
        const draft=rules.items?.find(r=>r.c_rule_status!=='published')||rules.items?.[0];
        if(!draft){toast('暂无可发布评估规则版本');return}
        await window.BZApi.request(`/aps/rules/${encodeURIComponent(draft.c_rule_version_id)}/publish`,{method:'POST'});
        toast(`评估规则 ${draft.c_rule_version_no} 已发布并记录审计`); return;
      }catch(error){toast(error.message||'评估规则发布失败');return}
    }
    if(event.target.closest?.('#savePriority')&&active()){
      event.preventDefault(); event.stopImmediatePropagation();
      try{
        const rows=[...document.querySelectorAll('#customers tr')]; let saved=0;
        for(const row of rows){
          const code=row.querySelector('td:first-child b')?.textContent?.trim();
          const grade=row.querySelector('.grade-select')?.value;
          if(code&&grade){await window.BZApi.request(`/aps/customers/${encodeURIComponent(code)}/grade`,{method:'POST',body:JSON.stringify({grade})});saved++;}
        }
        toast(`已保存 ${saved} 条客户等级并记录审计`); return;
      }catch(error){toast(error.message||'客户等级保存失败');return}
    }
    if(event.target.closest?.('#syncBtn')&&active()){
      event.preventDefault(); event.stopImmediatePropagation();
      try{
        const result=await window.BZApi.request('/integration/erp/k3/full-sync',{method:'POST'});
        toast(result?.transport==='node-red'?'Node-RED 已受理 K3 设备/主数据同步':'K3 主数据同步已受理');
        setTimeout(()=>window.dispatchEvent(new CustomEvent('bz:backend-refresh')),12000); return;
      }catch(error){toast(error.message||'设备台账同步失败');return}
    }
    if(event.target.closest?.('#syncCalendarBtn')&&active()){
      event.preventDefault(); event.stopImmediatePropagation();
      try{
        const result=await window.BZApi.request('/integration/erp/k3/full-sync',{method:'POST'});
        toast(result?.transport==='node-red'?'Node-RED 已受理 K3 日历/班次同步':'K3 日历同步已受理');
        setTimeout(()=>window.dispatchEvent(new CustomEvent('bz:backend-refresh')),12000); return;
      }catch(error){toast(error.message||'车间日历同步失败');return}
    }
    if(event.target.closest?.('#poolSaveEdit')&&active()){
      event.preventDefault(); event.stopImmediatePropagation();
      try{
        const current=await orders();
        const versions=new Map((current.items||[]).map(row=>[row.c_order_id||row.c_order_no,row.n_expected_version]));
        const items=[...document.querySelectorAll('#orders tr[data-order]')].map((row,index)=>({orderId:row.dataset.order,sequence:index+1,urgent:row.querySelector('.urgent-edit')?.value==='是',expectedVersion:versions.get(row.dataset.order)}));
        const result=await window.BZApi.request('/aps/orders/pool-edit',{method:'POST',body:JSON.stringify({items})});
        toast(`计划池维护已保存：${result.updated||0} 条`); await hydrate(); return;
      }catch(error){toast(error.message||'计划池维护保存失败');return}
    }
    // 排程、评估、滚动和 MES 推送由各自模块负责确认、进度和结果展示；桥接层只处理 ERP 订单同步。
    const target=event.target.closest?.('#sync');
    if(!target||!active()) return;
    event.preventDefault(); event.stopImmediatePropagation();
    try{
      if(target.id==='sync'){
        // ERP data synchronization is owned by Node-RED.  The browser only
        // triggers its K3 full-load flow; it never posts a guessed order list
        // directly to an ERP sync endpoint.
        const accepted=await window.BZApi.request('/integration/erp/k3/full-sync',{method:'POST'});
        toast(accepted?.transport==='node-red'?'Node-RED 已受理 K3 全量同步':'K3 全量同步已受理');
        setTimeout(()=>{hydrate().then(()=>window.dispatchEvent(new CustomEvent('bz:backend-refresh'))).catch(()=>{})},12000);
        return;
      }
      if(target.id==='run'){
        const result=await orders(); const ids=result.items.filter(x=>x.b_locked && !['scheduled','dispatched','completed'].includes(x.c_order_status)).map(x=>x.c_order_id);
        if(!ids.length){toast('当前没有可排程订单');return}
        const run=await window.BZApi.schedule(ids); toast(`排程完成：${run.taskCount} 个任务，状态 ${run.solverStatus}`); window.dispatchEvent(new CustomEvent('bz:backend-refresh')); return;
      }
      if(target.id==='batchEvaluate'){
        const result=await orders(); let count=0;
        for(const row of result.items.slice(0,20)){await window.BZApi.request(`/aps/evaluations/${row.c_order_id}/run`,{method:'POST'});count++}
        toast(`批量可承诺评估完成：${count} 条`); window.dispatchEvent(new CustomEvent('bz:backend-refresh')); return;
      }
      if(target.id==='pushMesBtn'){
        const versions=await window.BZApi.versions(); const current=versions.items.find(x=>x.c_schedule_status==='formal');
        if(!current){toast('暂无当前正式排产版本');return}
        const result=await window.BZApi.request('/integration/mes/push',{method:'POST',body:JSON.stringify({scheduleVersionId:current.c_schedule_version_id})});
        toast(`MES推送完成：${result.success} 条任务`); window.dispatchEvent(new CustomEvent('bz:backend-refresh')); return
      }
      if(target.id==='buildRollingBtn'){
        const versions=await window.BZApi.versions(); const current=versions.items.find(x=>x.c_schedule_status==='formal');
        if(!current){toast('暂无当前正式排产版本');return}
        const run=await window.BZApi.request('/aps/rolling-versions',{method:'POST',body:JSON.stringify({schedule_version_id:current.c_schedule_version_id,task_ids:[]})});
        toast(`滚动候选版本已生成：${run.scheduleVersionNo}`); window.dispatchEvent(new CustomEvent('bz:backend-refresh'))
      }
    }catch(error){toast(error.message||'后端操作失败')}
  },true)
})();
