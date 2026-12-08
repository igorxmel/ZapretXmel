(function () {
  'use strict';

  /* ========================================================================
     1. UTILITIES (XSS-SAFE ESCAPING, DOM HELPERS, CLIPBOARD)
     ======================================================================== */
  function escapeHtml(str) {
    return String(str == null ? '' : str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function $(id) {
    return document.getElementById(id);
  }

  function nowStamp() {
    return new Date().toTimeString().slice(0, 8);
  }

  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  function parsePortList(str) {
    const raw = String(str || '').trim();
    if (!raw) return [];
    const ports = [];
    for (const part of raw.split(/[\s,;]+/)) {
      if (!part) continue;
      if (!/^\d+$/.test(part)) return null;
      const n = Number(part);
      if (n < 1 || n > 65535) return null;
      ports.push(n);
    }
    return Array.from(new Set(ports)).sort((a, b) => a - b);
  }

  /* ========================================================================
     2. UI API v1 CLIENT (TOKEN BOOTSTRAP, CAPABILITIES, OPERATION POLLING)
     ======================================================================== */
  const api = {
    token: null,
    active: false,
    capabilities: { get: [], post: [], nativeSections: [], nativeCommands: [], extensions: [] },
    pollingOperation: false,
    syncTimer: null,
    syncBusy: false
  };

  function initSessionToken() {
    let token = '';
    try {
      if (location.hash && location.hash.length > 1) {
        token = decodeURIComponent(location.hash.slice(1)).trim();
        if (token) {
          sessionStorage.setItem('zx-session', token);
        }
        history.replaceState(null, '', location.pathname + location.search);
      } else {
        token = sessionStorage.getItem('zx-session') || '';
      }
    } catch (e) {
      token = '';
    }
    api.token = token || null;
    api.active = Boolean(api.token);
    document.body.classList.toggle('api-mode', api.active);
  }

  function hasCap(method, route) {
    if (!api.active) return false;
    const list = api.capabilities[method.toLowerCase()] || [];
    return list.includes(route) || list.includes('/api/v1/' + route);
  }

  function hasNativeCmd(cmd) {
    return api.active && api.capabilities.nativeCommands.includes(cmd);
  }

  function hasNativeSection(sec) {
    return api.active && api.capabilities.nativeSections.includes(sec);
  }

  function hasExt(name) {
    return api.active && api.capabilities.extensions.includes(name);
  }

  async function apiRequest(method, route, payload, options) {
    if (!api.active) return null;
    const optsCfg = options || {};
    const url = route.startsWith('/') ? route : '/api/v1/' + route;
    const opts = {
      method: method.toUpperCase(),
      headers: {
        'Authorization': 'Bearer ' + api.token
      }
    };
    if (payload !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(payload);
    }

    let res;
    try {
      res = await fetch(url, opts);
    } catch (err) {
      if (!optsCfg.silent) showSessionEnded('Нет связи с локальным сервером ZapretXmel.');
      return null;
    }

    if (res.status === 401 || res.status === 403 || res.status === 410) {
      api.active = false;
      stopBackgroundSync();
      showSessionEnded('Сеанс UI API завершён. Перезапустите оболочку из ZapretXmel.');
      return null;
    }

    const data = await res.json().catch(() => ({}));

    if (res.status === 409) {
      if (!optsCfg.silent) {
        showToast(data.error || data.message || 'Программа сейчас занята другой операцией.');
      }
      return { conflict: true, error: data.error || data.message || 'Конфликт состояния' };
    }

    if (!res.ok) {
      if (!optsCfg.silent) {
        showToast(data.error || data.message || ('Ошибка API: ' + res.status));
      }
      return null;
    }

    if (data && data.operationId != null && !optsCfg.noPoll) {
      const opResult = await pollOperation(data.operationId, optsCfg.label || 'Выполняется…');
      return { ...data, ...opResult };
    }

    return data;
  }

  async function apiGet(route, force, options) {
    if (!api.active) return null;
    if (!force && !hasCap('get', route)) return null;
    return apiRequest('GET', route, undefined, options);
  }

  async function apiPost(route, payload, fallbackNativeCmd, options) {
    if (!api.active) return null;
    if (!hasCap('post', route)) {
      if (fallbackNativeCmd && hasNativeCmd(fallbackNativeCmd) && hasCap('post', 'native-command')) {
        return apiRequest('POST', 'native-command', { command: fallbackNativeCmd }, options);
      }
      if (options && options.fallbackSection && hasNativeSection(options.fallbackSection) && hasCap('post', 'open-native')) {
        return apiRequest('POST', 'open-native', { section: options.fallbackSection }, options);
      }
      return null;
    }
    return apiRequest('POST', route, payload || {}, options);
  }

  async function pollOperation(operationId, label) {
    api.pollingOperation = true;
    setBusy(true, label || 'Ожидание подтверждения…');
    try {
      while (api.active) {
        await sleep(600);
        const res = await apiRequest('GET', 'operation-status', undefined, { silent: true });
        if (!res || !res.operation) {
          return { ok: false, state: 'failed', operation: null };
        }
        const op = res.operation;
        if (operationId != null && op.id !== operationId) {
          return { ok: false, state: 'failed', operation: op };
        }
        if (op.state === 'waiting') {
          setBusy(true, 'Подтвердите действие в окне ZapretXmel…');
          continue;
        }
        if (op.state === 'running') {
          const pct = typeof op.percent === 'number' ? (' ' + op.percent + '%') : '';
          setBusy(true, (label || 'Выполняется…') + pct);
          continue;
        }
        if (op.state === 'failed') {
          if (op.error) showToast(op.error);
          return { ok: false, state: 'failed', operation: op };
        }
        if (op.state === 'cancelled') {
          return { ok: false, state: 'cancelled', operation: op };
        }
        if (op.state === 'done') {
          return { ok: true, state: 'done', operation: op };
        }
        return { ok: false, state: op.state || 'failed', operation: op };
      }
      return { ok: false, state: 'failed', operation: null };
    } finally {
      api.pollingOperation = false;
      setBusy(false);
    }
  }

  function showSessionEnded(msg) {
    const b = $('sessionBanner');
    $('sessionBannerText').textContent = msg;
    b.classList.add('visible');
  }

  /* ========================================================================
     3. APPLICATION STATE (DEMO DEFAULTS + LIVE API HYDRATION)
     ======================================================================== */
  const NAV_ITEMS = [
    { id: 'dashboard', label: 'Обзор', short: 'Обзор', title: 'Обзор', subtitle: 'Состояние обхода блокировок и быстрые действия', icon: 'grid' },
    { id: 'strategies', label: 'Стратегии', short: 'Стратегии', title: 'Стратегии', subtitle: 'Набор правил обхода. Универсальной стратегии нет — у разных провайдеров работают разные.', icon: 'sliders' },
    { id: 'autopick', label: 'Подбор стратегии', short: 'Подбор', title: 'Подбор стратегии', subtitle: 'Каждая стратегия поднимается по очереди и проверяется на одних и тех же сервисах.', icon: 'spark' },
    { id: 'lists', label: 'Списки', short: 'Списки', title: 'Списки', subtitle: 'Свои домены и исключения вдобавок к спискам сборки — переживают обновление ядра.', icon: 'list' },
    { id: 'profiles', label: 'Профили', short: 'Профили', title: 'Профили приложений', subtitle: 'Пропустить через обход отдельную программу — игру или клиент.', icon: 'user' },
    { id: 'telegram', label: 'Telegram', short: 'Telegram', title: 'Telegram', subtitle: 'Локальный MTProto-прокси tg-ws-proxy для Telegram Desktop.', icon: 'send' },
    { id: 'diagnostics', label: 'Диагностика', short: 'Диагностика', title: 'Диагностика', subtitle: 'Проверяет конфликтующие программы, службы, сеть и собирает разбор ИИ.', icon: 'activity' },
    { id: 'updates', label: 'Обновления', short: 'Обновления', title: 'Обновления', subtitle: 'Обновление программы, ядра Flowseal, прокси Telegram, ipset и hosts.', icon: 'refresh' },
    { id: 'settings', label: 'Настройки', short: 'Настройки', title: 'Настройки', subtitle: 'Запуск, внешний вид, проверки, сборка zapret, файлы и удаление.', icon: 'settings' },
    { id: 'support', label: 'Поддержка', short: 'Поддержка', title: 'Поддержка', subtitle: 'Благодарности, форум сообщества, отчёты об ошибках и помощь проекту.', icon: 'heart' },
    { id: 'logs', label: 'Логи', short: 'Логи', title: 'Логи', subtitle: 'Вывод winws, журнал прокси для Telegram и самой программы.', icon: 'terminal' }
  ];

  const INITIAL_STRATEGIES = [
    'general', 'general (ALT)', 'general (ALT2)', 'general (ALT3)', 'general (ALT4)',
    'general (ALT5)', 'general (ALT6)', 'general (ALT7)', 'general (ALT8)', 'general (ALT9)',
    'general (ALT10)', 'general (ALT11)', 'general (ALT12)', 'general (ALT13)',
    'general (EXP)', 'general (FAKE TLS AUTO ALT)', 'general (FAKE TLS AUTO ALT2)',
    'general (FAKE TLS AUTO ALT3)', 'general (FAKE TLS AUTO)',
    'general (SIMPLE FAKE ALT)', 'general (SIMPLE FAKE ALT2)', 'general (SIMPLE FAKE)'
  ].map((name, i) => ({
    name,
    sections: 7 + (i % 4),
    args: 88 + (i * 5) % 34,
    fav: name === 'general (ALT)' || name === 'general (ALT4)',
    health: null,
    stability: i === 1 ? '94% за 12 замеров' : (i === 4 ? '98% за 9 замеров' : 'нет замеров'),
    failureWindow: null,
    scores: i === 1 ? [{ service: 'YouTube', percent: 96 }, { service: 'Discord', percent: 92 }] : (i === 4 ? [{ service: 'YouTube', percent: 98 }, { service: 'Discord', percent: 95 }] : []),
    rules: [
      '1. UDP 443 · обход: fake · списки: list-general, list-general-user',
      '2. UDP 19294-19344,50000-50100 · обход: fake',
      '3. TCP 2053,2083,2087,2096,8443 · обход: ' + (i % 2 ? 'fake, fakedsplit' : 'multisplit'),
      '4. TCP 443 · обход: ' + (i % 3 === 0 ? 'fake, multisplit' : 'fake, fakedsplit') + ' · списки: list-google',
      '5. TCP 80,443 · обход: fake, fakedsplit · списки: list-general, list-general-user',
      '6. UDP 443 · обход: fake',
      '7. TCP 80,443,8443 · обход: fake, fakedsplit',
      '8. TCP 12 · обход: fake, fakedsplit',
      '9. UDP 12 · обход: fake'
    ]
  }));

  const SUBTHEME_NAMES = {
    obsidian: 'Матовый обсидиан',
    fliptabl: 'Flip tabl',
    shtorka: 'Японская шторка',
    eink: 'Чертёжный e-link'
  };

  const state = {
    appVersion: '1.1.2',
    autopickAdaptive: false,
    aiDns: { readable: true, enabled: false, entries: 0, reached: [] },
    youtubeWs: { mode: '', modes: [] },
    gamingPresets: [],
    helpGuide: [],
    coreVersion: '1.10.3',
    proxyVersion: '0.4.2',
    corePresent: true,
    subtheme: 'obsidian',
    themePref: 'dark',
    mode: 'dark',
    animations: true,
    smoothPages: true,
    floatingToasts: true,
    cardStyle: 'raised',
    busy: false,
    busyText: '',
    externalInstall: false,
    updateAvailable: false,
    updateBannerDismissed: false,
    updateRestartRequired: false,
    stagedVersion: '',
    availableUpdates: [],
    updatePolicy: {
      autoUpdate: false,
      testingBuilds: false,
      ignoredUpdates: []
    },
    coreBackups: [
      { id: '1.10.2', version: '1.10.2', createdAt: '2026-10-10' },
      { id: '1.9.8', version: '1.9.8', createdAt: '2026-09-24' }
    ],
    activeTab: 'dashboard',
    bypassOn: false,
    bypassPausedByVpn: false,
    tgState: 'not_installed',
    proxyConnected: false,
    proxyStuck: false,
    selectedStrategy: 'general (ALT)',
    activeStrategy: null,
    viewingStrategy: 'general (ALT)',
    strategyFilter: '',
    strategyCount: INITIAL_STRATEGIES.length,
    runMode: 'service',
    serviceState: '',
    winwsCount: 0,
    networkQuality: null,
    networkLabel: 'есть подключение',
    vpnPauseEnabled: false,
    vpnTarget: 'auto',
    vpnCurrentLabel: 'Любой VPN — найти автоматически',
    vpnDetected: null,
    repairRunning: false,
    ipsetMode: 'none',
    hostsWritten: false,
    activeProfilesList: [],
    strategies: INITIAL_STRATEGIES,
    autopickTargets: [
      { id: 'Discord', label: 'Discord', checks: 3, on: true },
      { id: 'YouTube', label: 'YouTube', checks: 3, on: true },
      { id: 'Google', label: 'Google', checks: 1, on: true },
      { id: 'DNS', label: 'DNS (PING-only)', checks: 1, on: true },
      { id: 'dpi', label: 'Проверка DPI', checks: 36, on: false }
    ],
    autopickRunning: false,
    autopickBest: null,
    autopickInterruptedAt: null,
    autopickTimer: null,
    autopickElapsedTimer: null,
    autopickUncovered: [],
    listTypes: [
      { id: 'list-general-user.txt', kind: 'domain', title: 'Свои домены' },
      { id: 'list-exclude-user.txt', kind: 'domain', title: 'Исключения' },
      { id: 'ipset-exclude-user.txt', kind: 'ip', title: 'Исключения IP' }
    ],
    lists: {
      'list-general-user.txt': ['discord.com', 'youtube.com', 'googlevideo.com', 'rutracker.org', 'soundcloud.com'],
      'list-exclude-user.txt': ['gosuslugi.ru', 'sberbank.ru', 'nalog.gov.ru'],
      'ipset-exclude-user.txt': ['192.168.0.0/16', '10.0.0.0/8']
    },
    listsInvalidCounts: {},
    listsSavedBackup: null,
    activeListKey: 'list-general-user.txt',
    listViewMode: 'tags',
    recordApps: [
      { id: 'Discord.exe', title: 'Discord', executable: 'Discord.exe' },
      { id: 'RobloxPlayerBeta.exe', title: 'Roblox', executable: 'RobloxPlayerBeta.exe' },
      { id: 'steam.exe', title: 'Steam', executable: 'steam.exe' },
      { id: 'Spotify.exe', title: 'Spotify', executable: 'Spotify.exe' },
      { id: 'Telegram.exe', title: 'Telegram', executable: 'Telegram.exe' }
    ],
    profiles: [
      { name: 'Roblox', active: false, autoStart: true, empty: false, summary: 'адресов 2, TCP-портов 1, UDP-портов 100', addresses: ['128.116.0.0/17'], tcpPorts: [443], udpPorts: [49152], hasApplication: true },
      { name: 'Discord Voice', active: false, autoStart: false, empty: false, summary: 'адресов 2, TCP-портов 1, UDP-портов 2', addresses: ['162.159.130.233'], tcpPorts: [443], udpPorts: [50000, 50001], hasApplication: true }
    ],
    recording: false,
    recordPoints: 0,
    recordTimer: null,
    aiProviders: [
      { id: 'anthropic', title: 'Claude', hasKey: false, models: ['claude-opus-5-5', 'claude-sonnet-5-5'] },
      { id: 'groq', title: 'Groq', hasKey: false, models: ['llama-3.3-70b-versatile'] },
      { id: 'gemini', title: 'Google Gemini', hasKey: true, models: ['gemini-2.5-flash', 'gemini-2.5-pro'] },
      { id: 'openrouter', title: 'OpenRouter', hasKey: false, models: ['anthropic/claude-3.5-sonnet'] }
    ],
    aiHistory: [
      { asked_at: '2026-10-13T21:14:00', problem: 'Discord зависает на RTC Connecting', verdict: 'Вероятна блокировка UDP-диапазона 50000-50100.', cause: 'Провайдер фильтрует голосовой трафик Discord.', steps: ['Выберите стратегию «general (ALT4)»', 'Или включите профиль Discord Voice'], provider: 'gemini', model: 'gemini-2.5-flash' }
    ],
    fakePackets: {
      sources: ['quic_initial_www_google_com', 'tls_clienthello_www_google_com'],
      slots: [
        { filename: 'ACTIVE_DISCORD_UDP.bin', title: 'Discord UDP', current: 'quic_initial_www_google_com' },
        { filename: 'ACTIVE_GAME_UDP.bin', title: 'Игровой фильтр UDP', current: 'quic_initial_www_google_com' }
      ]
    },
    uiScale: 1,
    activeLogSource: 'engine',
    logs: {
      engine: ['[info] Вывод winws появляется здесь в режиме «Обычный процесс».'],
      proxy: ['[info] Журнал прокси пуст: прокси для Telegram ещё не запускался.'],
      app: [
        '[05:30:01] ZapretXmel v1.0.0 запущен (ядро Flowseal 1.10.3)',
        '[05:30:02] Загружено стратегий: 22. Выбрана «general (ALT)».',
        '[05:30:02] Прокси Telegram (tg-ws-proxy) не установлен.'
      ]
    }
  };

  state.listsSavedBackup = JSON.parse(JSON.stringify(state.lists));

  try {
    const savedSub = localStorage.getItem('zx_subtheme');
    const savedPref = localStorage.getItem('zx_theme_pref');
    if (savedSub && SUBTHEME_NAMES[savedSub]) state.subtheme = savedSub;
    if (savedPref === 'dark' || savedPref === 'light' || savedPref === 'system') state.themePref = savedPref;
  } catch (e) {}

  /* ========================================================================
     4. ICON LIBRARY (INLINE SVG, ZERO EXTERNAL IMAGES)
     ======================================================================== */
  function getNavIconSvg(name) {
    const icons = {
      grid: '<svg class="nav-icon dot-grid" viewBox="0 0 16 16" fill="currentColor"><rect x="2" y="2" width="5" height="5" rx="1"/><rect x="9" y="2" width="5" height="5" rx="1"/><rect x="2" y="9" width="5" height="5" rx="1"/><rect x="9" y="9" width="5" height="5" rx="1"/></svg>',
      sliders: '<svg class="nav-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M2 5h12M2 11h12"/><circle cx="6" cy="5" r="1.5" fill="currentColor"/><circle cx="10" cy="11" r="1.5" fill="currentColor"/></svg>',
      spark: '<svg class="nav-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M8 2v12M2 8h12"/></svg>',
      list: '<svg class="nav-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M6 4h8M6 8h8M6 12h8"/><circle cx="3" cy="4" r="0.8" fill="currentColor"/><circle cx="3" cy="8" r="0.8" fill="currentColor"/><circle cx="3" cy="12" r="0.8" fill="currentColor"/></svg>',
      user: '<svg class="nav-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><circle cx="8" cy="5.5" r="2.5"/><path d="M3.5 13.5c.8-2.3 2.5-3.5 4.5-3.5s3.7 1.2 4.5 3.5"/></svg>',
      send: '<svg class="nav-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><path d="M14 2L7 9M14 2l-4 12-3-5-5-3 12-4z"/></svg>',
      activity: '<svg class="nav-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M2 8h3l2-4 2 8 2-4h3"/></svg>',
      refresh: '<svg class="nav-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M13 8a5 5 0 1 1-1.4-3.5M13 2.5v3h-3"/></svg>',
      settings: '<svg class="nav-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="8" cy="8" r="2.3"/><path d="M8 2v1.6M8 12.4V14M2 8h1.6M12.4 8H14M3.8 3.8l1.1 1.1M11.1 11.1l1.1 1.1M12.2 3.8l-1.1 1.1M4.9 11.1l-1.1 1.1" stroke-linecap="round"/></svg>',
      heart: '<svg class="nav-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><path d="M8 13.5s-5-3.2-5-6.7A3 3 0 0 1 8 4.6a3 3 0 0 1 5 2.2c0 3.5-5 6.7-5 6.7z"/></svg>',
      terminal: '<svg class="nav-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="12" height="10" rx="2"/><path d="M5 7l2 1.5L5 10M8.5 10h2.5"/></svg>'
    };
    return icons[name] || '';
  }

  /* ========================================================================
     5. TOAST, LOGS, BUSY INDICATOR & MODAL
     ======================================================================== */
  function addLog(source, msg) {
    if (!state.logs[source]) state.logs[source] = [];
    state.logs[source].push('[' + nowStamp() + '] ' + msg);
    if (state.activeTab === 'logs') renderLogs();
  }

  function showToast(text) {
    if (!state.floatingToasts) return;
    const stack = $('toastStack');
    const el = document.createElement('div');
    el.className = 'toast';
    el.textContent = text;
    stack.appendChild(el);
    setTimeout(() => {
      el.classList.add('hidden');
      el.remove();
    }, 2800);
  }

  function setBusy(isBusy, label) {
    state.busy = Boolean(isBusy);
    state.busyText = label || 'Выполняется…';
    ['sideBusyPill', 'topBusyPill', 'flipBusyPill'].forEach((id) => {
      const el = $(id);
      if (el) el.classList.toggle('active', state.busy);
    });
    ['sideBusyText', 'topBusyText', 'flipBusyText'].forEach((id) => {
      const el = $(id);
      if (el) el.textContent = state.busyText;
    });
    const busyLockIds = [
      'heroBypass', 'heroTelegram', 'btnDashApply', 'btnDashCheck',
      'btnStratApply', 'btnCheckStrategies', 'btnTgPrimary',
      'btnDiagRun', 'btnUpdInstallCore', 'btnUpdRollback', 'btnMiniBypass', 'btnMiniTg'
    ];
    busyLockIds.forEach((id) => {
      const el = $(id);
      if (el) el.disabled = state.busy || ((id === 'heroBypass' || id === 'btnMiniBypass') && state.externalInstall);
    });
  }

  function copyText(text, okMsg) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text)
        .then(() => showToast(okMsg || 'Скопировано'))
        .catch(() => fallbackCopy(text, okMsg));
    } else {
      fallbackCopy(text, okMsg);
    }
  }

  function fallbackCopy(text, okMsg) {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.className = 'hidden';
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); } catch (e) {}
    ta.remove();
    showToast(okMsg || 'Скопировано');
  }

  function openModal(title, html, wide) {
    $('modalTitle').textContent = title;
    $('modalBody').innerHTML = html;
    $('modalCard').classList.toggle('wide', Boolean(wide));
    $('modalBackdrop').classList.add('open');
  }

  function closeModal() {
    $('modalBackdrop').classList.remove('open');
  }

  function openExternalLinkModal(title, description, url, nativeSection) {
    openModal(title,
      '<p class="muted mb-12">' + escapeHtml(description) + '</p>' +
      '<div class="code-well code-well-sm mb-12" id="extLinkBox"></div>' +
      '<div class="row-end">' +
        (nativeSection && hasNativeSection(nativeSection) ? '<button type="button" class="btn" id="btnExtOpenNative">Открыть в окне ZapretXmel</button>' : '') +
        '<button type="button" class="btn btn-primary" id="btnExtCopyUrl">Скопировать ссылку</button>' +
      '</div>'
    );
    $('extLinkBox').textContent = url;
    $('btnExtCopyUrl').addEventListener('click', () => {
      copyText(url, 'Ссылка скопирована');
      closeModal();
    });
    const nat = $('btnExtOpenNative');
    if (nat) {
      nat.addEventListener('click', async () => {
        closeModal();
        await apiPost('open-native', { section: nativeSection });
      });
    }
  }

  /* ========================================================================
     6. THEME ENGINE (4 SUBTHEMES x DARK/LIGHT/SYSTEM)
     ======================================================================== */
  function resolveMode(pref) {
    if (pref === 'system') {
      return window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
    }
    return pref === 'light' ? 'light' : 'dark';
  }

  function applyTheme(subtheme, themePref, persist) {
    state.subtheme = subtheme;
    state.themePref = themePref;
    state.mode = resolveMode(themePref);
    document.body.setAttribute('data-subtheme', state.subtheme);
    document.body.setAttribute('data-mode', state.mode);

    if (persist) {
      try {
        localStorage.setItem('zx_subtheme', state.subtheme);
        localStorage.setItem('zx_theme_pref', state.themePref);
      } catch (e) {}
    }

    const themeSel = $('themeModeSelect');
    if (themeSel) themeSel.value = state.themePref;

    document.querySelectorAll('#subthemeGrid .subtheme-card').forEach((card) => {
      card.classList.toggle('active', card.dataset.subthemeVal === state.subtheme);
    });

    const modeLabel = state.mode === 'dark' ? 'Тёмная' : 'Светлая';
    $('activeThemeBadge').textContent = SUBTHEME_NAMES[state.subtheme] + ' · ' + modeLabel;
    $('statusCardTitle').textContent = state.subtheme === 'fliptabl' ? 'СОСТОЯНИЕ · ТАБЛО' : 'СОСТОЯНИЕ';
    renderNav();
  }

  /* ========================================================================
     7. NAVIGATION & GLOBAL STATUS SYNC
     ======================================================================== */
  function renderNav() {
    const navList = $('navList');
    const compact = state.subtheme === 'fliptabl' || state.subtheme === 'shtorka';
    navList.innerHTML = NAV_ITEMS.map((item) => (
      '<button type="button" class="nav-item ' + (state.activeTab === item.id ? 'active' : '') + '" data-tab="' + item.id + '">' +
        getNavIconSvg(item.icon) +
        '<span>' + escapeHtml(compact ? item.short : item.label) + '</span>' +
      '</button>'
    )).join('') +
      '<div class="nav-more-wrap" id="navMoreWrap">' +
        '<button type="button" class="nav-more-btn" id="navMoreBtn" aria-haspopup="menu" aria-expanded="false" aria-controls="navMoreMenu">Ещё ▾</button>' +
        '<div class="nav-more-menu" id="navMoreMenu" role="menu"></div>' +
      '</div>';

    const miniSel = $('miniAllSections');
    if (miniSel && !miniSel.options.length) {
      miniSel.innerHTML = '<option value="">Перейти в раздел…</option>' +
        NAV_ITEMS.map((n) => '<option value="' + n.id + '">' + escapeHtml(n.label) + '</option>').join('');
    }
    bindNothingPriorityNav();
    layoutNothingPriorityNav();
  }

  function bindNothingPriorityNav() {
    const navList = $('navList');
    const moreBtn = $('navMoreBtn');
    const moreMenu = $('navMoreMenu');
    if (moreBtn && moreMenu) {
      moreBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        const willOpen = !moreMenu.classList.contains('open');
        moreMenu.classList.toggle('open', willOpen);
        moreBtn.setAttribute('aria-expanded', String(willOpen));
      });
      moreMenu.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') {
          moreMenu.classList.remove('open');
          moreBtn.setAttribute('aria-expanded', 'false');
          moreBtn.focus();
        }
      });
    }
    if (navList && !navList.dataset.roBound) {
      navList.dataset.roBound = '1';
      if (typeof ResizeObserver !== 'undefined') new ResizeObserver(layoutNothingPriorityNav).observe(navList);
      window.addEventListener('resize', layoutNothingPriorityNav);
      document.addEventListener('click', (e) => {
        const w = $('navMoreWrap');
        const m = $('navMoreMenu');
        const b = $('navMoreBtn');
        if (m && m.classList.contains('open') && w && !w.contains(e.target)) {
          m.classList.remove('open');
          if (b) b.setAttribute('aria-expanded', 'false');
        }
      });
    }
  }

  function layoutNothingPriorityNav() {
    const navList = $('navList');
    const moreWrap = $('navMoreWrap');
    const moreBtn = $('navMoreBtn');
    const moreMenu = $('navMoreMenu');
    if (!navList || !moreWrap || !moreBtn || !moreMenu) return;

    const buttons = Array.from(navList.querySelectorAll('.nav-item[data-tab]'));
    const isRow = getComputedStyle(navList).flexDirection === 'row';
    if (!isRow) {
      buttons.forEach((b) => b.classList.remove('nav-hidden'));
      moreWrap.classList.remove('visible');
      navList.classList.remove('narrow-mode');
      moreMenu.classList.remove('open');
      return;
    }

    const isNarrow = window.innerWidth <= 480;
    navList.classList.toggle('narrow-mode', isNarrow);
    const activeItem = NAV_ITEMS.find((n) => n.id === state.activeTab) || NAV_ITEMS[0];

    const fillMore = (items, narrowMode) => {
      moreMenu.textContent = '';
      let activeInside = false;
      items.forEach((b) => {
        const tabId = b.dataset.tab;
        const isAct = tabId === state.activeTab;
        if (isAct) activeInside = true;
        const mBtn = document.createElement('button');
        mBtn.type = 'button';
        mBtn.className = 'nav-more-item' + (isAct ? ' active' : '');
        mBtn.setAttribute('role', 'menuitem');
        mBtn.textContent = (NAV_ITEMS.find((n) => n.id === tabId) || {}).label || b.textContent.trim();
        mBtn.addEventListener('click', () => {
          moreMenu.classList.remove('open');
          moreBtn.setAttribute('aria-expanded', 'false');
          switchTab(tabId);
        });
        moreMenu.appendChild(mBtn);
      });
      moreBtn.textContent = narrowMode
        ? `☰ ${activeItem.label} ▾`
        : (activeInside ? `${activeItem.short} ▾` : 'Ещё ▾');
      moreBtn.classList.toggle('active', !narrowMode && activeInside);
    };

    if (isNarrow) {
      buttons.forEach((b) => b.classList.add('nav-hidden'));
      moreWrap.classList.add('visible');
      fillMore(buttons, true);
      return;
    }

    buttons.forEach((b) => b.classList.remove('nav-hidden'));
    moreWrap.classList.remove('visible');
    const availW = navList.clientWidth - 16;
    if (availW <= 0) return;

    const totalW = buttons.reduce((s, b) => s + b.offsetWidth + 6, 0);
    if (totalW <= availW) {
      fillMore([], false);
      return;
    }

    moreWrap.classList.add('visible');
    const moreW = Math.max(moreWrap.offsetWidth || 84, 84) + 8;
    const hidden = [];
    let usedW = 0;
    buttons.forEach((b) => {
      const w = b.offsetWidth + 6;
      if (usedW + w + moreW <= availW) {
        usedW += w;
      } else {
        b.classList.add('nav-hidden');
        hidden.push(b);
      }
    });
    if (!hidden.length) moreWrap.classList.remove('visible');
    fillMore(hidden, false);
  }

  function switchTab(tabId) {
    state.activeTab = tabId;
    const item = NAV_ITEMS.find((n) => n.id === tabId) || NAV_ITEMS[0];
    $('pageTitle').textContent = item.title;
    $('pageSubtitle').textContent = item.subtitle;

    document.querySelectorAll('.view-section').forEach((sec) => {
      sec.classList.toggle('active', sec.id === 'view-' + tabId);
    });
    renderNav();

    if (tabId === 'logs') refreshLogsFromApi();
    if (tabId === 'strategies') {
      renderStrategies();
      if (api.active && state.viewingStrategy) loadStrategyDetailsFromApi(state.viewingStrategy);
    }
    if (tabId === 'lists') {
      if (api.active) loadListFromApi(state.activeListKey);
      else renderLists();
    }
    if (tabId === 'profiles') {
      if (api.active) refreshProfilesFromApi();
      else renderProfiles();
    }
    if (tabId === 'telegram' && api.active) refreshProxySettingsFromApi();
    if (tabId === 'updates' && api.active) refreshMaintenanceFromApi();
    if (tabId === 'settings' && api.active) refreshSettingsFromApi();
  }

  function syncAllStatusUI() {
    const bypassOn = state.bypassOn && !state.bypassPausedByVpn;
    const tg = state.tgState;

    // Versions
    $('brandVersion').textContent = 'версия ' + state.appVersion;
    $('shtorkaBrandVer').textContent = 'V' + state.appVersion;
    $('updAppVerLabel').textContent = state.stagedVersion
      ? (state.appVersion + ' → ' + state.stagedVersion + ' (готова)')
      : state.appVersion;
    const coreVerDisplay = state.coreVersion || (state.corePresent ? 'установлено' : 'не установлено');
    $('kvCoreVer').textContent = coreVerDisplay;
    $('flapCoreVer').textContent = coreVerDisplay;

    // Banners
    $('externalInstallBanner').classList.toggle('visible', state.externalInstall);
    const showUpd = state.updateAvailable && !state.updateBannerDismissed;
    $('updateBanner').classList.toggle('visible', showUpd);
    $('btnMiniHasUpdates').classList.toggle('hidden', !state.updateAvailable);

    // Hero Bypass
    const heroBypass = $('heroBypass');
    heroBypass.disabled = state.busy || state.externalInstall;
    heroBypass.classList.toggle('is-on', bypassOn);
    heroBypass.classList.toggle('is-paused', state.bypassPausedByVpn);

    if (state.externalInstall) {
      $('heroBypassDot').className = 'status-dot err';
      $('heroBypassState').textContent = 'НЕДОСТУПЕН';
      $('shutterBypassLabel').textContent = 'БЛОК';
      $('heroBypassSub').textContent = 'обнаружен сторонний zapret';
    } else if (!state.corePresent) {
      $('heroBypassDot').className = 'status-dot warn';
      $('heroBypassState').textContent = 'НЕТ ЯДРА';
      $('shutterBypassLabel').textContent = 'НЕТ';
      $('heroBypassSub').textContent = 'установите ядро в разделе «Обновления»';
    } else if (state.bypassPausedByVpn) {
      $('heroBypassDot').className = 'status-dot warn';
      $('heroBypassState').textContent = 'НА ПАУЗЕ (VPN)';
      $('shutterBypassLabel').textContent = 'VPN';
      $('heroBypassSub').textContent = 'обход приостановлен на время VPN';
    } else if (bypassOn) {
      $('heroBypassDot').className = 'status-dot on';
      $('heroBypassState').textContent = 'АКТИВЕН';
      $('shutterBypassLabel').textContent = 'ВКЛ';
      $('heroBypassSub').textContent = 'активна «' + (state.activeStrategy || state.selectedStrategy) + '»';
    } else {
      $('heroBypassDot').className = 'status-dot';
      $('heroBypassState').textContent = 'ВЫКЛЮЧЕН';
      $('shutterBypassLabel').textContent = 'ВЫКЛ';
      $('heroBypassSub').textContent = state.selectedStrategy ? ('выбрана «' + state.selectedStrategy + '»') : 'стратегия не выбрана';
    }

    // Hero Telegram
    const heroTg = $('heroTelegram');
    heroTg.disabled = state.busy;
    heroTg.classList.toggle('is-on', tg === 'running');
    $('heroTgDot').className = 'status-dot' + (tg === 'running' ? ' on' : tg === 'stopped' ? ' warn' : '');
    const tgRunningLabel = state.proxyConnected ? 'клиент подключён' : (state.proxyStuck ? 'нет трафика' : 'ожидает клиента');
    const tgMap = {
      not_installed: ['НЕ УСТАНОВЛЕН', 'нажмите, чтобы установить', 'НЕТ', 'не установлен'],
      stopped: ['ОСТАНОВЛЕН', 'нажмите, чтобы запустить', 'ВЫКЛ', 'остановлен'],
      running: ['РАБОТАЕТ', '127.0.0.1:' + ($('tgPort').value || '1443') + ' · ' + tgRunningLabel, 'ВКЛ', 'работает']
    };
    const [tgUpper, tgSub, tgShut, tgLower] = tgMap[tg] || tgMap.not_installed;
    $('heroTgState').textContent = tgUpper;
    $('heroTgSub').textContent = tgSub;
    $('shutterTgLabel').textContent = tgShut;

    // Status Card
    const svcText = state.serviceState || (bypassOn ? (state.runMode === 'service' ? 'работает' : 'процесс') : 'остановлена');
    const winwsCount = String(api.active ? state.winwsCount : (bypassOn ? 1 : 0));
    const stratCountStr = String(api.active && state.strategyCount != null ? state.strategyCount : state.strategies.length);

    $('chipService').textContent = 'служба: ' + svcText;
    $('chipService').className = 'chip' + (bypassOn ? ' ok' : '');
    $('chipWinws').textContent = 'winws: ' + winwsCount;
    $('chipWinws').className = 'chip' + (Number(winwsCount) > 0 ? ' ok' : '');

    $('shtorkaServiceVal').textContent = svcText;
    $('shtorkaServiceVal').className = 'val' + (bypassOn ? ' ok' : '');
    $('shtorkaWinwsVal').textContent = winwsCount;
    $('shtorkaWinwsVal').className = 'val' + (Number(winwsCount) > 0 ? ' ok' : '');

    $('flapStratCount').textContent = stratCountStr;
    $('flapWinwsCount').textContent = winwsCount;
    $('kvStratCount').textContent = stratCountStr;
    $('kvRunMode').textContent = state.runMode === 'service' ? 'служба Windows' : 'обычный процесс';

    $('kvTgStatus').textContent = tg === 'running' ? ('работает (' + tgRunningLabel + ')') : tgLower;
    $('kvTgStatus').className = 'kv-val ' + (tg === 'running' ? (state.proxyStuck ? 'warn' : 'ok') : 'muted');

    $('kvNetwork').textContent = state.networkLabel || 'нет данных';
    $('kvNetwork').className = 'kv-val ' + (state.networkQuality === 'bad' ? 'err' : state.networkQuality === 'degraded' ? 'warn' : 'ok');

    const activeProfs = api.active
      ? state.activeProfilesList
      : state.profiles.filter((p) => p.active).map((p) => p.name);
    $('kvActiveProfiles').textContent = activeProfs.length ? activeProfs.join(', ') : 'нет';
    $('kvActiveProfiles').className = 'kv-val ' + (activeProfs.length ? 'ok' : 'muted');

    if (state.bypassPausedByVpn) {
      $('kvVpnStatus').textContent = 'обход на паузе (' + (state.vpnDetected || state.vpnCurrentLabel || 'VPN') + ')';
      $('kvVpnStatus').className = 'kv-val warn';
    } else if (state.vpnDetected) {
      $('kvVpnStatus').textContent = state.vpnDetected;
      $('kvVpnStatus').className = 'kv-val';
    } else {
      $('kvVpnStatus').textContent = 'не обнаружен';
      $('kvVpnStatus').className = 'kv-val muted';
    }

    // v1.1.2 AI DNS & YouTube WS
    const aiBtn = $('btnAiDnsToggle');
    const aiStatusEl = $('kvAiDnsStatus');
    const aiDetailEl = $('kvAiDnsDetail');
    if (aiBtn) {
      const canAi = !api.active || hasCap('get', 'ai-dns');
      aiBtn.classList.toggle('hidden', !canAi);
      aiBtn.classList.toggle('btn-primary', Boolean(state.aiDns.readable && state.aiDns.enabled));
      aiBtn.disabled = state.busy;
      aiBtn.textContent = !state.aiDns.readable
        ? 'AI DNS: нет прав'
        : (state.aiDns.enabled ? 'AI DNS: ВКЛ' : 'AI DNS: ВЫКЛ');
      aiBtn.title = state.aiDns.readable
        ? 'Управление записями AI DNS в системном hosts'
        : 'hosts недоступен — нужны права администратора';
    }
    if (aiStatusEl) {
      if (!state.aiDns.readable) {
        aiStatusEl.textContent = 'hosts недоступен (нужны права администратора)';
        aiStatusEl.className = 'kv-val warn';
      } else if (state.aiDns.enabled) {
        aiStatusEl.textContent = 'включён';
        aiStatusEl.className = 'kv-val ok';
      } else {
        aiStatusEl.textContent = 'выключен';
        aiStatusEl.className = 'kv-val muted';
      }
    }
    if (aiDetailEl) {
      const reached = Array.isArray(state.aiDns.reached) ? state.aiDns.reached : [];
      if (state.aiDns.entries > 0 || reached.length) {
        const parts = [];
        if (state.aiDns.entries > 0) parts.push('записей: ' + state.aiDns.entries);
        if (reached.length) parts.push('HTTPS OK: ' + reached.join(', '));
        aiDetailEl.textContent = parts.join(' · ');
        aiDetailEl.classList.remove('hidden');
      } else {
        aiDetailEl.classList.add('hidden');
      }
    }

    const ytWrap = $('ytWsWrap');
    const ytSeg = $('ytWsSeg');
    if (ytWrap && ytSeg) {
      const modes = Array.isArray(state.youtubeWs.modes) ? state.youtubeWs.modes : [];
      const showYt = modes.length > 0 && (!api.active || hasCap('get', 'youtube-ws'));
      ytWrap.classList.toggle('hidden', !showYt);
      if (showYt) {
        ytSeg.innerHTML = '';
        modes.forEach((m) => {
          const b = document.createElement('button');
          b.type = 'button';
          b.className = 'seg-tab' + (state.youtubeWs.mode === m ? ' active' : '');
          b.textContent = m;
          b.disabled = state.busy;
          b.addEventListener('click', () => setYoutubeWsMode(m));
          ytSeg.appendChild(b);
        });
      }
    }

    // Sidebar & Bottom Status
    ['sideBypassDot', 'cardBypassDot'].forEach((id) => {
      $(id).className = 'status-dot' + (bypassOn ? ' on' : state.bypassPausedByVpn ? ' warn' : '');
    });
    ['sideBypassText', 'cardBypassText'].forEach((id) => {
      $(id).textContent = state.bypassPausedByVpn
        ? 'обход на паузе (VPN)'
        : (bypassOn ? 'обход активен: ' + (state.activeStrategy || state.selectedStrategy) : 'обход выключен');
    });
    ['sideTgDot', 'cardTgDot'].forEach((id) => {
      $(id).className = 'status-dot' + (tg === 'running' ? ' on' : '');
    });
    ['sideTgText', 'cardTgText'].forEach((id) => {
      $(id).textContent = 'прокси Telegram ' + tgLower;
    });

    // Quick Actions Hint & CTA
    const hint = $('dashStrategyHint');
    const btnApply = $('btnDashApply');
    if (state.externalInstall) {
      hint.textContent = 'Запуск обхода заблокирован из-за стороннего zapret.';
      hint.className = 'strategy-hint';
      btnApply.disabled = true;
    } else if (!state.corePresent) {
      hint.textContent = 'Ядро не установлено — перейдите в «Обновления» для установки.';
      hint.className = 'strategy-hint';
      btnApply.disabled = true;
    } else if (state.bypassPausedByVpn) {
      hint.textContent = 'Обход на паузе из-за VPN. Нажмите, чтобы снять паузу и остановить.';
      hint.className = 'strategy-hint';
      btnApply.textContent = 'Остановить обход';
      btnApply.disabled = state.busy;
    } else if (!bypassOn) {
      hint.textContent = state.selectedStrategy ? ('«' + state.selectedStrategy + '» выбрана, но не включена.') : 'Выберите стратегию из списка выше.';
      hint.className = 'strategy-hint';
      btnApply.textContent = 'Применить и включить';
      btnApply.disabled = state.busy || !state.selectedStrategy;
    } else if (state.activeStrategy && state.selectedStrategy && state.activeStrategy !== state.selectedStrategy) {
      hint.textContent = 'Выбрана «' + state.selectedStrategy + '» — нажмите, чтобы переключить.';
      hint.className = 'strategy-hint';
      btnApply.textContent = 'Применить и включить';
      btnApply.disabled = state.busy;
    } else {
      hint.textContent = '«' + (state.activeStrategy || state.selectedStrategy) + '» активна и перехватывает трафик.';
      hint.className = 'strategy-hint ok';
      btnApply.textContent = 'Остановить обход';
      btnApply.disabled = state.busy;
    }

    // Telegram Screen Sync
    $('tgBadgeState').textContent = 'прокси: ' + tgLower;
    $('tgBadgeState').className = 'chip' + (tg === 'running' ? ' ok' : '');
    $('tgDetailState').textContent = tg === 'running' ? ('работает · ' + tgRunningLabel) : tgLower;
    $('tgDetailState').className = 'kv-val' + (tg === 'running' ? ' ok' : '');
    $('tgDetailAddr').textContent = '127.0.0.1:' + ($('tgPort').value || '1443');
    $('btnTgPrimary').textContent = tg === 'not_installed' ? 'Установить' : tg === 'stopped' ? 'Запустить' : 'Остановить';
    $('btnTgPrimary').disabled = state.busy;
    $('btnTgReinstall').disabled = state.busy || tg === 'not_installed';
    $('btnTgOpenLink').disabled = tg !== 'running';
    $('btnTgCopyLink').disabled = api.active || tg !== 'running';
    if (api.active) {
      $('btnTgCopyLink').title = 'Секретный ключ скрыт от оболочек — используйте «Открыть в Telegram»';
    }
    $('btnTgNewKey').disabled = tg === 'not_installed';

    // Mini Window Sync
    $('btnMiniBypass').textContent = state.bypassPausedByVpn
      ? 'Обход: пауза (VPN)'
      : (bypassOn ? 'Обход блокировок: активен' : 'Обход блокировок: выкл');
    $('btnMiniBypass').disabled = state.busy || state.externalInstall;
    $('btnMiniTg').textContent = 'Telegram: ' + tgLower;
    $('btnMiniTg').disabled = state.busy;
  }

  function populateStrategySelects() {
    const html = state.strategies.length
      ? state.strategies.map((s) => (
          '<option value="' + escapeHtml(s.name) + '">' + (s.fav ? '★ ' : '') + escapeHtml(s.name) + '</option>'
        )).join('')
      : '<option value="">Нет доступных стратегий</option>';
    ['dashStrategySelect', 'miniStrategySelect'].forEach((id) => {
      const sel = $(id);
      sel.innerHTML = html;
      if (state.selectedStrategy && state.strategies.some((s) => s.name === state.selectedStrategy)) {
        sel.value = state.selectedStrategy;
      }
    });
  }

  function triggerFlipAnim(el) {
    if (state.subtheme !== 'fliptabl' || !state.animations) return;
    el.classList.remove('flipping');
    void el.offsetWidth;
    el.classList.add('flipping');
  }

  async function toggleBypass(forceOn) {
    if (state.externalInstall || state.busy) return;
    const isCurrentlyOn = state.bypassOn || state.bypassPausedByVpn;
    const targetOn = forceOn === true ? true : forceOn === false ? false : !isCurrentlyOn;
    triggerFlipAnim($('heroBypass'));

    if (api.active) {
      setBusy(true, targetOn ? 'Включаю обход…' : 'Останавливаю обход…');
      try {
        if (targetOn) {
          if (state.selectedStrategy && hasCap('post', 'apply-strategy')) {
            await apiPost('apply-strategy', { name: state.selectedStrategy });
          } else {
            if (state.selectedStrategy) {
              await apiPost('select-strategy', { name: state.selectedStrategy });
            }
            await apiPost('set-bypass', { enabled: true });
          }
        } else {
          await apiPost('set-bypass', { enabled: false });
        }
        await refreshStateFromApi();
        await refreshOverviewFromApi();
      } finally {
        setBusy(false);
      }
      return;
    }

    state.bypassOn = targetOn;
    if (targetOn) {
      state.activeStrategy = state.selectedStrategy;
      state.bypassPausedByVpn = state.vpnPauseEnabled && Boolean(state.vpnDetected);
      addLog('app', 'Обход включён со стратегией «' + state.activeStrategy + '» (' + state.runMode + ').');
      addLog('engine', 'winws.exe started --wf-tcp=80,443 --wf-udp=443 (' + state.activeStrategy + ')');
      showToast('Обход включён: ' + state.activeStrategy);
    } else {
      state.bypassPausedByVpn = false;
      addLog('app', 'Обход блокировок остановлен.');
      addLog('engine', 'winws.exe stopped cleanly (code 0).');
      showToast('Обход выключен');
    }
    syncAllStatusUI();
    if (state.activeTab === 'strategies') renderStrategies();
  }

  async function cycleTelegram() {
    if (state.busy) return;
    triggerFlipAnim($('heroTelegram'));

    if (api.active) {
      const enable = state.tgState !== 'running';
      setBusy(true, state.tgState === 'not_installed' ? 'Установка прокси…' : (enable ? 'Запуск прокси…' : 'Остановка прокси…'));
      try {
        if (state.tgState === 'not_installed') {
          if (hasCap('post', 'start-update')) {
            const res = await apiPost('start-update', { component: 'proxy' }, undefined, { label: 'Установка Telegram-прокси…' });
            if (res && res.state === 'done') showToast('Прокси для Telegram установлен');
          } else {
            await apiPost('install-component', { component: 'proxy' });
          }
        } else {
          await apiPost('set-proxy', { enabled: enable });
        }
        await refreshStateFromApi();
        await refreshOverviewFromApi();
      } finally {
        setBusy(false);
      }
      return;
    }

    if (state.tgState === 'not_installed') {
      setBusy(true, 'Установка прокси…');
      addLog('proxy', 'Скачивание tg-ws-proxy из релиза Flowseal (SHA256 OK)…');
      setTimeout(() => {
        state.tgState = 'running';
        setBusy(false);
        addLog('proxy', 'tg-ws-proxy запущен на 127.0.0.1:' + ($('tgPort').value || '1443') + ' (secret: [скрыт]).');
        showToast('Прокси для Telegram установлен и запущен');
        syncAllStatusUI();
      }, 450);
    } else if (state.tgState === 'running') {
      state.tgState = 'stopped';
      addLog('proxy', 'tg-ws-proxy остановлен пользователем.');
      showToast('Прокси для Telegram остановлен');
      syncAllStatusUI();
    } else {
      state.tgState = 'running';
      addLog('proxy', 'tg-ws-proxy запущен.');
      showToast('Прокси для Telegram запущен');
      syncAllStatusUI();
    }
  }

  /* ========================================================================
     8. STRATEGIES SCREEN
     ======================================================================== */
  function formatSectionsAsRules(sections) {
    if (!Array.isArray(sections) || !sections.length) {
      return ['Секции обхода не обнаружены.'];
    }
    return sections.map((sec, idx) => {
      const protos = Array.isArray(sec.protocols)
        ? sec.protocols.map((p) => Array.isArray(p) ? (p[0] + ' ' + p[1]) : String(p)).join(', ')
        : '';
      const methods = Array.isArray(sec.methods) && sec.methods.length ? ('обход: ' + sec.methods.join(', ')) : '';
      const lists = Array.isArray(sec.lists) && sec.lists.length ? ('списки: ' + sec.lists.join(', ')) : '';
      const parts = [protos || 'весь трафик', methods, lists].filter(Boolean);
      return (idx + 1) + '. ' + parts.join(' · ');
    });
  }

  async function loadStrategyDetailsFromApi(name) {
    if (!api.active || !name || !hasCap('post', 'strategy-details')) return;
    const det = await apiPost('strategy-details', { name }, undefined, { silent: true });
    const target = state.strategies.find((s) => s.name === name);
    if (!det || !target) return;

    target.fav = Boolean(det.favorite);
    const secs = Array.isArray(det.sections) ? det.sections : [];
    target.sections = secs.length;
    target.args = secs.reduce((sum, sec) => sum + (Array.isArray(sec.methods) ? sec.methods.length : 0), 0);
    target.rules = formatSectionsAsRules(secs);
    target.failureWindow = Array.isArray(det.failureWindow) ? det.failureWindow : null;
    let stab = det.stability || 'нет замеров';
    if (target.failureWindow && target.failureWindow.length === 2) {
      const h1 = String(target.failureWindow[0]).padStart(2, '0') + ':00';
      const h2 = String(target.failureWindow[1]).padStart(2, '0') + ':00';
      stab += ' (сбои ' + h1 + '–' + h2 + ')';
    }
    target.stability = stab;
    target.scores = Array.isArray(det.serviceRates) ? det.serviceRates : [];
    target._loadedDetails = true;

    populateStrategySelects();
    renderStrategies();
  }

  function renderStrategies() {
    const lb = $('strategyListbox');
    const q = state.strategyFilter.trim().toLowerCase();
    const filtered = q ? state.strategies.filter((s) => s.name.toLowerCase().includes(q)) : state.strategies;
    $('stratTotalLabel').textContent = filtered.length + ' из ' + state.strategies.length + ' шт.';

    if (!filtered.length) {
      lb.innerHTML = '<div class="muted table-empty-cell">Стратегии не найдены.</div>';
      return;
    }

    lb.innerHTML = filtered.map((s) => {
      const isViewing = s.name === state.viewingStrategy;
      const badges = [];
      if (s.fav) badges.push('★');
      if (state.bypassOn && s.name === state.activeStrategy) badges.push('● активна');
      else if (s.name === state.selectedStrategy) badges.push('○ выбрана');
      if (s.health === 'ok') badges.push('✓');
      if (s.health === 'error') badges.push('✕');
      return (
        '<button type="button" class="list-row ' + (isViewing ? 'selected' : '') + '" data-sname="' + escapeHtml(s.name) + '">' +
          '<span>' + escapeHtml(s.name) + '</span>' +
          '<span class="list-badge">' + escapeHtml(badges.join(' ')) + '</span>' +
        '</button>'
      );
    }).join('');

    const cur = state.strategies.find((s) => s.name === state.viewingStrategy) || filtered[0];
    if (!cur) return;
    state.viewingStrategy = cur.name;

    $('stratDetailName').textContent = cur.name;
    $('stratDetailSections').textContent = String(cur.sections);
    $('stratDetailArgsLabel').textContent = api.active ? 'Методов обхода' : 'Аргументов winws';
    $('stratDetailArgs').textContent = String(cur.args);
    $('stratDetailStability').textContent = cur.stability || 'нет замеров';

    const chip = $('stratRunHealthChip');
    if (cur.health === 'ok') { chip.textContent = 'запускается'; chip.className = 'chip ok'; }
    else if (cur.health === 'error') { chip.textContent = 'ошибка запуска'; chip.className = 'chip err'; }
    else { chip.textContent = 'не проверялась'; chip.className = 'chip'; }

    const scoresBox = $('stratServiceScores');
    if (Array.isArray(cur.scores) && cur.scores.length) {
      scoresBox.innerHTML = cur.scores.map((r) => (
        '<span class="chip ' + (r.percent >= 70 ? 'ok' : 'warn') + '">' + escapeHtml(r.service + ': ' + r.percent + '%') + '</span>'
      )).join('');
    } else {
      scoresBox.innerHTML = '';
    }

    $('stratDetailRules').textContent = (cur.rules || []).join('\n');
    $('btnStratFav').textContent = cur.fav ? 'Убрать из избранного' : 'В избранное';
  }

  /* ========================================================================
     9. AUTOPICK SCREEN
     ======================================================================== */
  function renderAutopickTargets() {
    const box = $('autopickTargets');
    const dpiOn = state.autopickTargets.some((t) => t.id === 'dpi' && t.on);
    box.innerHTML = state.autopickTargets.map((t) => (
      '<button type="button" class="toggle-pill ' + (t.on ? 'active' : '') + '" data-tid="' + escapeHtml(t.id) + '" ' +
      (t.id !== 'dpi' && dpiOn ? 'disabled ' : '') + '>' +
        escapeHtml(t.label) + (t.checks ? ' · ' + t.checks : '') +
      '</button>'
    )).join('');

    if (dpiOn) {
      $('autopickSummary').textContent = 'Режим: Проверка DPI (до 36 хостов).';
    } else {
      const active = state.autopickTargets.filter((t) => t.id !== 'dpi' && t.on);
      const totalChecks = active.reduce((sum, t) => sum + (t.checks || 1), 0);
      $('autopickSummary').textContent =
        'Выбрано сервисов: ' + active.length + ', проверок на стратегию: ' + totalChecks + '.';
    }
    $('chkAutopickStopEarly').disabled = dpiOn;
    const adWrap = $('autopickAdaptiveWrap');
    const adChk = $('chkAutopickAdaptive');
    const showAdaptive = !dpiOn && (!api.active || hasExt('adaptive-autopick'));
    if (adWrap && adChk) {
      adWrap.classList.toggle('hidden', !showAdaptive);
      adChk.checked = Boolean(state.autopickAdaptive);
      adChk.disabled = state.autopickRunning || dpiOn;
    }
  }

  function renderAutopickReport(report) {
    const tbody = $('autopickTableBody');
    if (!report || !Array.isArray(report.scores) || !report.scores.length) {
      return;
    }
    state.autopickBest = report.best || null;
    tbody.innerHTML = '';
    report.scores.forEach((sc) => {
      const isWinner = report.best && sc.name === report.best && !sc.baseline;
      const tr = document.createElement('tr');
      if (isWinner) tr.className = 'winner';

      const tdName = document.createElement('td');
      tdName.className = 'mono';
      const nameDiv = document.createElement('div');
      nameDiv.textContent = sc.name;
      tdName.appendChild(nameDiv);

      const http3List = Array.isArray(sc.http3) ? sc.http3 : [];
      if (http3List.length && (!api.active || hasExt('autopick-http3'))) {
        const okCnt = http3List.filter((h) => h && h.ok).length;
        const box = document.createElement('div');
        box.className = 'http3-box';
        const toggleBtn = document.createElement('button');
        toggleBtn.type = 'button';
        toggleBtn.className = 'http3-toggle';
        toggleBtn.textContent = `HTTP/3: ${okCnt}/${http3List.length} ▾`;
        const note = document.createElement('span');
        note.className = 'http3-note';
        note.textContent = 'не влияет на выбор победителя';
        const list = document.createElement('div');
        list.className = 'http3-list hidden';
        http3List.forEach((h) => {
          const row = document.createElement('div');
          row.className = 'http3-row';
          const left = document.createElement('span');
          left.textContent = `${h.ok ? '✓' : '✕'} ${h.service || h.target || 'HTTP/3'}${h.detail || h.reason ? ` (${h.detail || h.reason})` : ''}`;
          const right = document.createElement('span');
          right.className = 'mono';
          right.textContent = typeof h.elapsedMs === 'number' ? `${Math.round(h.elapsedMs)} мс` : '';
          row.appendChild(left);
          row.appendChild(right);
          list.appendChild(row);
        });
        toggleBtn.addEventListener('click', () => list.classList.toggle('hidden'));
        box.appendChild(toggleBtn);
        box.appendChild(note);
        box.appendChild(list);
        tdName.appendChild(box);
      }

      const tdSvc = document.createElement('td');
      tdSvc.textContent = sc.baseline ? 'база' : (sc.started ? 'проверен' : 'не запустилась');
      const tdOk = document.createElement('td');
      tdOk.className = 'cell-ok';
      tdOk.textContent = String(sc.ok ?? 0);
      const tdErr = document.createElement('td');
      tdErr.className = sc.error ? 'cell-err' : 'cell-muted';
      tdErr.textContent = String(sc.error ?? 0);
      const tdBlk = document.createElement('td');
      tdBlk.textContent = sc.blocked || '—';
      const tdTime = document.createElement('td');
      tdTime.className = 'mono';
      tdTime.textContent = sc.medianMs ? (Math.round(sc.medianMs) + ' мс') : '—';

      tr.append(tdName, tdSvc, tdOk, tdErr, tdBlk, tdTime);
      tbody.appendChild(tr);
    });
  }

  async function startAutopick(isResume) {
    const dpiSelected = state.autopickTargets.some((t) => t.id === 'dpi' && t.on);
    const activeSvcs = state.autopickTargets.filter((t) => t.id !== 'dpi' && t.on);
    if (!dpiSelected && !activeSvcs.length) {
      showToast('Выберите хотя бы один сервис или «Проверка DPI»');
      return;
    }

    if (api.active) {
      const allDefaultSvcsOn = state.autopickTargets.filter((t) => t.id !== 'dpi').every((t) => t.on);
      const payload = dpiSelected
        ? { mode: 'dpi' }
        : (allDefaultSvcsOn ? { mode: 'services' } : { mode: 'services', services: activeSvcs.map((t) => t.id) });
      if (!dpiSelected && hasExt('adaptive-autopick') && state.autopickAdaptive) {
        payload.adaptive = true;
      }

      setBusy(true, 'Подготовка подбора…');
      const startRes = await apiPost('start-autopick', payload);
      if (!startRes || startRes.conflict) {
        setBusy(false);
        return;
      }

      state.autopickRunning = true;
      state.autopickBest = null;
      $('btnAutopickStart').textContent = 'Остановить';
      $('btnAutopickResume').classList.add('hidden');
      $('btnAutopickApplyBest').disabled = true;
      $('btnAutopickMerge').disabled = true;
      $('autopickProgressWrap').classList.remove('hidden');
      $('autopickTimeRow').classList.remove('hidden');
      $('autopickVerdictBox').classList.remove('visible');
      $('autopickTableBody').innerHTML = '<tr><td colspan="6" class="muted table-empty-cell">Идёт замер стратегий…</td></tr>';

      let elapsed = 0;
      state.autopickElapsedTimer = setInterval(() => {
        elapsed++;
        $('autopickTimeLabel').textContent = 'Прошло ' + elapsed + ' с';
      }, 1000);

      try {
        while (api.active && state.autopickRunning) {
          const st = await apiGet('autopick', false, { silent: true });
          if (!st) break;
          $('autopickStatus').textContent = st.progress || (st.preparing ? 'Подготовка подбора…' : 'Выполняется подбор…');
          $('autopickStepLabel').textContent = st.preparing ? 'Подготовка…' : (st.running ? 'Перебор стратегий…' : 'Завершено');
          if (st.report) {
            renderAutopickReport(st.report);
            const count = Array.isArray(st.report.scores) ? st.report.scores.length : 0;
            const total = Math.max(count, state.strategies.length + 1);
            $('autopickProgress').style.width = Math.min(100, Math.max(8, Math.round((count / total) * 100))) + '%';
          }
          if (!st.running && !st.preparing) {
            state.autopickRunning = false;
            $('btnAutopickStart').textContent = 'Запустить подбор';
            $('btnAutopickApplyBest').disabled = !state.autopickBest;
            $('btnAutopickMerge').disabled = !state.autopickBest;
            if (st.report && st.report.cancelled) {
              $('autopickStatus').textContent = 'Подбор остановлен';
            } else {
              $('autopickProgress').style.width = '100%';
              $('autopickStatus').textContent = 'Готово · лучшая: ' + (state.autopickBest || 'не найдена');
              if (state.autopickBest) {
                $('autopickVerdictText').textContent = 'Вердикт: лучшая стратегия — «' + state.autopickBest + '».';
                $('autopickVerdictBox').classList.add('visible');
                $('btnAutopickAddMissing').classList.add('hidden');
                showToast('Найдена лучшая стратегия: ' + state.autopickBest);
              }
            }
            break;
          }
          await sleep(750);
        }
      } finally {
        if (state.autopickElapsedTimer) clearInterval(state.autopickElapsedTimer);
        state.autopickElapsedTimer = null;
        state.autopickRunning = false;
        $('btnAutopickStart').textContent = 'Запустить подбор';
        setBusy(false);
        await refreshStateFromApi();
      }
      return;
    }

    // Demo Mode Autopick
    state.autopickRunning = true;
    state.autopickBest = null;
    state.autopickUncovered = [];
    setBusy(true, 'Подбор стратегии');
    $('btnAutopickStart').textContent = 'Остановить';
    $('btnAutopickResume').classList.add('hidden');
    $('btnAutopickApplyBest').disabled = true;
    $('btnAutopickMerge').disabled = true;
    $('autopickProgressWrap').classList.remove('hidden');
    $('autopickTimeRow').classList.remove('hidden');
    $('autopickVerdictBox').classList.remove('visible');
    $('autopickProgress').style.width = '6%';
    $('autopickStepLabel').textContent = 'Шаг: preparing (замер без обхода)';

    const tbody = $('autopickTableBody');
    if (!isResume) tbody.innerHTML = '';

    const totalChecks = dpiSelected ? 36 : activeSvcs.reduce((s, t) => s + t.checks, 0);
    const candidates = [
      { name: 'Без обхода (база)', svcs: '1/' + Math.max(1, activeSvcs.length), pass: 2, fail: Math.max(0, totalChecks - 2), block: 'TLS RST', time: '2.1 с', base: true },
      { name: 'general', svcs: Math.max(1, activeSvcs.length - 2) + '/' + Math.max(1, activeSvcs.length), pass: Math.max(3, totalChecks - 4), fail: 4, block: 'SNI drop', time: '3.4 с' },
      { name: 'general (ALT)', svcs: Math.max(1, activeSvcs.length - 1) + '/' + Math.max(1, activeSvcs.length), pass: Math.max(4, totalChecks - 2), fail: 2, block: 'частично', time: '3.1 с' },
      { name: 'general (ALT4)', svcs: Math.max(1, activeSvcs.length) + '/' + Math.max(1, activeSvcs.length), pass: totalChecks, fail: 0, block: 'нет', time: '2.8 с', winner: true },
      { name: 'general (FAKE TLS AUTO)', svcs: Math.max(1, activeSvcs.length - 1) + '/' + Math.max(1, activeSvcs.length), pass: Math.max(4, totalChecks - 1), fail: 1, block: 'нет', time: '3.5 с' }
    ];

    let idx = isResume ? 2 : 0;
    let elapsed = 0;
    addLog('app', isResume ? 'Продолжен прерванный автоподбор.' : 'Запущен автоподбор стратегии.');

    state.autopickElapsedTimer = setInterval(() => {
      elapsed++;
      const left = Math.max(1, (candidates.length - idx) * 2);
      $('autopickTimeLabel').textContent = 'Прошло ' + elapsed + ' с · осталось около ' + left + ' с';
    }, 1000);

    state.autopickTimer = setInterval(() => {
      if (idx >= candidates.length) {
        stopAutopick(true);
        return;
      }
      const row = candidates[idx];
      $('autopickStepLabel').textContent = 'Шаг: ' + (idx === 0 ? 'preparing' : 'running') + ' · ' + row.name;
      $('autopickStatus').textContent = 'Проверяю: ' + row.name + ' (' + (idx + 1) + '/' + candidates.length + ')';
      $('autopickProgress').style.width = Math.round(((idx + 1) / candidates.length) * 100) + '%';

      const tr = document.createElement('tr');
      if (row.winner) {
        tr.className = 'winner';
        state.autopickBest = row.name;
      }
      tr.innerHTML =
        '<td class="mono">' + escapeHtml(row.name) + '</td>' +
        '<td>' + escapeHtml(row.svcs) + '</td>' +
        '<td class="cell-ok">' + escapeHtml(row.pass) + '</td>' +
        '<td class="' + (row.fail ? 'cell-err' : 'cell-muted') + '">' + escapeHtml(row.fail) + '</td>' +
        '<td>' + escapeHtml(row.block) + '</td>' +
        '<td class="mono">' + escapeHtml(row.time) + '</td>';
      tbody.appendChild(tr);
      idx++;

      if (row.winner && $('chkAutopickStopEarly').checked && !dpiSelected) {
        stopAutopick(true, true);
      }
    }, 550);
  }

  async function stopAutopick(finished, autoApply) {
    if (state.autopickTimer) clearInterval(state.autopickTimer);
    if (state.autopickElapsedTimer) clearInterval(state.autopickElapsedTimer);
    state.autopickTimer = null;
    state.autopickElapsedTimer = null;
    state.autopickRunning = false;
    setBusy(false);

    $('btnAutopickStart').textContent = 'Запустить подбор';
    $('btnAutopickApplyBest').disabled = !state.autopickBest;
    $('btnAutopickMerge').disabled = !state.autopickBest;

    if (!finished) {
      if (api.active) {
        await apiPost('cancel-autopick', {});
        $('autopickStatus').textContent = 'Останавливаю подбор…';
        return;
      }
      state.autopickInterruptedAt = Date.now();
      $('btnAutopickResume').classList.remove('hidden');
      $('autopickStatus').textContent = 'Подбор остановлен (можно продолжить в течение 24 ч)';
      return;
    }

    $('autopickStatus').textContent = 'Готово · лучшая: ' + (state.autopickBest || 'не найдена');
    if (state.autopickBest) {
      state.autopickUncovered = ['twitch.tv'];
      $('autopickVerdictText').textContent =
        'Вердикт: лучшая стратегия — «' + state.autopickBest + '» (пройдены все выбранные сервисы). Часть пользовательских доменов можно добавить в свой список.';
      $('btnAutopickAddMissing').classList.remove('hidden');
      $('autopickVerdictBox').classList.add('visible');
      addLog('app', 'Подбор завершён. Лучшая стратегия: «' + state.autopickBest + '».');
      showToast('Найдена лучшая стратегия: ' + state.autopickBest);

      if (autoApply) {
        state.selectedStrategy = state.autopickBest;
        populateStrategySelects();
        toggleBypass(true);
      }
    }
  }

  /* ========================================================================
     10. LISTS SCREEN & COMMUNITY CATALOG
     ======================================================================== */
  function isValidEntry(entry, listKey) {
    const lt = state.listTypes.find((x) => x.id === listKey);
    const isIp = lt ? lt.kind === 'ip' : listKey.includes('ipset');
    if (isIp) return /^(\d{1,3}\.){3}\d{1,3}(\/\d{1,2})?$/.test(entry) || /^[0-9a-fA-F:]+(\/\d{1,3})?$/.test(entry);
    return /^(?!-)[A-Za-z0-9-]{1,63}(?<!-)(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*\.?$/.test(entry) && entry.includes('.');
  }

  async function loadListFromApi(listId) {
    if (!api.active || !hasCap('post', 'read-list')) {
      renderLists();
      return;
    }
    const res = await apiPost('read-list', { id: listId });
    if (res && Array.isArray(res.entries)) {
      state.lists[listId] = res.entries;
      state.listsInvalidCounts[listId] = res.invalidCount || 0;
      state.listsSavedBackup[listId] = [...res.entries];
    }
    renderLists();
  }

  function renderListTabs() {
    $('listFileTabs').innerHTML = state.listTypes.map((lt) => (
      '<button type="button" class="seg-tab ' + (state.activeListKey === lt.id ? 'active' : '') + '" data-list="' + escapeHtml(lt.id) + '">' +
        escapeHtml(lt.title || lt.label || lt.id) +
      '</button>'
    )).join('');
  }

  function renderLists() {
    renderListTabs();
    const arr = state.lists[state.activeListKey] || [];
    const tagsBox = $('listTagsBox');
    const ta = $('listTextarea');
    const clientInvalid = arr.filter((item) => !isValidEntry(item, state.activeListKey)).length;
    const serverInvalid = state.listsInvalidCounts[state.activeListKey] || 0;
    const invalidCount = Math.max(clientInvalid, serverInvalid);

    $('listCountLabel').textContent = 'Записей: ' + arr.length;
    const invChip = $('listInvalidChip');
    invChip.classList.toggle('hidden', invalidCount === 0);
    invChip.textContent = 'Невалидных строк: ' + invalidCount;

    const lt = state.listTypes.find((x) => x.id === state.activeListKey);
    const isIp = lt ? lt.kind === 'ip' : state.activeListKey.includes('ipset');
    $('listAddInput').placeholder = isIp
      ? 'По одной записи на строку (IP или CIDR) — Enter'
      : 'По одной записи на строку (домен) — Enter';

    if (state.listViewMode === 'tags') {
      tagsBox.classList.remove('hidden');
      ta.classList.add('hidden');
      if (!arr.length) {
        tagsBox.innerHTML = '<span class="muted">Список пуст. Добавьте запись выше и нажмите Enter.</span>';
      } else {
        tagsBox.innerHTML = arr.map((item, idx) => (
          '<span class="domain-tag ' + (isValidEntry(item, state.activeListKey) ? '' : 'invalid') + '">' +
            '<span>' + escapeHtml(item) + '</span>' +
            '<button type="button" data-del-tag="' + idx + '" aria-label="Удалить запись">×</button>' +
          '</span>'
        )).join('');
      }
    } else {
      tagsBox.classList.add('hidden');
      ta.classList.remove('hidden');
      ta.value = arr.join('\n');
    }
  }

  async function pollCatalogUntilDone() {
    while (api.active) {
      await sleep(500);
      const st = await apiGet('list-catalog', false, { silent: true });
      if (!st) return null;
      if (!st.running) return st;
    }
    return null;
  }

  async function openCommunityCatalogModal() {
    let catalogs = api.active
      ? []
      : [
          { id: 'ai', title: 'AI-сервисы', target: 'list-general-user.txt', items: ['openai.com', 'chatgpt.com', 'claude.ai', 'gemini.google.com'] },
          { id: 'games', title: 'Игровые лаунчеры и голос', target: 'list-general-user.txt', items: ['roblox.com', 'rbxcdn.com', 'epicgames.com', 'faceit.com'] },
          { id: 'dev', title: 'Инструменты разработчиков', target: 'list-general-user.txt', items: ['docker.io', 'npmjs.org', 'pypi.org', 'ghcr.io'] }
        ];
    let selected = catalogs[0] || null;
    let previewEntries = selected ? selected.items : [];
    let catalogLoading = false;

    const renderBody = () => {
      openModal('Каталог списков сообщества',
        '<div class="row-between mb-12">' +
          '<span class="muted">Выберите готовую сборку, просмотрите записи и добавьте в редактор.</span>' +
          '<button type="button" class="btn btn-sm" id="btnCatRefresh"' + (catalogLoading ? ' disabled' : '') + '>' + (catalogLoading ? 'Загрузка…' : 'Обновить каталог') + '</button>' +
        '</div>' +
        '<div class="split-2">' +
          '<div class="listbox" id="catListBox">' +
            (catalogs.length
              ? catalogs.map((c) => (
                  '<button type="button" class="list-row ' + (selected && c.id === selected.id ? 'selected' : '') + '" data-cat-pick="' + escapeHtml(c.id) + '">' +
                    '<span>' + escapeHtml(c.title || c.id) + '</span>' +
                    '<span class="list-badge">' + escapeHtml(c.target || '') + '</span>' +
                  '</button>'
                )).join('')
              : '<div class="muted table-empty-cell">' + (catalogLoading ? 'Загружаю каталог…' : 'Нажмите «Обновить каталог»') + '</div>') +
          '</div>' +
          '<div>' +
            '<div class="field-label">Предпросмотр записей</div>' +
            '<div class="code-well code-well-sm mb-12" id="catPreviewBox"></div>' +
            '<button type="button" class="btn btn-primary btn-full" id="btnCatApply"' + (!selected || !previewEntries.length ? ' disabled' : '') + '>Добавить в редактор</button>' +
          '</div>' +
        '</div>',
        true
      );
      $('catPreviewBox').textContent = previewEntries.length ? previewEntries.join('\n') : (selected ? 'Выберите список для загрузки предпросмотра' : 'Список не выбран');

      $('btnCatRefresh').addEventListener('click', loadCatalogFromApi);
      $('catListBox').addEventListener('click', async (e) => {
        const row = e.target.closest('[data-cat-pick]');
        if (!row) return;
        selected = catalogs.find((c) => c.id === row.dataset.catPick) || null;
        if (!selected) return;
        if (!api.active) {
          previewEntries = selected.items || [];
          renderBody();
          return;
        }
        previewEntries = [];
        renderBody();
        $('catPreviewBox').textContent = 'Загружаю записи…';
        const req = await apiPost('fetch-catalog-list', { id: selected.id });
        if (!req || req.conflict) return;
        const done = await pollCatalogUntilDone();
        if (done && done.error) {
          showToast(done.error);
          $('catPreviewBox').textContent = done.error;
          return;
        }
        if (done && Array.isArray(done.entries)) {
          previewEntries = done.entries;
          if (done.target) selected.target = done.target;
          renderBody();
        }
      });
      $('btnCatApply').addEventListener('click', async () => {
        if (!selected || !previewEntries.length) return;
        const targetKey = selected.target || 'list-general-user.txt';
        if (api.active) await loadListFromApi(targetKey);
        const target = state.lists[targetKey] || (state.lists[targetKey] = []);
        let addedCount = 0;
        previewEntries.forEach((d) => {
          if (!target.includes(d)) {
            target.push(d);
            addedCount++;
          }
        });
        state.activeListKey = targetKey;
        renderLists();
        closeModal();
        showToast('Добавлено записей: ' + addedCount + ' (нажмите «Сохранить» для записи в файл)');
      });
    };

    async function loadCatalogFromApi() {
      if (!api.active) {
        showToast('Каталог списков обновлён');
        return;
      }
      catalogLoading = true;
      renderBody();
      const req = await apiPost('refresh-list-catalog', {});
      if (!req || req.conflict) {
        catalogLoading = false;
        renderBody();
        return;
      }
      const res = await pollCatalogUntilDone();
      catalogLoading = false;
      if (res && res.error) {
        showToast(res.error);
      } else if (res && Array.isArray(res.lists)) {
        catalogs = res.lists;
        selected = catalogs[0] || null;
        previewEntries = [];
        if (selected) {
          const freq = await apiPost('fetch-catalog-list', { id: selected.id });
          if (freq && !freq.conflict) {
            const fres = await pollCatalogUntilDone();
            if (fres && Array.isArray(fres.entries)) previewEntries = fres.entries;
          }
        }
      }
      renderBody();
    }

    renderBody();
    if (api.active && hasCap('post', 'refresh-list-catalog')) {
      loadCatalogFromApi();
    }
  }

  /* ========================================================================
     11. PROFILES SCREEN & PROFILE EDITOR MODAL
     ======================================================================== */
  function renderRecordApps() {
    const sel = $('profileProcessSelect');
    if (!state.recordApps.length) {
      sel.innerHTML = '<option value="">Нет запущенных приложений</option>';
      return;
    }
    sel.innerHTML = state.recordApps.map((a) => (
      '<option value="' + escapeHtml(a.id) + '">' + escapeHtml((a.title || a.executable) + (a.executable && a.title !== a.executable ? ' (' + a.executable + ')' : '')) + '</option>'
    )).join('');
  }

  async function refreshProfilesFromApi() {
    if (!api.active) {
      renderProfiles();
      return;
    }
    const [pr, ra] = await Promise.all([
      apiGet('profiles'),
      apiGet('record-apps')
    ]);
    if (pr && Array.isArray(pr.profiles)) state.profiles = pr.profiles;
    if (ra && Array.isArray(ra.apps)) state.recordApps = ra.apps;
    renderProfiles();
  }

  function renderProfiles() {
    renderRecordApps();
    const gpCard = $('gamingPresetsCard');
    const gpList = $('gamingPresetsList');
    if (gpCard && gpList) {
      const presets = Array.isArray(state.gamingPresets) ? state.gamingPresets : [];
      const showGp = presets.length > 0 && (!api.active || hasCap('get', 'gaming-profiles'));
      gpCard.classList.toggle('hidden', !showGp);
      if (showGp) {
        gpList.innerHTML = '';
        const existing = new Set(state.profiles.map((p) => p.name));
        presets.forEach((presetName) => {
          const added = existing.has(presetName);
          const b = document.createElement('button');
          b.type = 'button';
          b.className = 'preset-chip' + (added ? ' added' : '');
          b.disabled = state.busy;
          const s1 = document.createElement('span');
          s1.textContent = presetName;
          const s2 = document.createElement('span');
          s2.className = 'preset-chip-badge';
          s2.textContent = added ? 'Добавлен' : '+ Добавить';
          b.append(s1, s2);
          b.addEventListener('click', () => addGamingPreset(presetName));
          gpList.appendChild(b);
        });
      }
    }
    const wrap = $('profilesList');
    if (!state.profiles.length) {
      wrap.innerHTML = '<p class="muted">Профилей пока нет. Запишите программу слева или нажмите «Новый профиль».</p>';
      return;
    }
    wrap.innerHTML = state.profiles.map((p) => {
      const summary = p.summary || ([p.tcpPorts && p.tcpPorts.length ? 'TCP ' + p.tcpPorts.join(',') : '', p.udpPorts && p.udpPorts.length ? 'UDP ' + p.udpPorts.join(',') : ''].filter(Boolean).join(' · ') || 'без портов');
      return (
        '<div class="diag-item diag-item-col">' +
          '<div class="row-between diag-item-head">' +
            '<div class="diag-item-info">' +
              '<div class="switch-title">' + escapeHtml(p.name) + (p.active ? ' <span class="chip ok">работает</span>' : ' <span class="chip">остановлен</span>') + '</div>' +
              '<div class="mono muted diag-item-meta">' + escapeHtml(summary) + '</div>' +
            '</div>' +
            '<div class="row">' +
              '<button type="button" class="btn btn-sm ' + (p.active ? '' : 'btn-primary') + '" data-prof-toggle="' + escapeHtml(p.name) + '">' + (p.active ? 'Остановить' : 'Включить') + '</button>' +
              '<button type="button" class="btn btn-sm" data-prof-edit="' + escapeHtml(p.name) + '" ' + (p.active ? 'disabled title="Остановите профиль для редактирования"' : '') + '>Изменить</button>' +
              '<button type="button" class="btn btn-sm btn-danger" data-prof-del="' + escapeHtml(p.name) + '" ' + (p.active ? 'disabled title="Остановите профиль перед удалением"' : 'title="Удалить профиль"') + '>🗑</button>' +
            '</div>' +
          '</div>' +
          '<label class="zx-check">' +
            '<input type="checkbox" data-prof-auto="' + escapeHtml(p.name) + '" ' + (p.autoStart ? 'checked' : '') + '>' +
            '<span>Включать вместе с приложением</span>' +
          '</label>' +
        '</div>'
      );
    }).join('');
  }

  async function openProfileEditorModal(existingName) {
    const isNew = !existingName;
    let p = { name: '', addresses: [], tcpPorts: [], udpPorts: [], autoStart: false, hasApplication: false };

    if (!isNew) {
      if (api.active && hasCap('post', 'read-profile')) {
        const res = await apiPost('read-profile', { name: existingName });
        if (!res || res.conflict) return;
        p = res;
      } else {
        const found = state.profiles.find((x) => x.name === existingName);
        if (found) p = { ...p, ...found, hasApplication: Boolean(found.hasApplication || found.exe) };
      }
    }

    openModal(isNew ? 'Новый профиль' : ('Редактор профиля · ' + p.name),
      '<label class="field-label" for="peName">Название профиля (до 60 символов)</label>' +
      '<input type="text" class="input mb-12" id="peName" value="' + escapeHtml(p.name) + '" ' + (!isNew && api.active ? 'readonly ' : '') + 'placeholder="например, Valorant">' +
      '<div class="row-between mb-12">' +
        '<span class="chip" id="peAppStatusChip">' + (p.hasApplication ? 'Приложение: привязано (.exe)' : 'Приложение: не привязано') + '</span>' +
        '<div class="row">' +
          '<button type="button" class="btn btn-sm" id="btnPeChooseExe"' + (isNew && api.active ? ' disabled title="Сначала сохраните профиль"' : '') + '>Выбрать .exe…</button>' +
          (!isNew && api.active ? '<button type="button" class="btn btn-sm" id="btnPeNativeEdit">Штатный редактор</button>' : '') +
        '</div>' +
      '</div>' +
      '<label class="field-label" for="peDomains">IP-адреса и подсети CIDR (по одному на строку)</label>' +
      '<textarea class="textarea textarea-sm mb-12" id="peDomains" placeholder="162.159.130.233&#10;128.116.0.0/17"></textarea>' +
      '<div class="split-2-eq mb-12">' +
        '<div><label class="field-label" for="peTcp">TCP-порты (через запятую)</label><input type="text" class="input" id="peTcp" value="' + escapeHtml((p.tcpPorts || []).join(', ')) + '" placeholder="443, 80"></div>' +
        '<div><label class="field-label" for="peUdp">UDP-порты (через запятую)</label><input type="text" class="input" id="peUdp" value="' + escapeHtml((p.udpPorts || []).join(', ')) + '" placeholder="3478, 50000"></div>' +
      '</div>' +
      '<label class="zx-check mb-12">' +
        '<input type="checkbox" id="peAutoStart" ' + (p.autoStart ? 'checked' : '') + (api.active && !p.hasApplication ? ' disabled' : '') + '>' +
        '<span>Включать вместе с приложением (требуется привязанный .exe)</span>' +
      '</label>' +
      '<div class="row-end">' +
        '<button type="button" class="btn" id="btnPeCancel">Отмена</button>' +
        '<button type="button" class="btn btn-primary" id="btnPeSave">Сохранить</button>' +
      '</div>'
    );
    $('peDomains').value = (p.addresses || []).join('\n');

    $('btnPeChooseExe').addEventListener('click', async () => {
      if (api.active) {
        const res = await apiPost('choose-profile-application', { name: p.name }, undefined, { label: 'Выбор приложения для профиля…' });
        if (res && res.state === 'done' && res.operation && res.operation.profile) {
          p = res.operation.profile;
          $('peAppStatusChip').textContent = p.hasApplication ? 'Приложение: привязано (.exe)' : 'Приложение: не привязано';
          $('peAutoStart').disabled = !p.hasApplication;
          showToast('Приложение привязано к профилю');
          await refreshProfilesFromApi();
        }
      } else {
        p.hasApplication = true;
        $('peAppStatusChip').textContent = 'Приложение: привязано (.exe)';
        $('peAutoStart').disabled = false;
        showToast('Приложение привязано (демо)');
      }
    });

    const natEditBtn = $('btnPeNativeEdit');
    if (natEditBtn) {
      natEditBtn.addEventListener('click', async () => {
        closeModal();
        await apiPost('edit-profile', { name: p.name });
      });
    }

    $('btnPeCancel').addEventListener('click', closeModal);
    $('btnPeSave').addEventListener('click', async () => {
      const name = $('peName').value.trim();
      if (!name || name.length > 60) {
        showToast('Укажите название профиля длиной до 60 символов');
        return;
      }
      const addresses = $('peDomains').value.split('\n').map((s) => s.trim()).filter(Boolean);
      const tcpPorts = parsePortList($('peTcp').value);
      const udpPorts = parsePortList($('peUdp').value);
      if (!addresses.length) {
        showToast('Укажите хотя бы один IP-адрес или CIDR');
        return;
      }
      if (tcpPorts === null || udpPorts === null) {
        showToast('Порты должны быть числами от 1 до 65535 через запятую');
        return;
      }
      if (!tcpPorts.length && !udpPorts.length) {
        showToast('Укажите хотя бы один TCP- или UDP-порт');
        return;
      }
      const autoStart = $('peAutoStart').checked;

      if (api.active) {
        const res = await apiPost('save-profile', {
          name,
          create: isNew,
          addresses,
          tcpPorts,
          udpPorts,
          autoStart
        });
        if (!res || res.conflict) return;
        await refreshProfilesFromApi();
      } else {
        const updated = {
          name,
          addresses,
          tcpPorts,
          udpPorts,
          autoStart,
          hasApplication: p.hasApplication,
          active: false,
          summary: 'адресов ' + addresses.length + (tcpPorts.length ? ', TCP-портов ' + tcpPorts.length : '') + (udpPorts.length ? ', UDP-портов ' + udpPorts.length : '')
        };
        if (isNew) state.profiles.unshift(updated);
        else {
          const i = state.profiles.findIndex((x) => x.name === existingName);
          if (i >= 0) state.profiles[i] = updated;
        }
        renderProfiles();
      }
      syncAllStatusUI();
      closeModal();
      showToast('Профиль «' + name + '» сохранён');
    });
  }

  /* ========================================================================
     12. AI DIAGNOSTICS MODAL (STRICT textContent OUTPUT — ZERO XSS)
     ======================================================================== */
  function formatAiAnalysis(a) {
    if (!a) return 'Ответ не получен.';
    if (typeof a === 'string') return a;
    const lines = [];
    if (a.verdict) lines.push(a.verdict);
    if (a.cause) lines.push('\nПричина: ' + a.cause);
    if (Array.isArray(a.steps) && a.steps.length) {
      lines.push('\nЧто сделать:');
      a.steps.forEach((step, idx) => lines.push((idx + 1) + '. ' + step));
    }
    if (a.confidence) lines.push('\nУверенность: ' + a.confidence);
    if (!lines.length && a.raw) return a.raw;
    return lines.join('\n') || 'Ответ пуст.';
  }

  async function openAiDiagnosticsModal() {
    if (api.active && hasCap('get', 'ai-providers')) {
      const res = await apiGet('ai-providers');
      if (res && Array.isArray(res.providers)) state.aiProviders = res.providers;
    }

    openModal('ИИ диагностика',
      '<div class="card card-inner mb-12">' +
        '<div class="card-label"><span>ЗАПРОС</span><span class="chip" id="aiKeyBadge">ключ: не задан</span></div>' +
        '<div class="split-2-eq mb-12">' +
          '<div><label class="field-label" for="aiProviderSel">Провайдер ИИ</label><select class="select" id="aiProviderSel"></select></div>' +
          '<div><label class="field-label" for="aiModelSel">Модель</label>' +
            '<div class="row"><select class="select flex-1 minw-0" id="aiModelSel"></select><button type="button" class="btn btn-sm" id="btnAiRefreshModels" title="Обновить список">↻</button></div>' +
          '</div>' +
        '</div>' +
        '<div class="row mb-12">' +
          '<button type="button" class="btn btn-sm" id="btnAiConfigKey">Задать ключ</button>' +
          '<button type="button" class="btn btn-sm" id="btnAiWhereKey">Где взять</button>' +
        '</div>' +
        '<label class="field-label" for="aiPromptInput">Описание проблемы</label>' +
        '<textarea class="textarea textarea-sm mb-12" id="aiPromptInput" placeholder="Например: Discord не подключается, висит на Connecting. YouTube работает."></textarea>' +
        '<div class="row">' +
          '<button type="button" class="btn btn-primary" id="btnAiRun">Разобрать</button>' +
          '<button type="button" class="btn" id="btnAiExport">Выгрузить пакет для любого ИИ</button>' +
        '</div>' +
      '</div>' +
      '<div class="field-label">Ответ ИИ (безопасный текстовый вывод)</div>' +
      '<div class="code-well code-well-sm mb-12" id="aiResponseBox">Здесь появится разбор</div>' +
      '<div class="card card-inner">' +
        '<div class="card-label">' +
          '<span>ПРОШЛЫЕ РАЗБОРЫ</span>' +
          '<div class="row">' +
            (api.active ? '<button type="button" class="btn btn-sm" id="btnAiLoadHist">Загрузить историю</button>' : '') +
            '<button type="button" class="btn btn-sm" id="btnAiClearHist">Очистить</button>' +
          '</div>' +
        '</div>' +
        '<div id="aiHistoryList"></div>' +
      '</div>',
      true
    );

    const provSel = $('aiProviderSel');
    const modSel = $('aiModelSel');

    function syncProvModels() {
      const p = state.aiProviders.find((x) => x.id === provSel.value) || state.aiProviders[0];
      if (!p) return;
      $('aiKeyBadge').textContent = p.hasKey ? 'ключ: сохранён' : 'ключ: не задан';
      $('aiKeyBadge').className = 'chip ' + (p.hasKey ? 'ok' : 'warn');
      modSel.innerHTML = (p.models || []).map((m) => '<option value="' + escapeHtml(m) + '">' + escapeHtml(m) + '</option>').join('');
    }

    function renderAiHistory() {
      const box = $('aiHistoryList');
      if (!state.aiHistory.length) {
        box.innerHTML = '<span class="muted">' + (api.active ? 'Нажмите «Загрузить историю», чтобы просмотреть прошлые разборы.' : 'История разборов пуста.') + '</span>';
        return;
      }
      box.innerHTML = state.aiHistory.map((h, idx) => {
        const when = (h.asked_at || '').slice(0, 16).replace('T', ' ');
        const title = h.problem || h.verdict || 'Разбор';
        return (
          '<button type="button" class="list-row" data-ai-hist="' + idx + '">' +
            '<span>' + escapeHtml(title) + '</span>' +
            '<span class="list-badge">' + escapeHtml(when) + '</span>' +
          '</button>'
        );
      }).join('');
    }

    function renderProvidersSelect() {
      const prev = provSel.value;
      provSel.innerHTML = state.aiProviders.map((p) => (
        '<option value="' + escapeHtml(p.id) + '">' + escapeHtml(p.title || p.name || p.id) + (p.hasKey ? ' ✓' : '') + '</option>'
      )).join('');
      if (prev && state.aiProviders.some((p) => p.id === prev)) provSel.value = prev;
      syncProvModels();
    }

    renderProvidersSelect();
    if (api.active && state.aiHistory.length === 1 && state.aiHistory[0].asked_at === '2026-10-13T21:14:00') {
      state.aiHistory = [];
    }
    renderAiHistory();

    provSel.addEventListener('change', syncProvModels);
    $('btnAiRefreshModels').addEventListener('click', async () => {
      if (api.active) {
        const res = await apiPost('ai-models', { provider: provSel.value }, undefined, { label: 'Загрузка списка моделей…' });
        if (res && res.state === 'done' && res.operation && Array.isArray(res.operation.models)) {
          const p = state.aiProviders.find((x) => x.id === provSel.value);
          if (p) p.models = res.operation.models;
          syncProvModels();
          showToast('Список моделей обновлён');
        }
      } else {
        showToast('Список моделей обновлён');
      }
    });
    $('btnAiConfigKey').addEventListener('click', async () => {
      if (api.active) {
        const res = await apiPost('configure-ai-key', { provider: provSel.value }, undefined, { label: 'Сохранение ключа…' });
        if (res && res.state === 'done') {
          const provRes = await apiGet('ai-providers');
          if (provRes && Array.isArray(provRes.providers)) state.aiProviders = provRes.providers;
          renderProvidersSelect();
          showToast('Ключ провайдера сохранён');
        }
      } else {
        const p = state.aiProviders.find((x) => x.id === provSel.value);
        if (p) p.hasKey = true;
        renderProvidersSelect();
        showToast('Ключ провайдера настроен (демо)');
      }
    });
    $('btnAiWhereKey').addEventListener('click', () => {
      showToast('API-ключ создаётся в личном кабинете выбранного провайдера ИИ.');
    });
    $('btnAiExport').addEventListener('click', async () => {
      const problem = $('aiPromptInput').value.trim();
      if (api.active) {
        const res = await apiPost('export-diagnostics', { problem }, undefined, { label: 'Экспорт диагностического пакета…' });
        if (res && res.state === 'done') {
          const fname = res.operation && res.operation.fileName ? (' (' + res.operation.fileName + ')') : '';
          showToast('Диагностический пакет сохранён' + fname);
        }
      } else {
        const pkg = 'ZapretXmel ' + state.appVersion + ' | Core ' + state.coreVersion + ' | Strategy: ' + state.selectedStrategy + ' | Bypass: ' + (state.bypassOn ? 'ON' : 'OFF');
        copyText(pkg, 'Пакет для ИИ скопирован в буфер');
      }
    });
    $('btnAiRun').addEventListener('click', async () => {
      const q = $('aiPromptInput').value.trim();
      if (!q) { showToast('Опишите проблему перед разбором'); return; }
      const out = $('aiResponseBox');
      if (api.active) {
        out.textContent = 'Подтвердите отправку снимка и дождитесь разбора…';
        const res = await apiPost('run-ai-diagnostics', {
          provider: provSel.value,
          model: modSel.value || '',
          problem: q
        }, undefined, { label: 'ИИ диагностика…' });
        if (res && res.state === 'done' && res.operation && res.operation.analysis) {
          out.textContent = formatAiAnalysis(res.operation.analysis);
        } else if (res && res.state === 'cancelled') {
          out.textContent = 'Отправка отменена.';
        } else if (!res || res.state === 'failed') {
          out.textContent = 'Не удалось получить разбор.';
        }
        return;
      }
      out.textContent = 'Собираю обезличенный снимок и запрашиваю разбор…';
      setTimeout(() => {
        const verdict = 'Проверено состояние: стратегия «' + state.selectedStrategy + '», обход ' + (state.bypassOn ? 'включён' : 'выключен') + '.';
        const answer = verdict + '\n\nРекомендуется запустить «Подбор стратегии» и проверить DNS-подмену.';
        out.textContent = answer;
        state.aiHistory.unshift({ asked_at: new Date().toISOString(), problem: q, verdict, cause: '', steps: ['Запустить подбор стратегии'], provider: provSel.value, model: modSel.value });
        renderAiHistory();
      }, 450);
    });
    $('aiHistoryList').addEventListener('click', (e) => {
      const row = e.target.closest('[data-ai-hist]');
      if (!row) return;
      const item = state.aiHistory[Number(row.dataset.aiHist)];
      if (item) $('aiResponseBox').textContent = formatAiAnalysis(item);
    });
    const loadHistBtn = $('btnAiLoadHist');
    if (loadHistBtn) {
      loadHistBtn.addEventListener('click', async () => {
        const res = await apiPost('ai-history', { clear: false }, undefined, { label: 'Чтение истории разборов…' });
        if (res && res.state === 'done' && res.operation && Array.isArray(res.operation.entries)) {
          state.aiHistory = res.operation.entries;
          renderAiHistory();
        }
      });
    }
    $('btnAiClearHist').addEventListener('click', async () => {
      if (api.active) {
        const res = await apiPost('ai-history', { clear: true }, undefined, { label: 'Очистка истории…' });
        if (!res || res.state !== 'done') return;
      }
      state.aiHistory = [];
      renderAiHistory();
      showToast('История разборов очищена');
    });
  }

  /* ========================================================================
     13. AUXILIARY MODALS: HELP, WHAT'S NEW, WELCOME
     ======================================================================== */
  function parseMarkdownSections(md) {
    const sections = [];
    const lines = String(md || '').split(/\r?\n/);
    let curTitle = 'Инструкция';
    let buf = [];
    for (const line of lines) {
      const m = line.match(/^#{1,2}\s+(.+)$/);
      if (m) {
        if (buf.join('\n').trim()) sections.push({ q: curTitle, a: buf.join('\n').trim() });
        curTitle = m[1].trim();
        buf = [];
      } else {
        buf.push(line);
      }
    }
    if (buf.join('\n').trim()) sections.push({ q: curTitle, a: buf.join('\n').trim() });
    return sections;
  }

  function renderSafeMdFragment(mdText) {
    const frag = document.createDocumentFragment();
    let ul = null;
    const flush = () => { if (ul) { frag.appendChild(ul); ul = null; } };
    for (const raw of String(mdText || '').split(/\r?\n/)) {
      const line = raw.trim();
      if (!line) { flush(); continue; }
      if (line.startsWith('- ') || line.startsWith('* ')) {
        if (!ul) ul = document.createElement('ul');
        const li = document.createElement('li');
        li.textContent = line.slice(2).replace(/\*\*(.*?)\*\*/g, '$1');
        ul.appendChild(li);
      } else {
        flush();
        const p = document.createElement('p');
        p.textContent = line.replace(/^#+\s*/, '').replace(/\*\*(.*?)\*\*/g, '$1');
        frag.appendChild(p);
      }
    }
    flush();
    return frag;
  }

  async function openHelpModal() {
    let items = [
      { q: 'Как быстро включить обход?', a: 'Откройте «Обзор», выберите стратегию и нажмите кнопку «Обход блокировок» или «Применить и включить».' },
      { q: 'Что делать, если сайты перестали открываться?', a: 'Запустите «Подбор стратегии» — программа измерит базу без обхода и найдёт рабочую конфигурацию.' },
      { q: 'Зачем нужен раздел «Профили»?', a: 'Чтобы точечно пропустить отдельную игру или приложение через обход, не меняя основную стратегию.' },
      { q: 'Как работают темы Like Nothing OS?', a: 'В «Настройки → Внешний вид» доступны 4 подтемы (Матовый обсидиан, Flip tabl, Японская шторка, Чертёжный e-link) в тёмном и светлом режимах.' }
    ];
    let guideList = Array.isArray(state.helpGuide) ? state.helpGuide : [];
    if (api.active && hasCap('get', 'help-content')) {
      const res = await apiGet('help-content');
      if (res && typeof res.markdown === 'string' && res.markdown.trim()) {
        const parsed = parseMarkdownSections(res.markdown);
        if (parsed.length) items = parsed;
      }
      if (res && Array.isArray(res.guide)) {
        guideList = res.guide;
        state.helpGuide = guideList;
      }
    }
    const hasGuide = guideList.length > 0 && (!api.active || hasExt('help-guide'));
    const tabsHtml = hasGuide
      ? '<div class="seg-tabs mb-12" id="helpModalTabs">' +
          '<button type="button" class="seg-tab active" id="helpTabFaq">Быстрый старт и FAQ</button>' +
          '<button type="button" class="seg-tab" id="helpTabGuide">Путеводитель</button>' +
        '</div>'
      : '';
    const guideHtml = hasGuide
      ? '<div class="hidden" id="helpGuidePane">' +
          '<input type="search" class="input mb-12" id="helpGuideSearch" placeholder="Поиск по путеводителю (название или ключевые слова)…">' +
          '<div id="helpGuideList"></div>' +
        '</div>'
      : '';
    openModal('Как пользоваться',
      tabsHtml +
      '<div id="helpFaqPane">' +
      items.map((it, idx) => (
        '<details class="accordion" ' + (idx === 0 ? 'open' : '') + '>' +
          '<summary>' + escapeHtml(it.q || it.title) + '</summary>' +
          '<div class="acc-body">' + escapeHtml(it.a || it.body) + '</div>' +
        '</details>'
      )).join('') +
      '</div>' +
      guideHtml +
      '<div class="row-between mt-16">' +
        '<div class="row">' +
          '<button type="button" class="btn btn-sm" id="btnHelpForum">Форум сообщества</button>' +
          '<button type="button" class="btn btn-sm" id="btnHelpBug">Сообщить об ошибке</button>' +
        '</div>' +
        '<button type="button" class="btn btn-primary btn-sm" id="btnHelpOk">Понятно</button>' +
      '</div>'
    );
    if (hasGuide) {
      const renderGuideList = (q) => {
        const listEl = $('helpGuideList');
        if (!listEl) return;
        listEl.textContent = '';
        const needle = String(q || '').trim().toLowerCase();
        const filtered = needle
          ? guideList.filter((a) => `${a.title || ''} ${a.keywords || ''}`.toLowerCase().includes(needle))
          : guideList;
        if (!filtered.length) {
          const empty = document.createElement('div');
          empty.className = 'muted';
          empty.textContent = 'Ничего не найдено по вашему запросу.';
          listEl.appendChild(empty);
          return;
        }
        filtered.forEach((art) => {
          const box = document.createElement('div');
          box.className = 'guide-article';
          const h4 = document.createElement('h4');
          h4.textContent = art.title || 'Статья';
          const md = document.createElement('div');
          md.className = 'guide-md';
          md.appendChild(renderSafeMdFragment(art.markdown || ''));
          box.append(h4, md);
          listEl.appendChild(box);
        });
      };
      renderGuideList('');
      $('helpGuideSearch').addEventListener('input', (e) => renderGuideList(e.target.value));
      $('helpTabFaq').addEventListener('click', () => {
        $('helpTabFaq').classList.add('active');
        $('helpTabGuide').classList.remove('active');
        $('helpFaqPane').classList.remove('hidden');
        $('helpGuidePane').classList.add('hidden');
      });
      $('helpTabGuide').addEventListener('click', () => {
        $('helpTabGuide').classList.add('active');
        $('helpTabFaq').classList.remove('active');
        $('helpGuidePane').classList.remove('hidden');
        $('helpFaqPane').classList.add('hidden');
      });
    }
    $('btnHelpForum').addEventListener('click', () => {
      openExternalLinkModal('Форум сообщества', 'Задать вопрос и обсудить стратегии можно в Telegram-сообществе:', 'https://t.me/XmelNet', 'support');
    });
    $('btnHelpBug').addEventListener('click', () => { closeModal(); switchTab('support'); $('btnSuppReport').click(); });
    $('btnHelpOk').addEventListener('click', closeModal);
  }

  async function openWhatsNewModal() {
    let notes = [
      { version: '1.0.0', notes: '• Полная поддержка UI API v1 и оболочек сообщества\n• 6 вкладок настроек, пауза на время VPN, редактор профилей\n• ИИ-диагностика с защищённым хранением ключей' },
      { version: '0.6.4', notes: '• Добавлен каталог пользовательских списков сообщества\n• Автоподбор стратегий с базовым замером и сборкой из лучших частей' }
    ];
    if (api.active && hasCap('get', 'release-notes')) {
      const res = await apiGet('release-notes');
      if (res && Array.isArray(res.releases) && res.releases.length) notes = res.releases;
    }
    openModal('Что нового',
      notes.map((r, idx) => (
        '<details class="accordion" ' + (idx === 0 ? 'open' : '') + '>' +
          '<summary>' + escapeHtml('Версия ' + r.version) + '</summary>' +
          '<div class="acc-body">' + escapeHtml(r.notes || r.body || '') + '</div>' +
        '</details>'
      )).join('') +
      '<div class="row-between mt-16">' +
        '<button type="button" class="btn btn-sm" id="btnWnAll">Все версии</button>' +
        '<button type="button" class="btn btn-primary btn-sm" id="btnWnOk">Понятно</button>' +
      '</div>'
    );
    $('btnWnAll').addEventListener('click', () => {
      openExternalLinkModal('Релизы ZapretXmel', 'Полный список версий и примечания к релизам:', 'https://github.com/igorxmel/ZapretXmel/releases', 'updates');
    });
    $('btnWnOk').addEventListener('click', closeModal);
  }

  function openWelcomeModal() {
    openModal('Добро пожаловать в ZapretXmel',
      '<p class="muted mb-12">Оболочка «Like Nothing OS» готова к работе. Выберите комфортное оформление и значок в системном трее — всё можно изменить позже в «Настройках».</p>' +
      '<div class="split-2-eq mb-12">' +
        '<div>' +
          '<label class="field-label" for="welThemeSel">Тема</label>' +
          '<select class="select" id="welThemeSel">' +
            '<option value="dark">Тёмное</option>' +
            '<option value="light">Светлое</option>' +
            '<option value="system">Как в Windows</option>' +
          '</select>' +
        '</div>' +
        '<div>' +
          '<label class="field-label" for="welSubSel">Подтема</label>' +
          '<select class="select" id="welSubSel">' +
            '<option value="obsidian">Матовый обсидиан</option>' +
            '<option value="fliptabl">Flip tabl</option>' +
            '<option value="shtorka">Японская шторка</option>' +
            '<option value="eink">Чертёжный e-link</option>' +
          '</select>' +
        '</div>' +
      '</div>' +
      '<div class="mb-12">' +
        '<label class="field-label" for="welTraySel">Значок в трее</label>' +
        '<select class="select" id="welTraySel">' +
          '<option value="modern">Современный</option>' +
          '<option value="classic">Классика</option>' +
        '</select>' +
      '</div>' +
      '<button type="button" class="btn btn-primary btn-full" id="btnWelcomeDone">Перейти к программе</button>'
    );
    $('welThemeSel').value = state.themePref;
    $('welSubSel').value = state.subtheme;
    $('welTraySel').value = $('trayStyleSelect').value;

    $('welThemeSel').addEventListener('change', (e) => {
      applyTheme(state.subtheme, e.target.value, true);
      if (api.active) apiPost('set-appearance', { values: { theme: e.target.value } });
    });
    $('welSubSel').addEventListener('change', (e) => applyTheme(e.target.value, state.themePref, true));
    $('welTraySel').addEventListener('change', (e) => {
      $('trayStyleSelect').value = e.target.value;
      if (api.active) apiPost('set-tray-style', { style: e.target.value });
    });
    $('btnWelcomeDone').addEventListener('click', closeModal);
  }

  /* ========================================================================
     14. LOGS SCREEN
     ======================================================================== */
  async function refreshLogsFromApi() {
    if (api.active && hasCap('post', 'read-logs')) {
      const res = await apiPost('read-logs', { source: state.activeLogSource, limit: 500 });
      if (res && Array.isArray(res.lines)) {
        state.logs[state.activeLogSource] = res.lines;
      }
    }
    renderLogs();
  }

  function renderLogs() {
    const q = $('logsSearch').value.trim().toLowerCase();
    const lines = state.logs[state.activeLogSource] || [];
    const filtered = q ? lines.filter((l) => l.toLowerCase().includes(q)) : lines;
    $('logsOutput').textContent = filtered.length ? filtered.join('\n') : 'Журнал пока пуст.';
    $('logsCountLabel').textContent = q ? ('Найдено ' + filtered.length + ' из ' + lines.length) : ('Строк: ' + lines.length);
  }

  /* ========================================================================
     15. API BOOTSTRAP & STATE HYDRATION
     ======================================================================== */
  async function refreshStateFromApi() {
    if (!api.active) return;
    const st = await apiGet('state', true, { silent: true });
    if (!st) return;

    state.corePresent = Boolean(st.core);
    state.bypassOn = Boolean(st.bypass);
    state.bypassPausedByVpn = Boolean(st.paused);
    if (typeof st.strategyCount === 'number') state.strategyCount = st.strategyCount;
    if (st.strategy !== undefined) state.selectedStrategy = st.strategy || '';
    state.activeStrategy = st.activeStrategy || null;
    state.tgState = !st.proxyInstalled ? 'not_installed' : (st.proxy ? 'running' : 'stopped');
    state.proxyConnected = Boolean(st.proxyConnected);
    state.externalInstall = Boolean(st.externalInstall);

    if (!api.pollingOperation && typeof st.busy === 'boolean') {
      setBusy(st.busy, st.busy ? 'Выполняется операция…' : '');
    }
    syncAllStatusUI();
  }

  async function refreshOverviewFromApi() {
    if (!api.active || !hasCap('get', 'overview')) return;
    const ov = await apiGet('overview', false, { silent: true });
    if (!ov) return;

    if (ov.coreVersion !== undefined) state.coreVersion = ov.coreVersion || '';
    if (ov.networkQuality !== undefined) state.networkQuality = ov.networkQuality;
    if (ov.networkLabel !== undefined) state.networkLabel = ov.networkLabel || '';
    if (ov.runMode) {
      state.runMode = ov.runMode;
      $('runModeSelect').value = state.runMode;
    }
    if (ov.serviceState !== undefined) state.serviceState = ov.serviceState || '';
    if (typeof ov.winwsCount === 'number') state.winwsCount = ov.winwsCount;
    if (ov.proxyVersion !== undefined) state.proxyVersion = ov.proxyVersion || '';
    state.proxyStuck = Boolean(ov.proxyStuck);
    if (Array.isArray(ov.activeProfiles)) state.activeProfilesList = ov.activeProfiles;
    syncAllStatusUI();
  }

  async function refreshStrategiesFromApi() {
    if (!api.active || !hasCap('get', 'strategies')) return;
    const res = await apiGet('strategies');
    if (!res || !Array.isArray(res.strategies)) return;

    const byName = new Map(state.strategies.map((s) => [s.name, s]));
    state.strategies = res.strategies.map((name) => {
      const prev = byName.get(name);
      return prev || { name, sections: '—', args: '—', fav: false, health: null, stability: 'нет замеров', failureWindow: null, scores: [], rules: ['Выберите стратегию для загрузки деталей.'] };
    });
    if (state.selectedStrategy && res.strategies.includes(state.selectedStrategy)) {
      state.viewingStrategy = state.selectedStrategy;
    } else if (!res.strategies.includes(state.viewingStrategy)) {
      state.viewingStrategy = res.strategies[0] || '';
    }
    populateStrategySelects();
    renderStrategies();
    if (state.viewingStrategy) loadStrategyDetailsFromApi(state.viewingStrategy);
  }

  async function refreshProxySettingsFromApi() {
    if (!api.active || !hasCap('get', 'proxy-settings')) return;
    const res = await apiGet('proxy-settings');
    if (!res || !res.values) return;
    const v = res.values;
    if (v.port != null) $('tgPort').value = String(v.port);
    if (v.buf_kb != null) $('tgBufKb').value = String(v.buf_kb);
    if (v.pool_size != null) $('tgPoolSize').value = String(v.pool_size);
    if (v.log_max_mb != null) $('tgLogMaxMb').value = String(v.log_max_mb);
    if (Array.isArray(v.dc_ip)) $('tgDcIp').value = v.dc_ip.join('\n');
    $('tgCfFallback').checked = Boolean(v.cfproxy);
    $('tgHttp2').checked = Boolean(v.h2);
    $('tgNoTls').checked = Boolean(v.no_secure);
    $('tgCfUserDomainOn').checked = Boolean(v.cfproxy_user_domain_enabled);
    $('tgCfUserDomain').value = Array.isArray(v.cfproxy_user_domain) ? v.cfproxy_user_domain.join(', ') : '';
    $('tgCfUserDomain').disabled = !$('tgCfUserDomainOn').checked;
    $('tgCfWorkerOn').checked = Boolean(v.cfproxy_worker_enabled);
    $('tgCfWorkerDomain').value = Array.isArray(v.cfproxy_worker_domain) ? v.cfproxy_worker_domain.join(', ') : '';
    $('tgCfWorkerDomain').disabled = !$('tgCfWorkerOn').checked;
    $('tgVerbose').checked = Boolean(v.verbose);
    syncAllStatusUI();
  }

  function renderUpdatesUI() {
    const list = state.availableUpdates || [];
    const appUpd = list.find((u) => u.source === 'app');
    const curUpd = list.find((u) => u.source === state.updTarget);
    const installed = state.updTarget === 'core'
      ? (state.coreVersion || (state.corePresent ? 'установлено' : 'не установлено'))
      : (state.tgState === 'not_installed' ? 'не установлен' : (state.proxyVersion || 'установлен'));
    $('updInstalledVer').textContent = installed;
    $('updAvailVer').textContent = curUpd ? curUpd.latest : '—';

    const missingTarget = (state.updTarget === 'core' && !state.corePresent) || (state.updTarget === 'proxy' && state.tgState === 'not_installed');
    $('btnUpdInstallCore').disabled = state.busy || (!curUpd && !missingTarget);
    $('btnUpdInstallCore').textContent = missingTarget && !curUpd ? 'Установить' : 'Обновить';

    $('btnUpdRestart').disabled = state.busy || (!state.stagedVersion && !appUpd);
    $('btnUpdRestart').textContent = state.stagedVersion ? 'Перезапустить для обновления' : (appUpd ? 'Обновить до ' + appUpd.latest : 'Обновить и перезапустить');

    state.updateAvailable = list.length > 0 || Boolean(state.stagedVersion);
    syncAllStatusUI();
  }

  function renderMaintenanceUI(m) {
    if (!m) return;
    state.updatePolicy = {
      autoUpdate: Boolean(m.autoUpdate),
      testingBuilds: Boolean(m.testingBuilds),
      ignoredUpdates: Array.isArray(m.ignoredUpdates) ? m.ignoredUpdates : []
    };
    $('chkAutoUpdate').checked = state.updatePolicy.autoUpdate;
    $('chkTestingBuilds').checked = state.updatePolicy.testingBuilds;
    $('chkIgnoreAppUpd').checked = state.updatePolicy.ignoredUpdates.includes('app');
    $('chkIgnoreSourceUpd').checked = state.updatePolicy.ignoredUpdates.includes(state.updTarget || 'core');

    if (Array.isArray(m.coreBackups)) {
      state.coreBackups = m.coreBackups;
      const sel = $('updBackupSelect');
      if (state.coreBackups.length) {
        sel.innerHTML = state.coreBackups.map((b) => (
          '<option value="' + escapeHtml(b.id) + '">' + escapeHtml('Ядро ' + b.version + (b.createdAt ? ' (' + b.createdAt.slice(0, 10) + ')' : '')) + '</option>'
        )).join('');
        $('btnUpdRollback').disabled = false;
      } else {
        sel.innerHTML = '<option value="">Резервных копий нет</option>';
        $('btnUpdRollback').disabled = true;
      }
    }

    if (m.hosts) {
      state.hostsWritten = Boolean(m.hosts.managed);
      $('updHostsState').textContent = !m.hosts.readable
        ? 'заблокирован (антивирус / права)'
        : (m.hosts.managed ? ('записана (' + m.hosts.managed_lines + ' строк)') : 'не записана');
    }

    if (m.ipset) {
      const cnt = m.ipset.entries || 0;
      const upd = m.ipset.updated ? (', обновлён ' + m.ipset.updated.slice(0, 10)) : '';
      $('updIpsetCount').textContent = cnt ? (cnt + ' строк' + upd) : 'не скачан';
    }
  }

  async function refreshMaintenanceFromApi() {
    if (!api.active) return;
    const [upd, maint] = await Promise.all([
      apiGet('updates'),
      apiGet('maintenance')
    ]);
    if (upd) {
      state.availableUpdates = Array.isArray(upd.updates) ? upd.updates : [];
      state.stagedVersion = upd.stagedVersion || '';
      renderUpdatesUI();
    }
    if (maint) renderMaintenanceUI(maint);
  }

  function renderFakePacketsUI() {
    const slotSel = $('fakeSlotSelect');
    const srcSel = $('fakeSourceSelect');
    if (Array.isArray(state.fakePackets.slots) && state.fakePackets.slots.length) {
      const prevSlot = slotSel.value;
      slotSel.innerHTML = state.fakePackets.slots.map((sl) => (
        '<option value="' + escapeHtml(sl.filename) + '">' + escapeHtml(sl.title + ' (' + sl.filename + ')') + '</option>'
      )).join('');
      if (prevSlot && state.fakePackets.slots.some((sl) => sl.filename === prevSlot)) slotSel.value = prevSlot;
    }
    if (Array.isArray(state.fakePackets.sources) && state.fakePackets.sources.length) {
      srcSel.innerHTML = state.fakePackets.sources.map((src) => (
        '<option value="' + escapeHtml(src) + '">' + escapeHtml(src) + '</option>'
      )).join('');
    }
    const activeSlot = (state.fakePackets.slots || []).find((sl) => sl.filename === slotSel.value);
    if (activeSlot && activeSlot.current && (state.fakePackets.sources || []).includes(activeSlot.current)) {
      srcSel.value = activeSlot.current;
    }
  }

  async function refreshSettingsFromApi() {
    if (!api.active) return;
    const [appSet, sysSet, appear, fakesRes, vpnRes] = await Promise.all([
      apiGet('app-settings'),
      apiGet('system-settings'),
      apiGet('appearance'),
      apiGet('fake-packets'),
      apiGet('vpn-targets')
    ]);

    if (appSet) {
      $('chkAutoBypass').checked = Boolean(appSet.startBypassOnLaunch);
      $('chkAutoTg').checked = Boolean(appSet.startProxyOnLaunch);
      $('chkStartMinimized').checked = Boolean(appSet.startMinimized);
      $('chkMinTray').checked = Boolean(appSet.minimizeToTray);
      state.vpnPauseEnabled = Boolean(appSet.pauseForVpn);
      $('chkPauseForVpn').checked = state.vpnPauseEnabled;
      $('chkWatchEnabled').checked = Boolean(appSet.watchEnabled);
      $('chkWatchAutoswitch').checked = Boolean(appSet.watchAutoswitch);
      if (appSet.watchIntervalMinutes != null) $('watchIntervalInput').value = String(appSet.watchIntervalMinutes);
      if (appSet.probeTimeout != null) $('probeTimeoutInput').value = String(appSet.probeTimeout);
      if (appSet.probeParallel != null) $('probeParallelInput').value = String(appSet.probeParallel);
      $('chkAutopickStopEarly').checked = Boolean(appSet.autopickStopEarly);
    }

    if (sysSet) {
      if (sysSet.runMode) {
        state.runMode = sysSet.runMode;
        $('runModeSelect').value = state.runMode;
        $('runModeHint').textContent = state.runMode === 'service'
          ? 'Служба Windows запускается автоматически до входа в систему и работает в фоне.'
          : 'Обычный процесс позволяет видеть живой вывод winws в разделе «Логи».';
      }
      $('chkAutostart').checked = Boolean(sysSet.windowsAutostart);
      if (sysSet.trayStyle) $('trayStyleSelect').value = sysSet.trayStyle;
      if (sysSet.scale != null) {
        state.uiScale = sysSet.scale;
        $('uiScaleSelect').value = String(sysSet.scale);
      }
      if (sysSet.shortcuts) {
        $('chkShortcutDesktop').checked = Boolean(sysSet.shortcuts.desktop);
        $('chkShortcutStart').checked = Boolean(sysSet.shortcuts.start_menu);
      }
      if (sysSet.gameFilter) {
        $('gameFilterSelect').value = sysSet.gameFilter.mode || 'disabled';
        $('tcpRangeInput').value = sysSet.gameFilter.tcpRange || '1024-65535';
        $('udpRangeInput').value = sysSet.gameFilter.udpRange || '1024-65535';
      }
      if (sysSet.ipsetMode) {
        state.ipsetMode = sysSet.ipsetMode;
        $('ipsetModeSelect').value = state.ipsetMode;
        const ipLabels = { none: 'выключен', loaded: 'по списку', any: 'любые адреса' };
        $('updIpsetMode').textContent = ipLabels[state.ipsetMode] || state.ipsetMode;
      }
    }

    if (appear) {
      if (appear.theme) applyTheme(state.subtheme, appear.theme, true);
      state.animations = Boolean(appear.animations);
      $('chkAnimations').checked = state.animations;
      document.body.classList.toggle('no-anim', !state.animations);

      state.smoothPages = Boolean(appear.smoothPages);
      $('chkSmoothPages').checked = state.smoothPages;
      document.body.classList.toggle('no-smooth-pages', !state.smoothPages);

      state.floatingToasts = Boolean(appear.floatingToasts);
      $('chkFloatingToasts').checked = state.floatingToasts;

      if (appear.cardStyle) {
        state.cardStyle = appear.cardStyle;
        $('cardStyleSelect').value = state.cardStyle;
        document.body.setAttribute('data-cardstyle', state.cardStyle);
      }
    }

    if (fakesRes) {
      state.fakePackets = fakesRes;
      renderFakePacketsUI();
    }

    if (vpnRes) {
      const sel = $('vpnTargetSelect');
      const adapters = Array.isArray(vpnRes.adapters) ? vpnRes.adapters : [];
      state.vpnCurrentLabel = vpnRes.current || 'Любой VPN — найти автоматически';
      $('vpnTargetCurrentLabel').textContent = 'Текущая цель: ' + state.vpnCurrentLabel;
      sel.innerHTML = '<option value="auto">Любой VPN — найти автоматически</option>' +
        adapters.map((a) => '<option value="adapter:' + escapeHtml(a) + '">' + escapeHtml('Адаптер «' + a + '»') + '</option>').join('') +
        '<option value="__choose_exe__">Выбрать программу (.exe)…</option>';
      if (state.vpnCurrentLabel.startsWith('Адаптер «')) {
        const adName = state.vpnCurrentLabel.slice('Адаптер «'.length, -1);
        if (adapters.includes(adName)) sel.value = 'adapter:' + adName;
      } else if (state.vpnCurrentLabel === 'Любой VPN — найти автоматически') {
        sel.value = 'auto';
      }
    }
    syncAllStatusUI();
  }

  function startBackgroundSync() {
    stopBackgroundSync();
    if (!api.active) return;
    api.syncTimer = setInterval(async () => {
      if (!api.active || api.pollingOperation || api.syncBusy || document.hidden) return;
      api.syncBusy = true;
      try {
        await refreshStateFromApi();
        await refreshOverviewFromApi();
      } finally {
        api.syncBusy = false;
      }
    }, 2500);
  }

  function stopBackgroundSync() {
    if (api.syncTimer) {
      clearInterval(api.syncTimer);
      api.syncTimer = null;
    }
  }

  async function bootApi() {
    if (!api.active) {
      $('sessionBanner').classList.add('visible');
      return;
    }
    const caps = await apiGet('capabilities', true);
    if (caps) {
      api.capabilities.get = Array.isArray(caps.get) ? caps.get : [];
      api.capabilities.post = Array.isArray(caps.post) ? caps.post : [];
      api.capabilities.nativeSections = Array.isArray(caps.nativeSections) ? caps.nativeSections : [];
      api.capabilities.nativeCommands = Array.isArray(caps.nativeCommands) ? caps.nativeCommands : [];
      api.capabilities.extensions = Array.isArray(caps.extensions) ? caps.extensions : [];
      if (caps.appVersion) state.appVersion = String(caps.appVersion);
      renderAutopickTargets();
    }

    await Promise.all([
      refreshStateFromApi(),
      refreshOverviewFromApi(),
      refreshStrategiesFromApi(),
      refreshSettingsFromApi(),
      refreshProxySettingsFromApi(),
      refreshProfilesFromApi(),
      refreshMaintenanceFromApi(),
      refreshV112DashboardExtras()
    ]);

    const lt = await apiGet('list-types');
    if (lt && Array.isArray(lt.lists) && lt.lists.length) {
      state.listTypes = lt.lists;
      state.activeListKey = lt.lists[0].id;
      await loadListFromApi(state.activeListKey);
    }

    const conn = await apiGet('connection-check');
    if (conn && conn.result && conn.result.verdict) {
      $('dashCheckNote').textContent = conn.result.verdict;
      if (Array.isArray(conn.result.broken) && conn.result.broken.length) {
        $('dashRepairRow').classList.remove('hidden');
      }
    }

    if (api.active && hasCap('get', 'updates')) {
      $('btnUpdShowFile').classList.add('hidden');
    }

    startBackgroundSync();
  }

  /* ========================================================================
     16. EVENT LISTENERS (100% addEventListener, ZERO INLINE HANDLERS)
     ======================================================================== */
  // Navigation
  $('navList').addEventListener('click', (e) => {
    const btn = e.target.closest('.nav-item');
    if (btn) switchTab(btn.dataset.tab);
  });

  // Topbar & Flip Tabl Window Controls
  document.addEventListener('click', (e) => {
    const wbtn = e.target.closest('[data-action]');
    if (!wbtn) return;
    const act = wbtn.dataset.action;
    if (act === 'github') {
      openExternalLinkModal(
        'Репозиторий GitHub',
        'Официальный репозиторий ZapretXmel. Ядро zapret и прокси скачиваются из релизов Flowseal с проверкой SHA-256.',
        'https://github.com/igorxmel/ZapretXmel',
        'support'
      );
    } else if (act === 'help') {
      openHelpModal();
    } else if (act === 'mini') {
      $('miniOverlay').classList.add('open');
    } else if (act === 'minimize') {
      showToast('Окно свёрнуто (в WebView2 управляется нативной панелью)');
    } else if (act === 'maximize') {
      showToast('Переключён размер окна');
    } else if (act === 'close') {
      showToast('Свёрнуто в системный трей');
    }
  });

  // Banners
  $('btnBannerGoUpdates').addEventListener('click', () => switchTab('updates'));
  $('btnBannerDismissUpdate').addEventListener('click', () => {
    state.updateBannerDismissed = true;
    $('updateBanner').classList.remove('visible');
  });
  $('btnExtGoDiag').addEventListener('click', () => switchTab('diagnostics'));
  $('btnBannerDismissSession').addEventListener('click', () => $('sessionBanner').classList.remove('visible'));

  // Mini Window
  $('btnExitMini').addEventListener('click', () => $('miniOverlay').classList.remove('open'));
  $('btnMiniHasUpdates').addEventListener('click', () => { $('miniOverlay').classList.remove('open'); switchTab('updates'); });
  $('btnMiniBypass').addEventListener('click', () => toggleBypass());
  $('btnMiniTg').addEventListener('click', () => cycleTelegram());
  $('miniStrategySelect').addEventListener('change', async (e) => {
    const prev = state.selectedStrategy;
    state.selectedStrategy = e.target.value;
    $('dashStrategySelect').value = state.selectedStrategy;
    if (api.active) {
      const res = await apiPost('select-strategy', { name: state.selectedStrategy });
      if (!res || res.conflict) {
        state.selectedStrategy = prev;
        populateStrategySelects();
      }
    }
    syncAllStatusUI();
  });
  $('btnMiniCheck').addEventListener('click', async () => {
    const host = $('miniSiteInput').value.trim();
    const out = $('miniCheckResult');
    if (api.active) {
      if (host && hasCap('post', 'run-network-diagnostics')) {
        out.textContent = 'Проверяю ' + host + '…';
        const req = await apiPost('run-network-diagnostics', { action: 'connection', host });
        if (!req || req.conflict) return;
        while (api.active) {
          await sleep(500);
          const st = await apiGet('network-diagnostics', false, { silent: true });
          if (!st) break;
          if (!st.running) {
            out.textContent = st.result ? st.result.split('\n')[0] : 'Готово';
            break;
          }
        }
      } else {
        out.textContent = 'Проверяю сервисы…';
        const req = await apiPost('quick-check', {});
        if (!req || req.conflict) return;
        while (api.active) {
          await sleep(500);
          const st = await apiGet('connection-check', false, { silent: true });
          if (!st) break;
          if (!st.running) {
            out.textContent = st.result && st.result.verdict ? st.result.verdict : 'Проверка завершена';
            break;
          }
        }
      }
      return;
    }
    const checkHost = host || 'youtube.com';
    out.textContent = 'Проверяю ' + checkHost + '…';
    setTimeout(() => {
      out.textContent = state.bypassOn ? (checkHost + ': 46 мс ✓') : (checkHost + ': нет ответа без обхода ×');
    }, 380);
  });
  $('miniAllSections').addEventListener('change', (e) => {
    if (!e.target.value) return;
    $('miniOverlay').classList.remove('open');
    switchTab(e.target.value);
    e.target.value = '';
  });

  // Dashboard
  $('heroBypass').addEventListener('click', () => toggleBypass());
  $('heroTelegram').addEventListener('click', () => cycleTelegram());

  $('dashStrategySelect').addEventListener('change', async (e) => {
    const prev = state.selectedStrategy;
    state.selectedStrategy = e.target.value;
    $('miniStrategySelect').value = state.selectedStrategy;
    if (api.active) {
      const res = await apiPost('select-strategy', { name: state.selectedStrategy });
      if (!res || res.conflict) {
        state.selectedStrategy = prev;
        populateStrategySelects();
      }
    }
    syncAllStatusUI();
  });

  $('btnDashApply').addEventListener('click', () => {
    const isCurrentActive = (state.bypassOn || state.bypassPausedByVpn) && (!state.activeStrategy || state.activeStrategy === state.selectedStrategy);
    if (isCurrentActive) toggleBypass(false);
    else toggleBypass(true);
  });

  $('chkPauseForVpn').addEventListener('change', async (e) => {
    const next = e.target.checked;
    if (api.active) {
      const res = await apiPost('set-app-settings', { values: { pauseForVpn: next } });
      if (!res || res.conflict) {
        e.target.checked = !next;
        return;
      }
    }
    state.vpnPauseEnabled = next;
    syncAllStatusUI();
    showToast(state.vpnPauseEnabled ? 'Пауза обхода на время VPN включена' : 'Пауза на время VPN выключена');
  });

  $('vpnTargetSelect').addEventListener('change', async (e) => {
    const val = e.target.value;
    if (val === '__choose_exe__') {
      if (api.active) {
        const res = await apiPost('set-vpn-target', { kind: 'application' }, undefined, { label: 'Выбор программы VPN…' });
        if (res && res.state === 'done' && res.operation && res.operation.target) {
          state.vpnCurrentLabel = res.operation.target;
          $('vpnTargetCurrentLabel').textContent = 'Текущая цель: ' + state.vpnCurrentLabel;
          showToast('Цель VPN: ' + state.vpnCurrentLabel);
        }
        await refreshSettingsFromApi();
      } else {
        showToast('В WebView2 открывается выбор .exe программы VPN');
        e.target.value = state.vpnTarget;
      }
      return;
    }

    if (api.active) {
      const payload = val === 'auto'
        ? { kind: 'auto' }
        : { kind: 'adapter', adapter: val.replace(/^adapter:/, '') };
      const res = await apiPost('set-vpn-target', payload, undefined, { label: 'Сохранение цели VPN…' });
      if (res && res.state === 'done' && res.operation && res.operation.target) {
        state.vpnTarget = val;
        state.vpnCurrentLabel = res.operation.target;
        $('vpnTargetCurrentLabel').textContent = 'Текущая цель: ' + state.vpnCurrentLabel;
        showToast('Цель VPN: ' + state.vpnCurrentLabel);
      } else {
        await refreshSettingsFromApi();
      }
      return;
    }

    state.vpnTarget = val;
    state.vpnCurrentLabel = val === 'auto' ? 'Любой VPN — найти автоматически' : val.replace(/^adapter:/, '');
    $('vpnTargetCurrentLabel').textContent = 'Текущая цель: ' + state.vpnCurrentLabel;
    showToast('Цель VPN: ' + state.vpnCurrentLabel);
  });

  $('btnDashCheck').addEventListener('click', async () => {
    const note = $('dashCheckNote');
    note.textContent = 'Проверяю сервисы…';
    note.className = 'check-result-note';
    $('dashRepairRow').classList.add('hidden');

    if (api.active) {
      setBusy(true, 'Быстрая проверка…');
      try {
        const req = await apiPost('quick-check', {});
        if (!req || req.conflict) return;
        while (api.active) {
          await sleep(550);
          const st = await apiGet('connection-check', false, { silent: true });
          if (!st) break;
          if (!st.running) {
            if (st.result) {
              const r = st.result;
              const notesText = Array.isArray(r.notes) && r.notes.length ? (' · ' + r.notes.join(' ')) : '';
              note.textContent = (r.verdict || 'Проверка завершена') + notesText;
              if (Array.isArray(r.broken) && r.broken.length) {
                $('dashRepairRow').classList.remove('hidden');
              }
            } else {
              note.textContent = 'Проверка завершена';
            }
            break;
          }
        }
      } finally {
        setBusy(false);
      }
      return;
    }

    setTimeout(() => {
      if (state.bypassOn) {
        note.textContent = 'YouTube: 44 мс ✓ · Discord: 58 мс ✓ · Cloudflare: 29 мс ✓';
        addLog('app', 'Быстрая проверка: все 3 сервиса доступны.');
      } else {
        note.textContent = 'YouTube: таймаут × · Discord: сброс TLS × · Cloudflare: 31 мс ✓';
        $('dashRepairRow').classList.remove('hidden');
        addLog('app', 'Быстрая проверка выявила недоступные сервисы.');
      }
    }, 450);
  });

  $('btnDashStartRepair').addEventListener('click', async () => {
    state.repairRunning = true;
    $('btnDashStartRepair').disabled = true;
    $('btnDashCancelRepair').classList.remove('hidden');

    if (api.active) {
      try {
        const res = await apiPost('start-repair', {}, undefined, { label: 'Подтверждение починки…' });
        if (!res || res.state !== 'done') {
          state.repairRunning = false;
          return;
        }
        setBusy(true, 'Автопочинка…');
        while (api.active && state.repairRunning) {
          await sleep(800);
          const st = await apiGet('connection-check', false, { silent: true });
          if (!st || !st.repairing) {
            if (st && st.result && st.result.verdict) {
              $('dashCheckNote').textContent = st.result.verdict;
              if (!st.result.broken || !st.result.broken.length) {
                $('dashRepairRow').classList.add('hidden');
              }
            }
            break;
          }
        }
        await refreshStateFromApi();
      } finally {
        state.repairRunning = false;
        setBusy(false);
        $('btnDashStartRepair').disabled = false;
        $('btnDashCancelRepair').classList.add('hidden');
      }
      return;
    }

    setBusy(true, 'Автопочинка…');
    setTimeout(() => {
      if (!state.repairRunning) return;
      state.repairRunning = false;
      setBusy(false);
      $('btnDashStartRepair').disabled = false;
      $('btnDashCancelRepair').classList.add('hidden');
      $('dashRepairRow').classList.add('hidden');
      toggleBypass(true);
      showToast('Автопочинка завершена, обход запущен');
    }, 900);
  });

  $('btnDashCancelRepair').addEventListener('click', async () => {
    state.repairRunning = false;
    setBusy(false);
    $('btnDashStartRepair').disabled = false;
    $('btnDashCancelRepair').classList.add('hidden');
    if (api.active) await apiPost('cancel-repair', {});
    showToast('Починка остановлена');
  });

  $('btnDashAutopick').addEventListener('click', () => switchTab('autopick'));
  $('btnDashUpdates').addEventListener('click', () => {
    switchTab('updates');
    $('btnUpdCheckCore').click();
  });

  // Strategies
  $('stratSearchInput').addEventListener('input', (e) => {
    state.strategyFilter = e.target.value;
    renderStrategies();
  });
  $('btnStratSearchClear').addEventListener('click', () => {
    state.strategyFilter = '';
    $('stratSearchInput').value = '';
    renderStrategies();
  });
  $('strategyListbox').addEventListener('click', async (e) => {
    const row = e.target.closest('.list-row');
    if (!row) return;
    state.viewingStrategy = row.dataset.sname;
    renderStrategies();
    if (api.active) await loadStrategyDetailsFromApi(state.viewingStrategy);
  });
  $('btnStratSelectOnly').addEventListener('click', async () => {
    if (!state.viewingStrategy) return;
    const prev = state.selectedStrategy;
    state.selectedStrategy = state.viewingStrategy;
    if (api.active) {
      const res = await apiPost('select-strategy', { name: state.selectedStrategy });
      if (!res || res.conflict) {
        state.selectedStrategy = prev;
        return;
      }
    }
    populateStrategySelects();
    syncAllStatusUI();
    renderStrategies();
    showToast('Выбрана стратегия «' + state.selectedStrategy + '»');
  });
  $('btnStratApply').addEventListener('click', () => {
    if (!state.viewingStrategy) return;
    state.selectedStrategy = state.viewingStrategy;
    populateStrategySelects();
    toggleBypass(true);
  });
  $('btnStratFav').addEventListener('click', async () => {
    const s = state.strategies.find((x) => x.name === state.viewingStrategy);
    if (!s) return;
    const nextFav = !s.fav;
    if (api.active) {
      const res = await apiPost('set-favorite', { name: s.name, enabled: nextFav });
      if (!res || res.conflict) return;
      s.fav = typeof res.favorite === 'boolean' ? res.favorite : nextFav;
    } else {
      s.fav = nextFav;
    }
    populateStrategySelects();
    renderStrategies();
    showToast(s.fav ? 'Добавлено в избранное' : 'Убрано из избранного');
  });
  $('btnCloneStrategy').addEventListener('click', async () => {
    const src = state.strategies.find((x) => x.name === state.viewingStrategy);
    if (!src) return;
    if (api.active) {
      const res = await apiPost('duplicate-strategy', { name: src.name });
      if (res && res.name) {
        state.viewingStrategy = res.name;
        await refreshStrategiesFromApi();
        await refreshStateFromApi();
        showToast('Создана копия «' + res.name + '»');
      }
      return;
    }
    const copyName = src.name + ' (копия)';
    state.strategies.push({ ...src, name: copyName, fav: false, rules: [...src.rules] });
    state.viewingStrategy = copyName;
    populateStrategySelects();
    syncAllStatusUI();
    renderStrategies();
    showToast('Создана копия «' + copyName + '»');
  });
  $('btnCheckStrategies').addEventListener('click', async () => {
    if (api.active) {
      const res = await apiPost('check-strategies', {});
      if (res && !res.conflict) showToast('Проверка запускаемости стратегий запущена');
      return;
    }
    setBusy(true, 'Проверка стратегий…');
    setTimeout(() => {
      state.strategies.forEach((s, i) => { s.health = i === 14 ? 'error' : 'ok'; });
      setBusy(false);
      renderStrategies();
      showToast('Проверка запускаемости завершена');
    }, 600);
  });
  $('btnAddStrategy').addEventListener('click', async () => {
    if (api.active) {
      const res = await apiPost('import-strategy', {}, 'add-strategy', { label: 'Импорт стратегии (.bat)…' });
      if (res && res.state === 'done' && res.operation && res.operation.name) {
        state.viewingStrategy = res.operation.name;
        await refreshStrategiesFromApi();
        await refreshStateFromApi();
        showToast('Добавлена стратегия «' + res.operation.name + '»');
      }
      return;
    }
    openModal('Добавить свою стратегию (.bat)',
      '<label class="field-label" for="newStratName">Название стратегии</label>' +
      '<input type="text" class="input mb-12" id="newStratName" placeholder="например, my-isp-custom">' +
      '<label class="field-label" for="newStratArgs">Аргументы winws</label>' +
      '<textarea class="textarea mb-12" id="newStratArgs">--filter-tcp=443 --dpi-desync=fake,multisplit --dpi-desync-ttl=6</textarea>' +
      '<div class="row-end">' +
        '<button type="button" class="btn" id="cancelNewStrat">Отмена</button>' +
        '<button type="button" class="btn btn-primary" id="saveNewStrat">Сохранить</button>' +
      '</div>'
    );
    $('cancelNewStrat').addEventListener('click', closeModal);
    $('saveNewStrat').addEventListener('click', () => {
      const name = $('newStratName').value.trim();
      const args = $('newStratArgs').value.trim();
      if (!name) { showToast('Введите название стратегии'); return; }
      state.strategies.push({ name, sections: 2, args: args.split(/\s+/).length, fav: false, health: null, rules: ['1. Пользовательские аргументы: ' + (args || '--dpi-desync=fake')] });
      state.viewingStrategy = name;
      populateStrategySelects();
      syncAllStatusUI();
      renderStrategies();
      closeModal();
      showToast('Стратегия «' + name + '» добавлена');
    });
  });

  // Autopick
  $('autopickTargets').addEventListener('click', (e) => {
    const pill = e.target.closest('.toggle-pill');
    if (!pill || pill.disabled) return;
    const t = state.autopickTargets.find((x) => x.id === pill.dataset.tid);
    if (t) { t.on = !t.on; renderAutopickTargets(); }
  });
  $('chkAutopickStopEarly').addEventListener('change', async (e) => {
    if (api.active) {
      const res = await apiPost('set-app-settings', { values: { autopickStopEarly: e.target.checked } });
      if (!res || res.conflict) e.target.checked = !e.target.checked;
    }
  });
  if ($('chkAutopickAdaptive')) {
    $('chkAutopickAdaptive').addEventListener('change', (e) => {
      state.autopickAdaptive = e.target.checked;
    });
  }
  if ($('btnAiDnsToggle')) {
    $('btnAiDnsToggle').addEventListener('click', toggleAiDns);
  }

  async function refreshV112DashboardExtras() {
    if (!api.active) return;
    if (hasCap('get', 'ai-dns')) {
      const ad = await apiGet('ai-dns', false, { silent: true });
      if (ad) {
        state.aiDns.readable = Boolean(ad.readable);
        state.aiDns.enabled = Boolean(ad.enabled);
      }
    }
    if (hasCap('get', 'youtube-ws')) {
      const yw = await apiGet('youtube-ws', false, { silent: true });
      if (yw) {
        state.youtubeWs.mode = yw.mode || '';
        state.youtubeWs.modes = Array.isArray(yw.modes) ? yw.modes : [];
      }
    }
    if (hasCap('get', 'gaming-profiles')) {
      const gp = await apiGet('gaming-profiles', false, { silent: true });
      if (gp && Array.isArray(gp.presets)) state.gamingPresets = gp.presets;
    }
    syncAllStatusUI();
    renderProfiles();
  }

  async function toggleAiDns() {
    if (!state.aiDns.readable) {
      showToast('hosts недоступен — нужны права администратора');
      return;
    }
    const wanted = !state.aiDns.enabled;
    if (api.active && hasCap('post', 'set-ai-dns')) {
      setBusy(true, wanted ? 'Включение AI DNS…' : 'Отключение AI DNS…');
      try {
        const res = await apiPost('set-ai-dns', { enabled: wanted });
        if (res && res.operationId) {
          const op = await pollOperation(res.operationId, 'AI DNS…');
          if (op && op.state === 'done') {
            if (typeof op.enabled === 'boolean') state.aiDns.enabled = op.enabled;
            if (typeof op.entries === 'number') state.aiDns.entries = op.entries;
            if (Array.isArray(op.reached)) state.aiDns.reached = op.reached;
            showToast(state.aiDns.enabled ? 'AI DNS включён' : 'AI DNS отключён');
          } else if (op && op.state === 'cancelled') {
            showToast('Изменение AI DNS отменено');
          }
        }
      } finally {
        setBusy(false);
        await refreshV112DashboardExtras();
      }
      return;
    }
    state.aiDns.enabled = wanted;
    state.aiDns.entries = wanted ? 18 : 0;
    state.aiDns.reached = wanted ? ['chatgpt.com', 'claude.ai', 'gemini.google.com'] : [];
    syncAllStatusUI();
    showToast(wanted ? 'AI DNS включён (демо)' : 'AI DNS отключён (демо)');
  }

  async function setYoutubeWsMode(mode) {
    if (mode === state.youtubeWs.mode) return;
    if (api.active && hasCap('post', 'set-youtube-ws')) {
      setBusy(true, 'Смена режима YouTube WS…');
      try {
        const res = await apiPost('set-youtube-ws', { mode });
        if (res) {
          state.youtubeWs.mode = res.mode || mode;
          if (Array.isArray(res.modes)) state.youtubeWs.modes = res.modes;
          showToast(state.bypassOn ? `YouTube WS: ${state.youtubeWs.mode}. Перезапустите обход для применения` : `YouTube WS: ${state.youtubeWs.mode}`);
        }
      } finally {
        setBusy(false);
        syncAllStatusUI();
      }
      return;
    }
    state.youtubeWs.mode = mode;
    syncAllStatusUI();
    showToast(state.bypassOn ? `YouTube WS: ${mode}. Перезапустите обход для применения` : `YouTube WS: ${mode}`);
  }

  async function addGamingPreset(presetName) {
    if (api.active && hasCap('post', 'add-gaming-profile')) {
      setBusy(true, `Добавление профиля «${presetName}»…`);
      try {
        const res = await apiPost('add-gaming-profile', { name: presetName });
        await refreshProfilesFromApi();
        const savedName = (res && res.name) || presetName;
        showToast(`Профиль «${savedName}» добавлен (включается отдельно)`);
      } finally {
        setBusy(false);
      }
      return;
    }
    if (!state.profiles.some((p) => p.name === presetName)) {
      state.profiles.unshift({ name: presetName, active: false, summary: 'Готовый игровой профиль' });
    }
    renderProfiles();
    showToast(`Профиль «${presetName}» добавлен (включается отдельно)`);
  }
  $('btnAutopickHelp').addEventListener('click', () => {
    openModal('Как устроен подбор стратегии',
      '<div class="modal-text-stack">' +
        '<p><strong class="modal-strong">1. Базовый замер:</strong> сначала проверяется доступность сервисов без обхода, чтобы зафиксировать исходную блокировку.</p>' +
        '<p><strong class="modal-strong">2. Перебор:</strong> каждая стратегия поднимается и тестируется на выбранных сервисах (Discord проверяется через API, Gateway и медиа).</p>' +
        '<p><strong class="modal-strong">3. Ранжирование:</strong> приоритет отдаётся числу целиком заработавших сервисов, затем общему числу пройденных проверок.</p>' +
      '</div>'
    );
  });
  $('btnAutopickStart').addEventListener('click', () => {
    if (state.autopickRunning) stopAutopick(false);
    else startAutopick(false);
  });
  $('btnAutopickResume').addEventListener('click', () => startAutopick(true));
  $('btnAutopickApplyBest').addEventListener('click', async () => {
    if (!state.autopickBest) return;
    if (api.active) {
      const res = await apiPost('apply-autopick', {});
      if (!res || res.conflict) return;
      await refreshStateFromApi();
      showToast('Применена лучшая стратегия: ' + state.autopickBest);
      switchTab('dashboard');
      return;
    }
    state.selectedStrategy = state.autopickBest;
    populateStrategySelects();
    toggleBypass(true);
    switchTab('dashboard');
  });
  $('btnAutopickMerge').addEventListener('click', async () => {
    if (api.active) {
      const res = await apiPost('merge-strategies', {});
      if (res && !res.conflict) {
        await refreshStrategiesFromApi();
        await refreshStateFromApi();
        showToast('Сборка комбинированной стратегии запущена');
      }
      return;
    }
    const mergedName = 'general (MERGED)';
    if (!state.strategies.some((s) => s.name === mergedName)) {
      state.strategies.unshift({ name: mergedName, sections: 10, args: 112, fav: true, health: 'ok', rules: ['1. Собрано из лучших секций автоподбора'] });
      populateStrategySelects();
    }
    state.selectedStrategy = mergedName;
    populateStrategySelects();
    showToast('Собрана комбинированная стратегия «' + mergedName + '»');
  });
  $('btnAutopickAddMissing').addEventListener('click', () => {
    const target = state.lists['list-general-user.txt'];
    state.autopickUncovered.forEach((d) => { if (!target.includes(d)) target.push(d); });
    showToast('Непокрытые домены добавлены в пользовательский список');
  });
  $('btnAutopickCustom').addEventListener('click', async () => {
    if (api.active) {
      await apiPost('open-host-item', { item: 'probe-targets' }, 'autopick-targets');
      return;
    }
    openModal('Добавить свои цели',
      '<p class="muted mb-12">Укажите домены для проверки в автоподборе.</p>' +
      '<input type="text" class="input mb-12" id="customTargetHost" placeholder="например, twitch.tv">' +
      '<div class="row-end">' +
        '<button type="button" class="btn" id="cancelTarget">Отмена</button>' +
        '<button type="button" class="btn btn-primary" id="addTargetOk">Добавить</button>' +
      '</div>'
    );
    $('cancelTarget').addEventListener('click', closeModal);
    $('addTargetOk').addEventListener('click', () => {
      const host = $('customTargetHost').value.trim();
      if (!host) return;
      state.autopickTargets.push({ id: host, label: host, checks: 2, on: true });
      renderAutopickTargets();
      closeModal();
      showToast('Цель «' + host + '» добавлена');
    });
  });

  // Lists + "Файл" Dropdown
  $('listFileTabs').addEventListener('click', async (e) => {
    const btn = e.target.closest('.seg-tab');
    if (!btn) return;
    state.activeListKey = btn.dataset.list;
    await loadListFromApi(state.activeListKey);
  });
  $('listModeTabs').addEventListener('click', (e) => {
    const btn = e.target.closest('.seg-tab');
    if (!btn) return;
    if (state.listViewMode === 'text') {
      state.lists[state.activeListKey] = $('listTextarea').value.split('\n').map((s) => s.trim()).filter(Boolean);
    }
    state.listViewMode = btn.dataset.lmode;
    document.querySelectorAll('#listModeTabs .seg-tab').forEach((b) => b.classList.toggle('active', b === btn));
    renderLists();
  });
  function addListEntry() {
    const inp = $('listAddInput');
    const val = inp.value.trim().replace(/^https?:\/\//i, '').split('/')[0];
    if (!val) return;
    const arr = state.lists[state.activeListKey] || (state.lists[state.activeListKey] = []);
    if (!arr.includes(val)) arr.push(val);
    inp.value = '';
    renderLists();
  }
  $('btnListAdd').addEventListener('click', addListEntry);
  $('listAddInput').addEventListener('keydown', (e) => { if (e.key === 'Enter') addListEntry(); });
  $('listTextarea').addEventListener('input', () => {
    state.lists[state.activeListKey] = $('listTextarea').value.split('\n').map((s) => s.trim()).filter(Boolean);
    const inv = state.lists[state.activeListKey].filter((x) => !isValidEntry(x, state.activeListKey)).length;
    $('listCountLabel').textContent = 'Записей: ' + state.lists[state.activeListKey].length;
    $('listInvalidChip').classList.toggle('hidden', inv === 0);
    $('listInvalidChip').textContent = 'Невалидных строк: ' + inv;
  });
  $('listTagsBox').addEventListener('click', (e) => {
    const del = e.target.closest('[data-del-tag]');
    if (!del) return;
    state.lists[state.activeListKey].splice(Number(del.dataset.delTag), 1);
    renderLists();
  });
  $('btnListSave').addEventListener('click', async () => {
    if (state.listViewMode === 'text') {
      state.lists[state.activeListKey] = $('listTextarea').value.split('\n').map((s) => s.trim()).filter(Boolean);
    }
    const entries = state.lists[state.activeListKey];
    if (api.active) {
      const res = await apiPost('save-list', { id: state.activeListKey, entries });
      if (!res || res.conflict) return;
      if (Array.isArray(res.entries)) state.lists[state.activeListKey] = res.entries;
      state.listsInvalidCounts[state.activeListKey] = res.invalidCount || 0;
    }
    state.listsSavedBackup[state.activeListKey] = [...state.lists[state.activeListKey]];
    renderLists();
    addLog('app', 'Список «' + state.activeListKey + '» сохранён.');
    showToast('Список сохранён');
  });
  $('btnListReset').addEventListener('click', () => {
    state.lists[state.activeListKey] = [...(state.listsSavedBackup[state.activeListKey] || [])];
    renderLists();
    showToast('Правки отменены');
  });
  $('btnListCatalog').addEventListener('click', openCommunityCatalogModal);

  const listDropdown = $('listFileDropdown');
  $('btnListFileMenu').addEventListener('click', (e) => {
    e.stopPropagation();
    const isOpen = listDropdown.classList.toggle('open');
    $('btnListFileMenu').setAttribute('aria-expanded', String(isOpen));
  });
  $('menuListImport').addEventListener('click', async () => {
    listDropdown.classList.remove('open');
    if (api.active) {
      const res = await apiPost('transfer-list', { id: state.activeListKey, direction: 'import' }, 'import-list', { label: 'Импорт списка…' });
      if (res && res.state === 'done' && res.operation && Array.isArray(res.operation.entries)) {
        const target = state.lists[state.activeListKey] || (state.lists[state.activeListKey] = []);
        let added = 0;
        res.operation.entries.forEach((entry) => {
          if (!target.includes(entry)) { target.push(entry); added++; }
        });
        renderLists();
        const inv = Array.isArray(res.operation.invalid) ? res.operation.invalid.length : 0;
        showToast('Добавлено: ' + added + (inv ? (', пропущено некорректных: ' + inv) : '') + '. Нажмите «Сохранить»');
      }
    } else {
      showToast('Импорт из файла открывает системный диалог в WebView2');
    }
  });
  $('menuListExport').addEventListener('click', async () => {
    listDropdown.classList.remove('open');
    if (api.active) {
      const res = await apiPost('transfer-list', { id: state.activeListKey, direction: 'export' }, 'export-list', { label: 'Экспорт списка…' });
      if (res && res.state === 'done') {
        const cnt = res.operation && res.operation.count != null ? (' (' + res.operation.count + ' записей)') : '';
        showToast('Список сохранён в файл' + cnt);
      }
    } else {
      copyText((state.lists[state.activeListKey] || []).join('\n'), 'Список скопирован в буфер (экспорт)');
    }
  });
  $('menuListImportFolder').addEventListener('click', async () => {
    listDropdown.classList.remove('open');
    if (api.active) await apiPost('native-command', { command: 'import-list' }, 'import-list', { fallbackSection: 'lists' });
    else showToast('Импорт из другой папки zapret доступен в настольном приложении');
  });

  // Profiles
  $('btnProfilesHow').addEventListener('click', () => {
    openModal('Как работают профили', '<p class="muted">winws не фильтрует трафик по имени .exe напрямую, поэтому ZapretXmel записывает сетевые обращения выбранной программы и создаёт отдельный точечный фильтр по её портам и адресам.</p>');
  });
  $('btnRefreshRecordApps').addEventListener('click', async () => {
    if (api.active) {
      const res = await apiGet('record-apps');
      if (res && Array.isArray(res.apps)) state.recordApps = res.apps;
    }
    renderRecordApps();
    showToast('Список запущенных приложений обновлён');
  });
  $('btnProfileRecord').addEventListener('click', async () => {
    const btn = $('btnProfileRecord');
    const cancelBtn = $('btnProfileCancelRecord');
    const st = $('profileRecordStatus');
    const appId = $('profileProcessSelect').value;
    const minHits = Math.max(1, Math.min(20, Number($('profileThreshold').value) || 2));
    const appObj = state.recordApps.find((a) => a.id === appId);
    const appTitle = appObj ? (appObj.title || appObj.executable) : 'приложение';

    if (!state.recording) {
      if (!appId) { showToast('Выберите запущенное приложение'); return; }
      if (api.active) {
        const res = await apiPost('start-profile-record', { id: appId }, undefined, { label: 'Запуск записи профиля…' });
        if (!res || res.state !== 'done') return;
      }
      state.recording = true;
      state.recordPoints = 0;
      btn.textContent = 'Остановить и сохранить';
      cancelBtn.classList.remove('hidden');
      st.textContent = 'Записываю ' + appTitle + '… пойманных точек: 0';
      state.recordTimer = setInterval(async () => {
        if (api.active) {
          const r = await apiGet('profile-record', false, { silent: true });
          if (r) {
            if (typeof r.points === 'number') state.recordPoints = r.points;
            if (r.error) {
              showToast(r.error);
              clearInterval(state.recordTimer);
              state.recording = false;
              btn.textContent = 'Начать запись';
            }
          }
        } else {
          state.recordPoints += Math.floor(Math.random() * 3) + 1;
        }
        st.textContent = 'Записываю ' + appTitle + '… пойманных точек: ' + state.recordPoints;
      }, 800);
    } else {
      const customName = $('profileNewName').value.trim() || (appObj ? appObj.executable.replace(/\.exe$/i, '') : 'Новый профиль');
      if (api.active) {
        const res = await apiPost('save-profile-record', { name: customName, minHits });
        if (!res || res.conflict) return;
        clearInterval(state.recordTimer);
        state.recording = false;
        btn.textContent = 'Начать запись';
        cancelBtn.classList.add('hidden');
        $('profileNewName').value = '';
        st.textContent = 'Профиль «' + customName + '» сохранён (точек: ' + state.recordPoints + ').';
        await refreshProfilesFromApi();
        showToast('Профиль «' + customName + '» сохранён');
        return;
      }
      clearInterval(state.recordTimer);
      state.recording = false;
      btn.textContent = 'Начать запись';
      cancelBtn.classList.add('hidden');
      state.profiles.unshift({
        name: customName,
        addresses: ['162.159.130.233'],
        tcpPorts: [443],
        udpPorts: [3478],
        hasApplication: true,
        active: false,
        autoStart: true,
        summary: 'адресов 1, TCP-портов 1, UDP-портов 1'
      });
      $('profileNewName').value = '';
      st.textContent = 'Профиль «' + customName + '» сохранён (точек: ' + state.recordPoints + ').';
      renderProfiles();
      showToast('Профиль «' + customName + '» сохранён');
    }
  });
  $('btnProfileCancelRecord').addEventListener('click', async () => {
    clearInterval(state.recordTimer);
    state.recording = false;
    $('btnProfileRecord').textContent = 'Начать запись';
    $('btnProfileCancelRecord').classList.add('hidden');
    $('profileRecordStatus').textContent = 'Запись отменена.';
    if (api.active) await apiPost('cancel-profile-record', {});
    showToast('Запись профиля отменена');
  });
  $('btnProfileManual').addEventListener('click', () => openProfileEditorModal(null));
  $('profilesList').addEventListener('click', async (e) => {
    const tgl = e.target.closest('[data-prof-toggle]');
    if (tgl) {
      const p = state.profiles.find((x) => x.name === tgl.dataset.profToggle);
      if (!p) return;
      const nextActive = !p.active;
      if (api.active) {
        const res = await apiPost('set-profile', { name: p.name, enabled: nextActive });
        if (!res || res.conflict) return;
        await refreshProfilesFromApi();
        await refreshOverviewFromApi();
      } else {
        p.active = nextActive;
        renderProfiles();
        syncAllStatusUI();
      }
      showToast(nextActive ? 'Профиль «' + p.name + '» включён' : 'Профиль «' + p.name + '» остановлен');
      return;
    }
    const ed = e.target.closest('[data-prof-edit]');
    if (ed && !ed.disabled) {
      openProfileEditorModal(ed.dataset.profEdit);
      return;
    }
    const del = e.target.closest('[data-prof-del]');
    if (del && !del.disabled) {
      const p = state.profiles.find((x) => x.name === del.dataset.profDel);
      if (!p || p.active) return;
      if (api.active) {
        const res = await apiPost('remove-profile', { name: p.name }, undefined, { label: 'Удаление профиля…' });
        if (!res || res.state !== 'done') return;
        await refreshProfilesFromApi();
      } else {
        state.profiles = state.profiles.filter((x) => x.name !== p.name);
        renderProfiles();
      }
      syncAllStatusUI();
      showToast('Профиль «' + p.name + '» удалён');
    }
  });
  $('profilesList').addEventListener('change', async (e) => {
    const chk = e.target.closest('[data-prof-auto]');
    if (!chk) return;
    const p = state.profiles.find((x) => x.name === chk.dataset.profAuto);
    if (!p) return;
    const nextAuto = chk.checked;
    if (api.active) {
      const full = await apiPost('read-profile', { name: p.name });
      if (!full || full.conflict) { chk.checked = !nextAuto; return; }
      const saved = await apiPost('save-profile', {
        name: full.name,
        create: false,
        addresses: full.addresses,
        tcpPorts: full.tcpPorts,
        udpPorts: full.udpPorts,
        autoStart: nextAuto
      });
      if (!saved || saved.conflict) { chk.checked = !nextAuto; return; }
      await refreshProfilesFromApi();
    } else {
      p.autoStart = nextAuto;
    }
    showToast(nextAuto ? 'Автозапуск профиля включён' : 'Автозапуск профиля выключен');
  });

  // Telegram
  $('tgSubTabs').addEventListener('click', (e) => {
    const btn = e.target.closest('.seg-tab');
    if (!btn) return;
    document.querySelectorAll('#tgSubTabs .seg-tab').forEach((b) => b.classList.toggle('active', b === btn));
    const isProxy = btn.dataset.tpanel === 'proxy';
    $('tgPanel-proxy').classList.toggle('hidden', !isProxy);
    $('tgPanel-config').classList.toggle('hidden', isProxy);
  });
  $('btnTgPrimary').addEventListener('click', cycleTelegram);
  $('btnTgReinstall').addEventListener('click', async () => {
    if (api.active) await apiPost('install-component', { component: 'proxy' });
    else showToast('Переустановка tg-ws-proxy доступна в ZapretXmel');
  });
  $('btnTgNoTlsQuick').addEventListener('click', async () => {
    $('tgNoTls').checked = true;
    if (api.active) {
      const res = await apiPost('set-proxy-settings', { values: { no_secure: true } });
      if (!res || res.conflict) return;
      await refreshProxySettingsFromApi();
    }
    showToast('Режим «Без TLS» включён, прокси перезапущен');
  });
  $('btnTgOpenLink').addEventListener('click', async () => {
    if (api.active) await apiPost('open-proxy-link', {});
    showToast('Запрос на открытие прокси отправлен в Telegram');
  });
  $('btnTgCopyLink').addEventListener('click', () => {
    if (api.active) {
      showToast('Секрет прокси скрыт от оболочки. Нажмите «Открыть в Telegram».');
      return;
    }
    copyText('tg://proxy?server=127.0.0.1&port=' + ($('tgPort').value || '1443') + '&secret=demo', 'Ссылка на прокси скопирована');
  });
  $('btnTgNewKey').addEventListener('click', async () => {
    if (api.active) await apiPost('rotate-proxy-key', {});
    else showToast('Сгенерирован новый ключ прокси');
  });
  $('tgCfUserDomainOn').addEventListener('change', (e) => { $('tgCfUserDomain').disabled = !e.target.checked; });
  $('tgCfWorkerOn').addEventListener('change', (e) => { $('tgCfWorkerDomain').disabled = !e.target.checked; });
  $('btnTgSaveCfg').addEventListener('click', async () => {
    const userOn = $('tgCfUserDomainOn').checked;
    const workerOn = $('tgCfWorkerOn').checked;
    const userDomains = $('tgCfUserDomain').value.split(/[,\s]+/).map((s) => s.trim()).filter(Boolean);
    const workerDomains = $('tgCfWorkerDomain').value.split(/[,\s]+/).map((s) => s.trim()).filter(Boolean);
    const values = {
      port: Number($('tgPort').value) || 1443,
      buf_kb: Number($('tgBufKb').value) || 256,
      pool_size: Number($('tgPoolSize').value),
      log_max_mb: Number($('tgLogMaxMb').value) || 5,
      dc_ip: $('tgDcIp').value.split('\n').map((s) => s.trim()).filter(Boolean),
      cfproxy: $('tgCfFallback').checked,
      h2: $('tgHttp2').checked,
      no_secure: $('tgNoTls').checked,
      cfproxy_user_domain_enabled: userOn,
      cfproxy_user_domain: userDomains,
      cfproxy_worker_enabled: workerOn,
      cfproxy_worker_domain: workerDomains,
      verbose: $('tgVerbose').checked
    };
    if (api.active) {
      const res = await apiPost('set-proxy-settings', { values });
      if (!res || res.conflict) return;
      await refreshProxySettingsFromApi();
    }
    $('tgDetailAddr').textContent = '127.0.0.1:' + values.port;
    showToast('Настройки прокси сохранены');
  });
  $('btnTgResetCfg').addEventListener('click', () => {
    $('tgPort').value = '1443';
    $('tgBufKb').value = '256';
    $('tgPoolSize').value = '4';
    $('tgLogMaxMb').value = '5';
    $('tgDcIp').value = '2:149.154.167.220\n4:149.154.167.220';
    $('tgCfFallback').checked = true;
    $('tgHttp2').checked = true;
    $('tgNoTls').checked = false;
    $('tgCfUserDomainOn').checked = false;
    $('tgCfUserDomain').value = '';
    $('tgCfUserDomain').disabled = true;
    $('tgCfWorkerOn').checked = false;
    $('tgCfWorkerDomain').value = '';
    $('tgCfWorkerDomain').disabled = true;
    $('tgVerbose').checked = false;
    showToast('Подставлены значения по умолчанию (нажмите «Сохранить»)');
  });

  // Diagnostics
  function renderDiagnosticsResult(findings, failed) {
    if (failed) {
      $('diagTopStatus').textContent = 'Проверка завершилась с ошибкой';
      $('diagProblems').innerHTML = '<div class="chip err">Не удалось выполнить диагностику</div>';
      $('diagPassedDetails').classList.add('hidden');
      return;
    }
    const items = Array.isArray(findings) ? findings : [];
    const problems = items.filter((f) => f.severity === 'error' || f.severity === 'warning' || f.severity === 'warn');
    const passed = items.filter((f) => f.severity !== 'error' && f.severity !== 'warning' && f.severity !== 'warn');

    $('diagTopStatus').textContent = 'Проверка завершена';
    if (!problems.length) {
      $('diagProblems').innerHTML = '<div class="chip ok">Критичных проблем не обнаружено</div>';
    } else {
      $('diagProblems').innerHTML = problems.map((pr) => (
        '<div class="diag-item">' +
          '<div class="diag-item-info"><div class="switch-title">' + escapeHtml(pr.title) + '</div></div>' +
          '<span class="chip ' + (pr.severity === 'error' ? 'err' : 'warn') + '">' + (pr.severity === 'error' ? 'ОШИБКА' : 'ПРЕДУПРЕЖДЕНИЕ') + '</span>' +
        '</div>'
      )).join('');
    }
    $('diagPassedSummary').textContent = 'Всё в порядке · ' + passed.length;
    $('diagPassedList').textContent = passed.map((x) => '✓ ' + (x.title || x.id)).join('\n') || 'Нет записей';
    $('diagPassedDetails').classList.toggle('hidden', passed.length === 0);
  }

  $('btnDiagRun').addEventListener('click', async () => {
    $('diagTopStatus').textContent = 'Проверяю систему…';
    if (api.active) {
      setBusy(true, 'Диагностика…');
      try {
        const req = await apiPost('run-diagnostics', {});
        if (!req || req.conflict) return;
        while (api.active) {
          await sleep(600);
          const st = await apiGet('diagnostics', false, { silent: true });
          if (!st) break;
          if (!st.running) {
            renderDiagnosticsResult(st.findings, st.failed);
            break;
          }
        }
      } finally {
        setBusy(false);
      }
      return;
    }

    setBusy(true, 'Диагностика…');
    setTimeout(() => {
      setBusy(false);
      $('diagTopStatus').textContent = 'Проверка завершена';
      const problems = [];
      if (!state.bypassOn) {
        problems.push({ level: 'warn', title: 'Служба обхода не запущена', desc: 'Обход сейчас выключен — трафик идёт напрямую.', fixable: true });
      }
      const passed = [
        'Права администратора: подтверждены',
        'Драйвер WinDivert64.sys: подпись верна',
        'Конфликтующие программы (GoodbyeDPI): не найдены',
        'Путь к папке программы: без кириллицы',
        'Базовый фильтр (BFE): запущен'
      ];
      if (!problems.length) {
        $('diagProblems').innerHTML = '<div class="chip ok">Критичных проблем не обнаружено</div>';
      } else {
        $('diagProblems').innerHTML = problems.map((pr, idx) => (
          '<div class="diag-item">' +
            '<div class="diag-item-info"><div class="switch-title">' + escapeHtml(pr.title) + '</div><div class="muted">' + escapeHtml(pr.desc) + '</div></div>' +
            '<div class="row">' +
              '<span class="chip ' + (pr.level === 'err' ? 'err' : 'warn') + '">' + (pr.level === 'err' ? 'ОШИБКА' : 'ПРЕДУПРЕЖДЕНИЕ') + '</span>' +
              '<button type="button" class="btn btn-sm" data-diag-info="' + idx + '">Подробности</button>' +
              (pr.fixable ? '<button type="button" class="btn btn-sm btn-primary" data-diag-fix="' + idx + '">Исправить</button>' : '') +
            '</div>' +
          '</div>'
        )).join('');
      }
      $('diagPassedSummary').textContent = 'Всё в порядке · ' + passed.length;
      $('diagPassedList').textContent = passed.map((x) => '✓ ' + x).join('\n');
      $('diagPassedDetails').classList.remove('hidden');
      addLog('app', 'Системная диагностика завершена.');
    }, 450);
  });
  $('diagProblems').addEventListener('click', (e) => {
    if (e.target.closest('[data-diag-info]')) {
      openModal('Подробности проверки', '<p class="muted">Служба Windows (zapret) отсутствует или остановлена. Нажмите «Исправить», чтобы запустить выбранную стратегию.</p>');
    } else if (e.target.closest('[data-diag-fix]')) {
      toggleBypass(true);
      $('btnDiagRun').click();
    }
  });
  $('btnDiagAi').addEventListener('click', openAiDiagnosticsModal);

  document.querySelectorAll('[data-net-tool]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const tool = btn.dataset.netTool;
      const host = $('diagHostInput').value.trim();
      const out = $('diagNetOutput');
      out.textContent = 'Выполняю ' + tool + (host ? (' для ' + host) : '') + '…';

      if (api.active) {
        setBusy(true, 'Сетевая проверка…');
        try {
          const req = await apiPost('run-network-diagnostics', { action: tool, host });
          if (!req || req.conflict) return;
          while (api.active) {
            await sleep(550);
            const st = await apiGet('network-diagnostics', false, { silent: true });
            if (!st) break;
            if (st.result) out.textContent = st.result;
            if (!st.running) break;
          }
        } finally {
          setBusy(false);
        }
        return;
      }

      const demoHost = host || 'youtube.com';
      const map = {
        'flush-dns': 'ipconfig /flushdns\nКэш сопоставителя DNS успешно очищен.',
        'dns': 'Проверка подмены DNS для ' + demoHost + ':\nСистемный DNS: 142.250.74.46\nDoH Cloudflare: 142.250.74.46\nИтог: подмены DNS не обнаружено.',
        'connection': 'Послойная проверка ' + demoHost + ':\n[1] DNS: OK (14 мс)\n[2] TCP 443: OK (26 мс)\n[3] TLS ClientHello: ' + (state.bypassOn ? 'OK (обход сработал)' : 'RST от ТСПУ'),
        'trace': 'Трассировка до ' + demoHost + ':\n 1   2 ms   192.168.1.1\n 2  11 ms   10.240.0.1\n 3  28 ms   142.250.74.46',
        'mtu': 'Поиск оптимального MTU до ' + demoHost + ':\nПакет 1472 байт (DF=1): ответ получен.\nРекомендуемый MTU: 1500.'
      };
      setTimeout(() => { out.textContent = map[tool] || 'Готово'; }, 250);
    });
  });

  $('btnClearDiscordCache').addEventListener('click', async () => {
    if (api.active) {
      const res = await apiPost('clear-discord-cache', {}, 'clear-discord-cache', { label: 'Очистка кеша Discord…' });
      if (res && res.state === 'done' && res.operation) {
        const op = res.operation;
        const lines = [op.title + ': ' + op.verdict, op.detail, ...(op.lines || [])].filter(Boolean);
        $('diagNetOutput').textContent = lines.join('\n\n');
        showToast(op.verdict || 'Кеш Discord очищен');
      }
      return;
    }
    $('diagNetOutput').textContent = 'Кеш Discord очищен (Cache, Code Cache, GPUCache).';
    showToast('Кеш Discord очищен');
  });

  // Updates
  state.updTarget = 'core';
  async function runCheckUpdates() {
    if (api.active) {
      setBusy(true, 'Проверка обновлений…');
      try {
        const req = await apiPost('check-updates', {});
        if (!req || req.conflict) return;
        while (api.active) {
          await sleep(600);
          const st = await apiGet('updates', false, { silent: true });
          if (!st) break;
          if (!st.checking) {
            state.availableUpdates = Array.isArray(st.updates) ? st.updates : [];
            state.stagedVersion = st.stagedVersion || '';
            renderUpdatesUI();
            showToast(state.availableUpdates.length ? ('Найдено обновлений: ' + state.availableUpdates.length) : 'Все компоненты актуальны');
            break;
          }
        }
      } finally {
        setBusy(false);
      }
      return;
    }

    const nextVer = state.updTarget === 'core' ? '1.10.4' : '0.4.3';
    $('updAvailVer').textContent = nextVer;
    $('btnUpdInstallCore').disabled = false;
    $('updReleaseNotes').textContent = state.updTarget === 'core'
      ? 'Flowseal zapret 1.10.4:\n• Обновлены стратегии ALT12–ALT13\n• Актуализированы list-general.txt и ipset-all.txt'
      : 'tg-ws-proxy 0.4.3:\n• Улучшена стабильность HTTP/2 медиа\n• Исправлен переподхват Cloudflare Worker';
    state.updateAvailable = true;
    state.updateBannerDismissed = false;
    syncAllStatusUI();
    showToast('Доступна версия ' + nextVer);
  }

  $('btnUpdWhatsNew').addEventListener('click', openWhatsNewModal);
  $('btnUpdCheckApp').addEventListener('click', runCheckUpdates);
  $('btnUpdRestart').addEventListener('click', async () => {
    if (api.active) {
      if (state.stagedVersion) {
        await apiPost('restart-for-update', {}, undefined, { label: 'Перезапуск ZapretXmel…' });
      } else {
        const res = await apiPost('start-update', { component: 'app' }, undefined, { label: 'Обновление программы…' });
        if (res && res.state === 'done' && res.operation && res.operation.restartRequired) {
          await refreshMaintenanceFromApi();
          showToast('Обновление готово — нажмите «Перезапустить для обновления»');
        }
      }
      return;
    }
    showToast('Запущено обновление программы…');
  });

  async function saveUpdatePolicyFromCheckboxes(revertEl, prevChecked) {
    const ignored = new Set(state.updatePolicy.ignoredUpdates || []);
    if ($('chkIgnoreAppUpd').checked) ignored.add('app');
    else ignored.delete('app');
    if ($('chkIgnoreSourceUpd').checked) ignored.add(state.updTarget);
    else ignored.delete(state.updTarget);

    const payload = {
      autoUpdate: $('chkAutoUpdate').checked,
      testingBuilds: $('chkTestingBuilds').checked,
      ignoredUpdates: Array.from(ignored)
    };
    if (api.active) {
      const res = await apiPost('set-update-policy', payload, undefined, { label: 'Сохранение политики обновлений…' });
      if (!res || res.state !== 'done') {
        if (revertEl) revertEl.checked = prevChecked;
        return;
      }
      await refreshMaintenanceFromApi();
    } else {
      state.updatePolicy = payload;
    }
    showToast('Политика обновлений сохранена');
  }

  ['chkIgnoreAppUpd', 'chkIgnoreSourceUpd', 'chkTestingBuilds', 'chkAutoUpdate'].forEach((id) => {
    $(id).addEventListener('change', (e) => {
      saveUpdatePolicyFromCheckboxes(e.target, !e.target.checked);
    });
  });

  $('updCoreTabs').addEventListener('click', (e) => {
    const btn = e.target.closest('.seg-tab');
    if (!btn) return;
    state.updTarget = btn.dataset.utab;
    document.querySelectorAll('#updCoreTabs .seg-tab').forEach((b) => b.classList.toggle('active', b === btn));
    $('chkIgnoreSourceLabel').textContent = state.updTarget === 'core'
      ? 'Не напоминать об обновлениях ядра'
      : 'Не напоминать об обновлениях прокси';
    $('chkIgnoreSourceUpd').checked = (state.updatePolicy.ignoredUpdates || []).includes(state.updTarget);
    renderUpdatesUI();
  });

  $('btnUpdCheckCore').addEventListener('click', runCheckUpdates);
  $('btnUpdInstallCore').addEventListener('click', async () => {
    if (api.active) {
      const res = await apiPost('start-update', { component: state.updTarget }, undefined, { label: 'Установка обновления…' });
      if (res && res.state === 'done') {
        await Promise.all([refreshStateFromApi(), refreshOverviewFromApi(), refreshMaintenanceFromApi()]);
        showToast('Обновление установлено' + (res.operation && res.operation.version ? (' (' + res.operation.version + ')') : ''));
      }
      return;
    }
    setBusy(true, 'Обновление…');
    setTimeout(() => {
      setBusy(false);
      if (state.updTarget === 'core') state.coreVersion = '1.10.4';
      else state.proxyVersion = '0.4.3';
      $('updInstalledVer').textContent = state.updTarget === 'core' ? state.coreVersion : state.proxyVersion;
      $('btnUpdInstallCore').disabled = true;
      state.updateAvailable = false;
      syncAllStatusUI();
      showToast('Обновление установлено');
    }, 450);
  });

  $('btnUpdRollback').addEventListener('click', async () => {
    const backupId = $('updBackupSelect').value;
    if (!backupId) return;
    if (api.active) {
      const res = await apiPost('rollback-core', { id: backupId }, undefined, { label: 'Откат ядра…' });
      if (res && res.state === 'done') {
        await Promise.all([refreshStateFromApi(), refreshOverviewFromApi(), refreshMaintenanceFromApi()]);
        showToast('Выполнен откат ядра до ' + (res.operation && res.operation.version ? res.operation.version : backupId));
      }
      return;
    }
    state.coreVersion = backupId;
    $('updInstalledVer').textContent = backupId;
    syncAllStatusUI();
    showToast('Выполнен откат ядра до ' + backupId);
  });

  $('btnUpdIpset').addEventListener('click', async () => {
    if (api.active) {
      const res = await apiPost('refresh-ipset', {}, undefined, { label: 'Скачивание списка IP-адресов…' });
      if (res && res.state === 'done') {
        await refreshMaintenanceFromApi();
        showToast('Список IP-адресов обновлён');
      }
      return;
    }
    $('updIpsetCount').textContent = '33412 адресов, обновлён сегодня';
    showToast('Список IP-адресов обновлён');
  });

  $('btnUpdShowFile').addEventListener('click', () => {
    openModal('ipset-all.txt (фрагмент)', '<div class="code-well code-well-sm">104.16.0.0/13\n162.159.128.0/17\n172.64.0.0/13\n188.114.96.0/22\n... всего 33 048 записей</div>');
  });

  $('btnHostsWrite').addEventListener('click', async () => {
    if (api.active) {
      const res = await apiPost('set-hosts', { enabled: true }, undefined, { label: 'Обновление файла hosts…' });
      if (res && res.state === 'done' && res.operation && res.operation.hosts) {
        renderMaintenanceUI({ hosts: res.operation.hosts });
        showToast('Секция Flowseal записана в hosts');
      }
      return;
    }
    state.hostsWritten = true;
    $('updHostsState').textContent = 'записана (бэкап создан)';
    showToast('Секция Flowseal записана в hosts');
  });
  $('btnHostsClear').addEventListener('click', async () => {
    if (api.active) {
      const res = await apiPost('set-hosts', { enabled: false }, undefined, { label: 'Удаление секции из hosts…' });
      if (res && res.state === 'done' && res.operation && res.operation.hosts) {
        renderMaintenanceUI({ hosts: res.operation.hosts });
        showToast('Секция убрана из hosts');
      }
      return;
    }
    state.hostsWritten = false;
    $('updHostsState').textContent = 'не записана';
    showToast('Секция убрана из hosts');
  });

  // Settings (All 6 Tabs)
  $('settingsSubTabs').addEventListener('click', (e) => {
    const btn = e.target.closest('.seg-tab');
    if (!btn) return;
    document.querySelectorAll('#settingsSubTabs .seg-tab').forEach((b) => b.classList.toggle('active', b === btn));
    ['launch', 'look', 'checks', 'bundle', 'files', 'uninstall'].forEach((p) => {
      $('settingsPanel-' + p).classList.toggle('hidden', p !== btn.dataset.spanel);
    });
  });

  // 9.1 Launch
  $('runModeSelect').addEventListener('change', async (e) => {
    const prev = state.runMode;
    const next = e.target.value;
    if (api.active) {
      const res = await apiPost('set-run-mode', { mode: next });
      if (!res || res.conflict) {
        e.target.value = prev;
        return;
      }
    }
    state.runMode = next;
    $('runModeHint').textContent = state.runMode === 'service'
      ? 'Служба Windows запускается автоматически до входа в систему и работает в фоне.'
      : 'Обычный процесс позволяет видеть живой вывод winws в разделе «Логи».';
    syncAllStatusUI();
  });

  $('chkAutostart').addEventListener('change', async (e) => {
    const next = e.target.checked;
    if (api.active) {
      const res = await apiPost('set-windows-autostart', { enabled: next }, undefined, { label: 'Настройка автозапуска Windows…' });
      if (!res || res.state !== 'done') {
        e.target.checked = !next;
        return;
      }
    }
    showToast(next ? 'Автозапуск Windows включён' : 'Автозапуск Windows выключен');
  });

  ['chkAutoBypass', 'chkAutoTg', 'chkStartMinimized', 'chkMinTray'].forEach((id) => {
    $(id).addEventListener('change', async (e) => {
      if (api.active) {
        const res = await apiPost('set-app-settings', {
          values: {
            startBypassOnLaunch: $('chkAutoBypass').checked,
            startProxyOnLaunch: $('chkAutoTg').checked,
            startMinimized: $('chkStartMinimized').checked,
            minimizeToTray: $('chkMinTray').checked
          }
        });
        if (!res || res.conflict) {
          e.target.checked = !e.target.checked;
          return;
        }
      }
      showToast('Настройки запуска сохранены');
    });
  });

  // 9.2 Look
  $('themeModeSelect').addEventListener('change', async (e) => {
    const val = e.target.value;
    applyTheme(state.subtheme, val, true);
    if (api.active) {
      await apiPost('set-appearance', { values: { theme: val } });
    }
  });
  $('btnOpenShellsCatalog').addEventListener('click', () => {
    if (api.active) apiPost('open-host-item', { item: 'shells' }, 'community-shells');
    else showToast('Каталог оболочек сообщества: github.com/igorxmel/ZapretXmel/tree/community-ui');
  });
  $('trayStyleSelect').addEventListener('change', async (e) => {
    if (api.active) {
      const res = await apiPost('set-tray-style', { style: e.target.value });
      if (!res || res.conflict) { await refreshSettingsFromApi(); return; }
    }
    showToast('Значок в трее обновлён');
  });
  $('uiScaleSelect').addEventListener('change', async (e) => {
    const numVal = Number(e.target.value);
    if (api.active) {
      const res = await apiPost('set-ui-scale', { scale: numVal }, undefined, { label: 'Применение масштаба…' });
      if (!res || res.state !== 'done') {
        e.target.value = String(state.uiScale);
        return;
      }
      state.uiScale = numVal;
      return;
    }
    state.uiScale = numVal;
    document.documentElement.style.fontSize = numVal === 0 ? '' : (Math.round(14 * numVal) + 'px');
    showToast('Масштаб интерфейса: ' + (numVal === 0 ? 'Как в Windows' : Math.round(numVal * 100) + '%'));
  });
  $('cardStyleSelect').addEventListener('change', async (e) => {
    state.cardStyle = e.target.value;
    document.body.setAttribute('data-cardstyle', state.cardStyle);
    if (api.active) await apiPost('set-appearance', { values: { cardStyle: state.cardStyle } });
  });
  $('btnApplyFont').addEventListener('click', async () => {
    const preset = $('fontPresetSelect').value;
    const custom = $('customFontInput').value.trim();
    const fontName = preset === 'custom' ? custom : (custom || preset);
    if (api.active) {
      const res = await apiPost('set-font', { family: fontName });
      if (!res || res.conflict) return;
    }
    if (fontName) {
      document.documentElement.style.setProperty('--font-sans', '"' + fontName + '", "Segoe UI", system-ui, sans-serif');
      showToast('Применён шрифт: ' + fontName);
    } else {
      document.documentElement.style.removeProperty('--font-sans');
      showToast('Восстановлен системный шрифт');
    }
  });
  $('subthemeGrid').addEventListener('click', (e) => {
    const card = e.target.closest('.subtheme-card');
    if (!card) return;
    applyTheme(card.dataset.subthemeVal, state.themePref, true);
    showToast('Подтема: ' + SUBTHEME_NAMES[card.dataset.subthemeVal]);
  });
  $('chkAnimations').addEventListener('change', async (e) => {
    state.animations = e.target.checked;
    document.body.classList.toggle('no-anim', !state.animations);
    if (api.active) await apiPost('set-appearance', { values: { animations: state.animations } });
  });
  $('chkSmoothPages').addEventListener('change', async (e) => {
    state.smoothPages = e.target.checked;
    document.body.classList.toggle('no-smooth-pages', !state.smoothPages);
    if (api.active) await apiPost('set-appearance', { values: { smoothPages: state.smoothPages } });
  });
  $('chkFloatingToasts').addEventListener('change', async (e) => {
    state.floatingToasts = e.target.checked;
    if (api.active) await apiPost('set-appearance', { values: { floatingToasts: state.floatingToasts } });
  });

  // 9.3 Checks
  $('btnSaveChecks').addEventListener('click', async () => {
    const values = {
      watchEnabled: $('chkWatchEnabled').checked,
      watchIntervalMinutes: Math.max(1, Math.min(240, Number($('watchIntervalInput').value) || 15)),
      watchAutoswitch: $('chkWatchAutoswitch').checked,
      probeTimeout: Math.max(2, Math.min(30, Number($('probeTimeoutInput').value) || 8)),
      probeParallel: Math.max(1, Math.min(32, Number($('probeParallelInput').value) || 6))
    };
    if (api.active) {
      const res = await apiPost('set-app-settings', { values });
      if (!res || res.conflict) return;
    }
    showToast('Параметры проверок сохранены');
  });

  // 9.4 Bundle
  $('gameFilterSelect').addEventListener('change', async (e) => {
    if (api.active) {
      const res = await apiPost('set-game-filter', { mode: e.target.value });
      if (!res || res.conflict) { await refreshSettingsFromApi(); return; }
    }
    showToast('Игровой фильтр обновлён');
  });
  $('btnSavePortRanges').addEventListener('click', async () => {
    const payload = {
      mode: $('gameFilterSelect').value,
      tcpRange: $('tcpRangeInput').value.trim(),
      udpRange: $('udpRangeInput').value.trim()
    };
    if (api.active) {
      const res = await apiPost('set-game-filter', payload);
      if (!res || res.conflict) return;
      $('tcpRangeInput').value = res.tcpRange;
      $('udpRangeInput').value = res.udpRange;
    }
    showToast('Диапазоны портов сохранены');
  });
  $('ipsetModeSelect').addEventListener('change', async (e) => {
    const prev = state.ipsetMode;
    const next = e.target.value;
    if (api.active) {
      const res = await apiPost('set-ipset-mode', { mode: next });
      if (!res || res.conflict) {
        e.target.value = prev;
        return;
      }
    }
    state.ipsetMode = next;
    const hints = {
      none: 'Обход применяется только к доменам из списков, IP-фильтр выключен.',
      loaded: 'Обход применяется к IP-адресам из скачанного файла ipset-all.txt.',
      any: 'Обход применяется ко всем IP-адресам, кроме списка исключений.'
    };
    $('ipsetModeHint').textContent = hints[state.ipsetMode] || '';
    $('updIpsetMode').textContent = e.target.options[e.target.selectedIndex].text.toLowerCase();
    showToast('Режим ipset обновлён');
  });
  $('fakeSlotSelect').addEventListener('change', () => {
    const activeSlot = (state.fakePackets.slots || []).find((sl) => sl.filename === $('fakeSlotSelect').value);
    if (activeSlot && activeSlot.current && (state.fakePackets.sources || []).includes(activeSlot.current)) {
      $('fakeSourceSelect').value = activeSlot.current;
    }
  });
  $('btnReplaceFake').addEventListener('click', async () => {
    const slot = $('fakeSlotSelect').value;
    const source = $('fakeSourceSelect').value;
    if (api.active) {
      const res = await apiPost('set-fake-packet', { slot, source });
      if (!res || res.conflict) return;
      state.fakePackets = res;
      renderFakePacketsUI();
    }
    showToast('Фейк-пакет обновлён (' + slot + ')');
  });

  // 9.5 Files
  $('btnOpenInstallDir').addEventListener('click', () => {
    if (api.active) apiPost('native-command', { command: 'file-settings' }, 'file-settings', { fallbackSection: 'settings' });
    else showToast('Папка установки: ' + $('installDirText').textContent);
  });
  $('btnRelocateDir').addEventListener('click', async () => {
    if (api.active) {
      const res = await apiPost('relocate-installation', {}, undefined, { label: 'Перенос установки…' });
      if (res && res.state === 'done') showToast('Перенос завершён');
    } else {
      showToast('Перенос папки установки доступен в настольном приложении');
    }
  });
  $('chkShortcutDesktop').addEventListener('change', async (e) => {
    const next = e.target.checked;
    if (api.active) {
      const res = await apiPost('set-shortcut', { kind: 'desktop', enabled: next });
      if (!res || res.conflict) { e.target.checked = !next; return; }
    }
    showToast('Ярлык на рабочем столе обновлён');
  });
  $('chkShortcutStart').addEventListener('change', async (e) => {
    const next = e.target.checked;
    if (api.active) {
      const res = await apiPost('set-shortcut', { kind: 'start_menu', enabled: next });
      if (!res || res.conflict) { e.target.checked = !next; return; }
    }
    showToast('Ярлык в меню «Пуск» обновлён');
  });
  $('btnShowWelcome').addEventListener('click', openWelcomeModal);
  $('btnBackupExport').addEventListener('click', async () => {
    if (api.active) {
      const res = await apiPost('transfer-backup', { direction: 'export' }, 'export-backup', { label: 'Экспорт настроек…' });
      if (res && res.state === 'done') {
        const cnt = res.operation && res.operation.fileCount != null ? (' (файлов: ' + res.operation.fileCount + ')') : '';
        showToast('Резервная копия выгружена' + cnt);
      }
    } else {
      showToast('Резервная копия настроек выгружена');
    }
  });
  $('btnBackupImport').addEventListener('click', async () => {
    if (api.active) {
      const res = await apiPost('transfer-backup', { direction: 'import' }, 'import-backup', { label: 'Импорт настроек…' });
      if (res && res.state === 'done') {
        await refreshSettingsFromApi();
        await refreshStrategiesFromApi();
        showToast('Настройки восстановлены');
      }
    } else {
      showToast('Импорт настроек доступен в настольном приложении');
    }
  });

  // 9.6 Uninstall
  function confirmRemove(component, title) {
    if (api.active) {
      apiPost('remove-component', { component }, undefined, { label: title + '…' }).then(async (res) => {
        if (res && res.state === 'done') {
          await refreshStateFromApi();
          await refreshOverviewFromApi();
          showToast(title + ' — выполнено');
        }
      });
      return;
    }
    openModal(title,
      '<p class="muted mb-12">Вы уверены, что хотите выполнить это действие? Остановленные службы и файлы будут удалены.</p>' +
      '<div class="row-end">' +
        '<button type="button" class="btn" id="btnRemNo">Отмена</button>' +
        '<button type="button" class="btn btn-danger" id="btnRemYes">Удалить</button>' +
      '</div>'
    );
    $('btnRemNo').addEventListener('click', closeModal);
    $('btnRemYes').addEventListener('click', () => {
      closeModal();
      if (component === 'core' || component === 'all') state.bypassOn = false;
      if (component === 'proxy' || component === 'all') state.tgState = 'not_installed';
      syncAllStatusUI();
      showToast(title + ' — выполнено');
    });
  }
  $('btnRemoveCore').addEventListener('click', () => confirmRemove('core', 'Удалить ядро zapret'));
  $('btnRemoveProxy').addEventListener('click', () => confirmRemove('proxy', 'Удалить прокси для Telegram'));
  $('btnRemoveAll').addEventListener('click', () => confirmRemove('all', 'Удалить все данные программы'));
  $('btnResetSettings').addEventListener('click', () => {
    applyTheme('obsidian', 'dark', true);
    showToast('Тема сброшена на Матовый обсидиан (тёмная)');
  });

  // Support
  $('btnSuppReport').addEventListener('click', async () => {
    let reportText = 'ZapretXmel ' + state.appVersion + ' | Core ' + state.coreVersion + ' | Theme: ' + state.subtheme + '/' + state.mode + ' | Bypass: ' + (state.bypassOn ? 'ON' : 'OFF');
    if (api.active) {
      const res = await apiPost('support-report', {}, 'collect-support-report', { label: 'Сбор отчёта…' });
      if (!res || res.state !== 'done') return;
      reportText = res.operation && res.operation.text ? String(res.operation.text) : '';
      if (!reportText) { showToast('Отчёт пуст'); return; }
    }
    openModal('Сообщить о поломке',
      '<p class="muted mb-12">Обезличенный отчёт (имя пользователя и IP скрыты). Скопируйте его и приложите к задаче на GitHub Issues.</p>' +
      '<div class="code-well code-well-sm mb-12" id="suppReportPre"></div>' +
      '<div class="row-end">' +
        '<button type="button" class="btn" id="suppCopyGo">Скопировать отчёт</button>' +
        '<button type="button" class="btn btn-primary" id="suppOpenIssues">GitHub Issues</button>' +
      '</div>'
    );
    $('suppReportPre').textContent = reportText;
    $('suppCopyGo').addEventListener('click', () => copyText(reportText, 'Отчёт скопирован в буфер'));
    $('suppOpenIssues').addEventListener('click', () => {
      openExternalLinkModal('GitHub Issues', 'Создайте задачу и приложите скопированный отчёт:', 'https://github.com/igorxmel/ZapretXmel/issues', 'support');
    });
  });
  $('btnSuppForum').addEventListener('click', () => {
    openExternalLinkModal('Форум сообщества', 'Обсуждение обхода и помощь пользователей в Telegram:', 'https://t.me/XmelNet', 'support');
  });
  $('btnSuppStar').addEventListener('click', () => {
    openExternalLinkModal('GitHub ZapretXmel', 'Поставьте звезду репозиторию проекта:', 'https://github.com/igorxmel/ZapretXmel', 'support');
  });
  $('btnSuppShare').addEventListener('click', () => copyText('https://github.com/igorxmel/ZapretXmel', 'Ссылка для друзей скопирована'));
  document.querySelectorAll('[data-copy]').forEach((btn) => {
    btn.addEventListener('click', () => copyText(btn.dataset.copy, 'Адрес кошелька скопирован'));
  });

  // Logs
  $('logSourceTabs').addEventListener('click', (e) => {
    const btn = e.target.closest('.seg-tab');
    if (!btn) return;
    state.activeLogSource = btn.dataset.lsource;
    document.querySelectorAll('#logSourceTabs .seg-tab').forEach((b) => b.classList.toggle('active', b === btn));
    refreshLogsFromApi();
  });
  $('btnLogsRefresh').addEventListener('click', refreshLogsFromApi);
  $('logsSearch').addEventListener('input', renderLogs);
  $('btnLogsSearchClear').addEventListener('click', () => {
    $('logsSearch').value = '';
    renderLogs();
  });
  $('btnLogsCopy').addEventListener('click', () => copyText($('logsOutput').textContent, 'Логи скопированы'));
  $('btnLogsClear').addEventListener('click', () => {
    state.logs[state.activeLogSource] = [];
    renderLogs();
    showToast('Вид журнала очищен');
  });
  $('btnLogsOpenFolder').addEventListener('click', () => {
    if (api.active) apiPost('open-host-item', { item: 'logs-folder' }, 'open-log-folder');
    else showToast('Папка логов открывается в проводнике Windows');
  });

  // Modal & Dropdown Dismiss
  $('modalClose').addEventListener('click', closeModal);
  $('modalBackdrop').addEventListener('click', (e) => { if (e.target === e.currentTarget) closeModal(); });
  document.addEventListener('click', (e) => {
    if (!e.target.closest('#listFileDropdown')) {
      listDropdown.classList.remove('open');
      $('btnListFileMenu').setAttribute('aria-expanded', 'false');
    }
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      closeModal();
      listDropdown.classList.remove('open');
      $('miniOverlay').classList.remove('open');
    }
  });

  /* ========================================================================
     17. INITIAL BOOT
     ======================================================================== */
  initSessionToken();
  populateStrategySelects();
  renderAutopickTargets();
  renderStrategies();
  renderLists();
  renderProfiles();
  renderLogs();
  renderFakePacketsUI();
  applyTheme(state.subtheme, state.themePref, false);
  syncAllStatusUI();
  bootApi();
})();
