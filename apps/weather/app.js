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

  function fmtEpoch(epoch) {
    if (!epoch) return "never";
    try { return new Date(Number(epoch) * 1000).toLocaleString(); }
    catch (e) { return String(epoch); }
  }

  function fmtSeconds(value) {
    if (value == null) return "not scheduled";
    var s = Math.max(0, Math.floor(Number(value)));
    if (s >= 86400) return Math.floor(s / 86400) + "d " + Math.floor((s % 86400) / 3600) + "h";
    if (s >= 3600) return Math.floor(s / 3600) + "h " + Math.floor((s % 3600) / 60) + "m";
    if (s >= 60) return Math.floor(s / 60) + "m " + (s % 60) + "s";
    return s + "s";
  }

  function fillChannelSelect(id, current, includeBlank) {
    var select = $(id);
    var channels = state.channels || [];
    var html = "";
    if (includeBlank) html += '<option value="">No channel</option>';
    var found = false;
    channels.forEach(function (ch) {
      var selected = ch.name === current ? " selected" : "";
      if (selected) found = true;
      html += '<option value="' + esc(ch.name) + '"' + selected + ">" + esc(ch.name) + "</option>";
    });
    if (current && !found) {
      html += '<option value="' + esc(current) + '" selected>' + esc(current) + "</option>";
    }
    select.innerHTML = html;
  }

  function renderOverview() {
    var identity = state.identity || {};
    var settings = state.settings || {};
    var status = state.status || {};
    $("identityName").textContent = identity.name || "-";
    $("identityKey").textContent = identity.pubkey || "-";
    $("identityRole").textContent = (identity.role || "companion") + ", repeat off, headless";
    $("lastWeather").textContent = status.last_weather || "-";
    $("lastMessage").textContent = status.last_message || "No message yet";
    $("lastError").hidden = !status.last_error;
    $("lastError").textContent = status.last_error ? ("Last error: " + status.last_error) : "";

    $("scheduleSummary").textContent = settings.schedule_enabled ? "Every " + fmtSeconds(settings.schedule_interval_s) : "Disabled";
    $("scheduleNext").textContent = status.next_schedule_in_s != null ? ("Next in " + fmtSeconds(status.next_schedule_in_s)) : "No scheduled post";
    $("scheduleChannel").textContent = settings.channel ? ("Channel " + settings.channel) : "Channel not set";

    $("alertsSummary").textContent = settings.alerts_enabled ? "Every " + fmtSeconds(settings.alert_interval_s) : "Disabled";
    $("alertsNext").textContent = status.next_alert_in_s != null ? ("Next in " + fmtSeconds(status.next_alert_in_s)) : "No checks";
    $("alertsError").hidden = !status.last_alert_error;
    $("alertsError").textContent = status.last_alert_error ? ("Alert error: " + status.last_alert_error) : "";

    $("statusChip").textContent = "State " + (status.state || "idle");
    $("clockChip").textContent = status.clock_synced ? "Clock synced" : "Clock not synced";
    $("nextChip").textContent = "Jobs " + (status.pending_jobs || 0);
    $("sideState").textContent = "Weather " + (status.worker || "stopped");
    $("sideSummary").textContent = (state.channels || []).length + " channels, " + (status.forecast_cache || 0) + " cached forecasts";
    $("sideDot").className = "dot " + (status.last_error ? "warn" : "ok");
    $("workerState").textContent = "Worker " + (status.worker || "stopped") + ", " + (status.pending_jobs || 0) + " queued, " + (status.jobs_dropped || 0) + " dropped";

    var details = $("statusDetails");
    if (details) {
      var bits = [
        ["State", status.state || "idle"],
        ["Last attempt", fmtEpoch(status.last_attempt)],
        ["Last success", fmtEpoch(status.last_success)],
        ["Last geocode", status.last_geocode || "-"],
        ["Last alert check", fmtEpoch(status.last_alert_check)],
        ["Last alert sent", fmtEpoch(status.last_alert_sent)],
        ["Alert baseline", status.alert_initialized ? "ready" : "pending"],
        ["Geocode cache", status.geocode_cache || 0],
        ["Forecast cache", status.forecast_cache || 0],
        ["Jobs dropped", status.jobs_dropped || 0],
      ];
      details.innerHTML = bits.map(function (pair) {
        return "<span><strong>" + esc(pair[0]) + ":</strong> " + esc(pair[1]) + "</span>";
      }).join("");
    }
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
        return "<tr><td>" + esc(ch.name) + "</td><td>" + esc(ch.hash) + "</td><td>" + esc(ch.kind) +
          '</td><td><button type="button" class="btn danger-ghost" data-action="remove-channel" data-name="' + esc(ch.name) + '">Remove</button></td></tr>';
      }).join("") + "</tbody></table>";
  }

  function renderActivity() {
    var list = $("activityList");
    var items = state.activity || [];
    if (!items.length) {
      list.innerHTML = '<p class="empty">No weather activity yet.</p>';
      return;
    }
    list.innerHTML = '<table><thead><tr><th>Time</th><th>Kind</th><th>Outcome</th><th>Channel</th><th>Details</th></tr></thead><tbody>' +
      items.slice().reverse().map(function (item) {
        var details = item.text || "";
        if (!details && item.query) details = item.query;
        if (!details && item.error) details = item.error;
        if (!details && item.active != null) details = item.active + " active";
        return "<tr><td>" + esc(fmtEpoch(item.epoch)) + "</td><td>" + esc(item.kind) +
          "</td><td>" + esc(item.outcome) + "</td><td>" + esc(item.channel || "") +
          "</td><td>" + esc(details) + "</td></tr>";
      }).join("") + "</tbody></table>";
  }

  function renderSettings() {
    var settings = state.settings || {};
    $("settingName").value = settings.name || "";
    $("settingSender").value = settings.sender_name || "";
    $("settingLocation").value = settings.location_query || "";
    $("settingUnits").value = settings.units || "metric";
    fillChannelSelect("settingChannel", settings.channel || "", true);
    fillChannelSelect("settingAlertsChannel", settings.alerts_channel || "", true);
    $("settingCommands").checked = !!settings.commands_enabled;
    $("settingErrorReplies").checked = !!settings.error_replies;
    $("settingScheduleEnabled").checked = !!settings.schedule_enabled;
    $("settingScheduleInterval").value = settings.schedule_interval_s || 3600;
    $("settingQuietEnabled").checked = !!settings.quiet_enabled;
    $("settingQuietStart").value = settings.quiet_start;
    $("settingQuietEnd").value = settings.quiet_end;
    $("settingAlertsEnabled").checked = !!settings.alerts_enabled;
    $("settingAlertInterval").value = settings.alert_interval_s || 300;
    var severities = settings.alert_severities || [];
    var nodes = document.querySelectorAll(".alert-severity");
    for (var i = 0; i < nodes.length; i++) {
      nodes[i].checked = severities.indexOf(nodes[i].value) >= 0;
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
    renderChannels();
    renderActivity();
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

  async function withAction(fn, success) {
    notice("");
    try {
      await fn();
      if (success) notice(success);
      await loadState();
    } catch (e) {
      notice(e.message || "Request failed");
    }
  }

  function bind() {
    $("loginForm").addEventListener("submit", async function (ev) {
      ev.preventDefault();
      try {
        await api("/api/session", "POST", {password: $("loginPassword").value});
        await showApp();
      } catch (e) {
        showLogin(e.message || "Sign in failed");
      }
    });
    $("refreshBtn").addEventListener("click", function () { notice(""); loadState(); });
    $("managerBtn").addEventListener("click", async function () {
      if (!window.confirm("Return to manager mode?")) return;
      try {
        await api("/api/manager", "POST", {});
        show("rebootOverlay", true);
        setTimeout(function () { window.location.href = "/"; }, 8000);
      } catch (e) { notice(e.message); }
    });
    $("postNowBtn").addEventListener("click", function () {
      withAction(function () { return api("/api/post-now", "POST", {}); }, "Forecast queued");
    });
    $("checkAlertsBtn").addEventListener("click", function () {
      withAction(function () { return api("/api/alerts/check", "POST", {}); }, "Alert check queued");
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
    $("settingsForm").addEventListener("submit", async function (ev) {
      ev.preventDefault();
      var severities = [];
      var nodes = document.querySelectorAll(".alert-severity");
      for (var i = 0; i < nodes.length; i++) if (nodes[i].checked) severities.push(nodes[i].value);
      await withAction(function () {
        return api("/api/settings", "POST", {
          name: $("settingName").value,
          sender_name: $("settingSender").value,
          location_query: $("settingLocation").value,
          units: $("settingUnits").value,
          channel: $("settingChannel").value,
          alerts_channel: $("settingAlertsChannel").value,
          commands_enabled: $("settingCommands").checked,
          error_replies: $("settingErrorReplies").checked,
          schedule_enabled: $("settingScheduleEnabled").checked,
          schedule_interval_s: parseInt($("settingScheduleInterval").value, 10),
          quiet_enabled: $("settingQuietEnabled").checked,
          quiet_start: parseInt($("settingQuietStart").value, 10),
          quiet_end: parseInt($("settingQuietEnd").value, 10),
          alerts_enabled: $("settingAlertsEnabled").checked,
          alert_interval_s: parseInt($("settingAlertInterval").value, 10),
          alert_severities: severities,
        });
      }, "Settings saved");
    });
    $("radioForm").addEventListener("submit", async function (ev) {
      ev.preventDefault();
      radioFilled = false;
      await withAction(function () {
        return api("/api/radio", "POST", {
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
      if (target.getAttribute("data-action") === "remove-channel") {
        var name = target.getAttribute("data-name");
        if (!window.confirm("Remove channel " + name + "?")) return;
        await withAction(function () { return api("/api/channels/remove", "POST", {name: name}); }, "Channel removed");
      }
    });
  }

  async function boot() {
    bind();
    try {
      var session = await api("/api/session");
      if (session.authenticated) await showApp();
      else showLogin();
    } catch (e) {
      showLogin(e.message || "Could not reach weather");
    }
  }

  boot();
})();
