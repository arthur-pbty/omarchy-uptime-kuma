.pragma library

// Pure helpers for the bar plugin that reads Uptime Kuma or Vigie. No QML
// types here, so test/run.js can load this file in Node and check it.

var STATUSES = ["up", "down", "pending", "maintenance", "paused"]
var NETWORK = ["ping", "port", "dns", "tailscale-ping", "snmp", "radius", "globalping"]
var WEB = ["http", "keyword", "json-query", "real-browser", "websocket-upgrade"]

function str(v, limit) {
  if (v === undefined || v === null) return ""
  // Control characters and the marks that reorder text on screen.
  var t = String(v).replace(/[\u0000-\u001f\u007f-\u009f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]/g, " ")
  return t.length > (limit || 300) ? t.slice(0, limit || 300) : t
}

// For sinks whose text format the plugin does not control (notifications, tooltips).
function plain(v, limit) { return str(v, limit).replace(/[<>&]/g, "") }

function num(v, fallback, lo, hi) {
  if (v === null || v === undefined || v === "" || typeof v === "boolean") return fallback
  var n = Number(v)
  if (!isFinite(n)) return fallback
  return Math.max(lo, Math.min(hi, n))
}

function webLink(v) {
  return typeof v === "string" && v.length <= 1000 && /^https?:\/\/[A-Za-z0-9\[][\x21-\x7e]*$/i.test(v)
         && v.indexOf("\\") < 0 && !/^https?:\/\/[^\/?#]*@/i.test(v) ? v : ""
}

var PRODUCTS = { kuma: "Uptime Kuma", vigie: "Vigie" }

// "" as long as nobody knows what answers at this address.
function product(session) { return PRODUCTS[session.kind] || "" }

// For texts that may or may not name the server: .arg() warns about the others.
function fill(text, name) { return String(text).split("%1").join(name) }

// The server's own page, or the one of a monitor.
function page(session, id) {
  var base = webLink(session.server).replace(/\/+$/, "")
  if (!base) return ""
  var n = num(id, 0, 0, 1e9), one = n >= 1 && Math.floor(n) === n
  if (session.kind === "vigie") return base + (one ? "/sondes/" + n : "/")
  return base + (one ? "/dashboard/" + n : "/dashboard")
}

function emptySession() { return { state: "starting", server: "", user: "", kind: "", error: "" } }

function parseSession(d) {
  var states = ["starting", "connecting", "ready", "error", "loggedOut"]
  if (!d || typeof d !== "object" || states.indexOf(d.state) < 0) return emptySession()
  return { state: d.state, server: str(d.server, 500), user: str(d.user, 200), kind: PRODUCTS[str(d.kind, 10)] ? str(d.kind, 10) : "",
           error: str(d.error, 40) }
}

function parseMonitor(d) {
  if (!d || typeof d !== "object") return null
  var id = num(d.id, 0, 0, 1e9)
  if (id < 1 || Math.floor(id) !== id) return null
  var beats = []
  var src = Array.isArray(d.beats) ? d.beats.slice(-40) : []
  for (var i = 0; i < src.length; i++)
    if (Array.isArray(src[i])) beats.push({ status: src[i][0] === null ? null : num(src[i][0], 2, 0, 3), ping: num(src[i][1], null, 0, 1e7) })
  var tags = []
  src = Array.isArray(d.tags) ? d.tags.slice(0, 20) : []
  for (i = 0; i < src.length; i++) tags.push(str(src[i], 130))
  return {
    id: id, name: str(d.name, 120) || "#" + id, kind: str(d.kind, 30), group: str(d.group, 400), tags: tags,
    target: str(d.target, 300), link: webLink(d.link),
    status: STATUSES.indexOf(d.status) >= 0 ? d.status : "pending",
    since: num(d.since, 0, 0, 1e11), at: num(d.at, 0, 0, 1e11), msg: str(d.msg, 300),
    ping: num(d.ping, null, 0, 1e7), avgPing: num(d.avgPing, null, 0, 1e7),
    up24: num(d.up24, null, 0, 1), up30: num(d.up30, null, 0, 1), certEnd: num(d.certEnd, 0, 0, 1e11),
    muted: d.muted === true, maintUntil: num(d.maintUntil, 0, 0, 1e11), cause: num(d.cause, 0, 0, 1e9), beats: beats
  }
}

// The map the widget keeps, from a full snapshot or the ones that changed.
function merge(old, list, full) {
  var out = full ? {} : Object.assign({}, old)
  for (var i = 0; i < (Array.isArray(list) ? Math.min(list.length, 1000) : 0); i++) {
    var m = parseMonitor(list[i])
    if (m) out[m.id] = m
  }
  return out
}

function sorted(map) {
  var out = []
  for (var k in map) if (map[k].kind !== "group") out.push(map[k])
  out.sort(function(a, b) { return a.name.toLowerCase() < b.name.toLowerCase() ? -1 : a.name.toLowerCase() > b.name.toLowerCase() ? 1 : a.id - b.id })
  return out
}

// Vigie: the monitor whose outage explains this one's. It has to be down and
// explained by nothing itself, so that an outage never vanishes from the list.
function causeOf(map, m) {
  var c = m.status === "down" && m.cause ? map[m.cause] : null
  return c && c.status === "down" && !c.cause ? c : null
}
function touched(map, m) {
  var n = 0
  for (var k in map) {
    var c = causeOf(map, map[k])
    if (c && c.id === m.id) n++
  }
  return n
}
function downAs(map, m) { return m.muted ? "muted" : causeOf(map, m) ? "dragged" : "down" }
function ignorable(map, m) { return m.status === "down" && downAs(map, m) !== "dragged" }

// What needs someone.
function broken(map) { return sorted(map).filter(function(m) { return m.status === "down" && downAs(map, m) === "down" }) }

function counts(map) {
  var c = { total: 0, up: 0, down: 0, dragged: 0, muted: 0, pending: 0, maintenance: 0, paused: 0 }
  var l = sorted(map)
  for (var i = 0; i < l.length; i++) {
    if (l[i].status === "paused") { c.paused++; continue }
    c.total++
    if (l[i].status === "down") c[downAs(map, l[i])]++
    else c[l[i].status]++
  }
  return c
}

function barLabel(mode, c) {
  if (mode === "none" || c.total === 0) return ""
  if (c.down > 0) return String(c.down)
  return mode === "count" ? c.up + "/" + c.total : ""
}

function sectionOf(m, mode) {
  if (mode === "group") return m.group
  if (mode === "tag") return m.tags.length ? m.tags[0] : ""
  if (mode === "type") return WEB.indexOf(m.kind) >= 0 ? "@web" : NETWORK.indexOf(m.kind) >= 0 ? "@network"
                            : m.kind === "docker" ? "@docker" : m.kind === "push" ? "@push" : ""
  return ""
}

function groupMode(setting, list) {
  if (setting !== "auto") return setting
  for (var i = 0; i < list.length; i++) if (list[i].group) return "group"
  for (i = 0; i < list.length; i++) if (list[i].tags.length) return "tag"
  return "type"
}

// One strip for a whole section: at each step, the worst of its monitors.
function strip(list, n) {
  var rank = { 1: 0, 3: 1, 2: 2, 0: 3 }
  var out = []
  for (var i = 0; i < n; i++) {
    var worst = null
    for (var j = 0; j < list.length; j++) {
      if (list[j].status === "paused" || list[j].muted) continue
      var b = list[j].beats[list[j].beats.length - n + i]
      if (b && (worst === null || rank[b.status] > rank[worst])) worst = b.status
    }
    out.push(worst)
  }
  return out
}

function average(list, key) {
  var sum = 0, n = 0
  for (var i = 0; i < list.length; i++)
    if (list[i][key] !== null && list[i].status !== "paused" && !list[i].muted) { sum += list[i][key]; n++ }
  return n ? sum / n : null
}

function matches(m, words) {
  var hay = (m.name + " " + m.group + " " + m.tags.join(" ") + " " + m.target + " " + m.kind).toLowerCase()
  for (var i = 0; i < words.length; i++) if (hay.indexOf(words[i]) < 0) return false
  return true
}

// What the list shows: broken first, then ignored, then every section.
function rows(map, opt) {
  var list = sorted(map), out = [], i
  var words = str(opt.query, 100).toLowerCase().split(/\s+/).filter(function(w) { return w !== "" })
  if (words.length) {
    list = list.filter(function(m) { return matches(m, words) })
    for (i = 0; i < list.length; i++) out.push({ kind: "monitor", key: "q" + list[i].id, m: list[i] })
    return out
  }
  var muted = list.filter(function(m) { return m.status === "down" && m.muted })
  function block(label, items) {
    if (!items.length) return
    out.push({ kind: "label", key: label, label: label, count: items.length })
    for (var j = 0; j < items.length; j++) out.push({ kind: "monitor", key: label + items[j].id, m: items[j], pinned: true })
  }
  block("down", broken(map))
  block("muted", muted)
  var mode = groupMode(opt.groupBy, list)
  var names = [], by = {}
  for (i = 0; i < list.length; i++) {
    var s = sectionOf(list[i], mode)
    if (!Object.prototype.hasOwnProperty.call(by, s)) { by[s] = []; names.push(s) }
    by[s].push(list[i])
  }
  // Nothing to fold when there is a single bag of monitors.
  if (mode === "none" || (names.length === 1 && names[0] === "")) {
    if (list.length && out.length) out.push({ kind: "label", key: "all", label: "all", count: list.length })
    for (i = 0; i < list.length; i++) out.push({ kind: "monitor", key: "m" + list[i].id, m: list[i] })
    return out
  }
  names.sort(function(a, b) { return a === "" ? 1 : b === "" ? -1 : a.toLowerCase() < b.toLowerCase() ? -1 : 1 })
  if (out.length) out.push({ kind: "label", key: "all", label: "all", count: list.length })
  for (i = 0; i < names.length; i++) {
    var items = by[names[i]], open = !!(opt.open && opt.open[names[i]])
    var c = { up: 0, down: 0, dragged: 0, muted: 0, total: 0 }
    for (var j = 0; j < items.length; j++) {
      if (items[j].status === "paused") continue
      c.total++
      if (items[j].status === "up") c.up++
      if (items[j].status === "down") c[downAs(map, items[j])]++
    }
    out.push({ kind: "section", key: "s" + names[i], name: names[i], open: open, counts: c,
               strip: strip(items, 30), up24: average(items, "up24"), ping: average(items, "ping") })
    if (open) for (j = 0; j < items.length; j++) out.push({ kind: "monitor", key: "m" + items[j].id, m: items[j], nested: true })
  }
  return out
}

function moveCursor(list, at, step) {
  if (!list.length) return -1
  var i = at
  for (var n = 0; n < list.length; n++) {
    i += step
    if (i < 0 || i >= list.length) return at >= 0 && at < list.length ? at : -1
    if (list[i].kind !== "label") return i
  }
  return at
}

// [amount, unit] in the largest whole unit; the widget writes it out.
function duration(sec) {
  var n = Math.max(0, Math.floor(num(sec, 0, 0, 1e11)))
  if (n < 60) return [n, "s"]
  if (n < 3600) return [Math.floor(n / 60), "m"]
  if (n < 86400) return [Math.floor(n / 3600), "h"]
  return [Math.floor(n / 86400), "d"]
}

// 0.99993 must not read as 100 %.
function percent(v) {
  if (v === null || v === undefined) return null
  if (v >= 1) return { value: 100, decimals: 0 }
  var cut = Math.floor(v * 10000) / 100
  return { value: cut, decimals: cut === Math.floor(cut) ? 0 : 2 }
}

function parseDetail(d) {
  var out = { monitor: 0, hours: 24, chart: [], outages: [], peak: 0 }
  if (!d || typeof d !== "object") return out
  out.monitor = num(d.monitor, 0, 0, 1e9)
  out.hours = d.hours === 720 ? 720 : 24
  var src = Array.isArray(d.chart) ? d.chart.slice(0, 96) : [], i
  for (i = 0; i < src.length; i++) {
    var c = src[i] || {}
    var p = num(c.ping, null, 0, 1e7)
    out.chart.push({ up: num(c.up, null, 0, 1), ping: p })
    if (p !== null && p > out.peak) out.peak = p
  }
  src = Array.isArray(d.outages) ? d.outages.slice(0, 12) : []
  for (i = 0; i < src.length; i++)
    if (src[i]) out.outages.push({ at: num(src[i].at, 0, 0, 1e11), seconds: num(src[i].seconds, 0, 0, 1e11),
                                   ongoing: src[i].ongoing === true, msg: str(src[i].msg, 300) })
  return out
}

var ERRORS = ["auth", "badCode", "needCode", "badUrl", "plainHttp", "missing", "unreachable", "timeout", "tls", "notKuma",
              "noKeyring", "expired", "refused", "busy", "notDown", "notOurs", "noMonitor", "loggedOut",
              "badPassword", "tooMany", "noPassword", "tooOld", "stopped"]
function errorKey(code) { return "error." + (ERRORS.indexOf(code) >= 0 ? code : "internal") }

if (typeof module !== "undefined") module.exports = {
  str: str, plain: plain, num: num, webLink: webLink, product: product, fill: fill, page: page, emptySession: emptySession,
  parseSession: parseSession, parseMonitor: parseMonitor, merge: merge, sorted: sorted, causeOf: causeOf, touched: touched,
  ignorable: ignorable, broken: broken, counts: counts, barLabel: barLabel, rows: rows, strip: strip,
  moveCursor: moveCursor, duration: duration, percent: percent, parseDetail: parseDetail, errorKey: errorKey, ERRORS: ERRORS
}
