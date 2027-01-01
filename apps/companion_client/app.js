(function () {
  "use strict";

  var MP = window.MeshCoreProtocol;
  var $ = function (id) { return document.getElementById(id); };
  var viewEl = $("viewBody");

  var COMPANIONS = [];
  var link = null;
  var data = emptyData();
  var topbar = null;
  var nav = null;
  var auth = null;

  function emptyData() {
    return {
      selfInfo: null,
      deviceInfo: null,
      contacts: {},
      channels: [],
      convos: {},
      activeConvo: null,
      activeContact: null,
      tab: "chats",
      chatSearch: "",
      contactSearch: "",
      contactFilter: "all",
      mapSelection: null,
      pendingAcks: {},
      orphanAcks: {},
      nextMessageId: 1,
      settings: null,
      settingsLoading: false,
      settingsError: "",
      openGroups: {},
      cliLog: [],
      loginWaiters: [],
      messagesReceived: 0
    };
  }

  // -- basic helpers ---------------------------------------------------------

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (ch) {
      return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[ch];
    });
  }

  function showToast(message, isError) {
    McmpyUI.toast(message, isError ? "error" : "ok", {timeout: isError ? 4800 : 3200});
  }

  function bytesToB64(bytes) {
    var s = "";
    for (var i = 0; i < bytes.length; i++) s += String.fromCharCode(bytes[i]);
    return btoa(s);
  }

  function b64ToBytes(text) {
    var raw = atob(text);
    var out = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  }

  function shortKey(value, chars) {
    var text = String(value || "");
    var n = chars || 12;
    return text.length > n ? text.slice(0, n) + "..." : text;
  }

  function fmtTime(epoch) {
    if (!epoch) return "";
    return McmpyUI.format.time(epoch, {seconds: false});
  }

  function fmtDateTime(epoch) {
    if (!epoch) return "Never";
    return McmpyUI.format.shortDateTime(epoch);
  }

  function fmtUptime(seconds) {
    return McmpyUI.format.uptime(seconds);
  }

  function fmtKB(value) {
    if (value == null) return "n/a";
    return McmpyUI.format.bytes(Number(value) * 1024, {
      binary: true,
      units: ["B", "KB", "MB", "GB"],
      digits: Number(value) >= 1024 ? 2 : 0
    });
  }

  function byteLength(text) {
    return MP.utf8(text).length;
  }

  function avatarText(name) {
    var clean = String(name || "?").trim();
    if (!clean) return "?";
    var parts = clean.split(/\s+/);
    if (parts.length > 1) return (parts[0][0] + parts[1][0]).toUpperCase();
    return clean.slice(0, 2).toUpperCase();
  }

  function typeName(type) {
    return {1: "Chat", 2: "Repeater", 3: "Room", 4: "Sensor"}[type] || ("Type " + type);
  }

  function typeClass(type) {
    if (type === MP.ADV_TYPE.REPEATER) return "repeater";
    if (type === MP.ADV_TYPE.ROOM) return "room";
    return "";
  }

  function transportLabels(entry) {
    var out = [];
    if (entry.port != null) out.push("TCP :" + entry.port);
    if (entry.ble) out.push("BLE " + (entry.ble_name || ""));
    if (!out.length) out.push("Not exposed");
    return out;
  }

  function capabilityChips(meta) {
    var out = [];
    var c = meta.companion || meta;
    if (c.port != null) out.push('<span class="mc-badge mc-badge-info">TCP :' + esc(c.port) + '</span>');
    if (c.ble) out.push('<span class="mc-badge mc-badge-info">BLE</span>');
    out.push('<span class="mc-badge">' + esc(c.role === "admin" ? "Admin role" : "Client role") + '</span>');
    if (c.read_only) out.push('<span class="mc-badge mc-badge-warn">Read-only</span>');
    if (c.allow_secrets === false) out.push('<span class="mc-badge mc-badge-warn">Secrets hidden</span>');
    if (c.allow_cli) out.push('<span class="mc-badge mc-badge-ok">CLI enabled</span>');
    return out.join(" ");
  }

  function pageHead(eyebrow, title, description, actions) {
    return '<div class="mc-page-head"><div><span class="mc-eyebrow">' + esc(eyebrow) + '</span><h1>' + esc(title) + '</h1>' +
      (description ? '<p>' + esc(description) + '</p>' : '') + '</div>' +
      (actions ? '<div class="mc-page-actions">' + actions + '</div>' : '') + '</div>';
  }

  // -- HTTP, picker and connection lifecycle ---------------------------------

  function api(path, method, doc) {
    return McmpyUI.request(path, {method: method || "GET", body: doc});
  }

  function renderPicker(message, isError) {
    var count = COMPANIONS.length;
    var countText = count
      ? (count + (count === 1 ? " local companion" : " local companions"))
      : "No local companions found";
    var cards = COMPANIONS.length ? COMPANIONS.map(function (c) {
      return '<article class="companion-card">' +
        '<span class="mc-avatar lg">' + esc(avatarText(c.name)) + '</span>' +
        '<div class="companion-info"><h3>' + esc(c.name) + '</h3>' +
        '<div class="mc-tag-row">' + capabilityChips({companion: c}) + '</div>' +
        '<span class="key mc-mono">' + esc(c.pubkey) + '</span></div>' +
        '<button type="button" class="mc-btn mc-btn-primary" data-action="connect" data-pubkey="' + esc(c.pubkey) + '">Connect</button></article>';
    }).join("") : '<div class="mc-empty-state compact"><div class="mc-empty-icon">' + McmpyUI.icon("apps") + '</div>' +
      '<strong>No exposed companions</strong><p>No live companion on this device has TCP or BLE enabled. Add one in the Companions app or enable a companion transport in another app, then refresh. Headless companions are not listed.</p></div>';
    viewEl.innerHTML =
      pageHead("Companion Client", "Local companions",
        "These companions are live on this device and expose TCP, BLE or both. The web client talks to them in-process, without opening a network connection. No client state is stored on the device.",
        '<button type="button" class="mc-btn mc-btn-secondary" data-action="refresh-picker">' + McmpyUI.icon("refresh") + 'Refresh</button>') +
      '<p id="pickerMessage" class="mc-banner ' + (isError ? "mc-banner-danger" : "mc-banner-info") + '"' +
      (message ? "" : " hidden") + '>' + esc(message || "") + '</p>' +
      '<div class="mc-toolbar"><span class="mc-toolbar-note" id="companionCount">' + esc(countText) + '</span></div>' +
      '<div id="companionList" class="companion-list">' + cards + '</div>' +
      '<section class="mc-panel picker-warning"><h2>One client at a time</h2>' +
      '<p>Connecting uses the companion\'s single client slot. A phone or other client connected over TCP or BLE is disconnected when this web client connects. A new browser tab takes over from the previous one.</p>' +
      '<p>Read-only and secret permissions come from the companion\'s own configuration. Messages, drafts and unread marks disappear when this page reloads.</p></section>';
  }

  function showPickerError(message) {
    var el = $("pickerMessage");
    if (!el) {
      renderPicker(message, true);
      return;
    }
    el.hidden = false;
    el.className = "mc-banner mc-banner-danger";
    el.textContent = message;
  }

  async function loadPicker(message) {
    if (link) forgetConnection();
    link = null;
    data = emptyData();
    renderHead();
    updateNav();
    renderPicker("", false);
    try {
      var result = await api("/api/companions");
      COMPANIONS = result.companions || [];
    } catch (e) {
      if (e && e.unauthorized) return;
      COMPANIONS = [];
      renderPicker(message || e.message || String(e), !message);
      return;
    }
    renderPicker(message || "", false);
  }

  async function refreshPicker() {
    try {
      var result = await api("/api/companions");
      COMPANIONS = result.companions || [];
      renderPicker("", false);
    } catch (e) {
      showPickerError(e.message || String(e));
    }
  }


  // -- connection and SSE ----------------------------------------------------

  function forgetConnection() {
    if (!link) return;
    link.closing = true;
    if (link.streamAbort) { try { link.streamAbort.abort(); } catch (e) {} }
    if (link.reconnectTimer) { clearTimeout(link.reconnectTimer); link.reconnectTimer = null; }
    try { link.protocol.close("Disconnected"); } catch (e) {}
    link = null;
  }

  function endConnection(reason) {
    var old = link;
    if (!old) return;
    old.closing = true;
    if (old.streamAbort) { try { old.streamAbort.abort(); } catch (e) {} }
    if (old.reconnectTimer) { clearTimeout(old.reconnectTimer); old.reconnectTimer = null; }
    try { old.protocol.close(reason || "Disconnected"); } catch (e) {}
    link = null;
    data = emptyData();
    renderHead();
    updateNav();
    var msg = reason || "Companion connection closed";
    setTimeout(function () { loadPicker(msg); }, 0);
  }

  function setConnectionStatus(text, tone) {
    if (link) {
      link.statusText = text;
      link.statusTone = tone || "";
    }
    var el = $("connStatus");
    if (!el) return;
    el.className = "status-pill " + (tone || "");
    var label = el.querySelector("[data-status-text]");
    if (label) label.textContent = text;
  }

  function renderHead() {
    var host = $("companionHead");
    if (!host) return;
    if (!link) {
      host.innerHTML = "";
      return;
    }
    var c = link.meta.companion || link.meta;
    var statusText = link.statusText || "Connecting";
    var tone = link.statusTone || "";
    host.innerHTML =
      '<div class="companion-head">' +
      '<div class="companion-head-main">' +
      '<button type="button" class="mc-icon-btn" data-action="back-picker" aria-label="Disconnect and choose another companion" title="Disconnect and choose another companion">' +
      McmpyUI.icon("chevron-left") + '</button>' +
      '<span class="mc-avatar">' + esc(avatarText(c.name)) + '</span>' +
      '<div class="companion-head-info"><strong>' + esc(c.name || "Companion") + '</strong>' +
      '<span class="mc-mono">' + esc(transportLabels(c).join(" + ") + " / " + shortKey(link.pubkey, 12)) + '</span></div>' +
      '<div class="companion-head-actions">' +
      '<span id="connStatus" class="status-pill ' + esc(tone) + '"><i></i><span data-status-text>' + esc(statusText) + '</span></span>' +
      '<button type="button" class="mc-btn mc-btn-sm mc-btn-secondary" data-action="disconnect">Disconnect</button>' +
      '</div></div>' +
      '<div id="capabilityRow" class="capability-row">' + capabilityChips(link.meta) + '</div>' +
      '</div>';
  }

  function setupProtocol(target) {
    var protocol = new MP.CompanionProtocol(function (payload) {
      if (!link || link !== target || target.closing) return Promise.reject(new Error("Disconnected"));
      return api("/api/bridge/" + encodeURIComponent(target.token) + "/send", "POST", {
        frames: [bytesToB64(payload)]
      });
    });
    protocol.on("message", function (msg) {
      if (link === target) handleIncomingMessage(msg, target);
    });
    protocol.on("ack", function (info) {
      if (link === target) handleAck(info, target);
    });
    protocol.on("advert", function (info) {
      if (link !== target) return;
      if (info.isNew && info.contact) {
        data.contacts[info.contact.pubkey] = info.contact;
        showToast("New contact: " + (info.contact.name || shortKey(info.contact.pubkey)));
        if (data.tab === "contacts") updateContactRows();
        if (data.tab === "chats") updateChatRows();
      } else if (info.pubkey) {
        refreshContact(info.pubkey, target, true);
      }
    });
    protocol.on("contactChanged", function (pubkey) {
      if (link === target) refreshContact(pubkey, target, true);
    });
    protocol.on("login", function (info) {
      if (link === target) handleLoginPush(info, target);
    });
    protocol.on("pathDiscovered", function () {
      if (link === target) showToast("Path discovery response received");
    });
    protocol.on("binaryResponse", function () {
      if (link === target) showToast("Binary response received");
    });
    protocol.on("push", function (info) {
      if (link !== target) return;
      if (info.code === MP.PUSH.STATUS_RESPONSE) showToast("Status response received");
      if (info.code === MP.PUSH.TELEMETRY_RESPONSE) showToast("Telemetry response received");
    });
    protocol.on("error", function (err) {
      if (link === target) showToast(err.message || "Companion protocol error", true);
    });
    target.protocol = protocol;
  }

  async function connectTo(companion) {
    if (link) await disconnectCurrent(false);
    viewEl.innerHTML = '<div class="empty-chat"><div class="mc-boot-mark" aria-hidden="true"><span></span><span></span><span></span><i></i></div><h3>Connecting to ' + esc(companion.name) + '</h3><p>Starting an in-process companion session.</p></div>';
    renderHead();
    updateNav();
    var result;
    try {
      result = await api("/api/bridge", "POST", {pubkey: companion.pubkey});
    } catch (e) {
      if (e && e.unauthorized) return;
      await loadPicker(e.message || String(e));
      return;
    }
    data = emptyData();
    var target = {
      token: result.token,
      pubkey: result.pubkey,
      meta: {companion: result.companion},
      statusText: "Connecting",
      statusTone: "syncing",
      lastSeq: 0,
      initialized: false,
      syncing: false,
      opening: false,
      attaching: false,
      closing: false,
      reconnectTimer: null,
      streamAbort: null
    };
    link = target;
    setupProtocol(target);
    renderHead();
    updateNav();
    attachStream(target);
  }

  function attachStream(target) {
    if (!target || link !== target || target.closing || target.attaching) return;
    target.attaching = true;
    target.reconnectTimer = null;
    if (target.streamAbort) { try { target.streamAbort.abort(); } catch (e) {} }
    var ctrl = new AbortController();
    target.streamAbort = ctrl;
    var url = "/api/bridge/" + encodeURIComponent(target.token) + "/events?since=" + target.lastSeq;
    fetch(url, {
      method: "GET",
      credentials: "same-origin",
      headers: {"Accept": "text/event-stream"},
      signal: ctrl.signal
    }).then(async function (response) {
      if (link !== target || target.closing) return;
      if (response.status === 401) {
        if (auth) auth.expire();
        return;
      }
      if (!response.ok || !response.body) {
        var message = "Companion connection failed";
        try {
          var doc = await response.json();
          if (doc.error) message = doc.error;
        } catch (e) {}
        endConnection(message);
        return;
      }
      target.attaching = false;
      if (target.initialized) setConnectionStatus("Connected", "online");
      try {
        await readEventStream(target, response);
      } catch (e) {}
      if (link !== target || target.closing) return;
      scheduleReconnect(target);
    }).catch(function () {
      target.attaching = false;
      if (link !== target || target.closing) return;
      scheduleReconnect(target);
    });
  }

  function scheduleReconnect(target) {
    if (!target || link !== target || target.closing || target.reconnectTimer) return;
    setConnectionStatus("Reconnecting", "syncing");
    target.reconnectTimer = setTimeout(function () {
      target.reconnectTimer = null;
      attachStream(target);
    }, 1200);
  }

  async function readEventStream(target, response) {
    var reader = response.body.getReader();
    var decoder = new TextDecoder();
    var buf = "";
    while (true) {
      var chunk = await reader.read();
      if (chunk.done) break;
      if (link !== target || target.closing) {
        try { reader.cancel(); } catch (e) {}
        return;
      }
      buf += decoder.decode(chunk.value, {stream: true});
      var cut;
      while ((cut = buf.indexOf("\n\n")) >= 0) {
        var block = buf.slice(0, cut);
        buf = buf.slice(cut + 2);
        dispatchSSEBlock(target, block);
        if (link !== target || target.closing) {
          try { reader.cancel(); } catch (e) {}
          return;
        }
      }
    }
  }

  function dispatchSSEBlock(target, block) {
    var eventName = "message";
    var dataLines = [];
    var lines = block.split("\n");
    for (var i = 0; i < lines.length; i++) {
      var line = lines[i].replace(/\r$/, "");
      if (!line || line.charAt(0) === ":") continue;
      if (line.indexOf("event:") === 0) eventName = line.slice(6).trim();
      else if (line.indexOf("data:") === 0) dataLines.push(line.slice(5).trim());
    }
    if (!dataLines.length) return;
    var info;
    try { info = JSON.parse(dataLines.join("\n")); } catch (e) { return; }
    if (eventName === "ready") {
      if (!target.initialized && !target.syncing) initializeSession(target);
      else if (target.initialized) setConnectionStatus("Connected", "online");
      return;
    }
    if (eventName === "frame") {
      if (typeof info.seq === "number" && info.seq > target.lastSeq) target.lastSeq = info.seq;
      try {
        target.protocol.handlePayload(b64ToBytes(info.data));
      } catch (e) {
        showToast(e.message || "Could not decode companion frame", true);
      }
      return;
    }
    if (eventName === "closed") {
      endConnection(info.reason || "Companion session closed");
    }
  }

  async function initializeSession(target) {
    target.syncing = true;
    setConnectionStatus("Syncing", "syncing");
    try {
      await target.protocol.start();
      ensureLink(target);
      data.selfInfo = target.protocol.selfInfo;
      data.deviceInfo = target.protocol.deviceInfo;
      await refreshContacts(target);
      await refreshChannels(target);
      ensureLink(target);
      target.initialized = true;
      target.syncing = false;
      setConnectionStatus("Connected", "online");
      render();
      target.protocol.drainMessages();
      target.protocol.getTime().then(function (seconds) {
        if (link !== target) return;
        data.deviceTime = seconds;
      }).catch(function () {});
    } catch (e) {
      if (link !== target) return;
      target.syncing = false;
      setConnectionStatus("Sync failed", "error");
      showToast("Initial sync failed: " + (e.message || e), true);
      viewEl.innerHTML = '<div class="empty-chat"><h3>Could not sync with this companion</h3><p>' + esc(e.message || e) + '</p><p class="mc-subtle fine-print">Disconnect and try again, or check the companion role and ACL.</p></div>';
    }
  }

  function ensureLink(target) {
    if (link !== target || target.closing) throw new Error("Disconnected");
  }

  async function disconnectCurrent(remote) {
    var old = link;
    if (old) {
      old.closing = true;
      if (old.streamAbort) { try { old.streamAbort.abort(); } catch (e) {} }
      if (old.reconnectTimer) { clearTimeout(old.reconnectTimer); old.reconnectTimer = null; }
      try { old.protocol.close("Disconnected"); } catch (e) {}
    }
    link = null;
    data = emptyData();
    renderHead();
    updateNav();
    if (remote && old) {
      try { await api("/api/bridge/" + encodeURIComponent(old.token), "DELETE"); } catch (e) {}
    }
  }

  async function userDisconnect() {
    await disconnectCurrent(true);
    await loadPicker();
  }

  // -- shared data changes ---------------------------------------------------

  async function refreshContacts(target) {
    var contacts = await target.protocol.getContacts();
    ensureLink(target);
    var next = {};
    for (var i = 0; i < contacts.length; i++) next[contacts[i].pubkey] = contacts[i];
    data.contacts = next;
    updateConversationTitles();
    return contacts;
  }

  async function refreshContact(pubkey, target, quiet) {
    if (!target || link !== target) return;
    try {
      var contact = await target.protocol.getContact(pubkey);
      if (link !== target) return;
      data.contacts[contact.pubkey] = contact;
      updateConversationTitles();
      if (data.tab === "contacts" && !data.activeContact) updateContactRows();
      if (data.tab === "map") renderView();
    } catch (e) {
      if (!quiet) showToast(e.message, true);
    }
  }

  async function refreshChannels(target) {
    var channels = await target.protocol.getChannels();
    ensureLink(target);
    data.channels = channels;
    updateConversationTitles();
    return channels;
  }

  function contactKey(contact) {
    return (contact.type === MP.ADV_TYPE.REPEATER ? "repeater:" : "dm:") + contact.pubkey;
  }

  function channelKey(index) {
    return "channel:" + index;
  }

  function channelAt(index) {
    for (var i = 0; i < data.channels.length; i++) if (data.channels[i].index === index) return data.channels[i];
    return {index: index, name: "", secret: ""};
  }

  function contactByPrefix(prefix) {
    for (var key in data.contacts) {
      if (data.contacts.hasOwnProperty(key) && data.contacts[key].prefix === prefix) return data.contacts[key];
    }
    return null;
  }

  function contactByKey(pubkey) {
    return data.contacts[pubkey] || null;
  }

  function ensureConvo(kind, key, title, target) {
    var convo = data.convos[key];
    if (!convo) {
      convo = {
        key: key,
        kind: kind,
        title: title || "Conversation",
        target: target,
        messages: [],
        console: [],
        unread: 0,
        muted: false,
        loggedIn: false,
        hasConnectionChecked: false,
        draft: "",
        messageSearch: "",
        searchOpen: false,
        loginError: ""
      };
      data.convos[key] = convo;
    }
    if (title) convo.title = title;
    if (target != null) convo.target = target;
    return convo;
  }

  function updateConversationTitles() {
    for (var key in data.convos) {
      if (!data.convos.hasOwnProperty(key)) continue;
      var convo = data.convos[key];
      if (convo.kind === "dm" || convo.kind === "repeater") {
        var contact = data.contacts[convo.target];
        if (contact) convo.title = contact.name || shortKey(contact.pubkey);
      } else if (convo.kind === "channel") {
        var ch = channelAt(convo.target);
        convo.title = ch.name ? "# " + ch.name : "Channel " + convo.target;
      }
    }
    if (data.activeConvo && data.convos[data.activeConvo]) {
      if (data.tab === "chats") updateConversationHeader();
    }
  }

  function totalUnread() {
    var count = 0;
    for (var key in data.convos) {
      if (data.convos.hasOwnProperty(key) && !data.convos[key].muted) count += data.convos[key].unread || 0;
    }
    return count;
  }

  function updateUnreadBadge() {
    if (!nav) return;
    var count = totalUnread();
    nav.setBadge("chats", count > 99 ? "99+" : String(count || ""), {hidden: !count});
  }

  function updateNav() {
    if (!nav) return;
    nav.setActive(link ? data.tab : "picker");
    updateUnreadBadge();
  }

  function addMessage(convo, msg) {
    msg.id = data.nextMessageId++;
    convo.messages.push(msg);
    if (convo.messages.length > 500) convo.messages.shift();
    return msg;
  }

  function addConsole(convo, entry) {
    entry.id = data.nextMessageId++;
    convo.console.push(entry);
    if (convo.console.length > 400) convo.console.shift();
    return entry;
  }

  // -- incoming frames -------------------------------------------------------

  function handleIncomingMessage(msg, target) {
    if (link !== target) return;
    data.messagesReceived++;
    if (msg.kind === "channel") {
      var ch = channelAt(msg.channelIndex);
      var title = ch.name ? "# " + ch.name : "Channel " + msg.channelIndex;
      var cconvo = ensureConvo("channel", channelKey(msg.channelIndex), title, msg.channelIndex);
      addMessage(cconvo, {
        dir: "in",
        text: msg.body,
        rawText: msg.text,
        sender: msg.sender,
        timestamp: msg.timestamp || Math.floor(Date.now() / 1000),
        snr: msg.snr,
        pathLen: msg.pathLen,
        txtType: msg.txtType
      });
      conversationActivity(cconvo);
      return;
    }
    if (msg.kind === "channel_data") {
      var dch = channelAt(msg.channelIndex);
      var dconvo = ensureConvo("channel", channelKey(msg.channelIndex), dch.name ? "# " + dch.name : "Channel " + msg.channelIndex, msg.channelIndex);
      addMessage(dconvo, {
        dir: "in",
        text: "[binary channel data, type " + msg.dataType + ", " + msg.data.length + " bytes]",
        timestamp: Math.floor(Date.now() / 1000),
        snr: msg.snr,
        pathLen: msg.pathLen,
        txtType: 0,
        binary: true
      });
      conversationActivity(dconvo);
      return;
    }
    if (msg.kind !== "contact") return;
    var contact = contactByPrefix(msg.contactPrefix);
    if (!contact) {
      var unknownKey = "unknown:" + msg.contactPrefix;
      var unknown = ensureConvo("unknown", unknownKey, "Unknown " + shortKey(msg.contactPrefix.toUpperCase(), 8), msg.contactPrefix);
      addMessage(unknown, {dir: "in", text: msg.text, timestamp: msg.timestamp || Math.floor(Date.now() / 1000), snr: msg.snr, pathLen: msg.pathLen, txtType: msg.txtType});
      conversationActivity(unknown);
      refreshContacts(target).then(function () {
        if (link === target && data.tab === "chats") updateChatRows();
      }).catch(function () {});
      return;
    }
    if (contact.type === MP.ADV_TYPE.ROOM) {
      showToast("A room server replied. Room servers are not supported.");
      return;
    }
    if (contact.type === MP.ADV_TYPE.REPEATER) {
      var rkey = contactKey(contact);
      var rconvo = ensureConvo("repeater", rkey, contact.name || shortKey(contact.pubkey), contact.pubkey);
      addConsole(rconvo, {
        dir: "out",
        text: msg.text,
        timestamp: msg.timestamp || Math.floor(Date.now() / 1000),
        txtType: msg.txtType,
        kind: msg.txtType === MP.TXT_TYPE.CLI_DATA || msg.txtType === MP.TXT_TYPE.CLI_COMMAND ? "cli" : "message"
      });
      conversationActivity(rconvo);
      return;
    }
    if (contact.type === MP.ADV_TYPE.CHAT) {
      var key = contactKey(contact);
      var convo = ensureConvo("dm", key, contact.name || shortKey(contact.pubkey), contact.pubkey);
      addMessage(convo, {
        dir: "in",
        text: msg.text,
        timestamp: msg.timestamp || Math.floor(Date.now() / 1000),
        snr: msg.snr,
        pathLen: msg.pathLen,
        txtType: msg.txtType
      });
      conversationActivity(convo);
      return;
    }
    showToast("Message from " + typeName(contact.type) + " contact ignored");
  }

  function conversationActivity(convo) {
    var visible = data.tab === "chats" && data.activeConvo === convo.key;
    if (!visible && !convo.muted) convo.unread++;
    updateUnreadBadge();
    if (visible) {
      if (convo.kind === "repeater") updateRepeaterLog(convo);
      else if (convo.kind === "unknown") updateUnknownMessages(convo);
      else updateMessageList(convo);
    } else if (data.tab === "chats" && !data.activeConvo) {
      updateChatRows();
    }
  }

  function handleAck(info, target) {
    if (link !== target) return;
    var key = String(info.ack);
    var pending = data.pendingAcks[key];
    if (!pending) {
      data.orphanAcks[key] = info;
      var keys = Object.keys(data.orphanAcks);
      if (keys.length > 24) delete data.orphanAcks[keys[0]];
      return;
    }
    applyAck(pending, info);
  }

  function applyAck(pending, info) {
    delete data.pendingAcks[String(info.ack)];
    delete data.orphanAcks[String(info.ack)];
    var convo = data.convos[pending.key];
    if (!convo) return;
    for (var i = 0; i < convo.messages.length; i++) {
      if (convo.messages[i].id === pending.id) {
        convo.messages[i].status = "delivered in " + info.tripMs + " ms";
        if (convo.messages[i].ack === info.ack) break;
      }
    }
    if (data.tab === "chats" && data.activeConvo === convo.key) updateMessageList(convo);
    else if (data.tab === "chats" && !data.activeConvo) updateChatRows();
  }

  function waitForLogin(prefix, timeoutMs) {
    var waiter = {prefix: prefix};
    waiter.promise = new Promise(function (resolve, reject) {
      waiter.resolve = resolve;
      waiter.reject = reject;
      waiter.timer = setTimeout(function () {
        var idx = data.loginWaiters.indexOf(waiter);
        if (idx >= 0) data.loginWaiters.splice(idx, 1);
        reject(new Error("Login did not finish in time"));
      }, timeoutMs || 12000);
    });
    waiter.cancel = function () {
      clearTimeout(waiter.timer);
      var idx = data.loginWaiters.indexOf(waiter);
      if (idx >= 0) data.loginWaiters.splice(idx, 1);
    };
    data.loginWaiters.push(waiter);
    return waiter;
  }

  function handleLoginPush(info, target) {
    if (link !== target) return;
    var remaining = [];
    for (var i = 0; i < data.loginWaiters.length; i++) {
      var waiter = data.loginWaiters[i];
      if (waiter.prefix === info.prefix) {
        clearTimeout(waiter.timer);
        if (info.ok) waiter.resolve(info);
        else waiter.reject(new Error("Login failed. Check the repeater password."));
      } else remaining.push(waiter);
    }
    data.loginWaiters = remaining;
    for (var key in data.convos) {
      if (!data.convos.hasOwnProperty(key)) continue;
      var convo = data.convos[key];
      if (convo.kind === "repeater") {
        var contact = data.contacts[convo.target];
        if (contact && contact.prefix === info.prefix) {
          convo.loggedIn = !!info.ok;
          addConsole(convo, {dir: "system", text: info.ok ? "Login accepted. Repeater console ready." : "Login failed.", timestamp: Math.floor(Date.now() / 1000)});
          if (data.tab === "chats" && data.activeConvo === convo.key) renderView();
        }
      }
    }
  }

  // -- tabs and rendering ----------------------------------------------------

  function renderTabs() {
    updateNav();
  }

  function switchTab(tab) {
    if (!link) {
      loadPicker("Choose a local companion first.");
      return;
    }
    if (data.tab === tab && !data.activeConvo && !data.activeContact) return;
    data.tab = tab;
    data.activeConvo = null;
    data.activeContact = null;
    renderTabs();
    render();
    if (tab === "device" && !data.settings && !data.settingsLoading) loadSettings();
    if (tab === "map") {
      ensureMapSelection();
      renderView();
    }
    try { window.scrollTo(0, 0); } catch (e) {}
  }

  function render() {
    if (!link) return;
    renderHead();
    renderTabs();
    renderView();
    updateUnreadBadge();
  }

  function renderView() {
    if (!link) return;
    if (data.tab === "chats") {
      if (data.activeConvo && data.convos[data.activeConvo]) renderConversation(data.convos[data.activeConvo]);
      else renderChats();
    } else if (data.tab === "contacts") {
      if (data.activeContact) renderContactDetail(data.activeContact);
      else renderContacts();
    } else if (data.tab === "channels") {
      renderChannels();
    } else if (data.tab === "map") {
      renderMap();
    } else if (data.tab === "device") {
      renderDevice();
    }
  }

  // -- chats -----------------------------------------------------------------

  function renderChats() {
    viewEl.innerHTML =
      pageHead("Chats", "Conversations", "Direct messages and channel conversations in this tab",
        '<button type="button" class="mc-btn mc-btn-sm" data-action="new-chat">' + McmpyUI.icon("plus") + 'New chat</button>') +
      '<div class="mc-toolbar"><input id="chatSearch" class="mc-input mc-toolbar-search" type="search" placeholder="Search conversations and loaded messages" value="' + esc(data.chatSearch) + '"></div>' +
      '<div id="chatRows" class="conversation-list"></div>';
    updateChatRows();
  }

  function convoLines(convo) {
    if (convo.kind === "repeater") return convo.console;
    return convo.messages;
  }

  function lastActivity(convo) {
    var lines = convoLines(convo);
    for (var i = lines.length - 1; i >= 0; i--) if (lines[i].timestamp) return lines[i].timestamp;
    return 0;
  }

  function previewText(convo) {
    var lines = convoLines(convo);
    if (!lines.length) return "No messages yet";
    var last = lines[lines.length - 1];
    if (convo.kind === "repeater") return (last.dir === "cmd" ? "> " : "") + (last.text || "");
    return last.text || "";
  }

  function updateChatRows() {
    var host = $("chatRows");
    if (!host) return;
    var query = (data.chatSearch || "").trim().toLowerCase();
    var list = [];
    for (var key in data.convos) {
      if (!data.convos.hasOwnProperty(key)) continue;
      var convo = data.convos[key];
      if (!convoLines(convo).length) continue;
      if (query) {
        var found = convo.title.toLowerCase().indexOf(query) >= 0;
        if (!found) {
          var lines = convoLines(convo);
          for (var j = lines.length - 1; j >= 0; j--) {
            if ((lines[j].text || "").toLowerCase().indexOf(query) >= 0) { found = true; break; }
          }
        }
        if (!found) continue;
      }
      list.push(convo);
    }
    list.sort(function (a, b) { return lastActivity(b) - lastActivity(a); });
    if (!list.length) {
      host.innerHTML = '<div class="mc-empty-state compact"><h3>' + (query ? "No matches" : "No conversations yet") + '</h3><p>' +
        (query ? "Search covers conversation names and messages already loaded in this tab." : "Open a contact to send a direct message, or browse channels to join a channel conversation.") +
        '</p>' + (!query ? '<div class="mc-form-actions" style="justify-content:center;margin-top:12px"><button type="button" class="mc-btn mc-btn-sm" data-action="new-chat">Open contacts</button><button type="button" class="mc-btn mc-btn-sm" data-action="go-channels">Browse channels</button></div>' : "") + '</div>';
      return;
    }
    host.innerHTML = list.map(function (convo) {
      var cls = (convo.unread ? " unread" : "") + (convo.muted ? " muted" : "");
      var avatarCls = convo.kind === "channel" ? "channel" : (convo.kind === "repeater" ? "repeater" : "");
      return '<button type="button" class="conversation-row' + cls + '" data-action="open-convo" data-key="' + esc(convo.key) + '">' +
        '<span class="mc-avatar ' + avatarCls + '">' + esc(convo.kind === "channel" ? "#" : avatarText(convo.title)) + '</span>' +
        '<span class="conv-info"><span class="conv-title-line"><span class="conv-title">' + esc(convo.title) + '</span>' +
        '<span class="conv-time">' + esc(fmtTime(lastActivity(convo))) + '</span></span>' +
        '<span class="conv-preview">' + esc(previewText(convo)) + '</span></span>' +
        '<span class="conv-meta">' + (convo.muted ? '<span class="muted-icon">Muted</span>' : "") +
        (convo.unread && !convo.muted ? '<span class="unread-dot">' + (convo.unread > 99 ? "99+" : convo.unread) + '</span>' : "") + '</span></button>';
    }).join("");
  }

  function openConversation(convo) {
    data.tab = "chats";
    data.activeConvo = convo.key;
    convo.unread = 0;
    convo.searchOpen = false;
    convo.messageSearch = "";
    renderTabs();
    render();
    if (convo.kind === "repeater") checkRepeaterConnection(convo);
    try { window.scrollTo(0, 0); } catch (e) {}
  }

  async function checkRepeaterConnection(convo) {
    if (convo.hasConnectionChecked || !link) return;
    convo.hasConnectionChecked = true;
    var target = link;
    try {
      await target.protocol.request(MP.cmd.hasConnection(convo.target), {
        done: function (f) { return f[0] === MP.RESP.OK; },
        timeoutMs: 3000
      });
      if (link !== target) return;
      convo.loggedIn = true;
      if (data.tab === "chats" && data.activeConvo === convo.key) renderView();
    } catch (e) {
      if (link !== target) return;
      if (e.code !== 2) convo.loggedIn = false;
    }
  }

  function updateConversationHeader() {
    var convo = data.activeConvo && data.convos[data.activeConvo];
    if (!convo) return;
    var titleEl = document.querySelector("[data-chat-title]");
    if (titleEl) titleEl.textContent = convo.title;
    var subEl = document.querySelector("[data-chat-sub]");
    if (subEl) subEl.textContent = chatSubtitle(convo);
  }

  function chatSubtitle(convo) {
    if (convo.kind === "channel") return "Channel " + convo.target;
    var contact = data.contacts[convo.target];
    if (convo.kind === "repeater") return convo.loggedIn ? "Repeater console / logged in" : "Repeater console / logged out";
    if (contact) {
      var path = contact.outPath.unknown ? "path unknown" : (contact.outPath.hops + " hop" + (contact.outPath.hops === 1 ? "" : "s"));
      return typeName(contact.type) + " / " + path;
    }
    if (convo.kind === "unknown") return "Unknown sender prefix";
    return "";
  }

  function renderConversation(convo) {
    if (convo.kind === "repeater") {
      renderRepeaterConversation(convo);
      return;
    }
    var canSend = convo.kind === "dm" || convo.kind === "channel";
    var searchBar = convo.searchOpen
      ? '<div class="search-inline"><input id="chatMsgSearch" type="search" placeholder="Search messages in this conversation" value="' + esc(convo.messageSearch) + '"></div>'
      : "";
    var composer = canSend
      ? '<form id="chatForm" class="composer" data-key="' + esc(convo.key) + '">' +
        '<textarea id="chatInput" rows="1" maxlength="600" placeholder="' + (convo.kind === "channel" ? "Message channel" : "Message contact") + '">' + esc(convo.draft) + '</textarea>' +
        '<button type="submit" class="mc-btn mc-btn-primary" id="chatSendBtn">Send</button></form>'
      : '<div class="composer-note">This sender is not in the contact list. Refresh contacts before replying.</div>';
    viewEl.innerHTML =
      '<div class="chat-screen">' +
      '<div class="chat-head">' +
      '<button type="button" class="mc-icon-btn" data-action="back-chats" aria-label="Back to chats">' + McmpyUI.icon("chevron-left") + '</button>' +
      '<span class="mc-avatar ' + (convo.kind === "channel" ? "channel" : "") + '">' + esc(convo.kind === "channel" ? "#" : avatarText(convo.title)) + '</span>' +
      '<div class="chat-head-info"><strong data-chat-title>' + esc(convo.title) + '</strong><span data-chat-sub>' + esc(chatSubtitle(convo)) + '</span></div>' +
      '<button type="button" class="mc-icon-btn" data-action="toggle-chat-search" data-key="' + esc(convo.key) + '" aria-label="Search messages" title="Search messages">' + McmpyUI.icon("search") + '</button>' +
      '<button type="button" class="mc-icon-btn" data-action="toggle-mute" data-key="' + esc(convo.key) + '" aria-label="Mute conversation" title="' + (convo.muted ? "Unmute" : "Mute") + '"><svg class="mc-icon" viewBox="0 0 24 24" aria-hidden="true">' + (convo.muted ? '<path d="M3 3l18 18M18 8a6 6 0 00-9.3-5.2M6 9v3l-2 4h12M10 20a2 2 0 004 0"/>' : '<path d="M6 9v3l-2 4h16l-2-4V9a6 6 0 10-12 0zM10 20a2 2 0 004 0"/>') + '</svg></button>' +
      '</div>' + searchBar +
      '<div id="messageList" class="message-list"></div>' + composer + '</div>';
    updateMessageList(convo);
    autosizeComposer();
    if (!convo.searchOpen) scrollMessagesToEnd();
  }

  function filteredMessages(convo) {
    var query = (convo.messageSearch || "").trim().toLowerCase();
    if (!query) return convo.messages;
    return convo.messages.filter(function (m) {
      return (m.text || "").toLowerCase().indexOf(query) >= 0 || (m.sender || "").toLowerCase().indexOf(query) >= 0;
    });
  }

  function messageMeta(msg) {
    var bits = [];
    if (msg.timestamp) bits.push(fmtTime(msg.timestamp));
    if (msg.dir === "out" && msg.status) bits.push(msg.status);
    if (msg.snr != null && Math.abs(msg.snr) > 0.001) bits.push((msg.snr > 0 ? "+" : "") + msg.snr.toFixed(1) + " dB");
    if (msg.pathLen === 0xFF) bits.push("flood");
    else if (msg.pathLen === 0) bits.push("direct");
    return bits;
  }

  function updateMessageList(convo) {
    var host = $("messageList");
    if (!host) return;
    var list = filteredMessages(convo);
    if (!list.length) {
      host.innerHTML = '<div class="empty-chat"><h3>' + (convo.messageSearch ? "No matching messages" : "No messages yet") + '</h3><p>' +
        (convo.messageSearch ? "Search covers only messages loaded in this tab." : "Send the first message. History is never stored on the node or in the browser.") + '</p></div>';
      return;
    }
    host.innerHTML = list.map(function (msg) {
      var mine = msg.dir === "out";
      var sender = convo.kind === "channel" && !mine && msg.sender ? '<div class="message-sender">' + esc(msg.sender) + '</div>' : "";
      var meta = messageMeta(msg).map(function (part) { return "<span>" + esc(part) + "</span>"; }).join("");
      return '<div class="message' + (mine ? " mine" : "") + '"><div class="message-bubble">' + sender + esc(msg.text) + '</div><div class="message-meta">' + meta + '</div></div>';
    }).join("");
    if (!convo.messageSearch) scrollMessagesToEnd();
  }

  function updateUnknownMessages(convo) {
    updateMessageList(convo);
  }

  function scrollMessagesToEnd() {
    var host = $("messageList");
    if (host) host.scrollTop = host.scrollHeight;
    try { window.scrollTo(0, document.body.scrollHeight); } catch (e) {}
  }

  function autosizeComposer() {
    var input = $("chatInput");
    if (!input || input.tagName !== "TEXTAREA") return;
    input.style.height = "auto";
    input.style.height = Math.min(130, Math.max(40, input.scrollHeight)) + "px";
  }

  function validateTextLength(text, limit) {
    if (!text) throw new Error("Enter a message first");
    if (byteLength(text) > (limit || 160)) throw new Error("Message is too long. Keep it to " + (limit || 160) + " UTF-8 bytes.");
  }

  async function sendChatMessage(convo, text) {
    var target = link;
    if (!target) return;
    text = String(text || "").trim();
    validateTextLength(text, 160);
    if (convo.kind === "dm") {
      var contact = data.contacts[convo.target];
      if (!contact) throw new Error("Contact is no longer available");
      var sent = await target.protocol.sendText(convo.target, text, MP.TXT_TYPE.PLAIN);
      ensureLink(target);
      var msg = addMessage(convo, {
        dir: "out",
        text: text,
        timestamp: Math.floor(Date.now() / 1000),
        txtType: MP.TXT_TYPE.PLAIN,
        status: "sent",
        ack: sent.ack || 0
      });
      if (sent.ack) {
        var pending = {key: convo.key, id: msg.id};
        data.pendingAcks[String(sent.ack)] = pending;
        if (data.orphanAcks[String(sent.ack)]) applyAck(pending, data.orphanAcks[String(sent.ack)]);
      }
    } else if (convo.kind === "channel") {
      await target.protocol.sendChannelText(convo.target, text);
      ensureLink(target);
      addMessage(convo, {dir: "out", text: text, timestamp: Math.floor(Date.now() / 1000), txtType: MP.TXT_TYPE.PLAIN});
    } else {
      throw new Error("This conversation cannot send messages");
    }
    convo.draft = "";
    updateMessageList(convo);
    if (data.tab === "chats" && !data.activeConvo) updateChatRows();
  }

  function renderRepeaterConversation(convo) {
    var body;
    if (!convo.loggedIn) {
      body = '<div class="console-wrap"><div class="login-card"><h2>Repeater login</h2>' +
        '<p class="mc-muted">Log in before sending remote CLI commands. This client supports repeaters only, not room servers.</p>' +
        '<form id="repeaterLoginForm" class="form-stack" data-pubkey="' + esc(convo.target) + '">' +
        '<label class="mc-field"><span>Repeater password</span><input id="repeaterPassword" type="password" autocomplete="off" placeholder="Password"></label>' +
        (convo.loginError ? '<p class="mc-form-error">' + esc(convo.loginError) + '</p>' : "") +
        '<button type="submit" class="mc-btn mc-btn-primary" id="repeaterLoginBtn">Log in</button></form></div>' +
        (convo.console.length ? consoleHtml(convo) : "") + '</div>';
    } else {
      body = '<div class="console-wrap">' +
        '<div class="mc-form-actions"><button type="button" class="mc-btn mc-btn-sm" data-action="repeater-logout" data-key="' + esc(convo.key) + '">Log out</button>' +
        '<span class="mc-muted" style="font-size:12px">Remote CLI output appears here and is not stored.</span></div>' +
        consoleHtml(convo) + '</div>' +
        '<form id="repeaterCommandForm" class="composer" data-key="' + esc(convo.key) + '">' +
        '<textarea id="chatInput" rows="1" maxlength="160" placeholder="Repeater command">' + esc(convo.draft) + '</textarea>' +
        '<button type="submit" class="mc-btn mc-btn-primary">Run</button></form>';
    }
    viewEl.innerHTML =
      '<div class="chat-screen">' +
      '<div class="chat-head">' +
      '<button type="button" class="mc-icon-btn" data-action="back-chats" aria-label="Back to chats">' + McmpyUI.icon("chevron-left") + '</button>' +
      '<span class="mc-avatar repeater">R</span>' +
      '<div class="chat-head-info"><strong data-chat-title>' + esc(convo.title) + '</strong><span data-chat-sub>' + esc(chatSubtitle(convo)) + '</span></div>' +
      '<button type="button" class="mc-icon-btn" data-action="toggle-mute" data-key="' + esc(convo.key) + '" aria-label="Mute console" title="' + (convo.muted ? "Unmute" : "Mute") + '"><svg class="mc-icon" viewBox="0 0 24 24" aria-hidden="true">' + (convo.muted ? '<path d="M3 3l18 18M18 8a6 6 0 00-9.3-5.2M6 9v3l-2 4h12M10 20a2 2 0 004 0"/>' : '<path d="M6 9v3l-2 4h16l-2-4V9a6 6 0 10-12 0zM10 20a2 2 0 004 0"/>') + '</svg></button>' +
      '</div>' + body + '</div>';
    autosizeComposer();
    scrollConsoleToEnd();
  }

  function consoleHtml(convo) {
    var entries = convo.console;
    var content = entries.length
      ? entries.map(function (e) {
          var cls = e.dir === "cmd" ? "mine" : (e.dir === "system" ? "system" : "out");
          var label = e.dir === "cmd" ? "command" : (e.dir === "system" ? "system" : (e.kind === "message" ? "message" : "output"));
          return '<div class="console-entry ' + cls + '"><span class="meta">' + esc(label + " " + fmtTime(e.timestamp)) + '</span>' +
            (e.dir === "cmd" ? '<span class="cmd">' + esc(e.text) + '</span>' : '<span class="out">' + esc(e.text) + '</span>') + '</div>';
        }).join("")
      : '<span class="out">No console activity yet.</span>';
    return '<div id="repeaterLog" class="console-log">' + content + '</div>';
  }

  function updateRepeaterLog(convo) {
    var old = $("repeaterLog");
    if (!old) { renderView(); return; }
    var wrap = document.createElement("div");
    wrap.innerHTML = consoleHtml(convo);
    old.replaceWith(wrap.firstChild);
    scrollConsoleToEnd();
  }

  function scrollConsoleToEnd() {
    var host = $("repeaterLog");
    if (host) host.scrollTop = host.scrollHeight;
  }

  async function sendRepeaterCommand(convo, text) {
    var target = link;
    if (!target) return;
    if (!convo.loggedIn) throw new Error("Log in to the repeater first");
    text = String(text || "").trim();
    if (!text) throw new Error("Enter a command");
    if (byteLength(text) > 160) throw new Error("Command is too long (160 bytes maximum)");
    addConsole(convo, {dir: "cmd", text: text, timestamp: Math.floor(Date.now() / 1000)});
    convo.draft = "";
    renderView();
    await target.protocol.sendText(convo.target, text, MP.TXT_TYPE.CLI_COMMAND);
  }

  // -- contacts --------------------------------------------------------------

  function sortedContacts() {
    var list = [];
    for (var key in data.contacts) {
      if (data.contacts.hasOwnProperty(key)) list.push(data.contacts[key]);
    }
    list.sort(function (a, b) { return (a.name || a.pubkey).localeCompare(b.name || b.pubkey); });
    return list;
  }

  function renderContacts() {
    viewEl.innerHTML =
      pageHead("Contacts", "Saved contacts", sortedContacts().length + " saved on this companion",
        '<button type="button" class="mc-btn mc-btn-sm" data-action="add-contact">' + McmpyUI.icon("plus") + 'Add</button>' +
        '<button type="button" class="mc-btn mc-btn-sm mc-btn-secondary" data-action="import-contact">Import</button>') +
      '<div class="mc-toolbar"><input id="contactSearch" class="mc-input mc-toolbar-search" type="search" placeholder="Search name or public key" value="' + esc(data.contactSearch) + '"></div>' +
      '<div id="contactRows" class="contact-list"></div>';
    updateContactRows();
  }

  function updateContactRows() {
    var host = $("contactRows");
    if (!host) return;
    var query = (data.contactSearch || "").trim().toLowerCase();
    var list = sortedContacts().filter(function (c) {
      return !query || (c.name || "").toLowerCase().indexOf(query) >= 0 || c.pubkey.toLowerCase().indexOf(query) >= 0;
    });
    if (!list.length) {
      host.innerHTML = '<div class="mc-empty-state compact"><h3>' + (query ? "No matching contacts" : "No contacts yet") + '</h3><p>' +
        (query ? "Try a different name or public key prefix." : "Contacts can arrive from adverts or be added and imported here.") + '</p></div>';
      return;
    }
    host.innerHTML = list.map(function (c) {
      var badges = '<span class="mc-badge">' + esc(typeName(c.type)) + '</span>';
      if (c.type === MP.ADV_TYPE.REPEATER && c.flags & 0x10) badges += '<span class="mc-badge mc-badge-ok">CLI</span>';
      var sub = shortKey(c.pubkey, 16);
      if (c.outPath && !c.outPath.unknown) sub += " / " + c.outPath.hops + " hop" + (c.outPath.hops === 1 ? "" : "s");
      return '<button type="button" class="contact-row" data-action="open-contact" data-key="' + esc(c.pubkey) + '">' +
        '<span class="mc-avatar ' + typeClass(c.type) + '">' + esc(avatarText(c.name)) + '</span>' +
        '<span class="info"><span class="name">' + esc(c.name || "(unnamed)") + '</span><span class="sub mc-mono">' + esc(sub) + '</span></span>' +
        '<span class="badges">' + badges + '</span></button>';
    }).join("");
  }

  function contactDetailHtml(contact) {
    var room = contact.type === MP.ADV_TYPE.ROOM;
    var actions = "";
    if (contact.type === MP.ADV_TYPE.CHAT) {
      actions += '<button type="button" class="mc-btn mc-btn-primary" data-action="contact-chat" data-key="' + esc(contact.pubkey) + '">Open chat</button>';
    } else if (contact.type === MP.ADV_TYPE.REPEATER) {
      actions += '<button type="button" class="mc-btn mc-btn-primary" data-action="contact-repeater" data-key="' + esc(contact.pubkey) + '">Open console</button>';
    }
    actions += '<button type="button" class="mc-btn" data-action="contact-share" data-key="' + esc(contact.pubkey) + '">Share advert</button>' +
      '<button type="button" class="mc-btn" data-action="contact-export" data-key="' + esc(contact.pubkey) + '">Export contact</button>' +
      '<button type="button" class="mc-btn" data-action="contact-reset-path" data-key="' + esc(contact.pubkey) + '">Reset path</button>' +
      '<button type="button" class="mc-btn" data-action="contact-discover" data-key="' + esc(contact.pubkey) + '">Discover path</button>' +
      '<button type="button" class="mc-btn mc-btn-danger" data-action="contact-remove" data-key="' + esc(contact.pubkey) + '">Remove</button>';
    var pathText = contact.outPath.unknown ? "Unknown (flood)" : contact.outPath.hops + " hops, " + contact.outPath.hashSize + "-byte hashes" + (contact.outPath.bytes.length ? " / " + MP.hex(contact.outPath.bytes) : "");
    var pos = (contact.latitude || contact.longitude) ? contact.latitude.toFixed(6) + ", " + contact.longitude.toFixed(6) : "Not set";
    return '<div class="contact-detail"><div class="detail-hero"><span class="mc-avatar ' + typeClass(contact.type) + '">' + esc(avatarText(contact.name)) + '</span>' +
      '<div class="detail-hero-info"><h1>' + esc(contact.name || "(unnamed)") + '</h1><span class="mc-mono">' + esc(contact.pubkey) + '</span></div></div>' +
      (room ? '<p class="room-note">Room servers are not supported by this client. This contact stays visible so its type is clear, but it cannot be logged into or opened as a conversation.</p>' : "") +
      '<div class="action-grid">' + actions + '</div>' +
      '<div class="details-card"><dl class="rows">' +
      '<div class="row"><dt>Type</dt><dd>' + esc(typeName(contact.type)) + '</dd></div>' +
      '<div class="row"><dt>Flags</dt><dd class="mc-mono">0x' + Number(contact.flags).toString(16).padStart(2, "0") + (contact.flags & 0x10 ? " / remote CLI" : "") + '</dd></div>' +
      '<div class="row"><dt>Out path</dt><dd class="mc-mono">' + esc(pathText) + '</dd></div>' +
      '<div class="row"><dt>Last advert</dt><dd>' + esc(fmtDateTime(contact.lastAdvert)) + '</dd></div>' +
      '<div class="row"><dt>Last modified</dt><dd>' + esc(fmtDateTime(contact.lastModified)) + '</dd></div>' +
      '<div class="row"><dt>Position</dt><dd>' + esc(pos) + '</dd></div></dl></div></div>';
  }

  function renderContactDetail(pubkey) {
    var contact = contactByKey(pubkey);
    if (!contact) {
      data.activeContact = null;
      renderContacts();
      return;
    }
    viewEl.innerHTML =
      '<div class="chat-head"><button type="button" class="mc-icon-btn" data-action="back-contacts" aria-label="Back to contacts">' + McmpyUI.icon("chevron-left") + '</button>' +
      '<div class="chat-head-info"><strong>Contact</strong><span>Saved on the companion</span></div></div>' +
      contactDetailHtml(contact);
  }

  function openContact(pubkey) {
    data.activeContact = pubkey;
    renderView();
    try { window.scrollTo(0, 0); } catch (e) {}
  }

  function openContactConversation(pubkey) {
    var contact = contactByKey(pubkey);
    if (!contact) return;
    if (contact.type === MP.ADV_TYPE.ROOM) {
      showToast("Room servers are not supported", true);
      return;
    }
    if (contact.type === MP.ADV_TYPE.CHAT) {
      var dm = ensureConvo("dm", contactKey(contact), contact.name || shortKey(contact.pubkey), contact.pubkey);
      openConversation(dm);
    } else if (contact.type === MP.ADV_TYPE.REPEATER) {
      var rep = ensureConvo("repeater", contactKey(contact), contact.name || shortKey(contact.pubkey), contact.pubkey);
      openConversation(rep);
    } else {
      showToast("This contact type has no conversation view", true);
    }
  }

  function openChannelModal(index) {
    index = (index == null) ? firstEmptyChannel() : index;
    if (index == null) {
      showToast("All 40 channel slots are in use", true);
      return;
    }
    var ch = channelAt(index);
    var secret = (ch.secret && ch.secret !== "00000000000000000000000000000000") ? ch.secret : "";
    var options = "";
    for (var i = 0; i < MP.MAX_CHANNELS; i++) {
      var item = channelAt(i);
      options += '<option value="' + i + '"' + (i === index ? " selected" : "") + '>Channel ' + i + (item.name ? " / " + esc(item.name) : " / empty") + '</option>';
    }
    var hiddenNote = link.meta.companion.allow_secrets === false
      ? '<p class="mc-field-help">The companion hides channel secrets. Enter the full key again to change this channel.</p>' : "";
    McmpyUI.dialog({
      eyebrow: "Channels",
      title: ch.name ? "Edit channel" : "Add channel",
      subtitle: "A channel key is 16 bytes (32 hex digits).",
      body: '<div class="mc-stack form-stack">' +
        '<div class="mc-field"><label for="channelIndex">Slot</label><select id="channelIndex">' + options + '</select></div>' +
        '<div class="mc-field"><label for="channelName">Name (31 bytes maximum)</label><input id="channelName" maxlength="31" value="' + esc(ch.name) + '" placeholder="team"></div>' +
        '<div class="mc-field"><label for="channelSecret">Secret key (hex)</label><input id="channelSecret" class="mc-mono" value="' + esc(secret) + '" placeholder="32 hex digits">' + hiddenNote + '</div>' +
        '</div>',
      buttons: [
        {label: "Cancel", value: null, variant: "ghost", dismiss: true},
        {label: "Save channel", variant: "primary", submit: true}
      ],
      onMount: function (dialog) {
        var select = dialog.querySelector("#channelIndex");
        select.addEventListener("change", function () {
          var chosen = channelAt(Number(select.value));
          dialog.querySelector("#channelName").value = chosen.name || "";
          dialog.querySelector("#channelSecret").value = (chosen.secret && chosen.secret !== "00000000000000000000000000000000") ? chosen.secret : "";
        });
      },
      onSubmit: async function (form) {
        var target = link;
        if (!target) throw new Error("Companion disconnected");
        var idx = Number(form.querySelector("#channelIndex").value);
        var name = form.querySelector("#channelName").value.trim();
        var secretValue = form.querySelector("#channelSecret").value.trim();
        if (!name) throw new Error("Channel name is required");
        if (byteLength(name) > 31) throw new Error("Channel name is too long");
        if (!/^[0-9a-fA-F]{32}$/.test(secretValue)) throw new Error("Secret key must be 32 hex digits");
        await target.protocol.setChannel(idx, name, secretValue);
        await refreshChannels(target);
        showToast("Channel saved");
        renderView();
        return true;
      }
    });
  }

  function firstEmptyChannel() {
    for (var i = 0; i < MP.MAX_CHANNELS; i++) if (!channelAt(i).name) return i;
    return null;
  }

  function openAddContactModal() {
    McmpyUI.dialog({
      eyebrow: "Contacts",
      title: "Add contact",
      subtitle: "Add a contact by public key. Room servers are not offered as a contact type.",
      body: '<div class="mc-stack form-stack">' +
        '<div class="mc-field"><label for="addContactKey">Public key (64 hex digits)</label><input id="addContactKey" class="mc-mono" required placeholder="64 hex digits"></div>' +
        '<div class="mc-field"><label for="addContactName">Name</label><input id="addContactName" maxlength="31" placeholder="Name"></div>' +
        '<div class="mc-field"><label for="addContactType">Type</label><select id="addContactType"><option value="1">Chat</option><option value="2">Repeater</option><option value="4">Sensor</option></select></div>' +
        '</div>',
      buttons: [
        {label: "Cancel", value: null, variant: "ghost", dismiss: true},
        {label: "Add contact", variant: "primary", submit: true}
      ],
      onSubmit: async function (form) {
        var target = link;
        if (!target) throw new Error("Companion disconnected");
        var pubkey = form.querySelector("#addContactKey").value.trim();
        if (!/^[0-9a-fA-F]{64}$/.test(pubkey)) throw new Error("Public key must be 64 hex digits");
        var contact = {
          pubkey: pubkey.toLowerCase(),
          name: form.querySelector("#addContactName").value.trim(),
          type: Number(form.querySelector("#addContactType").value),
          flags: 0,
          latitude: 0,
          longitude: 0
        };
        await target.protocol.confirm(MP.cmd.addUpdateContact(contact));
        await refreshContacts(target);
        showToast("Contact added");
        renderView();
        return true;
      }
    });
  }

  function openImportContactModal() {
    McmpyUI.dialog({
      eyebrow: "Contacts",
      title: "Import contact",
      subtitle: "Paste the raw advert packet in hex.",
      body: '<div class="mc-stack form-stack">' +
        '<div class="mc-field"><label for="importContactRaw">Raw advert frame (hex)</label><textarea id="importContactRaw" class="mc-mono" rows="6" placeholder="Hex packet"></textarea></div>' +
        '</div>',
      buttons: [
        {label: "Cancel", value: null, variant: "ghost", dismiss: true},
        {label: "Import", variant: "primary", submit: true}
      ],
      onSubmit: async function (form) {
        var target = link;
        if (!target) throw new Error("Companion disconnected");
        var raw = form.querySelector("#importContactRaw").value;
        var bytes = MP.fromHex(raw);
        if (bytes.length < 98) throw new Error("Advert frame is too short");
        await target.protocol.confirm(MP.cmd.importContact(bytes));
        await refreshContacts(target);
        showToast("Contact imported");
        renderView();
        return true;
      }
    });
  }

  function showHexModal(title, description, hexText) {
    McmpyUI.dialog({
      eyebrow: "Hex export",
      title: title,
      subtitle: description,
      body: '<label class="mc-field"><span>Hex</span><textarea id="hexOutput" class="mc-mono" rows="7" readonly>' + esc(hexText) + '</textarea></label>',
      buttons: [
        {label: "Copy", value: null, variant: "secondary", validate: function () {
          McmpyUI.copy(hexText, {message: "Copied"}).catch(function () {});
          return false;
        }},
        {label: "Close", value: null, variant: "primary", dismiss: true}
      ]
    });
  }

  async function contactAction(action, pubkey) {
    var contact = contactByKey(pubkey);
    if (!contact) return;
    var target = link;
    try {
      if (action === "contact-chat") {
        openContactConversation(pubkey);
      } else if (action === "contact-repeater") {
        openContactConversation(pubkey);
      } else if (action === "contact-share") {
        await target.protocol.confirm(MP.cmd.shareContact(pubkey));
        showToast("Contact advert shared");
      } else if (action === "contact-export") {
        var raw = await target.protocol.exportContact(pubkey);
        showHexModal("Export contact", "Raw advert packet for this contact.", MP.hex(raw));
      } else if (action === "contact-reset-path") {
        var resetOk = await McmpyUI.confirm({
          title: "Reset learned path?",
          message: "Future messages for " + (contact.name || shortKey(pubkey)) + " may flood until a path is learned again.",
          confirmLabel: "Reset path",
          danger: true
        });
        if (!resetOk) return;
        await target.protocol.confirm(MP.cmd.resetPath(pubkey));
        await refreshContact(pubkey, target, true);
        showToast("Path reset");
        renderView();
      } else if (action === "contact-discover") {
        await target.protocol.request(MP.cmd.sendPathDiscovery(pubkey), {
          done: function (f) { return f[0] === MP.RESP.SENT; }
        });
        showToast("Path discovery sent");
      } else if (action === "contact-remove") {
        var removeOk = await McmpyUI.confirm({
          title: "Remove contact?",
          message: "Remove " + (contact.name || shortKey(pubkey)) + " from this companion?",
          confirmLabel: "Remove",
          danger: true
        });
        if (!removeOk) return;
        await target.protocol.confirm(MP.cmd.removeContact(pubkey));
        await refreshContacts(target);
        delete data.convos[contactKey(contact)];
        if (data.activeConvo === contactKey(contact)) data.activeConvo = null;
        data.activeContact = null;
        showToast("Contact removed");
        renderView();
      }
    } catch (e) { showToast(e.message || String(e), true); }
  }

  // -- channels --------------------------------------------------------------

  function renderChannels() {
    var readonly = link.meta.companion.read_only;
    var active = data.channels.filter(function (c) { return !!c.name; });
    var body;
    if (!active.length) {
      body = '<div class="mc-empty-state compact"><h3>No channels configured</h3><p>Add a channel and share its 16-byte key with the people who should read it.</p></div>';
    } else {
      body = active.map(function (ch) {
        var secret = ch.secret && ch.secret !== "00000000000000000000000000000000"
          ? '<div class="channel-key">key ' + esc(shortKey(ch.secret.toUpperCase(), 12)) + '</div>'
          : '<div class="channel-key">key hidden or empty</div>';
        return '<article class="channel-card"><span class="mc-avatar channel">#</span><div class="info"><h3>' + esc(ch.name) + '</h3>' +
          '<div class="sub">Channel slot ' + esc(ch.index) + '</div>' + secret + '</div>' +
          '<div class="channel-actions"><button type="button" class="mc-btn mc-btn-sm mc-btn-primary" data-action="channel-open" data-index="' + ch.index + '">Open</button>' +
          '<button type="button" class="mc-btn mc-btn-sm" data-action="channel-edit" data-index="' + ch.index + '"' + (readonly ? " disabled" : "") + '>Edit</button>' +
          '<button type="button" class="mc-btn mc-btn-sm mc-btn-danger" data-action="channel-remove" data-index="' + ch.index + '"' + (readonly ? " disabled" : "") + '>Remove</button></div></article>';
      }).join("");
    }
    viewEl.innerHTML = pageHead("Channels", "Channel slots", active.length + " of " + MP.MAX_CHANNELS + " channel slots configured",
      '<button type="button" class="mc-btn mc-btn-sm mc-btn-primary" data-action="channel-add"' + (readonly ? " disabled" : "") + '>Add channel</button>') +
      (readonly ? '<p class="mc-banner mc-banner-warn readonly-note">This companion session is read-only. Channels cannot be changed.</p>' : "") +
      '<div class="channel-list">' + body + '</div>';
  }

  async function channelAction(action, index) {
    index = Number(index);
    var ch = channelAt(index);
    if (action === "channel-open") {
      openConversation(ensureConvo("channel", channelKey(index), ch.name ? "# " + ch.name : "Channel " + index, index));
    } else if (action === "channel-edit") {
      openChannelModal(index);
    } else if (action === "channel-remove") {
      var removeOk = await McmpyUI.confirm({
        title: "Remove channel?",
        message: "Remove channel " + index + " (" + (ch.name || "empty") + ")? The key is erased from the companion.",
        confirmLabel: "Remove",
        danger: true
      });
      if (!removeOk) return;
      try {
        await link.protocol.setChannel(index, "", "00000000000000000000000000000000");
        await refreshChannels(link);
        showToast("Channel removed");
        renderView();
      } catch (e) { showToast(e.message || String(e), true); }
    }
  }

  // -- map -------------------------------------------------------------------

  function mapPositions() {
    var out = [];
    if (data.selfInfo && (data.selfInfo.latitude || data.selfInfo.longitude)) {
      out.push({key: "self", name: (data.selfInfo.name || "This node") + " (this node)", type: data.selfInfo.advType, latitude: data.selfInfo.latitude, longitude: data.selfInfo.longitude});
    }
    var list = sortedContacts();
    for (var i = 0; i < list.length; i++) {
      var c = list[i];
      if (c.latitude || c.longitude) out.push({key: c.pubkey, name: c.name || shortKey(c.pubkey), type: c.type, latitude: c.latitude, longitude: c.longitude});
    }
    return out;
  }

  function ensureMapSelection() {
    var positions = mapPositions();
    var match = null;
    for (var i = 0; i < positions.length; i++) if (positions[i].key === data.mapSelection) match = positions[i];
    if (match) return match;
    if (positions.length) {
      data.mapSelection = positions[0].key;
      return positions[0];
    }
    data.mapSelection = null;
    return null;
  }

  function renderMap() {
    var positions = mapPositions();
    var selected = ensureMapSelection();
    var mapHtml;
    if (!positions.length || !selected) {
      mapHtml = '<div class="mc-empty-state compact"><h3>No positions yet</h3><p>Set this node position under Device, or receive a contact advert carrying a position. This client does not fetch map tiles until a position exists.</p></div>';
    } else {
      var lat = Number(selected.latitude);
      var lon = Number(selected.longitude);
      var dLat = 0.012;
      var dLon = 0.02;
      var bbox = [lon - dLon, lat - dLat, lon + dLon, lat + dLat].join("%2C");
      var src = "https://www.openstreetmap.org/export/embed.html?bbox=" + bbox + "&layer=mapnik&marker=" + lat + "%2C" + lon;
      var ext = "https://www.openstreetmap.org/?mlat=" + lat + "&mlon=" + lon + "#map=14/" + lat + "/" + lon;
      mapHtml = '<div class="map-frame"><iframe title="OpenStreetMap for ' + esc(selected.name) + '" loading="lazy" referrerpolicy="no-referrer" src="' + src + '"></iframe></div>' +
        '<div class="mc-form-actions"><a class="mc-btn mc-btn-sm" href="' + ext + '" target="_blank" rel="noopener noreferrer">Open larger map</a>' +
        '<span class="map-help">' + esc(selected.name + " / " + lat.toFixed(6) + ", " + lon.toFixed(6)) + '</span></div>' +
        '<p class="map-help">Map tiles load directly from OpenStreetMap in this browser. The mcmpy node makes no internet or map request.</p>';
    }
    var rows = positions.map(function (p) {
      return '<button type="button" class="map-row' + (p.key === data.mapSelection ? " active" : "") + '" data-action="map-select" data-key="' + esc(p.key) + '">' +
        '<span><strong>' + esc(p.name) + '</strong><br><span class="sub mc-mono">' + p.latitude.toFixed(5) + ", " + p.longitude.toFixed(5) + '</span></span>' +
        '<span class="mc-badge">' + esc(typeName(p.type)) + '</span></button>';
    }).join("");
    viewEl.innerHTML = pageHead("Map", "Known positions", "Known positions from this node and its contacts") +
      '<div class="map-wrap">' + mapHtml + '<div class="map-list">' + rows + '</div></div>';
  }

  // -- device settings -------------------------------------------------------

  async function loadSettings() {
    var target = link;
    if (!target || data.settingsLoading) return;
    data.settingsLoading = true;
    data.settingsError = "";
    if (data.tab === "device") renderView();
    try {
      var p = target.protocol;
      var results = await Promise.all([
        p.request(MP.cmd.appStart(), {done: function (f) { return f[0] === MP.RESP.SELF_INFO; }}),
        p.request(MP.cmd.deviceQuery(), {done: function (f) { return f[0] === MP.RESP.DEVICE_INFO; }}),
        p.getTime(),
        p.getBatteryStorage(),
        p.getTuning(),
        p.getAutoAdd(),
        p.getDefaultScope(),
        p.getCustomVars(),
        p.getAllowedRepeatFreq(),
        p.getStats(0),
        p.getStats(1),
        p.getStats(2)
      ]);
      ensureLink(target);
      var selfInfo = MP.parseSelfInfo(results[0][results[0].length - 1]);
      var deviceInfo = MP.parseDeviceInfo(results[1][results[1].length - 1]);
      data.selfInfo = selfInfo;
      data.deviceInfo = deviceInfo;
      if (link.meta.companion) link.meta.companion.name = selfInfo.name || link.meta.companion.name;
      data.settings = {
        selfInfo: selfInfo,
        deviceInfo: deviceInfo,
        time: results[2],
        battery: results[3],
        tuning: results[4],
        autoAdd: results[5],
        defaultScope: results[6],
        vars: results[7],
        allowed: results[8],
        statsCore: results[9],
        statsRadio: results[10],
        statsPackets: results[11]
      };
      data.settingsLoading = false;
      renderHead();
      if (data.tab === "device") renderView();
    } catch (e) {
      if (link !== target) return;
      data.settingsLoading = false;
      data.settingsError = e.message || String(e);
      if (data.tab === "device") renderView();
    }
  }

  function settingsGroupOpen(group, defaultOpen) {
    if (data.openGroups.hasOwnProperty(group)) return data.openGroups[group];
    return !!defaultOpen;
  }

  function groupAttr(group, defaultOpen) {
    return settingsGroupOpen(group, defaultOpen) ? " open" : "";
  }

  function numberValue(value, fallback) {
    return value == null ? (fallback == null ? "" : fallback) : String(value);
  }

  function detailRow(label, value, mono) {
    return '<div class="row"><dt>' + esc(label) + '</dt><dd' + (mono ? ' class="mc-mono"' : '') + '>' + esc(value == null || value === "" ? "n/a" : value) + '</dd></div>';
  }

  function renderDevice() {
    if (!data.settings) {
      viewEl.innerHTML = pageHead("Device", "Device settings", "Companion settings and diagnostics") +
        '<div class="settings-wrap">' +
        (data.settingsLoading ? '<div class="mc-empty-state compact"><h3>Loading settings</h3><p>Reading identity, radio, position, diagnostics and advanced settings from the companion.</p></div>' :
          (data.settingsError ? '<div class="mc-banner mc-banner-danger">' + esc(data.settingsError) + '</div><div class="mc-form-actions"><button type="button" class="mc-btn mc-btn-primary" data-action="refresh-settings">Retry</button></div>' :
            '<div class="mc-empty-state compact"><h3>Settings not loaded</h3><p>Select Refresh to read the companion settings.</p><button type="button" class="mc-btn mc-btn-primary" data-action="refresh-settings">Load settings</button></div>')) +
        '</div>';
      return;
    }
    var s = data.settings;
    var self = s.selfInfo;
    var dev = s.deviceInfo;
    var meta = link.meta.companion;
    var ro = meta.read_only;
    var dis = ro ? " disabled" : "";
    var telemetry = self.telemetryModes || 0;
    var tBase = telemetry & 3;
    var tLoc = (telemetry >> 2) & 3;
    var tEnv = (telemetry >> 4) & 3;
    function telemetryOptions(selected) {
      return [0, 1, 2].map(function (v) {
        var label = v === 0 ? "Deny" : (v === 1 ? "Honour flags" : "Allow all");
        return '<option value="' + v + '"' + (v === selected ? " selected" : "") + '>' + label + '</option>';
      }).join("");
    }
    var allowed = s.allowed.map(function (r) { return (r.lowKhz === r.highKhz) ? (r.lowKhz / 1000).toFixed(3) + " MHz" : (r.lowKhz / 1000).toFixed(3) + " to " + (r.highKhz / 1000).toFixed(3) + " MHz"; }).join(", ") || "None reported";
    var varKeys = Object.keys(s.vars || {});
    var varChips = varKeys.length ? varKeys.map(function (k) { return '<span class="var-chip">' + esc(k + ":" + s.vars[k]) + '</span>'; }).join("") : '<span class="mc-muted">No custom variables</span>';
    var cliLog = data.cliLog.length ? data.cliLog.map(function (entry) {
      return '<div><span class="cli-cmd">' + (entry.cmd ? "> " + esc(entry.cmd) : "") + '</span>' + (entry.out ? '\n' + esc(entry.out) : "") + '</div>';
    }).join("") : '<span class="mc-muted">No CLI commands yet.</span>';
    var stats = Object.assign({}, s.statsCore, s.statsRadio, s.statsPackets);
    var storagePct = s.battery.storageTotalKb ? Math.round(s.battery.storageUsedKb * 100 / s.battery.storageTotalKb) : 0;
    viewEl.innerHTML = pageHead("Device", "Device settings",
      (self.name || "Companion") + " / " + (dev.model || "mcmpy") + " / " + (dev.version || ""),
      '<button type="button" class="mc-btn mc-btn-sm" data-action="refresh-settings">' + McmpyUI.icon("refresh") + 'Refresh</button>') +
      '<div class="settings-wrap">' +
      (ro ? '<p class="mc-banner mc-banner-warn">This companion session is read-only. Settings are shown but writes are disabled.</p>' : "") +
      '<p class="mc-banner mc-banner-info">Client state is memory-only. Companion settings, contacts and channels persist on the companion when you change them here.</p>' +

      '<details class="settings-group" data-group="identity"' + groupAttr("identity", true) + '><summary>Identity and advert</summary><div class="settings-body">' +
      '<dl class="kv-list">' + '<dt>Public key</dt><dd class="mc-mono">' + esc(self.pubkey) + '</dd>' +
      '<dt>Node type</dt><dd>' + esc(typeName(self.advType)) + '</dd>' +
      '<dt>Firmware</dt><dd>' + esc((dev.model || "mcmpy") + " / " + (dev.version || "?")) + '</dd>' +
      '<dt>Firmware date</dt><dd>' + esc(dev.firmwareDate || "n/a") + '</dd>' +
      '<dt>Contact / channel limits</dt><dd>' + esc((dev.maxContacts || "?") + " contacts / " + (dev.maxChannels || "?") + " channels") + '</dd></dl>' +
      '<form data-form="name" class="mc-form-grid"><label class="mc-field mc-span-2"><span>Advert name (31 bytes maximum)</span><input name="name" maxlength="31" value="' + esc(self.name) + '"' + dis + '></label>' +
      '<div class="mc-form-actions mc-span-2"><button type="submit" class="mc-btn mc-btn-primary"' + dis + '>Save name</button></div></form>' +
      '<form data-form="position" class="mc-form-grid"><label class="mc-field"><span>Latitude (degrees)</span><input name="lat" type="number" step="0.000001" min="-90" max="90" value="' + esc(self.latitude.toFixed(6)) + '"' + dis + '></label>' +
      '<label class="mc-field"><span>Longitude (degrees)</span><input name="lon" type="number" step="0.000001" min="-180" max="180" value="' + esc(self.longitude.toFixed(6)) + '"' + dis + '></label>' +
      '<div class="mc-form-actions mc-span-2"><button type="submit" class="mc-btn mc-btn-primary"' + dis + '>Save position</button></div></form>' +
      '<div class="mc-form-actions"><button type="button" class="mc-btn" data-action="advert-zero"' + dis + '>Send zero-hop advert</button>' +
      '<button type="button" class="mc-btn" data-action="advert-flood"' + dis + '>Send flood advert</button></div></div></details>' +

      '<details class="settings-group" data-group="radio"' + groupAttr("radio", true) + '><summary>Radio and transmit power</summary><div class="settings-body">' +
      '<p class="mc-banner mc-banner-warn">Radio parameters are device-wide. Saving them applies to every radio node on this device.</p>' +
      '<form data-form="radio" class="mc-form-grid mc-cols-3"><label class="mc-field"><span>Frequency (MHz)</span><input name="freq" type="number" step="0.001" value="' + esc((self.freqKhz / 1000).toFixed(3)) + '"' + dis + '></label>' +
      '<label class="mc-field"><span>Bandwidth (kHz)</span><input name="bw" type="number" step="1" value="' + esc(self.bwHz / 1000) + '"' + dis + '></label>' +
      '<label class="mc-field"><span>Spreading factor</span><input name="sf" type="number" min="5" max="12" value="' + esc(self.sf) + '"' + dis + '></label>' +
      '<label class="mc-field"><span>Coding rate</span><input name="cr" type="number" min="5" max="8" value="' + esc(self.cr) + '"' + dis + '></label>' +
      '<label class="mc-check mc-span-2"><input name="repeat" type="checkbox"' + (dev.repeat ? " checked" : "") + dis + '><span>Allow repeat on this frequency</span></label>' +
      '<div class="mc-form-actions mc-span-2"><button type="submit" class="mc-btn mc-btn-primary"' + dis + '>Save radio parameters</button></div></form>' +
      '<p class="mc-hint">Allowed repeat frequencies: ' + esc(allowed) + '</p>' +
      '<form data-form="txpower" class="mc-form-grid"><label class="mc-field"><span>TX power (dBm)</span><input name="power" type="number" min="-9" max="' + esc(self.maxTxPower) + '" value="' + esc(self.txPower) + '"' + dis + '></label>' +
      '<div class="mc-form-actions"><button type="submit" class="mc-btn mc-btn-primary"' + dis + '>Save TX power</button></div></form></div></details>' +

      '<details class="settings-group" data-group="clock"' + groupAttr("clock", false) + '><summary>Clock</summary><div class="settings-body">' +
      '<dl class="kv-list"><dt>Companion clock</dt><dd>' + esc(fmtDateTime(s.time)) + ' / epoch ' + esc(s.time) + '</dd></dl>' +
      '<form data-form="time" class="mc-form-grid"><label class="mc-field"><span>Set epoch seconds</span><input name="epoch" type="number" min="1" value="' + esc(s.time) + '"' + dis + '></label>' +
      '<div class="mc-form-actions"><button type="submit" class="mc-btn"' + dis + '>Set clock</button><button type="button" class="mc-btn mc-btn-primary" data-action="sync-clock"' + dis + '>Sync to browser</button></div></form></div></details>' +

      '<details class="settings-group" data-group="device"' + groupAttr("device", false) + '><summary>Device parameters</summary><div class="settings-body">' +
      '<form data-form="pin" class="mc-form-grid"><label class="mc-field"><span>BLE pairing PIN (0 or 6 digits)</span><input name="pin" type="number" min="0" max="999999" value="' + esc(dev.blePin) + '"' + dis + '></label>' +
      '<div class="mc-form-actions"><button type="submit" class="mc-btn"' + dis + '>Save PIN</button></div></form>' +
      '<form data-form="other" class="mc-form-grid"><label class="mc-field"><span>Manual add bitmask</span><input name="manualAdd" type="number" min="0" max="255" value="' + esc(self.manualAdd) + '"' + dis + '></label>' +
      '<label class="mc-field"><span>Advert location policy</span><input name="advertLoc" type="number" min="0" max="255" value="' + esc(self.advertLocPolicy) + '"' + dis + '></label>' +
      '<label class="mc-field"><span>Telemetry base</span><select name="telemetryBase"' + dis + '>' + telemetryOptions(tBase) + '</select></label>' +
      '<label class="mc-field"><span>Telemetry location</span><select name="telemetryLoc"' + dis + '>' + telemetryOptions(tLoc) + '</select></label>' +
      '<label class="mc-field"><span>Telemetry environment</span><select name="telemetryEnv"' + dis + '>' + telemetryOptions(tEnv) + '</select></label>' +
      '<label class="mc-check"><input name="multiAcks" type="checkbox"' + (self.multiAcks ? " checked" : "") + dis + '><span>Multiple ACKs</span></label>' +
      '<div class="mc-form-actions mc-span-2"><button type="submit" class="mc-btn mc-btn-primary"' + dis + '>Save device parameters</button></div></form>' +
      '<form data-form="autoadd" class="mc-form-grid"><label class="mc-field"><span>Auto-add bitmask</span><input name="config" type="number" min="0" max="255" value="' + esc(s.autoAdd.config) + '"' + dis + '></label>' +
      '<label class="mc-field"><span>Auto-add max hops</span><input name="hops" type="number" min="0" max="64" value="' + esc(s.autoAdd.maxHops) + '"' + dis + '></label>' +
      '<div class="mc-form-actions mc-span-2"><button type="submit" class="mc-btn"' + dis + '>Save auto-add</button></div></form>' +
      '<form data-form="pathhash" class="mc-form-grid"><label class="mc-field"><span>Path hash mode</span><select name="mode"' + dis + '>' +
      [0, 1, 2].map(function (m) { return '<option value="' + m + '"' + (dev.pathHashMode === m ? " selected" : "") + '>' + m + ' (' + (m + 1) + '-byte hashes)</option>'; }).join("") + '</select></label>' +
      '<div class="mc-form-actions"><button type="submit" class="mc-btn"' + dis + '>Save path hash mode</button></div></form>' +
      '<form data-form="tuning" class="mc-form-grid"><label class="mc-field"><span>RX delay (ms)</span><input name="rx" type="number" min="0" value="' + esc(s.tuning.rxDelayMs) + '"' + dis + '></label>' +
      '<label class="mc-field"><span>Airtime factor (ms)</span><input name="af" type="number" min="0" value="' + esc(s.tuning.airtimeFactorMs) + '"' + dis + '></label>' +
      '<div class="mc-form-actions mc-span-2"><button type="submit" class="mc-btn"' + dis + '>Save tuning</button></div></form>' +
      '<p class="mc-hint">Radio and tuning commands also update the device-global radio configuration for every node.</p></div></details>' +

      '<details class="settings-group" data-group="flood"' + groupAttr("flood", false) + '><summary>Flood scope and custom variables</summary><div class="settings-body">' +
      '<form data-form="defaultscope" class="mc-form-grid"><label class="mc-field"><span>Default scope name</span><input name="name" maxlength="30" value="' + esc(s.defaultScope.name) + '"' + dis + '></label>' +
      '<label class="mc-field"><span>Default scope key (32 hex digits)</span><input name="key" class="mc-mono" value="' + esc(s.defaultScope.key) + '"' + dis + '></label>' +
      '<div class="mc-form-actions mc-span-2"><button type="submit" class="mc-btn"' + dis + '>Save default scope</button>' +
      '<button type="button" class="mc-btn mc-btn-danger" data-action="default-scope-clear"' + dis + '>Clear default scope</button></div></form>' +
      '<form data-form="sendscope" class="mc-form-grid"><label class="mc-field mc-span-2"><span>Active send flood scope key (32 hex digits)</span><input name="key" class="mc-mono" value=""' + dis + '></label>' +
      '<div class="mc-form-actions mc-span-2"><button type="submit" class="mc-btn"' + dis + '>Use scoped floods</button>' +
      '<button type="button" class="mc-btn" data-action="send-unscoped"' + dis + '>Send unscoped</button></div></form>' +
      '<div><h3 style="margin-bottom:7px">Custom variables</h3><div class="vars-list">' + varChips + '</div></div>' +
      '<form data-form="customvar" class="mc-form-grid"><label class="mc-field"><span>Name</span><input name="name" placeholder="gps_interval" maxlength="40"' + dis + '></label>' +
      '<label class="mc-field"><span>Value</span><input name="value" placeholder="60"' + dis + '></label>' +
      '<div class="mc-form-actions mc-span-2"><button type="submit" class="mc-btn"' + dis + '>Set custom variable</button></div></form></div></details>' +

      '<details class="settings-group" data-group="stats"' + groupAttr("stats", false) + '><summary>Battery, storage and statistics</summary><div class="settings-body">' +
      '<div class="stat-grid">' +
      '<div class="stat-tile"><span>Battery</span><strong>' + esc(s.battery.voltageMv) + ' mV</strong></div>' +
      '<div class="stat-tile"><span>Storage</span><strong>' + esc(fmtKB(s.battery.storageUsedKb)) + '</strong><span>' + storagePct + '% of ' + esc(fmtKB(s.battery.storageTotalKb)) + '</span></div>' +
      '<div class="stat-tile"><span>Uptime</span><strong>' + esc(fmtUptime(stats.uptimeSeconds)) + '</strong></div>' +
      '<div class="stat-tile"><span>Last RSSI</span><strong>' + esc(stats.lastRssiDbm) + ' dBm</strong></div>' +
      '<div class="stat-tile"><span>Last SNR</span><strong>' + esc(stats.lastSnrDb.toFixed(1)) + ' dB</strong></div>' +
      '<div class="stat-tile"><span>Noise floor</span><strong>' + esc(stats.noiseFloorDbm) + ' dBm</strong></div>' +
      '<div class="stat-tile"><span>TX airtime</span><strong>' + esc(fmtUptime(stats.txAirtimeSeconds)) + '</strong></div>' +
      '<div class="stat-tile"><span>RX packets</span><strong>' + esc(stats.rxTotal) + '</strong><span>' + esc(stats.rxValid) + ' valid</span></div>' +
      '<div class="stat-tile"><span>TX packets</span><strong>' + esc(stats.txTotal) + '</strong><span>' + esc(stats.txDelivered) + ' delivered</span></div></div>' +
      '<div class="mc-form-actions"><button type="button" class="mc-btn" data-action="refresh-stats">Refresh statistics</button></div></div></details>' +

      '<details class="settings-group" data-group="advanced"' + groupAttr("advanced", false) + '><summary>CLI, security and advanced tools</summary><div class="settings-body">' +
      '<h3>Companion CLI</h3><div class="cli-log" id="cliLog">' + cliLog + '</div>' +
      (meta.allow_cli ? '<form id="cliForm" class="mc-form-grid"><label class="mc-field mc-span-2"><span>CLI command</span><input id="cliInput" autocomplete="off" placeholder="ver"></label>' +
        '<div class="mc-form-actions mc-span-2"><button type="submit" class="mc-btn"' + dis + '>Run command</button><span class="mc-hint">CLI replies are limited to 168 bytes by the companion protocol.</span></div></form>'
        : '<p class="mc-hint">The companion ACL does not allow the local CLI for this session.</p>') +
      '<h3>Private key</h3>' +
      '<div class="mc-form-actions"><button type="button" class="mc-btn" data-action="export-key"' + (ro || meta.allow_secrets === false ? " disabled" : "") + '>Export private key</button></div>' +
      '<form data-form="importkey" class="form-stack"><label class="mc-field"><span>Import private key (128 hex digits, 64 bytes)</span><textarea name="key" class="mc-mono" placeholder="64-byte private key in hex"' + dis + '></textarea></label>' +
      '<div class="mc-form-actions"><button type="submit" class="mc-btn mc-btn-danger"' + dis + '>Import private key</button></div></form>' +
      '<h3>Raw packet</h3><form data-form="rawpacket" class="mc-form-grid"><label class="mc-field mc-span-2"><span>Raw MeshCore packet (hex)</span><textarea name="raw" class="mc-mono" placeholder="Hex packet"' + dis + '></textarea></label>' +
      '<label class="mc-field"><span>Priority</span><input name="priority" type="number" min="0" max="255" value="0"' + dis + '></label>' +
      '<div class="mc-form-actions"><button type="submit" class="mc-btn"' + dis + '>Send raw packet</button></div></form>' +
      '<h3>Session</h3><p class="mc-hint">The browser keeps no storage. Reloading returns to the companion picker and drops messages, drafts, unread marks and settings views.</p></div></details>' +

      '<details class="settings-group danger-zone" data-group="danger"' + groupAttr("danger", false) + '><summary>Restart and factory reset</summary><div class="settings-body">' +
      '<p class="mc-hint">Reboot restarts the device and disconnects every client. Factory reset erases this companion node configuration, ACL and keys and then reboots.</p>' +
      '<div class="mc-form-actions"><button type="button" class="mc-btn mc-btn-danger" data-action="reboot"' + dis + '>Reboot companion device</button>' +
      '<button type="button" class="mc-btn mc-btn-danger" data-action="factory-reset"' + dis + '>Factory reset companion</button></div></div></details>' +
      '</div>';
  }

  async function refreshAfterSetting(message) {
    showToast(message || "Saved");
    await loadSettings();
  }

  async function submitSettingForm(kind, form) {
    var target = link;
    if (!target) return;
    var p = target.protocol;
    var e = form.elements;
    if (kind === "name") {
      var name = String(e.name.value || "").trim();
      if (!name) throw new Error("Name is required");
      if (byteLength(name) > 31) throw new Error("Name is too long (31 UTF-8 bytes maximum)");
      await p.confirm(MP.cmd.setName(name));
      await refreshAfterSetting("Name saved");
    } else if (kind === "position") {
      var lat = Number(e.lat.value);
      var lon = Number(e.lon.value);
      if (!isFinite(lat) || !isFinite(lon) || lat < -90 || lat > 90 || lon < -180 || lon > 180) throw new Error("Latitude must be -90..90 and longitude -180..180");
      await p.confirm(MP.cmd.setPosition(lat, lon));
      await refreshAfterSetting("Position saved");
    } else if (kind === "radio") {
      var freq = Math.round(Number(e.freq.value) * 1000);
      var bw = Math.round(Number(e.bw.value) * 1000);
      var sf = Number(e.sf.value);
      var cr = Number(e.cr.value);
      if (!isFinite(freq) || freq <= 0 || !isFinite(bw) || bw <= 0) throw new Error("Enter a valid frequency and bandwidth");
      await p.confirm(MP.cmd.setRadio(freq, bw, sf, cr, e.repeat.checked));
      await refreshAfterSetting("Radio parameters saved for the whole device");
    } else if (kind === "txpower") {
      await p.confirm(MP.cmd.setTxPower(Number(e.power.value)));
      await refreshAfterSetting("TX power saved for the whole device");
    } else if (kind === "time") {
      await p.confirm(MP.cmd.setTime(Number(e.epoch.value)));
      await refreshAfterSetting("Clock updated");
    } else if (kind === "pin") {
      await p.confirm(MP.cmd.setPin(Number(e.pin.value)));
      await refreshAfterSetting("BLE PIN saved");
    } else if (kind === "other") {
      var tm = (Number(e.telemetryBase.value) & 3) | ((Number(e.telemetryLoc.value) & 3) << 2) | ((Number(e.telemetryEnv.value) & 3) << 4);
      await p.confirm(MP.cmd.setOtherParams(Number(e.manualAdd.value), tm, Number(e.advertLoc.value), e.multiAcks.checked));
      await refreshAfterSetting("Device parameters saved");
    } else if (kind === "autoadd") {
      await p.confirm(MP.cmd.setAutoAdd(Number(e.config.value), Number(e.hops.value)));
      await refreshAfterSetting("Auto-add settings saved");
    } else if (kind === "pathhash") {
      await p.confirm(MP.cmd.setPathHashMode(Number(e.mode.value)));
      await refreshAfterSetting("Path hash mode saved");
    } else if (kind === "tuning") {
      await p.confirm(MP.cmd.setTuning(Number(e.rx.value), Number(e.af.value)));
      await refreshAfterSetting("Tuning saved");
    } else if (kind === "defaultscope") {
      var scopeName = String(e.name.value || "").trim();
      var scopeKey = String(e.key.value || "").trim();
      if (!scopeName) throw new Error("Scope name is required. Use Clear to remove the default scope.");
      if (byteLength(scopeName) > 30) throw new Error("Scope name is too long (30 UTF-8 bytes maximum)");
      if (!/^[0-9a-fA-F]{32}$/.test(scopeKey)) throw new Error("Scope key must be 32 hex digits");
      await p.confirm(MP.cmd.setDefaultFloodScope(scopeName, scopeKey));
      await refreshAfterSetting("Default flood scope saved");
    } else if (kind === "sendscope") {
      var sendKey = String(e.key.value || "").trim();
      if (!/^[0-9a-fA-F]{32}$/.test(sendKey)) throw new Error("Flood scope key must be 32 hex digits");
      await p.confirm(MP.cmd.setFloodScope(sendKey));
      showToast("Scoped floods enabled");
    } else if (kind === "customvar") {
      var varName = String(e.name.value || "").trim();
      var varValue = String(e.value.value || "").trim();
      if (!varName || varName.indexOf(":") >= 0) throw new Error("Variable name is required and cannot contain a colon");
      await p.setCustomVar(varName, varValue);
      await refreshAfterSetting("Custom variable saved");
    } else if (kind === "importkey") {
      var keyBytes = MP.fromHex(e.key.value);
      if (keyBytes.length !== 64) throw new Error("Private key must be 64 bytes (128 hex digits)");
      var importOk = await McmpyUI.confirm({
        title: "Import private key?",
        message: "Importing replaces the companion identity and disconnects clients.",
        confirmLabel: "Import key",
        danger: true
      });
      if (!importOk) return;
      await p.confirm(MP.cmd.importPrivateKey(keyBytes));
      await refreshAfterSetting("Private key imported");
    } else if (kind === "rawpacket") {
      var rawBytes = MP.fromHex(e.raw.value);
      if (!rawBytes.length) throw new Error("Raw packet hex is required");
      await p.confirm(MP.cmd.sendRawPacket(Number(e.priority.value), rawBytes));
      showToast("Raw packet queued");
    }
  }

  async function deviceAction(action) {
    var target = link;
    if (!target) return;
    var p = target.protocol;
    try {
      if (action === "refresh-settings" || action === "refresh-stats") {
        await loadSettings();
        showToast("Settings refreshed");
      } else if (action === "advert-zero" || action === "advert-flood") {
        await p.confirm(MP.cmd.sendAdvert(action === "advert-flood"));
        showToast(action === "advert-flood" ? "Flood advert sent" : "Zero-hop advert sent");
      } else if (action === "sync-clock") {
        await p.setTime(Math.floor(Date.now() / 1000));
        await refreshAfterSetting("Clock synced to browser time");
      } else if (action === "default-scope-clear") {
        var clearOk = await McmpyUI.confirm({
          title: "Clear default flood scope?",
          message: "The default flood scope will be removed from this companion.",
          confirmLabel: "Clear scope",
          danger: true
        });
        if (!clearOk) return;
        await p.confirm(MP.cmd.setDefaultFloodScope("", ""));
        await refreshAfterSetting("Default flood scope cleared");
      } else if (action === "send-unscoped") {
        await p.confirm(MP.cmd.setFloodScope(null));
        showToast("Unscoped floods enabled");
      } else if (action === "export-key") {
        var exportOk = await McmpyUI.confirm({
          title: "Export private key?",
          message: "Anyone who sees the exported key controls this companion identity.",
          confirmLabel: "Export key",
          danger: true
        });
        if (!exportOk) return;
        var key = await p.exportPrivateKey();
        showHexModal("Private key", "Keep this key secret. It is shown only in this tab and is not stored by the app.", MP.hex(key));
      } else if (action === "reboot") {
        var rebootOk = await McmpyUI.confirm({
          title: "Reboot companion device?",
          message: "Rebooting disconnects every companion client.",
          confirmLabel: "Reboot device",
          danger: true
        });
        if (!rebootOk) return;
        await p.send(MP.cmd.reboot());
        showToast("Reboot requested");
      } else if (action === "factory-reset") {
        var resetCompanion = await McmpyUI.confirm({
          title: "Factory reset companion?",
          message: "Factory reset erases this companion node configuration, ACL and keys, then reboots.",
          confirmLabel: "Continue",
          danger: true
        });
        if (!resetCompanion) return;
        var reallyReset = await McmpyUI.confirm({
          title: "Erase everything?",
          message: "This cannot be undone. Really factory reset the companion?",
          confirmLabel: "Factory reset",
          danger: true
        });
        if (!reallyReset) return;
        await p.confirm(MP.cmd.factoryReset());
        showToast("Factory reset requested");
      }
    } catch (e) { showToast(e.message || String(e), true); }
  }

  async function runCliCommand(command) {
    var target = link;
    if (!target || !target.meta.companion.allow_cli) return;
    command = String(command || "").trim();
    if (!command) return;
    data.cliLog.push({cmd: command, out: ""});
    renderDevice();
    var logEl = $("cliLog");
    if (logEl) logEl.scrollTop = logEl.scrollHeight;
    try {
      var out = await target.protocol.runCli(command);
      if (link !== target) return;
      data.cliLog[data.cliLog.length - 1].out = out;
    } catch (e) {
      if (link !== target) return;
      data.cliLog[data.cliLog.length - 1].out = "Error: " + (e.message || String(e));
    }
    if (data.tab === "device") {
      renderDevice();
      var nextLog = $("cliLog");
      if (nextLog) nextLog.scrollTop = nextLog.scrollHeight;
    }
  }

  // -- view events -----------------------------------------------------------

  async function handleViewSubmit(ev) {
    var form = ev.target;
    ev.preventDefault();
    var target = link;
    if (!target) return;
    try {
      if (form.id === "chatForm") {
        var convo = data.convos[form.getAttribute("data-key")];
        if (!convo) return;
        var chatField = $("chatInput");
        if (chatField) convo.draft = chatField.value;
        var text = convo.draft;
        await sendChatMessage(convo, text);
        renderView();
        var input = $("chatInput");
        if (input) try { input.focus(); } catch (e) {}
        return;
      }
      if (form.id === "repeaterLoginForm") {
        var pubkey = form.getAttribute("data-pubkey");
        var contact = contactByKey(pubkey);
        if (!contact) return;
        var convoR = ensureConvo("repeater", contactKey(contact), contact.name, contact.pubkey);
        var password = $("repeaterPassword").value;
        var btn = $("repeaterLoginBtn");
        btn.disabled = true;
        convoR.loginError = "";
        var waiter = waitForLogin(contact.prefix, 15000);
        try {
          await target.protocol.login(pubkey, password);
          await waiter.promise;
        } catch (e) {
          waiter.cancel();
          try { waiter.promise.catch(function () {}); } catch (ignored) {}
          convoR.loginError = e.message || String(e);
          if (link === target) renderView();
          return;
        }
        if (link === target) {
          $("repeaterPassword").value = "";
          renderView();
        }
        return;
      }
      if (form.id === "repeaterCommandForm") {
        var convoC = data.convos[form.getAttribute("data-key")];
        if (!convoC) return;
        var cmdField = $("chatInput");
        if (cmdField) convoC.draft = cmdField.value;
        await sendRepeaterCommand(convoC, convoC.draft);
        var ci = $("chatInput");
        if (ci) try { ci.focus(); } catch (e) {}
        return;
      }
      if (form.id === "cliForm") {
        var command = $("cliInput").value;
        if (command.trim()) {
          $("cliInput").value = "";
          await runCliCommand(command);
        }
        return;
      }
      var kind = form.getAttribute("data-form");
      if (kind) await submitSettingForm(kind, form);
    } catch (e) {
      showToast(e.message || String(e), true);
      if (form.id === "repeaterLoginForm") {
        var p = form.getAttribute("data-pubkey");
        var c = contactByKey(p);
        if (c) {
          ensureConvo("repeater", contactKey(c), c.name, c.pubkey).loginError = e.message || String(e);
          if (link === target) renderView();
        }
      }
    }
  }

  viewEl.addEventListener("submit", handleViewSubmit);

  viewEl.addEventListener("input", function (ev) {
    var el = ev.target;
    var convo = data.activeConvo ? data.convos[data.activeConvo] : null;
    if (el.id === "chatSearch") {
      data.chatSearch = el.value;
      updateChatRows();
    } else if (el.id === "contactSearch") {
      data.contactSearch = el.value;
      updateContactRows();
    } else if (el.id === "chatMsgSearch" && convo) {
      convo.messageSearch = el.value;
      updateMessageList(convo);
    } else if (el.id === "chatInput" && convo) {
      convo.draft = el.value;
      if (el.tagName === "TEXTAREA") autosizeComposer();
    }
  });

  viewEl.addEventListener("change", function (ev) {
    if (ev.target && ev.target.id === "chatInput" && data.activeConvo) {
      var convo = data.convos[data.activeConvo];
      if (convo) convo.draft = ev.target.value;
    }
  });

  viewEl.addEventListener("toggle", function (ev) {
    var el = ev.target;
    if (el && el.tagName === "DETAILS" && el.getAttribute("data-group")) {
      data.openGroups[el.getAttribute("data-group")] = el.open;
    }
  }, true);

  viewEl.addEventListener("click", function (ev) {
    var target = ev.target.closest ? ev.target.closest("[data-action]") : null;
    if (!target) return;
    var action = target.getAttribute("data-action");
    var key = target.getAttribute("data-key");
    var index = target.getAttribute("data-index");
    if (action === "connect") {
      var pubkey = target.getAttribute("data-pubkey");
      var companion = null;
      for (var ci = 0; ci < COMPANIONS.length; ci++) {
        if (COMPANIONS[ci].pubkey === pubkey) companion = COMPANIONS[ci];
      }
      if (companion) connectTo(companion);
      return;
    }
    if (action === "refresh-picker") {
      refreshPicker();
      return;
    }
    if (action === "disconnect" || action === "back-picker") {
      userDisconnect();
      return;
    }
    if (action === "new-chat") {
      switchTab("contacts");
      return;
    }
    if (action === "go-channels") {
      switchTab("channels");
      return;
    }
    if (action === "open-convo") {
      var convo = data.convos[key];
      if (convo) openConversation(convo);
      return;
    }
    if (action === "back-chats") {
      data.activeConvo = null;
      renderTabs();
      renderView();
      return;
    }
    if (action === "toggle-chat-search") {
      var c = data.convos[key];
      if (!c) return;
      c.searchOpen = !c.searchOpen;
      if (!c.searchOpen) c.messageSearch = "";
      renderView();
      return;
    }
    if (action === "toggle-mute") {
      var cm = data.convos[key];
      if (!cm) return;
      cm.muted = !cm.muted;
      if (cm.muted) cm.unread = 0;
      updateUnreadBadge();
      renderView();
      return;
    }
    if (action === "open-contact") { openContact(key); return; }
    if (action === "back-contacts") { data.activeContact = null; renderView(); return; }
    if (action === "add-contact") { openAddContactModal(); return; }
    if (action === "import-contact") { openImportContactModal(); return; }
    if (action.indexOf("contact-") === 0) { contactAction(action, key); return; }
    if (action === "channel-add") { openChannelModal(null); return; }
    if (action === "channel-open" || action === "channel-edit" || action === "channel-remove") { channelAction(action, index); return; }
    if (action === "map-select") {
      data.mapSelection = key;
      renderMap();
      return;
    }
    if (action === "repeater-logout") {
      var rc = data.convos[key];
      if (!rc) return;
      link.protocol.confirm(MP.cmd.logout(rc.target)).then(function () {
        rc.loggedIn = false;
        addConsole(rc, {dir: "system", text: "Logged out.", timestamp: Math.floor(Date.now() / 1000)});
        if (link && data.tab === "chats" && data.activeConvo === rc.key) renderView();
      }, function (e) { showToast(e.message, true); });
      return;
    }
    if (action === "refresh-settings" || action === "refresh-stats" || action.indexOf("advert-") === 0 ||
        action === "sync-clock" || action === "default-scope-clear" || action === "send-unscoped" ||
        action === "export-key" || action === "reboot" || action === "factory-reset") {
      deviceAction(action);
      return;
    }
  });

  // -- navigation and auth lifecycle ----------------------------------------

  function navIcon(name) {
    var paths = {
      chats: '<path d="M21 12a8 8 0 01-8 8H5l-2 2V12a8 8 0 018-8h2a8 8 0 018 8z"/>',
      contacts: '<circle cx="9" cy="8" r="4"/><path d="M2 21c0-4 3-6 7-6s7 2 7 6M16 4a4 4 0 010 8M18 21c0-3-1-5-3-6"/>',
      channels: '<path d="M9 3L7 21M17 3l-2 18M4 8h17M3 16h17"/>',
      map: '<path d="M12 22s7-6 7-12a7 7 0 10-14 0c0 6 7 12 7 12z"/><circle cx="12" cy="10" r="2.5"/>',
      device: '<path d="M4 7h10M18 7h2M4 17h2M10 17h10M14 4v6M8 14v6"/>',
      picker: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>'
    };
    return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + (paths[name] || paths.chats) + '</svg>';
  }

  function bindEvents() {
    McmpyUI.enhance();
    nav = McmpyUI.nav({
      mount: "#mcNav",
      brand: {
        app: "Companion Client",
        subtitle: "Local companion client"
      },
      label: "Companion Client sections",
      items: [
        {id: "chats", label: "Chats", icon: navIcon("chats"), badge: "", badgeHidden: true},
        {id: "contacts", label: "Contacts", icon: navIcon("contacts")},
        {id: "channels", label: "Channels", icon: navIcon("channels")},
        {id: "map", label: "Map", icon: navIcon("map")},
        {id: "device", label: "Device", icon: navIcon("device")},
        {rule: true},
        {id: "picker", label: "Local companions", icon: navIcon("picker"), mobile: false}
      ],
      onSelect: function (item, event) {
        if (event) event.preventDefault();
        if (item.id === "picker") {
          if (link) userDisconnect();
          else loadPicker();
        } else {
          switchTab(item.id);
        }
        return false;
      }
    });
    topbar = McmpyUI.topbar({
      mount: "#mcTopbar",
      appName: "Companion Client",
      onSignOut: function () { if (auth) auth.signOut(); },
      restartMessage: "Restarting the station disconnects active companion sessions."
    });
  }

  function onLeave() {
    forgetConnection();
    data = emptyData();
    COMPANIONS = [];
    if (viewEl) viewEl.innerHTML = "";
    var head = $("companionHead");
    if (head) head.innerHTML = "";
    if (nav) nav.setActive("picker");
  }

  function boot() {
    bindEvents();
    auth = McmpyUI.authFlow({
      app: "#app",
      boot: { text: "Connecting to station" },
      errorText: "Could not reach the station",
      login: {
        brand: { app: "Companion Client" },
        eyebrow: "Protected station",
        title: "Sign in to continue",
        description: "Enter the shared web password configured in manager mode.",
        note: { label: "COMPANION CLIENT", text: "Choose a local companion, then message, manage contacts and channels, and change its settings. Nothing is stored on the node." }
      },
      onEnter: async function () {
        var st = await api("/api/state");
        COMPANIONS = st.companions || [];
        renderPicker("", false);
        updateNav();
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
