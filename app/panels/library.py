"""Movies and shows recently added to Jellyfin, read from Seerr.

Seerr is a trusted service on the LAN, so it gets its own plain client rather than the guarded fetcher.
Read-only: GET requests only. The key goes to SEERR_URL and nowhere else."""
import os
import re
from datetime import datetime, timedelta, timezone

import httpx

from .. import extract

POSTERS = "https://image.tmdb.org/t/p/w342"


class Off(Exception):
    pass


class WatchState:
    """Whether one Jellyfin user has watched or started something. GET requests only."""

    def __init__(self, client):
        self.url = os.environ.get("JELLYFIN_URL", "").rstrip("/")
        self.key, self.name = os.environ.get("JELLYFIN_KEY", ""), os.environ.get("JELLYFIN_USER", "")
        self.c = client
        if not (self.url and self.key and self.name):
            raise Off("watch state is not set up")
        users = self.get("/Users")
        self.uid = next((u["Id"] for u in users if u["Name"].lower() == self.name.lower()), None)
        if not self.uid:
            raise Off("that Jellyfin user wasn't found")

    def get(self, path, **params):
        r = self.c.get(self.url + path, params=params, headers={"Authorization": f'MediaBrowser Token="{self.key}"'})
        r.raise_for_status()
        return r.json()

    def touched(self, item_id, kind):
        if not re.fullmatch(r"[0-9a-fA-F-]{32,36}", item_id or ""):
            return False
        found = self.get("/Items", userId=self.uid, ids=item_id, enableUserData="true")["Items"]
        if not found:
            return False
        u = found[0].get("UserData") or {}
        if u.get("Played") or u.get("PlayedPercentage") or u.get("PlaybackPositionTicks"):
            return True
        if kind != "tv":
            return False
        # A show counts as started when any one episode is watched or part-watched.
        for flt in ("IsPlayed", "IsResumable"):
            n = self.get("/Items", userId=self.uid, parentId=item_id, recursive="true", includeItemTypes="Episode",
                         filters=flt, limit=1)["TotalRecordCount"]
            if n:
                return True
        return False


DECLINED = 3


def requesters(info):
    """Everyone who asked for it, once each. Added straight to Sonarr or Radarr means nobody is listed."""
    asked = [r for r in (info or {}).get("requests") or [] if r.get("status") != DECLINED]
    asked.sort(key=lambda r: r.get("createdAt") or "")
    names = [str((r.get("requestedBy") or {}).get("displayName") or "").strip()[:40] for r in asked]
    return list(dict.fromkeys(n for n in names if n))


def recent(days=7, limit=6, client=None, log=lambda m: None):
    url, key = os.environ.get("SEERR_URL", "").rstrip("/"), os.environ.get("SEERR_KEY", "")
    if not url or not key:
        raise Off("not set up")
    since = datetime.now(timezone.utc) - timedelta(days=days)
    out = []
    with client or httpx.Client(timeout=15, trust_env=False) as c:
        def get(path):
            r = c.get(f"{url}/api/v1{path}", headers={"X-Api-Key": key})
            r.raise_for_status()
            return r.json()
        try:
            watch = WatchState(c)
        except Off:
            watch = None
        except (httpx.HTTPError, ValueError, KeyError) as e:
            watch = None
            log(f"New in Jellyfin: couldn't check what you've watched ({type(e).__name__}), so nothing was left out")
        rows = get("/media?filter=allavailable&sort=mediaAdded&take=30")["results"]
        for m in rows:
            added = m.get("mediaAddedAt")
            kind = m.get("mediaType")
            if not added or kind not in ("movie", "tv") or len(out) >= limit:
                continue
            if datetime.fromisoformat(added.replace("Z", "+00:00")) < since:
                break  # newest first
            if watch:
                try:
                    if watch.touched(m.get("jellyfinMediaId"), kind):
                        continue
                except (httpx.HTTPError, ValueError, KeyError) as e:
                    log(f"New in Jellyfin: couldn't check one title ({type(e).__name__})")
            try:
                d = get(f"/{kind}/{int(m['tmdbId'])}")
            except (httpx.HTTPError, ValueError):
                continue  # one title TMDB can't answer for must not lose the rest
            title = d.get("title") or d.get("name")
            if not title:
                continue
            link = (d.get("mediaInfo") or {}).get("mediaUrl") or ""
            poster = d.get("posterPath") or ""
            pid = extract.slugify(f"poster {kind} {m['tmdbId']}")
            ok = re.fullmatch(r"/[\w-]+\.(jpg|png)", poster) and extract.save_image(POSTERS + poster, pid)
            out.append({"id": pid, "title": title, "kind": "Movie" if kind == "movie" else "Show",
                        "year": (d.get("releaseDate") or d.get("firstAirDate") or "")[:4],
                        "text": extract.summary(d.get("overview") or "", 2, 170), "added": added[:10], "by": requesters(d.get("mediaInfo")),
                        "partial": m.get("status") == 4, "image": bool(ok),
                        "url": link if link.startswith("https://") else ""})
    return out
