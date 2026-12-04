(function () {
  'use strict';

  document.addEventListener('DOMContentLoaded', () => {
    const toothInput = document.getElementById('id_tooth_number');
    const surfaceInput = document.getElementById('id_surface');
    const conditionSelect = document.getElementById('id_condition');
    const notesInput = document.getElementById('id_notes');
    const selectedBadge = document.getElementById('selectedToothLabel');
    const existingBanner = document.getElementById('toothModalExistingInfo');
    const adultGrid = document.getElementById('adultOdontogram');
    const pedGrid = document.getElementById('pediatricOdontogram');
    const toggleBtns = document.querySelectorAll('[data-odontogram-mode]');

    function findToothButton(toothNo) {
      if (!toothNo) return null;
      return document.querySelector(`.tooth-btn[data-tooth="${CSS.escape(String(toothNo))}"]`);
    }

    function openToothEditor(toothNo, btnEl) {
      const cleanTooth = String(toothNo || '').trim();
      const matchedBtn = btnEl || findToothButton(cleanTooth);

      document.querySelectorAll('.tooth-btn').forEach((b) => b.classList.remove('ring-2', 'ring-primary'));
      if (matchedBtn) matchedBtn.classList.add('ring-2', 'ring-primary');

      if (toothInput) toothInput.value = cleanTooth;
      if (selectedBadge) selectedBadge.textContent = cleanTooth ? `Tooth #${cleanTooth}` : '';

      const hasEntry = matchedBtn && matchedBtn.dataset.hasEntry === '1';
      if (surfaceInput) surfaceInput.value = hasEntry ? (matchedBtn.dataset.surface || '') : '';
      if (notesInput) notesInput.value = hasEntry ? (matchedBtn.dataset.notes || '') : '';
      if (conditionSelect) {
        conditionSelect.value = hasEntry && matchedBtn.dataset.condition ? matchedBtn.dataset.condition : 'CARIES';
        if (window.SearchableSelect) window.SearchableSelect.refresh(conditionSelect);
      }

      if (existingBanner) {
        if (hasEntry) {
          existingBanner.textContent = `Loaded existing record for Tooth #${cleanTooth}. Modify any field to update.`;
          existingBanner.classList.remove('hidden');
        } else {
          existingBanner.classList.add('hidden');
          existingBanner.textContent = '';
        }
      }

      if (window.openModal && document.getElementById('toothEntryModal')) {
        window.openModal('toothEntryModal');
        setTimeout(() => {
          if (cleanTooth && surfaceInput) surfaceInput.focus();
          else if (toothInput) toothInput.focus();
        }, 30);
      }
    }

    document.querySelectorAll('.tooth-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        openToothEditor(btn.dataset.tooth, btn);
      });
    });

    document.querySelectorAll('[data-edit-tooth]').forEach((btn) => {
      btn.addEventListener('click', () => {
        openToothEditor(btn.dataset.editTooth, null);
      });
    });

    const addToothBtn = document.getElementById('openBlankToothModalBtn');
    if (addToothBtn) {
      addToothBtn.addEventListener('click', () => openToothEditor('', null));
    }

    if (toothInput) {
      toothInput.addEventListener('change', () => {
        const matched = findToothButton(toothInput.value.trim());
        if (matched && matched.dataset.hasEntry === '1') {
          if (surfaceInput) surfaceInput.value = matched.dataset.surface || '';
          if (notesInput) notesInput.value = matched.dataset.notes || '';
          if (conditionSelect && matched.dataset.condition) {
            conditionSelect.value = matched.dataset.condition;
            if (window.SearchableSelect) window.SearchableSelect.refresh(conditionSelect);
          }
          if (selectedBadge) selectedBadge.textContent = `Tooth #${toothInput.value.trim()}`;
          if (existingBanner) {
            existingBanner.textContent = `Loaded existing record for Tooth #${toothInput.value.trim()}. Modify any field to update.`;
            existingBanner.classList.remove('hidden');
          }
        }
      });
    }

    toggleBtns.forEach((btn) => {
      btn.addEventListener('click', () => {
        const mode = btn.dataset.odontogramMode;
        if (adultGrid && pedGrid) {
          adultGrid.classList.toggle('hidden', mode !== 'adult');
          pedGrid.classList.toggle('hidden', mode !== 'pediatric');
        }
        toggleBtns.forEach((b) => {
          const active = b.dataset.odontogramMode === mode;
          b.classList.toggle('bg-primary', active);
          b.classList.toggle('text-primary-foreground', active);
          b.classList.toggle('bg-muted', !active);
          b.classList.toggle('text-foreground', !active);
        });
      });
    });
  });
})();
