(function () {
  "use strict";

  var $ = function (id) { return document.getElementById(id); };
  var state = null;
  var loading = false;
  var formsFilled = false;
  var pollTask = null;
  var nav = null;
  var topbar = null;
  var auth = null;

  function esc(value) {
    return McmpyUI.esc(value);
  }

  function notice(message, kind) {
    var el = $("notice");
    if (!el) return;
    if (!message) {
      el.hidden = true;
      el.textContent = "";
      return;
    }
    el.className = "mc-banner " + (kind === "danger" ? "mc-banner-danger" : (kind === "warn" ? "mc-banner-warn" : "mc-banner-info"));
    el.textContent = message;
    el.hidden = false;
  }

  async function api(path, method, doc) {
    return McmpyUI.request(path, {
      method: method || "GET",
      body: doc
    });
  }

  function apiError(err) {
    if (err && err.doc && err.doc.error) return err.doc.error;
    return (err && err.message) || String(err);
  }

  function fmtEpoch(epoch) {
    if (!epoch) return "never";
    return McmpyUI.format.dateTime(epoch);
  }

  function fmtSeconds(value) {
    if (value == null) return "not scheduled";
    return McmpyUI.format.duration(value);
  }

  function setBadge(id, text, tone) {
    var el = $(id);
    if (!el) return;
    el.className = "mc-badge mc-badge-mono" + (tone ? " mc-badge-" + tone : "");
    el.textContent = text;
  }

  function dataRow(label, value) {
    return "<div><dt>" + esc(label) + "</dt><dd>" +
      esc(value == null || value === "" ? "-" : value) + "</dd></div>";
  }

  function fillChannelSelect(id, current, includeBlank) {
    var select = $(id);
    if (!select) return;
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
    if (!state) return;
    var identity = state.identity || {};
    var settings = state.settings || {};
    var status = state.status || {};
    var limits = state.limits || {};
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

    var stateName = status.state || "idle";
    var stateTone = stateName === "error" ? "danger" : (stateName === "ok" ? "ok" : (stateName === "fetching" ? "info" : ""));
    setBadge("stateChip", "State " + stateName, stateTone);
    setBadge("clockChip", status.clock_synced ? "Clock UTC" : "Clock not set", status.clock_synced ? "ok" : "warn");
    setBadge("jobsChip", "Jobs " + (status.pending_jobs || 0) + "/" + (limits.max_jobs || "-"), "");
    if ($("workerState")) {
      $("workerState").textContent = "Worker " + (status.worker || "stopped") + ", " +
        (status.pending_jobs || 0) + " queued, " + (status.jobs_dropped || 0) + " dropped";
    }

    var details = $("statusDetails");
    if (details) {
      var bits = [
        ["State", stateName],
        ["Last attempt", fmtEpoch(status.last_attempt)],
        ["Last success", fmtEpoch(status.last_success)],
        ["Last geocode", status.last_geocode || "-"],
        ["Last alert check", fmtEpoch(status.last_alert_check)],
        ["Last alert sent", fmtEpoch(status.last_alert_sent)],
        ["Alert baseline", status.alert_initialized ? "ready" : "pending"],
        ["Geocode cache", status.geocode_cache || 0],
        ["Forecast cache", status.forecast_cache || 0],
        ["Jobs dropped", status.jobs_dropped || 0]
      ];
      details.innerHTML = bits.map(function (pair) {
        return dataRow(pair[0], pair[1]);
      }).join("");
    }
  }

  function renderChannels() {
    if (!state) return;
    var list = $("channelList");
    var channels = state.channels || [];
    if (!channels.length) {
      list.innerHTML = '<p class="mc-empty-state inline">No channels configured.</p>';
      return;
    }
    list.innerHTML = '<table class="mc-table"><thead><tr><th>Name</th><th>Hash</th><th>Kind</th><th></th></tr></thead><tbody>' +
      channels.map(function (ch) {
        var label = "Remove channel " + ch.name;
        return "<tr><td>" + esc(ch.name) + "</td><td>" + esc(ch.hash) + "</td><td>" + esc(ch.kind) +
          '</td><td><button type="button" class="mc-icon-btn" data-action="remove-channel" data-name="' +
          esc(ch.name) + '" aria-label="' + esc(label) + '" title="' + esc(label) + '">' +
          McmpyUI.icon("close") + "</button></td></tr>";
      }).join("") + "</tbody></table>";
  }

  function renderActivity() {
    if (!state) return;
    var list = $("activityList");
    var items = state.activity || [];
    if (!items.length) {
      list.innerHTML = '<p class="mc-empty-state inline">No weather activity yet.</p>';
      return;
    }
    list.innerHTML = '<table class="mc-table"><thead><tr><th>Time</th><th>Kind</th><th>Outcome</th><th>Channel</th><th>Details</th></tr></thead><tbody>' +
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

  function fillSettings(force) {
    if (!state || (formsFilled && !force)) return;
    formsFilled = true;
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
  }

  async function loadState(forceForms) {
    if (loading) return;
    loading = true;
    try {
      state = await api("/api/state");
      renderOverview();
      renderChannels();
      renderActivity();
      fillSettings(Boolean(forceForms));
    } catch (err) {
      if ($("app") && $("app").hidden === false) notice(apiError(err), "danger");
      else throw err;
    } finally {
      loading = false;
    }
  }

  async function withAction(fn, success) {
    notice("");
    try {
      await fn();
      if (success) notice(success, "ok");
      await loadState(true);
    } catch (err) {
      notice(apiError(err), "danger");
    }
  }

  function onLeave() {
    if (pollTask) {
      pollTask.stop();
      pollTask = null;
    }
    state = null;
    loading = false;
    formsFilled = false;
    notice("");
    if ($("channelList")) $("channelList").innerHTML = "";
    if ($("activityList")) $("activityList").innerHTML = "";
  }

  function bind() {
    McmpyUI.enhance();
    nav = McmpyUI.nav({
      mount: "#mcNav",
      brand: {
        app: "Weather",
        subtitle: "Forecasts and alerts",
        href: "#overview",
        ariaLabel: "mcmpy Weather home"
      },
      label: "Weather sections",
      items: [
        { id: "overview", label: "Overview", href: "#overview" },
        { id: "channels", label: "Channels", href: "#channels" },
        { id: "activity", label: "Activity", href: "#activity" },
        { id: "settings", label: "Settings", href: "#settings" }
      ],
      onSelect: function (item) { nav.setActive(item.id); }
    });
    nav.setActive((location.hash || "#overview").replace("#", ""));
    topbar = McmpyUI.topbar({
      mount: "#mcTopbar",
      appName: "Weather",
      onSignOut: function () { if (auth) auth.signOut(); },
      restartMessage: "Restarting briefly interrupts Weather forecasts, schedules and alert checks."
    });

    window.addEventListener("hashchange", function () {
      var id = (location.hash || "#overview").replace("#", "");
      if (id && nav) nav.setActive(id);
    });
    $("refreshBtn").addEventListener("click", function () {
      notice("");
      loadState(true);
    });
    $("postNowBtn").addEventListener("click", function () {
      withAction(function () { return api("/api/post-now", "POST", {}); }, "Forecast queued");
    });
    $("checkAlertsBtn").addEventListener("click", function () {
      withAction(function () { return api("/api/alerts/check", "POST", {}); }, "Alert check queued");
    });
    $("channelForm").addEventListener("submit", function (ev) {
      ev.preventDefault();
      var doc = { name: $("channelName").value };
      var psk = $("channelPsk").value.trim();
      if (psk) doc.psk = psk;
      withAction(async function () {
        await api("/api/channels", "POST", doc);
        $("channelName").value = "";
        $("channelPsk").value = "";
      }, "Channel added");
    });
    $("settingsForm").addEventListener("submit", function (ev) {
      ev.preventDefault();
      var severities = [];
      var nodes = document.querySelectorAll(".alert-severity");
      for (var i = 0; i < nodes.length; i++) {
        if (nodes[i].checked) severities.push(nodes[i].value);
      }
      withAction(function () {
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
          alert_severities: severities
        });
      }, "Settings saved");
    });
    document.addEventListener("click", async function (ev) {
      var target = ev.target.closest ? ev.target.closest('[data-action="remove-channel"]') : null;
      if (!target) return;
      var name = target.getAttribute("data-name");
      var ok = await McmpyUI.confirm({
        eyebrow: "Channel",
        title: "Remove channel?",
        message: "Remove channel " + name + " from the weather companion?",
        confirmLabel: "Remove channel",
        danger: true
      });
      if (!ok) return;
      await withAction(function () {
        return api("/api/channels/remove", "POST", { name: name });
      }, "Channel removed");
    });
  }

  function boot() {
    bind();
    auth = McmpyUI.authFlow({
      app: "#app",
      boot: { text: "Connecting to weather" },
      errorText: "Could not reach weather",
      login: {
        brand: { app: "Weather" },
        eyebrow: "Protected weather",
        title: "Sign in to continue",
        description: "Enter the shared web password configured in manager mode.",
        note: { label: "CHANNEL FORECASTS", text: "Open-Meteo forecasts, wx city and zip lookups, scheduled digests and optional NWS alerts." }
      },
      onEnter: async function () {
        await loadState(true);
        if (pollTask) pollTask.stop();
        pollTask = McmpyUI.poll(function () { return loadState(false); }, 5000, {
          immediate: false,
          onError: function (err) { notice(apiError(err), "danger"); }
        });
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
