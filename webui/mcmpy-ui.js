/* Shared browser helpers for mcmpy installed apps. */
(function () {
  "use strict";

  var THEME_KEY = "mcmpy:webui:theme";
  var unauthorizedHandler = null;

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (ch) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch];
    });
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
      headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(options.body === undefined || options.body === null ? {} : options.body);
    }
    return fetch(path, init).then(function (response) {
      return response.text().then(function (text) {
        var doc = {};
        if (text) {
          try { doc = JSON.parse(text); } catch (e) { doc = { error: text }; }
        }
        if (!response.ok) {
          var error = new Error(doc.error || ("Request failed (" + response.status + ")"));
          error.status = response.status;
          error.doc = doc;
          if (response.status === 401 && path.indexOf("/api/session") !== 0 && !options.allowUnauthorized) {
            error.unauthorized = true;
            var handler = options.onUnauthorized || unauthorizedHandler;
            if (handler) handler();
          }
          throw error;
        }
        return doc;
      });
    });
  }

  function session() {
    return request("/api/session", { allowUnauthorized: true });
  }

  function login(password) {
    return request("/api/session", {
      method: "POST",
      body: { password: password },
      allowUnauthorized: true
    });
  }

  function logout() {
    return request("/api/session", { method: "DELETE", allowUnauthorized: true });
  }

  function managerMode() {
    return request("/api/manager", { method: "POST", body: {} });
  }

  function reboot() {
    return request("/api/reboot", { method: "POST", body: {} });
  }

  function setUnauthorizedHandler(fn) {
    unauthorizedHandler = fn;
  }

  function readTheme() {
    var pref = "system";
    try { pref = window.localStorage.getItem(THEME_KEY) || "system"; } catch (e) {}
    return pref;
  }

  function applyTheme(pref) {
    if (pref !== "light" && pref !== "dark" && pref !== "system") pref = "system";
    var dark = pref === "dark" || (
      pref === "system" && window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches
    );
    document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
    document.documentElement.setAttribute("data-theme-pref", pref);
    try { window.localStorage.setItem(THEME_KEY, pref); } catch (e) {}
    var meta = document.querySelector && document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", dark ? "#0d1210" : "#f3f1eb");
    var buttons = document.querySelectorAll ? document.querySelectorAll("[data-theme-choice]") : [];
    for (var i = 0; i < buttons.length; i++) {
      buttons[i].classList.toggle("active", buttons[i].getAttribute("data-theme-choice") === pref);
    }
    return pref;
  }

  applyTheme(readTheme());

  if (window.matchMedia) {
    try {
      var media = window.matchMedia("(prefers-color-scheme: dark)");
      var onMedia = function () {
        if ((document.documentElement.getAttribute("data-theme-pref") || "system") === "system") {
          applyTheme("system");
        }
      };
      if (media.addEventListener) media.addEventListener("change", onMedia);
      else if (media.addListener) media.addListener(onMedia);
    } catch (e) {}
  }

  document.addEventListener("click", function (event) {
    var target = event.target;
    if (!target || !target.closest) return;
    var button = target.closest("[data-theme-choice]");
    if (!button) return;
    applyTheme(button.getAttribute("data-theme-choice"));
    var menu = button.closest("details");
    if (menu) menu.removeAttribute("open");
    var account = document.getElementById("accountMenu");
    if (account && account.contains && account.contains(button)) account.removeAttribute("open");
    event.preventDefault();
    if (event.stopImmediatePropagation) event.stopImmediatePropagation();
    else event.stopPropagation();
  });

  document.addEventListener("DOMContentLoaded", function () {
    applyTheme(document.documentElement.getAttribute("data-theme-pref") || readTheme());
  });

  window.McmpyUI = {
    esc: esc,
    request: request,
    api: request,
    session: session,
    login: login,
    logout: logout,
    managerMode: managerMode,
    reboot: reboot,
    setUnauthorizedHandler: setUnauthorizedHandler,
    applyTheme: applyTheme,
    theme: readTheme
  };
})();