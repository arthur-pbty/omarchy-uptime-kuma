#!/usr/bin/env python3
"""python3 test/test_helper.py: the helper against a small fake Uptime Kuma."""
import base64, hashlib, importlib.machinery, importlib.util, json, os, socket, stat, struct, sys, tempfile, threading, time, unittest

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


class Live(unittest.TestCase):
    def setUp(self):
        KEYS.clear()
        for f in (k.CONFIG_FILE, k.STATE_FILE):
            if os.path.exists(f):
                os.unlink(f)
        self.kuma, self.c = FakeKuma(), Client()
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

    def login(self, **more):
        return self.cmd("login", **dict({"server": self.kuma.url, "user": "u", "password": "pw"}, **more))

    def ready(self):
        self.assertTrue(self.login()["ok"])
        self.assertTrue(wait(lambda: len(self.app.beats) == 3))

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
        self.stop()
        self.app = k.App()
        self.app.options["settle"] = 0.2
        self.app.restore()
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


class Pure(unittest.TestCase):
    def code(self, url):
        try:
            return k.normalize_url(url)
        except k.ApiError as err:
            return err.code

    def test_addresses(self):
        self.assertEqual(self.code("kuma.example.org/dashboard/12"), "https://kuma.example.org")
        self.assertEqual(self.code("https://example.org/kuma/"), "https://example.org/kuma")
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

    def test_broken_state_file(self):
        os.makedirs(os.path.dirname(k.STATE_FILE), exist_ok=True)
        for text in ("[", "[]", '{"server":"s","muted":[1],"maintenance":{"1":5}}', '{"server":"s","muted":{"x":1,"4":"9"}}'):
            open(k.STATE_FILE, "w").write(text)
            app = k.App()
            app.load_state("s")
            self.assertIn(app.muted, ({}, {4: 9}))
        os.unlink(k.STATE_FILE)


if __name__ == "__main__":
    unittest.main(warnings="ignore")
