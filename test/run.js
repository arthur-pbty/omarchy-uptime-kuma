// node test/run.js
const fs = require("fs"), path = require("path"), assert = require("assert")
const root = path.join(__dirname, "..")
const mod = { exports: {} }
new Function("module", fs.readFileSync(path.join(root, "Kuma.js"), "utf8").replace(".pragma library", ""))(mod)
const K = mod.exports
let n = 0
const test = (name, fn) => { fn(); n++; console.log("ok -", name) }
const mon = (id, o) => Object.assign({ id, name: "M" + id, kind: "http", status: "up", beats: [[1, 10]], up24: 1, ping: 10 }, o)
const map = (...l) => K.merge({}, l, true)

test("counts leave out groups and paused, and keep ignored apart", () => {
  const c = K.counts(map(mon(1), mon(2, { status: "down" }), mon(3, { status: "down", muted: true }), mon(4, { status: "paused" }), mon(5, { kind: "group", status: "down" })))
  assert.deepStrictEqual(c, { total: 3, up: 1, down: 1, muted: 1, pending: 0, maintenance: 0, paused: 1 })
  assert.strictEqual(K.barLabel("count", c), "1")
})
test("an ignored outage reads as 1/2, not as an alarm", () => {
  const c = K.counts(map(mon(1), mon(2, { status: "down", muted: true })))
  assert.strictEqual(K.barLabel("count", c), "1/2")
  assert.strictEqual(K.barLabel("problems", c), "")
  assert.strictEqual(K.barLabel("none", c), "")
})
test("rows: down, ignored, then folded sections", () => {
  const r = K.rows(map(mon(1), mon(2, { status: "down" }), mon(3, { status: "down", muted: true, kind: "ping" })), { query: "", groupBy: "auto", open: {} })
  assert.deepStrictEqual(r.map(x => x.kind + ":" + (x.label || x.name || x.m.id)),
    ["label:down", "monitor:2", "label:muted", "monitor:3", "label:all", "section:@network", "section:@web"])
  assert.strictEqual(new Set(r.map(x => x.key)).size, r.length)
})
test("groups win over tags, tags over kinds", () => {
  const names = (...l) => K.rows(map(...l), { query: "", groupBy: "auto", open: {} }).filter(x => x.kind === "section").map(x => x.name)
  assert.deepStrictEqual(names(mon(1, { group: "Home" }), mon(2, { tags: ["prod"] })), ["Home", ""])
  assert.deepStrictEqual(names(mon(1, { tags: ["prod"] }), mon(2)), ["prod", ""])
  assert.deepStrictEqual(names(mon(1, { kind: "docker" })), ["@docker"])
})
test("a group called like an object property is just a name", () => {
  const r = K.rows(map(mon(1, { group: "constructor" }), mon(2, { group: "__proto__x" })), { query: "", groupBy: "group", open: { constructor: true } })
  assert.strictEqual(r.filter(x => x.kind === "section").length, 2)
})
test("search needs every word, in any field", () => {
  const m = map(mon(1, { name: "Photo library", target: "photos.example.org" }), mon(2, { name: "Music" }))
  assert.deepStrictEqual(K.rows(m, { query: " PHOTO example ", groupBy: "auto" }).map(x => x.m.id), [1])
  assert.strictEqual(K.rows(m, { query: "nothing", groupBy: "auto" }).length, 0)
})
test("the cursor skips titles and stays inside", () => {
  const r = K.rows(map(mon(1), mon(2, { status: "down" })), { query: "", groupBy: "auto", open: {} })
  assert.strictEqual(K.moveCursor(r, -1, 1), 1)
  assert.strictEqual(K.moveCursor(r, 1, 1), 3)
  assert.strictEqual(K.moveCursor(r, 3, 1), 3)
  assert.strictEqual(K.moveCursor([], 0, 1), -1)
})
test("a section strip shows the worst of its monitors", () => {
  const l = K.sorted(map(mon(1, { beats: [[1, 1], [1, 1]] }), mon(2, { beats: [[0, null], [1, 1]] })))
  assert.deepStrictEqual(K.strip(l, 3), [null, 0, 1])
})
test("uptime is never rounded up to 100", () => {
  assert.deepStrictEqual(K.percent(0.99999), { value: 99.99, decimals: 2 })
  assert.strictEqual(K.percent(1).value, 100)
  assert.strictEqual(K.percent(null), null)
})
test("durations", () => {
  assert.deepStrictEqual([59, 60, 7200, 200000].map(K.duration), [[59, "s"], [1, "m"], [2, "h"], [2, "d"]])
})
test("only clean web addresses reach the browser", () => {
  for (const bad of ["javascript:alert(1)", "file:///etc/passwd", "https://u:p@example.org/", "http://a b", "https://x\\y", "--help", 5, null])
    assert.strictEqual(K.webLink(bad), "", String(bad))
  assert.strictEqual(K.webLink("https://example.org/a?b=1"), "https://example.org/a?b=1")
  assert.strictEqual(K.dashboard("https://example.org/kuma/", 4), "https://example.org/kuma/dashboard/4")
  assert.strictEqual(K.dashboard("https://example.org", "4/../x"), "https://example.org/dashboard")
})
test("markup never reaches a sink that could render it", () => {
  assert.ok(!/[<>&]/.test(K.plain('<img src="https://example.invalid/t"> & <b>x')))
  assert.strictEqual(K.str("a\u202eb\nc"), "a b c")
})
test("every Text is plain text, every dynamic tooltip and notification is stripped", () => {
  const q = fs.readFileSync(path.join(root, "BarWidget.qml"), "utf8")
  const texts = q.match(/(^|[\s:])Text \{[^]*?\n/g) || []
  assert.strictEqual((q.match(/\bText \{/g) || []).length, (q.match(/textFormat: Text\.PlainText/g) || []).length)
  assert.ok(texts.length > 0)
  assert.ok(!/RichText|StyledText|AutoText|MarkdownText/.test(q))
  const announce = q.slice(q.indexOf("function announce"), q.indexOf("function notifyUser"))
  for (const use of announce.match(/\b(items\[0\]|x)\.(name|msg)/g)) assert.ok(announce.includes("Kuma.plain(" + use), use)
  assert.ok(/notify\.down"\)\.arg\(Kuma\.plain\(list/.test(q))
})
test("hostile or broken messages are bounded", () => {
  assert.deepStrictEqual(K.merge({}, "x", true), {})
  assert.strictEqual(Object.keys(K.merge({}, [null, 5, { id: -1 }, { id: 1.5 }, { id: "9", name: "n".repeat(999), beats: Array(500).fill([1, 1]) }], true)).length, 1)
  const m = K.parseMonitor({ id: 9, name: "n".repeat(999), beats: Array(500).fill([1, 1]), status: "weird", up24: 7, link: "javascript:1" })
  assert.ok(m.name.length === 120 && m.beats.length === 40 && m.status === "pending" && m.up24 === 1 && m.link === "")
  assert.strictEqual(K.parseDetail({ chart: Array(5000).fill({ up: 1, ping: 4 }), outages: Array(99).fill({}) }).chart.length, 96)
  assert.strictEqual(K.parseSession({ state: "evil" }).state, "starting")
})
test("translations: same keys, same placeholders, everything used exists", () => {
  const en = JSON.parse(fs.readFileSync(path.join(root, "i18n/en.json"))), fr = JSON.parse(fs.readFileSync(path.join(root, "i18n/fr.json")))
  assert.deepStrictEqual(Object.keys(en), Object.keys(fr))
  const holes = v => [...new Set(JSON.stringify(v).match(/%\d/g) || [])].sort().join()
  for (const k in en) { assert.strictEqual(holes(en[k]), holes(fr[k]), k); assert.strictEqual(typeof en[k], typeof fr[k], k) }
  const q = fs.readFileSync(path.join(root, "BarWidget.qml"), "utf8")
  for (const m of q.matchAll(/strings\.tn?\("([\w.]+)"[),]/g)) assert.ok(m[1] in en, m[1])
  for (const m of q.matchAll(/strings\.tn\("([\w.]+)"/g)) if (m[1] in en) assert.strictEqual(typeof en[m[1]], "object", m[1])
  for (const e of K.ERRORS.concat("zzz")) assert.ok(K.errorKey(e) in en, e)
})
test("every error the helper can raise has a message", () => {
  const d = fs.readFileSync(path.join(root, "bin/uptime-kuma-daemon"), "utf8")
  for (const m of d.matchAll(/ApiError\("(\w+)"/g)) assert.ok(K.ERRORS.includes(m[1]), m[1])
})
console.log(n + " tests passed")
