/**
 * Unified Hospital HMS - Responsive Single-Open Accordion Sidebar Engine
 * - Enforces single-open group accordion (expanding one closes all others)
 * - Supports Desktop Icon-Only Collapsed mode with viewport-aware floating flyouts
 * - Supports Desktop Hide/Show toggle & Mobile slide-over drawer
 * - Persists user sidebar preference across page navigations
 */
(function () {
  'use strict';

  const STORAGE_KEY = 'hms_sidebar_mode'; // 'expanded' | 'collapsed' | 'hidden'
  const LAST_OPEN_KEY = 'hms_sidebar_last_visible'; // 'expanded' | 'collapsed'

  let flyoutEl = null;
  let tooltipEl = null;
  let closeTimer = null;

  function isDesktop() {
    return window.innerWidth >= 1024;
  }

  function getSavedMode() {
    const mode = localStorage.getItem(STORAGE_KEY) || 'expanded';
    return ['expanded', 'collapsed', 'hidden'].includes(mode) ? mode : 'expanded';
  }

  function applyDesktopMode(mode) {
    document.documentElement.dataset.sidebar = mode;
    localStorage.setItem(STORAGE_KEY, mode);
    if (mode !== 'hidden') {
      localStorage.setItem(LAST_OPEN_KEY, mode);
    }
    removeFlyout();
    removeTooltip();
  }

  function closeAllGroups(exceptGroupEl) {
    document.querySelectorAll('[data-accordion-group]').forEach((grp) => {
      if (grp === exceptGroupEl) return;
      grp.classList.remove('is-open', 'bg-muted/35');
      const btn = grp.querySelector('[data-accordion-toggle]');
      const panel = grp.querySelector('.nav-accordion-panel');
      const chev = grp.querySelector('.nav-chevron');
      if (btn) btn.setAttribute('aria-expanded', 'false');
      if (panel) panel.classList.remove('is-open');
      if (chev) chev.classList.remove('rotate-180');
    });
  }

  function toggleGroup(groupEl) {
    const isOpen = groupEl.classList.contains('is-open');
    closeAllGroups(isOpen ? null : groupEl);
    if (!isOpen) {
      groupEl.classList.add('is-open', 'bg-muted/35');
      const btn = groupEl.querySelector('[data-accordion-toggle]');
      const panel = groupEl.querySelector('.nav-accordion-panel');
      const chev = groupEl.querySelector('.nav-chevron');
      if (btn) btn.setAttribute('aria-expanded', 'true');
      if (panel) panel.classList.add('is-open');
      if (chev) chev.classList.add('rotate-180');
    }
  }

  function removeFlyout() {
    clearTimeout(closeTimer);
    if (flyoutEl && flyoutEl.parentNode) {
      flyoutEl.parentNode.removeChild(flyoutEl);
    }
    flyoutEl = null;
  }

  function scheduleFlyoutClose() {
    clearTimeout(closeTimer);
    closeTimer = setTimeout(removeFlyout, 140);
  }

  function showFlyout(groupEl, anchorEl) {
    if (!isDesktop() || document.documentElement.dataset.sidebar !== 'collapsed') return;
    removeTooltip();
    clearTimeout(closeTimer);

    const title = groupEl.dataset.groupTitle || '';
    const sublinks = Array.from(groupEl.querySelectorAll('[data-nav-sublink]'));
    if (!sublinks.length) return;

    if (flyoutEl && flyoutEl.dataset.groupKey === groupEl.dataset.accordionGroup) return;
    removeFlyout();

    flyoutEl = document.createElement('div');
    flyoutEl.className = 'sidebar-flyout';
    flyoutEl.dataset.groupKey = groupEl.dataset.accordionGroup;

    const header = document.createElement('div');
    header.className = 'sidebar-flyout-header';
    header.textContent = title;
    flyoutEl.appendChild(header);

    const list = document.createElement('div');
    list.className = 'sidebar-flyout-list';
    sublinks.forEach((link) => {
      const a = document.createElement('a');
      a.href = link.getAttribute('href');
      a.textContent = link.textContent.trim();
      if (link.hasAttribute('data-modal-form')) {
        a.setAttribute('data-modal-form', '');
        if (link.dataset.modalSize) a.dataset.modalSize = link.dataset.modalSize;
      }
      const isActive = link.classList.contains('bg-primary');
      a.className = 'sidebar-flyout-item' + (isActive ? ' is-active' : '');
      list.appendChild(a);
    });
    flyoutEl.appendChild(list);

    document.body.appendChild(flyoutEl);

    const rect = anchorEl.getBoundingClientRect();
    const flyRect = flyoutEl.getBoundingClientRect();
    const vw = window.innerWidth;
    const vh = window.innerHeight;

    let left = rect.right + 8;
    if (left + flyRect.width > vw - 8) left = Math.max(8, rect.left - flyRect.width - 8);
    let top = rect.top;
    if (top + flyRect.height > vh - 10) top = Math.max(10, vh - flyRect.height - 10);

    flyoutEl.style.left = `${left}px`;
    flyoutEl.style.top = `${top}px`;

    flyoutEl.addEventListener('mouseenter', () => clearTimeout(closeTimer));
    flyoutEl.addEventListener('mouseleave', scheduleFlyoutClose);
  }

  function removeTooltip() {
    if (tooltipEl && tooltipEl.parentNode) tooltipEl.parentNode.removeChild(tooltipEl);
    tooltipEl = null;
  }

  function showTooltip(anchorEl, text) {
    if (!isDesktop() || document.documentElement.dataset.sidebar !== 'collapsed' || !text) return;
    removeTooltip();
    tooltipEl = document.createElement('div');
    tooltipEl.className = 'sidebar-tooltip';
    tooltipEl.textContent = text;
    document.body.appendChild(tooltipEl);

    const rect = anchorEl.getBoundingClientRect();
    const ttRect = tooltipEl.getBoundingClientRect();
    tooltipEl.style.left = `${rect.right + 8}px`;
    tooltipEl.style.top = `${rect.top + (rect.height - ttRect.height) / 2}px`;
  }

  const SidebarController = {
    toggleVisibility() {
      if (!isDesktop()) {
        const sb = document.getElementById('appSidebar');
        const bd = document.getElementById('sidebarBackdrop');
        if (!sb || !bd) return;
        const opening = sb.classList.contains('-translate-x-full');
        sb.classList.toggle('-translate-x-full', !opening);
        bd.classList.toggle('hidden', !opening);
        return;
      }
      const current = document.documentElement.dataset.sidebar || 'expanded';
      if (current === 'hidden') {
        const restore = localStorage.getItem(LAST_OPEN_KEY) || 'expanded';
        applyDesktopMode(restore === 'hidden' ? 'expanded' : restore);
      } else {
        applyDesktopMode('hidden');
      }
    },

    toggleCollapse() {
      if (!isDesktop()) {
        this.closeMobile();
        return;
      }
      const current = document.documentElement.dataset.sidebar || 'expanded';
      if (current === 'hidden') {
        applyDesktopMode('collapsed');
      } else {
        applyDesktopMode(current === 'collapsed' ? 'expanded' : 'collapsed');
      }
    },

    closeMobile() {
      const sb = document.getElementById('appSidebar');
      const bd = document.getElementById('sidebarBackdrop');
      if (sb) sb.classList.add('-translate-x-full');
      if (bd) bd.classList.add('hidden');
    },
  };

  window.SidebarController = SidebarController;

  document.addEventListener('DOMContentLoaded', () => {
    if (isDesktop()) {
      applyDesktopMode(getSavedMode());
    }

    // Accordion click handlers
    document.querySelectorAll('[data-accordion-group]').forEach((groupEl) => {
      const trigger = groupEl.querySelector('[data-accordion-toggle]');
      if (!trigger) return;

      trigger.addEventListener('click', (e) => {
        if (isDesktop() && document.documentElement.dataset.sidebar === 'collapsed') {
          e.preventDefault();
          showFlyout(groupEl, trigger);
          return;
        }
        toggleGroup(groupEl);
      });

      trigger.addEventListener('mouseenter', () => {
        if (isDesktop() && document.documentElement.dataset.sidebar === 'collapsed') {
          showFlyout(groupEl, trigger);
        }
      });

      trigger.addEventListener('mouseleave', () => {
        if (isDesktop() && document.documentElement.dataset.sidebar === 'collapsed') {
          scheduleFlyoutClose();
        }
      });
    });

    // Tooltip for standalone icon links in collapsed mode
    document.querySelectorAll('#appSidebar [data-tooltip]').forEach((el) => {
      el.addEventListener('mouseenter', () => showTooltip(el, el.dataset.tooltip));
      el.addEventListener('mouseleave', removeTooltip);
    });

    // Close flyout on outside click
    document.addEventListener('click', (e) => {
      if (!flyoutEl) return;
      const sb = document.getElementById('appSidebar');
      if (flyoutEl.contains(e.target) || (sb && sb.contains(e.target))) return;
      removeFlyout();
    });

    window.addEventListener('resize', () => {
      removeFlyout();
      removeTooltip();
      if (isDesktop()) {
        this.closeMobile && SidebarController.closeMobile();
      }
    });
  });
})();
