"""Scores, the week ahead and standings, read from the leagues' own public JSON. Built with each edition.

Turned on per league from the environment:
  SPORTS_NHL=LAK            one team, by NHL abbreviation
  SPORTS_AHL=403            one team, by HockeyTech team id (403 = Ontario Reign); "all" for the whole league
  SPORTS_PWHL=all           the same, for the PWHL
  SPORTS_F1=1, SPORTS_INDYCAR=1
Every league is fetched on its own: one that fails or is in its off-season is simply left out."""
import hashlib
import io
import json
import os
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

from lxml import etree
from PIL import Image

from .. import config, fetch
from .home import day_name

NHL = "https://api-web.nhle.com/v1"
HOCKEYTECH = "https://lscluster.hockeytech.com/feed/index.php"
# The public keys the leagues' own websites use for their schedule and stats pages.
LEAGUES = {"AHL": {"client_code": "ahl", "key": "50c2cd9b5e18e390", "name": "Nickname", "per": 4},
           "PWHL": {"client_code": "pwhl", "key": "694cfeed58c932ee", "name": "City", "per": 6}}
F1 = "https://api.jolpi.ca/ergast/f1/current"
INDYCAR = "https://site.api.espn.com/apis"
SESSIONS = (("FirstPractice", "Practice 1"), ("SecondPractice", "Practice 2"), ("ThirdPractice", "Practice 3"),
            ("SprintQualifying", "Sprint qualifying"), ("SprintShootout", "Sprint qualifying"), ("Sprint", "Sprint"),
            ("Qualifying", "Qualifying"))


def get_json(url):
    status, _, body, _ = fetch.get(url, limit=4_000_000, timeout=15, deadline=30, headers={"Accept": "application/json"})
    if status != 200:
        raise fetch.FetchError(f"status {status}")
    text = body.decode("utf-8").strip()
    if text.startswith("(") and text.endswith(")"):  # HockeyTech's stats feed comes wrapped for JSONP
        text = text[1:-1]
    return json.loads(text)


# Team logos: fetched once from the leagues' image hosts, kept with the other images and served from /logo/.

LOGO_HOSTS = {"assets.nhle.com", "assets.leaguestat.com", "media.formula1.com"}
SVG_NS = "http://www.w3.org/2000/svg"
SVG_TAGS = {"svg", "g", "path", "polygon", "polyline", "rect", "circle", "ellipse", "line", "defs", "linearGradient",
            "radialGradient", "stop", "clipPath", "mask", "use", "title", "desc"}
_logos = {}


def clean_svg(data):
    """Only shapes survive: no scripts, styles, foreign content, event handlers or links outside the file."""
    root = etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True, remove_comments=True, remove_pis=True))
    if root.tag != f"{{{SVG_NS}}}svg":
        raise ValueError("not an svg")
    for el in list(root.iter()):
        if el is not root and (not isinstance(el.tag, str) or etree.QName(el).namespace != SVG_NS or etree.QName(el).localname not in SVG_TAGS):
            el.getparent().remove(el)
            continue
        for k, v in list(el.attrib.items()):
            name = etree.QName(k).localname.lower()
            outside = "url(" in v.replace("url(#", "") or (name == "href" and not v.startswith("#"))
            if name.startswith("on") or name == "style" or outside:
                del el.attrib[k]
    return etree.tostring(root)


def logo_file(url):
    """The cached file name for one logo, fetching it the first time. None when it can't be had."""
    if not url or urlsplit(url).hostname not in LOGO_HOSTS or urlsplit(url).scheme != "https":
        return None
    if url in _logos:
        return _logos[url]
    ext = "svg" if urlsplit(url).path.endswith(".svg") else "png"
    name = f"{hashlib.sha256(url.encode()).hexdigest()[:16]}.{ext}"
    path = config.DATA_DIR / "images" / "logos" / name
    try:
        if not path.exists():
            status, _, data, _ = fetch.get(url, limit=1_000_000, timeout=10, deadline=20)
            if status != 200:
                raise fetch.FetchError(f"status {status}")
            if ext == "svg":
                out = clean_svg(data)
            else:
                im = Image.open(io.BytesIO(data))
                im.load()
                im = im.convert("RGBA")
                im.thumbnail((96, 96))
                buf = io.BytesIO()
                im.save(buf, "PNG", optimize=True)
                out = buf.getvalue()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(out)
    except Exception:  # no logo is fine; the name is still there
        name = None
    _logos[url] = name
    return name


def logo(url, dark=None):
    light = logo_file(url)
    return {"light": light, "dark": logo_file(dark) if dark and light else None} if light else None


def nhl_logo(side):
    return logo(side.get("logo"), side.get("darkLogo"))


def at(s):
    """An ISO time from any of the feeds, in local time."""
    t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone()


def now():
    return datetime.now().astimezone()


def recent(t, days=1):
    """Over by now and started no earlier than `days` days ago (counting from midnight)."""
    return date.today() - timedelta(days=days) <= t.date() and t <= now()


def ahead(t, days=7):
    return now() - timedelta(hours=3) <= t <= now() + timedelta(days=days)


def upcoming(t, title, league, teams=None):
    """teams: [(name, logo), (name, logo)], away first, when it's a game."""
    out = {"t": t.isoformat(), "day": day_name(t), "time": t.strftime("%-I:%M %p"), "title": title, "what": league}
    if teams:
        out["teams"] = [{"name": n, "logo": lg} for n, lg in teams]
    return out


def ago(t):
    """When a finished game or race was, for the left column."""
    n = (date.today() - t.date()).days
    return "Today" if n <= 0 else "Last night" if n == 1 else t.strftime("%A")


def score(t, league, away, home, note=""):
    """away/home: (name, goals, logo). The winner is marked so the page can set it in bold."""
    (an, ag, al), (hn, hg, hl) = away, home
    return {"t": t.isoformat(), "when": ago(t), "league": league, "note": note,
            "teams": [{"name": an, "score": ag, "won": ag > hg, "logo": al}, {"name": hn, "score": hg, "won": hg > ag, "logo": hl}]}


# NHL

def nhl(team):
    out = {"results": [], "upcoming": [], "standings": []}
    games = get_json(f"{NHL}/club-schedule-season/{team}/now")["games"]
    name = lambda side: side.get("commonName", {}).get("default") or side.get("abbrev", "")
    for g in games:
        t, a, h = at(g["startTimeUTC"]), g["awayTeam"], g["homeTeam"]
        if g.get("gameState") in ("OFF", "FINAL") and recent(t) and "score" in a:
            note = (g.get("gameOutcome") or {}).get("lastPeriodType", "")
            out["results"].append(score(t, "NHL", (name(a), a["score"], nhl_logo(a)), (name(h), h["score"], nhl_logo(h)),
                                        "" if note == "REG" else note))
        elif g.get("gameState") in ("FUT", "PRE") and ahead(t) and len(out["upcoming"]) < 4:
            out["upcoming"].append(upcoming(t, f"{name(a)} at {name(h)}", "NHL", [(name(a), nhl_logo(a)), (name(h), nhl_logo(h))]))
    table = get_json(f"{NHL}/standings/now")["standings"]
    mine = next((s for s in table if s["teamAbbrev"]["default"] == team), None)
    if mine:
        div = sorted((s for s in table if s["divisionName"] == mine["divisionName"]), key=lambda s: s["divisionSequence"])
        out["standings"].append({"league": "NHL", "name": f"{mine['divisionName']} Division", "cols": ["GP", "PTS"],
                                 "rows": [{"team": s["teamCommonName"]["default"], "vals": [s["gamesPlayed"], s["points"]],
                                           "me": s["teamAbbrev"]["default"] == team,
                                           "logo": logo(s.get("teamLogo"), (s.get("teamLogo") or "").replace("_light.", "_dark.") or None)}
                                          for s in div]})
    return out


# AHL and PWHL (HockeyTech)

def hockeytech(league, team):
    cfg = LEAGUES[league]
    auth = f"key={cfg['key']}&client_code={cfg['client_code']}&fmt=json&lang=en"
    bar = get_json(f"{HOCKEYTECH}?feed=modulekit&view=scorebar&numberofdaysahead=7&numberofdaysback=1&{auth}")["SiteKit"]
    out = {"results": [], "upcoming": [], "standings": []}
    mine = lambda g: team == "all" or team in (g["HomeID"], g["VisitorID"])
    for g in bar["Scorebar"]:
        if not mine(g):
            continue
        t, n = at(g["GameDateISO8601"]), cfg["name"]
        if g["GameStatus"] == "4" and recent(t):
            note = g.get("GameStatusStringLong", "").replace("Final", "").strip()
            out["results"].append(score(t, league, (g["Visitor" + n], int(g["VisitorGoals"]), logo(g.get("VisitorLogo"))),
                                        (g["Home" + n], int(g["HomeGoals"]), logo(g.get("HomeLogo"))), note))
        elif g["GameStatus"] == "1" and ahead(t) and len(out["upcoming"]) < cfg["per"]:
            out["upcoming"].append(upcoming(t, f"{g['Visitor' + n]} at {g['Home' + n]}", league,
                                            [(g["Visitor" + n], logo(g.get("VisitorLogo"))), (g["Home" + n], logo(g.get("HomeLogo")))]))
    season = bar["Parameters"]["season_id"]
    stats = get_json(f"{HOCKEYTECH}?feed=statviewfeed&view=teams&groupTeamsBy=division&context=overall&site_id=0"
                     f"&season={season}&league_id={bar['Parameters']['league_id']}&{auth}")
    for sec in stats[0]["sections"]:
        ids = [str(r.get("prop", {}).get("name", {}).get("teamLink", "")) for r in sec["data"]]
        if team != "all" and team not in ids:
            continue
        out["standings"].append({"league": league, "name": sec["headers"]["name"]["properties"]["title"], "cols": ["GP", "PTS"],
                                 "rows": [{"team": r["row"]["name"], "vals": [int(r["row"]["games_played"]), int(r["row"]["points"])], "me": i == team,
                                           "logo": logo(f"https://assets.leaguestat.com/{cfg['client_code']}/logos/50x50/{i}.png") if i.isdigit() else None}
                                          for r, i in zip(sec["data"], ids)]})
    return out


# Racing

def in_season(race_times):
    """Racing standings only run while there's a race within two weeks either side; the off-season shows nothing."""
    return any(now() - timedelta(days=14) <= t <= now() + timedelta(days=14) for t in race_times)


# Jolpica's constructor ids where formula1.com names the team's image folder differently.
F1_TEAMS = {"red_bull": "redbullracing", "rb": "racingbulls", "haas": "haasf1team", "sauber": "kicksauber"}


def constructor_logo(constructors, season):
    """Full colour on the light page, the white version in dark mode. A driver's latest team is listed last."""
    if not constructors:
        return None
    cid = constructors[-1]["constructorId"]
    slug = F1_TEAMS.get(cid, cid.replace("_", ""))
    base = f"https://media.formula1.com/image/upload/c_lfill,w_96/q_auto/v1740000001/common/f1/{season}/{slug}/{season}{slug}"
    return logo(f"{base}logo.webp", f"{base}logowhite.webp")


def f1():
    out = {"results": [], "upcoming": [], "standings": []}
    races = get_json(f"{F1}.json")["MRData"]["RaceTable"]["Races"]
    stamp = lambda s: at(f"{s['date']}T{s.get('time', '00:00:00Z')}")
    short = lambda r: r["raceName"].replace("Grand Prix", "GP")
    for r in races:
        for key, label in (*SESSIONS, ("race", "Race")):
            s = r if key == "race" else r.get(key)
            if s and ahead(stamp(s)):
                out["upcoming"].append(upcoming(stamp(s), f"{short(r)}: {label}", "F1"))
    last = get_json(f"{F1}/last/results.json")["MRData"]["RaceTable"]["Races"]
    if last and recent(stamp(last[0]), 3):
        out["results"].append({"t": stamp(last[0]).isoformat(), "when": ago(stamp(last[0])), "league": "F1", "title": last[0]["raceName"],
                               "podium": [{"name": x["Driver"]["familyName"], "logo": constructor_logo([x.get("Constructor")] if x.get("Constructor") else [], last[0]["season"])}
                                          for x in last[0]["Results"][:3]]})
    if in_season([stamp(r) for r in races]):
        top = get_json(f"{F1}/driverStandings.json")["MRData"]["StandingsTable"]["StandingsLists"]
        if top:
            season = top[0].get("season", str(date.today().year))
            out["standings"].append({"league": "F1", "name": "Drivers", "cols": ["PTS"],
                                     "rows": [{"team": x["Driver"]["familyName"], "vals": [int(float(x["points"]))], "me": False,
                                               "logo": constructor_logo(x.get("Constructors"), season)}
                                              for x in top[0]["DriverStandings"][:5]]})
    return out


def indycar():
    out = {"results": [], "upcoming": [], "standings": []}
    board = get_json(f"{INDYCAR}/site/v2/sports/racing/irl/scoreboard")
    cal = [(at(c["startDate"]), c.get("label", "")) for c in (board.get("leagues") or [{}])[0].get("calendar", [])]
    for t, label in cal:
        if ahead(t):
            out["upcoming"].append(upcoming(t, label, "IndyCar"))
    for ev in board.get("events", []):
        comp = ev["competitions"][0]
        t = at(comp.get("date") or ev["date"])
        if comp.get("status", {}).get("type", {}).get("completed") and recent(t, 3):
            top = sorted(comp["competitors"], key=lambda c: c.get("order", 99))[:3]
            out["results"].append({"t": t.isoformat(), "when": ago(t), "league": "IndyCar", "title": ev["name"],
                                   "podium": [c["athlete"]["displayName"].split()[-1] for c in top]})
    if in_season([t for t, _ in cal]):
        entries = get_json(f"{INDYCAR}/v2/sports/racing/irl/standings")["children"][0]["standings"]["entries"]
        pts = lambda e: next((int(float(s["displayValue"])) for s in e["stats"] if s.get("name") == "championshipPts"), 0)
        out["standings"].append({"league": "IndyCar", "name": "Drivers", "cols": ["PTS"],
                                 "rows": [{"team": e["athlete"]["displayName"].split()[-1], "vals": [pts(e)], "me": False} for e in entries[:5]]})
    return out


def leagues():
    """(label, fetcher) for each league switched on in the environment, in page order."""
    env = lambda k: os.environ.get(k, "").strip()
    out = []
    if env("SPORTS_NHL"):
        out.append(("NHL", lambda: nhl(env("SPORTS_NHL").upper())))
    for lg in LEAGUES:
        if env(f"SPORTS_{lg}"):
            out.append((lg, lambda lg=lg: hockeytech(lg, env(f"SPORTS_{lg}").lower())))
    if env("SPORTS_F1") not in ("", "0"):
        out.append(("F1", f1))
    if env("SPORTS_INDYCAR") not in ("", "0"):
        out.append(("IndyCar", indycar))
    return out


def build(log=print):
    out = {"results": [], "upcoming": [], "standings": []}
    for label, fn in leagues():
        try:
            got = fn()
        except Exception as e:
            log(f"Sports: {label} didn't answer ({type(e).__name__})")
            continue
        for k in out:
            out[k] += got[k]
    out["results"].sort(key=lambda r: r["t"], reverse=True)
    out["upcoming"].sort(key=lambda r: r["t"])
    return out


ORDER = ("NHL", "AHL", "PWHL", "F1", "IndyCar")


def by_league(rows, key):
    """[(league, rows)] in page order, for the page's one-list-per-league layout."""
    return [(lg, [r for r in rows if r.get(key) == lg]) for lg in ORDER if any(r.get(key) == lg for r in rows)]


def headlines_split(sections):
    """Sections named in SPORTS_CATEGORIES move from the general pages to Sports: (others, sports stories)."""
    names = {c.strip().lower() for c in (os.environ.get("SPORTS_CATEGORIES") or "Formula1,F1,Sports,NHL,Hockey,IndyCar,Racing").split(",") if c.strip()}
    keep, sport = [], []
    for s in sections:
        if s["name"].lower() in names:
            sport += s["stories"]
        else:
            keep.append(s)
    return keep, sport
