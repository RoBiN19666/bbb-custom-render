(() => {
  if (window.__bbbThemeLoaded) return;
  window.__bbbThemeLoaded = true;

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
    const dark = document.documentElement.dataset.bsTheme === 'dark';
    document.querySelectorAll('.bbb-theme-toggle').forEach(toggle => {
      toggle.setAttribute('aria-checked', dark ? 'true' : 'false');
      toggle.setAttribute(
        'aria-label',
        dark ? 'Переключить на светлую тему' : 'Переключить на тёмную тему'
      );
      toggle.title = dark ? 'Светлая тема' : 'Тёмная тема';
    });
  }

  function createThemeToggle(id) {
    const toggle = document.createElement('button');
    toggle.type = 'button';
    if (id) toggle.id = id;
    toggle.className = 'bbb-theme-toggle';
    toggle.setAttribute('role', 'switch');
    toggle.setAttribute('aria-label', 'Переключить тему');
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
    return toggle;
  }

  function ensureToggle() {
    if (!document.body) return;
    const userDropdown = document.querySelector('#nav-user-dropdown');
    if (!userDropdown) return;

    let toggle = document.getElementById('bbb-theme-toggle');
    if (!toggle) {
      toggle = createThemeToggle('bbb-theme-toggle');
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

    const mobileNav = document.querySelector('#navbar-menu');
    if (mobileNav && !mobileNav.querySelector('.bbb-theme-mobile-item')) {
      const item = document.createElement('div');
      item.className = 'nav-item bbb-theme-mobile-item d-sm-none';
      const mobileToggle = createThemeToggle();
      mobileToggle.classList.add('bbb-theme-toggle-mobile');
      const label = document.createElement('span');
      label.className = 'bbb-theme-mobile-label';
      label.textContent = 'Тёмная тема';
      mobileToggle.appendChild(label);
      item.appendChild(mobileToggle);
      mobileNav.prepend(item);
    }
    updateToggle();
  }

  applyTheme(effectiveTheme());

  let ensurePending = false;
  function scheduleEnsure() {
    if (ensurePending) return;
    ensurePending = true;
    const run = () => {
      ensurePending = false;
      ensureToggle();
    };
    if (window.requestAnimationFrame) requestAnimationFrame(run);
    else setTimeout(run, 16);
  }
  const themeObserver = new MutationObserver(scheduleEnsure);
  if (document.documentElement) {
    themeObserver.observe(document.documentElement, {
      childList: true,
      subtree: true,
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', scheduleEnsure);
  } else {
    scheduleEnsure();
  }

  // Greenlight is a React SPA, so the header can be remounted on navigation.
  setInterval(ensureToggle, 1500);
  media.addEventListener?.('change', () => {
    if (!storedPreference()) applyTheme(effectiveTheme());
  });
})();
