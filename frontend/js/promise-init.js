(() => {
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const ui = window.promiseUI;
  if (!ui) return;

  const pad = (n) => String(n).padStart(2, "0");
  const fmtMD = (dateString) => {
    if (!dateString) return "—";
    const d = new Date(`${dateString}T12:00:00`);
    return `${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  };
  const previousDay = (dateString) => {
    if (!dateString) return "—";
    const d = new Date(`${dateString}T12:00:00`);
    d.setDate(d.getDate() - 1);
    return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} 16:00`;
  };
  const nextManualNo = () => ui.nextNo?.() || `ATP-${Date.now()}`;
  let productCatalog = [];
  let dimensionProductKey = '';
  let materialCatalog = [];
  let materialProductKey = '';
  let materialCheckTimer;
  let materialCheckRequest = 0;
  let materialCheckKey = '';

  const escapeHtml = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[char]));

  function selectedProduct() {
    const value = String($("#pcProduct")?.value || '').trim();
    return productCatalog.find(p => [p.c_product_id, p.c_product_code, p.c_product_name].some(v => String(v || '').trim() === value)) || null;
  }

  // The route code remains the value sent to APS.  The visible label should
  // use the synchronized process names so planners do not have to interpret
  // a numeric K3 route code.  Fall back to the source route name/code when a
  // source system did not provide process names.
  function routeDisplayText(product) {
    if (!product) return '';
    const rows = Array.isArray(product.routeProcesses) ? product.routeProcesses : [];
    const processNames = rows
      .slice()
      .sort((a, b) => Number(a.n_sequence_no || a.sequenceNo || 0) - Number(b.n_sequence_no || b.sequenceNo || 0))
      .map(row => String(row.c_process_name || row.processName || row.c_process_code || row.processCode || '').trim())
      .filter(Boolean);
    if (processNames.length) return processNames.join(' → ');
    const routeData = product.routeData && typeof product.routeData === 'object' ? product.routeData : {};
    const structure = Array.isArray(routeData.structure) ? routeData.structure.map(item => String(item || '').trim()).filter(Boolean) : [];
    return structure.join(' → ') || String(routeData.name || product.c_route_code || '').trim();
  }

  const dimensionInputs = ['#pcSpecLength', '#pcSpecWidth', '#pcSpecHeight'];

  function normalizeDimensions() {
    const inputs = dimensionInputs.map(selector => $(selector));
    const values = inputs.map(input => Number(input.value));
    if (!inputs.some(input => input.validity.badInput) && values.every(Number.isFinite) &&
        values[0] > 0 && values[1] > 0 && values[2] >= 0) return values.join(' × ');
    return '';
  }

  function ensureCreateDrawer() {
    if ($("#promiseCreateDrawer")) return;
    document.body.insertAdjacentHTML(
      "beforeend",
      `<div class="promise-create-mask" id="promiseCreateMask"></div>
      <aside class="promise-create-drawer" id="promiseCreateDrawer">
        <header>
          <div><h2>新增可承诺评估单</h2><p>人工新增待评估单；保存后进入四层可承诺评估，不回写 ERP 原订单。</p></div>
          <button class="promise-create-close" aria-label="关闭">×</button>
        </header>
        <div class="promise-create-body">
          <section class="promise-form-section">
            <div class="promise-form-title"><b>1. 订单与客户</b><span>评估单号与询单号由系统统一管理，用户只维护业务信息</span></div>
            <div class="promise-form-grid">
              <label><span>评估单号 <em>*</em></span><input id="pcOrderNo"></label>
              <label><span>来源</span><select id="pcSource"><option>人工新增</option><option>客户询单</option><option>销售补录</option></select></label>
              <label><span>客户名称 <em>*</em></span><input id="pcCustomer" placeholder="请输入客户名称"></label>
              <label><span>客户等级 <em>*</em></span><select id="pcGrade"><option>S</option><option>A</option><option>B</option><option selected>C</option></select></label>
              <label><span>订单类型</span><select id="pcOrderType"><option>普通订单</option><option>急单</option><option>定制单</option><option>现货补库</option></select></label>
            </div>
          </section>

          <section class="promise-form-section">
            <div class="promise-form-title"><b>2. 产品与交期</b><span>制造可行性与有限产能试排的基础输入</span></div>
            <div class="promise-form-grid">
              <label><span>产品名称 <em>*</em></span><input id="pcProduct" list="pcProductOptions" placeholder="输入编码/名称搜索产品"><datalist id="pcProductOptions"></datalist><small class="promise-field-hint" id="pcProductHint">输入关键词后从数据库匹配产品</small></label>
              <label><span>产品品类 <em>*</em></span><select id="pcCategory"><option>礼品袋</option><option>笔记本</option><option>礼品盒</option></select></label>
              <label class="full"><span>规格尺寸 <em>*</em></span><div class="promise-dimension-inputs"><input id="pcSpecLength" type="number" min="0.01" step="0.01" placeholder="长"><i>×</i><input id="pcSpecWidth" type="number" min="0.01" step="0.01" placeholder="宽"><i>×</i><input id="pcSpecHeight" type="number" min="0" step="0.01" placeholder="高"><span>mm</span></div><small class="promise-field-hint">长、宽必填，无高度时可填 0 或留空。</small></label>
              <label><span>计划数量 <em>*</em></span><div class="promise-input-unit"><input id="pcQty" type="number" min="1" placeholder="0"><span>件</span></div></label>
              <label><span>客户要求交期 <em>*</em></span><input id="pcDue" type="date"></label>
              <label class="promise-check-label"><span>交期属性</span><span class="promise-check"><input id="pcHardDue" type="checkbox"> 硬交期，不允许自动顺延</span></label>
            </div>
          </section>

          <section class="promise-form-section">
            <div class="promise-form-title"><b>3. 工艺与制造条件</b><span>制造方式由系统根据路线、设备能力与委外规则自动判断</span></div>
            <div class="promise-form-grid">
              <label class="full"><span>工艺路线 <em>*</em></span><select id="pcRoute" disabled></select><small class="promise-field-hint" id="pcRouteHint">选择产品后自动带出固定工艺路线</small></label>
              <label><span>材质</span><select id="pcMaterial"><option value="">可选：指定数据库材质</option></select><small class="promise-field-hint">物料齐套按产品完整 BOM 自动计算，不依赖单个材质选择</small></label>
              <label class="full"><span>特殊工艺 / 制造备注</span><textarea id="pcProcessNote" placeholder="如双面印刷、局部 UV、撒粉、超尺寸、指定设备等；无特殊要求可留空"></textarea></label>
            </div>
          </section>

          <section class="promise-form-section">
            <div class="promise-form-title"><b>4. 物料条件</b><span>选择产品并填写数量后，APS自动读取 BOM、库存和到料结果</span></div>
            <div class="promise-form-grid">
              <label><span>物料状态</span><select id="pcMaterialState" disabled><option value="UNKNOWN">选择产品并填写数量后由系统计算</option></select></label>
              <label><span>预计到料日期</span><input id="pcArrival" type="date"><small class="promise-field-hint">由客户/计划员手动填写，作为评估参考</small></label>
              <label class="full"><span>客户备注</span><textarea id="pcMaterialNote" placeholder="由客户自行填写备注，不自动生成物料统计"></textarea></label>
            </div>
          </section>

          <section class="promise-form-section promise-form-auto">
            <div class="promise-form-title"><b>5. 评估方式</b><span>保存并评估时立即执行四层校验</span></div>
            <div class="promise-auto-grid">
              <div><i>1</i><span><b>制造</b><small>工艺路线、尺寸、候选设备</small></span></div>
              <div><i>2</i><span><b>物料</b><small>齐套、缺口、到料时间</small></span></div>
              <div><i>3</i><span><b>有限产能</b><small>锁定任务、班次、切换、停机</small></span></div>
              <div><i>4</i><span><b>交期</b><small>前后道时间窗与包装周期</small></span></div>
            </div>
            <p class="promise-form-note">新增评估单只作为 APS 可承诺评估输入。评估通过并正式转为生产订单后，再按既定 ERP / MES 业务边界进入后续流程。</p>
          </section>
        </div>
        <footer>
          <button class="outline promise-create-close">取消</button>
          <button class="outline" id="promiseSaveOnly">仅保存</button>
          <button class="primary" id="promiseSaveEvaluate">保存并评估</button>
        </footer>
      </aside>`
    );

    if (!$('#promiseMaterialCheckMask')) {
      document.body.insertAdjacentHTML('beforeend', `<div class="promise-material-check-mask" id="promiseMaterialCheckMask" aria-hidden="true">
        <section class="promise-material-check-dialog" role="dialog" aria-modal="true" aria-labelledby="promiseMaterialCheckTitle">
          <header><div><h2 id="promiseMaterialCheckTitle">物料检查提示</h2><p>前三步已填写完成，系统已检查当前产品 BOM 与库存</p></div><button type="button" class="promise-material-check-close" aria-label="关闭">×</button></header>
          <div class="promise-material-check-body" id="promiseMaterialCheckBody"></div>
          <footer><button type="button" class="primary" id="promiseMaterialCheckConfirm">知道了</button></footer>
        </section>
      </div>`);
      const closeMaterialCheck = () => {
        $('#promiseMaterialCheckMask')?.classList.remove('show');
        $('#promiseMaterialCheckMask')?.setAttribute('aria-hidden', 'true');
      };
      $('#promiseMaterialCheckMask').onclick = (event) => { if (event.target.id === 'promiseMaterialCheckMask') closeMaterialCheck(); };
      $('.promise-material-check-close')?.addEventListener('click', closeMaterialCheck);
      $('#promiseMaterialCheckConfirm')?.addEventListener('click', closeMaterialCheck);
    }

    $$(".promise-create-close").forEach((button) => (button.onclick = closeCreateDrawer));
    $("#promiseCreateMask").onclick = closeCreateDrawer;
    $("#promiseSaveOnly").onclick = () => saveNewPromise(false);
    $("#promiseSaveEvaluate").onclick = () => saveNewPromise(true);
    $("#pcMaterialState").onchange = syncMaterialFields;
    $("#pcCategory").onchange = syncRouteOptions;
    const materialCheckReady = () => {
      const product = selectedProduct();
      return Boolean(
        product &&
        Number($('#pcQty')?.value || 0) > 0 &&
        String($('#pcRoute')?.value || '').trim()
      );
    };

    const materialCheckSignature = () => [
      selectedProduct()?.c_product_id || $('#pcProduct')?.value.trim(),
      $('#pcQty')?.value || '',
      $('#pcRoute')?.value || '',
      selectedProduct()?.c_route_id || ''
    ].join('|');

    const openMaterialCheckDialog = (result, shortage) => {
      const body = $('#promiseMaterialCheckBody');
      const mask = $('#promiseMaterialCheckMask');
      if (!body || !mask) return;
      if (result.status === 'SHORTAGE') {
        body.innerHTML = `<div class="promise-material-check-state shortage"><b>发现缺料，请确认以下物料：</b><ul>${shortage.map(item => `<li><strong>${escapeHtml(item.materialName || item.materialCode || '未命名物料')}</strong><span>需求 ${escapeHtml(item.requiredQuantity)}，可用 ${escapeHtml(item.availableQuantity)}，缺口 ${escapeHtml(item.shortage)}${item.arrivalDate ? `，预计到料 ${escapeHtml(item.arrivalDate)}` : '，暂无到料日期'}</span></li>`).join('')}</ul></div>`;
      } else if (result.status === 'READY') {
        body.innerHTML = '<div class="promise-material-check-state ready"><b>当前物料已齐套</b><p>未发现缺料项，缺料 / 到料说明位置保持为空。</p></div>';
      } else {
        body.innerHTML = '<div class="promise-material-check-state unknown"><b>物料状态暂无法判定</b><p>请检查产品 BOM、库存和采购到料数据后再继续。</p></div>';
      }
      mask.classList.add('show');
      mask.setAttribute('aria-hidden', 'false');
    };

    const refreshMaterialPreview = async () => {
      const product = selectedProduct()?.c_product_id || $("#pcProduct")?.value.trim();
      const quantity = Number($("#pcQty")?.value || 0);
      const routeCode = $("#pcRoute")?.value || '';
      const state = $("#pcMaterialState");
      const ready = materialCheckReady();
      if (!product || quantity <= 0 || !ready || !window.BZApi) {
        clearTimeout(materialCheckTimer);
        materialCheckKey = '';
        if (state) state.innerHTML = '<option value="UNKNOWN">选择产品并填写数量后由系统计算</option>';
        // 预计到料日期与客户备注由用户维护，物料预览不得覆盖。
        return;
      }
      const signature = materialCheckSignature();
      if (signature === materialCheckKey) return;
      // 输入变化时先清除上一次计算结果，避免数量已变更但仍显示旧的“已齐套”。
      if (state) state.innerHTML = '<option value="UNKNOWN">正在根据数据库计算…</option>';
      clearTimeout(materialCheckTimer);
      const requestId = ++materialCheckRequest;
      materialCheckTimer = setTimeout(async () => {
        try {
          const result = await window.BZApi.request(`/aps/orders/material-readiness/preview?product_id=${encodeURIComponent(product)}&quantity=${encodeURIComponent(quantity)}&route_code=${encodeURIComponent(routeCode)}`);
          if (requestId !== materialCheckRequest || signature !== materialCheckSignature()) return;
          const state = $("#pcMaterialState");
          const arrival = $("#pcArrival");
          const note = $("#pcMaterialNote");
          const shortage = (result.items || []).filter(x => Number(x.shortage) > 0);
          state.innerHTML = `<option value="${result.status}">${result.status === 'READY' ? '已齐套' : result.status === 'SHORTAGE' ? '缺料' : '库存/BOM待核验'}</option>`;
          // 到料日期和客户备注均由用户填写；这里仅更新物料状态与提示弹窗。
          note.value = note.value || '';
          materialCheckKey = signature;
          syncMaterialFields();
          openMaterialCheckDialog(result, shortage);
        } catch (error) {
          if (requestId !== materialCheckRequest) return;
          $("#pcMaterialState").innerHTML = '<option value="UNKNOWN">物料计算失败，请检查产品主数据</option>';
          // 保留用户已填写的预计到料日期和客户备注。
          materialCheckKey = signature;
          openMaterialCheckDialog({status: 'UNKNOWN'}, []);
        }
      }, 250);
    };
    $("#pcProduct").oninput = refreshMaterialPreview;
    $("#pcQty").oninput = refreshMaterialPreview;
    $("#pcProduct").onchange = () => { applyProductDefaults(); loadMaterialOptions(selectedProduct()); refreshMaterialPreview(); };
    $("#pcProduct").oninput = () => { if (selectedProduct()) { applyProductDefaults(); loadMaterialOptions(selectedProduct()); } refreshMaterialPreview(); };
    $("#pcQty").onchange = refreshMaterialPreview;
    ['#pcOrderNo','#pcCustomer','#pcCategory','#pcSpecLength','#pcSpecWidth','#pcSpecHeight','#pcQty','#pcDue','#pcRoute','#pcMaterial'].forEach(selector => {
      $(selector)?.addEventListener('input', refreshMaterialPreview);
      $(selector)?.addEventListener('change', refreshMaterialPreview);
    });
  }

  async function loadProductOptions() {
    const list = $("#pcProductOptions");
    const hint = $("#pcProductHint");
    if (!list || !window.BZApi) return;
    try {
      const result = await window.BZApi.request('/aps/products');
      const products = (result.items || []).filter(p => p.b_enabled !== false);
      productCatalog = products;
      list.innerHTML = products.map(p => {
        const code = String(p.c_product_code || p.c_product_id || '').replace(/"/g, '&quot;');
        const name = String(p.c_product_name || '').replace(/"/g, '&quot;');
        return `<option value="${code}" label="${name}"></option><option value="${name}" label="${code}"></option>`;
      }).join('');
      if (hint) hint.textContent = products.length ? `已加载 ${products.length} 个数据库产品，可按编码搜索选择` : '数据库暂无可用产品，请先维护产品主数据';
      if (products.length && selectedProduct()) applyProductDefaults();
    } catch (error) {
      list.innerHTML = '';
      if (hint) hint.textContent = error.message || '产品主数据加载失败';
    }
  }

  function materialBomItems(product) {
    if (!product) return [];
    let bom = product.j_bom_data;
    if (typeof bom === 'string') {
      try { bom = JSON.parse(bom); } catch { bom = {}; }
    }
    const items = Array.isArray(bom?.items) ? bom.items : [];
    const seen = new Set();
    return items.map(item => ({
      material_code: String(item.materialCode || item.materialId || '').trim(),
      material_name: String(item.materialName || item.materialCode || item.materialId || '').trim(),
    })).filter(item => item.material_code && !seen.has(item.material_code) && seen.add(item.material_code));
  }

  function setMaterialPlaceholder(message, disabled = true) {
    const select = $('#pcMaterial');
    if (!select) return;
    select.disabled = disabled;
    select.innerHTML = '<option value="">'+message+'</option>';
    materialCatalog = [];
    materialProductKey = '';
  }

  function loadMaterialOptions(product = null) {
    const select = $('#pcMaterial');
    if (!select) return;
    const productKey = String(product?.c_product_id || product?.c_product_code || '').trim();
    if (!productKey) { setMaterialPlaceholder('先选择数据库产品'); return; }
    if (productKey === materialProductKey && materialCatalog.length) return;
    const items = materialBomItems(product);
    if (!items.length) { setMaterialPlaceholder('该产品暂无 BOM 材质'); return; }
    materialCatalog = items;
    materialProductKey = productKey;
    select.disabled = false;
    select.innerHTML = '<option value="">请选择该产品的 BOM 材质</option>' + materialCatalog.map(item => {
      const code = item.material_code.replace(/"/g, '&quot;');
      const name = (item.material_name || item.material_code).replace(/[<>&]/g, '');
      const label = item.material_name && item.material_name !== item.material_code ? name + '（' + item.material_code + '）' : name;
      return '<option value="' + code + '">' + label + '</option>';
    }).join('');
  }

  function applyProductDefaults() {
    const product = selectedProduct();
    const route = $('#pcRoute');
    const hint = $('#pcRouteHint');
    if (!product) {
      if (route) { route.innerHTML = '<option value="">请先从数据库产品列表选择</option>'; route.disabled = true; }
      if (hint) hint.textContent = '必须选择数据库产品，系统才会带出固定工艺路线';
      setMaterialPlaceholder('先选择数据库产品');
      return;
    }
    if (route) {
      const routeCode = String(product.c_route_code || '').trim();
      const routeText = routeDisplayText(product);
      const visibleText = routeText && routeText !== routeCode ? routeText : routeCode;
      route.innerHTML = routeCode
        ? `<option value="${escapeHtml(routeCode)}">${escapeHtml(visibleText || routeCode)}</option>`
        : '<option value="">产品未维护固定工艺路线</option>';
      route.value = product.c_route_code || '';
      route.disabled = true;
    }
    if (hint) {
      const routeText = routeDisplayText(product);
      hint.textContent = product.c_route_code
        ? `固定路线：${routeText || product.c_route_code}（编码 ${product.c_route_code} · 版本 ${product.c_route_version || '—'}），由产品主数据维护`
        : '产品未维护启用中的固定工艺路线';
    }
    const productKey = String(product.c_product_id || product.c_product_code);
    if (productKey !== dimensionProductKey) {
      dimensionProductKey = productKey;
      const spec = String(product.c_specification || '').replace(/毫米|mm/ig, '').trim().split(/[x×*\s,，]+/i).map(Number);
      const validSpec = [2, 3].includes(spec.length) && spec.every(Number.isFinite) &&
        spec[0] > 0 && spec[1] > 0 && (spec[2] ?? 0) >= 0;
      dimensionInputs.forEach((selector, index) => {
        $(selector).value = validSpec ? (spec[index] ?? 0) : '';
      });
    }
    loadMaterialOptions(product);
    const material = $('#pcMaterial');
    if (material && product.c_material_code && [...material.options].some(option => option.value === product.c_material_code)) material.value = product.c_material_code;
  }

  function syncRouteOptions() {
    if (selectedProduct()) { applyProductDefaults(); return; }
    const category = $("#pcCategory")?.value || "礼品袋";
    const product = selectedProduct()?.c_product_id || $("#pcProduct")?.value.trim();
    const allRoutes = (window.BZProcessModel?.routes || []).filter(r=>r.code || r.name);
    // 产品已经选定时优先按产品编码/产品集合匹配路线，避免 K3Cloud 等来源分类
    // 被页面展示品类（礼品袋/笔记本/礼品盒）误过滤，导致路线下拉框为空。
    const productRoutes = product ? allRoutes.filter(r=>r.code===product || r.productId===product || (Array.isArray(r.products) && r.products.includes(product))) : [];
    const routes = (productRoutes.length ? productRoutes : allRoutes.filter(r=>!category || !r.category || r.category===category));
    const route = $("#pcRoute");
    if (route) route.innerHTML = routes.map((item) => `<option value="${item.code || item.name}">${item.name || item.code}</option>`).join("") || '<option value="">后端暂无工艺路线</option>';
    if (route) route.onchange = () => {
      const product = $("#pcProduct")?.value.trim();
      if (product && Number($("#pcQty")?.value || 0) > 0) $("#pcProduct").dispatchEvent(new Event('input'));
    };
  }

  function syncMaterialFields() {
    const arrival = $("#pcArrival");
    if (!arrival) return;
    // 预计到料日期与客户备注允许人工填写；物料状态仍由后端 BOM/库存计算。
    arrival.disabled = false;
    $("#pcMaterialNote")?.removeAttribute("readonly");
  }

  function openCreateDrawer() {
    ensureCreateDrawer();
    dimensionProductKey = '';
    $('#promiseMaterialCheckMask')?.classList.remove('show');
    $('#promiseMaterialCheckMask')?.setAttribute('aria-hidden', 'true');
    $("#pcOrderNo").value = nextManualNo();
    $("#pcCustomer").value = "";
    $("#pcProduct").value = "";
    $("#pcSpecLength").value = "";
    $("#pcSpecWidth").value = "";
    $("#pcSpecHeight").value = "";
    $("#pcQty").value = "";
    $("#pcDue").value = new Date().toISOString().slice(0,10);
    $("#pcMaterial").value = "";
    $("#pcProcessNote").value = "";
    $("#pcCategory").value = "礼品袋";
    syncRouteOptions();
    loadProductOptions();
    setMaterialPlaceholder('先选择数据库产品');
    $("#pcMaterialState").value = "UNKNOWN";
    $("#pcArrival").value = "";
    $("#pcMaterialNote").value = "";
    materialCheckKey = '';
    materialCheckRequest += 1;
    $("#pcHardDue").checked = false;
    syncMaterialFields();
    $("#promiseCreateMask").classList.add("show");
    $("#promiseCreateDrawer").classList.add("show");
    setTimeout(() => $("#pcCustomer").focus(), 180);
  }

  function closeCreateDrawer() {
    $('#promiseMaterialCheckMask')?.classList.remove('show');
    $('#promiseMaterialCheckMask')?.setAttribute('aria-hidden', 'true');
    $("#promiseCreateMask")?.classList.remove("show");
    $("#promiseCreateDrawer")?.classList.remove("show");
  }

  function validateNewPromise() {
    const required = [
      ["#pcOrderNo", "请填写评估订单号"],
      ["#pcCustomer", "请填写客户名称"],
      ["#pcProduct", "请填写产品名称"],
      ["#pcSpecLength", "请填写规格长度"],
      ["#pcSpecWidth", "请填写规格宽度"],
      ["#pcQty", "请填写计划数量"],
      ["#pcDue", "请选择客户要求交期"],
    ];
    for (const [selector, message] of required) {
      const node = $(selector);
      if (!String(node?.value || "").trim()) {
        ui.notify(message);
        node?.focus();
        return false;
      }
    }
    if (!normalizeDimensions()) {
      ui.notify('规格长度和宽度必须大于 0，无高度时可留空或填 0');
      return false;
    }
    const exists = ui.records?.().some((r) => r[0] === $("#pcOrderNo").value.trim());
    if (exists) {
      ui.notify("评估订单号已存在，请修改后再保存");
      $("#pcOrderNo").focus();
      return false;
    }
    if (["", "UNKNOWN"].includes($("#pcMaterialState").value)) {
      ui.notify("请从数据库产品列表选择有效产品，等待系统完成物料计算后再保存");
      $("#pcProduct").focus();
      return false;
    }
    if (!selectedProduct()) { ui.notify('请从数据库产品列表选择有效产品'); $('#pcProduct').focus(); return false; }
    if (!$('#pcRoute')?.value) { ui.notify('该产品未维护固定工艺路线，不能保存'); return false; }
    return true;
  }

  function buildRecord(evaluateNow) {
    const orderNo = $("#pcOrderNo").value.trim();
    const customer = $("#pcCustomer").value.trim();
    const grade = $("#pcGrade").value;
    const product = selectedProduct()?.c_product_id || $("#pcProduct").value.trim();
    const qty = Number($("#pcQty").value || 0).toLocaleString("en-US");
    const dueRaw = $("#pcDue").value;
    const due = fmtMD(dueRaw);
    const route = $("#pcRoute").value;
    const materialState = $("#pcMaterialState").value;
    const arrivalRaw = $("#pcArrival").value;
    const hardDue = $("#pcHardDue").checked;
    const processNote = $("#pcProcessNote").value.trim();
    const materialNote = $("#pcMaterialNote").value.trim();

    let make = route.startsWith("待维护") ? "待确认" : "可制造";
    let material = "数据缺失";
    if (materialState === "READY") material = "已齐套";
    if (materialState === "SHORTAGE") material = arrivalRaw ? `待到料${fmtMD(arrivalRaw)}` : "缺料";

    if (!evaluateNow) {
      return [orderNo, customer, grade, product, qty, due, make, material, "未试排", "暂无法判断", "—", "—", "人工新增，尚未执行可承诺评估", "待复核", ui.nextCreatedAt?.(), ui.nextInquiryNo?.() || "", $("#pcSource").value];
    }

    let capacity = "可按期";
    let conclusion = "可按期生产";
    let finish = previousDay(dueRaw);
    let suggested = due;
    let reason = hardDue ? "制造、物料与有限产能满足；按硬交期完成校验" : "制造、物料与有限产能满足当前客户交期";

    if (make === "待确认") {
      capacity = "未试排";
      conclusion = "暂无法判断";
      finish = "—";
      suggested = "—";
      reason = "工艺路线未维护或未确认，无法完成设备能力与有限产能试排";
    } else if (["数据缺失"].includes(material)) {
      capacity = "未试排";
      conclusion = "暂无法判断";
      finish = "—";
      suggested = "—";
      reason = materialNote || "关键物料状态或确认到料时间不完整，无法确定最早开工时间";
    } else if (material.startsWith("待到料")) {
      capacity = "到料后试排";
      conclusion = "条件可生产";
      finish = dueRaw ? `${due} 14:00` : "—";
      suggested = due;
      reason = materialNote || `按确认到料时间 ${material.replace("待到料", "")} 到达后可生产，需到料后复核有限产能`;
    } else if (/委外|超尺寸/.test(`${route} ${processNote}`)) {
      capacity = "委外后按期";
      conclusion = "条件可生产";
      reason = processNote || "系统根据工艺、规格及自有设备能力判断需采用委外资源，需确认外协产能与交付窗口后执行";
    }

    return [orderNo, customer, grade, product, qty, due, make, material, capacity, conclusion, finish, suggested, reason, "待复核", ui.nextCreatedAt?.(), ui.nextInquiryNo?.() || "", $("#pcSource").value];
  }

  async function saveNewPromise(evaluateNow) {
    if (!validateNewPromise()) return;
    const record = buildRecord(evaluateNow);
    const token = window.localStorage.getItem('bz.accessToken');
    if (!token || !window.BZApi) {
      ui.notify('后端会话未建立，无法保存计划；请重新登录后重试');
      return;
    }
    // 保存时使用页面刚刚根据产品、数量和 BOM 计算出的物料状态，
    // 不能把已齐套/缺料结果重新覆盖成 UNKNOWN。
    const material = $('#pcMaterialState').value || 'UNKNOWN';
    const payload = {
      order_no: record[0],
      order_line_no: record[15] || null,
      customer_id: $('#pcCustomer').value.trim(),
      product_id: selectedProduct()?.c_product_id || $('#pcProduct').value.trim(),
      order_quantity: Number($('#pcQty').value || 0),
      quantity_unit: '件',
      customer_due_time: `${$('#pcDue').value}T23:59:59+08:00`,
      material_ready_status: material,
      specification: normalizeDimensions(),
      material_code: $('#pcMaterial').value,
      route_id: selectedProduct()?.c_route_id || null,
      route_code: selectedProduct()?.c_route_code || $('#pcRoute').value,
      expected_arrival_time: $('#pcArrival').value ? `${$('#pcArrival').value}T08:00:00+08:00` : null,
      remark: [$('#pcProcessNote').value.trim(), $('#pcMaterialNote').value.trim()].filter(Boolean).join('；') || null
    };
    try {
      await window.BZApi.request('/aps/orders', {method:'POST', body:JSON.stringify(payload)});
      if (evaluateNow) {
        const created = await window.BZApi.orders({search: record[0], page:1, page_size:1});
        const order = created.items?.[0];
        if (order?.c_order_id) await window.BZApi.request(`/aps/evaluations/${encodeURIComponent(order.c_order_id)}/run`, {method:'POST'});
      }
      closeCreateDrawer();
      await window.BZBackendHydration?.refresh?.();
      ui.notify(evaluateNow ? `${record[0]} 已保存到后端并完成可承诺评估` : `${record[0]} 已保存到后端，当前为待复核状态`);
    } catch (error) {
      ui.notify(error.message || '计划保存失败，后端未写入');
    }
  }

  $("#promiseSearch").oninput = ui.filter;
  $("#promiseStatus").onchange = ui.filter;
  $("#promiseGrade").onchange = ui.filter;
  $("#promiseDataState").onchange = ui.filter;

  $("#promiseReset").onclick = () => {
    $("#promiseSearch").value = "";
    $("#promiseStatus").value = "";
    $("#promiseGrade").value = "";
    $("#promiseDataState").value = "";
    $$("#promiseTabs button").forEach((button, index) => {
      button.classList.toggle("on", index === 0);
    });
    ui.setTab("all");
  };

  $$("#promiseTabs button").forEach((button) => {
    button.onclick = () => {
      $$("#promiseTabs button").forEach((item) => item.classList.remove("on"));
      button.classList.add("on");
      ui.setTab(button.dataset.promiseTab);
    };
  });

  $("#newPromise").onclick = openCreateDrawer;
  window.addEventListener('bz:backend-data-refreshed', () => { if ($('#promiseCreateDrawer')?.classList.contains('show')) syncRouteOptions(); });
  $("#batchEvaluate").onclick = ui.run;

  ui.metrics();
  ui.render();
})();
