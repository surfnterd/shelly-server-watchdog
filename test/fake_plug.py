#!/usr/bin/env python3
"""A pretend Shelly Gen2 plug: password check, scripts, relay, heartbeat page.

  fake_plug.py PORT PASSWORD [no-wifi] [gen1] [no-password] [no-poll] [no-heartbeat]

Lets the installer and plug-ctl.py be tested without a plug. A started script does
one poll of its POLL_URL, like the real one. GET /state shows what the plug holds.
"""
import hashlib
import json
import re
import sys
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REALM, NONCE = "shellyplus-fake", "abc123"
S = {"scripts": {}, "initial_state": "off", "wifi": "got ip", "gen": 2, "beats": 0, "log": []}


def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def poll(code):
    if "no-poll" in sys.argv:
        return
    url = re.search(r'POLL_URL: "([^"]+)"', code).group(1)
    try:
        urllib.request.urlopen(url, timeout=5).read()
    except OSError:
        pass


def rpc(method, p):
    sc = S["scripts"]
    S["log"].append(method)
    if method == "Shelly.GetDeviceInfo":
        return {"gen": S["gen"], "auth_en": "no-password" not in sys.argv}
    if method == "Wifi.GetStatus":
        return {"status": S["wifi"]}
    if method == "Switch.SetConfig":
        S["initial_state"] = p["config"]["initial_state"]
        return {}
    if method == "Switch.GetConfig":
        return {"initial_state": S["initial_state"]}
    if method == "Switch.GetStatus":
        return {"output": True, "apower": 12.3}
    if method == "Script.List":
        return {"scripts": [{"id": i, "name": s["name"]} for i, s in sc.items()]}
    if method == "Script.Create":
        i = max(sc, default=0) + 1
        sc[i] = {"name": p["name"], "code": "", "enable": False, "running": False}
        return {"id": i}
    s = sc[p["id"]]
    if method == "Script.PutCode":
        assert len(p["code"]) <= 1024 and p["code"].isascii()
        s["code"] = (s["code"] if p["append"] else "") + p["code"]
        return {}
    if method == "Script.SetConfig":
        s.update(p["config"])
        return {}
    if method == "Script.Start":
        s["running"] = True
        threading.Thread(target=poll, args=(s["code"],), daemon=True).start()
        return {}
    if method == "Script.Stop":
        s["running"] = False
        return {}
    if method == "Script.GetStatus":
        return {"running": s["running"]}
    if method == "Script.Delete":
        del sc[p["id"]]
        return {}
    raise KeyError(method)


class H(BaseHTTPRequestHandler):
    def reply(self, code, obj, headers=()):
        body = json.dumps(obj).encode() if obj is not None else b""
        self.send_response(code)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def challenge(self):
        self.reply(401, None, [("WWW-Authenticate",
                                'Digest qop="auth", realm="%s", nonce="%s", algorithm=SHA-256'
                                % (REALM, NONCE))])

    def good(self, a, ha2):
        ha1 = sha("admin:%s:%s" % (REALM, PASSWORD))
        want = sha("%s:%s:%s:%s:auth:%s" % (ha1, NONCE, a["nc"], a["cnonce"], ha2))
        return a["response"] == want

    def do_POST(self):
        q = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        auth = q.get("auth")
        if q["method"] != "Shelly.GetDeviceInfo" and not (
                auth and self.good(auth, sha("dummy_method:dummy_uri"))):
            return self.challenge()
        self.reply(200, {"id": 1, "result": rpc(q["method"], q["params"])})

    def do_GET(self):
        if self.path == "/state":
            return self.reply(200, S)
        m = re.fullmatch(r"/script/(\d+)/hb", self.path)
        a = {k: v.strip('"') for k, v in
             re.findall(r'(\w+)=("[^"]*"|[^,\s]+)', self.headers.get("Authorization", ""))}
        if not a or not self.good(a, sha("GET:" + self.path)):
            return self.challenge()
        s = m and S["scripts"].get(int(m.group(1)))
        if not s or not s["running"] or "no-heartbeat" in sys.argv:
            return self.reply(404, {})
        S["beats"] += 1
        self.reply(200, {})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    PASSWORD = sys.argv[2]
    if "no-wifi" in sys.argv:
        S["wifi"] = "disconnected"
    if "gen1" in sys.argv:
        S["gen"] = 1
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
