"""Fetch one page and keep the article. Ported from kobo-morning-paper's kobo-digest-build.py (MIT)."""
import hashlib
import io
import re
from collections import Counter
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import lxml.html
import nh3
import trafilatura
from PIL import Image
from trafilatura.utils import decode_file

from . import config, db, fetch

WORDS_PER_MIN = 200
Image.MAX_IMAGE_PIXELS = 40_000_000
TAGS = {"p", "h2", "h3", "h4", "ul", "ol", "li", "blockquote", "pre", "code", "em", "strong", "b", "i", "a",
        "br", "hr", "figcaption", "table", "thead", "tbody", "tr", "td", "th", "sub", "sup"}
TRACKING = re.compile(r"^(utm_.*|fbclid|gclid|mc_cid|mc_eid|ref_src|cmpid|smid)$", re.I)


class ArticleFailure(Exception):
    pass


def clean_url(url):
    s = urlsplit(url.strip())
    qs = urlencode([(k, v) for k, v in parse_qsl(s.query, keep_blank_values=True) if not TRACKING.match(k)])
    return urlunsplit((s.scheme.lower(), s.netloc.lower(), s.path or "/", qs, ""))


def slugify(url):
    return hashlib.sha1(url.encode()).hexdigest()[:16]


def domain_of(url):
    return re.sub(r"^www\.", "", urlsplit(url).netloc.lower())


def reading_minutes(words):
    return max(1, round(words / WORDS_PER_MIN))


def text_of(html):
    if not html:
        return ""
    try:
        return re.sub(r"\s+", " ", lxml.html.fromstring(html).text_content()).strip()
    except Exception:
        return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def summary(text, max_sentences=3, max_chars=300):
    out, n = "", 0
    for p in re.split(r"(?<=[.!?])\s+", text or ""):
        if not p:
            continue
        if out and len(out) + len(p) + 1 > max_chars:
            break
        out, n = (out + " " + p).strip(), n + 1
        if n >= max_sentences:
            break
    out = out or (text or "")
    return out if len(out) <= max_chars + 80 else out[:max_chars].rsplit(" ", 1)[0] + "…"


def declared_date(html):
    """The publisher's own published date. Modified times are ignored on purpose: a later edit
    would make an old article look new."""
    for p in (r'<meta[^>]+property=["\']article:published_time["\'][^>]+content=["\'](\d{4}-\d{2}-\d{2})',
              r'<meta[^>]+content=["\'](\d{4}-\d{2}-\d{2})[^"\']*["\'][^>]+property=["\']article:published_time["\']',
              r'"datePublished"\s*:\s*["\'](\d{4}-\d{2}-\d{2})'):
        m = re.search(p, html, re.I)
        if m:
            return m.group(1)
    return None


def sanitize(html):
    return nh3.clean(html or "", tags=TAGS, attributes={"a": {"href"}}, url_schemes={"http", "https"},
                     link_rel="noopener noreferrer")


def publisher_summary(text):
    """The publisher's own summary from the feed, if it is a real one and not just a cut-off opening."""
    text = (text or "").strip()
    n = len(text.split())
    cut = re.search(r"(\.\.\.|…|\[…\]|\[\.\.\.\]|continue reading|read more|the post .* appeared first)\W*$", text, re.I)
    return text if 8 <= n <= 60 and not cut and not BOILER.search(text) else ""


BOILER = re.compile(r"(affiliate commission|when you (?:buy|purchase)|read full bio|subscribe to|sign up for|all rights reserved|\[email)", re.I)


def opening(html, limit):
    """The first real paragraphs: not headings, bylines or affiliate notices."""
    try:
        ps = [re.sub(r"\s+", " ", p.text_content()).strip() for p in lxml.html.fromstring(html).iter("p")]
    except Exception:
        return text_of(html)
    good = [p for p in ps if len(p.split()) >= 12 and not BOILER.search(p)]
    out, n = [], 0
    for p in good:
        if out and n + len(p) > limit:
            break
        out.append(p)
        n += len(p)
    return "\n".join(out) or text_of(html)


def parse(html, url):
    body = trafilatura.extract(html, output_format="html", include_links=True, include_images=False, url=url)
    if not body:
        raise ArticleFailure("no article text found")
    meta = trafilatura.extract_metadata(html, default_url=url)
    title = (getattr(meta, "title", None) or "").strip() if meta else ""
    image = getattr(meta, "image", None) if meta else None
    if not image:
        for p in (r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\'][^>]+content=["\']([^"\']+)',
                  r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:og:image|twitter:image)'):
            m = re.search(p, html, re.I)
            if m:
                image = m.group(1)
                break
    clean = sanitize(re.sub(r"</?(?:html|body)[^>]*>", "", body))
    text = text_of(clean)
    return {"title": title[:200], "html": clean, "excerpt": summary(opening(clean, 600).replace("\n", " ")), "words": len(text.split()),
            "published": declared_date(html) or (str(meta.date)[:10] if meta and meta.date else None),
            "image": urljoin(url, image) if image else None}


def save_image(url, key, small=False):
    """Returns a photo score (0 = no usable image). Flat logos score low, real photos high."""
    try:
        status, _, data, _ = fetch.get(url, limit=12_000_000, timeout=15, deadline=30)
        if status != 200:
            return 0
        im = Image.open(io.BytesIO(data))
        im.load()
        im = im.convert("RGB")
        if not small and (im.width < 300 or im.height < 150):
            return 0
        im.thumbnail((1400, 1400))
        folder = config.DATA_DIR / "images"
        folder.mkdir(parents=True, exist_ok=True)
        im.save(folder / f"{key}.jpg", "JPEG", quality=82, optimize=True)
        small = im.resize((80, 80)).tobytes()
        px = [(small[i] >> 4, small[i + 1] >> 4, small[i + 2] >> 4) for i in range(0, len(small), 3)]
        cnt = Counter(px)
        return 1 if small else round(len(cnt) * (1 - sum(c for _, c in cnt.most_common(2)) / len(px)), 1)
    except Exception:  # a bad picture must never cost us the story
        return 0


def has_prominent_face(key):
    """Optional (Settings, off by default). Needs opencv-python-headless; without it, always False."""
    try:
        import cv2
        g = cv2.imread(str(config.DATA_DIR / "images" / f"{key}.jpg"), cv2.IMREAD_GRAYSCALE)
        h, w = g.shape[:2]
        cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        faces = cascade.detectMultiScale(g, scaleFactor=1.1, minNeighbors=6, minSize=(max(24, w // 14), max(24, h // 14)))
        return any(fw * fh / (w * h) > 0.02 for (_, _, fw, fh) in faces)
    except Exception:
        return False


def from_page(url):
    try:
        status, _, body, final = fetch.get(url)
    except fetch.FetchError as e:
        raise ArticleFailure(str(e)) from None
    if status in (401, 402, 403, 429):
        raise ArticleFailure(f"blocked (HTTP {status})")
    if not 200 <= status < 300:
        raise ArticleFailure(f"HTTP {status}")
    art = parse(decode_file(body), final)
    if art["words"] < 60:
        raise ArticleFailure("too little text")
    return art


def from_feed(item):
    """The article as the feed published it, when the feed carries all of it."""
    text = text_of(item["content"])
    return {"title": item["title"], "html": item["content"], "excerpt": summary(opening(item["content"], 600).replace("\n", " ")),
            "words": len(text.split()), "published": item["published"][:10], "image": item["image"] or None}


def store(url, *, feed="", category="", fallback=None, item=None):
    """Fetch and save one article, or return the saved one. `fallback` is the feed's own title, summary
    and date, used when the publisher blocks us: a short excerpt and a link, never a way past a paywall."""
    url = clean_url(url)
    key = slugify(url)
    old = db.one("SELECT * FROM articles WHERE id=?", key)
    fuller = bool(old and item and item.get("content")) and len(text_of(item["content"]).split()) > old["words"] + 50
    if old and not old["partial"] and not fuller:
        return old
    partial, art = 0, None
    try:
        if item and item.get("content"):
            art = from_feed(item)
        else:
            art = from_page(url)
    except ArticleFailure:
        if not fallback or len((fallback.get("summary") or "").split()) < 12:
            raise
        partial = 1
        s = summary(fallback["summary"], 4, 500)
        art = {"title": fallback["title"], "html": "", "excerpt": s, "words": len(s.split()),
               "published": fallback["published"][:10], "image": None}
    score = save_image(art["image"], key) if art["image"] else 0
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    row = {"id": key, "url": url, "title": art["title"] or (fallback or {}).get("title") or url,
           "domain": domain_of(url), "published": art["published"] or (fallback or {}).get("published", now)[:10],
           "saved": now, "image": 1 if score else 0, "photo": score, "html": art["html"], "excerpt": art["excerpt"],
           "words": art["words"], "partial": partial, "category": category, "feed": feed}
    cols = ",".join(row)
    db.run(f"INSERT OR REPLACE INTO articles({cols}) VALUES({','.join('?' * len(row))})", *row.values())
    return row
