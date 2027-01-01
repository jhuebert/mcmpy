(function () {
  "use strict";

  var S = null;
  var appActive = false;
  var pollTimer = null;
  var topbar = null;
  var nav = null;
  var auth = null;
  var restartNotice = null;

  var ui = { page: "companions", rebootNotes: [] };

  var ICONS = {
    layers: '<path d="m12 3 9 5-9 5-9-5 9-5Z"/><path d="m3 12 9 5 9-5M3 16l9 5 9-5"/>',
    power: '<path d="M12 3v9"/><path d="M6.3 6.3a8 8 0 1 0 11.4 0"/>',
    shield: '<path d="M12 3 4.5 6v6c0 4.4 3 7.7 7.5 9 4.5-1.3 7.5-4.6 7.5-9V6L12 3Z"/><path d="m9 12 2 2 4-4"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    refresh: '<path d="M20 11a8 8 0 1 0-2.3 6.7"/><path d="M20 4v7h-7"/>',
    copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1"/>',
    check: '<path d="m5 12 4.5 4.5L19 7"/>',
    x: '<path d="M5 5l14 14M19 5 5 19"/>',
    "alert-triangle": '<path d="M12 3 2.5 20h19L12 3Z"/><path d="M12 9v5M12 17.2v.2"/>',
    "alert-circle": '<circle cx="12" cy="12" r="9"/><path d="M12 7v6M12 16.5v.2"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5v.2"/>',
    trash: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6"/>',
    radio: '<circle cx="12" cy="12" r="2"/><path d="M8.5 8.5a5 5 0 0 0 0 7M15.5 8.5a5 5 0 0 1 0 7M5.5 5.5a9.2 9.2 0 0 0 0 13M18.5 5.5a9.2 9.2 0 0 1 0 13"/>',
    edit: '<path d="M4 20h4l11-11-4-4L4 16v4Z"/><path d="m13.5 6.5 4 4"/>',
    eye: '<path d="M2 12s3.6-6.5 10-6.5S22 12 22 12s-3.6 6.5-10 6.5S2 12 2 12Z"/><circle cx="12" cy="12" r="2.8"/>',
    "eye-off": '<path d="M3 3l18 18M10.6 6a11 11 0 0 1 1.4-.5c6.4 0 10 6.5 10 6.5a18 18 0 0 1-3 3.8M6.3 6.4A17 17 0 0 0 2 12s3.6 6.5 10 6.5a11 11 0 0 0 3.2-.5"/><path d="M9.9 9.9a3 3 0 0 0 4.2 4.2"/>',
    key: '<circle cx="8" cy="15" r="4"/><path d="m11 12 9-9M16 7l3 3M14 9l2 2"/>',
    lock: '<rect x="4.5" y="10" width="15" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/>',
    save: '<path d="M4 4h13l3 3v13H4V4Z"/><path d="M8 4v6h8V4M8 20v-6h8v6"/>',
    "check-circle": '<circle cx="12" cy="12" r="9"/><path d="m8 12 2.5 2.5L16 9"/>'
  };

  function $(id) { return document.getElementById(id); }
  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (ch) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch];
    });
  }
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
  function avatarFor(name, cls) {
    var text = String(name || "?").replace(/[^A-Za-z0-9]/g, "").slice(0, 2).toUpperCase() || "?";
    var tone = 0;
    for (var i = 0; i < String(name || "").length; i++) tone = (tone + String(name || "").charCodeAt(i)) % 4;
    return '<span class="mc-avatar' + (cls ? " " + cls : "") + (tone ? " av-" + (tone + 1) : "") + '">' + esc(text) + "</span>";
  }
  function badge(text, cls) {
    return '<span class="mc-badge' + (cls ? " mc-badge-" + cls : "") + '">' + esc(text) + "</span>";
  }
  function copyText(text, label) {
    McmpyUI.copy(text, { message: (label || "Copied") + " to clipboard" }).catch(function () {});
  }
  function intValue(value, fallback) {
    var num = parseInt(value, 10);
    return isNaN(num) ? fallback : num;
  }
  function emptyState(iconName, title, text, compact) {
    return '<div class="mc-empty-state' + (compact ? " compact" : "") + '"><div class="mc-empty-icon">' + icon(iconName) + "</div><strong>" + esc(title) + "</strong>" + (text ? "<p>" + esc(text) + "</p>" : "") + "</div>";
  }
  function pageHead(eyebrow, title, description, actions) {
    return '<div class="mc-page-head"><div><span class="mc-eyebrow">' + esc(eyebrow) + "</span><h1>" + esc(title) + "</h1>" + (description ? "<p>" + esc(description) + "</p>" : "") + "</div>" + (actions ? '<div class="mc-page-actions">' + actions + "</div>" : "") + "</div>";
  }

  // -- session and HTTP -------------------------------------------------------

  function api(path, body, method) {
    var verb = method || (body !== undefined && body !== null ? "POST" : "GET");
    return McmpyUI.request(path, {
      method: verb,
      body: body
    });
  }

  // -- views -----------------------------------------------------------------

  function allNodes() { return (S && S.nodes) || []; }
  function nodeById(id) {
    var nodes = allNodes();
    for (var i = 0; i < nodes.length; i++) if (nodes[i].id === id) return nodes[i];
    return null;
  }
  function errorsList() {
    var out = [];
    if (!S) return out;
    (S.device_errors || []).forEach(function (e) { out.push({ where: "device " + e.where, error: e.error }); });
    allNodes().forEach(function (n) {
      (n.errors || []).forEach(function (e) { out.push({ where: (n.name || "Companion") + " " + e.where, error: e.error }); });
    });
    return out.slice(-16);
  }
  function updateChrome() {
    if (!S) return;
    var dev = S.device || {};
    if (nav) nav.setActive(ui.page);
    if (topbar) topbar.setSignOutVisible(!!dev.webui_auth);
    if (restartNotice) {
      restartNotice.setNeeded(!!dev.reboot_required, ui.rebootNotes.length ? ui.rebootNotes.join(" ") : "Saved companion or BLE changes apply after a restart.");
    }
    document.title = "mcmpy Companions";
  }
  function renderAttention() {
    var errors = errorsList();
    if (!errors.length) return "";
    var last = errors[errors.length - 1];
    return '<div class="mc-banner mc-banner-danger attention-list">' + icon("alert-triangle") +
      '<div class="mc-banner-body"><strong>' + errors.length + " recorded error" + (errors.length === 1 ? "" : "s") +
      '</strong><span>' + esc(last.where + ": " + last.error) + "</span></div></div>";
  }
  function companionCard(n) {
    var badges = [];
    if (n.live) badges.push(badge("Live", "ok"));
    else if (n.capacity_error) badges.push(badge("Unavailable", "danger"));
    else badges.push(badge("Pending restart", "pending"));
    var role = n.role || (n.admin ? "admin" : "client");
    badges.push(badge(role, role === "admin" ? "info" : ""));
    if (n.read_only) badges.push(badge("Read-only", "warn"));
    if (n.allow_secrets) badges.push(badge("Secrets allowed"));
    if (n.ble) badges.push(badge("BLE on", "signal"));
    else if (S && S.ble_id === n.id) badges.push(badge("BLE after restart", "signal"));
    var endpoint = n.port ? "TCP " + n.port : "Headless";
    var errors = n.errors || [];
    var errHtml = errors.length ? '<div class="mc-banner mc-banner-danger">' + icon("alert-triangle") + '<div class="mc-banner-body">' + esc(errors[errors.length - 1].where + ": " + errors[errors.length - 1].error) + "</div></div>" : "";
    var disabled = n.live ? "" : " disabled";
    return '<article class="companion-card" data-companion="' + esc(n.id) + '">' +
      '<div class="companion-head">' + avatarFor(n.name || "Companion", "lg") +
      '<div class="companion-title"><div class="companion-name"><strong>' + esc(n.name || "Companion") + "</strong>" + badges.join("") + "</div></div>" +
      (n.live ? '<div class="companion-head-actions"><button type="button" class="mc-btn mc-btn-sm mc-btn-icon" data-action="edit-companion" data-id="' + esc(n.id) + '" title="Edit ' + esc(n.name || "Companion") + '" aria-label="Edit ' + esc(n.name || "Companion") + '">' + icon("edit") + "</button></div>" : "") +
      "</div>" +
      '<div class="companion-facts">' +
      "<div><span class=\"mc-eyebrow\">Endpoint</span><strong>" + esc(endpoint) + "</strong></div>" +
      "<div><span class=\"mc-eyebrow\">Identity</span><span class=\"mc-mono\">" + esc(n.pubkey || "created on boot") + "</span></div>" +
      "</div>" + errHtml +
      '<div class="companion-actions">' +
      '<button type="button" class="mc-btn mc-btn-sm" data-action="send-advert" data-mode="zero" data-id="' + esc(n.id) + '"' + disabled + ">" + icon("radio") + "Zero-hop advert</button>" +
      '<button type="button" class="mc-btn mc-btn-sm" data-action="send-advert" data-mode="flood" data-id="' + esc(n.id) + '"' + disabled + ">" + icon("radio") + "Flood advert</button>" +
      (n.live && n.ble ? '<button type="button" class="mc-btn mc-btn-sm" data-action="ble-pin" data-id="' + esc(n.id) + '">' + icon("key") + "BLE PIN</button>" : "") +
      (n.pubkey ? '<button type="button" class="mc-btn mc-btn-sm mc-btn-icon" data-copy="' + esc(n.pubkey) + '" data-copy-label="Public key" title="Copy public key" aria-label="Copy public key for ' + esc(n.name || "Companion") + '">' + icon("copy") + "</button>" : "") +
      '<button type="button" class="mc-btn mc-btn-sm mc-btn-icon mc-btn-danger" data-action="remove-companion" data-id="' + esc(n.id) + '" title="Remove ' + esc(n.name || "Companion") + '" aria-label="Remove ' + esc(n.name || "Companion") + '">' + icon("trash") + "</button>" +
      "</div></article>";
  }
  function renderCompanions() {
    var nodes = allNodes();
    var cards = nodes.map(companionCard).join("");
    var listHtml = cards || emptyState("layers", "No companions configured", "Add a companion to expose a TCP endpoint or a BLE slot on this radio.", true);
    var bleOptions = '<option value="">None</option>' + nodes.map(function (n) {
      return '<option value="' + esc(n.id) + '"' + (S && S.ble_id === n.id ? " selected" : "") + ">" + esc(n.name || "Companion") + "</option>";
    }).join("");
    var bleName = "";
    nodes.forEach(function (n) { if (n.id === (S && S.ble_id)) bleName = n.ble_name || n.name || "Companion"; });
    var block = (S && S.port_block) || { min: 8101, max: 8199 };
    var action = '<button type="button" class="mc-btn mc-btn-primary" data-action="add-companion">' + icon("plus") + "Add companion</button>";
    $("view").innerHTML = pageHead("Companion manager", "Companions",
      "Create and configure the Companion nodes sharing this radio. Use a MeshCore client over TCP or BLE for contacts, channels and messages.",
      action) +
      renderAttention() +
      '<div class="mc-stack">' +
      '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">Configured companions</h2><p class="mc-panel-sub">' + nodes.length + " configured / TCP companions serve the MeshCore protocol on ports " + esc(block.min) + "-" + esc(block.max) + "</p></div></div>" +
      '<div class="companion-list">' + listHtml + "</div></section>" +
      '<section class="mc-panel"><div class="mc-panel-head"><div><h2 class="mc-panel-title">BLE companion</h2><p class="mc-panel-sub">Exactly one companion can be exposed over BLE, or none. Current selection: ' + esc(bleName || "none") + ".</p></div></div>" +
      '<form class="ble-form" data-form="save-ble"><div class="ble-row"><div class="mc-field"><label for="bleSel">Companion exposed via BLE</label><select id="bleSel">' + bleOptions + '</select></div><button type="submit" class="mc-btn mc-btn-primary">' + icon("save") + "Save BLE selection</button></div>" +
      '<p class="mc-field-help">BLE name is MeshCore-&lt;node name&gt;. Restart to apply a changed selection.</p></form></section>' +
      "</div>";
    hydrateIcons($("view"));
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
    renderCompanions();
    updateChrome();
  }
  function applyRoute(force) {
    ui.page = "companions";
    if (!S) return;
    if (location.hash !== "#/companions") {
      try { history.replaceState(null, "", "#/companions"); } catch (e) { location.hash = "#/companions"; }
    }
    renderCurrent(true);
  }
  function loadState(silent) {
    return api("/api/state").then(function (doc) {
      S = doc;
      return doc;
    });
  }
  function reloadState() {
    return loadState(false).then(function () {
      if (!appActive) return;
      renderCurrent(false);
    }).catch(function (err) {
      if (!(err && err.unauthorized)) toast((err && err.message) || "Could not refresh state", true);
    });
  }
  function stopPolling() {
    if (pollTimer) { pollTimer.stop(); pollTimer = null; }
  }
  function startPolling() {
    stopPolling();
    pollTimer = McmpyUI.poll(function () {
      if (!appActive) return;
      return loadState(true).then(function () {
        if (appActive && !isEditing()) renderCurrent(false);
      });
    }, 5000, {
      immediate: false,
      pauseHidden: true,
      onError: function (err) {
        if (!(err && err.unauthorized)) toast("Could not refresh state", true);
      }
    });
  }

  // -- mutations and dialogs -------------------------------------------------

  function markReboot(result, note) {
    var required = !!(result && (result.reboot_required || result.reboot));
    if (!required) return false;
    if (S && S.device) S.device.reboot_required = true;
    if (note && ui.rebootNotes.indexOf(note) < 0) ui.rebootNotes.push(note);
    updateChrome();
    return true;
  }
  function openCompanionDialog(comp) {
    var editing = !!comp;
    var nextPort = (S && S.port_block && S.port_block.next_free) || 0;
    var d = comp || { name: "", port: nextPort, admin: true, read_only: false, allow_secrets: true };
    var port = d.port != null ? d.port : 0;
    var block = (S && S.port_block) || { min: 8101, max: 8199 };
    if (!editing && !port) port = nextPort;
    var body = '<div class="mc-form-grid">' +
      '<div class="mc-field"><label for="dl_comp_name">Name</label><input id="dl_comp_name" maxlength="31" value="' + esc(d.name || "") + '" required></div>' +
      '<div class="mc-field"><label for="dl_comp_port">TCP port (0 = headless, else ' + block.min + "-" + block.max + ')</label><input id="dl_comp_port" type="number" min="0" max="' + block.max + '" value="' + esc(port) + '"></div>' +
      '<div class="mc-field mc-span-2"><label class="mc-switch-field"><input type="checkbox" id="dl_comp_admin"' + (d.admin !== false ? " checked" : "") + '><span class="mc-switch"></span><span class="mc-switch-copy"><strong>Admin session</strong><small>Companion clients may authenticate as admin.</small></span></label>' +
      '<label class="mc-switch-field"><input type="checkbox" id="dl_comp_ro"' + (d.read_only ? " checked" : "") + '><span class="mc-switch"></span><span class="mc-switch-copy"><strong>Read-only session</strong><small>Allowed clients are restricted to read-only commands.</small></span></label>' +
      '<label class="mc-switch-field"><input type="checkbox" id="dl_comp_secrets"' + (d.allow_secrets !== false ? " checked" : "") + '><span class="mc-switch"></span><span class="mc-switch-copy"><strong>Allow secrets</strong><small>Permit secret-bearing companion commands.</small></span></label></div>' +
      '</div>';
    McmpyUI.dialog({
      eyebrow: editing ? "Companion" : "New companion",
      title: editing ? "Edit companion" : "Add companion",
      subtitle: editing ? "Name changes apply live. Endpoint and role changes apply after a restart." : "A new chat identity and config are created on first boot. Use port 0 for a headless companion.",
      body: body,
      submitLabel: editing ? "Save companion" : "Add companion",
      onSubmit: async function (form) {
        var name = form.querySelector("#dl_comp_name").value.trim();
        if (!name) return "Enter a companion name.";
        var payload = {
          name: name,
          port: intValue(form.querySelector("#dl_comp_port").value, 0),
          admin: form.querySelector("#dl_comp_admin").checked,
          read_only: form.querySelector("#dl_comp_ro").checked,
          allow_secrets: form.querySelector("#dl_comp_secrets").checked
        };
        var url = editing ? "/api/companions/" + encodeURIComponent(d.id) : "/api/companions";
        var res = await api(url, payload);
        var note = editing ? "Companion endpoint or role changed. Restart needed." : "Companion added. Restart needed.";
        if (markReboot(res, note)) toast(editing && !res.reboot_required ? "Companion name saved" : (editing ? "Companion saved. Restart needed." : "Companion added. Restart needed."));
        else toast("Companion saved");
        await reloadState();
        return true;
      }
    });
  }
  function openBlePinDialog(node) {
    var body = '<div class="mc-field"><label for="dl_ble_pin">BLE PIN</label><input id="dl_ble_pin" type="number" min="0" max="999999" value="' + esc(node.ble_pin != null ? node.ble_pin : 0) + '"></div>';
    McmpyUI.dialog({
      eyebrow: "BLE pairing",
      title: "Set BLE PIN",
      subtitle: "Six-digit pairing PIN for " + (node.name || "Companion") + ". Use 0 for the default 123456. Applies live.",
      body: body,
      submitLabel: "Save PIN",
      onSubmit: async function (form) {
        var pin = intValue(form.querySelector("#dl_ble_pin").value, NaN);
        if (isNaN(pin) || pin < 0 || pin > 999999) return "Enter a PIN from 0 to 999999.";
        await api("/api/nodes/" + encodeURIComponent(node.id) + "/ble-pin", { pin: pin });
        toast("BLE PIN updated");
        await reloadState();
        return true;
      }
    });
  }
  function removeCompanionConfirm(node) {
    McmpyUI.confirm({
      eyebrow: "Companion",
      title: "Remove " + (node.name || "this companion") + "?",
      message: "This permanently erases the companion's saved node config directory, including its identity, contacts, channels and settings.",
      points: [
        "Its TCP or BLE endpoint stops immediately and connected clients disconnect.",
        "This cannot be undone.",
        "Restart the station to apply the changed topology."
      ],
      confirmLabel: "Remove and erase",
      danger: true
    }).then(function (ok) {
      if (!ok) return;
      api("/api/companions/" + encodeURIComponent(node.id), {}, "DELETE").then(function (res) {
        if (markReboot(res, "Companion removed and saved config erased. Restart needed.")) toast("Companion removed and erased. Restart needed.");
        else toast("Companion removed");
        return reloadState();
      }).catch(function (err) { toast(err.message, true); });
    });
  }
  function saveBleSelection(select) {
    var value = select ? select.value : "";
    api("/api/ble", { id: value || null }).then(function (res) {
      if (markReboot(res, "BLE companion selection changed. Restart needed.")) toast("BLE selection saved. Restart needed.");
      else toast("BLE selection unchanged");
      return reloadState();
    }).catch(function (err) { toast(err.message, true); });
  }
  function sendAdvert(nodeId, mode) {
    api("/api/nodes/" + encodeURIComponent(nodeId) + "/advert", { mode: mode }).then(function (doc) {
      toast(doc.success ? (mode === "zero" ? "Zero-hop advert sent" : "Flood advert sent") : "Advert send failed", !doc.success);
    }).catch(function (err) { toast(err.message, true); });
  }
  function handleAction(action, el) {
    if (!action) return;
    if (action === "add-companion") { openCompanionDialog(null); return; }
    if (action === "edit-companion") { openCompanionDialog(nodeById(el.getAttribute("data-id"))); return; }
    if (action === "remove-companion") {
      var comp = nodeById(el.getAttribute("data-id"));
      if (comp) removeCompanionConfirm(comp);
      return;
    }
    if (action === "ble-pin") {
      var bleNode = nodeById(el.getAttribute("data-id"));
      if (bleNode) openBlePinDialog(bleNode);
      return;
    }
    if (action === "send-advert") {
      sendAdvert(el.getAttribute("data-id"), el.getAttribute("data-mode") || "flood");
      return;
    }
    if (action === "reboot") { topbar.restart(); return; }
    toast("Unknown action: " + action, true);
  }
  function bindGlobalEvents() {
    nav = McmpyUI.nav({
      mount: "#mcNav",
      brand: {
        app: "Companions",
        subtitle: "Companion manager",
        href: "#/companions",
        ariaLabel: "mcmpy Companions home"
      },
      label: "Primary navigation",
      items: [
        { id: "companions", label: "Companions", href: "#/companions", icon: iconSvg("layers") }
      ]
    });
    topbar = McmpyUI.topbar({
      mount: "#mcTopbar",
      appName: "Companions",
      onSignOut: function () { if (auth) auth.signOut(); },
      restartPoints: function () {
        var points = ui.rebootNotes.length ? ui.rebootNotes.slice() : [];
        allNodes().forEach(function (n) { if (n.pending) points.push((n.name || "Companion") + " is waiting to load."); });
        if (!points.length) points.push("Saved companion or BLE changes apply after restart.");
        points.push("The app signs out while the station restarts.");
        points.push("Connected companion clients lose the device briefly.");
        return points;
      }
    });
    restartNotice = McmpyUI.restartNotice({
      topbar: topbar,
      onRestart: function () { topbar.restart(); }
    });
    document.addEventListener("click", function (event) {
      var target = event.target;
      if (!target || !target.closest) return;
      var copyBtn = target.closest("[data-copy]");
      if (copyBtn) {
        event.preventDefault();
        copyText(copyBtn.getAttribute("data-copy"), copyBtn.getAttribute("data-copy-label") || "Value");
        return;
      }
      var actionBtn = target.closest("[data-action]");
      if (actionBtn) {
        event.preventDefault();
        var action = actionBtn.getAttribute("data-action");
        handleAction(action, actionBtn);
        return;
      }
    });
    document.addEventListener("submit", function (event) {
      var form = event.target;
      if (!form || !form.getAttribute) return;
      if (form.getAttribute("data-form") === "save-ble") {
        event.preventDefault();
        saveBleSelection($("bleSel"));
      }
    });
    window.addEventListener("hashchange", function () { applyRoute(false); });
  }

  function onLeave() {
    appActive = false;
    stopPolling();
    S = null;
    ui.rebootNotes = [];
    $("view").innerHTML = "";
    if (restartNotice) restartNotice.hide();
  }

  function boot() {
    McmpyUI.enhance();
    bindGlobalEvents();
    auth = McmpyUI.authFlow({
      app: "#app",
      boot: { text: "Connecting to station" },
      errorText: "Could not reach the station",
      login: {
        brand: { app: "Companions" },
        eyebrow: "Protected station",
        title: "Sign in to continue",
        description: "Enter the shared web password configured in manager mode.",
        note: { label: "COMPANION MANAGER", text: "Companion endpoints, BLE and adverts. Day-to-day use belongs in a MeshCore client." }
      },
      onEnter: async function () {
        appActive = true;
        await loadState(false);
        hydrateIcons(document);
        applyRoute(true);
        startPolling();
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
