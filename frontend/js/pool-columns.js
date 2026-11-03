/* Production-pool column widths are a local display preference. */
(() => {
  const table = document.querySelector('#pool .pool-body > .panel > .tablebox > table');
  if (!table || table.classList.contains('pool-resizable-table')) return;
  const headers = [...table.querySelectorAll('thead th')];
  const storageKey = 'bz.poolColumnWidths.v1';
  const minimum = 48, maximum = 1600;
  let saved = {}, active = null;
  try { saved = JSON.parse(localStorage.getItem(storageKey) || '{}') || {}; } catch (_) {}
  const clamp = width => Math.max(minimum, Math.min(maximum, Math.round(width)));
  const defaults = headers.map(header => clamp(header.getBoundingClientRect().width || parseFloat(getComputedStyle(header).width) || 120));
  const widths = headers.map((header, index) => {
    const width = saved[header.id];
    return typeof width === 'number' && Number.isFinite(width) ? clamp(width) : defaults[index];
  });
  const group = document.createElement('colgroup');
  const columns = headers.map(() => group.appendChild(document.createElement('col')));
  table.prepend(group);
  table.classList.add('pool-resizable-table');

  function apply() {
    const total = widths.reduce((sum, width) => sum + width, 0);
    table.style.width = `${total}px`;
    table.style.minWidth = `${total}px`;
    headers.forEach((header, index) => {
      columns[index].style.width = `${widths[index]}px`;
      header.style.width = `${widths[index]}px`;
      header.querySelector('.pool-column-resizer')?.setAttribute('aria-valuenow', widths[index]);
    });
  }
  function persist() {
    try { localStorage.setItem(storageKey, JSON.stringify(Object.fromEntries(headers.map((header, index) => [header.id, widths[index]])))); } catch (_) {}
  }
  function finish(event) {
    if (!active || (event.pointerId != null && event.pointerId !== active.pointerId)) return;
    const previous = active;
    active = null;
    if (event.type === 'pointercancel') { widths[previous.index] = previous.width; apply(); }
    else persist();
    document.body.classList.remove('pool-column-resizing');
    if (previous.handle.hasPointerCapture(previous.pointerId)) previous.handle.releasePointerCapture(previous.pointerId);
    document.removeEventListener('pointermove', move);
    document.removeEventListener('pointerup', finish);
    document.removeEventListener('pointercancel', finish);
    window.removeEventListener('blur', finish);
  }
  function move(event) {
    if (!active || event.pointerId !== active.pointerId) return;
    event.preventDefault();
    widths[active.index] = clamp(active.width + event.clientX - active.x);
    apply();
  }
  headers.forEach((header, index) => {
    const label = document.createElement('span');
    label.className = 'pool-column-label';
    [...header.childNodes].forEach(child => {
      if (child.nodeType === Node.TEXT_NODE || child.classList?.contains('sort-indicator')) label.appendChild(child);
    });
    header.prepend(label);
    const name = label.textContent.trim();
    header.title = name;
    const handle = document.createElement('span');
    handle.className = 'pool-column-resizer';
    handle.tabIndex = 0;
    handle.title = '左右拖动调整列宽，双击恢复默认宽度';
    handle.setAttribute('role', 'separator');
    handle.setAttribute('aria-orientation', 'vertical');
    handle.setAttribute('aria-label', `调整${name}列宽`);
    handle.setAttribute('aria-valuemin', minimum);
    handle.setAttribute('aria-valuemax', maximum);
    handle.addEventListener('pointerdown', event => {
      if (event.button !== 0 || active) return;
      event.preventDefault();
      event.stopPropagation();
      active = {index, x: event.clientX, width: widths[index], handle, pointerId: event.pointerId};
      handle.setPointerCapture(event.pointerId);
      document.body.classList.add('pool-column-resizing');
      document.addEventListener('pointermove', move, {passive: false});
      document.addEventListener('pointerup', finish);
      document.addEventListener('pointercancel', finish);
      window.addEventListener('blur', finish);
    });
    handle.addEventListener('click', event => event.stopPropagation());
    handle.addEventListener('dblclick', event => {
      event.preventDefault(); event.stopPropagation();
      widths[index] = defaults[index]; apply(); persist();
    });
    handle.addEventListener('keydown', event => {
      if (!['ArrowLeft', 'ArrowRight', 'Home'].includes(event.key)) return;
      event.preventDefault(); event.stopPropagation();
      widths[index] = event.key === 'Home' ? defaults[index] : clamp(widths[index] + (event.key === 'ArrowLeft' ? -1 : 1) * (event.shiftKey ? 1 : 10));
      apply(); persist();
    });
    header.appendChild(handle);
  });
  apply();

  function describeCells() {
    table.querySelectorAll('tbody tr[data-order] td').forEach(cell => {
      const material = cell.querySelector('.material-link');
      if (material?.firstChild?.nodeType === Node.TEXT_NODE) {
        const text = material.firstChild.textContent;
        const line = document.createElement('span');
        line.className = 'pool-cell-line';
        material.replaceChild(line, material.firstChild);
        line.textContent = text;
      }
      const text = cell.textContent.trim();
      cell.title = cell.classList.contains('pool-order-cell') ? `${text}（点击查看生产订单详情）` : text;
    });
  }
  describeCells();
  const body = table.tBodies[0];
  if (body) new MutationObserver(describeCells).observe(body, {childList: true});
})();
