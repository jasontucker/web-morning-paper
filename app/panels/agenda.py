"""Today's and tomorrow's events from the calendars set up on the start page. Its data folder is mounted read-only.
Feed addresses are secrets: never logged, never sent to the browser."""
import json
import os
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import icalendar
import recurring_ical_events

from .. import fetch

_cache = {}


def feed_text(url, ttl=900):
    hit = _cache.get(url)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    status, _, body, _ = fetch.get(url, limit=20_000_000)
    if status != 200 or b"BEGIN:VCALENDAR" not in body:
        raise fetch.FetchError("not a calendar")
    _cache[url] = (time.time(), body)
    return body


def events(days=2):
    p = Path(os.environ.get("START_PAGE_DATA", "/nowhere")) / "start.json"
    try:
        cals = json.loads(p.read_text())["calendars"]
    except (OSError, ValueError, KeyError):
        return []
    start = date.today()
    out = []
    skip = {n.strip().lower() for n in os.environ.get("AGENDA_SKIP", "").split(",") if n.strip()}
    for c in cals:
        if c.get("name", "").strip().lower() in skip:
            continue  # not fetched at all
        try:
            cal = icalendar.Calendar.from_ical(feed_text(c["url"]))
            rows = recurring_ical_events.of(cal, skip_bad_series=True).between(start, start + timedelta(days=days))
        except Exception as e:
            print(f"calendar {c.get('name', '')}: {type(e).__name__}")
            continue
        for e in rows:
            if str(e.get("STATUS", "")).upper() == "CANCELLED":
                continue
            s = e["DTSTART"].dt
            allday = not isinstance(s, datetime)
            t = datetime.combine(s, datetime.min.time()).astimezone() if allday else s.astimezone()
            end = e["DTEND"].dt if "DTEND" in e else None
            if not allday and isinstance(end, datetime) and end.astimezone() < datetime.now().astimezone():
                continue  # already over
            n = (t.date() - start).days
            out.append({"t": t, "day": "Today" if n <= 0 else "Tomorrow", "time": "All day" if allday else t.strftime("%-I:%M %p"),
                        "title": str(e.get("SUMMARY") or "(No title)"), "where": str(e.get("LOCATION") or ""), "cal": c["name"]})
    return sorted(out, key=lambda x: (x["day"] != "Today", x["time"] != "All day", x["t"]))[:14]
