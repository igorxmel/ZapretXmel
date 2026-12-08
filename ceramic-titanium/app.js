(() => {
  'use strict';

  /* =========================================================================
     1. SAFE DOM & FORMATTING HELPERS
     ========================================================================= */
  const $ = (id) => document.getElementById(id);

  function el(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(props)) {
      if (v === undefined || v === null) continue;
      if (k === 'className') node.className = v;
      else if (k === 'text') node.textContent = String(v);
      else if (k === 'hidden') node.hidden = Boolean(v);
      else if (k === 'dataset' && typeof v === 'object') {
        for (const [dk, dv] of Object.entries(v)) node.dataset[dk] = String(dv);
      } else if (k.startsWith('on') && typeof v === 'function') {
        node.addEventListener(k.slice(2).toLowerCase(), v);
      } else if (k in node && typeof v === 'boolean') {
        node[k] = v;
      } else {
        node.setAttribute(k, String(v));
      }
    }
    for (const child of children.flat()) {
      if (child === undefined || child === null || child === false) continue;
      node.appendChild(
        typeof child === 'string' || typeof child === 'number'
          ? document.createTextNode(String(child))
          : child
      );
    }
    return node;
  }

  function clearEl(node) {
    if (!node) return;
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function svgIcon(pathsMarkup, viewBox = '0 0 24 24') {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', viewBox);
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '1.7');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    // Only static internal SVG path descriptors are passed here
    const parser = new DOMParser();
    const doc = parser.parseFromString(`<svg xmlns="${ns}">${pathsMarkup}</svg>`, 'image/svg+xml');
    Array.from(doc.documentElement.childNodes).forEach((n) => {
      svg.appendChild(document.importNode(n, true));
    });
    return svg;
  }

  function nowTime() {
    return new Date().toTimeString().slice(0, 8);
  }

  function formatClock(sec) {
    const s = Math.max(0, Math.floor(sec));
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
  }

  async function copyToClipboard(text, msg) {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(String(text));
        if (msg) showToast(msg);
        return true;
      }
    } catch { /* fallback below */ }
    const ta = document.createElement('textarea');
    ta.value = String(text);
    ta.setAttribute('readonly', '');
    ta.className = 'sr-copy-ta';
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand('copy');
      if (msg) showToast(msg);
      return true;
    } catch {
      showToast('Не удалось скопировать в буфер обмена');
      return false;
    } finally {
      ta.remove();
    }
  }

  function parsePortsInput(text) {
    const out = new Set();
    const chunks = String(text || '').replace(/[\r\n,;]+/g, ' ').trim().split(/\s+/).filter(Boolean);
    for (const part of chunks) {
      const dash = part.indexOf('-', 1);
      if (dash > 0) {
        const a = parseInt(part.slice(0, dash), 10);
        const b = parseInt(part.slice(dash + 1), 10);
        if (!Number.isInteger(a) || !Number.isInteger(b) || a < 1 || b > 65535 || a > b || b - a > 4000) {
          throw new Error(`Некорректный диапазон портов: ${part}`);
        }
        for (let p = a; p <= b; p++) out.add(p);
      } else {
        const p = parseInt(part, 10);
        if (!Number.isInteger(p) || p < 1 || p > 65535 || String(p) !== part) {
          throw new Error(`Некорректный порт: ${part}`);
        }
        out.add(p);
      }
    }
    return Array.from(out).sort((x, y) => x - y);
  }

  function formatPortsCompact(ports) {
    if (!Array.isArray(ports) || !ports.length) return '';
    const sorted = [...new Set(ports)].filter((n) => Number.isInteger(n)).sort((a, b) => a - b);
    if (!sorted.length) return '';
    const res = [];
    let start = sorted[0];
    let prev = sorted[0];
    for (let i = 1; i < sorted.length; i++) {
      if (sorted[i] === prev + 1) { prev = sorted[i]; continue; }
      res.push(start === prev ? String(start) : `${start}-${prev}`);
      start = prev = sorted[i];
    }
    res.push(start === prev ? String(start) : `${start}-${prev}`);
    return res.join(', ');
  }

  /* =========================================================================
     2. UI API v1 CLIENT (Bearer Auth + Capabilities + Operation Polling)
     ========================================================================= */
  const api = {
    token: null,
    connected: false,
    capabilities: {
      api: 1,
      appVersion: '1.1.2',
      get: new Set(),
      post: new Set(),
      nativeSections: new Set(),
      nativeCommands: new Set(),
      extensions: new Set(),
    },

    initAuth() {
      const rawHash = window.location.hash ? window.location.hash.slice(1).trim() : '';
      if (rawHash) {
        try { sessionStorage.setItem('zx-session', rawHash); } catch { /* ignore */ }
        try { history.replaceState(null, '', window.location.pathname + window.location.search); } catch { /* ignore */ }
        this.token = rawHash;
      } else {
        try { this.token = sessionStorage.getItem('zx-session') || null; } catch { this.token = null; }
      }
    },

    hasGet(route) {
      return this.connected && this.capabilities.get.has(route);
    },

    hasPost(route) {
      return this.connected && this.capabilities.post.has(route);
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
      const raw = await res.text();
      let data = {};
      try { data = raw ? JSON.parse(raw) : {}; } catch { data = { raw }; }

      if (res.status === 401 || res.status === 410) {
        this.connected = false;
        document.body.classList.remove('api-connected');
        const msg = data.error || 'Сеанс оболочки завершён.';
        showToast(msg);
        const err = new Error(msg);
        err.status = res.status;
        throw err;
      }
      if (res.status === 409) {
        const msg = data.error || 'Приложение занято другой операцией.';
        showToast(msg);
        const err = new Error(msg);
        err.status = 409;
        throw err;
      }
      if (!res.ok) {
        const msg = data.error || `Ошибка HTTP ${res.status}`;
        const err = new Error(msg);
        err.status = res.status;
        throw err;
      }
      return data;
    },

    get(route) { return this.request('GET', route); },
    post(route, payload = {}) { return this.request('POST', route, payload); },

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
    },

    async delegateNative(commandOrSection, isSection = false) {
      if (!this.connected) return false;
      if (isSection && this.hasPost('open-native')) {
        await this.post('open-native', { section: commandOrSection });
        return true;
      }
      if (!isSection && this.hasPost('native-command') && this.capabilities.nativeCommands.has(commandOrSection)) {
        await this.post('native-command', { command: commandOrSection });
        return true;
      }
      if (this.hasPost('open-native')) {
        await this.post('open-native', { section: 'dashboard' });
        return true;
      }
      return false;
    },
  };

  /* =========================================================================
     3. CONSTANTS, STATIC CATALOG DATA & DEMO FIXTURES
     ========================================================================= */
  const REPO_URL = 'https://github.com/igorxmel/ZapretXmel';
  const ISSUES_URL = `${REPO_URL}/issues/new?template=bug.yml`;
  const FORUM_URL = 'https://t.me/XmelNet';

  const NAV_ITEMS = [
    { id: 'dashboard', label: 'Обзор', railLabel: 'Обзор', icon: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>' },
    { id: 'strategies', label: 'Стратегии', railLabel: 'Стратегии', icon: '<path d="M4 6h16M4 12h10M4 18h14"/><circle cx="18" cy="12" r="2"/>' },
    { id: 'autopick', label: 'Подбор', railLabel: 'Подбор стратегии', icon: '<circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/><path d="M11 8v6M8 11h6"/>' },
    { id: 'lists', label: 'Списки', railLabel: 'Списки', icon: '<path d="M9 6h11M9 12h11M9 18h11"/><circle cx="5" cy="6" r="1" fill="currentColor"/><circle cx="5" cy="12" r="1" fill="currentColor"/><circle cx="5" cy="18" r="1" fill="currentColor"/>' },
    { id: 'profiles', label: 'Профили', railLabel: 'Профили', icon: '<path d="M12 3l8 4.5v9L12 21l-8-4.5v-9L12 3z"/><path d="M12 12l8-4.5M12 12v9M12 12L4 7.5"/>' },
    { id: 'telegram', label: 'Telegram', railLabel: 'Telegram', icon: '<path d="M21 4L3 11l6.5 2.5L18 7l-6 8.5L16.5 20 21 4z"/>' },
    { id: 'diagnostics', label: 'Диагностика', railLabel: 'Диагностика', icon: '<path d="M3 12h4l2.5-6 4 12 2.5-6H21"/>' },
    { id: 'updates', label: 'Обновления', railLabel: 'Обновления', icon: '<path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 3v6h-6"/>' },
    { id: 'settings', label: 'Настройки', railLabel: 'Настройки', icon: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M4.93 4.93l2.12 2.12M16.95 16.95l2.12 2.12M2 12h3M19 12h3M4.93 19.07l2.12-2.12M16.95 7.05l2.12-2.12"/>' },
    { id: 'support', label: 'Поддержка', railLabel: 'Поддержка', icon: '<circle cx="12" cy="12" r="9"/><path d="M9.5 9.5a2.5 2.5 0 0 1 4.8.8c0 1.7-2.3 2.1-2.3 3.7"/><circle cx="12" cy="17.2" r="0.6" fill="currentColor"/>' },
    { id: 'logs', label: 'Логи', railLabel: 'Логи', icon: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 9l3 3-3 3M13 15h4"/>' },
  ];

  const QUICK_ACTIONS = [
    { id: 'quick-check', label: 'Проверить, работает ли сейчас', code: 'CHECK', primary: true, icon: '<path d="M5 12.55a11 11 0 0 1 14 0M8.53 16.11a6 6 0 0 1 6.95 0M12 20h.01"/>' },
    { id: 'autopick', label: 'Подобрать стратегию автоматически', code: 'AUTO', primary: false, icon: '<path d="M12 3l2.2 5.8L20 11l-5.8 2.2L12 19l-2.2-5.8L4 11l5.8-2.2L12 3z"/>' },
    { id: 'updates', label: 'Проверить обновления', code: 'UPD', primary: false, icon: '<path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 3v6h-6"/>' },
    { id: 'diag', label: 'Открыть диагностику', code: 'DIAG', primary: false, icon: '<path d="M3 12h4l2.5-6 4 12 2.5-6H21"/>' },
  ];

  const WALLETS = [
    { coin: 'USDT', network: 'Tron (TRC-20)', address: 'TCzGTzjcLjGa4xckJGktiJBpZ9hoMJ9Q3J' },
    { coin: 'BTC', network: 'Bitcoin', address: 'bc1q9a3wtdkmkwu93chk6tltzz5h0ysnlhns8p8cds' },
    { coin: 'SOL', network: 'Solana', address: 'DBoHF7TMggDNHBX7sbYx8qtcvxZ4fRskDSGqoABA3TJK' },
  ];

  const DEMO_STRATEGIES = [
    'general', 'general (ALT)', 'general (ALT2)', 'general (ALT3)', 'general (ALT4)',
    'general (ALT5)', 'general (ALT6)', 'general (ALT7)', 'general (ALT8)', 'general (ALT9)',
    'general (ALT10)', 'general (ALT11)', 'general (FAKE TLS AUTO)', 'general (FAKE TLS AUTO ALT)',
    'general (FAKE TLS AUTO ALT2)', 'general (SIMPLE FAKE)', 'general (SIMPLE FAKE ALT)',
  ];

  const DEMO_PROXY_DEFAULTS = {
    port: 1443,
    buf_kb: 256,
    pool_size: 4,
    log_max_mb: 5,
    cfproxy: true,
    h2: true,
    no_secure: false,
    cfproxy_user_domain_enabled: false,
    cfproxy_user_domain: [],
    cfproxy_worker_enabled: false,
    cfproxy_worker_domain: [],
    dc_ip: ['2:149.154.167.220', '4:149.154.167.220'],
    verbose: false,
  };

  const LOCAL_PREFS_KEY = 'zapretxmel_ceramic_titanium_v1';

  /* =========================================================================
     4. CENTRAL APPLICATION STATE
     ========================================================================= */
  const state = {
    // Visual shell preferences
    shellStyle: 'ceramic', // 'ceramic' | 'titanium'
    colorMode: 'dark',     // 'light' | 'dark'
    appTheme: 'system',    // 'light' | 'dark' | 'system'
    accent: 0,             // 0..5
    cardStyle: 'raised',
    animations: true,
    smoothPages: true,
    floatingToasts: true,
    fontFamily: '',
    tab: 'dashboard',
    settingsTab: 'launch',
    miniMode: false,

    // Runtime / Engine state
    appVersion: '1.1.2',
    corePresent: true,
    coreVersion: '1.10.3',
    bypassOn: false,
    vpnPaused: false,
    serviceState: 'stopped',
    winwsCount: 0,
    runMode: 'service',
    networkQuality: 'good',
    networkLabel: 'Хорошее',
    busy: false,
    busyText: 'Выполняется…',
    externalInstall: false,

    // Strategies
    strategies: [...DEMO_STRATEGIES],
    selectedStrategy: 'general (ALT)',
    activeStrategy: '',
    favorites: ['general (ALT)', 'general (FAKE TLS AUTO)'],
    pinnedStrategies: ['general (ALT)', 'general (FAKE TLS AUTO)', 'general (ALT2)', 'general (SIMPLE FAKE)'],
    inspectedStrategy: 'general (ALT)',
    strategyFilterCat: 'all',
    strategyDetailsCache: {},
    strategyCheckPassed: {},

    // VPN Pause
    pauseForVpn: false,
    vpnTargetCurrent: 'Автоопределение',
    vpnAdapters: ['WireGuard Tunnel', 'AmneziaVPN', 'TAP-Windows Adapter V9'],

    // Quick Check & Repair
    quickCheckRunning: false,
    repairing: false,
    quickCheckResult: null,

    // Telegram
    proxyInstalled: true,
    proxyOn: false,
    proxyConnected: false,
    proxyStuck: false,
    proxyVersion: '1.4.2',
    proxySubTab: 'main',
    proxySettings: structuredClone(DEMO_PROXY_DEFAULTS),

    // Autopick
    autopickServices: ['YouTube', 'Discord', 'Cloudflare', 'Twitch', 'Steam'],
    autopickSelected: new Set(['YouTube', 'Discord', 'Cloudflare']),
    autopickDpiMode: false,
    autopickStopEarly: false,
    autopickRunning: false,
    autopickPreparing: false,
    autopickProgress: '',
    autopickStartedAt: 0,
    autopickReport: null,
    autopickAdaptive: false,
    aiDns: { readable: true, enabled: false, entries: 0, reached: [] },
    youtubeWs: { mode: '', modes: [] },
    gamingPresets: [],
    helpGuide: [],
    autopickCanResume: false,

    // Lists
    listTypes: [
      { id: 'list-general-user.txt', kind: 'domain', title: 'Домены для обхода' },
      { id: 'list-exclude-user.txt', kind: 'domain', title: 'Исключения доменов' },
      { id: 'ipset-exclude-user.txt', kind: 'ip', title: 'Исключения IP-адресов' },
    ],
    activeListId: 'list-general-user.txt',
    listViewMode: 'tags',
    listSavedEntries: {
      'list-general-user.txt': ['youtube.com', 'discord.com', 'googlevideo.com', 'rutracker.org'],
      'list-exclude-user.txt': ['gosuslugi.ru', 'nalog.ru', 'sberbank.ru'],
      'ipset-exclude-user.txt': ['127.0.0.1/8', '192.168.0.0/16'],
    },
    listDraftEntries: ['youtube.com', 'discord.com', 'googlevideo.com', 'rutracker.org'],
    listInvalidLines: [],
    listDirty: false,
    catalogLists: [],
    catalogSelectedId: null,
    catalogPreview: null,

    // Profiles
    profiles: [
      { name: 'Discord PTB', active: false, autoStart: true, empty: false, summary: '4 адреса · UDP 50000-50100', exe: 'C:\\Users\\User\\AppData\\Local\\DiscordPTB\\DiscordPTB.exe', addresses: ['162.159.135.42', '162.159.136.42'], tcpPorts: [443], udpPorts: [50000, 50001, 50002] },
      { name: 'Steam Client', active: false, autoStart: false, empty: false, summary: '2 подсети · TCP 443, UDP 27015', exe: 'C:\\Program Files (x86)\\Steam\\steam.exe', addresses: ['155.133.248.0/24'], tcpPorts: [443], udpPorts: [27015] },
    ],
    selectedProfileName: 'Discord PTB',
    recordApps: [
      { id: 'demo-1', title: 'Discord', executable: 'Discord.exe' },
      { id: 'demo-2', title: 'Telegram Desktop', executable: 'Telegram.exe' },
      { id: 'demo-3', title: 'Counter-Strike 2', executable: 'cs2.exe' },
    ],
    recordState: { running: false, hasRecording: false, points: 0, error: '' },
    editingProfile: null,

    // Diagnostics & AI
    diagRunning: false,
    diagFindings: [
      { id: 'bfe', severity: 'ok', title: 'Служба BFE (Base Filtering Engine) работает', detail: 'Фильтрация пакетов доступна.' },
      { id: 'windivert', severity: 'ok', title: 'Драйвер WinDivert 2.2 готов к запуску', detail: 'Конфликтующих перехватчиков не найдено.' },
      { id: 'hosts', severity: 'ok', title: 'Файл hosts без конфликтующих записей', detail: 'Управляемая секция актуальна.' },
    ],
    netDiagRunning: false,
    netDiagText: 'Выберите инструмент сетевой проверки выше.',
    aiProviders: [
      { id: 'gemini', title: 'Google Gemini', models: ['gemini-2.5-flash', 'gemini-2.5-pro'], hasKey: false },
      { id: 'openai', title: 'OpenAI', models: ['gpt-4o-mini', 'gpt-4o'], hasKey: false },
      { id: 'anthropic', title: 'Anthropic Claude', models: ['claude-sonnet-4-20250514'], hasKey: false },
    ],
    aiSelectedProvider: 'gemini',
    aiSelectedModel: 'gemini-2.5-flash',
    aiHistoryEntries: [],

    // Updates & Maintenance
    updatesChecking: false,
    stagedVersion: null,
    updatesAvailable: [],
    updateBannerDismissed: false,
    updateCompTab: 'core',
    maintenance: {
      autoUpdate: false,
      testingBuilds: false,
      ignoredUpdates: [],
      coreBackups: [{ id: 'zapret-1.10.2.bak', version: '1.10.2', createdAt: '2026-12-01' }],
      hosts: { applied: true, count: 48 },
      ipset: { entries: 2450, updated: '2026-12-04' },
    },

    // System & App Settings
    appSettings: {
      startBypassOnLaunch: false,
      startProxyOnLaunch: false,
      startMinimized: false,
      minimizeToTray: true,
      pauseForVpn: false,
      watchEnabled: false,
      watchAutoswitch: false,
      watchIntervalMinutes: 15,
      probeTimeout: 6,
      probeParallel: 6,
      autopickStopEarly: false,
    },
    systemSettings: {
      runMode: 'service',
      windowsAutostart: false,
      trayStyle: 'classic',
      trayStyles: ['classic', 'modern'],
      scale: 0,
      scales: [0, 0.8, 0.9, 1.0, 1.1, 1.25],
      shortcuts: { desktop: true, start_menu: true },
      gameFilter: { mode: 'all', tcpRange: '1024-65535', udpRange: '1024-65535' },
      ipsetMode: 'any',
      installPath: 'C:\\Users\\User\\ZapretXmel',
    },
    fakePackets: {
      sources: ['tls_clienthello_www_google_com', 'quic_initial_www_google_com', 'stun_3478'],
      slots: [
        { filename: 'ACTIVE_DISCORD_UDP.bin', title: 'Discord UDP', current: 'stun_3478' },
        { filename: 'ACTIVE_GAME_UDP.bin', title: 'Игровой фильтр UDP', current: 'quic_initial_www_google_com' },
      ],
    },

    // Logs
    logSource: 'engine',
    logSearch: '',
    logs: {
      engine: [
        `[${nowTime()}] [winws] WinDivert 2.2 initialized`,
        `[${nowTime()}] [winws] Ready · selected strategy: general (ALT)`,
      ],
      proxy: [
        `[${nowTime()}] [tg-ws-proxy] Standby on 127.0.0.1:1443`,
      ],
      app: [
        `[${nowTime()}] INFO Оболочка Ceramic & Titanium запущена`,
      ],
    },

    // Help & Release Notes cache
    helpItems: [
      { q: 'С чего начать?', a: 'Откройте «Обзор» и включите переключатель «Обход блокировок». Если сайты не открываются, запустите «Подбор стратегии автоматически».' },
      { q: 'Зачем отдельный переключатель Telegram?', a: 'Telegram Desktop не использует TLS с SNI, поэтому обычные стратегии zapret его не затрагивают. Для него работает встроенный локальный прокси tg-ws-proxy.' },
      { q: 'Как сменить визуальный стиль?', a: 'В верхней панели или разделе «Настройки → Внешний вид» переключайте мир («Керамика» / «Титан»), светлую/тёмную палитру и 6 акцентов. Горячие клавиши: Alt+T и Alt+D.' },
    ],
    releases: [
      { version: '1.0.0', date: '2026-12-05', summary: 'Полная поддержка UI API v1, автоподбора стратегий, профилей приложений, диагностики ИИ и оболочек сообщества.' },
      { version: '0.6.4', date: '2026-11-18', summary: 'Улучшена работа с паузой при VPN, бэкапами настроек и оформлением нативной панели.' },
    ],
  };

  function loadLocalPrefs() {
    try {
      const raw = localStorage.getItem(LOCAL_PREFS_KEY);
      if (!raw) return;
      const p = JSON.parse(raw);
      if (p.shellStyle === 'ceramic' || p.shellStyle === 'titanium') state.shellStyle = p.shellStyle;
      if (p.colorMode === 'light' || p.colorMode === 'dark') state.colorMode = p.colorMode;
      if (Number.isInteger(p.accent) && p.accent >= 0 && p.accent <= 5) state.accent = p.accent;
      if (Array.isArray(p.pinnedStrategies) && p.pinnedStrategies.length) state.pinnedStrategies = p.pinnedStrategies;
      if (typeof p.tab === 'string') state.tab = p.tab;
    } catch { /* ignore */ }
  }

  function saveLocalPrefs() {
    try {
      localStorage.setItem(LOCAL_PREFS_KEY, JSON.stringify({
        shellStyle: state.shellStyle,
        colorMode: state.colorMode,
        accent: state.accent,
        pinnedStrategies: state.pinnedStrategies,
        tab: state.tab,
      }));
    } catch { /* ignore */ }
  }

  /* =========================================================================
     5. VISUAL ENGINE, TOASTS & BUSY STATE
     ========================================================================= */
  function resolveColorMode(appTheme) {
    if (appTheme === 'dark' || appTheme === 'light') return appTheme;
    return window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  }

  function applyVisualTokens(snap) {
    const root = document.documentElement;
    if (snap) root.classList.add('theme-switching');

    root.setAttribute('data-theme', state.shellStyle);
    root.setAttribute('data-mode', state.colorMode);
    root.setAttribute('data-accent', String(state.accent));
    root.setAttribute('data-card-style', state.cardStyle || 'raised');
    root.style.setProperty('--font-user', state.fontFamily ? `'${state.fontFamily.replace(/'/g, '')}'` : "''");

    document.body.classList.toggle('no-animations', !state.animations);
    document.body.classList.toggle('no-smooth-pages', !state.smoothPages);

    const isCer = state.shellStyle === 'ceramic';
    const isDark = state.colorMode === 'dark';

    $('label-theme').textContent = isCer ? 'Керамика' : 'Титан';
    $('badge-theme-next').textContent = isCer ? '→ Титан' : '→ Керамика';
    $('label-mode').textContent = isDark ? 'Тёмная' : 'Светлая';
    $('cer-rail-style').textContent = `${isCer ? 'Матовая керамика' : 'Швейцарский титан'} · ${isDark ? 'Тёмная' : 'Светлая'}`;

    const themePaths = isCer
      ? '<rect x="3" y="3" width="18" height="18" rx="4"/><path d="M3 9h18"/>'
      : '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M9 3v18"/>';
    const modePaths = isDark
      ? '<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/>'
      : '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41"/>';

    const replaceSvg = (hostBtn, oldId, markup) => {
      const next = svgIcon(markup);
      if (oldId) next.id = oldId;
      const cur = hostBtn ? hostBtn.querySelector('svg') : null;
      if (cur) cur.replaceWith(next);
    };
    replaceSvg($('btn-switch-theme'), 'icon-theme', themePaths);
    replaceSvg($('btn-switch-mode'), 'icon-mode', modePaths);
    replaceSvg($('btn-mini-theme'), null, themePaths);
    replaceSvg($('btn-mini-mode'), null, modePaths);

    document.querySelectorAll('.swatch').forEach((sw) => {
      sw.classList.toggle('active', Number(sw.dataset.acc) === state.accent);
    });
    document.querySelectorAll('#set-shell-style-seg .seg-btn, #wel-shell-seg .seg-btn').forEach((b) => {
      const val = b.dataset.setShell || b.dataset.welShell;
      b.classList.toggle('active', val === state.shellStyle);
    });

    if (snap) {
      void root.offsetHeight;
      requestAnimationFrame(() => root.classList.remove('theme-switching'));
    }
  }

  function showToast(message) {
    if (!state.floatingToasts) {
      const bar = $('inline-toast-bar');
      bar.textContent = message;
      bar.hidden = false;
      clearTimeout(bar._t);
      bar._t = setTimeout(() => { bar.hidden = true; }, 3200);
      return;
    }
    const wrap = $('toast-wrap');
    const toast = el('div', { className: 'toast' },
      el('span', { className: 'toast-dot' }),
      el('span', { text: message })
    );
    wrap.appendChild(toast);
    requestAnimationFrame(() => toast.classList.add('show'));
    setTimeout(() => {
      toast.classList.remove('show');
      setTimeout(() => toast.remove(), 220);
    }, 2600);
  }

  function setBusy(isBusy, text = 'Выполняется…') {
    state.busy = Boolean(isBusy);
    state.busyText = text;
    const pill = $('global-busy-pill');
    $('global-busy-text').textContent = text;
    pill.hidden = !state.busy;
    syncInteractiveLocks();
  }

  function syncInteractiveLocks() {
    const blockedBypass = state.busy || state.externalInstall;
    $('cer-bypass-btn').disabled = blockedBypass;
    $('tit-bypass-btn').disabled = blockedBypass;
    $('mini-bypass-btn').disabled = blockedBypass;
    $('cer-apply-selected').disabled = blockedBypass;
    $('tit-apply-selected').disabled = blockedBypass;
    $('btn-insp-apply').disabled = blockedBypass;
  }

  function appendAppLog(lvl, msg) {
    state.logs.app.unshift(`[${nowTime()}] ${lvl} ${msg}`);
    if (state.logs.app.length > 200) state.logs.app.pop();
    if (state.tab === 'logs' && state.logSource === 'app') renderLogs();
  }

  /* =========================================================================
     6. MODALS & CONFIRMATION HELPER
     ========================================================================= */
  function openModal(id) {
    const m = $(id);
    if (!m) return;
    m.classList.add('open');
  }

  function closeModal(id) {
    const m = $(id);
    if (!m) return;
    m.classList.remove('open');
  }

  function showExternalLink(title, url) {
    $('external-link-title').textContent = title;
    const field = $('external-link-url');
    field.value = url;
    openModal('external-link-modal');
    field.focus();
    field.select();
  }

  function closeTopModal() {
    const opened = Array.from(document.querySelectorAll('.modal-backdrop.open'));
    if (opened.length) {
      opened[opened.length - 1].classList.remove('open');
      return true;
    }
    return false;
  }

  function confirmDemo(title, message, detail, okLabel = 'Подтвердить', isDanger = false) {
    return new Promise((resolve) => {
      $('confirm-modal-title').textContent = title;
      $('confirm-modal-msg').textContent = message;
      $('confirm-modal-detail').textContent = detail || '';
      const okBtn = $('btn-confirm-ok');
      okBtn.textContent = okLabel;
      okBtn.className = isDanger ? 'btn danger solid' : 'btn primary';

      const finish = (val) => {
        closeModal('confirm-modal');
        okBtn.removeEventListener('click', onOk);
        $('btn-confirm-cancel').removeEventListener('click', onCancel);
        $('btn-confirm-x').removeEventListener('click', onCancel);
        resolve(val);
      };
      const onOk = () => finish(true);
      const onCancel = () => finish(false);

      okBtn.addEventListener('click', onOk);
      $('btn-confirm-cancel').addEventListener('click', onCancel);
      $('btn-confirm-x').addEventListener('click', onCancel);
      openModal('confirm-modal');
    });
  }

  /* =========================================================================
     7. NAVIGATION & CHROME BUILDERS
     ========================================================================= */
  function buildNavigation() {
    const topTabs = $('top-tabs');
    const sideRail = $('side-rail');
    const miniMenu = $('mini-sections-menu');

    clearEl(topTabs);
    clearEl(sideRail);
    clearEl(miniMenu);

    NAV_ITEMS.forEach((item) => {
      topTabs.appendChild(
        el('button', {
          className: `top-tab ${item.id === state.tab ? 'active' : ''}`,
          type: 'button',
          dataset: { nav: item.id },
          onClick: () => switchTab(item.id),
        }, svgIcon(item.icon), el('span', { text: item.label }))
      );

      sideRail.appendChild(
        el('button', {
          className: `nitem ${item.id === state.tab ? 'active' : ''}`,
          type: 'button',
          dataset: { nav: item.id },
          onClick: () => switchTab(item.id),
        }, svgIcon(item.icon), el('span', { text: item.railLabel }))
      );

      miniMenu.appendChild(
        el('button', {
          className: 'dropdown-item',
          type: 'button',
          role: 'menuitem',
          text: item.railLabel,
          onClick: () => {
            miniMenu.hidden = true;
            $('btn-mini-sections').setAttribute('aria-expanded', 'false');
            setMiniMode(false);
            switchTab(item.id);
          },
        })
      );
    });

    // Titanium bottom rail live status summary
    sideRail.appendChild(
      el('div', { className: 'rail-status-card', id: 'rail-status-card' },
        el('div', { className: 'rail-status-row' },
          el('span', { text: 'ОБХОД' }),
          el('span', { id: 'rail-st-bypass', text: 'ВЫКЛ' })
        ),
        el('div', { className: 'rail-status-row' },
          el('span', { text: 'TELEGRAM' }),
          el('span', { id: 'rail-st-tg', text: 'ВЫКЛ' })
        ),
        el('div', { className: 'rail-ver' },
          el('span', { id: 'rail-ver-num', text: `v${state.appVersion}` }),
          el('span', { text: 'TITAN' })
        )
      )
    );

    // Priority+ overflow menu for top-tabs
    const moreMenu = el('div', { className: 'dropdown-menu top-tabs-more-menu', id: 'top-tabs-more-menu', role: 'menu', hidden: true });
    const moreBtn = el('button', {
      className: 'top-tab top-tabs-more-btn',
      id: 'top-tabs-more-btn',
      type: 'button',
      ariaHaspopup: 'menu',
      ariaExpanded: 'false',
      text: 'Ещё ▾',
      onClick: (e) => {
        e.stopPropagation();
        const willOpen = moreMenu.hidden;
        moreMenu.hidden = !willOpen;
        moreBtn.setAttribute('aria-expanded', String(willOpen));
      },
    });
    const moreWrap = el('div', { className: 'top-tabs-more-wrap', id: 'top-tabs-more-wrap' }, moreBtn, moreMenu);
    topTabs.appendChild(moreWrap);
    moreMenu.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        moreMenu.hidden = true;
        moreBtn.setAttribute('aria-expanded', 'false');
        moreBtn.focus();
      }
    });
    if (!topTabs.dataset.roBound) {
      topTabs.dataset.roBound = '1';
      if (typeof ResizeObserver !== 'undefined') new ResizeObserver(layoutTopTabsPriority).observe(topTabs);
      window.addEventListener('resize', layoutTopTabsPriority);
      document.addEventListener('click', (e) => {
        const m = $('top-tabs-more-menu');
        const w = $('top-tabs-more-wrap');
        if (m && !m.hidden && w && !w.contains(e.target)) {
          m.hidden = true;
          const b = $('top-tabs-more-btn');
          if (b) b.setAttribute('aria-expanded', 'false');
        }
      });
    }
    layoutTopTabsPriority();
  }

  function layoutTopTabsPriority() {
    const topTabs = $('top-tabs');
    const moreWrap = $('top-tabs-more-wrap');
    const moreBtn = $('top-tabs-more-btn');
    const moreMenu = $('top-tabs-more-menu');
    if (!topTabs || !moreWrap || !moreBtn || !moreMenu) return;
    if (getComputedStyle(topTabs).display === 'none') return;

    const tabs = Array.from(topTabs.querySelectorAll('.top-tab[data-nav]'));
    const isNarrow = window.innerWidth <= 480;
    const activeItem = NAV_ITEMS.find((n) => n.id === state.tab) || NAV_ITEMS[0];

    const fillMenu = (items, narrowMode) => {
      clearEl(moreMenu);
      let activeInside = false;
      items.forEach((btn) => {
        const id = btn.dataset.nav;
        const isAct = id === state.tab;
        if (isAct) activeInside = true;
        moreMenu.appendChild(
          el('button', {
            className: `dropdown-item${isAct ? ' active' : ''}`,
            type: 'button',
            role: 'menuitem',
            text: btn.textContent.trim(),
            onClick: () => {
              moreMenu.hidden = true;
              moreBtn.setAttribute('aria-expanded', 'false');
              switchTab(id);
            },
          })
        );
      });
      moreBtn.textContent = narrowMode
        ? `☰ ${activeItem.label} ▾`
        : (activeInside ? `${activeItem.label} ▾` : 'Ещё ▾');
      moreBtn.classList.toggle('active', !narrowMode && activeInside);
    };

    if (isNarrow) {
      tabs.forEach((t) => t.classList.add('nav-hidden'));
      moreWrap.classList.add('visible');
      fillMenu(tabs, true);
      return;
    }

    tabs.forEach((t) => t.classList.remove('nav-hidden'));
    moreWrap.classList.remove('visible');
    const availW = topTabs.clientWidth - 44;
    if (availW <= 0) return;

    const totalW = tabs.reduce((s, t) => s + t.offsetWidth + 2, 0);
    if (totalW <= availW) {
      fillMenu([], false);
      return;
    }

    moreWrap.classList.add('visible');
    const moreW = Math.max(moreWrap.offsetWidth || 84, 84) + 8;
    const hidden = [];
    let usedW = 0;
    tabs.forEach((t) => {
      const w = t.offsetWidth + 2;
      if (usedW + w + moreW <= availW) {
        usedW += w;
      } else {
        t.classList.add('nav-hidden');
        hidden.push(t);
      }
    });
    if (!hidden.length) moreWrap.classList.remove('visible');
    fillMenu(hidden, false);
  }

  function switchTab(tabId) {
    if (!NAV_ITEMS.some((n) => n.id === tabId)) tabId = 'dashboard';
    state.tab = tabId;
    saveLocalPrefs();

    document.querySelectorAll('[data-nav]').forEach((n) => {
      n.classList.toggle('active', n.dataset.nav === tabId);
    });
    layoutTopTabsPriority();
    document.querySelectorAll('.view-panel').forEach((p) => {
      p.classList.toggle('active', p.dataset.view === tabId);
    });

    if (tabId === 'strategies') {
      ensureStrategyDetails(state.inspectedStrategy);
      renderStrategiesView();
    } else if (tabId === 'lists') {
      refreshActiveListFromApi();
    } else if (tabId === 'profiles') {
      refreshProfilesFromApi();
    } else if (tabId === 'telegram') {
      refreshProxySettingsFromApi();
    } else if (tabId === 'updates') {
      refreshUpdatesAndMaintenance();
    } else if (tabId === 'settings') {
      refreshSettingsFromApi();
    } else if (tabId === 'logs') {
      refreshLogsFromApi();
    }
  }

  function setMiniMode(enabled) {
    state.miniMode = Boolean(enabled);
    document.body.classList.toggle('mini-mode', state.miniMode);
  }

  /* =========================================================================
     8. RENDER: DASHBOARD (OVERVIEW)
     ========================================================================= */
  function getQuickOverviewStrategies() {
    const avail = state.strategies.length ? state.strategies : DEMO_STRATEGIES;
    const pinned = state.pinnedStrategies.filter((name) => avail.includes(name));
    while (pinned.length < 4 && pinned.length < avail.length) {
      const next = avail.find((s) => !pinned.includes(s));
      if (!next) break;
      pinned.push(next);
    }
    const list = pinned.slice(0, 4);
    if (state.selectedStrategy && !list.includes(state.selectedStrategy) && list.length) {
      list[list.length - 1] = state.selectedStrategy;
    }
    return list;
  }

  function buildQuickActionButtons() {
    const cer = $('cer-actions');
    const tit = $('tit-actions');
    clearEl(cer);
    clearEl(tit);

    QUICK_ACTIONS.forEach((a) => {
      cer.appendChild(
        el('button', {
          className: `rbtn ${a.primary ? 'primary' : ''}`,
          type: 'button',
          onClick: () => handleQuickAction(a.id),
        },
        el('span', { className: 'bl' }, svgIcon(a.icon), el('span', { text: a.label })),
        el('span', { className: 'tag', text: a.code }))
      );

      tit.appendChild(
        el('button', {
          className: `sbtn ${a.primary ? 'primary' : ''}`,
          type: 'button',
          onClick: () => handleQuickAction(a.id),
        },
        el('span', { className: 'sl' }, svgIcon(a.icon), el('span', { text: a.label })),
        el('span', { className: 'code', text: a.code }))
      );
    });
  }

  function renderDashboard() {
    const strat = state.selectedStrategy || 'не выбрана';
    const isSelectedNotActive = Boolean(state.selectedStrategy && (!state.bypassOn || state.activeStrategy !== state.selectedStrategy));

    // Version & mode badge
    $('brand-version').textContent = state.appVersion;
    $('cer-rail-ver').textContent = `v${state.appVersion}`;
    $('rail-ver-num').textContent = `v${state.appVersion}`;
    $('dash-mode-badge').textContent = api.connected ? `API v${api.capabilities.api} · Live` : 'Демо-режим';
    $('dash-mode-badge').className = `badge ${api.connected ? 'ok' : 'accent'}`;

    // Update & External Install banners
    $('external-install-banner').hidden = !state.externalInstall;
    const hasUpdate = state.updatesAvailable.length > 0 || Boolean(state.stagedVersion);
    $('update-banner').hidden = !hasUpdate || state.updateBannerDismissed;
    $('btn-mini-update').hidden = !hasUpdate;
    if (hasUpdate) {
      const first = state.updatesAvailable[0];
      $('update-banner-text').textContent = state.stagedVersion
        ? `Подготовлено обновление ZapretXmel ${state.stagedVersion} — перезапустите программу.`
        : `Доступно обновление: ${first.component} (${first.current} → ${first.latest}).`;
    }

    // Power toggles (Ceramic + Titanium + Mini)
    const bypassActive = state.bypassOn && !state.vpnPaused;
    const bypassSub = state.vpnPaused
      ? 'на паузе (активен VPN)'
      : bypassActive
        ? `Активен · ${state.activeStrategy || strat}`
        : `выбрана «${strat}»`;

    [$('cer-bypass-btn'), $('tit-bypass-btn'), $('mini-bypass-btn')].forEach((b) => {
      b.classList.toggle('is-on', bypassActive);
      b.setAttribute('aria-pressed', String(bypassActive));
    });
    $('cer-bypass-sub').textContent = bypassSub;
    $('tit-bypass-sub').textContent = bypassSub;
    $('mini-bypass-sub').textContent = bypassSub;
    $('tit-bypass-meta').textContent = `DPI-ФИЛЬТР · ${state.winwsCount} ПРОЦ.`;
    $('tit-bypass-foot').textContent = bypassActive ? 'АКТИВЕН · КЛИК ДЛЯ ОСТАНОВКИ' : 'КЛИК ДЛЯ ПЕРЕКЛЮЧЕНИЯ';

    const tgSub = !state.proxyInstalled
      ? 'нажмите, чтобы установить прокси'
      : state.proxyOn
        ? (state.proxyConnected ? 'Прокси активен · подключён' : 'Прокси запущен')
        : 'Прокси остановлен';

    [$('cer-tg-btn'), $('tit-tg-btn'), $('mini-tg-btn')].forEach((b) => {
      b.classList.toggle('is-on', state.proxyOn);
      b.setAttribute('aria-pressed', String(state.proxyOn));
    });
    $('cer-tg-sub').textContent = tgSub;
    $('tit-tg-sub').textContent = tgSub;
    $('mini-tg-sub').textContent = tgSub;
    $('tit-tg-meta').textContent = state.proxyInstalled ? `MTPROTO · v${state.proxyVersion || '—'}` : 'НЕ УСТАНОВЛЕН';
    $('tit-tg-foot').textContent = state.proxyOn ? `127.0.0.1:${state.proxySettings.port}` : 'КЛИК ДЛЯ ПЕРЕКЛЮЧЕНИЯ';

    // Telemetry & sidebar status
    $('tel-sq-bypass').classList.toggle('active', bypassActive);
    $('tel-txt-bypass').textContent = state.vpnPaused ? 'ПАУЗА VPN' : bypassActive ? 'ОБХОД ВКЛ' : 'ОБХОД ВЫКЛ';
    $('tel-sq-tg').classList.toggle('active', state.proxyOn);
    $('tel-core').textContent = `Ядро ${state.coreVersion || '—'} · ${state.runMode === 'service' ? 'Служба' : 'Процесс'}`;
    $('rail-st-bypass').textContent = bypassActive ? 'ВКЛ' : state.vpnPaused ? 'ПАУЗА' : 'ВЫКЛ';
    $('rail-st-tg').textContent = state.proxyOn ? 'ВКЛ' : 'ВЫКЛ';

    // Ceramic 4-cell status
    const svcText = `${state.serviceState === 'running' ? 'Запущена' : 'Остановлена'} · ${state.winwsCount} проц.`;
    const cerSvc = $('cer-st-service');
    cerSvc.classList.toggle('is-on', bypassActive || state.winwsCount > 0);
    cerSvc.lastElementChild.textContent = svcText;

    const runLabel = state.runMode === 'service' ? 'Служба' : 'Процесс';
    $('cer-st-core').lastElementChild.textContent = `${state.coreVersion || '—'} · ${runLabel}`;
    $('cer-deck-meta').textContent = `Ядро ${state.coreVersion || '—'} · Стратегий: ${state.strategies.length}`;

    const cerTg = $('cer-st-tg');
    cerTg.classList.toggle('is-on', state.proxyOn);
    cerTg.lastElementChild.textContent = state.proxyOn ? 'Работает' : (state.proxyInstalled ? 'Остановлен' : 'Не установлен');

    const activeProfCnt = state.profiles.filter((p) => p.active).length;
    $('cer-st-net').lastElementChild.textContent = `${state.networkLabel || 'OK'} · ${activeProfCnt} проц./проф.`;
    $('cer-foot-auto').textContent = `Режим: ${runLabel} · стратегий: ${state.strategies.length}`;

    // Titanium 4-cell status
    $('tit-live-tag').textContent = `ЯДРО ${state.coreVersion || '—'} · ${state.strategies.length} СТР.`;
    const titSvc = $('tit-st-service');
    titSvc.classList.toggle('is-on', bypassActive);
    titSvc.firstElementChild.classList.toggle('active', bypassActive);
    titSvc.lastElementChild.textContent = svcText;

    const titTg = $('tit-st-tg');
    titTg.classList.toggle('is-on', state.proxyOn);
    titTg.firstElementChild.classList.toggle('active', state.proxyOn);
    titTg.lastElementChild.textContent = state.proxyOn ? 'Работает' : (state.proxyInstalled ? 'Остановлен' : 'Не установлен');

    $('tit-st-net').lastElementChild.textContent = `${runLabel} · ${state.networkLabel || 'OK'}`;
    $('tit-st-prof').lastElementChild.textContent = `${activeProfCnt} активн. · ${state.strategies.length} стр.`;

    // VPN Pause controls
    const vpnDetected = state.vpnPaused || (state.vpnTargetCurrent && state.vpnTargetCurrent !== 'Автоопределение' && state.vpnPaused);
    const vpnBadgeText = state.vpnPaused ? 'Обход на паузе (VPN)' : (vpnDetected ? 'VPN активен' : 'VPN не обнаружен');
    [$('cer-vpn-badge'), $('tit-vpn-badge')].forEach((b) => {
      b.textContent = vpnBadgeText;
      b.className = `badge ${state.vpnPaused ? 'warn' : ''}`;
    });
    $('cer-vpn-hint').textContent = `Источник: ${state.vpnTargetCurrent || 'Автоопределение'}`;

    [$('cer-sw-vpn-pause'), $('tit-sw-vpn-pause')].forEach((sw) => {
      sw.classList.toggle('on', state.appSettings.pauseForVpn);
      sw.setAttribute('aria-checked', String(state.appSettings.pauseForVpn));
    });
    renderVpnTargetSelect($('cer-vpn-target'));
    renderVpnTargetSelect($('tit-vpn-target'));

    // Apply selected button & quick strategies
    $('cer-apply-selected').hidden = !isSelectedNotActive;
    $('tit-apply-selected').hidden = !isSelectedNotActive;
    $('cer-all-strats-label').textContent = `Все ${state.strategies.length}`;
    $('tit-all-strats-label').textContent = `ВСЕ ${state.strategies.length}`;
    renderQuickStrategies();

    // v1.1.2 AI DNS & YouTube WS
    const canAiDns = !api.connected || api.hasGet('ai-dns');
    [$('cer-ai-dns-btn'), $('tit-ai-dns-btn')].forEach((b) => {
      if (!b) return;
      b.hidden = !canAiDns;
      b.classList.toggle('is-on', Boolean(state.aiDns.readable && state.aiDns.enabled));
      b.classList.toggle('is-unavailable', !state.aiDns.readable);
      b.disabled = state.busy;
      b.textContent = !state.aiDns.readable
        ? 'AI DNS: нет прав'
        : (state.aiDns.enabled ? 'AI DNS: ВКЛ' : 'AI DNS: ВЫКЛ');
      b.title = state.aiDns.readable
        ? 'Управление записями AI DNS в системном hosts'
        : 'hosts недоступен — нужны права администратора';
    });
    const reached = Array.isArray(state.aiDns.reached) ? state.aiDns.reached : [];
    const aiDetailText = !state.aiDns.readable
      ? 'hosts недоступен (нужны права администратора)'
      : state.aiDns.enabled
        ? (`Включён${state.aiDns.entries > 0 ? ` · записей: ${state.aiDns.entries}` : ''}${reached.length ? ` · HTTPS OK: ${reached.join(', ')}` : ''}`)
        : (state.aiDns.entries > 0 || reached.length
          ? `Выключен · посл. проверка: ${state.aiDns.entries} зап.${reached.length ? ` (${reached.join(', ')})` : ''}`
          : 'Выключен');
    if ($('cer-ai-dns-detail')) $('cer-ai-dns-detail').textContent = aiDetailText;
    if ($('tit-ai-dns-detail')) $('tit-ai-dns-detail').textContent = aiDetailText;

    const modes = Array.isArray(state.youtubeWs.modes) ? state.youtubeWs.modes : [];
    const showYt = modes.length > 0 && (!api.connected || api.hasGet('youtube-ws'));
    [['cer-yt-ws-wrap', 'cer-yt-ws-seg'], ['tit-yt-ws-wrap', 'tit-yt-ws-seg']].forEach(([wrapId, segId]) => {
      const wrap = $(wrapId);
      const seg = $(segId);
      if (!wrap || !seg) return;
      wrap.hidden = !showYt;
      if (showYt) {
        clearEl(seg);
        modes.forEach((m) => {
          seg.appendChild(el('button', {
            type: 'button',
            className: `seg-btn${state.youtubeWs.mode === m ? ' active' : ''}`,
            text: m,
            disabled: state.busy,
            onClick: () => setYoutubeWsMode(m),
          }));
        });
      }
    });

    // Quick check verdict
    renderQuickCheckBox();
  }

  function renderVpnTargetSelect(sel) {
    if (!sel) return;
    clearEl(sel);
    sel.appendChild(el('option', { value: 'auto', text: 'Автоопределение' }));
    state.vpnAdapters.forEach((ad) => {
      sel.appendChild(el('option', { value: `adapter:${ad}`, text: `Адаптер: ${ad}` }));
    });
    sel.appendChild(el('option', { value: 'application', text: 'Выбрать программу…' }));

    const cur = state.vpnTargetCurrent || 'Автоопределение';
    if (cur === 'Автоопределение') sel.value = 'auto';
    else if (state.vpnAdapters.includes(cur)) sel.value = `adapter:${cur}`;
    else {
      sel.insertBefore(el('option', { value: 'current', text: cur, selected: true }), sel.firstChild);
      sel.value = 'current';
    }
  }

  function renderQuickStrategies() {
    const quick = getQuickOverviewStrategies();
    const cerGrid = $('cer-strat-grid');
    const titMatrix = $('tit-strat-matrix');
    clearEl(cerGrid);
    clearEl(titMatrix);

    quick.forEach((name) => {
      const isSel = name === state.selectedStrategy;
      const isAct = state.bypassOn && name === state.activeStrategy;
      const isFav = state.favorites.includes(name);

      cerGrid.appendChild(
        el('button', {
          className: `st-tile ${isSel ? 'selected' : ''}`,
          type: 'button',
          onClick: () => selectStrategy(name),
        },
        el('div', { className: 'st-top' },
          el('span', { className: 'st-name-grp' },
            el('span', { className: 'st-radio' }),
            el('strong', { text: name })
          ),
          isAct ? el('span', { className: 'badge accent', text: 'активна' }) : (isFav ? el('span', { className: 'badge', text: '★' }) : null)
        ),
        el('div', { className: 'st-sub', text: isAct ? 'Сейчас работает' : (isSel ? 'Выбрана для запуска' : 'Клик для выбора') }))
      );

      titMatrix.appendChild(
        el('button', {
          className: `st-key ${isSel ? 'selected' : ''}`,
          type: 'button',
          onClick: () => selectStrategy(name),
        },
        el('div', { className: 'stk-h' },
          el('span', { text: name }),
          el('i', { className: 'stk-dot' })
        ),
        el('div', { className: 'stk-s', text: isAct ? 'АКТИВНА' : (isFav ? '★ ИЗБРАННАЯ' : 'ГОТОВА') }))
      );
    });
  }

  function renderQuickCheckBox() {
    const qc = state.quickCheckResult;
    const verdictText = state.quickCheckRunning
      ? 'Идёт проверка сервисов…'
      : state.repairing
        ? 'Идёт автоматическая починка…'
        : qc
          ? qc.verdict
          : 'Проверка не выполнялась';
    const notesText = qc
      ? (qc.notes || `Работает: ${(qc.working || []).join(', ') || '—'} · Не отвечает: ${(qc.broken || []).join(', ') || 'нет'}`)
      : 'Нажмите «Проверить, работает ли сейчас», чтобы узнать состояние доступа.';

    $('cer-qc-verdict').textContent = verdictText;
    $('tit-qc-verdict').textContent = verdictText;
    $('cer-qc-notes').textContent = notesText;
    $('tit-qc-notes').textContent = notesText;
    $('tit-qc-badge').textContent = state.quickCheckRunning ? 'ПРОВЕРКА' : (state.repairing ? 'ПОЧИНКА' : 'ГОТОВ');

    const showRepair = state.repairing || (qc && Array.isArray(qc.broken) && qc.broken.length > 0);
    [$('cer-btn-repair'), $('tit-btn-repair')].forEach((btn) => {
      btn.hidden = !showRepair;
      btn.textContent = state.repairing ? 'Остановить починку' : 'Починить';
    });
  }

  /* =========================================================================
     9. RENDER: STRATEGIES & INSPECTOR
     ========================================================================= */
  function renderStrategiesView() {
    const q = ($('strat-search').value || '').trim().toLowerCase();
    const listWrap = $('strat-full-list');
    clearEl(listWrap);

    $('strat-active-badge').textContent = state.bypassOn && state.activeStrategy
      ? `Активна: ${state.activeStrategy}`
      : `Выбрана: ${state.selectedStrategy || '—'}`;

    const filtered = state.strategies.filter((name) => {
      const low = name.toLowerCase();
      if (q && !low.includes(q)) return false;
      const cat = state.strategyFilterCat;
      if (cat === 'fav') return state.favorites.includes(name);
      if (cat === 'pinned') return state.pinnedStrategies.includes(name);
      if (cat === 'alt') return low.includes('(alt');
      if (cat === 'faketls') return low.includes('fake tls');
      if (cat === 'simple') return low.includes('simple fake');
      return true;
    });

    if (!filtered.length) {
      listWrap.appendChild(el('div', { className: 'list-sub', text: 'Стратегии не найдены по текущему фильтру.' }));
    } else {
      filtered.forEach((name) => {
        const isInsp = name === state.inspectedStrategy;
        const isAct = state.bypassOn && name === state.activeStrategy;
        const isSel = name === state.selectedStrategy;
        const isFav = state.favorites.includes(name);
        const isPinned = state.pinnedStrategies.includes(name);
        const checkState = state.strategyCheckPassed[name];

        const row = el('div', {
          className: `strat-item ${isInsp ? 'selected' : ''}`,
          onClick: (e) => {
            if (e.target.closest('.star-btn')) return;
            state.inspectedStrategy = name;
            ensureStrategyDetails(name);
            renderStrategiesView();
          },
        },
        el('div', { className: 'min-w-0 flex-1' },
          el('div', { className: 'action-cluster' },
            el('span', { className: 'list-mono', text: name }),
            isAct ? el('span', { className: 'badge accent', text: 'активна' }) : null,
            !isAct && isSel ? el('span', { className: 'badge', text: 'выбрана' }) : null,
            isPinned ? el('span', { className: 'badge', text: 'Обзор' }) : null,
            checkState !== undefined ? el('span', { className: `badge ${checkState ? 'ok' : 'err'}`, text: checkState ? 'OK' : 'Ошибка' }) : null
          )
        ),
        el('button', {
          className: `star-btn ${isFav ? 'pinned' : ''}`,
          type: 'button',
          title: isFav ? 'Убрать из избранного' : 'В избранное',
          onClick: () => toggleFavoriteStrategy(name),
        }, svgIcon(isFav
          ? '<path fill="currentColor" d="M12 2l3.09 6.26L22 9.27l-5 4.87 1.18 6.88L12 17.77l-6.18 3.25L7 14.14 2 9.27l6.91-1.01L12 2z"/>'
          : '<path d="M12 2l3.09 6.26L22 9.27l-5 4.87 1.18 6.88L12 17.77l-6.18 3.25L7 14.14 2 9.27l6.91-1.01L12 2z"/>')));

        listWrap.appendChild(row);
      });
    }

    renderStrategyInspector();
  }

  function renderStrategyInspector() {
    const name = state.inspectedStrategy || state.selectedStrategy || state.strategies[0] || '';
    $('insp-name').textContent = name || '—';

    const hasDetails = Boolean(name);
    const details = state.strategyDetailsCache[name] || (
      api.connected || !hasDetails
        ? {
            name,
            favorite: state.favorites.includes(name),
            stability: hasDetails ? 'нет данных' : '—',
            serviceRates: [],
            failureWindow: null,
            sections: [],
          }
        : {
            name,
            favorite: state.favorites.includes(name),
            stability: 'стабильная',
            serviceRates: [
              { service: 'YouTube', percent: 95 },
              { service: 'Discord', percent: 92 },
              { service: 'Cloudflare', percent: 88 },
            ],
            failureWindow: 'без отказов',
            sections: [
              { protocols: 'TCP 80, 443', methods: 'fake, fakedsplit', lists: ['list-general.txt', 'list-google.txt'] },
              { protocols: 'UDP 443', methods: 'fake (QUIC)', lists: ['list-general.txt'] },
              { protocols: 'UDP 50000-50100', methods: 'fake (Discord Voice)', lists: ['ipset-all.txt'] },
            ],
          }
    );

    $('insp-stability').textContent = details.stability || 'нет данных';
    $('insp-stability').className = `badge ${details.stability === 'стабильная' ? 'ok' : ''}`;
    $('insp-sections').textContent = String((details.sections || []).length);
    const fw = details.failureWindow;
    $('insp-failure-win').textContent = Array.isArray(fw) && fw.length === 2
      ? `${String(fw[0]).padStart(2, '0')}:00–${String(fw[1]).padStart(2, '0')}:00`
      : (fw || 'нет');

    const rates = details.serviceRates || [];
    const avg = rates.length ? Math.round(rates.reduce((s, r) => s + r.percent, 0) / rates.length) : null;
    $('insp-rates-summary').textContent = avg !== null ? `${avg}%` : '—';

    const ratesWrap = $('insp-service-rates');
    clearEl(ratesWrap);
    rates.forEach((r) => {
      ratesWrap.appendChild(el('span', { className: `badge ${r.percent >= 80 ? 'ok' : 'warn'} tabular`, text: `${r.service}: ${r.percent}%` }));
    });

    const rulesWrap = $('insp-rules');
    clearEl(rulesWrap);
    if (!details.sections || !details.sections.length) {
      rulesWrap.appendChild(
        el('div', { className: 'list-sub', text: hasDetails ? 'Секции обхода не загружены или отсутствуют.' : 'Нет доступных стратегий.' })
      );
    } else {
      details.sections.forEach((sec) => {
        const protoText = Array.isArray(sec.protocols)
          ? (sec.protocols.map((p) => (Array.isArray(p) ? `${p[0]} ${p[1]}` : String(p))).join(', ') || 'Весь трафик')
          : (sec.protocols || 'TCP/UDP');
        const methodText = Array.isArray(sec.methods)
          ? (sec.methods.join(', ') || 'desync')
          : (sec.methods || 'desync');
        rulesWrap.appendChild(
          el('div', { className: 'list-row wrap-gap' },
            el('span', { className: 'list-mono', text: protoText }),
            el('span', { className: 'list-sub', text: `${methodText} · ${(sec.lists || []).join(', ') || 'все хосты'}` })
          )
        );
      });
    }

    const isFav = state.favorites.includes(name);
    const isPinned = state.pinnedStrategies.includes(name);
    $('btn-insp-fav').textContent = isFav ? 'Убрать из ★' : 'В избранное ★';
    $('btn-insp-pin').textContent = isPinned ? 'Открепить с Обзора' : 'Закрепить на Обзоре';
    $('btn-insp-select').textContent = name === state.selectedStrategy ? 'Уже выбрана' : 'Только выбрать';
  }

  function renderStrategyModal() {
    const q = ($('modal-strat-search').value || '').trim().toLowerCase();
    const wrap = $('modal-strat-list');
    clearEl(wrap);

    state.strategies
      .filter((s) => !q || s.toLowerCase().includes(q))
      .forEach((name) => {
        const isSel = name === state.selectedStrategy;
        const isPinned = state.pinnedStrategies.includes(name);
        wrap.appendChild(
          el('div', {
            className: `strat-item ${isSel ? 'selected' : ''}`,
            onClick: (e) => {
              if (e.target.closest('.star-btn')) return;
              state.inspectedStrategy = name;
              selectStrategy(name);
              closeModal('strat-modal');
            },
          },
          el('span', { className: 'list-mono flex-1', text: name }),
          el('button', {
            className: `star-btn ${isPinned ? 'pinned' : ''}`,
            type: 'button',
            title: isPinned ? 'Открепить с Обзора' : 'Закрепить на Обзоре',
            onClick: () => { togglePinStrategy(name); renderStrategyModal(); },
          }, svgIcon(isPinned
            ? '<path fill="currentColor" d="M12 2l3.09 6.26L22 9.27l-5 4.87 1.18 6.88L12 17.77l-6.18 3.25L7 14.14 2 9.27l6.91-1.01L12 2z"/>'
            : '<path d="M12 2l3.09 6.26L22 9.27l-5 4.87 1.18 6.88L12 17.77l-6.18 3.25L7 14.14 2 9.27l6.91-1.01L12 2z"/>')))
        );
      });
  }

  /* =========================================================================
     10. RENDER: AUTOPICK
     ========================================================================= */
  function renderAutopick() {
    const chipsWrap = $('autopick-chips');
    clearEl(chipsWrap);

    state.autopickServices.forEach((svc) => {
      const checked = !state.autopickDpiMode && state.autopickSelected.has(svc);
      chipsWrap.appendChild(
        el('button', {
          className: `fpill ${checked ? 'active' : ''}`,
          type: 'button',
          text: svc,
          disabled: state.autopickRunning,
          onClick: () => {
            state.autopickDpiMode = false;
            if (state.autopickSelected.has(svc)) state.autopickSelected.delete(svc);
            else state.autopickSelected.add(svc);
            renderAutopick();
          },
        })
      );
    });

    chipsWrap.appendChild(
      el('button', {
        className: `fpill ${state.autopickDpiMode ? 'active' : ''}`,
        type: 'button',
        text: 'Проверка DPI',
        disabled: state.autopickRunning,
        onClick: () => {
          state.autopickDpiMode = !state.autopickDpiMode;
          renderAutopick();
        },
      })
    );

    chipsWrap.appendChild(
      el('button', {
        className: 'wbtn',
        type: 'button',
        title: 'Свои цели (probe-targets)',
        text: '+',
        onClick: openProbeTargets,
      })
    );

    $('chk-autopick-early').checked = Boolean(state.appSettings.autopickStopEarly);
    const adaptiveWrap = $('autopick-adaptive-wrap');
    const adaptiveChk = $('chk-autopick-adaptive');
    const showAdaptive = !state.autopickDpiMode && (!api.connected || api.hasExt('adaptive-autopick'));
    if (adaptiveWrap && adaptiveChk) {
      adaptiveWrap.hidden = !showAdaptive;
      adaptiveChk.checked = Boolean(state.autopickAdaptive);
      adaptiveChk.disabled = state.autopickRunning || state.autopickDpiMode;
    }
    $('btn-autopick-start').hidden = state.autopickRunning;
    $('btn-autopick-cancel').hidden = !state.autopickRunning;
    $('btn-autopick-resume').hidden = state.autopickRunning || !state.autopickCanResume;

    const rep = state.autopickReport;
    $('btn-autopick-apply').disabled = state.autopickRunning || !rep || !rep.best;
    $('btn-autopick-merge').disabled = state.autopickRunning || !rep || !rep.scores || rep.scores.length < 2;

    if (state.autopickRunning && state.autopickStartedAt) {
      const sec = (Date.now() - state.autopickStartedAt) / 1000;
      $('picker-timer').textContent = `Прошло ${formatClock(sec)}`;
    } else if (rep && rep.timings) {
      $('picker-timer').textContent = rep.timings;
    }

    if (rep) {
      $('picker-status-title').textContent = rep.best ? `Лучшая стратегия: ${rep.best}` : 'Подбор завершён';
      $('picker-status-sub').textContent = rep.cancelled ? 'Подбор был остановлен пользователем' : (state.autopickProgress || 'Проверка выполнена');
      $('picker-prog').style.width = '100%';
    }

    const tbody = $('autopick-tbody');
    clearEl(tbody);
    const scores = rep && Array.isArray(rep.scores) ? rep.scores : [];
    if (!scores.length) {
      tbody.appendChild(
        el('tr', {}, el('td', { colSpan: 6, className: 'list-sub', text: 'Результаты подбора появятся здесь после запуска.' }))
      );
    } else {
      scores.forEach((row) => {
        const nameCell = el('td', { className: 'mono' },
          el('div', { text: row.baseline ? 'Без обхода (база)' : row.name })
        );
        const http3List = Array.isArray(row.http3) ? row.http3 : [];
        if (http3List.length && (!api.connected || api.hasExt('autopick-http3'))) {
          const okCnt = http3List.filter((h) => h && h.ok).length;
          const detailsEl = el('div', { className: 'http3-list', hidden: true });
          http3List.forEach((h) => {
            detailsEl.appendChild(el('div', { className: 'http3-row' },
              el('span', { text: `${h.ok ? '✓' : '✕'} ${h.service || h.target || 'HTTP/3'}${h.detail || h.reason ? ` (${h.detail || h.reason})` : ''}` }),
              el('span', { className: 'tabular', text: typeof h.elapsedMs === 'number' ? `${Math.round(h.elapsedMs)} мс` : '' })
            ));
          });
          const toggleBtn = el('button', {
            type: 'button',
            className: 'http3-toggle',
            text: `HTTP/3: ${okCnt}/${http3List.length} ▾`,
            onClick: () => { detailsEl.hidden = !detailsEl.hidden; },
          });
          nameCell.appendChild(el('div', { className: 'http3-box' },
            toggleBtn,
            el('span', { className: 'http3-note', text: 'не влияет на выбор победителя' }),
            detailsEl
          ));
        }
        const tr = el('tr', {
          className: row.baseline ? 'baseline-row' : (rep.best && row.name === rep.best ? 'winner-row' : ''),
        },
        nameCell,
        el('td', { text: row.servicesLabel || (row.ok > 0 ? 'Основные' : '—') }),
        el('td', { className: 'num', text: String(row.ok ?? 0) }),
        el('td', { className: 'num', text: String(row.error ?? 0) }),
        el('td', { text: row.blocked ? String(row.blocked) : 'нет' }),
        el('td', { className: 'num', text: row.medianMs != null ? `${Math.round(row.medianMs)} мс` : '—' }));
        tbody.appendChild(tr);
      });
    }

    const verdict = $('autopick-verdict');
    if (rep && rep.best) {
      verdict.hidden = false;
      $('verdict-title').textContent = `Рекомендуемая стратегия: ${rep.best}`;
      const uncovered = rep.uncovered || [];
      $('verdict-sub').textContent = uncovered.length
        ? `Не покрыты сервисы: ${uncovered.join(', ')}. Можно добавить домены в свой список.`
        : 'Все выбранные проверки пройдены лучше базового замера.';
      $('btn-verdict-add-list').hidden = uncovered.length === 0;
    } else {
      verdict.hidden = true;
    }
  }

  /* =========================================================================
     11. RENDER: LISTS & CATALOG MODAL
     ========================================================================= */
  function renderListsView() {
    const nav = $('lists-type-nav');
    clearEl(nav);

    state.listTypes.forEach((lt) => {
      const count = lt.id === state.activeListId
        ? state.listDraftEntries.length
        : (state.listSavedEntries[lt.id] || []).length;
      nav.appendChild(
        el('button', {
          className: `list-type-btn ${lt.id === state.activeListId ? 'active' : ''}`,
          type: 'button',
          onClick: () => switchListType(lt.id),
        },
        el('div', { className: 'row-between' },
          el('span', { className: 'list-title', text: lt.title }),
          el('span', { className: 'badge tabular', text: String(count) })
        ),
        el('span', { className: 'list-mono list-sub', text: lt.id }))
      );
    });

    const activeType = state.listTypes.find((t) => t.id === state.activeListId) || state.listTypes[0];
    $('active-list-title').textContent = activeType ? activeType.title : state.activeListId;
    $('active-list-meta').textContent = `${state.activeListId} · ${state.listDraftEntries.length} записей`;

    const invalidBanner = $('list-invalid-banner');
    invalidBanner.hidden = state.listInvalidLines.length === 0;
    if (state.listInvalidLines.length) {
      $('list-invalid-text').textContent = `Некорректных строк: ${state.listInvalidLines.length} (${state.listInvalidLines.slice(0, 3).join(', ')})`;
    }

    document.querySelectorAll('#list-view-seg .seg-btn').forEach((b) => {
      const active = b.dataset.listMode === state.listViewMode;
      b.classList.toggle('active', active);
      b.setAttribute('aria-selected', String(active));
    });
    $('list-mode-tags').classList.toggle('active', state.listViewMode === 'tags');
    $('list-mode-text').classList.toggle('active', state.listViewMode === 'text');

    const chips = $('domain-chips');
    clearEl(chips);
    if (!state.listDraftEntries.length) {
      chips.appendChild(el('span', { className: 'list-sub', text: 'Список пуст. Добавьте домен или выберите из каталога сообщества.' }));
    } else {
      state.listDraftEntries.forEach((entry, idx) => {
        chips.appendChild(
          el('span', { className: 'domain-chip' },
            el('span', { text: entry }),
            el('button', {
              type: 'button',
              title: 'Удалить',
              text: '×',
              onClick: () => {
                state.listDraftEntries.splice(idx, 1);
                state.listDirty = true;
                renderListsView();
              },
            })
          )
        );
      });
    }

    if (document.activeElement !== $('list-raw-textarea')) {
      $('list-raw-textarea').value = state.listDraftEntries.join('\n');
    }

    $('list-dirty-note').textContent = state.listDirty ? 'Есть несохранённые изменения' : 'Сохранено';
    $('btn-list-save').disabled = !state.listDirty && state.listInvalidLines.length === 0;
    $('btn-list-revert').disabled = !state.listDirty;
  }

  function renderCatalogModal() {
    const listWrap = $('catalog-list');
    clearEl(listWrap);

    if (!state.catalogLists.length) {
      listWrap.appendChild(el('div', { className: 'list-sub', text: 'Каталог пуст или ещё загружается.' }));
    } else {
      state.catalogLists.forEach((entry) => {
        listWrap.appendChild(
          el('button', {
            className: `strat-item ${entry.id === state.catalogSelectedId ? 'selected' : ''}`,
            type: 'button',
            onClick: () => fetchCatalogEntryPreview(entry),
          },
          el('div', { className: 'min-w-0' },
            el('div', { className: 'list-title', text: entry.title }),
            el('div', { className: 'list-sub', text: `${entry.author || 'community'} → ${entry.target}` })
          ))
        );
      });
    }

    const prev = state.catalogPreview;
    const prevBox = $('cat-prev-entries');
    clearEl(prevBox);
    if (prev) {
      $('cat-prev-title').textContent = prev.title || prev.id;
      $('cat-prev-meta').textContent = `Назначение: ${prev.target} · записей: ${(prev.entries || []).length}`;
      prevBox.textContent = (prev.entries || []).join('\n');
      $('btn-catalog-add').disabled = !(prev.entries && prev.entries.length);
    } else {
      $('cat-prev-title').textContent = 'Выберите список';
      $('cat-prev-meta').textContent = '—';
      prevBox.textContent = 'Нажмите на любой список слева для предпросмотра.';
      $('btn-catalog-add').disabled = true;
    }
  }

  /* =========================================================================
     12. RENDER: PROFILES
     ========================================================================= */
  function renderProfilesView() {
    // Gaming presets (v1.1.2)
    const gpCard = $('gaming-presets-card');
    const gpList = $('gaming-presets-list');
    if (gpCard && gpList) {
      const presets = Array.isArray(state.gamingPresets) ? state.gamingPresets : [];
      const showGp = presets.length > 0 && (!api.connected || api.hasGet('gaming-profiles'));
      gpCard.hidden = !showGp;
      if (showGp) {
        clearEl(gpList);
        const existing = new Set(state.profiles.map((p) => p.name));
        presets.forEach((presetName) => {
          const added = existing.has(presetName);
          gpList.appendChild(el('button', {
            type: 'button',
            className: `preset-chip${added ? ' added' : ''}`,
            disabled: state.busy,
            onClick: () => addGamingPreset(presetName),
          },
            el('span', { text: presetName }),
            el('span', { className: 'preset-chip-badge', text: added ? 'Добавлен' : '+ Добавить' })
          ));
        });
      }
    }

    // Record apps select
    const appSel = $('record-app-select');
    const prevApp = appSel.value;
    clearEl(appSel);
    if (!state.recordApps.length) {
      appSel.appendChild(el('option', { value: '', text: 'Нет запущенных программ' }));
    } else {
      state.recordApps.forEach((app) => {
        appSel.appendChild(el('option', { value: app.id, text: `${app.title} (${app.executable})` }));
      });
      if (state.recordApps.some((a) => a.id === prevApp)) appSel.value = prevApp;
    }

    const rec = state.recordState;
    const recActive = rec.running || rec.hasRecording;
    $('btn-record-start').hidden = recActive;
    $('btn-record-cancel').hidden = !recActive;
    $('record-live-panel').hidden = !recActive;
    $('record-points-badge').textContent = `Поймано точек: ${rec.points || 0}`;
    $('record-live-status').textContent = rec.error ? rec.error : (rec.running ? 'Отслеживание соединений…' : 'Запись готова к сохранению');

    // Profiles list
    const listWrap = $('profiles-list');
    clearEl(listWrap);
    if (!state.profiles.length) {
      listWrap.appendChild(el('div', { className: 'list-sub', text: 'Профили пока не созданы. Нажмите «Новый профиль» или запишите программу.' }));
    } else {
      state.profiles.forEach((p) => {
        const isSel = p.name === state.selectedProfileName;
        listWrap.appendChild(
          el('button', {
            className: `strat-item ${isSel ? 'selected' : ''}`,
            type: 'button',
            onClick: () => { state.selectedProfileName = p.name; renderProfilesView(); },
          },
          el('div', { className: 'min-w-0 flex-1' },
            el('div', { className: 'list-title', text: p.name }),
            el('div', { className: 'list-sub', text: p.summary || (p.exe ? p.exe.split('\\').pop() : 'без приложения') })
          ),
          el('span', { className: `badge ${p.active ? 'ok' : ''}`, text: p.active ? 'Включён' : 'Остановлен' }))
        );
      });
    }

    const sel = state.profiles.find((p) => p.name === state.selectedProfileName) || state.profiles[0] || null;
    if (sel) state.selectedProfileName = sel.name;

    if (!sel) {
      $('prof-det-name').textContent = 'Нет выбранного профиля';
      $('prof-det-exe').textContent = '—';
      $('prof-det-status').textContent = '—';
      $('prof-det-summary').textContent = 'Создайте новый профиль или запишите запущенное приложение.';
      $('prof-det-autostart').disabled = true;
      $('btn-prof-delete').disabled = true;
      $('btn-prof-edit').disabled = true;
      $('btn-prof-toggle').disabled = true;
    } else {
      $('prof-det-name').textContent = sel.name;
      $('prof-det-exe').textContent = sel.exe || (sel.hasApplication ? 'Приложение привязано' : 'Приложение не привязано');
      $('prof-det-status').textContent = sel.active ? 'Работает' : 'Остановлен';
      $('prof-det-status').className = `badge ${sel.active ? 'ok' : ''}`;
      $('prof-det-summary').textContent = sel.summary || 'Готов к запуску';
      $('prof-det-autostart').checked = Boolean(sel.autoStart);
      $('prof-det-autostart').disabled = sel.active;
      $('btn-prof-delete').disabled = sel.active;
      $('btn-prof-edit').disabled = sel.active;
      $('btn-prof-toggle').disabled = false;
      $('btn-prof-toggle').textContent = sel.active ? 'Остановить' : 'Включить';
    }
  }

  /* =========================================================================
     13. RENDER: TELEGRAM, DIAGNOSTICS, UPDATES, SETTINGS, SUPPORT, LOGS
     ========================================================================= */
  function renderTelegramView() {
    document.querySelectorAll('#tg-subtabs .seg-btn').forEach((b) => {
      const act = b.dataset.tgTab === state.proxySubTab;
      b.classList.toggle('active', act);
      b.setAttribute('aria-selected', String(act));
    });
    $('tg-subview-main').classList.toggle('active', state.proxySubTab === 'main');
    $('tg-subview-settings').classList.toggle('active', state.proxySubTab === 'settings');

    $('tg-tab-sub').textContent = !state.proxyInstalled
      ? 'Прокси tg-ws-proxy не установлен'
      : state.proxyOn
        ? `Работает · версия ${state.proxyVersion || '—'}`
        : 'Прокси остановлен';
    $('tg-state-pill').textContent = !state.proxyInstalled ? 'Не установлен' : (state.proxyOn ? 'Работает' : 'Остановлен');
    $('tg-state-pill').className = `badge ${state.proxyOn ? 'ok' : ''}`;
    $('tg-addr-val').textContent = `127.0.0.1:${state.proxySettings.port}`;
    $('tg-stuck-banner').hidden = !(state.proxyOn && state.proxyStuck);
    $('btn-tg-install').hidden = state.proxyInstalled;
    $('btn-tg-tab-toggle').disabled = !state.proxyInstalled;
    $('btn-tg-tab-toggle').textContent = state.proxyOn ? 'Остановить' : 'Запустить';
    $('tg-ping-val').textContent = state.proxyOn ? (state.proxyConnected ? 'Telegram подключён' : 'Ожидание подключения') : 'Прокси выключен';

    const ps = state.proxySettings;
    $('tg-set-port').value = ps.port;
    $('tg-set-buf').value = ps.buf_kb;
    $('tg-set-pool').value = ps.pool_size;
    $('tg-set-logmb').value = ps.log_max_mb;
    $('tg-set-dcip').value = (ps.dc_ip || []).join('\n');

    const toggleMap = [
      ['tg-sw-cfproxy', 'cfproxy'],
      ['tg-sw-h2', 'h2'],
      ['tg-sw-nosecure', 'no_secure'],
      ['tg-sw-owndomain', 'cfproxy_user_domain_enabled'],
      ['tg-sw-worker', 'cfproxy_worker_enabled'],
      ['tg-sw-verbose', 'verbose'],
    ];
    toggleMap.forEach(([id, key]) => {
      const btn = $(id);
      btn.classList.toggle('on', Boolean(ps[key]));
      btn.setAttribute('aria-checked', String(Boolean(ps[key])));
    });
    $('tg-set-owndomains').value = (ps.cfproxy_user_domain || []).join(', ');
    $('tg-set-owndomains').disabled = !ps.cfproxy_user_domain_enabled;
    $('tg-set-workerdomains').value = (ps.cfproxy_worker_domain || []).join(', ');
    $('tg-set-workerdomains').disabled = !ps.cfproxy_worker_enabled;
  }

  function renderDiagnosticsView() {
    const issues = state.diagFindings.filter((f) => f.severity !== 'ok');
    const oks = state.diagFindings.filter((f) => f.severity === 'ok');

    $('diag-summary').textContent = state.diagRunning
      ? 'Выполняется проверка системы…'
      : issues.length
        ? `Найдено проблем: ${issues.length}`
        : `Всё в порядке · проверено ${oks.length} пунктов`;
    $('diag-badge').textContent = state.diagRunning ? 'Проверка…' : (issues.length ? `${issues.length} пробл.` : 'OK');
    $('diag-badge').className = `badge ${issues.length ? 'warn' : 'ok'}`;

    const issuesWrap = $('diag-findings-issues');
    clearEl(issuesWrap);
    if (!issues.length) {
      issuesWrap.appendChild(el('div', { className: 'list-sub', text: 'Ошибок и предупреждений не обнаружено.' }));
    } else {
      issues.forEach((f) => {
        issuesWrap.appendChild(
          el('div', { className: 'list-row wrap-gap' },
            el('div', { className: 'min-w-0 flex-1' },
              el('div', { className: 'list-title', text: f.title }),
              f.detail ? el('div', { className: 'list-sub', text: f.detail }) : null
            ),
            el('div', { className: 'action-cluster' },
              f.link ? el('button', { className: 'btn btn-xs', type: 'button', text: 'Подробности', onClick: () => showExternalLink('Подробности проверки', f.link) }) : null,
              f.fixable !== false ? el('button', { className: 'btn primary btn-xs', type: 'button', text: f.fixLabel || 'Исправить', onClick: () => handleDiagnosticFix(f) }) : null
            )
          )
        );
      });
    }

    $('diag-ok-title').textContent = `Всё в порядке · ${oks.length}`;
    const okList = $('diag-ok-list');
    clearEl(okList);
    oks.forEach((f) => {
      okList.appendChild(
        el('div', { className: 'list-row' },
          el('span', { className: 'list-sub', text: f.title }),
          el('span', { className: 'badge ok', text: 'OK' })
        )
      );
    });

    $('net-diag-output').textContent = state.netDiagText || '';
    $('btn-run-diag').disabled = state.diagRunning;
  }

  function renderUpdatesView() {
    const appUpd = state.updatesAvailable.find((u) => u.source === 'app');
    $('upd-app-sub').textContent = state.stagedVersion
      ? `Версия ${state.appVersion} · подготовлена ${state.stagedVersion} к перезапуску`
      : appUpd
        ? `Текущая: ${appUpd.current} · доступна новая: ${appUpd.latest}`
        : `Текущая версия: ${state.appVersion} · обновлений не найдено`;

    const appBtn = $('btn-upd-app-install');
    appBtn.hidden = !(appUpd || state.stagedVersion);
    appBtn.textContent = state.stagedVersion ? `Перезапустить (${state.stagedVersion})` : 'Обновить и перезапустить';

    $('chk-upd-ignore-app').checked = (state.maintenance.ignoredUpdates || []).includes('app');
    $('chk-upd-testing').checked = Boolean(state.maintenance.testingBuilds);
    $('chk-upd-auto').checked = Boolean(state.maintenance.autoUpdate);

    document.querySelectorAll('#upd-comp-seg .seg-btn').forEach((b) => {
      b.classList.toggle('active', b.dataset.updComp === state.updateCompTab);
    });

    const isCore = state.updateCompTab === 'core';
    const compUpd = state.updatesAvailable.find((u) => u.source === (isCore ? 'core' : 'proxy'));
    $('upd-comp-cur').textContent = isCore ? (state.coreVersion || 'не уст.') : (state.proxyInstalled ? state.proxyVersion : 'не уст.');
    $('upd-comp-lat').textContent = compUpd ? compUpd.latest : 'актуальна';
    $('upd-comp-notes').textContent = compUpd && compUpd.notes
      ? compUpd.notes
      : (isCore ? 'Официальная сборка ядра Flowseal zapret.' : 'Локальный MTProto прокси tg-ws-proxy.');
    $('btn-upd-comp-install').textContent = compUpd ? `Установить ${compUpd.latest}` : (isCore && !state.corePresent ? 'Установить ядро' : (!isCore && !state.proxyInstalled ? 'Установить прокси' : 'Переустановить'));

    $('upd-rollback-row').hidden = !isCore || !(state.maintenance.coreBackups || []).length;
    const bakSel = $('upd-backup-select');
    clearEl(bakSel);
    (state.maintenance.coreBackups || []).forEach((b) => {
      bakSel.appendChild(el('option', { value: b.id, text: `${b.version} (${b.createdAt || b.id})` }));
    });

    const ip = state.maintenance.ipset || {};
    $('upd-ipset-sub').textContent = `Записей: ${ip.entries || 0}${ip.updated ? ` · обновлено ${ip.updated}` : ''}`;
    const ho = state.maintenance.hosts || {};
    $('upd-hosts-sub').textContent = ho.applied ? `Секция Flowseal записана (${ho.count || 0} строк)` : 'Секция ZapretXmel в hosts не записана';
  }

  function renderSettingsView() {
    document.querySelectorAll('#settings-tabstrip .tabstrip-btn').forEach((b) => {
      const act = b.dataset.setTab === state.settingsTab;
      b.classList.toggle('active', act);
      b.setAttribute('aria-selected', String(act));
    });
    document.querySelectorAll('.settings-pane').forEach((p) => {
      p.classList.toggle('active', p.id === `set-pane-${state.settingsTab}`);
    });

    // 1. Launch
    $('set-run-mode').value = state.systemSettings.runMode || 'service';
    $('set-runmode-hint').textContent = state.systemSettings.runMode === 'service'
      ? 'Обход работает в фоне как служба Windows и может стартовать до входа в систему.'
      : 'Обход запускается обычным процессом при открытии программы и пишет вывод в «Логи».';

    const setSwitch = (id, val) => {
      const b = $(id);
      b.classList.toggle('on', Boolean(val));
      b.setAttribute('aria-checked', String(Boolean(val)));
    };
    setSwitch('sw-win-autostart', state.systemSettings.windowsAutostart);
    setSwitch('sw-bypass-launch', state.appSettings.startBypassOnLaunch);
    setSwitch('sw-proxy-launch', state.appSettings.startProxyOnLaunch);
    setSwitch('sw-start-min', state.appSettings.startMinimized);
    setSwitch('sw-tray', state.appSettings.minimizeToTray);

    // 2. Look
    $('set-app-theme').value = state.appTheme;
    $('set-tray-style').value = state.systemSettings.trayStyle || 'classic';
    $('set-ui-scale').value = String(state.systemSettings.scale ?? 0);
    $('set-card-style').value = state.cardStyle || 'raised';
    setSwitch('sw-animations', state.animations);
    setSwitch('sw-smooth-pages', state.smoothPages);
    setSwitch('sw-floating-toasts', state.floatingToasts);

    // 3. Checks
    setSwitch('sw-watch-enabled', state.appSettings.watchEnabled);
    $('set-watch-interval').value = state.appSettings.watchIntervalMinutes;
    setSwitch('sw-watch-autoswitch', state.appSettings.watchAutoswitch);
    $('set-probe-timeout').value = state.appSettings.probeTimeout;
    $('set-probe-parallel').value = state.appSettings.probeParallel;

    // 4. Bundle
    const gf = state.systemSettings.gameFilter || {};
    $('set-game-mode').value = gf.mode || 'disabled';
    $('set-game-tcp').value = gf.tcpRange || '1024-65535';
    $('set-game-udp').value = gf.udpRange || '1024-65535';
    const ipMode = state.systemSettings.ipsetMode || 'any';
    $('set-ipset-mode').value = ipMode;
    $('set-ipset-hint').textContent = ipMode === 'any'
      ? 'Обход применяется ко всему трафику на портах стратегии.'
      : ipMode === 'loaded'
        ? 'Обход работает только по адресам из скачанного списка.'
        : 'Фильтр по IP-адресам выключен — работают только списки доменов.';

    const slotSel = $('set-fake-slot');
    const srcSel = $('set-fake-source');
    clearEl(slotSel);
    clearEl(srcSel);
    (state.fakePackets.slots || []).forEach((s) => {
      slotSel.appendChild(el('option', { value: s.filename, text: `${s.title} (${s.current})` }));
    });
    (state.fakePackets.sources || []).forEach((src) => {
      srcSel.appendChild(el('option', { value: src, text: src }));
    });

    // 5. Files
    $('set-install-path').textContent = state.systemSettings.installPath || '—';
    $('chk-shortcut-desktop').checked = Boolean(state.systemSettings.shortcuts?.desktop);
    $('chk-shortcut-start').checked = Boolean(state.systemSettings.shortcuts?.start_menu);
  }

  function renderSupportView() {
    const wrap = $('sup-wallets');
    clearEl(wrap);
    WALLETS.forEach((w) => {
      wrap.appendChild(
        el('div', { className: 'list-row wrap-gap' },
          el('div', { className: 'min-w-0 flex-1' },
            el('div', { className: 'list-title', text: `${w.coin} · сеть ${w.network}` }),
            el('div', { className: 'list-mono list-sub', text: w.address })
          ),
          el('button', {
            className: 'btn btn-sm',
            type: 'button',
            text: 'Скопировать',
            onClick: () => copyToClipboard(w.address, `Адрес ${w.coin} скопирован`),
          })
        )
      );
    });
  }

  function renderLogs() {
    document.querySelectorAll('#log-source-pills .fpill').forEach((b) => {
      b.classList.toggle('active', b.dataset.logSrc === state.logSource);
    });
    const q = (state.logSearch || '').trim().toLowerCase();
    $('btn-log-search-clear').hidden = !q;

    const lines = state.logs[state.logSource] || [];
    const filtered = q ? lines.filter((l) => l.toLowerCase().includes(q)) : lines;
    $('log-count').textContent = `${filtered.length} строк`;

    const box = $('log-box');
    // Strictly plain textContent for logs (XSS-safe!)
    box.textContent = filtered.length ? filtered.join('\n') : 'Записей пока нет.';
  }

  function renderAiModal() {
    const provSel = $('ai-provider-select');
    clearEl(provSel);
    state.aiProviders.forEach((p) => {
      provSel.appendChild(el('option', { value: p.id, text: p.title }));
    });
    if (state.aiProviders.some((p) => p.id === state.aiSelectedProvider)) {
      provSel.value = state.aiSelectedProvider;
    }

    const prov = state.aiProviders.find((p) => p.id === provSel.value) || state.aiProviders[0];
    const modSel = $('ai-model-select');
    clearEl(modSel);
    (prov?.models || []).forEach((m) => modSel.appendChild(el('option', { value: m, text: m })));
    if (prov?.models?.includes(state.aiSelectedModel)) modSel.value = state.aiSelectedModel;

    $('ai-key-status').textContent = prov?.hasKey ? 'Ключ сохранён в Windows' : 'Ключ не настроен';
    $('ai-key-status').className = `badge ${prov?.hasKey ? 'ok' : 'warn'}`;

    const histWrap = $('ai-history-list');
    clearEl(histWrap);
    if (!state.aiHistoryEntries.length) {
      histWrap.appendChild(el('div', { className: 'list-sub', text: 'Нажмите «Показать» для загрузки прошлых разборов.' }));
    } else {
      state.aiHistoryEntries.forEach((item) => {
        histWrap.appendChild(
          el('div', { className: 'list-row wrap-gap' },
            el('div', { className: 'min-w-0' },
              el('div', { className: 'list-title', text: item.verdict || 'Разбор' }),
              el('div', { className: 'list-sub', text: item.cause || item.problem || '' })
            )
          )
        );
      });
    }
  }

  function renderHelpAndReleases() {
    const acc = $('help-accordion');
    clearEl(acc);
    state.helpItems.forEach((item, idx) => {
      const body = el('div', { className: 'accordion-body', hidden: idx !== 0 },
        el('p', { className: 'list-sub', text: item.a })
      );
      const trigger = el('button', {
        className: 'accordion-trigger',
        type: 'button',
        ariaExpanded: String(idx === 0),
        onClick: () => {
          const next = !body.hidden;
          body.hidden = next;
          trigger.setAttribute('aria-expanded', String(!next));
        },
      }, el('span', { text: item.q }), svgIcon('<path d="M6 9l6 6 6-6"/>'));
      acc.appendChild(el('div', { className: 'accordion-card' }, trigger, body));
    });

    const relWrap = $('whatsnew-list');
    clearEl(relWrap);
    state.releases.forEach((r, idx) => {
      const body = el('div', { className: 'accordion-body', hidden: idx !== 0 },
        el('p', { className: 'list-sub', text: r.summary || r.notes || r.body || '' })
      );
      const trigger = el('button', {
        className: 'accordion-trigger',
        type: 'button',
        ariaExpanded: String(idx === 0),
        onClick: () => {
          const next = !body.hidden;
          body.hidden = next;
          trigger.setAttribute('aria-expanded', String(!next));
        },
      }, el('span', { text: `${r.version}${r.date ? ` · ${r.date}` : ''}` }), svgIcon('<path d="M6 9l6 6 6-6"/>'));
      relWrap.appendChild(el('div', { className: 'accordion-card' }, trigger, body));
    });
  }

  /* =========================================================================
     14. DATA SYNC & ACTION HANDLERS (API v1 + DEMO MODE)
     ========================================================================= */
  async function bootstrapSession() {
    api.initAuth();
    if (!api.token) {
      renderAll();
      return;
    }
    try {
      const caps = await api.get('capabilities');
      api.connected = true;
      api.capabilities = {
        api: caps.api || 1,
        appVersion: caps.appVersion || '1.0.0',
        get: new Set(caps.get || []),
        post: new Set(caps.post || []),
        nativeSections: new Set(caps.nativeSections || []),
        nativeCommands: new Set(caps.nativeCommands || []),
        extensions: new Set(caps.extensions || []),
      };
      state.appVersion = api.capabilities.appVersion;
      document.body.classList.add('api-connected');
      await refreshAllFromApi();
    } catch {
      api.connected = false;
      document.body.classList.remove('api-connected');
      renderAll();
    }
  }

  async function refreshAllFromApi() {
    if (!api.connected) return;
    try {
      const st = await api.get('state');
      applyStatePayload(st);
      if (api.hasGet('overview')) {
        const ov = await api.get('overview');
        applyOverviewPayload(ov);
      }
      if (api.hasGet('ai-dns')) {
        try {
          const ad = await api.get('ai-dns');
          state.aiDns.readable = Boolean(ad.readable);
          state.aiDns.enabled = Boolean(ad.enabled);
        } catch { /* ignore */ }
      }
      if (api.hasGet('youtube-ws')) {
        try {
          const yw = await api.get('youtube-ws');
          state.youtubeWs.mode = yw.mode || '';
          state.youtubeWs.modes = Array.isArray(yw.modes) ? yw.modes : [];
        } catch { /* ignore */ }
      }
      if (api.hasGet('gaming-profiles')) {
        try {
          const gp = await api.get('gaming-profiles');
          if (Array.isArray(gp.presets)) state.gamingPresets = gp.presets;
        } catch { /* ignore */ }
      }
      if (api.hasGet('strategies')) {
        const strats = await api.get('strategies');
        if (Array.isArray(strats.strategies)) {
          state.strategies = strats.strategies;
          state.favorites = state.favorites.filter((s) => state.strategies.includes(s));
          state.pinnedStrategies = state.pinnedStrategies.filter((s) => state.strategies.includes(s));
          if (!state.pinnedStrategies.length && state.strategies.length) {
            state.pinnedStrategies = state.strategies.slice(0, 4);
          }
          if (!state.inspectedStrategy || !state.strategies.includes(state.inspectedStrategy)) {
            state.inspectedStrategy = state.strategies.includes(state.selectedStrategy)
              ? state.selectedStrategy
              : (state.strategies[0] || '');
          }
        }
      }
      if (api.hasGet('appearance')) {
        const app = await api.get('appearance');
        state.appTheme = app.theme || 'system';
        state.colorMode = resolveColorMode(state.appTheme);
        saveLocalPrefs();
        state.cardStyle = app.cardStyle || 'raised';
        state.animations = Boolean(app.animations);
        state.smoothPages = Boolean(app.smoothPages);
        state.floatingToasts = Boolean(app.floatingToasts);
        applyVisualTokens(false);
      }
      if (api.hasGet('app-settings')) {
        state.appSettings = Object.assign(state.appSettings, await api.get('app-settings'));
      }
      if (api.hasGet('vpn-targets')) {
        const vt = await api.get('vpn-targets');
        state.vpnAdapters = vt.adapters || [];
        state.vpnTargetCurrent = vt.current || 'Автоопределение';
      }
      if (api.hasGet('updates')) {
        const u = await api.get('updates');
        state.updatesChecking = Boolean(u.checking);
        state.stagedVersion = u.stagedVersion || null;
        state.updatesAvailable = u.updates || [];
      }
      if (api.hasGet('list-types')) {
        const lt = await api.get('list-types');
        if (Array.isArray(lt.lists) && lt.lists.length) {
          state.listTypes = lt.lists;
          if (!state.listTypes.some((x) => x.id === state.activeListId)) {
            state.activeListId = state.listTypes[0].id;
          }
        }
      }
      renderAll();
    } catch { /* handled in request */ }
  }

  function applyStatePayload(st) {
    if (!st) return;
    state.corePresent = Boolean(st.core);
    state.bypassOn = Boolean(st.bypass);
    state.vpnPaused = Boolean(st.paused);
    if (st.strategy !== undefined) state.selectedStrategy = st.strategy || '';
    state.activeStrategy = st.activeStrategy || '';
    state.proxyInstalled = Boolean(st.proxyInstalled);
    state.proxyOn = Boolean(st.proxy);
    state.proxyConnected = Boolean(st.proxyConnected);
    state.externalInstall = Boolean(st.externalInstall);
    if (st.busy && !state.busy) {
      $('global-busy-pill').hidden = false;
      $('global-busy-text').textContent = 'Приложение занято…';
    } else if (!state.busy && !st.busy) {
      $('global-busy-pill').hidden = true;
    }
  }

  function applyOverviewPayload(ov) {
    if (!ov) return;
    state.coreVersion = ov.coreVersion || '';
    state.networkQuality = ov.networkQuality || '';
    state.networkLabel = ov.networkLabel || '';
    state.runMode = ov.runMode || 'service';
    state.serviceState = ov.serviceState || 'stopped';
    state.winwsCount = ov.winwsCount ?? 0;
    state.proxyVersion = ov.proxyVersion || '';
    state.proxyStuck = Boolean(ov.proxyStuck);
    if (Array.isArray(ov.activeProfiles)) {
      state.profiles.forEach((p) => { p.active = ov.activeProfiles.includes(p.name); });
    }
  }

  async function toggleBypass() {
    if (state.externalInstall) {
      showToast('Обнаружена сторонняя установка zapret');
      return;
    }
    const target = !(state.bypassOn || state.vpnPaused);
    if (api.connected) {
      try {
        await api.post('set-bypass', { enabled: target });
        await refreshAllFromApi();
      } catch { /* toast already shown */ }
      return;
    }
    state.vpnPaused = false;
    state.bypassOn = target;
    state.activeStrategy = target ? state.selectedStrategy : '';
    state.serviceState = target ? 'running' : 'stopped';
    state.winwsCount = target ? 1 : 0;
    appendAppLog(target ? 'OK' : 'INFO', target ? `Обход включён (${state.selectedStrategy})` : 'Обход остановлен');
    showToast(target ? `Обход включён · ${state.selectedStrategy}` : 'Обход выключен');
    renderDashboard();
  }

  async function toggleTelegram() {
    if (!state.proxyInstalled) {
      if (api.connected && api.hasPost('start-update')) {
        const res = await api.post('start-update', { component: 'proxy' });
        await api.pollOperation(res.operationId, 'Установка прокси…');
        await refreshAllFromApi();
      } else {
        state.proxyInstalled = true;
        showToast('Прокси Telegram установлен');
        renderAll();
      }
      return;
    }
    const target = !state.proxyOn;
    if (api.connected) {
      try {
        await api.post('set-proxy', { enabled: target });
        await refreshAllFromApi();
      } catch { /* toast already shown */ }
      return;
    }
    state.proxyOn = target;
    state.proxyConnected = target;
    appendAppLog(target ? 'OK' : 'INFO', target ? `Прокси Telegram запущен на 127.0.0.1:${state.proxySettings.port}` : 'Прокси Telegram остановлен');
    showToast(target ? 'Прокси Telegram запущен' : 'Прокси Telegram остановлен');
    renderDashboard();
    renderTelegramView();
  }

  async function selectStrategy(name) {
    if (!name) return;
    state.selectedStrategy = name;
    if (api.connected) {
      try {
        await api.post('select-strategy', { name });
        await refreshAllFromApi();
      } catch { /* toast shown */ }
    } else {
      appendAppLog('INFO', `Выбрана стратегия: ${name}`);
      showToast(`Выбрана: ${name}`);
      renderDashboard();
      renderStrategiesView();
    }
  }

  async function applyAndEnableStrategy(name) {
    if (!name) return;
    if (api.connected && api.hasPost('apply-strategy')) {
      try {
        await api.post('apply-strategy', { name });
        await refreshAllFromApi();
        showToast(`Применено и включено: ${name}`);
      } catch { /* toast shown */ }
      return;
    }
    state.selectedStrategy = name;
    state.activeStrategy = name;
    state.bypassOn = true;
    state.vpnPaused = false;
    state.serviceState = 'running';
    state.winwsCount = 1;
    appendAppLog('OK', `Применена стратегия: ${name}`);
    showToast(`Применено и включено: ${name}`);
    renderDashboard();
    renderStrategiesView();
  }

  async function ensureStrategyDetails(name) {
    if (!name || !api.connected || !api.hasPost('strategy-details')) return;
    try {
      const det = await api.post('strategy-details', { name });
      state.strategyDetailsCache[name] = det;
      if (det.favorite && !state.favorites.includes(name)) state.favorites.push(name);
      if (!det.favorite) state.favorites = state.favorites.filter((x) => x !== name);
      renderStrategyInspector();
    } catch { /* ignore */ }
  }

  async function toggleFavoriteStrategy(name) {
    const enabled = !state.favorites.includes(name);
    if (api.connected && api.hasPost('set-favorite')) {
      try {
        await api.post('set-favorite', { name, enabled });
      } catch { return; }
    }
    if (enabled) state.favorites.push(name);
    else state.favorites = state.favorites.filter((x) => x !== name);
    showToast(enabled ? `Добавлено в избранное: ${name}` : `Убрано из избранного: ${name}`);
    renderStrategiesView();
    renderDashboard();
  }

  function togglePinStrategy(name) {
    const idx = state.pinnedStrategies.indexOf(name);
    if (idx !== -1) {
      if (state.pinnedStrategies.length <= 1) {
        showToast('На Обзоре должна остаться хотя бы 1 стратегия');
        return;
      }
      state.pinnedStrategies.splice(idx, 1);
      showToast(`Откреплено с Обзора: ${name}`);
    } else {
      if (state.pinnedStrategies.length >= 4) state.pinnedStrategies.pop();
      state.pinnedStrategies.unshift(name);
      showToast(`Закреплено на Обзоре: ${name}`);
    }
    saveLocalPrefs();
    renderDashboard();
    renderStrategiesView();
  }

  async function handleQuickAction(id) {
    if (id === 'quick-check') {
      if (api.connected && api.hasPost('quick-check')) {
        state.quickCheckRunning = true;
        renderQuickCheckBox();
        try {
          await api.post('quick-check', {});
          pollConnectionCheck();
        } catch {
          state.quickCheckRunning = false;
          renderQuickCheckBox();
        }
      } else {
        state.quickCheckRunning = true;
        renderQuickCheckBox();
        setTimeout(() => {
          state.quickCheckRunning = false;
          state.quickCheckResult = state.bypassOn
            ? { verdict: 'Основные сервисы доступны', working: ['YouTube', 'Discord', 'Cloudflare'], broken: [], notes: 'Отклик в норме (~31 мс).' }
            : { verdict: 'YouTube и Discord не отвечают', working: ['Cloudflare'], broken: ['YouTube', 'Discord'], notes: 'Включите обход или запустите «Починить».' };
          $('cer-foot-check').textContent = `Последняя проверка: сегодня · ${nowTime().slice(0, 5)}`;
          renderQuickCheckBox();
          showToast(state.quickCheckResult.verdict);
        }, 700);
      }
    } else if (id === 'autopick') {
      switchTab('autopick');
    } else if (id === 'updates') {
      switchTab('updates');
      checkUpdatesNow();
    } else if (id === 'diag') {
      switchTab('diagnostics');
      runSystemDiagnostics();
    }
  }

  async function handleRepairClick() {
    if (state.repairing) {
      if (api.connected && api.hasPost('cancel-repair')) {
        await api.post('cancel-repair', {});
      }
      state.repairing = false;
      renderQuickCheckBox();
      showToast('Починка остановлена');
      return;
    }
    if (api.connected && api.hasPost('start-repair')) {
      const res = await api.post('start-repair', {});
      const op = await api.pollOperation(res.operationId, 'Запуск починки…');
      if (op && op.state === 'done') {
        state.repairing = true;
        pollConnectionCheck();
      }
    } else {
      const ok = await confirmDemo('Починить', 'Подобрать рабочую стратегию и включить её?', 'На время проверки обход остановится.', 'Починить');
      if (!ok) return;
      state.repairing = true;
      renderQuickCheckBox();
      setTimeout(() => {
        state.repairing = false;
        state.bypassOn = true;
        state.activeStrategy = state.selectedStrategy;
        state.serviceState = 'running';
        state.winwsCount = 1;
        state.quickCheckResult = { verdict: 'Починка завершена · доступ восстановлен', working: ['YouTube', 'Discord'], broken: [], notes: `Активна стратегия ${state.selectedStrategy}.` };
        renderDashboard();
        showToast('Починка завершена');
      }, 900);
    }
  }

  async function pollConnectionCheck() {
    if (!api.connected || !api.hasGet('connection-check')) return;
    while (true) {
      await new Promise((r) => setTimeout(r, 700));
      try {
        const cc = await api.get('connection-check');
        state.quickCheckRunning = Boolean(cc.running);
        state.repairing = Boolean(cc.repairing);
        if (cc.result) state.quickCheckResult = cc.result;
        renderQuickCheckBox();
        if (!state.quickCheckRunning && !state.repairing) {
          await refreshAllFromApi();
          break;
        }
      } catch { break; }
    }
  }

  async function openProbeTargets() {
    if (api.connected && api.hasPost('open-host-item')) {
      const res = await api.post('open-host-item', { item: 'probe-targets' });
      await api.pollOperation(res.operationId, 'Открытие целей…');
    } else {
      showToast('Свои цели настраиваются в user-targets.txt (в демо-режиме фиксированы)');
    }
  }

  async function startAutopick() {
    const mode = state.autopickDpiMode ? 'dpi' : 'services';
    const services = Array.from(state.autopickSelected);
    if (mode === 'services' && !services.length) {
      showToast('Выберите хотя бы один сервис для проверки');
      return;
    }
    state.autopickRunning = true;
    state.autopickStartedAt = Date.now();
    state.autopickReport = null;
    $('picker-prog').style.width = '8%';
    renderAutopick();

    if (api.connected && api.hasPost('start-autopick')) {
      try {
        const payload = mode === 'dpi' ? { mode: 'dpi' } : { mode: 'services', services };
        if (mode === 'services' && api.hasExt('adaptive-autopick') && state.autopickAdaptive) {
          payload.adaptive = true;
        }
        await api.post('start-autopick', payload);
        pollAutopickLoop();
      } catch {
        state.autopickRunning = false;
        renderAutopick();
      }
      return;
    }

    // Demo simulation
    const scores = [
      { name: 'baseline', baseline: true, servicesLabel: '0 из 3', ok: 1, error: 6, blocked: 'SNI / TLS', medianMs: 240 },
    ];
    const candidates = ['general (ALT)', 'general (FAKE TLS AUTO)', 'general (ALT2)', 'general (SIMPLE FAKE)'];
    let idx = 0;
    const timer = setInterval(() => {
      if (!state.autopickRunning) { clearInterval(timer); return; }
      const s = candidates[idx];
      const ok = idx === 0 ? 9 : (idx === 1 ? 8 : 6);
      const err = 9 - ok;
      scores.push({
        name: s,
        servicesLabel: err === 0 ? 'Все (3/3)' : '2 из 3',
        ok,
        error: err,
        blocked: err === 0 ? 'нет' : 'Discord Voice',
        medianMs: 26 + idx * 7,
      });
      idx++;
      $('picker-prog').style.width = `${Math.round((idx / candidates.length) * 100)}%`;
      state.autopickReport = { mode, cancelled: false, best: 'general (ALT)', scores, uncovered: [] };
      renderAutopick();
      if (idx >= candidates.length) {
        clearInterval(timer);
        state.autopickRunning = false;
        state.autopickCanResume = false;
        if (state.appSettings.autopickStopEarly) applyAndEnableStrategy('general (ALT)');
        renderAutopick();
        showToast('Подбор завершён: лучшая general (ALT)');
      }
    }, 650);
  }

  async function pollAutopickLoop() {
    while (api.connected && state.autopickRunning) {
      await new Promise((r) => setTimeout(r, 700));
      try {
        const res = await api.get('autopick');
        state.autopickRunning = Boolean(res.running);
        state.autopickPreparing = Boolean(res.preparing);
        state.autopickProgress = res.progress || '';
        state.autopickReport = res.report || null;
        renderAutopick();
        if (!state.autopickRunning && !state.autopickPreparing) {
          await refreshAllFromApi();
          break;
        }
      } catch { break; }
    }
  }

  async function refreshActiveListFromApi() {
    if (api.connected && api.hasPost('read-list')) {
      try {
        const res = await api.post('read-list', { id: state.activeListId });
        state.listSavedEntries[state.activeListId] = res.entries || [];
        state.listDraftEntries = [...(res.entries || [])];
        state.listInvalidLines = res.invalidCount ? [`Строк с ошибкой: ${res.invalidCount}`] : [];
        state.listDirty = false;
      } catch { /* toast shown */ }
    } else {
      state.listDraftEntries = [...(state.listSavedEntries[state.activeListId] || [])];
      state.listInvalidLines = [];
      state.listDirty = false;
    }
    renderListsView();
  }

  function switchListType(listId) {
    state.activeListId = listId;
    refreshActiveListFromApi();
  }

  async function saveActiveList() {
    if (state.listViewMode === 'text') {
      await parseTextListBuffer();
      if (state.listInvalidLines.length) {
        showToast('Исправьте некорректные строки перед сохранением');
        return;
      }
    }
    if (api.connected && api.hasPost('save-list')) {
      try {
        const res = await api.post('save-list', { id: state.activeListId, entries: state.listDraftEntries });
        state.listSavedEntries[state.activeListId] = res.entries || [];
        state.listDraftEntries = [...(res.entries || [])];
        state.listDirty = false;
        showToast('Список сохранён');
      } catch { /* toast shown */ }
    } else {
      state.listSavedEntries[state.activeListId] = [...state.listDraftEntries];
      state.listDirty = false;
      showToast('Список сохранён');
    }
    renderListsView();
  }

  async function parseTextListBuffer() {
    const raw = $('list-raw-textarea').value || '';
    if (api.connected && api.hasPost('parse-list')) {
      try {
        const res = await api.post('parse-list', { id: state.activeListId, text: raw });
        state.listDraftEntries = res.entries || [];
        state.listInvalidLines = res.invalid || [];
      } catch { /* ignore */ }
    } else {
      const lines = raw.split(/\r?\n/).map((l) => l.trim()).filter((l) => l && !l.startsWith('#'));
      state.listDraftEntries = [...new Set(lines)];
      state.listInvalidLines = [];
    }
    state.listDirty = true;
    renderListsView();
  }

  async function openCatalogModal() {
    openModal('catalog-modal');
    renderCatalogModal();
    if (api.connected && api.hasPost('refresh-list-catalog')) {
      try {
        await api.post('refresh-list-catalog', {});
        while (true) {
          await new Promise((r) => setTimeout(r, 500));
          const st = await api.get('list-catalog');
          if (!st.running) {
            state.catalogLists = st.lists || [];
            renderCatalogModal();
            break;
          }
        }
      } catch { /* ignore */ }
    } else if (!state.catalogLists.length) {
      state.catalogLists = [
        { id: 'discord-voice', title: 'Discord Voice & Media', author: 'Flowseal', target: 'list-general-user.txt', entries: ['discord.gg', 'discordapp.com', 'discord.media'] },
        { id: 'youtube-cdn', title: 'YouTube & Googlevideo', author: 'community', target: 'list-general-user.txt', entries: ['youtu.be', 'googlevideo.com', 'ytimg.com', 'ggpht.com'] },
        { id: 'ru-banks', title: 'Банки РФ (исключения)', author: 'community', target: 'list-exclude-user.txt', entries: ['sberbank.ru', 'tbank.ru', 'alfabank.ru'] },
      ];
      renderCatalogModal();
    }
  }

  async function fetchCatalogEntryPreview(entry) {
    state.catalogSelectedId = entry.id;
    if (api.connected && api.hasPost('fetch-catalog-list')) {
      try {
        await api.post('fetch-catalog-list', { id: entry.id });
        while (true) {
          await new Promise((r) => setTimeout(r, 500));
          const st = await api.get('list-catalog');
          if (!st.running) {
            state.catalogPreview = { ...entry, target: st.target || entry.target, entries: st.entries || [] };
            break;
          }
        }
      } catch { /* ignore */ }
    } else {
      state.catalogPreview = entry;
    }
    renderCatalogModal();
  }

  async function toggleAiDns() {
    if (!state.aiDns.readable) {
      showToast('hosts недоступен — нужны права администратора');
      return;
    }
    const wanted = !state.aiDns.enabled;
    if (api.connected && api.hasPost('set-ai-dns')) {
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
        await refreshAllFromApi();
      }
      return;
    }
    state.aiDns.enabled = wanted;
    state.aiDns.entries = wanted ? 18 : 0;
    state.aiDns.reached = wanted ? ['chatgpt.com', 'claude.ai', 'gemini.google.com'] : [];
    renderDashboard();
    showToast(wanted ? 'AI DNS включён (демо)' : 'AI DNS отключён (демо)');
  }

  async function setYoutubeWsMode(mode) {
    if (mode === state.youtubeWs.mode) return;
    if (api.connected && api.hasPost('set-youtube-ws')) {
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
        renderDashboard();
      }
      return;
    }
    state.youtubeWs.mode = mode;
    renderDashboard();
    showToast(state.bypassOn ? `YouTube WS: ${mode}. Перезапустите обход для применения` : `YouTube WS: ${mode}`);
  }

  async function addGamingPreset(presetName) {
    if (api.connected && api.hasPost('add-gaming-profile')) {
      setBusy(true, `Добавление профиля «${presetName}»…`);
      try {
        const res = await api.post('add-gaming-profile', { name: presetName });
        await refreshProfilesFromApi();
        state.selectedProfileName = (res && res.name) || presetName;
        renderProfilesView();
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
    renderProfilesView();
    showToast(`Профиль «${presetName}» добавлен (включается отдельно)`);
  }

  async function refreshProfilesFromApi() {
    if (api.connected) {
      try {
        if (api.hasGet('profiles')) {
          const pr = await api.get('profiles');
          state.profiles = pr.profiles || [];
        }
        if (api.hasGet('record-apps')) {
          const ra = await api.get('record-apps');
          state.recordApps = ra.apps || [];
        }
        if (api.hasGet('profile-record')) {
          state.recordState = await api.get('profile-record');
        }
      } catch { /* ignore */ }
    }
    renderProfilesView();
  }

  async function openProfileEditor(profileName) {
    let data = { name: '', exe: '', addresses: [], tcpPorts: [443], udpPorts: [], autoStart: false, create: true };
    if (profileName) {
      if (api.connected && api.hasPost('read-profile')) {
        try {
          const rp = await api.post('read-profile', { name: profileName });
          data = { ...rp, create: false };
        } catch { return; }
      } else {
        const local = state.profiles.find((p) => p.name === profileName);
        if (local) data = { ...local, create: false };
      }
    }
    state.editingProfile = data;
    $('prof-edit-title').textContent = data.create ? 'Новый профиль' : `Редактор: ${data.name}`;
    $('pe-name').value = data.name || '';
    $('pe-name').disabled = !data.create;
    $('pe-exe').value = data.exe || (data.hasApplication ? 'Приложение привязано' : '');
    $('pe-addresses').value = (data.addresses || []).join('\n');
    $('pe-tcp').value = formatPortsCompact(data.tcpPorts || []);
    $('pe-udp').value = formatPortsCompact(data.udpPorts || []);
    $('pe-autostart').checked = Boolean(data.autoStart);
    $('btn-pe-choose-exe').disabled = data.create;
    openModal('profile-editor-modal');
  }

  async function saveProfileEditor() {
    const ep = state.editingProfile;
    if (!ep) return;
    const name = $('pe-name').value.trim();
    if (!name) { showToast('Укажите название профиля'); return; }
    const addresses = $('pe-addresses').value.split(/[\r\n,;\s]+/).map((s) => s.trim()).filter(Boolean);
    if (!addresses.length) { showToast('Укажите хотя бы один IP-адрес или CIDR'); return; }
    let tcpPorts = [];
    let udpPorts = [];
    try {
      tcpPorts = parsePortsInput($('pe-tcp').value);
      udpPorts = parsePortsInput($('pe-udp').value);
    } catch (e) {
      showToast(e.message);
      return;
    }
    if (!tcpPorts.length && !udpPorts.length) { showToast('Укажите хотя бы один TCP- или UDP-порт'); return; }

    const payload = {
      name,
      addresses,
      tcpPorts,
      udpPorts,
      autoStart: $('pe-autostart').checked,
      create: Boolean(ep.create),
    };

    if (api.connected && api.hasPost('save-profile')) {
      try {
        await api.post('save-profile', payload);
        closeModal('profile-editor-modal');
        await refreshProfilesFromApi();
        state.selectedProfileName = name;
        renderProfilesView();
        showToast('Профиль сохранён');
      } catch { /* toast shown */ }
    } else {
      const summary = `${addresses.length} адр. · TCP ${tcpPorts.length} · UDP ${udpPorts.length}`;
      if (ep.create) {
        state.profiles.push({ ...payload, active: false, empty: false, summary, exe: ep.exe || '' });
      } else {
        const idx = state.profiles.findIndex((p) => p.name === name);
        if (idx >= 0) state.profiles[idx] = { ...state.profiles[idx], ...payload, summary };
      }
      state.selectedProfileName = name;
      closeModal('profile-editor-modal');
      renderProfilesView();
      showToast('Профиль сохранён');
    }
  }

  async function refreshProxySettingsFromApi() {
    if (api.connected && api.hasGet('proxy-settings')) {
      try {
        const res = await api.get('proxy-settings');
        if (res && res.values) state.proxySettings = Object.assign({}, DEMO_PROXY_DEFAULTS, res.values);
      } catch { /* ignore */ }
    }
    renderTelegramView();
  }

  async function saveProxySettingsFromUi() {
    const parseDomainList = (s) => String(s || '').split(/[,\s]+/).map((x) => x.trim().toLowerCase()).filter(Boolean);
    const parseDcList = (s) => String(s || '').split(/\r?\n/).map((x) => x.trim()).filter(Boolean);

    const values = {
      port: Math.min(65535, Math.max(1024, parseInt($('tg-set-port').value, 10) || 1443)),
      buf_kb: Math.min(4096, Math.max(4, parseInt($('tg-set-buf').value, 10) || 256)),
      pool_size: Math.min(64, Math.max(0, parseInt($('tg-set-pool').value, 10) || 4)),
      log_max_mb: Math.min(100, Math.max(1, parseInt($('tg-set-logmb').value, 10) || 5)),
      dc_ip: parseDcList($('tg-set-dcip').value),
      cfproxy: $('tg-sw-cfproxy').classList.contains('on'),
      h2: $('tg-sw-h2').classList.contains('on'),
      no_secure: $('tg-sw-nosecure').classList.contains('on'),
      cfproxy_user_domain_enabled: $('tg-sw-owndomain').classList.contains('on'),
      cfproxy_user_domain: parseDomainList($('tg-set-owndomains').value),
      cfproxy_worker_enabled: $('tg-sw-worker').classList.contains('on'),
      cfproxy_worker_domain: parseDomainList($('tg-set-workerdomains').value),
      verbose: $('tg-sw-verbose').classList.contains('on'),
    };

    if (api.connected && api.hasPost('set-proxy-settings')) {
      try {
        const res = await api.post('set-proxy-settings', { values });
        if (res && res.values) state.proxySettings = res.values;
        showToast('Настройки прокси сохранены');
      } catch { /* toast shown */ }
    } else {
      state.proxySettings = values;
      showToast('Настройки прокси сохранены');
    }
    renderTelegramView();
  }

  async function runSystemDiagnostics() {
    state.diagRunning = true;
    renderDiagnosticsView();
    if (api.connected && api.hasPost('run-diagnostics')) {
      try {
        await api.post('run-diagnostics', {});
        while (api.connected) {
          await new Promise((r) => setTimeout(r, 600));
          const d = await api.get('diagnostics');
          state.diagRunning = Boolean(d.running);
          state.diagFindings = d.findings || [];
          renderDiagnosticsView();
          if (!state.diagRunning) break;
        }
      } catch {
        state.diagRunning = false;
        renderDiagnosticsView();
      }
      return;
    }

    setTimeout(() => {
      state.diagRunning = false;
      state.diagFindings = [
        { id: 'bfe', severity: 'ok', title: 'Служба BFE (Base Filtering Engine) работает' },
        { id: 'windivert', severity: 'ok', title: 'Драйвер WinDivert 2.2 подписан и активен' },
        ...(state.bypassOn ? [{ id: 'yt', severity: 'ok', title: 'YouTube и Discord отвечают штатно' }] : [{ id: 'off', severity: 'warning', title: 'Обход сейчас выключен', detail: 'Включите обход на «Обзоре» для проверки фильтрации.', fixLabel: 'Перейти к Обзору' }]),
      ];
      renderDiagnosticsView();
      showToast('Проверка системы завершена');
    }, 650);
  }

  async function handleDiagnosticFix(finding) {
    if (!api.connected) {
      switchTab('dashboard');
      return;
    }
    await api.delegateNative('repair');
  }

  async function runNetworkAction(action) {
    const host = ($('net-diag-host').value || '').trim();
    if (api.connected && api.hasPost('run-network-diagnostics')) {
      state.netDiagRunning = true;
      try {
        await api.post('run-network-diagnostics', host ? { action, host } : { action });
        while (api.connected) {
          await new Promise((r) => setTimeout(r, 600));
          const nd = await api.get('network-diagnostics');
          state.netDiagRunning = Boolean(nd.running);
          state.netDiagText = nd.text || nd.output || '';
          renderDiagnosticsView();
          if (!state.netDiagRunning) break;
        }
      } catch {
        state.netDiagRunning = false;
      }
      return;
    }

    const target = host || 'youtube.com';
    const outputs = {
      'flush-dns': `[${nowTime()}] Кэш DNS Windows успешно сброшен (ipconfig /flushdns).`,
      dns: `[${nowTime()}] DNS ${target}: системный 192.168.1.1 → 142.250.74.46 (подмены не выявлено).`,
      connection: `[${nowTime()}] Проверка ${target}: TCP handshake OK (28 мс), TLS 1.3 OK.`,
      trace: `[${nowTime()}] Трассировка ${target}:\n  1  1 ms  192.168.1.1\n  2  6 ms  isp-gw.net\n  3 28 ms  edge-node`,
      mtu: `[${nowTime()}] Проверка MTU до ${target}: 1472 байт без фрагментации (MTU 1500 OK).`,
    };
    state.netDiagText = outputs[action] || 'Готово';
    renderDiagnosticsView();
  }

  async function refreshUpdatesAndMaintenance() {
    if (api.connected) {
      try {
        if (api.hasGet('updates')) {
          const u = await api.get('updates');
          state.updatesChecking = Boolean(u.checking);
          state.stagedVersion = u.stagedVersion || null;
          state.updatesAvailable = u.updates || [];
        }
        if (api.hasGet('maintenance')) {
          state.maintenance = Object.assign(state.maintenance, await api.get('maintenance'));
        }
      } catch { /* ignore */ }
    }
    renderUpdatesView();
  }

  async function checkUpdatesNow() {
    if (api.connected && api.hasPost('check-updates')) {
      try {
        await api.post('check-updates', {});
        while (api.connected) {
          await new Promise((r) => setTimeout(r, 600));
          const u = await api.get('updates');
          state.updatesChecking = Boolean(u.checking);
          state.stagedVersion = u.stagedVersion || null;
          state.updatesAvailable = u.updates || [];
          renderUpdatesView();
          renderDashboard();
          if (!state.updatesChecking) break;
        }
        showToast(state.updatesAvailable.length ? 'Найдены обновления' : 'Обновлений нет');
      } catch { /* toast shown */ }
    } else {
      showToast('Проверка завершена: установлены актуальные версии');
      renderUpdatesView();
    }
  }

  async function refreshSettingsFromApi() {
    if (api.connected) {
      try {
        if (api.hasGet('system-settings')) {
          state.systemSettings = Object.assign(state.systemSettings, await api.get('system-settings'));
        }
        if (api.hasGet('app-settings')) {
          state.appSettings = Object.assign(state.appSettings, await api.get('app-settings'));
        }
        if (api.hasGet('fake-packets')) {
          state.fakePackets = await api.get('fake-packets');
        }
      } catch { /* ignore */ }
    }
    renderSettingsView();
  }

  async function saveAppSettingsPatch(patch) {
    Object.assign(state.appSettings, patch);
    if (api.connected && api.hasPost('set-app-settings')) {
      try {
        state.appSettings = Object.assign(state.appSettings, await api.post('set-app-settings', { values: patch }));
      } catch { /* toast shown */ }
    }
    renderDashboard();
    renderSettingsView();
  }

  async function saveAppearancePatch(patch) {
    if ('theme' in patch) {
      state.appTheme = patch.theme;
      state.colorMode = resolveColorMode(state.appTheme);
      saveLocalPrefs();
    }
    if ('cardStyle' in patch) state.cardStyle = patch.cardStyle;
    if ('animations' in patch) state.animations = patch.animations;
    if ('smoothPages' in patch) state.smoothPages = patch.smoothPages;
    if ('floatingToasts' in patch) state.floatingToasts = patch.floatingToasts;
    applyVisualTokens(true);
    saveLocalPrefs();

    if (api.connected && api.hasPost('set-appearance')) {
      try {
        await api.post('set-appearance', { values: patch });
      } catch { /* ignore */ }
    }
    renderSettingsView();
  }

  async function refreshLogsFromApi() {
    if (api.connected && api.hasPost('read-logs')) {
      try {
        const res = await api.post('read-logs', { source: state.logSource, limit: 400 });
        state.logs[state.logSource] = res.lines || [];
      } catch { /* ignore */ }
    }
    renderLogs();
  }

  /* =========================================================================
     15. EVENT WIRING
     ========================================================================= */
  function wireEvents() {
    // Topbar visual switchers
    const toggleShell = () => {
      state.shellStyle = state.shellStyle === 'ceramic' ? 'titanium' : 'ceramic';
      applyVisualTokens(true);
      saveLocalPrefs();
      requestAnimationFrame(layoutTopTabsPriority);
      showToast(`Стиль: ${state.shellStyle === 'ceramic' ? 'Матовая Керамика' : 'Швейцарский Титан'}`);
    };
    const toggleColorMode = () => {
      const next = state.colorMode === 'light' ? 'dark' : 'light';
      saveAppearancePatch({ theme: next });
      showToast(`${state.shellStyle === 'ceramic' ? 'Керамика' : 'Титан'} · ${next === 'dark' ? 'Тёмная' : 'Светлая'}`);
    };

    $('btn-switch-theme').addEventListener('click', toggleShell);
    $('btn-mini-theme').addEventListener('click', toggleShell);
    $('btn-switch-mode').addEventListener('click', toggleColorMode);
    $('btn-mini-mode').addEventListener('click', toggleColorMode);

    document.querySelectorAll('.swatch').forEach((sw) => {
      sw.addEventListener('click', () => {
        state.accent = Number(sw.dataset.acc);
        applyVisualTokens(false);
        saveLocalPrefs();
        $('swatch-host').classList.remove('open');
        $('btn-swatch-pop').setAttribute('aria-expanded', 'false');
      });
    });

    $('btn-swatch-pop').addEventListener('click', (e) => {
      e.stopPropagation();
      const host = $('swatch-host');
      const open = !host.classList.contains('open');
      host.classList.toggle('open', open);
      $('btn-swatch-pop').setAttribute('aria-expanded', String(open));
    });

    $('btn-github').addEventListener('click', () => showExternalLink('ZapretXmel на GitHub', REPO_URL));
    $('btn-mini-toggle').addEventListener('click', () => setMiniMode(true));
    $('btn-mini-expand').addEventListener('click', () => setMiniMode(false));
    $('btn-win-min').addEventListener('click', () => showToast('Окно свёрнуто в трей (демо)'));
    $('btn-win-close').addEventListener('click', () => showToast('В WebView2 закрытие управляется окном ZapretXmel'));

    // Banners
    $('btn-banner-updates').addEventListener('click', () => switchTab('updates'));
    $('btn-banner-dismiss').addEventListener('click', () => { state.updateBannerDismissed = true; renderDashboard(); });
    $('btn-ext-diag').addEventListener('click', () => switchTab('diagnostics'));

    // Dashboard controls
    [$('cer-bypass-btn'), $('tit-bypass-btn'), $('mini-bypass-btn')].forEach((b) => b.addEventListener('click', toggleBypass));
    [$('cer-tg-btn'), $('tit-tg-btn'), $('mini-tg-btn')].forEach((b) => b.addEventListener('click', toggleTelegram));
    [$('cer-ai-dns-btn'), $('tit-ai-dns-btn')].forEach((b) => { if (b) b.addEventListener('click', toggleAiDns); });
    if ($('chk-autopick-adaptive')) {
      $('chk-autopick-adaptive').addEventListener('change', (e) => {
        state.autopickAdaptive = e.target.checked;
      });
    }
    [$('cer-apply-selected'), $('tit-apply-selected')].forEach((b) => b.addEventListener('click', () => applyAndEnableStrategy(state.selectedStrategy)));
    [$('cer-btn-repair'), $('tit-btn-repair')].forEach((b) => b.addEventListener('click', handleRepairClick));

    [$('cer-sw-vpn-pause'), $('tit-sw-vpn-pause')].forEach((sw) => {
      sw.addEventListener('click', () => saveAppSettingsPatch({ pauseForVpn: !state.appSettings.pauseForVpn }));
    });
    [$('cer-vpn-target'), $('tit-vpn-target')].forEach((sel) => {
      sel.addEventListener('change', async () => {
        const val = sel.value;
        if (val === 'current') return;
        const payload = val === 'auto'
          ? { kind: 'auto' }
          : val === 'application'
            ? { kind: 'application' }
            : { kind: 'adapter', adapter: val.slice(8) };

        if (api.connected && api.hasPost('set-vpn-target')) {
          try {
            const res = await api.post('set-vpn-target', payload);
            const op = await api.pollOperation(res.operationId, 'Настройка цели VPN…');
            if (op && op.target) state.vpnTargetCurrent = op.target;
            await refreshAllFromApi();
          } catch { /* toast shown */ }
        } else {
          state.vpnTargetCurrent = payload.kind === 'auto' ? 'Автоопределение' : (payload.adapter || 'vpn-client.exe');
          renderDashboard();
          showToast(`Цель VPN: ${state.vpnTargetCurrent}`);
        }
      });
    });

    // All Strategies modal
    [$('cer-open-all-strats'), $('tit-open-all-strats')].forEach((b) => {
      b.addEventListener('click', () => {
        $('modal-strat-search').value = '';
        renderStrategyModal();
        openModal('strat-modal');
        setTimeout(() => $('modal-strat-search').focus(), 40);
      });
    });
    $('modal-strat-search').addEventListener('input', renderStrategyModal);
    $('btn-modal-go-tab').addEventListener('click', () => { closeModal('strat-modal'); switchTab('strategies'); });

    // Strategies view
    $('strat-search').addEventListener('input', renderStrategiesView);
    document.querySelectorAll('#strat-cat-pills .fpill').forEach((p) => {
      p.addEventListener('click', () => {
        state.strategyFilterCat = p.dataset.cat;
        document.querySelectorAll('#strat-cat-pills .fpill').forEach((x) => x.classList.toggle('active', x === p));
        renderStrategiesView();
      });
    });
    $('btn-insp-fav').addEventListener('click', () => toggleFavoriteStrategy(state.inspectedStrategy));
    $('btn-insp-pin').addEventListener('click', () => togglePinStrategy(state.inspectedStrategy));
    $('btn-insp-select').addEventListener('click', () => selectStrategy(state.inspectedStrategy));
    $('btn-insp-apply').addEventListener('click', () => applyAndEnableStrategy(state.inspectedStrategy));

    $('btn-strat-import').addEventListener('click', async () => {
      if (api.connected && api.hasPost('import-strategy')) {
        const res = await api.post('import-strategy', {});
        const op = await api.pollOperation(res.operationId, 'Импорт стратегии…');
        if (op && op.state === 'done') await refreshAllFromApi();
      } else {
        const name = `custom (${state.strategies.length + 1})`;
        state.strategies.push(name);
        state.inspectedStrategy = name;
        renderStrategiesView();
        showToast(`Добавлена стратегия: ${name}`);
      }
    });
    $('btn-strat-dup').addEventListener('click', async () => {
      const target = state.inspectedStrategy;
      if (api.connected && api.hasPost('duplicate-strategy')) {
        const res = await api.post('duplicate-strategy', { name: target });
        await refreshAllFromApi();
        state.inspectedStrategy = res.name || target;
        renderStrategiesView();
        showToast(`Создана копия: ${state.inspectedStrategy}`);
      } else {
        const copyName = `${target} — копия`;
        state.strategies.push(copyName);
        state.inspectedStrategy = copyName;
        renderStrategiesView();
        showToast(`Создана копия: ${copyName}`);
      }
    });
    $('btn-strat-check').addEventListener('click', async () => {
      if (api.connected && api.hasPost('check-strategies')) {
        await api.post('check-strategies', {});
        showToast('Проверка запускаемости стратегий запущена');
      } else {
        state.strategies.forEach((s) => { state.strategyCheckPassed[s] = true; });
        renderStrategiesView();
        showToast('Все стратегии проходят проверку запуска');
      }
    });

    // Autopick
    $('btn-autopick-help').addEventListener('click', () => openModal('autopick-help-modal'));
    $('chk-autopick-early').addEventListener('change', (e) => saveAppSettingsPatch({ autopickStopEarly: e.target.checked }));
    $('btn-autopick-start').addEventListener('click', startAutopick);
    $('btn-autopick-cancel').addEventListener('click', async () => {
      if (api.connected && api.hasPost('cancel-autopick')) await api.post('cancel-autopick', {});
      state.autopickRunning = false;
      state.autopickCanResume = true;
      renderAutopick();
      showToast('Подбор остановлен');
    });
    $('btn-autopick-resume').addEventListener('click', startAutopick);
    $('btn-autopick-apply').addEventListener('click', async () => {
      if (api.connected && api.hasPost('apply-autopick')) {
        await api.post('apply-autopick', {});
        await refreshAllFromApi();
      } else if (state.autopickReport?.best) {
        await applyAndEnableStrategy(state.autopickReport.best);
      }
    });
    $('btn-autopick-merge').addEventListener('click', async () => {
      if (api.connected && api.hasPost('merge-strategies')) {
        await api.post('merge-strategies', {});
        showToast('Сборка комбинированной стратегии запущена');
      } else {
        const merged = 'general (MERGED)';
        if (!state.strategies.includes(merged)) state.strategies.unshift(merged);
        await applyAndEnableStrategy(merged);
      }
    });
    $('btn-verdict-add-list').addEventListener('click', () => switchTab('lists'));

    // Lists
    document.querySelectorAll('#list-view-seg .seg-btn').forEach((b) => {
      b.addEventListener('click', async () => {
        if (state.listViewMode === 'text' && b.dataset.listMode === 'tags') {
          await parseTextListBuffer();
        }
        state.listViewMode = b.dataset.listMode;
        renderListsView();
      });
    });
    $('list-raw-textarea').addEventListener('input', () => { state.listDirty = true; $('list-dirty-note').textContent = 'Есть несохранённые изменения'; $('btn-list-save').disabled = false; $('btn-list-revert').disabled = false; });
    $('btn-add-domain').addEventListener('click', () => {
      const inp = $('new-domain-input');
      const v = inp.value.trim().toLowerCase();
      if (!v) return;
      if (!state.listDraftEntries.includes(v)) {
        state.listDraftEntries.unshift(v);
        state.listDirty = true;
        renderListsView();
      }
      inp.value = '';
    });
    $('new-domain-input').addEventListener('keydown', (e) => { if (e.key === 'Enter') $('btn-add-domain').click(); });
    $('btn-list-save').addEventListener('click', saveActiveList);
    $('btn-list-revert').addEventListener('click', () => {
      state.listDraftEntries = [...(state.listSavedEntries[state.activeListId] || [])];
      state.listInvalidLines = [];
      state.listDirty = false;
      renderListsView();
    });

    // Lists File dropdown & Catalog
    $('btn-lists-file-menu').addEventListener('click', (e) => {
      e.stopPropagation();
      const menu = $('lists-file-dropdown');
      const open = menu.hidden;
      menu.hidden = !open;
      $('btn-lists-file-menu').setAttribute('aria-expanded', String(open));
    });
    document.querySelectorAll('[data-list-file]').forEach((item) => {
      item.addEventListener('click', async () => {
        $('lists-file-dropdown').hidden = true;
        const act = item.dataset.listFile;
        if (act === 'native') {
          if (!(await api.delegateNative('import-list'))) showToast('Импорт из другой папки доступен в окне ZapretXmel');
          return;
        }
        if (api.connected && api.hasPost('transfer-list')) {
          const res = await api.post('transfer-list', { id: state.activeListId, direction: act });
          const op = await api.pollOperation(res.operationId, act === 'export' ? 'Сохранение списка…' : 'Чтение файла…');
          if (op && op.state === 'done') {
            if (act === 'import' && Array.isArray(op.entries)) {
              state.listDraftEntries = [...new Set([...op.entries, ...state.listDraftEntries])];
              state.listInvalidLines = op.invalid || [];
              state.listDirty = true;
              renderListsView();
            }
            showToast(act === 'export' ? `Сохранено записей: ${op.count}` : 'Записи добавлены из файла — нажмите «Сохранить»');
          }
        } else {
          showToast(act === 'export' ? `Список ${state.activeListId} готов к экспорту` : 'В демо-режиме выберите список в Каталоге сообщества');
        }
      });
    });

    $('btn-lists-catalog').addEventListener('click', openCatalogModal);
    $('btn-catalog-refresh').addEventListener('click', openCatalogModal);
    $('btn-catalog-add').addEventListener('click', () => {
      const prev = state.catalogPreview;
      if (!prev) return;
      state.activeListId = prev.target || state.activeListId;
      const merged = [...new Set([...(state.listSavedEntries[state.activeListId] || []), ...(prev.entries || [])])];
      state.listDraftEntries = merged;
      state.listDirty = true;
      closeModal('catalog-modal');
      renderListsView();
      showToast('Записи добавлены в черновик — нажмите «Сохранить»');
    });

    // Profiles
    $('btn-profiles-help').addEventListener('click', () => openModal('profiles-help-modal'));
    $('btn-record-refresh').addEventListener('click', refreshProfilesFromApi);
    $('spin-minhits-dec').addEventListener('click', () => {
      const i = $('spin-minhits-val');
      i.value = String(Math.max(1, (parseInt(i.value, 10) || 2) - 1));
    });
    $('spin-minhits-inc').addEventListener('click', () => {
      const i = $('spin-minhits-val');
      i.value = String(Math.min(20, (parseInt(i.value, 10) || 2) + 1));
    });
    $('btn-record-start').addEventListener('click', async () => {
      const appId = $('record-app-select').value;
      if (!appId) { showToast('Выберите приложение из списка'); return; }
      if (api.connected && api.hasPost('start-profile-record')) {
        const res = await api.post('start-profile-record', { id: appId });
        const op = await api.pollOperation(res.operationId, 'Подготовка записи…');
        if (op && op.state === 'done') {
          state.recordState = { running: true, hasRecording: true, points: 0, error: '' };
          renderProfilesView();
          const pollRec = setInterval(async () => {
            if (!api.connected || !state.recordState.hasRecording) { clearInterval(pollRec); return; }
            state.recordState = await api.get('profile-record');
            renderProfilesView();
          }, 1000);
        }
      } else {
        state.recordState = { running: true, hasRecording: true, points: 3, error: '' };
        renderProfilesView();
      }
    });
    $('btn-record-cancel').addEventListener('click', async () => {
      if (api.connected && api.hasPost('cancel-profile-record')) await api.post('cancel-profile-record', {});
      state.recordState = { running: false, hasRecording: false, points: 0, error: '' };
      renderProfilesView();
    });
    $('btn-record-save').addEventListener('click', async () => {
      const name = $('record-profile-name').value.trim();
      const minHits = Math.min(20, Math.max(1, parseInt($('spin-minhits-val').value, 10) || 2));
      if (!name) { showToast('Введите название профиля'); return; }
      if (api.connected && api.hasPost('save-profile-record')) {
        try {
          await api.post('save-profile-record', { name, minHits });
          $('record-profile-name').value = '';
          await refreshProfilesFromApi();
          showToast(`Профиль «${name}» сохранён`);
        } catch { /* toast shown */ }
      } else {
        state.profiles.push({ name, active: false, autoStart: true, empty: false, summary: `Записано (minHits ${minHits})`, exe: 'recorded.exe', addresses: ['104.16.0.0/12'], tcpPorts: [443], udpPorts: [443] });
        state.recordState = { running: false, hasRecording: false, points: 0, error: '' };
        state.selectedProfileName = name;
        $('record-profile-name').value = '';
        renderProfilesView();
        showToast(`Профиль «${name}» сохранён`);
      }
    });

    $('btn-profile-new').addEventListener('click', () => openProfileEditor(null));
    $('btn-prof-edit').addEventListener('click', () => openProfileEditor(state.selectedProfileName));
    $('btn-prof-toggle').addEventListener('click', async () => {
      const sel = state.profiles.find((p) => p.name === state.selectedProfileName);
      if (!sel) return;
      if (api.connected && api.hasPost('set-profile')) {
        try {
          await api.post('set-profile', { name: sel.name, enabled: !sel.active });
          await refreshProfilesFromApi();
        } catch { /* toast shown */ }
      } else {
        sel.active = !sel.active;
        renderProfilesView();
        renderDashboard();
      }
    });
    $('btn-prof-delete').addEventListener('click', async () => {
      const name = state.selectedProfileName;
      if (!name) return;
      if (api.connected && api.hasPost('remove-profile')) {
        const res = await api.post('remove-profile', { name });
        const op = await api.pollOperation(res.operationId, 'Удаление профиля…');
        if (op && op.state === 'done') await refreshProfilesFromApi();
      } else if (await confirmDemo('Удалить профиль', `Удалить профиль «${name}»?`, 'Вернуть его можно только новой записью.', 'Удалить', true)) {
        state.profiles = state.profiles.filter((p) => p.name !== name);
        state.selectedProfileName = state.profiles[0]?.name || '';
        renderProfilesView();
      }
    });
    $('prof-det-autostart').addEventListener('change', async (e) => {
      const sel = state.profiles.find((p) => p.name === state.selectedProfileName);
      if (!sel) return;
      if (api.connected && api.hasPost('read-profile') && api.hasPost('save-profile')) {
        const rp = await api.post('read-profile', { name: sel.name });
        await api.post('save-profile', { ...rp, autoStart: e.target.checked });
        await refreshProfilesFromApi();
      } else {
        sel.autoStart = e.target.checked;
      }
    });
    $('btn-pe-choose-exe').addEventListener('click', async () => {
      if (!state.editingProfile || state.editingProfile.create) return;
      if (api.connected && api.hasPost('choose-profile-application')) {
        const res = await api.post('choose-profile-application', { name: state.editingProfile.name });
        const op = await api.pollOperation(res.operationId, 'Выбор приложения…');
        if (op && op.state === 'done' && op.profile) {
          $('pe-exe').value = op.profile.hasApplication ? 'Приложение привязано' : '';
          await refreshProfilesFromApi();
        }
      } else {
        $('pe-exe').value = 'C:\\Program Files\\App\\app.exe';
      }
    });
    $('btn-pe-save').addEventListener('click', saveProfileEditor);

    // Telegram
    document.querySelectorAll('#tg-subtabs .seg-btn').forEach((b) => {
      b.addEventListener('click', () => { state.proxySubTab = b.dataset.tgTab; renderTelegramView(); });
    });
    $('btn-tg-install').addEventListener('click', toggleTelegram);
    $('btn-tg-tab-toggle').addEventListener('click', toggleTelegram);
    $('btn-tg-notls-restart').addEventListener('click', async () => {
      $('tg-sw-nosecure').classList.add('on');
      await saveProxySettingsFromUi();
      state.proxyStuck = false;
      renderTelegramView();
    });
    $('btn-tg-open-link').addEventListener('click', async () => {
      if (api.connected && api.hasPost('open-proxy-link')) await api.post('open-proxy-link', {});
      else showToast(`Ссылка tg://proxy?server=127.0.0.1&port=${state.proxySettings.port}`);
    });
    $('btn-tg-copy').addEventListener('click', () => copyToClipboard(`127.0.0.1:${state.proxySettings.port}`, 'Адрес прокси скопирован'));
    $('btn-tg-rotate-key').addEventListener('click', async () => {
      if (api.connected && api.hasPost('rotate-proxy-key')) await api.post('rotate-proxy-key', {});
      else showToast('В демо-режиме секретный ключ не хранится');
    });
    document.querySelectorAll('[data-tg-spin]').forEach((b) => {
      b.addEventListener('click', () => {
        const key = b.dataset.tgSpin;
        const map = { port: 'tg-set-port', buf_kb: 'tg-set-buf', pool_size: 'tg-set-pool', log_max_mb: 'tg-set-logmb' };
        const inp = $(map[key]);
        const min = Number(inp.min);
        const max = Number(inp.max);
        inp.value = String(Math.min(max, Math.max(min, (parseInt(inp.value, 10) || min) + Number(b.dataset.dir))));
      });
    });
    ['tg-sw-cfproxy', 'tg-sw-h2', 'tg-sw-nosecure', 'tg-sw-owndomain', 'tg-sw-worker', 'tg-sw-verbose'].forEach((id) => {
      $(id).addEventListener('click', () => {
        $(id).classList.toggle('on');
        $('tg-set-owndomains').disabled = !$('tg-sw-owndomain').classList.contains('on');
        $('tg-set-workerdomains').disabled = !$('tg-sw-worker').classList.contains('on');
      });
    });
    $('btn-tg-defaults').addEventListener('click', () => {
      state.proxySettings = structuredClone(DEMO_PROXY_DEFAULTS);
      renderTelegramView();
      showToast('Подставлены значения по умолчанию — нажмите «Сохранить»');
    });
    $('btn-tg-save-settings').addEventListener('click', saveProxySettingsFromUi);

    // Diagnostics & AI
    $('btn-run-diag').addEventListener('click', runSystemDiagnostics);
    $('btn-diag-ok-toggle').addEventListener('click', () => {
      const list = $('diag-ok-list');
      list.hidden = !list.hidden;
      $('btn-diag-ok-toggle').setAttribute('aria-expanded', String(!list.hidden));
    });
    document.querySelectorAll('[data-net-act]').forEach((b) => {
      b.addEventListener('click', () => runNetworkAction(b.dataset.netAct));
    });
    $('btn-clear-discord-cache').addEventListener('click', async () => {
      if (api.connected && api.hasPost('clear-discord-cache')) {
        const res = await api.post('clear-discord-cache', {});
        const op = await api.pollOperation(res.operationId, 'Очистка кеша Discord…');
        if (op && op.state === 'done') {
          state.netDiagText = [op.title, op.verdict, op.detail, ...(op.lines || [])].filter(Boolean).join('\n');
          renderDiagnosticsView();
        }
      } else {
        state.netDiagText = `[${nowTime()}] Кеш Discord (Cache, Code Cache, GPUCache) очищен.`;
        renderDiagnosticsView();
      }
    });

    $('btn-open-ai-modal').addEventListener('click', async () => {
      if (api.connected && api.hasGet('ai-providers')) {
        const res = await api.get('ai-providers');
        state.aiProviders = res.providers || state.aiProviders;
      }
      renderAiModal();
      openModal('ai-modal');
    });
    $('ai-provider-select').addEventListener('change', (e) => { state.aiSelectedProvider = e.target.value; renderAiModal(); });
    $('ai-model-select').addEventListener('change', (e) => { state.aiSelectedModel = e.target.value; });
    $('btn-ai-models-refresh').addEventListener('click', async () => {
      if (api.connected && api.hasPost('ai-models')) {
        const res = await api.post('ai-models', { provider: state.aiSelectedProvider });
        const op = await api.pollOperation(res.operationId, 'Загрузка моделей…');
        if (op && op.models) {
          const p = state.aiProviders.find((x) => x.id === state.aiSelectedProvider);
          if (p) p.models = op.models;
          renderAiModal();
        }
      } else {
        showToast('Список моделей актуален');
      }
    });
    $('btn-ai-key-save').addEventListener('click', async () => {
      if (api.connected && api.hasPost('configure-ai-key')) {
        const res = await api.post('configure-ai-key', { provider: state.aiSelectedProvider });
        const op = await api.pollOperation(res.operationId, 'Настройка ключа ИИ…');
        if (op && op.state === 'done') {
          const provRes = await api.get('ai-providers');
          state.aiProviders = provRes.providers || state.aiProviders;
          renderAiModal();
        }
      } else {
        const p = state.aiProviders.find((x) => x.id === state.aiSelectedProvider);
        if (p) p.hasKey = true;
        renderAiModal();
        showToast('Ключ сохранён (демо)');
      }
    });
    $('btn-ai-key-where').addEventListener('click', () => {
      showToast('Ключ API выпускается в личном кабинете выбранного провайдера (Gemini / OpenAI / Anthropic)');
    });
    $('btn-ai-analyze').addEventListener('click', async () => {
      const problem = $('ai-problem-input').value.trim();
      if (api.connected && api.hasPost('run-ai-diagnostics')) {
        const res = await api.post('run-ai-diagnostics', { provider: state.aiSelectedProvider, model: state.aiSelectedModel, problem });
        const op = await api.pollOperation(res.operationId, 'ИИ анализирует диагностику…');
        if (op && op.state === 'done' && op.analysis) {
          const a = op.analysis;
          $('ai-analysis-output').textContent = [
            `Вердикт: ${a.verdict || ''}`,
            `Причина: ${a.cause || ''}`,
            'Шаги:',
            ...(a.steps || []).map((s, i) => `${i + 1}. ${s}`),
            `Уверенность: ${a.confidence || '—'}`,
          ].join('\n');
        }
      } else {
        $('ai-analysis-output').textContent = [
          'Вердикт: Рекомендуется включить обход и проверить стратегию general (ALT).',
          `Причина: Демо-анализ описания («${problem || 'не указано'}»).`,
          'Шаги:\n1. Перейдите на «Обзор» и включите обход.\n2. При сбоях запустите «Подбор стратегии».',
          'Уверенность: высокая (демо)',
        ].join('\n');
      }
    });
    $('btn-ai-export').addEventListener('click', async () => {
      const problem = $('ai-problem-input').value.trim();
      if (api.connected && api.hasPost('export-diagnostics')) {
        const res = await api.post('export-diagnostics', { problem });
        const op = await api.pollOperation(res.operationId, 'Сохранение ZIP-пакета…');
        if (op && op.state === 'done') showToast(`Сохранено: ${op.fileName}`);
      } else {
        showToast('Диагностический ZIP готов к экспорту в рабочем окне ZapretXmel');
      }
    });
    $('btn-ai-history-load').addEventListener('click', async () => {
      if (api.connected && api.hasPost('ai-history')) {
        const res = await api.post('ai-history', { clear: false });
        const op = await api.pollOperation(res.operationId, 'Загрузка истории…');
        if (op && op.state === 'done') { state.aiHistoryEntries = op.entries || []; renderAiModal(); }
      } else {
        state.aiHistoryEntries = [{ verdict: 'YouTube восстановлен', cause: 'Выбрана стратегия general (ALT)' }];
        renderAiModal();
      }
    });
    $('btn-ai-history-clear').addEventListener('click', async () => {
      if (api.connected && api.hasPost('ai-history')) {
        const res = await api.post('ai-history', { clear: true });
        await api.pollOperation(res.operationId, 'Очистка истории…');
      }
      state.aiHistoryEntries = [];
      renderAiModal();
    });

    // Updates
    $('btn-check-upd').addEventListener('click', checkUpdatesNow);
    $('btn-upd-comp-check').addEventListener('click', checkUpdatesNow);
    $('btn-whatsnew-open').addEventListener('click', async () => {
      if (api.connected && api.hasGet('release-notes')) {
        const rn = await api.get('release-notes');
        if (Array.isArray(rn.releases)) state.releases = rn.releases;
      }
      renderHelpAndReleases();
      openModal('whatsnew-modal');
    });
    $('btn-whatsnew-all').addEventListener('click', () => showExternalLink('История релизов', `${REPO_URL}/releases`));

    document.querySelectorAll('#upd-comp-seg .seg-btn').forEach((b) => {
      b.addEventListener('click', () => { state.updateCompTab = b.dataset.updComp; renderUpdatesView(); });
    });

    $('btn-upd-app-install').addEventListener('click', async () => {
      if (api.connected) {
        const route = state.stagedVersion ? 'restart-for-update' : 'start-update';
        const res = await api.post(route, state.stagedVersion ? {} : { component: 'app' });
        await api.pollOperation(res.operationId, 'Обновление программы…');
        await refreshUpdatesAndMaintenance();
      } else {
        showToast('Установлена актуальная версия');
      }
    });
    $('btn-upd-comp-install').addEventListener('click', async () => {
      const comp = state.updateCompTab;
      if (api.connected && api.hasPost('start-update')) {
        const res = await api.post('start-update', { component: comp });
        await api.pollOperation(res.operationId, `Установка ${comp}…`);
        await refreshAllFromApi();
        await refreshUpdatesAndMaintenance();
      } else {
        showToast(`Компонент «${comp === 'core' ? 'Ядро zapret' : 'Прокси Telegram'}» обновлён (демо)`);
      }
    });

    const savePolicy = async () => {
      const ignored = $('chk-upd-ignore-app').checked ? ['app'] : [];
      const payload = {
        autoUpdate: $('chk-upd-auto').checked,
        testingBuilds: $('chk-upd-testing').checked,
        ignoredUpdates: ignored,
      };
      if (api.connected && api.hasPost('set-update-policy')) {
        const res = await api.post('set-update-policy', payload);
        await api.pollOperation(res.operationId, 'Сохранение политики…');
        await refreshUpdatesAndMaintenance();
      } else {
        Object.assign(state.maintenance, payload);
      }
    };
    ['chk-upd-ignore-app', 'chk-upd-testing', 'chk-upd-auto'].forEach((id) => $(id).addEventListener('change', savePolicy));

    $('btn-upd-rollback').addEventListener('click', async () => {
      const id = $('upd-backup-select').value;
      if (!id) return;
      if (api.connected && api.hasPost('rollback-core')) {
        const res = await api.post('rollback-core', { id });
        await api.pollOperation(res.operationId, 'Откат ядра…');
        await refreshUpdatesAndMaintenance();
      } else {
        showToast(`Выполнен откат на ${id} (демо)`);
      }
    });
    $('btn-upd-ipset-refresh').addEventListener('click', async () => {
      if (api.connected && api.hasPost('refresh-ipset')) {
        const res = await api.post('refresh-ipset', {});
        await api.pollOperation(res.operationId, 'Обновление ipset…');
        await refreshUpdatesAndMaintenance();
      } else {
        showToast('Список IP-адресов обновлён');
      }
    });
    $('btn-upd-ipset-show').addEventListener('click', () => {
      switchTab('lists');
      switchListType('ipset-exclude-user.txt');
    });
    $('btn-upd-hosts-apply').addEventListener('click', async () => {
      if (api.connected && api.hasPost('set-hosts')) {
        const res = await api.post('set-hosts', { enabled: true });
        await api.pollOperation(res.operationId, 'Обновление hosts…');
        await refreshUpdatesAndMaintenance();
      } else {
        state.maintenance.hosts = { applied: true, count: 48 };
        renderUpdatesView();
        showToast('Секция Flowseal записана в hosts');
      }
    });
    $('btn-upd-hosts-remove').addEventListener('click', async () => {
      if (api.connected && api.hasPost('set-hosts')) {
        const res = await api.post('set-hosts', { enabled: false });
        await api.pollOperation(res.operationId, 'Очистка hosts…');
        await refreshUpdatesAndMaintenance();
      } else {
        state.maintenance.hosts = { applied: false, count: 0 };
        renderUpdatesView();
        showToast('Секция ZapretXmel удалена из hosts');
      }
    });

    // Settings 6 tabs
    document.querySelectorAll('#settings-tabstrip .tabstrip-btn').forEach((b) => {
      b.addEventListener('click', () => { state.settingsTab = b.dataset.setTab; renderSettingsView(); });
    });
    $('set-run-mode').addEventListener('change', async (e) => {
      const mode = e.target.value;
      state.systemSettings.runMode = mode;
      state.runMode = mode;
      if (api.connected && api.hasPost('set-run-mode')) await api.post('set-run-mode', { mode });
      renderSettingsView();
      renderDashboard();
    });
    $('sw-win-autostart').addEventListener('click', async () => {
      const enabled = !state.systemSettings.windowsAutostart;
      if (api.connected && api.hasPost('set-windows-autostart')) {
        const res = await api.post('set-windows-autostart', { enabled });
        await api.pollOperation(res.operationId, 'Настройка автозапуска…');
        await refreshSettingsFromApi();
      } else {
        state.systemSettings.windowsAutostart = enabled;
        renderSettingsView();
      }
    });
    $('sw-bypass-launch').addEventListener('click', () => saveAppSettingsPatch({ startBypassOnLaunch: !state.appSettings.startBypassOnLaunch }));
    $('sw-proxy-launch').addEventListener('click', () => saveAppSettingsPatch({ startProxyOnLaunch: !state.appSettings.startProxyOnLaunch }));
    $('sw-start-min').addEventListener('click', () => saveAppSettingsPatch({ startMinimized: !state.appSettings.startMinimized }));
    $('sw-tray').addEventListener('click', () => saveAppSettingsPatch({ minimizeToTray: !state.appSettings.minimizeToTray }));

    document.querySelectorAll('[data-set-shell], [data-wel-shell]').forEach((b) => {
      b.addEventListener('click', () => {
        state.shellStyle = b.dataset.setShell || b.dataset.welShell;
        applyVisualTokens(true);
        saveLocalPrefs();
      });
    });
    $('set-app-theme').addEventListener('change', (e) => saveAppearancePatch({ theme: e.target.value }));
    $('btn-open-shells').addEventListener('click', async () => {
      if (api.connected && api.hasPost('open-host-item')) {
        const res = await api.post('open-host-item', { item: 'shells' });
        await api.pollOperation(res.operationId, 'Открытие каталога оболочек…');
      } else {
        showToast('Каталог оболочек сообщества доступен внутри ZapretXmel');
      }
    });
    $('set-tray-style').addEventListener('change', async (e) => {
      state.systemSettings.trayStyle = e.target.value;
      if (api.connected && api.hasPost('set-tray-style')) await api.post('set-tray-style', { style: e.target.value });
    });
    $('set-ui-scale').addEventListener('change', async (e) => {
      const scale = Number(e.target.value);
      if (api.connected && api.hasPost('set-ui-scale')) {
        const res = await api.post('set-ui-scale', { scale });
        await api.pollOperation(res.operationId, 'Применение масштаба…');
      } else {
        state.systemSettings.scale = scale;
        showToast('Масштаб применён');
      }
    });
    $('set-font-preset').addEventListener('change', async (e) => {
      const v = e.target.value;
      $('set-custom-font-row').hidden = v !== '*';
      if (v !== '*') {
        state.fontFamily = v;
        applyVisualTokens(false);
        if (api.connected && api.hasPost('set-font')) await api.post('set-font', { family: v });
      }
    });
    $('btn-apply-custom-font').addEventListener('click', async () => {
      const fam = $('set-custom-font-input').value.trim();
      if (!fam) return;
      if (api.connected && api.hasPost('font-support') && api.hasPost('set-font')) {
        const sup = await api.post('font-support', { family: fam });
        if (!sup.usable) { showToast(sup.problem || 'Шрифт не подходит для кириллицы/латиницы'); return; }
        await api.post('set-font', { family: fam });
      }
      state.fontFamily = fam;
      applyVisualTokens(false);
      showToast(`Шрифт: ${fam}`);
    });
    $('set-card-style').addEventListener('change', (e) => saveAppearancePatch({ cardStyle: e.target.value }));
    $('sw-animations').addEventListener('click', () => saveAppearancePatch({ animations: !state.animations }));
    $('sw-smooth-pages').addEventListener('click', () => saveAppearancePatch({ smoothPages: !state.smoothPages }));
    $('sw-floating-toasts').addEventListener('click', () => saveAppearancePatch({ floatingToasts: !state.floatingToasts }));

    // Checks tab
    $('sw-watch-enabled').addEventListener('click', () => saveAppSettingsPatch({ watchEnabled: !state.appSettings.watchEnabled }));
    $('sw-watch-autoswitch').addEventListener('click', () => saveAppSettingsPatch({ watchAutoswitch: !state.appSettings.watchAutoswitch }));
    document.querySelectorAll('[data-check-spin]').forEach((b) => {
      b.addEventListener('click', () => {
        const key = b.dataset.checkSpin;
        const limits = { watchIntervalMinutes: [1, 240], probeTimeout: [2, 30], probeParallel: [1, 32] };
        const [mn, mx] = limits[key];
        const next = Math.min(mx, Math.max(mn, (state.appSettings[key] || mn) + Number(b.dataset.dir)));
        saveAppSettingsPatch({ [key]: next });
      });
    });

    // Bundle tab
    const saveGameFilter = async () => {
      const payload = {
        mode: $('set-game-mode').value,
        tcpRange: $('set-game-tcp').value.trim(),
        udpRange: $('set-game-udp').value.trim(),
      };
      if (api.connected && api.hasPost('set-game-filter')) {
        try {
          state.systemSettings.gameFilter = await api.post('set-game-filter', payload);
          showToast('Игровой фильтр сохранён');
        } catch { /* toast shown */ }
      } else {
        state.systemSettings.gameFilter = payload;
        showToast('Игровой фильтр сохранён');
      }
    };
    $('set-game-mode').addEventListener('change', saveGameFilter);
    $('btn-save-game-ranges').addEventListener('click', saveGameFilter);
    $('set-ipset-mode').addEventListener('change', async (e) => {
      const mode = e.target.value;
      if (api.connected && api.hasPost('set-ipset-mode')) {
        try {
          const res = await api.post('set-ipset-mode', { mode });
          state.systemSettings.ipsetMode = res.mode;
        } catch { /* toast shown */ }
      } else {
        state.systemSettings.ipsetMode = mode;
      }
      renderSettingsView();
    });
    $('btn-replace-fake').addEventListener('click', async () => {
      const slot = $('set-fake-slot').value;
      const source = $('set-fake-source').value;
      if (!slot || !source) return;
      if (api.connected && api.hasPost('set-fake-packet')) {
        state.fakePackets = await api.post('set-fake-packet', { slot, source });
      } else {
        const s = state.fakePackets.slots.find((x) => x.filename === slot);
        if (s) s.current = source;
      }
      renderSettingsView();
      showToast(`Слот ${slot} обновлён`);
    });

    // Files & Uninstall tabs
    $('btn-open-install-dir').addEventListener('click', () => {
      if (api.connected) api.delegateNative('file-settings');
      else showToast(`Папка установки: ${state.systemSettings.installPath}`);
    });
    $('btn-relocate-dir').addEventListener('click', async () => {
      if (api.connected && api.hasPost('relocate-installation')) {
        const res = await api.post('relocate-installation', {});
        await api.pollOperation(res.operationId, 'Перенос программы…');
      } else {
        showToast('Выбор новой папки доступен в установленной сборке Windows');
      }
    });
    const toggleShortcut = async (kind, checked) => {
      if (api.connected && api.hasPost('set-shortcut')) await api.post('set-shortcut', { kind, enabled: checked });
      state.systemSettings.shortcuts[kind] = checked;
    };
    $('chk-shortcut-desktop').addEventListener('change', (e) => toggleShortcut('desktop', e.target.checked));
    $('chk-shortcut-start').addEventListener('change', (e) => toggleShortcut('start_menu', e.target.checked));
    $('btn-show-welcome').addEventListener('click', () => {
      $('wel-theme-select').value = state.appTheme;
      $('wel-tray-select').value = state.systemSettings.trayStyle || 'classic';
      openModal('welcome-modal');
    });
    $('wel-theme-select').addEventListener('change', (e) => saveAppearancePatch({ theme: e.target.value }));
    $('wel-tray-select').addEventListener('change', (e) => { state.systemSettings.trayStyle = e.target.value; });

    $('btn-backup-export').addEventListener('click', async () => {
      if (api.connected && api.hasPost('transfer-backup')) {
        const res = await api.post('transfer-backup', { direction: 'export' });
        const op = await api.pollOperation(res.operationId, 'Выгрузка настроек…');
        if (op && op.state === 'done') showToast(`Выгружено файлов: ${op.fileCount}`);
      } else {
        showToast('Резервная копия настроек сформирована');
      }
    });
    $('btn-backup-import').addEventListener('click', async () => {
      if (api.connected && api.hasPost('transfer-backup')) {
        const res = await api.post('transfer-backup', { direction: 'import' });
        const op = await api.pollOperation(res.operationId, 'Загрузка настроек…');
        if (op && op.state === 'done') { await refreshAllFromApi(); showToast(`Загружено файлов: ${op.fileCount}`); }
      } else {
        showToast('Импорт архива настроек доступен в окне ZapretXmel');
      }
    });

    document.querySelectorAll('[data-remove-comp]').forEach((b) => {
      b.addEventListener('click', async () => {
        const component = b.dataset.removeComp;
        if (api.connected && api.hasPost('remove-component')) {
          const res = await api.post('remove-component', { component });
          const op = await api.pollOperation(res.operationId, 'Удаление…');
          if (op && op.state === 'done') await refreshAllFromApi();
        } else if (await confirmDemo('Удаление', `Удалить компонент «${component}»?`, 'Действие нельзя отменить.', 'Удалить', true)) {
          showToast(`Компонент «${component}» удалён (демо)`);
        }
      });
    });

    // Support
    $('btn-sup-report').addEventListener('click', async () => {
      if (api.connected && api.hasPost('support-report')) {
        const res = await api.post('support-report', {});
        const op = await api.pollOperation(res.operationId, 'Сбор отчёта…');
        if (op && op.state === 'done' && op.text) {
          $('report-preview-text').value = op.text;
          openModal('report-modal');
        }
      } else {
        $('report-preview-text').value = `ZapretXmel ${state.appVersion}\nCore: ${state.coreVersion}\nStrategy: ${state.selectedStrategy}\nBypass: ${state.bypassOn}\nProxy: ${state.proxyOn}`;
        openModal('report-modal');
      }
    });
    $('btn-report-copy').addEventListener('click', () => copyToClipboard($('report-preview-text').value, 'Отчёт скопирован'));
    $('btn-report-github').addEventListener('click', () => showExternalLink('Сообщить об ошибке', ISSUES_URL));
    $('btn-copy-external-link').addEventListener('click', () => {
      copyToClipboard($('external-link-url').value, 'Ссылка скопирована');
    });
    $('btn-sup-forum').addEventListener('click', () => showExternalLink('Форум ZapretXmel', FORUM_URL));
    $('btn-sup-star').addEventListener('click', () => showExternalLink('ZapretXmel на GitHub', REPO_URL));
    $('btn-sup-share').addEventListener('click', () => copyToClipboard(REPO_URL, 'Ссылка для друзей скопирована'));

    // Logs
    document.querySelectorAll('#log-source-pills .fpill').forEach((b) => {
      b.addEventListener('click', () => { state.logSource = b.dataset.logSrc; refreshLogsFromApi(); });
    });
    $('log-search-input').addEventListener('input', (e) => { state.logSearch = e.target.value; renderLogs(); });
    $('btn-log-search-clear').addEventListener('click', () => { $('log-search-input').value = ''; state.logSearch = ''; renderLogs(); });
    $('btn-clear-logs').addEventListener('click', () => { state.logs[state.logSource] = []; renderLogs(); showToast('Отображение очищено'); });
    $('btn-copy-logs').addEventListener('click', () => copyToClipboard($('log-box').textContent, 'Логи скопированы'));
    $('btn-open-logs-folder').addEventListener('click', async () => {
      if (api.connected && api.hasPost('open-host-item')) await api.post('open-host-item', { item: 'logs-folder' });
      else showToast('Папка логов: %LOCALAPPDATA%\\ZapretXmel\\logs');
    });

    // Mini window quick site check & sections menu
    $('btn-mini-site-check').addEventListener('click', () => {
      const site = ($('mini-site-input').value || 'youtube.com').trim();
      $('mini-site-result').textContent = state.bypassOn
        ? `${site}: доступен (~32 мс)`
        : `${site}: без обхода ответ не получен`;
    });
    $('btn-mini-sections').addEventListener('click', (e) => {
      e.stopPropagation();
      const menu = $('mini-sections-menu');
      const open = menu.hidden;
      menu.hidden = !open;
      $('btn-mini-sections').setAttribute('aria-expanded', String(open));
    });

    // Help modal & global modal closers
    const renderSafeMd = (mdText) => {
      const frag = document.createDocumentFragment();
      let ul = null;
      const flush = () => { if (ul) { frag.appendChild(ul); ul = null; } };
      for (const raw of String(mdText || '').split(/\r?\n/)) {
        const line = raw.trim();
        if (!line) { flush(); continue; }
        if (line.startsWith('- ') || line.startsWith('* ')) {
          if (!ul) ul = el('ul', {});
          ul.appendChild(el('li', { text: line.slice(2).replace(/\*\*(.*?)\*\*/g, '$1') }));
        } else {
          flush();
          frag.appendChild(el('p', { text: line.replace(/^#+\s*/, '').replace(/\*\*(.*?)\*\*/g, '$1') }));
        }
      }
      flush();
      return frag;
    };
    const renderHelpGuide = (query) => {
      const list = $('help-guide-list');
      if (!list) return;
      clearEl(list);
      const q = String(query || '').trim().toLowerCase();
      const filtered = q
        ? state.helpGuide.filter((a) => `${a.title || ''} ${a.keywords || ''}`.toLowerCase().includes(q))
        : state.helpGuide;
      if (!filtered.length) {
        list.appendChild(el('div', { className: 'list-sub', text: 'Ничего не найдено по вашему запросу.' }));
        return;
      }
      filtered.forEach((art) => {
        const mdEl = el('div', { className: 'guide-md' });
        mdEl.appendChild(renderSafeMd(art.markdown || ''));
        list.appendChild(el('div', { className: 'guide-article' },
          el('h4', { text: art.title || 'Статья' }),
          mdEl
        ));
      });
    };
    if ($('help-guide-search')) {
      $('help-guide-search').addEventListener('input', (e) => renderHelpGuide(e.target.value));
    }
    if ($('help-tab-faq') && $('help-tab-guide')) {
      $('help-tab-faq').addEventListener('click', () => {
        $('help-tab-faq').classList.add('active');
        $('help-tab-guide').classList.remove('active');
        $('help-accordion').hidden = false;
        $('help-guide-pane').hidden = true;
      });
      $('help-tab-guide').addEventListener('click', () => {
        $('help-tab-guide').classList.add('active');
        $('help-tab-faq').classList.remove('active');
        $('help-guide-pane').hidden = false;
        $('help-accordion').hidden = true;
      });
    }
    $('btn-help').addEventListener('click', async () => {
      if (api.connected && api.hasGet('help-content')) {
        try {
          const hc = await api.get('help-content');
          if (hc && hc.markdown) {
            state.helpItems = [{ q: 'Справка ZapretXmel', a: hc.markdown }];
          }
          if (hc && Array.isArray(hc.guide)) {
            state.helpGuide = hc.guide;
          }
        } catch { /* ignore */ }
      }
      const hasGuide = state.helpGuide.length > 0 && (!api.connected || api.hasExt('help-guide'));
      if ($('help-tabs')) $('help-tabs').hidden = !hasGuide;
      if ($('help-tab-faq')) $('help-tab-faq').classList.add('active');
      if ($('help-tab-guide')) $('help-tab-guide').classList.remove('active');
      $('help-accordion').hidden = false;
      if ($('help-guide-pane')) $('help-guide-pane').hidden = true;
      if (hasGuide) renderHelpGuide($('help-guide-search') ? $('help-guide-search').value : '');
      renderHelpAndReleases();
      openModal('help-modal');
    });
    $('btn-help-forum').addEventListener('click', () => showExternalLink('Форум ZapretXmel', FORUM_URL));
    $('btn-help-bug').addEventListener('click', () => { closeModal('help-modal'); switchTab('support'); });

    document.querySelectorAll('[data-close-modal]').forEach((b) => {
      b.addEventListener('click', () => closeModal(b.dataset.closeModal));
    });
    document.querySelectorAll('.modal-backdrop').forEach((m) => {
      m.addEventListener('click', (e) => {
        if (e.target === m && m.id !== 'confirm-modal') m.classList.remove('open');
      });
    });

    // Global click & keyboard shortcuts
    document.addEventListener('click', () => {
      $('lists-file-dropdown').hidden = true;
      $('mini-sections-menu').hidden = true;
      $('swatch-host').classList.remove('open');
      $('btn-lists-file-menu').setAttribute('aria-expanded', 'false');
      $('btn-mini-sections').setAttribute('aria-expanded', 'false');
      $('btn-swatch-pop').setAttribute('aria-expanded', 'false');
    });

    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && closeTopModal()) return;
      if (e.altKey && e.code === 'KeyT') { e.preventDefault(); toggleShell(); }
      else if (e.altKey && e.code === 'KeyD') { e.preventDefault(); toggleColorMode(); }
    });
  }

  /* =========================================================================
     16. RENDER ALL & BOOT
     ========================================================================= */
  function renderAll() {
    renderDashboard();
    renderStrategiesView();
    renderAutopick();
    renderListsView();
    renderProfilesView();
    renderTelegramView();
    renderDiagnosticsView();
    renderUpdatesView();
    renderSettingsView();
    renderSupportView();
    renderLogs();
  }

  loadLocalPrefs();
  buildNavigation();
  buildQuickActionButtons();
  applyVisualTokens(false);
  wireEvents();
  switchTab(state.tab);
  bootstrapSession();

  // Periodic background sync when connected to ZapretXmel WebView2 host
  setInterval(() => {
    if (api.connected && !state.busy) {
      refreshAllFromApi();
    }
  }, 3500);
})();
