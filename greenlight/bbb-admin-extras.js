(() => {
  if (window.__bbbAdminExtrasLoaded) return;
  window.__bbbAdminExtrasLoaded = true;

  const API_BASE = '/bbb-custom-admin-api';
  const NAV_ID = 'bbb-server-admin-tab';
  const PANEL_ID = 'bbb-server-admin-panel';
  const FAVICON_PANEL_ID = 'bbb-favicon-panel';
  const HISTORY_LIMIT = 60;
  const SERVER_HASH = '#bbb-server-admin';
  let customTabActive = location.hash === SERVER_HASH;
  let pendingServerRestore = customTabActive;
  let serverTimer = null;
  let logTimer = null;
  let loadingSettings = false;
  let serverSystem = null;
  let siteAdminAllowed = null;
  let cpuSeries = [];
  let memorySeries = [];

  fetch('/api/v1/sessions.json', {
    credentials: 'same-origin',
    cache: 'no-store',
    headers: { Accept: 'application/json' }
  }).then(async response => {
    if (!response.ok) return null;
    const payload = await response.json();
    const user = payload?.data || {};
    const permissions = user.permissions || {};
    return user.signed_in === true
      && (user.super_admin === true
          || String(permissions.ManageSiteSettings || '').toLowerCase() === 'true');
  }).catch(() => null).then(allowed => {
    siteAdminAllowed = allowed;
    scheduleAdminExtras();
  });

  async function adminApi(path, options = {}) {
    const method = options.method || 'GET';
    const headers = {
      Accept: 'application/json',
      ...(options.headers || {}),
    };
    if (method !== 'GET') headers['X-BBB-Admin'] = '1';
    if (options.body && !headers['Content-Type']) {
      headers['Content-Type'] = 'application/json';
    }
    const response = await fetch(`${API_BASE}${path}`, {
      ...options,
      method,
      headers,
      credentials: 'same-origin',
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(payload.error || `HTTP ${response.status}`);
    }
    return payload;
  }

  function text(element, value) {
    if (element) element.textContent = value;
  }

  function formatUptime(seconds) {
    const days = Math.floor(seconds / 86400);
    const hours = Math.floor((seconds % 86400) / 3600);
    const minutes = Math.floor((seconds % 3600) / 60);
    if (days > 0) return `${days} д ${hours} ч ${minutes} мин`;
    if (hours > 0) return `${hours} ч ${minutes} мин`;
    return `${minutes} мин`;
  }

  function setMessage(id, message, error = false) {
    const element = document.getElementById(id);
    if (!element) return;
    element.textContent = message || '';
    element.className = `small ${error ? 'text-danger' : 'text-success'}`;
  }

  function ensureServerNav() {
    if (siteAdminAllowed !== true) return;
    const sidebar = document.querySelector('#admin-sidebar .nav');
    if (!sidebar) return;
    if (document.getElementById(NAV_ID)) return;
    const item = document.createElement('div');
    item.className = 'nav-item';
    const link = document.createElement('a');
    link.id = NAV_ID;
    link.href = SERVER_HASH;
    link.className = 'bbb-server-nav-link cursor-pointer text-muted nav-link';
    link.innerHTML =
      '<svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" ' +
      'stroke-width="1.5" stroke="currentColor" aria-hidden="true" class="hi-s me-3">' +
      '<path stroke-linecap="round" stroke-linejoin="round" d="M21.75 17.25v-.228a4.5 4.5 0 0 0-.12-1.03l-2.268-9.64a3.375 3.375 0 0 0-3.285-2.602H7.923a3.375 3.375 0 0 0-3.285 2.602l-2.268 9.64a4.5 4.5 0 0 0-.12 1.03v.228m19.5 0a3 3 0 0 1-3 3H5.25a3 3 0 0 1-3-3m19.5 0a3 3 0 0 0-3-3H5.25a3 3 0 0 0-3 3m16.5 0h.008v.008h-.008v-.008Z" /></svg>' +
      'Сервер и рендер';
    link.addEventListener('click', event => {
      event.preventDefault();
      customTabActive = true;
      if (location.hash !== SERVER_HASH) {
        history.replaceState(null, '', SERVER_HASH);
      }
      showServerPanel();
    });
    item.appendChild(link);
    sidebar.appendChild(item);
    if (customTabActive) {
      link.classList.add('active');
    }
  }

  function ensureServerPanel() {
    if (siteAdminAllowed !== true) return null;
    let panel = document.getElementById(PANEL_ID);
    if (panel) return panel;
    const tabContent = document.querySelector('#admin-panel .tab-content');
    if (!tabContent || !tabContent.parentElement) return null;

    panel = document.createElement('div');
    panel.id = PANEL_ID;
    panel.style.display = customTabActive ? 'block' : 'none';
    panel.className = 'bbb-server-panel p-4';
    panel.innerHTML = `
      <h3 class="mb-4">Сервер и рендер</h3>
      <div class="bbb-admin-card card p-3 mb-4">
        <div class="d-flex justify-content-between align-items-center mb-3">
          <h5 class="mb-0">Состояние сервера</h5>
          <button type="button" class="btn btn-sm btn-neutral" id="bbb-stats-refresh">Обновить</button>
        </div>
        <div class="row g-3 bbb-stat-row">
          <div class="col-sm-6 col-xl-3"><div class="bbb-stat-box bbb-stat-box-chart h-100"><div class="d-flex justify-content-between align-items-baseline"><div class="small text-muted">CPU</div><span class="bbb-stat-chart-label">5 мин</span></div><div class="bbb-stat-value" id="bbb-stat-cpu">—</div><div class="small text-muted" id="bbb-stat-cpu-sub"></div><div class="bbb-sparkline bbb-spark-cpu" id="bbb-stat-cpu-chart" aria-hidden="true"></div></div></div>
          <div class="col-sm-6 col-xl-3"><div class="bbb-stat-box bbb-stat-box-chart h-100"><div class="d-flex justify-content-between align-items-baseline"><div class="small text-muted">ОЗУ</div><span class="bbb-stat-chart-label">5 мин</span></div><div class="bbb-stat-value" id="bbb-stat-mem">—</div><div class="small text-muted" id="bbb-stat-mem-sub"></div><div class="bbb-sparkline bbb-spark-mem" id="bbb-stat-mem-chart" aria-hidden="true"></div></div></div>
          <div class="col-sm-6 col-xl-3"><div class="bbb-stat-box h-100"><div class="small text-muted">Диск</div><div class="bbb-stat-value" id="bbb-stat-disk">—</div><div class="small text-muted" id="bbb-stat-disk-sub"></div></div></div>
          <div class="col-sm-6 col-xl-3"><div class="bbb-stat-box h-100"><div class="small text-muted">Готово</div><div class="bbb-stat-value" id="bbb-stat-queue">—</div><div class="small text-muted" id="bbb-stat-queue-sub"></div></div></div>
        </div>
        <div class="mt-3 small text-muted" id="bbb-stat-uptime"></div>
        <div class="mt-2 d-flex flex-wrap gap-2" id="bbb-stat-services"></div>
        <div class="mt-3"><div class="progress bbb-queue-progress" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0" style="height:6px;"><div class="progress-bar" id="bbb-queue-bar" style="width:0%;"></div></div><div class="small text-muted mt-1" id="bbb-queue-line"></div></div>
      </div>
      <div class="bbb-admin-card card p-3 mb-4">
        <h5>Мощность рендера</h5>
        <p class="small text-muted mb-3" id="bbb-render-recommended"></p>
        <div class="row g-3">
          <div class="col-md-4"><label class="form-label small" for="bbb-render-mode">Режим</label><select class="form-select form-select-sm" id="bbb-render-mode"><option value="manual">Ручной</option><option value="auto">Авто (рекомендуемые)</option></select></div>
          <div class="col-md-4"><label class="form-label small" for="bbb-render-bbb-cpu">bbb-dl: ядра</label><input class="form-control form-control-sm" type="number" min="1" step="1" id="bbb-render-bbb-cpu"></div>
          <div class="col-md-4"><label class="form-label small" for="bbb-render-bbb-mem">bbb-dl: ОЗУ, ГБ</label><input class="form-control form-control-sm" type="number" min="1" step="1" id="bbb-render-bbb-mem"></div>
          <div class="col-md-4"><label class="form-label small" for="bbb-render-backfill-cpu">Фоновый рендер: ядра</label><input class="form-control form-control-sm" type="number" min="1" step="1" id="bbb-render-backfill-cpu"></div>
          <div class="col-md-4"><label class="form-label small" for="bbb-render-backfill-mem">Фоновый рендер: ОЗУ, ГБ</label><input class="form-control form-control-sm" type="number" min="1" step="1" id="bbb-render-backfill-mem"></div>
          <div class="col-md-4 d-flex align-items-end"><button type="button" class="btn btn-sm btn-brand" id="bbb-render-save">Применить</button></div>
        </div>
        <div class="mt-2" id="bbb-render-message"></div>
      </div>
      <div class="bbb-admin-card card p-3 mb-4">
        <h5>Сроки хранения</h5>
        <p class="small text-muted mb-3">Записи старше срока удаляются вместе с файлами и видео; корзина очищается отдельно.</p>
        <div class="row g-3">
          <div class="col-md-5"><label class="form-label small" for="bbb-retention-recordings">Записи, дней</label><input class="form-control form-control-sm" type="number" min="1" max="3650" id="bbb-retention-recordings"></div>
          <div class="col-md-5"><label class="form-label small" for="bbb-retention-trash">Корзина, дней</label><input class="form-control form-control-sm" type="number" min="1" max="3650" id="bbb-retention-trash"></div>
          <div class="col-md-2 d-flex align-items-end"><button type="button" class="btn btn-sm btn-brand" id="bbb-retention-save">Применить</button></div>
        </div>
        <div class="mt-2" id="bbb-retention-message"></div>
      </div>
      <div class="bbb-admin-card card p-3">
        <div class="d-flex flex-wrap gap-2 justify-content-between align-items-center mb-2">
          <h5 class="mb-0">Логи</h5>
          <div class="d-flex gap-2">
            <select class="form-select form-select-sm" id="bbb-log-unit">
              <option value="bbb-dl">bbb-dl</option>
              <option value="backfill">Фоновая пересборка</option>
              <option value="status">Статусы</option>
              <option value="retry">Повторы рендера</option>
              <option value="retry-api">API повторов</option>
              <option value="admin-api">Admin API</option>
              <option value="bbb-web">bbb-web</option>
              <option value="nginx">nginx</option>
              <option value="greenlight">Greenlight</option>
              <option value="cleanup-old">Очистка записей</option>
              <option value="cleanup-trash">Очистка корзины</option>
            </select>
            <select class="form-select form-select-sm" id="bbb-log-lines">
              <option value="100">100 строк</option>
              <option value="250" selected>250 строк</option>
              <option value="500">500 строк</option>
              <option value="1000">1000 строк</option>
            </select>
            <button type="button" class="btn btn-sm btn-neutral bbb-log-refresh" id="bbb-log-refresh" aria-label="Обновить логи" title="Обновить">
              <svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke-width="1.5" stroke="currentColor" aria-hidden="true" class="bbb-refresh-icon">
                <path stroke-linecap="round" stroke-linejoin="round" d="M16.023 9.348h4.992v-.001M2.985 19.644v-4.992m0 0h4.992m-4.993 0 3.181 3.183a8.25 8.25 0 0 0 13.803-3.7M4.031 9.865a8.25 8.25 0 0 1 13.803-3.7l3.181 3.182m0-4.991v4.99" />
              </svg>
            </button>
          </div>
        </div>
        <pre class="bbb-admin-log" id="bbb-admin-log"></pre>
        <div class="mt-1" id="bbb-log-message"></div>
      </div>
    `;
    tabContent.parentElement.insertBefore(panel, tabContent.nextSibling);
    initServerPanel(panel);
    return panel;
  }

  function initServerPanel(panel) {
    if (panel.dataset.initialized === '1') return;
    panel.dataset.initialized = '1';
    panel.querySelector('#bbb-stats-refresh').addEventListener('click', refreshStats);
    panel.querySelector('#bbb-render-save').addEventListener('click', saveRenderSettings);
    panel.querySelector('#bbb-retention-save').addEventListener('click', saveRetentionSettings);
    panel.querySelector('#bbb-log-refresh').addEventListener('click', refreshLogs);
    panel.querySelector('#bbb-log-unit').addEventListener('change', refreshLogs);
    panel.querySelector('#bbb-log-lines').addEventListener('change', refreshLogs);
    panel.querySelector('#bbb-render-mode').addEventListener('change', syncRenderFields);
    if (!serverTimer) serverTimer = setInterval(refreshStats, 5000);
    if (!logTimer) logTimer = setInterval(() => {
      if (customTabActive) refreshLogs();
    }, 15000);
  }

  function setRenderFields(section) {
    const mode = section.mode || 'manual';
    const modeEl = document.getElementById('bbb-render-mode');
    const bbbCpu = document.getElementById('bbb-render-bbb-cpu');
    const bbbMem = document.getElementById('bbb-render-bbb-mem');
    const backCpu = document.getElementById('bbb-render-backfill-cpu');
    const backMem = document.getElementById('bbb-render-backfill-mem');
    if (!modeEl || !bbbCpu) return;
    modeEl.value = mode;
    bbbCpu.value = section.bbb_dl?.cpu_cores || 1;
    bbbMem.value = section.bbb_dl?.memory_gb || 1;
    backCpu.value = section.backfill?.cpu_cores || 1;
    backMem.value = section.backfill?.memory_gb || 1;
    syncRenderFields();
  }

  function syncRenderFields() {
    const auto = document.getElementById('bbb-render-mode')?.value === 'auto';
    for (const id of [
      'bbb-render-bbb-cpu', 'bbb-render-bbb-mem',
      'bbb-render-backfill-cpu', 'bbb-render-backfill-mem',
    ]) {
      const input = document.getElementById(id);
      if (input) input.disabled = auto;
    }
  }

  function readRenderSettings() {
    return {
      mode: document.getElementById('bbb-render-mode').value,
      bbb_dl: {
        cpu_cores: Number(document.getElementById('bbb-render-bbb-cpu').value),
        memory_gb: Number(document.getElementById('bbb-render-bbb-mem').value),
      },
      backfill: {
        cpu_cores: Number(document.getElementById('bbb-render-backfill-cpu').value),
        memory_gb: Number(document.getElementById('bbb-render-backfill-mem').value),
      },
    };
  }

  function readRetentionSettings() {
    return {
      recordings_days: Number(document.getElementById('bbb-retention-recordings').value),
      trash_days: Number(document.getElementById('bbb-retention-trash').value),
    };
  }

  function applySettingsPayload(settings, recommended) {
    if (!settings) return;
    setRenderFields(settings.render || {});
    document.getElementById('bbb-retention-recordings').value =
      settings.retention?.recordings_days || 90;
    document.getElementById('bbb-retention-trash').value =
      settings.retention?.trash_days || 30;
    const rec = recommended && recommended.bbb_dl ? recommended : null;
    if (rec) {
      text(
        document.getElementById('bbb-render-recommended'),
        `Система: ${serverSystem?.cpu_cores ?? '—'} ядер / ${serverSystem?.memory_total_gb ?? '—'} ГБ. ` +
        `Рекомендуется (авто): bbb-dl — ${rec.bbb_dl.cpu_cores} ядра / ${rec.bbb_dl.memory_gb} ГБ, ` +
        `фон — ${rec.backfill.cpu_cores} ядра / ${rec.backfill.memory_gb} ГБ.`
      );
    }
  }

  async function loadSettings() {
    if (loadingSettings) return;
    loadingSettings = true;
    try {
      const payload = await adminApi('/settings');
      serverSystem = payload.system || null;
      applySettingsPayload(payload.settings, payload.recommended);
    } catch (error) {
      setMessage('bbb-render-message', error.message, true);
    } finally {
      loadingSettings = false;
    }
  }

  async function saveRenderSettings() {
    const message = document.getElementById('bbb-render-message');
    setMessage('bbb-render-message', 'Применяю…');
    try {
      const payload = await adminApi('/settings', {
        method: 'POST',
        body: JSON.stringify({
          render: readRenderSettings(),
          retention: readRetentionSettings(),
        }),
      });
      applySettingsPayload(payload.settings, payload.recommended);
      setMessage('bbb-render-message', 'Настройки рендера применены.');
      refreshStats();
    } catch (error) {
      setMessage('bbb-render-message', error.message, true);
    }
  }

  async function saveRetentionSettings() {
    setMessage('bbb-retention-message', 'Сохраняю…');
    try {
      const payload = await adminApi('/settings', {
        method: 'POST',
        body: JSON.stringify({
          render: readRenderSettings(),
          retention: readRetentionSettings(),
        }),
      });
      applySettingsPayload(payload.settings, payload.recommended);
      setMessage('bbb-retention-message', 'Сроки хранения сохранены.');
    } catch (error) {
      setMessage('bbb-retention-message', error.message, true);
    }
  }

  function drawSparkline(elementId, values, kind) {
    const container = document.getElementById(elementId);
    if (!container) return;
    const clean = (values || [])
      .map(value => Number(value))
      .filter(Number.isFinite)
      .slice(-HISTORY_LIMIT);
    if (!clean.length) {
      container.innerHTML = '<span class="bbb-sparkline-empty">Сбор данных…</span>';
      return;
    }

    const width = 240;
    const height = 44;
    const padX = 3;
    const padY = 5;
    const usableHeight = height - padY * 2;
    const xAt = index => padX + (width - padX * 2) *
      (clean.length === 1 ? 0 : index / (clean.length - 1));
    const yAt = value => padY + usableHeight *
      (1 - Math.min(100, Math.max(0, value)) / 100);
    const points = clean.map((value, index) => ({
      x: xAt(index),
      y: yAt(value),
    }));

    let linePath;
    if (points.length === 1) {
      const y = points[0].y.toFixed(2);
      linePath = `M${padX} ${y} L${width - padX} ${y}`;
    } else {
      linePath = points.map((point, index) =>
        `${index === 0 ? 'M' : 'L'}${point.x.toFixed(2)} ${point.y.toFixed(2)}`
      ).join(' ');
    }

    const firstX = points[0].x.toFixed(2);
    const lastX = points[points.length - 1].x.toFixed(2);
    const baseline = height - padY;
    const areaPath = `${linePath} L${lastX} ${baseline} L${firstX} ${baseline} Z`;
    const lastPoint = points[points.length - 1];
    const gridY = (padY + usableHeight * 0.5).toFixed(2);
    const gradientId = `bbb-spark-${kind}-fill`;

    container.innerHTML = `
      <svg viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" aria-hidden="true" focusable="false">
        <defs>
          <linearGradient id="${gradientId}" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="currentColor" stop-opacity="0.30"></stop>
            <stop offset="100%" stop-color="currentColor" stop-opacity="0"></stop>
          </linearGradient>
        </defs>
        <path class="bbb-spark-grid" d="M${padX} ${gridY} H${width - padX}"></path>
        <path class="bbb-spark-area" d="${areaPath}" fill="url(#${gradientId})"></path>
        <path class="bbb-spark-line" d="${linePath}"></path>
        <circle class="bbb-spark-dot" cx="${lastPoint.x.toFixed(2)}" cy="${lastPoint.y.toFixed(2)}" r="2.2"></circle>
      </svg>
    `;
  }

  async function refreshStats() {
    if (!customTabActive || document.hidden ||
        !document.getElementById(PANEL_ID)) return;
    try {
      const payload = await adminApi('/stats');
      const system = payload.system || {};
      const queue = payload.queue || {};
      const history = Array.isArray(payload.history) ? payload.history : [];
      text(document.getElementById('bbb-stat-cpu'), `${system.cpu_usage_percent ?? 0}%`);
      text(
        document.getElementById('bbb-stat-cpu-sub'),
        `${system.cpu_cores} ядер · load ${(system.cpu_load || []).map(v => v.toFixed(2)).join(' / ')}`
      );
      text(document.getElementById('bbb-stat-mem'), `${system.memory_used_gb ?? 0} / ${system.memory_total_gb ?? 0} ГБ`);
      text(document.getElementById('bbb-stat-mem-sub'), `${system.memory_percent ?? 0}% занято · свободно ${system.memory_available_gb ?? 0} ГБ`);
      text(document.getElementById('bbb-stat-disk'), `${system.disk?.used_gb ?? 0} / ${system.disk?.total_gb ?? 0} ГБ`);
      text(document.getElementById('bbb-stat-disk-sub'), `${system.disk?.percent ?? 0}% · свободно ${system.disk?.free_gb ?? 0} ГБ`);
      text(document.getElementById('bbb-stat-queue'), `${queue.done ?? 0} / ${queue.total ?? 0}`);
      text(document.getElementById('bbb-stat-queue-sub'), `очередь ${queue.queued ?? 0} · в работе ${queue.processing ?? 0} · ошибок ${queue.failed ?? 0}`);

      const historyCpu = history
        .map(item => Number(item.cpu_usage_percent))
        .filter(Number.isFinite);
      const historyMemory = history
        .map(item => Number(item.memory_percent))
        .filter(Number.isFinite);
      const cpuNow = Number(system.cpu_usage_percent);
      const memoryNow = Number(system.memory_percent);
      if (historyCpu.length) {
        cpuSeries = historyCpu.slice(-HISTORY_LIMIT);
      } else {
        if (!Number.isFinite(cpuNow)) cpuSeries = [];
        else cpuSeries = cpuSeries.concat(cpuNow).slice(-HISTORY_LIMIT);
      }
      if (historyMemory.length) {
        memorySeries = historyMemory.slice(-HISTORY_LIMIT);
      } else {
        if (!Number.isFinite(memoryNow)) memorySeries = [];
        else memorySeries = memorySeries.concat(memoryNow).slice(-HISTORY_LIMIT);
      }
      drawSparkline('bbb-stat-cpu-chart', cpuSeries, 'cpu');
      drawSparkline('bbb-stat-mem-chart', memorySeries, 'mem');

      text(document.getElementById('bbb-stat-uptime'), `Аптайм: ${formatUptime(system.uptime_seconds || 0)} · ${system.cpu_model || ''}`);
      const services = document.getElementById('bbb-stat-services');
      if (services) {
        services.innerHTML = '';
        for (const [unit, state] of Object.entries(system.services || {})) {
          const badge = document.createElement('span');
          badge.className = `badge ${state === 'active' ? 'text-bg-success' : 'text-bg-secondary'} bbb-service-badge`;
          badge.textContent = `${unit.replace('.service', '')}: ${state}`;
          services.appendChild(badge);
        }
      }
      const active = queue.active;
      const percent = Number(active?.percent) || 0;
      const bar = document.getElementById('bbb-queue-bar');
      if (bar) {
        bar.style.width = `${Math.max(0, Math.min(100, percent))}%`;
        bar.setAttribute('aria-valuenow', String(Math.round(percent)));
      }
      text(
        document.getElementById('bbb-queue-line'),
        active
          ? `${active.stage || 'обработка'} — ${active.recording} · ${Math.round(percent)}%`
          : 'Очередь сейчас не выполняется'
      );
    } catch (error) {
      text(document.getElementById('bbb-queue-line'), error.message);
    }
  }

  async function refreshLogs() {
    if (!customTabActive || document.hidden ||
        !document.getElementById(PANEL_ID)) return;
    const unit = document.getElementById('bbb-log-unit')?.value || 'bbb-dl';
    const lines = document.getElementById('bbb-log-lines')?.value || '250';
    const pre = document.getElementById('bbb-admin-log');
    setMessage('bbb-log-message', 'Загружаю…');
    try {
      const payload = await adminApi(
        `/logs?unit=${encodeURIComponent(unit)}&lines=${encodeURIComponent(lines)}`
      );
      if (pre) {
        pre.textContent = payload.text || '—';
        pre.scrollTop = pre.scrollHeight;
      }
      setMessage('bbb-log-message', '');
    } catch (error) {
      setMessage('bbb-log-message', error.message, true);
    }
  }

  function showServerPanel() {
    customTabActive = true;
    const panel = ensureServerPanel();
    if (!panel) return;
    pendingServerRestore = false;
    const tabContent = document.querySelector('#admin-panel .tab-content');
    if (tabContent) tabContent.style.display = 'none';
    panel.style.display = 'block';
    document.querySelectorAll('#admin-sidebar .nav-link').forEach(link => {
      link.classList.toggle('active', link.id === NAV_ID);
    });
    loadSettings();
    refreshStats();
    refreshLogs();
  }

  function hideServerPanel() {
    customTabActive = false;
    pendingServerRestore = false;
    const panel = document.getElementById(PANEL_ID);
    if (panel) panel.style.display = 'none';
    document.getElementById(NAV_ID)?.classList.remove('active');
    const tabContent = document.querySelector('#admin-panel .tab-content');
    if (tabContent) tabContent.style.display = '';
    if (location.hash === SERVER_HASH) {
      history.replaceState(null, '', `${location.pathname}${location.search}`);
    }
  }

  function initAdminNavigation() {
    const sidebar = document.getElementById('admin-sidebar');
    if (!sidebar) return;
    ensureServerNav();
    if (sidebar.dataset.bbbNavInit === '1') return;
    sidebar.dataset.bbbNavInit = '1';
    sidebar.addEventListener('click', event => {
      const link = event.target.closest('a');
      if (link && link.id !== NAV_ID) hideServerPanel();
    }, true);
  }

  function ensureFaviconPanel() {
    if (siteAdminAllowed !== true) return;
    if (location.pathname !== '/admin/site_settings') return;
    const pane = document.querySelector('#admin-panel .tab-pane.active');
    if (!pane) return;
    if (!/Фирменн|Фонов|brand/i.test(pane.innerText || '')) return;
    if (document.getElementById(FAVICON_PANEL_ID)) return;

    const panel = document.createElement('div');
    panel.id = FAVICON_PANEL_ID;
    panel.className = 'bbb-favicon-card mb-4';
    panel.innerHTML = `
      <h5>Фавикон сайта</h5>
      <p class="small text-muted">Иконка вкладки браузера. PNG, JPG, WEBP, ICO до 4 МБ — будет приведена к квадрату и сохранена как сайтовая иконка.</p>
      <div class="d-flex flex-wrap gap-3 align-items-center">
        <img id="bbb-favicon-preview" class="bbb-favicon-preview" alt="Текущий фавикон" src="/favicon.ico">
        <div>
          <input id="bbb-favicon-file" class="form-control form-control-sm" type="file" accept=".ico,.png,.jpg,.jpeg,.webp,image/png,image/jpeg,image/webp">
          <div class="d-flex gap-2 mt-2">
            <button type="button" class="btn btn-sm btn-brand" id="bbb-favicon-upload">Загрузить</button>
            <button type="button" class="btn btn-sm btn-delete" id="bbb-favicon-reset">Сбросить</button>
          </div>
        </div>
      </div>
      <div class="mt-2" id="bbb-favicon-message"></div>
    `;
    pane.appendChild(panel);
    panel.querySelector('#bbb-favicon-upload').addEventListener('click', uploadFavicon);
    panel.querySelector('#bbb-favicon-reset').addEventListener('click', resetFavicon);
  }

  async function uploadFavicon() {
    const input = document.getElementById('bbb-favicon-file');
    const file = input?.files?.[0];
    if (!file) {
      setMessage('bbb-favicon-message', 'Выберите файл иконки.', true);
      return;
    }
    if (file.size > 4 * 1024 * 1024) {
      setMessage('bbb-favicon-message', 'Файл больше 4 МБ.', true);
      return;
    }
    if (!/\.(ico|png|jpe?g|webp)$/i.test(file.name || '')) {
      setMessage('bbb-favicon-message', 'Поддерживаются PNG, JPG, WEBP и ICO.', true);
      return;
    }
    setMessage('bbb-favicon-message', 'Загружаю…');
    try {
      const data = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.onerror = () => reject(new Error('Не удалось прочитать файл'));
        reader.readAsDataURL(file);
      });
      const payload = await adminApi('/favicon', {
        method: 'POST',
        body: JSON.stringify({ data }),
      });
      updateFaviconLink(payload.url);
      const preview = document.getElementById('bbb-favicon-preview');
      if (preview) preview.src = payload.url;
      setMessage('bbb-favicon-message', 'Фавикон обновлён.');
    } catch (error) {
      setMessage('bbb-favicon-message', error.message, true);
    }
  }

  async function resetFavicon() {
    setMessage('bbb-favicon-message', 'Сбрасываю…');
    try {
      const payload = await adminApi('/favicon', { method: 'DELETE' });
      updateFaviconLink(payload.url);
      const preview = document.getElementById('bbb-favicon-preview');
      if (preview) preview.src = `${payload.url}?v=${Date.now()}`;
      setMessage('bbb-favicon-message', 'Фавикон сброшен.');
    } catch (error) {
      setMessage('bbb-favicon-message', error.message, true);
    }
  }

  function updateFaviconLink(url) {
    let link = document.querySelector('link[rel~="icon"]');
    if (!link) {
      link = document.createElement('link');
      link.rel = 'icon';
      document.head.appendChild(link);
    }
    link.href = url;
  }

  function ensureAdminExtras() {
    if (siteAdminAllowed !== true) return;
    if (!document.getElementById('admin-panel')) return;
    if (location.pathname !== '/admin/site_settings') {
      // The server tab can be used on every admin page.
    }
    initAdminNavigation();
    ensureFaviconPanel();
    if (customTabActive) {
      const panel = ensureServerPanel();
      if (panel) {
        const tabContent = document.querySelector('#admin-panel .tab-content');
        panel.style.display = 'block';
        if (tabContent) tabContent.style.display = 'none';
        document.querySelectorAll('#admin-sidebar .nav-link').forEach(link => {
          link.classList.toggle('active', link.id === NAV_ID);
        });
        if (pendingServerRestore) {
          pendingServerRestore = false;
          loadSettings();
          refreshStats();
          refreshLogs();
        }
      }
    }
  }

  window.addEventListener('hashchange', () => {
    if (location.hash === SERVER_HASH) {
      if (!customTabActive) {
        pendingServerRestore = true;
        showServerPanel();
      }
    } else if (customTabActive) {
      hideServerPanel();
    }
  });

  setInterval(ensureAdminExtras, 1000);
  let adminSchedulePending = false;
  function scheduleAdminExtras() {
    if (adminSchedulePending) return;
    adminSchedulePending = true;
    const run = () => {
      adminSchedulePending = false;
      ensureAdminExtras();
    };
    if (window.requestAnimationFrame) requestAnimationFrame(run);
    else setTimeout(run, 16);
  }
  const adminObserver = new MutationObserver(scheduleAdminExtras);
  if (document.documentElement) {
    adminObserver.observe(document.documentElement, {
      childList: true,
      subtree: true,
    });
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', scheduleAdminExtras);
  } else {
    scheduleAdminExtras();
  }
})();
