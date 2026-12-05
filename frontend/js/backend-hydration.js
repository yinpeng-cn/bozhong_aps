/* 将后端正式版本、任务、风险和滚动数据灌入博众原型页面。 */
(function () {
  const api = () => window.BZApi;
  const accessToken = () => window.localStorage.getItem('bz.accessToken') || window.sessionStorage.getItem('bz.accessToken');
  const hasToken = () => !!accessToken();
  const esc = value => String(value ?? '—').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const fmt = value => value ? String(value).replace('T', ' ').slice(0, 16) : '—';
  const shortDateTime = value => {
    if (!value) return '—';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return value;
    return date.toLocaleString('zh-CN', {timeZone:'Asia/Shanghai', month:'numeric', day:'numeric',
      hour:'2-digit', minute:'2-digit', hourCycle:'h23'});
  };
  const riskReason = item => {
    const data = item?.j_impact_data || {};
    if (item?.c_reason_code === 'DUE_LATE' && (data.plannedEnd || data.dueTime)) {
      return `晚于客户交期（${shortDateTime(data.plannedEnd)} > ${shortDateTime(data.dueTime)}）`;
    }
    return data.reasonText || ({
      SCHEDULE_CONFLICT: '排程约束未满足',
    }[item?.c_reason_code] || item?.c_reason_code || '—');
  };
  const riskImpact = (item, full = false) => {
    const label = item?.c_process_name || item?.c_resource_id;
    if (label) return label;
    const process = String(item?.c_order_process_id || '');
    const task = String(item?.c_task_id || '');
    return [
      process ? (full ? `工序 ${process}` : `工序…${process.slice(-8)}`) : '',
      task ? (full ? `任务 ${task}` : `任务…${task.slice(-8)}`) : '',
    ].filter(Boolean).join(' / ') || (full ? '' : '—');
  };
  const riskRecommendation = item => {
    if (item?.c_reason_code === 'DUE_LATE') return riskRecommendationLines(item).join('；');
    const resource = item?.c_resource_id;
    const materialReady = String(item?.c_material_ready_status || '').toUpperCase();
    const resourceCheck = resource ? `校验${resource}能力/工装占用` : '校验设备能力/工装占用';
    const calendarCheck = '按车间班次重排';
    if (materialReady && !['READY', 'EXPECTED', '齐套', '已齐套'].includes(materialReady)) return `先处理缺料并完成齐套；${resourceCheck}；${calendarCheck}`;
    if (item?.c_reason_code === 'SCHEDULE_CONFLICT') return `${resourceCheck}；校验工序先后；${calendarCheck}`;
    if (item?.c_reason_code === 'MATERIAL_SHORTAGE') return `先处理缺料并完成齐套；${resourceCheck}；${calendarCheck}`;
    return item?.j_impact_data?.reasonText || '查看约束明细后调整排产';
  };
  const riskRecommendationLines = item => {
    const process = item?.c_process_name || '该工序';
    const resource = item?.c_resource_id;
    const materialReady = String(item?.c_material_ready_status || '').toUpperCase();
    if (item?.c_reason_code === 'DUE_LATE') {
      const outside = ['可委外', '必须委外'].includes(item.outsource_mode)
        ? '如需委外，可查看并确认该工序的委外任务'
        : '如需委外，先核对工艺的委外规则，再在订单中确认';
      const lines = ['可在车间日历设置加班', outside, '设置完成后重新排程'];
      if (materialReady && !['READY', 'EXPECTED', '齐套', '已齐套'].includes(materialReady)) lines.unshift('先核对物料齐套时间');
      return lines;
    }
    if (materialReady && !['READY', 'EXPECTED', '齐套', '已齐套'].includes(materialReady)) return ['物料：先处理缺料并完成齐套', `资源：${resource || '设备'}能力与工装占用校验`, '排程：按车间班次重新计算'];
    if (item?.c_reason_code === 'SCHEDULE_CONFLICT') return [`资源：${resource || '设备'}能力与工装占用校验`, `工艺：校验${process}前后工序`, '日历：按车间有效班次重排'];
    if (item?.c_reason_code === 'MATERIAL_SHORTAGE') return ['物料：先处理缺料并完成齐套', `资源：${resource || '设备'}能力与工装占用校验`, '排程：按车间班次重新计算'];
    return ['查看约束明细后调整排产'];
  };
  const riskRecommendationHtml = item => {
    const lines = riskRecommendationLines(item);
    const rows = [lines.slice(0, 2), lines.slice(2)].filter(row => row.length);
    return rows.map(row => esc(row.join('；'))).join('<br>');
  };
  const riskActionOptions = item => {
    const code=String(item?.c_reason_code||'').toUpperCase();
    const type=String(item?.c_risk_type||'');
    if (code==='DUE_LATE' || type.includes('交期')) {
      const options = [{type:'overtime',label:'设置加班'},{type:'device',label:'增加设备'}];
      if (item.c_process_code && ['可委外','必须委外'].includes(item.outsource_mode)) options.push({type:'outsource',label:'查看委外'});
      return options;
    }
    if (code==='MATERIAL_SHORTAGE' || type.includes('物料')) return [{type:'material',label:'催料跟踪'},{type:'material-release',label:'授权缺料排程'}];
    if (type.includes('报工')) return [{type:'report',label:'催报工'},{type:'rolling',label:'进入滚动计划'}];
    return [{type:'device',label:'增加设备'},{type:'sequence',label:'调整顺序'}];
  };
  const notify = message => window.toast?.(message);

  function renderRisk(items, version) {
    const body = document.querySelector('#risks');
    if (!body) return;
    const scoped = (items || []).filter(item => !version || item.c_schedule_version_id === version.c_schedule_version_id);
    window.BZBackendRiskSnapshot = {items: scoped, version};
    window.BZBackendRiskRenderer = () => renderRisk(scoped, version);
    const q=(document.querySelector('#riskSearch')?.value||'').trim().toLowerCase();
    const level=document.querySelector('#riskLevelFilter')?.value||'';
    const type=document.querySelector('#riskTypeFilter')?.value||'';
    const visible=scoped.filter(item=>(!level||item.c_risk_level===level)&&(!type||item.c_risk_type===type)&&(!q||[item.c_risk_type,item.c_order_id,item.c_order_process_id,item.c_reason_code,item.c_owner_id,JSON.stringify(item.j_impact_data||{})].join(' ').toLowerCase().includes(q)));
    const riskNav = document.querySelector('#riskNavCount');
    if (riskNav) riskNav.textContent = String(scoped.filter(item => item.c_risk_status === 'open').length);
    body.innerHTML = visible.length ? visible.map(item => `<tr data-risk-id="${esc(item.c_risk_id)}">
      <td><span class="tag ${item.c_risk_level === '高' ? 'danger' : 'warn'}">${esc(item.c_risk_level)}</span></td>
      <td>${esc(item.c_risk_type)}</td><td>${esc(item.c_order_id)}</td>
      <td ${item.c_process_name || item.c_resource_id ? `title="${esc([item.c_process_name, item.c_resource_id].filter(Boolean).join(' / '))}"` : `data-full-text="${esc(riskImpact(item, true))}"`}>${esc(riskImpact(item))}</td>
      <td>${esc(riskReason(item))}</td><td>${esc(shortDateTime(item.j_impact_data?.plannedEnd))}</td>
      <td class="risk-recommendation" title="${esc(riskRecommendation(item))}">${riskRecommendationHtml(item)}</td><td>${esc(item.c_owner_id || '待分派')}</td>
      <td>${esc(fmt(item.d_closed_time))}</td><td>${item.c_risk_status === 'closed' ? '已关闭' : item.c_risk_status === 'processing' ? '处理中' : '待确认'}</td>
      <td><div class="risk-backend-actions">${item.c_risk_status !== 'closed' ? riskActionOptions(item).map(action=>`<button class="op risk-backend-action" data-risk-id="${esc(item.c_risk_id)}" data-risk-action="${esc(action.type)}">${esc(action.label)}</button>`).join('') : ''}${['open','processing'].includes(item.c_risk_status) ? `<button class="text-btn bz-close-risk" data-risk-id="${esc(item.c_risk_id)}"${item.c_order_id?' title="后续排程不再重复提示此订单工序的同类风险"':''}>关闭</button>` : ''}</div></td>
    </tr>`).join('') : '<tr><td colspan="12" class="risk-empty">当前后端正式排产版本暂无风险数据</td></tr>';
    document.querySelector('#riskFilterCount')?.replaceChildren(document.createTextNode(`当前显示 ${visible.length} / ${scoped.length} 条`));
    document.querySelector('#riskVersionText')?.replaceChildren(document.createTextNode(version?.c_schedule_version_no || '—'));
    document.querySelector('#riskVersionScope')?.replaceChildren(document.createTextNode(`仅展示当前采纳版本 ${version?.c_schedule_version_no || '—'} 对应风险`));
    body.querySelectorAll('.bz-close-risk').forEach(button => button.addEventListener('click', async () => {
      button.disabled = true;
      try {
        const decision = await api().request(`/aps/risks/${encodeURIComponent(button.dataset.riskId)}/close`, {method: 'POST', body: '{}'});
        notify(decision.appliesToFutureSchedules ? '风险已关闭，后续排程不再重复提示' : '风险已关闭');
        await refresh();
      } catch (error) { notify(error.message || '关闭风险失败'); }
      finally { button.disabled = false; }
    }));
    body.querySelectorAll('.risk-backend-action').forEach(button => button.addEventListener('click', () => {
      const item=scoped.find(row=>String(row.c_risk_id)===String(button.dataset.riskId));
      if (item) window.BZRiskActions?.openBackend?.(item, {type:button.dataset.riskAction,label:button.textContent.trim()});
    }));
  }

  let auditItems=[];
  const actionMatch=(row,filter)=>{
    if(!filter)return true;
    const code=String(row.c_action_code||'').toLowerCase();
    if(filter==='publish')return code.includes('publish')||code.includes('adopt');
    if(filter==='adjust')return code.includes('adjust')||code.includes('rollback');
    if(filter==='lock')return code.includes('lock')||code.includes('unlock');
    if(filter==='push')return code.includes('push')||code.includes('dispatch');
    if(filter==='compensate')return code.includes('compensation')||code.includes('retry');
    if(filter==='permission')return code.includes('permission')||String(row.c_business_type||'').toLowerCase().includes('permission');
    return true;
  };
  function renderAudit(items=auditItems) {
    auditItems=Array.isArray(items)?items:auditItems;
    const body=document.querySelector('#auditRows'); if(!body)return;
    const module=document.querySelector('#auditModuleFilter')?.value||'';
    const action=document.querySelector('#auditActionFilter')?.value||'';
    const keyword=(document.querySelector('#auditSearch')?.value||'').trim().toLowerCase();
    const filtered=auditItems.filter(row=>{
      const type=String(row.c_business_type||'').toLowerCase();
      const text=[row.c_business_type,row.c_action_code,row.c_business_id,row.c_operator_id,JSON.stringify(row.j_after_data||{})].join(' ').toLowerCase();
      return (!module||type===module||type.includes(module))&&actionMatch(row,action)&&(!keyword||text.includes(keyword));
    });
    body.innerHTML=filtered.length?filtered.map(row=>`<tr><td>${esc(fmt(row.d_create_time))}</td><td>${esc(row.c_business_type||'—')}</td><td>${esc(row.c_action_code||'—')}</td><td>${esc(row.c_business_id||'—')}</td><td>${esc(JSON.stringify(row.j_after_data||{}))}</td><td>${esc(row.c_operator_id||'—')}</td><td><span class="tag ${row.c_result_status==='success'?'ok':'warn'}">${row.c_result_status==='success'?'成功':'失败'}</span></td></tr>`).join(''):'<tr><td colspan="7" class="empty-row">当前筛选条件下暂无审计记录</td></tr>';
  }
  ['#auditModuleFilter','#auditActionFilter','#auditSearch'].forEach(selector=>{
    const node=document.querySelector(selector); if(!node||node.dataset.auditBound)return;
    node.dataset.auditBound='1'; node.addEventListener(node.tagName==='INPUT'?'input':'change',()=>renderAudit());
  });

  // 权限页的矩阵由权限目录和角色授权数据驱动，页面只负责展示，不能再维护一份静态
  // 权限副本。接口在不同版本中可能使用 items/roles/matrix 或 data 字段，这里统一兼容。
  const defaultPermissionColumns = [
    {code:'SCHEDULE_RULE', label:'排产参数', group:'schedulerule'},
    {code:'PROMISE_RULE', label:'评估参数', group:'promiserule'},
    {code:'PLAN_ADOPT', label:'计划采纳/下发', group:'planadopt'},
    {code:'MANUAL_ADJUST', label:'人工调整/锁定', group:'manualadjust'},
    {code:'INTERFACE_COMPENSATE', label:'接口补偿', group:'interfacecompensate'},
    {code:'AUDIT_READ', label:'审计查看', group:'auditread'},
    {code:'PERMISSION_MANAGE', label:'权限管理', group:'permissionmanage'}
  ];
  const permissionList = (payload, keys=[]) => {
    if (Array.isArray(payload)) return payload;
    for (const key of ['items', ...keys, 'data']) {
      if (Array.isArray(payload?.[key])) return payload[key];
    }
    return [];
  };
  const permissionNorm = value => String(value ?? '').trim().toLowerCase().replace(/[^a-z0-9\u4e00-\u9fff]+/g, '');
  const permissionCode = item => item?.c_permission_code ?? item?.permission_code ?? item?.code ?? item?.id ?? '';
  const explicitPermissionCode = item => item?.c_permission_code ?? item?.permission_code ?? item?.permissionCode ?? item?.c_permission_id ?? item?.permission_id ?? '';
  const permissionLabel = item => item?.c_permission_name ?? item?.permission_name ?? item?.label ?? item?.name ?? permissionCode(item);
  const permissionRoleId = item => item?.c_role_id ?? item?.role_id ?? item?.roleId ?? item?.id ?? item?.c_role_code ?? item?.role_code ?? '';
  const permissionRoleCode = item => item?.c_role_code ?? item?.role_code ?? item?.roleCode ?? item?.code ?? permissionRoleId(item);
  const permissionRoleName = item => item?.c_role_name ?? item?.role_name ?? item?.roleName ?? item?.name ?? item?.c_role_code ?? item?.role_code ?? permissionRoleId(item);
  const permissionColumnMatches = (column, item) => {
    const code = permissionNorm(permissionCode(item));
    const label = permissionNorm(permissionLabel(item));
    const expected = column.group || permissionNorm(column.code);
    const aliases = {
      schedulerule: ['排产参数','排产规则','scheduling'],
      promiserule: ['评估参数','承诺评估','promise'],
      planadopt: ['计划采纳','计划下发','采纳下发','采纳计划','下发计划','生产计划池','排程版本','执行排程','orderpool','scheduleversion','adopt','dispatch'],
      manualadjust: ['人工调整','人工锁定','调整锁定','任务调整','锁定','taskadjust','orderlock','manual'],
      interfacecompensate: ['接口补偿','接口日志','补偿','compensation'],
      auditread: ['审计查看','审计','audit'],
      permissionmanage: ['权限管理','权限维护','permission']
    }[expected] || [];
    return code === expected || label === expected || aliases.some(alias => code.includes(permissionNorm(alias)) || label.includes(permissionNorm(alias)));
  };
  const permissionColumns = catalog => {
    const source = permissionList(catalog, ['permissions','catalog','columns'])
      .filter(item => window.promiseUI?.run || !/^(evaluation_|promise_rule$)/i.test(permissionCode(item)));
    const columns = defaultPermissionColumns.filter(column => window.promiseUI?.run || column.group !== 'promiserule').map(defaultColumn => {
      const matches = source.filter(item => permissionColumnMatches(defaultColumn, item));
      const found = matches[0];
      return found ? {...defaultColumn, code: permissionCode(found) || defaultColumn.code, label: defaultColumn.label, codes: matches.map(permissionCode).filter(Boolean)} : {...defaultColumn, codes:[defaultColumn.code]};
    });
    // 目录若新增了矩阵权限，自动追加到表头，避免新权限只存在于数据库而不可见。
    source.forEach(item => {
      if (!permissionCode(item) || columns.some(column => permissionColumnMatches(column, item))) return;
      columns.push({code: permissionCode(item), label: permissionLabel(item), group: permissionNorm(permissionCode(item)), codes:[permissionCode(item)]});
    });
    return columns;
  };
  const permissionMatrixItems = payload => {
    if (Array.isArray(payload)) return payload;
    if (Array.isArray(payload?.matrix)) return payload.matrix;
    if (Array.isArray(payload?.rows)) return payload.rows;
    if (payload?.matrix && typeof payload.matrix === 'object') {
      return Object.entries(payload.matrix).map(([role, permissions]) => ({role_name: role, permissions}));
    }
    return permissionList(payload, ['permissions']);
  };
  const permissionMapFor = row => {
    const nested = row?.permissions ?? row?.permission_map ?? row?.permissionMap ?? row?.j_permissions ?? row?.j_permission_map;
    if (Array.isArray(nested)) {
      return nested.reduce((map, item) => {
        const code = permissionCode(item);
        if (code) map[code] = {action:item?.action ?? item?.permission_action ?? item?.c_permission_action ?? item?.value ?? item?.status, scope:item?.scope ?? item?.data_scope ?? item?.c_scope_type};
        return map;
      }, {});
    }
    if (nested && typeof nested === 'object') return nested;
    return row || {};
  };
  const permissionMatrixRows = (matrixPayload, rolesPayload) => {
    const raw = permissionMatrixItems(matrixPayload);
    const rows = raw.some(row => explicitPermissionCode(row)) ? (() => {
      // 兼容矩阵接口返回一行一权限的扁平结构。
      const grouped = new Map();
      raw.forEach(item => {
        const key = String(permissionRoleId(item) || permissionRoleName(item));
        if (!grouped.has(key)) grouped.set(key, {...item, permissions:{}});
        const row = grouped.get(key);
        row.permissions[explicitPermissionCode(item)] = {
          action:item?.action ?? item?.permission_action ?? item?.c_permission_action ?? item?.value ?? item?.status,
          scope:item?.scope ?? item?.data_scope ?? item?.c_scope_type
        };
      });
      return [...grouped.values()];
    })() : raw;
    if (rows.length) return rows;
    return permissionList(rolesPayload, ['roles']).filter(role => role?.permissions || role?.permission_map || role?.j_permissions);
  };
  const permissionValue = (row, column) => {
    const map = permissionMapFor(row);
    const keys = Object.keys(map || {});
    const columnCodes = [column.code, ...(column.codes || [])].filter(Boolean).map(permissionNorm);
    const matchingKeys = keys.filter(candidate => columnCodes.includes(permissionNorm(candidate)) || permissionColumnMatches(column, {code:candidate, name:candidate}));
    const actionRank = value => {
      const action = permissionNorm(typeof value === 'object' ? value?.action ?? value?.permission_action ?? value?.value : value);
      if (action.includes('write') || action.includes('manage') || action.includes('admin') || action.includes('allow') || action.includes('true')) return 3;
      if (action.includes('read') || action.includes('view')) return 1;
      return 2;
    };
    const key = matchingKeys.sort((left, right) => actionRank(map[right]) - actionRank(map[left]))[0];
    let value = key == null ? undefined : map[key];
    if (value === undefined) {
      const directKey = keys.find(candidate => permissionNorm(candidate) === permissionNorm(column.label));
      value = directKey == null ? undefined : map[directKey];
    }
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      const action = value.action ?? value.permission_action ?? value.value ?? value.status ?? value.c_permission_action;
      const scope = value.scope ?? value.data_scope ?? value.c_data_scope ?? value.c_scope_type;
      value = action == null ? value.label ?? value.name ?? scope : {action, scope};
    }
    if (Array.isArray(value)) value = value.map(item => typeof item === 'object' ? (item.action ?? item.value ?? item.label ?? '') : item).filter(Boolean).join('、');
    if (value === undefined || value === null || value === '') return '禁止';
    if (typeof value === 'boolean') return value ? '允许' : '禁止';
    const scope = typeof value === 'object' ? value.scope ?? value.data_scope ?? value.c_scope_type : '';
    const rawAction = typeof value === 'object' ? value.action ?? value.permission_action ?? value.value : value;
    const text = String(rawAction ?? '');
    const normalized = permissionNorm(text);
    const scopeLabels = {all:'全部',business:'业务范围',self:'本人业务',customer:'客户范围',workshop:'车间范围',interface:'接口范围'};
    const scopeText = scope ? (scopeLabels[permissionNorm(scope)] || String(scope)) : '';
    const scoped = label => scopeText ? `${label}（${scopeText}）` : label;
    if (['deny','none','disabled','false','禁止','无'].some(token => normalized === permissionNorm(token))) return '禁止';
    const keyNorm = permissionNorm(key || '');
    if (column.group === 'auditread' && scopeText) return scopeText;
    if (keyNorm.includes('taskadjustrequest') || keyNorm.includes('adjustrequest')) return scoped('申请调整');
    if (keyNorm.includes('evaluationuse')) return scoped('评估使用');
    if (['manage','admin','write','full','allow','enabled','true','允许'].some(token => normalized.includes(permissionNorm(token)))) {
      if (column.group === 'schedulerule') return scoped('管理');
      if (column.group === 'promiserule' && (keyNorm.includes('parammanage') || keyNorm.includes('rulemanage'))) return scoped('管理');
      return scoped('允许');
    }
    if (['read','view','查看'].some(token => normalized.includes(permissionNorm(token)))) return scoped('查看');
    if (['request','apply','申请'].some(token => normalized.includes(permissionNorm(token)))) return scoped('申请调整');
    return text;
  };
  function renderPermissionMatrix(catalogPayload, rolesPayload, matrixPayload) {
    const head = document.querySelector('#permissionMatrixHead');
    const body = document.querySelector('#permissionMatrixRows');
    if (!head || !body) return;
    const columns = permissionColumns(catalogPayload);
    const rows = permissionMatrixRows(matrixPayload, rolesPayload).sort((left, right) => {
      const order = {system_admin:0, planner:1, sales:2, production:3, interface_ops:4};
      const leftOrder = order[permissionRoleCode(left)] ?? 99;
      const rightOrder = order[permissionRoleCode(right)] ?? 99;
      return leftOrder - rightOrder || String(permissionRoleName(left)).localeCompare(String(permissionRoleName(right)), 'zh-CN');
    });
    head.innerHTML = '<th>角色</th>' + columns.map(column => `<th>${esc(column.label)}</th>`).join('');
    if (!rows.length) {
      body.innerHTML = `<tr><td colspan="${columns.length + 1}" class="empty-row">暂无后端权限矩阵数据</td></tr>`;
      document.querySelector('#permissionMatrixSource')?.replaceChildren(document.createTextNode('后端权限目录暂无角色授权数据'));
      return;
    }
    body.innerHTML = rows.map(row => `<tr><td><b>${esc(permissionRoleName(row))}</b></td>${columns.map(column => `<td>${esc(permissionValue(row, column))}</td>`).join('')}</tr>`).join('');
    document.querySelector('#permissionMatrixSource')?.replaceChildren(document.createTextNode(`后端权限目录 · ${rows.length} 个角色`));
  }

  // 生产计划池按目标页读取；排程等业务动作仍保留 page_size:100 的全量读取。
  const poolState = {page: 0, total: 0, overallTotal: 0, unlockedTotal: 0, lockedTotal: 0, stageCounts: {locked: 0, previewed: 0, scheduled: 0, dispatched: 0}, lockStatus: 'unlocked', stageStatus: '', materialGroup: '', search: '', pageSize: 20, loading: false, hasMore: true, resetToken: 0};
  const poolTotal = () => poolState.total;
  const poolTable = () => document.querySelector('#pool .tablebox');
  const poolTabs = ['', 'unlocked', 'locked'];
  const poolFirstPageTtl = 20000;
  const lockedFirstPageMaxAge = 60000;
  let poolFirstPages = new Map();

  function poolOrderQuery(page, pageSize, lockStatus, stageStatus = '', search = '', materialGroup = '') {
    return {page, page_size: pageSize, sort: 'urgent_due_desc', include_readiness: false,
      ...(lockStatus ? {lock_status: lockStatus} : {}),
      ...(lockStatus === 'locked' && stageStatus ? {stage_status: stageStatus} : {}),
      ...(lockStatus === 'locked' && materialGroup ? {material_group: materialGroup} : {}),
      ...(search ? {search, search_mode: 'order_no'} : {})};
  }

  function poolFirstPage(query, session) {
    const key = query.lock_status || '';
    const cached = poolFirstPages.get(key);
    const now = Date.now();
    const sameQuery = cached?.session === session && cached.pageSize === query.page_size;
    if (sameQuery && (cached.pending || now - cached.loadedAt < poolFirstPageTtl)) return cached;
    const cache = poolFirstPages;
    const entry = {session, pageSize: query.page_size};
    // Recheck a recently viewed locked page without delaying its display.
    if (key === 'locked' && sameQuery && now - cached.loadedAt < lockedFirstPageMaxAge) {
      entry.result = cached.result;
    }
    cache.set(key, entry);
    entry.pending = api().orders(query).then(result => {
      entry.result = result;
      entry.loadedAt = Date.now();
      return result;
    }).catch(error => {
      if (cache.get(key) === entry) cache.delete(key);
      throw error;
    }).finally(() => { entry.pending = null; });
    return entry;
  }

  function warmPoolTabs(activeTab, pageSize, session) {
    for (const tab of poolTabs) {
      if (tab === activeTab) continue;
      poolFirstPage(poolOrderQuery(1, pageSize, tab), session).pending?.catch(() => {});
    }
  }

  function setPoolLoading(loading) {
    if (poolState.loading === loading) return;
    poolState.loading = loading;
    const status = document.querySelector('#poolLoadStatus');
    if (status) status.hidden = !loading;
    const table = poolTable();
    if (!table) return;
    table.toggleAttribute('data-pool-loading', loading);
    table.setAttribute('aria-busy', String(loading));
    const rows = table.querySelector('#orders');
    if (rows) rows.inert = loading;
  }

  const erpSyncRequests = new Map();
  const sleep = ms => new Promise(resolve => window.setTimeout(resolve, ms));
  async function waitForErpSync(batchId, timeoutSeconds) {
    const deadline = Date.now() + ((Number(timeoutSeconds) || 1260) + 45) * 1000;
    const path = `/integration/erp/sync-status?batch_id=${encodeURIComponent(batchId)}`;
    while (Date.now() < deadline) {
      const status = await api().request(path);
      if (status.batchId === batchId) {
        if (status.status === 'success') return status;
        if (status.status === 'failed' || status.status === 'partial' || status.status === 'timeout') {
          throw new Error(status.errorMessage || 'ERP 订单同步失败');
        }
      }
      await sleep(1200);
    }
    throw new Error('等待 ERP 订单同步结果超时，可再次点击同步查看该批次的状态');
  }
  async function syncErpForPool(scope='full') {
    if (erpSyncRequests.has(scope)) return erpSyncRequests.get(scope);
    const pending = (async () => {
      notify('正在从金蝶云星空刷新生产计划池…');
      const trigger = await api().triggerK3FullSync(scope);
      if (!trigger.batchId) throw new Error('ERP 全量同步未返回批次号');
      const status = await waitForErpSync(trigger.batchId, trigger.timeoutSeconds);
      notify(`生产计划池已同步：${Number(status.eligibleOrders ?? 0).toLocaleString()} 条可用订单`);
      return status;
    })().finally(() => erpSyncRequests.delete(scope));
    erpSyncRequests.set(scope,pending);
    return pending;
  }
  function showPoolPage(result, page, pageSize, {resetScroll = true} = {}) {
    const items = Array.isArray(result.items) ? result.items : [];
    poolState.page = page;
    poolState.pageSize = pageSize;
    poolState.total = Number(result.total ?? items.length) || 0;
    poolState.overallTotal = Number(result.overallTotal ?? poolState.total) || 0;
    poolState.unlockedTotal = Number(result.unlockedTotal ?? poolState.unlockedTotal) || 0;
    poolState.lockedTotal = Number(result.lockedTotal ?? poolState.lockedTotal) || 0;
    if (result.stageCounts) {
      poolState.stageCounts = {
        locked: Number(result.stageCounts.locked || 0),
        previewed: Number(result.stageCounts.previewed || 0),
        scheduled: Number(result.stageCounts.scheduled || 0),
        dispatched: Number(result.stageCounts.dispatched || 0)
      };
    }
    poolState.hasMore = page * pageSize < poolState.total;
    window.BZPrototypeState?.hydrateOrders?.(items, {page, pageSize});
    const table = poolTable();
    if (table && resetScroll) table.scrollTop = 0;
    window.dispatchEvent(new CustomEvent('bz:pool-visible-page', {detail: {page}}));
    const navNode = document.querySelector('#poolNavCount');
    if (navNode) navNode.textContent = String(poolState.unlockedTotal);
  }

  async function loadPoolPage(page = 1, pageSize = poolState.pageSize, prefetch = false) {
    const session = accessToken();
    if (!session) return;
    const token = ++poolState.resetToken;
    const isCurrent = () => token === poolState.resetToken && session === accessToken();
    const {lockStatus, stageStatus, search, materialGroup} = poolState;
    const query = poolOrderQuery(page, pageSize, lockStatus, stageStatus, search, materialGroup);
    const firstPage = page === 1 && !stageStatus && !search && !materialGroup;
    const warmTabs = prefetch && firstPage && document.querySelector('#pool.show');
    try {
      const entry = firstPage ? poolFirstPage(query, session) : null;
      const cached = entry?.result;
      const pending = entry ? entry.pending : api().orders(query);
      setPoolLoading(!cached);
      if (warmTabs && lockStatus !== 'locked') {
        // Start the small locked request alongside the active tab. An early
        // click can share it even when the larger active tab is still loading.
        poolFirstPage(poolOrderQuery(1, pageSize, 'locked'), session).pending?.catch(() => {});
      }
      if (cached) {
        showPoolPage(cached, page, pageSize);
        pending?.then(result => {
          if (isCurrent() && JSON.stringify(result) !== JSON.stringify(cached)) {
            showPoolPage(result, page, pageSize, {resetScroll: false});
          }
        }).catch(() => {});
        if (warmTabs) warmPoolTabs(lockStatus, pageSize, session);
        return cached;
      }
      const result = await pending;
      if (!isCurrent()) return;
      setPoolLoading(false);
      showPoolPage(result, page, pageSize);
      if (warmTabs) warmPoolTabs(lockStatus, pageSize, session);
      return result;
    } catch (error) {
      if (isCurrent()) {
        poolState.total = 0;
        poolState.hasMore = false;
        window.BZPrototypeState?.hydrateOrders?.([], {page: 1, pageSize});
        throw error;
      }
    } finally {
      if (token === poolState.resetToken) setPoolLoading(false);
    }
  }
  async function resetPoolOrders(lockStatus = poolState.lockStatus) {
    poolFirstPages = new Map();
    poolState.lockStatus = lockStatus || '';
    if (poolState.lockStatus !== 'locked') poolState.stageStatus = poolState.materialGroup = '';
    return loadPoolPage(1, poolState.pageSize, true);
  }
  async function setPoolLockStatus(status = '', search = poolState.search, materialGroup = '') {
    poolState.lockStatus = status;
    poolState.stageStatus = '';
    poolState.materialGroup = status === 'locked' ? materialGroup : '';
    poolState.search = String(search || '').trim();
    return loadPoolPage(1);
  }
  async function setPoolStageStatus(stageStatus = '') {
    poolState.stageStatus = poolState.lockStatus === 'locked' ? String(stageStatus || '') : '';
    return loadPoolPage(1);
  }
  async function setPoolMaterialGroup(group = '') {
    poolState.materialGroup = poolState.lockStatus === 'locked' ? group : '';
    return loadPoolPage(1);
  }
  async function setPoolSearch(search = '') {
    const next = String(search || '').trim();
    if (next === poolState.search) return;
    poolState.search = next;
    return loadPoolPage(1);
  }
  async function setPoolPageSize(size) {
    const next = Number(size);
    if (![10, 20, 30, 50].includes(next)) return;
    return loadPoolPage(1, next, true);
  }
  async function goToPoolPage(page) {
    const totalPages = Math.max(1, Math.ceil(poolState.total / poolState.pageSize));
    const target = Math.max(1, Math.min(totalPages, Math.trunc(Number(page)) || 1));
    try { return await loadPoolPage(target); }
    catch (error) { notify(error.message || '生产订单加载失败'); }
  }
  // 页码是唯一导航入口，滚动只移动当前页，不追加下一页的数据。
  window.BZPoolLoader = {total: poolTotal, overallTotal: () => poolState.overallTotal, unlockedTotal: () => poolState.unlockedTotal, lockedTotal: () => poolState.lockedTotal, stageCounts: () => ({...poolState.stageCounts}), loadMore: () => goToPoolPage(poolState.page + 1), reset: resetPoolOrders, setSearch: setPoolSearch, setPageSize: setPoolPageSize, setStageStatus: setPoolStageStatus, setMaterialGroup: setPoolMaterialGroup, setLockStatus: setPoolLockStatus, goToPage: goToPoolPage, state: poolState};

  async function refreshAutomationSchedule() {
    const schedule = await api().request('/aps/rolling-automation');
    const syncTimes = schedule.mesSyncTimes.join(' / ');
    const fields = {
      reportCutoffTime: schedule.reportCutoff,
      fixedReplanTime: schedule.rollingTime,
      mesAutoSyncTimes: syncTimes,
    };
    for (const [id, value] of Object.entries(fields)) {
      const field = document.getElementById(id);
      if (field) field.value = value;
    }
    const labels = {
      rollingParamSummaryCutoff: schedule.reportCutoff,
      rollingParamSummaryTime: schedule.rollingTime,
      rollingNextReplan: schedule.enabled===false?'自动滚动已停用':`自动滚动：${schedule.rollingTime}`,
      rollingReportCutoff: `报工截止：${schedule.reportCutoff}`,
      rollingMesSyncTimes: `MES 同步：${syncTimes}`,
    };
    for (const [id, value] of Object.entries(labels)) {
      const label = document.getElementById(id);
      if (label) label.textContent = value;
    }
  }

  function optionalRead(promise) {
    return promise.catch(error => {
      if (error.status !== 403 && error.status !== 401) console.warn('[APS] workspace data refresh failed', error);
      return {};
    });
  }

  function resultResources(resources, tasks) {
    const byId = new Map(resources.map(row => [row.c_resource_id, row]));
    for (const task of tasks) {
      if (!task.c_resource_id || byId.has(task.c_resource_id)) continue;
      byId.set(task.c_resource_id, {
        c_resource_id: task.c_resource_id,
        c_resource_code: task.c_resource_code,
        c_resource_name: task.c_resource_name,
        c_workshop_code: task.c_workshop_code,
        b_enabled: task.resource_enabled
      });
    }
    return [...byId.values()];
  }

  async function refreshSchedule(versionsLoad, resourceLoad, isCurrent, activateCurrent) {
    try {
      const versions = await versionsLoad;
      if (!isCurrent()) return;
      const formal = versions.items.find(item => item.c_schedule_status === 'formal');
      const candidate = formal ? null : versions.items.find(item =>
        item.c_schedule_status === 'candidate' && Number(item.n_task_count || 0) > 0
      );
      const version = formal || candidate || null;
      const taskLoad = version
        ? api().request(`/aps/schedule-versions/${encodeURIComponent(version.c_schedule_version_id)}/tasks?include_elapsed=true`)
        : Promise.resolve({items: []});
      const [taskResult, resourceResult] = await Promise.all([taskLoad, resourceLoad]);
      if (!isCurrent()) return;

      const tasks = taskResult.items || [];
      const resources = resultResources(resourceResult.items || [], tasks);
      const resultPage = window.BZResultData;
      const detail = {version, tasks, resources, actualItems: [], risks: []};
      if (candidate) {
        detail.viewMode = 'preview';
        detail.orders = Array.isArray(candidate.j_input_summary?.orders) ? candidate.j_input_summary.orders : [];
        resultPage?.loadBackendSnapshot(tasks, candidate, resources, detail.orders);
      } else {
        resultPage?.hydrateBackendTasks(tasks, formal, undefined, resources, {
          activateCurrent, deferActuals: Boolean(formal), elapsedSegments: taskResult.elapsedSegments || []
        });
      }
      window.dispatchEvent(new CustomEvent('bz:schedule-tasks-refreshed', {
        detail: {version: formal || null, tasks: formal ? tasks : []}
      }));

      if (!formal) {
        renderRisk([], null);
        return detail;
      }

      const versionId = formal.c_schedule_version_id;
      await Promise.all([
        optionalRead(api().risks()).then(result => {
          if (!isCurrent()) return;
          detail.risks = (result.items || []).filter(item => item.c_schedule_version_id === versionId);
          renderRisk(detail.risks, formal);
        }),
        optionalRead(api().rollingComparison(versionId)).then(result => {
          if (!isCurrent()) return;
          detail.actualItems = result.items || [];
          resultPage?.hydrateBackendActuals(versionId, detail.actualItems);
        })
      ]);
      return detail;
    } catch (error) {
      if (!isCurrent()) return;
      window.BZResultData?.showLoadError();
      if (error.status !== 403 && error.status !== 401) notify(error.message || '排产结果加载失败');
    }
  }

  let scheduleRequest;
  function loadSchedule(resourceLoad, options = {}) {
    const token = accessToken();
    const activateCurrent = Boolean(options.activateCurrent ||
      (scheduleRequest?.token === token && scheduleRequest.activateCurrent));
    const request = scheduleRequest = {token, activateCurrent};
    const isCurrent = () => request === scheduleRequest && token === accessToken();
    return refreshSchedule(api().versions(), resourceLoad, isCurrent, activateCurrent).finally(() => {
      if (request === scheduleRequest) scheduleRequest = undefined;
    });
  }

  let refreshId = 0;
  async function refresh(options = {}) {
    const token = accessToken();
    if (!token || !api()) return;
    const id = ++refreshId;
    const isCurrent = () => id === refreshId && token === accessToken();
    const resourceLoad = optionalRead(api().request('/aps/resources'));
    const scheduleLoad = loadSchedule(resourceLoad, options);
    const poolLoad = resetPoolOrders(poolState.lockStatus).catch(error => notify(error.message || '生产订单加载失败'));
    refreshAutomationSchedule().catch(() => {});
    try {
      window.BZProcessModel?.refresh(resourceLoad);
      if (options.syncErp && document.querySelector('#pool.show')) {
        syncErpForPool('orders')
          .then(() => document.querySelector('#pool.show') ? resetPoolOrders(poolState.lockStatus) : null)
          .catch(error => notify(error.message || 'ERP 订单同步失败，将显示上次已保存的计划池数据'));
      }
      if (!document.querySelector('#risk.show')) await poolLoad;
      if (!isCurrent()) return;
      const evaluationPromise = window.promiseUI?.run ? api().evaluations() : Promise.resolve({items: []});
      const permissionDetailPromise = Promise.allSettled([
        typeof api().permissionCatalog === 'function' ? api().permissionCatalog() : Promise.resolve({}),
        typeof api().roles === 'function' ? api().roles({include_permissions:'true'}) : Promise.resolve({}),
        typeof api().users === 'function' ? api().users() : Promise.resolve({}),
        typeof api().permissionMatrix === 'function' ? api().permissionMatrix() : Promise.resolve({})
      ]);
      const [evaluationResult, customerResult, resourceResult, auditResult, permissionResult, ruleResult] =
        await Promise.all([evaluationPromise, api().request('/aps/customers?grade_settings=true'), resourceLoad,
          api().request('/aps/audit'), api().permissionSummary(), api().rules()].map(optionalRead));
      if (!isCurrent()) return;
      window.BZPrototypeState?.hydrateEvaluations?.(evaluationResult.items || []);
      ['#promiseTotal','#promiseNavCount'].forEach(id=>{const n=document.querySelector(id);if(n)n.textContent=String((evaluationResult.items||[]).length)});
      window.BZPrototypeState?.hydrateMaster?.({customers:customerResult.items || [], resources:resourceResult.items || []});
      window.BZCustomerGrade?.hydrate?.(customerResult);
      renderAudit(auditResult.items || []);
      const activeRule=(ruleResult.items||[]).find(item=>item.c_rule_status==='published')||(ruleResult.items||[])[0];
      const ruleVersion=activeRule?.c_rule_version_no||activeRule?.c_rule_version_id||'—';
      document.querySelector('#promiseBaselineSummary')?.replaceChildren(document.createTextNode(`评估基线：后端订单/工艺/物料数据 · 可承诺规则 ${ruleVersion}`));
      document.querySelector('#scheduleRuleVersion')?.replaceChildren(document.createTextNode(ruleVersion));
      document.querySelector('#scheduleRuleEffective')?.replaceChildren(document.createTextNode(activeRule?.d_published_time||activeRule?.d_create_time||'—'));
      document.querySelector('#scheduleRulePublisher')?.replaceChildren(document.createTextNode(activeRule?.c_created_by||'—'));
      document.querySelector('#scheduleRuleState')?.replaceChildren(document.createTextNode(`当前生效 · ${ruleVersion}`));
      document.querySelector('#promiseParamVersion')?.replaceChildren(document.createTextNode(ruleVersion));
      document.querySelector('#promiseParamEffective')?.replaceChildren(document.createTextNode(activeRule?.d_published_time||activeRule?.d_create_time||'—'));
      document.querySelector('#promiseParamState')?.replaceChildren(document.createTextNode(`当前生效 · ${ruleVersion}`));
      window.dispatchEvent(new CustomEvent('bz:rule-meta',{detail:{version:ruleVersion,effective:activeRule?.d_published_time||activeRule?.d_create_time||'—',publisher:activeRule?.c_created_by||'—'}}));
      const permissionText=(id,value)=>document.querySelector(id)?.replaceChildren(document.createTextNode(value == null || value === '' ? '—' : String(value)));
      permissionText('#permissionRoleCount', permissionResult?.roleCount);
      permissionText('#permissionUserCount', permissionResult?.userCount);
      permissionText('#permissionRiskCount', permissionResult?.highRiskPermissionCount ?? '—');
      permissionText('#permissionLastChange', permissionResult?.lastPermissionChange ? fmt(permissionResult.lastPermissionChange) : '暂无');
      // 权限目录不阻塞业务首屏；后端返回后再替换矩阵。这样即使目录查询慢，计划池和排产结果仍可先展示。
      permissionDetailPromise.then(permissionDetails => {
        if (!isCurrent()) return;
        const permissionCatalogResult = permissionDetails?.[0]?.status === 'fulfilled' ? permissionDetails[0].value : {};
        const permissionRolesResult = permissionDetails?.[1]?.status === 'fulfilled' ? permissionDetails[1].value : {};
        const permissionUsersResult = permissionDetails?.[2]?.status === 'fulfilled' ? permissionDetails[2].value : {};
        const permissionMatrixResult = permissionDetails?.[3]?.status === 'fulfilled' ? permissionDetails[3].value : {};
        renderPermissionMatrix(permissionCatalogResult, permissionRolesResult, permissionMatrixResult);
        const roleItems = permissionList(permissionRolesResult, ['roles']);
        const userItems = permissionList(permissionUsersResult, ['users']);
        if (permissionResult?.roleCount == null) permissionText('#permissionRoleCount', roleItems.length);
        if (permissionResult?.userCount == null) permissionText('#permissionUserCount', userItems.length);
      });
      const schedule = await scheduleLoad;
      if (!isCurrent()) return;
      window.dispatchEvent(new CustomEvent('bz:backend-data-refreshed', {
        detail: {...schedule, evaluations: evaluationResult.items || []}
      }));
    } catch (error) {
      if (!isCurrent()) return;
      window.BZPrototypeState?.hydrateEvaluations?.([]);
      window.BZPrototypeState?.hydrateMaster?.({customers:[], resources:[]});
      ['#promiseTotal','#promiseNavCount'].forEach(id=>document.querySelector(id)?.replaceChildren(document.createTextNode('0')));
      notify(error.message || '后端数据加载失败');
    }
  }

  window.BZBackendHydration = {refresh, syncErp: syncErpForPool};
  // 页面登录、刷新和切页只读取 APS 当前快照。ERP 全量/增量同步由
  // Node-RED 定时任务负责；需要立即刷新时通过“同步 ERP 订单”按钮显式触发。
  window.addEventListener('bz:order-state-changed', () => { poolFirstPages = new Map(); });
  window.addEventListener('bz:customer-grade-saved', () => { poolFirstPages = new Map(); });
  window.addEventListener('bz:auth-expired', () => { poolFirstPages = new Map(); });
  window.addEventListener('bz:login-success', () => refresh());
  window.addEventListener('bz:backend-refresh', event => refresh(event.detail || {}));
  window.addEventListener('bz:page-shown', event => {
    if (event.detail?.page === 'pool' && !poolState.loading) {
      loadPoolPage(1, poolState.pageSize, true).catch(error => notify(error.message || '生产订单加载失败'));
    }
    if (event.detail?.page === 'result' && document.querySelector('#result')?.dataset.resultMode === 'current'
        && hasToken() && api() && !scheduleRequest) {
      loadSchedule(optionalRead(api().request('/aps/resources')));
    }
  });
  if (hasToken()) window.setTimeout(() => refresh(), 0);
})();
