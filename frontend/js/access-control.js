/* 前端权限状态只用于界面导航和操作提示；业务接口仍以服务端 ACL 校验为准。 */
(function () {
  const roleDefaults = {
    system_admin: ['*'],
    planner: ['ORDER_POOL', 'ORDER_POOL_VIEW', 'SCHEDULE_PARAM_VIEW', 'EVALUATION_VIEW', 'SCHEDULE_RUN', 'SCHEDULE_ADOPT', 'SCHEDULE_VERSION_VIEW', 'MES_PUSH', 'TASK_ADJUST', 'ORDER_LOCK', 'RULE_PUBLISH', 'MASTER_DATA_WRITE', 'AUDIT', 'OUTSOURCE_MANAGE'],
    sales: ['ORDER_POOL', 'ORDER_POOL_VIEW', 'EVALUATION_VIEW', 'EVALUATION_USE', 'AUDIT'],
    production: ['ORDER_POOL', 'ORDER_POOL_VIEW', 'SCHEDULE_PARAM_VIEW', 'EVALUATION_VIEW', 'SCHEDULE_VERSION_VIEW', 'TASK_ADJUST_REQUEST', 'AUDIT'],
    interface_ops: ['MES_COMPENSATION_VIEW', 'MES_COMPENSATION_RETRY', 'INTERFACE_LOG_VIEW', 'AUDIT']
  };
  const roleNames = {
    system_admin: '系统管理员', planner: '计划管理员', sales: '业务/销售',
    production: '生产管理', interface_ops: '接口运维', readonly: '只读用户'
  };
  const pagePermissions = {
    promise: 'EVALUATION_VIEW', pool: 'ORDER_POOL_VIEW', engine: 'SCHEDULE_RUN',
    result: 'SCHEDULE_VERSION_VIEW', rolling: 'SCHEDULE_VERSION_VIEW', risk: 'AUDIT',
    process: 'MASTER_DATA_WRITE', device: 'MASTER_DATA_WRITE', tooling: 'MASTER_DATA_WRITE',
    calendar: 'MASTER_DATA_WRITE'
  };
  const buttonPermissions = {
    '#batchEvaluate': {code:'EVALUATION_USE', action:'write'}, '#poolEdit': {code:'ORDER_LOCK', action:'write'}, '#poolSaveEdit': {code:'ORDER_LOCK', action:'write'},
    '#poolLockSelected, #poolUnlockSelected, #poolForceMaterial': {code:'ORDER_LOCK', action:'write'},
    '#poolOperationLog': 'AUDIT', '#pushMesBtn': {code:'MES_PUSH', action:'write'}, '.mes-push-entry': {code:'MES_PUSH', action:'write'}, '#exportResultBtn': 'SCHEDULE_VERSION_VIEW', '#exportRiskBtn': 'AUDIT',
    '#run': {code:'SCHEDULE_RUN', action:'write'}, '#engineEdit': {code:'ORDER_LOCK', action:'write'}, '#engineSaveEdit': {code:'ORDER_LOCK', action:'write'},
    '#buildRollingBtn': {code:'SCHEDULE_RUN', action:'write'}, '#saveSettingsRule': {code:'RULE_PUBLISH', action:'write'}, '#savePriority': {code:'MASTER_DATA_WRITE', action:'write'},
    '#sync': {code:'MASTER_DATA_WRITE', action:'write'}, '#syncCustomers': {code:'MASTER_DATA_WRITE', action:'write'}, '#refreshDeviceBtn': {code:'MASTER_DATA_WRITE', action:'read'}, '#syncCalendarBtn': {code:'MASTER_DATA_WRITE', action:'write'},
    '#syncToolingBtn': {code:'MASTER_DATA_WRITE', action:'write'}, '#addToolingBtn': {code:'MASTER_DATA_WRITE', action:'write'}, '#manageToolCategoryBtn': {code:'MASTER_DATA_WRITE', action:'write'},
    '#batchToolStatusBtn': {code:'MASTER_DATA_WRITE', action:'write'}, '#batchChangeoverBtn': {code:'MASTER_DATA_WRITE', action:'write'}, '#processEditConfig, #processManageSteps, .variant-bind-orders': {code:'MASTER_DATA_WRITE', action:'write'},
    '#processSaveConfig': {code:'MASTER_DATA_WRITE', action:'write'}, '#processAddToolRequirement': {code:'MASTER_DATA_WRITE', action:'write'},
    '#syncActualBtn': {code:'MES_PUSH', action:'write'}, '#viewMesReportsBtn': 'MES_PUSH'
  };
  const state = {ready: false, user: null, roles: [], permissions: {}, scopeBindings: []};
  let redirecting = false;
  const norm = value => String(value || '').trim().toLowerCase();
  const roleCode = role => String(role?.c_role_code || role?.role_code || role?.code || role || '').trim();
  const roleLabel = role => String(role?.c_role_name || role?.role_name || roleNames[roleCode(role)] || roleCode(role) || '只读用户');
  const escapeText = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
  const fallbackPermissions = roles => {
    const out = {};
    roles.forEach(code => (roleDefaults[code] || []).forEach(permission => { out[permission] = {actions: ['write'], scopes: ['business'], roles: [code]}; }));
    return out;
  };
  function can(code, action = 'read') {
    const wanted = String(code || '').trim();
    if (!wanted) return false;
    const permissions = state.permissions || {};
    const hasWildcard = permissions['*'] || state.roles.includes('system_admin');
    if (hasWildcard) return true;
    const value = permissions[wanted] || permissions[wanted.toUpperCase()] || permissions[wanted.toLowerCase()];
    if (!value) return false;
    const actions = Array.isArray(value) ? value : (value.actions || [value.action || value]);
    const values = actions.map(norm);
    return action === 'read' ? values.some(item => ['read', 'write', 'manage', 'admin', 'allow', 'full', 'true'].includes(item)) : values.some(item => ['write', 'manage', 'admin', 'allow', 'full', 'true'].includes(item));
  }
  function scopeText(bindings = state.scopeBindings) {
    const labels = {all: '全部授权范围', business: '全部业务范围', self: '本人负责范围', customer: '指定客户范围', workshop: '指定车间范围', interface: '接口运维范围'};
    const values = [...new Set((bindings || []).map(item => {
      const type = item.c_scope_type || item.scope_type || item.scopeType || '';
      const value = item.c_scope_value || item.scope_value || item.scopeValue || '';
      if(norm(type)==='workshop'&&value&&value!=='*')return value;
      return labels[norm(type)] || (value && value !== '*' ? `${type}：${value}` : type) || '';
    }).filter(Boolean))];
    if (values.length) return values.join('、');
    if (state.roles.includes('system_admin')) return labels.all;
    const roleScopes = state.roles.map(code => ({planner:'business',sales:'self',production:'business',interface_ops:'interface'}[code])).filter(Boolean);
    return [...new Set(roleScopes.map(scope => labels[scope]))].join('、') || '未配置数据范围';
  }
  function applyAccountInfo() {
    const user = window.BZCurrentUser || {};
    const labels = state.roles.length ? state.roles.map(code => roleNames[code] || code).join('、') : (user.role ? roleNames[user.role] || user.role : '未配置角色');
    // Avoid rewriting identical text.  This function is also called by the
    // DOM observer below; unconditional textContent assignments create a new
    // child mutation even when the value is unchanged, which retriggers the
    // observer forever and leaves the page stuck on a blank loading screen.
    const setTextIfChanged = (selector, value) => document.querySelectorAll(selector).forEach(node => {
      const text = String(value ?? '');
      if (node.textContent !== text) node.textContent = text;
    });
    setTextIfChanged('#accountRole', labels);
    setTextIfChanged('#accountScope', scopeText());
    const view=state.permissions.SCHEDULE_VERSION_VIEW||{};
    const scoped=view.scopes?.length===1&&view.scopes[0]==='workshop'&&view.workshops?.length;
    setTextIfChanged('#pageScope',state.ready?'范围：'+(scoped?view.workshops.join('、'):scopeText()):'');
    setTextIfChanged('#accountRoleSummary', labels);
    setTextIfChanged('#accountScopeSummary', scopeText());
  }
  function mark(node, permission, action = 'read') {
    if (!node) return;
    node.dataset.bzPermission = permission;
    const allowed = can(permission, action);
    node.classList.toggle('bz-permission-hidden', state.ready && !allowed);
    node.setAttribute('aria-hidden', String(state.ready && !allowed));
    if (state.ready && node.matches('button')) {
      if (!allowed) { node.disabled = true; node.dataset.bzPermissionDisabled = '1'; }
      else if (node.dataset.bzPermissionDisabled === '1') { node.disabled = false; delete node.dataset.bzPermissionDisabled; }
    }
  }
  function markAny(node, permissions, action = 'read') {
    if (!node) return;
    const values = String(permissions || '').split(',').map(item => item.trim()).filter(Boolean);
    node.dataset.bzPermission = values.join(',');
    const allowed = values.some(permission => can(permission, action));
    node.classList.toggle('bz-permission-hidden', state.ready && !allowed);
    node.setAttribute('aria-hidden', String(state.ready && !allowed));
    if (state.ready && node.matches('button')) {
      if (!allowed) { node.disabled = true; node.dataset.bzPermissionDisabled = '1'; }
      else if (node.dataset.bzPermissionDisabled === '1') { node.disabled = false; delete node.dataset.bzPermissionDisabled; }
    }
  }
  function applyUi() {
    Object.entries(pagePermissions).forEach(([page, permission]) => document.querySelectorAll(`.side [data-page="${page}"]`).forEach(node => mark(node, permission)));
    document.querySelectorAll('.side [data-page="settings"]').forEach(node => markAny(node, 'SCHEDULE_PARAM_VIEW,AUDIT,PERMISSION_MANAGE,INTERFACE_LOG_VIEW'));
    Object.entries(buttonPermissions).forEach(([selector, config]) => document.querySelectorAll(selector).forEach(node => mark(node, typeof config === 'string' ? config : config.code, typeof config === 'string' ? 'read' : config.action)));
    document.querySelectorAll('.interface-action[data-action="compensate"]').forEach(node => mark(node, 'MES_COMPENSATION_VIEW'));
    document.querySelectorAll('.interface-comp-retry').forEach(node => mark(node, 'MES_COMPENSATION_RETRY', 'write'));
    document.querySelectorAll('.rdetail').forEach(node => mark(node, 'RISK_CLOSE', 'write'));
    document.querySelectorAll('.lock-toggle').forEach(node => mark(node, 'ORDER_LOCK', 'write'));
    document.querySelectorAll('[data-settings-target="rules"], [data-rule-target]').forEach(node => mark(node, 'SCHEDULE_PARAM_VIEW'));
    document.querySelectorAll('[data-settings-target="promise"]').forEach(node => mark(node, 'EVALUATION_VIEW'));
    document.querySelectorAll('[data-settings-target="permission"]').forEach(node => mark(node, 'PERMISSION_MANAGE'));
    document.querySelectorAll('[data-settings-target="interface"]').forEach(node => mark(node, 'INTERFACE_LOG_VIEW'));
    document.querySelectorAll('[data-settings-target="priority"]').forEach(node => mark(node, 'MASTER_DATA_WRITE'));
    document.querySelectorAll('[data-settings-target="audit"]').forEach(node => mark(node, 'AUDIT'));
    document.querySelectorAll('[data-result-adjust-toggle]').forEach(node => markAny(node, 'TASK_ADJUST,TASK_ADJUST_REQUEST', 'write'));
    document.querySelectorAll('.side-nav-group').forEach(group => {
      const directButtons = [...group.children].filter(node => node.matches('button'));
      const visible = directButtons.length ? directButtons.some(node => !node.classList.contains('bz-permission-hidden')) : [...group.querySelectorAll('.side-subnav button')].some(node => !node.classList.contains('bz-permission-hidden'));
      group.classList.toggle('bz-permission-hidden', state.ready && !visible);
    });
    if (state.ready && !redirecting) {
      const current = document.querySelector('.page.show')?.id;
      const currentPermission = pagePermissions[current];
      if (currentPermission && !can(currentPermission)) {
        const fallback = [...document.querySelectorAll('.side [data-page]')].find(node => !node.classList.contains('bz-permission-hidden'));
        if (fallback) { redirecting = true; setTimeout(() => { redirecting = false; fallback.click(); }, 0); }
      }
    }
    applyAccountInfo();
    window.dispatchEvent(new CustomEvent('bz:access-updated', {detail: snapshot()}));
  }
  function snapshot() {
    return {ready: state.ready, roles: [...state.roles], permissions: state.permissions, scopeBindings: [...state.scopeBindings]};
  }
  function setUser(info = {}) {
    const previousRoles = [...state.roles];
    state.user = info || null;
    const roles = Array.isArray(info.roles) ? info.roles.map(roleCode).filter(Boolean) : [info.c_role_code || info.role].map(String).filter(Boolean);
    state.roles = [...new Set(roles)];
    if (previousRoles.join('|') !== state.roles.join('|')) state.scopeBindings = info.scopeBindings || info.dataScopes || [];
    if (!state.roles.length) state.permissions = {};
    else if (!state.ready || !Object.keys(state.permissions).length || previousRoles.join('|') !== state.roles.join('|')) state.permissions = fallbackPermissions(state.roles);
    if (window.BZCurrentUser) Object.assign(window.BZCurrentUser, {roles: state.roles, permissions: state.permissions, dataScopes: state.scopeBindings});
    applyUi();
  }
  async function refresh() {
    if (!window.BZApi?.currentPermissions) return snapshot();
    const token = window.localStorage.getItem('bz.accessToken') || window.sessionStorage.getItem('bz.accessToken');
    if (!token) { state.ready = false; state.roles = []; state.permissions = {}; state.scopeBindings = []; applyUi(); return snapshot(); }
    try {
      const result = await window.BZApi.currentPermissions();
      state.ready = true;
      state.roles = [...new Set((result.roles || []).map(roleCode).filter(Boolean))];
      state.permissions = result.permissions || {};
      state.scopeBindings = result.scopeBindings || [];
      if (window.BZCurrentUser) Object.assign(window.BZCurrentUser, {roles: state.roles, permissions: state.permissions, dataScopes: state.scopeBindings});
      applyUi();
    } catch (error) {
      // 保留登录响应里的角色兜底，接口失败时不把页面误隐藏；业务接口仍会拒绝越权请求。
      state.ready = false;
      applyUi();
    }
    return snapshot();
  }
  document.addEventListener('click', event => {
    const target = event.target.closest?.('[data-bz-permission]');
    if (target && target.classList.contains('bz-permission-hidden')) {
      event.preventDefault(); event.stopImmediatePropagation();
      window.toast?.('当前账号没有执行此操作的权限');
    }
  }, true);
  window.addEventListener('bz:login-success', refresh);
  window.addEventListener('bz:auth-expired', () => { state.ready = false; state.permissions = {}; state.roles = []; applyUi(); });
  window.BZAccess = {can, refresh, setUser, applyUi, snapshot, roleLabel, scopeText, get state() { return snapshot(); }};
  const style = document.createElement('style');
  style.textContent = '.bz-permission-hidden{display:none!important}';
  document.head?.appendChild(style);
  // 动态渲染的 APS/排程按钮在脚本初始化后才出现，观察 DOM 以便重新应用标记。
  const observer = new MutationObserver(() => applyUi());
  if (document.body) observer.observe(document.body, {childList: true, subtree: true});
})();
