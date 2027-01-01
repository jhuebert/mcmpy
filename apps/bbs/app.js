(function () {
  "use strict";

  var state = null;
  var topbar = null;
  var nav = null;
  var auth = null;
  var restartNotice = null;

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
    shield: '<path d="M12 3l7 3v6c0 4.5-3 7.5-7 9-4-1.5-7-4.5-7-9V6z"/><path d="M9 12l2 2 4-4"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    edit: '<path d="M4 20h4l10-10-4-4L4 16zM13 7l4 4"/>',
    trash: '<path d="M4 7h16M9 7V4h6v3M7 7l1 13h8l1-13M10 11v5M14 11v5"/>',
    refresh: '<path d="M20 11a8 8 0 1 0-2 6M20 5v6h-6"/>',
    copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/>',
    lock: '<rect x="5" y="10" width="14" height="10" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/>',
    mail: '<rect x="4" y="6" width="16" height="12" rx="2"/><path d="M4 8l8 5 8-5"/>',
    key: '<circle cx="8" cy="15" r="4"/><path d="M11 12l8-8M16 7l2 2M18 5l2 2"/>',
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
    return McmpyUI.format.shortDateTime(epoch);
  }

  function formatExact(epoch) {
    if (!epoch || Number(epoch) <= 0) return "Time unavailable";
    return McmpyUI.format.shortDateTime(epoch, { seconds: true, year: true });
  }

  function formatAgo(epoch) {
    if (!epoch || Number(epoch) <= 0) return "Never";
    return McmpyUI.format.relativeTime(epoch);
  }

  function formatIdle(ms) {
    var now = Math.floor(Date.now() / 1000);
    return McmpyUI.format.relativeTime(now - (Number(ms || 0) / 1000), now);
  }

  function dialogOpen() {
    return !!document.querySelector("dialog.mc-dialog[open]");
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
    return '<div class="mc-stat-card"><div class="mc-eyebrow">' + esc(label) + '</div>' +
      '<div class="mc-stat-value">' + esc(value) + '</div>' +
      '<div class="mc-stat-note">' + esc(note || "") + '</div></div>';
  }

  function levelBadge(level, levelName) {
    var cls = Number(level) >= 100 ? "signal" : Number(level) >= 50 ? "info" : Number(level) >= 10 ? "" : "warn";
    return '<span class="mc-badge ' + cls + '">' + esc(levelName || "user") + '</span>';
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

  function api(path, options) {
    options = options || {};
    return McmpyUI.request(path, {
      method: options.method || "GET",
      body: options.body,
      headers: options.headers,
      signal: options.signal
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
      if (!dialogOpen()) {
        renderRoute({ preserveFocus: options.preserveFocus });
        if (ui.view === "rooms" && ui.roomId && Number(ui.roomId) !== 2 &&
            ui.loadedRoomId === ui.roomId && !dialogOpen()) {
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
    pollTimer = setInterval(function () {
      if (!state || !auth || !auth.isAuthenticated() || document.hidden) return;
      refreshState({ preserveFocus: true }).catch(function () {});
    }, 3500);
  }

  function scheduleStreamRetry() {
    if (streamRetry) return;
    streamRetry = setTimeout(function () {
      streamRetry = null;
      if (state && auth && auth.isAuthenticated()) connectStream();
    }, 3500);
  }

  function connectStream() {
    stopStream();
    if (!state || !auth || !auth.isAuthenticated()) return;
    var generation = streamGeneration;
    streamAbort = typeof AbortController !== "undefined" ? new AbortController() : null;
    var headers = { "Accept": "text/event-stream" };
    fetch("/api/events?since=" + encodeURIComponent(lastEventSeq), {
      method: "GET", headers: headers, credentials: "same-origin", signal: streamAbort ? streamAbort.signal : undefined
    }).then(function (response) {
      if (response.status === 401) {
        if (auth) auth.expire();
        return null;
      }
      if (!response.ok || !response.body) throw new Error("Live stream unavailable");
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
      if (!auth || !auth.isAuthenticated()) return;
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

  function updateChrome() {
    if (!state) return;
    if (nav) {
      nav.setBadge("rooms", state.rooms.length, { muted: true });
      nav.setBadge("accounts", state.users.length, { muted: true });
      nav.setBadge("activity", state.sessions.length, { hidden: !state.sessions.length });
    }
    if (restartNotice) restartNotice.setNeeded(!!(state.device && state.device.reboot_required));
  }

  function toast(message, kind) {
    McmpyUI.toast(message, kind === "error" ? "error" : (kind === "ok" ? "ok" : ""));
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
    if (nav) nav.setActive(active);
    var names = { overview: "Overview", rooms: "Rooms", accounts: "Accounts", activity: "Activity", settings: "Settings" };
    var crumb = names[active] || "Overview";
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
      if (ui.view === "rooms" && Number(ui.roomId) === roomId && !dialogOpen()) {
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
      if (ui.view === "rooms" && !dialogOpen()) {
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
      if (ui.view === "rooms" && !dialogOpen()) {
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
      '<span class="mc-avatar' + avatarClass(name) + '">' + esc(initialFor(name)) + '</span>' +
      '<div class="session-main"><div class="session-user"><span>' + esc(name) + '</span>' +
      (sessionItem.anonymous ? '<span class="mc-badge">Guest</span>' : levelBadge(sessionItem.level, sessionItem.level_name)) +
      '</div><div class="session-meta"><span>Room: ' + esc(sessionItem.room) + '</span><span>' + esc(sessionItem.state) + '</span>' +
      '<span>Active ' + esc(formatIdle(sessionItem.idle_ms)) + '</span></div>' +
      (sessionItem.queued ? '<div class="session-queue">' + sessionItem.queued + ' reply chunk' + (sessionItem.queued === 1 ? "" : "s") + ' queued</div>' : '') +
      '</div></div>';
  }

  function sessionsHtml(sessions, limit) {
    if (!sessions.length) {
      return '<div class="mc-empty-state inline">No active radio sessions. A session appears when the BBS node receives a direct message.</div>';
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
      return '<div class="mc-empty-state inline">No operator activity yet. Logins, posts, room changes and moderation appear here and clear on reboot.</div>';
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
    var html = '<div class="mc-page-head"><div><span class="mc-eyebrow">Operator console</span><h1>Bulletin board</h1>' +
      '<p class="sub">Manage the MeshCore direct-message BBS from the device. Radio users still read, post and send Mail with the same DM commands.</p></div>' +
      '<div class="mc-page-actions"><button type="button" class="mc-btn mc-btn-secondary" data-action="send-advert">' + icon("broadcast") + 'Send chat advert</button>' +
      '<button type="button" class="mc-btn mc-btn-primary" data-action="open-settings">' + icon("sliders") + 'Policy and settings</button></div></div>';

    if (!verify) {
      html += '<div class="mc-banner mc-banner-info">' + icon("info") + '<div class="mc-banner-body"><strong>BBS verification is off.</strong>' +
        '<span>Newly registered accounts are treated as Users until verification is turned back on in Settings.</span></div></div>';
    }
    if (guest) {
      html += '<div class="mc-banner mc-banner-info">' + icon("info") + '<div class="mc-banner-body"><span>Unvalidated accounts are confined to the guest room <strong>' + esc(guest) + '</strong>.</span></div></div>';
    }

    html += '<div class="mc-stat-band">' +
      statCard("Accounts", stats.users, stats.active + " active / " + stats.pending + " pending") +
      statCard("Rooms", stats.rooms, "Lobby, Mail, Aides, Sysop and custom") +
      statCard("Public posts", stats.public_messages, "Mail count: " + stats.mail_messages + " (contents hidden)") +
      statCard("Online sessions", stats.sessions, stats.online_accounts + " signed in / " + stats.anonymous_sessions + " anonymous") +
      '</div>';

    html += '<div class="overview-grid"><div class="mc-stack">';
    html += '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Active radio sessions</h2>' +
      '<p class="mc-panel-sub">Live DM sessions in RAM. Sessions and drafts clear when the BBS restarts.</p></div>' +
      '<span class="mc-badge">' + stats.sessions + ' active</span></div>' + sessionsHtml(state.sessions, 5) + '</section>';

    html += '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Recent activity</h2>' +
      '<p class="mc-panel-sub">Operator audit feed. It never records passwords, drafts, raw commands or Mail contents.</p></div>' +
      '<button type="button" class="mc-btn mc-btn-sm mc-btn-secondary" data-nav-link data-action="open-activity">View all</button></div>' +
      activityFeedHtml(state.activity, 6) + '</section>';
    html += '</div><div class="mc-stack">';

    html += '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">BBS policy</h2>' +
      '<p class="mc-panel-sub">How new accounts and unvalidated guests are handled.</p></div>' +
      '<span class="mc-badge ' + (verify ?"ok" : "warn") + '">' + (verify ? "Verification on" : "Open BBS") + '</span></div>' +
      '<div class="mc-panel-body"><dl class="mc-data-list">' +
      '<div><dt>Registration</dt><dd>' + (verify ? "New accounts start Unvalidated until an Aide or Sysop validates them." : "New accounts are treated as Users without validation.") + '</dd></div>' +
      '<div><dt>Guest room</dt><dd>' + (guest ? esc(guest) : "Disabled. Unvalidated accounts cannot read rooms until validated.") + '</dd></div>' +
      '<div><dt>First account</dt><dd>The first registered account becomes a Sysop automatically.</dd></div>' +
      '<div><dt>Mail privacy</dt><dd>Mail is private between BBS accounts. This console shows only the aggregate Mail count.</dd></div>' +
      '</dl><div class="policy-actions"><a class="mc-btn mc-btn-sm mc-btn-secondary" href="#/settings" data-nav-link>' + icon("sliders") + 'Edit policy</a>' +
      '<a class="mc-btn mc-btn-sm mc-btn-secondary" href="#/accounts" data-nav-link>' + icon("users") + 'Manage accounts</a></div></div></section>';

    html += '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">BBS node identity</h2>' +
      '<p class="mc-panel-sub">Share this public key so MeshCore users can add the BBS as a contact.</p></div>' + icon("broadcast") + '</div>' +
      '<div class="mc-panel-body"><dl class="mc-data-list">' +
      '<div><dt>Node name</dt><dd>' + esc(state.node.name) + '</dd></div>' +
      '<div><dt>Public key</dt><dd><div class="mc-copy-row"><code>' + esc(state.node.pubkey) + '</code>' +
      '<button type="button" class="mc-btn mc-btn-sm mc-btn-icon mc-btn-secondary" data-action="copy-pubkey" title="Copy public key" aria-label="Copy public key">' + icon("copy") + '</button></div></dd></div>' +
      '<div><dt>Contacts</dt><dd>' + state.node.contacts + ' of ' + state.node.max_contacts + ' slots</dd></div>' +
      '<div><dt>Adverts</dt><dd>No automatic adverts. Chat adverts from senders are auto-added; use the manual button or DM commands only.</dd></div>' +
      '</dl></div></section>';

    html += '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Storage limits</h2>' +
      '<p class="mc-panel-sub">Bounded on-device storage. Oldest messages are evicted first when a room is full.</p></div></div>' +
      '<div class="mc-panel-body"><div class="overview-facts">' +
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
      html += '<a class="room-item' + (active ?" active" : "") + (room.is_mail ? " mail" : "") + '" href="#/rooms/' + room.id + '" data-nav-link>' +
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
    var html = '<div class="mc-page-head"><div><span class="mc-eyebrow">Rooms and messages</span><h1>Rooms</h1>' +
      '<p class="sub">Edit rooms and moderate public messages. Mail is private between BBS accounts, so only its count and room settings are shown here.</p></div>' +
      '<div class="mc-page-actions"><button type="button" class="mc-btn mc-btn-primary" data-action="new-room"' + (canCreate ? "" : " disabled") + '>' + icon("plus") + 'New room</button></div></div>';

    html += '<div class="room-layout"><div class="room-side">' +
      '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Rooms</h2>' +
      '<p class="mc-panel-sub">' + state.rooms.length + ' of ' + state.limits.max_rooms + ' used</p></div></div>' +
      roomListHtml() + '</section>' +
      '<div class="mail-note">' + icon("lock") + '<div>Private Mail contents are never sent to this browser or API. Radio users read and manage Mail over DMs; the console sees only the total count.</div></div>' +
      '</div><div class="mc-stack">';

    if (!selected) {
      html += '<div class="mc-empty-state"><div class="mc-empty-icon">' + icon("room") + '</div><h3>No rooms</h3>' +
        '<p>The BBS always has built-in rooms. Reload if this view is empty.</p></div>';
    } else if (selected.is_mail) {
      html += '<section class="mc-panel"><div class="room-head"><div><span class="mc-eyebrow">Built-in room / ID ' + selected.id + '</span>' +
        '<h2>' + esc(selected.name) + '</h2><div class="room-desc">' + esc(selected.description || "No description") + '</div>' +
        '<div class="room-badges"><span class="mc-badge mc-badge-info">' + icon("lock") + 'Private Mail</span>' +
        '<span class="mc-badge">' + esc(selected.level_name) + ' and up</span>' +
        '<span class="mc-badge">' + selected.message_count + ' of ' + selected.message_limit + ' messages</span></div></div>' +
        '<div class="room-actions"><button type="button" class="mc-btn mc-btn-secondary mc-btn-sm mc-btn-icon" data-action="edit-room" title="Edit room settings" aria-label="Edit room settings">' + icon("edit") + '</button></div></div>' +
        '<div class="mail-notice"><div class="mail-lock">' + icon("lock") + '</div>' +
        '<h3>Mail contents are hidden here</h3>' +
        '<p>Mail is private between its sender and recipient. The web console exposes only the shared Mail count and room settings. Message listing, reading and deletion are disabled for Mail; use MeshCore DMs for Mail participation.</p>' +
        '<div class="room-badges"><a class="mc-btn mc-btn-sm mc-btn-secondary" href="#/settings" data-nav-link>' + icon("sliders") + 'Review BBS policy</a></div></div></section>';
    } else {
      html += '<section class="mc-panel"><div class="room-head"><div><span class="mc-eyebrow">' + (selected.builtin ? "Built-in room" : "Custom room") + ' / ID ' + selected.id + '</span>' +
        '<h2>' + esc(selected.name) + '</h2><div class="room-desc">' + esc(selected.description || "No description") + '</div>' +
        '<div class="room-badges"><span class="mc-badge ' + (selected.read_only ?"warn" : "") + '">' + (selected.read_only ? "Read-only" : "Writable") + '</span>' +
        '<span class="mc-badge">' + esc(selected.level_name) + ' and up</span>' +
        '<span class="mc-badge">' + (selected.read_order === "newest" ? "Newest first" : "Oldest first") + '</span></div></div>' +
        '<div class="room-actions"><button type="button" class="mc-btn mc-btn-secondary mc-btn-sm mc-btn-icon" data-action="edit-room" title="Edit ' + esc(selected.name || "room") + '" aria-label="Edit ' + esc(selected.name || "room") + '">' + icon("edit") + '</button>' +
        (selected.builtin ? "" : '<button type="button" class="mc-btn mc-btn-danger mc-btn-sm mc-btn-icon" data-action="delete-room" title="Delete ' + esc(selected.name || "room") + '" aria-label="Delete ' + esc(selected.name || "room") + '">' + icon("trash") + '</button>') +
        '</div></div>';
      html += '<div class="message-toolbar"><input id="roomMessageSearch" class="mc-input" type="search" placeholder="Filter messages in this room" value="' + attr(ui.messageQuery) + '" autocomplete="off">' +
        '<span class="mc-toolbar-note" id="messageCountLabel">' + selected.message_count + ' message' + (selected.message_count === 1 ? "" : "s") + '</span></div>';
      if (ui.roomLoading && ui.loadedRoomId !== selected.id) {
        html += '<div class="loading-row">' + icon("refresh") + 'Loading messages...</div>';
      } else if (ui.roomError) {
        html += '<div class="mc-empty-state inline">' + esc(ui.roomError) + '</div>';
      } else if (!ui.roomMessages || !ui.roomMessages.length) {
        html += '<div class="mc-empty-state inline">No messages in this room. New posts appear here and the oldest message is evicted when the room reaches ' + selected.message_limit + '.</div>';
      } else {
        html += '<div class="message-list" id="messageList">';
        ui.roomMessages.slice().sort(function (a, b) { return Number(b.id) - Number(a.id); }).forEach(function (msg) {
          var search = (msg.sender + " " + msg.body + " #" + msg.id).toLowerCase();
          html += '<article class="message-card" data-message-card data-search="' + attr(search) + '">' +
            '<div class="message-card-head"><span class="mc-avatar' + avatarClass(msg.sender) + '">' + esc(initialFor(msg.sender)) + '</span>' +
            '<div><div class="message-sender">' + esc(msg.sender) + '</div>' +
            '<div class="message-meta">#' + esc(msg.id) + ' / ' + esc(formatWhen(msg.time)) + '</div></div>' +
            '<button type="button" class="mc-btn mc-btn-sm mc-btn-icon mc-btn-danger message-delete" data-action="delete-message" data-room-id="' + selected.id + '" data-msg-id="' + msg.id + '" title="Delete message #' + msg.id + '" aria-label="Delete message #' + msg.id + '">' + icon("trash") + '</button></div>' +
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
      empty.className = "mc-empty-state inline";
      empty.textContent = "No messages match this filter.";
      list.parentNode.appendChild(empty);
    }
  }

  function openRoomDialog(room) {
    var editing = !!room;
    var isBuiltin = editing && room.builtin;
    var isMail = editing && room.is_mail;
    var nameVal = editing ? room.name : "";
    var descVal = editing ? (room.description || "") : "";
    var readOnly = editing ? !!room.read_only : false;
    var minLevel = editing ? Number(room.min_level) : 10;
    var order = editing ? room.read_order : "oldest";
    var body = '<div class="mc-field"><label for="roomName">Room name</label><input id="roomName" class="mc-input" maxlength="' + state.limits.max_room_name + '" value="' + attr(nameVal) + '"' + (isBuiltin ? " disabled" : "") + ' required autocomplete="off">' +
      (isBuiltin ? '<span class="mc-field-help">Built-in room names are fixed.</span>' : '<span class="mc-field-help">Up to ' + state.limits.max_room_name + ' characters. Names are unique.</span>') + '</div>' +
      '<div class="mc-field"><label for="roomDescription">Description</label><input id="roomDescription" class="mc-input" maxlength="' + state.limits.max_room_desc + '" value="' + attr(descVal) + '" autocomplete="off">' +
      '<span class="mc-field-help">Optional. Up to ' + state.limits.max_room_desc + ' characters.</span></div>' +
      '<div class="mc-field"><label for="roomLevel">Minimum access level</label><select id="roomLevel" class="mc-input"' + (isBuiltin ? " disabled" : "") + '>' +
      '<option value="0"' + (minLevel === 0 ? " selected" : "") + '>Unvalidated (guest)</option>' +
      '<option value="10"' + (minLevel === 10 ? " selected" : "") + '>User</option>' +
      '<option value="50"' + (minLevel === 50 ? " selected" : "") + '>Aide</option>' +
      '<option value="100"' + (minLevel === 100 ? " selected" : "") + '>Sysop</option></select>' +
      (isBuiltin ? '<span class="mc-field-help">Built-in room minimum levels are fixed.</span>' : "") + '</div>' +
      (isMail ? '<div class="mc-field"><label>Read order</label><span class="mc-field-help">Mail always pages oldest first and has no read order setting.</span></div>' :
        '<div class="mc-field"><label for="roomOrder">Read order</label><select id="roomOrder" class="mc-input">' +
        '<option value="oldest"' + (order === "oldest" ? " selected" : "") + '>Oldest first</option>' +
        '<option value="newest"' + (order === "newest" ? " selected" : "") + '>Newest first</option></select>' +
        '<span class="mc-field-help">Controls how N and reading mode page new messages for DM users.</span></div>') +
      '<label class="mc-switch-field"><input type="checkbox" id="roomReadOnly"' + (readOnly ? " checked" : "") + '><span class="mc-switch"></span><span class="mc-switch-copy"><strong>Read-only room</strong><small>Only Aides and Sysops can post or Mail in read-only rooms.</small></span></label>';
    McmpyUI.dialog({
      eyebrow: editing ? "Room" : "New room",
      title: editing ? "Edit room" : "New room",
      subtitle: editing ? room.name : "Custom rooms are available on the BBS and over DMs.",
      body: body,
      submitLabel: editing ? "Save room" : "Create room",
      onSubmit: async function (form) {
        var payload = {
          description: form.querySelector("#roomDescription").value.trim(),
          read_only: !!form.querySelector("#roomReadOnly").checked
        };
        if (!isBuiltin) {
          payload.name = form.querySelector("#roomName").value.trim();
          payload.min_level = parseInt(form.querySelector("#roomLevel").value, 10);
        }
        if (!isMail) payload.read_order = form.querySelector("#roomOrder").value;
        var data = editing
          ? await api("/api/rooms/" + room.id, { method: "PUT", body: payload })
          : await api("/api/rooms", { method: "POST", body: payload });
        applyState(data.state);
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
        return true;
      }
    });
  }

  function deleteRoom() {
    var room = roomById(ui.roomId);
    if (!room || room.builtin) return;
    McmpyUI.confirm({
      title: "Delete room " + room.name + "?",
      message: "Its " + room.message_count + " message(s) and every account read pointer for it will be removed. Open DM sessions in this room move back to Lobby.",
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
    McmpyUI.confirm({
      title: "Delete message #" + msgId + "?",
      message: "The message is removed from the room immediately. This cannot be undone.",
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
    var html = '<div class="mc-page-head"><div><span class="mc-eyebrow">Members and moderation</span><h1>Accounts</h1>' +
      '<p class="sub">Validate pending accounts, change permission levels, suspend or ban abusers, reset passwords and delete accounts. The action rules match the in-app moderation commands.</p></div></div>';

    html += '<div class="mc-stat-band">' +
      statCard("Total accounts", stats.users, stats.users + " of " + state.limits.max_users + " slots") +
      statCard("Active", stats.active, stats.pending + " pending validation") +
      statCard("Suspended", stats.suspended, "1 to 5 day timeouts") +
      statCard("Banned", stats.banned, "Reactivate from account details") +
      '</div>';

    html += '<div class="mc-banner mc-banner-info">' + icon("info") + '<div class="mc-banner-body"><span><strong>Password resets return a one-time temporary password.</strong> It is shown once in this browser and must be changed at the account\'s next DM login.</span></div></div>';

    html += '<div class="mc-toolbar">' +
      '<input id="accountSearch" class="mc-input mc-toolbar-search" type="search" placeholder="Search username or display name" value="' + attr(ui.accountFilter.q) + '" autocomplete="off">' +
      '<select id="accountStatusFilter" class="mc-input mc-toolbar-select" aria-label="Filter by status">' +
      '<option value="all"' + (ui.accountFilter.status === "all" ? " selected" : "") + '>All statuses</option>' +
      '<option value="active"' + (ui.accountFilter.status === "active" ? " selected" : "") + '>Active</option>' +
      '<option value="pending"' + (ui.accountFilter.status === "pending" ? " selected" : "") + '>Pending validation</option>' +
      '<option value="banned"' + (ui.accountFilter.status === "banned" ? " selected" : "") + '>Banned</option>' +
      '<option value="suspended"' + (ui.accountFilter.status === "suspended" ? " selected" : "") + '>Suspended</option></select>' +
      '<select id="accountLevelFilter" class="mc-input mc-toolbar-select" aria-label="Filter by level">' +
      '<option value="all"' + (ui.accountFilter.level === "all" ? " selected" : "") + '>All levels</option>' +
      '<option value="unvalidated"' + (ui.accountFilter.level === "unvalidated" ? " selected" : "") + '>Unvalidated</option>' +
      '<option value="user"' + (ui.accountFilter.level === "user" ? " selected" : "") + '>User</option>' +
      '<option value="aide"' + (ui.accountFilter.level === "aide" ? " selected" : "") + '>Aide</option>' +
      '<option value="sysop"' + (ui.accountFilter.level === "sysop" ? " selected" : "") + '>Sysop</option></select>' +
      '<span class="mc-toolbar-note" id="accountShownCount"></span></div>';

    html += '<section class="mc-panel flush"><div class="mc-table-wrap"><table class="mc-table"><thead><tr>' +
      '<th>Account</th><th>Level</th><th>Status</th><th>Last login</th><th>Sessions</th><th></th></tr></thead><tbody id="accountRows">';
    if (!state.users.length) {
      html += '<tr><td colspan="6"><div class="mc-empty-state inline">No accounts yet. The first person to send REGISTER over a MeshCore DM becomes the Sysop.</div></td></tr>';
    } else {
      state.users.forEach(function (user) {
        var status = userStatusInfo(user);
        var search = (user.name + " " + (user.display || "")).toLowerCase();
        html += '<tr data-account-row data-name="' + attr(search) + '" data-status="' + attr(status.key) + '" data-level="' + attr(user.level_name) + '">' +
          '<td><div class="user-cell"><span class="mc-avatar' + avatarClass(user.name) + '">' + esc(initialFor(user.name)) + '</span>' +
          '<div><div class="user-name">' + esc(user.name) + '</div>' +
          '<div class="user-sub">' + (user.display ? esc(user.display) : "ID " + user.id) + '</div></div></div></td>' +
          '<td>' + levelBadge(user.level, user.level_name) + '</td>' +
          '<td><span class="mc-badge ' + status.cls + '">' + esc(status.label) + '</span>' +
          (user.must_change ? '<div class="user-sub">Password change required</div>' : "") + '</td>' +
          '<td><span title="' + attr(formatExact(user.last_login)) + '">' + esc(formatWhen(user.last_login)) + '</span></td>' +
          '<td>' + (user.online ? '<span class="mc-badge mc-badge-info">' + user.online + ' online</span>' : '<span class="mc-subtle">Offline</span>') + '</td>' +
          '<td><div class="row-actions"><button type="button" class="mc-btn mc-btn-sm mc-btn-icon mc-btn-secondary" data-action="manage-account" data-user-id="' + user.id + '" title="Manage ' + esc(user.name) + '" aria-label="Manage ' + esc(user.name) + '">' + icon("edit") + '</button></div></td></tr>';
      });
    }
    html += '<tr id="accountFilterEmpty" hidden><td colspan="6"><div class="mc-empty-state inline">No accounts match these filters.</div></td></tr>';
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
    var status = userStatusInfo(user);
    var canEditLevel = user.status === "active" && user.level > 0;
    var levelField;
    if (canEditLevel) {
      levelField = '<select id="accountLevel" class="mc-input">' +
        '<option value="10"' + (user.level === 10 ? " selected" : "") + '>User</option>' +
        '<option value="50"' + (user.level === 50 ? " selected" : "") + '>Aide</option>' +
        '<option value="100"' + (user.level === 100 ? " selected" : "") + '>Sysop</option></select>' +
        '<span class="mc-field-help">Promoting to Sysop grants full administration. The last active Sysop cannot be demoted, banned, suspended or deleted.</span>';
    } else if (user.status === "active" && user.level === 0) {
      levelField = '<input id="accountLevel" class="mc-input" value="Unvalidated" disabled><span class="mc-field-help">Validate the account first to assign a permission level.</span>';
    } else {
      levelField = '<input id="accountLevel" class="mc-input" value="' + attr(user.level_name) + '" disabled><span class="mc-field-help">Reactivate the account before changing its level.</span>';
    }
    var moderation = "";
    if (user.status === "active" && user.level === 0) {
      moderation += '<button type="button" class="mc-btn mc-btn-primary mc-btn-sm" id="accountValidate">' + icon("check") + 'Validate account</button>';
    }
    if (user.status === "active") {
      moderation += '<button type="button" class="mc-btn mc-btn-danger mc-btn-sm" id="accountBan">' + icon("ban") + 'Ban account</button>';
      moderation += '<select id="accountTimeoutDays" class="mc-input" style="width:auto;min-height:28px;padding:3px 8px;font-size:12px" aria-label="Suspension days">' +
        '<option value="1">1 day</option><option value="2">2 days</option><option value="3">3 days</option><option value="4">4 days</option><option value="5">5 days</option></select>' +
        '<button type="button" class="mc-btn mc-btn-danger mc-btn-sm" id="accountTimeout">' + icon("pause") + 'Suspend</button>';
    }
    if (user.status === "banned" || user.status === "timeout") {
      moderation += '<button type="button" class="mc-btn mc-btn-primary mc-btn-sm" id="accountUnban">' + icon("undo") + 'Reactivate account</button>';
    }
    moderation += '<button type="button" class="mc-btn mc-btn-secondary mc-btn-sm" id="accountResetPassword">' + icon("key") + 'Reset password</button>' +
      '<button type="button" class="mc-btn mc-btn-danger mc-btn-sm" id="accountDelete">' + icon("trash") + 'Delete account</button>';
    var body = '<div class="account-summary">' +
      '<div><span>Level</span><strong>' + esc(user.level_name) + '</strong></div>' +
      '<div><span>Status</span><strong>' + esc(status.label) + '</strong></div>' +
      '<div><span>Joined</span><strong>' + esc(formatWhen(user.joined)) + '</strong></div>' +
      '<div><span>Last login</span><strong>' + esc(formatWhen(user.last_login)) + '</strong></div>' +
      '<div><span>Online sessions</span><strong>' + user.online + '</strong></div>' +
      '<div><span>Blocks</span><strong>' + (user.blocks.length ? esc(user.blocks.join(", ")) : "None") + '</strong></div>' +
      '</div>' +
      '<form id="accountForm" novalidate><div class="mc-form-grid">' +
      '<div class="mc-field"><label for="accountDisplay">Display name</label>' +
      '<input id="accountDisplay" class="mc-input" maxlength="' + state.limits.max_display_name + '" value="' + attr(user.display || "") + '" placeholder="Optional display name" autocomplete="off">' +
      '<span class="mc-field-help">Leave blank to clear. Used in place of the username in some views.</span></div>' +
      '<div class="mc-field"><label for="accountLevel">Permission level</label>' + levelField + '</div>' +
      '</div><div class="dialog-actions-row" style="margin-top:12px"><button type="submit" class="mc-btn mc-btn-primary">' + icon("check") + 'Save profile</button>' +
      '<button type="button" class="mc-btn mc-btn-secondary" id="accountCancel">Close</button></div></form>' +
      '<div class="dialog-section-title">Moderation</div>' +
      '<div class="dialog-actions-row">' + moderation + '</div>' +
      '<div class="mail-note">' + icon("info") + '<div>Banning, suspending and deleting end the account\'s live radio sessions and auto-login credentials. Password hashes and credential bindings are never shown in this console.</div></div>';
    McmpyUI.dialog({
      eyebrow: "Account",
      title: user.name,
      subtitle: "Account ID " + user.id + " / " + status.label,
      body: body,
      buttons: [{ label: "Close", value: null, variant: "secondary", dismiss: true }],
      onMount: function (dlg, close, ctx) {
        hydrateIcons(dlg);
        function fail(error) { ctx.setError(error && error.message ? error.message : "Action failed"); }
        function replaceWithState(data, message) {
          applyState(data.state);
          close();
          renderRoute();
          if (message) toast(message, "ok");
        }
        dlg.querySelector("#accountCancel").addEventListener("click", function () { close(); });
        dlg.querySelector("#accountForm").addEventListener("submit", async function (event) {
          event.preventDefault();
          ctx.clearError();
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
            ctx.setError("No changes to save.");
            return;
          }
          try {
            var data = await api("/api/users/" + user.id, { method: "PUT", body: payload });
            replaceWithState(data, "Account updated");
          } catch (err) {
            fail(err);
          }
        });
        var validateBtn = dlg.querySelector("#accountValidate");
        if (validateBtn) {
          validateBtn.addEventListener("click", function () {
            api("/api/users/" + user.id + "/validate", { method: "POST", body: {} }).then(function (data) {
              replaceWithState(data, data.message || "Account validated");
            }).catch(fail);
          });
        }
        var banBtn = dlg.querySelector("#accountBan");
        if (banBtn) {
          banBtn.addEventListener("click", function () {
            close();
            McmpyUI.confirm({
              title: "Ban " + user.name + "?",
              message: "The account keeps its stored data but cannot log in until a Sysop reactivates it. Live sessions end immediately.",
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
            McmpyUI.confirm({
              title: "Suspend " + user.name + " for " + days + " day" + (days === 1 ? "" : "s") + "?",
              message: "The account reactivates automatically when the suspension ends. Live sessions end immediately.",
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
            }).catch(fail);
          });
        }
        var resetBtn = dlg.querySelector("#accountResetPassword");
        if (resetBtn) {
          resetBtn.addEventListener("click", function () {
            close();
            McmpyUI.confirm({
              title: "Reset password for " + user.name + "?",
              message: "A one-time temporary password is generated. The account must choose a new password at the next DM login.",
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
            McmpyUI.confirm({
              title: "Delete " + user.name + "?",
              message: "The account and its access are removed and the username and slot can be reused. Messages already posted remain until deleted or evicted.",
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
      }
    });
  }

  function showTempPassword(name, temp) {
    var body = '<p class="mc-dialog-copy">Share this securely over a trusted channel. It is shown once and must be changed at the account\'s next DM login.</p>' +
      '<div class="copy-box"><code id="tempPasswordValue">' + esc(temp) + '</code>' +
      '<button type="button" class="mc-btn mc-btn-sm mc-btn-secondary" id="copyTempPassword">' + icon("copy") + 'Copy</button></div>' +
      '<div class="mail-note">' + icon("alert") + '<div>The password is not saved in the browser or included in activity history.</div></div>';
    McmpyUI.dialog({
      eyebrow: "Account",
      title: "Temporary password",
      subtitle: "For " + name,
      body: body,
      buttons: [{ label: "Done", value: true, variant: "primary" }],
      onMount: function (dlg) {
        hydrateIcons(dlg);
        dlg.querySelector("#copyTempPassword").addEventListener("click", function () {
          copyText(temp, "Temporary password copied");
        });
      }
    });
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
    var html = '<div class="mc-page-head"><div><span class="mc-eyebrow">Live sessions and audit</span><h1>Activity</h1>' +
      '<p class="sub">Current DM sessions and recent operator events on this boot. Audit entries never include passwords, drafts, raw commands, message bodies or Mail contents.</p></div>' +
      '<div class="mc-page-actions"><button type="button" class="mc-btn mc-btn-secondary" data-action="clear-activity"' + (entries.length ? "" : " disabled") + '>' + icon("trash") + 'Clear activity</button></div></div>';

    html += '<div class="activity-layout">';
    html += '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Online radio sessions</h2>' +
      '<p class="mc-panel-sub">Up to ' + state.limits.max_sessions + ' concurrent sessions. Idle sessions expire after ' + state.limits.session_idle_hours + ' hours.</p></div>' +
      '<span class="mc-badge">' + state.sessions.length + ' active</span></div>' + sessionsHtml(state.sessions) + '</section>';

    html += '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Operator activity</h2>' +
      '<p class="mc-panel-sub">Bounded RAM-only feed of ' + state.limits.max_activity + ' entries. It clears when the BBS restarts.</p></div>' +
      '<span class="mc-mono mc-subtle" style="font-size:11px">boot only</span></div>' +
      '<div class="mc-panel-body" style="padding-bottom:12px"><div class="mc-toolbar activity-filter">' +
      '<input id="activitySearch" class="mc-input mc-toolbar-search" type="search" placeholder="Search activity" value="' + attr(ui.activityFilter.q) + '" autocomplete="off">' +
      '<select id="activityKindFilter" class="mc-input mc-toolbar-select" aria-label="Filter activity type">' +
      '<option value="all"' + (ui.activityFilter.kind === "all" ? " selected" : "") + '>All types</option>' +
      '<option value="auth"' + (ui.activityFilter.kind === "auth" ? " selected" : "") + '>Sign-in</option>' +
      '<option value="account"' + (ui.activityFilter.kind === "account" ? " selected" : "") + '>Accounts</option>' +
      '<option value="message"' + (ui.activityFilter.kind === "message" ? " selected" : "") + '>Posts</option>' +
      '<option value="mail"' + (ui.activityFilter.kind === "mail" ? " selected" : "") + '>Mail (no contents)</option>' +
      '<option value="moderation"' + (ui.activityFilter.kind === "moderation" ? " selected" : "") + '>Moderation</option>' +
      '<option value="room"' + (ui.activityFilter.kind === "room" ? " selected" : "") + '>Rooms</option>' +
      '<option value="policy"' + (ui.activityFilter.kind === "policy" ? " selected" : "") + '>Policy</option>' +
      '<option value="advert"' + (ui.activityFilter.kind === "advert" ? " selected" : "") + '>Adverts</option></select>' +
      '<span class="mc-toolbar-note" id="activityShownCount"></span></div></div>' +
      '<div id="activityFeed">' + activityFeedHtml(entries, 0) +
      '<div id="activityFilterEmpty" class="mc-empty-state inline" hidden>No activity matches these filters.</div></div></section>';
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
    var html = '<div class="mc-page-head"><div><span class="mc-eyebrow">Board preferences</span><h1>Settings</h1>' +
      '<p class="sub">BBS access policy, node identity and read-only network status. WiFi credentials live in manager mode.</p></div></div>';
    html += '<div class="settings-layout"><div class="settings-main">';

    html += '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">BBS access policy</h2>' +
      '<p class="mc-panel-sub">Applies to new DM accounts and unvalidated guests. Changes affect live sessions immediately.</p></div>' +
      '<span class="mc-badge ' + (verify ?"ok" : "warn") + '">' + (verify ? "Verification on" : "Open BBS") + '</span></div>' +
      '<div class="mc-panel-body">' +
      '<label class="mc-switch-field"><input type="checkbox" id="verifyToggle"' + (verify ? " checked" : "") + '><span class="mc-switch"></span>' +
      '<span class="mc-switch-copy"><strong>Require account verification</strong><span>When enabled, new accounts stay Unvalidated and cannot read rooms until an Aide or Sysop validates them. Disabling treats Unvalidated accounts as Users.</span></span></label>' +
      '<div class="mc-field" style="margin-top:14px"><label for="guestRoomInput">Guest room</label>' +
      '<div class="mc-input-group"><input id="guestRoomInput" class="mc-input" maxlength="' + state.limits.max_room_name + '" value="' + attr(guest) + '" placeholder="Off" autocomplete="off">' +
      '<button type="button" class="mc-btn mc-btn-secondary" data-action="save-guest-room">Save</button></div>' +
      '<span class="mc-field-help">Confines Unvalidated accounts to one room. Enter an existing room name, a new name to create it, or leave blank / type off to disable. Built-in rooms: ' +
      esc(state.rooms.map(function (r) { return r.name; }).join(", ")) + '.</span></div>' +
      '<div class="mail-note" style="margin-top:14px">' + icon("info") + '<div>' + (verify
        ? "Verification is required. Unvalidated users cannot read or post outside an assigned guest room."
        : "Open BBS is active. New registrations can participate without validation even if a guest room is set.") + '</div></div>' +
      '</div></section>';

    html += '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">BBS node identity</h2>' +
      '<p class="mc-panel-sub">One Companion node handles MeshCore DMs for this bulletin board.</p></div>' + icon("broadcast") + '</div>' +
      '<div class="mc-panel-body"><dl class="mc-data-list">' +
      '<div><dt>Node name</dt><dd>' + esc(state.node.name) + '</dd></div>' +
      '<div><dt>Public key</dt><dd><div class="mc-copy-row"><code>' + esc(state.node.pubkey) + '</code>' +
      '<button type="button" class="mc-btn mc-btn-sm mc-btn-icon mc-btn-secondary" data-action="copy-pubkey" title="Copy public key" aria-label="Copy public key">' + icon("copy") + '</button></div></dd></div>' +
      '<div><dt>Contacts</dt><dd>' + state.node.contacts + ' of ' + state.node.max_contacts + ' contact slots used. Chat adverts are auto-added; the oldest non-account contact is pruned when full.</dd></div>' +
      '<div><dt>Adverts</dt><dd>No automatic adverts. Send a manual chat advert when you want users to discover the BBS node.</dd></div>' +
      '</dl><div class="settings-actions"><button type="button" class="mc-btn mc-btn-secondary" data-action="send-advert">' + icon("broadcast") + 'Send chat advert now</button></div></div></section>';

    html += '</div><div class="settings-side">';

    html += '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Network status</h2><p class="mc-panel-sub">Read-only shared WiFi state.</p></div>' + icon("wifi") + '</div>' +
      '<div class="mc-panel-body"><dl class="mc-data-list">' +
      '<div><dt>Mode</dt><dd>' + esc(network.mode || "off") + ' / configured ' + esc(network.configured_mode || "sta_ap") + '</dd></div>' +
      '<div><dt>Station</dt><dd>' + (sta.connected ? "Connected at " + esc(sta.ip || "?") : sta.active ? "Active, not connected" : "Inactive") + '</dd></div>' +
      '<div><dt>Access point</dt><dd>' + (ap.active ? "Active at " + esc(ap.ip || "?") : "Inactive") + '</dd></div>' +
      '<div><dt>Fallback AP</dt><dd>' + (network.fallback ? "Active while station reconnects" : "No") + '</dd></div>' +
      '<div><dt>WiFi settings</dt><dd>Shared with other apps and configured in manager mode. This app never changes credentials.</dd></div>' +
      '</dl></div></section>';

    html += '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">About BBS</h2><p class="mc-panel-sub">Direct-message bulletin board and operator console.</p></div></div>' +
      '<div class="mc-panel-body"><dl class="mc-data-list">' +
      '<div><dt>Version</dt><dd>' + esc(state.app.version) + '</dd></div>' +
      '<div><dt>Web UI port</dt><dd class="mc-mono">' + esc(state.app.port) + '</dd></div>' +
      '<div><dt>Limits</dt><dd>' + state.limits.max_users + ' accounts / ' + state.limits.max_rooms + ' rooms / ' + state.limits.max_room_messages + ' messages per room / ' + state.limits.max_mail_messages + ' Mail messages</dd></div>' +
      '<div><dt>Saved data</dt><dd>Accounts, rooms, policy and read pointers live in /config/apps/bbs/state.json. Messages live in one file per room under msgs/.</dd></div>' +
      '<div><dt>Mail privacy</dt><dd>Mail is private between BBS accounts and hidden from this console. Only its count is exposed.</dd></div>' +
      '<div><dt>Memory-only</dt><dd>Sessions, drafts, activity, SSE cursors and rate limits clear on reboot. Shared sign-in uses a browser cookie across apps.</dd></div>' +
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
    McmpyUI.confirm({
      title: "Send a chat advert now?",
      message: "The BBS node transmits one manual chat advert. The app never advertises automatically, and this does not change any saved setting.",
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
    McmpyUI.confirm({
      title: "Clear operator activity?",
      message: "The RAM-only audit feed is cleared for every operator. Active sessions and persisted BBS state are not changed.",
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
    McmpyUI.copy(value, { message: message || "Copied" }).catch(function () {});
  }

  function copyPubkey() {
    if (state) copyText(state.node.pubkey, "Public key copied");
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
    }
  }

  function bindEvents() {
    nav = McmpyUI.nav({
      mount: "#mcNav",
      brand: {
        app: "BBS",
        subtitle: "Bulletin board console",
        href: "#/overview",
        ariaLabel: "mcmpy BBS home"
      },
      label: "Primary navigation",
      items: [
        { id: "overview", label: "Overview", href: "#/overview", icon: icon("overview") },
        { id: "rooms", label: "Rooms", href: "#/rooms", icon: icon("room"), badge: "0", badgeMuted: true },
        { id: "accounts", label: "Accounts", href: "#/accounts", icon: icon("users"), badge: "0", badgeMuted: true },
        { id: "activity", label: "Activity", href: "#/activity", icon: icon("activity"), badge: "0", badgeHidden: true },
        { rule: true },
        { id: "settings", label: "Settings", href: "#/settings", icon: icon("sliders") }
      ]
    });
    hydrateIcons(nav.element);
    topbar = McmpyUI.topbar({
      mount: "#mcTopbar",
      appName: "BBS",
      onSignOut: function () { if (auth) auth.signOut(); },
      restartMessage: "Restarting applies pending changes and briefly interrupts the bulletin board."
    });
    restartNotice = McmpyUI.restartNotice({
      topbar: topbar,
      onRestart: function () { topbar.restart(); }
    });
    document.addEventListener("click", function (event) {
      var link = event.target.closest("a[data-nav-link]");
      if (link) {
        var actionOnLink = link.getAttribute("data-action");
        if (actionOnLink) {
          event.preventDefault();
          handleAction(actionOnLink, link);
        }
        return;
      }
      var actionNode = event.target.closest("[data-action]");
      if (actionNode) {
        if (!actionNode.disabled) handleAction(actionNode.getAttribute("data-action"), actionNode);
        return;
      }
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

    window.addEventListener("hashchange", function () {
      if (state && auth && auth.isAuthenticated()) onRoute();
    });
  }

  function onLeave() {
    stopStream();
    state = null;
    lastEventSeq = 0;
    ui.roomId = null;
    ui.loadedRoomId = null;
    ui.roomMessages = null;
    ui.roomLoading = false;
    ui.roomError = "";
    ui.messageQuery = "";
    $("view").innerHTML = "";
    if (restartNotice) restartNotice.hide();
  }

  function boot() {
    McmpyUI.enhance();
    bindEvents();
    auth = McmpyUI.authFlow({
      app: "#app",
      boot: { text: "Connecting to bulletin board" },
      errorText: "Could not reach the station",
      login: {
        brand: { app: "BBS" },
        eyebrow: "Protected station",
        title: "Sign in to continue",
        description: "Enter the shared web password configured in manager mode.",
        note: { label: "OPERATOR CONSOLE", text: "Accounts, rooms, moderation and policy for the direct-message bulletin board, served entirely by the device." }
      },
      onEnter: async function () {
        await loadInitialState();
        hydrateIcons($("app"));
      },
      onLeave: onLeave,
      onSession: function (session) {
        if (topbar) topbar.setSignOutVisible(!!(session && session.auth_required));
      }
    });
    auth.start();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
