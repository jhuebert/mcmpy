(function () {
  "use strict";

  var S = null;
  var F = null;
  var PACKETS = [];
  var packetSeq = 0;
  var appActive = false;
  var mainPoll = null;
  var packetPoll = null;
  var topbar = null;
  var nav = null;
  var auth = null;
  var lastErrorSignature = "";

  var ui = {
    page: "repeater",
    search: "",
    paused: false
  };

  var ICONS = {
    radio: '<circle cx="12" cy="12" r="2"/><path d="M8.5 8.5a5 5 0 0 0 0 7M15.5 8.5a5 5 0 0 1 0 7M5.5 5.5a9.2 9.2 0 0 0 0 13M18.5 5.5a9.2 9.2 0 0 1 0 13"/>',
    copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1"/>',
    shield: '<path d="M12 3 4.5 6v6c0 4.4 3 7.7 7.5 9 4.5-1.3 7.5-4.6 7.5-9V6L12 3Z"/><path d="m9 12 2 2 4-4"/>',
    activity: '<path d="M3 12h4l3-8 4 16 3-8h4"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    trash: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6"/>',
    edit: '<path d="M4 20h4l11-11-4-4L4 16v4Z"/><path d="m13.5 6.5 4 4"/>',
    "arrow-up": '<path d="M12 19V5M6 11l6-6 6 6"/>',
    "arrow-down": '<path d="M12 5v14M6 13l6 6 6-6"/>',
    refresh: '<path d="M20 11a8 8 0 1 0-2.3 6.7"/><path d="M20 4v7h-7"/>',
    "alert-triangle": '<path d="M12 3 2.5 20h19L12 3Z"/><path d="M12 9v5M12 17.2v.2"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5v.2"/>',
    check: '<path d="m5 12 4.5 4.5L19 7"/>',
    x: '<path d="M5 5l14 14M19 5 5 19"/>',
    key: '<circle cx="8" cy="15" r="4"/><path d="m11 12 9-9M16 7l3 3M14 9l2 2"/>',
    search: '<circle cx="11" cy="11" r="6.5"/><path d="m16 16 4.5 4.5"/>',
    pause: '<path d="M8 5v14M16 5v14"/>',
    play: '<path d="m7 4 13 8-13 8V4Z"/>'
  };

  var PAYLOAD_TYPES = [
    ["req", "Request"],
    ["response", "Response"],
    ["txt", "Text"],
    ["ack", "ACK"],
    ["advert", "Advert"],
    ["grp_txt", "Group text"],
    ["grp_data", "Group data"],
    ["anon_req", "Anon request"],
    ["path", "Path"],
    ["trace", "Trace"],
    ["multipart", "Multipart"],
    ["control", "Control"],
    ["raw_custom", "Raw custom"]
  ];
  var TYPE_LABELS = {};
  PAYLOAD_TYPES.forEach(function (item) { TYPE_LABELS[item[0]] = item[1]; });
  var PACKET_TYPE_LABELS = {
    REQ: "Request",
    RESPONSE: "Response",
    TXT: "Text",
    ACK: "ACK",
    ADVERT: "Advert",
    GRP_TXT: "Group text",
    GRP_DATA: "Group data",
    ANON_REQ: "Anon request",
    PATH: "Path",
    TRACE: "Trace",
    MULTIPART: "Multipart",
    CONTROL: "Control",
    RAW_CUSTOM: "Raw custom"
  };
  var PATH_ANCHORS = {
    any: "Anywhere",
    first: "Starts path",
    last: "Ends path",
    whole: "Whole path"
  };
  var OUTCOMES = {
    forwarded: ["Forwarded", "ok"],
    blocked: ["Blocked", "danger"],
    local: ["Local", "info"],
    duplicate: ["Duplicate", "pending"],
    transit: ["Transit", ""]
  };

  function $(id) { return document.getElementById(id); }
  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (ch) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch];
    });
  }
  function clone(value) { return JSON.parse(JSON.stringify(value)); }
  function iconSvg(name) {
    var body = ICONS[name] || ICONS.info;
    return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + body + "</svg>";
  }
  function hydrateIcons(root) {
    var scope = root || document;
    Array.prototype.forEach.call(scope.querySelectorAll("[data-icon]"), function (el) {
      var name = el.getAttribute("data-icon");
      if (el.getAttribute("data-icon-ready") === name) return;
      el.innerHTML = iconSvg(name);
      el.setAttribute("data-icon-ready", name);
    });
  }
  function icon(name, cls) {
    return '<span' + (cls ? ' class="' + cls + '"' : "") + ' data-icon="' + esc(name) + '"></span>';
  }
  function toast(message, isError) {
    McmpyUI.toast(message, isError ? "error" : "ok", { timeout: isError ? 4800 : 3200 });
  }
  function badge(text, cls) {
    return '<span class="mc-badge' + (cls ? " mc-badge-" + cls : "") + '">' + esc(text) + "</span>";
  }
  function emptyState(iconName, title, text, compact) {
    return '<div class="mc-empty-state' + (compact ? " compact" : "") + '"><div class="mc-empty-icon">' + icon(iconName) + "</div><strong>" + esc(title) + "</strong>" + (text ? "<p>" + esc(text) + "</p>" : "") + "</div>";
  }
  function pageHead(eyebrow, title, description, actions) {
    return '<div class="mc-page-head"><div><span class="mc-eyebrow">' + esc(eyebrow) + "</span><h1>" + esc(title) + "</h1>" + (description ? "<p>" + esc(description) + "</p>" : "") + "</div>" + (actions ? '<div class="mc-page-actions">' + actions + "</div>" : "") + "</div>";
  }

  // -- session and HTTP -------------------------------------------------------

  function api(path, body, method, options) {
    var verb = method || (body !== undefined && body !== null ? "POST" : "GET");
    var opts = options || {};
    return McmpyUI.request(path, {
      method: verb,
      body: body,
      timeout: opts.timeout
    });
  }

  function loadState() {
    return api("/api/state").then(function (doc) {
      S = doc;
      lastErrorSignature = errorSignature();
      return doc;
    });
  }
  function loadFilters() {
    return api("/api/filters").then(function (doc) {
      F = doc;
      return doc;
    });
  }
  function reloadFilters() {
    return loadFilters().then(function () {
      if (appActive && ui.page === "filters") renderCurrent(true);
    }).catch(function (err) {
      if (!(err && err.unauthorized)) toast((err && err.message) || "Could not load filters", true);
    });
  }

  function errorsList() {
    var out = [];
    if (!S) return out;
    (S.device_errors || []).forEach(function (e) { out.push({ where: "device " + e.where, error: e.error }); });
    var rep = S.repeater || {};
    (rep.errors || []).forEach(function (e) { out.push({ where: (rep.name || "Repeater") + " " + e.where, error: e.error }); });
    return out.slice(-16);
  }
  function errorSignature() {
    var errors = errorsList().map(function (e) { return e.where + ":" + e.error; }).join("|");
    return errors + "::" + ((S && S.filter_error) || "");
  }
  function renderAttention() {
    var errors = errorsList();
    if (!errors.length) return "";
    var last = errors[errors.length - 1];
    return '<div class="mc-banner mc-banner-danger attention-list">' + icon("alert-triangle") +
      '<div class="mc-banner-body"><strong>' + errors.length + " recorded error" + (errors.length === 1 ? "" : "s") +
      "</strong><span>" + esc(last.where + ": " + last.error) + "</span></div></div>";
  }
  function filterErrorBanner() {
    if (!S || !S.filter_error) return "";
    return '<div class="mc-banner mc-banner-danger attention-list">' + icon("alert-triangle") +
      '<div class="mc-banner-body"><strong>Filter file could not be loaded</strong><span>' +
      esc(S.filter_error) + "</span></div>" +
      '<button type="button" class="mc-btn mc-btn-sm mc-btn-danger" data-action="reset-filters">Reset filters</button></div>';
  }
  function updateChrome() {
    if (!S) return;
    var dev = S.device || {};
    if (nav) nav.setActive(ui.page);
    if (topbar) topbar.setSignOutVisible(!!dev.webui_auth);
    document.title = "mcmpy Repeater";
  }
  function isEditing() {
    if (document.querySelector("dialog.mc-dialog[open]")) return true;
    var active = document.activeElement;
    if (active && active.closest && active.closest("#view")) {
      if (/INPUT|TEXTAREA|SELECT/.test(active.tagName)) return true;
    }
    return false;
  }
  function renderCurrent(force) {
    if (!S) return;
    if (!force && isEditing()) return;
    if (ui.page === "packets") renderPackets();
    else if (ui.page === "filters") renderFilters();
    else renderRepeater();
    updateChrome();
  }

  // -- repeater page -----------------------------------------------------------

  function renderRepeater() {
    var rep = (S && S.repeater) || {};
    var live = !!rep.live;
    var disabled = live ? "" : " disabled";
    var pubkey = rep.pubkey || "";
    var statusBadge = live ? badge("Live on station", "ok") : badge("Repeater unavailable", "danger");
    var identity = '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Identity</h2>' +
      '<p class="mc-panel-sub">Repeater name and public key shared with the mesh.</p></div>' + statusBadge + "</div>" +
      '<form class="repeater-form" data-form="repeater-name" novalidate>' +
      '<div class="mc-field"><label for="repeaterName">Node name</label>' +
      '<input id="repeaterName" maxlength="31" value="' + esc(rep.name || "") + '"' + disabled + "></div>" +
      '<button type="submit" class="mc-btn mc-btn-primary"' + disabled + ">" + icon("check") + "Save name</button></form>" +
      '<div class="repeater-pubkey"><span class="mc-eyebrow">Public key</span>' +
      (pubkey ? '<div class="mc-copy-row"><code class="mc-mono">' + esc(pubkey) + "</code>" +
        '<button type="button" class="mc-icon-btn" data-mc-copy="' + esc(pubkey) + '" data-mc-copy-label="Public key copied" title="Copy public key" aria-label="Copy public key">' + icon("copy") + "</button></div>" :
        '<span class="mc-muted">Unavailable</span>') + "</div></section>";
    var defaultWarning = rep.admin_password_is_default ?
      '<div class="mc-banner mc-banner-warn repeater-warning">' + icon("alert-triangle") +
      '<div class="mc-banner-body"><strong>Default admin password is still active</strong>' +
      "<span>Set a new repeater admin password before exposing this station.</span></div></div>" : "";
    var password = '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Admin password</h2>' +
      '<p class="mc-panel-sub">Used by MeshCore clients for owner commands. It is stored as a hash and never shown after saving.</p></div></div>' +
      defaultWarning +
      '<form class="repeater-form" data-form="repeater-password" novalidate>' +
      '<div class="mc-field"><label for="repeaterAdminNew">New admin password</label>' +
      '<input id="repeaterAdminNew" type="password" maxlength="64" autocomplete="new-password" placeholder="Enter new password"' + disabled + "></div>" +
      '<div class="mc-field"><label for="repeaterAdminConfirm">Confirm password</label>' +
      '<input id="repeaterAdminConfirm" type="password" maxlength="64" autocomplete="new-password" placeholder="Repeat new password"' + disabled + "></div>" +
      '<button type="submit" class="mc-btn mc-btn-primary"' + disabled + ">" + icon("key") + "Set password</button></form></section>";
    var adverts = '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Manual adverts</h2>' +
      '<p class="mc-panel-sub">Send a one-off advert from this repeater. Periodic advert scheduling belongs to a MeshCore client.</p></div></div>' +
      '<div class="mc-form-actions">' +
      '<button type="button" class="mc-btn" data-action="send-advert" data-mode="zero"' + disabled + ">" + icon("radio") + "Send zero-hop advert</button>" +
      '<button type="button" class="mc-btn" data-action="send-advert" data-mode="flood"' + disabled + ">" + icon("radio") + "Send flood advert</button></div></section>";
    $("view").innerHTML = pageHead("Station basics", "Repeater",
      "Name, public key, admin access and manual adverts for this repeater.") +
      renderAttention() +
      '<div class="repeater-stack">' + identity + password + adverts + "</div>";
    hydrateIcons($("view"));
  }

  function saveRepeaterName(form) {
    var input = form.querySelector("#repeaterName");
    var name = input.value.trim();
    if (!name) {
      toast("Enter a repeater name.", true);
      input.focus();
      return;
    }
    api("/api/repeater", { name: name }, "POST").then(function () {
      return loadState().then(function () {
        renderCurrent(true);
        toast("Repeater name saved");
      });
    }).catch(function (err) {
      toast((err && err.message) || "Could not save repeater name", true);
      loadState().then(function () { renderCurrent(true); }).catch(function () {});
    });
  }

  function saveRepeaterPassword(form) {
    var pwInput = form.querySelector("#repeaterAdminNew");
    var confirmInput = form.querySelector("#repeaterAdminConfirm");
    var password = pwInput.value;
    if (!password) {
      toast("Enter a new admin password.", true);
      pwInput.focus();
      return;
    }
    if (password !== confirmInput.value) {
      toast("The two passwords do not match.", true);
      confirmInput.focus();
      return;
    }
    api("/api/repeater", { admin_password: password }, "POST").then(function () {
      return loadState().then(function () {
        renderCurrent(true);
        toast("Admin password updated");
      });
    }).catch(function (err) {
      toast((err && err.message) || "Could not update admin password", true);
    });
  }

  function sendAdvert(mode) {
    var label = mode === "zero" ? "Zero-hop advert" : "Flood advert";
    api("/api/advert", { mode: mode }, "POST").then(function (doc) {
      if (doc && doc.success === false) {
        toast(label + " send failed", true);
        return;
      }
      toast(label + " sent");
    }).catch(function (err) {
      toast((err && err.message) || "Could not send advert", true);
    });
  }

  // -- filter document helpers -------------------------------------------------

  function currentDocument() {
    if (!F) return null;
    return {
      version: 1,
      rules_enabled: !!F.document.rules_enabled,
      monitor: !!F.document.monitor,
      rules: clone(F.document.rules || []),
      services: clone(F.document.services || {
        advert_limiter: { enabled: false, hours: 0 },
        dead_pair: { enabled: false }
      })
    };
  }
  function commitDocument(doc) {
    return api("/api/filters", { revision: F.revision, document: doc }, "PUT").then(function (snapshot) {
      F = snapshot;
      if (S) S.filter_error = snapshot.error || null;
      return snapshot;
    });
  }
  function applyDocument(doc, message) {
    return commitDocument(doc).then(function () {
      renderCurrent(true);
      if (message) toast(message);
    }).catch(function (err) {
      toast((err && err.message) || "Could not save filters", true);
      return reloadFilters();
    });
  }
  function fmtNum(value) {
    var num = Number(value);
    if (!isFinite(num)) return String(value);
    return String(Number(num.toFixed(2)));
  }
  function rangeSummary(interval, unit) {
    if (!interval) return "";
    var lo = interval[0];
    var hi = interval[1];
    if ((lo == null || lo === "") && (hi == null || hi === "")) return "";
    var text;
    if (lo != null && lo !== "" && hi != null && hi !== "") {
      text = String(lo) === String(hi) ? fmtNum(lo) : fmtNum(lo) + " to " + fmtNum(hi);
    } else if (lo != null && lo !== "") {
      text = "at least " + fmtNum(lo);
    } else {
      text = "at most " + fmtNum(hi);
    }
    return text + (unit ? " " + unit : "");
  }
  function ruleSummary(rule) {
    var m = rule.match || {};
    var parts = [];
    if (m.types && m.types.length) {
      parts.push(m.types.map(function (name) { return TYPE_LABELS[name] || name; }).join(", "));
    }
    if (m.route) parts.push(m.route);
    if (m.hops) parts.push("hops " + rangeSummary(m.hops));
    if (m.length) parts.push("length " + rangeSummary(m.length, "bytes"));
    if (m.snr) parts.push("SNR " + rangeSummary(m.snr, "dB"));
    if (m.rssi) parts.push("RSSI " + rangeSummary(m.rssi, "dBm"));
    if (m.path && m.path.hashes && m.path.hashes.length) {
      var anchor = PATH_ANCHORS[m.path.anchor] || "Anywhere";
      parts.push("path " + anchor.toLowerCase() + " " + m.path.hashes.join(">"));
    }
    if (m.path_sizes && m.path_sizes.length) {
      parts.push("hop width " + m.path_sizes.join(", ") + " byte" + (m.path_sizes.length === 1 && Number(m.path_sizes[0]) === 1 ? "" : "s"));
    }
    if (m.src && m.src.length) parts.push("source " + m.src.join(", "));
    if (m.channels && m.channels.length) parts.push("channel " + m.channels.join(", "));
    if (m.channel_hash != null) {
      parts.push("channel hash 0x" + ("0" + Number(m.channel_hash).toString(16)).slice(-2).toUpperCase());
    }
    if (m.regions && m.regions.length) parts.push("region " + m.regions.join(", "));
    if (m.sender) parts.push("sender /" + m.sender + "/");
    if (m.text) parts.push("text /" + m.text + "/");
    if (rule.probability != null && Number(rule.probability) < 100) {
      parts.push("probability " + rule.probability + "%");
    }
    if (rule.throttle_s) parts.push("throttle " + rule.throttle_s + "s");
    return parts.length ? parts.join(", ") : "every packet";
  }
  function ruleCard(rule, index, total) {
    var hits = (F.stats && F.stats.rules && F.stats.rules[rule.id]) || 0;
    var actionBadge = badge(rule.action === "drop" ? "Drop" : "Allow", rule.action === "drop" ? "danger" : "info");
    var badges = [actionBadge];
    if (!rule.enabled) badges.push(badge("Disabled", "pending"));
    if (F.document.monitor) badges.push(badge("Monitor only", "warn"));
    var meta = "<span>" + hits + " match" + (hits === 1 ? "" : "es") + "</span>";
    return '<article class="rule-card' + (rule.enabled ? "" : " rule-disabled") + '" data-rule-id="' + esc(rule.id) + '">' +
      '<label class="mc-switch-field rule-switch" title="Enable rule"><input type="checkbox" data-rule-enabled="' + esc(rule.id) + '"' + (rule.enabled ? " checked" : "") + ' aria-label="Enable ' + esc(rule.name) + '"><span class="mc-switch"></span><span class="mc-switch-copy"><strong>Enabled</strong></span></label>' +
      '<div class="rule-main"><div class="rule-title"><strong>' + esc(rule.name) + "</strong>" + badges.join("") + "</div>" +
      '<p class="rule-summary">' + esc(ruleSummary(rule)) + "</p>" +
      '<div class="rule-meta">' + meta + "</div></div>" +
      '<div class="rule-actions">' +
      '<button type="button" class="mc-icon-btn" data-action="rule-move" data-index="' + index + '" data-dir="up" title="Move rule up" aria-label="Move ' + esc(rule.name) + ' up"' + (index === 0 ? " disabled" : "") + ">" + icon("arrow-up") + "</button>" +
      '<button type="button" class="mc-icon-btn" data-action="rule-move" data-index="' + index + '" data-dir="down" title="Move rule down" aria-label="Move ' + esc(rule.name) + ' down"' + (index === total - 1 ? " disabled" : "") + ">" + icon("arrow-down") + "</button>" +
      '<button type="button" class="mc-icon-btn" data-action="edit-rule" data-index="' + index + '" title="Edit rule" aria-label="Edit ' + esc(rule.name) + '">' + icon("edit") + "</button>" +
      '<button type="button" class="mc-icon-btn" data-action="duplicate-rule" data-index="' + index + '" title="Duplicate rule" aria-label="Duplicate ' + esc(rule.name) + '">' + icon("plus") + "</button>" +
      '<button type="button" class="mc-icon-btn rule-danger" data-action="delete-rule" data-index="' + index + '" title="Delete rule" aria-label="Delete ' + esc(rule.name) + '">' + icon("trash") + "</button>" +
      "</div></article>";
  }

  function serviceStatsText(name) {
    var stats = (F.stats && F.stats.services) || {};
    var svc = stats[name] || {};
    if (name === "advert_limiter") {
      return "Dropped <b>" + Number(svc.drops || 0) + "</b> advert" + (Number(svc.drops || 0) === 1 ? "" : "s") +
        ", tracking <b>" + Number(svc.tracked || 0) + "</b> origin" + (Number(svc.tracked || 0) === 1 ? "" : "s") + ".";
    }
    var state = svc.state || {};
    return "Dropped <b>" + Number(svc.drops || 0) + "</b> request" + (Number(svc.drops || 0) === 1 ? "" : "s") +
      ", pending <b>" + Number(state.pending || 0) + "</b>, tracked <b>" + Number(state.tracked || 0) +
      "</b>, dead <b>" + Number(state.dead || 0) + "</b>, throttled probes <b>" + Number(state.probes_throttled || 0) + "</b>.";
  }

  function renderProtectionPanel() {
    var services = F.document.services || {};
    var advert = services.advert_limiter || { enabled: false, hours: 0 };
    var dead = services.dead_pair || { enabled: false };
    return '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Automatic protections</h2>' +
      '<p class="mc-panel-sub">Run on packets that no manual rule drops.</p></div></div>' +
      '<div class="service-list">' +
      '<div class="service-card"><div class="service-head"><div><h3>Advert limiter</h3>' +
      '<p>Forward one advert per origin at most once per window.</p></div>' +
      '<label class="mc-switch-field"><input type="checkbox" data-action="toggle-advert-limiter"' + (advert.enabled ? " checked" : "") + ' aria-label="Enable advert limiter"><span class="mc-switch"></span></label></div>' +
      '<div class="service-fields"><div class="mc-field"><label for="advertHours">Window (hours)</label>' +
      '<input id="advertHours" type="number" min="0" max="65535" step="1" value="' + esc(advert.hours != null ? advert.hours : 0) + '"></div></div>' +
      '<p class="service-stats">' + serviceStatsText("advert_limiter") + "</p></div>" +
      '<div class="service-card"><div class="service-head"><div><h3>Dead-pair backoff</h3>' +
      '<p>Throttle repeated flood requests whose pair never answers.</p></div>' +
      '<label class="mc-switch-field"><input type="checkbox" data-action="toggle-dead-pair"' + (dead.enabled ? " checked" : "") + ' aria-label="Enable dead-pair backoff"><span class="mc-switch"></span></label></div>' +
      '<p class="service-stats">' + serviceStatsText("dead_pair") + "</p></div>" +
      "</div></section>";
  }

  function renderChannelsPanel() {
    var channels = F.channels || [];
    var rows = channels.map(function (ch) {
      var hash = "0x" + ("0" + Number(ch.hash || 0).toString(16)).slice(-2).toUpperCase();
      return '<div class="channel-row"><div class="channel-main"><strong>' + esc(ch.name) + '</strong><span class="mc-mono">' + esc(hash) + "</span>" +
        (ch.derived ? badge("Derived", "info") : "") + "</div>" +
        '<button type="button" class="mc-icon-btn rule-danger" data-action="remove-channel" data-name="' + esc(ch.name) + '" title="Remove channel" aria-label="Remove channel ' + esc(ch.name) + '">' + icon("trash") + "</button></div>";
    }).join("");
    if (!rows) {
      rows = '<p class="panel-help">No channel keys yet. Content rules and channel-name matches need a key here.</p>';
    }
    return '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Channels for content rules</h2>' +
      '<p class="mc-panel-sub">Keys stay in the filter document and decrypt relay traffic for rules only.</p></div>' +
      badge(channels.length + " / " + (F.limits && F.limits.channels ? F.limits.channels : 32), "") + "</div>" +
      '<div class="mc-panel-body"><div class="channel-list">' + rows + "</div>" +
      '<form class="channel-form" data-form="add-channel">' +
      '<div class="mc-field"><label for="channelName">Channel name</label><input id="channelName" name="name" maxlength="31" placeholder="Public or #test" required></div>' +
      '<div class="mc-field"><label for="channelKey">Key (hex, optional for #)</label><input id="channelKey" name="key" maxlength="64" placeholder="32 or 64 hex chars" autocomplete="off" spellcheck="false"></div>' +
      '<button type="submit" class="mc-btn mc-btn-primary">' + icon("plus") + "Add channel</button></form></div></section>";
  }

  function renderFilters() {
    if (!F) {
      $("view").innerHTML = pageHead("Repeater filters", "Filters", "Ordered relay rules, automatic protections and filter channel keys.") +
        renderAttention() + filterErrorBanner() +
        '<section class="mc-panel"><p class="panel-help">Loading filters from the device...</p></section>';
      hydrateIcons($("view"));
      return;
    }
    var doc = F.document;
    var rules = doc.rules || [];
    var ruleHtml = rules.length ? rules.map(function (rule, idx) { return ruleCard(rule, idx, rules.length); }).join("") :
      emptyState("shield", "No manual rules yet", "Add a rule to match traffic by packet fields, path, channel, region or decrypted message content.", true);
    var rulesPanel = '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Manual rules</h2>' +
      '<p class="mc-panel-sub">Checked top to bottom, first matching rule decides. Leave a group empty to ignore it.</p></div>' +
      '<button type="button" class="mc-btn mc-btn-primary" data-action="add-rule">' + icon("plus") + "Add rule</button></div>" +
      '<div class="rules-toolbar">' +
      '<label class="mc-switch-field"><input type="checkbox" data-action="toggle-rules-enabled"' + (doc.rules_enabled ? " checked" : "") + '><span class="mc-switch"></span><span class="mc-switch-copy"><strong>Apply manual rules</strong></span></label>' +
      '<label class="mc-switch-field"><input type="checkbox" data-action="toggle-monitor"' + (doc.monitor ? " checked" : "") + '><span class="mc-switch"></span><span class="mc-switch-copy"><strong>Monitor only</strong><small>Count matches without dropping.</small></span></label>' +
      '<span class="mc-toolbar-spacer"></span>' +
      '<button type="button" class="mc-btn mc-btn-sm" data-action="reset-filter-stats">' + icon("refresh") + "Reset counters</button>" +
      "</div>" +
      '<div class="rule-list">' + ruleHtml + "</div>" +
      '<div class="mc-panel-foot">Manual rules are checked in order. Automatic protections run on packets that no rule drops; an Allow rule stops the list and still lets protections run. Match counts reset on station restart.</div></section>';
    var resetPanel = '<section class="mc-panel filter-reset-panel"><div class="filter-reset-row"><div class="filter-reset-copy"><strong>Reset filters</strong>' +
      "<p>Delete every rule, service setting and channel key on this repeater.</p></div>" +
      '<button type="button" class="mc-btn mc-btn-sm mc-btn-danger" data-action="reset-filters">Reset filters</button></div></section>';
    var live = S && S.repeater && S.repeater.live;
    var statusBadge = live ? badge("Live on station", "ok") : badge("Repeater unavailable", "danger");
    $("view").innerHTML = pageHead("Repeater filters", "Filters",
      "Ordered relay rules, automatic protections and filter channel keys. Applied on the station without a browser open.",
      statusBadge) +
      renderAttention() + filterErrorBanner() +
      rulesPanel +
      '<div class="filter-grid">' + renderProtectionPanel() + renderChannelsPanel() + "</div>" +
      resetPanel;
    hydrateIcons($("view"));
  }

  // -- rule editor -------------------------------------------------------------

  function newRuleId() {
    return "r" + Date.now().toString(36) + Math.floor(Math.random() * 1296).toString(36);
  }
  function chipOptions(name, options, selected) {
    var picked = {};
    (selected || []).forEach(function (value) { picked[String(value)] = true; });
    return options.map(function (opt) {
      var value = String(opt[0]);
      return '<label class="chip"><input type="checkbox" name="' + esc(name) + '" value="' + esc(value) + '"' + (picked[value] ? " checked" : "") + "><span>" + esc(opt[1]) + "</span></label>";
    }).join("");
  }
  function rangeField(base, label, minPlaceholder, maxPlaceholder, interval, step) {
    var lo = interval && interval[0] != null ? interval[0] : "";
    var hi = interval && interval[1] != null ? interval[1] : "";
    return '<div class="mc-field"><label for="rule' + base + 'Min">' + esc(label) + '</label><div class="range-pair">' +
      '<input id="rule' + base + 'Min" type="number" step="' + esc(step || "1") + '" placeholder="' + esc(minPlaceholder) + '" value="' + esc(lo) + '" aria-label="' + esc(label) + ' minimum">' +
      "<span>to</span>" +
      '<input id="rule' + base + 'Max" type="number" step="' + esc(step || "1") + '" placeholder="' + esc(maxPlaceholder) + '" value="' + esc(hi) + '" aria-label="' + esc(label) + ' maximum"></div></div>';
  }
  function pathHashRowHtml(value) {
    return '<div class="path-hash-row"><input data-rule-path-hash maxlength="8" placeholder="AA or AABB" value="' + esc(value || "") + '" aria-label="Path hash">' +
      '<button type="button" class="mc-icon-btn rule-danger" data-rule-path-remove aria-label="Remove path hash">' + icon("x") + "</button></div>";
  }
  function ruleFormHtml(rule) {
    var m = rule.match || {};
    var pathHashes = (m.path && m.path.hashes && m.path.hashes.length) ? m.path.hashes : [""];
    var anchor = (m.path && m.path.anchor) || "any";
    var channelOptions = (F.channels || []).map(function (ch) { return [ch.name, ch.name]; });
    var regions = ["unscoped"].concat(F.regions || []);
    (m.regions || []).forEach(function (name) {
      if (regions.indexOf(name) < 0) regions.push(name);
    });
    var regionOptions = regions.map(function (name) { return [name, name === "unscoped" ? "Unscoped" : name]; });
    var routeOptions = [["", "Any"], ["flood", "Flood"], ["direct", "Direct"]].map(function (opt) {
      return '<option value="' + opt[0] + '"' + ((m.route || "") === opt[0] ? " selected" : "") + ">" + opt[1] + "</option>";
    }).join("");
    var anchorOptions = Object.keys(PATH_ANCHORS).map(function (key) {
      return '<option value="' + key + '"' + (anchor === key ? " selected" : "") + ">" + esc(PATH_ANCHORS[key]) + "</option>";
    }).join("");
    var sizeOptions = [1, 2, 3, 4].map(function (n) {
      return [n, n + " byte" + (n === 1 ? "" : "s")];
    });
    var channelHtml = channelOptions.length ?
      '<div class="chip-grid">' + chipOptions("ruleChannel", channelOptions, m.channels || []) + "</div>" :
      '<p class="mc-hint">Add a channel in the Channels panel first to match channel names or message content.</p>';
    var regionHtml = '<div class="chip-grid">' + chipOptions("ruleRegion", regionOptions, m.regions || []) + "</div>";
    return '<div class="rule-editor">' +
      '<div class="rule-preview" data-rule-preview aria-live="polite"></div>' +
      '<div class="mc-form-grid">' +
      '<div class="mc-field mc-span-2"><label for="ruleName">Rule name</label><input id="ruleName" maxlength="64" value="' + esc(rule.name || "") + '" required></div>' +
      '<div class="mc-field"><label for="ruleAction">Action</label><select id="ruleAction"><option value="drop"' + (rule.action === "drop" ? " selected" : "") + '>Drop packet</option><option value="allow"' + (rule.action === "allow" ? " selected" : "") + '>Allow and stop checking</option></select></div>' +
      '<div class="mc-field"><label class="mc-switch-field"><input type="checkbox" id="ruleEnabled"' + (rule.enabled !== false ? " checked" : "") + '><span class="mc-switch"></span><span class="mc-switch-copy"><strong>Rule enabled</strong><small>Turn off to keep the rule without applying it.</small></span></label></div>' +
      "</div>" +
      '<fieldset class="rule-group"><legend>Packet</legend><div class="mc-form-grid">' +
      '<div class="mc-field mc-span-2"><label>Packet types (none selected = any)</label><div class="chip-grid">' + chipOptions("ruleType", PAYLOAD_TYPES, m.types || []) + "</div></div>" +
      '<div class="mc-field"><label for="ruleRoute">Route</label><select id="ruleRoute">' + routeOptions + "</select></div>" +
      rangeField("Hops", "Hops", "min", "max", m.hops, "1") +
      rangeField("Length", "Length (bytes)", "min", "max", m.length, "1") +
      rangeField("Snr", "SNR (dB)", "min", "max", m.snr, "0.25") +
      rangeField("Rssi", "RSSI (dBm)", "min", "max", m.rssi, "1") +
      "</div></fieldset>" +
      '<fieldset class="rule-group"><legend>Path and source</legend><div class="mc-form-grid">' +
      '<div class="mc-field"><label for="rulePathAnchor">Path position</label><select id="rulePathAnchor">' + anchorOptions + "</select></div>" +
      '<div class="mc-field"><label>Hop width (none selected = any)</label><div class="chip-grid">' + chipOptions("rulePathSize", sizeOptions, m.path_sizes || []) + "</div></div>" +
      '<div class="mc-field mc-span-2"><label>Path hashes</label><div class="path-hash-rows" id="rulePathHashes">' +
      pathHashes.map(pathHashRowHtml).join("") + "</div>" +
      '<div class="mc-form-actions"><button type="button" class="mc-btn mc-btn-sm" data-rule-path-add>' + icon("plus") + "Add hash</button></div>" +
      '<p class="mc-hint">Match up to 4 adjacent flood hops. Use 1 to 4 bytes of hex per hash.</p></div>' +
      '<div class="mc-field mc-span-2"><label for="ruleSrc">Source hashes</label><input id="ruleSrc" value="' + esc((m.src || []).join(", ")) + '" placeholder="A1, B2">' +
      '<p class="mc-hint">Up to 4 source hash bytes, comma separated. Applies to request, response, text and path packets.</p></div>' +
      "</div></fieldset>" +
      '<fieldset class="rule-group"><legend>Channel and region</legend><div class="mc-form-grid">' +
      '<div class="mc-field mc-span-2"><label>Channels</label>' + channelHtml + "</div>" +
      '<div class="mc-field"><label for="ruleChannelHash">Channel hash (0-255)</label><input id="ruleChannelHash" type="number" min="0" max="255" step="1" value="' + esc(m.channel_hash != null ? m.channel_hash : "") + '"></div>' +
      '<div class="mc-field mc-span-2"><label>Regions</label>' + regionHtml +
      '<p class="mc-hint">Regions come from the repeater configuration. Choose Unscoped for plain flood traffic.</p></div>' +
      "</div></fieldset>" +
      '<fieldset class="rule-group"><legend>Message content</legend><div class="mc-form-grid">' +
      '<div class="mc-field"><label for="ruleSender">Sender matches regex</label><input id="ruleSender" value="' + esc(m.sender || "") + '" placeholder="^promo$" spellcheck="false">' +
      '<p class="mc-hint">Matches the sender name before the colon.</p></div>' +
      '<div class="mc-field"><label for="ruleText">Text matches regex</label><input id="ruleText" value="' + esc(m.text || "") + '" placeholder="buy|sale" spellcheck="false">' +
      '<p class="mc-hint">Only decrypted group text is visible, using the channel keys configured below.</p></div>' +
      "</div></fieldset>" +
      '<details class="rule-advanced"><summary>Advanced gates</summary><div class="mc-form-grid">' +
      '<div class="mc-field"><label for="ruleProbability">Probability (%)</label><input id="ruleProbability" type="number" min="1" max="100" step="1" value="' + esc(rule.probability != null ? rule.probability : 100) + '">' +
      '<p class="mc-hint">Only this percentage of matching packets decides the rule.</p></div>' +
      '<div class="mc-field"><label for="ruleThrottle">Throttle window (seconds)</label><input id="ruleThrottle" type="number" min="0" max="65535" step="1" value="' + esc(rule.throttle_s || 0) + '">' +
      '<p class="mc-hint">The first matching packet in each window slips past; further matches inside it trigger the rule. 0 disables.</p></div>' +
      "</div></details>" +
      "</div>";
  }
  function checkedValues(form, name) {
    var out = [];
    var list = form.querySelectorAll('input[name="' + name + '"]:checked');
    for (var i = 0; i < list.length; i++) out.push(list[i].value);
    return out;
  }
  function readRange(form, base, integer, label) {
    var loText = form.querySelector("#rule" + base + "Min").value.trim();
    var hiText = form.querySelector("#rule" + base + "Max").value.trim();
    if (!loText && !hiText) return null;
    function parseOne(text) {
      if (!text) return null;
      var num = Number(text);
      if (!isFinite(num)) throw new Error(label + " values must be numbers.");
      if (integer && Math.floor(num) !== num) throw new Error(label + " values must be whole numbers.");
      return num;
    }
    var lo = parseOne(loText);
    var hi = parseOne(hiText);
    if (lo != null && hi != null && lo > hi) throw new Error(label + " minimum cannot exceed maximum.");
    return [lo, hi];
  }
  function collectRule(form, ruleId) {
    var name = form.querySelector("#ruleName").value.trim();
    if (!name) throw new Error("Enter a rule name.");
    var match = {};
    var types = checkedValues(form, "ruleType");
    if (types.length) match.types = types;
    var route = form.querySelector("#ruleRoute").value;
    if (route) match.route = route;
    var hops = readRange(form, "Hops", true, "Hops");
    if (hops) match.hops = hops;
    var length = readRange(form, "Length", true, "Length");
    if (length) match.length = length;
    var snr = readRange(form, "Snr", false, "SNR");
    if (snr) match.snr = snr;
    var rssi = readRange(form, "Rssi", true, "RSSI");
    if (rssi) match.rssi = rssi;
    var pathHashes = [];
    var rows = form.querySelectorAll("[data-rule-path-hash]");
    for (var i = 0; i < rows.length; i++) {
      var text = rows[i].value.trim();
      if (text) pathHashes.push(text);
    }
    if (pathHashes.length) match.path = { hashes: pathHashes, anchor: form.querySelector("#rulePathAnchor").value };
    var sizes = checkedValues(form, "rulePathSize");
    if (sizes.length) match.path_sizes = sizes.map(Number);
    var src = form.querySelector("#ruleSrc").value.trim();
    if (src) match.src = src.split(/[\s,]+/).filter(function (value) { return !!value; });
    var channels = checkedValues(form, "ruleChannel");
    if (channels.length) match.channels = channels;
    var channelHash = form.querySelector("#ruleChannelHash").value.trim();
    if (channelHash) {
      var chNum = Number(channelHash);
      if (!isFinite(chNum) || Math.floor(chNum) !== chNum || chNum < 0 || chNum > 255) {
        throw new Error("Channel hash must be 0 to 255.");
      }
      match.channel_hash = chNum;
    }
    var regions = checkedValues(form, "ruleRegion");
    if (regions.length) match.regions = regions;
    var sender = form.querySelector("#ruleSender").value;
    if (sender) match.sender = sender;
    var textPattern = form.querySelector("#ruleText").value;
    if (textPattern) match.text = textPattern;
    var probText = form.querySelector("#ruleProbability").value.trim();
    var probability = probText ? Number(probText) : 100;
    if (!isFinite(probability) || Math.floor(probability) !== probability || probability < 1 || probability > 100) {
      throw new Error("Probability must be a whole number from 1 to 100.");
    }
    var throttleText = form.querySelector("#ruleThrottle").value.trim();
    var throttle = throttleText ? Number(throttleText) : 0;
    if (!isFinite(throttle) || Math.floor(throttle) !== throttle || throttle < 0 || throttle > 65535) {
      throw new Error("Throttle must be a whole number from 0 to 65535.");
    }
    return {
      id: ruleId,
      name: name,
      enabled: form.querySelector("#ruleEnabled").checked,
      action: form.querySelector("#ruleAction").value,
      match: match,
      probability: probability,
      throttle_s: throttle
    };
  }
  function wireRuleEditor(form) {
    var preview = form.querySelector("[data-rule-preview]");
    function updatePreview() {
      if (!preview) return;
      try {
        var rule = collectRule(form, "preview");
        preview.innerHTML = "<strong>" + esc(rule.name) + ":</strong> " +
          esc((rule.action === "drop" ? "Drop" : "Allow") + " " + ruleSummary(rule));
      } catch (err) {
        // Keep the last valid preview while a field is temporarily incomplete.
      }
    }
    form.addEventListener("input", updatePreview);
    form.addEventListener("change", updatePreview);
    form.addEventListener("click", function (event) {
      var target = event.target;
      if (!target || !target.closest) return;
      var addBtn = target.closest("[data-rule-path-add]");
      if (addBtn) {
        event.preventDefault();
        var rows = form.querySelectorAll(".path-hash-row");
        if (rows.length >= 4) {
          toast("Up to 4 path hashes can be matched.", true);
          return;
        }
        var holder = form.querySelector("#rulePathHashes");
        holder.insertAdjacentHTML("beforeend", pathHashRowHtml(""));
        hydrateIcons(holder);
        var inputs = holder.querySelectorAll("[data-rule-path-hash]");
        if (inputs.length) inputs[inputs.length - 1].focus();
        updatePreview();
        return;
      }
      var removeBtn = target.closest("[data-rule-path-remove]");
      if (removeBtn) {
        event.preventDefault();
        var row = removeBtn.closest(".path-hash-row");
        if (!row) return;
        var allRows = form.querySelectorAll(".path-hash-row");
        if (allRows.length <= 1) {
          var only = row.querySelector("[data-rule-path-hash]");
          if (only) only.value = "";
        } else {
          row.parentNode.removeChild(row);
        }
        updatePreview();
      }
    });
    updatePreview();
  }
  function openRuleDialog(existing, index) {
    var editing = existing != null;
    var draft = editing ? clone(existing) : {
      id: newRuleId(),
      name: "New rule",
      enabled: true,
      action: "drop",
      match: {},
      probability: 100,
      throttle_s: 0
    };
    var dialogPromise = McmpyUI.dialog({
      className: "rule-dialog",
      eyebrow: editing ? "Relay rule" : "New relay rule",
      title: editing ? "Edit rule" : "Add rule",
      subtitle: "All selected conditions must match. Leave a group empty to ignore it.",
      submitLabel: editing ? "Save rule" : "Add rule",
      body: ruleFormHtml(draft),
      onMount: function (dialog) {
        var form = dialog.querySelector("form");
        if (form) {
          hydrateIcons(form);
          wireRuleEditor(form);
        }
      },
      onSubmit: async function (form) {
        var updated = collectRule(form, draft.id);
        var doc = currentDocument();
        if (editing) doc.rules[index] = updated;
        else doc.rules.push(updated);
        await commitDocument(doc);
        toast(editing ? "Rule saved" : "Rule added");
        return true;
      }
    });
    dialogPromise.then(function (saved) {
      if (saved === true) renderCurrent(true);
    });
  }

  // -- filters actions ---------------------------------------------------------

  function updateService(name, changes) {
    var doc = currentDocument();
    var services = doc.services || {};
    services[name] = services[name] || {};
    Object.keys(changes).forEach(function (key) { services[name][key] = changes[key]; });
    doc.services = services;
    return applyDocument(doc);
  }
  function moveRule(index, direction) {
    var doc = currentDocument();
    var target = direction === "up" ? index - 1 : index + 1;
    if (target < 0 || target >= doc.rules.length) return;
    var tmp = doc.rules[index];
    doc.rules[index] = doc.rules[target];
    doc.rules[target] = tmp;
    applyDocument(doc);
  }
  function duplicateRule(index) {
    var doc = currentDocument();
    var source = doc.rules[index];
    if (!source) return;
    var copy = clone(source);
    copy.id = newRuleId();
    copy.name = (source.name + " copy").slice(0, 64);
    doc.rules.splice(index + 1, 0, copy);
    applyDocument(doc, "Rule duplicated");
  }
  function deleteRule(index) {
    var doc = currentDocument();
    var rule = doc.rules[index];
    if (!rule) return;
    McmpyUI.confirm({
      eyebrow: "Relay rule",
      title: "Delete " + rule.name + "?",
      message: "This removes the rule from the active filter immediately.",
      confirmLabel: "Delete rule",
      danger: true
    }).then(function (ok) {
      if (!ok) return;
      doc.rules.splice(index, 1);
      applyDocument(doc, "Rule deleted");
    });
  }
  function resetFiltersConfirm() {
    McmpyUI.confirm({
      eyebrow: "Repeater filters",
      title: "Reset all filters?",
      message: "This deletes every manual rule, automatic protection setting and channel key on this repeater.",
      points: [
        "The active filter policy is removed immediately.",
        "Match counters are cleared.",
        "This cannot be undone."
      ],
      confirmLabel: "Reset filters",
      danger: true
    }).then(function (ok) {
      if (!ok) return;
      api("/api/filters/reset", { revision: F ? F.revision : null }, "POST").then(function (snapshot) {
        F = snapshot;
        if (S) S.filter_error = snapshot.error || null;
        renderCurrent(true);
        toast("Filters reset");
      }).catch(function (err) {
        toast((err && err.message) || "Could not reset filters", true);
        reloadFilters();
      });
    });
  }
  function removeChannelConfirm(name) {
    McmpyUI.confirm({
      eyebrow: "Filter channel",
      title: "Remove " + name + "?",
      message: "Rules using this channel must be changed first or the removal will be rejected.",
      confirmLabel: "Remove channel",
      danger: true
    }).then(function (ok) {
      if (!ok) return;
      api("/api/filters/channels", { revision: F.revision, name: name }, "DELETE").then(function (snapshot) {
        F = snapshot;
        if (S) S.filter_error = snapshot.error || null;
        renderCurrent(true);
        toast("Channel removed");
      }).catch(function (err) {
        toast((err && err.message) || "Could not remove channel", true);
      });
    });
  }
  function saveChannelForm(form) {
    var name = form.querySelector("#channelName").value.trim();
    var key = form.querySelector("#channelKey").value.trim();
    if (!name) {
      toast("Enter a channel name.", true);
      return;
    }
    api("/api/filters/channels", { revision: F.revision, name: name, key: key }, "POST").then(function (snapshot) {
      F = snapshot;
      if (S) S.filter_error = snapshot.error || null;
      renderCurrent(true);
      toast("Channel saved");
    }).catch(function (err) {
      toast((err && err.message) || "Could not save channel", true);
    });
  }
  function resetFilterStats() {
    api("/api/filters/stats/reset", { revision: F ? F.revision : null }, "POST").then(function (snapshot) {
      F = snapshot;
      renderCurrent(true);
      toast("Match counters reset");
    }).catch(function (err) {
      toast((err && err.message) || "Could not reset counters", true);
    });
  }

  // -- packets page ------------------------------------------------------------

  function packetTypeLabel(packet) {
    return PACKET_TYPE_LABELS[packet.type_name] || packet.type_name || ("Type " + packet.type);
  }
  function packetTime(packet) {
    if (packet.time_s) return McmpyUI.format.time(packet.time_s);
    if (packet.time && packet.time.length >= 19) return packet.time.slice(11, 19);
    return "-";
  }
  function decisionBadges(packet) {
    var decisions = packet.decisions || [];
    if (!decisions.length) return '<span class="mc-muted">-</span>';
    return decisions.map(function (d) {
      var name = d.name || d.rule_id || "Rule";
      if (d.source === "adaptive") return badge(name, "warn");
      if (d.kind === "drop") return d.enforce ? badge(name, "danger") : badge(name + " (monitor)", "pending");
      if (d.kind === "forward") return badge(name + " (allow)", "info");
      return badge(name, "");
    }).join(" ");
  }
  function outcomeBadge(outcome) {
    var info = OUTCOMES[outcome] || [outcome || "Unknown", ""];
    return badge(info[0], info[1]);
  }
  function filteredPackets() {
    var query = String(ui.search || "").trim().toLowerCase();
    var rows = PACKETS.filter(function (packet) {
      if (!query) return true;
      var text = [
        packetTypeLabel(packet), packet.route, packet.channel, packet.sender, packet.text,
        packet.outcome, (packet.decisions || []).map(function (d) { return d.name; }).join(" ")
      ].join(" ").toLowerCase();
      return text.indexOf(query) >= 0;
    });
    return rows.slice().reverse();
  }
  function renderPacketRows() {
    var tbody = $("packetRows");
    if (!tbody) return;
    var rows = filteredPackets();
    var count = $("packetCount");
    if (count) {
      count.textContent = (ui.paused ? "Paused / " : "") + rows.length + " of " + PACKETS.length + " packets";
    }
    if (!rows.length) {
      var emptyText = PACKETS.length ?
        "No packets match this search." :
        "Traffic appears here as the radio receives frames. The log resets on restart.";
      tbody.innerHTML = '<tr><td colspan="9" class="packet-empty">' + esc(emptyText) + "</td></tr>";
      return;
    }
    tbody.innerHTML = rows.map(function (packet) {
      var message = "-";
      if (packet.sender) {
        message = "<strong>" + esc(packet.sender) + "</strong> " + esc(packet.text || "");
      } else if (packet.text) {
        message = esc(packet.text);
      }
      return '<tr data-packet-seq="' + esc(packet.seq) + '">' +
        '<td class="packet-time">' + esc(packetTime(packet)) + "</td>" +
        '<td>' + esc(packetTypeLabel(packet)) + "</td>" +
        '<td>' + esc(packet.route || "-") + "</td>" +
        '<td class="packet-mono">' + esc(packet.hops != null ? packet.hops : "-") + "</td>" +
        '<td class="packet-mono">' + esc(Number(packet.snr || 0).toFixed(1)) + " dB</td>" +
        '<td>' + esc(packet.channel || "-") + "</td>" +
        '<td class="packet-message">' + message + "</td>" +
        "<td>" + outcomeBadge(packet.outcome) + "</td>" +
        '<td><div class="packet-filter">' + decisionBadges(packet) + "</div></td></tr>";
    }).join("");
  }
  function renderPackets() {
    var paused = ui.paused;
    var action = '<button type="button" class="mc-btn" data-action="toggle-packets-pause">' +
      icon(paused ? "play" : "pause") + (paused ? "Resume" : "Pause") + "</button>";
    $("view").innerHTML = pageHead("Filter activity", "Packets",
      "Recent received frames and how relay rules handled them. The log is bounded RAM and resets on restart.",
      action) +
      renderAttention() + filterErrorBanner() +
      '<section class="mc-panel flush"><div class="packet-toolbar">' +
      '<div class="packet-search"><span class="packet-search-icon">' + icon("search") + '</span>' +
      '<input id="packetSearch" type="search" placeholder="Search type, channel, sender, filter" value="' + esc(ui.search) + '" aria-label="Search packets"></div>' +
      '<span class="packet-toolbar-note" id="packetCount"></span></div>' +
      '<div class="table-wrap"><table class="mc-table packet-table"><thead><tr>' +
      "<th>Time</th><th>Type</th><th>Route</th><th>Hops</th><th>SNR</th><th>Channel</th><th>Message</th><th>Outcome</th><th>Filter</th>" +
      '</tr></thead><tbody id="packetRows"></tbody></table></div></section>';
    hydrateIcons($("view"));
    renderPacketRows();
  }
  function refreshPackets(reset) {
    var path = "/api/packets";
    if (!reset) path += "?after=" + encodeURIComponent(String(packetSeq));
    return api(path).then(function (doc) {
      var incoming = doc.packets || [];
      if (reset) {
        PACKETS = incoming.slice();
      } else if (incoming.length) {
        PACKETS = PACKETS.concat(incoming);
        if (PACKETS.length > 120) PACKETS = PACKETS.slice(-120);
      }
      packetSeq = Number(doc.seq || packetSeq);
      if (appActive && ui.page === "packets") renderPacketRows();
    });
  }
  function stopPacketPoll() {
    if (packetPoll) { packetPoll.stop(); packetPoll = null; }
  }
  function startPacketPoll() {
    stopPacketPoll();
    if (!appActive || ui.page !== "packets" || ui.paused) return;
    packetPoll = McmpyUI.poll(function () {
      if (!appActive || ui.page !== "packets" || ui.paused) return;
      return refreshPackets(false);
    }, 2000, {
      immediate: false,
      pauseHidden: true,
      onError: function () {}
    });
  }
  function togglePacketPause() {
    ui.paused = !ui.paused;
    if (ui.paused) {
      stopPacketPoll();
      renderPackets();
    } else {
      refreshPackets(true).then(function () {
        if (appActive && ui.page === "packets" && !ui.paused) startPacketPoll();
        renderPackets();
      }).catch(function (err) {
        toast((err && err.message) || "Could not refresh packets", true);
      });
    }
  }
  function stopMainPoll() {
    if (mainPoll) { mainPoll.stop(); mainPoll = null; }
  }
  function startMainPoll() {
    stopMainPoll();
    mainPoll = McmpyUI.poll(function () {
      if (!appActive) return;
      return Promise.all([loadState(), loadFilters()]).then(function () {
        if (!appActive) return;
        if (ui.page === "filters" || ui.page === "repeater") {
          if (!isEditing()) renderCurrent(true);
          else updateChrome();
        } else {
          updateChrome();
          if (!isEditing() && errorSignature() !== lastErrorSignature) {
            lastErrorSignature = errorSignature();
            renderCurrent(true);
          }
        }
      });
    }, 5000, {
      immediate: false,
      pauseHidden: true,
      onError: function (err) {
        if (!(err && err.unauthorized)) {
          // Keep the current page; a later poll can recover.
        }
      }
    });
  }

  // -- routing and events ------------------------------------------------------

  function parseHash() {
    return String(location.hash || "").replace(/^#\/?/, "").split("?")[0].split("/").filter(function (p) { return p !== ""; });
  }
  function applyRoute(force) {
    var parts = parseHash();
    var page = parts[0] || "repeater";
    if (page !== "repeater" && page !== "filters" && page !== "packets") page = "repeater";
    var changed = ui.page !== page;
    ui.page = page;
    if (location.hash !== "#/" + page) {
      try { history.replaceState(null, "", "#/" + page); } catch (e) { location.hash = "#/" + page; }
    }
    if (!S) return Promise.resolve();
    var tasks = [];
    if (page === "packets") {
      if (changed || force) tasks.push(refreshPackets(true).catch(function () {}));
      if (ui.paused) stopPacketPoll();
      else startPacketPoll();
    } else {
      stopPacketPoll();
    }
    renderCurrent(true);
    return tasks.length ? Promise.all(tasks) : Promise.resolve();
  }
  function handleAction(action, el) {
    if (!action) return;
    if (action === "send-advert") { sendAdvert(el.getAttribute("data-mode") || "flood"); return; }
    if (action === "add-rule") { openRuleDialog(null, null); return; }
    if (action === "edit-rule") {
      var editIndex = parseInt(el.getAttribute("data-index"), 10);
      if (F && F.document.rules[editIndex]) openRuleDialog(F.document.rules[editIndex], editIndex);
      return;
    }
    if (action === "rule-move") {
      moveRule(parseInt(el.getAttribute("data-index"), 10), el.getAttribute("data-dir"));
      return;
    }
    if (action === "duplicate-rule") { duplicateRule(parseInt(el.getAttribute("data-index"), 10)); return; }
    if (action === "delete-rule") { deleteRule(parseInt(el.getAttribute("data-index"), 10)); return; }
    if (action === "reset-filters") { resetFiltersConfirm(); return; }
    if (action === "reset-filter-stats") { resetFilterStats(); return; }
    if (action === "remove-channel") { removeChannelConfirm(el.getAttribute("data-name")); return; }
    if (action === "toggle-packets-pause") { togglePacketPause(); return; }
    toast("Unknown action: " + action, true);
  }
  function handleChange(event) {
    var target = event.target;
    if (!target || !target.matches) return;
    if (!F) return;
    if (target.matches('[data-action="toggle-rules-enabled"]')) {
      var doc = currentDocument();
      doc.rules_enabled = target.checked;
      applyDocument(doc, target.checked ? "Manual rules enabled" : "Manual rules disabled");
      return;
    }
    if (target.matches('[data-action="toggle-monitor"]')) {
      var monDoc = currentDocument();
      monDoc.monitor = target.checked;
      applyDocument(monDoc, target.checked ? "Monitor only enabled" : "Monitor only disabled");
      return;
    }
    if (target.matches("[data-rule-enabled]")) {
      var ruleDoc = currentDocument();
      var ruleId = target.getAttribute("data-rule-enabled");
      ruleDoc.rules.forEach(function (rule) {
        if (rule.id === ruleId) rule.enabled = target.checked;
      });
      applyDocument(ruleDoc);
      return;
    }
    if (target.matches('[data-action="toggle-advert-limiter"]')) {
      var advertDoc = currentDocument();
      var advert = advertDoc.services.advert_limiter || { enabled: false, hours: 0 };
      if (target.checked && !(Number(advert.hours) >= 1)) advert.hours = 24;
      advert.enabled = target.checked;
      advertDoc.services.advert_limiter = advert;
      applyDocument(advertDoc, target.checked ? "Advert limiter enabled" : "Advert limiter disabled");
      return;
    }
    if (target.id === "advertHours") {
      var hoursText = String(target.value).trim();
      var hours = Number(hoursText);
      if (!hoursText || !isFinite(hours) || Math.floor(hours) !== hours || hours < 0 || hours > 65535) {
        toast("Window must be a whole number from 0 to 65535.", true);
        reloadFilters();
        return;
      }
      var hoursDoc = currentDocument();
      var advertSvc = hoursDoc.services.advert_limiter || { enabled: false, hours: 0 };
      advertSvc.hours = hours;
      if (hours === 0) advertSvc.enabled = false;
      hoursDoc.services.advert_limiter = advertSvc;
      applyDocument(hoursDoc);
      return;
    }
    if (target.matches('[data-action="toggle-dead-pair"]')) {
      var deadDoc = currentDocument();
      deadDoc.services.dead_pair = { enabled: target.checked };
      applyDocument(deadDoc, target.checked ? "Dead-pair backoff enabled" : "Dead-pair backoff disabled");
    }
  }
  function bindGlobalEvents() {
    nav = McmpyUI.nav({
      mount: "#mcNav",
      brand: {
        app: "Repeater",
        subtitle: "Station, filters and packets",
        href: "#/repeater",
        ariaLabel: "mcmpy Repeater home"
      },
      label: "Primary navigation",
      items: [
        { id: "repeater", label: "Repeater", href: "#/repeater", icon: iconSvg("radio") },
        { id: "filters", label: "Filters", href: "#/filters", icon: iconSvg("shield") },
        { id: "packets", label: "Packets", href: "#/packets", icon: iconSvg("activity") }
      ]
    });
    topbar = McmpyUI.topbar({
      mount: "#mcTopbar",
      appName: "Repeater",
      onSignOut: function () { if (auth) auth.signOut(); }
    });
    document.addEventListener("click", function (event) {
      var target = event.target;
      if (!target || !target.closest) return;
      var actionBtn = target.closest("[data-action]");
      if (actionBtn) {
        if (/INPUT|SELECT|TEXTAREA/.test(actionBtn.tagName)) return;
        event.preventDefault();
        handleAction(actionBtn.getAttribute("data-action"), actionBtn);
      }
    });
    document.addEventListener("change", handleChange);
    document.addEventListener("input", function (event) {
      var target = event.target;
      if (target && target.id === "packetSearch") {
        ui.search = target.value;
        renderPacketRows();
      }
    });
    document.addEventListener("submit", function (event) {
      var form = event.target;
      if (!form || !form.matches) return;
      if (form.matches('form[data-form="add-channel"]')) {
        event.preventDefault();
        saveChannelForm(form);
        return;
      }
      if (form.matches('form[data-form="repeater-name"]')) {
        event.preventDefault();
        saveRepeaterName(form);
        return;
      }
      if (form.matches('form[data-form="repeater-password"]')) {
        event.preventDefault();
        saveRepeaterPassword(form);
      }
    });
    window.addEventListener("hashchange", function () { applyRoute(false); });
  }

  function onLeave() {
    appActive = false;
    stopMainPoll();
    stopPacketPoll();
    S = null;
    F = null;
    PACKETS = [];
    packetSeq = 0;
    ui.search = "";
    ui.paused = false;
    $("view").innerHTML = "";
  }

  function boot() {
    McmpyUI.enhance();
    bindGlobalEvents();
    auth = McmpyUI.authFlow({
      app: "#app",
      boot: { text: "Connecting to station" },
      errorText: "Could not reach the station",
      login: {
        brand: { app: "Repeater" },
        eyebrow: "Protected station",
        title: "Sign in to continue",
        description: "Enter the shared web password configured in manager mode.",
        note: { label: "REPEATER", text: "Station basics, relay rules and the packet outcome log." }
      },
      onEnter: async function () {
        appActive = true;
        await loadState();
        try { await loadFilters(); } catch (err) { toast((err && err.message) || "Could not load filters", true); }
        hydrateIcons(document);
        await applyRoute(true);
        startMainPoll();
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
