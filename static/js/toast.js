/**
 * Unified Hospital HMS - Global Top-Right Toast Engine
 * Handles both server-rendered Django messages and dynamic client notifications uniformly.
 */
(function () {
  'use strict';

  const LEVEL_CONFIG = {
    success: {
      title: 'Success',
      borderClass: 'border-l-emerald-500',
      badgeClass: 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400',
      titleClass: 'text-emerald-600 dark:text-emerald-400',
      barClass: 'bg-emerald-500',
      duration: 4800,
      role: 'status',
      iconSvg:
        '<svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg>',
    },
    error: {
      title: 'Error',
      borderClass: 'border-l-rose-500',
      badgeClass: 'bg-rose-500/15 text-rose-600 dark:text-rose-400',
      titleClass: 'text-rose-600 dark:text-rose-400',
      barClass: 'bg-rose-500',
      duration: 6500,
      role: 'alert',
      iconSvg:
        '<svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>',
    },
    warning: {
      title: 'Warning',
      borderClass: 'border-l-amber-500',
      badgeClass: 'bg-amber-500/15 text-amber-600 dark:text-amber-400',
      titleClass: 'text-amber-600 dark:text-amber-400',
      barClass: 'bg-amber-500',
      duration: 6500,
      role: 'alert',
      iconSvg:
        '<svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>',
    },
    info: {
      title: 'Notice',
      borderClass: 'border-l-sky-500',
      badgeClass: 'bg-sky-500/15 text-sky-600 dark:text-sky-400',
      titleClass: 'text-sky-600 dark:text-sky-400',
      barClass: 'bg-sky-500',
      duration: 4800,
      role: 'status',
      iconSvg:
        '<svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/></svg>',
    },
  };

  function normalizeLevel(lvl) {
    const raw = String(lvl || 'info').trim().toLowerCase();
    if (raw === 'danger') return 'error';
    return LEVEL_CONFIG[raw] ? raw : 'info';
  }

  function escapeHtml(str) {
    return String(str || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function getContainer() {
    let container = document.getElementById('appToastContainer');
    if (!container) {
      container = document.createElement('div');
      container.id = 'appToastContainer';
      container.className =
        'fixed top-4 right-4 z-[95] w-[calc(100vw-2rem)] sm:w-[23rem] max-w-sm flex flex-col gap-2.5 pointer-events-none no-print';
      container.setAttribute('aria-live', 'polite');
      container.setAttribute('aria-atomic', 'false');
      document.body.appendChild(container);
    }
    return container;
  }

  function dismissToast(toastEl) {
    if (!toastEl || toastEl.dataset.toastDismissed === '1') return;
    toastEl.dataset.toastDismissed = '1';
    if (toastEl._toastTimer) {
      clearTimeout(toastEl._toastTimer);
      toastEl._toastTimer = null;
    }
    toastEl.classList.add('is-leaving');
    setTimeout(() => {
      if (toastEl.parentNode) toastEl.parentNode.removeChild(toastEl);
    }, 240);
  }

  function bindToast(toastEl) {
    if (!toastEl || toastEl.dataset.toastBound === '1') return;
    toastEl.dataset.toastBound = '1';

    const closeBtn = toastEl.querySelector('[data-toast-close]');
    if (closeBtn) {
      closeBtn.removeAttribute('onclick');
      closeBtn.addEventListener('click', (e) => {
        e.preventDefault();
        dismissToast(toastEl);
      });
    }

    const totalMs = Math.max(1500, parseInt(toastEl.dataset.toastDuration || '4800', 10) || 4800);
    const bar = toastEl.querySelector('[data-toast-progress]');
    let remaining = totalMs;
    let startedAt = Date.now();

    function startCountdown() {
      if (toastEl.dataset.toastDismissed === '1') return;
      clearTimeout(toastEl._toastTimer);
      startedAt = Date.now();
      if (bar) {
        bar.style.transition = `width ${remaining}ms linear`;
        requestAnimationFrame(() => {
          requestAnimationFrame(() => {
            if (toastEl.dataset.toastDismissed !== '1') bar.style.width = '0%';
          });
        });
      }
      toastEl._toastTimer = setTimeout(() => dismissToast(toastEl), remaining);
    }

    function pauseCountdown() {
      if (toastEl.dataset.toastDismissed === '1') return;
      clearTimeout(toastEl._toastTimer);
      toastEl._toastTimer = null;
      const elapsed = Date.now() - startedAt;
      remaining = Math.max(500, remaining - elapsed);
      if (bar) {
        const pct = Math.max(0, Math.min(100, (remaining / totalMs) * 100));
        bar.style.transition = 'none';
        bar.style.width = `${pct}%`;
      }
    }

    toastEl.addEventListener('mouseenter', pauseCountdown);
    toastEl.addEventListener('mouseleave', startCountdown);
    startCountdown();
  }

  function show(opts) {
    const config = typeof opts === 'string' ? { message: opts } : opts || {};
    const text = String(config.message || '').trim();
    if (!text) return null;

    const lvl = normalizeLevel(config.level);
    const spec = LEVEL_CONFIG[lvl];
    const title = String(config.title || spec.title);
    const duration = Number.isFinite(Number(config.duration)) ? Number(config.duration) : spec.duration;
    const container = getContainer();

    const toastEl = document.createElement('div');
    toastEl.className = `app-toast pointer-events-auto relative overflow-hidden rounded-xl border border-border bg-card/95 backdrop-blur-md text-card-foreground shadow-2xl border-l-4 ${spec.borderClass}`;
    toastEl.dataset.toastLevel = lvl;
    toastEl.dataset.toastDuration = String(duration);
    toastEl.setAttribute('role', spec.role);
    toastEl.innerHTML = `
      <div class="p-3.5 pr-3 flex items-start gap-3">
        <span class="w-7 h-7 rounded-lg inline-flex items-center justify-center shrink-0 mt-0.5 ${spec.badgeClass}" aria-hidden="true">${spec.iconSvg}</span>
        <div class="min-w-0 flex-1 space-y-0.5">
          <div class="text-[11px] font-bold uppercase tracking-wider ${spec.titleClass}">${escapeHtml(title)}</div>
          <p class="text-xs font-medium text-foreground leading-snug break-words">${escapeHtml(text)}</p>
        </div>
        <button type="button" data-toast-close class="shrink-0 -mt-0.5 -mr-0.5 p-1 rounded-md text-muted-foreground hover:text-foreground hover:bg-muted/80 transition-colors cursor-pointer" title="Dismiss" aria-label="Dismiss notification">
          <svg class="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
        </button>
      </div>
      <div class="h-0.5 w-full bg-muted/50">
        <div data-toast-progress class="h-full w-full ${spec.barClass}"></div>
      </div>
    `;

    // Limit visible stack cleanly without cluttering screen
    while (container.children.length >= 5) {
      container.firstElementChild.remove();
    }
    container.appendChild(toastEl);
    bindToast(toastEl);
    return toastEl;
  }

  function initExistingToasts() {
    const container = document.getElementById('appToastContainer');
    if (!container) return;
    container.querySelectorAll('.app-toast').forEach(bindToast);
  }

  window.AppToast = {
    show,
    dismiss: dismissToast,
    success(message, title) {
      return show({ message, level: 'success', title });
    },
    error(message, title) {
      return show({ message, level: 'error', title });
    },
    warning(message, title) {
      return show({ message, level: 'warning', title });
    },
    info(message, title) {
      return show({ message, level: 'info', title });
    },
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initExistingToasts);
  } else {
    initExistingToasts();
  }
})();
