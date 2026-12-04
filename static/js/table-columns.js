/**
 * Unified Hospital HMS - Table Column Visibility & Modal Utilities
 * Persists column preferences per table in localStorage.
 */
(function () {
  'use strict';

  window.openModal = function (modalId) {
    const el = document.getElementById(modalId);
    if (!el) return;
    el.classList.remove('hidden');
    el.classList.add('flex');
    document.body.classList.add('overflow-hidden');
    if (!el.dataset.nudgeBound) {
      el.dataset.nudgeBound = 'true';
      el.addEventListener('click', (e) => {
        if (e.target === el && el.firstElementChild) {
          el.firstElementChild.classList.remove('modal-nudge');
          void el.firstElementChild.offsetWidth;
          el.firstElementChild.classList.add('modal-nudge');
        }
      });
    }
    if (window.SearchableSelect) {
      setTimeout(() => window.SearchableSelect.initAll(el), 30);
    }
  };

  window.closeModal = function (modalId) {
    if (window.SearchableSelect) window.SearchableSelect.closeActive();
    const el = document.getElementById(modalId);
    if (!el) return;
    el.classList.add('hidden');
    el.classList.remove('flex');
    const hasOpenModal = document.querySelector(
      '#globalFormModal.flex, div.fixed.inset-0.flex[id]:not(#sidebarBackdrop)'
    );
    if (!hasOpenModal) {
      document.body.classList.remove('overflow-hidden');
    }
  };

  window.initTableColumnManager = function (config) {
    const { tableId, storageKey, modalId, countLabelId, columns } = config;
    const table = document.getElementById(tableId);
    const modal = document.getElementById(modalId);
    if (!table || !columns || !columns.length) return;

    let saved = {};
    try {
      saved = JSON.parse(localStorage.getItem(storageKey) || '{}');
    } catch (e) {
      saved = {};
    }

    const grid = modal ? modal.querySelector('[data-col-grid]') : null;
    if (grid && !grid.dataset.built) {
      grid.dataset.built = 'true';
      grid.innerHTML = '';
      columns.forEach((col) => {
        const label = document.createElement('label');
        label.className =
          'flex items-center gap-2.5 p-2 rounded-lg border text-xs cursor-pointer select-none transition-all';
        const cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.checked = true;
        cb.disabled = !!col.required;
        cb.dataset.colToggle = `${tableId}:${col.id}`;
        cb.className = 'w-3.5 h-3.5 rounded text-primary focus:ring-primary cursor-pointer disabled:opacity-50';
        const span = document.createElement('span');
        span.className = 'flex-1 text-[11px] leading-tight';
        span.textContent = col.label + (col.required ? ' *' : '');
        label.appendChild(cb);
        label.appendChild(span);
        grid.appendChild(label);

        if (!col.required) {
          cb.addEventListener('change', () => {
            saved[col.id] = cb.checked;
            localStorage.setItem(storageKey, JSON.stringify(saved));
            applyVisibility();
          });
        }
      });
    }

    function applyVisibility() {
      let visibleCount = 0;
      columns.forEach((col) => {
        const isVis = col.required ? true : saved[col.id] !== undefined ? !!saved[col.id] : col.default !== false;
        if (isVis) visibleCount++;
        table.querySelectorAll('.col-' + col.id).forEach((el) => {
          el.style.display = isVis ? '' : 'none';
        });
        const checkbox = document.querySelector(`[data-col-toggle="${tableId}:${col.id}"]`);
        if (checkbox) {
          checkbox.checked = isVis;
          const card = checkbox.closest('label');
          if (card) {
            card.classList.toggle('bg-card', isVis);
            card.classList.toggle('border-primary/40', isVis);
            card.classList.toggle('text-foreground', isVis);
            card.classList.toggle('font-semibold', isVis);
            card.classList.toggle('shadow-sm', isVis);
            card.classList.toggle('ring-1', isVis);
            card.classList.toggle('ring-primary/20', isVis);
            card.classList.toggle('bg-background/80', !isVis);
            card.classList.toggle('border-border', !isVis);
            card.classList.toggle('text-muted-foreground', !isVis);
          }
        }
      });

      const countEl = document.getElementById(countLabelId);
      if (countEl) countEl.textContent = `Columns (${visibleCount}/${columns.length})`;
    }

    if (modal) {
      const showAllBtn = modal.querySelector('[data-col-show-all]');
      const resetBtn = modal.querySelector('[data-col-reset]');
      if (showAllBtn) {
        showAllBtn.addEventListener('click', () => {
          columns.forEach((c) => { saved[c.id] = true; });
          localStorage.setItem(storageKey, JSON.stringify(saved));
          applyVisibility();
        });
      }
      if (resetBtn) {
        resetBtn.addEventListener('click', () => {
          saved = {};
          localStorage.removeItem(storageKey);
          applyVisibility();
        });
      }
    }

    applyVisibility();
  };

  // Clickable table rows via [data-row-href]
  const INTERACTIVE_SELECTOR = 'a, button, input, select, textarea, label, [data-modal-form], [data-row-ignore]';

  function shouldIgnoreRowActivation(target) {
    if (!target || target.closest(INTERACTIVE_SELECTOR)) return true;
    const sel = window.getSelection ? window.getSelection() : null;
    return !!(sel && sel.toString().trim().length > 0);
  }

  document.addEventListener('click', (e) => {
    const row = e.target.closest('tr[data-row-href]');
    if (!row || shouldIgnoreRowActivation(e.target)) return;
    const url = row.getAttribute('data-row-href');
    if (!url) return;
    if (e.ctrlKey || e.metaKey || e.shiftKey) {
      window.open(url, '_blank', 'noopener');
    } else {
      window.location.assign(url);
    }
  });

  document.addEventListener('auxclick', (e) => {
    if (e.button !== 1) return;
    const row = e.target.closest('tr[data-row-href]');
    if (!row || shouldIgnoreRowActivation(e.target)) return;
    const url = row.getAttribute('data-row-href');
    if (!url) return;
    e.preventDefault();
    window.open(url, '_blank', 'noopener');
  });

  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    const row = e.target;
    if (!row || !row.matches || !row.matches('tr[data-row-href]')) return;
    const url = row.getAttribute('data-row-href');
    if (!url) return;
    e.preventDefault();
    window.location.assign(url);
  });

  // Topbar hard refresh: bypass HTTP cache for same-origin CSS/JS & page before reloading
  window.hmsHardRefresh = async function () {
    const btn = document.getElementById('hardRefreshBtn');
    const icon = document.getElementById('hardRefreshIcon');
    if (btn) btn.disabled = true;
    if (icon) icon.classList.add('animate-spin');

    try {
      if (window.caches && window.caches.keys) {
        const keys = await window.caches.keys();
        await Promise.all(keys.map((k) => window.caches.delete(k).catch(() => {})));
      }
      const urls = new Set([window.location.href]);
      document.querySelectorAll('link[rel="stylesheet"][href], script[src]').forEach((el) => {
        const raw = el.getAttribute('href') || el.getAttribute('src');
        if (!raw) return;
        try {
          const parsed = new URL(raw, window.location.origin);
          if (parsed.origin === window.location.origin) {
            urls.add(parsed.href);
          }
        } catch (err) {
          /* ignore invalid URL */
        }
      });

      const revalidate = Promise.all(
        Array.from(urls).map((u) =>
          fetch(u, { cache: 'reload', credentials: 'same-origin' }).catch(() => {})
        )
      );
      await Promise.race([revalidate, new Promise((resolve) => setTimeout(resolve, 1200))]);
    } catch (err) {
      /* fall through to reload */
    }
    window.location.reload();
  };

  document.addEventListener('DOMContentLoaded', () => {
    const refreshBtn = document.getElementById('hardRefreshBtn');
    if (refreshBtn) {
      refreshBtn.addEventListener('click', () => window.hmsHardRefresh());
    }
  });
})();
