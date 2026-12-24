import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Kuma.js" as Kuma

// Uptime Kuma or Vigie in the bar. bin/uptime-kuma-daemon keeps the connection,
// the session and the list of ignored outages; this file sends it JSON lines
// and draws what it answers, so the shell never waits on the network.
BarWidget {
  id: root
  moduleName: "arthur-pbty.uptime-kuma"
  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  // ---------------------------------------------------------------- settings
  function choice(key, options) {
    var v = String(setting(key, options[0]))
    return options.indexOf(v) >= 0 ? v : options[0]
  }
  readonly property string labelMode: choice("barLabel", ["count", "problems", "none"])
  readonly property bool hideWhenHealthy: setting("hideWhenHealthy", "Off") === "On"
  readonly property string groupBy: choice("groupBy", ["auto", "group", "tag", "type", "none"])
  readonly property var helperOptions: ({
    notify: setting("notifications", "On") !== "Off",
    settle: Math.round(Kuma.num(setting("settleSec", 10), 10, 0, 600)),
    certDays: Math.round(Kuma.num(setting("certDays", 14), 14, 0, 90))
  })
  onHelperOptionsChanged: send("configure", helperOptions)
  function script(name) { return Qt.resolvedUrl("bin/" + name).toString().replace(/^file:\/\//, "") }

  // ---------------------------------------------------------------- helper process
  property var session: Kuma.emptySession()
  property var monitors: ({})
  property bool known: false
  property int nextId: 1
  property var callbacks: ({})
  property var outbox: []
  property int restarts: 0
  readonly property bool ready: session.state === "ready"
  // The program at the other end, "This server" as long as nobody knows.
  readonly property string product: Kuma.product(session) || strings.t("server")
  readonly property bool vigie: session.kind === "vigie"
  // Lost connections keep showing the last state, marked as old.
  readonly property bool usable: ready || (known && (session.state === "error" || session.state === "connecting"))
  readonly property var counts: Kuma.counts(monitors)

  function send(cmd, args, cb) {
    var msg = Object.assign({}, args || {}, { cmd: cmd, id: nextId++ })
    if (cb) callbacks[msg.id] = cb
    var line = JSON.stringify(msg) + "\n"
    if (helper.running) helper.write(line)
    else outbox.push(line)          // sent as soon as the helper is up
  }

  function onLine(line) {
    var m
    try { m = JSON.parse(line) } catch (e) { return }
    if (!m || typeof m !== "object") return
    if (m.type === "session") {
      session = Kuma.parseSession(m)
      if (session.state === "loggedOut") { detailId = 0; known = false }
    } else if (m.type === "snapshot") {
      monitors = Kuma.merge({}, m.monitors, true)
      known = m.known === true
      if (detailId && !monitors[detailId]) detailId = 0
    } else if (m.type === "monitors") {
      monitors = Kuma.merge(monitors, m.monitors, false)
    } else if (m.type === "alert") {
      announce(m)
    } else if (m.type === "reply") {
      var cb = callbacks[m.id]
      delete callbacks[m.id]
      if (cb) cb(m.ok === true, m.ok === true ? m.data : Kuma.str(m.error, 40))
    }
  }

  Process {
    id: helper
    command: ["python3", "-I", root.script("uptime-kuma-daemon")]
    running: true
    stdinEnabled: true
    stdout: SplitParser { splitMarker: "\n"; onRead: function(line) { root.onLine(line) } }
    stderr: SplitParser { splitMarker: "\n"; onRead: function(line) { console.warn(line) } }
    onRunningChanged: {
      if (running) {
        var pending = root.outbox
        root.outbox = []
        for (var i = 0; i < pending.length; i++) helper.write(pending[i])
      } else {
        // Every waiting callback fails now instead of hanging forever.
        var cbs = root.callbacks
        root.callbacks = ({})
        for (var k in cbs) cbs[k](false, "internal")
        root.session = Object.assign({}, root.session, { state: "connecting" })
        restartTimer.interval = Math.min(30000, 1000 * Math.pow(2, Math.min(5, root.restarts)))
        root.restarts++
        restartTimer.start()
      }
    }
  }
  Timer {
    id: restartTimer
    onTriggered: { helper.running = true; root.send("configure", root.helperOptions) }
  }
  Timer { running: helper.running; interval: 60000; onTriggered: root.restarts = 0 }

  // ---------------------------------------------------------------- words
  property double now: Date.now() / 1000
  Timer {
    running: root.popupOpen
    interval: 10000; repeat: true; triggeredOnStart: true
    onTriggered: root.now = Date.now() / 1000
  }
  function duration(sec) {
    var d = Kuma.duration(sec)
    return strings.t("dur." + d[1]).arg(Commons.I18n.formatNumber(d[0]))
  }
  function since(at) { return at ? strings.t("since").arg(duration(now - at)) : "" }
  function touched(n) { return n > 0 ? strings.tn("touched", n).arg(Commons.I18n.formatNumber(n)) : "" }
  function join(parts) { return parts.filter(function(x) { return x !== "" }).join(" · ") }
  // Since when, and what it has to do with the other outages.
  function story(m) {
    var cause = Kuma.causeOf(monitors, m)
    return join([since(m.since), cause ? strings.t("because").arg(cause.name) : touched(Kuma.touched(monitors, m))])
  }
  // Not up, and still asking for nothing.
  function quiet(m) { return m.muted || m.status === "paused" || !!Kuma.causeOf(monitors, m) }
  function problem(code) { return Kuma.fill(strings.t(Kuma.errorKey(code)), product) }
  function ms(v) { return v === null || v === undefined ? "" : strings.t("ms").arg(Commons.I18n.formatNumber(v < 10 ? Math.round(v * 10) / 10 : Math.round(v), v < 10 && v % 1 ? 1 : 0)) }
  function percent(v) {
    var p = Kuma.percent(v)
    return p ? strings.t("percent").arg(Commons.I18n.formatNumber(p.value, p.decimals)) : ""
  }
  function clock(at) { return Qt.locale(Commons.I18n.formatLocale).toString(new Date(at * 1000), "HH:mm") }
  function day(at) { return Qt.locale(Commons.I18n.formatLocale).toString(new Date(at * 1000), "d MMM HH:mm") }
  function sectionName(name) {
    var fixed = { "@web": "section.web", "@network": "section.network", "@docker": "section.docker", "@push": "section.push", "": "section.other" }
    return fixed[name] ? strings.t(fixed[name]) : name
  }
  function summary() {
    var c = counts, parts = []
    if (c.up) parts.push(strings.tn("summary.up", c.up).arg(Commons.I18n.formatNumber(c.up)))
    var more = ["dragged", "muted", "pending", "maintenance", "paused"]
    for (var i = 0; i < more.length; i++)
      if (c[more[i]]) parts.push(strings.tn("summary." + more[i], c[more[i]]).arg(Commons.I18n.formatNumber(c[more[i]])))
    return parts.join(" · ")
  }

  // ---------------------------------------------------------------- notifications
  function announce(a) {
    var items = Array.isArray(a.items) ? a.items.slice(0, 50) : []
    var n = Kuma.num(a.count, items.length, 0, 1000)
    if (!items.length) return
    var one = n === 1, name = Kuma.plain(items[0].name, 80)
    var names = items.slice(0, 5).map(function(x) { return Kuma.plain(x.name, 40) }).join(", ")
    if (n > 5) names += " " + strings.tn("notify.more", n - 5).arg(Commons.I18n.formatNumber(n - 5))
    if (a.kind === "down")
      notifyUser("\u{F02D4}", true, one ? strings.t("notify.down").arg(name) : strings.tn("notify.downMany", n).arg(Commons.I18n.formatNumber(n)),
                 join([one ? Kuma.plain(items[0].msg, 200) : names, touched(Kuma.num(a.touched, 0, 0, 1000))]))
    else if (a.kind === "up")
      notifyUser("\u{F05F6}", false, one ? strings.t("notify.up").arg(name) : strings.tn("notify.upMany", n).arg(Commons.I18n.formatNumber(n)),
                 one ? strings.t("notify.upBody").arg(duration(items[0].seconds)) : names)
    else if (a.kind === "cert") {
      var d = Math.round(Kuma.num(items[0].days, 0, -9999, 9999))
      notifyUser("\u{F0124}", false, !one ? strings.tn("notify.certMany", n).arg(Commons.I18n.formatNumber(n))
                 : d < 0 ? strings.t("notify.certExpired") : strings.tn("notify.cert", d).arg(Commons.I18n.formatNumber(d)), names)
    }
  }
  function notifyUser(glyph, urgent, title, body) {
    Quickshell.execDetached(["omarchy-notification-send", "--app-name", product, "-g", glyph,
                             "-u", urgent ? "critical" : "normal", "-t", urgent ? "15000" : "8000", title, body])
  }

  // ---------------------------------------------------------------- actions
  property string notice: ""
  property bool noticeBad: false
  Timer { id: noticeTimer; interval: 5000; onTriggered: root.notice = "" }
  function say(text, bad) { notice = text; noticeBad = !!bad; noticeTimer.restart() }
  function act(cmd, m, args) {
    send(cmd, Object.assign({ monitor: m.id }, args || {}), function(ok, err) {
      var done = { mute: args && args.on === false ? "unmuted" : "muted", pause: "paused", resume: "resumed",
                   maintenance: "maintenance", endMaintenance: "endMaintenance" }[cmd]
      say(ok ? Kuma.fill(strings.t("notice." + done), product) : problem(err), !ok)
    })
  }
  function toggleMute(m) { if (Kuma.ignorable(monitors, m)) act("mute", m, { on: !m.muted }) }
  // What changes the server itself takes two clicks.
  property string armed: ""
  Timer { id: armTimer; interval: 4000; onTriggered: root.armed = "" }
  function twice(cmd, m, args) {
    var key = cmd + m.id
    if (armed === key) { armed = ""; act(cmd, m, args) }
    else { armed = key; armTimer.restart() }
  }
  function browse(url) {
    if (url === "") return
    Quickshell.execDetached(["xdg-open", url])
    close()
  }
  function openMonitor(m) { browse(m.link !== "" ? m.link : Kuma.page(session, m.id)) }
  property bool refreshing: false
  function refresh() {
    if (refreshing) return
    refreshing = true
    send("refresh", {}, function(ok, err) { refreshing = false; if (!ok) say(problem(err), true) })
  }

  // ---------------------------------------------------------------- list and detail
  property string query: ""
  property var openSections: ({})
  property int cursor: -1
  readonly property var rows: popupOpen ? Kuma.rows(monitors, { query: query, groupBy: groupBy, open: openSections }) : []
  onRowsChanged: if (cursor >= rows.length) cursor = rows.length - 1

  function activate(i) {
    var r = rows[i]
    if (!r) return
    if (r.kind === "section") {
      var next = Object.assign({}, openSections)
      next[r.name] = !next[r.name]
      openSections = next
    } else if (r.kind === "monitor") showDetail(r.m.id)
  }

  property int detailId: 0
  property int detailHours: 24
  property var detail: null
  property bool detailBusy: false
  property int detailSeq: 0
  readonly property var shown: detailId && monitors[detailId] ? monitors[detailId] : null
  function showDetail(id) { detailId = id; detail = null; armed = ""; loadDetail() }
  function loadDetail() {
    if (!detailId || !ready) return
    var seq = ++detailSeq
    detailBusy = true
    send("detail", { monitor: detailId, hours: detailHours }, function(ok, data) {
      if (seq !== detailSeq) return           // the user moved on meanwhile
      detailBusy = false
      if (ok) detail = Kuma.parseDetail(data)
      else say(problem(data), true)
    })
  }
  onDetailHoursChanged: loadDetail()
  readonly property string shownStatus: shown ? shown.status : ""
  onShownStatusChanged: if (shown && popupOpen && detail) loadDetail()

  // ---------------------------------------------------------------- sign-in
  property string loginServer: ""
  property string loginUser: ""
  property string loginPassword: ""
  property string loginCode: ""
  property bool loginNeedsCode: false
  property bool loginBusy: false
  property string loginError: ""
  function login() {
    if (loginBusy || loginServer === "") return
    loginBusy = true
    loginError = ""
    send("login", { server: loginServer, user: loginUser, password: loginPassword, code: loginCode }, function(ok, err) {
      loginBusy = false
      loginCode = ""
      if (ok) { loginPassword = ""; loginNeedsCode = false; return }
      loginError = problem(err)
      if (err === "needCode" || err === "badCode") loginNeedsCode = true
      else loginNeedsCode = false
    })
  }

  // ---------------------------------------------------------------- popup
  property bool popupOpen: false
  function close() { popupOpen = false }
  onPopupOpenChanged: {
    armed = ""
    if (!popupOpen) { query = ""; cursor = -1; detailId = 0; loginPassword = ""; loginCode = ""; return }
    loginServer = loginServer || session.server
    loginUser = loginUser || session.user
  }
  // Shape the bar uses to route the shell's summon/hide/toggle IPC.
  readonly property bool opened: popupOpen
  function open() { popupOpen = true }

  // ---------------------------------------------------------------- bar
  readonly property bool healthy: counts.down === 0
  visible: !(hideWhenHealthy && ready && healthy) || popupOpen

  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    readonly property string label: root.vertical || !root.usable ? "" : Kuma.barLabel(root.labelMode, root.counts)
    // md-heart_off / md-heart_broken / md-heart_pulse
    text: (!root.ready ? "\u{F0759}" : root.healthy ? "\u{F05F6}" : "\u{F02D4}") + (label !== "" ? " " + label : "")
    active: root.ready && !root.healthy
    dimmed: !root.ready
    tooltipText: {
      if (root.session.state === "loggedOut") return strings.t("tooltip.loggedOut")
      var lines = []
      if (!root.ready) lines.push(strings.t("tooltip.offline").arg(root.product))
      else if (root.healthy) lines.push(strings.t("tooltip.ok"))
      else {
        var list = Kuma.broken(root.monitors)
        for (var i = 0; i < Math.min(6, list.length); i++) lines.push(strings.t("notify.down").arg(Kuma.plain(list[i].name, 60)))
        if (list.length > 6) lines.push(strings.tn("notify.more", list.length - 6).arg(list.length - 6))
      }
      var s = root.summary()
      if (root.usable && s !== "") lines.push(s)
      lines.push(strings.t("tooltip.hint").arg(root.product))
      return lines.join("\n")
    }
    onPressed: function(mouseButton) {
      if (mouseButton === Qt.RightButton && root.session.server !== "") root.browse(Kuma.page(root.session, 0))
      else if (mouseButton === Qt.MiddleButton) root.refresh()
      else root.popupOpen = !root.popupOpen
    }
  }

  // ---------------------------------------------------------------- look
  readonly property color fg: Commons.Color.popups.text
  readonly property color dim: Qt.darker(Commons.Color.popups.text, 1.5)
  readonly property color accent: Commons.Color.accent
  readonly property color urgent: Commons.Color.urgent
  readonly property color hoverFill: Qt.rgba(fg.r, fg.g, fg.b, 0.07)
  readonly property color selectFill: Qt.rgba(accent.r, accent.g, accent.b, 0.16)
  readonly property color line: Qt.rgba(fg.r, fg.g, fg.b, 0.14)
  function statusColor(s) {
    return s === "up" || s === 1 ? accent : s === "down" || s === 0 ? urgent
         : s === "pending" || s === 2 ? Commons.Color.warning : s === null || s === undefined ? line : dim
  }

  component Label: Text {
    textFormat: Text.PlainText
    color: root.fg
    font.family: Style.font.family
    font.pixelSize: Style.font.body
    elide: Text.ElideRight
    maximumLineCount: 1
  }
  component Small: Label { color: root.dim; font.pixelSize: Style.font.bodySmall }

  // Small round icon button, glyph only.
  component Icon: Item {
    id: ic
    property string glyph: ""
    property string tip: ""
    property bool on: false
    signal clicked()
    implicitWidth: Style.space(30)
    implicitHeight: implicitWidth
    Rectangle {
      anchors.fill: parent
      radius: width / 2
      color: icMouse.containsMouse ? root.hoverFill : "transparent"
      Behavior on color { ColorAnimation { duration: Style.duration(120) } }
    }
    Text {
      anchors.centerIn: parent
      textFormat: Text.PlainText
      text: ic.glyph
      color: !ic.enabled ? root.dim : ic.on ? root.accent : root.fg
      font.family: Style.font.family
      font.pixelSize: Style.font.icon
      scale: icMouse.pressed ? 0.9 : 1
      Behavior on scale { NumberAnimation { duration: Style.duration(90); easing.type: Easing.OutCubic } }
    }
    MouseArea {
      id: icMouse
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: Qt.PointingHandCursor
      onClicked: ic.clicked()
    }
    PanelToolTip { visible: icMouse.containsMouse && ic.tip !== ""; text: ic.tip }
  }

  component Chip: Button {
    property string glyph: ""
    property string label: ""
    iconText: glyph
    text: label
    bordered: true
    foreground: root.fg
    accent: Commons.Color.accent
    fontSize: Style.font.bodySmall
  }

  component Dot: Rectangle {
    property string status: ""
    property bool hollow: false
    width: Style.space(9); height: width; radius: width / 2
    color: hollow ? "transparent" : root.statusColor(status)
    border.width: hollow ? Math.max(1, Style.space(2)) : 0
    border.color: root.statusColor(status)
  }

  // The last checks, oldest first. Height tells an outage apart as well as
  // color: in some themes the two colors are close.
  component Beats: Row {
    id: bt
    property var marks: []
    property int slots: 20
    spacing: Style.space(2)
    Repeater {
      model: bt.slots
      delegate: Rectangle {
        required property int index
        readonly property var mark: bt.marks[bt.marks.length - bt.slots + index]
        readonly property bool calm: mark === 1 || mark === null || mark === undefined
        width: Style.space(3)
        height: Style.space(calm ? 8 : 16)
        anchors.verticalCenter: parent.verticalCenter
        radius: width / 2
        color: root.statusColor(mark)
        opacity: mark === 1 ? 0.6 : 1
      }
    }
  }

  component Figure: Column {
    property string name: ""
    property string value: ""
    property bool bad: false
    spacing: Style.space(2)
    Small { text: parent.name; font.pixelSize: Style.font.caption }
    Label { text: parent.value !== "" ? parent.value : "–"; font.bold: true; color: parent.bad ? root.urgent : root.fg }
  }

  readonly property int rowH: Style.space(44)
  readonly property int sectionH: Style.space(40)
  readonly property int labelH: Style.space(28)
  readonly property int listH: {
    var h = 0
    for (var i = 0; i < rows.length; i++) h += rows[i].kind === "monitor" ? rowH : rows[i].kind === "section" ? sectionH : labelH
    return Math.max(h, Style.space(120))
  }
  readonly property int wantedH: !usable ? loginBoxH : shown ? Style.space(400) + labelH * Math.max(3, Math.min(8, detail ? detail.outages.length : 3)) : Math.min(Style.space(640), Style.space(104) + listH)
  property int loginBoxH: Style.space(420)

  KeyboardPanel {
    id: panel
    anchorItem: root
    owner: root
    bar: root.bar
    open: root.popupOpen
    centerOnBar: false
    focusTarget: panel.loadedContent
    contentWidth: panel.fittedContentWidth(Style.space(560))
    contentHeight: panel.fittedContentHeight(root.wantedH)

    content: PanelKeyCatcher {
      id: keys
      anchors.fill: parent
      implicitHeight: root.wantedH
      blocked: searchField.activeFocus || loginBox.typing

      onCloseRequested: {
        if (root.detailId) root.detailId = 0
        else if (root.query !== "") root.query = ""
        else root.close()
      }
      onMoveRequested: function(dx, dy) {
        if (root.shown) { if (dy) outageList.contentY = Math.max(0, Math.min(outageList.contentHeight - outageList.height, outageList.contentY + dy * root.labelH)); return }
        if (dy !== 0) {
          root.cursor = Kuma.moveCursor(root.rows, root.cursor, dy)
          if (root.cursor >= 0) list.positionViewAtIndex(root.cursor, ListView.Contain)
        }
      }
      onActivateRequested: function(mods) { if (!root.shown && root.cursor >= 0) root.activate(root.cursor) }
      onTabRequested: function(direction) {
        if (root.bar && typeof root.bar.switchPanelFrom === "function") root.bar.switchPanelFrom(root, direction)
      }
      onTextKey: function(t) {
        if (!root.usable) return
        var r = root.rows[root.cursor]
        var m = root.shown || (r && r.kind === "monitor" ? r.m : null)
        if (t === "/" && !root.shown) searchField.forceActiveFocus()
        else if (t === "r") root.refresh()
        else if (t === "o" && m) root.openMonitor(m)
        else if (t === "m" && m) root.toggleMute(m)
      }

      // ------------------------------------------------ sign-in
      Column {
        id: loginBox
        visible: !root.usable
        readonly property bool typing: serverField.activeFocus || userField.activeFocus || passField.activeFocus || codeField.activeFocus
        readonly property bool waiting: root.session.state === "starting" || root.session.state === "connecting"
        anchors { left: parent.left; right: parent.right; top: parent.top }
        spacing: Style.space(8)
        onImplicitHeightChanged: root.loginBoxH = implicitHeight

        Row {
          spacing: Style.space(10)
          Label { text: "\u{F05F6}"; font.pixelSize: Style.font.icon * 1.6; color: root.accent }
          Column {
            width: loginBox.width - Style.space(50)
            Label { text: Kuma.product(root.session) || strings.t("login.title"); font.pixelSize: Style.font.subtitle; font.bold: true }
            Small {
              width: parent.width
              wrapMode: Text.WordWrap
              maximumLineCount: 3
              text: loginBox.waiting ? strings.t("login.connecting")
                  : root.session.state === "error" || root.session.error === "expired" ? root.problem(root.session.error)
                  : strings.t("login.intro")
            }
          }
        }
        Small { text: strings.t("login.server") }
        TextField {
          id: serverField
          width: parent.width
          placeholderText: "https://uptime.example.org"
          text: root.loginServer
          onTextEdited: root.loginServer = text
          onAccepted: userField.forceActiveFocus()
          font.family: Style.font.family
          font.pixelSize: Style.font.body
        }
        Small { text: strings.t("login.user") }
        TextField {
          id: userField
          width: parent.width
          placeholderText: strings.t("login.userHint")
          text: root.loginUser
          onTextEdited: root.loginUser = text
          onAccepted: passField.forceActiveFocus()
          font.family: Style.font.family
          font.pixelSize: Style.font.body
        }
        Small { text: strings.t("login.password") }
        TextField {
          id: passField
          width: parent.width
          password: true
          text: root.loginPassword
          onTextEdited: root.loginPassword = text
          onAccepted: root.login()
          font.family: Style.font.family
          font.pixelSize: Style.font.body
        }
        Small { visible: root.loginNeedsCode; text: strings.t("login.code") }
        TextField {
          id: codeField
          visible: root.loginNeedsCode
          width: parent.width
          text: root.loginCode
          onTextEdited: root.loginCode = text
          onAccepted: root.login()
          font.family: Style.font.family
          font.pixelSize: Style.font.body
        }
        Row {
          spacing: Style.space(8)
          Chip {
            glyph: "\u{F0342}"
            label: root.loginBusy ? strings.t("login.busy") : strings.t("login.submit")
            enabled: !root.loginBusy && root.loginServer !== ""
            onClicked: root.login()
          }
          Chip {
            visible: root.session.state === "error"
            glyph: "\u{F0450}"
            label: strings.t("login.retry")
            onClicked: root.refresh()
          }
        }
        Label {
          width: parent.width
          visible: root.loginError !== ""
          text: root.loginError
          color: root.urgent
          wrapMode: Text.WordWrap
          maximumLineCount: 4
        }
        Small {
          width: parent.width
          text: strings.t("login.keyring")
          font.pixelSize: Style.font.caption
          wrapMode: Text.WordWrap
          maximumLineCount: 4
        }
      }

      // ------------------------------------------------ monitors
      Item {
        id: main
        visible: root.usable && !root.shown
        anchors.fill: parent

        Item {
          id: head
          width: parent.width
          height: Style.space(44)
          Label {
            id: heart
            anchors.verticalCenter: parent.verticalCenter
            text: !root.ready ? "\u{F0759}" : root.healthy ? "\u{F05F6}" : "\u{F02D4}"
            color: !root.ready ? root.dim : root.healthy ? root.accent : root.urgent
            font.pixelSize: Style.font.icon * 1.6
          }
          Column {
            anchors { left: heart.right; leftMargin: Style.space(12); right: headActions.left; verticalCenter: parent.verticalCenter }
            Label {
              width: parent.width
              font.pixelSize: Style.font.subtitle
              font.bold: true
              color: root.ready && !root.healthy ? root.urgent : root.fg
              text: !root.ready ? strings.t("summary.offline")
                  : root.healthy ? strings.t("summary.ok")
                  : strings.tn("summary.down", root.counts.down).arg(Commons.I18n.formatNumber(root.counts.down))
            }
            Small { width: parent.width; text: root.summary() }
          }
          Row {
            id: headActions
            anchors { right: parent.right; verticalCenter: parent.verticalCenter }
            Icon { glyph: "\u{F0450}"; tip: strings.t("action.refresh"); enabled: !root.refreshing; onClicked: root.refresh() }
            Icon { glyph: "\u{F059F}"; tip: strings.t("action.page").arg(root.product); onClicked: root.browse(Kuma.page(root.session, 0)) }
            Icon {
              glyph: "\u{F0343}"
              tip: root.session.user !== "" ? strings.t("action.logout").arg(Kuma.plain(root.session.user, 60)).arg(Kuma.plain(root.session.server, 100))
                   : strings.t("action.signOut").arg(Kuma.plain(root.session.server, 100))
              onClicked: root.send("logout")
            }
          }
        }

        TextField {
          id: searchField
          anchors { top: head.bottom; topMargin: Style.space(8); left: parent.left; right: parent.right }
          placeholderText: strings.t("search")
          text: root.query
          onTextEdited: { root.query = text; root.cursor = text === "" ? -1 : 0 }
          onAccepted: { if (root.cursor >= 0) root.activate(root.cursor); keys.forceActiveFocus() }
          Keys.onEscapePressed: { root.query = ""; keys.forceActiveFocus() }
          Keys.onDownPressed: { keys.forceActiveFocus(); root.cursor = Math.max(0, root.cursor) }
          font.family: Style.font.family
          font.pixelSize: Style.font.body
        }

        ListView {
          id: list
          anchors { top: searchField.bottom; topMargin: Style.space(8); left: parent.left; right: parent.right; bottom: parent.bottom }
          clip: true
          model: root.rows
          boundsBehavior: Flickable.StopAtBounds
          opacity: root.ready ? 1 : 0.55
          delegate: Item {
            id: row
            required property var modelData
            required property int index
            readonly property bool isMonitor: modelData.kind === "monitor"
            readonly property bool isSection: modelData.kind === "section"
            readonly property var m: isMonitor ? modelData.m : null
            readonly property bool hot: rowMouse.containsMouse || rowHover.hovered
            width: list.width
            height: isMonitor ? root.rowH : isSection ? root.sectionH : root.labelH

            Small {
              visible: row.modelData.kind === "label"
              anchors { left: parent.left; bottom: parent.bottom; bottomMargin: Style.space(4) }
              text: row.modelData.kind === "label" ? strings.t("label." + row.modelData.label) + " · " + Commons.I18n.formatNumber(row.modelData.count) : ""
              color: row.modelData.label === "down" ? root.urgent : root.dim
              font.bold: true
            }
            Rectangle {
              visible: row.modelData.kind !== "label"
              anchors.fill: parent
              radius: Style.space(6)
              color: root.cursor === row.index ? root.selectFill : row.hot ? root.hoverFill : "transparent"
            }
            HoverHandler { id: rowHover; enabled: row.modelData.kind !== "label" }
            MouseArea {
              id: rowMouse
              visible: row.modelData.kind !== "label"
              anchors.fill: parent
              hoverEnabled: true
              acceptedButtons: Qt.LeftButton | Qt.MiddleButton
              cursorShape: Qt.PointingHandCursor
              onClicked: function(mouse) {
                root.cursor = row.index
                if (mouse.button === Qt.MiddleButton) { if (row.m) root.openMonitor(row.m) }
                else root.activate(row.index)
              }
            }

            // A section: name, the worst of its last checks, uptime, response
            Label {
              id: fold
              visible: row.isSection
              anchors { left: parent.left; leftMargin: Style.space(6); verticalCenter: parent.verticalCenter }
              text: row.isSection && row.modelData.open ? "\u{F0140}" : Commons.I18n.rightToLeft ? "\u{F0141}" : "\u{F0142}"
              color: root.dim
            }
            Label {
              visible: row.isSection
              anchors { left: fold.right; leftMargin: Style.space(8); right: secStrip.left; rightMargin: Style.space(8); verticalCenter: parent.verticalCenter }
              text: row.isSection ? root.sectionName(row.modelData.name) : ""
              font.bold: true
            }
            Beats {
              id: secStrip
              visible: row.isSection
              slots: root.vigie ? 24 : 20
              marks: row.isSection ? row.modelData.strip : []
              anchors { right: secCount.left; rightMargin: Style.space(10); verticalCenter: parent.verticalCenter }
            }
            Label {
              id: secCount
              visible: row.isSection
              width: Style.space(44)
              horizontalAlignment: Text.AlignRight
              anchors { right: secUp.left; verticalCenter: parent.verticalCenter }
              text: row.isSection ? row.modelData.counts.up + "/" + row.modelData.counts.total : ""
              color: row.isSection && row.modelData.counts.down ? root.urgent : root.fg
              font.pixelSize: Style.font.bodySmall
            }
            Small {
              id: secUp
              visible: row.isSection
              width: Style.space(68)
              horizontalAlignment: Text.AlignRight
              anchors { right: secPing.left; verticalCenter: parent.verticalCenter }
              text: row.isSection ? root.percent(row.modelData.up24) : ""
            }
            Small {
              id: secPing
              visible: row.isSection
              width: Style.space(64)
              horizontalAlignment: Text.AlignRight
              anchors { right: parent.right; rightMargin: Style.space(8); verticalCenter: parent.verticalCenter }
              text: row.isSection ? root.ms(row.modelData.ping) : ""
            }

            // A monitor
            Dot {
              id: dot
              visible: row.isMonitor
              status: row.m ? row.m.status : ""
              hollow: !!row.m && root.quiet(row.m)
              anchors { left: parent.left; leftMargin: row.modelData.nested ? Style.space(24) : Style.space(8); verticalCenter: parent.verticalCenter }
            }
            Column {
              visible: row.isMonitor
              anchors { left: dot.right; leftMargin: Style.space(10); right: tail.left; rightMargin: Style.space(8); verticalCenter: parent.verticalCenter }
              Label { width: parent.width; text: row.m ? row.m.name : "" ; color: row.m && row.m.status === "paused" ? root.dim : root.fg }
              Small {
                width: parent.width
                visible: text !== ""
                color: row.m && row.m.status === "down" && !root.quiet(row.m) ? root.urgent : root.dim
                text: {
                  var m = row.m
                  if (!m) return ""
                  if (m.status === "down") return root.join([root.story(m), Kuma.causeOf(root.monitors, m) ? "" : m.msg])
                  if (m.status === "maintenance") return strings.t("status.maintenance") + (m.maintUntil > root.now ? " " + strings.t("until").arg(root.clock(m.maintUntil)) : "")
                  if (m.status !== "up") return strings.t("status." + m.status)
                  return m.target
                }
              }
            }
            Item {
              id: tail
              visible: row.isMonitor
              anchors { right: parent.right; rightMargin: Style.space(8); verticalCenter: parent.verticalCenter }
              width: quick.visible ? quick.width : figures.width
              height: parent.height
              Row {
                id: figures
                visible: !quick.visible
                anchors { right: parent.right; verticalCenter: parent.verticalCenter }
                Beats {
                  visible: !!row.m && row.m.status !== "paused"
                  slots: root.vigie ? 24 : 16
                  marks: row.m ? row.m.beats.map(function(b) { return b.status }) : []
                  anchors.verticalCenter: parent.verticalCenter
                }
                Small {
                  anchors.verticalCenter: parent.verticalCenter
                  visible: !!row.m && row.m.status === "up"
                  width: Style.space(64)
                  horizontalAlignment: Text.AlignRight
                  text: visible ? root.ms(row.m.ping) : ""
                }
              }
              Row {
                id: quick
                visible: row.isMonitor && row.hot
                anchors { right: parent.right; verticalCenter: parent.verticalCenter }
                Icon {
                  visible: !!row.m && Kuma.ignorable(root.monitors, row.m)
                  glyph: row.m && row.m.muted ? "\u{F009C}" : "\u{F009B}"
                  tip: strings.t(row.m && row.m.muted ? "action.unmute" : "action.muteTip")
                  onClicked: root.toggleMute(row.m)
                }
                Icon { glyph: "\u{F03CC}"; tip: strings.t("action.open"); onClicked: root.openMonitor(row.m) }
              }
            }
          }

          Small {
            anchors.centerIn: parent
            visible: list.count === 0
            text: !root.known ? strings.t("state.loading") : root.query !== "" ? strings.t("empty.search") : strings.t("empty.none").arg(root.product)
          }
        }
      }

      // ------------------------------------------------ one monitor
      Item {
        id: one
        visible: root.usable && !!root.shown
        anchors.fill: parent
        readonly property var m: root.shown || Kuma.parseMonitor({ id: 1 })

        Item {
          id: oneHead
          width: parent.width
          height: Style.space(44)
          Icon {
            id: backBtn
            anchors.verticalCenter: parent.verticalCenter
            glyph: Commons.I18n.rightToLeft ? "\u{F0054}" : "\u{F004D}"
            tip: strings.t("action.back")
            onClicked: root.detailId = 0
          }
          Column {
            anchors { left: backBtn.right; leftMargin: Style.space(8); right: parent.right; verticalCenter: parent.verticalCenter }
            Label { width: parent.width; text: one.m.name; font.pixelSize: Style.font.subtitle; font.bold: true }
            Small { width: parent.width; text: one.m.target }
          }
        }
        Column {
          id: oneBody
          anchors { top: oneHead.bottom; topMargin: Style.space(10); left: parent.left; right: parent.right }
          spacing: Style.space(12)

          Column {
            width: parent.width
            spacing: Style.space(4)
            Row {
              spacing: Style.space(8)
              Dot { status: one.m.status; hollow: root.quiet(one.m); anchors.verticalCenter: parent.verticalCenter }
              Label { text: strings.t("status." + one.m.status); color: one.m.status === "down" ? root.urgent : root.fg; font.bold: true }
              Small {
                anchors.verticalCenter: parent.verticalCenter
                text: one.m.status === "maintenance" && one.m.maintUntil > root.now ? strings.t("until").arg(root.clock(one.m.maintUntil))
                    : one.m.status === "paused" ? "" : root.story(one.m)
              }
            }
            Small {
              width: parent.width
              visible: text !== "" && one.m.status !== "paused"
              text: one.m.msg
              color: one.m.status === "down" ? root.urgent : root.dim
              wrapMode: Text.Wrap
              maximumLineCount: 3
            }
          }

          Flow {
            width: parent.width
            spacing: Style.space(6)
            enabled: root.ready
            Chip { glyph: "\u{F03CC}"; label: one.m.link !== "" ? strings.t("action.open") : strings.t("action.page").arg(root.product); onClicked: root.openMonitor(one.m) }
            Chip {
              visible: Kuma.ignorable(root.monitors, one.m)
              glyph: one.m.muted ? "\u{F009C}" : "\u{F009B}"
              label: strings.t(one.m.muted ? "action.unmute" : "action.mute")
              onClicked: root.toggleMute(one.m)
            }
            Chip {
              readonly property string cmd: one.m.status === "paused" ? "resume" : "pause"
              glyph: cmd === "pause" ? "\u{F03E4}" : "\u{F040A}"
              label: root.armed === cmd + one.m.id ? strings.t("action.confirm") : strings.t("action." + cmd)
              selected: root.armed === cmd + one.m.id
              onClicked: root.twice(cmd, one.m)
            }
            Chip {
              readonly property string cmd: one.m.maintUntil > 0 ? "endMaintenance" : "maintenance"
              visible: !root.vigie && one.m.status !== "paused" && (one.m.status !== "maintenance" || one.m.maintUntil > 0)
              glyph: "\u{F05B7}"
              label: root.armed === cmd + one.m.id ? strings.t("action.confirm") : strings.t("action." + cmd)
              selected: root.armed === cmd + one.m.id
              onClicked: root.twice(cmd, one.m, { minutes: 60 })
            }
          }

          Row {
            width: parent.width
            readonly property real cell: width / 4
            Figure { width: parent.cell; name: strings.t("detail.up24"); value: root.percent(one.m.up24) }
            Figure { width: parent.cell; name: strings.t("detail.up30"); value: root.percent(one.m.up30) }
            Figure { width: parent.cell; name: strings.t("detail.avg"); value: root.ms(one.m.avgPing) }
            Figure {
              readonly property int days: Math.floor((one.m.certEnd - root.now) / 86400)
              width: parent.cell
              visible: one.m.certEnd > 0
              name: strings.t("detail.cert")
              value: strings.tn("days", days).arg(Commons.I18n.formatNumber(days))
              bad: days <= root.helperOptions.certDays
            }
          }

          Column {
            width: parent.width
            spacing: Style.space(6)
            Item {
              width: parent.width
              height: hoursRow.height
              Small {
                anchors.verticalCenter: parent.verticalCenter
                font.bold: true
                text: strings.t("detail.response") + (root.detail && root.detail.peak ? " · " + strings.t("detail.peak").arg(root.ms(root.detail.peak)) : "")
              }
              Row {
                id: hoursRow
                anchors.right: parent.right
                spacing: Style.space(6)
                Chip { label: strings.t("detail.day"); selected: root.detailHours === 24; onClicked: root.detailHours = 24 }
                Chip { label: strings.t("detail.month"); selected: root.detailHours === 720; onClicked: root.detailHours = 720 }
              }
            }
            Item {
              id: chart
              width: parent.width
              height: Style.space(90)
              readonly property var cols: root.detail ? root.detail.chart : []
              readonly property bool blank: !cols.some(function(c) { return c.up !== null })
              Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: 1; color: root.line }
              Repeater {
                model: chart.cols
                delegate: Rectangle {
                  required property var modelData
                  required property int index
                  readonly property real step: chart.width / Math.max(1, chart.cols.length)
                  readonly property bool broken: modelData.up !== null && modelData.up < 1
                  x: index * step
                  anchors.bottom: parent.bottom
                  width: Math.max(1, step - 1)
                  // An outage has no response time, so it fills the column.
                  height: modelData.up === null ? 0 : modelData.ping === null || !root.detail.peak ? (broken ? chart.height : 3)
                          : Math.max(3, chart.height * modelData.ping / root.detail.peak)
                  color: broken ? root.urgent : root.accent
                  opacity: broken ? 0.9 : 0.75
                }
              }
              Small {
                anchors.centerIn: parent
                visible: chart.blank
                text: root.detailBusy ? strings.t("state.loading") : strings.t("detail.noChart")
              }
            }
          }
          Small { text: strings.t("detail.outages"); font.bold: true }
        }
        ListView {
          id: outageList
          anchors { top: oneBody.bottom; topMargin: Style.space(4); left: parent.left; right: parent.right; bottom: parent.bottom }
          clip: true
          boundsBehavior: Flickable.StopAtBounds
          model: root.detail ? root.detail.outages : []
          delegate: Item {
            id: out
            required property var modelData
            width: outageList.width
            height: root.labelH
            Small { id: outAt; width: Style.space(110); anchors.verticalCenter: parent.verticalCenter; text: root.day(out.modelData.at); color: root.fg }
            Small {
              id: outFor
              width: Style.space(150)
              anchors { left: outAt.right; verticalCenter: parent.verticalCenter }
              text: out.modelData.ongoing ? strings.t("detail.ongoing").arg(root.duration(root.now - out.modelData.at)) : root.duration(out.modelData.seconds)
              color: out.modelData.ongoing ? root.urgent : root.fg
            }
            Small { anchors { left: outFor.right; leftMargin: Style.space(8); right: parent.right; verticalCenter: parent.verticalCenter } text: out.modelData.msg }
          }
          Small { visible: !!root.detail && outageList.count === 0; text: strings.t("detail.noOutage") }
        }
      }

      // Short message after an action
      Rectangle {
        anchors { horizontalCenter: parent.horizontalCenter; bottom: parent.bottom; bottomMargin: Style.space(8) }
        width: Math.min(parent.width - Style.space(20), noticeText.implicitWidth + Style.space(24))
        height: noticeText.implicitHeight + Style.space(12)
        radius: height / 2
        color: Commons.Color.popups.background
        border.color: root.noticeBad ? root.urgent : root.accent
        border.width: 1
        opacity: root.notice !== "" ? 1 : 0
        visible: opacity > 0
        Behavior on opacity { NumberAnimation { duration: Style.duration(160); easing.type: Easing.OutCubic } }
        Label {
          id: noticeText
          anchors.centerIn: parent
          width: Math.min(implicitWidth, parent.width - Style.space(24))
          text: root.notice
        }
      }
    }
  }

  // `omarchy-shell arthur-pbty.uptime-kuma open` and friends. Nothing here
  // changes anything on the server: any program of the session can call it.
  ShellIpc {
    target: "arthur-pbty.uptime-kuma"
    function open(): void { root.popupOpen = true }
    function close(): void { root.popupOpen = false }
    function toggle(): void { root.popupOpen = !root.popupOpen }
    function show(name: string): void {
      var hit = Kuma.rows(root.monitors, { query: name, groupBy: "none" })
      root.popupOpen = true
      if (hit.length === 1) root.showDetail(hit[0].m.id)
      else { root.detailId = 0; root.query = Kuma.str(name, 100) }
    }
    function refresh(): void { root.refresh() }
    function status(): string {
      var c = root.counts
      return root.session.state + " up=" + c.up + " down=" + c.down + " ignored=" + c.muted + " maintenance=" + c.maintenance + " paused=" + c.paused + " affected=" + c.dragged
    }
  }
}
