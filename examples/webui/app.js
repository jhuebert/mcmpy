(function () {
  "use strict";

  var PRESETS = [
    { name: "MeshCore default (EU narrow)", freq_mhz: 869.618, bw_hz: 62500, sf: 8, cr: 5, tx_power: 22 },
    { name: "USA / Canada", freq_mhz: 910.525, bw_hz: 62500, sf: 7, cr: 5, tx_power: 22 },
    { name: "Australia", freq_mhz: 915.8, bw_hz: 250000, sf: 10, cr: 5, tx_power: 22 },
    { name: "Australia (narrow)", freq_mhz: 916.575, bw_hz: 62500, sf: 7, cr: 8, tx_power: 22 },
    { name: "Australia (mid)", freq_mhz: 915.075, bw_hz: 125000, sf: 9, cr: 5, tx_power: 22 },
    { name: "New Zealand", freq_mhz: 917.375, bw_hz: 250000, sf: 11, cr: 5, tx_power: 22 },
    { name: "New Zealand (narrow)", freq_mhz: 917.375, bw_hz: 62500, sf: 7, cr: 5, tx_power: 22 },
    { name: "EU 433 MHz long range", freq_mhz: 433.65, bw_hz: 250000, sf: 11, cr: 5, tx_power: 22 },
    { name: "Vietnam (narrow)", freq_mhz: 920.25, bw_hz: 62500, sf: 8, cr: 5, tx_power: 22 }
  ];

  var S = null;
  var MESSAGES = [];
  var PACKETS = [];
  var ADVERTS = [];
  var TRACES = [];
  var PATH_DISC = [];
  var needReboot = false;
  var pollTimer = null;
  var sse = null;
  var sseRetry = null;
  var lastEventSeq = 0;
  var stateTimer = null;
  var storageId = "";
  var activeConvKey = "";
  var activePane = "overview";
  var encoder = window.TextEncoder ? new TextEncoder() : null;

  var local = {
    messages: [],
    packets: [],
    seen: {},
    drafts: {},
    favorites: [],
    muted: [],
    lastConvKey: "",
    lastNodeByPane: {},
    theme: "dark",
    wizardDismissed: false
  };

  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function toast(msg, err) {
    var t = $("toast");
    t.textContent = msg;
    t.className = "show" + (err ? " err" : "");
    clearTimeout(t._h);
    t._h = setTimeout(function () { t.className = ""; }, 3800);
  }
  function api(path, body, method) {
    var verb = method || "POST";
    var opts = { method: verb, headers: { "Content-Type": "application/json" } };
    if (verb !== "GET" && verb !== "HEAD" && body !== undefined && body !== null) {
      opts.body = JSON.stringify(body);
    }
    return fetch(path, opts).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok) throw new Error(d.error || ("HTTP " + r.status));
        return d;
      });
    });
  }
  function num(id, fallback) { var v = parseFloat($(id).value); return isNaN(v) ? fallback : v; }
  function int(id, fallback) { var v = parseInt($(id).value, 10); return isNaN(v) ? fallback : v; }
  function byteLen(s) { return encoder ? encoder.encode(String(s || "")).length : String(s || "").length; }
  function fmtUp(s) {
    s = Number(s || 0);
    var d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
    return d ? (d + "d " + h + "h") : (h + "h " + m + "m");
  }
  function fmtClock(epoch) {
    if (!epoch) return "";
    try { return new Date(Number(epoch) * 1000).toUTCString().slice(17, 25); } catch (e) { return String(epoch); }
  }
  function fmtAgo(epoch) {
    if (!epoch) return "never";
    var s = Math.max(0, Math.floor(Date.now() / 1000 - Number(epoch)));
    if (s < 60) return s + "s ago";
    if (s < 3600) return Math.floor(s / 60) + "m ago";
    if (s < 86400) return Math.floor(s / 3600) + "h ago";
    return Math.floor(s / 86400) + "d ago";
  }
  function shortKey(pub, n) {
    pub = String(pub || "");
    return pub ? pub.slice(0, n || 12) + "..." : "pending";
  }
  function ipOf(w) {
    if (!w) return "...";
    if (w.sta && w.sta.ip) return w.sta.ip;
    if (w.ap && w.ap.ip) return w.ap.ip;
    return w.mode || "off";
  }
  function isTyping() {
    var ae = document.activeElement;
    return ae && /INPUT|SELECT|TEXTAREA/.test(ae.tagName) && ae.id !== "pktSearch" && ae.id !== "convSearch" && ae.id !== "convListSearch" && ae.id !== "contactSearch";
  }
  function copyText(text, label) {
    function done() { toast((label || "Copied") + " to clipboard"); }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done, function () { toast(text, true); });
    } else {
      toast(text);
    }
  }
  function maybeReboot(resp) {
    if (resp && resp.reboot_required) {
      needReboot = true;
      $("rebootBar").classList.remove("hidden");
    }
  }

  // Browser-local history (device flash is never used for messages/packets).
  function storageKey() { return "mcmpy-webui:v1:" + (storageId || location.host); }
  function saveLocalSoon() {
    clearTimeout(saveLocalSoon._h);
    saveLocalSoon._h = setTimeout(saveLocal, 250);
  }
  function saveLocal() {
    if (!storageId) return;
    try {
      local.messages = pruneMessages(local.messages);
      local.packets = prunePackets(local.packets);
      window.localStorage.setItem(storageKey(), JSON.stringify(local));
    } catch (e) { /* quota or private mode: keep running from RAM */ }
  }
  function loadLocal() {
    try {
      var raw = window.localStorage.getItem(storageKey());
      if (!raw) return;
      var doc = JSON.parse(raw);
      if (doc && typeof doc === "object") {
        local.messages = Array.isArray(doc.messages) ? doc.messages : [];
        local.packets = Array.isArray(doc.packets) ? doc.packets : [];
        local.seen = doc.seen || {};
        local.drafts = doc.drafts || {};
        local.favorites = doc.favorites || [];
        local.muted = doc.muted || [];
        local.lastConvKey = doc.lastConvKey || "";
        local.lastNodeByPane = doc.lastNodeByPane || {};
        local.theme = doc.theme || "dark";
        local.wizardDismissed = !!doc.wizardDismissed;
      }
    } catch (e) { /* ignore corrupt local state */ }
    MESSAGES = mergeByKey(local.messages, MESSAGES, messageKey);
    PACKETS = mergeByKey(local.packets, PACKETS, packetKey);
  }
  function pruneMessages(list) {
    var byConv = {};
    list.slice().sort(compareMessages).forEach(function (m) {
      var k = convKeyFor(m);
      byConv[k] = byConv[k] || [];
      byConv[k].push(m);
    });
    var out = [];
    Object.keys(byConv).forEach(function (k) {
      out = out.concat(byConv[k].slice(-200));
    });
    return out.sort(compareMessages).slice(-800);
  }
  function prunePackets(list) { return list.slice(-128); }
  function mergeByKey(oldList, newList, keyFn) {
    var map = {};
    (oldList || []).forEach(function (x) { map[keyFn(x)] = x; });
    (newList || []).forEach(function (x) { map[keyFn(x)] = x; });
    return Object.keys(map).map(function (k) { return map[k]; });
  }
  function messageKey(m) {
    if (!m) return "";
    if (m.key) return m.key;
    return [m.node_id, m.direction, m.kind, m.channel_name, m.pubkey, m.sender, m.timestamp, String(m.text || "").slice(0, 160)].join("|");
  }
  function packetKey(p) {
    if (!p) return "";
    if (p.key) return p.key;
    return [p.direction, p.packet_hash, p.timestamp_ms, p.path_hex, p.payload_hex].join("|");
  }
  function compareMessages(a, b) {
    var ta = Number(a.timestamp_ms || 0) || Number(a.timestamp || 0) * 1000;
    var tb = Number(b.timestamp_ms || 0) || Number(b.timestamp || 0) * 1000;
    if (ta !== tb) return ta - tb;
    return Number(a.seq || 0) - Number(b.seq || 0);
  }
  function comparePackets(a, b) { return Number(a.seq || 0) - Number(b.seq || 0); }
  function mergeMessages(list) {
    MESSAGES = pruneMessages(mergeByKey(MESSAGES, list || [], messageKey).sort(compareMessages));
  }
  function mergePackets(list) {
    PACKETS = mergeByKey(PACKETS, list || [], packetKey).sort(comparePackets).slice(-160);
  }

  function nodeById(id) {
    if (!S) return null;
    var nodes = S.nodes || [];
    for (var i = 0; i < nodes.length; i++) if (nodes[i].id === id) return nodes[i];
    return null;
  }
  function nodeName(id) {
    var n = nodeById(id);
    return n ? (n.name || n.id) : id;
  }
  function fillNodeSelect(id, preferred) {
    var sel = $(id);
    if (!sel || !S) return;
    var current = preferred || sel.value || (local.lastNodeByPane[id] || "");
    var nodes = S.nodes || [];
    sel.innerHTML = "";
    nodes.forEach(function (n) {
      var o = document.createElement("option");
      o.value = n.id;
      o.textContent = n.name + " (" + n.kind + (n.live ? "" : ", pending reboot") + ")";
      sel.appendChild(o);
    });
    if (current && nodeById(current)) sel.value = current;
    else if (!sel.value && nodes.length) {
      var comp = nodes.filter(function (n) { return n.kind === "companion"; })[0];
      sel.value = (comp && comp.live ? comp.id : nodes[0].id);
    }
    local.lastNodeByPane[id] = sel.value;
  }
  function allNodeSelects() {
    ["meshNodeSel", "convNodeSel", "diagNodeSel", "termNodeSel"].forEach(function (id) { fillNodeSelect(id); });
  }

  function renderOverview() {
    if (!S) return;
    var r = S.repeater || {};
    var rad = S.radio || {};
    $("pillIp").innerHTML = "WiFi <b>" + esc(ipOf(S.wifi)) + "</b> (" + esc(S.wifi.mode || "off") + ")";
    $("pillBatt").innerHTML = "Battery <b>" + (S.device.battery_mv == null ? "n/a" : S.device.battery_mv + " mV") + "</b>";
    $("pillUp").innerHTML = "Uptime <b>" + esc(fmtUp(S.device.uptime_s)) + "</b>";
    $("pillAuth").innerHTML = "Auth <b>" + (S.device.webui_auth ? "on" : "open") + "</b>";
    $("authWarnCard").classList.toggle("hidden", !!S.device.webui_auth);

    $("ovRptName").textContent = r.enabled ? (r.name || "repeater") : "Disabled";
    $("ovRptKey").textContent = r.pubkey ? shortKey(r.pubkey, 16) : "";
    var rs = r.stats || {};
    $("ovRptStats").textContent = r.enabled ? ("RX " + (rs.rx_total || 0) + " forwarded " + (rs.rx_forwarded || 0) + " TX " + (rs.tx_total || 0)) : "Enable in the Repeater tab, then reboot";
    $("ovRadio").textContent = Number(rad.freq_mhz || 0).toFixed(3) + " MHz SF" + rad.sf;
    $("ovRadio2").textContent = "BW " + rad.bw_hz + " Hz CR 4/" + rad.cr + " TX " + rad.tx_power + " dBm preamble " + rad.preamble + (rad.preamble_auto ? " (auto)" : "");
    $("ovRf").textContent = "Noise floor " + rad.noise_floor_dbm + " dBm, CAD busy " + rad.cad_busy_count;
    var bleName = "none selected";
    (S.companions || []).forEach(function (c) { if (c.ble) bleName = c.name; });
    $("ovComp").textContent = (S.companions || []).length + " companion" + (((S.companions || []).length === 1) ? "" : "s");
    $("ovBle").textContent = "BLE: " + bleName;
    var inbox = 0;
    (S.nodes || []).forEach(function (n) { inbox += Number(n.pending_inbox || 0); });
    $("ovInbox").textContent = inbox + " message" + (inbox === 1 ? "" : "s") + " queued for companion clients";

    var hist = S.history || [];
    var last = hist[hist.length - 1] || {};
    var prev = hist.length > 1 ? hist[hist.length - 2] : last;
    $("ovTraffic").textContent = (last.rx_total || 0) + " RX / " + (last.tx_total || 0) + " TX";
    $("ovTraffic2").textContent = "forwarded " + (last.rx_forwarded || 0) + (hist.length > 1 ? (" (+" + Math.max(0, (last.rx_total || 0) - (prev.rx_total || 0)) + " RX since last sample)") : "");
    var pts = hist.slice(-32).map(function (h, i, arr) {
      var x = arr.length <= 1 ? 0 : (i * 100) / (arr.length - 1);
      var max = 1;
      arr.forEach(function (y) { max = Math.max(max, y.rx_total || 0); });
      var yv = 22 - (((h.rx_total || 0) / max) * 18);
      return x.toFixed(1) + "," + yv.toFixed(1);
    }).join(" ");
    $("ovSpark").innerHTML = "<polyline points=\"" + esc(pts) + "\"></polyline>";

    var used = S.device.storage_used_kb, total = S.device.storage_total_kb;
    $("ovStore").textContent = total ? Math.round(100 * used / total) + "% used" : "n/a";
    $("ovStoreBar").style.width = (total ? Math.min(100, 100 * used / total) : 0) + "%";
    $("ovStore2").textContent = used + " / " + total + " KB";
    $("ovMsgs").textContent = (S.counts && S.counts.messages || 0) + " / " + (S.counts && S.counts.packets || 0);
    $("ovMsgs2").textContent = MESSAGES.length + " messages in browser, " + PACKETS.length + " packets";

    $("devKv").innerHTML =
      kv("Board", S.device.board || S.device.machine || "unknown") +
      kv("Machine", S.device.machine || "unknown") +
      kv("Version", "mcmpy " + S.device.version) +
      kv("Clock (UTC)", S.device.now_iso) +
      kv("Free heap", S.device.mem_free == null ? "n/a" : S.device.mem_free + " bytes") +
      kv("WiFi IP", ipOf(S.wifi) + ":" + S.device.webui_port) +
      kv("Configured SSID", S.wifi_configured_ssid || "(fallback AP)") +
      kv("Live updates", sse ? "SSE" : "polling");

    var checks = [
      ["Repeater enabled and named", !!(r.enabled && r.name && r.name !== "repeater")],
      ["Repeater position set", !!(r.latitude || r.longitude)],
      ["WiFi station configured", !!S.wifi_configured_ssid],
      ["WebUI password set", !!S.device.webui_auth]
    ];
    $("setupList").innerHTML = checks.map(function (c) {
      return "<li class=\"" + (c[1] ? "done" : "") + "\">" + esc(c[0]) + (c[1] ? " (done)" : "") + "</li>";
    }).join("");
    $("setupCard").classList.toggle("hidden", !S.device.needs_setup || local.wizardDismissed);

    if (!isTyping()) {
      $("r_name").value = r.name || "";
      $("r_lat").value = r.latitude;
      $("r_lon").value = r.longitude;
      $("r_owner").value = r.owner_info || "";
      $("r_guest").value = r.guest_password || "";
      $("r_ropw").value = r.read_only_password || "";
      $("r_locpol").value = String(r.advert_loc_policy);
      $("r_advint").value = r.advert_interval_s;
      $("r_floodint").value = r.flood_advert_interval_s;
      $("r_phm").value = String(r.path_hash_mode);
      $("r_repeat").checked = !!r.repeat;
      $("r_allowro").checked = !!r.allow_read_only;
      $("r_multi").checked = !!r.multi_acks;
      $("r_enabled").checked = !!r.enabled;
      $("rptInfo").textContent = r.enabled ?
        ("Config " + r.config_name + " | pubkey " + r.pubkey + " | channels " + ((r.channels || []).map(function (c) { return c.name; }).join(", ") || "none") + " | regions " + ((r.regions || []).map(function (x) { return x.name; }).join(", ") || "none") + " | contacts " + ((r.contacts || []).length) + " | neighbours " + ((r.neighbors || []).length)) :
        "Repeater disabled. Tick enabled and save, then reboot. Existing repeater config is kept.";

      $("rad_freq").value = rad.freq_mhz;
      $("rad_bw").value = rad.bw_hz;
      $("rad_sf").value = String(rad.sf);
      $("rad_cr").value = String(rad.cr);
      $("rad_tx").value = rad.tx_power;
      $("rad_pre").value = rad.preamble_auto ? 0 : rad.preamble;
      $("radPreHint").textContent = rad.preamble_auto ? ("Auto preamble now resolves to " + rad.preamble + " symbols.") : "";
      $("duty_rx").value = (rad.rx_duty && rad.rx_duty.rx_ms) || 0;
      $("duty_sleep").value = (rad.rx_duty && rad.rx_duty.sleep_ms) || 0;
      $("rfKv").innerHTML =
        kv("Board", S.device.board || "unknown") +
        kv("Initialized", rad.initialized ? "yes" : "no") +
        kv("Noise floor", rad.noise_floor_dbm + " dBm") +
        kv("CAD busy count", rad.cad_busy_count) +
        kv("Effective preamble", rad.preamble + (rad.preamble_auto ? " (auto)" : "")) +
        kv("RX duty cycle", ((rad.rx_duty || {}).rx_ms || 0) + " ms on / " + ((rad.rx_duty || {}).sleep_ms || 0) + " ms sleep");

      $("w_ssid").value = S.wifi_configured_ssid || "";
      $("wifiKv").innerHTML =
        kv("Mode", S.wifi.mode || "off") +
        kv("Station IP", (S.wifi.sta || {}).ip || "none") +
        kv("AP IP", (S.wifi.ap || {}).ip || "none") +
        kv("Configured SSID", S.wifi_configured_ssid || "(fallback AP)");
    }
  }
  function kv(k, v) { return "<dt>" + esc(k) + "</dt><dd>" + esc(v == null ? "" : v) + "</dd>"; }

  function renderCompanions() {
    if (!S) return;
    var tb = $("compBody");
    tb.innerHTML = "";
    (S.companions || []).forEach(function (c) {
      var tr = document.createElement("tr");
      var ep = c.port ? ("<span class=\"badge tcp\">TCP " + esc(c.port) + "</span>") : "<span class=\"badge\">headless</span>";
      if (c.pending) ep += " <span class=\"badge pend\">pending reboot</span>";
      var ble = c.ble ? "<span class=\"badge ble\">BLE " + esc(c.ble_name || "") + "</span>" : "-";
      var role = c.admin ? "admin" : "client";
      if (c.read_only) role += " read-only";
      tr.innerHTML =
        "<td><b>" + esc(c.name) + "</b><div class=\"hint\">" + esc(c.config_name) + " | adv " + esc(c.adv_type) + " | idle " + esc(c.idle_timeout_s) + "s</div></td>" +
        "<td class=\"mono\">" + esc(shortKey(c.pubkey, 12)) + "</td><td>" + ep + "</td><td>" + ble + "</td><td>" + esc(role) + "</td><td>" + esc(c.pending_inbox || 0) + "</td>" +
        "<td><div class=\"rowbtns\">" +
        "<button class=\"btn small\" data-adv-comp=\"" + esc(c.id) + "\">Advert</button>" +
        "<button class=\"btn small\" data-blepin=\"" + esc(c.id) + "\">BLE PIN</button>" +
        "<button class=\"btn small\" data-copycomp=\"" + esc(c.pubkey || "") + "\">Copy</button>" +
        "<button class=\"btn small danger\" data-del=\"" + esc(c.id) + "\">Remove</button></div></td>";
      tb.appendChild(tr);
    });
    var sel = $("bleSel");
    var cur = sel.value || S.ble_id || "";
    sel.innerHTML = "<option value=\"\">None (no BLE companion)</option>";
    (S.companions || []).forEach(function (c) {
      var o = document.createElement("option");
      o.value = c.id;
      o.textContent = c.name + " (" + c.id + ")";
      sel.appendChild(o);
    });
    sel.value = S.ble_id || "";
    if (document.activeElement !== sel && cur && !sel.value) sel.value = cur;
  }

  function convKeyFor(m) {
    if (!m) return "";
    var type = (m.kind === "channel" || m.kind === "channel_data") ? "channel" : "contact";
    var id = type === "channel" ? (m.channel_name || "") : (m.pubkey || m.contact_name || m.sender || "");
    return (m.node_id || "") + "|" + type + ":" + id;
  }
  function convKey(nodeId, type, id) { return nodeId + "|" + type + ":" + id; }
  function parseConvKey(key) {
    var parts = String(key || "").split("|");
    var rest = parts.slice(1).join("|");
    var idx = rest.indexOf(":");
    return { nodeId: parts[0] || "", type: idx >= 0 ? rest.slice(0, idx) : "", id: idx >= 0 ? rest.slice(idx + 1) : rest };
  }
  function conversationsForNode(nodeId) {
    var node = nodeById(nodeId);
    var map = {};
    function ensure(key, name) {
      if (!map[key]) map[key] = { key: key, nodeId: nodeId, name: name || key, last: null, unread: 0, preview: "" };
      return map[key];
    }
    if (node) {
      (node.channels || []).forEach(function (ch) { ensure(convKey(nodeId, "channel", ch.name), ch.name); });
      (node.contacts || []).forEach(function (c) { ensure(convKey(nodeId, "contact", c.pubkey), c.name || shortKey(c.pubkey)); });
    }
    MESSAGES.forEach(function (m) {
      if (m.node_id !== nodeId) return;
      var info = parseConvKey(convKeyFor(m));
      var conv = ensure(convKeyFor(m), info.type === "channel" ? info.id : (m.contact_name || m.sender || shortKey(info.id)));
      if (!conv.last || compareMessages(conv.last, m) <= 0) {
        conv.last = m;
        conv.preview = m.text || m.data_hex || "";
      }
      if (!local.seen[messageKey(m)] && m.direction === "in") conv.unread++;
    });
    Object.keys(map).forEach(function (k) {
      var conv = map[k];
      conv.favorite = local.favorites.indexOf(k) >= 0;
      conv.muted = local.muted.indexOf(k) >= 0;
      if (!conv.last) {
        var list = MESSAGES.filter(function (m) { return convKeyFor(m) === k; });
        if (list.length) { conv.last = list[list.length - 1]; conv.preview = conv.last.text || ""; }
      }
    });
    return Object.keys(map).map(function (k) { return map[k]; }).sort(function (a, b) {
      if (a.favorite !== b.favorite) return a.favorite ? -1 : 1;
      var ta = a.last ? ((a.last.timestamp_ms || 0) || (a.last.timestamp || 0) * 1000) : 0;
      var tb = b.last ? ((b.last.timestamp_ms || 0) || (b.last.timestamp || 0) * 1000) : 0;
      if (ta !== tb) return tb - ta;
      return a.name.localeCompare(b.name);
    });
  }
  function totalUnread() {
    var total = 0;
    (S ? (S.nodes || []) : []).forEach(function (n) {
      conversationsForNode(n.id).forEach(function (c) { if (!c.muted) total += c.unread; });
    });
    return total;
  }
  function updateBadge() {
    var total = totalUnread();
    var badge = $("convBadge");
    badge.textContent = total;
    badge.classList.toggle("hidden", !total);
    document.title = total ? ("(" + total + ") mcmpy WebUI") : "mcmpy WebUI: MeshCore repeater setup";
  }
  function linkify(escaped) {
    return escaped.replace(/(https?:\/\/[^\s<]+)/g, "<a href=\"$1\" target=\"_blank\" rel=\"noreferrer noopener\">$1</a>");
  }
  function renderConversations() {
    if (!S) return;
    var nodeId = $("convNodeSel").value;
    var listSearch = String($("convListSearch").value || "").toLowerCase();
    var convs = conversationsForNode(nodeId).filter(function (c) {
      return !listSearch || (c.name + " " + c.preview).toLowerCase().indexOf(listSearch) >= 0;
    });
    var box = $("convList");
    box.innerHTML = "";
    if (!convs.length) box.innerHTML = "<div class=\"hint\">No channels or contacts yet.</div>";
    convs.forEach(function (c) {
      var b = document.createElement("button");
      b.type = "button";
      b.className = "conv-item" + (c.key === activeConvKey ? " active" : "");
      b.setAttribute("data-conv", c.key);
      b.innerHTML =
        (c.unread ? "<span class=\"unread\">" + esc(c.unread) + "</span>" : "") +
        "<span class=\"conv-name\">" + esc(c.favorite ? "★ " : "") + esc(c.muted ? "muted: " : "") + esc(c.name) + "</span>" +
        "<span class=\"conv-preview\">" + esc(c.preview || (c.last ? shortKey(c.last.pubkey || c.last.sender) : "")) + "</span>";
      box.appendChild(b);
    });
    if (!activeConvKey || parseConvKey(activeConvKey).nodeId !== nodeId) {
      var wanted = local.lastConvKey && parseConvKey(local.lastConvKey).nodeId === nodeId ? local.lastConvKey : "";
      var first = convs.filter(function (c) { return c.key === wanted; })[0] || convs[0];
      activeConvKey = first ? first.key : "";
    }
    renderMessages();
    updateBadge();
  }
  function renderMessages() {
    var list = $("msgList");
    if (!activeConvKey) {
      $("convTitle").textContent = "No conversation selected";
      $("convMeta").textContent = "";
      list.innerHTML = "<div class=\"hint\">Pick a channel or contact.</div>";
      return;
    }
    var info = parseConvKey(activeConvKey);
    var convs = conversationsForNode(info.nodeId);
    var conv = null;
    convs.forEach(function (c) { if (c.key === activeConvKey) conv = c; });
    $("convTitle").textContent = conv ? conv.name : info.id;
    $("convMeta").textContent = nodeName(info.nodeId) + " | " + info.type + (conv && conv.last ? " | last " + fmtClock(conv.last.timestamp || conv.last.timestamp_ms / 1000) : "");
    var search = String($("convSearch").value || "").toLowerCase();
    var msgs = MESSAGES.filter(function (m) {
      return convKeyFor(m) === activeConvKey && (!search || (m.text + " " + m.sender).toLowerCase().indexOf(search) >= 0);
    }).sort(compareMessages);
    if (!msgs.length) {
      list.innerHTML = "<div class=\"hint\">No messages loaded for this conversation yet. History received while the WebUI is open is mirrored in this browser.</div>";
      updateComposer();
      return;
    }
    var firstUnreadIdx = -1;
    for (var i = 0; i < msgs.length; i++) {
      if (msgs[i].direction === "in" && !local.seen[messageKey(msgs[i])]) { firstUnreadIdx = i; break; }
    }
    var html = "";
    msgs.forEach(function (m, idx) {
      if (idx === firstUnreadIdx) html += "<div class=\"unread-divider\">Unread</div>";
      var sender = m.direction === "out" ? (m.sender || nodeName(m.node_id)) : (m.sender || m.contact_name || shortKey(m.pubkey));
      var body = m.kind === "channel_data" ? ("[data " + (m.data_type || "") + "] " + (m.data_hex || "")) : (m.text || "");
      var meta = [];
      meta.push(fmtClock(m.timestamp || (m.timestamp_ms || 0) / 1000));
      meta.push(m.is_flood ? "flood" : "direct");
      meta.push((m.hops || 0) + " hops");
      if (m.path) meta.push("path " + m.path);
      if (m.snr || m.rssi) meta.push("SNR " + Number(m.snr || 0).toFixed(1) + " RSSI " + (m.rssi || 0));
      if (m.direction === "out") meta.push(m.status + (m.ack ? " ack " + m.ack : "") + (m.trip_ms ? " " + m.trip_ms + "ms" : ""));
      else if (m.attempt) meta.push("attempt " + m.attempt);
      html += "<div class=\"msg " + (m.direction === "out" ? "out" : "") + "\">" +
        "<div class=\"msg-head\"><button type=\"button\" data-mention=\"" + esc(sender) + "\">" + esc(sender) + "</button> " +
        (m.channel_name ? "<span class=\"badge\">" + esc(m.channel_name) + "</span>" : "") +
        (m.direction === "out" ? "<span class=\"badge out\">sent</span>" : "") + "</div>" +
        "<div class=\"msg-body\">" + linkify(esc(body)) + "</div>" +
        "<div class=\"msg-meta\">" + esc(meta.join(" | ")) + "</div></div>";
    });
    list.innerHTML = html;
    msgs.forEach(function (m) {
      if (m.direction === "in") local.seen[messageKey(m)] = Date.now();
    });
    Object.keys(local.seen).forEach(function (k, idx, arr) { if (arr.length > 1200 && idx < arr.length - 1200) delete local.seen[k]; });
    local.lastConvKey = activeConvKey;
    saveLocalSoon();
    list.scrollTop = list.scrollHeight;
    updateComposer();
    updateBadge();
  }
  function updateComposer() {
    if (!activeConvKey) { $("byteCount").textContent = "select a conversation"; return; }
    var info = parseConvKey(activeConvKey);
    var text = $("msgText").value || "";
    var node = nodeById(info.nodeId);
    var senderName = node ? node.name : "";
    var len = byteLen(text);
    var hard = 156;
    if (info.type === "channel") hard = Math.max(1, 156 - byteLen(senderName || "node") - 2);
    var cls = len >= hard ? "err" : "";
    $("byteCount").textContent = len + " / " + hard + " bytes" + (len >= 140 ? " multi-hop may not deliver" : "");
    $("byteCount").style.color = cls ? "var(--red)" : "";
  }
  function notifyMessage(m) {
    updateBadge();
    if (!("Notification" in window) || Notification.permission !== "granted") return;
    if (document.visibilityState === "visible" && activePane === "conversations" && convKeyFor(m) === activeConvKey) return;
    try {
      new Notification("mcmpy: " + (m.sender || m.contact_name || "message"), { body: String(m.text || "").slice(0, 160) });
    } catch (e) { /* ignore */ }
  }

  function renderMesh() {
    if (!S) return;
    var nodeId = $("meshNodeSel").value;
    var node = nodeById(nodeId);
    if (!node) return;
    $("meshNodeInfo").textContent = node.name + " | " + node.kind + " | " + node.pubkey.slice(0, 16) + "... | inbox " + (node.pending_inbox || 0) + " | contacts " + (node.contacts || []).length;
    var cb = $("chanBody");
    cb.innerHTML = "";
    (node.channels || []).forEach(function (ch) {
      var tr = document.createElement("tr");
      tr.innerHTML = "<td><b>" + esc(ch.name) + "</b></td><td class=\"mono\">0x" + esc(("0" + Number(ch.hash || 0).toString(16)).slice(-2)) + "</td><td><button class=\"btn small\" data-chat-channel=\"" + esc(ch.name) + "\">Chat</button> <button class=\"btn small danger\" data-remove-channel=\"" + esc(ch.name) + "\">Remove</button></td>";
      cb.appendChild(tr);
    });
    if (!(node.channels || []).length) cb.innerHTML = "<tr><td colspan=\"3\" class=\"hint\">No channels.</td></tr>";
    var rb = $("regionBody");
    rb.innerHTML = "";
    (node.regions || []).forEach(function (r) {
      var tr = document.createElement("tr");
      tr.innerHTML = "<td><b>" + esc(r.name) + "</b></td><td><button class=\"btn small danger\" data-remove-region=\"" + esc(r.name) + "\">Remove</button></td>";
      rb.appendChild(tr);
    });
    if (!(node.regions || []).length) rb.innerHTML = "<tr><td colspan=\"2\" class=\"hint\">No regions.</td></tr>";

    var q = String($("contactSearch").value || "").toLowerCase();
    var ctb = $("contactBody");
    ctb.innerHTML = "";
    (node.contacts || []).filter(function (c) { return !q || (c.name + " " + c.pubkey).toLowerCase().indexOf(q) >= 0; }).forEach(function (c) {
      var tr = document.createElement("tr");
      var route = c.out_path_len === 255 ? "flood (unknown)" : ((c.out_hops || 0) + " hops, " + (c.path_hash_size || 1) + "-byte" + (c.out_path ? ": " + c.out_path : ""));
      tr.innerHTML =
        "<td><b>" + esc(c.name || shortKey(c.pubkey)) + "</b><div class=\"hint\">" + esc(fmtAgo(c.last_seen || c.last_advert)) + "</div></td>" +
        "<td class=\"mono\">" + esc(shortKey(c.pubkey, 16)) + "</td><td>" + esc(c.type) + "</td><td>" + esc(route) + "</td><td>" + esc(fmtClock(c.last_seen || c.last_advert)) + "</td>" +
        "<td><div class=\"rowbtns\"><button class=\"btn small\" data-chat-contact=\"" + esc(c.pubkey) + "\">Chat</button><button class=\"btn small\" data-copy=\"" + esc(c.pubkey) + "\">Copy</button><button class=\"btn small\" data-remove-contact=\"" + esc(c.pubkey) + "\">Remove</button></div></td>";
      ctb.appendChild(tr);
    });
    if (!(node.contacts || []).length) ctb.innerHTML = "<tr><td colspan=\"6\" class=\"hint\">No contacts yet. Adverts auto-add contacts when the node policy allows it.</td></tr>";

    var nb = $("neighborBody");
    nb.innerHTML = "";
    (node.neighbors || []).forEach(function (n) {
      var tr = document.createElement("tr");
      tr.innerHTML = "<td><b>" + esc(n.name || shortKey(n.pubkey)) + "</b></td><td class=\"mono\">" + esc(shortKey(n.pubkey, 12)) + "</td><td>" + esc(Number(n.snr || 0).toFixed(1)) + "</td><td>" + esc(fmtAgo(n.heard_timestamp)) + "</td><td><button class=\"btn small danger\" data-remove-neighbor=\"" + esc(n.pubkey) + "\">Forget</button></td>";
      nb.appendChild(tr);
    });
    if (!(node.neighbors || []).length) nb.innerHTML = "<tr><td colspan=\"5\" class=\"hint\">No neighbours heard yet.</td></tr>";

    $("aclCard").classList.toggle("hidden", node.kind !== "repeater");
    var ab = $("aclBody");
    ab.innerHTML = "";
    (node.acl_clients || []).forEach(function (c) {
      var tr = document.createElement("tr");
      tr.innerHTML = "<td><b>" + esc(c.name || shortKey(c.pubkey)) + "</b></td><td class=\"mono\">" + esc(shortKey(c.pubkey, 12)) + "</td><td>" + esc(c.permissions) + (c.shared_login ? " shared" : "") + "</td><td>" + esc(fmtAgo(c.last_activity)) + "</td><td><button class=\"btn small danger\" data-remove-acl=\"" + esc(c.pubkey) + "\">Remove</button></td>";
      ab.appendChild(tr);
    });
    if (node.kind === "repeater" && !(node.acl_clients || []).length) ab.innerHTML = "<tr><td colspan=\"5\" class=\"hint\">No persisted ACL clients.</td></tr>";
  }

  function packetStats() {
    var types = {}, routes = {}, snrs = [], rssis = 0, newest = 0;
    PACKETS.forEach(function (p) {
      types[p.payload_type_name || p.payload_type] = (types[p.payload_type_name || p.payload_type] || 0) + 1;
      routes[p.route_name || p.route] = (routes[p.route_name || p.route] || 0) + 1;
      if (p.snr != null) snrs.push(Number(p.snr));
      if (p.rssi) rssis = Math.max(rssis, Number(p.rssi));
      newest = Math.max(newest, Number(p.seq || 0));
    });
    function top(obj) {
      return Object.keys(obj).map(function (k) { return [k, obj[k]]; }).sort(function (a, b) { return b[1] - a[1]; });
    }
    return { types: top(types), routes: top(routes), snrs: snrs, rssis: rssis, newest: newest };
  }
  function renderMonitor() {
    var stats = packetStats();
    $("monPackets").textContent = PACKETS.length;
    $("monPackets2").textContent = "device ring " + ((S && S.counts && S.counts.packets) || PACKETS.length) + ", browser mirror on";
    $("monTypes").textContent = stats.types.slice(0, 3).map(function (x) { return x[0] + " " + x[1]; }).join(" | ") || "-";
    $("monTypes2").textContent = stats.types.length + " types observed";
    $("monRoutes").textContent = stats.routes.map(function (x) { return x[0] + " " + x[1]; }).join(" | ") || "-";
    $("monRoutes2").textContent = "hops and path in table";
    var avg = stats.snrs.length ? (stats.snrs.reduce(function (a, b) { return a + b; }, 0) / stats.snrs.length) : 0;
    $("monSignal").textContent = stats.snrs.length ? (avg.toFixed(1) + " dB avg SNR") : "-";
    $("monSignal2").textContent = "best RSSI " + (stats.rssis || "n/a");

    var typeSel = $("pktTypeSel");
    var curType = typeSel.value;
    var seen = {};
    PACKETS.forEach(function (p) { seen[p.payload_type_name || p.payload_type] = 1; });
    typeSel.innerHTML = "<option value=\"\">All types</option>" + Object.keys(seen).sort().map(function (t) { return "<option" + (t === curType ? " selected" : "") + ">" + esc(t) + "</option>"; }).join("");

    var q = String($("pktSearch").value || "").toLowerCase();
    var route = $("pktRouteSel").value;
    var type = curType;
    var rows = PACKETS.filter(function (p) {
      var hay = [p.payload_type_name, p.route_name, p.packet_hash, p.path, p.payload_hex].join(" ").toLowerCase();
      return (!q || hay.indexOf(q) >= 0) && (!route || p.route_name === route) && (!type || (p.payload_type_name || p.payload_type) === type);
    }).slice(-64).reverse();
    var tb = $("pktBody");
    tb.innerHTML = "";
    rows.forEach(function (p) {
      var tr = document.createElement("tr");
      tr.className = "clickable";
      tr.setAttribute("data-packet-seq", p.seq);
      tr.innerHTML =
        "<td><span class=\"badge " + (p.direction === "tx" ? "tcp" : "") + "\">" + esc(p.direction || "rx") + "</span></td>" +
        "<td>" + esc(p.payload_type_name || p.payload_type) + "</td><td>" + esc(p.route_name || p.route) + "</td><td>" + esc(p.hops || 0) + "</td>" +
        "<td>" + esc(Number(p.snr || 0).toFixed(1)) + " / " + esc(p.rssi || 0) + "</td>" +
        "<td class=\"mono\">" + esc(p.path || "-") + "</td><td class=\"mono\">" + esc(p.packet_hash || "") + "</td>";
      tb.appendChild(tr);
    });
    if (!rows.length) tb.innerHTML = "<tr><td colspan=\"7\" class=\"hint\">No packets match.</td></tr>";

    $("advertList").innerHTML = ADVERTS.length ? ADVERTS.slice(-8).reverse().map(function (a) {
      return "<div class=\"mini-item\"><b>" + esc(a.name || shortKey(a.pubkey)) + "</b> type " + esc(a.adv_type) + " | SNR " + esc(Number(a.snr || 0).toFixed(1)) + " | " + esc(a.verified ? "verified" : "unverified") + "<div class=\"mono\">" + esc(shortKey(a.pubkey, 16)) + "</div></div>";
    }).join("") : "<div class=\"hint\">No adverts captured yet.</div>";

    var errs = [];
    if (S) {
      (S.device_errors || []).forEach(function (e) { errs.push("device: " + e.where + " " + e.error); });
      (S.nodes || []).forEach(function (n) { (n.errors || []).forEach(function (e) { errs.push(n.id + ": " + e.where + " " + e.error); }); });
    }
    $("errorList").innerHTML = errs.length ? errs.slice(-10).reverse().map(function (e) { return "<div class=\"mini-item mono\">" + esc(e) + "</div>"; }).join("") : "<div class=\"hint\">No errors recorded.</div>";
  }
  function showPacketDetail(seq) {
    var p = null;
    PACKETS.forEach(function (x) { if (Number(x.seq) === Number(seq)) p = x; });
    if (!p) return;
    $("pktDetail").innerHTML =
      "<b>" + esc(p.direction) + " " + esc(p.payload_type_name || p.payload_type) + "</b> " + esc(p.route_name) + " | hops " + esc(p.hops) + " | SNR " + esc(p.snr) + " RSSI " + esc(p.rssi) +
      "<br>path: <span class=\"mono\">" + esc(p.path || "-") + "</span> hash: <span class=\"mono\">" + esc(p.packet_hash || "") + "</span>" +
      "<br>payload: <span class=\"mono\">" + esc(p.payload_hex || "") + "</span>" +
      "<br>raw: <span class=\"mono\">" + esc(p.raw_hex || "") + "</span>";
  }

  function renderDiagnostics() {
    if (!S) return;
    var nodeId = $("diagNodeSel").value;
    var node = nodeById(nodeId);
    var pdSel = $("pdContactSel");
    var pdCur = pdSel.value;
    pdSel.innerHTML = "";
    if (node) (node.contacts || []).forEach(function (c) {
      var o = document.createElement("option");
      o.value = c.pubkey;
      o.textContent = (c.name || shortKey(c.pubkey)) + " (" + shortKey(c.pubkey, 8) + ")";
      pdSel.appendChild(o);
    });
    if (pdCur) pdSel.value = pdCur;
    var pds = (S.path_discoveries || []).concat(PATH_DISC);
    $("pdResults").innerHTML = pds.length ? pds.slice(-6).reverse().map(function (r) {
      return "<div class=\"mini-item\"><b>" + esc(nodeName(r.node_id || nodeId)) + " to " + esc(shortKey(r.peer, 12)) + "</b><br>return path: <span class=\"mono\">" + esc(r.in_path || "-") + "</span><br>learned forward: <span class=\"mono\">" + esc(r.out_path || "-") + "</span></div>";
    }).join("") : "<div class=\"hint\">No results yet.</div>";
    var traces = (S.traces || []).concat(TRACES);
    $("traceResults").innerHTML = traces.length ? traces.slice(-6).reverse().map(function (t) {
      return "<div class=\"mini-item\"><b>trace " + esc(t.tag) + "</b> via " + esc(nodeName(t.node_id || nodeId)) + "<br>hashes: <span class=\"mono\">" + esc(t.path_hashes_hex || "") + "</span><br>SNRs: " + esc((t.path_snrs || []).map(function (x) { return Number(x).toFixed(1); }).join(", ")) + " final " + esc(t.final_snr || 0) + "</div>";
    }).join("") : "<div class=\"hint\">No traces yet.</div>";
    drawTopology(nodeId);
  }
  function drawTopology(nodeId) {
    var svg = $("topologySvg");
    var node = nodeById(nodeId);
    if (!node) { svg.innerHTML = ""; return; }
    var W = 900, H = 420, cx = 450, cy = 210;
    var items = [];
    var byPub = {};
    var located = [];
    (node.contacts || []).forEach(function (c) {
      var item = { pubkey: c.pubkey, name: c.name || shortKey(c.pubkey, 8), contact: c, x: 0, y: 0 };
      items.push(item);
      byPub[c.pubkey] = item;
      if ((c.latitude || c.longitude)) located.push(item);
    });
    (node.neighbors || []).forEach(function (n) {
      if (!byPub[n.pubkey]) {
        var item = { pubkey: n.pubkey, name: n.name || shortKey(n.pubkey, 8), contact: null, x: 0, y: 0 };
        items.push(item);
        byPub[n.pubkey] = item;
      }
    });
    if (located.length) {
      var lats = located.map(function (x) { return x.contact.latitude; });
      var lons = located.map(function (x) { return x.contact.longitude; });
      var minLat = Math.min.apply(null, lats), maxLat = Math.max.apply(null, lats);
      var minLon = Math.min.apply(null, lons), maxLon = Math.max.apply(null, lons);
      located.forEach(function (item) {
        item.x = maxLon === minLon ? cx : 70 + ((item.contact.longitude - minLon) / (maxLon - minLon)) * (W - 140);
        item.y = maxLat === minLat ? cy : 50 + ((maxLat - item.contact.latitude) / (maxLat - minLat)) * (H - 100);
      });
    }
    var ring = items.filter(function (x) { return !x.x && !x.y; });
    ring.forEach(function (item, i) {
      var a = (i / Math.max(1, ring.length)) * Math.PI * 2;
      item.x = cx + Math.cos(a) * 230;
      item.y = cy + Math.sin(a) * 130;
    });
    function resolveToken(token, hashSize) {
      token = String(token || "").toLowerCase();
      var matches = items.filter(function (x) { return x.pubkey.toLowerCase().indexOf(token) === 0; });
      return matches.length === 1 ? matches[0] : null;
    }
    var edges = [];
    (node.neighbors || []).forEach(function (n) {
      var item = byPub[n.pubkey];
      if (item) edges.push("<line class=\"edge neighbor\" x1=\"" + cx + "\" y1=\"" + cy + "\" x2=\"" + item.x + "\" y2=\"" + item.y + "\"/>");
    });
    items.forEach(function (item) {
      var c = item.contact;
      if (!c || !c.out_path) return;
      var tokens = String(c.out_path).split(/\s+/).filter(Boolean);
      var prev = { x: cx, y: cy };
      tokens.forEach(function (tok) {
        var hop = resolveToken(tok, c.path_hash_size || 1);
        if (hop && hop !== item) {
          edges.push("<line class=\"edge\" x1=\"" + prev.x + "\" y1=\"" + prev.y + "\" x2=\"" + hop.x + "\" y2=\"" + hop.y + "\"/>");
          prev = hop;
        }
      });
      edges.push("<line class=\"edge\" x1=\"" + prev.x + "\" y1=\"" + prev.y + "\" x2=\"" + item.x + "\" y2=\"" + item.y + "\"/>");
    });
    var circles = items.map(function (item) {
      return "<circle class=\"node-circle small\" cx=\"" + item.x + "\" cy=\"" + item.y + "\" r=\"14\"/><text x=\"" + (item.x + 18) + "\" y=\"" + (item.y + 4) + "\">" + esc(item.name.slice(0, 18)) + "</text>";
    }).join("");
    svg.innerHTML = edges.join("") + circles +
      "<circle class=\"node-circle\" cx=\"" + cx + "\" cy=\"" + cy + "\" r=\"22\"/><text x=\"" + (cx + 28) + "\" y=\"" + (cy + 4) + "\">" + esc(node.name) + "</text>" +
      "<text x=\"18\" y=\"24\">" + esc(node.name) + " topology: teal = neighbour, grey = learned path</text>";
    $("topologyHint").textContent = items.length + " contacts/neighbours plotted. Locations use relative lon/lat only.";
  }

  function renderAll() {
    if (!S) return;
    ADVERTS = mergeByKey(ADVERTS, S.adverts || [], function (a) { return a.pubkey + "|" + a.timestamp + "|" + a.name; });
    TRACES = mergeByKey(TRACES, S.traces || [], function (t) { return (t.node_id || "") + "|" + t.tag + "|" + (t.path_hashes_hex || ""); });
    PATH_DISC = mergeByKey(PATH_DISC, S.path_discoveries || [], function (r) { return (r.node_id || "") + "|" + r.peer + "|" + r.tag; });
    allNodeSelects();
    renderOverview();
    renderCompanions();
    renderMesh();
    renderConversations();
    if ($("pktPause").checked) { /* keep table paused */ } else renderMonitor();
    renderDiagnostics();
    if (S.device.needs_setup && !local.wizardDismissed) openWizard();
  }

  function loadState() {
    return api("/api/state", null, "GET").then(function (d) {
      var first = !storageId;
      S = d;
      lastEventSeq = Math.max(lastEventSeq, Number(d.device.event_seq || 0));
      if (first) {
        storageId = String(d.repeater && d.repeater.pubkey ? d.repeater.pubkey.slice(0, 12) : (d.device.board || location.host));
        loadLocal();
        document.documentElement.setAttribute("data-theme", local.theme || "dark");
        activeConvKey = local.lastConvKey || "";
      }
      renderAll();
      return d;
    });
  }
  function loadMessages() {
    return api("/api/messages?limit=128", null, "GET").then(function (d) {
      mergeMessages(d.messages || []);
      local.messages = pruneMessages(MESSAGES);
      saveLocalSoon();
      renderConversations();
    }).catch(function () { /* optional */ });
  }
  function loadPackets() {
    return api("/api/packets?limit=128", null, "GET").then(function (d) {
      mergePackets(d.packets || []);
      local.packets = prunePackets(PACKETS);
      saveLocalSoon();
      if (!$("pktPause").checked) renderMonitor();
    }).catch(function () { /* optional */ });
  }
  function scheduleState() {
    clearTimeout(stateTimer);
    stateTimer = setTimeout(function () { loadState().catch(function () {}); }, 900);
  }
  function handleLive(type, data) {
    if (!data) return;
    if (type === "packet") {
      mergePackets([data]);
      local.packets = prunePackets(PACKETS);
      saveLocalSoon();
      if (!$("pktPause").checked) renderMonitor();
    } else if (type === "message") {
      var wasActive = convKeyFor(data) === activeConvKey && activePane === "conversations";
      mergeMessages([data]);
      local.messages = pruneMessages(MESSAGES);
      saveLocalSoon();
      renderConversations();
      if (!wasActive) notifyMessage(data);
      else renderMessages();
    } else if (type === "advert") {
      ADVERTS = mergeByKey(ADVERTS, [data], function (a) { return a.pubkey + "|" + a.timestamp + "|" + a.name; });
      renderMonitor();
      scheduleState();
    } else if (type === "ack") {
      MESSAGES.forEach(function (m) { if (m.ack === data.ack && (!data.node_id || m.node_id === data.node_id)) { m.status = "acked"; m.trip_ms = data.trip_ms; } });
      saveLocalSoon();
      renderConversations();
    } else if (type === "trace") {
      TRACES.push(data);
      renderDiagnostics();
    } else if (type === "path_discovery") {
      PATH_DISC.push(data);
      renderDiagnostics();
      scheduleState();
    } else if (type === "path") {
      scheduleState();
    }
  }
  function setLivePill(text) { $("pillLive").innerHTML = "Live <b>" + esc(text) + "</b>"; }
  function connectSSE() {
    if (!window.EventSource || sse) return;
    try {
      sse = new EventSource("/api/events?since=" + encodeURIComponent(lastEventSeq));
    } catch (e) { return; }
    ["packet", "message", "advert", "ack", "path", "trace", "path_discovery"].forEach(function (type) {
      sse.addEventListener(type, function (e) {
        lastEventSeq = Math.max(lastEventSeq, Number(e.lastEventId || 0));
        try { handleLive(type, JSON.parse(e.data)); } catch (err) { /* ignore */ }
      });
    });
    sse.onopen = function () { setLivePill("SSE"); clearTimeout(sseRetry); };
    sse.onerror = function () {
      setLivePill("polling");
      if (sse) { try { sse.close(); } catch (e) {} sse = null; }
      clearTimeout(sseRetry);
      sseRetry = setTimeout(connectSSE, 5000);
    };
  }
  function pollBack() {
    toast("Rebooting. Waiting for the device to return...");
    var tries = 0;
    clearInterval(pollTimer);
    if (sse) { try { sse.close(); } catch (e) {} sse = null; }
    pollTimer = setInterval(function () {
      tries++;
      fetch("/api/state").then(function (r) {
        if (!r.ok) throw new Error("x");
        return r.json();
      }).then(function (d) {
        clearInterval(pollTimer);
        needReboot = false;
        $("rebootBar").classList.add("hidden");
        S = d;
        renderAll();
        loadMessages();
        loadPackets();
        connectSSE();
        toast("Device is back online");
      }).catch(function () {
        if (tries > 45) {
          clearInterval(pollTimer);
          toast("Still offline. Check the device IP (it may have changed) and reload this page.", true);
        }
      });
    }, 2000);
  }
  function doReboot() {
    api("/api/reboot", {}, "POST").then(function () { pollBack(); }).catch(function (e) { toast(e.message, true); });
  }
  function refreshAfter(resp, msg) {
    maybeReboot(resp);
    toast(msg || "Saved");
    loadState().catch(function () {});
  }

  function switchPane(name) {
    activePane = name;
    document.querySelectorAll(".tab").forEach(function (t) { t.classList.toggle("active", t.getAttribute("data-tab") === name); });
    document.querySelectorAll(".pane").forEach(function (p) { p.classList.toggle("active", p.getAttribute("data-pane") === name); });
    if (name === "conversations") renderConversations();
    if (name === "monitor") renderMonitor();
    if (name === "mesh") renderMesh();
    if (name === "diagnostics") renderDiagnostics();
  }

  function openWizard() {
    if (!S) return;
    $("wz_name").value = (S.repeater && S.repeater.enabled ? S.repeater.name : "") || "";
    $("wz_lat").value = S.repeater ? S.repeater.latitude : "";
    $("wz_lon").value = S.repeater ? S.repeater.longitude : "";
    $("wz_ssid").value = S.wifi_configured_ssid || "";
    $("wizardModal").classList.remove("hidden");
  }
  function closeWizard(dismiss) {
    $("wizardModal").classList.add("hidden");
    if (dismiss) { local.wizardDismissed = true; saveLocalSoon(); renderAll(); }
  }

  function fillPresets() {
    ["radioPreset", "wz_preset"].forEach(function (id) {
      var sel = $(id);
      if (!sel) return;
      sel.innerHTML = PRESETS.map(function (p, i) { return "<option value=\"" + i + "\">" + esc(p.name) + "</option>"; }).join("");
    });
  }
  function applyPresetToRadio(idx) {
    var p = PRESETS[Number(idx || 0)] || PRESETS[0];
    $("rad_freq").value = p.freq_mhz;
    $("rad_bw").value = p.bw_hz;
    $("rad_sf").value = String(p.sf);
    $("rad_cr").value = String(p.cr);
    $("rad_tx").value = p.tx_power;
    toast("Preset filled: " + p.name + ". Save radio settings to apply.");
  }

  function downloadJson(doc, filename) {
    var blob = new Blob([JSON.stringify(doc, null, 2)], { type: "application/json" });
    var a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 500);
  }

  function bind() {
    document.querySelectorAll(".tab").forEach(function (t) {
      t.addEventListener("click", function () { switchPane(t.getAttribute("data-tab")); });
    });
    $("themeBtn").addEventListener("click", function () {
      local.theme = document.documentElement.getAttribute("data-theme") === "light" ? "dark" : "light";
      document.documentElement.setAttribute("data-theme", local.theme);
      saveLocalSoon();
    });
    ["meshNodeSel", "convNodeSel", "diagNodeSel", "termNodeSel"].forEach(function (id) {
      var el = $(id);
      if (el) el.addEventListener("change", function () {
        local.lastNodeByPane[id] = el.value;
        saveLocalSoon();
        if (id === "convNodeSel") { activeConvKey = ""; renderConversations(); }
        if (id === "meshNodeSel") renderMesh();
        if (id === "diagNodeSel") renderDiagnostics();
      });
    });
    $("convListSearch").addEventListener("input", renderConversations);
    $("convSearch").addEventListener("input", renderMessages);
    $("contactSearch").addEventListener("input", renderMesh);
    $("pktSearch").addEventListener("input", renderMonitor);
    $("pktTypeSel").addEventListener("change", renderMonitor);
    $("pktRouteSel").addEventListener("change", renderMonitor);
    $("pktPause").addEventListener("change", function () { if (!$("pktPause").checked) renderMonitor(); });
    $("msgText").addEventListener("input", function () {
      if (activeConvKey) { local.drafts[activeConvKey] = $("msgText").value; saveLocalSoon(); }
      updateComposer();
    });
    document.addEventListener("click", function (e) {
      var t = e.target;
      function closest(attr) { return t.closest ? t.closest("[" + attr + "]") : null; }
      var convBtn = closest("data-conv");
      if (convBtn) {
        activeConvKey = convBtn.getAttribute("data-conv");
        var info = parseConvKey(activeConvKey);
        $("convNodeSel").value = info.nodeId;
        var draft = local.drafts[activeConvKey] || "";
        $("msgText").value = draft;
        renderConversations();
        saveLocalSoon();
        return;
      }
      var mention = closest("data-mention");
      if (mention) {
        $("msgText").value += "@[" + mention.getAttribute("data-mention") + "] ";
        $("msgText").focus();
        updateComposer();
        return;
      }
      var pkt = closest("data-packet-seq");
      if (pkt) { showPacketDetail(pkt.getAttribute("data-packet-seq")); return; }
      var advComp = closest("data-adv-comp");
      if (advComp) {
        api("/api/nodes/" + advComp.getAttribute("data-adv-comp") + "/advert", { mode: "flood" }).then(function () { toast("Advert sent"); }).catch(function (err) { toast(err.message, true); });
        return;
      }
      var del = closest("data-del");
      if (del) {
        if (!confirm("Remove companion " + del.getAttribute("data-del") + "? Its saved config is kept on the device.")) return;
        api("/api/companions/" + del.getAttribute("data-del") + "/delete", {}).then(function (d) { refreshAfter(d, "Removed. Reboot required."); }).catch(function (err) { toast(err.message, true); });
        return;
      }
      var blepin = closest("data-blepin");
      if (blepin) {
        var pin = prompt("BLE pairing PIN for this companion (0 = default 123456):", "0");
        if (pin === null) return;
        api("/api/nodes/" + blepin.getAttribute("data-blepin") + "/ble-pin", { pin: parseInt(pin, 10) || 0 }).then(function () { toast("BLE PIN updated"); loadState().catch(function () {}); }).catch(function (err) { toast(err.message, true); });
        return;
      }
      var copyBtn = closest("data-copy");
      if (copyBtn) { copyText(copyBtn.getAttribute("data-copy"), "Pubkey copied"); return; }
      var copyComp = closest("data-copycomp");
      if (copyComp) { copyText(copyComp.getAttribute("data-copycomp"), "Pubkey copied"); return; }
      var nodeAdv = closest("data-node-advert");
      if (nodeAdv) {
        api("/api/nodes/repeater/advert", { mode: nodeAdv.getAttribute("data-node-advert") }).then(function () { toast("Repeater advert sent"); }).catch(function (err) { toast(err.message, true); });
        return;
      }
      var chatChannel = closest("data-chat-channel");
      if (chatChannel) {
        $("convNodeSel").value = $("meshNodeSel").value;
        activeConvKey = convKey($("meshNodeSel").value, "channel", chatChannel.getAttribute("data-chat-channel"));
        switchPane("conversations");
        renderConversations();
        return;
      }
      var chatContact = closest("data-chat-contact");
      if (chatContact) {
        $("convNodeSel").value = $("meshNodeSel").value;
        activeConvKey = convKey($("meshNodeSel").value, "contact", chatContact.getAttribute("data-chat-contact"));
        switchPane("conversations");
        renderConversations();
        return;
      }
      var remChannel = closest("data-remove-channel");
      if (remChannel) {
        api("/api/nodes/" + $("meshNodeSel").value + "/channels", { action: "remove", name: remChannel.getAttribute("data-remove-channel") }).then(function () { toast("Channel removed"); loadState().catch(function () {}); }).catch(function (err) { toast(err.message, true); });
        return;
      }
      var remRegion = closest("data-remove-region");
      if (remRegion) {
        api("/api/nodes/" + $("meshNodeSel").value + "/regions", { action: "remove", name: remRegion.getAttribute("data-remove-region") }).then(function () { toast("Region removed"); loadState().catch(function () {}); }).catch(function (err) { toast(err.message, true); });
        return;
      }
      var remContact = closest("data-remove-contact");
      if (remContact) {
        if (!confirm("Remove this contact from the node?")) return;
        api("/api/nodes/" + $("meshNodeSel").value + "/contacts", { action: "remove", pubkey: remContact.getAttribute("data-remove-contact") }).then(function () { toast("Contact removed"); loadState().catch(function () {}); }).catch(function (err) { toast(err.message, true); });
        return;
      }
      var remNeighbor = closest("data-remove-neighbor");
      if (remNeighbor) {
        api("/api/nodes/" + $("meshNodeSel").value + "/neighbors/remove", { pubkey: remNeighbor.getAttribute("data-remove-neighbor") }).then(function () { toast("Neighbour forgotten"); loadState().catch(function () {}); }).catch(function (err) { toast(err.message, true); });
        return;
      }
      var remAcl = closest("data-remove-acl");
      if (remAcl) {
        if (!confirm("Remove this ACL client?")) return;
        api("/api/nodes/" + $("meshNodeSel").value + "/acl/remove", { pubkey: remAcl.getAttribute("data-remove-acl") }).then(function () { toast("ACL client removed"); loadState().catch(function () {}); }).catch(function (err) { toast(err.message, true); });
        return;
      }
      var cmdBtn = closest("data-cmd");
      if (cmdBtn) { runTerminal(cmdBtn.getAttribute("data-cmd")); return; }
    });

    $("rptForm").addEventListener("submit", function (e) {
      e.preventDefault();
      var body = {
        enabled: $("r_enabled").checked, name: $("r_name").value, latitude: num("r_lat", 0), longitude: num("r_lon", 0),
        owner_info: $("r_owner").value, guest_password: $("r_guest").value, read_only_password: $("r_ropw").value,
        advert_loc_policy: int("r_locpol", 2), advert_interval_s: int("r_advint", 120), flood_advert_interval_s: int("r_floodint", 0),
        path_hash_mode: int("r_phm", 0), repeat: $("r_repeat").checked, allow_read_only: $("r_allowro").checked, multi_acks: $("r_multi").checked
      };
      var pw = $("r_adminpw").value;
      if (pw) body.admin_password = pw;
      api("/api/repeater", body).then(function (d) {
        $("r_adminpw").value = "";
        refreshAfter(d, d.reboot_required ? "Saved. Reboot required." : "Repeater settings saved");
      }).catch(function (err) { toast(err.message, true); });
    });
    $("geoBtn").addEventListener("click", function () {
      if (!navigator.geolocation) { toast("Browser geolocation unavailable", true); return; }
      navigator.geolocation.getCurrentPosition(function (pos) {
        $("r_lat").value = pos.coords.latitude.toFixed(6);
        $("r_lon").value = pos.coords.longitude.toFixed(6);
        toast("Location filled from browser");
      }, function () { toast("Could not get browser location", true); });
    });
    $("copyRptKeyBtn").addEventListener("click", function () { if (S && S.repeater) copyText(S.repeater.pubkey, "Repeater pubkey copied"); });
    $("discoverBtn").addEventListener("click", function () {
      api("/api/nodes/repeater/discover", {}).then(function () { toast("Discovery sent. Neighbours appear in Mesh/Monitor."); }).catch(function (err) { toast(err.message, true); });
    });
    $("advRptBtn").addEventListener("click", function () {
      api("/api/advert", { target: "repeater", mode: "flood" }).then(function () { toast("Repeater advert sent"); }).catch(function (err) { toast(err.message, true); });
    });
    $("clockSyncBtn").addEventListener("click", function () {
      api("/api/clock/sync", {}).then(function () { toast("NTP sync started"); setTimeout(function () { loadState().catch(function () {}); }, 1500); }).catch(function (err) { toast(err.message, true); });
    });

    $("applyPresetBtn").addEventListener("click", function () { applyPresetToRadio($("radioPreset").value); });
    $("radioForm").addEventListener("submit", function (e) {
      e.preventDefault();
      api("/api/radio", { freq_mhz: num("rad_freq", 869.618), bw_hz: int("rad_bw", 62500), sf: int("rad_sf", 8), cr: int("rad_cr", 5), tx_power: int("rad_tx", 22), preamble: int("rad_pre", 0) })
        .then(function () {
          return api("/api/radio-duty", { rx_ms: int("duty_rx", 0), sleep_ms: int("duty_sleep", 0) });
        })
        .then(function () { toast("Radio settings saved and applied"); loadState().catch(function () {}); })
        .catch(function (err) { toast(err.message, true); });
    });

    $("addChanForm").addEventListener("submit", function (e) {
      e.preventDefault();
      api("/api/nodes/" + $("meshNodeSel").value + "/channels", { action: "add", name: $("chan_name").value, psk_hex: $("chan_psk").value || undefined })
        .then(function () { $("chan_name").value = ""; $("chan_psk").value = ""; toast("Channel added"); loadState().catch(function () {}); }).catch(function (err) { toast(err.message, true); });
    });
    $("addRegionForm").addEventListener("submit", function (e) {
      e.preventDefault();
      api("/api/nodes/" + $("meshNodeSel").value + "/regions", { action: "add", name: $("region_name").value, psk_hex: $("region_psk").value || undefined })
        .then(function () { $("region_name").value = ""; $("region_psk").value = ""; toast("Region added"); loadState().catch(function () {}); }).catch(function (err) { toast(err.message, true); });
    });
    $("addContactForm").addEventListener("submit", function (e) {
      e.preventDefault();
      api("/api/nodes/" + $("meshNodeSel").value + "/contacts", { action: "add", name: $("contact_name").value, pubkey: $("contact_pub").value, type: int("contact_type", 1) })
        .then(function () { $("contact_name").value = ""; $("contact_pub").value = ""; toast("Contact added"); loadState().catch(function () {}); }).catch(function (err) { toast(err.message, true); });
    });

    $("sendForm").addEventListener("submit", function (e) {
      e.preventDefault();
      if (!activeConvKey) { toast("Select a conversation first", true); return; }
      var info = parseConvKey(activeConvKey);
      var text = $("msgText").value.trim();
      if (!text) return;
      var body = { node_id: info.nodeId, kind: info.type, text: text };
      if (info.type === "channel") body.channel = info.id;
      else body.pubkey = info.id;
      api("/api/messages/send", body).then(function (d) {
        if (d.message) mergeMessages([d.message]);
        $("msgText").value = "";
        if (activeConvKey) delete local.drafts[activeConvKey];
        saveLocalSoon();
        renderConversations();
        toast(d.message && d.message.status === "pending" ? "Message sent, awaiting ACK" : "Message sent");
      }).catch(function (err) { toast(err.message, true); });
    });
    $("notifBtn").addEventListener("click", function () {
      if (!("Notification" in window)) { toast("Notifications unsupported in this browser", true); return; }
      Notification.requestPermission().then(function (p) { toast("Notifications " + p); });
    });
    $("clearLocalBtn").addEventListener("click", function () {
      if (!confirm("Clear this browser's mirrored message and packet history for this device?")) return;
      local.messages = [];
      local.packets = [];
      local.seen = {};
      MESSAGES = [];
      PACKETS = [];
      saveLocal();
      renderConversations();
      renderMonitor();
      toast("Browser history cleared");
    });

    $("pdBtn").addEventListener("click", function () {
      var nodeId = $("diagNodeSel").value;
      api("/api/nodes/" + nodeId + "/path-discovery", { pubkey: $("pdContactSel").value })
        .then(function () { toast("Path discovery sent"); })
        .catch(function (err) { toast(err.message, true); });
    });
    $("traceBtn").addEventListener("click", function () {
      var hops = String($("traceHops").value || "").split(/[,\s]+/).filter(Boolean);
      if (!hops.length) { toast("Enter at least one hop", true); return; }
      api("/api/nodes/" + $("diagNodeSel").value + "/trace", { hops: hops, hash_size: int("traceHashSel", 1) })
        .then(function () { toast("Trace sent"); })
        .catch(function (err) { toast(err.message, true); });
    });

    $("addForm").addEventListener("submit", function (e) {
      e.preventDefault();
      api("/api/companions", { name: $("c_name").value, port: int("c_port", 0), admin: $("c_admin").checked, read_only: $("c_ro").checked, allow_secrets: $("c_secrets").checked, adv_type: int("c_advtype", 1) })
        .then(function (d) { $("c_name").value = ""; refreshAfter(d, "Companion added (saved). Reboot required."); })
        .catch(function (err) { toast(err.message, true); });
    });
    $("bleSave").addEventListener("click", function () {
      var v = $("bleSel").value;
      api("/api/ble", { id: v || null }).then(function (d) { refreshAfter(d, d.reboot_required ? "BLE selection saved. Reboot required." : "BLE selection unchanged"); }).catch(function (err) { toast(err.message, true); });
    });

    $("termForm").addEventListener("submit", function (e) { e.preventDefault(); runTerminal($("termInput").value); });
    function runTerminal(line) {
      line = String(line || "").trim();
      if (!line) return;
      $("termInput").value = line;
      $("termOut").textContent = "> " + line + "\nrunning...";
      api("/api/nodes/" + $("termNodeSel").value + "/command", { line: line }).then(function (d) {
        $("termOut").textContent = "> " + line + "\n" + (d.output || "(no output)");
      }).catch(function (err) { $("termOut").textContent = "> " + line + "\nerror: " + err.message; });
    }

    $("wifiForm").addEventListener("submit", function (e) {
      e.preventDefault();
      api("/api/wifi", { ssid: $("w_ssid").value, password: $("w_pwd").value }).then(function (d) {
        $("w_pwd").value = "";
        refreshAfter(d, "WiFi saved. Reboot required.");
      }).catch(function (err) { toast(err.message, true); });
    });
    $("wifiScanBtn").addEventListener("click", function () {
      $("wifiScanList").textContent = "Scanning...";
      api("/api/wifi/scan", {}).then(function (d) {
        var nets = d.networks || [];
        $("wifiScanList").innerHTML = nets.length ? nets.map(function (n) {
          return "<button class=\"mini-item\" type=\"button\" data-wifi-ssid=\"" + esc(n.ssid) + "\"><b>" + esc(n.ssid || "(hidden)") + "</b> " + esc(n.rssi) + " dBm ch " + esc(n.channel || "?") + " <span class=\"mono\">" + esc(n.bssid || "") + "</span></button>";
        }).join("") : "<div class=\"hint\">No networks found.</div>";
        $("wifiScanList").querySelectorAll("[data-wifi-ssid]").forEach(function (b) {
          b.addEventListener("click", function () { $("w_ssid").value = b.getAttribute("data-wifi-ssid"); toast("SSID filled"); });
        });
      }).catch(function (err) { $("wifiScanList").textContent = err.message; });
    });
    $("secSave").addEventListener("click", function () {
      api("/api/security", { webui_password: $("s_pwd").value }).then(function () { $("s_pwd").value = ""; toast("WebUI password set"); loadState().catch(function () {}); }).catch(function (err) { toast(err.message, true); });
    });
    $("secClear").addEventListener("click", function () {
      if (!confirm("Clear the WebUI password? Anyone on the LAN will be able to change settings.")) return;
      api("/api/security", { webui_password: "" }).then(function () { toast("WebUI password cleared (open access)"); loadState().catch(function () {}); }).catch(function (err) { toast(err.message, true); });
    });
    $("backupBtn").addEventListener("click", function () {
      api("/api/backup", null, "GET").then(function (d) { downloadJson(d, "mcmpy-webui-backup.json"); $("backupHint").textContent = "Redacted backup downloaded."; }).catch(function (err) { toast(err.message, true); });
    });
    $("backupSecretsBtn").addEventListener("click", function () {
      if (!confirm("Download a backup containing WiFi and WebUI secrets in plaintext?")) return;
      api("/api/backup?include_secrets=1", null, "GET").then(function (d) { downloadJson(d, "mcmpy-webui-backup-secrets.json"); $("backupHint").textContent = "Full backup downloaded. Treat it as a secret."; }).catch(function (err) { toast(err.message, true); });
    });
    $("backupFile").addEventListener("change", function () {
      var f = $("backupFile").files && $("backupFile").files[0];
      if (!f) return;
      var reader = new FileReader();
      reader.onload = function () {
        try {
          var doc = JSON.parse(String(reader.result || "{}"));
          api("/api/backup/import", doc).then(function (d) { refreshAfter(d, "Backup imported. Reboot required."); }).catch(function (err) { toast(err.message, true); });
        } catch (e) { toast("Invalid backup file", true); }
      };
      reader.readAsText(f);
    });

    ["rebootBtn", "rebootBtn2", "rebootBtn3"].forEach(function (id) {
      var el = $(id);
      if (el) el.addEventListener("click", doReboot);
    });
    $("rebootLater").addEventListener("click", function () {
      $("rebootBar").classList.add("hidden");
      toast("Reboot later from the Overview or Network tab");
    });
    $("openWizardBtn").addEventListener("click", openWizard);
    $("dismissWizardBtn").addEventListener("click", function () { local.wizardDismissed = true; saveLocalSoon(); renderAll(); });
    $("wizardSkip").addEventListener("click", function () { closeWizard(true); });
    $("wizardModal").addEventListener("click", function (e) { if (e.target === $("wizardModal")) closeWizard(true); });
    $("wizardForm").addEventListener("submit", function (e) {
      e.preventDefault();
      var preset = PRESETS[Number($("wz_preset").value || 0)] || PRESETS[0];
      var body = {
        name: $("wz_name").value, latitude: num("wz_lat", 0), longitude: num("wz_lon", 0),
        freq_mhz: preset.freq_mhz, bw_hz: preset.bw_hz, sf: preset.sf, cr: preset.cr, tx_power: preset.tx_power,
        ssid: $("wz_ssid").value, password: $("wz_pwd").value
      };
      var admin = $("wz_admin").value;
      if (admin) body.admin_password = admin;
      var webpw = $("wz_webpw").value;
      if (webpw) body.webui_password = webpw;
      api("/api/setup", body).then(function (d) {
        closeWizard(false);
        local.wizardDismissed = true;
        refreshAfter(d, "Setup saved" + (d.reboot_required ? ". Reboot required." : ""));
      }).catch(function (err) { toast(err.message, true); });
    });
    window.addEventListener("beforeunload", function () {
      if (activeConvKey) local.drafts[activeConvKey] = $("msgText").value;
      saveLocal();
    });
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) { loadState().catch(function () {}); loadMessages(); loadPackets(); }
    });
  }

  fillPresets();
  bind();
  loadState().then(function () {
    loadMessages();
    loadPackets();
    connectSSE();
  }).catch(function (e) { toast("Could not load state: " + e.message, true); });
  setInterval(function () {
    if (document.hidden || needReboot) return;
    loadState().catch(function () {});
    if (!sse) { loadMessages(); loadPackets(); }
  }, 15000);
})();
