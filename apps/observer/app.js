(function () {
  "use strict";

  var $ = function (id) { return document.getElementById(id); };
  var state = null;
  var pollTimer = null;
  var editingSlot = null;
  var formsFilled = false;
  var loading = false;

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (ch) {
      return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[ch];
    });
  }

  function show(id, visible) {
    $(id).hidden = !visible;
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
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
    show("boot", false);
    show("app", false);
    show("login", true);
    $("loginError").hidden = !message;
    $("loginError").textContent = message || "";
    setTimeout(function () { try { $("loginPassword").focus(); } catch (e) {} }, 20);
  }

  async function showApp() {
    show("boot", false);
    show("login", false);
    show("app", true);
    await loadState();
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(function () {
      if (!document.hidden) loadState();
    }, 2500);
  }

  function badge(stateName) {
    var labels = {
      disabled: "Disabled",
      waiting_clock: "Waiting for clock",
      connecting: "Connecting",
      connected: "Connected",
      backoff: "Retrying"
    };
    var cls = "badge";
    if (stateName === "connected") cls += " ok";
    else if (stateName === "connecting" || stateName === "waiting_clock") cls += " info";
    else if (stateName === "backoff") cls += " error";
    return '<span class="' + cls + '">' + esc(labels[stateName] || stateName || "Unknown") + "</span>";
  }

  function boolChip(ok, text) {
    return '<span class="chip ' + (ok ? "ok" : "warn") + '">' + esc(text) + "</span>";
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
    var radio = data.radio || {};
    var checks = {
      wifi: wifiOk,
      clock: Boolean(clock.synced),
      radio: Boolean(radio.freq_khz),
      iata: Boolean(settings.iata),
      broker: enabled.length > 0
    };
    Array.prototype.forEach.call($("setupChecklist").querySelectorAll("li"), function (item) {
      var key = item.getAttribute("data-check");
      item.className = checks[key] ? "ok" : "attention";
    });

    $("wifiChip").textContent = "WiFi " + (wifi.mode || "off");
    $("wifiChip").className = "chip " + (wifiOk ? "ok" : "warn");
    $("clockChip").textContent = clock.synced ? "Clock UTC" : "Clock not set";
    $("clockChip").className = "chip " + (clock.synced ? "ok" : "warn");
    $("queueChip").textContent = "Queue " + (counts.queue_len || 0) + "/" + (counts.queue_capacity || 0);

    $("sideDot").className = "dot " + (up.length ? "ok" : (enabled.length ? "warn" : ""));
    if (!clock.synced) {
      $("sideState").textContent = "Waiting for clock";
      $("sideSummary").textContent = "Capturing without uplink";
    } else if (!enabled.length) {
      $("sideState").textContent = "Not publishing";
      $("sideSummary").textContent = "Add a broker to upload frames";
    } else if (up.length) {
      $("sideState").textContent = "Observing";
      $("sideSummary").textContent = up.length + " of " + enabled.length + " brokers connected";
    } else {
      $("sideState").textContent = "Connecting";
      $("sideSummary").textContent = "Waiting for enabled brokers";
    }
  }

  function brokerCard(b) {
    var rt = b.runtime || {};
    var check = rt.check || {};
    var configured = Boolean(b.url);
    var authLabel = b.auth === "jwt" ? "Observer JWT" : (b.auth === "password" ? "Username/password" : "No authentication");
    var region = b.iata ? b.iata + " (slot)" : "default region";
    var tlsNote = "";
    if (!b.verify_tls) tlsNote = '<span class="badge warn">Unverified TLS</span>';
    if (/^(mqtt|ws):/i.test(b.url || "")) tlsNote += ' <span class="badge error">Unencrypted</span>';
    var checkHtml = "";
    if (check.state === "checking") checkHtml = '<span class="badge info">Check running</span>';
    else if (check.state === "ok") checkHtml = '<span class="badge ok">Check passed</span>';
    else if (check.state === "failed") {
      checkHtml = '<span class="badge error">Check failed</span><div class="broker-error">' + esc(check.error) + "</div>";
    }
    var error = rt.last_error ? '<div class="broker-error">' + esc(rt.last_error) + "</div>" : "";
    var toggleLabel = b.enabled ? "Disable" : "Enable";
    var toggle = configured ? '<button type="button" class="btn" data-broker-action="toggle" data-slot="' + b.slot + '" data-enable="' + (b.enabled ? "0" : "1") + '">' + toggleLabel + "</button>" : "";
    return '<article class="card broker-card' + (configured ? "" : " empty-slot") + '">' +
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
      '<span class="spacer"></span><button type="button" class="btn" data-broker-action="edit" data-slot="' + b.slot + '">' +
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
    var radio = data.radio || {};
    $("radioFreq").value = radio.freq_khz ? (radio.freq_khz / 1000).toFixed(3) : "";
    $("radioBw").value = radio.bw_hz ? (radio.bw_hz / 1000).toFixed(1) : "";
    $("radioSf").value = radio.sf || "";
    $("radioCr").value = radio.cr || "";
    $("radioPower").value = radio.tx_power == null ? "" : radio.tx_power;
    $("radioPreamble").value = radio.preamble == null ? 0 : radio.preamble;
    $("radioSummary").textContent = radio.text || "";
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
    var dialog = $("brokerDialog");
    if (dialog.showModal) dialog.showModal(); else dialog.setAttribute("open", "");
  }

  function closeBroker() {
    var dialog = $("brokerDialog");
    if (dialog.close) dialog.close(); else dialog.removeAttribute("open");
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
    if (!window.confirm("Reset broker " + editingSlot + "? Its URL and credentials will be removed.")) return;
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

  async function saveRadio(event) {
    event.preventDefault();
    try {
      var doc = {
        freq_mhz: Number($("radioFreq").value),
        bw_hz: Math.round(Number($("radioBw").value) * 1000),
        sf: Number($("radioSf").value),
        cr: Number($("radioCr").value),
        tx_power: Number($("radioPower").value),
        preamble: Number($("radioPreamble").value)
      };
      var result = await api("/api/radio", "POST", doc);
      $("radioSummary").textContent = result.radio ? result.radio.text : "";
      notice("Radio settings saved and applied.");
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

  async function returnToManager() {
    if (!window.confirm("Return to manager mode? Observer capture and broker uplinks stop while the device reboots.")) return;
    try {
      await api("/api/manager", "POST", {});
      notice("Returning to manager mode...");
      if (pollTimer) clearInterval(pollTimer);
    } catch (err) {
      notice(err.message || String(err));
    }
  }

  function bind() {
    $("loginForm").addEventListener("submit", async function (event) {
      event.preventDefault();
      $("loginError").hidden = true;
      $("loginSubmit").disabled = true;
      try {
        await api("/api/session", "POST", {password: $("loginPassword").value});
        $("loginPassword").value = "";
        await showApp();
      } catch (err) {
        $("loginError").textContent = err.message || String(err);
        $("loginError").hidden = false;
      } finally {
        $("loginSubmit").disabled = false;
      }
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
    $("bAuth").addEventListener("change", updateAuthFields);
    $("bVerifyTls").addEventListener("change", updateTlsWarning);
    $("bUrl").addEventListener("input", updateTlsWarning);
    $("radioForm").addEventListener("submit", saveRadio);
    $("settingsForm").addEventListener("submit", saveSettings);
    $("syncTimeBtn").addEventListener("click", syncClock);
    $("refreshBtn").addEventListener("click", function () { loadState(true); });
    $("managerBtn").addEventListener("click", returnToManager);
  }

  async function boot() {
    bind();
    try {
      var session = await api("/api/session");
      if (session.required && !session.authenticated) {
        showLogin("");
      } else {
        await showApp();
      }
    } catch (err) {
      showLogin(err.message || String(err));
    }
  }

  boot();
})();
