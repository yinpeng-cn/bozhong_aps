(function(){

document.addEventListener('keydown', function(e){
  var target=e.target.closest && e.target.closest('.sidebar [role="link"]');
  if(target && (e.key==='Enter' || e.key===' ')) { e.preventDefault(); target.click(); }
});



    // 设备台账统一读取博众 APS 的设备能力基线（与排产引擎、排产结果、设备负荷共用同一编码和名称）。
    // 设备与能力由 APS 本地维护并保存到后端数据库，不通过 Node-RED 同步。
    const bzCapability = [];
    const statusToDeviceStatus = value => value === '保养' ? '维修' : (value === '停机' ? '关机' : '开机');
    // 设备能力基线在登录前可能为空；登录后由后端 hydration 写入真实/实施数据。
    // 使用可重建集合，避免“设备列表已刷新但新增设备弹窗仍没有产线/工序选项”。
    let workshopOptions=['印刷车间','机械车间','制袋车间','包装车间'];
    let linePool = [...workshopOptions];
    const devices = bzCapability.map(d => {
      const processes = String(d.process || '').split(/\s*[\/、,，]+\s*/).filter(Boolean);
      return {
        code: d.code,
        name: d.name,
        status: statusToDeviceStatus(d.status),
        line: d.shop,
        processes,
        processPriorities: processes.length > 1 ? Object.fromEntries(processes.map((proc, index) => [proc, index + 1])) : {},
        workArea: '',
        concurrentAllowed: true,
        compatibleDevices: [],
        shop: d.shop,
        range: d.range,
        capacity: d.capacity,
        changeover: d.changeover,
        load: d.load
      };
    });
    let workAreas = [];

    let pageSize = 20;
    let currentPage = 1;
    let selectedDevices = new Set();
    let currentDeviceNameFilterSet = null;
    let currentDeviceNameFilterAiMarked = false;
    let tempDeviceNameFilterSet = new Set();
    let deviceNamePopupKeyword = '';
    let deviceNamePopupSortOrder = 'asc';
    let deviceNamePopupSortField = 'name';
    let activeDeviceFilterPop = null;
    let currentDrawerMode = null;
    let currentEditCodes = [];
    let currentProcessBindingEdit = null;
    let processCatalog = [];
    let processCodeByName = new Map();
    let allProcessOptions = [...new Set(bzCapability.flatMap(d => String(d.process || '').split(/\s*[\/、,，]+\s*/).filter(Boolean)))];
    let deviceNameAiHistory = [
      { text: '包含MES的项目', time: Date.now() - 2 * 60 * 1000 },
      { text: '包含MES部分', time: Date.now() - 60 * 60 * 1000 },
      { text: '排除包含部署的条目', time: Date.now() - 70 * 60 * 1000 }
    ];
    const $ = (selector) => document.querySelector(selector);
    const $$ = (selector) => Array.from(document.querySelectorAll(selector));
    const backendActive = () => !!(window.BZApi && (window.localStorage?.getItem('bz.accessToken') || window.sessionStorage?.getItem('bz.accessToken')));
    const apiStatus = status => status === '关机' ? 'offline' : status === '维修' ? 'maintenance' : 'available';
    const deviceProcessCodes = item => item.processCodes || (item.processes || []).map(name=>processCodeByName.get(name)||name);
    const bindingCodeForRoute = (item,code) => deviceProcessCodes(item).includes(code) ? code :
      deviceProcessCodes(item).find(bindingCode=>item.routeProcessAliases?.[bindingCode]?.includes(code));
    const processNameForCode = code => processCatalog.find(item=>item.c_process_code===code)?.c_process_name || code;
    const processPriority = (item,code,name) => Number(item.processPriorities?.[code] ?? item.processPriorities?.[name]) || 0;
    function processTagsHtml(item) {
      return deviceProcessCodes(item).map((code,index)=>{
        const name=item.processes[index]||processNameForCode(code),level=processPriority(item,code,name);
        return `<button type="button" class="proc-tag process-binding-link ${level?'preferred':''}" data-device-code="${escapeHtml(item.code)}" data-process-name="${escapeHtml(name)}" data-process-code="${escapeHtml(code)}" title="${escapeHtml(name)} · ${escapeHtml(code)}">${level?`P${level} · `:''}${escapeHtml(name)}</button>`;
      }).join('');
    }
    const resourcePayload = item => ({
      resourceId: item.code,
      resourceCode: item.code,
      resourceName: item.name,
      workshopCode: item.line || item.shop || null,
      status: apiStatus(item.status),
      capability: {
        process: item.processes || [],
        processCodes: deviceProcessCodes(item),
        processPriorities: item.processPriorities || {},
        range: item.range || '',
        capacity: item.capacity || '',
        changeover: item.changeover || 0,
        dimensionRange: item.dimensionRange || {},
        workArea: item.workArea || '',
        concurrentAllowed: item.concurrentAllowed !== false,
        compatibleDevices: item.compatibleDevices || []
      }
    });
    async function persistResource(item, method='PUT') {
      if(!backendActive()) return;
      const path=method==='POST'?'/aps/resources':`/aps/resources/${encodeURIComponent(item.code)}`;
      const ticket=window.BZEngineIssues?.capture('device',item.code,item.processCodes);
      await window.BZApi.request(path,{method,body:JSON.stringify(resourcePayload(item))});
      window.BZEngineIssues?.saved(ticket);
      item.workshopBindingStatus=item.line?'active':'pending';
      item.shop=item.line;
    }
    async function hydrateBackendDevices(rethrow=false){
      if(!backendActive()) return;
      try{
        const [result,areaResult,processResult]=await Promise.all([window.BZApi.request('/aps/resources'),window.BZApi.request('/aps/resource-areas'),window.BZApi.request('/aps/processes')]);
        if(result.workshops?.length)workshopOptions=result.workshops;
        processCatalog=processResult.items||[]; processCodeByName=new Map(processCatalog.map(p=>[p.c_process_name,p.c_process_code]));
        // 设备能力与产品排产工艺共用后端返回的真实路线目录；保留编码，
        // 不再为路线工序生成 OP-001 之类的前端占位编码。
        window.BZProcessCatalog=processCatalog.map(p=>({name:p.c_process_name,code:p.c_process_code}));
        // 临时 SIM 链路也要能在设备台账中复核；仅隐藏已经停用的回放数据。
        const rows=(result.items||[]).filter(row=>row.b_enabled!==false && row.sourceSystem!=='联试/回放数据').map(row=>{
          const cap=row.j_capability_data||{};
          const bindings=Array.isArray(row.process_bindings)?row.process_bindings:[];
          const rawCapabilityProcesses=Array.isArray(cap.processCodes)?cap.processCodes:(Array.isArray(cap.process)?cap.process:String(cap.process||'').split(/\s*[\/、,，]+\s*/).filter(Boolean));
          const processCodes=bindings.length?bindings.map(binding=>binding.processCode):rawCapabilityProcesses.map(String);
          const processes=bindings.length?bindings.map(binding=>binding.processName||binding.processCode):processCodes.map(processNameForCode);
          const processPriorities={...(cap.processPriorities||{})};
          bindings.forEach(binding=>{processPriorities[binding.processCode]=Number(binding.priority)||0});
          return {id:row.c_resource_id,code:row.c_resource_code||row.c_resource_id,name:row.c_resource_name,status:row.c_resource_status==='offline'?'关机':row.c_resource_status==='maintenance'?'维修':'开机',line:row.c_workshop_code||'',processes,processCodes,processPriorities,routeProcessAliases:cap.routeProcessAliases,processBindings:bindings.map(binding=>({...binding,bindingData:binding.bindingData||binding.j_binding_data||{}})),workshopBindingStatus:row.workshopBindingStatus,workArea:cap.workArea||'',concurrentAllowed:cap.concurrentAllowed!==false,compatibleDevices:cap.compatibleDevices||[],shop:row.c_workshop_code||'',range:cap.range||'',capacity:cap.capacity||'',changeover:cap.changeover||0,dimensionRange:cap.dimensionRange||cap.sizeRange||{},load:cap.load||0,sourceSystem:cap.simulated?'APS模拟资源':(row.sourceSystem||'APS本地配置'),sourceUpdateTime:row.sourceUpdateTime||row.d_source_update_time||null};
        });
        if(rows.length){
          devices.splice(0,devices.length,...rows);
          workAreas=(areaResult.items||[]).map(row=>({code:row.c_work_area_code,name:row.c_work_area_name,status:row.c_area_status||'启用'}));
          if(!workAreas.length)workAreas=[...new Set(rows.map(row=>row.workArea).filter(Boolean))].map((name,index)=>({code:`AREA-${String(index+1).padStart(3,'0')}`,name,status:'启用'}));
          linePool=[...workshopOptions];
          allProcessOptions=processCatalog.map(p=>p.c_process_name).filter(Boolean);
          renderTable();
        }
        else { devices.splice(0,devices.length); renderTable(); }
      }catch(error){showToast(error.message||'设备台账加载失败','warn');if(rethrow)throw error;}
    }

    function escapeHtml(value) {
      return String(value)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
    }

    const dimensionAxes = [['length', '长', 'L'], ['width', '宽', 'W'], ['height', '高', 'H']];
    const dimensionInputId = (axis, bound) => `dimension${axis[0].toUpperCase()}${axis.slice(1)}${bound}`;

    function dimensionBound(range, axis, bound) {
      return Number(range[`${axis}${bound}`] ?? range[`${axis}_${bound.toLowerCase()}`] ?? 0);
    }

    function dimensionRangeEditorHtml(item = {}) {
      const range = item.dimensionRange || item.sizeRange || {};
      const inputRow = (bound, label) => `
        <span class="dimension-range-row-label">${label}</span>
        ${dimensionAxes.map(([axis, name]) => `<input class="drawer-input" id="${dimensionInputId(axis, bound)}"
          type="number" min="0" step="0.01" aria-label="${name}${label}（mm）" value="${dimensionBound(range, axis, bound)}" placeholder="0">`).join('')}`;
      return `<div class="drawer-field full dimension-range-field">
        <div class="dimension-range-heading"><div><div class="drawer-label">可生产尺寸范围</div>
          <div class="dimension-range-subtitle">边界填 0 或留空，表示该边界不限。</div></div><span class="dimension-range-unit">mm</span></div>
        <div class="dimension-range-grid"><span class="dimension-range-caption"></span>
          ${dimensionAxes.map(([, name, symbol]) => `<span class="dimension-range-axis">${name}<small>${symbol}</small></span>`).join('')}
          ${inputRow('Min', '最小值')}
          ${inputRow('Max', '最大值')}
        </div>
        <div class="drawer-field-tip">排程逐项比较长、宽、高。订单某项尺寸为 0 或缺失时，跳过该项。</div>
      </div>`;
    }

    function readDimensionRange() {
      const range = {};
      for (const [axis, label] of dimensionAxes) {
        const minInput = $(`#${dimensionInputId(axis, 'Min')}`);
        const maxInput = $(`#${dimensionInputId(axis, 'Max')}`);
        const minimum = Number(minInput.value), maximum = Number(maxInput.value);
        if (minInput.validity.badInput || maxInput.validity.badInput ||
            [minimum, maximum].some(bound => !Number.isFinite(bound) || bound < 0)) {
          return {valid: false, message: `${label}的尺寸边界必须是非负数字`};
        }
        if (maximum > 0 && minimum > maximum) {
          return {valid: false, message: `${label}的最小值不能大于最大值`};
        }
        if (minimum > 0) range[`${axis}Min`] = minimum;
        if (maximum > 0) range[`${axis}Max`] = maximum;
      }
      if (Object.keys(range).length) range.unit = 'mm';
      return {valid: true, value: range};
    }

    function dimensionRangeSummaryHtml(range = {}) {
      const parts = [];
      for (const [axis, label] of dimensionAxes) {
        const minimum = dimensionBound(range, axis, 'Min');
        const maximum = dimensionBound(range, axis, 'Max');
        if (minimum > 0 && maximum > 0) parts.push(`${label} ${minimum}–${maximum}`);
        else if (minimum > 0) parts.push(`${label} ≥${minimum}`);
        else if (maximum > 0) parts.push(`${label} ≤${maximum}`);
      }
      return parts.length
        ? `<div class="device-size-summary" title="${parts.join('，')} mm">${parts.map(part => `<span>${part}</span>`).join('')}</div>`
        : '<span class="device-size-unrestricted">不限尺寸</span>';
    }

    function statusClass(status) {
      if (status === '维修') return 'repair';
      if (status === '关机') return 'offline';
      return 'online';
    }

    function getSelectedDeviceItems() {
      return [...selectedDevices]
        .map(code => devices.find(item => item.code === code))
        .filter(Boolean);
    }

    function updateEditButton() {
      const btn = $('#editBtn');
      if (!btn) return;
      const count = getSelectedDeviceItems().length;
      btn.textContent = count > 1 ? '批量修改' : '修改';
      btn.disabled = count === 0;
      renderSelectedDevicePanel();
    }

    function renderSelectedDevicePanel() {
      const panel=$('#selectedDevicePanel'),list=$('#selectedDeviceList'),countEl=$('#selectedDeviceCount');
      if(!panel||!list||!countEl)return;
      const items=getSelectedDeviceItems();
      panel.hidden=items.length===0;
      countEl.textContent=`${items.length} 台`;
      list.innerHTML=items.map(item=>`<div class="selected-device-item" data-search="${escapeHtml(`${item.code} ${item.name} ${item.workArea||''}`.toLowerCase())}"><div><b>${escapeHtml(item.name)}</b><small>${escapeHtml(item.code)} · ${escapeHtml(item.workArea||'未单独划分')}</small></div><button type="button" class="selected-device-remove" data-code="${escapeHtml(item.code)}" title="移除 ${escapeHtml(item.name)}">×</button></div>`).join('');
      const search=$('#selectedDeviceSearch');if(search)search.value='';
      $$('.selected-device-remove').forEach(btn=>btn.addEventListener('click',()=>{selectedDevices.delete(btn.dataset.code);renderTable()}));
    }

    function bindSelectedDevicePanel(){
      $('#selectedDeviceSearch')?.addEventListener('input',e=>{const q=e.target.value.trim().toLowerCase();$$('.selected-device-item').forEach(item=>item.hidden=!!q&&!item.dataset.search.includes(q))});
      $('#selectedDeviceClear')?.addEventListener('click',()=>{selectedDevices.clear();renderTable();showToast('已清空所选设备','success')});
      $('#selectedDeviceEdit')?.addEventListener('click',openEditDrawer);
      $('#selectedDeviceToggle')?.addEventListener('click',()=>{const panel=$('#selectedDevicePanel'),body=$('#selectedDeviceBody'),btn=$('#selectedDeviceToggle'),collapsed=panel.classList.toggle('collapsed');body.hidden=collapsed;btn.textContent=collapsed?'＋':'−';btn.title=collapsed?'展开已选设备':'收起已选设备'});
    }


    function getDeviceNameCountMap() {
      const map = new Map();
      devices.forEach(item => map.set(item.name, (map.get(item.name) || 0) + 1));
      return map;
    }

    function getDeviceNameItems() {
      const countMap = getDeviceNameCountMap();
      const names = Array.from(countMap.keys());
      names.sort((a, b) => {
        if (deviceNamePopupSortField === 'count') {
          const diff = (countMap.get(a) || 0) - (countMap.get(b) || 0);
          if (diff !== 0) return deviceNamePopupSortOrder === 'asc' ? diff : -diff;
        }
        return deviceNamePopupSortOrder === 'asc'
          ? a.localeCompare(b, 'zh-CN', { numeric: true })
          : b.localeCompare(a, 'zh-CN', { numeric: true });
      });
      return names;
    }

    function getPopupVisibleDeviceNames() {
      const keywords = deviceNamePopupKeyword.trim().toLowerCase().split(/\s+/).filter(Boolean);
      return getDeviceNameItems().filter(name => {
        if (!keywords.length) return true;
        const lower = name.toLowerCase();
        return keywords.some(kw => lower.includes(kw));
      });
    }

    function renderFilterTags() {
      const tags = $('#filterTags');
      if (!tags) return;
      if (currentDeviceNameFilterSet === null) {
        tags.innerHTML = '';
        return;
      }
      const names = Array.from(currentDeviceNameFilterSet).sort((a, b) => a.localeCompare(b, 'zh-CN', { numeric: true }));
      const label = names.length ? names.join('、') : '无匹配设备';
      tags.innerHTML = `
        <span class="filter-tag ${currentDeviceNameFilterAiMarked ? 'ai-marked' : ''}">
          <span>设备名称：</span>
          <span class="tag-value" title="${escapeHtml(label)}">${escapeHtml(label)}</span>
          <span class="tag-close" id="clearDeviceNameFilterTag">×</span>
        </span>
      `;
      $('#clearDeviceNameFilterTag')?.addEventListener('click', (e) => {
        e.stopPropagation();
        clearDeviceNameFilter();
      });
    }

    function updateDeviceNameFilterIcon() {
      const icon = $('#deviceNameFilterIcon');
      if (!icon) return;
      icon.classList.toggle('active', currentDeviceNameFilterSet !== null);
    }

    function clearDeviceNameFilter() {
      currentDeviceNameFilterSet = null;
      currentDeviceNameFilterAiMarked = false;
      currentPage = 1;
      renderFilterTags();
      updateDeviceNameFilterIcon();
      renderTable();
    }

    function closeDeviceFilterPopup() {
      const pop = $('#deviceNameFilterPopup');
      if (pop) {
        pop.classList.remove('open', 'popup-below', 'popup-above');
        if (typeof resetDeviceNameAiState === 'function') resetDeviceNameAiState({ keepQuery: false });
      }
      const icon = $('#deviceNameFilterIcon');
      if (icon) icon.classList.remove('popup-open');
      activeDeviceFilterPop = null;
      updateDeviceNameFilterIcon();
    }

    function positionDeviceFilterPopup() {
      const pop = $('#deviceNameFilterPopup');
      const header = $('#deviceNameHeader');
      const host = document.querySelector('.content');
      if (!pop || !header || !host || !pop.classList.contains('open')) return;

      const rect = header.getBoundingClientRect();
      const hostRect = host.getBoundingClientRect();
      const tableWrap = document.querySelector('.table-wrap');
      const tableRect = tableWrap ? tableWrap.getBoundingClientRect() : hostRect;
      const viewportWidth = window.innerWidth || document.documentElement.clientWidth;
      const viewportHeight = window.innerHeight || document.documentElement.clientHeight;
      const visibleTop = Math.max(hostRect.top, tableRect.top, 0);
      const visibleBottom = Math.min(hostRect.bottom, tableRect.bottom, viewportHeight);
      const visibleLeft = Math.max(hostRect.left, tableRect.left, 0);
      const visibleRight = Math.min(hostRect.right, tableRect.right, viewportWidth);

      // 过滤窗口只允许挂在“设备名称”表头仍完整可见时。
      // 只要表头被主内容区、表格横向/纵向滚动区或浏览器视口裁掉，就立即关闭，避免停留在原位置。
      const tolerance = 1;
      const headerFullyVisible = rect.width > 0 && rect.height > 0
        && rect.top >= visibleTop - tolerance
        && rect.bottom <= visibleBottom + tolerance
        && rect.left >= visibleLeft - tolerance
        && rect.right <= visibleRight + tolerance;
      if (!headerFullyVisible) {
        closeDeviceFilterPopup();
        return;
      }

      const width = 376;
      const hostScrollLeft = host.scrollLeft || 0;
      const hostScrollTop = host.scrollTop || 0;
      const minLeft = hostScrollLeft + 8;
      const maxLeft = hostScrollLeft + Math.max(8, host.clientWidth - width - 8);
      let left = rect.left - hostRect.left + hostScrollLeft;
      left = Math.max(minLeft, Math.min(maxLeft, left));

      const popHeight = pop.offsetHeight || 480;
      const belowTop = rect.bottom - hostRect.top + hostScrollTop + 6;
      const aboveTop = rect.top - hostRect.top + hostScrollTop - popHeight - 6;
      const viewportTop = hostScrollTop;
      const viewportBottom = hostScrollTop + host.clientHeight;
      let top = belowTop;
      let isAbove = false;
      if (belowTop + popHeight > viewportBottom - 8 && aboveTop > viewportTop + 8) {
        top = aboveTop;
        isAbove = true;
      }

      const targetX = rect.left + rect.width / 2 - hostRect.left + hostScrollLeft;
      let arrowLeft = targetX - left;
      arrowLeft = Math.max(18, Math.min(width - 18, arrowLeft));

      pop.style.left = `${left}px`;
      pop.style.top = `${top}px`;
      pop.style.width = `${width}px`;
      pop.style.setProperty('--popup-arrow-left', `${arrowLeft}px`);
      pop.classList.toggle('popup-above', isAbove);
      pop.classList.toggle('popup-below', !isAbove);

      const list = pop.querySelector('.device-list-container');
      if (list) {
        const availableHeight = Math.max(150, (isAbove ? rect.top - visibleTop : visibleBottom - rect.bottom) - 150);
        list.style.maxHeight = `${Math.min(420, availableHeight)}px`;
      }
    }

    function refreshDeviceNamePopupList() {
      const pop = $('#deviceNameFilterPopup');
      if (!pop) return;
      const visibleNames = getPopupVisibleDeviceNames();
      const allText = pop.querySelector('.bulk-all-text');
      if (allText) allText.textContent = `全选(共0项,${devices.length}条)`;
      const nameSortBtn = pop.querySelector('#deviceNameSortBtn');
      const countSortBtn = pop.querySelector('#deviceNameCountBtn');
      if (nameSortBtn) {
        nameSortBtn.classList.toggle('active', deviceNamePopupSortField === 'name');
        nameSortBtn.innerHTML = `名称<span>${deviceNamePopupSortField === 'name' && deviceNamePopupSortOrder === 'asc' ? '↓' : '↑'}</span>`;
      }
      if (countSortBtn) {
        countSortBtn.classList.toggle('active', deviceNamePopupSortField === 'count');
        countSortBtn.innerHTML = `计数<span>${deviceNamePopupSortField === 'count' && deviceNamePopupSortOrder === 'desc' ? '↓' : '↑'}</span>`;
      }
      const container = pop.querySelector('.device-list-container');
      if (!container) return;
      container.innerHTML = visibleNames.length ? visibleNames.map(name => `
        <div class="device-filter-item">
          <input type="checkbox" class="device-name-checkbox" data-name="${escapeHtml(name)}" ${tempDeviceNameFilterSet.has(name) ? 'checked' : ''} />
          <span class="device-filter-name" title="${escapeHtml(name)}">${escapeHtml(name)}</span>
          <button type="button" class="only-device-btn" data-name="${escapeHtml(name)}">仅看此设备</button>
        </div>
      `).join('') : '<div class="device-filter-empty">无匹配设备</div>';
      container.querySelectorAll('.device-name-checkbox').forEach(cb => {
        cb.addEventListener('change', () => {
          if (cb.checked) tempDeviceNameFilterSet.add(cb.dataset.name);
          else tempDeviceNameFilterSet.delete(cb.dataset.name);
          updateDeviceNameSelectAllMark();
        });
      });
      updateDeviceNameSelectAllMark();
      container.querySelectorAll('.only-device-btn').forEach(btn => {
        btn.addEventListener('click', (e) => {
          e.stopPropagation();
          currentDeviceNameFilterSet = new Set([btn.dataset.name]);
          currentDeviceNameFilterAiMarked = false;
          currentPage = 1;
          renderFilterTags();
          updateDeviceNameFilterIcon();
          renderTable();
          closeDeviceFilterPopup();
        });
      });
      positionDeviceFilterPopup();
    }

    function updateDeviceNameSelectAllMark() {
      const pop = $('#deviceNameFilterPopup'); if (!pop) return;
      const mark = pop.querySelector('#deviceNameSelectAll .bulk-check');
      if (!mark) return;
      const visibleNames = getPopupVisibleDeviceNames();
      const selectedCount = visibleNames.filter(name => tempDeviceNameFilterSet.has(name)).length;
      const allSelected = selectedCount === visibleNames.length && visibleNames.length > 0;
      const allText = pop.querySelector('#deviceNameSelectAll .bulk-all-text');
      if (allText) allText.textContent = `全选(共${selectedCount}项,${devices.length}条)`;
      mark.textContent = '';
      mark.classList.toggle('partial', !allSelected);
      mark.setAttribute('aria-label', allSelected ? '已全选' : '部分选择');
    }

    function updateDeviceNameAiSelectAllMark() {
      const pop = $('#deviceNameFilterPopup'); if (!pop) return;
      const mark = pop.querySelector('#deviceNameAiSelectAll .bulk-check');
      if (!mark) return;
      const cbs = Array.from(pop.querySelectorAll('.ai-device-checkbox'));
      const allChecked = cbs.length > 0 && cbs.every(cb => cb.checked);
      mark.textContent = '';
      mark.classList.toggle('partial', !allChecked);
      mark.setAttribute('aria-label', allChecked ? '已全选' : '部分选择');
    }


    function setDeviceNameFilterMode(mode) {
      const pop = $('#deviceNameFilterPopup');
      if (!pop) return;
      const isAi = mode === 'ai';
      pop.dataset.filterMode = isAi ? 'ai' : 'content';
      pop.classList.toggle('ai-mode', isAi);
      if (!isAi) resetDeviceNameAiState({ keepQuery: true });
      ['.filter-search-bar', '.prod-bulk-bar', '.device-list-container', '.device-filter-footer'].forEach(selector => {
        const el = pop.querySelector(selector);
        if (el) el.style.display = isAi ? 'none' : '';
      });
      const aiPanel = pop.querySelector('.ai-filter-panel');
      if (aiPanel) aiPanel.style.display = isAi ? 'block' : '';
      pop.querySelectorAll('.filter-tab').forEach(tab => {
        tab.classList.toggle('active', tab.dataset.tab === (isAi ? 'ai' : 'content'));
      });
      if (isAi) {
        updateDeviceNameAiInputState();
        const input = pop.querySelector('#deviceNameAiInput');
        setTimeout(() => input && input.focus(), 0);
      }
    }
    let deviceNameAiTimers = [];
    function clearDeviceNameAiTimers() {
      deviceNameAiTimers.forEach(id => clearTimeout(id));
      deviceNameAiTimers = [];
    }
    function resetDeviceNameAiState(options = {}) {
      const pop = $('#deviceNameFilterPopup'); if (!pop) return;
      clearDeviceNameAiTimers();
      pop.classList.remove('ai-has-result', 'ai-running', 'ai-result-ready');
      const processPanel = pop.querySelector('#deviceNameAiProcessPanel');
      if (processPanel) processPanel.innerHTML = '';
      if (!options.keepQuery) {
        const input = pop.querySelector('#deviceNameAiInput');
        if (input) input.value = '';
      }
      updateDeviceNameAiInputState();
    }
    function setDeviceNameAiProcessSteps(steps) {
      const pop = $('#deviceNameFilterPopup'); if (!pop) return;
      const processPanel = pop.querySelector('#deviceNameAiProcessPanel');
      if (!processPanel) return;
      processPanel.innerHTML = (steps || []).map(step => `<div class="ai-process-item"><span class="ai-process-mark ${step.loading ? 'loading' : 'check'}"></span><span>${escapeHtml(step.text || '')}</span></div>`).join('');
    }
    function updateDeviceNameAiSummary() {
      const pop = $('#deviceNameFilterPopup'); if (!pop) return;
      const label = pop.querySelector('#deviceNameAiSummary');
      if (label) label.textContent = `(共${tempDeviceNameFilterSet.size}项,${devices.length}条)`;
      const mark = pop.querySelector('#deviceNameAiSelectAll .bulk-check');
      if (mark) {
        const allNames = getDeviceNameItems();
        const allSelected = allNames.length > 0 && allNames.every(name => tempDeviceNameFilterSet.has(name));
        mark.textContent = '';
        mark.classList.toggle('partial', !allSelected);
      }
    }
    function updateDeviceNameAiInputState() {
      const pop = $('#deviceNameFilterPopup'); if (!pop) return;
      const input = pop.querySelector('#deviceNameAiInput');
      const clearBtn = pop.querySelector('#deviceNameAiClear');
      const sendBtn = pop.querySelector('#deviceNameAiSend');
      const hasValue = !!(input && input.value.trim());
      if (clearBtn) clearBtn.classList.toggle('show', hasValue);
      if (sendBtn) sendBtn.disabled = !hasValue;
    }

    function formatDeviceNameAiHistoryTime(ts) {
      const diff = Math.max(0, Date.now() - Number(ts || 0));
      const minute = 60 * 1000;
      const hour = 60 * minute;
      if (diff < hour) return diff < 2 * minute ? '刚刚' : `${Math.max(1, Math.floor(diff / minute))}分钟前`;
      if (diff < 24 * hour) return `${Math.max(1, Math.floor(diff / hour))}小时前`;
      return `${Math.max(1, Math.floor(diff / (24 * hour)))}天前`;
    }
    function pushDeviceNameAiHistory(query) {
      const text = String(query || '').trim();
      if (!text) return;
      deviceNameAiHistory = [{ text, time: Date.now() }, ...deviceNameAiHistory.filter(item => item.text !== text)].slice(0, 5);
      renderDeviceNameAiHistory();
    }
    function applyDeviceNameAiTextToInput(text) {
      const pop = $('#deviceNameFilterPopup'); if (!pop) return;
      const input = pop.querySelector('#deviceNameAiInput');
      if (!input) return;
      input.value = text || '';
      updateDeviceNameAiInputState();
      input.focus();
      try { input.setSelectionRange(input.value.length, input.value.length); } catch (e) {}
    }
    function renderDeviceNameAiHistory() {
      const pop = $('#deviceNameFilterPopup'); if (!pop) return;
      const list = pop.querySelector('#deviceNameAiHistoryList');
      if (!list) return;
      const history = deviceNameAiHistory.slice(0, 5);
      list.innerHTML = history.length ? history.map(item => `
        <div class="ai-history-item" data-text="${escapeHtml(item.text)}">
          <div class="ai-history-main">
            <span class="ai-history-icon">◷</span>
            <span class="ai-history-text" title="${escapeHtml(item.text)}">${escapeHtml(item.text)}</span>
          </div>
          <span class="ai-history-time">${formatDeviceNameAiHistoryTime(item.time)}</span>
        </div>`).join('') : '<div class="ai-history-item"><div class="ai-history-main"><span class="ai-history-icon">◷</span><span class="ai-history-text">暂无历史记录</span></div></div>';
      list.querySelectorAll('.ai-history-item[data-text]').forEach(item => {
        item.addEventListener('click', () => applyDeviceNameAiTextToInput(item.dataset.text || ''));
      });
    }
    function parseAiKeyword(query) {
      const q = String(query || '').trim();
      const quoteMatch = q.match(/[“"'‘](.*?)[”"'’]/);
      if (quoteMatch && quoteMatch[1]) return quoteMatch[1].trim();
      const prefixMatch = q.match(/以\s*([^\s，。,.、]+)\s*(开头|开始|为前缀)/);
      if (prefixMatch && prefixMatch[1]) return prefixMatch[1].trim();
      const includeMatch = q.match(/包含\s*([^\s，。,.、]+)|含有\s*([^\s，。,.、]+)/);
      if (includeMatch) return (includeMatch[1] || includeMatch[2] || '').trim();
      return q.replace(/筛选|设备|名称|符合|选项|需求|的/g, '').trim().split(/\s+/)[0] || q;
    }
    function getAiMatchedDeviceNames(query) {
      const allNames = getDeviceNameItems();
      const q = String(query || '').trim();
      const key = parseAiKeyword(q).toLowerCase();
      let matched = allNames;
      if (key) {
        if (/排除|不包含|剔除/.test(q)) matched = allNames.filter(name => !name.toLowerCase().includes(key));
        else if (/开头|前缀|^以/.test(q)) matched = allNames.filter(name => name.toLowerCase().startsWith(key));
        else matched = allNames.filter(name => name.toLowerCase().includes(key));
      }
      if (!matched.length) matched = allNames.slice(0, Math.min(18, allNames.length));
      return matched.slice(0, Math.min(18, matched.length));
    }
    function renderDeviceNameAiResults(names) {
      const pop = $('#deviceNameFilterPopup'); if (!pop) return;
      const list = pop.querySelector('#deviceNameAiResultList');
      const limitTip = pop.querySelector('#deviceNameAiLimitTip');
      const allNames = getDeviceNameItems();
      const matchedSet = new Set(names);
      tempDeviceNameFilterSet = new Set(names);
      const orderedNames = [...allNames.filter(name => matchedSet.has(name)), ...allNames.filter(name => !matchedSet.has(name))];
      if (list) {
        list.innerHTML = orderedNames.length ? orderedNames.map(name => `
          <div class="ai-result-item">
            <input type="checkbox" class="device-name-checkbox ai-device-checkbox" data-name="${escapeHtml(name)}" ${tempDeviceNameFilterSet.has(name) ? 'checked' : ''} />
            <span class="ai-result-name" title="${escapeHtml(name)}">${escapeHtml(name)}</span>
            ${tempDeviceNameFilterSet.has(name) ? '<span class="ai-fit-tag">符合</span>' : ''}
          </div>`).join('') : '<div class="device-filter-empty">暂无符合条件的设备</div>';
        list.querySelectorAll('.ai-device-checkbox').forEach(cb => {
          cb.addEventListener('change', () => {
            const name = cb.dataset.name;
            if (cb.checked) tempDeviceNameFilterSet.add(name); else tempDeviceNameFilterSet.delete(name);
            const row = cb.closest('.ai-result-item');
            const tag = row.querySelector('.ai-fit-tag');
            if (cb.checked && !tag) row.insertAdjacentHTML('beforeend', '<span class="ai-fit-tag">符合</span>');
            if (!cb.checked && tag) tag.remove();
            updateDeviceNameAiSummary();
          });
        });
      }
      updateDeviceNameAiSummary();
      if (limitTip) {
        const total = getDeviceNameItems().length;
        const maxLimit = Math.min(10000, total);
        limitTip.textContent = `当前列表 ${total} 项，AI筛选仅对前 ${maxLimit} 项进行筛选`;
      }
    }
    function applyDeviceNameAiFilter() {
      const pop = $('#deviceNameFilterPopup'); if (!pop) return;
      const input = pop.querySelector('#deviceNameAiInput');
      const inlineText = pop.querySelector('.ai-inline-text');
      const query = input ? input.value.trim() : '';
      if (!query) { showToast('请输入AI筛选条件', 'warn'); return; }
      pushDeviceNameAiHistory(query);
      resetDeviceNameAiState({ keepQuery: true });
      pop.classList.add('ai-running');
      if (inlineText) inlineText.textContent = 'AI筛选最多能筛选前1w项';
      setDeviceNameAiProcessSteps([{ text: `开始分析用户筛选需求：${query}` }]);
      deviceNameAiTimers.push(setTimeout(() => {
        if (!pop.classList.contains('ai-running')) return;
        if (inlineText) inlineText.textContent = '筛选指令最多支持500字';
        setDeviceNameAiProcessSteps([
          { text: `开始分析用户筛选需求：${query}` },
          { text: '已确定筛选策略' },
          { text: '开始执行该筛选策略流程', loading: true }
        ]);
      }, 700));
      deviceNameAiTimers.push(setTimeout(() => {
        if (!pop.classList.contains('ai-running')) return;
        renderDeviceNameAiResults(getAiMatchedDeviceNames(query));
        pop.classList.remove('ai-running');
        pop.classList.add('ai-result-ready');
      }, 1400));
    }
    function refreshDeviceNameAiExamples() {
      const pop = $('#deviceNameFilterPopup'); if (!pop) return;
      const list = pop.querySelector('#deviceNameAiExamples'); if (!list) return;
      const examples = [
        ['排除筛选', '排除包含“维修”的设备'], ['前缀匹配', '筛选以“下料”开头的设备'],
        ['包含匹配', '筛选包含“设备”的设备名称'], ['工序筛选', '筛选可用于钻孔的设备'], ['产线筛选', '筛选属于产线一的设备']
      ];
      const start = Math.floor(Math.random() * examples.length);
      const picked = [examples[start], examples[(start + 1) % examples.length], examples[(start + 2) % examples.length]];
      list.innerHTML = picked.map(item => `<div class="ai-example-item" data-text="${escapeHtml(item[1])}"><span class="ai-example-icon">✎</span><span><span class="ai-example-prefix">${escapeHtml(item[0])}</span> ${escapeHtml(item[1])}</span></div>`).join('');
      list.querySelectorAll('.ai-example-item[data-text]').forEach(item => {
        item.addEventListener('click', () => applyDeviceNameAiTextToInput(item.dataset.text || ''));
      });
    }
    function openDeviceNameFilterPopup(event) {
      event.stopPropagation();
      const icon = $('#deviceNameFilterIcon');
      let pop = $('#deviceNameFilterPopup');
      if (!pop) {
        pop = document.createElement('div');
        pop.id = 'deviceNameFilterPopup';
        pop.className = 'device-filter-pop';
        pop.innerHTML = `
          <div class="device-filter-inner">
            <div class="filter-tab-bar">
              <button type="button" class="filter-tab active" data-tab="content">按内容</button>
              <button type="button" class="filter-tab" data-tab="ai">AI筛选</button>
              <button type="button" class="filter-tab clear-filter-tab" data-tab="clear"><span class="tab-clear">▽</span>清除筛选</button>
            </div>
            <div class="filter-search-bar">
              <span class="search-doc-icon" title="搜索">
                <svg width="18" height="18" viewBox="0 0 18 18" fill="none" xmlns="http://www.w3.org/2000/svg">
                  <path d="M4 2.5h6.5L14 6v8.5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-11a1 1 0 0 1 1-1Z" stroke="#34496f" stroke-width="1.15"/>
                  <path d="M10.5 2.5V6H14" stroke="#34496f" stroke-width="1.15"/>
                  <circle cx="6.6" cy="10.3" r="2.1" stroke="#2f7bff" stroke-width="1.35"/>
                  <path d="M8.1 11.8l1.8 1.8" stroke="#2f7bff" stroke-width="1.35" stroke-linecap="round"/>
                </svg>
                <span class="search-drop">⌄</span>
              </span>
              <div class="filter-search-input-wrap"><input id="deviceNameFilterSearchInput" class="filter-search-input" placeholder="搜包含任一关键字，空格分隔" autocomplete="off" /></div>
              <button type="button" class="search-sort-btn active" id="deviceNameSortBtn">名称<span>↓</span></button>
            </div>
            <div class="prod-bulk-bar">
              <span class="prod-bulk-link select-all-link" id="deviceNameSelectAll"><span class="bulk-check">✓</span><span class="bulk-all-text">全选</span></span>
              <span class="prod-bulk-link" id="deviceNameInvertSelect">反选</span>
              <span class="prod-bulk-link fuzzy-link" id="deviceNameFuzzySelect"><span class="fuzzy-mark">◆</span>模糊筛选</span>
            </div>
            <div class="device-list-container"></div>
            <div class="ai-filter-panel">
              <div class="ai-query-box">
                <div class="ai-query-edit-row">
                  <input id="deviceNameAiInput" class="ai-query-input" placeholder="请输入筛选条件" autocomplete="off" />
                  <button type="button" class="ai-clear-btn" id="deviceNameAiClear" title="清空">×</button>
                  <button type="button" class="ai-send-btn" id="deviceNameAiSend" title="执行AI筛选" aria-label="执行AI筛选"></button>
                </div>
                <div class="ai-inline-progress">
                  <span class="ai-spinner"></span>
                  <span class="ai-inline-text">AI筛选最多能筛选前1w项</span>
                  <button type="button" class="ai-stop-btn" id="deviceNameAiStopInline">▣ <span>停止</span></button>
                </div>
              </div>
              <div class="ai-example-area">
                <div class="ai-example-head">
                  <span>提示问例</span>
                  <span class="ai-refresh-example" id="deviceNameAiRefresh">↻ <span>换一换</span></span>
                </div>
                <div class="ai-example-list" id="deviceNameAiExamples">
                  <div class="ai-example-item" data-text="排除包含“导出”的项目"><span class="ai-example-icon">✎</span><span><span class="ai-example-prefix">排除筛选</span> 排除包含“导出”的项目</span></div>
                  <div class="ai-example-item" data-text="筛选以“接口”开头的项目"><span class="ai-example-icon">✎</span><span><span class="ai-example-prefix">前缀匹配</span> 筛选以“接口”开头的项目</span></div>
                  <div class="ai-example-item" data-text="筛选包含“PDA”的项目"><span class="ai-example-icon">✎</span><span><span class="ai-example-prefix">包含匹配</span> 筛选包含“PDA”的项目</span></div>
                </div>
                <div class="ai-history-area">
                  <div class="ai-history-head">历史记录</div>
                  <div class="ai-history-list" id="deviceNameAiHistoryList"></div>
                </div>
              </div>
              <div class="ai-result-panel">
                <div class="ai-process-panel" id="deviceNameAiProcessPanel"></div>
                <div class="ai-result-head">
                  <span class="prod-bulk-link select-all-link" id="deviceNameAiSelectAll"><span class="bulk-check">✓</span><span class="ai-all-text">全选</span><span class="ai-summary-text" id="deviceNameAiSummary"></span></span>
                  <span class="prod-bulk-link" id="deviceNameAiInvertSelect">反选</span>
                  <span class="ai-result-title">AI筛选结果</span>
                </div>
                <div class="ai-result-list" id="deviceNameAiResultList"></div>
                <div class="ai-note-row"><span>AI 生成的内容仅供参考，请注意甄别</span></div>
                <div class="ai-limit-tip" id="deviceNameAiLimitTip">当前列表 0 项，AI筛选仅对前 0 项进行筛选</div>
                <div class="ai-result-footer">
                  <label class="ai-extra-option locked"><input type="checkbox" id="deviceNameAiExtraCol" checked disabled />AI筛选结果标识</label>
                  <div class="ai-result-actions">
                    <button type="button" class="filter-btn-sm primary ai-confirm-btn" id="deviceNameAiConfirm">确定</button>
                    <button type="button" class="filter-btn-sm" id="deviceNameAiCancel">取消</button>
                  </div>
                </div>
              </div>
            </div>
            <div class="device-filter-footer">
              <button type="button" class="filter-btn-sm primary" id="deviceNameFilterConfirm">确定</button>
              <button type="button" class="filter-btn-sm" id="deviceNameFilterCancel">取消</button>
            </div>
          </div>
        `;
        (document.querySelector('.content') || document.body).appendChild(pop);
        pop.addEventListener('click', e => e.stopPropagation());
        pop.querySelector('#deviceNameFilterSearchInput').addEventListener('input', e => {
          deviceNamePopupKeyword = e.target.value;
          // 输入筛选条件后，默认把当前搜索结果作为勾选范围，点击确定即可过滤主表。
          tempDeviceNameFilterSet = new Set(getPopupVisibleDeviceNames());
          refreshDeviceNamePopupList();
        });
        pop.querySelector('#deviceNameSortBtn').addEventListener('click', () => {
          if (deviceNamePopupSortField === 'name') deviceNamePopupSortOrder = deviceNamePopupSortOrder === 'asc' ? 'desc' : 'asc';
          else { deviceNamePopupSortField = 'name'; deviceNamePopupSortOrder = 'asc'; }
          refreshDeviceNamePopupList();
        });
        pop.querySelector('#deviceNameSelectAll').addEventListener('click', () => {
          getPopupVisibleDeviceNames().forEach(name => tempDeviceNameFilterSet.add(name));
          refreshDeviceNamePopupList();
        });
        pop.querySelector('#deviceNameInvertSelect').addEventListener('click', () => {
          getPopupVisibleDeviceNames().forEach(name => {
            if (tempDeviceNameFilterSet.has(name)) tempDeviceNameFilterSet.delete(name);
            else tempDeviceNameFilterSet.add(name);
          });
          refreshDeviceNamePopupList();
        });
        pop.querySelector('#deviceNameFuzzySelect').addEventListener('click', () => {
          setDeviceNameFilterMode('ai');
          const aiInput = pop.querySelector('#deviceNameAiInput');
          if (aiInput && deviceNamePopupKeyword.trim()) {
            aiInput.value = deviceNamePopupKeyword.trim();
            updateDeviceNameAiInputState();
          }
        });
        pop.querySelectorAll('.filter-tab').forEach(tab => {
          tab.addEventListener('click', () => {
            const tabName = tab.dataset.tab;
            pop.querySelectorAll('.filter-tab').forEach(t => t.classList.remove('active'));
            tab.classList.add('active');
            if (tabName === 'content') {
              setDeviceNameFilterMode('content');
              deviceNamePopupKeyword = '';
              deviceNamePopupSortField = 'name';
              const input = pop.querySelector('#deviceNameFilterSearchInput');
              if (input) input.value = '';
              tempDeviceNameFilterSet = currentDeviceNameFilterSet === null ? new Set(getDeviceNameItems()) : new Set(currentDeviceNameFilterSet);
              refreshDeviceNamePopupList();
            } else if (tabName === 'ai') {
              setDeviceNameFilterMode('ai');
            } else if (tabName === 'clear') {
              clearDeviceNameFilter();
              closeDeviceFilterPopup();
            } else {
              showToast(`【${tab.textContent.trim()}】为预留筛选入口`, 'warn');
            }
          });
        });
        pop.querySelector('#deviceNameAiInput').addEventListener('input', updateDeviceNameAiInputState);
        pop.querySelector('#deviceNameAiInput').addEventListener('keydown', (e) => { if (e.key === 'Enter') applyDeviceNameAiFilter(); });
        pop.querySelector('#deviceNameAiSend').addEventListener('click', applyDeviceNameAiFilter);
        pop.querySelector('#deviceNameAiClear').addEventListener('click', () => {
          const aiInput = pop.querySelector('#deviceNameAiInput');
          resetDeviceNameAiState({ keepQuery: false });
          if (aiInput) aiInput.focus();
        });
        pop.querySelector('#deviceNameAiRefresh').addEventListener('click', refreshDeviceNameAiExamples);
        pop.querySelector('#deviceNameAiStopInline').addEventListener('click', () => resetDeviceNameAiState({ keepQuery: true }));
        pop.querySelector('#deviceNameAiSelectAll').addEventListener('click', () => {
          pop.querySelectorAll('.ai-device-checkbox').forEach(cb => {
            cb.checked = true;
            tempDeviceNameFilterSet.add(cb.dataset.name);
            const row = cb.closest('.ai-result-item');
            if (row && !row.querySelector('.ai-fit-tag')) row.insertAdjacentHTML('beforeend', '<span class="ai-fit-tag">符合</span>');
          });
          updateDeviceNameAiSummary();
        });
        pop.querySelector('#deviceNameAiInvertSelect').addEventListener('click', () => {
          pop.querySelectorAll('.ai-device-checkbox').forEach(cb => {
            cb.checked = !cb.checked;
            if (cb.checked) tempDeviceNameFilterSet.add(cb.dataset.name); else tempDeviceNameFilterSet.delete(cb.dataset.name);
            const row = cb.closest('.ai-result-item');
            const tag = row.querySelector('.ai-fit-tag');
            if (cb.checked && !tag) row.insertAdjacentHTML('beforeend', '<span class="ai-fit-tag">符合</span>');
            if (!cb.checked && tag) tag.remove();
          });
          updateDeviceNameAiSummary();
        });
        pop.querySelector('#deviceNameFilterConfirm').addEventListener('click', () => {
          const visibleNames = getPopupVisibleDeviceNames();
          const selectedVisible = visibleNames.filter(name => tempDeviceNameFilterSet.has(name));
          if (selectedVisible.length === getDeviceNameItems().length) currentDeviceNameFilterSet = null;
          else currentDeviceNameFilterSet = new Set(selectedVisible);
          currentDeviceNameFilterAiMarked = false;
          currentPage = 1;
          renderFilterTags();
          updateDeviceNameFilterIcon();
          renderTable();
          closeDeviceFilterPopup();
        });
        pop.querySelector('#deviceNameAiConfirm').addEventListener('click', () => {
          const allNames = getDeviceNameItems();
          currentDeviceNameFilterSet = tempDeviceNameFilterSet.size === allNames.length ? null : new Set(tempDeviceNameFilterSet);
          const aiMarkCk = pop.querySelector('#deviceNameAiExtraCol');
          currentDeviceNameFilterAiMarked = currentDeviceNameFilterSet !== null;
          currentPage = 1;
          renderFilterTags();
          updateDeviceNameFilterIcon();
          renderTable();
          closeDeviceFilterPopup();
        });
        pop.querySelector('#deviceNameAiCancel').addEventListener('click', closeDeviceFilterPopup);
        pop.querySelector('#deviceNameFilterCancel').addEventListener('click', closeDeviceFilterPopup);
      }

      const shouldOpen = !pop.classList.contains('open');
      if (!shouldOpen) {
        closeDeviceFilterPopup();
        return;
      }
      deviceNamePopupKeyword = '';
      deviceNamePopupSortField = 'name';
      deviceNamePopupSortOrder = 'asc';
      const input = pop.querySelector('#deviceNameFilterSearchInput');
      if (input) input.value = '';
      tempDeviceNameFilterSet = currentDeviceNameFilterSet === null ? new Set(getDeviceNameItems()) : new Set(currentDeviceNameFilterSet);
      if (tempDeviceNameFilterSet.size === 0) tempDeviceNameFilterSet = new Set(getDeviceNameItems());
      resetDeviceNameAiState({ keepQuery: false });
      const aiInputOpen = pop.querySelector('#deviceNameAiInput');
      if (aiInputOpen) aiInputOpen.value = '';
      const aiExtraCol = pop.querySelector('#deviceNameAiExtraCol');
      if (aiExtraCol) aiExtraCol.checked = true;
      setDeviceNameFilterMode('content');
      updateDeviceNameAiInputState();
      refreshDeviceNameAiExamples();
      renderDeviceNameAiHistory();
      refreshDeviceNamePopupList();
      pop.classList.add('open');
      if (icon) icon.classList.add('popup-open');
      activeDeviceFilterPop = pop;
      positionDeviceFilterPopup();
    }

    function getFilteredDevices() {
      const keyword = $('#searchInput').value.trim().toLowerCase();
      return devices.filter(item => {
        if (currentDeviceNameFilterSet !== null && !currentDeviceNameFilterSet.has(item.name)) return false;
        if (!keyword) return true;
        const text = [item.code, item.name, item.status, item.line, item.workArea || '未单独划分', ...item.processes].join(' ').toLowerCase();
        return text.includes(keyword);
      }).sort((a,b)=>{
        const areaA=(a.workArea||'').trim(),areaB=(b.workArea||'').trim();
        if(!areaA&&areaB)return 1;
        if(areaA&&!areaB)return -1;
        const areaCompare=areaA.localeCompare(areaB,'zh-CN',{numeric:true,sensitivity:'base'});
        return areaCompare||String(a.code).localeCompare(String(b.code),'zh-CN',{numeric:true,sensitivity:'base'});
      });
    }

    function visiblePages(totalPages) {
      if (totalPages <= 7) return Array.from({ length: totalPages }, (_, i) => i + 1);
      if (currentPage <= 4) return [1, 2, 3, 4, 5, 'ellipsis-right', totalPages];
      if (currentPage >= totalPages - 3) return [1, 'ellipsis-left', totalPages - 4, totalPages - 3, totalPages - 2, totalPages - 1, totalPages];
      return [1, 'ellipsis-left', currentPage - 2, currentPage - 1, currentPage, currentPage + 1, currentPage + 2, 'ellipsis-right', totalPages];
    }

    function renderPageItem(item) {
      if (typeof item === 'string') return '<span class="page-ellipsis">•••</span>';
      return `<button class="page-btn ${item === currentPage ? 'active' : ''}" data-page="${item}">${item}</button>`;
    }

    function countDeviceStatus(list = devices) {
      return list.reduce((acc, item) => {
        acc[item.status] = (acc[item.status] || 0) + 1;
        return acc;
      }, { '开机': 0, '维修': 0, '关机': 0 });
    }

    function renderTable() {
      const filtered = getFilteredDevices();
      const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
      if (currentPage > totalPages) currentPage = totalPages;
      const start = (currentPage - 1) * pageSize;
      const pageRows = filtered.slice(start, start + pageSize);
      const tbody = $('#deviceTbody');
      if (!pageRows.length) {
        tbody.innerHTML = '<tr class="empty-row"><td colspan="8">暂无设备，可点击“新增”手动录入</td></tr>';
      } else {
        tbody.innerHTML = pageRows.map((item, idx) => `
          <tr data-code="${escapeHtml(item.code)}">
            <td class="col-check"><input type="checkbox" class="table-check row-device-check" data-code="${escapeHtml(item.code)}"></td>
            <td class="col-seq">${start + idx + 1}</td>
            <td class="device-code">${escapeHtml(item.code)}</td>
            <td>${escapeHtml(item.name)}</td>
            <td>
              <div class="status-toggle-group" data-code="${escapeHtml(item.code)}">
              <button type="button" class="status-btn online ${item.status === '开机' ? 'active' : ''}" data-status="开机" ${item.__statusSaving ? 'disabled' : ''}>开机</button>
              <button type="button" class="status-btn offline ${item.status === '关机' ? 'active' : ''}" data-status="关机" ${item.__statusSaving ? 'disabled' : ''}>关机</button>
              <button type="button" class="status-btn repair ${item.status === '维修' ? 'active' : ''}" data-status="维修" ${item.__statusSaving ? 'disabled' : ''}>维修</button>
              </div>
            </td>
            <td>${item.workshopBindingStatus==='active'?escapeHtml(item.line):`<span title="原记录：${escapeHtml(item.line||'未配置')}">待配置</span>`}</td>
            <td>${dimensionRangeSummaryHtml(item.dimensionRange)}</td>
            <td><div class="proc-tags">${processTagsHtml(item)}</div></td>
          </tr>
        `).join('');
      }
      $('#searchMeta').textContent = `当前显示 ${pageRows.length} 台`;
      renderFilterTags();
      updateDeviceNameFilterIcon();
      const statusCount = countDeviceStatus(devices);
      $('#pagerTotal').textContent = devices.length;
      $('#pagerOnline').textContent = statusCount['开机'] || 0;
      $('#pagerRepair').textContent = statusCount['维修'] || 0;
      $('#pagerOffline').textContent = statusCount['关机'] || 0;
      $('#pageSizeSelect').value = String(pageSize);
      $('#pageJumpInput').value = currentPage;
      const pageButtons = $('#pagerButtons');
      pageButtons.innerHTML = `
        <button class="page-btn ${currentPage === 1 ? 'disabled' : ''}" data-page="prev">‹</button>
        ${visiblePages(totalPages).map(renderPageItem).join('')}
        <button class="page-btn ${currentPage === totalPages ? 'disabled' : ''}" data-page="next">›</button>
      `;
      updateSelectAllDevices(pageRows);
      bindTableEvents(totalPages, pageRows);
      updateEditButton();
    }

    function updateSelectAllDevices(pageRows) {
      const allBox = $('#selectAllDevices');
      if (!allBox) return;
      const pageCodes = pageRows.map(item => item.code);
      allBox.checked = pageCodes.length > 0 && pageCodes.every(code => selectedDevices.has(code));
      allBox.indeterminate = pageCodes.some(code => selectedDevices.has(code)) && !allBox.checked;
    }

    function bindTableEvents(totalPages, pageRows) {
      const allBox = $('#selectAllDevices');
      if (allBox) {
        allBox.onchange = () => {
          const pageCodes = pageRows.map(item => item.code);
          if (allBox.checked) pageCodes.forEach(code => selectedDevices.add(code));
          else pageCodes.forEach(code => selectedDevices.delete(code));
          updateSelectAllDevices(pageRows);
          $$('.row-device-check').forEach(cb => { cb.checked = selectedDevices.has(cb.dataset.code); });
          updateEditButton();
        };
      }
      $$('.row-device-check').forEach(cb => {
        cb.checked = selectedDevices.has(cb.dataset.code);
        cb.addEventListener('change', () => {
          if (cb.checked) selectedDevices.add(cb.dataset.code);
          else selectedDevices.delete(cb.dataset.code);
          updateSelectAllDevices(pageRows);
          updateEditButton();
        });
      });
      $$('.status-toggle-group .status-btn').forEach(btn => {
        btn.addEventListener('click', async () => {
          const group = btn.closest('.status-toggle-group');
          const item = devices.find(d => d.code === group.dataset.code);
          if (!item) return;
          const nextStatus = btn.dataset.status;
          if (item.status === nextStatus) return;
          if (item.__statusSaving) return;
          const previousStatus = item.status;
          item.__statusSaving = true;
          item.status = nextStatus;
          renderTable();
          try {
            await persistResource(item);
            showToast(`设备 ${item.code} 状态已保存为：${item.status}`, 'success');
          } catch (error) {
            item.status = previousStatus;
            showToast(error.message || '设备状态保存失败', 'warn');
          }
          delete item.__statusSaving;
          renderTable();
        });
      });
      $$('.process-binding-link').forEach(btn => btn.addEventListener('click', () => {
        const item=devices.find(device=>device.code===btn.dataset.deviceCode);
        if(item) openProcessBindingDrawer(item,btn.dataset.processName,btn.dataset.processCode);
      }));
      $('#deviceTbody').querySelectorAll('tr[data-code]').forEach(row => {
        row.addEventListener('dblclick', event => {
          if (event.target.closest('button,input,select,textarea,a,label,[role="button"]')) return;
          const code = row.dataset.code;
          const item = code ? devices.find(device => device.code === code) : null;
          if (item) openSingleEditDrawer(item);
        });
      });
      $$('.page-btn').forEach(btn => btn.addEventListener('click', () => {
        if (btn.classList.contains('disabled')) return;
        const target = btn.dataset.page;
        if (target === 'prev') currentPage = Math.max(1, currentPage - 1);
        else if (target === 'next') currentPage = Math.min(totalPages, currentPage + 1);
        else currentPage = Number(target);
        renderTable();
      }));
    }

    function drawerStatusButtonsHtml(status = '') {
      return `
        <div class="drawer-status-row" id="drawerStatusRow">
          <button type="button" class="status-btn online ${status === '开机' ? 'active' : ''}" data-status="开机">开机</button>
          <button type="button" class="status-btn offline ${status === '关机' ? 'active' : ''}" data-status="关机">关机</button>
          <button type="button" class="status-btn repair ${status === '维修' ? 'active' : ''}" data-status="维修">维修</button>
        </div>`;
    }

    function lineSelectHtml(value = '', allowBlank = false) {
      const lines=[...new Set([...workshopOptions,value].filter(Boolean))];
      return `<select class="drawer-select" id="drawerLine"><option value="">${allowBlank?'不修改':'请选择所属车间'}</option>${lines.map(line=>`<option value="${escapeHtml(line)}" ${line===value?'selected':''}>${escapeHtml(line)}</option>`).join('')}</select>`;
    }

    function workAreaSelectHtml(value = '') {
      const areas=workAreas.filter(area=>area.status==='启用'||area.name===value);
      return `<select class="drawer-select" id="drawerWorkArea"><option value="">未单独划分（按所属车间管理）</option>${areas.map(area=>`<option value="${escapeHtml(area.name)}" ${area.name===value?'selected':''}>${escapeHtml(area.name)}${area.status==='停用'?'（已停用）':''}</option>`).join('')}</select>`;
    }

    function compatibleDevicesHtml(area,currentCode='',selected=[],allowed=true) {
      if(!allowed)return '<div class="compatible-empty">当前设备设置为“不允许被兼顾”，无需选择可兼顾设备。</div>';
      if(!area)return '<div class="compatible-empty">请先选择设备所在区域，再选择该区域内可兼顾的设备。</div>';
      const selectedSet=new Set(selected||[]),candidates=devices.filter(item=>item.code!==currentCode&&item.workArea===area&&item.concurrentAllowed!==false);
      if(!candidates.length)return '<div class="compatible-empty">当前区域内没有其他允许被兼顾的设备。</div>';
      return `<div class="compatible-picker"><div class="compatible-picker-toolbar"><div class="compatible-search"><span>⌕</span><input id="compatibleDeviceSearch" placeholder="搜索设备名称、编码或工序"></div><button type="button" id="compatibleSelectVisible">全选筛选结果</button><button type="button" id="compatibleClearAll">清空</button><em id="compatibleSelectedCount">已选0台</em></div><div class="compatible-device-grid">${candidates.map(item=>`<label class="compatible-device-item" data-search="${escapeHtml(`${item.code} ${item.name} ${item.processes.join(' ')}`.toLowerCase())}"><input class="compatible-device-check" type="checkbox" value="${escapeHtml(item.code)}" ${selectedSet.has(item.code)?'checked':''}><span><b>${escapeHtml(item.name)}</b><small>${escapeHtml(item.code)} · ${escapeHtml(item.processes.join('、'))}</small></span></label>`).join('')}</div><div class="compatible-no-result" id="compatibleNoResult">没有匹配的同区域设备</div></div>`;
    }

    function bindCompatibleListActions(){
      const search=$('#compatibleDeviceSearch'),selectVisible=$('#compatibleSelectVisible'),clear=$('#compatibleClearAll'),count=$('#compatibleSelectedCount'),empty=$('#compatibleNoResult');if(!search)return;
      const items=()=>$$('.compatible-device-item'),checks=()=>$$('.compatible-device-check');
      const update=()=>{if(count)count.textContent=`已选${checks().filter(x=>x.checked).length}台`};
      search.addEventListener('input',()=>{const q=search.value.trim().toLowerCase();let visible=0;items().forEach(item=>{const show=!q||item.dataset.search.includes(q);item.hidden=!show;if(show)visible++});if(empty)empty.style.display=visible?'none':'flex'});
      selectVisible.addEventListener('click',()=>{items().filter(item=>!item.hidden).forEach(item=>{item.querySelector('input').checked=true});update()});
      clear.addEventListener('click',()=>{checks().forEach(input=>input.checked=false);update()});
      checks().forEach(input=>input.addEventListener('change',update));update();
    }

    function bindCompatibilityEditor(currentCode='',selected=[]) {
      const area=$('#drawerWorkArea'),allowed=$('#drawerConcurrentAllowed'),box=$('#drawerCompatibleDevices');if(!area||!allowed||!box)return;
      const renderWith=(values)=>{box.innerHTML=compatibleDevicesHtml(area.value,currentCode,values,allowed.value==='true');bindCompatibleListActions()};
      const render=()=>{const checked=$$('.compatible-device-check:checked').map(x=>x.value);renderWith(checked.length?checked:selected)};
      area.addEventListener('change',()=>renderWith([]));
      allowed.addEventListener('change',render);render();
    }

    function saveCompatibleRelations(code,nextCodes,area,allowed) {
      devices.forEach(item=>{item.compatibleDevices=(item.compatibleDevices||[]).filter(other=>other!==code)});
      const current=devices.find(item=>item.code===code);if(!current)return;
      const valid=allowed?[...new Set(nextCodes)].filter(otherCode=>{const other=devices.find(item=>item.code===otherCode);return other&&other.workArea===area&&other.concurrentAllowed!==false}):[];
      current.compatibleDevices=valid;
      valid.forEach(otherCode=>{const other=devices.find(item=>item.code===otherCode);if(other&&!other.compatibleDevices.includes(code))other.compatibleDevices.push(code)});
    }

    function processCheckboxHtml(selected = [], mode = 'single', priorities = {}) {
      const selectedSet = new Set(selected || []);
      const catalog=Array.isArray(window.BZProcessCatalog)&&window.BZProcessCatalog.length?window.BZProcessCatalog:allProcessOptions.map(name=>({name,code:processCodeByName.get(name)||name}));
      return `<div class="process-picker" id="drawerProcesses" data-mode="${mode}"><div class="process-picker-toolbar"><div class="process-picker-search"><span>⌕</span><input class="process-picker-search-input" placeholder="搜索工序名称或工序编码"></div><button type="button" class="process-select-visible">全选筛选结果</button><button type="button" class="process-clear-all">清空</button><em class="process-selected-count">已选0项</em></div><div class="process-picker-grid">${catalog.map((entry,index)=>{const proc=entry.name||entry.c_process_name,code=entry.code||entry.c_process_code||processCodeByName.get(proc)||`OP-${String(index+1).padStart(3,'0')}`,checked=selectedSet.has(code),priority=checked?(Number(priorities?.[code] ?? priorities?.[proc])||0):0;return `<div class="drawer-check-item process-picker-item" data-search="${escapeHtml(`${proc} ${code}`.toLowerCase())}"><label><input type="checkbox" value="${escapeHtml(code)}" ${checked?'checked':''}><span class="process-binding-picker-link" role="button" tabindex="0" data-process-name="${escapeHtml(proc)}" data-process-code="${escapeHtml(code)}" data-process-selected="${checked?'true':'false'}" data-full-text="${escapeHtml(`${proc} · 工序编码 ${code}`)}" title="点击配置该设备工艺的标准节拍和准备时间"><b>${escapeHtml(proc)}</b><small>${escapeHtml(code)}</small></span></label><select class="process-priority-select level-${priority}" data-proc="${escapeHtml(code)}" ${checked?'':'disabled'} title="设备工序优先级"><option value="1" ${priority===1?'selected':''}>1级</option><option value="2" ${priority===2?'selected':''}>2级</option><option value="3" ${priority===3?'selected':''}>3级</option><option value="0" ${priority===0?'selected':''}>普通</option></select></div>`}).join('')}</div><div class="process-picker-empty">没有匹配的工序</div></div>`;
    }

    function bindProcessPickerActions(){
      const picker=$('#drawerProcesses');if(!picker)return;const search=picker.querySelector('.process-picker-search-input'),selectVisible=picker.querySelector('.process-select-visible'),clear=picker.querySelector('.process-clear-all'),count=picker.querySelector('.process-selected-count'),empty=picker.querySelector('.process-picker-empty');
      const items=()=>Array.from(picker.querySelectorAll('.process-picker-item')),checks=()=>Array.from(picker.querySelectorAll('.process-picker-item input'));
      const update=()=>{const selectedCount=checks().filter(x=>x.checked).length,rankable=selectedCount>1;checks().forEach(input=>{const select=input.closest('.process-picker-item').querySelector('.process-priority-select'),normalOption=select.querySelector('option[value="0"]');select.disabled=!input.checked||!rankable;if(!input.checked||!rankable)select.value='0';normalOption.textContent=input.checked&&!rankable?'普通（无需排序）':'普通';select.className=`process-priority-select level-${select.value}${input.checked&&!rankable?' no-rank':''}`;select.title=input.checked&&!rankable?'仅一道可做工序，无需设置优先级':'设备工序优先级'});const priorityCount=rankable?Array.from(picker.querySelectorAll('.process-priority-select')).filter(select=>Number(select.value)>0).length:0;count.textContent=selectedCount===1?'已选1项 · 仅一道工序，无需排序':`已选${selectedCount}项 · 已设优先级${priorityCount}项`};
      search.addEventListener('input',()=>{const q=search.value.trim().toLowerCase();let visible=0;items().forEach(item=>{const show=!q||item.dataset.search.includes(q);item.hidden=!show;if(show)visible++});empty.style.display=visible?'none':'flex'});
      picker.addEventListener('change', update);
      selectVisible.addEventListener('click', () => {
        for (const item of items()) {
          if (!item.hidden) item.querySelector('input').checked = true;
        }
        picker.dispatchEvent(new Event('change', { bubbles: true }));
      });
      clear.addEventListener('click', () => {
        for (const input of checks()) input.checked = false;
        picker.dispatchEvent(new Event('change', { bubbles: true }));
      });
      update();
    }

    function bindDrawerStatusButtons() {
      const row = $('#drawerStatusRow');
      if (!row) return;
      row.querySelectorAll('.status-btn').forEach(btn => {
        btn.addEventListener('click', () => {
          row.querySelectorAll('.status-btn').forEach(item => item.classList.remove('active'));
          btn.classList.add('active');
        });
      });
    }

    function openDrawerPanel(title, editable = false) {
      $('#deviceDrawer').classList.toggle('process-adaptation-mode',currentDrawerMode==='process-adaptation');
      const titleEl = document.querySelector('.drawer-title');
      if (titleEl) titleEl.textContent = title;
      const repair=window.BZEngineIssues?.target;
      $('#drawerSave').textContent=repair?.kind==='device'?'保存并返回':'保存';
      $('#drawerCancel').textContent=repair?.kind==='device'?'取消并返回':'取消';
      $('#drawerFoot').style.display = editable ? 'flex' : 'none';
      $('#drawerMask').classList.add('open');
      $('#deviceDrawer').classList.add('open');
      $('#deviceDrawer').setAttribute('aria-hidden', 'false');
    }

    function openSingleEditDrawer(item) {
      $('#deviceDrawer').classList.add('full-width');
      currentDrawerMode = 'single';
      currentEditCodes = [item.code];
      $('#drawerContent').className = 'drawer-form-card';
      $('#drawerContent').innerHTML = `
        <div class="drawer-field">
          <div class="drawer-label">设备编码</div>
          <input class="drawer-input drawer-readonly" id="drawerCode" value="${escapeHtml(item.code)}" readonly />
        </div>
        <div class="drawer-field">
          <div class="drawer-label">设备名称</div>
          <input class="drawer-input" id="drawerName" value="${escapeHtml(item.name)}" />
        </div>
        <div class="drawer-field">
          <div class="drawer-label">当前状态</div>
          ${drawerStatusButtonsHtml(item.status)}
        </div>
        <div class="drawer-field">
          <div class="drawer-label">所属车间</div>
          ${lineSelectHtml(item.line)}
        </div>
        <div class="drawer-field full">
          <div class="drawer-label">可做工序</div>
          ${processCheckboxHtml(deviceProcessCodes(item), 'single', item.processPriorities||{})}
        </div>
        ${dimensionRangeEditorHtml(item)}`;
      bindDrawerStatusButtons();
      bindCompatibilityEditor(item.code,item.compatibleDevices||[]);
      bindProcessPickerActions();
      $$('.process-binding-picker-link').forEach(link=>{
        const open=event=>{
          event.preventDefault();event.stopPropagation();
          const checkbox=link.closest('.process-picker-item')?.querySelector('input[type="checkbox"]');
          if(!checkbox?.checked){showToast('请先勾选该工序，再配置设备节拍和换膜时间','warn');return}
          openProcessBindingDrawer(item,link.dataset.processName,link.dataset.processCode);
        };
        link.addEventListener('click',open);
        link.addEventListener('keydown',event=>{if(event.key==='Enter'||event.key===' '){open(event)}});
      });
      openDrawerPanel('修改设备', true);
    }

    function openProcessBindingDrawer(item, processName, processCodeOverride='') {
      const processCode=processCodeOverride||processCodeByName.get(processName)||processName;
      const binding=(item.processBindings||[]).find(item=>item.processCode===processCode);
      const prepPending=binding?.bindingData?.prepPending===true;
      const waitHours=binding?.bindingData?.processWaitHours ?? 24;
      currentDrawerMode='process-binding';
      currentEditCodes=[item.code];
      currentProcessBindingEdit={bindingId:binding?.bindingId||'',revision:binding?.revision,processCode,processName,prepPending};
      $('#deviceDrawer').classList.add('full-width');
      $('#drawerContent').className='drawer-form-card';
      $('#drawerContent').innerHTML=`
        <div class="drawer-field"><div class="drawer-label">设备</div><input class="drawer-input drawer-readonly" value="${escapeHtml(item.name)} · ${escapeHtml(item.code)}" readonly></div>
        <div class="drawer-field"><div class="drawer-label">绑定工序</div><input class="drawer-input drawer-readonly" value="${escapeHtml(processName)} · ${escapeHtml(processCode)}" readonly></div>
        <div class="drawer-field"><div class="drawer-label">标准节拍</div><input class="drawer-input" id="bindingStandardTakt" type="number" min="0" step="0.01" value="${binding?.standardTakt ?? ''}" placeholder="${prepPending?'待填':'请输入设备在该工序的标准节拍'}"></div>
        <div class="drawer-field"><div class="drawer-label">节拍单位</div><select class="drawer-select" id="bindingTaktUnit"><option value="piece/hour" ${(binding?.taktUnit||'piece/hour')==='piece/hour'?'selected':''}>件/小时</option><option value="minute" ${(binding?.taktUnit||'')==='minute'?'selected':''}>分钟/件</option><option value="hour" ${(binding?.taktUnit||'')==='hour'?'selected':''}>小时/件</option></select></div>
        <div class="drawer-field"><div class="drawer-label">设备换膜时间（分钟）</div><input class="drawer-input" id="bindingPrepMinutes" type="number" min="0" step="0.01" value="${prepPending?'':Number(binding?.prepMinutes||0)}" placeholder="${prepPending?'待填':'请输入分钟数'}"></div>
        <div class="drawer-field"><div class="drawer-label" id="bindingProcessWaitLabel">工艺等待时间（小时）</div><input class="drawer-input" id="bindingProcessWaitHours" aria-labelledby="bindingProcessWaitLabel" type="number" min="0" step="any" value="${escapeHtml(waitHours)}" placeholder="默认 24 小时" title="前道工序完工后，到此工序开始生产前的最短等待时间"></div>
        ${dimensionRangeEditorHtml(item)}
        <div class="drawer-field full"><div class="drawer-field-tip">开班首项任务免计工序准备和换膜时间。班中或加班换膜时，两项用时相加。</div></div>`;
      $('#drawerContent').dataset.edited='';
      openDrawerPanel('编辑设备工艺参数',true);
      setTimeout(()=>$('#bindingStandardTakt')?.focus(),0);
    }

    async function openDeviceConfiguration(target) {
      await hydrateBackendDevices(true);
      if (!$('#device.show')) return false;
      const code = target.processCode;
      const openBinding = item => {
        const bindingCode = target.bindingProcessCode || bindingCodeForRoute(item, code) || code;
        openProcessBindingDrawer(item, processNameForCode(bindingCode), bindingCode);
      };
      if (target.id || target.code) {
        const item = devices.find(item => item.id === target.id || item.code === (target.code || target.id));
        if (!item) throw new Error('该机台已移出设备台账，请重新校验');
        if (target.tab === 'takt' && code) openBinding(item);
        else openSingleEditDrawer(item);
      } else {
        if (!code) throw new Error('缺少工序编码，无法绑定机台');
        currentDrawerMode = 'select-process-device';
        currentEditCodes = [];
        $('#deviceDrawer').classList.add('full-width');
        $('#drawerContent').className = 'drawer-form-card';
        $('#drawerContent').innerHTML = `<div class="drawer-field full"><label class="drawer-label" for="repairProcessDevice">为 ${escapeHtml(target.processName || code)} 选择机台</label>
          <select class="drawer-select" id="repairProcessDevice"><option value="">请选择机台</option>${devices.map(item => `<option value="${escapeHtml(item.code)}">${escapeHtml(item.name)} · ${escapeHtml(item.code)}</option>`).join('')}</select></div>
          <button type="button" class="outline" id="repairAddDevice">新增设备</button>`;
        $('#repairProcessDevice').onchange = event => {
          const item = devices.find(device => device.code === event.target.value);
          if (item) openBinding(item);
        };
        $('#repairAddDevice').onclick = () => {
          openAddDrawer();
          const option = $$('#drawerProcesses input[type="checkbox"]').find(input => input.value === code);
          if (option && !option.checked) option.click();
        };
        openDrawerPanel('配置工序机台', false);
      }
      return true;
    }
    window.BZDevicePage = {openConfiguration: openDeviceConfiguration};

    function getNextDeviceCode() {
      const maxNo = devices.reduce((max, item) => {
        const match = String(item.code || '').match(/^EQ(\d+)$/);
        return match ? Math.max(max, Number(match[1]) || 0) : max;
      }, 0);
      return 'EQ' + String(maxNo + 1).padStart(4, '0');
    }

    function openAddDrawer() {
      $('#deviceDrawer').classList.add('full-width');
      currentDrawerMode = 'add';
      currentEditCodes = [];
      $('#drawerContent').className = 'drawer-form-card';
      $('#drawerContent').innerHTML = `
        <div class="drawer-field">
          <div class="drawer-label">设备编码</div>
          <input class="drawer-input" id="drawerCode" value="${escapeHtml(getNextDeviceCode())}" />
        </div>
        <div class="drawer-field">
          <div class="drawer-label">设备名称</div>
          <input class="drawer-input" id="drawerName" placeholder="请输入设备名称" />
        </div>
        <div class="drawer-field">
          <div class="drawer-label">当前状态</div>
          ${drawerStatusButtonsHtml('开机')}
        </div>
        <div class="drawer-field">
          <div class="drawer-label">所属车间</div>
          ${lineSelectHtml(workshopOptions[0]||'')}
        </div>
        <div class="drawer-field full">
          <div class="drawer-label">可做工序</div>
          ${processCheckboxHtml([], 'add', [])}
        </div>
        ${dimensionRangeEditorHtml()}`;
      bindDrawerStatusButtons();
      bindCompatibilityEditor('',[]);
      bindProcessPickerActions();
      const workshopSelect=$('#drawerLine');
      workshopSelect.dataset.userSelected='false';
      workshopSelect.addEventListener('change',()=>{workshopSelect.dataset.userSelected='true'});
      $('#drawerProcesses').addEventListener('change',()=>{
        if(workshopSelect.dataset.userSelected==='true')return;
        const selectedNames=$$('#drawerProcesses input:checked').map(input=>input.value);
        const defaults=[...new Set(selectedNames.map(name=>processCatalog.find(p=>p.c_process_name===name)?.c_workshop_code).filter(Boolean))];
        if(defaults.length===1&&workshopOptions.includes(defaults[0]))workshopSelect.value=defaults[0];
      });
      openDrawerPanel('新增设备', true);
      setTimeout(() => $('#drawerName')?.focus(), 0);
    }

    function selectedCodesBoxHtml(items) {
      const codeText = items.map(item => item.code).join('；');
      return `
        <div class="drawer-field full">
          <div class="drawer-label">设备编码</div>
          <textarea class="drawer-textarea drawer-readonly codes-line" readonly wrap="off">${escapeHtml(codeText)}</textarea>
        </div>`;
    }

    function renderBatchLineSelect(value = '') {
      return `<select class="drawer-select batch-line">
        ${linePool.map(line => `<option value="${escapeHtml(line)}" ${line === value ? 'selected' : ''}>${escapeHtml(line)}</option>`).join('')}
      </select>`;
    }
    function renderBatchAreaSelect(value = '',keepOption=false) {
      const areas=workAreas.filter(area=>area.status==='启用'||area.name===value);
      return `<select class="drawer-select batch-area">${keepOption?'<option value="__KEEP__">不修改</option>':''}<option value="" ${!keepOption&&!value?'selected':''}>未单独划分</option>${areas.map(area=>`<option value="${escapeHtml(area.name)}" ${area.name===value?'selected':''}>${escapeHtml(area.name)}${area.status==='停用'?'（已停用）':''}</option>`).join('')}</select>`;
    }
    function renderBatchConcurrentSelect(value=true,keepOption=false){return `<select class="drawer-select batch-concurrent">${keepOption?'<option value="__KEEP__">不修改</option>':''}<option value="true" ${!keepOption&&value!==false?'selected':''}>允许</option><option value="false" ${!keepOption&&value===false?'selected':''}>不允许</option></select>`}

    function renderBatchEditDrawer(items) {
      currentDrawerMode = 'batch-uniform';
      currentEditCodes = items.map(item => item.code);
      $('#deviceDrawer').classList.add('full-width');
      $('#drawerContent').className = 'drawer-form-card batch-drawer-form';
      $('#drawerContent').innerHTML = `
          ${selectedCodesBoxHtml(items)}
          <div class="drawer-field">
            <div class="drawer-label">当前状态</div>
            ${drawerStatusButtonsHtml('')}
          </div>
          <div class="drawer-field">
            <div class="drawer-label">所属车间</div>
            ${lineSelectHtml('', true)}
          </div>
          <div class="drawer-field full">
            <div class="drawer-label">可做工序</div>
            ${processCheckboxHtml([], 'batch')}
            <div class="drawer-help">统一改时，未选择的字段保持原值；勾选工序后会替换可做工序及其普通/1级/2级/3级优先级。</div>
          </div>
        `;
      bindDrawerStatusButtons();
      bindProcessPickerActions();
    }

    function areaDeviceCount(name){return devices.filter(item=>item.workArea===name).length}
    function getNextAreaCode(){let no=1;const used=new Set([...workAreas.map(area=>area.code),...$$('.area-code').map(input=>input.value.trim())]);while(used.has(`AREA-${String(no).padStart(3,'0')}`))no++;return `AREA-${String(no).padStart(3,'0')}`}
    function areaRowHtml(area,isNew=false){return `<tr class="area-master-row" data-original-name="${escapeHtml(isNew?'':area.name)}"><td><input class="drawer-input area-code ${isNew?'':'drawer-readonly'}" value="${escapeHtml(area.code)}" ${isNew?'':'readonly'}></td><td><input class="drawer-input area-name" value="${escapeHtml(area.name)}" placeholder="请输入区域名称"></td><td><select class="drawer-select area-status"><option value="启用" ${area.status==='启用'?'selected':''}>启用</option><option value="停用" ${area.status==='停用'?'selected':''}>停用</option></select></td><td class="area-device-count">${isNew?'0':areaDeviceCount(area.name)} 台</td><td><button type="button" class="area-delete-btn">删除</button></td></tr>`}
    function bindAreaMasterActions(){
      $('#areaAddRow')?.addEventListener('click',()=>{const body=$('#areaMasterBody');body.insertAdjacentHTML('beforeend',areaRowHtml({code:getNextAreaCode(),name:'',status:'启用'},true));body.lastElementChild?.querySelector('.area-name')?.focus();bindAreaDeleteButtons()});bindAreaDeleteButtons();
    }
    function bindAreaDeleteButtons(){$$('.area-delete-btn').forEach(btn=>{btn.onclick=()=>{const row=btn.closest('.area-master-row'),original=row?.dataset.originalName||'';if(original&&areaDeviceCount(original)>0){showToast(`区域“${original}”仍有设备引用，不能删除`,'warn');return}row?.remove()}})}
    function openAreaManager(){
      currentDrawerMode='area-master';currentEditCodes=[];$('#deviceDrawer').classList.add('full-width');$('#drawerContent').className='area-master-card';$('#drawerContent').innerHTML=`<div class="area-master-head"><div><b>设备区域资料</b><p>用于维护设备当前所在的U形工作站或作业区域；设备修改和批量修改页面均从这里选择。</p></div><button type="button" class="op-btn area-add-btn" id="areaAddRow">＋ 新增区域</button></div><div class="area-master-table-wrap"><table class="area-master-table"><thead><tr><th>区域编码</th><th>区域名称</th><th>状态</th><th>引用设备</th><th>操作</th></tr></thead><tbody id="areaMasterBody">${workAreas.map(area=>areaRowHtml(area)).join('')}</tbody></table></div><div class="area-master-note">规则：被设备引用的区域不能停用或删除；区域改名会同步更新已关联设备。</div>`;bindAreaMasterActions();openDrawerPanel('区域管理',true)
    }

    async function saveAreaMaster(){
      const rows=$$('.area-master-row'),next=[],codes=new Set(),names=new Set(),renames=[];
      for(const row of rows){const code=row.querySelector('.area-code').value.trim(),name=row.querySelector('.area-name').value.trim(),status=row.querySelector('.area-status').value,original=row.dataset.originalName||'';if(!code||!name){showToast('区域编码和区域名称不能为空','warn');return false}if(codes.has(code)||names.has(name)){showToast('区域编码和区域名称不能重复','warn');return false}if(original&&areaDeviceCount(original)>0&&status==='停用'){showToast(`区域“${original}”仍有设备引用，不能停用`,'warn');return false}codes.add(code);names.add(name);next.push({code,name,status});if(original&&original!==name)renames.push([original,name])}
      for(const area of workAreas){if(!next.some(item=>item.code===area.code)&&areaDeviceCount(area.name)>0){showToast(`区域“${area.name}”仍有设备引用，不能删除`,'warn');return false}}
      if(backendActive()){
        try{
          await window.BZApi.request('/aps/resource-areas/sync',{method:'POST',body:JSON.stringify({
            items:next.map(item=>({id:item.code,code:item.code,name:item.name,status:item.status})),
            resourceUpdates:renames.flatMap(([oldName,newName])=>devices.filter(item=>item.workArea===oldName).map(item=>({resourceCode:item.code,workArea:newName})))
          })});
        }catch(error){showToast(error.message||'设备区域资料保存失败','warn');return false;}
      }
      renames.forEach(([oldName,newName])=>devices.forEach(item=>{if(item.workArea===oldName)item.workArea=newName}));workAreas=next;showToast('设备区域资料已保存','success');return true;
    }

    function openBatchEditDrawer(items) {
      renderBatchEditDrawer(items, 'uniform');
      openDrawerPanel('批量修改设备', true);
    }

    function openEditDrawer() {
      const selected = getSelectedDeviceItems();
      if (selected.length === 0) {
        showToast('请先选中需要修改的设备', 'warn');
        return;
      }
      if (selected.length === 1) openSingleEditDrawer(selected[0]);
      else openBatchEditDrawer(selected);
    }

    function processAdaptationRows(keyword=''){
      const q=keyword.trim().toLowerCase();const catalog=Array.isArray(window.BZProcessCatalog)&&window.BZProcessCatalog.length?window.BZProcessCatalog.map(x=>({name:x.name||x.c_process_name,code:x.code||x.c_process_code})):allProcessOptions.map(name=>({name,code:processCodeByName.get(name)||name}));return catalog.map(entry=>{const proc=entry.name,workshop=processCatalog.find(p=>p.c_process_code===entry.code)?.c_workshop_code||'',available=devices.filter(item=>bindingCodeForRoute(item,entry.code)&&item.status==='开机').sort((a,b)=>(processPriority(a,bindingCodeForRoute(a,entry.code),proc)||99)-(processPriority(b,bindingCodeForRoute(b,entry.code),proc)||99)||a.code.localeCompare(b.code)),preferred=available.filter(item=>processPriority(item,bindingCodeForRoute(item,entry.code),proc)>0),code=entry.code;return {proc,code,workshop,available,preferred}}).filter(row=>!q||`${row.proc} ${row.code} ${row.available.map(item=>`${item.code} ${item.name}`).join(' ')}`.toLowerCase().includes(q));
    }
    function renderProcessAdaptationList(keyword=''){
      const body=$('#processAdaptationBody');if(!body)return;const rows=processAdaptationRows(keyword);body.innerHTML=rows.map(row=>`<tr><td><b>${escapeHtml(row.proc)}</b><small>${row.code}</small></td><td><select class="drawer-select process-workshop-select" data-process-code="${escapeHtml(row.code)}"><option value="">不设默认</option>${workshopOptions.map(w=>`<option ${w===row.workshop?'selected':''}>${w}</option>`).join('')}</select></td><td><span class="adapt-count ${row.available.length?'ok':'missing'}">${row.available.length} 台</span></td><td><div class="adapt-device-tags">${row.available.length?row.available.slice(0,8).map(item=>{const level=processPriority(item,bindingCodeForRoute(item,row.code),row.proc);return `<span class="${level?`priority-${level}`:''}">${level?`P${level} · `:''}${escapeHtml(item.name)}<small>${escapeHtml(item.code)} · ${escapeHtml(item.line||'待配置车间')}</small></span>`}).join(''):'<em>尚未维护可做设备</em>'}${row.available.length>8?`<i>＋${row.available.length-8}</i>`:''}</div></td><td><div class="adapt-device-tags preferred">${row.preferred.length?row.preferred.slice(0,6).map(item=>{const level=processPriority(item,bindingCodeForRoute(item,row.code),row.proc);return `<span class="priority-${level}">P${level} · ${escapeHtml(item.name)}<small>${escapeHtml(item.code)} · ${escapeHtml(item.line||'待配置车间')}</small></span>`}).join(''):'<em>未设置优先级设备</em>'}</div></td><td><span class="adapt-status ${row.available.length?'complete':'pending'}">${row.available.length?'可排产':'待维护'}</span></td></tr>`).join('')||'<tr><td colspan="6" class="adapt-empty">没有匹配的工序或设备</td></tr>';
    }
    function openProcessDeviceAdaptation(){
      currentDrawerMode='process-adaptation';currentEditCodes=[];$('#deviceDrawer').classList.add('full-width');$('#drawerContent').className='process-adaptation-card';$('#drawerContent').innerHTML=`<div class="process-adaptation-head"><div><b>工序设备适配</b><p>工艺路线同步后，系统按设备的“可做工序”反向查询候选设备，并按1级、2级、3级、普通自动排序；优先级为软偏好，不形成硬绑定。</p></div><div class="process-adaptation-search"><span>⌕</span><input id="processAdaptationSearch" placeholder="搜索工序、设备名称或编码"></div></div><div class="process-adaptation-rule"><span>可做工序＝硬约束</span><span>1级 ＞ 2级 ＞ 3级 ＞ 普通</span><span>默认车间可修改；按设备能力匹配，使用设备实际车间日历</span></div><div class="process-adaptation-table-wrap"><table class="process-adaptation-table"><thead><tr><th>同步工序</th><th>新增设备默认车间</th><th>可用数量</th><th>排序后可用设备</th><th>已设优先级设备</th><th>适配状态</th></tr></thead><tbody id="processAdaptationBody"></tbody></table></div>`;renderProcessAdaptationList();$('#processAdaptationSearch')?.addEventListener('input',e=>renderProcessAdaptationList(e.target.value));$('#processAdaptationBody').addEventListener('change',async e=>{
        const select=e.target.closest('.process-workshop-select');if(!select)return;
        select.disabled=true;
        try{await window.BZApi.request(`/aps/process-workshops/${encodeURIComponent(select.dataset.processCode)}`,{method:'PUT',body:JSON.stringify({workshopCode:select.value||null})});await hydrateBackendDevices(true);showToast('默认车间已保存，已有设备归属和排程候选保持不变','success');}
        catch(error){showToast(error.message||'工序车间保存失败','warn');}
        renderProcessAdaptationList($('#processAdaptationSearch')?.value||'');
      });openDrawerPanel('工序设备适配',false)
    }

    async function saveDrawerEdit() {
      if(currentDrawerMode==='area-master'){if(await saveAreaMaster()){closeDrawer();renderTable()}return}
      if(currentDrawerMode==='process-binding'){
        const item=devices.find(device=>device.code===currentEditCodes[0]);
        if(!item||!currentProcessBindingEdit)return;
        const taktValue=$('#bindingStandardTakt')?.value.trim();
        const prepInput=$('#bindingPrepMinutes')?.value.trim()||'';
        const prepValue=currentProcessBindingEdit.prepPending&&prepInput===''?null:Number(prepInput);
        const waitInput=$('#bindingProcessWaitHours');
        const waitHours=waitInput.value.trim()===''?24:Number(waitInput.value);
        const ticket=window.BZEngineIssues?.capture('device',item.code,currentProcessBindingEdit.processCode);
        if(ticket&&window.BZEngineIssues.target.tab==='takt'&&!(Number(taktValue)>0)){
          const input=$('#bindingStandardTakt');input.setCustomValidity('请输入大于 0 的节拍，并选择单位。');
          let error=$('#taktFieldError');if(!error){error=document.createElement('small');error.id='taktFieldError';input.after(error)}
          error.textContent=input.validationMessage;input.focus();input.oninput=()=>{input.setCustomValidity('');error.remove()};return;
        }
        const dimensionResult=readDimensionRange();
        if(taktValue!==''&&(!Number.isFinite(Number(taktValue))||Number(taktValue)<0)){showToast('标准节拍必须是非负数字','warn');return}
        if(prepValue!==null&&(!Number.isFinite(prepValue)||prepValue<0)){showToast('设备换膜时间必须是非负数字','warn');return}
        if(waitInput.validity.badInput||!Number.isFinite(waitHours)||waitHours<0){showToast('工艺等待时间必须是有效的非负小时数','warn');return}
        if(!dimensionResult.valid){showToast(dimensionResult.message,'warn');return}
        const payload={expectedRevision:currentProcessBindingEdit.revision,processCode:currentProcessBindingEdit.processCode,standardTakt:taktValue===''?null:Number(taktValue),taktUnit:$('#bindingTaktUnit')?.value||'piece/hour',prepMinutes:prepValue,processWaitHours:waitHours,dimensionRange:dimensionResult.value};
        try{
          const path=currentProcessBindingEdit.bindingId?`/aps/resources/process-bindings/${encodeURIComponent(currentProcessBindingEdit.bindingId)}`:`/aps/resources/${encodeURIComponent(item.code)}/process-bindings`;
          const result=await window.BZApi.request(path,{method:currentProcessBindingEdit.bindingId?'PUT':'POST',body:JSON.stringify(payload)});
          item.dimensionRange=dimensionResult.value;
          const binding=(item.processBindings||[]).find(x=>x.processCode===currentProcessBindingEdit.processCode);
          if(binding)Object.assign(binding,{standardTakt:result.standardTakt??payload.standardTakt,taktUnit:result.taktUnit||payload.taktUnit,prepMinutes:result.prepMinutes??payload.prepMinutes});
          if(binding)binding.bindingData={...binding.bindingData,processWaitHours:result.processWaitHours??waitHours};
          closeDrawer();window.BZEngineIssues?.saved(ticket);showToast('设备工艺参数已保存','success');
          await hydrateBackendDevices();
        }catch(error){
          const message=error.message||'设备工艺参数保存失败';
          if(ticket){
            let field=$('#bindingSaveError');
            if(!field){field=document.createElement('p');field.id='bindingSaveError';field.setAttribute('role','alert');$('#drawerContent').append(field)}
            field.textContent=message;
            if(error.status===409){const latest=document.createElement('button');latest.textContent='查看最新配置';latest.onclick=()=>openDeviceConfiguration(window.BZEngineIssues.target);field.append(latest)}
          }
          showToast(message,'warn')
        }
        return;
      }
      if (currentDrawerMode === 'add') {
        const code = ($('#drawerCode')?.value || '').trim();
        const name = ($('#drawerName')?.value || '').trim();
        const activeStatus = $('#drawerStatusRow .status-btn.active');
        const lineSelect = $('#drawerLine');
        const checkedProcesses = $$('#drawerProcesses input:checked').map(input => input.value);
        const processPriorities=checkedProcesses.length>1?Object.fromEntries($$('#drawerProcesses .process-priority-select').filter(select=>checkedProcesses.includes(select.dataset.proc)&&Number(select.value)>0).map(select=>[select.dataset.proc,Number(select.value)])):{};
        const dimensionResult=readDimensionRange();
        if (!code) { showToast('设备编码不能为空', 'warn'); return; }
        if (devices.some(item => item.code === code)) { showToast('设备编码已存在，请重新填写', 'warn'); return; }
        if (!name) { showToast('设备名称不能为空', 'warn'); return; }
        if (!lineSelect?.value) { showToast('请选择所属车间','warn'); return; }
        if (!checkedProcesses.length) { showToast('至少选择一道可做工序', 'warn'); return; }
        if(!dimensionResult.valid){showToast(dimensionResult.message,'warn');return;}
        const workArea=($('#drawerWorkArea')?.value||'').trim(),concurrentAllowed=$('#drawerConcurrentAllowed')?.value!=='false';
        const compatibleCodes=$$('.compatible-device-check:checked').map(input=>input.value);
        const nextDevice={
          code,
          name,
          status: activeStatus ? activeStatus.dataset.status : '开机',
          line: lineSelect?.value || '',
          processes: checkedProcesses.map(processNameForCode),
          processCodes: checkedProcesses,
          processPriorities,
          workArea,
          concurrentAllowed,
          dimensionRange:dimensionResult.value,
          compatibleDevices: []
        };
        nextDevice.compatibleDevices=[...new Set(compatibleCodes)].filter(other=>devices.some(item=>item.code===other));
        try{await persistResource(nextDevice,'POST');}catch(error){showToast(error.message||'设备保存失败','warn');return;}
        devices.push(nextDevice);
        saveCompatibleRelations(code,compatibleCodes,workArea,concurrentAllowed);
        selectedDevices.clear();
        currentPage = Math.max(1, Math.ceil(getFilteredDevices().length / pageSize));
        showToast('设备已新增', 'success');
        closeDrawer();
        renderTable();
        return;
      }
      const items = currentEditCodes.map(code => devices.find(item => item.code === code)).filter(Boolean);
      if (!items.length) return;
      if (currentDrawerMode === 'single') {
        const item = items[0];
        const nameInput = $('#drawerName');
        const activeStatus = $('#drawerStatusRow .status-btn.active');
        const lineSelect = $('#drawerLine');
        const checkedProcesses = $$('#drawerProcesses input:checked').map(input => input.value);
        const processPriorities=checkedProcesses.length>1?Object.fromEntries($$('#drawerProcesses .process-priority-select').filter(select=>checkedProcesses.includes(select.dataset.proc)&&Number(select.value)>0).map(select=>[select.dataset.proc,Number(select.value)])):{};
        const name = nameInput ? nameInput.value.trim() : '';
        const dimensionResult=readDimensionRange();
        if (!name) { showToast('设备名称不能为空', 'warn'); return; }
        if (!lineSelect?.value) { showToast('请选择所属车间','warn'); return; }
        if (!checkedProcesses.length) { showToast('至少选择一道可做工序', 'warn'); return; }
        if(!dimensionResult.valid){showToast(dimensionResult.message,'warn');return;}
        const nextItem = {...item,
          name,
          status:activeStatus ? activeStatus.dataset.status : item.status,
          line:lineSelect && lineSelect.value ? lineSelect.value : item.line,
          processes: checkedProcesses.map(processNameForCode),
          processCodes: checkedProcesses,
          processPriorities,
          workArea:($('#drawerWorkArea')?.value || '').trim(),
          concurrentAllowed:$('#drawerConcurrentAllowed')?.value !== 'false',
          dimensionRange:dimensionResult.value
        };
        const compatibleCodes=$$('.compatible-device-check:checked').map(input=>input.value);
        nextItem.compatibleDevices=[...new Set(compatibleCodes)];
        try{await persistResource(nextItem);}catch(error){showToast(error.message||'设备信息保存失败','warn');return;}
        Object.assign(item,nextItem);
        saveCompatibleRelations(item.code,compatibleCodes,item.workArea,item.concurrentAllowed);
        showToast('设备信息已保存', 'success');
      } else if (currentDrawerMode === 'batch-uniform') {
        const activeStatus = $('#drawerStatusRow .status-btn.active');
        const lineSelect = $('#drawerLine');
        const checkedProcesses = $$('#drawerProcesses input:checked').map(input => input.value);
        const processPriorities=checkedProcesses.length>1?Object.fromEntries($$('#drawerProcesses .process-priority-select').filter(select=>checkedProcesses.includes(select.dataset.proc)&&Number(select.value)>0).map(select=>[select.dataset.proc,Number(select.value)])):{};
        const areaChoice='__KEEP__',concurrentChoice='__KEEP__',compatibleMode='keep';
        const targetAreas=items.map(item=>areaChoice==='__KEEP__'?item.workArea:areaChoice),targetAllows=items.map(item=>concurrentChoice==='__KEEP__'?item.concurrentAllowed:concurrentChoice==='true');
        if(compatibleMode==='mutual'){
          const areas=[...new Set(targetAreas)];
          if(areas.length!==1||!areas[0]){showToast('互相设为可兼顾前，请将所选设备统一到同一个设备所在区域','warn');return}
          if(targetAllows.some(value=>value===false)){showToast('互相设为可兼顾前，所选设备必须全部允许被兼顾','warn');return}
        }
        const nextItems=items.map(item => ({...item}));
        nextItems.forEach(item => {
          if (activeStatus) item.status = activeStatus.dataset.status;
          if (lineSelect && lineSelect.value) item.line = lineSelect.value;
          if (checkedProcesses.length) { item.processCodes=[...checkedProcesses]; item.processes=checkedProcesses.map(processNameForCode); item.processPriorities={...processPriorities}; }
          if(areaChoice!=='__KEEP__')item.workArea=areaChoice;
          if(concurrentChoice!=='__KEEP__')item.concurrentAllowed=concurrentChoice==='true';
        });
        try{for(const item of nextItems){await persistResource(item);}}catch(error){showToast(error.message||'设备批量修改保存失败','warn');return;}
        nextItems.forEach(nextItem=>{const item=items.find(x=>x.code===nextItem.code);if(item)Object.assign(item,nextItem);});
        if(compatibleMode==='mutual'){
          const selectedCodes=items.map(item=>item.code);items.forEach(item=>saveCompatibleRelations(item.code,selectedCodes.filter(code=>code!==item.code),item.workArea,true));
        }else if(compatibleMode==='clear')items.forEach(item=>saveCompatibleRelations(item.code,[],item.workArea,item.concurrentAllowed));
        else items.forEach(item=>saveCompatibleRelations(item.code,(item.compatibleDevices||[]).filter(code=>{const other=devices.find(d=>d.code===code);return other&&other.workArea===item.workArea}),item.workArea,item.concurrentAllowed));
        showToast(`已统一修改 ${items.length} 台设备`, 'success');
      } else {
        return;
      }
      closeDrawer();
      renderTable();
    }

    function openDrawer(code) {
      $('#deviceDrawer').classList.remove('wide','full-width');
      const item = devices.find(d => d.code === code);
      if (!item) return;
      currentDrawerMode = 'detail';
      currentEditCodes = [item.code];
      $('#drawerContent').className = 'detail-card';
      $('#drawerFoot').style.display = 'none';
      $('#drawerContent').innerHTML = `
        <div class="detail-item"><div class="detail-label">设备编码</div><div class="detail-value">${escapeHtml(item.code)}</div></div>
        <div class="detail-item"><div class="detail-label">设备名称</div><div class="detail-value">${escapeHtml(item.name)}</div></div>
        <div class="detail-item"><div class="detail-label">当前状态</div><div class="detail-value">${escapeHtml(item.status)}</div></div>
        <div class="detail-item"><div class="detail-label">所属车间</div><div class="detail-value">${escapeHtml(item.line)}</div></div>
        <div class="detail-item"><div class="detail-label">数据来源</div><div class="detail-value">${escapeHtml(item.sourceSystem || 'APS本地配置')}${item.sourceUpdateTime ? ` · ${escapeHtml(String(item.sourceUpdateTime).replace('T',' ').slice(0,16))}` : ''}</div></div>
        <div class="detail-item"><div class="detail-label">设备类型</div><div class="detail-value">单台设备</div></div>
        <div class="detail-item detail-procs"><div class="detail-label">可做工序 / 设备工序优先级</div><div class="proc-tags">${processTagsHtml(item)}</div></div>
      `;
      $$('.process-binding-link').forEach(btn=>btn.addEventListener('click',()=>openProcessBindingDrawer(item,btn.dataset.processName,btn.dataset.processCode)));
      openDrawerPanel('设备详情', false);
    }

    function closeDrawer() {
      $('#drawerMask').classList.remove('open');
      $('#deviceDrawer').classList.remove('open');
      $('#deviceDrawer').classList.remove('wide');
      $('#deviceDrawer').setAttribute('aria-hidden', 'true');
      currentDrawerMode = null;
      currentEditCodes = [];
    }

    function showToast(message, type = 'success') {
      const toast = $('#toast');
      toast.textContent = message;
      toast.className = `toast show ${type}`;
      clearTimeout(window.__toastTimer);
      window.__toastTimer = setTimeout(() => toast.className = 'toast', 1800);
    }

    function exportCsv() {
      const data = getFilteredDevices();
      const header = ['设备编码', '设备名称', '状态', '所属车间', '可做工序'];
      const lines = [header.join(',')].concat(data.map(d => [d.code, d.name, d.status, d.line, d.processes.join('/')].map(v => `"${String(v).replace(/"/g, '""')}"`).join(',')));
      const blob = new Blob(['\ufeff' + lines.join('\n')], { type: 'text/csv;charset=utf-8;' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = '设备管理.csv';
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
      showToast('设备管理数据已导出', 'success');
    }

    $('#searchInput').addEventListener('input', () => {
      $('#unifiedSearch').classList.toggle('has-value', $('#searchInput').value.trim().length > 0);
      currentPage = 1;
      renderTable();
    });
    $('#clearSearch').addEventListener('click', () => {
      $('#searchInput').value = '';
      $('#unifiedSearch').classList.remove('has-value');
      currentPage = 1;
      renderTable();
    });
    $('#pageSizeSelect').addEventListener('change', () => {
      pageSize = Number($('#pageSizeSelect').value) || 20;
      currentPage = 1;
      renderTable();
    });
    function jumpToInputPage() {
      const filtered = getFilteredDevices();
      const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
      const page = Math.max(1, Math.min(totalPages, Number($('#pageJumpInput').value) || currentPage));
      if (page !== currentPage) {
        currentPage = page;
        renderTable();
      } else {
        $('#pageJumpInput').value = currentPage;
      }
    }
    $('#pageJumpInput').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') jumpToInputPage();
    });
    $('#pageJumpInput').addEventListener('blur', jumpToInputPage);
    // 设备由 APS 本地维护；允许客户在 APS 手动录入/维护设备。
    $('#addBtn').disabled = false;
    $('#addBtn').title = '手动录入设备并保存到 APS';
    $('#addBtn').addEventListener('click', openAddDrawer);
    $('#editBtn').title = '选择设备后修改并保存到 APS';
    $('#editBtn').addEventListener('click', openEditDrawer);
    $('#areaManageBtn')?.addEventListener('click', openAreaManager);
    $('#importBtn').addEventListener('click', openProcessDeviceAdaptation);

    $('#exportBtn').addEventListener('click', exportCsv);
    $('#drawerClose').addEventListener('click', closeDrawer);
    $('#drawerContent').addEventListener('input',e=>e.currentTarget.dataset.edited='yes');
    $('#drawerCancel').addEventListener('click',()=>{
      if(window.BZEngineIssues?.target?.kind==='device'){
        if($('#drawerContent').dataset.edited==='yes'&&!confirm('放弃本次编辑并返回排产？'))return;
        closeDrawer();window.BZEngineIssues.returnToSource();
      }else closeDrawer();
    });
    $('#drawerSave').addEventListener('click',async event=>{
      const button=event.currentTarget;if(button.disabled)return;
      button.disabled=true;try{await saveDrawerEdit()}finally{button.disabled=false}
    });
    $('#drawerMask').addEventListener('click', closeDrawer);
    document.addEventListener('keydown', e => { if (e.key === 'Escape') closeDrawer(); });


    $('#deviceNameFilterIcon')?.addEventListener('click', openDeviceNameFilterPopup);
    document.addEventListener('click', (e) => {
      const pop = $('#deviceNameFilterPopup');
      const icon = $('#deviceNameFilterIcon');
      if (!pop || !pop.classList.contains('open')) return;
      if (pop.contains(e.target) || (icon && icon.contains(e.target))) return;
      closeDeviceFilterPopup();
    });
    let __deviceFilterScrollRaf = 0;
    function scheduleDeviceFilterPopupPosition() {
      if (__deviceFilterScrollRaf) cancelAnimationFrame(__deviceFilterScrollRaf);
      __deviceFilterScrollRaf = requestAnimationFrame(() => {
        __deviceFilterScrollRaf = 0;
        positionDeviceFilterPopup();
      });
    }
    window.addEventListener('resize', scheduleDeviceFilterPopupPosition);
    window.addEventListener('scroll', scheduleDeviceFilterPopupPosition, true);
    document.addEventListener('scroll', scheduleDeviceFilterPopupPosition, true);
    document.querySelector('.content')?.addEventListener('scroll', scheduleDeviceFilterPopupPosition, { passive: true });
    document.querySelector('.table-wrap')?.addEventListener('scroll', scheduleDeviceFilterPopupPosition, { passive: true });
    document.addEventListener('keydown', e => { if (e.key === 'Escape') closeDeviceFilterPopup(); });

    bindSelectedDevicePanel();
    renderTable();
    window.addEventListener('bz:login-success',()=>hydrateBackendDevices());
    window.addEventListener('bz:backend-refresh',()=>hydrateBackendDevices());
    if(backendActive()) hydrateBackendDevices();
  
(function(){
  window.__JG_PAGE_KEY__="device";
  document.addEventListener('click', function(event){
    var item=event.target.closest('[data-page]');
    if(!item) return;
    var page=item.getAttribute('data-page');
    if(['plan','engine','compare','result','device'].indexOf(page)>=0 && parent && parent.JGScheduler){
      event.preventDefault();
      event.stopImmediatePropagation();
      parent.JGScheduler.switchPage(page);
    }
  }, true);
})();

})();
