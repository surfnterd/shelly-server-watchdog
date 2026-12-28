#!/usr/bin/env python3
"""Small Shelly Gen2+ RPC client with password support. Standard library only.

Why not curl or urllib's own digest support:
  - urllib cannot do SHA-256 digest ("Unsupported digest authentication algorithm").
  - curl --digest works for GET, but the plug answers "Bad Request" to an
    authenticated POST body.
  - GET-style RPC (/rpc/Script.Start?id=1) is a trap: the `id` in the query clashes
    with the JSON-RPC frame id.

So: POST to /rpc, and on a 401 send the digest answer inside the JSON "auth" object,
as Shelly documents.
"""
import hashlib
import json
import re
import secrets
import urllib.error
import urllib.request


def _sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


class Shelly:
    def __init__(self, host, password=None, user="admin"):
        self.host, self.password, self.user = host, password, user

    def _post(self, payload, timeout):
        req = urllib.request.Request(
            "http://%s/rpc" % self.host,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())

    def call(self, method, params=None, timeout=10):
        payload = {"id": 1, "method": method, "params": params or {}}
        try:
            out = self._post(payload, timeout)
        except urllib.error.HTTPError as e:
            if e.code != 401 or not self.password:
                raise
            # The body is empty; the challenge is in the WWW-Authenticate header.
            hdr = e.headers.get("WWW-Authenticate", "")
            chal = {k: (v or w) for k, v, w in
                    re.findall(r'(\w+)=(?:"([^"]*)"|([\w-]+))',
                               hdr.partition("Digest")[2])}
            if "realm" not in chal or "nonce" not in chal:
                raise RuntimeError("cannot read the digest challenge: %r" % hdr)
            payload["auth"] = self._auth(chal)
            out = self._post(payload, timeout)
        if "error" in out:
            raise RuntimeError("%s: %s" % (method, out["error"]))
        return out.get("result")

    def _auth(self, chal):
        nc, cnonce = 1, secrets.randbelow(10 ** 8)
        ha1 = _sha("%s:%s:%s" % (self.user, chal["realm"], self.password))
        ha2 = _sha("dummy_method:dummy_uri")        # literal, per Shelly's docs
        return {
            "realm": chal["realm"], "username": self.user, "nonce": chal["nonce"],
            "cnonce": cnonce, "nc": nc, "algorithm": "SHA-256",
            "response": _sha("%s:%s:%s:%s:auth:%s" % (ha1, chal["nonce"], nc, cnonce, ha2)),
        }
