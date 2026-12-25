(() => {
  const STORAGE_KEY = 'bbb-greenlight-theme';
  const media = window.matchMedia('(prefers-color-scheme: dark)');

  function storedPreference() {
    try {
      const value = localStorage.getItem(STORAGE_KEY);
      return value === 'dark' || value === 'light' ? value : null;
    } catch (error) {
      return null;
    }
  }

  function effectiveTheme() {
    return storedPreference() || (media.matches ? 'dark' : 'light');
  }

  function applyTheme(theme) {
    const dark = theme === 'dark';
    document.documentElement.dataset.bsTheme = dark ? 'dark' : 'light';
    document.documentElement.classList.toggle('bbb-dark', dark);
    document.documentElement.style.colorScheme = dark ? 'dark' : 'light';
    updateToggle();
  }

  function saveTheme(theme) {
    try {
      localStorage.setItem(STORAGE_KEY, theme);
    } catch (error) {
      // The switch still works for the current page if storage is disabled.
    }
    applyTheme(theme);
  }

  function updateToggle() {
    const toggle = document.getElementById('bbb-theme-toggle');
    if (!toggle) return;
    const dark = document.documentElement.dataset.bsTheme === 'dark';
    toggle.setAttribute('aria-checked', dark ? 'true' : 'false');
    toggle.title = dark ? 'Светлая тема' : 'Тёмная тема';
  }

  function ensureToggle() {
    if (!document.body) return;
    const userDropdown = document.querySelector('#nav-user-dropdown');
    if (!userDropdown) return;

    let toggle = document.getElementById('bbb-theme-toggle');
    if (!toggle) {
      toggle = document.createElement('button');
      toggle.type = 'button';
      toggle.id = 'bbb-theme-toggle';
      toggle.className = 'bbb-theme-toggle';
      toggle.setAttribute('role', 'switch');
      toggle.innerHTML =
        '<span class="bbb-theme-toggle-icon" aria-hidden="true">☀</span>' +
        '<span class="bbb-theme-toggle-track"><span class="bbb-theme-toggle-thumb"></span></span>' +
        '<span class="bbb-theme-toggle-icon" aria-hidden="true">🌙</span>';
      toggle.addEventListener('click', () => {
        const next = document.documentElement.dataset.bsTheme === 'dark'
          ? 'light'
          : 'dark';
        saveTheme(next);
      });

    }

    const area = userDropdown.closest('.justify-content-end')
      || userDropdown.parentElement?.parentElement;
    if (area) {
      document.querySelectorAll('.bbb-user-area').forEach(element => {
        if (element !== area) element.classList.remove('bbb-user-area');
      });
      area.classList.add('bbb-user-area');
      if (toggle.parentElement !== area) {
        area.insertBefore(toggle, userDropdown.parentElement);
      }
    }
    updateToggle();
  }

  applyTheme(effectiveTheme());

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', ensureToggle);
  } else {
    ensureToggle();
  }

  // Greenlight is a React SPA, so the header can be remounted on navigation.
  setInterval(ensureToggle, 1500);
  media.addEventListener?.('change', () => {
    if (!storedPreference()) applyTheme(effectiveTheme());
  });
})();
