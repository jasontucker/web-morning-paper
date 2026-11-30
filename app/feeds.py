"""Poll RSS and podcast feeds. Feed URLs are treated as secrets: never logged, never sent to a browser."""
import calendar
import hashlib
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from xml.etree import ElementTree

import feedparser

from . import db, fetch
import lxml.html

from .extract import clean_url, opening, sanitize, summary, text_of

AUDIO = re.compile(r"\.(mp3|m4a|aac|ogg|wav|mp4)$", re.I)


def now():
    return datetime.now(timezone.utc)


def safe_page(link, feed_url):
    """An episode link is shown only if it is an ordinary public page: not audio, no query string, and
    not on the feed's own host when that feed looks private."""
    if not link or not link.startswith(("http://", "https://")):
        return ""
    s = urlsplit(link)
    if AUDIO.search(s.path) or s.query or s.username or s.password:
        return ""
    fs = urlsplit(feed_url)
    secretish = [p for p in re.split(r"[/&=?]", fs.path + "/" + fs.query) if len(p) >= 16 and re.search(r"\d", p)]
    if any(p in link for p in secretish):
        return ""
    return f"{s.scheme}://{s.netloc}{s.path}"


def entry_date(e):
    for k in ("published_parsed", "updated_parsed"):
        if e.get(k):
            return datetime.fromtimestamp(calendar.timegm(e[k]), timezone.utc)
    return None


FULL_WORDS = 150


def first_image(html):
    try:
        return next((i.get("src") for i in lxml.html.fromstring(html).iter("img") if (i.get("src") or "").startswith("https://")), "")
    except Exception:
        return ""


def full_text(e):
    """(clean html, first image) when the feed itself carries the whole article, else ('', '')."""
    raw = max((c.get("value", "") for c in e.get("content", [])), key=len, default="")
    if not raw:
        return "", ""
    image = ""
    try:
        for img in lxml.html.fromstring(raw).iter("img"):
            if (img.get("src") or "").startswith("https://"):
                image = img.get("src")
                break
    except Exception:
        pass
    return sanitize(raw), image


def parse_feed(feed, body):
    d = feedparser.parse(body)
    if not d.entries and not d.feed.get("title"):
        raise fetch.FetchError("not a feed")
    out = []
    for e in d.entries[:60]:
        title = text_of(e.get("title", ""))
        link = e.get("link") or ""
        when = entry_date(e)
        if not title or not when:
            continue
        if feed["kind"] == "podcast":
            url = safe_page(link, feed["url"])
            key = f"{feed['id']}|{e.get('id') or title}"
        else:
            if not link.startswith(("http://", "https://")) or (feed["kind"] == "video" and "/shorts/" in link):
                continue
            url = clean_url(link)
            key = url
        text = re.sub(r"https?://\S+", "", text_of(e.get("summary", "") or e.get("description", "")))
        content, image = full_text(e) if feed["kind"] in ("rss", "brief") else ("", "")
        if feed["kind"] == "comic":
            image = full_text(e)[1] or first_image(e.get("summary", ""))
        if feed["kind"] == "video":
            image = next((t["url"] for t in e.get("media_thumbnail", []) if t.get("url", "").startswith("https://")), "")
        if content and len(text.split()) < 8:
            text = opening(content, 700).replace("\n", " ")
        if len(text_of(content).split()) < FULL_WORDS and feed["kind"] != "brief":
            content = ""
        out.append({"content": content, "image": image, "id": hashlib.sha1(key.encode()).hexdigest()[:16], "feed_id": feed["id"], "url": url,
                    "title": title[:240], "summary": summary(text, 6, 700),
                    "published": min(when, now()).isoformat(timespec="seconds")})
    return out


def poll_one(feed):
    h = {}
    if feed["etag"]:
        h["If-None-Match"] = feed["etag"]
    if feed["modified"]:
        h["If-Modified-Since"] = feed["modified"]
    stamp = now().isoformat(timespec="seconds")
    try:
        status, hdrs, body, _ = fetch.get(feed["url"], headers=h, limit=25_000_000, timeout=20, deadline=45)
        if status == 304:
            items = []
        elif status != 200:
            raise fetch.FetchError(f"HTTP {status}")
        else:
            items = parse_feed(feed, body)
    except Exception as e:
        why = str(e) if isinstance(e, fetch.FetchError) else type(e).__name__
        db.run("UPDATE feeds SET errors=errors+1, last_error=? WHERE id=?", why, feed["id"])
        return 0, why
    cutoff = (now() - timedelta(days=30)).isoformat()
    fresh = [i for i in items if i["published"] >= cutoff]
    with db.tx() as c:
        for i in fresh:
            c.execute("INSERT OR IGNORE INTO items(id,feed_id,url,title,summary,published,seen,content,image) VALUES(?,?,?,?,?,?,?,?,?)",
                      (i["id"], i["feed_id"], i["url"], i["title"], i["summary"], i["published"], stamp, i["content"], i["image"]))
            # The same story in several feeds belongs to the most specific one, and keeps the fullest text.
            c.execute("""UPDATE items SET feed_id=? WHERE id=? AND feed_id<>? AND
                         (SELECT CASE enabled WHEN 1 THEN rank ELSE -1 END FROM feeds WHERE id=items.feed_id) < ?""", (i["feed_id"], i["id"], i["feed_id"], feed["rank"]))
            if i["content"]:
                c.execute("UPDATE items SET content=?, image=?, summary=? WHERE id=? AND length(content)<?",
                          (i["content"], i["image"], i["summary"], i["id"], len(i["content"])))
        if status == 304:
            c.execute("UPDATE feeds SET errors=0,last_error='',last_ok=? WHERE id=?", (stamp, feed["id"]))
        else:
            c.execute("UPDATE feeds SET errors=0,last_error='',last_ok=?,etag=?,modified=? WHERE id=?",
                      (stamp, hdrs.get("etag"), hdrs.get("last-modified"), feed["id"]))
    return len(fresh), None


def poll_all():
    todo = db.q("SELECT * FROM feeds WHERE enabled=1")
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(poll_one, todo))
    db.run("DELETE FROM items WHERE published < ?", (now() - timedelta(days=45)).isoformat())
    return {"feeds": len(todo), "failed": sum(1 for r in res if r[1]), "items": sum(r[0] for r in res)}


def youtube_feed(url):
    """A channel page address -> that channel's feed address. Anything else comes back unchanged."""
    s = urlsplit(url.strip())
    if s.hostname not in ("youtube.com", "www.youtube.com", "m.youtube.com") or s.path.startswith("/feeds/"):
        return url
    m = re.match(r"/channel/(UC[\w-]{22})", s.path)
    if not m:
        status, _, body, _ = fetch.get(f"https://www.youtube.com{s.path}", limit=12_000_000)
        m = re.search(rb'"externalId":"(UC[\w-]{22})"', body) if status == 200 else None
    if not m:
        raise fetch.FetchError("couldn't find that channel")
    cid = m[1] if isinstance(m[1], str) else m[1].decode()
    return f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}"


def add_feed(url, title, *, site="", category="", kind="rss", favorite=0, rank=0):
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        return False
    cur = db.run("INSERT OR IGNORE INTO feeds(url,title,site,category,kind,favorite,rank) VALUES(?,?,?,?,?,?,?)",
                 url, (title or url.split("/")[2])[:120], site, category, kind, favorite, rank)
    return cur.rowcount > 0


def import_opml(data, kind="rss"):
    """Returns (added, total, played). Accepts plain OPML and Overcast's extended export."""
    if b"<!DOCTYPE" in data[:4000].upper() or b"<!ENTITY" in data.upper():
        raise ValueError("That file is not plain OPML")
    root = ElementTree.fromstring(data)
    added = total = 0
    played = {}

    def walk(node, cat):
        nonlocal added, total
        for o in node.findall("outline"):
            url, title = o.get("xmlUrl"), (o.get("title") or o.get("text") or "").strip()
            if url:
                total += 1
                added += add_feed(url, title, site=o.get("htmlUrl") or "", category="Podcasts" if kind == "podcast" else cat, kind=kind)
                n = sum(1 for e in o.findall("outline") if e.get("played") == "1" or e.get("progress"))
                if kind == "podcast":
                    played[title] = n
            elif o.get("type") != "podcast-episode":
                walk(o, title or cat)
    walk(root.find("body"), "")
    return added, total, played
