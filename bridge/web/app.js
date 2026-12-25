/* 聚合网关 0.3.0 控制台 */
(function () {
  "use strict";

  let TOKEN = document.querySelector('meta[name="bridge-token"]').content;
  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

  const GROUPS_KEY = "agent-bridge-expanded-groups-v1";
  const LOG_COLS_KEY = "agent-bridge-log-columns-v3";
  // 请求日志：9 个紧凑列，相近信息上下叠放，默认展示全部列且不横向溢出。
  const LOG_COLUMNS = [
    { id: "app", label: "应用 / 供应商", icon: "◈", width: "11%" },
    { id: "model", label: "模型 / 费用", icon: "⬡", width: "18%" },
    { id: "tokens", label: "Token", icon: "▦", width: "10%" },
    { id: "latency", label: "延迟", icon: "⏱", width: "12%" },
    { id: "status", label: "状态", icon: "●", width: "6%" },
    { id: "time", label: "时间", icon: "◷", width: "9%" },
    { id: "reasoning", label: "思考强度", icon: "✦", width: "7%" },
    { id: "endpoint", label: "接口", icon: "⌁", width: "8%" },
    { id: "error", label: "错误", icon: "!", width: "12%" },
  ];
  const LOG_DEFAULT_COLS = LOG_COLUMNS.map((c) => c.id);
  function readLogCols() {
    try {
      const raw = JSON.parse(localStorage.getItem(LOG_COLS_KEY) || "null");
      if (Array.isArray(raw) && raw.length) {
        const known = new Set(LOG_COLUMNS.map((c) => c.id));
        const kept = raw.filter((id) => known.has(id));
        if (kept.length) return kept;
      }
    } catch (e) { /* 本地存储不可用时使用默认列。 */ }
    return LOG_DEFAULT_COLS.slice();
  }
  function saveLogCols() {
    try { localStorage.setItem(LOG_COLS_KEY, JSON.stringify(S.logCols)); } catch (e) { /* 忽略存储失败。 */ }
  }

  const S = {
    data: null,
    view: "overview",
    viewScroll: {},
    drawerKey: null,
    drawerTab: "plan",
    drawerDirty: false,
    filterProvider: "all",
    queries: {},
    modelFilter: "all",
    modelFreeOnly: false,
    chainFreeOnly: false,
    pgFreeOnly: false,
    drawerFreeOnly: false,
    taskFreeOnly: false,
    modelLayout: "list",
    nameBusy: false,
    ccSwitchBusy: false,
    logCols: readLogCols(),
    logColsOpen: false,
    expandedModels: {},
    checks: new Map(), checkRun: null, pendingChecks: null,
    providerLayout: "list",
    providerQuery: "",
    providerFilter: "all",
    expandedProviders: {},
    guideTab: "openai",
    exposeTab: "visibility",
    exposureBusy: false,
    guideModel: "",
    showKey: false,
    chainScroll: { options: 0, list: 0 },
    chainDraft: [],
    chainDraftDirty: false,
    chainError: "",
    chainBusy: false,
    addAgentOpen: false,
    pg: { model: "", prompt: "", result: null, busy: false, error: "", menuOpen: false, provider: "", modelsOpen: false },
    busy: {},
    scanBusy: false,
    modal: null,
    login: null,        // { key, plan, baseline, phase, message, timer }
    checkin: { busy: false, message: "", error: false, launchingKey: "" },
    taskHub: { prompt: "", workflow: "collaborate", costPolicy: "free-only", roles: [
      {role: "规划", model: ""}, {role: "执行", model: ""}, {role: "复核", model: ""}
    ], items: [], focusedId: "", detail: null, busy: false, error: "" },
    lastUpdated: 0,
  };

  const ICONS = {
    copy: '<svg viewBox="0 0 24 24"><rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V6a2 2 0 0 1 2-2h9"/></svg>',
    check: '<svg viewBox="0 0 24 24"><path d="m5 12.5 4.5 4.5L19 7.5"/></svg>',
    refresh: '<svg viewBox="0 0 24 24"><path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/></svg>',
    folder: '<svg viewBox="0 0 24 24"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Z"/></svg>',
    edit: '<svg viewBox="0 0 24 24"><path d="M4 20h4l10.5-10.5a2.1 2.1 0 0 0-3-3L5 17v3Z"/><path d="m13.5 7.5 3 3"/></svg>',
    info: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 7.5v.5"/></svg>',
    close: '<svg viewBox="0 0 24 24"><path d="M6 6l12 12M18 6 6 18"/></svg>',
    trash: '<svg viewBox="0 0 24 24"><path d="M4 7h16M9 7V5h6v2M6 7l1 13h10l1-13"/></svg>',
    play: '<svg viewBox="0 0 24 24"><path d="M7 5.5v13l11-6.5-11-6.5Z"/></svg>',
    plus: '<svg viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></svg>',
    search: '<svg viewBox="0 0 24 24"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>',
    alert: '<svg viewBox="0 0 24 24"><path d="M12 4 3 20h18L12 4Z"/><path d="M12 10v4M12 17v.5"/></svg>',
    key: '<svg viewBox="0 0 24 24"><circle cx="8" cy="15" r="4"/><path d="m11 12 8-8M16 7l3 3"/></svg>',
    bolt: '<svg viewBox="0 0 24 24"><path d="M13 3 5 14h6l-1 7 8-11h-6l1-7Z"/></svg>',
    qr: '<svg viewBox="0 0 24 24"><rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><path d="M14 14h3v3h-3zM20 14v3M17 20h4M14 20h0.5"/></svg>',
    launch: '<svg viewBox="0 0 24 24"><path d="M14 4h6v6M20 4l-9 9"/><path d="M19 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1h5"/></svg>',
  };

  const CHECKIN_TARGETS = [
    { key: "workbuddy-cn", label: "WorkBuddy 国内版", officialUrl: "https://www.workbuddy.cn/", path: "国内版官方公开资料未确认每日签到；请查看客户端头像菜单。", referenceUrl: "https://www.workbuddy.cn/docs/workbuddy/From-Beginner-to-Expert-Guide/FAQ", referenceLabel: "国内版积分说明", verified: false },
    { key: "workbuddy-intl", label: "WorkBuddy 国际版", officialUrl: "https://www.workbuddy.ai/", path: "桌面端头像 →「签到领积分」→ 按页面提示完成", referenceUrl: "https://www.workbuddy.ai/docs/zh/workbuddy/check-in-credits", referenceLabel: "WorkBuddy 官方签到说明", verified: true },
    { key: "trae-cn", label: "Trae 国内版", officialUrl: "https://www.trae.cn/", path: "桌面端右上角头像 →「每日签到」；积分以客户端显示为准", referenceUrl: "https://forum.trae.cn/t/topic/613625", referenceLabel: "TRAE 官方社区说明", verified: true },
    { key: "trae-intl", label: "Trae 国际版", officialUrl: "https://www.trae.ai/", path: "国际版签到规则暂未找到官方公开说明，请以客户端为准", verified: false },
  ];
  const CHECKIN_STATE_KEY = "agent-bridge-checkin-state-v1";
  const CHECKIN_CUSTOM_KEY = "agent-bridge-checkin-custom-v1";
  const expandedGroups = readExpandedGroups();
  const collapsedMatches = new Set();

  function localDayKey() {
    const now = new Date();
    const month = String(now.getMonth() + 1).padStart(2, "0");
    const day = String(now.getDate()).padStart(2, "0");
    return now.getFullYear() + "-" + month + "-" + day;
  }
  function readCheckinState() {
    const date = localDayKey();
    try {
      const value = JSON.parse(localStorage.getItem(CHECKIN_STATE_KEY) || "{}");
      if (value && value.date === date && value.confirmed && typeof value.confirmed === "object" && !Array.isArray(value.confirmed)) {
        return { date, confirmed: value.confirmed };
      }
    } catch (e) {}
    return { date, confirmed: {} };
  }
  function writeCheckinState(state) {
    try { localStorage.setItem(CHECKIN_STATE_KEY, JSON.stringify(state)); return true; }
    catch (e) { return false; }
  }
  function safeCheckinUrl(value) {
    try {
      const url = new URL(String(value || "").trim());
      if (url.protocol !== "https:" || url.username || url.password) return "";
      return url.href;
    } catch (e) { return ""; }
  }
  function readCustomCheckins() {
    try {
      const value = JSON.parse(localStorage.getItem(CHECKIN_CUSTOM_KEY) || "[]");
      if (!Array.isArray(value)) return [];
      return value.filter((item) => item && typeof item.id === "string" && typeof item.name === "string" && safeCheckinUrl(item.url))
        .slice(0, 40).map((item) => ({ id: item.id, name: item.name.slice(0, 48), url: safeCheckinUrl(item.url), path: String(item.path || "在官方页面完成签到").slice(0, 160), custom: true }));
    } catch (e) { return []; }
  }

  // ------------------------------------------------------------ 工具函数
  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }
  function fmtNum(n) {
    if (n == null || isNaN(Number(n))) return "—";
    const num = Number(n);
    const digits = Math.abs(num) >= 100 ? 0 : Math.abs(num) >= 10 ? 1 : 2;
    return num.toLocaleString("zh-CN", { maximumFractionDigits: digits });
  }
  function fmtRate(value) {
    if (value == null || value === "" || isNaN(Number(value))) return "";
    return Number(value).toLocaleString("en-US", { maximumFractionDigits: 6, useGrouping: false });
  }
  function modelDisplayName(m) {
    const name = m.name || m.id || "";
    if (String(name).toLowerCase() !== "deepseek-v4.1-flash") return name;
    const id = String(m.id || "");
    if (id.endsWith("-sg")) return name + " · SG 线路";
    return id.includes("1214") ? name + " · 1214" : name;
  }
  function fmtContext(n) {
    if (!n) return "—";
    if (n >= 1000000) return (n / 1000000).toFixed(n % 1000000 === 0 ? 0 : 1) + "M";
    if (n >= 1000) return Math.round(n / 1000) + "K";
    return String(n);
  }
  function fmtTime(iso) {
    if (!iso) return "—";
    if (typeof iso === "number") {
      const d = new Date(iso > 1e12 ? iso : iso * 1000);
      return d.toLocaleDateString("zh-CN");
    }
    const d = new Date(iso);
    if (isNaN(d.getTime())) return String(iso);
    return d.toLocaleDateString("zh-CN", { year: "numeric", month: "2-digit", day: "2-digit" });
  }
  function timeAgo(iso) {
    if (!iso) return "—";
    const t = new Date(iso).getTime();
    if (isNaN(t)) return "—";
    const diff = Math.max(0, Date.now() - t);
    if (diff < 60000) return "刚刚";
    if (diff < 3600000) return Math.floor(diff / 60000) + " 分钟前";
    if (diff < 86400000) return Math.floor(diff / 3600000) + " 小时前";
    return Math.floor(diff / 86400000) + " 天前";
  }
  function initial(name) {
    const text = String(name || "?").trim();
    return text ? text[0].toUpperCase() : "?";
  }
  async function copyText(text, okMsg) {
    try {
      await navigator.clipboard.writeText(String(text));
    } catch (e) {
      const ta = document.createElement("textarea");
      ta.value = String(text);
      ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select();
      try { document.execCommand("copy"); } catch (e2) {}
      document.body.removeChild(ta);
    }
    toast(okMsg || "已复制到剪贴板");
  }
  function toast(message, kind) {
    const box = document.createElement("div");
    box.className = "toast" + (kind === "err" ? " err" : "");
    box.innerHTML = (kind === "err" ? ICONS.alert : ICONS.check) + "<span>" + esc(message) + "</span>";
    $("#toasts").appendChild(box);
    setTimeout(() => { box.style.opacity = "0"; box.style.transform = "translateY(6px)"; box.style.transition = "all .25s"; }, 2400);
    setTimeout(() => box.remove(), 2750);
  }
  async function refreshAdminToken() {
    const resp = await fetch("/", { cache: "no-store" });
    if (!resp.ok) return false;
    const html = await resp.text();
    const doc = new DOMParser().parseFromString(html, "text/html");
    const next = doc.querySelector('meta[name="bridge-token"]');
    if (next && next.content && next.content !== "__ADMIN_TOKEN__" && next.content !== TOKEN) {
      TOKEN = next.content;
      const meta = document.querySelector('meta[name="bridge-token"]');
      if (meta) meta.content = TOKEN;
      return true;
    }
    return false;
  }

  async function apiOnce(path, method, body) {
    const opts = { method: method || "GET", headers: { "X-Bridge-Token": TOKEN } };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const resp = await fetch(path, opts);
    let payload = null;
    try { payload = await resp.json(); } catch (e) { payload = null; }
    return { resp, payload };
  }

  async function api(path, method, body) {
    let { resp, payload } = await apiOnce(path, method, body);
    if (resp.status === 401 && payload && payload.error && payload.error.code === "admin_unauthorized") {
      if (await refreshAdminToken()) {
        ({ resp, payload } = await apiOnce(path, method, body));
      }
    }
    if (!resp.ok) {
      const message = (payload && payload.error && payload.error.message) || ("请求失败（HTTP " + resp.status + "）");
      throw Object.assign(new Error(message), {status: resp.status, code: payload && payload.error && payload.error.code});
    }
    return payload;
  }

  // ------------------------------------------------------------ 数据加载
  async function refreshTaskHub(preferredId) {
    const previousSignature = JSON.stringify({
      items: S.taskHub.items.map((item) => [item.id, item.status, item.updatedAt]),
      detail: S.taskHub.detail && [S.taskHub.detail.id, S.taskHub.detail.status, S.taskHub.detail.updatedAt],
      models: S.taskHub.modelsSignature || "",
    });
    const models = (S.data && S.data.models) || [];
    S.taskHub.modelsSignature = JSON.stringify(models.map((model) => [model.publicId, model.enabled, model.free, model.billing, model.remaining]));
    const data = await api("/api/tasks");
    S.taskHub.items = Array.isArray(data.tasks) ? data.tasks : [];
    S.taskHub.error = "";
    const ids = new Set(S.taskHub.items.map((item) => item.id));
    const focusId = preferredId || (ids.has(S.taskHub.focusedId) ? S.taskHub.focusedId : (S.taskHub.items[0] && S.taskHub.items[0].id)) || "";
    S.taskHub.focusedId = focusId;
    if (!focusId) { S.taskHub.detail = null; }
    else {
      const detail = await api("/api/tasks/" + encodeURIComponent(focusId));
      S.taskHub.detail = detail && detail.task || null;
    }
    const nextSignature = JSON.stringify({
      items: S.taskHub.items.map((item) => [item.id, item.status, item.updatedAt]),
      detail: S.taskHub.detail && [S.taskHub.detail.id, S.taskHub.detail.status, S.taskHub.detail.updatedAt],
      models: S.taskHub.modelsSignature,
    });
    return previousSignature !== nextSignature || !!preferredId;
  }

  // ---------- 滚动与焦点守护 ----------
  function domPath(el, stopEl) {
    const parts = [];
    let cur = el;
    while (cur && cur !== stopEl && cur.parentElement) {
      const parent = cur.parentElement;
      const tag = cur.tagName;
      const sameTag = Array.from(parent.children).filter((c) => c.tagName === tag);
      const idx = sameTag.indexOf(cur);
      parts.unshift(tag + ":nth-of-type(" + (idx + 1) + ")");
      cur = parent;
    }
    const scope = stopEl && stopEl.id ? "#" + stopEl.id : "";
    return scope + (scope ? " > " : "") + parts.join(" > ");
  }

  function captureScrollState() {
    const all = Array.from(document.querySelectorAll("*"));
    const roots = [document.getElementById("viewRoot"), document.getElementById("drawer")].filter(Boolean);
    const out = [];
    for (const el of all) {
      if (el.scrollTop || el.scrollLeft) {
        const owner = roots.find((r) => el === r || r.contains(el)) || null;
        out.push({ id: el.id || "", path: owner ? domPath(el, owner) : "", scopeId: owner ? owner.id : "", top: el.scrollTop, left: el.scrollLeft, el });
      }
    }
    return out;
  }

  function restoreScrollState(snap) {
    for (const item of snap) {
      let target = null;
      if (item.id) {
        const byId = document.getElementById(item.id);
        if (byId && byId.isConnected) target = byId;
      } else if (item.el && item.el.isConnected) {
        target = item.el;
      }
      if (!target && item.path) {
        try { target = document.querySelector(item.path); } catch (e) { target = null; }
      }
      if (target && target.isConnected && (item.top || item.left)) {
        if (target.scrollTop !== item.top || target.scrollLeft !== item.left) {
          target.scrollTop = item.top;
          target.scrollLeft = item.left;
        }
      }
    }
  }

  function captureFocusState() {
    const el = document.activeElement;
    if (!el || el === document.body || el === document.documentElement) return null;
    const sel = el.id ? "#" + (window.CSS && CSS.escape ? CSS.escape(el.id) : el.id) : null;
    let selStart = null, selEnd = null;
    try { if (typeof el.selectionStart === "number") { selStart = el.selectionStart; selEnd = el.selectionEnd; } } catch (e) {}
    return { el, id: el.id || "", sel, selStart, selEnd };
  }

  function restoreFocusState(info) {
    if (!info || (info.el && info.el.isConnected && document.activeElement === info.el)) return;
    let target = info.id ? document.getElementById(info.id) : null;
    if (!target && info.sel) { try { target = document.querySelector(info.sel); } catch (e) {} }
    if (!target || target.disabled || target.hidden) return;
    try {
      target.focus({ preventScroll: true });
      if (info.selStart != null && typeof target.setSelectionRange === "function") {
        target.setSelectionRange(info.selStart, info.selEnd);
      }
    } catch (e) {}
  }

  function withScrollPreserved(fn) {
    const snap = captureScrollState();
    const focus = captureFocusState();
    const out = fn();
    restoreScrollState(snap);
    restoreFocusState(focus);
    return out;
  }

  // 对后台轮询做签名比对：数据没变就完全不碰 DOM，滚动条自然一动不动。
  function stateSignature(data) {
    if (!data) return "";
    return JSON.stringify({
      auto: !!data.autoConnecting,
      req: data.gateway && data.gateway.requests,
      prov: (data.providers || []).map((p) => [p.key, p.status, p.updatedAt, p.error, p.found, (p.models || []).length]),
      models: (data.models || []).map((m) => [m.publicId, m.enabled, m.exposed, m.free, m.billing, m.remaining, m.callable]),
      expo: data.exposure,
      route: [data.routing && data.routing.freeModels, data.routing && data.routing.policy, data.routing && data.routing.active],
      chain: [data.routeChain && data.routeChain.name, data.routeChain && data.routeChain.models, data.routeChain && data.routeChain.ready],
      logTop: data.logs && data.logs.length ? [data.logs[0].time, data.logs[0].model, data.logs[0].status_code, data.logs.length] : null,
    });
  }

  let lastRenderedSignature = "";

  async function refresh(silent, polling = false) {
    try {
      const data = await api("/api/state");
      if (S.checks.size) {
        const previous = new Map(providers().map((p) => [p.key, p]));
        const unchanged = new Set(data.providers.filter((p) => p.status === "connected" && previous.has(p.key) && p.updatedAt === previous.get(p.key).updatedAt).map((p) => p.key));
        for (const id of S.checks.keys()) if (!unchanged.has(id.split("/")[0])) S.checks.delete(id);
      }
      const sig = stateSignature(data);
      S.data = data;
      S.lastUpdated = Date.now();
      if (!S.chainDraftDirty) S.chainDraft = ((data.routeChain && data.routeChain.models) || []).slice();
      let taskChanged = true;
      if (S.view === "tasks") {
        try { taskChanged = await refreshTaskHub(); } catch (taskError) { S.taskHub.error = taskError.message || "任务状态读取失败"; }
      }
      // Polling must not rebuild a chooser the user is browsing.
      if (S.view === "overview" && document.activeElement && document.activeElement.id === "providerSearch") return;
      if (polling && document.activeElement?.matches("[data-model-search], #pgPrompt, #d-manualModels, #guideModelSel")) return;
      if (S.view === "checkin" && document.activeElement && document.activeElement.closest(".checkin-custom-form")) return;
      if (S.view === "tasks" && document.activeElement && document.activeElement.closest(".task-compose")) return;
      if (S.view === "tasks" && !taskChanged) return;
      if (polling && S.view === "expose" && (S.exposureBusy || S.chainBusy || (S.exposeTab === "order" && S.chainDraftDirty))) return;
      if (S.view === "playground" && (S.pg.menuOpen || S.pg.modelsOpen)) return;
      // Nothing visible changed while polling -> never touch the DOM (keeps scrollbars & focus 100% stable).
      if (polling && sig === lastRenderedSignature) return;
      lastRenderedSignature = sig;
      withScrollPreserved(() => {
        renderAll();
        const dr = $("#drawer .dr-body");
        if (dr) { /* renderDrawer already restores */ }
      });
    } catch (e) {
      if (!silent) console.warn("refresh failed", e);
    }
  }

  function providers() { return (S.data && S.data.providers) || []; }
  function providerByKey(key) { return providers().find((p) => p.key === key) || null; }
  function gateway() { return (S.data && S.data.gateway) || {}; }
  function familyClass(family) {
    const families = ["workbuddy", "trae", "qoder", "opencode", "doubao", "qwenwork", "tongyilingma", "deepseek", "openai", "anthropic", "google", "qwen", "moonshot", "zhipu", "local", "qianwen", "tencent", "baidu", "minimax", "siliconflow", "openrouter", "groq", "mistral", "together", "xai", "perplexity", "nvidia", "hunyuan", "qianfan", "spark", "modelscope", "fireworks", "cerebras", "sambanova"];
    return families.includes(family) ? family : "custom";
  }
  function logoUrl(p) {
    const value = String(p.logoUrl || p.logo || "");
    return /^\/logos\/[a-z0-9_-]+\.(png|ico|svg|webp|jpg)$/i.test(value) || /^https:\/\//i.test(value) ? value : "";
  }
  function isCatalog(p) { return p.integration === "catalog" || p.integration === "discovery"; }
  function isInstalled(p) { return !!(p.meta && (p.meta.detected || p.meta.scan && p.meta.scan.found || p.meta.appPath)); }
  function websiteLink(p) {
    const url = String(p.website || p.officialUrl || "");
    return /^https:\/\//i.test(url) ? '<a class="btn ghost sm" href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">访问官网 ↗</a>' : "";
  }
  function catalogCard(p) {
    const registered = p.registered || p.integration === "registered";
    const cloud = p.productType === "cloud";
    const found = isInstalled(p);
    const status = registered ? "已登记 · 待接入" : cloud ? "云端产品" : found ? "已发现安装" : "仅识别安装";
    const types = {cli: "命令行 Agent", extension: "编辑器扩展", desktop: "桌面 Agent", cloud: "云端 Agent"};
    const detail = p.meta && (p.meta.note || p.meta.scan && p.meta.scan.detail) || (registered ? "本机登记的未知 Agent；不读取令牌，也不提供可调用模型。" : cloud ? "在官方应用或网页中使用，不参与本机安装扫描。" : "可识别安装或配置痕迹，当前尚未适配模型转发。");
    const actions = registered
      ? '<button class="btn ghost sm" data-action="delete-custom" data-key="' + esc(p.key) + '">删除登记</button>'
      : websiteLink(p) + '<button class="btn soft sm" data-action="open" data-key="' + esc(p.key) + '">产品详情</button>';
    return '<article class="pcard catalog-card' + (registered ? " is-registered" : "") + '" data-key="' + esc(p.key) + '"><div class="pc-head">' + glyph(p) + '<div class="pc-title"><h3>' + esc(p.name) + '</h3><p>' + esc(types[p.productType] || "Agent 产品") + ' · ' + esc(p.regionLabel || "") + '</p></div><span class="pill-status ' + (registered ? "found" : found ? "found" : "off") + '">' + status + '</span></div><div class="pc-body"><p class="pc-hint">' + esc(detail) + '</p></div><div class="pc-actions">' + actions + '</div></article>';
  }
  function glyph(p) {
    const fallback = esc(p.glyph || (p.name || "?").trim()[0] || "?");
    const src = logoUrl(p);
    return '<div class="glyph ' + familyClass(p.family) + '">' +
      (src ? '<img class="provider-logo" src="' + esc(src) + '" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.hidden=true;this.nextElementSibling.hidden=false">' : "") +
      '<span class="glyph-fallback"' + (src ? ' hidden' : "") + '>' + fallback + '</span></div>';
  }
  function regionBadge(p) {
    if (p.family === "custom") return '<span class="badge custom">自定义</span>';
    if (p.family === "local") return '<span class="badge custom">本机</span>';
    if (p.family === "deepseek") return '<span class="badge global">官方</span>';
    return '<span class="badge ' + (p.region === "CN" ? "cn" : "intl") + '">' + esc(p.regionLabel || (p.region === "CN" ? "国内版" : "国际版")) + "</span>";
  }
  function providerColor(p) {
    const map = {
      workbuddy: "#2f5fd0", trae: "#1c2329", qoder: "#6b58d6", opencode: "#0f172a", deepseek: "#4a66e8",
      openai: "#10a37f", anthropic: "#c96442", google: "#4285f4", qwen: "#6d5dfc",
      moonshot: "#2b2f36", zhipu: "#0ea5e9", local: "#64748b", custom: "#48605b",
    };
    return map[p.family] || "#48605b";
  }
  function sourceLabel(p) {
    if (p.family === "demo") return "演示数据";
    if (p.family === "local") return "本机服务";
    if (p.source === "manual") return "手动配置";
    if (p.source === "env") return "环境变量";
    if (p.source === "config") return "本地配置";
    if (p.source === "local") return "本机服务";
    return "本机登录";
  }
  function unitText(plan) {
    const cur = (plan && plan.currency) || "credits";
    if (cur === "CNY") return "元";
    if (cur === "USD") return "美元";
    return "积分";
  }
  function creditsText(plan) {
    if (!plan || plan.remaining == null) return "—";
    const money = (n) => Number(n).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    if ((plan.currency || "credits") === "CNY") return "¥" + money(plan.remaining);
    if (plan.currency === "USD") return "$" + money(plan.remaining);
    return fmtNum(plan.remaining);
  }
  function allModels() {
    const out = [];
    const live = new Map((S.data?.models || []).map((m) => [m.publicId, m]));
    providers().forEach((p) => {
      if (p.status !== "connected") return;
      (p.models || []).forEach((m) => {
        const publicId = p.key + "/" + m.id;
        out.push(live.get(publicId) || { ...m, provider: p.key, providerName: p.name, publicId });
      });
    });
    return out;
  }
  // null / undefined / "" 表示“倍率未知”，不能当成 0 参与免费判断。
  function modelRate(model) {
    if (!model) return null;
    const raw = model.providerMultiplier != null ? model.providerMultiplier : model.multiplier;
    if (raw === null || raw === undefined || raw === "" || typeof raw === "boolean") return null;
    const value = Number(raw);
    return Number.isFinite(value) ? value : null;
  }
  function isFreeModel(model) {
    if (!model) return false;
    if (model.free === true || model.isFree === true || model.tier === "free") return true;
    if (modelRate(model) === 0) return true;
    if (model.free === false || model.isFree === false) return false;
    return /^(免费|不计费|free)(?:$|[\s·/（(])/i.test(String(model.billing || "").trim());
  }

  // 按页面记住各 Agent 的展开状态。搜索和单独筛选时临时展开，不覆盖平时的选择。
  function readExpandedGroups() {
    try {
      const keys = JSON.parse(localStorage.getItem(GROUPS_KEY) || "[]");
      if (Array.isArray(keys)) return new Set(keys);
    } catch (e) { /* 本地存储不可用时只在当前窗口保留。 */ }
    return new Set();
  }
  function modelScope() {
    // 沿用原首页的分组设置，升级后仍能记住已展开的 Agent。
    return S.view === "expose" && S.exposeTab === "order" ? "order" : S.view;
  }
  function groupId(key) { return (modelScope() === "order" ? "overview" : modelScope()) + ":" + key; }
  function searchText(scope = modelScope()) { return (S.queries[scope] || "").trim().toLowerCase(); }
  function modelSearch(id, scope = modelScope(), label = "搜索模型、ID 或 Agent") {
    return '<label class="search">' + ICONS.search + '<input type="search" id="' + id + '" data-model-search="' + scope + '" aria-label="' + label + '" placeholder="' + label + '" value="' + esc(S.queries[scope]) + '"></label>';
  }
  function matchesModel(m, scope = modelScope()) {
    const q = searchText(scope);
    return !q || [modelDisplayName(m), m.publicId, m.providerName, m.vendor, m.id].join(" ").toLowerCase().includes(q);
  }
  function filteringModels() {
    return !!searchText() || (S.view === "models" && (S.filterProvider !== "all" || S.modelFilter !== "all" || S.modelFreeOnly));
  }
  // 模型列表统一使用的“免费模型”快捷筛选开关。
  function freeFilterChip(flag, label, count, extraClass = "") {
    const active = !!S[flag];
    return '<button type="button" class="free-chip' + (active ? ' active' : '') + ' ' + extraClass + '" data-action="toggle-free-filter" data-flag="' + flag + '" aria-pressed="' + active + '" title="' + (active ? '取消只显示免费模型' : '只显示免费模型') + '">' + ICONS.bolt + '<span>' + label + '</span><em>' + count + '</em></button>';
  }
  const searchOpenGroups = new Set();
  const searchClosedGroups = new Set();
  function resetMatches() {
    if (!searchText()) {
      // 搜索期间临时展开/折叠的分组恢复到搜索开始前的状态。
      const prefix = groupId("");
      for (const id of searchOpenGroups) {
        if (id.startsWith(prefix)) expandedGroups.delete(id);
      }
      for (const id of collapsedMatches) {
        if (!id.startsWith(prefix)) continue;
        expandedGroups.add(id);
        collapsedMatches.delete(id);
      }
      for (const id of searchClosedGroups) {
        if (id.startsWith(prefix)) expandedGroups.delete(id);
      }
      searchOpenGroups.clear();
      searchClosedGroups.clear();
    }
  }
  function agentGroups(models) {
    const groups = new Map();
    for (const m of models) {
      const key = m.provider;
      if (!groups.has(key)) {
        const open = filteringModels() ? !collapsedMatches.has(groupId(key)) : expandedGroups.has(groupId(key));
        groups.set(key, { key, name: m.providerName || key, models: [], open });
      }
      groups.get(key).models.push(m);
    }
    return Array.from(groups.values());
  }
  function setGroupsOpen(keys, open) {
    if (filteringModels()) {
      keys.forEach((key) => {
        const id = groupId(key);
        if (open) {
          collapsedMatches.delete(id);
          searchOpenGroups.add(id);
        } else {
          collapsedMatches.add(id);
          searchOpenGroups.delete(id);
          searchClosedGroups.add(id);
        }
      });
    } else {
      keys.forEach((key) => {
        const id = groupId(key);
        if (open) expandedGroups.add(id); else expandedGroups.delete(id);
      });
      try { localStorage.setItem(GROUPS_KEY, JSON.stringify([...expandedGroups])); } catch (e) { /* 仍保留窗口内状态。 */ }
    }
  }
  function groupControls(groups) {
    if (groups.length < 2) return "";
    return '<div class="group-controls"><button type="button" id="expandGroups" data-action="agent-groups" data-open="1">全部展开</button>' +
      '<button type="button" id="collapseGroups" data-action="agent-groups" data-open="0">全部收起</button></div>';
  }
  function agentGroup(group, renderRows, summary = group.models.length + " 个模型", action = "") {
    const { key, name, models, open } = group;
    const id = "agent-models-" + encodeURIComponent(key);
    const provider = providerByKey(key) || {};
    return '<section class="agent-group"><div class="agent-group-head">' +
      '<button type="button" class="agent-group-toggle" id="toggle-' + id + '" data-action="agent-group" data-key="' + esc(key) + '" aria-expanded="' + open + '" aria-controls="' + id + '">' +
      '<i style="background:' + providerColor(provider) + '"></i><b title="' + esc(name) + '">' + esc(name) + '</b>' +
      (provider.regionLabel ? '<small>' + esc(provider.regionLabel) + '</small>' : '') +
      '<small>' + esc(summary) + '</small><span>' + (open ? '收起' : '展开') + '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="m9 6 6 6-6 6"/></svg></span></button>' +
      action + '</div><div class="agent-group-body" id="' + id + '"' + (open ? '' : ' hidden') + '>' +
      (open ? renderRows(models, provider) : '') + '</div></section>';
  }

  // ------------------------------------------------------------ 渲染：侧栏与顶栏
  function renderRail() {
    const g = gateway();
    const connected = providers().filter((p) => p.status === "connected").length;
    const models = (S.data && S.data.models) || [];
    $("#railEndpoint").textContent = g.baseUrl || "http://127.0.0.1:18792/v1";
    $("#railMeta").textContent = connected + " 个 Agent · " + models.length + " 个已启用模型";
    const count = $("#navModelCount");
    const catalog = allModels();
    if (count) count.textContent = String(catalog.length);
    const exposeCount = $("#navExposeCount");
    if (exposeCount) {
      const exposed = models.filter((m) => m.exposed === true).length;
      exposeCount.textContent = String(exposed);
    }
    const freeCount = $("#navFreeCount");
    if (freeCount) freeCount.textContent = String(catalog.filter(isFreeModel).length);
    $$("#nav .nav-item").forEach((btn) => btn.classList.toggle("active", btn.dataset.view === S.view));
  }

  const PAGE_META = {
    overview: ["总览", "查看网关状态，连接和管理本机 Agent。"],
    models: ["模型目录", "查看计费和能力，单独或批量测试模型连通性。"],
    expose: ["对外暴露", "设置客户端可直接调用的模型，以及统一模型的调用顺序。"],
    free: ["免费模型", "查看免费模型，以及哪些模型可以参与免费路由。"],
    checkin: ["签到中心", "集中打开已发现的 Agent 客户端；签到仍由你在官方客户端中完成。"],
    tasks: ["任务中心", "一次提交任务，按模型费用和工作角色交给多个已连接 Agent 协作。"],
    playground: ["测试台", "选一个 Agent 和模型发一条消息，验证账号、额度与网关链路是否正常。"],
    guide: ["接入指南", "把本地网关配置给 Codex、Claude Code、Cherry Studio 或你自己的 Agent。"],
    logs: ["请求日志", "最近通过本地网关的模型调用记录（最多保留 200 条）。"],
  };
  function renderTopbar() {
    const meta = PAGE_META[S.view] || PAGE_META.overview;
    $("#pageTitle").textContent = meta[0];
    $("#pageSub").textContent = meta[1];
  }

  // ------------------------------------------------------------ 对外暴露 · 模型顺序
  function chainRow(ref, index, model, status) {
    const reason = status?.reason || (!model ? "未连接或已停用" : !taskHasQuota(model) ? "额度已用尽" : "");
    const isFailed = !!status?.disabled;
    const name = model ? modelDisplayName(model) : status?.modelName || ref;
    const move = (offset, title, icon, disabled) =>
      '<button type="button" class="chain-icon" data-action="chain-move" data-index="' + index + '" data-dir="' + offset + '" title="' + title + '" aria-label="' + title + '"' + (disabled || S.chainBusy ? ' disabled' : '') + '>' + icon + '</button>';
    const count = S.chainDraft.length;
    const posLabel = '第 ' + (index + 1) + ' 位序号，输入编号调整顺序';
    return '<li class="chain-row' + (reason ? ' is-blocked' : '') + '" data-index="' + index + '">' +
      '<button type="button" class="chain-drag-handle" data-index="' + index + '" title="按住拖动调整顺序" aria-label="拖动调整第 ' + (index + 1) + ' 项顺序"' + (S.chainBusy ? ' disabled' : '') + '><svg viewBox="0 0 16 24" aria-hidden="true"><circle cx="5" cy="5" r="1.6"/><circle cx="11" cy="5" r="1.6"/><circle cx="5" cy="12" r="1.6"/><circle cx="11" cy="12" r="1.6"/><circle cx="5" cy="19" r="1.6"/><circle cx="11" cy="19" r="1.6"/></svg></button>' +
      '<input type="number" class="chain-step' + (index === 0 ? ' is-first' : '') + '" data-action="chain-pos-input" data-index="' + index + '" value="' + (index + 1) + '" min="1" max="' + count + '" step="1" title="输入目标序号（1-' + count + '）后回车或失焦" aria-label="' + posLabel + '"' + (S.chainBusy ? ' disabled' : '') + '><span class="chain-copy" title="' + esc(ref) + '"><b>' + esc(name) + '</b>' +
      '<code>' + esc(ref) + '</code>' + (reason ? '<small>跳过 · ' + esc(reason) + '</small>' : '') + '</span>' +
      (model && !reason ? modelPrice(model) : '') + '<span class="chain-row-actions">' +
      (isFailed ? '<button type="button" class="btn soft sm requeue-btn" data-action="chain-requeue" data-ref="' + esc(ref) + '" title="失败后不会自动重试；点击手动重新加入队列">重新加入队列</button>' : '') +
      (S.chainDraft.length > 2 ? move(-index, "置顶", '<svg viewBox="0 0 24 24"><path d="M5 4h14M12 20V8m-5 5 5-5 5 5"/></svg>', !index) : '') +
      move(-1, "上移", "↑", !index) + move(1, "下移", "↓", index === S.chainDraft.length - 1) +
      '<button type="button" class="chain-icon remove" data-action="chain-remove" data-index="' + index + '" title="移除" aria-label="移除"' + (S.chainBusy ? ' disabled' : '') + '>' + ICONS.close + '</button></span></li>';
  }
  function chainEditor() {
    const chain = S.data.routeChain || {};
    const name = esc(chain.name || "omniroute");
    const draft = S.chainDraft;
    const models = S.data.models.filter((m) => m.enabled && m.callable !== false);
    const catalog = new Map(models.map((m) => [m.publicId, m]));
    const statuses = new Map((chain.status || []).map((entry) => [entry.publicId, entry]));
    const positions = new Map(draft.map((ref, i) => [ref, i + 1]));
    const freeCount = models.filter(isFreeModel).length;
    const groups = agentGroups(models.filter((m) => matchesModel(m) && (!S.chainFreeOnly || isFreeModel(m))));
    const savedName = chain.name || "omniroute";
    const nameBusy = S.nameBusy;
    let html = '<section class="settings-summary unified-head"><div><h2>统一模型 <code>' + name + '</code>' +
      '<span class="unified-name-edit"><input type="text" id="unifiedModelName" class="unified-name-input" value="' + esc(savedName) + '" maxlength="60" spellcheck="false" autocomplete="off" aria-label="自定义统一模型名称" placeholder="omniroute"' + (nameBusy ? ' disabled' : '') + '>' +
      '<button type="button" class="btn soft sm" data-action="unified-name-save"' + (nameBusy ? ' disabled' : '') + '>' + (nameBusy ? '保存中…' : '保存名称') + '</button></span></h2>' +
      '<p>按顺序尝试，额度耗尽或开始回复前失败时自动切换。加入的模型即使未单独公开，也会被调用并按各自规则计费。' +
      '<br><span class="unified-name-hint">名称可自定义（默认 <code>omniroute</code>），仅限小写字母、数字、点、下划线或短横线；改名后客户端需用新名称调用，旧名称不再可用。</span></p></div>' +
      '<button class="btn ghost sm" data-action="copy" data-copy="' + name + '">' + ICONS.copy + '复制模型名</button></section>';
    html += '<div class="chain-panel"><section class="chain-picker"><div class="chain-picker-head"><h3>添加模型</h3>' + groupControls(groups) + '</div>' +
      '<div class="chain-picker-tools">' + modelSearch("chainSearch") + freeFilterChip("chainFreeOnly", "只看免费", freeCount) + '</div><div class="chain-options">';
    if (!groups.length) html += '<div class="chain-empty">' + (models.length ? '没有匹配的模型，请换个关键词。' : '请先在总览连接 Agent，并在模型目录中启用模型。') + '</div>';
    groups.forEach((group) => {
      const added = group.models.filter((m) => positions.has(m.publicId)).length;
      const summary = group.models.length + " 个模型" + (added ? " · 已加入 " + added : "");
      html += agentGroup(group, (list) => list.map((m) => {
        const position = positions.get(m.publicId);
        return '<button type="button" class="chain-option' + (position ? ' taken' : '') + '" data-action="chain-add" data-ref="' + esc(m.publicId) + '"' +
          (position || S.chainBusy ? ' disabled' : '') + ' title="' + esc(modelDescription(m)) + '">' +
          '<span><b>' + esc(modelDisplayName(m)) + '</b><small>' + esc(m.publicId) + '</small></span>' + modelPrice(m) +
          (position ? '<em>第 ' + position + ' 位</em>' : ICONS.plus) + '</button>';
      }).join(""), summary);
    });
    const note = S.chainDraftDirty ? '未保存' : draft.length ? (chain.ready ?? draft.length) + ' / ' + draft.length + ' 可用' : '未设置';
    html += '</div></section><section class="chain-body"><div class="chain-picker-head"><h3>调用顺序 <span class="section-count">' + draft.length + '</span></h3>' +
      '<span class="badge ' + (S.chainDraftDirty ? 'warn' : 'off') + '">' + note + '</span></div>';
    if (S.chainError) html += '<div class="chain-error" role="alert">' + esc(S.chainError) + '</div>';
    if (!draft.length) {
      html += '<div class="chain-empty"><b>' + (S.chainDraftDirty ? '保存后将清空顺序' : '先添加一个模型') + '</b><p>点击模型加入列表，排在最前面的模型会优先使用。</p></div>';
    } else {
      html += '<div class="chain-list-hint">拖动手柄调整顺序，或直接点击序号输入编号</div><ol class="chain-list">' + draft.map((ref, i) => chainRow(ref, i, catalog.get(ref), statuses.get(ref))).join('') + '</ol>';
    }
    const disabled = S.chainBusy || !S.chainDraftDirty ? ' disabled' : '';
    return html + '<div class="chain-actions"><button class="btn primary" data-action="chain-save"' + disabled + '>' +
      (S.chainBusy ? '正在保存…' : '保存顺序') + '</button><button class="btn ghost" data-action="chain-reset"' + disabled + '>撤销更改</button></div></section></div>' +
      '<div class="chain-tools"><button class="btn soft sm" data-action="cc-switch-open-modal"' + (S.ccSwitchBusy ? ' disabled' : '') + '>' + (S.ccSwitchBusy ? '导入中…' : ICONS.bolt + '一键导入到 cc-switch') + '</button><button class="link-btn" data-action="refresh-routing">同步模型与倍率</button><button class="link-btn" data-action="reset-route-health">清除临时冷却</button></div>';
  }

  // ------------------------------------------------------------ 渲染：总览
  function unknownAgentPanel() {
    if (!S.addAgentOpen) return "";
    const customCount = providers().filter((p) => p.family === "custom" || String(p.key).startsWith("dynamic-") || p.integration === "registered" || p.registered).length;
    let html = '<section class="future-agent"><div class="future-head"><div><p class="future-kicker">未知产品</p><h2>以后出现新的 Agent，怎么接？</h2><p>具备 OpenAI 兼容接口的工具可以直接接入；只有桌面客户端、没有公开接口的产品只能先登记识别，不能假装成模型来源。</p></div>' +
      '<div class="future-head-actions"><span class="future-count">' + customCount + ' 个自定义接入</span><button class="btn ghost sm" data-action="toggle-add-agent">收起</button></div></div>' +
      '<div class="future-grid">' +
      '<article class="future-card primary"><h3>接入兼容接口</h3><p>填写服务地址、密钥和模型 ID。支持 Chat Completions 和 Responses 两种上游协议。</p>' +
      '<button class="btn soft sm" data-action="add-custom">' + ICONS.plus + '添加自定义服务</button></article>' +
      '<article class="future-card"><h3>登记识别项</h3><p>只把产品名记为占位识别，不填任何凭据；等它公开接口或出现兼容端点后再接入。</p>' +
      '<button class="btn ghost sm" data-action="document-agent">登记未知 Agent</button></article>' +
      '<article class="future-card"><h3>本机已装但没识别</h3><p>扫描能发现安装目录；若登录凭据格式未知，可在产品详情里手动填写令牌与地址。</p>' +
      '<button class="btn ghost sm" data-action="scan">重新扫描本机</button></article>' +
      '</div>' +
      '<p class="future-note">规则：控制台只把实际连接到模型的 Agent 计入路由候选。识别到的客户端不会自动消耗额度，也不会被显示成可调用模型。</p></section>';
    return html;
  }
  function planBlock(p) {
    if (p.status !== "connected") return "";
    const plan = p.plan;
    if (!plan) {
      return '<div class="plan-block"><div class="plan-line"><span class="plan-name">未提供额度</span>' +
        '<span class="plan-meta" style="margin:0">' + p.models.length + " 个模型</span></div></div>";
    }
    const hasTotal = plan.total != null && plan.total > 0 && !plan.unlimited;
    const pct = hasTotal ? Math.max(0, Math.min(100, (Number(plan.remaining || 0) / Number(plan.total)) * 100)) : 0;
    const low = hasTotal && pct < 15;
    let html = '<div class="plan-block"><div class="plan-line"><span class="plan-name' + (plan.isPaid ? " paid" : "") + '">' + esc(plan.planName || "套餐") + "</span>";
    if (hasTotal) {
      html += '<span class="plan-credits">' + esc(creditsText(plan)) + "<small>/ " + fmtNum(plan.total) + " " + unitText(plan) + "</small></span>";
    } else {
      html += '<span class="plan-credits">' + esc(creditsText(plan)) + "</span>";
    }
    html += "</div>";
    if (hasTotal) html += '<div class="meter' + (low ? " low" : "") + '"><i style="width:' + pct.toFixed(1) + '%"></i></div>';
    html += '<div class="plan-meta"><span>';
    if (plan.unlimited) html += "不限量";
    else if (plan.used != null) html += "已用 " + fmtNum(plan.used) + " " + unitText(plan);
    else html += esc(plan.note || "按量计费");
    html += "</span><span>" + p.models.length + " 个模型</span></div></div>";
    return html;
  }

  function providerCard(p) {
    if (isCatalog(p)) return catalogCard(p);
    const connected = p.status === "connected";
    const isErr = p.status === "error";
    const busy = !!S.busy[p.key];
    const expanded = !!S.expandedProviders[p.key];
    const cls = "pcard" + (connected ? " is-connected" : isErr ? " is-error" : "");
    let html = '<article class="' + cls + '" data-key="' + esc(p.key) + '">';
    html += '<div class="pc-head">' + glyph(p) + '<div class="pc-title"><h3>' + esc(p.name) + " " + regionBadge(p) +
      (p.experimental ? ' <span class="badge exp">实验性</span>' : "") + "</h3><p>" + esc(p.tagline || "") + "</p></div>";
    if (connected) html += '<span class="pill-status ok"><i class="dot ok"></i>已连接</span>';
    else if (isErr) html += '<span class="pill-status err">需处理</span>';
    else html += '<span class="pill-status off">未连接</span>';
    html += "</div>";

    html += '<div class="pc-body">';
    if (connected) {
      const account = p.account || {};
      html += '<div class="pc-account"><div class="avatar">' + esc(initial(account.name)) + "</div><div><b>" + esc(account.name || "已连接账号") +
        "</b><small>" + esc(account.detail || (p.source === "manual" ? "手动配置" : "本机登录")) + "</small></div></div>";
      html += planBlock(p);
    } else if (isErr) {
      html += '<div class="pc-error">' + esc((p.error || "连接失败").slice(0, 260)) + "</div>";
      const hint = p.meta && p.meta.scan && p.meta.scan.detail;
      if (hint) html += '<p class="pc-note muted">' + esc(hint) + "</p>";
    } else {
      html += '<p class="pc-hint">' + esc((p.meta && p.meta.scan && p.meta.scan.detail) || "扫描本机登录信息，或在详情中配置 API Key。") + "</p>";
    }
    html += "</div>";
    if (connected && expanded) {
      const plan = p.plan || {};
      const logs = ((S.data && S.data.logs) || []).filter((entry) => entry.provider === p.key);
      const promptTokens = logs.reduce((sum, entry) => sum + Number(entry.prompt_tokens || 0), 0);
      const completionTokens = logs.reduce((sum, entry) => sum + Number(entry.completion_tokens || 0), 0);
      html += '<div class="pc-expanded"><div class="pc-usage"><div><span>账号已消耗</span><b>' + esc(plan.used == null ? "—" : fmtNum(plan.used) + " " + unitText(plan)) + '</b></div><div><span>剩余额度</span><b>' + esc(plan.remaining == null ? "—" : creditsText(plan)) + '</b></div><div><span>最近请求</span><b>' + esc(logs.length ? logs.length + " 次" : "暂无") + '</b></div><div><span>Tokens</span><b>' + esc(promptTokens + completionTokens ? fmtNum(promptTokens + completionTokens) : "—") + '</b></div></div><div class="pc-model-list"><div class="pc-expanded-title">模型 <em>' + esc(String((p.models || []).length)) + '</em></div>';
      (p.models || []).slice(0, 12).forEach((m) => {
        html += '<div class="pc-model-row" title="' + esc(modelDescription(m)) + '"><div><b>' + esc(modelDisplayName(m)) + '</b><code>' + esc(m.id) + '</code></div>' +
          (m.enabled ? modelPrice(m) : modelStatus(m)) + '</div>';
      });
      if (p.models?.length) html += '<button class="link-btn" data-action="go-view" data-view="models" data-key="' + esc(p.key) + '">查看全部 ' + p.models.length + ' 个模型 →</button>';
      html += '</div></div>';
    }

    html += '<div class="pc-actions">';
    html += '<button class="btn primary' + (busy ? " busy" : "") + '" data-action="connect" data-key="' + esc(p.key) + '"' + (busy ? " disabled" : "") + ">" +
      (busy ? "读取中…" : connected ? "重新读取" : "读取登录信息") + "</button>";
    if (connected) html += '<button class="btn ghost sm provider-expand-btn" data-action="provider-expand" data-key="' + esc(p.key) + '" aria-expanded="' + (expanded ? "true" : "false") + '">' + (expanded ? "收起模型与用量" : "模型与用量") + "</button>";
    html += '<span class="spacer"></span>';
    if (!p.builtin) html += '<button class="btn icon soft" data-action="delete-custom" data-key="' + esc(p.key) + '" title="删除服务" aria-label="删除 ' + esc(p.name) + '">✕</button>';
    html += '<button class="btn icon soft" data-action="open" data-key="' + esc(p.key) + '" title="查看详情">' + ICONS.info + "</button>";
    html += "</div>";
    html += "</article>";
    return html;
  }

  function renderOverview() {
    const g = gateway();
    const connected = providers().filter((p) => p.status === "connected");
    const models = (S.data && S.data.models) || [];
    const scanning = !!(S.scanBusy || (S.data && S.data.autoConnecting));
    const key = g.apiKey || "";
    const masked = S.showKey ? key : (key ? key.slice(0, 12) + "••••••••••••" + key.slice(-4) : "—");
    let html = "";
    html += '<section class="gateway-banner">' +
      '<div><span class="gb-kicker"><i class="dot ok"></i>本地网关运行中 · 仅监听 127.0.0.1</span>' +
      '<div class="gb-row"><span class="gb-label">API 地址</span><div class="gb-code"><span>' + esc(g.baseUrl || "") + '</span><button data-action="copy" data-copy="' + esc(g.baseUrl || "") + '">' + ICONS.copy + "复制</button></div></div>" +
      '<div class="gb-row"><span class="gb-label">API Key</span><div class="gb-code"><span>' + esc(masked) + '</span>' +
      '<button data-action="toggle-key">' + (S.showKey ? "隐藏" : "显示") + "</button>" +
      '<button data-action="copy" data-copy="' + esc(key) + '">' + ICONS.copy + "复制</button></div></div>" +
      "</div>" +
      '<div class="gb-stats">' +
      '<div class="gb-stat"><b>' + connected.length + "</b><small>已连接 Agent</small></div>" +
      '<div class="gb-stat"><b>' + models.length + "</b><small>已启用模型</small></div>" +
      '<div class="gb-stat"><b>' + (g.requests || 0) + "</b><small>累计请求</small></div>" +

      '<div class="gb-note">客户端使用此地址和 Key，模型在「对外暴露」中设置。</div>' +
      "</div></section>";

    const all = providers();
    const counts = {all: all.length, gateway: all.filter((p) => !isCatalog(p)).length, connected: connected.length, installed: all.filter(isInstalled).length};
    const query = S.providerQuery.trim().toLocaleLowerCase();
    const visible = all.filter((p) => {
      if (S.providerFilter === "gateway" && isCatalog(p)) return false;
      if (S.providerFilter === "connected" && p.status !== "connected") return false;
      if (S.providerFilter === "installed" && !isInstalled(p)) return false;
      return !query || [p.name, p.key, p.family, p.tagline, ...(p.searchAliases || [])].join(" ").toLocaleLowerCase().includes(query);
    }).sort((a, b) => Number(b.status === "connected") - Number(a.status === "connected") || Number(isInstalled(b)) - Number(isInstalled(a)) || Number(isCatalog(a)) - Number(isCatalog(b)));
    html += '<div class="section-head agent-section-head"><div><h2>Agent 与模型服务 <span class="section-count">' + all.length + '</span></h2><button class="link-btn" data-action="toggle-add-agent" aria-expanded="' + S.addAgentOpen + '">' + (S.addAgentOpen ? '收起接入说明' : '如何接入新 Agent？') + '</button></div><div class="section-actions"><div class="provider-view-toggle"><button class="view-toggle' + (S.providerLayout === "list" ? " active" : "") + '" data-action="provider-layout" data-layout="list">☷ 列表</button><button class="view-toggle' + (S.providerLayout === "grid" ? " active" : "") + '" data-action="provider-layout" data-layout="grid">⊞ 卡片</button></div><button class="btn soft sm' + (scanning ? " busy" : "") + '" data-action="scan"' + (scanning ? " disabled" : "") + '>' + ICONS.refresh + (scanning ? "扫描中…" : "扫描本机 Agent") + '</button><button class="btn soft sm" data-action="add-custom">' + ICONS.plus + '添加服务</button></div></div>';
    html += unknownAgentPanel();
    html += '<div class="provider-toolbar"><div class="provider-filters">';
    [["all", "全部"], ["gateway", "可接入"], ["connected", "已连接"], ["installed", "本机发现"]].forEach(([id, label]) => {
      html += '<button class="provider-filter' + (S.providerFilter === id ? " active" : "") + '" data-action="provider-filter" data-filter="' + id + '">' + label + '<span>' + counts[id] + '</span></button>';
    });
    html += '</div><input id="providerSearch" class="provider-search" type="search" placeholder="搜索 Agent、产品或服务…" aria-label="搜索 Agent 产品" value="' + esc(S.providerQuery) + '"></div>';
    html += '<div class="overview-scroll"><div class="provider-grid' + (S.providerLayout === "list" ? " provider-list" : "") + '">';
    visible.forEach((p) => { html += providerCard(p); });
    if (!visible.length) html += '<div class="panel provider-empty">没有匹配的产品，请调整搜索或筛选。</div>';
    html += '</div><p class="catalog-explainer">显示 ' + visible.length + ' / ' + all.length + ' 项 · 可接入表示已有适配器，连接成功后才会提供模型；安装识别不代表已接入。</p>';

    const routing = (S.data && S.data.routing) || {};
    html += '<div class="panel routing-panel"><div class="routing-head"><div><h3>自动路由与失败记录</h3><p>这里设置 <code>auto</code> 和 <code>free</code>。统一模型请在「对外暴露 → 模型顺序」中调整。</p></div><div class="routing-stats"><span><b>' + (routing.freeModels || 0) + '</b> 免费</span><span><b>' + (routing.candidates || 0) + '</b> 候选</span><span class="' + (routing.active === false ? 'off' : 'on') + '">' + (routing.active === false ? '已暂停' : '自动') + '</span></div></div>' +
      '<div class="routing-actions"><label><input type="checkbox" id="routeFree" ' + (((routing.policy || {}).preferFree !== false) && ((routing.policy || {}).freeRouting !== false) ? 'checked' : '') + '> 优先免费</label><label><input type="checkbox" id="routePaid" ' + ((routing.policy || {}).allowPaidFallback !== false ? 'checked' : '') + '> 允许付费回退</label><label><input type="checkbox" id="routeEnabled" ' + (routing.active !== false ? 'checked' : '') + '> 启用自动路由</label><button class="btn soft sm" data-action="save-routing">保存自动路由</button><button class="btn ghost sm" data-action="reset-routing">清空记录</button></div>' +
      '<div class="routing-events">' + ((routing.events || []).length ? routing.events.slice(0, 6).map(e => '<div><span>' + esc(e.reason || '') + '</span><b>' + esc(e.to || '') + '</b><em>' + esc(e.result || '') + '</em></div>').join('') : '<p class="muted">暂无路由记录；发生切换或失败后会显示。</p>') + '</div></div>';
    html += '<div class="section-head"><div><h2>模型速览</h2><p>外部应用可直接调用标为「对外可见」的模型。</p></div>' +
      '<button class="link-btn" data-action="go-view" data-view="models">查看全部 ' + allModels().length + " 个模型 →</button></div>";
    if (!models.length) {
      html += '<div class="panel"><div class="empty">' + ICONS.bolt + "<b>还没有可用模型</b>先在上方读取一个产品的登录信息，或添加自定义服务。</div></div>";
    } else {
      html += '<div class="panel"><table class="data"><thead><tr><th>模型</th><th>来源</th><th>上下文</th><th>计费</th><th>状态</th><th></th></tr></thead><tbody>';
      models.slice(0, 6).forEach((m) => {
        const p = providerByKey(m.provider) || { family: String(m.provider || m.publicId || "custom").split("-")[0], name: m.providerName };
        html += "<tr><td class=\"model-cell\"><b>" + esc(modelDisplayName(m)) + "</b><code>" + esc(m.publicId) + "</code></td>" +
          '<td><span class="prov-tag"><i style="background:' + providerColor(p) + '"></i>' + esc(m.providerName || m.provider) + "</span></td>" +
          '<td class="mono-sm">' + fmtContext(m.context) + "</td>" +
          '<td>' + modelPrice(m) + '</td><td>' + modelStatus(m) + '</td><td class="actions-cell">' + copyModel(m) + '</td></tr>';
      });
      html += "</tbody></table></div>";
    }
    html += '</div>'; // 结束 overview-scroll
    $("#viewRoot").innerHTML = html;
  }

  // ------------------------------------------------------------ 渲染：模型目录
  function modelCost(m) {
    if (isFreeModel(m)) return "免费";
    const rate = modelRate(m);
    return m.billing || (rate == null ? "计费未知" : "倍率 ×" + fmtRate(rate));
  }
  function modelPrice(m) {
    const cost = esc(modelCost(m));
    return isFreeModel(m) ? '<em class="free-badge">免费</em>' : '<span class="model-price" title="' + cost + '">' + cost + '</span>';
  }
  function modelStatus(m) {
    if (m.callable === false) return '<span class="badge warn">不可调用</span>';
    if (!m.enabled) return '<span class="badge off">已停用</span>';
    return m.exposed ? '<span class="badge ok">对外可见</span>' : '<span class="badge off">未公开</span>';
  }
  function modelSwitch(m) {
    const tip = m.callable === false ? "服务商标记为不可调用" : m.enabled ? "停用模型" : "启用模型";
    return '<button class="switch' + (m.enabled ? ' on' : '') + '" role="switch" aria-checked="' + !!m.enabled + '" aria-label="' + tip + ' ' + esc(m.publicId) + '" title="' + tip + '" data-action="toggle-model" data-key="' + esc(m.provider) + '" data-model="' + esc(m.id) + '" data-enabled="' + (m.enabled ? '0' : '1') + '"' + (m.callable === false ? ' disabled' : '') + '></button>';
  }
  function copyModel(m) {
    return '<button class="btn icon ghost" title="复制模型 ID" aria-label="复制模型 ID ' + esc(m.publicId) + '" data-action="copy" data-copy="' + esc(m.publicId) + '">' + ICONS.copy + '</button>';
  }
  function checkBlocked(m) {
    if (m.callable === false) return "不可调用";
    if (!m.enabled) return "已停用";
    return taskHasQuota(m) ? "" : "额度用尽";
  }
  function checkButton(m) {
    const id = m.publicId;
    const blocked = checkBlocked(m);
    const run = S.checkRun;
    const current = run?.active && run.current === id;
    const result = S.checks.get(id);
    const ms = result?.durationMs;
    const duration = ms == null ? "" : ms < 1000 ? ms + " ms" : (ms / 1000).toFixed(1) + " s";
    const label = blocked || (current ? "测试中…" : result ? (result.ok ? "✓ " + duration : result.label) : "测试");
    const info = result ? [result.ok ? "连通" : result.label, duration, result.message, "点击重测"].filter(Boolean).join(" · ") : "发送一条短消息，可能消耗额度";
    const state = blocked ? "blocked" : current ? "pending" : !result ? "" : result.skipped ? "blocked" : result.ok ? "passed" : "failed";
    return '<button type="button" class="check-button ' + state + '" data-action="model-test" data-ref="' + esc(id) +
      '" aria-label="' + esc("测试 " + id + " · " + label) + '" title="' + esc(blocked || (current ? label : info)) + '"' +
      (blocked || run?.active ? ' disabled' : '') + '>' + esc(label) + '</button>';
  }
  function checkSummary() {
    const r = S.checkRun;
    if (!r) return "";
    const status = r.active ? (r.stop ? "正在停止" : "正在测试") : r.done < r.total ? "已停止" : "测试完成";
    return '<div class="check-summary' + (r.active ? ' checking' : '') + '" role="status"><b>' + status + ' ' + r.done + ' / ' + r.total +
      '</b><span>连通 ' + r.ok + '</span><span class="' + (r.failed ? 'check-error' : '') + '">失败 ' + r.failed + '</span>' +
      (r.skipped ? '<span>跳过 ' + r.skipped + '</span>' : '') +
      '<span class="check-current" title="' + esc(r.current) + '">' + esc(r.current || "结果保留至刷新页面") + '</span>' +
      (r.active ? '<button class="btn ghost sm" data-action="test-stop"' + (r.stop ? ' disabled' : '') + '>' + (r.stop ? '等待当前请求结束' : '停止测试') + '</button>' :
        '<button class="link-btn" data-action="test-dismiss">关闭</button>') + '</div>';
  }
  function askModelCheck(el) {
    if (S.checkRun?.active) return;
    const {filtered} = modelCatalog();
    const {key, ref} = el.dataset;
    const matches = filtered.filter((m) => (!key || m.provider === key) && (!ref || m.publicId === ref));
    const targets = matches.filter((m) => !checkBlocked(m));
    if (!targets.length) { toast("当前范围没有可以测试的模型。", "err"); return; }
    const scope = ref || (key ? providerByKey(key).name + (filteringModels() ? " · 当前筛选" : "") : filteringModels() ? "当前筛选结果" : "所有 Agent");
    const paid = targets.filter((m) => !isFreeModel(m)).length;
    const hidden = targets.filter((m) => !m.exposed).length;
    const skip = matches.length - targets.length;
    S.pendingChecks = targets;
    openModal('<h3>测试 ' + targets.length + ' 个模型的连通性</h3><p class="sub check-scope">' + esc(scope) + '</p>' +
      '<p>依次发送「只回复 OK」，只测试指定模型，不切换到备用模型。' + (hidden ? '其中 ' + hidden + ' 个未公开，测试不会更改可见性。' : '') + '</p>' +
      (skip ? '<p class="sub">已排除 ' + skip + ' 个停用、不可调用或额度用尽的模型。</p>' : '') +
      '<div class="callout">' + ICONS.info + '<div>' + (paid ? paid + ' 个模型收费或计费未知。' : '') + '测试会调用上游服务，可能消耗额度。</div></div>' +
      '<div class="modal-actions"><button class="btn ghost" data-action="close-modal">取消</button><button class="btn primary" data-action="test-start">开始测试</button></div>');
    $('#modal [data-action="test-start"]').focus();
  }
  function refreshChecks() {
    if (S.view !== "models") return;
    const input = document.activeElement;
    const selection = input.id === "modelSearch" ? [input.selectionStart, input.selectionEnd] : null;
    renderView();
    if (selection) {
      $("#modelSearch").focus({preventScroll: true});
      $("#modelSearch").setSelectionRange(...selection);
    }
  }
  async function runModelChecks() {
    const models = S.pendingChecks;
    if (!models?.length || S.checkRun?.active) return;
    closeModal();
    const run = S.checkRun = {active: true, total: models.length, done: 0, ok: 0, failed: 0, skipped: 0};
    try {
      for (const m of models) {
        if (run.stop) break;
        run.current = m.publicId;
        refreshChecks();
        try {
          const result = await api("/api/models/test", "POST", {model: m.publicId, freeOnly: isFreeModel(m)});
          if (result?.model !== m.publicId || typeof result.ok !== "boolean") throw new Error("没有收到测试结果");
          S.checks.set(m.publicId, result);
          if (result.ok) run.ok++; else run.failed++;
        } catch (e) {
          if (e.status === 409 || e.status === 404) {
            run.skipped++;
            S.checks.set(m.publicId, {label: "已跳过", message: e.message, skipped: true});
          } else {
            toast(e.message || "网关连接中断，测试已停止", "err");
            break;
          }
        }
        run.done++;
        if (!run.stop && run.done < run.total) await new Promise((resolve) => setTimeout(resolve, 180));
      }
    } finally {
      run.current = "";
      run.active = false;
      refreshChecks();
      if (S.view !== "models") toast("模型测试已结束，连通 " + run.ok + " 个，失败 " + run.failed + " 个");
    }
  }
  function modelCatalog() {
    const models = allModels();
    const agents = providers().filter((p) => p.status === "connected" && p.models?.length);
    if (!agents.some((p) => p.key === S.filterProvider)) S.filterProvider = "all";
    const filters = [
      ["all", "全部模型", () => true], ["visible", "对外可见", (m) => m.enabled && m.exposed],
      ["hidden", "未公开", (m) => m.enabled && !m.exposed], ["enabled", "已启用", (m) => m.enabled],
      ["disabled", "已停用或不可调用", (m) => !m.enabled], ["free", "免费", isFreeModel],
      ["passed", "测试连通", (m) => S.checks.get(m.publicId)?.ok],
      ["failed", "测试失败", (m) => S.checks.get(m.publicId)?.ok === false],
      ["untested", "尚未测试", (m) => S.checks.get(m.publicId)?.ok == null],
      ["tools", "工具调用", (m) => m.tools], ["images", "视觉", (m) => m.images], ["reasoning", "推理", (m) => m.reasoning]
    ];
    const matchesFilter = filters.find(([id]) => id === S.modelFilter)[2];
    const filtered = models.filter((m) => (S.filterProvider === "all" || m.provider === S.filterProvider) && matchesFilter(m) && matchesModel(m) && (!S.modelFreeOnly || isFreeModel(m)));
    return {models, agents, filters, filtered};
  }
  function renderModels() {
    const {models, agents, filters, filtered} = modelCatalog();
    const groups = agentGroups(filtered);
    const running = S.checkRun?.active;
    const freeCount = models.filter(isFreeModel).length;
    let html = '<div class="filter-bar model-toolbar">' + modelSearch("modelSearch") +
      '<select id="modelAgent" aria-label="按 Agent 筛选"><option value="all">全部 Agent</option>' + agents.map((p) =>
        '<option value="' + esc(p.key) + '"' + (S.filterProvider === p.key ? ' selected' : '') + '>' + esc(p.name + " " + (p.regionLabel || "")) + ' (' + p.models.length + ')</option>'
      ).join('') + '</select><select id="modelFilter" aria-label="按状态或能力筛选">' + filters.map(([id, label]) =>
        '<option value="' + id + '"' + (S.modelFilter === id ? ' selected' : '') + '>' + label + '</option>'
      ).join('') + '</select>' + freeFilterChip("modelFreeOnly", "只看免费", freeCount) + '<div class="model-view-toggle">' + [["list", "列表"], ["grid", "卡片"]].map(([id, label]) =>
        '<button class="view-toggle' + (S.modelLayout === id ? ' active' : '') + '" data-action="model-layout" data-layout="' + id + '" aria-pressed="' + (S.modelLayout === id) + '">' + label + '</button>'
      ).join('') + '</div></div>';
    html += '<div class="model-results"><span>共 ' + filtered.length + ' 个模型 · ' + groups.length + ' 个 Agent · ' + (S.modelLayout === 'grid' ? '卡片视图' : '列表视图') + '</span>' +
      (filteringModels() ? '<button class="link-btn" data-action="reset-filters">清除筛选</button>' : '') +
      '<button class="btn primary sm" data-action="test-filtered"' + (running || !filtered.some((m) => !checkBlocked(m)) ? ' disabled' : '') + '>' +
      (filteringModels() ? '测试筛选结果' : '测试全部') + '</button>' + groupControls(groups) + '</div>' + checkSummary();
    if (!groups.length) html += '<div class="panel empty">' + (models.length ? '没有匹配的模型，请更换关键词或清除筛选。' : '请先在总览连接 Agent。') + '</div>';
    groups.forEach((group) => {
      const checked = group.models.map((m) => S.checks.get(m.publicId));
      const passed = checked.filter((r) => r?.ok).length;
      const failed = checked.filter((r) => r?.ok === false).length;
      const summary = group.models.length + ' 个模型' + (passed || failed ? ' · 连通 ' + passed + ' / 失败 ' + failed : '');
      const action = '<button class="btn ghost sm" data-action="test-group" data-key="' + esc(group.key) + '"' +
        (running || !group.models.some((m) => !checkBlocked(m)) ? ' disabled' : '') + '>测试本组</button>';
      html += agentGroup(group, modelGroupRows, summary, action);
    });
    $("#viewRoot").innerHTML = html;
  }
  function modelDetails(m, plan) {
    const usage = plan.used == null ? "未提供" : fmtNum(plan.used) + " " + unitText(plan);
    const info = [["服务商", m.vendor], ["上下文", fmtContext(m.context)], ["最大输出", m.maxOutput && fmtContext(m.maxOutput)],
      ["计费", m.billing || modelCost(m)], ["账号已消耗", usage], ["账号剩余额度", plan.unlimited ? "不限量" : plan.remaining == null ? "未提供" : fmtNum(plan.remaining) + " " + unitText(plan)]];
    const description = [m.description, m.note].filter(Boolean).join(" · ");
    return '<div class="model-detail-grid">' + (description ? '<div class="detail-desc"><b>' + esc(description) + '</b></div>' : '') +
      info.filter(([, value]) => value).map(([key, value]) => '<div><span>' + key + '</span><b>' + esc(value) + '</b></div>').join('') + '</div>';
  }
  function modelGroupRows(models, provider) {
    const grid = S.modelLayout === "grid";
    let html = grid ? '<div class="model-card-grid">' : '<div class="model-panel"><table class="data"><thead><tr><th>模型 / ID</th><th>上下文</th><th>计费</th><th>能力</th><th>状态</th><th>连通性</th><th>启用</th><th>复制</th></tr></thead><tbody>';
    for (const m of models) {
      const expanded = !!S.expandedModels[m.publicId];
      const caps = (m.tools ? '<span class="cap tool">工具</span>' : '') + (m.images ? '<span class="cap vision">视觉</span>' : '') + (m.reasoning ? '<span class="cap reason">推理</span>' : '');
      const tags = '<div class="cap-tags">' + (caps || '<span class="cap">文本</span>') + '</div>';
      const title = esc(modelDescription(m));
      const name = '<button class="model-expand" id="details-' + encodeURIComponent(m.publicId) + '" data-action="toggle-model-details" data-model-id="' + esc(m.publicId) + '" aria-expanded="' + expanded + '" title="' + title + '">' +
        '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="m9 6 6 6-6 6"/></svg><span><b>' + esc(modelDisplayName(m)) + '</b><code>' + esc(m.publicId) + '</code></span></button>';
      const result = S.checks.get(m.publicId);
      const note = result && !result.ok && !checkBlocked(m) ? '<div class="check-reason">' + esc(result.message) + '</div>' : '';
      const details = expanded ? modelDetails(m, provider.plan || {}) : '';
      if (grid) {
        html += '<article class="model-card model-grid-card' + (expanded ? ' expanded' : '') + '" title="' + title + '">' + name +
          '<div class="model-card-meta"><span>上下文 ' + esc(fmtContext(m.context)) + '</span>' + modelPrice(m) + '</div>' + tags + note + details +
          '<div class="model-card-actions">' + modelSwitch(m) + modelStatus(m) + checkButton(m) + copyModel(m) + '</div></article>';
      } else {
        html += '<tr class="model-main-row' + (expanded ? ' expanded' : '') + '" title="' + title + '"><td class="model-cell">' + name + note + '</td>' +
          '<td class="mono-sm">' + esc(fmtContext(m.context)) + '</td><td>' + modelPrice(m) + '</td><td>' + tags + '</td><td>' + modelStatus(m) + '</td><td>' + checkButton(m) + '</td><td>' + modelSwitch(m) + '</td><td>' + copyModel(m) + '</td></tr>';
        if (expanded) html += '<tr class="model-detail-row"><td colspan="8">' + details + '</td></tr>';
      }
    }
    return html + (grid ? '</div>' : '</tbody></table></div>');
  }

  // ------------------------------------------------------------ 渲染：对外暴露
  function ccSwitchCard() {
    const busy = !!S.ccSwitchBusy;
    return '<section class="cc-switch-import-card"><div class="cci-copy"><h3>一键导入到 CC Switch</h3>' +
      '<p>在 CC Switch 里<b>新增一条「聚合网关」供应商</b>（不会覆盖你当前正在用的供应商，也不会自动切换过去）。' +
      '重复点击只会更新这条「聚合网关」供应商的模型列表。</p></div>' +
      '<div><button class="btn primary sm" data-action="cc-switch-open-modal"' + (busy ? ' disabled' : '') + '>' +
      (busy ? '导入中…' : ICONS.bolt + '一键导入到 CC Switch') + '</button></div></section>';
  }
  function openCcSwitchModal() {
    const exposedCount = (S.data.models || []).filter((m) => m.exposed && m.enabled && m.callable !== false).length;
    openModal('<h3>导入到 CC Switch</h3>' +
      '<p class="sub">会在 CC Switch 中<b>新增一条独立的「聚合网关」供应商</b>，不会覆盖你当前使用的供应商。</p>' +
      '<div class="callout">' + ICONS.info + '<div>导入前会自动备份 CC Switch 数据库。导入后在 CC Switch 对应应用里找到「聚合网关」，点击「启用」即可切换。</div></div>' +
      '<p style="margin:12px 0 4px;font-size:12.5px;font-weight:600">选择要导入的应用（可多选）：</p>' +
      '<div class="cc-import-apps">' +
      '<label class="cc-import-app-item"><input type="checkbox" name="ccApp" value="codex" checked><span><b>Codex</b><small>Responses 协议 · 含统一模型与免费路由</small></span></label>' +
      '<label class="cc-import-app-item"><input type="checkbox" name="ccApp" value="claude" checked><span><b>Claude Code</b><small>Messages 协议 · Anthropic 地址</small></span></label>' +
      '<label class="cc-import-app-item"><input type="checkbox" name="ccApp" value="opencode" checked><span><b>OpenCode</b><small>OpenAI 兼容 · 写入模型列表</small></span></label>' +
      '<label class="cc-import-app-item"><input type="checkbox" name="ccApp" value="dsh"><span><b>DeepSeek Harness</b><small>Responses 协议 · 写入模型列表</small></span></label>' +
      '</div>' +
      '<p class="sub">将导入：统一模型 <code>' + esc((S.data.routeChain && S.data.routeChain.name) || 'omniroute') + '</code>、免费路由 <code>free</code>' +
      (exposedCount ? '，以及 <b>' + exposedCount + ' 个当前「对外可见」的模型</b>。' : '。<br><b style="color:var(--amber)">注意：你还没有勾选任何「对外可见」的模型，建议先勾选模型再导入。</b>') + '</p>' +
      '<div class="modal-actions"><button class="btn ghost" data-action="close-modal">取消</button>' +
      '<button class="btn primary" data-action="cc-switch-confirm-import"' + (exposedCount ? '' : ' disabled') + '>确认新增到 CC Switch</button></div>');
  }
  function renderExpose() {
    const tabs = [["visibility", "模型可见性"], ["order", "模型顺序"]];
    const buttons = tabs.map(([tab, label]) => {
      const active = S.exposeTab === tab;
      return '<button class="tab' + (active ? ' active' : '') + '" id="expose-' + tab + '" data-action="expose-tab" data-tab="' + tab + '" aria-pressed="' + active + '">' +
        label + (tab === 'order' && S.chainDraftDirty && !active ? '<small>未保存</small>' : '') + '</button>';
    });
    $("#viewRoot").innerHTML = '<div class="tabs expose-tabs" role="group" aria-label="对外暴露设置">' + buttons.join("") + '</div>' +
      (S.exposeTab === "order" ? chainEditor() : visibilityEditor()) + ccSwitchCard();
    for (const key of ["options", "list"]) {
      const panel = $(".chain-" + key);
      if (!panel) continue;
      panel.scrollTop = S.chainScroll[key];
      panel.addEventListener("scroll", () => { S.chainScroll[key] = panel.scrollTop; }, {passive: true});
    }
  }
  function visibilityEditor() {
    const models = S.data.models;
    const manual = S.data.exposure?.mode === "selected";
    const count = models.filter((m) => m.exposed).length;
    const filtered = models.filter((m) => matchesModel(m));
    const groups = agentGroups(filtered);
    const searching = !!searchText();
    const disabled = S.exposureBusy ? ' disabled' : '';
    let html = '<section class="settings-summary"><div><h2>对外可见 <span class="section-count">' + count + ' / ' + models.length + '</span></h2>' +
      '<p>勾选后，客户端可按模型 ID 直接调用。' + (manual ? '新模型需手动勾选。' : '新模型会自动公开，取消勾选后转为手动选择。') + '</p></div>' +
      '<div class="expose-mode"><button class="seg' + (manual ? '' : ' active') + '" data-action="expose-mode" data-mode="all" aria-pressed="' + !manual + '"' + disabled + '>全部可见</button>' +
      '<button class="seg' + (manual ? ' active' : '') + '" data-action="expose-mode" data-mode="selected" aria-pressed="' + manual + '"' + disabled + '>手动选择</button></div></section>';
    html += '<div class="filter-bar">' + modelSearch("exposeSearch") + '<span class="save-state" role="status">' + (S.exposureBusy ? '正在保存…' : '更改自动保存') + '</span>' +
      groupControls(groups) + '</div>';
    if (!groups.length) return html + '<div class="panel empty">' + (models.length ? '没有匹配的模型，请换个关键词。' : '请先在总览连接 Agent，并在模型目录中启用模型。') + '</div>';
    html += '<div class="expose-tip"><span>' + (searching ? '匹配 ' + filtered.length + ' 个模型' : '共 ' + groups.length + ' 个 Agent') + '</span>' +
      '<button class="link-btn" data-action="expose-all"' + disabled + '>' + (searching ? '全选结果' : '全选当前模型') + '</button>' +
      '<button class="link-btn" data-action="expose-none"' + disabled + '>' + (searching ? '取消选中结果' : '全部取消') + '</button></div>';
    groups.forEach((group) => {
      const on = group.models.filter((m) => m.exposed).length;
      const allOn = on === group.models.length;
      const label = searching ? (allOn ? '取消匹配项' : '勾选匹配项') : (allOn ? '全部取消' : '全部勾选');
      const action = '<button class="btn ghost sm" data-action="expose-group" data-provider="' + esc(group.key) + '" data-on="' + (allOn ? '0' : '1') + '"' + disabled + '>' + label + '</button>';
      html += agentGroup(group, (list) => '<div class="expose-rows">' + list.map((m) =>
        '<label class="expose-row' + (m.exposed ? ' on' : '') + '" title="' + esc(modelDescription(m)) + '">' +
        '<input type="checkbox" data-action="expose-toggle" data-id="' + esc(m.publicId) + '"' + (m.exposed ? ' checked' : '') + disabled + '>' +
        '<span class="expose-name"><b>' + esc(modelDisplayName(m)) + '</b><code>' + esc(m.publicId) + '</code></span>' + modelPrice(m) + '</label>'
      ).join("") + '</div>', on + " / " + group.models.length + " 可见", action);
    });
    return html;
  }
  async function updateExposure(action, el) {
    if (S.exposureBusy) return;
    const {models, exposure} = S.data;
    const current = new Set(exposure?.mode === "selected" ? exposure.models : models.filter((m) => m.exposed).map((m) => m.publicId));
    const mode = action === "expose-mode" ? el.dataset.mode : "selected";
    if (action === "expose-mode" && (exposure?.mode || "all") === mode) return;
    if (action === "expose-toggle") {
      if (el.checked) current.add(el.dataset.id); else current.delete(el.dataset.id);
    } else if (action !== "expose-mode") {
      const group = action === "expose-group";
      const on = group ? el.dataset.on === "1" : action === "expose-all";
      if (!group && !searchText()) current.clear();
      for (const m of models) {
        if ((group && m.provider !== el.dataset.provider) || !matchesModel(m)) continue;
        if (on) current.add(m.publicId); else current.delete(m.publicId);
      }
    }
    S.exposureBusy = true;
    $(".save-state").textContent = "正在保存…";
    for (const control of $$('#viewRoot [data-action^="expose-"]:not([data-action="expose-tab"])')) control.disabled = true;
    try {
      const body = mode === "all" ? {mode} : {mode, models: [...current]};
      const result = await api("/api/exposure", "POST", body);
      S.data.exposure = result.exposure;
      const selected = new Set(result.exposure.models);
      for (const m of S.data.models) m.exposed = result.exposure.mode === "all" || selected.has(m.publicId);
      if (S.data.routing) {
        const visible = directModels();
        S.data.routing.freeModels = visible.filter(isFreeModel).length;
        S.data.routing.candidates = visible.length;
      }
      renderRail();
    } catch (e) {
      toast("可见性保存失败，" + e.message, "err");
    } finally {
      S.exposureBusy = false;
      if (S.view === "expose" && S.exposeTab === "visibility") renderView();
    }
  }

  // ------------------------------------------------------------ 渲染：免费模型
  function renderFreeModels() {
    const free = allModels().filter(isFreeModel);
    const allCount = allModels().length;
    const groups = agentGroups(free.filter((m) => matchesModel(m) && (!S.modelFreeOnly || isFreeModel(m))));
    const routing = S.data.routing || {};
    const candidates = routing.freeModels ?? free.filter((m) => m.enabled && m.exposed).length;
    const auto = routing.policy?.freeRouting !== false;
    const endpoint = (gateway().baseUrl || "") + "/chat/completions";
    const showGuide = $(".free-guide")?.open;
    let html = '<section class="settings-summary"><div><h2>免费路由 <code>free</code> <span class="section-count">' + candidates + ' 个候选</span></h2>' +
      '<p>已启用且对外可见的免费模型进入候选。额度用尽时优先尝试其他模型。</p></div>' +
      '<div class="free-switch"><span>自动路由优先免费</span><button class="switch' + (auto ? ' on' : '') + '" data-action="toggle-free-routing" role="switch" aria-checked="' + auto + '" aria-label="自动路由优先免费"></button></div></section>';
    html += '<div class="filter-bar">' + modelSearch("freeSearch") + freeFilterChip("modelFreeOnly", "只看免费", free.length) + '<button class="btn ghost sm" data-action="refresh-routing">' + ICONS.refresh + '同步模型</button>' + groupControls(groups) + '</div>';
    if (!groups.length) html += '<div class="panel empty">' + (free.length ? '没有匹配的模型，请换个关键词。' : '暂无免费模型，连接 Agent 后会自动发现。') + '</div>';
    groups.forEach((group) => {
      html += agentGroup(group, (list) => list.map((m) => {
        const status = !m.enabled || !m.exposed || m.callable === false ? modelStatus(m) :
          taskHasQuota(m) ? '<span class="badge ok">候选</span>' : '<span class="badge warn">额度用尽</span>';
        return '<div class="free-row" title="' + esc(modelDescription(m)) + '"><div><b>' + esc(modelDisplayName(m)) + '</b><code>' + esc(m.publicId) + '</code></div>' + status + copyModel(m) + '</div>';
      }).join(""), group.models.length + " 个免费模型");
    });
    html += '<details class="panel free-guide"' + (showGuide ? ' open' : '') + '><summary>如何在客户端使用免费模型？</summary>' +
      '<p>模型 ID 填 <code>free</code>，将示例中的 API Key 替换为总览里的本地密钥。' +
      '<button class="link-btn" data-action="copy" data-copy="' + esc(endpoint) + '">复制请求地址</button></p>' +
      codeBlock('free-curl', 'curl ' + endpoint + ' -H "Authorization: Bearer <本地 API Key>" -H "Content-Type: application/json" -d \'{"model":"free","messages":[{"role":"user","content":"你好"}]}\'') + '</details>';
    $("#viewRoot").innerHTML = html;
  }

  // ------------------------------------------------------------ 渲染：测试台
  function connectedModelProviders(models) {
    return providers().filter((p) => p.status === "connected" && models.some((m) => m.provider === p.key));
  }
  // 测试台可测所有已连接且启用的模型（不要求先在「对外暴露」中公开）。
  function directModels() {
    return (S.data?.models || []).filter((m) => m.enabled && m.callable !== false);
  }
  function ensurePlaygroundSelection(models) {
    const pg = S.pg;
    if (!models.length) { pg.provider = pg.model = ""; pg.modelsOpen = false; return null; }
    if (pg.model === "free") {
      if (!models.some((m) => m.provider === pg.provider)) pg.provider = models[0].provider;
      return {publicId: "free", name: "免费模型自动路由", free: true};
    }
    const exposed = models.filter((m) => m.exposed);
    const pool = exposed.length ? exposed : models;
    const selected = pool.find((m) => m.publicId === pg.model) || models.find((m) => m.publicId === pg.model) ||
      pool.find((m) => m.provider === pg.provider) || models.find((m) => m.provider === pg.provider) || pool[0];
    pg.model = selected.publicId;
    pg.provider = selected.provider;
    return selected;
  }
  function modelDescription(m) {
    const parts = [modelDisplayName(m), m.publicId || m.id, m.vendor, m.description, m.note];
    if (m.context) parts.push("上下文 " + fmtContext(m.context));
    parts.push(modelCost(m));
    const caps = [];
    if (m.images) caps.push("视觉");
    if (m.reasoning) caps.push("推理");
    if (m.tools) caps.push("工具调用");
    if (caps.length) parts.push("能力 " + caps.join(" / "));
    return [...new Set(parts.filter(Boolean))].join(" · ");
  }
  function modelOption(m, pg) {
    const selected = pg.model === m.publicId;
    return '<button type="button" class="picker-option' + (selected ? ' selected' : '') + '" data-action="pg-select" data-model-id="' + esc(m.publicId) + '" aria-pressed="' + selected + '" title="' + esc(modelDescription(m)) + '">' +
      '<span><b>' + esc(modelDisplayName(m)) + '</b><small>' + esc(m.id) + '</small></span>' + modelPrice(m) + '</button>';
  }
  function renderPlayground() {
    const models = directModels();
    const pg = S.pg;
    const hasFree = models.some(isFreeModel);
    const selected = ensurePlaygroundSelection(models);
    const agents = connectedModelProviders(models);
    const currentAgent = agents.find((p) => p.key === pg.provider) || null;
    let html = '<div class="playground">';
    html += '<div class="panel panel-pad playground-input"><div class="playground-heading"><h2>测试模型</h2></div><div class="form-row"><label>选择 Agent</label><div class="model-picker agent-picker' + (pg.menuOpen ? " open" : "") + '"><button type="button" class="model-picker-trigger" data-action="pg-toggle" aria-expanded="' + (pg.menuOpen ? "true" : "false") + '"><span>' + (currentAgent ? '<span class="picker-selected-name"><b>' + esc(currentAgent.name) + '</b></span><small>' + esc(currentAgent.integrationLabel || "已连接") + ' · ' + models.filter((m) => m.provider === currentAgent.key).length + ' 个模型</small>' : '<span class="picker-placeholder">暂无可用 Agent</span>') + '</span><i>⌄</i></button>';
    if (pg.menuOpen) {
      html += '<div class="model-picker-menu agent-picker-menu">';
      if (!agents.length) html += '<div class="picker-empty">暂无已连接且提供模型的 Agent</div>';
      agents.forEach((p) => {
        const list = models.filter((m) => m.provider === p.key);
        html += '<button type="button" class="picker-option agent-option' + (pg.provider === p.key ? " selected" : "") + '" data-action="pg-agent" data-provider="' + esc(p.key) + '"><span><b>' + esc(p.name) + '</b><small>' + esc(p.regionLabel || "") + '</small></span><em class="agent-count">' + list.length + '</em></button>';
      });
      html += "</div>";
    }
    html += "</div></div>";
    const freeOn = ((S.data && S.data.routing && S.data.routing.policy) || {}).freeRouting !== false;
    html += '<div class="form-row"><div class="free-quick"><span>自动路由优先免费</span><button type="button" class="switch' + (freeOn ? " on" : "") + '" data-action="pg-toggle-free" role="switch" aria-checked="' + freeOn + '" aria-label="自动路由优先免费"></button><b class="free-state">' + (freeOn ? "已开启" : "已关闭") + '</b><button type="button" class="btn soft sm' + (pg.model === "free" ? " active" : "") + '" data-action="pg-free"' + (hasFree ? '' : ' disabled title="暂无对外可见的免费模型"') + '>使用免费模型</button></div>';
    html += '<label>选择模型</label><div class="model-picker model-picker-second"><button type="button" class="model-picker-trigger" data-action="pg-toggle-model" aria-expanded="' + (pg.modelsOpen ? "true" : "false") + '" title="' + esc(selected ? modelDescription(selected) : "") + '"><span>' + (selected ? '<span class="picker-selected-name"><b>' + esc(modelDisplayName(selected)) + '</b>' + modelPrice(selected) + '</span><small>' + esc(selected.publicId) + '</small>' : '<span class="picker-placeholder">请先选择 Agent</span>') + '</span><i>⌄</i></button><div class="model-picker-hint">' + (pg.model === "free" ? '使用 free 自动选择免费模型，点击上方模型可改回手动选择' : (currentAgent ? '显示 ' + esc(currentAgent.name) + ' 的全部已启用模型（未公开的也能直接测试）' : '请先连接 Agent')) + '</div></div></div>';
    if (pg.modelsOpen && currentAgent) {
      const matches = models.filter((m) => m.provider === currentAgent.key && matchesModel(m) && (!S.pgFreeOnly || isFreeModel(m)));
      const pgFreeCount = models.filter((m) => m.provider === currentAgent.key && isFreeModel(m)).length;
      html += '<div class="pg-filter-row">' + modelSearch("pgSearch", "playground", "搜索模型名称或 ID") + freeFilterChip("pgFreeOnly", "只看免费", pgFreeCount) + '</div><div class="model-selection-panel">' +
        (matches.length ? matches.map((m) => modelOption(m, pg)).join("") : '<div class="picker-empty">没有匹配的模型</div>') + '</div>';
    }
    html += '<div class="form-row prompt-row"><label>测试内容</label><textarea class="input" id="pgPrompt" placeholder="输入一条消息，例如：用三句话介绍你自己">' + esc(pg.prompt) + "</textarea>" +
      '<div class="prompt-chips"><button class="prompt-chip" data-action="pg-chip" data-text="请只回复：连接成功">请只回复：连接成功</button>' +
      '<button class="prompt-chip" data-action="pg-chip" data-text="用一句话解释什么是 API 网关">解释 API 网关</button>' +
      '<button class="prompt-chip" data-action="pg-chip" data-text="写一个 Python 函数，判断字符串是否为回文">写个 Python 函数</button></div></div>';
    const selectedProvider = providerByKey(pg.provider) || {};
    const sharedSession = pg.model !== "free" && selectedProvider.family === "workbuddy";
    html += '<div class="playground-submit"><button class="btn primary' + (pg.busy ? " busy" : "") + '" data-action="pg-run"' + (pg.busy || !models.length || (pg.model === "free" && !hasFree) ? " disabled" : "") + ">" + (pg.busy ? "请求中…" : ICONS.play + (sharedSession ? "发送测试（共享桌面会话）" : "发送测试")) + "</button><span>" + (sharedSession ? "将复用当前 WorkBuddy 桌面登录，不会新建登录会话" : "发送后会通过本地网关调用上游模型") + "</span></div>";
    html += '<p class="pc-note muted playground-note">测试会真实调用上游模型，可能消耗少量积分或余额。</p></div>';

    html += '<div class="panel panel-pad playground-output"><div class="playground-heading"><h2>模型回复</h2></div><div class="answer">';
    if (pg.busy) {
      html += '<div class="empty">' + ICONS.bolt + "<b>正在等待模型回复…</b>首次响应可能需要几秒钟。</div>";
    } else if (pg.error) {
      html += '<div class="pc-error">' + esc(pg.error) + "</div>";
    } else if (pg.result) {
      const r = pg.result;
      html += '<div class="meta-line"><span class="badge ok">' + esc(r.model) + '</span><span class="badge off">' + esc(r.duration) + "s</span>" +
        (r.usage && r.usage.total_tokens ? '<span class="badge off">' + esc(r.usage.total_tokens) + " tokens</span>" : "") +
        (r.finish_reason ? '<span class="badge off">' + esc(r.finish_reason) + "</span>" : "") +
        (r.requested && r.requested !== r.model ? '<span class="badge warn">请求 ' + esc(r.requested) + " · 实际 " + esc(r.model) + "</span>" : "") + "</div>";
      if (r.reasoning) html += '<details class="thinking-box"><summary>查看思考过程</summary>' + esc(r.reasoning) + "</details>";
      html += '<div class="answer-text">' + esc(r.content || "（模型没有返回文本）") + "</div>";
    } else {
      html += '<div class="empty">' + ICONS.bolt + "<b>回复会显示在这里</b>选择左侧模型，输入内容后点击「发送测试」。</div>";
    }
    html += "</div></div></div>";
    $("#viewRoot").innerHTML = html;
  }

  // ------------------------------------------------------------ 渲染：接入指南
  function copyLine(value, label) {
    return '<div class="copy-line"><code>' + esc(value) + '</code><button data-action="copy" data-copy="' + esc(value) + '">' + (label || "复制") + "</button></div>";
  }
  function codeBlock(id, code) {
    return '<pre class="code-block"><button class="copy-code" data-action="copy-code" data-target="' + id + '">复制</button><code id="' + id + '">' + esc(code) + "</code></pre>";
  }
  function guideSnippets() {
    const g = gateway();
    const base = g.baseUrl || "http://127.0.0.1:18792/v1";
    const root = g.rootUrl || "http://127.0.0.1:18792";
    const key = g.apiKey || "<你的本地 API Key>";
    const model = S.guideModel || "<对外可见的模型 ID>";
    return {
      openaiPy: `from openai import OpenAI\n\nclient = OpenAI(\n    base_url="${base}",\n    api_key="${key}",\n)\n\nresp = client.chat.completions.create(\n    model="${model}",\n    messages=[{"role": "user", "content": "你好，介绍一下你自己"}],\n)\nprint(resp.choices[0].message.content)`,
      openaiNode: `import OpenAI from "openai";\n\nconst client = new OpenAI({\n  baseURL: "${base}",\n  apiKey: "${key}",\n});\n\nconst resp = await client.chat.completions.create({\n  model: "${model}",\n  messages: [{ role: "user", content: "你好" }],\n});\nconsole.log(resp.choices[0].message.content);`,
      curl: `curl ${base}/chat/completions \\\n  -H "Authorization: Bearer ${key}" \\\n  -H "Content-Type: application/json" \\\n  -d '{\n    "model": "${model}",\n    "messages": [{"role": "user", "content": "你好"}],\n    "stream": false\n  }'`,
      curlModels: `curl ${base}/models -H "Authorization: Bearer ${key}"`,
      claude: `# macOS / Linux\nexport ANTHROPIC_BASE_URL="${root}"\nexport ANTHROPIC_AUTH_TOKEN="${key}"\nexport ANTHROPIC_MODEL="${model}"\nclaude\n\n# Windows PowerShell\n$env:ANTHROPIC_BASE_URL="${root}"\n$env:ANTHROPIC_AUTH_TOKEN="${key}"\n$env:ANTHROPIC_MODEL="${model}"\nclaude`,
      codexToml: `model = "${model}"\nmodel_provider = "agent_bridge"\nweb_search = "disabled"\n\n[model_providers.agent_bridge]\nname = "聚合网关"\nbase_url = "${base}"\nwire_api = "responses"\nenv_key = "AGENT_BRIDGE_API_KEY"`,
    };
  }
  function renderGuide() {
    const g = gateway();
    const base = g.baseUrl || "http://127.0.0.1:18792/v1";
    const key = g.apiKey || "";
    // 接入指南给外部客户端用，只列真正对外可见的模型。
    const models = (S.data?.models || []).filter((m) => m.exposed && m.enabled && m.callable !== false);
    if (!models.some((m) => m.publicId === S.guideModel)) S.guideModel = models[0]?.publicId || "";
    const sn = guideSnippets();
    const tabs = [["openai", "OpenAI 兼容"], ["codex", "Codex"], ["claude", "Claude Code"], ["cherry", "Cherry Studio"], ["curl", "cURL"]];
    let html = '<div class="tabs">' + tabs.map(([id, label]) => '<button class="tab' + (S.guideTab === id ? " active" : "") + '" data-action="guide-tab" data-tab="' + id + '">' + label + "</button>").join("") + "</div>";

    html += '<div class="panel panel-pad" style="margin-bottom:16px"><div class="kv">' +
      "<dt>API 地址</dt><dd>" + copyLine(base) + "</dd>" +
      "<dt>本地 API Key</dt><dd>" + copyLine(key) + "</dd>" +
      "<dt>Anthropic 地址</dt><dd>" + copyLine(g.rootUrl || "") + " <span class='mono-sm'>（Claude Code 使用，自动追加 /v1/messages）</span></dd>" +
      '<dt><label for="guideModelSel">接入模型</label></dt><dd>' + searchOptions(models) + '<select class="input" id="guideModelSel">' +
      (modelOptions(models, S.guideModel, (m) => modelDisplayName(m) + " — " + m.publicId) || '<option value="">请在「对外暴露」中勾选模型</option>') + '</select></dd>' +
      (S.guideModel ? '<dt>完整模型 ID</dt><dd>' + copyLine(S.guideModel) + '</dd>' : '') + '</div></div>';

    if (S.guideTab === "openai") {
      html += '<div class="guide-grid"><div><h3 class="block-title">Python（openai SDK）</h3>' + codeBlock("code-py", sn.openaiPy) +
        '<h3 class="block-title" style="margin-top:16px">Node.js</h3>' + codeBlock("code-node", sn.openaiNode) + "</div>" +
        '<div><h3 class="block-title">说明</h3><ol class="steps">' +
        "<li><b>兼容 OpenAI Chat Completions</b>：支持流式、非流式、函数工具调用与视觉输入（取决于所选模型）。</li>" +
        "<li><b>模型 ID 带产品前缀</b>：如 <code>deepseek/deepseek-flash</code>、<code>trae-cn/seed_m8</code>；若某个模型 ID 在所有产品中唯一，也可以只写裸 ID。</li>" +
        "<li><b>额度与套餐</b>直接使用各产品账号自身的积分/余额，聚合网关 不转售也不代充。</li>" +
        "<li><b>本地安全</b>：网关只监听 127.0.0.1，外部机器无法访问；请勿把 API Key 发到公网。</li></ol>" +
        '<div class="note">上游只提供 /responses 时，在「总览 → 添加服务」选择 Responses。在「模型目录」测试通过后，到「对外暴露」勾选模型。其他软件选择 OpenAI 兼容，复制上方的 API 地址、本地 API Key 和完整模型 ID 即可。</div></div></div>';
    } else if (S.guideTab === "codex") {
      const codex = (S.data && S.data.codex) || {};
      html += '<div class="guide-grid"><div><h3 class="block-title">写入 Codex 配置</h3><div class="panel panel-pad" style="box-shadow:none;margin-bottom:14px">' +
        '<div class="form-actions"><button class="btn primary" data-action="codex-apply"' + (models.length ? "" : " disabled") + ">备份并配置 Codex</button>" +
        '<button class="btn ghost" data-action="codex-restore">还原原配置</button>' +
        (codex.applied ? '<span class="badge ok">当前已应用</span>' : "") + "</div>" +
        '<p class="pc-note muted" style="margin-top:10px">配置文件：<code>' + esc(codex.configPath || "") + "</code>。配置前会自动备份；完成后请完全退出并重新打开 Codex，新建对话。</p></div>" +
        "<h3 class=\"block-title\">等效配置（config.toml）</h3>" + codeBlock("code-codex", sn.codexToml) + "</div>" +
        '<div><h3 class="block-title">说明</h3><ol class="steps">' +
        "<li>点击「备份并配置 Codex」后，本程序会写入 <code>~/.codex/config.toml</code>，并把本地 API Key 写入用户环境变量 <code>AGENT_BRIDGE_API_KEY</code>。</li>" +
        "<li>网关实现了 Responses API 的文本、图片 URL、函数与自定义工具转换；内置网络搜索等 Codex 服务端工具不支持，配置时会写入 web_search = \"disabled\"，若客户端仍发送此类工具网关也会自动忽略。</li>" +
        "<li>Trae 模型不支持结构化工具调用，不建议在 Codex 里选择 Trae 模型；优先使用 WorkBuddy 或 DeepSeek。</li>" +
        "<li>需要撤销时点击「还原原配置」，会恢复原始 config.toml 与环境变量。</li></ol></div></div>";
    } else if (S.guideTab === "claude") {
      html += '<div class="guide-grid"><div><h3 class="block-title">环境变量</h3>' + codeBlock("code-claude", sn.claude) + "</div>" +
        '<div><h3 class="block-title">说明</h3><ol class="steps">' +
        "<li>本地网关实现了 Anthropic Messages 接口：<code>POST /v1/messages</code>，同时支持流式与非流式。</li>" +
        "<li>Claude Code 会把模型名原样传给网关，请把 <code>ANTHROPIC_MODEL</code> 设为模型目录中的完整 ID。</li>" +
        "<li>工具调用会被转换成 OpenAI 函数调用；Trae 模型不支持工具，不适合 Claude Code。</li>" +
        "<li>如果客户端要求 <code>ANTHROPIC_API_KEY</code>，填同一个本地 Key 即可。</li></ol></div></div>";
    } else if (S.guideTab === "cherry") {
      html += '<div class="guide-grid"><div><h3 class="block-title">Cherry Studio / Chatbox 等桌面客户端</h3><ol class="steps">' +
        "<li>打开「设置 → 模型服务 → 添加提供商」，提供商类型选择 <b>OpenAI</b>（或 OpenAI 兼容）。</li>" +
        "<li>API 地址填 <b>" + esc(base) + "</b>，API 密钥填上面的本地 Key。</li>" +
        "<li>点击「管理 / 添加模型」，把模型目录里的完整 ID（如 <code>" + esc(S.guideModel || "对外可见的模型 ID") + "</code>）添加进去。</li>" +
        "<li>回到对话窗口选择该模型即可使用；额度直接来自对应 Agent 产品账号。</li></ol>" +
        '<div class="note">对于只允许填「服务地址（不带 /v1）」的客户端，填 <code>' + esc(g.rootUrl || "") + "</code> 即可。</div></div>" +
        '<div><h3 class="block-title">模型 ID 列表</h3><div class="panel"><table class="data"><tbody>' +
        (models.length ? models.slice(0, 12).map((m) => '<tr><td class="model-cell"><b>' + esc(modelDisplayName(m)) + "</b><code>" + esc(m.publicId) + '</code></td><td class="actions-cell"><button class="btn icon ghost" data-action="copy" data-copy="' + esc(m.publicId) + '">' + ICONS.copy + "</button></td></tr>").join("") : '<tr><td><div class="empty">暂无模型</div></td></tr>') +
        "</tbody></table></div></div></div>";
    } else {
      html += '<div class="guide-grid"><div><h3 class="block-title">Chat Completions</h3>' + codeBlock("code-curl", sn.curl) +
        '<h3 class="block-title" style="margin-top:16px">模型列表</h3>' + codeBlock("code-curl-models", sn.curlModels) + "</div>" +
        '<div><h3 class="block-title">其他端点</h3><div class="info-card">' +
        '<div class="info-row"><span>POST /v1/chat/completions</span><b>OpenAI 兼容对话</b></div>' +
        '<div class="info-row"><span>POST /v1/responses</span><b>Codex Responses</b></div>' +
        '<div class="info-row"><span>POST /v1/messages</span><b>Anthropic Messages</b></div>' +
        '<div class="info-row"><span>GET /v1/models</span><b>模型列表</b></div>' +
        '<div class="info-row"><span>GET /v1/models/{id}</span><b>单个模型信息</b></div>' +
        '<div class="info-row"><span>GET /health</span><b>健康检查（免鉴权）</b></div></div>' +
        '<div class="note" style="margin-top:12px">鉴权支持 <code>Authorization: Bearer &lt;key&gt;</code> 或 <code>x-api-key: &lt;key&gt;</code>。流式请求请设置 <code>"stream": true</code>。</div></div></div>';
    }
    $("#viewRoot").innerHTML = html;
  }

  // ------------------------------------------------------------ 渲染：日志
  function fmtCompactNum(n) {
    const v = Number(n);
    if (!Number.isFinite(v) || v <= 0) return "0";
    if (v >= 1000000) return (v / 1000000).toFixed(v >= 10000000 ? 0 : 2).replace(/\.?0+$/, "") + "M";
    if (v >= 1000) return (v / 1000).toFixed(v >= 100000 ? 1 : 1).replace(/\.0$/, "") + "K";
    return String(Math.round(v));
  }
  function fmtSeconds(n) {
    if (n == null || n === "" || !Number.isFinite(Number(n))) return "—";
    const v = Number(n);
    return v >= 60 ? Math.floor(v / 60) + "m " + (v % 60).toFixed(1).padStart(4, "0") + "s" : v.toFixed(2) + "s";
  }
  function logCell(col, log) {
    const input = Number(log.prompt_tokens || 0) || 0;
    const output = Number(log.completion_tokens || 0) || 0;
    const hit = Number(log.cached_tokens || 0) || 0;
    const cacheWrite = Number(log.cache_write_tokens || 0) || 0;
    const reasoningTokens = Number(log.reasoning_tokens || 0) || 0;
    const totalInput = input > 0 ? input : hit + cacheWrite;
    switch (col.id) {
      case "app": {
        const app = log.app || "API 客户端";
        const prov = log.provider_name || log.provider || "—";
        return '<div class="log-app-stack"><span class="log-app" title="' + esc(app) + '">' + esc(app) + '</span><span class="log-provider" title="' + esc(prov) + '">' + esc(prov) + "</span></div>";
      }
      case "model": {
        const display = log.model_name || log.model || "—";
        const full = log.routed_model || log.model || "";
        const raw = String(log.billing || "");
        let costHtml = '<span class="log-cost-val dim">—</span>';
        if (raw === "免费" || /^不计费/.test(raw)) costHtml = '<span class="log-cost-val free">免费</span>';
        else if (raw && raw !== "—") costHtml = '<span class="log-cost-val" title="' + esc(raw) + '">' + esc(raw.length > 12 ? raw.slice(0, 12) : raw) + "</span>";
        return '<div class="log-model-stack"><div class="log-model" title="' + esc(full) + '"><b>' + esc(display) + "</b>" + (full && full !== display ? "<code>" + esc(full) + "</code>" : "") + '</div><div class="log-model-cost">' + costHtml + "</div></div>";
      }
      case "reasoning": return log.reasoning_effort && log.reasoning_effort !== "—"
        ? '<span class="log-effort">' + esc(log.reasoning_effort) + "</span>" : '<span class="log-dim">—</span>';
      case "tokens": {
        const row1 = '<div class="log-tok-row"><span class="tok-in"><i>↓</i> <b>' + fmtCompactNum(totalInput) + '</b></span><span class="tok-out"><i>↑</i> <b>' + fmtCompactNum(output) + '</b></span></div>';
        const extras = [];
        if (hit) extras.push('<span class="tok-cache">缓存 ' + fmtCompactNum(hit) + '</span>');
        if (cacheWrite) extras.push('写 ' + fmtCompactNum(cacheWrite));
        if (reasoningTokens) extras.push('思考 ' + fmtCompactNum(reasoningTokens));
        const row2 = extras.length ? '<div class="log-tok-cache" title="缓存命中与额外 tokens">' + extras.join('<span class="tok-sep">·</span>') + '</div>' : '';
        return '<div class="log-tok">' + row1 + row2 + '</div>';
      }
      case "cost": {
        const raw = String(log.billing || "");
        if (!raw || raw === "—") return '<span class="log-cost-val dim">—</span>';
        if (raw === "免费" || /^不计费/.test(raw)) return '<span class="log-cost-val free">免费</span>';
        return '<div class="log-cost-stack" title="' + esc(raw) + '"><span class="log-cost-val">' + esc(raw.length > 10 ? raw.slice(0, 10) : raw) + '</span></div>';
      }
      case "latency": {
        const first = log.first_latency != null ? fmtSeconds(log.first_latency) : "—";
        const total = fmtSeconds(log.duration);
        const hasTps = Number(log.tps) > 0;
        const tps = hasTps ? esc(Number(log.tps).toFixed(1)) + ' <small>tok/s</small>' : '—';
        const barCls = (log.status !== "ok" || Number(log.first_latency) >= 10) ? "warn" : "ok";
        return '<div class="log-lat"><i class="log-lat-bar ' + barCls + '"></i><div class="log-lat-lines">' +
          '<div class="lat-line"><span>首字</span><b>' + esc(first) + '</b></div>' +
          '<div class="lat-line"><span>总耗时</span><b>' + esc(total) + '</b></div>' +
          '<div class="lat-line"><span>输出</span><b class="tps">' + tps + '</b></div>' +
          '</div></div>';
      }
      case "status": {
        const code = log.status_code || (log.status === "ok" ? 200 : "—");
        const cls = log.status === "ok" ? "ok" : "err";
        return '<span class="log-status ' + cls + '">' + esc(code) + "</span>";
      }
      case "time": {
        const text = String(log.time || "");
        const parts = text.split(" ");
        return '<div class="log-time-stack"><b>' + esc(parts[1] || text || "—") + '</b><span>' + esc(parts[0] || "") + '</span></div>';
      }
      case "provider": return '<span class="log-provider" title="' + esc(log.provider_name || log.provider || "") + '">' + esc(log.provider_name || log.provider || "—") + "</span>";
      case "cost": {
        const raw = String(log.billing || "");
        if (!raw || raw === "—") return '<span class="log-cost-val dim">—</span>';
        if (raw === "免费" || /^不计费/.test(raw)) return '<span class="log-cost-val free">免费</span>';
        return '<span class="log-cost-val" title="' + esc(raw) + '">' + esc(raw.length > 12 ? raw.slice(0, 12) : raw) + "</span>";
      }
      case "endpoint": return '<div class="log-ep-stack"><b>' + esc(String(log.endpoint || "").replace(/^\/v1\//, "")) + '</b><span>' + (log.stream ? "流式" : "非流式") + "</span></div>";
      case "error": return '<div class="log-err" title="' + esc(log.error || "") + '">' + esc(log.error || "") + "</div>";
      default: return "—";
    }
  }
  function renderLogs() {
    const logs = (S.data && S.data.logs) || [];
    const cols = LOG_COLUMNS.filter((c) => S.logCols.includes(c.id));
    let html = '<div class="filter-bar"><div class="chip-row"><span class="badge off">共 ' + logs.length + " 条记录</span></div>" +
      '<span style="flex:1"></span><button class="btn ghost sm" data-action="logs-columns" aria-expanded="' + S.logColsOpen + '">自定义列 (' + cols.length + '/' + LOG_COLUMNS.length + ')</button>' +
      '<button class="btn ghost sm" data-action="logs-refresh">' + ICONS.refresh + "刷新</button>" +
      '<button class="btn danger sm" data-action="logs-clear">' + ICONS.trash + "清空</button></div>";
    if (S.logColsOpen) {
      html += '<div class="log-columns-panel"><div class="log-columns-head"><b>选择要显示的列</b>' +
        '<button class="link-btn" data-action="logs-columns-all">全选</button>' +
        '<button class="link-btn" data-action="logs-columns-reset">恢复默认</button></div><div class="log-columns-grid">' +
        LOG_COLUMNS.map((c) => '<label class="log-col-item"><input type="checkbox" data-action="log-col-toggle" data-col="' + c.id + '"' + (S.logCols.includes(c.id) ? " checked" : "") + '><span>' + c.label + "</span></label>").join("") +
        "</div></div>";
    }
    html += '<div class="panel logs-panel"><div class="logs-scroll"><table class="data logs-table compact-stack-table" style="table-layout:fixed;min-width:0;width:100%"><thead><tr>' +
      cols.map((c) => '<th style="width:' + c.width + '"><span class="log-th"><i>' + c.icon + '</i>' + c.label + '</span></th>').join("") + "</tr></thead><tbody>";
    if (!logs.length) {
      html += '<tr><td colspan="' + Math.max(1, cols.length) + '"><div class="empty">' + ICONS.bolt + "<b>还没有请求记录</b>在测试台发一条消息，或让其他应用调用本地网关后这里会出现日志。</div></td></tr>";
    }
    logs.forEach((log) => {
      html += "<tr>" + cols.map((c) => "<td>" + logCell(c, log) + "</td>").join("") + "</tr>";
    });
    html += "</tbody></table></div></div>";
    $("#viewRoot").innerHTML = html;
  }

  function renderCheckin() {
    const state = readCheckinState();
    const entries = CHECKIN_TARGETS.map((target) => {
      const provider = providerByKey(target.key);
      const meta = provider && provider.meta || {};
      const scan = meta.scan || {};
      return Object.assign({}, target, {
        provider,
        installed: !!(scan.found || meta.appPath),
      });
    }).concat(readCustomCheckins().map((target) => Object.assign({}, target, {key: target.id, installed: false})));
    const doneCount = entries.filter((entry) => state.confirmed[entry.key]).length;
    const installedCount = entries.filter((entry) => entry.provider && entry.installed).length;
    let html = '<section class="checkin-hero"><div class="checkin-hero-copy"><p class="eyebrow">每天的 Agent 签到</p>' +
      '<h2>入口集中，结果由官方确认。</h2><p>批量启动已发现的桌面客户端；你仍需在各自官方界面完成签到。</p></div>' +
      '<div class="checkin-hero-actions"><div class="checkin-count"><b>' + doneCount + '<small> / ' + entries.length + '</small></b><span>今日手动确认</span></div>' +
      '<button class="btn primary" data-action="checkin-launch-all"' + (installedCount && !S.checkin.busy ? "" : " disabled") + '>' +
      (S.checkin.busy ? "正在启动…" : ICONS.launch + "打开已发现客户端（" + installedCount + "）") + '</button>' +
      '<button class="btn soft" data-action="checkin-scan"' + (S.checkin.busy ? " disabled" : "") + '>重新扫描</button></div></section>' +
      '<div class="checkin-boundary"><b>先说明边界</b><span>这里不会读取签到接口，也不会代替你领取积分。WorkBuddy 官方说明要求在桌面端签到，并禁止用脚本或接口领取奖励；“今日已确认”仅代表你手动确认。</span></div>';
    if (S.checkin.message) {
      html += '<div class="checkin-feedback' + (S.checkin.error ? " error" : "") + '" role="status">' + esc(S.checkin.message) + '</div>';
    }
    html += '<section class="checkin-section"><div class="checkin-section-head"><div><h2>今天要处理</h2><p>客户端发现状态不等于签到成功；请按每个平台的入口提示操作。</p></div><span>' + doneCount + ' / ' + entries.length + ' 已确认</span></div>' +
      '<div class="checkin-list">';
    entries.forEach((entry) => {
      const provider = entry.provider;
      const accountConnected = !!(provider && provider.status === "connected");
      const statusText = entry.custom ? "自定义入口" : accountConnected ? "模型账号已接入" : entry.installed ? "客户端已发现" : "未检测到客户端";
      const statusClass = entry.custom ? "custom" : accountConnected ? "connected" : entry.installed ? "detected" : "missing";
      const done = !!state.confirmed[entry.key];
      const iconProvider = provider || {name: entry.name || entry.label, glyph: initial(entry.name || entry.label), family: "custom"};
      let openAction = "";
      if (entry.custom) {
        openAction = '<a class="btn ghost sm" href="' + esc(entry.url) + '" target="_blank" rel="noopener noreferrer">打开入口</a>';
      } else if (entry.installed) {
        openAction = '<button class="btn ghost sm" data-action="checkin-launch" data-key="' + esc(entry.key) + '"' +
          ((S.checkin.busy || S.checkin.launchingKey === entry.key) ? " disabled" : "") + '>' +
          (S.checkin.launchingKey === entry.key ? "正在启动…" : "打开客户端") + '</button>';
      } else {
        openAction = '<a class="btn ghost sm" href="' + esc(entry.officialUrl) + '" target="_blank" rel="noopener noreferrer">访问官网</a>';
      }
      html += '<article class="checkin-row"><div class="checkin-product">' + glyph(iconProvider) + '<div><b>' + esc(entry.label || entry.name) + '</b><small>' + esc(entry.custom ? "自定义网页入口" : (provider && provider.regionLabel || "官方客户端")) + '</small></div></div>' +
        '<div class="checkin-instructions"><p>' + esc(entry.path || "在官方页面完成签到") + '</p>' +
        (entry.referenceUrl ? '<a href="' + esc(entry.referenceUrl) + '" target="_blank" rel="noopener noreferrer">' + esc(entry.referenceLabel || "查看公开说明") + '</a>' : "") + '</div>' +
        '<div class="checkin-state"><span class="checkin-status ' + statusClass + '">' + esc(statusText) + '</span>' +
        (accountConnected && provider.account && provider.account.name ? '<small>' + esc(provider.account.name) + '</small>' : "") + '</div>' +
        '<div class="checkin-actions">' + openAction +
        '<button class="btn ' + (done ? "soft" : "primary") + ' sm" data-action="checkin-confirm" data-key="' + esc(entry.key) + '" aria-pressed="' + (done ? "true" : "false") + '">' +
        (done ? "撤销确认" : "我已在官方页面完成") + '</button>' +
        (entry.custom ? '<button class="checkin-remove" data-action="checkin-remove-custom" data-key="' + esc(entry.key) + '" aria-label="删除 ' + esc(entry.name) + '">删除</button>' : "") +
        '</div></article>';
    });
    html += '</div></section><section class="checkin-custom"><div class="checkin-section-head"><div><h2>添加其它 Agent</h2><p>可保存你信任的官方 HTTPS 签到入口；它只会在浏览器中打开，不会自动提交。</p></div></div>' +
      '<div class="checkin-custom-form"><label>平台名称<input id="checkinCustomName" maxlength="48" placeholder="例如：某 Agent"></label>' +
      '<label>官方 HTTPS 入口<input id="checkinCustomUrl" type="url" inputmode="url" placeholder="https://example.com/account"></label>' +
      '<label>签到路径（可选）<input id="checkinCustomPath" maxlength="160" placeholder="头像菜单 → 每日签到"></label>' +
      '<button class="btn primary" data-action="checkin-add-custom">添加入口</button></div>' +
      '<p class="checkin-local-note">自定义名称、链接和今日确认状态仅保存在这个浏览器的本地存储中，不会上传到网关。</p></section>';
    $("#viewRoot").innerHTML = html;
  }

  function taskStatus(status) {
    const labels = {queued: "排队中", running: "执行中", completed: "已完成", error: "失败", skipped: "已跳过"};
    return labels[status] || "等待中";
  }
  function taskHasQuota(model) {
    const remaining = model && model.remaining;
    if (remaining == null || remaining === "") return true;
    const amount = Number(remaining);
    if (!Number.isFinite(amount)) return true;
    return amount > 0;
  }
  function taskModelLabel(model) {
    const provider = providerByKey(model.provider);
    const amount = model.remaining == null || model.remaining === "" ? NaN : Number(model.remaining);
    const balance = Number.isFinite(amount) && provider && provider.plan
      ? " · 余 " + fmtNum(amount) + " " + unitText(provider.plan) : "";
    return (model.providerName || model.provider || "Agent") + " / " + modelDisplayName(model) + " · " + modelCost(model) + balance;
  }
  function searchOptions(models) {
    if (models.length <= 12 && !searchText()) return "";
    const matches = models.filter((m) => matchesModel(m)).length;
    const hint = searchText() ? (matches ? "匹配 " + matches + " 个，请在下方选择" : "没有匹配项，保留当前选择") : "";
    return '<div class="select-search">' + modelSearch("optionSearch") + '<small role="status">' + hint + '</small></div>';
  }
  function modelOptions(models, selected, label) {
    const filtered = models.filter((m) => matchesModel(m));
    const active = models.find((m) => m.publicId === selected);
    const option = (m, prefix = "") => '<option value="' + esc(m.publicId) + '"' + (selected === m.publicId ? ' selected' : '') + '>' + prefix + esc(label(m)) + '</option>';
    const keep = active && !filtered.includes(active) ? option(active, "当前 · ") : "";
    return keep + connectedModelProviders(filtered).map((p) => '<optgroup label="' + esc(p.name) + '">' +
      filtered.filter((m) => m.provider === p.key).map((m) => option(m)).join("") + '</optgroup>').join('');
  }
  function taskModelOptions(selected) {
    return modelOptions(S.data.models, selected, taskModelLabel) || '<option value="">暂无已连接模型</option>';
  }
  function statusPill(status) {
    return '<span class="task-status ' + esc(status || "queued") + '">' + esc(taskStatus(status)) + '</span>';
  }
  function taskHistoryRow(task) {
    const active = task.id === S.taskHub.focusedId;
    return '<button type="button" class="task-history-row' + (active ? " active" : "") + '" data-action="task-select" data-id="' + esc(task.id) + '">' +
      '<span class="task-history-mark ' + esc(task.status) + '"></span><span class="task-history-copy"><b>' + esc(task.promptPreview || "未命名任务") + '</b><small>' +
      esc(timeAgo(task.createdAt)) + ' · ' + esc(task.stepCount) + ' 步</small></span>' + statusPill(task.status) + '</button>';
  }
  function taskStepView(step, index) {
    const state = step.status || "queued";
    const showOutput = state === "completed" && step.output;
    return '<article class="task-stage ' + esc(state) + '"><div class="task-stage-track"><span class="task-stage-dot">' + (state === "completed" ? ICONS.check : String(index + 1)) + '</span>' +
      (index < (S.taskHub.detail && S.taskHub.detail.steps || []).length - 1 ? '<i></i>' : "") + '</div><div class="task-stage-body"><header><div><h3>' + esc(step.role) + '</h3><p>' + esc(step.providerName) + ' / ' + esc(step.modelName) + '</p></div>' + statusPill(state) + '</header>' +
      (showOutput ? '<details class="task-output"><summary>查看模型结果</summary><pre>' + esc(step.output) + '</pre></details>' : "") +
      (step.error ? '<p class="task-stage-error">' + esc(step.error) + '</p>' : "") + '</div></article>';
  }
  function renderTaskHub() {
    const hub = S.taskHub;
    const models = (S.data && S.data.models) || [];
    const freeModels = models.filter((model) => model.free && taskHasQuota(model));
    const validModel = (value) => models.some((model) => model.publicId === value);
    if (!validModel(hub.model)) hub.model = (freeModels[0] || models[0] || {}).publicId || "";
    hub.roles.forEach((entry, index) => {
      if (!validModel(entry.model)) entry.model = (models[index % Math.max(1, models.length)] || {}).publicId || "";
    });
    const detail = hub.detail;
    const activeCount = hub.items.filter((task) => task.status === "queued" || task.status === "running").length;
    let html = '<section class="task-banner"><div><p class="task-banner-kicker">把任务交给现有账号</p><h2>一次提交，让多个模型接力。</h2><p>选明确免费的模型串起规划、执行与复核，或按角色指定已连接账号。</p></div><div class="task-banner-summary"><b>' +
      activeCount + '</b><span>个任务正在处理</span></div></section>' +
      '<div class="task-layout"><section class="task-compose"><div class="task-compose-head"><div><h2>新建任务</h2><p>任务文本会发给所选服务商。</p></div><span class="task-private-mark">仅本次运行</span></div>' +
      '<label class="task-prompt-label" for="taskPrompt">你要完成什么？</label><textarea id="taskPrompt" maxlength="20000" placeholder="说明目标、限制和你希望拿到的交付物。例：比较两个实现方案，给出风险和推荐结论。">' + esc(hub.prompt) + '</textarea>' +
      '<div class="task-form-grid"><label>工作流程<select id="taskWorkflow"><option value="collaborate"' + (hub.workflow === "collaborate" ? " selected" : "") + '>多模型接力（规划 / 执行 / 复核）</option><option value="single"' + (hub.workflow === "single" ? " selected" : "") + '>单模型直接完成</option></select></label>' +
      '<label>模型策略<select id="taskCostPolicy"><option value="free-only"' + (hub.costPolicy === "free-only" ? " selected" : "") + '>仅用明确免费的额度</option><option value="selected"' + (hub.costPolicy === "selected" ? " selected" : "") + '>我来指定账号和模型</option></select></label></div>';
    if (hub.costPolicy === "selected") {
      html += searchOptions(models);
      if (hub.workflow === "single") {
        html += '<label class="task-model-label">执行模型<select id="taskModel">' + taskModelOptions(hub.model) + '</select></label>';
      } else {
        html += '<div class="task-role-list"><p>每个步骤会按顺序执行，后一步会收到前面模型的文字结果。</p>';
        hub.roles.forEach((entry, index) => {
          html += '<label class="task-role-row"><span><b>' + esc(entry.role) + '</b><small>第 ' + (index + 1) + ' 步</small></span><select data-task-role="' + index + '">' + taskModelOptions(entry.model) + '</select></label>';
        });
        html += '</div>';
      }
    } else {
      html += '<div class="task-free-rule"><b>' + freeModels.length + ' 个免费模型可用</b><span>' +
        (hub.workflow === "collaborate" ? '自动优先分给不同服务商；找不到足够账号时才复用已确认免费的模型。' : '只会调用已标记免费的模型。') +
        ' 不会回退到付费模型。跨平台额度单位不同，不做虚假的余额换算。</span></div>';
    }
    html += '<div class="task-consent"><b>账号与成本说明</b><span>只有点“开始任务”才会调用模型。每一步可能消耗对应服务商额度；结果不会写入磁盘。模型只返回文本，不会直接改动你的项目文件或执行命令。</span></div>' +
      (hub.error ? '<div class="task-form-error" role="alert">' + esc(hub.error) + '</div>' : "") +
      '<div class="task-submit-row"><span>' + (hub.prompt.length ? hub.prompt.length + ' / 20,000 字符' : '任务历史仅保存在本次网关进程内') + '</span><button type="button" class="btn primary task-submit' + (hub.busy ? " busy" : "") + '" data-action="task-submit"' + (hub.busy ? " disabled" : "") + '>' +
      (hub.busy ? "正在提交…" : ICONS.play + (hub.workflow === "collaborate" ? "开始三步协作" : "开始任务")) + '</button></div></section>' +
      '<section class="task-monitor"><div class="task-monitor-head"><div><h2>执行轨迹</h2><p>每个结果都标明实际调用的账号和模型。</p></div>' + (detail ? statusPill(detail.status) : "") + '</div>';
    if (detail) {
      html += '<div class="task-current"><div><b>' + esc(detail.workflow === "collaborate" ? "多模型接力" : "单模型任务") + '</b><small>' + esc(timeAgo(detail.createdAt)) + ' · ' + esc(detail.costPolicy === "free-only" ? "仅免费模型" : "手动指定模型") + '</small></div><p>' + esc(detail.prompt) + '</p></div>' +
        '<div class="task-stages">' + (detail.steps || []).map(taskStepView).join("") + '</div>';
      if (detail.status === "completed") {
        html += '<section class="task-final"><div class="task-final-head"><h3>最终结果</h3><span>' + esc((detail.steps || []).slice(-1)[0] && (detail.steps || []).slice(-1)[0].providerName || "模型输出") + '</span></div><pre>' + esc(detail.finalOutput || "模型没有给出文本结果") + '</pre>';
        if (detail.usage && detail.usage.total_tokens) html += '<small>合计 ' + esc(detail.usage.total_tokens) + ' tokens · 具体积分/费用以各服务商账号为准</small>';
        html += '</section>';
      } else if (detail.status === "error") {
        html += '<div class="task-final-error">' + esc(detail.error || "任务失败") + '</div>';
      }
    } else {
      html += '<div class="task-empty"><span class="task-empty-node">' + ICONS.bolt + '</span><h3>任务还没开始</h3><p>提交任务后，这里会按顺序显示各个账号调用了哪个模型、每步输出和最终结果。</p></div>';
    }
    html += '<div class="task-history"><div class="task-history-head"><h3>最近任务</h3><span>' + hub.items.length + ' 条（最多保留 20 条）</span></div>';
    if (hub.items.length) html += '<div class="task-history-list">' + hub.items.map(taskHistoryRow).join("") + '</div>';
    else html += '<p class="task-history-empty">完成的任务会显示在这里。</p>';
    html += '</div></section></div>';
    $("#viewRoot").innerHTML = html;
  }

  function renderView() {
    if (!S.data) return;
    const focusedToggle = document.activeElement?.closest(".agent-group-toggle, .group-controls button, .expose-tabs button, .model-expand, #modelAgent, #modelFilter, #exposeSearch");
    renderTopbar();
    if (S.view === "overview") renderOverview();
    else if (S.view === "models") renderModels();
    else if (S.view === "expose") renderExpose();
    else if (S.view === "free") renderFreeModels();
    else if (S.view === "checkin") renderCheckin();
    else if (S.view === "tasks") renderTaskHub();
    else if (S.view === "playground") renderPlayground();
    else if (S.view === "guide") renderGuide();
    else if (S.view === "logs") renderLogs();
    if (focusedToggle) document.getElementById(focusedToggle.id)?.focus({preventScroll: true});
  }

  // ------------------------------------------------------------ 抽屉
  function openDrawer(key, tab) {
    S.queries.drawer = "";
    S.drawerKey = key;
    S.drawerTab = tab || "plan";
    S.drawerDirty = false;
    $("#drawer").classList.add("show");
    $("#drawer").setAttribute("aria-hidden", "false");
    $("#scrim").classList.add("show");
    renderDrawer(true);
  }
  function closeDrawer() {
    S.drawerKey = null;
    $("#drawer").classList.remove("show");
    $("#drawer").setAttribute("aria-hidden", "true");
    $("#scrim").classList.remove("show");
  }

  function manualFields(p) {
    const meta = p.meta || {};
    const family = p.family || "";
    const isCustom = family === "custom";
    const customApi = isCustom && p.key.startsWith("custom-");
    const isQoder = family === "qoder";
    const isTrae = family === "trae";
    const isWb = family === "workbuddy";
    const isDeepSeek = family === "deepseek";
    const isLocal = family === "local";
    const isAnthropic = family === "anthropic";
    const isApiKey = p.integration === "api" || ["openai", "anthropic", "google", "qwen", "moonshot", "zhipu"].includes(family);
    const isGeneric = isLocal || isApiKey;
    const defaultBase = p.defaultBase || {
      openai: "https://api.openai.com/v1",
      anthropic: "https://api.anthropic.com",
      google: "https://generativelanguage.googleapis.com/v1beta/openai",
      qwen: "https://dashscope.aliyuncs.com/compatible-mode/v1",
      moonshot: "https://api.moonshot.cn/v1",
      zhipu: "https://open.bigmodel.cn/api/paas/v4",
      local: p.key === "lmstudio" ? "http://127.0.0.1:1234/v1" : "http://127.0.0.1:11434/v1",
    }[family] || "https://服务地址/v1";
    const keyPlaceholder = {
      openai: "sk-...（OPENAI_API_KEY）",
      anthropic: "sk-ant-...（ANTHROPIC_API_KEY）",
      google: "AIza...（GEMINI_API_KEY）",
      qwen: "sk-...（DASHSCOPE_API_KEY）",
      moonshot: "sk-...（MOONSHOT_API_KEY）",
      zhipu: "...（ZHIPUAI_API_KEY）",
    }[family] || (isLocal ? "本地服务通常无需填写" : isWb ? "粘贴 WorkBuddy accessToken（eyJ 开头的 JWT）" : isTrae ? "粘贴 Trae 的 UserJwt（storage.json 解密后的 token）" : isDeepSeek ? "粘贴 DeepSeek 平台令牌（.credentials.yaml 中的 token）" : isQoder ? "粘贴 Qoder 登录令牌" : "粘贴 API Key");
    const keyHint = {
      openai: "读取 OPENAI_API_KEY 或 ~/.codex/auth.json 中的 OPENAI_API_KEY；不使用 ChatGPT 订阅令牌。",
      anthropic: "读取 ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN 或 ~/.claude/settings.json；不使用 Claude 订阅 OAuth 令牌。",
      google: "读取 GEMINI_API_KEY / GOOGLE_API_KEY，或 ~/.gemini/.env、settings.json。",
      qwen: "读取 DASHSCOPE_API_KEY / QWEN_API_KEY，或 ~/.qwen/.env 中的 OPENAI_API_KEY / DASHSCOPE_API_KEY。",
      moonshot: "读取 MOONSHOT_API_KEY / KIMI_API_KEY，或 ~/.kimi/.env、~/.moonshot/.env。",
      zhipu: "读取 ZHIPUAI_API_KEY / ZHIPU_API_KEY / GLM_API_KEY，或 ~/.zhipu/.env。",
    }[family] || (isLocal ? "Ollama / LM Studio 通常无需 API Key；请先启动本机服务。" : isWb ? "获取方式：WorkBuddy 登录后由本程序自动解密；若自动失败，可从本机凭据文件或抓包中取得 accessToken 粘贴到这里。" : isTrae ? "Trae 登录后由本程序自动解密 storage.json；若客户端版本变化导致失败，可手动粘贴 UserJwt。" : isDeepSeek ? "位于 ~/.dsh/.credentials.yaml 的 records.deepseek-account-platform/default.payload.token。" : isQoder ? "推荐：安装并登录官方 CLI（国内 qoderclicn / 国际 qodercli），本程序会自动用其登录态；也可在此填 PAT 令牌并指定下方 CLI 路径或 API 地址。" : "该服务的 API Key。");
    const modelPlaceholder = {
      openai: "gpt-5, gpt-4.1-mini",
      anthropic: "claude-sonnet-4-5, claude-haiku-4-5",
      google: "gemini-2.5-flash, gemini-2.5-pro",
      qwen: "qwen-max, qwen-plus, qwen-turbo",
      moonshot: "kimi-k2, moonshot-v1-32k",
      zhipu: "glm-4-plus, glm-4-flash",
      local: p.key === "lmstudio" ? "已加载的模型 ID" : "llama3.2:latest, qwen2.5:7b",
    }[family] || (isDeepSeek ? "deepseek-flash, deepseek-v4-pro" : isWb ? "hy4flash-free" : isTrae ? "seed_m8, deepseek-R1" : "model-a, model-b");
    let html = '<div class="callout">' + ICONS.info + "<div>" + (isLocal ? "本机模型服务通常不需要 API Key；填写地址后保存即可。" : "自动读取失败时在这里手动填写。密钥只会保存在本机（Windows DPAPI 加密），不会上传到任何第三方。") + "</div></div>";
    if (customApi) html = '<div class="callout">' + ICONS.info + '<div>API Key 只会发给配置的服务。更换主机或端口后请重新填写密钥。</div></div>';
    if (!isCustom && !isQoder && !isGeneric) {
      html += '<div class="field"><label>应用路径 <small>可选 · 扫描不到时指定</small></label><div class="path-row">' +
        '<input class="mono" id="f-appPath" placeholder="例如 D:\\APP\\WorkBuddy\\WorkBuddy.exe" value="' + esc(meta.appPath || "") + '">' +
        '<button class="btn ghost sm" data-action="browse-path" data-target="f-appPath">浏览…</button></div>' +
        '<div class="hint">' + (isWb ? "选择 WorkBuddy.exe / WorkBuddyAI.exe（或其 versions 目录下的 *-app.exe）。" : isTrae ? "选择 Trae CN.exe / Trae.exe（仅用于记录，读取凭据不依赖它）。" : "选择 DeepSeek Harness.exe。") + "</div></div>";
    }
    if (isCustom) {
      html += '<div class="field"><label>服务名称</label><input id="f-name" value="' + esc(p.name || "") + '"></div>';
    }
    html += '<div class="field"><label>' + (isApiKey || customApi ? "API Key" : isLocal ? "API Key（可选）" : "登录令牌") + ' <small>' + (customApi && p.status === "connected" ? "留空沿用已保存的密钥" : isQoder || isCustom ? "必填" : isLocal ? "可选 · 通常无需" : "留空则使用本机读取") + "</small></label>" +
      '<textarea id="f-token" placeholder="' + esc(keyPlaceholder) + '"></textarea>' +
      '<div class="hint">' + esc(keyHint) + "</div></div>";
    if (isTrae) {
      html += '<div class="field"><label>账号令牌 JWT <small>可选 · 用于读取昵称/手机号</small></label><input class="mono" id="f-jwt" placeholder="~/.trae-cn/trae-jwt-token 的内容（eyJ 开头）"></div>';
    }
    if (isQoder) {
      const cliName = p.region === "CN" ? "qoderclicn" : "qodercli";
      const patName = p.region === "CN" ? "QODERCN_PERSONAL_ACCESS_TOKEN" : "QODER_PAT";
      html += '<div class="field"><label>CLI 程序路径 <small>可选 · 自动检测不到时指定</small></label><div class="path-row">' +
        '<input class="mono" id="f-cliPath" placeholder="例如 C:\\Users\\' + esc(p.region === "CN" ? "你" : "you") + '\\AppData\\Roaming\\npm\\' + cliName + '.cmd" value="' + esc(meta.cliPath || "") + '">' +
        '<button class="btn ghost sm" data-action="browse-path" data-target="f-cliPath">浏览…</button></div>' +
        '<div class="hint">已安装 ' + cliName + ' 并登录后通常会自动识别。也可运行 `npm i -g ' + cliName + '` 安装，并设置环境变量 ' + patName + '。</div></div>';
    }
    if (isWb) {
      html += '<div class="field"><label>账号 UID <small>可选 · 计费接口需要</small></label><input class="mono" id="f-uid" placeholder="留空时会尝试从本机凭据文件读取" value="' + esc(meta.uid || "") + '"></div>';
    }
    const baseLabel = isTrae ? "IDE 接口地址" : isWb ? "API 地址" : isDeepSeek ? "推理 API 地址" : isAnthropic ? "API 地址（Anthropic Messages）" : isLocal ? "本机服务地址" : isApiKey ? "API 地址（OpenAI 兼容）" : "API 地址（OpenAI 兼容）";
    const basePlaceholder = isWb ? (p.region === "CN" ? "https://www.workbuddy.cn" : "https://www.workbuddy.ai") : isTrae ? (p.region === "CN" ? "https://trae-api-cn.mchost.guru" : "https://trae-api-sg.mchost.guru") : isDeepSeek ? "https://api.deepseek.com" : defaultBase;
    html += '<div class="field"><label>' + baseLabel + ' <small>' + (isQoder || isCustom ? "必填" : "留空使用默认") + "</small></label>" +
      '<input class="mono" id="f-baseUrl" placeholder="' + esc(basePlaceholder) + '" value="' + esc(customApi && meta.endpoint || (meta.baseUrl && !isDeepSeek ? meta.baseUrl : "")) + '"></div>';
    if (isTrae) {
      html += '<div class="field"><label>账号接口地址 <small>可选</small></label><input class="mono" id="f-apiUrl" placeholder="' + esc(p.region === "CN" ? "https://api.trae.cn" : "https://api.trae.ai") + '"></div>';
    }
    if (isDeepSeek) {
      html += '<div class="field"><label>平台地址 <small>可选 · 用于读取资料与余额</small></label><input class="mono" id="f-platformUrl" placeholder="https://platform.deepseek.com"></div>';
    }
    if (customApi) html += protocolField("f", meta.protocol);
    if (isCustom) {
      html += '<div class="field"><label>认证头</label><input class="mono" id="f-authHeader" placeholder="Authorization" value="' + esc((meta.authHeader || "Authorization")) + '"></div>';
      html += '<div class="field"><label>认证前缀</label><input class="mono" id="f-authPrefix" placeholder="Bearer " value="' + esc(meta.authPrefix ?? "Bearer ") + '"></div>';
      html += '<div class="field"><label>Codex 客户端兼容 <small>可选</small></label><label class="inline-check"><input type="checkbox" id="f-codexCompat"' + (meta.codexCompat ? ' checked' : '') + '> 转发时附带 <code>originator: codex_cli_rs</code> 请求头</label>' +
        '<div class="hint">部分中转站只允许 Codex 客户端调用，会拒绝网关默认请求（返回 403「仅支持官方交互式编程客户端」）。勾选后自动带上该头；遇到这类 403 网关也会自动识别并重试、成功后记住。</div></div>';
    }
    const modelSmall = isQoder || isCustom ? "留空尝试读取 /models" : isLocal ? "可选 · 留空读取本机模型" : isApiKey ? "可选 · 留空读取 /models" : "可选 · 手动补充";
    const modelHint = isQoder || isCustom ? "若 /models 不可用，请在这里填写模型 ID，至少填一个。" : isLocal ? "留空会读取本机服务的 /v1/models；Ollama 旧版会自动回退到 /api/tags。" : isApiKey ? "留空会读取 /models；若接口不支持，请在这里填写至少一个模型 ID。" : "手动填写的模型会追加到自动读取的模型列表后面。";
    html += '<div class="field"><label>模型 ID <small>' + modelSmall + "</small></label>" +
      '<textarea id="f-modelIds" placeholder="多个模型用逗号或换行分隔，例如：' + esc(modelPlaceholder) + '">' + esc(customApi ? meta.modelIds || "" : "") + '</textarea>' +
      '<div class="hint">' + modelHint + "</div></div>";
    html += '<div class="form-actions"><button class="btn primary" data-action="save-manual" data-key="' + esc(p.key) + '">保存并连接</button>' +
      '<button class="btn ghost" data-action="auto-mode" data-key="' + esc(p.key) + '">恢复自动读取</button></div>';
    return html;
  }

  function filterDrawerModels() {
    const query = searchText("drawer");
    const rows = $$("#drawer .dr-model");
    for (const row of rows) {
      const freeOk = !S.drawerFreeOnly || row.dataset.free === "1";
      row.hidden = !row.dataset.search.includes(query) || !freeOk;
    }
    const empty = $("#drawer .dr-empty");
    if (empty) empty.hidden = rows.some((row) => !row.hidden);
  }
  function renderDrawer(force) {
    return withScrollPreserved(() => _renderDrawerImpl(force));
  }
  function _renderDrawerImpl(force) {
    if (!S.drawerKey) return;
    if (S.drawerTab === "manual" && S.drawerDirty && !force) return;
    const p = providerByKey(S.drawerKey);
    if (!p) { closeDrawer(); return; }
    const tab = S.drawerTab;
    const scroll = !force && $("#drawer .dr-body")?.scrollTop;
    const draft = !force && $("#d-manualModels")?.value;
    let html = '<div class="dr-head">' + glyph(p) + '<div class="dr-title"><h2>' + esc(p.name) + " " + regionBadge(p) +
      (p.experimental ? ' <span class="badge exp">实验性</span>' : "") + '</h2><p>' + esc(p.tagline || "") + '</p></div>' +
      '<button class="dr-close" data-action="close-drawer">' + ICONS.close + "</button></div>";
    if (isCatalog(p)) {
      const scan = p.meta && p.meta.scan || {};
      const cloud = p.productType === "cloud";
      html += '<div class="dr-body"><div class="dr-section"><h4>产品与接入能力</h4><div class="info-card"><div class="info-row"><span>当前能力</span><b>' + (cloud ? "云端产品目录" : "只读安装识别") + '</b></div><div class="info-row"><span>本机状态</span><b>' + (cloud ? "云端运行，无需扫描本机" : isInstalled(p) ? "已发现安装或配置痕迹" : "未发现安装或尚未扫描") + '</b></div><div class="info-row"><span>程序位置</span><b>' + esc(scan.appPath || p.meta && (p.meta.appPath || p.meta.configDir) || "—") + '</b></div></div></div><div class="callout">' + ICONS.info + '<div>' + esc(p.meta && p.meta.note || "此产品当前仅提供目录与安装识别，尚未适配模型转发；不会读取其订阅令牌。") + '</div></div><div class="form-actions">' + websiteLink(p) + '</div></div>';
      withScrollPreserved(() => { $("#drawer").innerHTML = html; });
      return;
    }
    const isCatalogDrawer = isCatalog(p);
    const drActions = isCatalogDrawer ? '' : '<div class="dr-toolbar">' +
      '<button class="btn ghost sm" data-action="choose" data-key="' + esc(p.key) + '">选择路径</button>' +
      (p.family === "custom" ? '' : '<button class="btn soft sm" data-action="open-login" data-key="' + esc(p.key) + '">' + ICONS.qr + '扫码登录</button>') +
      '<button class="btn ghost sm" data-action="connect" data-key="' + esc(p.key) + '">重新获取登录信息</button>' +
      (p.builtin ? '<button class="btn ghost sm" data-action="disconnect" data-key="' + esc(p.key) + '">断开连接</button>' : '<button class="btn danger sm" data-action="delete-custom" data-key="' + esc(p.key) + '">删除服务</button>') +
      '</div>';
    html += '<div class="dr-tabs">' +
      '<button class="dr-tab' + (tab === "plan" ? " active" : "") + '" data-action="drawer-tab" data-tab="plan">账号与套餐</button>' +
      '<button class="dr-tab' + (tab === "models" ? " active" : "") + '" data-action="drawer-tab" data-tab="models">模型</button>' +
      '<button class="dr-tab' + (tab === "manual" ? " active" : "") + '" data-action="drawer-tab" data-tab="manual">手动配置</button>' +
      '<button class="dr-tab' + (tab === "diag" ? " active" : "") + '" data-action="drawer-tab" data-tab="diag">诊断</button>' +
      "</div>" + drActions;
    html += '<div class="dr-body">';
    if (tab === "plan") {
      if (p.status === "connected") {
        const a = p.account || {};
        const plan = p.plan;
        html += '<div class="dr-section"><h4>当前账号</h4><div class="info-card">' +
          '<div class="info-row"><span>昵称</span><b>' + esc(a.name || "—") + "</b></div>" +
          '<div class="info-row"><span>来源</span><b>' + esc(sourceLabel(p)) + "</b></div>" +
          (a.uid ? '<div class="info-row"><span>UID</span><b>' + esc(a.uid) + "</b></div>" : "") +
          '<div class="info-row"><span>最近同步</span><b>' + esc(timeAgo(p.updatedAt)) + "</b></div>" +
          "</div></div>";
        html += '<div class="dr-section"><h4>套餐与额度</h4><div class="info-card">';
        if (plan) {
          html += '<div class="big-plan"><div><span class="plan-name' + (plan.isPaid ? " paid" : "") + '">' + esc(plan.planName || "套餐") + "</span>" +
            '<div class="num" style="margin-top:8px">' + esc(creditsText(plan)) + "<small> " + (plan.total != null && !plan.unlimited ? "/ " + fmtNum(plan.total) + " " + unitText(plan) : unitText(plan)) + "</small></div></div></div>";
          if (plan.total != null && plan.total > 0 && !plan.unlimited) {
            const pct = Math.max(0, Math.min(100, (Number(plan.remaining || 0) / Number(plan.total)) * 100));
            html += '<div class="meter' + (pct < 15 ? " low" : "") + '"><i style="width:' + pct.toFixed(1) + '%"></i></div>';
          }
          html += '<div class="info-row" style="margin-top:8px"><span>说明</span><b>' + esc(plan.note || "—") + "</b></div>";
          if (plan.used != null) html += '<div class="info-row"><span>已使用</span><b>' + fmtNum(plan.used) + " " + unitText(plan) + "</b></div>";
          if (plan.expiresAt) html += '<div class="info-row"><span>有效期至</span><b>' + esc(fmtTime(plan.expiresAt)) + "</b></div>";
          if (plan.packages && plan.packages.length) {
            html += '<div class="pkg-list">';
            plan.packages.slice(0, 8).forEach((pkg) => {
              html += '<div class="pkg"><span>' + esc(pkg.name || pkg.code || "额度包") + "</span><b>" +
                (pkg.remaining != null ? fmtNum(pkg.remaining) : "—") + (pkg.total != null ? " / " + fmtNum(pkg.total) : "") + " " + esc(pkg.unit || "") + "</b></div>";
            });
            html += "</div>";
          }
        } else {
          html += '<div class="info-row"><span>额度</span><b>该产品未提供自动查询</b></div>';
        }
        html += '<div class="form-actions"><button class="btn primary sm" data-action="refresh" data-key="' + esc(p.key) + '">' + ICONS.refresh + "刷新套餐与模型</button></div></div></div>";
        if (p.meta && p.meta.capabilityNote) html += '<div class="callout">' + ICONS.info + "<div>" + esc(p.meta.capabilityNote) + "</div></div>";
        if (p.meta && p.meta.note) html += '<div class="callout">' + ICONS.info + "<div>" + esc(p.meta.note) + "</div></div>";
      } else {
        html += '<div class="dr-section"><h4>连接状态</h4><div class="' + (p.status === "error" ? "pc-error" : "note") + '">' + esc(p.error || (p.meta && p.meta.scan && p.meta.scan.detail) || "尚未连接。") + "</div></div>";
      }
    } else if (tab === "models") {
      const list = p.models || [];
      html += '<div class="dr-section"><h4>模型（' + list.length + "）</h4>";
      if (!list.length) html += '<div class="note">' + (p.status === "connected" ? "该产品没有返回模型。" : "连接后这里会列出可用模型。") + "</div>";
      const live = new Map(S.data.models.map((m) => [m.publicId, m]));
      const drawerModels = list.map((entry) => {
        const publicId = p.key + "/" + entry.id;
        return {entry, publicId, m: live.get(publicId) || {...entry, provider: p.key, publicId}};
      });
      const drawerFreeCount = drawerModels.filter((item) => isFreeModel(item.m)).length;
      if (list.length) html += '<div class="dr-filter-row">' + modelSearch("drawerSearch", "drawer", "搜索模型名称或 ID") + freeFilterChip("drawerFreeOnly", "只看免费", drawerFreeCount) + '</div><p class="dr-empty" hidden>没有匹配的模型</p>';
      html += '<div class="dr-models">';
      drawerModels.forEach(({publicId, m}) => {
        const info = [m.context ? "上下文 " + fmtContext(m.context) : "", modelCost(m), m.note].filter(Boolean);
        html += '<div class="dr-model" data-search="' + esc((modelDisplayName(m) + " " + publicId).toLowerCase()) + '" data-free="' + (isFreeModel(m) ? '1' : '0') + '" title="' + esc(modelDescription(m)) + '">' +
          '<div class="m-info"><b>' + esc(modelDisplayName(m)) + '</b><code>' + esc(publicId) + '</code><small>' + esc(info.join(" · ")) + '</small></div>' +
          modelStatus(m) + copyModel(m) + modelSwitch(m) + '</div>';
      });
      html += "</div></div>";
      html += '<div class="dr-section"><h4>补充模型 ID</h4><div class="field"><textarea id="d-manualModels" placeholder="逗号或换行分隔，例如：my-model-a, my-model-b"></textarea>' +
        '<div class="hint">用于上游模型列表未返回、但账号实际可用的模型。</div></div>' +
        '<button class="btn soft sm" data-action="save-manual-models" data-key="' + esc(p.key) + '">追加到模型列表</button></div>';
    } else if (tab === "manual") {
      html += manualFields(p);
    } else {
      const meta = p.meta || {};
      const scan = meta.scan || {};
      const info = {
        key: p.key, status: p.status, source: p.source, appPath: meta.appPath || scan.appPath || "",
        authFile: meta.authFile || scan.authFile || "", baseUrl: meta.baseUrl || "", apiUrl: meta.apiUrl || "",
        uid: meta.uid || "", expiresAt: meta.expiresAt || "", note: meta.note || "",
        capabilityNote: meta.capabilityNote || "", error: p.error || "",
      };
      html += '<div class="dr-section"><h4>诊断信息</h4><div class="info-card">' +
        '<div class="info-row"><span>状态</span><b>' + esc(p.status) + "</b></div>" +
        '<div class="info-row"><span>程序路径</span><b>' + esc(info.appPath || "未找到") + "</b></div>" +
        '<div class="info-row"><span>凭据文件</span><b>' + esc(info.authFile || "—") + "</b></div>" +
        '<div class="info-row"><span>接口地址</span><b>' + esc(info.baseUrl || "—") + "</b></div>" +
        (info.apiUrl ? '<div class="info-row"><span>账号接口</span><b>' + esc(info.apiUrl) + "</b></div>" : "") +
        (info.uid ? '<div class="info-row"><span>账号 UID</span><b>' + esc(info.uid) + "</b></div>" : "") +
        (info.expiresAt ? '<div class="info-row"><span>凭据有效期</span><b>' + esc(fmtTime(info.expiresAt)) + "</b></div>" : "") +
        "</div></div>";
      html += '<div class="dr-section"><h4>原始状态（已去除凭据）</h4><div class="diag-block">' + esc(JSON.stringify(info, null, 2)) + "</div></div>";
    }
    html += "</div>";
    $("#drawer").innerHTML = html;
    if (tab === "models") {
      filterDrawerModels();
      if (draft) $("#d-manualModels").value = draft;
    }
    if (scroll && tab === "manual") $("#drawer .dr-body").scrollTop = scroll;
  }

  // ------------------------------------------------------------ 弹窗：自定义服务
  function openModal(html) {
    S.modal = true;
    $("#modal").innerHTML = html;
    $("#modalWrap").classList.add("show");
    $("#modalWrap").setAttribute("aria-hidden", "false");
  }
  function closeModal() {
    S.modal = null;
    S.pendingChecks = null;
    $("#modalWrap").classList.remove("show");
    $("#modalWrap").setAttribute("aria-hidden", "true");
  }
  function protocolField(prefix, selected = "auto") {
    const options = [["auto", "自动识别（推荐）"], ["chat", "Chat Completions  ·  /chat/completions"], ["responses", "Responses  ·  /responses"]];
    return '<div class="field"><label for="' + prefix + '-protocol">上游接口协议</label><select id="' + prefix + '-protocol">' +
      options.map(([id, label]) => '<option value="' + id + '"' + (id === selected ? ' selected' : '') + '>' + label + '</option>').join("") +
      '</select><div class="hint">服务商只支持 /responses 时，选 Responses。其他软件仍可用本地 Chat Completions 接口。</div></div>';
  }
  function customModal(mode) {
    const registering = mode === "register";
    openModal('<h3>' + (registering ? "登记未知 Agent" : "添加模型服务") + '</h3><p class="sub">' +
      (registering ? "只保存名称和官网，用于在总览里标记未来产品。不会读取令牌，也不会产生模型。" : "请使用支持第三方接入的 API Key。协议转换不会改变客户端权限。") + '</p>' +
      '<div class="field"><label>服务名称</label><input id="m-name" placeholder="' + (registering ? "例如：未来的某 Agent" : "例如：我的中转站") + '"></div>' +
      (registering
        ? '<div class="field"><label>官网 <small>可选</small></label><input class="mono" id="m-website" placeholder="https://example.com"></div>' +
          '<div class="callout">' + ICONS.info + '<div>登记项只用于识别，不会变成可调用模型。产品提供 OpenAI 兼容接口时，再改用「添加自定义服务」填地址与密钥。</div></div>' +
          '<div class="modal-actions"><button class="btn ghost" data-action="close-modal">取消</button><button class="btn primary" data-action="save-registered-agent">登记</button></div>'
        : '<div class="field"><label>API 地址 <small>必填</small></label><input class="mono" id="m-baseUrl" placeholder="https://api.example.com/v1"></div>' +
          protocolField("m") +
          '<div class="field"><label>API Key <small>必填</small></label><input class="mono" id="m-token" type="password" placeholder="sk-..."></div>' +
          '<div class="field"><label>Codex 客户端兼容 <small>可选</small></label><label class="inline-check"><input type="checkbox" id="m-codexCompat"> 转发时附带 <code>originator: codex_cli_rs</code> 请求头</label>' +
          '<div class="hint">部分中转站只允许 Codex 客户端调用（返回 403「仅支持官方交互式编程客户端」）。勾选后自动带上该头；遇到这类 403 网关也会自动识别并重试、成功后记住。</div></div>' +
          '<div class="field"><label>模型 ID <small>留空时尝试读取 /models</small></label><textarea id="m-modelIds" placeholder="model-a, model-b"></textarea></div>' +
          '<details class="auth-options"><summary>高级设置 · 认证方式</summary><div style="display:grid;grid-template-columns:1fr 1fr;gap:10px"><div class="field"><label>认证头</label><input class="mono" id="m-authHeader" value="Authorization"></div>' +
          '<div class="field"><label>认证前缀</label><input class="mono" id="m-authPrefix" value="Bearer "></div></div></details>' +
          '<input type="checkbox" id="m-dynamic" hidden>' +
          '<div class="modal-actions"><button class="btn ghost" data-action="close-modal">取消</button><button class="btn primary" data-action="save-custom">添加并连接</button></div>') +
      '</div>');
  }

  // ------------------------------------------------------------ 弹窗：扫码登录中心
  const LOGIN_KIND_LABEL = { desktop: "官方客户端扫码登录", cli: "官方 CLI 登录", apikey: "API Key 授权", none: "无需登录" };

  function renderLoginModal() {
    const L = S.login;
    if (!L) return;
    const plan = L.plan || {};
    const p = providerByKey(L.key) || {};
    const kind = plan.kind || "none";
    const phase = L.phase || "waiting";
    let html = '<h3>' + ICONS.qr + ' 扫码登录 · ' + esc(p.name || L.key) + '</h3>' +
      '<p class="sub">' + esc(LOGIN_KIND_LABEL[kind] || "登录") + ' · 登录态只保存在本机，不会上传到任何第三方。</p>';

    if (plan.qrSvg) {
      html += '<div class="login-qr-wrap"><div class="login-qr">' + plan.qrSvg + '</div>' +
        '<div class="login-qr-side"><b>用手机扫码</b><p>打开官方登录页 / API Key 控制台。</p>' +
        (plan.qrUrl ? '<button class="link-btn" data-action="show-url" data-url="' + esc(plan.qrUrl) + '">复制官方页面地址</button>' : "") + '</div></div>';
    }

    html += '<ol class="login-steps">' + (plan.steps || []).map((s) => '<li>' + esc(s) + '</li>').join("") + '</ol>';

    if (plan.loginCommand) {
      html += '<div class="login-cmd"><code>' + esc(plan.loginCommand) + '</code>' +
        '<button class="btn ghost sm" data-action="copy" data-copy="' + esc(plan.loginCommand) + '">' + ICONS.copy + '复制</button></div>';
    }
    if (plan.env) {
      html += '<div class="callout">' + ICONS.info + '<div>也可设置环境变量 <code>' + esc(plan.env) + '</code> 后点「检测并连接」。</div></div>';
    }

    if (phase === "success") {
      html += '<div class="login-result ok">' + ICONS.check + '<div>登录成功，已自动接入。' + esc(L.message || "") + '</div></div>';
    } else if (phase === "error") {
      html += '<div class="login-result err">' + ICONS.alert + '<div>' + esc(L.message || "连接失败") + '</div></div>';
    } else if (phase === "checking") {
      html += '<div class="login-result">' + ICONS.refresh + '<div>正在检测本机凭据与登录状态…</div></div>';
    } else {
      html += '<div class="login-result muted">' + ICONS.info + '<div>' + esc(L.message || "完成登录后点击检测，本程序会自动检测本机凭据变化并接入。") + '</div></div>';
    }

    html += '<div class="modal-actions">';
    if (plan.canLaunch) {
      html += '<button class="btn soft" data-action="login-launch" data-key="' + esc(L.key) + '">' + ICONS.launch + esc(plan.launchLabel || "打开官方登录") + '</button>';
    } else if (plan.qrUrl) {
      html += '<button class="btn soft" data-action="copy" data-copy="' + esc(plan.qrUrl) + '">' + ICONS.copy + '复制登录页地址</button>';
    }
    html += '<button class="btn primary" data-action="login-check" data-key="' + esc(L.key) + '">' + ICONS.refresh + '检测并连接</button>';
    html += '<button class="btn ghost" data-action="close-login">关闭</button></div>';
    openModal(html);
  }

  function stopLoginPolling() {
    if (S.login && S.login.timer) {
      clearInterval(S.login.timer);
      S.login.timer = null;
    }
  }

  async function openLoginCenter(key) {
    try {
      const result = await api("/api/providers/" + encodeURIComponent(key) + "/login-plan", "POST", {});
      stopLoginPolling();
      S.login = { key: key, plan: result.plan, baseline: null, phase: "waiting", message: "", timer: null };
      renderLoginModal();
      // 记录基线指纹并启动轮询（每 2.5s 检测一次官方客户端是否已写入凭据）。
      try {
        const status = await api("/api/providers/" + encodeURIComponent(key) + "/login-status", "POST", { baseline: null });
        if (S.login) S.login.baseline = status.fingerprint;
      } catch (_e) { /* 基线获取失败不影响手动检测 */ }
      S.login.timer = setInterval(() => pollLoginStatus(key), 2500);
    } catch (e) {
      toast(e.message || "无法打开登录中心", "err");
    }
  }

  async function pollLoginStatus(key) {
    if (!S.login || S.login.key !== key) { stopLoginPolling(); return; }
    if (S.login.phase === "success" || S.login.phase === "checking") return;
    try {
      const status = await api("/api/providers/" + encodeURIComponent(key) + "/login-status", "POST", { baseline: S.login.baseline });
      if (!S.login || S.login.key !== key) return;
      if (status.changed) {
        S.login.baseline = status.fingerprint;
        if (status.autoConnected || status.connected) {
          S.login.phase = "success";
          S.login.message = "凭据已更新并接入。";
          stopLoginPolling();
          renderLoginModal();
          await refresh(true);
          toast("登录成功，已自动接入", "ok");
        } else if (status.message) {
          S.login.phase = "error";
          S.login.message = status.message;
          renderLoginModal();
        }
      }
    } catch (_e) { /* 轮询期间网络抖动，忽略 */ }
  }

  async function checkLoginNow(key) {
    if (!S.login) return;
    S.login.phase = "checking";
    S.login.message = "";
    renderLoginModal();
    try {
      const status = await api("/api/providers/" + encodeURIComponent(key) + "/login-status", "POST", { baseline: S.login.baseline });
      if (!S.login) return;
      S.login.baseline = status.fingerprint;
      if (status.autoConnected || status.connected) {
        S.login.phase = "success";
        S.login.message = "已检测到登录态并接入。";
        stopLoginPolling();
        renderLoginModal();
        await refresh(true);
        toast("登录成功，已自动接入", "ok");
      } else {
        S.login.phase = "waiting";
        S.login.message = status.message || "尚未检测到新的登录凭据，请在官方客户端/页面完成登录后再点检测。";
        renderLoginModal();
      }
    } catch (e) {
      S.login.phase = "error";
      S.login.message = e.message || "检测失败";
      renderLoginModal();
    }
  }

  // ------------------------------------------------------------ 事件处理
  async function withBusy(key, fn) {
    if (S.busy[key]) return;
    S.busy[key] = true;
    renderView();
    if (S.drawerKey === key) renderDrawer(true);
    try {
      await fn();
    } catch (e) {
      toast(e.message || "操作失败", "err");
    } finally {
      S.busy[key] = false;
      await refresh(true);
    }
  }

  function editChain(draft) {
    const saved = S.data.routeChain?.models || [];
    S.chainDraft = draft;
    S.chainDraftDirty = draft.length !== saved.length || draft.some((ref, i) => ref !== saved[i]);
    S.chainError = "";
    renderExpose();
  }
  function moveChainItem(from, to) {
    const draft = S.chainDraft.slice();
    if (!Number.isInteger(from) || !Number.isInteger(to) || from < 0 || from >= draft.length || to < 0 || to >= draft.length || from === to) return false;
    draft.splice(to, 0, draft.splice(from, 1)[0]);
    editChain(draft);
    return true;
  }
  function currentPage() {
    return S.view === "expose" && S.exposeTab === "order" ? "expose&tab=order" : S.view;
  }
  async function onAction(action, el) {
    const key = el.dataset.key || "";
    if (["model-test", "test-filtered", "test-group"].includes(action)) {
      askModelCheck(el);
    } else if (action === "test-start") {
      await runModelChecks();
    } else if (action === "test-stop") {
      if (S.checkRun?.active) S.checkRun.stop = true;
      refreshChecks();
    } else if (action === "test-dismiss") {
      S.checkRun = null;
      refreshChecks();
    } else if (action === "agent-group") {
      setGroupsOpen([key], el.getAttribute("aria-expanded") !== "true");
      renderView();
      // 从长列表中间收起吸顶的分组时，仍能看到刚操作的 Agent。
      document.getElementById(el.id)?.scrollIntoView({block: "nearest"});
    } else if (action === "agent-groups") {
      setGroupsOpen($$(".agent-group-toggle").map((button) => button.dataset.key), el.dataset.open === "1");
      renderView();
    } else if (action === "expose-tab") {
      S.exposeTab = el.dataset.tab;
      history.replaceState(null, "", "#" + currentPage());
      renderView();
      const root = $("#viewRoot"); if (root) root.scrollTop = 0;
    } else if (action === "chain-add") {
      const ref = el.dataset.ref;
      if (!ref || S.chainDraft.includes(ref)) return;
      if (S.chainDraft.length >= 200) { toast("最多可添加 200 个模型", "err"); return; }
      editChain([...S.chainDraft, ref]);
      const list = $(".chain-list");
      list.scrollTop = list.scrollHeight;
      S.chainScroll.list = list.scrollTop;
    } else if (action === "chain-remove") {
      editChain(S.chainDraft.filter((_, i) => i !== Number(el.dataset.index)));
    } else if (action === "chain-move") {
      const index = Number(el.dataset.index);
      const target = index + Number(el.dataset.dir);
      const draft = S.chainDraft.slice();
      if (draft[index] && target >= 0 && target < draft.length) {
        draft.splice(target, 0, draft.splice(index, 1)[0]);
        editChain(draft);
        const row = $('.chain-row[data-index="' + target + '"]');
        row.scrollIntoView({block: "nearest"});
        const button = $('button[aria-label="' + el.getAttribute("aria-label") + '"]:enabled', row) || $('button:enabled', row);
        button?.focus({preventScroll: true});
      }
    } else if (action === "chain-save") {
      if (S.chainBusy || !S.chainDraftDirty) return;
      S.chainBusy = true;
      S.chainError = "";
      renderExpose();
      try {
        const result = await api("/api/routing/chain", "POST", {models: S.chainDraft});
        S.data.routeChain = result.unified;
        S.chainDraft = result.unified.models.slice();
        S.chainDraftDirty = false;
        toast("顺序已保存，下次请求生效");
      } catch (e) {
        S.chainError = e.message || "保存失败";
        toast(S.chainError, "err");
      } finally {
        S.chainBusy = false;
        if (S.view === "expose") renderExpose();
      }
    } else if (action === "chain-requeue") {
      const ref = el.dataset.ref;
      if (!ref || S.chainBusy) return;
      S.chainBusy = true;
      try {
        const r = await api("/api/routing/health/requeue", "POST", { publicId: ref });
        if (r.chain) S.data.routeChain = r.chain;
        toast(r.message || ("已将 " + ref + " 重新加入队列"), "ok");
        await refresh(true);
      } catch (e) {
        toast(e.message || "重新加入队列失败", "err");
      } finally {
        S.chainBusy = false;
        if (S.view === "expose") renderExpose();
      }
    } else if (action === "chain-reset") {
      editChain((S.data.routeChain?.models || []).slice());
    } else if (action === "unified-name-save") {
      const input = $("#unifiedModelName");
      const value = (input ? input.value : "").trim().toLowerCase();
      if (!value) { toast("请输入统一模型名称", "err"); return; }
      if (S.nameBusy) return;
      S.nameBusy = true;
      renderExpose();
      try {
        const result = await api("/api/routing", "POST", { unifiedModel: value });
        S.data.routing = result;
        S.data.routeChain = result.unified;
        S.chainDraft = result.unified.models.slice();
        toast("统一模型名称已保存为 " + result.unified.name + "，下次请求生效");
      } catch (e) {
        toast(e.message || "名称保存失败", "err");
      } finally {
        S.nameBusy = false;
        if (S.view === "expose") renderExpose();
      }
    } else if (action === "cc-switch-open-modal") {
      openCcSwitchModal();
    } else if (action === "cc-switch-import" || action === "cc-switch-confirm-import") {
      if (S.ccSwitchBusy) return;
      const apps = Array.from(document.querySelectorAll('input[name="ccApp"]:checked')).map((el) => el.value);
      if (!apps.length) { toast("请至少勾选一个要导入的应用", "err"); return; }
      S.ccSwitchBusy = true;
      if (action === "cc-switch-confirm-import") closeModal();
      renderExpose();
      try {
        const r = await api("/api/cc-switch/import", "POST", { apps, includeExposed: true });
        toast("已在 CC Switch 新增「聚合网关」供应商（" + r.models + " 个模型，当前供应商未改动）");
      } catch (e) {
        toast(e.message || "导入失败", "err");
      } finally {
        S.ccSwitchBusy = false;
        if (S.view === "expose") renderExpose();
      }
    } else if (action === "reset-route-health") {
      try {
        await api("/api/routing/health/reset", "POST", {});
        await refresh(true);
        toast("已清除临时冷却，额度以服务商为准");
      } catch (e) { toast(e.message, "err"); }
    } else if (action === "toggle-add-agent") {
      S.addAgentOpen = !S.addAgentOpen;
      renderOverview();
    } else if (action === "document-agent") {
      customModal("register");
    } else if (action === "save-registered-agent") {
      const val = (id) => { const node = document.getElementById(id); return node ? node.value.trim() : ""; };
      const name = val("m-name");
      if (!name) { toast("请填写产品名称", "err"); return; }
      el.classList.add("busy"); el.disabled = true;
      try {
        await api("/api/agents/register", "POST", {name, website: val("m-website")});
        closeModal();
        await refresh(true);
        toast("已登记；它不会被当成可调用模型");
      } catch (e) {
        toast(e.message, "err"); el.classList.remove("busy"); el.disabled = false;
      }
    } else if (action === "task-submit") {
      await runTaskHub();
    } else if (action === "task-select") {
      const id = el.dataset.id || "";
      try {
        await refreshTaskHub(id);
        renderTaskHub();
      } catch (e) { toast(e.message || "读取任务失败", "err"); }
    } else if (action === "checkin-launch-all") {
      if (S.checkin.busy) return;
      const targets = CHECKIN_TARGETS.filter((target) => {
        const provider = providerByKey(target.key);
        const meta = provider && provider.meta || {};
        const scan = meta.scan || {};
        return !!(scan.found || meta.appPath);
      });
      if (!targets.length) { toast("没有检测到可启动的官方客户端，请先扫描本机 Agent。", "err"); return; }
      S.checkin.busy = true;
      S.checkin.message = "正在启动已发现的官方客户端…";
      S.checkin.error = false;
      renderCheckin();
      const results = await Promise.all(targets.map(async (target) => {
        try {
          const result = await api("/api/providers/" + encodeURIComponent(target.key) + "/login-launch", "POST", {});
          return {label: target.label, launched: !!result.launched, message: result.message || ""};
        } catch (e) { return {label: target.label, launched: false, message: e.message || "启动失败"}; }
      }));
      S.checkin.busy = false;
      const launched = results.filter((result) => result.launched).length;
      S.checkin.message = results.map((result) => result.label + "：" + (result.launched ? "客户端已启动，请在官方界面完成签到。" : result.message || "未能启动客户端。")).join("；");
      S.checkin.error = launched === 0;
      renderCheckin();
      toast(launched ? "已启动 " + launched + " 个客户端；签到需在官方界面完成。" : "未能启动客户端，请查看提示。", launched ? "ok" : "err");
    } else if (action === "checkin-launch") {
      if (S.checkin.busy || S.checkin.launchingKey) return;
      const target = CHECKIN_TARGETS.find((item) => item.key === key);
      if (!target) { toast("未找到平台配置。", "err"); return; }
      S.checkin.launchingKey = key;
      S.checkin.message = "正在启动 " + target.label + "…";
      S.checkin.error = false;
      renderCheckin();
      try {
        const result = await api("/api/providers/" + encodeURIComponent(key) + "/login-launch", "POST", {});
        S.checkin.message = target.label + "：" + (result.message || (result.launched ? "客户端已启动，请手动签到。" : "未能启动客户端。"));
        S.checkin.error = !result.launched;
        toast(result.launched ? target.label + " 已启动；请在官方界面完成签到。" : result.message || "未能启动客户端。", result.launched ? "ok" : "err");
      } catch (e) {
        S.checkin.message = target.label + "：" + (e.message || "启动失败");
        S.checkin.error = true;
        toast(e.message || "启动失败", "err");
      } finally {
        S.checkin.launchingKey = "";
        renderCheckin();
      }
    } else if (action === "checkin-confirm") {
      const state = readCheckinState();
      state.confirmed[key] = !state.confirmed[key];
      if (!writeCheckinState(state)) { toast("浏览器未允许保存本地确认状态。", "err"); return; }
      S.checkin.message = "仅记录你的手动确认，不会向平台提交签到请求。";
      S.checkin.error = false;
      renderCheckin();
    } else if (action === "checkin-add-custom") {
      const nameNode = $("#checkinCustomName");
      const urlNode = $("#checkinCustomUrl");
      const pathNode = $("#checkinCustomPath");
      const name = nameNode ? nameNode.value.trim().slice(0, 48) : "";
      const url = safeCheckinUrl(urlNode && urlNode.value);
      const path = pathNode ? pathNode.value.trim().slice(0, 160) : "";
      if (!name) { toast("请填写平台名称。", "err"); return; }
      if (!url) { toast("请输入有效的 HTTPS 官方入口。", "err"); return; }
      const custom = readCustomCheckins();
      if (custom.length >= 40) { toast("最多保存 40 个自定义入口。", "err"); return; }
      custom.push({id: "custom-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 7), name, url, path: path || "在官方页面完成签到"});
      try { localStorage.setItem(CHECKIN_CUSTOM_KEY, JSON.stringify(custom)); }
      catch (e) { toast("浏览器未允许保存本地入口。", "err"); return; }
      S.checkin.message = "已添加本地入口；打开后请按官方页面操作。";
      S.checkin.error = false;
      renderCheckin();
      toast("已添加签到入口");
    } else if (action === "checkin-remove-custom") {
      if (!confirm("确定从本机签到中心移除此入口吗？")) return;
      const remaining = readCustomCheckins().filter((item) => item.id !== key);
      try { localStorage.setItem(CHECKIN_CUSTOM_KEY, JSON.stringify(remaining)); }
      catch (e) { toast("无法更新本地入口。", "err"); return; }
      const state = readCheckinState();
      delete state.confirmed[key];
      writeCheckinState(state);
      S.checkin.message = "已从本机签到中心移除入口。";
      S.checkin.error = false;
      renderCheckin();
    } else if (action === "checkin-scan") {
      try {
        const result = await api("/api/scan", "POST", {});
        S.checkin.message = result.started ? "已开始扫描本机 Agent；扫描完成后这里会更新。" : "扫描正在进行中；稍后会自动更新。";
        S.checkin.error = false;
        toast(S.checkin.message);
        await refresh(true);
      } catch (e) {
        S.checkin.message = e.message || "扫描失败";
        S.checkin.error = true;
        renderCheckin();
      }
    } else if (action === "copy") {
      copyText(el.dataset.copy || "");

    } else if (action === "copy-code") {
      const target = document.getElementById(el.dataset.target || "");
      if (target) copyText(target.textContent || "");
    } else if (action === "toggle-key") {
      S.showKey = !S.showKey; renderOverview();
    } else if (action === "provider-filter") {
      S.providerFilter = el.dataset.filter || "all"; renderOverview();
    } else if (action === "provider-layout") {
      S.providerLayout = el.dataset.layout === "list" ? "list" : "grid";
      renderOverview();
    } else if (action === "provider-expand") {
      const providerKey = el.dataset.key || "";
      if (providerKey) S.expandedProviders[providerKey] = !S.expandedProviders[providerKey];
      renderOverview();
    } else if (action === "scan") {
      if (S.scanBusy || (S.data && S.data.autoConnecting)) return;
      S.scanBusy = true;
      renderOverview();
      try {
        const r = await api("/api/scan", "POST", {});
        toast(r.started ? "已开始扫描本机 Agent" : "扫描正在进行中", r.started ? "ok" : "");
        await refresh(true);
      } catch (e) {
        toast(e.message || "扫描失败", "err");
      } finally {
        S.scanBusy = false;
        await refresh(true);
      }
    } else if (action === "go-view") {
      S.view = el.dataset.view || "overview";
      if (S.view === "models") { S.filterProvider = key || "all"; S.modelFilter = "all"; S.queries.models = ""; resetMatches(); }
      closeDrawer(); location.hash = currentPage(); renderAll(); window.scrollTo(0, 0);
      if (S.view === "tasks") refreshTaskHub().then(() => { if (S.view === "tasks") renderTaskHub(); }).catch((e) => { S.taskHub.error = e.message; renderTaskHub(); });
    } else if (action === "open") {
      openDrawer(key, "plan");
    } else if (action === "close-drawer") {
      closeDrawer();
    } else if (action === "drawer-tab") {
      S.drawerTab = el.dataset.tab; S.drawerDirty = false; renderDrawer(true);
    } else if (action === "manual") {
      openDrawer(key, "manual");
    } else if (action === "open-login") {
      await openLoginCenter(key);
    } else if (action === "close-login") {
      stopLoginPolling(); closeModal();
    } else if (action === "login-launch") {
      try {
        const r = await api("/api/providers/" + encodeURIComponent(key) + "/login-launch", "POST", {});
        if (S.login) S.login.message = r.message || "";
        renderLoginModal();
        toast(r.message || (r.launched ? "已唤起官方登录" : "登录方式已写入页面"), r.launched ? "ok" : "");
      } catch (e) { toast(e.message || "唤起失败", "err"); }
    } else if (action === "login-check") {
      await checkLoginNow(key);
    } else if (action === "connect") {
      await withBusy(key, async () => {
        await api("/api/providers/" + encodeURIComponent(key) + "/connect", "POST", { mode: "auto" });
        const p = providerByKey(key);
        toast((p && p.name ? p.name : key) + " 已读取登录信息");
      });
    } else if (action === "refresh") {
      await withBusy(key, async () => {
        await api("/api/providers/" + encodeURIComponent(key) + "/refresh", "POST", {});
        toast("已刷新");
      });
    } else if (action === "disconnect") {
      await withBusy(key, async () => {
        await api("/api/providers/" + encodeURIComponent(key) + "/disconnect", "POST", {});
        toast("已断开");
      });
    } else if (action === "delete-custom") {
      const target = providerByKey(key);
      const label = target && target.name ? target.name : key;
      if (!confirm("确定删除服务「" + label + "」吗？\n\n会同时移除它的模型、已保存的 API Key，以及统一调用顺序和对外可见里的引用。")) return;
      await withBusy(key, async () => {
        await api("/api/providers/" + encodeURIComponent(key), "DELETE");
        if (S.data && S.data.models) S.data.models = S.data.models.filter((m) => m.provider !== key);
        if (S.data && S.data.providers) S.data.providers = S.data.providers.filter((p) => p.key !== key);
        if (S.drawerKey === key) closeDrawer();
        renderAll();
        await refresh(true);
        toast("已删除服务「" + label + "」");
      });
    } else if (action === "choose") {
      await withBusy(key, async () => {
        const picked = await api("/api/pick-file", "POST", { title: "选择应用程序" });
        if (!picked.path) { toast("没有选择文件"); return; }
        await api("/api/providers/" + encodeURIComponent(key) + "/connect", "POST", { mode: "auto", appPath: picked.path });
        toast("已保存应用路径并读取登录信息");
      });
    } else if (action === "browse-path") {
      try {
        const picked = await api("/api/pick-file", "POST", { title: "选择应用程序" });
        const input = document.getElementById(el.dataset.target || "f-appPath");
        if (picked.path && input) { input.value = picked.path; S.drawerDirty = true; }
      } catch (e) { toast(e.message, "err"); }
    } else if (action === "auto-mode") {
      const key2 = el.dataset.key;
      await withBusy(key2, async () => {
        await api("/api/providers/" + encodeURIComponent(key2) + "/connect", "POST", { mode: "auto" });
        S.drawerTab = "plan"; S.drawerDirty = false;
        toast("已恢复自动读取");
      });
    } else if (action === "save-manual") {
      const val = (id) => { const node = document.getElementById(id); return node ? node.value.trim() : ""; };
      const body = { mode: "manual", token: val("f-token"), baseUrl: val("f-baseUrl"), modelIds: val("f-modelIds") };
      ["f-appPath", "f-apiUrl", "f-platformUrl", "f-uid", "f-jwt", "f-name", "f-authHeader", "f-protocol", "f-cliPath"].forEach((id) => {
        const v = val(id); if (v) body[id.replace("f-", "")] = v;
      });
      const provider = providerByKey(key);
      if ($("#f-authPrefix")) body.authPrefix = $("#f-authPrefix").value;
      if ($("#f-codexCompat")) body.codexCompat = $("#f-codexCompat").checked;
      const localNoKey = provider && provider.family === "local";
      const cliNoKey = provider && provider.family === "qoder" && !!body.cliPath;
      if (!body.token && !localNoKey && !cliNoKey && !(provider && provider.status === "connected")) {
        toast("请填写登录令牌 / API Key", "err"); return;
      }
      await withBusy(key, async () => {
        await api("/api/providers/" + encodeURIComponent(key) + "/connect", "POST", body);
        for (const id of S.checks.keys()) if (id.startsWith(key + "/")) S.checks.delete(id);
        S.drawerTab = "plan"; S.drawerDirty = false;
        toast("已保存并连接");
      });
    } else if (action === "save-manual-models") {
      const node = document.getElementById("d-manualModels");
      const ids = node ? node.value.trim() : "";
      if (!ids) { toast("请填写模型 ID"); return; }
      await withBusy(key, async () => {
        await api("/api/providers/" + encodeURIComponent(key) + "/manual-models", "POST", { modelIds: ids });
        toast("已追加模型");
      });
    } else if (action === "toggle-model") {
      const modelId = el.dataset.model;
      const enabled = el.dataset.enabled === "1";
      try {
        await api("/api/providers/" + encodeURIComponent(key) + "/models", "POST", { modelId, enabled });
        await refresh(true);
      } catch (e) { toast(e.message, "err"); }
    } else if (action === "reset-filters") {
      S.queries.models = "";
      S.filterProvider = S.modelFilter = "all";
      resetMatches();
      renderModels();
    } else if (action === "model-layout") {
      const next = el.dataset.layout === "grid" ? "grid" : "list";
      if (S.modelLayout !== next) {
        S.modelLayout = next;
        // 切换视图时只确保已经展开的分组立即重绘为卡片/列表；没有展开的分组保持用户的选择。
      }
      renderModels();
    } else if (action === "toggle-free-filter") {
      const flag = el.dataset.flag;
      if (!flag) return;
      S[flag] = !S[flag];
      if (flag === "modelFreeOnly" && S.view === "models" && S.modelFreeOnly) {
        setGroupsOpen(agentGroups(modelCatalog().filtered).map((g) => g.key), true);
      }
      if (flag === "drawerFreeOnly") {
        filterDrawerModels();
        return;
      }
      renderView();
    } else if (action === "logs-columns") {
      S.logColsOpen = !S.logColsOpen;
      renderLogs();
    } else if (action === "logs-columns-all") {
      S.logCols = LOG_COLUMNS.map((c) => c.id); saveLogCols(); renderLogs();
    } else if (action === "logs-columns-reset") {
      S.logCols = LOG_DEFAULT_COLS.slice(); saveLogCols(); renderLogs();
    } else if (action === "log-col-toggle") {
      const col = el.dataset.col;
      if (!col) return;
      const set = new Set(S.logCols);
      if (el.checked) set.add(col); else set.delete(col);
      S.logCols = LOG_COLUMNS.filter((c) => set.has(c.id)).map((c) => c.id);
      saveLogCols();
      renderLogs();
    } else if (action === "toggle-model-details") {
      const modelId = el.dataset.modelId || "";
      if (modelId) S.expandedModels[modelId] = !S.expandedModels[modelId];
      renderView();
    } else if (action === "guide-tab") {
      S.guideTab = el.dataset.tab; renderGuide();
    } else if (action === "pg-chip") {
      S.pg.prompt = el.dataset.text; renderPlayground();
    } else if (action === "pg-toggle") {
      const root = $("#viewRoot");
      const scroll = root ? root.scrollTop : 0;
      S.pg.menuOpen = !S.pg.menuOpen; renderPlayground(); if (root) root.scrollTop = scroll; const trigger = $(".agent-picker .model-picker-trigger"); if (trigger) trigger.focus({preventScroll:true});
    } else if (action === "pg-agent") {
      const key = el.dataset.provider || "";
      const list = directModels().filter((m) => m.provider === key);
      if (list.length) S.pg.model = list[0].publicId;
      S.pg.provider = key;
      S.pg.menuOpen = false;
      S.pg.modelsOpen = true;
      S.queries.playground = "";
      renderPlayground();
      $("#pgSearch")?.focus();
    } else if (action.startsWith("expose-")) {
      await updateExposure(action, el);
    } else if (action === "pg-toggle-free") {
      const current = ((S.data && S.data.routing && S.data.routing.policy) || {}).freeRouting !== false;
      try {
        await api("/api/routing", "POST", { freeRouting: !current });
        await refresh(true);
        renderPlayground();
        toast(!current ? "已开启优先免费" : "已关闭优先免费");
      } catch (e) { toast(e.message, "err"); }
    } else if (action === "pg-free") {
      const root = $("#viewRoot");
      const scroll = root ? root.scrollTop : 0;
      S.queries.playground = "";
      S.pg.model = "free";
      S.pg.modelsOpen = false;
      renderPlayground();
      if (root) root.scrollTop = scroll;
    } else if (action === "pg-toggle-model") {
      if (!S.pg.provider) { toast("请先选择 Agent", "err"); return; }
      const root = $("#viewRoot");
      const scroll = root ? root.scrollTop : 0;
      S.pg.modelsOpen = !S.pg.modelsOpen;
      S.queries.playground = "";
      renderPlayground();
      if (root) root.scrollTop = scroll;
      $("#pgSearch")?.focus();
    } else if (action === "pg-select") {
      S.queries.playground = "";
      S.pg.model = el.dataset.modelId || "";
      S.pg.menuOpen = false;
      S.pg.modelsOpen = false;
      const root = $("#viewRoot");
      const scroll = root ? root.scrollTop : 0;
      renderPlayground();
      if (root) root.scrollTop = scroll;
      const trigger = $(".model-picker-second .model-picker-trigger");
      if (trigger) trigger.focus();
    } else if (action === "pg-run") {
      await runPlayground();
    } else if (action === "codex-apply") {
      const model = S.guideModel;
      if (!model || (model !== "free" && !directModels().some((m) => m.publicId === model))) { toast("请先选择模型", "err"); return; }
      try {
        const r = await api("/api/codex/apply", "POST", { model });
        toast("已配置 Codex，请重启 Codex");
        await refresh(true);
        if (r.backupPath) console.log("codex backup", r.backupPath);
      } catch (e) { toast(e.message, "err"); }
    } else if (action === "codex-restore") {
      try {
        const r = await api("/api/codex/restore", "POST", {});
        toast(r.restored ? "已还原 Codex 原配置" : "没有需要还原的配置");
        await refresh(true);
      } catch (e) { toast(e.message, "err"); }
    } else if (action === "toggle-free-routing") {
      const current = ((S.data && S.data.routing && S.data.routing.policy) || {}).freeRouting !== false;
      try { await api("/api/routing", "POST", { freeRouting: !current }); await refresh(true); toast(!current ? "已开启优先免费" : "已关闭优先免费"); } catch (e) { toast(e.message, "err"); }
    } else if (action === "save-routing") {
      const val = (id) => !!(document.getElementById(id) || {}).checked;
      try {
        await api("/api/routing", "POST", { enabled: val("routeEnabled"), preferFree: val("routeFree"), freeRouting: val("routeFree"), allowPaidFallback: val("routePaid") });
        await refresh(true); toast("路由设置已保存");
      } catch (e) { toast(e.message, "err"); }
    } else if (action === "refresh-routing") {
      try { const r = await api("/api/routing/refresh", "POST", {}); await refresh(true); toast("已同步 " + (r.refreshed || []).length + " 个 Agent"); } catch (e) { toast(e.message, "err"); }
    } else if (action === "reset-routing") {
      try { await api("/api/routing/reset", "POST", {}); await refresh(true); toast("路由记录已清空"); } catch (e) { toast(e.message, "err"); }
    } else if (action === "logs-refresh") {
      await refresh(true); toast("已刷新");
    } else if (action === "logs-clear") {
      try { await api("/api/logs/clear", "POST", {}); await refresh(true); toast("日志已清空"); } catch (e) { toast(e.message, "err"); }
    } else if (action === "add-custom") {
      customModal();
    } else if (action === "close-modal") {
      stopLoginPolling(); closeModal();
    } else if (action === "save-custom") {
      const val = (id) => { const node = document.getElementById(id); return node ? node.value.trim() : ""; };
      const body = { name: val("m-name"), baseUrl: val("m-baseUrl"), protocol: val("m-protocol"), token: val("m-token"), modelIds: val("m-modelIds"), authHeader: val("m-authHeader") || "Authorization", authPrefix: document.getElementById("m-authPrefix").value, dynamic: !!(document.getElementById("m-dynamic") || {}).checked, codexCompat: !!($("#m-codexCompat") || {}).checked };
      if (!body.baseUrl) { toast("请填写 API 地址", "err"); return; }
      if (!body.token) { toast("请填写 API Key", "err"); return; }
      const btn = el; btn.classList.add("busy"); btn.disabled = true;
      try {
        const r = await api("/api/providers", "POST", body);
        closeModal(); await refresh(true);
        openDrawer(r.key, "plan");
        toast("自定义服务已添加");
      } catch (e) {
        toast(e.message, "err"); btn.classList.remove("busy"); btn.disabled = false;
      }
    }
  }

  async function runTaskHub() {
    const hub = S.taskHub;
    if (hub.busy) return;
    const node = $("#taskPrompt");
    const prompt = (node ? node.value : hub.prompt).trim();
    hub.prompt = node ? node.value : hub.prompt;
    if (!prompt) { toast("请先写下要完成的任务。", "err"); return; }
    const body = {prompt, workflow: hub.workflow, costPolicy: hub.costPolicy};
    if (hub.costPolicy === "selected") {
      if (hub.workflow === "single") body.model = hub.model;
      else body.steps = hub.roles.map((step) => ({role: step.role, model: step.model}));
    }
    hub.busy = true;
    hub.error = "";
    renderTaskHub();
    try {
      const result = await api("/api/tasks", "POST", body);
      hub.focusedId = result.task.id;
      await refreshTaskHub(result.task.id);
      toast("任务已提交；每一步会在完成后显示实际模型与结果。");
    } catch (e) {
      hub.error = e.message || "任务提交失败";
    } finally {
      hub.busy = false;
      if (S.view === "tasks") renderTaskHub();
    }
  }

  async function runPlayground() {
    if (S.pg.busy) return;
    if (!S.pg.model) { toast("请选择模型", "err"); return; }
    if (!S.pg.prompt.trim()) { toast("请输入测试内容", "err"); return; }
    const model = S.pg.model;
    if (model !== "free" && !directModels().some((m) => m.publicId === model)) { toast("模型已不可用，请重新选择", "err"); return; }
    S.pg.busy = true; S.pg.error = ""; S.pg.result = null; renderPlayground();
    try {
      const r = await api("/api/playground", "POST", { model, prompt: S.pg.prompt });
      S.pg.result = r;
    } catch (e) {
      S.pg.error = e.message || "测试失败";
    } finally {
      S.pg.busy = false;
      renderPlayground();
      refresh(true);
    }
  }

  function renderAll() {
    renderRail();
    renderView();
    if (S.drawerKey) renderDrawer(false);
  }

  // 统一包装所有页面级渲染函数：无论从哪里调用（轮询、按钮、输入、筛选），都保留所有滚动容器的位置与焦点。
  renderOverview = (function (orig) { return function (...args) { return withScrollPreserved(() => orig.apply(this, args)); }; })(renderOverview);
  renderModels = (function (orig) { return function (...args) { return withScrollPreserved(() => orig.apply(this, args)); }; })(renderModels);
  renderExpose = (function (orig) { return function (...args) { return withScrollPreserved(() => orig.apply(this, args)); }; })(renderExpose);
  renderFreeModels = (function (orig) { return function (...args) { return withScrollPreserved(() => orig.apply(this, args)); }; })(renderFreeModels);
  renderPlayground = (function (orig) { return function (...args) { return withScrollPreserved(() => orig.apply(this, args)); }; })(renderPlayground);
  renderGuide = (function (orig) { return function (...args) { return withScrollPreserved(() => orig.apply(this, args)); }; })(renderGuide);
  renderLogs = (function (orig) { return function (...args) { return withScrollPreserved(() => orig.apply(this, args)); }; })(renderLogs);
  renderCheckin = (function (orig) { return function (...args) { return withScrollPreserved(() => orig.apply(this, args)); }; })(renderCheckin);
  renderTaskHub = (function (orig) { return function (...args) { return withScrollPreserved(() => orig.apply(this, args)); }; })(renderTaskHub);
  renderView = (function (orig) { return function (...args) { return withScrollPreserved(() => orig.apply(this, args)); }; })(renderView);
  renderAll = (function (orig) { return function (...args) { return withScrollPreserved(() => orig.apply(this, args)); }; })(renderAll);

  // ------------------------------------------------------------ 绑定
  function commitChainPosition(input) {
    const index = Number(input.dataset.index);
    const count = S.chainDraft.length;
    const raw = input.value.trim();
    const target = Math.max(1, Math.min(count, Math.floor(Number(raw) || 0)));
    if (!raw || !Number.isFinite(Number(raw))) {
      input.value = String(index + 1);
      return;
    }
    input.value = String(target);
    if (!moveChainItem(index, target - 1)) {
      // 未移动时也触发一次重绘，让输入框回到规范位置
      renderExpose();
    }
  }

  function bindChainDrag() {
    let drag = null;
    const clearMarkers = () => {
      $$(".chain-row.drop-before, .chain-row.drop-after, .chain-row.is-dragging").forEach((row) => {
        row.classList.remove("drop-before", "drop-after", "is-dragging");
      });
    };
    const targetFromPoint = (x, y) => {
      const rows = $$(".chain-list .chain-row");
      if (!rows.length) return null;
      const el = document.elementFromPoint(x, y);
      const hitRow = el && el.closest && el.closest(".chain-row");
      if (hitRow && hitRow.parentElement.classList.contains("chain-list")) {
        const idx = Number(hitRow.dataset.index);
        const rect = hitRow.getBoundingClientRect();
        const after = y > rect.top + rect.height / 2;
        return {index: after ? idx + 1 : idx, markerRow: hitRow, after};
      }
      const first = rows[0].getBoundingClientRect();
      const last = rows[rows.length - 1].getBoundingClientRect();
      if (y < first.top) return {index: 0, markerRow: rows[0], after: false};
      if (y > last.bottom) return {index: rows.length, markerRow: rows[rows.length - 1], after: true};
      // 鼠标落在列表行之间缝隙或横向边缘时，按纵向距离找最近行
      let best = null, bestDist = Infinity;
      rows.forEach((row) => {
        const r = row.getBoundingClientRect();
        const dy = y < r.top ? r.top - y : (y > r.bottom ? y - r.bottom : 0);
        if (dy < bestDist) { bestDist = dy; best = row; }
      });
      const idx = Number(best.dataset.index);
      const r = best.getBoundingClientRect();
      const after = y > r.top + r.height / 2;
      return {index: after ? idx + 1 : idx, markerRow: best, after};
    };
    document.addEventListener("pointerdown", (ev) => {
      const handle = ev.target.closest && ev.target.closest(".chain-drag-handle");
      if (!handle || S.chainBusy || ev.button !== 0) return;
      ev.preventDefault();
      drag = {index: Number(handle.dataset.index), x: ev.clientX, y: ev.clientY, active: false, target: null};
    });
    document.addEventListener("pointermove", (ev) => {
      if (!drag) return;
      drag.x = ev.clientX;
      drag.y = ev.clientY;
      if (!drag.active) {
        drag.active = true;
        document.body.classList.add("chain-drag-active");
        $('.chain-row[data-index="' + drag.index + '"]')?.classList.add("is-dragging");
      }
      const list = $(".chain-list");
      if (list) {
        const rect = list.getBoundingClientRect();
        if (ev.clientY < rect.top + 36) list.scrollTop -= 12;
        else if (ev.clientY > rect.bottom - 36) list.scrollTop += 12;
      }
      drag.target = targetFromPoint(ev.clientX, ev.clientY);
      $$(".chain-row.drop-before, .chain-row.drop-after").forEach((row) => row.classList.remove("drop-before", "drop-after"));
      if (drag.target && drag.target.markerRow) {
        drag.target.markerRow.classList.add(drag.target.after ? "drop-after" : "drop-before");
      }
      if (ev.cancelable) ev.preventDefault();
    }, {passive: false});
    const finish = (cancelled) => {
      if (!drag) return;
      const current = drag;
      drag = null;
      document.body.classList.remove("chain-drag-active");
      clearMarkers();
      if (cancelled || !current.active || !current.target) return;
      let to = current.target.index;
      if (to > current.index) to -= 1;
      to = Math.max(0, Math.min(S.chainDraft.length - 1, to));
      if (moveChainItem(current.index, to)) {
        $('.chain-row[data-index="' + to + '"]')?.scrollIntoView({block: "nearest"});
      }
    };
    document.addEventListener("pointerup", () => finish(false));
    document.addEventListener("pointercancel", () => finish(true));
  }

  function bind() {
    document.addEventListener("click", (ev) => {
      if (S.pg.menuOpen && !ev.target.closest(".agent-picker")) {
        S.pg.menuOpen = false;
        const picker = $(".agent-picker");
        if (picker) {
          picker.classList.remove("open");
          const menu = picker.querySelector(".model-picker-menu");
          if (menu) menu.remove();
          const trigger = picker.querySelector(".model-picker-trigger");
          if (trigger) trigger.setAttribute("aria-expanded", "false");
        }
      }
      const nav = ev.target.closest(".nav-item");
      if (nav) {
        S.view = nav.dataset.view;
        closeDrawer(); location.hash = currentPage();
        renderAll();
        if (S.view === "tasks") refreshTaskHub().then(() => { if (S.view === "tasks") renderTaskHub(); }).catch((e) => { S.taskHub.error = e.message; renderTaskHub(); });
        requestAnimationFrame(() => { const root = $("#viewRoot"); if (root) root.scrollTop = S.viewScroll[currentPage()] || 0; });
        return;
      }
      const el = ev.target.closest("[data-action]");
      if (el && el.dataset.action !== "expose-toggle") {
        ev.preventDefault();
        onAction(el.dataset.action, el).catch((e) => toast(e.message || "操作失败", "err"));
      }
    });
    document.addEventListener("input", (ev) => {
      const t = ev.target;
      if (t.id === "providerSearch" || t.dataset.modelSearch) {
        if (ev.isComposing) return;
        const selection = [t.selectionStart, t.selectionEnd];
        if (t.dataset.modelSearch) {
          S.queries[t.dataset.modelSearch] = t.value;
          if (t.id === "drawerSearch") {
            filterDrawerModels();
            return;
          }
          if (t.id === "chainSearch") S.chainScroll.options = 0;
          resetMatches();
          renderView();
        } else {
          S.providerQuery = t.value;
          renderOverview();
        }
        const input = document.getElementById(t.id);
        if (input) { input.focus({preventScroll: true}); if (selection[0] != null) input.setSelectionRange(...selection); }
      }
      else if (t.id === "pgPrompt") { S.pg.prompt = t.value; }
      else if (t.id === "taskPrompt") { S.taskHub.prompt = t.value; }
      else if (t.closest && t.closest("#drawer") && S.drawerTab === "manual") { S.drawerDirty = true; }
    });
    document.addEventListener("compositionend", (ev) => { if (ev.target.id === "providerSearch" || ev.target.dataset.modelSearch) ev.target.dispatchEvent(new Event("input", {bubbles: true})); });
    document.addEventListener("change", (ev) => {
      const t = ev.target;
      if (t && t.dataset && t.dataset.action === "chain-pos-input") {
        commitChainPosition(t);
        return;
      }
      if (t && t.dataset && t.dataset.action === "expose-toggle") {
        onAction("expose-toggle", t).catch((e) => toast(e.message || "保存失败", "err"));
        return;
      }
      if (t.id === "modelAgent") { S.filterProvider = t.value; resetMatches(); renderView(); }
      else if (t.id === "modelFilter") { S.modelFilter = t.value; resetMatches(); renderView(); }
      else if (t.id === "guideModelSel") { S.guideModel = t.value; S.queries.guide = ""; renderGuide(); }
      else if (t.id === "taskWorkflow") { S.taskHub.workflow = t.value; renderTaskHub(); }
      else if (t.id === "taskCostPolicy") { S.taskHub.costPolicy = t.value; renderTaskHub(); }
      else if (t.id === "taskModel") { S.taskHub.model = t.value; }
      else if (t.dataset && t.dataset.taskRole != null) {
        const index = Number(t.dataset.taskRole);
        if (S.taskHub.roles[index]) S.taskHub.roles[index].model = t.value;
      }
    });
    bindChainDrag();
    $("#scrim").addEventListener("click", closeDrawer);
    $("#modalWrap").addEventListener("click", (ev) => { if (ev.target.id === "modalWrap") closeModal(); });
    // 不再拦截滚轮：内部滚动框滚到底后让浏览器自然把滚动传给外层页面（消除双层滚动卡顿）。
    // 滚轮接力：内部滚动框触底/触顶后继续滚轮，直接把滚动量交给外层 #viewRoot（并阻止外层已到头时的回弹链）。
    document.addEventListener("wheel", (ev) => {
      if (!ev.deltaY || ev.ctrlKey || ev.metaKey || !ev.cancelable) return;
      if (ev.target.closest && (ev.target.closest(".modal-wrap.show") || ev.target.closest("#drawer.show"))) return;
      const root = $("#viewRoot");
      if (!root || !root.contains(ev.target)) return;
      const canMore = (el) => {
        if (!(el instanceof HTMLElement)) return false;
        const oy = window.getComputedStyle(el).overflowY;
        if (oy !== "auto" && oy !== "scroll") return false;
        if (el.scrollHeight <= el.clientHeight + 1) return false;
        return ev.deltaY > 0 ? el.scrollTop + el.clientHeight < el.scrollHeight - 1 : el.scrollTop > 0;
      };
      let node = ev.target, inner = null;
      while (node && node !== root && node !== document.body) {
        if (canMore(node)) { inner = node; break; }
        node = node.parentElement;
      }
      // 鼠标在一个“内部滚动框”上，且该内部框此刻已滚不动（到底或到顶）：
      // 直接把滚轮增量转给 #viewRoot，避免浏览器对嵌套容器滚轮接力判定不一致。
      const inInnerScroller = node !== root && ev.target !== root && (() => {
        let n = ev.target;
        while (n && n !== root && n !== document.body) {
          if (n instanceof HTMLElement) {
            const oy = window.getComputedStyle(n).overflowY;
            if ((oy === "auto" || oy === "scroll") && n.scrollHeight > n.clientHeight + 1) return true;
          }
          n = n.parentElement;
        }
        return false;
      })();
      if (inInnerScroller && !inner) {
        ev.preventDefault();
        root.scrollTop += ev.deltaY;
      }
    }, { passive: false });
    $("#viewRoot").addEventListener("scroll", () => { if (S.view) S.viewScroll[currentPage()] = $("#viewRoot").scrollTop; }, {passive: true});
    document.addEventListener("keydown", (ev) => {
      if (ev.target && ev.target.dataset && ev.target.dataset.action === "chain-pos-input") {
        if (ev.key === "Enter" && !ev.isComposing) { ev.preventDefault(); ev.target.blur(); }
        else if (ev.key === "Escape") { ev.preventDefault(); ev.target.value = String(Number(ev.target.dataset.index) + 1); ev.target.blur(); }
        return;
      }
      if (ev.target.id === "pgSearch" && ev.key === "Enter" && !ev.isComposing) {
        $(".model-selection-panel .picker-option")?.click();
        return;
      }
      if (ev.key === "Escape" && S.view === "playground" && S.pg.modelsOpen && !S.pg.menuOpen) {
        ev.preventDefault(); S.pg.modelsOpen = false; renderPlayground();
        $(".model-picker-second .model-picker-trigger")?.focus();
        return;
      }
      if (ev.key === "Escape") { if (S.pg.menuOpen) { ev.preventDefault(); S.pg.menuOpen = false; renderPlayground(); const trigger = $(".model-picker-trigger"); if (trigger) trigger.focus(); } else if (S.modal) closeModal(); else closeDrawer(); }
    });
    $("#copyBaseBtn").addEventListener("click", () => copyText((gateway().baseUrl) || "", "API 地址已复制"));
    $("#goGuideBtn").addEventListener("click", () => { S.view = "guide"; closeDrawer(); renderAll(); });
  }

  const hashParts = (location.hash || "").replace("#", "").split("&");
  if (PAGE_META[hashParts[0]]) S.view = hashParts[0];
  let pendingDrawer = null, pendingTab = null;
  hashParts.slice(1).forEach((kv) => {
    const pair = kv.split("=");
    if (pair[0] === "drawer") pendingDrawer = decodeURIComponent(pair[1] || "");
    if (pair[0] === "tab") pendingTab = decodeURIComponent(pair[1] || "");
  });
  if (S.view === "expose" && !pendingDrawer && pendingTab === "order") S.exposeTab = "order";
  bind();
  refresh(false).then(() => {
    if (pendingDrawer && providerByKey(pendingDrawer)) openDrawer(pendingDrawer, pendingTab || "plan");
  });
  setInterval(() => { if (document.visibilityState === "visible") refresh(true, true); }, 2500);
})();
