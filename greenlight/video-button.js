(() => {
  const BBB = 'https://big.zsfond.ru';
  const CLASS = 'bbb-mp4-fixed';
  const STATUS_CLASS = 'bbb-poll-status';
  const STATUS_BASE = '/bbb-custom-status';
  const API_BASE = '/bbb-custom-api';
  const ID_RE = /[a-f0-9]{40,}-\d{10,}/gi;
  let lastQueueSample = null;

  // Удаляем старые кнопки и наблюдатели
  for (const name of [
    'bbbDebugObserver',
    'bbbVideoObserver',
    'bbbDownloadObserver',
    'bbbFixedObserver'
  ]) {
    window[name]?.disconnect?.();
  }
  if (window.bbbStatusTimer) {
    clearInterval(window.bbbStatusTimer);
    window.bbbStatusTimer = null;
  }

  document.querySelectorAll(
    `.${CLASS}, .${STATUS_CLASS}, .bbb-mp4-download, .video-download-btn`
  ).forEach(el => el.remove());

  const idsFrom = value => [...new Set(
    [...String(value ?? '').matchAll(ID_RE)]
      .map(match => match[0])
  )];

  // Способ 1: ищем ID в данных React
  function fromReact(row) {
    const reactKey = Object.keys(row)
      .find(k => k.startsWith('__reactFiber$'));

    if (!reactKey) {
      console.warn('React Fiber не обнаружен');
      return null;
    }

    function collect(obj, result, seen = new WeakSet(), depth = 0) {
      if (typeof obj === 'string') {
        idsFrom(obj).forEach(id => result.add(id));
        return;
      }

      if (!obj || typeof obj !== 'object' ||
          obj.nodeType || depth > 5 || seen.has(obj)) return;

      seen.add(obj);
      if (Array.isArray(obj) && obj.length > 30) return;

      for (const [key, value] of Object.entries(obj)) {
        if ([
          '_owner', '_store', 'children', 'ref',
          'onClick', 'return', 'alternate', 'stateNode'
        ].includes(key)) continue;

        collect(value, result, seen, depth + 1);
      }
    }

    let fiber = row[reactKey];

    for (let level = 0; fiber && level < 6;
         level++, fiber = fiber.return) {

      const keyIDs = idsFrom(fiber.key);

      if (keyIDs.length === 1) {
        console.log('✅ ID из React key:', keyIDs[0]);
        return keyIDs[0];
      }

      const props = fiber.memoizedProps;

      for (const candidate of [
        props?.recording,
        props?.record,
        props?.recordingData
      ]) {
        if (!candidate || typeof candidate !== 'object') continue;

        for (const field of [
          'record_id', 'recordId',
          'recording_id', 'recordingId', 'recordID'
        ]) {
          const matches = idsFrom(candidate[field]);

          if (matches.length === 1) {
            console.log(`✅ ID из React ${field}:`, matches[0]);
            return matches[0];
          }
        }
      }

      const found = new Set();
      collect(props, found);

      if (found.size === 1) {
        const id = [...found][0];
        console.log('✅ ID из React props:', id);
        return id;
      }

      if (found.size > 1) {
        console.warn(
          `React уровень ${level}: несколько ID, пропускаем`,
          [...found]
        );
      }
    }

    return null;
  }

  // Способ 2: перехватываем результат штатной кнопки Copy
  function fromCopyButton(row) {
    const copy = row.querySelector(
      'button[title="Copy Recording Url(s)"]'
    );

    if (!copy) return Promise.resolve(null);

    return new Promise(resolve => {
      let finished = false;
      const restores = [];
      let timer;

      const finish = (id, source) => {
        if (finished) return;
        finished = true;

        clearTimeout(timer);

        for (const restore of restores.reverse()) {
          try {
            restore();
          } catch (error) {
            console.warn(error);
          }
        }

        document.removeEventListener('copy', copyEvent, true);

        if (id) console.log(`✅ ID из ${source}:`, id);
        resolve(id || null);
      };

      const capture = (text, source) => {
        const ids = idsFrom(text);

        console.log(`📋 ${source}:`, text);

        if (ids.length === 1) {
          finish(ids[0], source);
        } else if (ids.length > 1) {
          console.warn('Неоднозначные ID:', ids);
        }
      };

      const copyEvent = () => {
        const active = document.activeElement;

        if (active && /^(TEXTAREA|INPUT)$/.test(active.tagName)) {
          capture(active.value, 'copy event');
        } else {
          capture(String(window.getSelection()), 'copy event');
        }
      };

      // Перехват clipboard.writeText
      const clip = navigator.clipboard;

      if (clip && typeof clip.writeText === 'function') {
        try {
          const original = Object.getOwnPropertyDescriptor(
            clip, 'writeText'
          );

          Object.defineProperty(clip, 'writeText', {
            configurable: true,
            value(text) {
              capture(text, 'clipboard.writeText');
              return Promise.resolve();
            }
          });

          restores.push(() => {
            if (original) {
              Object.defineProperty(clip, 'writeText', original);
            } else {
              delete clip.writeText;
            }
          });
        } catch (error) {
          console.warn('Clipboard недоступен:', error);
        }
      }

      // Перехват ответа XHR
      const originalOpen = XMLHttpRequest.prototype.open;

      XMLHttpRequest.prototype.open = function(method, url, ...args) {
        if (/recording_url/i.test(String(url))) {
          this.addEventListener('load', () => {
            try {
              capture(this.responseText, 'XHR recording_url');
            } catch (error) {
              console.warn(error);
            }
          }, { once: true });
        }

        return originalOpen.call(this, method, url, ...args);
      };

      restores.push(() => {
        XMLHttpRequest.prototype.open = originalOpen;
      });

      // Перехват ответа fetch
      const originalFetch = window.fetch;

      if (typeof originalFetch === 'function') {
        window.fetch = function(...args) {
          const response = originalFetch.apply(this, args);
          const url = String(args[0]?.url ?? args[0] ?? '');

          if (/recording_url/i.test(url)) {
            Promise.resolve(response)
              .then(r => r.clone().text())
              .then(text => capture(text, 'fetch recording_url'))
              .catch(error => console.warn(error));
          }

          return response;
        };

        restores.push(() => {
          window.fetch = originalFetch;
        });
      }

      document.addEventListener('copy', copyEvent, true);

      timer = setTimeout(
        () => finish(null, 'timeout'),
        7000
      );

      console.log('📋 Нажимаем штатную кнопку Copy...');

      try {
        copy.click();
      } catch (error) {
        console.error('Ошибка кнопки Copy:', error);
        finish(null, 'error');
      }
    });
  }

  // --- НОВАЯ ФУНКЦИЯ ПРОВЕРКИ ГОТОВНОСТИ ВИДЕО ---
  async function checkVideoExists(recordingId) {
    try {
      const response = await fetch(`${BBB}/playback/video/${recordingId}/video.mp4`, { method: 'HEAD' });
      return response.ok;
    } catch (e) {
      return false;
    }
  }

  async function getRecordingStatus(recordingId) {
    try {
      const response = await fetch(
        `${STATUS_BASE}/${encodeURIComponent(recordingId)}.json?t=${Date.now()}`,
        { cache: 'no-store' }
      );
      if (!response.ok) return null;
      return await response.json();
    } catch (error) {
      return null;
    }
  }

  function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, char => ({
      '&': '&amp;',
      '<': '&lt;',
      '>': '&gt;',
      '"': '&quot;',
      "'": '&#39;'
    }[char]));
  }

  function formatEta(seconds) {
    if (!Number.isFinite(seconds) || seconds < 0) return '—';
    const total = Math.round(seconds);
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const secs = total % 60;
    return `${hours} ч ${minutes} мин ${secs} с`;
  }

  function renderStatus(statusEl, status) {
    if (!statusEl) return;

    if (!status) {
      statusEl.style.display = 'none';
      statusEl.innerHTML = '';
      return;
    }

    const state = status.state || '';
    const stage = status.stage || '';
    const message = status.message || '';
    const percent = Number(status.percent);
    const knownPercent = Number.isFinite(percent);
    const progressState = ['queued', 'source', 'render', 'encoding'].includes(state);

    statusEl.style.display = 'block';
    statusEl.style.marginLeft = '0';
    statusEl.style.verticalAlign = 'middle';
    statusEl.style.minWidth = '0';
    statusEl.style.width = '105px';
    statusEl.style.maxWidth = '105px';

    if (state === 'done') {
      statusEl.style.display = 'none';
      statusEl.innerHTML = '';
      return;
    }

    if (state === 'skipped') {
      statusEl.style.display = 'none';
      statusEl.innerHTML = '';
      return;
    }

    if (progressState) {
      const label = knownPercent && percent > 0
        ? `${stage || 'Видео в обработке'} · ${Math.round(percent)}%`
        : (stage || 'Видео в обработке');
      const width = knownPercent && percent > 0
        ? `${Math.max(2, Math.min(100, percent))}%`
        : '100%';
      const striped = knownPercent && percent > 0
        ? ''
        : ' progress-bar-striped progress-bar-animated';
      statusEl.innerHTML =
        `<div class="small text-muted" style="line-height:1.1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escapeHtml(label)}</div>` +
        `<div class="progress" style="height:5px;margin-top:3px;"><div class="progress-bar${striped}" style="width:${width};"></div></div>`;
      return;
    }

    const label = state === 'failed'
      ? `Ошибка: ${message || 'обработка не удалась'}`
      : `${stage || state}${message ? ': ' + message : ''}`;
    statusEl.innerHTML =
      `<div class="small ${state === 'failed' ? 'text-danger' : 'text-muted'}" ` +
      `style="line-height:1.1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;" ` +
      `title="${escapeHtml(label)}">${escapeHtml(label)}</div>`;
  }

  function applyButtonState(button, statusEl, status) {
    if (!button) return;
    const state = status?.state;

    if (!status) {
      button.disabled = false;
      button.removeAttribute('aria-disabled');
      delete button.dataset.tooltip;
      button.textContent = '⬇ Скачать MP4';
      renderStatus(statusEl, null);
      return;
    }

    if (['queued', 'source', 'render', 'encoding'].includes(state)) {
      button.disabled = false;
      button.setAttribute('aria-disabled', 'true');
      delete button.dataset.tooltip;
      button.textContent = '⏳ Видео в обработке';
      button.title = status.stage || 'Видео в обработке';
    } else if (state === 'failed') {
      button.disabled = false;
      button.removeAttribute('aria-disabled');
      delete button.dataset.tooltip;
      button.textContent = '↻ Перерендерить';
      button.title = status.message || 'Ошибка обработки';
    } else if (state === 'skipped') {
      button.disabled = false;
      button.setAttribute('aria-disabled', 'true');
      delete button.dataset.tooltip;
      button.textContent = 'Пропущено';
      button.title = status.message || 'Пропущено';
    } else {
      button.disabled = false;
      button.removeAttribute('aria-disabled');
      delete button.dataset.tooltip;
      button.textContent = '⬇ Скачать MP4';
      button.title = '';
    }
    renderStatus(statusEl, status);
  }

  async function requestRetry(recordingId) {
    try {
      const response = await fetch(
        `${API_BASE}/retry/${encodeURIComponent(recordingId)}`,
        {
          method: 'POST',
          credentials: 'same-origin',
          headers: {
            'Content-Type': 'application/json',
            'X-BBB-Retry': '1'
          }
        }
      );
      if (response.ok) return true;
      const payload = await response.json().catch(() => ({}));
      alert(payload.error || 'Не удалось отправить запись на перерендер.');
    } catch (error) {
      alert('Не удалось отправить запись на перерендер.');
    }
    return false;
  }

  async function refreshRow(row, button, statusEl) {
    let id = button?.dataset.recordingId;

    if (!id) {
      id = idsFrom(row.outerHTML)[0] || fromReact(row);
      if (id) button.dataset.recordingId = id;
    }

    if (!id) return;

    let status = await getRecordingStatus(id);

    if (!status) {
      const ready = await checkVideoExists(id);
      status = {
        state: ready ? 'done' : 'queued',
        percent: ready ? 100 : 0,
        stage: ready ? 'Готово' : 'Видео в обработке',
        message: ''
      };
    }

    if (button.dataset.busy === '1') return;
    applyButtonState(button, statusEl, status);
  }

  function refreshAllRows() {
    document.querySelectorAll(`.${CLASS}`).forEach(button => {
      const row = button.closest('tr');
      const statusEl = row?.querySelector(`.${STATUS_CLASS}`);
      if (row) refreshRow(row, button, statusEl);
    });
  }

  async function refreshQueueSummary() {
    const container = document.querySelector('#server-recordings');
    if (!container) return;

    let summary = document.getElementById('bbb-custom-queue-summary');
    if (!summary) {
      summary = document.createElement('div');
      summary.id = 'bbb-custom-queue-summary';
      summary.className = 'bbb-queue-summary py-2 mb-3 small';
      container.prepend(summary);
    }

    let queue;
    try {
      const response = await fetch(
        `${STATUS_BASE}/queue.json?t=${Date.now()}`,
        { cache: 'no-store' }
      );
      if (!response.ok) {
        summary.style.display = 'none';
        return;
      }
      queue = await response.json();
    } catch (error) {
      summary.style.display = 'none';
      return;
    }

    summary.style.display = 'block';
    const active = queue.active;
    let activeLine = 'Очередь сейчас не выполняется';
    let etaLine = 'Осталось примерно: —';
    let activeBar = '';

    if (active) {
      const percent = Number(active.percent);
      const started = Number(active.started);
      const now = Date.now() / 1000;
      const knownPercent = Number.isFinite(percent) && percent > 0;
      const width = knownPercent ? Math.max(2, Math.min(100, percent)) : 100;
      const striped = knownPercent ? '' : ' progress-bar-striped progress-bar-animated';
      activeLine =
        `Сейчас: ${escapeHtml(active.stage || 'обработка')} — ` +
        `${escapeHtml(active.recording)}` +
        (knownPercent ? ` · ${Math.round(percent)}%` : ' · идёт работа');
      activeBar =
        `<div class="progress mt-1" style="height:5px;max-width:420px;">` +
        `<div class="progress-bar${striped}" style="width:${width}%;"></div></div>`;

      let etaSeconds = null;
      if (Number.isFinite(percent) && percent > 0 && percent < 100) {
        if (Number.isFinite(started) && started > 0 && now > started) {
          etaSeconds = (now - started) * (100 - percent) / percent;
        } else if (
          lastQueueSample &&
          lastQueueSample.recording === active.recording &&
          now > lastQueueSample.time &&
          percent > lastQueueSample.percent
        ) {
          const rate = (percent - lastQueueSample.percent) /
            (now - lastQueueSample.time);
          if (rate > 0) etaSeconds = (100 - percent) / rate;
        }
      }
      if (etaSeconds !== null) {
        etaLine = `Осталось примерно: ${formatEta(etaSeconds)}`;
      } else if (percent >= 100) {
        etaLine = 'Осталось примерно: 0 ч 0 мин 0 с';
      } else {
        etaLine = 'Осталось примерно: оценивается…';
      }
      lastQueueSample = { recording: active.recording, percent, time: now };
    } else {
      lastQueueSample = null;
    }

    summary.innerHTML =
      `<div class="d-flex flex-wrap gap-3 align-items-center">` +
      `<strong>Обработка видео</strong>` +
      `<span>Готово: ${Number(queue.done) || 0}</span>` +
      `<span>В работе: ${Number(queue.processing) || 0}</span>` +
      `<span>В очереди: ${Number(queue.queued) || 0}</span>` +
      `<span>Ошибки: ${Number(queue.failed) || 0}</span>` +
      `<span>Пропущено: ${Number(queue.skipped) || 0}</span>` +
      `</div>` +
      `<div class="mt-1 text-muted">${activeLine}</div>` +
      `<div class="small text-muted" id="bbb-queue-eta">${etaLine}</div>` +
      activeBar;
  }

  // Добавляем кнопки скачивания
  function installButtons() {
    document.querySelectorAll(
      'button.btn-format-presentation'
    ).forEach(presentation => {

      const row = presentation.closest('tr');

      if (!row || row.querySelector(`.${CLASS}`)) return;

      const button = document.createElement('button');
      button.type = 'button';
      const statusEl = document.createElement('span');
      statusEl.className = STATUS_CLASS;
      statusEl.style.display = 'none';

      // Копируем классы у кнопки presentation, добавляя свой уникальный класс для поиска
      button.className = 
        `${CLASS} btn-sm rounded-pill me-1 mt-1 border-0 btn-format-presentation btn btn-primary`;

      button.textContent = '⬇ Скачать MP4';
      
      // Убираем все кастомные стили (style.cssText), чтобы кнопка приняла вид стандартной
      // Если нужно немного отступа, можно оставить только margin-left
      button.style.marginLeft = '6px';

      const initialId = idsFrom(row.outerHTML)[0] || fromReact(row);
      if (initialId) button.dataset.recordingId = initialId;

      button.addEventListener('click', async event => {
        event.preventDefault();
        event.stopPropagation();

        if (button.disabled) return;
        if (button.getAttribute('aria-disabled') === 'true') return;

        button.dataset.busy = '1';
        button.disabled = true;
        button.textContent = '⏳ Ищу ID...';

        console.group('🎬 BBB MP4 DOWNLOAD');

        console.log(
          'Запись:',
          row.querySelector('strong input')?.value ||
          row.innerText.slice(0, 100)
        );

        try {
          let id = idsFrom(row.outerHTML)[0] || fromReact(row);

          if (!id) {
            id = await fromCopyButton(row);
          }

          if (!id) {
            console.error(
              '❌ ID не найден: React/Copy не дали ссылки',
              row
            );

            alert(
              'ID не найден. Смотри консоль: ' +
              'React/Copy не дали ссылки.'
            );
            return;
          }
          button.dataset.recordingId = id;

          // --- ПРОВЕРКА ГОТОВНОСТИ ВИДЕО ---
          button.textContent = '⏳ Проверяю видео...';
          const videoUrl = `${BBB}/playback/video/${id}/video.mp4`;
          const status = await getRecordingStatus(id);
          if (status && status.state === 'failed') {
            if (await requestRetry(id)) {
              applyButtonState(button, statusEl, {
                state: 'queued',
                percent: 0,
                stage: 'Перезапуск рендера',
                message: 'Ожидает повтора'
              });
            }
            return;
          }
          if (status && ['queued', 'source', 'render', 'encoding', 'skipped'].includes(status.state)) {
            applyButtonState(button, statusEl, status);
            return;
          }
          const isReady = await checkVideoExists(id);

          if (!isReady) {
            console.warn('❌ Видео еще не готово:', videoUrl);
            applyButtonState(button, statusEl, {
              state: 'queued',
              percent: 0,
              stage: 'Видео в обработке',
              message: 'Попробуйте позже'
            });
            return; // Прерываем выполнение, если видео нет
          }
          // ----------------------------------

          console.log('🆔 ID:', id);
          console.log('🔗 ТОЧНАЯ ССЫЛКА:', videoUrl);

          const a = document.createElement('a');
          a.href = videoUrl;
          a.download = `BBB_${id}.mp4`;
          a.target = '_blank';
          a.rel = 'noopener noreferrer';

          document.body.appendChild(a);
          a.click();
          a.remove();

          console.log('✅ Открытие/скачивание запущено');

        } catch (error) {
          console.error('❌ Ошибка:', error);
          alert('Ошибка скачивания — смотри консоль F12.');

        } finally {
          delete button.dataset.busy;
          refreshRow(row, button, statusEl);
          console.groupEnd();
        }
      });

      presentation.insertAdjacentElement('afterend', button);
      button.insertAdjacentElement('afterend', statusEl);
      refreshRow(row, button, statusEl);
    });
  }

  const start = () => {
    installButtons();
    refreshQueueSummary();
    window.bbbStatusTimer = setInterval(() => {
      refreshAllRows();
      refreshQueueSummary();
    }, 7000);

    const observer = new MutationObserver(() => {
      installButtons();
      if (
        !document.getElementById('bbb-custom-queue-summary') &&
        document.querySelector('#server-recordings')
      ) {
        refreshQueueSummary();
      }
    });

    observer.observe(document.body, {
      childList: true,
      subtree: true
    });

    window.bbbFixedObserver = observer;
    console.log('✅ BBB MP4: кнопки добавлены');
  };

  if (document.readyState === 'loading') {
    document.addEventListener(
      'DOMContentLoaded', start, { once: true }
    );
  } else {
    start();
  }
})();
