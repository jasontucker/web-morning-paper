"""Names your podcasts are talking about: capitalized terms in recent episode descriptions, counted by how many
different shows use them. Plain counting, no AI."""
import re
from datetime import datetime, timedelta, timezone

from . import db

NAME = re.compile(r"(?<![.!?:•\-–—|\n] )(?<!^)\b([A-Z][a-zA-Z0-9]+(?:[ ][A-Z][a-zA-Z0-9]+){0,2})\b")
SKIP = set("""monday tuesday wednesday thursday friday saturday sunday january february march april may june july august
september october november december youtube spotify patreon instagram twitter facebook tiktok bluesky threads mastodon discord reddit
linkedin substack podcast podcasts episode show host hosts sponsor sponsors sponsored thanks visit subscribe support join learn listen
watch follow email newsletter amazon prime linktree website network media audio video links link credits produced producer editor
check mini justice thanksgiving christmas washington president jason mike david john chris music theme new york times us usa uk america american the this that they we you our your i""".split())


def terms(days=14, min_shows=2, limit=40):
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    shows, lower = {}, {}
    rows = db.q("SELECT i.title,i.summary,f.title feed FROM items i JOIN feeds f ON f.id=i.feed_id WHERE f.kind='podcast' AND f.enabled=1 AND i.published>?", since)
    names = {r["feed"].lower() for r in rows}
    for r in rows:
        text = f"{r['title']}. {r['summary']}"
        for w in re.findall(r"\b[a-z][a-z0-9]+\b", text):
            lower[w] = lower.get(w, 0) + 1
        for m in NAME.findall(r["summary"]):
            shows.setdefault(m, set()).add(r["feed"])
    out = []
    for t, s in shows.items():
        parts = [p.lower() for p in t.split()]
        if len(s) < min_shows or any(p in SKIP for p in parts) or any(t.lower() in n for n in names):
            continue
        if len(parts) == 1 and (lower.get(parts[0], 0) or len(t) < 4):
            continue  # an ordinary word that happened to be capitalized
        out.append((t, len(s)))
    # "Huang" says nothing that "Jensen Huang" doesn't; a first name alone says less.
    whole = {w for t, _ in out if " " in t for w in t.lower().split()}
    same = {}
    for t, n in out:
        if " " in t or t.lower() not in whole:
            same[t.lower()] = max(same.get(t.lower(), ("", 0)), (t, n), key=lambda x: x[1])
    out = list(same.values())
    return sorted(out, key=lambda x: (-x[1], x[0]))[:limit]
