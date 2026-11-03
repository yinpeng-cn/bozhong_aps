/* 设备调试时间表：真实读写 APS 主数据，不使用前端假数据。 */
(() => {
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const esc = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
  const state = {items: [], products: [], processes: [], resources: [], editing: null};
  const notify = message => {
    if (window.promiseUI?.notify) return window.promiseUI.notify(message);
    const target = document.querySelector('#toast');
    if (!target) return;
    target.textContent = message; target.classList.add('show');
    window.setTimeout(() => target.classList.remove('show'), 2400);
  };
  const productLabel = id => { const row = state.products.find(x => String(x.c_product_id) === String(id)); return row ? `${row.c_product_code || row.c_product_id} · ${row.c_product_name || ''}` : id || '—'; };
  const resourceLabel = code => { const row = state.resources.find(x => String(x.c_resource_code || x.c_resource_id) === String(code)); return row ? `${row.c_resource_code || row.c_resource_id} · ${row.c_resource_name || ''}` : code || '—'; };
  const processLabel = code => { const row = state.processes.find(x => String(x.code) === String(code)); return row ? `${row.code} · ${row.name}` : code || '—'; };
  function formatTime(value) { if (!value) return '立即生效'; const d = new Date(value); return Number.isNaN(d.getTime()) ? String(value).replace('T', ' ').slice(0, 16) : d.toLocaleString('zh-CN', {hour12:false}).slice(0, 16); }
  function toast(message) { notify(message); }
  function processOptions() {
    const values = new Map();
    state.routes?.forEach(route => {
      const data = route.j_route_data || {};
      (data.processes || []).forEach((item, index) => {
        const code = String(item.processCode || item.code || `OP-${String(index + 1).padStart(3, '0')}`);
        const name = String(item.processName || item.name || code);
        values.set(code, name);
      });
    });
    return [...values].map(([code, name]) => ({code, name}));
  }
  function fillSelect(id, rows, value, labeler) {
    const select = $(`#${id}`); if (!select) return;
    select.innerHTML = `<option value="">请选择</option>` + rows.map(row => `<option value="${esc(row.value)}" ${String(row.value) === String(value || '') ? 'selected' : ''}>${esc(row.label)}</option>`).join('');
  }
  function fillForm(item = null) {
    const products = state.products.map(row => ({value: row.c_product_id, label: `${row.c_product_code || row.c_product_id} · ${row.c_product_name || ''}`}));
    const processes = state.processes.map(row => ({value: row.code, label: `${row.code} · ${row.name}`}));
    const resources = state.resources.filter(row => row.b_enabled !== false).map(row => ({value: row.c_resource_code || row.c_resource_id, label: `${row.c_resource_code || row.c_resource_id} · ${row.c_resource_name || ''}`}));
    fillSelect('debugTimeProduct', products, item?.productId); fillSelect('debugTimeProcess', processes, item?.processCode); fillSelect('debugTimeResource', resources, item?.resourceCode);
    $('#debugTimeMinutes').value = item?.debugMinutes ?? '';
    $('#debugTimeStatus').value = item?.status || 'enabled';
    $('#debugTimeEffective').value = item?.effectiveTime ? String(item.effectiveTime).replace('Z','').slice(0,16) : '';
    $('#debugTimeNote').value = item?.note || '';
    $('#debugTimeEditorTitle').textContent = item ? '编辑调试时间' : '新增调试时间';
  }
  function openEditor(item = null) { state.editing = item; fillForm(item); $('#debugTimeEditor').hidden = false; $('#debugTimeProduct').focus(); }
  function closeEditor() { state.editing = null; $('#debugTimeEditor').hidden = true; }
  function render() {
    const query = ($('#debugTimeSearch')?.value || '').trim().toLowerCase();
    const status = $('#debugTimeStatusFilter')?.value || '';
    const items = state.items.filter(item => (!status || item.status === status) && (!query || [productLabel(item.productId), processLabel(item.processCode), resourceLabel(item.resourceCode), item.note].join(' ').toLowerCase().includes(query)));
    const body = $('#debugTimeRows'); if (!body) return;
    body.innerHTML = items.length ? items.map(item => `<tr><td><b>${esc(productLabel(item.productId))}</b></td><td>${esc(processLabel(item.processCode))}</td><td>${esc(resourceLabel(item.resourceCode))}</td><td><b>${Number(item.debugMinutes || 0).toLocaleString('zh-CN')}</b> 分钟</td><td>${esc(formatTime(item.effectiveTime))}</td><td><span class="tag ${item.status === 'enabled' ? 'ok' : 'neutral'}">${item.status === 'enabled' ? '启用' : '停用'}</span></td><td>${esc(item.note || '—')}</td><td><button class="op debug-time-edit" data-id="${esc(item.debugTimeId)}">编辑</button>${item.status === 'enabled' ? `<button class="op debug-time-disable" data-id="${esc(item.debugTimeId)}">停用</button>` : ''}</td></tr>`).join('') : '<tr><td colspan="8" class="empty-row">暂无调试时间记录，请先新增产品×工序×设备参数</td></tr>';
    $$('.debug-time-edit', body).forEach(button => button.onclick = () => openEditor(state.items.find(item => item.debugTimeId === button.dataset.id)));
    $$('.debug-time-disable', body).forEach(button => button.onclick = async () => { if (!window.confirm('停用后该时间不再参与排程，确认停用？')) return; button.disabled = true; try { await window.BZApi.disableDebugTime(button.dataset.id); toast('调试时间已停用'); await load(); } catch (error) { button.disabled = false; toast(error.message || '停用失败'); } });
  }
  async function load() {
    if (!window.BZApi || !$('#debugTimePanel')) return;
    try {
      const [debug, products, routes, resources] = await Promise.all([window.BZApi.debugTimes(), window.BZApi.request('/aps/products'), window.BZApi.request('/aps/routes'), window.BZApi.request('/aps/resources')]);
      state.items = debug.items || []; state.products = products.items || []; state.routes = routes.items || []; state.processes = processOptions(); state.resources = resources.items || []; render();
    } catch (error) { $('#debugTimeRows').innerHTML = `<tr><td colspan="8" class="empty-row">调试时间加载失败：${esc(error.message || '接口异常')}</td></tr>`; }
  }
  async function save() {
    const productId = $('#debugTimeProduct').value, processCode = $('#debugTimeProcess').value, resourceCode = $('#debugTimeResource').value, debugMinutes = Number($('#debugTimeMinutes').value);
    if (!productId || !processCode || !resourceCode) return toast('产品、工序和设备均为必填项');
    if (!Number.isFinite(debugMinutes) || debugMinutes < 0) return toast('调试时间必须是非负数字');
    const payload = {productId, processCode, resourceCode, debugMinutes, status: $('#debugTimeStatus').value, effectiveTime: $('#debugTimeEffective').value ? new Date($('#debugTimeEffective').value).toISOString() : null, note: $('#debugTimeNote').value.trim()};
    const button = $('#debugTimeSave'); button.disabled = true;
    try { if (state.editing) await window.BZApi.updateDebugTime(state.editing.debugTimeId, payload); else await window.BZApi.createDebugTime(payload); toast(state.editing ? '调试时间已更新' : '调试时间已保存'); closeEditor(); await load(); }
    catch (error) { toast(error.message || '调试时间保存失败'); }
    finally { button.disabled = false; }
  }
  function bind() {
    $('#debugTimeAdd')?.addEventListener('click', () => openEditor()); $('#debugTimeRefresh')?.addEventListener('click', load); $('#debugTimeSearch')?.addEventListener('input', render); $('#debugTimeStatusFilter')?.addEventListener('change', render); $('#debugTimeSave')?.addEventListener('click', save); $('#debugTimeCancel')?.addEventListener('click', closeEditor); $('#debugTimeCancelBottom')?.addEventListener('click', closeEditor);
    window.addEventListener('bz:login-success', load); window.addEventListener('bz:backend-data-refreshed', () => { if (window.localStorage.getItem('bz.accessToken')) load(); });
    load();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bind); else bind();
})();
