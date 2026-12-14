# web-morning-paper

A personal morning newspaper as a web page. It started as a fork of
[kobo-morning-paper](https://github.com/jstriblet/kobo-morning-paper), with the Kobo, EPUB and Calibre parts
replaced by a website you run yourself.

No AI. Stories are chosen by plain rules, and every word comes from a publisher or from fixed labels in the code.

## What's in it

- **Front page:** a lead, two more picture stories, the rest by section, and an "In brief" list. Dark mode, phone and print layouts.
- **Reader:** clean full text, reading time, votes, pins. When a publisher blocks the page you get the feed's excerpt and a link.
- **Sources:** RSS (full-text feeds are read straight from the feed), podcasts from an Overcast OPML, YouTube channels
  (Shorts skipped), comics, and links you add yourself.
- **Panels, all optional:** weather, packages, chores and TV from Home Assistant; your iCal calendars;
  new titles in Jellyfin with who requested them in Seerr, leaving out what you've watched or started.
- **Sports:** last night's scores, the week ahead and standings for the NHL, AHL, PWHL, F1 and IndyCar, from the
  leagues' public stats feeds (`SPORTS_*` in `.env.example`). Sports feed stories gather under it.
- **Archive and search**, and a headline summary for a start page.

## How stories are chosen

Each candidate is scored by source weight, topic keywords, names that several of your podcasts mentioned lately,
favorites, age and your votes. Deals and bare video links drop. Limits per outlet and per subject keep a spread, and
two headlines about one event run once. All of it is adjustable in Settings. A source with nothing to offer gives its
weight to the others. The paper builds at 5:15 AM; if a build fails, the last edition stays up.

## Run it

```
cp .env.example .env      # fill it in
docker build -t newspaper:local .
docker compose up -d
```

It's made to sit behind [Cloudflare Access](https://developers.cloudflare.com/cloudflare-one/policies/access/) and
checks the Access token itself on every route, so it won't start without those settings and the bare port returns 403.
`/api/summary` is the exception and takes only its own token. `update.sh` is for Unraid's Compose Manager.

To try it locally without a login (127.0.0.1 only), with Python 3.12:

```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./dev.sh                  # http://127.0.0.1:7657
.venv/bin/python -m pytest
```

Then add feeds in Settings and press Rebuild. The daily schedule doesn't run in this mode.

## Security notes

- Feeds, articles and images go through one fetcher that refuses private addresses on every redirect.
- Article HTML is sanitized, and the page has a strict content security policy.
- Feed addresses can hold access tokens, so they're never logged or sent to the browser.
- Home Assistant, Seerr and Jellyfin are only read.

## License

MIT, see `LICENSE`. Article extraction and front-page rules are adapted from kobo-morning-paper. The fonts in `static/`
(UnifrakturMaguntia and Newsreader) are under the SIL Open Font License; see `static/OFL-*.txt`.
