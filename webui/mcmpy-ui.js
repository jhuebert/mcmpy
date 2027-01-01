/* Shared mcmpy browser helpers. Optional, explicit, and free of automatic startup side effects. */
(function () {
  "use strict";

  var THEME_KEY = "mcmpy:webui:theme";
  var config = {
    sessionPath: "/api/session",
    managerPath: "/api/manager",
    rebootPath: "/api/reboot",
    iconsPath: "/mcmpy-icons.svg"
  };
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
        config[key] = String(options[key]);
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

  function applyTheme(pref) {
    if (pref !== "light" && pref !== "dark" && pref !== "system") pref = "system";
    var resolved = resolveTheme(pref);
    document.documentElement.setAttribute("data-mc-theme", resolved);
    document.documentElement.setAttribute("data-mc-theme-pref", pref);
    try { window.localStorage.setItem(THEME_KEY, pref); } catch (e) {}
    var meta = document.querySelector && document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", resolved === "dark" ? "#0d1210" : "#f3f1eb");
    var buttons = document.querySelectorAll ? document.querySelectorAll("[data-mc-theme-choice]") : [];
    for (var i = 0; i < buttons.length; i++) {
      buttons[i].classList.toggle("active", buttons[i].getAttribute("data-mc-theme-choice") === pref);
    }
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
        var button = target.closest("[data-mc-theme-choice]");
        if (!button) return;
        applyTheme(button.getAttribute("data-mc-theme-choice"));
        var menu = button.closest("details");
        if (menu) menu.removeAttribute("open");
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

  function confirmAction(options) {
    options = options || {};
    if (!document.createElement("dialog").showModal) {
      return Promise.resolve(window.confirm(String(options.message || options.title || "Continue?")));
    }
    return new Promise(function (resolve) {
      var dialog = document.createElement("dialog");
      dialog.className = "mc-dialog";
      var form = document.createElement("form");
      form.className = "mc-dialog-form";
      form.method = "dialog";
      var head = document.createElement("div");
      head.className = "mc-dialog-head";
      var titleWrap = document.createElement("div");
      var title = document.createElement("h2");
      title.textContent = String(options.title || "Confirm");
      titleWrap.appendChild(title);
      if (options.subtitle) {
        var sub = document.createElement("p");
        sub.textContent = String(options.subtitle);
        titleWrap.appendChild(sub);
      }
      head.appendChild(titleWrap);
      var body = document.createElement("div");
      body.className = "mc-dialog-body";
      var message = document.createElement("p");
      message.className = "mc-dialog-copy";
      message.textContent = String(options.message || "");
      body.appendChild(message);
      var foot = document.createElement("div");
      foot.className = "mc-dialog-foot";
      var cancel = document.createElement("button");
      cancel.type = "submit";
      cancel.value = "cancel";
      cancel.className = "mc-btn mc-btn-ghost";
      cancel.textContent = String(options.cancelLabel || "Cancel");
      var ok = document.createElement("button");
      ok.type = "submit";
      ok.value = "ok";
      ok.className = "mc-btn " + (options.danger ? "mc-btn-danger mc-btn-solid" : "mc-btn-primary");
      ok.textContent = String(options.confirmLabel || "Confirm");
      foot.appendChild(cancel);
      foot.appendChild(ok);
      form.appendChild(head);
      form.appendChild(body);
      form.appendChild(foot);
      dialog.appendChild(form);
      dialog.addEventListener("close", function () {
        var accepted = dialog.returnValue === "ok";
        if (dialog.parentNode) dialog.parentNode.removeChild(dialog);
        resolve(accepted);
      });
      document.body.appendChild(dialog);
      dialog.showModal();
    });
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
    var units = options.binary === false ? ["B", "kB", "MB", "GB"] : ["B", "KiB", "MiB", "GiB"];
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
    setUnauthorizedHandler: setUnauthorizedHandler,
    icon: icon,
    toast: toast,
    copy: copy,
    openDialog: openDialog,
    closeDialog: closeDialog,
    confirm: confirmAction,
    poll: poll,
    enhance: enhance,
    applyTheme: applyTheme,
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
      relativeTime: relativeTime,
      dateTime: dateTime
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
