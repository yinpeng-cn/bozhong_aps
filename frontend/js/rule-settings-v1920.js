(()=>{
  const $=(s,r=document)=>r.querySelector(s), $$=(s,r=document)=>[...r.querySelectorAll(s)];
  const pageNames={sort:'排序与少换模',window:'排程时间窗',rolling:'滚动排产',capacity:'设备与产能',manual:'人工调整',versions:'规则版本'};
  let currentRulePage='sort', dirty=false, versionNo=0, draftBase='', baseId='', publishing=false;
  const versionNotes={};
  function toast(msg){const t=$('#toast');if(!t)return;t.textContent=msg;t.classList.add('show');clearTimeout(window.__ruleToast);window.__ruleToast=setTimeout(()=>t.classList.remove('show'),2400)}
  function isRulesVisible(){return $('[data-settings-view="rules"]')?.classList.contains('show')}
  function setContext(){const c=$('#settingsContextText');if(!c||!isRulesVisible())return;const suffix=dirty?' · 有未发布修改':'';c.textContent=`当前排产参数版本：V${versionNo.toFixed(1)} · ${pageNames[currentRulePage]}${suffix}`;c.classList.toggle('rule-dirty',dirty)}
  function markDirty(msg){dirty=true;const d=$('#scheduleRuleDirty');if(d){d.textContent=`有 · 基于 ${draftBase}`;d.classList.add('rule-dirty')}setContext();if(msg)toast(msg)}
  function showRulePage(name){if(!pageNames[name])name='sort';currentRulePage=name;$$('[data-rule-page]').forEach(v=>v.classList.toggle('show',v.dataset.rulePage===name));$$('.settings-menu [data-rule-target]').forEach(b=>b.classList.toggle('on',b.dataset.ruleTarget===name));$$('.settings-menu [data-settings-target="promise"],.settings-menu [data-settings-target="interface"],.settings-menu [data-settings-target="audit"],.settings-menu [data-settings-target="permission"]').forEach(b=>b.classList.remove('on'));setContext();const save=$('#saveSettingsRule');if(save){save.style.display='';save.textContent='保存并发布排产参数'}}
  function openDrawer(title,html,primaryText,primaryHandler){const d=$('#drawer'),m=$('#mask'),body=$('#drawerBody'),ttl=$('#drawerTitle');if(!d||!m||!body||!ttl)return;ttl.textContent=title;body.innerHTML=html;m.classList.add('show');d.classList.add('show');const p=$('.drawer>footer .primary');if(p){if(primaryText){p.style.display='';p.textContent=primaryText;p.onclick=primaryHandler}else{p.style.display='none';p.onclick=null}}}
  function closeDrawer(){ $('#mask')?.classList.remove('show');$('#drawer')?.classList.remove('show') }
  function viewVersion(ver){const meta=versionNotes[ver]||{title:'后端规则版本',items:[]};openDrawer(`${ver} · 排程规则快照`,`<section class="detail"><h3>${meta.title}</h3><div class="rule-snapshot-list">${meta.items.map((x,i)=>`<p><small>规则 ${i+1}</small><b>${x}</b></p>`).join('')}</div></section><section class="detail"><h3>版本边界</h3><div style="display:block;padding:14px;line-height:1.7;color:#61718c">历史规则仅用于追溯，不会覆盖已经生成的排产结果。若需要重新使用历史规则，请“基于此版本恢复”为草稿，再保存并发布为新版本。</div></section>`) }
  function compareVersion(ver){const old=versionNotes[ver]||{items:[]};const current=versionNotes[`V${versionNo.toFixed(1)}`]||versionNotes[ver]||{items:[]};const list=(items)=>items.length?items.map((x,i)=>`<p><small>规则 ${i+1}</small><b>${x}</b></p>`).join(''):'<p>暂无后端规则快照字段</p>';openDrawer(`${ver} 与 V${versionNo.toFixed(1)} 对比`,`<section class="detail"><h3>数据库规则快照对比</h3><div class="rule-compare-grid"><article><h4>${ver}</h4><div class="rule-snapshot-list">${list(old.items)}</div></article><article><h4>V${versionNo.toFixed(1)} 当前</h4><div class="rule-snapshot-list">${list(current.items)}</div></article></div></section>`) }
  function restoreVersion(ver){openDrawer(`${ver} · 基于历史版本恢复`,`<section class="detail"><h3>恢复方式</h3><div style="display:block;padding:14px;line-height:1.75"><p>系统不会直接把当前生效版本回滚为 ${ver}。</p><p>确认后将以 <b>${ver}</b> 的规则快照创建一个新的未发布草稿；你可以继续调整，再通过“保存并发布规则”生成新的正式版本。</p><p class="redtext">已生成的历史排产计划不会被修改。</p></div></section>`,'以该版本生成草稿',()=>{draftBase=ver;markDirty();closeDrawer();showRulePage('sort');toast(`已基于 ${ver} 创建规则草稿，请检查后发布`)})}
  function bindVersionActions(){$$('[data-rule-action]').forEach(b=>{b.onclick=()=>{const tr=b.closest('[data-rule-version]'),ver=tr?.dataset.ruleVersion;if(!ver)return;if(b.dataset.ruleAction==='view')viewVersion(ver);if(b.dataset.ruleAction==='compare')compareVersion(ver);if(b.dataset.ruleAction==='restore')restoreVersion(ver)}})}
  async function publishRule(){
    if(publishing)return;
    if(!dirty){toast('当前没有待发布的参数修改');return}
    if(!baseId){toast('请等待生效规则加载完成');return}
    const gradeOrder=$('#ruleGradeOrder').value.toUpperCase().trim().split(/[\s,，→>]+/);
    if([...gradeOrder].sort().join('')!=='ABCS'||gradeOrder.length!==4){
      toast('客户优先顺序需要各包含一次 S、A、B、C');return;
    }
    publishing=true;
    try{
      await window.BZApi.request('/aps/rules',{method:'POST',body:JSON.stringify({
        baseVersionId:baseId,gradeOrder,automaticRolling:$('#rollingReplanEnabled').selectedIndex===0
      })});
      dirty=false;$('#scheduleRuleDirty').textContent='无';
      await loadRuleVersions();toast('规则已发布，新排程将使用 '+draftBase);
      window.dispatchEvent(new CustomEvent('bz:backend-refresh'));
    }catch(error){
      if(error.detail?.code==='RULE_BASE_CHANGED'){
        const dialog=document.createElement('dialog'),message=document.createElement('p');
        message.textContent='你编辑时生效规则已更新。本次输入已保留。';
        const inspect=document.createElement('button'),close=document.createElement('button');
        inspect.textContent='查看最新规则';close.textContent='返回草稿';close.onclick=()=>dialog.close();
        inspect.onclick=async()=>{
          try{
            const latest=(await window.BZApi.rules()).items.find(r=>r.c_rule_status==='published');
            if(!latest)throw new Error('未找到生效规则');
            const live=latest.j_rule_snapshot||{};
            message.textContent='生效版本 '+latest.c_rule_version_no+'。客户顺序 '+(live.gradeOrder||[]).join(' → ')+
              '，自动滚动'+(live.automaticRolling?'开启':'关闭')+'。本次草稿顺序 '+gradeOrder.join(' → ')+
              '，自动滚动'+($('#rollingReplanEnabled').selectedIndex===0?'开启':'关闭')+'。';
            inspect.textContent='以该版本为基准继续编辑';
            inspect.onclick=()=>{baseId=latest.c_rule_version_id;draftBase=latest.c_rule_version_no;markDirty();dialog.close()}
          }catch(error){message.textContent=error.message}
        };
        dialog.append(message,inspect,close);document.body.append(dialog);dialog.showModal();dialog.onclose=()=>dialog.remove()
      }else toast(error.message||'规则发布失败')
    }finally{publishing=false}
  }
  async function loadRuleVersions(){
    try{
      const result=await window.BZApi?.rules?.();const items=result?.items||[];const body=$('#scheduleRuleVersions');
      if(body)body.innerHTML=items.length?items.map(row=>{const ver=row.c_rule_version_no||row.c_rule_version_id;versionNotes[ver]={title:`后端规则快照 · ${ver}`,items:Object.entries(row.j_rule_snapshot||{}).map(([k,v])=>`${k}：${typeof v==='object'?JSON.stringify(v):v}`)};return `<tr data-rule-version="${ver}"><td><b>${ver}</b></td><td><span class="tag ${row.c_rule_status==='published'?'ok':'neutral'}">${row.c_rule_status==='published'?'当前生效':row.c_rule_status}</span></td><td>${row.d_published_time||row.d_create_time||'—'}</td><td>后端规则快照</td><td>${row.c_created_by||'—'}</td><td><button class="text-btn" data-rule-action="view">查看</button><button class="text-btn" data-rule-action="compare">对比</button></td></tr>`}).join(''):'<tr><td colspan="6" class="empty-row">暂无后端规则版本</td></tr>';
      const active=items.find(x=>x.c_rule_status==='published')||items[0];if(active){if(!dirty){
        baseId=active.c_rule_version_id;$('#ruleGradeOrder').value=(active.j_rule_snapshot?.gradeOrder||[]).join(' ');
        $('#rollingReplanEnabled').selectedIndex=active.j_rule_snapshot?.automaticRolling===false?1:0;
      }versionNo=parseFloat(String(active.c_rule_version_no||'0').replace(/^V/,''))||0;draftBase=active.c_rule_version_no||active.c_rule_version_id;const version=active.c_rule_version_no||active.c_rule_version_id||'后端加载中';const effective=active.d_published_time||active.d_create_time||'后端加载中';const publisher=active.c_created_by||'后端加载中';document.querySelector('#scheduleRuleVersion')?.replaceChildren(document.createTextNode(version));document.querySelector('#scheduleRuleEffective')?.replaceChildren(document.createTextNode(effective));document.querySelector('#scheduleRulePublisher')?.replaceChildren(document.createTextNode(publisher));document.querySelector('#promiseParamVersion')?.replaceChildren(document.createTextNode(version));document.querySelector('#promiseParamState')?.replaceChildren(document.createTextNode(`当前生效 · ${version}`));window.dispatchEvent(new CustomEvent('bz:rule-meta',{detail:{version,effective,publisher}}));}
      bindVersionActions();setContext();
    }catch(error){toast(error.message||'规则版本加载失败')}
  }
  function shortStart(v){if(!v)return '截止后下一可排时间';if(v.includes('报工截止'))return '截止后下一可排时间';if(v.includes('当前系统'))return '当前后下一可排时间';return '下一工作日首班'}
  function shortEffect(v){if(!v)return '校验通过直接生效';if(v.includes('自动成为'))return '校验通过直接生效';if(v.includes('待确认'))return '人工确认后生效';return '审批后生效'}
  function updateRollingParamSummary(){
    const cutoff=$('#reportCutoffTime')?.value||'', auto=$('#fixedReplanTime')?.value||'', start=shortStart($('#rollingStartMode')?.value), effect=shortEffect($('#rollingEffectMode')?.value);
    [['#rollingParamSummaryCutoff',cutoff],['#rollingParamSummaryTime',auto],['#rollingParamSummaryStart',start],['#rollingParamSummaryEffect',effect],['#rollingRuleCutoff',cutoff],['#rollingRuleAutoTime',auto],['#rollingRuleStart',start],['#rollingRuleEffect',effect]].forEach(([s,v])=>{const el=$(s);if(el)el.textContent=v});
  }
  $$('[data-rule-target]').forEach(b=>b.addEventListener('click',e=>{e.preventDefault();e.stopPropagation();const settingsBtn=$('[data-page="settings"]');settingsBtn?.click();const rulesView=$('[data-settings-view="rules"]');$$('[data-settings-view]').forEach(v=>v.classList.toggle('show',v===rulesView));$$('.settings-toolbar [data-settings-target]').forEach(x=>x.classList.toggle('blue',x.dataset.settingsTarget==='rules'));showRulePage(b.dataset.ruleTarget)}));
  for(const field of $$('[data-rule-field]')){
    if(field.id==='ruleGradeOrder'||field.id==='rollingReplanEnabled')continue;
    field.disabled=true;
    field.title='此项暂不支持在线配置';
  }
  $$('[data-rule-field]').forEach(el=>{const mark=()=>{markDirty();updateRollingParamSummary()};el.addEventListener('change',mark);el.addEventListener('input',mark)});
  $$('[data-settings-target="promise"],[data-settings-target="interface"],[data-settings-target="audit"],[data-settings-target="permission"]').forEach(b=>b.addEventListener('click',()=>$$('.settings-menu [data-rule-target]').forEach(x=>x.classList.remove('on'))));
  $$('.settings-toolbar [data-settings-target="rules"]').forEach(b=>b.addEventListener('click',()=>setTimeout(()=>showRulePage(currentRulePage),0)));
  const save=$('#saveSettingsRule');if(save)save.addEventListener('click',e=>{if(!isRulesVisible())return;e.preventDefault();e.stopImmediatePropagation();publishRule()},true);
  bindVersionActions();updateRollingParamSummary();showRulePage('sort');
  window.addEventListener('bz:login-success',loadRuleVersions);window.addEventListener('bz:backend-refresh',loadRuleVersions);if(window.localStorage.getItem('bz.accessToken'))loadRuleVersions();
})();
