(function (root) {
  "use strict";

  // MeshCore companion protocol codec and request queue. This module knows
  // nothing about the web app backend; frames are relayed unchanged.

  var RESP = {
    OK: 0,
    ERR: 1,
    CONTACTS_START: 2,
    CONTACT: 3,
    END_OF_CONTACTS: 4,
    SELF_INFO: 5,
    SENT: 6,
    CONTACT_MSG_RECV: 7,
    CHANNEL_MSG_RECV: 8,
    CURR_TIME: 9,
    NO_MORE_MESSAGES: 10,
    EXPORT_CONTACT: 11,
    BATT_AND_STORAGE: 12,
    DEVICE_INFO: 13,
    PRIVATE_KEY: 14,
    DISABLED: 15,
    CONTACT_MSG_RECV_V3: 16,
    CHANNEL_MSG_RECV_V3: 17,
    CHANNEL_INFO: 18,
    SIGN_START: 19,
    SIGNATURE: 20,
    CUSTOM_VARS: 21,
    ADVERT_PATH: 22,
    TUNING_PARAMS: 23,
    STATS: 24,
    AUTOADD_CONFIG: 25,
    ALLOWED_REPEAT_FREQ: 26,
    CHANNEL_DATA_RECV: 27,
    DEFAULT_FLOOD_SCOPE: 28,
    CLI_REPLY: 29
  };

  var CMD = {
    APP_START: 1,
    SEND_TXT_MSG: 2,
    SEND_CHANNEL_TXT_MSG: 3,
    GET_CONTACTS: 4,
    GET_DEVICE_TIME: 5,
    SET_DEVICE_TIME: 6,
    SEND_SELF_ADVERT: 7,
    SET_ADVERT_NAME: 8,
    ADD_UPDATE_CONTACT: 9,
    SYNC_NEXT_MESSAGE: 10,
    SET_RADIO_PARAMS: 11,
    SET_RADIO_TX_POWER: 12,
    RESET_PATH: 13,
    SET_ADVERT_LATLON: 14,
    REMOVE_CONTACT: 15,
    SHARE_CONTACT: 16,
    EXPORT_CONTACT: 17,
    IMPORT_CONTACT: 18,
    REBOOT: 19,
    GET_BATT_AND_STORAGE: 20,
    SET_TUNING_PARAMS: 21,
    DEVICE_QUERY: 22,
    EXPORT_PRIVATE_KEY: 23,
    IMPORT_PRIVATE_KEY: 24,
    SEND_LOGIN: 26,
    SEND_STATUS_REQ: 27,
    HAS_CONNECTION: 28,
    LOGOUT: 29,
    GET_CONTACT_BY_KEY: 30,
    GET_CHANNEL: 31,
    SET_CHANNEL: 32,
    SIGN_START: 33,
    SIGN_DATA: 34,
    SIGN_FINISH: 35,
    SET_DEVICE_PIN: 37,
    SET_OTHER_PARAMS: 38,
    GET_CUSTOM_VARS: 40,
    SET_CUSTOM_VAR: 41,
    GET_ADVERT_PATH: 42,
    GET_TUNING_PARAMS: 43,
    SEND_BINARY_REQ: 50,
    FACTORY_RESET: 51,
    SEND_PATH_DISCOVERY_REQ: 52,
    SET_FLOOD_SCOPE: 54,
    SEND_CONTROL_DATA: 55,
    GET_STATS: 56,
    SEND_ANON_REQ: 57,
    SET_AUTOADD_CONFIG: 58,
    GET_AUTOADD_CONFIG: 59,
    GET_ALLOWED_REPEAT_FREQ: 60,
    SET_PATH_HASH_MODE: 61,
    SEND_CHANNEL_DATA: 62,
    SET_DEFAULT_FLOOD_SCOPE: 63,
    GET_DEFAULT_FLOOD_SCOPE: 64,
    SEND_RAW_PACKET: 65,
    RUN_CLI_COMMAND: 66
  };

  var PUSH = {
    ADVERT: 0x80,
    PATH_UPDATED: 0x81,
    SEND_CONFIRMED: 0x82,
    MSG_WAITING: 0x83,
    RAW_DATA: 0x84,
    LOGIN_SUCCESS: 0x85,
    LOGIN_FAIL: 0x86,
    STATUS_RESPONSE: 0x87,
    LOG_RX_DATA: 0x88,
    TRACE_DATA: 0x89,
    NEW_ADVERT: 0x8A,
    TELEMETRY_RESPONSE: 0x8B,
    BINARY_RESPONSE: 0x8C,
    PATH_DISCOVERY_RESPONSE: 0x8D,
    CONTROL_DATA: 0x8E
  };

  var ADV_TYPE = {CHAT: 1, REPEATER: 2, ROOM: 3, SENSOR: 4};
  var TXT_TYPE = {PLAIN: 0, CLI_DATA: 1, SIGNED_PLAIN: 2, CLI_COMMAND: 3};
  var MAX_CHANNELS = 40;
  var MAX_PAYLOAD = 176;

  var ERROR_NAMES = {
    1: "Command not supported or not permitted",
    2: "Not found",
    3: "Table full",
    4: "Bad state",
    5: "File I/O error",
    6: "Invalid argument"
  };

  function CompanionError(message, code) {
    this.name = "CompanionError";
    this.message = message || "Companion error";
    this.code = code;
    if (Error.captureStackTrace) Error.captureStackTrace(this, CompanionError);
  }
  CompanionError.prototype = Object.create(Error.prototype);
  CompanionError.prototype.constructor = CompanionError;

  function utf8(text) {
    return new TextEncoder().encode(String(text == null ? "" : text));
  }

  function fromUtf8(bytes) {
    return new TextDecoder("utf-8").decode(bytes || new Uint8Array(0));
  }

  function trimNull(bytes) {
    var end = bytes.length;
    while (end > 0 && bytes[end - 1] === 0) end--;
    return bytes.subarray(0, end);
  }

  function cstring(bytes, start, end) {
    return fromUtf8(trimNull((bytes || new Uint8Array(0)).slice(start, end)));
  }

  function hex(bytes) {
    var out = "";
    for (var i = 0; i < bytes.length; i++) {
      var part = bytes[i].toString(16);
      out += part.length < 2 ? "0" + part : part;
    }
    return out;
  }

  function fromHex(text) {
    var clean = String(text || "").replace(/[^0-9a-fA-F]/g, "");
    if (clean.length % 2) throw new Error("Hex value needs an even number of digits");
    var out = new Uint8Array(clean.length / 2);
    for (var i = 0; i < out.length; i++) out[i] = parseInt(clean.slice(i * 2, i * 2 + 2), 16);
    return out;
  }

  function concat(parts) {
    var total = 0;
    var i;
    for (i = 0; i < parts.length; i++) total += parts[i].length;
    var out = new Uint8Array(total);
    var off = 0;
    for (i = 0; i < parts.length; i++) {
      out.set(parts[i], off);
      off += parts[i].length;
    }
    return out;
  }

  function u16(value) {
    var n = Number(value) & 0xFFFF;
    return new Uint8Array([n & 255, (n >> 8) & 255]);
  }

  function u32(value) {
    var n = Number(value) >>> 0;
    return new Uint8Array([n & 255, (n >>> 8) & 255, (n >>> 16) & 255, (n >>> 24) & 255]);
  }

  function i32(value) {
    var n = Number(value) | 0;
    return u32(n);
  }

  function view(bytes) {
    return new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  }

  function padBytes(bytes, size) {
    var out = new Uint8Array(size);
    out.set(bytes.slice(0, size));
    return out;
  }

  function paddedName(text, size) {
    return padBytes(utf8(text), size);
  }

  function signedByte(value) {
    var n = Number(value) & 0xFF;
    return n > 127 ? n - 256 : n;
  }

  function u8(value) {
    return new Uint8Array([Number(value) & 0xFF]);
  }

  function decodePath(encoded, pathBytes) {
    if (encoded === 0xFF || encoded >= 0xC0) return {unknown: true, hashSize: 0, hops: 0, bytes: new Uint8Array(0)};
    var hashSize = (encoded >> 6) + 1;
    var hops = encoded & 0x3F;
    return {unknown: false, hashSize: hashSize, hops: hops, bytes: pathBytes.slice(0, hashSize * hops)};
  }

  function parseSelfInfo(frame) {
    var v = view(frame);
    return {
      advType: frame[1] & 0x0F,
      txPower: signedByte(frame[2]),
      maxTxPower: signedByte(frame[3]),
      pubkey: hex(frame.slice(4, 36)),
      latitude: v.getInt32(36, true) / 1000000,
      longitude: v.getInt32(40, true) / 1000000,
      multiAcks: !!frame[44],
      advertLocPolicy: frame[45],
      telemetryModes: frame[46],
      manualAdd: frame[47],
      freqKhz: v.getUint32(48, true),
      bwHz: v.getUint32(52, true),
      sf: frame[56],
      cr: frame[57],
      name: cstring(frame, 58, frame.length)
    };
  }

  function parseDeviceInfo(frame) {
    var v = view(frame);
    return {
      firmwareCode: frame[1],
      maxContacts: frame[2] * 2,
      maxChannels: frame[3],
      blePin: v.getUint32(4, true),
      firmwareDate: cstring(frame, 8, 20),
      model: cstring(frame, 20, 60),
      version: cstring(frame, 60, 80),
      repeat: !!frame[80],
      pathHashMode: frame[81]
    };
  }

  function parseContact(frame) {
    var v = view(frame);
    var path = frame.slice(36, 100);
    var opl = frame[35];
    return {
      pubkey: hex(frame.slice(1, 33)),
      prefix: hex(frame.slice(1, 7)),
      type: frame[33],
      flags: frame[34],
      outPathLen: opl,
      outPath: decodePath(opl, path),
      name: cstring(frame, 100, 132),
      lastAdvert: v.getUint32(132, true),
      latitude: v.getInt32(136, true) / 1000000,
      longitude: v.getInt32(140, true) / 1000000,
      lastModified: v.getUint32(144, true)
    };
  }

  function parseChannel(frame) {
    return {
      index: frame[1],
      name: cstring(frame, 2, 34),
      secret: hex(frame.slice(34, 50))
    };
  }

  function parseBattery(frame) {
    var v = view(frame);
    return {
      voltageMv: v.getUint16(1, true),
      storageUsedKb: v.getUint32(3, true),
      storageTotalKb: v.getUint32(7, true)
    };
  }

  function parseCustomVars(frame) {
    var text = fromUtf8(frame.slice(1));
    var result = {};
    if (!text) return result;
    var parts = text.split(",");
    for (var i = 0; i < parts.length; i++) {
      var at = parts[i].indexOf(":");
      if (at > 0) result[parts[i].slice(0, at)] = parts[i].slice(at + 1);
    }
    return result;
  }

  function parseTuning(frame) {
    var v = view(frame);
    return {rxDelayMs: v.getUint32(1, true), airtimeFactorMs: v.getUint32(5, true)};
  }

  function parseAutoAdd(frame) {
    return {config: frame[1], maxHops: frame[2]};
  }

  function parseDefaultScope(frame) {
    if (frame.length < 48) return {name: "", key: ""};
    return {name: cstring(frame, 1, 32), key: hex(frame.slice(32, 48))};
  }

  function parseStats(frame) {
    var v = view(frame);
    var type = frame[1];
    if (type === 0) {
      return {
        type: "core",
        batteryMv: v.getUint16(2, true),
        uptimeSeconds: v.getUint32(4, true),
        errors: v.getUint16(8, true)
      };
    }
    if (type === 1) {
      return {
        type: "radio",
        noiseFloorDbm: v.getInt16(2, true),
        lastRssiDbm: v.getInt8(4),
        lastSnrDb: v.getInt8(5) / 4,
        txAirtimeSeconds: v.getUint32(6, true)
      };
    }
    if (type === 2) {
      return {
        type: "packets",
        rxTotal: v.getUint32(2, true),
        txTotal: v.getUint32(6, true),
        txDelivered: v.getUint32(10, true),
        rxValid: v.getUint32(18, true),
        rxDirectForwarded: v.getUint32(22, true)
      };
    }
    return {type: "unknown", raw: hex(frame)};
  }

  function parseMessage(frame) {
    var v = view(frame);
    var code = frame[0];
    var msg = {txtType: TXT_TYPE.PLAIN, snr: 0, pathLen: 0xFF, timestamp: 0, text: "", extra: null};
    if (code === RESP.CONTACT_MSG_RECV || code === RESP.CONTACT_MSG_RECV_V3) {
      msg.kind = "contact";
      msg.contactPrefix = hex(frame.slice(code === RESP.CONTACT_MSG_RECV_V3 ? 4 : 1, code === RESP.CONTACT_MSG_RECV_V3 ? 10 : 7));
      var pos;
      if (code === RESP.CONTACT_MSG_RECV_V3) {
        msg.snr = signedByte(frame[1]) / 4;
        msg.pathLen = frame[10];
        msg.txtType = frame[11] & 0x3F;
        msg.timestamp = v.getUint32(12, true);
        pos = 16;
      } else {
        msg.pathLen = frame[7];
        msg.txtType = frame[8] & 0x3F;
        msg.timestamp = v.getUint32(9, true);
        pos = 13;
      }
      if (msg.txtType === TXT_TYPE.SIGNED_PLAIN && frame.length >= pos + 4) {
        msg.extra = hex(frame.slice(pos, pos + 4));
        pos += 4;
      }
      msg.text = fromUtf8(frame.slice(pos));
      return msg;
    }
    if (code === RESP.CHANNEL_MSG_RECV || code === RESP.CHANNEL_MSG_RECV_V3) {
      msg.kind = "channel";
      var at;
      if (code === RESP.CHANNEL_MSG_RECV_V3) {
        msg.snr = signedByte(frame[1]) / 4;
        msg.channelIndex = frame[4];
        msg.pathLen = frame[5];
        msg.txtType = frame[6] & 0x3F;
        msg.timestamp = v.getUint32(7, true);
        at = 11;
      } else {
        msg.channelIndex = frame[1];
        msg.pathLen = frame[2];
        msg.txtType = frame[3] & 0x3F;
        msg.timestamp = v.getUint32(4, true);
        at = 8;
      }
      msg.text = fromUtf8(frame.slice(at));
      var split = msg.text.indexOf(": ");
      if (split > 0) {
        msg.sender = msg.text.slice(0, split);
        msg.body = msg.text.slice(split + 2);
      } else {
        msg.sender = "";
        msg.body = msg.text;
      }
      return msg;
    }
    if (code === RESP.CHANNEL_DATA_RECV) {
      msg.kind = "channel_data";
      msg.snr = signedByte(frame[1]) / 4;
      msg.channelIndex = frame[4];
      msg.pathLen = frame[5];
      msg.dataType = v.getUint16(6, true);
      var length = frame[8];
      msg.data = frame.slice(9, 9 + length);
      return msg;
    }
    return null;
  }

  function isError(frame) {
    return frame[0] === RESP.ERR;
  }

  function defaultDone(frame) {
    return !isError(frame);
  }

  function CompanionProtocol(sendFrame) {
    this.sendFrame = sendFrame;
    this.queue = [];
    this.current = null;
    this.closed = false;
    this.selfInfo = null;
    this.deviceInfo = null;
    this.handlers = {};
    this._draining = false;
    this._drainAgain = false;
  }

  CompanionProtocol.prototype.on = function (name, fn) {
    this.handlers[name] = fn;
    return this;
  };

  CompanionProtocol.prototype._emit = function (name, data) {
    var fn = this.handlers[name];
    if (!fn) return;
    try {
      fn(data);
    } catch (e) {
      this._emit("error", e);
    }
  };

  CompanionProtocol.prototype.close = function (reason) {
    if (this.closed) return;
    this.closed = true;
    var error = new Error(reason || "Companion connection closed");
    if (this.current) {
      this._finishCurrent(error);
    }
    while (this.queue.length) {
      var item = this.queue.shift();
      try { item.reject(error); } catch (e) {}
    }
    this._emit("closed", error);
  };

  CompanionProtocol.prototype._finishCurrent = function (error, value) {
    var item = this.current;
    if (!item) return;
    this.current = null;
    try { clearTimeout(item.timer); } catch (e) {}
    if (error) item.reject(error);
    else item.resolve(value);
    this._next();
  };

  CompanionProtocol.prototype._next = function () {
    if (this.closed || this.current || !this.queue.length) return;
    var that = this;
    var item = this.queue.shift();
    this.current = item;
    if (item.timeoutMs > 0) {
      item.timer = setTimeout(function () {
        if (that.current === item) {
          that._finishCurrent(new Error("Companion command timed out"));
        }
      }, item.timeoutMs);
    }
    if (item.noReply) {
      try {
        var queued = this.sendFrame(item.payload);
        if (queued && typeof queued.then === "function") {
          queued.then(null, function () {});
        }
      } catch (e) {}
      this._finishCurrent(null, []);
      return;
    }
    try {
      var sent = this.sendFrame(item.payload);
      if (sent && typeof sent.then === "function") {
        sent.then(null, function (error) {
          if (that.current === item) that._finishCurrent(error);
        });
      }
    } catch (e) {
      this._finishCurrent(e);
    }
  };

  CompanionProtocol.prototype.request = function (payload, options) {
    options = options || {};
    var that = this;
    return new Promise(function (resolve, reject) {
      if (that.closed) {
        reject(new Error("Companion connection closed"));
        return;
      }
      that.queue.push({
        payload: payload,
        frames: [],
        done: options.done || defaultDone,
        timeoutMs: options.timeoutMs == null ? 4000 : options.timeoutMs,
        noReply: !!options.noReply,
        resolve: resolve,
        reject: reject,
        timer: null
      });
      that._next();
    });
  };

  CompanionProtocol.prototype.send = function (payload) {
    return this.request(payload, {timeoutMs: 0, noReply: true});
  };

  CompanionProtocol.prototype.handlePayload = function (payload) {
    payload = payload instanceof Uint8Array ? payload : new Uint8Array(payload);
    if (!payload.length) return;
    if (this.closed) return;
    var code = payload[0];
    if (code >= 0x80) {
      this._handlePush(payload);
      return;
    }
    var item = this.current;
    if (!item) {
      this._emit("unexpected", payload);
      return;
    }
    item.frames.push(payload);
    if (code === RESP.ERR) {
      var errCode = payload.length > 1 ? payload[1] : 6;
      this._finishCurrent(new CompanionError(ERROR_NAMES[errCode] || ("Companion error " + errCode), errCode));
      return;
    }
    var done = false;
    try {
      done = item.done(payload, item.frames);
    } catch (e) {
      this._finishCurrent(e);
      return;
    }
    if (done) this._finishCurrent(null, item.frames);
  };

  CompanionProtocol.prototype._handlePush = function (payload) {
    var v = view(payload);
    var code = payload[0];
    if (code === PUSH.MSG_WAITING) {
      this.drainMessages();
      return;
    }
    if (code === PUSH.SEND_CONFIRMED && payload.length >= 9) {
      this._emit("ack", {ack: v.getUint32(1, true), tripMs: v.getUint32(5, true)});
      return;
    }
    if (code === PUSH.NEW_ADVERT) {
      var contact = parseContact(payload);
      this._emit("advert", {isNew: true, contact: contact});
      return;
    }
    if (code === PUSH.ADVERT && payload.length >= 33) {
      this._emit("advert", {isNew: false, pubkey: hex(payload.slice(1, 33))});
      return;
    }
    if (code === PUSH.PATH_UPDATED && payload.length >= 33) {
      this._emit("contactChanged", hex(payload.slice(1, 33)));
      return;
    }
    if (code === PUSH.LOGIN_SUCCESS || code === PUSH.LOGIN_FAIL) {
      var info = {ok: code === PUSH.LOGIN_SUCCESS, prefix: hex(payload.slice(2, 8)), permission: 0};
      if (code === PUSH.LOGIN_SUCCESS) {
        info.permission = payload[1] || 0;
        if (payload.length >= 14) {
          info.tag = v.getUint32(8, true);
          info.acl = payload[12];
          info.firmware = payload[13];
        }
      }
      this._emit("login", info);
      return;
    }
    if (code === PUSH.BINARY_RESPONSE && payload.length >= 6) {
      this._emit("binaryResponse", {tag: v.getUint32(2, true), data: payload.slice(6)});
      return;
    }
    if (code === PUSH.PATH_DISCOVERY_RESPONSE) {
      this._emit("pathDiscovered", payload);
    }
    this._emit("push", {code: code, payload: payload});
  };

  CompanionProtocol.prototype.drainMessages = function () {
    if (this._draining) {
      this._drainAgain = true;
      return;
    }
    this._draining = true;
    this._drainAgain = false;
    var that = this;
    function step() {
      return that.request(u8(CMD.SYNC_NEXT_MESSAGE), {
        timeoutMs: 6000,
        done: function (frame) {
          var c = frame[0];
          return c === RESP.NO_MORE_MESSAGES || c === RESP.CONTACT_MSG_RECV ||
            c === RESP.CONTACT_MSG_RECV_V3 || c === RESP.CHANNEL_MSG_RECV ||
            c === RESP.CHANNEL_MSG_RECV_V3 || c === RESP.CHANNEL_DATA_RECV;
        }
      }).then(function (frames) {
        var last = frames[frames.length - 1];
        if (last[0] === RESP.NO_MORE_MESSAGES) {
          if (that._drainAgain) {
            that._drainAgain = false;
            return step();
          }
          that._draining = false;
          return null;
        }
        var msg = parseMessage(last);
        if (msg) that._emit("message", msg);
        if (that._drainAgain) {
          that._drainAgain = false;
          return step();
        }
        return step();
      }, function (error) {
        that._draining = false;
        if (!that.closed) that._emit("error", error);
      });
    }
    step();
  };

  // -- builders -------------------------------------------------------------

  var cmd = {
    appStart: function () { return new Uint8Array([CMD.APP_START, 3, 0, 0, 0, 0, 0, 0]); },
    deviceQuery: function () { return new Uint8Array([CMD.DEVICE_QUERY, 3]); },
    getContacts: function () { return u8(CMD.GET_CONTACTS); },
    getContactByKey: function (pubkeyHex) { return concat([u8(CMD.GET_CONTACT_BY_KEY), fromHex(pubkeyHex)]); },
    removeContact: function (pubkeyHex) { return concat([u8(CMD.REMOVE_CONTACT), fromHex(pubkeyHex)]); },
    resetPath: function (pubkeyHex) { return concat([u8(CMD.RESET_PATH), fromHex(pubkeyHex)]); },
    shareContact: function (pubkeyHex) { return concat([u8(CMD.SHARE_CONTACT), fromHex(pubkeyHex)]); },
    exportContact: function (pubkeyHex) {
      return pubkeyHex ? concat([u8(CMD.EXPORT_CONTACT), fromHex(pubkeyHex)]) : u8(CMD.EXPORT_CONTACT);
    },
    importContact: function (raw) { return concat([u8(CMD.IMPORT_CONTACT), raw instanceof Uint8Array ? raw : fromHex(raw)]); },
    addUpdateContact: function (contact) {
      var nameBytes = paddedName(contact.name || "", 32);
      return concat([
        u8(CMD.ADD_UPDATE_CONTACT), fromHex(contact.pubkey), u8(contact.type == null ? ADV_TYPE.CHAT : contact.type),
        u8(contact.flags || 0), u8(0xFF), new Uint8Array(64), nameBytes,
        u32(contact.lastAdvert || 0), i32(Math.round((contact.latitude || 0) * 1000000)),
        i32(Math.round((contact.longitude || 0) * 1000000)), u32(contact.lastModified || Math.floor(Date.now() / 1000))
      ]);
    },
    sendText: function (pubkeyHex, text, txtType, attempt, timestamp) {
      var pk = fromHex(pubkeyHex);
      return concat([
        u8(CMD.SEND_TXT_MSG), u8(txtType == null ? TXT_TYPE.PLAIN : txtType), u8(attempt || 0),
        u32(timestamp == null ? Math.floor(Date.now() / 1000) : timestamp), pk.slice(0, 6), utf8(text)
      ]);
    },
    sendChannelText: function (index, text, timestamp) {
      return concat([
        u8(CMD.SEND_CHANNEL_TXT_MSG), u8(0), u8(index),
        u32(timestamp == null ? Math.floor(Date.now() / 1000) : timestamp), utf8(text)
      ]);
    },
    sendLogin: function (pubkeyHex, password) { return concat([u8(CMD.SEND_LOGIN), fromHex(pubkeyHex), utf8(password || "")]); },
    logout: function (pubkeyHex) { return concat([u8(CMD.LOGOUT), fromHex(pubkeyHex)]); },
    hasConnection: function (pubkeyHex) { return concat([u8(CMD.HAS_CONNECTION), fromHex(pubkeyHex)]); },
    getChannel: function (index) { return concat([u8(CMD.GET_CHANNEL), u8(index)]); },
    getChannels: function () { return u8(CMD.GET_CHANNEL); },
    setChannel: function (index, name, secretHex) {
      return concat([u8(CMD.SET_CHANNEL), u8(index), paddedName(name || "", 32), padBytes(fromHex(secretHex || ""), 16)]);
    },
    getTime: function () { return u8(CMD.GET_DEVICE_TIME); },
    setTime: function (seconds) { return concat([u8(CMD.SET_DEVICE_TIME), u32(seconds)]); },
    setName: function (name) { return concat([u8(CMD.SET_ADVERT_NAME), utf8(name)]); },
    setPosition: function (lat, lon) {
      return concat([u8(CMD.SET_ADVERT_LATLON), i32(Math.round(lat * 1000000)), i32(Math.round(lon * 1000000))]);
    },
    sendAdvert: function (flood) { return concat([u8(CMD.SEND_SELF_ADVERT), u8(flood ? 1 : 0)]); },
    setRadio: function (freqKhz, bwHz, sf, cr, repeat) {
      return concat([u8(CMD.SET_RADIO_PARAMS), u32(freqKhz), u32(bwHz), u8(sf), u8(cr), u8(repeat ? 1 : 0)]);
    },
    setTxPower: function (power) { return concat([u8(CMD.SET_RADIO_TX_POWER), u8(power)]); },
    getBatteryStorage: function () { return u8(CMD.GET_BATT_AND_STORAGE); },
    getTuning: function () { return u8(CMD.GET_TUNING_PARAMS); },
    setTuning: function (rxMs, airtimeFactorMs) { return concat([u8(CMD.SET_TUNING_PARAMS), u32(rxMs), u32(airtimeFactorMs)]); },
    setPin: function (pin) { return concat([u8(CMD.SET_DEVICE_PIN), u32(pin)]); },
    setOtherParams: function (manualAdd, telemetryModes, advertLocPolicy, multiAcks) {
      return concat([u8(CMD.SET_OTHER_PARAMS), u8(manualAdd), u8(telemetryModes), u8(advertLocPolicy), u8(multiAcks ? 1 : 0)]);
    },
    getCustomVars: function () { return u8(CMD.GET_CUSTOM_VARS); },
    setCustomVar: function (name, value) { return concat([u8(CMD.SET_CUSTOM_VAR), utf8(name + ":" + value)]); },
    setFloodScope: function (keyHex) {
      if (keyHex === null || keyHex === undefined || keyHex === "") return concat([u8(CMD.SET_FLOOD_SCOPE), u8(1)]);
      return concat([u8(CMD.SET_FLOOD_SCOPE), u8(0), padBytes(fromHex(keyHex), 16)]);
    },
    getDefaultFloodScope: function () { return u8(CMD.GET_DEFAULT_FLOOD_SCOPE); },
    setDefaultFloodScope: function (name, keyHex) {
      if (!name) return u8(CMD.SET_DEFAULT_FLOOD_SCOPE);
      return concat([u8(CMD.SET_DEFAULT_FLOOD_SCOPE), paddedName(name, 31), padBytes(fromHex(keyHex || ""), 16)]);
    },
    getStats: function (type) { return concat([u8(CMD.GET_STATS), u8(type)]); },
    setAutoAdd: function (config, maxHops) { return concat([u8(CMD.SET_AUTOADD_CONFIG), u8(config), u8(maxHops)]); },
    getAutoAdd: function () { return u8(CMD.GET_AUTOADD_CONFIG); },
    getAllowedRepeatFreq: function () { return u8(CMD.GET_ALLOWED_REPEAT_FREQ); },
    setPathHashMode: function (mode) { return concat([u8(CMD.SET_PATH_HASH_MODE), u8(0), u8(mode)]); },
    exportPrivateKey: function () { return u8(CMD.EXPORT_PRIVATE_KEY); },
    importPrivateKey: function (key) { return concat([u8(CMD.IMPORT_PRIVATE_KEY), key instanceof Uint8Array ? key : fromHex(key)]); },
    reboot: function () { return concat([u8(CMD.REBOOT), utf8("reboot")]); },
    factoryReset: function () { return concat([u8(CMD.FACTORY_RESET), utf8("reset")]); },
    runCli: function (line) { return concat([u8(CMD.RUN_CLI_COMMAND), utf8(line)]); },
    sendRawPacket: function (priority, raw) { return concat([u8(CMD.SEND_RAW_PACKET), u8(priority), raw instanceof Uint8Array ? raw : fromHex(raw)]); },
    sendPathDiscovery: function (pubkeyHex) { return concat([u8(CMD.SEND_PATH_DISCOVERY_REQ), u8(0), fromHex(pubkeyHex)]); },
    signStart: function () { return u8(CMD.SIGN_START); },
    signData: function (bytes) { return concat([u8(CMD.SIGN_DATA), bytes]); },
    signFinish: function () { return u8(CMD.SIGN_FINISH); }
  };

  // -- high-level operations ------------------------------------------------

  CompanionProtocol.prototype.start = function () {
    var that = this;
    return this.request(cmd.appStart(), {
      done: function (f) { return f[0] === RESP.SELF_INFO; }
    }).then(function (frames) {
      that.selfInfo = parseSelfInfo(frames[frames.length - 1]);
      return that.request(cmd.deviceQuery(), {
        done: function (f) { return f[0] === RESP.DEVICE_INFO; }
      });
    }).then(function (frames) {
      that.deviceInfo = parseDeviceInfo(frames[frames.length - 1]);
      return {selfInfo: that.selfInfo, deviceInfo: that.deviceInfo};
    });
  };

  CompanionProtocol.prototype.getContacts = function () {
    return this.request(cmd.getContacts(), {
      done: function (f) { return f[0] === RESP.END_OF_CONTACTS; }
    }).then(function (frames) {
      var contacts = [];
      for (var i = 0; i < frames.length; i++) {
        if (frames[i][0] === RESP.CONTACT) contacts.push(parseContact(frames[i]));
      }
      return contacts;
    });
  };

  CompanionProtocol.prototype.getContact = function (pubkeyHex) {
    return this.request(cmd.getContactByKey(pubkeyHex), {
      done: function (f) { return f[0] === RESP.CONTACT; }
    }).then(function (frames) { return parseContact(frames[frames.length - 1]); });
  };

  CompanionProtocol.prototype.getChannels = function () {
    return this.request(cmd.getChannels(), {
      done: function (f, frames) {
        var count = 0;
        for (var i = 0; i < frames.length; i++) if (frames[i][0] === RESP.CHANNEL_INFO) count++;
        return count >= MAX_CHANNELS;
      }
    }).then(function (frames) {
      var channels = [];
      for (var i = 0; i < frames.length; i++) {
        if (frames[i][0] === RESP.CHANNEL_INFO) channels.push(parseChannel(frames[i]));
      }
      channels.sort(function (a, b) { return a.index - b.index; });
      return channels;
    });
  };

  CompanionProtocol.prototype.setChannel = function (index, name, secretHex) {
    return this.request(cmd.setChannel(index, name, secretHex), {done: function (f) { return f[0] === RESP.OK; }});
  };

  CompanionProtocol.prototype.sendText = function (pubkeyHex, text, txtType) {
    var attempt = Math.floor(Math.random() * 4);
    return this.request(cmd.sendText(pubkeyHex, text, txtType || 0, attempt), {
      done: function (f) { return f[0] === RESP.SENT; }
    }).then(function (frames) {
      var f = frames[frames.length - 1];
      var v = view(f);
      return {flood: !!f[1], ack: v.getUint32(2, true), timeoutMs: v.getUint32(6, true)};
    });
  };

  CompanionProtocol.prototype.sendChannelText = function (index, text) {
    return this.request(cmd.sendChannelText(index, text), {done: function (f) { return f[0] === RESP.OK; }});
  };

  CompanionProtocol.prototype.getTime = function () {
    return this.request(cmd.getTime(), {done: function (f) { return f[0] === RESP.CURR_TIME; }}).then(function (frames) {
      return view(frames[frames.length - 1]).getUint32(1, true);
    });
  };

  CompanionProtocol.prototype.setTime = function (seconds) {
    return this.request(cmd.setTime(seconds), {done: function (f) { return f[0] === RESP.OK; }});
  };

  CompanionProtocol.prototype.getBatteryStorage = function () {
    return this.request(cmd.getBatteryStorage(), {done: function (f) { return f[0] === RESP.BATT_AND_STORAGE; }}).then(function (frames) {
      return parseBattery(frames[frames.length - 1]);
    });
  };

  CompanionProtocol.prototype.getCustomVars = function () {
    return this.request(cmd.getCustomVars(), {done: function (f) { return f[0] === RESP.CUSTOM_VARS; }}).then(function (frames) {
      return parseCustomVars(frames[frames.length - 1]);
    });
  };

  CompanionProtocol.prototype.setCustomVar = function (name, value) {
    return this.request(cmd.setCustomVar(name, value), {done: function (f) { return f[0] === RESP.OK; }});
  };

  CompanionProtocol.prototype.getTuning = function () {
    return this.request(cmd.getTuning(), {done: function (f) { return f[0] === RESP.TUNING_PARAMS; }}).then(function (frames) {
      return parseTuning(frames[frames.length - 1]);
    });
  };

  CompanionProtocol.prototype.getAutoAdd = function () {
    return this.request(cmd.getAutoAdd(), {done: function (f) { return f[0] === RESP.AUTOADD_CONFIG; }}).then(function (frames) {
      return parseAutoAdd(frames[frames.length - 1]);
    });
  };

  CompanionProtocol.prototype.getDefaultScope = function () {
    return this.request(cmd.getDefaultFloodScope(), {done: function (f) { return f[0] === RESP.DEFAULT_FLOOD_SCOPE; }}).then(function (frames) {
      return parseDefaultScope(frames[frames.length - 1]);
    });
  };

  CompanionProtocol.prototype.getAllowedRepeatFreq = function () {
    return this.request(cmd.getAllowedRepeatFreq(), {done: function (f) { return f[0] === RESP.ALLOWED_REPEAT_FREQ; }}).then(function (frames) {
      var f = frames[frames.length - 1];
      var v = view(f);
      var ranges = [];
      for (var off = 1; off + 8 <= f.length; off += 8) ranges.push({lowKhz: v.getUint32(off, true), highKhz: v.getUint32(off + 4, true)});
      return ranges;
    });
  };

  CompanionProtocol.prototype.getStats = function (type) {
    return this.request(cmd.getStats(type), {done: function (f) { return f[0] === RESP.STATS; }}).then(function (frames) {
      return parseStats(frames[frames.length - 1]);
    });
  };

  CompanionProtocol.prototype.runCli = function (line) {
    return this.request(cmd.runCli(line), {done: function (f) { return f[0] === RESP.CLI_REPLY; }}).then(function (frames) {
      return fromUtf8(frames[frames.length - 1].slice(1));
    });
  };

  CompanionProtocol.prototype.confirm = function (payload) {
    return this.request(payload, {done: function (f) { return f[0] === RESP.OK; }});
  };

  CompanionProtocol.prototype.exportContact = function (pubkeyHex) {
    return this.request(cmd.exportContact(pubkeyHex), {
      done: function (f) { return f[0] === RESP.EXPORT_CONTACT; }
    }).then(function (frames) { return frames[frames.length - 1].slice(1); });
  };

  CompanionProtocol.prototype.exportPrivateKey = function () {
    return this.request(cmd.exportPrivateKey(), {
      done: function (f) { return f[0] === RESP.PRIVATE_KEY || f[0] === RESP.DISABLED; }
    }).then(function (frames) {
      var f = frames[frames.length - 1];
      if (f[0] !== RESP.PRIVATE_KEY) throw new Error("Private key export is disabled");
      return f.slice(1, 65);
    });
  };

  CompanionProtocol.prototype.login = function (pubkeyHex, password) {
    return this.request(cmd.sendLogin(pubkeyHex, password), {
      done: function (f) { return f[0] === RESP.SENT; }
    });
  };

  var api = {
    CompanionProtocol: CompanionProtocol,
    CompanionError: CompanionError,
    RESP: RESP,
    CMD: CMD,
    PUSH: PUSH,
    ADV_TYPE: ADV_TYPE,
    TXT_TYPE: TXT_TYPE,
    MAX_CHANNELS: MAX_CHANNELS,
    MAX_PAYLOAD: MAX_PAYLOAD,
    cmd: cmd,
    utf8: utf8,
    fromUtf8: fromUtf8,
    hex: hex,
    fromHex: fromHex,
    concat: concat,
    u8: u8,
    u16: u16,
    u32: u32,
    parseSelfInfo: parseSelfInfo,
    parseDeviceInfo: parseDeviceInfo,
    parseContact: parseContact,
    parseChannel: parseChannel,
    parseBattery: parseBattery,
    parseCustomVars: parseCustomVars,
    parseTuning: parseTuning,
    parseAutoAdd: parseAutoAdd,
    parseDefaultScope: parseDefaultScope,
    parseStats: parseStats,
    parseMessage: parseMessage
  };

  root.MeshCoreProtocol = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);