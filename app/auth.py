"""Checks the JWT Cloudflare Access adds to every request (a port of start-page's lib/auth.js).
This keeps the raw LAN port from being a way around the login."""
import time

import httpx
import jwt


class Denied(Exception):
    pass


class Verifier:
    def __init__(self, team, aud, emails, fetch=None, clock=time.time):
        self.issuer = f"https://{team}.cloudflareaccess.com"
        self.aud, self.emails, self.clock = aud, set(emails), clock
        self.fetch = fetch or (lambda: httpx.get(f"{self.issuer}/cdn-cgi/access/certs", timeout=8).raise_for_status().json())
        self.keys, self.at = {}, 0

    def key(self, kid):
        age = self.clock() - self.at
        if age > 3600 or (kid not in self.keys and age > 60):
            try:
                self.keys = {k["kid"]: jwt.PyJWK(k, algorithm="RS256").key for k in self.fetch()["keys"]}
                self.at = self.clock()
            except Exception:
                if kid not in self.keys:
                    raise Denied("could not load keys") from None
        if kid not in self.keys:
            raise Denied("unknown key")
        return self.keys[kid]

    def __call__(self, token):
        if not token:
            raise Denied("no token")
        try:
            kid = jwt.get_unverified_header(token).get("kid")
            p = jwt.decode(token, self.key(kid), algorithms=["RS256"], audience=self.aud, issuer=self.issuer,
                           leeway=0, options={"require": ["exp", "iss", "aud"]})
        except jwt.PyJWTError as e:
            raise Denied(type(e).__name__) from None
        email = str(p.get("email") or "").lower()
        if email not in self.emails:
            raise Denied("not allowed")
        return email
