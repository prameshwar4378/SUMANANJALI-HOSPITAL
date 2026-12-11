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
        if (form.dataset.submitting === 'true') return;
        form.dataset.submitting = 'true';

        const submitter = e.submitter || form.querySelector('button[type="submit"], input[type="submit"]');
        const submitBtns = Array.from(form.querySelectorAll('button[type="submit"], input[type="submit"]'));
        const btnStates = submitBtns.map((btn) => ({
          btn,
          wasDisabled: btn.disabled,
          label: btn.tagName === 'INPUT' ? btn.value : btn.innerHTML,
        }));

        const targetUrl = form.getAttribute('action') || (isNested ? activeNestedUrl : activeUrl);
        const formData = new FormData(form);
        if (submitter && submitter.name && !formData.has(submitter.name)) {
          formData.append(submitter.name, submitter.value || '');
        }

        btnStates.forEach(({ btn }) => {
          btn.disabled = true;
          btn.classList.add('opacity-70', 'cursor-not-allowed');
          if (btn === submitter) {
            if (btn.tagName === 'INPUT') {
              btn.value = 'Saving...';
            } else {
              btn.innerHTML = 'Saving...';
            }
          }
        });

        const restoreButtons = () => {
          form.dataset.submitting = 'false';
          btnStates.forEach(({ btn, wasDisabled, label }) => {
            btn.disabled = wasDisabled;
            btn.classList.remove('opacity-70', 'cursor-not-allowed');
            if (btn.tagName === 'INPUT') {
              btn.value = label;
            } else {
              btn.innerHTML = label;
            }
          });
        };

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
            restoreButtons();
            const errMsg = data.error || data.message || 'Unable to save. Please check the form and try again.';
            if (window.AppDialog && typeof window.AppDialog.alert === 'function') {
              await window.AppDialog.alert({
                title: 'Request Error',
                message: errMsg,
                tone: 'danger',
              });
            } else if (window.AppToast && typeof window.AppToast.error === 'function') {
              window.AppToast.error(errMsg, 'Request Error');
            }
            return;
          }

          if (!res.ok && res.status >= 500) {
            restoreButtons();
            AppDialog.alert({
              title: 'Server Error',
              message: 'Server error while saving. Please try again.',
              tone: 'danger',
            });
            return;
          }

          const html = await res.text();
          const dialog = isNested ? getNestedDialog() : getDialog();
          if (dialog) {
            dialog.innerHTML = html;
            initDynamicWidgets(dialog);
            bindModalForms(dialog, isNested);
            const scrollArea = dialog.querySelector('[data-modal-scroll]');
            if (scrollArea) scrollArea.scrollTop = 0;
          } else {
            restoreButtons();
          }
        } catch (err) {
          console.error('Modal form submit failed:', err);
          restoreButtons();
          AppDialog.alert({
            title: 'Network Error',
            message: 'Could not submit form. Please check your connection and try again.',
            tone: 'danger',
          });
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
        if (!res.ok) {
          let errMsg = `Failed to load form (HTTP ${res.status}).`;
          const contentType = res.headers.get('content-type') || '';
          if (contentType.includes('application/json')) {
            try {
              const data = await res.json();
              if (data && (data.error || data.message)) errMsg = data.error || data.message;
            } catch (_) {}
          }
          const box = Object.assign(document.createElement('div'), {
            className: 'p-6 text-center space-y-3 text-xs',
          });
          box.append(
            Object.assign(document.createElement('p'), {
              className: 'text-rose-600 font-semibold',
              textContent: errMsg,
            }),
            Object.assign(document.createElement('button'), {
              type: 'button',
              className: 'h-8 px-4 rounded-md border border-input bg-background cursor-pointer',
              textContent: 'Close',
              onclick: () => FormModal.close(),
            })
          );
          dialog.replaceChildren(box);
          return;
        }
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
        if (!res.ok) {
          let errMsg = `Failed to load form (HTTP ${res.status}).`;
          const contentType = res.headers.get('content-type') || '';
          if (contentType.includes('application/json')) {
            try {
              const data = await res.json();
              if (data && (data.error || data.message)) errMsg = data.error || data.message;
            } catch (_) {}
          }
          const box = Object.assign(document.createElement('div'), {
            className: 'p-6 text-center space-y-3 text-xs',
          });
          box.append(
            Object.assign(document.createElement('p'), {
              className: 'text-rose-600 font-semibold',
              textContent: errMsg,
            }),
            Object.assign(document.createElement('button'), {
              type: 'button',
              className: 'h-8 px-4 rounded-md border border-input bg-background cursor-pointer',
              textContent: 'Close',
              onclick: () => FormModal.closeNested(),
            })
          );
          dialog.replaceChildren(box);
          return;
        }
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
      if (payload && payload.message && window.AppToast) {
        window.AppToast.success(payload.message);
      }
      if (cb) cb(payload);
    },

    nudge() {
      nudgeDialog(getDialog());
    },

    nudgeNested() {
      nudgeDialog(getNestedDialog());
    },
  };

  let appDialogResolver = null;

  function applyDialogTone(tone) {
    const badge = document.getElementById('appDialogBadge');
    const confirmBtn = document.getElementById('appDialogConfirmBtn');
    if (badge) {
      if (tone === 'warning') {
        badge.className = 'w-6 h-6 rounded-md bg-amber-500/15 text-amber-600 inline-flex items-center justify-center text-xs font-extrabold';
        badge.textContent = '!';
      } else if (tone === 'primary') {
        badge.className = 'w-6 h-6 rounded-md bg-primary/15 text-primary inline-flex items-center justify-center text-xs font-extrabold';
        badge.textContent = 'i';
      } else {
        badge.className = 'w-6 h-6 rounded-md bg-rose-500/15 text-rose-600 inline-flex items-center justify-center text-xs font-extrabold';
        badge.textContent = '!';
      }
    }
    if (confirmBtn) {
      if (tone === 'warning') {
        confirmBtn.className = 'h-9 px-4 rounded-md bg-amber-600 hover:bg-amber-700 text-white text-xs font-semibold cursor-pointer shadow-sm';
      } else if (tone === 'primary') {
        confirmBtn.className = 'h-9 px-4 rounded-md bg-primary hover:bg-primary/90 text-primary-foreground text-xs font-semibold cursor-pointer shadow-sm';
      } else {
        confirmBtn.className = 'h-9 px-4 rounded-md bg-rose-600 hover:bg-rose-700 text-white text-xs font-semibold cursor-pointer shadow-sm';
      }
    }
  }

  const AppDialog = {
    open({ title, message, confirmText = 'Confirm', cancelText = 'Cancel', tone = 'danger', showCancel = true }) {
      const shell = document.getElementById('appDialogModal');
      const titleEl = document.getElementById('appDialogTitleText');
      const msgEl = document.getElementById('appDialogMessage');
      const cancelBtn = document.getElementById('appDialogCancelBtn');
      const confirmBtn = document.getElementById('appDialogConfirmBtn');

      if (!shell || !msgEl || !confirmBtn) {
        return Promise.resolve(true);
      }

      if (appDialogResolver) {
        const prev = appDialogResolver;
        appDialogResolver = null;
        prev(false);
      }

      if (titleEl) titleEl.textContent = title || (showCancel ? 'Confirm Action' : 'Notice');
      msgEl.textContent = message || '';
      if (cancelBtn) {
        cancelBtn.textContent = cancelText || 'Cancel';
        cancelBtn.classList.toggle('hidden', !showCancel);
      }
      confirmBtn.textContent = confirmText || (showCancel ? 'Confirm' : 'OK');
      applyDialogTone(tone);

      shell.classList.remove('hidden');
      shell.classList.add('flex');
      syncBodyLock();
      setTimeout(() => confirmBtn.focus(), 20);

      return new Promise((resolve) => {
        appDialogResolver = resolve;
      });
    },

    confirm(opts = {}) {
      return this.open({
        title: opts.title || 'Confirm Action',
        message: opts.message || 'Are you sure you want to proceed?',
        confirmText: opts.confirmText || 'Yes, Proceed',
        cancelText: opts.cancelText || 'Cancel',
        tone: opts.tone || 'danger',
        showCancel: true,
      });
    },

    alert(opts = {}) {
      const config = typeof opts === 'string' ? { message: opts } : opts;
      return this.open({
        title: config.title || 'Attention',
        message: config.message || '',
        confirmText: config.buttonText || 'OK',
        tone: config.tone || 'warning',
        showCancel: false,
      });
    },

    close(accepted = false) {
      const shell = document.getElementById('appDialogModal');
      if (shell) {
        shell.classList.add('hidden');
        shell.classList.remove('flex');
      }
      syncBodyLock();
      if (appDialogResolver) {
        const resolve = appDialogResolver;
        appDialogResolver = null;
        resolve(!!accepted);
      }
    },
  };

  window.FormModal = FormModal;
  window.AppDialog = AppDialog;

  document.addEventListener('DOMContentLoaded', () => {
    const appDialog = document.getElementById('appDialogModal');
    const appDialogCard = document.getElementById('appDialogCard');
    if (appDialog) {
      appDialog.addEventListener('click', (e) => {
        if (e.target === appDialog) nudgeDialog(appDialogCard);
      });
      appDialog.querySelectorAll('[data-app-dialog-cancel]').forEach((btn) => {
        btn.addEventListener('click', () => AppDialog.close(false));
      });
      const appConfirmBtn = document.getElementById('appDialogConfirmBtn');
      if (appConfirmBtn) {
        appConfirmBtn.addEventListener('click', () => AppDialog.close(true));
      }
    }

    // Intercept any form or submit button marked with data-confirm-message before AJAX/browser submit
    document.addEventListener(
      'submit',
      (e) => {
        const form = e.target;
        if (!form || form.tagName !== 'FORM') return;
        if (form.dataset.confirmBypass === '1') {
          delete form.dataset.confirmBypass;
          return;
        }
        const submitter = e.submitter || null;
        const message =
          (submitter && submitter.dataset.confirmMessage) || form.dataset.confirmMessage || '';
        if (!message) return;

        e.preventDefault();
        e.stopImmediatePropagation();

        const title =
          (submitter && submitter.dataset.confirmTitle) ||
          form.dataset.confirmTitle ||
          'Confirm Action';
        const confirmText =
          (submitter && submitter.dataset.confirmBtn) || form.dataset.confirmBtn || 'Yes, Confirm';
        const tone = (submitter && submitter.dataset.confirmTone) || form.dataset.confirmTone || 'danger';

        AppDialog.confirm({ title, message, confirmText, tone }).then((ok) => {
          if (!ok) return;
          if (submitter && submitter.dataset.confirmSetTarget) {
            const targetInput = form.querySelector(submitter.dataset.confirmSetTarget);
            if (targetInput) targetInput.value = submitter.dataset.confirmSetValue || '';
          }
          form.dataset.confirmBypass = '1';
          if (typeof form.requestSubmit === 'function') {
            form.requestSubmit(submitter || undefined);
          } else {
            form.submit();
          }
        });
      },
      true
    );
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

    // Global Escape key handler: app dialog -> dropdowns -> nested modal -> global modal -> inline modals -> page modal
    document.addEventListener('keydown', (e) => {
      if (e.key !== 'Escape') return;

      const activeAppDialog = document.getElementById('appDialogModal');
      if (activeAppDialog && !activeAppDialog.classList.contains('hidden')) {
        e.preventDefault();
        AppDialog.close(false);
        return;
      }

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
