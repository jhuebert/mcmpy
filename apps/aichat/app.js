(function () {
  "use strict";

  var $ = function (id) { return document.getElementById(id); };
  var state = null;
  var topbar = null;
  var nav = null;
  var auth = null;
  var saveBar = null;
  var guard = null;
  var pollTask = null;
  var loading = false;
  var saving = false;
  var lastPollError = "";
  var currentHash = "#/status";
  var currentView = "status";
  var initialSnapshot = "";
  var views = { status: true, bot: true, model: true, behavior: true };

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (ch) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch];
    });
  }

  function attr(value) { return esc(value); }

  function icon(name) {
    return McmpyUI.icon(name);
  }

  function toast(message, kind) {
    McmpyUI.toast(message, kind === "error" ? "error" : (kind === "ok" ? "ok" : ""));
  }

  function value(id) {
    var el = $(id);
    return el ? el.value : "";
  }

  function checked(id) {
    var el = $(id);
    return Boolean(el && el.checked);
  }

  function api(path, method, doc) {
    return McmpyUI.request(path, { method: method || "GET", body: doc });
  }

  function apiError(err) {
    if (err && err.doc && err.doc.error) return err.doc.error;
    return (err && err.message) || String(err);
  }

  function fmtDuration(seconds) {
    var s = Math.max(0, Math.floor(Number(seconds || 0)));
    if (s < 60) return s + "s";
    if (s < 3600) return Math.floor(s / 60) + "m " + (s % 60) + "s";
    if (s < 86400) return Math.floor(s / 3600) + "h " + Math.floor((s % 3600) / 60) + "m";
    return Math.floor(s / 86400) + "d " + Math.floor((s % 86400) / 3600) + "h";
  }

  function fmtAgo(seconds) {
    if (seconds == null) return "unknown";
    var s = Math.max(0, Math.floor(Number(seconds)));
    if (s < 5) return "just now";
    if (s < 60) return s + "s ago";
    if (s < 3600) return Math.floor(s / 60) + "m ago";
    if (s < 86400) return Math.floor(s / 3600) + "h ago";
    return Math.floor(s / 86400) + "d ago";
  }

  function badge(text, tone) {
    return '<span class="mc-badge' + (tone ? " mc-badge-" + tone : "") + '">' + esc(text) + "</span>";
  }

  function dataRow(label, valueHtml, mono) {
    return "<div><dt>" + esc(label) + "</dt><dd" + (mono ? ' class="mc-mono"' : "") + ">" +
      (valueHtml == null || valueHtml === "" ? "n/a" : valueHtml) + "</dd></div>";
  }

  function statCard(label, valueText, note) {
    return '<div class="mc-stat-card"><div class="mc-eyebrow">' + esc(label) + '</div>' +
      '<div class="mc-stat-value">' + esc(valueText) + '</div>' +
      '<div class="mc-stat-note">' + esc(note) + "</div></div>";
  }

  function normalizeHash(raw) {
    var h = String(raw || "");
    if (h.charAt(0) !== "#") h = "#/" + h;
    var view = h.replace(/^#\/?/, "").split("/")[0];
    if (!views[view]) view = "status";
    return "#/" + view;
  }

  function updateChrome() {
    if (!state) return;
    if (nav) {
      nav.setBadge("status", state.paused ? "Paused" : "", { muted: true });
    }
    if (currentView === "model") updateModelTestDisplay();
  }

  function updateSaveButtons() {
    if (!saveBar) return;
    var nodes = document.querySelectorAll('[data-mc-save-action="save"]');
    for (var i = 0; i < nodes.length; i++) nodes[i].disabled = Boolean(saving);
  }

  function formSnapshot() {
    if (!state) return "";
    if (currentView === "bot") {
      return JSON.stringify({
        name: value("botName"),
        personality: value("botPersonality"),
        kind: value("channelKind"),
        channel: value("channelName"),
        key: value("channelKey"),
        region: value("channelRegion"),
        pathHash: value("stationPathHash")
      });
    }
    if (currentView === "model") {
      return JSON.stringify({
        url: value("modelUrl"),
        model: value("modelName"),
        key: value("modelApiKey"),
        clearKey: checked("clearApiKey"),
        temperature: value("modelTemperature"),
        maxTokens: value("modelMaxTokens"),
        timeout: value("modelTimeout"),
        verifyTls: checked("modelVerifyTls")
      });
    }
    if (currentView === "behavior") {
      return JSON.stringify({
        replyDelay: value("behaviorReplyDelay"),
        gap: value("behaviorGap"),
        hourly: value("behaviorHourly"),
        wakeMin: value("behaviorWakeMin"),
        wakeMax: value("behaviorWakeMax"),
        retry: value("behaviorRetry")
      });
    }
    return "";
  }

  function markDirty() {
    if (!guard || currentView === "status") return;
    var changed = formSnapshot() !== initialSnapshot;
    guard.setDirty(changed);
  }

  function resetDirty() {
    if (guard) guard.reset();
    initialSnapshot = formSnapshot();
  }

  // -- status page ------------------------------------------------------------

  function lastRequestHtml(req) {
    if (!req || typeof req !== "object") return '<span class="empty-inline">No model call yet this boot.</span>';
    var stateLabel = { ok: "Completed", error: "Failed", stale: "Discarded (newer message)" }[req.state] || req.state || "Unknown";
    var tone = req.state === "ok" ? "ok" : (req.state === "error" ? "danger" : "warn");
    var rows = "";
    rows += dataRow("Result", badge(stateLabel, tone));
    rows += dataRow("Trigger", req.kind || "unknown");
    rows += dataRow("When", esc(fmtAgo(req.age_s)));
    rows += dataRow("Latency", req.latency_ms != null ? esc(String(req.latency_ms) + " ms") : "n/a");
    if (req.prompt_tokens != null || req.completion_tokens != null) {
      rows += dataRow("Tokens", esc((req.prompt_tokens == null ? "?" : req.prompt_tokens) + " prompt / " +
        (req.completion_tokens == null ? "?" : req.completion_tokens) + " completion"));
    }
    var tools = req.tools || [];
    if (tools.length) {
      var names = tools.map(function (name) { return esc(name); }).join(", ");
      rows += dataRow("Tools called", names, true);
      if (tools.indexOf("send_message") >= 0) {
        if (req.sent) rows += dataRow("Channel message", badge("Sent", "ok"));
        else rows += dataRow("Channel message", badge("Not posted", "warn"));
      } else {
        rows += dataRow("Channel message", "Stayed silent");
      }
    } else if (req.state === "ok") {
      rows += dataRow("Channel message", "Stayed silent");
    }
    var errors = req.tool_errors || [];
    if (errors.length) {
      rows += dataRow("Ignored tool calls", errors.map(function (e) { return esc(e); }).join("; "));
    }
    if (req.error) {
      rows += dataRow("Request error", esc(req.error));
    }
    return '<dl class="mc-data-list">' + rows + "</dl>";
  }

  function renderStatus() {
    if (!state) return "";
    var status = state.status || {};
    var network = status.network || {};
    var stats = status.stats || {};
    var memory = status.memory || {};
    var pending = status.pending_wake;
    var mode = network.mode || "unavailable";
    var wifiOk = mode !== "off" && mode !== "unavailable";
    var paused = Boolean(state.paused);
    var modelReady = Boolean(state.model_configured);
    var channelReady = Boolean(state.channel_configured);

    var chips = "";
    chips += badge("WiFi " + mode, wifiOk ? "ok" : "warn");
    chips += " " + badge(channelReady ? "Channel " + state.channel.name : "No channel", channelReady ? "ok" : "warn");
    chips += " " + badge(modelReady ? "Model " + state.model.model : "No model", modelReady ? "ok" : "warn");
    chips += " " + badge(paused ? "Paused" : "Active", paused ? "warn" : "ok");
    if (status.request_in_flight) chips += " " + badge("Thinking", "info");

    var html = '<div class="mc-page-head"><div><span class="mc-eyebrow">Channel companion</span>' +
      '<h1>AI Chat status</h1><p class="sub">One headless station, one configured channel and an AI model that decides when to speak. No direct messages and no remote commands.</p></div>' +
      '<div class="mc-page-actions"><button type="button" class="mc-btn ' + (paused ? "mc-btn-primary" : "mc-btn-secondary") +
      '" data-action="toggle-pause">' + icon("power") + (paused ? "Resume assistant" : "Pause assistant") + '</button></div></div>';

    html += '<div class="mc-status-row"><div class="mc-row">' + chips + '</div></div>';

    if (!channelReady || !modelReady) {
      html += '<div class="mc-page-stack">';
      if (!channelReady) {
        html += '<div class="mc-banner mc-banner-warn">' + icon("alert") + '<div class="mc-banner-body"><strong>No channel configured</strong>' +
          '<span>Configure one hashtag or private channel before the assistant can listen or reply.</span></div>' +
          '<a class="mc-btn mc-btn-sm" href="#/bot" data-nav-link>Configure bot</a></div>';
      }
      if (!modelReady) {
        html += '<div class="mc-banner mc-banner-warn">' + icon("alert") + '<div class="mc-banner-body"><strong>Model endpoint not configured</strong>' +
          '<span>Set an OpenAI-compatible endpoint and model name before the assistant can think.</span></div>' +
          '<a class="mc-btn mc-btn-sm" href="#/model" data-nav-link>Configure model</a></div>';
      }
      html += '</div>';
    }
    if (state.config_errors && state.config_errors.length) {
      html += '<div class="mc-banner mc-banner-warn">' + icon("alert") + '<div class="mc-banner-body"><strong>Some saved configuration was skipped</strong>' +
        state.config_errors.map(function (e) { return "<span>" + esc(e) + "</span>"; }).join("") + '</div></div>';
    }
    if (paused) {
      html += '<div class="mc-banner mc-banner-info">' + icon("info") + '<div class="mc-banner-body"><strong>AI Chat is paused</strong>' +
        '<span>Incoming channel messages are ignored and not recorded, no model calls run, and any pending wake-up is cleared. Memory, transcript and configuration stay intact.</span></div></div>';
    }
    if (status.last_error) {
      html += '<div class="mc-banner mc-banner-danger">' + icon("alert") + '<div class="mc-banner-body"><strong>Last error</strong>' +
        '<span>' + esc(status.last_error) + '</span></div></div>';
    }

    var wakeText = pending ? fmtDuration(pending.due_in_s) : "None";
    html += '<div class="mc-stat-band">' +
      statCard("Replies sent", String(stats.replies_sent || 0), paused ? "Paused" : "Since boot") +
      statCard("Messages seen", String(stats.messages_seen || 0), "This boot only") +
      statCard("Model calls", String(stats.requests || 0), (stats.stale_discarded || 0) + " stale discarded") +
      statCard("Pending wake-up", wakeText, pending ? "Relative timer" : "No timer set") +
      '</div>';

    html += '<div class="status-layout"><div class="status-column">';

    var modelRows = "";
    modelRows += dataRow("Channel", channelReady ? esc(state.channel.name) : '<span class="empty-inline">Not configured</span>', true);
    modelRows += dataRow("Channel key", state.channel.kind === "private" ? (state.channel.key_set ? "Saved (write-only)" : "Missing") : "Hashtag (derived)", true);
    modelRows += dataRow("Model endpoint", modelReady ? '<span class="mono-url">' + esc(state.model.url) + "</span>" : "Not configured");
    modelRows += dataRow("Model", modelReady ? esc(state.model.model) : "Not configured", true);
    modelRows += dataRow("API key", state.model.api_key_set ? "Saved (write-only)" : "Not set");
    modelRows += dataRow("Last action", status.last_action
      ? esc(status.last_action.action) + (status.last_action.reason ? " (" + esc(status.last_action.reason) + ")" : "") + " " + esc(fmtAgo(status.last_action.age_s))
      : "None this boot");
    var lastReqHtml = lastRequestHtml(status.last_request);
    html += '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Assistant</h2>' +
      '<p class="mc-panel-sub">Model output is only posted through the send_message tool, under the configured bot name.</p></div></div>' +
      '<div class="mc-panel-body"><dl class="mc-data-list">' + modelRows + '</dl>' +
      '<div class="mc-divider"></div><span class="mc-eyebrow">Last model call</span>' + lastReqHtml + '</div></section>';

    html += '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Memory</h2>' +
      '<p class="mc-panel-sub">Private notes are maintained by the model and shown read-only. The transcript keeps recent channel messages within fixed limits.</p></div>' +
      '<button type="button" class="mc-btn mc-btn-sm mc-btn-danger" data-action="forget-conversation">' + icon("close") + 'Forget conversation</button></div>' +
      '<div class="mc-panel-body"><div class="memory-meta">' +
      badge("Notes " + (memory.notes_chars || 0) + " / " + (memory.notes_max || 0) + " chars", "info") + " " +
      badge("Transcript " + (memory.transcript_entries || 0) + " / " + (memory.transcript_max_entries || 0) + " messages", "info") + " " +
      badge("Stored " + (memory.transcript_bytes || 0) + " / " + (memory.transcript_max_bytes || 0) + " bytes", "info") +
      '</div><pre class="notes-box" aria-label="Private memory notes">' + esc(memory.notes || "(no notes yet)") + '</pre>' +
      '<p class="model-note">Forget conversation clears the transcript, the private notes and any pending wake-up. Configuration stays intact.</p></div></section>';

    html += '</div><div class="status-column">';

    var wakeHtml = "";
    if (pending) {
      wakeHtml = '<div class="wake-box"><strong>' + esc(fmtDuration(pending.due_in_s)) + '</strong>' +
        '<span>' + esc(pending.reason || "No reason recorded") + '</span></div>';
    } else {
      wakeHtml = '<div class="wake-box"><strong>No wake-up scheduled</strong><span>The model can ask to be called again after a relative delay.</span></div>';
    }
    if (status.retry_due_in_s != null) {
      wakeHtml += '<p class="model-note">One retry is scheduled in ' + esc(fmtDuration(status.retry_due_in_s)) + '.</p>';
    }
    html += '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Wake-up</h2>' +
      '<p class="mc-panel-sub">Relative timers live in RAM only and are dropped on reboot because the device clock is not trusted for absolute time.</p></div></div>' +
      '<div class="mc-panel-body">' + wakeHtml +
      '<dl class="mc-data-list">' + dataRow("Pending messages", esc(String(status.pending_messages || 0))) +
      dataRow("In-flight request", status.request_in_flight ? esc(status.request_kind || "yes") : "No") +
      dataRow("Stale replies dropped", esc(String(stats.stale_discarded || 0))) +
      dataRow("Rate limited sends", esc(String(stats.rate_limited || 0))) + '</dl></div></section>';

    html += '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Station and privacy</h2>' +
      '<p class="mc-panel-sub">Runs as a headless Companion with no adverts, BLE, TCP or commands.</p></div></div><div class="mc-panel-body">' +
      '<dl class="mc-data-list">' + dataRow("Station", esc(state.station.name)) +
      dataRow("Public key", esc(state.station.pubkey), true) +
      dataRow("Path hashes", esc((Number(state.station.path_hash_mode) + 1) + "-byte hops"), true) +
      dataRow("Region", esc(state.station.region || "Unscoped"), true) +
      dataRow("Device uptime", esc(fmtDuration(status.uptime_s))) +
      dataRow("WiFi", esc(mode + (network.sta && network.sta.ip ? " / " + network.sta.ip : ""))) + '</dl>' +
      '<p class="model-note">Channel context is sent to the configured model endpoint. The API key and channel key are write-only and never included in model prompts or API responses. App configuration, including keys, is stored as plain JSON on the device flash.</p></div></section>';

    html += '</div></div>';
    return html;
  }

  // -- bot page ---------------------------------------------------------------

  function updateBudgetHint() {
    if (!state) return;
    var el = $("botBudgetHint");
    if (!el) return;
    var name = (value("botName") || state.bot.name || "Bot").trim();
    var bytes = utf8Bytes(name + ": ");
    var limit = Math.max(1, Math.min(state.limits.max_reply_bytes, state.limits.wire_message_bytes - bytes));
    el.innerHTML = "Reply budget: <strong>" + limit + " bytes</strong>. Messages are strictly below 140 UTF-8 bytes and must fit the " +
      state.limits.wire_message_bytes + "-byte MeshCore channel message including the sender prefix. Sender mentions are added automatically and count toward this budget.";
  }

  function updateChannelFields() {
    if (!state) return;
    var kind = value("channelKind");
    var keyField = $("channelKeyField");
    if (keyField) keyField.hidden = kind !== "private";
    var keyInput = $("channelKey");
    var help = $("channelKeyHelp");
    var name = (value("channelName") || "").trim();
    var saved = state.channel.kind === "private" && state.channel.key_set &&
      name === state.channel.name;
    if (keyInput) {
      keyInput.placeholder = saved ? "Saved key (leave blank to keep)" : "32 or 64 hex characters";
    }
    if (help) {
      help.textContent = saved
        ? "A private key is already saved for this channel. Leave blank to keep it, or enter a new 16 or 32 byte key to replace it."
        : "Private channels need a 16 or 32 byte key (32 or 64 hex characters). Keys are write-only and never returned by the API.";
    }
  }

  function fillBotForm() {
    if (!state) return;
    if ($("botName")) $("botName").value = state.bot.name;
    if ($("botPersonality")) $("botPersonality").value = state.bot.personality;
    if ($("channelKind")) $("channelKind").value = state.channel.kind || "hashtag";
    if ($("channelName")) $("channelName").value = state.channel.name || "";
    if ($("channelKey")) $("channelKey").value = "";
    if ($("channelRegion")) $("channelRegion").value = state.channel.region || "";
    if ($("stationPathHash")) $("stationPathHash").value = String(state.station.path_hash_mode != null ? state.station.path_hash_mode : 1);
    updateChannelFields();
    updateBudgetHint();
  }

  function renderBot() {
    if (!state) return "";
    var limit = state.limits;
    var html = '<div class="mc-page-head"><div><span class="mc-eyebrow">Identity and channel</span><h1>Bot</h1>' +
      '<p class="sub">The bot name is the channel sender name and the identity given to the model. Only one channel is attached; direct messages and other channels are ignored.</p></div></div>';
    html += '<div class="form-layout"><form id="botForm" class="page-stack" novalidate>' +
      '<section class="mc-panel form-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Assistant identity</h2>' +
      '<p class="mc-panel-sub">Tune the name and personality. The rest of the system prompt stays fixed in the app.</p></div></div>' +
      '<div class="mc-panel-body"><div class="mc-form-grid">' +
      '<label class="mc-field mc-span-all"><span>Bot name</span>' +
      '<input id="botName" class="mc-input" maxlength="' + limit.name_max_bytes + '" value="' + attr(state.bot.name) + '" autocomplete="off" required>' +
      '<small class="mc-field-help">Sent as the channel sender name and shown to the model. Up to ' + limit.name_max_bytes + ' UTF-8 bytes, no colon.</small>' +
      '<span id="botBudgetHint" class="budget-hint"></span></label>' +
      '<label class="mc-field mc-span-all"><span>Personality</span>' +
      '<textarea id="botPersonality" class="mc-input" maxlength="' + limit.personality_max + '" required>' + esc(state.bot.personality) + '</textarea>' +
      '<small class="mc-field-help">Describes tone, humor and conversation style. The model is told it is an AI and how the shared channel works.</small></label>' +
      '<div class="mc-form-actions wide-field"><button type="button" class="mc-btn mc-btn-secondary mc-btn-sm" data-action="reset-personality">' +
      icon("refresh") + 'Reset personality</button></div>' +
      '</div></div></section>' +
      '<section class="mc-panel form-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Channel</h2>' +
      '<p class="mc-panel-sub">Exactly one hashtag or private channel is attached to the headless station. Sender names on channels are not authenticated.</p></div></div>' +
      '<div class="mc-panel-body"><div class="channel-kind-row">' +
      '<label class="mc-field"><span>Channel kind</span><select id="channelKind" class="mc-input">' +
      '<option value="hashtag"' + (state.channel.kind === "hashtag" ? " selected" : "") + '>Hashtag</option>' +
      '<option value="private"' + (state.channel.kind === "private" ? " selected" : "") + '>Private</option>' +
      '</select></label>' +
      '<label class="mc-field"><span>Channel name</span><input id="channelName" class="mc-input" maxlength="' + limit.channel_name_max_bytes +
      '" value="' + attr(state.channel.name) + '" placeholder="#meshchat" autocomplete="off"></label>' +
      '</div>' +
      '<label class="mc-field" id="channelKeyField"><span>Private channel key</span>' +
      '<input id="channelKey" class="mc-input" type="password" maxlength="96" autocomplete="new-password" spellcheck="false">' +
      '<small id="channelKeyHelp" class="mc-field-help"></small></label>' +
      '<p class="model-note">Hashtag channel names start with #. Private channel names do not and use a 16 or 32 byte shared key. Changing channels keeps the transcript and memory notes, as requested, but clears pending messages and any wake-up.</p>' +
      '</div></section>' +
      '<section class="mc-panel form-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Mesh routing</h2>' +
      '<p class="mc-panel-sub">Regional scope and path hash width for messages originated by this headless station.</p></div></div>' +
      '<div class="mc-panel-body"><div class="mc-form-grid">' +
      '<label class="mc-field"><span>Region (optional)</span>' +
      '<input id="channelRegion" class="mc-input" maxlength="31" value="' + attr(state.channel.region || "") + '" placeholder="#region" autocomplete="off">' +
      '<small class="mc-field-help">Public #region name. Blank sends unscoped. Responses use this region transport code; incoming messages are not filtered by region.</small></label>' +
      '<label class="mc-field"><span>Path hash width</span>' +
      '<select id="stationPathHash" class="mc-input">' +
      '<option value="0"' + (state.station.path_hash_mode === 0 ? " selected" : "") + '>1-byte hops</option>' +
      '<option value="1"' + (state.station.path_hash_mode !== 0 && state.station.path_hash_mode !== 2 ? " selected" : "") + '>2-byte hops</option>' +
      '<option value="2"' + (state.station.path_hash_mode === 2 ? " selected" : "") + '>3-byte hops</option>' +
      '</select>' +
      '<small class="mc-field-help">2-byte hops are recommended to avoid path hash collisions. New stations default to 2-byte.</small></label>' +
      '</div></div></section>' +
      '</form><aside class="form-side">' +
      '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">How replies work</h2></div></div><div class="mc-panel-body">' +
      '<p class="model-note">Every message on the configured channel is recorded and passed to the model in short batches. The model reads the room and calls send_message only when it wants to speak. At most one message is posted per response.</p>' +
      '<dl class="mc-data-list">' + dataRow("Wire message limit", esc(limit.wire_message_bytes + " bytes"), true) +
      dataRow("Reply body cap", esc("under 140 bytes (max " + limit.max_reply_bytes + ")"), true) +
      dataRow("Context budget", esc(limit.context_chars + " characters"), true) +
      dataRow("Memory notes cap", esc(limit.memory_chars + " characters"), true) + '</dl></div></section>' +
      '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Shared station</h2></div></div><div class="mc-panel-body">' +
      '<dl class="mc-data-list">' + dataRow("Name", esc(state.station.name)) + dataRow("Public key", esc(state.station.pubkey), true) +
      dataRow("Path hashes", esc((Number(state.station.path_hash_mode) + 1) + "-byte hops"), true) +
      dataRow("Region", esc(state.channel.region || "Unscoped"), true) +
      dataRow("Transports", "None") + dataRow("Adverts", "Off") + dataRow("Direct messages", "Ignored") +
      dataRow("Contact auto-add", "Off") + dataRow("RF requests", "Ignored") + '</dl></div></section>' +
      '</aside></div>';
    return html;
  }

  // -- model page -------------------------------------------------------------

  function updateTlsWarning() {
    var warning = $("modelTlsWarning");
    if (!warning || !state) return;
    var url = (value("modelUrl") || "").trim().toLowerCase();
    if (!checked("modelVerifyTls")) {
      warning.textContent = "TLS certificate verification is off for this endpoint. An attacker on the network could read conversation context and the API key.";
      warning.hidden = false;
    } else if (url.indexOf("http:" + "//") === 0) {
      warning.textContent = "This endpoint uses plain HTTP. Conversation context and the API key can be read on the network. Use plain HTTP only for a trusted local server.";
      warning.hidden = false;
    } else {
      warning.hidden = true;
    }
  }

  function fillModelForm() {
    if (!state) return;
    if ($("modelUrl")) $("modelUrl").value = state.model.url || "";
    if ($("modelName")) $("modelName").value = state.model.model || "";
    if ($("modelApiKey")) {
      $("modelApiKey").value = "";
      $("modelApiKey").placeholder = state.model.api_key_set ? "Saved key (leave blank to keep)" : "Optional for local servers";
    }
    if ($("clearApiKey")) $("clearApiKey").checked = false;
    if ($("clearApiKeyWrap")) $("clearApiKeyWrap").hidden = !state.model.api_key_set;
    if ($("modelTemperature")) $("modelTemperature").value = state.model.temperature;
    if ($("modelMaxTokens")) $("modelMaxTokens").value = state.model.max_tokens;
    if ($("modelTimeout")) $("modelTimeout").value = state.model.timeout_s;
    if ($("modelVerifyTls")) $("modelVerifyTls").checked = state.model.verify_tls !== false;
    updateTlsWarning();
  }

  function modelTestHtml() {
    var test = (state && state.model_test) || { state: "idle" };
    if (test.state === "testing") {
      return badge("Testing connection", "info") + "<small>Waiting for the model endpoint to answer a minimal request with tools.</small>";
    }
    if (test.state === "ok") {
      return badge("Connection OK", "ok") + "<small>Answered in " + esc(String(test.latency_ms || 0)) + " ms " +
        (test.age_s != null ? esc(fmtAgo(test.age_s)) : "") + ". The endpoint accepted the request and tool definitions.</small>";
    }
    if (test.state === "failed") {
      return badge("Connection failed", "danger") + "<small>" + esc(test.error || "The request failed.") + "</small>";
    }
    return badge("Not tested", "") + "<small>Run a minimal request to check the URL, key and tool-calling compatibility. Nothing is posted to the channel.</small>";
  }

  function updateModelTestDisplay() {
    var el = $("modelTestResult");
    if (el) el.innerHTML = modelTestHtml();
    var button = document.querySelector('[data-action="test-model"]');
    if (button) button.disabled = Boolean(state && state.model_test && state.model_test.state === "testing");
  }

  function renderModel() {
    if (!state) return "";
    var limit = state.limits;
    var presets = limit.presets || {};
    var html = '<div class="mc-page-head"><div><span class="mc-eyebrow">OpenAI-compatible endpoint</span><h1>Model</h1>' +
      '<p class="sub">Any OpenAI-compatible chat completions endpoint with tool calling works, including OpenRouter and a local llama-server. The app sends one non-streaming request per turn.</p></div></div>';
    html += '<div class="form-layout"><form id="modelForm" class="page-stack" novalidate>' +
      '<section class="mc-panel form-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Endpoint and credentials</h2>' +
      '<p class="mc-panel-sub">Enter a base URL such as the API root, or the full chat completions URL. The app appends /chat/completions when needed.</p></div></div>' +
      '<div class="mc-panel-body"><div class="mc-form-grid">' +
      '<div class="mc-field mc-span-all"><label for="modelUrl">Endpoint URL</label>' +
      '<input id="modelUrl" class="mc-input" maxlength="512" value="' + attr(state.model.url || "") + '" placeholder="Endpoint base URL" autocomplete="off" spellcheck="false">' +
      '<div class="preset-row"><span>Presets:</span>' +
      '<button type="button" class="mc-btn mc-btn-sm mc-btn-secondary" data-action="preset-openrouter" data-url="' + attr(presets.openrouter_url || "") + '">OpenRouter</button>' +
      '<button type="button" class="mc-btn mc-btn-sm mc-btn-secondary" data-action="preset-local" data-url="' + attr(presets.local_url || "") + '">Local llama-server</button>' +
      '</div><small class="mc-field-help">OpenRouter uses its API root. Local servers commonly expose /v1 on port 8080; adjust host and port for your network.</small></div>' +
      '<label class="mc-field"><span>Model name</span><input id="modelName" class="mc-input" maxlength="128" value="' + attr(state.model.model || "") + '" placeholder="Model identifier" autocomplete="off" spellcheck="false"></label>' +
      '<label class="mc-field"><span>API key (optional)</span><input id="modelApiKey" class="mc-input" type="password" maxlength="256" autocomplete="new-password" spellcheck="false">' +
      '<small class="mc-field-help">Write-only. Leave blank to keep the saved key.</small></label>' +
      '<label class="mc-check mc-span-all" id="clearApiKeyWrap"><input id="clearApiKey" type="checkbox"><span>Remove the saved API key</span></label>' +
      '<label class="mc-field"><span>Temperature</span><input id="modelTemperature" class="mc-input" type="number" min="0" max="2" step="0.1" value="' + attr(state.model.temperature) + '">' +
      '<small class="mc-field-help">0.0 to 2.0. Lower is steadier; higher is more playful.</small></label>' +
      '<label class="mc-field"><span>Max output tokens</span><input id="modelMaxTokens" class="mc-input" type="number" min="' + limit.model_tokens_min + '" max="' + limit.model_tokens_max + '" step="1" value="' + attr(state.model.max_tokens) + '">' +
      '<small class="mc-field-help">' + limit.model_tokens_min + ' to ' + limit.model_tokens_max + '. Large enough for one short reply plus memory or wake updates.</small></label>' +
      '<label class="mc-field"><span>Request timeout (seconds)</span><input id="modelTimeout" class="mc-input" type="number" min="' + limit.model_timeout_min + '" max="' + limit.model_timeout_max + '" step="1" value="' + attr(state.model.timeout_s) + '">' +
      '<small class="mc-field-help">' + limit.model_timeout_min + ' to ' + limit.model_timeout_max + ' seconds. Requests run asynchronously so the radio keeps working.</small></label>' +
      '<label class="mc-check mc-span-all"><input id="modelVerifyTls" type="checkbox"' + (state.model.verify_tls !== false ? " checked" : "") + '><span>Verify TLS certificate and hostname</span></label>' +
      '<p class="mc-banner mc-banner-warn wide-field" id="modelTlsWarning" hidden></p>' +
      '<div class="mc-form-actions wide-field"><button type="button" class="mc-btn mc-btn-secondary" data-action="test-model">' + icon("check") + 'Test connection</button></div>' +
      '</div></div></section></form>' +
      '<aside class="form-side"><section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Connection test</h2>' +
      '<p class="mc-panel-sub">Uses the endpoint, model, key and TLS settings currently in the form. It does not save settings and never posts to the channel.</p></div></div>' +
      '<div class="mc-panel-body"><div id="modelTestResult" class="test-result">' + modelTestHtml() + '</div></div></section>' +
      '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Privacy and limits</h2></div></div><div class="mc-panel-body">' +
      '<p class="model-note">The bot name, personality, private memory notes and recent channel messages are sent to this endpoint. The API key, channel key and other app settings are never included in the prompt. The model has no tools except sending one channel message, scheduling a relative wake-up and updating its notes.</p>' +
      '<p class="model-note">The API key is stored on the device in app configuration JSON, is write-only in this UI, and is redacted from errors and status responses. Conversation context is visible to the endpoint operator you choose.</p>' +
      '</div></section></aside></div>';
    return html;
  }

  // -- behavior page ----------------------------------------------------------

  function fillBehaviorForm() {
    if (!state) return;
    var b = state.behavior;
    if ($("behaviorReplyDelay")) $("behaviorReplyDelay").value = b.min_reply_delay_s;
    if ($("behaviorGap")) $("behaviorGap").value = b.min_send_gap_s;
    if ($("behaviorHourly")) $("behaviorHourly").value = b.max_messages_per_hour;
    if ($("behaviorWakeMin")) $("behaviorWakeMin").value = b.wake_min_minutes;
    if ($("behaviorWakeMax")) $("behaviorWakeMax").value = b.wake_max_minutes;
    if ($("behaviorRetry")) $("behaviorRetry").value = b.retry_delay_s;
  }

  function renderBehavior() {
    if (!state) return "";
    var ranges = state.limits.behavior_ranges;
    var b = state.behavior;
    var html = '<div class="mc-page-head"><div><span class="mc-eyebrow">Pacing and limits</span><h1>Behavior</h1>' +
      '<p class="sub">The model decides what to say and when to follow up. The app enforces physical channel limits and retry behavior around it.</p></div></div>';
    html += '<div class="form-layout"><form id="behaviorForm" class="page-stack" novalidate>' +
      '<section class="mc-panel form-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Channel pacing</h2>' +
      '<p class="mc-panel-sub">Guardrails that apply to every outgoing channel message from the assistant, regardless of the model.</p></div></div>' +
      '<div class="mc-panel-body"><div class="mc-form-grid">' +
      '<label class="mc-field"><span>Minimum reply delay (seconds)</span>' +
      '<input id="behaviorReplyDelay" class="mc-input" type="number" min="' + ranges.min_reply_delay_s[0] + '" max="' + ranges.min_reply_delay_s[1] + '" step="1" value="' + attr(b.min_reply_delay_s) + '">' +
      '<small class="mc-field-help">' + ranges.min_reply_delay_s[0] + ' to ' + ranges.min_reply_delay_s[1] + '. Minimum wait after the latest incoming message before a response is queued for transmit. Helps avoid collisions with relay traffic.</small></label>' +
      '<label class="mc-field"><span>Minimum gap between sends (seconds)</span>' +
      '<input id="behaviorGap" class="mc-input" type="number" min="' + ranges.min_send_gap_s[0] + '" max="' + ranges.min_send_gap_s[1] + '" step="1" value="' + attr(b.min_send_gap_s) + '">' +
      '<small class="mc-field-help">0 to ' + ranges.min_send_gap_s[1] + '. A send that arrives too soon is skipped, never queued late.</small></label>' +
      '<label class="mc-field"><span>Maximum messages per hour</span>' +
      '<input id="behaviorHourly" class="mc-input" type="number" min="' + ranges.max_messages_per_hour[0] + '" max="' + ranges.max_messages_per_hour[1] + '" step="1" value="' + attr(b.max_messages_per_hour) + '">' +
      '<small class="mc-field-help">' + ranges.max_messages_per_hour[0] + ' to ' + ranges.max_messages_per_hour[1] + '. Messages beyond the cap are skipped for the rolling hour.</small></label>' +
      '<label class="mc-field"><span>Minimum wake-up delay (minutes)</span>' +
      '<input id="behaviorWakeMin" class="mc-input" type="number" min="' + ranges.wake_min_minutes[0] + '" max="' + ranges.wake_min_minutes[1] + '" step="1" value="' + attr(b.wake_min_minutes) + '">' +
      '<small class="mc-field-help">Positive wake-ups are clamped to this minimum to prevent tight loops.</small></label>' +
      '<label class="mc-field"><span>Maximum wake-up delay (minutes)</span>' +
      '<input id="behaviorWakeMax" class="mc-input" type="number" min="' + ranges.wake_max_minutes[0] + '" max="' + ranges.wake_max_minutes[1] + '" step="1" value="' + attr(b.wake_max_minutes) + '">' +
      '<small class="mc-field-help">Must be at least the minimum. 1440 minutes is 24 hours.</small></label>' +
      '<label class="mc-field"><span>Retry delay after a failed request (seconds)</span>' +
      '<input id="behaviorRetry" class="mc-input" type="number" min="' + ranges.retry_delay_s[0] + '" max="' + ranges.retry_delay_s[1] + '" step="1" value="' + attr(b.retry_delay_s) + '">' +
      '<small class="mc-field-help">0 disables retry. A failed message-triggered request is retried once after this delay; wake-up requests are not retried.</small></label>' +
      '</div></div></section></form>' +
      '<aside class="form-side"><section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Fixed memory and context limits</h2>' +
      '<p class="mc-panel-sub">These stay conservative for small local models and device flash.</p></div></div><div class="mc-panel-body">' +
      '<dl class="mc-data-list">' +
      dataRow("Transcript entries", esc(String(state.limits.transcript_entries)), true) +
      dataRow("Transcript storage", esc(String(state.limits.transcript_bytes) + " bytes"), true) +
      dataRow("Private memory notes", esc(String(state.limits.memory_chars) + " characters"), true) +
      dataRow("Model context budget", esc(String(state.limits.context_chars) + " characters"), true) +
      dataRow("Reply body", esc("under 140 bytes (max " + state.limits.max_reply_bytes + ")"), true) +
      dataRow("Message batching", esc(String(state.limits.debounce_s) + " second quiet window"), true) +
      '</dl></div></section>' +
      '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Pause and wake-ups</h2></div></div><div class="mc-panel-body">' +
      '<p class="model-note">Pausing ignores incoming channel messages without recording them, stops model calls and clears the pending wake-up while keeping transcript and memory notes. Pending wake-ups are RAM-only and are dropped on reboot because device time is not trusted; relative ages come from uptime only.</p>' +
      '</div></section></aside></div>';
    return html;
  }

  // -- routing, fill and events ------------------------------------------

  function utf8Bytes(text) {
    var value = String(text || "");
    if (window.TextEncoder) return new TextEncoder().encode(value).length;
    try { return unescape(encodeURIComponent(value)).length; } catch (e) { return value.length; }
  }

  function renderCurrent() {
    if (!state) return;
    var html = "";
    if (currentView === "status") html = renderStatus();
    else if (currentView === "bot") html = renderBot();
    else if (currentView === "model") html = renderModel();
    else html = renderBehavior();
    $("view").innerHTML = html;
    if (currentView === "bot") fillBotForm();
    else if (currentView === "model") fillModelForm();
    else if (currentView === "behavior") fillBehaviorForm();
    initialSnapshot = formSnapshot();
    if (guard) guard.reset();
    updateSaveButtons();
  }

  function applyRoute(hash) {
    currentHash = normalizeHash(hash);
    currentView = currentHash.replace("#/", "");
    if (nav) nav.setActive(currentView);
    renderCurrent();
    var view = $("view");
    if (view && view.focus) {
      try { view.focus({ preventScroll: true }); } catch (e) {}
    }
  }

  function navigate(hash) {
    var target = normalizeHash(hash);
    if (target === currentHash) return;
    if (guard && guard.isDirty()) {
      guard.confirmLeave().then(function (ok) {
        if (ok) location.hash = target;
      });
    } else {
      location.hash = target;
    }
  }

  function onHashChange() {
    var next = normalizeHash(location.hash);
    if (next === currentHash) return;
    if (guard && guard.isDirty()) {
      var previous = currentHash;
      guard.confirmLeave().then(function (ok) {
        if (ok) applyRoute(next);
        else location.hash = previous;
      });
      return;
    }
    applyRoute(next);
  }

  async function loadState(forceRender) {
    if (loading) return;
    loading = true;
    try {
      var data = await api("/api/state");
      state = data;
      lastPollError = "";
      updateChrome();
      if (forceRender) {
        renderCurrent();
      } else if (currentView === "status") {
        $("view").innerHTML = renderStatus();
      } else if (currentView === "model") {
        updateModelTestDisplay();
      }
    } catch (err) {
      var message = apiError(err);
      if (message !== lastPollError) {
        lastPollError = message;
        toast(message, "error");
      }
    } finally {
      loading = false;
    }
  }

  function applyStateResponse(res) {
    if (res && res.state) {
      state = res.state;
      updateChrome();
      renderCurrent();
    }
  }

  function botFormDoc() {
    var doc = {
      name: value("botName"),
      personality: value("botPersonality"),
      channel: {
        kind: value("channelKind"),
        name: value("channelName"),
        region: value("channelRegion")
      },
      path_hash_mode: Number(value("stationPathHash"))
    };
    var key = value("channelKey");
    if (key) doc.channel.psk_hex = key;
    return doc;
  }

  function modelFormDoc() {
    var doc = {
      url: value("modelUrl"),
      model: value("modelName"),
      temperature: Number(value("modelTemperature")),
      max_tokens: Number(value("modelMaxTokens")),
      timeout_s: Number(value("modelTimeout")),
      verify_tls: checked("modelVerifyTls"),
      clear_api_key: checked("clearApiKey")
    };
    var key = value("modelApiKey");
    if (key) doc.api_key = key;
    return doc;
  }

  function behaviorFormDoc() {
    return {
      min_reply_delay_s: Number(value("behaviorReplyDelay")),
      min_send_gap_s: Number(value("behaviorGap")),
      max_messages_per_hour: Number(value("behaviorHourly")),
      wake_min_minutes: Number(value("behaviorWakeMin")),
      wake_max_minutes: Number(value("behaviorWakeMax")),
      retry_delay_s: Number(value("behaviorRetry"))
    };
  }

  async function saveCurrent() {
    if (!state || saving || currentView === "status") return;
    saving = true;
    updateSaveButtons();
    try {
      var res = null;
      if (currentView === "bot") res = await api("/api/bot", "PUT", botFormDoc());
      else if (currentView === "model") res = await api("/api/model", "PUT", modelFormDoc());
      else res = await api("/api/behavior", "PUT", behaviorFormDoc());
      applyStateResponse(res);
      toast("Saved", "ok");
    } catch (err) {
      toast(apiError(err), "error");
    } finally {
      saving = false;
      updateSaveButtons();
    }
  }

  function discardCurrent() {
    if (currentView === "status") return;
    renderCurrent();
    toast("Changes discarded");
  }

  async function togglePause() {
    if (!state) return;
    try {
      var res = await api("/api/pause", "POST", { paused: !state.paused });
      applyStateResponse(res);
      toast(state.paused ? "AI Chat paused" : "AI Chat resumed", "ok");
    } catch (err) {
      toast(apiError(err), "error");
    }
  }

  async function forgetConversation() {
    if (!state) return;
    var ok = await McmpyUI.confirm({
      eyebrow: "Memory",
      title: "Forget conversation?",
      message: "This clears the saved transcript, the model's private memory notes and any pending wake-up. Bot, channel, model and behavior settings stay intact.",
      confirmLabel: "Forget conversation",
      cancelLabel: "Keep conversation",
      danger: true
    });
    if (!ok) return;
    try {
      var res = await api("/api/forget", "POST", {});
      applyStateResponse(res);
      toast("Conversation forgotten", "ok");
    } catch (err) {
      toast(apiError(err), "error");
    }
  }

  async function startModelTest() {
    if (!state) return;
    try {
      var res = await api("/api/model/test", "POST", modelFormDoc());
      state = res.state;
      updateChrome();
      updateModelTestDisplay();
    } catch (err) {
      toast(apiError(err), "error");
    }
  }

  function resetPersonality() {
    if (!state || !$("botPersonality")) return;
    $("botPersonality").value = state.limits.default_personality;
    markDirty();
    toast("Default personality restored in the form. Save to apply.");
  }

  function handleAction(action, node) {
    if (action === "toggle-pause") togglePause();
    else if (action === "forget-conversation") forgetConversation();
    else if (action === "reset-personality") resetPersonality();
    else if (action === "test-model") startModelTest();
    else if (action === "preset-openrouter" || action === "preset-local") {
      var url = node.getAttribute("data-url") || "";
      if ($("modelUrl") && url) {
        $("modelUrl").value = url;
        updateTlsWarning();
        markDirty();
      }
    }
  }

  function onFieldInput(event) {
    var target = event && event.target;
    if (!target) return;
    if (target.id === "botName") updateBudgetHint();
    if (target.id === "channelName" || target.id === "channelKind") updateChannelFields();
    if (target.id === "modelUrl") updateTlsWarning();
    markDirty();
  }

  function onFieldChange(event) {
    var target = event && event.target;
    if (!target) return;
    if (target.id === "channelKind" || target.id === "channelName") updateChannelFields();
    if (target.id === "modelVerifyTls" || target.id === "clearApiKey") updateTlsWarning();
    markDirty();
  }

  function onLeave() {
    if (pollTask) {
      pollTask.stop();
      pollTask = null;
    }
    if (guard) guard.reset();
    state = null;
    loading = false;
    saving = false;
    lastPollError = "";
    initialSnapshot = "";
    currentHash = "#/status";
    currentView = "status";
    if ($("view")) $("view").innerHTML = "";
    if (saveBar) saveBar.hide();
  }

  function bind() {
    McmpyUI.enhance();
    guard = McmpyUI.unsaved({
      title: "Discard unsaved changes?",
      message: "Unsaved changes on this page will be lost.",
      confirmLabel: "Discard",
      cancelLabel: "Keep editing",
      onChange: function (dirty) {
        if (saveBar) {
          if (dirty) saveBar.show();
          else saveBar.hide();
        }
      }
    });
    saveBar = McmpyUI.saveBar({
      mount: "#saveBarMount",
      note: "Unsaved changes",
      detail: "Save this page before leaving.",
      hidden: true,
      actions: [
        { id: "discard", label: "Discard", variant: "secondary" },
        { id: "save", label: "Save changes", variant: "primary" }
      ],
      onAction: function (action) {
        if (action === "save") saveCurrent();
        else discardCurrent();
      }
    });
    nav = McmpyUI.nav({
      mount: "#mcNav",
      brand: {
        app: "AI Chat",
        subtitle: "Channel companion",
        href: "#/status",
        ariaLabel: "mcmpy AI Chat home"
      },
      label: "AI Chat sections",
      items: [
        { id: "status", label: "Status", href: "#/status", icon: "info" },
        { id: "bot", label: "Bot", href: "#/bot", icon: "apps" },
        { id: "model", label: "Model", href: "#/model", icon: "power" },
        { id: "behavior", label: "Behavior", href: "#/behavior", icon: "sliders" }
      ],
      onSelect: function (item, event) {
        if (event) event.preventDefault();
        navigate(item.href);
        return false;
      }
    });
    topbar = McmpyUI.topbar({
      mount: "#mcTopbar",
      appName: "AI Chat",
      onSignOut: function () { if (auth) auth.signOut(); },
      restartMessage: "Restarting briefly interrupts AI Chat and drops any pending wake-up."
    });

    $("view").addEventListener("click", function (event) {
      var actionNode = event.target.closest("[data-action]");
      if (actionNode && !actionNode.disabled) handleAction(actionNode.getAttribute("data-action"), actionNode);
    });
    $("view").addEventListener("input", onFieldInput);
    $("view").addEventListener("change", onFieldChange);
    $("view").addEventListener("submit", function (event) {
      event.preventDefault();
      saveCurrent();
    });
    document.addEventListener("click", function (event) {
      var link = event.target.closest("a[data-nav-link]");
      if (!link) return;
      var href = link.getAttribute("href");
      if (href && href.charAt(0) === "#") {
        event.preventDefault();
        navigate(href);
      }
    });
    window.addEventListener("hashchange", onHashChange);
  }

  function boot() {
    bind();
    auth = McmpyUI.authFlow({
      app: "#app",
      boot: { text: "Connecting to station" },
      errorText: "Could not reach AI Chat",
      login: {
        brand: { app: "AI Chat" },
        eyebrow: "Protected station",
        title: "Sign in to continue",
        description: "Enter the shared web password configured in manager mode.",
        note: { label: "CHANNEL AI COMPANION", text: "Tool-calling model, bounded memory and relative wake-ups. Served entirely by the device." }
      },
      onEnter: async function () {
        await loadState(false);
        applyRoute(location.hash || "#/status");
        if (pollTask) pollTask.stop();
        pollTask = McmpyUI.poll(function () { return loadState(false); }, 3000, { immediate: false });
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
