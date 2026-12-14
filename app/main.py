import hmac
import re
import sys
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from .panels import agenda, home, sports
from . import auth, config, db, edition, extract, feeds, fetch, interests, scheduler

if not config.DEV_USER and not (config.TEAM and config.AUD and config.EMAILS and config.PUBLIC_ORIGIN):
    sys.exit("CF_ACCESS_TEAM, CF_ACCESS_AUD, ALLOWED_EMAILS and PUBLIC_ORIGIN are required")  # fail closed
verify = auth.Verifier(config.TEAM, config.AUD, config.EMAILS)


@asynccontextmanager
async def lifespan(app):
    s = None if config.DEV else scheduler.start()
    yield
    if s:
        s.shutdown(wait=False)


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
T = Jinja2Templates(directory="templates")
CSP = ("default-src 'self'; img-src 'self'; style-src 'self'; script-src 'self'; object-src 'none'; base-uri 'none'; "
       "form-action 'self'; frame-ancestors 'none'")
LOGO_CSP = "default-src 'none'; style-src 'unsafe-inline'; sandbox"  # a team logo is a picture, never a page


def nice(d):
    return datetime.strptime(d[:10], "%Y-%m-%d").strftime("%A, %B %-d, %Y")


def short(d):
    try:
        return datetime.strptime(d[:10], "%Y-%m-%d").strftime("%b %-d")
    except (TypeError, ValueError):
        return ""


def local(ts):
    return datetime.fromisoformat(ts).astimezone().strftime("%b %-d, %-I:%M %p") if ts else ""


T.env.filters.update(nice=nice, short=short, local=local)
T.env.globals["by_league"] = sports.by_league


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    if path == "/healthz":
        return PlainTextResponse("ok")
    if path == "/api/summary":  # its own token and nothing else; every other route needs the Access login
        given = request.headers.get("authorization", "")
        ok = bool(config.SUMMARY_TOKEN) and hmac.compare_digest(given.encode(), f"Bearer {config.SUMMARY_TOKEN}".encode())
        if request.method != "GET" or not ok:
            return PlainTextResponse("Forbidden", 403)
    elif not config.DEV_USER:
        try:
            await run_in_threadpool(verify, request.headers.get("cf-access-jwt-assertion"))
        except Exception as e:
            print("denied:", e if isinstance(e, auth.Denied) else type(e).__name__)
            return PlainTextResponse(f"Sign in at {config.PUBLIC_ORIGIN}", 403)
        if request.method not in ("GET", "HEAD") and request.headers.get("origin") != config.PUBLIC_ORIGIN:
            return PlainTextResponse("Wrong origin", 403)
    r = await call_next(request)
    r.headers["Content-Security-Policy"] = LOGO_CSP if path.startswith("/logo/") else CSP
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "no-referrer"
    r.headers.setdefault("Cache-Control", "private, no-store")
    return r


def page(request, name, **ctx):
    return T.TemplateResponse(request, name, {"paper": db.setting("paper_title"), "tagline": db.setting("paper_tagline"), **ctx})


def votes():
    return {v["article_id"]: v["vote"] for v in db.q("SELECT article_id,vote FROM votes")}


@app.get("/")
def front(request: Request):
    e = edition.load()
    return page(request, "front.html", e=e, stale=bool(e) and e["date"] != date.today().isoformat(), votes=votes())


@app.get("/panel/today")
def today_panel(request: Request):
    return page(request, "today.html", h=home.panel(), agenda=agenda.events())


@app.get("/edition/{day}")
def old(request: Request, day: str):
    e = edition.load(day) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) else None
    if not e:
        raise HTTPException(404)
    return page(request, "front.html", e=e, stale=False, archive=True, votes=votes())


@app.get("/a/{aid}")
def reader(request: Request, aid: str):
    a = db.one("SELECT * FROM articles WHERE id=?", aid)
    if not a:
        raise HTTPException(404)
    day = db.one("SELECT date FROM ran WHERE article_id=?", aid)
    e = edition.load(day["date"]) if day else None
    meta = e["arts"].get(aid, {}) if e else {}
    i = e["order"].index(aid) if e and aid in e["order"] else -1
    nxt = e["arts"][e["order"][i + 1]] if e and 0 <= i < len(e["order"]) - 1 else None
    pinned = bool(db.one("SELECT 1 FROM pins WHERE url=?", a["url"]))
    return page(request, "article.html", a={**a, **meta}, minutes=extract.reading_minutes(a["words"]), nxt=nxt,
                day=day["date"] if day else None, pinned=pinned, vote=votes().get(aid, 0))


@app.get("/archive")
def archive(request: Request, q: str = ""):
    q = q.strip()[:80]
    found = []
    if q:
        like = "%" + re.sub(r"([%_\\])", r"\\\1", q) + "%"
        found = db.q("""SELECT a.id,a.title,a.domain,a.published,a.excerpt,r.date FROM articles a JOIN ran r ON r.article_id=a.id
                        WHERE a.title LIKE ? ESCAPE '\\' OR a.html LIKE ? ESCAPE '\\' OR a.excerpt LIKE ? ESCAPE '\\'
                        ORDER BY r.date DESC LIMIT 60""", like, like, like)
    days = db.q("SELECT e.date,e.number,e.mode,(SELECT COUNT(*) FROM ran r JOIN articles a ON a.id=r.article_id WHERE r.date=e.date) n FROM editions e ORDER BY date DESC LIMIT 120")
    return page(request, "archive.html", q=q, found=found, days=days)


@app.get("/add")
def add_page(request: Request, url: str = ""):
    return page(request, "add.html", url=url if url.startswith(("http://", "https://")) else "",
                queue=db.q("SELECT * FROM queue ORDER BY at DESC LIMIT 20"), origin=config.PUBLIC_ORIGIN or str(request.base_url).rstrip("/"))


@app.get("/settings")
def settings_page(request: Request):
    doc = interests.build()
    # Feed addresses are secrets, so only the host goes to the browser.
    fl = [{**{k: f[k] for k in ("id", "title", "category", "kind", "enabled", "errors", "last_error", "last_ok", "favorite")},
           "host": urlsplit(f["url"]).hostname} for f in db.q("SELECT * FROM feeds ORDER BY kind, category, title COLLATE NOCASE")]
    return page(request, "settings.html", s=db.settings(), doc=doc, labels=interests.LABELS, feeds=fl,
                runs=db.q("SELECT * FROM runs ORDER BY id DESC LIMIT 10"))


@app.get("/img/{aid}.jpg")
def img(aid: str):
    p = config.DATA_DIR / "images" / f"{aid}.jpg"
    if not re.fullmatch(r"[0-9a-f]{16}", aid) or not p.exists():
        raise HTTPException(404)
    return FileResponse(p, headers={"Cache-Control": "private, max-age=604800"})


@app.get("/logo/{name}")
def team_logo(name: str):
    m = re.fullmatch(r"[0-9a-f]{16}\.(png|svg)", name)
    p = config.DATA_DIR / "images" / "logos" / name
    if not m or not p.exists():
        raise HTTPException(404)
    return FileResponse(p, media_type="image/svg+xml" if m.group(1) == "svg" else "image/png",
                        headers={"Cache-Control": "private, max-age=2592000"})


# ---- API -------------------------------------------------------------------------------------------

@app.get("/api/summary")
def summary_api():
    e = edition.load()
    if not e:
        return {"date": None, "stories": []}
    st = [e["arts"][i] for i in e["order"][:5]]
    return {"date": e["date"], "number": e["number"], "title": db.setting("paper_title"), "total": len(e["order"]),
            "stories": [{"title": a["title"], "section": a["section"], "path": f"/a/{a['id']}", "minutes": a["minutes"]} for a in st]}


async def body(request):
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415)
    raw = await request.body()
    if len(raw) > 200_000:
        raise HTTPException(413)
    import json
    try:
        d = json.loads(raw)
    except ValueError:
        raise HTTPException(400) from None
    if not isinstance(d, dict):
        raise HTTPException(400)
    return d


@app.post("/api/vote")
async def vote(request: Request):
    d = await body(request)
    a = db.one("SELECT * FROM articles WHERE id=?", str(d.get("id")))
    v = d.get("vote")
    if not a or v not in (-1, 0, 1):
        raise HTTPException(400)
    if v == 0:
        db.run("DELETE FROM votes WHERE article_id=?", a["id"])
    else:
        db.run("INSERT OR REPLACE INTO votes VALUES(?,?,?,?,?,?)", a["id"], v, edition.stamp(), a["feed"], a["category"], "")
    return {"vote": v}


@app.post("/api/pin")
async def pin(request: Request):
    d = await body(request)
    a = db.one("SELECT url FROM articles WHERE id=?", str(d.get("id")))
    if not a:
        raise HTTPException(400)
    if d.get("on"):
        db.run("INSERT OR IGNORE INTO pins VALUES(?,?)", a["url"], edition.stamp())
    else:
        db.run("DELETE FROM pins WHERE url=?", a["url"])
    return {"pinned": bool(d.get("on"))}


@app.post("/api/queue")
async def queue_add(request: Request):
    d = await body(request)
    urls = re.findall(r"https?://[^\s<>\"']+", str(d.get("text", "")))[:20]
    added = 0
    for u in urls:
        try:
            u = extract.clean_url(u)
        except ValueError:
            continue
        added += db.run("INSERT INTO queue(url,at) VALUES(?,?) ON CONFLICT(url) DO UPDATE SET status='waiting',reason=''",
                        u, edition.stamp()).rowcount
    if not added:
        return JSONResponse({"error": "No web address found"}, 400)
    return {"added": added}


@app.post("/api/rebuild")
async def rebuild(request: Request):
    await body(request)
    if edition._busy.locked():
        return JSONResponse({"error": "A build is already running"}, 409)
    scheduler.rebuild_async()
    return {"started": True}


@app.get("/api/run")
def run_state():
    return db.one("SELECT status,log FROM runs ORDER BY id DESC LIMIT 1") or {"status": "none", "log": ""}


def clean_settings(d):
    out = {}
    for k in ("paper_title", "paper_tagline"):
        if k in d:
            out[k] = str(d[k]).strip()[:60] or config.DEFAULTS[k]
    for k, lo, hi in (("stories", 4, 25), ("max_age_days", 1, 30), ("outlet_max", 1, 25), ("favorite_max", 1, 25)):
        if k in d:
            out[k] = max(lo, min(hi, int(d[k])))
    for k in ("avoid_faces",):
        if k in d:
            out[k] = bool(d[k])
    if "weights" in d:
        out["weights"] = {k: max(0, min(100, int(d["weights"].get(k, 0)))) for k in interests.LABELS}
    if "muted" in d:
        out["muted"] = [w.strip()[:60] for w in d["muted"] if w.strip()][:100]
    if "topics" in d:
        out["topics"] = [{"name": t["name"].strip()[:60], "keywords": [k.strip()[:60] for k in t.get("keywords", []) if k.strip()][:30]}
                         for t in d["topics"] if t["name"].strip()][:40]
    return out


@app.put("/api/settings")
async def save_settings(request: Request):
    d = await body(request)
    try:
        for k, v in clean_settings(d).items():
            db.put_setting(k, v)
    except (TypeError, ValueError, KeyError, AttributeError):
        raise HTTPException(400) from None
    return {"saved": True}


@app.post("/api/feeds")
async def feed_add(request: Request):
    d = await body(request)
    kind = d.get("kind") if d.get("kind") in ("rss", "podcast", "brief", "video") else "rss"
    try:
        url = await run_in_threadpool(feeds.youtube_feed, str(d.get("url", "")).strip())
    except (fetch.FetchError, ValueError) as e:
        return JSONResponse({"error": str(e)}, 400)
    if "youtube.com/feeds/" in url:
        kind = "video"
    if not feeds.add_feed(url, str(d.get("title", "")).strip(), category=str(d.get("category", "")).strip()[:40], kind=kind):
        return JSONResponse({"error": "That address isn't new or isn't http(s)"}, 400)
    f = db.one("SELECT * FROM feeds WHERE url=?", url)
    _, err = await run_in_threadpool(feeds.poll_one, f)
    return {"added": True, "warning": err}


@app.put("/api/feeds/{fid}")
async def feed_edit(request: Request, fid: int):
    d = await body(request)
    for k in ("enabled", "favorite"):
        if k in d:
            db.run(f"UPDATE feeds SET {k}=? WHERE id=?", 1 if d[k] else 0, fid)
    return {"saved": True}


@app.delete("/api/feeds/{fid}")
def feed_del(fid: int):
    db.run("DELETE FROM feeds WHERE id=?", fid)
    return {"deleted": True}


@app.post("/api/import/{what}")
async def import_file(what: str, file: UploadFile):
    data = await file.read(30_000_001)
    if len(data) > 30_000_000:
        return JSONResponse({"error": "That file is too large"}, 413)
    try:
        if what == "feeds":
            added, total, _ = feeds.import_opml(data)
            return {"message": f"{total} feeds in the file, {added} new"}
        if what == "overcast":
            added, total, played = feeds.import_opml(data, "podcast")
            top = max(played.values(), default=0)
            interests.put_signals("overcast", [
                {"kind": "podcast", "name": n, "strength": 1 + (4 * c / top if top else 0),
                 "why": f"{c} episodes played" if top else "subscribed"} for n, c in played.items()])
            return {"message": f"{total} podcasts, {added} new" + ("" if top else ". No play history in this file, so all shows count equally")}
    except Exception as e:
        return JSONResponse({"error": str(e) if isinstance(e, ValueError) else "Couldn't read that file"}, 400)
    raise HTTPException(404)


app.mount("/static", StaticFiles(directory="static"), name="static")
