/* 博众 APS 后端接口客户端。页面保留原型交互，认证和核心数据通过 FastAPI 服务处理。 */
(function () {
  // 本地原型可由 5173 静态服务打开，接口仍由 8001 FastAPI 提供；正式同源部署继续使用当前域名。
  const localBackend = (window.location.hostname === '127.0.0.1' || window.location.hostname === 'localhost') && window.location.port === '5173'
    ? 'http://127.0.0.1:8001/api/v1' : null;
  const base = window.BZ_API_BASE || (window.location.protocol === 'file:' ? 'http://127.0.0.1:8001/api/v1' : localBackend || `${window.location.origin}/api/v1`);
  const store = window.localStorage;
  const accessToken = () => store.getItem('bz.accessToken') || window.sessionStorage.getItem('bz.accessToken');
  async function request(path, options = {}) {
    const headers = {'Content-Type': 'application/json', ...(options.headers || {})};
    const token = accessToken();
    if (token) headers.Authorization = `Bearer ${token}`;
    let response;
    try {
      const cache = (options.method || 'GET').toUpperCase() === 'GET' ? 'no-store' : 'default';
      response = await fetch(`${base}${path}`, {cache, ...options, headers});
    } catch (error) {
      throw new Error('APS 后端服务不可用，请确认 8001 端口服务已启动后刷新页面');
    }
    const body = await response.json().catch(() => ({}));
    // 旧请求可能在重新登录后才返回 401，只有当失败请求仍使用当前会话时才清理会话。
    const currentToken = accessToken();
    if (response.status === 401 && token && token === currentToken) {
      store.removeItem('bz.accessToken');
      window.sessionStorage.removeItem('bz.accessToken');
      window.dispatchEvent(new CustomEvent('bz:auth-expired'));
    }
    if (!response.ok) {
      const error = new Error(body?.detail?.message || body?.message || `接口请求失败（${response.status}）`);
      error.status = response.status;
      error.detail = body.detail || body;
      throw error;
    }
    return body;
  }
  window.BZApi = {
    base,
    accessToken,
    request,
    login: (username, password) => request('/auth/login', {method:'POST', body:JSON.stringify({username,password})}),
    currentPermissions: () => request('/auth/me/permissions'),
    orders: (params = {}) => request(`/aps/orders?${new URLSearchParams(params)}`),
    replaceOrderBusinessOwners: (orderId, payload) => request(`/aps/orders/${encodeURIComponent(orderId)}/business-owners`, {method:'PUT', body:JSON.stringify(payload)}),
    // 订单列表由页面自行分页展示，但数据同步、排程和批量操作必须先
    // 拉齐后端 total 对应的全部页，不能把第一页 100 条当成全量数据。
    allOrders: async (params = {}) => {
      const pageSize = 100;
      const first = await request(`/aps/orders?${new URLSearchParams({...params, page: 1, page_size: pageSize})}`);
      const total = Number(first.total || first.items?.length || 0);
      const pageCount = Math.max(1, Math.ceil(total / pageSize));
      if (pageCount === 1) return first;
      const pages = await Promise.all(Array.from({length: pageCount - 1}, (_, offset) => {
        const page = offset + 2;
        return request(`/aps/orders?${new URLSearchParams({...params, page, page_size: pageSize})}`);
      }));
      return {...first, items: [ ...(first.items || []), ...pages.flatMap(page => page.items || []) ]};
    },
    evaluations: () => request('/aps/evaluations'),
    schedule: (orderIds, ruleVersionId=null, {pendingOnly=false,sourceVersionId=null,requireReady=false}={}) => request('/aps/schedule-runs', {method:'POST',body:JSON.stringify({order_ids:orderIds,rule_version_id:ruleVersionId,algorithm_mode:'quick',pending_only:pendingOnly,source_version_id:sourceVersionId,require_ready:requireReady})}),
    scheduleReadiness: async (orderIds=[],formalTaskIds=[]) => {
      const check = ids => {
        const query = new URLSearchParams();
        ids.forEach(id => query.append('order_ids', id));
        formalTaskIds.forEach(id => query.append('formal_task_ids', id));
        return request(`/aps/schedule-readiness?${query}`);
      };
      if(orderIds.length<=40)return check(orderIds);
      const merged={ready:true,selectionChanged:false,items:[],blocked:[],formalToolingIssues:[],remainingOrderIds:[]};
      for(let offset=0;offset<orderIds.length;offset+=40){
        const batch=await check(orderIds.slice(offset,offset+40));
        merged.ready &&= batch.ready;
        merged.selectionChanged ||= batch.selectionChanged;
        for(const key of ['items','blocked','formalToolingIssues','remainingOrderIds'])merged[key].push(...batch[key]);
      }
      return merged;
    },
    versions: () => request('/aps/schedule-versions'),
    risks: () => request('/aps/risks'),
    mesPush: payload => request('/integration/mes/push', {method:'POST', body:JSON.stringify(payload)}),
    integrationLogs: batch => request('/integration/logs'+(batch?'?batch_id='+encodeURIComponent(batch):'')),
    erpSyncStatus: () => request('/integration/erp/sync-status'),
    triggerK3FullSync: (scope='full') => request('/integration/erp/k3/full-sync?scope='+encodeURIComponent(scope), {method:'POST', body:'{}'}),
    mesCompensations: (status='',batch='') => request('/integration/mes/compensations?'+new URLSearchParams({...status&&{status},...batch&&{batch_id:batch}})),
    retryMesCompensation: id => request(`/integration/mes/compensations/${encodeURIComponent(id)}/retry`, {method:'POST', body:'{}'}),
    closeMesCompensation: id => request(`/integration/mes/compensations/${encodeURIComponent(id)}/close`, {method:'POST', body:'{}'}),
    syncMesActual: () => request('/integration/mes/actual-sync', {method:'POST', body:'{}'}),
    mesReports: page => request(`/integration/mes/reports?${new URLSearchParams({page,inbox_only:true})}`),
    mesReportLogs: page => request(`/integration/mes/report-logs?page=${encodeURIComponent(page)}`),
    mesReportTasks: key => request(`/integration/mes/reports/${encodeURIComponent(key)}/tasks`),
    mesScheduleIntake: () => request('/integration/mes/reports/schedule-intake'),
    confirmMesScheduleIntake: orderIds => request('/integration/mes/reports/schedule-intake', {method:'POST',body:JSON.stringify({order_ids:orderIds})}),
    confirmMesReport: (key, payload) => request(`/integration/mes/reports/${encodeURIComponent(key)}/confirm`, {method:'POST', body:JSON.stringify(payload)}),
    rules: () => request('/aps/rules'),
    permissionSummary: () => request('/aps/permissions/summary'),
    permissionCatalog: () => request('/aps/permissions/catalog'),
    roles: (params = {}) => request(`/aps/roles?${new URLSearchParams(params)}`),
    users: (params = {}) => request(`/aps/users?${new URLSearchParams(params)}`),
    permissionMatrix: () => request('/aps/permission-matrix'),
    scopeBindings: () => request('/aps/scope-bindings'),
    createScopeBinding: payload => request('/aps/scope-bindings', {method:'POST', body:JSON.stringify(payload)}),
    deleteScopeBinding: id => request(`/aps/scope-bindings/${encodeURIComponent(id)}`, {method:'DELETE'}),
    createRollingVersion: (versionId, taskIds) => request('/aps/rolling-versions', {method:'POST',
      body:JSON.stringify({schedule_version_id:versionId, task_ids:taskIds})}),
    replanRolling: payload => request('/aps/rolling-replans', {method:'POST', body:JSON.stringify(payload)}),
    rollingComparison: versionId => request(`/aps/rolling-comparison${versionId ? `?version_id=${encodeURIComponent(versionId)}` : ''}`),
    adjustTask: (taskId, payload) => request(`/aps/tasks/${encodeURIComponent(taskId)}/adjust`, {method:'POST', body:JSON.stringify(payload)}),
    requestTaskAdjustment: (taskId, payload) => request(`/aps/tasks/${encodeURIComponent(taskId)}/adjustment-requests`, {method:'POST', body:JSON.stringify(payload)}),
    listAdjustmentRequests: (status='') => request(`/aps/tasks/adjustment-requests${status ? `?status=${encodeURIComponent(status)}` : ''}`),
    approveAdjustment: (requestId, payload={}) => request(`/aps/tasks/adjustment-requests/${encodeURIComponent(requestId)}/approve`, {method:'POST', body:JSON.stringify(payload)}),
    rejectAdjustment: (requestId, payload) => request(`/aps/tasks/adjustment-requests/${encodeURIComponent(requestId)}/reject`, {method:'POST', body:JSON.stringify(payload)}),
    pauseTask: (taskId, payload={}) => request(`/aps/tasks/${encodeURIComponent(taskId)}/pause`, {method:'POST', body:JSON.stringify(payload)}),
    resumeTask: taskId => request(`/aps/tasks/${encodeURIComponent(taskId)}/resume`, {method:'POST', body:'{}'}),
    batchTaskStatus: payload => request('/aps/tasks/status/batch', {method:'POST', body:JSON.stringify(payload)}),
    mesEvent: payload => request('/integration/mes/events',{method:'POST',body:JSON.stringify(payload)})
  };
})();
