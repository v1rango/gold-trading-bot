/* Multi-Asset Terminal — EUR/USD, GBP/USD, US30 & BTCUSD */

const INSTRUMENT_CONFIG = {
  "EUR/USD": {
    symbol: "EUR/USD",
    tvSymbol: "PEPPERSTONE:EURUSD",
    tvScanUrl: "https://scanner.tradingview.com/forex/scan",
    decimals: 5,
    pricePrefix: "",
    unitSize: 0.0001,
    unitLabel: "p",
    usdPerUnitPerLot: 10,
    defaultCommUnits: 0.6,
    calcBadge: "Pip $10",
    calcLabel: "استاپ (pips)",
    isFx: true,
  },
  "GBP/USD": {
    symbol: "GBP/USD",
    tvSymbol: "PEPPERSTONE:GBPUSD",
    tvScanUrl: "https://scanner.tradingview.com/forex/scan",
    decimals: 5,
    pricePrefix: "",
    unitSize: 0.0001,
    unitLabel: "p",
    usdPerUnitPerLot: 10,
    defaultCommUnits: 0.7,
    calcBadge: "Pip $10",
    calcLabel: "استاپ (pips)",
    isFx: true,
  },
  "XAU/USD": {
    symbol: "XAU/USD",
    tvSymbol: "OANDA:XAUUSD",
    tvScanUrl: "https://scanner.tradingview.com/cfd/scan",
    decimals: 2,
    pricePrefix: "$",
    unitSize: 1.0,
    unitLabel: "$",
    usdPerUnitPerLot: 100,
    defaultCommUnits: 0.07,
    calcBadge: "$100 / $1",
    calcLabel: "استاپ ($)",
    isFx: false,
  },
  US30: {
    symbol: "US30",
    tvSymbol: "OANDA:US30USD",
    tvScanUrl: "https://scanner.tradingview.com/cfd/scan",
    decimals: 1,
    pricePrefix: "",
    unitSize: 1.0,
    unitLabel: "pt",
    usdPerUnitPerLot: 10,
    defaultCommUnits: 0.3,
    calcBadge: "Pt $10",
    calcLabel: "استاپ (pts)",
    isFx: false,
  },
  BTCUSD: {
    symbol: "BTCUSD",
    tvSymbol: "BINANCE:BTCUSDT",
    tvScanUrl: "https://scanner.tradingview.com/crypto/scan",
    decimals: 2,
    pricePrefix: "$",
    unitSize: 1.0,
    unitLabel: "$",
    usdPerUnitPerLot: 1,
    defaultCommUnits: 10.0,
    calcBadge: "$1 / 0.01",
    calcLabel: "استاپ ($)",
    isFx: false,
  },
  AI: {
    symbol: "AI (جمینای)",
    tvSymbol: "PEPPERSTONE:EURUSD",
    tvScanUrl: "https://scanner.tradingview.com/forex/scan",
    decimals: 5,
    pricePrefix: "",
    unitSize: 0.0001,
    unitLabel: "p",
    usdPerUnitPerLot: 10,
    defaultCommUnits: 0.6,
    calcBadge: "Multi",
    calcLabel: "استاپ",
    isFx: true,
  },
};

function getInstrumentConfig(sym = activeSymbol) {
  const key = sym === "BTC/USD" ? "BTCUSD" : (sym === "XAUUSD" ? "XAU/USD" : sym);
  return INSTRUMENT_CONFIG[key] || INSTRUMENT_CONFIG["EUR/USD"];
}

function formatInstrumentPrice(val, decimals = 5, isFx = true, pricePrefix = "") {
  const num = Number(val);
  if (!Number.isFinite(num)) return "--";
  if (isFx) return num.toFixed(decimals);
  return `${pricePrefix}${num.toLocaleString("en-US", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  })}`;
}

function getActiveMarketSnapshot() {
  if (!dashboardData) return {};
  if (activeSymbol === "GBP/USD") return dashboardData.gbpusd_market || {};
  if (activeSymbol === "XAU/USD") return dashboardData.xauusd_market || {};
  if (activeSymbol === "US30") return dashboardData.us30_market || {};
  if (activeSymbol === "BTCUSD") return dashboardData.btcusd_market || {};
  if (activeSymbol === "AI") {
    const ai = dashboardData.ai_status || {};
    return {
      symbol: "AI",
      htf_bias: "NEUTRAL",
      htf_text: `تحلیل تستی گوگل (${ai.model || "gemini-3.1-flash-lite"})`,
      reason_1h: ai.detail || "در انتظار بسته شدن کندل 30M جدید...",
      price: (dashboardData.market || {}).price,
      change_24h: (dashboardData.market || {}).change_24h || 0,
    };
  }
  return dashboardData.market || {};
}

const LAUNCH_CUTOFF_UTC = "2026-12-06T20:30:00Z"; // 2026-12-07 00:00 Asia/Tehran

function isRetiredSignalRecord(sig) {
  if (!sig || typeof sig !== "object") return false;
  if (sig.timestamp_utc && String(sig.timestamp_utc) < LAUNCH_CUTOFF_UTC) return true;
  const sym = sig.symbol || "EUR/USD";
  if (sym === "NAS100") return true;
  if (sym === "EUR/USD") {
    const tf = String(sig.timeframe || "").toUpperCase();
    const name = String(sig.strategy_name || "").toUpperCase();
    return tf.includes("5M") || name.includes("5M") || name.includes("VWAP");
  }
  return false;
}

function getActiveSignals() {
  if (!dashboardData) return [];
  if (activeSymbol === "GBP/USD") return (dashboardData.gbpusd_signals || []).filter((s) => !isRetiredSignalRecord(s));
  if (activeSymbol === "XAU/USD") return (dashboardData.xauusd_signals || []).filter((s) => !isRetiredSignalRecord(s));
  if (activeSymbol === "US30") return (dashboardData.us30_signals || []).filter((s) => !isRetiredSignalRecord(s));
  if (activeSymbol === "BTCUSD") return (dashboardData.btcusd_signals || []).filter((s) => !isRetiredSignalRecord(s));
  if (activeSymbol === "AI") return (dashboardData.ai_signals || []).filter((s) => !isRetiredSignalRecord(s));
  return (dashboardData.signals || []).filter((s) => !isRetiredSignalRecord(s));
}

function getActiveInstrument() {
  const cfg = getInstrumentConfig(activeSymbol);
  const m = getActiveMarketSnapshot();
  return {
    ...cfg,
    decimals: Number(m.decimals ?? cfg.decimals),
  };
}

const DEFAULT_AUTH_HASH = "9b3d275b0c617fae57e3e5bf9270181ac952904ac6575f3f79c9740a459b75f7";

const STORAGE_KEYS = {
  AUTH_HASH: "gold_dash_auth_hash",
  SESSION: "gold_dash_session",
  JOURNAL: "gold_dash_journal_v1",
  SETTINGS: "gold_dash_settings_v1",
  THEME: "gold_dash_theme",
};

const PROVIDER_DEFAULTS = {
  gemini: { model: "gemini-2.5-flash", endpoint: "" },
  groq: { model: "llama-3.3-70b-versatile", endpoint: "https://api.groq.com/openai/v1/chat/completions" },
  openrouter: { model: "google/gemini-2.0-flash-001", endpoint: "https://openrouter.ai/api/v1/chat/completions" },
  openai: { model: "gpt-4o-mini", endpoint: "https://api.openai.com/v1/chat/completions" },
};

let dashboardData = null;
let liveBrowserQuote = null;
let prevBrowserPrice = null;
let knownSignalIds = new Set();
let expandedSignalIds = new Set();
let zenMode = false;
let currentTheme = localStorage.getItem("gold_dash_theme") === "light" ? "light" : "dark";
let signalRailFilter = "ALL";
let currentFilter = "ALL";
let currentChartTf = "15";
let activeView = "terminal";
let activeSymbol = "EUR/USD";
let selectedLot = 0.01;
let chatHistory = [];
let initialized = false;

function isDarkTheme() {
  return currentTheme !== "light";
}

function applyTheme(nextTheme, rerenderChart = true) {
  currentTheme = nextTheme === "light" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", currentTheme);
  localStorage.setItem(STORAGE_KEYS.THEME, currentTheme);
  const sun = document.getElementById("theme-icon-sun");
  const moon = document.getElementById("theme-icon-moon");
  if (sun && moon) {
    sun.classList.toggle("hidden", currentTheme === "light");
    moon.classList.toggle("hidden", currentTheme !== "light");
  }
  if (rerenderChart && initialized) {
    renderTradingView(currentChartTf);
    if (activeView === "journal") renderJournal();
  }
}

// ─── Utilities ──────────────────────────────────────────────────────────────

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function sha256Fallback(ascii) {
  const rightRotate = (v, amt) => (v >>> amt) | (v << (32 - amt));
  const maxWord = Math.pow(2, 32);
  let result = "";
  const words = [];
  const asciiBitLength = ascii.length * 8;
  const hash = (sha256Fallback.h = sha256Fallback.h || []);
  const k = (sha256Fallback.k = sha256Fallback.k || []);
  let primeCounter = k.length;
  const isComposite = {};
  for (let candidate = 2; primeCounter < 64; candidate++) {
    if (!isComposite[candidate]) {
      for (let i = 0; i < 313; i += candidate) isComposite[i] = candidate;
      hash[primeCounter] = (Math.pow(candidate, 0.5) * maxWord) | 0;
      k[primeCounter++] = (Math.pow(candidate, 1 / 3) * maxWord) | 0;
    }
  }
  ascii += "\x80";
  while ((ascii.length % 64) - 56) ascii += "\x00";
  for (let i = 0; i < ascii.length; i++) {
    words[i >> 2] |= ascii.charCodeAt(i) << (((3 - i) % 4) * 8);
  }
  words[words.length] = (asciiBitLength / maxWord) | 0;
  words[words.length] = asciiBitLength;

  const h = hash.slice(0, 8);
  for (let j = 0; j < words.length; ) {
    const w = words.slice(j, (j += 16));
    const oldHash = h.slice(0);
    for (let i = 0; i < 64; i++) {
      const w15 = w[i - 15], w2 = w[i - 2];
      const a = h[0], e = h[4];
      const temp1 =
        h[7] +
        (rightRotate(e, 6) ^ rightRotate(e, 11) ^ rightRotate(e, 25)) +
        ((e & h[5]) ^ (~e & h[6])) +
        k[i] +
        (w[i] =
          i < 16
            ? w[i]
            : (w[i - 16] +
                (rightRotate(w15, 7) ^ rightRotate(w15, 18) ^ (w15 >>> 3)) +
                w[i - 7] +
                (rightRotate(w2, 17) ^ rightRotate(w2, 19) ^ (w2 >>> 10))) |
              0);
      const temp2 =
        (rightRotate(a, 2) ^ rightRotate(a, 13) ^ rightRotate(a, 22)) +
        ((a & h[1]) ^ (a & h[2]) ^ (h[1] & h[2]));
      h.unshift((temp1 + temp2) | 0);
      h.pop();
      h[4] = (h[4] + temp1) | 0;
    }
    for (let i = 0; i < 8; i++) h[i] = (h[i] + oldHash[i]) | 0;
  }
  for (let i = 0; i < 8; i++) {
    for (let j = 3; j + 1; j--) {
      const b = (h[i] >> (j * 8)) & 255;
      result += (b < 16 ? "0" : "") + b.toString(16);
    }
  }
  return result;
}

async function sha256Hex(text) {
  if (window.crypto && window.crypto.subtle) {
    const buf = new TextEncoder().encode(text);
    const digest = await window.crypto.subtle.digest("SHA-256", buf);
    return Array.from(new Uint8Array(digest))
      .map((b) => b.toString(16).padStart(2, "0"))
      .join("");
  }
  return sha256Fallback(unescape(encodeURIComponent(text)));
}

function getSettings() {
  try {
    const parsed = JSON.parse(localStorage.getItem(STORAGE_KEYS.SETTINGS) || "{}");
    const provider = parsed.aiProvider || "gemini";
    return {
      aiProvider: provider,
      aiKey: parsed.aiKey || "",
      aiModel: parsed.aiModel || PROVIDER_DEFAULTS[provider].model,
      aiEndpoint: parsed.aiEndpoint || "",
      geminiSearch: parsed.geminiSearch !== false,
      defaultRisk: Number(parsed.defaultRisk) > 0 ? Number(parsed.defaultRisk) : 10,
      defaultLot: parsed.lotDefaultV2 === "0.01" && Number(parsed.defaultLot) > 0 ? Number(parsed.defaultLot) : 0.01,
      lotDefaultV2: parsed.lotDefaultV2 || "0.01",
    };
  } catch {
    return {
      aiProvider: "gemini",
      aiKey: "",
      aiModel: "gemini-2.5-flash",
      aiEndpoint: "",
      geminiSearch: true,
      defaultRisk: 10,
      defaultLot: 0.01,
      lotDefaultV2: "0.01",
    };
  }
}

function saveSettings(next) {
  localStorage.setItem(STORAGE_KEYS.SETTINGS, JSON.stringify(next));
}

function getJournal() {
  try {
    const arr = JSON.parse(localStorage.getItem(STORAGE_KEYS.JOURNAL) || "[]");
    if (!Array.isArray(arr)) return [];
    const cleaned = arr.filter((j) => !j?.createdAt || String(j.createdAt) >= LAUNCH_CUTOFF_UTC);
    if (cleaned.length !== arr.length) {
      localStorage.setItem(STORAGE_KEYS.JOURNAL, JSON.stringify(cleaned));
    }
    return cleaned;
  } catch {
    return [];
  }
}

function saveJournal(entries) {
  localStorage.setItem(STORAGE_KEYS.JOURNAL, JSON.stringify(entries));
}

function formatMoney(num) {
  const n = Number(num) || 0;
  const sign = n > 0 ? "+" : n < 0 ? "-" : "";
  return `${sign}$${Math.abs(n).toFixed(2)}`;
}

// ─── Navigation ─────────────────────────────────────────────────────────────

function switchView(viewName) {
  activeView = viewName;
  document.querySelectorAll(".hdr-tab").forEach((b) => {
    b.classList.toggle("active", b.getAttribute("data-view") === viewName);
  });
  document.getElementById("view-terminal").classList.toggle("hidden", viewName !== "terminal");
  document.getElementById("view-journal").classList.toggle("hidden", viewName !== "journal");
  if (viewName === "journal") {
    requestAnimationFrame(() => renderJournal());
  }
}

function setupNavigationAndRail() {
  document.querySelectorAll(".hdr-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.getAttribute("data-view")));
  });

  document.querySelectorAll("#rail-tabs .rail-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.getAttribute("data-rail");
      document.querySelectorAll("#rail-tabs .rail-tab").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      ["signals", "indicators", "news"].forEach((name) => {
        document.getElementById(`rail-${name}`).classList.toggle("hidden", name !== target);
      });
    });
  });
}

// ─── Auth ───────────────────────────────────────────────────────────────────

function isLoggedIn() {
  const hash = localStorage.getItem(STORAGE_KEYS.AUTH_HASH) || DEFAULT_AUTH_HASH;
  return (
    localStorage.getItem(STORAGE_KEYS.SESSION) === hash ||
    sessionStorage.getItem(STORAGE_KEYS.SESSION) === hash
  );
}

function showApp() {
  document.getElementById("login-overlay").classList.add("hidden");
  document.getElementById("app-shell").classList.remove("hidden");
  document.getElementById("ai-fab").classList.remove("hidden");
  initDashboard();
}

function setupLogin() {
  if (isLoggedIn()) {
    showApp();
    return;
  }
  const form = document.getElementById("login-form");
  const errEl = document.getElementById("login-error");

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    errEl.classList.add("hidden");
    const user = document.getElementById("login-user").value.trim();
    const pass = document.getElementById("login-pass").value;
    const remember = document.getElementById("login-remember").checked;
    const targetHash = localStorage.getItem(STORAGE_KEYS.AUTH_HASH) || DEFAULT_AUTH_HASH;
    const computed = await sha256Hex(`${user}:${pass}`);

    if (computed === targetHash) {
      if (remember) localStorage.setItem(STORAGE_KEYS.SESSION, targetHash);
      else sessionStorage.setItem(STORAGE_KEYS.SESSION, targetHash);
      showApp();
    } else {
      errEl.classList.remove("hidden");
    }
  });
}

// ─── TradingView Chart ──────────────────────────────────────────────────────

function renderTradingView(tf = currentChartTf) {
  currentChartTf = tf;
  const container = document.getElementById("tv-chart-container");
  container.innerHTML = "";

  if (typeof TradingView === "undefined" || !TradingView.widget) {
    container.innerHTML = `<div class="muted" style="padding:2rem;text-align:center">TradingView chart unavailable.</div>`;
    return;
  }

  const inst = getActiveInstrument();
  const isDark = isDarkTheme();
  const bg = isDark ? "#080A0F" : "#FFFFFF";
  const grid = isDark ? "rgba(255, 255, 255, 0.04)" : "rgba(15, 23, 42, 0.05)";
  const upCol = isDark ? "#00E599" : "#059669";
  const dnCol = isDark ? "#FF4D6A" : "#DC2626";

  new TradingView.widget({
    autosize: true,
    symbol: inst.tvSymbol,
    interval: tf,
    timezone: "Asia/Tehran",
    theme: isDark ? "dark" : "light",
    style: "1",
    locale: "en",
    enable_publishing: false,
    hide_top_toolbar: true,
    hide_legend: false,
    save_image: false,
    container_id: "tv-chart-container",
    backgroundColor: bg,
    gridColor: grid,
    overrides: {
      "paneProperties.background": bg,
      "paneProperties.backgroundType": "solid",
      "paneProperties.vertGridProperties.color": grid,
      "paneProperties.horzGridProperties.color": grid,
      "mainSeriesProperties.candleStyle.upColor": upCol,
      "mainSeriesProperties.candleStyle.downColor": dnCol,
      "mainSeriesProperties.candleStyle.borderUpColor": upCol,
      "mainSeriesProperties.candleStyle.borderDownColor": dnCol,
      "mainSeriesProperties.candleStyle.wickUpColor": upCol,
      "mainSeriesProperties.candleStyle.wickDownColor": dnCol,
    },
  });
}

// ─── Data Fetching & Rendering ──────────────────────────────────────────────

function pulseAiForNewSignals(data) {
  const allSigs = [
    ...(data?.signals || []),
    ...(data?.gbpusd_signals || []),
    ...(data?.xauusd_signals || []),
    ...(data?.us30_signals || []),
    ...(data?.btcusd_signals || []),
    ...(data?.ai_signals || []),
  ];
  const nextIds = new Set(allSigs.map((s) => s.id).filter(Boolean));
  if (knownSignalIds.size > 0) {
    const hasNew = [...nextIds].some((id) => !knownSignalIds.has(id));
    if (hasNew) {
      const fab = document.getElementById("ai-fab");
      if (fab) {
        fab.classList.remove("has-new-signal");
        void fab.offsetWidth;
        fab.classList.add("has-new-signal");
        setTimeout(() => fab.classList.remove("has-new-signal"), 3000);
      }
    }
  }
  knownSignalIds = nextIds;
}

async function fetchBotData() {
  try {
    const res = await fetch(`data/dashboard_data.json?t=${Date.now()}`, { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    dashboardData = await res.json();
    pulseAiForNewSignals(dashboardData);
    renderBotSnapshot();
  } catch (err) {
    console.warn("Could not load dashboard_data.json:", err);
  }
}

async function fetchLiveBrowserPrice() {
  const inst = getActiveInstrument();
  try {
    const res = await fetch(inst.tvScanUrl, {
      method: "POST",
      headers: { "Content-Type": "text/plain" },
      body: JSON.stringify({
        symbols: { tickers: [inst.tvSymbol] },
        columns: ["close", "change"],
      }),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    const row = data?.data?.[0]?.d;
    if (row && Number(row[0]) > 0) {
      liveBrowserQuote = {
        price: Number(row[0]),
        change_24h: Number(row[1] || 0),
        source: "LIVE",
      };
      renderLiveHeaderPrice();
    }
  } catch {
    renderLiveHeaderPrice();
  }
}

function getEffectiveMarketPrice() {
  if (liveBrowserQuote?.price) return liveBrowserQuote;
  const m = getActiveMarketSnapshot();
  if (m?.price) {
    const updatedStr = dashboardData?.updated_at_tehran || "";
    const shortTs = updatedStr.length >= 16 ? updatedStr.slice(5, 16) : updatedStr || "JSON";
    return {
      price: Number(m.price),
      change_24h: Number(m.change_24h || 0),
      source: shortTs,
    };
  }
  return null;
}

function renderLiveHeaderPrice() {
  const q = getEffectiveMarketPrice();
  const inst = getActiveInstrument();
  const nameEl = document.getElementById("hdr-sym-name");
  if (nameEl) nameEl.textContent = inst.symbol;
  document.title = `${inst.symbol} — Terminal`;

  if (!q) {
    document.getElementById("live-price").textContent = "--";
    document.getElementById("live-change").textContent = "--%";
    document.getElementById("live-feed-badge").textContent = "WAIT";
    return;
  }

  const chg = Number(q.change_24h || 0);
  const priceEl = document.getElementById("live-price");
  const nextPrice = Number(q.price);
  const prevPrice = prevBrowserPrice;
  prevBrowserPrice = Number.isFinite(nextPrice) ? nextPrice : prevBrowserPrice;

  priceEl.textContent = formatInstrumentPrice(q.price, inst.decimals, inst.isFx, inst.pricePrefix);
  priceEl.className = `mono ticker-val ${chg >= 0 ? "text-bull" : "text-bear"}`;
  if (prevPrice !== null && Number.isFinite(nextPrice) && Math.abs(nextPrice - prevPrice) > 1e-8) {
    void priceEl.offsetWidth;
    priceEl.classList.add(nextPrice > prevPrice ? "flash-up" : "flash-down");
  }

  const chgEl = document.getElementById("live-change");
  chgEl.textContent = `${chg >= 0 ? "+" : ""}${chg.toFixed(2)}%`;
  chgEl.className = `mono ticker-chg ${chg >= 0 ? "text-bull" : "text-bear"}`;

  document.getElementById("live-feed-badge").textContent = q.source;
  updateLiveSignalProgressBars(nextPrice);
}

function updateMarketAmbientGlow(bias = "NEUTRAL") {
  const glow = document.getElementById("market-ambient-glow");
  if (!glow) return;
  glow.className = `ambient-glow ${
    bias === "BULLISH" ? "glow-bull" : bias === "BEARISH" ? "glow-bear" : "glow-neutral"
  }`;
}

function renderBotSnapshot() {
  if (!dashboardData) return;
  renderLiveHeaderPrice();

  const m = getActiveMarketSnapshot();
  document.getElementById("last-updated-text").textContent = dashboardData.updated_at_tehran || "--";

  const biasEl = document.getElementById("htf-bias-badge");
  const bias = m.htf_bias || "NEUTRAL";
  biasEl.textContent =
    bias === "BULLISH" ? "MACRO BULL" : bias === "BEARISH" ? "MACRO BEAR" : "MACRO NEUTRAL";
  biasEl.className = `mono bias-ind ${bias === "BULLISH" ? "text-bull" : bias === "BEARISH" ? "text-bear" : "muted"}`;
  updateMarketAmbientGlow(bias);

  const inst = getActiveInstrument();
  const fp = (v) => (v != null ? formatInstrumentPrice(v, inst.decimals, inst.isFx, inst.pricePrefix) : "--");
  const i4h = m.indicators_4h || {};
  const i1h = m.indicators_1h || {};
  const i30 = m.indicators_30m || {};
  const i15 = m.indicators_15m || {};
  const i5 = m.indicators_5m || {};
  const spreadLabel =
    m.spread != null
      ? inst.isFx || m.spread_unit === "pips"
        ? `${Number(m.spread).toFixed(1)} pips`
        : m.spread_unit === "pts"
          ? `${Number(m.spread).toFixed(1)} pts`
          : `$${Number(m.spread).toFixed(2)}`
      : "--";
  let rows;
  if (activeSymbol === "AI") {
    const ai = dashboardData.ai_status || {};
    const bsum = ai.last_batch_summary || {};
    rows = [
      ["مدل جمینای", ai.model || "gemini-3.1-flash-lite"],
      ["وضعیت اجرا", ai.status || "در انتظار کندل 30M"],
      ["آخرین بررسی (UTC)", ai.updated_at_utc || "--"],
      ["نتیجه EUR/USD", bsum.EURUSD || "--"],
      ["نتیجه GBP/USD", bsum.GBPUSD || "--"],
      ["نتیجه BTC/USD", bsum.BTCUSD || "--"],
    ];
  } else {
    rows = [
      ["RSI / ADX (4H)", i4h.rsi != null ? `${i4h.rsi} / ${i4h.adx ?? "-"}` : "--"],
      ["EMA50 / 200 (4H)", i4h.ema_50 != null ? `${fp(i4h.ema_50)} / ${fp(i4h.ema_200)}` : "--"],
      ["RSI 1H (14)", i1h.rsi ?? "--"],
      ["ADX 1H", i1h.adx ?? "--"],
      ["EMA200 (1H)", fp(i1h.ema_200)],
      ["VWAP (15M / 5M)", i15.vwap != null ? `${fp(i15.vwap)} / ${fp(i5.vwap)}` : "--"],
      ["RSI 30M (14 / 7)", i30.rsi != null ? `${i30.rsi} / ${i30.rsi_7 ?? "-"}` : "--"],
      ["Stoch 30M (K/D)", i30.osc_k != null ? `${i30.osc_k} / ${i30.osc_d}` : "--"],
      ["RSI 15M (7)", i15.rsi_7 ?? "--"],
      ["Stoch 15M (K/D)", i15.osc_k != null ? `${i15.osc_k} / ${i15.osc_d}` : "--"],
      ["EMA200 (15M)", fp(i15.ema_200)],
      ["ATR 1H / 15M", i1h.atr != null ? `${i1h.atr} / ${i15.atr ?? "-"}` : "--"],
      ["RSI 5M (7)", i5.rsi_7 ?? "--"],
      ["Spread", spreadLabel],
    ];
  }

  document.getElementById("indicators-grid").innerHTML = rows
    .map(([k, v]) => `<div class="kv-row"><span class="muted">${escapeHtml(k)}</span><strong class="mono">${escapeHtml(v)}</strong></div>`)
    .join("");

  const aiBanner = document.getElementById("ai-status-banner");
  if (aiBanner) {
    if (activeSymbol === "AI") {
      const ai = dashboardData.ai_status || {};
      const statusTxt =
        ai.status === "ok"
          ? "فعال ✅"
          : ai.status === "disabled_no_key"
            ? "کلید API تنظیم نشده ⚠️"
            : ai.status === "api_error"
              ? `خطای API ❌ (${ai.detail || ""})`
              : "در انتظار اولین کندل 30M جدید";
      const sumPairs = Object.entries(ai.last_batch_summary || {})
        .map(([k, v]) => `${k}: ${v}`)
        .join(" | ");
      aiBanner.innerHTML = `<strong>🧪 ${escapeHtml(ai.model || "gemini-3.1-flash-lite")}</strong> · ${escapeHtml(statusTxt)}${
        sumPairs ? `<div class="muted mono" style="margin-top:4px;font-size:10.5px">${escapeHtml(sumPairs)}</div>` : ""
      }`;
      aiBanner.classList.remove("hidden");
    } else {
      aiBanner.classList.add("hidden");
    }
  }

  const riskWarnings = [m.news_warning, m.spread_warning].filter(Boolean).join(" | ");
  const reasonParts = [m.htf_text, m.reason_1h || "در انتظار اسکن بعدی...", riskWarnings].filter(Boolean);
  document.getElementById("bot-reason-box").textContent = reasonParts.join(" — ");

  renderNews(dashboardData.news || []);
  renderBotSignals(getActiveSignals());
  renderJournal();
  if (typeof window._recalcLot === "function") window._recalcLot();
}

function renderNews(news) {
  const el = document.getElementById("news-list");
  if (!news.length) {
    el.innerHTML = `<div class="muted" style="padding:20px;text-align:center">خبر USD مهمی وجود ندارد.</div>`;
    return;
  }

  const sorted = [...news].sort((a, b) => {
    if (a.is_today !== b.is_today) return a.is_today ? -1 : 1;
    return (a.date_utc || "").localeCompare(b.date_utc || "");
  });

  el.innerHTML = sorted
    .map((ev) => {
      const impactTag =
        ev.impact === "High"
          ? `<span class="tag tag-bear mono">HIGH</span>`
          : `<span class="tag tag-muted mono">MED</span>`;
      const todayTag = ev.is_today ? `<span class="tag tag-bull">امروز</span>` : "";
      const meta = [
        ev.forecast ? `Fc:${ev.forecast}` : "",
        ev.previous ? `Pr:${ev.previous}` : "",
        ev.actual ? `Ac:${ev.actual}` : "",
      ]
        .filter(Boolean)
        .join(" ");

      return `
        <div class="news-item ${ev.is_today ? "today" : ""}">
          <div>
            <div style="font-weight:600;font-size:12px">${escapeHtml(ev.title)}</div>
            <div class="muted mono">${escapeHtml(ev.tehran_date)} ${escapeHtml(ev.tehran_time)}${meta ? ` • ${escapeHtml(meta)}` : ""}</div>
          </div>
          <div class="row-xs">${todayTag}${impactTag}</div>
        </div>
      `;
    })
    .join("");
}

function parseSignalEngineLabel(timeframe = "", strategyName = "") {
  if (timeframe.includes("30M")) return "30M";
  if (timeframe.includes("15M")) return "15M";
  if (timeframe.includes("5M")) return "5M";
  if (timeframe.includes("1H")) return "1H";
  if (timeframe.includes("2H")) return "2H";
  return strategyName ? strategyName.slice(0, 14) : "Bot";
}

function computeAutoSignalTrade(sig, lotSize = selectedLot) {
  const sigCfg = getInstrumentConfig(sig.symbol || activeSymbol);
  const dec = Number(sig.decimals ?? sigCfg.decimals);
  const unitSize = sigCfg.unitSize;
  const entry = Number(sig.entry) || 0;
  const sl = Number(sig.stop_loss) || 0;
  const tp = Number(sig.take_profit) || 0;
  const direction = sig.direction || "BUY";
  const slUnits = Math.abs(entry - sl) / unitSize;
  const tpUnits = Math.abs(tp - entry) / unitSize;
  const commUnits = Number(sig.commission_pips ?? sigCfg.defaultCommUnits ?? 0);
  const usdPerUnit = lotSize * sigCfg.usdPerUnitPerLot;

  const autoOut = sig.auto_outcome || "OPEN";
  const beOut = sig.be_outcome || autoOut;
  let outcome = "OPEN";
  let netUnits = 0;

  if (autoOut === "TP_HIT") {
    outcome = "TP";
    netUnits = tpUnits - commUnits;
  } else if (autoOut === "SL_HIT") {
    outcome = "SL";
    netUnits = -slUnits - commUnits;
  } else if (autoOut === "EXPIRED") {
    outcome = "EXPIRED";
    netUnits = 0;
  } else if (autoOut === "TIME_EXIT") {
    const exitPx = Number(sig.exit_price ?? entry);
    const rawUnits = (direction === "SELL" ? entry - exitPx : exitPx - entry) / unitSize;
    netUnits = rawUnits - commUnits;
    outcome = netUnits >= 0 ? "TP" : "SL";
  } else if (beOut === "BE_HIT") {
    outcome = "BE";
    netUnits = -commUnits;
  }

  const pnlUsd = (outcome === "OPEN" || outcome === "EXPIRED") ? 0 : netUnits * usdPerUnit;
  const numPrefix = sig.signal_num != null ? `#${sig.signal_num} ` : "";

  return {
    id: `auto_${sig.id}`,
    signalId: sig.id,
    symbol: sig.symbol || sigCfg.symbol,
    unitLabel: sigCfg.unitLabel,
    isAuto: true,
    createdAt: sig.timestamp_utc || "",
    dateLabel: sig.timestamp_tehran || "--",
    direction,
    engine: parseSignalEngineLabel(sig.timeframe || "", sig.strategy_name || ""),
    outcome,
    autoOutcome: autoOut,
    beOutcome: beOut,
    pnl: Number(pnlUsd.toFixed(2)),
    netPips: Number(netUnits.toFixed(1)),
    slPips: Number(slUnits.toFixed(1)),
    tpPips: Number(tpUnits.toFixed(1)),
    note: `${numPrefix}${sig.strategy_name || ""}`.trim(),
  };
}

function getMergedJournal(lotSize = selectedLot) {
  const manual = getJournal().filter((j) => {
    const jsym = j.symbol || "EUR/USD";
    return jsym === activeSymbol;
  });
  const manualSigIds = new Set(manual.map((j) => j.signalId).filter(Boolean));
  const autoRows = getActiveSignals()
    .filter((s) => !manualSigIds.has(s.id))
    .map((s) => computeAutoSignalTrade(s, lotSize));

  return [...manual, ...autoRows].sort((a, b) => (b.createdAt || "").localeCompare(a.createdAt || ""));
}

function computeSignalProgress(sig, livePx) {
  const sl = Number(sig.stop_loss);
  const tp = Number(sig.take_profit);
  const px = Number(livePx);
  if (!Number.isFinite(sl) || !Number.isFinite(tp) || !Number.isFinite(px) || sl === tp) {
    return null;
  }
  const span = Math.abs(tp - sl);
  const distFromSl = sig.direction === "SELL" ? (sl - px) : (px - sl);
  const pct = Math.max(0, Math.min(100, (distFromSl / span) * 100));
  return {
    pct,
    towardsTp: sig.direction === "SELL" ? px <= Number(sig.entry) : px >= Number(sig.entry),
  };
}

function updateLiveSignalProgressBars(livePx) {
  if (!Number.isFinite(livePx)) return;
  const sigs = getActiveSignals();
  document.querySelectorAll("[data-prog-sig]").forEach((wrap) => {
    const id = wrap.getAttribute("data-prog-sig");
    const sig = sigs.find((s) => s.id === id);
    if (!sig) return;
    const prog = computeSignalProgress(sig, livePx);
    if (!prog) return;
    const fill = wrap.querySelector(".sl-tp-fill");
    const thumb = wrap.querySelector(".sl-tp-thumb");
    const lbl = wrap.querySelector(".sl-tp-pct");
    if (fill) fill.style.width = `${prog.pct.toFixed(1)}%`;
    if (thumb) {
      thumb.style.left = `${prog.pct.toFixed(1)}%`;
      thumb.style.borderColor = prog.towardsTp ? "#00E599" : "#FF4D6A";
    }
    if (lbl) lbl.textContent = `${prog.pct.toFixed(0)}% به TP`;
  });
}

function renderBotSignals(signals) {
  const el = document.getElementById("bot-signals-list");
  document.getElementById("signals-count-badge").textContent = String(signals.length);

  const visibleSignals = signals.filter((s) => {
    const isClosed = s.auto_outcome === "TP_HIT" || s.auto_outcome === "SL_HIT" || s.auto_outcome === "TIME_EXIT" || s.auto_outcome === "EXPIRED";
    if (signalRailFilter === "OPEN") return !isClosed;
    if (signalRailFilter === "CLOSED") return isClosed;
    return true;
  });

  if (!visibleSignals.length) {
    el.innerHTML = `<div class="muted" style="padding:26px 14px;text-align:center">${
      signals.length
        ? "سیگنالی مطابق فیلتر فعلی در این نماد وجود ندارد."
        : `سیگنال جدیدی برای ${escapeHtml(activeSymbol)} ثبت نشده است.`
    }</div>`;
    return;
  }

  const manualMap = new Map(
    getJournal()
      .filter((j) => j.signalId)
      .map((j) => [j.signalId, j])
  );
  const latestOpenId = (signals.find((x) => !x.auto_outcome || x.auto_outcome === "OPEN") || {}).id || null;
  const livePx = getEffectiveMarketPrice()?.price;

  el.innerHTML = visibleSignals
    .map((s, idx) => {
      const manualEntry = manualMap.get(s.id);
      const isClosed = Boolean(manualEntry) || s.auto_outcome === "TP_HIT" || s.auto_outcome === "SL_HIT" || s.auto_outcome === "TIME_EXIT" || s.auto_outcome === "EXPIRED";
      const isLatestActive = !isClosed && s.id === latestOpenId;
      const radarDot = !isClosed ? `<span class="radar-dot ${s.direction === "SELL" ? "bear" : ""}" aria-hidden="true"></span>` : "";
      const dirTag =
        s.direction === "BUY"
          ? `<span class="tag tag-bull mono">${radarDot}BUY</span>`
          : `<span class="tag tag-bear mono">${radarDot}SELL</span>`;

      const autoTrade = computeAutoSignalTrade(s, selectedLot);
      const sigCfg = getInstrumentConfig(s.symbol || activeSymbol);
      const dec = Number(s.decimals ?? sigCfg.decimals);
      const fmtLvl = (v) => formatInstrumentPrice(v, dec, sigCfg.isFx, sigCfg.pricePrefix);
      const uLbl = autoTrade.unitLabel;
      const peakVal = Number(s.max_profit_pips ?? s.max_profit_pts ?? 0);

      let rowClass = isLatestActive ? "is-open is-latest-active" : "is-open";
      let statusTopTag = "";
      const isPendingLimit = s.order_type === "LIMIT" && (s.limit_status || "PENDING") === "PENDING" && s.auto_outcome === "OPEN";
      let autoPill = isPendingLimit
        ? `<span class="auto-pill open"><span class="pulse-dot soft"></span> سفارش لیمیت (در انتظار پرشدن)</span>`
        : `<span class="auto-pill open"><span class="pulse-dot soft"></span> در جریان (رصد خودکار)</span>`;
      if (manualEntry) {
        const mPnl = Number(manualEntry.pnl) || 0;
        const isWinM = mPnl > 0 || manualEntry.outcome === "TP" || manualEntry.outcome === "MANUAL_PROFIT";
        const isLossM = mPnl < 0 || manualEntry.outcome === "SL" || manualEntry.outcome === "MANUAL_LOSS";
        rowClass = isWinM ? "is-win" : isLossM ? "is-loss" : "";
        statusTopTag = `<span class="tag ${isWinM ? "tag-bull" : isLossM ? "tag-bear" : "tag-muted"}">${
          isWinM ? "با سود بسته شد" : isLossM ? "با ضرر بسته شد" : "سر‌به‌سر"
        }</span>`;
        autoPill = `<span class="auto-pill ${isWinM ? "win" : isLossM ? "loss" : "be"}">${
          isWinM ? "✅ سود دستی" : isLossM ? "🛑 ضرر دستی" : "⚖️ سر‌به‌سر"
        } · <span class="mono">${formatMoney(mPnl)}</span></span>`;
      } else if (s.auto_outcome === "TP_HIT") {
        rowClass = "is-win";
        statusTopTag = `<span class="tag tag-bull">تارگت خورد</span>`;
        autoPill = `<span class="auto-pill win">🎯 سیگنال تارگت خورد · <span class="mono">+${autoTrade.netPips.toFixed(1)}${uLbl} (${formatMoney(autoTrade.pnl)})</span></span>`;
      } else if (s.auto_outcome === "SL_HIT") {
        rowClass = "is-loss";
        statusTopTag = `<span class="tag tag-bear">استاپ خورد</span>`;
        const peakTxt = peakVal > 0 ? ` · اوج +${peakVal.toFixed(1)}${uLbl}` : "";
        autoPill = `<span class="auto-pill loss">🛑 سیگنال استاپ خورد · <span class="mono">${autoTrade.netPips.toFixed(1)}${uLbl} (${formatMoney(autoTrade.pnl)})</span>${escapeHtml(peakTxt)}</span>`;
      } else if (s.auto_outcome === "EXPIRED") {
        rowClass = "";
        statusTopTag = `<span class="tag tag-muted">منقضی شده</span>`;
        autoPill = `<span class="auto-pill be">⌛ سفارش لیمیت منقضی شد (بدون معامله)</span>`;
      } else if (s.auto_outcome === "TIME_EXIT") {
        const isPos = autoTrade.pnl >= 0;
        rowClass = isPos ? "is-win" : "is-loss";
        statusTopTag = `<span class="tag ${isPos ? "tag-bull" : "tag-bear"}">خروج ساعتی</span>`;
        const signedU = `${autoTrade.netPips >= 0 ? "+" : ""}${autoTrade.netPips.toFixed(1)}${uLbl}`;
        autoPill = `<span class="auto-pill ${isPos ? "win" : "loss"}">⏱ خروج ساعتی · <span class="mono">${signedU} (${formatMoney(autoTrade.pnl)})</span></span>`;
      } else if (s.be_outcome === "BE_HIT") {
        rowClass = isLatestActive ? "is-open is-latest-active" : "is-open";
        statusTopTag = `<span class="tag tag-muted">ریسک‌فری</span>`;
        autoPill = `<span class="auto-pill be">🛡️ سیگنال ریسک‌فری شد (BE)</span>`;
      }

      let progressBarHtml = "";
      if (!isClosed) {
        const prog = livePx != null ? computeSignalProgress(s, livePx) : null;
        const pct = prog ? prog.pct : 50;
        const thumbColor = prog && !prog.towardsTp ? "var(--bear)" : "var(--bull)";
        const pctLbl = prog ? `${prog.pct.toFixed(0)}% به TP` : "در حال رصد";
        progressBarHtml = `
          <div class="sl-tp-wrap" data-prog-sig="${escapeHtml(s.id)}">
            <div class="sl-tp-meta mono">
              <span class="text-bear">SL ${escapeHtml(fmtLvl(s.stop_loss))}</span>
              <span class="sl-tp-pct">${pctLbl}</span>
              <span class="text-bull">TP ${escapeHtml(fmtLvl(s.take_profit))}</span>
            </div>
            <div class="sl-tp-track">
              <div class="sl-tp-fill" style="width:${pct.toFixed(1)}%"></div>
              <div class="sl-tp-thumb" style="left:${pct.toFixed(1)}%;border-color:${thumbColor}"></div>
            </div>
          </div>`;
      }

      const beTag = !manualEntry && s.auto_outcome === "SL_HIT" && s.be_outcome === "BE_HIT" ? `<span class="tag tag-accent mono">BE@1R</span>` : "";
      const numTag = s.signal_num != null ? `<span class="tag tag-muted mono">#${escapeHtml(s.signal_num)}</span>` : "";
      const symTag = activeSymbol === "AI" && s.symbol ? `<span class="tag tag-accent mono">${escapeHtml(s.symbol)}</span>` : "";
      const confTag = activeSymbol === "AI" && s.confidence != null ? `<span class="tag tag-muted mono">${escapeHtml(s.confidence)}%</span>` : "";
      const manualTag = manualEntry ? `<span class="tag tag-accent">بسته دستی</span>` : "";
      const delayMs = Math.min(idx * 35, 280);

      const levelBoxHtml = `
        <div class="sig-lvl mono">
          <div><span class="muted">IN</span><span>${escapeHtml(fmtLvl(s.entry))}</span></div>
          <div><span class="muted">SL</span><span class="text-bear">${escapeHtml(fmtLvl(s.stop_loss))}</span></div>
          <div><span class="muted">TP</span><span class="text-bull">${escapeHtml(fmtLvl(s.take_profit))}</span></div>
          <div><span class="muted">R:R</span><span>1:${escapeHtml(s.rr_ratio)}</span></div>
        </div>`;

      if (isClosed) {
        const isExpanded = expandedSignalIds.has(s.id);
        return `
          <div class="sig-row ${rowClass} is-compact ${isExpanded ? "is-expanded" : ""}" data-compact-sig="${escapeHtml(s.id)}" style="animation-delay:${delayMs}ms">
            <div class="sig-compact-head">
              <div class="row-xs">
                ${numTag}
                ${symTag}
                ${dirTag}
                ${autoPill}
                ${beTag}
                ${manualTag}
              </div>
              <div class="row-xs">
                <span class="muted mono">${escapeHtml((s.timestamp_tehran || "").slice(5))}</span>
                <span class="sig-expand-ic" aria-hidden="true">▾</span>
              </div>
            </div>
            <div class="sig-compact-body">
              <div class="sig-top">
                <strong style="font-size:11.5px">${escapeHtml(s.strategy_name)}</strong>
                ${confTag}
              </div>
              ${levelBoxHtml}
              <div class="sig-foot-auto">
                <span class="muted mono">${escapeHtml(s.timestamp_tehran)}</span>
                <button class="mini-act" data-sig-edit="${escapeHtml(s.id)}" title="ثبت دستی سود یا ضرر">ویرایش</button>
              </div>
            </div>
          </div>
        `;
      }

      return `
        <div class="sig-row ${rowClass}" style="animation-delay:${delayMs}ms">
          <div class="sig-top">
            <div class="row-xs">
              ${numTag}
              ${symTag}
              ${dirTag}
              ${confTag}
              <strong style="font-size:12px">${escapeHtml(s.strategy_name)}</strong>
            </div>
            <div class="row-xs">
              ${statusTopTag}
              ${beTag}
              ${manualTag}
              <span class="muted mono">${escapeHtml(s.timestamp_tehran)}</span>
            </div>
          </div>
          ${levelBoxHtml}
          ${progressBarHtml}
          <div class="sig-foot-auto">
            ${autoPill}
            <button class="mini-act" data-sig-edit="${escapeHtml(s.id)}" title="ثبت دستی سود یا ضرر">ویرایش</button>
          </div>
        </div>
      `;
    })
    .join("");

  el.querySelectorAll("[data-compact-sig]").forEach((row) => {
    row.addEventListener("click", (e) => {
      if (e.target.closest("[data-sig-edit]")) return;
      const sigId = row.getAttribute("data-compact-sig");
      if (!sigId) return;
      const expanded = row.classList.toggle("is-expanded");
      if (expanded) expandedSignalIds.add(sigId);
      else expandedSignalIds.delete(sigId);
    });
  });

  el.querySelectorAll("[data-sig-edit]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const sigId = btn.getAttribute("data-sig-edit");
      const sig = signals.find((x) => x.id === sigId);
      if (sig) openQuickEditModal(sig);
    });
  });
}

function openQuickEditModal(sig) {
  const modal = document.getElementById("quick-edit-modal");
  const amtInput = document.getElementById("qe-amount");
  const resetBtn = document.getElementById("qe-reset");
  if (!modal || !amtInput) return;

  const existing = getJournal().find((j) => j.signalId === sig.id);
  const autoTrade = computeAutoSignalTrade(sig, selectedLot);
  const initialLoss = existing
    ? Number(existing.pnl) < 0 || existing.outcome === "MANUAL_LOSS" || existing.outcome === "SL"
    : sig.auto_outcome === "SL_HIT" || (sig.auto_outcome === "TIME_EXIT" && autoTrade.pnl < 0);

  document.getElementById("qe-signal-id").value = sig.id;
  const numPart = sig.signal_num != null ? `#${sig.signal_num} ` : "";
  document.getElementById("qe-subtitle").textContent = `${numPart}${sig.direction} · ${sig.symbol || activeSymbol}`;

  setQuickEditType(initialLoss ? "LOSS" : "PROFIT");
  if (existing) {
    amtInput.value = Math.abs(Number(existing.pnl) || 0).toFixed(2);
    resetBtn?.classList.remove("hidden");
  } else {
    amtInput.value = autoTrade.outcome !== "OPEN" ? Math.abs(autoTrade.pnl).toFixed(2) : "";
    resetBtn?.classList.add("hidden");
  }

  modal.classList.remove("hidden");
  setTimeout(() => {
    amtInput.focus();
    amtInput.select();
  }, 20);
}

function setQuickEditType(qtype) {
  const typeEl = document.getElementById("qe-type");
  if (typeEl) typeEl.value = qtype;
  document.querySelectorAll("#qe-type-switch .dir-btn").forEach((b) => {
    b.classList.toggle("active", b.getAttribute("data-qtype") === qtype);
  });
}

function setupQuickEditModal() {
  const modal = document.getElementById("quick-edit-modal");
  const form = document.getElementById("qe-form");
  if (!modal || !form) return;

  const closeModal = () => modal.classList.add("hidden");

  document.querySelectorAll("#qe-type-switch .dir-btn").forEach((btn) => {
    btn.addEventListener("click", () => setQuickEditType(btn.getAttribute("data-qtype")));
  });

  document.getElementById("btn-close-qe")?.addEventListener("click", closeModal);
  document.getElementById("btn-cancel-qe")?.addEventListener("click", closeModal);
  modal.addEventListener("click", (e) => {
    if (e.target === modal) closeModal();
  });

  document.getElementById("qe-reset")?.addEventListener("click", () => {
    const sigId = document.getElementById("qe-signal-id").value;
    if (!sigId) return;
    saveJournal(getJournal().filter((x) => x.signalId !== sigId));
    closeModal();
    renderBotSignals(getActiveSignals());
    renderJournal();
  });

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const sigId = document.getElementById("qe-signal-id").value;
    const sig = getActiveSignals().find((x) => x.id === sigId);
    const qtype = document.getElementById("qe-type").value;
    const mag = Math.abs(Number(document.getElementById("qe-amount").value) || 0);
    const signedPnl = qtype === "LOSS" ? -mag : mag;

    const entry = {
      id: `tr_${Date.now()}_${Math.random().toString(16).slice(2, 6)}`,
      signalId: sigId,
      symbol: sig?.symbol || activeSymbol,
      createdAt: sig?.timestamp_utc || new Date().toISOString(),
      dateLabel: sig?.timestamp_tehran || new Date().toLocaleString("fa-IR", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }),
      direction: sig?.direction || "BUY",
      engine: parseSignalEngineLabel(sig?.timeframe || "", sig?.strategy_name || ""),
      outcome: mag === 0 ? "BE" : (qtype === "LOSS" ? "MANUAL_LOSS" : "MANUAL_PROFIT"),
      pnl: Number(signedPnl.toFixed(2)),
      note: `${sig?.signal_num != null ? `#${sig.signal_num} ` : ""}${sig?.strategy_name || "بستن دستی"}`.trim(),
    };

    const next = getJournal().filter((x) => x.signalId !== sigId);
    next.unshift(entry);
    saveJournal(next);
    closeModal();
    renderBotSignals(getActiveSignals());
    renderJournal();
  });
}

function setDirectionState(dir) {
  document.getElementById("tf-direction").value = dir;
  document.querySelectorAll("#dir-switch .dir-btn").forEach((b) => {
    b.classList.toggle("active", b.getAttribute("data-dir") === dir);
  });
}

function setOutcomeState(outcome) {
  document.getElementById("tf-outcome").value = outcome;
  document.querySelectorAll("#outcome-grid .out-btn").forEach((b) => {
    b.classList.toggle("active", b.getAttribute("data-preset") === outcome);
  });
}

function handleSignalQuickAction(sig, action) {
  const alreadyLogged = getJournal().some((j) => j.signalId === sig.id);
  if (alreadyLogged) {
    const ok = confirm("این سیگنال قبلاً در ژورنال ثبت شده است. آیا می‌خواهید دوباره آن را ثبت کنید؟");
    if (!ok) return;
  }

  const settings = getSettings();
  const baseRisk = settings.defaultRisk || 10;

  let engineValue = "Manual";
  if (sig.timeframe.includes("30M")) engineValue = "30M";
  else if (sig.timeframe.includes("15M")) engineValue = "15M";
  else if (sig.timeframe.includes("5M")) engineValue = "5M";
  else if (sig.timeframe.includes("1H")) engineValue = "1H";

  switchView("journal");

  document.getElementById("tf-signal-id").value = sig.id;
  setDirectionState(sig.direction);
  document.getElementById("tf-engine").value = engineValue;
  setOutcomeState(action);
  const numPrefix = sig.signal_num != null ? `#${sig.signal_num} ` : "";
  document.getElementById("tf-note").value = `${numPrefix}${sig.strategy_name} (${sig.entry})`;

  const pnlInput = document.getElementById("tf-pnl");
  if (action === "TP") pnlInput.value = (baseRisk * Number(sig.rr_ratio || 2)).toFixed(2);
  else if (action === "SL") pnlInput.value = (-baseRisk).toFixed(2);
  else if (action === "BE") pnlInput.value = "0";
  else {
    pnlInput.value = "";
    pnlInput.focus();
  }
}

// ─── Journal Analytics & Equity Curve ───────────────────────────────────────

function computeJournalStats(journal) {
  const closedTrades = journal.filter((t) => t.outcome !== "OPEN" && t.outcome !== "EXPIRED");
  const openCount = journal.filter((t) => t.outcome === "OPEN").length;
  const total = closedTrades.length;
  let wins = 0;
  let losses = 0;
  let bes = 0;
  let grossProfit = 0;
  let grossLoss = 0;
  let maxStreak = 0;
  let curStreak = 0;
  const byEngine = {};

  const chrono = [...closedTrades].sort((a, b) => (a.createdAt || "").localeCompare(b.createdAt || ""));
  const equityPoints = [0];

  chrono.forEach((t) => {
    const pnl = Number(t.pnl) || 0;
    const isWin = t.outcome === "TP" || t.outcome === "MANUAL_PROFIT" || (t.outcome !== "BE" && pnl > 0);
    const isLoss = t.outcome === "SL" || t.outcome === "MANUAL_LOSS" || (t.outcome !== "BE" && pnl < 0);

    if (t.outcome === "BE" || pnl === 0) {
      bes++;
      curStreak = 0;
    } else if (isWin) {
      wins++;
      grossProfit += Math.abs(pnl);
      curStreak++;
      if (curStreak > maxStreak) maxStreak = curStreak;
    } else if (isLoss) {
      losses++;
      grossLoss += Math.abs(pnl);
      curStreak = 0;
    }

    equityPoints.push(equityPoints[equityPoints.length - 1] + pnl);

    const eng = t.engine || "Manual";
    if (!byEngine[eng]) byEngine[eng] = { wins: 0, losses: 0, bes: 0, pnl: 0, total: 0 };
    byEngine[eng].total++;
    byEngine[eng].pnl += pnl;
    if (t.outcome === "BE" || pnl === 0) byEngine[eng].bes++;
    else if (isWin) byEngine[eng].wins++;
    else byEngine[eng].losses++;
  });

  const decided = wins + losses;
  const winRate = decided > 0 ? (wins / decided) * 100 : 0;
  const netPnl = grossProfit - grossLoss;
  const profitFactor = grossLoss > 0 ? grossProfit / grossLoss : grossProfit > 0 ? 99.9 : 0;
  const avgWin = wins > 0 ? grossProfit / wins : 0;
  const avgLoss = losses > 0 ? grossLoss / losses : 0;

  return {
    total,
    openCount,
    wins,
    losses,
    bes,
    winRate,
    netPnl,
    grossProfit,
    grossLoss,
    profitFactor,
    avgWin,
    avgLoss,
    maxStreak,
    equityPoints,
    byEngine,
  };
}

function renderEquityCurve(points) {
  const canvas = document.getElementById("equity-canvas");
  if (!canvas || !canvas.parentElement) return;
  const parentWidth = canvas.parentElement.clientWidth;
  if (parentWidth <= 0) return;

  const ctx = canvas.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const width = Math.max(240, parentWidth - 32);
  const height = 170;
  canvas.width = width * dpr;
  canvas.height = height * dpr;
  canvas.style.width = `${width}px`;
  canvas.style.height = `${height}px`;
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, width, height);

  if (!points || points.length < 2) {
    ctx.fillStyle = "#8a9bb0";
    ctx.font = "12px Vazirmatn, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText("پس از بسته شدن اولین سیگنال، نمودار رشد سرمایه خودکار رسم می‌شود.", width / 2, height / 2);
    return;
  }

  const padX = 14;
  const padY = 18;
  const minVal = Math.min(...points, 0);
  const maxVal = Math.max(...points, 0);
  const span = maxVal - minVal || 1;

  const toX = (i) => padX + (i / (points.length - 1)) * (width - padX * 2);
  const toY = (v) => height - padY - ((v - minVal) / span) * (height - padY * 2);

  const zeroY = toY(0);
  ctx.strokeStyle = "rgba(148, 163, 184, 0.16)";
  ctx.setLineDash([4, 4]);
  ctx.beginPath();
  ctx.moveTo(padX, zeroY);
  ctx.lineTo(width - padX, zeroY);
  ctx.stroke();
  ctx.setLineDash([]);

  const isDark = isDarkTheme();
  const bullColor = isDark ? "#00E599" : "#059669";
  const bearColor = isDark ? "#FF4D6A" : "#DC2626";
  const bullGlow = isDark ? "rgba(0, 229, 153, 0.24)" : "rgba(5, 150, 105, 0.20)";
  const bearGlow = isDark ? "rgba(255, 77, 106, 0.24)" : "rgba(220, 38, 38, 0.18)";
  const fadeEnd = isDark ? "rgba(8, 10, 15, 0)" : "rgba(255, 255, 255, 0)";

  const lastVal = points[points.length - 1];
  const lineColor = lastVal >= 0 ? bullColor : bearColor;

  const grad = ctx.createLinearGradient(0, 0, 0, height);
  grad.addColorStop(0, lastVal >= 0 ? bullGlow : bearGlow);
  grad.addColorStop(1, fadeEnd);

  const coords = points.map((v, i) => ({ x: toX(i), y: toY(v), v }));

  ctx.beginPath();
  ctx.moveTo(coords[0].x, coords[0].y);
  for (let i = 1; i < coords.length; i++) {
    const prev = coords[i - 1];
    const curr = coords[i];
    const midX = (prev.x + curr.x) / 2;
    const midY = (prev.y + curr.y) / 2;
    ctx.quadraticCurveTo(prev.x, prev.y, midX, midY);
    if (i === coords.length - 1) ctx.lineTo(curr.x, curr.y);
  }
  ctx.strokeStyle = lineColor;
  ctx.lineWidth = 2.4;
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  ctx.stroke();

  ctx.lineTo(coords[coords.length - 1].x, height - padY);
  ctx.lineTo(coords[0].x, height - padY);
  ctx.closePath();
  ctx.fillStyle = grad;
  ctx.fill();

  coords.forEach((pt, i) => {
    if (i === 0) return;
    const up = pt.v >= coords[i - 1].v;
    ctx.beginPath();
    ctx.arc(pt.x, pt.y, i === coords.length - 1 ? 4 : 2.6, 0, Math.PI * 2);
    ctx.fillStyle = up ? bullColor : bearColor;
    ctx.fill();
  });
}

function outcomeTag(outcome) {
  switch (outcome) {
    case "TP": return `<span class="tag tag-bull">تارگت (TP)</span>`;
    case "SL": return `<span class="tag tag-bear">استاپ (SL)</span>`;
    case "OPEN": return `<span class="tag tag-accent">در جریان</span>`;
    case "MANUAL_PROFIT": return `<span class="tag tag-bull">سود دستی</span>`;
    case "MANUAL_LOSS": return `<span class="tag tag-bear">ضرر دستی</span>`;
    case "BE": return `<span class="tag tag-muted">BE</span>`;
    default: return escapeHtml(outcome);
  }
}

function renderJournal() {
  const merged = getMergedJournal(selectedLot);
  const stats = computeJournalStats(merged);

  const wrEl = document.getElementById("kpi-winrate");
  wrEl.textContent = `${stats.winRate.toFixed(1)}%`;
  wrEl.className = `mono tel-val ${stats.winRate >= 50 ? "text-bull" : stats.total ? "text-bear" : ""}`;
  document.getElementById("kpi-record").textContent = `${stats.wins}W / ${stats.losses}L / ${stats.bes}BE`;

  const wrArc = document.getElementById("kpi-wr-arc");
  if (wrArc) {
    const circ = 75.4;
    const ratio = Math.max(0, Math.min(100, stats.winRate)) / 100;
    wrArc.style.strokeDashoffset = String((circ * (1 - ratio)).toFixed(2));
    wrArc.style.stroke = stats.winRate >= 50 || !stats.total ? "var(--bull)" : "var(--bear)";
  }

  const pnlEl = document.getElementById("kpi-pnl");
  pnlEl.textContent = formatMoney(stats.netPnl);
  pnlEl.className = `mono tel-val ${stats.netPnl > 0 ? "text-bull" : stats.netPnl < 0 ? "text-bear" : ""}`;
  document.getElementById("kpi-gross").textContent = `+$${stats.grossProfit.toFixed(1)} / -$${stats.grossLoss.toFixed(1)}`;

  const sparkSvg = document.getElementById("kpi-pnl-spark");
  const sparkLine = document.getElementById("kpi-pnl-line");
  if (sparkSvg && sparkLine) {
    const pts = stats.equityPoints.length >= 2 ? stats.equityPoints : [0, 0];
    const minP = Math.min(...pts, 0);
    const maxP = Math.max(...pts, 0);
    const spanP = maxP - minP || 1;
    const mapped = pts
      .map((v, i) => {
        const x = (i / (pts.length - 1)) * 68;
        const y = 20 - ((v - minP) / spanP) * 18;
        return `${x.toFixed(1)},${y.toFixed(1)}`;
      })
      .join(" ");
    sparkLine.setAttribute("points", mapped);
    sparkSvg.style.color = stats.netPnl >= 0 ? "var(--bull)" : "var(--bear)";
  }

  document.getElementById("kpi-pf").textContent = stats.profitFactor >= 99 ? "∞" : stats.profitFactor.toFixed(2);
  document.getElementById("kpi-avg-rr").textContent = `Avg +$${stats.avgWin.toFixed(1)} / -$${stats.avgLoss.toFixed(1)}`;

  document.getElementById("kpi-total").textContent = String(stats.total);
  document.getElementById("kpi-streak").textContent =
    stats.openCount > 0 ? `Streak: ${stats.maxStreak} · ${stats.openCount} باز` : `Streak: ${stats.maxStreak}`;

  renderEquityCurve(stats.equityPoints);

  const bdEl = document.getElementById("engine-breakdown");
  const engines = Object.entries(stats.byEngine);
  if (!engines.length) {
    bdEl.innerHTML = "";
  } else {
    bdEl.innerHTML = engines
      .map(([eng, info]) => {
        const dec = info.wins + info.losses;
        const wr = dec > 0 ? ((info.wins / dec) * 100).toFixed(0) : "0";
        return `
          <div class="bd-cell">
            <strong class="mono">${escapeHtml(eng)}</strong>
            <span class="mono muted">${wr}% (${info.wins}W/${info.losses}L)</span>
            <span class="mono ${info.pnl >= 0 ? "text-bull" : "text-bear"}">${formatMoney(info.pnl)}</span>
          </div>
        `;
      })
      .join("");
  }

  const filtered = merged.filter((t) => {
    const pnl = Number(t.pnl) || 0;
    if (currentFilter === "OPEN") return t.outcome === "OPEN";
    if (currentFilter === "WIN") return t.outcome !== "OPEN" && (pnl > 0 || t.outcome === "TP" || t.outcome === "MANUAL_PROFIT");
    if (currentFilter === "LOSS") return t.outcome !== "OPEN" && (pnl < 0 || t.outcome === "SL" || t.outcome === "MANUAL_LOSS");
    return true;
  });

  const tbody = document.getElementById("journal-tbody");
  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="7" class="muted" style="text-align:center;padding:24px">معامله‌ای برای این فیلتر ثبت نشده است.</td></tr>`;
  } else {
    tbody.innerHTML = filtered
      .map((t) => {
        const pnl = Number(t.pnl) || 0;
        const dirTag = t.direction === "BUY" ? `<span class="text-bull">BUY</span>` : `<span class="text-bear">SELL</span>`;
        const pnlTxt = t.outcome === "OPEN" ? `<span class="muted">در جریان</span>` : formatMoney(pnl);
        const srcBadge = t.isAuto ? `<span class="tag tag-muted">خودکار</span>` : `<span class="tag tag-accent">دستی</span>`;
        const actionCol = t.isAuto
          ? srcBadge
          : `<button class="btn-ghost danger" data-del-trade="${escapeHtml(t.id)}">حذف</button>`;
        return `
          <tr>
            <td class="mono muted">${escapeHtml(t.dateLabel)}</td>
            <td class="mono">${dirTag}</td>
            <td class="mono">${escapeHtml(t.engine)}</td>
            <td>${outcomeTag(t.outcome)}</td>
            <td class="mono ${t.outcome === "OPEN" ? "" : (pnl > 0 ? "text-bull" : pnl < 0 ? "text-bear" : "")}">${pnlTxt}</td>
            <td title="${escapeHtml(t.note)}">${escapeHtml((t.note || "-").slice(0, 28))}</td>
            <td>${actionCol}</td>
          </tr>
        `;
      })
      .join("");

    tbody.querySelectorAll("[data-del-trade]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const id = btn.getAttribute("data-del-trade");
        saveJournal(getJournal().filter((x) => x.id !== id));
        renderJournal();
        renderBotSignals(getActiveSignals());
      });
    });
  }
}

function setupTradeForm() {
  const form = document.getElementById("trade-form");
  const pnlInput = document.getElementById("tf-pnl");

  document.querySelectorAll("#dir-switch .dir-btn").forEach((btn) => {
    btn.addEventListener("click", () => setDirectionState(btn.getAttribute("data-dir")));
  });

  document.querySelectorAll("#outcome-grid .out-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const preset = btn.getAttribute("data-preset");
      setOutcomeState(preset);
      const risk = getSettings().defaultRisk || 10;
      if (preset === "BE") pnlInput.value = "0";
      else if (preset === "SL" && !pnlInput.value) pnlInput.value = (-risk).toFixed(2);
      else if (preset === "TP" && !pnlInput.value) pnlInput.value = (risk * 2).toFixed(2);
      else pnlInput.focus();
    });
  });

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const outcome = document.getElementById("tf-outcome").value;
    let pnlVal = Number(pnlInput.value || 0);

    if ((outcome === "SL" || outcome === "MANUAL_LOSS") && pnlVal > 0) pnlVal = -pnlVal;
    if ((outcome === "TP" || outcome === "MANUAL_PROFIT") && pnlVal < 0) pnlVal = Math.abs(pnlVal);
    if (outcome === "BE") pnlVal = 0;

    const now = new Date();
    const entry = {
      id: `tr_${Date.now()}_${Math.random().toString(16).slice(2, 6)}`,
      signalId: document.getElementById("tf-signal-id").value || null,
      symbol: activeSymbol,
      createdAt: now.toISOString(),
      dateLabel: now.toLocaleString("fa-IR", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }),
      direction: document.getElementById("tf-direction").value,
      engine: document.getElementById("tf-engine").value,
      outcome,
      pnl: Number(pnlVal.toFixed(2)),
      note: document.getElementById("tf-note").value.trim(),
    };

    const journal = getJournal().filter((x) => !entry.signalId || x.signalId !== entry.signalId);
    journal.unshift(entry);
    saveJournal(journal);

    form.reset();
    document.getElementById("tf-signal-id").value = "";
    setDirectionState("BUY");
    setOutcomeState("TP");
    renderJournal();
    renderBotSignals(getActiveSignals());
  });

  document.querySelectorAll("#journal-filter-btns .tf-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#journal-filter-btns .tf-item").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      currentFilter = btn.getAttribute("data-filter");
      renderJournal();
    });
  });

  document.getElementById("btn-export-json").addEventListener("click", () => {
    const blob = new Blob([JSON.stringify(getJournal(), null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `gold_journal_${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });

  document.getElementById("btn-export-csv").addEventListener("click", () => {
    const rows = [["Date", "Direction", "Engine", "Outcome", "PnL", "Note"]];
    getJournal().forEach((t) => {
      rows.push([t.createdAt, t.direction, t.engine, t.outcome, t.pnl, (t.note || "").replace(/"/g, '""')]);
    });
    const csv = rows.map((r) => r.map((c) => `"${c}"`).join(",")).join("\n");
    const blob = new Blob(["\uFEFF" + csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `gold_journal_${new Date().toISOString().slice(0, 10)}.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });

  document.getElementById("input-import-json").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const imported = JSON.parse(await file.text());
      if (!Array.isArray(imported)) throw new Error("Invalid");
      const current = getJournal();
      const seen = new Set(current.map((x) => x.id));
      const merged = [...current];
      imported.forEach((item) => {
        if (item?.id && !seen.has(item.id)) {
          merged.push(item);
          seen.add(item.id);
        }
      });
      merged.sort((a, b) => (b.createdAt || "").localeCompare(a.createdAt || ""));
      saveJournal(merged);
      renderJournal();
      alert(`${imported.length} رکورد ایمپورت شد.`);
    } catch {
      alert("فایل JSON معتبر نیست.");
    }
    e.target.value = "";
  });

  document.getElementById("btn-clear-journal").addEventListener("click", () => {
    if (confirm("کل تاریخچه ژورنال پاک شود؟")) {
      saveJournal([]);
      renderJournal();
      if (dashboardData) renderBotSignals(getActiveSignals());
    }
  });
}

function setupLotCalculator() {
  const bal = document.getElementById("calc-balance");
  const rPct = document.getElementById("calc-risk-pct");
  const sl = document.getElementById("calc-sl-dist");
  const unitBadge = document.getElementById("calc-unit-badge");
  const slLabel = document.getElementById("calc-sl-label");

  const recalc = () => {
    const inst = getActiveInstrument();
    if (unitBadge) unitBadge.textContent = inst.calcBadge;
    if (slLabel) slLabel.textContent = inst.calcLabel;

    const b = Math.max(0, Number(bal.value) || 0);
    const p = Math.max(0, Number(rPct.value) || 0);
    const s = Math.max(0.1, Number(sl.value) || 0.1);
    const riskUsd = b * (p / 100);
    const valuePerUnitPerLot = inst.usdPerUnitPerLot;
    const lot = riskUsd / (s * valuePerUnitPerLot);
    document.getElementById("calc-lot-out").textContent = lot.toFixed(2);
    document.getElementById("calc-risk-usd").textContent = `$${riskUsd.toFixed(2)}`;
    document.getElementById("calc-tp2-usd").textContent = `+$${(riskUsd * 2).toFixed(2)}`;
  };

  window._recalcLot = recalc;
  [bal, rPct, sl].forEach((el) => el.addEventListener("input", recalc));
  recalc();
}

// ─── AI Mini Chatbot ────────────────────────────────────────────────────────

function buildLiveAiContext() {
  const q = getEffectiveMarketPrice();
  const m = getActiveMarketSnapshot();
  const stats = computeJournalStats(getMergedJournal(selectedLot));
  const todayNews = (dashboardData?.news || []).filter((n) => n.is_today);
  const recentSignals = getActiveSignals().slice(0, 5);
  const activeOpen = getActiveSignals().find(
    (s) => (!s.auto_outcome || s.auto_outcome === "OPEN") && !findManualOutcomeForSignal(s.id)
  );

  const inst = getActiveInstrument();
  return `تو دستیار تریدر حرفه‌ای (${inst.symbol}) هستی. به فارسی دقیق، کوتاه و بدون حاشیه جواب بده. فقط به اعداد واقعی زیر استناد کن:

[بازار و قیمت]
- قیمت ${inst.symbol}: ${q ? `${formatInstrumentPrice(q.price, inst.decimals, inst.isFx, inst.pricePrefix)} (${q.change_24h >= 0 ? "+" : ""}${q.change_24h}%, ${q.source})` : "نامشخص"}
- آخرین آپدیت ربات: ${dashboardData?.updated_at_tehran || "--"} تهران
- جهت کلان: ${m.htf_text || m.htf_bias || "--"} | وضعیت: ${m.reason_1h || "--"}
- اسپرد و هشدار خبر: ${m.spread != null ? m.spread : "--"} | ${m.news_warning || m.spread_warning || "بدون هشدار"}
- اندیکاتور 4H: ${JSON.stringify(m.indicators_4h || {})}
- اندیکاتور 1H: ${JSON.stringify(m.indicators_1h || {})}
- اندیکاتور 30M: ${JSON.stringify(m.indicators_30m || {})}
- اندیکاتور 15M: ${JSON.stringify(m.indicators_15m || {})}
- اندیکاتور 5M: ${JSON.stringify(m.indicators_5m || {})}

[سیگنال فعال فعلی]
${activeOpen ? `- ${activeOpen.symbol || inst.symbol} | جهت: ${activeOpen.direction} | استراتژی: ${activeOpen.strategy_name} (${activeOpen.timeframe}) | ورود: ${activeOpen.entry} | SL: ${activeOpen.stop_loss} | TP: ${activeOpen.take_profit} | R:R: ${activeOpen.rr_ratio} | BE: ${activeOpen.be_outcome || "OPEN"}` : "- هم‌اکنون سیگنال فعالی باز نیست."}

[اخبار EUR/USD امروز]
${todayNews.length ? todayNews.map((n) => `- ${n.tehran_time} | ${n.impact} | ${n.title} | پیش‌بینی:${n.forecast || "-"} قبلی:${n.previous || "-"} واقعی:${n.actual || "-"}`).join("\n") : "- خبر مهمی برای امروز ثبت نشده است."}

[سیگنال‌های اخیر]
${recentSignals.length ? recentSignals.map((s) => `- ${s.signal_num != null ? `#${s.signal_num} | ` : ""}${s.timestamp_tehran} | ${s.direction} | ${s.strategy_name} (${s.timeframe}) | E:${s.entry} SL:${s.stop_loss} TP:${s.take_profit} RR:${s.rr_ratio} | ${s.auto_outcome}`).join("\n") : "- سیگنالی ثبت نشده است."}

[آمار ژورنال]
- کل:${stats.total} | برد:${stats.wins} | باخت:${stats.losses} | WR:${stats.winRate.toFixed(1)}% | Net PnL:${formatMoney(stats.netPnl)} | PF:${stats.profitFactor.toFixed(2)}`;
}

async function callAiProvider(userPrompt) {
  const s = getSettings();
  if (!s.aiKey) {
    return "ابتدا از بخش API Key / تنظیمات، کلید سرویس‌دهنده AI خودت را وارد کن.";
  }

  const systemPrompt = buildLiveAiContext();

  if (s.aiProvider === "gemini") {
    const model = s.aiModel || "gemini-2.5-flash";
    const url = `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(model)}:generateContent?key=${encodeURIComponent(s.aiKey)}`;
    const contents = [
      ...chatHistory.slice(-6).map((m) => ({
        role: m.role === "user" ? "user" : "model",
        parts: [{ text: m.text }],
      })),
      { role: "user", parts: [{ text: userPrompt }] },
    ];
    const body = {
      system_instruction: { parts: [{ text: systemPrompt }] },
      contents,
    };
    if (s.geminiSearch) body.tools = [{ google_search: {} }];

    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data?.error?.message || `Gemini HTTP ${res.status}`);
    return data?.candidates?.[0]?.content?.parts?.map((p) => p.text).filter(Boolean).join("\n") || "پاسخی دریافت نشد.";
  }

  const endpoint = s.aiEndpoint || PROVIDER_DEFAULTS[s.aiProvider]?.endpoint || "https://api.openai.com/v1/chat/completions";
  const model = s.aiModel || PROVIDER_DEFAULTS[s.aiProvider]?.model || "gpt-4o-mini";
  const messages = [
    { role: "system", content: systemPrompt },
    ...chatHistory.slice(-6).map((m) => ({ role: m.role === "user" ? "user" : "assistant", content: m.text })),
    { role: "user", content: userPrompt },
  ];

  const headers = {
    "Content-Type": "application/json",
    Authorization: `Bearer ${s.aiKey}`,
  };
  if (s.aiProvider === "openrouter") {
    headers["HTTP-Referer"] = window.location.origin;
    headers["X-Title"] = "Gold Terminal";
  }

  const res = await fetch(endpoint, {
    method: "POST",
    headers,
    body: JSON.stringify({ model, messages, temperature: 0.3 }),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data?.error?.message || `AI HTTP ${res.status}`);
  return data?.choices?.[0]?.message?.content || "پاسخی دریافت نشد.";
}

function appendChatMessage(role, text) {
  const container = document.getElementById("ai-messages");
  const div = document.createElement("div");
  div.className = `msg ${role}`;
  div.textContent = text;
  container.appendChild(div);
  container.scrollTop = container.scrollHeight;
  return div;
}

function setupAiChatbot() {
  const fab = document.getElementById("ai-fab");
  const drawer = document.getElementById("ai-drawer");
  const input = document.getElementById("ai-input");

  fab.addEventListener("click", () => {
    const isHidden = drawer.classList.toggle("hidden");
    fab.classList.toggle("is-active", !isHidden);
    if (!isHidden) {
      input.focus();
    }
  });

  document.getElementById("ai-btn-close").addEventListener("click", () => {
    drawer.classList.add("hidden");
    fab.classList.remove("is-active");
  });

  document.getElementById("ai-btn-settings").addEventListener("click", openSettingsModal);

  document.getElementById("ai-btn-clear").addEventListener("click", () => {
    chatHistory = [];
    document.getElementById("ai-messages").innerHTML =
      `<div class="msg bot">چت پاک شد. سوالت رو بپرس.</div>`;
  });

  const sendPrompt = async (q) => {
    const trimmed = q.trim();
    if (!trimmed) return;
    appendChatMessage("user", trimmed);
    const loadingEl = appendChatMessage("bot", "در حال بررسی...");
    try {
      const reply = await callAiProvider(trimmed);
      loadingEl.textContent = reply;
      chatHistory.push({ role: "user", text: trimmed }, { role: "bot", text: reply });
    } catch (err) {
      loadingEl.textContent = `خطا: ${err.message}`;
    }
  };

  document.getElementById("ai-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const q = input.value;
    input.value = "";
    sendPrompt(q);
  });

  document.querySelectorAll(".q-chip").forEach((chip) => {
    chip.addEventListener("click", () => sendPrompt(chip.getAttribute("data-q")));
  });
}

// ─── Settings Modal ─────────────────────────────────────────────────────────

function openSettingsModal() {
  const s = getSettings();
  document.getElementById("set-ai-provider").value = s.aiProvider;
  document.getElementById("set-ai-key").value = s.aiKey;
  document.getElementById("set-ai-model").value = s.aiModel;
  document.getElementById("set-ai-endpoint").value = s.aiEndpoint;
  document.getElementById("set-gemini-search").checked = s.geminiSearch;
  document.getElementById("set-default-risk").value = s.defaultRisk;
  document.getElementById("set-new-user").value = "";
  document.getElementById("set-new-pass").value = "";
  toggleProviderFields(s.aiProvider);
  document.getElementById("settings-modal").classList.remove("hidden");
}

function toggleProviderFields(provider) {
  document.getElementById("gemini-search-wrap").classList.toggle("hidden", provider !== "gemini");
  document.getElementById("custom-endpoint-wrap").classList.toggle("hidden", provider === "gemini");
}

function setupSettingsModal() {
  const modal = document.getElementById("settings-modal");
  const providerEl = document.getElementById("set-ai-provider");
  const modelEl = document.getElementById("set-ai-model");
  const endpointEl = document.getElementById("set-ai-endpoint");

  document.getElementById("btn-open-settings").addEventListener("click", openSettingsModal);
  document.getElementById("btn-close-settings").addEventListener("click", () => modal.classList.add("hidden"));
  document.getElementById("btn-cancel-settings").addEventListener("click", () => modal.classList.add("hidden"));

  providerEl.addEventListener("change", () => {
    const p = providerEl.value;
    toggleProviderFields(p);
    modelEl.value = PROVIDER_DEFAULTS[p]?.model || "";
    endpointEl.value = PROVIDER_DEFAULTS[p]?.endpoint || "";
  });

  document.getElementById("settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const provider = providerEl.value;
    saveSettings({
      aiProvider: provider,
      aiKey: document.getElementById("set-ai-key").value.trim(),
      aiModel: modelEl.value.trim() || PROVIDER_DEFAULTS[provider].model,
      aiEndpoint: endpointEl.value.trim(),
      geminiSearch: document.getElementById("set-gemini-search").checked,
      defaultRisk: Number(document.getElementById("set-default-risk").value) || 10,
      defaultLot: selectedLot,
      lotDefaultV2: "0.01",
    });

    const newUser = document.getElementById("set-new-user").value.trim();
    const newPass = document.getElementById("set-new-pass").value;
    if (newUser && newPass) {
      const nextHash = await sha256Hex(`${newUser}:${newPass}`);
      localStorage.setItem(STORAGE_KEYS.AUTH_HASH, nextHash);
      localStorage.setItem(STORAGE_KEYS.SESSION, nextHash);
    }

    document.getElementById("ai-provider-label").textContent = `${provider.toUpperCase()} • LIVE DATA`;
    modal.classList.add("hidden");
  });
}

// ─── Workspace UX (Symbol Switcher, Zen Mode, Command Palette) ───────────────

function selectActiveSymbol(nextSym) {
  if (!nextSym || nextSym === activeSymbol) return;
  activeSymbol = nextSym;
  liveBrowserQuote = null;
  prevBrowserPrice = null;
  document.querySelectorAll("#sym-switcher .sym-pill").forEach((b) => {
    b.classList.toggle("active", b.getAttribute("data-sym") === nextSym);
  });
  renderTradingView(currentChartTf);
  renderBotSnapshot();
  fetchLiveBrowserPrice();
}

function toggleZenMode(forceState) {
  zenMode = typeof forceState === "boolean" ? forceState : !zenMode;
  document.body.classList.toggle("zen-mode", zenMode);
  const btn = document.getElementById("btn-zen-mode");
  if (btn) btn.classList.toggle("is-active", zenMode);
  if (activeView !== "terminal" && zenMode) {
    switchView("terminal");
  }
  setTimeout(() => window.dispatchEvent(new Event("resize")), 350);
}

function setSignalRailFilter(mode) {
  signalRailFilter = mode;
  switchView("terminal");
  document.querySelector('#rail-tabs [data-rail="signals"]')?.click();
  renderBotSignals(getActiveSignals());
}

function setJournalFilter(filterName) {
  currentFilter = filterName;
  document.querySelectorAll("#journal-filter-btns .tf-item").forEach((b) => {
    b.classList.toggle("active", b.getAttribute("data-filter") === filterName);
  });
  switchView("journal");
}

function setupCommandPalette() {
  const mask = document.getElementById("cmd-palette");
  const input = document.getElementById("cmd-input");
  const list = document.getElementById("cmd-list");
  if (!mask || !input || !list) return;

  const commands = [
    { label: "تغییر نماد به EUR/USD", meta: "Symbol", kw: "eurusd یورو", run: () => selectActiveSymbol("EUR/USD") },
    { label: "تغییر نماد به GBP/USD (زن خیانتکار)", meta: "Symbol", kw: "gbpusd پوند", run: () => selectActiveSymbol("GBP/USD") },
    { label: "تغییر نماد به XAU/USD (طلا)", meta: "Symbol", kw: "xauusd gold طلا", run: () => selectActiveSymbol("XAU/USD") },
    { label: "تغییر نماد به BTCUSD (بیت‌کوین)", meta: "Symbol", kw: "btcusd bitcoin بیتکوین", run: () => selectActiveSymbol("BTCUSD") },
    { label: "تغییر نماد به AI (تحلیل تستی گوگل)", meta: "AI", kw: "ai gemini جمینای هوش مصنوعی", run: () => selectActiveSymbol("AI") },
    { label: "تغییر نماد به US30 (آرشیو)", meta: "Symbol", kw: "us30 dow داوجونز", run: () => selectActiveSymbol("US30") },
    { label: "نمایش چارت و سیگنال‌ها", meta: "View", kw: "terminal chart چارت سیگنال", run: () => switchView("terminal") },
    { label: "ورود به بخش ژورنال و وین‌ریت", meta: "View", kw: "journal ژورنال وینریت", run: () => switchView("journal") },
    { label: "فیلتر سیگنال‌ها: فقط سیگنال‌های فعال", meta: "Signals", kw: "signal open فعال باز", run: () => setSignalRailFilter("OPEN") },
    { label: "فیلتر سیگنال‌ها: سیگنال‌های بسته‌شده", meta: "Signals", kw: "signal closed تارگت استاپ بسته", run: () => setSignalRailFilter("CLOSED") },
    { label: "فیلتر سیگنال‌ها: همه سیگنال‌ها", meta: "Signals", kw: "signal all همه سیگنال", run: () => setSignalRailFilter("ALL") },
    { label: "فیلتر ژورنال: فقط معاملات سود", meta: "Journal", kw: "win سود تارگت", run: () => setJournalFilter("WIN") },
    { label: "فیلتر ژورنال: فقط معاملات ضرر", meta: "Filter", kw: "loss ضرر استاپ", run: () => setJournalFilter("LOSS") },
    { label: "فیلتر ژورنال: معاملات در جریان", meta: "Filter", kw: "open باز جریان", run: () => setJournalFilter("OPEN") },
    { label: "فیلتر ژورنال: نمایش همه معاملات", meta: "Filter", kw: "all همه", run: () => setJournalFilter("ALL") },
    { label: "تغییر حالت تمرکز (Zen Mode)", meta: "Shortcut: Z", kw: "zen focus تمام صفحه تمرکز", run: () => toggleZenMode() },
    { label: "تغییر تم (Light / Dark)", meta: "Shortcut: T", kw: "theme light dark تم روشن تاریک", run: () => applyTheme(isDarkTheme() ? "light" : "dark", true) },
    { label: "باز کردن دستیار هوشمند AI", meta: "AI", kw: "ai دستیار چت", run: () => document.getElementById("ai-fab")?.click() },
    { label: "بروزرسانی لحظه‌ای قیمت و سیگنال", meta: "Action", kw: "refresh آپدیت بروزرسانی", run: () => document.getElementById("btn-refresh")?.click() },
    { label: "باز کردن تنظیمات", meta: "Settings", kw: "settings تنظیمات api", run: () => openSettingsModal() },
  ];

  let selectedIdx = 0;
  let visibleCmds = commands;

  const renderCmds = (q = "") => {
    const query = q.trim().toLowerCase();
    visibleCmds = query
      ? commands.filter((c) => `${c.label} ${c.meta} ${c.kw}`.toLowerCase().includes(query))
      : commands;
    if (selectedIdx >= visibleCmds.length) selectedIdx = Math.max(0, visibleCmds.length - 1);

    if (!visibleCmds.length) {
      list.innerHTML = `<div class="muted" style="padding:14px;text-align:center">فرمانی پیدا نشد.</div>`;
      return;
    }
    list.innerHTML = visibleCmds
      .map((c, idx) => `
        <button type="button" class="cmd-item ${idx === selectedIdx ? "selected" : ""}" data-cmd-idx="${idx}">
          <span>${escapeHtml(c.label)}</span>
          <span class="mono cmd-meta">${escapeHtml(c.meta)}</span>
        </button>
      `)
      .join("");

    list.querySelectorAll("[data-cmd-idx]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.getAttribute("data-cmd-idx"));
        closePalette();
        visibleCmds[idx]?.run();
      });
    });
  };

  const openPalette = () => {
    mask.classList.remove("hidden");
    input.value = "";
    selectedIdx = 0;
    renderCmds("");
    setTimeout(() => input.focus(), 20);
  };

  const closePalette = () => mask.classList.add("hidden");

  document.getElementById("btn-cmd-palette")?.addEventListener("click", openPalette);
  mask.addEventListener("click", (e) => {
    if (e.target === mask) closePalette();
  });

  input.addEventListener("input", () => {
    selectedIdx = 0;
    renderCmds(input.value);
  });

  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" && visibleCmds.length) {
      e.preventDefault();
      selectedIdx = (selectedIdx + 1) % visibleCmds.length;
      renderCmds(input.value);
    } else if (e.key === "ArrowUp" && visibleCmds.length) {
      e.preventDefault();
      selectedIdx = (selectedIdx - 1 + visibleCmds.length) % visibleCmds.length;
      renderCmds(input.value);
    } else if (e.key === "Enter" && visibleCmds[selectedIdx]) {
      e.preventDefault();
      const fn = visibleCmds[selectedIdx].run;
      closePalette();
      fn();
    } else if (e.key === "Escape") {
      closePalette();
    }
  });

  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      if (mask.classList.contains("hidden")) openPalette();
      else closePalette();
      return;
    }
    if (e.key === "Escape" && !mask.classList.contains("hidden")) {
      closePalette();
      return;
    }
    const tag = (e.target?.tagName || "").toUpperCase();
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || e.ctrlKey || e.metaKey || e.altKey) {
      return;
    }
    if (e.key.toLowerCase() === "z" && !document.getElementById("app-shell")?.classList.contains("hidden")) {
      e.preventDefault();
      toggleZenMode();
    } else if (e.key.toLowerCase() === "t" && !document.getElementById("app-shell")?.classList.contains("hidden")) {
      e.preventDefault();
      applyTheme(isDarkTheme() ? "light" : "dark", true);
    }
  });
}

// ─── Init ───────────────────────────────────────────────────────────────────

function initDashboard() {
  if (initialized) return;
  initialized = true;

  applyTheme(currentTheme, false);
  const s = getSettings();
  selectedLot = s.defaultLot || 0.01;

  setupNavigationAndRail();
  renderTradingView("15");

  document.querySelectorAll("#sym-switcher .sym-pill").forEach((btn) => {
    btn.addEventListener("click", () => selectActiveSymbol(btn.getAttribute("data-sym")));
  });

  document.getElementById("btn-theme-toggle")?.addEventListener("click", () => {
    applyTheme(isDarkTheme() ? "light" : "dark", true);
  });
  document.getElementById("btn-zen-mode")?.addEventListener("click", () => toggleZenMode());
  setupCommandPalette();

  document.querySelectorAll("#lot-switcher .lot-pill").forEach((btn) => {
    const lotVal = Number(btn.getAttribute("data-lot"));
    btn.classList.toggle("active", Math.abs(lotVal - selectedLot) < 1e-6);
    btn.addEventListener("click", () => {
      selectedLot = Number(btn.getAttribute("data-lot")) || 0.01;
      document.querySelectorAll("#lot-switcher .lot-pill").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const cur = getSettings();
      saveSettings({ ...cur, defaultLot: selectedLot, lotDefaultV2: "0.01" });
      renderBotSignals(getActiveSignals());
      renderJournal();
    });
  });

  document.querySelectorAll("#tv-tf-buttons .tf-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#tv-tf-buttons .tf-item").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      renderTradingView(btn.getAttribute("data-tf"));
    });
  });

  setupTradeForm();
  setupQuickEditModal();
  setupLotCalculator();
  setupAiChatbot();
  setupSettingsModal();
  renderJournal();

  if (s.aiKey) {
    document.getElementById("ai-provider-label").textContent = `${s.aiProvider.toUpperCase()} • LIVE DATA`;
  }

  const refreshBtn = document.getElementById("btn-refresh");
  refreshBtn.addEventListener("click", () => {
    refreshBtn.classList.remove("spinning");
    void refreshBtn.offsetWidth;
    refreshBtn.classList.add("spinning");
    fetchBotData();
    fetchLiveBrowserPrice();
  });

  document.getElementById("btn-logout").addEventListener("click", () => {
    localStorage.removeItem(STORAGE_KEYS.SESSION);
    sessionStorage.removeItem(STORAGE_KEYS.SESSION);
    window.location.reload();
  });

  fetchBotData();
  fetchLiveBrowserPrice();
  setInterval(fetchLiveBrowserPrice, 15000);
  setInterval(fetchBotData, 60000);
  window.addEventListener("resize", () => {
    if (activeView === "journal") renderJournal();
  });
}

document.addEventListener("DOMContentLoaded", () => {
  applyTheme(currentTheme, false);
  setupLogin();
});
