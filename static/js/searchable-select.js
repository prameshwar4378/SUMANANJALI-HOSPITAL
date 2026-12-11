/**
 * Unified Hospital HMS - Universal Searchable Dropdown Engine
 * Transforms standard HTML <select> elements into floating, viewport-aware
 * searchable dropdowns with full 2-way form/event sync.
 */
(function () {
  'use strict';

  let activeInstance = null;

  class SearchableSelectInstance {
    constructor(selectElement) {
      this.select = selectElement;
      this.menuEl = null;
      this.searchEl = null;
      this.optionsContainer = null;
      this.focusedOptionIndex = -1;
      this.visibleOptions = [];
      this.allOptions = [];
      this.query = '';
      this.isOpen = false;
      this.init();
    }

    init() {
      if (this.select.dataset.searchableUpgraded === 'true') return;
      this.select.dataset.searchableUpgraded = 'true';

      this.triggerEl = document.createElement('div');
      this.triggerEl.className = this.buildTriggerClasses();
      this.triggerEl.tabIndex = this.select.disabled ? -1 : 0;
      this.triggerEl.setAttribute('role', 'combobox');
      this.triggerEl.setAttribute('aria-expanded', 'false');
      this.triggerEl.setAttribute('aria-haspopup', 'listbox');

      if (this.select.title) this.triggerEl.title = this.select.title;
      if (this.select.getAttribute('aria-label')) {
        this.triggerEl.setAttribute('aria-label', this.select.getAttribute('aria-label'));
      }

      this.labelEl = document.createElement('span');
      this.labelEl.className = 'searchable-select-label';

      this.chevronEl = document.createElement('span');
      this.chevronEl.className = 'searchable-select-chevron';
      this.chevronEl.innerHTML =
        '<svg viewBox="0 0 24 24" width="100%" height="100%" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"></polyline></svg>';

      this.triggerEl.appendChild(this.labelEl);
      this.triggerEl.appendChild(this.chevronEl);

      this.select.classList.add('searchable-select-hidden');
      this.select.tabIndex = -1;
      this.select.parentNode.insertBefore(this.triggerEl, this.select.nextSibling);

      this.readOptions();
      this.updateLabel();
      this.bindEvents();
    }

    buildTriggerClasses() {
      const classList = ['searchable-select-trigger'];
      if (this.select.classList.contains('w-full')) classList.push('w-full');
      if (this.select.classList.contains('h-7')) classList.push('is-h-7');
      else if (this.select.classList.contains('h-8')) classList.push('is-h-8');
      else if (this.select.classList.contains('h-10')) classList.push('is-h-10');
      else if (this.select.classList.contains('h-11')) classList.push('is-h-11');

      if (
        this.select.classList.contains('bg-transparent') ||
        this.select.classList.contains('border-0') ||
        this.select.classList.contains('border-none')
      ) {
        classList.push('is-transparent');
      }
      if (this.select.disabled) classList.push('is-disabled');
      return classList.join(' ');
    }

    readOptions() {
      this.allOptions = [];
      Array.from(this.select.options).forEach((opt, idx) => {
        const text = opt.textContent.trim();
        const value = opt.value;
        const isPlaceholder =
          !value &&
          idx === 0 &&
          (opt.getAttribute('data-placeholder') ||
            text.toLowerCase().includes('select') ||
            text.startsWith('--'));
        this.allOptions.push({
          index: idx,
          value,
          text,
          disabled: opt.disabled,
          selected: opt.selected,
          isPlaceholder,
          searchExtra: opt.dataset && opt.dataset.search ? opt.dataset.search.toLowerCase() : '',
          group: opt.parentElement && opt.parentElement.tagName === 'OPTGROUP' ? opt.parentElement.label : null,
        });
      });
    }

    updateLabel() {
      const selectedOpt = this.select.options[this.select.selectedIndex];
      if (selectedOpt) {
        const text = selectedOpt.textContent.trim();
        this.labelEl.textContent = text;
        const isPlaceholder =
          !selectedOpt.value &&
          (selectedOpt.getAttribute('data-placeholder') ||
            text.toLowerCase().includes('select') ||
            text.startsWith('--'));
        this.labelEl.classList.toggle('is-placeholder', !!isPlaceholder);
      } else {
        this.labelEl.textContent = 'Select...';
        this.labelEl.classList.add('is-placeholder');
      }
    }

    bindEvents() {
      this.triggerEl.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (this.select.disabled) return;
        this.toggle();
      });

      this.triggerEl.addEventListener('keydown', (e) => {
        if (this.select.disabled) return;
        if (['Enter', ' ', 'ArrowDown', 'ArrowUp'].includes(e.key)) {
          e.preventDefault();
          this.open();
        }
      });

      this.select.addEventListener('focus', () => {
        if (!this.select.disabled) this.triggerEl.focus();
      });

      this.select.addEventListener('mousedown', (e) => {
        e.preventDefault();
        if (!this.select.disabled) this.triggerEl.focus();
      });

      this.select.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
      });

      this.select.addEventListener('invalid', () => {
        if (!this.select.disabled) {
          this.triggerEl.classList.add('border-destructive');
          if (!this.isOpen) setTimeout(() => this.triggerEl.focus(), 0);
        }
      });

      this.select.addEventListener('change', () => {
        this.triggerEl.classList.remove('border-destructive');
        this.readOptions();
        this.updateLabel();
      });

      const self = this;
      const valueDesc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value');
      if (valueDesc && valueDesc.configurable) {
        Object.defineProperty(this.select, 'value', {
          configurable: true,
          get() { return valueDesc.get.call(this); },
          set(val) {
            valueDesc.set.call(this, val);
            self.triggerEl.classList.remove('border-destructive');
            self.readOptions();
            self.updateLabel();
            if (self.isOpen) self.renderOptionsList();
          },
        });
      }

      const idxDesc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'selectedIndex');
      if (idxDesc && idxDesc.configurable) {
        Object.defineProperty(this.select, 'selectedIndex', {
          configurable: true,
          get() { return idxDesc.get.call(this); },
          set(val) {
            idxDesc.set.call(this, val);
            self.triggerEl.classList.remove('border-destructive');
            self.readOptions();
            self.updateLabel();
            if (self.isOpen) self.renderOptionsList();
          },
        });
      }

      if (this.select.form) {
        this.select.form.addEventListener('reset', () => {
          setTimeout(() => {
            this.triggerEl.classList.remove('border-destructive');
            this.readOptions();
            this.updateLabel();
          }, 10);
        });
      }

      this.observer = new MutationObserver(() => {
        this.triggerEl.classList.toggle('is-disabled', !!this.select.disabled);
        this.triggerEl.tabIndex = this.select.disabled ? -1 : 0;
        if (this.select.disabled && this.isOpen) this.close();
        this.readOptions();
        this.updateLabel();
        if (this.isOpen) this.renderOptionsList();
      });
      this.observer.observe(this.select, {
        childList: true,
        subtree: true,
        characterData: true,
        attributes: true,
        attributeFilter: ['disabled', 'class'],
      });
      this.select._searchableInstance = this;
    }

    toggle() {
      this.isOpen ? this.close() : this.open();
    }

    open() {
      if (this.isOpen || this.select.disabled) return;
      if (activeInstance && activeInstance !== this) activeInstance.close();
      activeInstance = this;

      this.readOptions();
      this.isOpen = true;
      this.triggerEl.classList.add('is-active');
      this.triggerEl.setAttribute('aria-expanded', 'true');

      this.buildMenu();
      this.positionMenu();

      requestAnimationFrame(() => {
        if (this.searchEl) {
          this.searchEl.focus();
          this.searchEl.select();
        }
      });
      this.bindDismissListeners();
    }

    close() {
      if (!this.isOpen) return;
      this.isOpen = false;
      this.triggerEl.classList.remove('is-active');
      this.triggerEl.setAttribute('aria-expanded', 'false');

      if (this.menuEl && this.menuEl.parentNode) this.menuEl.parentNode.removeChild(this.menuEl);
      this.menuEl = null;
      this.searchEl = null;
      this.optionsContainer = null;
      this.quickAddEl = null;
      this.query = '';
      this.focusedOptionIndex = -1;

      this.unbindDismissListeners();
      if (activeInstance === this) activeInstance = null;
    }

    buildMenu() {
      this.menuEl = document.createElement('div');
      this.menuEl.className = 'searchable-select-menu';
      this.menuEl.setAttribute('role', 'listbox');

      const header = document.createElement('div');
      header.className = 'searchable-select-search-header';
      header.innerHTML =
        '<svg class="searchable-select-search-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"></circle><line x1="21" y1="21" x2="16.65" y2="16.65"></line></svg>';

      this.searchEl = document.createElement('input');
      this.searchEl.type = 'text';
      this.searchEl.className = 'searchable-select-search-input';
      this.searchEl.placeholder = 'Type to search...';
      this.searchEl.autocomplete = 'off';
      this.searchEl.spellcheck = false;

      this.clearSearchBtn = document.createElement('button');
      this.clearSearchBtn.type = 'button';
      this.clearSearchBtn.className = 'searchable-select-search-clear';
      this.clearSearchBtn.style.display = 'none';
      this.clearSearchBtn.innerHTML =
        '<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"></line><line x1="6" y1="6" x2="18" y2="18"></line></svg>';

      header.appendChild(this.searchEl);
      header.appendChild(this.clearSearchBtn);
      this.menuEl.appendChild(header);

      this.searchEl.addEventListener('input', () => {
        this.query = this.searchEl.value.trim().toLowerCase();
        this.clearSearchBtn.style.display = this.query ? 'flex' : 'none';
        this.focusedOptionIndex = 0;
        this.renderOptionsList();
      });

      this.clearSearchBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        this.searchEl.value = '';
        this.query = '';
        this.clearSearchBtn.style.display = 'none';
        this.searchEl.focus();
        this.renderOptionsList();
      });

      this.searchEl.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') {
          e.preventDefault();
          e.stopPropagation();
          this.close();
          this.triggerEl.focus();
        } else if (e.key === 'ArrowDown') {
          e.preventDefault();
          this.navigateOptions(1);
        } else if (e.key === 'ArrowUp') {
          e.preventDefault();
          this.navigateOptions(-1);
        } else if (e.key === 'Enter') {
          e.preventDefault();
          this.selectFocusedOption();
        } else if (e.key === 'Tab') {
          this.close();
        }
      });

      this.optionsContainer = document.createElement('div');
      this.optionsContainer.className = 'searchable-select-options-list';
      this.menuEl.appendChild(this.optionsContainer);

      document.body.appendChild(this.menuEl);
      this.renderOptionsList();
    }

    renderOptionsList() {
      if (!this.optionsContainer) return;
      this.optionsContainer.innerHTML = '';
      if (this.quickAddEl && this.quickAddEl.parentNode) {
        this.quickAddEl.parentNode.removeChild(this.quickAddEl);
      }
      this.quickAddEl = null;

      const filtered = this.allOptions.filter((opt) => {
        if (!this.query) return true;
        return (
          opt.text.toLowerCase().includes(this.query) ||
          (opt.searchExtra && opt.searchExtra.includes(this.query)) ||
          (opt.value && opt.value.toLowerCase().includes(this.query))
        );
      });
      this.visibleOptions = filtered;

      const hasQuickAdd = Boolean((this.select.dataset.quickAddUrl || '').trim());

      if (filtered.length === 0) {
        const empty = document.createElement('div');
        empty.className = 'searchable-select-empty';
        empty.innerHTML = this.query
          ? `No options matching "<strong>${this.escapeHtml(this.searchEl.value)}</strong>"`
          : 'No records found';
        this.optionsContainer.appendChild(empty);
        if (hasQuickAdd) {
          this.renderQuickAddAction((this.searchEl?.value || '').trim());
        }
        return;
      }

      let currentGroup = null;
      filtered.forEach((opt, idx) => {
        if (opt.group && opt.group !== currentGroup) {
          currentGroup = opt.group;
          const grp = document.createElement('div');
          grp.className = 'searchable-select-group-header';
          grp.textContent = currentGroup;
          this.optionsContainer.appendChild(grp);
        }

        const isSelected = this.select.selectedIndex === opt.index;
        const optEl = document.createElement('div');
        optEl.className =
          'searchable-select-option' +
          (isSelected ? ' is-selected' : '') +
          (opt.disabled ? ' is-disabled' : '') +
          (idx === this.focusedOptionIndex ? ' is-focused' : '');
        optEl.setAttribute('role', 'option');
        optEl.setAttribute('aria-selected', isSelected ? 'true' : 'false');
        optEl.dataset.optionIndex = opt.index;

        const textSpan = document.createElement('span');
        textSpan.className = 'searchable-select-option-text';
        textSpan.innerHTML = this.highlightMatch(opt.text, this.query);
        optEl.appendChild(textSpan);

        if (isSelected) {
          const checkIcon = document.createElement('span');
          checkIcon.className = 'searchable-select-check-icon';
          checkIcon.innerHTML =
            '<svg viewBox="0 0 24 24" width="100%" height="100%" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"></polyline></svg>';
          optEl.appendChild(checkIcon);
        }

        optEl.addEventListener('click', (e) => {
          e.stopPropagation();
          if (!opt.disabled) this.selectOption(opt.index);
        });
        optEl.addEventListener('mouseenter', () => this.setFocusedIndex(idx, false));
        this.optionsContainer.appendChild(optEl);
      });

      if (hasQuickAdd) {
        this.renderQuickAddAction((this.searchEl?.value || '').trim());
      }

      this.scrollFocusedOptionIntoView();
    }

    renderQuickAddAction(rawQuery) {
      const quickAddUrl = (this.select.dataset.quickAddUrl || '').trim();
      const targetParent = this.menuEl || this.optionsContainer;
      if (!quickAddUrl || !targetParent) return;

      const label = (this.select.dataset.quickAddLabel || 'Add New Record').trim();
      const size = (this.select.dataset.quickAddSize || 'xl').trim();
      const unitSelector = (this.select.dataset.quickAddUnitSelector || '').trim();

      const wrap = document.createElement('div');
      wrap.className = 'searchable-select-quick-add';

      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'searchable-select-quick-add-btn';
      btn.innerHTML =
        `<span class="searchable-select-quick-add-plus" aria-hidden="true">` +
        `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round">` +
        `<line x1="12" y1="5" x2="12" y2="19"></line><line x1="5" y1="12" x2="19" y2="12"></line>` +
        `</svg></span>` +
        `<span>${this.escapeHtml(label)}</span>`;

      btn.addEventListener('mousedown', (e) => {
        e.preventDefault();
        e.stopPropagation();
      });

      btn.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        this.openQuickAddModal(quickAddUrl, { rawQuery, size, unitSelector });
      });

      wrap.appendChild(btn);
      this.quickAddEl = wrap;
      targetParent.appendChild(wrap);
    }

    openQuickAddModal(baseUrl, opts = {}) {
      const typedName = ((this.searchEl && this.searchEl.value) || opts.rawQuery || '').trim();
      let targetUrl = baseUrl;
      try {
        const url = new URL(baseUrl, window.location.origin);
        url.searchParams.set('inline', '1');
        if (typedName) {
          url.searchParams.set('name', typedName);
        }
        if (opts.unitSelector) {
          const scope = this.select.closest('form') || document;
          const unitEl = scope.querySelector(opts.unitSelector) || document.querySelector(opts.unitSelector);
          if (unitEl && unitEl.value) {
            url.searchParams.set('unit', String(unitEl.value));
          }
        }
        targetUrl = url.pathname + url.search;
      } catch (err) {
        console.warn('Quick-add URL parse failed:', err);
      }

      this.close();

      if (!window.FormModal || typeof window.FormModal.openNested !== 'function') {
        window.location.href = targetUrl;
        return;
      }

      window.FormModal.openNested(targetUrl, {
        size: opts.size || 'xl',
        onSuccess: (payload) => {
          if (!payload) return;
          const record =
            payload.record ||
            payload.doctor ||
            payload.patient ||
            payload.service ||
            payload.unit ||
            payload.role ||
            payload.item ||
            (payload.id != null ? payload : null);
          const evt = new CustomEvent('searchable-select:quick-added', {
            bubbles: true,
            cancelable: true,
            detail: { payload, record, select: this.select },
          });
          const shouldDefaultSelect = this.select.dispatchEvent(evt);

          if (shouldDefaultSelect && record && record.id != null) {
            const val = String(record.id);
            const lbl = String(record.option_label || record.label || record.name || val);
            let existing = Array.from(this.select.options).find((o) => String(o.value) === val);
            if (!existing) {
              existing = document.createElement('option');
              existing.value = val;
              existing.textContent = lbl;
              this.select.appendChild(existing);
            } else if (lbl) {
              existing.textContent = lbl;
            }
            this.select.value = val;
            SearchableSelect.refresh(this.select);
            this.select.dispatchEvent(new Event('input', { bubbles: true }));
            this.select.dispatchEvent(new Event('change', { bubbles: true }));
          }

          if (this.triggerEl && typeof this.triggerEl.focus === 'function') {
            this.triggerEl.focus();
          }
        },
      });
    }

    positionMenu() {
      if (!this.menuEl || !this.triggerEl) return;
      const rect = this.triggerEl.getBoundingClientRect();
      const vw = window.innerWidth;
      const vh = window.innerHeight;
      const menuWidth = Math.max(rect.width, 220);
      this.menuEl.style.width = `${menuWidth}px`;

      let left = rect.left;
      if (left + menuWidth > vw - 10) left = vw - menuWidth - 10;
      if (left < 10) left = 10;
      this.menuEl.style.left = `${left}px`;

      const hasQuickAdd = Boolean((this.select.dataset.quickAddUrl || '').trim());
      const estimatedHeight = Math.min(310, this.allOptions.length * 34 + (hasQuickAdd ? 115 : 60));
      const spaceBelow = vh - rect.bottom;
      const spaceAbove = rect.top;

      if (spaceBelow < 220 && spaceAbove > spaceBelow) {
        this.menuEl.classList.add('is-flipped');
        this.menuEl.style.top = `${Math.max(10, rect.top - estimatedHeight - 4)}px`;
      } else {
        this.menuEl.classList.remove('is-flipped');
        this.menuEl.style.top = `${rect.bottom + 4}px`;
      }
    }

    navigateOptions(direction) {
      if (this.visibleOptions.length === 0) return;
      let newIdx = this.focusedOptionIndex + direction;
      if (newIdx < 0) newIdx = this.visibleOptions.length - 1;
      if (newIdx >= this.visibleOptions.length) newIdx = 0;
      this.setFocusedIndex(newIdx, true);
    }

    setFocusedIndex(idx, scroll) {
      this.focusedOptionIndex = idx;
      this.optionsContainer.querySelectorAll('.searchable-select-option').forEach((item, i) => {
        item.classList.toggle('is-focused', i === idx);
      });
      if (scroll) this.scrollFocusedOptionIntoView();
    }

    scrollFocusedOptionIntoView() {
      const focusedEl = this.optionsContainer.querySelector('.searchable-select-option.is-focused');
      if (focusedEl) focusedEl.scrollIntoView({ block: 'nearest' });
    }

    selectFocusedOption() {
      if (this.visibleOptions.length === 0) return;
      const target = this.visibleOptions[Math.max(0, this.focusedOptionIndex)];
      if (target && !target.disabled) this.selectOption(target.index);
    }

    selectOption(index) {
      this.select.selectedIndex = index;
      this.updateLabel();
      this.close();
      this.triggerEl.focus();

      this.select.dispatchEvent(new Event('input', { bubbles: true }));
      let onchangeFired = false;
      const originalOnchange = this.select.onchange;
      if (typeof originalOnchange === 'function') {
        this.select.onchange = function (ev) {
          onchangeFired = true;
          return originalOnchange.call(this, ev);
        };
      }
      this.select.dispatchEvent(new Event('change', { bubbles: true }));
      if (typeof originalOnchange === 'function' && !onchangeFired) originalOnchange.call(this.select);
      if (typeof originalOnchange === 'function') this.select.onchange = originalOnchange;
    }

    bindDismissListeners() {
      this._onOutsideClick = (e) => {
        if (!this.isOpen) return;
        if (this.triggerEl.contains(e.target) || (this.menuEl && this.menuEl.contains(e.target))) return;
        this.close();
      };
      this._onWindowResize = () => { if (this.isOpen) this.close(); };
      this._onWindowScroll = (e) => {
        if (this.menuEl && this.menuEl.contains(e.target)) return;
        if (this.isOpen) this.close();
      };
      setTimeout(() => {
        document.addEventListener('click', this._onOutsideClick, true);
        window.addEventListener('resize', this._onWindowResize, { passive: true });
        window.addEventListener('scroll', this._onWindowScroll, { capture: true, passive: true });
      }, 10);
    }

    unbindDismissListeners() {
      if (this._onOutsideClick) document.removeEventListener('click', this._onOutsideClick, true);
      if (this._onWindowResize) window.removeEventListener('resize', this._onWindowResize);
      if (this._onWindowScroll) window.removeEventListener('scroll', this._onWindowScroll, true);
      this._onOutsideClick = this._onWindowResize = this._onWindowScroll = null;
    }

    highlightMatch(text, query) {
      const raw = text == null ? '' : String(text);
      if (!query) return this.escapeHtml(raw);
      const regex = new RegExp(`(${this.escapeRegex(String(query))})`, 'gi');
      let out = '';
      let lastIdx = 0;
      let match;
      while ((match = regex.exec(raw)) !== null) {
        if (match[0].length === 0) break;
        if (match.index > lastIdx) out += this.escapeHtml(raw.slice(lastIdx, match.index));
        out += '<mark>' + this.escapeHtml(match[0]) + '</mark>';
        lastIdx = match.index + match[0].length;
      }
      if (lastIdx < raw.length) out += this.escapeHtml(raw.slice(lastIdx));
      return out;
    }

    escapeHtml(str) {
      return !str
        ? ''
        : String(str).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#039;');
    }

    escapeRegex(str) {
      return str.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    }
  }

  const SearchableSelect = {
    upgrade(selectElement) {
      if (!selectElement || selectElement.tagName !== 'SELECT') return null;
      if (
        selectElement.classList.contains('sr-only') ||
        selectElement.hasAttribute('data-no-search') ||
        selectElement.dataset.searchableUpgraded === 'true'
      ) return null;
      return new SearchableSelectInstance(selectElement);
    },
    initAll(root = document) {
      if (!root) return;
      root.querySelectorAll('select:not(.sr-only):not([data-no-search]):not(.searchable-select-hidden)').forEach((s) => {
        SearchableSelect.upgrade(s);
      });
    },
    refresh(selectElement) {
      if (!selectElement || !selectElement._searchableInstance) return;
      const inst = selectElement._searchableInstance;
      inst.triggerEl.classList.toggle('is-disabled', !!selectElement.disabled);
      inst.triggerEl.tabIndex = selectElement.disabled ? -1 : 0;
      inst.readOptions();
      inst.updateLabel();
      if (inst.isOpen) inst.renderOptionsList();
    },
    closeActive() {
      if (activeInstance && activeInstance.isOpen) {
        const trigger = activeInstance.triggerEl;
        activeInstance.close();
        if (trigger && trigger.focus) trigger.focus();
        return true;
      }
      return false;
    },
  };

  window.SearchableSelect = SearchableSelect;

  window.bindUnitDoctorAutoSelect = function (root, opts = {}) {
    const scope = root || document;
    const selector = opts.dataSelector || '#unitDoctorsData';
    const unitSel = scope.querySelector(opts.unitSelector || '#id_billing_unit');
    const docSel = scope.querySelector(opts.doctorSelector || '#id_doctor');
    const dataEl = scope.querySelector(selector) || document.querySelector(selector);
    if (!unitSel || !docSel || !dataEl) return;

    let unitDoctorsMap = {};
    try {
      unitDoctorsMap = JSON.parse(dataEl.textContent || '{}');
    } catch (e) {
      return;
    }

    function applyUnitDoctors(preserveExisting, preferredDocId) {
      const unitId = String(unitSel.value || '');
      const docs = unitDoctorsMap[unitId] || [];
      const currentVal = String(docSel.value || '');

      docSel.innerHTML = '';
      if (!docs.length || (opts.allowEmpty !== false && docs.length !== 1)) {
        const blank = document.createElement('option');
        blank.value = '';
        blank.textContent = docs.length ? '-- Select Doctor --' : '-- No Doctor Assigned --';
        docSel.appendChild(blank);
      }

      docs.forEach((d) => {
        const opt = document.createElement('option');
        opt.value = d.id;
        opt.textContent = d.label;
        docSel.appendChild(opt);
      });

      const preferredStr = preferredDocId != null ? String(preferredDocId) : '';
      const hasPreferred = preferredStr && docs.some((d) => String(d.id) === preferredStr);
      const hasMatch = preserveExisting && docs.some((d) => String(d.id) === currentVal);
      if (hasPreferred) {
        docSel.value = preferredStr;
      } else if (hasMatch) {
        docSel.value = currentVal;
      } else if (docs.length >= 1) {
        docSel.value = String(docs[0].id);
      } else {
        docSel.value = '';
      }

      if (window.SearchableSelect) window.SearchableSelect.refresh(docSel);
      docSel.dispatchEvent(new Event('change'));
    }

    docSel.addEventListener('searchable-select:quick-added', (e) => {
      const detail = e.detail || {};
      const payload = detail.payload || {};
      const newDoc = payload.doctor || detail.record;
      if (!newDoc || newDoc.id == null) return;

      const docEntry = {
        id: newDoc.id,
        name: newDoc.name || newDoc.label || String(newDoc.id),
        label: newDoc.label || newDoc.name || String(newDoc.id),
      };

      const targetUnitIds =
        Array.isArray(newDoc.unit_ids) && newDoc.unit_ids.length
          ? newDoc.unit_ids.map((uid) => String(uid))
          : unitSel.value
            ? [String(unitSel.value)]
            : [];

      targetUnitIds.forEach((uid) => {
        if (!Array.isArray(unitDoctorsMap[uid])) unitDoctorsMap[uid] = [];
        const existingIdx = unitDoctorsMap[uid].findIndex((d) => String(d.id) === String(docEntry.id));
        if (existingIdx >= 0) {
          unitDoctorsMap[uid][existingIdx] = docEntry;
        } else {
          unitDoctorsMap[uid].push(docEntry);
        }
      });

      const currentUnitId = String(unitSel.value || '');
      if (targetUnitIds.length && (!currentUnitId || !targetUnitIds.includes(currentUnitId))) {
        const matchedUnitOpt = Array.from(unitSel.options).find((o) => targetUnitIds.includes(String(o.value)));
        if (matchedUnitOpt) {
          unitSel.value = matchedUnitOpt.value;
          if (window.SearchableSelect) window.SearchableSelect.refresh(unitSel);
        }
      }

      e.preventDefault();
      applyUnitDoctors(false, String(docEntry.id));
    });

    unitSel.addEventListener('change', () => applyUnitDoctors(false));
    applyUnitDoctors(true);
  };

  window.bindOpdFeeAutoFill = function (root) {
    const scope = root || document;
    const dataEl = scope.querySelector('#opdFeeDefaultsData') || document.querySelector('#opdFeeDefaultsData');
    const unitSel = scope.querySelector('#id_billing_unit');
    const docSel = scope.querySelector('#id_doctor');
    const srvSel = scope.querySelector('#id_consult_service');
    const feeInp = scope.querySelector('#id_consult_fee');
    const descInp = scope.querySelector('#id_consult_description');
    const pushCb = scope.querySelector('input[name="push_consult_fee"]');
    const instantCb = scope.querySelector('input[name="create_consult_invoice"]');
    const fieldsWrap = scope.querySelector('#opdFeeFieldsWrap');
    if (!feeInp) return;

    let defaultsData = { doctor_fees: {}, unit_consult_services: {}, unit_services: {} };
    if (dataEl) {
      try {
        defaultsData = JSON.parse(dataEl.textContent || '{}') || defaultsData;
      } catch (e) {}
    }
    if (!defaultsData.unit_services) defaultsData.unit_services = {};

    feeInp.addEventListener('input', () => {
      feeInp.dataset.userEdited = '1';
    });
    if (descInp) {
      descInp.addEventListener('input', () => {
        descInp.dataset.userEdited = '1';
      });
    }

    function cleanDisplayName(sel) {
      const opt = sel && sel.options[sel.selectedIndex];
      return opt && opt.value ? opt.textContent.replace(/\s*\([^)]*\)\s*$/, '').trim() : '';
    }

    function findSelectedService() {
      if (!srvSel || !srvSel.value) return null;
      const unitId = unitSel ? String(unitSel.value || '') : '';
      const list = defaultsData.unit_services[unitId] || [];
      return list.find((s) => String(s.id) === String(srvSel.value)) || null;
    }

    function applyServiceOptionsForUnit(preserveExisting, preferredServiceId) {
      if (!srvSel) return;
      const unitId = unitSel ? String(unitSel.value || '') : '';
      const list = defaultsData.unit_services[unitId] || [];
      const prevVal = String(srvSel.value || '');

      srvSel.innerHTML = '';
      const blankOpt = document.createElement('option');
      blankOpt.value = '';
      blankOpt.textContent = '-- Custom / Doctor Fee Only --';
      srvSel.appendChild(blankOpt);

      list.forEach((s) => {
        const opt = document.createElement('option');
        opt.value = String(s.id);
        opt.textContent = s.label || `${s.name} (₹${s.price})`;
        opt.dataset.price = s.price || '0.00';
        opt.dataset.name = s.name || '';
        srvSel.appendChild(opt);
      });

      const prefStr = preferredServiceId != null ? String(preferredServiceId) : '';
      if (prefStr && list.some((s) => String(s.id) === prefStr)) {
        srvSel.value = prefStr;
      } else if (preserveExisting && prevVal && list.some((s) => String(s.id) === prevVal)) {
        srvSel.value = prevVal;
      } else {
        const defaultConsult = list.find((s) => s.is_consult);
        srvSel.value = defaultConsult ? String(defaultConsult.id) : '';
      }
      if (window.SearchableSelect) window.SearchableSelect.refresh(srvSel);
    }

    function refreshFeeDefaults(opts = {}) {
      const forceReset = !!opts.force;
      const unitId = unitSel ? String(unitSel.value || '') : '';
      const docId = docSel ? String(docSel.value || '') : '';
      const docFees = defaultsData.doctor_fees || {};
      const chosenSrv = findSelectedService();
      const unitConsultFallback = (defaultsData.unit_consult_services || {})[unitId] || null;
      const docFeeNum = parseFloat(docFees[docId] || '0') || 0;

      let chosenFee = 0;
      if (chosenSrv) {
        chosenFee = parseFloat(chosenSrv.price || '0') || 0;
      } else {
        const srvFallbackFee = !srvSel && unitConsultFallback ? parseFloat(unitConsultFallback.price || '0') || 0 : 0;
        chosenFee = docFeeNum > 0 ? docFeeNum : srvFallbackFee;
      }

      if (forceReset) {
        delete feeInp.dataset.userEdited;
        if (descInp) delete descInp.dataset.userEdited;
      }

      if (feeInp.dataset.userEdited !== '1') {
        feeInp.value = chosenFee.toFixed(2);
      }
      if (descInp && descInp.dataset.userEdited !== '1') {
        const rawDoc = cleanDisplayName(docSel);
        const unitName = cleanDisplayName(unitSel);
        const activeSrv = chosenSrv || (!srvSel ? unitConsultFallback : null);
        if (activeSrv && activeSrv.name) {
          descInp.value = rawDoc ? `${activeSrv.name} (${rawDoc})` : activeSrv.name;
        } else if (unitName) {
          descInp.value = rawDoc ? `${unitName} OPD Consultation (${rawDoc})` : `${unitName} OPD Consultation`;
        } else {
          descInp.value = 'OPD Consultation Fee';
        }
      }
    }

    function syncVisibility() {
      if (!fieldsWrap) return;
      const active =
        (pushCb ? pushCb.checked : true) || (instantCb ? instantCb.checked : false);
      fieldsWrap.classList.toggle('opacity-50', !active);
      fieldsWrap.querySelectorAll('input, select').forEach((el) => {
        el.disabled = !active;
      });
      if (srvSel && window.SearchableSelect) {
        window.SearchableSelect.refresh(srvSel);
      }
    }

    if (unitSel) {
      unitSel.addEventListener('change', () => {
        applyServiceOptionsForUnit(false);
        refreshFeeDefaults({ force: true });
      });
    }
    if (srvSel) {
      srvSel.addEventListener('searchable-select:quick-added', (e) => {
        const detail = e.detail || {};
        const rec = detail.record;
        if (!rec || rec.id == null) return;
        const targetUid = String(rec.unit_id || (unitSel ? unitSel.value : '') || '');
        if (!targetUid) return;
        const priceStr = (parseFloat(rec.price || '0') || 0).toFixed(2);
        const isConsult = String(rec.category || '').toUpperCase() === 'CONSULTATION';
        const entry = {
          id: String(rec.id),
          name: rec.name || rec.label || String(rec.id),
          price: priceStr,
          tax: rec.tax || '0.00',
          category: rec.category || '',
          is_consult: isConsult,
          label: `${rec.name || rec.label} (₹${priceStr})`,
        };
        if (!Array.isArray(defaultsData.unit_services[targetUid])) {
          defaultsData.unit_services[targetUid] = [];
        }
        if (!defaultsData.unit_services[targetUid].some((x) => String(x.id) === entry.id)) {
          defaultsData.unit_services[targetUid].unshift(entry);
        }
        if (isConsult) {
          if (!defaultsData.unit_consult_services) defaultsData.unit_consult_services = {};
          defaultsData.unit_consult_services[targetUid] = entry;
        }
        e.preventDefault();
        if (unitSel && String(unitSel.value || '') !== targetUid) {
          unitSel.value = targetUid;
          if (window.SearchableSelect) window.SearchableSelect.refresh(unitSel);
          unitSel.dispatchEvent(new Event('change'));
        }
        applyServiceOptionsForUnit(false, entry.id);
        refreshFeeDefaults({ force: true });
      });
      srvSel.addEventListener('change', () => refreshFeeDefaults({ force: true }));
    }
    if (docSel) {
      docSel.addEventListener(
        'searchable-select:quick-added',
        (e) => {
          const d = e.detail || {};
          const newDoc = (d.payload && d.payload.doctor) || d.record;
          if (newDoc && newDoc.id != null && newDoc.consultation_fee != null) {
            if (!defaultsData.doctor_fees) defaultsData.doctor_fees = {};
            defaultsData.doctor_fees[String(newDoc.id)] = String(newDoc.consultation_fee);
          }
        },
        true
      );
      docSel.addEventListener('change', () => refreshFeeDefaults({ force: false }));
    }
    if (pushCb) {
      pushCb.addEventListener('change', () => {
        if (!pushCb.checked && instantCb) instantCb.checked = false;
        syncVisibility();
      });
    }
    if (instantCb && pushCb) {
      instantCb.addEventListener('change', () => {
        if (instantCb.checked) pushCb.checked = true;
        syncVisibility();
      });
    }
    applyServiceOptionsForUnit(true);
    syncVisibility();
  };
  // Prevent clicking a <label> from activating the hidden native <select> popup;
  // only clicking the custom dropdown box itself opens the searchable options.
  document.addEventListener(
    'click',
    (e) => {
      if (e.target && e.target.closest && e.target.closest('.searchable-select-trigger, .searchable-select-menu')) {
        return;
      }
      const label = e.target && e.target.closest ? e.target.closest('label') : null;
      if (!label) return;
      const forId = label.getAttribute('for');
      const target = forId ? document.getElementById(forId) : label.querySelector('select');
      if (target && target.tagName === 'SELECT' && target._searchableInstance) {
        e.preventDefault();
        if (!target.disabled) {
          target._searchableInstance.triggerEl.focus();
        }
      }
    },
    true
  );

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => SearchableSelect.initAll(document.body));
  } else {
    SearchableSelect.initAll(document.body);
  }
  document.addEventListener('htmx:afterSwap', (e) => {
    if (e.detail && e.detail.target) SearchableSelect.initAll(e.detail.target);
  });
  document.addEventListener('htmx:afterSettle', (e) => {
    if (e.detail && e.detail.target) SearchableSelect.initAll(e.detail.target);
  });
})();
