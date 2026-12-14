import json
import socket
import time
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app import auth, config, curate, db, edition, extract, feeds, fetch, interests, main

NOW = datetime.now(timezone.utc)
WORDS = "This sentence has several ordinary words in it. " * 30
PAGE = f"""<html><head><title>T</title><meta property="article:published_time" content="{date.today()}T08:00:00Z"></head>
<body><article><h1>Hello paper</h1><p>{WORDS}</p><p onclick="x()">{WORDS}<a href="javascript:alert(1)">bad</a></p></article><script>evil()</script></body></html>"""


def rss(n=6, host="a.example"):
    items = "".join(f"<item><title>Story {host} {i}</title><link>https://{host}/{i}?utm_source=x</link><description>{WORDS[:200]}</description>"
                    f"<pubDate>{(NOW - timedelta(hours=i + 1)).strftime('%a, %d %b %Y %H:%M:%S GMT')}</pubDate></item>" for i in range(n))
    return f"<rss version='2.0'><channel><title>F</title>{items}</channel></rss>".encode()


@pytest.fixture
def net(monkeypatch):
    def get(url, **k):
        if "fail" in url:
            raise fetch.FetchError("timed out")
        return (200, {}, rss(host=url.split("/")[2]) if url.endswith("/feed") else PAGE.encode(), url)
    monkeypatch.setattr(fetch, "get", get)


def seed():
    for h in ("a.example", "b.example", "c.example", "d.example", "e.example"):
        feeds.add_feed(f"https://{h}/feed", h, category=h[0])


def test_build_by_rules_and_read(net):
    seed()
    assert edition.build() == "ok"
    e = edition.load()
    assert e["mode"] == "rules" and len(e["order"]) == 10
    per = {}
    for a in e["arts"].values():
        per[a["feed"]] = per.get(a["feed"], 0) + 1
    assert max(per.values()) <= 2
    c = TestClient(main.app)
    assert c.get("/").status_code == 200
    r = c.get(f"/a/{e['order'][0]}")
    assert "several ordinary words" in r.text and "javascript:alert" not in r.text and "evil()" not in r.text and "onclick" not in r.text
    for p in ("/archive?q=ordinary", "/settings", "/add", f"/edition/{e['date']}"):
        assert c.get(p).status_code == 200


def test_stories_do_not_repeat_next_day(net, monkeypatch):
    seed()
    edition.build()
    first = set(edition.load()["order"])
    db.run("UPDATE ran SET date='2000-01-01'")
    db.run("UPDATE editions SET date='2000-01-01'")
    edition.build()
    assert not first & set(edition.load()["order"])


def test_failed_build_keeps_old_paper(net, monkeypatch):
    seed()
    edition.build()
    old = edition.load()["order"]
    monkeypatch.setattr(extract, "store", lambda *a, **k: (_ for _ in ()).throw(extract.ArticleFailure("no")))
    assert edition.build() == "failed"
    assert edition.load()["order"] == old and len(db.q("SELECT * FROM ran")) == len(old)


def test_failing_article_replaced_by_next(net):
    feeds.add_feed("https://fail.example/feed", "dead")
    seed()
    db.run("INSERT INTO items(id,feed_id,url,title,summary,published,seen) VALUES('x',2,'https://fail.example/story','Top','s',?,?)", NOW.isoformat(), NOW.isoformat())
    edition.build()
    assert len(edition.load()["order"]) == 10
    assert db.one("SELECT errors FROM feeds WHERE title='dead'")["errors"] == 1


def test_queue_and_age():
    assert edition.too_old("2001-01-01", False, 7) and not edition.too_old("2001-01-01", True, 7)
    assert not edition.too_old(date.today().isoformat(), False, 7)


def test_queued_story_runs_and_failure_is_not_retried(net):
    seed()
    c = TestClient(main.app)
    assert c.post("/api/queue", json={"text": "look https://z.example/mine?utm_source=q and https://fail.example/x"}).json()["added"] == 2
    edition.build()
    assert any(a["url"] == "https://z.example/mine" for a in edition.load()["arts"].values())
    assert db.one("SELECT status,reason FROM queue WHERE url LIKE '%fail%'") == {"status": "failed", "reason": "timed out"}


def test_redistribution():
    w = interests.redistribute({"rss": 25, "overcast": 25, "seerr": 50}, ["seerr"])
    assert w == {"rss": 0.5, "overcast": 0.5, "seerr": 0.0}
    assert set(interests.redistribute({"rss": 1}, ["rss"]).values()) == {0.0}


def test_votes_move_and_fade():
    db.run("INSERT INTO votes VALUES('1',1,?,?,?,'')", NOW.isoformat(), "F", "C")
    db.run("INSERT INTO votes VALUES('2',-1,?,?,?,'')", (NOW - timedelta(days=61)).isoformat(), "Old", "C2")
    s = interests.vote_scores()
    assert s[("feed", "F")] > 0 and ("feed", "Old") not in s


def test_single_word_titles_do_not_match():
    interests.put_signals("overcast", [{"kind": "podcast", "name": "Syntax"}, {"kind": "podcast", "name": "Better Offline"}])
    names = [n for _, _, n in interests.phrases(interests.build())]
    assert names == ["Better Offline"]


OPML = b"""<opml><body><outline text="feeds"><outline type="rss" text="Show A" xmlUrl="https://p.example/SECRETtoken12345678/feed">
<outline type="podcast-episode" played="1" title="e1"/></outline><outline type="rss" text="Show B" xmlUrl="https://q.example/b"/></outline></body></opml>"""


def test_overcast_import_hides_feed_addresses():
    c = TestClient(main.app)
    r = c.post("/api/import/overcast", files={"file": ("o.opml", OPML)})
    assert r.json()["message"].startswith("2 podcasts, 2 new")
    rows = interests.entries("overcast")
    assert rows[0]["name"] == "Show A" and rows[0]["strength"] == 5
    assert "SECRET" not in c.get("/settings").text
    assert c.post("/api/import/overcast", files={"file": ("o", b"<!DOCTYPE x [<!ENTITY a 'b'>]><opml/>")}).status_code == 400


def test_private_episode_links():
    f = "https://p.example/SECRETtoken12345678/feed"
    assert feeds.safe_page("https://p.example/SECRETtoken12345678/ep1", f) == ""
    assert feeds.safe_page("https://p.example/ep.mp3", f) == "" and feeds.safe_page("https://p.example/e?auth=1", f) == ""
    assert feeds.safe_page("https://show.example/ep1", f) == "https://show.example/ep1"


@pytest.mark.parametrize("ip", ["127.0.0.1", "192.168.0.2", "10.0.0.1", "100.100.100.100", "169.254.1.1", "::1", "fd7a::1", "::ffff:192.168.0.1", "0.0.0.0"])
def test_private_addresses_blocked(ip):
    res = lambda *a, **k: [(socket.AF_INET, 0, 0, "", (ip, 443))]
    with pytest.raises(fetch.FetchError):
        fetch.public_ip("x.example", resolve=res)
    with pytest.raises(fetch.FetchError):
        fetch.public_ip(ip)


def test_mixed_dns_answer_blocked():
    res = lambda *a, **k: [(0, 0, 0, "", ("8.8.8.8", 443)), (0, 0, 0, "", ("192.168.0.1", 443))]
    with pytest.raises(fetch.FetchError):
        fetch.public_ip("x.example", resolve=res)


def test_real_fetch_checks_every_redirect(monkeypatch):
    import importlib
    import httpx
    f = importlib.reload(fetch)
    hops = []

    def handler(req):
        hops.append(str(req.url))
        return httpx.Response(302, headers={"location": "file:///etc/passwd"})
    with pytest.raises(f.FetchError):
        f.get("https://x.example/", transport=httpx.MockTransport(handler))
    assert len(hops) == 1
    for bad in ("file:///etc/passwd", "ftp://x/", "https://u:p@x.example/"):
        with pytest.raises(f.FetchError):
            f.get(bad, transport=httpx.MockTransport(handler))


def test_jwt():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = {**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key())), "kid": "k", "alg": "RS256"}
    v = auth.Verifier("team", "aud", ["me@x.example"], fetch=lambda: {"keys": [jwk]})
    good = {"iss": "https://team.cloudflareaccess.com", "aud": ["aud"], "email": "Me@x.example", "exp": time.time() + 60}
    sign = lambda p, k=key, kid="k": jwt.encode(p, k, algorithm="RS256", headers={"kid": kid})
    assert v(sign(good)) == "me@x.example"
    noexp = {k: x for k, x in good.items() if k != "exp"}
    for bad in (sign({**good, "aud": ["no"]}), sign({**good, "iss": "https://evil"}), sign({**good, "exp": time.time() - 5}),
                sign({**good, "email": "you@x.example"}), sign(noexp), sign(good, other), sign(good, kid="zz"), "", None, "a.b.c",
                jwt.encode(good, None, algorithm="none", headers={"kid": "k"})):
        with pytest.raises(auth.Denied):
            v(bad)


def test_everything_but_summary_needs_login(monkeypatch):
    monkeypatch.setattr(config, "DEV_USER", None)
    monkeypatch.setattr(config, "SUMMARY_TOKEN", "tok")
    c = TestClient(main.app)
    for p in ("/", "/settings", "/archive", "/static/app.js", "/api/run", "/img/0000000000000000.jpg"):
        assert c.get(p, headers={"Authorization": "Bearer tok"}).status_code == 403
    assert c.get("/api/summary").status_code == 403
    assert c.get("/api/summary", headers={"Authorization": "Bearer no"}).status_code == 403
    assert c.get("/api/summary", headers={"Authorization": "Bearer tok"}).status_code == 200
    monkeypatch.setattr(config, "SUMMARY_TOKEN", "")
    assert c.get("/api/summary", headers={"Authorization": "Bearer "}).status_code == 403


def test_writes_need_our_origin(monkeypatch):
    monkeypatch.setattr(config, "DEV_USER", None)
    monkeypatch.setattr(config, "PUBLIC_ORIGIN", "https://n.example")
    monkeypatch.setattr(main, "verify", lambda t: "me")
    c = TestClient(main.app)
    assert c.post("/api/rebuild", json={}, headers={"Origin": "https://evil.example"}).status_code == 403
    assert c.put("/api/settings", json={"stories": 12}, headers={"Origin": "https://n.example"}).status_code == 200
    assert db.setting("stories") == 12


def test_paywalled_story_becomes_excerpt(monkeypatch):
    monkeypatch.setattr(fetch, "get", lambda *a, **k: (403, {}, b"", a[0]))
    fb = {"title": "Head", "summary": "One two three four five six seven eight nine ten eleven twelve thirteen.", "published": NOW.isoformat()}
    a = extract.store("https://pay.example/x", fallback=fb)
    assert a["partial"] == 1 and a["html"] == ""
    with pytest.raises(extract.ArticleFailure):
        extract.store("https://pay.example/y")


def test_deals_and_videos_rank_low():
    feeds.add_feed("https://a.example/feed", "A")
    long = "ordinary words " * 10
    for i, (u, t) in enumerate([("https://a.example/1", "The lamp is 40% off today"), ("https://www.youtube.com/watch?v=1", "A video"), ("https://a.example/2", "A real story")]):
        db.run("INSERT INTO items(id,feed_id,url,title,summary,published,seen) VALUES(?,1,?,?,?,?,?)", str(i), u, t, long, NOW.isoformat(), NOW.isoformat())
    assert [c["title"] for c in curate.candidates(interests.build())][0] == "A real story"


def test_rules_give_a_spread():
    c = [{"id": f"{k}{i}", "feed": f"{k}{i}", "category": k, "source": "rss", "score": 1 - i / 100, "why": ""} for k in "abcde" for i in range(8)]
    got = curate.by_rules(c, {"weights": {"rss": 1.0}}, 10)[:10]
    assert sorted(x["cand"]["category"] for x in got) == sorted("abcde" * 2)


def test_opening_skips_bylines_and_notices():
    h = "<h1>Head</h1><p>By Someone</p><p>When you purchase through links on our site, we may earn an affiliate commission for it.</p><p>The first real paragraph has more than a dozen ordinary words in it, honestly.</p>"
    assert extract.opening(h, 500).startswith("The first real paragraph")


def full_rss(url, words=200):
    d = NOW.strftime("%a, %d %b %Y %H:%M:%S GMT")
    return (f"<rss version='2.0' xmlns:content='http://purl.org/rss/1.0/modules/content/'><channel><title>F</title><item><title>Members only</title>"
            f"<link>{url}</link><description>short</description><pubDate>{d}</pubDate><content:encoded><![CDATA[<p>{'plain words ' * (words // 2)}.</p>"
            f"<script>evil()</script><img src='https://i.example/p.jpg' onerror='x()'>]]></content:encoded></item></channel></rss>").encode()


def test_full_text_feed_never_fetches_the_page(monkeypatch):
    asked = []

    def get(url, **k):
        asked.append(url)
        if url.endswith("/rss"):
            return 200, {}, full_rss("https://pay.example/story"), url
        raise fetch.FetchError("paywall")
    monkeypatch.setattr(fetch, "get", get)
    feeds.add_feed("https://pay.example/rss", "Pay: Full", favorite=1)
    feeds.add_feed("https://pay.example/tech/rss", "Pay: Tech", favorite=1, rank=1)
    feeds.poll_all()
    c = curate.candidates(interests.build())
    assert len(c) == 1 and c[0]["feed"] == "Pay: Tech" and c[0]["outlet"] == "pay.example"
    a = extract.store(c[0]["url"], feed=c[0]["feed"], item=c[0])
    assert a["words"] >= 200 and not a["partial"] and "evil" not in a["html"] and "<img" not in a["html"]
    assert "https://pay.example/story" not in asked and "https://i.example/p.jpg" in asked


def test_sibling_feeds_count_as_one_outlet():
    c = [{"id": str(i), "feed": f"V{i}", "outlet": "v.example", "favorite": 1, "category": f"c{i}", "source": "rss", "score": 1, "why": ""} for i in range(9)]
    c += [{"id": f"o{i}", "feed": f"o{i}", "outlet": f"o{i}", "favorite": 0, "category": f"d{i}", "source": "rss", "score": .5, "why": ""} for i in range(9)]
    got = curate.by_rules(c, {"weights": {"rss": 1.0}}, 10)[:10]
    assert sum(x["cand"]["outlet"] == "v.example" for x in got) == 3
    db.put_setting("favorite_max", 8)
    got = curate.by_rules(c, {"weights": {"rss": 1.0}}, 16)[:16]
    assert sum(x["cand"]["outlet"] == "v.example" for x in got) == 8


def test_front_page_mixes_outlets():
    st = [{"id": str(i), "image": 1, "photo": 90, "domain": d, "section": "S", "title": f"title{i}"} for i, d in enumerate("vvvab")]
    lay = edition.arrange(st, False)
    assert lay["lead"] == "0" and lay["second"] == ["3", "4"]
    assert sorted([lay["lead"], *lay["second"], *[i for s in lay["sections"] for i in s["ids"]]]) == list("01234")


def test_youtube_channel(monkeypatch):
    cid = "UC" + "a" * 22
    monkeypatch.setattr(fetch, "get", lambda u, **k: (200, {}, f'x"externalId":"{cid}"'.encode(), u))
    want = f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}"
    assert feeds.youtube_feed("https://www.youtube.com/@Show") == want == feeds.youtube_feed(want)
    assert feeds.youtube_feed("https://a.example/feed") == "https://a.example/feed"
    monkeypatch.setattr(fetch, "get", lambda u, **k: (200, {}, b"", u))
    with pytest.raises(fetch.FetchError):
        feeds.youtube_feed("https://www.youtube.com/@Nope")


def test_videos_skip_shorts_and_show_once(monkeypatch):
    feeds.add_feed("https://www.youtube.com/feeds/videos.xml?channel_id=x", "V", kind="video")
    f = db.one("SELECT * FROM feeds")
    item = lambda n, p: f"<entry><id>{n}</id><title>T{n}</title><link rel='alternate' href='https://www.youtube.com/{p}'/><published>{NOW.isoformat()}</published></entry>"
    xml = "<feed xmlns='http://www.w3.org/2005/Atom'><title>V</title>" + item(1, "watch?v=a") + item(2, "shorts/b") + item(3, "watch?v=c") + item(4, "watch?v=d") + "</feed>"
    monkeypatch.setattr(fetch, "get", lambda u, **k: (200, {}, xml.encode(), u))
    feeds.poll_one(f)
    got = edition.videos(7)
    assert len(got) == 2 and not any("shorts" in v["url"] for v in got)
    assert curate.candidates(interests.build()) == []
    for v in got:
        db.run("INSERT INTO ran VALUES(?,'2000-01-01')", v["id"])
    assert [v["url"][-1] for v in edition.videos(7)] not in ([v["url"][-1] for v in got],) and len(edition.videos(7)) == 1


def test_muting_is_headlines_and_source_summaries(net):
    db.put_setting("muted", ["zebra"])
    for n, kind in ((1, "rss"), (2, "brief"), (3, "video")):
        feeds.add_feed(f"https://{n}.example/feed", str(n), kind=kind)
        for i, (t, summ, body) in enumerate((("Zebra news", "", ""), ("Fine", "some ordinary words about a zebra here", ""),
                                             ("Clean", "some ordinary words that make a good summary", "<p>a zebra deep inside</p>"))):
            db.run("INSERT INTO items(id,feed_id,url,title,summary,published,seen,content) VALUES(?,?,?,?,?,?,?,?)",
                   f"{n}{i}", n, f"https://{n}.example/{i}", t, summ, NOW.isoformat(), NOW.isoformat(), body)
    assert [c["title"] for c in curate.candidates(interests.build())] == ["Clean"]
    assert [b["title"] for b in edition.briefs()] == ["Clean"]
    assert [v["title"] for v in edition.videos(7)] == ["Clean"]


def test_muted_word_only_in_full_text_still_runs(net):
    seed()
    feeds.poll_all()
    db.run("UPDATE items SET summary='a clean summary with enough words to be used here'")
    db.put_setting("muted", ["several ordinary"])
    edition.build(poll=False)
    assert len(edition.load()["order"]) == 10


def test_publisher_summary():
    good = "A tidy one-sentence summary written by the publisher for readers."
    assert extract.publisher_summary(good) == good
    for bad in ("Too short", good + " Continue reading…", good[:-1] + "...", "word " * 80):
        assert extract.publisher_summary(bad) == ""


def test_new_in_jellyfin(monkeypatch):
    import httpx
    from app.panels import library
    monkeypatch.delenv("SEERR_URL", raising=False)
    with pytest.raises(library.Off):
        library.recent()
    monkeypatch.setenv("SEERR_URL", "http://seerr")
    monkeypatch.setenv("SEERR_KEY", "k")
    saved = []
    monkeypatch.setattr(extract, "save_image", lambda u, k: saved.append(u) or 50)
    ago = lambda d: (NOW - timedelta(days=d)).isoformat().replace("+00:00", "Z")

    def handler(req):
        assert req.method == "GET" and req.headers["x-api-key"] == "k"
        p = req.url.path
        if p.endswith("/media"):
            return httpx.Response(200, json={"results": [
                {"mediaType": "tv", "tmdbId": 1, "status": 4, "mediaAddedAt": ago(1)}, {"mediaType": "movie", "tmdbId": 404, "status": 5, "mediaAddedAt": ago(2)},
                {"mediaType": "movie", "tmdbId": 2, "status": 5, "mediaAddedAt": ago(3)}, {"mediaType": "movie", "tmdbId": 3, "status": 5, "mediaAddedAt": ago(30)}]})
        if p.endswith("/404"):
            return httpx.Response(500)
        tv = "/tv/" in p
        return httpx.Response(200, json={"name": "Show" if tv else None, "title": None if tv else "Film", "overview": "Good.", "releaseDate": "2026-01-01",
                                         "posterPath": "/ab.jpg" if tv else "/../evil", "mediaInfo": {"mediaUrl": "https://j.example/x" if tv else "javascript:x"}})
    got = library.recent(client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert [(m["title"], m["kind"], m["partial"], m["url"], m["image"]) for m in got] == [("Show", "Show", True, "https://j.example/x", True), ("Film", "Movie", False, "", False)]
    assert saved == ["https://image.tmdb.org/t/p/w342/ab.jpg"]


def test_same_event_runs_once():
    a, b = "Government malware app was on App Store for six months", "Government Malware Was Just Sitting on the Apple App Store for Months"
    assert curate.same_event(curate.words(a), curate.words(b))
    assert not curate.same_event(curate.words("Apple Music Replay 2026 arrives"), curate.words("Apple announces five new products"))


def test_no_ai_anywhere():
    import pathlib
    for f in [*pathlib.Path("app").rglob("*.py"), pathlib.Path("requirements.txt"), *pathlib.Path("templates").glob("*")]:
        assert not any(w in f.read_text().lower() for w in ("anthropic", "openai", "claude"))


def test_podcast_names():
    from app import podterms
    for i, (feed, text) in enumerate([("One", "This week we discuss what Nvidia did and how Jensen Huang reacted to the check."),
                                      ("Two", "It was a big week for Nvidia and for Jensen Huang, plus Monday news."), ("Three", "We talk about Nvidia on Monday.")], 1):
        feeds.add_feed(f"https://{i}.example/p", feed, kind="podcast")
        db.run("INSERT INTO items(id,feed_id,url,title,summary,published,seen) VALUES(?,?,'','Ep',?,?,?)", str(i), i, text, NOW.isoformat(), NOW.isoformat())
    assert podterms.terms() == [("Nvidia", 3), ("Jensen Huang", 2)]
    db.put_setting("muted", ["nvidia"])
    assert [e["name"] for e in interests.build()["inputs"]["overcast"]] == ["Jensen Huang"]


def test_jellyfin_leaves_out_watched_and_started(monkeypatch):
    import httpx
    from app.panels import library
    for k, v in (("SEERR_URL", "http://seerr"), ("SEERR_KEY", "sk"), ("JELLYFIN_URL", "http://jf"), ("JELLYFIN_KEY", "jk"), ("JELLYFIN_USER", "Me")):
        monkeypatch.setenv(k, v)
    ids = {n: str(i) * 32 for i, n in enumerate(("watched", "halfway", "fresh", "show_started", "show_resumable", "show_new"), 1)}
    down = []

    def handler(req):
        assert req.method == "GET"
        p, q = req.url.path, req.url.params
        if req.url.host == "jf":
            assert "jk" in req.headers["authorization"] and "x-api-key" not in req.headers
            if down:
                return httpx.Response(500)
            if p == "/Users":
                return httpx.Response(200, json=[{"Name": "Other", "Id": "o"}, {"Name": "me", "Id": "u"}])
            assert q["userId"] == "u"
            name = next(n for n, i in ids.items() if i in (q.get("ids"), q.get("parentId")))
            if "parentId" in q:
                hit = (name, q["filters"]) in (("show_started", "IsPlayed"), ("show_resumable", "IsResumable"))
                return httpx.Response(200, json={"TotalRecordCount": int(hit)})
            return httpx.Response(200, json={"Items": [{"UserData": {"Played": name == "watched", "PlaybackPositionTicks": 5 if name == "halfway" else 0}}]})
        assert req.headers["x-api-key"] == "sk" and "authorization" not in req.headers
        if p.endswith("/media"):
            return httpx.Response(200, json={"results": [{"mediaType": "tv" if n.startswith("show") else "movie", "tmdbId": i, "status": 5, "jellyfinMediaId": ids[n],
                                                          "mediaAddedAt": NOW.isoformat()} for i, n in enumerate(ids)]})
        return httpx.Response(200, json={"title": list(ids)[int(p.split("/")[-1])], "overview": ""})
    go = lambda logs: [m["title"] for m in library.recent(client=httpx.Client(transport=httpx.MockTransport(handler)), log=logs.append)]
    logs = []
    assert go(logs) == ["fresh", "show_new"] and not logs
    down.append(1)
    assert len(go(logs)) == 6 and "couldn't check what you've watched" in logs[0]
    monkeypatch.setenv("JELLYFIN_KEY", "")
    assert len(go([])) == 6


def test_requesters():
    from app.panels import library
    r = lambda n, s=5, at="1": {"status": s, "createdAt": at, "requestedBy": {"displayName": n}}
    assert library.requesters({"requests": [r("b", at="2"), r("a"), r("a", at="3"), r("no", s=3), {"requestedBy": None}]}) == ["a", "b"]
    assert library.requesters(None) == library.requesters({}) == []


def ha_client(handler):
    import httpx
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_home_panel(monkeypatch):
    import httpx
    from app.panels import home
    monkeypatch.setenv("HA_URL", "http://ha")
    monkeypatch.setenv("HA_TOKEN", "t")
    monkeypatch.setenv("HA_SCREEN", "calendar.off=, calendar.nhl=Movie, light.x=bad")
    home._cache.update(at=0, data=None)
    posts = []

    def handler(req):
        assert req.headers["authorization"] == "Bearer t"
        p = req.url.path
        if req.method == "POST":
            posts.append(p)
            if "weather" in p:
                return httpx.Response(200, json={"service_response": {"weather.home": {"forecast": [{"condition": "rainy", "datetime": NOW.isoformat(), "temperature": 67, "templow": 60, "precipitation": 0.33}]}}})
            return httpx.Response(200, json={"service_response": {"todo.maintenance": {"items": [{"summary": "Old", "due": "2020-01-01"}, {"summary": "Far", "due": "2999-01-01"}]}}})
        eid = p.split("/")[-1]
        if "/calendars/" in p:
            return httpx.Response(200, json=[{"summary": "Race", "start": {"date": date.today().isoformat()}}])
        if eid == "weather.home":
            return httpx.Response(200, json={"state": "rainy", "attributes": {"temperature": 67, "temperature_unit": "°F", "precipitation_unit": "in"}})
        if eid == "calendar.nhl":
            return httpx.Response(200, json={"state": "off", "attributes": {}})
        if eid.startswith("calendar"):
            return httpx.Response(200, json={"state": "unavailable", "attributes": {}})
        if "in_transit" in eid:
            return httpx.Response(404)
        return httpx.Response(200, json={"state": "2", "attributes": {}})
    h = home.panel(client=ha_client(handler))
    assert h["weather"]["days"][0]["rain"] == "0.33 in" and h["packages"] == {"delivered": 2, "pieces of mail": 2}
    assert [c["title"] for c in h["chores"]] == ["Old"] and h["chores"][0]["late"]
    assert [(s["what"], s["title"]) for s in h["screen"]] == [("Movie", "Race")] and "sports" not in h
    assert set(posts) == {"/api/services/weather/get_forecasts", "/api/services/todo/get_items"}
    r = TestClient(main.app).get("/panel/today")
    assert "0.33 in of rain" in r.text and "2 packages delivered, 2 pieces of mail" in r.text
    with pytest.raises(ValueError):
        home.HA(None).lookup("light", "turn_on", "light.x")
    home._cache.update(at=0, data=None)
    assert home.panel(client=ha_client(lambda r: httpx.Response(500)))["weather"] is None
    home._cache.update(at=0, data=None)


def test_agenda(tmp_path, monkeypatch):
    from app.panels import agenda
    d = date.today().strftime("%Y%m%d")
    ics = f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:x\r\nBEGIN:VEVENT\r\nUID:1\r\nDTSTART;VALUE=DATE:20200101\r\nRRULE:FREQ=DAILY\r\nSUMMARY:Every day\r\nEND:VEVENT\r\nBEGIN:VEVENT\r\nUID:2\r\nDTSTART;VALUE=DATE:{d}\r\nSTATUS:CANCELLED\r\nSUMMARY:Off\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    monkeypatch.setattr(fetch, "get", lambda u, **k: (200, {}, ics.encode(), u))
    (tmp_path / "start.json").write_text(json.dumps({"calendars": [{"name": "Me", "url": "https://c.example/SECRET"}, {"name": "Other", "url": "https://c.example/other"}]}))
    monkeypatch.setenv("START_PAGE_DATA", str(tmp_path))
    monkeypatch.setenv("AGENDA_SKIP", "other, x")
    agenda._cache.clear()
    got = agenda.events()
    assert [(e["day"], e["title"], e["time"]) for e in got] == [("Today", "Every day", "All day"), ("Tomorrow", "Every day", "All day")]
    assert "SECRET" not in TestClient(main.app).get("/panel/today").text


def test_podcast_list_skips_what_is_in_watch():
    for i, (show, title) in enumerate((("Vergecast", "The best and worst of tech in 2026"), ("ATP", "Another episode"), ("ATP", "Older one")), 1):
        feeds.add_feed(f"https://{show}.example/p", show, kind="podcast")
        db.run("INSERT INTO items(id,feed_id,url,title,summary,published,seen) VALUES(?,(SELECT id FROM feeds WHERE title=?),'',?,'',?,?)", str(i), show, title, NOW.isoformat(), NOW.isoformat())
    got = edition.podcasts([{"title": "The best and worst of tech in 2026 | The Vergecast"}])
    assert len(got) == 1 and got[0]["feed"] == "ATP"


def test_top_stories_have_different_subjects():
    t = ["OpenAI countersues Apple", "Anthropic pauses model release", "Anthropic is delaying Claude", "Qatar Grand Prix report"]
    st = [{"id": str(i), "image": 1, "photo": 90, "domain": f"d{i}", "section": "S", "title": x} for i, x in enumerate(t)]
    assert edition.arrange(st, False)["second"] == ["1", "3"]
    assert edition.arrange(st[:3], False)["second"] == ["1"]  # better one than a repeat


def test_sports(monkeypatch):
    from datetime import timedelta as td
    from app.panels import sports
    now = datetime.now().astimezone()
    iso = lambda d: (now + d).isoformat()
    z = lambda d: (now + d).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    team = lambda ab, n, **k: {"abbrev": ab, "commonName": {"default": n}, **k}
    ht = lambda gid, home, away, hg, vg, st, d, long="Final": {"HomeID": home[0], "HomeNickname": home[1], "HomeCity": home[1], "VisitorID": away[0],
                                                               "VisitorNickname": away[1], "VisitorCity": away[1], "HomeGoals": hg, "VisitorGoals": vg,
                                                               "GameStatus": st, "GameStatusStringLong": long, "GameDateISO8601": iso(d)}
    standings = [{"sections": [{"headers": {"name": {"properties": {"title": "Pacific Division"}}},
                                "data": [{"row": {"name": "Reign", "games_played": "3", "points": 4}, "prop": {"name": {"teamLink": "403"}}}]},
                               {"headers": {"name": {"properties": {"title": "North Division"}}},
                                "data": [{"row": {"name": "Marlies", "games_played": "3", "points": 6}, "prop": {"name": {"teamLink": "335"}}}]}]}]
    pages = {
        "statviewfeed": "(" + json.dumps(standings) + ")",
        "/club-schedule-season/LAK/now": {"games": [
            {"startTimeUTC": z(td(hours=-10)), "gameState": "OFF", "awayTeam": team("LAK", "Kings", score=4), "homeTeam": team("ANA", "Ducks", score=3),
             "gameOutcome": {"lastPeriodType": "OT"}},
            {"startTimeUTC": z(td(days=-9)), "gameState": "OFF", "awayTeam": team("LAK", "Kings", score=1), "homeTeam": team("SJS", "Sharks", score=2)},
            {"startTimeUTC": z(td(days=2)), "gameState": "FUT", "awayTeam": team("DET", "Red Wings"), "homeTeam": team("LAK", "Kings")},
            {"startTimeUTC": z(td(days=20)), "gameState": "FUT", "awayTeam": team("DET", "Red Wings"), "homeTeam": team("LAK", "Kings")}]},
        "/standings/now": {"standings": [{"teamAbbrev": {"default": a}, "teamCommonName": {"default": n}, "divisionName": dv, "divisionSequence": q,
                                          "gamesPlayed": 30, "points": p} for a, n, dv, q, p in (("ANA", "Ducks", "Pacific", 1, 40), ("LAK", "Kings", "Pacific", 2, 30),
                                                                                                   ("BOS", "Bruins", "Atlantic", 1, 50))]},
        "client_code=ahl": {"SiteKit": {"Parameters": {"season_id": "94", "league_id": "4"}, "Scorebar": [
            ht(1, ("412", "Roadrunners"), ("403", "Reign"), "2", "5", "4", td(hours=-12)),
            ht(2, ("1", "Moose"), ("2", "Wild"), "2", "1", "4", td(hours=-12)),
            ht(3, ("437", "Silver Knights"), ("403", "Reign"), "0", "0", "1", td(days=1))]}},
        "f1/current.json": {"MRData": {"RaceTable": {"Races": [{"raceName": "Test Grand Prix", "date": z(td(days=3))[:10], "time": "13:00:00Z",
                                                                  "Qualifying": {"date": z(td(days=2))[:10], "time": "14:00:00Z"}}]}}},
        "f1/current/last/results.json": {"MRData": {"RaceTable": {"Races": [{"raceName": "Old GP", "date": z(td(days=-40))[:10], "Results": []}]}}},
        "driverStandings": {"MRData": {"StandingsTable": {"StandingsLists": [{"DriverStandings": [{"points": "10.5", "Driver": {"familyName": "Fast"}}]}]}}},
    }

    def get(url, **k):
        if "pwhl" in url or "racing/irl" in url:
            raise fetch.FetchError("timed out")
        body = next(v for key, v in pages.items() if key in url)
        return 200, {}, (body if isinstance(body, str) else json.dumps(body)).encode(), url
    monkeypatch.setattr(fetch, "get", get)
    for k, v in (("SPORTS_NHL", "lak"), ("SPORTS_AHL", "403"), ("SPORTS_PWHL", "all"), ("SPORTS_F1", "1"), ("SPORTS_INDYCAR", "1")):
        monkeypatch.setenv(k, v)
    logs = []
    got = sports.build(logs.append)
    assert sorted(logs) == ["Sports: IndyCar didn't answer (FetchError)", "Sports: PWHL didn't answer (FetchError)"]
    res = {r["league"]: r for r in got["results"]}
    assert set(res) == {"NHL", "AHL"}  # the old Kings game and the other AHL teams stay out
    assert [(t["name"], t["score"], t["won"]) for t in res["NHL"]["teams"]] == [("Kings", 4, True), ("Ducks", 3, False)] and res["NHL"]["note"] == "OT"
    assert [t["name"] for t in res["AHL"]["teams"] if t["won"]] == ["Reign"] and res["AHL"]["note"] == ""
    assert {u["title"] for u in got["upcoming"]} == {"Reign at Silver Knights", "Red Wings at Kings", "Test GP: Qualifying", "Test GP: Race"}
    assert [u["t"] for u in got["upcoming"]] == sorted(u["t"] for u in got["upcoming"]) and got["upcoming"][0]["day"] == "Tomorrow"
    assert [lg for lg, _ in sports.by_league(got["upcoming"], "what")] == ["NHL", "AHL", "F1"]
    assert [lg for lg, rows in sports.by_league(got["results"], "league")] == ["NHL", "AHL"] and res["NHL"]["when"] in ("Today", "Last night")
    tables = {(t["league"], t["name"]): t for t in got["standings"]}
    assert set(tables) == {("NHL", "Pacific Division"), ("AHL", "Pacific Division"), ("F1", "Drivers")}  # only the Reign's division
    assert [r["team"] for r in tables[("NHL", "Pacific Division")]["rows"] if r["me"]] == ["Kings"]
    assert tables[("AHL", "Pacific Division")]["rows"][0]["me"] and tables[("F1", "Drivers")]["rows"][0]["vals"] == [10]

    for k in ("SPORTS_NHL", "SPORTS_AHL", "SPORTS_PWHL", "SPORTS_F1", "SPORTS_INDYCAR"):
        monkeypatch.delenv(k)
    assert sports.build() == {"results": [], "upcoming": [], "standings": []}


def test_sports_stories_move_to_their_section(monkeypatch):
    from app.panels import sports
    secs = [{"name": "Tech", "stories": [{"id": "1"}]}, {"name": "Formula1", "stories": [{"id": "2"}, {"id": "3"}]}]
    monkeypatch.setenv("SPORTS_CATEGORIES", "")
    assert sports.headlines_split(secs) == ([secs[0]], [{"id": "2"}, {"id": "3"}])
    monkeypatch.setenv("SPORTS_CATEGORIES", "hockey")
    assert sports.headlines_split(secs) == (secs, [])


def test_team_logos(monkeypatch):
    import io
    from PIL import Image
    from app.panels import sports
    svg = (b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:x="http://www.w3.org/1999/xlink" onload="alert(1)"><script>alert(1)</script>'
           b'<path fill="#000" d="M0 0h1v1z" onclick="x()"/><use x:href="https://evil.example/a.svg#b"/><use x:href="#p"/>'
           b'<rect style="fill:url(https://evil.example/)" fill="url(#g)"/><foreignObject><p xmlns="http://www.w3.org/1999/xhtml">hi</p></foreignObject></svg>')
    out = sports.clean_svg(svg).decode()
    assert "script" not in out and "onload" not in out and "onclick" not in out and "evil" not in out and "foreignObject" not in out
    assert 'href="#p"' in out and 'fill="url(#g)"' in out and "<path" in out
    with pytest.raises(Exception):
        sports.clean_svg(b"<html><script>x</script></html>")

    buf = io.BytesIO()
    Image.new("RGBA", (200, 200), (255, 0, 0, 0)).save(buf, "PNG")
    calls = []

    def get(url, **k):
        calls.append(url)
        return 200, {}, (svg if url.endswith(".svg") else buf.getvalue()), url
    monkeypatch.setattr(fetch, "get", get)
    sports._logos.clear()
    assert sports.logo("https://evil.example/x.png") is None and not calls  # only the leagues' image hosts
    lg = sports.logo("https://assets.nhle.com/logos/nhl/svg/LAK_light.svg", "https://assets.nhle.com/logos/nhl/svg/LAK_dark.svg")
    png = sports.logo("https://assets.leaguestat.com/ahl/logos/50x50/403.png")
    assert lg["light"].endswith(".svg") and lg["dark"].endswith(".svg") and png["light"].endswith(".png") and png["dark"] is None
    sports._logos.clear()
    sports.logo("https://assets.leaguestat.com/ahl/logos/50x50/403.png")
    assert len(calls) == 3  # kept on disk, not fetched again
    f1 = sports.constructor_logo([{"constructorId": "mclaren"}, {"constructorId": "red_bull"}], "2026")
    assert f1["light"].endswith(".png") and f1["dark"] and calls[-2:] == [
        "https://media.formula1.com/image/upload/c_lfill,w_96/q_auto/v1740000001/common/f1/2026/redbullracing/2026redbullracinglogo.webp",
        "https://media.formula1.com/image/upload/c_lfill,w_96/q_auto/v1740000001/common/f1/2026/redbullracing/2026redbullracinglogowhite.webp"]
    assert sports.constructor_logo([], "2026") is None

    c = TestClient(main.app)
    r = c.get(f"/logo/{lg['light']}")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml") and "sandbox" in r.headers["content-security-policy"]
    r = c.get(f"/logo/{png['light']}")
    assert r.headers["content-type"] == "image/png" and Image.open(io.BytesIO(r.content)).size == (96, 96)
    assert c.get("/logo/../db.png").status_code == 404 and c.get("/logo/0123456789abcdef.svg").status_code == 404
    assert "sandbox" not in c.get("/").headers["content-security-policy"]
