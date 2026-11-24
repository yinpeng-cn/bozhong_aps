/* Column widths are saved separately for each table. */
(() => {
  function resizeColumns(table, storageKey) {
    const headers = [...table.querySelectorAll('thead th')];
    const minimums = headers.map(header => Number(header.dataset.minWidth) || 48);
    const maximum = 1600;
    const fillIndex = headers.findIndex(header => header.hasAttribute('data-fill-width'));
    const viewport = table.parentElement;
    let saved = {}, active = null;
    try { saved = JSON.parse(localStorage.getItem(storageKey) || '{}') || {}; } catch (_) {}
    const clamp = (width, index) => Math.max(minimums[index], Math.min(maximum, Math.round(width)));
    const defaults = headers.map((header, index) => clamp(header.getBoundingClientRect().width || parseFloat(getComputedStyle(header).width) || 120, index));
    const widths = headers.map((header, index) => {
      const width = saved[header.id];
      return typeof width === 'number' && Number.isFinite(width) ? clamp(width, index) : defaults[index];
    });
    const group = document.createElement('colgroup');
    const columns = headers.map(() => group.appendChild(document.createElement('col')));
    table.prepend(group);
    table.classList.add('resizable-table');

    function apply() {
      const layout = widths.slice();
      let total = layout.reduce((sum, width) => sum + width, 0);
      if (fillIndex >= 0 && total < viewport.clientWidth) {
        layout[fillIndex] += viewport.clientWidth - total;
        total = viewport.clientWidth;
      }
      table.style.width = `${total}px`;
      table.style.minWidth = `${total}px`;
      headers.forEach((header, index) => {
        columns[index].style.width = `${layout[index]}px`;
        header.style.width = `${layout[index]}px`;
        header.querySelector('.table-column-resizer')?.setAttribute('aria-valuenow', layout[index]);
      });
    }
    function setWidth(index, value, previous) {
      widths[index] = clamp(value, index);
      if (fillIndex >= 0 && index >= fillIndex && index < headers.length - 1) {
        // Keep columns left of the dragged divider in place. When the usual
        // fill column is at or before it, the next column takes the spare room.
        if (index > fillIndex) {
          const previousTotal = previous.reduce((sum, width) => sum + width, 0);
          widths[fillIndex] = previous[fillIndex] + Math.max(0, viewport.clientWidth - previousTotal);
        }
        const neighbour = index + 1;
        widths[neighbour] = previous[neighbour];
        const total = widths.reduce((sum, width) => sum + width, 0);
        widths[neighbour] += Math.max(0, viewport.clientWidth - total);
      }
      apply();
    }
    function persist() {
      try { localStorage.setItem(storageKey, JSON.stringify(Object.fromEntries(headers.map((header, index) => [header.id, widths[index]])))); } catch (_) {}
    }
    function finish(event) {
      if (!active || (event.pointerId != null && event.pointerId !== active.pointerId)) return;
      const previous = active;
      active = null;
      if (event.type === 'pointercancel') { widths.splice(0, widths.length, ...previous.widths); apply(); }
      else persist();
      document.body.classList.remove('table-column-resizing');
      if (previous.handle.hasPointerCapture(previous.pointerId)) previous.handle.releasePointerCapture(previous.pointerId);
      document.removeEventListener('pointermove', move);
      document.removeEventListener('pointerup', finish);
      document.removeEventListener('pointercancel', finish);
      window.removeEventListener('blur', finish);
    }
    function move(event) {
      if (!active || event.pointerId !== active.pointerId) return;
      event.preventDefault();
      setWidth(active.index, active.width + (event.clientX - active.x) * active.direction, active.widths);
    }
    headers.forEach((header, index) => {
      const label = document.createElement('span');
      label.className = 'table-column-label';
      [...header.childNodes].forEach(child => {
        if (child.nodeType === Node.TEXT_NODE || child.classList?.contains('sort-indicator')) label.appendChild(child);
      });
      header.prepend(label);
      const name = label.textContent.trim();
      header.title = name;
      const handle = document.createElement('span');
      handle.className = 'table-column-resizer';
      handle.tabIndex = 0;
      handle.title = '左右拖动调整列宽，双击恢复默认宽度';
      handle.setAttribute('role', 'separator');
      handle.setAttribute('aria-orientation', 'vertical');
      handle.setAttribute('aria-label', `调整${name}列宽`);
      handle.setAttribute('aria-valuemin', minimums[index]);
      handle.setAttribute('aria-valuemax', maximum);
      handle.addEventListener('pointerdown', event => {
        if (event.button !== 0 || active) return;
        event.preventDefault();
        event.stopPropagation();
        active = {index, x: event.clientX, width: header.getBoundingClientRect().width, widths: widths.slice(),
          direction: header.dataset.resizeEdge === 'left' ? -1 : 1, handle, pointerId: event.pointerId};
        handle.setPointerCapture(event.pointerId);
        document.body.classList.add('table-column-resizing');
        document.addEventListener('pointermove', move, {passive: false});
        document.addEventListener('pointerup', finish);
        document.addEventListener('pointercancel', finish);
        window.addEventListener('blur', finish);
      });
      handle.addEventListener('click', event => event.stopPropagation());
      handle.addEventListener('dblclick', event => {
        event.preventDefault(); event.stopPropagation();
        setWidth(index, defaults[index], widths.slice()); persist();
      });
      handle.addEventListener('keydown', event => {
        if (!['ArrowLeft', 'ArrowRight', 'Home'].includes(event.key)) return;
        event.preventDefault(); event.stopPropagation();
        const direction = header.dataset.resizeEdge === 'left' ? -1 : 1;
        const delta = (event.key === 'ArrowLeft' ? -1 : 1) * direction * (event.shiftKey ? 1 : 10);
        setWidth(index, event.key === 'Home' ? defaults[index] : header.getBoundingClientRect().width + delta, widths.slice()); persist();
      });
      header.appendChild(handle);
    });
    apply();
    if (fillIndex >= 0) new ResizeObserver(apply).observe(viewport);
  }

  const poolTable = document.querySelector('#pool .pool-body > .panel > .tablebox > table');
  if (poolTable) {
    resizeColumns(poolTable, 'bz.poolColumnWidths.v1');
    function describeCells() {
      poolTable.querySelectorAll('tbody tr[data-order] td').forEach(cell => {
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
    const body = poolTable.tBodies[0];
    if (body) new MutationObserver(describeCells).observe(body, {childList: true});
  }

  // The engine builds its table during startup. Measure hidden pages on first display.
  document.addEventListener('DOMContentLoaded', () => {
    document.querySelectorAll('table[data-column-widths]').forEach(table => {
      const observer = new ResizeObserver(([entry]) => {
        if (!entry.contentRect.width) return;
        observer.disconnect();
        resizeColumns(table, table.dataset.columnWidths);
      });
      observer.observe(table);
    });
  });
})();
