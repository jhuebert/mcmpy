(function () {
  "use strict";

  var $ = function (id) { return document.getElementById(id); };
  var state = null;
  var loading = false;
  var radioFilled = false;

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (ch) {
      return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[ch];
    });
  }

  function show(id, visible) { $(id).hidden = !visible; }

  function notice(message) {
    var el = $("notice");
    if (!message) {
      el.hidden = true;
      el.textContent = "";
      return;
    }
    el.textContent = message;
    el.hidden = false;
  }

  async function api(path, method, doc) {
    var opts = {method: method || "GET", credentials: "same-origin", headers: {}};
    if (doc !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(doc);
    }
    var response = await fetch(path, opts);
    var data = {};
    try { data = await response.json(); } catch (e) {}
    if (response.status === 401 && path !== "/api/session") {
      showLogin();
      throw new Error(data.error || "Sign in required");
    }
    if (!response.ok) {
      throw new Error(data.error || ("Request failed (" + response.status + ")"));
    }
    return data;
  }

  function showLogin(message) {
    state = null;
    show("boot", false);
    show("app", false);
    show("login", true);
    $("loginError").hidden = !message;
    $("loginError").textContent = message || "";
    setTimeout(function () { try { $("loginPassword").focus(); } catch (e) {} }, 20);
  }

  function showApp() {
    show("boot", false);
    show("login", false);
    show("app", true);
    return loadState();
  }

  function fmtUptime(seconds) {
    var s = Math.max(0, Math.floor(Number(seconds || 0)));
    var d = Math.floor(s / 86400);
    var h = Math.floor((s % 86400) / 3600);
    var m = Math.floor((s % 3600) / 60);
    if (d) return d + "d " + h + "h";
    if (h) return h + "h " + m + "m";
    if (m) return m + "m";
    return s + "s";
  }

  function fmtEpoch(epoch) {
    if (!epoch) return "never";
    try { return new Date(Number(epoch) * 1000).toISOString().replace(".000Z", "Z"); }
    catch (e) { return String(epoch); }
  }

  function apiBaseUrl() {
    return window.location.origin + "/api/v1";
  }

  function renderOverview() {
    var identity = state.identity || {};
    var settings = state.settings || {};
    var events = state.events || [];
    var device = state.device || {};
    $("identityName").textContent = identity.name || "-";
    $("identityKey").textContent = identity.pubkey || "-";
    $("identityRole").textContent = (identity.role || "companion") + ", repeat off, headless";
    $("apiUrl").textContent = apiBaseUrl();
    $("apiBaseCopy").textContent = apiBaseUrl();
    $("eventCount").textContent = String(state.event_seq || 0);
    $("eventSummary").textContent = (state.events_retained || 0) + " retained, " + (state.events_dropped || 0) + " dropped";
    $("eventCursor").textContent = "Cursor " + (state.event_seq || 0) + " / " + String(state.event_generation || "-").slice(0, 8);
    $("exposeCount").textContent = (settings.expose_channels || []).length + " channel" + ((settings.expose_channels || []).length === 1 ? "" : "s");
    $("dmsSummary").textContent = settings.allow_dms ? "DMs exposed" : "DMs hidden";
    $("contactCount").textContent = (state.contacts || []).length + " contacts";
    $("stateChip").textContent = "Node " + (identity.name || "-");
    $("eventChip").textContent = "Events " + String(state.event_seq || 0);
    $("tokenChip").textContent = "Tokens " + String((state.tokens || []).length);
    $("sideState").textContent = "Bridge online";
    $("sideSummary").textContent = (state.channels || []).length + " channels, " + (state.contacts || []).length + " contacts";
    $("sideDot").className = "dot ok";

    var diag = $("diagnostics");
    if (diag) {
      var wifi = device.wifi || {};
      var sta = wifi.sta || {};
      var radioInfo = device.radio || {};
      var bits = [
        ["Board", device.board || "-"],
        ["Firmware", device.firmware || "-"],
        ["Uptime", fmtUptime(device.uptime_s)],
        ["Battery", device.battery_mv ? device.battery_mv + " mV" : "n/a"],
        ["Heap", device.heap_free != null ? Math.round(device.heap_free / 1024) + " KB free" : "n/a"],
        ["WiFi", wifi.mode || "unavailable"],
        ["STA", sta.connected ? (sta.ip || "connected") : "not connected"],
        ["Radio", radioInfo.text || "-"],
        ["Noise", device.noise_floor_dbm != null ? device.noise_floor_dbm + " dBm" : "n/a"],
        ["Clock", (device.clock || {}).synced ? "synced" : "not synced"],
      ];
      diag.innerHTML = bits.map(function (pair) {
        return "<span><strong>" + esc(pair[0]) + ":</strong> " + esc(pair[1]) + "</span>";
      }).join("");
    }

    var activity = $("activityList");
    if (activity) {
      if (!events.length) {
        activity.innerHTML = '<p class="empty">No events recorded yet.</p>';
      } else {
        activity.innerHTML = '<div class="table-wrap"><table><thead><tr><th>Seq</th><th>Type</th><th>Time</th><th>Summary</th></tr></thead><tbody>' +
          events.map(function (item) {
            return "<tr><td>" + esc(item.seq) + "</td><td>" + esc(item.type) + "</td><td>" + esc(item.time || "") + "</td><td>" + esc(item.summary || "") + "</td></tr>";
          }).join("") + "</tbody></table></div>";
      }
    }
  }

  function renderTokens() {
    var list = $("tokenList");
    var tokens = state.tokens || [];
    if (!tokens.length) {
      list.innerHTML = '<p class="empty">No API tokens yet. Create a pairing code or API token above.</p>';
      return;
    }
    list.innerHTML = '<table><thead><tr><th>Name</th><th>ID</th><th>Scopes</th><th>Created</th><th>Last used</th><th></th></tr></thead><tbody>' +
      tokens.map(function (tok) {
        return '<tr><td>' + esc(tok.name) + '</td><td>' + esc(tok.id) + '</td><td>' + esc((tok.scopes || []).join(", ")) +
          '</td><td>' + esc(fmtEpoch(tok.created)) + '</td><td>' + esc(fmtEpoch(tok.last_used)) +
          '</td><td><button type="button" class="btn danger-ghost" data-action="revoke-token" data-id="' + esc(tok.id) + '">Revoke</button></td></tr>';
      }).join("") + "</tbody></table>";
  }

  function renderChannels() {
    var list = $("channelList");
    var channels = state.channels || [];
    if (!channels.length) {
      list.innerHTML = '<p class="empty">No channels configured.</p>';
      return;
    }
    list.innerHTML = '<table><thead><tr><th>Name</th><th>Hash</th><th>Kind</th><th></th></tr></thead><tbody>' +
      channels.map(function (ch) {
        return '<tr><td>' + esc(ch.name) + '</td><td>' + esc(ch.hash) + '</td><td>' + esc(ch.kind) +
          '</td><td><button type="button" class="btn danger-ghost" data-action="remove-channel" data-name="' + esc(ch.name) + '">Remove</button></td></tr>';
      }).join("") + "</tbody></table>";
  }

  function renderContacts() {
    var list = $("contactList");
    var contacts = state.contacts || [];
    if (!contacts.length) {
      list.innerHTML = '<p class="empty">No contacts yet.</p>';
      return;
    }
    list.innerHTML = '<table><thead><tr><th>Name</th><th>Public key</th><th>Type</th><th>Last seen</th><th></th></tr></thead><tbody>' +
      contacts.map(function (c) {
        return '<tr><td>' + esc(c.name) + '</td><td>' + esc(c.pubkey) + '</td><td>' + esc(c.type) +
          '</td><td>' + esc(fmtEpoch(c.last_seen)) + '</td><td><button type="button" class="btn danger-ghost" data-action="remove-contact" data-pubkey="' + esc(c.pubkey) + '">Remove</button></td></tr>';
      }).join("") + "</tbody></table>";
  }

  function renderWebhooks() {
    var list = $("webhookList");
    var hooks = state.webhooks || [];
    if (!hooks.length) {
      list.innerHTML = '<div class="card empty-slot empty">No webhook destinations yet.</div>';
      return;
    }
    list.innerHTML = hooks.map(function (hook) {
      var rt = hook.runtime || {};
      return '<article class="card broker-card">' +
        '<div class="broker-top"><div><div class="broker-name">' + esc(hook.name) + '</div><div class="broker-url">' + esc(hook.url) + '</div></div>' +
        '<span class="badge ' + (hook.enabled ? "ok" : "") + '">' + (hook.enabled ? "enabled" : "disabled") + '</span></div>' +
        '<div class="broker-meta"><span>Events: ' + esc((hook.events || []).join(", ")) + '</span>' +
        '<span>Secret: ' + (hook.secret_set ? "set" : "none") + '</span>' +
        '<span>TLS: ' + (hook.verify_tls ? "verified" : "unverified") + '</span></div>' +
        '<div class="broker-stats"><div><span>Delivered</span><strong>' + esc(rt.delivered || 0) + '</strong></div>' +
        '<div><span>Failed</span><strong>' + esc(rt.failed || 0) + '</strong></div>' +
        '<div><span>Queued</span><strong>' + esc(rt.queued || 0) + '</strong></div></div>' +
        (rt.last_error ? '<div class="broker-error">' + esc(rt.last_error) + '</div>' : "") +
        '<div class="broker-actions"><button type="button" class="btn" data-action="toggle-webhook" data-id="' + esc(hook.id) + '">' + (hook.enabled ? "Disable" : "Enable") + '</button>' +
        '<span class="spacer"></span><button type="button" class="btn danger-ghost" data-action="delete-webhook" data-id="' + esc(hook.id) + '">Delete</button></div>' +
        '</article>';
    }).join("");
  }

  function renderSettings() {
    var settings = state.settings || {};
    $("nodeName").value = settings.name || "";
    $("allowDms").checked = !!settings.allow_dms;
    var box = $("exposeChannels");
    var exposed = settings.expose_channels || [];
    var channels = state.channels || [];
    if (!channels.length) {
      box.innerHTML = '<span class="muted small">Add a channel first to expose its messages.</span>';
    } else {
      box.innerHTML = channels.map(function (ch) {
        var checked = exposed.indexOf(ch.name) >= 0 ? " checked" : "";
        return '<label><input type="checkbox" class="expose-channel" value="' + esc(ch.name) + '"' + checked + '> ' + esc(ch.name) + '</label>';
      }).join("");
    }
    if (!radioFilled) {
      var r = state.radio || {};
      if (r.freq_khz) $("radioFreq").value = (Number(r.freq_khz) / 1000).toFixed(3);
      if (r.bw_hz) $("radioBw").value = Number(r.bw_hz) / 1000;
      if (r.sf) $("radioSf").value = r.sf;
      if (r.cr) $("radioCr").value = r.cr;
      if (r.tx_power != null) $("radioTx").value = r.tx_power;
      if (r.preamble != null) $("radioPreamble").value = r.preamble;
      radioFilled = true;
    }
  }

  function render() {
    if (!state) return;
    renderOverview();
    renderTokens();
    renderChannels();
    renderContacts();
    renderWebhooks();
    renderSettings();
  }

  async function loadState() {
    if (loading) return;
    loading = true;
    try {
      state = await api("/api/state");
      render();
    } catch (e) {
      notice(e.message || "Could not load state");
    } finally {
      loading = false;
    }
  }

  async function refresh() {
    notice("");
    await loadState();
  }

  function selectedScopes(prefix) {
    var out = [];
    if ($(prefix + "Read").checked) out.push("read");
    if ($(prefix + "Send").checked) out.push("send");
    if ($(prefix + "Manage").checked) out.push("manage");
    return out;
  }

  async function withAction(fn, success) {
    notice("");
    try {
      await fn();
      if (success) notice(success);
      await refresh();
    } catch (e) {
      notice(e.message || "Request failed");
    }
  }

  function bindForms() {
    $("loginForm").addEventListener("submit", async function (ev) {
      ev.preventDefault();
      try {
        await api("/api/session", "POST", {password: $("loginPassword").value});
        await showApp();
      } catch (e) {
        showLogin(e.message || "Sign in failed");
      }
    });
    $("refreshBtn").addEventListener("click", refresh);
    $("managerBtn").addEventListener("click", async function () {
      if (!window.confirm("Return to manager mode?")) return;
      try {
        await api("/api/manager", "POST", {});
        show("rebootOverlay", true);
        setTimeout(function () { window.location.href = "/"; }, 8000);
      } catch (e) { notice(e.message); }
    });
    $("pairingForm").addEventListener("submit", async function (ev) {
      ev.preventDefault();
      notice("");
      try {
        var scopes = selectedScopes("pairScope");
        if (!scopes.length) throw new Error("Select at least one scope");
        var res = await api("/api/pairing", "POST", {name: $("pairingName").value, scopes: scopes});
        var box = $("pairingResult");
        box.innerHTML = '<span class="eyebrow">Pairing code</span><h2 class="token-output" style="font-size:24px">' + esc(res.code) +
          '</h2><p class="muted small">Valid for ' + esc(res.expires_in_s) + ' seconds for ' + esc(res.name) + ' (' + esc(res.scopes.join(", ")) + ').</p>';
        show("pairingResult", true);
        await refresh();
      } catch (e) { notice(e.message || "Could not create pairing code"); }
    });
    $("tokenForm").addEventListener("submit", async function (ev) {
      ev.preventDefault();
      notice("");
      try {
        var scopes = selectedScopes("token");
        if (!scopes.length) throw new Error("Select at least one scope");
        var res = await api("/api/tokens", "POST", {name: $("tokenName").value, scopes: scopes});
        var box = $("tokenResult");
        box.innerHTML = '<span class="eyebrow">Token created once</span><p class="muted small">Copy this token for ' + esc(res.name) +
          '. It cannot be shown again.</p><div class="token-output" style="margin-top:8px">' + esc(res.token) + '</div>';
        show("tokenResult", true);
        await refresh();
      } catch (e) { notice(e.message || "Could not create token"); }
    });
    $("channelForm").addEventListener("submit", async function (ev) {
      ev.preventDefault();
      await withAction(async function () {
        var doc = {name: $("channelName").value};
        var psk = $("channelPsk").value.trim();
        if (psk) doc.psk = psk;
        await api("/api/channels", "POST", doc);
        $("channelName").value = "";
        $("channelPsk").value = "";
      }, "Channel added");
    });
    $("contactForm").addEventListener("submit", async function (ev) {
      ev.preventDefault();
      await withAction(async function () {
        await api("/api/contacts", "POST", {
          name: $("contactName").value,
          pubkey: $("contactPubkey").value,
          type: parseInt($("contactType").value || "1", 10),
        });
        $("contactName").value = "";
        $("contactPubkey").value = "";
      }, "Contact added");
    });
    $("webhookForm").addEventListener("submit", async function (ev) {
      ev.preventDefault();
      notice("");
      try {
        var events = [];
        var nodes = document.querySelectorAll(".webhook-event");
        for (var i = 0; i < nodes.length; i++) if (nodes[i].checked) events.push(nodes[i].value);
        if (!events.length) throw new Error("Select at least one event");
        var doc = {
          name: $("webhookName").value,
          url: $("webhookUrl").value,
          events: events,
          verify_tls: $("webhookVerifyTls").checked,
        };
        var secret = $("webhookSecret").value;
        if (secret) doc.secret = secret;
        var res = await api("/api/webhooks", "POST", doc);
        if (res.secret_once) {
          var box = $("webhookResult");
          box.innerHTML = '<span class="eyebrow">Webhook created</span><p class="muted small">Configure this secret in the receiver. It cannot be shown again.</p><div class="token-output" style="margin-top:8px">' + esc(res.secret_once) + '</div>';
          show("webhookResult", true);
        }
        $("webhookUrl").value = "";
        $("webhookSecret").value = "";
        await refresh();
      } catch (e) { notice(e.message || "Could not create webhook"); }
    });
    $("settingsForm").addEventListener("submit", async function (ev) {
      ev.preventDefault();
      await withAction(async function () {
        var selected = [];
        var nodes = document.querySelectorAll(".expose-channel");
        for (var i = 0; i < nodes.length; i++) if (nodes[i].checked) selected.push(nodes[i].value);
        await api("/api/settings", "POST", {
          name: $("nodeName").value,
          channels: selected,
          allow_dms: $("allowDms").checked,
        });
      }, "Settings saved");
    });
    $("radioForm").addEventListener("submit", async function (ev) {
      ev.preventDefault();
      radioFilled = false;
      await withAction(async function () {
        await api("/api/radio", "POST", {
          freq_mhz: parseFloat($("radioFreq").value),
          bw_hz: Math.round(parseFloat($("radioBw").value) * 1000),
          sf: parseInt($("radioSf").value, 10),
          cr: parseInt($("radioCr").value, 10),
          tx_power: parseInt($("radioTx").value, 10),
          preamble: parseInt($("radioPreamble").value, 10),
        });
      }, "Radio settings applied");
    });
    document.addEventListener("click", async function (ev) {
      var target = ev.target.closest ? ev.target.closest("[data-action]") : null;
      if (!target) return;
      var action = target.getAttribute("data-action");
      var id = target.getAttribute("data-id");
      var name = target.getAttribute("data-name");
      var pubkey = target.getAttribute("data-pubkey");
      if (action === "revoke-token") {
        if (!window.confirm("Revoke this API token?")) return;
        await withAction(function () { return api("/api/tokens/" + encodeURIComponent(id), "DELETE"); }, "Token revoked");
      } else if (action === "remove-channel") {
        if (!window.confirm("Remove channel " + name + "?")) return;
        await withAction(function () { return api("/api/channels", "DELETE", {name: name}); }, "Channel removed");
      } else if (action === "remove-contact") {
        if (!window.confirm("Remove this contact?")) return;
        await withAction(function () { return api("/api/contacts", "DELETE", {pubkey: pubkey}); }, "Contact removed");
      } else if (action === "delete-webhook") {
        if (!window.confirm("Delete this webhook?")) return;
        await withAction(function () { return api("/api/webhooks/" + encodeURIComponent(id), "DELETE"); }, "Webhook deleted");
      } else if (action === "toggle-webhook") {
        var hooks = state.webhooks || [];
        var hook = null;
        for (var i = 0; i < hooks.length; i++) if (hooks[i].id === id) hook = hooks[i];
        if (!hook) return;
        await withAction(function () {
          return api("/api/webhooks/" + encodeURIComponent(id), "POST", {enabled: !hook.enabled});
        }, hook.enabled ? "Webhook disabled" : "Webhook enabled");
      }
    });
  }

  async function boot() {
    bindForms();
    try {
      var session = await api("/api/session");
      if (session.authenticated) await showApp();
      else showLogin();
    } catch (e) {
      showLogin(e.message || "Could not reach bridge");
    }
  }

  boot();
})();
