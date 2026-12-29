(function () {
  "use strict";

  var PREFIX = "mcmpy-bbs:v1:";
  var THEME_KEY = PREFIX + "theme";

  var state = null;
  var session = { auth_required: false, authenticated: true };

  var lastEventSeq = 0;
  var streamAbort = null;
  var streamRetry = null;
  var pollTimer = null;
  var streamGeneration = 0;
  var refreshTimer = null;

  var ui = {
    view: "overview",
    currentHash: "",
    roomId: null,
    loadedRoomId: null,
    roomMessages: null,
    roomLoading: false,
    roomError: "",
    roomRequest: 0,
    messageQuery: "",
    accountFilter: { q: "", status: "all", level: "all" },
    activityFilter: { q: "", kind: "all" }
  };

  function $(id) { return document.getElementById(id); }

  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function attr(value) { return esc(value); }

  var ICON_PATHS = {
    overview: '<rect x="4" y="4" width="7" height="7" rx="1.5"/><rect x="13" y="4" width="7" height="7" rx="1.5"/><rect x="4" y="13" width="7" height="7" rx="1.5"/><rect x="13" y="13" width="7" height="7" rx="1.5"/>',
    room: '<path d="M5 4h14v16H5z"/><path d="M8 8h8M8 12h8M8 16h5"/>',
    users: '<circle cx="9" cy="8" r="3"/><path d="M3.5 19c0-3 2-4.5 5.5-4.5s5.5 1.5 5.5 4.5"/><path d="M16 6.2a3 3 0 0 1 0 5.6M17 14.8c2.2.5 3.5 1.8 3.5 4.2"/>',
    activity: '<path d="M3 12h4l2.5-6 5 12 2.5-6h4"/>',
    sliders: '<path d="M4 7h10M18 7h2M4 17h2M10 17h10"/><circle cx="16" cy="7" r="2"/><circle cx="8" cy="17" r="2"/>',
    exit: '<path d="M10 4H5v16h5M14 8l4 4-4 4M9 12h9"/>',
    user: '<circle cx="12" cy="8" r="3.5"/><path d="M5 20c0-3.5 2.5-5.5 7-5.5s7 2 7 5.5"/>',
    shield: '<path d="M12 3l7 3v6c0 4.5-3 7.5-7 9-4-1.5-7-4.5-7-9V6z"/><path d="M9 12l2 2 4-4"/>',
    logout: '<path d="M10 4H5v16h5M14 8l4 4-4 4M9 12h9"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    edit: '<path d="M4 20h4l10-10-4-4L4 16zM13 7l4 4"/>',
    trash: '<path d="M4 7h16M9 7V4h6v3M7 7l1 13h8l1-13M10 11v5M14 11v5"/>',
    refresh: '<path d="M20 11a8 8 0 1 0-2 6M20 5v6h-6"/>',
    copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/>',
    lock: '<rect x="5" y="10" width="14" height="10" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/>',
    mail: '<rect x="4" y="6" width="16" height="12" rx="2"/><path d="M4 8l8 5 8-5"/>',
    key: '<circle cx="8" cy="15" r="4"/><path d="M11 12l8-8M16 7l2 2M18 5l2 2"/>',
    search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="M15.5 15.5L21 21"/>',
    broadcast: '<circle cx="12" cy="12" r="2"/><path d="M8.5 8.5a5 5 0 0 0 0 7M15.5 8.5a5 5 0 0 1 0 7M5.5 5.5a9 9 0 0 0 0 13M18.5 5.5a9 9 0 0 1 0 13"/>',
    wifi: '<path d="M4 9a13 13 0 0 1 16 0M7 12.5a8 8 0 0 1 10 0M10 16a3.5 3.5 0 0 1 4 0"/><circle cx="12" cy="19" r="0.7" fill="currentColor"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/>',
    alert: '<path d="M12 4l9 16H3z"/><path d="M12 10v4M12 17h.01"/>',
    check: '<path d="M5 12l4 4L19 6"/>',
    close: '<path d="M6 6l12 12M18 6L6 18"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    shielduser: '<path d="M12 3l7 3v5c0 4.5-3 7.5-7 9-4-1.5-7-4.5-7-9V6z"/><circle cx="12" cy="10.5" r="2.2"/><path d="M8.5 16c.8-1.5 2-2.2 3.5-2.2s2.7.7 3.5 2.2"/>',
    lockopen: '<rect x="5" y="10" width="14" height="10" rx="2"/><path d="M8 10V7a4 4 0 0 1 7.4-1.8"/>',
    undo: '<path d="M9 7L4 12l5 5M4 12h10a6 6 0 0 1 6 6"/>',
    ban: '<circle cx="12" cy="12" r="9"/><path d="M6 6l12 12"/>',
    pause: '<path d="M8 5v14M16 5v14"/>',
    eye: '<path d="M2.5 12s3.5-6 9.5-6 9.5 6 9.5 6-3.5 6-9.5 6-9.5-6-9.5-6z"/><circle cx="12" cy="12" r="2.5"/>'
  };

  function icon(name) {
    var body = ICON_PATHS[name] || ICON_PATHS.info;
    return '<span data-icon="' + attr(name) + '" aria-hidden="true"><svg viewBox="0 0 24 24">' + body + "</svg></span>";
  }

  function hydrateIcons(root) {
    var nodes = (root || document).querySelectorAll("[data-icon]");
    for (var i = 0; i < nodes.length; i++) {
      var node = nodes[i];
      var name = node.getAttribute("data-icon");
      var body = ICON_PATHS[name];
      if (!body) continue;
      node.innerHTML = '<svg viewBox="0 0 24 24">' + body + "</svg>";
    }
  }

  function formatWhen(epoch) {
    if (!epoch || Number(epoch) <= 0) return "Never";
    var date = new Date(Number(epoch) * 1000);
    try {
      return date.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
    } catch (e) {
      return date.toISOString().slice(0, 16).replace("T", " ");
    }
  }

  function formatExact(epoch) {
    if (!epoch || Number(epoch) <= 0) return "Time unavailable";
    var date = new Date(Number(epoch) * 1000);
    try {
      return date.toLocaleString([], { year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" });
    } catch (e) {
      return date.toISOString().slice(0, 19).replace("T", " ");
    }
  }

  function formatAgo(epoch) {
    if (!epoch || Number(epoch) <= 0) return "Never";
    var diff = Math.floor(Date.now() / 1000) - Number(epoch);
    if (diff < 0) diff = 0;
    if (diff < 5) return "Just now";
    if (diff < 60) return diff + "s ago";
    if (diff < 3600) return Math.floor(diff / 60) + "m ago";
    if (diff < 86400) return Math.floor(diff / 3600) + "h ago";
    return Math.floor(diff / 86400) + "d ago";
  }

  function formatIdle(ms) {
    var sec = Math.max(0, Math.floor(Number(ms || 0) / 1000));
    if (sec < 5) return "Just now";
    if (sec < 60) return sec + "s ago";
    if (sec < 3600) return Math.floor(sec / 60) + "m ago";
    if (sec < 86400) return Math.floor(sec / 3600) + "h ago";
    return Math.floor(sec / 86400) + "d ago";
  }

  function initialFor(name) {
    var text = String(name || "").trim();
    if (!text) return "?";
    try { return Array.from(text)[0].toUpperCase(); } catch (e) { return text.charAt(0).toUpperCase(); }
  }

  function avatarClass(key) {
    var sum = 0;
    var text = String(key || "");
    for (var i = 0; i < text.length; i++) sum += text.charCodeAt(i);
    var n = (sum % 5) + 1;
    return n === 1 ? "" : " av-" + n;
  }

  function roomById(id) {
    if (!state) return null;
    for (var i = 0; i < state.rooms.length; i++) {
      if (Number(state.rooms[i].id) === Number(id)) return state.rooms[i];
    }
    return null;
  }

  function userById(id) {
    if (!state) return null;
    for (var i = 0; i < state.users.length; i++) {
      if (Number(state.users[i].id) === Number(id)) return state.users[i];
    }
    return null;
  }

  function statCard(label, value, note) {
    return '<div class="stat-card"><div class="eyebrow">' + esc(label) + '</div>' +
      '<div class="stat-value">' + esc(value) + '</div>' +
      '<div class="stat-note">' + esc(note || "") + '</div></div>';
  }

  function levelBadge(level, levelName) {
    var cls = Number(level) >= 100 ? "signal" : Number(level) >= 50 ? "info" : Number(level) >= 10 ? "" : "warn";
    return '<span class="badge ' + cls + '">' + esc(levelName || "user") + '</span>';
  }

  function userStatusInfo(user) {
    if (user.status === "active" && user.level === 0) {
      return { key: "pending", label: "Pending", cls: "warn" };
    }
    if (user.status === "banned") return { key: "banned", label: "Banned", cls: "danger" };
    if (user.status === "timeout") {
      var days = user.remaining_days || 1;
      return { key: "timeout", label: "Suspended " + days + "d", cls: "danger" };
    }
    return { key: "active", label: "Active", cls: "ok" };
  }

  function kindLabel(kind) {
    var labels = {
      auth: "AUTH", account: "ACCT", message: "POST", mail: "MAIL", moderation: "MOD",
      room: "ROOM", policy: "POLICY", advert: "AD"
    };
    return labels[kind] || "EVT";
  }

  // -- network and auth -------------------------------------------------------

  function request(path, options, handleAuth) {
    options = options || {};
    var headers = { "Accept": "application/json" };
    var init = { method: options.method || "GET", headers: headers, credentials: "same-origin" };
    if (options.body !== undefined && options.body !== null) {
      headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(options.body);
    }
    return fetch(path, init).then(function (response) {
      return response.text().then(function (text) {
        var data = {};
        try { data = text ? JSON.parse(text) : {}; } catch (e) { data = { error: text || ("HTTP " + response.status) }; }
        if (!response.ok) {
          var error = new Error(data.error || ("Request failed (" + response.status + ")"));
          error.status = response.status;
          if (handleAuth && response.status === 401 && session && session.auth_required) {
            session.authenticated = false;
            showLogin("Session expired. Sign in again to continue.");
          }
          throw error;
        }
        return data;
      });
    });
  }

  function api(path, options) {
    return request(path, options, true);
  }

  function fetchSession() {
    return request("/api/session", {}, false);
  }

  function showLogin(message) {
    stopStream();
    $("boot").hidden = true;
    $("app").hidden = true;
    $("login").hidden = false;
    var err = $("loginError");
    if (message) {
      err.textContent = message;
      err.hidden = false;
    } else {
      err.hidden = true;
    }
    var pwd = $("loginPassword");
    pwd.value = "";
    setTimeout(function () { try { pwd.focus(); } catch (e) {} }, 30);
  }

  function showApp() {
    $("boot").hidden = true;
    $("login").hidden = true;
    $("app").hidden = false;
    hydrateIcons($("app"));
  }

  function doLogin(password) {
    var button = $("loginSubmit");
    var err = $("loginError");
    err.hidden = true;
    button.disabled = true;
    button.textContent = "Signing in...";
    request("/api/session", { method: "POST", body: { password: password } }, false).then(function () {
      return fetchSession().then(function (status) {
        session = status;
        showApp();
        return loadInitialState();
      });
    }).catch(function (error) {
      err.textContent = error.message || "Could not reach the station";
      err.hidden = false;
    }).then(function () {
      button.disabled = false;
      button.textContent = "Sign in";
    });
  }

  function logout() {
    api("/api/session", { method: "DELETE" }).catch(function () {}).then(function () {
      return fetchSession().then(function (status) {
        session = status;
        if (status.auth_required && !status.authenticated) showLogin("Signed out.");
        else {
          toast("Signed out", "ok");
          refreshState({ preserveFocus: true });
        }
      });
    });
  }

  function loadInitialState() {
    return api("/api/state").then(function (data) {
      applyState(data);
      lastEventSeq = data.event_seq || 0;
      onRoute();
      connectStream();
      return data;
    });
  }

  function applyState(data) {
    state = data;
    updateChrome();
  }

  function refreshState(options) {
    options = options || {};
    if (!state) return Promise.resolve();
    return api("/api/state").then(function (data) {
      var changed = JSON.stringify(data) !== JSON.stringify(state);
      applyState(data);
      if (!changed && !options.force) return data;
      if (!$("appDialog").open) {
        renderRoute({ preserveFocus: options.preserveFocus });
        if (ui.view === "rooms" && ui.roomId && Number(ui.roomId) !== 2 &&
            ui.loadedRoomId === ui.roomId && !$("appDialog").open) {
          loadRoomMessages(ui.roomId, true);
        }
      }
      return data;
    }).catch(function () {});
  }

  function scheduleRefresh(delay) {
    if (refreshTimer) return;
    refreshTimer = setTimeout(function () {
      refreshTimer = null;
      refreshState({ preserveFocus: true });
    }, delay || 320);
  }

  // -- live stream ------------------------------------------------------------

  function stopStream() {
    streamGeneration++;
    if (streamAbort) {
      try { streamAbort.abort(); } catch (e) {}
      streamAbort = null;
    }
    if (streamRetry) { clearTimeout(streamRetry); streamRetry = null; }
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
    if (refreshTimer) { clearTimeout(refreshTimer); refreshTimer = null; }
  }

  function startPolling() {
    if (pollTimer) return;
    setConnection("polling", "Polling");
    pollTimer = setInterval(function () {
      if (!state || !session.authenticated) return;
      refreshState({ preserveFocus: true }).catch(function () {
        setConnection("offline", "Offline");
      });
    }, 3500);
  }

  function scheduleStreamRetry() {
    if (streamRetry) return;
    streamRetry = setTimeout(function () {
      streamRetry = null;
      if (state && session.authenticated && !$("app").hidden) connectStream();
    }, 3500);
  }

  function connectStream() {
    stopStream();
    if (!state || !session.authenticated || $("app").hidden) return;
    var generation = streamGeneration;
    setConnection("connecting", "Connecting");
    streamAbort = typeof AbortController !== "undefined" ? new AbortController() : null;
    var headers = { "Accept": "text/event-stream" };
    fetch("/api/events?since=" + encodeURIComponent(lastEventSeq), {
      method: "GET", headers: headers, credentials: "same-origin", signal: streamAbort ? streamAbort.signal : undefined
    }).then(function (response) {
      if (response.status === 401 && session.auth_required) {
        session.authenticated = false;
        showLogin("Session expired. Sign in again to continue.");
        return null;
      }
      if (!response.ok || !response.body) throw new Error("Live stream unavailable");
      setConnection("live", "Live");
      if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
      var reader = response.body.getReader();
      var decoder = typeof TextDecoder !== "undefined" ? new TextDecoder() : null;
      var buffer = "";
      function pump() {
        return reader.read().then(function (result) {
          if (generation !== streamGeneration) return;
          if (result.done) throw new Error("Live stream closed");
          var chunk = result.value;
          buffer += decoder ? decoder.decode(chunk, { stream: true }) : String.fromCharCode.apply(null, chunk);
          var sep;
          while ((sep = buffer.indexOf("\n\n")) >= 0) {
            var frame = buffer.slice(0, sep);
            buffer = buffer.slice(sep + 2);
            handleSseFrame(frame);
          }
          return pump();
        });
      }
      return pump();
    }).catch(function (error) {
      if (generation !== streamGeneration) return;
      if (error && error.name === "AbortError") return;
      if (session.auth_required && !session.authenticated) return;
      startPolling();
      scheduleStreamRetry();
    });
  }

  function handleSseFrame(frame) {
    var lines = frame.replace(/\r/g, "").split("\n");
    var dataLines = [];
    var id = null;
    for (var i = 0; i < lines.length; i++) {
      var line = lines[i];
      if (!line || line.charAt(0) === ":") continue;
      if (line.indexOf("id:") === 0) id = line.slice(3).trim();
      else if (line.indexOf("data:") === 0) dataLines.push(line.slice(5).trim());
    }
    if (id !== null && id !== "") {
      var n = parseInt(id, 10);
      if (!isNaN(n) && n > lastEventSeq) lastEventSeq = n;
    }
    if (dataLines.length) {
      try { JSON.parse(dataLines.join("\n")); } catch (e) {}
    }
    scheduleRefresh(260);
  }

  // -- chrome -----------------------------------------------------------------

  function setConnection(kind, label) {
    var pill = $("connectionPill");
    if (pill) {
      pill.setAttribute("data-state", kind);
      $("connectionLabel").textContent = label;
    }
    var dot = $("sideConnDot");
    if (dot) {
      dot.parentElement.setAttribute("data-state", kind);
      $("sideConnLabel").textContent = label === "Live" ? "Live updates" : label;
    }
  }

  function updateChrome() {
    if (!state) return;
    $("navRoomCount").textContent = String(state.rooms.length);
    $("navAccountCount").textContent = String(state.users.length);
    var sessionBadge = $("navSessionCount");
    sessionBadge.textContent = String(state.sessions.length);
    sessionBadge.hidden = !state.sessions.length;
    $("sideStationLabel").textContent = state.node.name + " / port " + state.app.port;
    $("openChip").hidden = !state.open_access;
    var policyChip = $("policyChip");
    var verify = !!state.policy.require_verify;
    policyChip.classList.toggle("open", !verify);
    policyChip.setAttribute("title", verify ? "New accounts require validation before full access" : "Open BBS: new accounts can participate without validation");
    $("policyChipLabel").textContent = verify ? "Verification on" : "Verification off";
    $("logoutMenu").hidden = !session.auth_required;
    updateThemeButtons();
  }

  function updateThemeButtons() {
    var pref = document.documentElement.getAttribute("data-theme-pref") || "system";
    var buttons = document.querySelectorAll("[data-theme-choice]");
    for (var i = 0; i < buttons.length; i++) {
      buttons[i].classList.toggle("active", buttons[i].getAttribute("data-theme-choice") === pref);
    }
  }

  function applyTheme(pref) {
    if (pref !== "light" && pref !== "dark" && pref !== "system") pref = "system";
    var dark = pref === "dark" || (pref === "system" && window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
    document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
    document.documentElement.setAttribute("data-theme-pref", pref);
    try { localStorage.setItem(THEME_KEY, pref); } catch (e) {}
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", dark ? "#0d1210" : "#f3f1eb");
    updateThemeButtons();
  }

  function toast(message, kind) {
    var node = document.createElement("div");
    node.className = "toast " + (kind || "");
    node.innerHTML = icon(kind === "error" ? "alert" : kind === "ok" ? "check" : "info") + "<span>" + esc(message) + "</span>";
    $("toasts").appendChild(node);
    setTimeout(function () {
      node.style.opacity = "0";
      node.style.transition = "opacity 0.2s ease";
      setTimeout(function () { if (node.parentNode) node.parentNode.removeChild(node); }, 220);
    }, 3600);
  }

  // -- routing ----------------------------------------------------------------

  function currentRoute() {
    var hash = location.hash || "#/overview";
    if (hash.charAt(0) !== "#") hash = "#" + hash;
    var parts = hash.slice(2).split("/").filter(function (p) { return p.length; });
    if (!parts.length || parts[0] === "overview") return { hash: "#/overview", view: "overview" };
    if (parts[0] === "rooms") {
      var rid = parts.length >= 2 ? parseInt(parts[1], 10) : null;
      if (isNaN(rid)) rid = null;
      return { hash: rid ? "#/rooms/" + rid : "#/rooms", view: "rooms", roomId: rid };
    }
    if (parts[0] === "accounts") return { hash: "#/accounts", view: "accounts" };
    if (parts[0] === "activity") return { hash: "#/activity", view: "activity" };
    if (parts[0] === "settings") return { hash: "#/settings", view: "settings" };
    return { hash: "#/overview", view: "overview" };
  }

  function navigate(hash) {
    if (location.hash === hash) onRoute();
    else location.hash = hash;
  }

  function ensureSelectedRoom(route) {
    var previous = ui.roomId;
    if (route.roomId && roomById(route.roomId)) ui.roomId = Number(route.roomId);
    if (!ui.roomId || !roomById(ui.roomId)) {
      ui.roomId = state.rooms.length ? Number(state.rooms[0].id) : null;
    }
    if (Number(previous) !== Number(ui.roomId)) {
      ui.messageQuery = "";
      ui.roomMessages = null;
      ui.roomError = "";
      if (ui.loadedRoomId !== ui.roomId) ui.loadedRoomId = null;
    }
  }

  function onRoute() {
    var route = currentRoute();
    ui.view = route.view;
    ui.currentHash = route.hash;
    renderRoute();
  }

  function renderRoute(options) {
    options = options || {};
    var route = currentRoute();
    if (route.view === "rooms") ensureSelectedRoom(route);
    ui.view = route.view;
    ui.currentHash = route.hash;
    setActiveNav(route);
    var preserveId = null;
    var preserveStart = null;
    var preserveEnd = null;
    var focused = document.activeElement;
    if (options.preserveFocus && focused && focused.id) {
      preserveId = focused.id;
      try {
        preserveStart = focused.selectionStart;
        preserveEnd = focused.selectionEnd;
      } catch (e) {}
    }
    if (route.view === "overview") renderOverviewView();
    else if (route.view === "rooms") renderRoomsView();
    else if (route.view === "accounts") renderAccountsView();
    else if (route.view === "activity") renderActivityView();
    else renderSettingsView();
    hydrateIcons($("view"));
    if (preserveId) {
      var restored = $(preserveId);
      if (restored && restored.focus) {
        restored.focus();
        if (preserveStart !== null) {
          try { restored.setSelectionRange(preserveStart, preserveEnd); } catch (e) {}
        }
      }
    }
    if (route.view === "rooms") {
      if (ui.roomId && Number(ui.roomId) !== 2) {
        if (ui.loadedRoomId !== ui.roomId && !ui.roomLoading) {
          loadRoomMessages(ui.roomId, false);
        } else {
          applyMessageFilter();
        }
      }
    }
  }

  function setActiveNav(route) {
    var active = route.view;
    var items = document.querySelectorAll("[data-nav]");
    for (var i = 0; i < items.length; i++) {
      items[i].classList.toggle("active", items[i].getAttribute("data-nav") === active);
    }
    var names = { overview: "Overview", rooms: "Rooms", accounts: "Accounts", activity: "Activity", settings: "Settings" };
    var crumb = names[active] || "Overview";
    $("topbarCrumb").textContent = crumb;
    document.title = crumb === "Overview" ? "mcmpy BBS" : crumb + " | mcmpy BBS";
  }

  function loadRoomMessages(roomId, quiet) {
    roomId = Number(roomId);
    if (!roomId || roomId === 2) return;
    var requestId = ++ui.roomRequest;
    ui.roomLoading = true;
    ui.roomError = "";
    if (!quiet) {
      ui.loadedRoomId = null;
      ui.roomMessages = null;
      if (ui.view === "rooms" && Number(ui.roomId) === roomId && !$("appDialog").open) {
        renderRoomsView();
        hydrateIcons($("view"));
      }
    }
    api("/api/rooms/" + roomId + "/messages").then(function (data) {
      if (requestId !== ui.roomRequest || Number(ui.roomId) !== roomId) return;
      ui.roomLoading = false;
      ui.loadedRoomId = roomId;
      ui.roomMessages = data.messages || [];
      ui.roomError = "";
      if (ui.view === "rooms" && !$("appDialog").open) {
        renderRoomsView();
        hydrateIcons($("view"));
        applyMessageFilter();
      }
    }).catch(function (error) {
      if (requestId !== ui.roomRequest || Number(ui.roomId) !== roomId) return;
      ui.roomLoading = false;
      ui.loadedRoomId = roomId;
      ui.roomMessages = null;
      ui.roomError = error.message || "Could not load messages";
      if (ui.view === "rooms" && !$("appDialog").open) {
        renderRoomsView();
        hydrateIcons($("view"));
      }
    });
  }

  // -- shared fragments -------------------------------------------------------

  function sessionRow(sessionItem) {
    var name = sessionItem.anonymous ? "Anonymous" : sessionItem.user;
    var sub = sessionItem.anonymous ? "Not signed in" : sessionItem.display || sessionItem.level_name;
    return '<div class="session-row">' +
      '<span class="avatar' + avatarClass(name) + '">' + esc(initialFor(name)) + '</span>' +
      '<div class="session-main"><div class="session-user"><span>' + esc(name) + '</span>' +
      (sessionItem.anonymous ? '<span class="badge">Guest</span>' : levelBadge(sessionItem.level, sessionItem.level_name)) +
      '</div><div class="session-meta"><span>Room: ' + esc(sessionItem.room) + '</span><span>' + esc(sessionItem.state) + '</span>' +
      '<span>Active ' + esc(formatIdle(sessionItem.idle_ms)) + '</span></div>' +
      (sessionItem.queued ? '<div class="session-queue">' + sessionItem.queued + ' reply chunk' + (sessionItem.queued === 1 ? "" : "s") + ' queued</div>' : '') +
      '</div></div>';
  }

  function sessionsHtml(sessions, limit) {
    if (!sessions.length) {
      return '<div class="empty-compact">No active radio sessions. A session appears when the BBS node receives a direct message.</div>';
    }
    var list = limit ? sessions.slice(0, limit) : sessions;
    var html = '<div class="session-list">';
    list.forEach(function (item) { html += sessionRow(item); });
    html += '</div>';
    return html;
  }

  function feedRow(entry) {
    return '<div class="feed-row" data-activity-row data-kind="' + attr(entry.kind) + '" data-search="' + attr(String(entry.text || "").toLowerCase()) + '">' +
      '<span class="feed-icon kind-' + attr(entry.kind) + '">' + esc(kindLabel(entry.kind)) + '</span>' +
      '<div class="feed-main"><div class="feed-text">' + esc(entry.text) + '</div>' +
      '<div class="feed-meta"><span>' + esc(formatWhen(entry.time)) + '</span><span>' + esc(formatAgo(entry.time)) + '</span></div></div>' +
      '<span class="feed-time">#' + esc(entry.seq) + '</span></div>';
  }

  function activityFeedHtml(entries, limit) {
    if (!entries.length) {
      return '<div class="empty-compact">No operator activity yet. Logins, posts, room changes and moderation appear here and clear on reboot.</div>';
    }
    var list = limit ? entries.slice(-limit).reverse() : entries.slice().reverse();
    var html = '<div class="feed-list">';
    list.forEach(function (entry) { html += feedRow(entry); });
    html += '</div>';
    return html;
  }

  // -- overview view ----------------------------------------------------------

  function renderOverviewView() {
    var stats = state.stats;
    var verify = !!state.policy.require_verify;
    var guest = state.policy.guest_room || "";
    var html = '<div class="page-head"><div><span class="eyebrow">Operator console</span><h1>Bulletin board</h1>' +
      '<p class="sub">Manage the MeshCore direct-message BBS from the device. Radio users still read, post and send Mail with the same DM commands.</p></div>' +
      '<div class="page-actions"><button type="button" class="btn secondary" data-action="send-advert">' + icon("broadcast") + 'Send chat advert</button>' +
      '<button type="button" class="btn primary" data-action="open-settings">' + icon("sliders") + 'Policy and settings</button></div></div>';

    if (state.open_access) {
      html += '<div class="banner warn">' + icon("alert") + '<div class="banner-body"><strong>Open access is active.</strong>' +
        '<span>Anyone who can reach port ' + state.app.port + ' on this network can manage accounts, rooms and messages. Set the shared password in manager mode.</span></div></div>';
    }
    if (!verify) {
      html += '<div class="banner info">' + icon("info") + '<div class="banner-body"><strong>BBS verification is off.</strong>' +
        '<span>Newly registered accounts are treated as Users until verification is turned back on in Settings.</span></div></div>';
    }
    if (guest) {
      html += '<div class="banner info">' + icon("info") + '<div class="banner-body"><span>Unvalidated accounts are confined to the guest room <strong>' + esc(guest) + '</strong>.</span></div></div>';
    }

    html += '<div class="stats-band">' +
      statCard("Accounts", stats.users, stats.active + " active / " + stats.pending + " pending") +
      statCard("Rooms", stats.rooms, "Lobby, Mail, Aides, Sysop and custom") +
      statCard("Public posts", stats.public_messages, "Mail count: " + stats.mail_messages + " (contents hidden)") +
      statCard("Online sessions", stats.sessions, stats.online_accounts + " signed in / " + stats.anonymous_sessions + " anonymous") +
      '</div>';

    html += '<div class="overview-grid"><div class="stack">';
    html += '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">Active radio sessions</h2>' +
      '<p class="panel-sub">Live DM sessions in RAM. Sessions and drafts clear when the BBS restarts.</p></div>' +
      '<span class="badge">' + stats.sessions + ' active</span></div>' + sessionsHtml(state.sessions, 5) + '</section>';

    html += '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">Recent activity</h2>' +
      '<p class="panel-sub">Operator audit feed. It never records passwords, drafts, raw commands or Mail contents.</p></div>' +
      '<button type="button" class="btn small secondary" data-nav-link data-action="open-activity">View all</button></div>' +
      activityFeedHtml(state.activity, 6) + '</section>';
    html += '</div><div class="stack">';

    html += '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">BBS policy</h2>' +
      '<p class="panel-sub">How new accounts and unvalidated guests are handled.</p></div>' +
      '<span class="badge ' + (verify ? "ok" : "warn") + '">' + (verify ? "Verification on" : "Open BBS") + '</span></div>' +
      '<div class="panel-body"><dl class="info-list">' +
      '<div class="info-row"><dt class="info-label">Registration</dt><dd>' + (verify ? "New accounts start Unvalidated until an Aide or Sysop validates them." : "New accounts are treated as Users without validation.") + '</dd></div>' +
      '<div class="info-row"><dt class="info-label">Guest room</dt><dd>' + (guest ? esc(guest) : "Disabled. Unvalidated accounts cannot read rooms until validated.") + '</dd></div>' +
      '<div class="info-row"><dt class="info-label">First account</dt><dd>The first registered account becomes a Sysop automatically.</dd></div>' +
      '<div class="info-row"><dt class="info-label">Mail privacy</dt><dd>Mail is private between BBS accounts. This console shows only the aggregate Mail count.</dd></div>' +
      '</dl><div class="policy-actions"><a class="btn small secondary" href="#/settings" data-nav-link>' + icon("sliders") + 'Edit policy</a>' +
      '<a class="btn small secondary" href="#/accounts" data-nav-link>' + icon("users") + 'Manage accounts</a></div></div></section>';

    html += '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">BBS node identity</h2>' +
      '<p class="panel-sub">Share this public key so MeshCore users can add the BBS as a contact.</p></div>' + icon("broadcast") + '</div>' +
      '<div class="panel-body"><dl class="info-list">' +
      '<div class="info-row"><dt class="info-label">Node name</dt><dd>' + esc(state.node.name) + '</dd></div>' +
      '<div class="info-row"><dt class="info-label">Public key</dt><dd><div class="pubkey-row"><code>' + esc(state.node.pubkey) + '</code>' +
      '<button type="button" class="btn small secondary" data-action="copy-pubkey" title="Copy public key">' + icon("copy") + '</button></div></dd></div>' +
      '<div class="info-row"><dt class="info-label">Contacts</dt><dd>' + state.node.contacts + ' of ' + state.node.max_contacts + ' slots</dd></div>' +
      '<div class="info-row"><dt class="info-label">Adverts</dt><dd>No automatic adverts. Chat adverts from senders are auto-added; use the manual button or DM commands only.</dd></div>' +
      '</dl></div></section>';

    html += '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">Storage limits</h2>' +
      '<p class="panel-sub">Bounded on-device storage. Oldest messages are evicted first when a room is full.</p></div></div>' +
      '<div class="panel-body"><div class="overview-facts">' +
      '<div class="fact-box"><span>Accounts</span><strong>' + stats.users + ' / ' + state.limits.max_users + '</strong><small>max 8 blocks per account</small></div>' +
      '<div class="fact-box"><span>Rooms</span><strong>' + stats.rooms + ' / ' + state.limits.max_rooms + '</strong><small>5 built-in rooms included</small></div>' +
      '<div class="fact-box"><span>Public room cap</span><strong>' + state.limits.max_room_messages + '</strong><small>messages per room</small></div>' +
      '<div class="fact-box"><span>Mail cap</span><strong>' + state.limits.max_mail_messages + '</strong><small>shared across accounts</small></div>' +
      '</div></div></section>';

    html += '</div></div>';
    $("view").innerHTML = html;
  }

  // -- rooms view -------------------------------------------------------------

  function roomListHtml() {
    var html = '<div class="room-list">';
    state.rooms.forEach(function (room) {
      var active = Number(room.id) === Number(ui.roomId);
      var glyph = room.is_mail ? icon("lock") : (room.builtin ? String(room.id) : "#");
      var meta = room.level_name + (room.read_only ? " / read-only" : "") + " / " + room.read_order;
      html += '<a class="room-item' + (active ? " active" : "") + (room.is_mail ? " mail" : "") + '" href="#/rooms/' + room.id + '" data-nav-link>' +
        '<span class="room-glyph">' + glyph + '</span>' +
        '<span class="room-item-main"><span class="room-item-name">' + esc(room.name) + '</span>' +
        '<span class="room-item-meta">' + esc(meta) + '</span></span>' +
        '<span class="room-item-count">' + room.message_count + '</span></a>';
    });
    html += '</div>';
    return html;
  }

  function renderRoomsView() {
    var canCreate = state.rooms.length < state.limits.max_rooms;
    var selected = roomById(ui.roomId);
    var html = '<div class="page-head"><div><span class="eyebrow">Rooms and messages</span><h1>Rooms</h1>' +
      '<p class="sub">Edit rooms and moderate public messages. Mail is private between BBS accounts, so only its count and room settings are shown here.</p></div>' +
      '<div class="page-actions"><button type="button" class="btn primary" data-action="new-room"' + (canCreate ? "" : " disabled") + '>' + icon("plus") + 'New room</button></div></div>';

    html += '<div class="room-layout"><div class="room-side">' +
      '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">Rooms</h2>' +
      '<p class="panel-sub">' + state.rooms.length + ' of ' + state.limits.max_rooms + ' used</p></div></div>' +
      roomListHtml() + '</section>' +
      '<div class="mail-note">' + icon("lock") + '<div>Private Mail contents are never sent to this browser or API. Radio users read and manage Mail over DMs; the console sees only the total count.</div></div>' +
      '</div><div class="stack">';

    if (!selected) {
      html += '<div class="empty-state"><div class="empty-icon">' + icon("room") + '</div><h3>No rooms</h3>' +
        '<p>The BBS always has built-in rooms. Reload if this view is empty.</p></div>';
    } else if (selected.is_mail) {
      html += '<section class="panel"><div class="room-head"><div><span class="eyebrow">Built-in room / ID ' + selected.id + '</span>' +
        '<h2>' + esc(selected.name) + '</h2><div class="room-desc">' + esc(selected.description || "No description") + '</div>' +
        '<div class="room-badges"><span class="badge info">' + icon("lock") + 'Private Mail</span>' +
        '<span class="badge">' + esc(selected.level_name) + ' and up</span>' +
        '<span class="badge">' + selected.message_count + ' of ' + selected.message_limit + ' messages</span></div></div>' +
        '<div class="room-actions"><button type="button" class="btn secondary small" data-action="edit-room">' + icon("edit") + 'Edit settings</button></div></div>' +
        '<div class="mail-notice"><div class="mail-lock">' + icon("lock") + '</div>' +
        '<h3>Mail contents are hidden here</h3>' +
        '<p>Mail is private between its sender and recipient. The web console exposes only the shared Mail count and room settings. Message listing, reading and deletion are disabled for Mail; use MeshCore DMs for Mail participation.</p>' +
        '<div class="room-badges"><a class="btn small secondary" href="#/settings" data-nav-link>' + icon("sliders") + 'Review BBS policy</a></div></div></section>';
    } else {
      html += '<section class="panel"><div class="room-head"><div><span class="eyebrow">' + (selected.builtin ? "Built-in room" : "Custom room") + ' / ID ' + selected.id + '</span>' +
        '<h2>' + esc(selected.name) + '</h2><div class="room-desc">' + esc(selected.description || "No description") + '</div>' +
        '<div class="room-badges"><span class="badge ' + (selected.read_only ? "warn" : "") + '">' + (selected.read_only ? "Read-only" : "Writable") + '</span>' +
        '<span class="badge">' + esc(selected.level_name) + ' and up</span>' +
        '<span class="badge">' + (selected.read_order === "newest" ? "Newest first" : "Oldest first") + '</span></div></div>' +
        '<div class="room-actions"><button type="button" class="btn secondary small" data-action="edit-room">' + icon("edit") + 'Edit room</button>' +
        (selected.builtin ? "" : '<button type="button" class="btn danger small" data-action="delete-room">' + icon("trash") + 'Delete</button>') +
        '</div></div>';
      html += '<div class="message-toolbar"><input id="roomMessageSearch" class="input" type="search" placeholder="Filter messages in this room" value="' + attr(ui.messageQuery) + '" autocomplete="off">' +
        '<span class="toolbar-note" id="messageCountLabel">' + selected.message_count + ' message' + (selected.message_count === 1 ? "" : "s") + '</span></div>';
      if (ui.roomLoading && ui.loadedRoomId !== selected.id) {
        html += '<div class="loading-row">' + icon("refresh") + 'Loading messages...</div>';
      } else if (ui.roomError) {
        html += '<div class="message-empty">' + esc(ui.roomError) + '</div>';
      } else if (!ui.roomMessages || !ui.roomMessages.length) {
        html += '<div class="message-empty">No messages in this room. New posts appear here and the oldest message is evicted when the room reaches ' + selected.message_limit + '.</div>';
      } else {
        html += '<div class="message-list" id="messageList">';
        ui.roomMessages.slice().sort(function (a, b) { return Number(b.id) - Number(a.id); }).forEach(function (msg) {
          var search = (msg.sender + " " + msg.body + " #" + msg.id).toLowerCase();
          html += '<article class="message-card" data-message-card data-search="' + attr(search) + '">' +
            '<div class="message-card-head"><span class="avatar' + avatarClass(msg.sender) + '">' + esc(initialFor(msg.sender)) + '</span>' +
            '<div><div class="message-sender">' + esc(msg.sender) + '</div>' +
            '<div class="message-meta">#' + esc(msg.id) + ' / ' + esc(formatWhen(msg.time)) + '</div></div>' +
            '<button type="button" class="btn small danger message-delete" data-action="delete-message" data-room-id="' + selected.id + '" data-msg-id="' + msg.id + '" title="Delete message #' + msg.id + '">' + icon("trash") + 'Delete</button></div>' +
            '<div class="message-body">' + esc(msg.body) + '</div></article>';
        });
        html += '</div>';
      }
      html += '</section>';
    }
    html += '</div></div>';
    $("view").innerHTML = html;
    if (selected && !selected.is_mail) applyMessageFilter();
  }

  function applyMessageFilter() {
    var list = $("messageList");
    if (!list) return;
    var query = String(ui.messageQuery || "").trim().toLowerCase();
    var cards = list.querySelectorAll("[data-message-card]");
    var shown = 0;
    for (var i = 0; i < cards.length; i++) {
      var match = !query || String(cards[i].getAttribute("data-search") || "").indexOf(query) >= 0;
      cards[i].hidden = !match;
      if (match) shown++;
    }
    var label = $("messageCountLabel");
    if (label) {
      var total = cards.length;
      label.textContent = query ? shown + " of " + total + " messages" : total + " message" + (total === 1 ? "" : "s");
    }
    var existing = $("messageFilterEmpty");
    if (existing) existing.parentNode.removeChild(existing);
    if (cards.length && !shown) {
      var empty = document.createElement("div");
      empty.id = "messageFilterEmpty";
      empty.className = "message-empty";
      empty.textContent = "No messages match this filter.";
      list.parentNode.appendChild(empty);
    }
  }

  function openRoomDialog(room) {
    var editing = !!room;
    var dlg = $("appDialog");
    dlg.className = "dialog";
    var isBuiltin = editing && room.builtin;
    var isMail = editing && room.is_mail;
    var nameVal = editing ? room.name : "";
    var descVal = editing ? (room.description || "") : "";
    var readOnly = editing ? !!room.read_only : false;
    var minLevel = editing ? Number(room.min_level) : 10;
    var order = editing ? room.read_order : "oldest";
    var html = '<form class="dialog-form" id="roomForm" novalidate>' +
      '<div class="dialog-head"><div><h2 class="dialog-title">' + (editing ? "Edit room" : "New room") + '</h2>' +
      '<p class="dialog-sub">' + (editing ? esc(room.name) : "Custom rooms are available on the BBS and over DMs.") + '</p></div></div>' +
      '<div class="dialog-body">' +
      '<div class="field"><label for="roomName">Room name</label><input id="roomName" class="input" maxlength="' + state.limits.max_room_name + '" value="' + attr(nameVal) + '"' + (isBuiltin ? " disabled" : "") + ' required autocomplete="off">' +
      (isBuiltin ? '<span class="field-help">Built-in room names are fixed.</span>' : '<span class="field-help">Up to ' + state.limits.max_room_name + ' characters. Names are unique.</span>') + '</div>' +
      '<div class="field"><label for="roomDescription">Description</label><input id="roomDescription" class="input" maxlength="' + state.limits.max_room_desc + '" value="' + attr(descVal) + '" autocomplete="off">' +
      '<span class="field-help">Optional. Up to ' + state.limits.max_room_desc + ' characters.</span></div>' +
      '<div class="field"><label for="roomLevel">Minimum access level</label><select id="roomLevel" class="input"' + (isBuiltin ? " disabled" : "") + '>' +
      '<option value="0"' + (minLevel === 0 ? " selected" : "") + '>Unvalidated (guest)</option>' +
      '<option value="10"' + (minLevel === 10 ? " selected" : "") + '>User</option>' +
      '<option value="50"' + (minLevel === 50 ? " selected" : "") + '>Aide</option>' +
      '<option value="100"' + (minLevel === 100 ? " selected" : "") + '>Sysop</option></select>' +
      (isBuiltin ? '<span class="field-help">Built-in room minimum levels are fixed.</span>' : "") + '</div>' +
      (isMail ? '<div class="field"><label>Read order</label><span class="field-help">Mail always pages oldest first and has no read order setting.</span></div>' :
        '<div class="field"><label for="roomOrder">Read order</label><select id="roomOrder" class="input">' +
        '<option value="oldest"' + (order === "oldest" ? " selected" : "") + '>Oldest first</option>' +
        '<option value="newest"' + (order === "newest" ? " selected" : "") + '>Newest first</option></select>' +
        '<span class="field-help">Controls how N and reading mode page new messages for DM users.</span></div>') +
      '<label class="switch-label" style="padding-bottom:0;border-bottom:0"><div><strong>Read-only room</strong>' +
      '<span>Only Aides and Sysops can post or Mail in read-only rooms.</span></div>' +
      '<span class="switch"><input type="checkbox" id="roomReadOnly"' + (readOnly ? " checked" : "") + '><span class="track"></span></span></label>' +
      '<p class="form-error" id="roomError" hidden></p></div>' +
      '<div class="dialog-foot"><button type="button" class="btn secondary" data-dialog-cancel>Cancel</button>' +
      '<button type="submit" class="btn primary">' + (editing ? "Save room" : "Create room") + '</button></div></form>';
    dlg.innerHTML = html;
    hydrateIcons(dlg);
    var form = dlg.querySelector("form");
    var error = dlg.querySelector("#roomError");
    dlg.querySelector("[data-dialog-cancel]").addEventListener("click", function () { dlg.close(); });
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      error.hidden = true;
      var payload = {
        description: dlg.querySelector("#roomDescription").value.trim(),
        read_only: !!dlg.querySelector("#roomReadOnly").checked
      };
      if (!isBuiltin) {
        payload.name = dlg.querySelector("#roomName").value.trim();
        payload.min_level = parseInt(dlg.querySelector("#roomLevel").value, 10);
      }
      if (!isMail) payload.read_order = dlg.querySelector("#roomOrder").value;
      var req = editing
        ? api("/api/rooms/" + room.id, { method: "PUT", body: payload })
        : api("/api/rooms", { method: "POST", body: payload });
      req.then(function (data) {
        applyState(data.state);
        dlg.close();
        if (editing) {
          renderRoute();
          toast("Room updated", "ok");
        } else {
          ui.roomId = Number(data.room.id);
          ui.loadedRoomId = null;
          ui.roomMessages = null;
          toast("Room created", "ok");
          navigate("#/rooms/" + data.room.id);
        }
      }).catch(function (err) {
        error.textContent = err.message || "Could not save room";
        error.hidden = false;
      });
    });
    dlg.showModal();
    setTimeout(function () {
      try {
        var focusNode = isBuiltin ? dlg.querySelector("#roomDescription") : dlg.querySelector("#roomName");
        if (focusNode) focusNode.focus();
      } catch (e) {}
    }, 30);
  }

  function deleteRoom() {
    var room = roomById(ui.roomId);
    if (!room || room.builtin) return;
    confirmDialog({
      title: "Delete room " + room.name + "?",
      body: "Its " + room.message_count + " message(s) and every account read pointer for it will be removed. Open DM sessions in this room move back to Lobby.",
      confirmLabel: "Delete room",
      danger: true
    }).then(function (ok) {
      if (!ok) return;
      return api("/api/rooms/" + room.id, { method: "DELETE" }).then(function (data) {
        applyState(data.state);
        ui.roomId = null;
        ui.loadedRoomId = null;
        ui.roomMessages = null;
        toast("Room deleted");
        location.hash = "#/rooms";
        if (location.hash === "#/rooms") renderRoute();
      }).catch(function (error) {
        toast(error.message || "Could not delete room", "error");
      });
    });
  }

  function deleteMessage(roomId, msgId) {
    confirmDialog({
      title: "Delete message #" + msgId + "?",
      body: "The message is removed from the room immediately. This cannot be undone.",
      confirmLabel: "Delete message",
      danger: true
    }).then(function (ok) {
      if (!ok) return;
      return api("/api/rooms/" + roomId + "/messages/" + msgId, { method: "DELETE" }).then(function (data) {
        applyState(data.state);
        toast("Message deleted");
        if (Number(ui.roomId) === Number(roomId)) loadRoomMessages(roomId, true);
      }).catch(function (error) {
        toast(error.message || "Could not delete message", "error");
      });
    });
  }

  // -- accounts view ----------------------------------------------------------

  function renderAccountsView() {
    var stats = state.stats;
    var html = '<div class="page-head"><div><span class="eyebrow">Members and moderation</span><h1>Accounts</h1>' +
      '<p class="sub">Validate pending accounts, change permission levels, suspend or ban abusers, reset passwords and delete accounts. The action rules match the in-app moderation commands.</p></div></div>';

    html += '<div class="stats-band">' +
      statCard("Total accounts", stats.users, stats.users + " of " + state.limits.max_users + " slots") +
      statCard("Active", stats.active, stats.pending + " pending validation") +
      statCard("Suspended", stats.suspended, "1 to 5 day timeouts") +
      statCard("Banned", stats.banned, "Reactivate from account details") +
      '</div>';

    html += '<div class="banner info">' + icon("info") + '<div class="banner-body"><span><strong>Password resets return a one-time temporary password.</strong> It is shown once in this browser and must be changed at the account\'s next DM login.</span></div></div>';

    html += '<div class="toolbar">' +
      '<input id="accountSearch" class="input search-input" type="search" placeholder="Search username or display name" value="' + attr(ui.accountFilter.q) + '" autocomplete="off">' +
      '<select id="accountStatusFilter" class="input compact-select" aria-label="Filter by status">' +
      '<option value="all"' + (ui.accountFilter.status === "all" ? " selected" : "") + '>All statuses</option>' +
      '<option value="active"' + (ui.accountFilter.status === "active" ? " selected" : "") + '>Active</option>' +
      '<option value="pending"' + (ui.accountFilter.status === "pending" ? " selected" : "") + '>Pending validation</option>' +
      '<option value="banned"' + (ui.accountFilter.status === "banned" ? " selected" : "") + '>Banned</option>' +
      '<option value="suspended"' + (ui.accountFilter.status === "suspended" ? " selected" : "") + '>Suspended</option></select>' +
      '<select id="accountLevelFilter" class="input compact-select" aria-label="Filter by level">' +
      '<option value="all"' + (ui.accountFilter.level === "all" ? " selected" : "") + '>All levels</option>' +
      '<option value="unvalidated"' + (ui.accountFilter.level === "unvalidated" ? " selected" : "") + '>Unvalidated</option>' +
      '<option value="user"' + (ui.accountFilter.level === "user" ? " selected" : "") + '>User</option>' +
      '<option value="aide"' + (ui.accountFilter.level === "aide" ? " selected" : "") + '>Aide</option>' +
      '<option value="sysop"' + (ui.accountFilter.level === "sysop" ? " selected" : "") + '>Sysop</option></select>' +
      '<span class="toolbar-note" id="accountShownCount"></span></div>';

    html += '<section class="panel"><div class="table-wrap"><table class="data-table"><thead><tr>' +
      '<th>Account</th><th>Level</th><th>Status</th><th>Last login</th><th>Sessions</th><th></th></tr></thead><tbody id="accountRows">';
    if (!state.users.length) {
      html += '<tr><td colspan="6"><div class="table-empty">No accounts yet. The first person to send REGISTER over a MeshCore DM becomes the Sysop.</div></td></tr>';
    } else {
      state.users.forEach(function (user) {
        var status = userStatusInfo(user);
        var search = (user.name + " " + (user.display || "")).toLowerCase();
        html += '<tr data-account-row data-name="' + attr(search) + '" data-status="' + attr(status.key) + '" data-level="' + attr(user.level_name) + '">' +
          '<td><div class="user-cell"><span class="avatar' + avatarClass(user.name) + '">' + esc(initialFor(user.name)) + '</span>' +
          '<div><div class="user-name">' + esc(user.name) + '</div>' +
          '<div class="user-sub">' + (user.display ? esc(user.display) : "ID " + user.id) + '</div></div></div></td>' +
          '<td>' + levelBadge(user.level, user.level_name) + '</td>' +
          '<td><span class="badge ' + status.cls + '">' + esc(status.label) + '</span>' +
          (user.must_change ? '<div class="user-sub">Password change required</div>' : "") + '</td>' +
          '<td><span title="' + attr(formatExact(user.last_login)) + '">' + esc(formatWhen(user.last_login)) + '</span></td>' +
          '<td>' + (user.online ? '<span class="badge info">' + user.online + ' online</span>' : '<span class="subtle">Offline</span>') + '</td>' +
          '<td><div class="row-actions"><button type="button" class="btn small secondary" data-action="manage-account" data-user-id="' + user.id + '">' + icon("edit") + 'Manage</button></div></td></tr>';
      });
    }
    html += '<tr id="accountFilterEmpty" hidden><td colspan="6"><div class="table-empty">No accounts match these filters.</div></td></tr>';
    html += '</tbody></table></div></section>';
    $("view").innerHTML = html;
    applyAccountFilters();
  }

  function applyAccountFilters() {
    var search = String(ui.accountFilter.q || "").trim().toLowerCase();
    var statusFilter = ui.accountFilter.status;
    var levelFilter = ui.accountFilter.level;
    var rows = document.querySelectorAll("[data-account-row]");
    var shown = 0;
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i];
      var name = row.getAttribute("data-name") || "";
      var status = row.getAttribute("data-status") || "";
      var level = row.getAttribute("data-level") || "";
      var match = (!search || name.indexOf(search) >= 0) &&
        (statusFilter === "all" || status === statusFilter) &&
        (levelFilter === "all" || level === levelFilter);
      row.hidden = !match;
      if (match) shown++;
    }
    var empty = $("accountFilterEmpty");
    if (empty) empty.hidden = !(rows.length > 0 && shown === 0);
    var count = $("accountShownCount");
    if (count) count.textContent = shown + " of " + state.users.length + " accounts";
  }

  function openAccountDialog(userId) {
    var user = userById(userId);
    if (!user) {
      toast("That account no longer exists", "error");
      refreshState();
      return;
    }
    var dlg = $("appDialog");
    dlg.className = "dialog wide";
    var status = userStatusInfo(user);
    var canEditLevel = user.status === "active" && user.level > 0;
    var levelField;
    if (canEditLevel) {
      levelField = '<select id="accountLevel" class="input">' +
        '<option value="10"' + (user.level === 10 ? " selected" : "") + '>User</option>' +
        '<option value="50"' + (user.level === 50 ? " selected" : "") + '>Aide</option>' +
        '<option value="100"' + (user.level === 100 ? " selected" : "") + '>Sysop</option></select>' +
        '<span class="field-help">Promoting to Sysop grants full administration. The last active Sysop cannot be demoted, banned, suspended or deleted.</span>';
    } else if (user.status === "active" && user.level === 0) {
      levelField = '<input id="accountLevel" class="input" value="Unvalidated" disabled><span class="field-help">Validate the account first to assign a permission level.</span>';
    } else {
      levelField = '<input id="accountLevel" class="input" value="' + attr(user.level_name) + '" disabled><span class="field-help">Reactivate the account before changing its level.</span>';
    }
    var html = '<div class="dialog-form">' +
      '<div class="dialog-head"><div><h2 class="dialog-title">' + esc(user.name) + '</h2>' +
      '<p class="dialog-sub">Account ID ' + user.id + ' / ' + esc(status.label) + '</p></div></div>' +
      '<div class="dialog-body">' +
      '<div class="account-summary">' +
      '<div><span>Level</span><strong>' + esc(user.level_name) + '</strong></div>' +
      '<div><span>Status</span><strong>' + esc(status.label) + '</strong></div>' +
      '<div><span>Joined</span><strong>' + esc(formatWhen(user.joined)) + '</strong></div>' +
      '<div><span>Last login</span><strong>' + esc(formatWhen(user.last_login)) + '</strong></div>' +
      '<div><span>Online sessions</span><strong>' + user.online + '</strong></div>' +
      '<div><span>Blocks</span><strong>' + (user.blocks.length ? esc(user.blocks.join(", ")) : "None") + '</strong></div>' +
      '</div>' +
      '<form id="accountForm" novalidate><div class="form-grid">' +
      '<div class="field"><label for="accountDisplay">Display name</label>' +
      '<input id="accountDisplay" class="input" maxlength="' + state.limits.max_display_name + '" value="' + attr(user.display || "") + '" placeholder="Optional display name" autocomplete="off">' +
      '<span class="field-help">Leave blank to clear. Used in place of the username in some views.</span></div>' +
      '<div class="field"><label for="accountLevel">Permission level</label>' + levelField + '</div>' +
      '</div><p class="form-error" id="accountError" hidden></p>' +
      '<div class="dialog-actions-row" style="margin-top:12px"><button type="submit" class="btn primary">' + icon("check") + 'Save profile</button>' +
      '<button type="button" class="btn secondary" id="accountCancel">Close</button></div></form>' +
      '<div class="dialog-section-title">Moderation</div>' +
      '<div class="dialog-actions-row">';
    if (user.status === "active" && user.level === 0) {
      html += '<button type="button" class="btn primary small" id="accountValidate">' + icon("check") + 'Validate account</button>';
    }
    if (user.status === "active") {
      html += '<button type="button" class="btn danger small" id="accountBan">' + icon("ban") + 'Ban account</button>';
    }
    if (user.status === "active") {
      html += '<select id="accountTimeoutDays" class="input" style="width:auto;min-height:28px;padding:3px 8px;font-size:12px" aria-label="Suspension days">' +
        '<option value="1">1 day</option><option value="2">2 days</option><option value="3">3 days</option><option value="4">4 days</option><option value="5">5 days</option></select>' +
        '<button type="button" class="btn danger small" id="accountTimeout">' + icon("pause") + 'Suspend</button>';
    }
    if (user.status === "banned" || user.status === "timeout") {
      html += '<button type="button" class="btn primary small" id="accountUnban">' + icon("undo") + 'Reactivate account</button>';
    }
    html += '<button type="button" class="btn secondary small" id="accountResetPassword">' + icon("key") + 'Reset password</button>' +
      '<button type="button" class="btn danger small" id="accountDelete">' + icon("trash") + 'Delete account</button>' +
      '</div>' +
      '<div class="mail-note">' + icon("info") + '<div>Banning, suspending and deleting end the account\'s live radio sessions and auto-login credentials. Password hashes and credential bindings are never shown in this console.</div></div>' +
      '</div>' +
      '<div class="dialog-foot"><span class="subtle" style="margin-right:auto;font-size:11.5px">Changes apply immediately to DM users.</span>' +
      '<button type="button" class="btn secondary" id="accountFootClose">Close</button></div></div>';
    dlg.innerHTML = html;
    hydrateIcons(dlg);
    function close() { if (dlg.open) dlg.close(); }
    function showError(error) {
      var node = dlg.querySelector("#accountError");
      if (node) { node.textContent = error.message || "Action failed"; node.hidden = false; }
    }
    function replaceWithState(data, message) {
      applyState(data.state);
      close();
      renderRoute();
      if (message) toast(message, "ok");
    }
    dlg.querySelector("#accountCancel").addEventListener("click", close);
    dlg.querySelector("#accountFootClose").addEventListener("click", close);
    dlg.querySelector("#accountForm").addEventListener("submit", function (event) {
      event.preventDefault();
      var errNode = dlg.querySelector("#accountError");
      errNode.hidden = true;
      var payload = {};
      var displayInput = dlg.querySelector("#accountDisplay");
      if (displayInput.value.trim() !== String(user.display || "")) {
        payload.display_name = displayInput.value.trim();
      }
      if (canEditLevel && dlg.querySelector("#accountLevel").value) {
        var newLevel = parseInt(dlg.querySelector("#accountLevel").value, 10);
        if (newLevel !== Number(user.level)) payload.level = newLevel;
      }
      if (!Object.keys(payload).length) {
        errNode.textContent = "No changes to save.";
        errNode.hidden = false;
        return;
      }
      api("/api/users/" + user.id, { method: "PUT", body: payload }).then(function (data) {
        replaceWithState(data, "Account updated");
      }).catch(showError);
    });
    var validateBtn = dlg.querySelector("#accountValidate");
    if (validateBtn) {
      validateBtn.addEventListener("click", function () {
        api("/api/users/" + user.id + "/validate", { method: "POST", body: {} }).then(function (data) {
          replaceWithState(data, data.message || "Account validated");
        }).catch(showError);
      });
    }
    var banBtn = dlg.querySelector("#accountBan");
    if (banBtn) {
      banBtn.addEventListener("click", function () {
        close();
        confirmDialog({
          title: "Ban " + user.name + "?",
          body: "The account keeps its stored data but cannot log in until a Sysop reactivates it. Live sessions end immediately.",
          confirmLabel: "Ban account",
          danger: true
        }).then(function (ok) {
          if (!ok) return;
          return api("/api/users/" + user.id + "/ban", { method: "POST", body: {} }).then(function (data) {
            applyState(data.state);
            renderRoute();
            toast(data.message || "Account banned", "ok");
          }).catch(function (error) { toast(error.message || "Could not ban account", "error"); });
        });
      });
    }
    var timeoutBtn = dlg.querySelector("#accountTimeout");
    if (timeoutBtn) {
      timeoutBtn.addEventListener("click", function () {
        var days = parseInt(dlg.querySelector("#accountTimeoutDays").value, 10);
        close();
        confirmDialog({
          title: "Suspend " + user.name + " for " + days + " day" + (days === 1 ? "" : "s") + "?",
          body: "The account reactivates automatically when the suspension ends. Live sessions end immediately.",
          confirmLabel: "Suspend account",
          danger: true
        }).then(function (ok) {
          if (!ok) return;
          return api("/api/users/" + user.id + "/timeout", { method: "POST", body: { days: days } }).then(function (data) {
            applyState(data.state);
            renderRoute();
            toast(data.message || "Account suspended", "ok");
          }).catch(function (error) { toast(error.message || "Could not suspend account", "error"); });
        });
      });
    }
    var unbanBtn = dlg.querySelector("#accountUnban");
    if (unbanBtn) {
      unbanBtn.addEventListener("click", function () {
        api("/api/users/" + user.id + "/unban", { method: "POST", body: {} }).then(function (data) {
          replaceWithState(data, data.message || "Account reactivated");
        }).catch(showError);
      });
    }
    var resetBtn = dlg.querySelector("#accountResetPassword");
    if (resetBtn) {
      resetBtn.addEventListener("click", function () {
        close();
        confirmDialog({
          title: "Reset password for " + user.name + "?",
          body: "A one-time temporary password is generated. The account must choose a new password at the next DM login.",
          confirmLabel: "Reset password"
        }).then(function (ok) {
          if (!ok) return;
          return api("/api/users/" + user.id + "/password-reset", { method: "POST", body: {} }).then(function (data) {
            applyState(data.state);
            renderRoute();
            showTempPassword(user.name, data.temp_password);
          }).catch(function (error) { toast(error.message || "Could not reset password", "error"); });
        });
      });
    }
    var deleteBtn = dlg.querySelector("#accountDelete");
    if (deleteBtn) {
      deleteBtn.addEventListener("click", function () {
        close();
        confirmDialog({
          title: "Delete " + user.name + "?",
          body: "The account and its access are removed and the username and slot can be reused. Messages already posted remain until deleted or evicted.",
          confirmLabel: "Delete account",
          danger: true
        }).then(function (ok) {
          if (!ok) return;
          return api("/api/users/" + user.id, { method: "DELETE" }).then(function (data) {
            applyState(data.state);
            renderRoute();
            toast("Account deleted", "ok");
          }).catch(function (error) { toast(error.message || "Could not delete account", "error"); });
        });
      });
    }
    dlg.showModal();
    setTimeout(function () { try { dlg.querySelector("#accountDisplay").focus(); } catch (e) {} }, 30);
  }

  function showTempPassword(name, temp) {
    var dlg = $("appDialog");
    dlg.className = "dialog";
    dlg.innerHTML = '<div class="dialog-form">' +
      '<div class="dialog-head"><div><h2 class="dialog-title">Temporary password</h2>' +
      '<p class="dialog-sub">For ' + esc(name) + '</p></div></div>' +
      '<div class="dialog-body"><p class="muted" style="font-size:12.5px">Share this securely over a trusted channel. It is shown once and must be changed at the account\'s next DM login.</p>' +
      '<div class="copy-box"><code id="tempPasswordValue">' + esc(temp) + '</code>' +
      '<button type="button" class="btn small secondary" id="copyTempPassword">' + icon("copy") + 'Copy</button></div>' +
      '<div class="mail-note">' + icon("alert") + '<div>The password is not saved in the browser or included in activity history.</div></div></div>' +
      '<div class="dialog-foot"><button type="button" class="btn primary" id="tempPasswordClose">Done</button></div></div>';
    hydrateIcons(dlg);
    function close() { if (dlg.open) dlg.close(); }
    dlg.querySelector("#tempPasswordClose").addEventListener("click", close);
    dlg.querySelector("#copyTempPassword").addEventListener("click", function () {
      copyText(temp, "Temporary password copied");
    });
    dlg.showModal();
  }

  // -- activity view ----------------------------------------------------------

  function applyActivityFilters() {
    var query = String(ui.activityFilter.q || "").trim().toLowerCase();
    var kind = ui.activityFilter.kind || "all";
    var rows = document.querySelectorAll("[data-activity-row]");
    var shown = 0;
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i];
      var match = (kind === "all" || row.getAttribute("data-kind") === kind) &&
        (!query || (row.getAttribute("data-search") || "").indexOf(query) >= 0);
      row.hidden = !match;
      if (match) shown++;
    }
    var empty = $("activityFilterEmpty");
    if (empty) empty.hidden = !(rows.length > 0 && shown === 0);
    var label = $("activityShownCount");
    if (label) label.textContent = shown + " of " + state.activity.length + " entries";
  }

  function renderActivityView() {
    var entries = state.activity;
    var html = '<div class="page-head"><div><span class="eyebrow">Live sessions and audit</span><h1>Activity</h1>' +
      '<p class="sub">Current DM sessions and recent operator events on this boot. Audit entries never include passwords, drafts, raw commands, message bodies or Mail contents.</p></div>' +
      '<div class="page-actions"><button type="button" class="btn secondary" data-action="clear-activity"' + (entries.length ? "" : " disabled") + '>' + icon("trash") + 'Clear activity</button></div></div>';

    html += '<div class="activity-layout">';
    html += '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">Online radio sessions</h2>' +
      '<p class="panel-sub">Up to ' + state.limits.max_sessions + ' concurrent sessions. Idle sessions expire after ' + state.limits.session_idle_hours + ' hours.</p></div>' +
      '<span class="badge">' + state.sessions.length + ' active</span></div>' + sessionsHtml(state.sessions) + '</section>';

    html += '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">Operator activity</h2>' +
      '<p class="panel-sub">Bounded RAM-only feed of ' + state.limits.max_activity + ' entries. It clears when the BBS restarts.</p></div>' +
      '<span class="mono subtle" style="font-size:11px">boot only</span></div>' +
      '<div class="panel-body" style="padding-bottom:12px"><div class="toolbar activity-filter">' +
      '<input id="activitySearch" class="input search-input" type="search" placeholder="Search activity" value="' + attr(ui.activityFilter.q) + '" autocomplete="off">' +
      '<select id="activityKindFilter" class="input compact-select" aria-label="Filter activity type">' +
      '<option value="all"' + (ui.activityFilter.kind === "all" ? " selected" : "") + '>All types</option>' +
      '<option value="auth"' + (ui.activityFilter.kind === "auth" ? " selected" : "") + '>Sign-in</option>' +
      '<option value="account"' + (ui.activityFilter.kind === "account" ? " selected" : "") + '>Accounts</option>' +
      '<option value="message"' + (ui.activityFilter.kind === "message" ? " selected" : "") + '>Posts</option>' +
      '<option value="mail"' + (ui.activityFilter.kind === "mail" ? " selected" : "") + '>Mail (no contents)</option>' +
      '<option value="moderation"' + (ui.activityFilter.kind === "moderation" ? " selected" : "") + '>Moderation</option>' +
      '<option value="room"' + (ui.activityFilter.kind === "room" ? " selected" : "") + '>Rooms</option>' +
      '<option value="policy"' + (ui.activityFilter.kind === "policy" ? " selected" : "") + '>Policy</option>' +
      '<option value="advert"' + (ui.activityFilter.kind === "advert" ? " selected" : "") + '>Adverts</option></select>' +
      '<span class="toolbar-note" id="activityShownCount"></span></div></div>' +
      '<div id="activityFeed">' + activityFeedHtml(entries, 0) +
      '<div id="activityFilterEmpty" class="empty-compact" hidden>No activity matches these filters.</div></div></section>';
    html += '</div>';
    $("view").innerHTML = html;
    applyActivityFilters();
  }

  // -- settings view ----------------------------------------------------------

  function renderSettingsView() {
    var network = state.network || {};
    var sta = network.sta || {};
    var ap = network.ap || {};
    var guest = state.policy.guest_room || "";
    var verify = !!state.policy.require_verify;
    var html = '<div class="page-head"><div><span class="eyebrow">Board preferences</span><h1>Settings</h1>' +
      '<p class="sub">Access policy, shared sign-in, node identity and read-only network status. WiFi credentials live in manager mode.</p></div></div>';
    html += '<div class="settings-layout"><div class="settings-main">';

    html += '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">Access and sign-in</h2>' +
      '<p class="panel-sub">The shared web password is managed in manager mode and protects every app on this device.</p></div>' +
      '<span class="badge ' + (state.password_set ? "ok" : "warn") + '">' + (state.password_set ? "Password set" : "Open access") + '</span></div>' +
      '<div class="panel-body">' +
      (!state.password_set
        ? '<div class="banner warn">' + icon("alert") + '<div class="banner-body"><strong>Open access is active.</strong><span>Anyone who can reach port ' + state.app.port + ' on this network can manage accounts, rooms, messages and policy. Set the shared password in manager mode.</span></div></div>'
        : '') +
      '<dl class="info-list"><div class="info-row"><dt class="info-label">Sign-in</dt><dd>' + (state.password_set ? "Shared device password required" : "Open access on this network") + '</dd></div>' +
      '<div class="info-row"><dt class="info-label">Sessions</dt><dd>Shared single sign-on cookie across manager and enabled apps on this host. Signing out clears it for every app in this browser.</dd></div>' +
      '<div class="info-row"><dt class="info-label">Failed attempts</dt><dd>Five wrong passwords lock sign-in for 30 seconds.</dd></div>' +
      '<div class="info-row"><dt class="info-label">Operator authority</dt><dd>Signed-in operators get device Sysop authority for the web console. This is separate from BBS account passwords and DM logins.</dd></div></dl>' +
      '<div class="settings-actions">' +
      (state.password_set ? '<button type="button" class="btn secondary" data-action="settings-logout">' + icon("logout") + 'Sign out</button>' : '') +
      '<button type="button" class="btn primary" data-action="manager">' + icon("shield") + 'Manage password in manager</button>' +
      '</div></div></section>';

    html += '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">BBS access policy</h2>' +
      '<p class="panel-sub">Applies to new DM accounts and unvalidated guests. Changes affect live sessions immediately.</p></div>' +
      '<span class="badge ' + (verify ? "ok" : "warn") + '">' + (verify ? "Verification on" : "Open BBS") + '</span></div>' +
      '<div class="panel-body">' +
      '<div class="switch-label" style="padding-top:0"><div><strong>Require account verification</strong>' +
      '<span>When enabled, new accounts stay Unvalidated and cannot read rooms until an Aide or Sysop validates them. Disabling treats Unvalidated accounts as Users.</span></div>' +
      '<label class="switch"><input type="checkbox" id="verifyToggle"' + (verify ? " checked" : "") + '><span class="track"></span></label></div>' +
      '<div class="field" style="margin-top:14px"><label for="guestRoomInput">Guest room</label>' +
      '<div class="input-group"><input id="guestRoomInput" class="input" maxlength="' + state.limits.max_room_name + '" value="' + attr(guest) + '" placeholder="Off" autocomplete="off">' +
      '<button type="button" class="btn secondary" data-action="save-guest-room">Save</button></div>' +
      '<span class="field-help">Confines Unvalidated accounts to one room. Enter an existing room name, a new name to create it, or leave blank / type off to disable. Built-in rooms: ' +
      esc(state.rooms.map(function (r) { return r.name; }).join(", ")) + '.</span></div>' +
      '<div class="mail-note" style="margin-top:14px">' + icon("info") + '<div>' + (verify
        ? "Verification is required. Unvalidated users cannot read or post outside an assigned guest room."
        : "Open BBS is active. New registrations can participate without validation even if a guest room is set.") + '</div></div>' +
      '</div></section>';

    html += '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">BBS node identity</h2>' +
      '<p class="panel-sub">One Companion node handles MeshCore DMs for this bulletin board.</p></div>' + icon("broadcast") + '</div>' +
      '<div class="panel-body"><dl class="info-list">' +
      '<div class="info-row"><dt class="info-label">Node name</dt><dd>' + esc(state.node.name) + '</dd></div>' +
      '<div class="info-row"><dt class="info-label">Public key</dt><dd><div class="pubkey"><code>' + esc(state.node.pubkey) + '</code>' +
      '<button type="button" class="btn small secondary" data-action="copy-pubkey" title="Copy public key">' + icon("copy") + '</button></div></dd></div>' +
      '<div class="info-row"><dt class="info-label">Contacts</dt><dd>' + state.node.contacts + ' of ' + state.node.max_contacts + ' contact slots used. Chat adverts are auto-added; the oldest non-account contact is pruned when full.</dd></div>' +
      '<div class="info-row"><dt class="info-label">Adverts</dt><dd>No automatic adverts. Send a manual chat advert when you want users to discover the BBS node.</dd></div>' +
      '</dl><div class="settings-actions"><button type="button" class="btn secondary" data-action="send-advert">' + icon("broadcast") + 'Send chat advert now</button></div></div></section>';

    html += '</div><div class="settings-side">';

    html += '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">Network status</h2><p class="panel-sub">Read-only shared WiFi state.</p></div>' + icon("wifi") + '</div>' +
      '<div class="panel-body"><dl class="info-list">' +
      '<div class="info-row"><dt class="info-label">Mode</dt><dd>' + esc(network.mode || "off") + ' / configured ' + esc(network.configured_mode || "sta_ap") + '</dd></div>' +
      '<div class="info-row"><dt class="info-label">Station</dt><dd>' + (sta.connected ? "Connected at " + esc(sta.ip || "?") : sta.active ? "Active, not connected" : "Inactive") + '</dd></div>' +
      '<div class="info-row"><dt class="info-label">Access point</dt><dd>' + (ap.active ? "Active at " + esc(ap.ip || "?") : "Inactive") + '</dd></div>' +
      '<div class="info-row"><dt class="info-label">Fallback AP</dt><dd>' + (network.fallback ? "Active while station reconnects" : "No") + '</dd></div>' +
      '<div class="info-row"><dt class="info-label">WiFi settings</dt><dd>Shared with other apps and configured in manager mode. This app never changes credentials.</dd></div>' +
      '</dl><div class="settings-actions"><button type="button" class="btn secondary wide" data-action="manager">' + icon("exit") + 'Return to manager</button></div></div></section>';

    html += '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">About BBS</h2><p class="panel-sub">Direct-message bulletin board and operator console.</p></div></div>' +
      '<div class="panel-body"><dl class="info-list">' +
      '<div class="info-row"><dt class="info-label">Version</dt><dd>' + esc(state.app.version) + '</dd></div>' +
      '<div class="info-row"><dt class="info-label">Web UI port</dt><dd class="mono">' + esc(state.app.port) + '</dd></div>' +
      '<div class="info-row"><dt class="info-label">Limits</dt><dd>' + state.limits.max_users + ' accounts / ' + state.limits.max_rooms + ' rooms / ' + state.limits.max_room_messages + ' messages per room / ' + state.limits.max_mail_messages + ' Mail messages</dd></div>' +
      '<div class="info-row"><dt class="info-label">Saved data</dt><dd>Accounts, rooms, policy and read pointers live in /config/apps/bbs/state.json. Messages live in one file per room under msgs/.</dd></div>' +
      '<div class="info-row"><dt class="info-label">Mail privacy</dt><dd>Mail is private between BBS accounts and hidden from this console. Only its count is exposed.</dd></div>' +
      '<div class="info-row"><dt class="info-label">Memory-only</dt><dd>Sessions, drafts, activity, SSE cursors and rate limits clear on reboot. Shared sign-in uses a browser cookie across apps.</dd></div>' +
      '</dl></div></section>';

    html += '</div></div>';
    $("view").innerHTML = html;
  }

  function toggleVerify(checked) {
    api("/api/policy", { method: "POST", body: { require_verify: !!checked } }).then(function (data) {
      applyState(data.state);
      renderRoute();
      toast(checked ? "Verification requirement enabled" : "Open access enabled for new BBS accounts", "ok");
    }).catch(function (error) {
      toast(error.message || "Could not update verification policy", "error");
      renderRoute();
    });
  }

  function saveGuestRoom() {
    var input = $("guestRoomInput");
    if (!input) return;
    var value = input.value.trim();
    api("/api/policy", { method: "POST", body: { guest_room: value } }).then(function (data) {
      applyState(data.state);
      renderRoute();
      var room = state.policy.guest_room;
      toast(room ? "Guest room set to " + room : "Guest room disabled", "ok");
    }).catch(function (error) {
      toast(error.message || "Could not update guest room", "error");
    });
  }

  function sendAdvert() {
    confirmDialog({
      title: "Send a chat advert now?",
      body: "The BBS node transmits one manual chat advert. The app never advertises automatically, and this does not change any saved setting.",
      confirmLabel: "Send advert"
    }).then(function (ok) {
      if (!ok) return;
      api("/api/advert", { method: "POST", body: {} }).then(function (data) {
        applyState(data.state);
        renderRoute();
        toast(data.success === false ? "Advert was not transmitted" : "Chat advert sent", data.success === false ? "error" : "ok");
      }).catch(function (error) {
        toast(error.message || "Could not send advert", "error");
      });
    });
  }

  function clearActivity() {
    confirmDialog({
      title: "Clear operator activity?",
      body: "The RAM-only audit feed is cleared for every operator. Active sessions and persisted BBS state are not changed.",
      confirmLabel: "Clear activity",
      danger: true
    }).then(function (ok) {
      if (!ok) return;
      api("/api/activity", { method: "DELETE" }).then(function (data) {
        applyState(data.state);
        renderRoute();
        toast("Activity cleared");
      }).catch(function (error) {
        toast(error.message || "Could not clear activity", "error");
      });
    });
  }

  function copyText(value, message) {
    if (!value) return;
    function fallback() {
      var area = document.createElement("textarea");
      area.value = value;
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      try { document.execCommand("copy"); toast(message, "ok"); } catch (e) { toast("Could not copy", "error"); }
      document.body.removeChild(area);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(value).then(function () { toast(message, "ok"); }, fallback);
    } else {
      fallback();
    }
  }

  function copyPubkey() {
    if (state) copyText(state.node.pubkey, "Public key copied");
  }

  function returnToManager() {
    confirmDialog({
      title: "Return to manager mode?",
      body: "The station resets and manager mode starts on the next boot. BBS accounts, rooms and messages stay saved for the next time this app runs.",
      confirmLabel: "Return to manager"
    }).then(function (ok) {
      if (!ok) return;
      api("/api/manager", { method: "POST", body: {} }).then(function () {
        $("leavingOverlay").hidden = false;
      }).catch(function (error) {
        toast(error.message || "Could not request manager mode", "error");
      });
    });
  }

  // -- dialogs ----------------------------------------------------------------

  function confirmDialog(options) {
    var dlg = $("appDialog");
    dlg.className = "dialog";
    dlg.innerHTML = '<div class="dialog-form">' +
      '<div class="dialog-head"><div><h2 class="dialog-title">' + esc(options.title) + '</h2></div></div>' +
      '<div class="dialog-body"><p class="muted" style="font-size:13px">' + esc(options.body || "") + '</p></div>' +
      '<div class="dialog-foot"><button type="button" class="btn secondary" id="dialogCancel">Cancel</button>' +
      '<button type="button" class="btn ' + (options.danger ? "danger solid" : "primary") + '" id="dialogConfirm">' + esc(options.confirmLabel || "Confirm") + '</button></div></div>';
    return new Promise(function (resolve) {
      var settled = false;
      function finish(value) {
        if (settled) return;
        settled = true;
        dlg.onclose = null;
        if (dlg.open) dlg.close();
        resolve(value);
      }
      dlg.onclose = function () { finish(false); };
      dlg.querySelector("#dialogCancel").addEventListener("click", function () { finish(false); });
      dlg.querySelector("#dialogConfirm").addEventListener("click", function () { finish(true); });
      dlg.showModal();
    });
  }

  // -- actions ----------------------------------------------------------------

  function handleAction(action, target) {
    switch (action) {
      case "open-settings":
        navigate("#/settings");
        return;
      case "open-activity":
        navigate("#/activity");
        return;
      case "new-room":
        openRoomDialog(null);
        return;
      case "edit-room": {
        var room = roomById(ui.roomId);
        if (room) openRoomDialog(room);
        return;
      }
      case "delete-room":
        deleteRoom();
        return;
      case "delete-message":
        deleteMessage(target.getAttribute("data-room-id"), target.getAttribute("data-msg-id"));
        return;
      case "manage-account":
        openAccountDialog(target.getAttribute("data-user-id"));
        return;
      case "clear-activity":
        clearActivity();
        return;
      case "send-advert":
        sendAdvert();
        return;
      case "save-guest-room":
        saveGuestRoom();
        return;
      case "copy-pubkey":
        copyPubkey();
        return;
      case "settings-logout":
      case "logout":
        logout();
        return;
      case "manager":
        returnToManager();
        return;
    }
  }

  function bindEvents() {
    document.addEventListener("click", function (event) {
      var themeButton = event.target.closest("[data-theme-choice]");
      if (themeButton) {
        applyTheme(themeButton.getAttribute("data-theme-choice"));
        return;
      }
      var link = event.target.closest("a[data-nav-link]");
      if (link) {
        if (link.closest(".account")) {
          var details = $("accountMenu");
          if (details) details.removeAttribute("open");
        }
        var actionOnLink = link.getAttribute("data-action");
        if (actionOnLink) {
          event.preventDefault();
          handleAction(actionOnLink, link);
        }
        return;
      }
      var actionNode = event.target.closest("[data-action]");
      if (actionNode) {
        if (actionNode.closest(".account")) {
          var menu = $("accountMenu");
          if (menu) menu.removeAttribute("open");
        }
        if (!actionNode.disabled) handleAction(actionNode.getAttribute("data-action"), actionNode);
        return;
      }
      var account = $("accountMenu");
      if (account && account.open && !account.contains(event.target)) account.removeAttribute("open");
    });

    document.addEventListener("input", function (event) {
      var target = event.target;
      if (!target) return;
      if (target.id === "roomMessageSearch") {
        ui.messageQuery = target.value;
        applyMessageFilter();
      } else if (target.id === "accountSearch") {
        ui.accountFilter.q = target.value;
        applyAccountFilters();
      } else if (target.id === "activitySearch") {
        ui.activityFilter.q = target.value;
        applyActivityFilters();
      }
    });

    document.addEventListener("change", function (event) {
      var target = event.target;
      if (!target) return;
      if (target.id === "verifyToggle") {
        toggleVerify(target.checked);
      } else if (target.id === "accountStatusFilter") {
        ui.accountFilter.status = target.value;
        applyAccountFilters();
      } else if (target.id === "accountLevelFilter") {
        ui.accountFilter.level = target.value;
        applyAccountFilters();
      } else if (target.id === "activityKindFilter") {
        ui.activityFilter.kind = target.value;
        applyActivityFilters();
      }
    });

    $("loginForm").addEventListener("submit", function (event) {
      event.preventDefault();
      var password = $("loginPassword").value;
      if (!password) {
        $("loginError").textContent = "Enter the shared device password";
        $("loginError").hidden = false;
        return;
      }
      doLogin(password);
    });

    window.addEventListener("hashchange", function () {
      if (!$("app").hidden && state) onRoute();
    });

    if (window.matchMedia) {
      var media = window.matchMedia("(prefers-color-scheme: dark)");
      var onChange = function () {
        if ((document.documentElement.getAttribute("data-theme-pref") || "system") === "system") applyTheme("system");
      };
      if (media.addEventListener) media.addEventListener("change", onChange);
      else if (media.addListener) media.addListener(onChange);
    }
  }

  function boot() {
    bindEvents();
    applyTheme(document.documentElement.getAttribute("data-theme-pref") || "system");
    fetchSession().then(function (status) {
      session = status;
      if (status.auth_required && !status.authenticated) {
        showLogin("");
        return;
      }
      showApp();
      return loadInitialState().catch(function (error) {
        if (!$("login").hidden) return;
        $("boot").hidden = false;
        $("app").hidden = true;
        $("boot").querySelector("p").textContent = error.message || "Could not load the station. Reload to retry.";
      });
    }).catch(function () {
      $("boot").querySelector("p").textContent = "Could not reach the station. Reload to retry.";
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
