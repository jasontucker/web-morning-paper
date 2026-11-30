"""What the reader cares about, and how much each source counts.

Each source is optional. One that is empty or fails gives its weight to the others, in proportion, and
says why (the template's redistribution rule, extended to every source)."""
import re
from datetime import datetime, timedelta, timezone

from . import db, podterms

LABELS = {"rss": "RSS feeds", "overcast": "Overcast podcasts", "seerr": "Seerr requests", "topics": "Standing topics",
          "tiktok": "TikTok", "audiobookshelf": "Audiobookshelf", "kickstarter": "Kickstarter"}
GENERIC = {"movie", "movies", "film", "films", "tv", "television", "tv shows", "entertainment", "entertainment news",
           "cinema", "streaming", "shows", "series", "hollywood"}
VOTE_DAYS = 60


def redistribute(weights, failed):
    live = {k: v for k, v in weights.items() if k not in failed and v > 0}
    total = sum(live.values())
    if not total:
        return {k: 0.0 for k in weights}
    return {k: round(live.get(k, 0) / total, 4) for k in weights}


def entries(source):
    rows = db.q("SELECT kind,name,strength,date,why FROM signals WHERE source=? ORDER BY strength DESC, date DESC LIMIT 60", source)
    return [r for r in rows if r["name"].strip().lower() not in GENERIC]


def put_signals(source, rows):
    with db.tx() as c:
        c.execute("DELETE FROM signals WHERE source=?", (source,))
        for r in rows:
            c.execute("INSERT OR REPLACE INTO signals VALUES(?,?,?,?,?,?)",
                      (source, r["kind"], r["name"][:160], r.get("strength", 1), r.get("date", ""), r.get("why", "")[:200]))


def muter():
    """A test for text that mentions a muted word. Used on headlines and the source's own summaries only."""
    pats = [re.compile(rf"(?<!\w){re.escape(m.strip())}(?!\w)", re.I) for m in db.setting("muted") if m.strip()]
    return lambda *text: any(p.search(t or "") for p in pats for t in text)


def vote_scores(now=None):
    """feed/category -> -1..1, fading to nothing over VOTE_DAYS."""
    now = now or datetime.now(timezone.utc)
    out = {}
    for v in db.q("SELECT * FROM votes WHERE at > ?", (now - timedelta(days=VOTE_DAYS)).isoformat()):
        fade = 1 - (now - datetime.fromisoformat(v["at"])).days / VOTE_DAYS
        for key in (("feed", v["feed"]), ("category", v["category"])):
            if key[1]:
                out[key] = out.get(key, 0) + v["vote"] * fade * (0.25 if key[0] == "feed" else 0.12)
    return {k: max(-1, min(1, s)) for k, s in out.items()}


def build():
    s = db.settings()
    found, notes = {}, {}
    cats = db.q("SELECT category name, COUNT(*) n FROM feeds WHERE kind='rss' AND enabled=1 GROUP BY 1 ORDER BY 2 DESC")
    found["rss"] = [{"kind": "category", "name": c["name"], "why": f"{c['n']} feeds"} for c in cats if c["name"]]
    found["topics"] = [{"kind": "topic", "name": t["name"], "keywords": t.get("keywords", []), "why": "standing topic"}
                       for t in s["topics"] if t["name"].strip().lower() not in GENERIC]
    for src in ("overcast", "seerr", "tiktok", "audiobookshelf", "kickstarter"):
        found[src] = entries(src)
    muted = muter()
    found["overcast"] = [{"kind": "name", "name": t, "why": f"in {n} of your podcasts lately"}
                         for t, n in podterms.terms() if not muted(t)] + found["overcast"]
    failed = []
    for src in LABELS:
        if not s["weights"].get(src):
            notes[src] = "weight is 0"
            failed.append(src)
        elif not found[src]:
            err = db.setting(f"source_error_{src}")
            notes[src] = (err or "nothing here yet") + "; its share moved to the other sources"
            failed.append(src)
    return {"generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "weights": redistribute(s["weights"], failed), "notes": notes, "inputs": found}


def phrases(doc):
    """(compiled phrase, source, name). Single-word titles ("Syntax", "Dithering") match too much, so
    only topic keywords may be one word."""
    out = []
    for src, rows in doc["inputs"].items():
        if src == "rss":
            continue
        for r in rows:
            # A topic with keywords matches on those alone: "AI" or "Apple" by itself is far too broad.
            words = r.get("keywords") or [r["name"]]
            for w in words:
                if src != "topics" and r["kind"] != "name" and len(w.split()) < 2:
                    continue
                if len(w) >= 2:
                    out.append((re.compile(rf"(?<!\w){re.escape(w)}(?!\w)", re.I), src, r["name"]))
    return out
