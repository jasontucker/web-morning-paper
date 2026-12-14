"""Build one edition. The old one stays up until the new one is complete."""
import json
import threading
import traceback
from datetime import date, datetime, timedelta, timezone

from . import curate, db, extract, feeds, interests
from .panels import library, sports

_busy = threading.Lock()


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def too_old(published, pinned, max_age):
    if pinned or not published:
        return False
    return published[:10] < (date.today() - timedelta(days=max_age)).isoformat()


def queued(log):
    """Stories you added yourself come first. A failure is recorded, not retried forever."""
    out = []
    pins = {p["url"] for p in db.q("SELECT url FROM pins")}
    for r in db.q("SELECT * FROM queue WHERE status='waiting' ORDER BY at"):
        try:
            art = extract.store(r["url"], feed="You", category="Saved")
            out.append((art, {"section": "Saved by you", "summary": "", "why": "You added this"}))
            db.run("UPDATE queue SET status='used', reason='' WHERE url=?", r["url"])
        except extract.ArticleFailure as e:
            db.run("UPDATE queue SET status='failed', reason=? WHERE url=?", str(e), r["url"])
            log(f"Saved story failed: {e}")
    have = {a["url"] for a, _ in out}
    for u in pins - have:
        art = db.one("SELECT * FROM articles WHERE url=?", u)
        if art:
            out.append((art, {"section": "Pinned", "summary": "", "why": "You pinned this"}))
    return out


COMMON = set("about after before best biggest first from latest next news people review still than that these things this what where year years".split())


def subject(title):
    return {w for w in curate.words(title) if len(w) >= 4 and w not in COMMON and not w.isdigit()}


def arrange(stories, avoid_faces):
    """Lead = the first story with a real photo among the top three; two seconds with photos; the rest run by section."""
    ok = [s for s in stories if s["image"] and not (avoid_faces and extract.has_prominent_face(s["id"]))]
    top = [s for s in stories[:3] if s in ok and s["photo"] > 30]
    lead = top[0] if top else stories[0]
    # Three pictures from three outlets where possible.
    others = [s for s in ok if s is not lead]
    # ...and three different subjects: no two headlines at the top may share a name or other telling word.
    second, used, told = [], {lead["domain"]}, subject(lead["title"])
    for strict in (True, False):
        for s in others:
            if len(second) < 2 and s not in second and not subject(s["title"]) & told and not (strict and s["domain"] in used):
                second.append(s)
                used.add(s["domain"])
                told |= subject(s["title"])
    rest = [s for s in stories if s is not lead and s not in second]
    sections = {}
    for s in rest:
        sections.setdefault(s["section"], []).append(s)
    return {"lead": lead["id"], "second": [s["id"] for s in second],
            "sections": [{"name": k, "ids": [s["id"] for s in v]} for k, v in sections.items()]}


def briefs():
    since = (datetime.now(timezone.utc) - timedelta(hours=48)).isoformat()
    muted = interests.muter()
    return [x for x in [{"title": b["title"], "text": extract.text_of(b["content"]) or b["summary"], "summary": b["summary"], "url": b["url"], "feed": b["feed"]} for b in
            db.q("""SELECT i.*, f.title feed FROM items i JOIN feeds f ON f.id=i.feed_id WHERE f.kind='brief' AND f.enabled=1
                    AND i.published>? ORDER BY i.published DESC LIMIT 12""", since)] if not muted(x["title"], x["summary"])][:4]


def videos(max_age, limit=4):
    """New videos, favorites first, at most two per channel, each shown in one edition only."""
    since = (datetime.now(timezone.utc) - timedelta(days=max_age)).isoformat()
    out, per = [], {}
    muted = interests.muter()
    for v in db.q("""SELECT i.*, f.title feed FROM items i JOIN feeds f ON f.id=i.feed_id WHERE f.kind='video' AND f.enabled=1
                     AND i.published>? AND i.id NOT IN (SELECT article_id FROM ran) ORDER BY f.favorite DESC, i.published DESC""", since):
        if muted(v["title"], v["summary"]) or len(out) >= limit or per.get(v["feed_id"], 0) >= 2:
            continue
        per[v["feed_id"]] = per.get(v["feed_id"], 0) + 1
        out.append({"id": v["id"], "title": v["title"], "url": v["url"], "feed": v["feed"], "published": v["published"][:10],
                    "image": bool(v["image"] and extract.save_image(v["image"], v["id"]))})
    return out


def plain(t):
    return " ".join(sorted(curate.words(t)))


def podcasts(watch, hours=30, limit=8):
    """New episodes, one per show, leaving out any that are already in Watch."""
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    muted, shown, out, shows = interests.muter(), [curate.words(v["title"]) for v in watch], [], set()
    for r in db.q("""SELECT i.*, f.title feed, COALESCE(s.strength,1) strength FROM items i JOIN feeds f ON f.id=i.feed_id
                     LEFT JOIN signals s ON s.source='overcast' AND s.name=f.title
                     WHERE f.kind='podcast' AND f.enabled=1 AND i.published>? ORDER BY strength DESC, i.published DESC""", since):
        w = curate.words(r["title"])
        if r["feed"] in shows or muted(r["title"], r["summary"]) or any(curate.same_event(w, x) for x in shown):
            continue
        shows.add(r["feed"])
        out.append({"title": r["title"], "feed": r["feed"], "url": r["url"], "published": r["published"][:10]})
    return out[:limit]


def comics(limit=3):
    out, seen = [], set()
    for r in db.q("""SELECT i.*, f.title feed FROM items i JOIN feeds f ON f.id=i.feed_id WHERE f.kind='comic' AND f.enabled=1 AND i.image<>''
                     AND i.id NOT IN (SELECT article_id FROM ran) AND i.published>? ORDER BY i.published DESC""",
                  (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()):
        if r["feed"] in seen or len(out) >= limit:
            continue
        if extract.save_image(r["image"], r["id"], small=True):
            seen.add(r["feed"])
            out.append({"id": r["id"], "title": r["title"], "feed": r["feed"], "url": r["url"]})
    return out


def build(poll=True):
    if not _busy.acquire(blocking=False):
        return "already running"
    lines = []
    rid = db.run("INSERT INTO runs(started,status,log) VALUES(?,?,?)", stamp(), "running", "").lastrowid

    def log(m):
        lines.append(f"{datetime.now():%H:%M:%S} {m}")
        db.run("UPDATE runs SET log=? WHERE id=?", "\n".join(lines), rid)

    status = "ok"
    try:
        _build(log, poll)
    except Exception as e:
        status = "failed"
        log(f"Failed: {type(e).__name__}: {e}" if isinstance(e, RuntimeError) else f"Failed: {type(e).__name__}")
        print(traceback.format_exc())
    finally:
        db.run("UPDATE runs SET finished=?, status=? WHERE id=?", stamp(), status, rid)
        _busy.release()
    return status


def _build(log, poll):
    s = db.settings()
    today = date.today().isoformat()
    n = s["stories"]
    if poll:
        r = feeds.poll_all()
        log(f"Checked {r['feeds']} feeds, {r['failed']} failed")
    doc = interests.build()
    for src, why in doc["notes"].items():
        log(f"{interests.LABELS[src]}: {why}")
    # Rebuilding today's paper may reuse today's stories.
    previous = {x["article_id"] for x in db.q("SELECT article_id FROM ran WHERE date=?", today)}
    db.run("DELETE FROM ran WHERE date=?", today)
    try:
        cands = curate.candidates(doc)
        log(f"{len(cands)} candidate stories")
        picks = curate.by_rules(cands, doc, n)
        stories, seen, muted = [], set(), interests.muter()
        for art, meta in queued(log):
            if art["id"] not in seen:
                seen.add(art["id"])
                stories.append({**art, **meta})
        saved = len(stories)
        for p in picks:
            if len(stories) >= n + saved:
                break
            c = p["cand"]
            if c["id"] in seen:
                continue
            try:
                art = extract.store(c["url"], feed=c["feed"], category=c["category"], item=c,
                                    fallback={"title": c["title"], "summary": c["summary"], "published": c["published"]}
                                    if c["published"] else None)
            except extract.ArticleFailure as e:
                log(f"Skipped {c['feed']}: {e}")
                continue
            if muted(art["title"], c["title"], c["summary"]):
                log(f"Skipped {c['feed']}: mentions a muted word")
                continue
            if art["words"] < 80 and art["partial"]:
                log(f"Skipped {c['feed']}: too little text")
                continue
            if art["id"] in seen or too_old(art["published"], False, s["max_age_days"]):
                if art["id"] not in seen:
                    log(f"Skipped {c['feed']}: published {art['published']}")
                continue
            seen.add(art["id"])
            stories.append({**art, "section": p["section"], "summary": extract.publisher_summary(c["summary"]), "why": p["why"], "source": c["source"]})
        if not stories:
            raise RuntimeError("no stories could be fetched; yesterday's paper stays up")
    except Exception:
        for i in previous:
            db.run("INSERT OR IGNORE INTO ran VALUES(?,?)", i, today)
        raise
    layout = arrange(stories[saved:] + stories[:saved], s["avoid_faces"])
    try:
        added = library.recent(log=log)
    except library.Off:
        added = []
    except Exception as e:
        added = []
        log(f"New in Jellyfin: Seerr didn't answer ({type(e).__name__})")
    watch = videos(s["max_age_days"])
    strips = comics()
    games = sports.build(log)
    body = {"podcasts": podcasts(watch), "comics": strips, "videos": watch, "added": added, "sports": games, "layout": layout, "stories": {x["id"]: {"summary": x["summary"], "why": x["why"], "section": x["section"],
                                                     "source": x.get("source", "you")} for x in stories},
            "weights": doc["weights"], "notes": doc["notes"], "briefs": briefs()}
    old = db.one("SELECT number FROM editions WHERE date=?", today)
    number = old["number"] if old else (db.one("SELECT COALESCE(MAX(number),0)+1 n FROM editions")["n"])
    with db.tx() as c:
        c.execute("INSERT OR REPLACE INTO editions VALUES(?,?,?,?,?,?)", (today, number, stamp(), "rules", "", json.dumps(body)))
        for x in stories + watch + strips:
            c.execute("INSERT OR REPLACE INTO ran VALUES(?,?)", (x["id"], today))
    log(f"Edition {number} published with {len(stories)} stories")


def load(day=None):
    e = db.one("SELECT * FROM editions WHERE date=?", day) if day else db.one("SELECT * FROM editions ORDER BY date DESC LIMIT 1")
    if not e:
        return None
    body = json.loads(e["body"])
    arts = {}
    for i, meta in body["stories"].items():
        a = db.one("SELECT * FROM articles WHERE id=?", i)
        if a:
            arts[i] = {**a, **meta, "minutes": extract.reading_minutes(a["words"])}
    lay = body["layout"]
    order = [i for i in [lay["lead"], *lay["second"], *[x for s in lay["sections"] for x in s["ids"]]] if i in arts]
    lead = arts.get(lay["lead"])
    if lead and lead["html"]:
        lead["opening"] = extract.opening(lead["html"], 1500).split("\n")
        if lead["opening"][0][:50] == lead["summary"][:50]:
            lead["summary"] = ""  # the same words are about to follow
    sections, headlines = sports.headlines_split([{"name": s["name"], "stories": [arts[i] for i in s["ids"] if i in arts]} for s in lay["sections"]])
    late = [a["id"] for a in headlines]
    order = [i for i in order if i not in late] + late  # "next story" follows the page: sports come last
    return {**e, "lead": lead, "second": [arts[i] for i in lay["second"] if i in arts], "sections": sections,
            "sports": {**body.get("sports", {}), "headlines": headlines},
            "order": order, "arts": arts, "weights": body["weights"], "briefs": body.get("briefs", []), "videos": body.get("videos", []), "added": body.get("added", []), "podcasts": body.get("podcasts", []), "comics": body.get("comics", []), "notes": body["notes"]}
