(function () {
  "use strict";

  var $ = function (id) { return document.getElementById(id); };
  var state = null;
  var updatedAt = null;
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

  function fmtBytes(value, signed) {
    if (value == null || isNaN(Number(value))) return "n/a";
    var n = Number(value);
    var sign = signed && n > 0 ? "+" : "";
    if (Math.abs(n) >= 1024 * 1024) return sign + (n / (1024 * 1024)).toFixed(2) + " MB";
    if (Math.abs(n) >= 1024) return sign + (n / 1024).toFixed(1) + " KB";
    return sign + Math.round(n) + " B";
  }

  function fmtKB(value) {
    if (value == null || isNaN(Number(value))) return "n/a";
    var n = Number(value);
    if (n >= 1024) return (n / 1024).toFixed(2) + " MB";
    return Math.round(n) + " KB";
  }

  function fmtNum(value, digits) {
    if (value == null || isNaN(Number(value))) return "n/a";
    var n = Number(value);
    if (digits === 0) return String(Math.round(n));
    return n.toFixed(digits == null ? 2 : digits).replace(/\.?0+$/, "");
  }

  function fmtRate(count, elapsed) {
    if (!elapsed) return "0/s";
    var rate = Number(count || 0) / Number(elapsed);
    if (rate >= 1000) return fmtNum(rate / 1000, 2) + "k/s";
    return fmtNum(rate, rate < 10 ? 2 : 1) + "/s";
  }

  function fmtUptime(seconds) {
    if (seconds == null || isNaN(Number(seconds))) return "n/a";
    var s = Math.max(0, Math.floor(Number(seconds)));
    var days = Math.floor(s / 86400);
    var hours = Math.floor((s % 86400) / 3600);
    var mins = Math.floor((s % 3600) / 60);
    var secs = s % 60;
    if (days) return days + "d " + hours + "h " + mins + "m";
    if (hours) return hours + "h " + mins + "m";
    if (mins) return mins + "m " + secs + "s";
    return secs + "s";
  }

  function fmtDate(epoch) {
    if (!epoch) return "n/a";
    try {
      return new Date(Number(epoch) * 1000).toISOString().slice(0, 10);
    } catch (e) {
      return "n/a";
    }
  }

  function fmtMHz(hz) {
    if (!hz) return "n/a";
    return fmtNum(Number(hz) / 1000000, 2) + " MHz";
  }

  function pct(used, total) {
    if (!total || total <= 0) return 0;
    return Math.max(0, Math.min(100, Math.round((Number(used || 0) * 100) / Number(total))));
  }

  function meterHtml(used, total, label, options) {
    options = options || {};
    var p = pct(used, total);
    var tone = p >= 88 ? "danger" : (p >= 70 ? "warn" : (options.tone || "ok"));
    var text = options.rawText || (p + "%");
    return '<div class="meter-block"><div class="meter-copy"><span>' + esc(label) + '</span><b>' + esc(text) + '</b></div>' +
      '<div class="meter"><i class="' + tone + '" style="width:' + p + '%"></i></div></div>';
  }

  function row(label, value, mono) {
    return '<div class="row"><dt>' + esc(label) + '</dt><dd' + (mono ? ' class="mono"' : '') + '>' + esc(value == null || value === "" ? "n/a" : value) + '</dd></div>';
  }

  function panel(title, subtitle, body, wide, badgeHtml) {
    return '<section class="panel' + (wide ? " wide" : "") + '"><div class="panel-head"><div><h2>' + esc(title) + '</h2>' +
      (subtitle ? '<p class="panel-sub">' + esc(subtitle) + '</p>' : "") + '</div>' + (badgeHtml || "") + '</div>' + body + '</section>';
  }

  function renderSystem(s) {
    var d = s.device || {};
    var rows = "";
    rows += row("Board", d.board_name ? d.board_name + (d.board && d.board !== d.board_name ? " (" + d.board + ")" : "") : d.board, true);
    rows += row("MCU / machine", [d.mcu, d.machine].filter(Boolean).join(" / ") || "n/a", true);
    rows += row("CPU frequency", d.cpu_freq_hz ? fmtNum(Number(d.cpu_freq_hz) / 1000000, 1) + " MHz" : "n/a");
    rows += row("Firmware", "mcmpy " + (d.version || "?") + " / API " + (d.api_version != null ? d.api_version : "?"), true);
    rows += row("Build", fmtDate(d.build_epoch));
    rows += row("Reset cause", d.reset_cause || "n/a");
    rows += row("Uptime", fmtUptime(d.uptime_s));
    rows += row("Device clock", d.now_iso || "n/a", true);
    rows += row("Battery", d.battery_mv != null ? d.battery_mv + " mV" : "n/a");
    return panel("System", "Board, firmware and runtime", '<dl class="rows">' + rows + '</dl>');
  }

  function renderMemory(s) {
    var m = s.memory || {};
    var d = s.device || {};
    var hasHeap = m.total_bytes != null && m.total_bytes > 0;
    var heap = hasHeap
      ? meterHtml(m.used_bytes || 0, m.total_bytes, "MicroPython heap", {rawText: fmtBytes(m.used_bytes) + " / " + fmtBytes(m.total_bytes)})
      : '<div class="empty">Heap usage is unavailable on this port.</div>';
    var rows = "";
    rows += row("Heap used", fmtBytes(m.used_bytes));
    rows += row("Heap free", fmtBytes(m.free_bytes));
    rows += row("Heap total", fmtBytes(m.total_bytes));
    rows += row("PSRAM", d.psram ? (d.psram_mb ? d.psram_mb + " MB" : "Present") : "Not present");
    return panel("Memory", "MicroPython heap and board RAM", heap + '<dl class="rows">' + rows + '</dl>');
  }

  function renderStorage(s) {
    var st = s.storage || {};
    var d = s.device || {};
    var hasFs = st.total_kb != null && st.total_kb > 0;
    var fs = hasFs
      ? meterHtml(st.used_kb || 0, st.total_kb, "LittleFS filesystem", {rawText: fmtKB(st.used_kb) + " / " + fmtKB(st.total_kb)})
      : '<div class="empty">Filesystem usage is unavailable on this port.</div>';
    var rows = "";
    rows += row("Filesystem used", fmtKB(st.used_kb));
    rows += row("Filesystem free", fmtKB(st.free_kb));
    rows += row("Filesystem total", fmtKB(st.total_kb));
    if (d.flash_mb) {
      var flashKb = Number(d.flash_mb) * 1024;
      rows += row("Flash chip", d.flash_mb + " MB");
      rows += row("Filesystem share of flash", fmtNum((Number(st.used_kb || 0) * 100) / flashKb, 1) + "%");
    } else {
      rows += row("Flash chip", "n/a");
    }
    return panel("Flash and storage", "Filesystem usage plus flash capacity", fs + '<dl class="rows">' + rows + '</dl>');
  }

  function renderRadio(s) {
    var r = s.radio || {};
    var rows = "";
    rows += row("Radio", r.initialized ? "Initialized" : "Not initialized");
    rows += row("Frequency", r.freq_khz ? fmtNum(r.freq_khz / 1000, 3) + " MHz" : "n/a");
    rows += row("Bandwidth", r.bw_hz ? fmtNum(r.bw_hz / 1000, 2) + " kHz" : "n/a");
    rows += row("Modem", "SF" + (r.sf != null ? r.sf : "-") + " / CR 4/" + (r.cr != null ? r.cr : "-"));
    rows += row("TX power", r.tx_power != null ? r.tx_power + " dBm" : "n/a");
    rows += row("Preamble", r.preamble != null ? r.preamble + " symbols" + (r.preamble_auto ? " (auto)" : "") : "n/a");
    rows += row("TX duty cycle", r.tx_duty_cycle != null ? fmtNum(r.tx_duty_cycle, 1) + "%" + (r.airtime_factor != null ? " (af " + fmtNum(r.airtime_factor, 2) + ")" : "") : "n/a");
    rows += row("CAD/LBT", r.cad_enabled ? "on" : "off");
    rows += row("Interference threshold", r.int_thresh ? r.int_thresh + " dB" : "off");
    rows += row("AGC reset interval", r.agc_reset_interval ? r.agc_reset_interval + " s" : "off");
    var rxps = r.rx_power_saving || "off";
    if (rxps !== "off" && r.rx_power_saving_rx_us) {
      rxps += " / " + fmtNum(Number(r.rx_power_saving_rx_us) / 1000, 1) + " ms awake / " + fmtNum(Number(r.rx_power_saving_sleep_us) / 1000, 1) + " ms asleep";
    } else if (r.rx_power_saving_error) {
      rxps += " / " + r.rx_power_saving_error;
    }
    rows += row("RX power saving", rxps);
    rows += row("Noise floor", r.noise_floor_dbm != null ? r.noise_floor_dbm + " dBm" : "n/a");
    rows += row("CAD busy count", r.cad_busy_count != null ? r.cad_busy_count : "n/a");
    rows += row("RX frames (radio loop)", r.rx_frames != null ? r.rx_frames : "n/a");
    rows += row("TX dropped (radio loop)", r.tx_dropped != null ? r.tx_dropped : "n/a");
    rows += row("Last RX SNR", r.last_rx_snr_db != null ? fmtNum(r.last_rx_snr_db, 2) + " dB" : "n/a");
    rows += row("Last RX RSSI", r.last_rx_rssi_dbm != null ? r.last_rx_rssi_dbm + " dBm" : "n/a");

    var queue = "";
    if (r.tx_queue_limit != null && r.tx_queue_capacity != null) {
      var qlen = Number(r.tx_queue_len || 0);
      var qcap = Number(r.tx_queue_capacity || 0);
      var qlimit = Number(r.tx_queue_limit || 0);
      queue += meterHtml(qlen, qcap || qlimit, "Radio loop TX queue", {
        rawText: qlen + " / " + qcap + " allocated" + (qlimit ? " (limit " + qlimit + ")" : ""),
        tone: "info"
      });
    }
    if (r.kernel_count != null && r.kernel_capacity != null) {
      var kcount = Number(r.kernel_count || 0);
      var kcap = Number(r.kernel_capacity || 0);
      queue += meterHtml(kcount, kcap || 1, "Attached radio kernels", {
        rawText: kcount + " attached / " + kcap + " allocated",
        tone: "info"
      });
    }
    if (r.tx_in_flight != null) {
      queue += '<div class="inline-note">Radio TX in flight: ' + (r.tx_in_flight ? "yes" : "no") + '</div>';
    }
    return panel("Radio and link", "Shared SX1262 state and radio loop queues", queue + '<dl class="rows">' + rows + '</dl>');
  }

  function renderNetwork(s) {
    var w = s.wifi || {};
    var sta = w.sta || {};
    var ap = w.ap || {};
    var rows = "";
    rows += row("Mode", w.mode || "unavailable");
    rows += row("Configured mode", w.configured_mode || "n/a");
    rows += row("Fallback AP active", w.fallback ? "yes" : "no");
    rows += row("Station", sta.connected ? "connected" : (sta.active ? "active, not connected" : "inactive"));
    rows += row("Station IP", sta.ip || "n/a", true);
    rows += row("Station SSID", sta.ssid || "n/a");
    rows += row("Station RSSI", sta.rssi != null ? sta.rssi + " dBm" : "n/a");
    rows += row("Access point", ap.active ? "active" : "inactive");
    rows += row("Access point IP", ap.ip || "n/a", true);
    return panel("Network", "Shared WiFi interfaces", '<dl class="rows">' + rows + '</dl>');
  }

  var RESOURCE_LABELS = {
    contacts: ["Contacts", "contacts"],
    channels: ["Channels", "channels"],
    kv: ["KV entries", "entries"],
    timers: ["Timers", "active timers"],
    events: ["Event queue", "queued events"],
    outbound: ["Outbound queue", "queued frames"],
    dedup: ["Dedup ring", "remembered hashes"]
  };

  function renderResources(s) {
    var diag = s.diagnostics || {};
    var nodes = Number(diag.active_nodes || 0);
    var memory = diag.memory || {};
    var resources = diag.resources || {};
    if (!nodes) {
      return panel("Kernel resources", "Aggregate across live kernels",
        '<div class="empty">No active MeshCore nodes are running. Kernel tables are not allocated until a node exists.</div>', true,
        '<span class="badge">0 active nodes</span>');
    }
    var memStrip = '<div class="memory-strip">' +
      '<div class="memory-cell"><span>Total kernel memory</span><b>' + esc(fmtBytes(memory.total_bytes)) + '</b></div>' +
      '<div class="memory-cell"><span>Static kernel structs</span><b>' + esc(fmtBytes(memory.kernel_bytes)) + '</b></div>' +
      '<div class="memory-cell"><span>Heap tables</span><b>' + esc(fmtBytes(memory.table_bytes)) + '</b></div></div>';
    var cards = Object.keys(RESOURCE_LABELS).map(function (key) {
      var r = resources[key] || {};
      var labels = RESOURCE_LABELS[key];
      var used = Number(r.used || 0);
      var allocated = Number(r.allocated || 0);
      var limit = Number(r.combined_limit || 0);
      var perNode = Number(r.limit_per_node || 0);
      var bar = limit > 0
        ? meterHtml(used, limit, labels[1], {rawText: used + " / " + limit})
        : '<div class="resource-note">No capacity reported.</div>';
      var notes = "Allocated " + allocated + " | " + perNode + " per node";
      if (key === "timers" && r.slots != null) notes += " | " + Number(r.slots) + " slots";
      return '<div class="resource-card"><div class="resource-head"><span class="resource-title">' + esc(labels[0]) +
        '</span><span class="resource-value">' + esc(used + " / " + limit) + '</span></div>' + bar +
        '<span class="resource-note">' + esc(notes) + '</span></div>';
    }).join("");
    return panel("Kernel resources", "Aggregate usage and capacity across " + nodes + " active kernel" + (nodes === 1 ? "" : "s"),
      memStrip + '<div class="resource-grid">' + cards + '</div>', true,
      '<span class="badge info">' + esc(nodes) + ' active node' + (nodes === 1 ? "" : "s") + '</span>');
  }

  var COUNTER_GROUPS = [
    {
      title: "Receive",
      rows: [
        ["rx_total", "RX total"], ["rx_valid", "RX valid"], ["rx_dup", "RX duplicate"],
        ["rx_dropped_gate", "RX dropped gate", true], ["rx_forwarded", "RX forwarded"],
        ["rx_direct_forwarded", "RX direct forwarded"], ["rx_local", "RX local"],
        ["rx_flood", "RX flood"], ["rx_airtime_ms", "RX airtime (ms)"],
        ["rx_errors", "RX errors", true]
      ]
    },
    {
      title: "Transmit",
      rows: [
        ["tx_total", "TX total"], ["tx_bytes", "TX bytes"], ["tx_airtime_ms", "TX airtime (ms)"],
        ["tx_flood", "TX flood"], ["tx_direct", "TX direct"], ["tx_queue_len", "TX queue"],
        ["tx_queue_drops", "TX queue drops", true]
      ]
    },
    {
      title: "Runtime",
      rows: [
        ["events_dropped", "Events dropped", true], ["timers_fired", "Timers fired"],
        ["gate_calls", "Gate calls"], ["gate_drops", "Gate drops", true]
      ]
    }
  ];

  function renderCounters(s) {
    var diag = s.diagnostics || {};
    var stats = diag.stats || {};
    var nodes = Number(diag.active_nodes || 0);
    if (!nodes) {
      return panel("Kernel counters", "Summed across active kernels", '<div class="empty">No active nodes.</div>', true);
    }
    var groups = COUNTER_GROUPS.map(function (group) {
      var rows = group.rows.map(function (item) {
        var key = item[0], label = item[1], hot = !!item[2];
        var value = Number(stats[key] || 0);
        var cls = hot && value > 0 ? " hot" : "";
        return '<div class="counter-row' + cls + '"><span>' + esc(label) + '</span><b>' + esc(value) + '</b></div>';
      }).join("");
      return '<div class="counter-group"><h4>' + esc(group.title) + '</h4>' + rows + '</div>';
    }).join("");
    return panel("Kernel counters", "Summed across " + nodes + " active kernel" + (nodes === 1 ? "" : "s") +
      ". Packet counters fan out to every node, so they can exceed observed device traffic.",
      '<div class="counter-groups">' + groups + '</div>', true,
      '<span class="badge info">sum of ' + esc(nodes) + ' kernel' + (nodes === 1 ? "" : "s") + '</span>');
  }

  function renderTraffic(s) {
    var t = s.traffic || {};
    var elapsed = Number(t.elapsed_s || 0);
    var rxRate = fmtRate(t.rx_frames, elapsed);
    var txRate = fmtRate(t.tx_frames, elapsed);
    var rxByteRate = elapsed ? fmtBytes(Number(t.rx_bytes || 0) / elapsed) + "/s" : "0 B/s";
    var txByteRate = elapsed ? fmtBytes(Number(t.tx_bytes || 0) / elapsed) + "/s" : "0 B/s";
    var body = '<div class="traffic-grid">' +
      '<div class="traffic-side"><h4>Observed receive</h4><div class="metric-row">' +
      '<div class="metric"><span>Frames</span><b>' + esc(t.rx_frames != null ? t.rx_frames : "n/a") + '</b></div>' +
      '<div class="metric"><span>Bytes</span><b>' + esc(fmtBytes(t.rx_bytes)) + '</b></div>' +
      '<div class="metric"><span>Frame rate</span><b>' + esc(rxRate) + '</b></div>' +
      '<div class="metric"><span>Byte rate</span><b>' + esc(rxByteRate) + '</b></div></div></div>' +
      '<div class="traffic-side"><h4>Observed transmit</h4><div class="metric-row">' +
      '<div class="metric"><span>Frames</span><b>' + esc(t.tx_frames != null ? t.tx_frames : "n/a") + '</b></div>' +
      '<div class="metric"><span>Bytes</span><b>' + esc(fmtBytes(t.tx_bytes)) + '</b></div>' +
      '<div class="metric"><span>Frame rate</span><b>' + esc(txRate) + '</b></div>' +
      '<div class="metric"><span>Byte rate</span><b>' + esc(txByteRate) + '</b></div></div></div>' +
      '</div><div class="inline-note">Observed by this app from DEVICE_RX and DEVICE_TX over ' +
      esc(fmtUptime(elapsed)) + '. Counters are RAM-only and restart with the app or device. Refresh to update manually.</div>';
    return panel("Observed device traffic", "Raw frames seen and transmitted by the device since this app started", body, true);
  }

  function renderErrors(s) {
    var diag = s.diagnostics || {};
    var derr = diag.errors || {};
    var errors = s.errors || [];
    var badge = '<span class="badge' + (errors.length ? " danger" : "") + '">' + errors.length + ' device error' + (errors.length === 1 ? "" : "s") + '</span>';
    var sub = "Device error ring " + Number(derr.device_used || 0) + "/" + Number(derr.device_limit || 32) +
      "; aggregate node errors " + Number(derr.node_used || 0);
    var body;
    if (!errors.length) {
      body = '<div class="empty">No recorded device errors.</div>';
    } else {
      body = '<div class="error-list">' + errors.slice().reverse().map(function (err) {
        return '<div class="error-item"><strong>' + esc(err.where || "error") + '</strong><span>' + esc(err.error || "") + '</span></div>';
      }).join("") + '</div>';
    }
    return panel("Device errors", sub, body, true, badge);
  }

  function render(s) {
    var d = s.device || {};
    var e = s.errors || [];
    var w = s.wifi || {};
    var sta = w.sta || {};
    var rad = s.radio || {};
    var boardName = d.board_name || d.board || "Unknown board";
    var wifiState = w.mode || "off";
    if (sta.connected && sta.ip) wifiState = "STA " + sta.ip;
    else if (w.ap && w.ap.active && w.ap.ip) wifiState = "AP " + w.ap.ip;
    $("boardChip").textContent = "Board " + boardName;
    $("wifiChip").textContent = "WiFi " + wifiState;
    $("wifiChip").className = "chip" + (sta.connected || (w.ap && w.ap.active) ? " ok" : (w.fallback ? " warn" : ""));
    $("uptimeChip").textContent = "Uptime " + fmtUptime(d.uptime_s);
    $("signOutBtn").hidden = !s.webui_auth;
    var head = '<div class="page-head"><div><span class="eyebrow">Read-only diagnostics</span><h1>Device diagnostics</h1>' +
      '<p>' + esc(boardName) + ' / mcmpy ' + esc(d.version || "?") + ' / radio ' + (rad.initialized ? "initialized" : "not initialized") + '</p></div>' +
      '<div class="chips">' + (e.length ? '<span class="chip danger">' + e.length + ' device error' + (e.length === 1 ? "" : "s") + '</span>' : '<span class="chip ok">No device errors</span>') + '</div></div>';
    var html = head +
      '<div class="grid">' + renderSystem(s) + renderMemory(s) + renderStorage(s) + renderRadio(s) + renderNetwork(s) + '</div>' +
      renderResources(s) +
      renderCounters(s) +
      renderTraffic(s) +
      renderErrors(s);
    $("content").innerHTML = html;
    updatedAt = new Date();
    $("updatedAt").textContent = "Updated " + updatedAt.toLocaleTimeString();
  }

  async function loadState() {
    if (loading) return;
    loading = true;
    $("refreshBtn").disabled = true;
    try {
      var doc = await api("/api/state");
      state = doc;
      render(doc);
      notice("");
    } catch (err) {
      notice(err.message || "Could not load diagnostics");
    } finally {
      loading = false;
      $("refreshBtn").disabled = false;
    }
  }

  async function boot() {
    try {
      var session = await api("/api/session");
      if (session.authenticated) {
        await showApp();
      } else {
        showLogin();
      }
    } catch (err) {
      showLogin(err.message || "Could not check sign-in");
    }
  }

  $("loginForm").addEventListener("submit", async function (event) {
    event.preventDefault();
    var password = $("loginPassword").value;
    if (!password) {
      $("loginError").textContent = "Enter the shared device password";
      $("loginError").hidden = false;
      return;
    }
    $("loginSubmit").disabled = true;
    try {
      await api("/api/session", "POST", {password: password});
      $("loginPassword").value = "";
      await showApp();
    } catch (err) {
      $("loginError").textContent = err.message || "Sign in failed";
      $("loginError").hidden = false;
    } finally {
      $("loginSubmit").disabled = false;
    }
  });

  $("refreshBtn").addEventListener("click", async function () {
    await loadState();
  });

  $("signOutBtn").addEventListener("click", async function () {
    try { await api("/api/session", "DELETE"); } catch (e) {}
    showLogin("Signed out");
  });

  $("managerBtn").addEventListener("click", async function () {
    if (!window.confirm("Return to manager mode? Diagnostics stop while the device reboots into the built-in manager.")) return;
    try {
      await api("/api/manager", "POST", {});
      show("rebootOverlay", true);
    } catch (err) {
      notice(err.message || "Could not request manager mode");
    }
  });

  boot();
})();