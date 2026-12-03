(function(){
  'use strict';
  const $=id=>document.getElementById(id);
  const pad=n=>String(n).padStart(2,'0');
  const dateKey=d=>`${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())}`;
  const escapeHtml=v=>String(v??'').replace(/[&<>'"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[c]));
  const shiftEndLabel=s=>s.end==='00:00'?'24:00':(s.end<=s.start?`次日${s.end}`:s.end);
  const isShiftTime=value=>/^([01]\d|2[0-3]):[0-5]\d$/.test(value);
  function shiftTimeInput(value,label,attributes){
    const time=value==='24:00'?'00:00':String(value||'').split(':').filter(Boolean).map(pad).join(':');
    return `<input class="form-control shift-time-input" type="text" list="shiftTimeOptions" autocomplete="off" maxlength="5" placeholder="HH:mm" value="${escapeHtml(time)}" aria-label="${label}" ${attributes}>`;
  }
  const typeLabel={normal:'正常生产',special:'特殊班次',stop:'停产',holiday:'节假日'};
  let workshops=['印刷车间','机械车间','制袋车间','笔记本车间','礼品盒车间','包装车间','打孔车间'];
  // 与页面下拉框的默认值保持一致，避免首次渲染时只显示“全厂”模板。
  const state={panel:'calendar',month:new Date(new Date().getFullYear(),new Date().getMonth(),1),workshop:'印刷车间',status:'',query:'',selected:new Set(),modalAction:'',editingId:null};

  let shiftTemplates=[];
  // 设备加班配置使用 APS 设备台账中的真实编码，避免把显示名称写进排程约束。
  let resources=[];
  const generateShiftCode=()=>{let n=shiftTemplates.length+1,code='';do{code=`SHIFT-${String(n++).padStart(3,'0')}`;}while(shiftTemplates.some(x=>x.id===code));return code;};
  // Keep a self-contained copy of the selected template on the option.  This
  // avoids losing the shift details when a calendar refresh replaces the
  // runtime template array while the date dialog is open.
  function selectedShiftTemplate(selectId){
    const select=$(selectId),value=String(select?.value||'').trim();
    if(!value)return null;
    const found=shiftTemplates.find(item=>String(item.id||'').trim()===value);
    if(found)return found;
    const raw=select?.selectedOptions?.[0]?.dataset?.templateShifts;
    if(!raw)return null;
    try{return {id:value,shifts:JSON.parse(raw)};}catch(_error){return null;}
  }

  let exceptions={};
  let shutdownPlans=[];
  let logs=[];
  let toastTimer=0;
  function showToast(msg){const t=$('calendarToast');t.textContent=msg;t.classList.add('show');clearTimeout(toastTimer);toastTimer=setTimeout(()=>t.classList.remove('show'),1900);}
  function setPanel(name){
    state.panel=name;
    document.querySelectorAll('.calendar-inner-tab').forEach(tab=>{
      const active=tab.dataset.panel===name;
      tab.classList.toggle('active',active);
      if(active)tab.setAttribute('aria-current','page');else tab.removeAttribute('aria-current');
    });
    document.querySelectorAll('.calendar-panel').forEach(panel=>panel.classList.toggle('active',panel.dataset.panel===name));
    $('calendarStatusFilter').hidden=name!=='calendar';
    $('calendarSearchInput').placeholder={calendar:'搜索日期、班次或备注',shift:'搜索班次模板',shutdown:'搜索停产计划',log:'搜索变更记录'}[name];
    renderCurrent();
  }
  function currentExceptions(){if(!exceptions[state.workshop])exceptions[state.workshop]={};return exceptions[state.workshop];}
  function defaultDayInfo(date){
    const template=window.BZWorkshopCalendar.templateFor(state.workshop,dateKey(date));
    if (!template) return {type:'normal',label:'待配置班次',shifts:[],remark:'该日期没有生效的班次模板'};
    return {type:'normal',label:template.name,shifts:template.shifts.map(p=>`${p.name||'班次'} ${p.start}—${p.end}`),
      remark:`${template.scope} · ${template.name}`};
  }
  function dayInfo(date){
    return currentExceptions()[dateKey(date)]||defaultDayInfo(date);
  }
  function displayType(info){
    if(info.type==='normal'&&!info.shifts.length)return 'unconfigured';
    return info.type;
  }
  const calendarLabels={...typeLabel,unconfigured:'待配置'};
  function compactShift(shift){
    const times=String(shift).match(/(\d{1,2}:\d{2})\s*[—–-]\s*(?:次日)?(\d{1,2}:\d{2})$/);
    if(!times)return '查看班次';
    const [,start,end]=times;
    return `${start}–${end==='00:00'?'24:00':end}`;
  }
  function renderDayDetail(){
    const detail=$('calendarDayDetail');
    const keys=[...state.selected];
    if(keys.length!==1){
      detail.innerHTML=keys.length
        ? `<strong>已选 ${keys.length} 天</strong><span>可批量设置所选日期。按住 Shift 点击可增减日期。</span>`
        : '<span>点击日期查看班次和备注，按住 Shift 可多选日期。</span>';
      return;
    }
    const date=new Date(keys[0]+'T00:00:00');
    const info=dayInfo(date);
    const label=calendarLabels[displayType(info)];
    const localTemplate=info.remark===`${state.workshop} · ${info.label}`;
    const notes=[...new Set([info.label,...info.shifts,localTemplate?'':info.remark].filter(text=>text&&text!==label))];
    detail.innerHTML=`<strong>${date.getMonth()+1}月${date.getDate()}日</strong><span class="detail-state">${escapeHtml(label)}</span><div class="detail-notes">${notes.map(text=>`<span>${escapeHtml(text)}</span>`).join('')}</div>`;
  }
  function renderCalendar(){
    const year=state.month.getFullYear(), month=state.month.getMonth();
    $('calendarMonthTitle').textContent=`${year}年${month+1}月`;
    const offset=(state.month.getDay()+6)%7;
    const monthDays=new Date(year,month+1,0).getDate();
    const cellCount=Math.ceil((offset+monthDays)/7)*7;
    const today=dateKey(new Date()), query=state.query.toLowerCase();
    const cells=[];
    let matches=0;
    for(let index=0;index<cellCount;index++){
      const day=index-offset+1;
      if(day<1||day>monthDays){
        cells.push('<div class="calendar-day-blank" aria-hidden="true"></div>');
        continue;
      }
      const date=new Date(year,month,day), key=dateKey(date);
      const info=dayInfo(date), type=displayType(info), label=calendarLabels[type]||info.label;
      const description=[key,label,info.label,...info.shifts,info.remark].filter(Boolean).join(' ');
      const matchesFilter=(!state.status||state.status===label)&&description.toLowerCase().includes(query);
      if(matchesFilter)matches++;
      const working=type==='normal'||type==='special';
      const lines=working&&info.shifts.length?info.shifts.slice(0,2).map(compactShift):[label];
      const more=working&&info.shifts.length>2?`<small>+${info.shifts.length-2}</small>`:'';
      const selected=state.selected.has(key);
      cells.push(`<button type="button" class="calendar-day ${escapeHtml(type)}${selected?' selected':''}${matchesFilter?'':' filtered-out'}" data-date="${key}" aria-label="${escapeHtml(description)}" aria-pressed="${selected}"${key===today?' aria-current="date"':''}>
        <span class="day-heading"><span class="day-number">${day}</span>${more}</span>
        <span class="day-summary">${lines.map(line=>`<span>${escapeHtml(line)}</span>`).join('')}</span>
      </button>`);
    }
    $('calendarGrid').innerHTML=cells.join('');
    $('calendarSearchMeta').textContent=query||state.status?`匹配 ${matches} / ${monthDays} 天`:'';
    renderDayDetail();
  }
  function renderShifts(){
    const q=state.query.toLowerCase();const rows=shiftTemplates.filter(x=>(!q||JSON.stringify(x).toLowerCase().includes(q))&&(x.scope==='全厂'||x.scope===state.workshop));
    $('shiftTemplateBody').innerHTML=rows.map(x=>{const overtime=x.deviceOvertime||[];return `<tr><td><div class="table-main">${escapeHtml(x.id)}</div><div class="table-sub">${escapeHtml(x.name)}</div></td><td><div>${escapeHtml(x.scope)}</div>${overtime.length?`<div class="table-sub">设备加班 ${overtime.length} 行</div>`:''}</td><td><div class="shift-lines">${x.shifts.map(s=>`<span><span class="shift-tag">${escapeHtml(s.name)}</span>${escapeHtml(s.start)}—${escapeHtml(shiftEndLabel(s))}${s.break==null?'':` · 休${escapeHtml(s.break)}分`}</span>`).join('')}</div></td><td>${x.hours} 小时</td><td>${x.overnight?'是':'否'}</td><td>${escapeHtml(x.effective)}</td><td><span class="status-pill ${x.active?'active':'closed'}">${x.active?'启用':'停用'}</span></td><td class="shift-actions"><button class="link-btn" data-edit-shift="${x.id}">编辑</button><button class="link-btn" data-copy-shift="${x.id}">复制</button><button class="link-btn danger" data-delete-shift="${x.id}">删除</button></td></tr>`}).join('')||'<tr><td colspan="8">暂无匹配班次模板</td></tr>';
    $('shiftActiveCount').textContent=shiftTemplates.filter(x=>x.active).length;$('shiftOvernightCount').textContent=shiftTemplates.filter(x=>x.overnight).length;if($('shiftWorkshopCount'))$('shiftWorkshopCount').textContent=workshops.length;$('calendarSearchMeta').textContent=`当前显示 ${rows.length} 套班次模板`;
  }
  function renderShutdowns(){
    const q=state.query.toLowerCase();const rows=shutdownPlans.filter(x=>(!q||JSON.stringify(x).toLowerCase().includes(q))&&x.workshop===state.workshop);
    $('shutdownBody').innerHTML=rows.map(x=>`<tr><td><div class="table-main">${escapeHtml(x.id)}</div></td><td>${escapeHtml(x.workshop)}</td><td>${escapeHtml(x.start)}</td><td>${escapeHtml(x.end)}</td><td>${escapeHtml(x.shifts)}</td><td>${escapeHtml(x.reason)}</td><td>${x.affected?`<span class="status-pill risk">${x.affected}条</span>`:'0条'}</td><td><span class="status-pill ${x.status==='已结束'?'closed':'pending'}">${escapeHtml(shutdownLabels[x.status]||x.status)}</span></td><td><button class="link-btn" data-edit-stop="${x.id}">编辑</button><button class="link-btn" data-impact-stop="${x.id}">影响任务</button></td></tr>`).join('')||'<tr><td colspan="9">暂无匹配停产计划</td></tr>';
    $('calendarSearchMeta').textContent=`当前显示 ${rows.length} 条停产计划`;
  }
  function renderLogs(){
    const q=state.query.toLowerCase(),type=$('logTypeFilter').value;const rows=logs.filter(x=>x.server===true&&(!q||JSON.stringify(x).toLowerCase().includes(q))&&(!type||x.type===type));
    $('calendarLogBody').innerHTML=rows.map(x=>`<tr><td>${escapeHtml(x.time)}</td><td>${escapeHtml(x.type)}</td><td>${escapeHtml(x.object)}</td><td>${escapeHtml(x.summary)}</td><td>${escapeHtml(x.user)}</td><td><span class="status-pill active">${escapeHtml(x.result)}</span></td><td>${escapeHtml(x.trace)}</td></tr>`).join('')||'<tr><td colspan="7">暂无匹配变更记录</td></tr>';
    $('calendarSearchMeta').textContent=`当前显示 ${rows.length} 条变更记录`;
  }
  function renderCurrent(){
    $('calendarSearchWrap').classList.toggle('has-value',Boolean(state.query));
    if(state.panel==='calendar')renderCalendar();else if(state.panel==='shift')renderShifts();else if(state.panel==='shutdown')renderShutdowns();else renderLogs();
  }
  async function refreshAuditLogs(){
    try{
      const data=await window.BZApi?.request('/aps/audit');
      logs=(data?.items||[]).filter(x=>['CALENDAR','SHIFT','SHUTDOWN'].some(k=>String(x.c_action_code||'').includes(k))||String(x.c_business_type||'').includes('calendar')).map(x=>({server:true,time:x.d_create_time||'—',type:x.c_action_code||'—',object:x.c_business_id||'—',summary:(x.j_after_data||{}).summary||x.c_result_status||'—',user:x.c_operator_id||'—',result:x.c_result_status||'—',trace:x.c_log_id||'—'}));
      if(state.panel==='log')renderLogs();
    }catch(_error){ /* 保留未提交草稿并显示空态，不伪造服务端历史 */ }
  }

  function openModal(title,subtitle,action,html,editingId){state.modalAction=action;state.editingId=editingId||null;$('calendarModalTitle').textContent=title;$('calendarModalSubtitle').textContent=subtitle||'';$('calendarModalBody').innerHTML=html;$('calendarModal').classList.add('open');$('calendarModalMask').classList.add('open');$('calendarModal').setAttribute('aria-hidden','false');}
  function closeModal(){$('calendarModal').classList.remove('open');$('calendarModalMask').classList.remove('open');$('calendarModal').setAttribute('aria-hidden','true');}
  function batchDateModal(){
    const selected=[...state.selected].sort();const fullSelection=selected.length>4?` data-full-text="${escapeHtml(selected.join('、'))}"`:'';const selectedText=selected.length?`已选择 ${selected.length} 个日期：${selected.slice(0,4).join('、')}${selected.length>4?'…':''}`:'未预选日期，请填写日期范围';
    openModal('批量设置日期','特殊日期将覆盖车间默认班次','batch-date',`<div class="form-grid"><div class="form-row full"><div class="date-range-display"${fullSelection}>${escapeHtml(selectedText)}</div></div>${selected.length?'':`<div class="form-row"><label class="form-label"><em>*</em>开始日期</label><input class="form-control" id="batchStartDate" type="date" value=""></div><div class="form-row"><label class="form-label"><em>*</em>结束日期</label><input class="form-control" id="batchEndDate" type="date" value=""></div>`}<div class="form-row"><label class="form-label"><em>*</em>日期类型</label><select class="form-control" id="batchDateType"><option value="normal">正常生产</option><option value="special" selected>特殊班次</option><option value="holiday">节假日</option><option value="stop">车间停产</option></select></div><div class="form-row"><label class="form-label">引用班次模板</label><select class="form-control" id="batchShiftTemplate">${shiftTemplates.filter(x=>x.active&&(x.scope==='全厂'||x.scope===state.workshop)).map(x=>`<option value="${escapeHtml(x.id)}" data-template-shifts="${escapeHtml(JSON.stringify(x.shifts||[]))}">${escapeHtml(x.name)}</option>`).join('')}</select></div><div class="form-row full"><label class="form-label">启用班次</label><div class="check-line"><label><input checked id="batchShift1" type="checkbox">第一班/白班</label><label><input checked id="batchShift2" type="checkbox">第二班/中班</label><label><input checked id="batchShift3" type="checkbox">第三班/夜班</label></div></div><div class="form-row full"><label class="form-label">设置原因</label><input class="form-control" id="batchDateRemark" value="" maxlength="80"></div><div class="form-tip">保存后会检查受影响的已预排和已正式排产任务；系统只标记冲突并纳入下一次滚动重排或人工调整，不自动删除已有计划。</div></div>`);
  }
  function devicesForWorkshop(workshop){
    return resources.filter(item=>item.workshop===workshop||item.c_workshop_code===workshop);
  }
  function normalizeDeviceOvertime(item){
    const rows=item?.deviceOvertime||item?.j_device_overtime||[];
    return Array.isArray(rows)?rows.map(row=>({
      workshop:row.workshop||row.workshopCode||'',
      resourceIds:(typeof (row.resourceIds||row.resources||row.deviceIds)==='string'?[row.resourceIds||row.resources||row.deviceIds]:(row.resourceIds||row.resources||row.deviceIds||[])).map(String),
      start:row.start||'',end:row.end||''
    })):[];
  }
  function selectedOverrideDevices(row){
    return [...(row?.querySelectorAll('[data-override-device]:checked')||[])].map(input=>String(input.value||'')).filter(Boolean);
  }
  function devicePickerOptions(workshop,selected=[]){
    if(!workshop)return '';
    const selectedSet=new Set(selected.map(String));
    const knownCodes=new Set(devicesForWorkshop(workshop).map(device=>String(device.code||device.c_resource_code||'')));
    const options=devicesForWorkshop(workshop).map(device=>{
      const code=String(device.code||device.c_resource_code||'');
      return `<label class="shift-device-picker-option"><input type="checkbox" data-override-device value="${escapeHtml(code)}" ${selectedSet.has(code)?'checked':''}><span>${escapeHtml(device.name||device.c_resource_name||code)} · ${escapeHtml(code)}</span></label>`;
    }).join('');
    const missing=[...selectedSet].filter(code=>!knownCodes.has(code)).map(code=>`<label class="shift-device-picker-option"><input type="checkbox" data-override-device value="${escapeHtml(code)}" checked><span>${escapeHtml(code)} · 设备台账待加载</span></label>`).join('');
    return options+missing||'<span class="shift-device-picker-empty">该车间暂无启用设备</span>';
  }
  function updateDevicePicker(row,selected=selectedOverrideDevices(row)){
    const workshop=row.querySelector('[data-override-workshop]')?.value||'';
    const menu=row.querySelector('[data-override-device-menu]');
    const trigger=row.querySelector('[data-override-device-trigger]');
    if(!menu||!trigger)return;
    menu.innerHTML=devicePickerOptions(workshop,selected);
    const count=selectedOverrideDevices(row).length;
    trigger.disabled=!workshop;
    if(!workshop){
      row.classList.remove('device-picker-open');
      trigger.setAttribute('aria-expanded','false');
    }
    trigger.textContent=count?`已选择 ${count} 台设备`:'请选择设备';
    trigger.classList.toggle('has-selection',count>0);
  }
  function deviceOverrideRowHtml(row={},index=0){
    const workshop=row.workshop||'';
    const selected=new Set((row.resourceIds||[]).map(String));
    return `<div class="shift-device-override" data-override-row="${index}">
      <select class="form-control shift-override-workshop" data-override-workshop aria-label="加班车间">
        <option value="">请选择车间</option>
        ${workshops.map(w=>`<option value="${escapeHtml(w)}" ${w===workshop?'selected':''}>${escapeHtml(w)}</option>`).join('')}
      </select>
      <div class="shift-override-device-picker" data-override-device-picker>
        <button type="button" class="form-control shift-device-picker-trigger" data-override-device-trigger aria-expanded="false" ${workshop?'':'disabled'}>${selected.size?`已选择 ${selected.size} 台设备`:'请选择设备'}</button>
        <div class="shift-device-picker-menu" data-override-device-menu>${devicePickerOptions(workshop,[...selected])}</div>
      </div>
      <div class="shift-override-time-side" aria-label="加班时间范围">
        ${shiftTimeInput(row.start,'加班开始时间','data-override-start')}
        <span class="shift-override-dash">—</span>
        ${shiftTimeInput(row.end,'加班结束时间','data-override-end')}
      </div>
      <button type="button" class="date-rule-remove shift-override-remove" title="删除此行">×</button>
    </div>`;
  }
  function bindDeviceOverrideRows(){
    const container=$('shiftDeviceOverrides');if(!container)return;
    container.querySelectorAll('.shift-device-override').forEach(row=>{
      if(row.dataset.bound==='1')return;
      row.dataset.bound='1';
      const workshop=row.querySelector('[data-override-workshop]');
      workshop?.addEventListener('change',()=>updateDevicePicker(row,[]));
      const trigger=row.querySelector('[data-override-device-trigger]');
      trigger?.addEventListener('click',event=>{
        event.stopPropagation();
        const open=row.classList.toggle('device-picker-open');
        trigger.setAttribute('aria-expanded',String(open));
      });
      row.addEventListener('change',event=>{
        if(event.target.matches('[data-override-device]'))updateDevicePicker(row);
      });
      row.querySelector('[data-override-remove]')?.addEventListener('click',()=>row.remove());
      row.querySelector('.shift-override-remove')?.addEventListener('click',()=>row.remove());
    });
    const addButton=$('addShiftDeviceOverride');
    if(!addButton||addButton.dataset.bound==='1')return;
    addButton.dataset.bound='1';
    addButton.addEventListener('click',()=>{
      const index=container.querySelectorAll('.shift-device-override').length;
      container.insertAdjacentHTML('beforeend',deviceOverrideRowHtml({},index));
      bindDeviceOverrideRows();
    });
    if(container.dataset.outsideBound!=='1'){
      container.dataset.outsideBound='1';
      document.addEventListener('click',event=>{
        if(!event.target.closest('[data-override-device-picker]'))container.querySelectorAll('.device-picker-open').forEach(row=>{
          row.classList.remove('device-picker-open');
          row.querySelector('[data-override-device-trigger]')?.setAttribute('aria-expanded','false');
        });
      });
    }
  }
  function shiftModal(item,asCopy=false){
    const isNew=!item||asCopy;
    const x=item||{id:generateShiftCode(),name:'',scope:'全厂',shifts:[],active:true,effective:'',deviceOvertime:[]};
    if(asCopy)x.id=generateShiftCode();
    const second=x.shifts[1]||null,third=x.shifts[2]||null;
    const effectiveStart=String(x.effective||'').match(/\d{4}-\d{2}-\d{2}/)?.[0]||'';
    const breakMinutes=x.shifts[0]?.break??30;
    const overrides=normalizeDeviceOvertime(x);
    const overrideRows=overrides.length?overrides:[{}];
    const timeOptions=Array.from({length:48},(_,i)=>`<option value="${pad(Math.floor(i/2))}:${i%2?'30':'00'}"></option>`).join('');
    openModal(item?'编辑班次模板':'新增班次模板','模板编码由系统自动生成；班次由车间日历统一定义，排产只落到设备',item?'edit-shift':'add-shift',`<div class="form-grid"><div class="form-row"><label class="form-label"><em>*</em>模板编码</label><input class="form-control" id="shiftCode" value="${escapeHtml(x.id)}" ${item?'readonly':''}></div><div class="form-row"><label class="form-label"><em>*</em>模板名称</label><input class="form-control" id="shiftName" value="${escapeHtml(x.name)}"></div><div class="form-row full shift-scope-block"><div class="shift-scope-head"><div><label class="form-label">适用范围 · 生效日期</label><input class="form-control" id="shiftEffective" type="date" value="${effectiveStart}"></div><div><label class="form-label">默认适用车间</label><select class="form-control" id="shiftScope">${['全厂',...workshops].map(w=>`<option value="${escapeHtml(w)}" ${w===x.scope?'selected':''}>${w==='全厂'?'全厂（不限车间）':escapeHtml(w)}</option>`).join('')}</select></div></div><div class="shift-device-overrides-title"><b>设备加班时段</b><small>仅选中的设备在这里追加时间，未选设备继续使用标准班次；可增加多行。</small></div><div class="shift-device-overrides-head"><span>车间</span><span>设备（可多选）</span><span>加班时间（24 小时制）</span><span></span></div><div id="shiftDeviceOverrides" class="shift-device-overrides">${overrideRows.map((row,index)=>deviceOverrideRowHtml(row,index)).join('')}</div><button type="button" class="date-rule-add" id="addShiftDeviceOverride">＋ 添加车间、设备和时间</button></div><div class="form-row"><label class="form-label"><em>*</em>班次1名称</label><input class="form-control" id="shift1Name" value="${escapeHtml(x.shifts[0]?.name||'')}"></div><div class="form-row"><label class="form-label"><em>*</em>班次1时间</label><div class="check-line">${shiftTimeInput(x.shifts[0]?.start||'','班次1开始时间','id="shift1Start"')}<span>—</span>${shiftTimeInput(x.shifts[0]?.end||'','班次1结束时间','id="shift1End"')}</div></div><div class="form-row"><label class="form-label">班次2名称（可选）</label><input class="form-control" id="shift2Name" value="${escapeHtml(second?.name||(item?'':'中班'))}" placeholder="单班模板请留空"></div><div class="form-row"><label class="form-label">班次2时间</label><div class="check-line">${shiftTimeInput(second?.start||(item?'':'16:00'),'班次2开始时间','id="shift2Start"')}<span>—</span>${shiftTimeInput(second?.end||(item?'':'00:00'),'班次2结束时间','id="shift2End"')}</div></div><div class="form-row"><label class="form-label">班次3名称（可选）</label><input class="form-control" id="shift3Name" value="${escapeHtml(third?.name||'')}" placeholder="两班模板请留空"></div><div class="form-row"><label class="form-label">班次3时间</label><div class="check-line">${shiftTimeInput(third?.start||'00:00','班次3开始时间','id="shift3Start"')}<span>—</span>${shiftTimeInput(third?.end||'','班次3结束时间','id="shift3End"')}</div></div><div class="form-row"><label class="form-label">每班休息</label><input class="form-control" id="shiftBreak" type="number" min="0" value="${breakMinutes}"></div><div class="form-row"><label class="form-label">状态</label><select class="form-control" id="shiftActive"><option value="1" ${x.active?'selected':''}>启用</option><option value="0" ${!x.active?'selected':''}>停用</option></select></div><div class="form-tip">班次2、班次3为可选项；结束时间早于或等于开始时间时，系统按跨日班次处理。设备加班的结束时间早于开始时间时，延续到次日。</div><datalist id="shiftTimeOptions">${timeOptions}</datalist></div>`,x.id);
    const codeInput=$('shiftCode');codeInput.readOnly=true;codeInput.classList.add('readonly-code');codeInput.closest('.form-row').querySelector('.form-label').innerHTML='模板编码（系统自动生成）';
    $('calendarModalSubtitle').textContent='模板编码由系统自动生成，班次模板由车间日历统一定义';
    bindDeviceOverrideRows();
    if(isNew){state.modalAction='add-shift';state.editingId=null;$('calendarModalTitle').textContent='新增班次模板';}
  }
  function stopModal(item){
    const today=new Date().toISOString().slice(0,10);
    const x=item||{id:`STOP-${Date.now().toString().slice(-6)}`,workshop:state.workshop,start:`${today} 08:00`,end:`${today} 18:00`,shifts:'',reason:''};
    const toLocal=s=>s.replace(' ','T');
    openModal(item?'编辑停产计划':'新增停产计划','仅维护车间级停产；设备维修、保养和故障请在“设备与能力”维护',item?'edit-stop':'add-stop',`<div class="form-grid"><div class="form-row"><label class="form-label"><em>*</em>计划编号</label><input class="form-control" id="stopCode" value="${escapeHtml(x.id)}" ${item?'readonly':''}></div><div class="form-row"><label class="form-label"><em>*</em>车间</label><select class="form-control" id="stopWorkshop">${workshops.map(w=>`<option ${w===x.workshop?'selected':''}>${escapeHtml(w)}</option>`).join('')}</select></div><div class="form-row"><label class="form-label"><em>*</em>开始时间</label><input class="form-control" id="stopStart" type="datetime-local" value="${toLocal(x.start)}"></div><div class="form-row"><label class="form-label"><em>*</em>结束时间</label><input class="form-control" id="stopEnd" type="datetime-local" value="${toLocal(x.end)}"></div><div class="form-row"><label class="form-label">状态</label><select id="stopStatus" class="form-control"><option value="planned">已排定</option><option value="cancelled" ${x.status==='cancelled'?'selected':''}>已取消</option></select></div><div class="form-row"><label class="form-label">影响班次（按起止时间停产）</label><select class="form-control" id="stopShifts"><option ${x.shifts==='全部班次'?'selected':''}>全部班次</option><option>早班</option><option>中班</option><option>夜班</option><option>指定时间段</option></select></div><div class="form-row"><label class="form-label"><em>*</em>停产原因</label><input class="form-control" id="stopReason" value="${escapeHtml(x.reason)}"></div><div class="form-row full"><label class="form-label">备注</label><input class="form-control" id="stopRemark" value="保存前检查受影响排产任务"></div><div class="form-tip">停产计划优先于班次模板。若影响已排任务，系统展示任务清单和冲突，不静默删除或自动改排。</div></div>`,x.id);
  }

  function rangeDates(start,end){const out=[];if(!start||!end)return out;let d=new Date(start+'T00:00:00'),e=new Date(end+'T00:00:00');if(d>e)return out;while(d<=e&&out.length<366){out.push(dateKey(d));d.setDate(d.getDate()+1);}return out;}
  function timeMinutes(t){const [h,m]=t.split(':').map(Number);return h*60+m;}
  function syncRuntimeRule(workshop,key,type,template){
    if(!window.BZWorkshopCalendar?.setDateRule)return;
    if(type==='normal'){window.BZWorkshopCalendar.clearDateRule?.(workshop,key);return;}
    if(type==='holiday'||type==='stop'){window.BZWorkshopCalendar.setDateRule(workshop,key,{type,label:typeLabel[type],available:false});return;}
    if(template?.shifts?.length){window.BZWorkshopCalendar.setDateRule(workshop,key,{start:template.shifts[0].start,end:template.shifts[template.shifts.length-1].end,type:'special',label:'特殊班次',available:true,periods:template.shifts});}
  }
  function syncAdjustmentCalendarFromRuntime(){
    const runtime=window.BZWorkshopCalendar?.special||{};
    workshops.forEach(workshop=>{
      if(!exceptions[workshop])exceptions[workshop]={};
      Object.keys(exceptions[workshop]).forEach(key=>{if(exceptions[workshop][key]?.source==='result-adjust')delete exceptions[workshop][key];});
      Object.entries(runtime[workshop]||{}).forEach(([key,rule])=>{
        if(rule?.source==='result-adjust'){exceptions[workshop][key]={type:'special',label:rule.label||'排产调整加班',shifts:[`${rule.shiftName||'加班班'} ${rule.start||''}—${rule.end||''}`],remark:rule.remark||'排产结果人工调整回写',source:'result-adjust'};return;}
        if(!exceptions[workshop][key])exceptions[workshop][key]={type:rule.available===false?'stop':'special',label:rule.label||'特殊班次',shifts:[`${rule.shiftName||''} ${rule.start||''}—${rule.end||''}`],remark:rule.remark||'车间日历特殊日期'};
      });
    });
    if(state.panel==='calendar')renderCalendar();
  }
  function applyAdjustmentOvertime(workshop,key,start,end,meta={}){
    if(!workshop||!key||!end)return false;
    if(!exceptions[workshop])exceptions[workshop]={};
    const label=meta.label||'排产调整加班';
    const remark=meta.remark||`排产结果人工调整触发：${meta.order||'任务'} ${meta.process||''}`.trim();
    window.BZWorkshopCalendar?.setDateRule?.(workshop,key,{start:start||'',end,type:'special',label,available:true,source:'result-adjust',remark,shiftName:'加班班'});
    exceptions[workshop][key]={type:'special',label,shifts:[`加班班 ${start||''}—${end}`],remark,source:'result-adjust'};
    logs.unshift({time:meta.time||new Date().toISOString(),type:'日期设置',object:`${workshop} / ${key.slice(5)}`,summary:`排产人工调整回写特殊班次 ${start||''}—${end}${meta.order?`；关联${meta.order} ${meta.process||''}`:''}`,user:meta.user||(window.BZCurrentUser?.displayName||'—'),result:'成功',trace:meta.trace||`TR-ADJ-${Date.now().toString().slice(-4)}`});
    if(state.panel==='calendar'&&state.workshop===workshop)renderCalendar();
    return true;
  }
  function addAdjustmentCalendarLog(entry={}){
    logs.unshift({time:entry.time||new Date().toISOString(),type:entry.type||'日期设置',object:entry.object||'排产调整',summary:entry.summary||'排产调整同步车间日历',user:entry.user||(window.BZCurrentUser?.displayName||'—'),result:entry.result||'成功',trace:entry.trace||`TR-ADJ-${Date.now().toString().slice(-4)}`});
    if(state.panel==='log')renderLogs();
  }

  async function persistCalendarDates(dates){
    const sourceUpdateTime=new Date().toISOString();
    const items=(dates||[]).map(key=>{
      const rule=currentExceptions()[key]||{type:'normal'};
      const workingDay=!['holiday','stop'].includes(rule.type);
      let workPeriods=[];
      if(workingDay && rule.shifts?.length){
        workPeriods=rule.shifts.map(raw=>{
          const match=String(raw).match(/^(.*?)\s+(\d{2}:\d{2})[—-](\d{2}:\d{2})$/);
          if(!match) throw new Error(`${key} 缺少有效的班次起止时间`);
          return {name:match[1],start:match[2],end:match[3]==='24:00'?'00:00':match[3],break:0};
        });
      }else if(workingDay && rule.type==='normal'){
        workPeriods=window.BZWorkshopCalendar.templateFor(state.workshop,key)?.shifts||[];
      }
      return {calendarId:`${state.workshop}-${key}`,workshopCode:state.workshop,calendarDate:key,
        workPeriods,workingDay,sourceUpdateTime,exception:{type:rule.type,label:rule.label,remark:rule.remark}};
    });
    const ticket=window.BZEngineIssues?.capture('calendar',state.workshop);
    if(items.length) await window.BZApi.request('/integration/erp/calendar/sync',{method:'POST',body:JSON.stringify({batchId:`CAL-${Date.now()}`,items})});
    if(items.length)window.BZEngineIssues?.saved(ticket);
  }
  const shutdownLabels={planned:'已排定',pending:'已排定',approved:'已批准',active:'生效中',cancelled:'已取消',completed:'已结束'};
  function factoryTime(value){
    return new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}).format(new Date(value));
  }
  async function saveTemplate(payload){
    const subject=payload.shutdownPlans?.[0]?.workshop||payload.shiftTemplates?.[0]?.scope;
    const ticket=window.BZEngineIssues?.capture('calendar',subject);
    await window.BZApi.request('/integration/calendar/templates',{method:'POST',body:JSON.stringify(payload)});
    await loadBackendCalendar();window.BZEngineIssues?.saved(ticket);
  }

  async function handleConfirm(){
    if(state.modalAction==='batch-date'){
      const dates=state.selected.size?[...state.selected]:rangeDates($('batchStartDate')?.value,$('batchEndDate')?.value);if(!dates.length){showToast('请选择日期或填写有效日期范围');return;}
      const type=$('batchDateType').value,template=selectedShiftTemplate('batchShiftTemplate');let shifts=[];
      if(type==='holiday')shifts=['无生产班次'];else if(type==='stop')shifts=['全日停产'];else if(template){const selectedFlags=[$('batchShift1')?.checked,$('batchShift2')?.checked,$('batchShift3')?.checked];shifts=template.shifts.filter((_,i)=>selectedFlags[i]!==false).map(s=>`${s.name} ${s.start}—${s.end==='00:00'?'24:00':s.end}`);if(!shifts.length)shifts=template.shifts.slice(0,1).map(s=>`${s.name} ${s.start}—${s.end}`);}
      dates.forEach(key=>{if(type==='normal')delete currentExceptions()[key];else currentExceptions()[key]={type,label:type==='special'?'特殊班次':typeLabel[type],shifts,remark:$('batchDateRemark').value||'批量日期设置'};syncRuntimeRule(state.workshop,key,type,template);});
      try { await persistCalendarDates(dates); await loadBackendCalendar(); } catch(error) { showToast(error.message||'日历保存失败'); return; }
      state.selected.clear();closeModal();renderCalendar();showToast(`已设置 ${dates.length} 个日期`);return;
    }
    if(state.modalAction==='add-shift'||state.modalAction==='edit-shift'){
      const id=$('shiftCode').value.trim(),name=$('shiftName').value.trim();if(!id||!name){showToast('请填写模板编码和名称');return;}
      if(state.modalAction==='add-shift'&&shiftTemplates.some(x=>x.id===id)){showToast('模板编码已存在，请更换编码');return;}
      const b=Math.max(0,Number($('shiftBreak').value||0));
      const s1={name:$('shift1Name').value.trim(),start:$('shift1Start').value,end:$('shift1End').value,break:b};
      if(!s1.name||!s1.start||!s1.end){showToast('请完整填写班次1名称和时间');return;}
      const s2name=$('shift2Name').value.trim(),s2start=$('shift2Start').value,s2end=$('shift2End').value,shifts=[s1];
      if(s2name){if(!s2start||!s2end){showToast('请完整填写班次2时间，或清空班次2名称');return;}shifts.push({name:s2name,start:s2start,end:s2end,break:b});}
      const s3name=$('shift3Name').value.trim(),s3start=$('shift3Start').value,s3end=$('shift3End').value;
      if(s3name){if(!s2name){showToast('请先填写班次2，再填写班次3');return;}if(!s3start||!s3end){showToast('请完整填写班次3时间，或清空班次3名称');return;}shifts.push({name:s3name,start:s3start,end:s3end,break:b});}
      if(shifts.some(s=>!isShiftTime(s.start)||!isShiftTime(s.end))){showToast('班次时间请使用 24 小时制（HH:mm）');return;}
      let total=0,overnight=false;shifts.forEach(s=>{let a=timeMinutes(s.start),z=timeMinutes(s.end);if(z<=a){z+=1440;overnight=true;}total+=Math.max(0,z-a-s.break);});
      const deviceOvertime=[];
      for(const row of document.querySelectorAll('#shiftDeviceOverrides .shift-device-override')){
        const workshop=row.querySelector('[data-override-workshop]')?.value||'';
        const resourceIds=selectedOverrideDevices(row);
        const start=row.querySelector('[data-override-start]')?.value||'',end=row.querySelector('[data-override-end]')?.value||'';
        if(!workshop&&!resourceIds.length&&!start&&!end)continue;
        if(!workshop||!resourceIds.length||!start||!end){showToast('请完整填写设备加班行，或删除该行');return;}
        if(!isShiftTime(start)||!isShiftTime(end)){showToast('加班时间请使用 24 小时制（HH:mm）');return;}
        if(start===end){showToast('加班开始和结束时间不能相同');return;}
        deviceOvertime.push({workshop,resourceIds,start,end});
      }
      const next={id,name,scope:$('shiftScope').value,shifts,deviceOvertime,hours:Math.round(total/6)/10,overnight,effective:$('shiftEffective').value,active:$('shiftActive').value==='1'};
      try{await saveTemplate({shiftTemplates:[next]});}catch(error){showToast(error.message||'班次模板保存失败');return;} closeModal();setPanel('shift');showToast('班次模板已保存');return;
    }
    if(state.modalAction==='add-stop'||state.modalAction==='edit-stop'){
      const id=$('stopCode').value.trim(),start=$('stopStart').value,end=$('stopEnd').value,reason=$('stopReason').value.trim();if(!id||!start||!end||!reason){showToast('请填写完整停产计划');return;}if(new Date(end)<=new Date(start)){showToast('结束时间必须晚于开始时间');return;}
      const next={id,workshop:$('stopWorkshop').value,start:start+':00+08:00',end:end+':00+08:00',
        shifts:$('stopShifts').value,reason,status:$('stopStatus').value};
      try{await saveTemplate({shutdownPlans:[next]});}catch(error){showToast(error.message||'停产计划保存失败');return;} closeModal();setPanel('shutdown');showToast('停产计划已保存');return;
    }
    closeModal();
  }

  $('calendarInnerTabs').addEventListener('click',e=>{const b=e.target.closest('.calendar-inner-tab');if(b)setPanel(b.dataset.panel);});
  $('calendarSearchInput').addEventListener('input',e=>{state.query=e.target.value.trim();renderCurrent();});
  $('calendarClearSearch').addEventListener('click',()=>{$('calendarSearchInput').value='';state.query='';$('calendarSearchInput').focus();renderCurrent();});
  $('calendarWorkshopFilter').addEventListener('change',e=>{state.workshop=e.target.value;state.selected.clear();renderCurrent();});
  $('calendarStatusFilter').addEventListener('change',e=>{state.status=e.target.value;renderCurrent();});
  $('prevMonthBtn').addEventListener('click',()=>{state.month=new Date(state.month.getFullYear(),state.month.getMonth()-1,1);state.selected.clear();renderCalendar();});
  $('nextMonthBtn').addEventListener('click',()=>{state.month=new Date(state.month.getFullYear(),state.month.getMonth()+1,1);state.selected.clear();renderCalendar();});
  $('todayMonthBtn').addEventListener('click',()=>{const now=new Date();state.month=new Date(now.getFullYear(),now.getMonth(),1);state.selected.clear();renderCalendar();});
  $('calendarGrid').addEventListener('click',event=>{
    const cell=event.target.closest('button[data-date]');
    if(!cell)return;
    const key=cell.dataset.date;
    if(!event.shiftKey)state.selected.clear();
    if(state.selected.has(key))state.selected.delete(key);else state.selected.add(key);
    $('calendarGrid').querySelectorAll('button[data-date]').forEach(button=>{
      const selected=state.selected.has(button.dataset.date);
      button.classList.toggle('selected',selected);
      button.setAttribute('aria-pressed',String(selected));
    });
    renderDayDetail();
  });
  $('batchDateBtn').addEventListener('click',batchDateModal);
  document.querySelector('[data-open-shift]').addEventListener('click',()=>shiftModal(null));
  document.querySelector('[data-open-shutdown]').addEventListener('click',()=>stopModal(null));
  $('shiftTemplateBody').addEventListener('click',e=>{const id=e.target.closest('[data-edit-shift]')?.dataset.editShift;if(id)shiftModal(shiftTemplates.find(x=>x.id===id));const copy=e.target.closest('[data-copy-shift]')?.dataset.copyShift;if(copy){const src=shiftTemplates.find(x=>x.id===copy);if(src)shiftModal({...src,name:`${src.name}副本`,shifts:src.shifts.map(s=>({...s}))},true);}const remove=e.target.closest('[data-delete-shift]')?.dataset.deleteShift;if(remove){const item=shiftTemplates.find(x=>x.id===remove);if(item&&window.confirm(`确认删除班次模板“${item.name}（${item.id}）”吗？\n删除后，已引用该模板的历史日历记录不受影响。`)){window.BZApi.request(`/integration/calendar/templates/shift/${encodeURIComponent(item.id)}`,{method:'DELETE'}).then(async()=>{await loadBackendCalendar();renderShifts();showToast('班次模板已删除')}).catch(error=>showToast(error.message||'删除失败'));}}});
  $('shutdownBody').addEventListener('click',e=>{const id=e.target.closest('[data-edit-stop]')?.dataset.editStop;if(id)stopModal(shutdownPlans.find(x=>x.id===id));const impact=e.target.closest('[data-impact-stop]')?.dataset.impactStop;if(impact){const x=shutdownPlans.find(p=>p.id===impact);openModal('当前可见的受影响任务',impact,'impact',
      x.impacts.length?x.impacts.map(t=>`<p><b>${escapeHtml(t.order)}</b> · ${escapeHtml(t.device)} · ${escapeHtml(t.version)}（${t.status==='formal'?'正式':'候选'}）</p>`).join(''):'<p>当前可见计划中没有重叠任务。</p>');}});
  $('logTypeFilter').addEventListener('change',renderLogs);$('exportLogBtn').addEventListener('click',()=>exportCurrent(true));
  $('syncCalendarBtn').addEventListener('click',async()=>{try{await persistCalendarDates(Object.keys(currentExceptions()));await refreshAuditLogs();showToast('车间日历已同步至后端');}catch(error){showToast(error.message||'车间日历同步失败');}});
  $('refreshCalendarBtn').addEventListener('click',()=>{renderCurrent();showToast('车间日历数据已刷新');});
  function exportCurrent(logOnly){let rows;if(logOnly||state.panel==='log')rows=[['时间','类型','对象','变更摘要','操作人/来源','结果','追踪号'],...logs.filter(x=>x.server===true).map(x=>[x.time,x.type,x.object,x.summary,x.user,x.result,x.trace])];else if(state.panel==='shift')rows=[['模板编码','模板名称','适用范围','设备加班配置','班次明细','有效工时','跨日','状态'],...shiftTemplates.map(x=>[x.id,x.name,x.scope,(x.deviceOvertime||[]).map(row=>`${row.workshop}:${(row.resourceIds||[]).join('、')} ${row.start}-${row.end}`).join('|'),x.shifts.map(s=>`${s.name} ${s.start}-${s.end}`).join('|'),x.hours,x.overnight?'是':'否',x.active?'启用':'停用'])];else if(state.panel==='shutdown')rows=[['计划编号','车间','开始','结束','影响班次','原因','状态'],...shutdownPlans.map(x=>[x.id,x.workshop,x.start,x.end,x.shifts,x.reason,x.status])];else rows=[['日期','车间','日期类型','班次','原因'],...Object.entries(currentExceptions()).map(([k,v])=>[k,state.workshop,typeLabel[v.type],v.shifts.join('|'),v.remark])];const csv='\ufeff'+rows.map(r=>r.map(v=>`"${String(v??'').replace(/"/g,'""')}"`).join(',')).join('\n');const url=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'}));const a=document.createElement('a');a.href=url;a.download=`车间日历_${state.panel}.csv`;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);showToast('已导出当前页面数据');}
  $('exportCalendarBtn').addEventListener('click',()=>exportCurrent(false));
  ['calendarModalClose','calendarModalCancel','calendarModalMask'].forEach(id=>$(id).addEventListener('click',closeModal));$('calendarModalConfirm').addEventListener('click',handleConfirm);
  document.addEventListener('keydown',e=>{if(e.key==='Escape')closeModal();});

  async function loadBackendCalendar(){
    try {
      const responses=await Promise.allSettled([window.BZApi?.request('/integration/calendar'),window.BZApi?.request('/integration/calendar/templates'),window.BZApi?.request('/aps/resources')]);
      const result=responses[0].status==='fulfilled'?responses[0].value:null;
      const templates=responses[1].status==='fulfilled'?responses[1].value:null;
      const resourceResult=responses[2].status==='fulfilled'?responses[2].value:null;
      if(!result||!templates){const failure=responses.find(response=>response.status==='rejected');throw failure?.reason||new Error('车间日历加载失败');}
      // 旧前道日历保持原编码，不作为新车间的产能。
      const canonicalWorkshop=shop=>String(shop||'');
      resources=(resourceResult?.items||[]).filter(x=>x.b_enabled!==false).map(x=>({code:x.c_resource_code||x.c_resource_id,name:x.c_resource_name||x.c_resource_code,workshop:x.c_workshop_code||''}));
      const templateRows=(templates?.shiftTemplates||[]).map(x=>({...x,id:x.c_shift_id,name:x.c_shift_name,scope:x.c_scope,shifts:x.j_shifts||[],deviceOvertime:x.j_device_overtime||x.deviceOvertime||[],hours:Number(x.n_hours)||0,overnight:x.b_overnight,active:x.b_active,effective:String(x.d_effective_date||'')}));
      const runtimeCalendar=window.BZWorkshopCalendar;
      runtimeCalendar.setTemplates(templateRows);
      for (const [shop,dates] of Object.entries(exceptions)) {
        for (const date of Object.keys(dates)) runtimeCalendar.clearDateRule(shop,date);
      }
      if(result.workshops?.length)workshops=result.workshops;
      if(!workshops.includes(state.workshop)){state.workshop=workshops[0];state.selected.clear();}
      const workshopFilter=$('calendarWorkshopFilter');
      workshopFilter.innerHTML=workshops.map(w=>`<option ${w===state.workshop?'selected':''}>${escapeHtml(w)}</option>`).join('');
      const next={};
      (result?.items||[]).forEach(row=>{
        const shop=canonicalWorkshop(row.c_workshop_code); if(!workshops.includes(shop))return;
        next[shop] ||= {};
        const date=String(row.d_calendar_date).slice(0,10),rawPeriods=Array.isArray(row.j_work_periods)?row.j_work_periods:[],ex=row.j_exception_data||{};
        const blocked=row.b_working_day===false||['stop','holiday'].includes(ex.type);
        const placeholder=rawPeriods.length===1&&String(rawPeriods[0].start||'')==='00:00'&&String(rawPeriods[0].end||'')==='23:59'&&ex.type!=='special';
        const current=next[shop][date];
        // 同一日期存在历史联试记录时，优先保留真实班次；00:00—23:59 只是无班次占位值。
        if(current&&!current.placeholder)return;
        let periods=rawPeriods;
        const template=runtimeCalendar.templateFor(shop,date);
        const inherited=!blocked && template && (placeholder || ex.type==='normal' || (ex.simulated && ex.type!=='special'));
        if(inherited) periods=template.shifts;
        else if(placeholder || blocked) periods=[];
        const type=blocked?(ex.type==='stop'?'stop':'holiday'):(ex.type||'normal');
        const label=inherited?template.name:ex.label||(ex.simulated?'模拟日历 · 待现场确认':'后端日历');
        next[shop][date]={type,label,shifts:periods.map(p=>`${p.name||'班次'} ${p.start||''}—${p.end||''}`),remark:inherited?`${template.scope} · ${template.name}`:ex.remark||ex.assumption||'',placeholder:placeholder&&!template?.shifts?.length};
        const first=periods[0],last=periods[periods.length-1];
        runtimeCalendar.setDateRule(shop,date,{
          start:first?.start||'00:00',end:last?.end==='00:00'?'24:00':last?.end||'00:00',
          type,label,available:!blocked&&periods.length>0,periods
        });
      });
      exceptions=next;
      const names=Object.keys(next); if(names.length&&!state.workshop)state.workshop=names[0];
      shiftTemplates=templateRows;
      shutdownPlans=(templates?.shutdownPlans||[]).map(x=>({...x,id:x.c_shutdown_id,workshop:x.c_workshop_code,start:factoryTime(x.d_start_time),end:factoryTime(x.d_end_time),shifts:x.c_shift_scope,reason:x.c_reason,status:x.c_status,affected:x.impacts.length,impacts:x.impacts}));
      await refreshAuditLogs(); renderCurrent(); window.dispatchEvent(new CustomEvent('bz:calendar-runtime-updated'));
    } catch(error){showToast(error.message||'车间日历加载失败');}
  }
  renderCurrent();
  window.addEventListener('bz:login-success',loadBackendCalendar);
  window.addEventListener('bz:backend-refresh',loadBackendCalendar);
  if(window.localStorage.getItem('bz.accessToken')) loadBackendCalendar();
  async function openWorkshop(code,date){
    if(code && !workshops.includes(code))await loadBackendCalendar();
    if(!$('calendar')?.classList.contains('show'))return false;
    if(code && !workshops.includes(code))throw new Error('未找到该车间日历，请重新校验');
    if(code){state.workshop=code;state.selected.clear();$('calendarWorkshopFilter').value=code;}
    if(date){
      const day=new Date(date);
      if(Number.isFinite(day.getTime())){
        const key=[day.getFullYear(),String(day.getMonth()+1).padStart(2,'0'),String(day.getDate()).padStart(2,'0')].join('-');
        state.month=new Date(day.getFullYear(),day.getMonth(),1);state.selected=new Set([key]);
      }
    }
    setPanel('calendar');
    return true;
  }
  window.BZCalendarPage=Object.freeze({setPanel,openWorkshop,render:renderCurrent,applyAdjustmentOvertime,syncAdjustmentCalendarFromRuntime,addAdjustmentCalendarLog});
})();
