(() => {
  const rows = [];
  const root = document.querySelector('#customers');
  const view = document.querySelector('[data-settings-view="priority"]');
  if (!root || !view) return;
  const toast = msg => { const t=document.querySelector('#toast'); if(!t)return; t.textContent=msg; t.classList.add('show'); clearTimeout(window.__gradeToast); window.__gradeToast=setTimeout(()=>t.classList.remove('show'),2200); };
  const weight = grade => ({S:30,A:20,B:10,C:0}[grade] ?? 0);
  let filter='';
  const render = () => {
    const list = filter ? rows.filter(r=>r.grade===filter) : rows;
    root.innerHTML = list.map(r => `<tr><td><b>${r.code}</b></td><td>${r.name}</td><td><select class="grade-select" data-code="${r.code}" aria-label="${r.name}客户等级"><option${r.grade==='S'?' selected':''}>S</option><option${r.grade==='A'?' selected':''}>A</option><option${r.grade==='B'?' selected':''}>B</option><option${r.grade==='C'?' selected':''}>C</option></select></td><td class="grade-weight">+${r.weight}</td><td>${r.effective}</td><td><span class="tag ok">ERP同步</span></td><td>${r.last}</td><td><button type="button" class="op grade-edit" data-code="${r.code}">编辑</button></td></tr>`).join('');
    root.querySelectorAll('.grade-select').forEach(s=>s.onchange=()=>{const r=rows.find(x=>x.code===s.dataset.code); if(!r)return; r.grade=s.value; r.weight=weight(s.value); r.last=(window.BZCurrentUser?.displayName||'—')+' · 刚刚'; render(); toast(`${r.name} 已调整为 ${r.grade} 级，点击保存后生效`);});
    root.querySelectorAll('.grade-edit').forEach(b=>b.onclick=()=>{const s=root.querySelector(`.grade-select[data-code="${b.dataset.code}"]`);s?.focus();toast(`可直接调整 ${b.dataset.code} 的客户等级`);});
    view.querySelectorAll('[data-grade]').forEach(c=>{c.classList.toggle('active', c.dataset.grade===filter);const count=rows.filter(r=>r.grade===c.dataset.grade).length;const small=c.querySelector('small');if(small)small.textContent=`当前客户权重 · ${count} 家`;const countEl=document.querySelector(`#gradeCount${c.dataset.grade}`);if(countEl)countEl.textContent=`${count} 家`;});
  };
  const load = async () => {
    if (!window.BZApi || !(localStorage.getItem('bz.accessToken') || sessionStorage.getItem('bz.accessToken'))) return render();
    try {
      const result = await window.BZApi.request('/aps/customers');
      hydrate(result.items || []);
    } catch (error) { rows.splice(0, rows.length); toast(error.message || '客户等级加载失败'); }
    render();
  };
  view.querySelectorAll('[data-grade]').forEach(card=>card.addEventListener('click',()=>{const next=card.dataset.grade;filter=filter===next?'':next;render();toast(filter?`已筛选 ${filter} 级客户`:'已恢复显示全部客户');}));
  const openGradeView = () => {
    document.querySelectorAll('.page').forEach(p=>p.classList.toggle('show', p.id==='settings'));
    document.querySelectorAll('.side [data-page]').forEach(x=>x.classList.toggle('on', x.dataset.page==='settings'));
    document.querySelectorAll('[data-settings-view]').forEach(v=>v.classList.toggle('show', v.dataset.settingsView==='priority'));
    document.querySelectorAll('.settings-menu [data-settings-target], .settings-menu [data-rule-target]').forEach(x=>x.classList.remove('on'));
    document.querySelectorAll('.settings-menu [data-settings-target=\"priority\"]').forEach(x=>x.classList.add('on'));
    const c=document.querySelector('#settingsContextText'); if(c)c.textContent='客户与排产 / 客户等级 · APS 维护客户等级与默认权重';
    const save=document.querySelector('#saveSettingsRule'); if(save)save.style.display='none';
    render();
  };
  document.querySelectorAll('[data-settings-target="priority"]').forEach(btn=>btn.addEventListener('click',e=>{e.preventDefault();setTimeout(openGradeView,0);}));
  document.querySelector('#batchGradeBtn')?.addEventListener('click',async()=>{
    const target=window.prompt('请输入要批量设置的客户等级（S/A/B/C）','A');
    if(target==null)return;
    const grade=String(target).trim().toUpperCase();
    if(!['S','A','B','C'].includes(grade)){toast('客户等级只能是 S、A、B 或 C');return}
    const scope=filter?rows.filter(r=>r.grade===filter):rows;
    if(!scope.length){toast('当前筛选范围没有客户');return}
    try{
      for(const r of scope){r.grade=grade;r.weight=weight(grade);r.last=(window.BZCurrentUser?.displayName||'—')+' · 刚刚';await window.BZApi.request(`/aps/customers/${encodeURIComponent(r.code)}/grade`,{method:'POST',body:JSON.stringify({grade,customerName:r.name})})}
      render();toast(`已将 ${scope.length} 个客户调整为 ${grade} 级并保存到后端`)
    }catch(error){toast(error.message||'批量客户等级保存失败');await load()}
  });
  document.querySelector('#savePriority')?.addEventListener('click',async()=>{try{if(!window.BZApi)throw new Error('后端会话未建立');for(const r of rows)await window.BZApi.request(`/aps/customers/${encodeURIComponent(r.code)}/grade`,{method:'POST',body:JSON.stringify({grade:r.grade,customerName:r.name})});toast('客户等级已保存到后端');}catch(error){toast(error.message||'客户等级保存失败')}});
  document.querySelector('#syncCustomers')?.addEventListener('click',async()=>{try{await load();const s=document.querySelector('#customerSyncStatus');if(s)s.textContent='ERP客户主数据已同步 · 刚刚';toast('ERP客户信息已从后端同步');}catch(error){toast(error.message||'客户同步失败')}});
  const hydrate = items => {
    rows.splice(0, rows.length, ...(items || []).map(item => ({code:item.c_customer_code||item.c_customer_id,name:item.c_customer_name||item.c_customer_id,grade:item.c_customer_grade||'C',weight:weight(item.c_customer_grade||'C'),effective:item.d_grade_effective_time?String(item.d_grade_effective_time).slice(0,10):'—',last:'后端数据库'})));
    const status=document.querySelector('#customerSyncStatus');
    if(status)status.textContent=`后端客户主数据 · ${rows.length} 条`;
    render();
  };
  window.BZCustomerGrade={render,load,hydrate};
  load();
})();
