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
    if (!message) { el.hidden = true; el.textContent = ""; return; }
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
    if (!response.ok) throw new Error(data.error || ("Request failed (" + response.status + ")"));
    return data;
  }

  function showLogin(message) {
    state = null;
    show("boot", false); show("app", false); show("login", true);
    $("loginError").hidden = !message;
    $("loginError").textContent = message || "";
    setTimeout(function () { try { $("loginPassword").focus(); } catch (e) {} }, 20);
  }

  function showApp() {
    show("boot", false); show("login", false); show("app", true);
    return loadState();
  }

  function fmtEpoch(epoch) {
    if (!epoch) return "never";
    try { return new Date(Number(epoch) * 1000).toLocaleString(); }
    catch (e) { return String(epoch); }
  }

  function fmtWait(value) {
    if (value == null) return "not scheduled";
    var s = Math.max(0, Math.floor(Number(value)));
    if (s >= 3600) return Math.floor(s / 3600) + "h " + Math.floor((s % 3600) / 60) + "m";
    if (s >= 60) return Math.floor(s / 60) + "m " + (s % 60) + "s";
    return s + "s";
  }

  function fillChannelSelect(current) {
    var select = $("settingChannel");
    var html = '<option value="">No channel</option>';
    var found = false;
    (state.channels || []).forEach(function (ch) {
      var selected = ch.name === current ? " selected" : "";
      if (selected) found = true;
      html += '<option value="' + esc(ch.name) + '"' + selected + ">" + esc(ch.name) + "</option>";
    });
    if (current && !found) html += '<option value="' + esc(current) + '" selected>' + esc(current) + "</option>";
    select.innerHTML = html;
  }

  function renderOverview() {
    var game = state.game || {};
    var status = state.status || {};
    var settings = state.settings || {};
    $("journeyLine").textContent = (game.distance || 0) + " / " + (game.target_distance || 0) + " mi";
    $("dayLine").textContent = "Day " + (game.day || 1);
    $("phaseLine").textContent = game.phase || "idle";
    $("foodLine").textContent = "food " + (game.food || 0);
    $("ammoLine").textContent = "ammo " + (game.ammo || 0);
    $("medLine").textContent = "medicine " + (game.medicine || 0);
    $("healthLine").textContent = (game.health || 0) + " / " + (game.health_max || 0);
    $("roundLine").textContent = "Rounds " + (status.rounds || 0);
    $("nextRoundLine").textContent = status.next_round_in_s != null
      ? ("Next in " + fmtWait(status.next_round_in_s)) : "No round scheduled";
    $("activeCount").textContent = (status.active_players || []).length + " active";
    $("waitingCount").textContent = (status.waiting_players || []).length + " waiting";
    $("channelLine").textContent = settings.channel ? ("Channel " + settings.channel) : "Channel not set";
    $("phaseChip").textContent = "Phase " + (game.phase || "idle");
    $("dayChip").textContent = "Day " + (game.day || 1);
    $("nextChip").textContent = "Next " + (status.next_round_in_s != null ? fmtWait(status.next_round_in_s) : "-");
    $("sideState").textContent = "Trail " + (game.phase || "idle");
    $("sideSummary").textContent = (status.active_players || []).length + " active, " + (status.waiting_players || []).length + " waiting";
    $("sideDot").className = "dot " + (game.phase === "finished" ? "warn" : "ok");
    var party = $("partyDetails");
    if (party) {
      var bits = [];
      var active = status.active_players || [];
      var waiting = status.waiting_players || [];
      bits.push("<span><strong>Active seats:</strong> " + esc(active.length ? active.join(", ") : "empty") + "</span>");
      bits.push("<span><strong>Waiting:</strong> " + esc(waiting.length ? waiting.join(", ") : "none") + "</span>");
      bits.push("<span><strong>Pending actions:</strong> " + esc((status.pending_actions || []).length) + "</span>");
      bits.push("<span><strong>Sender:</strong> " + esc(settings.sender_name || "-") + "</span>");
      bits.push("<span><strong>Worker:</strong> " + esc(status.worker || "stopped") + "</span>");
      party.innerHTML = bits.join("");
    }
    $("lastRoundText").textContent = status.last_round_text || "No rounds yet.";
  }

  function renderChannels() {
    var list = $("channelList");
    var channels = state.channels || [];
    if (!channels.length) { list.innerHTML = '<p class="empty">No channels configured.</p>'; return; }
    list.innerHTML = "<table><thead><tr><th>Name</th><th>Hash</th><th>Kind</th><th></th></tr></thead><tbody>" +
      channels.map(function (ch) {
        return "<tr><td>" + esc(ch.name) + "</td><td>" + esc(ch.hash) + "</td><td>" + esc(ch.kind) +
          '</td><td><button type="button" class="btn danger-ghost" data-action="remove-channel" data-name="' + esc(ch.name) + '">Remove</button></td></tr>';
      }).join("") + "</tbody></table>";
  }

  function renderActivity() {
    var list = $("activityList");
    var items = state.activity || [];
    if (!items.length) { list.innerHTML = '<p class="empty">No trail activity yet.</p>'; return; }
    list.innerHTML = "<table><thead><tr><th>Time</th><th>Kind</th><th>Outcome</th><th>Sender</th><th>Details</th></tr></thead><tbody>" +
      items.slice().reverse().map(function (item) {
        var details = item.text || item.action || item.error || "";
        if (!details && item.active) details = "active: " + item.active.join(", ");
        return "<tr><td>" + esc(fmtEpoch(item.time)) + "</td><td>" + esc(item.kind) +
          "</td><td>" + esc(item.outcome) + "</td><td>" + esc(item.sender || "") +
          "</td><td>" + esc(details) + "</td></tr>";
      }).join("") + "</tbody></table>";
  }

  function renderSettings() {
    var settings = state.settings || {};
    $("settingName").value = settings.name || "";
    $("settingSender").value = settings.sender_name || "";
    fillChannelSelect(settings.channel || "");
    $("settingSeats").value = settings.seats || 4;
    $("settingInterval").value = settings.round_interval_s || 300;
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
    renderOverview(); renderChannels(); renderActivity(); renderSettings();
  }

  async function loadState() {
    if (loading) return;
    loading = true;
    try { state = await api("/api/state"); render(); }
    catch (e) { notice(e.message || "Could not load state"); }
    finally { loading = false; }
  }

  async function withAction(fn, success) {
    notice("");
    try { await fn(); if (success) notice(success); await loadState(); }
    catch (e) { notice(e.message || "Request failed"); }
  }

  function bind() {
    $("loginForm").addEventListener("submit", async function (ev) {
      ev.preventDefault();
      try { await api("/api/session", "POST", {password: $("loginPassword").value}); await showApp(); }
      catch (e) { showLogin(e.message || "Sign in failed"); }
    });
    $("refreshBtn").addEventListener("click", function () { notice(""); loadState(); });
    $("managerBtn").addEventListener("click", async function () {
      if (!window.confirm("Return to manager mode?")) return;
      try { await api("/api/manager", "POST", {}); show("rebootOverlay", true); setTimeout(function () { window.location.href = "/"; }, 8000); }
      catch (e) { notice(e.message); }
    });
    $("newGameBtn").addEventListener("click", function () {
      if (!window.confirm("Start a new journey? Supplies and progress reset; the party stays.")) return;
      withAction(function () { return api("/api/game/new", "POST", {}); }, "New journey started");
    });
    $("channelForm").addEventListener("submit", async function (ev) {
      ev.preventDefault();
      await withAction(async function () {
        var doc = {name: $("channelName").value};
        var psk = $("channelPsk").value.trim();
        if (psk) doc.psk = psk;
        await api("/api/channels", "POST", doc);
        $("channelName").value = ""; $("channelPsk").value = "";
      }, "Channel added");
    });
    $("settingsForm").addEventListener("submit", async function (ev) {
      ev.preventDefault();
      await withAction(function () {
        return api("/api/settings", "POST", {
          name: $("settingName").value,
          sender_name: $("settingSender").value,
          channel: $("settingChannel").value,
          seats: parseInt($("settingSeats").value, 10),
          round_interval_s: parseInt($("settingInterval").value, 10),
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
      if (session.authenticated) await showApp(); else showLogin();
    } catch (e) { showLogin(e.message || "Could not reach trail"); }
  }

  boot();
})();
