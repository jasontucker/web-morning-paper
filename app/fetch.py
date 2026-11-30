"""The only way the paper reaches the open internet.

Feeds and articles are untrusted, so every hop is checked: http(s) only, and the host must resolve
only to public addresses. The connection goes to the address that was checked, so a DNS answer that
changes between the check and the connection can't reach the LAN or the tailnet.
Error messages never contain the URL: podcast feed addresses can hold access tokens.
"""
import ipaddress
import socket
import time
from urllib.parse import urljoin

import httpx

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36")
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


class FetchError(Exception):
    pass


def public_ip(host, port=443, resolve=socket.getaddrinfo):
    try:
        ips = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            ips = [ipaddress.ip_address(a[4][0].split("%")[0]) for a in resolve(host, port, type=socket.SOCK_STREAM)]
        except OSError:
            raise FetchError("host not found") from None
    for ip in ips:
        real = getattr(ip, "ipv4_mapped", None) or ip
        if not real.is_global or real.is_multicast:
            raise FetchError("address is not public")
    v4 = [ip for ip in ips if ip.version == 4]
    return str((v4 or ips)[0])


class _Pinned(httpx.HTTPTransport):
    def handle_request(self, request):
        host = request.url.host
        ip = public_ip(host, request.url.port or (443 if request.url.scheme == "https" else 80))
        request.extensions = {**request.extensions, "sni_hostname": host}
        request.url = request.url.copy_with(host=ip)  # Host header is already set from the name
        return super().handle_request(request)


def get(url, *, limit=8_000_000, timeout=25, headers=None, max_hops=6, deadline=60, transport=None):
    """Returns (status, headers, body, final_url). Raises FetchError."""
    end = time.monotonic() + deadline
    hdrs = {**HEADERS, **(headers or {})}
    with httpx.Client(transport=transport or _Pinned(retries=0), timeout=timeout, trust_env=False) as c:
        for _ in range(max_hops):
            try:
                u = httpx.URL(url)
            except Exception:
                raise FetchError("bad address") from None
            if u.scheme not in ("http", "https") or not u.host or u.userinfo:
                raise FetchError("only plain http(s) addresses")
            try:
                with c.stream("GET", url, headers=hdrs) as r:
                    if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                        url = urljoin(url, r.headers["location"])
                        continue
                    body = bytearray()
                    for chunk in r.iter_bytes():
                        body += chunk
                        if len(body) > limit:
                            raise FetchError("too large")
                        if time.monotonic() > end:
                            raise FetchError("too slow")
                    return r.status_code, r.headers, bytes(body), url
            except FetchError:
                raise
            except httpx.TimeoutException:
                raise FetchError("timed out") from None
            except (httpx.HTTPError, OSError, ValueError) as e:
                raise FetchError(f"connection failed ({type(e).__name__})") from None
    raise FetchError("too many redirects")
