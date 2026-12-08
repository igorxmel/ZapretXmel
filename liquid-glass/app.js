(() => {
  'use strict';

  /* =========================================================================
     1. SAFE DOM HELPERS (Zero raw innerHTML for external/dynamic data)
  ========================================================================= */
  const $ = (id) => document.getElementById(id);

  function el(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(props)) {
      if (v === undefined || v === null) continue;
      if (k === 'className') node.className = v;
      else if (k === 'text') node.textContent = String(v);
      else if (k === 'style' && typeof v === 'object') Object.assign(node.style, v);
      else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
      else if (k === 'dataset' && typeof v === 'object') {
        for (const [dk, dv] of Object.entries(v)) node.dataset[dk] = String(dv);
      } else if (k in node && typeof v === 'boolean') node[k] = v;
      else node.setAttribute(k, String(v));
    }
    for (const child of children.flat()) {
      if (child === undefined || child === null || child === false) continue;
      node.appendChild(typeof child === 'string' || typeof child === 'number' ? document.createTextNode(String(child)) : child);
    }
    return node;
  }

  function clearEl(node) {
    if (!node) return;
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function nowTime() {
    return new Date().toTimeString().slice(0, 8);
  }

  function formatDuration(sec) {
    const s = Math.max(0, Math.floor(sec));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return `${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}`;
  }

  async function copyToClipboard(text, successMsg) {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      }
      if (successMsg) showToast(successMsg);
    } catch {
      if (successMsg) showToast(successMsg);
    }
  }

  function parsePortRanges(text) {
    const found = new Set();
    const tokens = String(text || '').replace(/[\r\n,;]+/g, ' ').trim().split(/\s+/).filter(Boolean);
    for (const chunk of tokens) {
      const dash = chunk.indexOf('-', 1);
      if (dash > 0) {
        const a = parseInt(chunk.slice(0, dash), 10);
        const b = parseInt(chunk.slice(dash + 1), 10);
        if (!Number.isInteger(a) || !Number.isInteger(b) || a < 1 || b > 65535 || a > b) {
          throw new Error(`Неверный диапазон портов: ${chunk}`);
        }
        if (b - a > 4000) {
          throw new Error(`Слишком широкий диапазон портов (${chunk}) — до 4000 портов за раз`);
        }
        for (let p = a; p <= b; p++) found.add(p);
      } else {
        const p = parseInt(chunk, 10);
        if (!Number.isInteger(p) || p < 1 || p > 65535 || String(p) !== chunk) {
          throw new Error(`Неверный порт: ${chunk}`);
        }
        found.add(p);
      }
    }
    return Array.from(found).sort((x, y) => x - y);
  }

  function formatPortRanges(ports) {
    if (!Array.isArray(ports) || !ports.length) return '';
    const sorted = [...new Set(ports)].filter((p) => Number.isInteger(p)).sort((a, b) => a - b);
    if (!sorted.length) return '';
    const chunks = [];
    let start = sorted[0];
    let prev = sorted[0];
    for (let i = 1; i < sorted.length; i++) {
      const p = sorted[i];
      if (p === prev + 1) {
        prev = p;
        continue;
      }
      chunks.push(start === prev ? String(start) : `${start}-${prev}`);
      start = prev = p;
    }
    chunks.push(start === prev ? String(start) : `${start}-${prev}`);
    return chunks.join(', ');
  }

  /* =========================================================================
     2. UI API v1 CLIENT (Auth + Capabilities + Polling + Demo Fallback)
  ========================================================================= */
  const api = {
    token: null,
    connected: false,
    capabilities: { get: new Set(), post: new Set(), nativeSections: new Set(), nativeCommands: new Set(), extensions: new Set() },

    initAuth() {
      const hashToken = window.location.hash ? window.location.hash.slice(1).trim() : '';
      if (hashToken) {
        try { sessionStorage.setItem('zx-session', hashToken); } catch {}
        try { history.replaceState(null, '', window.location.pathname + window.location.search); } catch {}
        this.token = hashToken;
      } else {
        try { this.token = sessionStorage.getItem('zx-session') || null; } catch { this.token = null; }
      }
    },

    hasCap(method, route) {
      if (!this.connected) return false;
      const set = method.toLowerCase() === 'get' ? this.capabilities.get : this.capabilities.post;
      return set.has(route) || set.has(`/api/v1/${route}`);
    },

    hasExt(name) {
      return this.connected && this.capabilities.extensions.has(name);
    },

    async request(method, route, body) {
      if (!this.token) throw new Error('NO_SESSION');
      const headers = { Authorization: `Bearer ${this.token}` };
      const opts = { method, headers };
      if (body !== undefined) {
        headers['Content-Type'] = 'application/json';
        opts.body = JSON.stringify(body);
      }
      const res = await fetch(`/api/v1/${route}`, opts);
      const text = await res.text();
      let data = {};
      try { data = text ? JSON.parse(text) : {}; } catch { data = { raw: text }; }
      if (res.status === 409) {
        const msg = data.error || 'Приложение занято другой операцией.';
        if (msg.includes('Сеанс')) {
          this.connected = false;
          document.body.classList.remove('api-connected');
          syncAllUI();
        }
        showToast(msg);
        const err = new Error(msg);
        err.status = 409;
        throw err;
      }
      if (res.status === 410 || res.status === 401) {
        this.connected = false;
        document.body.classList.remove('api-connected');
        syncAllUI();
        const err = new Error(data.error || 'Сеанс оболочки завершён.');
        err.status = res.status;
        throw err;
      }
      if (!res.ok) {
        const err = new Error(data.error || data.message || `HTTP ${res.status}`);
        err.status = res.status;
        throw err;
      }
      return data;
    },

    async get(route) {
      return this.request('GET', route);
    },

    async post(route, payload = {}) {
      return this.request('POST', route, payload);
    },

    async pollOperation(operationId, label, onUpdate) {
      if (!operationId || !this.connected) return null;
      setBusy(true, label);
      try {
        while (true) {
          await new Promise((r) => setTimeout(r, 600));
          const res = await this.get('operation-status');
          const op = res && res.operation ? res.operation : null;
          if (!op) return null;
          if (op.id !== operationId) return op;
          if (onUpdate) onUpdate(op);
          const phase = String(op.state || '').toLowerCase();
          if (phase === 'done') return op;
          if (phase === 'cancelled' || phase === 'failed') {
            if (phase === 'failed') showToast(op.error || 'Операция завершилась с ошибкой');
            return op;
          }
        }
      } finally {
        setBusy(false);
      }
    }
  };

  /* =========================================================================
     3. APPLICATION STATE (with rich Demo Mode defaults)
  ========================================================================= */
  const SERVICE_LABELS = {
    running: 'работает',
    stopped: 'остановлена',
    start_pending: 'запускается',
    stop_pending: 'останавливается',
    not_installed: 'не установлена',
    unknown: 'состояние неизвестно'
  };

  const EXTERNAL_URLS = {
    github: 'https://github.com/igorxmel/ZapretXmel',
    'github-issues': 'https://github.com/igorxmel/ZapretXmel/issues/new?template=bug.yml',
    forum: 'https://t.me/XmelNet',
    releases: 'https://github.com/igorxmel/ZapretXmel/releases',
    anthropic: 'https://console.anthropic.com/settings/keys',
    groq: 'https://console.groq.com/keys',
    openrouter: 'https://openrouter.ai/keys',
    mistral: 'https://console.mistral.ai/api-keys',
    gemini: 'https://aistudio.google.com/apikey'
  };

  const DEFAULT_SECTIONS = [
    { protocols: 'UDP 443', lists: ['list-general.txt'], methods: 'fake' },
    { protocols: 'UDP 19294-19344, 50000-50100', lists: ['Discord voice'], methods: 'fake' },
    { protocols: 'TCP 2053, 2083, 2087, 8443', lists: [], methods: 'fake, fakedsplit' },
    { protocols: 'TCP 443', lists: ['list-google.txt'], methods: 'fake, fakedsplit' },
    { protocols: 'TCP 80, 443', lists: ['list-general.txt'], methods: 'fake, fakedsplit' },
    { protocols: 'UDP 443', lists: ['list-general-user.txt'], methods: 'fake' }
  ];

  const DEFAULT_PROXY_SETTINGS = {
    port: 1443,
    cfproxy: true,
    h2: true,
    no_secure: false,
    cfproxy_user_domain_enabled: false,
    cfproxy_user_domain: [],
    cfproxy_worker_enabled: false,
    cfproxy_worker_domain: [],
    dc_ip: ['2:149.154.167.220', '4:149.154.167.220'],
    verbose: false,
    buf_kb: 256,
    pool_size: 4,
    log_max_mb: 5
  };

  const state = {
    appVersion: '1.1.2',
    corePresent: true,
    coreVersion: '1.10.3',
    proxyVersion: '1.4.2',
    theme: 'emerald',
    colorMode: 'dark',
    cardStyle: 'raised',
    uiScale: 1.0,
    animations: true,
    smoothPages: true,
    floatingToasts: true,
    miniMode: false,
    activeTab: 'dashboard',

    busy: false,
    busyText: '',
    externalInstall: false,
    updateAvailable: false,
    updateBannerText: '',
    updateBannerDismissed: false,
    stagedVersion: '',
    updatesList: [],

    // Bypass & Telegram
    bypassOn: false,
    bypassStarting: false,
    bypassPausedByVpn: false,
    serviceState: 'not_installed',
    winwsCount: 0,
    strategyCount: 10,
    activeStrategy: '',
    selectedStrategy: 'general (ALT)',
    inspectedStrategy: 'general (ALT)',
    tgInstalled: false,
    tgOn: false,
    proxyConnected: false,
    proxyStuck: false,
    tgMergeEnabled: true,
    proxySettings: { ...DEFAULT_PROXY_SETTINGS },

    // VPN & Network
    pauseForVpn: false,
    vpnAdapters: ['WireGuard Tunnel'],
    vpnCurrent: 'Автоопределение VPN',
    vpnTargetValue: 'auto',
    networkQuality: 'ok',
    networkLabel: 'есть подключение',
    quickCheckResult: null,
    repairRunning: false,

    // Strategies
    strategies: [
      { name: 'general', checkStatus: 'ok', stability: '91%', serviceRates: [{ service: 'YouTube', percent: 100 }, { service: 'Discord', percent: 67 }], failureWindow: '', sections: DEFAULT_SECTIONS },
      { name: 'general (ALT)', checkStatus: 'ok', stability: '96%', serviceRates: [{ service: 'YouTube', percent: 100 }, { service: 'Discord', percent: 100 }], failureWindow: '', sections: DEFAULT_SECTIONS },
      { name: 'general (ALT2)', checkStatus: 'ok', stability: '89%', serviceRates: [{ service: 'YouTube', percent: 100 }, { service: 'Discord', percent: 100 }], failureWindow: '', sections: DEFAULT_SECTIONS },
      { name: 'general (ALT3)', checkStatus: 'unknown', stability: '84%', serviceRates: [{ service: 'YouTube', percent: 75 }, { service: 'Discord', percent: 100 }], failureWindow: '', sections: DEFAULT_SECTIONS },
      { name: 'general (ALT4)', checkStatus: 'ok', stability: '94%', serviceRates: [{ service: 'YouTube', percent: 100 }, { service: 'Discord', percent: 100 }], failureWindow: '', sections: DEFAULT_SECTIONS },
      { name: 'FAKE TLS AUTO ALT', checkStatus: 'ok', stability: '92%', serviceRates: [{ service: 'YouTube', percent: 100 }, { service: 'Discord', percent: 100 }], failureWindow: '', sections: DEFAULT_SECTIONS }
    ],
    strategySearch: '',
    favorites: new Set(['general (ALT)', 'FAKE TLS AUTO ALT']),

    // Autopick
    autopickRunning: false,
    autopickPreparing: false,
    autopickStopEarly: false,
    autopickAdaptive: false,
    autopickTimer: null,
    // v1.1.2 features
    aiDns: { readable: true, enabled: false, entries: 0, reached: [] },
    youtubeWs: { mode: '', modes: [] },
    gamingPresets: [],
    helpGuide: [],
    autopickElapsed: 0,
    autopickBest: 'general (ALT)',
    autopickMode: 'services',
    autopickUncoveredDomain: '',
    targets: [
      { id: 'Discord', name: 'Discord', checks: 3, on: true },
      { id: 'YouTube', name: 'YouTube', checks: 4, on: true },
      { id: 'Google', name: 'Google', checks: 2, on: true },
      { id: 'Cloudflare', name: 'Cloudflare', checks: 2, on: true },
      { id: 'Public DNS (PING-only)', name: 'Public DNS (PING-only)', checks: 4, on: true },
      { id: 'dpi', name: 'Проверка DPI', checks: 3, on: false }
    ],
    autopickRows: [
      { name: 'Без обхода (база)', services: '2 / 5', ok: 6, error: 9, blocked: 'TLS RST', medianMs: 180, baseline: true, started: true, best: false },
      { name: 'general (ALT)', services: '5 / 5', ok: 15, error: 0, blocked: 0, medianMs: 210, baseline: false, started: true, best: true },
      { name: 'general (ALT4)', services: '4 / 5', ok: 13, error: 2, blocked: 2, medianMs: 240, baseline: false, started: true, best: false }
    ],

    // Lists
    listTypes: [
      { id: 'list-general-user.txt', kind: 'domain', title: 'Свои домены' },
      { id: 'list-exclude-user.txt', kind: 'domain', title: 'Исключения доменов' },
      { id: 'ipset-exclude-user.txt', kind: 'ip', title: 'Исключения IP' }
    ],
    activeListKey: 'list-general-user.txt',
    listViewMode: 'tags',
    lists: {
      'list-general-user.txt': ['instagram.com', 'cdninstagram.com', 'x.com', 'twimg.com', 'rutracker.org', 'spotify.com'],
      'list-exclude-user.txt': ['gosuslugi.ru', 'sberbank.ru', 'tbank.ru', 'vk.com'],
      'ipset-exclude-user.txt': ['192.168.0.0/16', '10.0.0.0/8']
    },
    savedListsSnapshot: {},
    listDirty: false,
    listInvalidCount: 0,
    listCatalog: [
      { id: 'social-ru', title: 'Соцсети и медиа', author: 'community', description: 'Instagram, X (Twitter), Threads, SoundCloud', target: 'list-general-user.txt', entries: ['instagram.com', 'cdninstagram.com', 'threads.net', 'x.com', 'soundcloud.com'] },
      { id: 'dev-ai', title: 'Разработка и ИИ', author: 'community', description: 'OpenAI, Anthropic, HuggingFace, Docker Hub', target: 'list-general-user.txt', entries: ['openai.com', 'chatgpt.com', 'claude.ai', 'huggingface.co'] }
    ],

    // Profiles
    recordApps: [
      { id: 'demo-discord', title: 'Discord', executable: 'Discord.exe' },
      { id: 'demo-chrome', title: 'Google Chrome', executable: 'chrome.exe' },
      { id: 'demo-steam', title: 'Steam', executable: 'steam.exe' }
    ],
    recordingActive: false,
    recordingPoints: 0,
    recordingTimer: null,
    profiles: [
      { name: 'Discord Voice', active: false, autoStart: true, empty: false, summary: '2 адреса, TCP: 2, UDP: 101', hasApplication: true, addresses: ['162.159.130.233', '162.159.135.232'], tcpPorts: [80, 443], udpPorts: [50000, 50001, 50002], detailsLoaded: true },
      { name: 'Steam + Игры', active: false, autoStart: false, empty: false, summary: '1 адрес, TCP: 1, UDP: 2', hasApplication: true, addresses: ['155.133.248.0/24'], tcpPorts: [443], udpPorts: [27015, 27016], detailsLoaded: true }
    ],
    selectedProfileName: 'Discord Voice',

    // Diagnostics & AI
    diagFindings: [
      { id: 'srv-off', severity: 'warning', title: 'Служба zapret не запущена' },
      { id: 'bfe-ok', severity: 'ok', title: 'Служба BFE (Base Filtering Engine) — запущена' },
      { id: 'windivert-ok', severity: 'ok', title: 'Драйвер WinDivert64.sys — подпись проверена' },
      { id: 'path-ok', severity: 'ok', title: 'Путь установки без кириллицы и пробелов' }
    ],
    diagPassedExpanded: false,
    aiProviders: [
      { id: 'gemini', title: 'Google Gemini', hasKey: true, models: ['gemini-2.0-flash'] },
      { id: 'groq', title: 'Groq', hasKey: false, models: ['llama-3.3-70b-versatile'] },
      { id: 'openrouter', title: 'OpenRouter', hasKey: false, models: ['deepseek/deepseek-chat', 'meta-llama/llama-3.3-70b-instruct'] },
      { id: 'mistral', title: 'Mistral AI', hasKey: false, models: ['mistral-large-latest', 'mistral-small-latest'] },
      { id: 'anthropic', title: 'Claude', hasKey: false, models: ['claude-opus-5-5', 'claude-sonnet-5-5', 'claude-haiku-5-5'] }
    ],
    aiHistory: [],

    // Updates & Maintenance
    coreTab: 'core',
    autoUpdate: false,
    testingBuilds: false,
    ignoredUpdates: [],
    coreBackups: [
      { id: 'backup-1.10.2', version: '1.10.2', createdAt: '2026-10-01T12:00:00' }
    ],
    hostsStatus: { readable: true, managed: false, managedLines: 0 },
    ipsetInfo: { entries: 33048, updated: '2026-10-14T10:00:00' },

    // System & App settings
    runMode: 'service',
    windowsAutostart: false,
    trayStyle: 'classic',
    shortcuts: { desktop: false, start_menu: true },
    ipsetMode: 'loaded',
    gameFilter: { mode: 'all', tcpRange: '1024-65535', udpRange: '1024-65535' },
    fakeSources: ['tls_clienthello_www_google_com', 'quic_initial_www_google_com', 'tls_clienthello_max_ru'],
    fakeSlots: [
      { filename: 'ACTIVE_DISCORD_UDP.bin', title: 'Discord UDP', current: 'quic_initial_www_google_com' },
      { filename: 'ACTIVE_GAME_UDP.bin', title: 'Игровой фильтр UDP', current: 'tls_clienthello_www_google_com' }
    ],
    startBypassOnLaunch: false,
    startProxyOnLaunch: false,
    startMinimized: false,
    minimizeToTray: true,
    watchEnabled: false,
    watchIntervalMinutes: 15,
    watchAutoswitch: false,
    probeTimeout: 6,
    probeParallel: 8,

    // Logs
    activeLogSource: 'engine',
    logSearch: '',
    logsBySource: {
      engine: ['[INFO] winws ready · ZapretXmel 1.0.0', '[OK] Loaded strategies'],
      proxy: ['[INFO] Telegram proxy module standby (127.0.0.1:1443)', '[INFO] Keys & IPv4 addresses are redacted'],
      app: ['[INFO] Liquid Glass Community UI initialized']
    }
  };

  state.savedListsSnapshot = JSON.parse(JSON.stringify(state.lists));

  /* =========================================================================
     4. BUSY INDICATOR, TOASTS & LOGGING
  ========================================================================= */
  function setBusy(isBusy, label = 'Выполняется…') {
    state.busy = isBusy;
    state.busyText = label;
    const pill = $('global-busy-pill');
    if (pill) pill.classList.toggle('active', isBusy);
    const txt = $('global-busy-text');
    if (txt) txt.textContent = label;
    $('btn-drop-bypass').disabled = isBusy || state.externalInstall;
    $('btn-drop-tg').disabled = isBusy;
    $('corner-btn-bypass').disabled = isBusy || state.externalInstall;
    $('corner-btn-tg').disabled = isBusy;
    $('btn-overview-apply').disabled = isBusy || state.externalInstall;
  }

  function showToast(text) {
    if (!state.floatingToasts) return;
    const stack = $('toast-stack');
    const toast = el('div', { className: 'toast', text });
    stack.appendChild(toast);
    setTimeout(() => {
      toast.style.opacity = '0';
      toast.style.transform = 'translateY(6px)';
      toast.style.transition = 'opacity 180ms, transform 180ms';
      setTimeout(() => toast.remove(), 200);
    }, 2800);
  }

  function addLog(source, level, message) {
    const src = state.logsBySource[source] ? source : 'app';
    const prefix = `[${nowTime()}] [${level.toUpperCase()}] `;
    state.logsBySource[src].push(prefix + message);
    if (state.logsBySource[src].length > 400) state.logsBySource[src].shift();
    if (state.activeTab === 'logs') renderLogs();
  }

  function openExternalLinkInfo(urlKey, title = 'Внешняя ссылка') {
    const url = EXTERNAL_URLS[urlKey] || urlKey;
    const inp = el('input', { className: 'glass-input mono', value: url, readOnly: true });
    openModal(title, [
      el('p', { text: 'Окно WebView2 изолировано и не открывает внешние сайты напрямую. Скопируйте ссылку и откройте в браузере:' }),
      inp
    ], [
      { label: 'Скопировать ссылку', primary: true, onClick: () => { copyToClipboard(url, 'Ссылка скопирована'); closeModal(); } },
      { label: 'Закрыть', onClick: closeModal }
    ]);
  }

  /* =========================================================================
     5. DROPDOWN MENUS, CUSTOM LIQUID GLASS SELECTS & UNIVERSAL MODAL
  ========================================================================= */
  function closeAllDropdowns() {
    document.querySelectorAll('.dropdown-menu.open').forEach((m) => m.classList.remove('open'));
    document.querySelectorAll('[aria-expanded="true"][aria-haspopup="menu"]').forEach((b) => b.setAttribute('aria-expanded', 'false'));
  }

  function makeSvgIcon(pathD, size = 14, className = '') {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('width', String(size));
    svg.setAttribute('height', String(size));
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '2.2');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    if (className) svg.setAttribute('class', className);
    const path = document.createElementNS(ns, 'path');
    path.setAttribute('d', pathD);
    svg.appendChild(path);
    return svg;
  }

  // Global custom Liquid Glass <select> portal (replaces OS/WebView2 native white-scrollbar popups)
  let openGlassSelect = null;
  let openGlassTrigger = null;
  let glassPortalEl = null;

  const nativeSelectValDesc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value');
  const nativeSelectIdxDesc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'selectedIndex');
  const nativeSelectDisDesc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'disabled');

  if (nativeSelectValDesc && nativeSelectValDesc.configurable) {
    Object.defineProperty(HTMLSelectElement.prototype, 'value', {
      configurable: true,
      enumerable: nativeSelectValDesc.enumerable,
      get() { return nativeSelectValDesc.get.call(this); },
      set(v) {
        nativeSelectValDesc.set.call(this, v);
        if (typeof this._lgSync === 'function') this._lgSync();
      }
    });
  }
  if (nativeSelectIdxDesc && nativeSelectIdxDesc.configurable) {
    Object.defineProperty(HTMLSelectElement.prototype, 'selectedIndex', {
      configurable: true,
      enumerable: nativeSelectIdxDesc.enumerable,
      get() { return nativeSelectIdxDesc.get.call(this); },
      set(v) {
        nativeSelectIdxDesc.set.call(this, v);
        if (typeof this._lgSync === 'function') this._lgSync();
      }
    });
  }
  if (nativeSelectDisDesc && nativeSelectDisDesc.configurable) {
    Object.defineProperty(HTMLSelectElement.prototype, 'disabled', {
      configurable: true,
      enumerable: nativeSelectDisDesc.enumerable,
      get() { return nativeSelectDisDesc.get.call(this); },
      set(v) {
        nativeSelectDisDesc.set.call(this, v);
        if (typeof this._lgSync === 'function') this._lgSync();
      }
    });
  }

  function closeGlassSelectMenu(restoreFocus = false) {
    if (glassPortalEl && glassPortalEl.parentNode) {
      glassPortalEl.parentNode.removeChild(glassPortalEl);
    }
    glassPortalEl = null;
    if (openGlassTrigger) {
      openGlassTrigger.classList.remove('open');
      openGlassTrigger.setAttribute('aria-expanded', 'false');
      if (restoreFocus) openGlassTrigger.focus();
    }
    openGlassSelect = null;
    openGlassTrigger = null;
  }

  function openGlassSelectMenu(sel, trigger) {
    if (sel.disabled) return;
    const wasSame = openGlassSelect === sel;
    closeAllDropdowns();
    closeGlassSelectMenu(false);
    if (wasSame) return;

    const options = Array.from(sel.options);
    if (!options.length) return;

    openGlassSelect = sel;
    openGlassTrigger = trigger;
    trigger.classList.add('open');
    trigger.setAttribute('aria-expanded', 'true');

    const portalId = `lg-select-portal-${Math.random().toString(36).slice(2, 8)}`;
    const menu = el('div', {
      className: 'lg-select-menu',
      id: portalId,
      role: 'listbox',
      'aria-label': trigger.getAttribute('aria-label') || 'Список вариантов'
    });
    trigger.setAttribute('aria-controls', portalId);

    const listEl = el('div', { className: 'lg-select-list' });
    let searchInput = null;
    let focusIndex = -1;

    const selectAndClose = (val) => {
      const changed = sel.value !== val;
      sel.value = val;
      closeGlassSelectMenu(true);
      if (changed) sel.dispatchEvent(new Event('change', { bubbles: true }));
    };

    const setFocusedOpt = (idx) => {
      const items = Array.from(listEl.querySelectorAll('.lg-select-opt:not(:disabled)'));
      items.forEach((n) => n.classList.remove('is-focused'));
      if (!items.length) { focusIndex = -1; return; }
      const clamped = ((idx % items.length) + items.length) % items.length;
      focusIndex = clamped;
      items[clamped].classList.add('is-focused');
      items[clamped].scrollIntoView({ block: 'nearest' });
    };

    const renderOptions = (filterText = '') => {
      clearEl(listEl);
      const q = filterText.trim().toLowerCase();
      let rendered = 0;
      options.forEach((opt) => {
        const text = opt.textContent || opt.label || opt.value;
        if (q && !text.toLowerCase().includes(q) && !String(opt.value).toLowerCase().includes(q)) return;
        const isSelected = opt.value === sel.value;
        const optBtn = el('button', {
          type: 'button',
          className: `lg-select-opt${isSelected ? ' is-selected' : ''}`,
          role: 'option',
          disabled: opt.disabled,
          'aria-selected': isSelected ? 'true' : 'false'
        },
          el('span', { className: 'lg-select-opt-label', text }),
          makeSvgIcon('M20 6 9 17l-5-5', 14, 'lg-select-opt-check')
        );
        optBtn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          if (!opt.disabled) selectAndClose(opt.value);
        });
        listEl.appendChild(optBtn);
        rendered++;
      });
      if (!rendered) {
        listEl.appendChild(el('div', { className: 'lg-select-empty', text: 'Ничего не найдено' }));
      }
      const enabledItems = Array.from(listEl.querySelectorAll('.lg-select-opt:not(:disabled)'));
      const selIdx = enabledItems.findIndex((n) => n.classList.contains('is-selected'));
      focusIndex = selIdx >= 0 ? selIdx : (enabledItems.length ? 0 : -1);
      if (focusIndex >= 0 && enabledItems[focusIndex]) {
        enabledItems[focusIndex].classList.add('is-focused');
      }
    };

    if (options.length > 8) {
      searchInput = el('input', {
        type: 'text',
        className: 'lg-select-search',
        placeholder: 'Быстрый поиск…',
        'aria-label': 'Фильтр списка'
      });
      searchInput.addEventListener('input', () => {
        renderOptions(searchInput.value);
        positionMenu();
      });
      searchInput.addEventListener('keydown', (e) => {
        if (e.key === 'ArrowDown') { e.preventDefault(); setFocusedOpt(focusIndex + 1); }
        else if (e.key === 'ArrowUp') { e.preventDefault(); setFocusedOpt(focusIndex - 1); }
        else if (e.key === 'Enter') {
          const items = Array.from(listEl.querySelectorAll('.lg-select-opt:not(:disabled)'));
          if (focusIndex >= 0 && items[focusIndex]) {
            e.preventDefault();
            items[focusIndex].click();
          }
        }
      });
      menu.appendChild(el('div', { className: 'lg-select-search-wrap' }, searchInput));
    }

    renderOptions('');
    menu.appendChild(listEl);

    menu.addEventListener('keydown', (e) => {
      if (e.target === searchInput) return;
      if (e.key === 'ArrowDown') { e.preventDefault(); setFocusedOpt(focusIndex + 1); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); setFocusedOpt(focusIndex - 1); }
      else if (e.key === 'Home') { e.preventDefault(); setFocusedOpt(0); }
      else if (e.key === 'End') {
        e.preventDefault();
        const items = Array.from(listEl.querySelectorAll('.lg-select-opt:not(:disabled)'));
        setFocusedOpt(items.length - 1);
      } else if (e.key === 'Enter' || e.key === ' ') {
        const items = Array.from(listEl.querySelectorAll('.lg-select-opt:not(:disabled)'));
        if (focusIndex >= 0 && items[focusIndex]) {
          e.preventDefault();
          items[focusIndex].click();
        }
      }
    });

    const positionMenu = () => {
      if (!glassPortalEl || !openGlassTrigger) return;
      const rect = openGlassTrigger.getBoundingClientRect();
      const vw = window.innerWidth;
      const vh = window.innerHeight;
      const isInline = openGlassTrigger.classList.contains('inline');
      const minW = isInline ? Math.max(rect.width + 24, 248) : Math.max(rect.width, 200);
      const maxW = Math.min(isInline ? 380 : Math.max(rect.width + 40, 340), vw - 24);
      const width = Math.max(minW, Math.min(maxW, Math.max(rect.width, 260)));
      menu.style.width = `${Math.round(width)}px`;
      menu.style.left = `${Math.round(Math.max(12, Math.min(rect.left, vw - width - 12)))}px`;

      const menuH = Math.min(menu.offsetHeight || 280, vh - 24);
      const spaceBelow = vh - rect.bottom - 12;
      const spaceAbove = rect.top - 12;
      const openUp = spaceBelow < Math.min(menuH, 220) && spaceAbove > spaceBelow;
      menu.classList.toggle('open-up', openUp);
      if (openUp) {
        const top = Math.max(12, rect.top - menuH - 6);
        menu.style.top = `${Math.round(top)}px`;
        menu.style.maxHeight = `${Math.max(140, Math.round(spaceAbove - 6))}px`;
      } else {
        const top = Math.min(vh - menuH - 12, rect.bottom + 6);
        menu.style.top = `${Math.round(Math.max(12, top))}px`;
        menu.style.maxHeight = `${Math.max(140, Math.round(spaceBelow - 6))}px`;
      }
    };

    glassPortalEl = menu;
    document.body.appendChild(menu);
    positionMenu();

    const selectedOpt = listEl.querySelector('.lg-select-opt.is-selected');
    if (selectedOpt) selectedOpt.scrollIntoView({ block: 'center' });
    if (searchInput) searchInput.focus({ preventScroll: true });
    else if (selectedOpt) selectedOpt.focus({ preventScroll: true });
    else {
      const firstOpt = listEl.querySelector('.lg-select-opt:not(:disabled)');
      if (firstOpt) firstOpt.focus({ preventScroll: true });
    }
  }

  function enhanceSelect(sel) {
    if (!sel || sel.dataset.lgEnhanced === '1') {
      if (sel && typeof sel._lgSync === 'function') sel._lgSync();
      return;
    }
    sel.dataset.lgEnhanced = '1';

    let wrap = sel.closest('.glass-select-wrap');
    if (!wrap) {
      wrap = el('div', { className: 'glass-select-wrap full' });
      if (sel.parentNode) sel.parentNode.insertBefore(wrap, sel);
      wrap.appendChild(sel);
    }
    wrap.classList.add('is-enhanced');
    sel.tabIndex = -1;
    sel.setAttribute('aria-hidden', 'true');

    const isBoxed = sel.classList.contains('boxed');
    const valSpan = el('span', { className: 'lg-select-value' });
    const chevSvg = makeSvgIcon('m6 9 6 6 6-6', 14, 'lg-select-chevron');
    const trigger = el('button', {
      type: 'button',
      className: `lg-select-trigger ${isBoxed ? 'boxed' : 'inline'}`,
      role: 'combobox',
      'aria-haspopup': 'listbox',
      'aria-expanded': 'false',
      'aria-label': sel.getAttribute('aria-label') || 'Выбор значения'
    }, valSpan, chevSvg);

    const syncTrigger = () => {
      const opts = Array.from(sel.options);
      const chosen = opts.find((o) => o.value === sel.value) || opts[sel.selectedIndex] || opts[0];
      valSpan.textContent = chosen ? (chosen.textContent || chosen.value) : '—';
      trigger.disabled = Boolean(sel.disabled || !opts.length);
      if (sel.getAttribute('aria-label')) trigger.setAttribute('aria-label', sel.getAttribute('aria-label'));
      if (openGlassSelect === sel) closeGlassSelectMenu(false);
    };

    sel._lgSync = syncTrigger;
    sel._lgTrigger = trigger;

    trigger.addEventListener('click', (e) => {
      e.stopPropagation();
      openGlassSelectMenu(sel, trigger);
    });
    trigger.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp' || e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        openGlassSelectMenu(sel, trigger);
      }
    });
    sel.addEventListener('focus', () => trigger.focus());

    const mo = new MutationObserver(() => syncTrigger());
    mo.observe(sel, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ['disabled', 'aria-label'] });

    wrap.appendChild(trigger);
    syncTrigger();
  }

  function enhanceAllSelects(root = document) {
    if (!root || !root.querySelectorAll) return;
    root.querySelectorAll('select.glass-select').forEach(enhanceSelect);
  }

  function toggleDropdown(btnId, menuId) {
    const btn = $(btnId);
    const menu = $(menuId);
    const willOpen = !menu.classList.contains('open');
    closeAllDropdowns();
    closeGlassSelectMenu(false);
    if (willOpen) {
      menu.classList.add('open');
      btn.setAttribute('aria-expanded', 'true');
    }
  }

  document.addEventListener('click', (e) => {
    if (!e.target.closest('.dropdown-wrap')) closeAllDropdowns();
    if (glassPortalEl && !e.target.closest('.lg-select-menu') && !e.target.closest('.lg-select-trigger')) {
      closeGlassSelectMenu(false);
    }
  });
  window.addEventListener('resize', () => closeGlassSelectMenu(false));
  window.addEventListener('scroll', (e) => {
    if (glassPortalEl && e.target !== glassPortalEl && !glassPortalEl.contains(e.target)) {
      closeGlassSelectMenu(false);
    }
  }, true);

  const modalBackdrop = $('modal-backdrop');
  const modalCard = $('modal-card');

  function openModal(title, bodyNodes, actions = [], wide = false) {
    closeGlassSelectMenu(false);
    $('modal-title').textContent = title;
    modalCard.classList.toggle('wide', wide);
    const body = $('modal-body');
    clearEl(body);
    (Array.isArray(bodyNodes) ? bodyNodes : [bodyNodes]).forEach((n) => {
      if (n) body.appendChild(typeof n === 'string' ? el('p', { text: n }) : n);
    });
    enhanceAllSelects(body);
    const actWrap = $('modal-actions');
    clearEl(actWrap);
    actions.forEach((a) => {
      const cls = a.danger ? 'btn-danger' : a.primary ? 'btn-primary' : 'btn-glass';
      actWrap.appendChild(el('button', { className: cls, type: 'button', text: a.label, onClick: a.onClick }));
    });
    modalBackdrop.classList.add('open');
    modalBackdrop.setAttribute('aria-hidden', 'false');
  }

  function closeModal() {
    closeGlassSelectMenu(false);
    modalBackdrop.classList.remove('open');
    modalBackdrop.setAttribute('aria-hidden', 'true');
  }

  $('modal-close').addEventListener('click', closeModal);
  modalBackdrop.addEventListener('click', (e) => { if (e.target === modalBackdrop) closeModal(); });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      if (glassPortalEl) {
        e.preventDefault();
        closeGlassSelectMenu(true);
        return;
      }
      closeModal();
      closeAllDropdowns();
    }
  });

  /* =========================================================================
     6. LIVING MEMBRANE SOFT-BODY WATER DROPLET ENGINE (60fps rAF)
  ========================================================================= */
  const dropletStage = $('droplet-stage');
  const dCanvas = $('droplet-canvas');
  const dCtx = dCanvas.getContext('2d');
  const domDrop = {
    btnBypass: $('btn-drop-bypass'),
    btnTg: $('btn-drop-tg'),
    mergedHero: $('merged-hero'),
    bridgeLabel: $('droplet-bridge-label'),
    cornerBypass: $('corner-btn-bypass'),
    cornerTg: $('corner-btn-tg')
  };

  let stageW = 600, stageH = 320;
  let dropletRafId = 0;
  const reducedMotionMQ = window.matchMedia('(prefers-reduced-motion: reduce)');
  const isDropletAnimated = () => (
    state.animations
    && document.documentElement.getAttribute('data-animations') !== 'off'
    && !reducedMotionMQ.matches
    && !state.miniMode
    && state.activeTab === 'dashboard'
  );

  function resizeDropletCanvas() {
    const r = dropletStage.getBoundingClientRect();
    if (!r.width || !r.height) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    stageW = r.width;
    stageH = r.height;
    dCanvas.width = Math.round(stageW * dpr);
    dCanvas.height = Math.round(stageH * dpr);
    dCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
    if (!isDropletAnimated()) renderDropletFrame();
  }
  if (reducedMotionMQ.addEventListener) reducedMotionMQ.addEventListener('change', scheduleDropletLoop);
  window.addEventListener('resize', resizeDropletCanvas);
  if (typeof ResizeObserver !== 'undefined') new ResizeObserver(resizeDropletCanvas).observe(dropletStage);

  function getThemeRGB(varName) {
    const raw = getComputedStyle(document.documentElement).getPropertyValue(varName).trim();
    const parts = raw.split(',').map((n) => parseInt(n.trim(), 10));
    return parts.length === 3 && !parts.some(Number.isNaN) ? parts : [92, 235, 198];
  }

  const dropPhysics = {
    t: 0, sep: 124, sepVel: 0, targetSep: 124,
    merge: 0, mergeVel: 0, targetMerge: 0,
    squishX: 0, squishVel: 0,
    rings: [], particles: [],
    nodeCount: 36,
    nodesMerged: new Float32Array(36), nodesMergedVel: new Float32Array(36),
    nodesL: new Float32Array(36), nodesLVel: new Float32Array(36),
    nodesR: new Float32Array(36), nodesRVel: new Float32Array(36),
    px: 300, py: 160, pInside: false
  };

  const getBothMerged = () => state.bypassOn && state.tgOn && state.tgMergeEnabled && !state.bypassPausedByVpn;
  const getRestSep = () => Math.min(138, Math.max(82, stageW * 0.215));
  const getBaseR = () => Math.min(80, Math.max(54, Math.min(stageW * 0.132, stageH * 0.24)));

  function spawnRing(x, y, maxR, colorType = 'mix', width = 2.0) {
    if (!state.animations || reducedMotionMQ.matches) return;
    dropPhysics.rings.push({ x, y, r: 22, maxR, alpha: 0.78, colorType, width });
  }

  function spawnSplash(x, y, count, speedScale = 0.55) {
    if (!state.animations || reducedMotionMQ.matches) return;
    for (let i = 0; i < count; i++) {
      const a = (Math.PI * 2 * i) / count + (Math.random() - 0.5) * 0.55;
      const spd = (1.1 + Math.random() * 2.1) * speedScale;
      dropPhysics.particles.push({
        x: x + (Math.random() - 0.5) * 14, y: y + (Math.random() - 0.5) * 14,
        vx: Math.cos(a) * spd, vy: Math.sin(a) * spd,
        r: 3 + Math.random() * 4.5, life: 1, decay: 0.01 + Math.random() * 0.009
      });
    }
  }

  function exciteSoftBody(arrVel, strength = 6.2, mode = 'collide') {
    if (!state.animations || reducedMotionMQ.matches) return;
    const n = dropPhysics.nodeCount;
    for (let i = 0; i < n; i++) {
      const th = (i / n) * Math.PI * 2;
      arrVel[i] += mode === 'collide'
        ? -Math.cos(th * 2) * strength + (Math.random() - 0.5) * 1.3
        : Math.sin(th * 3 + dropPhysics.t * 2.5) * strength * 0.65;
    }
  }

  function triggerDropletPhysics(prevMerged, nextMerged, side) {
    const cx = stageW * 0.5, cy = stageH * 0.47;
    if (nextMerged) {
      dropPhysics.targetSep = 0;
      dropPhysics.targetMerge = 1;
      dropPhysics.sepVel -= 1.8;
      dropPhysics.squishVel += 0.28;
      exciteSoftBody(dropPhysics.nodesMergedVel, 7.0, 'collide');
      spawnRing(cx, cy, 220, 'mix', 2.0);
      spawnSplash(cx, cy, 8, 0.5);
    } else {
      dropPhysics.targetSep = getRestSep();
      dropPhysics.targetMerge = 0;
      if (prevMerged) {
        dropPhysics.sepVel += 3.0;
        dropPhysics.squishVel -= 0.28;
        exciteSoftBody(dropPhysics.nodesLVel, 6.0, 'collide');
        exciteSoftBody(dropPhysics.nodesRVel, 6.0, 'collide');
        spawnSplash(cx, cy, 9, 0.6);
      } else {
        const tapX = side === 'bypass' ? cx - dropPhysics.sep : cx + dropPhysics.sep;
        spawnRing(tapX, cy, 120, side === 'bypass' ? 'accent' : 'tg', 1.6);
        exciteSoftBody(side === 'bypass' ? dropPhysics.nodesLVel : dropPhysics.nodesRVel, 5.0, 'poke');
      }
    }
  }

  function traceMetaballBridge(c, x1, y1, r1, x2, y2, r2) {
    const dx = x2 - x1, dy = y2 - y1;
    const d = Math.hypot(dx, dy);
    const baseAngle = Math.atan2(dy, dx);
    const overlap = Math.max(0, 1 - d / ((r1 + r2) * 1.46));
    const spread = Math.min(1.30, 0.44 + overlap * 0.84);
    const a1Top = baseAngle - spread, a1Bot = baseAngle + spread;
    const a2Top = baseAngle + Math.PI + spread, a2Bot = baseAngle + Math.PI - spread;
    const p1x = x1 + Math.cos(a1Top) * r1, p1y = y1 + Math.sin(a1Top) * r1;
    const p4x = x1 + Math.cos(a1Bot) * r1, p4y = y1 + Math.sin(a1Bot) * r1;
    const p2x = x2 + Math.cos(a2Top) * r2, p2y = y2 + Math.sin(a2Top) * r2;
    const midX = (x1 + x2) * 0.5, midY = (y1 + y2) * 0.5;
    const nx = -Math.sin(baseAngle), ny = Math.cos(baseAngle);
    const waist = ((r1 + r2) * 0.5) * (0.11 + 0.84 * Math.pow(overlap, 0.72));

    c.beginPath();
    c.moveTo(p1x, p1y);
    c.quadraticCurveTo(midX - nx * waist, midY - ny * waist, p2x, p2y);
    c.arc(x2, y2, r2, a2Top, a2Bot, false);
    c.quadraticCurveTo(midX + nx * waist, midY + ny * waist, p4x, p4y);
    c.arc(x1, y1, r1, a1Bot, a1Top, false);
    c.closePath();
  }

  function traceSoftBlob(c, cx, cy, baseR, offsets, squashX = 0) {
    const n = offsets.length;
    const pts = [];
    for (let i = 0; i < n; i++) {
      const th = (i / n) * Math.PI * 2;
      const r = baseR + offsets[i];
      pts.push({
        x: cx + Math.cos(th) * r * (1 + squashX * 0.14),
        y: cy + Math.sin(th) * r * (1 - squashX * 0.14)
      });
    }
    c.beginPath();
    for (let i = 0; i < n; i++) {
      const p0 = pts[i], p1 = pts[(i + 1) % n];
      const mx = (p0.x + p1.x) * 0.5, my = (p0.y + p1.y) * 0.5;
      if (i === 0) c.moveTo(mx, my);
      else c.quadraticCurveTo(p0.x, p0.y, mx, my);
    }
    c.quadraticCurveTo(pts[0].x, pts[0].y, (pts[0].x + pts[1].x) * 0.5, (pts[0].y + pts[1].y) * 0.5);
    c.closePath();
  }

  function shadeGlassBlob(c, cx, cy, spanR, mode, isMerged) {
    const acc = getThemeRGB('--accent-rgb');
    const accD = getThemeRGB('--accent-deep-rgb');
    const tg = getThemeRGB('--tg-rgb');
    const tgD = getThemeRGB('--tg-deep-rgb');

    const grad = c.createRadialGradient(cx - spanR * 0.3, cy - spanR * 0.34, spanR * 0.08, cx, cy, spanR * 1.18);
    if (isMerged) {
      grad.addColorStop(0, 'rgba(255, 255, 255, 0.54)');
      grad.addColorStop(0.28, `rgba(${acc[0]}, ${acc[1]}, ${acc[2]}, 0.44)`);
      grad.addColorStop(0.64, `rgba(${Math.round((accD[0] + tgD[0]) / 2)}, ${Math.round((accD[1] + tgD[1]) / 2)}, ${Math.round((accD[2] + tgD[2]) / 2)}, 0.56)`);
      grad.addColorStop(1, 'rgba(4, 12, 14, 0.84)');
    } else if (mode === 'bypass') {
      grad.addColorStop(0, 'rgba(255, 255, 255, 0.50)');
      grad.addColorStop(0.30, `rgba(${acc[0]}, ${acc[1]}, ${acc[2]}, 0.40)`);
      grad.addColorStop(0.70, `rgba(${accD[0]}, ${accD[1]}, ${accD[2]}, 0.52)`);
      grad.addColorStop(1, 'rgba(4, 14, 12, 0.84)');
    } else if (mode === 'tg') {
      grad.addColorStop(0, 'rgba(255, 255, 255, 0.48)');
      grad.addColorStop(0.30, `rgba(${tg[0]}, ${tg[1]}, ${tg[2]}, 0.40)`);
      grad.addColorStop(0.70, `rgba(${tgD[0]}, ${tgD[1]}, ${tgD[2]}, 0.54)`);
      grad.addColorStop(1, 'rgba(5, 12, 22, 0.84)');
    } else {
      grad.addColorStop(0, 'rgba(255, 255, 255, 0.25)');
      grad.addColorStop(0.38, `rgba(${acc[0]}, ${acc[1]}, ${acc[2]}, 0.09)`);
      grad.addColorStop(0.78, 'rgba(8, 16, 15, 0.62)');
      grad.addColorStop(1, 'rgba(4, 8, 8, 0.84)');
    }

    c.save();
    c.fillStyle = grad;
    c.fill();
    c.clip();

    const topSpec = c.createRadialGradient(cx - spanR * 0.16, cy - spanR * 0.56, 4, cx - spanR * 0.12, cy - spanR * 0.44, spanR * 0.68);
    topSpec.addColorStop(0, 'rgba(255, 255, 255, 0.60)');
    topSpec.addColorStop(0.45, 'rgba(255, 255, 255, 0.13)');
    topSpec.addColorStop(1, 'rgba(255, 255, 255, 0)');
    c.fillStyle = topSpec;
    c.fillRect(cx - spanR * 1.4, cy - spanR * 1.4, spanR * 2.8, spanR * 2.8);

    const botCaustic = c.createRadialGradient(cx + spanR * 0.12, cy + spanR * 0.64, 5, cx, cy + spanR * 0.60, spanR * 0.78);
    if (isMerged || mode === 'bypass' || mode === 'tg') {
      const col = mode === 'tg' ? tg : acc;
      botCaustic.addColorStop(0, `rgba(${col[0]}, ${col[1]}, ${col[2]}, 0.52)`);
      botCaustic.addColorStop(1, 'rgba(255,255,255,0)');
    } else {
      botCaustic.addColorStop(0, 'rgba(255,255,255,0.11)');
      botCaustic.addColorStop(1, 'rgba(255,255,255,0)');
    }
    c.fillStyle = botCaustic;
    c.fillRect(cx - spanR * 1.4, cy - spanR * 1.4, spanR * 2.8, spanR * 2.8);
    c.restore();

    const rim = c.createLinearGradient(cx - spanR, cy - spanR, cx + spanR, cy + spanR);
    if (isMerged || mode === 'bypass' || mode === 'tg') {
      rim.addColorStop(0, 'rgba(255,255,255,0.92)');
      rim.addColorStop(0.42, `rgba(${acc[0]}, ${acc[1]}, ${acc[2]}, 0.56)`);
      rim.addColorStop(1, 'rgba(255,255,255,0.72)');
    } else {
      rim.addColorStop(0, 'rgba(255,255,255,0.60)');
      rim.addColorStop(0.45, 'rgba(255,255,255,0.14)');
      rim.addColorStop(1, 'rgba(255,255,255,0.34)');
    }
    c.strokeStyle = rim;
    c.lineWidth = isMerged ? 2.0 : 1.45;
    c.stroke();
  }

  function updateSoftNodes(nodes, vels, cx, cy, baseR) {
    const animate = state.animations && !reducedMotionMQ.matches;
    const n = nodes.length;
    for (let i = 0; i < n; i++) {
      if (!animate) { nodes[i] = 0; vels[i] = 0; continue; }
      const prev = nodes[(i - 1 + n) % n];
      const next = nodes[(i + 1) % n];
      const curr = nodes[i];
      const th = (i / n) * Math.PI * 2;
      let cursorForce = 0;
      if (dropPhysics.pInside) {
        const vx = cx + Math.cos(th) * (baseR + curr);
        const vy = cy + Math.sin(th) * (baseR + curr);
        const dist = Math.hypot(dropPhysics.px - vx, dropPhysics.py - vy);
        if (dist < 100) cursorForce = (1 - dist / 100) * 0.78;
      }
      vels[i] = (vels[i] + (prev + next - 2 * curr) * 0.13 - curr * 0.042 + Math.sin(th * 3 + dropPhysics.t * 1.4) * 0.09 + cursorForce) * 0.915;
    }
    for (let i = 0; i < n; i++) nodes[i] = Math.max(-18, Math.min(22, nodes[i] + vels[i]));
  }

  function renderDropletFrame() {
    stepDropletPhysics(true);
  }

  function scheduleDropletLoop() {
    if (dropletRafId) {
      cancelAnimationFrame(dropletRafId);
      dropletRafId = 0;
    }
    if (isDropletAnimated()) {
      dropletRafId = requestAnimationFrame(stepDropletPhysics);
    } else if (!state.miniMode && state.activeTab === 'dashboard' && stageW > 0 && stageH > 0) {
      renderDropletFrame();
    }
  }

  function stepDropletPhysics(singleShot = false) {
    dropletRafId = 0;
    dropPhysics.t += 0.014;
    if (!state.miniMode && state.activeTab === 'dashboard' && stageW > 0 && stageH > 0) {
      const merged = getBothMerged();
      const restSep = getRestSep();
      const baseR = getBaseR();
      const animate = isDropletAnimated() && !singleShot;

      if (!merged) {
        dropPhysics.targetSep = restSep;
        dropPhysics.targetMerge = 0;
      } else {
        dropPhysics.targetSep = 0;
        dropPhysics.targetMerge = 1;
      }
      if (!animate) {
        dropPhysics.sep = dropPhysics.targetSep;
        dropPhysics.merge = dropPhysics.targetMerge;
        dropPhysics.squishX = 0;
      } else {
        dropPhysics.sepVel = (dropPhysics.sepVel + (dropPhysics.targetSep - dropPhysics.sep) * 0.025) * 0.84;
        dropPhysics.sep = Math.max(0, dropPhysics.sep + dropPhysics.sepVel);
        dropPhysics.mergeVel = (dropPhysics.mergeVel + (dropPhysics.targetMerge - dropPhysics.merge) * 0.032) * 0.84;
        dropPhysics.merge = Math.max(0, Math.min(1, dropPhysics.merge + dropPhysics.mergeVel));
        dropPhysics.squishVel = (dropPhysics.squishVel + (0 - dropPhysics.squishX) * 0.055) * 0.86;
        dropPhysics.squishX += dropPhysics.squishVel;
      }

      const cx = stageW * 0.5, cy = stageH * 0.47;
      const floatL = animate ? Math.sin(dropPhysics.t * 1.05) * (2.5 * (1 - dropPhysics.merge)) : 0;
      const floatR = animate ? Math.cos(dropPhysics.t * 0.92 + 1.1) * (2.5 * (1 - dropPhysics.merge)) : 0;
      const x1 = cx - dropPhysics.sep, x2 = cx + dropPhysics.sep;
      const y1 = cy + floatL, y2 = cy + floatR;
      const mergedR = baseR * 1.38;
      const rL = (state.bypassOn ? baseR * 1.04 : baseR * 0.96) * (1 - dropPhysics.merge) + mergedR * dropPhysics.merge;
      const rR = (state.tgOn ? baseR * 1.04 : baseR * 0.96) * (1 - dropPhysics.merge) + mergedR * dropPhysics.merge;

      dCtx.clearRect(0, 0, stageW, stageH);
      const acc = getThemeRGB('--accent-rgb');
      const tg = getThemeRGB('--tg-rgb');

      const glow = dCtx.createRadialGradient(cx, cy, 16, cx, cy, mergedR * 2.1);
      if (merged) {
        glow.addColorStop(0, `rgba(${acc[0]}, ${acc[1]}, ${acc[2]}, 0.30)`);
        glow.addColorStop(0.5, `rgba(${tg[0]}, ${tg[1]}, ${tg[2]}, 0.14)`);
        glow.addColorStop(1, 'rgba(0,0,0,0)');
      } else if (state.bypassOn || state.tgOn) {
        const col = state.bypassOn ? acc : tg;
        glow.addColorStop(0, `rgba(${col[0]}, ${col[1]}, ${col[2]}, 0.16)`);
        glow.addColorStop(1, 'rgba(0,0,0,0)');
      } else {
        glow.addColorStop(0, 'rgba(255,255,255,0.03)');
        glow.addColorStop(1, 'rgba(0,0,0,0)');
      }
      dCtx.fillStyle = glow;
      dCtx.fillRect(0, 0, stageW, stageH);

      for (let i = dropPhysics.rings.length - 1; i >= 0; i--) {
        const rg = dropPhysics.rings[i];
        rg.r += (rg.maxR - rg.r) * 0.046;
        rg.alpha *= 0.955;
        if (rg.alpha < 0.015) { dropPhysics.rings.splice(i, 1); continue; }
        dCtx.beginPath();
        dCtx.arc(rg.x, rg.y, rg.r, 0, Math.PI * 2);
        const col = rg.colorType === 'tg' ? tg : acc;
        dCtx.strokeStyle = `rgba(${col[0]}, ${col[1]}, ${col[2]}, ${rg.alpha.toFixed(2)})`;
        dCtx.lineWidth = rg.width;
        dCtx.stroke();
      }

      updateSoftNodes(dropPhysics.nodesL, dropPhysics.nodesLVel, x1, y1, rL);
      updateSoftNodes(dropPhysics.nodesR, dropPhysics.nodesRVel, x2, y2, rR);
      updateSoftNodes(dropPhysics.nodesMerged, dropPhysics.nodesMergedVel, cx, cy, mergedR);

      const dist = Math.hypot(x2 - x1, y2 - y1);
      if (dist < 22) {
        dCtx.save();
        dCtx.shadowColor = 'rgba(0,0,0,0.48)';
        dCtx.shadowBlur = 34;
        dCtx.shadowOffsetY = 16;
        traceSoftBlob(dCtx, cx, cy, mergedR, dropPhysics.nodesMerged, dropPhysics.squishX);
        shadeGlassBlob(dCtx, cx, cy, mergedR, 'mix', true);
        dCtx.restore();
      } else if (dist < (rL + rR) * 1.44) {
        dCtx.save();
        dCtx.shadowColor = 'rgba(0,0,0,0.46)';
        dCtx.shadowBlur = 32;
        dCtx.shadowOffsetY = 14;
        traceMetaballBridge(dCtx, x1, y1, rL, x2, y2, rR);
        shadeGlassBlob(dCtx, cx, cy, Math.max(mergedR, dist * 0.5 + rL), 'mix', merged || dropPhysics.merge > 0.35);
        dCtx.restore();
      } else {
        dCtx.save();
        dCtx.shadowColor = 'rgba(0,0,0,0.44)';
        dCtx.shadowBlur = 28;
        dCtx.shadowOffsetY = 12;
        traceSoftBlob(dCtx, x1, y1, rL, dropPhysics.nodesL, 0);
        shadeGlassBlob(dCtx, x1, y1, rL, state.bypassOn && !state.bypassPausedByVpn ? 'bypass' : 'off', false);
        dCtx.restore();

        dCtx.save();
        dCtx.shadowColor = 'rgba(0,0,0,0.44)';
        dCtx.shadowBlur = 28;
        dCtx.shadowOffsetY = 12;
        traceSoftBlob(dCtx, x2, y2, rR, dropPhysics.nodesR, 0);
        shadeGlassBlob(dCtx, x2, y2, rR, state.tgOn ? 'tg' : 'off', false);
        dCtx.restore();
      }

      for (let i = dropPhysics.particles.length - 1; i >= 0; i--) {
        const p = dropPhysics.particles[i];
        p.x += p.vx; p.y += p.vy; p.vx *= 0.965; p.vy *= 0.965; p.life -= p.decay;
        if (p.life <= 0) { dropPhysics.particles.splice(i, 1); continue; }
        dCtx.save();
        dCtx.beginPath();
        dCtx.arc(p.x, p.y, p.r * p.life, 0, Math.PI * 2);
        dCtx.fillStyle = `rgba(${acc[0]}, ${acc[1]}, ${acc[2]}, ${(p.life * 0.68).toFixed(2)})`;
        dCtx.fill();
        dCtx.restore();
      }

      const btnSize = Math.round(baseR * 2.15);
      domDrop.btnBypass.style.width = `${btnSize}px`;
      domDrop.btnBypass.style.height = `${btnSize}px`;
      domDrop.btnTg.style.width = `${btnSize}px`;
      domDrop.btnTg.style.height = `${btnSize}px`;
      domDrop.btnBypass.style.left = `${x1}px`;
      domDrop.btnBypass.style.top = `${y1}px`;
      domDrop.btnTg.style.left = `${x2}px`;
      domDrop.btnTg.style.top = `${y2}px`;
      domDrop.mergedHero.style.left = `${cx}px`;
      domDrop.mergedHero.style.top = `${cy}px`;

      const showMerged = merged && dist < 44;
      domDrop.mergedHero.classList.toggle('visible', showMerged);
      domDrop.btnBypass.classList.toggle('hidden-merged', merged && dist < 88);
      domDrop.btnTg.classList.toggle('hidden-merged', merged && dist < 88);
    }
    if (!singleShot && isDropletAnimated()) {
      dropletRafId = requestAnimationFrame(stepDropletPhysics);
    }
  }

  dropletStage.addEventListener('pointermove', (e) => {
    const r = dropletStage.getBoundingClientRect();
    dropPhysics.px = e.clientX - r.left;
    dropPhysics.py = e.clientY - r.top;
    dropPhysics.pInside = true;
  });
  dropletStage.addEventListener('pointerleave', () => { dropPhysics.pInside = false; });

  /* =========================================================================
     7. CORE STATE MUTATORS & HYDRATION (Exact UI API v1 contracts)
  ========================================================================= */
  async function installComponentInShell(component, label) {
    if (api.connected) {
      if (api.hasCap('post', 'start-update')) {
        const res = await api.post('start-update', { component });
        if (res && res.operationId) {
          const op = await api.pollOperation(res.operationId, label);
          return op && op.state === 'done';
        }
        return true;
      }
      if (api.hasCap('post', 'install-component')) {
        await api.post('install-component', { component });
        return true;
      }
      return false;
    }
    await new Promise((r) => setTimeout(r, 480));
    if (component === 'core') state.corePresent = true;
    if (component === 'proxy') state.tgInstalled = true;
    return true;
  }

  async function toggleBypass(nextState) {
    if (state.externalInstall) {
      showToast('Обнаружена сторонняя установка zapret — переключатель заблокирован');
      return;
    }
    if (!state.corePresent && nextState) {
      const ok = await installComponentInShell('core', 'Установка ядра zapret…');
      if (!ok) return;
      await refreshStateFromApi();
      await loadStrategiesFromApi();
      syncAllUI();
      if (!state.corePresent) return;
    }

    const prevMerged = getBothMerged();
    state.bypassStarting = nextState;
    syncAllUI();

    if (api.connected) {
      try {
        const wanted = state.bypassPausedByVpn ? false : nextState;
        setBusy(true, wanted ? 'Включение обхода…' : 'Остановка обхода…');
        await api.post('set-bypass', { enabled: wanted });
        await refreshStateFromApi();
      } catch (err) {
        showToast(`Ошибка обхода: ${err.message}`);
      } finally {
        state.bypassStarting = false;
        setBusy(false);
      }
    } else {
      await new Promise((r) => setTimeout(r, 240));
      state.bypassStarting = false;
      if (state.bypassPausedByVpn) {
        state.bypassPausedByVpn = false;
        state.bypassOn = false;
      } else {
        state.bypassOn = nextState;
      }
      state.serviceState = state.bypassOn ? 'running' : 'stopped';
      state.winwsCount = state.bypassOn ? 1 : 0;
      state.activeStrategy = state.bypassOn ? state.selectedStrategy : '';
    }

    const nextMerged = getBothMerged();
    triggerDropletPhysics(prevMerged, nextMerged, 'bypass');
    syncAllUI();
    addLog('engine', state.bypassOn ? 'ok' : 'info', state.bypassOn
      ? `Обход включён (${state.activeStrategy || state.selectedStrategy})`
      : 'Обход остановлен');
    showToast(state.bypassOn
      ? (nextMerged ? 'Обход и Telegram объединены в единый контур' : `Обход активен: ${state.activeStrategy || state.selectedStrategy}`)
      : 'Обход блокировок выключен');
  }

  async function toggleTelegram(nextState) {
    const prevMerged = getBothMerged();
    if (!state.tgInstalled && nextState) {
      setBusy(true, 'Установка прокси Telegram…');
      try {
        const ok = await installComponentInShell('proxy', 'Установка прокси Telegram…');
        if (!ok) return;
        if (api.connected) await refreshStateFromApi();
        else state.tgInstalled = true;
      } catch (err) {
        showToast(`Не удалось установить прокси: ${err.message}`);
        return;
      } finally {
        setBusy(false);
      }
      if (!state.tgInstalled) {
        syncAllUI();
        return;
      }
    }

    if (api.connected) {
      try {
        setBusy(true, nextState ? 'Запуск прокси…' : 'Остановка прокси…');
        await api.post('set-proxy', { enabled: nextState });
        await refreshStateFromApi();
      } catch (err) {
        showToast(`Ошибка прокси: ${err.message}`);
      } finally {
        setBusy(false);
      }
    } else {
      state.tgOn = nextState;
    }

    const nextMerged = getBothMerged();
    triggerDropletPhysics(prevMerged, nextMerged, 'tg');
    syncAllUI();
    addLog('proxy', state.tgOn ? 'ok' : 'info', state.tgOn
      ? `Прокси Telegram работает на 127.0.0.1:${state.proxySettings.port}`
      : 'Прокси Telegram остановлен');
    showToast(state.tgOn ? 'Прокси Telegram запущен' : 'Прокси Telegram остановлен');
  }

  function applyColorMode(mode) {
    state.colorMode = mode;
    let resolved = mode;
    if (mode === 'system') {
      resolved = window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
    }
    document.documentElement.classList.add('theme-switching');
    document.documentElement.setAttribute('data-color-mode', resolved);
    requestAnimationFrame(() => requestAnimationFrame(() => document.documentElement.classList.remove('theme-switching')));
  }

  function setTheme(themeName) {
    state.theme = themeName;
    document.documentElement.classList.add('theme-switching');
    document.documentElement.setAttribute('data-theme', themeName);
    document.querySelectorAll('.theme-orb[data-set-theme], .theme-choice[data-set-theme]').forEach((item) => {
      const isMatch = item.dataset.setTheme === themeName;
      item.classList.toggle('active', isMatch);
      if (item.hasAttribute('aria-pressed')) item.setAttribute('aria-pressed', isMatch ? 'true' : 'false');
    });
    requestAnimationFrame(() => requestAnimationFrame(() => document.documentElement.classList.remove('theme-switching')));
    addLog('app', 'info', `Атмосфера Liquid Glass: ${themeName}`);
  }

  function switchTab(tabId) {
    state.activeTab = tabId;
    document.querySelectorAll('#main-nav .nav-item[data-tab]').forEach((b) => {
      b.classList.toggle('active', b.dataset.tab === tabId);
    });
    if (typeof layoutPriorityNav === 'function') layoutPriorityNav();
    closeAllDropdowns();
    document.querySelectorAll('.view-container').forEach((v) => {
      v.classList.toggle('active', v.id === `view-${tabId}`);
    });
    if (tabId === 'dashboard') resizeDropletCanvas();
    if (tabId === 'strategies' && api.connected) {
      const target = state.inspectedStrategy || state.selectedStrategy;
      if (target) loadStrategyDetails(target);
    }
    if (tabId === 'lists' && api.connected) loadActiveListFromApi();
    if (tabId === 'profiles' && api.connected) { loadProfilesFromApi(); loadGamingPresetsFromApi(); loadRecordAppsFromApi(); }
    if (tabId === 'updates' && api.connected) loadUpdatesAndMaintenance();
    if (tabId === 'logs') {
      if (api.connected) fetchLogsFromApi(state.activeLogSource);
      else renderLogs();
    }
  }

  function updateMiniToggleBtn(enabled) {
    const btn = $('btn-mini-toggle');
    if (!btn) return;
    btn.title = enabled ? 'Полное окно' : 'Мини-окно';
    btn.setAttribute('aria-label', enabled ? 'Полное окно' : 'Мини-окно');
    btn.innerHTML = enabled
      ? '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M13.5 10.5 20.5 3.5"></path><path d="M15 3.5h5.5V9"></path><path d="M10.5 13.5 3.5 20.5"></path><path d="M9 20.5H3.5V15"></path></svg>'
      : '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20.5 3.5 14 10"></path><path d="M14 4.5V10h5.5"></path><path d="M3.5 20.5 10 14"></path><path d="M10 19.5V14H4.5"></path></svg>';
  }

  function setMiniMode(enabled) {
    state.miniMode = enabled;
    document.body.classList.toggle('mini-mode', enabled);
    updateMiniToggleBtn(enabled);
    if (!enabled) {
      resizeDropletCanvas();
      scheduleDropletLoop();
    }
  }

  /* =========================================================================
     8. RENDERERS FOR ALL 11 VIEWS
  ========================================================================= */
  function syncAllUI() {
    $('brand-version').textContent = state.appVersion;
    $('mini-version').textContent = state.appVersion;
    $('upd-app-current').textContent = state.appVersion;
    $('sup-app-ver').textContent = `ZapretXmel ${state.appVersion}`;
    $('ov-core-ver').textContent = state.corePresent ? (state.coreVersion || 'неизвестно') : 'не установлено';

    // Update banner
    $('update-banner').classList.toggle('visible', state.updateAvailable && !state.updateBannerDismissed);
    if (state.updateBannerText) $('update-banner-text').textContent = state.updateBannerText;
    $('btn-mini-updates').style.display = state.updateAvailable ? 'block' : 'none';
    $('external-install-banner').classList.toggle('visible', state.externalInstall);

    // Droplets & Mini power buttons
    let bypassPill = 'ВЫКЛ';
    if (state.externalInstall) bypassPill = 'НЕДОСТУПЕН';
    else if (!state.corePresent) bypassPill = 'НЕ УСТАНОВЛЕНО';
    else if (state.bypassStarting) bypassPill = 'ЗАПУСКАЕТСЯ';
    else if (state.bypassPausedByVpn) bypassPill = 'ПАУЗА (VPN)';
    else if (state.bypassOn) bypassPill = 'АКТИВЕН';

    const bypassLit = state.bypassOn && !state.bypassPausedByVpn;
    domDrop.btnBypass.classList.toggle('is-on', bypassLit);
    domDrop.btnBypass.setAttribute('aria-pressed', String(bypassLit));
    domDrop.btnBypass.disabled = state.busy || state.externalInstall;
    $('drop-bypass-pill').textContent = bypassPill;
    $('drop-bypass-sub').textContent = !state.corePresent
      ? 'нажмите, чтобы установить ядро'
      : (state.activeStrategy || state.selectedStrategy || 'стратегия не выбрана');

    let tgPill = 'НЕ УСТАНОВЛЕН';
    let tgSub = 'нажмите, чтобы установить';
    if (state.tgInstalled) {
      tgPill = state.tgOn ? 'РАБОТАЕТ' : 'ОСТАНОВЛЕН';
      tgSub = state.tgOn
        ? (state.proxyConnected ? `подключён (:${state.proxySettings.port})` : `127.0.0.1:${state.proxySettings.port}`)
        : 'нажмите для запуска';
    }
    domDrop.btnTg.classList.toggle('is-on', state.tgOn);
    domDrop.btnTg.setAttribute('aria-pressed', String(state.tgOn));
    $('drop-tg-pill').textContent = tgPill;
    $('drop-tg-sub').textContent = tgSub;

    const merged = getBothMerged();
    domDrop.bridgeLabel.textContent = merged ? 'СВОБОДНЫЙ ИНТЕРНЕТ' : 'НЕЗАВИСИМО';
    domDrop.bridgeLabel.classList.toggle('merged', merged);
    $('merged-sub-strat').textContent = `${state.activeStrategy || state.selectedStrategy || 'обход'} + Telegram`;
    domDrop.cornerBypass.classList.toggle('on-bypass', bypassLit);
    domDrop.cornerTg.classList.toggle('on-tg', state.tgOn);

    // Mini window sync
    $('mini-btn-bypass').classList.toggle('is-on', bypassLit);
    $('mini-btn-bypass').disabled = state.busy || state.externalInstall;
    $('mini-bypass-pill').textContent = bypassPill;
    $('mini-bypass-sub').textContent = state.selectedStrategy || 'не выбрана';
    $('mini-btn-tg').classList.toggle('is-tg-on', state.tgOn);
    $('mini-tg-pill').textContent = tgPill;
    $('mini-tg-sub').textContent = tgSub;

    // Dashboard strategy strip & status card
    const stratMeta = $('overview-strat-meta');
    const pendingDiff = state.bypassOn && state.activeStrategy && state.selectedStrategy && state.activeStrategy !== state.selectedStrategy;
    if (!state.corePresent) {
      stratMeta.textContent = 'Ядро zapret не установлено';
    } else if (state.bypassPausedByVpn) {
      stratMeta.textContent = 'Стратегия обхода · на паузе из-за VPN';
    } else if (pendingDiff) {
      stratMeta.textContent = `Работает «${state.activeStrategy}», выбрана «${state.selectedStrategy}»`;
    } else if (state.bypassOn) {
      stratMeta.textContent = 'Стратегия обхода · активна сейчас';
    } else {
      stratMeta.textContent = 'Стратегия обхода · выбрана, но не включена';
    }
    stratMeta.classList.toggle('active', bypassLit && !pendingDiff);
    if ($('overview-strat-select').value !== state.selectedStrategy && openGlassSelect !== $('overview-strat-select')) {
      $('overview-strat-select').value = state.selectedStrategy;
    }
    $('btn-overview-apply').textContent = !state.bypassOn
      ? 'Применить и включить'
      : (pendingDiff ? 'Применить и перезапустить' : 'Выключить обход');

    const svcRunning = state.serviceState === 'running';
    const svcPending = state.serviceState === 'start_pending' || state.serviceState === 'stop_pending';
    $('dot-service').className = `status-dot ${svcRunning ? 'on' : svcPending ? 'warn' : ''}`;
    $('txt-service').textContent = `служба: ${SERVICE_LABELS[state.serviceState] || state.serviceState}`;
    $('dot-winws').className = `status-dot ${state.winwsCount > 0 ? 'on' : ''}`;
    $('txt-winws').textContent = `winws: ${state.winwsCount}`;
    $('ov-launch-mode').textContent = state.runMode === 'service' ? 'служба Windows' : 'обычный процесс';
    $('ov-strat-count').textContent = String(state.strategyCount || state.strategies.length);

    const netEl = $('ov-network-status');
    netEl.textContent = state.networkLabel || '—';
    netEl.className = `kv-val ${state.networkQuality === 'unstable' ? 'warn' : state.networkQuality === 'offline' ? 'err' : 'accent'}`;

    const activeProfs = state.profiles.filter((p) => p.active);
    const profEl = $('ov-active-profiles');
    profEl.textContent = activeProfs.length ? activeProfs.map((p) => p.name).join(', ') : 'нет';
    profEl.className = `kv-val ${activeProfs.length ? 'accent' : 'muted'}`;

    const vpnEl = $('ov-vpn-status');
    vpnEl.textContent = state.bypassPausedByVpn
      ? 'обход на паузе (VPN активен)'
      : (state.vpnCurrent || 'не обнаружен');
    vpnEl.className = `kv-val ${state.bypassPausedByVpn ? 'warn' : 'muted'}`;
    $('chk-pause-vpn').checked = Boolean(state.pauseForVpn);
    $('select-vpn-target').disabled = !state.pauseForVpn;

    // AI DNS status & button
    const aiBtn = $('btn-ai-dns');
    const aiLbl = $('btn-ai-dns-label');
    const aiStatusEl = $('ov-ai-dns-status');
    const aiDetailEl = $('ov-ai-dns-detail');
    if (aiBtn) {
      const canAiDns = !api.connected || api.hasCap('get', 'ai-dns');
      aiBtn.style.display = canAiDns ? '' : 'none';
      aiBtn.classList.toggle('on-aidns', Boolean(state.aiDns.readable && state.aiDns.enabled));
      aiBtn.classList.toggle('is-unavailable', !state.aiDns.readable);
      aiBtn.disabled = state.busy;
      aiBtn.title = state.aiDns.readable
        ? 'Включить или отключить AI DNS в системном hosts'
        : 'Системный файл hosts недоступен — проверьте права администратора';
      if (aiLbl) aiLbl.textContent = !state.aiDns.readable ? 'AI DNS (нет прав)' : (state.aiDns.enabled ? 'AI DNS: вкл' : 'AI DNS');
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
        if (state.aiDns.entries > 0) parts.push(`записей: ${state.aiDns.entries}`);
        if (reached.length) parts.push(`HTTPS OK: ${reached.join(', ')}`);
        aiDetailEl.textContent = parts.join(' · ');
        aiDetailEl.classList.remove('u-hidden');
      } else {
        aiDetailEl.classList.add('u-hidden');
      }
    }

    // YouTube WS selector (only when modes.length > 0)
    const ytBar = $('yt-ws-bar');
    const ytSeg = $('yt-ws-seg');
    if (ytBar && ytSeg) {
      const modes = Array.isArray(state.youtubeWs.modes) ? state.youtubeWs.modes : [];
      const showYt = modes.length > 0 && (!api.connected || api.hasCap('get', 'youtube-ws'));
      ytBar.classList.toggle('u-hidden', !showYt);
      if (showYt) {
        clearEl(ytSeg);
        modes.forEach((m) => {
          ytSeg.appendChild(el('button', {
            type: 'button',
            className: 'seg-btn' + (state.youtubeWs.mode === m ? ' active' : ''),
            text: m,
            disabled: state.busy,
            onClick: () => setYoutubeWsMode(m),
          }));
        });
      }
    }

    const ovTg = $('ov-tg-status');
    if (!state.tgInstalled) {
      ovTg.textContent = 'не установлен';
      ovTg.className = 'kv-val muted';
    } else if (!state.tgOn) {
      ovTg.textContent = `остановлен${state.proxyVersion ? ' · ' + state.proxyVersion : ''}`;
      ovTg.className = 'kv-val muted';
    } else if (state.proxyConnected) {
      ovTg.textContent = `подключён (:${state.proxySettings.port})`;
      ovTg.className = 'kv-val ok';
    } else {
      ovTg.textContent = `работает, не добавлен в Telegram (:${state.proxySettings.port})`;
      ovTg.className = 'kv-val warn';
    }
    $('ov-footer-tg').textContent = `прокси: ${ovTg.textContent}`;

    // Telegram view sync
    $('tg-panel-state').textContent = !state.tgInstalled
      ? 'Прокси не установлен'
      : (state.tgOn ? 'Прокси работает' : 'Прокси остановлен');
    $('btn-tg-page-toggle').textContent = !state.tgInstalled
      ? 'Установить'
      : (state.tgOn ? 'Остановить' : 'Запустить');
    $('tg-local-addr').textContent = state.tgInstalled ? `127.0.0.1:${state.proxySettings.port}` : '—';

    const tgConnNote = $('tg-connection-note');
    const tgStuckBar = $('tg-tls-hint-bar');
    if (state.tgOn && state.proxyStuck) {
      tgConnNote.style.display = 'none';
      tgStuckBar.style.display = 'flex';
      const offerNoTls = Boolean(state.proxySettings.cfproxy && !state.proxySettings.no_secure);
      $('tg-stuck-text').textContent = offerNoTls
        ? 'Telegram подключается к прокси, но до серверов не доходит ничего. Похоже, провайдер режет TLS к Cloudflare.'
        : 'Telegram подключается к прокси, но до серверов не доходит ничего. Попробуйте свой домен Cloudflare или Worker.';
      $('btn-tg-notls-restart').style.display = offerNoTls ? 'inline-flex' : 'none';
    } else if (state.tgOn) {
      tgStuckBar.style.display = 'none';
      tgConnNote.style.display = 'block';
      tgConnNote.textContent = state.proxyConnected
        ? 'Telegram подключён к прокси — всё на месте.'
        : 'Прокси запущен, но Telegram к нему ещё не подключился. Нажмите «Открыть в Telegram».';
      tgConnNote.style.color = state.proxyConnected ? 'var(--ok)' : 'var(--warn)';
    } else {
      tgConnNote.style.display = 'none';
      tgStuckBar.style.display = 'none';
    }

    // Footer status strip
    $('foot-dot-bypass').className = `status-dot ${state.bypassPausedByVpn ? 'warn' : bypassLit ? 'on' : ''}`;
    $('foot-txt-bypass').textContent = state.bypassPausedByVpn
      ? 'обход на паузе (VPN)'
      : (bypassLit ? `обход активен · ${state.activeStrategy || state.selectedStrategy}` : 'обход выключен');
    $('foot-dot-tg').className = `status-dot ${state.tgOn ? 'on' : ''}`;
    $('foot-txt-tg').textContent = !state.tgInstalled
      ? 'прокси Telegram не установлен'
      : (state.tgOn ? 'прокси Telegram работает' : 'прокси Telegram остановлен');

    const modeBadge = $('api-mode-badge');
    modeBadge.textContent = api.connected ? 'UI API v1' : 'ДЕМО-РЕЖИМ';
    modeBadge.classList.toggle('live', api.connected);

    // Other views sync
    $('sup-strat').textContent = state.activeStrategy || state.selectedStrategy || '—';
    $('log-pid').textContent = state.winwsCount > 0 ? `активен (${state.winwsCount})` : '—';
    const ipsetLabels = { any: 'любые адреса', loaded: 'по списку', none: 'выключен' };
    $('upd-ipset-mode').textContent = ipsetLabels[state.ipsetMode] || state.ipsetMode;

    renderQuickCheckBox();
    renderStrategies();
    renderUpdatesView();
  }

  function renderQuickCheckBox() {
    const out = $('quick-check-output');
    const bar = $('quick-check-repair-bar');
    const last = $('ov-last-check');
    if (state.repairRunning) {
      bar.style.display = 'flex';
      $('btn-start-repair').style.display = 'none';
      $('btn-cancel-repair').style.display = 'inline-flex';
      return;
    }
    $('btn-start-repair').style.display = 'inline-flex';
    $('btn-cancel-repair').style.display = 'none';

    const res = state.quickCheckResult;
    if (!res) {
      out.textContent = 'Проверки ещё не было';
      last.textContent = 'Проверки ещё не было';
      bar.style.display = 'none';
      return;
    }
    clearEl(out);
    if (res.messageOnly) {
      out.textContent = res.messageOnly;
      last.textContent = res.messageOnly;
      bar.style.display = res.showRepair ? 'flex' : 'none';
      return;
    }
    if (!res.judged) {
      out.appendChild(el('div', { className: 'qc-line-note', text: res.verdict || 'Проверка не вынесла оценку.' }));
      last.textContent = res.verdict || 'Нет оценки';
      bar.style.display = 'flex';
      return;
    }
    if (res.broken && res.broken.length) {
      out.appendChild(el('div', { className: 'qc-line-err', text: `✗ Не работает: ${res.broken.join(', ')}` }));
    }
    if (res.working && res.working.length) {
      out.appendChild(el('div', { className: 'qc-line-ok', text: `✓ Работает: ${res.working.join(', ')}` }));
    }
    if (res.notes && res.notes.length) {
      out.appendChild(el('div', { className: 'qc-line-note', text: res.notes.join(' · ') }));
    } else if (res.verdict) {
      out.appendChild(el('div', { className: 'qc-line-note', text: res.verdict }));
    }
    const hasProblem = Boolean(res.broken && res.broken.length);
    bar.style.display = hasProblem ? 'flex' : 'none';
    last.textContent = hasProblem
      ? `✗ Не работает: ${res.broken.join(', ')}`
      : `✓ Всё работает (${(res.working || []).length})`;
  }

  function populateStrategySelect() {
    const sel = $('overview-strat-select');
    clearEl(sel);
    if (!state.strategies.length) {
      sel.appendChild(el('option', { value: '', text: 'Нет доступных стратегий' }));
      return;
    }
    state.strategies.forEach((s) => {
      const label = (state.favorites.has(s.name) ? '★ ' : '') + s.name;
      sel.appendChild(el('option', { value: s.name, text: label }));
    });
    sel.value = state.selectedStrategy;
  }

  function populateVpnSelect() {
    const sel = $('select-vpn-target');
    clearEl(sel);
    sel.appendChild(el('option', { value: 'auto', text: 'Автоопределение VPN' }));
    let matchedCurrent = state.vpnCurrent === 'Автоопределение VPN' || !state.vpnCurrent;
    (state.vpnAdapters || []).forEach((adapter) => {
      const val = `adapter:${adapter}`;
      if (state.vpnCurrent && state.vpnCurrent.includes(adapter)) {
        matchedCurrent = true;
        state.vpnTargetValue = val;
      }
      sel.appendChild(el('option', { value: val, text: `Адаптер: ${adapter}` }));
    });
    if (!matchedCurrent && state.vpnCurrent) {
      sel.appendChild(el('option', { value: 'current-app', text: state.vpnCurrent }));
      state.vpnTargetValue = 'current-app';
    } else if (matchedCurrent && state.vpnCurrent === 'Автоопределение VPN') {
      state.vpnTargetValue = 'auto';
    }
    sel.appendChild(el('option', { value: 'application', text: 'Выбрать программу…' }));
    sel.value = state.vpnTargetValue;
  }

  function renderStrategies() {
    const grid = $('strategy-grid');
    clearEl(grid);
    const q = state.strategySearch.trim().toLowerCase();
    const list = state.strategies.filter((s) => !q || s.name.toLowerCase().includes(q));

    if (!list.length) {
      grid.appendChild(el('div', { className: 'empty-state', text: 'Стратегии не найдены. Очистите поиск или добавьте .bat файл.' }));
    } else {
      list.forEach((s) => {
        const isActive = state.bypassOn && s.name === state.activeStrategy;
        const isSelected = s.name === state.selectedStrategy;
        const isFav = state.favorites.has(s.name);
        const badges = [];
        if (s.checkStatus === 'error') badges.push(el('span', { className: 'strategy-badge err', text: 'ошибка' }));
        if (isActive) badges.push(el('span', { className: 'strategy-badge ok', text: 'активна' }));
        else if (isSelected) badges.push(el('span', { className: 'strategy-badge', text: 'выбрана' }));
        const btn = el('button', {
          type: 'button',
          className: 'strategy-item' + (s.name === state.inspectedStrategy ? ' selected' : ''),
          onClick: () => {
            state.inspectedStrategy = s.name;
            loadStrategyDetails(s.name);
            renderStrategies();
          }
        },
          el('span', { className: 'strategy-item-name', text: `${isFav ? '★ ' : ''}${s.name}` }),
          ...badges
        );
        grid.appendChild(btn);
      });
    }

    const cur = state.strategies.find((x) => x.name === state.inspectedStrategy) || state.strategies[0];
    if (!cur) {
      $('strat-detail-name').textContent = 'Нет стратегий';
      $('strat-sections').textContent = '0';
      $('strat-lists-count').textContent = '0';
      $('strat-stability').textContent = '—';
      $('strat-scores').textContent = '—';
      clearEl($('strat-rule-list'));
      return;
    }

    $('strat-detail-name').textContent = cur.name;
    const sections = Array.isArray(cur.sections) ? cur.sections : [];
    const uniqueLists = new Set(sections.flatMap((sec) => Array.isArray(sec.lists) ? sec.lists : []));
    $('strat-sections').textContent = String(sections.length);
    $('strat-lists-count').textContent = String(uniqueLists.size);

    const launchRow = $('strat-launch-row');
    if (cur.checkStatus === 'error') {
      launchRow.style.display = 'flex';
      $('strat-launch-status').textContent = 'не запускается';
    } else {
      launchRow.style.display = 'none';
    }

    $('strat-stability').textContent = cur.stability || 'пока мало проверок';
    $('strat-stability').className = `kv-val ${cur.stability ? 'ok' : 'muted'}`;

    const ratesText = Array.isArray(cur.serviceRates) && cur.serviceRates.length
      ? cur.serviceRates.map((r) => `${r.service} ${r.percent}%`).join(' · ')
      : 'пока мало проверок';
    $('strat-scores').textContent = ratesText;

    const failRow = $('strat-failure-row');
    const fw = cur.failureWindow;
    const fwText = Array.isArray(fw) && fw.length === 2
      ? `${String(fw[0]).padStart(2, '0')}:00–${String(fw[1]).padStart(2, '0')}:00`
      : (typeof fw === 'string' ? fw : '');
    if (fwText) {
      failRow.style.display = 'flex';
      $('strat-failure-window').textContent = fwText;
    } else {
      failRow.style.display = 'none';
    }

    $('btn-strat-fav').textContent = state.favorites.has(cur.name) ? 'Убрать из избранного' : 'В избранное';

    const ruleList = $('strat-rule-list');
    clearEl(ruleList);
    if (!sections.length) {
      ruleList.appendChild(el('div', { className: 'empty-state', text: 'Секции обхода не загружены или отсутствуют.' }));
      return;
    }
    sections.forEach((sec, idx) => {
      const listsStr = Array.isArray(sec.lists) ? sec.lists.join(', ') : (sec.lists || '');
      const protoStr = Array.isArray(sec.protocols)
        ? (sec.protocols.map((p) => (Array.isArray(p) ? `${p[0]} ${p[1]}` : String(p))).join(', ') || 'Весь трафик')
        : (sec.protocols || '');
      const methodStr = Array.isArray(sec.methods)
        ? sec.methods.join(', ')
        : (sec.methods || '');
      const left = el('div', { className: 'rule-left' },
        el('span', { className: 'rule-idx', text: `${idx + 1}.` }),
        el('span', { className: 'rule-proto', text: protoStr }),
        listsStr ? el('span', { className: 'rule-listname', text: `· ${listsStr}` }) : null
      );
      ruleList.appendChild(el('div', { className: 'rule-row' },
        left,
        el('span', { className: 'rule-method', text: methodStr })
      ));
    });
  }

  async function loadStrategyDetails(name) {
    if (!name || !api.connected || !api.hasCap('post', 'strategy-details')) return;
    try {
      const d = await api.post('strategy-details', { name });
      const target = state.strategies.find((s) => s.name === name);
      if (target && d) {
        if (typeof d.favorite === 'boolean') {
          if (d.favorite) state.favorites.add(name);
          else state.favorites.delete(name);
        }
        target.stability = d.stability || '';
        target.serviceRates = Array.isArray(d.serviceRates) ? d.serviceRates : [];
        target.failureWindow = d.failureWindow || '';
        target.sections = Array.isArray(d.sections) ? d.sections : [];
        populateStrategySelect();
        renderStrategies();
      }
    } catch {}
  }

  function renderAutopick() {
    const wrap = $('autopick-targets');
    clearEl(wrap);
    const dpiOn = Boolean(state.targets.find((t) => t.id === 'dpi')?.on);
    let activeSrv = 0, totalChk = 0;
    state.targets.forEach((t) => {
      const isDpi = t.id === 'dpi';
      if (t.on && !isDpi) { activeSrv++; totalChk += t.checks; }
      const btn = el('button', {
        type: 'button',
        className: 'target-pill' + (t.on ? ' on' : ''),
        disabled: state.autopickRunning || (dpiOn && !isDpi),
        onClick: () => {
          t.on = !t.on;
          state.autopickMode = state.targets.find((x) => x.id === 'dpi')?.on ? 'dpi' : 'services';
          renderAutopick();
        }
      }, el('span', { text: t.name }), el('span', { className: 'cnt', text: t.checks }));
      wrap.appendChild(btn);
    });

    $('chk-autopick-stop-early').checked = Boolean(state.autopickStopEarly);
    $('chk-autopick-stop-early').disabled = state.autopickRunning || dpiOn;

    const adaptiveWrap = $('autopick-adaptive-wrap');
    const adaptiveChk = $('chk-autopick-adaptive');
    const showAdaptive = !dpiOn && (!api.connected || api.hasExt('adaptive-autopick'));
    if (adaptiveWrap && adaptiveChk) {
      adaptiveWrap.classList.toggle('u-hidden', !showAdaptive);
      adaptiveChk.checked = Boolean(state.autopickAdaptive);
      adaptiveChk.disabled = state.autopickRunning || dpiOn;
    }

    $('autopick-summary-meta').textContent = dpiOn
      ? 'РЕЗУЛЬТАТЫ · РЕЖИМ: ПРОВЕРКА DPI'
      : `РЕЗУЛЬТАТЫ · ВЫБРАНО СЕРВИСОВ: ${activeSrv} · ПРОВЕРОК: ${totalChk}`;
    $('btn-autopick-start').textContent = state.autopickRunning ? 'Остановить' : 'Запустить подбор';
    $('btn-autopick-apply-best').disabled = state.autopickRunning || !state.autopickBest;

    const tbody = $('autopick-tbody');
    clearEl(tbody);
    if (!state.autopickRows.length) {
      tbody.appendChild(el('tr', {}, el('td', { colSpan: 6, style: { textAlign: 'center', color: 'var(--text-muted)' }, text: 'Нет результатов — запустите подбор.' })));
      return;
    }
    state.autopickRows.forEach((row) => {
      const isBest = Boolean(row.best || (state.autopickBest && row.name === state.autopickBest && !row.baseline));
      const http3List = Array.isArray(row.http3) ? row.http3 : [];
      const nameCell = el('td', {});
      nameCell.appendChild(el('div', { text: (isBest ? '★ ' : '') + row.name }));
      if (http3List.length && (!api.connected || api.hasExt('autopick-http3'))) {
        const okCnt = http3List.filter((h) => h && h.ok).length;
        const detailsEl = el('div', { className: 'http3-list u-hidden' });
        http3List.forEach((h) => {
          detailsEl.appendChild(el('div', { className: 'http3-row' },
            el('span', { text: `${h.ok ? '✓' : '✕'} ${h.service || h.target || 'HTTP/3'}${h.detail || h.reason ? ` (${h.detail || h.reason})` : ''}` }),
            el('span', { className: 'mono', text: typeof h.elapsedMs === 'number' ? `${Math.round(h.elapsedMs)} мс` : '' })
          ));
        });
        const toggleBtn = el('button', {
          type: 'button',
          className: 'http3-toggle',
          text: `HTTP/3: ${okCnt}/${http3List.length} ▾`,
          onClick: () => detailsEl.classList.toggle('u-hidden'),
        });
        nameCell.appendChild(el('div', { className: 'http3-box' },
          toggleBtn,
          el('span', { className: 'http3-note', text: 'не влияет на выбор победителя' }),
          detailsEl
        ));
      }
      const tr = el('tr', { className: isBest ? 'best-row' : '' },
        nameCell,
        el('td', { text: row.services ?? (row.started === false ? 'не запустилась' : '—') }),
        el('td', { text: row.ok ?? row.pass ?? '—' }),
        el('td', { text: row.error ?? row.fail ?? '—', style: { color: (row.error ?? row.fail ?? 0) > 0 ? 'var(--danger)' : 'var(--text-primary)' } }),
        el('td', { text: row.blocked === 0 ? 'нет' : String(row.blocked ?? '—'), style: { color: row.blocked === 0 || row.blocked === 'нет' ? 'var(--ok)' : 'var(--text-muted)' } }),
        el('td', { text: typeof row.medianMs === 'number' && row.medianMs > 0 ? `${Math.round(row.medianMs)} мс` : (row.time || '—') })
      );
      tbody.appendChild(tr);
    });
  }

  function renderLists() {
    const tabs = $('lists-tabs');
    clearEl(tabs);
    state.listTypes.forEach((lt) => {
      tabs.appendChild(el('button', {
        type: 'button',
        className: 'seg-btn' + (lt.id === state.activeListKey ? ' active' : ''),
        title: lt.id,
        text: lt.title || lt.id,
        onClick: async () => {
          state.activeListKey = lt.id;
          state.listDirty = false;
          if (api.connected) await loadActiveListFromApi();
          else renderLists();
        }
      }));
    });

    const arr = state.lists[state.activeListKey] || [];
    $('list-active-filename').textContent = state.activeListKey;
    $('list-active-count').textContent = String(arr.length);
    $('list-dirty-status').textContent = state.listDirty ? 'есть несохранённые правки' : 'без изменений';
    $('list-dirty-status').className = `kv-val ${state.listDirty ? 'warn' : 'muted'}`;

    const isTags = state.listViewMode === 'tags';
    $('lists-tags-pane').style.display = isTags ? 'flex' : 'none';
    $('lists-text-pane').style.display = isTags ? 'none' : 'flex';

    const chipWrap = $('domain-chip-list');
    clearEl(chipWrap);
    if (!arr.length) {
      chipWrap.appendChild(el('div', { className: 'empty-state', style: { width: '100%' }, text: 'Список пуст. Добавьте записи или выберите набор из «Каталога сообщества…».' }));
    } else {
      arr.forEach((entry, idx) => {
        chipWrap.appendChild(el('span', { className: 'domain-chip' },
          el('span', { text: entry }),
          el('button', {
            type: 'button',
            title: 'Удалить',
            text: '×',
            onClick: () => {
              arr.splice(idx, 1);
              state.listDirty = true;
              renderLists();
            }
          })
        ));
      });
    }

    if (!isTags) {
      $('lists-textarea').value = arr.join('\n');
      validateListTextLocal(arr.join('\n'));
    }
  }

  function validateListTextLocal(rawText) {
    const lines = rawText.split(/\r?\n/).map((l) => l.trim()).filter((l) => l && !l.startsWith('#'));
    const curType = state.listTypes.find((t) => t.id === state.activeListKey);
    const isIp = curType && curType.kind === 'ip';
    const invalid = lines.filter((l) => isIp ? !/^[\da-fA-F.:]+(\/\d{1,3})?$/.test(l) : (/\s/.test(l) || !l.includes('.'))).length;
    state.listInvalidCount = invalid;
    $('lists-text-stats').textContent = `Записей: ${lines.length}`;
    const warn = $('lists-invalid-warn');
    warn.style.display = invalid > 0 ? 'inline' : 'none';
    warn.textContent = `Невалидных строк: ${invalid}`;
    return lines;
  }

  function renderProfiles() {
    const appSel = $('select-record-app');
    const prevApp = appSel.value;
    clearEl(appSel);
    if (!state.recordApps.length) {
      appSel.appendChild(el('option', { value: '', text: 'Нет запущенных программ' }));
    } else {
      state.recordApps.forEach((a) => {
        const label = a.executable ? `${a.title} (${a.executable})` : (a.title || a.name || a.id);
        appSel.appendChild(el('option', { value: a.id, text: label }));
      });
      if (prevApp && state.recordApps.some((a) => a.id === prevApp)) appSel.value = prevApp;
    }

    $('record-points-val').textContent = String(state.recordingPoints);
    $('btn-record-start').style.display = state.recordingActive ? 'none' : 'inline-flex';
    $('btn-record-save').style.display = state.recordingActive ? 'inline-flex' : 'none';
    $('btn-record-cancel').style.display = state.recordingActive ? 'inline-flex' : 'none';

    const presetsCard = $('gaming-presets-card');
    const presetsWrap = $('gaming-presets-list');
    if (presetsCard && presetsWrap) {
      const presets = Array.isArray(state.gamingPresets) ? state.gamingPresets : [];
      const showPresets = presets.length > 0 && (!api.connected || api.hasCap('get', 'gaming-profiles'));
      presetsCard.classList.toggle('u-hidden', !showPresets);
      if (showPresets) {
        clearEl(presetsWrap);
        const existingNames = new Set(state.profiles.map((p) => p.name));
        presets.forEach((presetName) => {
          const added = existingNames.has(presetName);
          presetsWrap.appendChild(el('button', {
            type: 'button',
            className: 'preset-chip' + (added ? ' added' : ''),
            disabled: state.busy,
            onClick: () => addGamingPreset(presetName),
          },
            el('span', { text: presetName }),
            el('span', { className: 'preset-chip-badge', text: added ? 'Добавлен' : '+ Добавить' })
          ));
        });
      }
    }

    const grid = $('profiles-grid');
    clearEl(grid);
    if (!state.profiles.length) {
      grid.appendChild(el('div', { className: 'empty-state', text: 'Профилей пока нет. Запишите программу выше или создайте профиль вручную.' }));
    } else {
      state.profiles.forEach((p) => {
        grid.appendChild(el('button', {
          type: 'button',
          className: 'strategy-item' + (p.name === state.selectedProfileName ? ' selected' : ''),
          onClick: async () => {
            state.selectedProfileName = p.name;
            if (api.connected) await loadProfileDetailsFromApi(p.name);
            renderProfiles();
          }
        },
          el('span', { className: 'strategy-item-name', text: p.name }),
          el('span', { className: 'strategy-badge ' + (p.active ? 'ok' : ''), text: p.active ? 'работает' : 'остановлен' })
        ));
      });
    }

    const cur = state.profiles.find((p) => p.name === state.selectedProfileName) || state.profiles[0];
    if (!cur) {
      $('prof-detail-title').textContent = 'Нет выбранного профиля';
      $('prof-detail-state-chip').textContent = '—';
      $('prof-detail-exe').textContent = '—';
      $('prof-detail-hosts').textContent = '—';
      $('prof-detail-tcp').textContent = '—';
      $('prof-detail-udp').textContent = '—';
      $('chk-prof-autostart').checked = false;
      $('chk-prof-autostart').disabled = true;
      $('btn-prof-toggle').disabled = true;
      $('btn-prof-edit').disabled = true;
      $('btn-prof-delete').disabled = true;
      return;
    }

    state.selectedProfileName = cur.name;
    $('prof-detail-title').textContent = cur.name;
    $('prof-detail-state-chip').textContent = cur.active ? 'работает' : 'остановлен';
    $('prof-detail-exe').textContent = cur.hasApplication ? 'привязано (.exe)' : 'не привязано';
    $('prof-detail-hosts').textContent = Array.isArray(cur.addresses) && cur.addresses.length
      ? cur.addresses.join(', ')
      : (cur.summary || '—');
    $('prof-detail-tcp').textContent = Array.isArray(cur.tcpPorts) && cur.tcpPorts.length
      ? formatPortRanges(cur.tcpPorts)
      : '—';
    $('prof-detail-udp').textContent = Array.isArray(cur.udpPorts) && cur.udpPorts.length
      ? formatPortRanges(cur.udpPorts)
      : '—';
    $('chk-prof-autostart').checked = Boolean(cur.autoStart);
    $('chk-prof-autostart').disabled = !cur.hasApplication || Boolean(cur.active);
    $('btn-prof-toggle').disabled = false;
    $('btn-prof-toggle').textContent = cur.active ? 'Остановить' : 'Включить';
    $('btn-prof-edit').disabled = false;
    $('btn-prof-delete').disabled = Boolean(cur.active);
    $('btn-prof-delete').title = cur.active ? 'Сначала остановите профиль' : 'Удалить профиль';
  }

  function renderProxySettingsForm() {
    const s = state.proxySettings;
    $('tg-port').value = s.port ?? 1443;
    $('tg-buf-kb').value = s.buf_kb ?? 256;
    $('tg-pool-size').value = s.pool_size ?? 4;
    $('tg-log-max-mb').value = s.log_max_mb ?? 5;
    $('tg-dc-ip').value = Array.isArray(s.dc_ip) ? s.dc_ip.join('\n') : (s.dc_ip || '');
    $('tg-chk-cf-fallback').checked = Boolean(s.cfproxy);
    $('tg-chk-media-h2').checked = Boolean(s.h2);
    $('tg-chk-no-tls').checked = Boolean(s.no_secure);
    $('tg-chk-user-domain').checked = Boolean(s.cfproxy_user_domain_enabled);
    $('tg-user-domain').value = Array.isArray(s.cfproxy_user_domain) ? s.cfproxy_user_domain.join(', ') : (s.cfproxy_user_domain || '');
    $('tg-user-domain').disabled = !s.cfproxy_user_domain_enabled;
    $('tg-chk-worker-domain').checked = Boolean(s.cfproxy_worker_enabled);
    $('tg-worker-domain').value = Array.isArray(s.cfproxy_worker_domain) ? s.cfproxy_worker_domain.join(', ') : (s.cfproxy_worker_domain || '');
    $('tg-worker-domain').disabled = !s.cfproxy_worker_enabled;
    $('tg-chk-verbose').checked = Boolean(s.verbose);
  }

  function renderDiagnostics() {
    const list = $('diag-issues-list');
    clearEl(list);
    const issues = state.diagFindings.filter((f) => f.severity !== 'ok');
    const passed = state.diagFindings.filter((f) => f.severity === 'ok');

    if (!issues.length) {
      list.appendChild(el('div', { className: 'callout-ok', text: 'Критических проблем и предупреждений не найдено.' }));
    } else {
      const sevLabel = { error: 'Ошибка', warning: 'Предупреждение', info: 'К сведению' };
      issues.forEach((f) => {
        const cls = f.severity === 'error' ? 'error' : f.severity === 'warning' ? 'warn' : '';
        const card = el('div', { className: `diag-issue-card ${cls}` });
        const btns = el('div', { className: 'btn-bar' },
          f.detail ? el('button', {
            type: 'button',
            className: 'btn-glass btn-sm',
            text: 'Подробности',
            onClick: () => card.classList.toggle('expanded')
          }) : null,
          f.severity !== 'info' ? el('button', {
            type: 'button',
            className: 'btn-primary btn-sm',
            text: 'Исправить',
            onClick: async () => {
              if (api.connected && api.hasCap('post', 'open-native')) {
                await api.post('open-native', { section: 'diagnostics' });
              } else {
                await toggleBypass(true);
                state.diagFindings = state.diagFindings.map((item) => item.id === f.id ? { ...item, severity: 'ok' } : item);
                renderDiagnostics();
              }
            }
          }) : null
        );
        card.appendChild(el('div', { className: 'diag-issue-head' },
          el('span', { className: 'diag-issue-title', text: `[${sevLabel[f.severity] || f.severity}] ${f.title}` }),
          btns
        ));
        if (f.detail) card.appendChild(el('div', { className: 'diag-issue-detail', text: f.detail }));
        list.appendChild(card);
      });
    }

    $('diag-passed-label').textContent = `Всё в порядке · ${passed.length}`;
    const passedList = $('diag-passed-list');
    passedList.style.display = state.diagPassedExpanded ? 'flex' : 'none';
    $('btn-diag-passed-toggle').setAttribute('aria-expanded', String(state.diagPassedExpanded));
    clearEl(passedList);
    passed.forEach((item) => {
      passedList.appendChild(el('div', { className: 'rule-row' },
        el('span', { className: 'log-tag-ok', text: '✓' }),
        el('span', { style: { flex: '1', color: 'var(--text-secondary)' }, text: item.title })
      ));
    });
  }

  function renderUpdatesView() {
    const appUpd = state.updatesList.find((u) => u.source === 'app');
    if (state.stagedVersion) {
      $('upd-app-avail').textContent = `${state.stagedVersion} (готова к перезапуску)`;
      $('upd-app-avail').className = 'kv-val mono ok';
      $('btn-upd-restart').textContent = 'Перезапустить';
    } else if (appUpd) {
      $('upd-app-avail').textContent = appUpd.latest;
      $('upd-app-avail').className = 'kv-val mono warn';
      $('btn-upd-restart').textContent = 'Обновить и перезапустить';
    } else {
      $('btn-upd-restart').textContent = 'Обновить и перезапустить';
    }

    $('chk-upd-ignore').checked = state.ignoredUpdates.includes('app');
    $('chk-upd-testing').checked = Boolean(state.testingBuilds);
    $('chk-upd-auto').checked = Boolean(state.autoUpdate);

    $('upd-installed-ver').textContent = state.coreTab === 'core'
      ? (state.corePresent ? (state.coreVersion || 'неизвестно') : 'не установлено')
      : (state.tgInstalled ? (state.proxyVersion || 'неизвестно') : 'не установлен');

    const compUpd = state.updatesList.find((u) => u.source === state.coreTab);
    if (compUpd) {
      $('upd-avail-ver').textContent = compUpd.latest;
      $('upd-avail-ver').className = 'kv-val mono accent';
      $('btn-upd-install-core').disabled = false;
    } else if ((state.coreTab === 'core' && !state.corePresent) || (state.coreTab === 'proxy' && !state.tgInstalled)) {
      $('upd-avail-ver').textContent = 'можно установить';
      $('upd-avail-ver').className = 'kv-val muted';
      $('btn-upd-install-core').disabled = false;
    } else {
      $('btn-upd-install-core').disabled = !compUpd;
    }

    $('lbl-upd-source-ignore').textContent = state.coreTab === 'core'
      ? 'Не напоминать об обновлениях ядра'
      : 'Не напоминать об обновлениях прокси';
    $('chk-upd-source-ignore').checked = state.ignoredUpdates.includes(state.coreTab);
    $('upd-rollback-row').style.display = state.coreTab === 'core' ? 'flex' : 'none';

    renderCoreBackups();

    if (state.ipsetInfo) {
      $('upd-ipset-count').textContent = state.ipsetInfo.entries ? `${state.ipsetInfo.entries} адресов` : 'не скачан';
      $('upd-ipset-date').textContent = state.ipsetInfo.updated
        ? `Обновлён ${state.ipsetInfo.updated.slice(0, 10)} · собирает Flowseal.`
        : 'Список IP ещё не загружен.';
    }
    if (state.hostsStatus) {
      const h = state.hostsStatus;
      $('upd-hosts-status').textContent = !h.readable
        ? 'нет доступа к файлу'
        : (h.managed ? `записана (${h.managedLines} строк)` : 'не записана');
      $('upd-hosts-status').className = `kv-val ${!h.readable ? 'err' : h.managed ? 'ok' : 'warn'}`;
    }
  }

  function renderCoreBackups() {
    const sel = $('select-core-backup');
    clearEl(sel);
    if (!state.coreBackups.length) {
      sel.appendChild(el('option', { value: '', text: 'Резервных копий нет' }));
      $('btn-upd-rollback').disabled = true;
      return;
    }
    state.coreBackups.forEach((b) => {
      const dateStr = b.createdAt ? b.createdAt.slice(0, 10) : '';
      const label = dateStr ? `${b.version} (${dateStr})` : b.version;
      sel.appendChild(el('option', { value: b.id, text: label }));
    });
    $('btn-upd-rollback').disabled = false;
  }

  function renderSettingsControls() {
    $('set-run-mode').value = state.runMode;
    $('set-run-mode-hint').textContent = state.runMode === 'service'
      ? 'Обход работает и без запущенного приложения, стартует вместе с системой.'
      : 'Обход живёт, пока открыто приложение, зато виден его вывод в разделе «Логи».';
    $('set-win-autostart').checked = Boolean(state.windowsAutostart);
    $('set-start-bypass').checked = Boolean(state.startBypassOnLaunch);
    $('set-start-proxy').checked = Boolean(state.startProxyOnLaunch);
    $('set-start-minimized').checked = Boolean(state.startMinimized);
    $('set-minimize-tray').checked = Boolean(state.minimizeToTray);

    $('set-color-mode').value = state.colorMode;
    $('set-tray-style').value = state.trayStyle;
    $('set-ui-scale').value = String(state.uiScale);
    $('set-card-style').value = state.cardStyle;
    $('set-chk-animations').checked = Boolean(state.animations);
    $('set-chk-smooth-pages').checked = Boolean(state.smoothPages);
    $('set-chk-floating-toasts').checked = Boolean(state.floatingToasts);

    $('set-watch-enabled').checked = Boolean(state.watchEnabled);
    $('set-watch-interval').value = state.watchIntervalMinutes;
    $('set-watch-interval').disabled = !state.watchEnabled;
    $('set-watch-autoswitch').checked = Boolean(state.watchAutoswitch);
    $('set-watch-autoswitch').disabled = !state.watchEnabled;
    $('set-probe-timeout').value = state.probeTimeout;
    $('set-probe-parallel').value = state.probeParallel;

    $('set-game-filter').value = state.gameFilter.mode || 'all';
    $('set-game-tcp').value = state.gameFilter.tcpRange || '1024-65535';
    $('set-game-udp').value = state.gameFilter.udpRange || '1024-65535';
    $('set-ipset-mode').value = state.ipsetMode;

    const slotSel = $('set-fake-slot');
    clearEl(slotSel);
    state.fakeSlots.forEach((s) => {
      slotSel.appendChild(el('option', { value: s.filename, text: `${s.title} — ${s.current || 'не задан'}` }));
    });
    const srcSel = $('set-fake-source');
    clearEl(srcSel);
    state.fakeSources.forEach((src) => {
      srcSel.appendChild(el('option', { value: src, text: src }));
    });

    $('set-shortcut-desktop').checked = Boolean(state.shortcuts.desktop);
    $('set-shortcut-start').checked = Boolean(state.shortcuts.start_menu);
  }

  function renderLogs() {
    const names = { engine: 'Вывод winws', proxy: 'Прокси Telegram', app: 'Журнал программы' };
    $('log-source-name').textContent = names[state.activeLogSource] || state.activeLogSource;
    const lines = state.logsBySource[state.activeLogSource] || [];
    const q = state.logSearch.trim().toLowerCase();
    const filtered = q ? lines.filter((l) => l.toLowerCase().includes(q)) : lines;
    $('log-count').textContent = String(filtered.length);
    const box = $('live-log-box');
    box.textContent = filtered.length ? filtered.join('\n') : 'Журнал пуст.';
    box.scrollTop = box.scrollHeight;
  }

  /* =========================================================================
     9. MODALS: HELP, WHATSNEW, WELCOME, AI DIAGNOSTICS, PROFILE EDITOR,
        LIST CATALOG, SUPPORT REPORT
  ========================================================================= */
  function parseHelpMarkdown(markdown) {
    const sections = [];
    let current = null;
    for (const rawLine of String(markdown || '').split(/\r?\n/)) {
      const line = rawLine.trim();
      if (line.startsWith('## ') || line.startsWith('# ')) {
        if (current) sections.push(current);
        current = { title: line.replace(/^#+\s*/, ''), lines: [] };
      } else if (current && line) {
        current.lines.push(line.replace(/\*\*(.*?)\*\*/g, '$1'));
      }
    }
    if (current) sections.push(current);
    return sections;
  }

  function renderSafeMarkdown(mdText) {
    const frag = document.createDocumentFragment();
    let ul = null;
    const flushUl = () => { if (ul) { frag.appendChild(ul); ul = null; } };
    for (const raw of String(mdText || '').split(/\r?\n/)) {
      const line = raw.trim();
      if (!line) { flushUl(); continue; }
      if (line.startsWith('- ') || line.startsWith('* ')) {
        if (!ul) ul = el('ul', {});
        ul.appendChild(el('li', { text: line.slice(2).replace(/\*\*(.*?)\*\*/g, '$1') }));
      } else {
        flushUl();
        frag.appendChild(el('p', { text: line.replace(/^#+\s*/, '').replace(/\*\*(.*?)\*\*/g, '$1') }));
      }
    }
    flushUl();
    return frag;
  }

  async function openHelpModal() {
    let sections = [
      { title: 'С чего начать', lines: [
        '1. Выключите VPN — пока он работает, обход не влияет на туннель.',
        '2. Подберите стратегию в разделе «Подбор» → «Запустить подбор».',
        '3. Нажмите «Применить лучшую» или выберите стратегию вручную.',
        '4. Проверьте сервисы кнопкой «Проверить, работает ли сейчас».'
      ]},
      { title: 'Как пользоваться прокси Telegram?', lines: ['Включите правую каплю «Telegram», затем нажмите «Открыть в Telegram» на вкладке Telegram.'] }
    ];
    let guideList = Array.isArray(state.helpGuide) ? state.helpGuide : [];
    if (api.connected && api.hasCap('get', 'help-content')) {
      try {
        const data = await api.get('help-content');
        if (data && typeof data.markdown === 'string') {
          const parsed = parseHelpMarkdown(data.markdown);
          if (parsed.length) sections = parsed;
        }
        if (data && Array.isArray(data.guide)) {
          guideList = data.guide;
          state.helpGuide = guideList;
        }
      } catch {}
    }

    const faqPane = el('div', {}, ...sections.map((sec, idx) => {
      const box = el('div', { className: 'faq-item' + (idx === 0 ? ' open' : '') });
      box.appendChild(el('button', {
        type: 'button',
        className: 'faq-q',
        onClick: () => box.classList.toggle('open')
      }, el('span', { text: sec.title }), el('span', { text: '▾' })));
      box.appendChild(el('div', { className: 'faq-a', text: sec.lines.join('\n') }));
      return box;
    }));

    const hasGuide = guideList.length > 0 && (!api.connected || api.hasExt('help-guide'));
    if (!hasGuide) {
      openModal('Как пользоваться ZapretXmel', [faqPane], [
        { label: 'Форум в Telegram', onClick: () => openExternalLinkInfo('forum', 'Форум ZapretXmel в Telegram') },
        { label: 'Сообщить о поломке', onClick: () => { closeModal(); openSupportReportModal(); } },
        { label: 'Понятно', primary: true, onClick: closeModal }
      ], true);
      return;
    }

    const guideResults = el('div', {});
    const searchInput = el('input', {
      type: 'search',
      className: 'glass-input guide-search',
      placeholder: 'Поиск по путеводителю (название или ключевые слова)…',
    });
    const renderGuideItems = (q) => {
      clearEl(guideResults);
      const needle = String(q || '').trim().toLowerCase();
      const filtered = needle
        ? guideList.filter((a) => `${a.title || ''} ${a.keywords || ''}`.toLowerCase().includes(needle))
        : guideList;
      if (!filtered.length) {
        guideResults.appendChild(el('div', { className: 'empty-state', text: 'Ничего не найдено по вашему запросу.' }));
        return;
      }
      filtered.forEach((art) => {
        const mdWrap = el('div', { className: 'guide-md' });
        mdWrap.appendChild(renderSafeMarkdown(art.markdown || ''));
        guideResults.appendChild(el('div', { className: 'guide-article' },
          el('h4', { text: art.title || 'Статья' }),
          mdWrap
        ));
      });
    };
    searchInput.addEventListener('input', () => renderGuideItems(searchInput.value));
    renderGuideItems('');

    const guidePane = el('div', { className: 'u-hidden' }, searchInput, guideResults);
    const tabFaq = el('button', { type: 'button', className: 'seg-btn active', text: 'Быстрый старт и FAQ' });
    const tabGuide = el('button', { type: 'button', className: 'seg-btn', text: 'Путеводитель' });
    tabFaq.addEventListener('click', () => {
      tabFaq.classList.add('active'); tabGuide.classList.remove('active');
      faqPane.classList.remove('u-hidden'); guidePane.classList.add('u-hidden');
    });
    tabGuide.addEventListener('click', () => {
      tabGuide.classList.add('active'); tabFaq.classList.remove('active');
      guidePane.classList.remove('u-hidden'); faqPane.classList.add('u-hidden');
    });
    const tabsWrap = el('div', { className: 'help-tabs' }, el('div', { className: 'segmented' }, tabFaq, tabGuide));

    openModal('Как пользоваться ZapretXmel', [tabsWrap, faqPane, guidePane], [
      { label: 'Форум в Telegram', onClick: () => openExternalLinkInfo('forum', 'Форум ZapretXmel в Telegram') },
      { label: 'Сообщить о поломке', onClick: () => { closeModal(); openSupportReportModal(); } },
      { label: 'Понятно', primary: true, onClick: closeModal }
    ], true);
  }

  async function openWhatsNewModal() {
    let notes = [
      { version: state.appVersion, notes: '• Полная поддержка UI API v1 и оформления диалогов.\n• Профили, автоподбор, списки сообщества и ИИ-диагностика.' }
    ];
    if (api.connected && api.hasCap('get', 'release-notes')) {
      try {
        const data = await api.get('release-notes');
        if (Array.isArray(data.releases) && data.releases.length) notes = data.releases;
      } catch {}
    }
    const nodes = notes.map((n, idx) => {
      const box = el('div', { className: 'faq-item' + (idx === 0 ? ' open' : '') });
      box.appendChild(el('button', {
        type: 'button',
        className: 'faq-q',
        onClick: () => box.classList.toggle('open')
      }, el('span', { text: `Версия ${n.version}` }), el('span', { text: '▾' })));
      box.appendChild(el('div', { className: 'faq-a', text: n.notes || '' }));
      return box;
    });
    openModal('Что нового', nodes, [
      { label: 'Все версии на GitHub', onClick: () => openExternalLinkInfo('releases', 'История релизов') },
      { label: 'Понятно', primary: true, onClick: closeModal }
    ], true);
  }

  function openWelcomeModal() {
    const stepRow = (num, title, hint, actionText, done, onAction) => {
      return el('div', { className: 'welcome-step' + (done ? ' done' : '') },
        el('span', { className: 'welcome-step-num', text: done ? '✓' : String(num) }),
        el('div', { className: 'welcome-step-body' },
          el('div', { className: 'welcome-step-title', text: title }),
          el('div', { className: 'field-hint', text: hint })
        ),
        el('button', { type: 'button', className: 'btn-glass btn-sm', text: actionText, onClick: onAction })
      );
    };

    const modeSel = el('select', { className: 'glass-select boxed' },
      el('option', { value: 'dark', text: 'Тёмное' }),
      el('option', { value: 'light', text: 'Светлое' }),
      el('option', { value: 'system', text: 'Как в Windows' })
    );
    modeSel.value = state.colorMode;
    modeSel.addEventListener('change', async () => {
      applyColorMode(modeSel.value);
      $('set-color-mode').value = modeSel.value;
      if (api.connected && api.hasCap('post', 'set-appearance')) {
        try { await api.post('set-appearance', { values: { theme: modeSel.value } }); } catch {}
      }
    });

    const traySel = el('select', { className: 'glass-select boxed' },
      el('option', { value: 'classic', text: 'Классика' }),
      el('option', { value: 'modern', text: 'Современный' })
    );
    traySel.value = state.trayStyle;
    traySel.addEventListener('change', async () => {
      state.trayStyle = traySel.value;
      $('set-tray-style').value = traySel.value;
      if (api.connected && api.hasCap('post', 'set-tray-style')) {
        try { await api.post('set-tray-style', { style: traySel.value }); } catch {}
      }
    });

    openModal('Добро пожаловать в ZapretXmel', [
      el('p', { text: 'Настройка zapret без батников и консоли. Пять шагов — любой можно пропустить и вернуться позже.' }),
      stepRow(1, 'Ядро zapret', state.corePresent ? `Установлена версия ${state.coreVersion}` : 'Официальная сборка Flowseal', state.corePresent ? 'Обновления' : 'Установить', state.corePresent, async () => {
        if (state.corePresent) { closeModal(); switchTab('updates'); }
        else { await installComponentInShell('core', 'Установка ядра…'); await refreshStateFromApi(); syncAllUI(); closeModal(); }
      }),
      stepRow(2, 'Стратегия обхода', state.selectedStrategy ? `Выбрана: ${state.selectedStrategy}` : 'Подбирается перебором', 'Подобрать', Boolean(state.selectedStrategy && state.corePresent), () => {
        closeModal();
        switchTab('autopick');
      }),
      stepRow(3, 'Telegram (по желанию)', state.tgInstalled ? 'Прокси установлен' : 'Локальный MTProto-прокси', state.tgInstalled ? 'Открыть' : 'Настроить', state.tgInstalled, () => {
        closeModal();
        switchTab('telegram');
      }),
      stepRow(4, 'Ярлык на рабочем столе', state.shortcuts.desktop ? 'Ярлык создан' : 'Быстрый доступ к программе', state.shortcuts.desktop ? 'Убрать' : 'Создать', state.shortcuts.desktop, async () => {
        const next = !state.shortcuts.desktop;
        if (api.connected && api.hasCap('post', 'set-shortcut')) {
          try { await api.post('set-shortcut', { kind: 'desktop', enabled: next }); } catch {}
        }
        state.shortcuts.desktop = next;
        renderSettingsControls();
        openWelcomeModal();
      }),
      stepRow(5, 'Папка установки', 'Ядро и настройки хранятся в выбранной папке', 'Сменить…', true, () => {
        closeModal();
        switchTab('settings');
      }),
      el('div', { className: 'field-grid' },
        el('div', { className: 'field-group' }, el('label', { className: 'field-label', text: 'Оформление' }), modeSel),
        el('div', { className: 'field-group' }, el('label', { className: 'field-label', text: 'Значок в трее' }), traySel)
      )
    ], [
      { label: 'Перейти к программе', primary: true, onClick: closeModal }
    ], true);
  }

  async function openProfileEditorModal(existing) {
    const isNew = !existing;
    let prof = existing ? { ...existing } : {
      name: '', hasApplication: false, addresses: [], tcpPorts: [443, 80], udpPorts: [], autoStart: false, active: false
    };
    if (!isNew && api.connected && !prof.detailsLoaded) {
      await loadProfileDetailsFromApi(prof.name);
      prof = state.profiles.find((p) => p.name === existing.name) || prof;
    }

    const inpName = el('input', { className: 'glass-input', value: prof.name, placeholder: 'Название профиля (до 60 символов)', disabled: !isNew });
    const appStatus = el('span', { className: 'kv-val mono', text: prof.hasApplication ? 'привязано (.exe)' : 'не привязано' });
    const inpAddresses = el('textarea', {
      className: 'glass-textarea mono',
      style: { minHeight: '86px' },
      value: (prof.addresses || []).join('\n'),
      placeholder: 'IP-адреса или CIDR по одному на строку, например:\n162.159.130.233\n155.133.248.0/24'
    });
    const inpTcp = el('input', { className: 'glass-input mono', value: formatPortRanges(prof.tcpPorts || []), placeholder: 'например 443, 80' });
    const inpUdp = el('input', { className: 'glass-input mono', value: formatPortRanges(prof.udpPorts || []), placeholder: 'например 50000-50100' });
    const chkAuto = el('input', { type: 'checkbox', checked: Boolean(prof.autoStart), disabled: !prof.hasApplication });

    const btnBrowseExe = el('button', {
      type: 'button',
      className: 'btn-glass btn-sm',
      text: 'Выбрать .exe…',
      disabled: isNew || Boolean(prof.active),
      title: isNew ? 'Сначала сохраните профиль, затем выберите .exe' : (prof.active ? 'Сначала остановите профиль' : ''),
      onClick: async () => {
        if (api.connected && api.hasCap('post', 'choose-profile-application')) {
          try {
            const res = await api.post('choose-profile-application', { name: prof.name });
            if (res && res.operationId) {
              const op = await api.pollOperation(res.operationId, 'Выбор приложения…');
              if (op && op.state === 'done' && op.profile) {
                prof = { ...prof, ...op.profile, detailsLoaded: true };
                appStatus.textContent = prof.hasApplication ? 'привязано (.exe)' : 'не привязано';
                chkAuto.disabled = !prof.hasApplication;
                await loadProfilesFromApi();
                showToast('Приложение привязано к профилю');
              }
            }
          } catch (err) {
            showToast(err.message);
          }
        } else {
          prof.hasApplication = true;
          appStatus.textContent = 'привязано (.exe)';
          chkAuto.disabled = false;
          showToast('Демо: приложение привязано');
        }
      }
    });

    const bodyNodes = [
      el('div', { className: 'field-group' }, el('label', { className: 'field-label', text: 'Название профиля' }), inpName),
      el('div', { className: 'field-group' },
        el('label', { className: 'field-label', text: 'Приложение (.exe)' }),
        el('div', { className: 'card-head-row' }, appStatus, btnBrowseExe)
      ),
      el('div', { className: 'field-group' }, el('label', { className: 'field-label', text: 'IP-адреса и подсети CIDR (по одному на строку)' }), inpAddresses),
      el('div', { className: 'field-grid' },
        el('div', { className: 'field-group' }, el('label', { className: 'field-label', text: 'TCP-порты' }), inpTcp),
        el('div', { className: 'field-group' }, el('label', { className: 'field-label', text: 'UDP-порты' }), inpUdp)
      ),
      el('label', { className: 'glass-checkbox' }, chkAuto, el('span', { text: 'Включать вместе с приложением (требуется .exe)' }))
    ];
    if (!isNew && api.connected && api.hasCap('post', 'edit-profile')) {
      bodyNodes.push(el('div', { className: 'btn-bar' }, el('button', {
        type: 'button',
        className: 'btn-glass btn-sm',
        text: 'Открыть в штатном редакторе (переименование)',
        onClick: async () => {
          try { await api.post('edit-profile', { name: prof.name }); } catch (err) { showToast(err.message); }
        }
      })));
    }
    if (prof.active) {
      bodyNodes.unshift(el('div', { className: 'callout-warn', text: 'Профиль сейчас работает — остановите его перед сохранением изменений.' }));
    }

    openModal(isNew ? 'Новый профиль' : `Профиль «${prof.name}»`, bodyNodes, [
      { label: 'Отмена', onClick: closeModal },
      {
        label: 'Сохранить',
        primary: true,
        onClick: async () => {
          const name = inpName.value.trim();
          if (!name || name.length > 60) { showToast('Укажите название профиля до 60 символов'); return; }
          const addresses = inpAddresses.value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
          if (!addresses.length) { showToast('Укажите хотя бы один IP-адрес или CIDR'); return; }
          let tcpPorts = [], udpPorts = [];
          try {
            tcpPorts = parsePortRanges(inpTcp.value);
            udpPorts = parsePortRanges(inpUdp.value);
          } catch (err) {
            showToast(err.message);
            return;
          }
          if (!tcpPorts.length && !udpPorts.length) { showToast('Укажите хотя бы один TCP- или UDP-порт'); return; }

          const payload = {
            name,
            create: isNew,
            addresses,
            tcpPorts,
            udpPorts,
            autoStart: Boolean(chkAuto.checked && prof.hasApplication)
          };
          if (api.connected && api.hasCap('post', 'save-profile')) {
            try {
              const saved = await api.post('save-profile', payload);
              await loadProfilesFromApi();
              const target = state.profiles.find((p) => p.name === saved.name);
              if (target) Object.assign(target, saved, { detailsLoaded: true });
            } catch (err) {
              showToast(err.message);
              return;
            }
          } else {
            const updated = { ...prof, ...payload, active: false, empty: false, detailsLoaded: true };
            if (isNew) state.profiles.push(updated);
            else {
              const idx = state.profiles.findIndex((p) => p.name === prof.name);
              if (idx >= 0) state.profiles[idx] = updated;
            }
          }
          state.selectedProfileName = name;
          renderProfiles();
          syncAllUI();
          closeModal();
          showToast(`Профиль «${name}» сохранён`);
        }
      }
    ], true);
  }

  async function refreshListCatalogFromApi() {
    if (!api.connected || !api.hasCap('post', 'refresh-list-catalog')) return;
    await api.post('refresh-list-catalog', {});
    while (true) {
      await new Promise((r) => setTimeout(r, 500));
      const st = await api.get('list-catalog');
      if (!st.running) {
        if (st.error) throw new Error(st.error);
        if (Array.isArray(st.lists)) state.listCatalog = st.lists;
        return;
      }
    }
  }

  async function fetchCatalogEntryFromApi(id) {
    await api.post('fetch-catalog-list', { id });
    while (true) {
      await new Promise((r) => setTimeout(r, 500));
      const st = await api.get('list-catalog');
      if (!st.running) {
        if (st.error) throw new Error(st.error);
        return st;
      }
    }
  }

  async function openListCatalogModal() {
    const container = el('div', { style: { display: 'flex', flexDirection: 'column', gap: '10px' } });
    const previewBox = el('pre', { className: 'terminal-box', style: { minHeight: '90px', maxHeight: '160px', display: 'none' } });

    const renderItems = () => {
      clearEl(container);
      if (!state.listCatalog.length) {
        container.appendChild(el('div', { className: 'empty-state', text: 'Нажмите «Обновить каталог», чтобы загрузить одобренные списки сообщества.' }));
        return;
      }
      state.listCatalog.forEach((pack) => {
        const card = el('div', { className: 'diag-issue-card' },
          el('div', { className: 'diag-issue-head' },
            el('div', { style: { minWidth: '0', flex: '1' } },
              el('div', { className: 'diag-issue-title', text: `${pack.title}${pack.author ? ' · ' + pack.author : ''}` }),
              el('div', { className: 'field-hint', text: `${pack.description || pack.desc || ''}${pack.target ? ' → ' + pack.target : ''}` })
            ),
            el('div', { className: 'btn-bar' },
              el('button', {
                type: 'button',
                className: 'btn-glass btn-sm',
                text: 'Предпросмотр',
                onClick: async () => {
                  let entries = pack.entries || [];
                  if (api.connected && api.hasCap('post', 'fetch-catalog-list')) {
                    try {
                      setBusy(true, 'Загрузка списка…');
                      const r = await fetchCatalogEntryFromApi(pack.id);
                      entries = r.entries || [];
                      pack.entries = entries;
                      pack.target = r.target || pack.target;
                    } catch (err) {
                      showToast(err.message);
                      return;
                    } finally {
                      setBusy(false);
                    }
                  }
                  previewBox.style.display = 'block';
                  previewBox.textContent = entries.length ? entries.join('\n') : 'Список пуст.';
                }
              }),
              el('button', {
                type: 'button',
                className: 'btn-primary btn-sm',
                text: 'Добавить',
                onClick: async () => {
                  let entries = pack.entries || [];
                  let targetId = pack.target || state.activeListKey;
                  if (api.connected && api.hasCap('post', 'fetch-catalog-list')) {
                    try {
                      setBusy(true, 'Загрузка списка…');
                      const r = await fetchCatalogEntryFromApi(pack.id);
                      entries = r.entries || [];
                      targetId = r.target || targetId;
                    } catch (err) {
                      showToast(err.message);
                      return;
                    } finally {
                      setBusy(false);
                    }
                  }
                  if (targetId && state.activeListKey !== targetId) {
                    state.activeListKey = targetId;
                    if (api.connected) await loadActiveListFromApi();
                  }
                  if (!state.lists[state.activeListKey]) state.lists[state.activeListKey] = [];
                  const target = state.lists[state.activeListKey];
                  let added = 0;
                  entries.forEach((d) => { if (!target.includes(d)) { target.push(d); added++; } });
                  state.listDirty = true;
                  renderLists();
                  showToast(`Добавлено записей: ${added} (${pack.title})`);
                }
              })
            )
          )
        );
        container.appendChild(card);
      });
    };

    if (api.connected) {
      try {
        setBusy(true, 'Загрузка каталога сообщества…');
        await refreshListCatalogFromApi();
      } catch (err) {
        showToast(err.message);
      } finally {
        setBusy(false);
      }
    }
    renderItems();

    openModal('Каталог списков сообщества', [container, previewBox], [
      {
        label: 'Обновить каталог',
        onClick: async () => {
          if (api.connected) {
            try {
              setBusy(true, 'Обновление каталога…');
              await refreshListCatalogFromApi();
              showToast('Каталог обновлён');
            } catch (err) {
              showToast(err.message);
            } finally {
              setBusy(false);
            }
          } else {
            showToast('Каталог обновлён');
          }
          renderItems();
        }
      },
      { label: 'Закрыть', primary: true, onClick: closeModal }
    ], true);
  }

  function formatAiAnalysis(a) {
    if (!a) return 'Разбор завершён.';
    if (typeof a === 'string') return a;
    if (!a.verdict && !a.cause && !(a.steps && a.steps.length) && a.raw) return a.raw;
    const lines = [a.verdict || 'Вердикт не получен'];
    if (a.cause) lines.push('', `Причина: ${a.cause}`);
    if (Array.isArray(a.steps) && a.steps.length) {
      lines.push('', 'Что сделать:');
      a.steps.forEach((s, idx) => lines.push(`${idx + 1}. ${s}`));
    }
    if (a.confidence) lines.push('', `Уверенность: ${a.confidence}`);
    return lines.join('\n');
  }

  async function openAiDiagnosticsModal() {
    if (api.connected && api.hasCap('get', 'ai-providers')) {
      try {
        const r = await api.get('ai-providers');
        if (Array.isArray(r.providers) && r.providers.length) state.aiProviders = r.providers;
      } catch {}
    }

    const provSel = el('select', { className: 'glass-select boxed' });
    const modelSel = el('select', { className: 'glass-select boxed' });
    const keyStatus = el('span', { className: 'field-hint' });

    const syncModels = () => {
      const prevProv = provSel.value;
      clearEl(provSel);
      state.aiProviders.forEach((p) => {
        provSel.appendChild(el('option', { value: p.id, text: `${p.title || p.name}${p.hasKey ? ' (ключ есть)' : ''}` }));
      });
      if (prevProv) provSel.value = prevProv;

      const p = state.aiProviders.find((x) => x.id === provSel.value) || state.aiProviders[0];
      clearEl(modelSel);
      (p.models || []).forEach((m) => modelSel.appendChild(el('option', { value: m, text: m })));
      keyStatus.textContent = p.hasKey ? 'Ключ API сохранён на стороне приложения' : 'Ключ API не задан';
      keyStatus.style.color = p.hasKey ? 'var(--ok)' : 'var(--warn)';
    };

    provSel.addEventListener('change', syncModels);
    syncModels();

    const problemInput = el('textarea', {
      className: 'glass-textarea',
      placeholder: 'Например: Discord не подключается, висит на Connecting. YouTube работает.'
    });

    const answerBox = el('pre', { className: 'terminal-box', style: { minHeight: '120px' }, text: 'Здесь появится разбор' });
    const histList = el('div', { style: { display: 'flex', flexDirection: 'column', gap: '6px' } });

    const renderHist = () => {
      clearEl(histList);
      if (!state.aiHistory.length) {
        histList.appendChild(el('div', { className: 'field-hint', text: api.connected ? 'Нажмите «Загрузить», чтобы показать сохранённые разборы.' : 'История прошлых разборов пуста.' }));
        return;
      }
      state.aiHistory.forEach((h) => {
        const title = h.problem ? h.problem.split('\n')[0].slice(0, 56) : (h.verdict || 'Разбор');
        const when = h.asked_at ? h.asked_at.slice(0, 16).replace('T', ' ') : (h.time || '');
        const answerText = h.answer || formatAiAnalysis(h);
        histList.appendChild(el('button', {
          type: 'button',
          className: 'strategy-item',
          onClick: () => { answerBox.textContent = answerText; }
        },
          el('span', { className: 'strategy-item-name', text: `${when ? when + ' · ' : ''}${title}` }),
          el('span', { className: 'strategy-badge', text: h.provider || '' })
        ));
      });
    };
    renderHist();

    const btnRefreshModels = el('button', {
      type: 'button',
      className: 'btn-glass btn-sm',
      text: 'Обновить список',
      onClick: async () => {
        if (api.connected && api.hasCap('post', 'ai-models')) {
          try {
            const r = await api.post('ai-models', { provider: provSel.value });
            const op = r && r.operationId ? await api.pollOperation(r.operationId, 'Загрузка списка моделей…') : null;
            if (op && op.state === 'done' && Array.isArray(op.models) && op.models.length) {
              const p = state.aiProviders.find((x) => x.id === provSel.value);
              if (p) p.models = op.models;
              syncModels();
              showToast(`Загружено моделей: ${op.models.length}`);
            }
          } catch (err) {
            showToast(err.message);
          }
        } else {
          showToast('Список моделей обновлён');
        }
      }
    });

    const btnSaveKey = el('button', {
      type: 'button',
      className: 'btn-glass btn-sm',
      text: 'Сохранить ключ',
      onClick: async () => {
        if (api.connected && api.hasCap('post', 'configure-ai-key')) {
          try {
            const r = await api.post('configure-ai-key', { provider: provSel.value });
            const op = r && r.operationId ? await api.pollOperation(r.operationId, 'Сохранение ключа…') : null;
            const provRes = await api.get('ai-providers');
            if (Array.isArray(provRes.providers)) state.aiProviders = provRes.providers;
            syncModels();
            if (op && op.state === 'done') showToast('Ключ сохранён в защищённом хранилище');
          } catch (err) {
            showToast(err.message);
          }
        } else {
          const p = state.aiProviders.find((x) => x.id === provSel.value);
          if (p) p.hasKey = true;
          syncModels();
          showToast('Демо: ключ сохранён');
        }
      }
    });

    const btnWhereKey = el('button', {
      type: 'button',
      className: 'btn-glass btn-sm',
      text: 'Где взять',
      onClick: () => {
        const url = EXTERNAL_URLS[provSel.value] || EXTERNAL_URLS.github;
        copyToClipboard(url, `Ссылка на ключи (${provSel.value}) скопирована: ${url}`);
      }
    });

    const btnAnalyze = el('button', {
      type: 'button',
      className: 'btn-primary',
      text: 'Разобрать',
      onClick: async () => {
        const problem = problemInput.value.trim();
        answerBox.textContent = 'Анализирую диагностический пакет…';
        let replyText = '';
        if (api.connected && api.hasCap('post', 'run-ai-diagnostics')) {
          try {
            const r = await api.post('run-ai-diagnostics', {
              provider: provSel.value,
              model: modelSel.value,
              problem
            });
            const op = r && r.operationId ? await api.pollOperation(r.operationId, 'ИИ-диагностика…') : null;
            if (!op || op.state === 'cancelled') {
              answerBox.textContent = 'Запрос отменён.';
              return;
            }
            if (op.state === 'failed') {
              answerBox.textContent = `Ошибка: ${op.error || 'не удалось выполнить разбор'}`;
              return;
            }
            replyText = formatAiAnalysis(op.analysis);
          } catch (err) {
            answerBox.textContent = `Ошибка ИИ-диагностики: ${err.message}`;
            return;
          }
        } else {
          await new Promise((r) => setTimeout(r, 380));
          replyText = `Провайдер: ${provSel.value} (${modelSel.value})\nЗапрос: ${problem || 'Общая проверка'}\n\n1. Стратегия «${state.selectedStrategy}» корректно обрабатывает TCP/UDP.\n2. При активном VPN включите паузу обхода на вкладке «Обзор».`;
        }
        answerBox.textContent = replyText;
        state.aiHistory.unshift({ time: nowTime().slice(0, 5), provider: provSel.value, problem: problem || 'Проверка', answer: replyText });
        renderHist();
      }
    });

    const btnExport = el('button', {
      type: 'button',
      className: 'btn-glass',
      text: 'Выгрузить пакет для любого ИИ',
      onClick: async () => {
        const problem = problemInput.value.trim();
        if (api.connected && api.hasCap('post', 'export-diagnostics')) {
          try {
            const r = await api.post('export-diagnostics', { problem });
            const op = r && r.operationId ? await api.pollOperation(r.operationId, 'Экспорт диагностического пакета…') : null;
            if (op && op.state === 'done') {
              showToast(`Пакет сохранён: ${op.fileName || 'ZIP'}`);
            }
            return;
          } catch (err) {
            showToast(err.message);
            return;
          }
        }
        await copyToClipboard(`ZapretXmel ${state.appVersion} | Core ${state.coreVersion} | Strategy: ${state.selectedStrategy}`, 'Обезличенный пакет скопирован');
      }
    });

    const btnLoadHist = el('button', {
      type: 'button',
      className: 'btn-glass btn-sm',
      text: 'Загрузить',
      onClick: async () => {
        if (api.connected && api.hasCap('post', 'ai-history')) {
          try {
            const r = await api.post('ai-history', { clear: false });
            const op = r && r.operationId ? await api.pollOperation(r.operationId, 'Загрузка истории…') : null;
            if (op && op.state === 'done' && Array.isArray(op.entries)) {
              state.aiHistory = op.entries;
              renderHist();
            }
          } catch (err) {
            showToast(err.message);
          }
        }
      }
    });

    const btnClearHist = el('button', {
      type: 'button',
      className: 'btn-glass btn-sm',
      text: 'Очистить',
      onClick: async () => {
        if (api.connected && api.hasCap('post', 'ai-history')) {
          try {
            const r = await api.post('ai-history', { clear: true });
            const op = r && r.operationId ? await api.pollOperation(r.operationId, 'Очистка истории…') : null;
            if (!op || op.state !== 'done') return;
          } catch (err) {
            showToast(err.message);
            return;
          }
        }
        state.aiHistory = [];
        renderHist();
      }
    });

    openModal('ИИ диагностика', [
      el('div', { className: 'field-grid' },
        el('div', { className: 'field-group' }, el('label', { className: 'field-label', text: 'Провайдер ИИ' }), provSel, keyStatus),
        el('div', { className: 'field-group' }, el('label', { className: 'field-label', text: 'Модель' }), modelSel)
      ),
      el('div', { className: 'btn-bar' }, btnRefreshModels, btnSaveKey, btnWhereKey),
      el('div', { className: 'field-group' }, el('label', { className: 'field-label', text: 'Описание проблемы' }), problemInput),
      el('div', { className: 'btn-bar' }, btnAnalyze, btnExport),
      answerBox,
      el('div', { className: 'card-head-row' },
        el('span', { className: 'section-eyebrow', text: 'Прошлые разборы' }),
        el('div', { className: 'btn-bar' }, api.connected ? btnLoadHist : null, btnClearHist)
      ),
      histList
    ], [{ label: 'Закрыть', primary: true, onClick: closeModal }], true);
  }

  async function openSupportReportModal() {
    let reportText = `ZapretXmel: ${state.appVersion}\nЯдро zapret: ${state.coreVersion}\nРежим запуска: ${state.runMode}\nСтратегия: ${state.selectedStrategy}\nОбход: ${state.bypassOn ? 'активен' : 'выключен'}\nПрокси Telegram: ${state.tgOn ? 'работает' : 'остановлен'}\n[Личные данные, ключи прокси и IPv4 скрыты]`;
    if (api.connected && api.hasCap('post', 'support-report')) {
      try {
        const r = await api.post('support-report', {});
        const op = r && r.operationId ? await api.pollOperation(r.operationId, 'Сбор отчёта…') : null;
        if (!op || op.state === 'cancelled') return;
        if (op.state === 'done' && typeof op.text === 'string') reportText = op.text;
      } catch (err) {
        showToast(err.message);
        return;
      }
    }
    const pre = el('pre', { className: 'terminal-box', text: reportText });
    openModal('Сообщить о поломке', [
      el('p', { text: 'Обезличенный отчёт готов к отправке. Проверьте содержимое перед публикацией:' }),
      pre
    ], [
      { label: 'Скопировать отчёт', onClick: () => copyToClipboard(reportText, 'Отчёт скопирован в буфер обмена') },
      { label: 'Скопировать и открыть Issues', primary: true, onClick: () => { copyToClipboard(reportText, 'Отчёт и ссылка Issues скопированы'); openExternalLinkInfo('github-issues', 'GitHub Issues'); } }
    ], true);
  }

  async function openHostItem(item) {
    if (api.connected && api.hasCap('post', 'open-host-item')) {
      try {
        const r = await api.post('open-host-item', { item });
        if (r && r.operationId) await api.pollOperation(r.operationId, 'Открытие…');
        return;
      } catch (err) {
        showToast(err.message);
        return;
      }
    }
    showToast(`Открытие в системе: ${item}`);
  }

  /* =========================================================================
     10. EVENT BINDINGS
  ========================================================================= */
  const mainNavEl = $('main-nav');
  const navMoreWrap = $('nav-more-wrap');
  const navMoreBtn = $('nav-more-btn');
  const navMoreMenu = $('nav-more-menu');
  const navTabButtons = Array.from(document.querySelectorAll('#main-nav > .nav-item[data-tab]'));

  function renderNavMoreMenu(hiddenButtons, isNarrow) {
    if (!navMoreMenu || !navMoreBtn || !navMoreWrap) return;
    navMoreMenu.textContent = '';
    let activeInside = false;
    let activeLabel = 'Обзор';
    navTabButtons.forEach((b) => {
      if (b.dataset.tab === state.activeTab) activeLabel = b.textContent.trim();
    });

    hiddenButtons.forEach((b) => {
      const isAct = b.dataset.tab === state.activeTab;
      if (isAct) activeInside = true;
      const item = el('button', {
        type: 'button',
        className: `nav-more-item${isAct ? ' active' : ''}`,
        role: 'menuitem',
        text: b.textContent.trim(),
        onClick: () => {
          closeAllDropdowns();
          switchTab(b.dataset.tab);
        },
      });
      navMoreMenu.appendChild(item);
    });

    navMoreBtn.textContent = isNarrow ? `☰ ${activeLabel} ▾` : (activeInside ? `${activeLabel} ▾` : 'Ещё ▾');
    navMoreBtn.classList.toggle('active', !isNarrow && activeInside);
    navMoreBtn.setAttribute('aria-label', isNarrow ? `Раздел: ${activeLabel}. Открыть меню разделов` : 'Дополнительные разделы');
  }

  function layoutPriorityNav() {
    if (!mainNavEl || !navMoreWrap || !navMoreBtn) return;
    const isNarrow = window.innerWidth <= 480;
    mainNavEl.classList.toggle('narrow-mode', isNarrow);

    if (isNarrow) {
      navTabButtons.forEach((b) => b.classList.add('nav-hidden'));
      navMoreWrap.classList.add('visible');
      mainNavEl.classList.add('has-overflow');
      renderNavMoreMenu(navTabButtons, true);
      return;
    }

    navTabButtons.forEach((b) => b.classList.remove('nav-hidden'));
    navMoreWrap.classList.remove('visible');
    mainNavEl.classList.remove('has-overflow');

    const availW = mainNavEl.clientWidth - 12;
    if (availW <= 0) return;

    const totalItemsW = navTabButtons.reduce((sum, b) => sum + b.offsetWidth + 2, 0);
    if (totalItemsW <= availW) {
      renderNavMoreMenu([], false);
      return;
    }

    navMoreWrap.classList.add('visible');
    mainNavEl.classList.add('has-overflow');
    const moreW = Math.max(navMoreWrap.offsetWidth || 84, 84) + 8;
    const hidden = [];
    let usedW = 0;

    navTabButtons.forEach((b) => {
      const w = b.offsetWidth + 2;
      if (usedW + w + moreW <= availW) {
        usedW += w;
      } else {
        b.classList.add('nav-hidden');
        hidden.push(b);
      }
    });

    if (!hidden.length) {
      navMoreWrap.classList.remove('visible');
      mainNavEl.classList.remove('has-overflow');
    }
    renderNavMoreMenu(hidden, false);
  }

  navTabButtons.forEach((b) => {
    b.addEventListener('click', () => switchTab(b.dataset.tab));
  });

  if (navMoreBtn && navMoreMenu) {
    navMoreBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      const willOpen = !navMoreMenu.classList.contains('open');
      closeAllDropdowns();
      if (willOpen) {
        navMoreMenu.classList.add('open');
        navMoreBtn.setAttribute('aria-expanded', 'true');
      }
    });
    navMoreMenu.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        closeAllDropdowns();
        navMoreBtn.focus();
      }
    });
  }

  if (typeof ResizeObserver !== 'undefined' && mainNavEl) {
    new ResizeObserver(() => layoutPriorityNav()).observe(mainNavEl);
  }
  window.addEventListener('resize', layoutPriorityNav);
  layoutPriorityNav();
  document.querySelectorAll('button[data-set-theme]').forEach((b) => {
    b.addEventListener('click', () => setTheme(b.dataset.setTheme));
  });

  $('btn-github').addEventListener('click', () => openExternalLinkInfo('github', 'Репозиторий ZapretXmel'));
  $('btn-help').addEventListener('click', openHelpModal);
  $('btn-mini-toggle').addEventListener('click', () => setMiniMode(true));
  $('btn-mini-expand').addEventListener('click', () => setMiniMode(false));
  $('btn-banner-updates').addEventListener('click', () => switchTab('updates'));
  $('btn-banner-dismiss').addEventListener('click', () => { state.updateBannerDismissed = true; syncAllUI(); });
  $('btn-ext-diag').addEventListener('click', () => switchTab('diagnostics'));
  $('btn-min').addEventListener('click', () => showToast('Предпросмотр: сворачивание управляется окном WebView2'));
  $('btn-max').addEventListener('click', () => showToast('Предпросмотр: разворачивание управляется окном WebView2'));
  $('btn-close').addEventListener('click', () => showToast('Предпросмотр: закрытие управляется нативной панелью'));

  // Mini-window controls
  $('btn-mini-sections').addEventListener('click', () => toggleDropdown('btn-mini-sections', 'mini-sections-menu'));
  document.querySelectorAll('[data-mini-nav]').forEach((b) => {
    b.addEventListener('click', () => {
      closeAllDropdowns();
      setMiniMode(false);
      switchTab(b.dataset.miniNav);
    });
  });
  $('mini-btn-bypass').addEventListener('click', () => toggleBypass(!state.bypassOn));
  $('mini-btn-tg').addEventListener('click', () => toggleTelegram(!state.tgOn));
  $('btn-mini-updates').addEventListener('click', () => { setMiniMode(false); switchTab('updates'); });

  async function runMiniSiteCheck() {
    const site = $('mini-site-input').value.trim();
    if (!site) {
      $('mini-check-result').textContent = 'Впишите адрес сайта.';
      return;
    }
    $('mini-check-result').textContent = `Проверяю ${site}…`;
    if (api.connected && api.hasCap('post', 'run-network-diagnostics')) {
      try {
        await api.post('run-network-diagnostics', { action: 'connection', host: site });
        while (true) {
          await new Promise((r) => setTimeout(r, 500));
          const st = await api.get('network-diagnostics');
          if (!st.running) {
            $('mini-check-result').textContent = st.result || 'Проверка завершена.';
            return;
          }
        }
      } catch (err) {
        $('mini-check-result').textContent = `Ошибка: ${err.message}`;
        return;
      }
    }
    setTimeout(() => {
      $('mini-check-result').textContent = state.bypassOn ? `${site}: доступно (TLS 1.3 · 41 мс)` : `${site}: сброс TLS (обход выключен)`;
    }, 350);
  }
  $('btn-mini-check').addEventListener('click', runMiniSiteCheck);
  $('mini-site-input').addEventListener('keydown', (e) => { if (e.key === 'Enter') runMiniSiteCheck(); });

  // Dashboard droplets, strategy strip, VPN & quick check
  domDrop.btnBypass.addEventListener('click', () => toggleBypass(!state.bypassOn));
  domDrop.btnTg.addEventListener('click', () => toggleTelegram(!state.tgOn));
  domDrop.cornerBypass.addEventListener('click', () => toggleBypass(!state.bypassOn));
  domDrop.cornerTg.addEventListener('click', () => toggleTelegram(!state.tgOn));
  if ($('btn-ai-dns')) $('btn-ai-dns').addEventListener('click', toggleAiDns);
  if ($('chk-autopick-adaptive')) {
    $('chk-autopick-adaptive').addEventListener('change', (e) => {
      state.autopickAdaptive = e.target.checked;
    });
  }
  domDrop.mergedHero.addEventListener('click', () => {
    const cx = stageW * 0.5, cy = stageH * 0.47;
    dropPhysics.squishVel += 0.28;
    exciteSoftBody(dropPhysics.nodesMergedVel, 7.2, 'poke');
    spawnRing(cx, cy, 230, 'mix', 2.0);
  });

  $('overview-strat-select').addEventListener('change', async (e) => {
    const chosen = e.target.value;
    if (!chosen) return;
    state.selectedStrategy = chosen;
    state.inspectedStrategy = chosen;
    if (api.connected) {
      try { await api.post('select-strategy', { name: chosen }); } catch (err) { showToast(err.message); }
    }
    syncAllUI();
    addLog('app', 'info', `Выбрана стратегия: ${chosen}`);
  });

  $('btn-overview-apply').addEventListener('click', async () => {
    if (state.externalInstall) {
      showToast('Сторонняя установка zapret — управление заблокировано');
      return;
    }
    const diff = state.bypassOn && state.activeStrategy && state.selectedStrategy !== state.activeStrategy;
    if (!state.bypassOn || diff) {
      if (api.connected && api.hasCap('post', 'apply-strategy')) {
        try {
          setBusy(true, 'Применение стратегии…');
          await api.post('apply-strategy', { name: state.selectedStrategy });
          await refreshStateFromApi();
          syncAllUI();
          showToast(`Применена стратегия «${state.selectedStrategy}»`);
        } catch (err) {
          showToast(err.message);
        } finally {
          setBusy(false);
        }
      } else {
        await toggleBypass(true);
      }
    } else {
      await toggleBypass(false);
    }
  });

  $('chk-pause-vpn').addEventListener('change', async (e) => {
    const enabled = e.target.checked;
    if (api.connected && api.hasCap('post', 'set-app-settings')) {
      try {
        await api.post('set-app-settings', { values: { pauseForVpn: enabled } });
        state.pauseForVpn = enabled;
      } catch (err) {
        e.target.checked = state.pauseForVpn;
        showToast(err.message);
        return;
      }
    } else {
      state.pauseForVpn = enabled;
    }
    syncAllUI();
    showToast(state.pauseForVpn ? 'Пауза обхода при VPN включена' : 'Пауза обхода при VPN выключена');
  });

  $('select-vpn-target').addEventListener('change', async (e) => {
    const val = e.target.value;
    if (val === 'current-app') return;
    let payload = { kind: 'auto' };
    if (val === 'application') payload = { kind: 'application' };
    else if (val.startsWith('adapter:')) payload = { kind: 'adapter', adapter: val.slice(8) };

    if (api.connected && api.hasCap('post', 'set-vpn-target')) {
      try {
        const res = await api.post('set-vpn-target', payload);
        if (res && res.operationId) {
          const op = await api.pollOperation(res.operationId, 'Настройка цели VPN…');
          if (op && op.state === 'done' && op.target) state.vpnCurrent = op.target;
        }
        await loadVpnTargetsFromApi();
      } catch (err) {
        showToast(err.message);
      }
    } else {
      state.vpnTargetValue = val;
      state.vpnCurrent = e.target.options[e.target.selectedIndex].text;
    }
    syncAllUI();
    showToast(`Цель VPN: ${state.vpnCurrent}`);
  });

  $('btn-quick-check').addEventListener('click', async () => {
    state.quickCheckResult = { messageOnly: 'Проверяю доступность сервисов…', showRepair: false };
    renderQuickCheckBox();
    if (api.connected && api.hasCap('post', 'quick-check')) {
      try {
        await api.post('quick-check', {});
        while (true) {
          await new Promise((r) => setTimeout(r, 600));
          const cc = await api.get('connection-check');
          if (!cc.running) {
            state.quickCheckResult = cc.result || { messageOnly: 'Проверка завершена', showRepair: false };
            renderQuickCheckBox();
            return;
          }
        }
      } catch (err) {
        state.quickCheckResult = { messageOnly: `Ошибка проверки: ${err.message}`, showRepair: false };
        renderQuickCheckBox();
        return;
      }
    }
    setTimeout(() => {
      const ok = state.bypassOn && !state.bypassPausedByVpn;
      state.quickCheckResult = ok
        ? { judged: true, working: ['YouTube', 'Discord', 'Google'], broken: [], verdict: 'Все сервисы доступны', notes: [`Проверено в ${nowTime().slice(0, 5)}`] }
        : { judged: true, working: ['Google'], broken: ['YouTube', 'Discord'], verdict: 'Обход выключен', notes: ['Включите обход или нажмите «Починить»'] };
      renderQuickCheckBox();
    }, 420);
  });

  $('btn-start-repair').addEventListener('click', async () => {
    state.repairRunning = true;
    state.quickCheckResult = { messageOnly: 'Подготовка автоматической починки…', showRepair: true };
    renderQuickCheckBox();
    if (api.connected && api.hasCap('post', 'start-repair')) {
      try {
        const r = await api.post('start-repair', {});
        const op = r && r.operationId ? await api.pollOperation(r.operationId, 'Починка обхода…') : null;
        if (!op || op.state !== 'done') {
          state.repairRunning = false;
          state.quickCheckResult = { messageOnly: op && op.state === 'cancelled' ? 'Починка отменена.' : (op?.error || 'Не удалось начать починку.'), showRepair: true };
          renderQuickCheckBox();
          return;
        }
        state.quickCheckResult = { messageOnly: 'Подбираю рабочую стратегию…', showRepair: true };
        renderQuickCheckBox();
        while (state.repairRunning) {
          await new Promise((r) => setTimeout(r, 800));
          const cc = await api.get('connection-check');
          if (!cc.repairing) {
            state.repairRunning = false;
            state.quickCheckResult = cc.result || { messageOnly: 'Починка завершена.', showRepair: false };
            await refreshStateFromApi();
            syncAllUI();
            return;
          }
        }
      } catch (err) {
        state.repairRunning = false;
        state.quickCheckResult = { messageOnly: err.message, showRepair: true };
        renderQuickCheckBox();
      }
      return;
    }
    await new Promise((r) => setTimeout(r, 800));
    if (state.repairRunning) {
      state.repairRunning = false;
      await toggleBypass(true);
      state.quickCheckResult = { judged: true, working: ['YouTube', 'Discord', 'Google'], broken: [], verdict: 'Починка завершена', notes: ['Обход восстановлен'] };
      renderQuickCheckBox();
    }
  });

  $('btn-cancel-repair').addEventListener('click', async () => {
    state.repairRunning = false;
    if (api.connected && api.hasCap('post', 'cancel-repair')) {
      try { await api.post('cancel-repair', {}); } catch {}
    }
    state.quickCheckResult = { messageOnly: 'Починка остановлена пользователем.', showRepair: true };
    renderQuickCheckBox();
  });

  $('btn-quick-autopick').addEventListener('click', () => switchTab('autopick'));
  $('btn-quick-updates').addEventListener('click', () => { switchTab('updates'); $('btn-upd-check-core').click(); });

  // Strategies actions
  $('strat-search').addEventListener('input', (e) => { state.strategySearch = e.target.value; renderStrategies(); });
  $('btn-strat-search-clear').addEventListener('click', () => { state.strategySearch = ''; $('strat-search').value = ''; renderStrategies(); });

  $('btn-strat-check-all').addEventListener('click', async () => {
    if (api.connected && api.hasCap('post', 'check-strategies')) {
      try {
        await api.post('check-strategies', {});
        showToast('Проверка запускаемости стратегий запущена');
      } catch (err) {
        showToast(err.message);
      }
      return;
    }
    state.strategies.forEach((s) => { s.checkStatus = 'ok'; });
    renderStrategies();
    showToast('Проверка запускаемости стратегий завершена');
  });

  $('btn-strat-apply').addEventListener('click', async () => {
    if (state.externalInstall) {
      showToast('Сторонняя установка zapret — управление заблокировано');
      return;
    }
    const name = state.inspectedStrategy;
    if (!name) return;
    state.selectedStrategy = name;
    if (api.connected && api.hasCap('post', 'apply-strategy')) {
      try {
        setBusy(true, `Применение «${name}»…`);
        await api.post('apply-strategy', { name });
        await refreshStateFromApi();
        syncAllUI();
        showToast(`Применена стратегия «${name}»`);
      } catch (err) {
        showToast(err.message);
      } finally {
        setBusy(false);
      }
      return;
    }
    await toggleBypass(true);
  });

  $('btn-strat-select-only').addEventListener('click', async () => {
    const name = state.inspectedStrategy;
    if (!name) return;
    if (api.connected) {
      try {
        await api.post('select-strategy', { name });
      } catch (err) {
        showToast(err.message);
        return;
      }
    }
    state.selectedStrategy = name;
    populateStrategySelect();
    syncAllUI();
    showToast(`Выбрана стратегия «${name}»`);
  });

  $('btn-strat-fav').addEventListener('click', async () => {
    const name = state.inspectedStrategy;
    if (!name) return;
    const isFav = !state.favorites.has(name);
    if (api.connected && api.hasCap('post', 'set-favorite')) {
      try {
        const res = await api.post('set-favorite', { name, enabled: isFav });
        if (res.favorite) state.favorites.add(name);
        else state.favorites.delete(name);
      } catch (err) {
        showToast(err.message);
        return;
      }
    } else {
      if (isFav) state.favorites.add(name);
      else state.favorites.delete(name);
    }
    populateStrategySelect();
    renderStrategies();
  });

  $('btn-strat-add').addEventListener('click', async () => {
    if (api.connected && api.hasCap('post', 'import-strategy')) {
      try {
        const res = await api.post('import-strategy', {});
        const op = res && res.operationId ? await api.pollOperation(res.operationId, 'Добавление стратегии…') : null;
        if (op && op.state === 'done') {
          await loadStrategiesFromApi();
          if (op.name) state.inspectedStrategy = op.name;
          populateStrategySelect();
          syncAllUI();
          showToast(`Стратегия «${op.name || 'новая'}» добавлена`);
        }
        return;
      } catch (err) {
        showToast(err.message);
        return;
      }
    }
    const inp = el('input', { className: 'glass-input', placeholder: 'Например: custom (My ISP)' });
    openModal('Добавить свою стратегию (.bat)', [
      el('p', { text: 'В WebView2 откроется выбор .bat файла. В демо-режиме введите имя стратегии:' }),
      inp
    ], [
      { label: 'Отмена', onClick: closeModal },
      {
        label: 'Добавить',
        primary: true,
        onClick: () => {
          const val = inp.value.trim();
          if (!val) return;
          state.strategies.push({ name: val, checkStatus: 'ok', stability: '', serviceRates: [], sections: DEFAULT_SECTIONS });
          state.inspectedStrategy = val;
          populateStrategySelect();
          syncAllUI();
          closeModal();
          showToast(`Стратегия «${val}» добавлена`);
        }
      }
    ]);
  });

  $('btn-strat-copy').addEventListener('click', async () => {
    const name = state.inspectedStrategy;
    if (!name) return;
    if (api.connected && api.hasCap('post', 'duplicate-strategy')) {
      try {
        const res = await api.post('duplicate-strategy', { name });
        await loadStrategiesFromApi();
        if (res && res.name) {
          state.inspectedStrategy = res.name;
          await loadStrategyDetails(res.name);
        }
        populateStrategySelect();
        syncAllUI();
        showToast(`Создана копия «${res.name || name}»`);
        return;
      } catch (err) {
        showToast(err.message);
        return;
      }
    }
    const copyName = `${name} (копия)`;
    state.strategies.push({ name: copyName, checkStatus: 'ok', stability: '', serviceRates: [], sections: DEFAULT_SECTIONS });
    state.inspectedStrategy = copyName;
    populateStrategySelect();
    syncAllUI();
    showToast(`Создана копия «${copyName}»`);
  });

  // Autopick actions
  $('btn-autopick-help').addEventListener('click', () => {
    openModal('Как устроен подбор стратегии', [
      el('p', { text: '1. Сначала выполняется базовый замер без обхода — стратегия побеждает, только если она его превзошла.' }),
      el('p', { text: '2. Сначала сравнивается число полностью заработавших сервисов, и только потом общее число проверок.' }),
      el('p', { text: '3. «Проверка DPI» проверяет реальную передачу байт на нейтральных хостах.' })
    ], [{ label: 'Понятно', primary: true, onClick: closeModal }]);
  });

  $('chk-autopick-stop-early').addEventListener('change', async (e) => {
    const val = e.target.checked;
    state.autopickStopEarly = val;
    if (api.connected && api.hasCap('post', 'set-app-settings')) {
      try {
        await api.post('set-app-settings', { values: { autopickStopEarly: val } });
      } catch (err) {
        e.target.checked = !val;
        state.autopickStopEarly = !val;
        showToast(err.message);
      }
    }
  });

  function applyAutopickReport(report) {
    if (!report) return;
    state.autopickMode = report.mode || 'services';
    state.autopickBest = report.best || '';
    const scores = Array.isArray(report.scores) ? report.scores : [];
    state.autopickRows = scores.map((s) => ({
      ...s,
      best: Boolean(report.best && s.name === report.best && !s.baseline),
      services: s.started === false ? 'не запустилась' : (s.baseline ? 'база' : `${s.ok} / ${s.ok + s.error}`)
    }));
    $('autopick-verdict-box').style.display = report.best ? 'flex' : 'none';
    if (report.best) {
      $('autopick-verdict-text').textContent = `Лучшая стратегия: ${report.best}`;
    }
    if (report.timings) {
      const parts = Object.entries(report.timings).filter(([, v]) => v >= 0.05).map(([k, v]) => `${k}: ${Number(v).toFixed(1)}с`);
      if (parts.length) $('autopick-timer-text').textContent = parts.join(' · ');
    }
  }

  function finishAutopickUi(completed) {
    clearInterval(state.autopickTimer);
    state.autopickRunning = false;
    state.autopickPreparing = false;
    setBusy(false);
    $('autopick-step-text').textContent = completed ? 'Подбор завершён' : 'Подбор остановлен';
    $('autopick-status-badge').textContent = completed ? 'завершён' : 'прерван';
    if (completed) {
      $('autopick-progress-fill').style.width = '100%';
      $('autopick-progress-bar').setAttribute('aria-valuenow', '100');
      $('btn-autopick-add-mylist').style.display = state.autopickUncoveredDomain ? 'inline-flex' : 'none';
    }
    renderAutopick();
  }

  async function pollAutopickLoop() {
    while (state.autopickRunning) {
      await new Promise((r) => setTimeout(r, 700));
      if (!api.connected) break;
      try {
        const st = await api.get('autopick');
        state.autopickPreparing = Boolean(st.preparing);
        if (st.progress) $('autopick-step-text').textContent = st.progress;
        if (st.report) applyAutopickReport(st.report);
        state.autopickElapsed += 1;
        $('autopick-timer-text').textContent = `Прошло ${formatDuration(state.autopickElapsed)}`;
        const active = Boolean(st.running || st.preparing);
        if (!active) {
          finishAutopickUi(!(st.report && st.report.cancelled));
          await refreshStateFromApi();
          syncAllUI();
          break;
        }
        renderAutopick();
      } catch {
        finishAutopickUi(false);
        break;
      }
    }
  }

  async function startAutopick() {
    if (state.autopickRunning) {
      if (api.connected && api.hasCap('post', 'cancel-autopick')) {
        try { await api.post('cancel-autopick', {}); } catch (err) { showToast(err.message); }
      }
      finishAutopickUi(false);
      return;
    }

    const dpiChip = state.targets.find((t) => t.id === 'dpi');
    const mode = dpiChip && dpiChip.on ? 'dpi' : 'services';
    const serviceChips = state.targets.filter((t) => t.id !== 'dpi');
    const chosen = serviceChips.filter((t) => t.on);
    if (mode === 'services' && !chosen.length) {
      showToast('Выберите хотя бы один сервис');
      return;
    }

    state.autopickRunning = true;
    state.autopickElapsed = 0;
    state.autopickRows = [];
    state.autopickBest = '';
    $('autopick-verdict-box').style.display = 'none';
    $('autopick-step-text').textContent = 'Подготовка замеров (preparing)…';
    $('autopick-status-badge').textContent = 'идёт подбор…';
    $('autopick-progress-fill').style.width = '12%';
    setBusy(true, 'Подбор стратегии…');
    renderAutopick();

    if (api.connected && api.hasCap('post', 'start-autopick')) {
      try {
        const payload = mode === 'dpi'
          ? { mode: 'dpi' }
          : (chosen.length === serviceChips.length ? { mode: 'services' } : { mode: 'services', services: chosen.map((c) => c.name) });
        if (mode === 'services' && api.hasExt('adaptive-autopick') && state.autopickAdaptive) {
          payload.adaptive = true;
        }
        await api.post('start-autopick', payload);
        pollAutopickLoop();
        return;
      } catch (err) {
        if (err.status === 400 && mode === 'services') {
          try {
            await api.post('start-autopick', { mode: 'services' });
            pollAutopickLoop();
            return;
          } catch (err2) {
            showToast(err2.message);
          }
        } else {
          showToast(err.message);
        }
        finishAutopickUi(false);
        return;
      }
    }

    const totalSrv = chosen.length || 1;
    const totalChk = chosen.reduce((a, b) => a + b.checks, 0) || 3;
    const steps = [
      { name: 'Без обхода (база)', ratio: 0.35, block: 'TLS RST', ms: 170, baseline: true, best: false },
      { name: 'general', ratio: 0.72, block: 2, ms: 220, baseline: false, best: false },
      { name: 'general (ALT)', ratio: 1.0, block: 0, ms: 200, baseline: false, best: true }
    ];
    let idx = 0;
    state.autopickTimer = setInterval(() => {
      state.autopickElapsed += 1;
      const pct = Math.min(100, Math.round(((idx + 1) / steps.length) * 100));
      $('autopick-progress-fill').style.width = `${pct}%`;
      $('autopick-progress-bar').setAttribute('aria-valuenow', String(pct));
      $('autopick-timer-text').textContent = `Прошло ${formatDuration(state.autopickElapsed)}`;
      if (idx >= steps.length) {
        state.autopickBest = 'general (ALT)';
        $('autopick-verdict-box').style.display = 'flex';
        $('autopick-verdict-text').textContent = 'Лучшая стратегия: general (ALT)';
        finishAutopickUi(true);
        return;
      }
      const st = steps[idx++];
      $('autopick-step-text').textContent = `Проверка: ${st.name}`;
      const ok = Math.round(totalChk * st.ratio);
      state.autopickRows.push({
        name: st.name,
        services: st.baseline ? 'база' : `${st.ratio === 1 ? totalSrv : Math.max(1, Math.floor(totalSrv * st.ratio))} / ${totalSrv}`,
        ok,
        error: totalChk - ok,
        blocked: st.block,
        medianMs: st.ms,
        baseline: st.baseline,
        started: true,
        best: st.best
      });
      renderAutopick();
      if (state.autopickStopEarly && st.best) {
        state.autopickBest = st.name;
        $('autopick-verdict-box').style.display = 'flex';
        $('autopick-verdict-text').textContent = `Лучшая стратегия: ${st.name}`;
        finishAutopickUi(true);
      }
    }, 620);
  }

  $('btn-autopick-start').addEventListener('click', startAutopick);
  $('btn-autopick-resume').addEventListener('click', startAutopick);

  $('btn-autopick-apply-best').addEventListener('click', async () => {
    if (!state.autopickBest) { showToast('Нет лучшей стратегии для применения'); return; }
    if (api.connected && api.hasCap('post', 'apply-autopick')) {
      try {
        setBusy(true, 'Применение лучшей стратегии…');
        await api.post('apply-autopick', {});
        await refreshStateFromApi();
        syncAllUI();
        showToast(`Применена стратегия «${state.autopickBest}»`);
        switchTab('dashboard');
      } catch (err) {
        showToast(err.message);
      } finally {
        setBusy(false);
      }
      return;
    }
    state.selectedStrategy = state.autopickBest;
    await toggleBypass(true);
    switchTab('dashboard');
  });

  $('btn-autopick-merge').addEventListener('click', async () => {
    if (api.connected && api.hasCap('post', 'merge-strategies')) {
      try {
        await api.post('merge-strategies', {});
        state.autopickRunning = true;
        $('autopick-step-text').textContent = 'Перепроверка объединённой стратегии…';
        pollAutopickLoop();
      } catch (err) {
        showToast(err.message);
      }
      return;
    }
    const mergedName = 'merged (best parts)';
    if (!state.strategies.some((s) => s.name === mergedName)) {
      state.strategies.push({ name: mergedName, checkStatus: 'ok', stability: '', serviceRates: [], sections: DEFAULT_SECTIONS });
      populateStrategySelect();
    }
    state.selectedStrategy = mergedName;
    syncAllUI();
    showToast(`Собрана комбинированная стратегия «${mergedName}»`);
  });

  $('btn-autopick-add-target').addEventListener('click', async () => {
    if (api.connected && api.hasCap('post', 'open-host-item')) {
      await openHostItem('probe-targets');
      return;
    }
    const inp = el('input', { className: 'glass-input', placeholder: 'Например: twitch.tv' });
    openModal('Добавить свои цели', [
      el('p', { text: 'Укажите домен для проверки при подборе:' }),
      inp
    ], [
      { label: 'Отмена', onClick: closeModal },
      {
        label: 'Добавить',
        primary: true,
        onClick: () => {
          const val = inp.value.trim();
          if (!val) return;
          state.targets.splice(state.targets.length - 1, 0, { id: val, name: val, checks: 2, on: true });
          state.autopickUncoveredDomain = val.toLowerCase();
          renderAutopick();
          closeModal();
          showToast(`Цель «${val}» добавлена`);
        }
      }
    ]);
  });

  $('btn-autopick-add-mylist').addEventListener('click', async () => {
    const dom = state.autopickUncoveredDomain;
    if (!dom) return;
    if (!state.lists['list-general-user.txt'].includes(dom)) {
      state.lists['list-general-user.txt'].push(dom);
      state.listDirty = true;
      renderLists();
    }
    $('btn-autopick-add-mylist').style.display = 'none';
    showToast(`Домен ${dom} добавлен в list-general-user.txt`);
  });

  // Lists actions
  $('btn-lists-catalog').addEventListener('click', openListCatalogModal);
  $('btn-lists-file-menu').addEventListener('click', () => toggleDropdown('btn-lists-file-menu', 'lists-file-dropdown'));
  document.querySelectorAll('[data-list-file]').forEach((item) => {
    item.addEventListener('click', async () => {
      const action = item.dataset.listFile;
      closeAllDropdowns();
      if (action === 'import-folder') {
        if (api.connected && api.hasCap('post', 'native-command')) {
          try { await api.post('native-command', { command: 'import-list' }); } catch (err) { showToast(err.message); }
        } else {
          showToast('Импорт из другой папки zapret доступен в окне приложения');
        }
        return;
      }
      if (api.connected && api.hasCap('post', 'transfer-list')) {
        try {
          const r = await api.post('transfer-list', { id: state.activeListKey, direction: action });
          const op = r && r.operationId ? await api.pollOperation(r.operationId, action === 'import' ? 'Импорт списка…' : 'Сохранение списка…') : null;
          if (!op || op.state !== 'done') return;
          if (action === 'export') {
            showToast(`Сохранено записей: ${op.count ?? 0}`);
          } else if (Array.isArray(op.entries)) {
            const arr = state.lists[state.activeListKey] || [];
            let added = 0;
            op.entries.forEach((e) => { if (!arr.includes(e)) { arr.push(e); added++; } });
            state.listDirty = added > 0;
            renderLists();
            showToast(`Добавлено записей: ${added}. Нажмите «Сохранить».`);
          }
        } catch (err) {
          showToast(err.message);
        }
        return;
      }
      showToast(action === 'import' ? 'Демо: импорт из файла' : `Список ${state.activeListKey} сохранён`);
    });
  });

  document.querySelectorAll('#lists-view-mode .seg-btn').forEach((b) => {
    b.addEventListener('click', async () => {
      document.querySelectorAll('#lists-view-mode .seg-btn').forEach((x) => x.classList.remove('active'));
      b.classList.add('active');
      if (state.listViewMode === 'text' && b.dataset.mode === 'tags') {
        const text = $('lists-textarea').value;
        if (api.connected && api.hasCap('post', 'parse-list')) {
          try {
            const r = await api.post('parse-list', { id: state.activeListKey, text });
            state.lists[state.activeListKey] = r.entries || [];
            if (Array.isArray(r.invalid) && r.invalid.length) {
              showToast(`Отброшено некорректных строк: ${r.invalid.length}`);
            }
          } catch {}
        } else {
          state.lists[state.activeListKey] = validateListTextLocal(text);
        }
      }
      state.listViewMode = b.dataset.mode;
      renderLists();
    });
  });

  $('lists-textarea').addEventListener('input', (e) => {
    state.listDirty = true;
    validateListTextLocal(e.target.value);
    $('list-dirty-status').textContent = 'есть несохранённые правки';
    $('list-dirty-status').className = 'kv-val warn';
  });

  async function addEntriesToActiveList() {
    const inp = $('input-new-domain');
    const rawText = inp.value.trim();
    if (!rawText) return;
    let entries = [];
    if (api.connected && api.hasCap('post', 'parse-list')) {
      try {
        const r = await api.post('parse-list', { id: state.activeListKey, text: rawText.replace(/[\s,;]+/g, '\n') });
        entries = r.entries || [];
        if (Array.isArray(r.invalid) && r.invalid.length && !entries.length) {
          showToast(`Некорректная запись: ${r.invalid[0]}`);
          return;
        }
      } catch (err) {
        showToast(err.message);
        return;
      }
    } else {
      entries = rawText.split(/[\s,;]+/).map((s) => s.trim().toLowerCase()).filter(Boolean);
    }
    const arr = state.lists[state.activeListKey] || [];
    entries.forEach((d) => { if (!arr.includes(d)) arr.push(d); });
    inp.value = '';
    state.listDirty = true;
    renderLists();
  }
  $('btn-add-domain').addEventListener('click', addEntriesToActiveList);
  $('input-new-domain').addEventListener('keydown', (e) => { if (e.key === 'Enter') addEntriesToActiveList(); });

  document.querySelectorAll('[data-preset]').forEach((b) => {
    b.addEventListener('click', () => {
      const presets = {
        youtube: ['youtube.com', 'youtu.be', 'googlevideo.com'],
        discord: ['discord.com', 'discord.gg', 'gateway.discord.gg'],
        social: ['instagram.com', 'x.com', 'spotify.com']
      };
      const arr = state.lists[state.activeListKey] || [];
      (presets[b.dataset.preset] || []).forEach((d) => { if (!arr.includes(d)) arr.push(d); });
      state.listDirty = true;
      renderLists();
      showToast('Набор доменов добавлен');
    });
  });

  $('btn-lists-save').addEventListener('click', async () => {
    if (state.listViewMode === 'text') {
      const text = $('lists-textarea').value;
      if (api.connected && api.hasCap('post', 'parse-list')) {
        try {
          const parsed = await api.post('parse-list', { id: state.activeListKey, text });
          state.lists[state.activeListKey] = parsed.entries || [];
          if (Array.isArray(parsed.invalid) && parsed.invalid.length) {
            showToast(`Некорректные строки пропущены (${parsed.invalid.length})`);
          }
        } catch (err) {
          showToast(err.message);
          return;
        }
      } else {
        state.lists[state.activeListKey] = validateListTextLocal(text);
      }
    }
    if (api.connected && api.hasCap('post', 'save-list')) {
      try {
        const res = await api.post('save-list', { id: state.activeListKey, entries: state.lists[state.activeListKey] });
        if (Array.isArray(res.entries)) state.lists[state.activeListKey] = res.entries;
        state.listInvalidCount = res.invalidCount || 0;
      } catch (err) {
        showToast(err.message);
        return;
      }
    }
    state.savedListsSnapshot[state.activeListKey] = [...state.lists[state.activeListKey]];
    state.listDirty = false;
    renderLists();
    showToast(`Список ${state.activeListKey} сохранён`);
  });

  $('btn-lists-revert').addEventListener('click', async () => {
    if (api.connected) {
      await loadActiveListFromApi();
    } else {
      state.lists[state.activeListKey] = [...(state.savedListsSnapshot[state.activeListKey] || [])];
      state.listDirty = false;
      renderLists();
    }
    showToast('Несохранённые правки отменены');
  });

  // Profiles actions
  $('btn-profiles-help').addEventListener('click', () => {
    openModal('Как работают профили', [
      el('p', { text: 'winws не умеет фильтровать по процессу, поэтому профиль записывает порты и адреса, куда обращается программа.' }),
      el('p', { text: 'Выберите программу, нажмите «Начать запись», попользуйтесь ей 20–30 секунд и нажмите «Остановить и сохранить».' })
    ], [{ label: 'Понятно', primary: true, onClick: closeModal }]);
  });

  $('btn-refresh-record-apps').addEventListener('click', async () => {
    if (api.connected) await loadRecordAppsFromApi();
    renderProfiles();
    showToast('Список приложений обновлён');
  });

  function startRecordPolling() {
    clearInterval(state.recordingTimer);
    state.recordingTimer = setInterval(async () => {
      if (api.connected && api.hasCap('get', 'profile-record')) {
        try {
          const r = await api.get('profile-record');
          if (typeof r.points === 'number') state.recordingPoints = r.points;
          if (r.error) {
            clearInterval(state.recordingTimer);
            showToast(r.error);
          }
          if (!r.running && !r.hasRecording) {
            clearInterval(state.recordingTimer);
            state.recordingActive = false;
            renderProfiles();
            return;
          }
        } catch {}
      } else {
        state.recordingPoints += 1 + Math.floor(Math.random() * 3);
      }
      $('record-points-val').textContent = String(state.recordingPoints);
    }, 1000);
  }

  $('btn-record-start').addEventListener('click', async () => {
    const appId = $('select-record-app').value;
    if (!appId) { showToast('Выберите программу для записи'); return; }

    if (api.connected && api.hasCap('post', 'start-profile-record')) {
      try {
        const res = await api.post('start-profile-record', { id: appId });
        const op = res && res.operationId ? await api.pollOperation(res.operationId, 'Запуск записи…') : null;
        if (!op || op.state !== 'done') return;
      } catch (err) {
        showToast(err.message);
        return;
      }
    }
    state.recordingActive = true;
    state.recordingPoints = 0;
    renderProfiles();
    startRecordPolling();
    showToast('Запись соединений начата');
  });

  $('btn-record-save').addEventListener('click', async () => {
    const name = $('input-record-profile-name').value.trim();
    if (!name || name.length > 60) {
      showToast('Укажите название нового профиля (до 60 символов)');
      return;
    }
    const minHits = Math.max(1, Math.min(20, parseInt($('input-record-min-hits').value, 10) || 2));

    if (api.connected && api.hasCap('post', 'save-profile-record')) {
      try {
        const saved = await api.post('save-profile-record', { name, minHits });
        clearInterval(state.recordingTimer);
        state.recordingActive = false;
        await loadProfilesFromApi();
        const target = state.profiles.find((p) => p.name === saved.name);
        if (target) Object.assign(target, saved, { detailsLoaded: true });
      } catch (err) {
        showToast(err.message);
        return;
      }
    } else {
      clearInterval(state.recordingTimer);
      state.recordingActive = false;
      state.profiles.push({
        name, active: false, autoStart: false, empty: false, hasApplication: true,
        addresses: ['162.159.130.233'], tcpPorts: [443], udpPorts: [50000], detailsLoaded: true
      });
    }
    state.selectedProfileName = name;
    $('input-record-profile-name').value = '';
    renderProfiles();
    syncAllUI();
    showToast(`Профиль «${name}» сохранён`);
  });

  $('btn-record-cancel').addEventListener('click', async () => {
    clearInterval(state.recordingTimer);
    state.recordingActive = false;
    state.recordingPoints = 0;
    if (api.connected && api.hasCap('post', 'cancel-profile-record')) {
      try { await api.post('cancel-profile-record', {}); } catch {}
    }
    renderProfiles();
    showToast('Запись отменена');
  });

  $('btn-profile-new').addEventListener('click', () => openProfileEditorModal(null));
  $('btn-prof-edit').addEventListener('click', () => {
    const cur = state.profiles.find((p) => p.name === state.selectedProfileName);
    if (cur) openProfileEditorModal(cur);
  });

  $('btn-prof-toggle').addEventListener('click', async () => {
    const cur = state.profiles.find((p) => p.name === state.selectedProfileName);
    if (!cur) return;
    const next = !cur.active;
    if (api.connected && api.hasCap('post', 'set-profile')) {
      try {
        await api.post('set-profile', { name: cur.name, enabled: next });
        await loadProfilesFromApi();
        await refreshStateFromApi();
      } catch (err) {
        showToast(err.message);
        return;
      }
    } else {
      cur.active = next;
    }
    renderProfiles();
    syncAllUI();
    showToast(next ? `Профиль «${cur.name}» включён` : `Профиль «${cur.name}» остановлен`);
  });

  $('chk-prof-autostart').addEventListener('change', async (e) => {
    const cur = state.profiles.find((p) => p.name === state.selectedProfileName);
    if (!cur) return;
    const wanted = e.target.checked;
    if (api.connected && api.hasCap('post', 'save-profile')) {
      try {
        const saved = await api.post('save-profile', { name: cur.name, autoStart: wanted });
        Object.assign(cur, saved, { detailsLoaded: true });
      } catch (err) {
        e.target.checked = cur.autoStart;
        showToast(err.message);
        return;
      }
    } else {
      cur.autoStart = wanted;
    }
    showToast('Автозапуск профиля обновлён');
  });

  $('btn-prof-delete').addEventListener('click', async () => {
    const cur = state.profiles.find((p) => p.name === state.selectedProfileName);
    if (!cur || cur.active) return;
    if (api.connected && api.hasCap('post', 'remove-profile')) {
      try {
        const res = await api.post('remove-profile', { name: cur.name });
        const op = res && res.operationId ? await api.pollOperation(res.operationId, 'Удаление профиля…') : null;
        if (op && op.state === 'done') {
          await loadProfilesFromApi();
          state.selectedProfileName = state.profiles[0] ? state.profiles[0].name : '';
          renderProfiles();
          syncAllUI();
          showToast('Профиль удалён');
        }
      } catch (err) {
        showToast(err.message);
      }
      return;
    }
    openModal('Удалить профиль?', [el('p', { text: `Профиль «${cur.name}» будет удалён без возможности восстановления.` })], [
      { label: 'Отмена', onClick: closeModal },
      {
        label: 'Удалить',
        danger: true,
        onClick: () => {
          state.profiles = state.profiles.filter((p) => p.name !== cur.name);
          state.selectedProfileName = state.profiles[0] ? state.profiles[0].name : '';
          renderProfiles();
          syncAllUI();
          closeModal();
          showToast('Профиль удалён');
        }
      }
    ]);
  });

  // Telegram view actions
  $('btn-tg-page-toggle').addEventListener('click', () => toggleTelegram(!state.tgOn));
  $('btn-tg-notls-restart').addEventListener('click', async () => {
    if (api.connected && api.hasCap('post', 'set-proxy-settings')) {
      try {
        const res = await api.post('set-proxy-settings', { values: { no_secure: true } });
        if (res && res.values) state.proxySettings = res.values;
        await refreshStateFromApi();
      } catch (err) {
        showToast(err.message);
        return;
      }
    } else {
      state.proxySettings.no_secure = true;
      state.tgOn = true;
      state.proxyStuck = false;
    }
    renderProxySettingsForm();
    syncAllUI();
    showToast('Режим «Без TLS» включён, прокси перезапущен');
  });

  $('btn-tg-open-app').addEventListener('click', async () => {
    if (api.connected && api.hasCap('post', 'open-proxy-link')) {
      try { await api.post('open-proxy-link', {}); return; } catch (err) { showToast(err.message); return; }
    }
    showToast('Открытие подключения в Telegram…');
  });

  $('btn-tg-copy-link').addEventListener('click', async () => {
    const safeLink = `tg://socks?server=127.0.0.1&port=${state.proxySettings.port}`;
    await copyToClipboard(safeLink, 'Адрес прокси скопирован (ключ доступа скрыт политикой безопасности API)');
  });

  $('btn-tg-rotate-key').addEventListener('click', async () => {
    if (api.connected && api.hasCap('post', 'rotate-proxy-key')) {
      try { await api.post('rotate-proxy-key', {}); return; } catch (err) { showToast(err.message); return; }
    }
    showToast('Сгенерирован новый ключ прокси Telegram');
  });

  $('tg-chk-user-domain').addEventListener('change', (e) => { $('tg-user-domain').disabled = !e.target.checked; });
  $('tg-chk-worker-domain').addEventListener('change', (e) => { $('tg-worker-domain').disabled = !e.target.checked; });

  $('btn-tg-save-settings').addEventListener('click', async () => {
    const parseDomains = (txt) => String(txt || '').split(/[,\s]+/).map((s) => s.trim().toLowerCase()).filter(Boolean);
    const parseDc = (txt) => String(txt || '').split(/\r?\n/).map((s) => s.trim()).filter(Boolean);

    const values = {
      port: parseInt($('tg-port').value, 10) || 1443,
      buf_kb: parseInt($('tg-buf-kb').value, 10) || 256,
      pool_size: parseInt($('tg-pool-size').value, 10) ?? 4,
      log_max_mb: parseInt($('tg-log-max-mb').value, 10) || 5,
      dc_ip: parseDc($('tg-dc-ip').value),
      cfproxy: $('tg-chk-cf-fallback').checked,
      h2: $('tg-chk-media-h2').checked,
      no_secure: $('tg-chk-no-tls').checked,
      cfproxy_user_domain_enabled: $('tg-chk-user-domain').checked,
      cfproxy_user_domain: parseDomains($('tg-user-domain').value),
      cfproxy_worker_enabled: $('tg-chk-worker-domain').checked,
      cfproxy_worker_domain: parseDomains($('tg-worker-domain').value),
      verbose: $('tg-chk-verbose').checked
    };

    if (api.connected && api.hasCap('post', 'set-proxy-settings')) {
      try {
        const res = await api.post('set-proxy-settings', { values });
        if (res && res.values) state.proxySettings = res.values;
        await refreshStateFromApi();
      } catch (err) {
        showToast(err.message);
        return;
      }
    } else {
      state.proxySettings = values;
    }
    renderProxySettingsForm();
    syncAllUI();
    showToast('Настройки прокси сохранены');
  });

  $('btn-tg-reset-settings').addEventListener('click', () => {
    state.proxySettings = { ...DEFAULT_PROXY_SETTINGS };
    renderProxySettingsForm();
    showToast('Настройки сброшены по умолчанию — нажмите «Сохранить»');
  });

  // Diagnostics actions
  $('btn-diag-run').addEventListener('click', async () => {
    setBusy(true, 'Проверка системы…');
    try {
      if (api.connected && api.hasCap('post', 'run-diagnostics')) {
        await api.post('run-diagnostics', {});
        while (true) {
          await new Promise((r) => setTimeout(r, 500));
          const res = await api.get('diagnostics');
          if (!res.running) {
            state.diagFindings = Array.isArray(res.findings) ? res.findings : [];
            if (res.failed) showToast('Диагностика завершилась с ошибкой');
            break;
          }
        }
      } else {
        await new Promise((r) => setTimeout(r, 380));
        state.diagFindings = state.bypassOn
          ? [{ id: 'srv-ok', severity: 'ok', title: 'Служба zapret — работает' }]
          : [{ id: 'srv-off', severity: 'warning', title: 'Служба zapret не запущена' }, { id: 'bfe-ok', severity: 'ok', title: 'Служба BFE — запущена' }];
      }
    } catch (err) {
      showToast(err.message);
    } finally {
      setBusy(false);
    }
    renderDiagnostics();
    showToast('Проверка системы завершена');
  });

  $('btn-diag-ai').addEventListener('click', openAiDiagnosticsModal);
  $('btn-diag-passed-toggle').addEventListener('click', () => {
    state.diagPassedExpanded = !state.diagPassedExpanded;
    renderDiagnostics();
  });

  document.querySelectorAll('[data-net-action]').forEach((b) => {
    b.addEventListener('click', async () => {
      const action = b.dataset.netAction;
      const host = $('diag-custom-site').value.trim();
      const out = $('diag-net-output');
      out.textContent = 'Проверяю…';
      if (api.connected && api.hasCap('post', 'run-network-diagnostics')) {
        try {
          await api.post('run-network-diagnostics', { action, host });
          while (true) {
            await new Promise((r) => setTimeout(r, 500));
            const res = await api.get('network-diagnostics');
            if (!res.running) {
              out.textContent = res.result || 'Проверка завершена.';
              return;
            }
          }
        } catch (err) {
          out.textContent = `Ошибка: ${err.message}`;
          return;
        }
      }
      await new Promise((r) => setTimeout(r, 320));
      const site = host || 'youtube.com';
      const demo = {
        'flush-dns': '[OK] Кэш DNS Windows успешно очищен.',
        dns: `[OK] ${site}: системный DNS совпадает с DoH.`,
        connection: state.bypassOn ? `[OK] ${site}: TLS 1.3 handshake успешен.` : `[!] ${site}: обрыв на TLS ClientHello.`,
        trace: `Трассировка ${site}:\n1. 192.168.1.1 (1 ms)\n2. isp-gw (8 ms)`,
        mtu: '[OK] Оптимальный размер пакета (MTU): 1500 байт.'
      };
      out.textContent = demo[action] || 'Готово.';
    });
  });

  $('btn-clear-discord-cache').addEventListener('click', async () => {
    const out = $('diag-net-output');
    if (api.connected && api.hasCap('post', 'clear-discord-cache')) {
      try {
        const r = await api.post('clear-discord-cache', {});
        const op = r && r.operationId ? await api.pollOperation(r.operationId, 'Очистка кеша Discord…') : null;
        if (op && op.state === 'done') {
          const parts = [`${op.title || 'Кеш Discord'}: ${op.verdict || ''}`, op.detail, ...(op.lines || [])].filter(Boolean);
          out.textContent = parts.join('\n');
          showToast('Кеш Discord очищен');
        }
      } catch (err) {
        showToast(err.message);
      }
      return;
    }
    out.textContent = '[OK] Кеш Discord очищен (Cache, Code Cache, GPUCache).';
    showToast('Кеш Discord очищен');
  });

  // Updates & Maintenance actions
  $('btn-upd-changelog').addEventListener('click', openWhatsNewModal);

  async function runUpdatesCheck() {
    $('upd-app-avail').textContent = 'проверка…';
    $('upd-avail-ver').textContent = 'проверка…';
    if (api.connected && api.hasCap('post', 'check-updates')) {
      try {
        await api.post('check-updates', {});
        while (true) {
          await new Promise((r) => setTimeout(r, 600));
          const u = await api.get('updates');
          if (!u.checking) {
            applyUpdatesPayload(u);
            break;
          }
        }
        syncAllUI();
        showToast(state.updatesList.length ? `Найдено обновлений: ${state.updatesList.length}` : 'Обновлений не найдено');
      } catch (err) {
        showToast(err.message);
      }
      return;
    }
    setTimeout(() => {
      $('upd-app-avail').textContent = state.appVersion + ' (актуальна)';
      $('upd-app-avail').className = 'kv-val mono ok';
      $('upd-avail-ver').textContent = state.coreTab === 'core' ? '1.10.4' : '1.4.3';
      $('upd-avail-ver').className = 'kv-val mono accent';
      $('btn-upd-install-core').disabled = false;
      $('upd-release-notes').textContent = 'Релиз: улучшена стабильность стратегий и прокси.';
    }, 360);
  }

  $('btn-upd-check-app').addEventListener('click', runUpdatesCheck);
  $('btn-upd-check-core').addEventListener('click', runUpdatesCheck);

  $('btn-upd-restart').addEventListener('click', async () => {
    if (api.connected) {
      try {
        if (state.stagedVersion && api.hasCap('post', 'restart-for-update')) {
          const r = await api.post('restart-for-update', {});
          if (r && r.operationId) await api.pollOperation(r.operationId, 'Перезапуск программы…');
          return;
        }
        if (api.hasCap('post', 'start-update')) {
          $('upd-app-progress-wrap').style.display = 'block';
          const r = await api.post('start-update', { component: 'app' });
          const op = r && r.operationId ? await api.pollOperation(r.operationId, 'Обновление программы…', (o) => {
            if (typeof o.percent === 'number') $('upd-app-progress-fill').style.width = `${o.percent}%`;
          }) : null;
          $('upd-app-progress-wrap').style.display = 'none';
          if (op && op.state === 'done' && op.restartRequired) {
            state.stagedVersion = op.version || 'новая версия';
            syncAllUI();
            showToast('Обновление подготовлено — нажмите «Перезапустить»');
          }
        }
      } catch (err) {
        $('upd-app-progress-wrap').style.display = 'none';
        showToast(err.message);
      }
      return;
    }
    showToast('Обновление программы проверено');
  });

  async function saveUpdatePolicy(nextPolicy) {
    if (api.connected && api.hasCap('post', 'set-update-policy')) {
      try {
        const r = await api.post('set-update-policy', nextPolicy);
        if (r && r.operationId) await api.pollOperation(r.operationId, 'Сохранение политики обновлений…');
        await loadUpdatesAndMaintenance();
      } catch (err) {
        showToast(err.message);
      }
      syncAllUI();
      return;
    }
    state.autoUpdate = nextPolicy.autoUpdate;
    state.testingBuilds = nextPolicy.testingBuilds;
    state.ignoredUpdates = nextPolicy.ignoredUpdates;
    syncAllUI();
    showToast('Политика обновлений сохранена');
  }

  function buildIgnoredList(source, checked) {
    const set = new Set(state.ignoredUpdates);
    if (checked) set.add(source);
    else set.delete(source);
    return Array.from(set);
  }

  $('chk-upd-ignore').addEventListener('change', (e) => {
    saveUpdatePolicy({ autoUpdate: state.autoUpdate, testingBuilds: state.testingBuilds, ignoredUpdates: buildIgnoredList('app', e.target.checked) });
  });
  $('chk-upd-source-ignore').addEventListener('change', (e) => {
    saveUpdatePolicy({ autoUpdate: state.autoUpdate, testingBuilds: state.testingBuilds, ignoredUpdates: buildIgnoredList(state.coreTab, e.target.checked) });
  });
  $('chk-upd-testing').addEventListener('change', (e) => {
    saveUpdatePolicy({ autoUpdate: state.autoUpdate, testingBuilds: e.target.checked, ignoredUpdates: state.ignoredUpdates });
  });
  $('chk-upd-auto').addEventListener('change', (e) => {
    saveUpdatePolicy({ autoUpdate: e.target.checked, testingBuilds: state.testingBuilds, ignoredUpdates: state.ignoredUpdates });
  });

  document.querySelectorAll('#upd-core-seg .seg-btn').forEach((b) => {
    b.addEventListener('click', () => {
      document.querySelectorAll('#upd-core-seg .seg-btn').forEach((x) => x.classList.remove('active'));
      b.classList.add('active');
      state.coreTab = b.dataset.core;
      $('upd-avail-ver').textContent = 'нажмите «Проверить обновления»';
      $('upd-avail-ver').className = 'kv-val muted';
      renderUpdatesView();
    });
  });

  $('btn-upd-install-core').addEventListener('click', async () => {
    if (api.connected && api.hasCap('post', 'start-update')) {
      try {
        $('upd-core-progress-wrap').style.display = 'block';
        const r = await api.post('start-update', { component: state.coreTab });
        const op = r && r.operationId ? await api.pollOperation(r.operationId, 'Установка обновления…', (o) => {
          if (typeof o.percent === 'number') $('upd-core-progress-fill').style.width = `${o.percent}%`;
        }) : null;
        $('upd-core-progress-wrap').style.display = 'none';
        if (op && op.state === 'done') {
          await refreshStateFromApi();
          await loadStrategiesFromApi();
          await loadUpdatesAndMaintenance();
          syncAllUI();
          showToast(`Установлена версия ${op.version || ''}`);
        }
      } catch (err) {
        $('upd-core-progress-wrap').style.display = 'none';
        showToast(err.message);
      }
      return;
    }
    const ver = $('upd-avail-ver').textContent;
    if (state.coreTab === 'core') state.coreVersion = ver;
    else state.proxyVersion = ver;
    syncAllUI();
    showToast(`Установлена версия ${ver}`);
  });

  $('btn-upd-rollback').addEventListener('click', async () => {
    const id = $('select-core-backup').value;
    if (!id) return;
    if (api.connected && api.hasCap('post', 'rollback-core')) {
      try {
        const r = await api.post('rollback-core', { id });
        const op = r && r.operationId ? await api.pollOperation(r.operationId, 'Откат ядра…') : null;
        if (op && op.state === 'done') {
          await refreshStateFromApi();
          await loadStrategiesFromApi();
          await loadUpdatesAndMaintenance();
          syncAllUI();
          showToast(`Выполнен откат к версии ${op.version || id}`);
        }
      } catch (err) {
        showToast(err.message);
      }
      return;
    }
    showToast(`Выполнен откат к ${id}`);
  });

  $('btn-upd-ipset').addEventListener('click', async () => {
    if (api.connected && api.hasCap('post', 'refresh-ipset')) {
      try {
        const r = await api.post('refresh-ipset', {});
        const op = r && r.operationId ? await api.pollOperation(r.operationId, 'Загрузка списка IP…') : null;
        if (op && op.state === 'done') {
          await loadUpdatesAndMaintenance();
          syncAllUI();
          showToast(`Список IP-адресов обновлён (${op.entries ?? ''})`);
        }
      } catch (err) {
        showToast(err.message);
      }
      return;
    }
    state.ipsetInfo = { entries: 34112, updated: new Date().toISOString() };
    renderUpdatesView();
    showToast('Список IP-адресов обновлён');
  });

  $('btn-upd-show-ipset').addEventListener('click', async () => {
    if (api.connected && api.hasCap('post', 'open-native')) {
      try { await api.post('open-native', { section: 'updates' }); } catch {}
    } else {
      showToast('Файл списка IP: core/lists/ipset-all.txt');
    }
  });

  async function toggleHosts(enabled) {
    if (api.connected && api.hasCap('post', 'set-hosts')) {
      try {
        const r = await api.post('set-hosts', { enabled });
        const op = r && r.operationId ? await api.pollOperation(r.operationId, 'Изменение hosts…') : null;
        if (op && op.state === 'done') {
          if (op.hosts) state.hostsStatus = op.hosts;
          else await loadUpdatesAndMaintenance();
          renderUpdatesView();
          showToast(enabled ? 'Секция Flowseal записана в hosts' : 'Секция удалена из hosts');
        }
      } catch (err) {
        showToast(err.message);
      }
      return;
    }
    state.hostsStatus = { readable: true, managed: enabled, managedLines: enabled ? 24 : 0 };
    renderUpdatesView();
    showToast(enabled ? 'Секция Flowseal записана в hosts' : 'Секция удалена из hosts');
  }
  $('btn-hosts-write').addEventListener('click', () => toggleHosts(true));
  $('btn-hosts-remove').addEventListener('click', () => toggleHosts(false));

  // Settings 6-tab TabStrip & all controls
  document.querySelectorAll('#settings-tabs .seg-btn').forEach((b) => {
    b.addEventListener('click', () => {
      document.querySelectorAll('#settings-tabs .seg-btn').forEach((x) => {
        const active = x === b;
        x.classList.toggle('active', active);
        x.setAttribute('aria-selected', String(active));
      });
      document.querySelectorAll('.settings-tab-panel').forEach((p) => {
        p.classList.toggle('active', p.id === `stab-${b.dataset.stab}`);
      });
    });
  });

  $('set-run-mode').addEventListener('change', async (e) => {
    const mode = e.target.value;
    if (api.connected && api.hasCap('post', 'set-run-mode')) {
      try { await api.post('set-run-mode', { mode }); } catch (err) { e.target.value = state.runMode; showToast(err.message); return; }
    }
    state.runMode = mode;
    renderSettingsControls();
    syncAllUI();
    showToast('Режим запуска изменится при следующем включении обхода');
  });

  $('set-win-autostart').addEventListener('change', async (e) => {
    const enabled = e.target.checked;
    if (api.connected && api.hasCap('post', 'set-windows-autostart')) {
      try {
        const r = await api.post('set-windows-autostart', { enabled });
        const op = r && r.operationId ? await api.pollOperation(r.operationId, 'Настройка автозапуска…') : null;
        if (!op || op.state !== 'done') {
          e.target.checked = state.windowsAutostart;
          return;
        }
      } catch (err) {
        e.target.checked = state.windowsAutostart;
        showToast(err.message);
        return;
      }
    }
    state.windowsAutostart = enabled;
    showToast('Автозапуск Windows обновлён');
  });

  ['set-start-bypass', 'set-start-proxy', 'set-start-minimized', 'set-minimize-tray'].forEach((id) => {
    $(id).addEventListener('change', async () => {
      const values = {
        startBypassOnLaunch: $('set-start-bypass').checked,
        startProxyOnLaunch: $('set-start-proxy').checked,
        startMinimized: $('set-start-minimized').checked,
        minimizeToTray: $('set-minimize-tray').checked
      };
      if (api.connected && api.hasCap('post', 'set-app-settings')) {
        try { await api.post('set-app-settings', { values }); } catch (err) { showToast(err.message); return; }
      }
      Object.assign(state, values);
      showToast('Настройки запуска сохранены');
    });
  });

  $('set-color-mode').addEventListener('change', async (e) => {
    const val = e.target.value;
    applyColorMode(val);
    if (api.connected && api.hasCap('post', 'set-appearance')) {
      try { await api.post('set-appearance', { values: { theme: val } }); } catch (err) { showToast(err.message); }
    }
  });

  $('set-tray-style').addEventListener('change', async (e) => {
    const style = e.target.value;
    if (api.connected && api.hasCap('post', 'set-tray-style')) {
      try { await api.post('set-tray-style', { style }); } catch (err) { e.target.value = state.trayStyle; showToast(err.message); return; }
    }
    state.trayStyle = style;
    showToast('Стиль значка в трее обновлён');
  });

  $('set-ui-scale').addEventListener('change', async (e) => {
    const scale = Number(e.target.value);
    if (api.connected && api.hasCap('post', 'set-ui-scale')) {
      try {
        const r = await api.post('set-ui-scale', { scale });
        const op = r && r.operationId ? await api.pollOperation(r.operationId, 'Применение масштаба…') : null;
        if (!op || op.state !== 'done') {
          e.target.value = String(state.uiScale);
          return;
        }
      } catch (err) {
        e.target.value = String(state.uiScale);
        showToast(err.message);
        return;
      }
    }
    state.uiScale = scale;
    document.documentElement.style.setProperty('--ui-scale', scale === 0 ? '1' : String(scale));
    showToast('Масштаб интерфейса применён');
  });

  $('set-card-style').addEventListener('change', async (e) => {
    const cardStyle = e.target.value;
    state.cardStyle = cardStyle;
    document.documentElement.setAttribute('data-card-style', cardStyle);
    if (api.connected && api.hasCap('post', 'set-appearance')) {
      try { await api.post('set-appearance', { values: { cardStyle } }); } catch (err) { showToast(err.message); }
    }
  });

  $('set-font-preset').addEventListener('change', (e) => {
    $('set-font-custom').style.display = e.target.value === 'custom' ? 'block' : 'none';
  });

  $('btn-set-font-apply').addEventListener('click', async () => {
    const preset = $('set-font-preset').value;
    const family = preset === 'custom' ? $('set-font-custom').value.trim() : preset;
    if (preset === 'custom' && !family) { showToast('Введите название шрифта'); return; }
    if (api.connected && api.hasCap('post', 'font-support')) {
      try {
        const sup = await api.post('font-support', { family });
        const note = $('set-font-note');
        if (!sup.found) {
          note.textContent = `Шрифт «${sup.family || family}» не найден в системе.`;
          note.style.color = 'var(--danger)';
          return;
        }
        note.textContent = sup.problem || (sup.cyrillic && sup.latin ? 'Есть и русские, и латинские буквы.' : 'Частичная поддержка алфавитов.');
        note.style.color = sup.usable ? 'var(--ok)' : 'var(--danger)';
        if (family && !sup.usable) return;
        await api.post('set-font', { family });
      } catch (err) {
        showToast(err.message);
        return;
      }
    }
    if (family) document.documentElement.style.setProperty('--font-sans', `'${family}', 'Segoe UI', system-ui, sans-serif`);
    else document.documentElement.style.removeProperty('--font-sans');
    showToast(family ? `Шрифт «${family}» применён` : 'Возвращён системный шрифт');
  });

  const syncAppearanceToggles = async () => {
    state.animations = $('set-chk-animations').checked;
    state.smoothPages = $('set-chk-smooth-pages').checked;
    state.floatingToasts = $('set-chk-floating-toasts').checked;
    document.documentElement.setAttribute('data-animations', state.animations ? 'on' : 'off');
    scheduleDropletLoop();
    document.documentElement.setAttribute('data-smooth-pages', state.smoothPages ? 'on' : 'off');
    document.documentElement.setAttribute('data-floating-toasts', state.floatingToasts ? 'on' : 'off');
    if (api.connected && api.hasCap('post', 'set-appearance')) {
      try {
        await api.post('set-appearance', {
          values: { animations: state.animations, smoothPages: state.smoothPages, floatingToasts: state.floatingToasts }
        });
      } catch (err) { showToast(err.message); }
    }
  };
  ['set-chk-animations', 'set-chk-smooth-pages', 'set-chk-floating-toasts'].forEach((id) => $(id).addEventListener('change', syncAppearanceToggles));

  $('btn-open-shells').addEventListener('click', () => openHostItem('shells'));

  $('set-watch-enabled').addEventListener('change', (e) => {
    $('set-watch-interval').disabled = !e.target.checked;
    $('set-watch-autoswitch').disabled = !e.target.checked;
  });

  $('btn-save-checks').addEventListener('click', async () => {
    const values = {
      watchEnabled: $('set-watch-enabled').checked,
      watchIntervalMinutes: Math.max(1, Math.min(240, parseInt($('set-watch-interval').value, 10) || 15)),
      watchAutoswitch: $('set-watch-autoswitch').checked,
      probeTimeout: Math.max(2, Math.min(30, parseInt($('set-probe-timeout').value, 10) || 6)),
      probeParallel: Math.max(1, Math.min(32, parseInt($('set-probe-parallel').value, 10) || 8))
    };
    if (api.connected && api.hasCap('post', 'set-app-settings')) {
      try { await api.post('set-app-settings', { values }); } catch (err) { showToast(err.message); return; }
    }
    Object.assign(state, values);
    showToast('Параметры проверок сохранены');
  });

  async function saveGameFilterSettings() {
    const payload = {
      mode: $('set-game-filter').value,
      tcpRange: $('set-game-tcp').value.trim(),
      udpRange: $('set-game-udp').value.trim()
    };
    if (api.connected && api.hasCap('post', 'set-game-filter')) {
      try {
        const res = await api.post('set-game-filter', payload);
        state.gameFilter = res;
        $('set-game-tcp').value = res.tcpRange;
        $('set-game-udp').value = res.udpRange;
      } catch (err) {
        $('set-game-filter').value = state.gameFilter.mode;
        showToast(err.message);
        return;
      }
    } else {
      state.gameFilter = payload;
    }
    showToast('Игровой фильтр сохранён. Перезапустите обход для применения.');
  }
  $('set-game-filter').addEventListener('change', saveGameFilterSettings);
  $('btn-save-game-ranges').addEventListener('click', saveGameFilterSettings);

  $('set-ipset-mode').addEventListener('change', async (e) => {
    const mode = e.target.value;
    if (api.connected && api.hasCap('post', 'set-ipset-mode')) {
      try { await api.post('set-ipset-mode', { mode }); } catch (err) { e.target.value = state.ipsetMode; showToast(err.message); return; }
    }
    state.ipsetMode = mode;
    const hints = {
      any: 'Обход применяется ко всему трафику на портах стратегии.',
      loaded: 'Обход применяется к адресам из загруженного списка ipset-all.txt.',
      none: 'Фильтрация по IP-наборам отключена (работают только списки доменов).'
    };
    $('set-ipset-hint').textContent = hints[mode] || '';
    syncAllUI();
    showToast('Режим IP-набора обновлён');
  });

  $('btn-replace-fake').addEventListener('click', async () => {
    const slot = $('set-fake-slot').value;
    const source = $('set-fake-source').value;
    if (!slot || !source) return;
    if (api.connected && api.hasCap('post', 'set-fake-packet')) {
      try {
        const res = await api.post('set-fake-packet', { slot, source });
        if (Array.isArray(res.slots)) state.fakeSlots = res.slots;
        if (Array.isArray(res.sources)) state.fakeSources = res.sources;
        renderSettingsControls();
      } catch (err) {
        showToast(err.message);
        return;
      }
    }
    showToast(`Активный фейк заменён на ${source}`);
  });

  $('btn-open-install-dir').addEventListener('click', async () => {
    if (api.connected && api.hasCap('post', 'open-native')) {
      try { await api.post('open-native', { section: 'settings' }); } catch {}
    } else {
      showToast('Папка установки: C:\\ZapretXmel');
    }
  });

  $('btn-relocate-install').addEventListener('click', async () => {
    if (api.connected && api.hasCap('post', 'relocate-installation')) {
      try {
        const r = await api.post('relocate-installation', {});
        if (r && r.operationId) await api.pollOperation(r.operationId, 'Перенос установки…');
      } catch (err) { showToast(err.message); }
      return;
    }
    showToast('Выбор новой папки установки доступен в окне приложения');
  });

  async function toggleShortcutSetting(kind, enabled, checkbox) {
    if (api.connected && api.hasCap('post', 'set-shortcut')) {
      try {
        const r = await api.post('set-shortcut', { kind, enabled });
        state.shortcuts[kind] = Boolean(r.enabled);
        checkbox.checked = state.shortcuts[kind];
      } catch (err) {
        checkbox.checked = state.shortcuts[kind];
        showToast(err.message);
        return;
      }
    } else {
      state.shortcuts[kind] = enabled;
    }
    showToast(enabled ? 'Ярлык создан' : 'Ярлык удалён');
  }
  $('set-shortcut-desktop').addEventListener('change', (e) => toggleShortcutSetting('desktop', e.target.checked, e.target));
  $('set-shortcut-start').addEventListener('change', (e) => toggleShortcutSetting('start_menu', e.target.checked, e.target));

  $('btn-show-welcome').addEventListener('click', openWelcomeModal);

  $('btn-backup-export').addEventListener('click', async () => {
    if (api.connected && api.hasCap('post', 'transfer-backup')) {
      try {
        const r = await api.post('transfer-backup', { direction: 'export' });
        const op = r && r.operationId ? await api.pollOperation(r.operationId, 'Выгрузка настроек…') : null;
        if (op && op.state === 'done') showToast(`Настройки выгружены (файлов: ${op.fileCount ?? 0})`);
      } catch (err) { showToast(err.message); }
      return;
    }
    showToast('Демо: настройки выгружены');
  });

  $('btn-backup-import').addEventListener('click', async () => {
    if (api.connected && api.hasCap('post', 'transfer-backup')) {
      try {
        const r = await api.post('transfer-backup', { direction: 'import' });
        const op = r && r.operationId ? await api.pollOperation(r.operationId, 'Загрузка настроек…') : null;
        if (op && op.state === 'done') {
          await hydrateAllFromApi();
          showToast(`Загружено файлов: ${op.fileCount ?? 0}${op.skippedCount ? ', пропущено: ' + op.skippedCount : ''}`);
        }
      } catch (err) { showToast(err.message); }
      return;
    }
    showToast('Демо: загрузка настроек из архива');
  });

  document.querySelectorAll('[data-remove-comp]').forEach((b) => {
    b.addEventListener('click', async () => {
      const comp = b.dataset.removeComp;
      if (api.connected && api.hasCap('post', 'remove-component')) {
        try {
          const r = await api.post('remove-component', { component: comp });
          const op = r && r.operationId ? await api.pollOperation(r.operationId, 'Удаление компонента…') : null;
          if (op && op.state === 'done') {
            await hydrateAllFromApi();
            showToast('Компонент удалён');
          }
        } catch (err) { showToast(err.message); }
        return;
      }
      openModal('Удаление компонента', [
        el('p', { text: 'Это действие остановит связанные службы и удалит файлы компонента. Продолжить?' })
      ], [
        { label: 'Отмена', onClick: closeModal },
        {
          label: 'Удалить',
          danger: true,
          onClick: () => {
            if (comp === 'proxy') { state.tgInstalled = false; state.tgOn = false; }
            if (comp === 'core' || comp === 'all') { state.bypassOn = false; state.corePresent = false; }
            syncAllUI();
            closeModal();
            showToast('Компонент удалён');
          }
        }
      ]);
    });
  });

  $('btn-reset-settings').addEventListener('click', async () => {
    setTheme('emerald');
    applyColorMode('dark');
    state.cardStyle = 'raised';
    document.documentElement.setAttribute('data-card-style', 'raised');
    document.documentElement.style.setProperty('--ui-scale', '1');
    if (api.connected && api.hasCap('post', 'set-appearance')) {
      try {
        await api.post('set-appearance', { values: { theme: 'dark', cardStyle: 'raised', animations: true, smoothPages: true, floatingToasts: true } });
      } catch {}
    }
    renderSettingsControls();
    showToast('Оформление сброшено по умолчанию');
  });

  // Support actions
  document.querySelectorAll('.faq-q').forEach((q) => {
    q.addEventListener('click', () => q.parentElement.classList.toggle('open'));
  });
  document.querySelectorAll('[data-copy-wallet]').forEach((btn) => {
    btn.addEventListener('click', () => copyToClipboard(btn.dataset.copyWallet, 'Адрес кошелька скопирован'));
  });
  $('btn-support-copy-thanks').addEventListener('click', () => copyToClipboard(EXTERNAL_URLS.github, 'Ссылка на проект скопирована'));
  $('btn-report-bug').addEventListener('click', openSupportReportModal);
  $('btn-support-forum').addEventListener('click', () => openExternalLinkInfo('forum', 'Форум в Telegram'));
  $('btn-support-star').addEventListener('click', () => openExternalLinkInfo('github', 'Поставить звезду на GitHub'));
  $('btn-support-share').addEventListener('click', () => copyToClipboard(EXTERNAL_URLS.github, 'Ссылка для друзей скопирована'));

  // Logs actions
  async function fetchLogsFromApi(source) {
    if (!api.connected || !api.hasCap('post', 'read-logs')) { renderLogs(); return; }
    try {
      const r = await api.post('read-logs', { source, limit: 500 });
      if (r && Array.isArray(r.lines)) state.logsBySource[source] = r.lines;
    } catch {}
    renderLogs();
  }

  document.querySelectorAll('#log-source-seg .seg-btn').forEach((b) => {
    b.addEventListener('click', () => {
      document.querySelectorAll('#log-source-seg .seg-btn').forEach((x) => x.classList.remove('active'));
      b.classList.add('active');
      state.activeLogSource = b.dataset.logSrc;
      fetchLogsFromApi(state.activeLogSource);
    });
  });

  $('log-search').addEventListener('input', (e) => { state.logSearch = e.target.value; renderLogs(); });
  $('btn-log-search-clear').addEventListener('click', () => { state.logSearch = ''; $('log-search').value = ''; renderLogs(); });
  $('btn-logs-copy').addEventListener('click', () => copyToClipboard($('live-log-box').textContent, 'Логи скопированы'));
  $('btn-logs-clear').addEventListener('click', () => { state.logsBySource[state.activeLogSource] = []; renderLogs(); showToast('Логи очищены на экране'); });
  $('btn-logs-folder').addEventListener('click', () => openHostItem('logs-folder'));

  /* =========================================================================
     11. BOOTSTRAP & LIVE API HYDRATION
  ========================================================================= */
  function applyUpdatesPayload(u) {
    if (!u) return;
    state.stagedVersion = u.stagedVersion || '';
    state.updatesList = Array.isArray(u.updates) ? u.updates : [];
    const activeUpdates = state.updatesList.filter((item) => !state.ignoredUpdates.includes(item.source));
    state.updateAvailable = Boolean(activeUpdates.length || state.stagedVersion);
    if (state.stagedVersion) {
      state.updateBannerText = `Подготовлена версия ${state.stagedVersion} — нажмите «Перейти к обновлениям» для перезапуска.`;
    } else if (activeUpdates.length) {
      state.updateBannerText = `Доступны обновления: ${activeUpdates.map((x) => `${x.component} (${x.latest})`).join(', ')}`;
    }
  }

  async function refreshStateFromApi() {
    if (!api.connected) return;
    try {
      const st = await api.get('state');
      if (typeof st.core === 'boolean') state.corePresent = st.core;
      if (typeof st.bypass === 'boolean') state.bypassOn = st.bypass;
      if (typeof st.paused === 'boolean') state.bypassPausedByVpn = st.paused;
      if (typeof st.strategyCount === 'number') state.strategyCount = st.strategyCount;
      if (typeof st.strategy === 'string') state.selectedStrategy = st.strategy;
      if (typeof st.activeStrategy === 'string') state.activeStrategy = st.activeStrategy;
      if (typeof st.proxyInstalled === 'boolean') state.tgInstalled = st.proxyInstalled;
      if (typeof st.proxy === 'boolean') state.tgOn = st.proxy;
      if (typeof st.proxyConnected === 'boolean') state.proxyConnected = st.proxyConnected;
      if (typeof st.externalInstall === 'boolean') state.externalInstall = st.externalInstall;
      if (typeof st.busy === 'boolean') setBusy(st.busy, st.busy ? 'Приложение занято…' : '');
    } catch {}

    if (api.hasCap('get', 'overview')) {
      try {
        const ov = await api.get('overview');
        if (typeof ov.coreVersion === 'string') state.coreVersion = ov.coreVersion;
        if (typeof ov.networkQuality === 'string') state.networkQuality = ov.networkQuality;
        if (typeof ov.networkLabel === 'string') state.networkLabel = ov.networkLabel;
        if (typeof ov.runMode === 'string') state.runMode = ov.runMode;
        if (typeof ov.serviceState === 'string') state.serviceState = ov.serviceState;
        if (typeof ov.winwsCount === 'number') state.winwsCount = ov.winwsCount;
        if (typeof ov.proxyVersion === 'string') state.proxyVersion = ov.proxyVersion;
        if (typeof ov.proxyStuck === 'boolean') state.proxyStuck = ov.proxyStuck;
        if (Array.isArray(ov.activeProfiles)) {
          state.profiles.forEach((p) => { p.active = ov.activeProfiles.includes(p.name); });
        }
      } catch {}
    }
    if (api.hasCap('get', 'ai-dns')) {
      try {
        const ad = await api.get('ai-dns');
        state.aiDns.readable = Boolean(ad.readable);
        state.aiDns.enabled = Boolean(ad.enabled);
      } catch {}
    }
    if (api.hasCap('get', 'youtube-ws')) {
      try {
        const yw = await api.get('youtube-ws');
        state.youtubeWs.mode = yw.mode || '';
        state.youtubeWs.modes = Array.isArray(yw.modes) ? yw.modes : [];
      } catch {}
    }
  }

  async function toggleAiDns() {
    if (!state.aiDns.readable) {
      showToast('hosts недоступен — запустите приложение от имени администратора');
      return;
    }
    const wanted = !state.aiDns.enabled;
    if (api.connected && api.hasCap('post', 'set-ai-dns')) {
      setBusy(true, wanted ? 'Включение AI DNS…' : 'Отключение AI DNS…');
      try {
        const res = await api.post('set-ai-dns', { enabled: wanted });
        if (res && res.operationId) {
          const op = await api.pollOperation(res.operationId, 'AI DNS…');
          if (op && op.state === 'done') {
            if (typeof op.enabled === 'boolean') state.aiDns.enabled = op.enabled;
            if (typeof op.entries === 'number') state.aiDns.entries = op.entries;
            if (Array.isArray(op.reached)) state.aiDns.reached = op.reached;
            showToast(state.aiDns.enabled ? 'AI DNS включён' : 'AI DNS отключён');
          } else if (op && op.state === 'cancelled') {
            showToast('Изменение AI DNS отменено');
          }
        }
      } catch (err) {
        showToast(err.message);
      } finally {
        setBusy(false);
        await refreshStateFromApi();
        syncAllUI();
      }
      return;
    }
    state.aiDns.enabled = wanted;
    state.aiDns.entries = wanted ? 18 : 0;
    state.aiDns.reached = wanted ? ['chatgpt.com', 'claude.ai', 'gemini.google.com'] : [];
    syncAllUI();
    showToast(wanted ? 'AI DNS включён (демо)' : 'AI DNS отключён (демо)');
  }

  async function setYoutubeWsMode(mode) {
    if (mode === state.youtubeWs.mode) return;
    if (api.connected && api.hasCap('post', 'set-youtube-ws')) {
      setBusy(true, 'Смена режима YouTube WS…');
      try {
        const res = await api.post('set-youtube-ws', { mode });
        state.youtubeWs.mode = res.mode || mode;
        if (Array.isArray(res.modes)) state.youtubeWs.modes = res.modes;
        showToast(state.bypassOn ? `YouTube WS: ${state.youtubeWs.mode}. Перезапустите обход для применения` : `YouTube WS: ${state.youtubeWs.mode}`);
      } catch (err) {
        showToast(err.message);
      } finally {
        setBusy(false);
        syncAllUI();
      }
      return;
    }
    state.youtubeWs.mode = mode;
    syncAllUI();
    showToast(state.bypassOn ? `YouTube WS: ${mode}. Перезапустите обход для применения` : `YouTube WS: ${mode}`);
  }

  async function loadGamingPresetsFromApi() {
    if (!api.connected || !api.hasCap('get', 'gaming-profiles')) return;
    try {
      const res = await api.get('gaming-profiles');
      if (Array.isArray(res.presets)) state.gamingPresets = res.presets;
    } catch {}
  }

  async function addGamingPreset(presetName) {
    if (api.connected && api.hasCap('post', 'add-gaming-profile')) {
      setBusy(true, `Добавление профиля «${presetName}»…`);
      try {
        const res = await api.post('add-gaming-profile', { name: presetName });
        await loadProfilesFromApi();
        state.selectedProfileName = (res && res.name) || presetName;
        renderProfiles();
        showToast(`Профиль «${state.selectedProfileName}» добавлен (включается отдельно)`);
      } catch (err) {
        showToast(err.message);
      } finally {
        setBusy(false);
      }
      return;
    }
    if (!state.profiles.some((p) => p.name === presetName)) {
      state.profiles.unshift({ name: presetName, active: false, summary: 'Готовый игровой профиль' });
    }
    state.selectedProfileName = presetName;
    renderProfiles();
    showToast(`Профиль «${presetName}» добавлен (включается отдельно)`);
  }

  async function loadStrategiesFromApi() {
    if (!api.connected || !api.hasCap('get', 'strategies')) return;
    try {
      const res = await api.get('strategies');
      if (Array.isArray(res.strategies)) {
        state.strategies = res.strategies.map((name) => {
          const prev = state.strategies.find((x) => x.name === name);
          return prev || { name, checkStatus: 'unknown', stability: '', serviceRates: [], failureWindow: '', sections: [] };
        });
        if (!state.inspectedStrategy || !state.strategies.some((s) => s.name === state.inspectedStrategy)) {
          state.inspectedStrategy = state.selectedStrategy || (state.strategies[0] ? state.strategies[0].name : '');
        }
        if (state.inspectedStrategy) await loadStrategyDetails(state.inspectedStrategy);
      }
    } catch {}
  }

  async function loadActiveListFromApi() {
    if (!api.connected || !api.hasCap('post', 'read-list') || !state.activeListKey) return;
    try {
      const res = await api.post('read-list', { id: state.activeListKey });
      state.lists[state.activeListKey] = Array.isArray(res.entries) ? res.entries : [];
      state.savedListsSnapshot[state.activeListKey] = [...state.lists[state.activeListKey]];
      state.listInvalidCount = res.invalidCount || 0;
      state.listDirty = false;
    } catch {}
    renderLists();
  }

  async function loadProfilesFromApi() {
    if (!api.connected || !api.hasCap('get', 'profiles')) return;
    try {
      const res = await api.get('profiles');
      if (Array.isArray(res.profiles)) {
        state.profiles = res.profiles.map((p) => {
          const prev = state.profiles.find((x) => x.name === p.name);
          return prev ? { ...prev, ...p } : p;
        });
        if (!state.selectedProfileName || !state.profiles.some((p) => p.name === state.selectedProfileName)) {
          state.selectedProfileName = state.profiles[0] ? state.profiles[0].name : '';
        }
        if (state.selectedProfileName) await loadProfileDetailsFromApi(state.selectedProfileName);
      }
    } catch {}
    renderProfiles();
  }

  async function loadProfileDetailsFromApi(name) {
    if (!name || !api.connected || !api.hasCap('post', 'read-profile')) return;
    try {
      const d = await api.post('read-profile', { name });
      const target = state.profiles.find((p) => p.name === name);
      if (target && d) Object.assign(target, d, { detailsLoaded: true });
    } catch {}
  }

  async function loadRecordAppsFromApi() {
    if (!api.connected || !api.hasCap('get', 'record-apps')) return;
    try {
      const r = await api.get('record-apps');
      if (Array.isArray(r.apps)) state.recordApps = r.apps;
    } catch {}
  }

  async function loadVpnTargetsFromApi() {
    if (!api.connected || !api.hasCap('get', 'vpn-targets')) return;
    try {
      const vt = await api.get('vpn-targets');
      if (Array.isArray(vt.adapters)) state.vpnAdapters = vt.adapters;
      if (typeof vt.current === 'string') state.vpnCurrent = vt.current;
      populateVpnSelect();
    } catch {}
  }

  async function loadUpdatesAndMaintenance() {
    if (!api.connected) return;
    if (api.hasCap('get', 'maintenance')) {
      try {
        const m = await api.get('maintenance');
        state.autoUpdate = Boolean(m.autoUpdate);
        state.testingBuilds = Boolean(m.testingBuilds);
        state.ignoredUpdates = Array.isArray(m.ignoredUpdates) ? m.ignoredUpdates : [];
        state.coreBackups = Array.isArray(m.coreBackups) ? m.coreBackups : [];
        state.hostsStatus = m.hosts || state.hostsStatus;
        state.ipsetInfo = m.ipset || state.ipsetInfo;
      } catch {}
    }
    if (api.hasCap('get', 'updates')) {
      try {
        const u = await api.get('updates');
        applyUpdatesPayload(u);
      } catch {}
    }
    renderUpdatesView();
  }

  async function hydrateAllFromApi() {
    await refreshStateFromApi();
    await loadStrategiesFromApi();
    if (api.hasCap('get', 'list-types')) {
      try {
        const lt = await api.get('list-types');
        if (Array.isArray(lt.lists) && lt.lists.length) {
          state.listTypes = lt.lists;
          if (!state.listTypes.some((x) => x.id === state.activeListKey)) {
            state.activeListKey = state.listTypes[0].id;
          }
        }
      } catch {}
    }
    await loadActiveListFromApi();
    await loadVpnTargetsFromApi();
    if (api.hasCap('get', 'proxy-settings')) {
      try {
        const ps = await api.get('proxy-settings');
        if (ps && ps.values) state.proxySettings = { ...state.proxySettings, ...ps.values };
      } catch {}
    }
    await loadProfilesFromApi();
    await loadRecordAppsFromApi();
    await loadProfilesFromApi();
    await loadGamingPresetsFromApi();
    if (api.hasCap('get', 'appearance')) {
      try {
        const ap = await api.get('appearance');
        if (ap.theme) applyColorMode(ap.theme);
        if (ap.cardStyle) {
          state.cardStyle = ap.cardStyle;
          document.documentElement.setAttribute('data-card-style', ap.cardStyle);
        }
        if (typeof ap.animations === 'boolean') {
          state.animations = ap.animations;
          document.documentElement.setAttribute('data-animations', ap.animations ? 'on' : 'off');
        }
        if (typeof ap.smoothPages === 'boolean') {
          state.smoothPages = ap.smoothPages;
          document.documentElement.setAttribute('data-smooth-pages', ap.smoothPages ? 'on' : 'off');
        }
        if (typeof ap.floatingToasts === 'boolean') {
          state.floatingToasts = ap.floatingToasts;
          document.documentElement.setAttribute('data-floating-toasts', ap.floatingToasts ? 'on' : 'off');
        }
      } catch {}
    }
    if (api.hasCap('get', 'app-settings')) {
      try {
        const as = await api.get('app-settings');
        Object.assign(state, as);
      } catch {}
    }
    if (api.hasCap('get', 'system-settings')) {
      try {
        const ss = await api.get('system-settings');
        if (ss.runMode) state.runMode = ss.runMode;
        if (typeof ss.windowsAutostart === 'boolean') state.windowsAutostart = ss.windowsAutostart;
        if (ss.trayStyle) state.trayStyle = ss.trayStyle;
        if (typeof ss.scale === 'number') state.uiScale = ss.scale;
        if (ss.shortcuts) state.shortcuts = ss.shortcuts;
        if (ss.gameFilter) state.gameFilter = ss.gameFilter;
        if (ss.ipsetMode) state.ipsetMode = ss.ipsetMode;
      } catch {}
    }
    if (api.hasCap('get', 'fake-packets')) {
      try {
        const fp = await api.get('fake-packets');
        if (Array.isArray(fp.sources)) state.fakeSources = fp.sources;
        if (Array.isArray(fp.slots)) state.fakeSlots = fp.slots;
      } catch {}
    }
    await loadUpdatesAndMaintenance();
  }

  async function bootstrap() {
    api.initAuth();
    if (api.token) {
      try {
        const caps = await api.get('capabilities');
        api.connected = true;
        document.body.classList.add('api-connected');
        if (caps.appVersion) state.appVersion = caps.appVersion;
        (caps.get || []).forEach((r) => api.capabilities.get.add(r));
        (caps.post || []).forEach((r) => api.capabilities.post.add(r));
        (caps.nativeSections || []).forEach((r) => api.capabilities.nativeSections.add(r));
        (caps.nativeCommands || []).forEach((r) => api.capabilities.nativeCommands.add(r));
        (caps.extensions || []).forEach((r) => api.capabilities.extensions.add(r));
        await hydrateAllFromApi();
      } catch {
        api.connected = false;
        document.body.classList.remove('api-connected');
      }
    }

    populateStrategySelect();
    populateVpnSelect();
    renderAutopick();
    renderLists();
    renderProfiles();
    renderProxySettingsForm();
    renderDiagnostics();
    renderSettingsControls();
    renderLogs();
    syncAllUI();
    enhanceAllSelects(document);
    setTheme(state.theme);

    if (api.connected) {
      setInterval(async () => {
        if (!api.connected || state.busy || document.hidden) return;
        await refreshStateFromApi();
        syncAllUI();
      }, 3500);
    }

    resizeDropletCanvas();
    dropPhysics.sep = getRestSep();
    dropPhysics.targetSep = dropPhysics.sep;
    scheduleDropletLoop();
  }

  bootstrap();
})();
