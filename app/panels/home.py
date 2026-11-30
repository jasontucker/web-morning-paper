"""Weather, packages, chores, TV and sports from Home Assistant. Reads only: state reads, calendar reads, and the two
response-only lookups (forecast, to-do items). Nothing here can change anything in the house."""
import os
import time
from datetime import date, datetime, timedelta

import httpx

def calendars(var):
    """HA_SPORTS / HA_SCREEN: "calendar.nhl=NHL, calendar.sonarr=" -> {entity: label}. Order is kept."""
    out = {}
    for part in os.environ.get(var, "").split(","):
        eid, _, label = part.strip().partition("=")
        if eid.startswith("calendar."):
            out[eid] = label.strip()
    return out


GONE = {"unavailable", "unknown", "", None}
READS = {("weather", "get_forecasts"), ("todo", "get_items")}


class HA:
    def __init__(self, client):
        self.url, self.token = os.environ.get("HA_URL", "").rstrip("/"), os.environ.get("HA_TOKEN", "")
        self.c = client

    @property
    def ready(self):
        return bool(self.url and self.token)

    def _send(self, method, path, **kw):
        r = self.c.request(method, f"{self.url}/api{path}", headers={"Authorization": f"Bearer {self.token}"}, **kw)
        r.raise_for_status()
        return r.json()

    def state(self, eid):
        try:
            s = self._send("GET", f"/states/{eid}")
        except httpx.HTTPStatusError:
            return None
        return None if s.get("state") in GONE else s

    def lookup(self, domain, service, eid, **data):
        if (domain, service) not in READS:
            raise ValueError("not a read")
        d = self._send("POST", f"/services/{domain}/{service}?return_response", json={"entity_id": eid, **data})
        return d["service_response"][eid]

    def events(self, eid, start, end):
        return self._send("GET", f"/calendars/{eid}", params={"start": start.isoformat(), "end": end.isoformat()})


def when(e):
    """(sort key, all day?, label) for one HA calendar event."""
    s = e["start"]
    if s.get("dateTime"):
        t = datetime.fromisoformat(s["dateTime"]).astimezone()
        return t, False, t.strftime("%-I:%M %p")
    t = datetime.combine(date.fromisoformat(s["date"]), datetime.min.time()).astimezone()
    return t, True, "All day"


def day_name(t):
    n = (t.date() - date.today()).days
    return "Today" if n <= 0 else "Tomorrow" if n == 1 else t.strftime("%A")


def listing(ha, ids, days, limit):
    start = datetime.combine(date.today(), datetime.min.time()).astimezone()
    out, seen = [], set()
    for eid in ids:
        if not ha.state(eid):
            continue
        try:
            rows = ha.events(eid, start, start + timedelta(days=days))
        except httpx.HTTPError:
            continue
        for e in rows:
            t, allday, label = when(e)
            end = (e.get("end") or {}).get("dateTime")
            if end and datetime.fromisoformat(end) < datetime.now().astimezone():
                continue  # already over
            key = (e.get("summary"), t)
            if key not in seen:
                seen.add(key)
                out.append({"t": t, "day": day_name(t), "time": label, "title": e.get("summary") or "", "what": ids[eid]})
    out.sort(key=lambda x: x["t"])
    return out[:limit]


def weather(ha):
    s = ha.state("weather.home")
    if not s:
        return None
    a = s["attributes"]
    fc = []
    try:
        for f in ha.lookup("weather", "get_forecasts", "weather.home", type="daily")["forecast"][:4]:
            d = datetime.fromisoformat(f["datetime"]).astimezone()
            fc.append({"day": day_name(d), "what": f["condition"].replace("-", " ").replace("partlycloudy", "partly cloudy"),
                       "hi": round(f["temperature"]), "lo": round(f["templow"]) if f.get("templow") is not None else None,
                       "rain": f"{f['precipitation']:g} {a.get('precipitation_unit', '')}".strip() if f.get("precipitation") and f["precipitation"] >= 0.05 else ""})
    except (httpx.HTTPError, KeyError, ValueError, TypeError):
        pass
    return {"now": s["state"].replace("-", " ").replace("partlycloudy", "partly cloudy"), "temp": a.get("temperature"),
            "unit": a.get("temperature_unit", ""), "days": fc}


def number(ha, eid):
    s = ha.state(eid)
    try:
        return int(float(s["state"])) if s else 0
    except ValueError:
        return 0


def chores(ha):
    if not ha.state("todo.maintenance"):
        return []
    rows = ha.lookup("todo", "get_items", "todo.maintenance", status=["needs_action"])["items"]
    out = [{"title": r["summary"], "due": (r.get("due") or "")[:10]} for r in rows]
    for r in out:
        r["late"] = bool(r["due"]) and r["due"] < date.today().isoformat()
    soon = (date.today() + timedelta(days=3)).isoformat()
    return sorted([r for r in out if not r["due"] or r["due"] <= soon], key=lambda r: r["due"] or "9")[:6]


_cache = {"at": 0, "data": None}


def panel(client=None, ttl=600):
    """Everything on the panel. Each part fails by itself; a missing part is simply left out."""
    if _cache["data"] is not None and time.time() - _cache["at"] < ttl:
        return _cache["data"]
    out = {"weather": None, "packages": {}, "chores": [], "sports": [], "screen": []}
    with client or httpx.Client(timeout=8, trust_env=False) as c:
        ha = HA(c)
        if not ha.ready:
            return out
        parts = {"weather": lambda: weather(ha), "chores": lambda: chores(ha),
                 "packages": lambda: {k: n for k, n in (("delivered", number(ha, "sensor.mail_packages_delivered_combined")),
                                                        ("on the way", number(ha, "sensor.mail_packages_in_transit_combined")),
                                                        ("pieces of mail", number(ha, "sensor.mail_usps_mail_combined"))) if n},
                 "sports": lambda: listing(ha, calendars("HA_SPORTS"), 7, 8), "screen": lambda: listing(ha, calendars("HA_SCREEN"), 1, 4)}
        for k, fn in parts.items():
            try:
                out[k] = fn()
            except Exception as e:
                print(f"panel {k}: {type(e).__name__}")
    _cache.update(at=time.time(), data=out)
    return out
