(function () {
  'use strict';
  const STORAGE_KEY = 'hms_theme';

  function applyTheme(theme) {
    document.documentElement.classList.toggle('dark', theme === 'dark');
  }

  const saved = localStorage.getItem(STORAGE_KEY) || 'light';
  applyTheme(saved);

  document.addEventListener('DOMContentLoaded', () => {
    const btn = document.getElementById('themeToggleBtn');
    if (!btn) return;
    btn.setAttribute('aria-pressed', String(document.documentElement.classList.contains('dark')));
    btn.addEventListener('click', () => {
      const next = document.documentElement.classList.contains('dark') ? 'light' : 'dark';
      localStorage.setItem(STORAGE_KEY, next);
      applyTheme(next);
      btn.setAttribute('aria-pressed', String(next === 'dark'));
    });
  });
})();
