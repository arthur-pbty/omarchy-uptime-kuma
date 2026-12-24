#!/usr/bin/env python3
"""python3 test/test_helper.py: the helper against a small fake Uptime Kuma and a small fake Vigie."""
import base64, collections, gzip, hashlib, http.server, importlib.machinery, importlib.util, json, os, socket, stat, struct, sys, tempfile, threading, time, unittest, urllib.parse

sys.dont_write_bytecode = True
TMP = tempfile.TemporaryDirectory()
for var in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR"):
    os.environ[var] = TMP.name
HERE = os.path.dirname(os.path.abspath(__file__))
loader = importlib.machinery.SourceFileLoader("kuma", os.path.join(HERE, "..", "bin", "uptime-kuma-daemon"))
k = importlib.util.module_from_spec(importlib.util.spec_from_loader("kuma", loader))
loader.exec_module(k)

KEYS = {}
k.keyring_lookup = lambda s, u: KEYS.get((s, u), "")
k.keyring_store = lambda s, u, t: KEYS.__setitem__((s, u), t)
k.keyring_clear = lambda s, u: KEYS.pop((s, u), None)


def beat(status, ago=0, **more):
    t = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() - ago)) + ".000"
    return dict({"status": status, "time": t, "msg": "boom" if status == 0 else "200 - OK", "ping": 12}, **more)


class FakeKuma:
    def __init__(self):
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.url = "http://127.0.0.1:%d" % self.srv.getsockname()[1]
        self.calls, self.conns = [], []
        self.twofa = False
        self.token_ok = True
        self.lists = {"1": {"id": 1, "name": "Web", "type": "http", "url": "https://example.org/", "active": True,
                            "headers": "SECRET", "basic_auth_pass": "SECRET", "path": ["Home", "Web"]},
                      "2": {"id": 2, "name": "Nas", "type": "ping", "hostname": "nas", "active": True, "path": ["Nas"]},
                      "3": {"id": 3, "name": "Db", "type": "mysql", "active": True, "databaseConnectionString": "SECRET"}}
        self.beats = {1: [beat(1, 60), beat(1)], 2: [beat(1, 60), beat(1)], 3: [beat(1)]}
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            c, _ = self.srv.accept()
            threading.Thread(target=self.client, args=(c,), daemon=True).start()

    @staticmethod
    def frame(text):
        d = text.encode()
        head = struct.pack("!BB", 0x81, len(d)) if len(d) < 126 else struct.pack("!BBH", 0x81, 126, len(d))
        return head + d

    def emit(self, *args):
        for c in self.conns:
            c.sendall(self.frame("42" + json.dumps(args)))

    def client(self, c):
        f = c.makefile("rb")
        if b"/socket.io/" not in f.readline():
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 6\r\n\r\n<html>")
            return c.close()
        key = ""
        while True:
            line = f.readline().strip()
            if not line:
                break
            if line.lower().startswith(b"sec-websocket-key:"):
                key = line.split(b":", 1)[1].strip().decode()
        acc = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        c.sendall(("HTTP/1.1 101 X\r\nUpgrade: websocket\r\nSec-WebSocket-Accept: %s\r\n\r\n" % acc).encode())
        c.sendall(self.frame('0{"sid":"x","pingInterval":25000}'))
        while True:
            h = f.read(2)
            if len(h) < 2:
                return
            assert h[1] & 128, "client frames must be masked"
            n = h[1] & 127
            if n == 126:
                n = struct.unpack("!H", f.read(2))[0]
            mask = f.read(4)
            text = bytes(b ^ mask[i & 3] for i, b in enumerate(f.read(n))).decode()
            if text == "40":
                c.sendall(self.frame('40{"sid":"y"}') + self.frame('42["loginRequired"]'))
                self.conns = [c]
            elif text.startswith("42"):
                i = text.index("[")
                args = json.loads(text[i:])
                self.calls.append(args)
                r = self.answer(*args)
                c.sendall(self.frame("43%s%s" % (text[2:i], json.dumps([r]))))

    def lists_out(self):
        self.emit("monitorList", self.lists)
        for mid, rows in self.beats.items():
            self.emit("heartbeatList", str(mid), rows, True)

    def answer(self, name, *a):
        if name == "login":
            if a[0]["password"] != "pw":
                return {"ok": False, "msg": "authIncorrectCreds"}
            if self.twofa and a[0]["token"] != "123456":
                return {"ok": False, "msg": "authInvalidToken"} if a[0]["token"] else {"tokenRequired": True}
            self.lists_out()
            return {"ok": True, "token": "tok"}
        if name == "loginByToken":
            if not self.token_ok or a[0] != "tok":
                return {"ok": False, "msg": "authInvalidToken"}
            self.lists_out()
            return {"ok": True}
        if name == "addMaintenance":
            return {"ok": True, "maintenanceID": 77}
        if name == "monitorImportantHeartbeatListPaged":
            return {"ok": True, "data": [beat(1, 100), beat(0, 400)]}
        return {"ok": True, "data": []}


def probe(mid, **more):
    return dict({"id": mid, "nom": "P%d" % mid, "genre": "http", "cible": "https://example.org/", "intervalle": 60, "groupe": None,
                 "pause": False, "etat": "en-ligne", "depuis": None, "raison": "", "duree": 12.34, "certificat": None,
                 "controle_le": int(time.time()), "cause": None, "alerte": None, "revenue_le": None, "disponibilite": 1.0,
                 "bande": "b" * 48}, **more)


class FakeVigie:
    """The addresses of Vigie the helper uses, with the request it holds until something changes."""

    def __init__(self, port=0):
        self.asked, self.tokens, self.refuse = [], set(), {}    # refuse: address -> (status, body)
        self.version, self.news, self.holding, self.most = 7000, threading.Condition(), 0, 0
        self.hang_up = False
        self.groups = [{"id": 4, "nom": "Home"}]
        self.probes = {i: probe(i) for i in (1, 2, 3)}
        self.past = {"temps": [], "pannes": [], "disponibilites": {"jour": 1.0, "mois": 0.999, "annee": 1.0}}
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                pass

            def do_GET(self):
                fake.handle(self)

            do_POST = do_GET

        class Server(http.server.ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, *_):
                pass
        self.srv = Server(("127.0.0.1", port), Handler)
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, args=(0.02,), daemon=True).start()

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()

    def set(self, **probes):
        """set(p1={...}, p2={...}): all of it is one change."""
        with self.news:
            for name, more in probes.items():
                self.probes[int(name[1:])].update(more)
            self.version += 1
            self.news.notify_all()

    def reply(self, h, status, body, kind="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        packed = "gzip" in (h.headers.get("Accept-Encoding") or "") and status == 200 and isinstance(body, dict)
        data = gzip.compress(data) if packed else data
        h.send_response(status)
        h.send_header("Content-Type", kind)
        h.send_header("Content-Length", str(len(data)))
        if packed:
            h.send_header("Content-Encoding", "gzip")
        h.end_headers()
        h.wfile.write(data)
        h.close_connection = self.hang_up

    def handle(self, h):
        path, _, query = h.path.partition("?")
        size = int(h.headers.get("Content-Length") or 0)
        body = json.loads(h.rfile.read(size)) if size else None
        token = (h.headers.get("Authorization") or "").removeprefix("Bearer ")
        self.asked.append((h.command, h.path, body, token))
        if path in self.refuse:
            return self.reply(h, *self.refuse[path])
        if not path.startswith("/api/"):
            return self.reply(h, 303, b"")
        if path == "/api/login":
            if body != {"mot_de_passe": "pw"}:
                return self.reply(h, 401, {"erreur": "Ce n’est pas le bon mot de passe."})
            self.tokens.add("token%d" % len(self.asked))
            return self.reply(h, 200, {"jeton": "token%d" % len(self.asked)})
        if token not in self.tokens:
            return self.reply(h, 401, {"erreur": "Il faut la clé."})
        if path == "/api/logout":
            self.tokens.discard(token)
            return self.reply(h, 204, b"")
        if path == "/api/direct":
            known = urllib.parse.parse_qs(query).get("version")
            with self.news:
                if known:
                    self.holding += 1
                    self.most = max(self.most, self.holding)
                    self.news.wait_for(lambda: str(self.version) != known[0] or token not in self.tokens, 5)
                    self.holding -= 1
                if token not in self.tokens:
                    return self.reply(h, 401, {"erreur": "Il faut la clé."})
                state = {"version": self.version, "maintenant": int(time.time()), "groupes": self.groups, "discord": None,
                         "sondes": json.loads(json.dumps(list(self.probes.values())))}
            return self.reply(h, 200, state)
        parts = path.split("/")
        if not parts[3].isdigit() or int(parts[3]) not in self.probes:
            return self.reply(h, 404, {"erreur": "Cette sonde n’existe pas."})
        mid = int(parts[3])
        if parts[4:] in (["pause"], ["reprendre"]):
            self.set(**{"p%d" % mid: {"pause": parts[4] == "pause", "etat": "inconnu", "alerte": None}})
            return self.reply(h, 204, b"")
        return self.reply(h, 200, dict(self.probes[mid], cree_le=0, repris_le=None, **self.past))


class Client:
    def __init__(self):
        self.out, self.lock = [], threading.Lock()

    def send(self, obj):
        json.dumps(obj)
        self.out.append(obj)

    def of(self, kind):
        return [m for m in list(self.out) if m["type"] == kind]


def wait(fn, t=5):
    end = time.time() + t
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.02)
    return False


class Session(unittest.TestCase):
    """A helper with one bar listening to it."""

    def setUp(self):
        KEYS.clear()
        for f in (k.CONFIG_FILE, k.STATE_FILE):
            if os.path.exists(f):
                os.unlink(f)
        self.c = Client()
        k.HUB.clients = [self.c]
        self.app = k.App()
        self.app.options["settle"] = 0.2
        self.n = 0

    def tearDown(self):
        self.stop()

    def stop(self):
        self.app.generation += 1
        link, self.app.link = self.app.link, None
        if link:
            link.close()

    def cmd(self, name, **args):
        self.n += 1
        self.app.handle(dict(args, cmd=name, id=self.n), self.c)
        self.assertTrue(wait(lambda: any(r["id"] == self.n for r in self.c.of("reply"))), name)
        return [r for r in self.c.of("reply") if r["id"] == self.n][0]

    def restart(self):
        """The bar starts again: only what was written down is left."""
        self.stop()
        self.app = k.App()
        self.app.options["settle"] = 0.2
        self.app.restore()

    def alerts(self, kind=None):
        return [a for a in self.c.of("alert") if kind in (None, a["kind"])]

    def cut_while_the_keyring_asks(self):
        real = k.keyring_store
        k.keyring_store = lambda *a: (real(*a), self.app.link.close())
        try:
            self.assertTrue(self.login()["ok"])
        finally:
            k.keyring_store = real
        self.assertTrue(wait(lambda: self.c.of("session")[-1]["state"] == "error"))
        self.assertTrue(wait(lambda: self.c.of("session")[-1]["state"] == "ready", 6))


class WithKuma(Session):
    def setUp(self):
        super().setUp()
        self.kuma = FakeKuma()

    def login(self, **more):
        return self.cmd("login", **dict({"server": self.kuma.url, "user": "u", "password": "pw"}, **more))

    def ready(self):
        self.assertTrue(self.login()["ok"])
        self.assertTrue(wait(lambda: len(self.app.beats) == 3))

    def test_a_link_cut_during_the_sign_in_is_made_again(self):
        self.cut_while_the_keyring_asks()

    def test_wrong_password_then_code(self):
        self.assertEqual(self.login(password="no")["error"], "auth")
        self.kuma.twofa = True
        self.assertEqual(self.login()["error"], "needCode")
        self.assertEqual(self.login(code="1")["error"], "badCode")
        self.assertEqual(KEYS, {})
        self.assertTrue(self.login(code="123456")["ok"])

    def test_nothing_secret_is_written_or_sent(self):
        self.ready()
        time.sleep(0.4)
        self.app.save_state()
        files = open(k.CONFIG_FILE).read() + open(k.STATE_FILE).read()
        for secret in ("SECRET", "pw\"", "tok\""):
            self.assertNotIn(secret, files + json.dumps(self.c.out))
        self.assertEqual(list(KEYS.values()), ["tok"])
        for f in (k.CONFIG_FILE, k.STATE_FILE):
            self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o600)

    def test_outages_together_are_one_alert_and_recovery_has_a_length(self):
        self.ready()
        for i in (1, 2):
            self.kuma.emit("heartbeat", beat(0, 120, monitorID=i))
        self.assertTrue(wait(lambda: self.c.of("alert")))
        time.sleep(0.4)
        self.assertEqual([(a["kind"], a["count"]) for a in self.c.of("alert")], [("down", 2)])
        self.kuma.emit("heartbeat", beat(1, monitorID=1))
        self.assertTrue(wait(lambda: len(self.c.of("alert")) == 2))
        up = self.c.of("alert")[1]
        self.assertEqual(up["kind"], "up")
        self.assertAlmostEqual(up["items"][0]["seconds"], 120, delta=3)

    def test_short_glitch_stays_silent(self):
        self.ready()
        self.kuma.emit("heartbeat", beat(0, monitorID=1))
        self.kuma.emit("heartbeat", beat(1, monitorID=1))
        time.sleep(0.5)
        self.assertEqual(self.c.of("alert"), [])

    def test_ignored_until_it_recovers_even_after_a_restart(self):
        self.ready()
        self.assertEqual(self.cmd("mute", monitor=1)["error"], "notDown")
        self.kuma.emit("heartbeat", beat(0, monitorID=1))
        wait(lambda: self.app.status(1) == 0)
        self.assertTrue(self.cmd("mute", monitor=1)["ok"])
        self.kuma.beats[1] = [beat(0, 60), beat(0)]
        self.restart()
        self.assertTrue(wait(lambda: len(self.app.beats) == 3))
        self.assertIn(1, self.app.muted)
        time.sleep(0.4)
        self.assertEqual([a for a in self.c.of("alert") if a["kind"] == "down"], [])
        self.kuma.emit("heartbeat", beat(1, monitorID=1))
        self.assertTrue(wait(lambda: 1 not in self.app.muted))
        self.kuma.emit("heartbeat", beat(0, monitorID=1))
        self.assertTrue(wait(lambda: [a for a in self.c.of("alert") if a["kind"] == "down"]))

    def test_reconnects_and_refused_token_signs_out(self):
        self.ready()
        self.app.backoff = 0.05
        self.kuma.conns[0].shutdown(2)
        self.assertTrue(wait(lambda: self.c.of("session")[-1]["state"] == "error"))
        self.assertTrue(wait(lambda: self.c.of("session")[-1]["state"] == "ready"))
        self.kuma.token_ok = False
        self.app.backoff = 0.05
        self.kuma.conns[0].shutdown(2)
        self.assertTrue(wait(lambda: self.c.of("session")[-1]["error"] == "expired"))

    def test_only_our_maintenance_is_deleted(self):
        self.ready()
        self.assertTrue(self.cmd("maintenance", monitor=2)["ok"])
        sent = [c for c in self.kuma.calls if c[0] == "addMaintenance"][0][1]
        a, b = (time.mktime(time.strptime(x, "%Y-%m-%d %H:%M:%S")) for x in sent["dateRange"])
        self.assertAlmostEqual(b - a, 3600, delta=10)
        self.assertEqual(self.app.status(2), k.MAINTENANCE)
        self.kuma.emit("maintenanceList", {"77": {"id": 77, "description": "something else"}})
        wait(lambda: self.app.maintenances)
        self.assertTrue(self.cmd("endMaintenance", monitor=2)["ok"])
        self.assertNotIn("deleteMaintenance", [c[0] for c in self.kuma.calls])
        self.cmd("maintenance", monitor=2)
        self.kuma.emit("maintenanceList", {"77": {"id": 77, "description": k.MAINTENANCE_MARK}})
        wait(lambda: self.app.maintenances[77]["description"] == k.MAINTENANCE_MARK)
        self.cmd("endMaintenance", monitor=2)
        self.assertIn(["deleteMaintenance", 77], self.kuma.calls)

    def test_plain_http_is_judged_on_the_address_reached(self):
        real = k.local_ip
        k.local_ip = lambda text: real(text) and text != "127.0.0.1"   # "localhost" now leads outside
        try:
            url = self.kuma.url.replace("127.0.0.1", "localhost")
            self.assertEqual(self.login(server=url)["error"], "plainHttp")
            self.assertEqual((self.kuma.calls, self.kuma.conns), ([], []))
        finally:
            k.local_ip = real

    def test_a_trickle_does_not_keep_the_connection_alive(self):
        self.ready()
        old, k.MESSAGE_TIME = k.MESSAGE_TIME, 0.5
        try:
            conn = self.kuma.conns[0]
            conn.sendall(struct.pack("!BBH", 0x81, 126, 60000))
            end = time.time() + 3
            while time.time() < end and self.c.of("session")[-1]["state"] == "ready":
                try:
                    conn.sendall(b" ")
                except OSError:
                    break
                time.sleep(0.05)
            self.assertTrue(wait(lambda: "error" in [x["state"] for x in self.c.of("session")]))
            self.assertLess(time.time(), end)
        finally:
            k.MESSAGE_TIME = old

    def test_websocket_pings_alone_are_not_a_sign_of_life(self):
        old, k.SILENCE = k.SILENCE, 0.6
        try:
            self.ready()
            conn = self.kuma.conns[0]
            for _ in range(30):
                try:
                    conn.sendall(b"\x89\x00")
                except OSError:
                    break
                time.sleep(0.05)
            self.assertIn("error", [x["state"] for x in self.c.of("session")])
        finally:
            k.SILENCE = old

    def test_missed_checks_are_not_shown_as_healthy(self):
        self.ready()
        self.assertEqual(self.app.status(1), k.UP)
        self.app.heard[1] -= 3 * 60 + 121
        self.assertEqual(self.app.status(1), k.PENDING)
        self.app.flag_stale()
        self.assertTrue(wait(lambda: any(m["id"] == 1 and m["status"] == "pending" for x in self.c.of("monitors") + self.c.of("snapshot") for m in x["monitors"])))
        self.kuma.emit("heartbeat", beat(1, monitorID=1))
        self.assertTrue(wait(lambda: self.app.status(1) == k.UP))

    def test_certificates_warn_once_per_step(self):
        self.ready()
        def cert(days):
            self.kuma.emit("certInfo", 1, json.dumps({"valid": True, "certInfo": {"daysRemaining": days}}))
            time.sleep(0.15)
            self.app.check_certs()
            return len(self.c.of("alert"))
        self.assertEqual([cert(60), cert(13.5), cert(12.5), cert(6.5), cert(80), cert(5.5)], [0, 1, 1, 2, 2, 3])

    def test_bad_commands_and_hostile_events(self):
        self.ready()
        self.assertEqual(self.cmd("nope")["error"], "unknownCommand")
        self.assertEqual(self.cmd("__init__")["error"], "unknownCommand")
        self.assertEqual(self.cmd("pause", monitor="1; rm")["error"], "noMonitor")
        self.assertEqual(self.cmd("pause", monitor=999)["error"], "noMonitor")
        for e in (["monitorList", 5], ["heartbeat", None], ["heartbeat", {"monitorID": "x", "status": 9}], ["heartbeatList"],
                  ["certInfo", 1, "{"], ["uptime", 1, 24, "x"], ["maintenanceList", []], ["close"], [5], []):
            self.kuma.emit(*e)
        self.assertTrue(self.cmd("detail", monitor=1)["ok"])
        self.assertEqual(self.app.session["state"], "ready")


class WithVigie(Session):
    def setUp(self):
        super().setUp()
        self.pause, k.PAUSE = k.PAUSE, 0.05
        self.vigie = FakeVigie()

    def tearDown(self):
        super().tearDown()
        k.PAUSE = self.pause
        self.vigie.stop()

    def login(self, **more):
        return self.cmd("login", **dict({"server": self.vigie.url, "user": "", "password": "pw"}, **more))

    def ready(self):
        self.assertTrue(self.login()["ok"])

    def seen(self, mid):
        """The monitor as the bar last received it."""
        rows = [m for x in list(self.c.out) if x["type"] in ("snapshot", "monitors") for m in x["monitors"] if m["id"] == mid]
        return rows[-1] if rows else collections.defaultdict(str)

    def tried(self, address):
        return [a for a in self.vigie.asked if a[1].partition("?")[0] == address]

    def test_a_link_cut_during_the_sign_in_is_made_again(self):
        self.cut_while_the_keyring_asks()

    def test_recognised_by_itself_and_only_given_the_password(self):
        self.assertTrue(self.login(server=self.vigie.url + "/sondes/2", user="someone")["ok"])
        last = self.c.of("session")[-1]
        self.assertEqual((last["state"], last["kind"], last["server"], last["user"]), ("ready", "vigie", self.vigie.url, ""))
        token, = self.vigie.tokens
        self.assertEqual(self.vigie.asked[:3], [("GET", "/api/sondes", None, ""), ("POST", "/api/login", {"mot_de_passe": "pw"}, ""),
                                                ("GET", "/api/direct", None, token)])
        self.assertEqual(KEYS, {(self.vigie.url, "vigie"): token})
        time.sleep(0.4)
        self.app.save_state()
        files = open(k.CONFIG_FILE).read() + open(k.STATE_FILE).read()
        for secret in ('pw"', token):
            self.assertNotIn(secret, files + json.dumps(self.c.out))
        self.assertEqual(json.loads(open(k.CONFIG_FILE).read()), {"kind": "vigie", "server": self.vigie.url, "user": ""})

    def test_what_was_kept_for_an_uptime_kuma_at_this_address_is_forgotten(self):
        k.write_private(k.STATE_FILE, json.dumps({"server": self.vigie.url, "muted": {"1": 5}, "announced": {"2": 5}, "certs": {"3": 1},
                                                  "maintenance": {"1": [4, 99999999999]}}))
        self.ready()
        self.assertEqual((self.app.muted, self.app.announced, self.app.certs, self.app.ours), ({}, {}, {}, {}))
        self.vigie.set(p1={"etat": "en-panne", "depuis": 50})
        self.assertTrue(wait(lambda: self.app.status(1) == k.DOWN))
        self.assertTrue(self.cmd("mute", monitor=1)["ok"])
        self.restart()
        self.assertEqual(self.app.muted, {1: 50})

    def test_moving_from_another_server_leaves_no_token_behind(self):
        KEYS[("https://kuma.example.org", "me")] = "old"
        k.write_private(k.CONFIG_FILE, json.dumps({"server": "https://kuma.example.org", "user": "me"}))   # as 1.0 wrote it
        self.assertEqual(self.login(password="no")["error"], "badPassword")
        self.assertEqual(list(KEYS.values()), ["old"])
        self.ready()
        self.assertEqual(list(KEYS), [(self.vigie.url, "vigie")])
        self.ready()
        self.assertEqual(list(KEYS), [(self.vigie.url, "vigie")])

    def test_a_server_has_no_name_until_it_says_who_it_is(self):
        told = lambda: (self.c.of("session")[-1]["error"], self.c.of("session")[-1]["kind"])
        self.app.restore()
        self.assertEqual(told(), ("", ""))
        quiet = type("Quiet", (http.server.BaseHTTPRequestHandler,), {"log_message": lambda *a: None})
        other = http.server.ThreadingHTTPServer(("127.0.0.1", 0), quiet)
        threading.Thread(target=other.serve_forever, daemon=True).start()
        url = "http://127.0.0.1:%d" % other.server_port
        self.login(server=url)
        self.assertEqual(told(), ("notKuma", ""))
        other.shutdown()
        other.server_close()
        self.login(server=url)
        self.assertEqual(told(), ("unreachable", ""))
        self.login(password="no")
        self.assertEqual(told(), ("badPassword", "vigie"))

    def test_every_refusal_says_what_to_do(self):
        self.assertEqual(self.login(password="no")["error"], "badPassword")
        self.assertEqual(self.login(password="")["error"], "missing")
        for status, body, code in ((429, {"erreur": "Trop d’essais."}, "tooMany"), (503, {"erreur": "Aucun mot de passe."}, "noPassword"),
                                   (404, b"", "tooOld"), (502, b"<html>", "unreachable"), (200, b"<html>", "refused")):
            self.vigie.refuse["/api/login"] = (status, body)
            self.assertEqual(self.login()["error"], code)
        self.assertEqual((KEYS, os.path.exists(k.CONFIG_FILE)), ({}, False))
        # A wrong password must never be sent again by itself: the server counts the tries.
        tries = len(self.tried("/api/login"))
        time.sleep(0.5)
        self.assertEqual((tries, len(self.tried("/api/login"))), (6, 6))

    def test_what_the_bar_shows_of_a_monitor(self):
        now = int(time.time())
        self.vigie.probes = {
            1: probe(1, groupe=4, certificat={"nom": "example.org", "debut": 5, "expire": now + 9 * 86400}, raison="old failure",
                     revenue_le=now - 500, disponibilite=0.99, bande="." * 40 + "bbrbbpbb"),
            2: probe(2, genre="port", cible="nas:22", etat="en-panne", depuis=now - 90, raison="connexion refusée", duree=3),
            3: probe(3, genre="mot-cle", etat="en-panne", cause=2), 4: probe(4, genre="signal", cible="", etat="verification"),
            5: probe(5, genre="dns", cible="example.org", pause=True, etat="inconnu")}
        self.ready()
        self.assertTrue(wait(lambda: self.seen(5)))
        self.assertEqual([self.seen(i)["status"] for i in range(1, 6)], ["up", "down", "down", "pending", "paused"])
        self.assertEqual([self.seen(i)["kind"] for i in range(1, 6)], ["http", "port", "keyword", "push", "dns"])
        self.assertEqual([self.seen(i)["cause"] for i in range(1, 6)], [0, 0, 2, 0, 0])
        a, b = self.seen(1), self.seen(2)
        self.assertEqual((a["group"], a["link"], a["target"], a["ping"], a["msg"], a["since"], a["up24"], a["certEnd"]),
                         ("Home", "https://example.org/", "example.org", 12.3, "", now - 500, 0.99, now + 9 * 86400))
        self.assertEqual((b["target"], b["link"], b["msg"], b["since"], b["ping"]), ("nas:22", "", "connexion refusée", now - 90, None))
        # One mark per hour, the worst of its two halves.
        self.assertEqual([m[0] for m in a["beats"]], [None] * 20 + [1, 2, 0, 1])

    def test_news_arrive_at_once_on_a_single_held_request(self):
        self.ready()
        self.assertTrue(wait(lambda: self.vigie.holding == 1))
        self.vigie.set(p2={"etat": "en-panne", "raison": "boom"})
        self.assertTrue(wait(lambda: self.seen(2)["status"] == "down", 1))
        del self.vigie.probes[3]
        self.vigie.set(p2={"etat": "en-ligne"})
        self.assertTrue(wait(lambda: self.c.of("snapshot")[-1]["monitors"] and len(self.c.of("snapshot")[-1]["monitors"]) == 2, 1))
        self.assertEqual(self.vigie.most, 1)
        self.assertLess(len(self.tried("/api/direct")), 6)
        self.assertTrue(self.cmd("refresh")["ok"])
        self.assertEqual(self.app.session["state"], "ready")

    def test_an_outage_is_told_once_when_vigie_tells_it(self):
        self.ready()
        began = int(time.time()) - 400
        broken = {"etat": "en-panne", "depuis": began, "raison": "aucune réponse"}
        self.vigie.set(p1=broken, p2=dict(broken, cause=1), p3=dict(broken, cause=1))
        self.assertTrue(wait(lambda: self.seen(3)["status"] == "down"))
        time.sleep(0.4)
        self.assertEqual(self.alerts(), [], "Vigie may still find what caused it")
        self.vigie.set(p1={"alerte": 9}, p2={"alerte": 9}, p3={"alerte": 9})
        self.assertTrue(wait(self.alerts))
        self.assertEqual(self.alerts(), [{"type": "alert", "kind": "down", "count": 1, "touched": 2,
                                          "items": [{"name": "P1", "msg": "aucune réponse"}]}])
        self.restart()
        # The cause is back, and those it dragged down need a moment more.
        self.vigie.set(p1={"etat": "en-ligne", "revenue_le": began + 300}, p2={"cause": None}, p3={"cause": None})
        self.assertTrue(wait(lambda: self.seen(1)["status"] == "up"))
        time.sleep(0.3)
        self.assertEqual(len(self.alerts()), 1)
        well = {"etat": "en-ligne", "alerte": None}
        self.vigie.set(p1=well, p2=well, p3=well)
        self.assertTrue(wait(lambda: len(self.alerts()) == 2))
        self.assertEqual(self.alerts()[1], {"type": "alert", "kind": "up", "count": 1, "items": [{"name": "P1", "seconds": 300}]})
        self.restart()
        time.sleep(0.4)
        self.assertEqual(len(self.alerts()), 2)

    def test_what_is_still_down_once_its_cause_is_back_is_told(self):
        broken = {"etat": "en-panne", "depuis": 50, "alerte": 9}
        self.vigie.set(p1=broken, p2=dict(broken, cause=1))
        self.ready()
        self.assertTrue(wait(self.alerts))
        self.vigie.set(p1={"etat": "en-ligne", "alerte": None, "revenue_le": 80}, p2={"cause": None})
        self.assertTrue(wait(lambda: len(self.alerts()) == 3))
        self.assertEqual([(a["kind"], a["items"][0]["name"]) for a in self.alerts()], [("down", "P1"), ("up", "P1"), ("down", "P2")])

    def test_an_ignored_outage_stays_silent_until_it_is_over(self):
        self.ready()
        self.vigie.set(p1={"etat": "en-panne", "depuis": 50}, p2={"etat": "en-panne", "depuis": 50, "cause": 1})
        self.assertTrue(wait(lambda: self.app.status(1) == k.DOWN))
        self.assertTrue(self.cmd("mute", monitor=1)["ok"])
        self.vigie.set(p1={"alerte": 9}, p2={"alerte": 9})
        self.restart()
        self.assertTrue(wait(lambda: self.seen(1).get("muted")))
        time.sleep(0.3)
        self.assertEqual(self.alerts(), [])
        self.vigie.set(p1={"etat": "en-ligne", "alerte": None, "revenue_le": 90}, p2={"etat": "en-ligne", "alerte": None, "cause": None})
        self.assertTrue(wait(self.alerts))
        self.assertEqual((self.alerts()[0]["kind"], self.app.muted), ("up", {}))

    def test_a_pause_is_not_a_recovery(self):
        self.vigie.set(p1={"etat": "en-panne", "depuis": 50, "alerte": 9})
        self.ready()
        self.assertTrue(wait(self.alerts))
        self.assertTrue(self.cmd("pause", monitor=1)["ok"])
        self.assertEqual(self.app.status(1), "paused")
        self.assertTrue(wait(lambda: self.seen(1)["status"] == "paused"))
        self.assertTrue(self.cmd("resume", monitor=1)["ok"])
        self.assertEqual(self.app.status(1), k.PENDING)
        self.vigie.set(p1={"etat": "en-ligne"})
        self.assertTrue(wait(lambda: self.seen(1)["status"] == "up"))
        self.assertEqual([a[:2] for a in self.vigie.asked if a[1].endswith(("pause", "reprendre"))],
                         [("POST", "/api/sondes/1/pause"), ("POST", "/api/sondes/1/reprendre")])
        self.assertEqual([a["kind"] for a in self.alerts()], ["down"])
        self.assertEqual(self.cmd("maintenance", monitor=1)["error"], "refused")

    def test_a_pause_made_on_the_page_of_vigie_is_not_a_recovery_either(self):
        self.vigie.set(p1={"etat": "en-panne", "depuis": 50, "alerte": 9})
        self.ready()
        self.assertTrue(wait(self.alerts))
        self.vigie.set(p1={"pause": True, "alerte": None})
        self.assertTrue(wait(lambda: not self.app.announced))
        self.vigie.set(p1={"pause": False, "etat": "en-ligne"})
        self.assertTrue(wait(lambda: self.seen(1)["status"] == "up"))
        self.assertEqual([a["kind"] for a in self.alerts()], ["down"])

    def test_notifications_off_are_not_kept_for_later(self):
        self.cmd("configure", notify=False)
        self.vigie.set(p1={"etat": "en-panne", "depuis": 50, "alerte": 9})
        self.ready()
        self.assertTrue(wait(lambda: 1 in self.app.announced))
        self.cmd("configure", notify=True)
        self.vigie.set(p2={"duree": 5})
        time.sleep(0.4)
        self.assertEqual(self.alerts(), [])

    def test_details(self):
        now = int(time.time())
        slot = now // 600 * 600
        self.vigie.past.update(temps=[{"instant": slot - 1200, "moyenne": 20.0, "mini": 1, "maxi": 90}, {"instant": slot, "moyenne": 40.0, "mini": 1, "maxi": 90}],
                               pannes=[{"debut": now - 100, "fin": None, "raison": "boom"}, {"debut": now - 9000, "fin": now - 8000, "raison": "x" * 999}] * 9)
        self.ready()
        data = self.cmd("detail", monitor=1, hours=24)["data"]
        self.assertEqual((data["monitor"], data["hours"], len(data["chart"]), len(data["outages"])), (1, 24, 72, 12))
        self.assertEqual(data["outages"][0], {"at": now - 100, "seconds": 100, "ongoing": True, "msg": "boom"})
        self.assertEqual((data["outages"][1]["seconds"], data["outages"][1]["ongoing"], len(data["outages"][1]["msg"])), (1000, False, 300))
        self.assertTrue(wait(lambda: self.seen(1)["avgPing"] == 30.0))
        self.assertEqual(self.seen(1)["up30"], 0.999)
        self.assertEqual(len(self.cmd("detail", monitor=1, hours=720)["data"]["chart"]), 90)
        self.assertEqual([a[1] for a in self.vigie.asked if a[1].startswith("/api/sondes/1")],
                         ["/api/sondes/1?periode=jour", "/api/sondes/1?periode=mois"])
        del self.vigie.probes[3]
        self.assertEqual(self.cmd("detail", monitor=3)["error"], "noMonitor")

    def test_a_session_closed_there_signs_out_here(self):
        self.ready()
        self.assertTrue(wait(lambda: self.vigie.holding == 1))
        self.vigie.tokens.clear()
        self.vigie.set()
        self.assertTrue(wait(lambda: self.c.of("session")[-1]["error"] == "expired"))
        self.assertEqual(self.c.of("session")[-1]["state"], "loggedOut")
        asked = len(self.vigie.asked)
        time.sleep(0.4)
        self.assertEqual(len(self.vigie.asked), asked, "nothing is tried again without the user")

    def test_a_session_that_cannot_be_kept_is_closed(self):
        def refuse(*_):
            raise k.ApiError("noKeyring")
        real, k.keyring_store = k.keyring_store, refuse
        try:
            self.assertEqual(self.login()["error"], "noKeyring")
        finally:
            k.keyring_store = real
        self.assertEqual((self.vigie.asked[-1][:2], list(self.vigie.tokens)), (("POST", "/api/logout"), []))

    def test_signing_out_closes_the_session_there_too(self):
        self.ready()
        self.assertTrue(self.cmd("logout")["ok"])
        self.assertTrue(wait(lambda: not self.vigie.tokens))
        self.assertEqual((KEYS, os.path.exists(k.CONFIG_FILE), self.c.of("session")[-1]["state"]), ({}, False, "loggedOut"))

    def test_comes_back_after_a_cut(self):
        self.ready()
        self.app.backoff = 0.05
        port, tokens = self.vigie.srv.server_address[1], self.vigie.tokens
        self.vigie.refuse["/api/direct"] = (502, b"<html>")
        self.vigie.set()
        self.assertTrue(wait(lambda: self.c.of("session")[-1]["state"] == "error"))
        self.assertEqual(self.c.of("session")[-1]["error"], "unreachable")
        self.vigie.stop()
        self.vigie = FakeVigie(port)
        self.vigie.tokens = tokens
        self.assertTrue(wait(lambda: self.c.of("session")[-1]["state"] == "ready"))
        self.assertEqual(self.tried("/api/login"), [])

    def test_a_connection_that_died_in_silence_is_not_an_outage(self):
        self.vigie.hang_up = True
        self.ready()
        self.vigie.set(p2={"etat": "en-panne"})
        self.assertTrue(wait(lambda: self.seen(2)["status"] == "down"))
        self.vigie.set(p2={"etat": "en-ligne"})
        self.assertTrue(wait(lambda: self.seen(2)["status"] == "up"))
        self.assertEqual([x["state"] for x in self.c.of("session")], ["connecting", "ready"])

    def test_a_vigie_that_checks_nothing_any_more_is_not_healthy(self):
        self.ready()
        self.vigie.refuse["/api/direct"] = (503, {"erreur": "La surveillance est arrêtée."})
        self.vigie.set()
        self.assertTrue(wait(lambda: self.c.of("session")[-1]["error"] == "stopped"))

    def test_plain_http_is_judged_on_the_address_reached(self):
        real = k.local_ip
        k.local_ip = lambda text: real(text) and text != "127.0.0.1"   # "localhost" now leads outside
        try:
            self.assertEqual(self.login(server=self.vigie.url.replace("127.0.0.1", "localhost"))["error"], "plainHttp")
            self.assertEqual(self.vigie.asked, [])
        finally:
            k.local_ip = real

    def test_a_request_has_a_deadline_even_when_bytes_trickle(self):
        srv = socket.create_server(("127.0.0.1", 0))

        def trickle():
            conn, _ = srv.accept()
            conn.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 90000\r\n\r\n")
            try:
                while True:
                    conn.sendall(b" ")
                    time.sleep(0.05)
            except OSError:
                pass
        threading.Thread(target=trickle, daemon=True).start()
        try:
            web = k.Web("http://127.0.0.1:%d" % srv.getsockname()[1], limit=0.6)
            start = time.time()
            with self.assertRaises(k.ApiError) as caught:
                web.ask("GET", "/api/direct")
            self.assertEqual(caught.exception.code, "timeout")
            self.assertLess(time.time() - start, 2)
        finally:
            srv.close()

    def test_hostile_answers(self):
        self.ready()
        huge = json.dumps({"temps": "x" * k.MAX_ANSWER}).encode()
        for encoding, body in (("gzip", gzip.compress(huge)), ("identity", huge)):
            def answer(h, *_, encoding=encoding, body=body):
                h.send_response(200)
                h.send_header("Content-Encoding", encoding)
                h.send_header("Content-Length", str(len(body)))
                h.end_headers()
                h.wfile.write(body)
            self.vigie.reply = answer
            self.assertEqual(self.cmd("detail", monitor=1).get("error"), "refused", encoding)
        del self.vigie.reply
        for past in ({"temps": 5, "pannes": "x", "disponibilites": []}, {"temps": [5, {"instant": "x"}], "pannes": [None, {"debut": []}]}):
            self.vigie.past = past
            self.assertTrue(self.cmd("detail", monitor=1)["ok"], past)
        for bad in ({"id": True}, {"id": -1}, {"id": 1e99}, {"nom": ["x"], "genre": 5, "etat": None, "bande": 7, "cause": "x", "alerte": {}, "groupe": []}):
            self.vigie.probes[1] = probe(1, **bad)
            self.vigie.set()
            time.sleep(0.15)
        self.vigie.probes[1] = probe(1, etat="en-panne", alerte=3, depuis="x", raison={})
        self.vigie.groups = [None, {"id": []}, 4]
        self.vigie.set()
        self.assertTrue(wait(lambda: self.alerts()))
        self.assertEqual(self.app.session["state"], "ready")
        self.vigie.refuse["/api/direct"] = (200, {"version": "x", "sondes": 4})
        self.vigie.set()
        self.assertTrue(wait(lambda: self.c.of("session")[-1]["state"] == "error"))


class Pure(unittest.TestCase):
    def code(self, url):
        try:
            return k.normalize_url(url)
        except k.ApiError as err:
            return err.code

    def test_addresses(self):
        self.assertEqual(self.code("kuma.example.org/dashboard/12"), "https://kuma.example.org")
        self.assertEqual(self.code("https://example.org/kuma/"), "https://example.org/kuma")
        for page in ("", "/", "/sondes/12", "/reglages", "/login", "/statut"):
            self.assertEqual(self.code("vigie.example.org" + page), "https://vigie.example.org")
        for ok in ("http://192.168.1.4:3001", "http://nas:3001", "http://kuma.lan", "http://[::1]:3001"):
            self.assertEqual(self.code(ok), ok)
        for bad in ("http://example.org", "http://8.8.8.8", "http://lan.example.org"):
            self.assertEqual(self.code(bad), "plainHttp")
        for bad in ("", "ftp://x", "https://u:p@x.org", "https://x.org/?a=1", "https://x.org\r\nX: y", "https://a b", "https://x:99999"):
            self.assertEqual(self.code(bad), "badUrl", bad)

    def test_local_addresses(self):
        for ip in ("192.168.1.4", "10.0.0.1", "127.0.0.1", "::1", "fd00::1", "fe80::1%eth0", "::ffff:192.168.1.4"):
            self.assertTrue(k.local_ip(ip), ip)
        for ip in ("8.8.8.8", "2606:4700::1111", "::ffff:8.8.8.8"):
            self.assertFalse(k.local_ip(ip), ip)

    def test_links(self):
        self.assertEqual(k.web_link("https://u:p@example.org"), "")
        self.assertEqual(k.web_link("javascript:1"), "")
        self.assertEqual(k.web_link("https://example.org/x"), "https://example.org/x")

    def test_outages(self):
        rows = [beat(1, 100), beat(0, 400), beat(1, 1000), beat(0, 1010)]
        self.assertEqual([round(o["seconds"], -1) for o in k.outages(rows, int(time.time()))], [300, 10])
        self.assertTrue(k.outages([beat(0, 50), beat(1, 90)], int(time.time()))[0]["ongoing"])
        self.assertEqual(len(k.outages([beat(1), beat(0, 50), beat(0, 90)], int(time.time()))), 1)

    def test_chart(self):
        now = 1000000
        c = k.shrink_chart([{"timestamp": now - 10, "up": 3, "down": 1, "avgPing": 20}, {"timestamp": 5}, 4], 24, now)
        self.assertEqual((len(c), c[-1]), (96, {"up": 0.75, "ping": 20.0}))

    def test_chart_of_vigie(self):
        now = 1200 * 1000 + 600                      # half of the last column has passed
        day = lambda points, pannes, every=60, since=0: k.vigie_chart(points, pannes, 24, now, every, since)
        c = day([{"instant": now - 600, "moyenne": 10}, {"instant": now - 1200, "moyenne": 20}, {"instant": now - 1800, "moyenne": 40}],
                [{"debut": now - 4600, "fin": now - 3600}, {"debut": now - 60, "fin": None}])
        self.assertEqual((len(c), c[-1], c[-2]), (72, {"up": 0.9, "ping": 10.0}, {"up": 1, "ping": 30.0}))
        self.assertEqual([x["up"] for x in c[-6:-2]], [None, 0.6667, 0.5, None], "nothing was measured around that outage")
        # Checks rarer than the columns: silence says nothing, as long as the monitor existed.
        self.assertEqual([x["up"] for x in day([], [], 86400, now - 1500)][-4:], [None, None, 1, 1])
        self.assertEqual(len(k.vigie_chart([], [], 720, now, 60, 0)), 90)
        # Vigie writes its checks down every five minutes: a column that has just begun is not a hole.
        now = 1200 * 1000 + 100
        c = day([{"instant": now - 100, "moyenne": 10}, {"instant": now - 700, "moyenne": 20}], [{"debut": now - 130, "fin": None}])
        self.assertEqual((len(c), c[-1], c[-2]["up"]), (72, {"up": 0.9, "ping": 15.0}, None))

    def test_broken_state_file(self):
        os.makedirs(os.path.dirname(k.STATE_FILE), exist_ok=True)
        for text in ("[", "[]", '{"server":"s","muted":[1],"maintenance":{"1":5}}', '{"server":"s","muted":{"x":1,"4":"9"}}'):
            open(k.STATE_FILE, "w").write(text)
            app = k.App()
            app.account = k.Account("s")
            app.load_state()
            self.assertIn(app.muted, ({}, {4: 9}))
        os.unlink(k.STATE_FILE)


if __name__ == "__main__":
    unittest.main(warnings="ignore")
