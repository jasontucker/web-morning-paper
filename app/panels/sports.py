"""Scores, the week ahead and standings, read from the leagues' own public JSON. Built with each edition.

Turned on per league from the environment:
  SPORTS_NHL=LAK            one team, by NHL abbreviation
  SPORTS_AHL=403            one team, by HockeyTech team id (403 = Ontario Reign); "all" for the whole league
  SPORTS_PWHL=all           the same, for the PWHL
  SPORTS_F1=1, SPORTS_INDYCAR=1
Every league is fetched on its own: one that fails or is in its off-season is simply left out."""
import json
import os
from datetime import date, datetime, timedelta, timezone

from .. import fetch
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


def upcoming(t, title, league):
    return {"t": t.isoformat(), "day": day_name(t), "time": t.strftime("%-I:%M %p"), "title": title, "what": league}


def score(t, league, away, home, note=""):
    """away/home: (name, goals). The winner is marked so the page can set it in bold."""
    (an, ag), (hn, hg) = away, home
    return {"t": t.isoformat(), "league": league, "teams": [{"name": an, "score": ag, "won": ag > hg}, {"name": hn, "score": hg, "won": hg > ag}],
            "note": note}


# NHL

def nhl(team):
    out = {"results": [], "upcoming": [], "standings": []}
    games = get_json(f"{NHL}/club-schedule-season/{team}/now")["games"]
    name = lambda side: side.get("commonName", {}).get("default") or side.get("abbrev", "")
    for g in games:
        t, a, h = at(g["startTimeUTC"]), g["awayTeam"], g["homeTeam"]
        if g.get("gameState") in ("OFF", "FINAL") and recent(t) and "score" in a:
            note = (g.get("gameOutcome") or {}).get("lastPeriodType", "")
            out["results"].append(score(t, "NHL", (name(a), a["score"]), (name(h), h["score"]), "" if note == "REG" else note))
        elif g.get("gameState") in ("FUT", "PRE") and ahead(t):
            out["upcoming"].append(upcoming(t, f"{name(a)} at {name(h)}", "NHL"))
    table = get_json(f"{NHL}/standings/now")["standings"]
    mine = next((s for s in table if s["teamAbbrev"]["default"] == team), None)
    if mine:
        div = sorted((s for s in table if s["divisionName"] == mine["divisionName"]), key=lambda s: s["divisionSequence"])
        out["standings"].append({"league": "NHL", "name": f"{mine['divisionName']} Division", "cols": ["GP", "PTS"],
                                 "rows": [{"team": s["teamCommonName"]["default"], "vals": [s["gamesPlayed"], s["points"]],
                                           "me": s["teamAbbrev"]["default"] == team} for s in div]})
    out["upcoming"] = out["upcoming"][:4]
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
            out["results"].append(score(t, league, (g["Visitor" + n], int(g["VisitorGoals"])), (g["Home" + n], int(g["HomeGoals"])), note))
        elif g["GameStatus"] == "1" and ahead(t):
            out["upcoming"].append(upcoming(t, f"{g['Visitor' + n]} at {g['Home' + n]}", league))
    out["upcoming"] = out["upcoming"][:cfg["per"]]
    season = bar["Parameters"]["season_id"]
    stats = get_json(f"{HOCKEYTECH}?feed=statviewfeed&view=teams&groupTeamsBy=division&context=overall&site_id=0"
                     f"&season={season}&league_id={bar['Parameters']['league_id']}&{auth}")
    for sec in stats[0]["sections"]:
        ids = [str(r.get("prop", {}).get("name", {}).get("teamLink", "")) for r in sec["data"]]
        if team != "all" and team not in ids:
            continue
        out["standings"].append({"league": league, "name": sec["headers"]["name"]["properties"]["title"], "cols": ["GP", "PTS"],
                                 "rows": [{"team": r["row"]["name"], "vals": [int(r["row"]["games_played"]), int(r["row"]["points"])], "me": i == team}
                                          for r, i in zip(sec["data"], ids)]})
    return out


# Racing

def in_season(race_times):
    """Racing standings only run while there's a race within two weeks either side; the off-season shows nothing."""
    return any(now() - timedelta(days=14) <= t <= now() + timedelta(days=14) for t in race_times)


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
        out["results"].append({"t": stamp(last[0]).isoformat(), "league": "F1", "title": last[0]["raceName"],
                               "podium": [x["Driver"]["familyName"] for x in last[0]["Results"][:3]]})
    if in_season([stamp(r) for r in races]):
        top = get_json(f"{F1}/driverStandings.json")["MRData"]["StandingsTable"]["StandingsLists"]
        if top:
            out["standings"].append({"league": "F1", "name": "Drivers", "cols": ["PTS"],
                                     "rows": [{"team": x["Driver"]["familyName"], "vals": [int(float(x["points"]))], "me": False}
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
            out["results"].append({"t": t.isoformat(), "league": "IndyCar", "title": ev["name"],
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
    out["upcoming"] = out["upcoming"][:14]
    return out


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
