"""Pick the day's stories with plain scoring. No AI: every word in the paper comes from a publisher or from
fixed labels in this code, and nothing is sent to any AI service."""
import re
from datetime import datetime, timedelta, timezone

from . import db, interests
from .extract import domain_of

MAX_CANDIDATES = 220
# Shopping posts and bare video links make poor reading; they drop, but aren't banned.
DEALS = re.compile(r"(\$\d+ off|\d+% off|percent off|\bdeals?\b|black friday|cyber monday|lowest price|on sale|save \$|sponsor(?:ed)?\b|giveaways?\b|giving away|free coffees?|how to claim|promo code|gift guide|coupon)", re.I)
VIDEO = re.compile(r"^https?://(?:www\.|m\.)?(?:youtube\.com|youtu\.be|vimeo\.com|tiktok\.com)/", re.I)


def now():
    return datetime.now(timezone.utc)


def candidates(doc):
    s = db.settings()
    cutoff = (now() - timedelta(days=s["max_age_days"])).isoformat()
    rows = db.q("""SELECT i.*, f.title feed, f.category, f.kind, f.favorite FROM items i JOIN feeds f ON f.id=i.feed_id
                   WHERE f.enabled=1 AND f.kind='rss' AND i.published>=? AND i.url<>''
                   AND i.id NOT IN (SELECT article_id FROM ran) ORDER BY i.published DESC""", cutoff)
    muted = interests.muter()
    pats = interests.phrases(doc)
    votes = interests.vote_scores()
    seen, out = set(), []
    for r in rows:
        key = re.sub(r"\W+", " ", r["title"].lower()).strip()
        text = f"{r['title']} {r['summary']}"
        if key in seen or r["url"] in seen or muted(text):
            continue
        seen |= {key, r["url"]}
        hits = {}
        for p, src, name in pats:
            if p.search(text):
                hits.setdefault(src, name)
        age = (now() - datetime.fromisoformat(r["published"])).total_seconds() / 86400
        w = doc["weights"]
        source = max(hits, key=lambda k: w.get(k, 0)) if hits else "rss"
        score = (w.get("rss", 0) + sum(w.get(k, 0) for k in hits)) * max(0.3, 1 - 0.6 * age / s["max_age_days"])
        score *= 1 + votes.get(("feed", r["feed"]), 0) + votes.get(("category", r["category"]), 0)
        if r["favorite"]:
            score *= 1.4
        if len(r["summary"].split()) < 8:
            score *= 0.6
        if DEALS.search(r["title"]):
            score *= 0.1
        if VIDEO.match(r["url"]):
            score *= 0.2
        out.append({**r, "source": source, "outlet": domain_of(r["url"]), "match": hits.get(source, ""), "score": round(max(score, 0.001), 5),
                    "why": (f"On your podcasts: {hits[source]}" if source == "overcast" else f"Matches {hits[source]}") if hits else f"From {r['feed']}"})
    out.sort(key=lambda c: -c["score"])
    # Busy feeds must not crowd out the quiet ones.
    per, kept = {}, []
    for c in out:
        per[c["outlet"]] = per.get(c["outlet"], 0) + 1
        if per[c["outlet"]] <= (30 if c["favorite"] else 12):
            kept.append(c)
    return kept[:MAX_CANDIDATES]


def story(c):
    """Section and reason come from the feed and the matching rules."""
    cat = c["category"]
    return {"cand": c, "section": (cat[:1].upper() + cat[1:]) or "News", "why": c["why"]}


STOP = set("a an and are as at be but by can for from had has have he her his how in into is it its just more new no not of on or out over she so than that the their they this to up was we were what when who why will with you your".split())


def words(title):
    return {w for w in re.findall(r"[a-z0-9]+", re.sub(r"[’']s\b", "", title.lower())) if w not in STOP and len(w) > 1}


def same_event(a, b):
    both = len(a & b)
    return both >= 3 and both / max(1, min(len(a), len(b))) >= 0.6


def by_rules(cands, doc, n):
    """Fill each source's share of the paper. At most the set number per outlet, two per matched interest and two per
    category, loosened only if the paper would come up short. The RSS share takes turns between categories."""
    picks, count = [], {}
    most, fav = db.setting("outlet_max"), db.setting("favorite_max")

    def take(c, cap):
        keys = [k for k in (("feed", c.get("outlet") or c["feed"]), ("cat", c["category"]), ("match", c.get("match"))) if k[1]]
        w = words(c.get("title", ""))
        if any(same_event(w, words(p.get("title", ""))) for p in picks):
            return False
        if c in picks or any(count.get(k, 0) >= ((fav if c.get("favorite") else most) if k[0] == "feed" else cap) for k in keys):
            return False
        picks.append(c)
        for k in keys:
            count[k] = count.get(k, 0) + 1
        return True

    share = {k: round(v * n) for k, v in doc["weights"].items()}
    for src in sorted((k for k in share if k != "rss"), key=lambda k: -share[k]):
        left = share[src]
        for c in cands:
            if left <= 0 or len(picks) >= n:
                break
            if c["source"] == src and take(c, 2):
                left -= 1
    best = {}
    for c in cands:
        best.setdefault(c["category"], []).append(c)
    for cap in (1, 2):
        for group in sorted(best.values(), key=lambda g: -g[0]["score"]):
            for c in group:
                if len(picks) >= n or take(c, cap):
                    break
    for cap in (max(2, n // 3), n):
        for c in cands:
            if len(picks) < n:
                take(c, cap)
    picks.sort(key=lambda c: -c["score"])
    chosen = {c["id"] for c in picks}
    spare = [c for c in cands if c["id"] not in chosen][:n * 2]
    return [story(c) for c in picks + spare]
