(function () {
  "use strict";

  var $ = function (id) { return document.getElementById(id); };
  var state = null;
  var pollTimer = null;
  var editingSlot = null;
  var formsFilled = false;
  var loading = false;
  var topbar = null;
  var nav = null;
  var auth = null;

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (ch) {
      return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[ch];
    });
  }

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
    return McmpyUI.request(path, {
      method: method || "GET",
      body: doc
    });
  }

  function badge(stateName) {
    var labels = {
      disabled: "Disabled",
      waiting_clock: "Waiting for clock",
      connecting: "Connecting",
      connected: "Connected",
      backoff: "Retrying"
    };
    var cls = "mc-badge";
    if (stateName === "connected") cls += " mc-badge-ok";
    else if (stateName === "connecting" || stateName === "waiting_clock") cls += " mc-badge-info";
    else if (stateName === "backoff") cls += " mc-badge-danger";
    return '<span class="' + cls + '">' + esc(labels[stateName] || stateName || "Unknown") + "</span>";
  }

  function renderOverview(data) {
    var identity = data.identity || {};
    var counts = data.counts || {};
    var settings = data.settings || {};
    var brokers = data.brokers || [];
    var enabled = brokers.filter(function (b) { return b.enabled; });
    var up = enabled.filter(function (b) { return b.runtime && b.runtime.connected; });

    $("identityName").textContent = identity.name || "-";
    $("identityKey").textContent = identity.pubkey || "-";
    $("identityRole").textContent = (identity.role || "companion") + ", repeat off, no companion transports";
    $("captureCount").textContent = String(counts.captured || 0);
    $("captureBreakdown").textContent = (counts.received || 0) + " received, " + (counts.transmitted || 0) + " transmitted";
    $("dropBreakdown").textContent = (counts.queue_drops || 0) + " queue drops";
    $("brokerUpCount").textContent = up.length + " / " + enabled.length;
    $("brokerUpNote").textContent = enabled.length ? (up.length ? "Publishing is active" : "Waiting for broker connections") : "No brokers enabled";
    $("originValue").textContent = settings.origin || "-";
    $("regionValue").textContent = settings.iata ? "Region " + settings.iata : "Region not set";

    var wifi = data.network || {};
    var wifiOk = Boolean(wifi.mode && wifi.mode !== "off" && wifi.mode !== "unavailable");
    var clock = data.clock || {};
    var checks = {
      wifi: wifiOk,
      clock: Boolean(clock.synced),
      iata: Boolean(settings.iata),
      broker: enabled.length > 0
    };
    Array.prototype.forEach.call($("setupChecklist").querySelectorAll("li"), function (item) {
      var key = item.getAttribute("data-check");
      item.className = checks[key] ? "ok" : "attention";
    });

    $("wifiChip").textContent = "WiFi " + (wifi.mode || "off");
    $("wifiChip").className = "mc-badge mc-badge-mono " + (wifiOk ? "mc-badge-ok" : "mc-badge-warn");
    $("clockChip").textContent = clock.synced ? "Clock UTC" : "Clock not set";
    $("clockChip").className = "mc-badge mc-badge-mono " + (clock.synced ? "mc-badge-ok" : "mc-badge-warn");
    $("queueChip").textContent = "Queue " + (counts.queue_len || 0) + "/" + (counts.queue_capacity || 0);

  }

  function brokerCard(b) {
    var rt = b.runtime || {};
    var check = rt.check || {};
    var configured = Boolean(b.url);
    var authLabel = b.auth === "jwt" ? "Observer JWT" : (b.auth === "password" ? "Username/password" : "No authentication");
    var region = b.iata ? b.iata + " (slot)" : "default region";
    var tlsNote = "";
    if (!b.verify_tls) tlsNote = '<span class="mc-badge mc-badge-warn">Unverified TLS</span>';
    if (/^(mqtt|ws):/i.test(b.url || "")) tlsNote += ' <span class="mc-badge mc-badge-danger">Unencrypted</span>';
    var checkHtml = "";
    if (check.state === "checking") checkHtml = '<span class="mc-badge mc-badge-info">Check running</span>';
    else if (check.state === "ok") checkHtml = '<span class="mc-badge mc-badge-ok">Check passed</span>';
    else if (check.state === "failed") {
      checkHtml = '<span class="mc-badge mc-badge-danger">Check failed</span><div class="broker-error">' + esc(check.error) + "</div>";
    }
    var error = rt.last_error ? '<div class="broker-error">' + esc(rt.last_error) + "</div>" : "";
    var toggleLabel = b.enabled ? "Disable" : "Enable";
    var toggle = configured ? '<button type="button" class="mc-btn" data-broker-action="toggle" data-slot="' + b.slot + '" data-enable="' + (b.enabled ? "0" : "1") + '">' + toggleLabel + "</button>" : "";
    return '<article class="mc-panel broker-card' + (configured ?"" : " empty-slot") + '">' +
      '<div class="broker-top"><div><div class="broker-name">Broker ' + b.slot + "</div>" +
      '<div class="broker-url">' + esc(configured ? b.url : "Not configured") + "</div></div>" +
      "<div>" + badge(b.enabled ? rt.state : "disabled") + " " + tlsNote + "</div></div>" +
      '<div class="broker-meta"><span>' + esc(authLabel) + "</span><span>Region " + esc(region) + "</span>" +
      "<span>" + esc(b.topic) + "</span></div>" +
      checkHtml + error +
      '<div class="broker-stats"><div><span>Published</span><strong>' + (rt.published || 0) + "</strong></div>" +
      "<div><span>Skipped</span><strong>" + (rt.skipped || 0) + "</strong></div>" +
      "<div><span>Dropped</span><strong>" + (rt.dropped || 0) + "</strong></div></div>" +
      '<div class="broker-actions">' + toggle +
      '<span class="spacer"></span><button type="button" class="mc-btn" data-broker-action="edit" data-slot="' + b.slot + '">' +
      (configured ? "Edit" : "Configure") + "</button></div></article>";
  }

  function renderBrokers(data) {
    $("brokerList").innerHTML = (data.brokers || []).map(brokerCard).join("");
  }

  function renderActivity(data) {
    var rows = data.activity || [];
    $("activityEmpty").hidden = rows.length > 0;
    $("activityBody").innerHTML = rows.map(function (row) {
      var time = row.time || "";
      var clockPart = time.length >= 19 ? time.slice(11, 19) : time;
      return "<tr><td>" + esc(clockPart) + "</td><td>" + esc(row.direction.toUpperCase()) + "</td><td>" +
        esc(row.hash) + "</td><td>" + esc(row.packet_type) + "</td><td>" + esc(row.route) + "</td><td>" +
        esc(row.len) + "</td><td>" + esc(row.snr == null ? "-" : row.snr) + "</td><td>" +
        esc(row.rssi == null ? "-" : row.rssi) + "</td></tr>";
    }).join("");
  }

  function fillForms(data, force) {
    if (formsFilled && !force) return;
    formsFilled = true;
    var settings = data.settings || {};
    $("settingName").value = settings.name || "";
    $("settingOrigin").value = settings.origin || "";
    $("settingIata").value = settings.iata || "";
    $("settingStatusInt").value = settings.status_interval_s || 60;
    $("settingNeighInt").value = settings.neighbors_interval_s || 900;
    $("settingNeighbors").checked = settings.neighbors_enabled !== false;
  }

  async function loadState(forceForms) {
    if (loading) return;
    loading = true;
    try {
      var data = await api("/api/state");
      state = data;
      renderOverview(data);
      renderBrokers(data);
      renderActivity(data);
      fillForms(data, Boolean(forceForms));
    } catch (err) {
      if ($("app").hidden === false) notice(err.message || String(err));
      else throw err;
    } finally {
      loading = false;
    }
  }

  function brokerBySlot(slot) {
    var list = (state && state.brokers) || [];
    for (var i = 0; i < list.length; i++) {
      if (list[i].slot === slot) return list[i];
    }
    return null;
  }

  function updateAuthFields() {
    var mode = $("bAuth").value;
    Array.prototype.forEach.call(document.querySelectorAll("[data-auth]"), function (el) {
      el.hidden = el.getAttribute("data-auth") !== mode;
    });
  }

  function updateTlsWarning() {
    var warning = $("bTlsWarning");
    var url = $("bUrl").value.trim();
    if (!$("bVerifyTls").checked) {
      warning.textContent = "Unverified TLS is enabled for this broker. An attacker on the network can read broker credentials and observer traffic.";
      warning.hidden = false;
    } else if (/^(mqtt|ws):/i.test(url)) {
      warning.textContent = "This URL is unencrypted. Credentials and observer traffic can be read on the network.";
      warning.hidden = false;
    } else {
      warning.hidden = true;
    }
  }

  function openBroker(slot) {
    var b = brokerBySlot(slot);
    if (!b) return;
    editingSlot = slot;
    $("brokerDialogEyebrow").textContent = "Broker " + slot;
    $("brokerDialogTitle").textContent = b.url ? "Edit broker" : "Configure broker";
    $("bEnabled").checked = Boolean(b.enabled);
    $("bUrl").value = b.url || "";
    $("bAuth").value = b.auth || "none";
    $("bIata").value = b.iata || "";
    $("bUsername").value = b.username || "";
    $("bPassword").value = "";
    $("bPassword").placeholder = b.password_set ? "Saved (leave blank to keep)" : "No password saved";
    $("bAudience").value = b.audience || "";
    $("bOwner").value = b.owner || "";
    $("bEmail").value = b.email || "";
    $("bTopic").value = b.topic || "meshcore/{iata}/{device}/{type}";
    $("bVerifyTls").checked = b.verify_tls !== false;
    $("brokerError").hidden = true;
    $("brokerError").textContent = "";
    updateAuthFields();
    updateTlsWarning();
    McmpyUI.openDialog($("brokerDialog"));
  }

  function closeBroker() {
    McmpyUI.closeDialog($("brokerDialog"));
    editingSlot = null;
  }

  function brokerFormDoc() {
    var doc = {
      enabled: $("bEnabled").checked,
      url: $("bUrl").value.trim(),
      auth: $("bAuth").value,
      username: $("bUsername").value.trim(),
      audience: $("bAudience").value.trim(),
      owner: $("bOwner").value.trim(),
      email: $("bEmail").value.trim(),
      topic: $("bTopic").value.trim(),
      iata: $("bIata").value.trim().toUpperCase(),
      verify_tls: $("bVerifyTls").checked
    };
    var password = $("bPassword").value;
    if (password) doc.password = password;
    return doc;
  }

  function showBrokerError(err) {
    $("brokerError").textContent = err.message || String(err);
    $("brokerError").hidden = false;
  }

  async function saveBroker(checkAfter) {
    if (editingSlot == null) return;
    $("brokerSave").disabled = true;
    $("brokerCheck").disabled = true;
    try {
      await api("/api/brokers/" + editingSlot, "POST", brokerFormDoc());
      if (checkAfter) {
        await api("/api/brokers/" + editingSlot + "/check", "POST", {});
      }
      closeBroker();
      await loadState(true);
    } catch (err) {
      showBrokerError(err);
    } finally {
      $("brokerSave").disabled = false;
      $("brokerCheck").disabled = false;
    }
  }

  async function resetBroker() {
    if (editingSlot == null) return;
    var ok = await McmpyUI.confirm({
      eyebrow: "Broker " + editingSlot,
      title: "Reset broker " + editingSlot + "?",
      message: "Its URL and credentials will be removed.",
      confirmLabel: "Reset slot",
      danger: true
    });
    if (!ok) return;
    try {
      await api("/api/brokers/" + editingSlot, "DELETE");
      closeBroker();
      await loadState(true);
    } catch (err) {
      showBrokerError(err);
    }
  }

  async function toggleBroker(slot, enable) {
    try {
      await api("/api/brokers/" + slot, "POST", {enabled: enable});
      await loadState(true);
    } catch (err) {
      notice(err.message || String(err));
    }
  }

  async function saveSettings(event) {
    event.preventDefault();
    try {
      var doc = {
        name: $("settingName").value.trim(),
        origin: $("settingOrigin").value.trim(),
        iata: $("settingIata").value.trim().toUpperCase(),
        status_interval_s: Number($("settingStatusInt").value),
        neighbors_interval_s: Number($("settingNeighInt").value),
        neighbors_enabled: $("settingNeighbors").checked
      };
      await api("/api/settings", "POST", doc);
      notice("Observer settings saved.");
      await loadState(true);
    } catch (err) {
      notice(err.message || String(err));
    }
  }

  async function syncClock() {
    try {
      await api("/api/time/sync", "POST", {});
      notice("Clock synchronisation started. Broker uplinks resume when UTC time is valid.");
      await loadState();
    } catch (err) {
      notice(err.message || String(err));
    }
  }

  function onLeave() {
    if (pollTimer) {
      pollTimer.stop();
      pollTimer = null;
    }
    state = null;
    editingSlot = null;
    formsFilled = false;
    loading = false;
    notice("");
  }

  function bind() {
    McmpyUI.enhance();
    nav = McmpyUI.nav({
      mount: "#mcNav",
      brand: {
        app: "Observer",
        subtitle: "Companion role, receive only",
        href: "#overview",
        ariaLabel: "mcmpy Observer home"
      },
      label: "Observer sections",
      items: [
        { id: "overview", label: "Overview", href: "#overview" },
        { id: "brokers", label: "Brokers", href: "#brokers" },
        { id: "settings", label: "Settings", href: "#settings" },
        { id: "activity", label: "Activity", href: "#activity" }
      ],
      onSelect: function (item) { nav.setActive(item.id); }
    });
    nav.setActive((location.hash || "#overview").replace("#", ""));
    topbar = McmpyUI.topbar({
      mount: "#mcTopbar",
      appName: "Observer",
      onSignOut: function () { if (auth) auth.signOut(); },
      restartMessage: "Restarting applies pending changes and briefly interrupts observer capture and broker uplinks."
    });
    $("brokerList").addEventListener("click", function (event) {
      var target = event.target.closest("[data-broker-action]");
      if (!target) return;
      var slot = Number(target.getAttribute("data-slot"));
      var action = target.getAttribute("data-broker-action");
      if (action === "edit") openBroker(slot);
      else if (action === "toggle") toggleBroker(slot, target.getAttribute("data-enable") === "1");
    });
    $("brokerForm").addEventListener("submit", function (event) {
      event.preventDefault();
      saveBroker(false);
    });
    $("brokerCheck").addEventListener("click", function () { saveBroker(true); });
    $("brokerReset").addEventListener("click", resetBroker);
    $("brokerClose").addEventListener("click", closeBroker);
    $("brokerCancel").addEventListener("click", closeBroker);
    $("brokerDialog").addEventListener("close", function () { editingSlot = null; });
    $("bAuth").addEventListener("change", updateAuthFields);
    $("bVerifyTls").addEventListener("change", updateTlsWarning);
    $("bUrl").addEventListener("input", updateTlsWarning);
    $("settingsForm").addEventListener("submit", saveSettings);
    $("syncTimeBtn").addEventListener("click", syncClock);
    $("refreshBtn").addEventListener("click", function () { loadState(true); });
  }

  function boot() {
    bind();
    auth = McmpyUI.authFlow({
      app: "#app",
      boot: { text: "Connecting to observer" },
      errorText: "Could not reach the observer",
      login: {
        brand: { app: "Observer" },
        eyebrow: "Protected observer",
        title: "Sign in to continue",
        description: "Enter the shared web password configured in manager mode.",
        note: { label: "PACKET OBSERVER", text: "Receive-only capture with up to six MQTT uplinks. Configured and served entirely by the device." }
      },
      onEnter: async function () {
        await loadState();
        if (pollTimer) pollTimer.stop();
        pollTimer = McmpyUI.poll(loadState, 2500, { immediate: false });
      },
      onLeave: onLeave,
      onSession: function (session) {
        if (topbar) topbar.setSignOutVisible(!!(session && session.auth_required));
      }
    });
    auth.start();
  }

  boot();
})();
