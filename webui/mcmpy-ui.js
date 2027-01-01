/* Shared mcmpy browser helpers. Optional, explicit, and free of automatic startup side effects. */
(function () {
  "use strict";

  var THEME_KEY = "mcmpy:webui:theme";
  var config = {
    sessionPath: "/api/session",
    managerPath: "/api/manager",
    rebootPath: "/api/reboot",
    iconsPath: "/mcmpy-icons.svg",
    managerPort: 80,
    launcherPort: 80,
    managerRedirectMs: 7000
  };
  var THEME_ORDER = ["system", "light", "dark"];
  var THEME_LABELS = { system: "Auto", light: "Day", dark: "Night" };
  var unauthorizedHandler = null;
  var themeListeners = [];
  var themeMedia = null;
  var themeReady = false;
  var enhanced = false;
  var toastStack = null;

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (ch) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch];
    });
  }

  function configure(options) {
    options = options || {};
    for (var key in options) {
      if (Object.prototype.hasOwnProperty.call(options, key) && key in config) {
        config[key] = typeof config[key] === "number" ? Number(options[key]) : String(options[key]);
      }
    }
    return api;
  }

  function request(path, options) {
    options = options || {};
    var method = String(options.method || "GET").toUpperCase();
    var headers = { "Accept": "application/json" };
    var custom = options.headers || {};
    for (var key in custom) {
      if (Object.prototype.hasOwnProperty.call(custom, key)) headers[key] = custom[key];
    }
    var init = {
      method: method,
      headers: headers,
      credentials: "same-origin",
      cache: options.cache === undefined ? "no-store" : options.cache
    };
    if (options.signal) init.signal = options.signal;
    if (method !== "GET" && method !== "HEAD") {
      if (!headers["Content-Type"] && !headers["content-type"]) {
        headers["Content-Type"] = "application/json";
      }
      init.body = options.raw === true
        ? (options.body == null ? "" : options.body)
        : JSON.stringify(options.body === undefined || options.body === null ? {} : options.body);
    }
    var timer = null;
    var controller = null;
    if (options.timeout && window.AbortController) {
      controller = new AbortController();
      if (init.signal) {
        init.signal.addEventListener("abort", function () { controller.abort(); });
      } else {
        init.signal = controller.signal;
      }
      timer = window.setTimeout(function () { controller.abort(); }, options.timeout);
    }
    function clearTimer() {
      if (timer !== null) {
        window.clearTimeout(timer);
        timer = null;
      }
    }
    function parseResponse(response) {
      if (options.responseType === "text") {
        return response.text().then(function (text) {
          if (!response.ok) throw makeError(text || ("Request failed (" + response.status + ")"), response, {});
          return text;
        });
      }
      if (options.responseType === "blob") {
        return response.blob().then(function (blob) {
          if (!response.ok) throw makeError("Request failed (" + response.status + ")", response, {});
          return blob;
        });
      }
      return response.text().then(function (text) {
        var doc = {};
        if (text) {
          try { doc = JSON.parse(text); } catch (e) { doc = { error: text }; }
        }
        if (!response.ok) throw makeError(doc, response, doc);
        return doc;
      });
    }
    function makeError(doc, response, parsed) {
      var message = typeof doc === "string" ? doc : (doc.error || ("Request failed (" + response.status + ")"));
      var error = new Error(message);
      error.status = response.status;
      error.doc = parsed || {};
      if (response.status === 401 && path !== config.sessionPath && !options.allowUnauthorized) {
        error.unauthorized = true;
        var handler = options.onUnauthorized || unauthorizedHandler;
        if (handler) handler(error);
      }
      return error;
    }
    return fetch(path, init).then(function (response) {
      return parseResponse(response);
    }).then(function (doc) {
      clearTimer();
      return doc;
    }, function (error) {
      clearTimer();
      if (error && error.name === "AbortError" && options.timeout) {
        var timeoutError = new Error("Request timed out");
        timeoutError.timeout = true;
        throw timeoutError;
      }
      throw error;
    });
  }

  function session() {
    return request(config.sessionPath, { allowUnauthorized: true });
  }

  function login(password) {
    return request(config.sessionPath, {
      method: "POST",
      body: { password: password },
      allowUnauthorized: true
    });
  }

  function logout() {
    return request(config.sessionPath, { method: "DELETE", allowUnauthorized: true });
  }

  function managerMode() {
    return request(config.managerPath, { method: "POST", body: {} });
  }

  function reboot() {
    return request(config.rebootPath, { method: "POST", body: {} });
  }

  function setUnauthorizedHandler(fn) {
    unauthorizedHandler = fn || null;
  }

  function readTheme() {
    var pref = "system";
    try { pref = window.localStorage.getItem(THEME_KEY) || "system"; } catch (e) {}
    if (pref !== "light" && pref !== "dark" && pref !== "system") pref = "system";
    return pref;
  }

  function resolveTheme(pref) {
    if (pref !== "light" && pref !== "dark" && pref !== "system") pref = "system";
    var dark = pref === "dark" || (
      pref === "system" && themeMedia && themeMedia.matches
    );
    return dark ? "dark" : "light";
  }

  function notifyTheme(pref, resolved) {
    for (var i = 0; i < themeListeners.length; i++) {
      try { themeListeners[i](pref, resolved); } catch (e) {}
    }
  }

  function nextTheme(pref) {
    var idx = THEME_ORDER.indexOf(pref);
    if (idx < 0) idx = 0;
    return THEME_ORDER[(idx + 1) % THEME_ORDER.length];
  }

  function themeIcon(pref) {
    if (pref === "dark") return "moon";
    if (pref === "light") return "sun";
    return "system";
  }

  function updateThemeButtons(pref) {
    var buttons = document.querySelectorAll ? document.querySelectorAll("[data-mc-theme-cycle]") : [];
    var next = nextTheme(pref);
    var label = "Theme: " + THEME_LABELS[pref] + ". Switch to " + THEME_LABELS[next];
    for (var i = 0; i < buttons.length; i++) {
      buttons[i].innerHTML = icon(themeIcon(pref));
      buttons[i].setAttribute("aria-label", label);
      buttons[i].setAttribute("title", label);
      buttons[i].setAttribute("data-theme", pref);
    }
  }

  function applyTheme(pref) {
    if (pref !== "light" && pref !== "dark" && pref !== "system") pref = "system";
    var resolved = resolveTheme(pref);
    document.documentElement.setAttribute("data-mc-theme", resolved);
    document.documentElement.setAttribute("data-mc-theme-pref", pref);
    try { window.localStorage.setItem(THEME_KEY, pref); } catch (e) {}
    var meta = document.querySelector && document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", resolved === "dark" ? "#0d1210" : "#f3f1eb");
    updateThemeButtons(pref);
    notifyTheme(pref, resolved);
    return pref;
  }

  function themeChange() {
    if (readTheme() === "system") applyTheme("system");
  }

  function initTheme() {
    if (!themeMedia && window.matchMedia) {
      themeMedia = window.matchMedia("(prefers-color-scheme: dark)");
      try {
        if (themeMedia.addEventListener) themeMedia.addEventListener("change", themeChange);
        else if (themeMedia.addListener) themeMedia.addListener(themeChange);
      } catch (e) {}
    }
    if (!themeReady) {
      themeReady = true;
      document.addEventListener("click", function (event) {
        var target = event.target;
        if (!target || !target.closest) return;
        var button = target.closest("[data-mc-theme-cycle]");
        if (!button) return;
        applyTheme(nextTheme(readTheme()));
        event.preventDefault();
      });
      document.addEventListener("DOMContentLoaded", function () {
        applyTheme(readTheme());
      });
    }
    return applyTheme(readTheme());
  }

  function onThemeChange(fn) {
    if (typeof fn === "function") themeListeners.push(fn);
    return function () {
      var idx = themeListeners.indexOf(fn);
      if (idx >= 0) themeListeners.splice(idx, 1);
    };
  }

  function icon(name, options) {
    options = options || {};
    var safe = String(name || "").replace(/[^a-z0-9-]/gi, "");
    var cls = "mc-icon" + (options.size ? " mc-icon-" + String(options.size).replace(/[^a-z]/g, "") : "");
    var label = options.label ? ' role="img" aria-label="' + esc(options.label) + '"' : ' aria-hidden="true"';
    return '<svg class="' + cls + '"' + label + '><use href="' + esc(config.iconsPath) + "#mc-" + safe + '"></use></svg>';
  }

  function ensureToastStack() {
    if (toastStack && toastStack.parentNode) return toastStack;
    toastStack = document.createElement("div");
    toastStack.className = "mc-toast-stack";
    toastStack.setAttribute("aria-live", "polite");
    document.body.appendChild(toastStack);
    return toastStack;
  }

  function toast(message, kind, options) {
    if (kind === true) kind = "error";
    if (kind === false || kind == null) kind = "";
    options = options || {};
    var node = document.createElement("div");
    node.className = "mc-toast" + (kind === "error" ? " mc-toast-error" : (kind === "ok" ? " mc-toast-ok" : ""));
    node.setAttribute("role", kind === "error" ? "alert" : "status");
    node.textContent = String(message == null ? "" : message);
    ensureToastStack().appendChild(node);
    var timeout = options.timeout == null ? 3200 : options.timeout;
    if (timeout > 0) {
      window.setTimeout(function () {
        node.classList.add("out");
        window.setTimeout(function () {
          if (node.parentNode) node.parentNode.removeChild(node);
        }, 180);
      }, timeout);
    }
    return node;
  }

  function fallbackCopy(text) {
    return new Promise(function (resolve, reject) {
      var area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      var ok = false;
      try { ok = document.execCommand("copy"); } catch (e) {}
      document.body.removeChild(area);
      if (ok) resolve(); else reject(new Error("Copy failed"));
    });
  }

  function copy(value, options) {
    options = options || {};
    var text = String(value == null ? "" : value);
    var action = navigator.clipboard && navigator.clipboard.writeText
      ? navigator.clipboard.writeText(text)
      : fallbackCopy(text);
    return action.then(function () {
      if (options.toast !== false) toast(options.message || "Copied", "ok");
      return text;
    }, function () {
      return fallbackCopy(text).then(function () {
        if (options.toast !== false) toast(options.message || "Copied", "ok");
        return text;
      }, function () {
        if (options.toast !== false) toast(options.error || "Copy failed", "error");
        throw new Error("Copy failed");
      });
    });
  }

  function openDialog(target) {
    var el = typeof target === "string" ? document.getElementById(target) : target;
    if (!el) return null;
    if (typeof el.showModal === "function") {
      if (!el.open) el.showModal();
    } else {
      el.setAttribute("open", "");
    }
    return el;
  }

  function closeDialog(target, value) {
    var el = typeof target === "string" ? document.getElementById(target) : target;
    if (!el) return;
    if (value !== undefined) el.returnValue = value;
    if (typeof el.close === "function") el.close(value);
    else el.removeAttribute("open");
  }

  var activeDialogs = [];

  function dialogButtonClass(variant) {
    if (variant === "primary") return "mc-btn mc-btn-primary";
    if (variant === "danger") return "mc-btn mc-btn-danger mc-btn-solid";
    if (variant === "ghost") return "mc-btn mc-btn-ghost";
    if (variant === "secondary") return "mc-btn mc-btn-secondary";
    return "mc-btn";
  }

  function dialog(options) {
    options = options || {};
    if (!document.createElement("dialog").showModal) {
      if (typeof options.fallback === "function") return Promise.resolve(options.fallback());
      return Promise.resolve(window.confirm(String(options.message || options.title || "Continue?")));
    }
    return new Promise(function (resolve) {
      var dialog = document.createElement("dialog");
      dialog.className = "mc-dialog" + (options.className ? " " + options.className : "");
      var useForm = options.form === true || typeof options.onSubmit === "function";
      var form = document.createElement(useForm ? "form" : "div");
      form.className = "mc-dialog-form";
      if (useForm) {
        form.setAttribute("novalidate", "");
        form.noValidate = true;
      }
      var head = document.createElement("div");
      head.className = "mc-dialog-head";
      var titleWrap = document.createElement("div");
      if (options.eyebrow) {
        var eyebrow = document.createElement("span");
        eyebrow.className = "mc-eyebrow";
        eyebrow.textContent = String(options.eyebrow);
        titleWrap.appendChild(eyebrow);
      }
      var title = document.createElement("h2");
      title.textContent = String(options.title || "Confirm");
      titleWrap.appendChild(title);
      if (options.subtitle) {
        var subtitle = document.createElement("p");
        subtitle.textContent = String(options.subtitle);
        titleWrap.appendChild(subtitle);
      }
      head.appendChild(titleWrap);
      var dismissible = options.dismissible !== false;
      var dismissValue = options.dismissValue === undefined ? null : options.dismissValue;
      var closeButton = null;
      if (dismissible && options.showClose !== false) {
        closeButton = document.createElement("button");
        closeButton.type = "button";
        closeButton.className = "mc-icon-btn";
        closeButton.setAttribute("aria-label", String(options.closeLabel || "Close"));
        closeButton.innerHTML = icon("close");
        head.appendChild(closeButton);
      }
      var body = document.createElement("div");
      body.className = "mc-dialog-body";
      if (options.message) {
        var message = document.createElement("p");
        message.className = "mc-dialog-copy";
        message.textContent = String(options.message);
        body.appendChild(message);
      }
      if (options.points && options.points.length) {
        var points = document.createElement("ul");
        points.className = "mc-confirm-points";
        for (var pi = 0; pi < options.points.length; pi++) {
          var point = document.createElement("li");
          point.textContent = String(options.points[pi]);
          points.appendChild(point);
        }
        body.appendChild(points);
      }
      if (options.body) {
        if (typeof options.body === "function") {
          var supplied = options.body(body);
          if (supplied) body.appendChild(supplied);
        } else if (typeof options.body === "string") {
          var holder = document.createElement("div");
          holder.innerHTML = options.body;
          while (holder.firstChild) body.appendChild(holder.firstChild);
        } else if (options.body.nodeType) {
          body.appendChild(options.body);
        }
      }
      var error = document.createElement("p");
      error.className = "mc-form-error";
      error.setAttribute("role", "alert");
      error.hidden = true;
      body.appendChild(error);
      var foot = document.createElement("div");
      foot.className = "mc-dialog-foot";
      var buttons = options.buttons;
      if (!buttons) {
        if (typeof options.onSubmit === "function") {
          buttons = [
            { label: options.cancelLabel || "Cancel", value: null, variant: "ghost", dismiss: true },
            { label: options.submitLabel || "Save", variant: options.danger ? "danger" : "primary", submit: true }
          ];
        } else {
          buttons = [{ label: options.closeLabel || "Close", value: null, variant: "primary" }];
        }
      }
      var buttonEls = [];
      for (var bi = 0; bi < buttons.length; bi++) {
        var spec = buttons[bi] || {};
        var button = document.createElement("button");
        var isSubmit = spec.submit === true || spec.type === "submit";
        button.type = isSubmit ? "submit" : "button";
        button.className = dialogButtonClass(spec.variant || spec.kind);
        button.textContent = String(spec.label || "OK");
        if (spec.value !== undefined) button.value = spec.value;
        button._mcOriginalDisabled = !!spec.disabled;
        button.disabled = button._mcOriginalDisabled;
        foot.appendChild(button);
        buttonEls.push({ el: button, spec: spec, submit: isSubmit });
      }
      form.appendChild(head);
      form.appendChild(body);
      form.appendChild(foot);
      dialog.appendChild(form);
      var settled = false;
      var busy = false;
      var entry = null;
      function setError(message) {
        if (message) {
          error.textContent = String(message);
          error.hidden = false;
        } else {
          error.textContent = "";
          error.hidden = true;
        }
      }
      function setBusy(value) {
        busy = !!value;
        dialog.classList.toggle("mc-dialog-busy", busy);
        for (var i = 0; i < buttonEls.length; i++) {
          buttonEls[i].el.disabled = busy || buttonEls[i].el._mcOriginalDisabled;
        }
        if (closeButton) closeButton.disabled = busy;
      }
      function finish(value) {
        if (settled) return;
        settled = true;
        var idx = activeDialogs.indexOf(entry);
        if (idx >= 0) activeDialogs.splice(idx, 1);
        if (dialog.open) {
          try { dialog.close(); } catch (e) {}
        }
        if (dialog.parentNode) dialog.parentNode.removeChild(dialog);
        resolve(value);
      }
      var ctx = {
        dialog: dialog,
        form: form,
        body: body,
        close: finish,
        setError: setError,
        clearError: function () { setError(""); },
        setBusy: setBusy
      };
      entry = { dialog: dialog, close: function (value) { finish(value === undefined ? dismissValue : value); } };
      activeDialogs.push(entry);
      if (closeButton) {
        closeButton.addEventListener("click", function () { if (!busy) finish(dismissValue); });
      }
      for (var ei = 0; ei < buttonEls.length; ei++) {
        (function (record) {
          if (record.submit) return;
          record.el.addEventListener("click", function (event) {
            if (busy) return;
            if (record.spec.dismiss) {
              event.preventDefault();
              finish(record.spec.value === undefined ? dismissValue : record.spec.value);
              return;
            }
            var result = true;
            if (typeof record.spec.validate === "function") {
              try { result = record.spec.validate(dialog, ctx); } catch (err) { result = err && err.message ? err.message : String(err); }
            }
            Promise.resolve(result).then(function (valid) {
              if (settled) return;
              if (typeof valid === "string") { setError(valid); return; }
              if (valid === false) return;
              finish(record.spec.value);
            });
          });
        })(buttonEls[ei]);
      }
      if (useForm) {
        form.addEventListener("submit", function (event) {
          event.preventDefault();
          if (busy || settled) return;
          var submitter = event.submitter || null;
          if (typeof options.onSubmit !== "function") {
            if (submitter) finish(submitter.value === undefined ? true : submitter.value);
            return;
          }
          setError("");
          var result;
          try {
            result = options.onSubmit(form, ctx, event);
          } catch (err) {
            setError(err && err.message ? err.message : String(err));
            return;
          }
          function handleResult(value) {
            if (settled) return;
            if (value === false || value === undefined) { setBusy(false); return; }
            if (typeof value === "string") { setBusy(false); setError(value); return; }
            setBusy(false);
            finish(value);
          }
          if (result && typeof result.then === "function") {
            setBusy(true);
            result.then(handleResult, function (err) {
              setBusy(false);
              setError(err && err.message ? err.message : String(err));
            });
          } else {
            handleResult(result);
          }
        });
      }
      dialog.addEventListener("cancel", function (event) {
        event.preventDefault();
        if (dismissible && !busy) finish(dismissValue);
      });
      dialog.addEventListener("click", function (event) {
        if (event.target === dialog && dismissible && !busy) finish(dismissValue);
      });
      dialog.addEventListener("close", function () {
        if (!settled) finish(dismissValue);
      });
      document.body.appendChild(dialog);
      try { dialog.showModal(); } catch (e) { dialog.setAttribute("open", ""); }
      if (typeof options.onMount === "function") {
        try { options.onMount(dialog, finish, ctx); } catch (err) { setError(err && err.message ? err.message : String(err)); }
      }
      window.setTimeout(function () {
        if (settled) return;
        var focus = form.querySelector("input:not([type=hidden]):not([type=radio]):not([type=checkbox]):not([disabled]), select:not([disabled]), textarea:not([disabled])");
        if (!focus) focus = form.querySelector("input:not([type=hidden]):not([disabled])");
        if (!focus) {
          var primary = foot.querySelector(".mc-btn-primary, .mc-btn-danger, .mc-btn");
          if (primary) focus = primary;
        }
        if (!focus) focus = closeButton || dialog;
        try { focus.focus(); } catch (e) {}
      }, 30);
    });
  }

  function closeAllDialogs(value) {
    var open = activeDialogs.slice();
    for (var i = 0; i < open.length; i++) {
      try { open[i].close(value === undefined ? null : value); } catch (e) {}
    }
    var nodes = document.querySelectorAll ? document.querySelectorAll("dialog.mc-dialog[open]") : [];
    for (var j = 0; j < nodes.length; j++) {
      try {
        if (typeof nodes[j].close === "function") nodes[j].close();
        else nodes[j].removeAttribute("open");
      } catch (e) {}
    }
  }

  function confirmAction(options) {
    options = options || {};
    if (!document.createElement("dialog").showModal) {
      return Promise.resolve(window.confirm(String(options.message || options.title || "Continue?")));
    }
    return dialog({
      className: options.className || "",
      eyebrow: options.eyebrow || "",
      title: options.title || "Confirm",
      subtitle: options.subtitle || "",
      message: options.message,
      points: options.points,
      body: options.body,
      showClose: options.showClose,
      dismissible: options.dismissible,
      dismissValue: false,
      buttons: [
        { label: options.cancelLabel || "Cancel", value: false, variant: "ghost", dismiss: true },
        { label: options.confirmLabel || "Confirm", value: true, variant: options.danger ? "danger" : "primary" }
      ]
    }).then(function (value) { return value === true || value === "ok"; });
  }

  var rebootOverlay = null;

  function showRebootOverlay(eyebrow, title, message) {
    if (!rebootOverlay) {
      rebootOverlay = document.createElement("div");
      rebootOverlay.className = "mc-reboot-overlay";
      rebootOverlay.setAttribute("role", "alertdialog");
      rebootOverlay.setAttribute("aria-modal", "true");
      rebootOverlay.setAttribute("aria-labelledby", "mcRebootTitle");
      rebootOverlay.innerHTML = '<div class="mc-reboot-card">' +
        '<div class="mc-boot-mark" aria-hidden="true"><span></span><span></span><span></span><i></i></div>' +
        '<span class="mc-eyebrow" id="mcRebootEyebrow"></span>' +
        '<h2 id="mcRebootTitle"></h2>' +
        '<p id="mcRebootMessage"></p>' +
        '<div class="mc-progress-line"><i></i></div></div>';
      document.body.appendChild(rebootOverlay);
    }
    rebootOverlay.querySelector("#mcRebootEyebrow").textContent = String(eyebrow || "");
    rebootOverlay.querySelector("#mcRebootTitle").textContent = String(title || "");
    rebootOverlay.querySelector("#mcRebootMessage").textContent = String(message || "");
    rebootOverlay.hidden = false;
    return rebootOverlay;
  }

  function hideRebootOverlay() {
    if (rebootOverlay) rebootOverlay.hidden = true;
  }

  function stationUrl(port) {
    var portNum = Number(port);
    var proto = window.location.protocol || "http:";
    var defaultPort = proto === "https:" ? 443 : 80;
    var suffix = portNum && portNum !== defaultPort ? ":" + portNum : "";
    return proto + "//" + (window.location.hostname || "localhost") + suffix + "/";
  }

  function managerUrl(options) {
    options = options || {};
    var port = options.managerPort != null ? options.managerPort : config.managerPort;
    return stationUrl(port);
  }

  function launcherUrl(options) {
    options = options || {};
    var port = options.launcherPort != null ? options.launcherPort : config.launcherPort;
    return stationUrl(port);
  }

  function openLauncher(options) {
    options = options || {};
    if (typeof options.onLauncher === "function") {
      options.onLauncher();
      return;
    }
    window.location.href = launcherUrl(options);
  }

  function restartStation(options) {
    options = options || {};
    if (typeof options.onRestart === "function") {
      options.onRestart();
      return;
    }
    var points = typeof options.restartPoints === "function" ? options.restartPoints() : options.restartPoints;
    var message = typeof options.restartMessage === "function" ? options.restartMessage() : options.restartMessage;
    confirmAction({
      eyebrow: options.restartEyebrow || "Station restart",
      title: options.restartTitle || "Restart the station now?",
      message: message || "Restarting applies pending changes and briefly interrupts radio service.",
      points: points,
      confirmLabel: options.restartConfirmLabel || "Restart station"
    }).then(function (ok) {
      if (!ok) return;
      var baseline = null;
      fetch("/api/state", { cache: "no-store", credentials: "same-origin" }).then(function (res) {
        if (!res.ok) throw new Error("state unavailable");
        return res.json();
      }).then(function (doc) {
        var dev = (doc && doc.device) || {};
        baseline = { boot_id: dev.boot_id || "", uptime: dev.uptime_s };
      }).catch(function () {}).then(function () {
        showRebootOverlay(
          "Station restart",
          "Restarting the station",
          "Waiting for the station to come back online. Keep this page open."
        );
        reboot().catch(function () {});
        var started = Date.now();
        window.setTimeout(poll, 2200);
        function poll() {
          fetch("/api/state", { cache: "no-store", credentials: "same-origin" }).then(function (res) {
            if (res.status === 401) return null;
            if (!res.ok) throw new Error("HTTP " + res.status);
            return res.json();
          }).then(function (doc) {
            if (doc === null || !baseline || !baseline.boot_id) {
              window.location.reload();
              return;
            }
            var dev = (doc && doc.device) || {};
            var changed = (baseline.boot_id && dev.boot_id && dev.boot_id !== baseline.boot_id) ||
              (baseline.uptime != null && dev.uptime_s != null && Number(dev.uptime_s) < Number(baseline.uptime) - 1);
            if (changed) window.location.reload();
            else throw new Error("still running old boot");
          }).catch(function () {
            if (Date.now() - started < 30000) {
              window.setTimeout(poll, 1600);
            } else {
              showRebootOverlay(
                "Station offline",
                "The station did not return",
                "Check that the device has power and that this browser is on the same network, then reload the page."
              );
            }
          });
        }
      });
    });
  }

  function openManagerMode(options) {
    options = options || {};
    confirmAction({
      eyebrow: options.managerEyebrow || "Manager mode",
      title: "Return to manager mode?",
      message: options.managerMessage || "The station will restart and this app will stop serving until you enable an app again.",
      points: options.managerPoints || [
        "Shared WiFi provisioning lives in manager mode.",
        "This browser tab redirects to manager mode once the device is back."
      ],
      confirmLabel: "Return to manager",
      danger: true
    }).then(function (ok) {
      if (!ok) return;
      if (typeof options.onManager === "function") {
        options.onManager();
        return;
      }
      showRebootOverlay(
        "Manager mode",
        "Restarting into manager mode",
        "This app will stop serving. Redirecting to manager mode when the device is back."
      );
      managerMode().then(function () {
        var delay = options.managerRedirectMs != null ? Number(options.managerRedirectMs) : Number(config.managerRedirectMs);
        if (!(delay > 0)) delay = 7000;
        window.setTimeout(function () {
          window.location.href = managerUrl(options);
        }, delay);
      }).catch(function (error) {
        hideRebootOverlay();
        toast(error && error.message ? error.message : "Could not request manager mode", "error");
      });
    });
  }

  function topbar(options) {
    options = options || {};
    enhance();
    var mount = options.mount || document.getElementById("mcTopbar");
    if (typeof mount === "string") mount = document.querySelector(mount);
    if (!mount) {
      mount = document.createElement("header");
      mount.id = "mcTopbar";
      var host = document.querySelector(".mc-workspace") || document.body;
      host.insertBefore(mount, host.firstChild);
    }
    mount.className = "mc-topbar";
    var appName = options.appName || document.title || "mcmpy";
    var showTheme = options.showTheme !== false;
    var showProfile = options.showProfile !== false;
    var menu = "";
    if (options.showLauncher !== false) {
      menu += '<button type="button" class="mc-menu-item" data-mc-profile-action="launcher" role="menuitem">' +
        icon("home") + '<span>' + esc(options.launcherLabel || "Open launcher") + '</span></button>';
    }
    if (options.showRestart !== false) {
      menu += '<button type="button" class="mc-menu-item" data-mc-profile-action="restart" role="menuitem">' +
        icon("power") + '<span>' + esc(options.restartLabel || "Restart station") + '</span></button>';
    }
    if (options.showManager !== false) {
      menu += '<button type="button" class="mc-menu-item" data-mc-profile-action="manager" role="menuitem">' +
        icon("exit") + '<span>' + esc(options.managerLabel || "Return to manager") + '</span></button>';
    }
    if (options.showSignOut !== false) {
      menu += '<button type="button" class="mc-menu-item" data-mc-profile-action="signout" role="menuitem">' +
        icon("logout") + '<span>' + esc(options.signOutLabel || "Sign out") + '</span></button>';
    }
    mount.innerHTML =
      '<div class="mc-topbar-left">' +
        '<span class="mc-topbar-mark" aria-hidden="true"><span></span><span></span><span></span><i></i></span>' +
        '<span class="mc-topbar-crumb">' + esc(appName) + '</span>' +
      '</div>' +
      '<div class="mc-topbar-actions">' +
        (showTheme ? '<button type="button" class="mc-icon-btn mc-theme-cycle" data-mc-theme-cycle></button>' : '') +
        (showProfile ? '<details class="mc-account mc-profile">' +
          '<summary aria-label="Open profile menu">' + icon("user") +
          '<span class="mc-profile-dot" hidden aria-hidden="true"></span></summary>' +
          '<div class="mc-menu-panel" role="menu">' + menu + '</div>' +
        '</details>' : '') +
      '</div>';
    var details = mount.querySelector(".mc-profile");
    var signOutItem = mount.querySelector('[data-mc-profile-action="signout"]');
    var restartItem = mount.querySelector('[data-mc-profile-action="restart"]');
    mount.addEventListener("click", function (event) {
      var actionButton = event.target && event.target.closest ? event.target.closest("[data-mc-profile-action]") : null;
      if (!actionButton) return;
      event.preventDefault();
      if (details) details.removeAttribute("open");
      var action = actionButton.getAttribute("data-mc-profile-action");
      if (action === "launcher") openLauncher(options);
      else if (action === "restart") restartStation(options);
      else if (action === "manager") openManagerMode(options);
      else if (action === "signout") {
        if (typeof options.onSignOut === "function") options.onSignOut();
        else logout().catch(function () {}).then(function () { window.location.reload(); });
      }
    });
    if (showTheme) initTheme();
    else applyTheme(readTheme());
    function setSignOutVisible(visible) {
      if (signOutItem) signOutItem.hidden = !visible;
    }
    function setRestartNeeded(needed) {
      needed = !!needed;
      if (restartItem) restartItem.classList.toggle("mc-menu-item-warn", needed);
      if (details) {
        details.classList.toggle("needs-restart", needed);
        var summary = details.querySelector("summary");
        if (summary) summary.setAttribute("aria-label", needed ? "Open profile menu, restart needed" : "Open profile menu");
        var dot = details.querySelector(".mc-profile-dot");
        if (dot) dot.hidden = !needed;
      }
    }
    return {
      element: mount,
      setSignOutVisible: setSignOutVisible,
      setRestartNeeded: setRestartNeeded,
      restart: function () { restartStation(options); },
      manager: function () { openManagerMode(options); },
      launcher: function () { openLauncher(options); },
      close: function () { if (details) details.removeAttribute("open"); }
    };
  }

  function poll(fn, intervalMs, options) {
    options = options || {};
    intervalMs = Number(intervalMs) > 0 ? Number(intervalMs) : 5000;
    var stopped = false;
    var timer = null;
    var delay = intervalMs;
    var maxDelay = options.maxDelay || Math.max(intervalMs * 8, 30000);
    var running = false;

    function schedule(ms) {
      if (stopped) return;
      if (timer !== null) window.clearTimeout(timer);
      timer = window.setTimeout(run, ms);
    }

    function finish() {
      running = false;
      if (!stopped) schedule(delay);
    }

    function run() {
      if (stopped || running) return;
      if (options.pauseHidden !== false && document.hidden) {
        schedule(intervalMs);
        return;
      }
      running = true;
      Promise.resolve().then(fn).then(function () {
        delay = intervalMs;
      }, function (error) {
        if (options.onError) {
          try { options.onError(error); } catch (e) {}
        }
        if (options.backoff !== false) delay = Math.min(maxDelay, Math.max(intervalMs, delay * 2));
      }).then(finish, finish);
    }

    function visibility() {
      if (!document.hidden && options.pauseHidden !== false && !running && !stopped) {
        if (timer !== null) window.clearTimeout(timer);
        schedule(0);
      }
    }

    if (options.pauseHidden !== false) document.addEventListener("visibilitychange", visibility);
    if (options.immediate !== false) schedule(0); else schedule(intervalMs);
    return {
      run: run,
      stop: function () {
        stopped = true;
        if (timer !== null) window.clearTimeout(timer);
        if (options.pauseHidden !== false) document.removeEventListener("visibilitychange", visibility);
      }
    };
  }

  function enhance(root) {
    if (enhanced) return api;
    enhanced = true;
    document.addEventListener("click", function (event) {
      var target = event.target;
      if (!target) return;
      var copyButton = target.closest && target.closest("[data-mc-copy]");
      if (copyButton) {
        var source = copyButton.getAttribute("data-mc-copy");
        var value = source != null ? source : (copyButton.closest("[data-mc-copy-source]") || {}).textContent;
        if (value != null) {
          event.preventDefault();
          var label = copyButton.getAttribute("data-mc-copy-label") || "Copied";
          copy(value, { message: label }).catch(function () {});
        }
        return;
      }
      var closeButton = target.closest && target.closest("[data-mc-dialog-close]");
      if (closeButton) {
        var dialog = closeButton.closest("dialog") || document.getElementById(closeButton.getAttribute("data-mc-dialog-close"));
        if (dialog) closeDialog(dialog);
        return;
      }
      var openButton = target.closest && target.closest("[data-mc-dialog-open]");
      if (openButton) {
        event.preventDefault();
        openDialog(openButton.getAttribute("data-mc-dialog-open"));
        return;
      }
    });
    document.addEventListener("click", function (event) {
      var target = event.target;
      if (!target || !target.closest) return;
      if (target.closest(".mc-account")) return;
      var menus = document.querySelectorAll(".mc-account[open]");
      for (var i = 0; i < menus.length; i++) menus[i].removeAttribute("open");
    });
    return api;
  }

  function bytes(value, options) {
    options = options || {};
    var n = Number(value);
    if (!isFinite(n)) return "-";
    var base = options.binary === false ? 1000 : 1024;
    var units = options.units || (options.binary === false ? ["B", "kB", "MB", "GB"] : ["B", "KiB", "MiB", "GiB"]);
    var idx = 0;
    var abs = Math.abs(n);
    while (abs >= base && idx < units.length - 1) {
      n /= base;
      abs /= base;
      idx++;
    }
    var digits = options.digits == null ? (idx === 0 ? 0 : 1) : options.digits;
    return (options.signed && value > 0 ? "+" : "") + n.toFixed(digits) + " " + units[idx];
  }

  function number(value, digits) {
    var n = Number(value);
    if (!isFinite(n)) return "-";
    return n.toFixed(digits == null ? 0 : digits);
  }

  function duration(seconds) {
    var s = Math.max(0, Math.floor(Number(seconds) || 0));
    var d = Math.floor(s / 86400);
    var h = Math.floor((s % 86400) / 3600);
    var m = Math.floor((s % 3600) / 60);
    var sec = s % 60;
    if (d) return d + "d " + h + "h";
    if (h) return h + "h " + m + "m";
    if (m) return m + "m " + sec + "s";
    return sec + "s";
  }
  function uptime(seconds) {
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
  function dateOnly(epochSeconds) {
    if (!epochSeconds) return "n/a";
    var d = new Date(Number(epochSeconds) * 1000);
    if (isNaN(d.getTime())) return "n/a";
    try { return d.toISOString().slice(0, 10); } catch (e) { return "n/a"; }
  }
  function shortDateTime(epochSeconds, options) {
    options = options || {};
    if (!epochSeconds) return "-";
    var d = new Date(Number(epochSeconds) * 1000);
    if (isNaN(d.getTime())) return "-";
    var opts = { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" };
    if (options.seconds) opts.second = "2-digit";
    if (options.year) opts.year = "numeric";
    try { return d.toLocaleString([], opts); }
    catch (e) { return d.toISOString().slice(0, options.seconds ? 19 : 16).replace("T", " "); }
  }
  function timeOnly(epochSeconds, options) {
    options = options || {};
    if (!epochSeconds) return "-";
    var d = new Date(Number(epochSeconds) * 1000);
    if (isNaN(d.getTime())) return "-";
    var opts = { hour: "numeric", minute: "2-digit" };
    if (options.seconds !== false) opts.second = "2-digit";
    try { return d.toLocaleString([], opts); }
    catch (e) { return d.toISOString().slice(11, options.seconds === false ? 16 : 19); }
  }

  function relativeTime(epochSeconds, nowSeconds) {
    var now = nowSeconds == null ? Math.floor(Date.now() / 1000) : Number(nowSeconds);
    var diff = Math.max(0, now - Number(epochSeconds || 0));
    if (diff < 10) return "just now";
    if (diff < 60) return diff + "s ago";
    if (diff < 3600) return Math.floor(diff / 60) + "m ago";
    if (diff < 86400) return Math.floor(diff / 3600) + "h ago";
    return Math.floor(diff / 86400) + "d ago";
  }

  function dateTime(epochSeconds) {
    var d = new Date(Number(epochSeconds || 0) * 1000);
    if (isNaN(d.getTime())) return "-";
    return d.toLocaleString();
  }

  function asElement(target) {
    if (!target) return null;
    if (typeof target === "string") return document.querySelector(target);
    return target;
  }

  function brandMarkHtml(mark) {
    if (typeof mark === "string" && mark.indexOf("<") >= 0) return mark;
    return '<span class="mc-brand-mark" aria-hidden="true"><span></span><span></span><span></span><i></i></span>';
  }

  function navIconHtml(item) {
    var value = item ? item.icon : null;
    if (typeof value === "function") return String(value(item) || "");
    if (typeof value === "string" && value) {
      if (value.charAt(0) === "<") return value;
      return icon(value);
    }
    return "";
  }

  function nav(options) {
    options = options || {};
    enhance();
    var mount = asElement(options.mount || "#mcNav");
    if (!mount) {
      mount = document.createElement("aside");
      mount.id = "mcNav";
      var host = document.querySelector(".mc-shell") || document.querySelector(".mc-workspace");
      if (host) host.insertBefore(mount, host.firstChild);
      else document.body.insertBefore(mount, document.body.firstChild);
    }
    mount.className = "mc-sidebar";
    var shell = mount.closest ? mount.closest(".mc-shell") : null;
    if (shell) shell.setAttribute("data-mc-nav", "true");
    if (document.body && document.body.classList) document.body.classList.add("mc-has-nav");
    var brand = options.brand;
    var html = "";
    if (brand && brand !== false) {
      var brandTag = brand.href ? "a" : "div";
      var brandAttrs = ' class="mc-brand"';
      if (brand.href) {
        brandAttrs += ' href="' + esc(brand.href) + '" data-nav-link';
        brandAttrs += ' aria-label="' + esc(brand.ariaLabel || ((brand.name || "mcmpy") + " " + (brand.app || "") + " home")) + '"';
      }
      html += '<' + brandTag + brandAttrs + '>' + brandMarkHtml(brand.mark) +
        '<span class="mc-brand-text"><span class="mc-brand-word">' + esc(brand.name || "mcmpy") +
        (brand.app ? ' <b>' + esc(brand.app) + '</b>' : '') + '</span>' +
        (brand.subtitle ? '<span class="mc-brand-sub">' + esc(brand.subtitle) + '</span>' : '') +
        '</span></' + brandTag + '>';
    }
    var items = options.items || [];
    html += '<nav class="mc-nav" aria-label="' + esc(options.label || "Primary navigation") + '">';
    for (var i = 0; i < items.length; i++) {
      var item = items[i] || {};
      if (item.rule) {
        html += '<div class="mc-nav-rule" aria-hidden="true"></div>';
        continue;
      }
      if (!item.id) continue;
      var label = item.label || item.id;
      var tag = item.href ? "a" : "button";
      var attrs = ' class="mc-nav-item" data-nav="' + esc(item.id) + '"';
      attrs += item.href ? ' href="' + esc(item.href) + '"' : ' type="button"';
      attrs += ' aria-label="' + esc(item.ariaLabel || label) + '" title="' + esc(item.title || label) + '"';
      if (item.mobile === false) attrs += ' data-mc-mobile="false"';
      var iconHtml = navIconHtml(item);
      var badgeHtml = "";
      if (item.badge !== undefined || item.badgeId) {
        var badgeValue = item.badge == null ? "" : item.badge;
        var badgeHidden = item.badgeHidden || badgeValue === "" || badgeValue == null;
        badgeHtml = '<span class="mc-nav-badge' + (item.badgeMuted ? ' mc-nav-badge-muted' : '') + '" data-nav-badge' + (badgeHidden ? ' hidden' : '') + '>' + esc(badgeValue) + '</span>';
      }
      html += '<' + tag + attrs + '>' +
        (iconHtml ? '<span class="mc-nav-icon" aria-hidden="true">' + iconHtml + '</span>' : '') +
        '<span>' + esc(label) + '</span>' + badgeHtml + '</' + tag + '>';
    }
    html += '</nav>';
    mount.innerHTML = html;
    var footerEl = null;
    function setFooter(content) {
      if (!footerEl) {
        footerEl = document.createElement("div");
        footerEl.className = "mc-sidebar-foot";
        mount.appendChild(footerEl);
      }
      footerEl.innerHTML = "";
      if (typeof content === "function") content(footerEl);
      else if (content && content.nodeType) footerEl.appendChild(content);
      else if (typeof content === "string") footerEl.innerHTML = content;
    }
    if (options.footer !== undefined && options.footer !== null && options.footer !== false) setFooter(options.footer);
    function findItem(id) {
      for (var j = 0; j < items.length; j++) if (items[j] && items[j].id === id) return items[j];
      return null;
    }
    mount.addEventListener("click", function (event) {
      var target = event.target && event.target.closest ? event.target.closest("[data-nav]") : null;
      if (!target || !mount.contains(target)) return;
      var item = findItem(target.getAttribute("data-nav"));
      if (!item) return;
      var result = true;
      if (typeof item.onSelect === "function") result = item.onSelect(item, event);
      if (result !== false && typeof options.onSelect === "function") result = options.onSelect(item, event);
      if (result === false) event.preventDefault();
    });
    if (brand && brand.href && typeof options.onBrandSelect === "function") {
      var brandEl = mount.querySelector(".mc-brand");
      if (brandEl) brandEl.addEventListener("click", function (event) {
        var result = options.onBrandSelect(event);
        if (result === false) event.preventDefault();
      });
    }
    function setActive(id) {
      var nodes = mount.querySelectorAll("[data-nav]");
      for (var k = 0; k < nodes.length; k++) {
        var active = nodes[k].getAttribute("data-nav") === id;
        nodes[k].classList.toggle("active", active);
        if (active) nodes[k].setAttribute("aria-current", "page");
        else nodes[k].removeAttribute("aria-current");
      }
    }
    function setBadge(id, value, badgeOptions) {
      badgeOptions = badgeOptions || {};
      var nodes = mount.querySelectorAll("[data-nav]");
      for (var k = 0; k < nodes.length; k++) {
        if (nodes[k].getAttribute("data-nav") !== id) continue;
        var badge = nodes[k].querySelector("[data-nav-badge]");
        if (!badge) {
          badge = document.createElement("span");
          badge.className = "mc-nav-badge";
          badge.setAttribute("data-nav-badge", "");
          nodes[k].appendChild(badge);
        }
        var text = value == null ? "" : String(value);
        badge.textContent = text;
        badge.hidden = badgeOptions.hidden === true || text === "";
        if (badgeOptions.muted !== undefined) badge.classList.toggle("mc-nav-badge-muted", !!badgeOptions.muted);
      }
    }
    if (options.active) setActive(options.active);
    return {
      element: mount,
      footerElement: footerEl,
      setActive: setActive,
      setBadge: setBadge,
      setFooter: setFooter
    };
  }

  function createAuthScreen(options) {
    options = options || {};
    var screenOptions = options.login || options;
    var brand = screenOptions.brand || {};
    var appName = brand.app || screenOptions.appName || document.title || "mcmpy";
    var brandName = brand.name || "mcmpy";
    var mount = asElement(screenOptions.mount);
    var screen = mount || document.createElement("section");
    if (!mount) document.body.appendChild(screen);
    screen.className = "mc-login-screen";
    screen.setAttribute("aria-labelledby", "mcLoginTitle");
    var note = screenOptions.note === undefined ? { label: "MCMPY", text: "Local station web interface. Served entirely by the device." } : screenOptions.note;
    var decoration = screenOptions.decoration !== false && note !== false && note !== null;
    screen.innerHTML = '<div class="mc-login-frame">' +
      '<div class="mc-login-brand">' + brandMarkHtml(brand.mark) +
      '<span class="mc-brand-word">' + esc(brandName) + (appName ? ' <b>' + esc(appName) + '</b>' : '') + '</span></div>' +
      '<div data-mc-auth-content></div></div>' +
      (decoration ? '<div class="mc-login-decoration" aria-hidden="true"><div class="mc-horizon-line"></div><div class="mc-login-note">' +
        (note && note.label ? '<span class="mc-mono">' + esc(note.label) + '</span>' : '') +
        (note && note.text ? '<span>' + esc(note.text) + '</span>' : '') +
        '</div></div>' : '');
    if (!decoration) screen.classList.add("mc-login-single");
    var content = screen.querySelector("[data-mc-auth-content]");
    var submit = typeof screenOptions.onSubmit === "function" ? screenOptions.onSubmit : (typeof options.onSubmit === "function" ? options.onSubmit : null);
    var revealed = false;
    function setError(message) {
      var err = content.querySelector(".mc-form-error");
      if (!err) return;
      if (message) {
        err.textContent = String(message);
        err.hidden = false;
      } else {
        err.textContent = "";
        err.hidden = true;
      }
    }
    function copyHtml(eyebrow, title, description) {
      return (eyebrow ? '<span class="mc-eyebrow">' + esc(eyebrow) + '</span>' : '') +
        '<h1 id="mcLoginTitle">' + esc(title || "Sign in to continue") + '</h1>' +
        (description ? '<p>' + esc(description) + '</p>' : '');
    }
    function showLogin(message) {
      revealed = false;
      var eyebrow = screenOptions.eyebrow || "";
      var title = screenOptions.title || "Sign in to continue";
      var description = screenOptions.description || "Enter the shared web password configured in manager mode.";
      var foot = screenOptions.foot === undefined ? "One sign-in covers manager and every app on this device." : screenOptions.foot;
      var passwordLabel = screenOptions.passwordLabel || "Device password";
      content.innerHTML = '<div class="mc-login-copy">' + copyHtml(eyebrow, title, description) + '</div>' +
        '<form class="mc-login-form" novalidate>' +
        '<label class="mc-field" for="mcLoginPassword"><span>' + esc(passwordLabel) + '</span>' +
        '<div class="mc-input-with-action"><input id="mcLoginPassword" name="password" type="password" autocomplete="current-password" required>' +
        '<button type="button" class="mc-input-action" data-mc-password-reveal aria-label="Show password" aria-pressed="false">' + icon("eye") + '</button></div></label>' +
        '<p class="mc-form-error" role="alert" hidden></p>' +
        '<button type="submit" class="mc-btn mc-btn-primary mc-btn-wide" data-mc-login-submit>' + esc(screenOptions.submitLabel || "Sign in") + '</button>' +
        '</form>' +
        (foot ? '<p class="mc-login-foot">' + esc(foot) + '</p>' : '');
      var form = content.querySelector("form");
      var input = content.querySelector("#mcLoginPassword");
      var reveal = content.querySelector("[data-mc-password-reveal]");
      var error = content.querySelector(".mc-form-error");
      var button = content.querySelector("[data-mc-login-submit]");
      if (message) {
        error.textContent = String(message);
        error.hidden = false;
      }
      reveal.addEventListener("click", function () {
        revealed = !revealed;
        input.type = revealed ? "text" : "password";
        reveal.innerHTML = icon(revealed ? "eye-off" : "eye");
        reveal.setAttribute("aria-pressed", revealed ? "true" : "false");
        reveal.setAttribute("aria-label", revealed ? "Hide password" : "Show password");
        try { input.focus(); } catch (e) {}
      });
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        if (button.disabled) return;
        var password = input.value;
        if (!password) {
          error.textContent = "Enter the shared device password.";
          error.hidden = false;
          try { input.focus(); } catch (e) {}
          return;
        }
        error.hidden = true;
        button.disabled = true;
        var oldLabel = button.textContent;
        button.textContent = "Signing in...";
        var action;
        if (submit) {
          action = submit(password, controller);
        } else {
          action = login(password).then(function (result) {
            if (typeof screenOptions.onSignedIn === "function") return screenOptions.onSignedIn(result);
            window.location.reload();
          });
        }
        Promise.resolve(action).then(function () {
          if (button && button.parentNode) {
            button.disabled = false;
            button.textContent = oldLabel;
          }
        }, function (err) {
          if (button && button.parentNode) {
            button.disabled = false;
            button.textContent = oldLabel;
          }
          error.textContent = err && err.message ? err.message : String(err);
          error.hidden = false;
          try { input.select(); input.focus(); } catch (e) {}
        });
      });
      window.setTimeout(function () { try { input.focus(); } catch (e) {} }, 30);
    }
    function showCustom(custom) {
      custom = custom || {};
      content.innerHTML = '<div class="mc-login-copy">' + copyHtml(custom.eyebrow, custom.title || "Continue", custom.description || "") + '</div>' +
        '<div class="mc-login-custom">' + (custom.body || "") + '</div>' +
        (custom.foot ? '<p class="mc-login-foot">' + esc(custom.foot) + '</p>' : '');
      if (typeof custom.onMount === "function") {
        try { custom.onMount(content, controller); } catch (e) {}
      }
    }
    function show(message) {
      screen.hidden = false;
      screen.classList.remove("hidden");
      showLogin(message || "");
    }
    function hide() {
      screen.hidden = true;
      screen.classList.add("hidden");
    }
    var controller = {
      element: screen,
      show: show,
      hide: hide,
      setError: setError,
      showCustom: function (custom) {
        screen.hidden = false;
        screen.classList.remove("hidden");
        showCustom(custom);
      }
    };
    hide();
    return controller;
  }

  function authScreen(options) {
    enhance();
    return createAuthScreen(options || {});
  }

  function authFlow(options) {
    options = options || {};
    enhance();
    var appEl = asElement(options.app);
    function setAppVisible(visible) {
      if (!appEl) return;
      appEl.hidden = !visible;
      if (appEl.classList) appEl.classList.toggle("hidden", !visible);
    }
    var bootEl = document.createElement("div");
    bootEl.className = "mc-boot-screen";
    bootEl.setAttribute("role", "status");
    bootEl.setAttribute("aria-live", "polite");
    bootEl.hidden = true;
    bootEl.innerHTML = '<div class="mc-boot-mark" aria-hidden="true"><span></span><span></span><span></span><i></i></div>' +
      '<p data-mc-boot-text></p><button type="button" class="mc-btn" data-mc-boot-retry hidden>' + esc(options.retryLabel || "Try again") + '</button>';
    document.body.appendChild(bootEl);
    var bootText = bootEl.querySelector("[data-mc-boot-text]");
    var bootRetry = bootEl.querySelector("[data-mc-boot-retry]");
    function bootLabel() {
      if (typeof options.boot === "string") return options.boot;
      if (options.boot && options.boot.text) return options.boot.text;
      return "Connecting to station";
    }
    function showBoot(text) {
      bootEl.hidden = false;
      bootEl.classList.remove("hidden");
      bootText.textContent = String(text || bootLabel());
      bootRetry.hidden = true;
    }
    function hideBoot() {
      bootEl.hidden = true;
      bootEl.classList.add("hidden");
    }
    function showError(message, retry) {
      bootEl.hidden = false;
      bootEl.classList.remove("hidden");
      bootText.textContent = String(message || options.errorText || "Could not reach the station");
      bootRetry.hidden = false;
      bootRetry.onclick = function () { if (typeof retry === "function") retry(); else start(); };
    }
    var auth = createAuthScreen({
      login: options.login || {},
      onSubmit: function (password) { return submitPassword(password); }
    });
    var generation = 0;
    var state = "idle";
    var inApp = false;
    var currentSession = null;
    var handlingUnauthorized = false;
    function notifySession(sessionDoc) {
      if (typeof options.onSession === "function") {
        try { options.onSession(sessionDoc); } catch (e) {}
      }
    }
    function showLoginScreen(sessionDoc, message) {
      hideBoot();
      setAppVisible(false);
      inApp = false;
      state = "login";
      if (sessionDoc) {
        currentSession = sessionDoc;
        notifySession(sessionDoc);
      }
      auth.show(message || "");
    }
    function enter(sessionDoc) {
      var g = ++generation;
      inApp = true;
      currentSession = sessionDoc || null;
      state = "entering";
      auth.hide();
      setAppVisible(false);
      showBoot(typeof options.enterText === "string" ? options.enterText : "Loading station");
      notifySession(sessionDoc);
      var result;
      try {
        result = typeof options.onEnter === "function" ? options.onEnter(sessionDoc) : null;
      } catch (err) {
        result = Promise.reject(err);
      }
      return Promise.resolve(result).then(function () {
        if (g !== generation) return;
        state = "app";
        hideBoot();
        setAppVisible(true);
      }, function (error) {
        if (g !== generation) return;
        inApp = false;
        setAppVisible(false);
        state = "error";
        showError((options.loadErrorText || "Could not load the station") + (error && error.message ? ": " + error.message : ""), start);
      });
    }
    function submitPassword(password) {
      return login(password).then(function () {
        return session();
      }).then(function (sessionDoc) {
        if (!sessionDoc || !sessionDoc.authenticated) throw new Error("Sign in failed");
        return enter(sessionDoc);
      });
    }
    function start() {
      var g = ++generation;
      if (inApp) {
        inApp = false;
        closeAllDialogs(null);
        if (typeof options.onLeave === "function") {
          try { options.onLeave("restart"); } catch (e) {}
        }
      }
      setAppVisible(false);
      auth.hide();
      state = "starting";
      showBoot(bootLabel());
      var chain = Promise.resolve();
      if (typeof options.preflight === "function") {
        chain = chain.then(function () { return options.preflight(controller); });
      }
      return chain.then(function (result) {
        if (g !== generation) return;
        if (result === false) {
          hideBoot();
          return;
        }
        return session().then(function (sessionDoc) {
          if (g !== generation) return;
          if (sessionDoc && sessionDoc.authenticated) return enter(sessionDoc);
          showLoginScreen(sessionDoc, "");
        });
      }).catch(function (error) {
        if (g !== generation) return;
        auth.hide();
        setAppVisible(false);
        state = "error";
        showError((options.errorText || "Could not reach the station") + (error && error.message ? ": " + error.message : ""), start);
      });
    }
    function handleUnauthorized() {
      if (handlingUnauthorized) return;
      if (!inApp && state !== "entering") return;
      handlingUnauthorized = true;
      var g = ++generation;
      inApp = false;
      closeAllDialogs(null);
      if (typeof options.onLeave === "function") {
        try { options.onLeave("expired"); } catch (e) {}
      }
      setAppVisible(false);
      hideBoot();
      var fallback = { auth_required: true, authenticated: false };
      currentSession = fallback;
      notifySession(fallback);
      state = "login";
      auth.show("Session expired. Sign in again to continue.");
      session().then(function (sessionDoc) {
        if (g === generation) {
          currentSession = sessionDoc;
          notifySession(sessionDoc);
        }
      }).catch(function () {});
      handlingUnauthorized = false;
    }
    function signOut() {
      var g = ++generation;
      var wasActive = inApp;
      inApp = false;
      closeAllDialogs(null);
      if (wasActive && typeof options.onLeave === "function") {
        try { options.onLeave("logout"); } catch (e) {}
      }
      setAppVisible(false);
      auth.hide();
      showBoot("Signing out");
      logout().catch(function () {}).then(function () {
        return session().catch(function () { return { auth_required: true, authenticated: false }; });
      }).then(function (sessionDoc) {
        if (g !== generation) return;
        if (sessionDoc && sessionDoc.authenticated) return enter(sessionDoc);
        showLoginScreen(sessionDoc, "Signed out.");
      });
    }
    function showLogin(message) {
      var g = ++generation;
      if (inApp) {
        inApp = false;
        closeAllDialogs(null);
        if (typeof options.onLeave === "function") {
          try { options.onLeave("login"); } catch (e) {}
        }
      }
      hideBoot();
      setAppVisible(false);
      state = "login";
      auth.show(message || "");
    }
    function showCustom(custom) {
      generation++;
      inApp = false;
      setAppVisible(false);
      hideBoot();
      state = "custom";
      auth.showCustom(custom || {});
    }
    var controller = {
      start: start,
      retry: start,
      signOut: signOut,
      showLogin: showLogin,
      showCustom: showCustom,
      isAuthenticated: function () { return inApp; },
      expire: handleUnauthorized,
      session: function () { return currentSession; },
      element: auth.element
    };
    setUnauthorizedHandler(handleUnauthorized);
    return controller;
  }

  function noteText(value) {
    if (Object.prototype.toString.call(value) === "[object Array]") {
      var parts = [];
      for (var i = 0; i < value.length; i++) if (value[i]) parts.push(String(value[i]));
      return parts.join(" ");
    }
    return value ? String(value) : "";
  }

  function restartNotice(options) {
    options = options || {};
    enhance();
    var el = asElement(options.mount);
    if (!el) {
      el = document.createElement("div");
      var workspace = document.querySelector(".mc-workspace");
      var top = document.getElementById("mcTopbar") || document.querySelector(".mc-topbar");
      if (workspace && top && top.parentNode === workspace) workspace.insertBefore(el, top.nextSibling);
      else if (workspace) workspace.insertBefore(el, workspace.firstChild);
      else if (top && top.parentNode) top.parentNode.insertBefore(el, top.nextSibling);
      else document.body.insertBefore(el, document.body.firstChild);
    }
    el.className = "mc-restart-notice";
    el.hidden = true;
    el.setAttribute("role", "status");
    el.innerHTML = '<div class="mc-restart-copy">' + icon("power") +
      '<div><strong>' + esc(options.title || "Restart needed") + '</strong>' +
      '<span data-mc-restart-notes></span></div></div>' +
      '<div class="mc-restart-actions">' +
      (options.showLater === false ? "" : '<button type="button" class="mc-btn mc-btn-sm mc-btn-ghost" data-mc-restart-action="later">' + esc(options.laterLabel || "Later") + '</button>') +
      '<button type="button" class="mc-btn mc-btn-sm mc-btn-primary" data-mc-restart-action="restart">' + esc(options.restartLabel || "Restart station") + '</button>' +
      '</div>';
    var notesEl = el.querySelector("[data-mc-restart-notes]");
    var defaultNotes = options.notes || "Saved changes apply after a restart.";
    var dismissed = false;
    var lastNotes = "";
    function setTopbar(needed) {
      if (options.topbar && typeof options.topbar.setRestartNeeded === "function") options.topbar.setRestartNeeded(!!needed);
    }
    el.addEventListener("click", function (event) {
      var button = event.target && event.target.closest ? event.target.closest("[data-mc-restart-action]") : null;
      if (!button) return;
      var action = button.getAttribute("data-mc-restart-action");
      if (action === "later") {
        dismissed = true;
        el.hidden = true;
      } else if (action === "restart") {
        if (typeof options.onRestart === "function") options.onRestart();
        else restartStation(options);
      }
    });
    function apply(needed, notes, force) {
      needed = !!needed;
      if (!needed) {
        dismissed = false;
        lastNotes = "";
        el.hidden = true;
        setTopbar(false);
        return;
      }
      var text = noteText(notes) || noteText(defaultNotes);
      if (text !== lastNotes || force) {
        lastNotes = text;
        dismissed = false;
      }
      notesEl.textContent = text;
      el.hidden = dismissed;
      setTopbar(true);
    }
    function show(notes, force) { apply(true, notes, !!force); }
    function hide() { apply(false); }
    function dismiss() { dismissed = true; el.hidden = true; }
    return {
      element: el,
      show: show,
      hide: hide,
      dismiss: dismiss,
      setNeeded: function (needed, notes) { apply(needed, notes, false); }
    };
  }

  function saveBar(options) {
    options = options || {};
    var el = asElement(options.mount);
    if (!el) {
      el = document.createElement("div");
      var host = asElement(options.container) || document.body;
      host.appendChild(el);
    }
    el.className = "mc-save-bar";
    el.hidden = options.hidden !== false;
    var actions = options.actions || [];
    var countHtml = options.showCount ? '<span class="mc-save-count" hidden>0</span>' : '';
    var buttonsHtml = "";
    for (var i = 0; i < actions.length; i++) {
      var action = actions[i] || {};
      var cls = dialogButtonClass(action.variant || action.kind).replace("mc-btn", "mc-btn mc-btn-sm");
      buttonsHtml += '<button type="button" class="' + cls + '" data-mc-save-action="' + esc(action.id || String(i)) + '">' + esc(action.label || "Save") + '</button>';
    }
    el.innerHTML = '<div class="mc-save-copy">' + countHtml +
      '<span class="mc-save-note"><strong data-mc-save-title>' + esc(options.note || "Unsaved changes") + '</strong>' +
      '<span data-mc-save-detail>' + esc(options.detail || "") + '</span></span></div>' +
      '<div class="mc-save-actions">' + buttonsHtml + '</div>';
    var countEl = el.querySelector(".mc-save-count");
    var titleEl = el.querySelector("[data-mc-save-title]");
    var detailEl = el.querySelector("[data-mc-save-detail]");
    el.addEventListener("click", function (event) {
      var button = event.target && event.target.closest ? event.target.closest("[data-mc-save-action]") : null;
      if (!button) return;
      if (typeof options.onAction === "function") options.onAction(button.getAttribute("data-mc-save-action"), event);
    });
    return {
      element: el,
      show: function () { el.hidden = false; },
      hide: function () { el.hidden = true; },
      setCount: function (value) {
        if (!countEl) return;
        var has = value !== null && value !== undefined && value !== false && Number(value) > 0;
        countEl.hidden = !has;
        if (has) countEl.textContent = String(value);
      },
      setNote: function (title, detail) {
        if (titleEl && title !== undefined) titleEl.textContent = String(title);
        if (detailEl && detail !== undefined) detailEl.textContent = String(detail);
      }
    };
  }

  function unsavedGuard(options) {
    options = options || {};
    var dirty = false;
    function setDirty(value) {
      value = !!value;
      if (dirty === value) return;
      dirty = value;
      if (typeof options.onChange === "function") {
        try { options.onChange(dirty); } catch (e) {}
      }
    }
    function confirmLeave(overrides) {
      if (!dirty) return Promise.resolve(true);
      overrides = overrides || {};
      return confirmAction({
        eyebrow: overrides.eyebrow || options.eyebrow || "",
        title: overrides.title || options.title || "Discard unsaved changes?",
        message: overrides.message || options.message || "Unsaved changes will be lost.",
        confirmLabel: overrides.confirmLabel || options.confirmLabel || "Discard",
        cancelLabel: overrides.cancelLabel || options.cancelLabel || "Keep editing",
        danger: true
      }).then(function (ok) {
        if (ok && options.resetOnConfirm !== false) setDirty(false);
        return ok;
      });
    }
    function beforeUnload(event) {
      if (!dirty) return;
      event.preventDefault();
      event.returnValue = "";
      return "";
    }
    if (options.beforeUnload !== false) window.addEventListener("beforeunload", beforeUnload);
    return {
      setDirty: setDirty,
      isDirty: function () { return dirty; },
      reset: function () { setDirty(false); },
      confirmLeave: confirmLeave,
      dispose: function () {
        if (options.beforeUnload !== false) window.removeEventListener("beforeunload", beforeUnload);
      }
    };
  }

  var api = {
    configure: configure,
    esc: esc,
    request: request,
    api: request,
    session: session,
    login: login,
    logout: logout,
    managerMode: managerMode,
    reboot: reboot,
    launcherUrl: launcherUrl,
    setUnauthorizedHandler: setUnauthorizedHandler,
    icon: icon,
    toast: toast,
    copy: copy,
    openDialog: openDialog,
    closeDialog: closeDialog,
    closeAllDialogs: closeAllDialogs,
    dialog: dialog,
    confirm: confirmAction,
    nav: nav,
    authScreen: authScreen,
    authFlow: authFlow,
    restartNotice: restartNotice,
    saveBar: saveBar,
    showOverlay: showRebootOverlay,
    hideOverlay: hideRebootOverlay,
    unsaved: unsavedGuard,
    poll: poll,
    enhance: enhance,
    applyTheme: applyTheme,
    topbar: topbar,
    theme: readTheme,
    themeControl: {
      init: initTheme,
      apply: applyTheme,
      get: readTheme,
      onChange: onThemeChange
    },
    format: {
      bytes: bytes,
      number: number,
      duration: duration,
      uptime: uptime,
      relativeTime: relativeTime,
      dateTime: dateTime,
      date: dateOnly,
      shortDateTime: shortDateTime,
      time: timeOnly
    }
  };
  api.auth = {
    configure: configure,
    session: session,
    login: login,
    logout: logout,
    setUnauthorizedHandler: setUnauthorizedHandler
  };
  window.McmpyUI = api;
})();
