/**
 * Unified Hospital HMS - Inline Searchable Combobox (AJAX Autocomplete)
 * Supports both initial page load and dynamically injected popup modals.
 */
(function () {
  'use strict';

  function escapeHtml(str) {
    return String(str || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function highlightMatch(text, query) {
    const raw = String(text || '');
    const tokens = Array.from(
      new Set(
        String(query || '')
          .trim()
          .split(/\s+/)
          .filter(Boolean)
      )
    ).sort((a, b) => b.length - a.length);
    if (!tokens.length) return escapeHtml(raw);
    const escapedPattern = tokens.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|');
    const regex = new RegExp(`(${escapedPattern})`, 'gi');
    let out = '';
    let last = 0;
    let m;
    while ((m = regex.exec(raw)) !== null) {
      if (m.index > last) out += escapeHtml(raw.slice(last, m.index));
      out += `<mark class="bg-primary/20 text-primary font-bold rounded px-0.5">${escapeHtml(m[0])}</mark>`;
      last = regex.lastIndex;
      if (regex.lastIndex === m.index) regex.lastIndex++;
    }
    if (last < raw.length) out += escapeHtml(raw.slice(last));
    return out;
  }

  function initCombobox(root) {
    if (!root || root.dataset.comboboxInit === 'true') return;
    root.dataset.comboboxInit = 'true';

    const endpoint = root.dataset.endpoint;
    const isNavMode = root.dataset.comboboxMode === 'navigate';
    const hiddenInput = root.querySelector('[data-combobox-value]');
    const textInput = root.querySelector('[data-combobox-input]');
    const clearBtn = root.querySelector('[data-combobox-clear]');
    const toggleBtn = root.querySelector('[data-combobox-toggle]');
    const chevron = root.querySelector('[data-combobox-chevron]');
    const menu = root.querySelector('[data-combobox-menu]');
    const listEl = root.querySelector('[data-combobox-list]');
    const countEl = root.querySelector('[data-combobox-count]');

    if (!endpoint || !textInput || !menu || !listEl || (!isNavMode && !hiddenInput)) return;

    let items = [];
    let activeIndex = -1;
    let timer = null;

    function openMenu() {
      menu.classList.remove('hidden');
      if (chevron) chevron.classList.add('rotate-180');
    }

    function closeMenu() {
      menu.classList.add('hidden');
      if (chevron) chevron.classList.remove('rotate-180');
      activeIndex = -1;
    }

    let quickAddContainer = null;

    function syncQuickAddFooter() {
      if (isNavMode || !root.dataset.quickAddUrl) return;
      if (quickAddContainer && quickAddContainer.parentNode) return;

      const wrap = document.createElement('div');
      wrap.className = 'searchable-select-quick-add';
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'searchable-select-quick-add-btn';
      const addLabel = (root.dataset.quickAddLabel || 'Add New Record').trim();
      btn.innerHTML =
        `<span class="searchable-select-quick-add-plus" aria-hidden="true">` +
        `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round">` +
        `<line x1="12" y1="5" x2="12" y2="19"></line><line x1="5" y1="12" x2="19" y2="12"></line>` +
        `</svg></span>` +
        `<span>${escapeHtml(addLabel)}</span>`;
      btn.addEventListener('mousedown', (e) => {
        e.preventDefault();
        e.stopPropagation();
      });
      btn.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        const baseUrl = root.dataset.quickAddUrl;
        const size = root.dataset.quickAddSize || 'md';
        const typed = textInput.value.trim();
        let targetUrl = baseUrl;
        try {
          const url = new URL(baseUrl, window.location.origin);
          url.searchParams.set('inline', '1');
          if (typed) {
            const parts = typed.split(/\s+/);
            const phonePart = parts.find((t) => /^\+?[\d\-()]{6,}$/.test(t));
            const nameParts = parts.filter((t) => t !== phonePart);
            if (phonePart) url.searchParams.set('phone', phonePart);
            if (nameParts.length) url.searchParams.set('name', nameParts.join(' '));
            if (!phonePart && !nameParts.length && /^[\d\s+\-()]{3,}$/.test(typed)) {
              url.searchParams.set('phone', typed);
            }
          }
          targetUrl = url.pathname + url.search;
        } catch (err) {}
        closeMenu();
        if (window.FormModal && typeof window.FormModal.openNested === 'function') {
          window.FormModal.openNested(targetUrl, {
            size,
            onSuccess: (payload) => {
              const rec = payload && (payload.record || payload.patient || (payload.id != null ? payload : null));
              if (rec && rec.id != null) {
                selectItem({
                  id: rec.id,
                  label: rec.label || rec.option_label || rec.name || String(rec.id),
                  option_label: rec.option_label || rec.label || rec.name,
                  name: rec.name,
                  uhid: rec.uhid,
                  phone: rec.phone,
                });
              }
            },
          });
        }
      });
      wrap.appendChild(btn);
      quickAddContainer = wrap;
      listEl.insertAdjacentElement('afterend', wrap);
    }

    function renderList() {
      listEl.innerHTML = '';
      if (countEl) countEl.textContent = isNavMode ? `${items.length} found` : `${items.length} available`;
      syncQuickAddFooter();

      if (!items.length) {
        listEl.innerHTML = '<div class="p-3 text-center text-xs text-muted-foreground">No matching records found</div>';
        return;
      }

      const query = textInput.value.trim();
      items.forEach((item, idx) => {
        const isSelected = !isNavMode && hiddenInput && String(hiddenInput.value) === String(item.id);
        const isHighlighted = idx === activeIndex;
        const row = document.createElement('div');
        row.className =
          'p-2 rounded-lg cursor-pointer flex items-center justify-between gap-2 transition-colors ' +
          (isSelected
            ? 'bg-primary/10 text-primary font-semibold'
            : isHighlighted
            ? 'bg-muted text-foreground'
            : 'hover:bg-muted/60 text-foreground');

        const metaHtml = item.meta
          ? `<span class="text-[10px] text-muted-foreground font-normal shrink-0">${escapeHtml(item.meta)}</span>`
          : '';
        const checkHtml = isSelected
          ? '<svg class="w-4 h-4 text-primary shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"></polyline></svg>'
          : isNavMode
          ? '<span class="text-[10px] text-primary font-semibold shrink-0">Open →</span>'
          : '';

        row.innerHTML = `<div class="min-w-0 flex-1"><div class="truncate font-medium">${highlightMatch(item.label, query)}</div>${item.sublabel ? `<div class="text-[10px] text-muted-foreground truncate">${highlightMatch(item.sublabel, query)}</div>` : ''}</div>${metaHtml}${checkHtml}`;
        row.addEventListener('click', () => selectItem(item));
        listEl.appendChild(row);
      });
    }

    function selectItem(item) {
      if (isNavMode && item.url) {
        closeMenu();
        window.location.href = item.url;
        return;
      }
      if (hiddenInput) {
        hiddenInput.value = item.id;
        textInput.value = item.label;
        closeMenu();
        hiddenInput.dispatchEvent(new CustomEvent('combobox:select', { bubbles: true, detail: item }));
        hiddenInput.dispatchEvent(new Event('change', { bubbles: true }));
      }
    }

    async function fetchItems(q) {
      try {
        const sep = endpoint.includes('?') ? '&' : '?';
        const res = await fetch(`${endpoint}${sep}q=${encodeURIComponent(q || '')}`, {
          headers: { 'X-Requested-With': 'XMLHttpRequest' },
        });
        if (!res.ok) return;
        const data = await res.json();
        items = data.results || [];
        activeIndex = isNavMode ? -1 : (items.length ? 0 : -1);
        renderList();
        openMenu();
      } catch (err) {
        console.error('Combobox fetch failed:', err);
      }
    }

    textInput.addEventListener('input', () => {
      if (hiddenInput) hiddenInput.value = '';
      clearTimeout(timer);
      timer = setTimeout(() => fetchItems(textInput.value.trim()), 180);
    });

    textInput.addEventListener('focus', () => {
      if (!items.length || isNavMode) fetchItems(textInput.value.trim());
      else openMenu();
    });

    textInput.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        if (items.length) {
          activeIndex = (activeIndex + 1) % items.length;
          renderList();
          openMenu();
        }
      } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        if (items.length) {
          activeIndex = activeIndex < 0 ? items.length - 1 : (activeIndex - 1 + items.length) % items.length;
          renderList();
          openMenu();
        }
      } else if (e.key === 'Enter' && !menu.classList.contains('hidden')) {
        if (activeIndex >= 0 && items[activeIndex]) {
          e.preventDefault();
          selectItem(items[activeIndex]);
        }
      } else if (e.key === 'Escape') {
        if (!menu.classList.contains('hidden')) {
          e.preventDefault();
          e.stopPropagation();
          closeMenu();
        }
      }
    });

    if (clearBtn) {
      clearBtn.addEventListener('click', () => {
        hiddenInput.value = '';
        textInput.value = '';
        textInput.focus();
        fetchItems('');
        hiddenInput.dispatchEvent(new Event('change', { bubbles: true }));
      });
    }

    if (toggleBtn) {
      toggleBtn.addEventListener('click', () => {
        if (menu.classList.contains('hidden')) fetchItems(textInput.value.trim());
        else closeMenu();
      });
    }

    document.addEventListener('click', (e) => {
      if (!root.contains(e.target)) closeMenu();
    });
  }

  const Combobox = {
    initAll(root = document) {
      if (!root) return;
      root.querySelectorAll('[data-combobox]').forEach(initCombobox);
    },
  };

  window.Combobox = Combobox;
  document.addEventListener('DOMContentLoaded', () => Combobox.initAll(document));
})();
