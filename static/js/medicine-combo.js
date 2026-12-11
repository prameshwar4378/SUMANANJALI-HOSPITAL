/**
 * Unified Hospital HMS - Free-Text Searchable Medicine Combobox & Package Group Engine
 * Combines dropdown selection + auto-fill with unrestricted custom text input fallback.
 */
(function () {
  'use strict';

  let activeMenuInstance = null;

  function escapeHtml(str) {
    return String(str || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function normMedName(str) {
    return String(str || '').trim().toLowerCase();
  }

  function escapeRegex(str) {
    return String(str || '').replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }

  function highlightMatch(text, query) {
    const raw = String(text || '');
    const q = String(query || '').trim();
    if (!q) return escapeHtml(raw);
    const rx = new RegExp(`(${escapeRegex(q)})`, 'gi');
    let out = '';
    let last = 0;
    let m;
    while ((m = rx.exec(raw)) !== null) {
      if (m[0].length === 0) break;
      if (m.index > last) out += escapeHtml(raw.slice(last, m.index));
      out += '<mark>' + escapeHtml(m[0]) + '</mark>';
      last = m.index + m[0].length;
    }
    if (last < raw.length) out += escapeHtml(raw.slice(last));
    return out;
  }

  function setRowFieldValue(row, selectors, newVal, forceOverwrite) {
    if (newVal == null) return;
    const strVal = String(newVal).trim();
    if (!strVal) return;
    const el = row.querySelector(selectors);
    if (!el) return;
    if (el.tagName === 'SELECT') {
      if (!forceOverwrite && el.dataset.userEdited === '1') {
        return;
      }
      const targetOpt = Array.from(el.options).find(
        (o) =>
          o.value.toLowerCase() === strVal.toLowerCase() ||
          o.textContent.trim().toLowerCase() === strVal.toLowerCase()
      );
      if (targetOpt) {
        el.value = targetOpt.value;
        if (forceOverwrite) delete el.dataset.userEdited;
      }
      return;
    }
    const cur = (el.value || '').trim();
    if (forceOverwrite || !cur || el.dataset.autoFilled === '1') {
      el.value = strVal;
      el.dataset.autoFilled = '1';
      el.dispatchEvent(new Event('input', { bubbles: true }));
    }
  }

  function applyMedicineDefaults(row, med, forceOverwrite) {
    if (!row || !med) return;
    const hiddenId = row.querySelector('input[name="med_item_id"]');
    if (hiddenId) hiddenId.value = med.id != null ? String(med.id) : '';
    setRowFieldValue(row, 'input[name="med_dosage"]', med.dosage, forceOverwrite);
    setRowFieldValue(row, '[name="med_site"], [name="med_side"]', med.site || med.site_or_eye, forceOverwrite);
    setRowFieldValue(row, 'input[name="med_frequency"]', med.frequency, forceOverwrite);
    setRowFieldValue(row, 'input[name="med_duration"]', med.duration, forceOverwrite);
    setRowFieldValue(row, 'input[name="med_instructions"]', med.instructions, forceOverwrite);
  }

  class MedicineComboInstance {
    constructor(inputEl, getCatalogFn, opts = {}) {
      this.input = inputEl;
      this.getCatalog = typeof getCatalogFn === 'function' ? getCatalogFn : () => [];
      this.opts = opts || {};
      this.menuEl = null;
      this.isOpen = false;
      this.focusedIdx = -1;
      this.visibleItems = [];
      this.init();
    }

    init() {
      if (this.input.dataset.medComboInit === 'true') return;
      this.input.dataset.medComboInit = 'true';
      this.input.setAttribute('autocomplete', 'off');

      let wrap = this.input.parentElement;
      if (!wrap || !wrap.classList.contains('med-combo-wrap')) {
        wrap = document.createElement('div');
        const colClasses = Array.from(this.input.classList).filter((c) => c.includes('col-span'));
        wrap.className = 'med-combo-wrap relative flex items-center ' + colClasses.join(' ');
        colClasses.forEach((c) => this.input.classList.remove(c));
        this.input.classList.add('w-full', 'pr-7');
        this.input.parentNode.insertBefore(wrap, this.input);
        wrap.appendChild(this.input);
      }

      if (!wrap.querySelector('.med-combo-toggle')) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.tabIndex = -1;
        btn.className =
          'med-combo-toggle absolute right-1.5 top-1/2 -translate-y-1/2 w-5 h-5 inline-flex items-center justify-center rounded text-muted-foreground hover:text-foreground hover:bg-muted/70 cursor-pointer';
        btn.title = 'Browse / search medicine catalog';
        btn.innerHTML =
          '<svg viewBox="0 0 24 24" class="w-3.5 h-3.5" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"></polyline></svg>';
        btn.addEventListener('mousedown', (e) => {
          e.preventDefault();
          e.stopPropagation();
        });
        btn.addEventListener('click', (e) => {
          e.preventDefault();
          e.stopPropagation();
          if (this.isOpen) this.close();
          else {
            this.input.focus();
            this.open(true);
          }
        });
        wrap.appendChild(btn);
      }

      const row = this.input.closest('.med-rx-row, .edit-med-row, .group-med-row') || this.input.parentElement;
      if (row) {
        row
          .querySelectorAll('input[name="med_dosage"], input[name="med_site"], input[name="med_frequency"], input[name="med_duration"], input[name="med_instructions"]')
          .forEach((el) => {
            el.addEventListener('input', () => {
              delete el.dataset.autoFilled;
            });
          });
        row
          .querySelectorAll('select[name="med_side"], select[name="med_site"]')
          .forEach((sel) => {
            sel.addEventListener('change', () => {
              sel.dataset.userEdited = '1';
            });
          });
      }

      this.input.addEventListener('focus', () => this.open(false));
      this.input.addEventListener('input', () => {
        const curRow = this.input.closest('.med-rx-row, .edit-med-row, .group-med-row');
        const hiddenId = curRow && curRow.querySelector('input[name="med_item_id"]');
        if (hiddenId) hiddenId.value = '';
        if (typeof this.opts.onRowChanged === 'function') this.opts.onRowChanged();
        else this.syncDuplicateHighlight();
        if (!this.isOpen) this.open(true);
        else this.renderMenu();
      });
      this.input.addEventListener('change', () => {
        if (typeof this.opts.onRowChanged === 'function') this.opts.onRowChanged();
        else this.syncDuplicateHighlight();
      });
      this.input.addEventListener('keydown', (e) => {
        if (e.key === 'ArrowDown') {
          e.preventDefault();
          if (!this.isOpen) {
            this.open(true);
          } else if (this.visibleItems.length) {
            this.focusedIdx = (this.focusedIdx + 1) % this.visibleItems.length;
            this.highlightFocused();
          }
        } else if (e.key === 'ArrowUp') {
          if (this.isOpen && this.visibleItems.length) {
            e.preventDefault();
            this.focusedIdx = (this.focusedIdx - 1 + this.visibleItems.length) % this.visibleItems.length;
            this.highlightFocused();
          }
        } else if (e.key === 'Enter' && this.isOpen) {
          if (this.focusedIdx >= 0 && this.visibleItems[this.focusedIdx]) {
            e.preventDefault();
            this.selectMedicine(this.visibleItems[this.focusedIdx]);
          } else {
            this.close();
          }
        } else if (e.key === 'Escape' && this.isOpen) {
          e.preventDefault();
          e.stopPropagation();
          this.close();
        } else if (e.key === 'Tab' && this.isOpen) {
          this.close();
        }
      });
      this.input._medComboInstance = this;
    }

    getOtherRowEntries() {
      const container = this.opts.rowsContainer || this.input.closest('form') || document;
      const usedNames = new Set();
      const usedIds = new Set();
      container.querySelectorAll('input[name="med_name"]').forEach((otherInp) => {
        if (otherInp === this.input) return;
        const n = normMedName(otherInp.value);
        if (n) usedNames.add(n);
        const otherRow = otherInp.closest('.med-rx-row, .edit-med-row, .group-med-row');
        const hid = otherRow && otherRow.querySelector('input[name="med_item_id"]');
        if (hid && String(hid.value || '').trim()) {
          usedIds.add(String(hid.value).trim());
        }
      });
      return { names: usedNames, ids: usedIds };
    }

    syncDuplicateHighlight() {
      const q = normMedName(this.input.value);
      const isDup = Boolean(q && this.getOtherRowEntries().names.has(q));
      this.input.classList.toggle('border-rose-500', isDup);
      this.input.classList.toggle('ring-1', isDup);
      this.input.classList.toggle('ring-rose-500/40', isDup);
      if (isDup) {
        this.input.setAttribute('aria-invalid', 'true');
        this.input.title = 'Duplicate medicine: already added in another row';
      } else {
        this.input.removeAttribute('aria-invalid');
        this.input.title = '';
      }
      return isDup;
    }

    open(showAll) {
      if (activeMenuInstance && activeMenuInstance !== this) activeMenuInstance.close();
      if (!this.menuEl) {
        this.menuEl = document.createElement('div');
        this.menuEl.className = 'searchable-select-menu';
        document.body.appendChild(this.menuEl);
      }
      this.isOpen = true;
      this.showAllOnOpen = !!showAll;
      activeMenuInstance = this;
      this.renderMenu();
      this.positionMenu();
      this.bindDismiss();
    }

    close() {
      if (!this.isOpen) return;
      this.isOpen = false;
      this.focusedIdx = -1;
      if (this.menuEl && this.menuEl.parentNode) {
        this.menuEl.parentNode.removeChild(this.menuEl);
      }
      this.menuEl = null;
      if (activeMenuInstance === this) activeMenuInstance = null;
      this.unbindDismiss();
    }

    renderMenu() {
      if (!this.menuEl) return;
      const catalog = this.getCatalog() || [];
      const rawQuery = (this.input.value || '').trim();
      const q = normMedName(rawQuery);
      const { names: usedNames, ids: usedIds } = this.getOtherRowEntries();

      // Exclude any medicine already selected/entered in another row of the same form/group
      const availableCatalog = catalog.filter((m) => {
        const mName = normMedName(m.name);
        const mId = m.id != null ? String(m.id) : '';
        if (mName && usedNames.has(mName)) return false;
        if (mId && usedIds.has(mId)) return false;
        return true;
      });

      const filtered = q
        ? availableCatalog.filter(
            (m) =>
              (m.name || '').toLowerCase().includes(q) ||
              (m.generic || '').toLowerCase().includes(q) ||
              (m.type_label || '').toLowerCase().includes(q)
          )
        : availableCatalog;

      this.visibleItems = filtered.slice(0, 60);
      this.menuEl.innerHTML = '';

      const optsContainer = document.createElement('div');
      optsContainer.className = 'searchable-select-options';
      optsContainer.style.maxHeight = '220px';
      optsContainer.style.overflowY = 'auto';

      const isDuplicateTyped = Boolean(q && usedNames.has(q));
      const exactMatch = availableCatalog.some((m) => normMedName(m.name) === q);

      if (isDuplicateTyped) {
        const warnRow = document.createElement('div');
        warnRow.className =
          'px-3 py-2 text-[11px] font-medium border-b border-rose-500/30 bg-rose-500/10 text-rose-700 dark:text-rose-300';
        warnRow.innerHTML = `<strong>${escapeHtml(rawQuery)}</strong> is already added in another row. Choose a different medicine.`;
        optsContainer.appendChild(warnRow);
      } else if (rawQuery && !exactMatch) {
        const customRow = document.createElement('div');
        customRow.className =
          'searchable-select-option border-b border-border/60 bg-sky-500/5 text-sky-700 dark:text-sky-300';
        customRow.innerHTML = `<span class="searchable-select-option-text">Keep typed custom medicine: <strong>${escapeHtml(rawQuery)}</strong></span>`;
        customRow.addEventListener('mousedown', (e) => {
          e.preventDefault();
          e.stopPropagation();
        });
        customRow.addEventListener('click', (e) => {
          e.stopPropagation();
          this.close();
        });
        optsContainer.appendChild(customRow);
      }

      if (!this.visibleItems.length && !rawQuery) {
        const empty = document.createElement('div');
        empty.className = 'searchable-select-empty';
        empty.textContent =
          catalog.length > 0 && availableCatalog.length === 0
            ? 'All catalog medicines are already added above. Type another custom medicine or add a new record.'
            : 'Type any medicine name or add items in Medicine Catalog.';
        optsContainer.appendChild(empty);
      } else if (!this.visibleItems.length && isDuplicateTyped) {
        // Notice already shown above; avoid cluttering with irrelevant empty text.
      } else {
        this.visibleItems.forEach((med, idx) => {
          const optEl = document.createElement('div');
          const isMatch = normMedName(med.name) === q;
          optEl.className =
            'searchable-select-option' +
            (isMatch ? ' is-selected' : '') +
            (idx === this.focusedIdx ? ' is-focused' : '');
          optEl.dataset.medIdx = String(idx);

          const metaParts = [med.dosage, med.frequency, med.duration, med.instructions].filter(Boolean).join(' • ');
          optEl.innerHTML = `
            <div class="min-w-0 flex-1">
              <div class="flex items-center justify-between gap-1.5">
                <span class="truncate font-semibold">${highlightMatch(med.name, rawQuery)}</span>
                <span class="text-[10px] px-1.5 py-0.2 rounded bg-muted text-muted-foreground shrink-0">${escapeHtml(med.type_label || '')}</span>
              </div>
              ${metaParts ? `<div class="text-[10px] text-muted-foreground truncate mt-0.5">${escapeHtml(metaParts)}</div>` : ''}
            </div>
          `;
          optEl.addEventListener('mousedown', (e) => {
            e.preventDefault();
            e.stopPropagation();
          });
          optEl.addEventListener('click', (e) => {
            e.stopPropagation();
            this.selectMedicine(med);
          });
          optsContainer.appendChild(optEl);
        });
      }

      this.menuEl.appendChild(optsContainer);

      const quickAddUrl =
        typeof this.opts.getQuickAddUrl === 'function'
          ? this.opts.getQuickAddUrl()
          : this.opts.quickAddUrl || this.input.dataset.quickAddUrl || '';

      if (quickAddUrl) {
        const wrap = document.createElement('div');
        wrap.className = 'searchable-select-quick-add';
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'searchable-select-quick-add-btn';
        const canOfferSaveTyped = rawQuery && !exactMatch && !isDuplicateTyped && !catalog.some((m) => normMedName(m.name) === q);
        const btnText = canOfferSaveTyped ? `Save "${rawQuery}" to Catalog` : 'Add New Record';
        btn.innerHTML =
          `<span class="searchable-select-quick-add-plus" aria-hidden="true">` +
          `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round">` +
          `<line x1="12" y1="5" x2="12" y2="19"></line><line x1="5" y1="12" x2="19" y2="12"></line>` +
          `</svg></span>` +
          `<span>${escapeHtml(btnText)}</span>`;
        btn.addEventListener('mousedown', (e) => {
          e.preventDefault();
          e.stopPropagation();
        });
        btn.addEventListener('click', (e) => {
          e.preventDefault();
          e.stopPropagation();
          this.openQuickAdd(quickAddUrl, isDuplicateTyped ? '' : rawQuery);
        });
        wrap.appendChild(btn);
        this.menuEl.appendChild(wrap);
      }
      this.positionMenu();
    }

    openQuickAdd(baseUrl, typedName) {
      let targetUrl = baseUrl;
      try {
        const url = new URL(baseUrl, window.location.origin);
        url.searchParams.set('inline', '1');
        if (typedName) url.searchParams.set('name', typedName);
        targetUrl = url.pathname + url.search;
      } catch (err) {}
      this.close();
      if (!window.FormModal || typeof window.FormModal.openNested !== 'function') {
        window.location.href = targetUrl;
        return;
      }
      window.FormModal.openNested(targetUrl, {
        size: 'lg',
        onSuccess: (payload) => {
          const rec = payload && (payload.record || payload);
          if (!rec || !rec.name) return;
          if (typeof this.opts.onQuickAdded === 'function') {
            this.opts.onQuickAdded(rec);
          }
          this.selectMedicine(rec);
        },
      });
    }

    selectMedicine(med) {
      if (!med) return;
      const medKey = normMedName(med.name);
      const { names: usedNames } = this.getOtherRowEntries();
      if (medKey && usedNames.has(medKey)) {
        this.close();
        if (window.AppDialog) {
          window.AppDialog.alert({
            title: 'Already Added',
            message: `"${med.name}" is already selected in another row.`,
            tone: 'warning',
          });
        }
        return;
      }
      this.input.value = med.name || '';
      const row = this.input.closest('.med-rx-row, .edit-med-row, .group-med-row') || this.input.parentElement;
      applyMedicineDefaults(row, med, false);
      this.close();
      if (typeof this.opts.onRowChanged === 'function') this.opts.onRowChanged();
      else this.syncDuplicateHighlight();
      this.input.dispatchEvent(new Event('change', { bubbles: true }));
    }

    highlightFocused() {
      if (!this.menuEl) return;
      const rows = this.menuEl.querySelectorAll('.searchable-select-option[data-med-idx]');
      rows.forEach((r) => {
        const isF = Number(r.dataset.medIdx) === this.focusedIdx;
        r.classList.toggle('is-focused', isF);
        if (isF) r.scrollIntoView({ block: 'nearest' });
      });
    }

    positionMenu() {
      if (!this.menuEl) return;
      const rect = this.input.getBoundingClientRect();
      const vw = window.innerWidth;
      const vh = window.innerHeight;
      const width = Math.max(rect.width, 280);
      this.menuEl.style.width = `${Math.min(width, vw - 20)}px`;
      let left = rect.left;
      if (left + width > vw - 10) left = Math.max(10, vw - width - 10);
      this.menuEl.style.left = `${left}px`;
      const spaceBelow = vh - rect.bottom;
      if (spaceBelow < 220 && rect.top > spaceBelow) {
        this.menuEl.classList.add('is-flipped');
        const h = this.menuEl.offsetHeight || 220;
        this.menuEl.style.top = `${Math.max(10, rect.top - h - 4)}px`;
      } else {
        this.menuEl.classList.remove('is-flipped');
        this.menuEl.style.top = `${rect.bottom + 4}px`;
      }
    }

    bindDismiss() {
      this._onOutside = (e) => {
        if (!this.isOpen) return;
        const wrap = this.input.closest('.med-combo-wrap');
        if ((wrap && wrap.contains(e.target)) || (this.menuEl && this.menuEl.contains(e.target))) return;
        this.close();
      };
      this._onScrollResize = (e) => {
        if (this.menuEl && e && this.menuEl.contains(e.target)) return;
        if (this.isOpen) this.close();
      };
      setTimeout(() => {
        document.addEventListener('click', this._onOutside, true);
        window.addEventListener('resize', this._onScrollResize, { passive: true });
        window.addEventListener('scroll', this._onScrollResize, { capture: true, passive: true });
      }, 10);
    }

    unbindDismiss() {
      if (this._onOutside) document.removeEventListener('click', this._onOutside, true);
      if (this._onScrollResize) {
        window.removeEventListener('resize', this._onScrollResize);
        window.removeEventListener('scroll', this._onScrollResize, true);
      }
      this._onOutside = this._onScrollResize = null;
    }
  }

  function bindRxModal(modalRoot, config) {
    if (!modalRoot) return;
    let catalog = Array.isArray(config.catalog) ? config.catalog.slice() : [];
    const groups = Array.isArray(config.groups) ? config.groups : [];
    const rowsWrap = modalRoot.querySelector(config.rowsContainerSelector);
    const addRowBtn = modalRoot.querySelector(config.addRowBtnSelector);
    const groupSelect = config.groupSelectSelector ? modalRoot.querySelector(config.groupSelectSelector) : null;
    const notesInput = config.notesSelector ? modalRoot.querySelector(config.notesSelector) : null;
    const groupStatusEl = config.groupStatusSelector ? modalRoot.querySelector(config.groupStatusSelector) : null;

    function syncAllDuplicateStates() {
      if (!rowsWrap) return [];
      const seen = new Map();
      const dups = [];
      rowsWrap.querySelectorAll('input[name="med_name"]').forEach((inp) => {
        const key = normMedName(inp.value);
        let isDup = false;
        if (key) {
          if (seen.has(key)) {
            isDup = true;
            dups.push({ input: inp, name: (inp.value || '').trim() });
          } else {
            seen.set(key, inp);
          }
        }
        inp.classList.toggle('border-rose-500', isDup);
        inp.classList.toggle('ring-1', isDup);
        inp.classList.toggle('ring-rose-500/40', isDup);
        if (isDup) {
          inp.setAttribute('aria-invalid', 'true');
          inp.title = 'Duplicate medicine: already added in another row';
        } else {
          inp.removeAttribute('aria-invalid');
          inp.title = '';
        }
      });
      return dups;
    }

    function upgradeRow(row) {
      if (!row) return;
      const inp = row.querySelector('input[name="med_name"]');
      if (inp) {
        new MedicineComboInstance(inp, () => catalog, {
          rowsContainer: rowsWrap,
          onRowChanged: syncAllDuplicateStates,
          getQuickAddUrl: config.getQuickAddUrl,
          quickAddUrl: config.quickAddUrl,
          onQuickAdded: (rec) => {
            if (rec && !catalog.some((c) => String(c.id) === String(rec.id))) {
              catalog.unshift(rec);
            }
            if (typeof config.onQuickAdded === 'function') {
              config.onQuickAdded(rec);
            }
          },
        });
      }
      const rmBtn = row.querySelector('[data-remove-med-row]');
      if (rmBtn && !rmBtn.dataset.boundRemove) {
        rmBtn.dataset.boundRemove = '1';
        rmBtn.addEventListener('click', () => {
          const allRows = rowsWrap.querySelectorAll(config.rowSelector || '.med-rx-row');
          if (config.minRows && allRows.length <= config.minRows) {
            if (window.AppDialog) {
              window.AppDialog.alert({
                title: 'Minimum 1 Item Required',
                message: 'At least one medicine row is required.',
                tone: 'warning',
              });
            }
            return;
          }
          row.remove();
          syncAllDuplicateStates();
        });
      }
    }

    function appendRow(data, highlight) {
      if (!rowsWrap || typeof config.buildRow !== 'function') return null;
      const row = config.buildRow(data || {});
      rowsWrap.appendChild(row);
      upgradeRow(row);
      syncAllDuplicateStates();
      if (highlight) {
        row.classList.add('ring-1', 'ring-emerald-500/40', 'bg-emerald-500/5');
        setTimeout(() => row.classList.remove('ring-1', 'ring-emerald-500/40', 'bg-emerald-500/5'), 1600);
      }
      return row;
    }

    if (rowsWrap) {
      rowsWrap.querySelectorAll(config.rowSelector || '.med-rx-row').forEach(upgradeRow);
      syncAllDuplicateStates();

      const parentForm = rowsWrap.closest('form');
      if (parentForm && parentForm.dataset.boundDupMedGuard !== '1') {
        parentForm.dataset.boundDupMedGuard = '1';
        parentForm.addEventListener('submit', (e) => {
          const dups = syncAllDuplicateStates();
          if (!dups.length) return;
          e.preventDefault();
          e.stopPropagation();
          const firstDup = dups[0];
          if (firstDup.input) firstDup.input.focus();
          if (window.AppDialog) {
            window.AppDialog.alert({
              title: 'Duplicate Medicine Not Allowed',
              message: `"${firstDup.name}" is already added in another row. Each medicine can appear only once per list.`,
              tone: 'warning',
            });
          }
        });
      }
    }

    if (addRowBtn && !addRowBtn.dataset.boundAddMed) {
      addRowBtn.dataset.boundAddMed = '1';
      addRowBtn.addEventListener('click', () => {
        const r = appendRow({}, false);
        const inp = r && r.querySelector('input[name="med_name"]');
        if (inp) inp.focus();
      });
    }

    if (groupSelect && !groupSelect.dataset.boundGroup) {
      groupSelect.dataset.boundGroup = '1';
      groupSelect.addEventListener('change', () => {
        const gid = String(groupSelect.value || '').trim();
        if (!gid) return;
        const grp = groups.find((g) => String(g.id) === gid);
        if (!grp || !grp.items || !grp.items.length) return;

        const existingRows = Array.from(rowsWrap.querySelectorAll(config.rowSelector || '.med-rx-row'));
        const usedNames = new Set();
        existingRows.forEach((r) => {
          const m = r.querySelector('input[name="med_name"]');
          const k = m ? normMedName(m.value) : '';
          if (k) usedNames.add(k);
        });

        const toAdd = [];
        let skipped = 0;
        grp.items.forEach((it) => {
          const k = normMedName(it.medicine_name);
          if (k && usedNames.has(k)) {
            skipped += 1;
            return;
          }
          if (k) usedNames.add(k);
          toAdd.push(it);
        });

        if (toAdd.length > 0) {
          existingRows.forEach((r) => {
            const m = r.querySelector('input[name="med_name"]');
            if (!m || !m.value.trim()) r.remove();
          });
          toAdd.forEach((it) => appendRow(it, true));
        }
        if (notesInput && !notesInput.value.trim() && grp.default_notes) {
          notesInput.value = grp.default_notes;
        }
        if (groupStatusEl) {
          if (toAdd.length > 0 && skipped === 0) {
            groupStatusEl.textContent = `Added ${toAdd.length} medicine(s) from "${grp.title}". Edit any line or add more below.`;
          } else if (toAdd.length > 0 && skipped > 0) {
            groupStatusEl.textContent = `Added ${toAdd.length} new medicine(s) from "${grp.title}" (${skipped} already listed skipped).`;
          } else {
            groupStatusEl.textContent = `All ${skipped} medicine(s) from "${grp.title}" are already added in the list.`;
          }
          groupStatusEl.classList.remove('hidden');
        }
        groupSelect.value = '';
        if (window.SearchableSelect) window.SearchableSelect.refresh(groupSelect);
      });
    }

    return {
      setCatalog(newList) {
        catalog = Array.isArray(newList) ? newList.slice() : [];
      },
      appendRow,
      upgradeRow,
    };
  }

  window.MedicineCombo = {
    attach(inputEl, getCatalogFn, opts) {
      return new MedicineComboInstance(inputEl, getCatalogFn, opts);
    },
    bindRxModal,
  };
})();
