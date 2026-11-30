"""Settings from the environment. Everything personal lives in DATA_DIR, never in this repo."""
import os
from pathlib import Path

DATA_DIR = Path(os.environ.get("DATA_DIR", "./dev-data"))
DEV = os.environ.get("APP_ENV") == "development"
DEV_USER = os.environ.get("DEV_USER") if DEV else None
TEAM = os.environ.get("CF_ACCESS_TEAM", "")
AUD = os.environ.get("CF_ACCESS_AUD", "")
EMAILS = [e.strip().lower() for e in os.environ.get("ALLOWED_EMAILS", "").split(",") if e.strip()]
PUBLIC_ORIGIN = os.environ.get("PUBLIC_ORIGIN", "")
SUMMARY_TOKEN = os.environ.get("SUMMARY_TOKEN", "")

# Editable in Settings; these are only the starting values.
DEFAULTS = {
    "paper_title": "The Morning Paper",
    "paper_tagline": "All the Reads Worth Your Time",
    "stories": 10,
    "max_age_days": 7,
    "avoid_faces": False,
    "outlet_max": 2,        # stories per outlet
    "favorite_max": 3,      # stories per favorite outlet
    "weights": {"rss": 25, "overcast": 25, "seerr": 20, "topics": 15, "tiktok": 10,
                "audiobookshelf": 5, "kickstarter": 0},
    "topics": [],       # [{"name": "Homelab", "keywords": ["proxmox", "unraid"]}]
    "muted": [],        # words that keep a story out
}
