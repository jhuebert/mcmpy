(function () {
  "use strict";

  var S = null;
  var authRequired = false;
  var authenticated = false;
  var appActive = false;
  var rebooting = false;
  var pollTimer = null;
  var rebootTimers = [];
  var dialogSubmit = null;

  var local = { theme: "system" };
  var ui = { page: "companions", rebootNotes: [] };

  var ICONS = {
    layers: '<path d="m12 3 9 5-9 5-9-5 9-5Z"/><path d="m3 12 9 5 9-5M3 16l9 5 9-5"/>',
    database: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v7c0 1.7 3.6 3 8 3s8-1.3 8-3V5M4 12v7c0 1.7 3.6 3 8 3s8-1.3 8-3v-7"/>',
    power: '<path d="M12 3v9"/><path d="M6.3 6.3a8 8 0 1 0 11.4 0"/>',
    exit: '<path d="M10 4H5v16h5"/><path d="M14 8l4 4-4 4"/><path d="M18 12H9"/>',
    logout: '<path d="M10 4H5v16h5"/><path d="m15 8 4 4-4 4"/><path d="M19 12H9"/>',
    user: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
    shield: '<path d="M12 3 4.5 6v6c0 4.4 3 7.7 7.5 9 4.5-1.3 7.5-4.6 7.5-9V6L12 3Z"/><path d="m9 12 2 2 4-4"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    refresh: '<path d="M20 11a8 8 0 1 0-2.3 6.7"/><path d="M20 4v7h-7"/>',
    copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1"/>',
    check: '<path d="m5 12 4.5 4.5L19 7"/>',
    x: '<path d="M5 5l14 14M19 5 5 19"/>',
    "alert-triangle": '<path d="M12 3 2.5 20h19L12 3Z"/><path d="M12 9v5M12 17.2v.2"/>',
    "alert-circle": '<circle cx="12" cy="12" r="9"/><path d="M12 7v6M12 16.5v.2"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5v.2"/>',
    download: '<path d="M12 3v12"/><path d="m7 10 5 5 5-5"/><path d="M4 20h16"/>',
    upload: '<path d="M12 16V4"/><path d="m7 9 5-5 5 5"/><path d="M4 20h16"/>',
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
    var box = $("toasts");
    var el = document.createElement("div");
    el.className = "toast" + (isError ? " error" : "");
    el.innerHTML = icon(isError ? "alert-circle" : "check-circle") + "<span>" + esc(message) + "</span>";
    box.appendChild(el);
    hydrateIcons(el);
    setTimeout(function () {
      el.classList.add("out");
      setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 220);
    }, isError ? 4800 : 3200);
  }
  function shortPub(pub, n) {
    pub = String(pub || "");
    if (!pub) return "pending";
    var size = n || 12;
    return pub.length > size ? pub.slice(0, size) + "..." : pub;
  }
  function avatarFor(name, cls) {
    var text = String(name || "?").replace(/[^A-Za-z0-9]/g, "").slice(0, 2).toUpperCase() || "?";
    var tone = 0;
    for (var i = 0; i < String(name || "").length; i++) tone = (tone + String(name || "").charCodeAt(i)) % 4;
    return '<span class="avatar' + (cls ? " " + cls : "") + (tone ? " c" + (tone + 1) : "") + '">' + esc(text) + "</span>";
  }
  function badge(text, cls) {
    return '<span class="badge' + (cls ? " " + cls : "") + '">' + esc(text) + "</span>";
  }
  function copyText(text, label) {
    function done() { toast((label || "Copied") + " to clipboard"); }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(String(text || "")).then(done, function () { toast(String(text || ""), true); });
    } else {
      try {
        var ta = document.createElement("textarea");
        ta.value = String(text || "");
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        ta.remove();
        done();
      } catch (e) { toast(String(text || "")); }
    }
  }
  function intValue(value, fallback) {
    var num = parseInt(value, 10);
    return isNaN(num) ? fallback : num;
  }
  function downloadJson(doc, filename) {
    var blob = new Blob([JSON.stringify(doc, null, 2)], { type: "application/json" });
    var a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    setTimeout(function () { URL.revokeObjectURL(a.href); if (a.parentNode) a.parentNode.removeChild(a); }, 400);
  }
  function emptyState(iconName, title, text, compact) {
    return '<div class="empty-state' + (compact ? " compact" : "") + '"><div class="empty-icon">' + icon(iconName) + "</div><strong>" + esc(title) + "</strong>" + (text ? "<p>" + esc(text) + "</p>" : "") + "</div>";
  }
  function pageHead(eyebrow, title, description, actions) {
    return '<div class="page-head"><div><span class="eyebrow">' + esc(eyebrow) + "</span><h1>" + esc(title) + "</h1>" + (description ? "<p>" + esc(description) + "</p>" : "") + "</div>" + (actions ? '<div class="page-actions">' + actions + "</div>" : "") + "</div>";
  }

  // -- session and HTTP -------------------------------------------------------

  function api(path, body, method) {
    var verb = method || (body !== undefined && body !== null ? "POST" : "GET");
    var headers = { "Accept": "application/json" };
    var init = { method: verb, headers: headers, cache: "no-store", credentials: "same-origin" };
    if (verb !== "GET" && verb !== "HEAD") {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body === undefined || body === null ? {} : body);
    }
    return fetch(path, init).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (doc) {
        if (response.status === 401) {
          var err = new Error(doc.error || "Sign in required");
          err.unauthorized = true;
          handleUnauthorized(path.indexOf("/api/session") === 0 ? "" : "Session ended. Sign in again.");
          throw err;
        }
        if (!response.ok) {
          var error = new Error(doc.error || ("HTTP " + response.status));
          error.status = response.status;
          throw error;
        }
        return doc;
      });
    });
  }

  function clearAuthTimers() {
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
  }
  function hidePanels() {
    $("boot").hidden = true;
    $("login").hidden = true;
    $("app").hidden = true;
  }
  function showBoot() {
    hidePanels();
    var boot = $("boot");
    if (!boot.querySelector(".boot-mark")) {
      boot.innerHTML = '<div class="boot-mark" aria-hidden="true"><span></span><span></span><span></span><i></i></div><p>Connecting to station</p>';
    }
    boot.hidden = false;
    boot.classList.remove("is-done");
  }
  function showBootError(message) {
    hidePanels();
    var boot = $("boot");
    boot.hidden = false;
    boot.innerHTML = '<div class="boot-mark" aria-hidden="true"><span></span><span></span><span></span><i></i></div><p>' + esc(message) + '</p><button type="button" class="btn" id="bootRetry">Try again</button>';
    var retry = $("bootRetry");
    if (retry) retry.addEventListener("click", startSession);
  }
  function showLogin(message) {
    hidePanels();
    appActive = false;
    clearAuthTimers();
    var login = $("login");
    login.hidden = false;
    var err = $("loginError");
    if (message) {
      err.textContent = message;
      err.hidden = false;
    } else {
      err.hidden = true;
      err.textContent = "";
    }
    $("loginPassword").value = "";
    $("loginSubmit").disabled = false;
    $("loginSubmit").textContent = "Sign in";
    if (document.activeElement !== $("loginPassword")) {
      setTimeout(function () { try { $("loginPassword").focus(); } catch (e) {} }, 30);
    }
  }
  function handleUnauthorized(message) {
    if (!appActive && !$("login").hidden) return;
    authenticated = false;
    clearAuthTimers();
    closeDialog();
    $("app").hidden = true;
    $("view").innerHTML = "";
    showLogin(message || "Sign in required.");
  }
  function startSession() {
    showBoot();
    fetch("/api/session", { cache: "no-store", credentials: "same-origin" }).then(function (response) {
      if (!response.ok) throw new Error("HTTP " + response.status);
      return response.json();
    }).then(function (doc) {
      authRequired = !!doc.auth_required;
      authenticated = !!doc.authenticated;
      if (!authenticated) {
        showLogin("");
        return;
      }
      enterApp();
    }).catch(function () {
      showBootError("Could not reach the station.");
    });
  }
  function submitLogin(event) {
    event.preventDefault();
    var password = $("loginPassword").value;
    var err = $("loginError");
    if (!password) {
      err.textContent = "Enter the shared device password.";
      err.hidden = false;
      return;
    }
    var submit = $("loginSubmit");
    submit.disabled = true;
    submit.textContent = "Signing in...";
    err.hidden = true;
    fetch("/api/session", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      body: JSON.stringify({ password: password }),
      cache: "no-store",
      credentials: "same-origin"
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (doc) {
        if (!response.ok) throw new Error(doc.error || "Sign in failed");
        return doc;
      });
    }).then(function () {
      authRequired = true;
      authenticated = true;
      $("loginPassword").value = "";
      enterApp();
    }).catch(function (error) {
      submit.disabled = false;
      submit.textContent = "Sign in";
      err.textContent = error.message || "Sign in failed";
      err.hidden = false;
      $("loginPassword").select();
    });
  }
  function logout() {
    api("/api/session", null, "DELETE").catch(function () {}).then(function () {
      authenticated = false;
      $("app").hidden = true;
      $("view").innerHTML = "";
      clearAuthTimers();
      showLogin("");
    });
  }

  // -- theme -----------------------------------------------------------------

  function resolveTheme(pref) {
    if (pref === "system") {
      return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
    }
    return pref === "dark" ? "dark" : "light";
  }
  function applyTheme(pref) {
    pref = pref === "light" || pref === "dark" ? pref : "system";
    local.theme = pref;
    document.documentElement.setAttribute("data-theme-pref", pref);
    document.documentElement.setAttribute("data-theme", resolveTheme(pref));
    try { window.localStorage.setItem("mcmpy-companions:v1:theme", pref); } catch (e) {}
    Array.prototype.forEach.call(document.querySelectorAll("[data-theme-choice]"), function (btn) {
      btn.classList.toggle("active", btn.getAttribute("data-theme-choice") === pref);
    });
  }

  // -- dialogs ---------------------------------------------------------------

  function openDialog(html, onSubmit) {
    var dialog = $("appDialog");
    dialog.innerHTML = html;
    dialogSubmit = onSubmit || null;
    if (dialog.open) dialog.close();
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
    hydrateIcons(dialog);
    var first = dialog.querySelector("input, select, textarea, .btn.primary");
    if (first) setTimeout(function () { try { first.focus(); } catch (e) {} }, 30);
  }
  function closeDialog() {
    var dialog = $("appDialog");
    dialogSubmit = null;
    if (dialog.open && typeof dialog.close === "function") dialog.close();
    else dialog.removeAttribute("open");
  }
  function dialogError(message) {
    var box = $("appDialog").querySelector(".form-error");
    if (box) {
      box.textContent = message;
      box.hidden = false;
    } else {
      toast(message, true);
    }
  }
  function confirmDialog(options) {
    var points = options.points && options.points.length ? '<ul class="confirm-points">' + options.points.map(function (p) { return "<li>" + esc(p) + "</li>"; }).join("") + "</ul>" : "";
    var html = '<form class="dialog-form" method="dialog">' +
      '<div class="dialog-head"><div><span class="eyebrow">' + esc(options.eyebrow || "Confirm") + "</span><h2>" + esc(options.title || "Are you sure?") + "</h2>" +
      (options.message ? '<p class="dialog-copy">' + esc(options.message) + "</p>" : "") + "</div>" +
      '<button type="button" class="icon-btn" data-dialog-close aria-label="Close">' + icon("x") + "</button></div>" +
      (points ? '<div class="dialog-body">' + points + "</div>" : "") +
      '<div class="dialog-foot"><button type="button" class="btn" data-dialog-close>' + esc(options.cancelLabel || "Cancel") + "</button>" +
      '<button type="submit" class="btn ' + (options.danger ? "danger solid" : "primary") + '">' + esc(options.confirmLabel || "Continue") + "</button></div></form>";
    openDialog(html, function (event) {
      event.preventDefault();
      closeDialog();
      if (options.onConfirm) options.onConfirm();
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
      (n.errors || []).forEach(function (e) { out.push({ where: n.id + " " + e.where, error: e.error }); });
    });
    return out.slice(-16);
  }
  function setConnection(state, label) {
    var pill = $("connectionPill");
    pill.setAttribute("data-state", state);
    $("connectionLabel").textContent = label;
    var dot = $("sideConnDot");
    dot.className = "connection-dot" + (state === "live" ? " is-live" : state === "connecting" ? " is-connecting" : state === "stale" ? " is-stale" : " is-offline");
    $("sideConnLabel").textContent = label;
  }
  function crumbLabel() {
    return ui.page === "backup" ? "Backup" : "Companions";
  }
  function updateChrome() {
    if (!S) return;
    var dev = S.device || {};
    Array.prototype.forEach.call(document.querySelectorAll("[data-nav]"), function (el) {
      el.classList.toggle("active", el.getAttribute("data-nav") === ui.page);
    });
    var restart = $("restartBtn");
    if (restart) {
      restart.classList.toggle("needed", !!dev.reboot_required);
      $("restartLabel").textContent = dev.reboot_required ? "Restart needed" : "Restart";
    }
    var authOn = !!dev.webui_auth;
    $("logoutMenu").hidden = !(authRequired && authenticated && authOn);
    $("sideStationLabel").textContent = (allNodes().length ? allNodes().length + " companion" + (allNodes().length === 1 ? "" : "s") : "Companion manager");
    $("topbarCrumb").textContent = crumbLabel();
    document.title = "mcmpy Companions";
  }
  function attentionItems() {
    var dev = (S && S.device) || {};
    var items = [];
    if (dev.reboot_required) {
      items.push({ tone: "warn", icon: "power", title: "Restart needed", text: ui.rebootNotes.length ? ui.rebootNotes.join(" ") : "Saved companion, BLE or backup changes apply after a restart.", action: '<button type="button" class="btn sm" data-action="reboot">Restart station</button>' });
    }
    if (!dev.webui_auth) {
      items.push({ tone: "warn", icon: "lock", title: "Open access", text: "No shared web password is set. Anyone on this network can change companion settings. Set it in manager mode." });
    }
    var errors = errorsList();
    if (errors.length) {
      items.push({ tone: "danger", icon: "alert-triangle", title: errors.length + " recorded error" + (errors.length === 1 ? "" : "s"), text: errors[errors.length - 1].where + ": " + errors[errors.length - 1].error });
    }
    return items;
  }
  function renderAttention() {
    var items = attentionItems();
    if (!items.length) return "";
    return '<div class="attention-list">' + items.map(function (item) {
      return '<div class="attention-item ' + item.tone + '"><span class="attention-icon">' + icon(item.icon) + '</span><div class="attention-copy"><strong>' + esc(item.title) + "</strong> <span>" + esc(item.text) + "</span></div>" + (item.action || "") + "</div>";
    }).join("") + "</div>";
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
    var errHtml = errors.length ? '<div class="inline-note danger">' + icon("alert-triangle") + "<span>" + esc(errors[errors.length - 1].where + ": " + errors[errors.length - 1].error) + "</span></div>" : "";
    var disabled = n.live ? "" : " disabled";
    return '<article class="companion-card" data-companion="' + esc(n.id) + '">' +
      '<div class="companion-head">' + avatarFor(n.name || n.id, "lg") +
      '<div class="companion-title"><div class="companion-name"><strong>' + esc(n.name || n.id) + "</strong>" + badges.join("") + "</div>" +
      '<div class="companion-meta mono">' + esc(n.id + " / " + shortPub(n.pubkey, 24)) + "</div></div>" +
      (n.live ? '<div class="companion-head-actions"><button type="button" class="btn sm" data-action="edit-companion" data-id="' + esc(n.id) + '">' + icon("edit") + "Edit</button></div>" : "") +
      "</div>" +
      '<div class="companion-facts">' +
      "<div><span class=\"eyebrow\">Endpoint</span><strong>" + esc(endpoint) + "</strong></div>" +
      "<div><span class=\"eyebrow\">Identity</span><span class=\"mono\">" + esc(n.pubkey || "created on boot") + "</span></div>" +
      "<div><span class=\"eyebrow\">Status</span><span>" + esc(n.status || "") + "</span></div>" +
      "</div>" + errHtml +
      '<div class="companion-actions">' +
      '<button type="button" class="btn sm" data-action="send-advert" data-mode="zero" data-id="' + esc(n.id) + '"' + disabled + ">" + icon("radio") + "Zero-hop advert</button>" +
      '<button type="button" class="btn sm" data-action="send-advert" data-mode="flood" data-id="' + esc(n.id) + '"' + disabled + ">" + icon("radio") + "Flood advert</button>" +
      '<button type="button" class="btn sm" data-action="ble-pin" data-id="' + esc(n.id) + '"' + disabled + ">" + icon("key") + "BLE PIN</button>" +
      (n.pubkey ? '<button type="button" class="btn sm" data-copy="' + esc(n.pubkey) + '" data-copy-label="Public key">' + icon("copy") + "Copy key</button>" : "") +
      '<button type="button" class="btn sm danger" data-action="remove-companion" data-id="' + esc(n.id) + '">' + icon("trash") + "Remove</button>" +
      "</div></article>";
  }
  function renderCompanions() {
    var nodes = allNodes();
    var cards = nodes.map(companionCard).join("");
    var listHtml = cards || emptyState("layers", "No companions configured", "Add a companion to expose a TCP endpoint or a BLE slot on this radio.", true);
    var bleOptions = '<option value="">None</option>' + nodes.map(function (n) {
      return '<option value="' + esc(n.id) + '"' + (S && S.ble_id === n.id ? " selected" : "") + ">" + esc((n.name || n.id) + " (" + n.id + ")") + "</option>";
    }).join("");
    var bleName = "";
    nodes.forEach(function (n) { if (n.id === (S && S.ble_id)) bleName = n.ble_name || n.name; });
    var block = (S && S.port_block) || { min: 8101, max: 8199 };
    var action = '<button type="button" class="btn primary" data-action="add-companion">' + icon("plus") + "Add companion</button>";
    $("view").innerHTML = pageHead("Companion manager", "Companions",
      "Create and configure the Companion nodes sharing this radio. Use a MeshCore client over TCP or BLE for contacts, channels and messages.",
      action) +
      renderAttention() +
      '<div class="stack">' +
      '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">Configured companions</h2><p class="panel-sub">' + nodes.length + " configured / TCP companions serve the MeshCore protocol on ports " + esc(block.min) + "-" + esc(block.max) + "</p></div></div>" +
      '<div class="companion-list">' + listHtml + "</div></section>" +
      '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">BLE companion</h2><p class="panel-sub">Exactly one companion can be exposed over BLE, or none. Current selection: ' + esc(bleName || "none") + ".</p></div></div>" +
      '<form data-form="save-ble"><div class="ble-row"><div class="field"><label for="bleSel">Companion exposed via BLE</label><select id="bleSel">' + bleOptions + '</select><span class="hint">BLE name is MeshCore-&lt;node name&gt;. Restart to apply a changed selection.</span></div><button type="submit" class="btn primary">' + icon("save") + "Save BLE selection</button></div></form></section>" +
      "</div>";
    hydrateIcons($("view"));
  }
  function renderBackup() {
    var pending = !!(S && S.device && S.device.reboot_required);
    var action = '<button type="button" class="btn" data-action="download-backup">' + icon("download") + "Download backup</button>";
    $("view").innerHTML = pageHead("App data", "Backup",
      "Export or restore the companion manager state: configured companion entries, ports, roles and BLE selection.",
      action) +
      renderAttention() +
      '<div class="stack">' +
      '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">Companions state backup</h2><p class="panel-sub">Download a JSON document or import one on this app. Changes apply after a restart.</p></div>' + icon("database") + "</div>" +
      '<div class="backup-actions">' +
      '<button type="button" class="btn primary" data-action="download-backup">' + icon("download") + "Download backup</button>" +
      '<label class="btn file-btn">' + icon("upload") + 'Import backup<input id="backupFile" type="file" accept="application/json,.json"></label>' +
      '</div><p class="panel-sub" id="backupHint" style="margin-top:12px">' + (pending ? "Backup imported. Restart the station to apply it." : "Backups restore on import after a restart.") + "</p></section>" +
      '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">What is in this backup</h2></div></div>' +
      '<div class="info-panel"><p>Companion entries with names, TCP ports, admin/read-only/secrets flags, the next companion id and the BLE companion selection.</p></div></section>' +
      '<section class="panel"><div class="panel-head"><div><h2 class="panel-title">What stays on the device</h2></div></div>' +
      '<div class="info-panel"><p>Node identities, private keys, contacts, channels and node settings live in each companion config directory under /config/apps/companions/. The shared web password is managed in manager mode.</p></div></section>' +
      "</div>";
    hydrateIcons($("view"));
  }
  function isEditing() {
    var dialog = $("appDialog");
    if (dialog && dialog.open) return true;
    var active = document.activeElement;
    if (active && active.closest && active.closest("#view")) {
      if (/INPUT|TEXTAREA|SELECT/.test(active.tagName)) return true;
    }
    return false;
  }
  function renderCurrent(force) {
    if (!S) return;
    if (!force && isEditing()) return;
    if (ui.page === "backup") renderBackup();
    else renderCompanions();
    updateChrome();
  }
  function applyRoute(force) {
    var parts = String(location.hash || "").replace(/^#\/?/, "").split("?")[0].split("/").filter(function (p) { return p !== ""; });
    var target = parts[0] || "companions";
    if (target !== "companions" && target !== "backup") target = "companions";
    if (ui.page !== target && !force) ui.rebootNotes = [];
    ui.page = target;
    if (!S) return;
    var dest = "#/" + target;
    if (location.hash !== dest) {
      try { history.replaceState(null, "", dest); } catch (e) { location.hash = dest; }
    }
    renderCurrent(true);
  }
  function navigate(hash) {
    if (location.hash === hash) applyRoute(true);
    else location.hash = hash;
  }
  function loadState(silent) {
    return api("/api/state").then(function (doc) {
      S = doc;
      setConnection("live", "Live");
      return doc;
    }).catch(function (err) {
      if (!err.unauthorized && !silent) setConnection("offline", "Offline");
      throw err;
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
  function startPolling() {
    clearAuthTimers();
    pollTimer = setInterval(function () {
      if (!appActive || document.hidden || rebooting) return;
      loadState(true).then(function () {
        if (appActive && !isEditing()) renderCurrent(false);
      }).catch(function (err) {
        if (!(err && err.unauthorized)) setConnection("stale", "Reconnecting");
      });
    }, 5000);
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
    var html = '<form class="dialog-form" method="dialog">' +
      '<div class="dialog-head"><div><span class="eyebrow">' + (editing ? "Companion " + esc(d.id) : "New companion") + "</span><h2>" + (editing ? "Edit companion" : "Add companion") + "</h2>" +
      '<p class="dialog-copy">' + (editing ? "Name changes apply live. Endpoint and role changes apply after a restart." : "A new chat identity and config are created on first boot. Use port 0 for a headless companion.") + "</p></div>" +
      '<button type="button" class="icon-btn" data-dialog-close aria-label="Close">' + icon("x") + "</button></div>" +
      '<div class="dialog-body"><p class="form-error" role="alert" hidden></p><div class="form-grid">' +
      '<div class="field"><label for="dl_comp_name">Name</label><input id="dl_comp_name" maxlength="31" value="' + esc(d.name || "") + '" required></div>' +
      '<div class="field"><label for="dl_comp_port">TCP port (0 = headless, else ' + block.min + "-" + block.max + ')</label><input id="dl_comp_port" type="number" min="0" max="' + block.max + '" value="' + esc(port) + '"></div>' +
      '<div class="field span-2"><label class="switch-field"><input type="checkbox" id="dl_comp_admin"' + (d.admin !== false ? " checked" : "") + '><span class="switch"></span><span class="switch-copy"><strong>Admin session</strong><small>Companion clients may authenticate as admin.</small></span></label>' +
      '<label class="switch-field"><input type="checkbox" id="dl_comp_ro"' + (d.read_only ? " checked" : "") + '><span class="switch"></span><span class="switch-copy"><strong>Read-only session</strong><small>Allowed clients are restricted to read-only commands.</small></span></label>' +
      '<label class="switch-field"><input type="checkbox" id="dl_comp_secrets"' + (d.allow_secrets !== false ? " checked" : "") + '><span class="switch"></span><span class="switch-copy"><strong>Allow secrets</strong><small>Permit secret-bearing companion commands.</small></span></label></div>' +
      '</div></div><div class="dialog-foot"><button type="button" class="btn" data-dialog-close>Cancel</button><button type="submit" class="btn primary">' + (editing ? "Save companion" : "Add companion") + "</button></div></form>";
    openDialog(html, function (event) {
      event.preventDefault();
      var name = $("dl_comp_name").value.trim();
      if (!name) { dialogError("Enter a companion name."); return; }
      var body = {
        name: name,
        port: intValue($("dl_comp_port").value, 0),
        admin: $("dl_comp_admin").checked,
        read_only: $("dl_comp_ro").checked,
        allow_secrets: $("dl_comp_secrets").checked
      };
      var url = editing ? "/api/companions/" + encodeURIComponent(d.id) : "/api/companions";
      api(url, body).then(function (res) {
        closeDialog();
        var note = editing ? "Companion endpoint or role changed. Restart needed." : "Companion added. Restart needed.";
        if (markReboot(res, note)) toast(editing && !res.reboot_required ? "Companion name saved" : (editing ? "Companion saved. Restart needed." : "Companion added. Restart needed."));
        else toast("Companion saved");
        return reloadState();
      }).catch(function (err) { dialogError(err.message); });
    });
  }
  function openBlePinDialog(node) {
    var html = '<form class="dialog-form" method="dialog">' +
      '<div class="dialog-head"><div><span class="eyebrow">BLE pairing</span><h2>Set BLE PIN</h2>' +
      '<p class="dialog-copy">Six-digit pairing PIN for ' + esc(node.name || node.id) + ". Use 0 for the default 123456. Applies live.</p></div>" +
      '<button type="button" class="icon-btn" data-dialog-close aria-label="Close">' + icon("x") + "</button></div>" +
      '<div class="dialog-body"><p class="form-error" role="alert" hidden></p><div class="field"><label for="dl_ble_pin">BLE PIN</label><input id="dl_ble_pin" type="number" min="0" max="999999" value="' + esc(node.ble_pin != null ? node.ble_pin : 0) + '"></div></div>' +
      '<div class="dialog-foot"><button type="button" class="btn" data-dialog-close>Cancel</button><button type="submit" class="btn primary">Save PIN</button></div></form>';
    openDialog(html, function (event) {
      event.preventDefault();
      var pin = intValue($("dl_ble_pin").value, NaN);
      if (isNaN(pin) || pin < 0 || pin > 999999) { dialogError("Enter a PIN from 0 to 999999."); return; }
      api("/api/nodes/" + encodeURIComponent(node.id) + "/ble-pin", { pin: pin }).then(function () {
        closeDialog();
        toast("BLE PIN updated");
        return reloadState();
      }).catch(function (err) { dialogError(err.message); });
    });
  }
  function removeCompanionConfirm(node) {
    confirmDialog({
      eyebrow: "Companion",
      title: "Remove " + (node.name || node.id) + "?",
      message: "This permanently erases the companion's saved node config directory, including its identity, contacts, channels and settings.",
      points: [
        "Its TCP or BLE endpoint stops immediately and connected clients disconnect.",
        "This cannot be undone.",
        "Restart the station to apply the changed topology."
      ],
      confirmLabel: "Remove and erase",
      danger: true,
      onConfirm: function () {
        api("/api/companions/" + encodeURIComponent(node.id), {}, "DELETE").then(function (res) {
          if (markReboot(res, "Companion removed and saved config erased. Restart needed.")) toast("Companion removed and erased. Restart needed.");
          else toast("Companion removed");
          return reloadState();
        }).catch(function (err) { toast(err.message, true); });
      }
    });
  }
  function openRebootDialog() {
    var points = ui.rebootNotes.length ? ui.rebootNotes.slice() : [];
    allNodes().forEach(function (n) { if (n.pending) points.push((n.name || n.id) + " is waiting to load."); });
    if (!points.length) points.push("Saved companion, BLE or backup changes apply after restart.");
    points.push("The app signs out while the station restarts.");
    points.push("Connected companion clients lose the device briefly.");
    confirmDialog({
      eyebrow: "Station restart",
      title: "Restart the station now?",
      message: "Restarting applies pending changes and briefly interrupts radio service.",
      points: points,
      confirmLabel: "Restart station",
      onConfirm: doReboot
    });
  }
  function showRebootOverlay(eyebrow, title, message) {
    $("rebootEyebrow").textContent = eyebrow;
    $("rebootTitle").textContent = title;
    $("rebootMessage").textContent = message;
    $("rebootOverlay").hidden = false;
  }
  function stopRebootTimers() {
    rebootTimers.forEach(function (t) { clearTimeout(t); });
    rebootTimers = [];
  }
  function finishReboot(needsLogin) {
    rebooting = false;
    stopRebootTimers();
    $("rebootOverlay").hidden = true;
    ui.rebootNotes = [];
    S = null;
    if (needsLogin) {
      authenticated = false;
      showLogin("Station restarted. Sign in again.");
    } else {
      showBoot();
      startSession();
    }
  }
  function doReboot() {
    if (rebooting) return;
    var oldBoot = (S && S.device && S.device.boot_id) || "";
    var oldUptime = Number((S && S.device && S.device.uptime_s) || 0);
    rebooting = true;
    closeDialog();
    clearAuthTimers();
    showRebootOverlay("Station restart", "Restarting the station", "Waiting for the station to come back online. Keep this page open.");
    api("/api/reboot", {}, "POST").catch(function () {}).then(function () {
      rebootTimers.push(setTimeout(rebootPoll, 2200));
      function rebootPoll() {
        fetch("/api/state", { cache: "no-store", credentials: "same-origin" }).then(function (response) {
          if (response.status === 401) {
            return fetch("/api/session", { cache: "no-store", credentials: "same-origin" }).then(function (sr) {
              if (!sr.ok) throw new Error("HTTP " + sr.status);
              return sr.json().then(function (doc) { finishReboot(!!doc.auth_required); });
            });
          }
          if (!response.ok) throw new Error("HTTP " + response.status);
          return response.json().then(function (doc) {
            var dev = doc.device || {};
            var bootChanged = dev.boot_id && oldBoot && dev.boot_id !== oldBoot;
            var uptimeReset = dev.uptime_s != null && oldUptime > 0 && Number(dev.uptime_s) < oldUptime - 1;
            if (bootChanged || uptimeReset) {
              finishReboot(false);
            } else {
              throw new Error("still running old boot");
            }
          });
        }).catch(function () {
          if (!rebooting) return;
          rebootPoll.attempts = (rebootPoll.attempts || 0) + 1;
          if (rebootPoll.attempts < 60) {
            rebootTimers.push(setTimeout(rebootPoll, 1600));
          } else {
            rebooting = false;
            showRebootOverlay("Station offline", "The station did not return", "Check that the device has power and that this browser is on the same network, then reload the page.");
          }
        });
      }
    });
  }
  function doManagerReboot() {
    confirmDialog({
      eyebrow: "Manager mode",
      title: "Return to manager mode?",
      message: "The station will restart and this app will stop serving until you activate an app again.",
      points: ["Shared WiFi and password settings live in manager mode.", "This browser tab will disconnect from the console."],
      confirmLabel: "Return to manager",
      danger: true,
      onConfirm: function () {
        clearAuthTimers();
        showRebootOverlay("Manager mode", "Restarting into manager mode", "This app will stop serving. Connect to the device setup AP at http://192.168.4.1/.");
        api("/api/manager", {}, "POST").then(function () {
          setTimeout(function () {
            if (!$("rebootOverlay").hidden) {
              $("rebootTitle").textContent = "Manager mode starting";
              $("rebootMessage").textContent = "This app has stopped. Connect to the device setup AP at http://192.168.4.1/.";
            }
          }, 1400);
        }).catch(function (err) {
          $("rebootOverlay").hidden = true;
          toast(err.message || "Could not request manager mode", true);
          startSession();
        });
      }
    });
  }
  function downloadBackup() {
    api("/api/backup").then(function (doc) {
      downloadJson(doc, "mcmpy-companions-backup.json");
      var hint = $("backupHint");
      if (hint) hint.textContent = "Backup downloaded.";
      toast("Backup downloaded");
    }).catch(function (err) { toast(err.message, true); });
  }
  function handleBackupFile(file) {
    if (!file) return;
    var reader = new FileReader();
    reader.onload = function () {
      var doc;
      try { doc = JSON.parse(String(reader.result || "")); }
      catch (e) { toast("Invalid backup file", true); return; }
      confirmDialog({
        eyebrow: "Backup",
        title: "Import this backup?",
        message: "Imported companion entries and BLE selection replace the current manager state after a restart.",
        points: ["Existing node config directories stay on the device.", "Removing an imported companion later erases its config directory.", "Restart the station to apply the import."],
        confirmLabel: "Import backup",
        onConfirm: function () {
          api("/api/backup/import", doc).then(function (res) {
            markReboot(res, "Backup imported. Restart needed.");
            toast("Backup imported. Restart needed.");
            return reloadState();
          }).catch(function (err) { toast(err.message, true); });
        }
      });
    };
    reader.readAsText(file);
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
  function closeAccountMenu() {
    var menu = $("accountMenu");
    if (menu) menu.open = false;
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
    if (action === "download-backup") { downloadBackup(); return; }
    if (action === "reboot") { openRebootDialog(); return; }
    if (action === "manager") { doManagerReboot(); return; }
    if (action === "logout") { logout(); return; }
    toast("Unknown action: " + action, true);
  }
  function bindGlobalEvents() {
    $("loginForm").addEventListener("submit", submitLogin);
    var reveal = $("loginReveal");
    reveal.innerHTML = iconSvg("eye");
    reveal.addEventListener("click", function () {
      var input = $("loginPassword");
      var show = input.type === "password";
      input.type = show ? "text" : "password";
      reveal.innerHTML = iconSvg(show ? "eye-off" : "eye");
      reveal.setAttribute("aria-pressed", show ? "true" : "false");
      reveal.setAttribute("aria-label", show ? "Hide password" : "Show password");
      input.focus();
    });
    $("restartBtn").addEventListener("click", openRebootDialog);
    $("appDialog").addEventListener("submit", function (event) {
      event.preventDefault();
      if (dialogSubmit) dialogSubmit(event, event.target);
    });
    $("appDialog").addEventListener("click", function (event) {
      if (event.target && event.target.closest && event.target.closest("[data-dialog-close]")) closeDialog();
      else if (event.target === $("appDialog")) closeDialog();
    });
    $("appDialog").addEventListener("close", function () { dialogSubmit = null; });
    $("appDialog").addEventListener("cancel", function () { dialogSubmit = null; });

    document.addEventListener("click", function (event) {
      var target = event.target;
      if (!target || !target.closest) return;
      var themeBtn = target.closest("[data-theme-choice]");
      if (themeBtn) {
        applyTheme(themeBtn.getAttribute("data-theme-choice"));
        closeAccountMenu();
        return;
      }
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
        closeAccountMenu();
        return;
      }
      if ($("accountMenu") && $("accountMenu").open && !$("accountMenu").contains(target)) closeAccountMenu();
    });
    document.addEventListener("submit", function (event) {
      var form = event.target;
      if (!form || !form.getAttribute) return;
      if (form.closest && form.closest("#appDialog")) return;
      if (form.getAttribute("data-form") === "save-ble") {
        event.preventDefault();
        saveBleSelection($("bleSel"));
      }
    });
    document.addEventListener("change", function (event) {
      var t = event.target;
      if (!t || !t.id) return;
      if (t.id === "backupFile") {
        var file = t.files && t.files[0];
        handleBackupFile(file);
        t.value = "";
      }
    });
    window.addEventListener("hashchange", function () { applyRoute(false); });
    document.addEventListener("visibilitychange", function () {
      if (document.hidden || !appActive || rebooting) return;
      loadState(true).then(function () {
        if (!isEditing()) renderCurrent(false);
      }).catch(function () {});
    });
    if (window.matchMedia) {
      var media = window.matchMedia("(prefers-color-scheme: dark)");
      var onMedia = function () { if (local.theme === "system") applyTheme("system"); };
      if (media.addEventListener) media.addEventListener("change", onMedia);
      else if (media.addListener) media.addListener(onMedia);
    }
  }

  function enterApp() {
    loadState(false).then(function () {
      applyTheme(local.theme || "system");
      $("login").hidden = true;
      $("app").hidden = false;
      appActive = true;
      hydrateIcons(document);
      applyRoute(true);
      startPolling();
      setTimeout(function () {
        var boot = $("boot");
        if (boot) boot.classList.add("is-done");
        setTimeout(function () { if (boot) boot.hidden = true; }, 220);
      }, 30);
    }).catch(function (err) {
      if (err && err.unauthorized) return;
      showBootError("Could not load station state.");
    });
  }

  bindGlobalEvents();
  applyTheme("system");
  startSession();
})();