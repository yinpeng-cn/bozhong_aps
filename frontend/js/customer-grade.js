(() => {
  const rows = [];
  const root = document.querySelector('#customers');
  const view = document.querySelector('[data-settings-view="priority"]');
  if (!root || !view) return;
  const toast = msg => { const t=document.querySelector('#toast'); if(!t)return; t.textContent=msg; t.classList.add('show'); clearTimeout(window.__gradeToast); window.__gradeToast=setTimeout(()=>t.classList.remove('show'),2200); };
  const dateTime = new Intl.DateTimeFormat('sv-SE', {
    timeZone:'Asia/Shanghai', year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit'
  });
  function formatTime(value){
    const stamp=Date.parse(value||'');
    return Number.isFinite(stamp)?dateTime.format(stamp):'';
  }
  let gradeWeights = {};
  const weight = grade => gradeWeights[grade] ?? '—';
  const escape = value=>String(value??'').replace(/[&<>"]/g,ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[ch]));
  let filter='';
  const render = () => {
    const list = filter ? rows.filter(r=>r.grade===filter) : rows;
    root.innerHTML = list.length ? list.map(r => `<tr><td><b>${escape(r.code)}</b></td><td><select required class="grade-select" data-code="${escape(r.code)}" aria-label="${escape(r.code)}客户等级"><option${r.grade==='S'?' selected':''}>S</option><option${r.grade==='A'?' selected':''}>A</option><option${r.grade==='B'?' selected':''}>B</option><option${r.grade==='C'?' selected':''}>C</option></select></td><td class="grade-weight">${escape(weight(r.grade))}</td><td>${r.effective}</td><td><span class="tag ${r.erpSource?'ok':'neutral'}">${escape(r.source)}</span></td><td>${escape(r.last)}</td><td><button type="button" class="op grade-edit" data-code="${escape(r.code)}">编辑</button></td></tr>`).join('') : '<tr><td colspan="7" class="empty-row">暂无符合条件的客户</td></tr>';
    root.querySelectorAll('.grade-select').forEach(s=>s.onchange=()=>{const r=rows.find(x=>x.code===s.dataset.code); if(!r)return; r.grade=s.value; render(); toast(`${r.code} 已调整为 ${r.grade} 级，点击保存后生效`);});
    root.querySelectorAll('.grade-edit').forEach(b=>b.onclick=()=>{const s=b.closest('tr').querySelector('.grade-select');s?.focus();toast(`可直接调整 ${b.dataset.code} 的客户等级`);});
    view.querySelectorAll('[data-grade]').forEach(card=>{
      const grade=card.dataset.grade;
      card.classList.toggle('active', grade===filter);
      const count=rows.filter(row=>row.grade===grade).length;
      const small=card.querySelector('small');
      if(small)small.textContent=`权重 ${weight(grade)} · ${count} 家`;
    });
  };
  const load = async () => {
    if (!window.BZApi || !(localStorage.getItem('bz.accessToken') || sessionStorage.getItem('bz.accessToken'))) return false;
    try {
      hydrate(await window.BZApi.request('/aps/customers?grade_settings=true'));
      return true;
    } catch (error) {
      toast(error.message || '客户等级加载失败');
      return false;
    }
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
    document.querySelector('#settings .settings-body')?.scrollTo(0,0);
    render();
  };
  document.querySelectorAll('[data-settings-target="priority"]').forEach(btn=>btn.addEventListener('click',e=>{e.preventDefault();setTimeout(openGradeView,0);}));
  document.querySelector('#batchGradeBtn')?.addEventListener('click',async()=>{
    const target=window.prompt('请输入要批量设置的客户等级（S/A/B/C）','C');
    if(target==null)return;
    const grade=String(target).trim().toUpperCase();
    if(!['S','A','B','C'].includes(grade)){toast('客户等级只能是 S、A、B 或 C');return}
    const scope=filter?rows.filter(r=>r.grade===filter):rows;
    if(!scope.length){toast('当前筛选范围没有客户');return}
    try{
      for(const r of scope)r.grade=grade;
      await saveRows(scope);
      if(await load())toast('批量客户等级已保存');
    }catch(error){render();toast(error.message||'批量客户等级保存失败')}
  });
  async function saveRows(scope){
    for(const r of scope.filter(row=>row.grade!==row.savedGrade)){
      const grade=r.grade;
      await window.BZApi.request(`/aps/customers/${encodeURIComponent(r.id)}/grade`,{method:'POST',
        body:JSON.stringify({grade,expectedGrade:r.savedGrade,customerName:r.name})});
      r.savedGrade=grade;
      window.dispatchEvent(new CustomEvent('bz:customer-grade-saved',{detail:{customerId:r.id,grade}}));
    }
  }
  document.querySelector('#savePriority')?.addEventListener('click',async()=>{
    try{await saveRows(rows);if(await load())toast('客户等级已保存到后端');}
    catch(error){toast(error.message||'客户等级保存失败');}
  });
  document.querySelector('#syncCustomers')?.addEventListener('click',async()=>{
    if(await load())toast('客户等级列表已刷新');
  });
  const hydrate = ({items,gradeWeights:weights}={}) => {
    if(!Array.isArray(items)||!weights)return;
    gradeWeights=weights;
    rows.splice(0, rows.length, ...items.map(item=>{
      const grade=weight(item.c_customer_grade)==='—'?'C':item.c_customer_grade;
      const erpSource=item.c_source_system==='ERP'&&Boolean(item.d_source_update_time);
      const last=[item.c_grade_updated_by,formatTime(item.d_grade_updated_time)].filter(Boolean).join(' · ');
      const code=String(item.c_customer_code||item.c_customer_id||'').trim();
      const name=String(item.c_customer_name||'').trim();
      return {id:item.c_customer_id,savedGrade:grade,grade,code,name,
        effective:formatTime(item.d_grade_effective_time).slice(0,10)||'—',
        source:erpSource?'ERP同步':item.c_source_system==='APS'?'APS维护':'来源未确认',erpSource,last:last||'—'};
    }));
    const status=document.querySelector('#customerSyncStatus');
    if(status)status.textContent=`共 ${rows.length} 家客户`;
    render();
  };
  function reflectSavedGrades(edits){
    for(const edit of edits){
      const row=rows.find(r=>r.id===edit.customerId);
      if(row)row.savedGrade=row.grade=edit.grade;
    }
    render();
  }
  window.BZCustomerGrade={render,load,hydrate,reflectSavedGrades};
  load();
})();
