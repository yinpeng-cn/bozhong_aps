(() => {
  const $ = (s, root = document) => root.querySelector(s);
  const $$ = (s, root = document) => [...root.querySelectorAll(s)];
  const ui = window.promiseUI;
  if (!ui) return;

  let parsedRows = [];
  let checkedRows = [];
  let currentFile = null;
  const aliases = {
'客户':'客户名称','等级':'客户等级','产品':'产品名称','品类':'产品品类',
    '数量':'计划数量','交期':'客户要求交期','要求交期':'客户要求交期','规格':'规格尺寸',
    '特殊工艺':'特殊工艺/制造备注','制造备注':'特殊工艺/制造备注'
  };
  const required = ['客户名称','客户等级','产品名称','产品品类','规格尺寸','计划数量','客户要求交期'];
  const canonicalHeaders = ['客户名称','客户等级','产品名称','产品品类','规格尺寸','计划数量','客户要求交期','订单类型','材质','工艺路线','特殊工艺/制造备注'];

  const pad = n => String(n).padStart(2, '0');
  const xmlNodes = (root, local) => [...(root.getElementsByTagNameNS ? root.getElementsByTagNameNS('*', local) : root.getElementsByTagName(local))];
  const fmtMD = raw => {
    const v = normalizeDate(raw);
    if (!v) return '—';
    const m = v.match(/^(\d{4})-(\d{2})-(\d{2})$/);
    return m ? `${m[2]}-${m[3]}` : v;
  };
  const previousDay = raw => {
    const v = normalizeDate(raw);
    if (!v) return '—';
    const d = new Date(`${v}T12:00:00`);
    d.setDate(d.getDate() - 1);
    return `${pad(d.getMonth()+1)}-${pad(d.getDate())} 16:00`;
  };
  function normalizeDate(v) {
    if (v === null || v === undefined || v === '') return '';
    if (typeof v === 'number' || /^\d{5}(?:\.\d+)?$/.test(String(v).trim())) {
      const n = Number(v);
      if (n > 20000 && n < 80000) {
        const d = new Date(Math.round((n - 25569) * 86400 * 1000));
        return `${d.getUTCFullYear()}-${pad(d.getUTCMonth()+1)}-${pad(d.getUTCDate())}`;
      }
    }
    const s = String(v).trim().replace(/[./]/g, '-');
    let m = s.match(/^(\d{4})-(\d{1,2})-(\d{1,2})/);
    if (m) return `${m[1]}-${pad(m[2])}-${pad(m[3])}`;
    m = s.match(/^(\d{1,2})-(\d{1,2})$/);
    if (m) return `${new Date().getFullYear()}-${pad(m[1])}-${pad(m[2])}`;
    return '';
  }
  function esc(v) {
    return String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  }
  function colIndex(ref) {
    const m = String(ref || '').match(/^([A-Z]+)/i);
    if (!m) return 0;
    let n = 0;
    for (const c of m[1].toUpperCase()) n = n * 26 + c.charCodeAt(0) - 64;
    return n - 1;
  }
  async function inflateRaw(data) {
    if (typeof DecompressionStream === 'undefined') throw new Error('当前浏览器不支持直接解析Excel，请改用CSV模板');
    const ds = new DecompressionStream('deflate-raw');
    const stream = new Blob([data]).stream().pipeThrough(ds);
    return await new Response(stream).arrayBuffer();
  }
  async function zipRead(buffer, targetName) {
    const dv = new DataView(buffer);
    let eocd = -1;
    for (let i = buffer.byteLength - 22; i >= Math.max(0, buffer.byteLength - 65558); i--) {
      if (dv.getUint32(i, true) === 0x06054b50) { eocd = i; break; }
    }
    if (eocd < 0) throw new Error('无法识别Excel文件结构');
    const total = dv.getUint16(eocd + 10, true);
    let pos = dv.getUint32(eocd + 16, true);
    const td = new TextDecoder('utf-8');
    for (let i = 0; i < total; i++) {
      if (dv.getUint32(pos, true) !== 0x02014b50) throw new Error('Excel目录结构异常');
      const method = dv.getUint16(pos + 10, true);
      const compSize = dv.getUint32(pos + 20, true);
      const nameLen = dv.getUint16(pos + 28, true);
      const extraLen = dv.getUint16(pos + 30, true);
      const commentLen = dv.getUint16(pos + 32, true);
      const localOffset = dv.getUint32(pos + 42, true);
      const name = td.decode(new Uint8Array(buffer, pos + 46, nameLen));
      if (name === targetName) {
        if (dv.getUint32(localOffset, true) !== 0x04034b50) throw new Error('Excel数据块异常');
        const localNameLen = dv.getUint16(localOffset + 26, true);
        const localExtraLen = dv.getUint16(localOffset + 28, true);
        const start = localOffset + 30 + localNameLen + localExtraLen;
        const data = buffer.slice(start, start + compSize);
        if (method === 0) return data;
        if (method === 8) return await inflateRaw(data);
        throw new Error('Excel压缩格式暂不支持');
      }
      pos += 46 + nameLen + extraLen + commentLen;
    }
    return null;
  }
  async function parseXlsx(file) {
    const buffer = await file.arrayBuffer();
    const td = new TextDecoder('utf-8');
    const sharedBuf = await zipRead(buffer, 'xl/sharedStrings.xml');
    const shared = [];
    if (sharedBuf) {
      const xml = new DOMParser().parseFromString(td.decode(sharedBuf), 'application/xml');
      xmlNodes(xml,'si').forEach(si => {
        shared.push(xmlNodes(si,'t').map(t => t.textContent || '').join(''));
      });
    }
    const sheetBuf = await zipRead(buffer, 'xl/worksheets/sheet1.xml');
    if (!sheetBuf) throw new Error('未找到询单导入工作表');
    const sheet = new DOMParser().parseFromString(td.decode(sheetBuf), 'application/xml');
    const out = [];
    xmlNodes(sheet,'row').forEach(row => {
      const arr = [];
      xmlNodes(row,'c').forEach(c => {
        const idx = colIndex(c.getAttribute('r'));
        const t = c.getAttribute('t') || '';
        let val = '';
        if (t === 'inlineStr') val = xmlNodes(c,'t').map(x => x.textContent || '').join('');
        else {
          const v = xmlNodes(c,'v')[0]?.textContent ?? '';
          val = t === 's' ? (shared[Number(v)] ?? '') : v;
        }
        arr[idx] = val;
      });
      out.push(arr);
    });
    return out;
  }
  function parseDelimited(text) {
    const delimiter = (text.split('\n')[0] || '').includes('\t') ? '\t' : ',';
    const rows = [];
    let row = [], cell = '', quote = false;
    for (let i = 0; i < text.length; i++) {
      const ch = text[i];
      if (ch === '"') {
        if (quote && text[i+1] === '"') { cell += '"'; i++; }
        else quote = !quote;
      } else if (ch === delimiter && !quote) { row.push(cell); cell = ''; }
      else if ((ch === '\n' || ch === '\r') && !quote) {
        if (ch === '\r' && text[i+1] === '\n') i++;
        row.push(cell); cell = '';
        if (row.some(x => String(x).trim() !== '')) rows.push(row);
        row = [];
      } else cell += ch;
    }
    row.push(cell);
    if (row.some(x => String(x).trim() !== '')) rows.push(row);
    return rows;
  }
  async function readFile(file) {
    const name = file.name.toLowerCase();
    if (name.endsWith('.xlsx')) return await parseXlsx(file);
    if (name.endsWith('.csv')) return parseDelimited(await file.text());
    throw new Error('仅支持 .xlsx 或 .csv 文件');
  }
  function normalizeTable(table) {
    if (!table.length) throw new Error('文件中没有可读取的数据');
    const sourceHeaders = table[0].map(h => aliases[String(h || '').trim()] || String(h || '').trim());
    const headerMap = {};
    sourceHeaders.forEach((h, i) => { if (h) headerMap[h] = i; });
    const missing = required.filter(h => headerMap[h] === undefined);
    if (missing.length) throw new Error(`缺少必填列：${missing.join('、')}`);
    return table.slice(1).filter(r => r.some(x => String(x ?? '').trim())).map((r, idx) => {
      const obj = {_row: idx + 2};
      canonicalHeaders.forEach(h => obj[h] = String(r[headerMap[h]] ?? '').trim());
      return obj;
    });
  }
  function validateRows(rows) {
    const businessKeys = new Set();
    return rows.map(row => {
      const errors = [], warnings = [];
      required.forEach(h => { if (!String(row[h] || '').trim()) errors.push(`${h}不能为空`); });
      const businessKey = [row['客户名称'],row['产品名称'],row['规格尺寸'],row['计划数量'],row['客户要求交期']].join('|');
      if (businessKeys.has(businessKey)) warnings.push('文件内存在相同客户、产品、规格、数量和交期的重复行，请确认是否需要重复评估');
      businessKeys.add(businessKey);
      if (!['S','A','B','C'].includes(row['客户等级'])) errors.push('客户等级须为S/A/B/C');
      if (!['礼品袋','笔记本','礼品盒'].includes(row['产品品类'])) errors.push('产品品类不在一期范围');
      const qty = Number(String(row['计划数量']).replace(/,/g,''));
      if (!Number.isFinite(qty) || qty <= 0) errors.push('计划数量须为正数');
      const due = normalizeDate(row['客户要求交期']);
      if (!due) errors.push('客户要求交期格式错误'); else row['客户要求交期'] = due;
      if (!parseSpecification(row['规格尺寸'])) errors.push('规格长度和宽度须大于 0，无高度时可省略或填 0');
      if (!row['工艺路线']) warnings.push('工艺路线为空，导入后由系统匹配或进入待确认');
      row['计划数量'] = qty || 0;
      row._errors = errors;
      row._warnings = warnings;
      row._valid = errors.length === 0;
      return row;
    });
  }

  function ensureImportDrawer() {
    if ($('#promiseImportDrawer')) return;
    document.body.insertAdjacentHTML('beforeend', `
      <div class="promise-import-mask" id="promiseImportMask"></div>
      <aside class="promise-import-drawer" id="promiseImportDrawer">
        <header>
          <div><h2>导入客户询单</h2><p>批量导入销售/客户询单，生成 APS 评估单；不直接进入生产计划池，不回写 ERP。</p></div>
          <button class="promise-import-close" aria-label="关闭">×</button>
        </header>
        <div class="promise-import-steps"><span class="on" data-step="1"><i>1</i>上传文件</span><b></b><span data-step="2"><i>2</i>数据校验</span><b></b><span data-step="3"><i>3</i>导入结果</span></div>
        <div class="promise-import-body" id="promiseImportBody"></div>
        <footer id="promiseImportFooter"></footer>
      </aside>`);
    $('.promise-import-close').onclick = closeImport;
    $('#promiseImportMask').onclick = closeImport;
  }
  function setStep(step) {
    $$('.promise-import-steps span').forEach(s => s.classList.toggle('on', +s.dataset.step <= step));
  }
  function openImport() {
    ensureImportDrawer();
    currentFile = null; parsedRows = []; checkedRows = [];
    renderUpload();
    $('#promiseImportMask').classList.add('show');
    $('#promiseImportDrawer').classList.add('show');
  }
  function closeImport() {
    $('#promiseImportMask')?.classList.remove('show');
    $('#promiseImportDrawer')?.classList.remove('show');
  }
  function renderUpload() {
    setStep(1);
    $('#promiseImportBody').innerHTML = `
      <section class="import-rule-card">
        <div><i>01</i><span><b>下载模板并填写询单</b><small>请保持表头名称不变；询单号由系统自动生成，制造方式及物料齐套由 APS 评估自动判断。</small></span></div>
        <a class="outline import-template" href="assets/templates/博众APS询单导入模板.xlsx" download>下载询单导入模板</a>
      </section>
      <section class="import-upload-card">
        <input id="inquiryFile" type="file" accept=".xlsx,.csv" hidden>
        <div class="import-drop" id="inquiryDrop" tabindex="0">
          <i>⇧</i><b>拖拽 Excel / CSV 到这里</b><span>或点击选择文件</span><small>支持 .xlsx、.csv；单次建议不超过 500 条</small>
        </div>
        <div class="import-file-meta" id="inquiryFileMeta"><span>尚未选择文件</span></div>
      </section>
      <section class="import-field-card">
        <h3>导入字段</h3>
        <div class="import-field-grid">${canonicalHeaders.map(h=>`<span class="${required.includes(h)?'required':''}">${h}${required.includes(h)?'<em>*</em>':''}</span>`).join('')}</div>
        <p><b>校验规则：</b>客户等级须为 S/A/B/C；计划数量必须大于 0；客户要求交期须为有效日期。工艺路线为空允许导入，后续由系统匹配或标记待确认；询单号由系统自动生成，制造方式、物料齐套、缺料及预计到料均由 APS 在评估时从 ERP/BOM/库存/采购数据自动获取，不要求客户填写。</p>
      </section>`;
    $('#promiseImportFooter').innerHTML = `<button class="outline promise-import-close">取消</button><button class="primary" id="parseInquiry" disabled>读取并校验</button>`;
    $('#promiseImportFooter .promise-import-close').onclick = closeImport;
    const input = $('#inquiryFile'), drop = $('#inquiryDrop'), parseBtn = $('#parseInquiry');
    const choose = () => input.click();
    drop.onclick = choose; drop.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') choose(); };
    drop.ondragover = e => { e.preventDefault(); drop.classList.add('over'); };
    drop.ondragleave = () => drop.classList.remove('over');
    drop.ondrop = e => { e.preventDefault(); drop.classList.remove('over'); if (e.dataTransfer.files[0]) selectFile(e.dataTransfer.files[0]); };
    input.onchange = () => input.files[0] && selectFile(input.files[0]);
    parseBtn.onclick = parseAndValidate;
  }
  function selectFile(file) {
    if (!/\.(xlsx|csv)$/i.test(file.name)) { ui.notify('请选择 .xlsx 或 .csv 文件'); return; }
    currentFile = file;
    const kb = Math.max(1, Math.round(file.size / 1024));
    $('#inquiryFileMeta').innerHTML = `<b>${esc(file.name)}</b><span>${kb} KB · 等待读取</span><button class="op" id="clearInquiryFile">重新选择</button>`;
    $('#parseInquiry').disabled = false;
    $('#clearInquiryFile').onclick = e => { e.stopPropagation(); currentFile = null; $('#inquiryFile').value=''; $('#inquiryFileMeta').innerHTML='<span>尚未选择文件</span>'; $('#parseInquiry').disabled=true; };
  }
  async function parseAndValidate() {
    if (!currentFile) return;
    const btn = $('#parseInquiry'); btn.disabled = true; btn.textContent = '正在读取…';
    try {
      const table = await readFile(currentFile);
      parsedRows = normalizeTable(table);
      checkedRows = validateRows(parsedRows);
      const productResult = await window.BZApi.request('/aps/products');
      const products = productResult.items || [];
      checkedRows.forEach(row => {
        if (!row._valid) return;
        const product = products.find(item => [item.c_product_id,item.c_product_code,item.c_product_name].some(v => String(v || '').trim() === String(row['产品名称'] || '').trim()));
        if (!product) row._errors.push('产品未在数据库中找到');
        else if (!product.c_route_code) row._errors.push('产品未维护固定工艺路线');
        else {
          if (row['工艺路线'] && row['工艺路线'] !== product.c_route_code) row._warnings.push(`已按产品固定路线 ${product.c_route_code} 覆盖导入路线`);
          row['工艺路线'] = product.c_route_code;
          if (!row['材质'] && product.c_material_code) row['材质'] = product.c_material_code;
        }
        row._valid = row._errors.length === 0;
      });
      renderValidation();
    } catch (err) {
      ui.notify(err.message || '文件读取失败');
      btn.disabled = false; btn.textContent = '读取并校验';
    }
  }
  function renderValidation() {
    setStep(2);
    const valid = checkedRows.filter(r => r._valid).length;
    const errors = checkedRows.length - valid;
    const warnings = checkedRows.filter(r => r._warnings.length).length;
    $('#promiseImportBody').innerHTML = `
      <section class="import-summary">
        <div><small>文件记录</small><b>${checkedRows.length}</b></div>
        <div class="ok"><small>可导入</small><b>${valid}</b></div>
        <div class="warn"><small>有提醒</small><b>${warnings}</b></div>
        <div class="danger"><small>校验失败</small><b>${errors}</b></div>
      </section>
      <section class="import-option-card">
        <label><input type="checkbox" id="importAutoEval" checked><span><b>导入后立即执行可承诺评估</b><small>通过校验的询单自动生成评估单并执行四层评估；未勾选则进入“待复核”。</small></span></label>
        <label><input type="checkbox" id="importOnlyValid" checked><span><b>仅导入校验通过的数据</b><small>错误记录保留在本次校验结果中，不写入评估列表。</small></span></label>
      </section>
      <section class="import-preview-card">
        <div class="import-preview-title"><span><b>数据预览与校验</b><small>默认显示前 100 条</small></span><button class="outline" id="backUpload">重新上传</button></div>
        <div class="tablebox"><table class="import-preview-table"><thead><tr><th>行</th><th>系统询单号</th><th>客户 / 等级</th><th>产品 / 品类</th><th>数量</th><th>客户要求交期</th><th>工艺 / 材质</th><th>校验结果</th></tr></thead><tbody>
          ${checkedRows.slice(0,100).map(r=>`<tr class="${r._valid?'':'invalid'}"><td>${r._row}</td><td><span class="tag neutral">导入后生成</span></td><td>${esc(r['客户名称'])}<small>${esc(r['客户等级'])}级</small></td><td>${esc(r['产品名称'])}<small>${esc(r['产品品类'])}</small></td><td>${Number(r['计划数量']||0).toLocaleString('en-US')}</td><td>${esc(r['客户要求交期'])}</td><td>${esc(r['工艺路线']||'待系统匹配')}<small>${esc(r['材质']||'材质未指定')}</small></td><td>${r._errors.length?`<span class="import-check danger">失败</span><small>${esc(r._errors.join('；'))}</small>`:r._warnings.length?`<span class="import-check warn">可导入</span><small>${esc(r._warnings.join('；'))}</small>`:`<span class="import-check ok">通过</span>`}</td></tr>`).join('')}
        </tbody></table></div>
      </section>`;
    $('#promiseImportFooter').innerHTML = `<button class="outline" id="cancelImport">取消</button><button class="primary" id="commitInquiry" ${valid?'':'disabled'}>导入 ${valid} 条可用询单</button>`;
    $('#backUpload').onclick = renderUpload;
    $('#cancelImport').onclick = closeImport;
    $('#commitInquiry').onclick = commitImport;
  }
  function systemMaterialResult(row) {
    const text = `${row['产品名称']||''} ${row['产品品类']||''} ${row['材质']||''}`;
    if (/特种纸|珠宝|礼盒/.test(text)) {
      const due = normalizeDate(row['客户要求交期']);
      if (due) {
        const d = new Date(`${due}T12:00:00`); d.setDate(d.getDate()-4);
        const eta = `${pad(d.getMonth()+1)}-${pad(d.getDate())}`;
        return {state:`待到料${eta}`, note:`ERP/BOM/采购校验：关键特种材料存在采购在途，预计 ${eta} 到料`};
      }
    }
    return {state:'已齐套', note:'ERP/BOM/库存校验：当前关键物料满足评估开工需求'};
  }

  function buildRecord(row, evaluateNow) {
    const evalNo = ui.nextNo?.() || `ATP-${Date.now()}`;
    const dueRaw = row['客户要求交期'];
    const due = fmtMD(dueRaw);
    const customer = row['客户名称'];
    const grade = row['客户等级'];
    const product = row['产品名称'];
    const qty = Number(row['计划数量']).toLocaleString('en-US');
    const route = row['工艺路线'];
    const processNote = row['特殊工艺/制造备注'];
    let make = route ? '可制造' : '待确认';
    const materialCheck = systemMaterialResult(row);
    let material = evaluateNow ? materialCheck.state : '待系统校验';
    let capacity='未试排', conclusion='暂无法判断', finish='—', suggested='—', reason='询单已导入，尚未执行可承诺评估', state='待复核';
    if (evaluateNow) {
      if (make === '待确认') {
        reason='工艺路线未维护或未确认，无法完成设备能力与有限产能试排';
      } else if (material.startsWith('待到料')) {
        capacity='到料后试排'; conclusion='条件可生产'; finish=`${due} 14:00`; suggested=due; reason=`${materialCheck.note}；按系统获取的到料时间后继续有限产能试排`;
      } else if (/委外|超尺寸/.test(`${route} ${processNote}`)) {
        capacity='委外后按期'; conclusion='条件可生产'; finish=previousDay(dueRaw); suggested=due; reason=processNote || '系统根据工艺、规格及自有设备能力判断需采用委外资源，需确认外协能力与交付窗口后执行';
      } else {
        capacity='可按期'; conclusion='可按期生产'; finish=previousDay(dueRaw); suggested=due; reason=`${materialCheck.note}；工艺及当前有限产能试排满足客户要求交期`; state='结果有效';
      }
    }
    const inquiryNo = ui.nextInquiryNo?.() || `X-${Date.now()}`;
    return [evalNo,customer,grade,product,qty,due,make,material,capacity,conclusion,finish,suggested,reason,state,ui.nextCreatedAt?.(),inquiryNo,'询单导入'];
  }
  function parseSpecification(value) {
    const numbers = String(value || '').replace(/毫米|mm/ig, '').trim().split(/[x×*\s,，]+/i).map(Number);
    const [length, width, height = 0] = numbers;
    return [2, 3].includes(numbers.length) && numbers.every(Number.isFinite) && length > 0 && width > 0 && height >= 0
      ? [length, width, height].join(' × ')
      : '';
  }
  async function commitImport() {
    const onlyValid = $('#importOnlyValid')?.checked !== false;
    const autoEval = $('#importAutoEval')?.checked !== false;
    const rows = onlyValid ? checkedRows.filter(r=>r._valid) : checkedRows;
    if (!rows.length) return;
    if (!window.confirm(`确认导入 ${rows.length} 条询单？确认后将写入 APS 数据库，并按选择执行评估。`)) return;
    const commitButton = $('#commitInquiry');
    if (commitButton) { commitButton.disabled = true; commitButton.textContent = '正在写入数据库…'; }
    const productResult = await window.BZApi.request('/aps/products');
    const products = productResult.items || [];
    let success = 0, skipped = 0;
    const ids = [], failures = [];
    for (const [index, row] of rows.entries()) {
      if (!row._valid) { skipped++; continue; }
      const product = products.find(item => [item.c_product_id,item.c_product_code,item.c_product_name].some(v => String(v || '').trim() === String(row['产品名称'] || '').trim()));
      const specification = parseSpecification(row['规格尺寸']);
      if (!product) { failures.push(`第 ${row._row} 行：产品未在数据库中找到`); skipped++; continue; }
      if (!specification) { failures.push(`第 ${row._row} 行：规格长度和宽度须大于 0，无高度时可省略或填 0`); skipped++; continue; }
      if (!product.c_route_code) { failures.push(`第 ${row._row} 行：产品未维护固定工艺路线`); skipped++; continue; }
      const materialCode = String(row['材质'] || product.c_material_code || '').trim();
      try {
        const created = await window.BZApi.request('/aps/orders', {method:'POST', body:JSON.stringify({
          order_no: `SIM-IMPORT-${Date.now()}-${index + 1}`,
          customer_id: row['客户名称'], product_id: product.c_product_id,
          order_quantity: Number(row['计划数量']), quantity_unit: '件',
          customer_due_time: `${row['客户要求交期']}T23:59:59+08:00`,
          specification, material_code: materialCode,
          route_id: product.c_route_id, route_code: product.c_route_code
        })});
        let evaluationId = '';
        if (autoEval && created.orderId) {
          const evaluation = await window.BZApi.request(`/aps/evaluations/${encodeURIComponent(created.orderId)}/run`, {method:'POST'});
          evaluationId = evaluation.evaluationId || '';
        }
        ids.push({inquiry: created.orderId, eval: evaluationId || '待复核'}); success++;
      } catch (error) {
        failures.push(`第 ${row._row} 行：${error.message || '写入失败'}`); skipped++;
      }
    }
    renderResult(success, skipped + (checkedRows.length - rows.length), autoEval, ids, failures);
    if (success) await window.BZBackendHydration?.refresh?.();
  }
  function renderResult(success, skipped, autoEval, ids, failures = []) {
    setStep(3);
    $('#promiseImportBody').innerHTML = `
      <section class="import-result-card">
        <i>✓</i><h3>询单导入完成</h3><p>系统已自动生成询单号和 APS 评估单号，主列表将按创建时间倒序显示最新导入记录。</p>
        <div><span><small>成功导入</small><b>${success} 条</b></span><span><small>跳过</small><b>${skipped} 条</b></span><span><small>评估方式</small><b>${autoEval?'已自动评估':'待复核'}</b></span></div>
      </section>
      <section class="import-id-card"><h3>本次生成编号</h3><p>${ids.length?ids.map(x=>`<span>${x.inquiry} → ${x.eval}</span>`).join(''):'—'}</p>${failures.length?`<small class="import-failures">${failures.map(esc).join('<br>')}</small>`:''}</section>`;
    $('#promiseImportFooter').innerHTML = `<button class="primary" id="finishInquiryImport">完成并返回评估列表</button>`;
    $('#finishInquiryImport').onclick = () => { closeImport(); ui.filter?.(); ui.notify(`已导入 ${success} 条询单，最新评估单已置顶`); };
  }

  const btn = [...document.querySelectorAll('#promise .tools button')].find(b => b.textContent.trim() === '导入询单');
  if (btn) { btn.id = 'importInquiry'; btn.onclick = openImport; }
})();
