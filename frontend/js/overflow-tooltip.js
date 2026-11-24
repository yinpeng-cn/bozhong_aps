(() => {
  const tooltip = document.createElement('div');
  tooltip.id = 'bzOverflowTooltip';
  tooltip.className = 'bz-overflow-tooltip';
  tooltip.setAttribute('role', 'tooltip');
  tooltip.hidden = true;
  document.body.append(tooltip);

  let current;
  let showTimer;
  let hideTimer;
  let selectionPointer = null;
  const dismissDelay = 450;
  const labelSelector = 'a, button, input, select, textarea, label, [role="button"], [data-full-text], [title]';
  const removalObserver = new MutationObserver(() => {
    if (current && !current.anchor.isConnected) hide();
  });

  function hasOwnText(element) {
    return Array.from(element.childNodes).some(node => node.nodeType === Node.TEXT_NODE && node.textContent.trim());
  }

  function isClipped(element) {
    if (!(element instanceof HTMLElement) || !element.clientWidth || !element.clientHeight) return false;
    const tooWide = element.scrollWidth > element.clientWidth;
    const tooTall = element.scrollHeight > element.clientHeight;
    if (!tooWide && !tooTall) return false;
    const style = getComputedStyle(element);
    const clips = value => value === 'hidden' || value === 'clip';
    const textOnly = element.childElementCount === 0;
    return (tooWide && clips(style.overflowX) &&
      (textOnly || style.textOverflow.includes('ellipsis') || style.whiteSpace === 'nowrap')) ||
      (tooTall && clips(style.overflowY) && (textOnly || Number(style.webkitLineClamp) > 0));
  }

  function findContent(hit, focused) {
    const labeled = hit.closest('[data-full-text]');
    if (labeled?.dataset.fullText) return {anchor: labeled, text: labeled.dataset.fullText};

    const readOnlyField = (hit instanceof HTMLInputElement &&
      ['text', 'search', 'url', 'email', 'tel'].includes(hit.type)) || hit instanceof HTMLTextAreaElement;
    if (readOnlyField && (hit.readOnly || hit.disabled) && hit.value &&
        (hit.scrollWidth > hit.clientWidth || hit.scrollHeight > hit.clientHeight)) {
      return {anchor: hit, text: hit.value};
    }

    for (let node = hit; node && node !== document.body; node = node.parentElement) {
      if (!isClipped(node)) continue;
      const text = node.innerText.trim();
      if (text) return {anchor: node, text};
    }

    // A focused control or the padding of a table cell can sit outside its clipped label.
    const control = hit.closest('td, th, button, a, [role="button"]');
    if (!control || (!focused && hasOwnText(hit))) return null;
    const clipped = Array.from(control.querySelectorAll('*')).find(node => isClipped(node) && node.innerText.trim());
    return clipped ? {anchor: clipped, text: clipped.innerText.trim()} : null;
  }

  function cancelHide() {
    clearTimeout(hideTimer);
    hideTimer = undefined;
  }

  function hide() {
    clearTimeout(showTimer);
    cancelHide();
    removalObserver.disconnect();
    if (current?.titleSuppressed && current.titleOwner.getAttribute('title') === '') {
      current.titleOwner.setAttribute('title', current.titleValue);
    }
    if (current?.focusTarget) {
      const describedBy = (current.focusTarget.getAttribute('aria-describedby') || '')
        .split(/\s+/).filter(id => id && id !== tooltip.id);
      if (describedBy.length) current.focusTarget.setAttribute('aria-describedby', describedBy.join(' '));
      else current.focusTarget.removeAttribute('aria-describedby');
    }
    current = null;
    selectionPointer = null;
    tooltip.hidden = true;
  }

  function scheduleHide() {
    if (hideTimer === undefined) hideTimer = setTimeout(hide, dismissDelay);
  }

  function withinTip(node) {
    return current && node instanceof Node && (current.anchor.contains(node) || tooltip.contains(node));
  }

  function isAnotherLabel(hit) {
    const control = hit.closest(labelSelector);
    const label = control || hit;
    return (control || hasOwnText(label)) &&
      !label.contains(current.anchor) && !current.anchor.contains(label);
  }

  function show(candidate) {
    const {anchor, text, titleOwner, titleValue, focusTarget} = candidate;
    if (!anchor.isConnected || !anchor.getClientRects().length) {
      hide();
      return;
    }
    tooltip.textContent = text.replace(/\s*\n\s*/g, ' ');
    if (titleValue && titleOwner.getAttribute('title') === titleValue) {
      titleOwner.setAttribute('title', '');
      candidate.titleSuppressed = true;
    }
    if (focusTarget) {
      const describedBy = focusTarget.getAttribute('aria-describedby');
      focusTarget.setAttribute('aria-describedby', [describedBy, tooltip.id].filter(Boolean).join(' '));
    }

    tooltip.hidden = false;
    tooltip.scrollLeft = 0;
    const rect = anchor.getBoundingClientRect();
    const viewport = document.documentElement;
    const margin = 8;
    const gap = 6;
    const maxTop = viewport.clientHeight - tooltip.offsetHeight - margin;
    const top = rect.bottom + gap <= maxTop ? rect.bottom + gap : rect.top - tooltip.offsetHeight - gap;
    tooltip.style.top = `${Math.max(margin, Math.min(top, maxTop))}px`;
    tooltip.style.left = `${Math.max(margin, Math.min(rect.left, viewport.clientWidth - tooltip.offsetWidth - margin))}px`;
    removalObserver.observe(document.body, {childList: true, subtree: true});
  }

  function offer(hit, focusTarget) {
    if (selectionPointer !== null) return;
    if (tooltip.contains(hit)) {
      cancelHide();
      return;
    }
    const content = findContent(hit, focusTarget);
    if (content && current?.anchor === content.anchor && current.text === content.text &&
        (!focusTarget || current.focusTarget === focusTarget)) {
      cancelHide();
      return;
    }
    if (!content) {
      if (!current) return;
      if (withinTip(hit)) cancelHide();
      else if (tooltip.hidden || isAnotherLabel(hit)) hide();
      else scheduleHide();
      return;
    }
    hide();
    const titleOwner = hit.closest('[title]') || content.anchor.closest('[title]');
    const candidate = {...content, titleOwner, titleValue: titleOwner?.getAttribute('title'), focusTarget};
    current = candidate;
    showTimer = setTimeout(() => show(candidate), focusTarget ? 0 : 220);
  }

  document.addEventListener('pointerover', event => {
    if (event.pointerType !== 'touch' && event.target instanceof Element) offer(event.target);
  });
  document.addEventListener('pointerout', event => {
    if (!current || selectionPointer !== null || event.pointerType === 'touch') return;
    if (withinTip(event.target) && !withinTip(event.relatedTarget)) {
      if (tooltip.hidden) hide();
      else scheduleHide();
    }
  });
  document.addEventListener('focusin', event => {
    if (event.target instanceof Element && event.target.matches(':focus-visible')) offer(event.target, event.target);
  });
  document.addEventListener('focusout', event => {
    if (current?.focusTarget === event.target && selectionPointer === null) hide();
  });
  document.addEventListener('pointerdown', event => {
    if (!current) return;
    if (!tooltip.contains(event.target)) hide();
    else if (event.button === 0) {
      selectionPointer = event.pointerId;
      cancelHide();
    }
  }, true);

  function endSelection(event) {
    if (selectionPointer !== event.pointerId) return;
    selectionPointer = null;
    if (!withinTip(document.elementFromPoint(event.clientX, event.clientY))) scheduleHide();
  }

  document.addEventListener('pointerup', endSelection, true);
  document.addEventListener('pointercancel', endSelection, true);
  for (const type of ['pointerdown', 'mousedown', 'click', 'contextmenu']) {
    tooltip.addEventListener(type, event => event.stopPropagation());
  }
  document.addEventListener('keydown', event => {
    if (current && event.key === 'Escape') hide();
  }, true);
  document.addEventListener('scroll', event => {
    if (current && event.target !== tooltip) hide();
  }, true);
  window.addEventListener('blur', () => {
    if (selectionPointer !== null) hide();
  });
  window.addEventListener('resize', hide);
})();
