(function () {
  "use strict";

  var PREFIX = "mcmpy-bots:v1:";
  var THEME_KEY = PREFIX + "theme";

  var state = null;
  var session = { auth_required: false, authenticated: true };

  var lastEventSeq = 0;
  var streamAbort = null;
  var streamRetry = null;
  var pollTimer = null;
  var streamGeneration = 0;

  var ui = {
    view: "bots",
    currentHash: "",
    draft: null,
    draftId: null,
    original: "",
    dirty: false,
    saving: false,
    sample: null,
    testResult: null,
    activityFilter: { q: "", channel: "", status: "all" }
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
    bots: '<rect x="4" y="5" width="16" height="11" rx="3"/><path d="M8 16v3l3-3"/><circle cx="9" cy="10.5" r="1"/><circle cx="15" cy="10.5" r="1"/>',
    hash: '<path d="M9 4L7 20M17 4l-2 16M4 9h17M3 15h17"/>',
    activity: '<path d="M3 12h4l2.5-6 5 12 2.5-6h4"/>',
    sliders: '<path d="M4 7h10M18 7h2M4 17h2M10 17h10"/><circle cx="16" cy="7" r="2"/><circle cx="8" cy="17" r="2"/>',
    exit: '<path d="M10 4H5v16h5M14 8l4 4-4 4M9 12h9"/>',
    user: '<circle cx="12" cy="8" r="3.5"/><path d="M5 20c0-3.5 2.5-5.5 7-5.5s7 2 7 5.5"/>',
    shield: '<path d="M12 3l7 3v6c0 4.5-3 7.5-7 9-4-1.5-7-4.5-7-9V6z"/><path d="M9 12l2 2 4-4"/>',
    logout: '<path d="M10 4H5v16h5M14 8l4 4-4 4M9 12h9"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    edit: '<path d="M4 20h4l10-10-4-4L4 16zM13 7l4 4"/>',
    trash: '<path d="M4 7h16M9 7V4h6v3M7 7l1 13h8l1-13M10 11v5M14 11v5"/>',
    up: '<path d="M12 19V6M6 12l6-6 6 6"/>',
    down: '<path d="M12 5v13M6 12l6 6 6-6"/>',
    play: '<path d="M8 5l11 7-11 7z"/>',
    pause: '<path d="M8 5v14M16 5v14"/>',
    trashall: '<path d="M4 7h16M9 7V4h6v3M7 7l1 13h8l1-13M10 11v5M14 11v5"/>',
    refresh: '<path d="M20 11a8 8 0 1 0-2 6M20 5v6h-6"/>',
    copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/>',
    key: '<circle cx="8" cy="15" r="4"/><path d="M11 12l8-8M16 7l2 2M18 5l2 2"/>',
    lock: '<rect x="5" y="10" width="14" height="10" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/>',
    broadcast: '<circle cx="12" cy="12" r="2"/><path d="M8.5 8.5a5 5 0 0 0 0 7M15.5 8.5a5 5 0 0 1 0 7M5.5 5.5a9 9 0 0 0 0 13M18.5 5.5a9 9 0 0 1 0 13"/>',
    wifi: '<path d="M4 9a13 13 0 0 1 16 0M7 12.5a8 8 0 0 1 10 0M10 16a3.5 3.5 0 0 1 4 0"/><circle cx="12" cy="19" r="0.7" fill="currentColor"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/>',
    alert: '<path d="M12 4l9 16H3z"/><path d="M12 10v4M12 17h.01"/>',
    check: '<path d="M5 12l4 4L19 6"/>',
    close: '<path d="M6 6l12 12M18 6L6 18"/>',
    spark: '<path d="M12 3l1.7 5.3L19 10l-5.3 1.7L12 17l-1.7-5.3L5 10l5.3-1.7z"/>'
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

  function utf8Bytes(text) {
    var value = String(text || "");
    if (window.TextEncoder) return new TextEncoder().encode(value).length;
    try { return unescape(encodeURIComponent(value)).length; } catch (e) { return value.length; }
  }

  function replyBudget(name) {
    return Math.max(1, 160 - utf8Bytes((String(name || "").trim() || "Bot") + ": "));
  }

  function formatAgo(epoch) {
    if (!epoch) return "No reply yet";
    var diff = Math.floor(Date.now() / 1000) - Number(epoch);
    if (diff < 0) diff = 0;
    if (diff < 5) return "Just now";
    if (diff < 60) return diff + "s ago";
    if (diff < 3600) return Math.floor(diff / 60) + "m ago";
    if (diff < 86400) return Math.floor(diff / 3600) + "h ago";
    return Math.floor(diff / 86400) + "d ago";
  }

  function formatWhen(epoch) {
    if (!epoch || Number(epoch) <= 0) return "Time unavailable";
    var date = new Date(Number(epoch) * 1000);
    try {
      return date.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" });
    } catch (e) {
      return date.toISOString().slice(0, 19).replace("T", " ");
    }
  }

  function formatInterval(seconds) {
    var n = Number(seconds || 0);
    if (!n) return "No minimum";
    if (n < 60) return n + " s minimum";
    if (n < 3600) return Math.round(n / 60) + " min minimum";
    return Math.round(n / 3600) + " h minimum";
  }

  function initialFor(name) {
    var text = String(name || "").trim();
    if (!text) return "?";
    try { return Array.from(text)[0].toUpperCase(); } catch (e) { return text.charAt(0).toUpperCase(); }
  }

  function avatarClass(id) {
    var sum = 0;
    var text = String(id || "");
    for (var i = 0; i < text.length; i++) sum += text.charCodeAt(i);
    var n = (sum % 5) + 1;
    return n === 1 ? "" : " av-" + n;
  }

  function botById(id) {
    if (!state) return null;
    for (var i = 0; i < state.bots.length; i++) {
      if (state.bots[i].id === id) return state.bots[i];
    }
    return null;
  }

  function clone(value) {
    return JSON.parse(JSON.stringify(value));
  }

  function ruleTempId() {
    return "r" + Date.now().toString(36) + Math.floor(Math.random() * 1296).toString(36);
  }

  function defaultRule() {
    return {
      id: ruleTempId(), name: "", enabled: true, channel: "", regex: "",
      sender_mode: "any", senders: [], reply: ""
    };
  }

  function scheduleTempId() {
    return "s" + Date.now().toString(36) + Math.floor(Math.random() * 1296).toString(36);
  }

  function defaultSchedule(channel) {
    return {
      id: scheduleTempId(), name: "", enabled: true, channel: channel || "",
      every_s: 3600, text: ""
    };
  }

  function cleanBotPayload(bot) {
    return {
      id: bot.id,
      name: bot.name,
      enabled: !!bot.enabled,
      channels: bot.channels.slice(),
      min_interval_s: bot.min_interval_s || 0,
      rules: bot.rules.map(function (rule) {
        return {
          id: rule.id, name: rule.name, enabled: !!rule.enabled, channel: rule.channel,
          regex: rule.regex, sender_mode: rule.sender_mode, senders: rule.senders || [],
          reply: rule.reply
        };
      }),
      schedules: (bot.schedules || []).map(function (sched) {
        return {
          id: sched.id, name: sched.name || "", enabled: !!sched.enabled,
          channel: sched.channel || "", every_s: sched.every_s || 3600,
          text: sched.text || ""
        };
      })
    };
  }

  function runtimeSchedule(botId, scheduleId) {
    var bot = botById(botId);
    if (!bot) return null;
    var schedules = bot.schedules || [];
    for (var i = 0; i < schedules.length; i++) {
      if (schedules[i].id === scheduleId) return schedules[i];
    }
    return null;
  }

  function findDraftSchedule(id) {
    if (!ui.draft) return null;
    var schedules = ui.draft.schedules || [];
    for (var i = 0; i < schedules.length; i++) {
      if (schedules[i].id === id) return schedules[i];
    }
    return null;
  }

  function formatScheduleWait(seconds) {
    var n = Math.max(0, Math.floor(Number(seconds || 0)));
    if (n >= 86400) return Math.floor(n / 86400) + "d " + Math.floor((n % 86400) / 3600) + "h";
    if (n >= 3600) return Math.floor(n / 3600) + "h " + Math.floor((n % 3600) / 60) + "m";
    if (n >= 60) return Math.floor(n / 60) + "m " + (n % 60) + "s";
    return n + "s";
  }

  function countRegexGroups(pattern) {
    var count = 0;
    var inClass = false;
    var i = 0;
    while (i < pattern.length) {
      var ch = pattern.charAt(i);
      if (ch === "\\") { i += 2; continue; }
      if (inClass) {
        if (ch === "]") inClass = false;
        i++;
        continue;
      }
      if (ch === "[") { inClass = true; i++; continue; }
      if (ch === "(") {
        if (pattern.charAt(i + 1) === "?") {
          if (pattern.slice(i, i + 4) === "(?P<") count++;
        } else {
          count++;
        }
      }
      i++;
    }
    return count;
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
    if (state) {
      // Keep state for a moment, but hide the app while signed out.
    }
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
      if (error.status === 401) {
        err.textContent = error.message || "Incorrect password";
        err.hidden = false;
      } else {
        err.textContent = error.message || "Could not reach the station";
        err.hidden = false;
      }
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
      state = data;
      lastEventSeq = data.event_seq || 0;
      updateChrome();
      renderRoute();
      connectStream();
      return data;
    });
  }

  function refreshState(options) {
    options = options || {};
    if (!state) return Promise.resolve();
    return api("/api/state").then(function (data) {
      var next = data;
      var changed = JSON.stringify(next) !== JSON.stringify(state);
      state = next;
      updateChrome();
      if (!ui.dirty || ui.view !== "bot-editor") {
        if (changed || options.force) renderRoute({ preserveFocus: options.preserveFocus });
      }
      return data;
    }).catch(function () {});
  }

  function applyState(data) {
    state = data;
    updateChrome();
  }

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

  // -- live stream ------------------------------------------------------------

  function stopStream() {
    streamGeneration++;
    if (streamAbort) {
      try { streamAbort.abort(); } catch (e) {}
      streamAbort = null;
    }
    if (streamRetry) { clearTimeout(streamRetry); streamRetry = null; }
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
  }

  function startPolling() {
    if (pollTimer) return;
    setConnection("polling", "Polling");
    pollTimer = setInterval(function () {
      if (!state || !session.authenticated) return;
      refreshState({ preserveFocus: true }).catch(function () {
        setConnection("offline", "Offline");
      });
    }, 3000);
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
    var eventType = "message";
    var dataLines = [];
    var id = null;
    for (var i = 0; i < lines.length; i++) {
      var line = lines[i];
      if (!line || line.charAt(0) === ":") continue;
      if (line.indexOf("event:") === 0) eventType = line.slice(6).trim();
      else if (line.indexOf("data:") === 0) dataLines.push(line.slice(5).trim());
      else if (line.indexOf("id:") === 0) id = line.slice(3).trim();
    }
    if (id !== null && id !== "") {
      var n = parseInt(id, 10);
      if (!isNaN(n) && n > lastEventSeq) lastEventSeq = n;
    }
    if (!dataLines.length) return;
    var payload = null;
    try { payload = JSON.parse(dataLines.join("\n")); } catch (e) { return; }
    applyStreamEvent(eventType, payload);
  }

  function applyStreamEvent(type, payload) {
    if (!state) return;
    if (type === "activity") {
      var entry = payload.entry;
      var stats = payload.stats;
      if (stats) state.stats = stats;
      if (entry) {
        var exists = false;
        for (var i = 0; i < state.activity.length; i++) {
          if (state.activity[i].seq === entry.seq) { exists = true; break; }
        }
        if (!exists) {
          state.activity.push(entry);
          var cap = (state.limits && state.limits.max_activity) || 50;
          while (state.activity.length > cap) state.activity.shift();
        }
      }
      updateChrome();
      if (ui.view === "activity" && !$("appDialog").open) renderActivity(true);
      else if (ui.view === "bots" && !$("appDialog").open) renderRoute({ preserveFocus: true });
    } else if (type === "config") {
      refreshState({ preserveFocus: true });
    } else if (type === "activity_cleared") {
      state.activity = [];
      if (ui.view === "activity" && !$("appDialog").open) renderActivity(true);
    }
  }

  // -- chrome -----------------------------------------------------------------

  function updateChrome() {
    if (!state) return;
    $("navBotCount").textContent = String(state.bots.length);
    $("navChannelCount").textContent = String(state.channels.length);
    $("sideStationLabel").textContent = state.station.name || "Bots station";
    var openChip = $("openChip");
    openChip.hidden = !state.open_access;
    var pauseChip = $("pauseChip");
    pauseChip.classList.toggle("paused", !!state.paused);
    $("pauseChipLabel").textContent = state.paused ? "Replies paused" : "Replies active";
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
    var hash = location.hash || "#/bots";
    if (hash.charAt(0) !== "#") hash = "#" + hash;
    var parts = hash.slice(2).split("/").filter(function (p) { return p.length; });
    if (!parts.length) return { hash: "#/bots", view: "bots" };
    if (parts[0] === "bots" && parts.length === 1) return { hash: "#/bots", view: "bots" };
    if (parts[0] === "bots" && parts.length >= 2) return { hash: "#/bots/" + parts[1], view: "bot-editor", id: parts[1] };
    if (parts[0] === "channels") return { hash: "#/channels", view: "channels" };
    if (parts[0] === "activity") return { hash: "#/activity", view: "activity" };
    if (parts[0] === "settings") return { hash: "#/settings", view: "settings" };
    return { hash: "#/bots", view: "bots" };
  }

  function navigate(hash) {
    if (ui.dirty && hash !== ui.currentHash) {
      if (!window.confirm("Discard unsaved bot changes?")) return;
      ui.dirty = false;
      ui.draft = null;
      ui.original = "";
    }
    location.hash = hash;
  }

  function setupEditor(botId) {
    if (botId === "new") {
      ui.draft = {
        id: null, name: "", enabled: true, channels: [], min_interval_s: 0,
        rules: [defaultRule()], schedules: []
      };
      ui.draftId = "new";
    } else {
      var bot = botById(botId);
      if (!bot) {
        toast("That bot no longer exists", "error");
        location.hash = "#/bots";
        return false;
      }
      ui.draft = cleanBotPayload(bot);
      ui.draftId = botId;
    }
    ui.original = JSON.stringify(ui.draft);
    ui.dirty = false;
    ui.testResult = null;
    if (!ui.sample || !ui.draft.channels.length || ui.draft.channels.indexOf(ui.sample.channel) < 0) {
      ui.sample = {
        channel: ui.draft.channels[0] || "", sender: "Alice", text: "",
        hops: 2, path: "A4 C2"
      };
    }
    return true;
  }

  function onRoute(force) {
    var route = currentRoute();
    var leavingDirty = ui.dirty && route.hash !== ui.currentHash &&
      !(route.view === "bot-editor" && route.id === ui.draftId);
    if (leavingDirty) {
      if (!window.confirm("Discard unsaved bot changes?")) {
        var back = ui.currentHash || "#/bots";
        if (location.hash === back) {
          renderRoute();
        } else {
          location.hash = back;
        }
        return;
      }
      ui.dirty = false;
      ui.draft = null;
      ui.original = "";
      ui.draftId = null;
    }
    if (route.view === "bot-editor") {
      if (force || !ui.draft || ui.draftId !== route.id) {
        if (!setupEditor(route.id)) return;
      }
    }
    ui.currentHash = route.hash;
    ui.view = route.view;
    renderRoute();
  }

  function renderRoute(options) {
    options = options || {};
    var route = currentRoute();
    if (route.view === "bot-editor" && (!ui.draft || ui.draftId !== route.id)) {
      if (!setupEditor(route.id)) return;
    }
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
    if (route.view === "bots") renderBotsView();
    else if (route.view === "bot-editor") renderBotEditor();
    else if (route.view === "channels") renderChannelsView();
    else if (route.view === "activity") renderActivity();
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
  }

  function setActiveNav(route) {
    var active = route.view === "bot-editor" ? "bots" : route.view;
    var items = document.querySelectorAll("[data-nav]");
    for (var i = 0; i < items.length; i++) {
      items[i].classList.toggle("active", items[i].getAttribute("data-nav") === active);
    }
    var crumb = "Bots";
    if (route.view === "channels") crumb = "Channels";
    else if (route.view === "activity") crumb = "Activity";
    else if (route.view === "settings") crumb = "Settings";
    else if (route.view === "bot-editor") crumb = route.id === "new" ? "New bot" : "Edit bot";
    $("topbarCrumb").textContent = crumb;
    document.title = crumb === "Bots" ? "mcmpy Bots" : crumb + " | mcmpy Bots";
  }

  // -- bots list --------------------------------------------------------------

  function renderBotsView() {
    var view = $("view");
    var bots = state.bots;
    var channels = state.channels;
    var activeBots = bots.filter(function (b) { return b.enabled; }).length;
    var enabledRules = 0;
    bots.forEach(function (bot) {
      bot.rules.forEach(function (rule) { if (rule.enabled) enabledRules++; });
    });
    var canCreate = bots.length < state.limits.max_bots;
    var html = '<div class="page-head"><div><span class="eyebrow">Channel responders</span><h1>Bots</h1>' +
      '<p class="sub">Named responders listen on channel traffic and answer with their own sender name. Each bot has its own rules, replies and channels.</p></div>' +
      '<div class="page-actions"><button type="button" class="btn primary" data-action="new-bot"' + (canCreate ? "" : " disabled") + '>' + icon("plus") + 'New bot</button></div></div>';

    if (channels.length === 0) {
      html += '<div class="banner warn">' + icon("alert") + '<div class="banner-body"><strong>No channels yet</strong><span>Add a hashtag or private channel before creating a bot. Channels live on the shared Bots station and are separate from other apps.</span></div><button type="button" class="btn small" data-action="open-channels">Add a channel</button></div>';
    }
    if (state.config_errors && state.config_errors.length) {
      html += '<div class="banner warn">' + icon("alert") + '<div class="banner-body"><strong>Some saved configuration was skipped</strong>' +
        state.config_errors.map(function (e) { return "<span>" + esc(e) + "</span>"; }).join("") + '</div></div>';
    }

    html += '<div class="stats-band">' +
      statCard("Active bots", activeBots, bots.length + " configured") +
      statCard("Listening channels", channels.length, "Shared station channel keys") +
      statCard("Replies since boot", state.stats.replies, state.paused ? "All replies paused" : "Live on selected channels") +
      statCard("Messages observed", state.stats.observed, "This boot only") +
      '</div>';

    if (!bots.length) {
      html += '<div class="empty-state"><div class="empty-icon">' + icon("bots") + '</div><h3>No bots yet</h3>' +
        '<p>Create a named bot, choose one or more channels and add a matching rule. Replies appear under the bot name, never the shared station name.</p>' +
        (channels.length
          ? '<button type="button" class="btn primary" data-action="new-bot">' + icon("plus") + 'Create first bot</button>'
          : '<button type="button" class="btn primary" data-action="open-channels">' + icon("hash") + 'Add a channel first</button>') +
        '</div>';
    } else {
      html += '<div class="bot-grid">';
      bots.forEach(function (bot) {
        var activeRuleCount = bot.rules.filter(function (r) { return r.enabled; }).length;
        html += '<article class="bot-card' + (bot.enabled ? "" : " disabled") + '">' +
          '<div class="bot-card-top"><span class="avatar' + avatarClass(bot.id) + '">' + esc(initialFor(bot.name)) + '</span>' +
          '<div><div class="bot-name-row"><span class="bot-name">' + esc(bot.name) + '</span>' +
          (bot.enabled ? '' : '<span class="badge">Disabled</span>') + '</div>' +
          '<div class="bot-meta">' + bot.rules.length + ' rule' + (bot.rules.length === 1 ? '' : 's') +
          ((bot.schedules || []).length ? ' / ' + bot.schedules.length + ' scheduled' : '') +
          ' / ' + formatInterval(bot.min_interval_s) + '</div></div>' +
          '<label class="switch" title="Enable or disable bot"><input type="checkbox" data-bot-toggle="' + attr(bot.id) + '"' + (bot.enabled ? " checked" : "") + '><span class="track"></span></label></div>' +
          '<button type="button" class="bot-card-main" data-action="open-bot" data-bot-id="' + attr(bot.id) + '">' +
          '<div class="chip-row">' + channelChips(bot.channels) + '</div>' +
          '<div class="bot-facts">' +
          '<div class="bot-fact"><span>Active rules</span><strong>' + activeRuleCount + ' of ' + bot.rules.length + '</strong></div>' +
          '<div class="bot-fact"><span>Last reply</span><strong>' + esc(formatAgo(bot.last_reply_at)) + '</strong></div>' +
          '</div></button>' +
          '<div class="bot-card-actions"><button type="button" class="btn small secondary" data-action="open-bot" data-bot-id="' + attr(bot.id) + '">' + icon("edit") + 'Edit bot</button></div>' +
          '</article>';
      });
      html += '</div>';
    }
    view.innerHTML = html;
  }

  function statCard(label, value, note) {
    return '<div class="stat-card"><div class="eyebrow">' + esc(label) + '</div><div class="stat-value">' + esc(value) + '</div><div class="stat-note">' + esc(note) + '</div></div>';
  }

  function channelChips(names) {
    if (!names || !names.length) return '<span class="badge">No channel</span>';
    return names.map(function (name) {
      var priv = String(name).charAt(0) !== "#";
      return '<span class="channel-chip' + (priv ? " private" : "") + '">' + esc(name) + '</span>';
    }).join("");
  }

  // -- bot editor -------------------------------------------------------------

  function renderBotEditor() {
    var draft = ui.draft;
    if (!draft) return;
    var view = $("view");
    var isNew = !draft.id;
    var channels = state.channels;
    var rules = draft.rules;
    var canAddRule = rules.length < state.limits.max_rules_per_bot &&
      totalOtherRules(draft.id) + rules.length < state.limits.max_rules_total;
    var html = '<div class="page-crumb"><a href="#/bots" data-nav-link>Bots</a><span>/</span><span>' + esc(draft.name || (isNew ? "New bot" : "Bot")) + '</span></div>' +
      '<div class="editor-head"><div><span class="eyebrow">' + (isNew ? "New responder" : "Responder editor") + '</span>' +
      '<div class="editor-title-row"><h1 class="editor-title js-bot-title">' + esc(draft.name || "New bot") + '</h1>' +
      '<span class="badge ' + (draft.enabled ? "ok" : "") + '">' + (draft.enabled ? "Enabled" : "Disabled") + '</span></div>' +
      '<p class="sub">Replies are sent as <strong>' + esc(draft.name || "Bot name") + ':</strong> on the selected channels. The shared station identity is never used as the sender.</p></div>' +
      '<div class="page-actions">' + (isNew ? "" : '<button type="button" class="btn danger small" data-action="delete-bot">' + icon("trash") + 'Delete bot</button>') +
      '<button type="button" class="btn secondary small" data-action="back-bots">Back to bots</button></div></div>';

    html += '<div class="editor-layout"><div class="editor-main">';
    html += '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">Identity and listening</h2><p class="panel-sub">Choose the bot name shown on the wire, where it listens and how often it may reply.</p></div></div>' +
      '<div class="panel-body"><div class="form-grid">' +
      '<div class="field"><label for="botName">Bot name</label><input id="botName" class="input" data-bot-field="name" maxlength="31" value="' + attr(draft.name) + '" placeholder="WeatherBot" autocomplete="off">' +
      '<span class="field-help">Sent as the channel sender name. Unique, no colon, up to 31 bytes.</span>' +
      '<span class="budget-hint js-budget">Reply budget: ' + replyBudget(draft.name) + ' bytes after the name prefix.</span></div>' +
      '<div class="field"><label for="botInterval">Minimum reply interval (seconds)</label><input id="botInterval" class="input" type="number" min="0" max="' + state.limits.min_interval_max_s + '" step="1" data-bot-field="min_interval_s" value="' + attr(draft.min_interval_s) + '">' +
      '<span class="field-help">Minimum spacing between this bot\'s replies across all its channels. 0 allows every match.</span></div>' +
      '</div>' +
      '<div class="field" style="margin-top:16px"><span class="field-label">Channels this bot listens on</span>' +
      (channels.length
        ? '<div class="channel-picker">' + channels.map(function (ch) {
            var checked = draft.channels.indexOf(ch.name) >= 0;
            var priv = ch.kind === "private";
            return '<label class="check-chip"><input type="checkbox" data-bot-channel="' + attr(ch.name) + '"' + (checked ? " checked" : "") + '><span>' + esc(ch.name) + (priv ? " / key" : " / hashtag") + '</span></label>';
          }).join("") + '</div>'
        : '<div class="banner warn">' + icon("alert") + '<div class="banner-body"><span>No channels exist on this station yet.</span></div><button type="button" class="btn small" data-action="open-channels">Add channel</button></div>') +
      '<span class="field-help">Hashtag and private channels can be mixed. Only messages decrypted on these channels reach this bot.</span></div>' +
      '<div class="switch-label" style="margin-top:14px"><div><strong>Bot enabled</strong><span>Disabled bots keep their rules and channels but never reply.</span></div>' +
      '<label class="switch"><input type="checkbox" data-bot-field="enabled"' + (draft.enabled ? " checked" : "") + '><span class="track"></span></label></div>' +
      '</div></section>';

    html += '<section><div class="section-title"><div><h2>Rules</h2><p>Evaluated top to bottom. The first matching enabled rule owns the response; if it cannot reply, lower rules do not run.</p></div>' +
      '<button type="button" class="btn secondary small" data-action="add-rule"' + (canAddRule ? "" : " disabled") + '>' + icon("plus") + 'Add rule</button></div>';
    if (rules.length) {
      html += '<div class="rules-list">';
      rules.forEach(function (rule, index) {
        html += renderRuleCard(rule, index, rules.length);
      });
      html += '</div>';
    } else {
      html += '<div class="rule-empty">No rules yet. Add a rule to teach this bot what to answer.</div>';
    }
    html += '</section>';

    var schedules = draft.schedules || [];
    var canAddSchedule = schedules.length < state.limits.max_schedules_per_bot &&
      totalOtherSchedules(draft.id) + schedules.length < state.limits.max_schedules_total;
    html += '<section><div class="section-title"><div><h2>Scheduled posts</h2><p>Periodic messages sent as this bot on a selected channel. The first post happens one interval after saving; missed intervals are skipped.</p></div>' +
      '<button type="button" class="btn secondary small" data-action="add-schedule"' + (canAddSchedule ? "" : " disabled") + '>' + icon("plus") + 'Add scheduled post</button></div>';
    if (schedules.length) {
      html += '<div class="rules-list">';
      schedules.forEach(function (sched, index) {
        html += renderScheduleCard(sched, index);
      });
      html += '</div>';
    } else {
      html += '<div class="rule-empty">No scheduled posts. Add one to make this bot speak on a timer.</div>';
    }
    html += '</section>';

    html += '<div class="save-bar' + (ui.dirty ? "" : " hidden") + '" id="saveBar"><div class="save-note"><strong>Unsaved changes</strong> on this bot</div>' +
      '<div class="save-actions"><button type="button" class="btn secondary" data-action="discard-bot">Discard</button>' +
      '<button type="button" class="btn primary" data-action="save-bot" id="saveBotBtn">' + (isNew ? "Create bot" : "Save bot") + '</button></div></div>';
    html += '</div>';

    html += '<aside class="editor-side">' + renderPreviewPanel() + '</aside></div>';
    view.innerHTML = html;
  }

  function totalOtherRules(botId) {
    var total = 0;
    for (var i = 0; i < state.bots.length; i++) {
      if (state.bots[i].id !== botId) total += state.bots[i].rules.length;
    }
    return total;
  }

  function totalOtherSchedules(botId) {
    var total = 0;
    for (var i = 0; i < state.bots.length; i++) {
      if (state.bots[i].id !== botId) total += (state.bots[i].schedules || []).length;
    }
    return total;
  }

  function renderScheduleCard(sched, index) {
    var channelOptions = option("", "Select channel", !sched.channel);
    ui.draft.channels.forEach(function (name) {
      channelOptions += option(name, name, sched.channel === name);
    });
    var tokens = (state.schedule_tokens || []).map(function (item) {
      return '<button type="button" class="token-chip fact" data-action="insert-schedule-token" data-token="' + attr(item.token) + '" title="' + attr(item.label || item.token) + '">{' + esc(item.token) + '}</button>';
    }).join("");
    var runtime = ui.draft.id ? runtimeSchedule(ui.draft.id, sched.id) : null;
    var nextText = runtime && runtime.next_run_in_s !== null && runtime.next_run_in_s !== undefined
      ? "Next in " + formatScheduleWait(runtime.next_run_in_s)
      : "Next run starts after saving";
    var lastText = runtime && runtime.last_sent_at ? "Last sent " + formatWhen(runtime.last_sent_at) : "";
    return '<article class="rule-card' + (sched.enabled ? "" : " rule-disabled") + '" data-schedule="' + attr(sched.id) + '">' +
      '<div class="rule-head"><span class="rule-index">' + (index + 1) + '</span>' +
      '<input class="rule-title-input" data-schedule-field="name" maxlength="40" value="' + attr(sched.name) + '" placeholder="Schedule name" autocomplete="off" aria-label="Schedule name">' +
      '<div class="rule-actions">' +
      '<label class="switch" title="Enable or disable schedule"><input type="checkbox" data-schedule-field="enabled"' + (sched.enabled ? " checked" : "") + '><span class="track"></span></label>' +
      '<button type="button" class="btn icon ghost" data-action="send-schedule" title="Send now"' + (ui.draft.id ? "" : " disabled") + '>' + icon("play") + '</button>' +
      '<button type="button" class="btn icon ghost" data-action="remove-schedule" title="Remove schedule">' + icon("trash") + '</button>' +
      '</div></div>' +
      '<div class="rule-body">' +
      '<div class="rule-row">' +
      '<div class="field"><label>Post channel</label><select class="input" data-schedule-field="channel">' + channelOptions + '</select></div>' +
      '<div class="field"><label>Every (seconds)</label><input class="input" type="number" min="' + state.limits.schedule_min_s + '" max="' + state.limits.schedule_max_s + '" step="1" data-schedule-field="every_s" value="' + attr(sched.every_s) + '"></div>' +
      '</div>' +
      '<div class="field"><div class="rule-reply-head"><label>Post text</label><span class="budget-hint">Up to ' + replyBudget(ui.draft.name) + ' bytes</span></div>' +
      '<div class="token-wrap">' + tokens + '</div>' +
      '<textarea class="input" rows="3" data-schedule-field="text" maxlength="' + state.limits.max_reply_template + '" placeholder="Good morning from the hilltop at {time}">' + esc(sched.text) + '</textarea>' +
      '<span class="field-help">Tokens: {time}, {date}, {uptime}, {battery}. Use {{ and }} for literal braces. Posts over the wire limit are skipped, never truncated.</span>' +
      '<span class="field-help">' + esc(nextText) + (lastText ? " / " + esc(lastText) : "") + '</span></div>' +
      '</div></article>';
  }

  function option(value, label, selected) {
    return '<option value="' + attr(value) + '"' + (selected ? " selected" : "") + '>' + esc(label) + '</option>';
  }

  function renderRuleCard(rule, index, count) {
    var channelOptions = option("", "Any channel this bot listens on", !rule.channel);
    ui.draft.channels.forEach(function (name) {
      channelOptions += option(name, name, rule.channel === name);
    });
    var senderModeOptions = option("any", "Anyone", rule.sender_mode === "any") +
      option("only", "Only these exact names", rule.sender_mode === "only");
    var tokens = ruleTokenHtml(rule);
    return '<article class="rule-card' + (rule.enabled ? "" : " rule-disabled") + '" data-rule="' + attr(rule.id) + '">' +
      '<div class="rule-head"><span class="rule-index">' + (index + 1) + '</span>' +
      '<input class="rule-title-input" data-rule-field="name" maxlength="40" value="' + attr(rule.name) + '" placeholder="Rule name" autocomplete="off" aria-label="Rule name">' +
      '<div class="rule-actions">' +
      '<button type="button" class="btn icon ghost" data-action="move-rule-up" title="Move rule up"' + (index === 0 ? " disabled" : "") + '>' + icon("up") + '</button>' +
      '<button type="button" class="btn icon ghost" data-action="move-rule-down" title="Move rule down"' + (index === count - 1 ? " disabled" : "") + '>' + icon("down") + '</button>' +
      '<label class="switch" title="Enable or disable rule"><input type="checkbox" data-rule-field="enabled"' + (rule.enabled ? " checked" : "") + '><span class="track"></span></label>' +
      '<button type="button" class="btn icon ghost" data-action="remove-rule" title="Remove rule"' + (count <= 1 ? " disabled" : "") + '>' + icon("trash") + '</button>' +
      '</div></div>' +
      '<div class="rule-body">' +
      '<div class="rule-row">' +
      '<div class="field"><label>Match channel</label><select class="input" data-rule-field="channel">' + channelOptions + '</select></div>' +
      '<div class="field"><label>Senders</label><select class="input" data-rule-field="sender_mode">' + senderModeOptions + '</select></div>' +
      '</div>' +
      '<div class="field js-senders-field"' + (rule.sender_mode === "only" ? "" : " hidden") + '><label>Exact sender names</label>' +
      '<input class="input" data-rule-field="senders_text" value="' + attr((rule.senders || []).join(", ")) + '" placeholder="Alice, Bob" autocomplete="off">' +
      '<span class="field-help">Comma separated, case-sensitive display names. Channel names are not authenticated, so treat sender filters as a convenience, not proof of identity.</span></div>' +
      '<div class="field"><label>Message matches regex</label><input class="input mono" data-rule-field="regex" value="' + attr(rule.regex) + '" maxlength="' + state.limits.max_regex_len + '" placeholder="^weather (.+)$" autocomplete="off" spellcheck="false">' +
      '<span class="field-help">Case-sensitive regular expression search over the message body. Parentheses create numbered captures for the reply. Empty never matches.</span></div>' +
      '<div class="field"><div class="rule-reply-head"><label>Reply text</label><span class="budget-hint js-reply-budget">Up to ' + replyBudget(ui.draft.name) + ' bytes</span></div>' +
      '<div class="token-wrap js-rule-tokens">' + tokens + '</div>' +
      '<textarea class="input" rows="3" data-rule-field="reply" maxlength="' + state.limits.max_reply_template + '" placeholder="Thanks {sender}, got {1}">' + esc(rule.reply) + '</textarea>' +
      '<span class="field-help">Insert tokens with the chips or type them. Use {{ and }} for literal braces. Replies over the wire limit are skipped, never truncated.</span></div>' +
      '</div></article>';
  }

  function ruleTokenHtml(rule) {
    var chips = [];
    chips.push('<button type="button" class="token-chip" data-action="insert-token" data-token="match" title="The whole regex match">{match}</button>');
    var groups = Math.min(9, countRegexGroups(rule.regex || ""));
    for (var n = 1; n <= groups; n++) {
      chips.push('<button type="button" class="token-chip" data-action="insert-token" data-token="' + n + '" title="Capture group ' + n + '">{' + n + '}</button>');
    }
    (state.reply_tokens || []).forEach(function (item) {
      if (item.token === "match") return;
      chips.push('<button type="button" class="token-chip fact" data-action="insert-token" data-token="' + attr(item.token) + '" title="' + attr(item.hint || item.label) + '">{' + esc(item.token) + '}</button>');
    });
    return chips.join("");
  }

  function renderPreviewPanel() {
    var draft = ui.draft;
    var sample = ui.sample || {};
    var channelOptions = "";
    if (draft.channels.length) {
      draft.channels.forEach(function (name) {
        channelOptions += option(name, name, sample.channel === name);
      });
      if (draft.channels.indexOf(sample.channel) < 0) {
        sample.channel = draft.channels[0];
      }
    } else {
      channelOptions = '<option value="">No channel selected</option>';
    }
    return '<section class="panel preview-panel"><div class="panel-head"><div><h2 class="panel-title">Try it on this station</h2><p class="panel-sub">Uses the device regex engine and reply renderer on your unsaved draft. No message is transmitted.</p></div>' + icon("spark") + '</div>' +
      '<div class="panel-body">' +
      '<div class="form-grid">' +
      '<div class="field"><label for="sampleSender">Sender</label><input id="sampleSender" class="input" data-sample-field="sender" maxlength="31" value="' + attr(sample.sender) + '" placeholder="Alice"></div>' +
      '<div class="field"><label for="sampleChannel">Sample channel</label><select id="sampleChannel" class="input" data-sample-field="channel"' + (draft.channels.length ? "" : " disabled") + '>' + channelOptions + '</select></div>' +
      '</div>' +
      '<div class="field"><label for="sampleText">Message body</label><textarea id="sampleText" class="input" rows="3" data-sample-field="text" placeholder="weather mars">' + esc(sample.text) + '</textarea></div>' +
      '<button type="button" class="btn primary wide" data-action="test-bot" id="testBotBtn">' + icon("play") + 'Test message</button>' +
      '<details class="sample-details"><summary>Sample packet details</summary><div class="form-grid cols-2">' +
      '<div class="field"><label>Hops</label><input class="input" type="number" min="0" max="63" data-sample-field="hops" value="' + attr(sample.hops) + '"></div>' +
      '<div class="field"><label>Path tokens</label><input class="input mono" data-sample-field="path" maxlength="191" value="' + attr(sample.path) + '" placeholder="A4 C2"></div>' +
      '</div></details>' +
      '<div id="testResult">' + renderTestResultHtml() + '</div>' +
      '</div><div class="panel-foot">Replies are sent as <strong>' + esc(draft.name || "Bot name") + ':</strong> with up to ' + replyBudget(draft.name) + ' bytes after the prefix.</div></section>';
  }

  function replyBubble(botName, text, extraClass) {
    return '<div class="reply-bubble' + (extraClass ? " " + extraClass : "") + '"><span class="reply-sender">' + esc(botName) + ':</span>' + esc(text) + '</div>';
  }

  function renderTestResultHtml() {
    var result = ui.testResult;
    if (!result) return '<div class="preview-empty">Send a sample message through the draft rules. The result appears here without touching the radio.</div>';
    if (result.status === "no_match") {
      return '<div class="preview-meta"><span class="badge">No match</span><span>No enabled rule matched this sample on the bot\'s channels.</span></div>';
    }
    var badgeClass = result.status === "would_reply" ? "ok" : result.status === "too_long" ? "danger" : result.status === "source_unavailable" ? "warn" : "danger";
    var label = result.status === "would_reply" ? "Would reply" : result.status === "too_long" ? "Reply too long" : result.status === "source_unavailable" ? "Missing value" : "Error";
    var html = '<div class="outcome-status"><span class="badge ' + badgeClass + '">' + esc(label) + '</span>' +
      (result.rule_name || result.rule_id ? '<span>' + esc(result.rule_name || result.rule_id) + '</span>' : '') + '</div>';
    if (result.error) html += '<div class="outcome-error">' + esc(result.error) + '</div>';
    if (result.reply !== null && result.reply !== undefined) {
      html += replyBubble(ui.draft.name || "Bot", result.reply, result.status === "too_long" ? "static" : "");
    }
    if (result.captures && result.captures.length) {
      html += '<div class="capture-row">' + result.captures.map(function (value, i) {
        return '<span class="badge mono">' + (i + 1) + ': ' + esc(value === null || value === undefined ? "unset" : value) + '</span>';
      }).join("") + '</div>';
    }
    if (result.bytes !== null && result.bytes !== undefined) {
      html += '<div class="preview-meta"><span>' + result.bytes + ' / ' + result.limit + ' bytes</span>' +
        (result.channel ? '<span>/ ' + esc(result.channel) + '</span>' : '') + '</div>';
    }
    return html;
  }

  function updateTestResult() {
    var node = $("testResult");
    if (node) node.innerHTML = renderTestResultHtml();
  }

  function updateEditorHints() {
    if (!ui.draft) return;
    var name = ui.draft.name || "";
    var title = document.querySelector(".js-bot-title");
    if (title) title.textContent = name || "New bot";
    var budget = replyBudget(name);
    var nodes = document.querySelectorAll(".js-budget");
    for (var i = 0; i < nodes.length; i++) {
      nodes[i].textContent = "Reply budget: " + budget + " bytes after the name prefix.";
    }
    var replyBudgets = document.querySelectorAll(".js-reply-budget");
    for (var j = 0; j < replyBudgets.length; j++) {
      replyBudgets[j].textContent = "Up to " + budget + " bytes";
    }
    var foot = document.querySelector(".preview-panel .panel-foot");
    if (foot) {
      foot.innerHTML = "Replies are sent as <strong>" + esc(name || "Bot name") + ':</strong> with up to ' + budget + " bytes after the prefix.";
    }
  }

  function findDraftRule(id) {
    if (!ui.draft) return null;
    for (var i = 0; i < ui.draft.rules.length; i++) {
      if (ui.draft.rules[i].id === id) return ui.draft.rules[i];
    }
    return null;
  }

  function markDirty() {
    if (!ui.draft) return;
    ui.dirty = JSON.stringify(ui.draft) !== ui.original;
    var bar = $("saveBar");
    if (bar) bar.classList.toggle("hidden", !ui.dirty);
  }

  function parseNumberField(value, integer) {
    var text = String(value == null ? "" : value).trim();
    if (!text) return null;
    var n = integer ? parseInt(text, 10) : parseFloat(text);
    if (isNaN(n)) return null;
    return n;
  }

  function onEditorInput(event) {
    var target = event.target;
    if (!target || !target.getAttribute) return;

    if (target.hasAttribute("data-bot-toggle")) {
      toggleBot(target.getAttribute("data-bot-toggle"), !!target.checked);
      return;
    }

    if (target.hasAttribute("data-activity-filter")) {
      var filterKey = target.getAttribute("data-activity-filter");
      ui.activityFilter[filterKey] = target.value;
      renderActivity(true);
      return;
    }

    if (!ui.draft) return;

    if (target.hasAttribute("data-bot-field")) {
      var field = target.getAttribute("data-bot-field");
      if (field === "name") {
        ui.draft.name = target.value;
      } else if (field === "min_interval_s") {
        ui.draft.min_interval_s = parseNumberField(target.value, true) || 0;
      } else if (field === "enabled") {
        ui.draft.enabled = !!target.checked;
        var badge = document.querySelector(".editor-title-row .badge");
        if (badge) {
          badge.textContent = ui.draft.enabled ? "Enabled" : "Disabled";
          badge.className = "badge " + (ui.draft.enabled ? "ok" : "");
        }
      }
      updateEditorHints();
      markDirty();
      return;
    }

    if (target.hasAttribute("data-bot-channel")) {
      var selected = [];
      var boxes = document.querySelectorAll("[data-bot-channel]");
      for (var i = 0; i < boxes.length; i++) {
        if (boxes[i].checked) selected.push(boxes[i].getAttribute("data-bot-channel"));
      }
      ui.draft.channels = selected;
      for (var r = 0; r < ui.draft.rules.length; r++) {
        if (ui.draft.rules[r].channel && selected.indexOf(ui.draft.rules[r].channel) < 0) {
          ui.draft.rules[r].channel = "";
        }
      }
      for (var sIdx = 0; sIdx < (ui.draft.schedules || []).length; sIdx++) {
        if (ui.draft.schedules[sIdx].channel && selected.indexOf(ui.draft.schedules[sIdx].channel) < 0) {
          ui.draft.schedules[sIdx].channel = "";
        }
      }
      if (selected.indexOf(ui.sample.channel) < 0) ui.sample.channel = selected[0] || "";
      ui.testResult = null;
      renderBotEditor();
      hydrateIcons($("view"));
      markDirty();
      return;
    }

    if (target.hasAttribute("data-rule-field")) {
      var card = target.closest("[data-rule]");
      var rule = card ? findDraftRule(card.getAttribute("data-rule")) : null;
      if (!rule) return;
      var ruleField = target.getAttribute("data-rule-field");
      if (ruleField === "name") rule.name = target.value;
      else if (ruleField === "enabled") {
        rule.enabled = !!target.checked;
        card.classList.toggle("rule-disabled", !rule.enabled);
      } else if (ruleField === "channel") rule.channel = target.value;
      else if (ruleField === "sender_mode") {
        rule.sender_mode = target.value;
        var senderField = card.querySelector(".js-senders-field");
        if (senderField) senderField.hidden = rule.sender_mode !== "only";
      } else if (ruleField === "senders_text") {
        rule.senders = target.value.split(",").map(function (s) { return s.trim(); }).filter(function (s) { return s.length; });
      } else if (ruleField === "regex") {
        rule.regex = target.value;
        var tokenWrap = card.querySelector(".js-rule-tokens");
        if (tokenWrap) tokenWrap.innerHTML = ruleTokenHtml(rule);
      } else if (ruleField === "reply") rule.reply = target.value;
      markDirty();
      return;
    }

    if (target.hasAttribute("data-schedule-field")) {
      var schedCard = target.closest("[data-schedule]");
      var sched = schedCard ? findDraftSchedule(schedCard.getAttribute("data-schedule")) : null;
      if (!sched) return;
      var schedField = target.getAttribute("data-schedule-field");
      if (schedField === "name") sched.name = target.value;
      else if (schedField === "enabled") {
        sched.enabled = !!target.checked;
        schedCard.classList.toggle("rule-disabled", !sched.enabled);
      } else if (schedField === "channel") sched.channel = target.value;
      else if (schedField === "every_s") sched.every_s = parseNumberField(target.value, true) || 0;
      else if (schedField === "text") sched.text = target.value;
      markDirty();
      return;
    }

    if (target.hasAttribute("data-sample-field")) {
      var sampleField = target.getAttribute("data-sample-field");
      if (sampleField === "channel" || sampleField === "sender" || sampleField === "text" || sampleField === "path") {
        ui.sample[sampleField] = target.value;
      } else if (sampleField === "hops") ui.sample.hops = parseNumberField(target.value, true);
      return;
    }
  }

  function insertToken(tokenValue) {
    if (!ui.draft) return;
    var ruleId = ui.activeRuleId;
    if (!ruleId) return;
    var rule = findDraftRule(ruleId);
    if (!rule) return;
    var card = document.querySelector('.rule-card[data-rule="' + ruleId.replace(/"/g, '\\"') + '"]');
    if (!card) return;
    var area = card.querySelector('[data-rule-field="reply"]');
    if (!area) return;
    var text = "{" + tokenValue + "}";
    var start = area.selectionStart == null ? area.value.length : area.selectionStart;
    var end = area.selectionEnd == null ? start : area.selectionEnd;
    area.value = area.value.slice(0, start) + text + area.value.slice(end);
    var caret = start + text.length;
    area.focus();
    try { area.setSelectionRange(caret, caret); } catch (e) {}
    rule.reply = area.value;
    markDirty();
  }

  function insertScheduleToken(tokenValue, card) {
    if (!ui.draft || !card) return;
    var sched = findDraftSchedule(card.getAttribute("data-schedule"));
    if (!sched) return;
    var area = card.querySelector('[data-schedule-field="text"]');
    if (!area) return;
    var text = "{" + tokenValue + "}";
    var start = area.selectionStart == null ? area.value.length : area.selectionStart;
    var end = area.selectionEnd == null ? start : area.selectionEnd;
    area.value = area.value.slice(0, start) + text + area.value.slice(end);
    var caret = start + text.length;
    area.focus();
    try { area.setSelectionRange(caret, caret); } catch (e) {}
    sched.text = area.value;
    markDirty();
  }

  function sendScheduleNow(botId, scheduleId) {
    api("/api/bots/" + encodeURIComponent(botId) + "/schedules/" + encodeURIComponent(scheduleId) + "/send", { method: "POST", body: {} })
      .then(function (data) {
        applyState(data.state);
        if (data.outcome && data.outcome.status === "scheduled") {
          toast("Scheduled post sent", "ok");
        } else {
          toast("Scheduled post: " + ((data.outcome && (data.outcome.error || data.outcome.status)) || "not sent"), "error");
        }
        if (ui.view === "bot-editor") renderBotEditor();
      })
      .catch(function (error) {
        toast(error.message || "Could not send scheduled post", "error");
      });
  }

  function saveBot() {
    if (!ui.draft || ui.saving) return;
    var source = ui.draft;
    var payload = cleanBotPayload(source);
    var isNew = !source.id;
    if (isNew) delete payload.id;
    ui.saving = true;
    var button = $("saveBotBtn");
    if (button) { button.disabled = true; button.textContent = "Saving..."; }
    var promise = isNew
      ? api("/api/bots", { method: "POST", body: payload })
      : api("/api/bots/" + encodeURIComponent(source.id), { method: "PUT", body: payload });
    promise.then(function (data) {
      ui.saving = false;
      applyState(data.state);
      var id = data.id || source.id;
      var target = "#/bots/" + id;
      ui.dirty = false;
      ui.draft = null;
      ui.original = "";
      ui.draftId = null;
      toast(isNew ? "Bot created" : "Bot saved", "ok");
      if (location.hash === target) {
        setupEditor(id);
        renderRoute();
      } else {
        location.hash = target;
      }
    }).catch(function (error) {
      ui.saving = false;
      if (button) { button.disabled = false; button.textContent = isNew ? "Create bot" : "Save bot"; }
      toast(error.message || "Could not save bot", "error");
    });
  }

  function discardBot() {
    if (!ui.draft) return;
    var id = ui.draft.id;
    if (!id) {
      ui.dirty = false;
      ui.draft = null;
      ui.original = "";
      ui.draftId = null;
      location.hash = "#/bots";
      return;
    }
    setupEditor(id);
    renderRoute();
    toast("Changes discarded");
  }

  function deleteBot() {
    if (!ui.draft || !ui.draft.id) return;
    var id = ui.draft.id;
    confirmDialog({
      title: "Delete " + (ui.draft.name || "this bot") + "?",
      body: "Its rules, replies and channel selections are removed. Activity already recorded stays in memory until cleared or reboot.",
      confirmLabel: "Delete bot",
      danger: true
    }).then(function (ok) {
      if (!ok) return;
      return api("/api/bots/" + encodeURIComponent(id), { method: "DELETE" }).then(function (data) {
        applyState(data.state);
        ui.dirty = false;
        ui.draft = null;
        ui.original = "";
        location.hash = "#/bots";
        toast("Bot deleted");
      }).catch(function (error) {
        toast(error.message || "Could not delete bot", "error");
      });
    });
  }

  function toggleBot(id, enabled) {
    var bot = botById(id);
    if (!bot) return;
    var payload = cleanBotPayload(bot);
    payload.enabled = !!enabled;
    api("/api/bots/" + encodeURIComponent(id), { method: "PUT", body: payload }).then(function (data) {
      applyState(data.state);
      toast(payload.enabled ? bot.name + " enabled" : bot.name + " disabled");
      if (ui.view === "bots") renderRoute();
    }).catch(function (error) {
      toast(error.message || "Could not update bot", "error");
      if (ui.view === "bots") renderRoute();
    });
  }

  function testDraft() {
    if (!ui.draft) return;
    var button = $("testBotBtn");
    if (button) { button.disabled = true; button.textContent = "Testing..."; }
    var sample = ui.sample || {};
    var payload = { bot: cleanBotPayload(ui.draft), sample: {
      channel: sample.channel || "", sender: sample.sender || "", text: sample.text || "",
      hops: sample.hops === null || sample.hops === undefined ? 0 : sample.hops,
      path: sample.path || ""
    } };
    api("/api/test", { method: "POST", body: payload }).then(function (result) {
      ui.testResult = result;
      updateTestResult();
    }).catch(function (error) {
      ui.testResult = { status: "error", error: error.message || "Test failed" };
      updateTestResult();
    }).then(function () {
      if (button) {
        button.disabled = false;
        button.textContent = "Test message";
      }
    });
  }

  // -- channels view ----------------------------------------------------------

  function renderChannelsView() {
    var channels = state.channels;
    var html = '<div class="page-head"><div><span class="eyebrow">Shared station keys</span><h1>Channels</h1>' +
      '<p class="sub">Channels belong to the Bots station and work independently of channels configured in other apps. Add hashtag channels or private channels with a shared key.</p></div>' +
      '<div class="page-actions"><span class="badge">' + channels.length + ' configured</span>' +
      '<button type="button" class="btn primary" data-action="add-channel"' + (channels.length >= state.limits.max_channels ? " disabled" : "") + '>' + icon("plus") + 'Add channel</button></div></div>';
    html += '<div class="banner info">' + icon("info") + '<div class="banner-body"><span><strong>Private keys are write-only.</strong> The station stores keys in its node config and never returns them through the API. Hashtag channels derive their key from the name.</span></div></div>';

    if (!channels.length) {
      html += '<div class="empty-state"><div class="empty-icon">' + icon("hash") + '</div><h3>No channels on this station</h3>' +
        '<p>A hashtag channel needs only a name such as #weather. A private channel needs a shared 16 or 32 byte key. Bots can listen to any mix of both.</p>' +
        '<button type="button" class="btn primary" data-action="add-channel">' + icon("plus") + 'Add first channel</button></div>';
    } else {
      html += '<div class="channel-grid">';
      channels.forEach(function (channel) {
        var privateChannel = channel.kind === "private";
        var users = [];
        state.bots.forEach(function (bot) {
          if (bot.channels.indexOf(channel.name) >= 0) users.push(bot);
        });
        html += '<article class="channel-card">' +
          '<div class="channel-card-top"><span class="channel-glyph' + (privateChannel ? " private" : "") + '">' + (privateChannel ? icon("key") : "#") + '</span>' +
          '<div><div class="channel-name">' + esc(channel.name) + '</div>' +
          '<div class="channel-meta">' + (privateChannel ? "Private channel / key hidden" : "Hashtag channel / derived key") + ' / hash 0x' + esc(channel.hash) + '</div></div></div>' +
          '<div><div class="field-label" style="margin-bottom:6px">Listening bots</div>' +
          (users.length
            ? '<div class="chip-row">' + users.map(function (bot) {
                return '<a class="bot-chip" href="#/bots/' + attr(bot.id) + '" data-nav-link>' + esc(bot.name) + '</a>';
              }).join("") + '</div>'
            : '<span class="subtle">No bot listens on this channel yet.</span>') + '</div>' +
          '<div class="channel-actions">' +
          (privateChannel ? '<button type="button" class="btn small secondary" data-action="replace-key" data-channel="' + attr(channel.name) + '">Replace key</button>' : "") +
          '<button type="button" class="btn small danger" data-action="remove-channel" data-channel="' + attr(channel.name) + '"' + (users.length ? " disabled" : "") +
          (users.length ? ' title="Remove this channel from its bots first"' : "") + '>' + icon("trash") + 'Remove</button>' +
          '</div></article>';
      });
      html += '</div>';
    }
    $("view").innerHTML = html;
  }

  function openChannelDialog() {
    if (state.channels.length >= state.limits.max_channels) {
      toast("All " + state.limits.max_channels + " channel slots are used", "error");
      return;
    }
    var dlg = $("appDialog");
    dlg.className = "dialog";
    dlg.innerHTML = '<form class="dialog-form" id="channelForm" novalidate>' +
      '<div class="dialog-head"><div><h2 class="dialog-title">Add channel</h2><p class="dialog-sub">Available to every bot rule on this station.</p></div></div>' +
      '<div class="dialog-body">' +
      '<div class="segmented"><label><input type="radio" name="kind" value="hashtag" checked><span>Hashtag</span></label>' +
      '<label><input type="radio" name="kind" value="private"><span>Private key</span></label></div>' +
      '<div class="field"><label for="channelName">Channel name</label><input id="channelName" class="input mono" name="name" maxlength="31" placeholder="#weather" required autocomplete="off" spellcheck="false">' +
      '<span class="field-help" id="channelKindHelp">Starts with # and up to 31 bytes. The key is derived from the name.</span></div>' +
      '<div class="field" id="channelKeyField" hidden><label for="channelKey">Channel key (hex)</label><input id="channelKey" class="input mono" name="psk_hex" maxlength="64" placeholder="32 or 64 hex characters" autocomplete="off" spellcheck="false">' +
      '<span class="field-help">16 or 32 bytes. The key is write-only and never returned to the browser.</span></div>' +
      '<p class="form-error" id="channelError" hidden></p></div>' +
      '<div class="dialog-foot"><button type="button" class="btn secondary" data-dialog-cancel>Cancel</button><button type="submit" class="btn primary">Add channel</button></div></form>';
    hydrateIcons(dlg);
    var form = dlg.querySelector("form");
    var keyField = dlg.querySelector("#channelKeyField");
    var nameInput = dlg.querySelector("#channelName");
    var keyInput = dlg.querySelector("#channelKey");
    var help = dlg.querySelector("#channelKindHelp");
    var error = dlg.querySelector("#channelError");
    function syncKind() {
      var kind = form.querySelector('input[name="kind"]:checked').value;
      keyField.hidden = kind !== "private";
      if (kind === "private") {
        nameInput.placeholder = "field-ops";
        help.textContent = "Up to 31 bytes, must not start with #. The shared key encrypts this channel.";
      } else {
        nameInput.placeholder = "#weather";
        help.textContent = "Starts with # and up to 31 bytes. The key is derived from the name.";
      }
    }
    var radios = form.querySelectorAll('input[name="kind"]');
    for (var i = 0; i < radios.length; i++) radios[i].addEventListener("change", syncKind);
    dlg.querySelector("[data-dialog-cancel]").addEventListener("click", function () { dlg.close(); });
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      error.hidden = true;
      var kind = form.querySelector('input[name="kind"]:checked').value;
      var name = nameInput.value.trim();
      if (kind === "hashtag" && name && name.charAt(0) !== "#") name = "#" + name;
      var payload = { kind: kind, name: name };
      if (kind === "private") payload.psk_hex = keyInput.value.trim();
      api("/api/channels", { method: "POST", body: payload }).then(function (data) {
        applyState(data.state);
        dlg.close();
        renderRoute();
        toast("Channel added", "ok");
      }).catch(function (err) {
        error.textContent = err.message || "Could not add channel";
        error.hidden = false;
      });
    });
    dlg.showModal();
    setTimeout(function () { try { nameInput.focus(); } catch (e) {} }, 30);
  }

  function openReplaceKeyDialog(channelName) {
    var dlg = $("appDialog");
    dlg.className = "dialog";
    dlg.innerHTML = '<form class="dialog-form" id="replaceKeyForm" novalidate>' +
      '<div class="dialog-head"><div><h2 class="dialog-title">Replace key</h2><p class="dialog-sub">' + esc(channelName) + '</p></div></div>' +
      '<div class="dialog-body"><div class="field"><label for="replaceKey">New channel key (hex)</label><input id="replaceKey" class="input mono" name="psk_hex" maxlength="64" placeholder="32 or 64 hex characters" autocomplete="off" spellcheck="false">' +
      '<span class="field-help">16 or 32 bytes. Changing the key stops decryption of messages using the old key. The new key is write-only.</span></div>' +
      '<p class="form-error" id="replaceError" hidden></p></div>' +
      '<div class="dialog-foot"><button type="button" class="btn secondary" data-dialog-cancel>Cancel</button><button type="submit" class="btn primary">Replace key</button></div></form>';
    var form = dlg.querySelector("form");
    var input = dlg.querySelector("#replaceKey");
    var error = dlg.querySelector("#replaceError");
    dlg.querySelector("[data-dialog-cancel]").addEventListener("click", function () { dlg.close(); });
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      error.hidden = true;
      api("/api/channels/replace", { method: "POST", body: { name: channelName, psk_hex: input.value.trim() } }).then(function (data) {
        applyState(data.state);
        dlg.close();
        renderRoute();
        toast("Channel key replaced", "ok");
      }).catch(function (err) {
        error.textContent = err.message || "Could not replace key";
        error.hidden = false;
      });
    });
    dlg.showModal();
    setTimeout(function () { try { input.focus(); } catch (e) {} }, 30);
  }

  function removeChannel(channelName) {
    confirmDialog({
      title: "Remove " + channelName + "?",
      body: "The station will stop decrypting this channel. No bot can reference it when removed.",
      confirmLabel: "Remove channel",
      danger: true
    }).then(function (ok) {
      if (!ok) return;
      return api("/api/channels/remove", { method: "POST", body: { name: channelName } }).then(function (data) {
        applyState(data.state);
        renderRoute();
        toast("Channel removed");
      }).catch(function (error) {
        toast(error.message || "Could not remove channel", "error");
      });
    });
  }

  // -- activity view ----------------------------------------------------------

  var STATUS_LABELS = {
    replied: "Replied",
    no_match: "No match",
    pacing: "Pacing",
    paused: "Paused",
    too_long: "Too long",
    source_unavailable: "Missing value",
    missing_value: "Missing value",
    scheduled: "Scheduled",
    error: "Error"
  };

  function statusBadge(status) {
    var cls = status === "replied" || status === "scheduled" ? "ok" : status === "no_match" ? "" :
      status === "pacing" || status === "paused" ? "warn" : "danger";
    return '<span class="badge ' + cls + '">' + esc(STATUS_LABELS[status] || status) + '</span>';
  }

  function outcomeNeedsAttention(status) {
    return status !== "replied" && status !== "no_match" && status !== "scheduled";
  }

  function activityMatches(entry) {
    var filter = ui.activityFilter;
    if (filter.channel && entry.channel !== filter.channel) return false;
    var outcomes = entry.outcomes || [];
    var replied = outcomes.some(function (o) { return o.status === "replied"; });
    if (filter.status === "replied" && !replied) return false;
    if (filter.status === "no_reply" && replied) return false;
    if (filter.status === "issues" && !outcomes.some(function (o) { return outcomeNeedsAttention(o.status); })) return false;
    var q = String(filter.q || "").trim().toLowerCase();
    if (!q) return true;
    var hay = [entry.sender, entry.text, entry.channel];
    outcomes.forEach(function (o) {
      hay.push(o.bot_name, o.rule_name, o.reply, o.error, o.status);
    });
    return hay.join(" ").toLowerCase().indexOf(q) >= 0;
  }

  function renderActivity(preserveFocus) {
    var focused = preserveFocus ? document.activeElement : null;
    var preserveId = focused && focused.id ? focused.id : null;
    var start = null;
    var end = null;
    if (preserveId) {
      try { start = focused.selectionStart; end = focused.selectionEnd; } catch (e) {}
    }
    var entries = state.activity.slice().reverse().filter(activityMatches);
    var filter = ui.activityFilter;
    var html = '<div class="page-head"><div><span class="eyebrow">Live channel log</span><h1>Activity</h1>' +
      '<p class="sub">Messages observed on this station since boot and what each listening bot did with them. The feed lives in memory only and clears on reboot.</p></div>' +
      '<div class="page-actions">' +
      '<button type="button" class="btn secondary" data-action="toggle-pause">' + icon(state.paused ? "play" : "pause") + (state.paused ? "Resume all replies" : "Pause all replies") + '</button>' +
      '<button type="button" class="btn secondary" data-action="clear-activity"' + (state.activity.length ? "" : " disabled") + '>' + icon("trashall") + 'Clear feed</button></div></div>';
    if (state.paused) {
      html += '<div class="banner warn">' + icon("pause") + '<div class="banner-body"><strong>All bot replies are paused.</strong><span>Messages are still observed and matching replies are rendered, but nothing is sent. The pause survives a reboot.</span></div></div>';
    }
    html += '<div class="activity-toolbar">' +
      '<input id="activitySearch" class="input search-input" data-activity-filter="q" value="' + attr(filter.q) + '" placeholder="Search sender, text or bot" aria-label="Search activity">' +
      '<select id="activityChannel" class="input" data-activity-filter="channel">' + option("", "All channels", filter.channel === "") +
      state.channels.map(function (ch) { return option(ch.name, ch.name, filter.channel === ch.name); }).join("") + '</select>' +
      '<select id="activityStatus" class="input" data-activity-filter="status">' +
      option("all", "All outcomes", filter.status === "all") + option("replied", "Replied", filter.status === "replied") +
      option("no_reply", "No reply", filter.status === "no_reply") + option("issues", "Needs attention", filter.status === "issues") + '</select></div>';
    if (!state.activity.length) {
      html += '<div class="empty-state"><div class="empty-icon">' + icon("activity") + '</div><h3>No channel messages observed yet</h3>' +
        '<p>Messages appear here as the station decrypts them on configured channels. Each listening bot records its outcome, including matches that were paced, paused or skipped.</p></div>';
    } else if (!entries.length) {
      html += '<div class="empty-state"><div class="empty-icon">' + icon("activity") + '</div><h3>No activity matches these filters</h3><p>Adjust the search or filters to see more of the feed.</p></div>';
    } else {
      html += '<div class="activity-list">';
      entries.forEach(function (entry) { html += renderActivityCard(entry); });
      html += '</div>';
    }
    $("view").innerHTML = html;
    hydrateIcons($("view"));
    if (preserveId) {
      var restored = $(preserveId);
      if (restored && restored.focus) {
        restored.focus();
        if (start !== null) { try { restored.setSelectionRange(start, end); } catch (e) {} }
      }
    }
  }

  function renderActivityCard(entry) {
    var outcomes = entry.outcomes || [];
    var html = '<article class="activity-card"><div class="activity-top"><div class="activity-source">' +
      '<span class="channel-chip' + (String(entry.channel).charAt(0) !== "#" ? " private" : "") + '">' + esc(entry.channel) + '</span>' +
      '<span class="activity-sender">' + esc(entry.sender || "Unknown sender") + '</span></div>' +
      '<span class="activity-time">' + esc(formatWhen(entry.time)) + '</span></div>' +
      '<p class="activity-text">' + esc(entry.text) + '</p>' +
      '<div class="packet-line">' +
      '<span class="packet-pill">' + esc(entry.route) + '</span>' +
      '<span class="packet-pill">' + esc(entry.hops) + ' hops</span>' +
      '<span class="packet-pill">SNR ' + esc(entry.snr) + '</span>' +
      '<span class="packet-pill">RSSI ' + esc(entry.rssi) + '</span>' +
      '</div>';

    html += '<details class="packet-details"><summary>Packet details</summary><div class="packet-grid">' +
      '<div><span>Channel</span><strong>' + esc(entry.channel) + '</strong></div>' +
      '<div><span>Sender</span><strong>' + esc(entry.sender || "(empty)") + '</strong></div>' +
      '<div><span>Route</span><strong>' + esc(entry.route) + '</strong></div>' +
      '<div><span>Hops</span><strong>' + esc(entry.hops) + '</strong></div>' +
      '<div><span>SNR</span><strong>' + esc(entry.snr) + '</strong></div>' +
      '<div><span>RSSI</span><strong>' + esc(entry.rssi) + '</strong></div>' +
      '<div style="grid-column:1 / -1"><span>Path</span><strong>' + esc(entry.path || "(no path)") + '</strong></div>' +
      '</div></details>';

    if (!outcomes.length) {
      html += '<div class="outcome-status">No bot listens on this channel.</div>';
    } else {
      html += '<div class="outcome-list">';
      outcomes.forEach(function (outcome) {
        var ruleText = outcome.rule_name ? outcome.rule_name : outcome.schedule_name ? outcome.schedule_name :
          outcome.schedule_id ? outcome.schedule_id : outcome.rule_id ? outcome.rule_id : "";
        html += '<div class="outcome-row"><div class="outcome-bot"><strong>' + esc(outcome.bot_name) + '</strong>' +
          '<span>' + esc(ruleText || (outcome.status === "no_match" ? "No rule matched" : outcome.schedule_id ? "Scheduled post" : "Not evaluated")) + '</span></div>' +
          '<div class="outcome-detail"><div class="outcome-status">' + statusBadge(outcome.status) +
          (outcome.status === "pacing" && outcome.retry_in_s ? '<span>Retry in ' + esc(outcome.retry_in_s) + ' s</span>' : "") +
          (outcome.bytes !== null && outcome.bytes !== undefined ? '<span>' + esc(outcome.bytes) + ' / ' + esc(outcome.limit) + ' bytes</span>' : "") +
          '</div>';
        if (outcome.reply !== null && outcome.reply !== undefined && outcome.reply !== "") {
          html += replyBubble(outcome.bot_name, outcome.reply, outcome.status === "replied" ? "" : "static");
        }
        if (outcome.error) html += '<div class="outcome-error">' + esc(outcome.error) + '</div>';
        html += '</div></div>';
      });
      html += '</div>';
    }
    html += '</article>';
    return html;
  }

  function clearActivity() {
    confirmDialog({
      title: "Clear activity feed?",
      body: "Removes the in-memory history and outcome records from this station. Bots and rules are not changed.",
      confirmLabel: "Clear feed",
      danger: true
    }).then(function (ok) {
      if (!ok) return;
      return api("/api/activity", { method: "DELETE" }).then(function (data) {
        applyState(data.state);
        ui.activityFilter = { q: "", channel: "", status: "all" };
        renderActivity();
        toast("Activity cleared");
      }).catch(function (error) {
        toast(error.message || "Could not clear activity", "error");
      });
    });
  }

  // -- settings view ----------------------------------------------------------

  function renderSettingsView() {
    var network = state.network || {};
    var sta = network.sta || {};
    var ap = network.ap || {};
    var html = '<div class="page-head"><div><span class="eyebrow">Station preferences</span><h1>Settings</h1>' +
      '<p class="sub">Access, reply control, the shared radio identity and read-only network status. WiFi credentials live in manager mode.</p></div></div>';
    html += '<div class="settings-layout"><div class="settings-main">';

    // Access
    html += '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">Access and sign-in</h2><p class="panel-sub">The shared web password is managed in manager mode and protects every app on this device.</p></div>' +
      '<span class="badge ' + (state.password_set ? "ok" : "warn") + '">' + (state.password_set ? "Password set" : "Open access") + '</span></div>' +
      '<div class="panel-body">' +
      (!state.password_set
        ? '<div class="banner warn">' + icon("alert") + '<div class="banner-body"><strong>Open access is active.</strong><span>Anyone who can reach port ' + state.app.port + ' on this network can change bots, rules, channels and pause state. Set the shared password in manager mode.</span></div></div>'
        : '') +
      '<dl class="info-list"><div class="info-row"><dt class="info-label">Sign-in</dt><dd>' + (state.password_set ? "Shared device password required" : "Open access on this network") + '</dd></div>' +
      '<div class="info-row"><dt class="info-label">Sessions</dt><dd>Shared single sign-on cookie across manager and enabled apps on this host. Signing out clears it for every app in this browser.</dd></div>' +
      '<div class="info-row"><dt class="info-label">Failed attempts</dt><dd>Five wrong passwords lock sign-in for 30 seconds.</dd></div>' +
      '<div class="info-row"><dt class="info-label">Channel keys</dt><dd>Write-only. Never returned by the API or shown after saving.</dd></div></dl>' +
      '<div class="settings-actions">' +
      (state.password_set
        ? '<button type="button" class="btn secondary" data-action="settings-logout">' + icon("logout") + 'Sign out</button>'
        : '') +
      '<button type="button" class="btn primary" data-action="manager">' + icon("shield") + 'Manage password in manager</button>' +
      '</div></div></section>';

    // Reply control
    html += '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">Reply control</h2><p class="panel-sub">One switch stops every bot without disabling rules or deleting channels.</p></div>' +
      '<span class="badge ' + (state.paused ? "warn" : "ok") + '">' + (state.paused ? "Paused" : "Active") + '</span></div>' +
      '<div class="panel-body"><div class="switch-label" style="padding-top:0"><div><strong>Pause all replies</strong><span>Messages still appear in Activity and matching replies are rendered, but nothing transmits. This switch is persisted.</span></div>' +
      '<label class="switch"><input type="checkbox" data-pause-toggle' + (state.paused ? " checked" : "") + '><span class="track"></span></label></div>' +
      '<p class="field-help" style="margin-top:10px">Each bot also has its own minimum reply interval. Pacing and last reply times are memory-only and reset on reboot.</p></div></section>';

    // Station identity
    html += '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">Station identity</h2><p class="panel-sub">One shared headless Companion owns the radio identity and channel keys for every bot.</p></div></div>' +
      '<div class="panel-body"><dl class="info-list">' +
      '<div class="info-row"><dt class="info-label">Station name</dt><dd>' + esc(state.station.name) + '</dd></div>' +
      '<div class="info-row"><dt class="info-label">Public key</dt><dd><div class="pubkey"><code>' + esc(state.station.pubkey) + '</code><button type="button" class="btn small secondary" data-action="copy-pubkey" title="Copy public key">' + icon("copy") + '</button></div></dd></div>' +
      '<div class="info-row"><dt class="info-label">Endpoints</dt><dd>No advert schedule, no BLE companion, no TCP companion, no direct messages and no remote commands. Only channel traffic on selected channels is processed.</dd></div>' +
      '<div class="info-row"><dt class="info-label">Sender names</dt><dd>Each reply sends the matched bot name as the channel sender. The station name above is not used on replies.</dd></div>' +
      '</dl></div></section>';

    html += '</div><div class="settings-side">';

    // Network
    html += '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">Network status</h2><p class="panel-sub">Read-only shared WiFi state.</p></div>' + icon("wifi") + '</div>' +
      '<div class="panel-body"><dl class="info-list">' +
      '<div class="info-row"><dt class="info-label">Mode</dt><dd>' + esc(network.mode || "off") + ' / configured ' + esc(network.configured_mode || "sta_ap") + '</dd></div>' +
      '<div class="info-row"><dt class="info-label">Station</dt><dd>' + (sta.connected ? "Connected at " + esc(sta.ip || "?") : sta.active ? "Active, not connected" : "Inactive") + '</dd></div>' +
      '<div class="info-row"><dt class="info-label">Access point</dt><dd>' + (ap.active ? "Active at " + esc(ap.ip || "?") : "Inactive") + '</dd></div>' +
      '<div class="info-row"><dt class="info-label">Fallback AP</dt><dd>' + (network.fallback ? "Active while station reconnects" : "No") + '</dd></div>' +
      '<div class="info-row"><dt class="info-label">WiFi settings</dt><dd>Shared with other apps and configured in manager mode. This app never changes credentials.</dd></div>' +
      '</dl><div class="settings-actions"><button type="button" class="btn secondary wide" data-action="manager">' + icon("exit") + 'Return to manager</button></div></div></section>';

    // About
    html += '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">About Bots</h2><p class="panel-sub">Local channel automation on this station.</p></div></div>' +
      '<div class="panel-body"><dl class="info-list">' +
      '<div class="info-row"><dt class="info-label">Version</dt><dd>' + esc(state.app.version) + '</dd></div>' +
      '<div class="info-row"><dt class="info-label">Web UI port</dt><dd class="mono">' + esc(state.app.port) + '</dd></div>' +
      '<div class="info-row"><dt class="info-label">Limits</dt><dd>' + state.limits.max_bots + ' bots / ' + state.limits.max_rules_per_bot + ' rules each / ' + state.limits.max_channels + ' channels</dd></div>' +
      '<div class="info-row"><dt class="info-label">Saved data</dt><dd>Bots, rules and settings live under /config/apps/bot/. Channel keys live in the station node config.</dd></div>' +
      '<div class="info-row"><dt class="info-label">Memory-only</dt><dd>Activity, pacing and bot reply timers clear on reboot. Shared sign-in uses a browser cookie across apps.</dd></div>' +
      '<div class="info-row"><dt class="info-label">Inspect</dt><dd>Messages are evaluated locally on the device. The preview test uses the same regex and renderer.</dd></div>' +
      '</dl></div></section>';

    html += '</div></div>';
    $("view").innerHTML = html;
  }

  function togglePause() {
    return api("/api/pause", { method: "POST", body: { paused: !state.paused } }).then(function (data) {
      applyState(data.state);
      if (ui.view === "activity") renderActivity(true);
      else if (ui.view === "settings") renderRoute();
      toast(state.paused ? "All replies paused" : "Replies resumed");
    }).catch(function (error) {
      toast(error.message || "Could not change pause state", "error");
      updateChrome();
    });
  }

  function copyPubkey() {
    var value = state ? state.station.pubkey : "";
    if (!value) return;
    function fallback() {
      var area = document.createElement("textarea");
      area.value = value;
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      try { document.execCommand("copy"); toast("Public key copied", "ok"); } catch (e) { toast("Could not copy public key", "error"); }
      document.body.removeChild(area);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(value).then(function () { toast("Public key copied", "ok"); }, fallback);
    } else {
      fallback();
    }
  }

  function returnToManager() {
    confirmDialog({
      title: "Return to manager mode?",
      body: "The station resets and manager mode starts on the next boot. Bots stay saved for the next time this app runs.",
      confirmLabel: "Return to manager"
    }).then(function (ok) {
      if (!ok) return;
      api("/api/manager", { method: "POST" }).then(function () {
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
      case "new-bot":
        if (!state.channels.length) {
          toast("Add a channel before creating a bot", "error");
          navigate("#/channels");
          return;
        }
        if (state.bots.length >= state.limits.max_bots) {
          toast("At most " + state.limits.max_bots + " bots are supported", "error");
          return;
        }
        navigate("#/bots/new");
        return;
      case "open-bot":
        navigate("#/bots/" + target.getAttribute("data-bot-id"));
        return;
      case "back-bots":
        navigate("#/bots");
        return;
      case "open-channels":
      case "add-channel":
        navigate("#/channels");
        if (action === "add-channel") openChannelDialog();
        return;
      case "open-settings":
        navigate("#/settings");
        return;
      case "save-bot":
        saveBot();
        return;
      case "discard-bot":
        discardBot();
        return;
      case "delete-bot":
        deleteBot();
        return;
      case "add-rule":
        if (ui.draft && ui.draft.rules.length < state.limits.max_rules_per_bot) {
          ui.draft.rules.push(defaultRule());
          ui.testResult = null;
          renderBotEditor();
          hydrateIcons($("view"));
          markDirty();
          var cards = document.querySelectorAll(".rule-card");
          if (cards.length) {
            try { cards[cards.length - 1].querySelector(".rule-title-input").focus(); } catch (e) {}
          }
        }
        return;
      case "remove-rule": {
        if (!ui.draft) return;
        var card = target.closest("[data-rule]");
        if (!card) return;
        if (ui.draft.rules.length <= 1) {
          toast("A bot needs at least one rule", "error");
          return;
        }
        var rid = card.getAttribute("data-rule");
        ui.draft.rules = ui.draft.rules.filter(function (r) { return r.id !== rid; });
        ui.testResult = null;
        renderBotEditor();
        hydrateIcons($("view"));
        markDirty();
        return;
      }
      case "move-rule-up":
      case "move-rule-down": {
        if (!ui.draft) return;
        var c = target.closest("[data-rule]");
        if (!c) return;
        var id = c.getAttribute("data-rule");
        var index = -1;
        for (var i = 0; i < ui.draft.rules.length; i++) {
          if (ui.draft.rules[i].id === id) { index = i; break; }
        }
        if (index < 0) return;
        var swap = action === "move-rule-up" ? index - 1 : index + 1;
        if (swap < 0 || swap >= ui.draft.rules.length) return;
        var tmp = ui.draft.rules[index];
        ui.draft.rules[index] = ui.draft.rules[swap];
        ui.draft.rules[swap] = tmp;
        ui.testResult = null;
        renderBotEditor();
        hydrateIcons($("view"));
        markDirty();
        return;
      }
      case "insert-token": {
        var tokenValue = target.getAttribute("data-token");
        var owner = target.closest("[data-rule]");
        if (owner) {
          ui.activeRuleId = owner.getAttribute("data-rule");
          insertToken(tokenValue);
        }
        return;
      }
      case "insert-schedule-token": {
        var schedOwner = target.closest("[data-schedule]");
        if (schedOwner) {
          insertScheduleToken(target.getAttribute("data-token"), schedOwner);
        }
        return;
      }
      case "add-schedule": {
        if (!ui.draft) return;
        if ((ui.draft.schedules || []).length >= state.limits.max_schedules_per_bot) return;
        if (totalOtherSchedules(ui.draft.id) + ui.draft.schedules.length >= state.limits.max_schedules_total) return;
        ui.draft.schedules = ui.draft.schedules || [];
        ui.draft.schedules.push(defaultSchedule(ui.draft.channels[0] || ""));
        renderBotEditor();
        hydrateIcons($("view"));
        markDirty();
        var scheduleCards = document.querySelectorAll("[data-schedule]");
        if (scheduleCards.length) {
          try { scheduleCards[scheduleCards.length - 1].querySelector(".rule-title-input").focus(); } catch (e) {}
        }
        return;
      }
      case "remove-schedule": {
        if (!ui.draft) return;
        var scheduleCard = target.closest("[data-schedule]");
        if (!scheduleCard) return;
        var sid = scheduleCard.getAttribute("data-schedule");
        ui.draft.schedules = (ui.draft.schedules || []).filter(function (item) { return item.id !== sid; });
        renderBotEditor();
        hydrateIcons($("view"));
        markDirty();
        return;
      }
      case "send-schedule": {
        if (!ui.draft || !ui.draft.id) {
          toast("Save the bot before sending a scheduled post", "error");
          return;
        }
        if (ui.dirty) {
          toast("Save changes before sending this scheduled post", "error");
          return;
        }
        var sendCard = target.closest("[data-schedule]");
        if (!sendCard) return;
        sendScheduleNow(ui.draft.id, sendCard.getAttribute("data-schedule"));
        return;
      }
      case "test-bot":
        testDraft();
        return;
      case "toggle-pause":
        togglePause();
        return;
      case "clear-activity":
        clearActivity();
        return;
      case "replace-key":
        openReplaceKeyDialog(target.getAttribute("data-channel"));
        return;
      case "remove-channel":
        removeChannel(target.getAttribute("data-channel"));
        return;
      case "settings-logout":
      case "logout":
        logout();
        return;
      case "copy-pubkey":
        copyPubkey();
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
        var href = link.getAttribute("href");
        if (ui.dirty && href !== ui.currentHash) {
          if (!window.confirm("Discard unsaved bot changes?")) {
            event.preventDefault();
            return;
          }
          ui.dirty = false;
          ui.draft = null;
          ui.original = "";
        }
        if (link.closest(".account")) {
          var details = $("accountMenu");
          if (details) details.removeAttribute("open");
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
      if (target && (target.tagName === "SELECT" ||
          (target.tagName === "INPUT" && (target.type === "checkbox" || target.type === "radio")))) {
        return;
      }
      onEditorInput(event);
    });
    document.addEventListener("change", function (event) {
      var target = event.target;
      if (!target) return;
      if (target.hasAttribute("data-pause-toggle")) {
        api("/api/pause", { method: "POST", body: { paused: !!target.checked } }).then(function (data) {
          applyState(data.state);
          renderRoute();
          toast(state.paused ? "All replies paused" : "Replies resumed");
        }).catch(function (error) {
          toast(error.message || "Could not change pause state", "error");
          renderRoute();
        });
        return;
      }
      onEditorInput(event);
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
      if (!$("app").hidden && state) onRoute(false);
    });

    window.addEventListener("beforeunload", function (event) {
      if (ui.dirty) {
        event.preventDefault();
        event.returnValue = "";
      }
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