#!/usr/bin/env python3
"""Tiny "I am alive" web endpoint that the plug polls.

  /health   200 "alive"
  /stats    how often, and how recently, /health was asked (for you, not the plug)

Run it on the host, never in a container: a crashed container would then tell the
plug that the whole server is dead.

It checks nothing on purpose. Every real health check added here (disk, containers,
database) becomes a new way to get a healthy server's power cut.
"""
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
import time

BIND = os.environ.get("HEALTH_BIND", "0.0.0.0")
PORT = int(os.environ.get("HEALTH_PORT", "18080"))
STATE = {"polls": 0, "last": None, "started": time.time()}


class Health(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 3             # a stalled client must not hold up the plug (it waits 5 s)

    def _send(self, code, body=b""):
        self.send_response(code)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.rstrip("/")
        if path == "/health":
            STATE["polls"] += 1
            STATE["last"] = time.time()
            self._send(200, b"alive\n")
        elif path == "/stats":
            ago = "never" if STATE["last"] is None else "%.0fs ago" % (time.time() - STATE["last"])
            self._send(200, ("polls=%d last_poll=%s uptime=%.0fs\n" % (
                STATE["polls"], ago, time.time() - STATE["started"])).encode())
        else:
            self._send(404)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    HTTPServer((BIND, PORT), Health).serve_forever()
