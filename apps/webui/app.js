(function () {
  "use strict";

  var S = null;
  var MESSAGES = [];
  var PACKETS = [];
  var ADVERTS = [];
  var TRACES = [];
  var PATH_DISC = [];
  var sessionToken = "";
  var authRequired = false;
  var authenticated = false;
  var appActive = false;
  var storageId = "";
  var lastEventSeq = 0;
  var sseAbort = null;
  var sseConnected = false;
  var sseRetryTimer = null;
  var pollTick = 0;
  var pollTimer = null;
  var stateTimer = null;
  var rebooting = false;
  var rebootTimers = [];
  var dialogSubmit = null;
  var commandItems = [];
  var commandActive = 0;
  var decoder = window.TextDecoder ? new TextDecoder() : null;
  var encoder = window.TextEncoder ? new TextEncoder() : null;

  var local = {
    messages: [],
    packets: [],
    seen: {},
    drafts: {},
    favorites: [],
    muted: [],
    nodeId: "",
    lastConvKey: "",
    theme: "system",
    wizardDismissed: false
  };

  var ui = {
    page: "home",
    sub: "",
    networkTab: "contacts",
    configTab: "radio",
    convKey: "",
    convSearch: "",
    chatFilter: "",
    contactSearch: "",
    contactPub: "",
    pktSearch: "",
    pktType: "",
    pktRoute: "",
    pktPaused: false,
    selectedPacket: "",
    traceHops: "",
    traceHash: "1",
    traceSentPath: "",
    base: {},
    radioNodeId: null,
    radioBaseline: null,
    repeaterBaseline: null,
    radioValues: null,
    repeaterValues: null,
    rebootNotes: [],
    mobileChat: false,
    termOutputs: {},
    activeHash: "#/home",
    ignoreNextHash: false,
    pendingChatOpen: false
  };

  var ICONS = {
    home: '<path d="M3 10.5 12 3l9 7.5"/><path d="M5 9.5V21h14V9.5"/><path d="M9 21v-7h6v7"/>',
    network: '<circle cx="12" cy="5" r="2.2"/><circle cx="5" cy="18" r="2.2"/><circle cx="19" cy="18" r="2.2"/><path d="M12 7.2 6.5 16M12 7.2l5.5 8.8M7.2 18h9.6"/>',
    message: '<path d="M21 12a8 8 0 0 1-8 8H4l2.2-3.2A8 8 0 1 1 21 12Z"/>',
    activity: '<path d="M3 12h4l2.5-7 5 14 2.5-7h4"/>',
    sliders: '<path d="M4 6h10M18 6h2M4 12h2M10 12h10M4 18h7M15 18h5"/><circle cx="16" cy="6" r="2"/><circle cx="8" cy="12" r="2"/><circle cx="13" cy="18" r="2"/>',
    exit: '<path d="M10 4H5v16h5"/><path d="M14 8l4 4-4 4"/><path d="M18 12H9"/>',
    search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.6-3.6"/>',
    user: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
    shield: '<path d="M12 3 4.5 6v6c0 4.4 3 7.7 7.5 9 4.5-1.3 7.5-4.6 7.5-9V6L12 3Z"/><path d="m9 12 2 2 4-4"/>',
    logout: '<path d="M10 4H5v16h5"/><path d="m15 8 4 4-4 4"/><path d="M19 12H9"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    refresh: '<path d="M20 11a8 8 0 1 0-2.3 6.7"/><path d="M20 4v7h-7"/>',
    copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1"/>',
    check: '<path d="m5 12 4.5 4.5L19 7"/>',
    "chevron-right": '<path d="m9 5 7 7-7 7"/>',
    "chevron-down": '<path d="m5 9 7 7 7-7"/>',
    x: '<path d="M5 5l14 14M19 5 5 19"/>',
    "alert-triangle": '<path d="M12 3 2.5 20h19L12 3Z"/><path d="M12 9v5M12 17.2v.2"/>',
    "alert-circle": '<circle cx="12" cy="12" r="9"/><path d="M12 7v6M12 16.5v.2"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5v.2"/>',
    download: '<path d="M12 3v12"/><path d="m7 10 5 5 5-5"/><path d="M4 20h16"/>',
    upload: '<path d="M12 16V4"/><path d="m7 9 5-5 5 5"/><path d="M4 20h16"/>',
    trash: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6"/>',
    power: '<path d="M12 3v9"/><path d="M6.3 6.3a8 8 0 1 0 11.4 0"/>',
    radio: '<circle cx="12" cy="12" r="2"/><path d="M8.5 8.5a5 5 0 0 0 0 7M15.5 8.5a5 5 0 0 1 0 7M5.5 5.5a9.2 9.2 0 0 0 0 13M18.5 5.5a9.2 9.2 0 0 1 0 13"/>',
    wifi: '<path d="M3.5 9a13 13 0 0 1 17 0M6.5 12.5a8.5 8.5 0 0 1 11 0M9.5 16a4 4 0 0 1 5 0"/><circle cx="12" cy="19" r="1"/>',
    edit: '<path d="M4 20h4l11-11-4-4L4 16v4Z"/><path d="m13.5 6.5 4 4"/>',
    send: '<path d="m3 11 18-8-7 18-3-7-8-3Z"/><path d="m11 14 10-11"/>',
    "arrow-left": '<path d="M19 12H5M11 6l-6 6 6 6"/>',
    terminal: '<path d="m4 7 5 5-5 5M11 17h9"/>',
    eye: '<path d="M2 12s3.6-6.5 10-6.5S22 12 22 12s-3.6 6.5-10 6.5S2 12 2 12Z"/><circle cx="12" cy="12" r="2.8"/>',
    "eye-off": '<path d="M3 3l18 18M10.6 6a11 11 0 0 1 1.4-.5c6.4 0 10 6.5 10 6.5a18 18 0 0 1-3 3.8M6.3 6.4A17 17 0 0 0 2 12s3.6 6.5 10 6.5a11 11 0 0 0 3.2-.5"/><path d="M9.9 9.9a3 3 0 0 0 4.2 4.2"/>',
    bell: '<path d="M18 9a6 6 0 0 0-12 0c0 6-2.5 7-2.5 7h17S18 15 18 9Z"/><path d="M10 20a2.2 2.2 0 0 0 4 0"/>',
    star: '<path d="m12 3 2.8 5.8 6.2.9-4.5 4.4 1 6.2-5.5-3-5.5 3 1-6.2L3 9.7l6.2-.9L12 3Z"/>',
    lock: '<rect x="4.5" y="10" width="15" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.5 2"/>',
    "map-pin": '<path d="M12 21s7-6.2 7-11a7 7 0 1 0-14 0c0 4.8 7 11 7 11Z"/><circle cx="12" cy="10" r="2.5"/>',
    compass: '<circle cx="12" cy="12" r="9"/><path d="m15.5 8.5-2 5-5 2 2-5 5-2Z"/>',
    route: '<circle cx="6" cy="18" r="2"/><circle cx="18" cy="6" r="2"/><path d="M8 18h5a3.5 3.5 0 0 0 0-7H9a3.5 3.5 0 0 1 0-7h7"/>',
    inbox: '<path d="M4 4h16v16H4z"/><path d="M4 13h5l1.5 3h3l1.5-3h5"/>',
    database: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v7c0 1.7 3.6 3 8 3s8-1.3 8-3V5M4 12v7c0 1.7 3.6 3 8 3s8-1.3 8-3v-7"/>',
    save: '<path d="M4 4h13l3 3v13H4V4Z"/><path d="M8 4v6h8V4M8 20v-6h8v6"/>',
    undo: '<path d="M9 7 4 12l5 5"/><path d="M4 12h10a6 6 0 0 1 0 12h-2"/>',
    "arrow-up-right": '<path d="M7 17 17 7M9 7h8v8"/>',
    pause: '<path d="M9 5v14M15 5v14"/>',
    play: '<path d="m7 4 13 8-13 8V4Z"/>',
    signal: '<path d="M4 20V10M9 20V4M14 20v-7M19 20V8"/>',
    "message-square": '<path d="M4 4h16v12H9l-5 4V4Z"/>',
    "check-circle": '<circle cx="12" cy="12" r="9"/><path d="m8 12 2.5 2.5L16 9"/>',
    "x-circle": '<circle cx="12" cy="12" r="9"/><path d="m9 9 6 6M15 9l-6 6"/>',
    key: '<circle cx="8" cy="15" r="4"/><path d="m11 12 9-9M16 7l3 3M14 9l2 2"/>',
    layers: '<path d="m12 3 9 5-9 5-9-5 9-5Z"/><path d="m3 12 9 5 9-5M3 16l9 5 9-5"/>',
    cpu: '<rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/>',
    settings: '<circle cx="12" cy="12" r="3"/><path d="M19 12a7 7 0 0 0-.1-1.2l2-1.5-2-3.4-2.3.9a7 7 0 0 0-2-1.2L14.2 3h-4.4l-.4 2.6a7 7 0 0 0-2 1.2l-2.3-.9-2 3.4 2 1.5A7 7 0 0 0 5 12c0 .4 0 .8.1 1.2l-2 1.5 2 3.4 2.3-.9a7 7 0 0 0 2 1.2l.4 2.6h4.4l.4-2.6a7 7 0 0 0 2-1.2l2.3.9 2-3.4-2-1.5c.1-.4.1-.8.1-1.2Z"/>'
  };

  function $(id) { return document.getElementById(id); }
  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (ch) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch];
    });
  }
  function iconSvg(name) {
    var body = ICONS[name] || ICONS.info;
    return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + body + "</svg>";
  }
  function hydrateIcons(root) {
    var scope = root || document;
    Array.prototype.forEach.call(scope.querySelectorAll("[data-icon]"), function (el) {
      var name = el.getAttribute("data-icon");
      if (el.getAttribute("data-icon-ready") === name) return;
      el.innerHTML = iconSvg(name);
      el.setAttribute("data-icon-ready", name);
    });
  }
  function icon(name, cls) {
    return '<span' + (cls ? ' class="' + cls + '"' : "") + ' data-icon="' + esc(name) + '"></span>';
  }
  function toast(message, isError) {
    var box = $("toasts");
    var el = document.createElement("div");
    el.className = "toast" + (isError ? " error" : "");
    el.innerHTML = icon(isError ? "alert-circle" : "check-circle") + "<span>" + esc(message) + "</span>";
    box.appendChild(el);
    hydrateIcons(el);
    setTimeout(function () {
      el.classList.add("out");
      setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 220);
    }, isError ? 4800 : 3200);
  }
  function byteLen(text) { return encoder ? encoder.encode(String(text || "")).length : String(text || "").length; }
  function fmtUp(seconds) {
    var s = Number(seconds || 0);
    var d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
    if (d) return d + "d " + h + "h";
    if (h) return h + "h " + m + "m";
    return m + "m";
  }
  var dateFormatterCache = {};
  var relativeFormatter = null;
  function localeFormat(ms, options) {
    var date = new Date(Number(ms));
    if (isNaN(date.getTime())) return "";
    try {
      if (typeof Intl !== "undefined" && Intl.DateTimeFormat) {
        var key = JSON.stringify(options);
        if (!dateFormatterCache[key]) dateFormatterCache[key] = new Intl.DateTimeFormat(undefined, options);
        return dateFormatterCache[key].format(date);
      }
    } catch (e) { /* fall through to toLocaleString */ }
    try { return date.toLocaleString(); } catch (e) { return ""; }
  }
  function formatTime(seconds) {
    if (!seconds) return "";
    return localeFormat(Number(seconds) * 1000, { hour: "numeric", minute: "2-digit", second: "2-digit" });
  }
  function formatDateTime(seconds) {
    if (!seconds) return "";
    return localeFormat(Number(seconds) * 1000, { year: "numeric", month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit" });
  }
  function parseDateValue(value) {
    if (!value) return null;
    var d = new Date(value);
    return isNaN(d.getTime()) ? null : d;
  }
  function formatIsoTime(value) {
    var d = parseDateValue(value);
    return d ? localeFormat(d.getTime(), { hour: "numeric", minute: "2-digit", second: "2-digit" }) : "";
  }
  function formatIsoDateTime(value) {
    var d = parseDateValue(value);
    return d ? localeFormat(d.getTime(), { year: "numeric", month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit" }) : "";
  }
  function formatMsTime(value) {
    if (!value) return "";
    var d = new Date(Number(value));
    return isNaN(d.getTime()) ? "" : localeFormat(d.getTime(), { hour: "numeric", minute: "2-digit", second: "2-digit" });
  }
  function fmtAgo(epoch) {
    if (!epoch) return "never";
    var now = Number(S && S.device && S.device.epoch ? S.device.epoch : Date.now() / 1000);
    var s = Math.max(0, Math.floor(now - Number(epoch)));
    var value, unit;
    if (s < 60) { value = s; unit = "second"; }
    else if (s < 3600) { value = Math.floor(s / 60); unit = "minute"; }
    else if (s < 86400) { value = Math.floor(s / 3600); unit = "hour"; }
    else { value = Math.floor(s / 86400); unit = "day"; }
    try {
      if (typeof Intl !== "undefined" && Intl.RelativeTimeFormat) {
        if (!relativeFormatter) relativeFormatter = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
        return relativeFormatter.format(-value, unit);
      }
    } catch (e) { /* fall through */ }
    if (unit === "second") return value + "s ago";
    if (unit === "minute") return value + "m ago";
    if (unit === "hour") return value + "h ago";
    return value + "d ago";
  }
  function clockLabel(epoch) { return formatTime(epoch); }
  function dayLabel(ms) {
    if (!ms) return "";
    return localeFormat(ms, { weekday: "long", year: "numeric", month: "long", day: "numeric" });
  }
  function clockUnsynced(dev) {
    var epoch = Number(dev && dev.epoch || 0);
    return !epoch || epoch < 1577836800;
  }
  function msgMs(m) {
    if (!m) return 0;
    if (m.timestamp_ms) return Number(m.timestamp_ms);
    if (m.timestamp) return Number(m.timestamp) * 1000;
    return 0;
  }
  function shortPub(pub, n) {
    pub = String(pub || "");
    if (!pub) return "pending";
    var size = n || 12;
    return pub.length > size ? pub.slice(0, size) + "..." : pub;
  }
  function avatarFor(name, cls) {
    var text = String(name || "?").replace(/[^A-Za-z0-9]/g, "").slice(0, 2).toUpperCase() || "?";
    var tone = 0;
    for (var i = 0; i < String(name || "").length; i++) tone = (tone + String(name || "").charCodeAt(i)) % 4;
    return '<span class="avatar' + (cls ? " " + cls : "") + (tone ? " c" + (tone + 1) : "") + '">' + esc(text) + "</span>";
  }
  function badge(text, cls) {
    return '<span class="badge' + (cls ? " " + cls : "") + '">' + esc(text) + "</span>";
  }
  function copyText(text, label) {
    function done() { toast((label || "Copied") + " to clipboard"); }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(String(text || "")).then(done, function () { toast(String(text || ""), true); });
    } else {
      try {
        var ta = document.createElement("textarea");
        ta.value = String(text || "");
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        ta.remove();
        done();
      } catch (e) { toast(String(text || "")); }
    }
  }
  function ipOf(wifi) {
    if (!wifi) return "unavailable";
    if (wifi.sta && wifi.sta.ip) return wifi.sta.ip;
    if (wifi.ap && wifi.ap.ip) return wifi.ap.ip;
    return wifi.mode || "off";
  }

  // -- local browser mirror ---------------------------------------------------

  function storageKey() { return "mcmpy-webui:v2:" + (storageId || location.host); }
  function saveLocalSoon() {
    clearTimeout(saveLocalSoon._h);
    saveLocalSoon._h = setTimeout(saveLocal, 250);
  }
  function saveLocal() {
    if (!storageId) return;
    try {
      local.messages = pruneMessages(local.messages);
      local.packets = prunePackets(local.packets);
      window.localStorage.setItem(storageKey(), JSON.stringify(local));
    } catch (e) { /* private mode or quota: keep RAM mirror */ }
  }
  function loadLocal() {
    try {
      var raw = window.localStorage.getItem(storageKey());
      if (!raw) return;
      var doc = JSON.parse(raw);
      if (!doc || typeof doc !== "object") return;
      local.messages = Array.isArray(doc.messages) ? doc.messages : [];
      local.packets = Array.isArray(doc.packets) ? doc.packets : [];
      local.seen = doc.seen || {};
      local.drafts = doc.drafts || {};
      local.favorites = Array.isArray(doc.favorites) ? doc.favorites : [];
      local.muted = Array.isArray(doc.muted) ? doc.muted : [];
      local.nodeId = doc.nodeId || "";
      local.lastConvKey = doc.lastConvKey || "";
      local.wizardDismissed = !!doc.wizardDismissed;
    } catch (e) { /* ignore corrupt local mirror */ }
    MESSAGES = mergeByKey(local.messages, MESSAGES, messageKey);
    PACKETS = mergeByKey(local.packets, PACKETS, packetKey);
  }
  function mergeByKey(left, right, keyFn) {
    var map = {};
    var order = [];
    function put(x) {
      var k = keyFn(x);
      if (!k) return;
      if (!map.hasOwnProperty(k)) order.push(k);
      map[k] = x;
    }
    (left || []).forEach(put);
    (right || []).forEach(put);
    return order.map(function (k) { return map[k]; });
  }
  function messageKey(m) {
    if (!m) return "";
    if (m.key) return m.key;
    return [m.node_id, m.direction, m.kind, m.channel_name, m.pubkey, m.sender, m.timestamp, String(m.text || "").slice(0, 160)].join("|");
  }
  function packetKey(p) {
    if (!p) return "";
    if (p.key) return p.key;
    return [p.direction, p.packet_hash, p.timestamp_ms, p.path_hex, p.payload_hex].join("|");
  }
  function compareMessages(a, b) {
    var ta = Number(a ? a.timestamp || 0 : 0), tb = Number(b ? b.timestamp || 0 : 0);
    if (ta !== tb) return ta - tb;
    var ma = Number(a && a.timestamp_ms || 0), mb = Number(b && b.timestamp_ms || 0);
    if (ma !== mb) return ma - mb;
    return Number(a && a.seq || 0) - Number(b && b.seq || 0);
  }
  function comparePackets(a, b) { return Number(a && a.seq || 0) - Number(b && b.seq || 0); }
  function pruneMessages(list) {
    var byConv = {};
    list.slice().sort(compareMessages).forEach(function (m) {
      var k = convKeyFor(m);
      byConv[k] = byConv[k] || [];
      byConv[k].push(m);
    });
    var out = [];
    Object.keys(byConv).forEach(function (k) { out = out.concat(byConv[k].slice(-160)); });
    return out.sort(compareMessages).slice(-700);
  }
  function prunePackets(list) { return list.slice(-140); }
  function mergeMessages(list) { MESSAGES = pruneMessages(mergeByKey(MESSAGES, list || [], messageKey).sort(compareMessages)); }
  function mergePackets(list) {
    PACKETS = mergeByKey(PACKETS, list || [], packetKey).sort(comparePackets).slice(-160);
  }
  function saveMirror() {
    local.messages = pruneMessages(MESSAGES);
    local.packets = prunePackets(PACKETS);
    saveLocalSoon();
  }

  // -- session and HTTP -------------------------------------------------------

  function readStoredToken() {
    try { return window.sessionStorage.getItem("mcmpy-webui:v2:session") || ""; } catch (e) { return ""; }
  }
  function storeToken(token) {
    sessionToken = token || "";
    try {
      if (sessionToken) window.sessionStorage.setItem("mcmpy-webui:v2:session", sessionToken);
      else window.sessionStorage.removeItem("mcmpy-webui:v2:session");
    } catch (e) { /* ignore */ }
  }
  function api(path, body, method, extra) {
    var verb = method || (body !== undefined && body !== null ? "POST" : "GET");
    var allowUnauthorized = !!(extra && extra.allowUnauthorized);
    var headers = { "Accept": "application/json" };
    if (sessionToken) headers["X-Mcmpy-Session"] = sessionToken;
    var init = { method: verb, headers: headers, cache: "no-store", credentials: "same-origin" };
    if (verb !== "GET" && verb !== "HEAD") {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body === undefined || body === null ? {} : body);
    }
    return fetch(path, init).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (doc) {
        if (response.status === 401 && !allowUnauthorized) {
          var err = new Error(doc.error || "Sign in required");
          err.unauthorized = true;
          handleUnauthorized(path.indexOf("/api/session") === 0 ? "" : "Session ended. Sign in again.");
          throw err;
        }
        if (!response.ok) {
          var error = new Error(doc.error || ("HTTP " + response.status));
          error.status = response.status;
          throw error;
        }
        return doc;
      });
    });
  }

  function clearAuthTimers() {
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
    clearTimeout(stateTimer);
    stateTimer = null;
    stopSSE();
  }
  function hidePanels() {
    $("boot").hidden = true;
    $("login").hidden = true;
    $("app").hidden = true;
  }
  function showBoot() {
    hidePanels();
    var boot = $("boot");
    if (!boot.querySelector(".boot-mark")) {
      boot.innerHTML = '<div class="boot-mark" aria-hidden="true"><span></span><span></span><span></span><i></i></div><p>Connecting to station</p>';
    }
    boot.hidden = false;
    boot.classList.remove("is-done");
  }
  function showBootError(message) {
    hidePanels();
    var boot = $("boot");
    boot.hidden = false;
    boot.innerHTML = '<div class="boot-mark" aria-hidden="true"><span></span><span></span><span></span><i></i></div><p>' + esc(message) + '</p><button type="button" class="btn" id="bootRetry">Try again</button>';
    var retry = $("bootRetry");
    if (retry) retry.addEventListener("click", startSession);
  }
  function showLogin(message) {
    hidePanels();
    appActive = false;
    clearAuthTimers();
    var login = $("login");
    login.hidden = false;
    var err = $("loginError");
    if (message) {
      err.textContent = message;
      err.hidden = false;
    } else {
      err.hidden = true;
      err.textContent = "";
    }
    $("loginPassword").value = "";
    $("loginSubmit").disabled = false;
    $("loginSubmit").textContent = "Sign in";
    if (document.activeElement !== $("loginPassword")) {
      setTimeout(function () { try { $("loginPassword").focus(); } catch (e) {} }, 30);
    }
  }
  function handleUnauthorized(message) {
    if (!appActive && !$("login").hidden) return;
    storeToken("");
    authenticated = false;
    clearAuthTimers();
    closeDialog();
    closeCommandPalette();
    $("app").hidden = true;
    $("view").innerHTML = "";
    showLogin(message || "Sign in required.");
  }

  function startSession() {
    storeToken(readStoredToken());
    showBoot();
    var headers = {};
    if (sessionToken) headers["X-Mcmpy-Session"] = sessionToken;
    fetch("/api/session", { headers: headers, cache: "no-store", credentials: "same-origin" }).then(function (response) {
      if (!response.ok) throw new Error("HTTP " + response.status);
      return response.json();
    }).then(function (doc) {
      authRequired = !!doc.auth_required;
      authenticated = !!doc.authenticated;
      if (!authenticated) {
        storeToken("");
        showLogin("");
        return;
      }
      enterApp();
    }).catch(function () {
      showBootError("Could not reach the station.");
    });
  }
  function submitLogin(event) {
    event.preventDefault();
    var password = $("loginPassword").value;
    var err = $("loginError");
    if (!password) {
      err.textContent = "Enter the WebUI password.";
      err.hidden = false;
      return;
    }
    var submit = $("loginSubmit");
    submit.disabled = true;
    submit.textContent = "Signing in...";
    err.hidden = true;
    fetch("/api/session", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      body: JSON.stringify({ password: password }),
      cache: "no-store",
      credentials: "same-origin"
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (doc) {
        if (!response.ok) throw new Error(doc.error || "Sign in failed");
        return doc;
      });
    }).then(function (doc) {
      authRequired = true;
      authenticated = true;
      storeToken(doc.token || "");
      $("loginPassword").value = "";
      enterApp();
    }).catch(function (error) {
      submit.disabled = false;
      submit.textContent = "Sign in";
      err.textContent = error.message || "Sign in failed";
      err.hidden = false;
      $("loginPassword").select();
    });
  }
  function logout() {
    var done = api("/api/session", null, "DELETE", { allowUnauthorized: true }).catch(function () {});
    done.then(function () {
      storeToken("");
      authRequired = true;
      authenticated = false;
      $("app").hidden = true;
      $("view").innerHTML = "";
      clearAuthTimers();
      showLogin("");
    });
  }

  // -- dialogs ---------------------------------------------------------------

  function openDialog(html, onSubmit) {
    var dialog = $("appDialog");
    dialog.innerHTML = html;
    dialogSubmit = onSubmit || null;
    if (dialog.open) dialog.close();
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
    hydrateIcons(dialog);
    var first = dialog.querySelector("input, select, textarea, .btn.primary");
    if (first) setTimeout(function () { try { first.focus(); } catch (e) {} }, 30);
  }
  function closeDialog() {
    var dialog = $("appDialog");
    dialogSubmit = null;
    if (dialog.open && typeof dialog.close === "function") dialog.close();
    else dialog.removeAttribute("open");
  }
  function dialogError(message) {
    var box = $("appDialog").querySelector(".form-error");
    if (box) {
      box.textContent = message;
      box.hidden = false;
    } else {
      toast(message, true);
    }
  }
  function confirmDialog(options) {
    var points = options.points && options.points.length ? '<ul class="confirm-points">' + options.points.map(function (p) { return "<li>" + esc(p) + "</li>"; }).join("") + "</ul>" : "";
    var html = '<form class="dialog-form" method="dialog">' +
      '<div class="dialog-head"><div><span class="eyebrow">' + esc(options.eyebrow || "Confirm") + "</span><h2>" + esc(options.title || "Are you sure?") + "</h2>" +
      (options.message ? '<p class="dialog-copy">' + esc(options.message) + "</p>" : "") + "</div>" +
      '<button type="button" class="icon-btn" data-dialog-close aria-label="Close">' + icon("x") + "</button></div>" +
      (points ? '<div class="dialog-body">' + points + "</div>" : "") +
      '<div class="dialog-foot"><button type="button" class="btn" data-dialog-close>' + esc(options.cancelLabel || "Cancel") + "</button>" +
      '<button type="submit" class="btn ' + (options.danger ? "danger solid" : "primary") + '">' + esc(options.confirmLabel || "Continue") + "</button></div></form>";
    openDialog(html, function (event, form) {
      event.preventDefault();
      closeDialog();
      if (options.onConfirm) options.onConfirm();
    });
  }

  // -- data helpers ----------------------------------------------------------

  function allNodes() { return (S && S.nodes) || []; }
  function nodeById(id) {
    var nodes = allNodes();
    for (var i = 0; i < nodes.length; i++) if (nodes[i].id === id) return nodes[i];
    return null;
  }
  function repeaterNode() {
    var node = nodeById("repeater");
    return node && !node.pending ? node : null;
  }
  function companionNodes() { return allNodes().filter(function (n) { return n.kind === "companion" && !n.pending; }); }
  function allCompanionNodes() { return allNodes().filter(function (n) { return n.kind === "companion"; }); }
  function hasCompanionNodes() { return allCompanionNodes().length > 0; }
  function nodeName(id) {
    var node = nodeById(id);
    return node ? (node.name || node.id) : (id || "");
  }
  function ensureNodeScope() {
    var nodes = allNodes();
    if (!nodes.length) return "";
    if (local.nodeId && nodeById(local.nodeId)) return local.nodeId;
    var rep = nodeById("repeater");
    if (rep && rep.live) local.nodeId = rep.id;
    else {
      var live = nodes.filter(function (n) { return n.live; })[0];
      local.nodeId = (live || rep || nodes[0]).id;
    }
    return local.nodeId;
  }
  function selectedNodeId() {
    var id = ensureNodeScope();
    var node = nodeById(id);
    if (node && node.kind !== "repeater") {
      var comp = companionNodes().filter(function (n) { return n.live; })[0];
      if (comp && !node.live) {
        local.nodeId = comp.id;
        return comp.id;
      }
    }
    return id;
  }
  function selectedNode() { return nodeById(selectedNodeId()); }
  function parseConvKey(key) {
    var parts = String(key || "").split("|");
    var rest = parts.slice(1).join("|");
    var idx = rest.indexOf(":");
    return { nodeId: parts[0] || "", type: idx >= 0 ? rest.slice(0, idx) : "", id: idx >= 0 ? rest.slice(idx + 1) : rest };
  }
  function convKey(nodeId, type, id) { return nodeId + "|" + type + ":" + id; }
  function convKeyFor(m) {
    if (!m) return "";
    var type = (m.kind === "channel" || m.kind === "channel_data") ? "channel" : "contact";
    var id = type === "channel" ? (m.channel_name || "") : (m.pubkey || m.contact_name || m.sender || "");
    return (m.node_id || "") + "|" + type + ":" + id;
  }
  function mergeCaptured() {
    if (!S) return;
    ADVERTS = mergeByKey(ADVERTS, S.adverts || [], function (a) { return a.pubkey + "|" + a.timestamp + "|" + a.name; });
    TRACES = mergeByKey(TRACES, S.traces || [], function (t) { return (t.node_id || "") + "|" + t.tag + "|" + (t.path_hashes_hex || ""); });
    PATH_DISC = mergeByKey(PATH_DISC, S.path_discoveries || [], function (r) { return (r.node_id || "") + "|" + r.peer + "|" + r.tag; });
  }
  function errorsList() {
    var out = [];
    if (!S) return out;
    (S.device_errors || []).forEach(function (e) { out.push({ where: "device " + e.where, error: e.error }); });
    allNodes().forEach(function (n) {
      (n.errors || []).forEach(function (e) { out.push({ where: n.id + " " + e.where, error: e.error }); });
    });
    return out.slice(-16);
  }
  function totalPendingInbox() {
    var total = 0;
    allCompanionNodes().forEach(function (n) { total += Number(n.pending_inbox || 0); });
    return total;
  }
  function readValue(form, name) {
    var el = form.elements ? form.elements[name] : null;
    if (!el) return "";
    return el.type === "checkbox" ? el.checked : el.value;
  }
  function numberValue(value, fallback) {
    var num = parseFloat(value);
    return isNaN(num) ? fallback : num;
  }
  function intValue(value, fallback) {
    var num = parseInt(value, 10);
    return isNaN(num) ? fallback : num;
  }
  function downloadJson(doc, filename) {
    var blob = new Blob([JSON.stringify(doc, null, 2)], { type: "application/json" });
    var a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    setTimeout(function () { URL.revokeObjectURL(a.href); if (a.parentNode) a.parentNode.removeChild(a); }, 400);
  }
  function linkify(escaped) {
    return escaped.replace(/(https?:\/\/[^\s<]+)/g, '<a href="$1" target="_blank" rel="noreferrer noopener">$1</a>');
  }
  function emptyState(iconName, title, text, compact) {
    return '<div class="empty-state' + (compact ? " compact" : "") + '"><div class="empty-icon">' + icon(iconName) + "</div><strong>" + esc(title) + "</strong>" + (text ? "<p>" + esc(text) + "</p>" : "") + "</div>";
  }
  function pageHead(eyebrow, title, description, actions) {
    return '<div class="page-head"><div><span class="eyebrow">' + esc(eyebrow) + "</span><h1>" + esc(title) + "</h1>" + (description ? "<p>" + esc(description) + "</p>" : "") + "</div>" + (actions ? '<div class="page-actions">' + actions + "</div>" : "") + "</div>";
  }
  function pageUsesScope() {
    if (ui.page === "network" || ui.page === "messages") return true;
    return ui.page === "configure" && ui.configTab === "console";
  }
  function renderScopeBar() {
    var wrap = $("scopeWrap");
    var bar = $("scopeBar");
    if (!wrap || !bar) return;
    if (!S || !pageUsesScope()) {
      wrap.hidden = true;
      bar.innerHTML = "";
      return;
    }
    var nodes = allNodes();
    var current = selectedNodeId();
    var node = nodeById(current);
    if (!node) {
      wrap.hidden = true;
      bar.innerHTML = "";
      return;
    }
    var options = nodes.map(function (n) {
      var suffix = n.kind === "repeater" ? "repeater" : "companion";
      if (n.pending) suffix += ", pending restart";
      return '<option value="' + esc(n.id) + '"' + (n.id === current ? " selected" : "") + ">" + esc((n.name || n.id) + " (" + suffix + ")") + "</option>";
    }).join("");
    bar.innerHTML = '<div class="context-node">' + avatarFor(node.name || node.id) +
      '<div class="node-main"><strong>' + esc(node.name || node.id) + "</strong>" +
      "<span>" + esc(node.kind === "repeater" ? "Repeater" : "Companion") + " / " + esc(shortPub(node.pubkey, 12)) + "</span></div></div>" +
      '<div class="node-select-wrap"><label for="globalNodeSel">Node scope</label><select id="globalNodeSel">' + options + "</select></div>";
    wrap.hidden = false;
    hydrateIcons(bar);
  }
  function setNodeScope(id) {
    if (!nodeById(id)) return;
    local.nodeId = id;
    saveLocalSoon();
    ui.convKey = "";
    ui.contactPub = "";
    ui.mobileChat = false;
    ui.traceHops = "";
    ui.traceHash = "1";
    ui.traceSentPath = "";
    ui.radioBaseline = null;
    ui.repeaterBaseline = null;
    renderCurrent(true);
  }
  function updateChrome() {
    if (!S) return;
    var dev = S.device || {};
    var check = document.querySelectorAll("[data-nav]");
    Array.prototype.forEach.call(check, function (el) {
      el.classList.toggle("active", el.getAttribute("data-nav") === ui.page);
    });
    var unread = totalUnread();
    ["msgBadge", "msgBadgeMobile"].forEach(function (id) {
      var el = $(id);
      if (!el) return;
      el.textContent = unread > 99 ? "99+" : String(unread);
      el.hidden = !unread;
    });
    $("restartChip").hidden = !dev.reboot_required;
    var authOn = !!dev.webui_auth;
    $("logoutMenu").hidden = !(authRequired && authenticated && authOn);
    var node = selectedNode();
    $("sideStationLabel").textContent = node ? (node.name || node.id) : (dev.board || "Station console");
    $("topbarCrumb").textContent = crumbLabel();
    document.title = unread ? "(" + unread + ") mcmpy WebUI" : "mcmpy WebUI";
  }
  function crumbLabel() {
    if (ui.page === "home") return "Overview";
    if (ui.page === "network") return "Network / " + networkTabLabel(ui.networkTab);
    if (ui.page === "messages") return "Messages";
    if (ui.page === "traffic") return "Traffic";
    if (ui.page === "configure") return "Configure / " + configTabLabel(ui.configTab);
    return "mcmpy WebUI";
  }
  function setConnection(state, label) {
    var pill = $("connectionPill");
    pill.setAttribute("data-state", state);
    $("connectionLabel").textContent = label;
    var dot = $("sideConnDot");
    dot.className = "connection-dot" + (state === "live" ? " is-live" : state === "connecting" ? " is-connecting" : state === "stale" ? " is-stale" : " is-offline");
    $("sideConnLabel").textContent = label;
  }
  function isEditing() {
    var active = document.activeElement;
    if (active && active.closest && active.closest("#view")) {
      if (/INPUT|TEXTAREA|SELECT/.test(active.tagName)) return true;
    }
    return false;
  }
  function hasDirtyForm() {
    if (ui.page !== "configure") return false;
    if (ui.configTab === "radio") return radioDirty();
    if (ui.configTab === "repeater") return repeaterDirty();
    return false;
  }

  // -- theme -----------------------------------------------------------------

  function resolveTheme(pref) {
    if (pref === "system") {
      return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
    }
    return pref === "dark" ? "dark" : "light";
  }
  function applyTheme(pref) {
    pref = pref === "light" || pref === "dark" ? pref : "system";
    local.theme = pref;
    document.documentElement.setAttribute("data-theme-pref", pref);
    document.documentElement.setAttribute("data-theme", resolveTheme(pref));
    try { window.localStorage.setItem("mcmpy-webui:v2:theme", pref); } catch (e) {}
    Array.prototype.forEach.call(document.querySelectorAll("[data-theme-choice]"), function (btn) {
      btn.classList.toggle("active", btn.getAttribute("data-theme-choice") === pref);
    });
  }

  // -- home view -------------------------------------------------------------

  function historyChartSvg(history) {
    var points = (history || []).slice(-32);
    if (!points.length) return "";
    var max = 1;
    points.forEach(function (p) {
      max = Math.max(max, Number(p.rx_total || 0), Number(p.tx_total || 0));
    });
    function path(key) {
      return points.map(function (p, i) {
        var x = points.length <= 1 ? 300 : (i * 600) / (points.length - 1);
        var y = 112 - (Number(p[key] || 0) / max) * 96;
        return (i ? "L" : "M") + x.toFixed(1) + " " + y.toFixed(1);
      }).join(" ");
    }
    var grid = [24, 48, 72, 96].map(function (y) {
      return '<line x1="0" y1="' + y + '" x2="600" y2="' + y + '" stroke="var(--line)" stroke-width="1" stroke-dasharray="3 5" opacity="0.75"/>';
    }).join("");
    return '<svg viewBox="0 0 600 120" preserveAspectRatio="none" role="img" aria-label="Radio traffic history">' + grid +
      '<path d="' + path("tx_total") + '" fill="none" stroke="var(--chart-tx)" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"/>' +
      '<path d="' + path("rx_total") + '" fill="none" stroke="var(--chart-rx)" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round"/></svg>';
  }
  function attentionItems() {
    var dev = S.device || {};
    var items = [];
    if (dev.reboot_required) {
      items.push({ tone: "warn", icon: "power", title: "Restart needed", text: rebootSummaryText(), action: '<button type="button" class="btn sm" data-action="reboot">Review restart</button>' });
    }
    if (dev.needs_setup && !local.wizardDismissed) {
      var liveNow = allNodes().some(function (n) { return n.live; });
      items.push({
        tone: "info",
        icon: "compass",
        title: liveNow ? "Finish station setup" : "Station setup",
        text: liveNow ? "Set the repeater name, position and optional passwords." : "Enable the repeater or add a companion to start.",
        action: '<button type="button" class="btn sm" data-action="setup">Open setup</button>'
      });
    }
    if (clockUnsynced(dev)) {
      items.push({ tone: "warn", icon: "clock", title: "Device clock not synced", text: "Time looks unset. Connect WiFi and sync the clock.", action: '<button type="button" class="btn sm" data-action="sync-clock">Sync clock</button>' });
    }
    if (!dev.webui_auth) {
      items.push({ tone: "warn", icon: "lock", title: "Open access", text: "Anyone on this network can open the console and change settings.", action: '<a class="btn sm" href="#/configure/security">Set a password</a>' });
    }
    var errors = errorsList();
    if (errors.length) {
      items.push({ tone: "danger", icon: "alert-triangle", title: errors.length + " recorded error" + (errors.length === 1 ? "" : "s"), text: errors[errors.length - 1].where + ": " + errors[errors.length - 1].error, action: '<a class="btn sm" href="#/traffic">Inspect traffic</a>' });
    }
    var pending = allNodes().filter(function (n) { return n.pending; });
    if (pending.length && !dev.reboot_required) {
      items.push({ tone: "warn", icon: "cpu", title: "Node slots changed", text: pending.map(function (n) { return n.name || n.id; }).join(", ") + " waiting for restart.", action: '<button type="button" class="btn sm" data-action="reboot">Review restart</button>' });
    }
    return items;
  }
  function rebootSummaryText() {
    if (ui.rebootNotes.length) return ui.rebootNotes.join(" ");
    var pending = allNodes().filter(function (n) { return n.pending; });
    if (pending.length) return pending.map(function (n) { return n.name || n.id; }).join(", ") + " waiting for restart.";
    return "Saved topology, companion, BLE or backup changes apply after a restart.";
  }
  function renderHome() {
    var dev = S.device || {};
    var rad = S.radio || {};
    var rep = nodeById("repeater") || {};
    var nodes = allNodes();
    var companions = allCompanionNodes();
    var hist = S.history || [];
    var last = hist[hist.length - 1] || {};
    var prev = hist.length > 1 ? hist[hist.length - 2] : last;
    var rx = Number(last.rx_total || 0), tx = Number(last.tx_total || 0), fwd = Number(last.rx_forwarded || 0);
    var used = Number(dev.storage_used_kb || 0), total = Number(dev.storage_total_kb || 0);
    var pct = total ? Math.min(100, Math.round((used * 100) / total)) : 0;
    var items = attentionItems();
    var attentionHtml = items.length ? '<div class="attention-list">' + items.map(function (item) {
      return '<div class="attention-item ' + item.tone + '"><span class="attention-icon">' + icon(item.icon) + '</span><div class="attention-copy"><strong>' + esc(item.title) + "</strong> <span>" + esc(item.text) + "</span></div>" + item.action + "</div>";
    }).join("") + "</div>" : "";
    var bleName = "none selected";
    nodes.forEach(function (n) { if (n.kind === "companion" && n.ble) bleName = n.name || n.id; });
    var presets = rad.presets || [];
    var specCells = (presets.length ? presets.map(function (preset, i) {
      return ["Preset " + (i + 1), Number(preset.freq_mhz || 0).toFixed(3) + " MHz / SF" + preset.sf + " / " + (Number(preset.bw_hz || 0) / 1000) + " kHz"];
    }) : [["Radio", "No live node presets"]]).map(function (cell) {
      return '<div class="spec-cell"><span class="k">' + esc(cell[0]) + '</span><span class="v">' + esc(cell[1]) + "</span></div>";
    }).join("");
    var nodeRows = nodes.map(function (n) {
      var badges = [];
      if (n.kind === "repeater") badges.push(badge(n.live ? "Repeater" : "Repeater off", n.live ? "signal" : "pending"));
      else badges.push(badge("Companion", "info"));
      if (n.ble) badges.push(badge("BLE", "ok"));
      if (n.pending) badges.push(badge("Pending restart", "pending"));
      if (n.errors && n.errors.length) badges.push(badge(n.errors.length + " errors", "danger"));
      var ns = n.stats || {};
      var meta = shortPub(n.pubkey, 14) + " / " + (n.kind === "repeater" ? (n.status || "repeater core") : (n.port ? "TCP " + n.port : "headless")) +
        (n.kind === "companion" ? " / inbox " + Number(n.pending_inbox || 0) : "") +
        " / RX " + Number(ns.rx_total || 0) + " fwd " + Number(ns.rx_forwarded || 0) + " TX " + Number(ns.tx_total || 0);
      var messageLink = n.kind === "companion"
        ? '<a class="btn sm ghost" href="#/messages" data-node-messages="' + esc(n.id) + '">Messages ' + icon("chevron-right") + "</a>"
        : "";
      return '<div class="node-row">' + avatarFor(n.name || n.id) +
        '<div class="node-main"><div class="node-title"><strong>' + esc(n.name || n.id) + "</strong>" + badges.join("") + '</div><div class="node-meta">' + esc(meta) + "</div></div>" +
        messageLink + "</div>";
    }).join("");
    var inboxRows = companions.map(function (n) {
      return '<div class="inbox-line"><span>' + esc(n.name || n.id) + " <span class=\"subtle\">(companion)</span></span><b>" + Number(n.pending_inbox || 0) + "</b></div>";
    }).join("");
    var quick = [
      '<button type="button" class="btn sm" data-action="send-advert" data-mode="flood">' + icon("radio") + "Send advert</button>",
      '<button type="button" class="btn sm" data-action="discover">' + icon("compass") + "Discover neighbours</button>",
      '<button type="button" class="btn sm" data-action="sync-clock">' + icon("clock") + "Sync clock</button>",
      '<a class="btn sm" href="#/configure/console">' + icon("terminal") + "Advanced console</a>",
      '<button type="button" class="btn sm" data-action="setup">' + icon("compass") + "Setup</button>"
    ].join("");
    var homePrimary = companions.length
      ? '<a class="btn primary" href="#/messages">' + icon("message") + "Open messages</a>"
      : '<a class="btn primary" href="#/configure/companions">' + icon("plus") + "Add companion</a>";
    var view = pageHead("Station overview", rep.name && rep.name !== "repeater" ? rep.name : "Field overview",
      "Live radio, mesh and message activity from this station. " + (dev.board ? dev.board + " / " : "") + "mcmpy " + (dev.version || ""),
      '<button type="button" class="btn" data-action="send-advert" data-mode="flood">' + icon("radio") + "Send advert</button>" + homePrimary) +
      attentionHtml +
      '<div class="home-grid"><div class="stack">' +
      '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">Radio activity</h2><p class="panel-sub">RX and TX counters sampled on the device</p></div><a class="panel-link" href="#/traffic">Traffic ' + icon("arrow-up-right") + "</a></div>" +
      '<div class="activity-stats"><div class="stat-inline"><span class="label">RX total</span><span class="value">' + rx + '</span></div><div class="stat-inline"><span class="label">TX total</span><span class="value">' + tx + '</span></div><div class="stat-inline"><span class="label">Forwarded</span><span class="value signal">' + fwd + '</span></div><div class="stat-inline"><span class="label">Uptime</span><span class="value">' + esc(fmtUp(dev.uptime_s)) + "</span></div></div>" +
      '<div class="activity-chart">' + (hist.length ? historyChartSvg(hist) : emptyState("activity", "Waiting for samples", "Activity appears after the first history sample.", true)) + "</div>" +
      '<div class="chart-legend"><span><i class="legend-dot rx"></i>RX packets</span><span><i class="legend-dot tx"></i>TX packets</span></div>' +
      '<div class="activity-foot"><span>' + hist.length + " samples / " + (Number(last.rx_total || 0) - Number(prev.rx_total || 0) >= 0 ? "+" : "") + (Number(last.rx_total || 0) - Number(prev.rx_total || 0)) + ' RX since last sample</span><span>' + esc(formatIsoDateTime(S.device.now_iso || "")) + "</span></div></section>" +
      '<section class="panel"><div class="panel-head"><div><span class="eyebrow">Device radio</span><h2 class="panel-title">' + esc(rad.board || dev.board || "Radio") + '</h2></div><a class="panel-link" href="#/configure/radio">Configure radio ' + icon("chevron-right") + "</a></div>" +
      (presets.length === 1 ? '<div class="frequency-readout"><strong>' + esc(Number(presets[0].freq_mhz || 0).toFixed(3)) + '</strong><span>MHz</span></div>' : '') +
      '<p class="radio-sub">' + esc(presets.length > 1 ? "Time-sharing " + presets.length + " automatic presets equally" : (presets.length ? "SF" + presets[0].sf + " / BW " + (Number(presets[0].bw_hz || 0) / 1000) + " kHz / max preamble " + presets[0].preamble : "No live node radio settings")) + "</p>" +
      '<div class="spec-grid">' + specCells + "</div>" +
      '<div class="radio-foot"><span class="note">Battery ' + esc(dev.battery_mv != null ? dev.battery_mv + " mV" : "n/a") + " / Noise floor " + esc(rad.noise_floor_dbm != null ? rad.noise_floor_dbm + " dBm" : "n/a") + " / CAD busy " + esc(rad.cad_busy_count != null ? rad.cad_busy_count : 0) + '</span><span class="badge ' + (rad.initialized ? "ok" : "danger") + '">' + esc(rad.initialized ? "Radio ready" : "Not initialized") + "</span></div></section>" +
      '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">Nodes on this radio</h2><p class="panel-sub">' + nodes.length + " configured / BLE " + esc(bleName) + '</p></div><a class="panel-link" href="#/configure/companions">Companions ' + icon("chevron-right") + "</a></div>" +
      '<div class="node-list">' + nodeRows + "</div></section></div>" +
      '<div class="home-side stack">' +
      '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">Companion inboxes</h2><p class="panel-sub">Observed without draining queues</p></div>' +
      (companions.length ? '<a class="panel-link" href="#/messages">Messages ' + icon("chevron-right") + "</a>" : "") + "</div>" +
      '<div class="inbox-panel"><div class="inbox-primary"><strong>' + totalPendingInbox() + '</strong><span>messages queued for companion clients</span></div><div class="inbox-divider"></div>' + (inboxRows || '<p class="panel-sub">No companions configured. Add one in Configure -> Companions.</p>') + "</div></section>" +
      '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">Storage</h2><p class="panel-sub">Device flash and browser mirror</p></div></div>' +
      '<div class="storage-panel"><div class="storage-copy"><span>Device storage</span><b>' + used + " / " + total + ' KB</b></div><div class="meter' + (pct >= 88 ? " danger" : pct >= 70 ? "" : " ok") + '"><i style="width:' + pct + '%"></i></div>' +
      '<div class="storage-copy"><span>Free heap</span><b>' + esc(dev.mem_free == null ? "n/a" : dev.mem_free + " bytes") + '</b></div><div class="storage-copy"><span>Browser mirror</span><b>' + MESSAGES.length + " messages / " + PACKETS.length + ' packets</b></div>' +
      '<div class="storage-copy"><span>Device rings</span><b>' + Number((S && S.counts && S.counts.messages) || MESSAGES.length) + " messages / " + Number((S && S.counts && S.counts.packets) || PACKETS.length) + ' packets</b></div></div></section>' +
      '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">Quick actions</h2><p class="panel-sub">Station tools</p></div></div><div class="quick-actions">' + quick + "</div></section>" +
      "</div></div>";
    $("view").innerHTML = view;
    hydrateIcons($("view"));
    bindViewForms();
  }

  // -- network view ----------------------------------------------------------
  function networkTabLabel(tab) {
    return {
      contacts: "Contacts",
      neighbors: "Neighbours",
      channels: "Channels",
      regions: "Regions",
      acl: "ACL",
      routes: "Routes and traces"
    }[tab] || "Contacts";
  }
  function availableNetworkTabs(node) {
    var tabs = [];
    if (!node || node.kind === "companion") tabs.push("contacts");
    tabs.push("neighbors");
    if (!node || node.kind === "companion") tabs.push("channels");
    tabs.push("regions");
    if (!node || node.kind === "repeater") tabs.push("acl");
    tabs.push("routes");
    return tabs;
  }
  function networkTabFor(node, tab) {
    var tabs = availableNetworkTabs(node);
    if (tabs.indexOf(tab) >= 0) return tab;
    return node && node.kind === "repeater" ? "neighbors" : "contacts";
  }
  function networkTabs() {
    var node = selectedNode() || {};
    var tabs = [];
    if (node.kind !== "repeater") tabs.push(["contacts", "Contacts", (node.contacts || []).length]);
    tabs.push(["neighbors", "Neighbours", (node.neighbors || []).length]);
    if (node.kind !== "repeater") tabs.push(["channels", "Channels", (node.channels || []).length]);
    tabs.push(["regions", "Regions", (node.regions || []).length]);
    if (node.kind === "repeater") tabs.push(["acl", "ACL", (node.acl_clients || []).length]);
    tabs.push(["routes", "Routes and traces", null]);
    return '<nav class="page-tabs" aria-label="Network sections">' + tabs.map(function (tab) {
      return '<a class="page-tab' + (ui.networkTab === tab[0] ? " active" : "") + '" href="#/network/' + tab[0] + '">' + esc(tab[1]) +
        (tab[2] != null ? '<span class="tab-count">' + tab[2] + "</span>" : "") + "</a>";
    }).join("") + "</nav>";
  }
  function renderNetwork() {
    var node = selectedNode();
    var tab = networkTabFor(node, ui.networkTab || "contacts");
    if (tab !== ui.networkTab) {
      ui.networkTab = tab;
      var dest = routeHashFor("network", tab);
      ui.activeHash = dest;
      if (location.hash !== dest) {
        ui.ignoreNextHash = true;
        location.hash = dest;
      }
    } else {
      ui.networkTab = tab;
    }
    var action = "";
    if (node && ui.networkTab === "contacts") action = '<button type="button" class="btn primary" data-action="open-add-contact">' + icon("plus") + "Add contact</button>";
    if (node && ui.networkTab === "neighbors" && node.kind === "repeater") action = '<button type="button" class="btn" data-action="discover">' + icon("compass") + "Discover neighbours</button>";
    if (node && ui.networkTab === "channels") action = '<button type="button" class="btn" data-scroll="channelAddForm">' + icon("plus") + "Add channel</button>";
    if (node && ui.networkTab === "regions") action = '<button type="button" class="btn" data-scroll="regionAddForm">' + icon("plus") + "Add region</button>";
    var description = node && node.kind === "repeater"
      ? "Neighbours, regions, ACL clients and traces for the repeater."
      : "Contacts, neighbours, channels, regions and routes for the selected companion.";
    $("view").innerHTML = pageHead("Mesh and peers", "Network", description, action) +
      networkTabs() + '<div id="networkContent"></div>';
    renderNetworkContent();
    hydrateIcons($("view"));
  }
  function renderNetworkContent() {
    var box = $("networkContent");
    if (!box) return;
    var node = selectedNode();
    if (!node) {
      box.innerHTML = emptyState("network", "No node available", "Enable the repeater or add a companion and restart.");
      hydrateIcons(box);
      return;
    }
    if (ui.networkTab === "contacts" && node.kind === "companion") box.innerHTML = renderContactsPane(node);
    else if (ui.networkTab === "neighbors") box.innerHTML = renderNeighborsPane(node);
    else if (ui.networkTab === "channels" && node.kind === "companion") box.innerHTML = renderChannelsPane(node);
    else if (ui.networkTab === "regions") box.innerHTML = renderRegionsPane(node);
    else if (ui.networkTab === "acl") box.innerHTML = renderAclPane(node);
    else box.innerHTML = renderRoutesPane(node);
    hydrateIcons(box);
  }
  function filteredContacts(node) {
    var query = ui.contactSearch.toLowerCase();
    return (node.contacts || []).filter(function (c) {
      if (!query) return true;
      return (String(c.name || "") + " " + String(c.pubkey || "") + " " + String(c.type || "")).toLowerCase().indexOf(query) >= 0;
    });
  }
  function contactByPub(node, pub) {
    var list = (node && node.contacts) || [];
    for (var i = 0; i < list.length; i++) if (list[i].pubkey === pub) return list[i];
    return null;
  }
  function contactTypeLabel(type) {
    return { 0: "Unknown", 1: "Client", 2: "Repeater", 3: "Room", 4: "Sensor" }[Number(type)] || ("Type " + type);
  }
  function contactMessageable(contact) {
    if (!contact) return true;
    return Number(contact.type) === 1;
  }
  function snrHtml(snr) {
    var v = Number(snr || 0);
    var q = v >= 5 ? 4 : v >= 0 ? 3 : v >= -8 ? 2 : 1;
    return '<span class="snr"><span class="snr-bars q' + q + '"><i></i><i></i><i></i><i></i></span>' + v.toFixed(1) + " dB</span>";
  }
  function routeChainHtml(node, contact) {
    var tokens = String(contact.out_path || "").trim().split(/\s+/).filter(Boolean);
    var parts = ['<span class="route-node">' + esc(node.name || node.id) + "</span>"];
    if (Number(contact.out_path_len) === 255 || !tokens.length) {
      parts.push('<span class="route-link">' + icon("chevron-right") + '</span><span class="route-node muted">Flood / path not learned</span><span class="route-link">' + icon("chevron-right") + '</span><span class="route-node end">' + esc(contact.name || shortPub(contact.pubkey)) + "</span>");
      return '<div class="route-chain">' + parts.join("") + '</div><p class="route-note">No direct route is stored yet. The node floods until a path is discovered or learned from an advert reply.</p>';
    }
    tokens.forEach(function (token) {
      parts.push('<span class="route-link">' + icon("chevron-right") + '</span><span class="route-node muted">' + esc(token) + "</span>");
    });
    parts.push('<span class="route-link">' + icon("chevron-right") + '</span><span class="route-node end">' + esc(contact.name || shortPub(contact.pubkey)) + "</span>");
    return '<div class="route-chain">' + parts.join("") + '</div><p class="route-note">' + esc((Number(contact.out_hops) || 0) + " hop" + (Number(contact.out_hops) === 1 ? "" : "s") + " using " + (Number(contact.path_hash_size) || 1) + "-byte" + (Number(contact.path_hash_size) === 1 ? "" : "s") + " per hop.") + "</p>";
  }
  function renderContactsPane(node) {
    var contacts = filteredContacts(node);
    var selected = contactByPub(node, ui.contactPub);
    if (!selected && contacts.length) selected = contacts[0];
    var rows = contacts.map(function (c) {
      var active = selected && c.pubkey === selected.pubkey;
      return '<button type="button" class="entity-row' + (active ? " active" : "") + '" data-contact="' + esc(c.pubkey) + '">' +
        avatarFor(c.name || c.pubkey) +
        '<span class="entity-copy"><span class="entity-name">' + esc(c.name || shortPub(c.pubkey)) + '</span><span class="entity-sub">' + esc(shortPub(c.pubkey, 16)) + '</span></span>' +
        '<span class="entity-side"><span>' + esc(contactTypeLabel(c.type)) + "</span><span>" + esc(fmtAgo(c.last_seen || c.last_advert)) + "</span></span></button>";
    }).join("");
    var detail = selected ? renderContactDetail(node, selected) : emptyState("network", "No contact selected", "Add a contact or select one from the list to inspect its route.", true);
    return '<div class="toolbar"><div class="search-box">' + icon("search") + '<input type="search" id="contactSearch" data-filter="contacts" placeholder="Search contacts" value="' + esc(ui.contactSearch) + '"></div>' +
      '<span class="toolbar-spacer"></span><span class="context-meta">' + (node.contacts || []).length + " contacts</span></div>" +
      '<div class="split-view' + (ui.contactPub ? " show-detail" : "") + '" id="contactSplit">' +
      '<div class="list-pane"><div class="list-pane-head"><span>' + nodeName(node.id) + ' / contacts</span><span>' + (node.contacts || []).length + '</span></div><div class="entity-list" id="contactList">' +
      (rows || emptyState("network", ui.contactSearch ? "No matches" : "No contacts yet", ui.contactSearch ? "Try another search." : "Add a contact or let adverts auto-add one when policy allows.", true)) +
      '</div></div><div class="detail-pane" id="contactDetail">' + detail + "</div></div>";
  }
  function renderContactDetail(node, c) {
    var chatButton = contactMessageable(c)
      ? '<button type="button" class="btn sm primary" data-action="chat-contact" data-pub="' + esc(c.pubkey) + '">' + icon("message") + "Chat</button>"
      : "";
    return '<button type="button" class="back-link" data-action="contact-back">' + icon("arrow-left") + "All contacts</button>" +
      '<div class="detail-head"><div class="detail-identity">' + avatarFor(c.name || c.pubkey, "lg") +
      '<div><h2>' + esc(c.name || shortPub(c.pubkey)) + '</h2><p>' + esc(contactTypeLabel(c.type)) + " / last seen " + esc(fmtAgo(c.last_seen || c.last_advert)) + "</p></div></div>" +
      '<div class="page-actions">' + chatButton +
      '<button type="button" class="btn sm" data-action="discover-contact" data-pub="' + esc(c.pubkey) + '">' + icon("route") + "Path discovery</button></div></div>" +
      '<div class="detail-grid"><div><div class="detail-section"><div class="detail-section-title"><span>Public key</span></div>' +
      '<div class="pubkey-box"><code>' + esc(c.pubkey) + '</code><button type="button" class="icon-btn" data-copy="' + esc(c.pubkey) + '" aria-label="Copy public key">' + icon("copy") + "</button></div></div>" +
      '<div class="detail-section"><div class="detail-section-title"><span>Details</span></div><dl class="data-list compact">' +
      '<div><dt>Last advert</dt><dd>' + esc(c.last_advert ? formatDateTime(c.last_advert) : "none") + "</dd></div>" +
      '<div><dt>Last seen</dt><dd>' + esc(c.last_seen ? formatDateTime(c.last_seen) : "never") + "</dd></div>" +
      '<div><dt>Hash width</dt><dd>' + esc((c.path_hash_size || 1) + " byte" + (Number(c.path_hash_size) === 1 ? "" : "s")) + "</dd></div>" +
      '<div><dt>Route mode</dt><dd>' + esc(Number(c.out_path_len) === 255 ? "Flood" : "Direct") + "</dd></div></dl></div></div>" +
      '<div><div class="detail-section"><div class="detail-section-title"><span>Route</span><span>' + esc((Number(c.out_hops) || 0) + (Number(c.out_hops) === 1 ? " hop" : " hops")) + "</span></div>" + routeChainHtml(node, c) + "</div>" +
      '<div class="detail-section"><div class="detail-section-title"><span>Actions</span></div><div class="action-list">' +
      (contactMessageable(c) ? '<div class="action-row"><div class="action-copy"><strong>Send message</strong><span>Open a direct conversation with this contact.</span></div><button type="button" class="btn sm" data-action="chat-contact" data-pub="' + esc(c.pubkey) + '">Chat</button></div>' : "") +
      '<div class="action-row"><div class="action-copy"><strong>Path discovery</strong><span>Ask the contact for its return path.</span></div><button type="button" class="btn sm" data-action="discover-contact" data-pub="' + esc(c.pubkey) + '">Discover</button></div>' +
      '<div class="action-row"><div class="action-copy"><strong>Remove contact</strong><span>Deletes the saved contact from this node.</span></div><button type="button" class="btn sm danger" data-action="remove-contact" data-pub="' + esc(c.pubkey) + '">Remove</button></div>' +
      "</div></div></div></div>";
  }
  function renderNeighborsPane(node) {
    var rows = (node.neighbors || []).map(function (n) {
      return "<tr><td><div class=\"cell-main\">" + avatarFor(n.name || n.pubkey, "sm") + '<div class="cell-copy"><strong>' + esc(n.name || shortPub(n.pubkey)) + '</strong><span class="mono">' + esc(shortPub(n.pubkey, 18)) + "</span></div></div></td>" +
        "<td>" + snrHtml(n.snr) + "</td><td>" + esc(fmtAgo(n.heard_timestamp)) + "</td><td class=\"hide-sm\">" + esc(n.advert_timestamp ? fmtAgo(n.advert_timestamp) : "none") + "</td>" +
        '<td class="actions"><button type="button" class="btn sm" data-action="discover-contact" data-pub="' + esc(n.pubkey) + '">Path</button><button type="button" class="btn sm danger" data-action="remove-neighbor" data-pub="' + esc(n.pubkey) + '">Forget</button></td></tr>';
    }).join("");
    var body = rows || '<tr><td colspan="5">' + emptyState("compass", "No neighbours heard", "Run neighbour discovery from the repeater or wait for adverts.") + "</td></tr>";
    var note = node.kind === "repeater" ? "" : '<div class="inline-note" style="margin-bottom:14px">' + icon("info") + "<span>Neighbour discovery runs on the repeater. This table shows what the selected companion has heard.</span></div>";
    return note + '<div class="toolbar"><span class="context-meta">' + (node.neighbors || []).length + " heard by " + esc(node.name || node.id) + '</span><span class="toolbar-spacer"></span><span class="context-meta">Last heard</span></div>' +
      '<div class="table-panel"><div class="table-wrap"><table class="data-table"><thead><tr><th>Neighbour</th><th>Signal</th><th>Heard</th><th class="hide-sm">Advert</th><th class="actions">Actions</th></tr></thead><tbody>' + body + "</tbody></table></div></div>";
  }
  function renderChannelsPane(node) {
    var list = (node.channels || []).map(function (ch) {
      var hash = ch.hash != null ? "0x" + ("0" + Number(ch.hash).toString(16)).slice(-2).toUpperCase() : "hash pending";
      return '<div class="data-row"><div class="data-row-main">' + avatarFor(ch.name || "#", "sm") + '<strong>' + esc(ch.name) + '</strong><span class="hash">' + esc(hash) + "</span></div>" +
        '<div class="page-actions"><button type="button" class="btn sm" data-action="chat-channel" data-channel="' + esc(ch.name) + '">Chat</button><button type="button" class="btn sm danger" data-action="remove-channel" data-name="' + esc(ch.name) + '">Remove</button></div></div>';
    }).join("");
    var body = list || emptyState("message", "No channels yet", "Add a hashtag channel or a shared key channel for this companion.", true);
    return '<section class="panel form-panel"><div class="panel-head"><div><h3 class="panel-title">Channels</h3><p class="panel-sub">' + esc((node.name || node.id) + " / " + (node.channels || []).length + " configured") + '</p></div><span class="badge">Companion</span></div>' +
      '<div class="data-row-list">' + body + "</div>" +
      '<form class="add-inline-form" id="channelAddForm" data-form="add-channel" data-node="' + esc(node.id) + '">' +
      '<div class="field"><label for="chan_name">Channel name</label><input id="chan_name" name="name" maxlength="63" placeholder="#weather or home" required></div>' +
      '<div class="field"><label for="chan_psk">PSK hex (private only)</label><input id="chan_psk" name="psk_hex" maxlength="128" placeholder="optional"></div>' +
      '<button type="submit" class="btn primary">' + icon("plus") + "Add channel</button></form></section>";
  }
  function renderRegionsPane(node) {
    var list = (node.regions || []).map(function (r) {
      return '<div class="data-row"><div class="data-row-main"><strong>' + esc(r.name) + '</strong><span class="hash">region</span></div><div class="page-actions"><button type="button" class="btn sm danger" data-action="remove-region" data-name="' + esc(r.name) + '">Remove</button></div></div>';
    }).join("");
    var body = list || emptyState("layers", "No regions yet", "Regions scope flood traffic beyond the default region.", true);
    return '<section class="panel form-panel"><div class="panel-head"><div><h3 class="panel-title">Regions and flood scopes</h3><p class="panel-sub">' + esc(node.name || node.id) + '</p></div></div>' +
      '<div class="data-row-list">' + body + "</div>" +
      '<form class="add-inline-form" id="regionAddForm" data-form="add-region" data-node="' + esc(node.id) + '">' +
      '<div class="field"><label for="region_name">Region name</label><input id="region_name" name="name" maxlength="31" placeholder="#oma" required></div>' +
      '<div class="field"><label for="region_psk">Key hex (16 bytes, optional)</label><input id="region_psk" name="psk_hex" maxlength="32"></div>' +
      '<button type="submit" class="btn primary">' + icon("plus") + "Add region</button></form></section>";
  }
  function renderAclPane(node) {
    if (node.kind !== "repeater") {
      return emptyState("shield", "Repeater ACL only", "Select the repeater in node scope to inspect its ACL clients.");
    }
    var rows = (node.acl_clients || []).map(function (c) {
      return "<tr><td><div class=\"cell-main\">" + avatarFor(c.name || c.pubkey, "sm") + '<div class="cell-copy"><strong>' + esc(c.name || shortPub(c.pubkey)) + '</strong><span class="mono">' + esc(shortPub(c.pubkey, 18)) + "</span></div></div></td>" +
        "<td>" + esc(c.permissions) + (c.shared_login ? " shared" : "") + "</td><td>" + esc(fmtAgo(c.last_activity || c.last_timestamp)) + "</td>" +
        '<td class="actions"><button type="button" class="btn sm danger" data-action="remove-acl" data-pub="' + esc(c.pubkey) + '">Remove</button></td></tr>';
    }).join("");
    return '<div class="toolbar"><span class="context-meta">' + (node.acl_clients || []).length + " persisted ACL client" + ((node.acl_clients || []).length === 1 ? "" : "s") + '</span></div>' +
      '<div class="table-panel"><div class="table-wrap"><table class="data-table"><thead><tr><th>Client</th><th>Permissions</th><th>Last activity</th><th class="actions">Actions</th></tr></thead><tbody>' +
      (rows || '<tr><td colspan="4">' + emptyState("shield", "No persisted ACL clients", "Clients appear here after they authenticate with the repeater.") + "</td></tr>") +
      "</tbody></table></div></div>";
  }
  function traceHashSize(t) {
    if (t.flags != null) return 1 << (Number(t.flags) & 3);
    var clean = String(t.path_hashes_hex || "").replace(/\s+/g, "");
    var bytes = clean.length / 2;
    var snrs = (t.path_snrs || []).length;
    if (snrs && bytes >= snrs && bytes % snrs === 0) {
      var guess = bytes / snrs;
      if (guess === 1 || guess === 2 || guess === 4) return guess;
    }
    return 1;
  }
  function traceResultHtml(t, node) {
    var originName = nodeName(t.node_id || node.id);
    var hashSize = traceHashSize(t);
    var clean = String(t.path_hashes_hex || "").replace(/\s+/g, "").toUpperCase();
    var hashChars = hashSize * 2;
    var snrs = t.path_snrs || [];
    var hops = [];
    for (var i = 0; clean && i * hashChars < clean.length; i++) {
      hops.push({ hash: clean.slice(i * hashChars, (i + 1) * hashChars), snr: snrs[i] != null ? Number(snrs[i]) : null });
    }
    var parts = [];
    parts.push('<div class="trace-node origin"><span class="trace-node-label">Origin</span><span class="trace-node-name">' + esc(originName) + "</span></div>");
    hops.forEach(function (hop, index) {
      parts.push('<span class="trace-arrow">' + icon("chevron-right") + "</span>");
      parts.push('<div class="trace-hop"><span class="trace-node-label">Hop ' + (index + 1) + '</span><span class="trace-hop-hash">' + esc(hop.hash) + "</span>" +
        (hop.snr != null ? snrHtml(hop.snr) : '<span class="trace-node-meta">no SNR</span>') + "</div>");
    });
    parts.push('<span class="trace-arrow">' + icon("chevron-right") + "</span>");
    parts.push('<div class="trace-node final"><span class="trace-node-label">Final</span>' +
      snrHtml(Number(t.final_snr || 0)) +
      (t.rssi ? '<span class="trace-node-meta">' + esc(Number(t.rssi)) + " dBm</span>" : "") + "</div>");
    var allSnrs = snrs.map(function (x) { return Number(x); });
    if (t.final_snr != null) allSnrs.push(Number(t.final_snr));
    var low = allSnrs.length ? Math.min.apply(null, allSnrs) : null;
    return '<div class="trace-item"><div class="trace-head"><div><strong>Trace tag ' + esc(t.tag) + "</strong> <span>via " + esc(originName) + '</span></div><span>' + esc(formatIsoDateTime(t.time || "")) + "</span></div>" +
      '<div class="trace-chain">' + parts.join("") + "</div>" +
      '<div class="trace-summary"><span>Hop width: <b>' + esc(hashSize + "-byte") + "</b></span><span>Hops: <b>" + esc(hops.length) + "</b></span>" +
      (low != null ? "<span>Lowest SNR: <b>" + esc(low.toFixed(1)) + " dB</b></span>" : "") + "</div></div>";
  }
  function renderRoutesPane(node) {
    var contacts = node.contacts || [];
    var contactOptions = contacts.map(function (c) {
      return '<option value="' + esc(c.pubkey) + '">' + esc((c.name || shortPub(c.pubkey)) + " (" + shortPub(c.pubkey, 8) + ")") + "</option>";
    }).join("");
    var disc = PATH_DISC.filter(function (r) { return !r.node_id || r.node_id === node.id; }).slice().reverse();
    var traces = TRACES.filter(function (t) { return !t.node_id || t.node_id === node.id; }).slice().reverse();
    var discHtml = disc.length ? disc.slice(0, 8).map(function (r) {
      return '<div class="result-item"><div class="result-item-head"><strong>' + esc(nodeName(node.id)) + " to " + esc(shortPub(r.peer, 12)) + '</strong><span>tag ' + esc(r.tag) + "</span></div>" +
        '<div class="result-kv"><span>return path: <b class="mono">' + esc(r.in_path || "-") + '</b></span><span>learned forward: <b class="mono">' + esc(r.out_path || "pending") + "</b></span></div></div>";
    }).join("") : '<p class="panel-sub">No path discovery results yet.</p>';
    var tracesHtml = traces.length ? traces.slice(0, 8).map(function (t) { return traceResultHtml(t, node); }).join("") : '<p class="panel-sub">No traces captured yet.</p>';
    var traceHash = String(ui.traceHash || "1");
    var hashOptions = [[1, "1 byte"], [2, "2 bytes"], [4, "4 bytes"]].map(function (opt) {
      return '<option value="' + opt[0] + '"' + (traceHash === String(opt[0]) ? " selected" : "") + ">" + opt[1] + "</option>";
    }).join("");
    var sentNote = ui.traceSentPath ? '<div class="inline-note" style="margin-top:12px">' + icon("route") + '<span>Last sent hop path: <b class="mono">' + esc(ui.traceSentPath) + "</b></span></div>" : "";
    var discoveryCard = node.kind === "companion"
      ? '<section class="panel form-panel"><div class="panel-head"><div><h3 class="panel-title">Path discovery</h3><p class="panel-sub">Ask a contact for its return route.</p></div></div>' +
        '<div class="field"><label for="pdContactSel">Contact</label><select id="pdContactSel" name="pubkey">' + (contactOptions || '<option value="">No contacts on this node</option>') + "</select></div>" +
        '<div class="form-actions" style="margin-top:14px"><button type="button" class="btn primary" data-action="run-path-discovery"' + (contacts.length ? "" : " disabled") + ">" + icon("route") + "Run path discovery</button></div>" +
        '<div class="result-list" id="pdResults">' + discHtml + "</div></section>"
      : "";
    return '<div class="route-forms">' + discoveryCard +
      '<section class="panel form-panel"><div class="panel-head"><div><h3 class="panel-title">Trace</h3><p class="panel-sub">Send a direct trace and read per-hop SNR.</p></div></div>' +
      '<div class="form-grid"><div class="field span-2"><label for="traceHops">Hops</label><input id="traceHops" name="hops" value="' + esc(ui.traceHops || "") + '" placeholder="' + (node.kind === "companion" ? "pubkey prefixes or contact names, comma separated" : "pubkey prefixes, comma separated") + '"><span class="hint">' + (node.kind === "companion" ? "Each hop is a hex prefix of the selected hash width, or a contact name." : "Each hop is a hex prefix of the selected hash width.") + "</span></div>" +
      '<div class="field"><label for="traceHashSel">Hop width</label><select id="traceHashSel" name="hash_size">' + hashOptions + "</select></div></div>" +
      '<div class="form-actions" style="margin-top:14px"><button type="button" class="btn" data-action="send-trace">' + icon("route") + "Send trace</button></div>" + sentNote +
      '<div class="result-list" id="traceResults">' + tracesHtml + "</div></section></div>";
  }

  // -- messages view ---------------------------------------------------------
  function conversationsForNode(nodeId) {
    var node = nodeById(nodeId);
    if (!node || node.kind !== "companion") return [];
    var map = {};
    var blockedPubs = {};
    var blockedNames = {};
    function ensure(key, name) {
      if (!map[key]) map[key] = { key: key, nodeId: nodeId, name: name || key, last: null, unread: 0, preview: "", favorite: false, muted: false };
      return map[key];
    }
    (node.channels || []).forEach(function (ch) { ensure(convKey(nodeId, "channel", ch.name), ch.name); });
    (node.contacts || []).forEach(function (c) {
      if (!contactMessageable(c)) {
        if (c.pubkey) blockedPubs[String(c.pubkey).toUpperCase()] = true;
        if (c.name) blockedNames[c.name] = true;
        return;
      }
      ensure(convKey(nodeId, "contact", c.pubkey), c.name || shortPub(c.pubkey));
    });
    MESSAGES.forEach(function (m) {
      if (m.node_id !== nodeId) return;
      if (m.kind === "channel" || m.kind === "channel_data") {
        if (!m.channel_name) return;
      } else {
        if (!m.pubkey && !m.contact_name && !m.sender) return;
        if ((m.pubkey && blockedPubs[String(m.pubkey).toUpperCase()]) || (m.contact_name && blockedNames[m.contact_name])) return;
      }
      var key = convKeyFor(m);
      var info = parseConvKey(key);
      var conv = ensure(key, info.type === "channel" ? info.id : (m.contact_name || m.sender || shortPub(info.id)));
      if (!conv.last || compareMessages(conv.last, m) <= 0) {
        conv.last = m;
        conv.preview = m.kind === "channel_data" ? ("[data " + (m.data_type || "") + "] " + (m.data_hex || "")) : (m.text || "");
      }
      if (!local.seen[messageKey(m)] && m.direction === "in") conv.unread++;
    });
    Object.keys(map).forEach(function (k) {
      var conv = map[k];
      conv.favorite = local.favorites.indexOf(k) >= 0;
      conv.muted = local.muted.indexOf(k) >= 0;
      if (!conv.last) {
        var list = MESSAGES.filter(function (m) { return convKeyFor(m) === k; });
        if (list.length) { conv.last = list[list.length - 1]; conv.preview = list[list.length - 1].text || ""; }
      }
    });
    return Object.keys(map).map(function (k) { return map[k]; }).sort(function (a, b) {
      if (a.favorite !== b.favorite) return a.favorite ? -1 : 1;
      var ta = a.last ? ((a.last.timestamp_ms || 0) || (a.last.timestamp || 0) * 1000) : 0;
      var tb = b.last ? ((b.last.timestamp_ms || 0) || (b.last.timestamp || 0) * 1000) : 0;
      if (ta !== tb) return tb - ta;
      return a.name.localeCompare(b.name);
    });
  }
  function totalUnread() {
    var total = 0;
    allCompanionNodes().forEach(function (n) {
      conversationsForNode(n.id).forEach(function (c) { if (!c.muted) total += c.unread; });
    });
    return total;
  }
  function notifButton() {
    if (!("Notification" in window)) return "";
    if (Notification.permission === "granted") return '<button type="button" class="btn" data-action="notify">' + icon("bell") + "Notifications on</button>";
    if (Notification.permission === "denied") return '<button type="button" class="btn" disabled>' + icon("bell") + "Notifications blocked</button>";
    return '<button type="button" class="btn" data-action="notify">' + icon("bell") + "Enable notifications</button>";
  }
  function renderMessages() {
    var node = selectedNode();
    if (!node || node.kind !== "companion") {
      var comps = allCompanionNodes();
      var pick = comps.filter(function (n) { return n.live; })[0] || comps[0] || null;
      var switchAction = pick
        ? '<button type="button" class="btn primary" data-action="switch-companion">' + icon("message") + "Switch to " + esc(pick.name || pick.id) + "</button>"
        : '<a class="btn primary" href="#/configure/companions">' + icon("plus") + "Add companion</a>";
      $("view").innerHTML = pageHead("Messages", "Conversations", "Channel and direct messages are available on companion nodes.", "") +
        '<section class="panel">' + emptyState("message", "Messages are for companions", comps.length ? "Select a companion in node scope to view its channels and contacts." : "Add a companion to use messaging.", false) +
        '<div class="form-actions" style="justify-content:center;margin-top:16px">' + switchAction + "</div></section>";
      hydrateIcons($("view"));
      return;
    }
    ensureActiveConv(node.id);
    $("view").innerHTML = pageHead("Messages", "Conversations", "Channel and direct messages observed by this station. Browser history stays on this device.",
      notifButton() + '<button type="button" class="btn" data-action="messages-mark-read">' + icon("check") + "Mark read</button>") +
      '<div class="messenger' + (ui.mobileChat ? " chat-open" : "") + '" id="messenger">' +
      '<aside class="msg-sidebar"><div class="msg-side-head"><div class="search-box">' + icon("search") +
      '<input type="search" id="convListSearch" placeholder="Search channels and contacts" value="' + esc(ui.convSearch) + '"></div></div>' +
      '<div class="msg-side-scroll" id="convList"></div>' +
      '<div class="msg-side-foot"><span id="mirrorInfo">' + MESSAGES.length + " messages mirrored</span>" +
      '<button type="button" class="link-btn" data-action="clear-local">Clear browser history</button></div></aside>' +
      '<section class="chat-pane" id="chatPane">' +
      '<div id="chatHead"></div>' +
      '<div class="filter-bar" id="chatFilterBar"><div class="search-box">' + icon("search") + '<input type="search" id="chatSearch" data-filter="chat" placeholder="Filter loaded messages" value="' + esc(ui.chatFilter) + '"></div></div>' +
      '<div class="chat-body" id="chatBody" aria-live="polite"></div>' +
      '<form class="composer" id="sendForm" data-form="send-message"><div class="composer-box"><textarea id="msgText" rows="2" maxlength="1024" placeholder="Type a message. Enter sends, Shift+Enter adds a line."></textarea>' +
      '<div class="composer-foot"><span class="composer-hint" id="byteHint">0 bytes</span><button type="submit" class="composer-send" id="sendBtn" aria-label="Send message" disabled>' + icon("send") + "</button></div></div></form>" +
      "</section></div>";
    hydrateIcons($("view"));
    renderConversationList();
    renderChatHead();
    var textarea = $("msgText");
    if (textarea) {
      textarea.value = local.drafts[ui.convKey] || "";
      if (textarea === document.activeElement) textarea.focus();
    }
    renderChatMessages(true);
    updateComposer();
  }
  function ensureActiveConv(nodeId) {
    var convs = conversationsForNode(nodeId);
    var match = convs.filter(function (c) { return c.key === ui.convKey; })[0];
    if (match) return match;
    var last = local.lastConvKey && parseConvKey(local.lastConvKey).nodeId === nodeId ? convs.filter(function (c) { return c.key === local.lastConvKey; })[0] : null;
    var chosen = last || convs.filter(function (c) { return parseConvKey(c.key).type === "channel"; })[0] || convs[0];
    ui.convKey = chosen ? chosen.key : "";
    return chosen || null;
  }
  function renderConversationList() {
    var box = $("convList");
    if (!box || !S) return;
    var nodeId = selectedNodeId();
    var query = ui.convSearch.toLowerCase();
    var convs = conversationsForNode(nodeId).filter(function (c) {
      return !query || (c.name + " " + c.preview).toLowerCase().indexOf(query) >= 0;
    });
    var groups = [
      { label: "Favorites", items: convs.filter(function (c) { return c.favorite; }) },
      { label: "Channels", items: convs.filter(function (c) { return !c.favorite && parseConvKey(c.key).type === "channel"; }) },
      { label: "Contacts", items: convs.filter(function (c) { return !c.favorite && parseConvKey(c.key).type === "contact"; }) }
    ];
    var html = "";
    groups.forEach(function (group) {
      if (!group.items.length) return;
      html += '<div class="conv-group"><div class="conv-group-label">' + esc(group.label) + "</div>" + group.items.map(function (c) {
        var isChannel = parseConvKey(c.key).type === "channel";
        return '<button type="button" class="conv-row' + (isChannel ? " channel" : "") + (c.key === ui.convKey ? " active" : "") + '" data-conv="' + esc(c.key) + '">' +
          avatarFor(isChannel ? "#" + c.name.replace(/^#/, "") : c.name) +
          '<span class="conv-main"><span class="conv-top"><span class="conv-name">' + esc(c.name) + '</span><span class="conv-time">' + esc(c.last ? clockLabel(c.last.timestamp || (c.last.timestamp_ms || 0) / 1000) : "") + "</span></span>" +
          '<span class="conv-bottom"><span class="conv-preview">' + esc((c.muted ? "Muted: " : "") + (c.preview || "No messages yet")) + "</span>" +
          (c.unread ? '<span class="conv-unread">' + c.unread + "</span>" : "") + "</span></span></button>";
      }).join("") + "</div>";
    });
    box.innerHTML = html || emptyState("message", query ? "No conversations match" : "No channels or contacts yet", query ? "Try a different search." : "Add a channel or contact in Network to begin.", true);
    var info = $("mirrorInfo");
    if (info) info.textContent = MESSAGES.length + " messages mirrored";
  }
  function activeConversation() {
    var nodeId = selectedNodeId();
    var convs = conversationsForNode(nodeId);
    for (var i = 0; i < convs.length; i++) if (convs[i].key === ui.convKey) return convs[i];
    return null;
  }
  function renderChatHead() {
    var head = $("chatHead");
    if (!head) return;
    var conv = activeConversation();
    if (!conv) {
      head.innerHTML = "";
      var filter = $("chatFilterBar");
      if (filter) filter.hidden = true;
      return;
    }
    var info = parseConvKey(conv.key);
    var node = nodeById(conv.nodeId);
    var sub = nodeName(conv.nodeId) + " / " + (info.type === "channel" ? "channel" : "direct") +
      (info.type === "contact" ? " / " + shortPub(info.id, 12) : "") +
      (conv.last ? " / last " + clockLabel(conv.last.timestamp || (conv.last.timestamp_ms || 0) / 1000) : "");
    var isFav = local.favorites.indexOf(conv.key) >= 0;
    head.innerHTML = '<div class="chat-head"><button type="button" class="icon-btn chat-back" data-action="chat-back" aria-label="Back to conversations">' + icon("arrow-left") + "</button>" +
      avatarFor(info.type === "channel" ? "#" + conv.name.replace(/^#/, "") : conv.name) +
      '<div class="chat-title-wrap"><div class="chat-title">' + esc(conv.name) + '</div><div class="chat-sub">' + esc(sub) + "</div></div>" +
      '<button type="button" class="icon-btn' + (isFav ? " active" : "") + '" data-action="toggle-favorite" aria-label="Toggle favorite" title="' + (isFav ? "Remove favorite" : "Add favorite") + '" aria-pressed="' + (isFav ? "true" : "false") + '">' + icon("star") + "</button>" +
      '<button type="button" class="icon-btn' + (conv.muted ? " active" : "") + '" data-action="toggle-mute" aria-label="Toggle mute" title="' + (conv.muted ? "Unmute conversation" : "Mute conversation") + '" aria-pressed="' + (conv.muted ? "true" : "false") + '">' + icon("bell") + "</button></div>";
    hydrateIcons(head);
    var fbar = $("chatFilterBar");
    if (fbar) fbar.hidden = false;
  }
  function renderChatMessages(forceScroll) {
    var box = $("chatBody");
    if (!box) return;
    var conv = activeConversation();
    if (!conv) {
      box.innerHTML = '<div class="chat-empty">' + emptyState("message", "Select a conversation", "Pick a channel or contact to read and send messages.") + "</div>";
      return;
    }
    var filter = String(ui.chatFilter || "").toLowerCase();
    var msgs = MESSAGES.filter(function (m) {
      if (convKeyFor(m) !== conv.key) return false;
      if (!filter) return true;
      return (String(m.text || "") + " " + String(m.sender || "") + " " + String(m.contact_name || "")).toLowerCase().indexOf(filter) >= 0;
    }).sort(compareMessages);
    if (!msgs.length) {
      box.innerHTML = emptyState("message", filter ? "No messages match" : "No messages yet", filter ? "Clear the filter to see the full conversation." : "History received while this page is open is mirrored in this browser.", true);
      return;
    }
    var firstUnread = -1;
    for (var i = 0; i < msgs.length; i++) {
      if (msgs[i].direction === "in" && !local.seen[messageKey(msgs[i])]) { firstUnread = i; break; }
    }
    var html = "";
    var lastDay = "";
    msgs.forEach(function (m, idx) {
      var ms = msgMs(m);
      var day = dayLabel(ms || (S && S.device && S.device.epoch ? Number(S.device.epoch) * 1000 : 0));
      if (day && day !== lastDay) {
        html += '<div class="day-divider">' + esc(day) + "</div>";
        lastDay = day;
      }
      if (idx === firstUnread) html += '<div class="day-divider">Unread</div>';
      var isOut = m.direction === "out";
      var sender = isOut ? (m.sender || nodeName(m.node_id)) : (m.sender || m.contact_name || shortPub(m.pubkey));
      var body = m.kind === "channel_data" ? ("[data " + esc(m.data_type || "") + "] " + esc(m.data_hex || "")) : linkify(esc(m.text || ""));
      var meta = [];
      meta.push('<span>' + esc(clockLabel(m.timestamp || (m.timestamp_ms || 0) / 1000)) + "</span>");
      meta.push('<span class="sep"></span><span>' + esc(m.is_flood ? "flood" : "direct") + "</span>");
      if (m.hops) meta.push('<span class="sep"></span><span>' + esc(m.hops + " hops") + "</span>");
      if (m.path) meta.push('<span class="sep"></span><span>path ' + esc(m.path) + "</span>");
      if (Number(m.snr || 0) || Number(m.rssi || 0)) meta.push('<span class="sep"></span><span>SNR ' + esc(Number(m.snr || 0).toFixed(1)) + " / RSSI " + esc(m.rssi || 0) + "</span>");
      if (isOut) {
        var status = m.status === "acked" ? "acked" : (m.status || "sent");
        meta.push('<span class="sep"></span><span' + (m.status === "acked" ? ' class="acked"' : "") + ">" + esc(status) + (m.ack ? " / ack " + esc(m.ack) : "") + (m.trip_ms ? " / " + esc(m.trip_ms) + " ms" : "") + "</span>");
      } else if (m.attempt) {
        meta.push('<span class="sep"></span><span>attempt ' + esc(m.attempt) + "</span>");
      }
      html += '<div class="msg-item' + (isOut ? " out" : "") + '">' +
        (!isOut && (parseConvKey(conv.key).type === "channel" || m.contact_name) ? '<button type="button" class="msg-sender" data-mention="' + esc(sender) + '">' + esc(sender) + "</button>" : "") +
        '<div class="msg-bubble">' + body + "</div>" + '<div class="msg-meta">' + meta.join("") + "</div></div>";
    });
    box.innerHTML = html;
    msgs.forEach(function (m) { if (m.direction === "in") local.seen[messageKey(m)] = Date.now(); });
    var seenKeys = Object.keys(local.seen);
    if (seenKeys.length > 1400) seenKeys.slice(0, seenKeys.length - 1200).forEach(function (k) { delete local.seen[k]; });
    local.lastConvKey = conv.key;
    saveLocalSoon();
    if (forceScroll || box.getAttribute("data-conv") !== conv.key) box.scrollTop = box.scrollHeight;
    box.setAttribute("data-conv", conv.key);
    renderConversationList();
    updateChrome();
  }
  function updateComposer() {
    var input = $("msgText");
    var hint = $("byteHint");
    var btn = $("sendBtn");
    if (!input || !hint || !btn) return;
    var info = ui.convKey ? parseConvKey(ui.convKey) : null;
    if (!info) {
      hint.textContent = "Select a conversation";
      hint.className = "composer-hint";
      btn.disabled = true;
      return;
    }
    var text = input.value || "";
    var node = nodeById(info.nodeId);
    var hard = 156;
    if (info.type === "channel") hard = Math.max(1, 156 - byteLen((node && node.name) || "node") - 2);
    var len = byteLen(text);
    var tone = len > hard ? " over" : len >= hard ? " warn" : "";
    hint.className = "composer-hint" + tone;
    if (len > hard) hint.textContent = len + " / " + hard + " bytes / too long";
    else if (len >= hard) hint.textContent = len + " / " + hard + " bytes / limit reached";
    else if (len >= 140) hint.textContent = len + " / " + hard + " bytes / multi-hop may not deliver";
    else hint.textContent = len + " / " + hard + " bytes";
    btn.disabled = !text.trim() || len > hard;
  }
  function notifyMessage(m) {
    var node = nodeById(m.node_id);
    if (!node || node.kind !== "companion") return;
    updateChrome();
    if (!("Notification" in window) || Notification.permission !== "granted") return;
    if (document.visibilityState === "visible" && ui.page === "messages" && convKeyFor(m) === ui.convKey) return;
    try {
      new Notification("mcmpy: " + (m.sender || m.contact_name || "message"), { body: String(m.text || "").slice(0, 160) });
    } catch (e) { /* ignore */ }
  }
  function openConversation(nodeId, type, id) {
    if (nodeId) local.nodeId = nodeId;
    if (type === "contact") {
      var targetNode = nodeById(nodeId || selectedNodeId());
      var targetContact = contactByPub(targetNode, id);
      if (targetContact && !contactMessageable(targetContact)) {
        toast("This contact type cannot be messaged", true);
        return;
      }
    }
    ui.convKey = convKey(nodeId || selectedNodeId(), type, id);
    ui.mobileChat = true;
    local.lastConvKey = ui.convKey;
    saveLocalSoon();
    if (ui.page !== "messages") {
      ui.pendingChatOpen = true;
      location.hash = "#/messages";
    } else {
      renderMessages();
    }
  }
  function updateMessagesLive() {
    if (!S) return;
    if (ui.page === "messages") {
      ensureActiveConv(selectedNodeId());
      renderConversationList();
      renderChatMessages(false);
      var head = $("chatHead");
      var conv = activeConversation();
      if (head && conv) renderChatHead();
      updateComposer();
    } else {
      updateChrome();
    }
    var info = $("mirrorInfo");
    if (info) info.textContent = MESSAGES.length + " messages mirrored";
  }

  // -- traffic view ----------------------------------------------------------

  function packetStats() {
    var types = {}, routes = {}, snrs = [], rssis = null, newest = 0;
    PACKETS.forEach(function (p) {
      var type = p.payload_type_name || String(p.payload_type);
      var route = p.route_name || String(p.route);
      types[type] = (types[type] || 0) + 1;
      routes[route] = (routes[route] || 0) + 1;
      if (p.snr != null) snrs.push(Number(p.snr));
      if (p.rssi) rssis = rssis == null ? Number(p.rssi) : Math.max(rssis, Number(p.rssi));
      newest = Math.max(newest, Number(p.seq || 0));
    });
    function top(obj) {
      return Object.keys(obj).map(function (k) { return [k, obj[k]]; }).sort(function (a, b) { return b[1] - a[1]; });
    }
    return { types: top(types), routes: top(routes), snrs: snrs, rssis: rssis, newest: newest };
  }
  function packetBySeq(seq) {
    for (var i = 0; i < PACKETS.length; i++) if (Number(PACKETS[i].seq) === Number(seq)) return PACKETS[i];
    return null;
  }
  function selectedPacket() {
    var p = ui.selectedPacket ? packetBySeq(ui.selectedPacket) : null;
    if (p) return p;
    return PACKETS.length ? PACKETS[PACKETS.length - 1] : null;
  }
  function pulseBarsHtml(history) {
    var slots = 36;
    var points = (history || []).slice(-(slots + 1));
    if (points.length < 2) return '<div class="pulse-empty">Waiting for activity history</div>';
    var bars = [];
    var max = 1;
    for (var i = 1; i < points.length; i++) {
      var drx = Math.max(0, Number(points[i].rx_total || 0) - Number(points[i - 1].rx_total || 0));
      var dtx = Math.max(0, Number(points[i].tx_total || 0) - Number(points[i - 1].tx_total || 0));
      var total = drx + dtx;
      max = Math.max(max, total);
      bars.push({ total: total, rx: drx, tx: dtx, time: points[i].time || "" });
    }
    var out = [];
    for (var empty = bars.length; empty < slots; empty++) out.push('<span class="pulse-bar-empty"></span>');
    bars.forEach(function (b) {
      var h = Math.max(4, Math.round((b.total / max) * 100));
      var when = b.time ? formatIsoTime(b.time) : "";
      out.push('<span class="pulse-bar' + (b.tx > b.rx ? " tx" : "") + '" style="height:' + h + '%" title="' + esc((when ? when + ": " : "") + "+" + b.rx + " RX / +" + b.tx + " TX") + '"></span>');
    });
    return out.join("");
  }
  function radioHeadline(rad) {
    var presets = (rad && rad.presets) || [];
    if (presets.length === 1) return Number(presets[0].freq_mhz || 0).toFixed(3) + " MHz / SF" + presets[0].sf;
    if (presets.length > 1) return presets.length + " automatic presets / " + (rad.visit_ms || "-") + " ms visits";
    return "No live radio presets";
  }
  function renderTraffic() {
    var stats = packetStats();
    var rad = (S && S.radio) || {};
    var history = (S && S.history) || [];
    var lastTime = history.length ? formatIsoDateTime(history[history.length - 1].time || "") : "";
    var avg = stats.snrs.length ? (stats.snrs.reduce(function (a, b) { return a + b; }, 0) / stats.snrs.length) : 0;
    var view = pageHead("Radio and packets", "Traffic", "Live packet stream, RF context, adverts and recorded errors for this station.",
      '<button type="button" class="btn" data-action="toggle-packet-pause">' + icon(ui.pktPaused ? "play" : "pause") + (ui.pktPaused ? "Resume stream" : "Pause stream") + "</button>") +
      '<div class="metric-band">' +
      '<div class="metric"><div class="metric-label">Packets in mirror</div><div class="metric-value">' + PACKETS.length + '</div><div class="metric-sub">device ring ' + Number((S && S.counts && S.counts.packets) || PACKETS.length) + "</div></div>" +
      '<div class="metric"><div class="metric-label">Payload types</div><div class="metric-value">' + esc(stats.types.slice(0, 2).map(function (x) { return x[0] + " " + x[1]; }).join(" / ") || "-") + '</div><div class="metric-sub">' + stats.types.length + " types observed</div></div>" +
      '<div class="metric"><div class="metric-label">Routes</div><div class="metric-value">' + esc(stats.routes.slice(0, 2).map(function (x) { return x[0] + " " + x[1]; }).join(" / ") || "-") + '</div><div class="metric-sub">' + (stats.routes.length ? "flood and direct mix" : "no packets yet") + "</div></div>" +
      '<div class="metric"><div class="metric-label">Signal</div><div class="metric-value">' + (stats.snrs.length ? esc(avg.toFixed(1)) + " dB" : "-") + '</div><div class="metric-sub">' + (stats.rssis != null ? "best RSSI " + esc(stats.rssis) + " dBm" : "no SNR samples") + "</div></div>" +
      "</div>" +
      '<section class="panel pulse-panel"><div class="pulse-head"><div><span class="eyebrow">RF context</span><h2 class="panel-title">' + esc(radioHeadline(rad)) + '</h2><p class="panel-sub">RX and TX counter movement between history samples<span id="pulseLastSample">' + (lastTime ? " / last sample " + esc(formatIsoDateTime(lastTime)) : "") + '</span></p></div><div class="tag-row">' +
      badge("Noise " + (rad.noise_floor_dbm != null ? rad.noise_floor_dbm + " dBm" : "n/a")) +
      badge("CAD busy " + (rad.cad_busy_count != null ? rad.cad_busy_count : 0)) +
      badge("Presets " + ((rad.presets || []).length)) +
      badge(rad.initialized ? "Radio ready" : "Not initialized", rad.initialized ? "ok" : "danger") +
      '</div></div><div class="pulse-chart-wrap"><div class="pulse-chart" id="pulseChart">' + pulseBarsHtml(history) + '</div></div><div class="pulse-axis"><span>RX history</span><span>' + history.length + ' samples</span><span>Now</span></div></section>' +
      '<div class="traffic-layout"><div class="stream-panel"><div class="stream-head"><div><h2>Packet stream</h2><p class="panel-sub">Device RAM ring mirrored in this browser. Select a packet for payload and raw hex.</p></div><span class="badge" id="streamCount">' + PACKETS.length + ' captured</span></div>' +
      '<div class="filter-bar"><div class="search-box">' + icon("search") + '<input type="search" id="pktSearch" placeholder="Search hash, type, path" value="' + esc(ui.pktSearch) + '"></div>' +
      '<select id="pktTypeSel" aria-label="Filter packet type"><option value="">All types</option>' + packetTypeOptions() + "</select>" +
      '<select id="pktRouteSel" aria-label="Filter route"><option value="">All routes</option><option value="Flood"' + (ui.pktRoute === "Flood" ? " selected" : "") + '>Flood</option><option value="Direct"' + (ui.pktRoute === "Direct" ? " selected" : "") + '>Direct</option></select>' +
      '<label class="switch-field" style="margin-left:auto"><input type="checkbox" id="pktPause"' + (ui.pktPaused ? " checked" : "") + '><span class="switch"></span><span class="switch-copy"><strong>Pause</strong></span></label></div>' +
      '<div class="packet-list" id="pktRows">' + renderPacketRowsHtml() + '</div></div>' +
      '<aside class="inspector-panel" id="packetInspector">' + renderPacketInspectorHtml() + "</aside></div>" +
      '<div class="traffic-secondary grid-2">' +
      '<section class="panel"><div class="panel-head"><div><h3 class="panel-title">Recent adverts</h3><p class="panel-sub">Zero-hop and flood adverts captured by the station</p></div><span class="badge">' + (S && S.adverts ? S.adverts.length : ADVERTS.length) + "</span></div><div class=\"mini-feed\" id=\"advertFeed\">" + renderAdvertFeedHtml() + "</div></section>" +
      '<section class="panel"><div class="panel-head"><div><h3 class="panel-title">Recorded errors</h3><p class="panel-sub">Device and node errors from the kernel rings</p></div><span class="badge ' + (errorsList().length ? "danger" : "") + '">' + errorsList().length + "</span></div><div class=\"mini-feed\" id=\"errorFeed\">" + renderErrorFeedHtml() + "</div></section>" +
      "</div>";
    $("view").innerHTML = view;
    hydrateIcons($("view"));
  }
  function packetTypeOptions() {
    var seen = {};
    PACKETS.forEach(function (p) { seen[p.payload_type_name || String(p.payload_type)] = 1; });
    return Object.keys(seen).sort().map(function (t) {
      return '<option value="' + esc(t) + '"' + (ui.pktType === t ? " selected" : "") + ">" + esc(t) + "</option>";
    }).join("");
  }
  function filteredPackets() {
    var q = String(ui.pktSearch || "").toLowerCase();
    return PACKETS.filter(function (p) {
      var hay = [p.payload_type_name, p.route_name, p.packet_hash, p.path, p.payload_hex, p.sender, p.origin_id].join(" ").toLowerCase();
      return (!q || hay.indexOf(q) >= 0) &&
        (!ui.pktType || (p.payload_type_name || String(p.payload_type)) === ui.pktType) &&
        (!ui.pktRoute || (p.route_name || p.route) === ui.pktRoute);
    }).slice(-80).reverse();
  }
  function renderPacketRowsHtml() {
    var rows = filteredPackets();
    if (!rows.length) return emptyState("activity", ui.pktSearch || ui.pktType || ui.pktRoute ? "No packets match" : "No packets captured yet", ui.pktSearch || ui.pktType || ui.pktRoute ? "Adjust the filters to see more of the stream." : "Traffic appears as the radio receives and transmits frames.", true);
    var current = selectedPacket();
    return rows.map(function (p) {
      var selected = current && Number(p.seq) === Number(current.seq);
      return '<button type="button" class="packet-row' + (selected ? " selected" : "") + '" data-packet-seq="' + esc(p.seq) + '">' +
        '<span class="dir-chip ' + (p.direction === "tx" ? "tx" : "") + '">' + esc(p.direction || "rx") + "</span>" +
        '<span class="packet-type">' + esc(p.payload_type_name || p.payload_type) + "</span>" +
        '<span class="packet-dim packet-route">' + esc(p.route_name || p.route) + "</span>" +
        '<span class="packet-dim packet-signal" title="' + esc((Number(p.hops) || 0) + " hops, SNR " + Number(p.snr || 0).toFixed(1) + " dB") + '">' + esc(Number(p.hops) || 0) + "h / " + esc(Number(p.snr || 0).toFixed(1)) + "</span>" +
        '<span class="packet-dim">' + esc(p.path || "-") + "</span>" +
        '<span class="packet-hash">' + esc(p.packet_hash || "") + "</span></button>";
    }).join("");
  }
  function renderPacketInspectorHtml() {
    var p = selectedPacket();
    if (!p) {
      return '<div class="inspector-head"><div><h2>Packet inspector</h2><p>Select a packet from the stream</p></div></div><div class="inspector-body">' + emptyState("activity", "No packet selected", "Payload, path and raw frame bytes appear here.", true) + "</div>";
    }
    var when = p.timestamp_ms ? formatMsTime(p.timestamp_ms) : "";
    return '<div class="inspector-head"><div><span class="eyebrow">' + esc(p.direction === "tx" ? "Transmit" : "Receive") + (when ? " / " + esc(when) : "") + '</span><h2>' + esc(p.payload_type_name || ("Type " + p.payload_type)) + '</h2><p>' + esc(p.route_name || p.route) + (p.forwarded ? " / forwarded" : "") + (p.dropped ? " / dropped" : "") + "</p></div>" + badge(p.direction === "tx" ? "TX" : "RX", p.direction === "tx" ? "info" : "") + '</div><div class="inspector-body"><dl class="data-list compact">' +
      "<div><dt>Packet hash</dt><dd class=\"mono\">" + esc(p.packet_hash || "-") + "</dd></div>" +
      "<div><dt>Hops</dt><dd>" + esc(p.hops != null ? p.hops : 0) + " / " + esc((p.path_hash_size || 1) + "-byte hashes") + "</dd></div>" +
      "<div><dt>Signal</dt><dd>" + esc(Number(p.snr || 0).toFixed(1)) + " dB SNR / " + esc(p.rssi || 0) + " dBm</dd></div>" +
      "<div><dt>Path</dt><dd class=\"mono\">" + esc(p.path || "-") + "</dd></div>" +
      "<div><dt>Origin node</dt><dd>" + esc(p.origin_id ? nodeName(p.origin_id) : "device / on-air") + "</dd></div>" +
      "<div><dt>Payload size</dt><dd>" + esc(p.payload_len != null ? p.payload_len : (p.payload_hex ? Math.ceil(String(p.payload_hex).length / 2) : "-")) + " bytes</dd></div></dl>" +
      '<div class="hex-label"><span>Payload hex</span><button type="button" class="link-btn" data-copy="' + esc(p.payload_hex || "") + '">Copy</button></div>' +
      '<pre class="hex-block">' + esc(p.payload_hex || "(empty)") + "</pre>" +
      '<div class="hex-label"><span>Raw frame</span><button type="button" class="link-btn" data-copy="' + esc(p.raw_hex || "") + '">Copy</button></div>' +
      '<pre class="hex-block">' + esc(p.raw_hex || "(empty)") + "</pre></div>";
  }
  function renderAdvertFeedHtml() {
    var list = ADVERTS.length ? ADVERTS : ((S && S.adverts) || []);
    if (!list.length) return emptyState("radio", "No adverts captured", "Adverts heard on air appear here.", true);
    return list.slice(-10).reverse().map(function (a) {
      var name = a.name || shortPub(a.pubkey);
      return '<div class="mini-feed-item"><span class="attention-icon">' + icon("radio") + '</span><div class="mini-feed-copy"><strong>' + esc(name) + "</strong><p>" + esc("type " + (a.adv_type != null ? a.adv_type : "-") + " / " + (a.verified ? "verified" : "unverified")) + " / SNR " + esc(Number(a.snr || 0).toFixed(1)) + ' dB</p><p class="mono">' + esc(shortPub(a.pubkey, 22)) + '</p></div><span class="mini-feed-side">' + esc(a.time ? formatIsoTime(a.time) : (a.timestamp ? fmtAgo(a.timestamp) : "")) + "</span></div>";
    }).join("");
  }
  function renderErrorFeedHtml() {
    var errs = errorsList().slice().reverse();
    if (!errs.length) return emptyState("shield", "No errors recorded", "Kernel and node errors appear here if something fails.", true);
    return errs.map(function (e) {
      return '<div class="mini-feed-item error-item"><div class="mini-feed-copy"><strong>' + esc(e.where) + "</strong><p>" + esc(e.error) + "</p></div></div>";
    }).join("");
  }
  function updateTrafficLive() {
    if (!S || ui.page !== "traffic" || !$("view") || !$("pulseChart")) { if (ui.page === "traffic") renderTraffic(); return; }
    if (ui.pktPaused) {
      var chip = $("streamCount");
      if (chip) chip.textContent = PACKETS.length + " captured / paused";
      return;
    }
    var stats = packetStats();
    var metrics = document.querySelectorAll("#view .metric-band .metric");
    if (metrics.length === 4) {
      metrics[0].querySelector(".metric-value").textContent = PACKETS.length;
      metrics[0].querySelector(".metric-sub").textContent = "device ring " + Number((S.counts && S.counts.packets) || PACKETS.length);
      metrics[1].querySelector(".metric-value").textContent = stats.types.slice(0, 2).map(function (x) { return x[0] + " " + x[1]; }).join(" / ") || "-";
      metrics[1].querySelector(".metric-sub").textContent = stats.types.length + " types observed";
      metrics[2].querySelector(".metric-value").textContent = stats.routes.slice(0, 2).map(function (x) { return x[0] + " " + x[1]; }).join(" / ") || "-";
      var avg = stats.snrs.length ? (stats.snrs.reduce(function (a, b) { return a + b; }, 0) / stats.snrs.length) : 0;
      metrics[3].querySelector(".metric-value").textContent = stats.snrs.length ? avg.toFixed(1) + " dB" : "-";
      metrics[3].querySelector(".metric-sub").textContent = stats.rssis != null ? "best RSSI " + stats.rssis + " dBm" : "no SNR samples";
    }
    var chart = $("pulseChart");
    if (chart) chart.innerHTML = pulseBarsHtml(S.history || []);
    var history = S.history || [];
    var lastLabel = history.length ? formatIsoDateTime(history[history.length - 1].time || "") : "";
    var lastSample = $("pulseLastSample");
    if (lastSample) lastSample.textContent = lastLabel ? " / last sample " + lastLabel : "";
    var rows = $("pktRows");
    if (rows) rows.innerHTML = renderPacketRowsHtml();
    var inspector = $("packetInspector");
    if (inspector) inspector.innerHTML = renderPacketInspectorHtml();
    var count = $("streamCount");
    if (count) count.textContent = PACKETS.length + " captured";
    var feed = $("advertFeed");
    if (feed) feed.innerHTML = renderAdvertFeedHtml();
    var errors = $("errorFeed");
    if (errors) errors.innerHTML = renderErrorFeedHtml();
    hydrateIcons($("view"));
  }
  function renderPacketRows() {
    var rows = $("pktRows");
    if (rows) {
      rows.innerHTML = renderPacketRowsHtml();
      hydrateIcons(rows);
    }
    var inspector = $("packetInspector");
    if (inspector) {
      inspector.innerHTML = renderPacketInspectorHtml();
      hydrateIcons(inspector);
    }
  }
  function togglePacketPause() {
    ui.pktPaused = !ui.pktPaused;
    toast(ui.pktPaused ? "Packet stream paused" : "Packet stream resumed");
    if (ui.page === "traffic") {
      var btn = document.querySelector('#view [data-action="toggle-packet-pause"]');
      if (btn) btn.innerHTML = icon(ui.pktPaused ? "play" : "pause") + (ui.pktPaused ? "Resume stream" : "Pause stream");
      hydrateIcons(btn);
      var chk = $("pktPause");
      if (chk) chk.checked = ui.pktPaused;
      if (!ui.pktPaused) updateTrafficLive();
    }
  }

  // -- configure view --------------------------------------------------------

  var CONFIG_TABS = [
    ["radio", "Radio", "radio"],
    ["repeater", "Repeater", "cpu"],
    ["companions", "Companions", "layers"],
    ["console", "Advanced console", "terminal"],
    ["wifi", "WiFi status", "wifi"],
    ["security", "Security", "shield"],
    ["backup", "Backup", "database"],
    ["power", "Power and manager", "power"]
  ];
  function configTabLabel(id) {
    for (var i = 0; i < CONFIG_TABS.length; i++) if (CONFIG_TABS[i][0] === id) return CONFIG_TABS[i][1];
    return "";
  }
  function fmtInputNum(v) {
    var n = Number(v);
    if (!isFinite(n)) return "";
    return String(Number(n.toFixed(6)));
  }
  function badgeIf(condition, text, cls) { return condition ? badge(text, cls) : ""; }
  function liveRadioNodes() {
    return allNodes().filter(function (n) { return n.live && n.radio; });
  }
  function selectedRadioNode() {
    var list = liveRadioNodes();
    if (!list.length) return null;
    for (var i = 0; i < list.length; i++) {
      if (list[i].id === ui.radioNodeId) return list[i];
    }
    for (var j = 0; j < list.length; j++) {
      if (list[j].id === "repeater") { ui.radioNodeId = list[j].id; return list[j]; }
    }
    ui.radioNodeId = list[0].id;
    return list[0];
  }
  function radioValuesFromState(node) {
    var rad = (node && node.radio) || {};
    return {
      node_id: node ? node.id : "",
      freq_mhz: Number(rad.freq_mhz != null ? rad.freq_mhz : (rad.freq_khz ? rad.freq_khz / 1000 : 869.618)),
      bw_hz: Number(rad.bw_hz || 62500),
      sf: Number(rad.sf != null ? rad.sf : 8),
      cr: Number(rad.cr != null ? rad.cr : 5),
      tx_power: Number(rad.tx_power != null ? rad.tx_power : 22),
      preamble: Number(rad.preamble_setting != null ? rad.preamble_setting : 0),
      tx_duty_cycle: Number(node && node.tx_duty_cycle != null ? node.tx_duty_cycle : 50)
    };
  }
  function radioFormValues() {
    if (!$("rad_freq") || !$("rad_bw")) return null;
    return {
      freq_mhz: parseFloat($("rad_freq").value),
      bw_hz: parseInt($("rad_bw").value, 10),
      sf: parseInt($("rad_sf").value, 10),
      cr: parseInt($("rad_cr").value, 10),
      tx_power: parseInt($("rad_tx").value, 10),
      preamble: parseInt($("rad_pre").value, 10),
      tx_duty_cycle: parseFloat($("rad_duty").value)
    };
  }
  function numbersDiffer(a, b) {
    var na = Number(a), nb = Number(b);
    if (isNaN(na) && isNaN(nb)) return false;
    if (isNaN(na) || isNaN(nb)) return true;
    return Math.abs(na - nb) > 0.000001;
  }
  function radioChangedCount() {
    var baseline = ui.radioBaseline;
    var current = radioFormValues();
    if (!baseline || !current) return 0;
    var count = 0;
    Object.keys(current).forEach(function (key) { if (numbersDiffer(baseline[key], current[key])) count++; });
    return count;
  }
  function radioDirty() { return ui.radioBaseline !== null && radioChangedCount() > 0; }
  function radioPreambleHint() {
    var sf = $("rad_sf") ? parseInt($("rad_sf").value, 10) : 8;
    var auto = sf > 8 ? 16 : 32;
    var el = $("radPreHint");
    if (el) el.textContent = "0 or blank uses automatic preamble (" + auto + " symbols for SF" + sf + ").";
  }
  function derivedPresetRowsHtml(rad) {
    var presets = (rad && rad.presets) || [];
    if (!presets.length) return '<p class="panel-sub">No live nodes define a radio preset yet.</p>';
    var current = (rad && rad.current) || null;
    return presets.map(function (preset, i) {
      var names = (preset.nodes || []).map(function (n) { return n.name || n.id; }).join(", ");
      var listening = current && current.freq_khz === preset.freq_khz && current.bw_hz === preset.bw_hz && current.sf === preset.sf;
      return '<div class="radio-foot"><span class="note">' +
        esc("Preset " + (i + 1) + ": " + Number(preset.freq_mhz || 0).toFixed(3) + " MHz / BW " + (Number(preset.bw_hz || 0) / 1000) + " kHz / SF" + preset.sf + " / max preamble " + preset.preamble) +
        " / " + esc(names) + "</span>" + (listening ? badge("Listening now", "ok") : "") + "</div>";
    }).join("");
  }
  function renderRadioSection() {
    var nodes = liveRadioNodes();
    var rad = (S && S.radio) || {};
    var dev = (S && S.device) || {};
    var selected = selectedRadioNode();
    var presets = rad.presets || [];
    var summary = '<section class="panel"><div class="panel-head"><div><h3 class="panel-title">Automatic radio sharing</h3><p class="panel-sub">Derived from each node&#39;s frequency, bandwidth and spreading factor</p></div>' +
      badge(presets.length > 1 ? "Time-sharing " + presets.length + " presets" : (presets.length ? "1 preset" : "No live nodes"), presets.length > 1 ? "warn" : (presets.length ? "ok" : "pending")) + '</div>' +
      (presets.length > 1 ? '<p class="panel-sub">Both presets receive equal listening visits. There is no priority control, and packets never cross between presets automatically.</p>' : '<p class="panel-sub">Nodes with matching frequency, bandwidth and spreading factor share one preset and no time-sharing is needed.</p>') +
      derivedPresetRowsHtml(rad) +
      ((rad.time_sharing || rad.lossy || rad.overflow || rad.retune_failures || rad.initialized) ? '<div class="info-panel"><h3>Hardware schedule</h3><dl class="data-list compact">' +
        (rad.time_sharing ? "<div><dt>Visit length</dt><dd>" + esc(rad.visit_ms != null ? rad.visit_ms + " ms each" : "n/a") + "</dd></div>" : "") +
        "<div><dt>Retunes</dt><dd>" + esc((rad.retune_count || 0) + " total / " + (rad.retune_failures || 0) + " failed") + "</dd></div>" +
        (rad.lossy ? "<div><dt>Timing</dt><dd>Lossy visit bounds; some packets can be missed</dd></div>" : "") +
        (rad.overflow ? "<div><dt>Configuration</dt><dd>More than two presets above the supported limit</dd></div>" : "") +
        "</dl></div>" : "") +
      '</section>';
    var formHtml = selected ? (
      '<section class="panel form-panel"><div class="panel-head"><div><h3 class="panel-title">Node radio settings</h3><p class="panel-sub">Stored in the selected node&#39;s config and applied at a safe radio boundary.</p></div>' + badge(rad.initialized ? "Radio ready" : "Not initialized", rad.initialized ? "ok" : "danger") + "</div>" +
      '<form id="radioForm" data-form="radio" data-node="' + esc(selected.id) + '" novalidate><div class="field"><label for="radioNodeSel">Node</label><select id="radioNodeSel">' +
      nodes.map(function (n) { return '<option value="' + esc(n.id) + '"' + (n.id === selected.id ? " selected" : "") + ">" + esc((n.name || n.id) + " (" + (n.kind === "repeater" ? "repeater" : "companion") + ")") + "</option>"; }).join("") +
      '</select><span class="hint">Each repeater and companion owns its own radio settings.</span></div>' +
      '<div class="form-grid">' +
      '<div class="field"><label for="rad_freq">Frequency (MHz)</label><input id="rad_freq" name="freq_mhz" type="number" step="0.001" min="150" max="2500" value="' + esc(fmtInputNum(selected.radio.freq_mhz)) + '"><span class="hint">Common MeshCore band: 869.618 MHz.</span></div>' +
      '<div class="field"><label for="rad_bw">Bandwidth (Hz)</label><input id="rad_bw" name="bw_hz" type="number" step="100" min="7000" max="500000" value="' + esc(fmtInputNum(selected.radio.bw_hz)) + '"><span class="hint">62,500 = 62.5 kHz. 125,000 and 250,000 are common.</span></div>' +
      '<div class="field"><label for="rad_sf">Spreading factor</label><select id="rad_sf" name="sf">' + [5,6,7,8,9,10,11,12].map(function (v) { return '<option value="' + v + '"' + (selected.radio.sf === v ? " selected" : "") + ">SF" + v + "</option>"; }).join("") + '</select></div>' +
      '<div class="field"><label for="rad_cr">Coding rate (4/x)</label><select id="rad_cr" name="cr">' + [5,6,7,8].map(function (v) { return '<option value="' + v + '"' + (selected.radio.cr === v ? " selected" : "") + ">4/" + v + "</option>"; }).join("") + '</select></div>' +
      '<div class="field"><label for="rad_tx">TX power (dBm)</label><input id="rad_tx" name="tx_power" type="number" min="-9" max="22" step="1" value="' + esc(fmtInputNum(selected.radio.tx_power)) + '"></div>' +
      '<div class="field"><label for="rad_pre">Preamble symbols</label><input id="rad_pre" name="preamble" type="number" min="0" max="65535" step="1" value="' + esc(fmtInputNum(selected.radio.preamble_setting)) + '"><span class="hint" id="radPreHint"></span><span class="hint">' + esc("Effective preamble: " + selected.radio.preamble + (selected.radio.preamble_auto ? " (automatic)" : " (explicit)")) + "</span></div>" +
      '<div class="field span-2"><label for="rad_duty">TX duty cycle (%)</label><input id="rad_duty" name="tx_duty_cycle" type="number" min="1" max="100" step="1" value="' + esc(fmtInputNum(selected.tx_duty_cycle)) + '"><span class="hint">Default 50%. Lower it for EU 868 MHz limits, for example 10% or 1%.</span></div>' +
      (nodes.length > 1 ? '<div class="field span-2"><label for="radioCopyFrom">Copy values from another node</label><div class="field-row"><select id="radioCopyFrom">' + nodes.filter(function (n) { return n.id !== selected.id; }).map(function (n) { return '<option value="' + esc(n.id) + '">' + esc(n.name || n.id) + "</option>"; }).join("") + '</select><button type="button" class="btn sm" data-action="copy-radio-settings">Copy values</button></div><span class="hint">Copies form values only; nodes stay independently configured.</span></div>' : "") +
      '</div>' + changeBarHtml() + "</form></section>"
    ) : '<section class="panel"><div class="panel-head"><div><h3 class="panel-title">Node radio settings</h3></div></div><p class="panel-sub">No live nodes yet. Enable a repeater or add a companion, then restart the station.</p></section>';
    var health = '<section class="panel"><div class="panel-head"><div><h3 class="panel-title">Hardware diagnostics</h3><p class="panel-sub">Shared transceiver state</p></div></div><dl class="data-list compact">' +
      "<div><dt>Board</dt><dd>" + esc(rad.board || dev.board || "n/a") + "</dd></div>" +
      "<div><dt>Noise floor</dt><dd>" + esc(rad.noise_floor_dbm != null ? rad.noise_floor_dbm + " dBm" : "n/a") + "</dd></div>" +
      "<div><dt>CAD busy count</dt><dd>" + esc(rad.cad_busy_count != null ? rad.cad_busy_count : "n/a") + "</dd></div>" +
      "<div><dt>Hardware schedule</dt><dd>" + esc(rad.initialized ? ((rad.presets || []).length > 1 ? "Time-sharing" : "Single preset") : "Not initialized") + "</dd></div>" +
      "</dl></section>";
    var body = '<div class="settings-title"><h2>Radio</h2><p>Each node owns its radio settings. The station automatically shares its single transceiver between up to two derived presets with equal listening visits.</p></div>' +
      '<div class="settings-columns"><div class="stack">' + summary + formHtml + '</div><div class="stack">' + health +
      '<div class="info-panel"><h3>Radio ownership</h3><p>Every repeater and companion keeps its settings in its own config. Transmit always uses the sending node&#39;s preset. Received packets only reach nodes on that preset, so bridging requires app code.</p></div></div></div>';
    ui.radioBaseline = radioValuesFromState(selected);
    return body;
  }
  function repeaterValuesFromState() {
    var rep = nodeById("repeater") || {};
    return {
      enabled: rep.enabled != null ? !!rep.enabled : !!rep.live,
      name: rep.name || "",
      latitude: rep.latitude != null ? Number(rep.latitude) : 0,
      longitude: rep.longitude != null ? Number(rep.longitude) : 0,
      owner_info: rep.owner_info || "",
      guest_password: rep.guest_password || "",
      read_only_password: rep.read_only_password || "",
      advert_loc_policy: rep.advert_loc_policy != null ? Number(rep.advert_loc_policy) : 0,
      advert_interval_s: rep.advert_interval_s != null ? Number(rep.advert_interval_s) : 0,
      flood_advert_interval_s: rep.flood_advert_interval_s != null ? Number(rep.flood_advert_interval_s) : 169200,
      path_hash_mode: rep.path_hash_mode != null ? Number(rep.path_hash_mode) : 0,
      repeat: rep.repeat !== false,
      allow_read_only: !!rep.allow_read_only,
      multi_acks: !!rep.multi_acks,
      admin_password: ""
    };
  }
  function repeaterFormValues() {
    if (!$("r_name")) return null;
    var adv = parseFloat($("r_advint").value);
    var flood = parseFloat($("r_floodint").value);
    return {
      enabled: $("r_enabled").checked,
      name: $("r_name").value,
      latitude: parseFloat($("r_lat").value),
      longitude: parseFloat($("r_lon").value),
      owner_info: $("r_owner").value,
      guest_password: $("r_guest").value,
      read_only_password: $("r_ropw").value,
      advert_loc_policy: parseInt($("r_locpol").value, 10),
      advert_interval_s: isNaN(adv) ? 0 : Math.round(adv * 3600),
      flood_advert_interval_s: isNaN(flood) ? 0 : Math.round(flood * 3600),
      path_hash_mode: parseInt($("r_phm").value, 10),
      repeat: $("r_repeat").checked,
      allow_read_only: $("r_allowro").checked,
      multi_acks: $("r_multi").checked,
      admin_password: $("r_adminpw").value
    };
  }
  function repeaterChangedCount() {
    var base = ui.repeaterBaseline;
    var cur = repeaterFormValues();
    if (!base || !cur) return 0;
    var count = 0;
    Object.keys(base).forEach(function (key) {
      if (key === "latitude" || key === "longitude") {
        if (numbersDiffer(base[key], cur[key])) count++;
      } else if (typeof base[key] === "number") {
        if (numbersDiffer(base[key], cur[key])) count++;
      } else if (String(base[key] == null ? "" : base[key]) !== String(cur[key] == null ? "" : cur[key])) {
        count++;
      }
    });
    return count;
  }
  function repeaterDirty() { return ui.repeaterBaseline !== null && repeaterChangedCount() > 0; }
  function renderRepeaterSection() {
    var rep = nodeById("repeater") || {};
    var vals = repeaterValuesFromState();
    ui.repeaterBaseline = vals;
    var live = !!rep.live;
    var dis = live ? "" : " disabled";
    var pub = rep.pubkey || "";
    var hours = function (seconds) { return fmtInputNum(Number(seconds || 0) / 3600); };
    var pendingNote = "";
    if (!live) {
      pendingNote = vals.enabled
        ? '<div class="inline-note warn" style="margin-bottom:16px">' + icon("info") + "<span>The repeater is not loaded in this boot. Restart the station to apply the pending change, then edit its identity and settings.</span></div>"
        : '<div class="inline-note warn" style="margin-bottom:16px">' + icon("info") + "<span>The repeater is disabled. Enable it and restart the station to run it.</span></div>";
    }
    var idStrip = '<div class="identity-strip">' + avatarFor(rep.name || "R", "lg") +
      '<div class="grow"><h3>' + esc(rep.name || "Repeater") + "</h3><p>" + (live ? esc(shortPub(pub, 28)) : "Pending restart or disabled") + "</p></div>" +
      (live ? '<button type="button" class="btn sm" data-action="copy-repeater-key">' + icon("copy") + "Copy public key</button>" : "") + "</div>";
    var body = '<div class="settings-title"><h2>Repeater</h2><p>Identity, advert schedule, forwarding policy and admin access for the repeater node. Changes save to its config on the device.</p></div>' + pendingNote +
      '<form id="repeaterForm" data-form="repeater" novalidate><div class="settings-stack">' +
      '<section class="panel form-panel"><div class="panel-head"><div><h3 class="panel-title">Identity and position</h3><p class="panel-sub">Name and coordinates are shared in adverts when policy allows.</p></div>' + badge(vals.enabled ? "Enabled" : "Disabled", vals.enabled ? "ok" : "pending") + "</div>" + idStrip +
      '<div class="form-grid">' +
      '<div class="field"><label for="r_name">Node name</label><input id="r_name" name="name" maxlength="31" value="' + esc(vals.name) + '"' + dis + '></div>' +
      '<label class="switch-field field"><input type="checkbox" id="r_enabled" name="enabled"' + (vals.enabled ? " checked" : "") + '><span class="switch"></span><span class="switch-copy"><strong>Repeater enabled</strong><small>Toggling requires a station restart to apply.</small></span></label>' +
      '<div class="field"><label for="r_lat">Latitude</label><input id="r_lat" name="latitude" type="number" step="0.000001" min="-90" max="90" value="' + esc(fmtInputNum(vals.latitude)) + '"' + dis + '></div>' +
      '<div class="field"><label for="r_lon">Longitude</label><input id="r_lon" name="longitude" type="number" step="0.000001" min="-180" max="180" value="' + esc(fmtInputNum(vals.longitude)) + '"' + dis + '></div>' +
      '<div class="field span-2"><label for="r_owner">Owner info</label><input id="r_owner" name="owner_info" maxlength="120" value="' + esc(vals.owner_info) + '"' + dis + '></div>' +
      '</div><div class="form-actions" style="margin-top:14px"><button type="button" class="btn sm" data-action="geo"' + dis + ">" + icon("map-pin") + "Use browser location</button></div></section>" +
      '<section class="panel form-panel"><div class="panel-head"><div><h3 class="panel-title">Adverts, hashing and forwarding</h3><p class="panel-sub">Periodic advert timing is owned by the repeater core. Zero disables a schedule.</p></div></div>' +
      '<div class="form-grid">' +
      '<div class="field"><label for="r_locpol">Advert location policy</label><select id="r_locpol" name="advert_loc_policy"' + dis + '><option value="0"' + (vals.advert_loc_policy === 0 ? " selected" : "") + '>Share none</option><option value="1"' + (vals.advert_loc_policy === 1 ? " selected" : "") + '>Share</option><option value="2"' + (vals.advert_loc_policy === 2 ? " selected" : "") + '>Share per preferences</option></select></div>' +
      '<div class="field"><label for="r_phm">Path hash mode</label><select id="r_phm" name="path_hash_mode"' + dis + '><option value="0"' + (vals.path_hash_mode === 0 ? " selected" : "") + '>1-byte hops</option><option value="1"' + (vals.path_hash_mode === 1 ? " selected" : "") + '>2-byte hops</option><option value="2"' + (vals.path_hash_mode === 2 ? " selected" : "") + '>3-byte hops</option></select></div>' +
      '<div class="field"><label for="r_advint">Zero-hop advert (hours, 0 = off)</label><input id="r_advint" name="advert_interval_h" type="number" min="0" step="any" value="' + esc(hours(vals.advert_interval_s)) + '"' + dis + '></div>' +
      '<div class="field"><label for="r_floodint">Flood advert (hours, 0 = off)</label><input id="r_floodint" name="flood_advert_interval_h" type="number" min="0" step="any" value="' + esc(hours(vals.flood_advert_interval_s)) + '"' + dis + '></div>' +
      '<label class="switch-field field"><input type="checkbox" id="r_repeat"' + (vals.repeat ? " checked" : "") + dis + '><span class="switch"></span><span class="switch-copy"><strong>Repeat and forward packets</strong><small>Allows this node to relay traffic for the mesh.</small></span></label>' +
      '<label class="switch-field field"><input type="checkbox" id="r_allowro"' + (vals.allow_read_only ? " checked" : "") + dis + '><span class="switch"></span><span class="switch-copy"><strong>Allow read-only logins</strong><small>Accepts clients with the read-only password.</small></span></label>' +
      '<label class="switch-field field"><input type="checkbox" id="r_multi"' + (vals.multi_acks ? " checked" : "") + dis + '><span class="switch"></span><span class="switch-copy"><strong>Multi-ACK direct messages</strong><small>Accept acknowledgements from multiple repeaters.</small></span></label>' +
      '</div></section>' +
      '<section class="panel form-panel"><div class="panel-head"><div><h3 class="panel-title">Access passwords</h3><p class="panel-sub">Admin password controls owner commands and remote administration. Leave new password blank to keep it.</p></div></div>' +
      '<div class="form-grid">' +
      '<div class="field"><label for="r_guest">Guest password</label><input id="r_guest" name="guest_password" maxlength="15" value="' + esc(vals.guest_password) + '"' + dis + '></div>' +
      '<div class="field"><label for="r_ropw">Read-only password</label><input id="r_ropw" name="read_only_password" maxlength="15" value="' + esc(vals.read_only_password) + '"' + dis + '></div>' +
      '<div class="field"><label for="r_adminpw">New admin password</label><input id="r_adminpw" name="admin_password" type="password" maxlength="64" placeholder="Blank = keep current" autocomplete="new-password"' + dis + '></div>' +
      '</div></section></div>' + changeBarHtml() + "</form>" +
      '<div style="height:16px"></div><div class="settings-columns"><section class="panel form-panel"><div class="panel-head"><div><h3 class="panel-title">Adverts and discovery</h3><p class="panel-sub">Send an advert now or ask nearby repeaters to answer discovery. Replies appear in Network.</p></div></div>' +
      '<div class="form-actions">' +
      '<button type="button" class="btn" data-action="send-advert" data-mode="zero"' + (live ? "" : " disabled") + '>' + icon("radio") + "Zero-hop advert</button>" +
      '<button type="button" class="btn" data-action="send-advert" data-mode="flood"' + (live ? "" : " disabled") + '>' + icon("radio") + "Flood advert</button>" +
      '<button type="button" class="btn" data-action="discover"' + (live ? "" : " disabled") + '>' + icon("compass") + "Discover neighbours</button>" +
      "</div></section><div class=\"info-panel\"><h3>Repeater core schedule</h3><p>Default zero-hop advert: every 120 seconds. Flood advert: every 47 hours. Manual sends and app timers remain available. No advert is sent on boot.</p></div></div>";
    return body;
  }
  function changeBarHtml() {
    return '<div class="change-bar" id="changeBar" hidden><div class="change-copy"><span class="change-count" id="changeCount">0</span><span id="changeText">unsaved changes</span></div><div class="change-actions"><button type="button" class="btn sm" data-action="discard-config">Discard</button><button type="button" class="btn sm primary" data-action="save-config">Apply changes</button></div></div>';
  }
  function updateChangeBar() {
    var bar = $("changeBar");
    if (!bar) return;
    var count = 0;
    if (ui.configTab === "radio") count = radioChangedCount();
    else if (ui.configTab === "repeater") count = repeaterChangedCount();
    bar.hidden = count === 0;
    var c = $("changeCount");
    if (c) c.textContent = String(count);
    var t = $("changeText");
    if (t) t.textContent = count === 1 ? "unsaved change" : "unsaved changes";
  }
  function renderCompanionsSection() {
    var nodes = allNodes().filter(function (n) { return n.kind === "companion"; });
    var cards = nodes.map(function (n) {
      var role = n.role || (n.admin ? "admin" : "client");
      var endpoint = n.port ? "TCP " + n.port : "Headless";
      var bre = S && S.ble_id === n.id;
      var badges = [];
      badges.push(badge(role, role === "admin" ? "info" : ""));
      if (n.read_only) badges.push(badge("Read-only", "warn"));
      if (n.allow_secrets) badges.push(badge("Secrets allowed"));
      if (bre) badges.push(badge("BLE slot", "signal"));
      if (n.pending) badges.push(badge("Pending restart", "pending"));
      if (n.pending_inbox) badges.push(badge(n.pending_inbox + " inbox", "warn"));
      return '<div class="node-settings-card">' + avatarFor(n.name || n.id) +
        '<div class="node-main"><div class="node-title"><strong>' + esc(n.name || n.id) + "</strong>" + badges.join("") + "</div>" +
        '<div class="node-meta">' + esc(endpoint + " / " + (n.live ? "live" : (n.pending ? "pending restart" : "not loaded")) + " / " + shortPub(n.pubkey, 16)) + "</div>" +
        '<div class="node-settings-actions">' +
        '<button type="button" class="btn sm" data-action="edit-companion" data-id="' + esc(n.id) + '">' + icon("edit") + "Edit</button>" +
        (n.live ? '<button type="button" class="btn sm" data-action="send-advert" data-mode="flood" data-node="' + esc(n.id) + '">' + icon("radio") + "Advert</button>" : "") +
        (n.live ? '<button type="button" class="btn sm" data-action="ble-pin" data-id="' + esc(n.id) + '">' + icon("key") + "BLE PIN</button>" : "") +
        (n.live ? '<button type="button" class="btn sm" data-copy="' + esc(n.pubkey) + '">' + icon("copy") + "Copy key</button>" : "") +
        '<button type="button" class="btn sm danger" data-action="remove-companion" data-id="' + esc(n.id) + '">' + icon("trash") + "Remove</button></div></div>" +
        '<div class="node-settings-side">' + badge(n.ble ? "BLE on" : (bre ? "BLE after restart" : "No BLE"), (n.ble || bre) ? "ok" : "") + "</div></div>";
    }).join("");
    var listHtml = cards || emptyState("layers", "No companions configured", "Add a companion to create a TCP endpoint, a BLE companion or a headless bot sharing this radio.", true);
    var bleOptions = '<option value="">None</option>' + nodes.map(function (n) {
      return '<option value="' + esc(n.id) + '"' + (S && S.ble_id === n.id ? " selected" : "") + ">" + esc((n.name || n.id) + " (" + n.id + ")") + "</option>";
    }).join("");
    var bleName = "";
    nodes.forEach(function (n) { if (n.id === (S && S.ble_id)) bleName = n.ble_name || n.name; });
    return '<div class="settings-title"><h2>Companions</h2><p>Logical nodes sharing one radio. TCP companions serve the MeshCore companion protocol on their port; headless companions have no endpoint. Endpoint, role and topology changes apply after a restart.</p></div>' +
      '<div class="settings-stack">' +
      '<section class="panel form-panel"><div class="panel-head"><div><h3 class="panel-title">Configured companions</h3><p class="panel-sub">' + nodes.length + " configured / one BLE slot available</p></div>" +
      '<button type="button" class="btn primary" data-action="add-companion">' + icon("plus") + "Add companion</button></div>" +
      '<div class="node-settings-list">' + listHtml + "</div></section>" +
      '<section class="panel form-panel"><div class="panel-head"><div><h3 class="panel-title">BLE companion</h3><p class="panel-sub">Exactly one companion can be exposed over BLE, or none. Current selection: ' + esc(bleName || "none") + ".</p></div></div>" +
      '<form data-form="save-ble"><div class="ble-row"><div class="field"><label for="bleSel">Companion exposed via BLE</label><select id="bleSel">' + bleOptions + '</select><span class="hint">BLE name is MeshCore-&lt;node name&gt;. Reboot to apply a changed selection.</span></div><button type="submit" class="btn primary">' + icon("save") + "Save BLE selection</button></div></form></section>" +
      "</div>";
  }
  function renderConsoleSection() {
    var node = selectedNode() || {};
    var nodeId = node.id || "repeater";
    var cliNode = node.name || nodeId;
    var quick = [["help", "help"], ["stats", "stats"]];
    if (node.kind === "companion") quick.push(["channels", "channels"], ["contacts", "contacts"]);
    quick.push(["neighbors", "neighbors"], ["advert zero", "advert zero"]);
    var quickHtml = quick.map(function (q) {
      return '<button type="button" class="btn sm" data-action="run-terminal-cmd" data-cmd="' + esc(q[0]) + '">' + esc(q[0]) + "</button>";
    }).join("");
    return '<div class="settings-title"><h2>Advanced console</h2><p>Run the selected node CLI as owner. Try help, stats, neighbors, advert zero or get and set commands.</p></div>' +
      '<details class="panel console-panel" open><summary class="console-summary"><div class="console-summary-copy">' + icon("terminal") + "<div><strong>" + esc(cliNode) + '</strong><span>Raw owner commands run locally on the device</span></div></div><span class="chev">' + icon("chevron-right") + "</span></summary>" +
      '<div class="console-body"><div class="quick-cmd-row">' + quickHtml + "</div>" +
      '<form data-form="terminal"><div class="field-row"><div class="field"><label for="termInput">Command</label><input id="termInput" maxlength="512" placeholder="help" autocomplete="off" spellcheck="false"></div><button type="submit" class="btn primary">' + icon("send") + "Run command</button></div></form>" +
      '<pre class="console-output" id="termOut">' + esc(ui.termOutputs[nodeId] || "Output appears here.") + "</pre></div></details>";
  }
  function renderWifiSection() {
    var wifi = (S && S.wifi) || {};
    var sta = wifi.sta || {};
    var ap = wifi.ap || {};
    var connected = !!(sta.connected || sta.active);
    return '<div class="settings-title"><h2>WiFi status</h2><p>Shared WiFi is provisioned in manager mode under Device WiFi. This app uses the saved settings and never changes credentials.</p></div>' +
      '<div class="settings-stack"><section class="panel form-panel"><div class="panel-head"><div><h3 class="panel-title">Network interfaces</h3><p class="panel-sub">Current station connection and fallback setup access point</p></div>' +
      badge(connected ? "Connected" : (sta.active ? "STA active" : "Not connected"), connected ? "ok" : "warn") + "</div>" +
      '<dl class="data-list">' +
      "<div><dt>Configured SSID</dt><dd>" + esc((S && S.wifi_configured_ssid) || "not configured") + "</dd></div>" +
      "<div><dt>Mode</dt><dd>" + esc(wifi.mode || "unavailable") + "</dd></div>" +
      "<div><dt>Station (STA)</dt><dd>" + esc((sta.present === false ? "not present" : (sta.active ? "active" : "inactive")) + (sta.connected ? " / connected" : "")) + "</dd></div>" +
      "<div><dt>Station IP</dt><dd class=\"mono\">" + esc(sta.ip || "-") + "</dd></div>" +
      "<div><dt>Access point</dt><dd>" + esc(ap.active ? "active" : (ap.present === false ? "not present" : "inactive")) + "</dd></div>" +
      "<div><dt>AP IP</dt><dd class=\"mono\">" + esc(ap.ip || "-") + "</dd></div>" +
      "<div><dt>WebUI port</dt><dd class=\"mono\">" + esc((S && S.device && S.device.webui_port) || 8080) + "</dd></div>" +
      "</dl></section>" +
      '<div class="info-panel"><h3>WiFi provisioning lives in manager mode</h3><p>To join a different network or change the setup AP, return to manager mode. Node configs, identities and the WebUI password stay on the device.</p><div class="form-actions" style="margin-top:12px"><button type="button" class="btn" data-action="manager">' + icon("exit") + "Return to manager</button></div></div></div>";
  }
  function renderSecuritySection() {
    var auth = !!(S && S.device && S.device.webui_auth);
    var status = auth
      ? '<div class="inline-note">' + icon("shield") + "<span><strong>Sign-in is enabled.</strong> One shared WebUI password protects this console. Sessions end when you sign out, after 12 hours of inactivity, or when the station restarts.</span></div>"
      : '<div class="inline-note warn">' + icon("alert-triangle") + "<span><strong>Open access.</strong> Anyone on this network can open the console and change settings. Set a password to require sign-in.</span></div>";
    return '<div class="settings-title"><h2>Access and sign-in</h2><p>Replace browser Basic Auth with a signed-in session. One shared WebUI password protects every browser, and passwordless open access remains possible on trusted networks.</p></div>' +
      '<div class="settings-stack"><section class="panel form-panel"><div class="panel-head"><div><h3 class="panel-title">WebUI password</h3><p class="panel-sub">Minimum 8 characters. Changing or clearing the password signs out other browsers.</p></div>' +
      badge(auth ? "Protected" : "Open access", auth ? "ok" : "warn") + "</div>" + status +
      '<form data-form="security-set" novalidate style="margin-top:16px"><div class="field-row"><div class="field"><label for="s_pwd">New WebUI password</label><input id="s_pwd" type="password" minlength="8" maxlength="64" autocomplete="new-password" placeholder="At least 8 characters"></div><button type="submit" class="btn primary">' + icon("lock") + "Set password</button>" +
      (auth ? '<button type="button" class="btn danger" data-action="security-clear">Clear password</button>' : "") + "</div></form></section>" +
      '<div class="info-panel"><h3>Session behaviour</h3><p>The browser keeps a temporary session token in session storage for this tab. Closing the tab or signing out ends the browser session immediately. If the station restarts, sign in again.</p></div></div>';
  }
  function renderBackupSection() {
    return '<div class="settings-title"><h2>Backup</h2><p>Export or restore WebUI topology state: repeater and companion entries, BLE selection, shared WiFi hint and the WebUI password. Node identities, keys, contacts and channels stay in their own config directories.</p></div>' +
      '<div class="settings-stack"><section class="panel form-panel"><div class="panel-head"><div><h3 class="panel-title">WebUI state backup</h3><p class="panel-sub">Redacted backups replace the WebUI password with a mask. Secrets are only included when explicitly requested.</p></div>' + icon("database") + "</div>" +
      '<div class="backup-actions">' +
      '<button type="button" class="btn" data-action="download-backup">' + icon("download") + "Download backup (redacted)</button>" +
      '<button type="button" class="btn" data-action="download-backup-secrets">' + icon("download") + "Download backup (with secrets)</button>" +
      '<label class="btn file-btn">' + icon("upload") + 'Import backup<input id="backupFile" type="file" accept="application/json,.json"></label>' +
      "</div><p class=\"panel-sub\" id=\"backupHint\" style=\"margin-top:12px\">Backups restore on import after a restart. Importing signs out the current session.</p></section>" +
      '<div class="info-panel"><h3>What is not in this backup</h3><p>Repeater and companion node configs, identities, contacts, channels and regions are owned by each node under /config and are preserved separately. Importing a redacted backup is refused because secrets are missing.</p></div></div>';
  }
  function renderPowerSection() {
    var dev = (S && S.device) || {};
    var pending = dev.reboot_required;
    var wifi = (S && S.wifi) || {};
    var live = sseConnected ? "Live stream (SSE)" : "Polling";
    return '<div class="settings-title"><h2>Power and manager mode</h2><p>Restart the station to apply saved topology changes, or return to manager mode to switch apps, change WiFi, install updates or back up files.</p></div>' +
      '<div class="settings-stack">' +
      (pending ? '<div class="inline-note warn">' + icon("power") + "<span><strong>Restart needed.</strong> " + esc(rebootSummaryText()) + '</span><button type="button" class="btn sm" data-action="reboot" style="margin-left:auto">Review restart</button></div>' : "") +
      '<section class="panel form-panel"><div class="panel-head"><div><h3 class="panel-title">Station actions</h3><p class="panel-sub">Node identities and configs persist across restarts in /config.</p></div></div>' +
      '<div class="action-list">' +
      '<div class="action-row"><div class="action-copy"><strong>Restart station</strong><span>Applies companion, BLE and backup changes. The WebUI reconnects after a sign-in.</span></div><button type="button" class="btn" data-action="reboot">' + icon("refresh") + "Restart station</button></div>" +
      '<div class="action-row"><div class="action-copy"><strong>Return to manager</strong><span>Restarts into the built-in manager to change WiFi, switch apps or update firmware. This WebUI stops serving.</span></div><button type="button" class="btn danger" data-action="manager">' + icon("exit") + "Return to manager</button></div>" +
      "</div></section>" +
      '<section class="panel form-panel"><div class="panel-head"><div><h3 class="panel-title">Station details</h3><p class="panel-sub">Boot and hardware summary</p></div></div><dl class="data-list">' +
      "<div><dt>Board</dt><dd>" + esc(dev.board || "-") + "</dd></div>" +
      "<div><dt>Hardware</dt><dd>" + esc(dev.machine || "-") + "</dd></div>" +
      "<div><dt>Firmware</dt><dd>" + esc(dev.version || "-") + "</dd></div>" +
      "<div><dt>Boot id</dt><dd class=\"mono\">" + esc(dev.boot_id || "-") + "</dd></div>" +
      "<div><dt>Uptime</dt><dd>" + esc(fmtUp(dev.uptime_s)) + "</dd></div>" +
      "<div><dt>Device clock</dt><dd>" + esc(formatIsoDateTime(dev.now_iso) || "-") + "</dd></div>" +
      "<div><dt>Battery</dt><dd>" + esc(dev.battery_mv != null ? dev.battery_mv + " mV" : "n/a") + "</dd></div>" +
      "<div><dt>Free heap</dt><dd>" + esc(dev.mem_free == null ? "n/a" : dev.mem_free + " bytes") + "</dd></div>" +
      "<div><dt>WiFi IP</dt><dd class=\"mono\">" + esc(ipOf(wifi)) + "</dd></div>" +
      "<div><dt>Configured SSID</dt><dd>" + esc((S && S.wifi_configured_ssid) || "not configured") + "</dd></div>" +
      "<div><dt>Live updates</dt><dd>" + esc(live) + "</dd></div>" +
      "<div><dt>WebUI port</dt><dd class=\"mono\">" + esc(dev.webui_port || 8080) + "</dd></div></dl></section></div>";
  }
  function renderConfigureSection(section) {
    if (section === "radio") return renderRadioSection();
    if (section === "repeater") return renderRepeaterSection();
    if (section === "companions") return renderCompanionsSection();
    if (section === "console") return renderConsoleSection();
    if (section === "wifi") return renderWifiSection();
    if (section === "security") return renderSecuritySection();
    if (section === "backup") return renderBackupSection();
    return renderPowerSection();
  }
  function renderConfigure() {
    if (!configTabLabel(ui.configTab)) ui.configTab = "radio";
    var nav = CONFIG_TABS.map(function (tab) {
      return '<a href="#/configure/' + tab[0] + '"' + (ui.configTab === tab[0] ? ' class="active"' : "") + '><span data-icon="' + tab[2] + '"></span>' + esc(tab[1]) + "</a>";
    }).join("");
    $("view").innerHTML = pageHead("Station setup", "Configure", "Per-node radio settings, repeater identity, companion endpoints and station services.",
      '<button type="button" class="btn" data-action="reboot">' + icon("power") + "Restart</button>") +
      '<div class="settings-layout"><nav class="settings-nav" aria-label="Configure sections"><div class="settings-nav-label">Settings</div>' + nav + "</nav>" +
      '<div class="settings-main">' + renderConfigureSection(ui.configTab) + "</div></div>";
    hydrateIcons($("view"));
    if (ui.configTab === "radio") radioPreambleHint();
    if (ui.configTab === "radio" || ui.configTab === "repeater") updateChangeBar();
  }

  // -- mutations and dialogs -------------------------------------------------

  function markReboot(result, note) {
    var required = !!(result && (result.reboot_required || result.reboot));
    if (!required) return false;
    if (S && S.device) S.device.reboot_required = true;
    if (note && ui.rebootNotes.indexOf(note) < 0) ui.rebootNotes.push(note);
    updateChrome();
    return true;
  }
  function reloadState() {
    return loadState().then(function () {
      if (!appActive) return;
      updateChrome();
      if (ui.page === "messages") updateMessagesLive();
      else if (ui.page === "traffic") updateTrafficLive();
      else renderCurrent(true);
    }).catch(function (e) {
      if (!(e && e.unauthorized)) toast((e && e.message) || "Could not refresh state", true);
    });
  }
  function dialogHead(eyebrow, title, copy) {
    return '<div class="dialog-head"><div><span class="eyebrow">' + esc(eyebrow) + "</span><h2>" + esc(title) + "</h2>" +
      (copy ? '<p class="dialog-copy">' + esc(copy) + "</p>" : "") + '</div><button type="button" class="icon-btn" data-dialog-close aria-label="Close">' + icon("x") + "</button></div>";
  }
  function dialogFoot(submitLabel, danger) {
    return '<div class="dialog-foot"><button type="button" class="btn" data-dialog-close>Cancel</button><button type="submit" class="btn ' + (danger ? "danger solid" : "primary") + '">' + esc(submitLabel) + "</button></div>";
  }
  function openContactDialog() {
    var node = selectedNode();
    if (!node) { toast("Select a node first", true); return; }
    if (node.kind !== "companion") { toast("Contacts are only available on companions", true); return; }
    var html = '<form class="dialog-form" method="dialog">' + dialogHead("Contact", "Add contact", "Saved on " + (node.name || node.id) + ". The public key is 64 hex characters.") +
      '<div class="dialog-body"><p class="form-error" role="alert" hidden></p><div class="form-grid">' +
      '<div class="field span-2"><label for="dl_contact_name">Name</label><input id="dl_contact_name" name="name" maxlength="31" required></div>' +
      '<div class="field span-2"><label for="dl_contact_pub">Public key</label><input id="dl_contact_pub" name="pubkey" maxlength="64" autocomplete="off" spellcheck="false" placeholder="64 hex characters" required></div>' +
      '<div class="field"><label for="dl_contact_type">Node type</label><select id="dl_contact_type" name="type"><option value="1">Client</option><option value="2">Repeater</option><option value="3">Room</option><option value="4" selected>Sensor</option><option value="0">Unknown</option></select></div>' +
      '</div></div><div class="dialog-foot"><button type="button" class="btn" data-dialog-close>Cancel</button><button type="submit" class="btn primary">' + icon("plus") + "Add contact</button></div></form>";
    openDialog(html, function (event) {
      event.preventDefault();
      var name = $("dl_contact_name").value.trim();
      var pub = $("dl_contact_pub").value.trim();
      var type = parseInt($("dl_contact_type").value, 10);
      if (!name) { dialogError("Enter a contact name."); return; }
      if (!/^[0-9a-fA-F]{64}$/.test(pub)) { dialogError("Public key must be 64 hex characters."); return; }
      api("/api/nodes/" + encodeURIComponent(node.id) + "/contacts", { action: "add", name: name, pubkey: pub, type: type }).then(function () {
        ui.contactPub = pub.toUpperCase();
        ui.contactSearch = "";
        closeDialog();
        toast("Contact added");
        return reloadState();
      }).catch(function (err) { dialogError(err.message); });
    });
  }
  function openCompanionDialog(comp) {
    var editing = !!comp;
    var d = comp || { name: "", port: 5000, admin: true, read_only: false, allow_secrets: true };
    var port = d.port != null ? d.port : 0;
    var html = '<form class="dialog-form" method="dialog">' + dialogHead(editing ? "Companion " + d.id : "New companion",
      editing ? "Edit companion" : "Add companion",
      editing ? "Name changes apply live. Endpoint and role changes apply after a restart." : "A new chat identity and config are created on first boot. Use port 0 for a headless bot or sensor.") +
      '<div class="dialog-body"><p class="form-error" role="alert" hidden></p><div class="form-grid">' +
      '<div class="field"><label for="dl_comp_name">Name</label><input id="dl_comp_name" maxlength="31" value="' + esc(d.name || "") + '" required></div>' +
      '<div class="field"><label for="dl_comp_port">TCP port (0 = headless)</label><input id="dl_comp_port" type="number" min="0" max="65535" value="' + esc(port) + '"></div>' +
      '<div class="field span-2"><label class="switch-field"><input type="checkbox" id="dl_comp_admin"' + (d.admin !== false ? " checked" : "") + '><span class="switch"></span><span class="switch-copy"><strong>Admin session</strong><small>Companion clients may authenticate as admin.</small></span></label>' +
      '<label class="switch-field"><input type="checkbox" id="dl_comp_ro"' + (d.read_only ? " checked" : "") + '><span class="switch"></span><span class="switch-copy"><strong>Read-only session</strong><small>Allowed clients are restricted to read-only commands.</small></span></label>' +
      '<label class="switch-field"><input type="checkbox" id="dl_comp_secrets"' + (d.allow_secrets !== false ? " checked" : "") + '><span class="switch"></span><span class="switch-copy"><strong>Allow secrets</strong><small>Permit secret-bearing companion commands.</small></span></label></div>' +
      '</div></div><div class="dialog-foot"><button type="button" class="btn" data-dialog-close>Cancel</button><button type="submit" class="btn primary">' + esc(editing ? "Save companion" : "Add companion") + "</button></div></form>";
    openDialog(html, function (event) {
      event.preventDefault();
      var name = $("dl_comp_name").value.trim();
      if (!name) { dialogError("Enter a companion name."); return; }
      var body = {
        name: name,
        port: intValue($("dl_comp_port").value, 0),
        admin: $("dl_comp_admin").checked,
        read_only: $("dl_comp_ro").checked,
        allow_secrets: $("dl_comp_secrets").checked
      };
      var url = editing ? "/api/companions/" + encodeURIComponent(d.id) : "/api/companions";
      api(url, body).then(function (res) {
        closeDialog();
        var note = editing ? "Companion endpoint or role changed. Restart needed." : "Companion added. Restart needed.";
        if (markReboot(res, note)) toast(editing && !res.reboot_required ? "Companion name saved" : (editing ? "Companion saved. Restart needed." : "Companion added. Restart needed."));
        else toast("Companion saved");
        return reloadState();
      }).catch(function (err) { dialogError(err.message); });
    });
  }
  function openBlePinDialog(node) {
    var html = '<form class="dialog-form" method="dialog">' + dialogHead("BLE pairing", "Set BLE PIN", "Six-digit pairing PIN for " + (node.name || node.id) + ". Use 0 for the default 123456. Applies live.") +
      '<div class="dialog-body"><p class="form-error" role="alert" hidden></p><div class="field"><label for="dl_ble_pin">BLE PIN</label><input id="dl_ble_pin" type="number" min="0" max="999999" value="' + esc(node.ble_pin != null ? node.ble_pin : 0) + '"></div></div>' +
      dialogFoot("Save PIN") + "</form>";
    openDialog(html, function (event) {
      event.preventDefault();
      var pin = intValue($("dl_ble_pin").value, NaN);
      if (isNaN(pin) || pin < 0 || pin > 999999) { dialogError("Enter a PIN from 0 to 999999."); return; }
      api("/api/nodes/" + encodeURIComponent(node.id) + "/ble-pin", { pin: pin }).then(function () {
        closeDialog();
        toast("BLE PIN updated");
        return reloadState();
      }).catch(function (err) { dialogError(err.message); });
    });
  }
  function openSetupDialog() {
    if (!S) return;
    ui.setupOffered = true;
    var rep = nodeById("repeater") || {};
    if (!rep.live) {
      if (rep.enabled) {
        var restartHtml = '<form class="dialog-form" method="dialog">' +
          dialogHead("Getting started", "Restart to load the repeater", "The repeater is enabled. Restart the station to load it, then finish its setup from Home.") +
          '<div class="dialog-foot"><button type="button" class="btn" data-dialog-close>Later</button><button type="submit" class="btn primary">' + icon("power") + "Restart station</button></div></form>";
        openDialog(restartHtml, function (event) {
          event.preventDefault();
          closeDialog();
          openRebootDialog();
        });
        return;
      }
      var setupHtml = '<form class="dialog-form" method="dialog">' +
        dialogHead("Getting started", "Set up this station", "No node is active yet. Enable the repeater or add a companion. Both changes apply after a restart.") +
        '<div class="dialog-body"><div class="action-list">' +
        '<div class="action-row"><div class="action-copy"><strong>Repeater</strong><span>Enable forwarding and local adverts. Set identity after restart.</span></div><button type="button" class="btn primary" data-action="setup-enable-repeater">' + icon("cpu") + "Enable repeater</button></div>" +
        '<div class="action-row"><div class="action-copy"><strong>Companion</strong><span>Create a chat companion with channels, contacts and messaging.</span></div><button type="button" class="btn" data-action="setup-add-companion">' + icon("plus") + "Add companion</button></div>" +
        '</div></div><div class="dialog-foot"><button type="button" class="btn" data-setup-skip>Skip for now</button></div></form>';
      openDialog(setupHtml, function (event) { event.preventDefault(); });
      return;
    }
    var html = '<form class="dialog-form" method="dialog">' +
      '<div class="dialog-head"><div><span class="eyebrow">Getting started</span><h2>Set up this repeater</h2><p class="dialog-copy">Runs entirely on the device and works offline. You can skip and finish later from Home.</p></div><button type="button" class="icon-btn" data-dialog-close aria-label="Close">' + icon("x") + "</button></div>" +
      '<div class="setup-progress" aria-hidden="true"><i class="done"></i><i></i></div>' +
      '<div class="dialog-body"><p class="form-error" role="alert" hidden></p><div class="form-grid">' +
      '<div class="field span-2"><label for="wz_name">Repeater name</label><input id="wz_name" maxlength="31" value="' + esc(rep.name && rep.name !== "repeater" ? rep.name : "") + '"></div>' +
      '<div class="field"><label for="wz_lat">Latitude</label><input id="wz_lat" type="number" step="0.000001" min="-90" max="90" value="' + esc(rep.latitude != null && rep.live ? fmtInputNum(rep.latitude) : "") + '"></div>' +
      '<div class="field"><label for="wz_lon">Longitude</label><input id="wz_lon" type="number" step="0.000001" min="-180" max="180" value="' + esc(rep.longitude != null && rep.live ? fmtInputNum(rep.longitude) : "") + '"></div>' +
      '<div class="field"><label for="wz_admin">Repeater admin password</label><input id="wz_admin" type="password" maxlength="64" autocomplete="new-password" placeholder="Blank = keep current"></div>' +
      '<div class="field"><label for="wz_webpw">WebUI password (8+ characters)</label><input id="wz_webpw" type="password" minlength="8" maxlength="64" autocomplete="new-password"></div>' +
      '</div></div><div class="dialog-foot"><button type="button" class="btn" data-setup-skip>Skip for now</button><button type="submit" class="btn primary">Complete setup</button></div></form>';
    openDialog(html, function (event) {
      event.preventDefault();
      var body = { repeater: { name: $("wz_name").value.trim(), latitude: numberValue($("wz_lat").value, 0), longitude: numberValue($("wz_lon").value, 0) } };
      if (!body.repeater.name) { dialogError("Enter a repeater name."); return; }
      var admin = $("wz_admin").value;
      if (admin) body.repeater.admin_password = admin;
      var webpw = $("wz_webpw").value;
      if (webpw) {
        if (webpw.length < 8) { dialogError("WebUI password must be at least 8 characters."); return; }
        body.webui_password = webpw;
      }
      api("/api/setup", body).then(function (res) {
        closeDialog();
        local.wizardDismissed = true;
        saveLocalSoon();
        if (res && res.token) {
          storeToken(res.token);
          authRequired = true;
          authenticated = true;
        }
        if (markReboot(res, "Setup changed the repeater enable state. Restart needed.")) toast("Setup saved. Restart needed.");
        else toast("Setup saved");
        return reloadState();
      }).catch(function (err) { dialogError(err.message); });
    });
  }
  function openRebootDialog() {
    var points = [];
    if (ui.rebootNotes.length) points = ui.rebootNotes.slice();
    else {
      allNodes().forEach(function (n) { if (n.pending) points.push((n.name || n.id) + " is waiting to load."); });
    }
    if (!points.length) points.push("Saved topology, companion, BLE or backup changes apply after restart.");
    points.push("The WebUI signs out while the station restarts.");
    points.push("Connected companion clients lose the device briefly.");
    confirmDialog({
      eyebrow: "Station restart",
      title: "Restart the station now?",
      message: "Restarting applies pending changes and briefly interrupts radio service.",
      points: points,
      confirmLabel: "Restart station",
      onConfirm: doReboot
    });
  }
  function showRebootOverlay(eyebrow, title, message) {
    $("rebootEyebrow").textContent = eyebrow;
    $("rebootTitle").textContent = title;
    $("rebootMessage").textContent = message;
    $("rebootOverlay").hidden = false;
  }
  function stopRebootTimers() {
    rebootTimers.forEach(function (t) { clearTimeout(t); });
    rebootTimers = [];
  }
  function finishReboot(needsLogin) {
    rebooting = false;
    stopRebootTimers();
    $("rebootOverlay").hidden = true;
    ui.rebootNotes = [];
    ui.radioBaseline = null;
    ui.repeaterBaseline = null;
    S = null;
    lastEventSeq = 0;
    ADVERTS = [];
    TRACES = [];
    PATH_DISC = [];
    ui.radioBaseline = null;
    ui.repeaterBaseline = null;
    if (needsLogin) {
      storeToken("");
      authenticated = false;
      showLogin("Station restarted. Sign in again.");
    } else {
      showBoot();
      startSession();
    }
  }
  function doReboot() {
    if (rebooting) return;
    var oldBoot = (S && S.device && S.device.boot_id) || "";
    var oldUptime = Number((S && S.device && S.device.uptime_s) || 0);
    var token = sessionToken;
    rebooting = true;
    closeDialog();
    closeCommandPalette();
    clearAuthTimers();
    showRebootOverlay("Station restart", "Restarting the station", "Waiting for the station to come back online. Keep this page open.");
    api("/api/reboot", {}, "POST").catch(function () { /* connection may close as the station resets */ }).then(function () {
      rebootTimers.push(setTimeout(rebootPoll, 2200));
      function rebootPoll() {
        var headers = { "Accept": "application/json" };
        if (token) headers["X-Mcmpy-Session"] = token;
        fetch("/api/state", { headers: headers, cache: "no-store", credentials: "same-origin" }).then(function (response) {
          if (response.status === 401) {
            return fetch("/api/session", { cache: "no-store", credentials: "same-origin" }).then(function (sr) {
              if (!sr.ok) throw new Error("HTTP " + sr.status);
              return sr.json().then(function (doc) { finishReboot(!!doc.auth_required); });
            });
          }
          if (!response.ok) throw new Error("HTTP " + response.status);
          return response.json().then(function (doc) {
            var dev = doc.device || {};
            var bootChanged = dev.boot_id && oldBoot && dev.boot_id !== oldBoot;
            var uptimeReset = dev.uptime_s != null && oldUptime > 0 && Number(dev.uptime_s) < oldUptime - 1;
            if (bootChanged || uptimeReset) {
              finishReboot(false);
            } else {
              throw new Error("still running old boot");
            }
          });
        }).catch(function () {
          if (!rebooting) return;
          rebootPoll.attempts = (rebootPoll.attempts || 0) + 1;
          if (rebootPoll.attempts < 60) {
            rebootTimers.push(setTimeout(rebootPoll, 1600));
          } else {
            rebooting = false;
            showRebootOverlay("Station offline", "The station did not return", "Check that the device has power and that this browser is on the same network, then reload the page.");
          }
        });
      }
    });
  }
  function doManagerReboot() {
    confirmDialog({
      eyebrow: "Manager mode",
      title: "Return to manager mode?",
      message: "The station will restart and this WebUI will stop serving until you activate an app again.",
      points: ["Shared WiFi provisioning lives in manager mode.", "This browser tab will disconnect from the console."],
      confirmLabel: "Return to manager",
      danger: true,
      onConfirm: function () {
        clearAuthTimers();
        closeCommandPalette();
        showRebootOverlay("Manager mode", "Restarting into manager mode", "The WebUI will stop serving. Connect to the device setup AP at http://192.168.4.1/ or use the local manager page over Bluetooth.");
        api("/api/manager", {}, "POST").then(function () {
          setTimeout(function () {
            if (!$("rebootOverlay").hidden) {
              $("rebootTitle").textContent = "Manager mode starting";
              $("rebootMessage").textContent = "This WebUI has stopped. Connect to the device setup AP at http://192.168.4.1/ or use the local manager page over Bluetooth.";
            }
          }, 1400);
        }).catch(function (err) {
          $("rebootOverlay").hidden = true;
          toast(err.message || "Could not request manager mode", true);
          startSession();
        });
      }
    });
  }
  function discardConfig() {
    if (ui.configTab === "radio") ui.radioBaseline = radioValuesFromState(selectedRadioNode());
    if (ui.configTab === "repeater") ui.repeaterBaseline = repeaterValuesFromState();
    toast("Changes discarded");
    renderCurrent(true);
  }
  function saveConfig() {
    if (ui.configTab === "radio") {
      var vals = radioFormValues();
      if (!vals) return;
      if (!ui.radioNodeId) { toast("Select a live node first", true); return; }
      vals.preamble = isNaN(vals.preamble) ? 0 : vals.preamble;
      if (!isFinite(vals.freq_mhz) || !isFinite(vals.bw_hz) || !isFinite(vals.sf) || !isFinite(vals.cr) || !isFinite(vals.tx_power) || !isFinite(vals.tx_duty_cycle)) {
        toast("Enter valid radio values", true);
        return;
      }
      api("/api/nodes/" + encodeURIComponent(ui.radioNodeId) + "/radio", vals).then(function () {
        ui.radioBaseline = vals;
        toast("Radio settings saved");
        return reloadState();
      }).catch(function (err) { toast(err.message, true); });
      return;
    }
    if (ui.configTab === "repeater") {
      var rep = nodeById("repeater") || {};
      var cur = repeaterFormValues();
      if (!cur) return;
      if (!rep.live) {
        api("/api/repeater", { enabled: cur.enabled }).then(function (res) {
          if (markReboot(res, cur.enabled ? "Repeater enable state saved. Restart needed." : "Repeater disable state saved. Restart needed.")) toast("Repeater state saved. Restart needed.");
          else toast("Repeater state unchanged");
          return reloadState();
        }).catch(function (err) { toast(err.message, true); });
        return;
      }
      if (!cur.name.trim()) { toast("Repeater name is required", true); return; }
      var body = {
        enabled: cur.enabled, name: cur.name.trim(), latitude: cur.latitude, longitude: cur.longitude,
        owner_info: cur.owner_info, guest_password: cur.guest_password, read_only_password: cur.read_only_password,
        advert_loc_policy: cur.advert_loc_policy, advert_interval_s: cur.advert_interval_s,
        flood_advert_interval_s: cur.flood_advert_interval_s, path_hash_mode: cur.path_hash_mode,
        repeat: cur.repeat, allow_read_only: cur.allow_read_only, multi_acks: cur.multi_acks
      };
      if (isNaN(body.latitude)) body.latitude = 0;
      if (isNaN(body.longitude)) body.longitude = 0;
      if (cur.admin_password) body.admin_password = cur.admin_password;
      api("/api/repeater", body).then(function (res) {
        if (markReboot(res, "Repeater enable state changed. Restart needed.")) toast("Repeater settings saved. Restart needed.");
        else toast("Repeater settings saved");
        return reloadState();
      }).catch(function (err) { toast(err.message, true); });
    }
  }
  function runTerminal(line) {
    line = String(line || "").trim();
    if (!line) return;
    var nodeId = selectedNodeId();
    if (!nodeId) { toast("Select a node first", true); return; }
    var input = $("termInput");
    if (input) input.value = line;
    setTerminalOutput(nodeId, "> " + line + "\nrunning...");
    api("/api/nodes/" + encodeURIComponent(nodeId) + "/command", { line: line }).then(function (doc) {
      setTerminalOutput(nodeId, "> " + line + "\n" + (doc.output || "(no output)"));
    }).catch(function (err) {
      setTerminalOutput(nodeId, "> " + line + "\nerror: " + err.message);
    });
  }
  function setTerminalOutput(nodeId, text) {
    ui.termOutputs[nodeId] = text;
    if (selectedNodeId() !== nodeId) return;
    var out = $("termOut");
    if (out) {
      out.textContent = text;
      out.scrollTop = out.scrollHeight;
    }
  }
  function downloadBackup(includeSecrets) {
    function go() {
      api("/api/backup" + (includeSecrets ? "?include_secrets=1" : "")).then(function (doc) {
        downloadJson(doc, includeSecrets ? "mcmpy-webui-backup-secrets.json" : "mcmpy-webui-backup.json");
        var hint = $("backupHint");
        if (hint) hint.textContent = includeSecrets ? "Full backup downloaded. Treat it as a secret." : "Redacted backup downloaded.";
        toast(includeSecrets ? "Full backup downloaded" : "Redacted backup downloaded");
      }).catch(function (err) { toast(err.message, true); });
    }
    if (includeSecrets) {
      confirmDialog({
        eyebrow: "Secrets",
        title: "Download a backup with secrets?",
        message: "This file includes WebUI secrets in plaintext. Store it securely.",
        confirmLabel: "Download with secrets",
        danger: true,
        onConfirm: go
      });
    } else go();
  }
  function handleBackupFile(file) {
    if (!file) return;
    var reader = new FileReader();
    reader.onload = function () {
      var doc;
      try { doc = JSON.parse(String(reader.result || "")); }
      catch (e) { toast("Invalid backup file", true); return; }
      api("/api/backup/import", doc).then(function (res) {
        markReboot(res, "Backup imported. Restart needed.");
        toast("Backup imported. Restart needed.");
        $("rebootOverlay").hidden = true;
        S = null;
        lastEventSeq = 0;
        ADVERTS = [];
        TRACES = [];
        PATH_DISC = [];
        storeToken("");
        authenticated = false;
        clearAuthTimers();
        startSession();
      }).catch(function (err) { toast(err.message, true); });
    };
    reader.readAsText(file);
  }
  function setSecurityPassword() {
    var input = $("s_pwd");
    var pwd = input ? input.value : "";
    if (!pwd || pwd.length < 8) { toast("Password must be at least 8 characters", true); return; }
    api("/api/security", { webui_password: pwd }).then(function (res) {
      if (res && res.token) {
        storeToken(res.token);
        authRequired = true;
        authenticated = true;
      }
      toast("WebUI password set. Other sessions signed out.");
      return reloadState();
    }).catch(function (err) { toast(err.message, true); });
  }
  function clearSecurityPassword() {
    confirmDialog({
      eyebrow: "Open access",
      title: "Clear the WebUI password?",
      message: "Anyone on this network will be able to open the console and change settings.",
      points: ["Open access stays visible with a warning on Home and Configure.", "The current browser remains signed in at the console."],
      confirmLabel: "Clear password",
      danger: true,
      onConfirm: function () {
        api("/api/security", { webui_password: "" }).then(function () {
          storeToken("");
          authRequired = false;
          authenticated = true;
          toast("Password cleared. Open access enabled.");
          return reloadState();
        }).catch(function (err) { toast(err.message, true); });
      }
    });
  }
  function removeCompanionConfirm(node) {
    confirmDialog({
      eyebrow: "Companion",
      title: "Remove " + (node.name || node.id) + "?",
      message: "The companion entry is removed from WebUI state. Its saved node config directory stays on the device.",
      points: ["Restart the station after removing a companion.", "If this companion owned the BLE slot, choose another or leave it empty."],
      confirmLabel: "Remove companion",
      danger: true,
      onConfirm: function () {
        api("/api/companions/" + encodeURIComponent(node.id), {}, "DELETE").then(function (res) {
          if (markReboot(res, "Companion removed. Restart needed.")) toast("Companion removed. Restart needed.");
          else toast("Companion removed");
          return reloadState();
        }).catch(function (err) { toast(err.message, true); });
      }
    });
  }
  function saveBleSelection(select) {
    var value = select ? select.value : "";
    api("/api/ble", { id: value || null }).then(function (res) {
      if (markReboot(res, "BLE companion selection changed. Restart needed.")) toast("BLE selection saved. Restart needed.");
      else toast("BLE selection unchanged");
      return reloadState();
    }).catch(function (err) { toast(err.message, true); });
  }
  function addChannel(nodeId, form) {
    var name = form.querySelector('[name="name"]').value.trim();
    var psk = form.querySelector('[name="psk_hex"]').value.trim();
    if (!name) { toast("Channel name is required", true); return; }
    var body = { action: "add", name: name };
    if (psk) body.psk_hex = psk;
    api("/api/nodes/" + encodeURIComponent(nodeId) + "/channels", body).then(function () {
      toast("Channel added");
      return reloadState();
    }).catch(function (err) { toast(err.message, true); });
  }
  function addRegion(nodeId, form) {
    var name = form.querySelector('[name="name"]').value.trim();
    var psk = form.querySelector('[name="psk_hex"]').value.trim();
    if (!name) { toast("Region name is required", true); return; }
    var body = { action: "add", name: name };
    if (psk) body.psk_hex = psk;
    api("/api/nodes/" + encodeURIComponent(nodeId) + "/regions", body).then(function () {
      toast("Region added");
      return reloadState();
    }).catch(function (err) { toast(err.message, true); });
  }
  function sendMessage(nodeId, info, text) {
    var body = { node_id: nodeId, kind: info.type, text: text };
    if (info.type === "channel") body.channel = info.id;
    else body.pubkey = info.id;
    return api("/api/messages/send", body).then(function (doc) {
      if (doc.message) mergeMessages([doc.message]);
      var input = $("msgText");
      if (input) input.value = "";
      delete local.drafts[ui.convKey];
      saveMirror();
      renderConversationList();
      renderChatMessages(true);
      updateComposer();
      updateChrome();
      toast(doc.message && doc.message.status === "pending" ? "Message sent, awaiting ACK" : "Message sent");
    });
  }

  // -- state loading, routing and live updates -------------------------------

  function applySnapshot(doc, compact) {
    var prevNodes = {};
    allNodes().forEach(function (n) { prevNodes[n.id] = n; });
    (doc.nodes || []).forEach(function (n) {
      var old = prevNodes[n.id];
      if (!old) return;
      if (compact) {
        ["channels", "regions", "contacts", "neighbors", "acl_clients"].forEach(function (k) {
          if (n[k] === undefined) n[k] = old[k] || [];
        });
      }
    });
    S = doc;
    (doc.nodes || []).forEach(function (n) {
      ["channels", "regions", "contacts", "neighbors", "acl_clients"].forEach(function (k) {
        if (!Array.isArray(n[k])) n[k] = (prevNodes[n.id] && prevNodes[n.id][k]) || [];
      });
      if (n.enabled == null) n.enabled = !!n.live;
    });
    lastEventSeq = Math.max(lastEventSeq, Number((doc.device && doc.device.event_seq) || 0));
    mergeCaptured();
    return doc;
  }
  function loadState(compact) {
    return api("/api/state" + (compact ? "?compact=1" : "")).then(function (doc) {
      var first = !S;
      applySnapshot(doc, compact);
      if (first) {
        storageId = location.host || "station";
        loadLocal();
        applyTheme(local.theme || "system");
      }
      return doc;
    });
  }
  function loadMessages() {
    return api("/api/messages?limit=500").then(function (doc) {
      mergeMessages(doc.messages || []);
      saveMirror();
      if (ui.page === "messages" && appActive) updateMessagesLive();
      else updateChrome();
    }).catch(function () { /* optional reflection */ });
  }
  function loadPackets() {
    return api("/api/packets?limit=500").then(function (doc) {
      mergePackets(doc.packets || []);
      saveMirror();
      if (ui.page === "traffic" && appActive) updateTrafficLive();
    }).catch(function () { /* optional reflection */ });
  }
  function scheduleState() {
    clearTimeout(stateTimer);
    stateTimer = setTimeout(function () {
      if (!S || rebooting || document.hidden) return;
      loadState(true).then(function () { if (appActive) softRefresh(); }).catch(function () {});
    }, 700);
  }
  function firstPathToken(hash) {
    return String(hash || "").replace(/^#\/?/, "").split("?")[0].split("/").filter(function (p) { return p !== ""; });
  }
  function routeHashFor(page, sub) {
    if (page === "network") return "#/network/" + (sub || "contacts");
    if (page === "configure") return "#/configure/" + (sub || "radio");
    return "#/" + page;
  }
  function applyRoute(force) {
    if (ui.ignoreNextHash) {
      ui.ignoreNextHash = false;
      return;
    }
    var targetHash = location.hash || "#/home";
    var parts = firstPathToken(targetHash);
    var targetPage = parts[0] || "home";
    if (["home", "network", "messages", "traffic", "configure"].indexOf(targetPage) < 0) targetPage = "home";
    var targetSub = parts[1] || "";
    if (targetPage === "network") targetSub = networkTabLabel(targetSub) ? targetSub : "contacts";
    if (targetPage === "configure") targetSub = configTabLabel(targetSub) ? targetSub : "radio";
    var previousPage = ui.page;
    var destination = routeHashFor(targetPage, targetSub);
    if (!force && S && hasDirtyForm() && destination !== ui.activeHash) {
      var discardTarget = destination;
      ui.ignoreNextHash = true;
      location.hash = ui.activeHash || "#/home";
      confirmDialog({
        eyebrow: "Unsaved changes",
        title: "Discard unsaved changes?",
        message: "The radio or repeater form has changes that have not been applied.",
        confirmLabel: "Discard and leave",
        danger: true,
        onConfirm: function () {
          ui.radioBaseline = null;
          ui.repeaterBaseline = null;
          navigate(discardTarget);
        }
      });
      return;
    }
    ui.page = targetPage;
    ui.sub = targetSub;
    if (targetPage === "network") ui.networkTab = targetSub;
    else if (targetPage === "configure") ui.configTab = targetSub;
    if (targetPage === "messages") {
      if (previousPage !== "messages" && !ui.pendingChatOpen) ui.mobileChat = false;
      ui.pendingChatOpen = false;
    }
    if (!S) return;
    ui.radioBaseline = null;
    ui.repeaterBaseline = null;
    ui.activeHash = destination;
    if (location.hash !== destination) {
      ui.ignoreNextHash = true;
      location.hash = destination;
    }
    renderCurrent(true);
  }
  function navigate(hash) {
    if (location.hash === hash) applyRoute(true);
    else location.hash = hash;
  }
  function softRefresh() {
    if (!S || rebooting) return;
    updateChrome();
    if (hasDirtyForm() || isEditing()) return;
    if (ui.page === "messages") updateMessagesLive();
    else if (ui.page === "traffic") updateTrafficLive();
    else renderCurrent(true);
  }
  function renderCurrent(force) {
    if (!S) return;
    if (!force && (hasDirtyForm() || isEditing())) {
      updateChrome();
      return;
    }
    if (ui.page === "home") renderHome();
    else if (ui.page === "network") renderNetwork();
    else if (ui.page === "messages") { renderMessages(); }
    else if (ui.page === "traffic") renderTraffic();
    else if (ui.page === "configure") renderConfigure();
    else renderHome();
    renderScopeBar();
    updateChrome();
    bindViewForms();
  }
  function bindViewForms() {
    if (ui.page === "configure" && ui.configTab === "radio") radioPreambleHint();
  }

  function stopSSE() {
    if (sseAbort) {
      try { sseAbort.abort(); } catch (e) { /* ignore */ }
      sseAbort = null;
    }
    clearTimeout(sseRetryTimer);
    sseRetryTimer = null;
    sseConnected = false;
  }
  function scheduleSSERetry() {
    clearTimeout(sseRetryTimer);
    sseRetryTimer = setTimeout(function () {
      if (!appActive || rebooting || document.hidden) return;
      if (!sseAbort) startSSE();
    }, 4000);
  }
  function handleSSEFrame(frame) {
    var lines = String(frame || "").split("\n");
    var eventName = "message";
    var data = null;
    var id = "";
    lines.forEach(function (line) {
      if (!line || line.charAt(0) === ":") return;
      var idx = line.indexOf(":");
      var field = idx >= 0 ? line.slice(0, idx) : line;
      var value = idx >= 0 ? line.slice(idx + 1) : "";
      if (value && value.charAt(0) === " ") value = value.slice(1);
      if (field === "event") eventName = value || "message";
      else if (field === "data") data = data == null ? value : data + "\n" + value;
      else if (field === "id") id = value;
    });
    if (id) lastEventSeq = Math.max(lastEventSeq, Number(id) || 0);
    if (data == null) return;
    var parsed = null;
    try { parsed = JSON.parse(data); } catch (e) { return; }
    handleLive(eventName, parsed);
  }
  function startSSE() {
    if (!window.fetch || !window.ReadableStream || !window.AbortController) {
      setConnection("live", "Polling");
      return;
    }
    stopSSE();
    var controller = new AbortController();
    sseAbort = controller;
    var headers = { "Accept": "text/event-stream" };
    if (sessionToken) headers["X-Mcmpy-Session"] = sessionToken;
    fetch("/api/events?since=" + encodeURIComponent(lastEventSeq), {
      headers: headers,
      signal: controller.signal,
      cache: "no-store",
      credentials: "same-origin"
    }).then(function (response) {
      if (response.status === 401) {
        handleUnauthorized("Session ended. Sign in again.");
        return null;
      }
      if (!response.ok || !response.body) throw new Error("Live stream HTTP " + response.status);
      sseConnected = true;
      setConnection("live", "Live");
      var reader = response.body.getReader();
      var buffer = "";
      function pump() {
        return reader.read().then(function (chunk) {
          if (chunk.done) throw new Error("stream closed");
          buffer += decoder ? decoder.decode(chunk.value, { stream: true }) : String.fromCharCode.apply(null, chunk.value);
          buffer = buffer.replace(/\r\n/g, "\n");
          var boundary;
          while ((boundary = buffer.indexOf("\n\n")) >= 0) {
            var frame = buffer.slice(0, boundary);
            buffer = buffer.slice(boundary + 2);
            handleSSEFrame(frame);
          }
          return pump();
        });
      }
      return pump();
    }).catch(function () {
      if (controller.signal && controller.signal.aborted) return;
      if (sseAbort === controller) sseAbort = null;
      sseConnected = false;
      if (!appActive || rebooting) return;
      setConnection("stale", "Polling");
      scheduleSSERetry();
    });
  }
  function handleLive(type, data) {
    if (!data || !S) return;
    if (type === "packet") {
      mergePackets([data]);
      saveMirror();
      if (ui.page === "traffic") updateTrafficLive();
    } else if (type === "message") {
      var isActive = ui.page === "messages" && convKeyFor(data) === ui.convKey;
      var existing = false;
      MESSAGES.forEach(function (m) { if (messageKey(m) === messageKey(data)) existing = true; });
      mergeMessages([data]);
      saveMirror();
      if (ui.page === "messages") updateMessagesLive();
      else updateChrome();
      if (!existing && !isActive) notifyMessage(data);
    } else if (type === "ack") {
      MESSAGES.forEach(function (m) {
        if (data.message_seq && Number(m.seq) === Number(data.message_seq)) {
          m.status = "acked";
          m.trip_ms = data.trip_ms;
        } else if (!data.message_seq && data.ack && Number(m.ack) === Number(data.ack) && (!data.node_id || m.node_id === data.node_id)) {
          m.status = "acked";
          m.trip_ms = data.trip_ms;
        }
      });
      saveMirror();
      if (ui.page === "messages") updateMessagesLive();
    } else if (type === "advert") {
      ADVERTS = mergeByKey(ADVERTS, [data], function (a) { return a.pubkey + "|" + a.timestamp + "|" + a.name; });
      if (S.counts) S.counts.adverts = Math.max(Number(S.counts.adverts || 0), ADVERTS.length);
      if (ui.page === "traffic") updateTrafficLive();
      scheduleState();
    } else if (type === "trace") {
      TRACES = mergeByKey(TRACES, [data], function (t) { return (t.node_id || "") + "|" + t.tag + "|" + (t.path_hashes_hex || ""); });
      if (ui.page === "network" && ui.networkTab === "routes") renderNetworkContent();
    } else if (type === "path_discovery") {
      PATH_DISC = mergeByKey(PATH_DISC, [data], function (r) { return (r.node_id || "") + "|" + r.peer + "|" + r.tag; });
      if (ui.page === "network" && ui.networkTab === "routes") renderNetworkContent();
      scheduleState();
    } else if (type === "path") {
      scheduleState();
    }
  }
  function startLive() {
    clearInterval(pollTimer);
    clearTimeout(stateTimer);
    stopSSE();
    setConnection("connecting", "Connecting");
    startSSE();
    pollTimer = setInterval(function () {
      if (document.hidden || rebooting) return;
      loadState(true).then(function () {
        if (!appActive) return;
        if (!sseConnected) { loadMessages(); loadPackets(); }
        softRefresh();
      }).catch(function () { if (appActive) setConnection("stale", "Offline"); });
    }, 15000);
  }

  // -- command palette -------------------------------------------------------
  function commandPaletteItems() {
    var items = [];
    function add(group, title, meta, iconName, run) {
      items.push({ group: group, title: title, meta: meta || "", icon: iconName, run: run });
    }
    add("Go to", "Home", "overview", "home", function () { navigate("#/home"); });
    add("Go to", "Messages", "conversations", "message", function () { navigate("#/messages"); });
    add("Go to", "Traffic", "packets and RF", "activity", function () { navigate("#/traffic"); });
    if (hasCompanionNodes()) {
      add("Go to", "Network / Contacts", "peers", "network", function () { navigate("#/network/contacts"); });
      add("Go to", "Network / Channels", "groups", "message", function () { navigate("#/network/channels"); });
    }
    add("Go to", "Network / Neighbours", "heard directly", "compass", function () { navigate("#/network/neighbors"); });
    add("Go to", "Network / Regions", "flood scopes", "layers", function () { navigate("#/network/regions"); });
    add("Go to", "Network / Routes and traces", "path discovery", "route", function () { navigate("#/network/routes"); });
    CONFIG_TABS.forEach(function (tab) {
      add("Configure", tab[1], "settings", tab[2], function () { navigate("#/configure/" + tab[0]); });
    });
    add("Actions", "Send flood advert", "repeater", "radio", function () { handleAction("send-advert", { getAttribute: function () { return "flood"; } }); });
    add("Actions", "Send zero-hop advert", "repeater", "radio", function () { handleAction("send-advert", { getAttribute: function () { return "zero"; } }); });
    add("Actions", "Discover neighbours", "repeater", "compass", function () { handleAction("discover", { getAttribute: function () { return ""; } }); });
    add("Actions", "Sync clock", "NTP", "clock", function () { handleAction("sync-clock", { getAttribute: function () { return ""; } }); });
    add("Actions", "Open setup", "station setup", "compass", function () { openSetupDialog(); });
    add("Actions", "Restart station", "apply pending changes", "power", function () { openRebootDialog(); });
    add("Actions", "Return to manager", "WiFi and apps", "exit", function () { doManagerReboot(); });
    add("Appearance", "Day theme", "light", "eye", function () { applyTheme("light"); saveLocalSoon(); });
    add("Appearance", "Night theme", "dark", "eye-off", function () { applyTheme("dark"); saveLocalSoon(); });
    add("Appearance", "Auto theme", "follow system", "sliders", function () { applyTheme("system"); saveLocalSoon(); });
    if (authRequired && authenticated && S && S.device && S.device.webui_auth) {
      add("Actions", "Sign out", "end session", "logout", function () { logout(); });
    }
    allNodes().forEach(function (node) {
      var scopeMeta = node.kind + (node.pending ? " / pending restart" : (node.live ? "" : " / disabled"));
      add("Node scope", "Switch to " + (node.name || node.id), scopeMeta, "cpu", function () {
        setNodeScope(node.id);
        toast("Node scope set to " + (node.name || node.id));
      });
    });
    var selNode = selectedNode();
    if (selNode && selNode.kind === "companion") {
      (selNode.channels || []).forEach(function (ch) {
        add("Conversations", ch.name, nodeName(selectedNodeId()) + " / channel", "message", function () {
          openConversation(selectedNodeId(), "channel", ch.name);
        });
      });
      (selNode.contacts || []).filter(contactMessageable).slice(0, 40).forEach(function (c) {
        add("Conversations", c.name || shortPub(c.pubkey), "direct message", "message", function () {
          openConversation(selectedNodeId(), "contact", c.pubkey);
        });
      });
    }
    return items;
  }
  function renderCommandResults(query) {
    var box = $("commandResults");
    if (!box) return;
    var q = String(query || "").toLowerCase().trim();
    var items = commandPaletteItems().filter(function (item) {
      if (!q) return true;
      return (item.title + " " + item.meta + " " + item.group).toLowerCase().indexOf(q) >= 0;
    });
    commandItems = items.slice(0, 60);
    if (commandActive >= commandItems.length) commandActive = 0;
    if (!commandItems.length) {
      box.innerHTML = '<div class="command-empty">No pages or actions match.</div>';
      return;
    }
    var html = "";
    var lastGroup = "";
    commandItems.forEach(function (item, idx) {
      if (item.group !== lastGroup) {
        html += '<div class="command-group-label">' + esc(item.group) + "</div>";
        lastGroup = item.group;
      }
      html += '<button type="button" class="command-item' + (idx === commandActive ? " active" : "") + '" data-command-index="' + idx + '">' +
        icon(item.icon) + '<span class="ci-title">' + esc(item.title) + "</span>" +
        (item.meta ? '<span class="ci-meta">' + esc(item.meta) + "</span>" : "") + "</button>";
    });
    box.innerHTML = html;
    hydrateIcons(box);
  }
  function openCommandPalette() {
    var dialog = $("commandDialog");
    $("commandInput").value = "";
    commandActive = 0;
    renderCommandResults("");
    if (typeof dialog.showModal === "function") {
      if (!dialog.open) dialog.showModal();
    } else dialog.setAttribute("open", "");
    setTimeout(function () { try { $("commandInput").focus(); } catch (e) {} }, 20);
  }
  function closeCommandPalette() {
    var dialog = $("commandDialog");
    if (dialog.open && typeof dialog.close === "function") dialog.close();
    else dialog.removeAttribute("open");
  }
  function runCommandItem(index) {
    var item = commandItems[index];
    if (!item) return;
    closeCommandPalette();
    setTimeout(function () { if (item.run) item.run(); }, 0);
  }

  // -- boot / auth entry -----------------------------------------------------

  function enterApp() {
    return loadState(false).then(function () {
      return Promise.all([loadMessages(), loadPackets()]);
    }).then(function () {
      applyTheme(local.theme || "system");
      $("login").hidden = true;
      $("app").hidden = false;
      appActive = true;
      hydrateIcons(document);
      if (!location.hash || location.hash === "#/" || location.hash === "#") location.hash = "#/home";
      var parts = firstPathToken(location.hash);
      ui.page = parts[0] || "home";
      ui.sub = parts[1] || "";
      if (ui.page === "network") ui.networkTab = networkTabLabel(ui.sub) ? ui.sub : "contacts";
      if (ui.page === "configure") ui.configTab = configTabLabel(ui.sub) ? ui.sub : "radio";
      if (["home", "network", "messages", "traffic", "configure"].indexOf(ui.page) < 0) { ui.page = "home"; location.hash = "#/home"; }
      ui.activeHash = routeHashFor(ui.page, ui.page === "network" ? ui.networkTab : (ui.page === "configure" ? ui.configTab : ""));
      renderCurrent(true);
      startLive();
      setTimeout(function () {
        var boot = $("boot");
        if (boot) boot.classList.add("is-done");
        setTimeout(function () { if (boot) boot.hidden = true; }, 220);
      }, 30);
      if (S && S.device && S.device.needs_setup && !local.wizardDismissed && !ui.setupOffered) {
        setTimeout(openSetupDialog, 260);
      }
    }).catch(function (err) {
      if (err && err.unauthorized) return;
      showBootError("Could not load station state.");
    });
  }

  // -- actions and forms -----------------------------------------------------

  function sendActiveMessage() {
    var conv = activeConversation();
    var input = $("msgText");
    if (!conv || !input) { toast("Select a conversation first", true); return; }
    var text = input.value.trim();
    if (!text) return;
    var info = parseConvKey(conv.key);
    sendMessage(info.nodeId, info, text).catch(function (err) {
      toast(err.message || "Message could not be sent", true);
    });
  }
  function handleAction(action, el) {
    if (!action) return;
    var nodeId = selectedNodeId();
    var node = selectedNode();
    if (action === "send-advert") {
      var mode = el && el.getAttribute ? (el.getAttribute("data-mode") || "flood") : "flood";
      var targetId = el && el.getAttribute && el.getAttribute("data-node") ? el.getAttribute("data-node") : nodeId;
      if (!targetId) { toast("Select a node first", true); return; }
      api("/api/nodes/" + encodeURIComponent(targetId) + "/advert", { mode: mode }).then(function () {
        toast(mode === "zero" ? "Zero-hop advert sent" : "Flood advert sent");
      }).catch(function (err) { toast(err.message, true); });
      return;
    }
    if (action === "discover") {
      var repNode = nodeById("repeater");
      if (!repNode || !repNode.live) {
        toast("The live repeater is required to discover neighbours", true);
        return;
      }
      api("/api/nodes/repeater/discover", {}).then(function () {
        toast("Neighbour discovery started");
        scheduleState();
      }).catch(function (err) { toast(err.message, true); });
      return;
    }
    if (action === "discover-contact") {
      var pub = el.getAttribute("data-pub") || "";
      if (!nodeId || !pub) { toast("Select a contact first", true); return; }
      api("/api/nodes/" + encodeURIComponent(nodeId) + "/path-discovery", { pubkey: pub }).then(function () {
        toast("Path discovery sent");
        scheduleState();
      }).catch(function (err) { toast(err.message, true); });
      return;
    }
    if (action === "run-path-discovery") {
      var sel = $("pdContactSel");
      var peer = sel ? sel.value : "";
      if (!nodeId || !peer) { toast("Select a contact first", true); return; }
      api("/api/nodes/" + encodeURIComponent(nodeId) + "/path-discovery", { pubkey: peer }).then(function () {
        toast("Path discovery sent");
        scheduleState();
      }).catch(function (err) { toast(err.message, true); });
      return;
    }
    if (action === "send-trace") {
      var hopsInput = $("traceHops");
      var hashSel = $("traceHashSel");
      var rawHops = hopsInput ? hopsInput.value : "";
      var hops = rawHops.split(",").map(function (h) { return h.trim(); }).filter(function (h) { return !!h; });
      var hashSize = intValue(hashSel ? hashSel.value : "1", 1);
      if (!nodeId) { toast("Select a node first", true); return; }
      if (!hops.length) { toast("Enter at least one hop", true); return; }
      ui.traceHops = rawHops;
      ui.traceHash = String(hashSize);
      api("/api/nodes/" + encodeURIComponent(nodeId) + "/trace", {
        hops: hops,
        hash_size: hashSize
      }).then(function (doc) {
        if (doc && doc.path) ui.traceSentPath = doc.path;
        toast(doc.success ? "Trace sent" : "Trace sent, waiting for replies");
        scheduleState();
      }).catch(function (err) { toast(err.message, true); });
      return;
    }
    if (action === "run-terminal-cmd") {
      runTerminal(el.getAttribute("data-cmd") || "");
      return;
    }
    if (action === "switch-companion") {
      var comps = allCompanionNodes();
      var pick = comps.filter(function (n) { return n.live; })[0] || comps[0];
      if (pick) {
        setNodeScope(pick.id);
        toast("Node scope set to " + (pick.name || pick.id));
      }
      return;
    }
    if (action === "setup-enable-repeater") {
      api("/api/repeater", { enabled: true }).then(function (res) {
        closeDialog();
        if (markReboot(res, "Repeater enabled. Restart needed.")) toast("Repeater enabled. Restart needed.");
        else toast("Repeater already enabled");
        return reloadState();
      }).catch(function (err) { dialogError(err.message); });
      return;
    }
    if (action === "setup-add-companion") {
      closeDialog();
      openCompanionDialog(null);
      return;
    }
    if (action === "open-add-contact") { openContactDialog(); return; }
    if (action === "edit-companion") { openCompanionDialog(nodeById(el.getAttribute("data-id"))); return; }
    if (action === "add-companion") { openCompanionDialog(null); return; }
    if (action === "remove-companion") {
      var comp = nodeById(el.getAttribute("data-id"));
      if (comp) removeCompanionConfirm(comp);
      return;
    }
    if (action === "ble-pin") {
      var bleNode = nodeById(el.getAttribute("data-id"));
      if (bleNode) openBlePinDialog(bleNode);
      return;
    }
    if (action === "copy-repeater-key") {
      var rep = nodeById("repeater");
      copyText(rep && rep.pubkey ? rep.pubkey : "", "Public key");
      return;
    }
    if (action === "chat-contact") {
      openConversation(nodeId, "contact", el.getAttribute("data-pub") || "");
      return;
    }
    if (action === "chat-channel") {
      openConversation(nodeId, "channel", el.getAttribute("data-channel") || "");
      return;
    }
    if (action === "open-chat") { navigate("#/messages"); return; }
    if (action === "contact-back") {
      ui.contactPub = "";
      renderNetworkContent();
      return;
    }
    if (action === "chat-back") {
      ui.mobileChat = false;
      renderMessages();
      return;
    }
    if (action === "toggle-favorite") {
      if (!ui.convKey) return;
      var fi = local.favorites.indexOf(ui.convKey);
      if (fi >= 0) local.favorites.splice(fi, 1);
      else local.favorites.push(ui.convKey);
      saveLocalSoon();
      renderConversationList();
      renderChatHead();
      toast(fi >= 0 ? "Removed from favorites" : "Added to favorites");
      return;
    }
    if (action === "toggle-mute") {
      if (!ui.convKey) return;
      var mi = local.muted.indexOf(ui.convKey);
      if (mi >= 0) local.muted.splice(mi, 1);
      else local.muted.push(ui.convKey);
      saveLocalSoon();
      renderConversationList();
      renderChatHead();
      updateChrome();
      toast(mi >= 0 ? "Conversation unmuted" : "Conversation muted");
      return;
    }
    if (action === "messages-mark-read") {
      var current = selectedNodeId();
      MESSAGES.forEach(function (m) {
        if (m.node_id === current && m.direction === "in") local.seen[messageKey(m)] = Date.now();
      });
      saveLocalSoon();
      renderMessages();
      updateChrome();
      toast("Conversations marked read");
      return;
    }
    if (action === "clear-local") {
      confirmDialog({
        eyebrow: "Browser history",
        title: "Clear browser history?",
        message: "This clears the message, packet and draft mirror saved by this browser. Device configs and node state are not touched.",
        points: ["Device RAM rings still hold recent activity until the station restarts.", "Favorites and mute choices are kept."],
        confirmLabel: "Clear browser history",
        danger: true,
        onConfirm: function () {
          local.messages = [];
          local.packets = [];
          local.seen = {};
          local.drafts = {};
          MESSAGES = [];
          PACKETS = [];
          saveLocal();
          if (ui.page === "messages") renderMessages();
          updateChrome();
          toast("Browser history cleared");
        }
      });
      return;
    }
    if (action === "notify") {
      if (!("Notification" in window)) { toast("Notifications are not available in this browser", true); return; }
      Notification.requestPermission().then(function (perm) {
        toast(perm === "granted" ? "Notifications enabled" : "Notifications were not enabled", perm !== "granted");
        renderCurrent(true);
      }).catch(function () { toast("Notifications were not enabled", true); });
      return;
    }
    if (action === "sync-clock") {
      api("/api/clock/sync", {}).then(function () {
        toast("Clock sync started");
        setTimeout(function () { reloadState(); }, 1600);
      }).catch(function (err) { toast(err.message, true); });
      return;
    }
    if (action === "geo") {
      if (!navigator.geolocation) { toast("Location is not available in this browser", true); return; }
      navigator.geolocation.getCurrentPosition(function (pos) {
        var lat = $("r_lat"), lon = $("r_lon");
        if (lat) lat.value = Number(pos.coords.latitude).toFixed(6);
        if (lon) lon.value = Number(pos.coords.longitude).toFixed(6);
        updateChangeBar();
        toast("Location filled from this browser");
      }, function () {
        toast("Could not read browser location", true);
      }, { enableHighAccuracy: false, timeout: 8000 });
      return;
    }
    if (action === "remove-contact") {
      var cpub = el.getAttribute("data-pub") || "";
      var contact = contactByPub(node, cpub);
      confirmDialog({
        eyebrow: "Contact",
        title: "Remove " + ((contact && contact.name) || shortPub(cpub)) + "?",
        message: "The saved contact is removed from this node. Direct conversations with it stay in the browser mirror.",
        confirmLabel: "Remove contact",
        danger: true,
        onConfirm: function () {
          api("/api/nodes/" + encodeURIComponent(nodeId) + "/contacts", { action: "remove", pubkey: cpub }).then(function () {
            ui.contactPub = "";
            toast("Contact removed");
            return reloadState();
          }).catch(function (err) { toast(err.message, true); });
        }
      });
      return;
    }
    if (action === "remove-neighbor") {
      var npub = el.getAttribute("data-pub") || "";
      api("/api/nodes/" + encodeURIComponent(nodeId) + "/neighbors/remove", { pubkey: npub }).then(function () {
        toast("Neighbour forgotten");
        return reloadState();
      }).catch(function (err) { toast(err.message, true); });
      return;
    }
    if (action === "remove-acl") {
      var apub = el.getAttribute("data-pub") || "";
      api("/api/nodes/" + encodeURIComponent(nodeId) + "/acl/remove", { pubkey: apub }).then(function () {
        toast("ACL client removed");
        return reloadState();
      }).catch(function (err) { toast(err.message, true); });
      return;
    }
    if (action === "remove-channel") {
      var cname = el.getAttribute("data-name") || "";
      confirmDialog({
        eyebrow: "Channel",
        title: "Remove " + cname + "?",
        message: "The channel and its PSK are removed from this node. Browser conversation history remains local.",
        confirmLabel: "Remove channel",
        danger: true,
        onConfirm: function () {
          api("/api/nodes/" + encodeURIComponent(nodeId) + "/channels", { action: "remove", name: cname }).then(function () {
            toast("Channel removed");
            return reloadState();
          }).catch(function (err) { toast(err.message, true); });
        }
      });
      return;
    }
    if (action === "remove-region") {
      var rname = el.getAttribute("data-name") || "";
      confirmDialog({
        eyebrow: "Region",
        title: "Remove " + rname + "?",
        message: "The flood scope is removed from this node and its config.",
        confirmLabel: "Remove region",
        danger: true,
        onConfirm: function () {
          api("/api/nodes/" + encodeURIComponent(nodeId) + "/regions", { action: "remove", name: rname }).then(function () {
            toast("Region removed");
            return reloadState();
          }).catch(function (err) { toast(err.message, true); });
        }
      });
      return;
    }
    if (action === "download-backup") { downloadBackup(false); return; }
    if (action === "download-backup-secrets") { downloadBackup(true); return; }
    if (action === "security-clear") { clearSecurityPassword(); return; }
    if (action === "discard-config") { discardConfig(); return; }
    if (action === "copy-radio-settings") {
      var sel = $("radioCopyFrom");
      if (!sel) return;
      var src = nodeById(sel.value);
      if (!src || !src.radio) return;
      if ($("rad_freq")) $("rad_freq").value = fmtInputNum(src.radio.freq_mhz);
      if ($("rad_bw")) $("rad_bw").value = fmtInputNum(src.radio.bw_hz);
      if ($("rad_sf")) $("rad_sf").value = String(src.radio.sf);
      if ($("rad_cr")) $("rad_cr").value = String(src.radio.cr);
      if ($("rad_tx")) $("rad_tx").value = fmtInputNum(src.radio.tx_power);
      if ($("rad_pre")) $("rad_pre").value = fmtInputNum(src.radio.preamble_setting);
      if ($("rad_duty")) $("rad_duty").value = fmtInputNum(src.tx_duty_cycle);
      radioPreambleHint();
      updateChangeBar();
      toast("Values copied into the form");
      return;
    }
    if (action === "toggle-packet-pause") { togglePacketPause(); return; }
    if (action === "reboot") { openRebootDialog(); return; }
    if (action === "manager") { doManagerReboot(); return; }
    if (action === "setup") { openSetupDialog(); return; }
    if (action === "logout") { logout(); return; }
    if (action === "save-config") { saveConfig(); return; }
    toast("Unknown action: " + action, true);
  }
  function submitViewForm(kind, form) {
    if (kind === "radio" || kind === "repeater") { saveConfig(); return; }
    if (kind === "save-ble") { saveBleSelection($("bleSel")); return; }
    if (kind === "security-set") { setSecurityPassword(); return; }
    if (kind === "add-channel") { addChannel(form.getAttribute("data-node"), form); return; }
    if (kind === "add-region") { addRegion(form.getAttribute("data-node"), form); return; }
    if (kind === "send-message") { sendActiveMessage(); return; }
    if (kind === "terminal") {
      var input = $("termInput");
      runTerminal(input ? input.value : "");
      if (input) input.value = "";
      return;
    }
  }
  function restoreInput(id, value) {
    var el = $(id);
    if (!el) return;
    el.value = value;
    try { el.focus(); if (el.setSelectionRange) el.setSelectionRange(value.length, value.length); } catch (e) { /* ignore */ }
  }
  function closeAccountMenu() {
    var menu = $("accountMenu");
    if (menu) menu.open = false;
  }
  function bindGlobalEvents() {
    $("loginForm").addEventListener("submit", submitLogin);
    var reveal = $("loginReveal");
    reveal.innerHTML = iconSvg("eye");
    reveal.addEventListener("click", function () {
      var input = $("loginPassword");
      var show = input.type === "password";
      input.type = show ? "text" : "password";
      reveal.innerHTML = iconSvg(show ? "eye-off" : "eye");
      reveal.setAttribute("aria-pressed", show ? "true" : "false");
      reveal.setAttribute("aria-label", show ? "Hide password" : "Show password");
      input.focus();
    });
    $("commandBtn").addEventListener("click", openCommandPalette);
    $("restartChip").addEventListener("click", openRebootDialog);
    $("commandInput").addEventListener("input", function () {
      commandActive = 0;
      renderCommandResults($("commandInput").value);
    });
    $("commandInput").addEventListener("keydown", function (event) {
      if (event.key === "ArrowDown") {
        event.preventDefault();
        commandActive = Math.min(Math.max(0, commandItems.length - 1), commandActive + 1);
        renderCommandResults($("commandInput").value);
        var active = document.querySelector("#commandResults .command-item.active");
        if (active && active.scrollIntoView) active.scrollIntoView({ block: "nearest" });
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        commandActive = Math.max(0, commandActive - 1);
        renderCommandResults($("commandInput").value);
        var up = document.querySelector("#commandResults .command-item.active");
        if (up && up.scrollIntoView) up.scrollIntoView({ block: "nearest" });
      } else if (event.key === "Enter") {
        event.preventDefault();
        runCommandItem(commandActive);
      } else if (event.key === "Escape") {
        event.preventDefault();
        closeCommandPalette();
      }
    });
    $("commandDialog").addEventListener("click", function (event) {
      if (event.target === $("commandDialog")) closeCommandPalette();
    });
    $("appDialog").addEventListener("submit", function (event) {
      event.preventDefault();
      if (dialogSubmit) dialogSubmit(event, event.target);
    });
    $("appDialog").addEventListener("click", function (event) {
      if (event.target && event.target.closest && event.target.closest("[data-dialog-close]")) closeDialog();
      else if (event.target === $("appDialog")) closeDialog();
    });
    $("appDialog").addEventListener("close", function () { dialogSubmit = null; });
    $("appDialog").addEventListener("cancel", function () { dialogSubmit = null; });
    $("appDialog").addEventListener("click", function (event) {
      if (event.target && event.target.closest && event.target.closest("[data-setup-skip]")) {
        closeDialog();
        local.wizardDismissed = true;
        saveLocalSoon();
        renderCurrent(true);
        toast("You can finish setup from Home later");
      }
    });

    document.addEventListener("click", function (event) {
      var target = event.target;
      if (!target || !target.closest) return;
      var themeBtn = target.closest("[data-theme-choice]");
      if (themeBtn) {
        applyTheme(themeBtn.getAttribute("data-theme-choice"));
        saveLocalSoon();
        closeAccountMenu();
        return;
      }
      var copyBtn = target.closest("[data-copy]");
      if (copyBtn) {
        event.preventDefault();
        copyText(copyBtn.getAttribute("data-copy"), copyBtn.getAttribute("data-copy-label") || "Value");
        return;
      }
      var closeBtn = target.closest("[data-dialog-close]");
      if (closeBtn) { event.preventDefault(); closeDialog(); return; }
      var scrollBtn = target.closest("[data-scroll]");
      if (scrollBtn) {
        event.preventDefault();
        var anchor = $(scrollBtn.getAttribute("data-scroll"));
        if (anchor) {
          anchor.scrollIntoView({ behavior: "smooth", block: "center" });
          var input = anchor.querySelector("input, select");
          if (input) setTimeout(function () { try { input.focus(); } catch (e) {} }, 220);
        }
        return;
      }
      var mentionBtn = target.closest("[data-mention]");
      if (mentionBtn) {
        var box = $("msgText");
        if (box) {
          box.value += "@[" + mentionBtn.getAttribute("data-mention") + "] ";
          if (ui.convKey) { local.drafts[ui.convKey] = box.value; saveLocalSoon(); }
          updateComposer();
          box.focus();
        }
        return;
      }
      var packetBtn = target.closest("[data-packet-seq]");
      if (packetBtn) {
        ui.selectedPacket = packetBtn.getAttribute("data-packet-seq");
        renderPacketRows();
        return;
      }
      var contactBtn = target.closest("[data-contact]");
      if (contactBtn) {
        ui.contactPub = contactBtn.getAttribute("data-contact");
        renderNetworkContent();
        return;
      }
      var nodeMsgBtn = target.closest("[data-node-messages]");
      if (nodeMsgBtn) {
        event.preventDefault();
        setNodeScope(nodeMsgBtn.getAttribute("data-node-messages"));
        navigate("#/messages");
        return;
      }
      var convBtn = target.closest("[data-conv]");
      if (convBtn) {
        var parsed = parseConvKey(convBtn.getAttribute("data-conv"));
        openConversation(parsed.nodeId, parsed.type, parsed.id);
        return;
      }
      var commandBtn = target.closest("[data-command-index]");
      if (commandBtn) {
        runCommandItem(intValue(commandBtn.getAttribute("data-command-index"), 0));
        return;
      }
      var actionBtn = target.closest("[data-action]");
      if (actionBtn) {
        event.preventDefault();
        var action = actionBtn.getAttribute("data-action");
        handleAction(action, actionBtn, event);
        if (action === "edit-companion" || action === "add-companion" || action === "ble-pin" || action === "open-add-contact" || action === "remove-companion" || action === "manager" || action === "logout") closeAccountMenu();
        return;
      }
      if ($("accountMenu") && $("accountMenu").open && !$("accountMenu").contains(target)) closeAccountMenu();
      if ($("accountMenu") && $("accountMenu").open && target.closest(".menu-item")) closeAccountMenu();
    });

    document.addEventListener("submit", function (event) {
      var form = event.target;
      if (!form || !form.getAttribute) return;
      if (form.closest && form.closest("#appDialog")) return;
      var kind = form.getAttribute("data-form");
      if (!kind) return;
      event.preventDefault();
      submitViewForm(kind, form);
    });

    document.addEventListener("change", function (event) {
      var t = event.target;
      if (!t || !t.id) return;
      if (t.id === "globalNodeSel") { setNodeScope(t.value); return; }
      if (t.id === "radioNodeSel") {
        ui.radioNodeId = t.value;
        ui.radioBaseline = null;
        renderCurrent(true);
        return;
      }
      if (t.id === "traceHashSel") { ui.traceHash = t.value; return; }
      if (t.id === "pktTypeSel") { ui.pktType = t.value; renderPacketRows(); return; }
      if (t.id === "pktRouteSel") { ui.pktRoute = t.value; renderPacketRows(); return; }
      if (t.id === "pktPause") {
        togglePacketPause();
        return;
      }
      if (t.id === "backupFile") {
        var file = t.files && t.files[0];
        handleBackupFile(file);
        t.value = "";
        return;
      }
      if (t.closest && t.closest("#radioForm, #repeaterForm")) {
        updateChangeBar();
        if (t.id === "rad_sf") radioPreambleHint();
      }
    });

    document.addEventListener("input", function (event) {
      var t = event.target;
      if (!t || !t.id) return;
      if (t.closest && t.closest("#radioForm, #repeaterForm")) {
        updateChangeBar();
        if (t.id === "rad_sf") radioPreambleHint();
        return;
      }
      if (t.id === "traceHops") {
        ui.traceHops = t.value;
        return;
      }
      if (t.id === "contactSearch") {
        ui.contactSearch = t.value;
        renderNetworkContent();
        restoreInput("contactSearch", t.value);
        return;
      }
      if (t.id === "convListSearch") {
        ui.convSearch = t.value;
        renderConversationList();
        return;
      }
      if (t.id === "chatSearch") {
        ui.chatFilter = t.value;
        renderChatMessages(false);
        return;
      }
      if (t.id === "pktSearch") {
        ui.pktSearch = t.value;
        renderPacketRows();
        return;
      }
      if (t.id === "msgText") {
        if (ui.convKey) {
          local.drafts[ui.convKey] = t.value;
          saveLocalSoon();
        }
        updateComposer();
        return;
      }
    });

    document.addEventListener("keydown", function (event) {
      if (!appActive) return;
      if ((event.ctrlKey || event.metaKey) && String(event.key).toLowerCase() === "k") {
        event.preventDefault();
        if ($("commandDialog").open) closeCommandPalette();
        else openCommandPalette();
        return;
      }
      var target = event.target;
      if (target && target.id === "msgText" && event.key === "Enter" && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        if (!$("sendBtn").disabled) submitViewForm("send-message", target.form);
      }
    });

    window.addEventListener("hashchange", function () { applyRoute(false); });
    window.addEventListener("beforeunload", function () {
      var input = $("msgText");
      if (input && ui.convKey) local.drafts[ui.convKey] = input.value;
      saveLocal();
    });
    document.addEventListener("visibilitychange", function () {
      if (document.hidden || !appActive || rebooting) return;
      loadState(true).then(function () {
        if (!sseConnected) { loadMessages(); loadPackets(); }
        softRefresh();
      }).catch(function () {});
    });
    if (window.matchMedia) {
      var media = window.matchMedia("(prefers-color-scheme: dark)");
      var onMedia = function () { if ((local.theme || "system") === "system") applyTheme("system"); };
      if (media.addEventListener) media.addEventListener("change", onMedia);
      else if (media.addListener) media.addListener(onMedia);
    }
  }

  bindGlobalEvents();
  applyTheme("system");
  startSession();
})();
