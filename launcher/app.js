(function () {
  "use strict";

  var $ = function (id) { return document.getElementById(id); };
  var state = null;
  var loading = false;
  var activeView = "apps";
  var nav = null;
  var topbar = null;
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

  function appUrl(port) {
    var proto = window.location.protocol || "http:";
    var defaultPort = proto === "https:" ? 443 : 80;
    var num = Number(port);
    var suffix = num && num !== defaultPort ? ":" + num : "";
    return proto + "//" + (window.location.hostname || "localhost") + suffix + "/";
  }

  function stationFact(label, value, detail) {
    return '<div class="station-fact"><span>' + esc(label) + '</span><strong>' + esc(value || "n/a") + '</strong>' +
      (detail ? '<small>' + esc(detail) + '</small>' : '') + '</div>';
  }

  function wifiLabel(wifi) {
    var sta = wifi.sta || {};
    var ap = wifi.ap || {};
    if (sta.connected && sta.ip) return { value: sta.ip, detail: "Station" };
    if (ap.active && ap.ip) return { value: ap.ip, detail: "Setup AP" };
    if (wifi.mode && wifi.mode !== "off" && wifi.mode !== "unavailable") {
      return { value: wifi.mode, detail: wifi.fallback ? "Fallback AP" : "" };
    }
    return { value: "Off", detail: "" };
  }

  function renderStation(s) {
    var device = s.device || {};
    var wifi = s.wifi || {};
    var wifiState = wifiLabel(wifi);
    var board = device.board_name || device.board || "Unknown board";
    var version = device.version ? "mcmpy " + device.version : "mcmpy";
    $("stationVersion").textContent = version;
    $("stationSummary").innerHTML =
      stationFact("Board", board, device.mcu || device.board || "") +
      stationFact("Firmware", version, "API " + (device.api_version != null ? device.api_version : "?")) +
      stationFact("Uptime", McmpyUI.format.uptime(device.uptime_s), device.reset_cause || "") +
      stationFact("WiFi", wifiState.value, wifiState.detail);
    if ($("sideVersion")) $("sideVersion").textContent = device.version ? "v" + device.version : "-";
  }

  function appCard(app) {
    var name = app.name || app.id || "Application";
    var initial = name.slice(0, 1).toUpperCase();
    var description = app.description || "No description.";
    var meta = app.version ? "v" + app.version : "";
    if (app.port) {
      meta += (meta ? " · " : "") + "Port " + app.port;
      return '<a class="launcher-card" href="' + esc(appUrl(app.port)) + '" data-app="' + esc(app.id) + '">' +
        '<div class="launcher-card-head"><div class="launcher-icon">' + esc(initial) + '</div>' +
        '<div class="launcher-title"><h3>' + esc(name) + '</h3><div class="launcher-meta">' + esc(meta) + '</div></div></div>' +
        '<p class="launcher-desc">' + esc(description) + '</p>' +
        '<div class="launcher-foot"><span class="mc-badge mc-badge-ok">Web UI</span><span class="launcher-open-label">Open</span></div></a>';
    }
    meta += (meta ? " · " : "") + "No web interface";
    return '<article class="launcher-card headless" data-app="' + esc(app.id) + '">' +
      '<div class="launcher-card-head"><div class="launcher-icon">' + esc(initial) + '</div>' +
      '<div class="launcher-title"><h3>' + esc(name) + '</h3><div class="launcher-meta">' + esc(meta) + '</div></div></div>' +
      '<p class="launcher-desc">' + esc(description) + '</p>' +
      '<div class="launcher-foot"><span class="mc-badge">Headless</span><span class="launcher-open-label mc-muted">No web UI</span></div></article>';
  }

  function updateViewCopy() {
    var apps = (state && state.apps) || [];
    if (activeView === "station") {
      $("viewEyebrow").textContent = "Device overview";
      $("viewTitle").textContent = "Station";
      $("viewSubtitle").textContent = "Read-only board, firmware and network summary.";
      return;
    }
    $("viewEyebrow").textContent = "Station home";
    $("viewTitle").textContent = "Applications";
    if (!apps.length) {
      $("viewSubtitle").textContent = "No applications running on this station.";
    } else {
      var count = apps.length === 1 ? "1 application" : apps.length + " applications";
      $("viewSubtitle").textContent = count + " running on this station. Open one to continue.";
    }
  }

  function showView(name) {
    activeView = name === "station" ? "station" : "apps";
    $("viewApps").hidden = activeView !== "apps";
    $("viewStation").hidden = activeView !== "station";
    if (nav) nav.setActive(activeView);
    updateViewCopy();
  }

  function render(s) {
    state = s;
    var apps = s.apps || [];
    renderStation(s);
    if (nav) nav.setBadge("apps", apps.length, { hidden: !apps.length, muted: true });
    if (!apps.length) {
      $("appsGrid").innerHTML = '<div class="mc-empty-state"><div class="mc-empty-icon">' + McmpyUI.icon("apps") + '</div>' +
        '<h3>No applications running</h3><p>Use Return to manager to enable an application or check boot errors.</p>' +
        '<button type="button" class="mc-btn" data-action="manager">Return to manager</button></div>';
    } else {
      $("appsGrid").innerHTML = apps.map(appCard).join("");
    }
    updateViewCopy();
  }

  async function loadState() {
    if (loading) return;
    loading = true;
    $("refreshBtn").disabled = true;
    try {
      var doc = await McmpyUI.request("/api/state");
      render(doc);
      notice("");
    } catch (err) {
      if (!err || !err.unauthorized) notice((err && err.message) || "Could not load the station launcher");
    } finally {
      loading = false;
      $("refreshBtn").disabled = false;
    }
  }

  function onLeave() {
    state = null;
    loading = false;
    activeView = "apps";
    if ($("appsGrid")) $("appsGrid").innerHTML = "";
    if ($("stationSummary")) $("stationSummary").innerHTML = "";
    if ($("stationVersion")) $("stationVersion").textContent = "-";
    if ($("sideVersion")) $("sideVersion").textContent = "-";
    notice("");
    showView("apps");
  }

  function boot() {
    McmpyUI.enhance();
    nav = McmpyUI.nav({
      mount: "#mcNav",
      brand: { app: "Launcher", subtitle: "Station home" },
      label: "Station navigation",
      active: "apps",
      items: [
        { id: "apps", label: "Applications", icon: McmpyUI.icon("apps"), badge: "0", badgeHidden: true, badgeMuted: true },
        { id: "station", label: "Station", icon: McmpyUI.icon("system") }
      ],
      onSelect: function (item) { if (item && item.id) showView(item.id); },
      footer: function (footer) {
        footer.innerHTML = '<div class="row"><span>Firmware</span><b id="sideVersion">-</b></div>';
      }
    });
    topbar = McmpyUI.topbar({
      mount: "#mcTopbar",
      appName: "Launcher",
      showLauncher: false,
      onSignOut: function () { if (auth) auth.signOut(); },
      managerMessage: "The station will restart into manager mode. Launcher and enabled apps stop serving while manager is active.",
      managerPoints: [
        "Manager owns files, apps, WiFi and radio settings.",
        "This browser tab redirects to manager mode once the device is back."
      ],
      restartMessage: "Restarting restarts the launcher and every enabled app.",
      restartPoints: [
        "The launcher and enabled apps restart after the reboot.",
        "Connected devices lose the station briefly."
      ]
    });
    auth = McmpyUI.authFlow({
      app: "#appShell",
      boot: { text: "Loading station launcher" },
      enterText: "Loading station",
      errorText: "Could not reach the station",
      login: {
        brand: { app: "Launcher" },
        eyebrow: "Station home",
        title: "Sign in to continue",
        description: "Enter the shared web password configured in manager mode.",
        note: { label: "STATION HOME", text: "Running applications on this station, served entirely by the device." }
      },
      onEnter: async function () {
        showView("apps");
        await loadState();
      },
      onLeave: onLeave,
      onSession: function (session) {
        if (topbar) topbar.setSignOutVisible(!!(session && session.auth_required));
      }
    });
    auth.start();
  }

  $("refreshBtn").addEventListener("click", function () { loadState(); });
  $("appsGrid").addEventListener("click", function (event) {
    var emptyManager = event.target && event.target.closest ? event.target.closest("[data-action='manager']") : null;
    if (emptyManager && topbar) topbar.manager();
  });
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible" && auth && auth.isAuthenticated()) loadState();
  });

  boot();
})();
