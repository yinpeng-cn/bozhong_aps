(() => {
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[char]));

  function render(steps) {
    return steps.map(({name, code}, index) => {
      const arrow = index ? '<i class="process-flow-arrow" aria-hidden="true"> → </i>' : '';
      return `${arrow}<span class="process-flow-step"><span class="process-flow-name">${escapeHtml(name)}</span> <small class="process-flow-code">${escapeHtml(code || '未维护编号')}</small></span>`;
    }).join(' ');
  }

  window.BZRouteFlow = {render};
})();
