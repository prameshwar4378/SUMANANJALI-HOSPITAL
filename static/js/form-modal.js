/**
 * Unified Hospital HMS - Persistent Popup Form Modal Engine
 *
 * All forms open inside a centered modal overlay with blurred background.
 * Close options: Cross (✕) button, Cancel/Close button, or Escape key.
 * Supports one stacked nested popup (#nestedFormModal) for inline Quick New Patient flows.
 */
(function () {
  'use strict';

  const SIZE_CLASSES = {
    sm: 'max-w-md',
    md: 'max-w-2xl',
    lg: 'max-w-3xl',
    xl: 'max-w-5xl',
  };

  let activeUrl = null;
  let activeNestedUrl = null;
  let nestedOnSuccess = null;

  function getShell() {
    return document.getElementById('globalFormModal');
  }

  function getDialog() {
    return document.getElementById('globalFormModalDialog');
  }

  function getNestedShell() {
    return document.getElementById('nestedFormModal');
  }

  function getNestedDialog() {
    return document.getElementById('nestedFormModalDialog');
  }

  function setDialogSize(dialog, size, fallback) {
    if (!dialog) return;
    Object.values(SIZE_CLASSES).forEach((cls) => dialog.classList.remove(cls));
    dialog.classList.add(SIZE_CLASSES[size] || fallback);
  }

  function syncBodyLock() {
    const hasOpen = document.querySelector(
      '#globalFormModal.flex, #nestedFormModal.flex, div.fixed.inset-0.flex[id]:not(#sidebarBackdrop)'
    );
    document.body.classList.toggle('overflow-hidden', !!hasOpen);
  }

  function initDynamicWidgets(container) {
    if (window.SearchableSelect) window.SearchableSelect.initAll(container);
    if (window.Combobox) window.Combobox.initAll(container);

    container.querySelectorAll('script[data-modal-script]').forEach((oldScript) => {
      const s = document.createElement('script');
      s.textContent = oldScript.textContent;
      oldScript.parentNode.replaceChild(s, oldScript);
    });
  }

  function bindModalForms(container, isNested = false) {
    container.querySelectorAll('form[data-ajax-modal-form]').forEach((form) => {
      if (form.dataset.boundModalSubmit === 'true') return;
      form.dataset.boundModalSubmit = 'true';

      form.addEventListener('submit', async (e) => {
        if (e.defaultPrevented) return;
        e.preventDefault();
        const submitBtn = form.querySelector('button[type="submit"]');
        const originalText = submitBtn ? submitBtn.innerHTML : '';
        if (submitBtn) {
          submitBtn.disabled = true;
          submitBtn.innerHTML = 'Saving...';
        }

        const targetUrl = form.getAttribute('action') || (isNested ? activeNestedUrl : activeUrl);
        const formData = new FormData(form);

        try {
          const res = await fetch(targetUrl, {
            method: 'POST',
            body: formData,
            headers: {
              'X-Modal-Form': '1',
              'X-Requested-With': 'XMLHttpRequest',
            },
          });

          const contentType = res.headers.get('content-type') || '';
          if (contentType.includes('application/json')) {
            const data = await res.json();
            if (data.ok) {
              if (isNested) {
                FormModal.completeNested(data);
              } else {
                window.location.href = data.redirect || window.location.href;
              }
              return;
            }
          }

          const html = await res.text();
          const dialog = isNested ? getNestedDialog() : getDialog();
          if (dialog) {
            dialog.innerHTML = html;
            initDynamicWidgets(dialog);
            bindModalForms(dialog, isNested);
            const scrollArea = dialog.querySelector('[data-modal-scroll]');
            if (scrollArea) scrollArea.scrollTop = 0;
          }
        } catch (err) {
          console.error('Modal form submit failed:', err);
          if (submitBtn) {
            submitBtn.disabled = false;
            submitBtn.innerHTML = originalText;
          }
          alert('Could not submit form. Please check your connection and try again.');
        }
      });
    });
  }

  function nudgeDialog(dialog) {
    if (!dialog) return;
    dialog.classList.remove('modal-nudge');
    void dialog.offsetWidth;
    dialog.classList.add('modal-nudge');
  }

  const FormModal = {
    async open(url, options = {}) {
      const shell = getShell();
      const dialog = getDialog();
      if (!shell || !dialog || !url) return;

      activeUrl = url;
      setDialogSize(dialog, options.size || 'lg', SIZE_CLASSES.lg);

      dialog.innerHTML =
        '<div class="p-10 text-center text-xs text-muted-foreground">Loading form...</div>';
      shell.classList.remove('hidden');
      shell.classList.add('flex');
      syncBodyLock();

      try {
        const res = await fetch(url, {
          headers: {
            'X-Modal-Form': '1',
            'X-Requested-With': 'XMLHttpRequest',
          },
        });
        const html = await res.text();
        dialog.innerHTML = html;
        initDynamicWidgets(dialog);
        bindModalForms(dialog, false);
      } catch (err) {
        console.error('Failed to load modal form:', err);
        dialog.innerHTML =
          '<div class="p-6 text-center space-y-3 text-xs"><p class="text-rose-600 font-semibold">Failed to load form.</p><button type="button" onclick="FormModal.close()" class="h-8 px-4 rounded-md border border-input bg-background cursor-pointer">Close</button></div>';
      }
    },

    close() {
      if (window.SearchableSelect) window.SearchableSelect.closeActive();
      const shell = getShell();
      const dialog = getDialog();
      if (!shell) return;
      shell.classList.add('hidden');
      shell.classList.remove('flex');
      if (dialog) dialog.innerHTML = '';
      syncBodyLock();
      activeUrl = null;
    },

    async openNested(url, options = {}) {
      const shell = getNestedShell();
      const dialog = getNestedDialog();
      if (!shell || !dialog || !url) return;

      activeNestedUrl = url;
      nestedOnSuccess = typeof options.onSuccess === 'function' ? options.onSuccess : null;
      setDialogSize(dialog, options.size || 'md', SIZE_CLASSES.md);

      dialog.innerHTML =
        '<div class="p-8 text-center text-xs text-muted-foreground">Loading quick form...</div>';
      shell.classList.remove('hidden');
      shell.classList.add('flex');
      syncBodyLock();

      try {
        const res = await fetch(url, {
          headers: {
            'X-Modal-Form': '1',
            'X-Requested-With': 'XMLHttpRequest',
          },
        });
        const html = await res.text();
        dialog.innerHTML = html;
        initDynamicWidgets(dialog);
        bindModalForms(dialog, true);
      } catch (err) {
        console.error('Failed to load nested modal:', err);
        dialog.innerHTML =
          '<div class="p-6 text-center space-y-3 text-xs"><p class="text-rose-600 font-semibold">Failed to load form.</p><button type="button" onclick="FormModal.closeNested()" class="h-8 px-4 rounded-md border border-input bg-background cursor-pointer">Close</button></div>';
      }
    },

    closeNested() {
      if (window.SearchableSelect) window.SearchableSelect.closeActive();
      const shell = getNestedShell();
      const dialog = getNestedDialog();
      if (!shell) return;
      shell.classList.add('hidden');
      shell.classList.remove('flex');
      if (dialog) dialog.innerHTML = '';
      syncBodyLock();
      activeNestedUrl = null;
      nestedOnSuccess = null;
    },

    completeNested(payload) {
      const cb = nestedOnSuccess;
      this.closeNested();
      if (cb) cb(payload);
    },

    nudge() {
      nudgeDialog(getDialog());
    },

    nudgeNested() {
      nudgeDialog(getNestedDialog());
    },
  };

  window.FormModal = FormModal;

  document.addEventListener('DOMContentLoaded', () => {
    const shell = getShell();
    if (shell) {
      shell.addEventListener('click', (e) => {
        if (e.target === shell) FormModal.nudge();
      });
    }

    const nestedShell = getNestedShell();
    if (nestedShell) {
      nestedShell.addEventListener('click', (e) => {
        if (e.target === nestedShell) FormModal.nudgeNested();
      });
    }

    // Intercept links/buttons marked with data-modal-form or data-modal-url
    document.addEventListener('click', (e) => {
      const trigger = e.target.closest('[data-modal-form], [data-modal-url]');
      if (!trigger) return;
      e.preventDefault();
      const url = trigger.dataset.modalUrl || trigger.getAttribute('href');
      const size = trigger.dataset.modalSize || 'lg';
      FormModal.open(url, { size });
    });

    // Global Escape key handler: dropdowns -> nested modal -> global modal -> inline modals -> page modal
    document.addEventListener('keydown', (e) => {
      if (e.key !== 'Escape') return;

      if (window.SearchableSelect && window.SearchableSelect.closeActive()) {
        e.preventDefault();
        return;
      }

      const openComboboxMenu = document.querySelector('[data-combobox-menu]:not(.hidden)');
      if (openComboboxMenu) {
        openComboboxMenu.classList.add('hidden');
        e.preventDefault();
        return;
      }

      const activeNested = getNestedShell();
      if (activeNested && !activeNested.classList.contains('hidden')) {
        e.preventDefault();
        FormModal.closeNested();
        return;
      }

      const activeShell = getShell();
      if (activeShell && !activeShell.classList.contains('hidden')) {
        e.preventDefault();
        FormModal.close();
        return;
      }

      const openInlineModals = Array.from(
        document.querySelectorAll('div.fixed.inset-0.flex[id]:not(#globalFormModal):not(#nestedFormModal):not(#sidebarBackdrop)')
      ).filter((el) => !el.classList.contains('hidden'));
      if (openInlineModals.length > 0) {
        const topModal = openInlineModals[openInlineModals.length - 1];
        e.preventDefault();
        if (window.closeModal) {
          window.closeModal(topModal.id);
        } else {
          topModal.classList.add('hidden');
          topModal.classList.remove('flex');
          syncBodyLock();
        }
        return;
      }

      const pageModal = document.querySelector('[data-page-modal-wrapper]');
      if (pageModal && pageModal.dataset.cancelUrl) {
        e.preventDefault();
        window.location.href = pageModal.dataset.cancelUrl;
      }
    });
  });
})();
